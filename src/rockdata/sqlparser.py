"""Spark/Hive SQL parsing into task-level table and column lineage.

The parser is deliberately forgiving: ``${...}`` scheduling placeholders
are rewritten to internal ``__rd_var_<i>__`` markers and any reference
containing such a marker is dropped (not treated as a table, never an
error). Individual malformed statements are counted in
``ParsedTask.statements_failed`` without aborting the remaining
statements.
"""

from __future__ import annotations

import json
import re
from dataclasses import fields

import sqlglot
from sqlglot import exp
from sqlglot.lineage import Node, lineage
from sqlglot.optimizer.qualify import qualify

from rockdata.config import ProjectDefaults
from rockdata.ids import (
    InvalidTableId,
    TableId,
    normalize_identifier,
    normalize_table_id,
    table_id_from_str,
)
from rockdata.models import ColumnLineageEdge, ParsedJoin, ParsedTask

_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")
_PLACEHOLDER_MARK = "__rd_var_"

# Statement root types the parser understands. Anything else (e.g. the
# expression soup sqlglot recovers from genuinely broken text) counts as
# a failed statement.
_RECOGNIZED_ROOTS = (exp.DML, exp.DDL, exp.Query, exp.Command, exp.Set, exp.Use)

_DUMMY_TYPE = "TEXT"


def _preprocess(sql: str) -> str:
    """Rewrite ``${...}`` placeholders to ``__rd_var_<i>__`` markers."""
    counter = [0]

    def _repl(match: re.Match[str]) -> str:
        name = f"{_PLACEHOLDER_MARK}{counter[0]}__"
        counter[0] += 1
        return name

    return _PLACEHOLDER_RE.sub(_repl, sql)


def _dotted(table: exp.Table) -> str | None:
    """Dotted reference of a table node, or ``None`` for placeholders."""
    parts = [p for p in (table.catalog, table.db, table.name) if p]
    if not parts:
        return None
    name = ".".join(parts)
    return None if _PLACEHOLDER_MARK in name else name


def _resolve(raw: str | None, defaults: ProjectDefaults) -> TableId | None:
    """Normalize a dotted reference, dropping placeholders and junk.

    One-part references (unqualified table names) are completed with the
    default schema; unresolvable references are dropped, not errors.
    """
    if raw is None or _PLACEHOLDER_MARK in raw:
        return None
    parts = raw.split(".")
    if len(parts) == 1:
        raw = f"{defaults.schema}.{raw}"
    try:
        return normalize_table_id(raw, defaults)
    except InvalidTableId:
        return None


def _schema_map(table_schemas: dict[str, list[str]] | None) -> dict:
    """Convert ``{table_id: [columns]}`` to a sqlglot nested schema.

    Keys are the 4-part (or 2-part) table ids; the value is a
    ``{schema: {table: {column: type}}}`` mapping keyed by schema only,
    which is how unqualified Spark/Hive table references resolve.
    """
    mapping: dict[str, dict[str, dict[str, str]]] = {}
    for key, columns in (table_schemas or {}).items():
        parts = key.split(".")
        if len(parts) == 4:
            schema, table = parts[2], parts[3]
        elif len(parts) == 2:
            schema, table = parts[0], parts[1]
        else:
            continue
        mapping.setdefault(schema, {})[table] = {
            normalize_identifier(c): _DUMMY_TYPE for c in columns
        }
    return mapping


def _split_statements(processed: str, dialect: str) -> list[exp.Expression | None]:
    """Parse per statement, recovering locally from failures.

    Returns one entry per detected statement; entries that could not be
    parsed at all are ``None``. ``sqlglot.parse`` recovers from most
    broken text without raising, so unknown statement shapes are
    detected later by root-type classification.
    """
    try:
        statements = sqlglot.parse(processed, read=dialect)
    except sqlglot.errors.SqlglotError:
        statements = None
    if statements is not None:
        return [s for s in statements if s is not None]
    chunks = [c for c in processed.split(";") if c.strip()]
    out: list[exp.Expression | None] = []
    for chunk in chunks:
        try:
            out.append(sqlglot.parse_one(chunk, read=dialect))
        except sqlglot.errors.SqlglotError:
            out.append(None)
    return out


