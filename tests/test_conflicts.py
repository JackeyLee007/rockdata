import json
import sqlite3

import yaml
from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.conflicts import detect_conflicts
from rockdata.models import CanonicalDecl, RelationshipDef, SynonymGroup


def _rel(name, models, cond):
    return RelationshipDef(name, models, "MANY_TO_ONE", cond)


def test_join_mismatch_and_orientation_equivalence():
    p = [_rel("p1", ["m1", "m2"], "m1.a = m2.b")]
    same = [_rel("h1", ["m2", "m1"], "m2.b = m1.a")]
    assert detect_conflicts(parsed_relationships=p, human_relationships=same, canonical_decls=[], synonym_groups=[], column_expressions={}) == []
    diff = [_rel("h2", ["m1", "m2"], "m1.a = m2.c")]
    cs = detect_conflicts(parsed_relationships=p, human_relationships=diff, canonical_decls=[], synonym_groups=[], column_expressions={})
    assert [c.kind for c in cs] == ["join_mismatch"] and "m1.a = m2.b" in cs[0].evidence and "m1.a = m2.c" in cs[0].evidence


def test_join_ambiguous_when_multiple_parsed_conditions():
    p = [_rel("p1", ["m1", "m2"], "m1.a = m2.b"), _rel("p2", ["m1", "m2"], "m1.x = m2.y")]
    cs = detect_conflicts(parsed_relationships=p, human_relationships=[], canonical_decls=[], synonym_groups=[], column_expressions={})
    assert [c.kind for c in cs] == ["join_ambiguous"]


def test_canonical_marks_non_canonical_and_missing_canonical():
    decl = CanonicalDecl("ds.cat.s.a.id", ["ds.cat.s.b.id"], "a 是标准")
    cs = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[decl], synonym_groups=[],
        column_expressions={"ds.cat.s.a.id": ["a.id"], "ds.cat.s.b.id": ["b.id"]})
    non = [c for c in cs if c.kind == "non_canonical"]
    assert len(non) == 1 and non[0].canonical_field == "ds.cat.s.a.id" and non[0].column_name == "id"
    syn = [SynonymGroup(["ds.cat.s.x.amt", "ds.cat.s.y.amt"], "同义")]
    cs2 = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[], synonym_groups=syn, column_expressions={})
    assert [c.kind for c in cs2] == ["missing_canonical"] and cs2[0].canonical_field is None


def test_definition_mismatch_within_group():
    syn = [SynonymGroup(["ds.cat.s.a.amt", "ds.cat.s.b.amt"], "同义")]
    decl = CanonicalDecl("ds.cat.s.a.amt", ["ds.cat.s.b.amt"], "标准")
    exprs = {"ds.cat.s.a.amt": ["SUM(x)"], "ds.cat.s.b.amt": ["SUM(y)"]}
    cs = detect_conflicts(parsed_relationships=[], human_relationships=[], canonical_decls=[decl], synonym_groups=syn, column_expressions=exprs)
    kinds = {c.kind for c in cs}
    assert {"non_canonical", "definition_mismatch"} <= kinds


def test_connected_canonical_and_synonym_groups_merge_transitively():
    decl = CanonicalDecl("ds.cat.s.a.id", ["ds.cat.s.b.id"], "A 是标准")
    synonym = SynonymGroup(["ds.cat.s.b.id", "ds.cat.s.c.id"], "B/C 同义")
    cs = detect_conflicts(
        parsed_relationships=[], human_relationships=[], canonical_decls=[decl],
        synonym_groups=[synonym], column_expressions={},
    )
    assert not [c for c in cs if c.kind == "missing_canonical"]
    non = [c for c in cs if c.kind == "non_canonical"]
    assert {c.table_id for c in non} == {"ds.cat.s.b", "ds.cat.s.c"}
    assert all(c.canonical_field == "ds.cat.s.a.id" for c in non)


# --- build integration ---------------------------------------------------------


