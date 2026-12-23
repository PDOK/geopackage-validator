import pytest

from geopackage_validator.schema_policy import SchemaPolicyError
from geopackage_validator.validations.db_views_check import (
    ViewsValidator,
    query_db_views,
)


def test_zeroviews():
    assert len(ViewsValidator.db_views_check([])) == 0


def test_oneview():
    results = ViewsValidator.db_views_check(["view1"])
    assert len(results) == 1
    assert results[0] == "Found view: view1"


def test_with_gpkg(open_dataset):
    with pytest.raises(SchemaPolicyError, match="Views are not supported: wrong_view"):
        open_dataset("tests/data/test_db_views.gpkg")


def test_with_gpkg_allcorrect(open_dataset):
    dataset = open_dataset("tests/data/test_allcorrect.gpkg")
    checks = list(query_db_views(dataset))
    assert len(checks) == 0
