import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from osgeo import gdal

from geopackage_validator import generate, utils
from geopackage_validator.validate import validate


ORDINARY = Path("tests/data/test_allcorrect.gpkg")


@pytest.mark.parametrize(
    "change,reason",
    [
        ("CREATE VIEW gpkg_metadata AS SELECT 1 AS id", "must not be a view"),
        (
            "CREATE VIEW summary AS SELECT 1 AS total;"
            "UPDATE gpkg_contents SET table_name='summary';",
            "ordinary table",
        ),
        (
            "CREATE VIEW summary AS SELECT 1 AS geom;"
            "UPDATE gpkg_geometry_columns SET table_name='summary';",
            "stored column",
        ),
        (
            "CREATE VIEW summary AS SELECT 1 AS total;"
            "CREATE TABLE gpkgext_relations(mapping_table_name TEXT);"
            "INSERT INTO gpkgext_relations VALUES ('summary');",
            "Relationship mapping tables must not be views",
        ),
        ("CREATE VIRTUAL TABLE boxes USING rtree(id,low,high)", "Unsupported table"),
        (
            "CREATE VIRTUAL TABLE rtree_other_geom USING rtree(id,minx,maxx,miny,maxy)",
            "spatial metadata",
        ),
        (
            "CREATE TABLE measurements(x INTEGER, y AS (x+1) STORED)",
            "Generated or hidden",
        ),
        (
            "CREATE TABLE measurements(x INTEGER, y AS (x+1) VIRTUAL)",
            "Generated or hidden",
        ),
        (
            "UPDATE gpkg_contents SET table_name='rtree_test_allcorrect_geom'",
            "ordinary table",
        ),
        (
            "UPDATE gpkg_contents SET table_name='rtree_test_allcorrect_geom_node'",
            "ordinary table",
        ),
        ("UPDATE gpkg_contents SET table_name='absent'", "ordinary table"),
        (
            "CREATE TABLE labels(box INTEGER REFERENCES rtree_test_allcorrect_geom(id))",
            "Foreign keys",
        ),
        ("UPDATE gpkg_geometry_columns SET column_name='absent'", "stored column"),
    ],
)
def test_commands_reject_schema_before_gdal(tmp_path, monkeypatch, change, reason):
    path = tmp_path / "sample.gpkg"
    shutil.copyfile(ORDINARY, path)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(change)

    monkeypatch.setattr(gdal, "OpenEx", lambda *a, **kw: pytest.fail("GDAL reached"))
    errors, checks, success = validate(path, validations="RQ2")
    assert not success and checks is None
    assert reason in errors[0]["locations"][0]
    with pytest.raises(generate.GeneratorError) as exc:
        generate.generate_definitions_for_path(path)
    assert reason in exc.value.trace[0]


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


def test_local_input_is_opened_in_place(monkeypatch):
    def unexpected_staging():
        pytest.fail("Local input must not use a temporary directory")

    monkeypatch.setattr(utils.tempfile, "TemporaryDirectory", unexpected_staging)
    with utils.open_dataset(ORDINARY) as ds:
        assert Path(ds.GetDescription()) == ORDINARY.resolve()


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_local_alias_with_sidecar_is_rejected(tmp_path, suffix):
    path = tmp_path / "input.gpkg"
    shutil.copyfile(ORDINARY, path)
    path.with_name(path.name + suffix).touch()
    alias = tmp_path / "alias.gpkg"
    alias.symlink_to(path)

    with pytest.raises(utils.SchemaPolicyError, match="standalone, checkpointed"):
        with utils.open_dataset(alias):
            pytest.fail("Local input with a sidecar must not open")


def test_virtual_input_is_staged_and_cleaned_up():
    filename = "/vsimem/ordinary.gpkg"
    gdal.FileFromMemBuffer(filename, ORDINARY.read_bytes())
    try:
        with utils.open_dataset(filename) as ds:
            staged = Path(ds.GetDescription())
            assert staged.read_bytes() == ORDINARY.read_bytes()
        assert not staged.exists()
    finally:
        gdal.Unlink(filename)
