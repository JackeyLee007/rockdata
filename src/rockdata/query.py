"""Read-only domain queries over the graph snapshot.

Every function locates the snapshot at ``out_dir / "rockdata.db"`` and opens
it read-only. Table and field references are normalized with the project
defaults before lookup; anything missing raises :class:`QueryError`.

Column names stored by the SQL lineage parser may carry surrounding quotes
or backticks (e.g. ``"amt"``). All column matching and every returned field
string is normalized: surrounding ``"`` / ```` ` ```` characters are
stripped and the name lowercased, so ``dwd.a.amt`` matches a stored
``"amt"`` lineage endpoint.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

from rockdata.config import ProjectDefaults
from rockdata.ids import (
    InvalidTableId,
    TableId,
    model_name,
    normalize_table_id,
    parse_field_ref,
)


class QueryError(LookupError):
    """Raised when the snapshot, a table, a field or a task is missing."""


_QUOTE_CHARS = "\"`"
_TRIM_CHARS = "\"`"  # characters stripped from stored column identifiers


def _norm_col(name: str) -> str:
    """Normalize a column identifier: drop surrounding quotes, lowercase."""
    s = (name or "").strip()
    while len(s) >= 2 and s[0] in _QUOTE_CHARS and s[-1] in _QUOTE_CHARS:
        s = s[1:-1].strip()
    return s.lower()


def _col_match_sql(column_sql: str) -> str:
    """SQL expression matching ``column_sql`` against a normalized name."""
    return f"lower(trim({column_sql}, '{_TRIM_CHARS}')) = ?"


def _connect(out_dir: Path) -> sqlite3.Connection:
    db_path = Path(out_dir) / "rockdata.db"
    if not db_path.is_file():
        raise QueryError(f"snapshot not found: {db_path} (run 'rockdata build' first)")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _norm_table(raw: str, defaults: ProjectDefaults) -> TableId:
    try:
        return normalize_table_id(raw, defaults)
    except InvalidTableId as exc:
        raise QueryError(str(exc)) from exc


def _norm_field(raw: str, defaults: ProjectDefaults) -> tuple[TableId, str]:
    try:
        table_id, column = parse_field_ref(raw, defaults)
    except InvalidTableId as exc:
        raise QueryError(str(exc)) from exc
    return table_id, _norm_col(column)


def _rows(conn: sqlite3.Connection, query: str, params: tuple) -> list[sqlite3.Row]:
    return conn.execute(query, params).fetchall()


def _bool(value: object) -> bool:
    return bool(value)


# ---------------------------------------------------------------------------
# table / field lookups
# ---------------------------------------------------------------------------


def show_table(out_dir: Path, table_ref: str, defaults: ProjectDefaults) -> dict:
    """Table details: columns, producing tasks and consuming tasks."""
    table_id = _norm_table(table_ref, defaults)
    key = str(table_id)
    conn = _connect(out_dir)
    try:
        table = _rows(
            conn,
            "SELECT table_id, datasource, catalog, schema_name, name, is_intermediate,"
            " description, description_source FROM tables WHERE table_id = ?",
            (key,),
        )
        if not table:
            raise QueryError(f"table not found: {key}")

        columns: list[dict] = []
        seen: set[str] = set()
        for row in _rows(
            conn,
            "SELECT column_name, data_type, ordinal, description, description_source,"
            " is_canonical FROM columns WHERE table_id = ?"
            " ORDER BY ordinal, column_name",
            (key,),
        ):
            normalized = _norm_col(row["column_name"])
            if normalized in seen:
                continue
            seen.add(normalized)
            columns.append(
                {
                    "table_id": key,
                    "column_name": normalized,
                    "data_type": row["data_type"],
                    "ordinal": row["ordinal"],
                    "description": row["description"],
                    "description_source": row["description_source"],
                    "is_canonical": _bool(row["is_canonical"]),
                }
            )

        def _tasks(slot_type: str) -> list[dict]:
            return [
                {
                    "task_id": row["task_id"],
                    "task_name": row["name"],
                    "slot_type": slot_type,
                    "ordinal": row["ordinal"],
                    "upstream_task_id": row["upstream_task_id"],
                }
                for row in _rows(
                    conn,
                    "SELECT ts.task_id, t.name, ts.ordinal, ts.upstream_task_id"
                    " FROM task_slots ts LEFT JOIN tasks t ON t.task_id = ts.task_id"
                    " WHERE ts.table_id = ? AND ts.slot_type = ?"
                    " ORDER BY ts.task_id, ts.ordinal",
                    (key, slot_type),
                )
            ]

        row = table[0]
        return {
            "table": {
                "table_id": row["table_id"],
                "datasource": row["datasource"],
                "catalog": row["catalog"],
                "schema_name": row["schema_name"],
                "name": row["name"],
                "is_intermediate": _bool(row["is_intermediate"]),
                "description": row["description"],
                "description_source": row["description_source"],
            },
            "columns": columns,
            "producing_tasks": _tasks("output"),
            "consuming_tasks": _tasks("input"),
        }
    finally:
        conn.close()


def show_field(out_dir: Path, field_ref: str, defaults: ProjectDefaults) -> dict:
    """Field details (column) plus any recorded conflicts for it."""
    table_id, column = _norm_field(field_ref, defaults)
    key = str(table_id)
    fk = f"{key}.{column}"
    conn = _connect(out_dir)
    try:
        rows = _rows(
            conn,
            "SELECT column_name, data_type, description, description_source,"
            " is_canonical FROM columns WHERE table_id = ?"
            " ORDER BY ordinal, column_name",
            (key,),
        )
        row = next(
            (r for r in rows if _norm_col(r["column_name"]) == column), None
        )
        if row is None:
            raise QueryError(f"field not found: {fk}")
        conflicts = [
            {
                "id": r["id"],
                "kind": r["kind"],
                "table_id": r["table_id"],
                "column_name": _norm_col(r["column_name"]),
                "related_table_id": r["related_table_id"],
                "related_column": _norm_col(r["related_column"]),
                "summary": r["summary"],
                "evidence": r["evidence"],
                "canonical_field": r["canonical_field"],
            }
            for r in _rows(
                conn,
                "SELECT id, kind, table_id, column_name, related_table_id,"
                " related_column, summary, evidence, canonical_field FROM conflicts"
                f" WHERE canonical_field = ? OR (table_id = ? AND {_col_match_sql('column_name')})"
                " ORDER BY id",
                (fk, key, column),
            )
        ]
        return {
            "field": {
                "field": fk,
                "table_id": key,
                "column": column,
                "data_type": row["data_type"],
                "description": row["description"],
                "description_source": row["description_source"],
                "is_canonical": _bool(row["is_canonical"]),
            },
            "conflicts": conflicts,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# lineage traversal
# ---------------------------------------------------------------------------


def _field_exists(conn: sqlite3.Connection, key: str, column: str) -> bool:
    if _rows(
        conn,
        f"SELECT 1 FROM columns WHERE table_id = ? AND {_col_match_sql('column_name')} LIMIT 1",
        (key, column),
    ):
        return True
    return bool(
        _rows(
            conn,
            "SELECT 1 FROM column_lineage WHERE"
            f" (from_table_id = ? AND {_col_match_sql('from_column')})"
            f" OR (to_table_id = ? AND {_col_match_sql('to_column')}) LIMIT 1",
            (key, column, key, column),
        )
    )


def _field_edges(
    conn: sqlite3.Connection, *, side: str, key: str, column: str
) -> list[tuple[str, str, str, sqlite3.Row]]:
    """Edges whose ``side`` ('to' for upstream, 'from' for downstream) matches.

    Returns ``(other_table_id, other_column, task_id, row)`` tuples with the
    identifier on the opposite side of the matched edge.
    """
    if side == "to":
        match = f"cl.to_table_id = ? AND {_col_match_sql('cl.to_column')}"
        other_table, other_col = "cl.from_table_id", "cl.from_column"
    else:
        match = f"cl.from_table_id = ? AND {_col_match_sql('cl.from_column')}"
        other_table, other_col = "cl.to_table_id", "cl.to_column"
    rows = _rows(
        conn,
        "SELECT cl.from_table_id, cl.from_column, cl.to_table_id, cl.to_column,"
        " cl.task_id, cl.expression, cl.expr_description, cl.expr_description_source,"
        " cl.source, cl.verification, t.name AS task_name,"
        f" {other_table} AS other_table, {other_col} AS other_col"
        " FROM column_lineage cl LEFT JOIN tasks t ON t.task_id = cl.task_id"
        f" WHERE {match}",
        (key, column),
    )
    out: list[tuple[str, str, str, sqlite3.Row]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for row in rows:
        other_table_id = row["other_table"]
        other_column = _norm_col(row["other_col"])
        ident = (
            other_table_id,
            other_column,
            row["task_id"],
            row["source"],
        )
        if ident in seen:
            continue
        seen.add(ident)
        out.append((other_table_id, other_column, row["task_id"], row))
    return out


def lineage_field(
    out_dir: Path,
    field_ref: str,
    defaults: ProjectDefaults,
    *,
    up: int = 1,
    down: int = 1,
) -> dict:
    """Column-level lineage around a field, up/down at most ``up``/``down`` hops."""
    table_id, column = _norm_field(field_ref, defaults)
    key = str(table_id)
    root = f"{key}.{column}"
    conn = _connect(out_dir)
    try:
        if not _field_exists(conn, key, column):
            raise QueryError(f"field not found: {root}")

        def walk(hops: int, side: str) -> list[dict]:
            if hops <= 0:
                return []
            edges: list[dict] = []
            emitted: set[tuple[str, str, str, str]] = set()
            visited: set[tuple[str, str]] = {(key, column)}
            frontier: list[tuple[str, str]] = [(key, column)]
            for hop in range(1, hops + 1):
                next_frontier: list[tuple[str, str]] = []
                for node in frontier:
                    for other_table, other_col, _task, row in _field_edges(
                        conn, side=side, key=node[0], column=node[1]
                    ):
                        from_field = f"{row['from_table_id']}.{_norm_col(row['from_column'])}"
                        to_field = f"{row['to_table_id']}.{_norm_col(row['to_column'])}"
                        ident = (from_field, to_field, row["task_id"], row["source"])
                        if ident not in emitted:
                            emitted.add(ident)
                            edges.append(
                                {
                                    "from_field": from_field,
                                    "to_field": to_field,
                                    "task_id": row["task_id"],
                                    "task_name": row["task_name"],
                                    "expression": row["expression"],
                                    "expr_description": row["expr_description"],
                                    "description_source": row["expr_description_source"],
                                    "source": row["source"],
                                    "verification": row["verification"],
                                    "hop": hop,
                                }
                            )
                        neighbor = (other_table, other_col)
                        if neighbor not in visited:
                            visited.add(neighbor)
                            next_frontier.append(neighbor)
                frontier = next_frontier
                if not frontier:
                    break
            edges.sort(
                key=lambda e: (e["hop"], e["from_field"], e["to_field"], e["task_id"])
            )
            return edges

        return {
            "root": root,
            "upstream": walk(up, "to"),
            "downstream": walk(down, "from"),
        }
    finally:
        conn.close()


def lineage_table(
    out_dir: Path,
    table_ref: str,
    defaults: ProjectDefaults,
    *,
    up: int = 1,
    down: int = 1,
) -> dict:
    """Table-level lineage around a table, up/down at most ``up``/``down`` hops."""
    table_id = _norm_table(table_ref, defaults)
    key = str(table_id)
    conn = _connect(out_dir)
    try:
        if not _rows(conn, "SELECT 1 FROM tables WHERE table_id = ? LIMIT 1", (key,)):
            raise QueryError(f"table not found: {key}")

        def edges_for(side: str, node: str) -> list[tuple[str, sqlite3.Row]]:
            if side == "to":
                match = "l.to_table_id = ?"
            else:
                match = "l.from_table_id = ?"
            rows = _rows(
                conn,
                "SELECT l.from_table_id, l.to_table_id, l.task_id, l.source,"
                " l.verification, t.name AS task_name"
                " FROM table_lineage l LEFT JOIN tasks t ON t.task_id = l.task_id"
                f" WHERE {match}",
                (node,),
            )
            out: list[tuple[str, sqlite3.Row]] = []
            seen: set[tuple[str, str, str, str]] = set()
            for row in rows:
                other_id = row["from_table_id"] if side == "to" else row["to_table_id"]
                ident = (row["from_table_id"], row["to_table_id"], row["task_id"], row["source"])
                if ident in seen:
                    continue
                seen.add(ident)
                out.append((other_id, row))
            return out

        def walk(hops: int, side: str) -> list[dict]:
            if hops <= 0:
                return []
            edges: list[dict] = []
            emitted: set[tuple[str, str, str, str]] = set()
            visited = {key}
            frontier = [key]
            for hop in range(1, hops + 1):
                next_frontier: list[str] = []
                for node in frontier:
                    for other_id, row in edges_for(side, node):
                        ident = (row["from_table_id"], row["to_table_id"], row["task_id"], row["source"])
                        if ident not in emitted:
                            emitted.add(ident)
                            edges.append(
                                {
                                    "from_table_id": row["from_table_id"],
                                    "to_table_id": row["to_table_id"],
                                    "task_id": row["task_id"],
                                    "task_name": row["task_name"],
                                    "hop": hop,
                                    "source": row["source"],
                                    "verification": row["verification"],
                                }
                            )
                        if other_id not in visited:
                            visited.add(other_id)
                            next_frontier.append(other_id)
                frontier = next_frontier
                if not frontier:
                    break
            edges.sort(
                key=lambda e: (e["hop"], e["from_table_id"], e["to_table_id"], e["task_id"])
            )
            return edges

        return {
            "root": key,
            "upstream": walk(up, "to"),
            "downstream": walk(down, "from"),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# task graph
# ---------------------------------------------------------------------------


def _get_task(conn: sqlite3.Connection, task_id: str) -> dict:
    rows = _rows(
        conn,
        "SELECT * FROM tasks WHERE task_id = ?",
        (task_id,),
    )
    if not rows:
        raise QueryError(f"task not found: {task_id}")
    row = rows[0]
    task = {k: row[k] for k in row.keys()}
    for name in (
        "description",
        "owner",
        "cron",
        "script_id",
        "project_id",
        "self_task_id",
        "definition_json",
    ):
        task.setdefault(name, "")
    return task


def _slots(conn: sqlite3.Connection, task_id: str, slot_type: str) -> list[dict]:
    return [
        {
            "task_id": row["task_id"],
            "slot_type": row["slot_type"],
            "table_id": row["table_id"],
            "upstream_task_id": row["upstream_task_id"],
            "is_intermediate": _bool(row["is_intermediate"]),
            "ordinal": row["ordinal"],
            "table_description": row["table_description"],
        }
        for row in _rows(
            conn,
            "SELECT task_id, slot_type, table_id, upstream_task_id, is_intermediate,"
            " ordinal, table_description FROM v_task_slots"
            " WHERE task_id = ? AND slot_type = ? ORDER BY ordinal",
            (task_id, slot_type),
        )
    ]


def show_task(out_dir: Path, task_id: str) -> dict:
    """Task details: slots (inputs/outputs) and dependency edges both ways."""
    conn = _connect(out_dir)
    try:
        task = _get_task(conn, task_id)
        upstream = [
            {
                "from_task_id": row["from_task_id"],
                "to_task_id": row["to_task_id"],
                "dep_type": row["dep_type"],
                "from_task_name": row["from_task_name"],
                "to_task_name": row["to_task_name"],
            }
            for row in _rows(
                conn,
                "SELECT from_task_id, to_task_id, dep_type, from_task_name, to_task_name"
                " FROM v_task_deps WHERE to_task_id = ? ORDER BY from_task_id",
                (task_id,),
            )
        ]
        downstream = [
            {
                "from_task_id": row["from_task_id"],
                "to_task_id": row["to_task_id"],
                "dep_type": row["dep_type"],
                "from_task_name": row["from_task_name"],
                "to_task_name": row["to_task_name"],
            }
            for row in _rows(
                conn,
                "SELECT from_task_id, to_task_id, dep_type, from_task_name, to_task_name"
                " FROM v_task_deps WHERE from_task_id = ? ORDER BY to_task_id",
                (task_id,),
            )
        ]
        return {
            "task": task,
            "input_slots": _slots(conn, task_id, "input"),
            "output_slots": _slots(conn, task_id, "output"),
            "deps": {"upstream": upstream, "downstream": downstream},
        }
    finally:
        conn.close()


def task_deps(
    out_dir: Path,
    task_id: str,
    *,
    up: int = 1,
    down: int = 1,
    direction: str = "both",
) -> dict:
    """Task dependency edges around a task, traversed up/down at most N hops."""
    if direction not in ("up", "down", "both"):
        raise QueryError(f"direction must be 'up', 'down' or 'both', got {direction!r}")
    conn = _connect(out_dir)
    try:
        _get_task(conn, task_id)  # raises QueryError for unknown tasks

        def neighbors(side: str, node: str) -> list[tuple[str, sqlite3.Row]]:
            if side == "to":
                match, other = "to_task_id = ?", "from_task_id"
            else:
                match, other = "from_task_id = ?", "to_task_id"
            rows = _rows(
                conn,
                "SELECT from_task_id, to_task_id, dep_type FROM task_deps"
                f" WHERE {match}",
                (node,),
            )
            out: list[tuple[str, sqlite3.Row]] = []
            seen: set[tuple[str, str, str]] = set()
            for row in rows:
                ident = (row["from_task_id"], row["to_task_id"], row["dep_type"])
                if ident in seen:
                    continue
                seen.add(ident)
                out.append((row[other], row))
            return out

        def walk(hops: int, side: str) -> list[dict]:
            if hops <= 0:
                return []
            edges: list[dict] = []
            emitted: set[tuple[str, str, str]] = set()
            visited = {task_id}
            frontier = [task_id]
            for hop in range(1, hops + 1):
                next_frontier: list[str] = []
                for node in frontier:
                    for other_id, row in neighbors(side, node):
                        ident = (row["from_task_id"], row["to_task_id"], row["dep_type"])
                        if ident not in emitted:
                            emitted.add(ident)
                            edges.append(
                                {
                                    "from_task_id": row["from_task_id"],
                                    "to_task_id": row["to_task_id"],
                                    "dep_type": row["dep_type"],
                                    "hop": hop,
                                }
                            )
                        if other_id not in visited:
                            visited.add(other_id)
                            next_frontier.append(other_id)
                frontier = next_frontier
                if not frontier:
                    break
            edges.sort(key=lambda e: (e["hop"], e["from_task_id"], e["to_task_id"]))
            return edges

        want_up = direction in ("up", "both")
        want_down = direction in ("down", "both")
        return {
            "root": task_id,
            "upstream": walk(up, "to") if want_up else [],
            "downstream": walk(down, "from") if want_down else [],
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# MDL join lookup
# ---------------------------------------------------------------------------


def mdl_joins(
    out_dir: Path, table_a: str, table_b: str, defaults: ProjectDefaults
) -> dict:
    """Wren relationships between the models of two tables.

    Both references are normalized with the project defaults. A table that
    produced no Wren model (it had no typed column metadata) raises
    :class:`QueryError`. Relationships are matched on the unordered model
    pair, so argument order does not matter.
    """
    out_dir = Path(out_dir)
    effective = out_dir / "mdl" / "effective"

    def _model(table_ref: str) -> str:
        table_id = _norm_table(table_ref, defaults)
        name = model_name(table_id)
        if not (effective / "models" / name).is_dir():
            raise QueryError(
                f"table has no Wren model (missing column metadata): {table_id}"
            )
        return name

    model_a = _model(table_a)
    model_b = _model(table_b)

    relationships: list[dict] = []
    rel_path = effective / "relationships.yml"
    if rel_path.is_file():
        try:
            payload = yaml.safe_load(rel_path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise QueryError(f"{rel_path}: invalid YAML: {exc}") from exc
        raw = payload.get("relationships") or []
        if not isinstance(raw, list):
            raise QueryError(f"{rel_path}: 'relationships' must be a list")
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            models = entry.get("models")
            if not isinstance(models, list):
                continue
            if set(models) != {model_a, model_b}:
                continue
            relationships.append(
                {
                    "name": entry.get("name"),
                    "models": list(models),
                    "join_type": entry.get("join_type"),
                    "condition": entry.get("condition"),
                }
            )
    relationships.sort(key=lambda r: r["name"] or "")
    return {"models": [model_a, model_b], "relationships": relationships}


def mdl_show(
    out_dir: Path, ref: str, defaults: ProjectDefaults
) -> dict:
    """Show one effective Wren MDL model with its columns and relationships.

    ``ref`` may be a table reference (4-part or abbreviated) or an MDL model
    name (``schema__table``).  When a table reference has no effective model
    (no typed column metadata), the snapshot table columns are returned as a
    fallback with ``model_exists=False``.
    """
    out_dir = Path(out_dir)
    effective = out_dir / "mdl" / "effective"
    models_dir = effective / "models"
    raw_ref = (ref or "").strip()
    if not raw_ref:
        raise QueryError("table or model reference is required")
    model_name_value: str | None = None
    table_id_str = ""
    fallback_columns: list[dict] | None = None
    table_model_name = ""

    if "." in raw_ref:
        table_id = _norm_table(raw_ref, defaults)
        table_id_str = str(table_id)
        candidate = model_name(table_id)
        table_model_name = candidate
        if (models_dir / candidate / "metadata.yml").is_file():
            model_name_value = candidate
        else:
            try:
                table = show_table(out_dir, raw_ref, defaults)
            except QueryError:
                raise QueryError(
                    f"table has no Wren model and is not in the snapshot: {table_id}"
                ) from None
            fallback_columns = [
                {
                    "name": col["column_name"],
                    "type": col["data_type"],
                    "description": col["description"],
                    "description_source": col["description_source"],
                    "is_primary_key": False,
                    "is_calculated": False,
                    "not_null": False,
                }
                for col in table["columns"]
            ]
    else:
        candidate_dir = models_dir / raw_ref
        if candidate_dir.is_dir() and (candidate_dir / "metadata.yml").is_file():
            model_name_value = raw_ref
        else:
            matches = [
                p.name
                for p in sorted(models_dir.glob("*/metadata.yml"))
                if p.parent.name.lower() == raw_ref.lower()
            ] if models_dir.is_dir() else []
            if matches:
                model_name_value = matches[0]
            else:
                raise QueryError(f"MDL model not found: {raw_ref}")

    if model_name_value is None:
        assert fallback_columns is not None
        return {
            "model_name": table_model_name,
            "table_id": table_id_str,
            "model_exists": False,
            "properties": {},
            "table_reference": {},
            "columns": fallback_columns,
            "primary_key": [],
            "relationships": [],
            "note": "no effective MDL model (fallback to snapshot table metadata)",
        }

    metadata_path = models_dir / model_name_value / "metadata.yml"
    try:
        metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise QueryError(f"{metadata_path}: invalid model metadata: {exc}") from exc
    if not isinstance(metadata, dict):
        raise QueryError(f"{metadata_path}: model metadata must be a mapping")
    properties = metadata.get("properties") or {}
    if not table_id_str:
        table_id_str = str(properties.get("rockdata_table_id") or "")
    columns: list[dict] = []
    primary_key: list[str] = []
    for column in metadata.get("columns") or []:
        if not isinstance(column, dict):
            continue
        col_props = column.get("properties") or {}
        name = str(column.get("name") or "")
        is_pk = bool(column.get("is_primary_key"))
        if is_pk:
            primary_key.append(name)
        columns.append(
            {
                "name": name,
                "type": str(column.get("type") or ""),
                "description": str(col_props.get("description") or ""),
                "is_primary_key": is_pk,
                "is_calculated": bool(column.get("is_calculated")),
                "not_null": bool(column.get("not_null")),
            }
        )
    relationships: list[dict] = []
    rel_path = effective / "relationships.yml"
    if rel_path.is_file():
        try:
            rel_payload = yaml.safe_load(rel_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise QueryError(f"{rel_path}: invalid YAML: {exc}") from exc
        for entry in rel_payload.get("relationships") or []:
            if not isinstance(entry, dict):
                continue
            models = entry.get("models")
            if not isinstance(models, list) or model_name_value not in models:
                continue
            relationships.append(
                {
                    "name": entry.get("name"),
                    "models": list(models),
                    "join_type": entry.get("join_type"),
                    "condition": entry.get("condition"),
                }
            )
    relationships.sort(key=lambda item: str(item["name"] or ""))
    return {
        "model_name": model_name_value,
        "table_id": table_id_str,
        "model_exists": True,
        "properties": properties,
        "table_reference": metadata.get("table_reference") or {},
        "columns": columns,
        "primary_key": primary_key,
        "relationships": relationships,
    }


# ---------------------------------------------------------------------------
# read-only SQL escape hatch
# ---------------------------------------------------------------------------

_WRITE_KEYWORDS = (
    "insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum"
    "|replace|reindex"
)
_WRITE_KEYWORD_RE = re.compile(rf"\b({_WRITE_KEYWORDS})\b", re.IGNORECASE)
_READONLY_ROOTS = (exp.Select, exp.Union, exp.Subquery)


def sql_query(out_dir: Path, sql_text: str, limit: int = 1000) -> list[dict]:
    """Run a single read-only SELECT statement against the snapshot.

    The text is checked for write keywords (word-boundary, case-insensitive)
    and parsed with sqlglot: exactly one statement is allowed and its root
    must be a SELECT-like node. The connection is opened with
    ``mode=ro`` so the database can never be modified. Rows are truncated
    to ``limit``.
    """
    sql_text = (sql_text or "").strip()
    if not sql_text:
        raise QueryError("empty SQL statement")

    keyword = _WRITE_KEYWORD_RE.search(sql_text)
    if keyword:
        raise QueryError(
            f"read-only queries only: forbidden keyword {keyword.group(0).upper()!r}"
        )

    try:
        statements = sqlglot.parse(sql_text)
    except sqlglot.errors.SqlglotError as exc:
        raise QueryError(f"could not parse SQL: {exc}") from exc
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise QueryError(
            f"exactly one SQL statement is allowed, got {len(statements)}"
        )
    root = statements[0]
    if not isinstance(root, _READONLY_ROOTS):
        raise QueryError(
            f"read-only queries only: statement is {root.key.upper()}, not a SELECT"
        )

    conn = _connect(out_dir)
    try:
        cursor = conn.execute(sql_text)
        rows = cursor.fetchmany(limit + 1)
        return [dict(row) for row in rows[:limit]]
    except sqlite3.Error as exc:
        raise QueryError(f"SQL execution failed: {exc}") from exc
    finally:
        conn.close()
