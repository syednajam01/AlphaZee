"""Direct block upload primitives for private catalog originals."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re
from typing import BinaryIO

from azure.core import MatchConditions
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import ManagedIdentityCredential
from azure.storage.blob import BlobBlock, BlobSasPermissions, BlobServiceClient, BlockState, generate_blob_sas


BLOCK_SIZE = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 5 * 1024**3


def expected_blocks(size: int) -> dict[str, int]:
    if not 0 < size <= MAX_UPLOAD_BYTES:
        raise ValueError('Invalid catalog upload size')
    return {
        f'{index:08x}': min(BLOCK_SIZE, size - offset)
        for index, offset in enumerate(range(0, size, BLOCK_SIZE))
    }


@lru_cache(maxsize=4)
def managed_blob_service(account: str) -> BlobServiceClient:
    if not re.fullmatch(r'[a-z0-9]{3,24}', account):
        raise ValueError('Invalid Azure storage account name')
    return BlobServiceClient(
        f'https://{account}.blob.core.windows.net',
        credential=ManagedIdentityCredential(),
        connection_timeout=5,
        read_timeout=30,
        retry_total=2,
    )


class CatalogOriginals:
    def __init__(self, service: BlobServiceClient, container: str):
        self.service = service
        self.container = container

    def _blob(self, upload_id: str):
        if not re.fullmatch(r'[a-f0-9]{32}', upload_id):
            raise ValueError('Invalid catalog upload ID')
        return self.service.get_blob_client(self.container, f'uploads/{upload_id}')

    def authorize(self, upload_id: str, session_expires_at: datetime) -> str:
        blob = self._blob(upload_id)
        now = datetime.now(timezone.utc)
        expires_at = min(session_expires_at, now + timedelta(minutes=30))
        if expires_at <= now:
            raise ValueError('Catalog upload session expired')
        key = self.service.get_user_delegation_key(now - timedelta(minutes=5), expires_at)
        token = generate_blob_sas(
            self.service.account_name, self.container, blob.blob_name,
            user_delegation_key=key, permission=BlobSasPermissions(write=True),
            expiry=expires_at, protocol='https',
        )
        return f'{blob.url}?{token}'

    def staged_blocks(self, upload_id: str, size: int) -> list[str]:
        expected = expected_blocks(size)
        try:
            _, pending = self._blob(upload_id).get_block_list('uncommitted')
        except ResourceNotFoundError:
            return []
        return [block.id for block in pending if expected.get(block.id) == block.size]

    def commit(self, upload_id: str, size: int) -> str:
        expected = expected_blocks(size)
        blob = self._blob(upload_id)
        if set(self.staged_blocks(upload_id, size)) == set(expected):
            result = blob.commit_block_list([
                BlobBlock(block_id=block_id, state=BlockState.UNCOMMITTED) for block_id in expected
            ])
            etag = result['etag']
        else:
            # Recover when Azure committed the blob but the API lost the response.
            try:
                etag = blob.get_blob_properties().etag
                committed, _ = blob.get_block_list('committed', etag=etag, match_condition=MatchConditions.IfNotModified)
            except ResourceNotFoundError:
                raise ValueError('Catalog upload is missing blocks') from None
            if [(block.id, block.size) for block in committed] != list(expected.items()):
                raise ValueError('Catalog upload is missing blocks or contains incomplete blocks')
        properties = blob.get_blob_properties(etag=etag, match_condition=MatchConditions.IfNotModified)
        if properties.size != size:
            raise ValueError('Catalog upload size does not match the declared size')
        return etag

    def download(self, upload_id: str, etag: str, size: int, target: BinaryIO) -> None:
        original = self._blob(upload_id).download_blob(etag=etag, match_condition=MatchConditions.IfNotModified)
        if original.size != size:
            raise ValueError('Catalog original size changed')
        original.readinto(target)

    def delete(self, upload_id: str, etag: str) -> None:
        try:
            self._blob(upload_id).delete_blob(etag=etag, match_condition=MatchConditions.IfNotModified)
        except ResourceNotFoundError:
            return
