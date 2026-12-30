import json

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from tests.test_build import _make_project
from tests.test_report import _extract_rockdata


def test_missing_metadata_is_a_visible_build_and_report_warning(tmp_path):
    cfg = _make_project(tmp_path)
    clean = build(cfg)
    assert clean.warnings == []

    (tmp_path / "meta.sql").unlink()
    result = build(cfg)
    assert len(result.warnings) == 1
    assert "metadata path not found" in result.warnings[0]
    assert "meta.sql" in result.warnings[0]

    markdown = (cfg.output_dir / "report.md").read_text(encoding="utf-8")
    html = (cfg.output_dir / "report.html").read_text(encoding="utf-8")
    assert "构建警告" in markdown and result.warnings[0] in markdown
    assert "构建警告" in html and result.warnings[0] in html
    data, _ = _extract_rockdata(html)
    assert data["warnings"] == result.warnings
    assert data["stats"]["warnings"] == 1


def test_malformed_schedule_is_a_visible_cli_and_report_warning(tmp_path):
    cfg = _make_project(tmp_path)
    damaged = tmp_path / "dw" / "damaged.schedule.json"
    damaged.write_text("{not-json", encoding="utf-8")

    result = build(cfg)
    assert result.tasks == 2
    assert any("invalid JSON" in warning and "damaged.schedule.json" in warning for warning in result.warnings)
    assert "damaged.schedule.json" in (cfg.output_dir / "report.md").read_text(
        encoding="utf-8"
    )

    cli = CliRunner().invoke(
        main, ["build", "--config", str(tmp_path / "rockdata.config.yaml")]
    )
    assert cli.exit_code == 0, cli.output
    assert "warnings: 1" in cli.output
    assert "invalid JSON" in cli.output and "damaged.schedule.json" in cli.output


def test_build_json_outputs_counters_warnings_and_paths(tmp_path):
    _make_project(tmp_path)
    cli = CliRunner().invoke(
        main,
        ["build", "--config", str(tmp_path / "rockdata.config.yaml"), "--json"],
    )
    assert cli.exit_code == 0, cli.output
    payload = json.loads(cli.stdout)
    assert "[INFO]" not in cli.stderr
    assert payload["project"] == "demo"
    assert payload["tasks"] == 2
    assert payload["tasks_parsed"] == 2
    assert payload["tasks_reused"] == 0
    assert payload["tables"] == 3
    assert payload["warnings"] == []
    assert payload["outputs"]["snapshot"].endswith("rockdata.db")
    assert payload["outputs"]["report_html"].endswith("report.html")
    assert payload["outputs"]["report_md"].endswith("report.md")
    assert payload["outputs"]["mdl_generated"].endswith("mdl/generated")
    assert payload["outputs"]["mdl_effective"].endswith("mdl/effective")
    assert "project:" not in cli.stdout
