"""Non-PII request correlation context and lock/slow-query saturation counters."""

from __future__ import annotations

from contextvars import ContextVar
import re
import threading
import uuid

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
request_id_var: ContextVar[str | None] = ContextVar("alphazee_request_id", default=None)

_METRICS_LOCK = threading.Lock()
_METRICS = {
    "transient_db_errors": 0,
    "slow_db_queries": 0,
    "cache_fallbacks": 0,
}


def resolve_request_id(header_value: str | None) -> str:
    if header_value:
        candidate = header_value.strip()
        if _REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
    return uuid.uuid4().hex


def record_transient_db_error() -> None:
    with _METRICS_LOCK:
        _METRICS["transient_db_errors"] += 1


def record_slow_db_query() -> None:
    with _METRICS_LOCK:
        _METRICS["slow_db_queries"] += 1


def record_cache_fallback() -> None:
    with _METRICS_LOCK:
        _METRICS["cache_fallbacks"] += 1


def get_runtime_telemetry() -> dict[str, int]:
    with _METRICS_LOCK:
        return dict(_METRICS)
