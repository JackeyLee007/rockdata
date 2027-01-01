"""SQLite graph store: schema, views, snapshot writes and the parse cache.

The database keeps four logically separated stores:

* the **task graph** (``tasks``, ``task_slots``, ``task_deps``),
* the **lineage graph** (``tables``, ``columns``, ``table_lineage``,
  ``column_lineage``, ``conflicts``, ``unparsed_sql``) plus the FTS5
  ``search_index``,
* the **metric knowledge base** (``metrics`` + ``metrics_fts``), written by
  ``rockdata metric import`` and preserved across ``write_snapshot``,
* the **incremental parse cache** (``source_cache``, ``metadata_cache``) and
  per-thread parse checkpoints (``parse_progress``), which survive
  ``write_snapshot`` so an interrupted or unchanged build can resume.

``meta`` stores key/value metadata such as the schema version.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from rockdata.models import (
    ColumnLineageRow,
    ColumnRow,
    ConflictRow,
    SearchDoc,
    SlotRow,
    TableLineageRow,
    TableRow,
    TaskDepRow,
    TaskRecord,
    UnparsedRow,
)

SCHEMA_VERSION = "1"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_cache(source_file TEXT PRIMARY KEY, content_hash TEXT NOT NULL, parsed_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS metadata_cache(fingerprint TEXT PRIMARY KEY, payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS parse_progress(worker TEXT PRIMARY KEY, task_index INTEGER NOT NULL, total_tasks INTEGER NOT NULL,
  task_id TEXT NOT NULL, task_name TEXT NOT NULL, source_file TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(task_id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT, path TEXT, datasource TEXT,
  language TEXT, sql TEXT, scheduled_inputs TEXT, scheduled_outputs TEXT, source_file TEXT, source_hash TEXT,
  description TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '', cron TEXT NOT NULL DEFAULT '',
  script_id TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL DEFAULT '', self_task_id TEXT NOT NULL DEFAULT '', definition_json TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS task_slots(task_id TEXT NOT NULL, slot_type TEXT NOT NULL CHECK(slot_type IN ('input','output')),
  table_id TEXT NOT NULL, upstream_task_id TEXT, is_intermediate INTEGER NOT NULL DEFAULT 0, ordinal INTEGER NOT NULL,
  PRIMARY KEY(task_id, slot_type, table_id, ordinal));
CREATE TABLE IF NOT EXISTS task_deps(from_task_id TEXT NOT NULL, to_task_id TEXT NOT NULL,
  dep_type TEXT NOT NULL CHECK(dep_type IN ('scheduled','data','both')), PRIMARY KEY(from_task_id, to_task_id));
CREATE TABLE IF NOT EXISTS tables(table_id TEXT PRIMARY KEY, datasource TEXT NOT NULL, catalog TEXT NOT NULL,
  schema_name TEXT NOT NULL, name TEXT NOT NULL, is_intermediate INTEGER NOT NULL DEFAULT 0,
  description TEXT NOT NULL DEFAULT '', description_source TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS columns(table_id TEXT NOT NULL, column_name TEXT NOT NULL, data_type TEXT NOT NULL DEFAULT '',
  ordinal INTEGER NOT NULL DEFAULT 0, description TEXT NOT NULL DEFAULT '', description_source TEXT NOT NULL DEFAULT '',
  is_canonical INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(table_id, column_name));
CREATE TABLE IF NOT EXISTS table_lineage(from_table_id TEXT NOT NULL, to_table_id TEXT NOT NULL, task_id TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'parsed', verification TEXT NOT NULL DEFAULT 'unverified',
  PRIMARY KEY(from_table_id, to_table_id, task_id, source));
CREATE TABLE IF NOT EXISTS column_lineage(from_table_id TEXT NOT NULL, from_column TEXT NOT NULL, to_table_id TEXT NOT NULL,
  to_column TEXT NOT NULL, task_id TEXT NOT NULL, expression TEXT NOT NULL DEFAULT '',
  expr_description TEXT NOT NULL DEFAULT '', expr_description_source TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'parsed', verification TEXT NOT NULL DEFAULT 'unverified',
  PRIMARY KEY(from_table_id, from_column, to_table_id, to_column, task_id, source));
CREATE TABLE IF NOT EXISTS conflicts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, table_id TEXT NOT NULL DEFAULT '',
  column_name TEXT NOT NULL DEFAULT '', related_table_id TEXT NOT NULL DEFAULT '', related_column TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', canonical_field TEXT);
CREATE TABLE IF NOT EXISTS unparsed_sql(task_id TEXT PRIMARY KEY, source_file TEXT NOT NULL, reason TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(kind UNINDEXED, key UNINDEXED, name, body, tokenize='trigram');
CREATE TABLE IF NOT EXISTS metrics(id INTEGER PRIMARY KEY AUTOINCREMENT,
  metric_code TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', suggested_name TEXT NOT NULL DEFAULT '',
  base_metric TEXT NOT NULL DEFAULT '', definition TEXT NOT NULL DEFAULT '', calculation TEXT NOT NULL DEFAULT '',
  metric_type TEXT NOT NULL DEFAULT '', unit TEXT NOT NULL DEFAULT '', precision TEXT NOT NULL DEFAULT '',
  fetch_logic TEXT NOT NULL DEFAULT '', l1 TEXT NOT NULL DEFAULT '', l2 TEXT NOT NULL DEFAULT '',
  level TEXT NOT NULL DEFAULT '', update_frequency TEXT NOT NULL DEFAULT '', five_dim TEXT NOT NULL DEFAULT '',
  source_dbs TEXT NOT NULL DEFAULT '[]', source_table TEXT NOT NULL DEFAULT '', source_field TEXT NOT NULL DEFAULT '',
  source_table_key TEXT NOT NULL DEFAULT '', source_field_key TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT 'csv', baseline_json TEXT NOT NULL DEFAULT '{}', raw_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS idx_metrics_code ON metrics(metric_code);
CREATE INDEX IF NOT EXISTS idx_metrics_table ON metrics(source_table_key);
CREATE VIRTUAL TABLE IF NOT EXISTS metrics_fts USING fts5(
  metric_code UNINDEXED, code, name, suggested_name, base_metric, definition,
  calculation, fetch_logic, source_dbs, source_tables, source_fields, l1, l2,
  tokenize='trigram');
"""

