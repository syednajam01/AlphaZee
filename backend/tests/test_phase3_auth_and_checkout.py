"""Phase 3 verification: non-blocking login hashing, shared session locks, and O(1) batched checkout."""

from __future__ import annotations

import secrets
import uuid

from sqlalchemy import event

from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, SupplierVariant
from app.models.suppliers import Supplier
from app.queries.inventory import adjust_inventory
from app.services.owners import provision_owner
from app.services.vendor_portal import provision_vendor_user


ORIGIN = "http://localhost:3000"


def test_login_issues_no_for_update_and_mutations_use_for_share(client, db_session, test_engine):
    token = secrets.token_hex(4)
    owner_user = f"owner_p3_{token}"
    owner_pass = f"OwnerPassP3_{token}"
    provision_owner(db_session, owner_user, owner_pass, allow_short_local=True)

    supplier = Supplier(
        id=uuid.uuid4(),
        name=f"P3 Supplier {token}",
        slug=f"p3-sup-{token}",
        status="active",
        supplier_type="external_vendor",
    )
    db_session.add(supplier)
    db_session.flush()
    vendor_user = f"vendor_p3_{token}"
    vendor_pass = f"VendorPassP3_{token}"
    provision_vendor_user(db_session, supplier.id, vendor_user, vendor_pass, allow_short_local=True)
    db_session.commit()

    captured: list[str] = []

    def spy(_conn, _cursor, statement, _parameters, _context, _executemany):
        captured.append(statement)

    event.listen(test_engine, "before_cursor_execute", spy)
    try:
        res_owner = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": owner_user, "password": owner_pass},
        )
        assert res_owner.status_code == 200
        owner_csrf = res_owner.json()["csrf_token"]
        assert not any(
            "owner_credentials" in s and "FOR UPDATE" in s for s in captured
        ), "Owner login must not hold FOR UPDATE across password verification"

        captured.clear()
        res_mut = client.post(
            "/api/v1/admin/orders/review-expired",
            headers={"Origin": ORIGIN, "X-CSRF-Token": owner_csrf},
        )
        assert res_mut.status_code == 200
        session_locks = [s for s in captured if "owner_sessions" in s and "FOR " in s]
        assert session_locks and all("FOR SHARE" in s for s in session_locks)
        assert not any("FOR UPDATE" in s for s in session_locks)

        captured.clear()
        res_vendor = client.post(
            "/api/v1/vendor/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": vendor_user, "password": vendor_pass},
        )
        assert res_vendor.status_code == 200
        assert not any(
            "vendor_users" in s and "FOR UPDATE" in s for s in captured
        ), "Vendor login must not hold FOR UPDATE across password verification"
    finally:
        event.remove(test_engine, "before_cursor_execute", spy)


def _seed_checkout_variants(db_session, count: int) -> list[int]:
    token = secrets.token_hex(4)
    col = Collection(
        id=f"col-p3-{token}",
        slug=f"col-p3-{token}",
        name="Phase 3 Collection",
        is_active=True,
        display_order=1,
    )
    sup = Supplier(
        id=uuid.uuid4(),
        name=f"P3 Merchant {token}",
        slug=f"p3-merch-{token}",
        status="active",
        supplier_type="external_vendor",
    )
    db_session.add_all([col, sup])
    db_session.flush()

    variant_ids: list[int] = []
    for i in range(count):
        prod = Product(
            id=f"prod-p3-{token}-{i}",
            slug=f"prod-p3-{token}-{i}",
            title=f"Phase 3 Product {i}",
            collection_id=col.id,
            status="published",
            is_active=True,
        )
        db_session.add(prod)
        db_session.flush()

        var = Variant(
            product_id=prod.id,
            sku=f"SKU-P3-{token}-{i}",
            size="M",
            color="Black",
            price_minor=250_000,
            is_active=True,
            availability=AvailabilityStatus.AVAILABLE,
        )
        db_session.add(var)
        db_session.flush()

        sv = SupplierVariant(
            supplier_id=sup.id,
            variant_id=var.id,
            supplier_cost_minor=150_000,
            active=True,
        )
        db_session.add(sv)
        db_session.flush()

        bal = InventoryBalance(supplier_variant_id=sv.id, on_hand=0, version=1)
        db_session.add(bal)
        db_session.flush()
        adjust_inventory(
            db_session,
            supplier_variant_id=sv.id,
            actor_user_id=None,
            new_on_hand=20,
            reason="manual_count",
            expected_version=1,
        )
        variant_ids.append(var.id)

    db_session.commit()
    return variant_ids


