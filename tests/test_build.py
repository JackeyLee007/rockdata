import json
import sqlite3
from dataclasses import replace

from rockdata.build import build
from rockdata.config import ProjectDefaults, load_config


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


def test_duplicate_schedule_ids_do_not_break_snapshot(tmp_path):
    cfg = _make_project(tmp_path)
    duplicate = tmp_path / "dw" / "nested" / "null" / "a" / "a.schedule.json"
    duplicate.parent.mkdir(parents=True)
    duplicate.write_text(
        json.dumps(
            {
                "spec": {
                    "nodes": [
                        {
                            "id": "t1",
                            "name": "a",
                            "script": {
                                "language": "spark-sql",
                                "content": "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
                            },
                            "inputs": {},
                            "outputs": {},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    result = build(cfg)

    assert result.tasks == 2
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
    assert conn.execute(
        "SELECT scheduled_outputs FROM tasks WHERE task_id='t1'"
    ).fetchone()[0] == '["p.a_out"]'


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
    build(cfg)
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


def test_multi_insert_preserves_distinct_expressions_without_duplicates(tmp_path):
    cfg = _make_project(tmp_path)
    path = tmp_path / "dw" / "a.schedule.json"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
            "INSERT INTO dwd.a SELECT amt AS amt FROM ods.b;"
            " INSERT INTO dwd.a SELECT amt * 2 AS amt FROM ods.b;"
            " INSERT INTO dwd.a SELECT amt AS amt FROM ods.b",
        ),
        encoding="utf-8",
    )

    build(cfg)
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    rows = conn.execute(
        "SELECT expression FROM column_lineage"
        " WHERE task_id='t1' AND from_column='amt' AND to_column='amt'"
    ).fetchall()
    assert len(rows) == 1
    expressions = rows[0][0].split(";\n")
    assert len(expressions) == 2
    assert any(expr.endswith("* 2") for expr in expressions)
    assert any(not expr.endswith("* 2") for expr in expressions)


def test_metadata_change_invalidates_incremental_parse_cache(tmp_path):
    cfg = _make_project(tmp_path)
    path = tmp_path / "dw" / "a.schedule.json"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
            "CREATE TABLE dwd.a AS SELECT * FROM ods.b",
        ),
        encoding="utf-8",
    )
    meta = tmp_path / "meta.sql"
    meta.write_text(
        "CREATE TABLE ods.b (id BIGINT);"
        + meta.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    build(cfg)
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute(
        "SELECT COUNT(*) FROM column_lineage WHERE task_id='t1' AND to_column='amt'"
    ).fetchone()[0] == 0
    conn.close()

    meta.write_text(
        meta.read_text(encoding="utf-8").replace(
            "CREATE TABLE ods.b (id BIGINT)",
            "CREATE TABLE ods.b (id BIGINT, amt DECIMAL(18,2))",
        ),
        encoding="utf-8",
    )
    result = build(cfg)
    # Only t1 references ods.b; t2 keeps its cached parse.
    assert result.tasks_parsed == 1 and result.tasks_reused == 1
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute(
        "SELECT COUNT(*) FROM column_lineage WHERE task_id='t1' AND to_column='amt'"
    ).fetchone()[0] == 1


def test_schema_change_reparses_only_referencing_tasks(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    meta = tmp_path / "meta.sql"
    # An unreferenced table added to metadata invalidates no task.
    meta.write_text(
        "CREATE TABLE ods.unused (id BIGINT);"
        + meta.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    assert build(cfg).tasks_reused == 2

    # Changing a schema referenced only by t1 re-parses only t1.
    meta.write_text(
        meta.read_text(encoding="utf-8").replace(
            "CREATE TABLE dwd.a",
            "CREATE TABLE ods.b (id BIGINT, amt DECIMAL(18,2));"
            " CREATE TABLE dwd.a",
        ),
        encoding="utf-8",
    )
    result = build(cfg)
    assert (result.tasks_parsed, result.tasks_reused) == (1, 1)


def test_defaults_and_dialect_invalidate_incremental_parse_cache(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)

    changed_defaults = replace(
        cfg, defaults=ProjectDefaults("ds2", "cat2", "default")
    )
    result = build(changed_defaults)
    assert result.tasks_parsed == 2 and result.tasks_reused == 0
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute(
        "SELECT COUNT(*) FROM tables WHERE table_id LIKE 'ds2.cat2.%'"
    ).fetchone()[0] == result.tables
    conn.close()

    changed_dialect = replace(changed_defaults, sql_dialect="hive")
    result = build(changed_dialect)
    assert result.tasks_parsed == 2 and result.tasks_reused == 0
    assert build(changed_dialect).tasks_reused == 2


def test_metadata_cache_persists_across_builds(tmp_path, monkeypatch):
    import rockdata.adapters.metadata as metadata_module

    cfg = _make_project(tmp_path)
    build(cfg)
    real_parse = metadata_module.sqlglot.parse_one
    calls: list[str] = []

    def counting_parse(raw, *args, **kwargs):
        if isinstance(raw, str) and raw.lstrip().upper().startswith("CREATE"):
            calls.append(raw)
        return real_parse(raw, *args, **kwargs)

    monkeypatch.setattr(metadata_module.sqlglot, "parse_one", counting_parse)
    result = build(cfg)
    assert result.tasks_reused == 2
    assert calls == []
