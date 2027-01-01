"""Tests for the metric knowledge base (CSV import, overlay, search, SQL context)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import yaml
from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from rockdata.metrics import (
    MetricError,
    import_metrics,
    merge_metrics,
    metric_list,
    metric_search,
    metric_show,
    parse_metrics_csv,
    split_metric_values,
)
from rockdata.query import mdl_show

HEADER = (
    "指标编码,L1(业务域)（必填）,L2(分析主题)（必填）,指标分级（必填）,"
    "指标名称（必填）,建议名称,基础指标,指标定义（必填）,计算逻辑（必填）,"
    "指标类型,计量单位,数据精度,来源数据库（必填）,来源库表（必填）,"
    "来源字段（必填）,取数逻辑,更新频率（必填）,五维分类,,,\n"
)


def _make_metric_project(tmp_path: Path, *, csv_rows: list[str] | None = None):
    src = tmp_path / "dw"
    src.mkdir(parents=True, exist_ok=True)
    (src / "a.schedule.json").write_text(
        json.dumps(
            {
                "spec": {
                    "nodes": [
                        {
                            "id": "t1",
                            "name": "a",
                            "script": {
                                "language": "spark-sql",
                                "content": (
                                    "INSERT OVERWRITE TABLE dws.fact "
                                    "SELECT sal_amt, region_name, stat_date FROM ods.src"
                                ),
                            },
                            "inputs": {"nodeOutputs": []},
                            "outputs": {"nodeOutputs": [{"data": "p.a_out"}]},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE dws.fact (sal_amt DECIMAL(18,2) COMMENT '销售额',"
        " region_name STRING COMMENT '大区', stat_date STRING COMMENT '统计日期');"
        " CREATE TABLE ods.src (sal_amt DECIMAL(18,2), region_name STRING,"
        " stat_date STRING);",
        encoding="utf-8",
    )
    rows = csv_rows if csv_rows is not None else [
        "MM_1,电商,销售,P1,销售额,销售额,销售额,发货口径的销售额,SUM(sal_amt),原子指标,元,2位小数,"
        "dws,dws_fact_day_org_mem_sal,sal_amt,,离线表,规模指标,,,\n",
        "MM_2,电商,目标,P2,销售目标,日目标,销售目标,每日销售目标,取自目标表,原子指标,元,2位小数,"
        'dws,"fact\nmissing_table","sal_amt\nother_amt",,离线表,规模指标,,,\n',
    ]
    (tmp_path / "metrics.csv").write_text(
        "\ufeff" + HEADER + "".join(rows), encoding="utf-8"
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
        "  metrics_files: [metrics.csv]\n"
        "output_dir: out\n"
        "logging:\n"
        "  console: false\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


def _write_csv(path: Path, rows: list[str]) -> None:
    path.write_text("\ufeff" + HEADER + "".join(rows), encoding="utf-8")


def test_split_values_and_expand_multivalue_rows(tmp_path):
    assert split_metric_values("a\nb,c，d;e；a") == ["a", "b", "c", "d", "e"]
    records, warnings = parse_metrics_csv([tmp_path / "missing.csv"]) if False else ([], [])
    csv_path = tmp_path / "m.csv"
    _write_csv(
        csv_path,
        [
            "MM_1,域,主题,P1,销售额,销额,基础,定义,逻辑,原子指标,元,精度,"
            "\"db1\ndb2\",\"t1\nt2\",\"f1\nf2\",取数,离线表,五维,,,\n",
            ",,,,无编码行,,,,,,,,,,,,,,,,\n",
        ],
    )
    records, warnings = parse_metrics_csv([csv_path])
    assert len(records) == 1 and warnings == []
    rec = records[0]
    assert rec["metric_code"] == "MM_1"
    assert rec["source_dbs"] == ["db1", "db2"]
    assert rec["source_tables"] == ["t1", "t2"]
    assert rec["source_fields"] == ["f1", "f2"]
    assert rec["raw"]["指标编码"] == "MM_1"
    assert rec["baseline"]["name"] == "销售额"


def test_import_creates_db_and_fts_without_prior_build(tmp_path):
    cfg = _make_metric_project(tmp_path)
    assert not (cfg.output_dir / "rockdata.db").exists()
    result = import_metrics(cfg)
    assert result["metrics"] == 2
    assert result["records"] == 2
    # MM_1: 1 table x 1 field; MM_2: 2 tables x 2 fields
    assert result["rows"] == 5
    assert result["warnings"] == []
    assert (cfg.output_dir / "rockdata.db").is_file()
    assert (cfg.output_dir / "report.html").is_file()
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM metrics_fts").fetchone()[0] == 2
    codes = conn.execute(
        "SELECT DISTINCT metric_code FROM metrics ORDER BY metric_code"
    ).fetchall()
    conn.close()
    assert codes == [("MM_1",), ("MM_2",)]


def test_import_preserves_metrics_across_build_and_search_works(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    build(cfg)
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute("SELECT COUNT(*) FROM metrics").fetchone()[0] == 5
    conn.close()

    results = metric_search(cfg.output_dir, "销售额")
    assert results and results[0]["metric_code"] == "MM_1"
    assert results[0]["name"] == "销售额"
    assert results[0]["source_tables"] == ["dws_fact_day_org_mem_sal"]
    assert "name" in results[0]["matched_fields"]

    # 2-char Chinese query falls back to LIKE.
    short = metric_search(cfg.output_dir, "目标")
    assert [r["metric_code"] for r in short] == ["MM_2"]

    # Code query works through trigram FTS.
    assert [r["metric_code"] for r in metric_search(cfg.output_dir, "MM_1")] == ["MM_1"]


def test_metric_show_resolves_tables_models_and_fields(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    result = metric_show(cfg.output_dir, "MM_1", cfg.defaults)
    assert result["metric_code"] == "MM_1"
    assert result["row_count"] == 1
    row = result["rows"][0]
    assert row["source_table"] == "dws_fact_day_org_mem_sal"
    resolution = row["resolution"]
    assert resolution["status"] == "unresolved"

    # A metric whose source table exists in the snapshot resolves to the 4-part id.
    csv_path = tmp_path / "metrics.csv"
    _write_csv(
        csv_path,
        [
            "MM_3,电商,销售,P1,销售额二,销售额二,基础,定义,逻辑,原子指标,元,精度,"
            "dws,fact,sal_amt,,离线表,规模指标,,,\n",
            "MM_4,电商,销售,P1,缺表指标,缺表,基础,定义,逻辑,原子指标,元,精度,"
            "dws,no_such_table,col,,离线表,规模指标,,,\n",
        ],
    )
    import_metrics(cfg)
    shown = metric_show(cfg.output_dir, "MM_3", cfg.defaults)
    row = shown["rows"][0]
    assert row["resolution"]["status"] == "resolved"
    cand = row["resolution"]["candidates"][0]
    assert cand["table_id"] == "dlf.spark_catalog.dws.fact"
    assert cand["model_name"] == "dws__fact"
    assert cand["model_exists"] is True
    assert cand["field_exists"] is True

    missing = metric_show(cfg.output_dir, "MM_4", cfg.defaults)
    assert missing["rows"][0]["resolution"]["status"] == "unresolved"


def test_metric_show_ambiguous_when_same_table_in_two_schemas(tmp_path):
    cfg = _make_metric_project(tmp_path)
    csv_path = tmp_path / "metrics.csv"
    _write_csv(
        csv_path,
        [
            "MM_5,域,主题,P1,多表指标,多表,基础,定义,逻辑,原子指标,元,精度,"
            ",dup_table,amt,,离线表,规模,,,\n",
        ],
    )
    meta = tmp_path / "meta.sql"
    meta.write_text(
        meta.read_text(encoding="utf-8")
        + " CREATE TABLE a.dup_table (amt BIGINT);"
        + " CREATE TABLE b.dup_table (amt BIGINT);",
        encoding="utf-8",
    )
    build(cfg)
    import_metrics(cfg)
    shown = metric_show(cfg.output_dir, "MM_5", cfg.defaults)
    resolution = shown["rows"][0]["resolution"]
    assert resolution["status"] == "ambiguous"
    assert len(resolution["candidates"]) == 2


def test_metric_list_filters_and_pagination(tmp_path):
    cfg = _make_metric_project(tmp_path)
    import_metrics(cfg)
    listed = metric_list(cfg.output_dir, limit=2, offset=0)
    assert listed["total"] == 5
    assert len(listed["rows"]) == 2
    filtered = metric_list(cfg.output_dir, source_table="missing_table")
    assert filtered["total"] == 2
    assert {row["source_field"] for row in filtered["rows"]} == {
        "sal_amt",
        "other_amt",
    }
    filtered_type = metric_list(cfg.output_dir, metric_type="原子指标")
    assert filtered_type["total"] == 5


def test_overlay_overrides_added_deleted_and_warnings(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    overlay_dir = cfg.output_dir / "mdl" / "overlay"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    (overlay_dir / "metrics.yaml").write_text(
        yaml.safe_dump(
            {
                "added": {
                    "NEW_1": {
                        "name": "新增指标",
                        "definition": "人工新增",
                        "source_dbs": ["dws"],
                        "source_tables": ["fact"],
                        "source_fields": ["region_name"],
                        "metric_type": "原子指标",
                    }
                },
                "overrides": {
                    "MM_1": {
                        "definition": "人工覆盖定义",
                        "source_tables": ["fact", "ods_table"],
                    },
                    "UNKNOWN": {"definition": "x"},
                },
                "deleted": ["MM_2", "GHOST"],
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    result = import_metrics(cfg)
    assert any("UNKNOWN" in w for w in result["warnings"])
    assert any("GHOST" in w for w in result["warnings"])
    assert result["metrics"] == 2  # MM_1 + NEW_1
    shown = metric_show(cfg.output_dir, "MM_1", cfg.defaults)
    assert shown["definition"] == "人工覆盖定义"
    assert shown["source_tables"] == ["fact", "ods_table"]
    shown_new = metric_show(cfg.output_dir, "NEW_1", cfg.defaults)
    assert shown_new["name"] == "新增指标"
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM metrics WHERE metric_code='MM_2'"
        ).fetchone()[0]
        == 0
    )
    conn.close()

    # Overlay is embedded into report.html for editing.
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    start = html.index("window.ROCKDATA")
    start = html.index("=", start) + 1
    data, _ = json.JSONDecoder().raw_decode(html[start:].lstrip())
    assert {m["metric_code"] for m in data["metrics"]} == {"MM_1", "NEW_1"}
    assert data["metrics_meta"]["metric_count"] == len(data["metrics"])
    assert data["metrics_meta"]["deleted"] == ["GHOST", "MM_2"]


def test_import_after_overlay_override_has_no_diff_against_baseline(tmp_path):
    cfg = _make_metric_project(tmp_path)
    import_metrics(cfg)
    overlay_dir = cfg.output_dir / "mdl" / "overlay"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    (overlay_dir / "metrics.yaml").write_text(
        "overrides:\n  MM_1:\n    definition: 新定义\n", encoding="utf-8"
    )
    import_metrics(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    start = html.index("window.ROCKDATA")
    start = html.index("=", start) + 1
    data, _ = json.JSONDecoder().raw_decode(html[start:].lstrip())
    mm1 = next(m for m in data["metrics"] if m["metric_code"] == "MM_1")
    assert mm1["definition"] == "新定义"
    assert mm1["baseline"]["definition"] == "发货口径的销售额"
    assert mm1["origin"] == "csv"


def test_overlay_invalid_yaml_warns_and_uses_csv(tmp_path):
    cfg = _make_metric_project(tmp_path)
    overlay_dir = cfg.output_dir / "mdl" / "overlay"
    overlay_dir.mkdir(parents=True, exist_ok=True)
    (overlay_dir / "metrics.yaml").write_text("deleted: [oops\n", encoding="utf-8")
    result = import_metrics(cfg)
    assert result["metrics"] == 2
    assert any("invalid metrics overlay" in w for w in result["warnings"])


def test_mdl_show_effective_yaml_relationships_and_fallback(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    result = mdl_show(cfg.output_dir, "dws.fact", cfg.defaults)
    assert result["model_exists"] is True
    assert result["model_name"] == "dws__fact"
    assert result["table_id"] == "dlf.spark_catalog.dws.fact"
    names = [c["name"] for c in result["columns"]]
    assert names == ["sal_amt", "region_name", "stat_date"]
    sal = next(c for c in result["columns"] if c["name"] == "sal_amt")
    assert sal["description"] == "销售额"
    assert sal["type"] == "DECIMAL(18, 2)"
    assert isinstance(result["relationships"], list)

    by_model = mdl_show(cfg.output_dir, "dws__fact", cfg.defaults)
    assert by_model["model_name"] == "dws__fact"

    # Table without typed columns has no MDL model; falls back to snapshot columns.
    meta = tmp_path / "meta.sql"
    meta.write_text(
        meta.read_text(encoding="utf-8")
        + " CREATE TABLE dws.untyped AS SELECT 1;",
        encoding="utf-8",
    )
    build(cfg)
    fallback = mdl_show(cfg.output_dir, "dws.untyped", cfg.defaults)
    assert fallback["model_exists"] is False
    assert fallback["note"]
    assert fallback["columns"] == []


def test_metric_cli_import_search_show_list_and_mdl_show(tmp_path, monkeypatch):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    imported = runner.invoke(main, ["metric", "import", "--json"])
    assert imported.exit_code == 0, imported.output
    payload = json.loads(imported.output)
    assert payload["metrics"] == 2 and payload["rows"] == 5
    assert Path(payload["report_html"]).is_file()

    searched = runner.invoke(
        main, ["metric", "search", "销售额", "--json", "--limit", "5"]
    )
    assert searched.exit_code == 0, searched.output
    results = json.loads(searched.output)
    assert results[0]["metric_code"] == "MM_1"

    shown = runner.invoke(main, ["metric", "show", "MM_1", "--json"])
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["row_count"] == 1

    listed = runner.invoke(
        main, ["metric", "list", "--source-table", "missing_table", "--json"]
    )
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["total"] == 2

    mdl = runner.invoke(main, ["mdl", "show", "dws.fact", "--json"])
    assert mdl.exit_code == 0, mdl.output
    assert json.loads(mdl.output)["model_name"] == "dws__fact"


def test_metric_queries_without_import_raise(tmp_path, monkeypatch):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(main, ["metric", "search", "销售额"])
    assert result.exit_code != 0
    assert "metric import" in result.output
    try:
        metric_search(cfg.output_dir, "销售额")
    except MetricError as exc:
        assert "metric import" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("MetricError expected")


def test_end_to_end_metric_sql_context_for_region_month_query(tmp_path):
    cfg = _make_metric_project(
        tmp_path,
        csv_rows=[
            "MM_SALES,电商,销售,P1,销售额,销售额,销售额,发货口径的销售额,"
            "SUM(sal_amt),原子指标,元,2位小数,dws,fact,sal_amt,,离线表,规模指标,,,\n",
        ],
    )
    build(cfg)
    import_metrics(cfg)

    hits = metric_search(cfg.output_dir, "销售额")
    assert hits and hits[0]["metric_code"] == "MM_SALES"
    shown = metric_show(cfg.output_dir, hits[0]["metric_code"], cfg.defaults)
    resolution = shown["rows"][0]["resolution"]
    assert resolution["status"] == "resolved"
    candidate = resolution["candidates"][0]
    assert candidate["table_id"] == "dlf.spark_catalog.dws.fact"
    assert candidate["field_exists"] is True

    model = mdl_show(cfg.output_dir, candidate["model_name"], cfg.defaults)
    columns = {column["name"]: column["description"] for column in model["columns"]}
    assert columns["sal_amt"] == "销售额"
    assert columns["region_name"] == "大区"
    assert columns["stat_date"] == "统计日期"

    skill_text = (Path(__file__).resolve().parents[1] / "skills/rockdata/SKILL.md").read_text(encoding="utf-8")
    for needle in [
        "rockdata metric search",
        "rockdata metric show",
        "rockdata mdl show",
        "统计华东区店铺本月的销售额",
    ]:
        assert needle in skill_text


def test_legacy_metrics_table_is_migrated_on_import(tmp_path):
    cfg = _make_metric_project(tmp_path)
    db_path = cfg.output_dir / "rockdata.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "CREATE TABLE metrics(code TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '');"
        " CREATE VIEW v_metrics AS SELECT code, name FROM metrics;"
        " INSERT INTO metrics(code, name) VALUES ('OLD', '旧指标');"
    )
    conn.commit()
    conn.close()

    result = import_metrics(cfg)
    assert result["rows"] == 5
    conn = sqlite3.connect(db_path)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(metrics)").fetchall()
    }
    assert "metric_code" in columns and "code" not in columns
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='v_metrics'"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM metrics WHERE metric_code='OLD'"
        ).fetchone()[0]
        == 0
    )
    conn.close()
