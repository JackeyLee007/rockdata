"""Self-contained HTML force-directed visualization and Markdown report.

``write_reports`` reads the built SQLite snapshot **read-only** and writes
two artefacts into the build output directory:

* ``report.html`` — a fully offline page with three tabs: a force-directed
  canvas view of the task dependency graph, a force-directed canvas view of
  the table/field lineage graph, and a static report. All data is embedded
  as one ``window.ROCKDATA`` JSON blob (with ``</`` escaped), all CSS/JS is
  inline, and nothing references the network.
* ``report.md`` — headline statistics, hub nodes, isolated tables, tables
  missing column metadata, unparsed SQL and the conflict list.

The interactive behaviour (tab switching, physics simulation via
``requestAnimationFrame``, node dragging, click-to-detail panel, search
filtering) is implemented in vanilla JavaScript with no dependencies.
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import sqlite3
from pathlib import Path

from rockdata.config import ProjectDefaults
from rockdata.ids import InvalidTableId, model_name, table_id_from_str
from rockdata.mdl import MdlOverlay, OverlayError, load_overlay
from rockdata.metrics import build_report_metrics
from rockdata.report_semantic_js import SEMANTIC_JS
from rockdata.report_metrics_js import METRICS_JS
from rockdata.report_layout import build_report_layouts

_HUB_LIMIT = 10
_MAX_SQL_EMBED = 4000


# ---------------------------------------------------------------------------
# data gathering (read-only)
# ---------------------------------------------------------------------------


def _rows(conn: sqlite3.Connection, sql: str) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(row) for row in conn.execute(sql)]


def _empty_overlay_payload() -> dict:
    return {
        "semantic": {"tables": {}, "transforms": [], "synonyms": []},
        "canonical": {"canonical_fields": []},
        "relationships": {"relationships": []},
    }


def _overlay_payload(overlay: MdlOverlay) -> dict:
    """Convert a loaded overlay into the JSON baseline embedded in the report."""
    payload = _empty_overlay_payload()
    semantic = payload["semantic"]
    for table_id in sorted(overlay.table_descriptions):
        description, source = overlay.table_descriptions[table_id]
        entry = semantic["tables"].setdefault(table_id, {})
        entry["description"] = description
        entry["source"] = source
    for field, (description, source) in sorted(overlay.column_descriptions.items()):
        table_id, _, column = field.rpartition(".")
        if not table_id or not column:
            continue
        entry = semantic["tables"].setdefault(table_id, {})
        entry.setdefault("columns", {})[column] = {
            "description": description,
            "source": source,
        }
    semantic["transforms"] = [
        {
            "from": transform.from_field,
            "to": transform.to_field,
            "description": transform.description,
            "source": transform.source,
        }
        for transform in overlay.transforms
    ]
    semantic["synonyms"] = [
        {"fields": list(group.fields), "reason": group.reason}
        for group in overlay.synonyms
    ]
    payload["canonical"]["canonical_fields"] = [
        {
            "field": decl.field,
            "aliases": list(decl.aliases),
            "reason": decl.reason,
        }
        for decl in overlay.canonical
    ]
    payload["relationships"]["relationships"] = [
        {
            "name": rel.name,
            "models": list(rel.models),
            "join_type": rel.join_type,
            "condition": rel.condition,
        }
        for rel in overlay.human_relationships
    ]
    return payload


def _load_overlay_baseline(db_path: Path, meta: dict[str, str]) -> dict:
    defaults = ProjectDefaults(
        datasource=meta.get("default_datasource", "spark_catalog"),
        catalog=meta.get("default_catalog", "spark_catalog"),
        schema=meta.get("default_schema", "default"),
    )
    overlay_dir = Path(db_path).parent / "mdl" / "overlay"
    try:
        overlay = load_overlay(overlay_dir, defaults)
    except OverlayError:
        overlay = MdlOverlay()
    payload = _overlay_payload(overlay)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return {
        "overlay": payload,
        "overlay_hash": digest,
        "defaults": {
            "datasource": defaults.datasource,
            "catalog": defaults.catalog,
            "schema": defaults.schema,
        },
    }


def _gather(db_path: Path) -> dict:
    """Read every graph table plus derived stats from the snapshot."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        task_columns = {
            row["name"] for row in _rows(conn, "PRAGMA table_info(tasks)")
        }
        extra_task_columns = [
            name
            for name in (
                "description",
                "owner",
                "cron",
                "script_id",
                "project_id",
                "self_task_id",
            )
            if name in task_columns
        ]
        tasks = _rows(
            conn,
            "SELECT task_id, name, project, path, datasource, language, sql"
            + "".join(", " + name for name in extra_task_columns)
            + " FROM tasks ORDER BY task_id",
        )
        for task in tasks:
            for name in (
                "description",
                "owner",
                "cron",
                "script_id",
                "project_id",
                "self_task_id",
            ):
                task.setdefault(name, "")
            sql_text = task["sql"] or ""
            if len(sql_text) > _MAX_SQL_EMBED:
                task["sql"] = sql_text[:_MAX_SQL_EMBED] + "\n-- ...已截断"
        task_deps = _rows(
            conn,
            "SELECT from_task_id, to_task_id, dep_type FROM task_deps"
            " ORDER BY from_task_id, to_task_id",
        )
        task_slots = _rows(
            conn,
            "SELECT task_id, slot_type, table_id, upstream_task_id, is_intermediate,"
            " ordinal FROM task_slots ORDER BY task_id, slot_type, ordinal",
        )
        tables = _rows(
            conn,
            "SELECT table_id, datasource, catalog, schema_name, name, is_intermediate,"
            " description, description_source FROM tables ORDER BY table_id",
        )
        columns = _rows(
            conn,
            "SELECT table_id, column_name, data_type, description, description_source,"
            " is_canonical, ordinal FROM columns ORDER BY table_id, ordinal, column_name",
        )
        table_lineage = _rows(
            conn,
            "SELECT from_table_id, to_table_id, task_id, source, verification"
            " FROM table_lineage ORDER BY from_table_id, to_table_id, task_id",
        )
        column_lineage = _rows(
            conn,
            "SELECT from_table_id, from_column, to_table_id, to_column, task_id,"
            " expression, expr_description, expr_description_source, source,"
            " verification FROM column_lineage"
            " ORDER BY from_table_id, from_column, to_table_id, to_column, task_id",
        )
        conflicts = _rows(
            conn,
            "SELECT id, kind, table_id, column_name, related_table_id, related_column,"
            " summary, evidence, canonical_field FROM conflicts ORDER BY id",
        )
        unparsed = _rows(
            conn,
            "SELECT task_id, source_file, reason FROM unparsed_sql ORDER BY task_id",
        )
        meta_rows = _rows(conn, "SELECT key, value FROM meta")
        meta = {row["key"]: row["value"] for row in meta_rows}
        try:
            warnings = json.loads(meta.get("build_warnings", "[]"))
        except (json.JSONDecodeError, TypeError):
            warnings = ["snapshot contains invalid build warning metadata"]
        if not isinstance(warnings, list):
            warnings = [str(warnings)]
        warnings = [str(warning) for warning in warnings]
        missing_metadata = [
            row["table_id"]
            for row in _rows(
                conn,
                "SELECT t.table_id FROM tables t WHERE NOT EXISTS"
                " (SELECT 1 FROM columns c WHERE c.table_id = t.table_id"
                " AND c.data_type <> '') ORDER BY t.table_id",
            )
        ]
        stats = {
            "tasks": len(tasks),
            "task_slots": len(task_slots),
            "task_deps": len(task_deps),
            "tables": len(tables),
            "columns": len(columns),
            "table_lineage": len(table_lineage),
            "column_lineage": len(column_lineage),
            "conflicts": len(conflicts),
            "unparsed": len(unparsed),
            "warnings": len(warnings),
        }
        metrics_payload = build_report_metrics(
            Path(db_path).parent, tables, columns, conn
        )
        layouts_payload = build_report_layouts(
            tasks=tasks,
            task_deps=task_deps,
            tables=tables,
            columns=columns,
            table_lineage=table_lineage,
            column_lineage=column_lineage,
        )
    finally:
        conn.close()

    # hub nodes: degree = lineage-edge endpoints (+ slot references) / dep edges
    table_lineage_deg: dict[str, int] = {}
    slot_tables: set[str] = set()
    for edge in table_lineage:
        table_lineage_deg[edge["from_table_id"]] = (
            table_lineage_deg.get(edge["from_table_id"], 0) + 1
        )
        table_lineage_deg[edge["to_table_id"]] = (
            table_lineage_deg.get(edge["to_table_id"], 0) + 1
        )
    for slot in task_slots:
        slot_tables.add(slot["table_id"])
    known_tables = {table["table_id"] for table in tables}
    table_deg = {
        tid: table_lineage_deg.get(tid, 0) + (1 if tid in slot_tables else 0)
        for tid in known_tables
    }
    hub_tables = [
        {"table_id": tid, "degree": deg}
        for tid, deg in sorted(table_deg.items(), key=lambda kv: (-kv[1], kv[0]))[
            :_HUB_LIMIT
        ]
    ]
    isolated_tables = sorted(
        tid for tid in known_tables if table_lineage_deg.get(tid, 0) == 0 and tid not in slot_tables
    )

    task_deg: dict[str, int] = {}
    task_names = {task["task_id"]: task["name"] for task in tasks}
    for dep in task_deps:
        task_deg[dep["from_task_id"]] = task_deg.get(dep["from_task_id"], 0) + 1
        task_deg[dep["to_task_id"]] = task_deg.get(dep["to_task_id"], 0) + 1
    hub_tasks = [
        {"task_id": tid, "name": task_names.get(tid, ""), "degree": deg}
        for tid, deg in sorted(task_deg.items(), key=lambda kv: (-kv[1], kv[0]))[
            :_HUB_LIMIT
        ]
    ]

    for table in tables:
        try:
            table["model_name"] = model_name(table_id_from_str(table["table_id"]))
        except InvalidTableId:
            table["model_name"] = ""
    overlay_baseline = _load_overlay_baseline(db_path, meta)

    return {
        "tasks": tasks,
        "task_deps": task_deps,
        "task_slots": task_slots,
        "tables": tables,
        "columns": columns,
        "table_lineage": table_lineage,
        "column_lineage": column_lineage,
        "conflicts": conflicts,
        "unparsed_sql": unparsed,
        "unparsed": unparsed,
        "warnings": warnings,
        "stats": stats,
        "hub_tables": hub_tables,
        "hub_tasks": hub_tasks,
        "isolated_tables": isolated_tables,
        "missing_metadata": missing_metadata,
        "config_path": meta.get("config_path", ""),
        **overlay_baseline,
        **metrics_payload,
        "layouts": layouts_payload,
    }


