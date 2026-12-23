import json
import os
import sys
import tempfile
import warnings
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import List, Tuple, Iterable, Callable, Iterator

import yaml
from osgeo import ogr
from geopackage_validator.schema_policy import SchemaPolicyError, check_schema

# for backwards compatability (datasource is removed from gdal per 3.10)
try:
    from osgeo import ogr, osr, gdal

    assert ogr  # silence pyflakes
    assert osr  # silence pyflakes
    assert gdal  # silence pyflakes
except (ImportError, AssertionError):
    sys.exit(
        "ERROR: cannot find GDAL/OGR modules, follow the instructions in the README to install these."
    )

GDAL_ENV_MAPPING = {
    "s3_no_sign_request": (
        "AWS_NO_SIGN_REQUEST",
        {True: "YES", False: "NO", "true": "YES", "false": "NO"},
    ),
    "s3_endpoint_no_protocol": ("AWS_S3_ENDPOINT", None),
    "s3_access_key": ("AWS_ACCESS_KEY_ID", None),
    "s3_secret_key": ("AWS_SECRET_ACCESS_KEY", None),
    "s3_session_token": ("AWS_SESSION_TOKEN", None),
    "s3_secure": (
        "AWS_HTTPS",
        {True: "YES", False: "NO", "true": "YES", "false": "NO"},
    ),
    "s3_virtual_hosting": (
        "AWS_VIRTUAL_HOSTING",
        {True: "TRUE", False: "FALSE", "true": "TRUE", "false": "FALSE"},
    ),
    "s3_signing_region": ("AWS_SIGNING_REGION", None),
}


class GdalErrorHandler(object):
    def __init__(self):
        self.gdal_error_traces = []
        self.gdal_warning_traces = []

    def handler(self, err_level, err_no, err_msg):
        trace = err_msg.replace("\n", " ")
        if err_level == gdal.CE_Warning:
            self.gdal_warning_traces.append(trace)
        else:
            self.gdal_error_traces.append(trace)


def _stage_virtual_input(filename, path):
    if not filename.startswith(("/vsis3/", "/vsicurl/", "/vsimem/")):
        raise SchemaPolicyError("Unsupported virtual input path")
    info = gdal.VSIStatL(filename)
    if info is None:
        raise OSError("Cannot stat virtual input")
    handle = gdal.VSIFOpenL(filename, "rb")
    if not handle:
        raise OSError("Cannot open virtual input")
    try:
        with path.open("xb") as dest:
            remaining = info.size
            while remaining > 0:
                block = gdal.VSIFReadL(1, min(1024 * 1024, remaining), handle)
                if not block:
                    raise OSError("Incomplete virtual input")
                dest.write(block)
                remaining -= len(block)
    finally:
        gdal.VSIFCloseL(handle)


@contextmanager
def open_dataset(
    filename: str, error_handler: Callable = None
) -> Iterator[gdal.Dataset]:
    """Open with the schema policy; local inputs must not change during the context."""

    @contextmanager
    def silence_gdal():
        if error_handler is None:
            warnings.warn("cannot silence gdal without error handler")
            yield
            return
        gdal.PopErrorHandler()
        try:
            yield
        finally:
            gdal.PushErrorHandler(error_handler)

    with ExitStack() as stack:
        try:
            if error_handler is not None:
                gdal.UseExceptions()
                gdal.PushErrorHandler(error_handler)
                stack.callback(gdal.PopErrorHandler)
            filename = os.fspath(filename)
            if filename.startswith("/vsi"):
                directory = stack.enter_context(tempfile.TemporaryDirectory())
                path = Path(directory).resolve() / "input.gpkg"
                _stage_virtual_input(filename, path)
            else:
                path = Path(filename).resolve()
                if not path.is_file() or any(
                    path.with_name(path.name + suffix).exists()
                    for suffix in ("-wal", "-journal")
                ):
                    raise SchemaPolicyError(
                        "Expected a standalone, checkpointed GeoPackage file"
                    )
            check_schema(path)
            for option, value in (
                ("OGR_SQLITE_PRAGMA", "trusted_schema=OFF"),
                ("OGR_SQLITE_LOAD_EXTENSIONS", ""),
                ("OGR_SQLITE_ALLOW_EXTERNAL_ACCESS", "NO"),
            ):
                previous = gdal.GetThreadLocalConfigOption(option)
                gdal.SetThreadLocalConfigOption(option, value)
                stack.callback(gdal.SetThreadLocalConfigOption, option, previous)
            dataset = gdal.OpenEx(
                str(path),
                gdal.OF_VECTOR | gdal.OF_READONLY | gdal.OF_VERBOSE_ERROR,
                allowed_drivers=["GPKG"],
                open_options=["LIST_ALL_TABLES=NO"],
            )
            if dataset is not None:
                if hasattr(dataset, "Close"):
                    stack.callback(dataset.Close)
                else:
                    # Older GDAL Dataset bindings expose only the SWIG destructor.
                    stack.callback(gdal.Dataset.__swig_destroy__, dataset)
                policy = dataset.ExecuteSQL("PRAGMA trusted_schema")
                if policy is None:
                    raise SchemaPolicyError("GDAL cannot verify trusted_schema")
                try:
                    if [row.GetField(0) for row in policy] != [0]:
                        raise SchemaPolicyError("GDAL did not disable trusted_schema")
                finally:
                    dataset.ReleaseResultSet(policy)
                dataset.silence_gdal = silence_gdal
        except Exception as exc:
            if error_handler is None:
                raise
            error_handler(gdal.CE_Failure, 0, str(exc))
            dataset = None
        yield dataset


