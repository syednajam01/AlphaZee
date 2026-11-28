"""Exercise the owner API and worker together with a private storage double."""
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

from azure.core.exceptions import AzureError
import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.media import originals_store
from app.config import settings
from app.main import app
from app.models.auth import OwnerCredential
from app.models.media import CatalogUpload, MediaAsset
from app.models.suppliers import UserAccount
from app.services import media_storage
from app.services.catalog_blob import BLOCK_SIZE, CatalogOriginals, expected_blocks
from scripts import process_catalog_uploads as worker


def test_block_plan_and_retry_after_commit():
    blocks = expected_blocks(BLOCK_SIZE + 1)
    assert blocks == {'00000000': BLOCK_SIZE, '00000001': 1}
    assert len(expected_blocks(5 * 1024**3)) == 640
    with pytest.raises(ValueError):
        expected_blocks(0)

    class Blob:
        def get_block_list(self, mode, **kwargs):
            committed = [SimpleNamespace(id=key, size=size) for key, size in blocks.items()]
            return committed if mode == 'committed' else [], []

        def get_blob_properties(self, **kwargs):
            return SimpleNamespace(etag='"immutable"', size=BLOCK_SIZE + 1)

    service = SimpleNamespace(get_blob_client=lambda *_: Blob())
    originals = CatalogOriginals(service, 'originals')
    assert originals.commit(uuid4().hex, BLOCK_SIZE + 1) == '"immutable"'
    with pytest.raises(ValueError, match='incomplete'):
        originals.commit(uuid4().hex, BLOCK_SIZE + 2)


def test_upload_worker_and_retention(admin_client, admin_headers, client, db_session, monkeypatch, tmp_path):
    db_session.commit()
    monkeypatch.setattr(settings, 'catalog_media_root', tmp_path / 'media')
    monkeypatch.setattr(settings, 'catalog_original_retention_hours', 0)
    monkeypatch.setattr(worker, 'SessionLocal', lambda: nullcontext(db_session))
    image = BytesIO()
    Image.new('RGB', (320, 180), 'blue').save(image, format='PNG')
    data = image.getvalue()
    upload_id = uuid4().hex
    deletions = []

    class Originals:
        def authorize(self, identifier, expires_at):
            assert identifier == upload_id
            return 'https://storage.invalid/uploads/example?sample-token'

        def staged_blocks(self, identifier, size):
            return list(expected_blocks(size))

        def commit(self, identifier, size):
            assert identifier == upload_id and size == len(data)
            return '"immutable"'

        def download(self, identifier, etag, size, target):
            assert not db_session.in_transaction()
            assert identifier == upload_id and etag == '"immutable"' and size == len(data)
            target.write(data)

        def delete(self, identifier, etag):
            assert not db_session.in_transaction()
            deletions.append((identifier, etag))

    originals = Originals()
    app.dependency_overrides[originals_store] = lambda: originals
    try:
        base = '/api/v1/admin/media/uploads'
        start = admin_client.post(base, json={'upload_id': upload_id, 'filename': 'sample.png', 'size': len(data)})
        assert start.status_code == 200, start.text
        assert start.json()['staged_blocks'] == ['00000000']
        assert client.get(f'{base}/{upload_id}').status_code == 401
        assert admin_client.post(f'{base}/{upload_id}/complete').json()['state'] == 'queued'
        assert admin_client.post(f'{base}/{upload_id}/complete').json()['state'] == 'queued'
        assert client.get(f'/api/v1/media/{upload_id}/content').status_code == 404
        claim_token = worker.claim(db_session)
        assert claim_token == (upload_id, 1)
        worker.process(claim_token, originals)
        status = admin_client.get(f'{base}/{upload_id}').json()
        assert status['state'] == 'ready', status
        assert client.get(status['asset']['url']).headers['content-type'] == 'image/webp'
        worker.cleanup(db_session, originals)
        worker.cleanup(db_session, originals)
        assert deletions == [(upload_id, '"immutable"')]
    finally:
        app.dependency_overrides.pop(originals_store, None)


def test_worker_can_reclaim_or_skip_interrupted_jobs(db_session, admin_headers):
    owner_id = db_session.scalar(select(OwnerCredential.user_id).limit(1))
    now = datetime.now(timezone.utc)
    exhausted = CatalogUpload(id=uuid4().hex, owner_id=owner_id, original_name='sample.png',
        kind='image', byte_size=10, state='processing', attempts=worker.MAX_ATTEMPTS,
        created_at=now - timedelta(hours=1), expires_at=now + timedelta(hours=1),
        next_attempt_at=now - timedelta(seconds=1))
    recovering = CatalogUpload(id=uuid4().hex, owner_id=owner_id, original_name='next.png',
        kind='image', byte_size=10, state='processing', attempts=1,
        created_at=now, expires_at=now + timedelta(hours=1), next_attempt_at=now - timedelta(seconds=1))
    db_session.add_all([exhausted, recovering])
    db_session.flush()
    expected_id = recovering.id
    assert worker.claim(db_session) is None
    assert exhausted.state == 'failed'
    assert worker.claim(db_session) == (expected_id, 2)
    assert worker.claim(db_session) is None


