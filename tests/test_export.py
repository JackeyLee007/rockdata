import json
import sqlite3

import pytest

from rockdata.build import build
from rockdata.export import export_cypher, export_json
from tests.test_build import _make_project


def test_exports_json_and_cypher(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    # inject a quote to verify escaping
    json_path = export_json(cfg.output_dir)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert {
        "tasks",
        "task_deps",
        "tables",
        "columns",
        "table_lineage",
        "column_lineage",
    } <= set(data)
    assert any(t["task_id"] == "t1" for t in data["tasks"])
    paths = export_cypher(cfg.output_dir)
    names = {p.name for p in paths}
    assert {"neo4j_tasks.cypher", "neo4j_lineage.cypher"} <= names
    tasks_cy = (cfg.output_dir / "exports" / "neo4j_tasks.cypher").read_text(
        encoding="utf-8"
    )
    assert "MERGE (t:Task" in tasks_cy and "TASK_DEPENDS" in tasks_cy and "'t1'" in tasks_cy
    lin_cy = (cfg.output_dir / "exports" / "neo4j_lineage.cypher").read_text(
        encoding="utf-8"
    )
    assert "MERGE (t:Table" in lin_cy and "COLUMN_LINEAGE" in lin_cy and "TABLE_LINEAGE" in lin_cy


def test_cypher_escapes_quotes_and_specials(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    conn = sqlite3.connect(cfg.output_dir / "rockdata.db")
    conn.execute(
        "UPDATE tables SET description = ? WHERE name = 'a'",
        ("O'Brien's\nline\\two\ttab",),
    )
    conn.commit()
    conn.close()

    json_path = export_json(cfg.output_dir)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert any(t["description"] == "O'Brien's\nline\\two\ttab" for t in data["tables"])

    export_cypher(cfg.output_dir)
    lin_cy = (cfg.output_dir / "exports" / "neo4j_lineage.cypher").read_text(
        encoding="utf-8"
    )
    # single quote, backslash, newline and tab must be escaped
    assert "O\\'Brien\\'s\\nline\\\\two\\ttab" in lin_cy
    # no unescaped quote/newline leaked into the literal
    assert "O'Brien" not in lin_cy
    tasks_cy = (cfg.output_dir / "exports" / "neo4j_tasks.cypher").read_text(
        encoding="utf-8"
    )
    assert "O'Brien" not in tasks_cy


def test_json_export_has_all_graph_tables(tmp_path):
    cfg = _make_project(tmp_path)
    build(cfg)
    json_path = export_json(cfg.output_dir)
    assert json_path == cfg.output_dir / "exports" / "graph.json"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert set(data) == {
        "tasks",
        "task_slots",
        "task_deps",
        "tables",
        "columns",
        "table_lineage",
        "column_lineage",
        "conflicts",
        "unparsed_sql",
    }
    # read-only mode: exporting a missing snapshot fails instead of creating a db
    with pytest.raises(sqlite3.OperationalError):
        export_json(tmp_path / "missing-out")
    assert not (tmp_path / "missing-out" / "rockdata.db").exists()
    assert all(isinstance(v, list) for v in data.values())
