"""Tests for owner system health telemetry, non-PII funnel counters, robots.txt, and sitemap.xml."""

from __future__ import annotations

from sqlalchemy import event

from app.config import settings
from app.models.catalog import Collection, Product
from app.services import cache
from tests.test_phase_r1_redis_cache import _MiniRespServer


def test_admin_system_health_and_funnel_telemetry(client, admin_client, db_session):
    assert client.get("/api/v1/admin/system/health").status_code == 401

    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        cache.increment_funnel_counter("checkout_started")
        cache.increment_funnel_counter("checkout_started")
        cache.increment_funnel_counter("cart_quote_requested")

        res = admin_client.get("/api/v1/admin/system/health")
        assert res.status_code == 200
        assert res.headers.get("Cache-Control") == "no-store"
        body = res.json()
        assert body["redis_health"] == "connected"
        assert "transient_db_errors" in body["runtime"]
        assert "cache_fallbacks" in body["runtime"]
        assert body["funnel_today"]["checkout_started"] == 2
        assert body["funnel_today"]["cart_quote_requested"] == 1
        assert body["funnel_today"]["checkout_succeeded"] == 0
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()


def test_robots_and_redis_cached_sitemap(client, db_session, test_engine):
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert "Disallow: /admin" in robots.text
        assert "Sitemap:" in robots.text and robots.text.strip().endswith("/sitemap.xml")

        col = Collection(id="seo-col", slug="seo-col", name="SEO Col", is_active=True, display_order=1)
        prod = Product(
            id="seo-prod-1",
            slug="seo-kurta",
            title="SEO Kurta",
            collection_id="seo-col",
            status="published",
            is_active=True,
        )
        draft = Product(
            id="seo-prod-draft",
            slug="hidden-draft",
            title="Hidden Draft",
            collection_id="seo-col",
            status="draft",
            is_active=True,
        )
        db_session.add_all([col, prod, draft])
        db_session.commit()

        s1 = client.get("/sitemap.xml")
        assert s1.status_code == 200
        assert "application/xml" in s1.headers.get("content-type", "")
        assert "max-age=300" in s1.headers.get("cache-control", "")
        assert "/collections/seo-col" in s1.text
        assert "/products/seo-kurta" in s1.text
        assert "hidden-draft" not in s1.text

        queries: list[str] = []

        def count_sql(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            s2 = client.get("/sitemap.xml")
            assert s2.status_code == 200
            assert s2.text == s1.text
            assert queries == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)

        # Publishing a new product bumps cat epoch and invalidates cached sitemap immediately
        prod2 = Product(
            id="seo-prod-2",
            slug="seo-jacket",
            title="SEO Jacket",
            collection_id="seo-col",
            status="published",
            is_active=True,
        )
        db_session.add(prod2)
        db_session.commit()

        s3 = client.get("/sitemap.xml")
        assert s3.status_code == 200
        assert "/products/seo-jacket" in s3.text
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()

