import uuid

import pytest
from fastapi import HTTPException, Request

from app.api.v1 import coupons
from app.dependencies.auth import require_trusted_origin
from app.services.order_access import consume_coupon_validate_attempt


def test_coupon_validate_requires_trusted_origin():
    routes = [r for r in coupons.router.routes if getattr(r, "path", "").endswith("/validate")]
    assert len(routes) == 1
    assert require_trusted_origin in [dep.call for dep in routes[0].dependant.dependencies]


def test_coupon_validate_rate_limit_blocks_after_30(db_session):
    ip = f"10.0.{uuid.uuid4().int % 200}.{uuid.uuid4().int % 200}"
    req = Request({"type": "http", "method": "POST", "path": "/api/v1/coupons/validate", "headers": [], "client": (ip, 12345)})
    for _ in range(30):
        consume_coupon_validate_attempt(db_session, req)
    with pytest.raises(HTTPException) as exc:
        consume_coupon_validate_attempt(db_session, req)
    assert exc.value.status_code == 429
    assert exc.value.headers.get("Retry-After") == "900"

