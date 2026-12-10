"""Authenticated uploads/associations and controlled public immutable bytes."""
from datetime import datetime, timedelta, timezone
from typing import Annotated
from azure.core.exceptions import AzureError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field
from app.config import settings
from app.database import get_db
from app.dependencies.auth import require_owner_session, require_session_token, OwnerPrincipal
from app.models.media import CatalogUpload, MediaAsset
from app.models.suppliers import UserAccount
from app.schemas.media import (
    ProductMediaCommand, CollectionMediaCommand, PosterCommand, StrictCommand,
    AttachMediaCommand, DetachMediaCommand, ReorderMediaCommand, SetRolesCommand,
    HeroSlideCreateCommand, HeroSlideUpdateCommand, HeroSlideReorderCommand,
    MediaRenameCommand, MediaFramingCommand
)
from app.services import media as service
from app.services import media_storage as storage
from app.services import cache
from app.services.http_cache import etag_matches
from app.services.catalog_blob import BLOCK_SIZE, CatalogOriginals, managed_blob_service
from app.services.owner_catalog import CatalogError, product_response, collection_response
from app.api.v1.owner_catalog import persist

router = APIRouter(prefix='/admin/media', tags=['Owner media'], dependencies=[Depends(require_owner_session)])
public_router = APIRouter(tags=['Public catalog media'])

UploadId = Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')]