def _is_recognized(statement: exp.Expression) -> bool:
    return isinstance(statement, _RECOGNIZED_ROOTS)


def _write_target(
    statement: exp.Expression, defaults: ProjectDefaults
) -> tuple[TableId | None, list[str] | None]:
    """Return the statement's write target and declared column names."""
    target: exp.Table | None = None
    declared: list[str] | None = None
    if isinstance(statement, (exp.Insert, exp.Merge, exp.Update, exp.Delete)):
        this = statement.this
        if isinstance(this, exp.Table):
            target = this
        elif isinstance(this, exp.Schema) and isinstance(this.this, exp.Table):
            # e.g. INSERT OVERWRITE TABLE t (c1, c2) SELECT ...
            target = this.this
            declared = [
                normalize_identifier(col.name)
                for col in this.expressions
                if col.name
            ]
    elif isinstance(statement, exp.Create) and str(statement.args.get("kind") or "").upper() == "TABLE":
        this = statement.this
        if isinstance(this, exp.Schema):
            if isinstance(this.this, exp.Table):
                target = this.this
            declared = [normalize_identifier(col.name) for col in this.expressions if col.name]
        elif isinstance(this, exp.Table):
            target = this
    if target is None:
        return None, None
    return _resolve(_dotted(target), defaults), declared


def _physical_tables(
    statement: exp.Expression, defaults: ProjectDefaults
) -> dict[str, TableId]:
    """Map each physical table's alias/bare name to its ``TableId``.

    CTE references (a ``FROM`` over a ``WITH`` alias) and placeholder
    references are excluded; the caller filters the write target out of
    the returned mapping's values.
    """
    cte_names = {cte.alias_or_name for cte in statement.find_all(exp.CTE)}
    resolved: dict[str, TableId] = {}
    for table in statement.find_all(exp.Table):
        ref = _dotted(table)
        if ref is None:
            continue
        if not table.db and not table.catalog and table.name in cte_names:
            continue
        table_id = _resolve(ref, defaults)
        if table_id is None:
            continue
        resolved[table.alias_or_name] = table_id
    return resolved


def _select_projections(statement: exp.Expression) -> list[exp.Expression]:
    """Output projection expressions of the statement's main SELECT."""
    select = statement.args.get("expression")
    if not isinstance(select, exp.Select):
        select = statement.find(exp.Select)
    if select is None:
        return []
    return list(select.expressions)


def _projection_name(projection: exp.Expression) -> str | None:
    if isinstance(projection, exp.Star):
        return None
    name = projection.alias_or_name
    return name or None


def _projection_expression_sql(projection: exp.Expression, dialect: str) -> str:
    inner = projection.this if isinstance(projection, exp.Alias) else projection
    return inner.sql(dialect=dialect)


def _lineage_leaves(node: Node) -> list[Node]:
    if not node.downstream:
        return [node]
    leaves: list[Node] = []
    for child in node.downstream:
        leaves.extend(_lineage_leaves(child))
    return leaves


def _column_lineage(
    statement: exp.Expression,
    target_id: TableId,
    projections: list[exp.Expression],
    declared: list[str] | None,
    defaults: ProjectDefaults,
    schema_map: dict,
    dialect: str,
) -> list[ColumnLineageEdge]:
    """Column-level edges for one write target, via ``sqlglot.lineage``."""
    if not projections:
        return []
    sql = statement.sql(dialect=dialect)
    names = [_projection_name(p) for p in projections]
    if declared and len(declared) == len(names):
        to_names: list[str | None] = list(declared)
    else:
        to_names = names
    edges: list[ColumnLineageEdge] = []
    for projection, name, to_name in zip(projections, names, to_names):
        if name is None or to_name is None:
            continue
        try:
            node = lineage(name, sql, schema=schema_map, dialect=dialect)
        except (sqlglot.errors.SqlglotError, ValueError, KeyError):
            # Unknown columns/tables in this projection: skip its edges.
            continue
        expression = _projection_expression_sql(projection, dialect)
        for leaf in _lineage_leaves(node):
            source = leaf.source
            if not isinstance(source, exp.Table):
                continue
            from_id = _resolve(_dotted(source), defaults)
            if from_id is None:
                continue
            column = normalize_identifier(leaf.name.rsplit(".", 1)[-1])
            if _PLACEHOLDER_MARK in column:
                continue
            edges.append(
                ColumnLineageEdge(
                    from_table=from_id,
                    from_column=column,
                    to_table=target_id,
                    to_column=normalize_identifier(to_name),
                    expression=expression,
                )
            )
    return edges


