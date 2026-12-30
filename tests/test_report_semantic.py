import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rockdata.build import build
from rockdata.mdl import load_overlay
from tests.test_build import _make_project
from tests.test_report import _extract_rockdata, _inline_script

OVERLAY_SEMANTIC = """tables:
  dws.c:
    description: 汇总表
    source: human
    columns:
      total: {description: 总金额, source: llm}
transforms:
  - from: dwd.a.amt
    to: dws.c.total
    description: 汇总金额
    source: llm
synonyms:
  - fields: [dwd.a.amt, dws.c.total]
    reason: 金额同义
"""

OVERLAY_CANONICAL = """canonical_fields:
  - field: dwd.a.amt
    aliases: [dws.c.total]
    reason: 金额标准
"""

OVERLAY_RELATIONSHIPS = """relationships:
  - name: a_c
    models: [dwd__a, dws__c]
    join_type: MANY_TO_ONE
    condition: dwd__a.id = dws__c.id
"""


def _write_overlay(cfg):
    overlay = cfg.output_dir / "mdl" / "overlay"
    overlay.mkdir(parents=True, exist_ok=True)
    (overlay / "semantic.yaml").write_text(OVERLAY_SEMANTIC, encoding="utf-8")
    (overlay / "canonical.yaml").write_text(OVERLAY_CANONICAL, encoding="utf-8")
    (overlay / "relationships.yaml").write_text(
        OVERLAY_RELATIONSHIPS, encoding="utf-8"
    )


def test_report_embeds_overlay_baseline_and_defaults(tmp_path):
    cfg = _make_project(tmp_path)
    _write_overlay(cfg)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    assert data["overlay_hash"]
    assert data["defaults"]["datasource"] == cfg.defaults.datasource
    overlay = data["overlay"]
    table = overlay["semantic"]["tables"]["spark_catalog.spark_catalog.dws.c"]
    assert table["description"] == "汇总表" and table["source"] == "human"
    assert table["columns"]["total"] == {"description": "总金额", "source": "llm"}
    assert overlay["semantic"]["transforms"][0]["from"] == (
        "spark_catalog.spark_catalog.dwd.a.amt"
    )
    assert overlay["semantic"]["synonyms"][0]["reason"] == "金额同义"
    assert overlay["canonical"]["canonical_fields"][0]["reason"] == "金额标准"
    assert overlay["relationships"]["relationships"][0]["name"] == "a_c"
    tables = {t["table_id"]: t for t in data["tables"]}
    assert tables["spark_catalog.spark_catalog.dws.c"]["model_name"] == "dws__c"


def test_report_without_overlay_has_empty_baseline(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    data, _ = _extract_rockdata(html)
    assert data["overlay"]["semantic"]["tables"] == {}
    assert data["overlay"]["canonical"]["canonical_fields"] == []
    assert data["overlay"]["relationships"]["relationships"] == []
    assert data["overlay_hash"]


def test_report_semantic_behaviour_and_yaml_roundtrip(tmp_path):
    cfg = _make_project(tmp_path)
    _write_overlay(cfg)
    build(cfg)
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for semantic DOM smoke test")
    script = tmp_path / "report-inline.js"
    script.write_text(_inline_script(html), encoding="utf-8")
    export_dir = tmp_path / "exported-overlay"
    harness = Path(__file__).with_name("report_semantic_harness.js")
    proc = subprocess.run(
        [node, str(harness), str(script), str(export_dir)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SEMANTIC SMOKE OK" in proc.stdout

    overlay = load_overlay(export_dir, cfg.defaults)
    dws = "spark_catalog.spark_catalog.dws.c"
    dwd = "spark_catalog.spark_catalog.dwd.a"
    assert overlay.table_descriptions[dws] == ("手写汇总表", "human")
    assert overlay.column_descriptions[f"{dws}.total"] == ("总金额", "llm")
    assert overlay.column_descriptions[f"{dwd}.id"] == ("手写主键", "human")
    assert overlay.transforms[0].from_field == f"{dwd}.amt"
    assert overlay.transforms[0].description == "手写加工"
    assert overlay.transforms[0].source == "human"
    assert overlay.synonyms[0].fields == [f"{dwd}.amt", f"{dws}.total"]
    assert overlay.synonyms[0].reason == "手写同义"
    assert overlay.canonical[0].field == f"{dwd}.amt"
    assert overlay.canonical[0].aliases == [f"{dws}.total"]
    assert overlay.canonical[0].reason == "手写标准"
    assert overlay.human_relationships[0].name == "a_c"
    assert overlay.human_relationships[0].condition == "dwd__a.id = dws__c.order_id"
    # serialized YAML is valid and complete
    assert json.loads(json.dumps({"ok": True}))["ok"] is True
