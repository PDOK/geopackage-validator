from geopackage_validator.validations.geometry_valid_check import (
    query_geometry_valid,
    SQL_VALID_TEMPLATE_V0,
    SQL_VALID_TEMPLATE,
)


def test_with_gpkg_valid(open_dataset):
    dataset = open_dataset("tests/data/test_geometry_valid.gpkg")
    for template in [SQL_VALID_TEMPLATE_V0, SQL_VALID_TEMPLATE]:
        checks = list(query_geometry_valid(dataset, template))
        assert len(checks) == 1
        assert checks[0][0] == "test_geometry_valid"
        assert checks[0][1] == "geometry"
        assert checks[0][2] == "Self-intersection"
        assert checks[0][3] == 1
        assert checks[0][4] == 1


def test_with_gpkg_simple(open_dataset):
    dataset = open_dataset("tests/data/test_geometry_simple.gpkg")
    checks = list(query_geometry_valid(dataset, SQL_VALID_TEMPLATE))
    assert len(checks) == 1
    assert checks[0][0] == "test_geometry_simple"
    assert checks[0][1] == "geometry"
    assert checks[0][2] == "Not Simple"
    assert checks[0][3] == 1
    assert checks[0][4] == 1


def test_with_gpkg_valid_simple(open_dataset):
    dataset = open_dataset("tests/data/test_geometry_valid.gpkg")
    checks = list(query_geometry_valid(dataset, SQL_VALID_TEMPLATE))
    assert len(checks) == 1
    assert checks[0][0] == "test_geometry_valid"
    assert checks[0][1] == "geometry"
    assert checks[0][2] == "Self-intersection"
    assert checks[0][3] == 1
    assert checks[0][4] == 1


def test_with_gpkg_empty(open_dataset):
    # geometries that are empty are considered invalid
    dataset = open_dataset("tests/data/test_geometry_empty.gpkg")
    checks = list(query_geometry_valid(dataset, SQL_VALID_TEMPLATE))
    assert len(checks) == 0


def test_with_gpkg_null(open_dataset):
    # geometries that are null slip through
    dataset = open_dataset("tests/data/test_geometry_null.gpkg")
    checks = list(query_geometry_valid(dataset, SQL_VALID_TEMPLATE))
    assert len(checks) == 0


def test_with_gpkg_spatialite(open_dataset):
    # spatialite geometries are not considered valid
    dataset = open_dataset("tests/data/test_geometry_spatialite.gpkg")
    for template in [SQL_VALID_TEMPLATE_V0, SQL_VALID_TEMPLATE]:
        checks = list(query_geometry_valid(dataset, template))
        assert len(checks) == 1
        assert checks[0][0] == "test_geometry_spatialite"
        assert checks[0][1] == "geom"
        assert checks[0][2] == "Not GeoPackage geometry"
        assert checks[0][3] == 1
        assert checks[0][4] == 1


def test_with_gpkg_allcorrect(open_dataset):
    dataset = open_dataset("tests/data/test_allcorrect.gpkg")
    checks = list(query_geometry_valid(dataset, SQL_VALID_TEMPLATE))
    assert len(checks) == 0
