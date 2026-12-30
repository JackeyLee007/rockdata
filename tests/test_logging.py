"""Tests for logging configuration, formatting and build progress logs."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from click.testing import CliRunner

from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from rockdata.logging import configure_logging, task_location


def _write_task(source_dir: Path, rel_path: str, task_id: str, name: str, sql: str) -> Path:
    path = source_dir / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "spec": {
                    "nodes": [
                        {
                            "id": task_id,
                            "name": name,
                            "script": {"language": "spark-sql", "content": sql},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _make_nested_project(tmp_path: Path) -> Path:
    src = tmp_path / "dw"
    _write_task(
        src,
        "DataStudio/DATAWORKS_PROJECT/手动业务流程/1/foo.schedule.json",
        "t1",
        "foo",
        "INSERT OVERWRITE TABLE dwd.a SELECT id FROM ods.b",
    )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "output_dir: out\n",
        encoding="utf-8",
    )
    return tmp_path / "rockdata.config.yaml"


def test_config_logging_defaults_and_overrides(tmp_path):
    config_path = tmp_path / "rockdata.config.yaml"
    config_path.write_text(
        "project:\n  name: demo\noutput_dir: out\n",
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.logging.level == "INFO"
    assert cfg.logging.file == "logs/rockdata.log"
    assert cfg.logging.console is True
    assert cfg.logging.format is None

    config_path.write_text(
        "project:\n"
        "  name: demo\n"
        "output_dir: out\n"
        "logging:\n"
        "  level: DEBUG\n"
        "  file: custom/app.log\n"
        "  console: false\n"
        '  format: "%(levelname)s|%(message)s"\n',
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.logging.level == "DEBUG"
    assert cfg.logging.file == "custom/app.log"
    assert cfg.logging.console is False
    assert cfg.logging.format == "%(levelname)s|%(message)s"


def test_task_location_extracts_workflow_and_directory():
    class _Task:
        path = "DataStudio/DATAWORKS_PROJECT/手动业务流程/1/foo.schedule.json"

    assert task_location(_Task()) == (
        "手动业务流程",
        "DataStudio/DATAWORKS_PROJECT/手动业务流程/1",
    )

    class _FlatTask:
        path = "foo.schedule.json"

    assert task_location(_FlatTask()) == ("", ".")


def test_configure_logging_writes_console_and_file_with_pattern(tmp_path, capsys):
    config_path = _make_nested_project(tmp_path)
    cfg = load_config(config_path)
    configure_logging(cfg)

    logging.getLogger("rockdata.build").info("hello logging")

    captured = capsys.readouterr()
    assert "hello logging" in captured.err

    log_file = cfg.output_dir / "logs" / "rockdata.log"
    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "hello logging" in content

    line = next(
        line for line in content.splitlines() if "hello logging" in line
    )
    assert re.match(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[INFO\] "
        r"rockdata\.build\.test_configure_logging_writes_console_and_file_with_pattern "
        r"\(test_logging\.py:\d+\) - hello logging$",
        line,
    ), line


def test_configure_logging_respects_console_off_and_custom_format(tmp_path, capsys):
    config_path = _make_nested_project(tmp_path)
    config_path.write_text(
        "project:\n"
        "  name: demo\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "output_dir: out\n"
        "logging:\n"
        "  console: false\n"
        '  format: "%(levelname)s|%(message)s"\n',
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    configure_logging(cfg, level="DEBUG")

    logger = logging.getLogger("rockdata.build")
    logger.debug("debug hidden?")
    logging.getLogger("rockdata").info("custom line")

    captured = capsys.readouterr()
    assert "custom line" not in captured.err
    content = (cfg.output_dir / "logs" / "rockdata.log").read_text(encoding="utf-8")
    assert "INFO|custom line" in content
    assert "DEBUG|debug hidden?" in content


def test_build_logs_task_details_and_reused_mode(tmp_path):
    config_path = _make_nested_project(tmp_path)
    cfg = load_config(config_path)

    first = build(cfg)
    assert first.tasks == 1

    log_file = cfg.output_dir / "logs" / "rockdata.log"
    content = log_file.read_text(encoding="utf-8")
    task_line = next(line for line in content.splitlines() if "task=foo" in line)
    assert "task=foo" in task_line
    assert "id=t1" in task_line
    assert "type=spark-sql" in task_line
    assert "workflow=手动业务流程" in task_line
    assert "dir=DataStudio/DATAWORKS_PROJECT/手动业务流程/1" in task_line
    assert "mode=parsed" in task_line

    second = build(cfg)
    assert second.tasks_reused == 1
    content = log_file.read_text(encoding="utf-8")
    assert "task=foo" in content and "mode=reused" in content


def test_cli_build_log_options_and_json_stdout(tmp_path, monkeypatch):
    config_path = _make_nested_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    custom_log = tmp_path / "cli.log"

    result = CliRunner().invoke(
        main,
        [
            "build",
            "--json",
            "--workers",
            "1",
            "--log-level",
            "DEBUG",
            "--log-file",
            str(custom_log),
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["tasks"] == 1
    assert custom_log.is_file()
    content = custom_log.read_text(encoding="utf-8")
    assert "task=foo" in content
    assert "[DEBUG]" in content
    assert "processing task" in result.stderr
