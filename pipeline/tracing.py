"""Langfuse spans and opt-in local timing for one invocation."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

from . import progress


_current = ContextVar("ozon_trace_observation", default=None)
_timing_session = ContextVar("ozon_timing_session", default=None)
_timing_current = ContextVar("ozon_timing_current", default=None)

_LOCAL_METADATA_KEYS = {
    "archive_id", "analysis", "renderer", "review_retries", "request_review", "sample_id", "variant",
    "cache_state", "cache_snapshot_id", "code_version", "scenario_id", "purpose", "card_kind", "kind",
    "card_number", "call_kind", "template_sha256", "image_count", "operation_mode", "operation_request_count",
    "http_status", "download_http_status", "cache_status", "reader", "region", "attempt", "status",
    "operation_key", "http_method", "retry_after",
}
_LOCAL_FIELD_KEYS = {"as_type", "model"}


def _warn(stage, error):
    # SDK exceptions can contain a URL, headers or pieces of a failed request.
    print(f"{stage}: {type(error).__name__}", file=sys.stderr)


def _safe(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float, bool)) for item in value):
        return list(value)
    return None


def _clean(mapping, allowed=None):
    result = {}
    for key, value in (mapping or {}).items():
        if allowed is not None and key not in allowed:
            continue
        cleaned = _safe(value)
        if cleaned is not None:
            result[key] = cleaned
    return result


@dataclass
class _TimingSession:
    path: Path
    command: str
    run_id: str
    archive_id: str
    metadata: dict
    lock: threading.Lock = field(default_factory=threading.Lock)

    def write(self, record):
        try:
            payload = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("ab") as handle:
                    handle.write(payload)
        except Exception as error:
            _warn("Timing write", error)


@dataclass
class _TimingFrame:
    span_id: str
    parent_span_id: str | None
    attributes: dict


def tracing_disabled():
    return os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() in {"false", "0", "off", "no"}


def _client():
    if tracing_disabled():
        return None
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return None
    try:
        from langfuse import Langfuse
        return Langfuse()
    except Exception as error:
        _warn("Langfuse init", error)
        return None


def timing_annotate(**fields):
    """Add allowlisted diagnostics only to the current local timing span."""
    frame = _timing_current.get()
    if frame is not None:
        metadata = fields.get("metadata")
        if isinstance(metadata, dict):
            frame.attributes.update(_clean(metadata, _LOCAL_METADATA_KEYS))
        for key in ("http_status", "operation_request_count", "cache_status"):
            if key in fields and _safe(fields[key]) is not None:
                frame.attributes[key] = fields[key]


def annotate(**fields):
    span = _current.get()
    if span is not None:
        try:
            span.update(**fields)
        except Exception as error:
            _warn("Langfuse update", error)
    timing_annotate(**fields)


def _start(parent, name, fields):
    if parent is None:
        return None
    try:
        if fields.get("as_type") == "agent":
            from opentelemetry import trace
            # An instrumented caller may own a span. Each CLI invocation has its own trace ID.
            with trace.use_span(trace.INVALID_SPAN):
                return parent.start_observation(name=name, **fields)
        return parent.start_observation(name=name, **fields)
    except Exception as error:
        _warn("Langfuse start", error)
        return None


@contextmanager
def timing_span(name, *, card_kind=None, operation_key=None, cache_status=None, **attributes):
    """Record a local-only span when trace_run configured a timing path."""
    session = _timing_session.get()
    if session is None:
        yield
        return
    parent = _timing_current.get()
    initial = _clean(attributes)
    if card_kind is not None:
        initial["card_kind"] = card_kind
    if operation_key is not None:
        initial["operation_key"] = operation_key
    if cache_status is not None:
        initial["cache_status"] = cache_status
    frame = _TimingFrame(uuid.uuid4().hex, parent.span_id if parent else None, initial)
    token = _timing_current.set(frame)
    started = time.perf_counter_ns()
    start_utc = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    progress.emit("span.start", span_id=frame.span_id, parent_span_id=frame.parent_span_id, name=name,
                  start_utc=start_utc, run_id=session.run_id, attributes=dict(frame.attributes))
    status, error_type = "ok", None
    try:
        yield
    except BaseException as error:
        status, error_type = "error", type(error).__name__
        raise
    finally:
        duration_ms = (time.perf_counter_ns() - started) / 1_000_000
        _timing_current.reset(token)
        record = {
            "schema_version": 1,
            "run_id": session.run_id,
            "archive_id": session.archive_id,
            "span_id": frame.span_id,
            "parent_span_id": frame.parent_span_id,
            "name": name,
            "start_utc": start_utc,
            "duration_ms": round(duration_ms, 3),
            "status": status,
            "error_type": error_type,
            "attributes": frame.attributes,
        }
        if frame.parent_span_id is None:
            record["command"] = session.command
            record["metadata"] = session.metadata
        session.write(record)
        progress.emit("span.end", span_id=frame.span_id, parent_span_id=frame.parent_span_id, name=name,
                      start_utc=start_utc, duration_ms=record["duration_ms"], status=status,
                      error_type=error_type, attributes=dict(frame.attributes), run_id=session.run_id)


def _observation_local_fields(fields):
    result = _clean({key: fields[key] for key in _LOCAL_FIELD_KEYS if key in fields})
    metadata = fields.get("metadata")
    if isinstance(metadata, dict):
        result.update(_clean(metadata, _LOCAL_METADATA_KEYS))
    return result


@contextmanager
def _scope(parent, name, **fields):
    with timing_span(name, **_observation_local_fields(fields)):
        span = _start(parent, name, fields)
        token = _current.set(span)
        try:
            yield span
        except BaseException as error:
            annotate(level="ERROR", status_message=type(error).__name__)
            raise
        finally:
            _current.reset(token)
            if span is not None:
                try:
                    span.end()
                except Exception as error:
                    _warn("Langfuse end", error)


def observation(name, *, as_type="span", **fields):
    return _scope(_current.get(), name, as_type=as_type, **fields)


@contextmanager
def trace_run(command, root, *, metadata=None, timing_path=None, timing_metadata=None, progress_path=None):
    """Trace one invocation; local timing remains active when Langfuse is disabled."""
    archive_id = hashlib.sha256(os.fsencode(os.path.abspath(root))).hexdigest()[:32]
    session = None
    token = None
    if timing_path is not None:
        summary = _clean(metadata, _LOCAL_METADATA_KEYS)
        summary.update(_clean(timing_metadata, _LOCAL_METADATA_KEYS))
        summary["archive_id"] = archive_id
        session = _TimingSession(Path(timing_path), command, uuid.uuid4().hex, archive_id, summary)
        token = _timing_session.set(session)
    progress_token = progress.configure(progress_path)
    client = None
    try:
        with timing_span("langfuse.initialize"):
            client = _client()
        summary = dict(metadata or {}, archive_id=archive_id)
        with _scope(client, f"ozon.{command}", as_type="agent", metadata=summary,
                    input={"command": command}) as span:
            trace_id = span.trace_id if span is not None else None
            if trace_id:
                print(f"Langfuse trace ID: {trace_id}", file=sys.stderr, flush=True)
            yield trace_id
    finally:
        if client is not None:
            with timing_span("langfuse.flush"):
                try:
                    client.flush()
                except Exception as error:
                    _warn("Langfuse flush", error)
        progress.reset(progress_token)
        if token is not None:
            _timing_session.reset(token)
