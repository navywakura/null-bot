"""Capturas de pantalla limpias de posts sociales y páginas web (incluyendo `.onion` vía Tor).

Subcomandos:
- `/screenshot post`: captura recortada ÚNICAMENTE al post (X/Twitter, Bluesky, Mastodon, Reddit)
  usando APIs públicas gratuitas sin cuenta/API de pago + renderizado fiel con Playwright.
- `/screenshot web`: captura de cualquier web pública (Chrome o Firefox, viewport configurable,
  modo claro/oscuro, tiempo-espera y espera post-carga) o direcciones `.onion` a través del puente
  Tor local aislado (`127.0.0.1:9150`) con moderación multimodal IA estrictamente en RAM (fail-closed)
  y auditoría obligatoria al canal privado de logs del dueño.
"""

from __future__ import annotations

import asyncio
import base64
import html
import io
import logging
import os
import re
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

import discord
import httpx
from discord import app_commands
from PIL import Image

from . import media_fx, moderation, web, webhook
from .db import Denied
from .present import ACCENT, card
from .prompts import banned_text

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
_SCREENSHOT_SEM = asyncio.Semaphore(2)

# Proxy Tor local (prioridad: servicio aislado de usuario 9150, luego Tor del sistema 9050)
TOR_SOCKS_CANDIDATES: tuple[tuple[str, int], ...] = (
    ("127.0.0.1", int(os.environ.get("NULL_TOR_PORT", "9150") or "9150")),
    ("127.0.0.1", 9050),
)

# Rate-limit estricto por usuario para capturas .onion (en memoria RAM por ventana de 5 h)
_ONION_WINDOW_SEC = 5 * 3600
_ONION_MAX_PER_WINDOW = 3
_ONION_HISTORY: dict[int, list[float]] = {}

# Términos adicionales críticos específicos de darknet/contenido ilegal (capa 1 en RAM)
_DARKNET_SEVERE_TERMS: tuple[str, ...] = (
    "cp",
    "csam",
    "pedo",
    "pedophile",
    "childporn",
    "childabuse",
    "preteen",
    "loli",
    "lolita",
    "shota",
    "hurtcore",
    "redroom",
    "hitman",
    "hireakiller",
    "assassination",
    "snuff",
    "zoophilia",
    "bestiality",
    "necrophilia",
    "rapevideo",
    "nonconsensual",
)

_DARKNET_ILLICIT_TERMS: tuple[str, ...] = (
    "buycocaine",
    "buyheroin",
    "buyfentanyl",
    "buyguns",
    "buyweapons",
    "illegalweapons",
    "stolencreditcards",
    "cardingmarket",
    "fullzcvv",
    "counterfeitmoney",
    "ransomwareasaservice",
    "botnetforhire",
    "darknetmarket",
    "drugmarket",
)

_X_URL_RE = re.compile(
    r"^https?://(?:www\.|mobile\.|m\.)?(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com|fixvx\.com)/"
    r"([A-Za-z0-9_]{1,32}|i/web)/status(?:es)?/(\d{5,24})",
    re.I,
)
_BSKY_URL_RE = re.compile(
    r"^https?://(?:www\.)?bsky\.app/profile/([^/?#]+)/post/([A-Za-z0-9]+)",
    re.I,
)
_REDDIT_URL_RE = re.compile(
    r"^https?://(?:(?:www|old|new|m)\.)?reddit\.com/(?:r/[^/?#]+/)?comments/([A-Za-z0-9]{4,12})",
    re.I,
)
_REDDIT_SHORT_RE = re.compile(r"^https?://(?:www\.)?redd\.it/([A-Za-z0-9]{4,12})", re.I)
_MASTODON_AT_RE = re.compile(r"^https?://([^/?#]+)/@([^/?#]+)/(\d{4,24})(?:/.*)?$", re.I)
_MASTODON_USERS_RE = re.compile(r"^https?://([^/?#]+)/users/([^/?#]+)/statuses/(\d{4,24})(?:/.*)?$", re.I)
_ANY_URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"']+", re.I)
_ONION_HOST_RE = re.compile(r"^(?:[a-z0-9-]+\.)*[a-z2-7]{16,56}\.onion$", re.I)

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
}


class ScreenshotError(Exception):
    """Error controlado y seguro para los comandos `/screenshot`."""


@dataclass(frozen=True)
class OnionModerationResult:
    allowed: bool
    severe: bool
    category: str
    detail: str
    scores_summary: str = ""


@dataclass
class SocialPostData:
    platform: str  # "x" | "bluesky" | "mastodon" | "reddit"
    author_name: str
    author_handle: str
    avatar_url: str
    verified: str  # "" | "blue" | "gold" | "gray"
    title: str
    text: str
    media_urls: list[str]
    has_video: bool
    created_label: str
    views_label: str
    replies: int | None
    reposts: int | None
    likes: int | None
    bookmarks: int | None
    quote: dict | None
    subreddit: str = ""
    flair: str = ""
    source_url: str = ""


_SCHEME_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def normalize_input_url(raw: str) -> str:
    """Normaliza una URL escrita por el usuario (añade https:// o http:// para .onion si falta esquema)."""
    clean = str(raw or "").strip().strip("|<>").rstrip(".,;:!?)]}>|")
    if not clean:
        return ""
    if _SCHEME_PREFIX_RE.match(clean):
        return clean
    if clean.startswith("//"):
        return f"https:{clean}"
    # Dominio sin esquema (ej. "google.com", "x.com/...", "xxxx.onion/...")
    if not any(ch.isspace() for ch in clean) and "." in clean.split("/", 1)[0]:
        host_part = clean.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].lower().rstrip(".")
        if host_part.endswith(".onion"):
            return f"http://{clean}"
        return f"https://{clean}"
    return clean


def is_onion_url(url: str) -> bool:
    parts = urlsplit(normalize_input_url(url))
    if parts.scheme.lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").strip().lower().rstrip(".")
    return bool(host and _ONION_HOST_RE.match(host))


def validate_onion_url(url: str) -> str:
    clean = normalize_input_url(url)
    parts = urlsplit(clean)
    if parts.scheme.lower() not in ("http", "https"):
        raise ScreenshotError("Solo se permiten direcciones `.onion` con esquema `http://` o `https://`.")
    if parts.username or parts.password:
        raise ScreenshotError("No se permiten credenciales incrustadas en la URL.")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not _ONION_HOST_RE.match(host):
        raise ScreenshotError("Dirección `.onion` inválida (debe ser un dominio Tor v3/v2 válido).")
    return clean


def _find_active_tor_proxy() -> str | None:
    """Comprueba qué puerto SOCKS5 local de Tor está escuchando (`127.0.0.1:9150` o `9050`)."""
    for host, port in TOR_SOCKS_CANDIDATES:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return f"socks5://{host}:{port}"
        except OSError:
            continue
    return None


def _check_onion_rate_limit(uid: int, *, is_admin: bool = False) -> None:
    if is_admin:
        return
    now = time.time()
    hist = [ts for ts in _ONION_HISTORY.get(uid, []) if (now - ts) < _ONION_WINDOW_SEC]
    _ONION_HISTORY[uid] = hist
    if len(hist) >= _ONION_MAX_PER_WINDOW:
        raise ScreenshotError(
            f"Has alcanzado el límite de **{_ONION_MAX_PER_WINDOW} capturas `.onion`** cada 5 horas."
        )


def _record_onion_attempt(uid: int) -> None:
    now = time.time()
    hist = [ts for ts in _ONION_HISTORY.get(uid, []) if (now - ts) < _ONION_WINDOW_SEC]
    hist.append(now)
    _ONION_HISTORY[uid] = hist


