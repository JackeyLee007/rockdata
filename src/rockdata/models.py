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
