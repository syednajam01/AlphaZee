import inspect

from app.api.v1 import vendor_portal
from app.dependencies.vendor_auth import require_vendor_trusted_origin


def test_vendor_login_requires_trusted_origin():
    login_routes = [
        r for r in vendor_portal.router.routes
        if getattr(r, "path", "").endswith("/auth/login")
    ]
    assert len(login_routes) == 1
    dep_calls = [dep.call for dep in login_routes[0].dependant.dependencies]
    assert require_vendor_trusted_origin in dep_calls


def test_vendor_login_and_logout_cookie_hardening():
    login_src = inspect.getsource(vendor_portal.vendor_login_endpoint)
    assert 'samesite="strict"' in login_src
    assert "previous_token=request.cookies.get(c_name)" in login_src
    assert '"Retry-After": "900"' in login_src

    logout_src = inspect.getsource(vendor_portal.vendor_logout_endpoint)
    assert 'samesite="strict"' in logout_src
    assert "httponly=True" in logout_src
    assert "secure=settings.is_production" in logout_src
    assert "return Response(" not in logout_src

