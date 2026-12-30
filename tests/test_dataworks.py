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

def test_duplicate_task_ids_keep_canonical_richest_schedule(tmp_path):
    node = {"id": "201", "name": "foreach_task", "script": {"language": "spark-sql", "content": ""},
            "inputs": {"nodeOutputs": [{"data": "p.in_out"}]},
            "outputs": {"nodeOutputs": [{"data": "p.out"}]}}
    canonical = _write_schedule(
        tmp_path, "DATAWORKS_PROJECT/业务流程/foreach_task/foreach_task.schedule.json", node
    )
    _write_schedule(
        tmp_path,
        "DATAWORKS_PROJECT/业务流程/foreach_task/null/inner/foreach_task.schedule.json",
        {"id": "201", "name": "foreach_task", "script": {"language": "spark-sql", "content": ""},
         "inputs": {}, "outputs": {}},
    )
    tasks = discover_tasks([tmp_path])
    assert len(tasks) == 1
    assert tasks[0].source_file == str(canonical)
    assert tasks[0].scheduled_outputs == ["p.out"]


def test_falls_back_to_sibling_sql_file_and_skips_void_flow(tmp_path):
    node = {"id": "102", "name": "t2", "script": {"language": "spark-sql", "content": ""}, "inputs": {}, "outputs": {}}
    p = _write_schedule(tmp_path, "DATAWORKS_PROJECT/业务流程/x/t2.schedule.json", node, sql_file="SELECT 1")
    assert discover_tasks([tmp_path])[0].sql == "SELECT 1"
    _write_schedule(tmp_path, "DATAWORKS_PROJECT/作废流程/x/t3.schedule.json", {**node, "id": "103", "name": "t3"})
    assert [t.name for t in discover_tasks([tmp_path])] == ["t2"]
    p.write_text(p.read_text(encoding="utf-8").replace("t2", "t2x"), encoding="utf-8")


def test_schedule_dependencies_are_added_to_scheduled_inputs(tmp_path):
    node = {
        "id": "301",
        "name": "shell_task",
        "script": {"language": "", "content": ""},
        "inputs": {"nodeOutputs": [{"data": "p.in_out"}]},
        "outputs": {"nodeOutputs": [{"data": "p.out"}]},
    }
    p = tmp_path / "DATAWORKS_PROJECT/业务流程/shell_task/shell_task.schedule.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "version": "2.0.0",
                "spec": {
                    "nodes": [node],
                    "dependencies": [
                        {
                            "nodeId": "301",
                            "depends": [
                                {"type": "Normal", "output": "p.dep_out"},
                                {"type": "Normal", "output": "p.in_out"},
                            ],
                        },
                        {
                            "nodeId": "999",
                            "depends": [{"type": "Normal", "output": "p.other_node"}],
                        },
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    tasks = discover_tasks([tmp_path])
    assert len(tasks) == 1
    assert tasks[0].scheduled_inputs == ["p.in_out", "p.dep_out"]
    assert tasks[0].scheduled_outputs == ["p.out"]


def test_ssh_static_variables_respect_if_branches(tmp_path):
    from rockdata.adapters.ssh_sql import extract_sql_from_ssh

    template = """#!/bin/bash
Environment={env}
if [[ "$Environment" == "prod" ]]; then
  TARGET_DB=spark_catalog.dws_pub
elif [[ "$Environment" == "test" ]]; then
  TARGET_DB=spark_catalog.test_pub
else
  TARGET_DB=spark_catalog.fallback
fi
ARRAY_SQL[0]="insert overwrite ${{TARGET_DB}}.ORDERS (id) select id from ods.src;"
"""
    prod_sql = extract_sql_from_ssh(template.format(env="prod"))
    assert "spark_catalog.dws_pub.ORDERS" in prod_sql
    assert "test_pub" not in prod_sql and "fallback" not in prod_sql
    test_sql = extract_sql_from_ssh(template.format(env="test"))
    assert "spark_catalog.test_pub.ORDERS" in test_sql
    assert "dws_pub" not in test_sql and "fallback" not in test_sql
    fallback_sql = extract_sql_from_ssh(template.format(env="other"))
    assert "spark_catalog.fallback.ORDERS" in fallback_sql


def test_ssh_sibling_script_sql_is_extracted_and_variables_substituted(tmp_path):
    node = {
        "id": "401",
        "name": "ssh_task",
        "datasource": {"name": "gateway_ssh", "type": "ssh"},
        "script": {"runtime": {"command": "SSH"}},
        "inputs": {},
        "outputs": {"nodeOutputs": [{"data": "p.out"}]},
    }
    p = _write_schedule(
        tmp_path,
        "DATAWORKS_PROJECT/业务流程/ssh_task/ssh_task.schedule.json",
        node,
    )
    p.with_name("ssh_task.ssh.sh").write_text(
        """#!/bin/bash
# comment with insert overwrite table ignored.fake
TARGET_DB=dws_pub
TARGET_TABLE=DWS_FACT_DAY_ORG_KPI
ARRAY_SQL[0]="set sync_ddl=true;
DROP TABLE IF EXISTS tmp_pub.x;
insert overwrite table ${TARGET_DB}.${TARGET_TABLE} (id, amt)
select id, amt from ods.src;
"
load_sql="submit task foo AS insert into sr_db.sr_tab select * from hive.db.tab"
beeline -u "jdbc:hive2://host:10000/default" -e "
insert overwrite table dws_pub.second_table
select id from ods.other;
"
beeline <<EOF
insert overwrite table dws_pub.heredoc_table
select id from ods.third;
EOF
""",
        encoding="utf-8",
    )
    tasks = discover_tasks([tmp_path])
    assert len(tasks) == 1
    sql = tasks[0].sql
    assert "insert overwrite table dws_pub.DWS_FACT_DAY_ORG_KPI" in sql
    assert "insert overwrite table dws_pub.second_table" in sql
    assert "insert overwrite table dws_pub.heredoc_table" in sql
    assert "submit task" not in sql
    assert "insert overwrite table ignored.fake" not in sql

    from rockdata.config import ProjectDefaults
    from rockdata.sqlparser import parse_task_sql

    parsed = parse_task_sql(
        sql, ProjectDefaults("spark_catalog", "spark_catalog", "default")
    )
    outputs = {str(t) for t in parsed.output_tables}
    assert outputs == {
        "spark_catalog.spark_catalog.dws_pub.dws_fact_day_org_kpi",
        "spark_catalog.spark_catalog.dws_pub.second_table",
        "spark_catalog.spark_catalog.dws_pub.heredoc_table",
    }
    sources = {str(t) for t in parsed.source_tables}
    assert {
        "spark_catalog.spark_catalog.ods.src",
        "spark_catalog.spark_catalog.ods.other",
        "spark_catalog.spark_catalog.ods.third",
    } <= sources
