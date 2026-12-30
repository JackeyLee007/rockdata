"""Logging setup and task-location helpers for rockdata.

All rockdata loggers live under the ``rockdata`` logger. Logs go to stderr
(keeping ``--json`` stdout clean) and to a log file under the output
directory by default. The default format carries timestamp, level, logger
name, method name and file/line information.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from rockdata.progress import get_active_progress

if TYPE_CHECKING:  # pragma: no cover - typing only
    from rockdata.config import Config
    from rockdata.models import TaskRecord

LOGGER_NAME = "rockdata"

DEFAULT_FORMAT = (
    "%(asctime)s [%(levelname)s] %(name)s.%(funcName)s "
    "(%(filename)s:%(lineno)d) - %(message)s"
)
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class _ConsoleHandler(logging.StreamHandler):
    """StreamHandler that redraws the active progress block around records."""

    def emit(self, record: logging.LogRecord) -> None:
        display = get_active_progress()
        if display is not None and display.enabled:
            display.write_log(lambda: super(_ConsoleHandler, self).emit(record))
        else:
            super().emit(record)


def configure_logging(
    config: Config,
    *,
    level: str | None = None,
    log_file: Path | str | None = None,
    console: bool | None = None,
) -> logging.Logger:
    """Configure the ``rockdata`` logger from config and CLI overrides.

    ``log_file`` overrides the configured log file path; a relative override
    is resolved against the current working directory. Without an override,
    a relative configured path is resolved against ``config.output_dir``.
    ``console`` overrides the configured console toggle (e.g. to keep logs
    out of the console while a progress display refreshes).
    """
    log_config = config.logging
    resolved_level = (level or log_config.level or "INFO").upper()
    numeric_level = getattr(logging, resolved_level, None)
    if not isinstance(numeric_level, int):
        raise ValueError(f"invalid log level: {resolved_level}")

    logger = logging.getLogger(LOGGER_NAME)
    # sqlglot logs parser fallbacks through its own logger; route it through
    # the same handlers so it follows the console/file policy instead of
    # leaking warnings to stderr via logging's lastResort handler.
    managed_loggers = [logger, logging.getLogger("sqlglot")]
    closed: set[int] = set()
    for target_logger in managed_loggers:
        for handler in list(target_logger.handlers):
            target_logger.removeHandler(handler)
            if id(handler) not in closed:
                closed.add(id(handler))
                try:
                    handler.close()
                except Exception:  # pragma: no cover - best-effort cleanup
                    pass
        target_logger.setLevel(numeric_level)
        target_logger.propagate = False

    formatter = logging.Formatter(
        log_config.format or DEFAULT_FORMAT, datefmt=DATE_FORMAT
    )

    handlers: list[logging.Handler] = []
    console_enabled = log_config.console if console is None else console
    if console_enabled:
        stream_handler = _ConsoleHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        handlers.append(stream_handler)

    target: Path | None
    if log_file is not None:
        target = Path(log_file)
    elif log_config.file:
        target = Path(log_config.file)
        if not target.is_absolute():
            target = config.output_dir / target
    else:
        target = None

    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(target, encoding="utf-8")
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)

    for target_logger in managed_loggers:
        for handler in handlers:
            target_logger.addHandler(handler)

    return logger


def task_location(task: TaskRecord) -> tuple[str, str]:
    """Derive ``(workflow, directory)`` from a task's relative export path.

    For DataWorks exports the workflow is the first directory component
    under ``DATAWORKS_PROJECT``; the directory is the path of the task
    file's parent relative to the export source directory. Paths without a
    ``DATAWORKS_PROJECT`` marker fall back to the first directory segment
    as the workflow.
    """
    path = PurePosixPath(str(task.path).replace("\\", "/"))
    parent = path.parent
    directory = parent.as_posix() if parent.parts else "."
    parts = list(parent.parts)
    workflow = ""
    if "DATAWORKS_PROJECT" in parts:
        index = parts.index("DATAWORKS_PROJECT")
        if index + 1 < len(parts):
            workflow = parts[index + 1]
    elif parts:
        workflow = parts[0]
    return workflow, directory
