"""Public SEO endpoints: /robots.txt and dynamic Redis-cached /sitemap.xml."""

from __future__ import annotations

from urllib.parse import quote
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.catalog import Collection, Product
from app.services import cache

router = APIRouter(tags=["seo"])

_SITEMAP_CACHE_TTL = 300


def _public_origin(request: Request) -> str:
    if settings.is_production and settings.allowed_origins:
        return settings.allowed_origins[0].rstrip("/")
    return str(request.base_url).rstrip("/")


@router.get("/robots.txt", include_in_schema=False)
def robots_txt(request: Request) -> PlainTextResponse:
    origin = _public_origin(request)
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /admin\n"
        "Disallow: /vendor\n"
        "Disallow: /api/\n"
        f"Sitemap: {origin}/sitemap.xml\n"
    )
    return PlainTextResponse(
        content=body,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml(request: Request, db: Session = Depends(get_db)) -> Response:
    origin = _public_origin(request)
    cache_key: str | None = None
    if cache.cache_enabled():
        scope = cache.db_scope(db)
        cat_ep = cache.get_epochs_for_scope(scope, "cat")[0]
        cache_key = cache.cust_key(scope, "sitemap", cat_ep)
        cached = cache.get_bytes(cache_key)
        if cached is not None:
            return Response(
                content=cached,
                media_type="application/xml; charset=utf-8",
                headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=600"},
            )

    collections = list(
        db.scalars(
            select(Collection.slug)
            .where(Collection.is_active.is_(True))
            .order_by(Collection.display_order.asc(), Collection.id.asc())
        )
    )
    products = list(
        db.scalars(
            select(Product.slug)
            .outerjoin(Collection, Product.collection_id == Collection.id)
            .where(
                Product.is_active.is_(True),
                Product.status == "published",
                or_(Product.collection_id.is_(None), Collection.is_active.is_(True)),
            )
            .order_by(Product.created_at.desc(), Product.id.asc())
        )
    )

    urls = [f"{origin}/", f"{origin}/collections", f"{origin}/products"]
    urls.extend(f"{origin}/collections/{quote(slug, safe='')}" for slug in collections if slug)
    urls.extend(f"{origin}/products/{quote(slug, safe='')}" for slug in products if slug)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc in urls:
        lines.append(f"  <url><loc>{escape(loc)}</loc></url>")
    lines.append("</urlset>")
    payload = "\n".join(lines).encode("utf-8")

    if cache_key is not None:
        cache.set_bytes(cache_key, payload, _SITEMAP_CACHE_TTL)

    return Response(
        content=payload,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=600"},
    )

