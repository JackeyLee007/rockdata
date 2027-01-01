"""Tests for DataWorks task definition sync (task sync + synced-tasks merge)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from rockdata.task_sync import (
    SyncTaskError,
    lightweight_update_tasks,
    load_synced_task_records,
    synced_tasks_dir,
    sync_task_definition,
)


def _write_schedule(path: Path, tid: str, name: str, sql: str, *, inputs=None, outputs=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    node = {
        "id": tid,
        "name": name,
        "description": f"local desc {tid}",
        "owner": "u-local",
        "script": {
            "id": f"50{tid[-1:]}",
            "language": "spark-sql",
            "path": f"业务流程/FLOW/{name}",
            "content": sql,
        },
        "trigger": {"cron": "0 10 0 * * ?"},
        "metadata": {"projectId": "100", "project": {"projectIdentifier": "proj_x"}},
        "inputs": {"nodeOutputs": [{"data": x} for x in (inputs or [])]},
        "outputs": {"nodeOutputs": [{"data": x} for x in (outputs or [f"p.{name}_out"])]},
        "datasource": {"metadata": {"calcEngineName": "spark_catalog"}},
    }
    doc = {"version": "2.0.0", "kind": "Node", "spec": {"nodes": [node], "dependencies": [
        {"nodeId": tid, "depends": []}
    ]}}
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _make_task_project(tmp_path: Path):
    src = tmp_path / "dw" / "DataStudio" / "PROJ" / "业务流程" / "FLOW"
    _write_schedule(
        src / "t1" / "t1.schedule.json", "t1", "t1",
        "INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM ods.src",
    )
    _write_schedule(
        src / "t2" / "t2.schedule.json", "t2", "t2",
        "INSERT OVERWRITE TABLE dws.a2 SELECT amt FROM dws.a1",
        inputs=["p.t1_out"],
    )
    _write_schedule(
        src / "t3" / "t3.schedule.json", "t3", "t3",
        "INSERT OVERWRITE TABLE dws.a3 SELECT amt FROM dws.a2",
        inputs=["p.t2_out"],
    )
    _write_schedule(
        src / "t4" / "t4.schedule.json", "t4", "t4",
        "INSERT OVERWRITE TABLE dws.a4 SELECT amt FROM ods.src",
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE ods.src (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.b (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a1 (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a2 (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a3 (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a4 (id BIGINT, amt DECIMAL(18,2));",
        encoding="utf-8",
    )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "  dataworks_project_id: 100\n"
        "  default_datasource: dlf\n"
        "  default_catalog: ts_bigdata_dlf\n"
        "  default_schema: dws\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "  metadata_files: [meta.sql]\n"
        "output_dir: out\n"
        "logging:\n"
        "  console: false\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


def _spec_payload(tid: str, *, name=None, sql=None, description=None, owner=None,
                  cron=None, path=None, script_id=None, project_id="100",
                  inputs=None, outputs=None, project_identifier="proj_api",
                  task_self_id=None):
    node = {
        "id": tid,
        "name": name if name is not None else tid,
        "description": description if description is not None else f"api desc {tid}",
        "owner": owner if owner is not None else "u-api",
        "datasource": {"metadata": {"calcEngineName": "spark_catalog"}},
        "script": {
            "id": script_id if script_id is not None else f"90{tid[-1:]}",
            "language": "spark-sql",
            "path": path or f"api/FLOW/{tid}",
            "content": sql if sql is not None else f"INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM ods.src",
        },
        "trigger": {"cron": cron or "0 0 1 * * ?"},
        "metadata": {
            "projectId": project_id,
            "project": {"projectIdentifier": project_identifier},
        },
        "inputs": {"nodeOutputs": [{"data": x} for x in (inputs or [])]},
        "outputs": {"nodeOutputs": [{"data": x} for x in (outputs or [f"api.{tid}_out"])]},
    }
    spec = {"version": "2.0.0", "kind": "Node", "spec": {"nodes": [node]}}
    node_payload = {"Id": tid, "ProjectId": project_id, "Spec": json.dumps(spec, ensure_ascii=False)}
    if task_self_id:
        node_payload["TaskId"] = task_self_id
    return {"Node": node_payload}


class FakeDataWorks:
    def __init__(self, nodes=None, files=None, tasks=None):
        self.nodes = nodes or {}
        self.files = files or {}
        self.tasks = tasks or {}
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if "get-task" in args:
            tid = args[args.index("--id") + 1]
            if tid not in self.tasks:
                raise RuntimeError(f"get-task failed for {tid}")
            return self.tasks[tid]
        if "list-nodes" in args:
            page = int(args[args.index("--page-number") + 1]) if "--page-number" in args else 1
            nodes = self.list_nodes if page == 1 else []
            return {"PagingInfo": {"Nodes": nodes, "TotalCount": len(nodes)}}
        if "get-node" in args:
            tid = args[args.index("--id") + 1]
            if tid not in self.nodes:
                raise RuntimeError(f"get-node failed for {tid}")
            return self.nodes[tid]
        if "get-file" in args:
            tid = args[args.index("--node-id") + 1]
            if tid not in self.files:
                raise RuntimeError(f"get-file failed for {tid}")
            return self.files[tid]
        raise AssertionError(f"unexpected args {args}")


def _default_nodes():
    return {
        "t1": _spec_payload(
            "t1",
            sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.b",
            inputs=["p.up_out"],
        ),
        "t2": _spec_payload(
            "t2",
            sql="INSERT OVERWRITE TABLE dws.a2 SELECT amt FROM dws.a1",
            inputs=["p.t1_out"],
        ),
        "t3": _spec_payload(
            "t3",
            sql="INSERT OVERWRITE TABLE dws.a3 SELECT amt FROM dws.a2",
            inputs=["p.t2_out"],
        ),
    }


def test_sync_recurses_downstream_and_writes_synced_files(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    fake = FakeDataWorks(_default_nodes())
    result = sync_task_definition(cfg, "t1", workers=1, runner=fake)
    assert result["root_task_id"] == "t1"
    assert result["project_id"] == "100"
    assert result["fetched"] == 3  # t1 -> t2 -> t3, t4 untouched
    assert [e["task_id"] for e in result["tasks"]] == ["t1", "t2", "t3"]
    assert result["written"] == 3
    assert result["new_task_ids"] == []
    calls = [c[c.index("--id") + 1] for c in fake.calls if "get-node" in c]
    assert set(calls) == {"t1", "t2", "t3"}
    for tid in ("t1", "t2", "t3"):
        path = synced_tasks_dir(cfg.output_dir) / f"{tid}.json"
        assert path.is_file()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["task_id"] == tid
        assert payload["task"]["description"] == f"api desc {tid}"
        assert payload["task"]["owner"] == "u-api"
        assert payload["task"]["cron"] == "0 0 1 * * ?"
        assert payload["task"]["project_id"] == "100"
        assert payload["task"]["script_id"] == f"90{tid[-1:]}"
        assert payload["definition"]["version"] == "2.0.0"
    # t1 SQL changed; inputs changed from local p.t1_out to p.up_out
    entry = next(e for e in result["tasks"] if e["task_id"] == "t1")
    assert entry["status"] == "changed"
    assert entry["changes"]["sql_changed"] is True
    assert entry["changes"]["scheduled_inputs_changed"] is True

    # Second sync with identical API data: no changes, no rewrite.
    fake2 = FakeDataWorks(_default_nodes())
    again = sync_task_definition(cfg, "t1", workers=1, runner=fake2)
    assert again["written"] == 0
    assert all(e["status"] == "unchanged" for e in again["tasks"])


def test_sync_down_limit_and_arbitrary_root_with_project_id(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    fake = FakeDataWorks(_default_nodes())
    result = sync_task_definition(cfg, "t1", down=1, workers=1, runner=fake)
    assert [e["task_id"] for e in result["tasks"]] == ["t1", "t2"]

    fake0 = FakeDataWorks(_default_nodes())
    self_only = sync_task_definition(cfg, "t1", down=0, workers=1, runner=fake0)
    assert [e["task_id"] for e in self_only["tasks"]] == ["t1"]

    # Arbitrary root node id works with the configured project id (default).
    fake_unknown = FakeDataWorks({"new900": _spec_payload("new900")})
    created = sync_task_definition(cfg, "new900", workers=1, runner=fake_unknown)
    assert created["new_task_ids"] == ["new900"]
    assert created["written"] == 1
    assert created["tasks"][0]["changes"]["is_new_task"] is True
    call = next(c for c in fake_unknown.calls if "get-node" in c)
    assert call[call.index("--project-id") + 1] == "100"

    # --project-id overrides the configured default.
    fake_override = FakeDataWorks({"new901": _spec_payload("new901")})
    sync_task_definition(
        cfg, "new901", project_id="200", workers=1, runner=fake_override
    )
    call2 = next(c for c in fake_override.calls if "get-node" in c)
    assert call2[call2.index("--project-id") + 1] == "200"


def test_sync_unknown_referenced_node_ids_auto_fetched(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    nodes = _default_nodes()
    nodes["t1"] = _spec_payload(
        "t1",
        sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.b",
        inputs=["9999", "non_numeric_output"],
    )
    nodes["9999"] = _spec_payload("9999", sql="SELECT 1", outputs=["p.9999_out"])
    fake = FakeDataWorks(nodes)
    result = sync_task_definition(cfg, "t1", down=0, workers=1, runner=fake)
    assert [e["task_id"] for e in result["tasks"]] == ["t1", "9999"]
    assert result["unknown_task_ids"] == ["9999"]
    assert result["new_task_ids"] == ["9999"]
    entry = result["tasks"][1]
    assert entry["unknown_ref"] is True
    assert entry["status"] == "new"

    # Unknown node fetch failure becomes warning, not fatal.
    fail_nodes = {"t1": nodes["t1"]}  # no 9999
    fake_fail = FakeDataWorks(fail_nodes)
    result2 = sync_task_definition(cfg, "t1", down=0, workers=1, runner=fake_fail)
    assert any("9999" in w for w in result2["warnings"])
    assert result2["unknown_task_ids"] == []


def test_sync_get_file_supplement_when_spec_lacks_content(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    minimal = _spec_payload("t1", sql="", name="", script_id="")
    minimal["Node"]["Spec"] = json.dumps(
        {
            "spec": {
                "nodes": [
                    {
                        "id": "t1",
                        "metadata": {"projectId": "100"},
                    }
                ]
            }
        }
    )
    file_payload = {
        "Data": {
            "File": {
                "FileId": 777,
                "FileName": "t1_file",
                "Content": "INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.b",
                "FileDescription": "file desc",
                "Owner": "u-file",
            },
            "NodeConfiguration": {
                "CronExpress": "0 5 0 * * ?",
                "InputList": [{"Input": "p.up_out"}],
                "OutputList": [{"Output": "p.file_out"}],
            },
        }
    }
    fake = FakeDataWorks({"t1": minimal}, {"t1": file_payload})
    result = sync_task_definition(cfg, "t1", down=0, workers=1, runner=fake)
    assert any("get-file" in c for c in fake.calls)
    payload = json.loads(
        (synced_tasks_dir(cfg.output_dir) / "t1.json").read_text(encoding="utf-8")
    )
    task = payload["task"]
    assert task["sql"] == file_payload["Data"]["File"]["Content"]
    assert task["name"] == "t1_file"
    assert task["description"] == "file desc"
    assert task["owner"] == "u-file"
    assert task["cron"] == "0 5 0 * * ?"
    assert task["script_id"] == "777"
    assert task["scheduled_inputs"] == ["p.up_out"]
    assert task["scheduled_outputs"] == ["p.file_out"]
    assert result["written"] == 1


def test_sync_project_id_override_without_local_project_metadata(tmp_path):
    cfg = _make_task_project(tmp_path)
    schedule = next((tmp_path / "dw").rglob("t1.schedule.json"))
    doc = json.loads(schedule.read_text(encoding="utf-8"))
    doc["spec"]["nodes"][0]["metadata"].pop("projectId", None)
    doc["spec"]["nodes"][0]["metadata"].pop("project", None)
    schedule.write_text(json.dumps(doc), encoding="utf-8")
    build(cfg)
    fake = FakeDataWorks({"t1": _spec_payload("t1")})
    defaulted = sync_task_definition(cfg, "t1", down=0, workers=1, runner=fake)
    assert defaulted["project_id"] == "100"  # config dataworks_project_id
    ok = sync_task_definition(
        cfg, "t1", down=0, workers=1, project_id="321", runner=fake
    )
    assert ok["project_id"] == "321"


def test_sync_max_tasks_and_dry_run(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    fake = FakeDataWorks(_default_nodes())
    dry = sync_task_definition(cfg, "t1", workers=1, dry_run=True, runner=fake)
    assert dry["fetched"] == 3
    assert dry["written"] == 0
    assert all(e["file_changed"] for e in dry["tasks"])
    assert not synced_tasks_dir(cfg.output_dir).exists()

    fake2 = FakeDataWorks(_default_nodes())
    limited = sync_task_definition(
        cfg, "t1", max_tasks=2, workers=1, runner=fake2
    )
    assert limited["fetched"] == 2
    assert any("--max-tasks" in w for w in limited["warnings"])


def test_build_merges_synced_tasks_only_reparses_changed(tmp_path):
    cfg = _make_task_project(tmp_path)
    first = build(cfg)
    assert first.tasks == 4
    synced = sync_task_definition(
        cfg, "t1", down=1, workers=1, runner=FakeDataWorks(_default_nodes())
    )
    assert synced["written"] == 2
    second = build(cfg)
    assert second.tasks == 4
    assert second.tasks_parsed == 2  # t1 and t2 only
    assert second.tasks_reused == 2
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.row_factory = sqlite3.Row
    t1 = conn.execute("SELECT * FROM tasks WHERE task_id='t1'").fetchone()
    assert "dws.b" in t1["sql"]
    assert t1["description"] == "api desc t1"
    assert t1["owner"] == "u-api"
    assert t1["cron"] == "0 0 1 * * ?"
    assert t1["script_id"] == "901"
    assert t1["project_id"] == "100"
    # SQL change is reflected in lineage.
    lineage = conn.execute(
        "SELECT from_table_id, to_table_id FROM table_lineage WHERE task_id='t1'"
    ).fetchall()
    assert any(row["from_table_id"].endswith("dws.b") for row in lineage)
    assert conn.execute(
        "SELECT COUNT(*) FROM v_tasks WHERE task_id='t1' AND description='api desc t1'"
    ).fetchone()[0] == 1
    conn.close()

    # New unknown task from sync is added by build.
    nodes = _default_nodes()
    nodes["t1"] = _spec_payload(
        "t1", sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.b",
        inputs=["9999"],
    )
    nodes["9999"] = _spec_payload("9999", sql="SELECT 1", outputs=["p.9999_out"])
    sync_task_definition(cfg, "t1", down=0, workers=1, runner=FakeDataWorks(nodes))
    third = build(cfg)
    assert third.tasks == 5
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute("SELECT COUNT(*) FROM tasks WHERE task_id='9999'").fetchone()[0] == 1
    conn.close()


def test_lightweight_update_only_affected_tasks_and_report(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    old_search = conn.execute(
        "SELECT body FROM search_index WHERE kind='task' AND key='t1'"
    ).fetchone()
    conn.close()
    synced = sync_task_definition(
        cfg, "t1", down=1, workers=1, runner=FakeDataWorks(_default_nodes())
    )
    result = lightweight_update_tasks(cfg, synced["written_task_ids"])
    assert result["updated_tasks"] == ["t1", "t2"]
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.row_factory = sqlite3.Row
    t1 = conn.execute("SELECT * FROM tasks WHERE task_id='t1'").fetchone()
    assert "dws.b" in t1["sql"]
    assert t1["description"] == "api desc t1"
    t2 = conn.execute("SELECT * FROM tasks WHERE task_id='t2'").fetchone()
    assert t2["description"] == "api desc t2"
    lineage = conn.execute(
        "SELECT from_table_id FROM table_lineage WHERE task_id='t1'"
    ).fetchall()
    assert any(row["from_table_id"].endswith("dws.b") for row in lineage)
    # search_index (and other derived layers) stay untouched until full build.
    new_search = conn.execute(
        "SELECT body FROM search_index WHERE kind='task' AND key='t1'"
    ).fetchone()
    assert new_search[0] == old_search[0]
    conn.close()
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    start = html.index("window.ROCKDATA")
    start = html.index("=", start) + 1
    data, _ = json.JSONDecoder().raw_decode(html[start:].lstrip())
    t1_report = next(t for t in data["tasks"] if t["task_id"] == "t1")
    assert t1_report["description"] == "api desc t1"
    assert "dws.b" in t1_report["sql"]

    # Subsequent full build can reuse the lightweight-updated parse cache.
    rebuilt = build(cfg)
    assert rebuilt.tasks_parsed == 0
    assert rebuilt.tasks_reused == 4


def test_sync_task_cli_default_build_and_dry_run(tmp_path, monkeypatch):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    fake = FakeDataWorks(_default_nodes())
    monkeypatch.setattr("rockdata.task_sync._run_aliyun", lambda args, runner=None: fake(args))
    runner = CliRunner()

    dry = runner.invoke(
        main,
        ["task", "sync", "t1", "--down", "1", "--workers", "1", "--dry-run", "--json"],
    )
    assert dry.exit_code == 0, dry.output
    payload = json.loads(dry.output)
    assert payload["dry_run"] is True and payload["written"] == 0
    assert not synced_tasks_dir(cfg.output_dir).exists()

    done = runner.invoke(
        main,
        ["task", "sync", "t1", "--down", "1", "--workers", "1", "--json"],
    )
    assert done.exit_code == 0, done.output
    payload = json.loads(done.output)
    assert payload["written"] == 2
    assert payload["built"] is True
    assert payload["build"]["tasks_parsed"] == 2
    assert payload["build"]["tasks_reused"] == 2

    no_build = runner.invoke(
        main,
        ["task", "sync", "t1", "--down", "0", "--workers", "1", "--no-build", "--json"],
    )
    # t1 unchanged now (same API data), so nothing written and no build triggered.
    assert no_build.exit_code == 0, no_build.output
    nb = json.loads(no_build.output)
    assert nb["written"] == 0

    # Fresh API change with --no-build runs the lightweight updater.
    fake.nodes["t1"] = _spec_payload(
        "t1",
        sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.b",
        description="changed by api",
    )
    light = runner.invoke(
        main,
        ["task", "sync", "t1", "--down", "0", "--workers", "1", "--no-build", "--json"],
    )
    assert light.exit_code == 0, light.output
    lp = json.loads(light.output)
    assert lp["written"] == 1
    assert lp["built"] is False
    assert lp["lightweight_updated"] is True
    assert lp["report_updated"] is True
    assert lp["lightweight"]["updated_tasks"] == ["t1"]


def test_synced_task_corrupt_file_records_build_warning(tmp_path):
    cfg = _make_task_project(tmp_path)
    sync_dir = synced_tasks_dir(cfg.output_dir)
    sync_dir.mkdir(parents=True, exist_ok=True)
    (sync_dir / "broken.json").write_text("{not json", encoding="utf-8")
    result = build(cfg)
    assert any("broken.json" in w for w in result.warnings)


def test_report_task_sync_button_and_fields(tmp_path):
    import shutil
    import subprocess

    import pytest

    from tests.test_report import _extract_rockdata, _inline_script
    from tests.test_report_sync import _run_sync_harness

    cfg = _make_task_project(tmp_path)
    build(cfg)
    sync_task_definition(cfg, "t1", down=0, workers=1, runner=FakeDataWorks(_default_nodes()))
    result = build(cfg)
    assert result.tasks == 4
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    t1 = next(t for t in data["tasks"] if t["task_id"] == "t1")
    assert t1["description"] == "api desc t1"
    assert t1["owner"] == "u-api"
    assert t1["cron"] == "0 0 1 * * ?"
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for DOM smoke test")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    harness = Path(__file__).with_name("report_sync_harness.js")
    proc = subprocess.run(
        [
            node,
            str(harness),
            str(script),
            "task",
            "t1",
            "t1",
            data["config_path"],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "TASK SYNC REPORT OK" in proc.stdout


def test_legacy_db_tasks_schema_migrates_new_columns(tmp_path):
    from rockdata.store import init_db

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE tasks(task_id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT,"
        " path TEXT, datasource TEXT, language TEXT, sql TEXT, scheduled_inputs TEXT,"
        " scheduled_outputs TEXT, source_file TEXT, source_hash TEXT);"
    )
    conn.commit()
    conn.close()
    conn = init_db(db)
    try:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
    finally:
        conn.close()
    for name in ("description", "owner", "cron", "script_id", "project_id", "definition_json"):
        assert name in columns


def _make_numeric_project(tmp_path: Path):
    from rockdata.config import load_config
    src = tmp_path / "dw" / "DataStudio" / "PROJ" / "业务流程" / "FLOW"
    _write_schedule(
        src / "n1" / "n1.schedule.json",
        "500001",
        "n1",
        "INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM ods.src",
    )
    _write_schedule(
        src / "n2" / "n2.schedule.json",
        "500002",
        "n2",
        "INSERT OVERWRITE TABLE dws.a2 SELECT amt FROM dws.a1",
        inputs=["p.n1_out"],
    )
    _write_schedule(
        src / "n3" / "n3.schedule.json",
        "500003",
        "n3",
        "INSERT OVERWRITE TABLE dws.a3 SELECT amt FROM dws.a2",
        inputs=["p.n2_out"],
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE ods.src (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a1 (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a2 (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.a3 (id BIGINT, amt DECIMAL(18,2));",
        encoding="utf-8",
    )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "  default_datasource: dlf\n"
        "  default_catalog: ts_bigdata_dlf\n"
        "  default_schema: dws\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "  metadata_files: [meta.sql]\n"
        "output_dir: out\n"
        "logging:\n"
        "  console: false\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


def _task_response(self_id: str, node_id: str, *, sql: str, name: str = "n1",
                   description="task desc", owner="u-task", cron="00 19 00 * * ?",
                   project_id="206597", inputs=None, outputs=None):
    return {
        "Task": {
            "Id": int(self_id),
            "Name": name,
            "Description": description,
            "Owner": owner,
            "ProjectId": int(project_id),
            "Trigger": {"Cron": cron},
            "Script": {"Content": sql},
            "Dependencies": [
                {"UpstreamOutput": x, "Type": "Normal"} for x in (inputs or [])
            ],
            "Outputs": {
                "TaskOutputs": [
                    {"Output": x}
                    for x in (outputs or [node_id, f"p.{name}_out"])
                ]
            },
            "Type": "SSH",
        }
    }


def test_sync_2_prefixed_id_uses_get_task_and_resolves_node_id(tmp_path):
    cfg = _make_numeric_project(tmp_path)
    build(cfg)
    tasks = {
        "210002025006": _task_response(
            "210002025006",
            "500001",
            sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM ods.src",
            inputs=["p.up_out"],
        ),
        # downstream get-node for node id 500002
    }
    nodes = {
        "500002": _spec_payload(
            "500002",
            sql="INSERT OVERWRITE TABLE dws.a2 SELECT amt FROM dws.a1",
            inputs=["p.n1_out"],
        )
    }
    fake = FakeDataWorks(nodes=nodes, tasks=tasks)
    result = sync_task_definition(cfg, "210002025006", down=1, workers=1, runner=fake)
    assert result["requested_id"] == "210002025006"
    assert result["root_task_id"] == "500001"
    assert result["self_task_id"] == "210002025006"
    assert result["project_id"] == "206597"  # config default
    assert [e["task_id"] for e in result["tasks"]] == ["500001", "500002"]
    assert any("get-task" in c for c in fake.calls)
    assert any(
        "get-node" in c and c[c.index("--id") + 1] == "500002" for c in fake.calls
    )
    assert not any("list-nodes" in c for c in fake.calls)
    assert not any(
        "get-node" in c and c[c.index("--id") + 1] == "210002025006" for c in fake.calls
    )
    payload = json.loads(
        (synced_tasks_dir(cfg.output_dir) / "500001.json").read_text(encoding="utf-8")
    )
    assert payload["source"] == "dataworks-get-task"
    assert payload["task"]["self_task_id"] == "210002025006"
    assert payload["task"]["sql"] == "INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM ods.src"
    assert payload["task"]["scheduled_inputs"] == ["p.up_out"]
    assert payload["task"]["scheduled_outputs"] == ["500001", "p.n1_out"]
    assert payload["task"]["description"] == "task desc"
    assert payload["task"]["cron"] == "00 19 00 * * ?"

    rebuilt = build(cfg)
    assert rebuilt.tasks == 3
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM tasks WHERE task_id='500001'"
    ).fetchone()
    assert row["self_task_id"] == "210002025006"
    assert row["description"] == "task desc"
    assert row["owner"] == "u-task"
    assert row["cron"] == "00 19 00 * * ?"
    assert row["project_id"] == "206597"
    conn.close()

    # Sync by 5-prefixed node id uses get-node (not get-task).
    nodes2 = dict(nodes)
    nodes2["500001"] = _spec_payload(
        "500001",
        sql="INSERT OVERWRITE TABLE dws.a1 SELECT amt FROM dws.a2",
        task_self_id="210002025006",
    )
    fake2 = FakeDataWorks(nodes=nodes2, tasks={})
    by_node = sync_task_definition(cfg, "500001", down=0, workers=1, runner=fake2)
    assert by_node["root_task_id"] == "500001"
    assert by_node["self_task_id"] == "210002025006"
    assert any("get-node" in c for c in fake2.calls)
    assert not any("get-task" in c for c in fake2.calls)
    assert not any("list-nodes" in c for c in fake2.calls)


def test_dataworks_project_id_config_default_and_override(tmp_path):
    cfg = _make_numeric_project(tmp_path)
    assert cfg.dataworks_project_id == "206597"
    build(cfg)
    fake = FakeDataWorks(
        nodes={"500001": _spec_payload("500001", project_id="206597")},
    )
    sync_task_definition(cfg, "500001", down=0, workers=1, runner=fake)
    get_node_call = next(c for c in fake.calls if "get-node" in c)
    assert get_node_call[get_node_call.index("--project-id") + 1] == "206597"

    (tmp_path / "custom.yaml").write_text(
        (tmp_path / "rockdata.config.yaml").read_text(encoding="utf-8").replace(
            "project:\n", "project:\n  dataworks_project_id: 888\n", 1
        ),
        encoding="utf-8",
    )
    custom = load_config(tmp_path / "custom.yaml")
    assert custom.dataworks_project_id == "888"
    fake2 = FakeDataWorks(nodes={"500001": _spec_payload("500001")})
    sync_task_definition(custom, "500001", down=0, workers=1, runner=fake2)
    call2 = next(c for c in fake2.calls if "get-node" in c)
    assert call2[call2.index("--project-id") + 1] == "888"


def test_get_task_without_numeric_node_output_is_error(tmp_path):
    cfg = _make_numeric_project(tmp_path)
    build(cfg)
    bad = _task_response(
        "210002025006", "500001",
        sql="SELECT 1",
        outputs=["ts_bigdata_prd.some_table"],
    )
    fake = FakeDataWorks(tasks={"210002025006": bad})
    with pytest.raises(SyncTaskError, match="cannot determine node id"):
        sync_task_definition(cfg, "210002025006", down=0, workers=1, runner=fake)


def test_task_show_and_report_expose_self_task_id(tmp_path):
    cfg = _make_task_project(tmp_path)
    build(cfg)
    nodes = _default_nodes()
    nodes["t1"] = _spec_payload("t1", task_self_id="210002025006")
    sync_task_definition(
        cfg, "t1", down=0, workers=1,
        runner=FakeDataWorks(nodes),
    )
    build(cfg)
    from rockdata.query import show_task

    shown = show_task(cfg.output_dir, "t1")
    assert shown["task"]["self_task_id"] == "210002025006"
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    start = html.index("window.ROCKDATA")
    start = html.index("=", start) + 1
    data, _ = json.JSONDecoder().raw_decode(html[start:].lstrip())
    t1 = next(t for t in data["tasks"] if t["task_id"] == "t1")
    assert t1["self_task_id"] == "210002025006"
