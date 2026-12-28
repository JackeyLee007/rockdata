import json
import subprocess
import sys
from pathlib import Path

from rockdata.build import build
from rockdata.config import load_config
from rockdata.query import lineage_field, mdl_joins, show_field, show_table, show_task
from tests.test_build import _make_project


def test_end_to_end_five_goals(tmp_path):
    cfg = _make_project(tmp_path)
    # overlay: semantic + canonical + join conflict
    ov = cfg.output_dir / "mdl" / "overlay"
    ov.mkdir(parents=True, exist_ok=True)
    (ov / "semantic.yaml").write_text(
        "tables:\n"
        "  dws.c:\n"
        "    description: 汇总表\n"
        "    source: human\n"
        "    columns:\n"
        "      total: {description: 总金额, source: llm}\n",
        encoding="utf-8",
    )
    (ov / "canonical.yaml").write_text(
        "canonical_fields:\n"
        "  - field: dwd.a.amt\n"
        "    aliases: [dws.c.total]\n"
        "    reason: 金额标准\n",
        encoding="utf-8",
    )
    (ov / "relationships.yaml").write_text(
        "relationships:\n"
        "  - name: a_c\n"
        "    models: [dwd__a, dws__c]\n"
        "    join_type: MANY_TO_ONE\n"
        "    condition: dwd__a.id = dws__c.id\n",
        encoding="utf-8",
    )
    build(cfg)
    out = cfg.output_dir
    md = (out / "report.html").read_text(encoding="utf-8")
    assert "任务依赖图" in md and "表/字段血缘图" in md and "报告" in md
    # goal 1+5: task deps & task tables
    ts = show_task(out, "t2")
    assert ts["input_slots"][0]["table_id"].endswith("dwd.a") and ts["output_slots"][0][
        "table_id"
    ].endswith("dws.c")
    # goal 2: MDL & join
    mdl = mdl_joins(out, "dwd.a", "dws.c", cfg.defaults)
    assert mdl["relationships"][0]["name"] == "a_c"
    assert (out / "mdl" / "generated" / "wren_project.yml").exists()
    # goal 3: canonical + conflict
    f = show_field(out, "dws.c.total", cfg.defaults)
    assert any(
        c["kind"] == "non_canonical" and c["canonical_field"].endswith("dwd.a.amt")
        for c in f["conflicts"]
    )
    # goal 4: lineage with processing description/expr
    lf = lineage_field(out, "dws.c.total", cfg.defaults, up=3, down=0)
    assert lf["upstream"] and any("SUM" in e["expression"] for e in lf["upstream"])
    # CLI smoke
    r = subprocess.run(
        [sys.executable, "-m", "rockdata.cli", "search", "dws", "--json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0 and "dws.c" in r.stdout
    skill = (
        Path(__file__).resolve().parents[1] / "skills" / "rockdata" / "SKILL.md"
    ).read_text(encoding="utf-8")
    for needle in [
        "rockdata build",
        "rockdata search",
        "rockdata lineage field",
        "rockdata task show",
        "rockdata task deps",
        "rockdata mdl join",
        "rockdata semantic pending --tables",
        "rockdata conflict list",
        "rockdata sql",
    ]:
        assert needle in skill
