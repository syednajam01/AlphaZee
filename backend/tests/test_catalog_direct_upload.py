"""Exercise the owner API and worker together with a private storage double."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import select

from app.api.v1.media import originals_store
from app.config import settings
from app.main import app
from app.models.auth import OwnerCredential
from app.models.media import CatalogUpload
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
            assert identifier == upload_id and etag == '"immutable"' and size == len(data)
            target.write(data)

        def delete(self, identifier, etag):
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
