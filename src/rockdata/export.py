"""Graph exports: Neo4j Cypher scripts and a generic JSON dump.

The exports read the snapshot (``out_dir/rockdata.db``) in read-only mode
and write into ``out_dir/exports/``:

* ``graph.json`` — every graph table as a list of row dicts,
* ``neo4j_tasks.cypher`` — ``:Task`` nodes, ``HAS_SLOT`` links to ``:Table``
  and ``TASK_DEPENDS`` edges,
* ``neo4j_lineage.cypher`` — ``:Table``/``:Column`` nodes (columns keyed by
  ``field_key``) with ``TABLE_LINEAGE`` and ``COLUMN_LINEAGE`` edges.

Joins and other MDL-only relationships are intentionally not exported: they
belong to the semantic layer, not the graph.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

GRAPH_TABLES = (
    "tasks",
    "task_slots",
    "task_deps",
    "tables",
    "columns",
    "table_lineage",
    "column_lineage",
    "conflicts",
    "unparsed_sql",
)

_TASK_NODE_FIELDS = (
    "name",
    "project",
    "path",
    "datasource",
    "language",
    "source_file",
)

_TABLE_NODE_FIELDS = (
    "datasource",
    "catalog",
    "schema_name",
    "name",
)

_COLUMN_NODE_FIELDS = (
    "column_name",
    "data_type",
)


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _read_graph(db_path: Path) -> dict[str, list[dict]]:
    """Read every graph table (read-only) as a list of row dicts."""
    conn = _connect_ro(db_path)
    try:
        return {
            table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
            for table in GRAPH_TABLES
        }
    finally:
        conn.close()


def _escape(value: str) -> str:
    """Escape a Cypher single-quoted string literal body."""
    return (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _lit(value) -> str:
    return "'" + _escape("" if value is None else str(value)) + "'"


def _set_clause(alias: str, row: dict, fields: tuple[str, ...]) -> str:
    parts = _set_clause_values(alias, row, fields)
    return f" SET {', '.join(parts)}" if parts else ""


def _set_clause_values(alias: str, row: dict, fields: tuple[str, ...]) -> list[str]:
    return [
        f"{alias}.{f} = {_lit(row.get(f))}" for f in fields if row.get(f) is not None
    ]


def export_json(out_dir: Path) -> Path:
    """Write ``out_dir/exports/graph.json`` with every graph table."""
    db_path = Path(out_dir) / "rockdata.db"
    graph = _read_graph(db_path)
    export_dir = Path(out_dir) / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    json_path = export_dir / "graph.json"
    json_path.write_text(
        json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return json_path


def _tasks_cypher(graph: dict[str, list[dict]]) -> str:
    lines: list[str] = []
    for task in graph["tasks"]:
        lines.append(
            f"MERGE (t:Task {{task_id: {_lit(task['task_id'])}}})"
            f"{_set_clause('t', task, _TASK_NODE_FIELDS)};"
        )
    for slot in graph["task_slots"]:
        props = [
            f"slot_type: {_lit(slot['slot_type'])}",
            f"is_intermediate: {int(slot['is_intermediate'] or 0)}",
            f"ordinal: {int(slot['ordinal'] or 0)}",
        ]
        lines.append(
            f"MATCH (t:Task {{task_id: {_lit(slot['task_id'])}}})"
            f" MERGE (tb:Table {{table_id: {_lit(slot['table_id'])}}})"
            f" MERGE (t)-[:HAS_SLOT {{ {', '.join(props)} }}]->(tb);"
        )
    for dep in graph["task_deps"]:
        lines.append(
            f"MATCH (a:Task {{task_id: {_lit(dep['from_task_id'])}}}),"
            f" (b:Task {{task_id: {_lit(dep['to_task_id'])}}})"
            f" MERGE (a)-[:TASK_DEPENDS {{dep_type: {_lit(dep['dep_type'])}}}]->(b);"
        )
    return "\n".join(lines) + "\n" if lines else ""


def _field_key(table_id: str, column_name: str) -> str:
    return f"{table_id}.{column_name}"


def _lineage_cypher(graph: dict[str, list[dict]]) -> str:
    lines: list[str] = []
    for table in graph["tables"]:
        parts = [f"t.is_intermediate = {int(table['is_intermediate'] or 0)}"]
        parts.extend(_set_clause_values("t", table, _TABLE_NODE_FIELDS + ("description",)))
        set_clause = f" SET {', '.join(parts)}"
        lines.append(
            f"MERGE (t:Table {{table_id: {_lit(table['table_id'])}}}){set_clause};"
        )
    for column in graph["columns"]:
        parts = [
            f"c.ordinal = {int(column['ordinal'] or 0)}",
            f"c.is_canonical = {int(column['is_canonical'] or 0)}",
        ]
        parts.extend(
            _set_clause_values("c", column, _COLUMN_NODE_FIELDS + ("description",))
        )
        set_clause = f" SET {', '.join(parts)}"
        lines.append(
            f"MERGE (t:Table {{table_id: {_lit(column['table_id'])}}})"
            f" MERGE (c:Column {{field_key: {_lit(_field_key(column['table_id'], column['column_name']))}}})"
            f"{set_clause};"
        )
    for edge in graph["table_lineage"]:
        lines.append(
            f"MATCH (a:Table {{table_id: {_lit(edge['from_table_id'])}}}),"
            f" (b:Table {{table_id: {_lit(edge['to_table_id'])}}})"
            f" MERGE (a)-[:TABLE_LINEAGE {{task_id: {_lit(edge['task_id'])},"
            f" source: {_lit(edge['source'])},"
            f" verification: {_lit(edge['verification'])}}}]->(b);"
        )
    for edge in graph["column_lineage"]:
        lines.append(
            f"MATCH (a:Column {{field_key: {_lit(_field_key(edge['from_table_id'], edge['from_column']))}}}),"
            f" (b:Column {{field_key: {_lit(_field_key(edge['to_table_id'], edge['to_column']))}}})"
            f" MERGE (a)-[:COLUMN_LINEAGE {{task_id: {_lit(edge['task_id'])},"
            f" expression: {_lit(edge['expression'])},"
            f" expr_description: {_lit(edge['expr_description'])},"
            f" source: {_lit(edge['source'])},"
            f" verification: {_lit(edge['verification'])}}}]->(b);"
        )
    return "\n".join(lines) + "\n" if lines else ""


def export_cypher(out_dir: Path) -> list[Path]:
    """Write ``neo4j_tasks.cypher`` and ``neo4j_lineage.cypher`` into exports/."""
    db_path = Path(out_dir) / "rockdata.db"
    graph = _read_graph(db_path)
    export_dir = Path(out_dir) / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    tasks_path = export_dir / "neo4j_tasks.cypher"
    tasks_path.write_text(_tasks_cypher(graph), encoding="utf-8")
    lineage_path = export_dir / "neo4j_lineage.cypher"
    lineage_path.write_text(_lineage_cypher(graph), encoding="utf-8")
    return [tasks_path, lineage_path]
