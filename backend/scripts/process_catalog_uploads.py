"""Process queued catalog originals in a dedicated container."""
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import shutil
from tempfile import TemporaryFile
from time import sleep
from types import SimpleNamespace

from azure.core.exceptions import AzureError, ResourceModifiedError
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.database import SessionLocal
from app.models.media import CatalogUpload
from app.services import media, media_storage
from app.services.catalog_blob import CatalogOriginals, managed_blob_service
from app.services.owner_catalog import CatalogError


log = logging.getLogger('catalog-upload-worker')
MAX_ATTEMPTS = 3


def claim(db):
    now = datetime.now(timezone.utc)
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
    job.next_attempt_at = now + timedelta(minutes=5)
    claim_token = job.id, job.attempts
    db.commit()
    return claim_token


def process(claim_token, originals):
    job_id, attempt = claim_token
    with SessionLocal() as db:
        job = db.get(CatalogUpload, job_id, with_for_update=True)
        if job is None or job.state != 'processing' or job.attempts != attempt:
            return
        retryable = False
        try:
            staging, _ = media_storage.paths()
            if shutil.disk_usage(staging).free < job.byte_size * 2 + 512 * 1024**2:
                raise CatalogError('storage_full', 'The media worker has insufficient temporary storage for this file')
            with TemporaryFile(mode='w+b', dir=staging) as source:
                originals.download(job.id, job.original_etag, job.byte_size, source)
                source.seek(0)
                job.next_attempt_at = None
                media.ingest(db, SimpleNamespace(file=source, filename=job.original_name, content_type=None),
                             SimpleNamespace(user_id=job.owner_id), job=job)
            log.info('media ready id=%s', job_id)
            return
        except CatalogError as error:
            reason = error.detail['message']
        except ResourceModifiedError:
            reason = 'The original changed after upload. Select the file and upload it again.'
        except Exception as error:
            log.warning('media processing error id=%s type=%s attempt=%s', job_id, type(error).__name__, attempt)
            retryable = True
            reason = 'Media processing did not finish. Try uploading again.'
        db.rollback()
        job = db.get(CatalogUpload, job_id, with_for_update=True)
        if job is None or job.state != 'processing' or job.attempts != attempt:
            return
        now = datetime.now(timezone.utc)
        if retryable and attempt < MAX_ATTEMPTS:
            job.state = 'queued'
            job.next_attempt_at = now + timedelta(seconds=10 * 2 ** (attempt - 1))
        else:
            job.state, job.failure_reason = 'failed', reason
            job.finished_at = now
            job.next_attempt_at = None
        db.commit()


def cleanup(db, originals):
    now = datetime.now(timezone.utc)
    due = select(CatalogUpload).where(CatalogUpload.original_etag.is_not(None),
        or_(CatalogUpload.next_attempt_at.is_(None), CatalogUpload.next_attempt_at <= now), or_(
        (CatalogUpload.state == 'ready') & (CatalogUpload.finished_at <= now - timedelta(hours=settings.catalog_original_retention_hours)),
        (CatalogUpload.state == 'failed') & (CatalogUpload.finished_at <= now - timedelta(days=7)),
    )).order_by(CatalogUpload.finished_at).limit(20).with_for_update(skip_locked=True)
    for job in db.scalars(due):
        try:
            originals.delete(job.id, job.original_etag)
        except AzureError as error:
            log.warning('media retention error id=%s type=%s', job.id, type(error).__name__)
            job.next_attempt_at = now + timedelta(minutes=30)
            continue
        job.original_etag = None
        job.next_attempt_at = None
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
                cleanup(db, originals)
            if token:
                process(token, originals)
            else:
                sleep(3)
        except SQLAlchemyError as error:
            log.warning('media queue database error type=%s', type(error).__name__)
            sleep(10)


if __name__ == '__main__':
    main()