# ---------------------------------------------------------------------------
# markdown report
# ---------------------------------------------------------------------------


def _md_cell(value: object) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def _render_markdown(data: dict) -> str:
    stats = data["stats"]
    lines: list[str] = []
    lines.append("# rockdata 图谱报告")
    lines.append("")
    lines.append("## 统计")
    lines.append("")
    lines.append("| 指标 | 数量 |")
    lines.append("| --- | --- |")
    for label, key in (
        ("任务", "tasks"),
        ("任务槽位", "task_slots"),
        ("任务依赖边", "task_deps"),
        ("表", "tables"),
        ("字段", "columns"),
        ("表血缘边", "table_lineage"),
        ("字段血缘边", "column_lineage"),
        ("冲突", "conflicts"),
        ("未解析 SQL", "unparsed"),
        ("构建警告", "warnings"),
    ):
        lines.append(f"| {label} | {stats[key]} |")
    lines.append("")

    lines.append("## 关键节点")
    lines.append("")
    lines.append("### 表节点（度数 Top 10）")
    lines.append("")
    lines.append("| 表 | 度数 |")
    lines.append("| --- | --- |")
    if data["hub_tables"]:
        for row in data["hub_tables"]:
            lines.append(f"| {_md_cell(row['table_id'])} | {row['degree']} |")
    else:
        lines.append("| 无 | 0 |")
    lines.append("")
    lines.append("### 任务节点（度数 Top 10）")
    lines.append("")
    lines.append("| 任务 | 名称 | 度数 |")
    lines.append("| --- | --- | --- |")
    if data["hub_tasks"]:
        for row in data["hub_tasks"]:
            lines.append(
                f"| {_md_cell(row['task_id'])} | {_md_cell(row['name'])} | {row['degree']} |"
            )
    else:
        lines.append("| 无 | | 0 |")
    lines.append("")

    lines.append("## 孤立表")
    lines.append("")
    lines.append("无表血缘边且无任务槽位引用的表。")
    lines.append("")
    if data["isolated_tables"]:
        lines.extend(f"- {_md_cell(tid)}" for tid in data["isolated_tables"])
    else:
        lines.append("- 无")
    lines.append("")

    lines.append("## 缺元数据表")
    lines.append("")
    lines.append("没有任何带类型字段（`data_type` 非空）的表，需要补充文本元数据。")
    lines.append("")
    if data["missing_metadata"]:
        lines.extend(f"- {_md_cell(tid)}" for tid in data["missing_metadata"])
    else:
        lines.append("- 无")
    lines.append("")

    lines.append("## 构建警告")
    lines.append("")
    if data["warnings"]:
        lines.extend(f"- {_md_cell(warning)}" for warning in data["warnings"])
    else:
        lines.append("无。")
    lines.append("")

    lines.append("## 未解析 SQL")
    lines.append("")
    if data["unparsed_sql"]:
        lines.append("| 任务 | 文件 | 原因 |")
        lines.append("| --- | --- | --- |")
        for row in data["unparsed_sql"]:
            lines.append(
                f"| {_md_cell(row['task_id'])} | {_md_cell(row['source_file'])}"
                f" | {_md_cell(row['reason'])} |"
            )
    else:
        lines.append("无。")
    lines.append("")

    lines.append("## 冲突列表")
    lines.append("")
    if data["conflicts"]:
        lines.append("| 类型 | 表 | 字段 | 关联 | 概要 | 标准字段 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for row in data["conflicts"]:
            related = (
                f"{row['related_table_id']}.{row['related_column']}"
                if row["related_table_id"]
                else ""
            )
            lines.append(
                f"| {_md_cell(row['kind'])} | {_md_cell(row['table_id'])}"
                f" | {_md_cell(row['column_name'])} | {_md_cell(related)}"
                f" | {_md_cell(row['summary'])} | {_md_cell(row['canonical_field'])} |"
            )
    else:
        lines.append("无。")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# html report
# ---------------------------------------------------------------------------


def _h(value: object) -> str:
    return _html.escape(str(value if value is not None else ""))


def _html_list(items: list[str]) -> str:
    if not items:
        return "<p>无</p>"
    return "<ul>" + "".join(f"<li>{_h(item)}</li>" for item in items) + "</ul>"


def _render_report_section(data: dict) -> str:
    """The static content of the 报告 tab."""
    stats = data["stats"]
    parts: list[str] = []
    parts.append("<h2>统计</h2>")
    parts.append(
        "<table class='grid'><tr><th>指标</th><th>数量</th></tr>"
        + "".join(
            f"<tr><td>{_h(label)}</td><td>{_h(stats[key])}</td></tr>"
            for label, key in (
                ("任务", "tasks"),
                ("任务槽位", "task_slots"),
                ("任务依赖边", "task_deps"),
                ("表", "tables"),
                ("字段", "columns"),
                ("表血缘边", "table_lineage"),
                ("字段血缘边", "column_lineage"),
                ("冲突", "conflicts"),
                ("未解析 SQL", "unparsed"),
            )
        )
        + "</table>"
    )
    parts.append("<h2>关键节点</h2>")
    parts.append("<h3>表节点（度数 Top 10）</h3>")
    parts.append(
        "<table class='grid'><tr><th>表</th><th>度数</th></tr>"
        + "".join(
            f"<tr><td>{_h(row['table_id'])}</td><td>{_h(row['degree'])}</td></tr>"
            for row in data["hub_tables"]
        )
        + "</table>"
        if data["hub_tables"]
        else "<p>无</p>"
    )
    parts.append("<h3>任务节点（度数 Top 10）</h3>")
    parts.append(
        "<table class='grid'><tr><th>任务</th><th>名称</th><th>度数</th></tr>"
        + "".join(
            f"<tr><td>{_h(row['task_id'])}</td><td>{_h(row['name'])}</td>"
            f"<td>{_h(row['degree'])}</td></tr>"
            for row in data["hub_tasks"]
        )
        + "</table>"
        if data["hub_tasks"]
        else "<p>无</p>"
    )
    parts.append("<h2>孤立表</h2>")
    parts.append("<p>无表血缘边且无任务槽位引用的表。</p>")
    parts.append(_html_list(data["isolated_tables"]))
    parts.append("<h2>缺元数据表</h2>")
    parts.append("<p>没有任何带类型字段（data_type 非空）的表，需要补充文本元数据。</p>")
    parts.append(_html_list(data["missing_metadata"]))
    parts.append("<h2>构建警告</h2>")
    parts.append(_html_list(data["warnings"]))
    parts.append("<h2>未解析 SQL</h2>")
    if data["unparsed_sql"]:
        parts.append(
            "<table class='grid'><tr><th>任务</th><th>文件</th><th>原因</th></tr>"
            + "".join(
                f"<tr><td>{_h(row['task_id'])}</td><td>{_h(row['source_file'])}</td>"
                f"<td>{_h(row['reason'])}</td></tr>"
                for row in data["unparsed_sql"]
            )
            + "</table>"
        )
    else:
        parts.append("<p>无</p>")
    parts.append("<h2>冲突列表</h2>")
    if data["conflicts"]:
        parts.append(
            "<table class='grid'><tr><th>类型</th><th>表</th><th>字段</th>"
            "<th>关联</th><th>概要</th><th>标准字段</th></tr>"
            + "".join(
                "<tr><td>{kind}</td><td>{table}</td><td>{column}</td><td>{related}</td>"
                "<td>{summary}</td><td>{canonical}</td></tr>".format(
                    kind=_h(row["kind"]),
                    table=_h(row["table_id"]),
                    column=_h(row["column_name"]),
                    related=_h(
                        f"{row['related_table_id']}.{row['related_column']}"
                        if row["related_table_id"]
                        else ""
                    ),
                    summary=_h(row["summary"]),
                    canonical=_h(row["canonical_field"]),
                )
                for row in data["conflicts"]
            )
            + "</table>"
        )
    else:
        parts.append("<p>无</p>")
    return "\n".join(parts)


_TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>rockdata 图谱报告</title>
<style>
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
       background: #f4f6fa; color: #1e293b; }
header { background: #0f172a; color: #e2e8f0; padding: 10px 18px; }
header h1 { font-size: 16px; margin: 0 0 8px 0; font-weight: 600; }
#tabs { display: flex; gap: 6px; }
#tabs button { background: #1e293b; color: #cbd5e1; border: 1px solid #334155;
               border-radius: 6px 6px 0 0; padding: 6px 14px; cursor: pointer; font-size: 13px; }
#tabs button.active { background: #f4f6fa; color: #0f172a; font-weight: 600; }
#toolbar { padding: 8px 18px; background: #e2e8f0; display: flex; align-items: center;
           gap: 8px; flex-wrap: wrap; }
#toolbar button, #toolbar select { padding: 5px 10px; border: 1px solid #94a3b8;
           border-radius: 6px; background: #ffffff; font-size: 12px; cursor: pointer; }
#toolbar button:disabled { opacity: 0.45; cursor: default; }
.search-box { position: relative; }
#search { width: 320px; max-width: 90%; padding: 6px 10px; border: 1px solid #94a3b8;
          border-radius: 6px; font-size: 13px; }
.search-results { position: absolute; top: 100%; left: 0; z-index: 20; width: 420px;
                  max-width: 90vw; max-height: 320px; overflow-y: auto; background: #ffffff;
                  border: 1px solid #94a3b8; border-radius: 6px; margin-top: 2px;
                  box-shadow: 0 6px 18px rgba(15,23,42,0.18); display: none; }
