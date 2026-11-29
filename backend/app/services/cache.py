"""Resilient fail-open Redis cache and atomic coordination primitives.

Design invariants:
- Never raises on Redis connectivity, timeout, auth, or decode failures; falls
  back cleanly so PostgreSQL remains the authoritative system of record.
- Never logs Redis URLs, passwords, or cached payload contents.
- Uses tight socket connect/read timeouts and single-attempt commands so a stalled
  cache never turns into a 5s/30s request stall.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

import redis

from app.config import settings
from app.request_context import record_cache_fallback

logger = logging.getLogger("alphazee.cache")

_CLIENT_LOCK = threading.Lock()
_CLIENT: redis.Redis | None = None
_CLIENT_CONFIG: tuple[str, float] | None = None

_INCR_WITH_TTL_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return current
"""


def _normalized_url() -> str | None:
    raw = (settings.redis_url or "").strip()
    return raw or None


def cache_enabled() -> bool:
    """Return True when a Redis URL is configured."""
    return _normalized_url() is not None


def reset_cache_client() -> None:
    """Drop the cached Redis client and pool (primarily for test isolation)."""
    global _CLIENT, _CLIENT_CONFIG
    with _CLIENT_LOCK:
        client = _CLIENT
        _CLIENT = None
        _CLIENT_CONFIG = None
    if client is not None:
        try:
            client.close()
        except Exception:
            pass


def _get_client() -> redis.Redis | None:
    url = _normalized_url()
    if not url:
        return None
    timeout = float(settings.redis_socket_timeout_seconds)
    desired = (url, timeout)

    global _CLIENT, _CLIENT_CONFIG
    stale_client: redis.Redis | None = None
    with _CLIENT_LOCK:
        if _CLIENT is not None and _CLIENT_CONFIG == desired:
            return _CLIENT
        if _CLIENT is not None:
            stale_client = _CLIENT
        _CLIENT = redis.Redis.from_url(
            url,
            decode_responses=False,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
            retry_on_timeout=False,
            health_check_interval=30,
        )
        _CLIENT_CONFIG = desired
        client = _CLIENT

    if stale_client is not None:
        try:
            stale_client.close()
        except Exception:
            pass
    return client


def _record_failure(op: str, exc: Exception) -> None:
    record_cache_fallback()
    logger.warning("Redis cache %s failed (%s); falling back", op, type(exc).__name__)


def get_bytes(key: str) -> bytes | None:
    client = _get_client()
    if client is None:
        return None
    try:
        value = client.get(key)
        return bytes(value) if value is not None else None
    except Exception as exc:
        _record_failure("get_bytes", exc)
        return None


def set_bytes(key: str, raw: bytes, ttl_seconds: int) -> bool:
    if ttl_seconds <= 0:
        return False
    client = _get_client()
    if client is None:
        return False
    try:
        return bool(client.set(key, raw, ex=int(ttl_seconds)))
    except Exception as exc:
        _record_failure("set_bytes", exc)
        return False


def get_json(key: str) -> Any | None:
    raw = get_bytes(key)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as exc:
        _record_failure("get_json_decode", exc)
        return None


def set_json(key: str, payload: Any, ttl_seconds: int) -> bool:
    try:
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except Exception as exc:
        _record_failure("set_json_encode", exc)
        return False
    return set_bytes(key, encoded, ttl_seconds)


def mget_str(keys: list[str]) -> list[str | None]:
    if not keys:
        return []
    client = _get_client()
    if client is None:
        return [None] * len(keys)
    try:
        values = client.mget(keys)
    except Exception as exc:
        _record_failure("mget_str", exc)
        return [None] * len(keys)

    result: list[str | None] = []
    for item in values:
        if item is None:
            result.append(None)
        elif isinstance(item, bytes):
            result.append(item.decode("utf-8", errors="replace"))
        else:
            result.append(str(item))
    return result


def delete_keys(*keys: str) -> int:
    filtered = [key for key in keys if key]
    if not filtered:
        return 0
    client = _get_client()
    if client is None:
        return 0
    try:
        return int(client.delete(*filtered))
    except Exception as exc:
        _record_failure("delete_keys", exc)
        return 0


def incr_with_ttl(key: str, ttl_seconds: int) -> int | None:
    if ttl_seconds <= 0:
        return None
    client = _get_client()
    if client is None:
        return None
    try:
        value = client.eval(_INCR_WITH_TTL_LUA, 1, key, int(ttl_seconds))
        return int(value)
    except Exception as exc:
        _record_failure("incr_with_ttl", exc)
        return None


def get_epoch(key: str) -> str:
    raw = get_bytes(key)
    if raw is None:
        return "0"
    decoded = raw.decode("ascii", errors="ignore").strip()
    return decoded if decoded.isdigit() else "0"


def bump_epoch(key: str) -> int | None:
    client = _get_client()
    if client is None:
        return None
    try:
        return int(client.incr(key))
    except Exception as exc:
        _record_failure("bump_epoch", exc)
        return None


def redis_health() -> str:
    """Return 'disabled', 'connected', or 'fallback' without leaking credentials."""
    client = _get_client()
    if client is None:
        return "disabled"
    try:
        return "connected" if client.ping() else "fallback"
    except Exception as exc:
        _record_failure("ping", exc)
        return "fallback"

