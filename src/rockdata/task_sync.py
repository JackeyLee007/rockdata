"""Sync DataWorks task definitions through the aliyun CLI.

Fetches complete node definitions (FlowSpec via ``get-node``, supplemented
with ``get-file`` when SQL/description/schedule fields are missing), stores one
JSON file per task under ``<output_dir>/synced-tasks/`` and lets ``build``
merge them onto the locally exported tasks by ``task_id``.

``rockdata task sync <task_id>`` recursively syncs downstream tasks found in
the local snapshot's task dependency graph (``--down N`` limits hops), and
automatically fetches unknown referenced node IDs with the same project id.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from rockdata.adapters.ssh_sql import extract_sql_from_ssh
from rockdata.config import Config
from rockdata.models import TaskRecord

SYNCED_TASKS_DIRNAME = "synced-tasks"
_CLI_TIMEOUT_FLAGS = ["--read-timeout", "60", "--connect-timeout", "10"]
_SUBPROCESS_TIMEOUT_SECONDS = 75
_NODE_ID_RE = re.compile(r"^\d{4,}$")

# Fields overlaid from a synced task file onto an existing local task.
_OVERLAY_FIELDS = (
    "name",
    "project",
    "path",
    "datasource",
    "language",
    "sql",
    "description",
    "owner",
    "cron",
    "script_id",
    "project_id",
    "self_task_id",
)
_LIST_FIELDS = ("scheduled_inputs", "scheduled_outputs")
_NEW_EMPTY_FIELDS = (
    "description",
    "owner",
    "cron",
    "script_id",
    "project_id",
    "self_task_id",
)


class SyncTaskError(RuntimeError):
    """Raised when a task definition cannot be fetched, parsed or applied."""


# ---------------------------------------------------------------------------
# paths / storage
# ---------------------------------------------------------------------------


def synced_tasks_dir(output_dir: Path) -> Path:
    return Path(output_dir) / SYNCED_TASKS_DIRNAME


def _synced_task_path(output_dir: Path, task_id: str) -> Path:
    return synced_tasks_dir(output_dir) / f"{task_id}.json"


def _write_payload(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def _existing_payload(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _definition_json(payload: dict) -> str:
    return json.dumps(
        {
            "flow_spec": payload.get("definition") or {},
            "supplement": payload.get("supplement"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _hash_task(task: dict) -> str:
    encoded = json.dumps(task, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _record_from_payload(payload: dict, source_file: Path) -> TaskRecord:
    task = payload.get("task") if isinstance(payload.get("task"), dict) else {}
    task_id = str(payload.get("task_id") or task.get("task_id") or "")
    if not task_id:
        raise SyncTaskError(f"{source_file}: missing task_id")
    inputs = task.get("scheduled_inputs") or []
    outputs = task.get("scheduled_outputs") or []
    return TaskRecord(
        task_id=task_id,
        name=str(task.get("name") or ""),
        project=str(task.get("project") or ""),
        path=str(task.get("path") or ""),
        datasource=str(task.get("datasource") or ""),
        language=str(task.get("language") or ""),
        sql=str(task.get("sql") or ""),
        scheduled_inputs=[str(v) for v in inputs if str(v)],
        scheduled_outputs=[str(v) for v in outputs if str(v)],
        source_file=str(source_file),
        source_hash=str(
            payload.get("source_hash")
            or _hash_task(task)
        ),
        description=str(task.get("description") or ""),
        owner=str(task.get("owner") or ""),
        cron=str(task.get("cron") or ""),
        script_id=str(payload.get("script_id") or task.get("script_id") or ""),
        project_id=str(payload.get("project_id") or task.get("project_id") or ""),
        self_task_id=str(
            payload.get("self_task_id") or task.get("self_task_id") or ""
        ),
        definition_json=_definition_json(payload),
    )


def load_synced_task_records(
    output_dir: Path,
) -> tuple[list[TaskRecord], list[str]]:
    """Load ``synced-tasks/*.json`` files (empty when directory absent)."""
    sync_dir = synced_tasks_dir(output_dir)
    records: list[TaskRecord] = []
    warnings: list[str] = []
    if not sync_dir.is_dir():
        return records, warnings
    for path in sorted(sync_dir.glob("*.json")):
        payload = _existing_payload(path)
        if payload is None:
            warnings.append(f"{path}: invalid synced task JSON; ignored")
            continue
        try:
            records.append(_record_from_payload(payload, path))
        except SyncTaskError as exc:
            warnings.append(f"{path}: {exc}; ignored")
    return records, warnings


def merge_synced_tasks(
    tasks: list[TaskRecord], synced: list[TaskRecord]
) -> list[TaskRecord]:
    """Overlay synced task records onto discovered tasks by task_id.

    Non-empty synced fields override local values; missing/empty synced
    fields fall back to the local task.  Unknown task_ids are appended as new
    tasks.  Existing tasks keep their local ``source_file`` path so parse
    cache keys stay stable while ``source_hash`` follows the synced task.
    """
    by_id = {task.task_id: task for task in tasks}
    for record in synced:
        existing = by_id.get(record.task_id)
        if existing is None:
            new_record = TaskRecord(**record.__dict__)
            tasks.append(new_record)
            by_id[record.task_id] = new_record
            continue
        for field in _OVERLAY_FIELDS:
            value = getattr(record, field)
            if value:
                setattr(existing, field, value)
        for field in _LIST_FIELDS:
            value = getattr(record, field)
            if value:
                setattr(existing, field, list(value))
        existing.source_hash = record.source_hash
        if record.definition_json:
            existing.definition_json = record.definition_json
    return tasks


# ---------------------------------------------------------------------------
# aliyun CLI calls / response parsing
# ---------------------------------------------------------------------------


def _run_aliyun(args: list[str], runner=None) -> dict:
    if runner is not None:
        payload = runner(args)
        if isinstance(payload, str):
            payload = json.loads(payload)
        if not isinstance(payload, dict):
            raise SyncTaskError("DataWorks returned a non-object JSON payload")
        return payload
    aliyun = shutil.which("aliyun")
    if not aliyun:
        raise SyncTaskError(
            "aliyun CLI not found in PATH; install and configure it first."
        )
    command = [aliyun, *args, *_CLI_TIMEOUT_FLAGS]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SyncTaskError("aliyun CLI timed out while calling DataWorks") from exc
    except OSError as exc:
        raise SyncTaskError(f"failed to start aliyun CLI: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise SyncTaskError(
            f"DataWorks request failed ({' '.join(args[:2])}): {detail}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SyncTaskError(
            f"DataWorks returned invalid JSON (aliyun {' '.join(args[:2])})"
        ) from exc
    if not isinstance(payload, dict):
        raise SyncTaskError("DataWorks returned a non-object JSON payload")
    return payload


def _parse_spec(payload: dict) -> tuple[dict, dict]:
    node = payload.get("Node")
    if not isinstance(node, dict):
        raise SyncTaskError("DataWorks get-node response missing Node")
    spec_raw = node.get("Spec")
    if isinstance(spec_raw, str):
        try:
            flow_spec = json.loads(spec_raw)
        except json.JSONDecodeError as exc:
            raise SyncTaskError(f"DataWorks Node.Spec is not valid JSON: {exc}") from exc
    elif isinstance(spec_raw, dict):
        flow_spec = spec_raw
    else:
        flow_spec = {}
    if not isinstance(flow_spec, dict) or not flow_spec:
        raise SyncTaskError("DataWorks get-node response missing Node.Spec")
    return node, flow_spec


def _flow_root(flow_spec: dict) -> dict:
    inner = flow_spec.get("spec")
    return inner if isinstance(inner, dict) else flow_spec


def _node_outputs(raw: object) -> list[str]:
    if not isinstance(raw, dict):
        return []
    outputs = raw.get("nodeOutputs") or []
    if not isinstance(outputs, list):
        return []
    values: list[str] = []
    for entry in outputs:
        if isinstance(entry, dict) and entry.get("data") is not None:
            values.append(str(entry["data"]))
    return values


def _dependency_outputs(raw: object, node_id: str) -> list[str]:
    if not isinstance(raw, list):
        return []
    values: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        entry_node = entry.get("nodeId")
        if entry_node is not None and str(entry_node) != node_id:
            continue
        depends = entry.get("depends")
        if not isinstance(depends, list):
            continue
        for dep in depends:
            if isinstance(dep, dict) and dep.get("output") is not None:
                values.append(str(dep["output"]))
    return values


def _merge_unique(*groups: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for group in groups:
        for value in group:
            if value and value not in seen:
                seen.add(value)
                result.append(value)
    return result


def _normalize_sql(content: object) -> str:
    """Extract embedded SQL from DataWorks SSH shell scripts."""
    text = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    stripped = text.lstrip()
    if stripped.startswith("#!") or "bash" in stripped[:120].lower():
        extracted = extract_sql_from_ssh(text)
        if extracted:
            return extracted
    return text


def _get_file_data(task_id: str, project_id: str, runner=None) -> dict:
    args = ["dataworks-public", "get-file", "--node-id", task_id]
    if project_id:
        args.extend(["--project-id", project_id])
    payload = _run_aliyun(args, runner)
    data = payload.get("Data")
    return data if isinstance(data, dict) else payload


def _fetch_definition(
    task_id: str,
    project_id: str,
    file_id: str,
    existing: TaskRecord | None,
    runner=None,
) -> tuple[dict, dict, dict | None]:
    """Fetch one task definition; returns (normalized_task, flow_spec, supplement)."""
    args = ["dataworks-public", "get-node", "--id", task_id]
    if project_id:
        args.extend(["--project-id", project_id])
    payload = _run_aliyun(args, runner)
    node, flow_spec = _parse_spec(payload)
    root = _flow_root(flow_spec)
    nodes = root.get("nodes") if isinstance(root, dict) else None
    if not isinstance(nodes, list) or not nodes:
        raise SyncTaskError(f"DataWorks node spec has no nodes for task {task_id}")
    chosen = None
    for candidate in nodes:
        if isinstance(candidate, dict) and str(candidate.get("id")) == task_id:
            chosen = candidate
            break
    if chosen is None:
        chosen = nodes[0] if isinstance(nodes[0], dict) else {}
    script = chosen.get("script") if isinstance(chosen.get("script"), dict) else {}
    node_meta = chosen.get("metadata") if isinstance(chosen.get("metadata"), dict) else {}
    project_meta = node_meta.get("project") if isinstance(node_meta.get("project"), dict) else {}
    trigger = chosen.get("trigger") if isinstance(chosen.get("trigger"), dict) else {}
    deps = root.get("dependencies")
    if deps is None:
        deps = root.get("flow")
    if deps is None:
        deps = flow_spec.get("dependencies")

    sql = _normalize_sql(script.get("content"))
    name = str(chosen.get("name") or (node.get("Name") if isinstance(node, dict) else "") or "")
    description = str(chosen.get("description") or "")
    owner = str(chosen.get("owner") or node.get("Owner") or "")
    cron = str(trigger.get("cron") or "")
    script_id = str(script.get("id") or node.get("FileId") or file_id or "")
    project_id_value = str(
        node_meta.get("projectId")
        or project_meta.get("projectId")
        or project_id
        or ""
    )
    self_task_id = str(
        node.get("TaskId")
        or chosen.get("taskId")
        or ""
    )
    project_name = str(project_meta.get("projectIdentifier") or "")
    path = str(script.get("path") or "")
    datasource_node = chosen.get("datasource") if isinstance(chosen.get("datasource"), dict) else {}
    datasource_meta = (
        datasource_node.get("metadata")
        if isinstance(datasource_node.get("metadata"), dict)
        else {}
    )
    datasource = str(
        datasource_meta.get("calcEngineName")
        or datasource_node.get("name")
        or ""
    )
    language = str(script.get("language") or "")
    inputs = _merge_unique(
        _node_outputs(chosen.get("inputs")),
        _dependency_outputs(deps, task_id),
    )
    outputs = _node_outputs(chosen.get("outputs"))

    supplement: dict | None = None
    need_supplement = (
        not sql
        or not name
        or not script_id
        or (not inputs and not outputs)
    )
    if need_supplement:
        data = _get_file_data(task_id, project_id_value, runner)
        file_info = data.get("File") if isinstance(data.get("File"), dict) else {}
        config_info = (
            data.get("NodeConfiguration")
            if isinstance(data.get("NodeConfiguration"), dict)
            else {}
        )
        supplement = {
            "content": str(file_info.get("Content") or ""),
            "description": str(file_info.get("FileDescription") or ""),
            "name": str(file_info.get("FileName") or ""),
            "owner": str(file_info.get("Owner") or ""),
            "file_id": str(file_info.get("FileId") or ""),
            "cron": str(config_info.get("CronExpress") or ""),
            "input_list": [
                str(item.get("Input") or "")
                for item in (config_info.get("InputList") or [])
                if isinstance(item, dict) and item.get("Input")
            ],
            "output_list": [
                str(item.get("Output") or "")
                for item in (config_info.get("OutputList") or [])
                if isinstance(item, dict) and item.get("Output")
            ],
        }
        if not sql:
            sql = _normalize_sql(supplement["content"])
        if not description and supplement["description"]:
            description = supplement["description"]
        if not name and supplement["name"]:
            name = supplement["name"]
        if not owner and supplement["owner"]:
            owner = supplement["owner"]
        if not script_id and supplement["file_id"]:
            script_id = supplement["file_id"]
        if not cron and supplement["cron"]:
            cron = supplement["cron"]
        if not inputs and supplement["input_list"]:
            inputs = supplement["input_list"]
        if not outputs and supplement["output_list"]:
            outputs = supplement["output_list"]

    old = existing
    normalized = {
        "task_id": task_id,
        "name": name or (old.name if old else ""),
        "project": project_name or (old.project if old else ""),
        "path": path or (old.path if old else ""),
        "datasource": datasource or (old.datasource if old else ""),
        "language": language or (old.language if old else ""),
        "sql": sql or (old.sql if old else ""),
        "scheduled_inputs": inputs
        if inputs
        else (list(old.scheduled_inputs) if old else []),
        "scheduled_outputs": outputs
        if outputs
        else (list(old.scheduled_outputs) if old else []),
        "description": description or (old.description if old else ""),
        "owner": owner or (old.owner if old else ""),
        "cron": cron or (old.cron if old else ""),
        "script_id": script_id_override(script_id, old),
        "project_id": project_id_value
        or (old.project_id if old else ""),
        "self_task_id": self_task_id
        or (old.self_task_id if old else ""),
    }
    return normalized, flow_spec, supplement


def _fetch_task_definition(
    self_task_id: str,
    project_id: str,
    snapshot_tasks: dict[str, TaskRecord],
    runner=None,
) -> tuple[str, dict, dict, None]:
    """Fetch one published scheduling task via get-task by its self task id.

    The graph/local tasks are keyed by the DataWorks node id; the node id is
    recovered from the task outputs (Task.Outputs.TaskOutputs[].Output
    contains the numeric node id alongside output artifact names).
    """
    payload = _run_aliyun(
        ["dataworks-public", "get-task", "--id", self_task_id], runner
    )
    task = payload.get("Task")
    if not isinstance(task, dict):
        raise SyncTaskError(f"DataWorks get-task response missing Task for {self_task_id}")
    raw_outputs = task.get("Outputs") if isinstance(task.get("Outputs"), dict) else {}
    task_outputs = raw_outputs.get("TaskOutputs")
    outputs: list[str] = []
    if isinstance(task_outputs, list):
        for entry in task_outputs:
            if isinstance(entry, dict) and entry.get("Output") is not None:
                outputs.append(str(entry["Output"]))
    numeric_outputs = [value for value in outputs if _NODE_ID_RE.match(value)]
    if not numeric_outputs:
        raise SyncTaskError(
            f"cannot determine node id from get-task outputs for {self_task_id}"
        )
    node_id = numeric_outputs[0]
    old = snapshot_tasks.get(node_id)
    inputs: list[str] = []
    dependencies = task.get("Dependencies")
    if isinstance(dependencies, list):
        for dep in dependencies:
            if not isinstance(dep, dict):
                continue
            value = dep.get("UpstreamOutput") or dep.get("UpstreamTaskId")
            if value is not None and str(value):
                inputs.append(str(value))
    script = task.get("Script") if isinstance(task.get("Script"), dict) else {}
    trigger = task.get("Trigger") if isinstance(task.get("Trigger"), dict) else {}
    script_content = _normalize_sql(script.get("Content"))
    name = str(task.get("Name") or "")
    description = str(task.get("Description") or "")
    owner = str(task.get("Owner") or "")
    cron = str(trigger.get("Cron") or "")
    project_id_value = str(task.get("ProjectId") or project_id or "")
    language = (
        old.language
        if old and old.language
        else str(task.get("Type") or "")
    )
    normalized = {
        "task_id": node_id,
        "name": name or (old.name if old else ""),
        "project": old.project if old else "",
        "path": old.path if old and old.path else name,
        "datasource": old.datasource if old else "",
        "language": language,
        "sql": script_content or (old.sql if old else ""),
        "scheduled_inputs": inputs
        if inputs
        else (list(old.scheduled_inputs) if old else []),
        "scheduled_outputs": outputs
        if outputs
        else (list(old.scheduled_outputs) if old else []),
        "description": description or (old.description if old else ""),
        "owner": owner or (old.owner if old else ""),
        "cron": cron or (old.cron if old else ""),
        "script_id": old.script_id if old else "",
        "project_id": project_id_value,
        "self_task_id": str(task.get("Id") or self_task_id),
    }
    return node_id, normalized, task, None


def script_id_override(value: str, old: TaskRecord | None) -> str:
    return value or (old.script_id if old else "")


# ---------------------------------------------------------------------------
# snapshot helpers
# ---------------------------------------------------------------------------


def _snapshot_tasks(db_path: Path) -> tuple[dict[str, TaskRecord], dict[str, list[str]]]:
    if not db_path.is_file():
        return {}, {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
        deps = conn.execute(
            "SELECT from_task_id, to_task_id FROM task_deps"
        ).fetchall()
    except sqlite3.Error:
        return {}, {}
    finally:
        try:
            conn.close()
        except Exception:
            pass
    tasks: dict[str, TaskRecord] = {}
    for row in rows:
        data = dict(row)
        try:
            inputs = json.loads(data.get("scheduled_inputs") or "[]")
        except json.JSONDecodeError:
            inputs = []
        try:
            outputs = json.loads(data.get("scheduled_outputs") or "[]")
        except json.JSONDecodeError:
            outputs = []
        record = TaskRecord(
            task_id=str(data.get("task_id") or ""),
            name=str(data.get("name") or ""),
            project=str(data.get("project") or ""),
            path=str(data.get("path") or ""),
            datasource=str(data.get("datasource") or ""),
            language=str(data.get("language") or ""),
            sql=str(data.get("sql") or ""),
            scheduled_inputs=[str(v) for v in inputs],
            scheduled_outputs=[str(v) for v in outputs],
            source_file=str(data.get("source_file") or ""),
            source_hash=str(data.get("source_hash") or ""),
            description=str(data.get("description") or ""),
            owner=str(data.get("owner") or ""),
            cron=str(data.get("cron") or ""),
            script_id=str(data.get("script_id") or ""),
            project_id=str(data.get("project_id") or ""),
            self_task_id=str(data.get("self_task_id") or ""),
            definition_json=str(data.get("definition_json") or ""),
        )
        if record.task_id:
            tasks[record.task_id] = record
    adjacency: dict[str, list[str]] = {}
    for row in deps:
        adjacency.setdefault(str(row["from_task_id"]), []).append(
            str(row["to_task_id"])
        )
    return tasks, adjacency


def _downstream_plan(
    root_id: str, adjacency: dict[str, list[str]], down: int | None
) -> list[str]:
    if down == 0:
        return []
    visited = {root_id}
    frontier = [root_id]
    ordered: list[str] = []
    depth = 0
    while frontier:
        depth += 1
        next_frontier: list[str] = []
        for node in frontier:
            for child in adjacency.get(node, []):
                if child in visited:
                    continue
                visited.add(child)
                ordered.append(child)
                next_frontier.append(child)
        if down is not None and depth >= down:
            break
        frontier = next_frontier
        if not frontier:
            break
    return ordered


def _node_refs(task: dict) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for field in ("scheduled_inputs", "scheduled_outputs"):
        for value in task.get(field) or []:
            text = str(value).strip()
            if _NODE_ID_RE.match(text) and text not in seen:
                seen.add(text)
                refs.append(text)
    return refs


def _changes(
    existing: TaskRecord | None, new_task: dict, existing_payload: dict
) -> dict:
    changes: dict[str, object] = {
        "is_new_task": existing is None,
        "sql_changed": False,
        "scheduled_inputs_changed": False,
        "scheduled_outputs_changed": False,
        "fields_changed": [],
    }
    if existing is None:
        changes["sql_changed"] = bool(new_task.get("sql"))
        changes["scheduled_inputs_changed"] = bool(new_task.get("scheduled_inputs"))
        changes["scheduled_outputs_changed"] = bool(new_task.get("scheduled_outputs"))
        changes["fields_changed"] = [
            field
            for field in (
                "name",
                "project",
                "path",
                "datasource",
                "language",
                "description",
                "owner",
                "cron",
                "script_id",
                "project_id",
                "self_task_id",
            )
            if new_task.get(field)
        ]
        return changes
    for field in (
        "name",
        "project",
        "path",
        "datasource",
        "language",
        "description",
        "owner",
        "cron",
        "script_id",
        "project_id",
        "self_task_id",
    ):
        if str(getattr(existing, field) or "") != str(new_task.get(field) or ""):
            changes["fields_changed"].append(field)
    changes["sql_changed"] = existing.sql != str(new_task.get("sql") or "")
    changes["scheduled_inputs_changed"] = list(existing.scheduled_inputs) != list(
        new_task.get("scheduled_inputs") or []
    )
    changes["scheduled_outputs_changed"] = list(existing.scheduled_outputs) != list(
        new_task.get("scheduled_outputs") or []
    )
    return changes


def _semantic_payload(payload: dict) -> dict:
    return {
        key: value
        for key, value in payload.items()
        if key != "fetched_at"
    }


# ---------------------------------------------------------------------------
# sync entry point
# ---------------------------------------------------------------------------


def _fetch_many(
    task_ids: list[str],
    *,
    project_id: str,
    file_id: str,
    existing_map: dict[str, TaskRecord],
    workers: int,
    runner=None,
) -> tuple[dict[str, tuple[dict, dict, dict | None]], dict[str, str]]:
    results: dict[str, tuple[dict, dict, dict | None]] = {}
    errors: dict[str, str] = {}
    if not task_ids:
        return results, errors

    def run_one(tid: str):
        existing = existing_map.get(tid)
        task_file_id = file_id if tid == task_ids[0] else ""
        return tid, _fetch_definition(
            tid,
            project_id,
            task_file_id,
            existing,
            runner,
        )

    if workers <= 1 or len(task_ids) == 1:
        for tid in task_ids:
            try:
                results[tid] = run_one(tid)[1]
            except Exception as exc:  # noqa: BLE001
                errors[tid] = str(exc)
        return results, errors
    with ThreadPoolExecutor(max_workers=min(workers, len(task_ids))) as pool:
        futures = {pool.submit(run_one, tid): tid for tid in task_ids}
        for future in as_completed(futures):
            tid = futures[future]
            try:
                _, value = future.result()
                results[tid] = value
            except Exception as exc:  # noqa: BLE001
                errors[tid] = str(exc)
    return results, errors


def sync_task_definition(
    config: Config,
    task_id: str,
    *,
    down: int | None = None,
    max_tasks: int | None = None,
    workers: int = 4,
    project_id: str | None = None,
    file_id: str | None = None,
    dry_run: bool = False,
    runner=None,
) -> dict:
    requested_id = str(task_id or "").strip()
    if not requested_id:
        raise SyncTaskError("task_id is required")
    if down is not None and down < 0:
        raise SyncTaskError("--down must be >= 0")
    if max_tasks is not None and max_tasks < 1:
        raise SyncTaskError("--max-tasks must be >= 1")
    workers = max(1, int(workers))
    resolved_project = (
        (str(project_id) if project_id else "")
        or str(getattr(config, "dataworks_project_id", "") or "")
        or "206597"
    )

    db_path = config.output_dir / "rockdata.db"
    snapshot_tasks, adjacency = _snapshot_tasks(db_path)
    root_is_task = requested_id.startswith("2")
    warnings: list[str] = []
    fetched: dict[str, tuple[dict, dict, dict | None]] = {}
    errors: dict[str, str] = {}

    if root_is_task:
        node_id, normalized, raw_definition, supplement = _fetch_task_definition(
            requested_id, resolved_project, snapshot_tasks, runner
        )
        fetched[node_id] = (normalized, raw_definition, supplement)
    else:
        node_id = requested_id

    downstream = _downstream_plan(node_id, adjacency, down)
    planned = [node_id, *downstream]
    if max_tasks is not None and len(planned) > max_tasks:
        warnings.append(
            f"task count truncated from {len(planned)} to {max_tasks} by --max-tasks"
        )
        planned = planned[:max_tasks]
    remaining = [tid for tid in planned if tid not in fetched]
    existing_map = {tid: snapshot_tasks[tid] for tid in remaining if tid in snapshot_tasks}
    other_fetched, other_errors = _fetch_many(
        remaining,
        project_id=resolved_project,
        file_id=(str(file_id) if file_id else ""),
        existing_map=existing_map,
        workers=workers,
        runner=runner,
    )
    fetched.update(other_fetched)
    errors.update(other_errors)
    if not root_is_task and node_id in errors:
        raise SyncTaskError(errors[node_id])
    for tid in planned:
        if tid in errors:
            warnings.append(f"task {tid}: sync failed: {errors[tid]}")

    # Discover unknown referenced node IDs from the fetched definitions.
    known_ids = set(snapshot_tasks) | set(planned) | set(fetched)
    attempted = set(planned)
    unknown_ids: list[str] = []
    for tid in planned:
        if tid not in fetched:
            continue
        normalized_task = fetched[tid][0]
        for ref in _node_refs(normalized_task):
            if ref in known_ids or ref in attempted:
                continue
            attempted.add(ref)
            unknown_ids.append(ref)
    if max_tasks is not None and len(planned) + len(unknown_ids) > max_tasks:
        keep = max(0, max_tasks - len(planned))
        if len(unknown_ids) > keep:
            warnings.append(
                f"unknown referenced tasks truncated to {keep} by --max-tasks"
            )
        unknown_ids = unknown_ids[:keep]

    unknown_map = {tid: snapshot_tasks[tid] for tid in unknown_ids if tid in snapshot_tasks}
    unknown_fetched, unknown_errors = _fetch_many(
        unknown_ids,
        project_id=resolved_project,
        file_id="",
        existing_map=unknown_map,
        workers=workers,
        runner=runner,
    )
    for tid in unknown_ids:
        if tid in unknown_errors:
            warnings.append(
                f"unknown referenced task {tid}: sync failed: {unknown_errors[tid]}"
            )

    all_ids = [tid for tid in planned if tid in fetched] + [
        tid for tid in unknown_ids if tid in unknown_fetched
    ]
    entries: list[dict] = []
    written_ids: list[str] = []
    new_ids: list[str] = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for tid in all_ids:
        normalized, definition, supplement = (
            fetched[tid] if tid in fetched else unknown_fetched[tid]
        )
        existing = snapshot_tasks.get(tid)
        synced_path = _synced_task_path(config.output_dir, tid)
        old_payload = _existing_payload(synced_path)
        task_payload = dict(normalized)
        source = (
            "dataworks-get-task"
            if root_is_task and tid == node_id
            else "dataworks-get-node"
        )
        payload = {
            "task_id": tid,
            "project_id": normalized.get("project_id", ""),
            "script_id": normalized.get("script_id", ""),
            "self_task_id": normalized.get("self_task_id", ""),
            "source": source,
            "fetched_at": now,
            "task": task_payload,
            "definition": definition,
            "supplement": supplement,
            "source_hash": _hash_task(task_payload),
        }
        file_changed = (
            old_payload is None
            or _semantic_payload(old_payload) != _semantic_payload(payload)
        )
        changes = _changes(existing, normalized, old_payload or {})
        if existing is None:
            new_ids.append(tid)
        written = False
        if file_changed and not dry_run:
            _write_payload(synced_path, payload)
            written = True
            written_ids.append(tid)
        status = "new" if existing is None else (
            "changed" if file_changed else "unchanged"
        )
        entries.append(
            {
                "task_id": tid,
                "name": normalized.get("name", ""),
                "status": status,
                "written": written,
                "file_changed": file_changed,
                "unknown_ref": tid in unknown_ids,
                "changes": changes,
            }
        )
    root_self_id = ""
    if node_id in fetched:
        root_self_id = str(fetched[node_id][0].get("self_task_id", ""))
    return {
        "requested_id": requested_id,
        "root_task_id": node_id,
        "self_task_id": root_self_id,
        "project_id": resolved_project,
        "dry_run": dry_run,
        "down": down,
        "tasks": entries,
        "fetched": len(all_ids),
        "written": len(written_ids),
        "written_task_ids": written_ids,
        "new_task_ids": new_ids,
        "unknown_task_ids": [tid for tid in unknown_ids if tid in unknown_fetched],
        "warnings": warnings,
        "built": False,
        "lightweight_updated": False,
        "report_updated": False,
    }


# ---------------------------------------------------------------------------
# lightweight update (--no-build)
# ---------------------------------------------------------------------------


def _task_from_row(row: sqlite3.Row) -> TaskRecord:
    data = dict(row)
    try:
        inputs = json.loads(data.get("scheduled_inputs") or "[]")
    except json.JSONDecodeError:
        inputs = []
    try:
        outputs = json.loads(data.get("scheduled_outputs") or "[]")
    except json.JSONDecodeError:
        outputs = []
    return TaskRecord(
        task_id=str(data.get("task_id") or ""),
        name=str(data.get("name") or ""),
        project=str(data.get("project") or ""),
        path=str(data.get("path") or ""),
        datasource=str(data.get("datasource") or ""),
        language=str(data.get("language") or ""),
        sql=str(data.get("sql") or ""),
        scheduled_inputs=[str(v) for v in inputs],
        scheduled_outputs=[str(v) for v in outputs],
        source_file=str(data.get("source_file") or ""),
        source_hash=str(data.get("source_hash") or ""),
        description=str(data.get("description") or ""),
        owner=str(data.get("owner") or ""),
        cron=str(data.get("cron") or ""),
        script_id=str(data.get("script_id") or ""),
        project_id=str(data.get("project_id") or ""),
        self_task_id=str(data.get("self_task_id") or ""),
        definition_json=str(data.get("definition_json") or ""),
    )


def lightweight_update_tasks(config: Config, task_ids: list[str]) -> dict:
    """Apply synced task definitions to the snapshot for selected tasks.

    Parses only the affected tasks, rewrites their task rows, slots,
    dependencies, lineage and the tables/columns derived from lineage, then
    re-renders report.html/report.md.  MDL, conflicts and search_index are
    intentionally left for a full ``rockdata build``.
    """
    from rockdata import build as build_mod
    from rockdata.adapters.metadata import (
        load_metadata_files,
        load_synced_metadata,
        merge_synced_metadata,
        synced_metadata_dir,
    )
    from rockdata.conflicts import canonical_field_set
    from rockdata.ids import normalize_identifier
    from rockdata.mdl import load_overlay
    from rockdata.models import ColumnRow, TableRow, UnparsedRow
    from rockdata.report import write_reports
    from rockdata.semantic import apply_semantic_overlay
    from rockdata.sqlparser import parse_task_sql, parsed_from_json, parsed_to_json
    from rockdata.store import (
        init_db,
        read_metadata_cache,
        read_source_cache,
        write_metadata_cache,
        write_source_cache,
    )

    affected = {str(tid) for tid in task_ids}
    if not affected:
        return {"updated_tasks": [], "tables": 0, "columns": 0}
    db_path = config.output_dir / "rockdata.db"
    if not db_path.is_file():
        raise SyncTaskError(
            f"snapshot not found: {db_path} (run 'rockdata build' first)"
        )
    synced_records, sync_warnings = load_synced_task_records(config.output_dir)
    synced_by_id = {record.task_id: record for record in synced_records}
    missing = sorted(tid for tid in affected if tid not in synced_by_id)
    if missing:
        raise SyncTaskError(
            f"synced task file missing for: {', '.join(missing)}"
        )

    conn = init_db(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
        tasks = [_task_from_row(row) for row in rows]
    finally:
        conn.close()
    tasks_by_id = {task.task_id: task for task in tasks}
    for tid in sorted(affected):
        record = synced_by_id[tid]
        existing = tasks_by_id.get(tid)
        if existing is None:
            new_record = TaskRecord(**record.__dict__)
            tasks.append(new_record)
            tasks_by_id[tid] = new_record
        else:
            for field in _OVERLAY_FIELDS:
                value = getattr(record, field)
                if value:
                    setattr(existing, field, value)
            for field in _LIST_FIELDS:
                value = getattr(record, field)
                if value:
                    setattr(existing, field, list(value))
            existing.source_hash = record.source_hash
            if record.definition_json:
                existing.definition_json = record.definition_json

    metadata_cache = read_metadata_cache(db_path)
    fresh_metadata: dict[str, str] = {}
    metadata = load_metadata_files(
        config.metadata_files,
        config.defaults,
        cache=metadata_cache,
        fresh_cache=fresh_metadata,
    )
    synced_metadata = load_synced_metadata(
        synced_metadata_dir(config.output_dir),
        config.defaults,
        cache=metadata_cache,
        fresh_cache=fresh_metadata,
    )
    synced_tables = merge_synced_metadata(metadata, synced_metadata)
    write_metadata_cache(db_path, fresh_metadata)
    table_schemas = {
        key: [column.name for column in meta.columns]
        for key, meta in metadata.tables.items()
    }
    schema_index = build_mod._schema_name_index(table_schemas)
    cache = read_source_cache(db_path)
    parsed_by_task = {}
    fresh_cache: dict[str, tuple[str, str]] = {}
    for task in tasks:
        parsed = None
        if task.task_id not in affected:
            cached = cache.get(task.source_file)
            if cached is not None:
                try:
                    parsed = parsed_from_json(cached[1])
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    parsed = None
        if parsed is None:
            parsed = parse_task_sql(
                task.sql,
                config.defaults,
                table_schemas=table_schemas,
                dialect=config.sql_dialect,
            )
            fingerprint = build_mod._task_fingerprint(
                source_hash=task.source_hash,
                parsed=parsed,
                config=config,
                table_schemas=table_schemas,
                schema_index=schema_index,
            )
            fresh_cache[task.source_file] = (
                fingerprint,
                parsed_to_json(parsed),
            )
        parsed_by_task[task.task_id] = parsed

    slots = build_mod._assemble_slots(tasks, parsed_by_task)
    task_deps = build_mod._assemble_deps(tasks, parsed_by_task)
    tables, columns = build_mod._assemble_tables_columns(
        parsed_by_task, metadata.tables, synced_tables=synced_tables
    )
    table_lineage, column_lineage = build_mod._assemble_lineage(
        tasks, parsed_by_task
    )
    overlay = load_overlay(config.output_dir / "mdl" / "overlay", config.defaults)
    tables, columns, column_lineage = apply_semantic_overlay(
        tables=tables,
        columns=columns,
        column_lineage=column_lineage,
        overlay=overlay,
    )
    canonical_fields = {
        field.lower()
        for field in canonical_field_set(overlay.canonical, overlay.synonyms)
    }
    for column in columns:
        if f"{column.table_id}.{column.column_name}".lower() in canonical_fields:
            column.is_canonical = True
    unparsed = [
        UnparsedRow(
            task_id=task.task_id,
            source_file=task.source_file,
            reason=parsed_by_task[task.task_id].unparsed_reason or "",
        )
        for task in tasks
        if task.task_id in affected
        and parsed_by_task[task.task_id].unparsed_reason
    ]

    conn = init_db(db_path)
    try:
        with conn:
            for tid in sorted(affected):
                task = tasks_by_id[tid]
                conn.execute(
                    "INSERT OR REPLACE INTO tasks(task_id, name, project, path,"
                    " datasource, language, sql, scheduled_inputs, scheduled_outputs,"
                    " source_file, source_hash, description, owner, cron, script_id,"
                    " project_id, self_task_id, definition_json)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        task.task_id,
                        task.name,
                        task.project,
                        task.path,
                        task.datasource,
                        task.language,
                        task.sql,
                        json.dumps(task.scheduled_inputs),
                        json.dumps(task.scheduled_outputs),
                        task.source_file,
                        task.source_hash,
                        task.description,
                        task.owner,
                        task.cron,
                        task.script_id,
                        task.project_id,
                        task.self_task_id,
                        task.definition_json,
                    ),
                )
            placeholders = ",".join("?" for _ in affected)
            affected_params = tuple(sorted(affected))
            conn.execute(
                f"DELETE FROM task_slots WHERE task_id IN ({placeholders})",
                affected_params,
            )
            conn.executemany(
                "INSERT INTO task_slots(task_id, slot_type, table_id,"
                " upstream_task_id, is_intermediate, ordinal)"
                " VALUES (?,?,?,?,?,?)",
                [
                    (
                        slot.task_id,
                        slot.slot_type,
                        slot.table_id,
                        slot.upstream_task_id,
                        int(slot.is_intermediate),
                        slot.ordinal,
                    )
                    for slot in slots
                    if slot.task_id in affected
                ],
            )
            conn.execute("DELETE FROM task_deps")
            conn.executemany(
                "INSERT INTO task_deps(from_task_id, to_task_id, dep_type)"
                " VALUES (?,?,?)",
                [
                    (dep.from_task_id, dep.to_task_id, dep.dep_type)
                    for dep in task_deps
                ],
            )
            conn.execute(
                f"DELETE FROM table_lineage WHERE task_id IN ({placeholders})",
                affected_params,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO table_lineage(from_table_id, to_table_id,"
                " task_id, source, verification) VALUES (?,?,?,?,?)",
                [
                    (
                        edge.from_table_id,
                        edge.to_table_id,
                        edge.task_id,
                        edge.source,
                        edge.verification,
                    )
                    for edge in table_lineage
                    if edge.task_id in affected
                ],
            )
            conn.execute(
                f"DELETE FROM column_lineage WHERE task_id IN ({placeholders})",
                affected_params,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO column_lineage(from_table_id, from_column,"
                " to_table_id, to_column, task_id, expression, expr_description,"
                " expr_description_source, source, verification)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        edge.from_table_id,
                        edge.from_column,
                        edge.to_table_id,
                        edge.to_column,
                        edge.task_id,
                        edge.expression,
                        edge.expr_description,
                        edge.expr_description_source,
                        edge.source,
                        edge.verification,
                    )
                    for edge in column_lineage
                    if edge.task_id in affected
                ],
            )
            conn.execute(
                f"DELETE FROM unparsed_sql WHERE task_id IN ({placeholders})",
                affected_params,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO unparsed_sql(task_id, source_file, reason)"
                " VALUES (?,?,?)",
                [
                    (row.task_id, row.source_file, row.reason)
                    for row in unparsed
                ],
            )
            conn.execute("DELETE FROM tables")
            conn.execute("DELETE FROM columns")
            conn.executemany(
                "INSERT INTO tables(table_id, datasource, catalog, schema_name, name,"
                " is_intermediate, description, description_source)"
                " VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        table.table_id,
                        table.datasource,
                        table.catalog,
                        table.schema_name,
                        table.name,
                        int(table.is_intermediate),
                        table.description,
                        table.description_source,
                    )
                    for table in tables
                ],
            )
            conn.executemany(
                "INSERT INTO columns(table_id, column_name, data_type, ordinal,"
                " description, description_source, is_canonical)"
                " VALUES (?,?,?,?,?,?,?)",
                [
                    (
                        column.table_id,
                        column.column_name,
                        column.data_type,
                        column.ordinal,
                        column.description,
                        column.description_source,
                        int(column.is_canonical),
                    )
                    for column in columns
                ],
            )
    finally:
        conn.close()
    if fresh_cache:
        write_source_cache(db_path, fresh_cache)
    html_path, md_path = write_reports(config.output_dir)
    warnings = [*sync_warnings]
    return {
        "updated_tasks": sorted(affected),
        "tables": len(tables),
        "columns": len(columns),
        "warnings": warnings,
        "report_html": str(html_path),
        "report_md": str(md_path),
    }
