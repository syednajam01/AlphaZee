"""Shared HTTP cache helpers (ETag comparison for conditional requests)."""

from __future__ import annotations


def etag_matches(header_value: str | None, target_etag: str) -> bool:
    """Return True when If-None-Match contains '*' or matches target_etag."""
    if not header_value:
        return False
    stripped = header_value.strip()
    if stripped == '*':
        return True
    bare_target = target_etag.strip('"')
    for token in stripped.split(','):
        candidate = token.strip()
        if candidate.startswith('W/'):
            candidate = candidate[2:].strip()
        if candidate == target_etag or candidate.strip('"') == bare_target:
            return True
    return False