def test_quote_and_place_order_sql_count_is_constant_across_cart_size(client, db_session, test_engine):
    variant_ids = _seed_checkout_variants(db_session, 6)
    assert client.get("/api/v1/orders/checkout-session").status_code == 200

    base_payload = {
        "customer_name": "SAMPLE Buyer",
        "customer_phone": "03001234567",
        "shipping_address_line1": "Street 1",
        "shipping_city": "Lahore",
        "shipping_province": "Punjab",
        "payment_method": "cod",
    }

    sql_counts: list[int] = []
    def count_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "SAVEPOINT" not in statement:
            sql_counts[-1] += 1

    event.listen(test_engine, "before_cursor_execute", count_queries)
    try:
        # 1-item quote vs 6-item quote
        sql_counts.append(0)
        q1 = client.post(
            "/api/v1/orders/quote",
            headers={"Origin": ORIGIN},
            json={
                "items": [{"variant_id": variant_ids[0], "quantity": 1}],
                "shipping_city": "Lahore",
                "shipping_province": "Punjab",
            },
        )
        assert q1.status_code == 200
        quote_1_sql = sql_counts[-1]

        sql_counts.append(0)
        q6 = client.post(
            "/api/v1/orders/quote",
            headers={"Origin": ORIGIN},
            json={
                "items": [{"variant_id": vid, "quantity": 1} for vid in variant_ids],
                "shipping_city": "Lahore",
                "shipping_province": "Punjab",
            },
        )
        assert q6.status_code == 200
        quote_6_sql = sql_counts[-1]
        assert quote_6_sql - quote_1_sql <= 1, f"Quote SQL scaled with cart items: 1->{quote_1_sql}, 6->{quote_6_sql}"

        # 1-item order vs 6-item order
        key1 = f"chk_{uuid.uuid4().hex}"
        sql_counts.append(0)
        o1 = client.post(
            "/api/v1/orders",
            headers={"Origin": ORIGIN, "Idempotency-Key": key1},
            json={**base_payload, "items": [{"variant_id": variant_ids[0], "quantity": 1}]},
        )
        assert o1.status_code == 201, o1.text
        order_1_sql = sql_counts[-1]

        key6 = f"chk_{uuid.uuid4().hex}"
        payload6 = {**base_payload, "items": [{"variant_id": vid, "quantity": 2} for vid in variant_ids]}
        sql_counts.append(0)
        o6 = client.post(
            "/api/v1/orders",
            headers={"Origin": ORIGIN, "Idempotency-Key": key6},
            json=payload6,
        )
        assert o6.status_code == 201, o6.text
        order_6_sql = sql_counts[-1]
        assert len(o6.json()["lines"]) == 6
        assert order_6_sql - order_1_sql <= 2, (
            f"Checkout SQL grew with cart size: 1-item={order_1_sql}, 6-item={order_6_sql}"
        )

        # Idempotent replay matches exact totals and returns 201 cleanly
        replay = client.post(
            "/api/v1/orders",
            headers={"Origin": ORIGIN, "Idempotency-Key": key6},
            json=payload6,
        )
        assert replay.status_code == 201
        assert replay.json()["order_number"] == o6.json()["order_number"]
    finally:
        event.remove(test_engine, "before_cursor_execute", count_queries)