_VIEWS_SQL = """
DROP VIEW IF EXISTS v_tasks;
CREATE VIEW IF NOT EXISTS v_task_slots AS
SELECT s.task_id, s.slot_type, s.table_id, s.upstream_task_id, s.is_intermediate, s.ordinal,
       t.description AS table_description
FROM task_slots s
LEFT JOIN tables t ON t.table_id = s.table_id;

CREATE VIEW IF NOT EXISTS v_task_deps AS
SELECT d.from_task_id, d.to_task_id, d.dep_type,
       tf.name AS from_task_name, tt.name AS to_task_name
FROM task_deps d
LEFT JOIN tasks tf ON tf.task_id = d.from_task_id
LEFT JOIN tasks tt ON tt.task_id = d.to_task_id;

CREATE VIEW IF NOT EXISTS v_table_lineage AS
SELECT l.from_table_id, l.to_table_id, l.task_id, l.source, l.verification,
       t.name AS task_name
FROM table_lineage l
LEFT JOIN tasks t ON t.task_id = l.task_id;

CREATE VIEW IF NOT EXISTS v_field_lineage AS
SELECT cl.from_table_id, cl.from_column, cl.to_table_id, cl.to_column, cl.task_id,
       cl.from_table_id || '.' || cl.from_column AS from_field,
       cl.to_table_id || '.' || cl.to_column AS to_field,
       cl.expression, cl.expr_description, cl.expr_description_source,
       cl.source, cl.verification, t.name AS task_name
FROM column_lineage cl
LEFT JOIN tasks t ON t.task_id = cl.task_id;

CREATE VIEW IF NOT EXISTS v_fields AS
SELECT c.table_id, c.column_name, c.data_type, c.ordinal, c.description,
       c.description_source, c.is_canonical,
       c.table_id || '.' || c.column_name AS field,
       t.datasource, t.catalog, t.schema_name, t.name AS table_name,
       t.description AS table_description
FROM columns c
LEFT JOIN tables t ON t.table_id = c.table_id;

CREATE VIEW IF NOT EXISTS v_conflicts AS
SELECT cf.id, cf.kind, cf.table_id, cf.column_name, cf.related_table_id,
       cf.related_column, cf.summary, cf.evidence, cf.canonical_field
FROM conflicts cf;

CREATE VIEW IF NOT EXISTS v_tables AS
SELECT t.table_id, t.datasource, t.catalog, t.schema_name, t.name,
       t.is_intermediate, t.description, t.description_source
FROM tables t;

CREATE VIEW IF NOT EXISTS v_tasks AS
SELECT tk.task_id, tk.name, tk.project, tk.path, tk.datasource, tk.language,
       tk.scheduled_inputs, tk.scheduled_outputs, tk.source_file, tk.source_hash,
       tk.description, tk.owner, tk.cron, tk.script_id, tk.project_id,
       tk.self_task_id, tk.definition_json
FROM tasks tk;
"""

