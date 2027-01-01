import asyncio
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from html import escape
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp
import trafilatura
from aiohttp.abc import AbstractResolver
from ddgs import DDGS

from .config import ROOT

MAX_PAGE = 1_500_000

_SEARCH_STOPWORDS = frozenset(
    {
        "a",
        "al",
        "and",
        "busca",
        "buscar",
        "buscame",
        "búscame",
        "cita",
        "citando",
        "citar",
        "cite",
        "con",
        "cual",
        "cuál",
        "cuales",
        "cuáles",
        "dame",
        "de",
        "del",
        "dime",
        "e",
        "el",
        "en",
        "encuentra",
        "encontrar",
        "enlace",
        "enlaces",
        "es",
        "favor",
        "find",
        "for",
        "fuente",
        "fuentes",
        "la",
        "las",
        "los",
        "me",
        "muestra",
        "muestrame",
        "muéstrame",
        "o",
        "of",
        "on",
        "or",
        "para",
        "por",
        "que",
        "qué",
        "search",
        "sobre",
        "source",
        "sources",
        "su",
        "sus",
        "the",
        "tu",
        "tus",
        "u",
        "un",
        "una",
        "unas",
        "unos",
        "with",
        "y",
        "your",
    }
)
_SEARCH_TOKEN_RE = re.compile(r"[^\W_]+(?:[.\-][^\W_]+)*", re.UNICODE)


def compact_search_query(query: str, *, max_terms: int = 8) -> str:
    """Extrae palabras clave limpias de una petición conversacional para búsquedas de respaldo."""
    kept: list[str] = []
    seen: set[str] = set()
    for tok in _SEARCH_TOKEN_RE.findall(str(query or "")):
        low = tok.casefold()
        if low in _SEARCH_STOPWORDS or (len(low) <= 1 and not low.isdigit()) or low in seen:
            continue
        seen.add(low)
        kept.append(tok)
        if len(kept) >= max_terms:
            break
    return " ".join(kept)


def public_ip(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def validate_url(url):
    p = urlsplit(url)
    if (
        p.scheme not in ("http", "https")
        or not p.hostname
        or p.username is not None
        or p.password is not None
        or p.port not in (None, 80, 443)
        or any(ord(c) < 33 for c in url)
        or "%" in p.hostname
        or "\\" in url
    ):
        raise ValueError("URL no permitida")
    host = p.hostname.lower().rstrip(".")
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".localhost", ".internal")):
        raise ValueError("Host local no permitido")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass  # DNS names are validated by the resolver at connection time.
    else:
        if not public_ip(host):
            raise ValueError("IP no pública")
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        entries = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, family=family
        )
        if not entries or any(not public_ip(e[4][0]) for e in entries):
            raise OSError("DNS no público")
        # These validated numerical addresses go directly to the connector, preventing
        # a second unvalidated DNS lookup between checking and connecting. TLS uses original host.
        return [
            {
                "hostname": host,
                "host": e[4][0],
                "port": port,
                "family": e[0],
                "proto": e[2],
                "flags": socket.AI_NUMERICHOST,
            }
            for e in entries
        ]

    async def close(self):
        pass


