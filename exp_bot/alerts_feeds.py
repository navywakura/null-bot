"""Motor universal de feeds RSS/Atom y monitoreo social para `/alerta rss` y `/alerta social`.

Características:
- Protección SSRF estricta (solo http/https, bloqueo de IPs privadas/locales/reservadas).
- Autodetección de feeds RSS 2.0 / Atom 1.0 / RDF desde URLs de sitios normales.
- Presets rápidos (noticias, tecnología/seguridad, anime, películas, ciencia/IA, GitHub, Reddit).
- Monitoreo social: YouTube (Atom oficial), Bluesky (RSS oficial), Reddit (RSS oficial),
  GitHub (Atom oficial), Twitch (estado en directo), TikTok (`yt-dlp` + RSSHub),
  X/Twitter e Instagram (puentes Nitter/RSSHub).
- Soporte de ETag / If-Modified-Since y filtrado opcional por palabras clave.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import json
import logging
import re
import socket
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

log = logging.getLogger(__name__)

MAX_FEED_BYTES = 1_500_000
FETCH_TIMEOUT = 10.0
USER_AGENT = "NullBot/2.4 (+https://echocore.dev/null; RSS/Social Monitor)"

INTERVAL_MINUTES_MAP: dict[str, int] = {
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "6h": 360,
    "12h": 720,
    "24h": 1440,
}

# Presets populares organizados por categoría (valor -> (etiqueta, url_feed))
RSS_PRESETS: dict[str, tuple[str, str]] = {
    # Noticias
    "elpais": ("Noticias · El País", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada"),
    "bbc": ("Noticias · BBC Mundo", "https://feeds.bbci.co.uk/mundo/rss.xml"),
    "20minutos": ("Noticias · 20Minutos", "https://www.20minutos.es/rss/"),
    "dw": ("Noticias · DW Español", "https://rss.dw.com/xml/rss-sp-all"),
    "reuters": (
        "Noticias · Reuters World",
        "https://news.google.com/rss/search?q=site:reuters.com&hl=en-US&gl=US&ceid=US:en",
    ),
    # Tecnología y ciberseguridad
    "xataka": ("Tech · Xataka", "https://www.xataka.com/feedburner.xml"),
    "genbeta": ("Tech · Genbeta", "https://www.genbeta.com/feedburner.xml"),
    "hackernews": ("Tech · Hacker News", "https://hnrss.org/frontpage"),
    "thehackernews": ("Seguridad · The Hacker News", "https://feeds.feedburner.com/TheHackersNews"),
    "bleepingcomputer": ("Seguridad · BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
    "incibe": ("Seguridad · INCIBE Avisos", "https://www.incibe.es/incibe-cert/alerta-temprana/avisos/feed"),
    # Anime y manga
    "ann": ("Anime · Anime News Network", "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=us"),
    "mal": ("Anime · MyAnimeList News", "https://myanimelist.net/rss/news.xml"),
    "somoskudasai": ("Anime · SomosKudasai", "https://somoskudasai.com/feed/"),
    "ramenparados": ("Anime · Ramen Para Dos", "https://ramenparados.com/feed/"),
    # Películas y series
    "espinof": ("Cine · Espinof", "https://www.espinof.com/feedburner.xml"),
    "sensacine": ("Cine · SensaCine", "https://www.sensacine.com/rss/noticias.xml"),
    "collider": ("Cine · Collider", "https://collider.com/feed/"),
    # Ciencia e IA
    "arxiv_ai": ("IA · arXiv cs.AI", "https://rss.arxiv.org/rss/cs.AI"),
    "openai": ("IA · OpenAI News", "https://openai.com/news/rss.xml"),
    "huggingface": ("IA · Hugging Face Blog", "https://huggingface.co/blog/feed.xml"),
}

SOCIAL_PLATFORMS: dict[str, str] = {
    "youtube": "YouTube",
    "x": "X (Twitter)",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "twitch": "Twitch",
    "bluesky": "Bluesky",
    "reddit": "Reddit",
    "github": "GitHub",
}

_X_RSS_BRIDGES = (
    "https://xcancel.com/{user}/rss",
    "https://nitter.poast.org/{user}/rss",
    "https://nitter.privacydev.net/{user}/rss",
    "https://rsshub.app/twitter/user/{user}",
)

_IG_RSS_BRIDGES = (
    "https://rsshub.app/instagram/user/{user}",
    "https://rsshub.rssforever.com/instagram/user/{user}",
)

_TIKTOK_RSS_BRIDGES = (
    "https://rsshub.app/tiktok/user/@{user}",
    "https://rsshub.rssforever.com/tiktok/user/@{user}",
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_LINK_FEED_RE = re.compile(
    r"<link\b[^>]*rel=[\"'][^\"']*alternate[^\"']*[\"'][^>]*>",
    re.IGNORECASE,
)
_HREF_RE = re.compile(r"href=[\"']([^\"']+)[\"']", re.IGNORECASE)
_TYPE_RE = re.compile(r"type=[\"']([^\"']+)[\"']", re.IGNORECASE)
_IMG_SRC_RE = re.compile(r"<img\b[^>]*src=[\"'](https?://[^\"']+)[\"']", re.IGNORECASE)
_YT_CHANNEL_ID_RE = re.compile(r"(?:channel_id=|/channel/|\"externalId\"\s*:\s*\"|\"browseId\"\s*:\s*\")(UC[A-Za-z0-9_-]{20,26})")


@dataclass
class FeedItem:
    key: str
    title: str
    link: str
    summary: str = ""
    published: str = ""
    image_url: str = ""
    author: str = ""


@dataclass
class FeedResult:
    feed_url: str
    title: str
    items: list[FeedItem]
    etag: str = ""
    last_modified: str = ""
    not_modified: bool = False


class FeedError(Exception):
    """Error controlado y amigable para mostrar al usuario."""


def _is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def validate_public_url(url: str) -> str:
    """Valida que la URL sea pública (http/https) y no apunte a direcciones privadas (SSRF)."""
    raw = str(url or "").strip()
    if not raw:
        raise FeedError("Debes indicar una URL o fuente válida.")
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise FeedError("Solo se permiten enlaces `http://` o `https://`.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host:
        raise FeedError("El dominio indicado no es válido.")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal", ".localhost", ".onion")):
        raise FeedError("No se permiten direcciones locales, internas ni `.onion` en alertas RSS.")
    try:
        # Si ya es IP literal, comprobar directamente
        ipaddress.ip_address(host)
        if _is_ip_blocked(host):
            raise FeedError("Dirección IP privada o reservada bloqueada por seguridad.")
        return raw
    except ValueError:
        pass

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FeedError(f"No se pudo resolver el dominio `{host}`.") from exc
    if not infos:
        raise FeedError(f"No se encontraron direcciones para `{host}`.")
    for info in infos:
        sockaddr = info[4]
        if sockaddr and _is_ip_blocked(str(sockaddr[0])):
            raise FeedError("El destino resuelve a una IP privada o reservada y fue bloqueado.")
    return raw


def _clean_html(raw: str, *, max_len: int = 240) -> str:
    text = html.unescape(_HTML_TAG_RE.sub(" ", str(raw or "")))
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in elem:
        if _local_tag(child.tag) in wanted:
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return ""


def _extract_item_image(elem: ET.Element, raw_html: str = "") -> str:
    for child in elem:
        ltag = _local_tag(child.tag)
        if ltag in ("thumbnail", "content"):
            url = (child.attrib.get("url") or "").strip()
            mtype = (child.attrib.get("type") or "").lower()
            medium = (child.attrib.get("medium") or "").lower()
            if url.startswith(("http://", "https://")) and (
                ltag == "thumbnail" or medium == "image" or mtype.startswith("image/") or not mtype
            ):
                return url
        elif ltag == "enclosure":
            url = (child.attrib.get("url") or "").strip()
            mtype = (child.attrib.get("type") or "").lower()
            if url.startswith(("http://", "https://")) and mtype.startswith("image/"):
                return url
        elif ltag == "group":
            nested = _extract_item_image(child)
            if nested:
                return nested
    if raw_html:
        m = _IMG_SRC_RE.search(raw_html)
        if m:
            return m.group(1)
    return ""


def parse_feed_xml(xml_text: str, *, feed_url: str = "") -> FeedResult:
    """Parsea RSS 2.0, Atom 1.0 y RDF/RSS 1.0 sin dependencias externas."""
    cleaned = str(xml_text or "").lstrip("\ufeff \t\r\n")
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise FeedError("El contenido recibido no es un feed RSS/Atom válido.") from exc

    rtag = _local_tag(root.tag)
    items: list[FeedItem] = []
    feed_title = ""

    if rtag == "feed":
        # Atom 1.0 (YouTube, GitHub, Reddit Atom, blogs modernos)
        feed_title = _clean_html(_child_text(root, "title"), max_len=90)
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = _clean_html(_child_text(entry, "title"), max_len=200) or "Nueva publicación"
            link = ""
            for child in entry:
                if _local_tag(child.tag) == "link":
                    href = (child.attrib.get("href") or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    if href and (rel == "alternate" or not link):
                        link = href
                        if rel == "alternate":
                            break
            if not link:
                link = _child_text(entry, "id")
            guid = _child_text(entry, "id") or link or title
            raw_sum = _child_text(entry, "summary", "content", "description")
            summary = _clean_html(raw_sum, max_len=220)
            published = _child_text(entry, "published", "updated")
            image_url = _extract_item_image(entry, raw_sum)
            # Miniatura directa de YouTube si viene yt:videoId
            if not image_url:
                yt_vid = _child_text(entry, "videoid")
                if yt_vid:
                    image_url = f"https://i.ytimg.com/vi/{yt_vid}/hqdefault.jpg"
            author = ""
            for child in entry:
                if _local_tag(child.tag) == "author":
                    author = _clean_html(_child_text(child, "name"), max_len=80)
                    break
            items.append(
                FeedItem(
                    key=guid[:240],
                    title=title,
                    link=link[:400],
                    summary=summary,
                    published=published[:40],
                    image_url=image_url[:400],
                    author=author,
                )
            )
    else:
        # RSS 2.0 (<rss><channel><item>) o RDF (<rdf:RDF><channel>...<item>)
        channel = None
        for child in root:
            if _local_tag(child.tag) == "channel":
                channel = child
                break
        if channel is not None:
            feed_title = _clean_html(_child_text(channel, "title"), max_len=90)
            item_nodes = [c for c in channel if _local_tag(c.tag) == "item"]
            if not item_nodes:
                item_nodes = [c for c in root if _local_tag(c.tag) == "item"]
        else:
            item_nodes = [c for c in root if _local_tag(c.tag) == "item"]

        for node in item_nodes:
            title = _clean_html(_child_text(node, "title"), max_len=200) or "Nueva publicación"
            link = _child_text(node, "link")
            guid = _child_text(node, "guid") or link or title
            raw_desc = _child_text(node, "description", "encoded", "summary")
            summary = _clean_html(raw_desc, max_len=220)
            published = _child_text(node, "pubdate", "date", "published")
            image_url = _extract_item_image(node, raw_desc)
            author = _clean_html(_child_text(node, "creator", "author"), max_len=80)
            items.append(
                FeedItem(
                    key=guid[:240],
                    title=title,
                    link=link[:400],
                    summary=summary,
                    published=published[:40],
                    image_url=image_url[:400],
                    author=author,
                )
            )

    if not feed_title:
        feed_title = (urlparse(feed_url).hostname or "RSS").replace("www.", "")
    return FeedResult(feed_url=feed_url, title=feed_title, items=items[:20])


async def _safe_http_get(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    accept: str = "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.8, */*;q=0.5",
) -> tuple[int, str, dict[str, str], str]:
    """Descarga HTTP segura validando cada salto de redirección contra SSRF."""
    current = await validate_public_url(url)
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=False) as client:
        for _ in range(5):
            resp = await client.get(current, headers=headers)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location")
                if not loc:
                    break
                nxt = urljoin(current, loc)
                current = await validate_public_url(nxt)
                continue
            if resp.status_code == 304:
                return 304, "", dict(resp.headers), current
            if resp.status_code >= 400:
                raise FeedError(f"El servidor respondió HTTP {resp.status_code} para `{current}`.")
            raw = resp.content[: MAX_FEED_BYTES + 1]
            if len(raw) > MAX_FEED_BYTES:
                raise FeedError("El feed supera el tamaño máximo permitido (1.5 MB).")
            text = raw.decode(resp.encoding or "utf-8", errors="replace")
            return resp.status_code, text, dict(resp.headers), current
    raise FeedError("Demasiadas redirecciones al consultar el feed.")


def _extract_feed_links_from_html(html_text: str, base_url: str) -> list[str]:
    found: list[str] = []
    for tag in _LINK_FEED_RE.findall(html_text or ""):
        tmatch = _TYPE_RE.search(tag)
        if not tmatch:
            continue
        mime = tmatch.group(1).lower()
        if "rss" not in mime and "atom" not in mime and "xml" not in mime:
            continue
        hmatch = _HREF_RE.search(tag)
        if not hmatch:
            continue
        candidate = urljoin(base_url, html.unescape(hmatch.group(1).strip()))
        if candidate not in found:
            found.append(candidate)
    return found


def resolve_rss_shortcut(raw_input: str) -> tuple[str | None, str]:
    """Resuelve presets (`xataka`, `ann`, `elpais`...) y atajos (`github:o/r`, `reddit:sub`, `r/sub`)."""
    token = str(raw_input or "").strip()
    low = token.lower()
    if low in RSS_PRESETS:
        label, url = RSS_PRESETS[low]
        return label, url
    if low.startswith("github:"):
        repo = token.split(":", 1)[1].strip().strip("/")
        if "/" in repo:
            return f"GitHub · {repo}", f"https://github.com/{repo}/releases.atom"
        return f"GitHub · {repo}", f"https://github.com/{repo}.atom"
    if low.startswith("reddit:") or low.startswith("r/"):
        sub = token.split(":", 1)[1] if ":" in token else token[2:]
        sub = sub.strip().strip("/")
        return f"Reddit · r/{sub}", f"https://www.reddit.com/r/{sub}/new.rss"
    if low.startswith("arxiv:"):
        cat = token.split(":", 1)[1].strip()
        return f"arXiv · {cat}", f"https://rss.arxiv.org/rss/{cat}"
    # URLs conocidas de GitHub / Reddit
    parsed = urlparse(token if token.startswith(("http://", "https://")) else f"https://{token}")
    host = (parsed.hostname or "").lower().replace("www.", "")
    parts = [p for p in parsed.path.split("/") if p]
    if host == "github.com" and len(parts) >= 2 and not parsed.path.endswith(".atom"):
        return f"GitHub · {parts[0]}/{parts[1]}", f"https://github.com/{parts[0]}/{parts[1]}/releases.atom"
    if host in ("reddit.com", "old.reddit.com") and len(parts) >= 2 and parts[0] in ("r", "u", "user"):
        if not parsed.path.endswith(".rss"):
            base_path = f"/{parts[0]}/{parts[1]}"
            suffix = "/new.rss" if parts[0] == "r" else "/submitted.rss"
            return f"Reddit · {parts[0]}/{parts[1]}", f"https://www.reddit.com{base_path}{suffix}"
    return None, token


async def fetch_rss_feed(
    url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    discover: bool = True,
) -> FeedResult:
    """Descarga y parsea un feed RSS/Atom. Si `discover=True`, autodetecta el feed en páginas HTML."""
    status, body, headers, final_url = await _safe_http_get(
        url,
        etag=etag,
        last_modified=last_modified,
    )
    if status == 304:
        return FeedResult(
            feed_url=final_url,
            title="",
            items=[],
            etag=headers.get("etag", etag),
            last_modified=headers.get("last-modified", last_modified),
            not_modified=True,
        )

    # Intento directo de parseo XML
    try:
        res = parse_feed_xml(body, feed_url=final_url)
        res.etag = headers.get("etag", "")
        res.last_modified = headers.get("last-modified", "")
        return res
    except FeedError:
        if not discover:
            raise

    # Autodetección desde HTML (<link rel="alternate">) + rutas comunes
    candidates = _extract_feed_links_from_html(body, final_url)
    base_root = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
    for fallback in ("/feed", "/rss", "/rss.xml", "/atom.xml", "/index.xml"):
        cand = urljoin(base_root, fallback)
        if cand not in candidates:
            candidates.append(cand)

    for cand in candidates[:6]:
        try:
            st2, body2, hdr2, url2 = await _safe_http_get(cand)
            if st2 == 200 and body2:
                res = parse_feed_xml(body2, feed_url=url2)
                res.etag = hdr2.get("etag", "")
                res.last_modified = hdr2.get("last-modified", "")
                return res
        except Exception:
            continue

    raise FeedError(
        "No encontré ningún feed RSS/Atom válido en esa página. "
        "Prueba a pegar el enlace directo al `.xml`/`.rss` o elige un preset del menú."
    )


def _clean_handle(raw: str, platform: str) -> str:
    s = str(raw or "").strip()
    if s.startswith(("http://", "https://")):
        parsed = urlparse(s)
        parts = [p for p in parsed.path.split("/") if p]
        if platform == "youtube":
            if len(parts) >= 2 and parts[0] in ("channel", "c", "user"):
                return f"{parts[0]}/{parts[1]}"
            if parts:
                return parts[0]
        elif platform == "reddit":
            if len(parts) >= 2 and parts[0] in ("r", "u", "user"):
                return f"{parts[0]}/{parts[1]}"
        elif platform == "github":
            if len(parts) >= 2:
                return f"{parts[0]}/{parts[1]}"
            if parts:
                return parts[0]
        elif platform == "bluesky":
            if len(parts) >= 2 and parts[0] == "profile":
                return parts[1].lstrip("@")
        elif parts:
            return parts[0].lstrip("@")
    return s.lstrip("@").strip("/")


async def _resolve_youtube_channel_id(account: str) -> str:
    clean = str(account or "").strip()
    if re.fullmatch(r"UC[A-Za-z0-9_-]{20,26}", clean):
        return clean
    if clean.startswith("channel/"):
        cid = clean.split("/", 1)[1]
        if re.fullmatch(r"UC[A-Za-z0-9_-]{20,26}", cid):
            return cid
    if clean.startswith(("http://", "https://")):
        page_url = clean
    elif clean.startswith("@"):
        page_url = f"https://www.youtube.com/{clean}"
    elif "/" in clean:
        page_url = f"https://www.youtube.com/{clean}"
    else:
        page_url = f"https://www.youtube.com/@{clean}"

    _st, body, _hdr, _final = await _safe_http_get(page_url, accept="text/html")
    m = _YT_CHANNEL_ID_RE.search(body)
    if not m:
        raise FeedError(f"No pude resolver el canal de YouTube para `{account}`. Prueba con el `@handle` o enlace del canal.")
    return m.group(1)


async def _fetch_twitch_live(username: str) -> FeedResult:
    user = re.sub(r"[^a-zA-Z0-9_]", "", username.lower())
    if not user:
        raise FeedError("Usuario de Twitch inválido.")
    url = f"https://www.twitch.tv/{user}"
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=True) as client:
            r_up = await client.get(
                f"https://decapi.me/twitch/uptime/{user}",
                headers={"User-Agent": USER_AGENT},
            )
            if r_up.status_code >= 400:
                raise FeedError(f"No se pudo consultar Twitch para `{user}`.")
            up_txt = r_up.text.strip()
            low = up_txt.lower()
            if "offline" in low or "no user" in low or "not found" in low:
                if "no user" in low or "not found" in low:
                    raise FeedError(f"No existe el canal de Twitch `{user}`.")
                return FeedResult(feed_url=f"twitch:{user}", title=f"Twitch · {user}", items=[])
            r_title = await client.get(
                f"https://decapi.me/twitch/title/{user}",
                headers={"User-Agent": USER_AGENT},
            )
            r_game = await client.get(
                f"https://decapi.me/twitch/game/{user}",
                headers={"User-Agent": USER_AGENT},
            )
            title = r_title.text.strip()[:180] if r_title.status_code == 200 else f"{user} está en directo"
            game = r_game.text.strip()[:80] if r_game.status_code == 200 else ""
            # Clave estable por transmisión (título + juego + fecha del día)
            import time as _t

            day_bucket = int(_t.time() // 21600)  # ventana de 6 h por directo
            item = FeedItem(
                key=f"twitch:{user}:{day_bucket}:{title[:60]}",
                title=f"🔴 {user} está en directo en Twitch",
                link=url,
                summary=f"**{title}**" + (f"\nCategoría: {game}" if game else "") + f"\nEn vivo desde hace: {up_txt}",
                author=user,
            )
            return FeedResult(feed_url=f"twitch:{user}", title=f"Twitch · {user}", items=[item])
    except FeedError:
        raise
    except Exception as exc:
        raise FeedError(f"Error consultando Twitch para `{user}`: {exc}") from exc


async def _fetch_tiktok_ytdlp(username: str) -> FeedResult:
    user = re.sub(r"[^a-zA-Z0-9._]", "", username.lstrip("@"))
    if not user:
        raise FeedError("Usuario de TikTok inválido.")
    profile_url = f"https://www.tiktok.com/@{user}"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yt_dlp",
        "--flat-playlist",
        "--playlist-end",
        "5",
        "--dump-single-json",
        "--no-warnings",
        "--quiet",
        profile_url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=14.0)
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
        except Exception:
            pass
        raise FeedError(f"TikTok tardó demasiado en responder para `@{user}`.") from exc
    if proc.returncode != 0 or not stdout:
        raise FeedError(f"No pude obtener publicaciones recientes de TikTok para `@{user}`.")
    try:
        data = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise FeedError(f"Respuesta inválida de TikTok para `@{user}`.") from exc
    entries = data.get("entries") or []
    items: list[FeedItem] = []
    for ent in entries[:8]:
        if not isinstance(ent, dict):
            continue
        vid = str(ent.get("id") or ent.get("url") or "").strip()
        link = str(ent.get("webpage_url") or ent.get("url") or f"{profile_url}/video/{vid}")
        title = _clean_html(str(ent.get("title") or ent.get("description") or f"Nuevo vídeo de @{user}"), max_len=180)
        thumb = str(ent.get("thumbnail") or "")
        if not thumb and isinstance(ent.get("thumbnails"), list) and ent["thumbnails"]:
            thumb = str(ent["thumbnails"][-1].get("url") or "")
        items.append(
            FeedItem(
                key=f"tiktok:{user}:{vid or link}",
                title=title,
                link=link,
                summary=f"Nueva publicación de `@{user}` en TikTok.",
                image_url=thumb,
                author=f"@{user}",
            )
        )
    return FeedResult(feed_url=f"tiktok:{user}", title=f"TikTok · @{user}", items=items)


async def fetch_social_feed(
    platform: str,
    account: str,
    *,
    resolved_target: str = "",
    etag: str = "",
    last_modified: str = "",
) -> FeedResult:
    """Resuelve y obtiene publicaciones recientes de una cuenta social."""
    plat = str(platform or "").strip().lower()
    if plat not in SOCIAL_PLATFORMS:
        raise FeedError(f"Plataforma no soportada: `{plat}`.")

    if plat == "youtube":
        if resolved_target.startswith("https://www.youtube.com/feeds/videos.xml"):
            feed_url = resolved_target
        else:
            cid = await _resolve_youtube_channel_id(account)
            feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
        res = await fetch_rss_feed(feed_url, etag=etag, last_modified=last_modified, discover=False)
        if not res.title.lower().startswith("youtube"):
            res.title = f"YouTube · {res.title}"
        return res

    if plat == "bluesky":
        handle = _clean_handle(account, "bluesky")
        if "." not in handle:
            handle = f"{handle}.bsky.social"
        feed_url = resolved_target or f"https://bsky.app/profile/{handle}/rss"
        res = await fetch_rss_feed(feed_url, etag=etag, last_modified=last_modified, discover=False)
        res.title = f"Bluesky · @{handle}"
        return res

    if plat == "reddit":
        handle = _clean_handle(account, "reddit")
        if resolved_target.startswith("http"):
            feed_url = resolved_target
        elif handle.startswith(("r/", "u/", "user/")):
            suffix = "/new.rss" if handle.startswith("r/") else "/submitted.rss"
            feed_url = f"https://www.reddit.com/{handle}{suffix}"
        else:
            feed_url = f"https://www.reddit.com/user/{handle}/submitted.rss"
        res = await fetch_rss_feed(feed_url, etag=etag, last_modified=last_modified, discover=False)
        res.title = f"Reddit · {handle}"
        return res

    if plat == "github":
        handle = _clean_handle(account, "github")
        if resolved_target.startswith("http"):
            feed_url = resolved_target
        elif "/" in handle:
            feed_url = f"https://github.com/{handle}/releases.atom"
        else:
            feed_url = f"https://github.com/{handle}.atom"
        res = await fetch_rss_feed(feed_url, etag=etag, last_modified=last_modified, discover=False)
        res.title = f"GitHub · {handle}"
        return res

    if plat == "twitch":
        user = resolved_target.split(":", 1)[1] if resolved_target.startswith("twitch:") else _clean_handle(account, "twitch")
        return await _fetch_twitch_live(user)

    if plat == "tiktok":
        user = resolved_target.split(":", 1)[1] if resolved_target.startswith("tiktok:") else _clean_handle(account, "tiktok")
        try:
            return await _fetch_tiktok_ytdlp(user)
        except FeedError:
            # Fallback a puentes RSSHub si yt-dlp falla
            for tmpl in _TIKTOK_RSS_BRIDGES:
                try:
                    res = await fetch_rss_feed(tmpl.format(user=user), etag=etag, last_modified=last_modified, discover=False)
                    res.title = f"TikTok · @{user}"
                    return res
                except Exception:
                    continue
            raise

    if plat == "x":
        user = _clean_handle(account, "x")
        if not user:
            raise FeedError("Indica un usuario válido de X (ej. `@elonmusk`).")
        bridges = [resolved_target] if resolved_target.startswith("http") else []
        for tmpl in _X_RSS_BRIDGES:
            u = tmpl.format(user=user)
            if u not in bridges:
                bridges.append(u)
        for cand in bridges:
            try:
                res = await fetch_rss_feed(cand, etag=etag, last_modified=last_modified, discover=False)
                res.title = f"X · @{user}"
                return res
            except Exception:
                continue
        raise FeedError(
            f"Los puentes públicos de X están limitados ahora mismo para `@{user}`. "
            "Si tienes un feed propio (Nitter/RSSHub), puedes añadirlo directamente con `/alerta rss`."
        )

    if plat == "instagram":
        user = _clean_handle(account, "instagram")
        if not user:
            raise FeedError("Indica un usuario válido de Instagram.")
        bridges = [resolved_target] if resolved_target.startswith("http") else []
        for tmpl in _IG_RSS_BRIDGES:
            u = tmpl.format(user=user)
            if u not in bridges:
                bridges.append(u)
        for cand in bridges:
            try:
                res = await fetch_rss_feed(cand, etag=etag, last_modified=last_modified, discover=False)
                res.title = f"Instagram · @{user}"
                return res
            except Exception:
                continue
        raise FeedError(
            f"Instagram bloqueó el puente público ahora mismo para `@{user}`. "
            "Si usas un feed RSS externo (RSS.app / FetchRSS / RSSHub propio), añádelo con `/alerta rss`."
        )

    raise FeedError(f"Plataforma no soportada: `{plat}`.")


def filter_items_by_keywords(items: list[FeedItem], keywords_csv: str) -> list[FeedItem]:
    """Filtra ítems por palabras clave separadas por coma (insensible a mayúsculas)."""
    kws = [k.strip().lower() for k in str(keywords_csv or "").split(",") if k.strip()]
    if not kws:
        return items
    matched: list[FeedItem] = []
    for item in items:
        haystack = f"{item.title} {item.summary}".lower()
        if any(kw in haystack for kw in kws):
            matched.append(item)
    return matched


def parse_seen_keys(raw: str) -> list[str]:
    try:
        data = json.loads(raw or "[]")
        if isinstance(data, list):
            return [str(x) for x in data if x]
    except Exception:
        pass
    return []


def dump_seen_keys(keys: list[str], *, limit: int = 60) -> str:
    dedup: list[str] = []
    seen: set[str] = set()
    for k in keys:
        sk = str(k)
        if sk and sk not in seen:
            seen.add(sk)
            dedup.append(sk)
    return json.dumps(dedup[-limit:], ensure_ascii=False)


__all__ = [
    "FeedError",
    "FeedItem",
    "FeedResult",
    "INTERVAL_MINUTES_MAP",
    "RSS_PRESETS",
    "SOCIAL_PLATFORMS",
    "dump_seen_keys",
    "fetch_rss_feed",
    "fetch_social_feed",
    "filter_items_by_keywords",
    "parse_feed_xml",
    "parse_seen_keys",
    "resolve_rss_shortcut",
    "validate_public_url",
]
