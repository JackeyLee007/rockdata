import json

from rockdata.build import build
from rockdata.report import write_reports
from tests.test_build import _make_project


def _extract_rockdata(html: str) -> tuple[dict, str]:
    """Return (parsed JSON, raw blob) of the ``window.ROCKDATA`` assignment."""
    start = html.index("window.ROCKDATA")
    start = html.index("=", start) + 1
    payload = html[start:].lstrip()
    data, end = json.JSONDecoder().raw_decode(payload)
    return data, payload[:end]


def test_html_and_markdown_report(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = cfg.output_dir

    # build itself wrote the reports next to the snapshot
    assert (out / "report.html").exists() and (out / "report.md").exists()

    # write_reports is directly callable and returns the two paths
    html_path, md_path = write_reports(out)
    assert html_path == out / "report.html"
    assert md_path == out / "report.md"

    html = html_path.read_text(encoding="utf-8")
    assert all(
        x in html
        for x in ["任务依赖图", "表/字段血缘图", "报告", "window.ROCKDATA", "<canvas"]
    )
    assert 'src="http' not in html and 'href="http' not in html
    assert "ods.b" in html and "dws.c" in html and "t1" in html

    # the embedded JSON parses and carries the full graph data
    data, blob = _extract_rockdata(html)
    for key in [
        "tasks",
        "task_deps",
        "tables",
        "columns",
        "table_lineage",
        "column_lineage",
        "conflicts",
        "unparsed_sql",
        "unparsed",
        "stats",
        "hub_tables",
        "hub_tasks",
        "isolated_tables",
        "missing_metadata",
    ]:
        assert key in data
    assert "</" not in blob  # JSON payload is safely escaped for <script>
    assert data["stats"]["tasks"] == 2
    assert data["stats"]["tables"] == 3
    assert data["stats"]["table_lineage"] == 2
    assert any(t["task_id"] == "t1" for t in data["tasks"])
    assert any(t["table_id"].endswith("ods.b") for t in data["tables"])

    # missing metadata table ods.b appears in report as missing metadata
    assert "缺元数据" in html
    assert any(tid.endswith("ods.b") for tid in data["missing_metadata"])

    md = md_path.read_text(encoding="utf-8")
    assert "任务" in md and "表" in md and "dws.c" in md
    for section in ["统计", "关键节点", "缺元数据表", "未解析 SQL", "冲突列表"]:
        assert section in md
    assert "ods.b" in md
