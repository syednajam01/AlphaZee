from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies.auth import OwnerPrincipal, cookie_name, require_owner_session, require_trusted_origin
from app.models.auth import OwnerCredential
from app.models.suppliers import UserAccount
from app.services import cache
from app.services.passwords import DUMMY_HASH, verify_password_bounded
from app.services.client_address import client_address
from app.services.session_store import consume_login_attempt, csrf_token, issue_session, token_hash, utcnow

router = APIRouter(prefix='/auth', tags=['Owner Sessions'])


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=100, pattern=r'^[A-Za-z0-9_.@-]+$')
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator('username', mode='before')
    @classmethod
    def normalize(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


def session_response(principal: OwnerPrincipal):
    return {'username': principal.owner.username, 'csrf_token': csrf_token(principal.token),
            'expires_at': principal.session.expires_at}


@router.post('/login', dependencies=[Depends(require_trusted_origin)])
async def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    if consume_login_attempt(db, payload.username, client_address(request)):
        raise HTTPException(429, 'Too many login attempts. Try again later.', headers={'Retry-After': '900'})
    row = db.execute(
        select(OwnerCredential.password_hash, UserAccount.auth_subject)
        .join(UserAccount, UserAccount.id == OwnerCredential.user_id)
        .where(
            OwnerCredential.username == payload.username,
            OwnerCredential.enabled.is_(True),
            UserAccount.is_active.is_(True),
        )
    ).first()
    expected_hash = row[0] if row else DUMMY_HASH
    # End read transaction before CPU-bound PBKDF2 work so no row lock or snapshot stays open.
    db.rollback()
    valid = await verify_password_bounded(payload.password.get_secret_value(), expected_hash)
    if row is not None and settings.is_production and row[1].startswith('local-development-owner:'):
        valid = False
    if not valid or row is None:
        raise HTTPException(401, 'Invalid username or password')
    owner = db.scalar(
        select(OwnerCredential)
        .join(UserAccount, UserAccount.id == OwnerCredential.user_id)
        .where(
            OwnerCredential.username == payload.username,
            OwnerCredential.enabled.is_(True),
            OwnerCredential.password_hash == expected_hash,
            UserAccount.is_active.is_(True),
        )
    )
    if owner is None:
        raise HTTPException(401, 'Invalid username or password')
    token, session = issue_session(db, owner, request.cookies.get(cookie_name()))
    result = session_response(OwnerPrincipal(session, owner, token))
    db.commit()
    response.set_cookie(cookie_name(), token, max_age=settings.session_max_age_seconds,
                        httponly=True, secure=settings.is_production, samesite='strict', path='/')
    return result


@router.get('/session')
def current_session(principal: OwnerPrincipal = Depends(require_owner_session)):
    return session_response(principal)


@router.post('/logout')
def logout(response: Response, principal: OwnerPrincipal = Depends(require_owner_session), db: Session = Depends(get_db)):
    principal.session.revoked_at = utcnow()
    if cache.cache_enabled():
        cache.mark_key_delete_after_commit(
            db, cache.owner_session_key(cache.db_scope(db), token_hash(principal.token))
        )
    db.commit()
    response.delete_cookie(cookie_name(), path='/', secure=settings.is_production, httponly=True, samesite='strict')
    return {'logged_out': True}
