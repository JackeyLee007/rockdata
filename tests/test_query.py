import sqlite3, pytest
from rockdata.config import load_config
from rockdata.build import build
from rockdata.ids import normalize_table_id
from rockdata.query import (QueryError, lineage_field, lineage_table, show_field, show_table, show_task, task_deps)
from tests.test_build import _make_project

def _built(tmp_path):
    cfg = _make_project(tmp_path); build(cfg); return cfg

def test_table_field_and_lineage_queries(tmp_path):
    cfg = _built(tmp_path)
    t = show_table(cfg.output_dir, "dwd.a", cfg.defaults)
    assert [c["column_name"] for c in t["columns"]] == ["id", "amt"]
    assert t["producing_tasks"][0]["task_id"] == "t1"
    assert show_table(cfg.output_dir, "dws.c", cfg.defaults)["consuming_tasks"] == []
    f = show_field(cfg.output_dir, "dwd.a.amt", cfg.defaults)
    assert f["field"]["field"].endswith("dwd.a.amt") and f["field"]["table_id"].endswith("dwd.a")
    lf = lineage_field(cfg.output_dir, "dws.c.total", cfg.defaults, up=3, down=0)
    ups = {(e["from_field"], e["to_field"], e["task_id"]) for e in lf["upstream"]}
    assert any(x[1].endswith("dws.c.total") and "SUM" in next(e["expression"] for e in lf["upstream"] if e["to_field"] == x[1]) for x in ups)
    assert lf["downstream"] == []
    lt = lineage_table(cfg.output_dir, "dwd.a", cfg.defaults, up=1, down=1)
    assert any(e["from_table_id"].endswith("ods.b") and e["to_table_id"].endswith("dwd.a") for e in lt["upstream"])
    assert any(e["to_table_id"].endswith("dws.c") for e in lt["downstream"])

def test_task_show_and_deps(tmp_path):
    cfg = _built(tmp_path)
    ts = show_task(cfg.output_dir, "t2")
    assert ts["input_slots"][0]["table_id"].endswith("dwd.a")
    assert ts["input_slots"][0]["upstream_task_id"] == "t1"
    assert ts["output_slots"][0]["table_id"].endswith("dws.c")
    td = task_deps(cfg.output_dir, "t2", up=2, down=0)
    assert td["upstream"][0]["from_task_id"] == "t1" and td["upstream"][0]["dep_type"] == "both"

def test_cycle_traversal_terminates_and_not_found_errors(tmp_path):
    cfg = _built(tmp_path)
    c = sqlite3.connect(cfg.output_dir / "rockdata.db")
    c.execute("insert into task_deps values ('t2','t1','data') ON CONFLICT DO NOTHING")  # make cycle t1<->t2
    c.execute("insert into column_lineage(from_table_id,from_column,to_table_id,to_column,task_id,expression) values ('spark_catalog.spark_catalog.dws.c','total','spark_catalog.spark_catalog.dwd.a','amt','t2','x')")
    c.commit(); c.close()
    td = task_deps(cfg.output_dir, "t1", up=10, down=10)
    assert len(td["upstream"]) <= 4 and len(td["downstream"]) <= 4
    lf = lineage_field(cfg.output_dir, "dwd.a.amt", cfg.defaults, up=10, down=10)
    assert lf["upstream"] and lf["downstream"]
    with pytest.raises(QueryError):
        show_table(cfg.output_dir, "nope.missing", cfg.defaults)
    with pytest.raises(QueryError):
        show_task(cfg.output_dir, "missing-task")
