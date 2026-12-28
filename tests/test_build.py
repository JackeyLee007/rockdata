import json
import sqlite3

from rockdata.build import build
from rockdata.config import load_config


def _make_project(tmp_path):
    src = tmp_path / "dw"

    def task(tid, name, sql, outs, ins):
        p = src / f"{name}.schedule.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "spec": {
                        "nodes": [
                            {
                                "id": tid,
                                "name": name,
                                "script": {"language": "spark-sql", "content": sql},
                                "inputs": {"nodeOutputs": [{"data": x} for x in ins]},
                                "outputs": {"nodeOutputs": [{"data": x} for x in outs]},
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

    task("t1", "a", "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b", ["p.a_out"], [])
    task(
        "t2",
        "c",
        "INSERT OVERWRITE TABLE dws.c SELECT id, SUM(amt) AS total FROM dwd.a GROUP BY id",
        ["p.c_out"],
        ["p.a_out"],
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE dwd.a (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.c (id BIGINT, total DECIMAL(18,2))",
        encoding="utf-8",
    )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "  metadata_files: [meta.sql]\n"
        "output_dir: out\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


def test_build_slots_deps_and_incremental(tmp_path):
    cfg = _make_project(tmp_path)
    r = build(cfg)
    assert (r.tasks, r.tasks_parsed, r.tasks_reused) == (2, 2, 0)
    db = cfg.output_dir / "rockdata.db"
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    deps = c.execute("select * from task_deps").fetchall()
    assert len(deps) == 1 and (
        deps[0]["from_task_id"],
        deps[0]["to_task_id"],
        deps[0]["dep_type"],
    ) == ("t1", "t2", "both")
    slot = c.execute(
        "select * from task_slots where task_id='t2' and slot_type='input'"
    ).fetchone()
    assert slot["table_id"] == "spark_catalog.spark_catalog.dwd.a" and slot[
        "upstream_task_id"
    ] == "t1"
    assert c.execute("select count(*) from tasks").fetchone()[0] == 2
    assert build(cfg).tasks_reused == 2
    (tmp_path / "noop").write_text("x")
    r2 = build(cfg)
    assert r2.tasks_reused == 2 and r2.tasks_parsed == 0
    # modify one task
    p = tmp_path / "dw" / "a.schedule.json"
    p.write_text(p.read_text(encoding="utf-8").replace("ods.b", "ods.b2"), encoding="utf-8")
    r3 = build(cfg)
    assert (r3.tasks_parsed, r3.tasks_reused) == (1, 1)
    assert build(cfg, force=True).tasks_reused == 0


def test_intermediate_not_slot_and_unparsed_task_survives(tmp_path):
    cfg = _make_project(tmp_path)
    p = tmp_path / "dw" / "a.schedule.json"
    p.write_text(
        p.read_text(encoding="utf-8").replace(
            "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
            "INSERT OVERWRITE TABLE tmp_work SELECT id FROM ods.b;"
            " INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
        ),
        encoding="utf-8",
    )
    r = build(cfg)
    c = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert c.execute(
        "select count(*) from task_slots where table_id like '%tmp_work'"
    ).fetchone()[0] == 0
    assert (
        c.execute("select is_intermediate from tables where name='tmp_work'").fetchone()[0]
        == 1
    )
    assert (
        c.execute(
            "select count(*) from table_lineage where to_table_id like '%tmp_work'"
        ).fetchone()[0]
        == 1
    )
    p.write_text(
        p.read_text(encoding="utf-8")
        .replace("INSERT OVERWRITE TABLE tmp_work SELECT id FROM ods.b; ", "")
        .replace("INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b", "BROKEN SQL"),
        encoding="utf-8",
    )
    r2 = build(cfg, force=True)
    assert r2.unparsed == 1 and r2.tasks == 2
