"""Deterministic grouped-grid layouts precomputed for report.html.

The report embeds coordinates for the three overview graphs (task dependency,
table lineage, table+field lineage) so the page can draw a stable graph on
open instead of running a random force simulation in the browser.  Layouts
are deterministic: the same snapshot data always produces identical node
positions, cluster boxes and bounds.

Layout rules:
* nodes are capped to the highest-degree ``limit`` nodes (stable sort by
  degree, original node order kept in the output) matching the report's
  client-side cap;
* nodes are grouped into clusters (tasks by workflow directory, tables by
  schema, fields by their table's schema);
* cluster blocks are ordered by group name and shelf-packed row by row;
* inside a cluster nodes are sorted by degree desc then id asc and placed on
  a near-square grid.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

MAX_LAYOUT_NODES = 1200
NODE_CELL = 26
CLUSTER_PAD = 10
CLUSTER_HEADER = 20
CLUSTER_GAP = 22
MAX_ROW_WIDTH = 1800
UNGROUPED = "未分组"


@dataclass(frozen=True)
class _Graph:
    node_ids: list[str]
    edges: list[tuple[str, str]]
    groups: dict[str, str]


def _task_workflow(task: dict) -> str:
    path = str(task.get("path") or "").strip()
    if not path:
        return UNGROUPED
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if not parts:
        return UNGROUPED
    if len(parts) >= 3 and parts[0].lower() == "datastudio":
        rest = parts[2:]
    elif len(parts) >= 2 and parts[0].lower() == "datastudio":
        rest = parts[1:]
    else:
        rest = parts
    if not rest:
        return UNGROUPED
    if len(rest) >= 2:
        return f"{rest[0]}/{rest[1]}"
    return rest[0]


def _table_schema(table: dict) -> str:
    schema = str(table.get("schema_name") or "").strip()
    if schema:
        return schema
    table_id = str(table.get("table_id") or "")
    parts = table_id.split(".")
    if len(parts) >= 3 and parts[2]:
        return parts[2]
    return UNGROUPED


def _cap_graph(
    node_ids: list[str],
    edges: list[tuple[str, str]],
    limit: int = MAX_LAYOUT_NODES,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Mirror the report JS capGraph: top-degree nodes, stable order kept."""
    if len(node_ids) <= limit:
        return node_ids, edges
    degree = {node_id: 0 for node_id in node_ids}
    for source, target in edges:
        if source in degree:
            degree[source] += 1
        if target in degree:
            degree[target] += 1
    ordered = sorted(node_ids, key=lambda node_id: -degree[node_id])
    keep = set(ordered[:limit])
    kept_nodes = [node_id for node_id in node_ids if node_id in keep]
    kept_edges = [
        (source, target)
        for source, target in edges
        if source in keep and target in keep
    ]
    return kept_nodes, kept_edges


def _task_graph(
    tasks: list[dict], task_deps: list[dict]
) -> _Graph:
    node_ids = [str(task["task_id"]) for task in tasks]
    known = set(node_ids)
    edges = [
        (str(dep["from_task_id"]), str(dep["to_task_id"]))
        for dep in task_deps
        if str(dep["from_task_id"]) in known and str(dep["to_task_id"]) in known
    ]
    groups = {str(task["task_id"]): _task_workflow(task) for task in tasks}
    return _Graph(node_ids, edges, groups)


def _table_graph(
    tables: list[dict], table_lineage: list[dict]
) -> _Graph:
    node_ids = [str(table["table_id"]) for table in tables]
    known = set(node_ids)
    edges: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for edge in table_lineage:
        source = str(edge["from_table_id"])
        target = str(edge["to_table_id"])
        if source not in known or target not in known:
            continue
        key = (source, target)
        if key in seen:
            continue
        seen.add(key)
        edges.append(key)
    groups = {str(table["table_id"]): _table_schema(table) for table in tables}
    return _Graph(node_ids, edges, groups)


