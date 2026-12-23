"""Preflight a standalone GeoPackage without registering GDAL or SpatiaLite functions."""

import re
import sqlite3
from contextlib import closing


class SchemaPolicyError(ValueError):
    pass


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _key(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise SchemaPolicyError("Invalid table or column name in GeoPackage metadata")
    # SQLite identifier comparison folds ASCII only.
    return value.translate(_ASCII_LOWER)


def _identifier_pattern(name):
    identifiers = [
        '"' + name.replace('"', '""') + '"',
        "'" + name.replace("'", "''") + "'",
        "`" + name.replace("`", "``") + "`",
    ]
    if "]" not in name:
        identifiers.append("[" + name + "]")
    if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
        identifiers.append(name)
    return "(?:" + "|".join(map(re.escape, identifiers)) + ")"


_RTREE_COLUMNS = r"\s*,\s*".join(
    map(_identifier_pattern, ("id", "minx", "maxx", "miny", "maxy"))
)


def _standard_rtree(name, sql):
    if not _key(name).startswith("rtree_"):
        return False
    return re.fullmatch(
        rf"CREATE\s+VIRTUAL\s+TABLE\s+{_identifier_pattern(name)}"
        rf"\s+USING\s+{_identifier_pattern('rtree')}\s*\(\s*{_RTREE_COLUMNS}\s*\)\s*",
        sql,
        flags=re.IGNORECASE | re.ASCII,
    )


def _check_catalog(db):
    # table_list also prepares queries against views to discover their columns.
    # Introspect only ordinary table declarations and recognize RTree backing names directly.
    trees = set()
    columns = {}
    foreign_tables = set()
    views = set()
    for name, kind, sql in db.execute(
        "SELECT name,type,sql FROM main.sqlite_schema WHERE type IN ('table','view')"
    ):
        if kind == "view":
            key = _key(name)
            if key.startswith(("gpkg_", "gpkgext_")):
                raise SchemaPolicyError(
                    f"GeoPackage metadata must not be a view: {name}"
                )
            views.add(key)
            continue
        if not re.match(r"CREATE\s+TABLE\s", sql, flags=re.IGNORECASE | re.ASCII):
            if not _standard_rtree(name, sql):
                raise SchemaPolicyError(f"Unsupported table declaration: {name}")
            trees.add(_key(name))
            continue
        literal = "'" + name.replace("'", "''") + "'"
        fields = list(db.execute(f"PRAGMA main.table_xinfo({literal})"))
        if not fields or any(field[6] != 0 for field in fields):
            raise SchemaPolicyError(
                f"Generated or hidden columns are not supported: {name}"
            )
        key = _key(name)
        if not key.startswith("sqlite_"):
            columns[key] = {_key(field[1]) for field in fields}
        foreign_tables.update(
            _key(row[2])
            for row in db.execute(f"PRAGMA main.foreign_key_list({literal})")
        )

    backing_suffixes = ("_node", "_rowid", "_parent")
    for tree in trees:
        for suffix in backing_suffixes:
            backing = tree + suffix
            if backing in trees:
                raise SchemaPolicyError("RTree backing tables must be ordinary tables")
            columns.pop(backing, None)

    if not {"gpkg_spatial_ref_sys", "gpkg_contents"} <= columns.keys():
        raise SchemaPolicyError(
            "At least one of the required GeoPackage tables, gpkg_spatial_ref_sys or gpkg_contents, is missing"
        )
    # No metadata-directed SELECT: resolve references against the physical catalog.
    if not foreign_tables <= columns.keys():
        raise SchemaPolicyError("Foreign keys must reference ordinary tables")
    for (table,) in db.execute("SELECT table_name FROM main.gpkg_contents NOT INDEXED"):
        if _key(table) not in columns:
            raise SchemaPolicyError("gpkg_contents must reference an ordinary table")
    if views and "gpkgext_relations" in columns:
        for (table,) in db.execute(
            "SELECT mapping_table_name FROM main.gpkgext_relations NOT INDEXED"
        ):
            if _key(table) in views:
                raise SchemaPolicyError("Relationship mapping tables must not be views")
    expected_trees = set()
    if "gpkg_geometry_columns" in columns:
        for table, column in db.execute(
            "SELECT table_name,column_name FROM main.gpkg_geometry_columns NOT INDEXED"
        ):
            if _key(column) not in columns.get(_key(table), ()):
                raise SchemaPolicyError(
                    "Geometry metadata must reference a stored column of an ordinary table"
                )
            expected_trees.add(f"rtree_{_key(table)}_{_key(column)}")
    if "gpkg_extensions" in columns:
        for table, column in db.execute(
            "SELECT table_name,column_name FROM main.gpkg_extensions NOT INDEXED "
            "WHERE extension_name='gpkg_rtree_index'"
        ):
            expected_trees.add(f"rtree_{_key(table)}_{_key(column)}")
    if not trees <= expected_trees:
        raise SchemaPolicyError(
            "RTree does not correspond to GeoPackage spatial metadata"
        )
    if any(
        tree + suffix in views
        for tree in expected_trees
        for suffix in ("", *backing_suffixes)
    ):
        raise SchemaPolicyError("RTree indexes and backing tables must not be views")


def check_schema(path):
    if sqlite3.sqlite_version_info < (3, 37, 0):
        raise SchemaPolicyError("GeoPackage preflight requires SQLite 3.37 or newer")
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        if hasattr(db, "setconfig"):
            db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION, False)
        elif hasattr(db, "enable_load_extension"):
            db.enable_load_extension(False)
        # A fresh SQLite connection disables extension loading by default, also
        # on Python builds compiled without the load-extension API.
        for pragma, value in (("trusted_schema", 0), ("query_only", 1)):
            db.execute(f"PRAGMA {pragma}={value}")
            if db.execute(f"PRAGMA {pragma}").fetchone() != (value,):
                raise SchemaPolicyError(f"SQLite preflight cannot enforce {pragma}")
        _check_catalog(db)
