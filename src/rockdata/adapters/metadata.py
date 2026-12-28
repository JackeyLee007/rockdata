"""Text table metadata adapter.

Loads table and column metadata from local text files: Spark/Hive DDL
(``.sql``/``.ddl``), JSON documents and CSV sheets. Table names go through
:func:`rockdata.ids.normalize_table_id` so abbreviated references are
completed with the project defaults. When the same table (or the same
column of the same table) appears in several files, later non-empty fields
override earlier ones, so sources can be layered (e.g. DDL for structure,
JSON/CSV for business comments).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import sqlglot
from sqlglot import exp

from rockdata.config import ProjectDefaults
from rockdata.ids import InvalidTableId, TableId, normalize_table_id
from rockdata.models import ColumnMeta, MetadataLoadResult, TableMeta

_DDL_SUFFIXES = {".sql", ".ddl"}
_METADATA_SUFFIXES = (".sql", ".ddl", ".json", ".csv")

_CSV_COLUMNS = ("table", "column", "type", "comment", "table_comment")


def load_metadata_files(
    paths: list[Path], defaults: ProjectDefaults
) -> MetadataLoadResult:
    """Load table metadata from files or directories.

    Each entry of ``paths`` may be a single metadata file or a directory
    that is walked recursively for ``.sql/.ddl/.json/.csv`` files (sorted
    for deterministic merge order). The result's ``tables`` dict is keyed
    by the four-part ``str(TableId)``; unreadable or unparsable inputs are
    reported in ``errors`` and never raised.
    """
    tables: dict[str, TableMeta] = {}
    errors: list[str] = []
    for path in _expand_paths(paths, errors):
        _load_file(path, defaults, tables, errors)
    return MetadataLoadResult(tables=tables, errors=errors)


def _expand_paths(paths: list[Path], errors: list[str]) -> list[Path]:
    files: list[Path] = []
    for entry in paths:
        entry = Path(entry)
        if entry.is_dir():
            found = [
                p
                for p in entry.rglob("*")
                if p.is_file() and p.suffix.lower() in _METADATA_SUFFIXES
            ]
            files.extend(sorted(found))
        elif entry.is_file():
            files.append(entry)
        else:
            errors.append(f"metadata path not found: {entry}")
    return files


def _load_file(
    path: Path,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
) -> None:
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{path}: cannot read file: {exc}")
        return
    try:
        if suffix in _DDL_SUFFIXES:
            _parse_ddl(path, text, defaults, tables, errors)
        elif suffix == ".json":
            _parse_json(path, text, defaults, tables, errors)
        elif suffix == ".csv":
            _parse_csv(path, text, defaults, tables, errors)
        else:
            errors.append(f"{path}: unsupported metadata extension {suffix!r}")
    except Exception as exc:  # noqa: BLE001 - record, never raise
        errors.append(f"{path}: unexpected parse failure: {exc}")


def _parse_ddl(
    path: Path,
    text: str,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
) -> None:
    try:
        statements = sqlglot.parse(text, read="spark")
    except sqlglot.errors.ParseError as exc:
        errors.append(f"{path}: SQL parse error: {exc}")
        return
    parsed_any = False
    for statement in statements:
        if statement is None:
            continue
        for create in statement.find_all(exp.Create):
            if (create.kind or "").upper() != "TABLE":
                continue
            parsed_any = True
            _load_ddl_create(path, create, defaults, tables, errors)
    if not parsed_any:
        errors.append(f"{path}: no CREATE TABLE statement found")


def _load_ddl_create(
    path: Path,
    create: exp.Create,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
) -> None:
    target = create.this
    schema = target if isinstance(target, exp.Schema) else None
    table_expr = target.this if schema is not None else target
    if not isinstance(table_expr, exp.Table):
        errors.append(f"{path}: unrecognised CREATE TABLE target: {create.sql()!r}")
        return

    parts = [table_expr.catalog, table_expr.db, table_expr.name]
    raw_name = ".".join(p for p in parts if p)
    try:
        table_id = normalize_table_id(raw_name, defaults)
    except InvalidTableId as exc:
        errors.append(f"{path}: invalid table name {raw_name!r}: {exc}")
        return

    description = _ddl_comment(create)
    columns = (
        [
            _column_meta(cd)
            for cd in schema.expressions
            if isinstance(cd, exp.ColumnDef)
        ]
        if schema is not None
        else []
    )
    _merge_table(tables, table_id, description, columns)


def _column_meta(cd: exp.ColumnDef) -> ColumnMeta:
    kind = cd.args.get("kind")
    type_name = kind.sql(dialect="spark") if kind is not None else ""
    comment = ""
    constraint = cd.find(exp.CommentColumnConstraint)
    if constraint is not None and isinstance(constraint.this, exp.Literal):
        comment = str(constraint.this.this)
    return ColumnMeta(name=cd.name, type=type_name, comment=comment)


def _ddl_comment(create: exp.Create) -> str:
    properties = create.args.get("properties")
    if properties is None:
        return ""
    for prop in properties.find_all(exp.SchemaCommentProperty):
        if isinstance(prop.this, exp.Literal):
            return str(prop.this.this)
    return ""


def _parse_json(
    path: Path,
    text: str,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
) -> None:
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"{path}: invalid JSON: {exc}")
        return
    if isinstance(doc, dict):
        entries = doc.get("tables")
    else:
        entries = doc
    if not isinstance(entries, list):
        errors.append(f"{path}: JSON metadata must be a list or {{'tables': [...]}}")
        return
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"{path}: tables[{index}] is not an object")
            continue
        raw_name = str(entry.get("table") or "")
        if not raw_name:
            errors.append(f"{path}: tables[{index}] missing 'table'")
            continue
        try:
            table_id = normalize_table_id(raw_name, defaults)
        except InvalidTableId as exc:
            errors.append(f"{path}: invalid table name {raw_name!r}: {exc}")
            continue
        description = str(entry.get("description") or "")
        columns: list[ColumnMeta] = []
        raw_columns = entry.get("columns")
        if raw_columns is not None:
            if not isinstance(raw_columns, list):
                errors.append(f"{path}: tables[{index}].columns is not a list")
                continue
            for col in raw_columns:
                if not isinstance(col, dict) or not col.get("name"):
                    errors.append(
                        f"{path}: tables[{index}] has a column missing 'name'"
                    )
                    continue
                columns.append(
                    ColumnMeta(
                        name=str(col["name"]),
                        type=str(col.get("type") or ""),
                        comment=str(col.get("comment") or ""),
                    )
                )
        _merge_table(tables, table_id, description, columns)


def _parse_csv(
    path: Path,
    text: str,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
) -> None:
    reader = csv.DictReader(text.splitlines())
    fieldnames = reader.fieldnames or []
    if not set(_CSV_COLUMNS).issubset(fieldnames):
        errors.append(
            f"{path}: CSV header must contain {list(_CSV_COLUMNS)}, got {fieldnames}"
        )
        return
    for row in reader:
        raw_name = (row.get("table") or "").strip()
        column_name = (row.get("column") or "").strip()
        if not raw_name or not column_name:
            errors.append(f"{path}: CSV row missing table or column: {dict(row)!r}")
            continue
        try:
            table_id = normalize_table_id(raw_name, defaults)
        except InvalidTableId as exc:
            errors.append(f"{path}: invalid table name {raw_name!r}: {exc}")
            continue
        column = ColumnMeta(
            name=column_name,
            type=(row.get("type") or "").strip(),
            comment=(row.get("comment") or "").strip(),
        )
        description = (row.get("table_comment") or "").strip()
        _merge_table(tables, table_id, description, [column])


def _merge_table(
    tables: dict[str, TableMeta],
    table_id: TableId,
    description: str,
    columns: list[ColumnMeta],
) -> None:
    key = str(table_id)
    existing = tables.get(key)
    if existing is None:
        tables[key] = TableMeta(
            table_id=table_id,
            description=description,
            columns=[ColumnMeta(c.name, c.type, c.comment) for c in columns],
        )
        return
    if description:
        existing.description = description
    by_name = {c.name.lower(): c for c in existing.columns}
    for column in columns:
        current = by_name.get(column.name.lower())
        if current is None:
            current = ColumnMeta(column.name, column.type, column.comment)
            existing.columns.append(current)
            by_name[current.name.lower()] = current
        else:
            if column.type:
                current.type = column.type
            if column.comment:
                current.comment = column.comment