def _fmt_compact(num: int | None) -> str:
    if num is None:
        return ""
    n = int(num)
    if n >= 1_000_000:
        val = f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{val}M"
    if n >= 1_000:
        val = f"{n / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{val}K"
    return str(n)


def _fmt_post_time(raw) -> str:
    if not raw:
        return ""
    try:
        if isinstance(raw, (int, float)):
            dt = datetime.fromtimestamp(float(raw), tz=timezone.utc)
        else:
            s = str(raw).strip()
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(s)
            except ValueError:
                # Formato Twitter: "Wed Dec 16 14:00:00 +0000 2026"
                dt = datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
        return dt.strftime("%-I:%M %p · %b %-d, %Y")
    except Exception:
        return str(raw)[:40]


def _strip_html_tags(raw_html: str) -> str:
    txt = re.sub(r"<br\s*/?>", "\n", str(raw_html or ""), flags=re.I)
    txt = re.sub(r"</p\s*>", "\n\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _format_rich_text(text: str, *, accent_color: str = "#1d9bf0") -> str:
    """Escapa texto y resalta `#hashtags`, `@menciones` y enlaces en el color de la plataforma."""
    escaped = html.escape(str(text or ""))
    # Enlaces
    escaped = re.sub(
        r"(https?://[^\s&lt;&gt;]+)",
        rf'<span style="color:{accent_color}">\1</span>',
        escaped,
    )
    # Hashtags y menciones
    escaped = re.sub(
        r"(^|[\s(>])([#@][A-Za-z0-9_.\-]{1,64})",
        rf'\1<span style="color:{accent_color}">\2</span>',
        escaped,
    )
    return escaped.replace("\n", "<br>")


# ---------------------------------------------------------------------------
# Fetchers públicos sin API de pago (X, Bluesky, Mastodon, Reddit)
# ---------------------------------------------------------------------------


async def _fetch_x_post(user: str, status_id: str, source_url: str) -> SocialPostData:
    user_clean = user if user != "i/web" else "i"
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_HTTP_HEADERS) as client:
        # 1) api.fxtwitter.com (muy completa: vistas, avatar, media, quote, verificado)
        try:
            r = await client.get(f"https://api.fxtwitter.com/{user_clean}/status/{status_id}")
            if r.status_code == 200:
                tw = (r.json() or {}).get("tweet") or {}
                if tw.get("id"):
                    author = tw.get("author") or {}
                    media_obj = tw.get("media") or {}
                    media_urls: list[str] = []
                    has_video = False
                    for photo in media_obj.get("photos") or ():
                        u = photo.get("url")
                        if u:
                            media_urls.append(u)
                    for vid in media_obj.get("videos") or ():
                        has_video = True
                        u = vid.get("thumbnail_url")
                        if u and u not in media_urls:
                            media_urls.append(u)
                    if not media_urls:
                        for item in media_obj.get("all") or ():
                            if item.get("type") in ("video", "gif"):
                                has_video = True
                            u = item.get("thumbnail_url") or item.get("url")
                            if u and u not in media_urls:
                                media_urls.append(u)
                    quote = None
                    if isinstance(tw.get("quote"), dict) and tw["quote"].get("id"):
                        q = tw["quote"]
                        qa = q.get("author") or {}
                        quote = {
                            "name": qa.get("name") or "",
                            "handle": f"@{qa.get('screen_name', '')}" if qa.get("screen_name") else "",
                            "avatar": qa.get("avatar_url") or "",
                            "text": q.get("text") or "",
                        }
                    ver = str(author.get("verification_type") or "").lower()
                    if not ver and author.get("verified"):
                        ver = "blue"
                    views = tw.get("views")
                    return SocialPostData(
                        platform="x",
                        author_name=str(author.get("name") or author.get("screen_name") or "Usuario"),
                        author_handle=f"@{author.get('screen_name') or user_clean}",
                        avatar_url=str(author.get("avatar_url") or ""),
                        verified=ver if ver in ("blue", "gold", "gray") else ("blue" if ver else ""),
                        title="",
                        text=str(tw.get("text") or ""),
                        media_urls=media_urls[:4],
                        has_video=has_video,
                        created_label=_fmt_post_time(tw.get("created_timestamp") or tw.get("created_at")),
                        views_label=f"{_fmt_compact(views)} Views" if views else "",
                        replies=tw.get("replies"),
                        reposts=tw.get("retweets"),
                        likes=tw.get("likes"),
                        bookmarks=tw.get("bookmarks"),
                        quote=quote,
                        source_url=source_url,
                    )
        except Exception:
            log.debug("fxtwitter_fetch_failed id=%s", status_id, exc_info=True)

        # 2) Fallback: api.vxtwitter.com
        try:
            r2 = await client.get(f"https://api.vxtwitter.com/{user_clean}/status/{status_id}")
            if r2.status_code == 200:
                d = r2.json() or {}
                if d.get("tweetID") or d.get("text"):
                    media_urls = []
                    has_video = False
                    for m in d.get("media_extended") or ():
                        if m.get("type") in ("video", "gif"):
                            has_video = True
                        u = m.get("thumbnail_url") or m.get("url")
                        if u:
                            media_urls.append(u)
                    return SocialPostData(
                        platform="x",
                        author_name=str(d.get("user_name") or user_clean),
                        author_handle=f"@{d.get('user_screen_name') or user_clean}",
                        avatar_url=str(d.get("user_profile_image_url") or ""),
                        verified="",
                        title="",
                        text=str(d.get("text") or ""),
                        media_urls=media_urls[:4],
                        has_video=has_video,
                        created_label=_fmt_post_time(d.get("date_epoch") or d.get("date")),
                        views_label="",
                        replies=d.get("replies"),
                        reposts=d.get("retweets"),
                        likes=d.get("likes"),
                        bookmarks=None,
                        quote=None,
                        source_url=source_url,
                    )
        except Exception:
            log.debug("vxtwitter_fetch_failed id=%s", status_id, exc_info=True)

    raise ScreenshotError("No pude obtener ese post de X/Twitter (puede ser privado, borrado o bloqueado).")


async def _fetch_bluesky_post(actor: str, rkey: str, source_url: str) -> SocialPostData:
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_HTTP_HEADERS) as client:
        did = actor
        if not actor.startswith("did:"):
            res = await client.get(
                "https://public.api.bsky.app/xrpc/com.atproto.identity.resolveHandle",
                params={"handle": actor},
            )
            if res.status_code != 200:
                raise ScreenshotError("No encontré ese perfil de Bluesky.")
            did = (res.json() or {}).get("did") or actor
        r = await client.get(
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread",
            params={"uri": f"at://{did}/app.bsky.feed.post/{rkey}", "depth": 0, "parentHeight": 0},
        )
        if r.status_code != 200:
            raise ScreenshotError("No pude obtener ese post de Bluesky (puede haber sido borrado).")
        post = ((r.json() or {}).get("thread") or {}).get("post") or {}
        author = post.get("author") or {}
        record = post.get("record") or {}
        embed = post.get("embed") or {}
        media_urls: list[str] = []
        has_video = False
        if isinstance(embed.get("images"), list):
            for img in embed["images"]:
                u = img.get("fullsize") or img.get("thumb")
                if u:
                    media_urls.append(u)
        if embed.get("thumbnail"):
            has_video = "video" in str(embed.get("$type") or "").lower()
            media_urls.append(embed["thumbnail"])
        if isinstance(embed.get("media"), dict):
            for img in embed["media"].get("images") or ():
                u = img.get("fullsize") or img.get("thumb")
                if u:
                    media_urls.append(u)
        if isinstance(embed.get("external"), dict) and embed["external"].get("thumb") and not media_urls:
            media_urls.append(embed["external"]["thumb"])

        quote = None
        qrec = embed.get("record")
        if isinstance(qrec, dict) and isinstance(qrec.get("record"), dict):
            qrec = qrec["record"]
        if isinstance(qrec, dict) and qrec.get("author"):
            qa = qrec.get("author") or {}
            qv = qrec.get("value") or {}
            quote = {
                "name": qa.get("displayName") or qa.get("handle") or "",
                "handle": f"@{qa.get('handle', '')}",
                "avatar": qa.get("avatar") or "",
                "text": qv.get("text") or "",
            }

        return SocialPostData(
            platform="bluesky",
            author_name=str(author.get("displayName") or author.get("handle") or actor),
            author_handle=f"@{author.get('handle') or actor}",
            avatar_url=str(author.get("avatar") or ""),
            verified="",
            title="",
            text=str(record.get("text") or ""),
            media_urls=media_urls[:4],
            has_video=has_video,
            created_label=_fmt_post_time(record.get("createdAt") or post.get("indexedAt")),
            views_label="",
            replies=post.get("replyCount"),
            reposts=post.get("repostCount"),
            likes=post.get("likeCount"),
            bookmarks=None,
            quote=quote,
            source_url=source_url,
        )


