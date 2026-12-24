"""Centralized logging configuration with rotating file logs and UI callbacks."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, List, Optional

LOG_DIR = Path.home() / ".ssd_master_recovery" / "logs"


class CallbackLogHandler(logging.Handler):
    """Forwards formatted log lines to a GUI listener or in-memory ring buffer."""

    def __init__(self, callback: Optional[Callable[[str, str], None]] = None, max_lines: int = 2000):
        super().__init__()
        self._callback = callback
        self._max_lines = max_lines
        self.lines: List[tuple[str, str]] = []

    def set_callback(self, callback: Optional[Callable[[str, str], None]]) -> None:
        self._callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            level = record.levelname
            self.lines.append((level, msg))
            if len(self.lines) > self._max_lines:
                self.lines = self.lines[-self._max_lines:]
            if self._callback:
                self._callback(level, msg)
        except Exception:
            self.handleError(record)


_ui_handler: Optional[CallbackLogHandler] = None
_initialized = False


def get_log_file_path() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR / "recovery.log"


def setup_logging(level: int = logging.INFO) -> CallbackLogHandler:
    global _ui_handler, _initialized
    root = logging.getLogger("ssd_recovery")
    root.setLevel(level)

    if _initialized and _ui_handler is not None:
        return _ui_handler

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    try:
        log_file = get_log_file_path()
        file_handler = RotatingFileHandler(
            log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        file_handler.setLevel(level)
        root.addHandler(file_handler)
    except OSError:
        pass

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    console_handler.setLevel(logging.WARNING)
    root.addHandler(console_handler)

    _ui_handler = CallbackLogHandler()
    _ui_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
    _ui_handler.setLevel(level)
    root.addHandler(_ui_handler)

    _initialized = True
    root.info("Logging initialized (file: %s)", get_log_file_path())
    return _ui_handler


def get_ui_log_handler() -> CallbackLogHandler:
    if _ui_handler is None:
        return setup_logging()
    return _ui_handler
