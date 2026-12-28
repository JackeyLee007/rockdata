import json
import sqlite3

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.models import ColumnRow, TableRow, TaskRecord
from rockdata.search import build_search_docs, search
from tests.test_build import _make_project


def test_search_fts_name_and_short_chinese_fallback(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    res = search(cfg.output_dir, "dwd.a", limit=10)
    assert res and any(r["kind"] == "table" and r["key"].endswith("dwd.a") for r in res)
    res2 = search(cfg.output_dir, "SUM(amt)")
    assert any(r["kind"] == "task" and r["name"] == "c" for r in res2)
    # 两字中文走 LIKE 回退（trigram 需要 >=3 字符）
    ov = cfg.output_dir / "mdl" / "overlay"
    ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text(
        "tables:\n  dwd.a:\n    description: 订单金额表\n    source: human\n",
        encoding="utf-8",
    )
    build(cfg)
    res3 = search(cfg.output_dir, "订单", limit=5)
    assert any(r["kind"] == "table" and r["key"].endswith("dwd.a") for r in res3)
    assert len(search(cfg.output_dir, "id", limit=1)) == 1


def test_search_snippet_and_limit_and_empty_query(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    # snippet always present, stripped, non-empty
    res = search(cfg.output_dir, "dwd.a", limit=3)
    assert 0 < len(res) <= 3
    for row in res:
        assert set(row) == {"kind", "key", "name", "snippet"}
        assert row["snippet"] == row["snippet"].strip() and row["snippet"]
    # name hit ranks before body-only hit
    res2 = search(cfg.output_dir, "amt")
    assert res2 and res2[0]["name"] == "amt"
    assert len(search(cfg.output_dir, "zzz_no_such_thing")) == 0
    assert search(cfg.output_dir, "   ") == []


def test_build_search_docs_kinds_and_bodies():
    tasks = [
        TaskRecord(
            task_id="t2",
            name="c",
            project="p",
            path="dw/c.schedule.json",
            datasource="spark",
            language="spark-sql",
            sql="INSERT OVERWRITE TABLE dws.c SELECT id FROM dwd.a",
        )
    ]
    tables = [
        TableRow(
            table_id="spark_catalog.spark_catalog.dwd.a",
            datasource="spark",
            catalog="spark_catalog",
            schema_name="dwd",
            name="a",
            description="订单金额表",
        )
    ]
    columns = [
        ColumnRow(
            table_id="spark_catalog.spark_catalog.dwd.a",
            column_name="amt",
            data_type="DECIMAL(18,2)",
            ordinal=0,
            description="金额",
        )
    ]
    docs = build_search_docs(
        tasks=tasks, tables=tables, columns=columns,
        closed_models={"dwd__a": "订单金额表"},
    )
    by_kind: dict[str, list] = {}
    for doc in docs:
        by_kind.setdefault(doc.kind, []).append(doc)
    assert [d.key for d in by_kind["table"]] == ["spark_catalog.spark_catalog.dwd.a"]
    assert "订单金额表" in by_kind["table"][0].body and "amt" in by_kind["table"][0].body
    assert [d.key for d in by_kind["column"]] == [
        "spark_catalog.spark_catalog.dwd.a.amt"
    ]
    assert by_kind["column"][0].name == "amt"
    assert by_kind["column"][0].body == (
        "spark_catalog.spark_catalog.dwd.a\n金额"
    )
    assert [d.key for d in by_kind["task"]] == ["t2"]
    assert by_kind["task"][0].name == "c"
    assert "dw/c.schedule.json" in by_kind["task"][0].body
    assert [d.key for d in by_kind["model"]] == ["dwd__a"]
    assert by_kind["model"][0].body == "订单金额表"
    # closed_models optional
    assert not [
        d for d in build_search_docs(tasks=tasks, tables=tables, columns=columns)
        if d.kind == "model"
    ]


def test_build_populates_search_index_and_model_docs(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    c = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert c.execute("select count(*) from search_index").fetchone()[0] > 0
    kinds = {
        row[0] for row in c.execute("select distinct kind from search_index")
    }
    assert {"table", "column", "task"} <= kinds
    # no overlay description -> no closed model doc yet
    assert "model" not in kinds
    ov = cfg.output_dir / "mdl" / "overlay"
    ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text(
        "tables:\n  dwd.a:\n    description: 订单金额表\n    source: human\n",
        encoding="utf-8",
    )
    build(cfg)
    model_rows = c.execute(
        "select key, body from search_index where kind='model'"
    ).fetchall()
    assert [(k, b) for k, b in model_rows] == [("dwd__a", "订单金额表")]
    c.close()


def test_cli_search_json_and_text(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    config_file = str(tmp_path / "rockdata.config.yaml")
    runner = CliRunner()
    result = runner.invoke(main, ["search", "dwd.a", "--config", config_file, "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert any(r["kind"] == "table" and r["key"].endswith("dwd.a") for r in payload)
    result2 = runner.invoke(
        main,
        ["search", "SUM(amt)", "--limit", "1", "--config", config_file],
    )
    assert result2.exit_code == 0, result2.output
    assert "c" in result2.output and "dws.c" in result2.output
    result3 = runner.invoke(
        main, ["search", "nothing_matches_zzz", "--config", config_file]
    )
    assert result3.exit_code == 0
    assert "no matches" in result3.output
