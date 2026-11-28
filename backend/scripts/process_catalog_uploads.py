"""Process queued catalog originals in a dedicated container."""
from datetime import timedelta
import logging
from pathlib import Path
import shutil
from tempfile import TemporaryFile
from threading import Event, Thread
from time import sleep
from types import SimpleNamespace

from azure.core.exceptions import AzureError, ResourceModifiedError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.database import SessionLocal
from app.models.media import CatalogUpload
from app.services import media, media_storage
from app.services.catalog_blob import CatalogOriginals, managed_blob_service
from app.services.owner_catalog import CatalogError


log = logging.getLogger('catalog-upload-worker')
MAX_ATTEMPTS = 3
CLAIM_LEASE = timedelta(minutes=5)


def claim(db):
    now = db.scalar(select(func.statement_timestamp()))
    job = db.scalar(select(CatalogUpload).where(CatalogUpload.state.in_(['processing', 'queued']),
                    or_(CatalogUpload.next_attempt_at.is_(None), CatalogUpload.next_attempt_at <= now))
                    .order_by(CatalogUpload.created_at).limit(1).with_for_update(skip_locked=True))
    if job is None:
        return None
    if job.attempts >= MAX_ATTEMPTS:
        job.state = 'failed'
        job.failure_reason = 'Media processing interrupted repeatedly. Try uploading the file again.'
        job.finished_at = now
        job.next_attempt_at = None
        db.commit()
        return None
    job.state = 'processing'
    job.attempts += 1
    job.next_attempt_at = now + CLAIM_LEASE
    claim_token = job.id, job.attempts
    db.commit()
    return claim_token


def renew_claim(db, claim_token):
    job_id, attempt = claim_token
    now = func.statement_timestamp()
    renewed = db.execute(update(CatalogUpload).where(CatalogUpload.id == job_id,
        CatalogUpload.state == 'processing', CatalogUpload.attempts == attempt,
        CatalogUpload.next_attempt_at > now).values(next_attempt_at=now + CLAIM_LEASE)).rowcount == 1
    db.commit()
    return renewed


def keep_claim(claim_token, stop):
    while not stop.wait(30):
        try:
            with SessionLocal() as db:
                if not renew_claim(db, claim_token):
                    return
        except SQLAlchemyError as error:
            log.warning('media claim refresh error type=%s', type(error).__name__)


def process(claim_token, originals):
    job_id, attempt = claim_token
    with SessionLocal() as db:
        job = db.scalar(select(CatalogUpload).where(CatalogUpload.id == job_id, CatalogUpload.state == 'processing',
            CatalogUpload.attempts == attempt, CatalogUpload.next_attempt_at > func.statement_timestamp()))
        if job is None:
            return
        original = SimpleNamespace(id=job_id, attempts=attempt, owner_id=job.owner_id,
                                   byte_size=job.byte_size, original_name=job.original_name,
                                   original_etag=job.original_etag)
        db.rollback()
        retryable = False
        try:
            staging, _ = media_storage.paths()
            if shutil.disk_usage(staging).free < original.byte_size * 3 + 512 * 1024**2:
                raise CatalogError('storage_full', 'The media worker has insufficient temporary storage for this file')
            with TemporaryFile(mode='w+b', dir=staging) as source:
                originals.download(job_id, original.original_etag, original.byte_size, source)
                source.seek(0)
                media.ingest(db, SimpleNamespace(file=source, filename=original.original_name, content_type=None),
                             SimpleNamespace(user_id=original.owner_id), job=original)
            log.info('media ready id=%s', job_id)
            return
        except CatalogError as error:
            if error.detail['code'] == 'stale_media_claim':
                return
            reason = error.detail['message']
            retryable = error.status == 503
        except ResourceModifiedError:
            reason = 'The original changed after upload. Select the file and upload it again.'
        except Exception as error:
            log.warning('media processing error id=%s type=%s attempt=%s', job_id, type(error).__name__, attempt)
            retryable = True
            reason = 'Media processing did not finish. Try uploading again.'
        db.rollback()
        job = db.get(CatalogUpload, job_id, with_for_update=True, populate_existing=True)
        now = db.scalar(select(func.statement_timestamp()))
        if (job is None or job.state != 'processing' or job.attempts != attempt
                or job.next_attempt_at is None or job.next_attempt_at <= now):
            return
        if retryable and attempt < MAX_ATTEMPTS:
            job.state = 'queued'
            job.next_attempt_at = now + timedelta(seconds=10 * 2 ** (attempt - 1))
        else:
            job.state, job.failure_reason = 'failed', reason
            job.finished_at = now
            job.next_attempt_at = None
        db.commit()


def cleanup(db, originals):
    now = db.scalar(select(func.statement_timestamp()))
    due = select(CatalogUpload).where(CatalogUpload.original_etag.is_not(None),
        or_(CatalogUpload.next_attempt_at.is_(None), CatalogUpload.next_attempt_at <= now), or_(
        (CatalogUpload.state == 'ready') & (CatalogUpload.finished_at <= now - timedelta(hours=settings.catalog_original_retention_hours)),
        (CatalogUpload.state == 'failed') & (CatalogUpload.finished_at <= now - timedelta(days=7)),
    )).order_by(CatalogUpload.finished_at).limit(20).with_for_update(skip_locked=True)
    claimed = []
    for job in db.scalars(due):
        claimed.append((job.id, job.original_etag))
        job.next_attempt_at = now + timedelta(minutes=30)
    db.commit()
    for identifier, etag in claimed:
        try:
            originals.delete(identifier, etag)
        except AzureError as error:
            log.warning('media retention error id=%s type=%s', identifier, type(error).__name__)
            continue
        db.execute(update(CatalogUpload).where(CatalogUpload.id == identifier,
            CatalogUpload.original_etag == etag, CatalogUpload.state.in_(['ready', 'failed']))
            .values(original_etag=None, next_attempt_at=None))
        db.commit()


def main():
    logging.basicConfig(level=logging.INFO)
    # Azure SDK HTTP logs can include request URLs. The worker logs only upload IDs and error types.
    logging.getLogger('azure').setLevel(logging.CRITICAL)
    marker = Path('/tmp/alphazee-catalog-worker-ready')
    marker.unlink(missing_ok=True)
    if not settings.catalog_upload_account:
        raise SystemExit('CATALOG_UPLOAD_ACCOUNT must be configured')
    service = managed_blob_service(settings.catalog_upload_account)
    service.get_container_client(settings.catalog_upload_container).get_container_properties()
    originals = CatalogOriginals(service, settings.catalog_upload_container)
    with SessionLocal() as db:
        db.scalar(select(CatalogUpload.id).limit(1))
    marker.touch()
    while True:
        try:
            with SessionLocal() as db:
                token = claim(db)
            if token:
                stop = Event()
                renew = Thread(target=keep_claim, args=(token, stop), daemon=True)
                renew.start()
                try:
                    process(token, originals)
                finally:
                    stop.set()
                    renew.join(timeout=1)
            else:
                sleep(3)
            with SessionLocal() as db:
                cleanup(db, originals)
        except SQLAlchemyError as error:
            log.warning('media queue database error type=%s', type(error).__name__)
            sleep(10)


if __name__ == '__main__':
    main()
