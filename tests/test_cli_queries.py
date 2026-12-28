"""CLI tests for the domain query subcommands (table/field/lineage/task)."""

from __future__ import annotations

import json

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from tests.test_build import _make_project


def _built_project(tmp_path, monkeypatch):
    cfg = _make_project(tmp_path)
    build(cfg)
    monkeypatch.chdir(tmp_path)
    return cfg


def test_main_help_lists_query_groups():
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    for group in ("table", "field", "lineage", "task"):
        assert group in result.output


def test_table_show_json(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["table", "show", "dwd.a", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [c["column_name"] for c in data["columns"]] == ["id", "amt"]
    assert data["producing_tasks"][0]["task_id"] == "t1"
    assert [t["task_id"] for t in data["consuming_tasks"]] == ["t2"]


def test_table_show_text(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["table", "show", "dwd.a"])
    assert result.exit_code == 0, result.output
    assert "dwd.a" in result.output and "amt" in result.output


def test_field_show_json(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["field", "show", "dwd.a.amt", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["field"]["field"].endswith("dwd.a.amt")
    assert data["field"]["data_type"].startswith("DECIMAL")


def test_lineage_field_json(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(
        main, ["lineage", "field", "dws.c.total", "--up", "3", "--json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["root"].endswith("dws.c.total")
    assert data["downstream"] == []
    assert any("SUM" in e["expression"] for e in data["upstream"])


def test_lineage_table_json(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["lineage", "table", "dwd.a", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert any(e["from_table_id"].endswith("ods.b") for e in data["upstream"])
    assert any(e["to_table_id"].endswith("dws.c") for e in data["downstream"])


def test_task_show_and_deps_json(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    runner = CliRunner()
    result = runner.invoke(main, ["task", "show", "t2", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["input_slots"][0]["table_id"].endswith("dwd.a")
    assert data["input_slots"][0]["upstream_task_id"] == "t1"
    assert data["output_slots"][0]["table_id"].endswith("dws.c")

    result = runner.invoke(main, ["task", "deps", "t2", "--up", "2", "--json"])
    assert result.exit_code == 0, result.output
    deps = json.loads(result.output)
    assert deps["upstream"][0]["from_task_id"] == "t1"
    assert deps["downstream"] == []


def test_task_deps_direction_down(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(
        main, ["task", "deps", "t2", "--direction", "down", "--json"]
    )
    assert result.exit_code == 0, result.output
    deps = json.loads(result.output)
    assert deps["upstream"] == [] and deps["downstream"] == []


def test_missing_table_exit_code(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["table", "show", "nope.missing", "--json"])
    assert result.exit_code != 0
    assert "not found" in result.output


def test_invalid_table_ref_is_clean_error(tmp_path, monkeypatch):
    _built_project(tmp_path, monkeypatch)
    result = CliRunner().invoke(main, ["table", "show", "not-a-table-ref", "--json"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