# Tables wiped and rebuilt by every write_snapshot (source_cache survives).
_GRAPH_TABLES = (
    "tasks",
    "task_slots",
    "task_deps",
    "tables",
    "columns",
    "table_lineage",
    "column_lineage",
    "conflicts",
    "unparsed_sql",
    "search_index",
)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate_tasks_schema(conn: sqlite3.Connection) -> None:
    """Add new task columns to snapshots created by older versions."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"
    ).fetchone()
    if not exists:
        return
    columns = {info[1] for info in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    for name in (
        "description",
        "owner",
        "cron",
        "script_id",
        "project_id",
        "self_task_id",
        "definition_json",
    ):
        if name not in columns:
            conn.execute(
                f"ALTER TABLE tasks ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
            )


def _migrate_legacy_metrics_schema(conn: sqlite3.Connection) -> None:
    """Drop the incompatible legacy metric tables from the removed branch.

    An earlier experimental implementation stored a per-metric ``metrics``
    table with a ``code`` primary key plus a ``v_metrics`` view.  The current
    schema uses ``metric_code`` and expanded rows; when the legacy layout is
    detected it is dropped so the new schema can be created cleanly.
    """
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='metrics'"
    ).fetchone()
    if row is None:
        return
    columns = {
        info[1] for info in conn.execute("PRAGMA table_info(metrics)").fetchall()
    }
    if "metric_code" in columns:
        return
    conn.execute("DROP VIEW IF EXISTS v_metrics")
    conn.execute("DROP TABLE IF EXISTS metrics_fts")
    conn.execute("DROP TABLE IF EXISTS metrics")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    _migrate_legacy_metrics_schema(conn)
    _migrate_tasks_schema(conn)
    conn.executescript(_SCHEMA_SQL)
    conn.executescript(_VIEWS_SQL)
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    conn.commit()


def init_db(db_path: Path) -> sqlite3.Connection:
    """Create the schema (idempotent) and return an open connection."""
    conn = _connect(db_path)
    _ensure_schema(conn)
    return conn


def write_snapshot(
    db_path: Path,
    *,
    tasks: list[TaskRecord],
    slots: list[SlotRow],
    task_deps: list[TaskDepRow],
    tables: list[TableRow],
    columns: list[ColumnRow],
    table_lineage: list[TableLineageRow],
    column_lineage: list[ColumnLineageRow],
    conflicts: list[ConflictRow],
    unparsed: list[UnparsedRow],
    search_docs: list[SearchDoc],
    meta: dict[str, str],
) -> None:
    """Replace all graph tables and the search index in one transaction.

    ``source_cache`` is preserved so incremental rebuilds skip unchanged
    source files; ``meta`` is rewritten from the provided mapping (the
    schema version is always stored last).
    """
    conn = _connect(db_path)
    try:
        conn.executescript(_SCHEMA_SQL)
        conn.executescript(_VIEWS_SQL)
        conn.execute("BEGIN")
        for table in _GRAPH_TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM meta")
        conn.executemany(
            "INSERT INTO tasks(task_id, name, project, path, datasource, language, sql,"
            " scheduled_inputs, scheduled_outputs, source_file, source_hash,"
            " description, owner, cron, script_id, project_id, self_task_id, definition_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    t.task_id,
                    t.name,
                    t.project,
                    t.path,
                    t.datasource,
                    t.language,
                    t.sql,
                    json.dumps(t.scheduled_inputs),
                    json.dumps(t.scheduled_outputs),
                    t.source_file,
                    t.source_hash,
                    t.description,
                    t.owner,
                    t.cron,
                    t.script_id,
                    t.project_id,
                    t.self_task_id,
                    t.definition_json,
                )
                for t in tasks
            ],
        )
        conn.executemany(
            "INSERT INTO task_slots(task_id, slot_type, table_id, upstream_task_id,"
            " is_intermediate, ordinal) VALUES (?,?,?,?,?,?)",
            [
                (s.task_id, s.slot_type, s.table_id, s.upstream_task_id,
                 int(s.is_intermediate), s.ordinal)
                for s in slots
            ],
        )
        conn.executemany(
            "INSERT INTO task_deps(from_task_id, to_task_id, dep_type) VALUES (?,?,?)",
            [(d.from_task_id, d.to_task_id, d.dep_type) for d in task_deps],
        )
        conn.executemany(
            "INSERT INTO tables(table_id, datasource, catalog, schema_name, name,"
            " is_intermediate, description, description_source) VALUES (?,?,?,?,?,?,?,?)",
            [
                (t.table_id, t.datasource, t.catalog, t.schema_name, t.name,
                 int(t.is_intermediate), t.description, t.description_source)
                for t in tables
            ],
        )
        conn.executemany(
            "INSERT INTO columns(table_id, column_name, data_type, ordinal, description,"
            " description_source, is_canonical) VALUES (?,?,?,?,?,?,?)",
            [
                (c.table_id, c.column_name, c.data_type, c.ordinal, c.description,
                 c.description_source, int(c.is_canonical))
                for c in columns
            ],
        )
        conn.executemany(
            "INSERT INTO table_lineage(from_table_id, to_table_id, task_id, source,"
            " verification) VALUES (?,?,?,?,?)",
            [
                (l.from_table_id, l.to_table_id, l.task_id, l.source, l.verification)
                for l in table_lineage
            ],
        )
        conn.executemany(
            "INSERT INTO column_lineage(from_table_id, from_column, to_table_id,"
            " to_column, task_id, expression, expr_description, expr_description_source,"
            " source, verification) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (l.from_table_id, l.from_column, l.to_table_id, l.to_column,
                 l.task_id, l.expression, l.expr_description,
                 l.expr_description_source, l.source, l.verification)
                for l in column_lineage
            ],
        )
        conn.executemany(
            "INSERT INTO conflicts(kind, table_id, column_name, related_table_id,"
            " related_column, summary, evidence, canonical_field) VALUES (?,?,?,?,?,?,?,?)",
            [
                (cf.kind, cf.table_id, cf.column_name, cf.related_table_id,
                 cf.related_column, cf.summary, cf.evidence, cf.canonical_field)
                for cf in conflicts
            ],
        )
        conn.executemany(
            "INSERT INTO unparsed_sql(task_id, source_file, reason) VALUES (?,?,?)",
            [(u.task_id, u.source_file, u.reason) for u in unparsed],
        )
        conn.executemany(
            "INSERT INTO search_index(kind, key, name, body) VALUES (?,?,?,?)",
            [(d.kind, d.key, d.name, d.body) for d in search_docs],
        )
        meta_values: dict[str, str] = dict(meta)
        meta_values["schema_version"] = SCHEMA_VERSION
        conn.executemany(
            "INSERT INTO meta(key, value) VALUES (?,?)", list(meta_values.items())
        )
        conn.commit()
    finally:
        conn.close()


def read_source_cache(db_path: Path) -> dict[str, tuple[str, str]]:
    """Return the parse cache as ``source_file -> (content_hash, parsed_json)``."""
    conn = _connect(db_path)
    try:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT source_file, content_hash, parsed_json FROM source_cache"
        ).fetchall()
        return {r[0]: (r[1], r[2]) for r in rows}
    finally:
        conn.close()


def write_source_cache(db_path: Path, entries: dict[str, tuple[str, str]]) -> None:
    """Upsert parse-cache entries (source_file -> (hash, parsed_json))."""
    conn = _connect(db_path)
    try:
        _ensure_schema(conn)
        conn.executemany(
            "INSERT OR REPLACE INTO source_cache(source_file, content_hash, parsed_json)"
            " VALUES (?,?,?)",
            [(f, h, j) for f, (h, j) in entries.items()],
        )
        conn.commit()
    finally:
        conn.close()


def read_metadata_cache(db_path: Path) -> dict[str, str]:
    """Return the per-table metadata cache as ``fingerprint -> payload_json``."""
    conn = _connect(db_path)
    try:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT fingerprint, payload_json FROM metadata_cache"
        ).fetchall()
        return {r[0]: r[1] for r in rows}
    finally:
        conn.close()


def write_metadata_cache(db_path: Path, entries: dict[str, str]) -> None:
    """Replace the per-table metadata cache with ``entries``."""
    conn = _connect(db_path)
    try:
        _ensure_schema(conn)
        with conn:
            conn.execute("DELETE FROM metadata_cache")
            conn.executemany(
                "INSERT OR REPLACE INTO metadata_cache(fingerprint, payload_json)"
                " VALUES (?,?)",
                list(entries.items()),
            )
    finally:
        conn.close()


class CheckpointStore:
    """Thread-safe per-task parse checkpoint writer.

    Each completed task is committed in one SQLite transaction to both the
    parse cache (so a restarted build reuses it) and ``parse_progress`` (the
    latest completed task for that parser thread).
    """

    def __init__(self, db_path: Path) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        _ensure_schema(self._conn)

    def clear_progress(self) -> None:
        """Reset per-thread progress rows at the start of a parse run."""
        with self._lock:
            self._conn.execute("DELETE FROM parse_progress")
            self._conn.commit()

    def record(
        self,
        *,
        source_file: str,
        content_hash: str,
        parsed_json: str,
        worker: str,
        task_index: int,
        total_tasks: int,
        task_id: str,
        task_name: str,
    ) -> None:
        """Persist one completed task and this worker's latest progress.

        ``task_index``/``total_tasks`` are positions within the worker's
        assigned chunk (1-based progress and chunk size).
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO source_cache"
                "(source_file, content_hash, parsed_json) VALUES (?,?,?)",
                (source_file, content_hash, parsed_json),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO parse_progress"
                "(worker, task_index, total_tasks, task_id, task_name,"
                " source_file, updated_at) VALUES (?,?,?,?,?,?,?)",
                (
                    worker,
                    task_index,
                    total_tasks,
                    task_id,
                    task_name,
                    source_file,
                    now,
                ),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
