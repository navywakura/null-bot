"""Fuentes de datos en tiempo real para el bot.

SearXNG va dentro de `web.py` (búsqueda principal). Aquí están el resto:
Google News RSS, Binance, Wikimedia/Wikipedia, arXiv, AniList y el lector
r.jina.ai. Todo son APIs públicas y sin clave salvo la de Jina (opcional).
"""

import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from .web import Source, validate_url

UA = "NullRouter/2.2 (+realtime)"
MAX_BODY = 2_000_000
TIMEOUT = httpx.Timeout(15, connect=8)
CACHE_TTL = 90


class RealtimeError(Exception):
    """La fuente no respondió o devolvió algo inesperado."""


def fold(text):
    """Minúsculas y sin acentos, para comparar palabras clave."""
    text = unicodedata.normalize("NFD", str(text or "").casefold())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def clean(text, limit=700):
    text = re.sub(r"<[^>]+>", " ", unescape(str(text or "")))
    return re.sub(r"\s+", " ", text).strip()[:limit]


CRYPTO_WORDS = (
    "bitcoin",
    "btc",
    "ethereum",
    "eth",
    "solana",
    "sol",
    "binance",
    "cripto",
    "criptomoneda",
    "dogecoin",
    "doge",
    "cardano",
    "xrp",
    "ripple",
    "bnb",
    "polkadot",
    "avalanche",
    "shiba",
    "usdt",
    "stablecoin",
    "altcoin",
)
CRYPTO_ALIASES = {
    "BITCOIN": "BTCUSDT",
    "BTC": "BTCUSDT",
    "ETHEREUM": "ETHUSDT",
    "ETH": "ETHUSDT",
    "SOLANA": "SOLUSDT",
    "SOL": "SOLUSDT",
    "DOGECOIN": "DOGEUSDT",
    "DOGE": "DOGEUSDT",
    "CARDANO": "ADAUSDT",
    "ADA": "ADAUSDT",
    "RIPPLE": "XRPUSDT",
    "XRP": "XRPUSDT",
    "POLKADOT": "DOTUSDT",
    "DOT": "DOTUSDT",
    "AVALANCHE": "AVAXUSDT",
    "AVAX": "AVAXUSDT",
    "SHIBA": "SHIBUSDT",
    "SHIB": "SHIBUSDT",
    "BNB": "BNBUSDT",
    "USDT": "USDTUSDC",
    "LITECOIN": "LTCUSDT",
    "LTC": "LTCUSDT",
    "CHAINLINK": "LINKUSDT",
    "LINK": "LINKUSDT",
    "TONCOIN": "TONUSDT",
    "TON": "TONUSDT",
    "SUI": "SUIUSDT",
    "PEPE": "PEPEUSDT",
    "POLYGON": "POLUSDT",
    "MATIC": "POLUSDT",
    "UNISWAP": "UNIUSDT",
    "TRON": "TRXUSDT",
    "TRX": "TRXUSDT",
    "STELLAR": "XLMUSDT",
    "XLM": "XLMUSDT",
    "NEAR": "NEARUSDT",
    "APTOS": "APTUSDT",
    "ARBITRUM": "ARBUSDT",
    "HEDERA": "HBARUSDT",
    "HBAR": "HBARUSDT",
}
_CRYPTO_INTENT_RE = re.compile(
    r"\b(?:precio|precios|cotiza|cotizacion|cotizando|vale|valor|cuanto\s+esta|a\s+cuanto|"
    r"grafica|grafico|chart|binance|price|worth|cours|prix)\b"
)
# Aliases cortos que pueden coincidir con palabras comunes en español (sol/ton/link/near/dot)
# solo se disparan cuando hay intención explícita de precio/gráfica + palabra completa.
_CRYPTO_SYMBOL_RE = re.compile(
    r"\b(" + "|".join(re.escape(k.lower()) for k in sorted(CRYPTO_ALIASES, key=len, reverse=True)) + r")\b"
)


def extract_crypto_price_query(text: str) -> str | None:
    """Devuelve el par de Binance (ej. `BTCUSDT`) si el mensaje pide precio/gráfica de una cripto conocida."""
    folded = fold(text)
    if not _CRYPTO_INTENT_RE.search(folded):
        return None
    m = _CRYPTO_SYMBOL_RE.search(folded)
    if not m:
        return None
    token = m.group(1).upper()
    if token == "USDT":
        return None
    return CRYPTO_ALIASES.get(token)
