import json, hashlib
from rockdata.adapters.dataworks import discover_tasks

def _write_schedule(root, rel, node, sql_file=None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"version": "2.0.0", "spec": {"nodes": [node]}}, ensure_ascii=False), encoding="utf-8")
    if sql_file is not None:
        p.with_name(p.name.replace(".schedule.json", ".sql")).write_text(sql_file, encoding="utf-8")
    return p

def test_discovers_task_content_and_artifacts(tmp_path):
    node = {"id": "101", "name": "t1", "datasource": {"name": "ds", "metadata": {"calcEngineName": "emr_ds"}},
            "script": {"language": "spark-sql", "content": "INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b"},
            "inputs": {"nodeOutputs": [{"data": "p.up_out"}]},
            "outputs": {"nodeOutputs": [{"data": "p.t1_out"}]}}
    p = _write_schedule(tmp_path, "DATAWORKS_PROJECT/业务流程/x/t1.schedule.json", node)
    tasks = discover_tasks([tmp_path])
    assert len(tasks) == 1
    t = tasks[0]
    assert t.task_id == "101" and t.name == "t1" and t.datasource == "emr_ds"
    assert t.scheduled_inputs == ["p.up_out"] and t.scheduled_outputs == ["p.t1_out"]
    assert t.source_hash == hashlib.sha256((p.read_text(encoding="utf-8") + "\n" + t.sql).encode()).hexdigest()

def test_falls_back_to_sibling_sql_file_and_skips_void_flow(tmp_path):
    node = {"id": "102", "name": "t2", "script": {"language": "spark-sql", "content": ""}, "inputs": {}, "outputs": {}}
    p = _write_schedule(tmp_path, "DATAWORKS_PROJECT/业务流程/x/t2.schedule.json", node, sql_file="SELECT 1")
    assert discover_tasks([tmp_path])[0].sql == "SELECT 1"
    _write_schedule(tmp_path, "DATAWORKS_PROJECT/作废流程/x/t3.schedule.json", {**node, "id": "103", "name": "t3"})
    assert [t.name for t in discover_tasks([tmp_path])] == ["t2"]
    p.write_text(p.read_text(encoding="utf-8").replace("t2", "t2x"), encoding="utf-8")
