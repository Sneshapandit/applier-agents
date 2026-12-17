"""Small helpers: logging with Discovery details redacted, and a run lock."""
from __future__ import annotations

import logging
import re
import os
from pathlib import Path

from core.identity import redact_discovery


class _RedactFilter(logging.Filter):
    """Blank out Discovery-account details in every log line."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_discovery(record.getMessage())
        record.args = ()
        return True


def setup_logging(level: str = "INFO", log_file: str | Path | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for h in handlers:
        h.addFilter(_RedactFilter())
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers, force=True)


class RunLock:
    """Stops two runs from overlapping (e.g. a missed run plus the next one)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise SystemExit(f"Another run is in progress (lock file {self.path}). Delete it if no run is active.")
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def age_hours(label: str) -> float | None:
    """'45m' -> 0.75, '5h' -> 5, '2d' -> 48, '1w' -> 168. None if unknown."""
    m = re.fullmatch(r"\s*(\d+)\s?(mo|yr|m|h|d|w)\s*", label or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * {"m": 1 / 60, "h": 1, "d": 24, "w": 168, "mo": 720, "yr": 8760}[unit]