ANIME_WORDS = (
    "anime",
    "manga",
    "otaku",
    "anilist",
    "crunchyroll",
    "shonen",
    "seinen",
    "waifu",
    "temporada de anime",
    "webtoon",
    "manhwa",
)
ARXIV_WORDS = (
    "arxiv",
    "paper",
    "preprint",
    "articulo cientifico",
    "estudio cientifico",
    "investigacion cientifica",
    "publicacion cientifica",
    "research paper",
)
STOCK_WORDS = (
    "stock",
    "stocks",
    "accion",
    "acciones",
    "bolsa",
    "bursatil",
    "cotizacion",
    "cotiza",
    "cotizando",
    "wall street",
    "nasdaq",
    "sp500",
    "s&p",
    "dow jones",
    "ibex",
    "nyse",
    "yahoo finance",
    "etf",
    "etfs",
    "ticker",
    "forex",
    "divisa",
    "divisas",
    "eurusd",
    "eur/usd",
    "gbpusd",
    "usdjpy",
    "aapl",
    "nvda",
    "tsla",
    "msft",
    "amzn",
    "googl",
    "nflx",
    "spy",
    "qqq",
    "voo",
    "pltr",
    "avgo",
    "san.mc",
    "bbva.mc",
    "itx.mc",
)
_STOCK_RE = re.compile(
    r"(?:\$[a-z]{1,5}\b|\^[a-z]{2,6}\b|\b(?:"
    + "|".join(re.escape(w) for w in STOCK_WORDS)
    + r")\b)"
)

FOOTBALL_WORDS = (
    "futbol",
    "football",
    "soccer",
    "laliga",
    "la liga",
    "hypermotion",
    "segunda division",
    "primera division",
    "copa del rey",
    "premier league",
    "premier",
    "champions",
    "europa league",
    "conference league",
    "libertadores",
    "sudamericana",
    "liga mx",
    "ucl",
    "serie a",
    "bundesliga",
    "ligue 1",
    "primeira liga",
    "eredivisie",
    "brasileirao",
    "championship",
    "mundial",
    "eurocopa",
    "real madrid",
    "barcelona",
    "barca",
    "fcb",
    "atletico",
    "atleti",
    "betis",
    "sevilla",
    "villarreal",
    "athletic",
    "girona",
    "valladolid",
    "espanyol",
    "osasuna",
    "celta",
    "getafe",
    "rayo",
    "alaves",
    "levante",
    "elche",
    "malaga",
    "mallorca",
    "valencia",
    "deportivo",
    "santander",
    "oviedo",
    "zaragoza",
    "cadiz",
    "granada",
    "manchester",
    "liverpool",
    "arsenal",
    "chelsea",
    "tottenham",
    "aston villa",
    "newcastle",
    "bayern",
    "dortmund",
    "leverkusen",
    "leipzig",
    "juventus",
    "milan",
    "inter",
    "napoli",
    "atalanta",
    "lazio",
    "psg",
    "lyon",
    "monaco",
    "benfica",
    "porto",
    "ajax",
    "psv",
    "boca",
    "river",
    "flamengo",
    "palmeiras",
    "pichichi",
    "goleador",
    "goleadores",
    "clasificacion",
    "tabla de posiciones",
    "marcador",
    "partido",
    "partidos",
    "quien juega",
    "como quedo",
    "como va el",
    "jornada",
)
_FOOTBALL_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in FOOTBALL_WORDS) + r")\b"
)

FOOTBALL_COMPETITIONS = {
    "pd": "PD",
    "laliga": "PD",
    "la liga": "PD",
    "primera": "PD",
    "primera division": "PD",
    "espana": "PD",
    "liga espanola": "PD",
    "pl": "PL",
    "premier": "PL",
    "premier league": "PL",
    "inglaterra": "PL",
    "cl": "CL",
    "champions": "CL",
    "champions league": "CL",
    "ucl": "CL",
    "sa": "SA",
    "serie a": "SA",
    "calcio": "SA",
    "italia": "SA",
    "bl1": "BL1",
    "bundesliga": "BL1",
    "alemania": "BL1",
    "fl1": "FL1",
    "ligue 1": "FL1",
    "francia": "FL1",
    "ppl": "PPL",
    "primeira": "PPL",
    "primeira liga": "PPL",
    "portugal": "PPL",
    "ded": "DED",
    "eredivisie": "DED",
    "holanda": "DED",
    "bsa": "BSA",
    "brasileirao": "BSA",
    "brasil": "BSA",
    "elc": "ELC",
    "championship": "ELC",
    "wc": "WC",
    "mundial": "WC",
    "world cup": "WC",
    "ec": "EC",
    "eurocopa": "EC",
    "euro": "EC",
}

