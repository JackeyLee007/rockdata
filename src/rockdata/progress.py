"""In-place console progress display for parallel task parsing.

One line per parser thread shows ``T<worker> [current/total] task=<name>``.
On a TTY the block is redrawn in place with ANSI cursor control; log records
written through the console handler are coordinated with the display so
they do not garble it.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from typing import Callable, TextIO

_active_display: "ProgressDisplay | None" = None
_active_lock = threading.Lock()


def get_active_progress() -> "ProgressDisplay | None":
    """Return the progress display currently receiving console output."""
    with _active_lock:
        return _active_display


def set_active_progress(
    display: "ProgressDisplay | None",
) -> "ProgressDisplay | None":
    """Install ``display`` as active and return the previous display."""
    global _active_display
    with _active_lock:
        previous = _active_display
        _active_display = display
        return previous


@dataclass
class _WorkerState:
    index: int
    total: int
    task_name: str


class ProgressDisplay:
    """Per-worker parsing progress rendered in place on a console stream."""

    def __init__(
        self,
        total: int,
        *,
        stream: TextIO | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.total = total
        self.stream = stream if stream is not None else sys.stderr
        if enabled is None:
            enabled = bool(getattr(self.stream, "isatty", lambda: False)())
        self.enabled = enabled
        self._lock = threading.RLock()
        self._workers: dict[int, _WorkerState] = {}
        self._rendered_lines = 0

    def update(
        self, worker_id: int, index: int, total: int, task_name: str
    ) -> None:
        """Record that ``worker_id`` is parsing task ``index`` of ``total``."""
        if not self.enabled:
            return
        with self._lock:
            self._workers[worker_id] = _WorkerState(index, total, task_name)
            self._redraw_locked()

    def write_log(self, emit: Callable[[], None]) -> None:
        """Run a console log emit without corrupting the progress block."""
        if not self.enabled:
            emit()
            return
        with self._lock:
            self._clear_locked()
            try:
                emit()
            finally:
                self._redraw_locked()

    def close(self) -> None:
        """Clear the progress block before regular console output resumes."""
        if not self.enabled:
            return
        with self._lock:
            self._clear_locked()

    @staticmethod
    def _format(worker_id: int, state: _WorkerState) -> str:
        return f"T{worker_id} [{state.index}/{state.total}] task={state.task_name}"

    def _clear_locked(self) -> None:
        if not self._rendered_lines:
            return
        self.stream.write(f"\x1b[{self._rendered_lines}A")
        for _ in range(self._rendered_lines):
            self.stream.write("\x1b[2K\n")
        self.stream.write(f"\x1b[{self._rendered_lines}A")
        self.stream.flush()
        self._rendered_lines = 0

    def _redraw_locked(self) -> None:
        lines = [
            self._format(worker_id, state)
            for worker_id, state in sorted(self._workers.items())
        ]
        if self._rendered_lines:
            self.stream.write(f"\x1b[{self._rendered_lines}A")
        for line in lines:
            self.stream.write(f"\x1b[2K{line}\n")
        if len(lines) < self._rendered_lines:
            for _ in range(len(lines), self._rendered_lines):
                self.stream.write("\x1b[2K\n")
            self.stream.write(f"\x1b[{self._rendered_lines - len(lines)}A")
        self._rendered_lines = len(lines)
        self.stream.flush()
