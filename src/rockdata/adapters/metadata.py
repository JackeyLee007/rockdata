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
import hashlib
import json
import re
from pathlib import Path

import sqlglot
from sqlglot import exp

from rockdata.config import ProjectDefaults
from rockdata.ids import (
    InvalidTableId,
    TableId,
    normalize_table_id,
    table_id_from_str,
)
from rockdata.models import ColumnMeta, MetadataLoadResult, TableMeta

_DDL_SUFFIXES = {".sql", ".ddl"}
_METADATA_SUFFIXES = (".sql", ".ddl", ".json", ".csv")
SYNCED_METADATA_DIRNAME = "synced-metadata"
_METADATA_CACHE_VERSION = "1"

_CSV_COLUMNS = ("table", "column", "type", "comment", "table_comment")

_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:EXTERNAL\s+|TEMPORARY\s+|TEMP\s+)?TABLE\b",
    re.IGNORECASE,
)
_ERROR_LINE_RE = re.compile(r"Line (\d+)")


def _mask_sql(text: str) -> str:
    """Blank out string literals and comments while preserving line breaks."""
    chars = list(text)
    n = len(text)
    i = 0
    quote: str | None = None
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if quote is not None:
            if ch == "\\" and quote == "'" and i + 1 < n:
                if ch != "\n":
                    chars[i] = " "
                if nxt != "\n":
                    chars[i + 1] = " "
                i += 2
                continue
            if ch == quote:
                if nxt == quote:
                    chars[i] = chars[i + 1] = " "
                    i += 2
                    continue
                quote = None
            if ch != "\n":
                chars[i] = " "
            i += 1
            continue
        if ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                chars[i] = " "
                i += 1
            continue
        if ch == "/" and nxt == "*":
            chars[i] = chars[i + 1] = " "
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    chars[i] = chars[i + 1] = " "
                    i += 2
                    break
                if text[i] != "\n":
                    chars[i] = " "
                i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            chars[i] = " "
            i += 1
            continue
        i += 1
    return "".join(chars)


def _split_ddl_statements(text: str) -> list[tuple[int, str]]:
    """Split DDL text into ``(start_line, statement)`` pairs.

    Statements normally end with ``;`` but some exports omit it, so a new
    top-level ``CREATE TABLE`` also starts a new statement. Semicolons and
    keywords inside strings/comments are ignored.
    """
    masked = _mask_sql(text)
    events: list[tuple[int, int]] = []
    for match in _CREATE_TABLE_RE.finditer(masked):
        events.append((match.start(), 0))
    for index, ch in enumerate(masked):
        if ch == ";":
            events.append((index, 1))
    events.sort()

    statements: list[tuple[int, str]] = []
    start: int | None = None
    for position, kind in events:
        if kind == 0:
            if start is not None:
                raw = text[start:position].strip()
                if raw:
                    statements.append(
                        (text.count("\n", 0, start) + 1, raw)
                    )
            start = position
        elif start is not None:
            raw = text[start:position].strip()
            if raw:
                statements.append((text.count("\n", 0, start) + 1, raw))
            start = None
    if start is not None:
        raw = text[start:].strip()
        if raw:
            statements.append((text.count("\n", 0, start) + 1, raw))
    return statements


def _statement_error_line(start_line: int, exc: Exception) -> int:
    match = _ERROR_LINE_RE.search(str(exc))
    if match:
        return start_line + int(match.group(1)) - 1
    return start_line