FOOTBALL_TEAM_ALIASES = {
    "barca": ("barcelona", "PD"),
    "fcb": ("barcelona", "PD"),
    "fc barcelona": ("barcelona", "PD"),
    "barcelona": ("barcelona", "PD"),
    "real madrid": ("real madrid", "PD"),
    "madrid": ("real madrid", "PD"),
    "atleti": ("atletico", "PD"),
    "atletico": ("atletico", "PD"),
    "atletico de madrid": ("atletico", "PD"),
    "betis": ("betis", "PD"),
    "sevilla": ("sevilla", "PD"),
    "villarreal": ("villarreal", "PD"),
    "valencia": ("valencia", "PD"),
    "girona": ("girona", "PD"),
    "valladolid": ("valladolid", None),
    "real valladolid": ("valladolid", None),
    "espanyol": ("espanyol", "PD"),
    "osasuna": ("osasuna", "PD"),
    "celta": ("celta", "PD"),
    "getafe": ("getafe", "PD"),
    "rayo": ("rayo vallecano", "PD"),
    "rayo vallecano": ("rayo vallecano", "PD"),
    "alaves": ("alaves", "PD"),
    "levante": ("levante", "PD"),
    "elche": ("elche", "PD"),
    "malaga": ("malaga", "PD"),
    "mallorca": ("mallorca", None),
    "deportivo": ("deportivo", "PD"),
    "santander": ("santander", "PD"),
    "racing": ("santander", "PD"),
    "oviedo": ("oviedo", None),
    "zaragoza": ("zaragoza", None),
    "cadiz": ("cadiz", None),
    "granada": ("granada", None),
    "almeria": ("almeria", None),
    "las palmas": ("las palmas", None),
    "leganes": ("leganes", None),
    "athletic": ("athletic", "PD"),
    "real sociedad": ("real sociedad", "PD"),
    "city": ("manchester city", "PL"),
    "man city": ("manchester city", "PL"),
    "manchester city": ("manchester city", "PL"),
    "united": ("manchester united", "PL"),
    "man united": ("manchester united", "PL"),
    "manchester united": ("manchester united", "PL"),
    "liverpool": ("liverpool", "PL"),
    "arsenal": ("arsenal", "PL"),
    "chelsea": ("chelsea", "PL"),
    "tottenham": ("tottenham", "PL"),
    "spurs": ("tottenham", "PL"),
    "aston villa": ("aston villa", "PL"),
    "newcastle": ("newcastle", "PL"),
    "west ham": ("west ham", "PL"),
    "brighton": ("brighton", "PL"),
    "everton": ("everton", "PL"),
    "fulham": ("fulham", "PL"),
    "crystal palace": ("crystal palace", "PL"),
    "brentford": ("brentford", "PL"),
    "nottingham": ("nottingham", "PL"),
    "bournemouth": ("bournemouth", "PL"),
    "wolves": ("wolverhampton", "PL"),
    "bayern": ("bayern", "BL1"),
    "dortmund": ("dortmund", "BL1"),
    "leverkusen": ("leverkusen", "BL1"),
    "leipzig": ("leipzig", "BL1"),
    "stuttgart": ("stuttgart", "BL1"),
    "frankfurt": ("frankfurt", "BL1"),
    "psg": ("paris saint-germain", "FL1"),
    "paris": ("paris saint-germain", "FL1"),
    "marsella": ("marseille", "FL1"),
    "lyon": ("lyon", "FL1"),
    "monaco": ("monaco", "FL1"),
    "lille": ("lille", "FL1"),
    "juve": ("juventus", "SA"),
    "juventus": ("juventus", "SA"),
    "inter": ("internazionale", "SA"),
    "milan": ("milan", "SA"),
    "ac milan": ("milan", "SA"),
    "napoli": ("napoli", "SA"),
    "roma": ("roma", "SA"),
    "lazio": ("lazio", "SA"),
    "atalanta": ("atalanta", "SA"),
    "fiorentina": ("fiorentina", "SA"),
    "bologna": ("bologna", "SA"),
    "benfica": ("benfica", "PPL"),
    "porto": ("porto", "PPL"),
    "sporting": ("sporting", "PPL"),
    "ajax": ("ajax", "DED"),
    "psv": ("psv", "DED"),
    "feyenoord": ("feyenoord", "DED"),
    "flamengo": ("flamengo", "BSA"),
    "palmeiras": ("palmeiras", "BSA"),
    "botafogo": ("botafogo", "BSA"),
    "boca": ("boca juniors", None),
    "river": ("river plate", None),
    "inter miami": ("inter miami", None),
}

_FOOTBALL_STATUS = {
    "IN_PLAY": "EN VIVO",
    "LIVE": "EN VIVO",
    "PAUSED": "DESCANSO",
    "FINISHED": "FINAL",
    "TIMED": "PROGRAMADO",
    "SCHEDULED": "PROGRAMADO",
    "POSTPONED": "APLAZADO",
    "SUSPENDED": "SUSPENDIDO",
    "CANCELLED": "CANCELADO",
}


def resolve_football_competition(comp: str | None) -> str | None:
    if not comp:
        return None
    f = fold(comp).strip()
    if f in FOOTBALL_COMPETITIONS:
        return FOOTBALL_COMPETITIONS[f]
    for alias, code in FOOTBALL_COMPETITIONS.items():
        if alias in f:
            return code
    up = re.sub(r"[^A-Z0-9]", "", str(comp).upper())
    if up in set(FOOTBALL_COMPETITIONS.values()):
        return up
    return None


