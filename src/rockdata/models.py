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
    description: str = ""
    owner: str = ""
    cron: str = ""
    script_id: str = ""
    project_id: str = ""
    self_task_id: str = ""
    definition_json: str = ""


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


# --- Semantic overlay records -------------------------------------------------


@dataclass
class TransformDesc:
    """A human/LLM description of one column-to-column transformation.

    ``from_field``/``to_field`` are canonical 4-part field keys
    (``datasource.catalog.schema.table.column``).
    """

    from_field: str
    to_field: str
    description: str
    source: str


@dataclass
class SynonymGroup:
    """A group of fields believed to carry the same business meaning."""

    fields: list[str]
    reason: str = ""


@dataclass
class CanonicalDecl:
    """A declared standard field and the aliases it supersedes."""

    field: str
    aliases: list[str]
    reason: str = ""


@dataclass
class RelationshipDef:
    """A join relationship between two Wren models.

    ``source`` is ``"parsed"`` for relationships derived from task SQL or
    ``"human"`` for hand-written overlay relationships; ``task_ids`` lists
    the tasks whose SQL evidenced a parsed relationship.
    """

    name: str
    models: list[str]
    join_type: str
    condition: str
    source: str = "parsed"
    task_ids: list[str] = field(default_factory=list)


# --- SQLite store row records (graph snapshot) -------------------------------


@dataclass
class SlotRow:
    """One row of the ``task_slots`` table (a task's input or output table)."""

    task_id: str
    slot_type: str
    table_id: str
    upstream_task_id: str | None
    is_intermediate: bool = False
    ordinal: int = 0


@dataclass
class TaskDepRow:
    """One scheduling/data dependency edge between two tasks."""

    from_task_id: str
    to_task_id: str
    dep_type: str


@dataclass
class TableRow:
    """One row of the ``tables`` table (lineage graph node)."""

    table_id: str
    datasource: str
    catalog: str
    schema_name: str
    name: str
    is_intermediate: bool = False
    description: str = ""
    description_source: str = ""


@dataclass
class ColumnRow:
    """One row of the ``columns`` table (a field of a table)."""

    table_id: str
    column_name: str
    data_type: str = ""
    ordinal: int = 0
    description: str = ""
    description_source: str = ""
    is_canonical: bool = False


@dataclass
class TableLineageRow:
    """One table-level lineage edge."""

    from_table_id: str
    to_table_id: str
    task_id: str
    source: str = "parsed"
    verification: str = "unverified"


@dataclass
class ColumnLineageRow:
    """One column-level lineage edge, optionally with the producing SQL expression."""

    from_table_id: str
    from_column: str
    to_table_id: str
    to_column: str
    task_id: str
    expression: str = ""
    expr_description: str = ""
    expr_description_source: str = ""
    source: str = "parsed"
    verification: str = "unverified"


@dataclass
class ConflictRow:
    """One detected semantic conflict between fields."""

    kind: str
    table_id: str = ""
    column_name: str = ""
    related_table_id: str = ""
    related_column: str = ""
    summary: str = ""
    evidence: str = ""
    canonical_field: str | None = None


@dataclass
class UnparsedRow:
    """A task whose SQL could not be parsed, kept for reporting."""

    task_id: str
    source_file: str
    reason: str


@dataclass
class SearchDoc:
    """One document in the FTS5 ``search_index``."""

    kind: str
    key: str
    name: str
    body: str