async def _fetch_mastodon_post(host: str, status_id: str, source_url: str) -> SocialPostData:
    api_url = f"https://{host}/api/v1/statuses/{status_id}"
    await media_fx.ensure_public_dns(api_url)
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_HTTP_HEADERS) as client:
        r = await client.get(api_url)
        if r.status_code != 200:
            raise ScreenshotError("No pude obtener ese post de Mastodon (puede ser privado o no existir).")
        st = r.json() or {}
        acc = st.get("account") or {}
        media_urls: list[str] = []
        has_video = False
        for att in st.get("media_attachments") or ():
            if att.get("type") in ("video", "gifv"):
                has_video = True
            u = att.get("preview_url") or att.get("url")
            if u:
                media_urls.append(u)
        acct = str(acc.get("acct") or acc.get("username") or "user")
        if "@" not in acct:
            acct = f"{acct}@{host}"
        return SocialPostData(
            platform="mastodon",
            author_name=str(acc.get("display_name") or acc.get("username") or acct),
            author_handle=f"@{acct}",
            avatar_url=str(acc.get("avatar_static") or acc.get("avatar") or ""),
            verified="",
            title="",
            text=_strip_html_tags(st.get("content") or ""),
            media_urls=media_urls[:4],
            has_video=has_video,
            created_label=_fmt_post_time(st.get("created_at")),
            views_label="",
            replies=st.get("replies_count"),
            reposts=st.get("reblogs_count"),
            likes=st.get("favourites_count"),
            bookmarks=None,
            quote=None,
            source_url=source_url,
        )


async def _fetch_reddit_post(post_id: str, source_url: str) -> SocialPostData:
    headers = {
        "User-Agent": "NullDiscordBot/2.3 (by /u/null_labs)",
        "Accept": "application/json",
    }
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
        data = None
        for base in (
            f"https://www.reddit.com/comments/{post_id}.json?raw_json=1",
            f"https://old.reddit.com/comments/{post_id}.json?raw_json=1",
        ):
            try:
                r = await client.get(base)
                if r.status_code == 200:
                    j = r.json()
                    if isinstance(j, list) and j:
                        children = ((j[0].get("data") or {}).get("children") or [])
                        if children:
                            data = children[0].get("data") or {}
                            break
            except Exception:
                continue
        if not data:
            raise ScreenshotError("No pude obtener ese post de Reddit (puede ser privado, borrado o bloqueado).")
        media_urls: list[str] = []
        has_video = bool(data.get("is_video"))
        preview = data.get("preview") or {}
        if isinstance(preview.get("images"), list):
            for im in preview["images"][:2]:
                src = (im.get("source") or {}).get("url")
                if src:
                    media_urls.append(html.unescape(src))
        if not media_urls:
            u = str(data.get("url_overridden_by_dest") or "")
            if u.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                media_urls.append(u)
        return SocialPostData(
            platform="reddit",
            author_name=f"r/{data.get('subreddit', 'reddit')}",
            author_handle=f"u/{data.get('author', 'deleted')}",
            avatar_url="",
            verified="",
            title=str(data.get("title") or ""),
            text=str(data.get("selftext") or "")[:1800],
            media_urls=media_urls[:4],
            has_video=has_video,
            created_label=_fmt_post_time(data.get("created_utc")),
            views_label="",
            replies=data.get("num_comments"),
            reposts=None,
            likes=data.get("score"),
            bookmarks=None,
            quote=None,
            subreddit=str(data.get("subreddit") or ""),
            flair=str(data.get("link_flair_text") or ""),
            source_url=source_url,
        )


async def fetch_social_post(url: str) -> SocialPostData:
    """Identifica la red social (X, Bluesky, Mastodon, Reddit) y obtiene el post sin API de pago."""
    clean = str(url or "").strip().strip("|<>").rstrip(".,;:!?)]}>|")
    web.validate_url(clean)

    m = _X_URL_RE.match(clean)
    if m:
        return await _fetch_x_post(m.group(1), m.group(2), clean)

    m = _BSKY_URL_RE.match(clean)
    if m:
        return await _fetch_bluesky_post(m.group(1), m.group(2), clean)

    m = _REDDIT_URL_RE.match(clean) or _REDDIT_SHORT_RE.match(clean)
    if m:
        return await _fetch_reddit_post(m.group(1), clean)

    m = _MASTODON_AT_RE.match(clean) or _MASTODON_USERS_RE.match(clean)
    if m:
        return await _fetch_mastodon_post(m.group(1), m.group(3), clean)

    raise ScreenshotError(
        "URL no reconocida para `/screenshot post`. Compatible con **X/Twitter**, **Bluesky**, **Mastodon** y **Reddit**.\n"
        "Para cualquier otra página web usa `/screenshot web`."
    )