_FOOTBALL_INTENT_RE = re.compile(
    r"\b(?:resultado|resultados|marcador|marcadores|partido|partidos|como\s+quedo|como\s+quedaron|"
    r"como\s+va|como\s+van|quien\s+gano|quien\s+va|quien\s+juega|quien\s+lidera|cuando\s+juega|"
    r"ganando|lidera|lider|va\s+primero|campeon|en\s+vivo|en\s+directo|"
    r"clasificacion|tabla|goleadores|pichichi|jornada|vs\.?|contra|score|standings|fixtures)\b"
)
_FOOTBALL_TEAM_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(FOOTBALL_TEAM_ALIASES, key=len, reverse=True)) + r")\b"
)
_FOOTBALL_COMP_RE = re.compile(
    r"\b("
    + "|".join(
        re.escape(k)
        for k in sorted(
            (k for k in FOOTBALL_COMPETITIONS if len(k) >= 3 or k in ("pd", "pl", "cl")),
            key=len,
            reverse=True,
        )
    )
    + r")\b"
)


def extract_football_query(text: str) -> tuple[str, str | None, str | None] | None:
    """Detecta consultas claras de resultados/clasificación/goleadores de fútbol para pre-consulta determinista."""
    folded = fold(text)
    if not _FOOTBALL_INTENT_RE.search(folded):
        return None
    tm = _FOOTBALL_TEAM_RE.search(folded)
    cm = _FOOTBALL_COMP_RE.search(folded)
    has_football_word = bool(re.search(r"\b(?:futbol|football|soccer)\b", folded))
    if not (tm or cm or has_football_word):
        return None
    if re.search(
        r"\b(?:clasificacion|tabla|standings|quien\s+va\s+ganando|quien\s+va\s+primero|quien\s+lidera|va\s+primero|lidera|lider)\b",
        folded,
    ):
        modo = "clasificacion"
    elif re.search(r"\b(?:goleadores|pichichi)\b", folded):
        modo = "goleadores"
    elif re.search(r"\b(?:en\s+vivo|en\s+directo)\b", folded):
        modo = "en_vivo"
    else:
        modo = "partidos"
    comp = FOOTBALL_COMPETITIONS.get(cm.group(1)) if cm else None
    equipo = tm.group(1) if tm else None
    return modo, comp, equipo


def relevant(text):
    """Herramientas específicas que merece la pena ofrecer para esta pregunta."""
    words = fold(text)
    found = set()
    if any(w in words for w in CRYPTO_WORDS):
        found.add("cripto")
    if any(w in words for w in ANIME_WORDS):
        found.add("anime")
    if any(w in words for w in ARXIV_WORDS):
        found.add("arxiv")
    if _STOCK_RE.search(words):
        found.add("finanzas")
    if _FOOTBALL_RE.search(words):
        found.add("futbol")
    return found


