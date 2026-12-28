"""Full-text and name search over the graph snapshot.

:func:`build_search_docs` turns the assembled snapshot rows (tasks, tables,
columns, plus optionally the closed Wren models) into FTS5 documents for
``search_index``. :func:`search` answers queries against a built snapshot:
queries of three or more characters go through the FTS5 trigram index (the
query is wrapped as a quoted phrase so punctuation like ``SUM(amt)`` cannot
break the query syntax), everything else — including two-character Chinese
queries, which trigram cannot match — falls back to ``LIKE`` matching on
name and body. Both paths rank name hits before body-only hits and return
``[{"kind", "key", "name", "snippet"}]`` dicts. Everything is local and
deterministic.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from rockdata.ids import field_key, table_id_from_str
from rockdata.models import ColumnRow, SearchDoc, TableRow, TaskRecord

#: FTS5's trigram tokenizer cannot match queries shorter than this.
_MIN_FTS_CHARS = 3

#: Characters of context kept on each side of a match in a snippet.
_SNIPPET_CONTEXT = 40

#: Snippet fallback: leading characters of the body when no position is found.
_SNIPPET_HEAD = 80


def build_search_docs(
    *,
    tasks: list[TaskRecord],
    tables: list[TableRow],
    columns: list[ColumnRow],
    closed_models: dict[str, str] | None = None,
) -> list[SearchDoc]:
    """Build the FTS5 document set from snapshot rows.

    One document per table (description plus its column names/descriptions),
    per column (table id plus description), per task (id, path, SQL) and —
    when ``closed_models`` maps model names to descriptions — one per closed
    Wren model. Descriptions must already carry the merged overlay semantics
    (see :mod:`rockdata.semantic`).
    """
    columns_by_table: dict[str, list[ColumnRow]] = {}
    for column in columns:
        columns_by_table.setdefault(column.table_id, []).append(column)

    docs: list[SearchDoc] = []
    for table in sorted(tables, key=lambda t: t.table_id):
        table_columns = sorted(
            columns_by_table.get(table.table_id, []),
            key=lambda c: (c.ordinal, c.column_name),
        )
        words: list[str] = []
        for column in table_columns:
            words.append(column.column_name)
            if column.description:
                words.append(column.description)
        body = "\n".join(part for part in (table.description, " ".join(words)) if part)
        docs.append(
            SearchDoc(kind="table", key=table.table_id, name=table.table_id, body=body)
        )

    for column in sorted(columns, key=lambda c: (c.table_id, c.ordinal, c.column_name)):
        try:
            key = field_key(table_id_from_str(column.table_id), column.column_name)
        except ValueError:
            key = f"{column.table_id}.{column.column_name}"
        docs.append(
            SearchDoc(
                kind="column",
                key=key,
                name=column.column_name,
                body=f"{column.table_id}\n{column.description}",
            )
        )

    for task in sorted(tasks, key=lambda t: t.task_id):
        docs.append(
            SearchDoc(
                kind="task",
                key=task.task_id,
                name=task.name,
                body=f"{task.task_id}\n{task.path}\n{task.sql}",
            )
        )

    if closed_models:
        for model in sorted(closed_models):
            docs.append(
                SearchDoc(
                    kind="model",
                    key=model,
                    name=model,
                    body=closed_models[model],
                )
            )
    return docs


def search(out_dir: Path, query: str, limit: int = 20) -> list[dict]:
    """Search the snapshot at ``out_dir/rockdata.db`` for ``query``.

    Returns up to ``limit`` dicts ``{"kind", "key", "name", "snippet"}``.
    Name hits rank before body-only hits; duplicates are dropped; the
    database is opened read-only. Raises ``FileNotFoundError`` when no
    snapshot exists.
    """
    db_path = Path(out_dir) / "rockdata.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"snapshot not found: {db_path}")
    q = query.strip()
    if not q or limit <= 0:
        return []

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows: list[tuple] | None = None
        if len(q) >= _MIN_FTS_CHARS:
            rows = _fts_rows(conn, q, limit)
        if rows is None:
            rows = _like_rows(conn, q, limit)
    finally:
        conn.close()

    results: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for kind, key, name, body, _score in rows:
        if (kind, key) in seen:
            continue
        seen.add((kind, key))
        results.append(
            {
                "kind": kind,
                "key": key,
                "name": name,
                "snippet": _snippet(body or "", q),
            }
        )
        if len(results) >= limit:
            break
    return results


def _fts_rows(conn: sqlite3.Connection, q: str, limit: int) -> list[tuple] | None:
    """Query the FTS5 index with ``q`` wrapped as a quoted phrase.

    Ranking and limiting happen in SQL so a small result does not fetch every
    matching document body. Returns ``None`` when FTS5 rejects the query (an
    ``OperationalError``) so the caller can fall back to ``LIKE``.
    """
    phrase = '"' + q.replace('"', '""') + '"'
    try:
        return conn.execute(
            "SELECT kind, key, name, body, bm25(search_index) AS score"
            " FROM search_index WHERE search_index MATCH ?"
            " ORDER BY CASE WHEN instr(lower(name), ?) > 0 THEN 0 ELSE 1 END,"
            " score, kind, key LIMIT ?",
            (phrase, q.lower(), limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return None


def _like_rows(conn: sqlite3.Connection, q: str, limit: int) -> list[tuple]:
    """Substring-match name and body (short queries and FTS fallback)."""
    pattern = f"%{_escape_like(q.lower())}%"
    return conn.execute(
        "SELECT kind, key, name, body, 0.0 AS score FROM search_index"
        " WHERE lower(name) LIKE ? ESCAPE '\\' OR lower(body) LIKE ? ESCAPE '\\'"
        " ORDER BY CASE WHEN instr(lower(name), ?) > 0 THEN 0 ELSE 1 END,"
        " kind, key LIMIT ?",
        (pattern, pattern, q.lower(), limit),
    ).fetchall()


def _escape_like(q: str) -> str:
    """Escape LIKE wildcards (and the escape char itself) in ``q``."""
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _snippet(body: str, q: str) -> str:
    """Context around the first occurrence of ``q`` in ``body``.

    Keeps ``_SNIPPET_CONTEXT`` characters on each side of the match; when
    the query does not appear verbatim in the body, the leading
    ``_SNIPPET_HEAD`` characters are returned instead.
    """
    text = body.strip()
    if not text:
        return ""
    pos = text.lower().find(q.lower())
    if pos < 0:
        return text[:_SNIPPET_HEAD].strip()
    start = max(0, pos - _SNIPPET_CONTEXT)
    end = min(len(text), pos + len(q) + _SNIPPET_CONTEXT)
    return text[start:end].strip()
