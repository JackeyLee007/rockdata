"""Semantic overlay application and pending-semantics reporting.

:func:`apply_semantic_overlay` merges the loaded overlay descriptions
into the assembled snapshot rows so that human/LLM semantics (source
``llm``/``human``) override metadata-derived ones (source ``metadata``)
before the MDL layers, conflicts and the SQLite snapshot are written.

:func:`pending_semantics` reports, for a set of fnmatch table patterns,
which descriptions are still missing so an agent can fill the overlay
only for the tables a user asked about. Everything is local and
deterministic: no network or LLM calls.
"""

from __future__ import annotations

import fnmatch
import sqlite3
from dataclasses import replace
from pathlib import Path

from rockdata.config import ProjectDefaults
from rockdata.mdl import MdlOverlay
from rockdata.models import ColumnLineageRow, ColumnRow, TableRow

#: Sources that count as "described" for pending-semantics purposes.
DESCRIBED_SOURCES = ("llm", "human")

_QUOTES = ('"', "`")


def _unquote(name: str) -> str:
    """Strip one level of double-quote/backtick identifier quoting.

    sqlglot may emit quoted identifiers in column-lineage column names
    (e.g. ``"amt"`` or `` `amt` ``) depending on schema qualification;
    overlay keys are written unquoted, so both sides are normalized
    before matching.
    """
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in _QUOTES:
        return name[1:-1]
    return name


def _norm_field(key: str) -> str:
    """Normalize a ``table.column`` field key for matching.

    The table part is lowercased as-is; the column part additionally has
    one level of identifier quoting stripped.
    """
    table_part, _, column = key.rpartition(".")
    if not table_part or not column:
        return key.lower()
    return f"{table_part.lower()}.{_unquote(column).lower()}"


def apply_semantic_overlay(
    *,
    tables: list[TableRow],
    columns: list[ColumnRow],
    column_lineage: list[ColumnLineageRow],
    overlay: MdlOverlay,
) -> tuple[list[TableRow], list[ColumnRow], list[ColumnLineageRow]]:
    """Merge overlay descriptions into copies of the snapshot rows.

    Overlay table descriptions override ``description``/
    ``description_source``; column descriptions do the same, keyed by the
    normalized field key; each column-lineage row whose endpoints match a
    transform's ``from_field``/``to_field`` receives that transform's
    ``description``/``source`` (when several transforms match, the last
    one wins). Rows without an overlay entry keep their metadata-derived
    descriptions; the inputs are never mutated.
    """
    column_descriptions = {
        _norm_field(key): value for key, value in overlay.column_descriptions.items()
    }
    transforms = [
        (_norm_field(t.from_field), _norm_field(t.to_field), t)
        for t in overlay.transforms
    ]

    new_tables: list[TableRow] = []
    for row in tables:
        entry = overlay.table_descriptions.get(row.table_id)
        if entry is not None:
            row = replace(
                row, description=entry[0], description_source=entry[1]
            )
        new_tables.append(row)

    new_columns: list[ColumnRow] = []
    for column in columns:
        key = _norm_field(f"{column.table_id}.{column.column_name}")
        entry = column_descriptions.get(key)
        if entry is not None:
            column = replace(
                column, description=entry[0], description_source=entry[1]
            )
        new_columns.append(column)

    new_lineage: list[ColumnLineageRow] = []
    for edge in column_lineage:
        from_key = _norm_field(f"{edge.from_table_id}.{edge.from_column}")
        to_key = _norm_field(f"{edge.to_table_id}.{edge.to_column}")
        match = None
        for from_field, to_field, transform in transforms:
            if from_field == from_key and to_field == to_key:
                match = transform  # last match wins
        if match is not None:
            edge = replace(
                edge,
                expr_description=match.description,
                expr_description_source=match.source,
            )
        new_lineage.append(edge)

    return new_tables, new_columns, new_lineage


