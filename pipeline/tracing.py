"""Langfuse spans for one invocation. Call sites supply explicit diagnostic fields."""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import os
import sys


_current = ContextVar("ozon_trace_observation", default=None)


def _warn(stage, error):
    # SDK exceptions can contain a URL, headers or pieces of a failed request.
    print(f"Langfuse {stage}: {type(error).__name__}", file=sys.stderr)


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
        _warn("init", error)
        return None


def annotate(**fields):
    span = _current.get()
    if span is not None:
        try:
            span.update(**fields)
        except Exception as error:
            _warn("update", error)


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
        _warn("start", error)
        return None


@contextmanager
def _scope(parent, name, **fields):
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
                _warn("end", error)


def observation(name, *, as_type="span", **fields):
    return _scope(_current.get(), name, as_type=as_type, **fields)


@contextmanager
def trace_run(command, root, *, metadata=None):
    client = _client()
    if client is None:
        yield None
        return
    # Link repeated invocations of a local archive without exporting its filesystem path.
    archive_id = hashlib.sha256(os.fsencode(os.path.abspath(root))).hexdigest()[:32]
    summary = dict(metadata or {}, archive_id=archive_id)
    try:
        with _scope(client, f"ozon.{command}", as_type="agent", metadata=summary, input={"command": command}) as span:
            trace_id = span.trace_id if span is not None else None
            if trace_id:
                print(f"Langfuse trace ID: {trace_id}", file=sys.stderr, flush=True)
            yield trace_id
    finally:
        try:
            client.flush()
        except Exception as error:
            _warn("flush", error)
