"""Core data records shared across rockdata stages."""

from __future__ import annotations

from dataclasses import dataclass, field

from rockdata.ids import TableId


@dataclass
class TaskRecord:
    """A scheduling task discovered from a DataWorks export.

    ``path`` is the schedule file path relative to its source directory,
    ``source_file`` the absolute path on disk, and ``source_hash`` a SHA-256
    over the schedule JSON text plus the resolved SQL (used for incremental
    rebuilds).
    """

    task_id: str
    name: str
    project: str
    path: str
    datasource: str
    language: str
    sql: str
    scheduled_inputs: list[str] = field(default_factory=list)
    scheduled_outputs: list[str] = field(default_factory=list)
    source_file: str = ""
    source_hash: str = ""


@dataclass
class ColumnMeta:
    """A single column of a table, as declared in text metadata sources."""

    name: str
    type: str
    comment: str = ""


@dataclass
class TableMeta:
    """Table metadata merged from DDL/JSON/CSV text sources."""

    table_id: TableId
    description: str = ""
    columns: list[ColumnMeta] = field(default_factory=list)


@dataclass
class MetadataLoadResult:
    """Outcome of loading text metadata files.

    ``tables`` is keyed by the four-part ``str(TableId)``. Any file or
    statement that could not be read or parsed is reported in ``errors``
    instead of raising.
    """

    tables: dict[str, TableMeta]
    errors: list[str]


@dataclass
class ColumnLineageEdge:
    """A single parsed column-level lineage edge.

    Edges produced by the SQL parser are derived purely from statement
    text (``source='parsed'``, ``verification='unverified'`` semantics);
    those attributes are assigned by later graph-building stages, not
    carried on this raw record.
    """

    from_table: TableId
    from_column: str
    to_table: TableId
    to_column: str
    expression: str


@dataclass
class ParsedJoin:
    """An equi-join between two physical tables found in a statement.

    ``left_columns``/``right_columns`` are parallel lists: position ``i``
    of the left list is joined with position ``i`` of the right list.
    Non-equi join conditions are ignored by the parser.
    """

    left_table: TableId
    left_columns: list[str]
    right_table: TableId
    right_columns: list[str]
    condition: str


@dataclass
class ParsedTask:
    """Result of parsing one task's SQL into lineage and join facts.

    ``table_lineage`` holds deduplicated ``(source, output)`` pairs.
    ``statements_total``/``statements_failed`` describe per-statement
    parse outcomes: locally failed statements do not abort the rest, and
    ``unparsed_reason`` summarizes any failures (``None`` when all
    statements parsed cleanly).
    """

    source_tables: list[TableId]
    output_tables: list[TableId]
    table_lineage: list[tuple[TableId, TableId]]
    column_lineage: list[ColumnLineageEdge]
    joins: list[ParsedJoin]
    statements_total: int
    statements_failed: int
    unparsed_reason: str | None