def _field_graph(
    tables: list[dict],
    columns: list[dict],
    table_lineage: list[dict],
    column_lineage: list[dict],
) -> _Graph:
    table_ids = [str(table["table_id"]) for table in tables]
    known_tables = set(table_ids)
    table_groups = {
        str(table["table_id"]): _table_schema(table) for table in tables
    }
    node_ids = list(table_ids)
    groups = dict(table_groups)
    edges: list[tuple[str, str]] = []
    for column in columns:
        table_id = str(column["table_id"])
        if table_id not in known_tables:
            continue
        field_id = f"{table_id}#{column['column_name']}"
        node_ids.append(field_id)
        groups[field_id] = table_groups.get(table_id, UNGROUPED)
        edges.append((table_id, field_id))
    known_fields = set(node_ids)
    for edge in table_lineage:
        source = str(edge["from_table_id"])
        target = str(edge["to_table_id"])
        if source in known_tables and target in known_tables:
            edges.append((source, target))
    for edge in column_lineage:
        source = f"{edge['from_table_id']}#{edge['from_column']}"
        target = f"{edge['to_table_id']}#{edge['to_column']}"
        if source in known_fields and target in known_fields:
            edges.append((source, target))
    return _Graph(node_ids, edges, groups)


def _layout_graph(graph: _Graph, limit: int = MAX_LAYOUT_NODES) -> dict:
    nodes, edges = _cap_graph(graph.node_ids, graph.edges, limit)
    degree = {node_id: 0 for node_id in nodes}
    for source, target in edges:
        if source in degree:
            degree[source] += 1
        if target in degree:
            degree[target] += 1

    clusters_nodes: dict[str, list[str]] = {}
    node_groups: dict[str, str] = {}
    for node_id in nodes:
        group = graph.groups.get(node_id, UNGROUPED)
        node_groups[node_id] = group
        clusters_nodes.setdefault(group, []).append(node_id)

    cluster_order = sorted(clusters_nodes)
    laid_out: list[dict[str, Any]] = []
    for group in cluster_order:
        members = sorted(
            clusters_nodes[group], key=lambda node_id: (-degree[node_id], node_id)
        )
        count = len(members)
        cols = max(1, int(math.ceil(math.sqrt(count))))
        rows = max(1, int(math.ceil(count / cols)))
        width = cols * NODE_CELL + 2 * CLUSTER_PAD
        height = rows * NODE_CELL + CLUSTER_HEADER + 2 * CLUSTER_PAD
        laid_out.append(
            {
                "group": group,
                "members": members,
                "count": count,
                "cols": cols,
                "rows": rows,
                "w": width,
                "h": height,
            }
        )

    max_cluster_w = max((c["w"] for c in laid_out), default=0)
    row_limit = max(MAX_ROW_WIDTH, max_cluster_w)
    x = 0
    y = 0
    row_height = 0
    total_width = 0
    for cluster in laid_out:
        if x > 0 and x + cluster["w"] > row_limit:
            x = 0
            y += row_height + CLUSTER_GAP
            row_height = 0
        cluster["x"] = x
        cluster["y"] = y
        x += cluster["w"] + CLUSTER_GAP
        row_height = max(row_height, cluster["h"])
        total_width = max(total_width, cluster["x"] + cluster["w"])
    total_height = y + row_height if laid_out else 0

    positions: dict[str, list[float]] = {}
    clusters_payload: list[dict[str, Any]] = []
    for cluster in laid_out:
        cx = cluster["x"]
        cy = cluster["y"]
        cols = cluster["cols"]
        for index, node_id in enumerate(cluster["members"]):
            col = index % cols
            row = index // cols
            nx = cx + CLUSTER_PAD + col * NODE_CELL + NODE_CELL / 2
            ny = cy + CLUSTER_HEADER + CLUSTER_PAD + row * NODE_CELL + NODE_CELL / 2
            positions[node_id] = [round(nx, 1), round(ny, 1)]
        clusters_payload.append(
            {
                "group": cluster["group"],
                "x": cx,
                "y": cy,
                "w": cluster["w"],
                "h": cluster["h"],
                "count": cluster["count"],
                "cols": cols,
                "rows": cluster["rows"],
            }
        )
    return {
        "width": total_width,
        "height": total_height,
        "cell": NODE_CELL,
        "pad": CLUSTER_PAD,
        "header": CLUSTER_HEADER,
        "nodes": positions,
        "groups": node_groups,
        "clusters": clusters_payload,
    }


def build_report_layouts(
    *,
    tasks: list[dict],
    task_deps: list[dict],
    tables: list[dict],
    columns: list[dict],
    table_lineage: list[dict],
    column_lineage: list[dict],
    limit: int = MAX_LAYOUT_NODES,
) -> dict[str, dict]:
    """Build deterministic layouts for task / lineage / lineage-fields graphs."""
    return {
        "task": _layout_graph(
            _task_graph(tasks, task_deps), limit
        ),
        "lineage": _layout_graph(
            _table_graph(tables, table_lineage), limit
        ),
        "lineageFields": _layout_graph(
            _field_graph(tables, columns, table_lineage, column_lineage), limit
        ),
    }
