"""Cookie-only owner authorization. Shared API keys never grant access."""
from dataclasses import dataclass
from datetime import datetime
import re
import secrets
import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.auth import OwnerCredential, OwnerSession
from app.models.suppliers import UserAccount
from app.services import cache
from app.services.session_store import csrf_token, token_hash, utcnow


def cookie_name() -> str:
    if settings.checkout_lab:
        return 'alphazee_lab_owner_session'
    return '__Host-alphazee_owner' if settings.is_production else 'alphazee_owner_session'


def require_trusted_origin(request: Request):
    if request.headers.get('origin') not in settings.allowed_origins:
        raise HTTPException(403, 'Untrusted or missing request origin')
    if request.headers.get('sec-fetch-site') == 'cross-site':
        raise HTTPException(403, 'Cross-site owner requests are not permitted')


def require_session_token(request: Request) -> str:
    token = request.cookies.get(cookie_name(), '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise HTTPException(401, 'Invalid or missing owner session')
    return token


@dataclass
class OwnerPrincipal:
    session: OwnerSession
    owner: OwnerCredential
    token: str


def require_owner_session(request: Request, token: str = Depends(require_session_token),
                          db: Session = Depends(get_db)) -> OwnerPrincipal:
    t_hash = token_hash(token)
    is_read_only = request.method in {'GET', 'HEAD', 'OPTIONS'}
    cache_enabled = is_read_only and cache.cache_enabled()
    cache_scope: str | None = None
    cache_key: str | None = None
    if cache_enabled:
        cache_scope = cache.db_scope(db)
        cache_key = cache.owner_session_key(cache_scope, t_hash)
        cached = cache.get_json(cache_key)
        if isinstance(cached, dict):
            try:
                user_id = uuid.UUID(str(cached['user_id']))
                expires_at = datetime.fromisoformat(str(cached['expires_at']))
                rev_ep = cache.get_epochs_for_scope(cache_scope, f'owner_rev:{user_id}')[0]
                if cached.get('rev_ep') == rev_ep and expires_at > utcnow():
                    auth_subject = str(cached.get('auth_subject') or '')
                    if settings.is_production and auth_subject.startswith('local-development-owner:'):
                        raise HTTPException(401, 'Local development credentials cannot access production')
                    sess = OwnerSession(
                        token_hash=t_hash,
                        user_id=user_id,
                        expires_at=expires_at,
                    )
                    cred = OwnerCredential(
                        user_id=user_id,
                        username=str(cached['username']),
                        password_hash='',
                        enabled=True,
                    )
                    return OwnerPrincipal(session=sess, owner=cred, token=token)
            except HTTPException:
                raise
            except Exception:
                pass

    statement = (select(OwnerSession, OwnerCredential, UserAccount.auth_subject)
        .join(OwnerCredential, OwnerCredential.user_id == OwnerSession.user_id)
        .join(UserAccount, UserAccount.id == OwnerCredential.user_id)
        .where(OwnerSession.token_hash == t_hash, OwnerSession.revoked_at.is_(None),
               OwnerSession.expires_at > utcnow(), OwnerCredential.enabled.is_(True), UserAccount.is_active.is_(True)))
    if not is_read_only:
        require_trusted_origin(request)
        supplied = request.headers.get('x-csrf-token', '')
        if not secrets.compare_digest(supplied, csrf_token(token)):
            raise HTTPException(403, 'Invalid or missing CSRF token')
        # Shared lock blocks concurrent logout/revocation without serializing parallel owner tabs.
        statement = statement.with_for_update(read=True, of=OwnerSession)
    row = db.execute(statement).first()
    if row is not None and settings.is_production:
        auth_subject = row[2] or ''
        if auth_subject.startswith('local-development-owner:'):
            raise HTTPException(401, 'Local development credentials cannot access production')
    if row is None:
        raise HTTPException(401, 'Invalid or missing owner session')
    if cache_key is not None and cache_scope is not None:
        ttl = min(20, max(1, int((row[0].expires_at - utcnow()).total_seconds())))
        rev_ep = cache.get_epochs_for_scope(cache_scope, f'owner_rev:{row[1].user_id}')[0]
        cache.set_json(cache_key, {
            'user_id': str(row[1].user_id),
            'username': row[1].username,
            'auth_subject': row[2] or '',
            'expires_at': row[0].expires_at.isoformat(),
            'rev_ep': rev_ep,
        }, ttl)
    return OwnerPrincipal(session=row[0], owner=row[1], token=token)
