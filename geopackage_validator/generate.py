import logging
from typing import List, Optional, Dict, Tuple, ContextManager
from osgeo import ogr, gdal
from osgeo.ogr import Layer, Feature

from geopackage_validator import __version__
from geopackage_validator import utils
from geopackage_validator.models import (
    ColumnDefinition,
    ColumnMapping,
    ForeignKeyDefinition,
    IndexDefinition,
    TableDefinition,
    TablesDefinition,
    DataType,
)
from geopackage_validator.utils import group_by, get_table_names_from_contents

logger = logging.getLogger(__name__)


class GeneratorError(Exception):
    """Raised when table definitions could not be generated, e.g. because the
    geopackage could not be opened or is corrupt. Carries any GDAL error
    traces so callers can report a clear, structured error instead of a bare
    traceback."""

    def __init__(self, message: str, trace: Optional[List[str]] = None):
        super().__init__(message)
        self.trace = trace or []


def column_definitions(table, geometry_column) -> List[ColumnDefinition]:
    layer_definition = table.GetLayerDefn()

    assert layer_definition, f'Invalid Layer {"" if not table else table.GetName()}'

    field_count = layer_definition.GetFieldCount()
    columns = [
        {
            "name": layer_definition.GetFieldDefn(column_id).name,
            "type": layer_definition.GetFieldDefn(column_id).GetTypeName().upper(),
        }
        for column_id in range(field_count)
    ]

    fid_columns = fid_column_definition(table)

    result = fid_columns.copy()
    if geometry_column is not None:
        result += [geometry_column]
    if len(columns):
        result += columns
    return result


def fid_column_definition(table) -> List[ColumnDefinition]:
    name = table.GetFIDColumn()
    if not name:
        return []
    return [ColumnDefinition(name=name, type="INTEGER")]


def get_index_definitions(
    dataset: gdal.Dataset, table_name: str
) -> List[IndexDefinition]:
    index_definitions: List[IndexDefinition] = []
    table_name_quoted = utils.quote_sqlite_string(table_name)
    index_list = dataset.ExecuteSQL(
        f'select name, "unique", origin from pragma_index_list({table_name_quoted});'
    )
    pk_in_index_list = False
    for index_listing in index_list:
        pk_in_index_list = pk_in_index_list or index_listing["origin"] == "pk"
        index_definitions.append(
            IndexDefinition(
                columns=tuple(get_index_column_names(dataset, index_listing["name"])),
                unique=bool(int(index_listing["unique"])),
            )
        )
    dataset.ReleaseResultSet(index_list)
    index_definitions = sorted(index_definitions, key=lambda d: d.columns)

    if not pk_in_index_list:
        pk_index = get_pk_index(dataset, table_name)
        if pk_index is not None:
            index_definitions.insert(0, pk_index)

    return index_definitions


def get_pk_index(dataset: gdal.Dataset, table_name: str) -> Optional[IndexDefinition]:
    table_name_quoted = utils.quote_sqlite_string(table_name)
    pk_columns = dataset.ExecuteSQL(
        f"select name from pragma_table_info({table_name_quoted}) where pk;"
    )
    column_names = tuple(r["name"] for r in pk_columns)
    if len(column_names) == 0:
        return None
    return IndexDefinition(columns=column_names, unique=True)


def get_index_column_names(dataset: gdal.Dataset, index_name: str) -> List[str]:
    index_name_quoted = utils.quote_sqlite_string(index_name)
    index_info = dataset.ExecuteSQL(
        f"select name from pragma_index_info({index_name_quoted});"
    )
    column_names: List[str] = [r["name"] for r in index_info]
    dataset.ReleaseResultSet(index_info)
    return column_names


def get_foreign_key_definitions(dataset, table_name) -> List[ForeignKeyDefinition]:
    table_name_quoted = utils.quote_sqlite_string(table_name)
    foreign_key_list = dataset.ExecuteSQL(
        f'select id, seq, "table", "from", "to" from pragma_foreign_key_list({table_name_quoted});'
    )
    foreign_key_definitions: List[ForeignKeyDefinition] = []
    for foreign_key_listing in group_by(foreign_key_list, lambda r: r["id"]):
        table: str = ""
        columns: Dict[str, str] = {}
        for column_reference in foreign_key_listing:
            table = column_reference["table"]
            to = column_reference["to"]
            if to is None:
                pk_index = get_pk_index(dataset, column_reference["table"])
                to = pk_index.columns[int(column_reference["seq"])]
            columns[column_reference["from"]] = to
        foreign_key_definitions.append(
            ForeignKeyDefinition(
                table=table,
                columns=tuple(
                    ColumnMapping(src=c[0], dst=c[1]) for c in columns.items()
                ),
            )
        )
    foreign_key_definitions = sorted(
        foreign_key_definitions, key=lambda fk: (fk.table, (c.src for c in fk.columns))
    )
    dataset.ReleaseResultSet(foreign_key_list)
    return foreign_key_definitions


def generate_table_definitions(
    dataset: gdal.Dataset, with_indexes_and_fks: bool = False
) -> TablesDefinition:
    projections = set()
    table_geometry_types = {
        table_name: geometry_type_name
        for table_name, _, geometry_type_name in utils.dataset_geometry_tables(dataset)
    }

    table_list: List[TableDefinition] = []
    for table_name, data_type_column in get_table_names_from_contents(dataset):
        table_name_quoted = utils.quote_sqlite_identifier(table_name)
        table = dataset.ExecuteSQL(f"SELECT * FROM {table_name_quoted};")
        data_type = DataType.from_str(data_type_column)
        geometry_column = None
        geo_column_name = ""
        if data_type == DataType.FEATURES:
            geo_column_name = table.GetGeometryColumn()
            projections.add(table.GetSpatialRef().GetAuthorityCode(None))
            # Only set default geo column name when it's a feature and there's no name set
            if geo_column_name == "":
                geo_column_name = "geom"
            else:
                geometry_column = {
                    "name": geo_column_name,
                    "type": table_geometry_types[table_name],
                }
        columns = tuple(column_definitions(table, geometry_column))

        indexes = None
        foreign_keys = None
        if with_indexes_and_fks:
            indexes = tuple(get_index_definitions(dataset, table_name))
            foreign_keys = tuple(get_foreign_key_definitions(dataset, table_name))

        table_def = TableDefinition(
            name=table_name,
            geometry_column=geo_column_name,
            columns=columns,
            indexes=indexes,
            foreign_keys=foreign_keys,
            data_type=DataType.from_str(data_type_column),
        )
        dataset.ReleaseResultSet(table)
        table_list.append(table_def)
    assert len(projections) == 1, "Expected one projection per geopackage."

    result = TablesDefinition(
        geopackage_validator_version=__version__,
        projection=int(projections.pop()),
        tables=tuple(sorted(table_list, key=lambda t: t.name)),
    )
    return result


def get_datasource_for_path(
    gpkg_path: str, error_handler=None
) -> ContextManager[gdal.Dataset]:
    """Starts the geopackage validation."""
    utils.check_gdal_version()
    return utils.open_dataset(gpkg_path, error_handler)


def generate_definitions_for_path(
    gpkg_path: str, with_indexes_and_fks: bool = False
) -> TablesDefinition:
    error_handler = utils.GdalErrorHandler()
    with get_datasource_for_path(gpkg_path, error_handler.handler) as dataset:
        if dataset is None:
            raise GeneratorError(
                "Could not open gpkg.", trace=error_handler.gdal_error_traces
            )
        return generate_table_definitions(dataset, with_indexes_and_fks)
