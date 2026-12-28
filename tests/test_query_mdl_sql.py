"""Tests for `mdl join` lookups and the read-only `sql` escape hatch."""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.query import QueryError, mdl_joins, sql_query
from tests.test_build import _make_project


def test_mdl_join_and_short_table_error(tmp_path):
    cfg = _make_project(tmp_path)
    ov = cfg.output_dir / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "relationships.yaml").write_text('''relationships:
  - name: a_c
    models: [dwd__a, dws__c]
    join_type: MANY_TO_ONE
    condition: dwd__a.id = dws__c.id
''', encoding="utf-8")
    build(cfg)
    res = mdl_joins(cfg.output_dir, "dwd.a", "dws.c", cfg.defaults)
    assert res["models"] == ["dwd__a", "dws__c"] and res["relationships"][0]["name"] == "a_c"
    assert mdl_joins(cfg.output_dir, "dws.c", "dwd.a", cfg.defaults)["relationships"][0]["condition"] == "dwd__a.id = dws__c.id"
    # ods.b has no metadata columns -> no Wren model
    with pytest.raises(QueryError):
        mdl_joins(cfg.output_dir, "ods.b", "dwd.a", cfg.defaults)


def test_sql_escape_hatch_read_only_validation(tmp_path):
    cfg = _make_project(tmp_path); build(cfg)
    rows = sql_query(cfg.output_dir, "SELECT * FROM v_table_lineage", limit=10)
    assert rows and "from_table_id" in rows[0]
    rows2 = sql_query(cfg.output_dir, "WITH x AS (SELECT 1 AS n) SELECT n FROM x")
    assert rows2 == [{"n": 1}]
    for bad in ["DELETE FROM tasks", "ATTACH DATABASE 'x.db' AS x", "SELECT 1; SELECT 2", "PRAGMA table_info(tasks)"]:
        with pytest.raises(QueryError):
            sql_query(cfg.output_dir, bad)


def test_sql_limit_and_errors(tmp_path):
    cfg = _make_project(tmp_path); build(cfg)
    rows = sql_query(cfg.output_dir, "SELECT task_id, name FROM tasks", limit=1)
    assert len(rows) == 1 and set(rows[0]) == {"task_id", "name"}
    with pytest.raises(QueryError):
        sql_query(cfg.output_dir, "SELECT * FROM no_such_table")
    with pytest.raises(QueryError):
        sql_query(tmp_path, "SELECT 1")  # no snapshot


def test_cli_mdl_join_and_sql(tmp_path, monkeypatch):
    cfg = _make_project(tmp_path)
    ov = cfg.output_dir / "mdl" / "overlay"; ov.mkdir(parents=True, exist_ok=True)
    (ov / "relationships.yaml").write_text('''relationships:
  - name: a_c
    models: [dwd__a, dws__c]
    join_type: MANY_TO_ONE
    condition: dwd__a.id = dws__c.id
''', encoding="utf-8")
    build(cfg)
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(main, ["mdl", "join", "dwd.a", "dws.c", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["models"] == ["dwd__a", "dws__c"]
    assert data["relationships"][0]["condition"] == "dwd__a.id = dws__c.id"

    # text output for a pair without relationships
    result = runner.invoke(main, ["mdl", "join", "dwd.a", "dwd.a"])
    assert result.exit_code == 0, result.output
    assert "dwd__a" in result.output

    # error: table has no Wren model -> exit code 1
    result = runner.invoke(main, ["mdl", "join", "ods.b", "dwd.a"])
    assert result.exit_code == 1
    assert "no Wren model" in result.output

    result = runner.invoke(
        main, ["sql", "WITH x AS (SELECT 1 AS n) SELECT n FROM x", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == [{"n": 1}]

    result = runner.invoke(main, ["sql", "SELECT * FROM v_table_lineage", "--limit", "1"])
    assert result.exit_code == 0, result.output
    assert "from_table_id" in result.output

    result = runner.invoke(main, ["sql", "DELETE FROM tasks"])
    assert result.exit_code == 1
    assert "read-only" in result.output