def _metadata_cache_fingerprint(
    kind: str, defaults: ProjectDefaults, payload: str
) -> str:
    """Per-table-definition cache key: raw definition + parse context."""
    blob = json.dumps(
        {
            "version": _METADATA_CACHE_VERSION,
            "kind": kind,
            "defaults": {
                "datasource": defaults.datasource,
                "catalog": defaults.catalog,
                "schema": defaults.schema,
            },
            "payload": payload,
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _encode_contributions(
    items: list[tuple[TableId, str, list[ColumnMeta]]],
) -> str:
    return json.dumps(
        [
            {
                "table": str(table_id),
                "description": description,
                "columns": [
                    {"name": c.name, "type": c.type, "comment": c.comment}
                    for c in columns
                ],
            }
            for table_id, description, columns in items
        ],
        ensure_ascii=False,
    )


def _decode_contributions(
    text: str,
) -> list[tuple[TableId, str, list[ColumnMeta]]]:
    return [
        (
            table_id_from_str(item["table"]),
            str(item.get("description") or ""),
            [
                ColumnMeta(
                    str(c.get("name") or ""),
                    str(c.get("type") or ""),
                    str(c.get("comment") or ""),
                )
                for c in item.get("columns") or []
            ],
        )
        for item in json.loads(text)
    ]


def _apply_unit(
    tables: dict[str, TableMeta],
    unit_tables: dict[str, TableMeta],
) -> None:
    for meta in unit_tables.values():
        _merge_table(tables, meta.table_id, meta.description, meta.columns)


def _apply_cached(
    tables: dict[str, TableMeta],
    payload: str,
) -> int:
    unit = _decode_contributions(payload)
    for table_id, description, columns in unit:
        _merge_table(tables, table_id, description, columns)
    return len(unit)


def load_metadata_files(
    paths: list[Path],
    defaults: ProjectDefaults,
    *,
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
) -> MetadataLoadResult:
    """Load table metadata from files or directories.

    Each entry of ``paths`` may be a single metadata file or a directory
    that is walked recursively for ``.sql/.ddl/.json/.csv`` files (sorted
    for deterministic merge order). The result's ``tables`` dict is keyed
    by the four-part ``str(TableId)``; unreadable or unparsable inputs are
    reported in ``errors`` and never raised.

    ``cache`` maps per-table-definition fingerprints to serialized parsed
    contributions; matching definitions are restored without re-parsing
    their metadata. ``fresh_cache`` (when given) collects every entry used
    or produced by this load, for persistence.
    """
    tables: dict[str, TableMeta] = {}
    errors: list[str] = []
    for path in _expand_paths(paths, errors):
        _load_file(
            path, defaults, tables, errors, cache, fresh_cache
        )
    return MetadataLoadResult(tables=tables, errors=errors)


def synced_metadata_dir(output_dir: Path) -> Path:
    """Directory holding per-table Data Map metadata synced by the CLI."""
    return Path(output_dir) / SYNCED_METADATA_DIRNAME


def load_synced_metadata(
    sync_dir: Path,
    defaults: ProjectDefaults,
    *,
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
) -> MetadataLoadResult:
    """Load ``synced-metadata/*.json`` files (empty result if dir absent)."""
    sync_dir = Path(sync_dir)
    if not sync_dir.is_dir():
        return MetadataLoadResult(tables={}, errors=[])
    return load_metadata_files(
        [sync_dir], defaults, cache=cache, fresh_cache=fresh_cache
    )


def merge_synced_metadata(
    base: MetadataLoadResult, synced: MetadataLoadResult
) -> set[str]:
    """Apply synced metadata onto ``base`` with full column replacement.

    For tables present in ``synced`` their column list becomes authoritative
    (ordered as stored in the sync JSON). A non-empty synced table
    description overrides the description from configured metadata sources;
    an empty synced description keeps the previous description. Returns the
    set of table ids whose column list was replaced.
    """
    replaced: set[str] = set()
    for key, meta in synced.tables.items():
        replaced.add(key)
        existing = base.tables.get(key)
        if existing is None:
            base.tables[key] = TableMeta(
                table_id=meta.table_id,
                description=meta.description,
                columns=[
                    ColumnMeta(c.name, c.type, c.comment) for c in meta.columns
                ],
            )
            continue
        if meta.description:
            existing.description = meta.description
        existing.columns = [
            ColumnMeta(c.name, c.type, c.comment) for c in meta.columns
        ]
    base.errors.extend(synced.errors)
    return replaced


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
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
) -> None:
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{path}: cannot read file: {exc}")
        return
    try:
        if suffix in _DDL_SUFFIXES:
            _parse_ddl(path, text, defaults, tables, errors, cache, fresh_cache)
        elif suffix == ".json":
            _parse_json(path, text, defaults, tables, errors, cache, fresh_cache)
        elif suffix == ".csv":
            _parse_csv(path, text, defaults, tables, errors, cache, fresh_cache)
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
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
) -> None:
    parsed_any = False
    had_failure = False
    for start_line, raw in _split_ddl_statements(text):
        fingerprint = _metadata_cache_fingerprint("ddl", defaults, raw)
        if cache is not None and fingerprint in cache:
            payload = cache[fingerprint]
            if fresh_cache is not None:
                fresh_cache[fingerprint] = payload
            if _apply_cached(tables, payload):
                parsed_any = True
            continue
        unit_tables: dict[str, TableMeta] = {}
        unit_errors: list[str] = []
        try:
            statement = sqlglot.parse_one(raw, read="spark")
        except sqlglot.errors.SqlglotError as exc:
            had_failure = True
            line = _statement_error_line(start_line, exc)
            first_line = str(exc).splitlines()[0]
            errors.append(f"{path}:{line}: SQL parse error: {first_line}")
            continue
        if isinstance(statement, exp.Command):
            had_failure = True
            errors.append(
                f"{path}:{start_line}: unsupported SQL syntax"
            )
            continue
        for create in statement.find_all(exp.Create):
            if (create.kind or "").upper() != "TABLE":
                continue
            parsed_any = True
            _load_ddl_create(path, create, defaults, unit_tables, unit_errors)
        errors.extend(unit_errors)
        _apply_unit(tables, unit_tables)
        if not unit_errors and fresh_cache is not None:
            fresh_cache[fingerprint] = _encode_contributions(
                [
                    (meta.table_id, meta.description, meta.columns)
                    for meta in unit_tables.values()
                ]
            )
    if not parsed_any and not had_failure:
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
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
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
        canonical = json.dumps(
            entry, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        fingerprint = _metadata_cache_fingerprint("json", defaults, canonical)
        if cache is not None and fingerprint in cache:
            payload = cache[fingerprint]
            if fresh_cache is not None:
                fresh_cache[fingerprint] = payload
            _apply_cached(tables, payload)
            continue
        unit_tables: dict[str, TableMeta] = {}
        unit_errors: list[str] = []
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
                    unit_errors.append(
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
        errors.extend(unit_errors)
        _merge_table(unit_tables, table_id, description, columns)
        _apply_unit(tables, unit_tables)
        if not unit_errors and fresh_cache is not None:
            meta = next(iter(unit_tables.values()))
            fresh_cache[fingerprint] = _encode_contributions(
                [(meta.table_id, meta.description, meta.columns)]
            )


def _parse_csv(
    path: Path,
    text: str,
    defaults: ProjectDefaults,
    tables: dict[str, TableMeta],
    errors: list[str],
    cache: dict[str, str] | None = None,
    fresh_cache: dict[str, str] | None = None,
) -> None:
    reader = csv.DictReader(text.splitlines())
    fieldnames = reader.fieldnames or []
    if not set(_CSV_COLUMNS).issubset(fieldnames):
        errors.append(
            f"{path}: CSV header must contain {list(_CSV_COLUMNS)}, got {fieldnames}"
        )
        return
    groups: dict[str, list[dict]] = {}
    for row in reader:
        raw_name = (row.get("table") or "").strip()
        column_name = (row.get("column") or "").strip()
        if not raw_name or not column_name:
            errors.append(f"{path}: CSV row missing table or column: {dict(row)!r}")
            continue
        groups.setdefault(raw_name, []).append(dict(row))
    for raw_name, rows in groups.items():
        canonical = json.dumps(
            rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        fingerprint = _metadata_cache_fingerprint(
            "csv", defaults, f"{raw_name}\n{canonical}"
        )
        if cache is not None and fingerprint in cache:
            payload = cache[fingerprint]
            if fresh_cache is not None:
                fresh_cache[fingerprint] = payload
            _apply_cached(tables, payload)
            continue
        unit_tables: dict[str, TableMeta] = {}
        unit_errors: list[str] = []
        for row in rows:
            column_name = (row.get("column") or "").strip()
            try:
                table_id = normalize_table_id(raw_name, defaults)
            except InvalidTableId as exc:
                unit_errors.append(
                    f"{path}: invalid table name {raw_name!r}: {exc}"
                )
                break
            column = ColumnMeta(
                name=column_name,
                type=(row.get("type") or "").strip(),
                comment=(row.get("comment") or "").strip(),
            )
            description = (row.get("table_comment") or "").strip()
            _merge_table(unit_tables, table_id, description, [column])
        errors.extend(unit_errors)
        _apply_unit(tables, unit_tables)
        if not unit_errors and fresh_cache is not None and unit_tables:
            meta = next(iter(unit_tables.values()))
            fresh_cache[fingerprint] = _encode_contributions(
                [(meta.table_id, meta.description, meta.columns)]
            )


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