def _joins(
    statement: exp.Expression,
    tables_by_alias: dict[str, TableId],
    dialect: str,
) -> list[ParsedJoin]:
    """Extract equi-joins between two physical tables from each ``ON``."""
    joins: list[ParsedJoin] = []
    for join in statement.find_all(exp.Join):
        on = join.args.get("on")
        joined = join.this
        if on is None or not isinstance(joined, exp.Table):
            continue
        ref = _dotted(joined)
        if ref is None:
            continue
        # The right-hand side of the join is the table being joined.
        right_id = tables_by_alias.get(joined.alias_or_name)
        if right_id is None:
            continue
        left_table: TableId | None = None
        left_cols: list[str] = []
        right_cols: list[str] = []
        for eq in on.find_all(exp.EQ):
            lhs, rhs = eq.this, eq.expression
            if not (isinstance(lhs, exp.Column) and isinstance(rhs, exp.Column)):
                continue
            left_id = tables_by_alias.get(lhs.table)
            right_side_id = tables_by_alias.get(rhs.table)
            if left_id is None or right_side_id is None:
                continue
            if right_side_id == right_id and left_id != right_id:
                pair_left_id, pair_left_col, pair_right_col = (
                    left_id,
                    normalize_identifier(lhs.name),
                    normalize_identifier(rhs.name),
                )
            elif left_id == right_id and right_side_id != right_id:
                pair_left_id, pair_left_col, pair_right_col = (
                    right_side_id,
                    normalize_identifier(rhs.name),
                    normalize_identifier(lhs.name),
                )
            else:
                continue
            if left_table is None:
                left_table = pair_left_id
            if pair_left_id != left_table:
                continue
            left_cols.append(pair_left_col)
            right_cols.append(pair_right_col)
        if left_table is not None and left_cols:
            joins.append(
                ParsedJoin(
                    left_table=left_table,
                    left_columns=left_cols,
                    right_table=right_id,
                    right_columns=right_cols,
                    condition=on.sql(dialect=dialect),
                )
            )
    return joins


