import asyncio
import uuid

import pytest
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.main import validation_error
from app.models.promotions import Coupon
from app.schemas.admin import VendorProfileUpdateRequest
from app.schemas.orders import OrderCreateRequest, OrderItemRequest
from app.schemas.promotions import CouponValidateRequest
from app.schemas.returns import OrderReturnCreateRequest
from app.services.promotions import record_coupon_usage


def test_public_and_vendor_schemas_forbid_extra_fields():
    with pytest.raises(ValidationError):
        OrderItemRequest(variant_id=1, quantity=1, unit_price_minor=1)

    with pytest.raises(ValidationError):
        OrderCreateRequest(
            customer_name="Ali Khan",
            customer_phone="03001234567",
            shipping_address_line1="Street 1, Model Town",
            shipping_city="Lahore",
            shipping_province="Punjab",
            payment_method="cod",
            items=[{"variant_id": 1, "quantity": 1}],
            card_number="4111111111111111",
        )

    with pytest.raises(ValidationError):
        OrderReturnCreateRequest(
            order_id=uuid.uuid4(),
            order_line_id=uuid.uuid4(),
            return_type="size_exchange",
            reason="size_too_small",
            quantity=1,
            is_admin=True,
        )

    with pytest.raises(ValidationError):
        CouponValidateRequest(code="SAVE10", subtotal_minor=100000, discount_minor=50000)

    with pytest.raises(ValidationError):
        VendorProfileUpdateRequest(
            contact_person="Vendor Owner",
            cnic="35202-1234567-1",
            warehouse_address="Plot 5, Industrial Area",
            city="Lahore",
            bank_name="Meezan Bank",
            account_title="Vendor Co",
            iban="PK36MEZN0002140100123456",
            onboarding_status="active",
        )


def test_validation_error_redacts_card_and_financial_fields():
    raw_pan = "4242424242424242"
    raw_cvv = "987"
    raw_iban = "PK36MEZN0002140100123456"
    req = Request({"type": "http", "method": "POST", "path": "/api/v1/orders", "headers": []})
    err = RequestValidationError(
        [
            {
                "type": "extra_forbidden",
                "loc": ("body", "card_number"),
                "msg": "Extra inputs are not permitted",
                "input": raw_pan,
            },
            {
                "type": "extra_forbidden",
                "loc": ("body",),
                "msg": "Extra inputs are not permitted",
                "input": {"cvv": raw_cvv, "iban": raw_iban},
            },
        ]
    )
    resp = asyncio.run(validation_error(req, err))
    body = resp.body.decode()
    assert resp.status_code == 422
    assert raw_pan not in body
    assert raw_cvv not in body
    assert raw_iban not in body
    assert "[REDACTED]" in body


def test_record_coupon_usage_atomic_limit(db):
    coupon = Coupon(
        code=f"ATOMIC_{uuid.uuid4().hex[:6]}",
        discount_type="fixed_amount",
        discount_value=50000,
        min_subtotal_minor=0,
        usage_limit=1,
        times_used=0,
        is_active=True,
    )
    db.add(coupon)
    db.flush()

    record_coupon_usage(db, coupon.code)
    db.refresh(coupon)
    assert coupon.times_used == 1

    with pytest.raises(ValueError, match="usage limit"):
        record_coupon_usage(db, coupon.code)
    db.refresh(coupon)
    assert coupon.times_used == 1