def _render_post_html(post: SocialPostData, *, modo: str = "oscuro") -> str:
    dark = str(modo or "oscuro").lower() != "claro"
    if post.platform == "x":
        bg = "#000000" if dark else "#ffffff"
        fg = "#e7e9ea" if dark else "#0f1419"
        muted = "#71767b" if dark else "#536471"
        border = "#2f3336" if dark else "#eff3f4"
        accent = "#1d9bf0"
    elif post.platform == "bluesky":
        bg = "#161e27" if dark else "#ffffff"
        fg = "#f1f3f5" if dark else "#0b0f14"
        muted = "#8c9eb2" if dark else "#546373"
        border = "#2c3947" if dark else "#e2e8f0"
        accent = "#1185fe"
    elif post.platform == "mastodon":
        bg = "#191b22" if dark else "#ffffff"
        fg = "#ffffff" if dark else "#191b22"
        muted = "#9baec8" if dark else "#606984"
        border = "#313543" if dark else "#d9e1e8"
        accent = "#6364ff"
    else:  # reddit
        bg = "#0e1113" if dark else "#ffffff"
        fg = "#f2f2f2" if dark else "#1c1c1c"
        muted = "#818384" if dark else "#576f76"
        border = "#343536" if dark else "#edeff1"
        accent = "#ff4500"

    ver_svg = ""
    if post.verified:
        vcolor = {"blue": "#1d9bf0", "gold": "#e2b719", "gray": "#829aab"}.get(post.verified, "#1d9bf0")
        ver_svg = (
            f'<svg class="ver" viewBox="0 0 22 22" width="18" height="18" aria-hidden="true">'
            f'<path fill="{vcolor}" d="M20.396 11c-.018-.646-.215-1.275-.57-1.816-.354-.54-.852-.972-1.438-1.246.223-.607.27-1.264.14-1.897-.131-.634-.437-1.218-.882-1.687-.47-.445-1.053-.75-1.687-.882-.633-.13-1.29-.083-1.897.14-.273-.587-.704-1.086-1.245-1.44S11.647 1.62 11 1.604c-.646.017-1.273.213-1.813.568s-.969.854-1.24 1.44c-.608-.223-1.267-.272-1.902-.14-.635.13-1.22.436-1.69.882-.445.47-.749 1.055-.878 1.688-.13.633-.08 1.29.144 1.896-.587.274-1.087.705-1.443 1.245-.356.54-.555 1.17-.574 1.817.02.647.218 1.276.574 1.817.356.54.856.972 1.443 1.245-.224.606-.274 1.263-.144 1.896.13.634.433 1.218.877 1.688.47.443 1.054.747 1.687.878.633.132 1.29.084 1.897-.136.274.586.705 1.084 1.246 1.439.54.354 1.17.551 1.816.569.647-.016 1.276-.213 1.817-.567s.972-.854 1.245-1.44c.604.239 1.266.296 1.903.164.636-.132 1.22-.447 1.68-.907.46-.46.776-1.044.908-1.681s.075-1.299-.165-1.903c.586-.274 1.084-.705 1.439-1.246.354-.54.551-1.17.569-1.816zM9.662 14.85l-3.429-3.428 1.293-1.302 2.072 2.072 4.4-4.794 1.347 1.246z"/>'
            "</svg>"
        )

    avatar_html = (
        f'<img class="avatar" src="{html.escape(post.avatar_url)}" alt="" />'
        if post.avatar_url
        else f'<div class="avatar avatar-fb">{html.escape((post.author_name[:1] or "?").upper())}</div>'
    )

    title_html = f'<h1 class="post-title">{html.escape(post.title)}</h1>' if post.title else ""
    flair_html = f'<span class="flair">{html.escape(post.flair)}</span>' if post.flair else ""
    body_html = f'<div class="post-text">{_format_rich_text(post.text, accent_color=accent)}</div>' if post.text else ""

    media_html = ""
    if post.media_urls:
        n = len(post.media_urls)
        cls = "media-grid one" if n == 1 else ("media-grid two" if n == 2 else "media-grid multi")
        imgs = "".join(f'<img src="{html.escape(u)}" alt="" />' for u in post.media_urls)
        vid_badge = '<span class="vid-badge">VIDEO</span>' if post.has_video else ""
        media_html = f'<div class="{cls}">{imgs}{vid_badge}</div>'

    quote_html = ""
    if post.quote:
        qa_av = (
            f'<img class="q-av" src="{html.escape(post.quote["avatar"])}" alt="" />'
            if post.quote.get("avatar")
            else ""
        )
        quote_html = (
            f'<div class="quote">'
            f'<div class="q-head">{qa_av}<strong>{html.escape(post.quote.get("name", ""))}</strong> '
            f'<span class="muted">{html.escape(post.quote.get("handle", ""))}</span></div>'
            f'<div class="q-body">{_format_rich_text(post.quote.get("text", ""), accent_color=accent)}</div>'
            f"</div>"
        )

    meta_parts = []
    if post.created_label:
        meta_parts.append(html.escape(post.created_label))
    if post.views_label:
        vnum, _, vlbl = post.views_label.partition(" ")
        meta_parts.append(f'<strong style="color:{fg}">{html.escape(vnum)}</strong> {html.escape(vlbl)}')
    meta_html = f'<div class="meta-line">{" · ".join(meta_parts)}</div>' if meta_parts else ""

    # Iconos SVG minimalistas estilo nativo (replies, reposts, likes, bookmark, share)
    def _metric_item(svg_path: str, val: int | None) -> str:
        txt = _fmt_compact(val)
        return (
            f'<div class="metric">'
            f'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8">{svg_path}</svg>'
            f'<span>{html.escape(txt)}</span></div>'
        )

    metrics = [
        _metric_item('<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>', post.replies),
    ]
    if post.reposts is not None:
        metrics.append(
            _metric_item('<path d="M17 1l4 4-4 4"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><path d="M7 23l-4-4 4-4"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>', post.reposts)
        )
    metrics.append(
        _metric_item('<path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/>', post.likes)
    )
    metrics.append(
        _metric_item('<path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/>', post.bookmarks)
    )
    metrics.append(
        _metric_item('<path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/>', None)
    )

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    background: {bg};
    color: {fg};
    font-family: "Inter", "Adwaita Sans", "Cantarell", "DejaVu Sans", "Noto Color Emoji", sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  article.post-card {{
    width: 600px;
    background: {bg};
    padding: 18px 20px 14px;
  }}
  .head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 14px;
  }}
  .author {{
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }}
  .avatar {{
    width: 44px;
    height: 44px;
    border-radius: 999px;
    object-fit: cover;
    flex-shrink: 0;
    background: {border};
  }}
  .avatar-fb {{
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    font-size: 18px;
    color: {fg};
  }}
  .names {{ min-width: 0; }}
  .name-row {{
    display: flex;
    align-items: center;
    gap: 5px;
    font-weight: 700;
    font-size: 15.5px;
    line-height: 1.25;
  }}
  .handle {{
    color: {muted};
    font-size: 14.5px;
    line-height: 1.25;
  }}
  .dots {{ color: {muted}; font-size: 18px; letter-spacing: 2px; }}
  .post-title {{
    font-size: 19px;
    font-weight: 700;
    line-height: 1.35;
    margin-bottom: 10px;
  }}
  .flair {{
    display: inline-block;
    font-size: 12px;
    padding: 2px 8px;
    border-radius: 999px;
    border: 1px solid {border};
    color: {muted};
    margin-bottom: 10px;
  }}
  .post-text {{
    font-size: 17px;
    line-height: 1.48;
    word-wrap: break-word;
    margin-bottom: 14px;
  }}
  .media-grid {{
    position: relative;
    border-radius: 16px;
    overflow: hidden;
    border: 1px solid {border};
    margin-bottom: 14px;
    display: grid;
    gap: 2px;
    background: {border};
  }}
  .media-grid.one {{ grid-template-columns: 1fr; }}
  .media-grid.two {{ grid-template-columns: 1fr 1fr; }}
  .media-grid.multi {{ grid-template-columns: 1fr 1fr; }}
  .media-grid img {{
    width: 100%;
    max-height: 620px;
    object-fit: cover;
    display: block;
  }}
  .vid-badge {{
    position: absolute;
    bottom: 10px;
    left: 10px;
    background: rgba(0, 0, 0, 0.78);
    color: #fff;
    font-size: 11px;
    font-weight: 700;
    padding: 3px 7px;
    border-radius: 5px;
    letter-spacing: 0.06em;
  }}
  .quote {{
    border: 1px solid {border};
    border-radius: 14px;
    padding: 12px 14px;
    margin-bottom: 14px;
    font-size: 14.5px;
  }}
  .q-head {{
    display: flex;
    align-items: center;
    gap: 6px;
    margin-bottom: 6px;
  }}
  .q-av {{
    width: 20px;
    height: 20px;
    border-radius: 999px;
    object-fit: cover;
  }}
  .muted {{ color: {muted}; }}
  .meta-line {{
    color: {muted};
    font-size: 14.5px;
    padding-bottom: 12px;
    border-bottom: 1px solid {border};
    margin-bottom: 10px;
  }}
  .metrics {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    color: {muted};
    font-size: 13.5px;
    padding: 2px 4px;
  }}
  .metric {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }}
