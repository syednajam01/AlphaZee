"""Verify split Admin vs. Customer Redis caching, write-through warming, and fail-open behavior."""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.services import cache, media as media_service


def test_cust_and_admin_keys_are_namespaced():
    assert cache.cust_key("abc123", "hero_slides", "4") == "az:v1:abc123:cust:hero_slides:4"
    assert cache.admin_key("abc123", "media_recent", "2", "image", "20") == "az:v1:abc123:admin:media_recent:2:image:20"
    assert cache.cust_key("abc123", "cols", "1") != cache.admin_key("abc123", "cols", "1")


def test_admin_recent_media_write_through_and_cache_hit(monkeypatch):
    store: dict[str, bytes] = {}
    ttls: dict[str, int] = {}
    epochs = {"adm_media": "5"}
    db_queries = {"count": 0}

    monkeypatch.setattr(cache, "cache_enabled", lambda: True)
    monkeypatch.setattr(cache, "db_scope", lambda _db: "scope1")
    monkeypatch.setattr(cache, "get_epochs_for_scope", lambda _s, *names: tuple(epochs.get(n, "0") for n in names))
    monkeypatch.setattr(cache, "get_json", lambda k: json.loads(store[k].decode("utf-8")) if k in store else None)

    def fake_set_json(k: str, payload: dict, ttl: int) -> bool:
        store[k] = json.dumps(payload).encode("utf-8")
        ttls[k] = ttl
        return True

    monkeypatch.setattr(cache, "set_json", fake_set_json)

    def fake_query(_db, *, page=1, page_size=10, q=None, kind=None):
        db_queries["count"] += 1
        return {
            "assets": [{"id": "m1", "original_name": "tee.jpg", "kind": kind or "image"}],
            "total": 1,
            "page": page,
            "page_size": page_size,
        }

    monkeypatch.setattr(media_service, "query_admin_media_page", fake_query)

    dummy_db = SimpleNamespace()
    # Write-through warm after upload/mutation
    media_service.warm_admin_recent_media_cache(dummy_db, kinds=(None, "image"), page_size=20)
    assert db_queries["count"] == 2
    assert "az:v1:scope1:admin:media_recent:5:all:20" in store
    assert "az:v1:scope1:admin:media_recent:5:image:20" in store
    assert ttls["az:v1:scope1:admin:media_recent:5:all:20"] == media_service.ADMIN_RECENT_MEDIA_TTL_SECONDS

    # Subsequent reads for recent 20 hit Redis with zero DB queries
    res_all = media_service.get_cached_admin_media_page(dummy_db, page=1, page_size=20, q=None, kind=None)
    res_img = media_service.get_cached_admin_media_page(dummy_db, page=1, page_size=20, q=None, kind="image")
    assert res_all["assets"][0]["id"] == "m1"
    assert res_img["assets"][0]["kind"] == "image"
    assert db_queries["count"] == 2

    # Search queries bypass the recent-20 cache
    media_service.get_cached_admin_media_page(dummy_db, page=1, page_size=20, q="tee", kind=None)
    assert db_queries["count"] == 3


def test_admin_recent_media_fail_open_when_redis_disabled(monkeypatch):
    monkeypatch.setattr(cache, "cache_enabled", lambda: False)
    calls = {"n": 0}

    def fake_query(_db, *, page=1, page_size=10, q=None, kind=None):
        calls["n"] += 1
        return {"assets": [], "total": 0, "page": page, "page_size": page_size}

    monkeypatch.setattr(media_service, "query_admin_media_page", fake_query)
    dummy_db = SimpleNamespace()
    media_service.warm_admin_recent_media_cache(dummy_db)
    assert calls["n"] == 0
    result = media_service.get_cached_admin_media_page(dummy_db, page=1, page_size=20)
    assert result["total"] == 0
    assert calls["n"] == 1