class Realtime:
    def __init__(self, config):
        self.config = config
        self.client = httpx.AsyncClient(
            timeout=TIMEOUT,
            follow_redirects=True,
            trust_env=False,
            headers={"User-Agent": UA},
        )
        self.cache = {}

    async def close(self):
        await self.client.aclose()

    async def _get(self, url, *, params=None, headers=None, timeout=None):
        try:
            r = await self.client.get(url, params=params, headers=headers, timeout=timeout or TIMEOUT)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise RealtimeError(str(e)) from None
        if len(r.content) > MAX_BODY:
            raise RealtimeError("respuesta demasiado grande")
        return r

    @staticmethod
    def _clone_cached(value):
        if isinstance(value, list):
            return [
                Source(s.id, s.title, s.url, s.text, s.fetched) if isinstance(s, Source) else s
                for s in value
            ]
        if isinstance(value, tuple):
            return tuple(
                Realtime._clone_cached(item) if isinstance(item, (list, dict)) else item
                for item in value
            )
        if isinstance(value, dict):
            return dict(value)
        return value

    async def _cached(self, key, build, *, ttl=CACHE_TTL):
        now = time.monotonic()
        hit = self.cache.get(key)
        if hit and now - hit[0] < ttl:
            return self._clone_cached(hit[1])
        value = await build()
        if len(self.cache) >= 128:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (now, value)
        return self._clone_cached(value)

    async def news(self, query, cuando=None):
        """Titulares recientes de Google News RSS."""

        async def build():
            q = str(query).strip()[:300]
            if cuando in ("dia", "semana", "mes"):
                q += {"dia": " when:1d", "semana": " when:7d", "mes": " when:30d"}[cuando]
            r = await self._get(
                "https://news.google.com/rss/search",
                params={"q": q, "hl": "es", "gl": "ES", "ceid": "ES:es"},
            )
            try:
                root = ET.fromstring(r.content)
            except ET.ParseError:
                raise RealtimeError("RSS ilegible") from None
            out = []
            for item in root.iter("item"):
                title = clean(item.findtext("title"), 220)
                link = (item.findtext("link") or "").strip()
                if not title or not link:
                    continue
                try:
                    link = validate_url(link)
                except ValueError:
                    continue
                when = clean(item.findtext("pubDate"), 60)
                source = item.find("source")
                medio = clean(source.text if source is not None else "", 60)
                body = clean(item.findtext("description"), 500)
                out.append(
                    Source(
                        len(out) + 1,
                        title,
                        link,
                        f"{medio} · {when}\n{body}".strip(),
                        True,
                    )
                )
                if len(out) == 6:
                    break
            return out

        key = ("news", fold(query), cuando)
        return await self._cached(key, build)

    async def wikipedia(self, query, idioma="es"):
        """Búsqueda + resumen de Wikipedia (API REST de Wikimedia)."""

        async def build():
            lang = re.sub(r"[^a-z-]", "", str(idioma or "es").lower())[:8] or "es"
            r = await self._get(
                f"https://{lang}.wikipedia.org/w/rest.php/v1/search/page",
                params={"q": str(query).strip()[:300], "limit": 5},
            )
            try:
                pages = r.json().get("pages") or []
            except ValueError:
                raise RealtimeError("respuesta ilegible") from None
            out = []
            for page in pages:
                title = page.get("title") or page.get("key") or ""
                if not title:
                    continue
                summary = {}
                try:
                    s = await self._get(
                        f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
                        + quote(title.replace(" ", "_"), safe="")
                    )
                    summary = s.json()
                except (RealtimeError, ValueError):
                    pass
                text = clean(summary.get("extract") or page.get("excerpt"), 900)
                url = ((summary.get("content_urls") or {}).get("desktop") or {}).get("page")
                if not url:
                    url = f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
                try:
                    url = validate_url(url)
                except ValueError:
                    continue
                out.append(Source(len(out) + 1, title, url, text or "Sin resumen.", True))
            return out

        key = ("wiki", fold(query), idioma)
        return await self._cached(key, build)

    async def arxiv(self, query, limite=5):
        """Papers de arXiv (API Atom)."""

        async def build():
            r = await self._get(
                "https://export.arxiv.org/api/query",
                params={
                    "search_query": f"all:{str(query).strip()[:300]}",
                    "start": 0,
                    "max_results": max(1, min(int(limite or 5), 8)),
                    "sortBy": "relevance",
                },
            )
            ns = {"a": "http://www.w3.org/2005/Atom"}
            try:
                root = ET.fromstring(r.content)
            except ET.ParseError:
                raise RealtimeError("Atom ilegible") from None
            out = []
            for entry in root.findall("a:entry", ns):
                title = clean(entry.findtext("a:title", "", ns), 240)
                link = (entry.findtext("a:id", "", ns) or "").strip()
                if not title or not link:
                    continue
                try:
                    link = validate_url(link)
                except ValueError:
                    continue
                authors = [clean(a.findtext("a:name", "", ns), 80) for a in entry.findall("a:author", ns)]
                published = clean(entry.findtext("a:published", "", ns), 20)
                summary = clean(entry.findtext("a:summary", "", ns), 900)
                out.append(
                    Source(
                        len(out) + 1,
                        title,
                        link,
                        f"{', '.join(a for a in authors[:6] if a)} · {published}\n{summary}",
                        True,
                    )
                )
            return out

        key = ("arxiv", fold(query), int(limite or 5))
        return await self._cached(key, build)

    @staticmethod
    def crypto_symbol(pair):
        text = str(pair or "").strip()
        if text.startswith("$"):
            text = text[1:].strip()
        if not text:
            raise RealtimeError("par vacío")
        if re.search(r"[^A-Za-z0-9/_\-\s]", text):
            raise RealtimeError("par no válido (usa BTCUSDT, ETHUSDT...)")
        raw = re.sub(r"[/_\-\s]+", "", text).upper()
        if not raw:
            raise RealtimeError("par vacío")
        symbol = CRYPTO_ALIASES.get(raw, raw)
        if not re.fullmatch(r"[A-Z0-9]{2,15}", symbol):
            raise RealtimeError("par no válido (usa BTCUSDT, ETHUSDT...)")
        if len(symbol) < 5:
            symbol = Realtime._with_quote(symbol)
        if not re.fullmatch(r"[A-Z0-9]{5,15}", symbol):
            raise RealtimeError("par no válido (usa BTCUSDT, ETHUSDT...)")
        return symbol

    @staticmethod
    def _with_quote(symbol):
        if any(
            symbol.endswith(q) and len(symbol) - len(q) >= 2
            for q in ("USDT", "USDC", "BTC", "ETH", "EUR", "BRL")
        ):
            return symbol
        return symbol + "USDT"

    async def _ticker(self, symbol):
        try:
            r = await self._get(
                "https://api.binance.com/api/v3/ticker/24hr", params={"symbol": symbol}
            )
            data = r.json()
            return symbol, data
        except (RealtimeError, ValueError, KeyError, TypeError):
            # Pares escritos a medias: BTC -> BTCUSDT.
            quoted = self._with_quote(symbol)
            if quoted == symbol:
                raise RealtimeError(f"Binance no reconoce el par {symbol}") from None
            try:
                r = await self._get(
                    "https://api.binance.com/api/v3/ticker/24hr", params={"symbol": quoted}
                )
                data = r.json()
                return quoted, data
            except (RealtimeError, ValueError, KeyError, TypeError):
                raise RealtimeError(f"Binance no reconoce el par {symbol}") from None

    async def crypto(self, pair):
        """Precio y variación 24 h de Binance (API pública)."""

        async def build():
            symbol, data = await self._ticker(self.crypto_symbol(pair))
            try:
                price = float(data["lastPrice"])
            except (KeyError, TypeError, ValueError):
                raise RealtimeError(f"Binance no reconoce el par {symbol}") from None
            change = float(data.get("priceChangePercent") or 0)
            high, low = float(data.get("highPrice") or 0), float(data.get("lowPrice") or 0)
            volume = float(data.get("quoteVolume") or 0)
            text = (
                f"{symbol}\n"
                f"precio: {price:,.8f} USDT (24 h {change:+.2f} %)\n"
                f"máximo 24 h: {high:,.8f} · mínimo 24 h: {low:,.8f}\n"
                f"volumen 24 h: {volume:,.0f} USDT\n"
                f"hora del dato: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}"
            )
            base = symbol.removesuffix("USDT")
            url = f"https://www.binance.com/es/trade/{base}_USDT?type=spot"
            return [Source(1, f"{symbol} en Binance", url, text, True)]

        key = ("crypto", fold(pair))
        return await self._cached(key, build)

    async def klines(self, pair, *, interval="1h", limit=168):
        """Velas públicas de Binance para dibujar la gráfica (7 días por defecto)."""
        symbol = self.crypto_symbol(pair)

        async def build():
            current = symbol
            for attempt in range(2):
                try:
                    r = await self._get(
                        "https://api.binance.com/api/v3/klines",
                        params={"symbol": current, "interval": interval, "limit": limit},
                    )
                    rows = r.json()
                except (RealtimeError, ValueError):
                    rows = None
                if isinstance(rows, list) and len(rows) >= 2:
                    return current, rows
                quoted = self._with_quote(current)
                if attempt or quoted == current:
                    break
                current = quoted
            raise RealtimeError(f"Binance no devolvió velas para {symbol}")

        key = ("klines", symbol, interval, limit)
        return await self._cached(key, build)

    async def anime(self, query, tipo="ANIME"):
        """Búsqueda en AniList (GraphQL público)."""

        async def build():
            kind = "MANGA" if str(tipo).upper() == "MANGA" else "ANIME"
            payload = {
                "query": (
                    "query($s:String,$t:MediaType){Page(perPage:5){media(search:$s,type:$t,"
                    "sort:SEARCH_MATCH){id title{romaji english native} format status "
                    "episodes chapters averageScore popularity startDate{year month day} "
                    "genres description(asHtml:false) siteUrl}}}"
                ),
                "variables": {"s": str(query).strip()[:300], "t": kind},
            }
            try:
                r = await self.client.post("https://graphql.anilist.co", json=payload, timeout=TIMEOUT)
                r.raise_for_status()
                media = (((r.json() or {}).get("data") or {}).get("Page") or {}).get("media") or []
            except (httpx.HTTPError, ValueError) as e:
                raise RealtimeError(str(e)) from None
            out = []
            for item in media:
                title = (
                    ((item.get("title") or {}).get("english"))
                    or ((item.get("title") or {}).get("romaji"))
                    or ((item.get("title") or {}).get("native"))
                    or ""
                )
                url = item.get("siteUrl") or ""
                if not title or not url:
                    continue
                try:
                    url = validate_url(url)
                except ValueError:
                    continue
                year = ((item.get("startDate") or {}).get("year")) or "?"
                eps = item.get("episodes") or item.get("chapters") or "?"
                score = item.get("averageScore") or "?"
                genres = ", ".join(item.get("genres") or [])
                text = (
                    f"{item.get('format') or '?'} · {item.get('status') or '?'} · {year} · "
                    f"{eps} {'episodios' if kind == 'ANIME' else 'capítulos'} · "
                    f"nota {score} · {genres}\n"
                    f"{clean(item.get('description'), 700) or 'Sin sinopsis.'}"
                )
                out.append(Source(len(out) + 1, title, url, text, True))
            return out

        key = ("anime", fold(query), tipo)
        return await self._cached(key, build)

    async def read(self, url):
        """Lee una página con r.jina.ai y devuelve su texto en Markdown sin menús/barras laterales."""
        target = validate_url(str(url or "").strip())
        headers = {
            "X-Return-Format": "markdown",
            "Accept": "text/plain",
            "X-Remove-Selector": "nav, aside, header, footer",
        }
        if self.config.jina_key:
            headers["Authorization"] = "Bearer " + self.config.jina_key
        try:
            r = await self._get(
                "https://r.jina.ai/" + target, headers=headers, timeout=httpx.Timeout(30, connect=10)
            )
        except RealtimeError as e:
            raise RealtimeError(f"r.jina.ai no pudo leer la página: {e}") from None
        text = (r.text or "").strip()
        if not text:
            raise RealtimeError("la página no devolvió texto")
        host = httpx.URL(target).host or ""
        return [Source(1, f"Lectura de {host}", target, text[:8000], True)]

    async def football(self, *, modo="partidos", competicion=None, equipo=None):
        """Consulta resultados en vivo, partidos, clasificaciones y goleadores en football-data.org v4."""
        token = (getattr(self.config, "football_key", "") or "").strip()
        if not token:
            raise RealtimeError("Falta configurar la clave de football-data.org.")
        mode = fold(modo or "partidos").strip()
        if mode not in ("partidos", "en_vivo", "clasificacion", "goleadores"):
            mode = "partidos"
        team_raw = fold(equipo or "").strip()
        team_needle, inferred_comp = FOOTBALL_TEAM_ALIASES.get(team_raw, (team_raw, None))
        explicit_comp = resolve_football_competition(competicion)
        # Para clasificación/goleadores sí inferimos la liga del equipo; para partidos/en_vivo
        # consultamos primero `/matches` (todas las ligas: Champions + liga doméstica juntas).
        comp = explicit_comp or (inferred_comp if mode in ("clasificacion", "goleadores") else None)
        tz = ZoneInfo(getattr(self.config, "timezone", "Europe/Madrid") or "Europe/Madrid")
        headers = {"X-Auth-Token": token}
        base = "https://api.football-data.org/v4"

        async def fetch_json(path, params=None):
            try:
                r = await self.client.get(
                    base + path, params=params, headers=headers, timeout=TIMEOUT
                )
            except httpx.HTTPError as e:
                raise RealtimeError(f"football-data.org no respondió: {e}") from None
            if r.status_code == 429:
                raise RealtimeError("Límite de peticiones de football-data.org (10/min); espera unos segundos.")
            if r.status_code in (401, 403):
                raise RealtimeError(
                    "Competición no incluida en el plan gratuito de football-data.org o token inválido."
                )
            if r.status_code >= 400:
                raise RealtimeError(f"football-data.org devolvió HTTP {r.status_code}")
            try:
                return r.json()
            except ValueError:
                raise RealtimeError("Respuesta ilegible de football-data.org") from None

        def fmt_match(m):
            st_raw = m.get("status") or ""
            st = _FOOTBALL_STATUS.get(st_raw, st_raw)
            minute = m.get("minute")
            if st_raw in ("IN_PLAY", "LIVE") and minute:
                st = f"EN VIVO {minute}'"
            comp_name = ((m.get("competition") or {}).get("name")) or (comp or "")
            home = ((m.get("homeTeam") or {}).get("shortName")) or ((m.get("homeTeam") or {}).get("name")) or "?"
            away = ((m.get("awayTeam") or {}).get("shortName")) or ((m.get("awayTeam") or {}).get("name")) or "?"
            score = m.get("score") or {}
            ft = score.get("fullTime") or {}
            ht = score.get("halfTime") or {}
            gh, ga = ft.get("home"), ft.get("away")
            if gh is not None and ga is not None:
                sc = f"{gh} - {ga}"
                if ht.get("home") is not None and ht.get("away") is not None and st_raw == "FINISHED":
                    sc += f" (descanso {ht['home']}-{ht['away']})"
            else:
                sc = "vs"
            when = ""
            utc_str = m.get("utcDate") or ""
            if utc_str:
                try:
                    dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00")).astimezone(tz)
                    when = dt.strftime("%d/%m %H:%M")
                except ValueError:
                    when = utc_str[:16]
            return f"[{st}] {when} · {comp_name}: {home} {sc} {away}"

        def team_matches_filter(matches):
            if not team_needle:
                return matches
            out = []
            for m in matches:
                h = fold(((m.get("homeTeam") or {}).get("name") or "") + " " + ((m.get("homeTeam") or {}).get("shortName") or ""))
                a = fold(((m.get("awayTeam") or {}).get("name") or "") + " " + ((m.get("awayTeam") or {}).get("shortName") or ""))
                if team_needle in h or team_needle in a:
                    out.append(m)
            return out

        async def build():
            today = datetime.now(tz).date()
            if mode == "clasificacion":
                code = comp or "PD"
                data = await fetch_json(f"/competitions/{code}/standings")
                cname = ((data.get("competition") or {}).get("name")) or code
                standings = data.get("standings") or []
                total_tbl = next((s for s in standings if s.get("type") == "TOTAL"), standings[0] if standings else None)
                table = (total_tbl or {}).get("table") or []
                if not table:
                    return []
                lines = [
                    f"{r.get('position')}. {((r.get('team') or {}).get('shortName') or (r.get('team') or {}).get('name') or '?')} — "
                    f"{r.get('points')} pts (PJ {r.get('playedGames')} · {r.get('won')}G-{r.get('draw')}E-{r.get('lost')}P · DG {r.get('goalDifference'):+d})"
                    for r in table[:20]
                ]
                return [
                    Source(
                        1,
                        f"Clasificación {cname} (football-data.org)",
                        "https://www.football-data.org/",
                        "\n".join(lines),
                        True,
                    )
                ]

            if mode == "goleadores":
                code = comp or "PD"
                data = await fetch_json(f"/competitions/{code}/scorers", params={"limit": 10})
                cname = ((data.get("competition") or {}).get("name")) or code
                scorers = data.get("scorers") or []
                if not scorers:
                    return []
                lines = []
                for idx, sc in enumerate(scorers[:10], 1):
                    pname = ((sc.get("player") or {}).get("name")) or "?"
                    tname = ((sc.get("team") or {}).get("shortName")) or ((sc.get("team") or {}).get("name")) or "?"
                    goals = sc.get("goals") or 0
                    assists = sc.get("assists")
                    extra = f", {assists} asist." if assists else ""
                    lines.append(f"{idx}. {pname} ({tname}) — {goals} goles{extra}")
                return [
                    Source(
                        1,
                        f"Máximos goleadores {cname} (football-data.org)",
                        "https://www.football-data.org/",
                        "\n".join(lines),
                        True,
                    )
                ]

            if mode == "en_vivo":
                path = f"/competitions/{comp}/matches" if comp else "/matches"
                data = await fetch_json(path, params={"status": "IN_PLAY,PAUSED"})
                matches = team_matches_filter(data.get("matches") or [])
                if not matches:
                    return [
                        Source(
                            1,
                            "Partidos en vivo (football-data.org)",
                            "https://www.football-data.org/",
                            "No hay partidos en juego en este momento en las competiciones consultadas.",
                            True,
                        )
                    ]
                lines = [fmt_match(m) for m in matches[:15]]
                return [
                    Source(
                        1,
                        f"Partidos en vivo ({len(matches)}) — football-data.org",
                        "https://www.football-data.org/",
                        "\n".join(lines),
                        True,
                    )
                ]

            # modo == "partidos" (recientes, en vivo y próximos)
            date_from = (today - timedelta(days=3)).isoformat()
            date_to = (today + timedelta(days=4)).isoformat()
            if comp:
                data = await fetch_json(
                    f"/competitions/{comp}/matches",
                    params={"dateFrom": date_from, "dateTo": date_to},
                )
            else:
                data = await fetch_json(
                    "/matches",
                    params={"dateFrom": date_from, "dateTo": date_to},
                )
            matches = team_matches_filter(data.get("matches") or [])
            if team_needle and not matches and (comp or inferred_comp):
                # Amplía a ±14 días en la competición del equipo para encontrar último y próximo partido
                fallback_comp = comp or inferred_comp
                wide_from = (today - timedelta(days=14)).isoformat()
                wide_to = (today + timedelta(days=14)).isoformat()
                data = await fetch_json(
                    f"/competitions/{fallback_comp}/matches",
                    params={"dateFrom": wide_from, "dateTo": wide_to},
                )
                matches = team_matches_filter(data.get("matches") or [])
            if not matches:
                return []
            # Priorizar en vivo -> recientes finalizados -> próximos
            priority = {"IN_PLAY": 0, "LIVE": 0, "PAUSED": 0, "FINISHED": 1, "TIMED": 2, "SCHEDULED": 2}
            matches.sort(key=lambda m: (priority.get(m.get("status") or "", 3), m.get("utcDate") or ""))
            lines = [fmt_match(m) for m in matches[:18]]
            label = f"Fútbol ({comp})" if comp else "Fútbol (todas las ligas)"
            if equipo:
                label += f" · {equipo}"
            return [
                Source(
                    1,
                    f"{label} — football-data.org",
                    "https://www.football-data.org/",
                    "\n".join(lines),
                    True,
                )
            ]

        ttl = 30 if mode in ("partidos", "en_vivo") else 180
        key = ("football", mode, comp or "", team_needle)
        return await self._cached(key, build, ttl=ttl)


