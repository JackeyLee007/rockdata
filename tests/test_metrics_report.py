"""Report tab tests for the metric knowledge base."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rockdata.build import build
from rockdata.metrics import import_metrics
from tests.test_build import _make_project
from tests.test_metrics import _make_metric_project
from tests.test_report import _extract_rockdata, _inline_script


def _run_metrics_harness(tmp_path, html: str) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for DOM smoke test")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    proc = subprocess.run(
        [node, str(Path(__file__).with_name("report_metrics_harness.js")), str(script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_report_embeds_empty_metrics_meta_without_import(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    assert data["metrics"] == []
    assert data["metrics_meta"]["metric_count"] == 0
    assert 'data-tab="metrics"' in html
    assert 'id="view-metrics"' in html
    assert "rockdata metric import" in html


def test_report_metrics_tab_markup_and_syntax(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    for needle in [
        'data-tab="metrics"',
        'id="view-metrics"',
        "metrics-search",
        "metrics-filter-l1",
        "metrics-filter-type",
        "metrics-filter-status",
        "__rockdataMetrics",
        "__METRICS_JS__",
    ]:
        assert needle in html or needle == "__METRICS_JS__"
    assert "__METRICS_JS__" not in html
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for JS syntax check")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    proc = subprocess.run(
        [node, "--check", str(script)], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_report_metrics_tab_edit_draft_and_overlay_export(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    out = _run_metrics_harness(tmp_path, html)
    assert "METRICS HARNESS OK" in out


def test_report_metrics_payload_resolution_and_baseline(tmp_path):
    cfg = _make_metric_project(tmp_path)
    build(cfg)
    import_metrics(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    by_code = {item["metric_code"]: item for item in data["metrics"]}
    assert set(by_code) == {"MM_1", "MM_2"}
    mm1 = by_code["MM_1"]
    assert mm1["name"] == "销售额"
    assert mm1["source_tables"] == ["dws_fact_day_org_mem_sal"]
    assert mm1["source_fields"] == ["sal_amt"]
    assert mm1["baseline"]["definition"] == "发货口径的销售额"
    assert mm1["origin"] == "csv"
    assert len(mm1["rows"]) == 1
    meta = data["metrics_meta"]
    assert meta["row_count"] == 5
    assert "definition" in meta["editable_fields"]
    assert "l1" not in meta["editable_fields"]
