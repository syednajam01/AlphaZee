from unittest.mock import MagicMock

from app.models.orders import PrivatePaymentEvidence
from app.services.payment_evidence import payment_evidence_response


def test_payment_evidence_response_includes_sandbox_csp():
    ev = PrivatePaymentEvidence(content_type="image/png", content=b"pngbytes")
    db = MagicMock()
    db.scalars.return_value.first.return_value = ev
    resp = payment_evidence_response(db, True)
    assert resp.headers.get("content-security-policy") == "default-src 'none'; sandbox"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("cache-control") == "no-store"