def _make_project(tmp_path, *, with_overlay: bool):
    src = tmp_path / "dw"

    def task(tid, name, sql, outs, ins):
        p = src / f"{name}.schedule.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "spec": {
                        "nodes": [
                            {
                                "id": tid,
                                "name": name,
                                "script": {"language": "spark-sql", "content": sql},
                                "inputs": {"nodeOutputs": [{"data": x} for x in ins]},
                                "outputs": {"nodeOutputs": [{"data": x} for x in outs]},
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

    task("t1", "a", "INSERT OVERWRITE TABLE dwd.a SELECT id, amt FROM ods.b", ["p.a_out"], [])
    task(
        "t2",
        "c",
        "INSERT OVERWRITE TABLE dws.c SELECT id, SUM(amt) AS total FROM dwd.a GROUP BY id",
        ["p.c_out"],
        ["p.a_out"],
    )
    (tmp_path / "meta.sql").write_text(
        "CREATE TABLE dwd.a (id BIGINT, amt DECIMAL(18,2));"
        " CREATE TABLE dws.c (id BIGINT, total DECIMAL(18,2))",
        encoding="utf-8",
    )
    if with_overlay:
        overlay = tmp_path / "out" / "mdl" / "overlay"
        overlay.mkdir(parents=True)
        (overlay / "canonical.yaml").write_text(
            "canonical_fields:\n"
            "  - field: dwd.a.id\n"
            "    aliases: [dws.c.id]\n"
            "    reason: dwd 侧为标准\n",
            encoding="utf-8",
        )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "  metadata_files: [meta.sql]\n"
        "output_dir: out\n",
        encoding="utf-8",
    )
    from rockdata.config import load_config

    return load_config(tmp_path / "rockdata.config.yaml")


def test_build_writes_mdl_conflicts_and_canonical_flags(tmp_path):
    cfg = _make_project(tmp_path, with_overlay=True)
    r = build(cfg)
    assert r.models == 2 and r.conflicts >= 1

    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    non = conn.execute(
        "select kind, table_id, column_name, canonical_field from conflicts"
        " where kind='non_canonical'"
    ).fetchall()
    assert non == [
        (
            "non_canonical",
            "spark_catalog.spark_catalog.dws.c",
            "id",
            "spark_catalog.spark_catalog.dwd.a.id",
        )
    ]
    a_flags = dict(
        conn.execute(
            "select column_name, is_canonical from columns"
            " where table_id='spark_catalog.spark_catalog.dwd.a'"
        ).fetchall()
    )
    assert a_flags["id"] == 1 and a_flags["amt"] == 0
    assert all(flag == 0 for name, flag in a_flags.items() if name != "id")
    c_flags = dict(
        conn.execute(
            "select column_name, is_canonical from columns"
            " where table_id='spark_catalog.spark_catalog.dws.c'"
        ).fetchall()
    )
    assert c_flags["id"] == 0

    eff = yaml.safe_load(
        (cfg.output_dir / "mdl" / "effective" / "models" / "dwd__a" / "metadata.yml").read_text()
    )
    eff_id = [c for c in eff["columns"] if c["name"] == "id"][0]
    assert eff_id["properties"].get("rockdata_canonical") is True
    gen = yaml.safe_load(
        (cfg.output_dir / "mdl" / "generated" / "models" / "dwd__a" / "metadata.yml").read_text()
    )
    gen_id = [c for c in gen["columns"] if c["name"] == "id"][0]
    assert "rockdata_canonical" not in gen_id["properties"]


def test_build_without_overlay_has_no_conflicts(tmp_path):
    cfg = _make_project(tmp_path, with_overlay=False)
    r = build(cfg)
    assert r.conflicts == 0 and r.models == 2
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    assert conn.execute("select count(*) from conflicts").fetchone()[0] == 0
    assert conn.execute("select count(*) from columns where is_canonical=1").fetchone()[0] == 0


def test_conflict_list_cli(tmp_path):
    cfg = _make_project(tmp_path, with_overlay=True)
    build(cfg)
    config_arg = str(tmp_path / "rockdata.config.yaml")
    runner = CliRunner()

    res = runner.invoke(main, ["conflict", "list", "--config", config_arg])
    assert res.exit_code == 0, res.output
    assert "non_canonical" in res.output
    assert "spark_catalog.spark_catalog.dws.c.id" in res.output

    res_json = runner.invoke(
        main,
        ["conflict", "list", "--config", config_arg, "--kind", "non_canonical", "--json"],
    )
    assert res_json.exit_code == 0, res_json.output
    rows = json.loads(res_json.output)
    assert len(rows) == 1
    assert rows[0]["kind"] == "non_canonical"
    assert rows[0]["table_id"] == "spark_catalog.spark_catalog.dws.c"
    assert rows[0]["column_name"] == "id"
    assert rows[0]["canonical_field"] == "spark_catalog.spark_catalog.dwd.a.id"

    res_other = runner.invoke(
        main, ["conflict", "list", "--config", config_arg, "--kind", "join_mismatch"]
    )
    assert res_other.exit_code == 0, res_other.output
    assert "no conflicts" in res_other.output
