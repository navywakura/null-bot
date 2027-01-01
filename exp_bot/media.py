"""Búsqueda multimodal de imágenes gratuitas para `/agent`.

Soporta:
- DuckDuckGo Images (`ddgs`): gratis y sin API key.
- Wikimedia Commons API: fotos, diagramas y mapas con licencia abierta.
- SearXNG Images: instancia local de SearXNG (`categories=images`).
"""

import asyncio
from dataclasses import dataclass

import httpx
from ddgs import DDGS

from .web import validate_url

UA = "NullRouter/2.2 (+agent-media)"
TIMEOUT = httpx.Timeout(12, connect=6)


@dataclass(frozen=True)
class ImageHit:
    title: str
    image_url: str
    page_url: str
    source: str


def _ddgs_sync(query: str, limit: int) -> list[ImageHit]:
    with DDGS(timeout=10) as ddgs:
        rows = list(ddgs.images(query, max_results=max(1, min(limit * 2, 10))))
    hits: list[ImageHit] = []
    seen = set()
    for row in rows:
        raw_img = row.get("image") or row.get("thumbnail") or ""
        raw_page = row.get("url") or raw_img
        try:
            img_url = validate_url(raw_img)
        except ValueError:
            continue
        if img_url in seen:
            continue
        seen.add(img_url)
        try:
            page_url = validate_url(raw_page)
        except ValueError:
            page_url = img_url
        title = " ".join(str(row.get("title") or "Imagen").split())[:160]
        hits.append(ImageHit(title, img_url, page_url, "DuckDuckGo Images"))
        if len(hits) >= limit:
            break
    return hits


async def search_ddgs_images(query: str, *, limit: int = 3) -> list[ImageHit]:
    """Busca imágenes en DuckDuckGo Images vía ddgs."""
    q = " ".join(str(query or "").split())[:200]
    if not q:
        return []
    return await asyncio.to_thread(_ddgs_sync, q, max(1, min(int(limit or 3), 5)))


async def search_wikimedia_images(query: str, *, limit: int = 3) -> list[ImageHit]:
    """Busca imágenes raster (JPG/PNG/WebP) en Wikimedia Commons API."""
    q = " ".join(str(query or "").split())[:200]
    if not q:
        return []
    limit = max(1, min(int(limit or 3), 5))
    params = {
        "action": "query",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": q,
        "gsrlimit": str(limit * 2),
        "prop": "imageinfo",
        "iiprop": "url|mime|size",
        "iiurlwidth": "1280",
        "format": "json",
    }
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as client:
        r = await client.get("https://commons.wikimedia.org/w/api.php", params=params)
        r.raise_for_status()
        pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
    hits: list[ImageHit] = []
    seen = set()
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = (info.get("mime") or "").lower()
        # Prefiere thumburl para imágenes grandes o SVG rasterizados por Wikimedia a PNG.
        raw_img = info.get("thumburl") or (
            info.get("url") if mime in ("image/jpeg", "image/png", "image/webp") else ""
        )
        raw_page = info.get("descriptionurl") or raw_img
        if not raw_img:
            continue
        try:
            img_url = validate_url(raw_img)
        except ValueError:
            continue
        if img_url in seen:
            continue
        seen.add(img_url)
        try:
            page_url = validate_url(raw_page)
        except ValueError:
            page_url = img_url
        title = str(page.get("title") or "Wikimedia Commons").removeprefix("File:")[:160]
        hits.append(ImageHit(title, img_url, page_url, "Wikimedia Commons"))
        if len(hits) >= limit:
            break
    return hits


async def search_searxng_images(query: str, *, searxng_url: str, limit: int = 3) -> list[ImageHit]:
    """Busca imágenes usando la instancia local de SearXNG."""
    base = (searxng_url or "").rstrip("/")
    q = " ".join(str(query or "").split())[:200]
    if not base or not q:
        return []
    limit = max(1, min(int(limit or 3), 5))
    params = {
        "q": q,
        "format": "json",
        "categories": "images",
        "safesearch": "1",
    }
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as client:
        r = await client.get(f"{base}/search", params=params)
        r.raise_for_status()
        rows = (r.json() or {}).get("results") or []
    hits: list[ImageHit] = []
    seen = set()
    for row in rows:
        raw_img = row.get("img_src") or row.get("thumbnail_src") or ""
        raw_page = row.get("url") or raw_img
        try:
            img_url = validate_url(raw_img)
        except ValueError:
            continue
        if img_url in seen:
            continue
        seen.add(img_url)
        try:
            page_url = validate_url(raw_page)
        except ValueError:
            page_url = img_url
        title = " ".join(str(row.get("title") or "Imagen SearXNG").split())[:160]
        hits.append(ImageHit(title, img_url, page_url, "SearXNG Images"))
        if len(hits) >= limit:
            break
    return hits


async def search_images(
    query: str,
    *,
    source: str = "auto",
    limit: int = 3,
    searxng_url: str = "",
) -> list[ImageHit]:
    """Busca imágenes según la fuente pedida (`auto`, `ddgs`, `wikimedia`, `searxng`)."""
    src = str(source or "auto").lower()
    if src == "ddgs":
        return await search_ddgs_images(query, limit=limit)
    if src == "wikimedia":
        return await search_wikimedia_images(query, limit=limit)
    if src == "searxng":
        return await search_searxng_images(query, searxng_url=searxng_url, limit=limit)

    # Modo automático: DuckDuckGo Images primero, luego SearXNG local y Wikimedia Commons.
    for fn in (
        lambda: search_ddgs_images(query, limit=limit),
        lambda: search_searxng_images(query, searxng_url=searxng_url, limit=limit),
        lambda: search_wikimedia_images(query, limit=limit),
    ):
        try:
            hits = await fn()
            if hits:
                return hits
        except Exception:
            continue
    return []


__all__ = [
    "ImageHit",
    "search_ddgs_images",
    "search_images",
    "search_searxng_images",
    "search_wikimedia_images",
]
