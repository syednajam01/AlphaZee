"""Phase R3 tests for Redis login rate limits, read-only owner session cache, and admin overview cache."""

from __future__ import annotations

import uuid
from sqlalchemy import event, select

from app.config import settings
from app.dependencies.auth import cookie_name
from app.models.auth import OwnerCredential, OwnerLoginBucket
from app.models.orders import Order
from app.models.suppliers import Supplier, UserAccount
from app.services import cache
from app.services.owners import provision_owner
from app.services.passwords import hash_password
from app.services.session_store import consume_login_attempt, csrf_token
from app.services.vendor_session_store import consume_vendor_login_attempt
from tests.test_phase_r1_redis_cache import _MiniRespServer


def test_redis_login_rate_limits_skip_pg_writes_and_enforce_thresholds(db_session, test_engine):
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        queries: list[str] = []

        def count_sql(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            for attempt in range(5):
                assert consume_login_attempt(db_session, "owner-r3", "198.51.100.10") is False, f"attempt {attempt}"
            assert consume_login_attempt(db_session, "owner-r3", "198.51.100.10") is True

            # Vendor login bucket enforces 5 per account & 20 per IP without PG queries
            for attempt in range(5):
                assert consume_vendor_login_attempt(db_session, "vendor-r3", "198.51.100.11") is False, f"attempt {attempt}"
            assert consume_vendor_login_attempt(db_session, "vendor-r3", "198.51.100.11") is True

            # IP exhaustion stops before creating new account buckets
            for attempt in range(20):
                assert consume_login_attempt(db_session, f"user-{attempt}", "198.51.100.20") is False
            assert consume_login_attempt(db_session, "fresh-user", "198.51.100.20") is True
            assert b"az:rl:" + cache.db_scope(db_session).encode() + b":owner:" in b"".join(server.store.keys())

            assert queries == []
            assert db_session.scalars(select(OwnerLoginBucket)).all() == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()


def test_owner_read_session_and_overview_cache_with_instant_revocation(client, db_session, test_engine):
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        owner = provision_owner(db_session, "r3owner", "SAMPLE-Strong-R3-Pass!123")
        db_session.commit()

        login_res = client.post(
            "/api/v1/auth/login",
            json={"username": "r3owner", "password": "SAMPLE-Strong-R3-Pass!123"},
            headers={"Origin": "http://localhost:3000"},
        )
        assert login_res.status_code == 200
        csrf = login_res.json()["csrf_token"]
        token = client.cookies.get(cookie_name())
        assert token and csrf == csrf_token(token)

        queries: list[str] = []

        def count_sql(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(test_engine, "before_cursor_execute", count_sql)
        try:
            # First /overview + GET session warms Redis
            ov1 = client.get("/api/v1/admin/overview")
            assert ov1.status_code == 200
            initial_orders = ov1.json()["total_orders"]
            assert len(queries) > 0

            # Second GET /admin/overview hits Redis for BOTH owner session AND overview payload -> 0 PG queries!
            queries.clear()
            ov2 = client.get("/api/v1/admin/overview")
            assert ov2.status_code == 200
            assert ov2.json() == ov1.json()
            assert queries == []

            # GET /auth/session also hits Redis -> 0 PG queries
            queries.clear()
            sess = client.get("/api/v1/auth/session")
            assert sess.status_code == 200
            assert sess.json()["username"] == "r3owner"
            assert queries == []
        finally:
            event.remove(test_engine, "before_cursor_execute", count_sql)

        # Password reset revokes all sessions and immediately invalidates read cache via owner_rev epoch
        provision_owner(db_session, "r3owner", "SAMPLE-New-R3-Pass!999", reset_password=True)
        db_session.commit()
        assert client.get("/api/v1/admin/overview").status_code == 401

        # Re-login and verify logout invalidates read cache immediately
        login_res2 = client.post(
            "/api/v1/auth/login",
            json={"username": "r3owner", "password": "SAMPLE-New-R3-Pass!999"},
            headers={"Origin": "http://localhost:3000"},
        )
        assert login_res2.status_code == 200
        csrf2 = login_res2.json()["csrf_token"]
        assert client.get("/api/v1/admin/overview").status_code == 200

        # Order commit invalidates cached admin/overview immediately
        sup = Supplier(name="R3 Sup", slug="r3-sup", status="active")
        db_session.add(sup)
        db_session.flush()
        db_session.add(
            Order(
                id=uuid.uuid4(),
                order_number="AZ-R3-1001",
                customer_name="SAMPLE",
                customer_phone="03001234567",
                shipping_address_line1="Sample Street",
                shipping_city="Karachi",
                shipping_province="Sindh",
                payment_method="cod",
                subtotal_minor=100000,
                shipping_fee_minor=0,
                discount_amount_minor=0,
                total_minor=100000,
            )
        )
        db_session.commit()
        ov3 = client.get("/api/v1/admin/overview")
        assert ov3.status_code == 200
        assert ov3.json()["total_orders"] == initial_orders + 1

        # Logout invalidates cached session token immediately
        logout_res = client.post(
            "/api/v1/auth/logout",
            headers={"Origin": "http://localhost:3000", "X-CSRF-Token": csrf2},
        )
        assert logout_res.status_code == 200
        client.cookies.set(cookie_name(), login_res2.cookies.get(cookie_name()) or "")
        assert client.get("/api/v1/auth/session").status_code == 401
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()

