import asyncio

import pytest
from fastapi import Request
from fastapi.exceptions import RequestValidationError

from app.config import Settings
from app.main import validation_error


def test_settings_redacts_database_and_redis_urls():
    secret_db_pw = "SuperSecretDbPassword12345"
    secret_redis_pw = "SuperSecretRedisPassword123"
    s = Settings(
        app_env="development",
        database_url=f"postgresql://alphazee:{secret_db_pw}@localhost:5433/alphazee_dev",
        redis_url=f"redis://:{secret_redis_pw}@localhost:6379/0",
        admin_api_key="legacy-secret-key",
    )
    assert secret_db_pw not in repr(s)
    assert secret_redis_pw not in repr(s)
    assert "legacy-secret-key" not in repr(s)
    dumped = s.model_dump()
    assert "database_url" not in dumped
    assert "redis_url" not in dumped
    assert "admin_api_key" not in dumped


def test_production_mode_rejects_weak_db_password_even_with_checkout_off():
    with pytest.raises(ValueError, match="Production mode requires"):
        Settings(
            app_env="production",
            debug=False,
            production_checkout_enabled=False,
            allowed_origins=["https://alphazee.tech"],
            database_url="postgresql://alphazee:changeme@db:5432/alphazee_prod",
        )

    valid = Settings(
        app_env="production",
        debug=False,
        production_checkout_enabled=False,
        allowed_origins=["https://alphazee.tech"],
        database_url="postgresql://alphazee:VeryStrongProdPassword999!@db:5432/alphazee_prod",
    )
    assert valid.is_production is True


def test_validation_error_redacts_password_on_non_auth_routes():
    raw_secret = "MyTopSecretVendorPassword!99"
    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/admin/suppliers/123/users",
            "headers": [],
        }
    )
    err = RequestValidationError(
        [
            {
                "type": "string_too_short",
                "loc": ("body", "password"),
                "msg": "String should have at least 8 characters",
                "input": raw_secret,
            },
            {
                "type": "missing",
                "loc": ("body",),
                "msg": "Field required",
                "input": {"username": "v1", "password": raw_secret},
            },
        ]
    )
    resp = asyncio.run(validation_error(req, err))
    body = resp.body.decode()
    assert resp.status_code == 422
    assert raw_secret not in body
    assert "[REDACTED]" in body
