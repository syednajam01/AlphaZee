import inspect

from app.api.v1 import admin


def test_quick_provision_supplier_does_not_leak_exception_text():
    src = inspect.getsource(admin.quick_provision_supplier_endpoint)
    assert "Failed to provision supplier: {str(err)}" not in src
    assert "HTTP_500_INTERNAL_SERVER_ERROR" in src
    assert "Unable to provision supplier right now." in src

