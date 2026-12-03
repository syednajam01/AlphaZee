"""Validate and serve immutable private receipt files."""
from hashlib import sha256
from io import BytesIO

from fastapi import HTTPException, Response
from sqlalchemy import select

from app.models.orders import PaymentReceipt, PrivatePaymentEvidence
from app.services.catalog_errors import CatalogError
from app.services.decoder_client import decode, decoder_socket
from app.services.orders import upload_payment_receipt
from app.services.receipt_validation import FORMATS, INVALID_PROOF, MAX_EVIDENCE_BYTES, validate_receipt_native


def validate_payment_evidence(file):
    content = file.read(MAX_EVIDENCE_BYTES + 1)
    if len(content) > MAX_EVIDENCE_BYTES:
        raise HTTPException(413, 'The payment proof must be 8 MiB or smaller.')
    if not content:
        raise HTTPException(422, INVALID_PROOF)
    try:
        if socket_path := decoder_socket('receipt'):
            with decode(socket_path, BytesIO(content), len(content), 'receipt', 35) as (response, _):
                content_type = response['content_type']
                if content_type not in FORMATS.values():
                    raise ValueError('Invalid receipt content type')
        else:
            content_type = validate_receipt_native(BytesIO(content))
    except CatalogError as error:
        raise HTTPException(error.status, str(error)) from None
    return content, content_type


def store_payment_evidence(db, order, content, content_type, bank_reference):
    digest = sha256(content).hexdigest()
    url = f'/api/v1/orders/{order.order_number}/payment-evidence/{digest}'
    receipt = upload_payment_receipt(db, order_id=order.id, receipt_image_url=url,
                                     bank_reference=bank_reference, max_receipts=10)
    if db.get(PrivatePaymentEvidence, receipt.id) is None:
        db.add(PrivatePaymentEvidence(receipt_id=receipt.id, content_type=content_type, content=content))
    return receipt


def payment_evidence_response(db, receipt_filter):
    evidence = db.scalars(select(PrivatePaymentEvidence).join(
        PaymentReceipt, PaymentReceipt.id == PrivatePaymentEvidence.receipt_id).where(receipt_filter).limit(1)).first()
    if evidence is None:
        raise HTTPException(404, 'Payment proof unavailable.')
    extension = 'png' if evidence.content_type == 'image/png' else 'jpg'
    return Response(evidence.content, media_type=evidence.content_type, headers={
        'Content-Disposition': f'attachment; filename="payment-proof.{extension}"',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; sandbox",
    })
