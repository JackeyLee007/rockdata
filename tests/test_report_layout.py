"""Tests for precomputed deterministic report layouts (all overview graphs)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rockdata.build import build
from rockdata.report_layout import (
    CLUSTER_HEADER,
    CLUSTER_PAD,
    NODE_CELL,
    build_report_layouts,
)
from tests.test_build import _make_project
from tests.test_report import _extract_rockdata, _inline_script


def _sample_inputs():
    tasks = [
        {
            "task_id": "t1",
            "name": "a",
            "path": "DataStudio/PROJ/业务流程/ODS_OA/a/b.schedule.json",
        },
        {
            "task_id": "t2",
            "name": "b",
            "path": "DataStudio/PROJ/业务流程/ODS_OA/x/c.schedule.json",
        },
        {
            "task_id": "t3",
            "name": "c",
            "path": "DataStudio/PROJ/MPS项目流程/商品券/d.schedule.json",
        },
    ]
    task_deps = [
        {"from_task_id": "t1", "to_task_id": "t2"},
        {"from_task_id": "t2", "to_task_id": "t3"},
    ]
    tables = [
        {"table_id": "dlf.paimon.dws_pub.fact_a", "schema_name": "dws_pub"},
        {"table_id": "dlf.paimon.dws_pub.fact_b", "schema_name": "dws_pub"},
        {"table_id": "dlf.paimon.ads_pub.ads_c", "schema_name": "ads_pub"},
    ]
    columns = [
        {"table_id": "dlf.paimon.dws_pub.fact_a", "column_name": "amt"},
        {"table_id": "dlf.paimon.dws_pub.fact_a", "column_name": "qty"},
        {"table_id": "dlf.paimon.dws_pub.fact_b", "column_name": "amt"},
        {"table_id": "dlf.paimon.ads_pub.ads_c", "column_name": "amt"},
    ]
    table_lineage = [
        {"from_table_id": "dlf.paimon.dws_pub.fact_a", "to_table_id": "dlf.paimon.dws_pub.fact_b"},
        {"from_table_id": "dlf.paimon.dws_pub.fact_b", "to_table_id": "dlf.paimon.ads_pub.ads_c"},
    ]
    column_lineage = [
        {
            "from_table_id": "dlf.paimon.dws_pub.fact_a",
            "from_column": "amt",
            "to_table_id": "dlf.paimon.dws_pub.fact_b",
            "to_column": "amt",
        }
    ]
    return dict(
        tasks=tasks,
        task_deps=task_deps,
        tables=tables,
        columns=columns,
        table_lineage=table_lineage,
        column_lineage=column_lineage,
    )


def _inside(cluster, x, y):
    return (
        cluster["x"] <= x <= cluster["x"] + cluster["w"]
        and cluster["y"] <= y <= cluster["y"] + cluster["h"]
    )


def test_layouts_group_sort_and_bounds():
    layouts = build_report_layouts(**_sample_inputs())
    assert set(layouts) == {"task", "lineage", "lineageFields"}

    task = layouts["task"]
    assert task["groups"] == {
        "t1": "业务流程/ODS_OA",
        "t2": "业务流程/ODS_OA",
        "t3": "MPS项目流程/商品券",
    }
    assert [c["group"] for c in task["clusters"]] == sorted(
        ["业务流程/ODS_OA", "MPS项目流程/商品券"]
    )
    assert len(task["nodes"]) == 3

    lineage = layouts["lineage"]
    assert lineage["groups"]["dlf.paimon.dws_pub.fact_a"] == "dws_pub"
    assert lineage["groups"]["dlf.paimon.ads_pub.ads_c"] == "ads_pub"
    assert [c["group"] for c in lineage["clusters"]] == ["ads_pub", "dws_pub"]

    fields = layouts["lineageFields"]
    field_id = "dlf.paimon.dws_pub.fact_a#amt"
    assert fields["groups"][field_id] == "dws_pub"
    assert field_id in fields["nodes"]
    assert len(fields["nodes"]) == 3 + 4

    for layout in layouts.values():
        by_group = {c["group"]: c for c in layout["clusters"]}
        for node_id, (x, y) in layout["nodes"].items():
            cluster = by_group[layout["groups"][node_id]]
            assert _inside(cluster, x, y)
        # Cluster boxes do not overlap.
        clusters = layout["clusters"]
        for i in range(len(clusters)):
            a = clusters[i]
            for j in range(i + 1, len(clusters)):
                b = clusters[j]
                overlap_x = a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
                overlap_y = a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]
                assert not (overlap_x and overlap_y)
        if clusters:
            assert layout["width"] > 0 and layout["height"] > 0


def test_layout_is_deterministic():
    first = build_report_layouts(**_sample_inputs())
    second = build_report_layouts(**_sample_inputs())
    assert first == second


def test_layout_keeps_top_degree_nodes_and_caps_at_1200():
    tasks = [
        {"task_id": f"t{i}", "name": f"n{i}", "path": "DataStudio/P/W/flow/x"}
        for i in range(1300)
    ]
    task_deps = [
        {"from_task_id": "t0", "to_task_id": f"t{i}"} for i in range(1, 60)
    ] + [
        {"from_task_id": f"t{i}", "to_task_id": f"t{i + 1}"} for i in range(60, 1200)
    ]
    layouts = build_report_layouts(
        tasks=tasks,
        task_deps=task_deps,
        tables=[],
        columns=[],
        table_lineage=[],
        column_lineage=[],
    )
    task = layouts["task"]
    assert len(task["nodes"]) == 1200
    # High-degree hub must survive the cap; last zero/low-degree node drops out.
    assert "t0" in task["nodes"]
    assert "t1299" not in task["nodes"]


def _write_task(src: Path, rel: str, tid: str, name: str, sql: str) -> None:
    path = src / rel / f"{name}.schedule.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "spec": {
                    "nodes": [
                        {
                            "id": tid,
                            "name": name,
                            "script": {"language": "spark-sql", "content": sql},
                            "inputs": {"nodeOutputs": []},
                            "outputs": {"nodeOutputs": [{"data": f"p.{name}"}]},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )


def _make_layout_project(tmp_path: Path):
    from rockdata.config import load_config

    src = tmp_path / "dw"
    workflow = "DataStudio/PROJ/业务流程/ODS_OA"
    for idx in range(4):
        _write_task(
            src,
            f"{workflow}/task{idx}",
            f"t{idx + 1}",
            f"n{idx + 1}",
            f"INSERT OVERWRITE TABLE dws.a{idx + 1} SELECT amt FROM ods.src"
            if idx == 0
            else f"INSERT OVERWRITE TABLE dws.a{idx + 1} SELECT amt FROM dws.a{idx}",
        )
    _write_task(
        src,
        "DataStudio/PROJ/MPS项目流程/店铺商品券活动/mps",
        "t5",
        "n5",
        "INSERT OVERWRITE TABLE dws.a5 SELECT amt FROM dws.a4",
    )
    meta = " ".join(
        f"CREATE TABLE dws.a{i} (id BIGINT, amt DECIMAL(18,2)) COMMENT '表{i}';"
        for i in range(1, 6)
    ) + " CREATE TABLE ods.src (id BIGINT, amt DECIMAL(18,2));"
    (tmp_path / "meta.sql").write_text(meta, encoding="utf-8")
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


def test_report_embeds_all_three_layouts_and_is_stable(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    layouts = data["layouts"]
    assert set(layouts) == {"task", "lineage", "lineageFields"}
    assert set(layouts["task"]["nodes"]) == {"t1", "t2"}
    assert "spark_catalog.spark_catalog.dws.c" in layouts["lineage"]["nodes"]
    assert "spark_catalog.spark_catalog.dws.c#total" in layouts["lineageFields"]["nodes"]
    for layout in layouts.values():
        assert layout["clusters"]
        assert layout["width"] > 0 and layout["height"] > 0

    # Re-rendering the same snapshot must produce identical layouts.
    from rockdata.report import write_reports

    write_reports(cfg.output_dir)
    html2 = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data2, _ = _extract_rockdata(html2)
    assert data2["layouts"] == layouts


def test_layout_dom_harness(tmp_path):
    cfg = _make_layout_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for DOM smoke test")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    proc = subprocess.run(
        [node, str(Path(__file__).with_name("report_layout_harness.js")), str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "LAYOUT HARNESS OK" in proc.stdout
