import sqlite3

from rockdata.models import (
    ColumnRow,
    SearchDoc,
    SlotRow,
    TableLineageRow,
    TableRow,
    TaskRecord,
)
from rockdata.store import (
    init_db,
    read_source_cache,
    write_snapshot,
    write_source_cache,
)


def _snapshot(db):
    write_snapshot(
        db,
        tasks=[
            TaskRecord(
                "t1", "n1", "p", "x", "ds", "spark-sql", "SELECT 1", [], [], "f", "h"
            )
        ],
        slots=[SlotRow("t1", "output", "ds1.cat1.dwd.a", None, False, 0)],
        task_deps=[],
        tables=[TableRow("ds1.cat1.dwd.a", "ds1", "cat1", "dwd", "a", False, "表A", "metadata")],
        columns=[ColumnRow("ds1.cat1.dwd.a", "id", "BIGINT", 0, "主键", "metadata", True)],
        table_lineage=[TableLineageRow("ds1.cat1.ods.b", "ds1.cat1.dwd.a", "t1")],
        column_lineage=[],
        conflicts=[],
        unparsed=[],
        search_docs=[SearchDoc("column", "ds1.cat1.dwd.a.id", "id", "订单ID")],
        meta={"schema_version": "1"},
    )


def test_schema_views_and_snapshot_replaces_graph_keeps_cache(tmp_path):
    db = tmp_path / "r.db"
    init_db(db).close()
    write_source_cache(db, {"f": ("h1", '{"x":1}')})
    _snapshot(db)
    _snapshot(db)  # idempotent replace
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    assert c.execute("select count(*) n from tasks").fetchone()["n"] == 1
    assert c.execute("select count(*) n from table_lineage").fetchone()["n"] == 1
    views = {
        r["name"]
        for r in c.execute(
            "select name from sqlite_master where type in ('view','table')"
        )
    }
    assert {
        "v_fields",
        "v_field_lineage",
        "v_table_lineage",
        "v_task_deps",
        "v_task_slots",
        "v_conflicts",
    } <= views
    row = c.execute("select * from search_index where search_index match '订单ID'").fetchone()
    assert row is not None
    assert read_source_cache(db) == {"f": ("h1", '{"x":1}')}
    assert c.execute("select * from v_tables").fetchone()["description"] == "表A"
    c.close()


def test_source_cache_upsert_and_meta_persist(tmp_path):
    db = tmp_path / "r.db"
    init_db(db).close()
    write_source_cache(db, {"a": ("h1", "{}"), "b": ("h2", "{}")})
    write_source_cache(db, {"a": ("h3", '{"k":1}')})
    assert read_source_cache(db) == {"a": ("h3", '{"k":1}'), "b": ("h2", "{}")}
    _snapshot(db)  # snapshot must not touch source_cache or rewrite meta wrongly
    assert read_source_cache(db) == {"a": ("h3", '{"k":1}'), "b": ("h2", "{}")}
    c = sqlite3.connect(db)
    assert c.execute("select value from meta where key='schema_version'").fetchone()[0] == "1"
    c.close()
