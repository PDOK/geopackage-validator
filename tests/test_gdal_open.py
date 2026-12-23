import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from osgeo import gdal

from geopackage_validator import generate, utils
from geopackage_validator.validate import validate


ORDINARY = Path("tests/data/test_allcorrect.gpkg")


def test_unreferenced_view_is_only_reported_by_rq4(tmp_path):
    path = tmp_path / "sample.gpkg"
    shutil.copyfile(ORDINARY, path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE VIEW summary AS SELECT total FROM absent")

    with utils.open_dataset(path) as ds:
        assert all(layer.GetName() != "summary" for layer in utils.dataset_layers(ds))
    results, checks, success = validate(path, validations="RQ2")
    assert success and checks == ["RQ2"] and not results
    results, checks, success = validate(path, validations="RQ2,RQ4")
    assert not success and checks == ["RQ2", "RQ4"]
    assert [(r["validation_code"], r["locations"]) for r in results] == [
        ("RQ4", ["Found view: summary"])
    ]
    assert generate.generate_definitions_for_path(
        path
    ) == generate.generate_definitions_for_path(ORDINARY)


def test_gdal_policy_lifetime():
    option = "OGR_SQLITE_PRAGMA"
    previous = gdal.GetThreadLocalConfigOption(option)
    gdal.SetThreadLocalConfigOption(option, "trusted_schema=ON")
    try:
        with pytest.raises(ValueError, match="caller failed"):
            with utils.open_dataset(ORDINARY) as ds:
                assert gdal.GetThreadLocalConfigOption(option) == "trusted_schema=OFF"
                result = ds.ExecuteSQL("PRAGMA trusted_schema")
                try:
                    assert result.GetNextFeature().GetField(0) == 0
                finally:
                    ds.ReleaseResultSet(result)
                raise ValueError("caller failed")
        assert gdal.GetThreadLocalConfigOption(option) == "trusted_schema=ON"
    finally:
        gdal.SetThreadLocalConfigOption(option, previous)


def test_unverified_gdal_policy_fails_closed(monkeypatch):
    option = "OGR_SQLITE_PRAGMA"
    previous = gdal.GetThreadLocalConfigOption(option)
    closed = []

    class UnverifiedDataset:
        def ExecuteSQL(self, sql):
            assert sql == "PRAGMA trusted_schema"
            return None

        def Close(self):
            closed.append(True)

    def open_unverified(path, flags, *, allowed_drivers, open_options):
        assert gdal.GetThreadLocalConfigOption(option) == "trusted_schema=OFF"
        assert not flags & gdal.OF_UPDATE
        assert allowed_drivers == ["GPKG"]
        assert open_options == ["LIST_ALL_TABLES=NO"]
        return UnverifiedDataset()

    monkeypatch.setattr(gdal, "OpenEx", open_unverified)
    with pytest.raises(generate.GeneratorError) as exc:
        generate.generate_definitions_for_path(ORDINARY)
    assert exc.value.trace == ["GDAL cannot verify trusted_schema"]
    assert closed == [True]
    assert gdal.GetThreadLocalConfigOption(option) == previous


@pytest.mark.parametrize(
    "filename", ["/vsis3/bucket/input.gpkg", "/vsicurl/https://example.test/input.gpkg"]
)
def test_remote_vsi_path_is_passed_directly_to_gdal(monkeypatch, filename):
    open_ex = gdal.OpenEx
    opened_paths = []

    def open_fixture(path, *args, **kwargs):
        opened_paths.append(path)
        return open_ex(str(ORDINARY), *args, **kwargs)

    monkeypatch.setattr(gdal, "OpenEx", open_fixture)
    assert validate(filename, validations="RQ2")[2]
    assert generate.generate_definitions_for_path(filename).tables
    assert opened_paths == [filename, filename]


def test_virtual_input_is_opened_in_place():
    filename = "/vsimem/ordinary.gpkg"
    gdal.FileFromMemBuffer(filename, ORDINARY.read_bytes())
    try:
        with utils.open_dataset(filename) as ds:
            assert ds.GetDescription() == filename
    finally:
        gdal.Unlink(filename)