.search-results.open { display: block; }
.search-item { padding: 6px 10px; font-size: 12px; cursor: pointer;
               border-bottom: 1px solid #f1f5f9; }
.search-item:hover { background: #eff6ff; }
.search-item .sid { color: #64748b; margin-left: 6px; }
.search-item .skind { display: inline-block; font-size: 10px; color: #475569;
                      background: #e2e8f0; border-radius: 4px; padding: 0 4px;
                      margin-right: 6px; }
#mode-label { font-size: 12px; color: #334155; margin-left: auto; }
.tool-check { font-size: 12px; color: #334155; display: inline-flex; align-items: center;
              gap: 4px; }
#semantic-status { font-size: 12px; color: #b45309; }
#semantic-banner { display: none; padding: 6px 18px; background: #fef3c7; color: #78350f;
                   font-size: 12px; border-bottom: 1px solid #fcd34d; }
#semantic-banner.show { display: block; }
.sem-section { margin-top: 12px; border-top: 1px solid #e2e8f0; padding-top: 8px; }
.sem-section h4 { margin: 4px 0 6px 0; font-size: 13px; color: #334155; }
.sem-row { font-size: 12px; margin: 5px 0; line-height: 1.5; word-break: break-all; }
.sem-label { color: #64748b; }
.sem-empty { color: #64748b; font-size: 12px; }
.sem-expr { color: #475569; font-size: 11px; }
.src-tag { display: inline-block; font-size: 10px; color: #475569; background: #e2e8f0;
           border-radius: 3px; padding: 0 4px; vertical-align: middle; }
.sem-btn { font-size: 11px; padding: 2px 6px; border: 1px solid #94a3b8; border-radius: 4px;
           background: #ffffff; color: #0f172a; cursor: pointer; }
.sem-btn-primary { border-color: #1d4ed8; color: #1d4ed8; background: #eff6ff; }
.sem-edit-form { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px;
                 padding: 8px; margin: 6px 0; }
.sem-edit-form label { display: block; font-size: 11px; color: #475569; margin: 4px 0; }
.sem-edit-form input, .sem-edit-form textarea, .sem-edit-form select {
  width: 100%; box-sizing: border-box; font-size: 12px; padding: 4px 6px;
  border: 1px solid #94a3b8; border-radius: 4px; font-family: inherit; }
.sem-form-title { font-size: 12px; font-weight: 600; margin-bottom: 4px; color: #0f172a; }
.sem-form-actions { margin-top: 6px; display: flex; gap: 6px; }
.sem-join-builder { margin-top: 8px; padding-top: 8px; border-top: 1px dashed #cbd5e1; }
.sem-combo { position: relative; }
.sem-combo-list { display: none; position: absolute; left: 0; right: 0; top: 100%; z-index: 40;
                  max-height: 220px; overflow-y: auto; background: #ffffff;
                  border: 1px solid #94a3b8; border-radius: 4px;
                  box-shadow: 0 4px 12px rgba(15,23,42,0.15); }
.sem-combo-list.open { display: block; }
.sem-combo-item { padding: 4px 6px; font-size: 12px; cursor: pointer; }
.sem-combo-item:hover { background: #eff6ff; }
.sem-combo-empty { padding: 4px 6px; font-size: 11px; color: #64748b; }
#semantic-dialog { display: none; position: fixed; inset: 0; z-index: 60;
                   background: rgba(15,23,42,0.35); align-items: center;
                   justify-content: center; }
#semantic-dialog.open { display: flex; }
#semantic-dialog .panel { background: #ffffff; border-radius: 8px; padding: 14px 16px;
                          width: min(560px, 90vw); max-height: 80vh; overflow: auto; }
#semantic-dialog h3 { margin: 0 0 8px 0; font-size: 15px; }
.sem-dialog-hint { font-size: 12px; color: #475569; }
.sem-dialog-row { display: flex; align-items: center; gap: 8px; margin: 6px 0;
                  font-size: 12px; }
.sem-dialog-row b { min-width: 140px; }
#detail .focus-btn { margin: 2px 0 8px 0; padding: 5px 10px; border: 1px solid #1d4ed8;
                     background: #eff6ff; color: #1d4ed8; border-radius: 6px; font-size: 12px;
                     cursor: pointer; }
#detail .sync-meta-btn, #detail .sync-task-btn { margin: 2px 0 8px 6px; padding: 5px 10px;
  border: 1px solid #1d4ed8; background: #eff6ff; color: #1d4ed8; border-radius: 6px;
  font-size: 12px; cursor: pointer; }
#semantic-dialog .sem-cmd { background: #0f172a; color: #e2e8f0; padding: 8px;
                            border-radius: 6px; font-size: 12px; white-space: pre-wrap;
                            word-break: break-all; }
main { display: flex; align-items: stretch; gap: 0; padding: 10px 18px; }
#panel-resizer { flex: 0 0 10px; cursor: col-resize; position: relative; touch-action: none; }
#panel-resizer::before { content: ""; position: absolute; top: 0; bottom: 0; left: 4px; width: 2px;
                         background: #cbd5e1; border-radius: 1px; }
#panel-resizer:hover::before, #panel-resizer.dragging::before {
  background: #2563eb; width: 4px; left: 3px;
}
section.view { display: none; flex: 1 1 auto; min-width: 0; }
section.view.active { display: block; }
.graph-wrap { position: relative; background: #ffffff; border: 1px solid #cbd5e1;
              border-radius: 8px; }
canvas { display: block; }
.note { padding: 4px 10px; color: #64748b; font-size: 12px; }
#detail { width: 340px; flex: 0 0 340px; background: #ffffff; border: 1px solid #cbd5e1;
          border-radius: 8px; padding: 12px 14px; overflow-y: auto; max-height: 80vh; }
#detail h3 { margin: 4px 0; font-size: 15px; word-break: break-all; }
#detail .kind { color: #64748b; font-size: 12px; margin: 2px 0 10px 0; }
#detail h4 { margin: 12px 0 4px 0; font-size: 13px; color: #334155; }
.kv { display: flex; gap: 8px; font-size: 12px; margin: 3px 0; }
.kv span { color: #64748b; flex: 0 0 70px; }
.kv b { font-weight: 500; word-break: break-all; }
table.grid, #detail table { border-collapse: collapse; font-size: 12px; margin: 6px 0; }
table.grid th, table.grid td, #detail th, #detail td { border: 1px solid #cbd5e1;
                                                       padding: 3px 8px; text-align: left; }
table.grid th { background: #e2e8f0; }
#detail pre { background: #0f172a; color: #e2e8f0; padding: 8px; border-radius: 6px;
              font-size: 11px; overflow-x: auto; white-space: pre-wrap; word-break: break-all; }
.report h2 { font-size: 15px; margin: 18px 0 6px 0; border-bottom: 1px solid #cbd5e1;
             padding-bottom: 3px; }
.report h3 { font-size: 13px; margin: 10px 0 4px 0; color: #334155; }
.report { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 14px 18px; }
/* metrics tab */
.metrics-view { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px;
  padding: 12px 14px; max-height: 82vh; display: flex; flex-direction: column; gap: 8px; }
.metrics-controls { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.metrics-controls input, .metrics-controls select, .metrics-controls button {
  font-size: 12px; padding: 5px 8px; border: 1px solid #94a3b8; border-radius: 6px;
  background: #ffffff; }
.metrics-controls input { width: 260px; }
.metrics-controls button { cursor: pointer; }
#metrics-status { font-size: 12px; color: #475569; margin-left: auto; }
.metrics-table-wrap { overflow: auto; max-height: 62vh; border: 1px solid #e2e8f0; border-radius: 6px; }
table#metrics-table { border-collapse: collapse; width: 100%; font-size: 12px; }
table#metrics-table th, table#metrics-table td { border-bottom: 1px solid #e2e8f0;
  padding: 4px 8px; text-align: left; vertical-align: top; }
table#metrics-table th { background: #f1f5f9; position: sticky; top: 0; z-index: 1; }
table#metrics-table tr.metric-row { cursor: pointer; }
table#metrics-table tr.metric-row:hover { background: #eff6ff; }
table#metrics-table tr.metric-row.selected { background: #dbeafe; }
.metrics-status-resolved { color: #047857; }
.metrics-status-ambiguous { color: #b45309; }
.metrics-status-unresolved { color: #b91c1c; }
.metrics-pager { display: flex; gap: 8px; align-items: center; font-size: 12px; color: #475569; }
.metrics-pager button { font-size: 12px; padding: 3px 8px; border: 1px solid #94a3b8;
  border-radius: 4px; background: #ffffff; cursor: pointer; }
.metrics-pager button:disabled { opacity: 0.45; cursor: default; }
#metrics-yaml-preview { display: none; width: 100%; min-height: 120px; font-family: monospace;
  font-size: 11px; border: 1px solid #94a3b8; border-radius: 6px; padding: 6px; }
#metrics-yaml-preview.open { display: block; }
.metric-form label { display: block; font-size: 11px; color: #475569; margin: 6px 0; }
.metric-form input, .metric-form textarea, .metric-form select {
  width: 100%; box-sizing: border-box; font-size: 12px; padding: 4px 6px;
  border: 1px solid #94a3b8; border-radius: 4px; font-family: inherit; }
.metric-form textarea { min-height: 52px; }
.metric-readonly { font-size: 12px; color: #334155; margin: 3px 0; word-break: break-all; }
.metric-row-detail { font-size: 11px; margin: 3px 0; padding: 4px; background: #f8fafc;
  border: 1px solid #e2e8f0; border-radius: 4px; word-break: break-all; }
.metric-delete-btn { border-color: #b91c1c; color: #b91c1c; background: #fef2f2; }
</style>
</head>
<body>
<header>
  <h1>rockdata 图谱报告</h1>
  <nav id="tabs">
    <button data-tab="task" class="active">任务依赖图</button>
    <button data-tab="lineage">表/字段血缘图</button>
    <button data-tab="metrics">指标</button>
    <button data-tab="report">报告</button>
  </nav>
</header>
<div id="toolbar">
  <div class="search-box">
    <input id="search" type="text" placeholder="搜索节点名称 / ID，选中即聚焦..." autocomplete="off">
    <div id="search-results" class="search-results"></div>
  </div>
  <button id="btn-overview" type="button">全图</button>
  <button id="btn-back" type="button" disabled>返回</button>
  <button id="btn-reset-layout" type="button" disabled>重置布局</button>
  <button id="btn-reshuffle-layout" type="button" disabled>重新打乱</button>
  <select id="focus-depth" title="上下游跳数">
    <option value="1">1 跳</option>
    <option value="2">2 跳</option>
    <option value="3">3 跳</option>
  </select>
  <label class="tool-check"><input type="checkbox" id="show-fields"> 显示字段</label>
  <span id="mode-label">全图</span>
  <span id="semantic-status"></span>
  <button id="btn-export-semantic" type="button" disabled>导出语义</button>
  <button id="btn-write-semantic" type="button" disabled>写入 overlay</button>
</div>
<div id="semantic-banner"></div>
<div id="semantic-dialog"></div>
<main id="main">
  <section id="view-task" class="view active">
    <div class="graph-wrap"><canvas id="canvas-task"></canvas></div>
    <div id="note-task" class="note"></div>
  </section>
  <section id="view-lineage" class="view">
    <div class="graph-wrap"><canvas id="canvas-lineage"></canvas></div>
    <div id="note-lineage" class="note"></div>
  </section>
  <section id="view-metrics" class="view"><div id="metrics-view" class="metrics-view"></div></section>
  <section id="view-report" class="view"><div class="report">
__REPORT_HTML__
  </div></section>
  <div id="panel-resizer" role="separator" aria-orientation="vertical"
       title="拖动调整详情面板宽度"></div>
  <aside id="detail">
    <h3>节点详情</h3>
    <div id="detail-body"><p>点击图中的节点查看详情。</p></div>
  </aside>
</main>
<script>
window.ROCKDATA = __DATA_JSON__;
(function () {
  "use strict";
  var DATA = window.ROCKDATA;
  var MAX_NODES = 1200;
  var FOCUS_MAX = 300;
  var HOP_X = 180;
  var Y_GAP = 44;
  var VIEW_HEIGHT = 620;
  var COLORS = {
    task: "#2563eb",
    table: "#d97706",
    field: "#059669",
    member: "rgba(100,116,139,0.12)",
    fieldLineage: "rgba(16,185,129,0.6)",
    other: "rgba(71,85,105,0.55)"
  };
  var state = { selected: null, query: "" };

  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/[&<>"']/g, function (ch) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
      });
  }
  function kv(k, v) {
    return "<div class='kv'><span>" + esc(k) + "</span><b>" + esc(v) + "</b></div>";
  }

  // ---------- graph construction ----------
  function buildTaskGraph() {
    var nodes = [], edges = [], known = {};
    DATA.tasks.forEach(function (t) {
      known[t.task_id] = true;
      nodes.push({ id: t.task_id, label: t.name || t.task_id, kind: "task", ref: t,
                   x: 0, y: 0, vx: 0, vy: 0, deg: 0 });
    });
    DATA.task_deps.forEach(function (d) {
      if (known[d.from_task_id] && known[d.to_task_id]) {
        edges.push({ source: d.from_task_id, target: d.to_task_id, kind: "dep", ref: d });
      }
    });
    return { nodes: nodes, edges: edges };
  }

  function buildLineageGraph(showFields) {
    var nodes = [], edges = [], known = {};
    DATA.tables.forEach(function (t) {
      known[t.table_id] = true;
      nodes.push({ id: t.table_id, label: t.name || t.table_id, kind: "table", ref: t,
                   x: 0, y: 0, vx: 0, vy: 0, deg: 0 });
    });
    if (showFields) {
      DATA.columns.forEach(function (c) {
        if (!known[c.table_id]) { return; }
        var id = c.table_id + "#" + c.column_name;
        known[id] = true;
        nodes.push({ id: id, label: c.column_name, kind: "field", ref: c,
                     x: 0, y: 0, vx: 0, vy: 0, deg: 0 });
        edges.push({ source: c.table_id, target: id, kind: "member", ref: c });
      });
    }
    var seenTableEdge = {};
    DATA.table_lineage.forEach(function (l) {
      if (known[l.from_table_id] && known[l.to_table_id]) {
        if (!showFields) {
          var key = l.from_table_id + "\u0000" + l.to_table_id;
          if (seenTableEdge[key]) { return; }
          seenTableEdge[key] = true;
        }
        edges.push({ source: l.from_table_id, target: l.to_table_id,
                     kind: "tablelineage", ref: l });
      }
    });
    if (showFields) {
      DATA.column_lineage.forEach(function (l) {
        var from = l.from_table_id + "#" + l.from_column;
        var to = l.to_table_id + "#" + l.to_column;
        if (known[from] && known[to]) {
          edges.push({ source: from, target: to, kind: "fieldlineage", ref: l });
        }
      });
    }
    return { nodes: nodes, edges: edges };
  }

  function capGraph(graph) {
    if (graph.nodes.length <= MAX_NODES) { return graph; }
    var deg = {};
    graph.edges.forEach(function (e) {
      deg[e.source] = (deg[e.source] || 0) + 1;
      deg[e.target] = (deg[e.target] || 0) + 1;
    });
    graph.nodes.forEach(function (n) { n.deg = deg[n.id] || 0; });
    var keep = {};
    graph.nodes.slice().sort(function (a, b) { return b.deg - a.deg; })
      .slice(0, MAX_NODES).forEach(function (n) { keep[n.id] = true; });
    return {
      nodes: graph.nodes.filter(function (n) { return keep[n.id]; }),
      edges: graph.edges.filter(function (e) { return keep[e.source] && keep[e.target]; }),
      total: graph.nodes.length
    };
  }

  // ---------- graph caches ----------
  var graphCache = {};
  function getTaskGraph() {
    if (!graphCache.task) { graphCache.task = buildTaskGraph(); }
    return graphCache.task;
  }
  function getLineageGraph(showFields) {
    if (showFields) {
      if (!graphCache.lineageFields) { graphCache.lineageFields = buildLineageGraph(true); }
      return graphCache.lineageFields;
    }
    if (!graphCache.lineageTables) { graphCache.lineageTables = buildLineageGraph(false); }
    return graphCache.lineageTables;
  }

  function graphIndex(g) {
    if (!g._byId) {
      var m = {};
      g.nodes.forEach(function (n) { m[n.id] = n; });
      g._byId = m;
    }
    return g._byId;
  }

  function graphAdjacency(g) {
    if (!g._adj) {
      var up = {}, down = {};
      g.edges.forEach(function (e) {
        if (e.kind === "member") { return; }
        if (!down[e.source]) { down[e.source] = []; }
        down[e.source].push(e.target);
        if (!up[e.target]) { up[e.target] = []; }
        up[e.target].push(e.source);
      });
      g._adj = { up: up, down: down };
    }
    return g._adj;
  }

  // ---------- one graph view (overview + focus) ----------
  function makeView(canvasId, noteId, kind) {
    var canvas = document.getElementById(canvasId);
    var ctx = canvas.getContext("2d");
    var note = document.getElementById(noteId);
    var view = { w: 640, h: VIEW_HEIGHT, kind: kind,
                 camera: { x: 0, y: 0, k: 1 }, onChange: null };
    var mode = "overview";
    var showFields = false;
    var focusDepth = 1;
    var focusState = null;
    var history = [];
    var nodes = [], edges = [], byId = {}, graphTotal = 0;
    var dragging = null, dragStart = null, dragMoved = 0;
    var panning = null;
    var hover = null;
    var lastClick = { id: null, time: 0 };
    var DOUBLE_CLICK_MS = 450;
    var currentLayout = null;
    var currentGroups = {};
    var currentLayoutKey = "";
    var transition = null;
    var dirty = true;
    var cameraAuto = true;
    var shuffleSeed = 0;

    function nodeRadius(node) {
      return (node.kind === "field" ? 3 : 6) + Math.min(12, node.deg);
    }

    function setGraph(g, cappedTotal) {
      nodes = g.nodes;
      edges = g.edges;
      byId = {};
      nodes.forEach(function (n) { byId[n.id] = n; n.deg = 0; });
      edges.forEach(function (e) {
        if (byId[e.source]) { byId[e.source].deg += 1; }
        if (byId[e.target]) { byId[e.target].deg += 1; }
      });
      graphTotal = cappedTotal || 0;
    }

    function notify() {
      if (typeof view.onChange === "function") { view.onChange(); }
    }

    function snapshot() {
      return {
        mode: mode,
        focusId: focusState ? focusState.centerId : null,
        depth: focusDepth,
        showFields: showFields
      };
    }

    function fallbackPosition(index) {
      return { x: (index % 40) * 30 + 30, y: Math.floor(index / 40) * 30 + 30 };
    }

    function clusterCenterFor(node) {
      var group = (currentGroups && currentGroups[node.id]) || "";
      if (currentLayout && currentLayout.clusters) {
        for (var i = 0; i < currentLayout.clusters.length; i++) {
          var cluster = currentLayout.clusters[i];
          if (cluster.group === group) {
            return { x: cluster.x + cluster.w / 2, y: cluster.y + cluster.h / 2 };
          }
        }
      }
      if (currentLayout) {
        return { x: currentLayout.width / 2, y: currentLayout.height / 2 };
      }
      return { x: view.w / 2, y: view.h / 2 };
    }

    function fitCameraToLayout() {
      if (!currentLayout || !currentLayout.width || !currentLayout.height) {
        view.camera = { x: view.w / 2, y: view.h / 2, k: 1 };
        cameraAuto = true;
        return;
      }
      var pad = 24;
      var k = Math.min(
        1.2,
        (view.w - pad * 2) / currentLayout.width,
        (view.h - pad * 2) / currentLayout.height
      );
      if (!isFinite(k) || k <= 0) { k = 1; }
      k = Math.max(0.05, k);
      view.camera = {
        x: currentLayout.width / 2,
        y: currentLayout.height / 2,
        k: k
      };
      cameraAuto = true;
    }

    function applyDefaultLayout(animate) {
      var from = {}, targets = {};
      nodes.forEach(function (node, index) {
        var coord = currentLayout && currentLayout.nodes
          ? currentLayout.nodes[node.id] : null;
        var target = coord
          ? [coord[0], coord[1]]
          : [fallbackPosition(index).x, fallbackPosition(index).y];
        targets[node.id] = target;
        node.vx = 0; node.vy = 0;
        if (animate) {
          var center = clusterCenterFor(node);
          from[node.id] = [center.x, center.y];
          node.x = center.x;
          node.y = center.y;
        } else {
          node.x = target[0];
          node.y = target[1];
        }
        node._layoutPlaced = true;
      });
      transition = animate
        ? { targets: targets, from: from, start: null, duration: 300 }
        : null;
      fitCameraToLayout();
      dirty = true;
    }

    function showOverview(opts) {
      opts = opts || {};
      if (!opts.skipHistory && mode === "focus") {
        history.push(snapshot());
      }
      mode = "overview";
      focusState = null;
      lastClick.id = null; lastClick.time = 0;
      currentLayoutKey = kind === "task" ? "task" :
        (showFields ? "lineageFields" : "lineage");
      currentLayout = (DATA && DATA.layouts && DATA.layouts[currentLayoutKey]) || null;
      currentGroups = (currentLayout && currentLayout.groups) || {};
      var full = kind === "task" ? getTaskGraph() : getLineageGraph(showFields);
      var capped = capGraph(full);
      setGraph(capped, capped.total);
      var needInit = nodes.some(function (n) { return !n._layoutPlaced; });
      if (opts.resetLayout) {
        shuffleSeed = 0;
        applyDefaultLayout(false);
      } else if (needInit) {
        applyDefaultLayout(true);
      } else if (!transition) {
        fitCameraToLayout();
      }
      dirty = true;
      note.textContent = "节点 " + nodes.length + " / 边 " + edges.length +
        (graphTotal ? "（共 " + graphTotal + " 个节点，仅显示度数最高的 " +
          nodes.length + " 个）" : "") +
        " · 滚轮缩放，拖空白平移，点击节点看详情，双击设为中心";
      notify();
    }

    function hashSeed(text) {
      var h = 2166136261;
      for (var i = 0; i < text.length; i++) {
        h ^= text.charCodeAt(i);
        h = Math.imul(h, 16777619);
      }
      return h >>> 0;
    }

    function applyShuffle() {
      if (!currentLayout) { return; }
      shuffleSeed += 1;
      var byGroup = {};
      nodes.forEach(function (node) {
        var group = currentGroups[node.id] || "";
        if (!byGroup[group]) { byGroup[group] = []; }
        byGroup[group].push(node);
      });
      Object.keys(byGroup).forEach(function (group) {
        var members = byGroup[group];
        var positions = [];
        members.forEach(function (node) {
          var coord = currentLayout.nodes[node.id];
          if (coord) { positions.push([coord[0], coord[1]]); }
        });
        if (!positions.length) { return; }
        positions.sort(function (a, b) {
          return (a[1] - b[1]) || (a[0] - b[0]);
        });
        var ranked = members.slice().sort(function (a, b) {
          var ha = hashSeed(String(a.id) + ":" + shuffleSeed);
          var hb = hashSeed(String(b.id) + ":" + shuffleSeed);
          if (ha !== hb) { return ha - hb; }
          return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
        });
        ranked.forEach(function (node, index) {
          var pos = positions[index % positions.length];
          node.x = pos[0];
          node.y = pos[1];
          node.vx = 0; node.vy = 0;
        });
      });
      transition = null;
      fitCameraToLayout();
      dirty = true;
    }

    function resize() {
      var rect = canvas.parentElement.getBoundingClientRect();
      var dpr = window.devicePixelRatio || 1;
      var prevW = view.w;
      view.w = Math.max(320, Math.floor(rect.width) || 640);
      view.h = VIEW_HEIGHT;
      canvas.width = Math.floor(view.w * dpr);
      canvas.height = Math.floor(view.h * dpr);
      canvas.style.width = view.w + "px";
      canvas.style.height = view.h + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (mode === "overview" && view.camera) {
        if (cameraAuto && currentLayout) {
          fitCameraToLayout();
        } else {
          view.camera.x += (view.w - prevW) / 2;
        }
      }
      dirty = true;
    }

    function drawRing(x, y, r, color) {
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2 / view.camera.k;
      ctx.stroke();
    }

    function drawArrow(fromNode, toNode, color, k) {
      var dx = toNode.x - fromNode.x, dy = toNode.y - fromNode.y;
      var dist = Math.sqrt(dx * dx + dy * dy);
      if (dist < 1) { return; }
      var ux = dx / dist, uy = dy / dist;
      var off = nodeRadius(toNode) + 4;
      var ex = toNode.x - ux * off, ey = toNode.y - uy * off;
      var size = 7;
      ctx.beginPath();
      ctx.moveTo(ex, ey);
      ctx.lineTo(ex - ux * size - uy * size * 0.5, ey - uy * size + ux * size * 0.5);
      ctx.lineTo(ex - ux * size + uy * size * 0.5, ey - uy * size - ux * size * 0.5);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    }

    function draw() {
      ctx.clearRect(0, 0, view.w, view.h);
      var cam = view.camera;
      var k = cam.k;
      var q = state.query;
      ctx.save();
      ctx.translate(view.w / 2, view.h / 2);
      ctx.scale(k, k);
      ctx.translate(-cam.x, -cam.y);
      if (mode === "overview" && currentLayout && currentLayout.clusters) {
        currentLayout.clusters.forEach(function (cluster) {
          ctx.fillStyle = "rgba(148,163,184,0.08)";
          ctx.strokeStyle = "#cbd5e1";
          ctx.lineWidth = 1 / k;
          ctx.fillRect(cluster.x, cluster.y, cluster.w, cluster.h);
          ctx.strokeRect(cluster.x, cluster.y, cluster.w, cluster.h);
          ctx.fillStyle = "#64748b";
          ctx.font = "11px sans-serif";
          ctx.fillText(
            cluster.group + " (" + cluster.count + ")",
            cluster.x + 5,
            cluster.y + 14
          );
        });
      }
      edges.forEach(function (e) {
        var na = byId[e.source], nb = byId[e.target];
        if (!na || !nb) { return; }
        var crossCluster = mode === "overview" && currentGroups &&
          currentGroups[e.source] !== currentGroups[e.target];
        var color = crossCluster ? "rgba(100,116,139,0.22)" :
          (e.kind === "member" ? COLORS.member :
            (e.kind === "fieldlineage" ? COLORS.fieldLineage : COLORS.other));
        ctx.beginPath();
        ctx.moveTo(na.x, na.y);
        ctx.lineTo(nb.x, nb.y);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1 / k;
        ctx.stroke();
        if (mode === "focus" && e.kind !== "member") {
          drawArrow(na, nb, color, k);
        }
      });
      var showLabels = nodes.length <= 150 || mode === "focus";
      nodes.forEach(function (node) {
        var r = nodeRadius(node);
        var label = String(node.label);
        if (mode === "focus" && label.length > 24) {
          label = label.slice(0, 23) + "…";
        }
        var id = String(node.id);
        var matches = !q || label.toLowerCase().indexOf(q) >= 0 ||
          id.toLowerCase().indexOf(q) >= 0;
        ctx.globalAlpha = matches ? 1 : 0.12;
        ctx.beginPath();
        ctx.arc(node.x, node.y, r, 0, Math.PI * 2);
        ctx.fillStyle = node.kind === "task" ? COLORS.task :
          (node.kind === "table" ? COLORS.table : COLORS.field);
        ctx.fill();
        if (q && matches) { drawRing(node.x, node.y, r + 3, "#eab308"); }
        if (node === hover) { drawRing(node.x, node.y, r + 3, "#64748b"); }
        if (node === state.selected) { drawRing(node.x, node.y, r + 4, "#1d4ed8"); }
        if (mode === "focus" && focusState && node.id === focusState.centerId) {
          drawRing(node.x, node.y, r + 4, "#1d4ed8");
          drawRing(node.x, node.y, r + 6, "rgba(29,78,216,0.35)");
        }
        if (showLabels || node.deg >= 3 || node === hover || node === state.selected) {
          ctx.globalAlpha = matches ? 0.85 : 0.1;
          ctx.fillStyle = "#1e293b";
          ctx.font = "10px sans-serif";
          ctx.fillText(label, node.x + r + 3, node.y + 3);
        }
        ctx.globalAlpha = 1;
      });
      ctx.restore();
    }

    function toWorld(px, py) {
      var cam = view.camera;
      return { x: (px - view.w / 2) / cam.k + cam.x,
               y: (py - view.h / 2) / cam.k + cam.y };
    }

    function nodeAt(px, py) {
      var wp = toWorld(px, py);
      var pad = 5 / view.camera.k;
      var best = null, bestD = Infinity;
      nodes.forEach(function (node) {
        var dx = wp.x - node.x, dy = wp.y - node.y;
        var d = dx * dx + dy * dy;
        var r = nodeRadius(node) + pad;
        if (d <= r * r && d < bestD) { best = node; bestD = d; }
      });
      return best;
    }

    function eventPos(evt) {
      var rect = canvas.getBoundingClientRect();
      return { x: evt.clientX - rect.left, y: evt.clientY - rect.top };
    }

    canvas.addEventListener("mousedown", function (evt) {
      var p = eventPos(evt);
      var node = nodeAt(p.x, p.y);
      if (node) {
        dragging = node;
        dragStart = p;
        dragMoved = 0;
        dirty = true;
        evt.preventDefault();
      } else {
        panning = { sx: p.x, sy: p.y, camX: view.camera.x, camY: view.camera.y };
        canvas.style.cursor = "grabbing";
        cameraAuto = false;
        dirty = true;
        evt.preventDefault();
      }
    });
    canvas.addEventListener("mousemove", function (evt) {
      var p = eventPos(evt);
      if (dragging) {
        var wp = toWorld(p.x, p.y);
        dragging.x = wp.x; dragging.y = wp.y;
        dragging.vx = 0; dragging.vy = 0;
        var mdx = p.x - dragStart.x, mdy = p.y - dragStart.y;
        dragMoved = Math.max(dragMoved, Math.sqrt(mdx * mdx + mdy * mdy));
        dirty = true;
      } else if (panning) {
        var k = view.camera.k;
        view.camera.x = panning.camX - (p.x - panning.sx) / k;
        view.camera.y = panning.camY - (p.y - panning.sy) / k;
        cameraAuto = false;
        dirty = true;
      }
      var node = nodeAt(p.x, p.y);
      if (node !== hover) {
        hover = node;
        canvas.style.cursor = node ? "pointer" : (panning ? "grabbing" : "default");
        dirty = true;
      }
    });
    window.addEventListener("mouseup", function () {
      if (dragging) {
        if (dragMoved < 4) {
          var clicked = dragging;
          var now = Date.now();
          if (lastClick.id === clicked.id && now - lastClick.time <= DOUBLE_CLICK_MS) {
            lastClick.id = null;
            lastClick.time = 0;
            select(clicked);
            focusOn(clicked.id);
          } else {
            lastClick.id = clicked.id;
            lastClick.time = now;
            select(clicked);
            if (mode === "focus" && focusState && clicked.id !== focusState.centerId) {
              expandFrom(clicked.id);
            }
          }
        }
        dragging = null;
        dirty = true;
      }
      if (panning) {
        panning = null;
        canvas.style.cursor = hover ? "pointer" : "default";
        dirty = true;
      }
    });
    canvas.addEventListener("wheel", function (evt) {
      evt.preventDefault();
      var p = eventPos(evt);
      var cam = view.camera;
      var oldK = cam.k;
      var factor = Math.exp(-evt.deltaY * 0.0015);
      var newK = Math.max(0.2, Math.min(4, oldK * factor));
      if (newK === oldK) { return; }
      var wx = (p.x - view.w / 2) / oldK + cam.x;
      var wy = (p.y - view.h / 2) / oldK + cam.y;
      cam.k = newK;
      cam.x = wx - (p.x - view.w / 2) / newK;
      cam.y = wy - (p.y - view.h / 2) / newK;
      cameraAuto = false;
      dirty = true;
    }, { passive: false });

    function advance(now) {
      if (transition) {
        if (transition.start === null) { transition.start = now; }
        var t = Math.min(1, Math.max(0, (now - transition.start) / transition.duration));
        var ease = 1 - Math.pow(1 - t, 3);
        nodes.forEach(function (node) {
          var from = transition.from[node.id];
          var target = transition.targets[node.id];
          if (from && target) {
            node.x = from[0] + (target[0] - from[0]) * ease;
            node.y = from[1] + (target[1] - from[1]) * ease;
          }
        });
        if (t >= 1) {
          nodes.forEach(function (node) {
            var target = transition.targets[node.id];
            if (target) { node.x = target[0]; node.y = target[1]; }
          });
          transition = null;
        }
        dirty = true;
      }
      if (dirty) {
        draw();
        dirty = false;
      }
    }

    view.resize = resize;
    view.draw = draw;
    view.invalidate = function () { dirty = true; };
    view.advance = advance;
    view.resetLayout = function () {
      if (mode !== "overview") {
        showOverview({ skipHistory: true, resetLayout: true });
      } else {
        shuffleSeed = 0;
        applyDefaultLayout(false);
      }
      dirty = true;
    };
    view.reshuffleLayout = function () {
      if (mode !== "overview") {
        showOverview({ skipHistory: true, resetLayout: true });
      }
      applyShuffle();
      dirty = true;
    };
    view.getNodePositions = function () {
      var out = {};
      nodes.forEach(function (node) { out[node.id] = [node.x, node.y]; });
      return out;
    };
    view.getLayoutKey = function () { return currentLayoutKey; };
    view.getGraphState = function () {
      return { mode: mode, showFields: showFields, nodeCount: nodes.length,
               edgeCount: edges.length, layoutKey: currentLayoutKey };
    };
    view.showOverview = showOverview;
    view.setShowFields = function (flag) {
      if (kind !== "lineage") { return; }
      showFields = !!flag;
      if (mode === "focus" && focusState) {
        focusOn(focusState.centerId, { skipHistory: true });
      } else {
        showOverview({ skipHistory: true });
      }
    };
    view.setDepth = function (depth) {
      focusDepth = Math.min(3, Math.max(1, depth || 1));
      if (mode === "focus" && focusState) {
        focusOn(focusState.centerId, { skipHistory: true });
      }
    };

    function cloneNode(n) {
      return { id: n.id, label: n.label, kind: n.kind, ref: n.ref,
               x: 0, y: 0, vx: 0, vy: 0, deg: 0 };
    }

    function renderFocus(selectId, fitCamera) {
      var st = focusState;
      var ids = Object.keys(st.included).filter(function (id) {
        return id !== st.centerId;
      });
      ids.sort();
      var focusNodes = [cloneNode(st.idx[st.centerId])];
      var cols = { up: {}, down: {} };
      var upCount = 0, downCount = 0;
      ids.forEach(function (id) {
        var n = cloneNode(st.idx[id]);
        focusNodes.push(n);
        var rec = st.info[id];
        if (!rec) { return; }
        if (rec.side === "up") { upCount += 1; }
        else if (rec.side === "down") { downCount += 1; }
        if (!cols[rec.side]) { cols[rec.side] = {}; }
        if (!cols[rec.side][rec.hop]) { cols[rec.side][rec.hop] = []; }
        cols[rec.side][rec.hop].push(n);
      });
      var focusEdges = st.full.edges.filter(function (e) {
        return e.kind !== "member" && st.included[e.source] && st.included[e.target];
      });
      var centerNode = focusNodes[0];
      centerNode.x = 0; centerNode.y = 0;
      ["up", "down"].forEach(function (side) {
        Object.keys(cols[side]).forEach(function (hopKey) {
          var hop = parseInt(hopKey, 10);
          var col = cols[side][hopKey];
          col.sort(function (a, b) {
            var la = String(a.label), lb = String(b.label);
            if (la !== lb) { return la < lb ? -1 : 1; }
            return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
          });
          var m = col.length;
          var x = side === "up" ? -hop * HOP_X : hop * HOP_X;
          var gap = m > 1 ? Math.max(22, Math.min(Y_GAP, (view.h - 60) / (m - 1))) : 0;
          var startY = -gap * (m - 1) / 2;
          col.forEach(function (n, i) {
            n.x = x;
            n.y = startY + i * gap;
          });
        });
      });

      mode = "focus";
      setGraph({ nodes: focusNodes, edges: focusEdges }, 0);
      st.upCount = upCount;
      st.downCount = downCount;
      var minX = 0, maxX = 0, minY = 0, maxY = 0;
      focusNodes.forEach(function (n) {
        minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
        minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
      });
      var fitW = Math.max(80, maxX - minX + 80);
      var fitH = Math.max(80, maxY - minY + 80);
      var fit = Math.min(1, (view.w - 40) / fitW, (view.h - 40) / fitH);
      fit = Math.max(0.2, Math.min(4, fit));
      if (fitCamera !== false) {
        view.camera = { x: 0, y: 0, k: fit };
      }
      transition = null;
      dirty = true;
      note.textContent = "聚焦：" + st.centerLabel + " · 上游 " + upCount +
        " / 下游 " + downCount + " · 深度 " + st.depth + " 跳" +
        (st.truncated ? "（另有 " + st.truncated + " 个节点超过上限 " + FOCUS_MAX + " 未显示）" : "") +
        " · 单击节点展开一跳，双击设为中心，拖空白平移，滚轮缩放";
      var target = (selectId && byId[selectId]) ? byId[selectId] : centerNode;
      select(target);
      notify();
    }

    function focusOn(nodeId, opts) {
      opts = opts || {};
      var full;
      if (kind === "task") {
        full = getTaskGraph();
      } else {
        full = getLineageGraph(showFields || String(nodeId).indexOf("#") >= 0);
      }
      var idx = graphIndex(full);
      var centerOrig = idx[nodeId];
      if (!centerOrig) { return; }
      var adj = graphAdjacency(full);
      var depth = Math.min(3, Math.max(1, focusDepth || 1));
      var info = {};
      info[nodeId] = { hop: 0, side: "center" };

      function sideBfs(adjMap, side) {
        var frontier = [nodeId];
        var seen = {};
        seen[nodeId] = true;
        for (var d = 1; d <= depth && frontier.length; d++) {
          var next = [];
          frontier.forEach(function (id) {
            (adjMap[id] || []).forEach(function (nid) {
              if (seen[nid] || !idx[nid]) { return; }
              seen[nid] = true;
              if (!info[nid]) { info[nid] = { hop: d, side: side }; }
              next.push(nid);
            });
          });
          frontier = next;
        }
      }
      sideBfs(adj.up, "up");
      sideBfs(adj.down, "down");

      var others = Object.keys(info).filter(function (id) { return id !== nodeId; });
      var truncated = 0;
      if (others.length > FOCUS_MAX) {
        others.sort(function (a, b) {
          var hopDiff = info[a].hop - info[b].hop;
          if (hopDiff !== 0) { return hopDiff; }
          var da = (adj.up[a] || []).length + (adj.down[a] || []).length;
          var db = (adj.up[b] || []).length + (adj.down[b] || []).length;
          if (db !== da) { return db - da; }
          return a < b ? -1 : (a > b ? 1 : 0);
        });
        truncated = others.length - FOCUS_MAX;
        others = others.slice(0, FOCUS_MAX);
      }
      var included = {};
      included[nodeId] = true;
      others.forEach(function (id) { included[id] = true; });

      if (!opts.skipHistory) { history.push(snapshot()); }
      lastClick.id = null; lastClick.time = 0;
      focusState = {
        centerId: nodeId,
        centerLabel: String(centerOrig.label || nodeId),
        depth: depth,
        truncated: truncated,
        full: full,
        idx: idx,
        adj: adj,
        info: info,
        included: included
      };
      renderFocus(nodeId, true);
    }

    function expandFrom(nodeId) {
      if (!focusState) { return; }
      var st = focusState;
      var rec = st.info[nodeId];
      if (!rec || (rec.side !== "up" && rec.side !== "down")) { return; }
      var adjMap = rec.side === "up" ? st.adj.up : st.adj.down;
      var nbrs = adjMap[nodeId] || [];
      var count = Object.keys(st.included).length - 1;
      for (var i = 0; i < nbrs.length; i++) {
        var nid = nbrs[i];
        if (st.included[nid] || !st.idx[nid]) { continue; }
        if (count >= FOCUS_MAX) { st.truncated += 1; continue; }
        st.included[nid] = true;
        st.info[nid] = { hop: rec.hop + 1, side: rec.side };
        count += 1;
      }
      renderFocus(nodeId, false);
    }

    view.focusOn = focusOn;
    view.goBack = function () {
      if (!history.length) { return; }
      var prev = history.pop();
      if (prev.showFields !== undefined) { showFields = prev.showFields; }
      if (prev.depth !== undefined) { focusDepth = prev.depth; }
      if (prev.mode === "focus" && prev.focusId) {
        focusOn(prev.focusId, { skipHistory: true });
      } else {
        showOverview({ skipHistory: true });
      }
    };
    view.getState = function () {
      return {
        mode: mode,
        depth: focusDepth,
        showFields: showFields,
        canBack: history.length > 0,
        label: mode === "focus" && focusState ? "聚焦：" + focusState.centerLabel : "全图"
      };
    };
    resize();
    showOverview();
    return view;
  }

  // ---------- detail panel ----------
  function detailTask(t) {
    var ups = [], downs = [], ins = [], outs = [];
    DATA.task_deps.forEach(function (d) {
      if (d.to_task_id === t.task_id) { ups.push(d.from_task_id + " (" + d.dep_type + ")"); }
      if (d.from_task_id === t.task_id) { downs.push(d.to_task_id + " (" + d.dep_type + ")"); }
    });
    DATA.task_slots.forEach(function (s) {
      if (s.task_id !== t.task_id) { return; }
      if (s.slot_type === "input") { ins.push(s.table_id); } else { outs.push(s.table_id); }
    });
    var h = kv("task_id", t.task_id) + kv("项目", t.project) + kv("路径", t.path) +
      kv("数据源", t.datasource) + kv("语言", t.language) +
      (t.description ? kv("描述", t.description) : "") +
      (t.owner ? kv("责任人", t.owner) : "") +
      (t.cron ? kv("调度 cron", t.cron) : "") +
      (t.project_id ? kv("工作空间ID", t.project_id) : "") +
      (t.script_id ? kv("脚本ID", t.script_id) : "") +
      (t.self_task_id ? kv("任务ID(周期任务)", t.self_task_id) : "") +
      kv("上游任务", ups.join("、") || "无") + kv("下游任务", downs.join("、") || "无") +
      kv("输入表", ins.join("、") || "无") + kv("输出表", outs.join("、") || "无");
    if (t.sql) { h += "<h4>SQL</h4><pre>" + esc(t.sql) + "</pre>"; }
    return h;
  }

  function detailTable(t) {
    var cols = [], ups = [], downs = [];
    var seen = {};
    DATA.columns.forEach(function (c) {
      if (c.table_id === t.table_id) { cols.push(c); }
    });
    DATA.table_lineage.forEach(function (l) {
      if (l.to_table_id === t.table_id) {
        var upKey = l.from_table_id + "|" + l.to_table_id + "|" + l.task_id;
        if (!seen[upKey]) {
          seen[upKey] = true;
          ups.push(l.from_table_id + " ← " + l.task_id);
        }
      }
      if (l.from_table_id === t.table_id) {
        var downKey = l.from_table_id + "|" + l.to_table_id + "|" + l.task_id;
        if (!seen[downKey]) {
          seen[downKey] = true;
          downs.push(l.to_table_id + " → " + l.task_id);
        }
      }
    });
    DATA.column_lineage.forEach(function (l) {
      if (l.to_table_id === t.table_id) {
        var upColKey = l.from_table_id + "|" + l.to_table_id + "|" + l.task_id;
        if (!seen[upColKey]) {
          seen[upColKey] = true;
          ups.push(l.from_table_id + " ← " + l.task_id + "（字段血缘）");
        }
      }
      if (l.from_table_id === t.table_id) {
        var downColKey = l.from_table_id + "|" + l.to_table_id + "|" + l.task_id;
        if (!seen[downColKey]) {
          seen[downColKey] = true;
          downs.push(l.to_table_id + " → " + l.task_id + "（字段血缘）");
        }
      }
    });
    var h = kv("table_id", t.table_id) + kv("数据源", t.datasource) +
      kv("库/Schema", t.schema_name) + semTableDescriptionBlock(t) +
      kv("上游表", ups.join("、") || "无") + kv("下游表", downs.join("、") || "无");
    h += "<h4>字段（" + cols.length + "）</h4>";
    if (cols.length) {
      h += "<table><tr><th>字段</th><th>类型</th><th>说明</th></tr>" +
        cols.map(function (c) {
          return "<tr><td>" + esc(c.column_name) +
            (semIsCanonical(semFieldKey(t.table_id, c.column_name)) ? " ★" : "") +
            "</td><td>" + esc(c.data_type || "?") + "</td><td>" +
            semColumnDescriptionCell(t, c) + "</td></tr>";
        }).join("") + "</table>";
    } else {
      h += "<p>无字段信息（缺元数据）。</p>";
    }
    h += semTableRelationshipsBlock(t);
    return h;
  }

  function detailField(c) {
    var ups = [], downs = [];
    var seen = {};
    DATA.column_lineage.forEach(function (l) {
      if (l.to_table_id === c.table_id && l.to_column === c.column_name) {
        var upKey = l.from_table_id + "." + l.from_column + "|" + l.expression;
        if (!seen[upKey]) {
          seen[upKey] = true;
          ups.push(l.from_table_id + "." + l.from_column +
            (l.expression ? " = " + l.expression : ""));
        }
      }
      if (l.from_table_id === c.table_id && l.from_column === c.column_name) {
        var downKey = l.to_table_id + "." + l.to_column;
        if (!seen[downKey]) {
          seen[downKey] = true;
          downs.push(l.to_table_id + "." + l.to_column);
        }
      }
    });
    return kv("字段", c.table_id + "#" + c.column_name) +
      kv("所属表", c.table_id) +
      kv("类型", c.data_type || "未知") +
      semFieldDescriptionBlock(c) +
      kv("上游字段", ups.join("；") || "无") +
      kv("下游字段", downs.join("；") || "无") +
      semCanonicalBlock(c) +
      semFieldTransformsBlock(c) +
      semFieldSynonymsBlock(c);
  }

  function renderDetail() {
    var node = state.selected;
    if (!node) { return; }
    var body = document.getElementById("detail-body");
    var kindName = { task: "任务节点", table: "表节点", field: "字段节点" }[node.kind] || "";
    var h = "<h3>" + esc(node.label) + "</h3><p class='kind'>" + esc(kindName) + "</p>" +
      "<button class='focus-btn' type='button'>设为中心</button>";
    if (node.kind === "table" && node.ref && node.ref.datasource === "dlf") {
      h += "<button class='sync-meta-btn' type='button' data-sync-table='" +
        esc(node.ref.table_id) + "'>同步元数据</button>";
    }
    if (node.kind === "task" && node.ref) {
      h += "<button class='sync-task-btn' type='button' data-sync-task='" +
        esc(node.ref.task_id) + "'>同步任务</button>";
    }
    if (node.kind === "task") { h += detailTask(node.ref); }
    else if (node.kind === "table") { h += detailTable(node.ref); }
    else { h += detailField(node.ref); }
    body.innerHTML = h;
  }

  function select(node) {
    state.selected = node;
    if (typeof semClearEdit === "function") { semClearEdit(); }
    if (views && views[active] && views[active].invalidate) { views[active].invalidate(); }
    renderDetail();
  }

  // ---------- tabs, search, main loop ----------
  var views = {
    task: makeView("canvas-task", "note-task", "task"),
    lineage: makeView("canvas-lineage", "note-lineage", "lineage")
  };
  var sections = {
    task: document.getElementById("view-task"),
    lineage: document.getElementById("view-lineage"),
    metrics: document.getElementById("view-metrics"),
    report: document.getElementById("view-report")
  };
  var tabButtons = Array.prototype.slice.call(document.querySelectorAll("#tabs button"));
  var active = "task";

  tabButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      tabButtons.forEach(function (b) { b.classList.toggle("active", b === btn); });
      active = btn.getAttribute("data-tab");
      Object.keys(sections).forEach(function (key) {
        sections[key].classList.toggle("active", key === active);
      });
      hideSearchResults();
      search.value = "";
      state.query = "";
      state.selected = null;
      if (typeof semClearEdit === "function") { semClearEdit(); }
      var detailBody = document.getElementById("detail-body");
      if (detailBody) {
        detailBody.innerHTML = "<p>点击图中的节点查看详情。</p>";
      }
      if (views[active]) { views[active].resize(); views[active].invalidate(); }
      syncToolbar();
      if (typeof metricsOnTab === "function") { metricsOnTab(active); }
    });
  });

  // ---------- toolbar wiring ----------
  var btnOverview = document.getElementById("btn-overview");
  var btnBack = document.getElementById("btn-back");
  var depthSelect = document.getElementById("focus-depth");
  var showFieldsCheck = document.getElementById("show-fields");
  var modeLabel = document.getElementById("mode-label");
  var showFieldsLabel = showFieldsCheck.parentElement;
  var resetLayoutBtn = document.getElementById("btn-reset-layout");
  var reshuffleLayoutBtn = document.getElementById("btn-reshuffle-layout");

  if (resetLayoutBtn) {
    resetLayoutBtn.addEventListener("click", function () {
      var v = views[active];
      if (v && v.resetLayout) { v.resetLayout(); }
    });
  }
  if (reshuffleLayoutBtn) {
    reshuffleLayoutBtn.addEventListener("click", function () {
      var v = views[active];
      if (v && v.reshuffleLayout) { v.reshuffleLayout(); }
    });
  }

  function syncToolbar() {
    var v = views[active];
    var isGraph = !!v;
    btnOverview.disabled = !isGraph;
    depthSelect.disabled = !isGraph;
    if (resetLayoutBtn) { resetLayoutBtn.disabled = !isGraph; }
    if (reshuffleLayoutBtn) { reshuffleLayoutBtn.disabled = !isGraph; }
    showFieldsLabel.style.display = active === "lineage" ? "" : "none";
    if (v && v.getState) {
      var st = v.getState();
      btnBack.disabled = !st.canBack;
      modeLabel.textContent = st.label;
      depthSelect.value = String(st.depth);
      showFieldsCheck.checked = !!st.showFields;
    } else {
      btnBack.disabled = true;
      modeLabel.textContent = "";
    }
  }
  views.task.onChange = syncToolbar;
  views.lineage.onChange = syncToolbar;
  btnOverview.addEventListener("click", function () {
    var v = views[active];
    if (v && v.showOverview) { v.showOverview(); }
  });
  btnBack.addEventListener("click", function () {
    var v = views[active];
    if (v && v.goBack) { v.goBack(); }
  });
  depthSelect.addEventListener("change", function () {
    var v = views[active];
    if (v && v.setDepth) { v.setDepth(parseInt(depthSelect.value, 10) || 1); }
  });
  showFieldsCheck.addEventListener("change", function () {
    if (views.lineage && views.lineage.setShowFields) {
      views.lineage.setShowFields(showFieldsCheck.checked);
    }
  });
  syncToolbar();

  // ---------- resizable detail panel / graph split ----------
  var mainEl = document.getElementById("main");
  var detailAside = document.getElementById("detail");
  var panelResizer = document.getElementById("panel-resizer");
  var DETAIL_MIN_WIDTH = 220;
  var GRAPH_MIN_WIDTH = 280;
  var RESIZER_WIDTH = 10;
  var DETAIL_WIDTH_KEY = "rockdata-report-detail-width:" +
    String((window.location && window.location.pathname) || "report.html");
  var currentDetailWidth = 340;
  var resizingDetail = false;

  function mainMetrics() {
    var rect = mainEl ? mainEl.getBoundingClientRect() : { left: 0, width: 1000 };
    var width = typeof rect.width === "number" ? rect.width : 1000;
    var left = typeof rect.left === "number" ? rect.left : 0;
    var padLeft = 36;
    var padRight = 18;
    if (window.getComputedStyle && mainEl) {
      try {
        var cs = window.getComputedStyle(mainEl);
        padLeft = parseFloat(cs.paddingLeft) || 0;
        padRight = parseFloat(cs.paddingRight) || 0;
      } catch (err) { /* ignore */ }
    }
    if (!(padLeft || padRight)) { padLeft = 18; padRight = 18; }
    return {
      innerWidth: Math.max(0, width - padLeft - padRight),
      innerRight: left + width - padRight
    };
  }
  function clampDetailWidth(width) {
    var metrics = mainMetrics();
    var minGraph = Math.min(
      GRAPH_MIN_WIDTH, Math.max(0, metrics.innerWidth - RESIZER_WIDTH - 160)
    );
    var maxWidth = Math.max(120, metrics.innerWidth - RESIZER_WIDTH - minGraph);
    var minWidth = Math.min(DETAIL_MIN_WIDTH, maxWidth);
    if (typeof width !== "number" || !isFinite(width)) { width = currentDetailWidth || 340; }
    return Math.max(minWidth, Math.min(width, maxWidth));
  }
  function applyDetailWidth(width, persist) {
    var clamped = clampDetailWidth(width);
    currentDetailWidth = clamped;
    if (detailAside) {
      detailAside.style.flexBasis = clamped + "px";
      detailAside.style.width = clamped + "px";
    }
    if (persist) {
      try { window.localStorage.setItem(DETAIL_WIDTH_KEY, String(clamped)); }
      catch (err) { /* ignore */ }
    }
    if (views && views[active]) { views[active].resize(); }
    return clamped;
  }
  function resizeMove(evt) {
    if (!resizingDetail) { return; }
    var metrics = mainMetrics();
    var width = metrics.innerRight - evt.clientX - RESIZER_WIDTH / 2;
    applyDetailWidth(width, false);
    if (evt.preventDefault) { evt.preventDefault(); }
  }
  function resizeUp() {
    if (!resizingDetail) { return; }
    resizingDetail = false;
    if (panelResizer) { panelResizer.classList.remove("dragging"); }
    if (document.body && document.body.style) { document.body.style.cursor = ""; }
    applyDetailWidth(currentDetailWidth, true);
  }
  var savedDetailWidth = null;
  try {
    savedDetailWidth = window.localStorage &&
      window.localStorage.getItem(DETAIL_WIDTH_KEY);
  } catch (err) { savedDetailWidth = null; }
  if (savedDetailWidth) {
    var parsedDetailWidth = parseFloat(savedDetailWidth);
    if (isFinite(parsedDetailWidth)) { currentDetailWidth = parsedDetailWidth; }
  }
  applyDetailWidth(currentDetailWidth, false);
  if (panelResizer) {
    panelResizer.addEventListener("mousedown", function (evt) {
      resizingDetail = true;
      panelResizer.classList.add("dragging");
      if (document.body && document.body.style) { document.body.style.cursor = "col-resize"; }
      if (evt.preventDefault) { evt.preventDefault(); }
    });
  }
  window.addEventListener("mousemove", resizeMove);
  window.addEventListener("mouseup", resizeUp);

  __SEMANTIC_JS__

  __METRICS_JS__

  // ---------- search index / suggestions ----------
  var searchIndexCache = {};
  function buildSearchIndex(kind) {
    if (searchIndexCache[kind]) { return searchIndexCache[kind]; }
    var idx = [];
    if (kind === "task") {
      DATA.tasks.forEach(function (t) {
        var label = t.name || t.task_id;
        idx.push({
          id: t.task_id, kind: "task", label: label,
          text: (t.task_id + " " + label + " " + (t.project || "") + " " +
                 (t.path || "")).toLowerCase()
        });
      });
    } else {
      DATA.tables.forEach(function (t) {
        var label = t.name || t.table_id;
        idx.push({
          id: t.table_id, kind: "table", label: label,
          text: (t.table_id + " " + label + " " + (t.description || "")).toLowerCase()
        });
      });
      DATA.columns.forEach(function (c) {
        var id = c.table_id + "#" + c.column_name;
        idx.push({
          id: id, kind: "field", label: c.column_name,
          text: (id + " " + c.column_name + " " + (c.description || "")).toLowerCase()
        });
      });
    }
    searchIndexCache[kind] = idx;
    return idx;
  }

  var searchResultsEl = document.getElementById("search-results");
  var currentResults = [];

  function hideSearchResults() {
    searchResultsEl.innerHTML = "";
    searchResultsEl.classList.remove("open");
    currentResults = [];
  }

  function renderSearchResults(kind, query) {
    if (!query || !views[kind]) { hideSearchResults(); return; }
    var idx = buildSearchIndex(kind);
    var matches = [];
    for (var i = 0; i < idx.length; i++) {
      var entry = idx[i];
      var pos = entry.text.indexOf(query);
      if (pos < 0) { continue; }
      var idl = String(entry.id).toLowerCase();
      var lbl = String(entry.label).toLowerCase();
      var score = (idl === query || lbl === query) ? 0 :
        ((idl.indexOf(query) === 0 || lbl.indexOf(query) === 0) ? 1 : 2);
      matches.push({ entry: entry, score: score, pos: pos });
    }
    matches.sort(function (a, b) {
      if (a.score !== b.score) { return a.score - b.score; }
      if (a.entry.kind === b.entry.kind) {
        return a.entry.id < b.entry.id ? -1 : (a.entry.id > b.entry.id ? 1 : 0);
      }
      return a.entry.kind === "table" || a.entry.kind === "task" ? -1 : 1;
    });
    currentResults = matches.slice(0, 30).map(function (m) { return m.entry; });
    if (!currentResults.length) {
      searchResultsEl.innerHTML = "<div class='search-item'>无匹配节点</div>";
      searchResultsEl.classList.add("open");
      return;
    }
    searchResultsEl.innerHTML = currentResults.map(function (entry) {
      var kindLabel = { task: "任务", table: "表", field: "字段" }[entry.kind] || "";
      return "<div class='search-item' data-id='" + esc(entry.id) + "'><span class='skind'>" +
        esc(kindLabel) + "</span>" + esc(entry.label) +
        "<span class='sid'>" + esc(entry.id) + "</span></div>";
    }).join("");
    searchResultsEl.classList.add("open");
  }

  function focusEntry(entry) {
    if (!entry) { return; }
    var v = views[active];
    if (!v || !v.focusOn) { return; }
    search.value = "";
    state.query = "";
    hideSearchResults();
    v.focusOn(entry.id);
  }

  var search = document.getElementById("search");
  search.addEventListener("input", function () {
    state.query = search.value.trim().toLowerCase();
    if (views[active] && views[active].invalidate) { views[active].invalidate(); }
    renderSearchResults(active, state.query);
  });
  search.addEventListener("keydown", function (evt) {
    if (evt.key === "Enter" && currentResults.length) {
      evt.preventDefault();
      focusEntry(currentResults[0]);
    } else if (evt.key === "Escape") {
      hideSearchResults();
    }
  });
  searchResultsEl.addEventListener("mousedown", function (evt) {
    var item = evt.target.closest ? evt.target.closest(".search-item") : null;
    if (!item || !item.getAttribute("data-id")) { return; }
    evt.preventDefault();
    var id = item.getAttribute("data-id");
    var entry = currentResults.filter(function (e) { return e.id === id; })[0];
    focusEntry(entry || { id: id });
  });
  document.addEventListener("mousedown", function (evt) {
    if (evt.target !== search && !searchResultsEl.contains(evt.target)) {
      hideSearchResults();
    }
  });

  document.getElementById("detail").addEventListener("click", function (evt) {
    var btn = evt.target.closest ? evt.target.closest(".focus-btn") : null;
    if (!btn || !state.selected) { return; }
    var v = views[active];
    if (v && v.focusOn) { v.focusOn(state.selected.id); }
  });

  window.addEventListener("resize", function () {
    applyDetailWidth(currentDetailWidth, false);
    Object.keys(views).forEach(function (key) { views[key].resize(); });
  });

  function frame(now) {
    var v = views[active];
    if (v && v.advance) { v.advance(now || Date.now()); }
    requestAnimationFrame(frame);
  }
  window.__rockdataGraph = {
    view: function (kind) { return views[kind]; },
    active: function () { return active; },
    layout: function (key) { return (DATA.layouts || {})[key]; }
  };
  requestAnimationFrame(frame);
})();
</script>
</body>
</html>
"""


def _render_html(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (
        _TEMPLATE.replace("__REPORT_HTML__", _render_report_section(data))
        .replace("__SEMANTIC_JS__", SEMANTIC_JS)
        .replace("__METRICS_JS__", METRICS_JS)
        .replace("__DATA_JSON__", payload)
    )


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def write_reports(out_dir: Path) -> tuple[Path, Path]:
    """Write ``report.html`` and ``report.md`` into ``out_dir``.

    Reads ``out_dir/rockdata.db`` in read-only mode; never modifies the
    snapshot. Returns ``(html_path, md_path)``.
    """
    db_path = Path(out_dir) / "rockdata.db"
    data = _gather(db_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "report.html"
    md_path = out_dir / "report.md"
    html_path.write_text(_render_html(data), encoding="utf-8")
    md_path.write_text(_render_markdown(data), encoding="utf-8")
    return html_path, md_path
