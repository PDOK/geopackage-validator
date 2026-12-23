from geopackage_validator.validations.rtree_present_check import (
    RTreeExistsValidator,
    query_rtree_presence,
)


def test_rtree_present_all_tables():
    assert (
        len(RTreeExistsValidator.check_rtree_is_present(rtree_present_check_list=[]))
        == 0
    )


def test_rtree_present_no_tables():
    results = RTreeExistsValidator.check_rtree_is_present(
        rtree_present_check_list=["no table has an rtree index"]
    )
    assert len(results) == 1
    assert results[0] == "Table without index: no table has an rtree index"


def test_rtree_absent_one_table():
    assert (
        len(
            RTreeExistsValidator.check_rtree_is_present(
                rtree_present_check_list=["index_failed"]
            )
        )
        == 1
    )


def test_with_gpkg(open_dataset):
    dataset = open_dataset("tests/data/test_rtree_present_alltables.gpkg")
    checks = list(query_rtree_presence(dataset))
    assert len(checks) == 1
    assert checks[0] == "no table has an rtree index"


def test_singletable_with_gpkg(open_dataset):
    dataset = open_dataset("tests/data/test_rtree_present_single_table.gpkg")
    checks = list(query_rtree_presence(dataset))
    assert len(checks) == 1
    assert checks[0] == "test_rtree_present_single_table"


def test_rtrees_query_has_no_result_on_table__with_no_geometry(open_dataset):
    dataset = open_dataset("tests/data/test_correct_attribute_with_many_to_many.gpkg")
    # Only the two feature tables lack registered indexes; test_attributes does not need one.
    assert set(query_rtree_presence(dataset)) == {
        "test_allcorrect_a",
        "test_allcorrect_b",
    }


def test_with_gpkg_allcorrect(open_dataset):
    dataset = open_dataset("tests/data/test_allcorrect.gpkg")
    checks = list(query_rtree_presence(dataset))
    assert len(checks) == 0
