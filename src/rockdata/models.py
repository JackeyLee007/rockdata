"""Core data records shared across rockdata stages."""

from __future__ import annotations

from dataclasses import dataclass, field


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
