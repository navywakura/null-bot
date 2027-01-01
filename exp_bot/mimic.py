"""Null Mimic (v2.4-beta) — GenAI inteligente con IA contextual y generador de memes del servidor.

- Desactivado por defecto en todos los servidores; activable solo por administradores.
- Nunca guarda DMs ni hace ping a `@everyone`, `@here` ni roles.
- Aprende mensajes reales de los canales autorizados (1 en Free, 3 en Basic/Pro, 5 en Premium/Max, 8 en Ultra)
  y usa un LLM rápido (`Meta Muse Ember 1.1` gratis -> fallback `DeepSeek V4.1 Flash 1214`) para responder
  de forma coherente con la conversación actual imitando el estilo/lore del servidor.
"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import json
import logging
import random
import re
import time
from collections import Counter
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import discord
import httpx
from discord import app_commands
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import emoji_render, media_fx, moderation, screenshot, webhook
from . import perms as perm_utils
from .present import ACCENT, card

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
MAX_LEARNED_MESSAGES = 3000
MAX_LEARNED_GIFS = 300
BACKFILL_MESSAGES_ON_ADD = 300
RECENT_CONTEXT_LIMIT = 40
AUTO_COOLDOWN_SECONDS = 30.0
MANUAL_COOLDOWN_SECONDS = 6.0
# Probabilidades fijas (no configurables) para espontaneidad sin IA en autogen
RANDOM_WORD_CHANCE_PCT = 5.0
RANDOM_GIF_CHANCE_PCT = 5.0
_MAX_GIF_FETCH_BYTES = 8 * 1024 * 1024

_GIF_URL_CANDIDATE_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_OG_IMAGE_META_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']|'
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
    re.IGNORECASE,
)

_ROLE_OR_EVERYONE_RE = re.compile(r"<@&\d+>|@(?:everyone|here)\b", re.IGNORECASE)
_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_DISCORD_TAG_RE = re.compile(r"<(?:@!?|@&|#|a?:[\w]+:)\d+>")
_URL_ONLY_RE = re.compile(r"^(?:https?://\S+\s*)+$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[^\W_]{3,}", re.UNICODE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,24}\b")
_ISO_DATE_RE = re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$")
_PHONE_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{2,4}\)?[\s.\-]?){2,4}\d{2,4}(?!\d)")


class MimicModBlocked(Exception):
    """Imagen o contenido bloqueado por `/mimic mod` (anti-NSFW/gore o PII)."""


def _is_phone_match(raw: str) -> bool:
    s = raw.strip()
    if _ISO_DATE_RE.match(s):
        return False
    # Descarta versiones tipo 1.21.4 o IPs simples cortas sin signo +
    if s.count(".") >= 2 and "+" not in s and len(re.sub(r"\D", "", s)) < 9:
        return False
    digits = re.sub(r"\D", "", s)
    # Teléfonos reales: 9 a 15 dígitos (excluye Discord snowflakes de 17-20 dígitos)
    if not (9 <= len(digits) <= 15):
        return False
    # Si son 9+ dígitos pegados sin separadores ni '+', evita falsos positivos de números largos al azar solo si >12 sin '+'
    if s.isdigit() and len(digits) > 12:
        return False
    return True


def has_pii(text: str) -> bool:
    """Detecta correos electrónicos o números de teléfono en el texto (sin falsos positivos en IDs de Discord)."""
    s = _DISCORD_TAG_RE.sub(" ", str(text or ""))
    if _EMAIL_RE.search(s):
        return True
    for m in _PHONE_CANDIDATE_RE.finditer(s):
        if _is_phone_match(m.group(0)):
            return True
    return False


def strip_pii(text: str) -> str:
    """Elimina correos electrónicos y números de teléfono preservando menciones/tags de Discord."""
    s = str(text or "")
    # Protege tags de Discord (<@123...>, <#123...>) temporalmente
    placeholders: list[str] = []

    def _stash(m: re.Match) -> str:
        idx = len(placeholders)
        placeholders.append(m.group(0))
        return f"\x00DTAG{idx}\x00"

    s = _DISCORD_TAG_RE.sub(_stash, s)
    s = _EMAIL_RE.sub("", s)

    def _sub_phone(m: re.Match) -> str:
        return "" if _is_phone_match(m.group(0)) else m.group(0)

    s = _PHONE_CANDIDATE_RE.sub(_sub_phone, s)
    for idx, orig in enumerate(placeholders):
        s = s.replace(f"\x00DTAG{idx}\x00", orig)
    return re.sub(r"[ \t]{2,}", " ", s).strip()


def _extract_moderation_jpegs(media_bytes: bytes, *, max_frames: int = 3) -> list[bytes]:
    """Extrae 1 frame (imagen estática) o hasta 3 frames representativos (GIF animado) en JPEG ligero en RAM."""
    jpegs: list[bytes] = []
    with Image.open(io.BytesIO(media_bytes)) as im:
        n_frames = max(1, int(getattr(im, "n_frames", 1) or 1))
        if n_frames == 1:
            indices = [0]
        elif n_frames == 2:
            indices = [0, 1]
        else:
            indices = sorted({0, n_frames // 2, n_frames - 1})[:max_frames]
        for idx in indices:
            try:
                im.seek(idx)
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                rgb.thumbnail((768, 768), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=75, optimize=True)
                jpegs.append(buf.getvalue())
            except Exception:
                continue
    return jpegs


async def moderate_mimic_media_bytes(
    media_bytes: bytes,
    *,
    openai_key: str = "",
    sightengine_user: str = "",
    sightengine_secret: str = "",
) -> tuple[bool, str]:
    """Evalúa una imagen o GIF contra porno y gore usando Sightengine (si hay) + OpenAI `omni-moderation-latest`."""
    if not media_bytes:
        return True, ""
    if not openai_key and not (sightengine_user and sightengine_secret):
        return True, ""
    try:
        frames = await asyncio.to_thread(_extract_moderation_jpegs, media_bytes)
    except Exception:
        return False, "imagen_invalida"
    if not frames:
        return False, "imagen_invalida"

    for jpeg_bytes in frames:
        # 1) Sightengine (anti-porno + anti-gore especializado) si está configurado
        if sightengine_user and sightengine_secret:
            se_res = await screenshot._sightengine_moderate_ram(
                jpeg_bytes,
                api_user=sightengine_user,
                api_secret=sightengine_secret,
            )
            if se_res is not None and not se_res.allowed:
                return False, se_res.category or "sightengine_nsfw_gore"

        # 2) OpenAI `omni-moderation-latest` multimodal (gratuito, detecta porno y gore)
        if openai_key:
            b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            try:
                async with httpx.AsyncClient(timeout=15.0) as hclient:
                    r = await hclient.post(
                        moderation.OPENAI_MOD_URL,
                        headers={"Authorization": f"Bearer {openai_key}"},
                        json={
                            "model": moderation.OPENAI_MOD_MODEL,
                            "input": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                            ],
                        },
                    )
                if r.status_code == 200:
                    data = r.json() or {}
                    results = data.get("results") or []
                    if results:
                        scores = results[0].get("category_scores") or {}
                        cats = results[0].get("categories") or {}
                        sex = float(scores.get("sexual", 0.0) or 0.0)
                        sex_min = float(scores.get("sexual/minors", 0.0) or 0.0)
                        gore = float(scores.get("violence/graphic", 0.0) or 0.0)
                        sh_int = float(scores.get("self-harm/intent", 0.0) or 0.0)
                        if cats.get("sexual/minors") or sex_min >= 0.10:
                            return False, "sexual_minors"
                        if sex >= 0.45:
                            return False, "porno_nsfw"
                        if gore >= 0.35 or sh_int >= 0.45:
                            return False, "gore_violencia_grafica"
            except Exception:
                log.debug("mimic_media_moderation_error", exc_info=True)
    return True, ""

_STOPWORDS = frozenset(
    {
        "que", "los", "las", "una", "uno", "unos", "unas", "para", "por", "con", "sin",
        "pero", "como", "cuando", "donde", "este", "esta", "estos", "estas", "eso", "esa",
        "aqui", "aquí", "alli", "allí", "porque", "todo", "toda", "todos", "todas", "algo",
        "nada", "muy", "mas", "más", "bien", "mal", "siempre", "nunca", "the", "and", "for",
        "with", "that", "this", "from", "have", "what", "when", "your", "just", "like", "you",
    }
)

_FONT_BOLD_CANDIDATES = (
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSansCondensed-Bold.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Bold.otf",
)
_FONT_SERIF_BOLD_CANDIDATES = (
    "/usr/share/fonts/liberation-serif-fonts/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/liberation-serif-fonts/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/google-noto-vf/NotoSerif[wght].ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
)
_FONT_SERIF_REG_CANDIDATES = (
    "/usr/share/fonts/liberation-serif-fonts/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/google-noto-vf/NotoSerif[wght].ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
)
_FONT_REG_CANDIDATES = (
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Regular.otf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
)
_AUTO_MEME_STYLES = ("impact", "demotivator", "caption", "quote")
_AUTO_MEME_WEIGHTS = (35, 35, 20, 10)


def _load_font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
    words = str(text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        bb = draw.textbbox((0, 0), cand, font=font)
        if (bb[2] - bb[0]) <= max_width or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines - 1:
                break
    if cur and len(lines) < max_lines:
        # Si sobran palabras cuando llegamos al límite, anexamos truncado limpio
        rem_idx = sum(len(ln.split()) for ln in lines) + len(cur.split())
        if rem_idx < len(words):
            cur = cur.rstrip(".,;: ") + "…"
        lines.append(cur)
    return lines


_URL_SCHEME_RE = re.compile(r"^https?://(?:www\.)?", re.IGNORECASE)
_ANY_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def normalize_blacklist_entry(entry: str) -> str:
    """Normaliza una palabra, frase o enlace/dominio para la blacklist de `/mimic mod blacklist`."""
    s = " ".join(str(entry or "").strip().split())
    if not s:
        return ""
    s = s.strip("<>")
    if s.lower().startswith(("http://", "https://", "www.")):
        s = _URL_SCHEME_RE.sub("", s)
        if s.lower().startswith("www."):
            s = s[4:]
        s = s.rstrip("/")
    return s.casefold()[:160]


def _matches_blacklist(text: str, blocked_entries: list[str] | None) -> bool:
    if not blocked_entries:
        return False
    low = str(text or "").casefold()
    low_no_scheme = _URL_SCHEME_RE.sub("", low).replace("https://", "").replace("http://", "").replace("www.", "")
    for entry in blocked_entries:
        e = normalize_blacklist_entry(entry)
        if e and (e in low or e in low_no_scheme):
            return True
    return False


def _redact_blacklist(text: str, blocked_entries: list[str] | None) -> str:
    s = str(text or "")
    if not blocked_entries:
        return s
    for entry in blocked_entries:
        e = normalize_blacklist_entry(entry)
        if not e:
            continue
        # Si el texto contiene un enlace que coincide con un dominio/ruta bloqueado, elimina el enlace entero
        if "." in e or "/" in e:
            def _drop_url(m: re.Match, target: str = e) -> str:
                u = m.group(0).casefold().replace("https://", "").replace("http://", "").replace("www.", "")
                return "" if target in u else m.group(0)

            s = _ANY_URL_RE.sub(_drop_url, s)
        s = re.sub(re.escape(e), "***", s, flags=re.IGNORECASE)
    return re.sub(r"[ \t]{2,}", " ", s).strip()


def is_gif_link_url(url: str) -> bool:
    """True si el enlace acaba en `.gif` o pertenece a Tenor / Giphy (y es HTTP/HTTPS público)."""
    raw = str(url or "").strip().strip("<>()[].,;!?")
    if not raw or len(raw) > 500:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "0.0.0.0") or host.endswith((".local", ".internal", ".onion")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False
    except ValueError:
        pass
    path_low = (parsed.path or "").lower()
    if path_low.endswith(".gif"):
        return True
    if host == "tenor.com" or host.endswith(".tenor.com"):
        return bool(parsed.path and parsed.path != "/")
    if host == "giphy.com" or host.endswith(".giphy.com"):
        return bool(parsed.path and parsed.path != "/")
    return False


def extract_gif_urls(text: str, *, attachments: Any = None) -> list[str]:
    """Extrae enlaces de GIFs (`.gif`, Tenor o Giphy) de texto y adjuntos."""
    found: list[str] = []
    seen: set[str] = set()
    for m in _GIF_URL_CANDIDATE_RE.finditer(str(text or "")):
        cand = m.group(0).rstrip(".,;:!?)]}>\"'")
        if is_gif_link_url(cand) and cand not in seen:
            seen.add(cand)
            found.append(cand)
    for att in attachments or ():
        url = str(getattr(att, "url", "") or "").strip()
        ct = str(getattr(att, "content_type", "") or "").lower()
        fname = str(getattr(att, "filename", "") or "").lower()
        if url and ("gif" in ct or fname.endswith(".gif")) and is_gif_link_url(url) and url not in seen:
            seen.add(url)
            found.append(url)
    return found[:3]


async def _fetch_gif_preview_bytes(url: str) -> bytes | None:
    """Descarga los bytes de un `.gif` directo o de la imagen `og:image` de Tenor/Giphy (máx 8 MB)."""
    if not is_gif_link_url(url):
        return None
    headers = {"User-Agent": "Mozilla/5.0 (compatible; NullBot/2.4)"}
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as hclient:
            r = await hclient.get(url, headers=headers)
            if r.status_code != 200 or not r.content:
                return None
            if len(r.content) > _MAX_GIF_FETCH_BYTES:
                return None
            ct = str(r.headers.get("content-type") or "").lower()
            if ct.startswith("image/"):
                return bytes(r.content)
            if "html" in ct:
                html_txt = r.text[:120_000]
                m = _OG_IMAGE_META_RE.search(html_txt)
                if not m:
                    return None
                preview_url = (m.group(1) or m.group(2) or "").strip()
                if not preview_url:
                    return None
                preview_url = urljoin(str(r.url), preview_url)
                p_parsed = urlparse(preview_url)
                if p_parsed.scheme.lower() not in ("http", "https"):
                    return None
                r2 = await hclient.get(preview_url, headers=headers)
                if (
                    r2.status_code == 200
                    and r2.content
                    and len(r2.content) <= _MAX_GIF_FETCH_BYTES
                    and str(r2.headers.get("content-type") or "").lower().startswith("image/")
                ):
                    return bytes(r2.content)
    except Exception:
        log.debug("mimic_gif_preview_fetch_failed url=%s", url[:80], exc_info=True)
    return None


def pick_random_learned_snippet(
    corpus: list[dict[str, Any]],
    *,
    blocked_words: list[str] | None = None,
    block_pii: bool = True,
    rng: random.Random | None = None,
) -> str:
    """Elige al azar una palabra suelta o frase cortísima real del corpus aprendido (sin IA)."""
    if not corpus:
        return ""
    r = rng or random
    clean_msgs: list[str] = []
    words_pool: list[str] = []
    for row in corpus:
        raw = str(row.get("content") or "").strip()
        if not raw or _matches_blacklist(raw, blocked_words):
            continue
        if block_pii and has_pii(raw):
            raw = strip_pii(raw)
        raw = _ROLE_OR_EVERYONE_RE.sub("", raw)
        raw = _DISCORD_TAG_RE.sub("", raw)
        raw = _ANY_URL_RE.sub("", raw)
        raw = " ".join(raw.split()).strip()
        if not raw or raw.startswith((".", "!", "/", "?", "-")):
            continue
        toks = raw.split()
        if 1 <= len(toks) <= 5 and 3 <= len(raw) <= 60:
            clean_msgs.append(raw)
        for tok in toks:
            w = tok.strip(".,;:!?\"'()[]{}`*~_|<>")
            if 3 <= len(w) <= 22 and w.casefold() not in _STOPWORDS and not w.isdigit():
                words_pool.append(w)

    if not clean_msgs and not words_pool:
        return ""
    # 60% palabra suelta random, 40% frase corta real del servidor
    prefer_word = (r.random() < 0.60 and bool(words_pool)) or not clean_msgs
    picked = r.choice(words_pool) if prefer_word else r.choice(clean_msgs)
    picked = _redact_blacklist(picked, blocked_words) if blocked_words else picked
    return picked.strip()[:80]


def sanitize_for_storage(
    text: str,
    *,
    blocked_words: list[str] | None = None,
    block_pii: bool = True,
) -> str:
    """Limpia un mensaje antes de guardarlo en memoria del servidor (sin pings masivos, PII ni blacklist)."""
    s = str(text or "").strip()
    if not s or _URL_ONLY_RE.match(s):
        return ""
    if _matches_blacklist(s, blocked_words):
        return ""
    if block_pii and has_pii(s):
        s = strip_pii(s)
    s = _ROLE_OR_EVERYONE_RE.sub("", s)
    s = " ".join(s.split())
    if len(s) < 6 or len(s) > 300:
        return ""
    return s


_THINK_TAG_NAMES = r"(?:think|thought|thinking|analysis|reasoning|scratchpad)"
_THINK_BLOCK_RE = re.compile(rf"<{_THINK_TAG_NAMES}\b[^>]*>.*?</{_THINK_TAG_NAMES}>", re.S | re.I)
_THINK_ORPHAN_CLOSE_RE = re.compile(rf"^.*?</{_THINK_TAG_NAMES}>\s*", re.S | re.I)
_THINK_UNCLOSED_RE = re.compile(rf"<{_THINK_TAG_NAMES}\b[^>]*>.*$", re.S | re.I)
_THINK_STRAY_TAG_RE = re.compile(rf"</?{_THINK_TAG_NAMES}\b[^>]*>", re.I)

# Prompt scaffolding / metadata echoes that Mimic must NEVER emit into Discord
_PROMPT_ID_SCAFFOLD_RE = re.compile(r"[\(\[]\s*id\s*:\s*\d{15,22}\s*[\)\]]", re.I)
_PROMPT_HEADER_ECHO_RE = re.compile(
    r"(?:"
    r"EJEMPLOS\s+APRENDIDOS\s+DEL\s+SERVIDOR|"
    r"CONVERSACI[ÓO]N\s+ACTUAL\s+DEL\s+CANAL|"
    r"TEMA\s+PEDIDO\s*:|"
    r"Tu\s+mensaje\s+anterior\s+fue\s*:|"
    r"te\s+acaba\s+de\s+responder\s+directamente\s*:"
    r")",
    re.I,
)

# Untagged ES/EN chain-of-thought and meta-analysis openers/headers (linear-time prefix)
_COT_LINE_HEADER_RE = re.compile(
    r"(?m)^[ \t#>*_•\-]*(?:\d{1,2}[\.\)][ \t*_]*)?"
    r"(?:"
    # Spanish CoT / meta-analysis headers
    r"detallando\s+el\s+contexto\b|"
    r"analizando\s+(?:el\s+mensaje|el\s+contexto|la\s+conversaci[oó]n|la\s+petici[oó]n|el\s+chat|el\s+tono|el\s+estilo)\b|"
    r"an[aá]lisis\s+(?:del\s+mensaje|del\s+contexto|de\s+la\s+conversaci[oó]n|del\s+chat|r[aá]pido)\b|"
    r"(?:el\s+)?mensaje\s+a\s+responder\s*:|"
    r"contexto\s+(?:de\s+la\s+conversaci[oó]n|actual|reciente|del\s+canal|del\s+servidor)\s*:|"
    r"estilo\s+(?:del\s+servidor|de\s+la\s+conversaci[oó]n|aprendido|y\s+tono)\s*:|"
    r"tono\s+y\s+estilo\s*:|"
    r"proceso\s+de\s+pensamiento\s*:|"
    r"razonamiento(?:\s+interno)?\s*:|"
    r"paso\s+\d+\s*:|"
    r"(?:borrador(?:es)?|opciones\s+de\s+respuesta|posibles\s+respuestas|propuesta\s+de\s+respuesta|respuesta\s+final)\s*:|"
    r"(?:reglas(?:\s+a\s+seguir)?|restricciones|directrices|objetivo)\s*:|"
    r"mi\s+respuesta\s+(?:debe|deber[ií]a|tiene\s+que)\b|"
    r"(?:debo|tengo\s+que|necesito)\s+responder\s+(?:como|con|en|al\s+mensaje|de\s+forma)\b|"
    r"para\s+responder\s+(?:a\s+esto|de\s+forma\s+natural|en\s+personaje|como\s+miembro)\b|"
    r"el\s+usuario\s+(?:dice|pide|pregunta|escribi[oó]|menciona|quiere|est[aá]\s+intentando)\b|"
    r"la\s+conversaci[oó]n\s+(?:actual\s+)?(?:trata|gira|va)\s+sobre\b|"
    # English CoT / meta-analysis headers
    r"thinking\s+process\s*:|"
    r"internal\s+(?:thoughts?|monologue|reasoning)\s*:|"
    r"chain\s+of\s+thought\s*:|"
    r"analyz(?:e|ing)\s+the\s+(?:request|message|context|conversation|chat|prompt|input)\b|"
    r"(?:message|prompt)\s+to\s+respond\s+to\s*:|"
    r"conversation\s+context\s*:|"
    r"server\s+style(?:\s*(?:&|and)\s*lore)?\s*:|"
    r"step\s+\d+\s*:|"
    r"(?:draft(?:ing)?\s+(?:a\s+)?(?:response|reply|options?)|possible\s+(?:replies|responses)|final\s+(?:response|reply|answer|output))\s*:|"
    r"(?:constraints|requirements|guidelines|persona|tone\s*(?:&|and)\s*style)\s*:|"
    r"let(?:'s|s|\s+me)\s+(?:analyze|break\s+down|review|check|draft|think\s+about)\s+(?:the|this)\b|"
    r"(?:i\s+need\s+to|i\s+should|i\s+must|i'll|i\s+will)\s+(?:respond|reply|generate|write|act)\s+(?:as\s+a|like\s+a|in\s+character|with\s+a\s+short)\b|"
    r"the\s+user\s+(?:is\s+asking|asked|said|wrote|wants|mentions|is\s+trying\s+to)\b"
    r")",
    re.I,
)

# Structural multi-line outline leak in single-message reply mode (e.g. "1. ... \n 2. ..." or "1. ... \n • ...")
_MULTI_NUMBERED_LINE_RE = re.compile(r"(?m)^[ \t]*\d{1,2}[\.\)][ \t]+\S")
_BULLET_LINE_RE = re.compile(r"(?m)^[ \t]*[•\-\*][ \t]+\S")
_META_THIRD_PERSON_RE = re.compile(
    r"(?:"
    r"est[aá]\s+intentando\s+(?:configurar|crear|hacer|pedir|preguntar)|"
    r"un\s+bot\s+de\s+discord|"
    r"servidor\s+de\s+discord|"
    r"is\s+trying\s+to\s+(?:configure|set\s+up|create|ask)|"
    r"a\s+discord\s+(?:bot|server)"
    r")",
    re.I,
)


def strip_reasoning_tags(text: str) -> str:
    """Elimina bloques `<think>`/`<thought>`/`<analysis>`/`<reasoning>` cerrados, huérfanos o truncados."""
    s = str(text or "")
    if not s:
        return ""
    s = _THINK_BLOCK_RE.sub("", s)
    s = _THINK_ORPHAN_CLOSE_RE.sub("", s)
    s = _THINK_UNCLOSED_RE.sub("", s)
    s = _THINK_STRAY_TAG_RE.sub("", s)
    return s.strip()


def looks_like_cot_leak(text: str, *, mode: str = "reply") -> bool:
    """Detecta fugas de chain-of-thought, análisis meta en ES/EN o ecos del prompt en salidas de Mimic."""
    raw = str(text or "").strip()
    if not raw:
        return False
    if _PROMPT_ID_SCAFFOLD_RE.search(raw):
        return True
    if _PROMPT_HEADER_ECHO_RE.search(raw):
        return True
    if _COT_LINE_HEADER_RE.search(raw):
        return True
    if mode != "dialog":
        numbered = _MULTI_NUMBERED_LINE_RE.findall(raw)
        bullets = _BULLET_LINE_RE.findall(raw)
        if len(numbered) >= 2:
            return True
        if numbered and bullets:
            return True
        if (numbered or bullets) and _META_THIRD_PERSON_RE.search(raw):
            return True
    return False


def sanitize_output(
    text: str,
    *,
    mention_users: bool = False,
    allowed_user_ids: set[int] | None = None,
    blocked_words: list[str] | None = None,
    block_pii: bool = True,
    mode: str = "reply",
) -> str:
    """Sanitiza la respuesta generada: bloquea CoT/razonamiento, `(id:...)`, `@everyone`, `@here`, roles, PII y blacklist."""
    s = strip_reasoning_tags(text)
    if not s or looks_like_cot_leak(s, mode=mode):
        return ""
    s = _PROMPT_ID_SCAFFOLD_RE.sub("", s)
    # Quita comillas envolventes o prefijos tipo "Null:" que a veces agregan los LLMs
    s = re.sub(r"^(?:null|bot|asistente)\s*:\s*", "", s, flags=re.IGNORECASE).strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "«" and s[-1] == "»")):
        s = s[1:-1].strip()
    s = _ROLE_OR_EVERYONE_RE.sub("", s)

    def _fix_user_mention(match: re.Match) -> str:
        uid = int(match.group(1))
        if mention_users and allowed_user_ids and uid in allowed_user_ids:
            return f"<@{uid}>"
        return ""

    s = _USER_MENTION_RE.sub(_fix_user_mention, s)
    if block_pii:
        s = strip_pii(s)
    s = _redact_blacklist(s, blocked_words)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    return s[:400].strip()


def safe_allowed_mentions(mention_users: bool) -> discord.AllowedMentions:
    """Siempre bloquea `@everyone`, `@here` y roles; solo permite usuarios si el admin activó el booleano."""
    return discord.AllowedMentions(everyone=False, roles=False, users=bool(mention_users))


def select_relevant_learned(
    corpus: list[dict],
    recent_texts: list[str],
    *,
    topic: str = "",
    max_relevant: int = 24,
    max_style: int = 16,
) -> list[dict]:
    """Selecciona ejemplos del corpus aprendido del servidor relevantes al contexto actual + muestra de estilo."""
    if not corpus:
        return []
    query_blob = " ".join(recent_texts[-15:]) + " " + str(topic or "")
    q_tokens = Counter(
        t.casefold()
        for t in _TOKEN_RE.findall(query_blob)
        if t.casefold() not in _STOPWORDS
    )
    scored: list[tuple[int, dict]] = []
    for row in corpus:
        c = str(row.get("content") or "")
        if not c:
            continue
        score = 0
        if q_tokens:
            seen_t: set[str] = set()
            for tok in _TOKEN_RE.findall(c):
                tl = tok.casefold()
                if tl in q_tokens and tl not in seen_t:
                    seen_t.add(tl)
                    score += q_tokens[tl]
        scored.append((score, row))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    picked: list[dict] = []
    picked_ids: set[int] = set()
    for sc, row in scored:
        if sc <= 0 or len(picked) >= max_relevant:
            break
        rid = int(row.get("id", 0))
        if rid not in picked_ids:
            picked.append(row)
            picked_ids.add(rid)

    rest = [row for _, row in scored if int(row.get("id", 0)) not in picked_ids]
    if rest:
        sample_n = min(max_style, len(rest))
        picked.extend(random.sample(rest, sample_n))
    return picked


def render_demotivator_png(image_bytes: bytes, title: str, subtitle: str = "") -> bytes:
    """Renderiza un póster clásico Demotivator (estilo Times/Liberation Serif, doble marco fino blanco, fondo negro)."""
    with Image.open(io.BytesIO(image_bytes)) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")
    target_w = 600
    scale = target_w / max(1, im.width)
    target_h = max(240, min(600, int(round(im.height * scale))))
    im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)

    pad_x = 68
    pad_top = 56
    inner_gap = 7
    canvas_w = target_w + pad_x * 2

    tmp_draw = ImageDraw.Draw(Image.new("RGB", (canvas_w, 120), (0, 0, 0)))
    title_clean = title.strip() or "..."
    sub_clean = subtitle.strip()
    title_size = 50 if len(title_clean) <= 22 else (42 if len(title_clean) <= 38 else 34)
    f_title = _load_font(_FONT_SERIF_BOLD_CANDIDATES, title_size)
    f_sub = _load_font(_FONT_SERIF_REG_CANDIDATES, 26)

    t_lines = _wrap_text(tmp_draw, title_clean, f_title, canvas_w - 64, max_lines=2) or ["..."]
    s_lines = _wrap_text(tmp_draw, sub_clean, f_sub, canvas_w - 84, max_lines=3) if sub_clean else []

    t_step = title_size + 10
    s_step = 34
    text_h = len(t_lines) * t_step + (len(s_lines) * s_step + 14 if s_lines else 0) + 46
    canvas_h = pad_top + target_h + inner_gap + 28 + text_h

    canvas = Image.new("RGB", (canvas_w, canvas_h), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Doble borde clásico Demotivator: marco fino exterior blanco + margen interior negro + borde fino sobre foto
    bx0 = pad_x - inner_gap
    by0 = pad_top - inner_gap
    bx1 = pad_x + target_w + inner_gap
    by1 = pad_top + target_h + inner_gap
    draw.rectangle([bx0, by0, bx1, by1], outline=(255, 255, 255), width=2)
    canvas.paste(im, (pad_x, pad_top))
    draw.rectangle([pad_x, pad_top, pad_x + target_w - 1, pad_top + target_h - 1], outline=(210, 210, 210), width=1)

    y = by1 + 26
    for ln in t_lines:
        bb = draw.textbbox((0, 0), ln, font=f_title)
        lw = bb[2] - bb[0]
        emoji_render.draw_text(canvas, draw, ((canvas_w - lw) // 2, y), ln, f_title, (255, 255, 255))
        y += t_step
    if s_lines:
        y += 8
        for ln in s_lines:
            bb = draw.textbbox((0, 0), ln, font=f_sub)
            lw = bb[2] - bb[0]
            emoji_render.draw_text(canvas, draw, ((canvas_w - lw) // 2, y), ln, f_sub, (235, 235, 235))
            y += s_step

    out = io.BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return out.getvalue()


def render_quote_png(image_bytes: bytes, quote_text: str, author_label: str) -> bytes:
    """Renderiza una tarjeta de cita célebre (estilo Jacque Fresco / GenAI) con retrato en B/N."""
    W, H = 900, 420
    canvas = Image.new("RGB", (W, H), (10, 10, 12))
    draw = ImageDraw.Draw(canvas)

    with Image.open(io.BytesIO(image_bytes)) as raw_im:
        portrait = ImageOps.exif_transpose(raw_im).convert("L").convert("RGB")
    portrait = ImageOps.fit(portrait, (360, H), method=Image.Resampling.LANCZOS)
    canvas.paste(portrait, (0, 0))

    # Degradado suave a negro en el borde derecho del retrato
    for x in range(240, 360):
        alpha = (x - 240) / 120.0
        for y in range(H):
            r, g, b = canvas.getpixel((x, y))
            nr = int(r * (1.0 - alpha) + 10 * alpha)
            ng = int(g * (1.0 - alpha) + 10 * alpha)
            nb = int(b * (1.0 - alpha) + 12 * alpha)
            canvas.putpixel((x, y), (nr, ng, nb))

    f_quote = _load_font(_FONT_BOLD_CANDIDATES, 28)
    f_auth = _load_font(_FONT_REG_CANDIDATES, 19)
    text_x = 390
    max_w = W - text_x - 42
    q_clean = f"«{quote_text.strip()}»"
    lines = _wrap_text(draw, q_clean, f_quote, max_w, max_lines=6)
    block_h = len(lines) * 38 + 42
    y = max(46, (H - block_h) // 2)
    for ln in lines:
        emoji_render.draw_text(canvas, draw, (text_x, y), ln, f_quote, (248, 248, 248))
        y += 38
    y += 16
    auth_txt = f"— {author_label[:36]}"
    emoji_render.draw_text(canvas, draw, (text_x, y), auth_txt, f_auth, (165, 170, 180))

    draw.rectangle([0, 0, W - 1, H - 1], outline=(42, 44, 50), width=2)
    out = io.BytesIO()
    canvas.save(out, format="PNG", optimize=True)
    return out.getvalue()


class MimicManager:
    """Gestor en memoria de contadores de intervalo, cooldowns y generación IA para `/mimic`."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self._msg_counts: dict[int, int] = {}
        self._next_target: dict[int, int] = {}
        self._last_auto_ts: dict[int, float] = {}
        self._last_manual_ts: dict[int, float] = {}
        self._last_reply_ts: dict[int, float] = {}
        self._channel_locks: dict[int, asyncio.Lock] = {}
        self._webhook_channel_cache: dict[str, int] = {}
        self._gif_checked_cache: dict[tuple[int, str], bool] = {}

    async def learn_gif_urls_from_message(
        self,
        *,
        guild_id: int,
        author_id: int,
        content: str,
        attachments: Any = None,
    ) -> int:
        """Valida y aprende enlaces de GIFs (`.gif`, Tenor, Giphy) aprobados por la moderación interna."""
        urls = extract_gif_urls(content, attachments=attachments)
        if not urls:
            return 0
        store = self.client.service.store
        if not hasattr(store, "mimic_add_gif"):
            return 0
        cfg = store.mimic_config(guild_id)
        filters = store.mimic_filters(guild_id)
        mod_nsfw = bool(cfg.get("mod_nsfw", True))
        svc_cfg = self.client.service.config
        openai_key = getattr(svc_cfg, "openai_key", "") or ""
        se_user = getattr(svc_cfg, "sightengine_user", "") or ""
        se_secret = getattr(svc_cfg, "sightengine_secret", "") or ""
        has_mod_keys = bool(openai_key or (se_user and se_secret))

        added = 0
        for u in urls:
            cache_key = (int(guild_id), u)
            if cache_key in self._gif_checked_cache:
                continue
            if _matches_blacklist(u, filters):
                self._gif_checked_cache[cache_key] = False
                continue
            if mod_nsfw and has_mod_keys:
                preview_bytes = await _fetch_gif_preview_bytes(u)
                if not preview_bytes:
                    self._gif_checked_cache[cache_key] = False
                    continue
                ok_img, reason = await moderate_mimic_media_bytes(
                    preview_bytes,
                    openai_key=openai_key,
                    sightengine_user=se_user,
                    sightengine_secret=se_secret,
                )
                if not ok_img:
                    self._gif_checked_cache[cache_key] = False
                    log.info("mimic_gif_mod_blocked guild=%s reason=%s", guild_id, reason)
                    continue
            self._gif_checked_cache[cache_key] = True
            if len(self._gif_checked_cache) > 2000:
                self._gif_checked_cache.clear()
            if store.mimic_add_gif(guild_id, u, added_by=author_id, max_keep=MAX_LEARNED_GIFS):
                added += 1
        return added

    def remember_bot_message(self, guild_id: int, sent_msg: Any) -> None:
        mid = int(getattr(sent_msg, "id", 0) or 0)
        if mid:
            try:
                self.client.service.store.mimic_remember_bot_message(guild_id, mid)
            except Exception:
                log.debug("mimic_remember_bot_msg_failed", exc_info=True)

    def is_mimic_message(self, message_id: int | None) -> bool:
        if not message_id:
            return False
        try:
            return bool(self.client.service.store.mimic_is_bot_message(int(message_id)))
        except Exception:
            return False

    def _clear_channel_state(self, channel_id: int) -> None:
        cid = int(channel_id or 0)
        if not cid:
            return
        self._msg_counts.pop(cid, None)
        self._next_target.pop(cid, None)
        self._last_auto_ts.pop(cid, None)
        self._channel_locks.pop(cid, None)

    def prune_deleted_channels(self, guild: Any) -> list[int]:
        """Elimina de `mimic_channels` los canales que ya fueron borrados del servidor."""
        gid = int(getattr(guild, "id", 0) or 0)
        store = getattr(getattr(self.client, "service", None), "store", None)
        if not gid or store is None:
            return []
        channels = store.mimic_channels(gid)
        get_ch = getattr(guild, "get_channel", None)
        guild_channels = getattr(guild, "channels", None)
        if not callable(get_ch) or not guild_channels:
            return channels
        alive: list[int] = []
        for cid in channels:
            if get_ch(cid) is None:
                store.mimic_remove_channel(gid, cid)
                self._clear_channel_state(cid)
                log.info("mimic_pruned_deleted_channel guild=%s channel=%s", gid, cid)
            else:
                alive.append(cid)
        return alive

    def on_guild_channel_delete(self, channel: Any) -> None:
        """Limpia automáticamente un canal borrado de `/mimic` y sus webhooks asociadas."""
        gid = int(getattr(getattr(channel, "guild", None), "id", 0) or 0)
        cid = int(getattr(channel, "id", 0) or 0)
        if not gid or not cid:
            return
        self._clear_channel_state(cid)
        store = getattr(getattr(self.client, "service", None), "store", None)
        if store is None:
            return
        try:
            if cid in store.mimic_channels(gid):
                store.mimic_remove_channel(gid, cid)
                log.info("mimic_deleted_channel_removed guild=%s channel=%s", gid, cid)
        except Exception:
            log.debug("mimic_channel_delete_cleanup_failed guild=%s channel=%s", gid, cid, exc_info=True)
        dead_urls = [u for u, cached_cid in self._webhook_channel_cache.items() if cached_cid == cid]
        for u in dead_urls:
            self._webhook_channel_cache[u] = -1
        try:
            cfg = store.mimic_config(gid)
            wh_url = str(cfg.get("webhook_url") or "").strip()
            if wh_url:
                parsed = webhook.parse_discord_webhook_url(wh_url)
                if parsed:
                    wh_id, _, canonical_url = parsed
                    belongs_to_deleted = canonical_url in dead_urls
                    if not belongs_to_deleted and callable(getattr(store, "list_guild_webhooks", None)):
                        for row in store.list_guild_webhooks(gid):
                            if int(row.get("webhook_id") or 0) == int(wh_id) and int(row.get("channel_id") or 0) == cid:
                                belongs_to_deleted = True
                                break
                    if belongs_to_deleted:
                        store.mimic_set_config(gid, webhook_url="")
                        self._webhook_channel_cache[canonical_url] = -1
                        log.info("mimic_deleted_channel_webhook_cleared guild=%s channel=%s", gid, cid)
        except Exception:
            log.debug("mimic_webhook_delete_cleanup_failed guild=%s channel=%s", gid, cid, exc_info=True)

    def _clear_dead_webhook(self, guild_id: int, target_channel_id: int | None, canonical_url: str) -> None:
        """Marca como eliminada una webhook 404 y la limpia de SQLite para no reintentar en vano."""
        self._webhook_channel_cache[canonical_url] = -1
        store = getattr(getattr(self.client, "service", None), "store", None)
        if store is None:
            return
        cid = int(target_channel_id or 0)
        try:
            if cid and callable(getattr(store, "mimic_get_channel_webhook", None)):
                ch_wh = str(store.mimic_get_channel_webhook(guild_id, cid) or "").strip()
                parsed_ch = webhook.parse_discord_webhook_url(ch_wh) if ch_wh else None
                if parsed_ch and parsed_ch[2] == canonical_url:
                    store.mimic_set_channel_webhook(guild_id, cid, "")
                    log.info("mimic_dead_channel_webhook_cleared guild=%s channel=%s", guild_id, cid)
                    return
            cfg = store.mimic_config(guild_id)
            g_wh = str(cfg.get("webhook_url") or "").strip()
            parsed_g = webhook.parse_discord_webhook_url(g_wh) if g_wh else None
            if parsed_g and parsed_g[2] == canonical_url:
                store.mimic_set_config(guild_id, webhook_url="")
                log.info("mimic_dead_global_webhook_cleared guild=%s", guild_id)
        except Exception:
            log.debug("mimic_dead_webhook_cleanup_failed guild=%s", guild_id, exc_info=True)

    async def _resolve_webhook_for_channel(
        self,
        guild_id: int,
        target_channel_id: int | None,
        fallback_webhook_url: str,
    ) -> str:
        """Devuelve la URL de webhook que pertenece realmente a `target_channel_id` (evita enviar todo al canal 1)."""
        store = getattr(getattr(self.client, "service", None), "store", None)
        cid = int(target_channel_id or 0)

        # 1) Webhook específica configurada en el propio canal (`/mimic canal agregar ... webhook:<url>`)
        if cid and store is not None and callable(getattr(store, "mimic_get_channel_webhook", None)):
            ch_wh = str(store.mimic_get_channel_webhook(guild_id, cid) or "").strip()
            if ch_wh:
                parsed_ch = webhook.parse_discord_webhook_url(ch_wh)
                if parsed_ch and self._webhook_channel_cache.get(parsed_ch[2]) == -1:
                    return ""
                return ch_wh

        # 2) Webhook global del servidor: comprobar que realmente pertenezca a este canal
        parsed = webhook.parse_discord_webhook_url(fallback_webhook_url)
        if not parsed:
            return ""
        wh_id, _, canonical_url = parsed
        if self._webhook_channel_cache.get(canonical_url) == -1:
            return ""
        if not cid:
            return canonical_url

        # Si fue creada con `/webhook create`, ya conocemos su `channel_id` en SQLite sin hacer HTTP
        if store is not None and callable(getattr(store, "list_guild_webhooks", None)):
            try:
                for row in store.list_guild_webhooks(guild_id):
                    if int(row.get("webhook_id") or 0) == int(wh_id):
                        known_cid = int(row.get("channel_id") or 0)
                        if known_cid:
                            self._webhook_channel_cache[canonical_url] = known_cid
                            return canonical_url if known_cid == cid else ""
            except Exception:
                pass

        cached_cid = self._webhook_channel_cache.get(canonical_url)
        if cached_cid is not None:
            return canonical_url if cached_cid == cid else ""

        try:
            wh_obj = discord.Webhook.from_url(canonical_url, client=self.client)
            if callable(getattr(wh_obj, "fetch", None)):
                fetched = await wh_obj.fetch()
                real_cid = int(getattr(fetched, "channel_id", 0) or 0)
                if real_cid:
                    self._webhook_channel_cache[canonical_url] = real_cid
                    return canonical_url if real_cid == cid else ""
        except discord.NotFound:
            self._clear_dead_webhook(guild_id, cid, canonical_url)
            return ""
        except Exception:
            log.debug("mimic_webhook_channel_verify_failed guild=%s", guild_id, exc_info=True)
        return canonical_url

    async def send_via_webhook_or_fallback(
        self,
        *,
        guild_id: int,
        webhook_url: str,
        target_channel_id: int | None = None,
        content: str | None = None,
        file_bytes: bytes | None = None,
        filename: str = "mimic.png",
        allowed_mentions: discord.AllowedMentions = NO_MENTIONS,
    ) -> discord.Message | None:
        """Envía el mensaje por la webhook del canal correcto o devuelve `None` para responder como bot en ese canal."""
        effective_url = await self._resolve_webhook_for_channel(
            guild_id,
            target_channel_id,
            webhook_url,
        )
        parsed = webhook.parse_discord_webhook_url(effective_url)
        if not parsed:
            return None
        _, _, canonical_url = parsed
        try:
            wh = discord.Webhook.from_url(canonical_url, client=self.client)
            send_kw: dict[str, Any] = {
                "wait": True,
                "allowed_mentions": allowed_mentions,
            }
            if content is not None:
                send_kw["content"] = content
            if file_bytes is not None:
                f = discord.File(io.BytesIO(file_bytes), filename=filename)
                try:
                    sent = await wh.send(file=f, **send_kw)
                finally:
                    f.close()
            else:
                sent = await wh.send(**send_kw)
            self.remember_bot_message(guild_id, sent)
            return sent
        except discord.NotFound:
            self._clear_dead_webhook(guild_id, target_channel_id, canonical_url)
            return None
        except Exception:
            log.debug("mimic_webhook_send_failed guild=%s", guild_id, exc_info=True)
            return None

    def _lock_for(self, channel_id: int) -> asyncio.Lock:
        lock = self._channel_locks.get(channel_id)
        if lock is None:
            lock = asyncio.Lock()
            self._channel_locks[channel_id] = lock
        return lock

    def _pick_target(self, interval: int, random_interval: bool) -> int:
        base = max(5, min(200, int(interval)))
        if not random_interval:
            return base
        lo = max(5, int(round(base * 0.6)))
        hi = min(250, int(round(base * 1.4)))
        return random.randint(lo, max(lo, hi))

    def _select_mimic_model(self) -> Any:
        catalog = self.client.service.catalog
        for key in (
            "abl/qwen4-35b-abliterated",
            "abl/deepseek-v4.1-flash-abliterated",
            "abl/deepseek-v4.1-flash-1214",
            "or/meta/muse-ember-1.1",
        ):
            m = catalog.get(key)
            if m is not None:
                return m
        return catalog.default()

    def _select_mimic_fallback_model(self, primary: Any) -> Any | None:
        """Elige un modelo alternativo con clave configurada para reintentar si el primario filtra CoT."""
        catalog = self.client.service.catalog
        cfg = self.client.service.config
        primary_key = getattr(primary, "key", None)
        for key in (
            "abl/deepseek-v4.1-flash-abliterated",
            "abl/deepseek-v4.1-flash-1214",
            "google/gemini-3.5-flash",
            "nv/nvidia/nemotron-3.5-super-vl-120b-a12b",
            "or/meta/muse-ember-1.1",
        ):
            if key == primary_key:
                continue
            m = catalog.get(key)
            if m is not None and cfg.key_for(m.provider):
                return m
        return None

    async def _collect_recent_channel_history(
        self,
        channel: Any,
        *,
        limit: int = RECENT_CONTEXT_LIMIT,
    ) -> tuple[list[dict[str, Any]], set[int]]:
        """Lee los mensajes recientes del canal para que la IA entienda el contexto exacto."""
        recent: list[dict[str, Any]] = []
        user_ids: set[int] = set()
        hist_fn = getattr(channel, "history", None)
        if not callable(hist_fn):
            return recent, user_ids
        try:
            async for m in hist_fn(limit=limit):
                author = getattr(m, "author", None)
                if author is None or getattr(author, "bot", False):
                    continue
                txt = sanitize_for_storage(getattr(m, "content", "") or "")
                if not txt:
                    continue
                uid = int(getattr(author, "id", 0) or 0)
                name = str(getattr(author, "display_name", None) or getattr(author, "name", "user"))[:28]
                if uid:
                    user_ids.add(uid)
                recent.append({"user_id": uid, "author": name, "content": txt})
        except Exception:
            log.debug("mimic_history_read_error channel=%s", getattr(channel, "id", None), exc_info=True)
        recent.reverse()
        return recent, user_ids

    async def generate_reply_text(
        self,
        *,
        guild_id: int,
        channel: Any,
        caller_uid: int,
        topic: str = "",
        mode: str = "reply",
        mention_users: bool = False,
    ) -> tuple[str, set[int]]:
        """Genera una respuesta o diálogo coherente con el contexto actual + estilo aprendido del server."""
        store = self.client.service.store
        cfg = store.mimic_config(guild_id)
        block_pii = bool(cfg.get("mod_pii", True))
        filters = store.mimic_filters(guild_id)
        corpus = store.mimic_messages(guild_id, limit=MAX_LEARNED_MESSAGES)
        recent, recent_uids = await self._collect_recent_channel_history(channel, limit=RECENT_CONTEXT_LIMIT)
        if block_pii:
            recent = [{**r, "content": strip_pii(r["content"])} for r in recent if strip_pii(r["content"])]

        include_ids = bool(mention_users and mode == "reply")
        recent_lines = [
            f"{r['author']} (id:{r['user_id']}): {r['content']}"
            if include_ids and r.get("user_id")
            else f"{r['author']}: {r['content']}"
            for r in recent[-30:]
        ]
        learned = select_relevant_learned(
            corpus,
            [r["content"] for r in recent],
            topic=topic,
            max_relevant=24,
            max_style=16,
        )
        learned_lines = [f"- {r['author_name']}: {r['content']}" for r in learned]
        allowed_uids = set(recent_uids) | {int(r["user_id"]) for r in learned if r.get("user_id")}

        lang = store.guild_language(guild_id)
        lang_hint = "español" if lang == "es" else f"el idioma de la conversación ({lang})"

        anti_cot_rule = (
            " PROHIBIDO pensar en voz alta, analizar el contexto, enumerar pasos, usar listas con viñetas, "
            "escribir encabezados, citar `(id:...)` o etiquetas `<think>`. "
            "Responde DIRECTAMENTE con el texto final sin ninguna explicación ni análisis previo."
        )

        if mode == "dialog":
            sys_prompt = (
                f"Eres un generador de diálogos cómicos para un servidor de Discord en {lang_hint}. "
                "Escribe un mini-diálogo de 3 a 5 líneas entre miembros reales vistos abajo, totalmente coherente "
                "con la conversación actual o el tema pedido, imitando su humor, jerga y forma de escribir. "
                "Formato estricto: `Nombre: frase` en cada línea. Sin explicaciones, sin Markdown extra, "
                "nunca digas que eres una IA, nunca uses @everyone ni @here ni menciones de rol."
                + anti_cot_rule
            )
            strict_sys_prompt = (
                f"Devuelve SOLO 3 a 5 líneas en {lang_hint} con el formato `Nombre: frase` imitando el chat. "
                "Sin análisis, sin encabezados, sin pasos numerados, sin `<think>`, sin explicar nada."
            )
            max_out = 220
        elif mode == "meme_json":
            sys_prompt = (
                f"Eres un creador de memes ingeniosos para un servidor de Discord en {lang_hint}. "
                "Basándote en el contexto reciente del chat y el lore/jerga aprendida del servidor, "
                "devuelve ÚNICAMENTE un JSON válido con dos claves: `top` (frase corta superior o título, máx 10 palabras) "
                "y `bottom` (remate gracioso o subtítulo coherente con el chat, máx 14 palabras). "
                "Sin bloques de código, sin explicaciones, sin @everyone ni roles."
                + anti_cot_rule
            )
            strict_sys_prompt = (
                f'Devuelve ÚNICAMENTE un objeto JSON válido en {lang_hint}: {{"top": "...", "bottom": "..."}}. '
                "Empieza directamente con `{` y termina con `}`. Sin análisis ni texto adicional."
            )
            max_out = 120
        else:
            mention_rule = (
                "Si encaja de forma muy natural, puedes mencionar a un usuario activo usando `<@ID>` (solo IDs reales de la lista, jamás escribas `(id:...)`)."
                if mention_users
                else "NO menciones usuarios con `<@ID>` ni escribas IDs."
            )
            sys_prompt = (
                f"Eres un miembro más de este servidor de Discord (NO un asistente IA). Habla en {lang_hint}. "
                "Lee la conversación actual y los mensajes aprendidos del servidor para absorber su jerga, humor, "
                "sarcasmo, minúsculas, abreviaturas y bromas internas sin sermonear ni censurarte por palabrotas "
                "o piques normales de amigos. Responde con 1 frase corta y natural (máx. 24 palabras) "
                "que sea 100% coherente con lo que están hablando ahora mismo. "
                f"{mention_rule} Nunca uses comillas envolventes, nunca pongas tu nombre delante, "
                "nunca digas que eres una IA ni ofrezcas ayuda, nunca pongas @everyone, @here ni roles."
                + anti_cot_rule
            )
            strict_sys_prompt = (
                f"Responde como un usuario normal de Discord en {lang_hint} con UNA sola frase corta (máx. 20 palabras) "
                "coherente con el último mensaje del chat. NUNCA analices el contexto, NUNCA enumeres ni expliques nada, "
                "NUNCA cites IDs ni bloques `<think>`. Empieza directamente con la frase."
            )
            max_out = 120

        user_parts: list[str] = []
        if learned_lines:
            user_parts.append("EJEMPLOS APRENDIDOS DEL SERVIDOR (estilo y lore):\n" + "\n".join(learned_lines))
        if recent_lines:
            user_parts.append("CONVERSACIÓN ACTUAL DEL CANAL (más reciente al final):\n" + "\n".join(recent_lines))
        if topic.strip():
            user_parts.append(f"TEMA PEDIDO: {topic.strip()[:180]}")
        elif not recent_lines and not learned_lines:
            user_parts.append("Aún hay pocos mensajes en el canal; suelta un comentario corto y natural de servidor.")

        user_content = "\n\n".join(user_parts)
        primary_model = self._select_mimic_model()
        fallback_model = self._select_mimic_fallback_model(primary_model)
        attempts: list[tuple[Any, str]] = [
            (primary_model, sys_prompt),
            (fallback_model or primary_model, strict_sys_prompt),
        ]

        store_ref = getattr(getattr(self.client, "service", None), "store", None)
        rec = getattr(store_ref, "record_extra_tokens", None)

        for idx, (cand_model, cand_sys) in enumerate(attempts):
            try:
                comp = await self.client.service.llm.complete(
                    caller_uid,
                    cand_model,
                    [
                        {"role": "system", "content": cand_sys},
                        {"role": "user", "content": user_content},
                    ],
                    max_output=max_out,
                    kind="mimic",
                    reasoning_effort="off",
                    skip_quota=True,
                    timeout=20,
                )
            except Exception:
                if idx == 0:
                    raise
                log.warning(
                    "mimic_cot_retry_failed guild=%s mode=%s model=%s",
                    guild_id,
                    mode,
                    getattr(cand_model, "key", cand_model),
                    exc_info=True,
                )
                return "", allowed_uids

            if callable(rec):
                try:
                    p_tok = int(getattr(comp, "prompt_tokens", 0) or 0)
                    c_tok = int(getattr(comp, "completion_tokens", 0) or 0)
                    t_tok = int(getattr(comp, "tokens", 0) or (p_tok + c_tok))
                    model_key = str(getattr(getattr(comp, "model", None), "key", "") or cand_model)
                    if t_tok > 0:
                        rec(
                            caller_uid,
                            model_key,
                            {
                                "prompt_tokens": p_tok,
                                "completion_tokens": c_tok,
                                "total_tokens": t_tok,
                            },
                            kind="mimic",
                        )
                except Exception:
                    log.debug("mimic_record_tokens_failed", exc_info=True)

            raw = str((comp.message or {}).get("content") or "").strip()
            if mode == "meme_json":
                stripped = strip_reasoning_tags(raw)
                if stripped and not looks_like_cot_leak(stripped, mode="meme_json"):
                    return stripped, allowed_uids
            else:
                clean = sanitize_output(
                    raw,
                    mention_users=(mention_users and mode == "reply"),
                    allowed_user_ids=allowed_uids,
                    blocked_words=filters,
                    block_pii=block_pii,
                    mode=mode,
                )
                if clean:
                    return clean, allowed_uids

            log.warning(
                "mimic_cot_leak_blocked guild=%s mode=%s attempt=%s model=%s preview=%r",
                guild_id,
                mode,
                idx + 1,
                getattr(getattr(comp, "model", None), "key", getattr(cand_model, "key", "")),
                raw[:120],
            )

        return "", allowed_uids

    async def generate_meme_bytes(
        self,
        *,
        guild: Any,
        channel: Any,
        caller_user: Any,
        style: str = "impact",
        topic: str = "",
        attachment: discord.Attachment | None = None,
    ) -> tuple[bytes, str]:
        """Genera un meme visual (`impact` | `caption` | `demotivator` | `quote`) con texto IA coherente del server."""
        guild_id = int(guild.id)
        caller_uid = int(getattr(caller_user, "id", 0) or 0)
        m_cfg = self.client.service.store.mimic_config(guild_id)
        block_pii = bool(m_cfg.get("mod_pii", True))
        mod_nsfw = bool(m_cfg.get("mod_nsfw", True))
        filters = self.client.service.store.mimic_filters(guild_id)
        svc_cfg = self.client.service.config

        async def _check_media_safe(raw_b: bytes) -> tuple[bool, str]:
            if not mod_nsfw:
                return True, ""
            return await moderate_mimic_media_bytes(
                raw_b,
                openai_key=getattr(svc_cfg, "openai_key", "") or "",
                sightengine_user=getattr(svc_cfg, "sightengine_user", "") or "",
                sightengine_secret=getattr(svc_cfg, "sightengine_secret", "") or "",
            )

        raw_json, _ = await self.generate_reply_text(
            guild_id=guild_id,
            channel=channel,
            caller_uid=caller_uid,
            topic=topic,
            mode="meme_json",
            mention_users=False,
        )
        top_txt, bottom_txt = "", ""
        try:
            m_obj = re.search(r"\{[\s\S]*\}", raw_json)
            data = json.loads(m_obj.group(0) if m_obj else raw_json)
            top_txt = sanitize_output(
                str(data.get("top") or ""), mention_users=False, blocked_words=filters, block_pii=block_pii
            )
            bottom_txt = sanitize_output(
                str(data.get("bottom") or ""), mention_users=False, blocked_words=filters, block_pii=block_pii
            )
        except Exception:
            parts = [p.strip() for p in raw_json.splitlines() if p.strip()]
            top_txt = sanitize_output(
                parts[0] if parts else "cuando el server",
                mention_users=False,
                blocked_words=filters,
                block_pii=block_pii,
            )
            bottom_txt = sanitize_output(
                parts[1] if len(parts) > 1 else "",
                mention_users=False,
                blocked_words=filters,
                block_pii=block_pii,
            )

        if not top_txt:
            top_txt = "cuando entras al server"

        # Resuelve imagen base: adjunto > última imagen/GIF seguro del canal > avatar de un miembro aprendido / llamante
        img_bytes: bytes | None = None
        quote_author = str(getattr(caller_user, "display_name", None) or getattr(caller_user, "name", "usuario"))

        if attachment is not None:
            try:
                cand_bytes = await attachment.read()
                ok_img, reason_img = await _check_media_safe(cand_bytes)
                if not ok_img:
                    raise MimicModBlocked(f"Imagen/GIF bloqueado por `/mimic mod` ({reason_img}).")
                img_bytes = cand_bytes
            except MimicModBlocked:
                raise
            except Exception:
                img_bytes = None

        if img_bytes is None and style != "quote":
            # Busca última imagen o GIF seguro reciente en el canal (ignorando embeds del propio bot)
            hist_fn = getattr(channel, "history", None)
            if callable(hist_fn):
                try:
                    async for m in hist_fn(limit=15):
                        if getattr(getattr(m, "author", None), "id", None) == getattr(self.client.user, "id", None):
                            continue
                        for att in getattr(m, "attachments", ()) or ():
                            ct = str(getattr(att, "content_type", "") or "").lower()
                            if ct.startswith("image/"):
                                cand_bytes = await att.read()
                                ok_img, _ = await _check_media_safe(cand_bytes)
                                if not ok_img:
                                    continue
                                # Si era GIF animado, extrae el primer frame limpio para el meme
                                if "gif" in ct:
                                    with Image.open(io.BytesIO(cand_bytes)) as gim:
                                        buf = io.BytesIO()
                                        ImageOps.exif_transpose(gim).convert("RGB").save(buf, format="PNG")
                                        img_bytes = buf.getvalue()
                                else:
                                    img_bytes = cand_bytes
                                break
                        if img_bytes:
                            break
                except Exception:
                    pass

        if img_bytes is None:
            target_member = caller_user
            corpus = self.client.service.store.mimic_messages(guild_id, limit=80)
            if corpus and callable(getattr(guild, "get_member", None)):
                cand_ids = list({int(r["user_id"]) for r in corpus if r.get("user_id")})
                random.shuffle(cand_ids)
                for cid in cand_ids[:8]:
                    mem = guild.get_member(cid)
                    if mem is not None and not getattr(mem, "bot", False):
                        target_member = mem
                        break
            quote_author = str(
                getattr(target_member, "display_name", None) or getattr(target_member, "name", "miembro")
            )
            avatar_asset = getattr(target_member, "display_avatar", None)
            if avatar_asset is not None:
                try:
                    img_bytes = await avatar_asset.with_format("png").with_size(512).read()
                except Exception:
                    img_bytes = None

        if not img_bytes:
            # Lienzo neutro de respaldo si no hay avatar accesible
            buf = io.BytesIO()
            Image.new("RGB", (512, 512), (24, 24, 28)).save(buf, format="PNG")
            img_bytes = buf.getvalue()

        st = str(style or "auto").strip().lower()
        if st == "auto":
            st = random.choices(_AUTO_MEME_STYLES, weights=_AUTO_MEME_WEIGHTS, k=1)[0]
        if st == "demotivator":
            png = await asyncio.to_thread(render_demotivator_png, img_bytes, top_txt, bottom_txt)
            return png, "mimic_demotivator.png"
        if st == "quote":
            full_q = f"{top_txt}. {bottom_txt}".strip(". ") if bottom_txt else top_txt
            png = await asyncio.to_thread(render_quote_png, img_bytes, full_q, quote_author)
            return png, "mimic_quote.png"
        if st == "caption":
            full_c = f"{top_txt} {bottom_txt}".strip() if bottom_txt else top_txt
            media = media_fx.MediaData(data=img_bytes, filename="input.png", kind="image")
            res = await media_fx.fx_caption(media, full_c[:180])
            ext = res.ext.lstrip(".") or "png"
            return res.data, f"mimic_caption.{ext}"
        # Default: impact
        media = media_fx.MediaData(data=img_bytes, filename="input.png", kind="image")
        res = await media_fx.fx_meme(media, top_txt[:100], (bottom_txt or "")[:100])
        ext = res.ext.lstrip(".") or "png"
        return res.data, f"mimic_impact.{ext}"

    async def handle_guild_message(self, message: discord.Message) -> None:
        """Ingiere mensajes en canales autorizados (NUNCA DMs) y dispara `autogen` al llegar al intervalo."""
        guild = getattr(message, "guild", None)
        if guild is None:
            return
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return

        guild_id = int(guild.id)
        channel = getattr(message, "channel", None)
        channel_id = int(getattr(channel, "id", 0) or 0)
        if not channel_id:
            return

        store = self.client.service.store
        allowed_channels = store.mimic_channels(guild_id)
        if not allowed_channels or channel_id not in allowed_channels:
            return

        # Aprende el mensaje (limpio, sin pings masivos, PII ni palabras filtradas)
        cfg = store.mimic_config(guild_id)
        filters = store.mimic_filters(guild_id)
        clean_msg = sanitize_for_storage(
            getattr(message, "content", "") or "",
            blocked_words=filters,
            block_pii=bool(cfg.get("mod_pii", True)),
        )
        if clean_msg:
            author_name = str(getattr(author, "display_name", None) or getattr(author, "name", "user"))
            store.mimic_add_message(
                guild_id,
                channel_id,
                int(author.id),
                author_name,
                clean_msg,
                max_keep=MAX_LEARNED_MESSAGES,
            )

        # Aprende en segundo plano enlaces GIF válidos (.gif, Tenor, Giphy) tras moderación interna
        raw_content = getattr(message, "content", "") or ""
        msg_atts = getattr(message, "attachments", None)
        if extract_gif_urls(raw_content, attachments=msg_atts):
            try:
                asyncio.create_task(
                    self.learn_gif_urls_from_message(
                        guild_id=guild_id,
                        author_id=int(author.id),
                        content=raw_content,
                        attachments=msg_atts,
                    )
                )
            except RuntimeError:
                pass

        if not cfg["autogen"]:
            return

        # Respeta el límite diario de seguridad por servidor según rango del servidor
        g_tier = store.guild_tier(guild_id)
        eff_g_tier = {"pro": "basic", "max": "premium"}.get(g_tier, "freemium")
        daily_cap = self.client.service.config.mimic_daily_cap_for(tier=eff_g_tier)
        if store.mimic_today_count(guild_id, kind="auto") >= daily_cap:
            return

        cnt = self._msg_counts.get(channel_id, 0) + 1
        target = self._next_target.get(channel_id)
        if target is None:
            target = self._pick_target(cfg["interval_msgs"], cfg["random_interval"])
            self._next_target[channel_id] = target
        self._msg_counts[channel_id] = cnt
        if cnt < target:
            return

        now = time.monotonic()
        if (now - self._last_auto_ts.get(channel_id, 0.0)) < AUTO_COOLDOWN_SECONDS:
            return

        lock = self._lock_for(channel_id)
        if lock.locked():
            return

        async with lock:
            self._msg_counts[channel_id] = 0
            self._next_target[channel_id] = self._pick_target(cfg["interval_msgs"], cfg["random_interval"])
            self._last_auto_ts[channel_id] = time.monotonic()

            try:
                meme_pct = int(cfg.get("meme_chance", 10)) if cfg["auto_memes"] else 0
                roll = random.random() * 100.0
                wh_url = str(cfg.get("webhook_url") or "")

                # 1) 5% fijo (hardcodeado): enlace GIF random aprendido y moderado del servidor
                if roll < RANDOM_GIF_CHANCE_PCT and hasattr(store, "mimic_gifs"):
                    safe_gifs = [
                        g for g in store.mimic_gifs(guild_id, limit=MAX_LEARNED_GIFS)
                        if not _matches_blacklist(g, filters)
                    ]
                    if safe_gifs:
                        picked_gif = random.choice(safe_gifs)
                        sent = await self.send_via_webhook_or_fallback(
                            guild_id=guild_id,
                            webhook_url=wh_url,
                            target_channel_id=channel_id,
                            content=picked_gif,
                            allowed_mentions=NO_MENTIONS,
                        )
                        if sent is None:
                            sent = await channel.send(picked_gif, allowed_mentions=NO_MENTIONS)
                            self.remember_bot_message(guild_id, sent)
                        store.mimic_record_event(guild_id, kind="auto")
                        return

                # 2) 5% fijo (hardcodeado): palabra o frase corta random aprendida (sin IA)
                if RANDOM_GIF_CHANCE_PCT <= roll < (RANDOM_GIF_CHANCE_PCT + RANDOM_WORD_CHANCE_PCT):
                    corpus = store.mimic_messages(guild_id, limit=MAX_LEARNED_MESSAGES)
                    rand_txt = pick_random_learned_snippet(
                        corpus,
                        blocked_words=filters,
                        block_pii=bool(cfg.get("mod_pii", True)),
                    )
                    if rand_txt:
                        sent = await self.send_via_webhook_or_fallback(
                            guild_id=guild_id,
                            webhook_url=wh_url,
                            target_channel_id=channel_id,
                            content=rand_txt,
                            allowed_mentions=NO_MENTIONS,
                        )
                        if sent is None:
                            sent = await channel.send(rand_txt, allowed_mentions=NO_MENTIONS)
                            self.remember_bot_message(guild_id, sent)
                        store.mimic_record_event(guild_id, kind="auto")
                        return

                # 3) Probabilidad configurable de meme visual
                meme_start = RANDOM_GIF_CHANCE_PCT + RANDOM_WORD_CHANCE_PCT
                use_meme = meme_pct > 0 and meme_start <= roll < (meme_start + meme_pct)
                if use_meme:
                    style = random.choices(_AUTO_MEME_STYLES, weights=_AUTO_MEME_WEIGHTS, k=1)[0]
                    img_bytes, fname = await self.generate_meme_bytes(
                        guild=guild,
                        channel=channel,
                        caller_user=author,
                        style=style,
                    )
                    sent = await self.send_via_webhook_or_fallback(
                        guild_id=guild_id,
                        webhook_url=wh_url,
                        target_channel_id=channel_id,
                        file_bytes=img_bytes,
                        filename=fname,
                        allowed_mentions=NO_MENTIONS,
                    )
                    if sent is None:
                        f = discord.File(io.BytesIO(img_bytes), filename=fname)
                        try:
                            sent = await channel.send(file=f, allowed_mentions=NO_MENTIONS)
                            self.remember_bot_message(guild_id, sent)
                        finally:
                            f.close()
                else:
                    reply_txt, _ = await self.generate_reply_text(
                        guild_id=guild_id,
                        channel=channel,
                        caller_uid=int(author.id),
                        mode="reply",
                        mention_users=bool(cfg["mention_users"]),
                    )
                    if not reply_txt:
                        return
                    am = safe_allowed_mentions(bool(cfg["mention_users"]))
                    sent = await self.send_via_webhook_or_fallback(
                        guild_id=guild_id,
                        webhook_url=wh_url,
                        target_channel_id=channel_id,
                        content=reply_txt,
                        allowed_mentions=am,
                    )
                    if sent is None:
                        sent = await channel.send(reply_txt, allowed_mentions=am)
                        self.remember_bot_message(guild_id, sent)
                store.mimic_record_event(guild_id, kind="auto")
            except Exception:
                log.debug("mimic_autogen_failed guild=%s channel=%s", guild_id, channel_id, exc_info=True)

    async def handle_reply_to_mimic(
        self,
        message: discord.Message,
        parent: discord.Message | None = None,
    ) -> None:
        """Responde en modo mimic cuando un usuario responde a un mensaje enviado previamente por mimic."""
        guild = getattr(message, "guild", None)
        if guild is None:
            return
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return
        channel = getattr(message, "channel", None)
        if channel is None:
            return

        guild_id = int(guild.id)
        uid = int(author.id)
        now = time.monotonic()
        if (now - self._last_reply_ts.get(uid, 0.0)) < 4.0:
            return
        self._last_reply_ts[uid] = now

        store = self.client.service.store
        cfg = store.mimic_config(guild_id)
        filters = store.mimic_filters(guild_id)

        # Si el canal es de lectura autorizada, también aprende el mensaje del usuario
        ch_id = int(getattr(channel, "id", 0) or 0)
        if ch_id and ch_id in store.mimic_channels(guild_id):
            clean_in = sanitize_for_storage(
                getattr(message, "content", "") or "",
                blocked_words=filters,
                block_pii=bool(cfg.get("mod_pii", True)),
            )
            if clean_in:
                au_name = str(getattr(author, "display_name", None) or getattr(author, "name", "user"))
                store.mimic_add_message(
                    guild_id, ch_id, uid, au_name, clean_in, max_keep=MAX_LEARNED_MESSAGES
                )

        parent_txt = str(getattr(parent, "content", "") or "").strip()[:180]
        user_txt = sanitize_for_storage(
            getattr(message, "content", "") or "",
            blocked_words=filters,
            block_pii=bool(cfg.get("mod_pii", True)),
        )
        au_name = str(getattr(author, "display_name", None) or getattr(author, "name", "user"))
        topic_parts = []
        if parent_txt:
            topic_parts.append(f"Tu mensaje anterior fue: «{parent_txt}».")
        if user_txt:
            topic_parts.append(f"{au_name} te acaba de responder directamente: «{user_txt}». Contéstale en el mismo rollo.")
        topic_hint = " ".join(topic_parts)

        try:
            async with channel.typing():
                txt, _ = await self.generate_reply_text(
                    guild_id=guild_id,
                    channel=channel,
                    caller_uid=uid,
                    topic=topic_hint,
                    mode="reply",
                    mention_users=bool(cfg["mention_users"]),
                )
            if not txt:
                return
            am = safe_allowed_mentions(bool(cfg["mention_users"]))
            wh_url = str(cfg.get("webhook_url") or "")
            sent = await self.send_via_webhook_or_fallback(
                guild_id=guild_id,
                webhook_url=wh_url,
                target_channel_id=ch_id,
                content=txt,
                allowed_mentions=am,
            )
            if sent is None:
                sent = await message.reply(
                    txt,
                    allowed_mentions=am,
                    mention_author=False,
                )
                self.remember_bot_message(guild_id, sent)
            store.mimic_record_event(guild_id, kind="reply")
        except Exception:
            log.debug("mimic_reply_failed guild=%s channel=%s", guild_id, ch_id, exc_info=True)