_PAGE_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.I)
_IMAGE_EXT_RE = re.compile(r"\.(?:png|jpe?g|webp|gif|bmp|svg|ico|avif)(?:[?#]|$)", re.I)
_SKIP_PAGE_HOSTS = frozenset(
    {
        "cdn.discordapp.com",
        "media.discordapp.net",
        "images-ext-1.discordapp.net",
        "images-ext-2.discordapp.net",
        "tenor.com",
        "media.tenor.com",
        "giphy.com",
        "media.giphy.com",
    }
)


def extract_page_urls(text: str, *, limit: int = 2) -> list[str]:
    """Extrae hasta `limit` URLs web legibles (excluyendo imágenes, CDN de Discord y .onion)."""
    seen: list[str] = []
    for raw in _PAGE_URL_RE.findall(str(text or "")):
        url = raw.rstrip(".,;:!?)]}\"'")
        try:
            url = validate_url(url)
        except ValueError:
            continue
        parsed = httpx.URL(url)
        host = (parsed.host or "").lower()
        if not host or host.endswith(".onion") or host in _SKIP_PAGE_HOSTS:
            continue
        if _IMAGE_EXT_RE.search(parsed.path or ""):
            continue
        if url not in seen:
            seen.append(url)
        if len(seen) >= limit:
            break
    return seen