class SafeFetcher:
    async def fetch(self, url):
        connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=8),
            headers={"User-Agent": "exp-discord-bot/0.1 (+text retrieval)", "Accept-Encoding": "identity"},
        ) as session:
            for hop in range(4):
                url = validate_url(url)
                async with session.get(url, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        if hop == 3 or "Location" not in r.headers:
                            raise ValueError("Demasiadas redirecciones")
                        url = urljoin(url, r.headers["Location"])
                        continue
                    r.raise_for_status()
                    if r.content_type not in ("text/html", "text/plain"):
                        raise ValueError("Formato de página no permitido")
                    if r.headers.get("Content-Encoding", "identity") != "identity":
                        raise ValueError("Compresión remota no permitida")
                    if r.content_length is not None and r.content_length > MAX_PAGE:
                        raise ValueError("Página demasiado grande")
                    body = bytearray()
                    async for chunk in r.content.iter_chunked(32768):
                        body.extend(chunk)
                        if len(body) > MAX_PAGE:
                            raise ValueError("Página demasiado grande")
                    html = body.decode(r.charset or "utf-8", errors="replace")
                    text = await asyncio.to_thread(trafilatura.extract, html, include_comments=False)
                    if not text and r.content_type == "text/plain":
                        text = html
                    if not text:
                        raise ValueError("Página sin texto")
                    return url, text[:2500]
        raise ValueError("Sin página")


@dataclass
class Source:
    id: int
    title: str
    url: str
    text: str
    fetched: bool

    def tool_text(self, *, max_chars=2500):
        provenance = "página descargada" if self.fetched else "solo snippet del buscador"
        return (
            f'<fuente id="{self.id}">[{self.id}] {escape(self.title[:200])} '
            f"— {escape(urlsplit(self.url).hostname or '')} — {provenance}\n"
            f"{escape(self.text[:max_chars])}</fuente>"
        )


class Search:
    def __init__(self, store, searxng=""):
        self.store, self.fetcher, self.cache = store, SafeFetcher(), {}
        self.searxng = (searxng or "").rstrip("/")
        p = ROOT / "blocked_domains.txt"
        self.blocked = (
            {x.strip().lower() for x in p.read_text().splitlines() if x.strip() and not x.startswith("#")}
            if p.is_file()
            else set()
        )

    async def search(self, uid, query, recency=None):
        self.store.take_search(uid)
        query = str(query).strip()[:500]
        key = (" ".join(query.casefold().split()), recency)
        now = time.monotonic()
        self.cache = {k: v for k, v in self.cache.items() if now - v[0] < 900}
        if key in self.cache:
            return [Source(s.id, s.title, s.url, s.text, s.fetched) for s in self.cache[key][1]]
        limit = {"dia": "d", "semana": "w", "mes": "m"}.get(recency)

        def find(q):
            with DDGS(timeout=8) as ddgs:
                return list(ddgs.text(q, region="es-es", max_results=6, timelimit=limit))

        rows = None
        if self.searxng:
            try:
                rows = await self._searxng(query, recency)
            except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                rows = None
        if not rows:
            try:
                rows = await asyncio.to_thread(find, query)
            except Exception:
                rows = []
            if not rows:
                compact = compact_search_query(query)
                if compact and compact.casefold() != query.casefold():
                    try:
                        rows = await asyncio.to_thread(find, compact)
                    except Exception:
                        rows = []
        candidates, domains = [], set()
        for row in rows or []:
            try:
                url = validate_url(row.get("href") or row.get("url") or "")
                host = urlsplit(url).hostname
                if host in domains or any(host == b or host.endswith("." + b) for b in self.blocked):
                    continue
                domains.add(host)
                candidates.append(
                    Source(
                        len(candidates) + 1,
                        str(row.get("title", "Fuente")),
                        url,
                        str(row.get("body") or row.get("snippet") or "")[:2500],
                        False,
                    )
                )
                if len(candidates) == 6:
                    break
            except (ValueError, TypeError):
                continue

        async def fetch(s):
            try:
                s.url, s.text = await self.fetcher.fetch(s.url)
                s.fetched = True
            except (aiohttp.ClientError, TimeoutError, ValueError, OSError, LookupError):
                pass

        await asyncio.gather(*(fetch(s) for s in candidates[:3]))
        if sum(1 for s in candidates[:3] if s.fetched) < 3 and len(candidates) > 3:
            await asyncio.gather(*(fetch(s) for s in candidates[3:]))

        fetched = [s for s in candidates if s.fetched]
        chosen = fetched[:3] if fetched else candidates[:3]
        sources = [
            Source(i + 1, s.title, s.url, s.text, s.fetched)
            for i, s in enumerate(chosen)
        ]
        if sources:
            if len(self.cache) >= 128:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = (now, sources)
        return [Source(s.id, s.title, s.url, s.text, s.fetched) for s in sources]

    async def dork_batch(self, uid, queries, *, per_query=6):
        """Ejecuta un lote de dorks consumiendo una sola búsqueda de cuota.

        Devuelve `[{"query": ..., "results": [{"title", "url", "snippet"}]}]`.
        SearXNG se usa por defecto; si falla se recurre a DDGS.
        """
        self.store.take_search(uid)
        queri = [" ".join(str(q or "").split())[:500] for q in (queries or []) if str(q or "").strip()]
        out = []
        for query in queri[:8]:
            cached = self.cache.get(("dork:" + query.casefold(), per_query))
            if cached and time.monotonic() - cached[0] < 900:
                out.append(cached[1])
                continue
            rows = None
            if self.searxng:
                try:
                    rows = await self._searxng(query, None)
                except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                    rows = None
            if not rows:
                def find():
                    with DDGS(timeout=8) as ddgs:
                        return list(
                            ddgs.text(query, region="es-es", max_results=per_query)
                        )

                try:
                    rows = await asyncio.to_thread(find)
                except Exception:
                    rows = []
            results, seen = [], set()
            for row in rows or []:
                try:
                    url = validate_url(row.get("href") or row.get("url") or "")
                    host = urlsplit(url).hostname
                    if url in seen or any(
                        host == b or host.endswith("." + b) for b in self.blocked
                    ):
                        continue
                    seen.add(url)
                    results.append(
                        {
                            "title": str(row.get("title", "Fuente"))[:200],
                            "url": url,
                            "snippet": str(row.get("body") or row.get("snippet") or "")[:500],
                        }
                    )
                    if len(results) >= per_query:
                        break
                except (ValueError, TypeError):
                    continue
            item = {"query": query, "results": results}
            out.append(item)
            if len(self.cache) >= 128:
                self.cache.pop(next(iter(self.cache)))
            self.cache[("dork:" + query.casefold(), per_query)] = (time.monotonic(), item)
        return out

    async def _searxng(self, query, recency):
        """Consulta la instancia propia de SearXNG (JSON) y devuelve filas estilo DDGS."""
        params = {
            "q": query,
            "format": "json",
            "language": "es",
            "safesearch": "0",
            "categories": "general",
        }
        time_range = {"dia": "day", "semana": "week", "mes": "month"}.get(recency)
        if time_range:
            params["time_range"] = time_range
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(
            trust_env=False, timeout=timeout, headers={"User-Agent": "exp-discord-bot/0.1"}
        ) as session:
            async with session.get(self.searxng + "/search", params=params) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
        rows = []
        for item in (data.get("results") or [])[:10]:
            url = item.get("url") or ""
            if not url:
                continue
            rows.append(
                {
                    "title": item.get("title") or "Fuente",
                    "href": url,
                    "body": item.get("content") or "",
                }
            )
        return rows


_CITATION_OR_CODE_RE = re.compile(
    r"(?P<fence>`{3,})[\s\S]*?(?:(?P=fence)|\Z)"
    r"|``(?:[^`\n]|`(?!`))+``"
    r"|`[^`\n]+`"
    r"|\[(?P<num>\d+)\]"
)


def citations(text, sources, *, lang="es"):
    from . import i18n

    by_id = {s.id: s for s in sources}
    used = []

    def reference(match):
        num = match.group("num")
        if num is None:
            return match.group(0)
        n = int(num)
        if n == 0 and n not in by_id:
            return match.group(0)
        if n not in by_id:
            return ""
        if n not in used:
            used.append(n)
        return match.group(0)

    text = _CITATION_OR_CODE_RE.sub(reference, text)
    if used:
        links = []
        for n in used:
            s = by_id[n]
            links.append(f"[{n}] <{s.url}>" + (" (snippet)" if not s.fetched else ""))
        label = i18n.t(lang, "sources_label")
        text += f"\n{label} " + " · ".join(links)
    return text