def _format_daily_auto_line(client: Any, guild_id: int) -> str:
    store = client.service.store
    g_tier = store.guild_tier(guild_id)
    eff_g_tier = {"pro": "basic", "max": "premium"}.get(g_tier, "freemium")
    daily_cap = client.service.config.mimic_daily_cap_for(tier=eff_g_tier)
    today_auto = store.mimic_today_count(guild_id, kind="auto")
    if today_auto >= daily_cap:
        next_utc = ((int(time.time()) // 86400) + 1) * 86400
        return f"**Autogen hoy:** `{today_auto} / {daily_cap}` ⚠️ *(tope diario alcanzado · reinicia <t:{next_utc}:R>)*"
    return f"**Autogen hoy:** `{today_auto} / {daily_cap}`"


def _is_guild_admin(interaction: discord.Interaction, config: Any) -> bool:
    uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
    if config.is_admin(uid):
        return True
    perms = getattr(interaction.user, "guild_permissions", None)
    return bool(getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False))


def register_mimic_commands(client: Any) -> MimicManager:
    """Registra el grupo `/mimic` (GenAI inteligente con contexto y memes) en `client.tree`."""
    manager = getattr(client, "mimic", None)
    if manager is None:
        manager = MimicManager(client)
        client.mimic = manager

    mimic_group = app_commands.Group(
        name="mimic",
        description="IA estilo GenAI inteligente: aprende del servidor, responde con contexto y crea memes.",
        guild_only=True,
    )

    @mimic_group.command(
        name="config",
        description="[Admin] Configura autogen, intervalo, menciones, probabilidad de memes y webhook.",
    )
    @app_commands.describe(
        autogen="Activar o desactivar respuestas automáticas en los canales de lectura (defecto: desactivado)",
        intervalo="Cada cuántos mensajes responde automáticamente (5 a 200)",
        intervalo_aleatorio="Añade variación natural (±40%) al intervalo para que sea impredecible",
        mencionar_usuarios="Permitir mencionar usuarios reales del chat (nunca @everyone/@here ni roles)",
        memes_auto="Activar memes automáticos (Impact, Caption, Demotivator, Cita) durante autogen",
        prob_meme="Probabilidad de meme por respuesta automática (0 a 50%, defecto 10% · texto siempre es mayoría)",
        webhook="URL de webhook de Discord (crea una con /webhook create; escribe 'off' para volver al bot)",
    )
    async def mimic_config_cmd(
        interaction: discord.Interaction,
        autogen: bool | None = None,
        intervalo: app_commands.Range[int, 5, 200] | None = None,
        intervalo_aleatorio: bool | None = None,
        mencionar_usuarios: bool | None = None,
        memes_auto: bool | None = None,
        prob_meme: app_commands.Range[int, 0, 50] | None = None,
        webhook: str | None = None,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if not _is_guild_admin(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para configurar `/mimic`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        wh_clean: str | None = None
        if webhook is not None:
            raw_wh = webhook.strip()
            if raw_wh.lower() in ("", "off", "none", "quitar", "borrar", "0", "false"):
                wh_clean = ""
            else:
                parsed_wh = globals()["webhook"].parse_discord_webhook_url(raw_wh)
                if not parsed_wh:
                    await interaction.response.send_message(
                        "Enlace de webhook inválido. Debe ser una URL oficial de Discord (`https://discord.com/api/webhooks/ID/TOKEN`).\n"
                        "Puedes crear una al instante con `/webhook create`.",
                        ephemeral=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                    return
                wh_clean = parsed_wh[2]
        cfg = client.service.store.mimic_set_config(
            int(gid),
            autogen=autogen,
            interval_msgs=int(intervalo) if intervalo is not None else None,
            random_interval=intervalo_aleatorio,
            mention_users=mencionar_usuarios,
            auto_memes=memes_auto,
            meme_chance=int(prob_meme) if prob_meme is not None else None,
            webhook_url=wh_clean,
        )
        # Reinicia los objetivos de intervalo en memoria para aplicar al instante
        for ch_id in client.service.store.mimic_channels(int(gid)):
            manager._next_target[ch_id] = manager._pick_target(cfg["interval_msgs"], cfg["random_interval"])
        channels = client.service.store.mimic_channels(int(gid))
        hint = ""
        if cfg["autogen"] and not channels:
            hint = "\n⚠️ Añade al menos un canal de lectura con `/mimic canal agregar` para que empiece a aprender y responder."
        memes_lbl = f"SÍ ({cfg['meme_chance']}% meme / {100 - cfg['meme_chance']}% texto)" if cfg["auto_memes"] else "NO (0%)"
        wh_lbl = globals()["webhook"].mask_webhook_url(cfg.get("webhook_url", "")) if cfg.get("webhook_url") else "Bot normal (Null)"
        desc = (
            f"**Autogen:** `{'ACTIVO' if cfg['autogen'] else 'DESACTIVADO'}`\n"
            f"**Intervalo:** cada `{cfg['interval_msgs']}` mensajes "
            f"(`{'aleatorio ±40%' if cfg['random_interval'] else 'fijo'}`)\n"
            f"**Mencionar usuarios:** `{'SÍ' if cfg['mention_users'] else 'NO'}` *(roles/@everyone/@here siempre bloqueados)*\n"
            f"**Memes automáticos:** `{memes_lbl}`\n"
            f"**Webhook:** {wh_lbl}{hint}"
        )
        await interaction.response.send_message(
            embed=card("Configuración de /mimic actualizada", desc, color=ACCENT),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    async def _backfill_channel(guild_id: int, target_ch: Any) -> int:
        store = client.service.store
        ch_id = int(getattr(target_ch, "id", 0) or 0)
        if not ch_id:
            return 0
        learned_now = 0
        filters = store.mimic_filters(guild_id)
        hist_fn = getattr(target_ch, "history", None)
        if callable(hist_fn):
            try:
                batch: list[tuple[int, str, str]] = []
                async for m in hist_fn(limit=BACKFILL_MESSAGES_ON_ADD):
                    au = getattr(m, "author", None)
                    if au is None or getattr(au, "bot", False):
                        continue
                    c_txt = sanitize_for_storage(getattr(m, "content", "") or "", blocked_words=filters)
                    if not c_txt:
                        continue
                    au_name = str(getattr(au, "display_name", None) or getattr(au, "name", "user"))
                    batch.append((int(au.id), au_name, c_txt))
                batch.reverse()
                for au_id, au_name, c_txt in batch:
                    store.mimic_add_message(
                        guild_id, ch_id, au_id, au_name, c_txt, max_keep=MAX_LEARNED_MESSAGES
                    )
                    learned_now += 1
            except Exception:
                log.debug("mimic_backfill_error channel=%s", ch_id, exc_info=True)
        return learned_now

    def _build_channels_embed(guild_id: int, max_ch: int, note: str = "") -> discord.Embed:
        store = client.service.store
        channels = store.mimic_channels(guild_id)
        ch_whs = store.mimic_channel_webhooks(guild_id) if hasattr(store, "mimic_channel_webhooks") else {}
        lines = []
        for cid in channels:
            tag = "webhook propia" if cid in ch_whs else "bot/webhook global"
            lines.append(f"• <#{cid}> — `{tag}`")
        body = "\n".join(lines) if lines else "Ninguno configurado."
        extra = f"\n\n{note}" if note else ""
        return card(
            "Canales de lectura (/mimic)",
            (
                f"**Activos ({len(channels)} / {max_ch}):**\n{body}\n\n"
                f"**Mensajes aprendidos:** `{store.mimic_message_count(guild_id)}` / `{MAX_LEARNED_MESSAGES}`\n"
                "Usa el menú desplegable inferior para activar o quitar varios canales a la vez.\n"
                "*(Si usas una webhook global, solo envía al canal donde fue creada; en los demás canales responde el bot normal o puedes asignar una webhook por canal con `/mimic canal agregar canal:#canal webhook:<url>`.)*"
                f"{extra}"
            ),
            color=ACCENT,
        )

    class MimicChannelsView(discord.ui.View):
        def __init__(self, guild: Any, owner_id: int, max_ch: int) -> None:
            super().__init__(timeout=180.0)
            self.guild = guild
            self.owner_id = int(owner_id)
            self.max_ch = max(1, min(25, int(max_ch)))
            current_ids = manager.prune_deleted_channels(guild)
            ch_defaults = [discord.Object(id=cid) for cid in current_ids[: self.max_ch]]
            sel = discord.ui.ChannelSelect(
                channel_types=[discord.ChannelType.text],
                placeholder=f"Selecciona hasta {self.max_ch} canal(es) para /mimic…",
                min_values=0,
                max_values=self.max_ch,
                default_values=ch_defaults,
            )
            sel.callback = self._on_select
            self.add_item(sel)

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if int(interaction.user.id) != self.owner_id:
                await interaction.response.send_message(
                    "Solo quien abrió este panel puede cambiar los canales.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return False
            return True

        async def _on_select(self, interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            gid = int(self.guild.id)
            store = client.service.store
            selected_ids = [int(v.id) for v in (interaction.data.get("values") and [] or [])]
            # discord.py ya puebla self.children[0].values con canales/AppCommandChannel
            sel_item = self.children[0]
            if hasattr(sel_item, "values"):
                selected_ids = [int(getattr(c, "id", c)) for c in sel_item.values][: self.max_ch]
            old_ids = set(store.mimic_channels(gid))
            new_ids = set(selected_ids)
            removed = old_ids - new_ids
            added = new_ids - old_ids

            for cid in removed:
                store.mimic_remove_channel(gid, cid)
                manager._msg_counts.pop(cid, None)
                manager._next_target.pop(cid, None)

            learned_total = 0
            for cid in added:
                store.mimic_add_channel(gid, cid)
                ch_obj = self.guild.get_channel(cid) if hasattr(self.guild, "get_channel") else None
                if ch_obj is not None:
                    learned_total += await _backfill_channel(gid, ch_obj)

            note_parts = []
            if added:
                note_parts.append(f"+{len(added)} canal(es) añadido(s) ({learned_total} mensajes aprendidos)")
            if removed:
                note_parts.append(f"-{len(removed)} canal(es) quitado(s)")
            note = " · ".join(note_parts) if note_parts else "Sin cambios."
            emb = _build_channels_embed(gid, self.max_ch, note=note)
            await interaction.edit_original_response(embed=emb, view=self, allowed_mentions=NO_MENTIONS)

    @mimic_group.command(
        name="canal",
        description="[Admin] Elige qué canales puede leer Null (1 en Free, 3 en Basic/Pro, 5 en Premium/Max).",
    )
    @app_commands.describe(
        accion="Abrir panel multi-canal, agregar, quitar o ver la lista",
        canal="Canal de texto (si lo omites, usa el canal actual)",
        webhook="Opcional: URL de webhook específica para este canal (o 'off' para quitarla)",
    )
    async def mimic_canal_cmd(
        interaction: discord.Interaction,
        accion: Literal["panel", "agregar", "quitar", "lista"] = "panel",
        canal: discord.TextChannel | None = None,
        webhook: str | None = None,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if accion != "lista" and not _is_guild_admin(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para gestionar canales de `/mimic`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        store = client.service.store
        uid = int(interaction.user.id)
        eff_tier = (
            client.service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(client.service, "effective_tier")
            else "freemium"
        )
        max_ch = client.service.config.mimic_channels_limit_for(tier=eff_tier)
        if client.service.config.is_admin(uid):
            max_ch = max(max_ch, 10)
        ix_guild = getattr(interaction, "guild", None)
        channels = (
            manager.prune_deleted_channels(ix_guild)
            if ix_guild is not None
            else store.mimic_channels(int(gid))
        )

        if accion == "panel" and interaction.guild is not None:
            view = MimicChannelsView(interaction.guild, uid, max_ch)
            emb = _build_channels_embed(int(gid), max_ch)
            await interaction.response.send_message(
                embed=emb,
                view=view,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        if accion == "lista":
            emb = _build_channels_embed(int(gid), max_ch)
            await interaction.response.send_message(
                embed=emb,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        target_ch = canal or getattr(interaction, "channel", None)
        ch_id = int(getattr(target_ch, "id", 0) or 0)
        if not ch_id:
            await interaction.response.send_message("No pude identificar el canal.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return

        if accion == "quitar":
            channels = store.mimic_remove_channel(int(gid), ch_id)
            manager._msg_counts.pop(ch_id, None)
            manager._next_target.pop(ch_id, None)
            await interaction.response.send_message(
                f"Canal <#{ch_id}> quitado de `/mimic` ({len(channels)} / {max_ch} activos).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        # accion == "agregar"
        wh_clean: str | None = None
        if webhook is not None:
            raw_wh = webhook.strip()
            if raw_wh.lower() in ("", "off", "none", "quitar", "borrar", "0", "false"):
                wh_clean = ""
            else:
                parsed_wh = globals()["webhook"].parse_discord_webhook_url(raw_wh)
                if not parsed_wh:
                    await interaction.response.send_message(
                        "Enlace de webhook inválido. Usa una URL oficial de Discord o créala con `/webhook create`.",
                        ephemeral=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                    return
                wh_clean = parsed_wh[2]

        if ch_id not in channels and len(channels) >= max_ch:
            await interaction.response.send_message(
                f"Límite de canales de lectura alcanzado para tu rango (`{len(channels)} / {max_ch}`).\n"
                "En `[FREEMIUM]` puedes configurar **1 canal**; en `[BASIC]` / `[PRO]` hasta **3 canales** "
                "(y hasta **5** en `[PREMIUM]` / `[MAX]`). Quita uno con `/mimic canal quitar` o usa `/mimic canal panel`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        already_added = ch_id in channels
        channels = store.mimic_add_channel(int(gid), ch_id, webhook_url=wh_clean)

        # Backfill inicial solo cuando el canal es nuevo
        learned_now = 0 if already_added else await _backfill_channel(int(gid), target_ch)
        wh_line = ""
        if wh_clean is not None:
            wh_line = (
                f"\n**Webhook del canal:** `{globals()['webhook'].mask_webhook_url(wh_clean)}`"
                if wh_clean
                else "\n**Webhook del canal:** desactivada (responderá el bot normal)."
            )

        await interaction.edit_original_response(
            content=(
                f"Canal <#{ch_id}> {'actualizado' if already_added else 'añadido'} en `/mimic` (**{len(channels)} / {max_ch}** activos).{wh_line}\n"
                f"Aprendidos **{learned_now}** mensajes recientes del historial (total servidor: `{store.mimic_message_count(int(gid))}`).\n"
                "Activa respuestas automáticas con `/mimic config autogen:True` o pruébalo ya con `/mimic hablar` o `/mimic meme`."
            ),
            allowed_mentions=NO_MENTIONS,
        )

    @mimic_group.command(
        name="estado",
        description="Muestra la configuración de /mimic, canales activos y mensajes aprendidos del servidor.",
    )
    async def mimic_estado_cmd(interaction: discord.Interaction) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        store = client.service.store
        cfg = store.mimic_config(int(gid))
        ix_guild = getattr(interaction, "guild", None)
        channels = (
            manager.prune_deleted_channels(ix_guild)
            if ix_guild is not None
            else store.mimic_channels(int(gid))
        )
        uid = int(interaction.user.id)
        eff_tier = (
            client.service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(client.service, "effective_tier")
            else "freemium"
        )
        max_ch = client.service.config.mimic_channels_limit_for(tier=eff_tier)
        filters = store.mimic_filters(int(gid))
        ch_str = ", ".join(f"<#{c}>" for c in channels) if channels else "Ninguno (usa `/mimic canal agregar`)"
        memes_lbl = f"SÍ ({cfg['meme_chance']}%)" if cfg["auto_memes"] else "NO (0%)"
        wh_lbl = webhook.mask_webhook_url(cfg.get("webhook_url", "")) if cfg.get("webhook_url") else "Bot normal (Null)"
        mod_lbl = (
            f"PII (tel/email): `{'ON' if cfg.get('mod_pii', True) else 'OFF'}` · "
            f"Anti-porno/gore: `{'ON' if cfg.get('mod_nsfw', True) else 'OFF'}`"
        )
        daily_line = _format_daily_auto_line(client, int(gid))
        desc = (
            f"**Autogen:** `{'ACTIVO' if cfg['autogen'] else 'DESACTIVADO'}`\n"
            f"{daily_line}\n"
            f"**Intervalo:** cada `{cfg['interval_msgs']}` mensajes (`{'aleatorio ±40%' if cfg['random_interval'] else 'fijo'}`)\n"
            f"**Mencionar usuarios:** `{'SÍ' if cfg['mention_users'] else 'NO'}` *(roles/@everyone/@here bloqueados)*\n"
            f"**Memes automáticos:** `{memes_lbl}`\n"
            f"**Moderación (`/mimic mod`):** {mod_lbl}\n"
            f"**Webhook:** {wh_lbl}\n"
            f"**Canales ({len(channels)}/{max_ch}):** {ch_str}\n"
            f"**Memoria aprendida:** `{store.mimic_message_count(int(gid))}` / `{MAX_LEARNED_MESSAGES}` mensajes\n"
            f"**Filtros bloqueados:** `{len(filters)}`"
        )
        await interaction.response.send_message(
            embed=card("Estado de /mimic (GenAI inteligente)", desc, color=ACCENT),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @mimic_group.command(
        name="hablar",
        description="Genera un mensaje coherente con el chat actual usando el estilo aprendido del servidor.",
    )
    @app_commands.describe(tema="Tema opcional sobre el que opinar (si se omite, sigue la conversación actual)")
    async def mimic_hablar_cmd(interaction: discord.Interaction, tema: str | None = None) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        uid = int(interaction.user.id)
        now = time.monotonic()
        if (now - manager._last_manual_ts.get(uid, 0.0)) < MANUAL_COOLDOWN_SECONDS:
            await interaction.response.send_message(
                "Espera unos segundos antes de volver a usar `/mimic`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        store = client.service.store
        if not store.mimic_channels(int(gid)) and store.mimic_message_count(int(gid)) == 0:
            await interaction.response.send_message(
                "`/mimic` está desactivado en este servidor. Un administrador debe añadir al menos un canal con `/mimic canal agregar`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        manager._last_manual_ts[uid] = now
        await interaction.response.defer(thinking=True)
        cfg = store.mimic_config(int(gid))
        try:
            txt, _ = await manager.generate_reply_text(
                guild_id=int(gid),
                channel=interaction.channel,
                caller_uid=uid,
                topic=tema or "",
                mode="reply",
                mention_users=bool(cfg["mention_users"]),
            )
        except Exception:
            log.exception("mimic_hablar_failed guild=%s", gid)
            await interaction.edit_original_response(
                content="No pude generar el mensaje ahora mismo. Inténtalo de nuevo.",
                allowed_mentions=NO_MENTIONS,
            )
            return
        if not txt:
            await interaction.edit_original_response(
                content="No pude generar una respuesta limpia ahora mismo. Inténtalo de nuevo.",
                allowed_mentions=NO_MENTIONS,
            )
            return
        store.mimic_record_event(int(gid), kind="manual")
        am = safe_allowed_mentions(bool(cfg["mention_users"]))
        wh_sent = await manager.send_via_webhook_or_fallback(
            guild_id=int(gid),
            webhook_url=str(cfg.get("webhook_url") or ""),
            target_channel_id=int(getattr(interaction.channel, "id", 0) or 0),
            content=txt,
            allowed_mentions=am,
        )
        if wh_sent is not None:
            try:
                await interaction.delete_original_response()
            except Exception:
                await interaction.edit_original_response(content="Enviado por webhook.", allowed_mentions=NO_MENTIONS)
        else:
            sent = await interaction.edit_original_response(
                content=txt,
                allowed_mentions=am,
            )
            manager.remember_bot_message(int(gid), sent)

    @mimic_group.command(
        name="meme",
        description="Genera un meme (Impact, Caption, Demotivator o Cita) con el lore y contexto del servidor.",
    )
    @app_commands.describe(
        estilo="Formato visual del meme",
        tema="Tema opcional (si lo omites, usa la conversación actual del canal)",
        imagen="Imagen opcional (si la omites, usa la última foto del chat o un avatar del server)",
    )
    async def mimic_meme_cmd(
        interaction: discord.Interaction,
        estilo: Literal["auto", "impact", "caption", "demotivator", "quote"] = "auto",
        tema: str | None = None,
        imagen: discord.Attachment | None = None,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid or interaction.guild is None:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        uid = int(interaction.user.id)
        now = time.monotonic()
        if (now - manager._last_manual_ts.get(uid, 0.0)) < MANUAL_COOLDOWN_SECONDS:
            await interaction.response.send_message(
                "Espera unos segundos antes de generar otro meme.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        store = client.service.store
        if not store.mimic_channels(int(gid)) and store.mimic_message_count(int(gid)) == 0:
            await interaction.response.send_message(
                "`/mimic` está desactivado en este servidor. Un administrador debe añadir al menos un canal con `/mimic canal agregar`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        manager._last_manual_ts[uid] = now
        await interaction.response.defer(thinking=True)
        try:
            img_bytes, fname = await manager.generate_meme_bytes(
                guild=interaction.guild,
                channel=interaction.channel,
                caller_user=interaction.user,
                style=estilo,
                topic=tema or "",
                attachment=imagen,
            )
        except MimicModBlocked as exc:
            await interaction.edit_original_response(
                content=str(exc),
                allowed_mentions=NO_MENTIONS,
            )
            return
        except Exception:
            log.exception("mimic_meme_failed guild=%s", gid)
            await interaction.edit_original_response(
                content="No pude renderizar el meme ahora mismo. Inténtalo de nuevo.",
                allowed_mentions=NO_MENTIONS,
            )
            return
        store.mimic_record_event(int(gid), kind="meme")
        cfg_m = store.mimic_config(int(gid))
        wh_sent = await manager.send_via_webhook_or_fallback(
            guild_id=int(gid),
            webhook_url=str(cfg_m.get("webhook_url") or ""),
            target_channel_id=int(getattr(interaction.channel, "id", 0) or 0),
            file_bytes=img_bytes,
            filename=fname,
            allowed_mentions=NO_MENTIONS,
        )
        if wh_sent is not None:
            try:
                await interaction.delete_original_response()
            except Exception:
                await interaction.edit_original_response(content="Meme enviado por webhook.", allowed_mentions=NO_MENTIONS)
        else:
            f = discord.File(io.BytesIO(img_bytes), filename=fname)
            try:
                sent = await interaction.edit_original_response(
                    content=None,
                    attachments=[f],
                    allowed_mentions=NO_MENTIONS,
                )
                manager.remember_bot_message(int(gid), sent)
            finally:
                f.close()

    @mimic_group.command(
        name="dialogo",
        description="Genera un mini-diálogo cómico entre miembros del servidor sobre el tema actual.",
    )
    @app_commands.describe(tema="Tema opcional para el diálogo")
    async def mimic_dialogo_cmd(interaction: discord.Interaction, tema: str | None = None) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        uid = int(interaction.user.id)
        now = time.monotonic()
        if (now - manager._last_manual_ts.get(uid, 0.0)) < MANUAL_COOLDOWN_SECONDS:
            await interaction.response.send_message(
                "Espera unos segundos antes de volver a usar `/mimic`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        store = client.service.store
        if not store.mimic_channels(int(gid)) and store.mimic_message_count(int(gid)) == 0:
            await interaction.response.send_message(
                "`/mimic` está desactivado en este servidor. Un administrador debe añadir al menos un canal con `/mimic canal agregar`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        manager._last_manual_ts[uid] = now
        await interaction.response.defer(thinking=True)
        try:
            txt, _ = await manager.generate_reply_text(
                guild_id=int(gid),
                channel=interaction.channel,
                caller_uid=uid,
                topic=tema or "",
                mode="dialog",
                mention_users=False,
            )
        except Exception:
            log.exception("mimic_dialogo_failed guild=%s", gid)
            await interaction.edit_original_response(
                content="No pude generar el diálogo ahora mismo. Inténtalo de nuevo.",
                allowed_mentions=NO_MENTIONS,
            )
            return
        if not txt:
            await interaction.edit_original_response(
                content="No pude generar un diálogo limpio ahora mismo. Inténtalo de nuevo.",
                allowed_mentions=NO_MENTIONS,
            )
            return
        store.mimic_record_event(int(gid), kind="dialog")
        cfg_d = store.mimic_config(int(gid))
        wh_sent = await manager.send_via_webhook_or_fallback(
            guild_id=int(gid),
            webhook_url=str(cfg_d.get("webhook_url") or ""),
            target_channel_id=int(getattr(interaction.channel, "id", 0) or 0),
            content=txt,
            allowed_mentions=NO_MENTIONS,
        )
        if wh_sent is not None:
            try:
                await interaction.delete_original_response()
            except Exception:
                await interaction.edit_original_response(content="Diálogo enviado por webhook.", allowed_mentions=NO_MENTIONS)
        else:
            sent = await interaction.edit_original_response(
                content=txt,
                allowed_mentions=NO_MENTIONS,
            )
            manager.remember_bot_message(int(gid), sent)

    mod_subgroup = app_commands.Group(
        name="mod",
        description="[Admin] Moderación de /mimic: datos personales, anti-NSFW/gore y blacklist de palabras/enlaces.",
        parent=mimic_group,
    )

    @mod_subgroup.command(
        name="config",
        description="[Admin] Activa o ajusta protección de teléfonos/correos e imágenes/GIFs porno o gore.",
    )
    @app_commands.describe(
        activo="Activar o desactivar toda la moderación de /mimic a la vez",
        datos_personales="Bloquear teléfonos y correos electrónicos al aprender y al responder",
        anti_nsfw="Analizar imágenes y GIFs contra porno y gore antes de publicarlos en memes",
    )
    async def mimic_mod_config_cmd(
        interaction: discord.Interaction,
        activo: bool | None = None,
        datos_personales: bool | None = None,
        anti_nsfw: bool | None = None,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if not _is_guild_admin(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para configurar `/mimic mod`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        pii_val = datos_personales if datos_personales is not None else activo
        nsfw_val = anti_nsfw if anti_nsfw is not None else activo
        cfg = (
            client.service.store.mimic_set_config(int(gid), mod_pii=pii_val, mod_nsfw=nsfw_val)
            if (pii_val is not None or nsfw_val is not None)
            else client.service.store.mimic_config(int(gid))
        )
        svc_c = client.service.config
        engines = []
        if getattr(svc_c, "sightengine_user", "") and getattr(svc_c, "sightengine_secret", ""):
            engines.append("Sightengine (nudity/gore)")
        if getattr(svc_c, "openai_key", ""):
            engines.append("OpenAI omni-moderation-latest")
        eng_str = " + ".join(engines) if engines else "Sin API de imagen configurada"
        bl_count = len(client.service.store.mimic_filters(int(gid)))
        desc = (
            f"**Datos personales (teléfonos y correos):** `{'ACTIVO' if cfg['mod_pii'] else 'DESACTIVADO'}`\n"
            f"**Anti-porno / anti-gore (imágenes y GIFs):** `{'ACTIVO' if cfg['mod_nsfw'] else 'DESACTIVADO'}`\n"
            f"**Motor visual:** {eng_str}\n"
            f"**Blacklist (palabras/enlaces):** `{bl_count}` entradas (`/mimic mod blacklist`)\n\n"
            "Cuando está activo, `/mimic` nunca guarda ni publica teléfonos/emails y revisa cada imagen o GIF antes de generar un meme."
        )
        await interaction.response.send_message(
            embed=card("Moderación de /mimic", desc, color=ACCENT),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @mod_subgroup.command(
        name="blacklist",
        description="[Admin] Bloquea palabras, frases o enlaces/dominios que /mimic nunca aprenderá ni enviará.",
    )
    @app_commands.describe(
        accion="Agregar, quitar, listar o limpiar la blacklist",
        entrada="Palabra, frase o enlace/dominio a bloquear o quitar (ej. discord.gg/xxx, ejemplo.com, palabra)",
    )
    async def mimic_mod_blacklist_cmd(
        interaction: discord.Interaction,
        accion: Literal["agregar", "quitar", "lista", "limpiar"],
        entrada: str | None = None,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if accion != "lista" and not _is_guild_admin(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para editar la blacklist de `/mimic mod`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        store = client.service.store
        if accion == "lista":
            fl = store.mimic_filters(int(gid))
            txt = "\n".join(f"• `{w}`" for w in fl) if fl else "La blacklist está vacía."
            await interaction.response.send_message(
                embed=card(f"Blacklist de /mimic ({len(fl)})", txt[:3800], color=ACCENT),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if accion == "limpiar":
            n = store.mimic_clear_filters(int(gid))
            await interaction.response.send_message(
                f"Blacklist vaciada (**{n}** entradas eliminadas).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        norm = normalize_blacklist_entry(entrada or "")
        if not norm:
            await interaction.response.send_message(
                "Indica una palabra, frase o enlace/dominio válido.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if accion == "agregar":
            fl = store.mimic_add_filter(int(gid), norm)
            await interaction.response.send_message(
                f"Añadido `{norm}` a la blacklist de `/mimic` (`{len(fl)}` entradas activas).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            fl = store.mimic_remove_filter(int(gid), norm)
            await interaction.response.send_message(
                f"Eliminado `{norm}` de la blacklist de `/mimic` (`{len(fl)}` entradas activas).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @mimic_group.command(
        name="borrar",
        description="[Admin] Borra toda la memoria de mensajes aprendidos de /mimic en este servidor.",
    )
    @app_commands.describe(desactivar_autogen="Desactivar también autogen tras borrar")
    async def mimic_borrar_cmd(
        interaction: discord.Interaction,
        desactivar_autogen: bool = False,
    ) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        if not _is_guild_admin(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para borrar la memoria de `/mimic`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        removed = client.service.store.mimic_wipe(int(gid), disable_autogen=desactivar_autogen)
        extra = " y autogen desactivado" if desactivar_autogen else ""
        await interaction.response.send_message(
            f"Borrados **{removed}** mensajes aprendidos de `/mimic` en este servidor{extra}.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    client.tree.add_command(mimic_group)
    return manager


def _parse_bool_token(val: str) -> bool | None:
    v = str(val or "").strip().lower()
    if v in ("1", "true", "on", "si", "sí", "yes", "activar", "activo"):
        return True
    if v in ("0", "false", "off", "no", "desactivar", "inactivo"):
        return False
    return None


def _is_msg_guild_admin(message: discord.Message, config: Any) -> bool:
    author = getattr(message, "author", None)
    uid = int(getattr(author, "id", 0) or 0)
    if config.is_admin(uid):
        return True
    perms = getattr(author, "guild_permissions", None)
    return bool(getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False))


async def handle_prefix_command(
    client: Any,
    message: discord.Message,
    rest: str,
    *,
    reply_message: discord.Message | None = None,
) -> None:
    """Ejecuta `.mimic` y `.mmc` (atajo corto) con soporte de todos los subcomandos abreviados."""
    guild = getattr(message, "guild", None)
    if guild is None:
        await message.reply("`/mimic` / `.mmc` solo funciona en servidores.", allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    manager: MimicManager | None = getattr(client, "mimic", None)
    if manager is None:
        return

    gid = int(guild.id)
    uid = int(message.author.id)
    store = client.service.store
    raw = str(rest or "").strip()
    parts = raw.split(None, 1)
    sub = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""

    # 1) Estado / status
    if sub in ("estado", "status", "e", "info"):
        cfg = store.mimic_config(gid)
        channels = manager.prune_deleted_channels(guild)
        eff_tier = (
            client.service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(client.service, "effective_tier")
            else "freemium"
        )
        max_ch = client.service.config.mimic_channels_limit_for(tier=eff_tier)
        filters = store.mimic_filters(gid)
        ch_str = ", ".join(f"<#{c}>" for c in channels) if channels else "Ninguno (`.mmc ch add`)"
        memes_lbl = f"SÍ ({cfg['meme_chance']}%)" if cfg["auto_memes"] else "NO (0%)"
        wh_lbl = webhook.mask_webhook_url(cfg.get("webhook_url", "")) if cfg.get("webhook_url") else "Bot normal (Null)"
        daily_line = _format_daily_auto_line(client, gid)
        desc = (
            f"**Autogen:** `{'ACTIVO' if cfg['autogen'] else 'DESACTIVADO'}`\n"
            f"{daily_line}\n"
            f"**Intervalo:** cada `{cfg['interval_msgs']}` mensajes (`{'aleatorio ±40%' if cfg['random_interval'] else 'fijo'}`)\n"
            f"**Mencionar usuarios:** `{'SÍ' if cfg['mention_users'] else 'NO'}` *(roles/@everyone/@here bloqueados)*\n"
            f"**Memes automáticos:** `{memes_lbl}`\n"
            f"**Webhook:** {wh_lbl}\n"
            f"**Canales ({len(channels)}/{max_ch}):** {ch_str}\n"
            f"**Memoria aprendida:** `{store.mimic_message_count(gid)}` / `{MAX_LEARNED_MESSAGES}` mensajes\n"
            f"**Filtros:** `{len(filters)}`"
        )
        await message.reply(embed=card("Estado de /mimic (.mmc)", desc, color=ACCENT), allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    # 2) Config (`.mimic config ...` / `.mmc conf ...`)
    if sub in ("config", "conf", "cfg"):
        if not arg:
            # Sin parámetros muestra el resumen actual + ejemplo rápido de uso
            cfg = store.mimic_config(gid)
            memes_lbl = f"SÍ ({cfg['meme_chance']}%)" if cfg["auto_memes"] else "NO (0%)"
            wh_lbl = webhook.mask_webhook_url(cfg.get("webhook_url", "")) if cfg.get("webhook_url") else "Bot normal (Null)"
            desc = (
                f"**Autogen:** `{'ACTIVO' if cfg['autogen'] else 'DESACTIVADO'}`\n"
                f"**Intervalo:** cada `{cfg['interval_msgs']}` msgs (`{'aleatorio' if cfg['random_interval'] else 'fijo'}`)\n"
                f"**Mencionar usuarios:** `{'SÍ' if cfg['mention_users'] else 'NO'}`\n"
                f"**Memes auto:** `{memes_lbl}`\n"
                f"**Webhook:** {wh_lbl}\n\n"
                "Ejemplo: `.mmc conf autogen=on intervalo=15 aleatorio=on menciones=off memes=on prob=15 webhook=off`"
            )
            await message.reply(embed=card("Configuración /mimic (.mmc conf)", desc, color=ACCENT), allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        if not _is_msg_guild_admin(message, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await message.reply(f"Necesitas permiso de {req} para configurar `/mimic`.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return

        autogen = interval = rand_iv = mention_u = auto_m = meme_pct = None
        wh_clean: str | None = None
        for tok in arg.split():
            if "=" in tok or ":" in tok:
                k, v = tok.split("=", 1) if "=" in tok else tok.split(":", 1)
                kl = k.strip().lower()
                v_clean = v.strip().rstrip("%")
                if kl in ("webhook", "wh", "hook"):
                    if v.strip().lower() in ("", "off", "none", "quitar", "borrar", "0", "false"):
                        wh_clean = ""
                    else:
                        parsed_wh = webhook.parse_discord_webhook_url(v.strip())
                        if not parsed_wh:
                            await message.reply(
                                "URL de webhook inválida. Usa una URL oficial de Discord o crea una con `/webhook create`.",
                                allowed_mentions=NO_MENTIONS,
                                mention_author=False,
                            )
                            return
                        wh_clean = parsed_wh[2]
                elif kl in ("autogen", "auto", "on", "activo"):
                    autogen = _parse_bool_token(v)
                elif kl in ("intervalo", "interval", "int", "cada", "msgs"):
                    if v_clean.isdigit():
                        interval = max(5, min(200, int(v_clean)))
                elif kl in ("aleatorio", "random", "rand"):
                    rand_iv = _parse_bool_token(v)
                elif kl in ("menciones", "mencionar", "mencionar_usuarios", "mention", "mentions", "ping"):
                    mention_u = _parse_bool_token(v)
                elif kl in ("memes", "memes_auto", "automemes"):
                    b_m = _parse_bool_token(v)
                    if b_m is not None:
                        auto_m = b_m
                    elif v_clean.isdigit():
                        meme_pct = max(0, min(50, int(v_clean)))
                elif kl in ("prob", "prob_meme", "meme_prob", "probabilidad", "chance"):
                    if v_clean.isdigit():
                        meme_pct = max(0, min(50, int(v_clean)))
            else:
                parsed_wh = webhook.parse_discord_webhook_url(tok)
                if parsed_wh:
                    wh_clean = parsed_wh[2]
                    continue
                b = _parse_bool_token(tok)
                if b is not None and autogen is None:
                    autogen = b
                elif tok.endswith("%") and tok[:-1].isdigit():
                    meme_pct = max(0, min(50, int(tok[:-1])))
                elif tok.isdigit() and interval is None:
                    interval = max(5, min(200, int(tok)))

        cfg = store.mimic_set_config(
            gid,
            autogen=autogen,
            interval_msgs=interval,
            random_interval=rand_iv,
            mention_users=mention_u,
            auto_memes=auto_m,
            meme_chance=meme_pct,
            webhook_url=wh_clean,
        )
        for ch_id in store.mimic_channels(gid):
            manager._next_target[ch_id] = manager._pick_target(cfg["interval_msgs"], cfg["random_interval"])
        channels = store.mimic_channels(gid)
        hint = "\n⚠️ Añade un canal con `.mmc ch add` para que empiece a aprender." if (cfg["autogen"] and not channels) else ""
        memes_lbl = f"SÍ ({cfg['meme_chance']}% meme / {100 - cfg['meme_chance']}% texto)" if cfg["auto_memes"] else "NO (0%)"
        wh_lbl = webhook.mask_webhook_url(cfg.get("webhook_url", "")) if cfg.get("webhook_url") else "Bot normal (Null)"
        desc = (
            f"**Autogen:** `{'ACTIVO' if cfg['autogen'] else 'DESACTIVADO'}`\n"
            f"**Intervalo:** cada `{cfg['interval_msgs']}` mensajes (`{'aleatorio ±40%' if cfg['random_interval'] else 'fijo'}`)\n"
            f"**Mencionar usuarios:** `{'SÍ' if cfg['mention_users'] else 'NO'}` *(roles/@everyone/@here bloqueados)*\n"
            f"**Memes automáticos:** `{memes_lbl}`\n"
            f"**Webhook:** {wh_lbl}{hint}"
        )
        await message.reply(embed=card("Configuración de /mimic actualizada", desc, color=ACCENT), allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    # 3) Canal (`.mmc canal add/del/list [#ch]` / `.mmc ch ...`)
    if sub in ("canal", "channel", "ch"):
        cparts = arg.split(None, 1)
        act = cparts[0].lower() if cparts else "lista"
        rest_ch = cparts[1].strip() if len(cparts) > 1 else ""
        if act in ("add", "agregar", "añadir", "+"):
            act_norm = "agregar"
        elif act in ("del", "rm", "remove", "quitar", "-"):
            act_norm = "quitar"
        else:
            act_norm = "lista"

        if act_norm != "lista" and not _is_msg_guild_admin(message, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await message.reply(f"Necesitas permiso de {req} para gestionar canales de `/mimic`.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return

        eff_tier = (
            client.service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(client.service, "effective_tier")
            else "freemium"
        )
        max_ch = client.service.config.mimic_channels_limit_for(tier=eff_tier)
        if client.service.config.is_admin(uid):
            max_ch = max(max_ch, 10)
        channels = manager.prune_deleted_channels(guild)

        if act_norm == "lista":
            ch_txt = ", ".join(f"<#{cid}>" for cid in channels) if channels else "Ninguno configurado."
            await message.reply(
                embed=card(
                    "Canales de lectura (/mimic)",
                    f"**Activos ({len(channels)} / {max_ch}):** {ch_txt}\n"
                    f"**Mensajes aprendidos:** `{store.mimic_message_count(gid)}` / `{MAX_LEARNED_MESSAGES}`",
                    color=ACCENT,
                ),
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return

        target_ch = message.channel
        m_ch = re.search(r"(\d{15,22})", rest_ch)
        if m_ch and callable(getattr(guild, "get_channel", None)):
            found_ch = guild.get_channel(int(m_ch.group(1)))
            if found_ch is not None:
                target_ch = found_ch
        ch_id = int(getattr(target_ch, "id", 0) or 0)

        if act_norm == "quitar":
            channels = store.mimic_remove_channel(gid, ch_id)
            manager._msg_counts.pop(ch_id, None)
            manager._next_target.pop(ch_id, None)
            await message.reply(
                f"Canal <#{ch_id}> quitado de `/mimic` ({len(channels)} / {max_ch} activos).",
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return

        if ch_id not in channels and len(channels) >= max_ch:
            await message.reply(
                f"Límite de canales alcanzado para tu rango (`{len(channels)} / {max_ch}`). "
                "Free: **1 canal** · Basic/Pro: **3 canales** · Premium/Max: **5 canales**.",
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return

        channels = store.mimic_add_channel(gid, ch_id)
        learned_now = 0
        filters = store.mimic_filters(gid)
        hist_fn = getattr(target_ch, "history", None)
        if callable(hist_fn):
            try:
                batch: list[tuple[int, str, str]] = []
                async for m in hist_fn(limit=BACKFILL_MESSAGES_ON_ADD):
                    au = getattr(m, "author", None)
                    if au is None or getattr(au, "bot", False):
                        continue
                    c_txt = sanitize_for_storage(getattr(m, "content", "") or "", blocked_words=filters)
                    if not c_txt:
                        continue
                    au_name = str(getattr(au, "display_name", None) or getattr(au, "name", "user"))
                    batch.append((int(au.id), au_name, c_txt))
                batch.reverse()
                for au_id, au_name, c_txt in batch:
                    store.mimic_add_message(gid, ch_id, au_id, au_name, c_txt, max_keep=MAX_LEARNED_MESSAGES)
                    learned_now += 1
            except Exception:
                log.debug("mimic_prefix_backfill_error channel=%s", ch_id, exc_info=True)
        await message.reply(
            f"Canal <#{ch_id}> añadido a `/mimic` (**{len(channels)} / {max_ch}** activos). "
            f"Aprendidos **{learned_now}** mensajes recientes (total: `{store.mimic_message_count(gid)}`).",
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return

    # 4) Blacklist directa (`.mmc filtro` / `.mmc f` / `.mmc blacklist` / `.mmc bl`)
    if sub in ("filtro", "filter", "f", "blacklist", "bl"):
        fparts = arg.split(None, 1)
        act = fparts[0].lower() if fparts else "lista"
        word = fparts[1].strip() if len(fparts) > 1 else ""
        if act in ("add", "agregar", "añadir", "+"):
            act_norm = "agregar"
        elif act in ("del", "rm", "remove", "quitar", "-"):
            act_norm = "quitar"
        elif act in ("clear", "limpiar", "wipe"):
            act_norm = "limpiar"
        else:
            act_norm = "lista"
        if act_norm != "lista" and not _is_msg_guild_admin(message, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await message.reply(f"Necesitas permiso de {req} para editar la blacklist.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        if act_norm == "lista":
            fl = store.mimic_filters(gid)
            txt = "\n".join(f"• `{w}`" for w in fl) if fl else "La blacklist está vacía."
            await message.reply(embed=card(f"Blacklist de /mimic ({len(fl)})", txt[:3800], color=ACCENT), allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        if act_norm == "limpiar":
            n = store.mimic_clear_filters(gid)
            await message.reply(f"Blacklist vaciada (**{n}** entradas eliminadas).", allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        norm = normalize_blacklist_entry(word)
        if not norm:
            await message.reply("Indica una palabra, frase o enlace/dominio.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        fl = store.mimic_add_filter(gid, norm) if act_norm == "agregar" else store.mimic_remove_filter(gid, norm)
        verb = "añadida" if act_norm == "agregar" else "eliminada"
        await message.reply(f"Entrada `{norm}` {verb} de la blacklist (`{len(fl)}` activas).", allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    # 5) Mod (`.mmc mod [on|off] [datos=on|off] [nsfw=on|off]` y `.mmc mod blacklist|bl ...`)
    if sub == "mod":
        mparts = arg.split(None, 1)
        if mparts and mparts[0].lower() in ("blacklist", "bl", "filtro", "filter"):
            bl_rest = mparts[1].strip() if len(mparts) > 1 else ""
            await handle_prefix_command(client, message, f"blacklist {bl_rest}".strip(), reply_message=reply_message)
            return
        if not _is_msg_guild_admin(message, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await message.reply(f"Necesitas permiso de {req} para configurar `/mimic mod`.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        pii_v = nsfw_v = None
        for tok in arg.split():
            if "=" in tok or ":" in tok:
                k, v = tok.split("=", 1) if "=" in tok else tok.split(":", 1)
                kl = k.strip().lower()
                bv = _parse_bool_token(v)
                if kl in ("datos", "pii", "datos_personales", "tel", "email", "emails", "personal"):
                    pii_v = bv
                elif kl in ("nsfw", "anti_nsfw", "gore", "porno", "imagenes", "img", "gif"):
                    nsfw_v = bv
                elif kl in ("activo", "all", "todo"):
                    if pii_v is None:
                        pii_v = bv
                    if nsfw_v is None:
                        nsfw_v = bv
            else:
                bv = _parse_bool_token(tok)
                if bv is not None:
                    pii_v = bv if pii_v is None else pii_v
                    nsfw_v = bv if nsfw_v is None else nsfw_v
        cfg = (
            store.mimic_set_config(gid, mod_pii=pii_v, mod_nsfw=nsfw_v)
            if (pii_v is not None or nsfw_v is not None)
            else store.mimic_config(gid)
        )
        bl_count = len(store.mimic_filters(gid))
        desc = (
            f"**Datos personales (teléfonos y correos):** `{'ACTIVO' if cfg['mod_pii'] else 'DESACTIVADO'}`\n"
            f"**Anti-porno / anti-gore (imágenes y GIFs):** `{'ACTIVO' if cfg['mod_nsfw'] else 'DESACTIVADO'}`\n"
            f"**Blacklist (palabras/enlaces):** `{bl_count}` entradas (`.mmc mod bl add <palabra/enlace>`)\n\n"
            "Ejemplo: `.mmc mod on`, `.mmc mod datos=on nsfw=on`, `.mmc mod bl add discord.gg/spam`"
        )
        await message.reply(embed=card("Moderación de /mimic (.mmc mod)", desc, color=ACCENT), allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    # 5b) Borrar / wipe (`.mmc borrar` / `.mmc wipe`)
    if sub in ("borrar", "wipe", "reset"):
        if not _is_msg_guild_admin(message, client.service.config):
            req = perm_utils.format_perms(["manage_guild"], lang="es")
            await message.reply(f"Necesitas permiso de {req} para borrar la memoria.", allowed_mentions=NO_MENTIONS, mention_author=False)
            return
        off = _parse_bool_token(arg) is False or arg.lower() in ("off", "autogen")
        removed = store.mimic_wipe(gid, disable_autogen=off)
        await message.reply(f"Borrados **{removed}** mensajes aprendidos de `/mimic`.", allowed_mentions=NO_MENTIONS, mention_author=False)
        return

    # Comandos de generación (respetan cooldown manual + requieren activación en el servidor)
    now = time.monotonic()
    if (now - manager._last_manual_ts.get(uid, 0.0)) < MANUAL_COOLDOWN_SECONDS:
        return
    if not store.mimic_channels(gid) and store.mimic_message_count(gid) == 0:
        await message.reply(
            "`/mimic` está desactivado en este servidor. Un admin debe añadir un canal con `.mmc ch add`.",
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return
    manager._last_manual_ts[uid] = now

    # 6) Meme (`.mmc meme [auto|impact|caption|demotivator|quote] [tema]` / `.mmc m ...`)
    if sub in ("meme", "m"):
        mparts = arg.split(None, 1)
        style = "auto"
        topic = arg
        if mparts and mparts[0].lower() in ("auto", "impact", "caption", "demotivator", "demot", "quote", "cita"):
            s0 = mparts[0].lower()
            style = "quote" if s0 == "cita" else ("demotivator" if s0 == "demot" else s0)
            topic = mparts[1].strip() if len(mparts) > 1 else ""
        att = None
        for src_m in (message, reply_message):
            if src_m is None:
                continue
            for a in getattr(src_m, "attachments", ()) or ():
                ct = str(getattr(a, "content_type", "") or "").lower()
                if ct.startswith("image/"):
                    att = a
                    break
            if att is not None:
                break
        try:
            async with message.channel.typing():
                img_bytes, fname = await manager.generate_meme_bytes(
                    guild=guild,
                    channel=message.channel,
                    caller_user=message.author,
                    style=style,
                    topic=topic,
                    attachment=att,
                )
            store.mimic_record_event(gid, kind="meme")
            cfg_pm = store.mimic_config(gid)
            wh_sent = await manager.send_via_webhook_or_fallback(
                guild_id=gid,
                webhook_url=str(cfg_pm.get("webhook_url") or ""),
                target_channel_id=int(getattr(message.channel, "id", 0) or 0),
                file_bytes=img_bytes,
                filename=fname,
                allowed_mentions=NO_MENTIONS,
            )
            if wh_sent is None:
                f = discord.File(io.BytesIO(img_bytes), filename=fname)
                try:
                    sent = await message.channel.send(file=f, allowed_mentions=NO_MENTIONS)
                    manager.remember_bot_message(gid, sent)
                finally:
                    f.close()
        except MimicModBlocked as exc:
            await message.reply(str(exc), allowed_mentions=NO_MENTIONS, mention_author=False)
        except Exception:
            log.exception("mimic_prefix_meme_failed guild=%s", gid)
        return

    # 7) Diálogo (`.mmc dialogo [tema]` / `.mmc d [tema]`)
    if sub in ("dialogo", "dialog", "d"):
        try:
            async with message.channel.typing():
                txt, _ = await manager.generate_reply_text(
                    guild_id=gid,
                    channel=message.channel,
                    caller_uid=uid,
                    topic=arg,
                    mode="dialog",
                    mention_users=False,
                )
            if not txt:
                return
            store.mimic_record_event(gid, kind="dialog")
            cfg_pd = store.mimic_config(gid)
            wh_sent = await manager.send_via_webhook_or_fallback(
                guild_id=gid,
                webhook_url=str(cfg_pd.get("webhook_url") or ""),
                target_channel_id=int(getattr(message.channel, "id", 0) or 0),
                content=txt,
                allowed_mentions=NO_MENTIONS,
            )
            if wh_sent is None:
                sent = await message.channel.send(txt, allowed_mentions=NO_MENTIONS)
                manager.remember_bot_message(gid, sent)
        except Exception:
            log.exception("mimic_prefix_dialog_failed guild=%s", gid)
        return

    # 8) Por defecto (`.mmc`, `.mimic`, `.mmc hablar [tema]`, `.mmc h [tema]`, `.mmc <tema>`) -> HABLAR
    topic = arg if sub in ("hablar", "h", "gen", "say") else raw
    cfg = store.mimic_config(gid)
    try:
        async with message.channel.typing():
            txt, _ = await manager.generate_reply_text(
                guild_id=gid,
                channel=message.channel,
                caller_uid=uid,
                topic=topic,
                mode="reply",
                mention_users=bool(cfg["mention_users"]),
            )
        if not txt:
            return
        store.mimic_record_event(gid, kind="manual")
        am = safe_allowed_mentions(bool(cfg["mention_users"]))
        wh_sent = await manager.send_via_webhook_or_fallback(
            guild_id=gid,
            webhook_url=str(cfg.get("webhook_url") or ""),
            target_channel_id=int(getattr(message.channel, "id", 0) or 0),
            content=txt,
            allowed_mentions=am,
        )
        if wh_sent is None:
            sent = await message.channel.send(
                txt,
                allowed_mentions=am,
            )
            manager.remember_bot_message(gid, sent)
    except Exception:
        log.exception("mimic_prefix_hablar_failed guild=%s", gid)
