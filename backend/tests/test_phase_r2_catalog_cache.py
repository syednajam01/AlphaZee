"""Phase R2 tests for shared Redis catalog, hero, settings, and media caching."""

from __future__ import annotations

from sqlalchemy import event

from app.config import settings
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, SupplierVariant
from app.models.media import MediaAsset
from app.models.suppliers import Supplier, UserAccount
from app.services import cache, media as media_service, store_settings as settings_service
from tests.test_phase_r1_redis_cache import _MiniRespServer


def test_catalog_and_stock_epoch_invalidation_with_query_counts(client, db_session, test_engine, monkeypatch):
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        col = Collection(id="r2-col", slug="r2-col", name="R2 Collection", is_active=True, display_order=1)
        sup = Supplier(name="R2 Supplier", slug="r2-sup", status="active")
        db_session.add_all([col, sup])
        db_session.flush()
        prod = Product(
            id="r2-prod",
            slug="r2-prod",
            title="R2 Original Title",
            collection_id=col.id,
            status="published",
            is_active=True,
            stock_management_source="vendor_managed",
            vendor_id=sup.id,
        )
        db_session.add(prod)
        db_session.flush()
        variant = Variant(
            product_id=prod.id,
            sku="R2-SKU-1",
            price_minor=150000,
            availability=AvailabilityStatus.AVAILABLE,
            is_active=True,
        )
        db_session.add(variant)
        db_session.flush()
        mapping = SupplierVariant(
            supplier_id=sup.id,
            variant_id=variant.id,
            supplier_cost_minor=80000,
            active=True,
        )
        db_session.add(mapping)
        db_session.flush()
        balance = InventoryBalance(supplier_variant_id=mapping.id, on_hand=5)
        db_session.add(balance)
        db_session.commit()

        queries: list[str] = []

        def count_sql(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            # 1. Cold requests populate Redis; repeat requests hit zero PG queries.
            r1 = client.get("/api/v1/collections")
            assert r1.status_code == 200
            assert "max-age=15" in (r1.headers.get("Cache-Control") or "")
            assert len(queries) > 0

            queries.clear()
            r2 = client.get("/api/v1/collections")
            assert r2.status_code == 200
            assert r2.json() == r1.json()
            assert queries == []

            queries.clear()
            p1 = client.get("/api/v1/products")
            assert p1.status_code == 200
            assert p1.json()["products"][0]["availability"] == "available"
            assert len(queries) > 0

            queries.clear()
            p2 = client.get("/api/v1/products")
            assert p2.status_code == 200
            assert p2.json() == p1.json()
            assert queries == []

            queries.clear()
            d1 = client.get("/api/v1/products/r2-prod")
            assert d1.status_code == 200
            assert d1.json()["title"] == "R2 Original Title"
            assert len(queries) > 0

            queries.clear()
            d2 = client.get("/api/v1/products/r2-prod")
            assert d2.status_code == 200
            assert d2.json() == d1.json()
            assert queries == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)

        # 2. Uncommitted product edit MUST NOT invalidate cached data if rolled back.
        prod.title = "Rolled Back Title"
        db_session.flush()
        db_session.rollback()
        d_still_cached = client.get("/api/v1/products/r2-prod")
        assert d_still_cached.status_code == 200
        assert d_still_cached.json()["title"] == "R2 Original Title"

        # 3. Committed catalog edit bumps cat epoch immediately on commit.
        prod_row = db_session.get(Product, "r2-prod")
        assert prod_row is not None
        prod_row.title = "R2 Updated Title"
        db_session.commit()
        d_fresh = client.get("/api/v1/products/r2-prod")
        assert d_fresh.status_code == 200
        assert d_fresh.json()["title"] == "R2 Updated Title"

        # 4. Committed stock write bumps stock epoch immediately on commit.
        bal_row = db_session.get(InventoryBalance, mapping.id)
        assert bal_row is not None
        bal_row.on_hand = 0
        db_session.commit()
        p_out_of_stock = client.get("/api/v1/products")
        assert p_out_of_stock.status_code == 200
        assert p_out_of_stock.json()["products"][0]["availability"] == "unavailable"

        # 5. Direct /catalog/products/{id} stays live & uncached.
        cat_by_id = client.get("/api/v1/catalog/products/r2-prod")
        assert cat_by_id.status_code == 200
        assert cat_by_id.headers.get("Cache-Control") == "no-store"
        assert cat_by_id.json()["variants"][0]["availability"] == "unavailable"
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()


def test_store_settings_and_media_metadata_shared_redis_cache(client, db_session, test_engine, tmp_path, monkeypatch):
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()
        monkeypatch.setattr(settings, "catalog_media_root", tmp_path)

        # Warm /store/settings and clear in-process cache to force Redis read
        s1 = client.get("/api/v1/store/settings")
        assert s1.status_code == 200
        settings_service.invalidate_public_store_settings_cache()

        queries: list[str] = []

        def count_sql(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            s2 = client.get("/api/v1/store/settings")
            assert s2.status_code == 200
            assert s2.json()["brand_name"] == s1.json()["brand_name"]
            assert queries == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)

        # Media metadata populates Redis and serves second lookup after local LRU eviction with 0 PG queries
        asset_file = tmp_path / "masters" / "abc.webp"
        asset_file.parent.mkdir(parents=True, exist_ok=True)
        asset_file.write_bytes(b"RIFFdemo")
        creator = UserAccount(auth_subject="r2-media-owner", display_name="R2 Owner", is_active=True)
        db_session.add(creator)
        db_session.flush()
        asset = MediaAsset(
            id="r2-media-1",
            kind="image",
            original_name="abc.webp",
            storage_key="masters/abc.webp",
            content_type="image/webp",
            byte_size=8,
            width=100,
            height=100,
            checksum="chk-abc-123",
            state="ready",
            creator_id=creator.id,
        )
        db_session.add(asset)
        db_session.commit()

        meta1 = media_service.get_ready_media_metadata(db_session, "r2-media-1")
        assert meta1 == ("image", "masters/abc.webp", "image/webp", "chk-abc-123", None, None)

        # Clear ONLY local LRU (simulating another worker process)
        with media_service._MEDIA_META_LOCK:
            media_service._MEDIA_META_CACHE.clear()

        queries.clear()
        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            meta2 = media_service.get_ready_media_metadata(db_session, "r2-media-1")
            assert meta2 == meta1
            assert queries == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)

        # File deletion triggers self-eviction from both LRU & Redis
        asset_file.unlink()
        assert media_service.get_ready_media_metadata(db_session, "r2-media-1") == meta1  # master_exists=False fallthrough reads DB
        asset_row = db_session.get(MediaAsset, "r2-media-1")
        assert asset_row is not None
        asset_row.state = "deleted"
        db_session.commit()
        assert media_service.get_ready_media_metadata(db_session, "r2-media-1") is None
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()

