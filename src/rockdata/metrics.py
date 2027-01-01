"""Metric knowledge base: CSV metrics list, overlay edits, search and SQL context.

The CSV metrics sheet is the read-only baseline; edits/additions/deletions live
in ``out_dir/mdl/overlay/metrics.yaml`` and are merged on ``rockdata metric
import``.  The merged data is stored in ``rockdata.db`` as ``metrics`` rows
(one row per metric x source table x source field) plus the ``metrics_fts``
trigram index.  ``rockdata build`` never touches these tables.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from rockdata.config import Config, ProjectDefaults
from rockdata.ids import InvalidTableId, model_name, normalize_table_id, table_id_from_str
from rockdata.store import init_db

METRIC_OVERLAY_RELPATH = Path("mdl") / "overlay" / "metrics.yaml"

SCALAR_FIELDS = (
    "metric_code",
    "l1",
    "l2",
    "level",
    "name",
    "suggested_name",
    "base_metric",
    "definition",
    "calculation",
    "metric_type",
    "unit",
    "precision",
    "fetch_logic",
    "update_frequency",
    "five_dim",
)
LIST_FIELDS = ("source_dbs", "source_tables", "source_fields")
ALL_FIELDS = SCALAR_FIELDS + LIST_FIELDS
EDITABLE_FIELDS = (
    "name",
    "definition",
    "calculation",
    "fetch_logic",
    "source_tables",
    "source_fields",
    "metric_type",
    "unit",
    "precision",
)
FIELD_LABELS = {
    "metric_code": "指标编码",
    "l1": "L1(业务域)",
    "l2": "L2(分析主题)",
    "level": "指标分级",
    "name": "指标名称",
    "suggested_name": "建议名称",
    "base_metric": "基础指标",
    "definition": "指标定义",
    "calculation": "计算逻辑",
    "metric_type": "指标类型",
    "unit": "计量单位",
    "precision": "数据精度",
    "source_dbs": "来源数据库",
    "source_tables": "来源库表",
    "source_fields": "来源字段",
    "fetch_logic": "取数逻辑",
    "update_frequency": "更新频率",
    "five_dim": "五维分类",
}
HEADER_FIELD_MAP = {
    "指标编码": "metric_code",
    "l1": "l1",
    "l2": "l2",
    "指标分级": "level",
    "指标名称": "name",
    "建议名称": "suggested_name",
    "基础指标": "base_metric",
    "指标定义": "definition",
    "计算逻辑": "calculation",
    "指标类型": "metric_type",
    "计量单位": "unit",
    "数据精度": "precision",
    "来源数据库": "source_dbs",
    "来源库表": "source_tables",
    "来源字段": "source_fields",
    "取数逻辑": "fetch_logic",
    "更新频率": "update_frequency",
    "五维分类": "five_dim",
}
_SPLIT_RE = re.compile(r"[\r\n,，;；]+")
_PAREN_RE = re.compile(r"[（(].*?[）)]")
_MIN_FTS_CHARS = 3


class MetricError(RuntimeError):
    """Raised when metrics data cannot be read, imported or queried."""


def _clean(value: object) -> str:
    return str(value if value is not None else "").replace("\xa0", " ").strip()


def _header_key(value: str) -> str:
    return _PAREN_RE.sub("", _clean(value)).strip().lower()


def split_metric_values(value: object) -> list[str]:
    """Split a multi-value CSV cell on newlines/commas/semicolons, dedupe."""
    parts = [_clean(piece) for piece in _SPLIT_RE.split(_clean(value))]
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        if not part:
            continue
        key = part.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(part)
    return result


def _empty_record() -> dict:
    record: dict[str, Any] = {name: "" for name in SCALAR_FIELDS}
    for name in LIST_FIELDS:
        record[name] = []
    return record


def canonical_record(record: dict) -> dict:
    """Only the canonical metric fields (scalars + source lists)."""
    out: dict[str, Any] = {}
    for name in SCALAR_FIELDS:
        out[name] = _clean(record.get(name))
    for name in LIST_FIELDS:
        value = record.get(name)
        if isinstance(value, list):
            out[name] = [_clean(v) for v in value if _clean(v)]
        else:
            out[name] = split_metric_values(value)
    return out


# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------


def parse_metrics_csv(paths: list[Path]) -> tuple[list[dict], list[str]]:
    """Parse metric CSV files into canonical metric records (one per CSV row)."""
    records: list[dict] = []
    warnings: list[str] = []
    seen_codes: set[str] = set()
    for raw_path in paths:
        path = Path(raw_path)
        if not path.is_file():
            raise MetricError(f"metrics file not found: {path}")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise MetricError(f"{path}: cannot read metrics file: {exc}") from exc
        rows = list(csv.reader(text.splitlines(keepends=True)))
        header_index = None
        header_map: dict[int, str] = {}
        for index, row in enumerate(rows[:20]):
            normalized = [_header_key(cell) for cell in row]
            if "指标编码" in normalized:
                header_index = index
                for col, key in enumerate(normalized):
                    field = HEADER_FIELD_MAP.get(key)
                    if field and field not in header_map.values():
                        header_map[col] = field
                break
        if header_index is None or "metric_code" not in header_map.values():
            warnings.append(f"{path}: no 指标编码 header row found; skipped")
            continue
        header_row = rows[header_index]
        for line_no, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
            if not any(_clean(cell) for cell in row):
                continue
            canonical: dict[str, str] = {}
            raw_row: dict[str, str] = {}
            for col, header in enumerate(header_row):
                if not _clean(header):
                    continue
                value = _clean(row[col]) if col < len(row) else ""
                raw_row[_clean(header)] = value
                field = header_map.get(col)
                if field:
                    canonical[field] = value
            code = _clean(canonical.get("metric_code"))
            if not code:
                continue
            record = _empty_record()
            record["metric_code"] = code
            for name in SCALAR_FIELDS:
                if name == "metric_code":
                    continue
                record[name] = _clean(canonical.get(name))
            record["source_dbs"] = split_metric_values(canonical.get("source_dbs"))
            record["source_tables"] = split_metric_values(canonical.get("source_tables"))
            record["source_fields"] = split_metric_values(canonical.get("source_fields"))
            record["raw"] = raw_row
            record["origin"] = "csv"
            record["baseline"] = canonical_record(record)
            if code in seen_codes:
                warnings.append(
                    f"{path}:{line_no}: duplicate metric_code {code}; kept as additional record"
                )
            seen_codes.add(code)
            records.append(record)
    return records, warnings


# ---------------------------------------------------------------------------
# Overlay
# ---------------------------------------------------------------------------


def metrics_overlay_path(output_dir: Path) -> Path:
    return Path(output_dir) / METRIC_OVERLAY_RELPATH


def metrics_overlay_hash(output_dir: Path) -> str:
    path = metrics_overlay_path(output_dir)
    if not path.is_file():
        return hashlib.sha256(b"").hexdigest()[:16]
    try:
        raw = path.read_bytes()
    except OSError:
        raw = b""
    return hashlib.sha256(raw).hexdigest()[:16]


def _normalise_overlay_entry(
    code: str, value: object, warnings: list[str], *, complete: bool
) -> dict | None:
    if not isinstance(value, dict):
        warnings.append(f"metrics overlay: {code} entry must be a mapping; skipped")
        return None
    record: dict[str, Any] = _empty_record() if complete else {}
    for raw_key, raw_value in value.items():
        key = str(raw_key)
        if key not in ALL_FIELDS:
            warnings.append(f"metrics overlay: {code}: unknown field {key!r}; ignored")
            continue
        if key == "metric_code":
            continue
        if key in LIST_FIELDS:
            if isinstance(raw_value, list):
                items: list[str] = []
                for item in raw_value:
                    text = _clean(item)
                    if text:
                        items.append(text)
                seen: set[str] = set()
                cleaned: list[str] = []
                for item in items:
                    if item.lower() in seen:
                        continue
                    seen.add(item.lower())
                    cleaned.append(item)
                record[key] = cleaned
            else:
                record[key] = split_metric_values(raw_value)
        else:
            record[key] = _clean(raw_value)
    record["metric_code"] = code
    return record


def load_metrics_overlay(output_dir: Path) -> tuple[dict, list[str]]:
    overlay: dict[str, Any] = {"added": {}, "overrides": {}, "deleted": []}
    warnings: list[str] = []
    path = metrics_overlay_path(output_dir)
    if not path.is_file():
        return overlay, warnings
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        warnings.append(f"{path}: invalid metrics overlay: {exc}")
        return overlay, warnings
    if not isinstance(payload, dict):
        warnings.append(f"{path}: metrics overlay must be a mapping; ignored")
        return overlay, warnings
    added = payload.get("added") or {}
    if isinstance(added, dict):
        for raw_code, value in added.items():
            code = _clean(raw_code)
            if not code:
                continue
            entry = _normalise_overlay_entry(code, value, warnings, complete=True)
            if entry is None:
                continue
            if not entry.get("name"):
                warnings.append(f"metrics overlay: added {code} missing name; skipped")
                continue
            overlay["added"][code] = entry
    elif added:
        warnings.append(f"{path}: 'added' must be a mapping; ignored")
    overrides = payload.get("overrides") or {}
    if isinstance(overrides, dict):
        for raw_code, value in overrides.items():
            code = _clean(raw_code)
            if not code:
                continue
            entry = _normalise_overlay_entry(code, value, warnings, complete=False)
            if entry is not None:
                overlay["overrides"][code] = entry
    elif overrides:
        warnings.append(f"{path}: 'overrides' must be a mapping; ignored")
    deleted = payload.get("deleted") or []
    if isinstance(deleted, list):
        overlay["deleted"] = sorted(
            {_clean(code) for code in deleted if _clean(code)}
        )
    elif deleted:
        warnings.append(f"{path}: 'deleted' must be a list; ignored")
    return overlay, warnings


def merge_metrics(
    baseline: list[dict], overlay: dict, warnings: list[str]
) -> list[dict]:
    """Apply overlay (overrides -> added -> deleted) onto CSV baseline records."""
    deleted = set(overlay.get("deleted") or [])
    overrides = overlay.get("overrides") or {}
    added = overlay.get("added") or {}
    baseline_codes = {record["metric_code"] for record in baseline}
    for code in sorted(set(overrides) - baseline_codes - set(added)):
        warnings.append(
            f"metrics overlay: override references unknown metric_code {code}; ignored"
        )
    for code in sorted(deleted - baseline_codes - set(added)):
        warnings.append(
            f"metrics overlay: deleted references unknown metric_code {code}; ignored"
        )

    result: list[dict] = []
    for source in baseline:
        code = source["metric_code"]
        if code in deleted:
            continue
        record = {k: (list(v) if isinstance(v, list) else v) for k, v in source.items()}
        override = overrides.get(code)
        if override:
            for field, value in override.items():
                if field in ALL_FIELDS and field != "metric_code":
                    record[field] = value
        record["origin"] = "csv"
        record["baseline"] = source.get("baseline") or canonical_record(source)
        result.append(record)

    existing_by_code: dict[str, list[int]] = {}
    for index, record in enumerate(result):
        existing_by_code.setdefault(record["metric_code"], []).append(index)
    for code, entry in added.items():
        if code in deleted:
            continue
        if code in existing_by_code:
            warnings.append(
                f"metrics overlay: added metric_code {code} collides with CSV; overlay wins"
            )
            for index in reversed(existing_by_code[code]):
                result.pop(index)
        record = _empty_record()
        for field in ALL_FIELDS:
            if field in entry:
                record[field] = entry[field]
        record["metric_code"] = code
        record["origin"] = "overlay_added"
        record["baseline"] = None
        record["raw"] = canonical_record(record)
        result.append(record)
    return result


def expand_metric_rows(records: list[dict]) -> list[dict]:
    """Expand metric records into one row per metric x source_table x source_field."""
    rows: list[dict] = []
    for record in records:
        tables = record.get("source_tables") or [""]
        fields = record.get("source_fields") or [""]
        baseline_json = json.dumps(
            record.get("baseline") or {}, ensure_ascii=False, sort_keys=True
        )
        raw_json = json.dumps(
            record.get("raw") or {}, ensure_ascii=False, sort_keys=True
        )
        for table in tables:
            for field in fields:
                row = {name: record.get(name, "") for name in SCALAR_FIELDS}
                row["source_dbs"] = json.dumps(
                    record.get("source_dbs") or [], ensure_ascii=False
                )
                row["source_table"] = table
                row["source_field"] = field
                row["source_table_key"] = table.lower()
                row["source_field_key"] = field.lower()
                row["origin"] = record.get("origin", "csv")
                row["baseline_json"] = baseline_json
                row["raw_json"] = raw_json
                rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Import / storage
# ---------------------------------------------------------------------------


def _metric_fts_docs(records: list[dict]) -> list[tuple]:
    grouped: dict[str, dict] = {}
    order: list[str] = []
    for record in records:
        code = record["metric_code"]
        if code not in grouped:
            grouped[code] = {
                "record": record,
                "tables": [],
                "fields": [],
            }
            order.append(code)
        entry = grouped[code]
        for table in record.get("source_tables") or []:
            if table not in entry["tables"]:
                entry["tables"].append(table)
        for field in record.get("source_fields") or []:
            if field not in entry["fields"]:
                entry["fields"].append(field)
    docs: list[tuple] = []
    for code in order:
        entry = grouped[code]
        record = entry["record"]
        docs.append(
            (
                code,
                code,
                record.get("name", ""),
                record.get("suggested_name", ""),
                record.get("base_metric", ""),
                record.get("definition", ""),
                record.get("calculation", ""),
                record.get("fetch_logic", ""),
                " ".join(record.get("source_dbs") or []),
                " ".join(entry["tables"]),
                " ".join(entry["fields"]),
                record.get("l1", ""),
                record.get("l2", ""),
            )
        )
    return docs


def import_metrics(config: Config, files: list[Path] | None = None) -> dict:
    """Parse metrics CSV (+ overlay), replace metrics tables and refresh report."""
    from rockdata.report import write_reports

    paths = [Path(p) for p in files] if files else list(config.metrics_files)
    if not paths:
        raise MetricError(
            "no metrics files: configure sources.metrics_files or pass CSV paths"
        )
    baseline, warnings = parse_metrics_csv(paths)
    overlay, overlay_warnings = load_metrics_overlay(config.output_dir)
    warnings.extend(overlay_warnings)
    merged = merge_metrics(baseline, overlay, warnings)
    rows = expand_metric_rows(merged)

    db_path = config.output_dir / "rockdata.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM metrics")
            conn.execute("DELETE FROM metrics_fts")
            conn.executemany(
                "INSERT INTO metrics(metric_code, name, suggested_name, base_metric,"
                " definition, calculation, metric_type, unit, precision, fetch_logic,"
                " l1, l2, level, update_frequency, five_dim, source_dbs, source_table,"
                " source_field, source_table_key, source_field_key, origin,"
                " baseline_json, raw_json)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        row["metric_code"],
                        row["name"],
                        row["suggested_name"],
                        row["base_metric"],
                        row["definition"],
                        row["calculation"],
                        row["metric_type"],
                        row["unit"],
                        row["precision"],
                        row["fetch_logic"],
                        row["l1"],
                        row["l2"],
                        row["level"],
                        row["update_frequency"],
                        row["five_dim"],
                        row["source_dbs"],
                        row["source_table"],
                        row["source_field"],
                        row["source_table_key"],
                        row["source_field_key"],
                        row["origin"],
                        row["baseline_json"],
                        row["raw_json"],
                    )
                    for row in rows
                ],
            )
            conn.executemany(
                "INSERT INTO metrics_fts(metric_code, code, name, suggested_name,"
                " base_metric, definition, calculation, fetch_logic, source_dbs,"
                " source_tables, source_fields, l1, l2)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                _metric_fts_docs(merged),
            )
    finally:
        conn.close()

    html_path, md_path = write_reports(config.output_dir)
    return {
        "files": [str(p) for p in paths],
        "metrics": len({record["metric_code"] for record in merged}),
        "records": len(merged),
        "rows": len(rows),
        "warnings": warnings,
        "db": str(db_path),
        "report_html": str(html_path),
        "report_md": str(md_path),
    }


# ---------------------------------------------------------------------------
# Query helpers
# ---------------------------------------------------------------------------


def _open_metrics_db(out_dir: Path) -> sqlite3.Connection:
    db_path = Path(out_dir) / "rockdata.db"
    if not db_path.is_file():
        raise MetricError(
            f"snapshot not found: {db_path} (run 'rockdata metric import' first)"
        )
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metrics'"
        ).fetchone()
    except sqlite3.Error as exc:
        conn.close()
        raise MetricError(f"cannot read metrics table: {exc}") from exc
    if not exists:
        conn.close()
        raise MetricError(
            "metrics table not found (run 'rockdata metric import' first)"
        )
    if conn.execute("SELECT 1 FROM metrics LIMIT 1").fetchone() is None:
        conn.close()
        raise MetricError(
            "metrics table is empty (run 'rockdata metric import' first)"
        )
    return conn


def _metric_rows_query(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT metric_code, name, suggested_name, base_metric, definition,"
        " calculation, metric_type, unit, precision, fetch_logic, l1, l2, level,"
        " update_frequency, five_dim, source_dbs, source_table, source_field,"
        " source_table_key, source_field_key, origin, baseline_json, raw_json"
        " FROM metrics ORDER BY metric_code, id"
    ).fetchall()


def _group_metrics(rows: list[sqlite3.Row]) -> dict[str, dict]:
    grouped: dict[str, dict] = {}
    for row in rows:
        code = row["metric_code"]
        if code not in grouped:
            grouped[code] = {
                "record": {
                    "metric_code": code,
                    "name": row["name"],
                    "suggested_name": row["suggested_name"],
                    "base_metric": row["base_metric"],
                    "definition": row["definition"],
                    "calculation": row["calculation"],
                    "metric_type": row["metric_type"],
                    "unit": row["unit"],
                    "precision": row["precision"],
                    "fetch_logic": row["fetch_logic"],
                    "l1": row["l1"],
                    "l2": row["l2"],
                    "level": row["level"],
                    "update_frequency": row["update_frequency"],
                    "five_dim": row["five_dim"],
                    "source_dbs": json.loads(row["source_dbs"] or "[]"),
                    "source_tables": [],
                    "source_fields": [],
                    "origin": row["origin"],
                    "baseline_json": row["baseline_json"],
                    "raw_json": row["raw_json"],
                },
                "rows": [],
            }
        entry = grouped[code]
        if row["source_table"] not in entry["record"]["source_tables"]:
            entry["record"]["source_tables"].append(row["source_table"])
        if row["source_field"] not in entry["record"]["source_fields"]:
            entry["record"]["source_fields"].append(row["source_field"])
        entry["rows"].append(row)
    return grouped


def _search_fields(entry: dict) -> dict[str, str]:
    record = entry["record"]
    fields = {
        "metric_code": record["metric_code"],
        "name": record["name"],
        "suggested_name": record["suggested_name"],
        "base_metric": record["base_metric"],
        "definition": record["definition"],
        "calculation": record["calculation"],
        "fetch_logic": record["fetch_logic"],
        "source_dbs": " ".join(record["source_dbs"]),
        "source_tables": " ".join(record["source_tables"]),
        "source_fields": " ".join(record["source_fields"]),
        "l1": record["l1"],
        "l2": record["l2"],
    }
    return fields


_FIELD_WEIGHTS = {
    "metric_code": 12,
    "name": 10,
    "suggested_name": 6,
    "base_metric": 5,
    "source_tables": 3,
    "source_fields": 3,
    "definition": 3,
    "calculation": 3,
    "l1": 2,
    "l2": 2,
    "fetch_logic": 1,
    "source_dbs": 1,
}


def _snippet(text: str, query: str, width: int = 40) -> str:
    if not text:
        return ""
    position = text.lower().find(query.lower())
    if position < 0:
        return text[: width * 2].strip()
    start = max(0, position - width)
    end = min(len(text), position + len(query) + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end].strip() + suffix


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def metric_search(out_dir: Path, query: str, limit: int = 20) -> list[dict]:
    query = _clean(query)
    if not query:
        raise MetricError("empty metric search query")
    limit = max(1, int(limit))
    conn = _open_metrics_db(out_dir)
    try:
        if len(query) >= _MIN_FTS_CHARS:
            phrase = '"' + query.replace('"', '""') + '"'
            try:
                matches = conn.execute(
                    "SELECT metric_code FROM metrics_fts"
                    " WHERE metrics_fts MATCH ? LIMIT ?",
                    (phrase, limit * 20),
                ).fetchall()
                codes = [row[0] for row in matches]
            except sqlite3.OperationalError:
                codes = []
            if not codes:
                codes = _like_candidate_codes(conn, query)
        else:
            codes = _like_candidate_codes(conn, query)
        if not codes:
            return []
        placeholders = ",".join("?" for _ in codes)
        rows = conn.execute(
            "SELECT metric_code, name, suggested_name, base_metric, definition,"
            " calculation, metric_type, unit, precision, fetch_logic, l1, l2,"
            " level, update_frequency, five_dim, source_dbs, source_table,"
            " source_field, source_table_key, source_field_key, origin,"
            " baseline_json, raw_json FROM metrics"
            f" WHERE metric_code IN ({placeholders}) ORDER BY metric_code, id",
            tuple(codes),
        ).fetchall()
    finally:
        conn.close()
    results: list[dict] = []
    for code, entry in _group_metrics(rows).items():
        haystack = _search_fields(entry)
        matched: list[str] = []
        score = 0
        for field, value in haystack.items():
            if query.lower() in value.lower():
                matched.append(field)
                score += _FIELD_WEIGHTS.get(field, 1)
        if not matched:
            matched = ["fts"]
            score = 1
        record = entry["record"]
        source_tables = list(record["source_tables"])
        source_fields = list(record["source_fields"])
        snippet_source = (
            record["definition"]
            or record["calculation"]
            or record["name"]
            or record["metric_code"]
        )
        results.append(
            {
                "metric_code": record["metric_code"],
                "name": record["name"],
                "suggested_name": record["suggested_name"],
                "metric_type": record["metric_type"],
                "l1": record["l1"],
                "l2": record["l2"],
                "definition": record["definition"],
                "calculation": record["calculation"],
                "fetch_logic": record["fetch_logic"],
                "score": score,
                "matched_fields": matched,
                "snippet": _snippet(snippet_source, query),
                "source_tables": source_tables,
                "source_fields": source_fields,
                "row_count": len(entry["rows"]),
            }
        )
    results.sort(key=lambda item: (-item["score"], item["metric_code"]))
    return results[:limit]


def _like_candidate_codes(conn: sqlite3.Connection, query: str) -> list[str]:
    needle = f"%{_like_escape(query)}%"
    columns = (
        "metric_code",
        "name",
        "suggested_name",
        "base_metric",
        "definition",
        "calculation",
        "fetch_logic",
        "source_table",
        "source_field",
        "l1",
        "l2",
    )
    where = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in columns)
    rows = conn.execute(
        f"SELECT DISTINCT metric_code FROM metrics WHERE {where}",
        tuple([needle] * len(columns)),
    ).fetchall()
    return [row[0] for row in rows]


# ---------------------------------------------------------------------------
# Resolution against snapshot tables and effective MDL
# ---------------------------------------------------------------------------


class _TableResolver:
    def __init__(
        self,
        out_dir: Path,
        snapshot_tables: list[dict],
        snapshot_columns: list[dict],
    ) -> None:
        self.out_dir = Path(out_dir)
        self.models_dir = self.out_dir / "mdl" / "effective" / "models"
        self.by_name: dict[str, list[dict]] = {}
        for table in snapshot_tables:
            table_id = str(table.get("table_id") or "")
            name = str(table.get("name") or "").lower()
            if not table_id or not name:
                continue
            self.by_name.setdefault(name, []).append(
                {
                    "table_id": table_id,
                    "schema_name": str(table.get("schema_name") or ""),
                    "name": name,
                }
            )
        self.columns_by_table: dict[str, set[str]] = {}
        for column in snapshot_columns:
            table_id = str(column.get("table_id") or "")
            column_name = str(column.get("column_name") or "").lower()
            if table_id and column_name:
                self.columns_by_table.setdefault(table_id, set()).add(column_name)
        self._model_cache: dict[str, dict | None] = {}
        self.models_by_table: dict[str, list[str]] = {}
        if self.models_dir.is_dir():
            for model_dir in sorted(self.models_dir.iterdir(), key=lambda p: p.name):
                if not model_dir.is_dir() or "__" not in model_dir.name:
                    continue
                suffix = model_dir.name.rsplit("__", 1)[1].lower()
                self.models_by_table.setdefault(suffix, []).append(model_dir.name)

    def _model_meta(self, model: str) -> dict | None:
        if model in self._model_cache:
            return self._model_cache[model]
        metadata_path = self.models_dir / model / "metadata.yml"
        if not metadata_path.is_file():
            self._model_cache[model] = None
            return None
        try:
            payload = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            self._model_cache[model] = None
            return None
        if not isinstance(payload, dict):
            self._model_cache[model] = None
            return None
        columns = set()
        for column in payload.get("columns") or []:
            if isinstance(column, dict) and column.get("name"):
                columns.add(str(column["name"]).lower())
        properties = payload.get("properties") or {}
        table_id = str(properties.get("rockdata_table_id") or "")
        meta = {"columns": columns, "table_id": table_id}
        self._model_cache[model] = meta
        return meta

    def resolve(
        self,
        source_table: str,
        source_field: str,
        source_dbs: list[str],
    ) -> dict:
        table_key = _clean(source_table).lower()
        field_key = _clean(source_field).lower()
        if not table_key:
            return {
                "status": "unresolved",
                "candidates": [],
                "field_exists": False,
            }
        candidates: list[dict] = []
        seen_table_ids: set[str] = set()
        for row in self.by_name.get(table_key, []):
            table_id = row["table_id"]
            if table_id in seen_table_ids:
                continue
            seen_table_ids.add(table_id)
            candidates.append(row)
        for model in self.models_by_table.get(table_key, []):
            meta = self._model_meta(model)
            if meta is None:
                continue
            table_id = meta["table_id"]
            if table_id and table_id in seen_table_ids:
                continue
            schema = model.rsplit("__", 1)[0] if "__" in model else ""
            candidate = {
                "table_id": table_id or model,
                "schema_name": schema,
                "name": table_key,
            }
            if candidate["table_id"] in seen_table_ids:
                continue
            seen_table_ids.add(candidate["table_id"])
            candidates.append(candidate)
        hints = {_clean(db).lower() for db in source_dbs if _clean(db)}
        if hints:
            preferred = [
                candidate
                for candidate in candidates
                if candidate["schema_name"].lower() in hints
                or (
                    "."
                    in candidate["table_id"]
                    and candidate["table_id"].lower().split(".")[2] in hints
                )
            ]
            if preferred:
                candidates = preferred
        resolved_candidates: list[dict] = []
        for candidate in candidates:
            table_id = candidate["table_id"]
            model = ""
            if table_id and "." in table_id:
                try:
                    model = model_name(table_id_from_str(table_id))
                except (InvalidTableId, ValueError):
                    model = ""
            if not model:
                model = candidate["schema_name"] + "__" + table_key
            model_meta = self._model_meta(model)
            columns = self.columns_by_table.get(table_id, set())
            if model_meta is not None:
                columns = columns | model_meta["columns"]
            resolved_candidates.append(
                {
                    "table_id": table_id,
                    "schema_name": candidate["schema_name"],
                    "model_name": model,
                    "model_exists": model_meta is not None,
                    "field_exists": bool(field_key) and field_key in columns,
                }
            )
        if len(resolved_candidates) == 1:
            status = "resolved"
        elif resolved_candidates:
            status = "ambiguous"
        else:
            status = "unresolved"
        return {
            "status": status,
            "candidates": resolved_candidates,
            "field_exists": any(c["field_exists"] for c in resolved_candidates),
        }


def _snapshot_snapshot(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    try:
        table_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT table_id, schema_name, name FROM tables"
            ).fetchall()
        ]
        column_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT table_id, column_name FROM columns"
            ).fetchall()
        ]
        return table_rows, column_rows
    except sqlite3.Error:
        return [], []


def _metric_public_record(row: dict) -> dict:
    record = {
        "metric_code": row["metric_code"],
        "name": row["name"],
        "suggested_name": row["suggested_name"],
        "base_metric": row["base_metric"],
        "definition": row["definition"],
        "calculation": row["calculation"],
        "metric_type": row["metric_type"],
        "unit": row["unit"],
        "precision": row["precision"],
        "fetch_logic": row["fetch_logic"],
        "l1": row["l1"],
        "l2": row["l2"],
        "level": row["level"],
        "update_frequency": row["update_frequency"],
        "five_dim": row["five_dim"],
        "source_dbs": json.loads(row["source_dbs"] or "[]"),
        "origin": row["origin"],
    }
    try:
        record["baseline"] = json.loads(row["baseline_json"] or "{}")
    except json.JSONDecodeError:
        record["baseline"] = {}
    try:
        record["raw"] = json.loads(row["raw_json"] or "{}")
    except json.JSONDecodeError:
        record["raw"] = {}
    return record


def metric_show(
    out_dir: Path, code: str, defaults: ProjectDefaults | None = None
) -> dict:
    code = _clean(code)
    if not code:
        raise MetricError("metric code is required")
    conn = _open_metrics_db(out_dir)
    try:
        rows = conn.execute(
            "SELECT metric_code, name, suggested_name, base_metric, definition,"
            " calculation, metric_type, unit, precision, fetch_logic, l1, l2,"
            " level, update_frequency, five_dim, source_dbs, source_table,"
            " source_field, source_table_key, source_field_key, origin,"
            " baseline_json, raw_json FROM metrics"
            " WHERE lower(metric_code) = lower(?) ORDER BY id",
            (code,),
        ).fetchall()
        if not rows:
            raise MetricError(f"metric not found: {code}")
        tables, columns = _snapshot_snapshot(conn)
    finally:
        conn.close()
    grouped = _group_metrics(rows)
    first = rows[0]
    result = _metric_public_record(dict(first))
    record = result
    record_groups = grouped.get(first["metric_code"])
    if record_groups:
        record["source_tables"] = record_groups["record"]["source_tables"]
        record["source_fields"] = record_groups["record"]["source_fields"]
    resolver = _TableResolver(out_dir, tables, columns)
    expanded: list[dict] = []
    for row in rows:
        resolution = resolver.resolve(
            row["source_table"], row["source_field"], record["source_dbs"]
        )
        expanded.append(
            {
                "source_table": row["source_table"],
                "source_field": row["source_field"],
                "resolution": resolution,
            }
        )
    record["row_count"] = len(expanded)
    record["rows"] = expanded
    return record


def metric_list(
    out_dir: Path,
    *,
    l1: str | None = None,
    l2: str | None = None,
    metric_type: str | None = None,
    source_table: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    conn = _open_metrics_db(out_dir)
    try:
        clauses: list[str] = []
        params: list[object] = []
        if l1:
            clauses.append("lower(l1) = lower(?)")
            params.append(l1)
        if l2:
            clauses.append("lower(l2) = lower(?)")
            params.append(l2)
        if metric_type:
            clauses.append("lower(metric_type) = lower(?)")
            params.append(metric_type)
        if source_table:
            clauses.append(
                "(lower(source_table) = lower(?) OR source_table_key = lower(?))"
            )
            params.extend([source_table, source_table])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM metrics{where}", tuple(params)
        ).fetchone()[0]
        limit = max(1, int(limit))
        offset = max(0, int(offset))
        rows = conn.execute(
            "SELECT metric_code, name, suggested_name, base_metric, definition,"
            " calculation, metric_type, unit, precision, fetch_logic, l1, l2,"
            " level, update_frequency, five_dim, source_dbs, source_table,"
            " source_field, source_table_key, source_field_key, origin,"
            " baseline_json, raw_json FROM metrics"
            f"{where} ORDER BY metric_code, source_table_key, source_field_key, id"
            " LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
    finally:
        conn.close()
    output: list[dict] = []
    for row in rows:
        item = _metric_public_record(dict(row))
        item["source_table"] = row["source_table"]
        item["source_field"] = row["source_field"]
        item.pop("baseline", None)
        item.pop("raw", None)
        output.append(item)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "rows": output,
    }


def build_report_metrics(
    out_dir: Path,
    snapshot_tables: list[dict],
    snapshot_columns: list[dict],
    conn: sqlite3.Connection,
) -> dict:
    """Payload embedded in report.html for the 指标 tab."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='metrics'"
    ).fetchone()
    metrics_meta = {
        "metric_count": 0,
        "row_count": 0,
        "overlay_hash": metrics_overlay_hash(out_dir),
        "editable_fields": list(EDITABLE_FIELDS),
        "field_labels": FIELD_LABELS,
        "all_fields": list(ALL_FIELDS),
    }
    if not exists:
        return {"metrics": [], "metrics_meta": metrics_meta}
    try:
        rows = conn.execute(
            "SELECT metric_code, name, suggested_name, base_metric, definition,"
            " calculation, metric_type, unit, precision, fetch_logic, l1, l2,"
            " level, update_frequency, five_dim, source_dbs, source_table,"
            " source_field, source_table_key, source_field_key, origin,"
            " baseline_json, raw_json FROM metrics ORDER BY metric_code, id"
        ).fetchall()
    except sqlite3.Error:
        return {"metrics": [], "metrics_meta": metrics_meta}
    grouped = _group_metrics(rows)
    resolver = _TableResolver(out_dir, snapshot_tables, snapshot_columns)
    metrics: list[dict] = []
    total_rows = 0
    for code in sorted(grouped):
        entry = grouped[code]
        record = entry["record"]
        payload = _metric_public_record(
            {
                "metric_code": record["metric_code"],
                "name": record["name"],
                "suggested_name": record["suggested_name"],
                "base_metric": record["base_metric"],
                "definition": record["definition"],
                "calculation": record["calculation"],
                "metric_type": record["metric_type"],
                "unit": record["unit"],
                "precision": record["precision"],
                "fetch_logic": record["fetch_logic"],
                "l1": record["l1"],
                "l2": record["l2"],
                "level": record["level"],
                "update_frequency": record["update_frequency"],
                "five_dim": record["five_dim"],
                "source_dbs": json.dumps(record["source_dbs"], ensure_ascii=False),
                "origin": record["origin"],
                "baseline_json": record["baseline_json"],
                "raw_json": record["raw_json"],
            }
        )
        payload["source_tables"] = list(record["source_tables"])
        payload["source_fields"] = list(record["source_fields"])
        expanded = []
        for row in entry["rows"]:
            resolution = resolver.resolve(
                row["source_table"], row["source_field"], record["source_dbs"]
            )
            expanded.append(
                {
                    "source_table": row["source_table"],
                    "source_field": row["source_field"],
                    "resolution": resolution,
                }
            )
        payload["rows"] = expanded
        total_rows += len(expanded)
        metrics.append(payload)
    overlay, _ = load_metrics_overlay(out_dir)
    metrics_meta["metric_count"] = len(metrics)
    metrics_meta["row_count"] = total_rows
    metrics_meta["deleted"] = list(overlay.get("deleted") or [])
    return {"metrics": metrics, "metrics_meta": metrics_meta}