def parse_task_sql(
    sql: str,
    defaults: ProjectDefaults,
    table_schemas: dict[str, list[str]] | None = None,
    dialect: str = "spark",
) -> ParsedTask:
    """Parse one task's SQL into tables, column lineage and joins."""
    processed = _preprocess(sql)
    if not processed.replace(";", "").strip():
        return ParsedTask(
            source_tables=[],
            output_tables=[],
            table_lineage=[],
            column_lineage=[],
            joins=[],
            statements_total=1,
            statements_failed=1,
            unparsed_reason="statement 1: empty SQL",
        )
    statements = _split_statements(processed, dialect)
    schema_map = _schema_map(table_schemas)

    statements_total = len(statements)
    statements_failed = 0
    reasons: list[str] = []

    source_tables: list[TableId] = []
    output_tables: list[TableId] = []
    table_lineage: list[tuple[TableId, TableId]] = []
    column_lineage: list[ColumnLineageEdge] = []
    joins: list[ParsedJoin] = []

    def _add_unique(items: list[TableId], table_id: TableId) -> None:
        if table_id not in items:
            items.append(table_id)

    for index, statement in enumerate(statements, start=1):
        if statement is None:
            statements_failed += 1
            reasons.append(f"statement {index}: parse error")
            continue
        if not _is_recognized(statement):
            statements_failed += 1
            snippet = statement.sql(dialect=dialect).strip()
            reasons.append(
                f"statement {index}: unrecognized statement ({type(statement).__name__}): {snippet[:80]}"
            )
            continue
        if schema_map:
            # Expand ``SELECT *`` and qualify columns where the schema
            # allows it; fall back to the raw statement otherwise.
            try:
                statement = qualify(statement.copy(), schema=schema_map, dialect=dialect)
            except (sqlglot.errors.SqlglotError, ValueError, TypeError, KeyError):
                # Qualification needs a complete schema; fall back to the
                # raw statement (stars stay unexpanded for it).
                pass
        target_id, declared = _write_target(statement, defaults)
        tables_by_alias = _physical_tables(statement, defaults)
        for table_id in tables_by_alias.values():
            if table_id == target_id:
                continue
            _add_unique(source_tables, table_id)
            if target_id is not None:
                pair = (table_id, target_id)
                if pair not in table_lineage:
                    table_lineage.append(pair)
        if target_id is not None:
            _add_unique(output_tables, target_id)
            if isinstance(statement, (exp.Merge, exp.Update)):
                # DML assignments do not have the SELECT projection shape used
                # by sqlglot.lineage. Keep correct table facts, but make the
                # unavailable column transformations visible as unresolved.
                statements_failed += 1
                reasons.append(
                    f"statement {index}: {type(statement).__name__.upper()} column"
                    " lineage is not supported; table lineage only"
                )
            elif not isinstance(statement, exp.Delete):
                projections = _select_projections(statement)
                column_lineage.extend(
                    _column_lineage(
                        statement, target_id, projections, declared, defaults, schema_map, dialect
                    )
                )
        joins.extend(_joins(statement, tables_by_alias, dialect))

    table_lineage.sort(key=lambda pair: (str(pair[0]), str(pair[1])))
    source_tables.sort(key=str)
    output_tables.sort(key=str)
    unparsed_reason = "; ".join(reasons) if reasons else None
    return ParsedTask(
        source_tables=source_tables,
        output_tables=output_tables,
        table_lineage=table_lineage,
        column_lineage=column_lineage,
        joins=joins,
        statements_total=statements_total,
        statements_failed=statements_failed,
        unparsed_reason=unparsed_reason,
    )


def parsed_to_json(task: ParsedTask) -> str:
    """Serialize a ``ParsedTask`` to JSON (TableIds as 4-part strings)."""

    def _encode(value: object) -> object:
        if isinstance(value, TableId):
            return str(value)
        if isinstance(value, (ColumnLineageEdge, ParsedJoin)):
            return {f.name: _encode(getattr(value, f.name)) for f in fields(value)}
        if isinstance(value, (list, tuple)):
            return [_encode(item) for item in value]
        return value

    payload = {f.name: _encode(getattr(task, f.name)) for f in fields(task)}
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parsed_from_json(text: str) -> ParsedTask:
    """Rebuild a ``ParsedTask`` from ``parsed_to_json`` output."""
    raw = json.loads(text)

    return ParsedTask(
        source_tables=[table_id_from_str(s) for s in raw["source_tables"]],
        output_tables=[table_id_from_str(t) for t in raw["output_tables"]],
        table_lineage=[
            (table_id_from_str(a), table_id_from_str(b)) for a, b in raw["table_lineage"]
        ],
        column_lineage=[
            ColumnLineageEdge(
                from_table=table_id_from_str(e["from_table"]),
                from_column=e["from_column"],
                to_table=table_id_from_str(e["to_table"]),
                to_column=e["to_column"],
                expression=e["expression"],
            )
            for e in raw["column_lineage"]
        ],
        joins=[
            ParsedJoin(
                left_table=table_id_from_str(j["left_table"]),
                left_columns=list(j["left_columns"]),
                right_table=table_id_from_str(j["right_table"]),
                right_columns=list(j["right_columns"]),
                condition=j["condition"],
            )
            for j in raw["joins"]
        ],
        statements_total=int(raw["statements_total"]),
        statements_failed=int(raw["statements_failed"]),
        unparsed_reason=raw["unparsed_reason"],
    )