def test_retention_backs_off_a_failed_delete_and_processes_the_next_job(db_session, admin_headers, monkeypatch):
    monkeypatch.setattr(settings, 'catalog_original_retention_hours', 0)
    owner_id = db_session.scalar(select(OwnerCredential.user_id).limit(1))
    now = datetime.now(timezone.utc)
    failed_id, healthy_id = uuid4().hex, uuid4().hex
    for index, identifier in enumerate((failed_id, healthy_id)):
        db_session.add(CatalogUpload(id=identifier, owner_id=owner_id, original_name='sample.png',
            kind='image', byte_size=10, state='ready', original_etag='"fixture"',
            created_at=now - timedelta(hours=2), expires_at=now + timedelta(hours=1),
            finished_at=now - timedelta(minutes=30 - index)))
    db_session.commit()
    deleted = []

    class Originals:
        def delete(self, identifier, etag):
            assert not db_session.in_transaction()
            deleted.append(identifier)
            if identifier == failed_id:
                raise AzureError('Temporary test storage failure')

    worker.cleanup(db_session, Originals())
    worker.cleanup(db_session, Originals())
    assert deleted == [failed_id, healthy_id]
    assert db_session.get(CatalogUpload, healthy_id).original_etag is None
    failed = db_session.get(CatalogUpload, failed_id)
    assert failed.original_etag == '"fixture"' and failed.next_attempt_at > now
    failed.next_attempt_at = now - timedelta(seconds=1)
    db_session.commit()
    worker.cleanup(db_session, Originals())
    assert deleted == [failed_id, healthy_id, failed_id]


def test_reclaimed_worker_cannot_publish_after_another_worker_finishes(test_engine, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'catalog_media_root', tmp_path / 'media')
    monkeypatch.setattr(worker, 'SessionLocal', lambda: Session(test_engine))
    data = BytesIO()
    Image.new('RGB', (32, 24), 'blue').save(data, format='PNG')
    stale = BytesIO()
    Image.new('RGB', (32, 24), 'red').save(stale, format='PNG')
    size = max(len(data.getvalue()), len(stale.getvalue()))
    upload_id = uuid4().hex
    now = datetime.now(timezone.utc)
    with Session(test_engine) as db:
        owner = UserAccount(auth_subject=f'local-test:{upload_id}', display_name='SAMPLE media worker', is_active=True)
        db.add(owner)
        db.flush()
        owner_id = owner.id
        db.add(CatalogUpload(id=upload_id, owner_id=owner_id, original_name='sample.png',
            kind='image', byte_size=size, state='queued', original_etag='"fixture"',
            created_at=now, expires_at=now + timedelta(hours=1)))
        db.commit()
        first = worker.claim(db)
        assert worker.renew_claim(db, first)

    downloading, resume = Event(), Event()

    class Originals:
        def __init__(self, blocked=False):
            self.blocked = blocked

        def download(self, identifier, etag, size, target):
            if self.blocked:
                downloading.set()
                assert resume.wait(15)
            content = stale.getvalue() if self.blocked else data.getvalue()
            target.write(content.ljust(size, b'\0'))

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            delayed = pool.submit(worker.process, first, Originals(blocked=True))
            try:
                assert downloading.wait(10)
                with Session(test_engine) as db:
                    job = db.get(CatalogUpload, upload_id, with_for_update={'nowait': True})
                    job.next_attempt_at = now - timedelta(seconds=1)
                    db.commit()
                    assert not worker.renew_claim(db, first)
                    second = worker.claim(db)
                    assert second == (upload_id, 2)
                    assert not worker.renew_claim(db, first)
                worker.process(second, Originals())
                with Session(test_engine) as db:
                    assert db.get(CatalogUpload, upload_id).state == 'ready'
                    key = db.get(MediaAsset, upload_id).storage_key
                    original_output = media_storage.object_path(key).read_bytes()
            finally:
                resume.set()
            delayed.result(timeout=15)
        with Session(test_engine) as db:
            assert db.get(CatalogUpload, upload_id).attempts == 2
            assert db.get(CatalogUpload, upload_id).state == 'ready'
            assert media_storage.object_path(key).read_bytes() == original_output
            assert len(list(media_storage.variants_dir().glob('*.webp'))) == len(media_storage.VARIANT_SPECS)
            assert not list(media_storage.paths()[0].iterdir())
    finally:
        with Session(test_engine) as db:
            for model, key_to_delete in ((CatalogUpload, upload_id), (MediaAsset, upload_id), (UserAccount, owner_id)):
                if row := db.get(model, key_to_delete):
                    db.delete(row)
                    db.flush()
            db.commit()