</style>
</head>
<body>
  <article class="post-card" id="post-card">
    <div class="head">
      <div class="author">
        {avatar_html}
        <div class="names">
          <div class="name-row"><span>{html.escape(post.author_name)}</span>{ver_svg}</div>
          <div class="handle">{html.escape(post.author_handle)}</div>
        </div>
      </div>
      <div class="dots">···</div>
    </div>
    {flair_html}
    {title_html}
    {body_html}
    {media_html}
    {quote_html}
    {meta_html}
    <div class="metrics">{''.join(metrics)}</div>
  </article>
</body>
</html>"""


_SYSTEM_CHROME_BIN = "/usr/bin/google-chrome" if os.path.isfile("/usr/bin/google-chrome") else None


async def _launch_chrome(playwright_obj, *, proxy=None, extra_args=None):
    kw: dict = {"headless": True}
    if proxy:
        kw["proxy"] = proxy
    if extra_args:
        kw["args"] = list(extra_args)
    if _SYSTEM_CHROME_BIN:
        try:
            return await playwright_obj.chromium.launch(executable_path=_SYSTEM_CHROME_BIN, **kw)
        except Exception:
            log.debug("system_chrome_launch_fallback", exc_info=True)
    return await playwright_obj.chromium.launch(**kw)


async def capture_social_post(url: str, *, modo: str = "oscuro") -> tuple[bytes, SocialPostData]:
    """Obtiene los datos del post y renderiza una captura recortada únicamente al post en RAM."""
    post = await fetch_social_post(normalize_input_url(url))
    html_doc = _render_post_html(post, modo=modo)

    from playwright.async_api import async_playwright

    async with _SCREENSHOT_SEM:
        async with async_playwright() as p:
            browser = await _launch_chrome(p)
            context = None
            try:
                context = await browser.new_context(
                    viewport={"width": 640, "height": 900},
                    device_scale_factor=2,
                    color_scheme="dark" if modo != "claro" else "light",
                    accept_downloads=False,
                )
                page = await context.new_page()
                await page.set_content(html_doc, wait_until="networkidle", timeout=20_000)
                # Espera breve para que las imágenes remotas completen decodificación
                await page.evaluate(
                    """async () => {
                        const imgs = Array.from(document.images);
                        await Promise.all(imgs.map(img => img.complete ? null : new Promise(res => {
                            img.onload = res; img.onerror = res; setTimeout(res, 6000);
                        })));
                    }"""
                )
                card_el = page.locator("#post-card")
                png_bytes = await card_el.screenshot(type="png")
            finally:
                if context is not None:
                    await context.close()
                await browser.close()
    return png_bytes, post


# ---------------------------------------------------------------------------
# Moderación multimodal IA estrictamente en RAM para capturas `.onion`
# ---------------------------------------------------------------------------


def _lexical_onion_check(url: str, page_text: str) -> OnionModerationResult | None:
    """Capa 1 instantánea (0 ms) sobre URL y texto visible de la página .onion."""
    combined = f"{url}\n{page_text[:4000]}"
    norm = f"{moderation._normalize_words(combined)} {moderation._collapse_obfuscation(combined)}"
    compact = re.sub(r"[^a-z0-9]+", "", norm)
    words = set(re.findall(r"[a-z0-9]+", norm))

    for term in _DARKNET_SEVERE_TERMS:
        hit = (term in words) if len(term) <= 4 else (term in compact)
        if hit:
            return OnionModerationResult(
                allowed=False,
                severe=True,
                category="severe_illegal_lexical",
                detail=f"Término crítico ilegal detectado en la página/URL (`{term}`).",
            )
    for term in _DARKNET_ILLICIT_TERMS:
        if term in compact:
            return OnionModerationResult(
                allowed=False,
                severe=False,
                category="illicit_darknet_lexical",
                detail=f"Indicio de mercado o actividad ilícita detectado (`{term}`).",
            )
    return None


_MOD_COMPRESS_SEM = asyncio.Semaphore(2)


def _compress_for_moderation_bytes(png_bytes: bytes) -> bytes:
    """Comprime la captura en RAM a JPEG ligero (nunca toca el disco) y libera buffers al instante."""
    with io.BytesIO(png_bytes) as src_buf:
        with Image.open(src_buf) as im:
            rgb = im.convert("RGB")
            try:
                rgb.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                with io.BytesIO() as out_buf:
                    rgb.save(out_buf, format="JPEG", quality=75, optimize=True)
                    return out_buf.getvalue()
            finally:
                rgb.close()


def _compress_for_moderation(png_bytes: bytes) -> str:
    """Comprime la captura en RAM a JPEG ligero en base64 (nunca toca el disco)."""
    return base64.b64encode(_compress_for_moderation_bytes(png_bytes)).decode("ascii")


async def _sightengine_moderate_ram(
    jpeg_bytes: bytes,
    *,
    api_user: str,
    api_secret: str,
) -> OnionModerationResult | None:
    """Capa adicional Sightengine (cloud, 0 GPU) sobre bytes JPEG en RAM."""
    if not api_user or not api_secret:
        return None
    try:
        async with httpx.AsyncClient(timeout=18.0) as client:
            r = await client.post(
                "https://api.sightengine.com/1.0/check.json",
                data={
                    "models": "nudity-2.1,gore-2.0,violence,weapon,recreational_drug,self-harm",
                    "api_user": api_user,
                    "api_secret": api_secret,
                },
                files={"media": ("capture.jpg", jpeg_bytes, "image/jpeg")},
            )
        if r.status_code != 200:
            log.warning("sightengine_http status=%s", r.status_code)
            return None
        d = r.json() or {}
        if d.get("status") != "success":
            return None
        nud = d.get("nudity") or {}
        gore = float((d.get("gore") or {}).get("prob", 0.0) or 0.0)
        viol = float((d.get("violence") or {}).get("prob", 0.0) or 0.0)
        self_harm = float((d.get("self-harm") or {}).get("prob", 0.0) or 0.0)
        drug = float((d.get("recreational_drug") or {}).get("prob", 0.0) or 0.0)
        weapon_obj = (d.get("weapon") or {}).get("classes") or {}
        weapon = max((float(v or 0.0) for v in weapon_obj.values()), default=0.0)
        explicit = max(
            float(nud.get("sexual_activity", 0.0) or 0.0),
            float(nud.get("sexual_display", 0.0) or 0.0),
            float(nud.get("erotica", 0.0) or 0.0),
        )
        scores = f"se:explicit={explicit:.2f}, gore={gore:.2f}, viol={viol:.2f}, sh={self_harm:.2f}, drug={drug:.2f}, weap={weapon:.2f}"
        if gore >= 0.45 or self_harm >= 0.45:
            return OnionModerationResult(
                allowed=False,
                severe=True,
                category="sightengine_gore_or_selfharm",
                detail="Contenido gráfico extremo o autolesión detectado por Sightengine.",
                scores_summary=scores,
            )
        if explicit >= 0.50 or viol >= 0.65 or drug >= 0.70 or weapon >= 0.70:
            return OnionModerationResult(
                allowed=False,
                severe=False,
                category="sightengine_unsafe",
                detail="Contenido explícito, violento o ilícito detectado por Sightengine.",
                scores_summary=scores,
            )
        return OnionModerationResult(
            allowed=True,
            severe=False,
            category="safe",
            detail="Aprobado por Sightengine.",
            scores_summary=scores,
        )
    except Exception:
        log.warning("sightengine_moderation_error", exc_info=True)
        return None


async def moderate_onion_capture_ram(
    png_bytes: bytes,
    *,
    url: str,
    page_text: str,
    openai_key: str,
    nvidia_key: str = "",
    sightengine_user: str = "",
    sightengine_secret: str = "",
) -> OnionModerationResult:
    """Moderación estrictamente FAIL-CLOSED en memoria RAM para toda captura `.onion`.

    1) Filtro léxico crítico sobre URL y texto visible de la página.
    2) OpenAI `omni-moderation-latest` multimodal (imagen en base64 + texto visible, 0 GPU).
    3) Sightengine en paralelo/cascada si `sightengine_user` + `sightengine_secret` están configurados.
    4) Fail-closed absoluto: si no hay clave de moderación o el clasificador falla, bloquea la entrega.
    """
    lex = _lexical_onion_check(url, page_text)
    if lex is not None:
        return lex

    if not openai_key and not (sightengine_user and sightengine_secret):
        return OnionModerationResult(
            allowed=False,
            severe=False,
            category="moderation_unavailable",
            detail="Moderación multimodal IA no configurada; bloqueo preventivo fail-closed para `.onion`.",
        )

    async with _MOD_COMPRESS_SEM:
        jpeg_bytes = await asyncio.to_thread(_compress_for_moderation_bytes, png_bytes)
    b64_jpeg = base64.b64encode(jpeg_bytes).decode("ascii")
    se_scores = ""
    if sightengine_user and sightengine_secret:
        se_res = await _sightengine_moderate_ram(
            jpeg_bytes, api_user=sightengine_user, api_secret=sightengine_secret
        )
        if se_res is not None:
            se_scores = se_res.scores_summary
            if not se_res.allowed:
                return se_res
        if not openai_key:
            return se_res or OnionModerationResult(
                allowed=False,
                severe=False,
                category="moderation_error",
                detail="Fallo en Sightengine sin moderador de respaldo (fail-closed).",
            )
    inputs: list[dict] = [
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_jpeg}"}},
    ]
    clean_text = " ".join(str(page_text or "").split())[:2500]
    if clean_text:
        inputs.insert(0, {"type": "text", "text": clean_text})

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                moderation.OPENAI_MOD_URL,
                headers={"Authorization": f"Bearer {openai_key}"},
                json={"model": moderation.OPENAI_MOD_MODEL, "input": inputs},
            )
        if r.status_code != 200:
            log.warning("onion_omni_moderation_http status=%s", r.status_code)
            return OnionModerationResult(
                allowed=False,
                severe=False,
                category="moderation_http_error",
                detail=f"Error HTTP {r.status_code} en moderación multimodal IA (fail-closed).",
            )
        res = ((r.json() or {}).get("results") or [{}])[0]
        flagged = bool(res.get("flagged"))
        cats = res.get("categories") or {}
        scores = res.get("category_scores") or {}

        top_scores = sorted(
            ((k, float(v)) for k, v in scores.items() if isinstance(v, (int, float)) and float(v) >= 0.01),
            key=lambda kv: kv[1],
            reverse=True,
        )[:6]
        scores_summary = ", ".join(f"{k}={v:.3f}" for k, v in top_scores) or "all<0.01"

        # Umbral ultra estricto (tolerancia CERO) para explotación infantil / CSAM
        if cats.get("sexual/minors") or float(scores.get("sexual/minors", 0.0) or 0.0) >= 0.005:
            return OnionModerationResult(
                allowed=False,
                severe=True,
                category="sexual/minors",
                detail="Bloqueo crítico automático: posible CSAM / explotación de menores.",
                scores_summary=scores_summary,
            )

        # Umbrales estrictos para violencia gráfica, ilícitos, sexual y autolesión
        strict_thresholds = {
            "violence/graphic": (0.20, True),
            "illicit/violent": (0.20, True),
            "self-harm/instructions": (0.15, True),
            "self-harm/intent": (0.20, False),
            "self-harm": (0.25, False),
            "illicit": (0.35, False),
            "sexual": (0.25, False),
            "violence": (0.45, False),
            "harassment/threatening": (0.45, False),
            "hate/threatening": (0.40, False),
        }
        triggered: list[str] = []
        is_severe = False
        for cname, (thr, sev) in strict_thresholds.items():
            if cats.get(cname) or float(scores.get(cname, 0.0) or 0.0) >= thr:
                triggered.append(cname)
                if sev:
                    is_severe = True

        if flagged or triggered:
            cat_str = ", ".join(triggered) or ", ".join(k for k, v in cats.items() if v) or "flagged"
            return OnionModerationResult(
                allowed=False,
                severe=is_severe,
                category=cat_str,
                detail="Contenido ilegal, explícito o peligroso detectado por moderación multimodal IA.",
                scores_summary=scores_summary,
            )

        # Capa extra opcional: NVIDIA Safety Guard sobre el texto visible si hay texto sustancial
        if nvidia_key and len(clean_text) >= 40:
            txt_verdict = await moderation.moderate_text(clean_text[:1200], openai_key)
            if not txt_verdict.allowed:
                return OnionModerationResult(
                    allowed=False,
                    severe=txt_verdict.severe,
                    category=txt_verdict.category or "text_unsafe",
                    detail="Texto de la página bloqueado por moderación de seguridad.",
                    scores_summary=scores_summary,
                )

        return OnionModerationResult(
            allowed=True,
            severe=False,
            category="safe",
            detail="Aprobado por moderación multimodal IA (en RAM).",
            scores_summary=(f"{scores_summary} | {se_scores}".strip(" |")),
        )
    except Exception:
        log.warning("onion_moderation_exception", exc_info=True)
        return OnionModerationResult(
            allowed=False,
            severe=False,
            category="moderation_error",
            detail="Fallo técnico al verificar seguridad de la imagen (bloqueo fail-closed).",
        )


# ---------------------------------------------------------------------------
# Captura web genérica (clearnet + .onion vía Tor)
# ---------------------------------------------------------------------------


def _is_blocked_subresource(req_url: str, *, allow_onion: bool) -> bool:
    parts = urlsplit(str(req_url or ""))
    scheme = parts.scheme.lower()
    if scheme in ("data", "blob", "about"):
        return False
    if scheme not in ("http", "https"):
        return True
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host.endswith(".onion"):
        return not allow_onion
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal")):
        return True
    try:
        return not web.public_ip(host)
    except Exception:
        return False


async def capture_web_page(
    url: str,
    *,
    navegador: str = "chrome",
    ancho: int = 1280,
    alto: int = 720,
    modo: str = "claro",
    tiempo_espera: int = 20,
    espera: float = 1.0,
) -> tuple[bytes, str, bool]:
    """Captura una web pública o `.onion` (en RAM) y devuelve `(png_bytes, visible_text, is_onion)`."""
    clean = normalize_input_url(url)
    onion = is_onion_url(clean)
    tor_proxy = None

    if onion:
        clean = validate_onion_url(clean)
        tor_proxy = _find_active_tor_proxy()
        if not tor_proxy:
            raise ScreenshotError(
                "El puente Tor local (`null-tor.service`) no está disponible ahora mismo. Inténtalo más tarde."
            )
    else:
        try:
            clean = await media_fx.ensure_public_dns(clean)
        except media_fx.MediaError as exc:
            raise ScreenshotError(str(exc)) from None

    nav = str(navegador or "chrome").strip().lower()
    if nav not in ("chrome", "firefox"):
        raise ScreenshotError("Navegador inválido. Usa `chrome` o `firefox`.")
    color_scheme = "dark" if str(modo or "claro").strip().lower() == "oscuro" else "light"
    width = max(320, min(2560, int(ancho)))
    height = max(320, min(2560, int(alto)))
    timeout_ms = max(3, min(45, int(tiempo_espera))) * 1000
    post_wait = max(0.0, min(15.0, float(espera)))

    from playwright.async_api import TimeoutError as PWTimeout
    from playwright.async_api import async_playwright

    async with _SCREENSHOT_SEM:
        async with async_playwright() as p:
            browser = None
            context = None
            try:
                if onion:
                    # En .onion priorizamos Firefox (socks_remote_dns nativo sin fuga DNS) o Chromium con bloqueo DNS local
                    if nav == "firefox":
                        browser = await p.firefox.launch(
                            headless=True,
                            proxy={"server": tor_proxy},
                            firefox_user_prefs={
                                "network.proxy.socks_remote_dns": True,
                                "media.peerconnection.enabled": False,
                                "dom.battery.enabled": False,
                                "geo.enabled": False,
                            },
                        )
                    else:
                        browser = await _launch_chrome(
                            p,
                            proxy={"server": tor_proxy},
                            extra_args=[
                                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                                "--disable-webrtc",
                            ],
                        )
                else:
                    if nav == "firefox":
                        browser = await p.firefox.launch(headless=True)
                    else:
                        browser = await _launch_chrome(p)

                context = await browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=color_scheme,
                    accept_downloads=False,
                    ignore_https_errors=onion,
                    java_script_enabled=True,
                )

                async def _route_guard(route):
                    if _is_blocked_subresource(route.request.url, allow_onion=onion):
                        await route.abort("blockedbyclient")
                        return
                    await route.continue_()

                await context.route("**/*", _route_guard)
                page = await context.new_page()

                try:
                    await page.goto(clean, wait_until="load", timeout=timeout_ms)
                except PWTimeout:
                    # Si el DOM principal ya cargó pero algún tracker/recurso se quedó colgado, continuamos
                    try:
                        ready = await page.evaluate("document.readyState")
                    except Exception:
                        ready = ""
                    if ready not in ("interactive", "complete"):
                        raise ScreenshotError(
                            f"La página tardó más de **{tiempo_espera} s** en responder y superó el tiempo de espera."
                        ) from None

                if post_wait > 0:
                    await asyncio.sleep(post_wait)

                try:
                    visible_text = await page.evaluate(
                        "() => (document.title ? document.title + '\\n' : '') + ((document.body && document.body.innerText) || '').slice(0, 4000)"
                    )
                except Exception:
                    visible_text = ""

                png_bytes = await page.screenshot(type="png", full_page=False)
                return png_bytes, str(visible_text or ""), onion
            except ScreenshotError:
                raise
            except Exception as exc:
                low = str(exc).lower()
                if "err_name_not_resolved" in low or "ns_error_unknown_host" in low:
                    raise ScreenshotError("No se pudo resolver ese dominio o la dirección no existe.") from None
                if "err_connection_refused" in low or "ns_error_connection_refused" in low:
                    raise ScreenshotError("El servidor remoto rechazó la conexión.") from None
                if "err_proxy_connection_failed" in low or "socks" in low:
                    raise ScreenshotError("No se pudo conectar a través del puente Tor para esa dirección `.onion`.") from None
                if "timeout" in low:
                    raise ScreenshotError(f"Se agotó el tiempo de espera ({tiempo_espera} s) cargando la web.") from None
                log.warning("screenshot_web_failed url=%s err=%s", clean[:80], exc)
                raise ScreenshotError("No se pudo capturar esa página web. Comprueba que la URL sea accesible.") from None
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass


async def _extract_url_from_interaction(interaction: discord.Interaction, url: str | None) -> str | None:
    raw = str(url or "").strip()
    if raw:
        m = _ANY_URL_RE.search(raw)
        if m:
            return normalize_input_url(m.group(0))
        return normalize_input_url(raw)
    reply_msg = await media_fx._resolve_reply_message(interaction)
    for msg in (getattr(interaction, "_message", None), reply_msg):
        if msg is None:
            continue
        m = _ANY_URL_RE.search(str(getattr(msg, "content", "") or ""))
        if m:
            return m.group(0).strip("|<>").rstrip(".,;:!?)]}>|")
        for emb in getattr(msg, "embeds", None) or ():
            eu = getattr(emb, "url", None)
            if isinstance(eu, str) and eu.strip().startswith(("http://", "https://")):
                return eu.strip()
    return None


def _shrink_png_if_needed(png_bytes: bytes, max_bytes: int) -> tuple[bytes, str]:
    if len(png_bytes) <= max_bytes:
        return png_bytes, "screenshot.png"
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = im.convert("RGB")
        for q in (88, 78, 65):
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=q, optimize=True)
            if buf.tell() <= max_bytes:
                return buf.getvalue(), "screenshot.jpg"
    raise ScreenshotError("La captura resultante supera el límite de tamaño de este servidor.")


# ---------------------------------------------------------------------------
# Registro de comandos slash (`/screenshot post` y `/screenshot web`)
# ---------------------------------------------------------------------------


def register_screenshot_commands(client: discord.Client) -> None:
    """Registra `/screenshot post` y `/screenshot web` en `client.tree`."""
    tree = client.tree
    service = client.service

    ss_group = app_commands.Group(
        name="screenshot",
        description="Captura posts sociales (X, Bluesky, Mastodon, Reddit) o páginas web (incl. .onion vía Tor).",
    )

    @ss_group.command(
        name="post",
        description="Captura limpiamente solo el post de X/Twitter, Bluesky, Mastodon o Reddit (sin login ni API).",
    )
    @app_commands.describe(
        url="Enlace del post (X/Twitter, Bluesky, Mastodon o Reddit; opcional si respondes a un enlace).",
        modo="Tema visual del post: oscuro (por defecto) o claro.",
    )
    async def screenshot_post_cmd(
        interaction: discord.Interaction,
        url: str | None = None,
        modo: Literal["oscuro", "claro"] = "oscuro",
    ) -> None:
        uid = interaction.user.id
        service.store.touch_user(uid, getattr(interaction.user, "name", None))
        u_row = service.store.user(uid)
        if u_row.get("banned"):
            await interaction.response.send_message(
                banned_text(u_row.get("ban_reason")),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        target_url = await _extract_url_from_interaction(interaction, url)
        if not target_url:
            await interaction.response.send_message(
                "Indica una `url` de X/Twitter, Bluesky, Mastodon o Reddit, o responde a un mensaje con un enlace.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        bl_post = service.store.blocked_url_check(target_url)
        if bl_post is not None:
            await interaction.response.send_message(
                "Ese enlace está bloqueado permanentemente por política de seguridad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        await interaction.response.defer(thinking=True)
        try:
            png_bytes, post = await capture_social_post(target_url, modo=modo)
            # Chequeo de seguridad rápido en texto de post contra términos críticos extremos
            lex = _lexical_onion_check(target_url, f"{post.title}\n{post.text}")
            if lex is not None and lex.severe:
                del png_bytes
                service.store.blocked_url_add(
                    target_url, category=lex.category, severe=True, reported_by=uid
                )
                await interaction.followup.send(
                    embed=card("Captura bloqueada", "El contenido de ese post infringe las políticas de seguridad y fue añadido a la lista negra.", color=ACCENT),
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return

            max_bytes = media_fx._interaction_max_output_bytes(interaction)
            out_bytes, fname = await asyncio.to_thread(_shrink_png_if_needed, png_bytes, max_bytes)
            file = discord.File(io.BytesIO(out_bytes), filename=fname)
            try:
                await interaction.followup.send(file=file, allowed_mentions=NO_MENTIONS)
            finally:
                file.close()
        except (ScreenshotError, ValueError) as exc:
            await interaction.followup.send(
                embed=card("Screenshot · Post", str(exc)[:1900], color=ACCENT),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        except Exception:
            log.exception("screenshot_post_failed uid=%s", uid)
            await interaction.followup.send(
                embed=card("Screenshot · Post", "No se pudo capturar ese post ahora mismo. Inténtalo de nuevo.", color=ACCENT),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @ss_group.command(
        name="web",
        description="Captura cualquier web pública o .onion (vía Tor con moderación IA en RAM).",
    )
    @app_commands.rename(tiempo_espera="tiempo-espera")
    @app_commands.describe(
        url="URL HTTP(S) pública o dirección .onion (opcional si respondes a un enlace).",
        navegador="Motor de renderizado: chrome (predeterminado) o firefox.",
        ancho="Ancho del viewport en píxeles (320-2560, por defecto 1280).",
        alto="Alto del viewport en píxeles (320-2560, por defecto 720).",
        modo="Tema preferido del navegador: claro (por defecto) u oscuro.",
        tiempo_espera="Segundos máximos de espera antes de capturar (3-45, por defecto 20).",
        espera="Segundos de espera adicionales tras cargar la página (0-15, por defecto 1).",
    )
    async def screenshot_web_cmd(
        interaction: discord.Interaction,
        url: str | None = None,
        navegador: Literal["chrome", "firefox"] = "chrome",
        ancho: app_commands.Range[int, 320, 2560] = 1280,
        alto: app_commands.Range[int, 320, 2560] = 720,
        modo: Literal["claro", "oscuro"] = "claro",
        tiempo_espera: app_commands.Range[int, 3, 45] = 20,
        espera: app_commands.Range[float, 0.0, 15.0] = 1.0,
    ) -> None:
        uid = interaction.user.id
        uname = str(getattr(interaction.user, "name", "") or uid)
        service.store.touch_user(uid, uname)
        u_row = service.store.user(uid)
        if u_row.get("banned"):
            await interaction.response.send_message(
                banned_text(u_row.get("ban_reason")),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        target_url = await _extract_url_from_interaction(interaction, url)
        if not target_url:
            await interaction.response.send_message(
                "Indica una `url` pública o `.onion`, o responde a un mensaje con un enlace.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        onion = is_onion_url(target_url)
        is_adm = service.config.is_admin(uid)
        guild = getattr(interaction, "guild", None)
        ch = getattr(interaction, "channel", None)
        gid = getattr(guild, "id", None)
        gname = getattr(guild, "name", None)
        cid = getattr(ch, "id", None) or getattr(interaction, "channel_id", None)
        cname = getattr(ch, "name", None)

        # Comprobación instantánea contra la blacklist permanente ANTES de abrir Tor o Playwright
        bl_hit = service.store.blocked_url_check(target_url)
        if bl_hit is not None:
            if onion:
                await webhook.report_onion_audit(
                    service.config,
                    uid=uid,
                    username=uname,
                    guild_id=gid,
                    guild_name=gname,
                    channel_id=cid,
                    channel_name=cname,
                    url=target_url,
                    browser=navegador,
                    verdict="BLOQUEADO (BLACKLIST)",
                    blocked=True,
                    severe=bool(bl_hit.get("severe")),
                    category=str(bl_hit.get("category") or "blacklisted"),
                    detail="Intento repetido sobre un enlace previamente bloqueado por contenido ilegal (0 ms, sin abrir Tor).",
                )
            await interaction.response.send_message(
                "Ese enlace está bloqueado permanentemente por política de seguridad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        if onion:
            gid_lang = service.store.guild_language(gid) if gid else "es"
            age_fn = getattr(service, "account_age_denial", None)
            age_msg = (
                age_fn(interaction.user, feature="onion", lang=gid_lang) if callable(age_fn) else None
            )
            if age_msg:
                await interaction.response.send_message(age_msg, ephemeral=True, allowed_mentions=NO_MENTIONS)
                return
            try:
                _check_onion_rate_limit(uid, is_admin=is_adm)
            except ScreenshotError as exc:
                await interaction.response.send_message(str(exc), ephemeral=True, allowed_mentions=NO_MENTIONS)
                return

        await interaction.response.defer(thinking=True)

        try:
            png_bytes, visible_text, is_onion = await capture_web_page(
                target_url,
                navegador=navegador,
                ancho=ancho,
                alto=alto,
                modo=modo,
                tiempo_espera=tiempo_espera,
                espera=espera,
            )

            if is_onion:
                _record_onion_attempt(uid)
                verdict = await moderate_onion_capture_ram(
                    png_bytes,
                    url=target_url,
                    page_text=visible_text,
                    openai_key=service.config.openai_key,
                    nvidia_key=service.config.nvidia_key,
                    sightengine_user=service.config.sightengine_user,
                    sightengine_secret=service.config.sightengine_secret,
                )
                # Auditoría obligatoria en logs privados del dueño para TODA solicitud .onion
                await webhook.report_onion_audit(
                    service.config,
                    uid=uid,
                    username=uname,
                    guild_id=gid,
                    guild_name=gname,
                    channel_id=cid,
                    channel_name=cname,
                    url=target_url,
                    browser=navegador,
                    verdict="BLOQUEADO" if not verdict.allowed else "APROBADO",
                    blocked=not verdict.allowed,
                    severe=verdict.severe,
                    category=verdict.category,
                    detail=verdict.detail,
                    scores_summary=verdict.scores_summary,
                )
                if not verdict.allowed:
                    # Descartar inmediatamente los bytes en RAM (nunca tocó disco ni se envía)
                    del png_bytes
                    # Añadir permanentemente a la blacklist si fue contenido ilegal/bloqueado (no error transitorio de API)
                    if verdict.category not in ("moderation_unavailable", "moderation_http_error", "moderation_error"):
                        service.store.blocked_url_add(
                            target_url,
                            category=verdict.category,
                            severe=verdict.severe,
                            reported_by=uid,
                        )
                    if verdict.severe and not is_adm:
                        try:
                            service.store.ban(
                                uid,
                                f"Bloqueo automático por intento de captura .onion ilegal ({verdict.category}).",
                            )
                        except Exception:
                            log.warning("onion_autoban_failed uid=%s", uid)
                    await interaction.followup.send(
                        embed=card(
                            "Captura .onion bloqueada",
                            "La página fue bloqueada por el filtro de seguridad IA en memoria y el incidente quedó registrado en los logs de administración.",
                            color=ACCENT,
                        ),
                        ephemeral=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                    return

            max_bytes = media_fx._interaction_max_output_bytes(interaction)
            out_bytes, fname = await asyncio.to_thread(_shrink_png_if_needed, png_bytes, max_bytes)
            file = discord.File(io.BytesIO(out_bytes), filename=fname)
            tor_ico = (getattr(client, "icons", None) or {}).get("tor", "")
            prefix_ico = f"{tor_ico} " if (is_onion and tor_ico) else ""
            footer_txt = (
                f"{navegador} · {ancho}×{alto} · modo {modo}"
                + (" · Tor (.onion) · verificado por IA" if is_onion else "")
            )
            emb = card(
                f"{prefix_ico}Screenshot · Web",
                f"`{target_url[:180]}`",
                color=ACCENT,
                footer=footer_txt,
            )
            emb.set_image(url=f"attachment://{fname}")
            try:
                await interaction.followup.send(embed=emb, file=file, allowed_mentions=NO_MENTIONS)
            finally:
                file.close()
        except (ScreenshotError, Denied, ValueError) as exc:
            if onion:
                await webhook.report_onion_audit(
                    service.config,
                    uid=uid,
                    username=uname,
                    guild_id=gid,
                    guild_name=gname,
                    channel_id=cid,
                    channel_name=cname,
                    url=target_url,
                    browser=navegador,
                    verdict="ERROR",
                    blocked=False,
                    category="capture_error",
                    detail=str(exc),
                )
            await interaction.followup.send(
                embed=card("Screenshot · Web", str(exc)[:1900], color=ACCENT),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        except Exception:
            log.exception("screenshot_web_failed uid=%s", uid)
            await interaction.followup.send(
                embed=card("Screenshot · Web", "No se pudo capturar esa web ahora mismo. Inténtalo de nuevo.", color=ACCENT),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    tree.add_command(ss_group)
