"""Append-only progress events for the local pipeline UI.

The JSONL file is intentionally independent of Langfuse and of the durable
timing ledger: the web app can tail it while a run is still executing, and a
second process can read it without importing the pipeline.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from pathlib import Path
import threading


_path: ContextVar[Path | None] = ContextVar("ozon_progress_path", default=None)
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def configure(path) -> object:
    """Route progress events for the current context to *path*."""
    return _path.set(Path(path) if path is not None else None)


def reset(token) -> None:
    _path.reset(token)


@contextmanager
def capture(path):
    """Configure progress for one thread/task and restore it afterwards."""
    token = configure(path)
    try:
        yield
    finally:
        reset(token)


def emit(event: str, **fields) -> None:
    """Best-effort append; a broken progress file must never fail a run."""
    path = _path.get()
    if path is None:
        return
    record = {"event": event, "at": _now()}
    record.update(fields)
    try:
        payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab") as handle:
                handle.write(payload)
    except OSError:
        pass
