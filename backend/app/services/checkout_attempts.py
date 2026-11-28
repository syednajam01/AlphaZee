"""Opaque checkout browser identity and canonical request fingerprints."""
import hashlib
import json
import re
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, Response
from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.models.order_access import AbandonedCheckoutAttempt
from app.models.orders import normalize_pakistan_phone
from app.services.command_fingerprint import lock_command_key

COOKIE_MAX_AGE = 7 * 24 * 60 * 60
ATTEMPT_LIFETIME = timedelta(hours=24)
ATTEMPT_CLOCK_SKEW = timedelta(minutes=5)
ATTEMPT_KEY = re.compile(r'(chk2_([0-9]{10})_[0-9a-f]{22})_([0-9a-f]{24})')


class CheckoutAttemptClosed(ValueError):
    pass


def _attempt_tag(prefix: str, session_hash: str) -> str:
    return hashlib.sha256(f'{session_hash}:{prefix}'.encode('ascii')).hexdigest()[:24]


def checkout_attempt_deadline(key: str, session_hash: str, now: datetime) -> datetime:
    match = ATTEMPT_KEY.fullmatch(key)
    if (not match or not hmac.compare_digest(match[3], _attempt_tag(match[1], session_hash))
            or int(match[2]) > (now + ATTEMPT_CLOCK_SKEW).timestamp()):
        raise CheckoutAttemptClosed('This order attempt cannot be restarted safely.')
    return datetime.fromtimestamp(int(match[2]), timezone.utc) + ATTEMPT_LIFETIME


def require_open_checkout_attempt(db, key: str, session_hash: str | None) -> None:
    if not key.startswith('chk2_'):
        return
    now = datetime.now(timezone.utc)
    if (not session_hash or checkout_attempt_deadline(key, session_hash, now) <= now
            or db.get(AbandonedCheckoutAttempt, (key, session_hash))):
        raise CheckoutAttemptClosed('This checkout attempt has ended. Start a new order.')


def record_checkout_abandonment(db, key: str, session_hash: str) -> None:
    now = db.scalar(select(func.statement_timestamp()))
    deadline = checkout_attempt_deadline(key, session_hash, now)
    if deadline > now:
        db.execute(insert(AbandonedCheckoutAttempt).values(key=key, session_hash=session_hash,
            expires_at=deadline + ATTEMPT_CLOCK_SKEW).on_conflict_do_nothing())


def prune_checkout_abandonments(db, batch_size: int = 250) -> None:
    model = AbandonedCheckoutAttempt
    expired = (select(model.key, model.session_hash).where(model.expires_at <= func.statement_timestamp())
               .order_by(model.expires_at, model.key, model.session_hash)
               .limit(batch_size).with_for_update(skip_locked=True))
    db.execute(delete(model).where(tuple_(model.key, model.session_hash).in_(expired))
               .execution_options(synchronize_session=False))


def lock_checkout_attempt(db, key: str) -> None:
    lock_command_key(db, key)


def checkout_cookie_name():
    if settings.checkout_lab:
        return 'alphazee_lab_checkout_session'
    return '__Host-alphazee_checkout' if settings.is_production else 'alphazee_checkout_session'


def checkout_session_hash(token: str) -> str:
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def mint_checkout_session(request: Request, response: Response):
    token = request.cookies.get(checkout_cookie_name(), '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        token = secrets.token_urlsafe(32)
        response.set_cookie(checkout_cookie_name(), token, max_age=COOKIE_MAX_AGE,
                            httponly=True, secure=settings.is_production,
                            samesite='strict', path='/')
    response.headers['Cache-Control'] = 'no-store'
    prefix = f'chk2_{int(datetime.now(timezone.utc).timestamp())}_{secrets.token_hex(11)}'
    attempt_key = f'{prefix}_{_attempt_tag(prefix, checkout_session_hash(token))}'
    return {'ready': True, 'attempt_key': attempt_key}


def require_checkout_session(request: Request) -> str:
    token = request.cookies.get(checkout_cookie_name(), '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise HTTPException(428, 'Start a checkout session before placing an order.')
    return token


def fingerprint_order(data) -> str:
    """Normalize customer input before hashing; omit the attempt key itself."""
    def clean(value):
        return value.strip() if isinstance(value, str) else value

    quantities = {}
    for item in data.items:
        quantities[item.variant_id] = quantities.get(item.variant_id, 0) + item.quantity
    canonical = {
        'customer_name': clean(data.customer_name),
        'customer_phone': normalize_pakistan_phone(data.customer_phone),
        'customer_email': clean(data.customer_email),
        'shipping_address_line1': clean(data.shipping_address_line1),
        'shipping_address_line2': clean(data.shipping_address_line2),
        'shipping_city': clean(data.shipping_city),
        'shipping_province': clean(data.shipping_province),
        'shipping_postal_code': clean(data.shipping_postal_code),
        'payment_method': clean(data.payment_method),
        'shipping_fee_minor': data.shipping_fee_minor,
        'coupon_code': clean(data.coupon_code).upper() if data.coupon_code else None,
        'utm_source': clean(data.utm_source),
        'utm_medium': clean(data.utm_medium),
        'utm_campaign': clean(data.utm_campaign),
        'customer_notes': clean(data.customer_notes),
        'items': sorted(quantities.items()),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()
