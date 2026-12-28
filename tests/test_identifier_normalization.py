import json
import sqlite3

from rockdata.build import build
from rockdata.export import export_cypher, export_json
from rockdata.query import lineage_field, show_field, show_table
from tests.test_build import _make_project
from tests.test_report import _extract_rockdata


def test_quoted_identifiers_are_consistent_across_all_artifacts(tmp_path):
    cfg = _make_project(tmp_path)
    task = tmp_path / "dw" / "a.schedule.json"
    task.write_text(
        task.read_text(encoding="utf-8").replace(
            "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b",
            "INSERT OVERWRITE TABLE dwd.a SELECT `id` AS `id`, `amt` AS `amt` FROM ods.b",
        ),
        encoding="utf-8",
    )
    overlay = cfg.output_dir / "mdl" / "overlay"
    overlay.mkdir(parents=True, exist_ok=True)
    (overlay / "semantic.yaml").write_text(
        "tables:\n"
        "  dwd.a:\n"
        "    description: A 订单表\n"
        "    source: human\n"
        "    columns:\n"
        "      id: {description: 主键, source: human}\n"
        "transforms:\n"
        "  - from: ods.b.id\n"
        "    to: dwd.a.id\n"
        "    description: 主键直通\n"
        "    source: human\n",
        encoding="utf-8",
    )

    build(cfg)
    out = cfg.output_dir
    conn = sqlite3.connect(out / "rockdata.db")
    names = [
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM columns"
            " WHERE table_id='spark_catalog.spark_catalog.dwd.a' ORDER BY ordinal"
        )
    ]
    assert names == ["id", "amt"]
    assert conn.execute(
        "SELECT COUNT(*) FROM column_lineage WHERE from_column LIKE '%\"%'"
        " OR from_column LIKE '%`%' OR to_column LIKE '%\"%' OR to_column LIKE '%`%'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM search_index WHERE kind='column'"
        " AND (key LIKE '%\"%' OR key LIKE '%`%')"
    ).fetchone()[0] == 0

    table = show_table(out, "dwd.a", cfg.defaults)
    assert [column["column_name"] for column in table["columns"]] == ["id", "amt"]
    field = show_field(out, "dwd.a.id", cfg.defaults)
    assert field["field"]["description"] == "主键"
    lineage = lineage_field(out, "dwd.a.id", cfg.defaults, up=1, down=0)
    assert any(
        edge["task_id"] == "t1" and edge["expr_description"] == "主键直通"
        for edge in lineage["upstream"]
    )

    report_data, _ = _extract_rockdata(
        (out / "report.html").read_text(encoding="utf-8")
    )
    report_columns = [
        row["column_name"]
        for row in report_data["columns"]
        if row["table_id"].endswith("dwd.a")
    ]
    assert report_columns == ["id", "amt"]

    graph = json.loads(export_json(out).read_text(encoding="utf-8"))
    assert [row["column_name"] for row in graph["columns"] if row["table_id"].endswith("dwd.a")] == [
        "id",
        "amt",
    ]
    export_cypher(out)
    cypher = (out / "exports" / "neo4j_lineage.cypher").read_text(encoding="utf-8")
    assert 'dwd.a."id"' not in cypher and "dwd.a.`id`" not in cypher
