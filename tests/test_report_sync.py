"""Report UI tests for the table '同步元数据' button and dialog."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rockdata.build import build
from tests.test_build import _make_project
from tests.test_metadata_sync import _make_dlf_project
from tests.test_report import _extract_rockdata, _inline_script


def _run_sync_harness(tmp_path, cfg, *, mode, query, table_id, config_path=""):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for DOM smoke test")
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    harness = Path(__file__).with_name("report_sync_harness.js")
    proc = subprocess.run(
        [
            node,
            str(harness),
            str(script),
            mode,
            query,
            table_id,
            str(config_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_report_embeds_config_path_and_sync_button_for_dlf(tmp_path):
    cfg = _make_dlf_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    assert data["config_path"] == str((tmp_path / "rockdata.config.yaml").resolve())

    out = _run_sync_harness(
        tmp_path,
        cfg,
        mode="expect",
        query="dwd.a",
        table_id="dlf.spark_catalog.dwd.a",
        config_path=data["config_path"],
    )
    assert "SYNC REPORT SMOKE OK" in out


def test_report_hides_sync_button_for_non_dlf_tables(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    out = _run_sync_harness(
        tmp_path,
        cfg,
        mode="absent",
        query="dwd.a",
        table_id="spark_catalog.spark_catalog.dwd.a",
    )
    assert "SYNC REPORT ABSENT OK" in out


def test_report_sync_js_syntax_check(tmp_path):
    cfg = _make_dlf_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for JS syntax check")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    proc = subprocess.run(
        [node, "--check", str(script)], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