def check_gdal_version():
    """This method checks if GDAL has the right version and exits with an error otherwise."""
    version_num = int(gdal.VersionInfo("VERSION_NUM"))
    if version_num < 1100000:
        sys.exit("ERROR: Python bindings of GDAL 1.10 or later required")


def dataset_geometry_tables(dataset: gdal.Dataset) -> List[Tuple[str, str, str]]:
    """
    Generate a list of geometry type names from the gpkg_geometry_columns table.
    """
    geometry_type_names_result = dataset.ExecuteSQL(
        "SELECT table_name, column_name, geometry_type_name FROM gpkg_geometry_columns;"
    )
    geometry_type_names = [
        (table_name, column_name, geometry_type_name)
        for table_name, column_name, geometry_type_name in geometry_type_names_result
    ]
    dataset.ReleaseResultSet(geometry_type_names_result)
    return geometry_type_names


def dataset_layers(dataset: gdal.Dataset) -> Iterator[ogr.Layer]:
    for index in range(dataset.GetLayerCount()):
        yield dataset.GetLayer(index)


def load_config(file_path):
    path = Path(file_path)
    assert path.exists()
    with path.open() as file_handler:
        if path.suffix in (".yaml", ".yml"):
            return yaml.load(file_handler, Loader=yaml.SafeLoader)
        return json.load(file_handler)


def set_gdal_env(**kwargs):
    for k, v in kwargs.items():
        gdal_env_map = GDAL_ENV_MAPPING.get(k)
        if gdal_env_map is not None:
            gdal_env_parameter, gdal_argument_mapping = gdal_env_map
            if gdal_env_parameter and gdal_argument_mapping:
                v = gdal_argument_mapping.get(v, v)
            if gdal_env_parameter not in os.environ:
                gdal.SetConfigOption(gdal_env_parameter, v)


def group_by(
    iterable: Iterable[any], grouper: Callable[[any], any]
) -> Iterable[List[any]]:
    first = True
    current_id: any = None
    group: List[any] = []
    for item in iterable:
        group_id = grouper(item)
        if not first and group_id != current_id:
            yield group
            group = []
        current_id = group_id
        group.append(item)
        first = False
    if len(group) > 0:
        yield group


def get_table_names_from_contents(ds: gdal.Dataset) -> List[Tuple[str, str]]:
    """This method returns a list of table names from the gpkg_contents table, instead of just features"""
    layer_names: List[(str, str)] = []
    layer: ogr.Layer = ds.ExecuteSQL("SELECT table_name, data_type FROM gpkg_contents;")
    for layer_listing in layer:
        layer_names.append(
            (layer_listing.GetField("table_name"), layer_listing.GetField("data_type"))
        )
    ds.ReleaseResultSet(layer)
    return layer_names


def quote_sqlite_string(value: str) -> str:
    return "'" + escape_sqlite_string(value) + "'"


def quote_sqlite_identifier(value: str) -> str:
    return '"' + escape_sqlite_identifier(value) + '"'


def escape_sqlite_string(value: str) -> str:
    if "\x00" in value:
        raise ValueError("SQL string literals cannot contain NUL characters")
    return value.replace("'", "''")


def escape_sqlite_identifier(value: str) -> str:
    if "\x00" in value:
        raise ValueError("SQL identifiers cannot contain NUL characters")
    return value.replace('"', '""')
