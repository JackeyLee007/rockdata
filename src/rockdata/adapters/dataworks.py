"""DataWorks export adapter.

DataWorks exports a scheduling workflow as one ``*.schedule.json`` file per
task, optionally accompanied by a sibling ``<name>.sql`` file holding the task
script. This adapter walks the exported directories and turns each schedule
file into a :class:`rockdata.models.TaskRecord`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from rockdata.models import TaskRecord


def discover_tasks(
    source_dirs: list[Path],
    *,
    skip_path_parts: list[str] = ["作废流程"],
    default_datasource: str = "spark_catalog",
    errors: list[str] | None = None,
) -> list[TaskRecord]:
    """Discover task records under ``source_dirs``.

    Every ``*.schedule.json`` file found recursively is parsed into a
    ``TaskRecord``. Files whose relative path contains any of
    ``skip_path_parts`` as a whole segment (e.g. voided flows) are skipped.
    The result is sorted by source file path for deterministic output.
    """
    records: list[TaskRecord] = []
    for source_dir in source_dirs:
        source_dir = Path(source_dir)
        if not source_dir.is_dir():
            if errors is not None:
                errors.append(f"dataworks path not found: {source_dir}")
            continue
        for path in sorted(source_dir.rglob("*.schedule.json")):
            rel = path.relative_to(source_dir)
            if any(part in skip_path_parts for part in rel.parts):
                continue
            record = _parse_schedule(path, rel, default_datasource, errors)
            if record is not None:
                records.append(record)
    records.sort(key=lambda r: r.source_file)
    return records


def _parse_schedule(
    path: Path,
    rel: Path,
    default_datasource: str,
    errors: list[str] | None = None,
) -> TaskRecord | None:
    def _warn(message: str) -> None:
        if errors is not None:
            errors.append(f"{path}: {message}")

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _warn(f"cannot read file: {exc}")
        return None
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        _warn(f"invalid JSON: {exc}")
        return None
    if not isinstance(doc, dict):
        _warn("schedule root must be an object")
        return None
    spec = doc.get("spec") or {}
    nodes = spec.get("nodes") if isinstance(spec, dict) else None
    if not isinstance(nodes, list) or not nodes:
        _warn("no schedule nodes found")
        return None
    node = nodes[0]
    if not isinstance(node, dict):
        _warn("first schedule node must be an object")
        return None

    script = node.get("script") or {}
    if not isinstance(script, dict):
        _warn("script must be an object")
        return None
    sql = str(script.get("content") or "")
    if not sql:
        sibling = path.with_name(path.name.replace(".schedule.json", ".sql"))
        if sibling.is_file():
            # Missing script content: fall back to the sibling SQL file so
            # later stages can still parse lineage (or report it unresolved).
            try:
                sql = sibling.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                _warn(f"cannot read sibling SQL {sibling}: {exc}")

    datasource_node = node.get("datasource") or {}
    metadata = datasource_node.get("metadata") or {}
    datasource = (
        metadata.get("calcEngineName")
        or datasource_node.get("name")
        or default_datasource
    )

    raw_id = node.get("id")
    if raw_id is None or str(raw_id) == "":
        raw_id = hashlib.sha1(str(rel).encode("utf-8")).hexdigest()[:12]

    parts = list(rel.parts)
    return TaskRecord(
        task_id=str(raw_id),
        name=str(node.get("name") or ""),
        project=parts[0] if parts else "",
        path=str(rel),
        datasource=str(datasource),
        language=str(script.get("language") or ""),
        sql=sql,
        scheduled_inputs=_node_outputs(node.get("inputs")),
        scheduled_outputs=_node_outputs(node.get("outputs")),
        source_file=str(path),
        source_hash=hashlib.sha256((text + "\n" + sql).encode("utf-8")).hexdigest(),
    )


def _node_outputs(raw: object) -> list[str]:
    """Extract ``nodeOutputs[].data`` values from an inputs/outputs block."""
    if not isinstance(raw, dict):
        return []
    outputs = raw.get("nodeOutputs") or []
    if not isinstance(outputs, list):
        return []
    values = []
    for entry in outputs:
        if isinstance(entry, dict) and entry.get("data") is not None:
            values.append(str(entry["data"]))
    return values
