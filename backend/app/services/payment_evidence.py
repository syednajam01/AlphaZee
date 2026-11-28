"""Validate and serve immutable private receipt files."""
from hashlib import sha256
from io import BytesIO

from fastapi import HTTPException, Response
from PIL import Image
from sqlalchemy import select

from app.models.orders import PaymentReceipt, PrivatePaymentEvidence
from app.services.orders import upload_payment_receipt


MAX_EVIDENCE_BYTES = 8 * 1024 * 1024
FORMATS = {'JPEG': 'image/jpeg', 'PNG': 'image/png'}


def store_payment_evidence(db, order, file, bank_reference):
    content = file.read(MAX_EVIDENCE_BYTES + 1)
    if len(content) > MAX_EVIDENCE_BYTES:
        raise HTTPException(413, 'The payment proof must be 8 MiB or smaller.')
    try:
        with Image.open(BytesIO(content), formats=list(FORMATS)) as image:
            if image.width * image.height > 24_000_000 or getattr(image, 'n_frames', 1) != 1:
                raise ValueError('Unsupported evidence dimensions or frames')
            image.verify()
            content_type = FORMATS[image.format]
        with Image.open(BytesIO(content), formats=list(FORMATS)) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(422, 'Choose a valid, single-image PNG or JPEG payment proof.') from error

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
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
    })