class UploadSessionCommand(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    upload_id: UploadId
    filename: str = Field(min_length=1, max_length=200)
    size: int = Field(gt=0)


def originals_store():
    if not (settings.catalog_upload_account and settings.catalog_upload_enabled):
        raise HTTPException(404, 'Direct catalog uploads are unavailable')
    return CatalogOriginals(managed_blob_service(settings.catalog_upload_account), settings.catalog_upload_container)


def upload_status(row, db):
    result = {'id': row.id, 'state': row.state, 'failure_reason': row.failure_reason}
    if row.state == 'ready':
        asset = db.get(MediaAsset, row.id)
        if asset is None or asset.state != 'ready':
            return {**result, 'state': 'failed', 'failure_reason': 'This library asset has been removed'}
        result['asset'] = service.owner_asset(asset, db)
    return result


def find_upload(db, upload_id, owner_id, *, lock=False):
    statement = select(CatalogUpload).where(CatalogUpload.id == upload_id, CatalogUpload.owner_id == owner_id)
    row = db.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise HTTPException(404, 'Upload session not found')
    return row


@router.post('/uploads')
def begin_upload(payload: UploadSessionCommand, principal: OwnerPrincipal = Depends(require_owner_session),
                 db: Session = Depends(get_db), originals: CatalogOriginals = Depends(originals_store)):
    try:
        kind, _, _ = storage.upload_type(payload.filename, None)
    except CatalogError as error:
        raise HTTPException(error.status, error.detail) from None
    size_limit = settings.catalog_upload_photo_limit if kind == 'image' else settings.catalog_upload_video_limit
    if payload.size > size_limit:
        raise HTTPException(413, f'{kind.title()} exceeds the {size_limit // 1024**2} MiB upload limit')

    now = datetime.now(timezone.utc)
    owner_id = principal.owner.user_id
    # Serialize quotas across separate sessions for the same owner.
    db.execute(select(UserAccount.id).where(UserAccount.id == owner_id).with_for_update())
    row = db.get(CatalogUpload, payload.upload_id)
    if row is None:
        recent = db.scalar(select(func.count()).select_from(CatalogUpload).where(
            CatalogUpload.owner_id == owner_id, CatalogUpload.created_at > now - timedelta(hours=24)))
        active = db.scalar(select(func.count()).select_from(CatalogUpload).where(
            CatalogUpload.owner_id == owner_id, CatalogUpload.expires_at > now,
            CatalogUpload.state.in_(['uploading', 'queued', 'processing'])))
        if recent >= 60 or active >= 5:
            raise HTTPException(429, 'Upload limit reached. Wait for current uploads to finish.')
        row = CatalogUpload(id=payload.upload_id, owner_id=owner_id, original_name=payload.filename,
                            kind=kind, byte_size=payload.size, state='uploading', created_at=now,
                            expires_at=now + timedelta(hours=24))
        db.add(row)
        db.commit()
    elif row.owner_id != owner_id or row.original_name != payload.filename or row.byte_size != payload.size:
        raise HTTPException(409, 'Upload session does not match this file')

    result = upload_status(row, db)
    if row.state != 'uploading':
        return result
    if row.expires_at <= now:
        raise HTTPException(410, 'Upload session expired. Start a new upload.')
    try:
        return {**result, 'url': originals.authorize(row.id, row.expires_at), 'block_size': BLOCK_SIZE,
                'staged_blocks': originals.staged_blocks(row.id, row.byte_size)}
    except AzureError:
        raise HTTPException(503, 'Storage is temporarily unavailable. Retry this upload.') from None


@router.get('/uploads/{upload_id}')
def direct_upload_status(upload_id: UploadId, principal: OwnerPrincipal = Depends(require_owner_session),
                         db: Session = Depends(get_db), _originals: CatalogOriginals = Depends(originals_store)):
    return upload_status(find_upload(db, upload_id, principal.owner.user_id), db)


@router.post('/uploads/{upload_id}/complete')
def complete_upload(upload_id: UploadId, principal: OwnerPrincipal = Depends(require_owner_session),
                    db: Session = Depends(get_db), originals: CatalogOriginals = Depends(originals_store)):
    row = find_upload(db, upload_id, principal.owner.user_id, lock=True)
    if row.state == 'uploading':
        if row.expires_at <= datetime.now(timezone.utc):
            raise HTTPException(410, 'Upload session expired. Start a new upload.')
        try:
            row.original_etag = originals.commit(row.id, row.byte_size)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except AzureError:
            raise HTTPException(503, 'Storage is temporarily unavailable. Retry this upload.') from None
        row.state = 'queued'
        db.commit()
    return upload_status(row, db)


@router.post('', status_code=201, max_body_size=storage.BODY_LIMIT)
async def upload(request: Request, token: str = Depends(require_session_token), db: Session = Depends(get_db)):
    # Router authentication already checked the owner. Do not keep that session
    # locked while the client streams the file or waits for a processing slot.
    await run_in_threadpool(db.rollback)
    try:
        async with request.form(max_files=1, max_fields=0) as form:
            file = form.get('file')
            if len(form) != 1 or not isinstance(file, UploadFile):
                raise HTTPException(422, 'Choose exactly one file using the file form field')
            def authorize_publication():
                return require_owner_session(request, token, db)

            return await run_in_threadpool(service.ingest, db, file, authorize_publication=authorize_publication)
    except CatalogError as error:
        raise HTTPException(error.status, error.detail) from None


@router.get('')
def library(
    db: Session = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    q: str | None = Query(None),
    kind: str | None = Query(None),
):
    return service.get_cached_admin_media_page(db, page=page, page_size=page_size, q=q, kind=kind)


@router.get('/hero/slides')
def get_hero_slides(db: Session = Depends(get_db)):
    cache_key: str | None = None
    if cache.cache_enabled():
        scope = cache.db_scope(db)
        adm_hero_ep, cat_ep = cache.get_epochs_for_scope(scope, 'adm_hero', 'cat')
        cache_key = cache.admin_key(scope, 'hero_slides', adm_hero_ep, cat_ep)
        cached = cache.get_json(cache_key)
        if isinstance(cached, dict) and 'slides' in cached:
            return cached
    payload = {'slides': service.list_hero_slides(db, include_disabled=True)}
    if cache_key:
        cache.set_json(cache_key, payload, 600)
    return payload


@router.post('/hero/slides', status_code=201)
def create_hero_slide(payload: HeroSlideCreateCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.create_hero_slide(db, payload), service.hero_slide_response)


@router.post('/hero/slides/reorder')
def reorder_hero_slides(payload: HeroSlideReorderCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.reorder_hero_slides(db, payload), lambda res: {'slides': res})


@router.post('/hero/slides/{slide_id}')
def update_hero_slide(slide_id: str, payload: HeroSlideUpdateCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.update_hero_slide(db, slide_id, payload), service.hero_slide_response)


@router.post('/hero/slides/{slide_id}/delete')
def delete_hero_slide(slide_id: str, payload: StrictCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.delete_hero_slide(db, slide_id, payload), lambda res: res)


@router.post('/products/{product_id}')
def product_media(product_id: str, payload: ProductMediaCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.replace_product_media(db, product_id, payload), product_response)


@router.post('/products/{product_id}/attach')
def attach_product_media(product_id: str, payload: AttachMediaCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.attach_product_media(db, product_id, payload), product_response)


@router.post('/products/{product_id}/detach')
def detach_product_media(product_id: str, payload: DetachMediaCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.detach_product_media(db, product_id, payload), product_response)


@router.post('/products/{product_id}/reorder')
def reorder_product_media(product_id: str, payload: ReorderMediaCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.reorder_product_media(db, product_id, payload), product_response)


@router.post('/products/{product_id}/roles')
def set_product_roles(product_id: str, payload: SetRolesCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.set_product_roles(db, product_id, payload), product_response)


@router.post('/collections/{collection_id}')
def collection_media(collection_id: str, payload: CollectionMediaCommand, db: Session = Depends(get_db)):
    return persist(db, lambda: service.set_collection_media(db, collection_id, payload), collection_response)


@router.post('/{asset_id}/poster')
def poster(asset_id: str, payload: PosterCommand, db: Session = Depends(get_db)):
    result = persist(db, lambda: service.set_poster(db, asset_id, payload), service.owner_asset)
    service.warm_admin_recent_media_cache(db, kinds=(None, result.get('kind')))
    return result


@router.post('/{asset_id}/rename')
def rename(asset_id: str, payload: MediaRenameCommand, db: Session = Depends(get_db)):
    result = persist(db, lambda: service.rename_asset(db, asset_id, payload), lambda a: service.owner_asset(a, db))
    service.warm_admin_recent_media_cache(db, kinds=(None, result.get('kind')))
    return result


@router.post('/{asset_id}/framing')
def framing(asset_id: str, payload: MediaFramingCommand, db: Session = Depends(get_db)):
    result = persist(db, lambda: service.update_media_framing(db, asset_id, payload), lambda a: service.owner_asset(a, db))
    service.warm_admin_recent_media_cache(db, kinds=(None, result.get('kind')))
    return result


@router.post('/{asset_id}/delete')
def remove(asset_id: str, payload: StrictCommand, db: Session = Depends(get_db)):
    result = persist(db, lambda: service.delete_asset(db, asset_id, payload), lambda res: res)
    service.warm_admin_recent_media_cache(db)
    return result


@router.get('/{asset_id}')
def detail(asset_id: str, db: Session = Depends(get_db)):
    asset = db.get(MediaAsset, asset_id)
    if asset is None or asset.state != 'ready': raise HTTPException(404, 'Media not found')
    return service.owner_asset(asset, db)


@public_router.api_route('/media/{asset_id}/content', methods=['GET', 'HEAD'])
def content(request: Request, asset_id: str, variant: str | None = Query(None), db: Session = Depends(get_db)):
    if variant and variant not in storage.VARIANT_SPECS:
        raise HTTPException(400, 'Invalid variant requested')
    meta = service.get_ready_media_metadata(db, asset_id)
    if meta is None:
        raise HTTPException(404, 'Media not found')
    if getattr(db, 'in_transaction', lambda: False)():
        db.rollback()
    kind, storage_key, content_type, checksum, poster_key, poster_checksum = meta
    if variant:
        if kind == 'image':
            key, variant_checksum = storage_key, checksum
        elif poster_key and poster_checksum:
            key, variant_checksum = poster_key, poster_checksum
        else:
            raise HTTPException(400, 'No image or video poster is available for this variant')
        etag = f'"{variant_checksum}_{variant}"'
        headers = {
            'X-Content-Type-Options': 'nosniff',
            'Cache-Control': 'public, max-age=31536000, immutable',
            'Content-Disposition': 'inline',
            'ETag': etag,
        }
        if etag_matches(request.headers.get('if-none-match'), etag):
            return Response(status_code=304, headers=headers)
        try:
            vpath = storage.ensure_image_variant(key, variant)
            return FileResponse(vpath, media_type='image/webp', headers=headers)
        except CatalogError as e:
            raise HTTPException(e.status, e.detail) from None
    etag = f'"{checksum}"'
    headers = {
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'public, max-age=31536000, immutable',
        'Content-Disposition': 'inline',
        'ETag': etag,
    }
    if etag_matches(request.headers.get('if-none-match'), etag):
        return Response(status_code=304, headers=headers)
    try:
        path = storage.object_path(storage_key)
    except CatalogError:
        raise HTTPException(404, 'Media not found') from None
    if not path.is_file():
        service.evict_media_metadata_cache(asset_id, db=db)
        raise HTTPException(404, 'Media file not found')
    return FileResponse(path, media_type=content_type, headers=headers)
