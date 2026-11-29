"""Stable fingerprints for replayable JSON commands."""
import hashlib
import json

from pydantic import BaseModel
from sqlalchemy import text
from fastapi import HTTPException
from app.config import settings


def command_fingerprint(payload: BaseModel) -> str:
    values = payload.model_dump(mode='json', exclude={'idempotency_key'})
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def lock_command_key(db, key: str) -> None:
    lock_id = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
    db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': lock_id})


def require_finance_command_key(key: str | None) -> None:
    if settings.is_production and not (key and key.strip()):
        raise HTTPException(428, 'Refresh the finance screen before recording this operation.')
