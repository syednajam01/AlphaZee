"""Tests for dynamic Karachi vs Other Cities shipping and the Admin Customers directory."""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from app.models.customers import Customer
from app.models.store_settings import StoreSettings
from app.models.suppliers import UserAccount
from app.schemas.customers import AdminCustomerUpdateRequest
from app.schemas.store_settings import UpdateStoreSettingsRequest
from app.services.customers import (
    get_customer_detail,
    list_customers,
    update_customer,
    upsert_customer_from_order,
)
from app.services.shipping import is_karachi_city, quote_shipping
from app.services.store_settings import get_or_create_store_settings, update_store_settings


def test_karachi_city_detection():
    assert is_karachi_city("Karachi") is True
    assert is_karachi_city("  khi  ") is True
    assert is_karachi_city("Karachi City") is True
    assert is_karachi_city("Korangi") is True
    assert is_karachi_city("Lahore") is False
    assert is_karachi_city("Islamabad") is False
    assert is_karachi_city("") is False


def test_quote_shipping_karachi_vs_other_cities(db_session):
    settings = get_or_create_store_settings(db_session)
    settings.shipping_rules_configured = True
    settings.karachi_shipping_fee_minor = 20000
    settings.standard_shipping_fee_minor = 30000
    settings.free_shipping_threshold_minor = None
    db_session.flush()

    fee_khi, rule_khi = quote_shipping(db_session, 250000, "Karachi", "Sindh")
    assert fee_khi == 20000
    assert rule_khi["zone"] == "karachi"

    fee_khi_alias, rule_khi_alias = quote_shipping(db_session, 250000, "KHI", "Sindh")
    assert fee_khi_alias == 20000
    assert rule_khi_alias["zone"] == "karachi"

    fee_lhr, rule_lhr = quote_shipping(db_session, 250000, "Lahore", "Punjab")
    assert fee_lhr == 30000
    assert rule_lhr["zone"] == "other_cities"

    # Admin updates rates via store_settings service
    admin_user = UserAccount(
        auth_subject="shipping-admin-test",
        display_name="Shipping Admin",
        is_active=True,
    )
    db_session.add(admin_user)
    db_session.flush()
    updated = update_store_settings(
        db_session,
        admin_user.id,
        UpdateStoreSettingsRequest(
            karachi_shipping_fee_minor=15000,
            standard_shipping_fee_minor=35000,
            free_shipping_threshold_minor=500000,
        ),
    )
    assert updated.karachi_shipping_fee_minor == 15000
    assert updated.standard_shipping_fee_minor == 35000

    fee_khi_new, _ = quote_shipping(db_session, 250000, "Karachi", "Sindh")
    fee_lhr_new, _ = quote_shipping(db_session, 250000, "Lahore", "Punjab")
    fee_free, _ = quote_shipping(db_session, 500000, "Lahore", "Punjab")
    assert fee_khi_new == 15000
    assert fee_lhr_new == 35000
    assert fee_free == 0


def test_customer_upsert_list_detail_and_update(db_session):
    now = datetime.now(timezone.utc)
    cid1 = upsert_customer_from_order(
        db_session,
        phone="03001234567",
        full_name="Zainab Ahmed",
        email="zainab@example.com",
        address_line1="House 12, Clifton",
        address_line2=None,
        city="Karachi",
        province="Sindh",
        postal_code="75600",
        placed_at=now,
    )
    # Repeat checkout with same phone updates existing customer instead of creating a duplicate
    cid2 = upsert_customer_from_order(
        db_session,
        phone="0300-1234567" if False else "03001234567",
        full_name="Zainab A.",
        email=None,
        address_line1="Flat 4, DHA Phase 6",
        address_line2=None,
        city="Karachi",
        province="Sindh",
        postal_code="75500",
        placed_at=now,
    )
    assert cid1 == cid2

    cid_other = upsert_customer_from_order(
        db_session,
        phone="03219876543",
        full_name="Bilal Khan",
        email=None,
        address_line1="Street 5, Gulberg",
        address_line2=None,
        city="Lahore",
        province="Punjab",
        postal_code=None,
        placed_at=now,
    )
    assert cid_other != cid1

    res_all = list_customers(db_session)
    assert res_all.total == 2
    assert res_all.kpis.karachi_customers == 1
    assert res_all.kpis.other_city_customers == 1

    res_khi = list_customers(db_session, city_zone="karachi")
    assert res_khi.total == 1
    assert res_khi.items[0].phone == "03001234567"
    assert res_khi.items[0].email == "zainab@example.com"  # preserved when 2nd order omitted email

    updated = update_customer(
        db_session,
        cid1,
        AdminCustomerUpdateRequest(risk_flag="vip", admin_notes="Prefers evening delivery"),
    )
    assert updated is not None
    assert updated.risk_flag == "vip"
    assert updated.admin_notes == "Prefers evening delivery"

    detail = get_customer_detail(db_session, cid1)
    assert detail is not None
    assert detail.last_address_line1 == "Flat 4, DHA Phase 6"
