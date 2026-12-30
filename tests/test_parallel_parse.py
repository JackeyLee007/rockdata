"""Tests for concurrent parsing, progress display and parse checkpoint resume."""

from __future__ import annotations

import inspect
import io
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

import rockdata.build as build_module
from rockdata.build import build
from rockdata.cli import main
from rockdata.config import load_config
from rockdata.progress import ProgressDisplay


def _make_tasks_project(tmp_path: Path, count: int = 4):
    src = tmp_path / "dw"
    src.mkdir()
    for i in range(1, count + 1):
        name = chr(ord("a") + i - 1)
        (src / f"{name}.schedule.json").write_text(
            json.dumps(
                {
                    "spec": {
                        "nodes": [
                            {
                                "id": f"t{i}",
                                "name": name,
                                "script": {
                                    "language": "spark-sql",
                                    "content": (
                                        f"INSERT OVERWRITE TABLE dwd.{name} "
                                        f"SELECT id FROM ods.src{i}"
                                    ),
                                },
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
    (tmp_path / "rockdata.config.yaml").write_text(
        "project:\n"
        "  name: demo\n"
        "sources:\n"
        "  dataworks_dirs: [dw]\n"
        "output_dir: out\n",
        encoding="utf-8",
    )
    return load_config(tmp_path / "rockdata.config.yaml")


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:  # pragma: no cover - tiny stub
        return True


def test_build_default_workers_is_ten_and_cli_option():
    assert inspect.signature(build).parameters["workers"].default == 10
    result = CliRunner().invoke(main, ["build", "--help"])
    assert result.exit_code == 0
    assert "--workers" in result.output
    assert "10" in result.output


def test_build_parses_tasks_concurrently(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 4)
    real = build_module.parse_task_sql
    lock = threading.Lock()
    state = {"active": 0, "max_active": 0}
    threads: set[int] = set()

    def slow_parse(*args, **kwargs):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            threads.add(threading.get_ident())
        try:
            time.sleep(0.05)
            return real(*args, **kwargs)
        finally:
            with lock:
                state["active"] -= 1

    monkeypatch.setattr(build_module, "parse_task_sql", slow_parse)

    result = build(cfg, workers=4)

    assert result.tasks_parsed == 4
    assert state["max_active"] >= 2
    assert len(threads) >= 2


def test_progress_display_redraws_each_worker_in_place():
    stream = _FakeTTY()
    display = ProgressDisplay(total=4, stream=stream)

    display.update(1, 1, 4, "a")
    display.update(2, 2, 4, "b")
    first = stream.getvalue()
    assert "T1 [1/4] task=a" in first
    assert "T2 [2/4] task=b" in first

    stream.seek(0)
    stream.truncate(0)
    display.update(1, 3, 4, "c")
    second = stream.getvalue()
    assert "T1 [3/4] task=c" in second
    assert "T2 [2/4] task=b" in second
    # Redraw moves the cursor back up over both worker lines.
    assert "\x1b[2A" in second
    display.close()


def test_progress_display_disabled_without_tty():
    stream = io.StringIO()
    display = ProgressDisplay(total=2, stream=stream)
    display.update(1, 1, 2, "a")
    display.close()
    assert stream.getvalue() == ""


def test_build_renders_progress_to_tty_console(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 3)
    fake_stderr = _FakeTTY()
    monkeypatch.setattr("sys.stderr", fake_stderr)

    build(cfg, workers=2)

    output = fake_stderr.getvalue()
    assert "T1 [" in output or "T2 [" in output
    assert "/2]" in output
    assert "/3]" not in output
    assert "task=" in output
    assert "\x1b[" in output
    assert "[INFO]" not in output


def test_interrupted_build_resumes_from_saved_checkpoint(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 3)
    db_path = cfg.output_dir / "rockdata.db"
    real = build_module.parse_task_sql
    calls: list[str] = []
    fail_second = {"armed": True}

    def flaky_parse(*args, **kwargs):
        calls.append("call")
        if fail_second["armed"] and len(calls) >= 2:
            raise RuntimeError("simulated interruption")
        return real(*args, **kwargs)

    monkeypatch.setattr(build_module, "parse_task_sql", flaky_parse)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        build(cfg, workers=1)

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM source_cache").fetchone()[0] == 1
        progress = conn.execute(
            "SELECT worker, task_index, total_tasks, task_name FROM parse_progress"
        ).fetchall()
    finally:
        conn.close()
    assert progress == [("T1", 1, 3, "a")]

    # Restart: the completed first task is reused and parsing continues at task 2.
    fail_second["armed"] = False
    reparsed: list[str] = []

    def counting_parse(sql, *args, **kwargs):
        reparsed.append(sql)
        return real(sql, *args, **kwargs)

    monkeypatch.setattr(build_module, "parse_task_sql", counting_parse)
    result = build(cfg, workers=1)

    assert result.tasks_parsed == 2
    assert result.tasks_reused == 1
    assert len(reparsed) == 2
    assert not any("dwd.a" in sql for sql in reparsed)
    assert any("dwd.b" in sql for sql in reparsed)
    assert any("dwd.c" in sql for sql in reparsed)
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM source_cache").fetchone()[0] == 3
        rows = conn.execute(
            "SELECT worker, task_index, total_tasks, task_name FROM parse_progress"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [("T1", 2, 2, "c")]


def test_multithread_build_suppresses_console_logs_but_writes_file(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 3)
    fake_stderr = _FakeTTY()
    monkeypatch.setattr("sys.stderr", fake_stderr)

    build(cfg, workers=2, log_level="DEBUG")

    stderr = fake_stderr.getvalue()
    assert "[INFO]" not in stderr
    assert "[DEBUG]" not in stderr
    assert "starting build" not in stderr
    assert "T1 [" in stderr or "T2 [" in stderr

    log_file = cfg.output_dir / "logs" / "rockdata.log"
    content = log_file.read_text(encoding="utf-8")
    assert "[INFO]" in content
    assert "processing task" in content


def test_tasks_are_partitioned_evenly_across_workers(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 6)
    real = build_module.parse_task_sql
    lock = threading.Lock()
    per_thread: dict[int, list[str]] = {}

    def tracked_parse(sql, *args, **kwargs):
        with lock:
            per_thread.setdefault(threading.get_ident(), []).append(sql)
        time.sleep(0.03)
        return real(sql, *args, **kwargs)

    fake_stderr = _FakeTTY()
    monkeypatch.setattr("sys.stderr", fake_stderr)
    monkeypatch.setattr(build_module, "parse_task_sql", tracked_parse)

    result = build(cfg, workers=3)

    assert result.tasks_parsed == 6
    assert len(per_thread) == 3
    assert sorted(len(tasks) for tasks in per_thread.values()) == [2, 2, 2]
    all_sql = [sql for tasks in per_thread.values() for sql in tasks]
    assert len(set(all_sql)) == 6
    output = fake_stderr.getvalue()
    assert "/2]" in output
    assert "/6]" not in output


def test_multithread_build_routes_sqlglot_warnings_to_log_file(tmp_path, monkeypatch):
    cfg = _make_tasks_project(tmp_path, 2)
    real = build_module.parse_task_sql

    def noisy_parse(sql, *args, **kwargs):
        logging.getLogger("sqlglot").warning("sqlglot unsupported syntax warning")
        return real(sql, *args, **kwargs)

    fake_stderr = _FakeTTY()
    monkeypatch.setattr("sys.stderr", fake_stderr)
    monkeypatch.setattr(build_module, "parse_task_sql", noisy_parse)

    build(cfg, workers=2)

    assert "sqlglot unsupported syntax warning" not in fake_stderr.getvalue()
    log_file = cfg.output_dir / "logs" / "rockdata.log"
    content = log_file.read_text(encoding="utf-8")
    assert "sqlglot unsupported syntax warning" in content
    assert "sqlglot" in content


def test_cli_multithread_build_keeps_console_clear(tmp_path):
    _make_tasks_project(tmp_path, 3)
    result = CliRunner().invoke(
        main,
        [
            "build",
            "--config",
            str(tmp_path / "rockdata.config.yaml"),
            "--workers",
            "2",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "[INFO]" not in result.stderr
    log_file = tmp_path / "out" / "logs" / "rockdata.log"
    assert "processing task" in log_file.read_text(encoding="utf-8")


def test_cli_build_accepts_workers(tmp_path):
    cfg = _make_tasks_project(tmp_path, 2)
    result = CliRunner().invoke(
        main,
        [
            "build",
            "--config",
            str(tmp_path / "rockdata.config.yaml"),
            "--workers",
            "2",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["tasks_parsed"] == 2