def _matches_patterns(table_id: str, patterns: list[str]) -> bool:
    """True when the table id matches any pattern.

    Each pattern is lowercased and matched (fnmatch) against the full
    4-part id, ``schema.table`` and ``catalog.schema.table``.
    """
    parts = table_id.split(".")
    candidates = (
        [table_id]
        if len(parts) < 3
        else [table_id, f"{parts[-2]}.{parts[-1]}", ".".join(parts[-3:])]
    )
    lowered = [candidate.lower() for candidate in candidates]
    return any(
        fnmatch.fnmatchcase(candidate, pattern.lower())
        for candidate in lowered
        for pattern in patterns
    )


def _field_key(table_id: str, column: str) -> str:
    """Full field key for reporting, with identifier quoting stripped."""
    return f"{table_id}.{_unquote(column)}"


def pending_semantics(
    out_dir: Path, defaults: ProjectDefaults, table_patterns: list[str]
) -> dict:
    """Report missing semantics for the tables matching ``table_patterns``.

    Opens ``out_dir/rockdata.db`` and considers only tables whose id
    matches an fnmatch pattern (4-part id, ``schema.table`` or
    ``catalog.schema.table``; patterns are lowercased). A table is
    *pending* when its description source is not ``llm``/``human``, or
    any of its columns' is not, or any column-lineage row targeting the
    table lacks an expression description. The result lists pending
    tables (sorted by table id, columns in DB ordinal order) and the
    pending transforms (full field keys, deduplicated and sorted).
    """
    out_dir = Path(out_dir)
    db_path = out_dir / "rockdata.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"snapshot not found: {db_path}")

    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        table_rows = conn.execute(
            "SELECT table_id, description, description_source FROM tables"
        ).fetchall()
        column_rows = conn.execute(
            "SELECT table_id, column_name, data_type, ordinal, description,"
            " description_source FROM columns ORDER BY table_id, ordinal, column_name"
        ).fetchall()
        lineage_rows = conn.execute(
            "SELECT from_table_id, from_column, to_table_id, to_column, expression,"
            " expr_description, expr_description_source FROM column_lineage"
        ).fetchall()
    finally:
        conn.close()

    columns_by_table: dict[str, list[sqlite3.Row]] = {}
    for column in column_rows:
        columns_by_table.setdefault(column["table_id"], []).append(column)
    lineage_by_target: dict[str, list[sqlite3.Row]] = {}
    for edge in lineage_rows:
        lineage_by_target.setdefault(edge["to_table_id"], []).append(edge)

    tables_out: list[dict] = []
    transforms: dict[tuple[str, str, str], dict] = {}
    for row in sorted(table_rows, key=lambda r: r["table_id"]):
        table_id = row["table_id"]
        if not _matches_patterns(table_id, table_patterns):
            continue
        missing_columns = [
            {
                "name": column["column_name"],
                "type": column["data_type"],
                "description": column["description"],
            }
            for column in columns_by_table.get(table_id, [])
            if column["description_source"] not in DESCRIBED_SOURCES
        ]
        missing_edges = [
            edge
            for edge in lineage_by_target.get(table_id, [])
            if edge["expr_description_source"] not in DESCRIBED_SOURCES
        ]
        if (
            row["description_source"] not in DESCRIBED_SOURCES
            or missing_columns
            or missing_edges
        ):
            tables_out.append(
                {
                    "table_id": table_id,
                    "description": row["description"],
                    "columns": missing_columns,
                }
            )
            for edge in missing_edges:
                entry = {
                    "from_field": _field_key(
                        edge["from_table_id"], edge["from_column"]
                    ),
                    "to_field": _field_key(table_id, edge["to_column"]),
                    "expression": edge["expression"],
                    "description": edge["expr_description"],
                }
                key = (
                    entry["from_field"],
                    entry["to_field"],
                    entry["expression"],
                )
                transforms.setdefault(key, entry)

    return {
        "tables": tables_out,
        "transforms": [
            transforms[key] for key in sorted(transforms)
        ],
    }
