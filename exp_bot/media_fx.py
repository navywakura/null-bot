"""Comandos slash de edición multimedia, descarga y efectos (Media FX).

Incluye `/download`, `/fx` (14 subcomandos) y `/audio` (3 subcomandos) inspirados
en NotSoBot con procesamiento asíncrono mediante Pillow, FFmpeg, ImageMagick 7 y
yt-dlp, protección SSRF (`exp_bot.web.validate_url`), limpieza en
`tempfile.TemporaryDirectory` y límite dinámico de tamaño para Discord.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
import re
import shutil
import socket
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlsplit

import aiohttp
import discord
from discord import app_commands
from PIL import (
    Image,
    ImageChops,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
    ImageSequence,
    ImageStat,
)

from . import emoji_render
from .db import Denied
from .present import ACCENT, card, is_baking_message, is_baking_url
from .prompts import banned_text
from .web import PublicResolver, public_ip, validate_url

log = logging.getLogger(__name__)

MAX_OUTPUT_BYTES = 100 * 1024 * 1024
DEFAULT_DISCORD_FILESIZE_LIMIT = 10 * 1024 * 1024
DISCORD_UPLOAD_HEADROOM = 256 * 1024
MAX_INPUT_BYTES = 100 * 1024 * 1024
MAX_GIF_FRAMES = 150
MAX_STATIC_SIDE = 2048
MAX_REVERSE_VIDEO_SECONDS = 25.0
SUBPROCESS_TIMEOUT = 60.0
EFFECT_TIMEOUT = 75.0
DOWNLOAD_TIMEOUT = 90.0

def _find_ytdlp_bin() -> str:
    """Prioriza `yt-dlp` del virtualenv activo (más reciente y con `yt-dlp-ejs`) sobre el del sistema."""
    venv_bin = Path(sys.executable).parent / "yt-dlp"
    if venv_bin.is_file():
        return str(venv_bin)
    return shutil.which("yt-dlp") or "/usr/bin/yt-dlp"


def _detect_js_runtime() -> str | None:
    """Detecta un runtime JS (`deno` o `node`) para resolver retos EJS de YouTube en `yt-dlp`."""
    for name in ("deno", "node"):
        path = shutil.which(name)
        if path:
            return f"{name}:{path}"
    for name, fallback in (("deno", "/usr/bin/deno"), ("node", "/usr/bin/node")):
        if Path(fallback).is_file():
            return f"{name}:{fallback}"
    return None


FFMPEG_BIN = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
FFPROBE_BIN = shutil.which("ffprobe") or "/usr/bin/ffprobe"
MAGICK_BIN = shutil.which("magick") or "/usr/bin/magick"
YTDLP_BIN = _find_ytdlp_bin()
YTDLP_JS_RUNTIME = _detect_js_runtime()

NO_MENTIONS = discord.AllowedMentions.none()

CUSTOM_EMOJI_RE = re.compile(r"<(?P<anim>a)?:(?P<name>[A-Za-z0-9_~]+):(?P<id>\d{15,22})>")
URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"']+", re.I)

IMAGE_EXTS = (".png", ".apng", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif", ".avif")
GIF_EXTS = (".gif",)
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".flv")
AUDIO_EXTS = (".mp3", ".ogg", ".opus", ".wav", ".flac", ".m4a", ".aac", ".oga")

ALL_MEDIA_KINDS = ("image", "gif", "video", "audio")
VISUAL_KINDS = ("image", "gif")
VISUAL_OR_VIDEO_KINDS = ("image", "gif", "video")
ANIMATED_OR_AV_KINDS = ("gif", "video", "audio")
AV_KINDS = ("video", "audio")

_H264_ENCODER_CACHE: str | None = None
_MAGICK_LQR_CACHE: bool | None = None


class MediaError(Exception):
    """Error controlado y amigable para comandos de Media FX."""


class _SubprocessMediaError(MediaError):
    """Error de subproceso con detalle de stderr/stdout para clasificación y reintentos."""

    def __init__(self, message: str, *, detail: str = "", returncode: int = 1, bin_name: str = "") -> None:
        super().__init__(message)
        self.detail = detail
        self.returncode = returncode
        self.bin_name = bin_name


@dataclass(slots=True)
class MediaData:
    """Archivo multimedia en memoria con nombre y categoría detectada."""

    data: bytes
    filename: str
    kind: str  # "image" | "gif" | "video" | "audio"

    @property
    def ext(self) -> str:
        suffix = Path(self.filename).suffix.lower()
        if suffix:
            return suffix
        return {
            "image": ".png",
            "gif": ".gif",
            "video": ".mp4",
            "audio": ".mp3",
        }.get(self.kind, ".bin")


# ---------------------------------------------------------------------------
# Validación de URLs, emojis personalizados y detección de formato
# ---------------------------------------------------------------------------


def parse_custom_emoji(text: str) -> tuple[str, str, bool] | None:
    """Extrae `(emoji_id, cdn_url, is_animated)` de `<:nombre:id>` o `<a:nombre:id>`."""
    match = CUSTOM_EMOJI_RE.search(str(text or ""))
    if not match:
        return None
    emoji_id = match.group("id")
    is_animated = bool(match.group("anim"))
    ext = "gif" if is_animated else "png"
    cdn_url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}?size=256&quality=lossless"
    return emoji_id, cdn_url, is_animated


def validate_media_url(url: str) -> str:
    """Valida una URL pública HTTP(S) bloqueando SSRF, hosts locales e IPs privadas."""
    raw = str(url or "").strip()
    if not raw:
        raise MediaError("Proporciona una URL válida.")
    try:
        return validate_url(raw)
    except ValueError as exc:
        raise MediaError(f"URL bloqueada por seguridad: {exc}.") from None


async def ensure_public_dns(url: str) -> str:
    """Valida la URL y comprueba que su DNS resuelva únicamente a IPs públicas."""
    clean = validate_media_url(url)
    host = (urlsplit(clean).hostname or "").strip().rstrip(".")
    if not host:
        raise MediaError("URL inválida.")
    try:
        entries = await asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        )
    except OSError:
        raise MediaError("No se pudo resolver el dominio de la URL.") from None
    if not entries or any(not public_ip(entry[4][0]) for entry in entries):
        raise MediaError("URL bloqueada por seguridad: destino privado o interno.")
    return clean


def _safe_stem(filename: str, fallback: str = "media") -> str:
    raw = Path(str(filename or "")).stem
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_-")
    return clean[:48] or fallback


def _safe_filename(filename: str, ext: str, fallback: str = "media") -> str:
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{_safe_stem(filename, fallback)}{clean_ext.lower()}"


def _interaction_max_output_bytes(interaction: discord.Interaction | None) -> int:
    guild = getattr(interaction, "guild", None)
    limit = int(getattr(guild, "filesize_limit", 0) or 0) if guild is not None else DEFAULT_DISCORD_FILESIZE_LIMIT
    if limit <= DISCORD_UPLOAD_HEADROOM:
        limit = DEFAULT_DISCORD_FILESIZE_LIMIT
    return min(MAX_OUTPUT_BYTES, limit - DISCORD_UPLOAD_HEADROOM)


def _is_animated_bytes(raw: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(raw)) as im:
            return bool(getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1)
    except Exception:
        return False


def detect_media_kind(
    raw: bytes,
    filename: str = "",
    content_type: str = "",
) -> tuple[str, str]:
    """Detecta `(kind, ext)` por magic bytes, MIME y extensión."""
    head = raw[:32]
    ct = (content_type or "").split(";")[0].strip().lower()
    ext = Path(filename or "").suffix.lower()

    # Imágenes y GIFs por cabecera binaria
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ("gif" if _is_animated_bytes(raw) else "image"), ".gif"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        if b"acTL" in raw[:4096] and _is_animated_bytes(raw):
            return "gif", ".png"
        return "image", ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", ".jpg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ("gif" if _is_animated_bytes(raw) else "image"), ".webp"
    if head.startswith(b"BM"):
        return "image", ".bmp"

    # Audio por cabecera
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio", ".wav"
    if head.startswith(b"OggS"):
        return "audio", ".ogg"
    if head.startswith(b"fLaC"):
        return "audio", ".flac"
    if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio", ".mp3"

    # Contenedores de video/audio/imagen ISO BMFF / Matroska / AVI
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if (
            brand in (b"avif", b"avis", b"mif1", b"msf1", b"heic", b"heix")
            or ct.startswith("image/")
            or ext in (".avif", ".heic", ".heif")
        ):
            if ext in (".avif", ".heic", ".heif"):
                img_ext = ext
            elif brand in (b"heic", b"heix") or ct in ("image/heic", "image/heif"):
                img_ext = ".heic"
            else:
                img_ext = ".avif"
            return ("gif" if _is_animated_bytes(raw) else "image"), img_ext
        if brand in (b"M4A ", b"M4B ") or ct.startswith("audio/") or ext in (".m4a", ".aac"):
            return "audio", ".m4a"
        return "video", ".mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        if ct.startswith("audio/"):
            return "audio", ".webm"
        return "video", ".webm" if ext != ".mkv" else ".mkv"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video", ".avi"

    # Respaldo por Content-Type y extensión
    if ct == "image/gif" or ext in GIF_EXTS:
        return ("gif" if _is_animated_bytes(raw) else "image"), ".gif"
    if ct.startswith("image/") or ext in IMAGE_EXTS:
        return "image", ext if ext in IMAGE_EXTS else ".png"
    if ct.startswith("video/") or ext in VIDEO_EXTS:
        return "video", ext if ext in VIDEO_EXTS else ".mp4"
    if ct.startswith("audio/") or ext in AUDIO_EXTS:
        return "audio", ext if ext in AUDIO_EXTS else ".mp3"

    # Último intento abriendo con Pillow
    try:
        with Image.open(io.BytesIO(raw)) as im:
            fmt = (im.format or "PNG").lower()
            is_anim = bool(getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1)
            if fmt == "gif" and is_anim:
                return "gif", ".gif"
            return ("gif" if is_anim else "image"), f".{fmt}"
    except Exception:
        pass

    raise MediaError("No se pudo reconocer el formato del archivo multimedia.")


async def fetch_url_media(
    url: str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    timeout: float = 25.0,
) -> MediaData:
    """Descarga multimedia desde una URL pública con protección SSRF y límite de tamaño."""
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    headers = {"User-Agent": "Null/2.4 (+media-fx)"}

    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=client_timeout,
        headers=headers,
    ) as session:
        current = url
        for hop in range(4):
            current = validate_media_url(current)
            try:
                async with session.get(current, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        if hop == 3 or "Location" not in resp.headers:
                            raise MediaError("Demasiadas redirecciones al descargar el archivo.")
                        current = urljoin(current, resp.headers["Location"])
                        continue
                    if resp.status != 200:
                        raise MediaError(f"No se pudo descargar el archivo (HTTP {resp.status}).")
                    if resp.content_length is not None and resp.content_length > max_bytes:
                        mb = max_bytes // (1024 * 1024)
                        raise MediaError(f"El archivo remoto supera el máximo de {mb} MiB.")
                    body = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            mb = max_bytes // (1024 * 1024)
                            raise MediaError(f"El archivo remoto supera el máximo de {mb} MiB.")
                    raw = bytes(body)
                    if not raw:
                        raise MediaError("El archivo descargado está vacío.")
                    ct = resp.headers.get("Content-Type", "")
                    path_name = Path(urlsplit(current).path).name or "media"
                    kind, ext = detect_media_kind(raw, path_name, ct)
                    return MediaData(raw, _safe_filename(path_name, ext, "media"), kind)
            except MediaError:
                raise
            except (aiohttp.ClientError, TimeoutError, OSError):
                raise MediaError("No se pudo descargar el archivo desde esa URL.") from None
    raise MediaError("No se pudo descargar el archivo desde esa URL.")


def _kind_error_message(allowed_kinds: tuple[str, ...]) -> str:
    labels = {
        "image": "imagen",
        "gif": "GIF",
        "video": "video",
        "audio": "audio",
    }
    wanted = ", ".join(labels.get(k, k) for k in allowed_kinds)
    return f"Este comando requiere un archivo de tipo: {wanted}."


def _attachment_matches_kinds(att, allowed_kinds: tuple[str, ...]) -> bool:
    """Pre-filtra adjuntos por Content-Type y extensión antes de descargarlos."""
    ct = (getattr(att, "content_type", "") or "").split(";")[0].strip().lower()
    ext = Path(getattr(att, "filename", "") or "").suffix.lower()

    if ct == "image/gif" or ext in GIF_EXTS:
        return "gif" in allowed_kinds or "image" in allowed_kinds
    if ct in ("image/webp", "image/avif", "image/apng") or ext in (".webp", ".avif", ".apng"):
        return "image" in allowed_kinds or "gif" in allowed_kinds
    if ct.startswith("image/") or ext in IMAGE_EXTS:
        return "image" in allowed_kinds
    if ct.startswith("audio/") or ext in AUDIO_EXTS or (callable(getattr(att, "is_voice_message", None)) and att.is_voice_message()):
        return "audio" in allowed_kinds
    if ct.startswith("video/") or ext in VIDEO_EXTS:
        if "video" in allowed_kinds:
            return True
        # Contenedores .mp4/.webm pueden llevar solo audio
        return ext in (".mp4", ".webm") and "audio" in allowed_kinds
    # Si no hay metadatos suficientes, permite leer para inspeccionar magic bytes
    return not ct and not ext


def _url_matches_kinds(path_low: str, allowed_kinds: tuple[str, ...]) -> bool:
    if path_low.endswith(GIF_EXTS):
        return "gif" in allowed_kinds or "image" in allowed_kinds
    if path_low.endswith((".webp", ".avif", ".apng")):
        return "image" in allowed_kinds or "gif" in allowed_kinds
    if path_low.endswith(IMAGE_EXTS):
        return "image" in allowed_kinds
    if path_low.endswith(AUDIO_EXTS):
        return "audio" in allowed_kinds
    if path_low.endswith(VIDEO_EXTS):
        return "video" in allowed_kinds or (path_low.endswith((".mp4", ".webm")) and "audio" in allowed_kinds)
    return False


async def _extract_media_from_message(
    msg,
    allowed_kinds: tuple[str, ...],
) -> MediaData | None:
    """Extrae el primer adjunto/embed/URL compatible de un mensaje concreto."""
    if msg is None:
        return None
    for att in getattr(msg, "attachments", None) or []:
        if getattr(att, "size", 0) and att.size > MAX_INPUT_BYTES:
            continue
        if not _attachment_matches_kinds(att, allowed_kinds):
            continue
        try:
            raw = await att.read()
            kind, ext = detect_media_kind(
                raw,
                getattr(att, "filename", "media"),
                getattr(att, "content_type", "") or "",
            )
            if kind in allowed_kinds:
                return MediaData(
                    raw,
                    _safe_filename(getattr(att, "filename", "media"), ext, "media"),
                    kind,
                )
        except Exception:
            continue

    for emb in getattr(msg, "embeds", None) or []:
        embed_attrs = []
        if "image" in allowed_kinds or "gif" in allowed_kinds:
            embed_attrs.extend(["image", "thumbnail"])
        if "video" in allowed_kinds or "gif" in allowed_kinds:
            embed_attrs.append("video")
        for attr in embed_attrs:
            obj = getattr(emb, attr, None)
            emb_url = getattr(obj, "url", None) or getattr(obj, "proxy_url", None)
            if not emb_url or is_baking_url(emb_url):
                continue
            try:
                media = await fetch_url_media(emb_url, timeout=15.0)
                if media.kind in allowed_kinds:
                    return media
            except Exception:
                continue

    if "image" in allowed_kinds or "gif" in allowed_kinds:
        for sticker in getattr(msg, "stickers", None) or []:
            fmt = getattr(sticker, "format", None)
            if fmt == discord.StickerFormatType.lottie:
                continue
            s_url = str(getattr(sticker, "url", "") or "").strip()
            if not s_url:
                continue
            try:
                media = await fetch_url_media(s_url, timeout=15.0)
                if media.kind in allowed_kinds:
                    return media
            except Exception:
                continue

    for candidate in URL_RE.findall(str(getattr(msg, "content", "") or ""))[:2]:
        clean = candidate.strip("|<>").rstrip(".,;:!?)]}>|")
        path_low = urlsplit(clean).path.lower()
        if not _url_matches_kinds(path_low, allowed_kinds):
            continue
        try:
            media = await fetch_url_media(clean, timeout=15.0)
            if media.kind in allowed_kinds:
                return media
        except Exception:
            continue
    return None


_MEDIA_USER_MENTION_RE = re.compile(r"^<@!?(\d+)>$")


async def _resolve_reply_message(interaction: discord.Interaction):
    """Obtiene el mensaje respondido si el comando se invocó respondiendo a otro mensaje."""
    reply_msg = getattr(interaction, "_reply_message", None)
    if reply_msg is not None:
        return reply_msg
    src_msg = getattr(interaction, "_message", None)
    if src_msg is None:
        return None
    ref = getattr(src_msg, "reference", None)
    if ref is None:
        return None
    resolved = getattr(ref, "resolved", None)
    if isinstance(resolved, discord.Message) or getattr(resolved, "attachments", None) is not None:
        return resolved
    if getattr(ref, "message_id", None):
        ch = getattr(src_msg, "channel", None) or getattr(interaction, "channel", None)
        fetcher = getattr(ch, "fetch_message", None)
        if callable(fetcher):
            try:
                return await fetcher(ref.message_id)
            except Exception:
                return None
    return None


async def _fetch_user_avatar_media(
    user,
    allowed_kinds: tuple[str, ...],
) -> MediaData | None:
    """Descarga el `display_avatar` (512 px) de un usuario en un `MediaData` compatible."""
    if user is None:
        return None
    avatar = getattr(user, "display_avatar", None) or getattr(user, "avatar", None)
    if avatar is None:
        return None
    try:
        is_anim = bool(callable(getattr(avatar, "is_animated", None)) and avatar.is_animated())
        if hasattr(avatar, "replace"):
            if is_anim and "gif" not in allowed_kinds and "image" in allowed_kinds:
                avatar = avatar.replace(format="png", size=512)
                is_anim = False
            else:
                avatar = avatar.replace(size=512)
        elif hasattr(avatar, "with_size"):
            avatar = avatar.with_size(512)
        raw = await avatar.read()
        if not raw:
            return None
        kind, ext = detect_media_kind(raw, f"avatar{'.gif' if is_anim else '.png'}")
        if kind in allowed_kinds:
            return MediaData(raw, f"avatar{ext}", kind)
        if kind == "gif" and "image" in allowed_kinds:
            return MediaData(raw, "avatar.gif", "image")
    except Exception:
        return None
    return None


async def _resolve_user_from_token(interaction: discord.Interaction, token: str):
    """Resuelve un `<@id>` o ID de usuario (17-20 dígitos) para comandos visuales tipo `.magik @user`."""
    raw = str(token or "").strip()
    m = _MEDIA_USER_MENTION_RE.match(raw)
    uid = int(m.group(1)) if m else (int(raw) if raw.isdigit() and 17 <= len(raw) <= 20 else 0)
    if not uid:
        return None
    guild = getattr(interaction, "guild", None)
    if guild is not None:
        getter = getattr(guild, "get_member", None)
        member = getter(uid) if callable(getter) else None
        if member is not None:
            return member
        fetcher = getattr(guild, "fetch_member", None)
        if callable(fetcher):
            try:
                return await fetcher(uid)
            except Exception:
                pass
    client = getattr(interaction, "client", None)
    if client is not None:
        getter = getattr(client, "get_user", None)
        u = getter(uid) if callable(getter) else None
        if u is not None:
            return u
        fetcher = getattr(client, "fetch_user", None)
        if callable(fetcher):
            try:
                return await fetcher(uid)
            except Exception:
                pass
    return None


async def _find_replied_message_media(
    interaction: discord.Interaction,
    allowed_kinds: tuple[str, ...],
) -> MediaData | None:
    """Busca audio/media en el mensaje actual (prefijo) o en el mensaje al que se está respondiendo."""
    candidates = []
    src_msg = getattr(interaction, "_message", None)
    if src_msg is not None:
        candidates.append(src_msg)

    reply_msg = await _resolve_reply_message(interaction)
    if reply_msg is not None:
        candidates.append(reply_msg)

    for msg in candidates:
        media = await _extract_media_from_message(msg, allowed_kinds)
        if media is not None:
            return media
    return None


async def _find_recent_channel_media(
    interaction: discord.Interaction,
    allowed_kinds: tuple[str, ...],
) -> MediaData | None:
    """Busca el último archivo/imagen/video/audio reciente en el canal."""
    channel = getattr(interaction, "channel", None)
    history = getattr(channel, "history", None)
    if not callable(history):
        return None
    placeholder_id = getattr(getattr(interaction, "_placeholder_msg", None), "id", None)
    try:
        async for msg in history(limit=15):
            if is_baking_message(msg, placeholder_id=placeholder_id):
                continue
            media = await _extract_media_from_message(msg, allowed_kinds)
            if media is not None:
                return media
    except (discord.HTTPException, discord.Forbidden, AttributeError, TypeError):
        return None
    return None


async def resolve_media(
    interaction: discord.Interaction,
    archivo: discord.Attachment | None = None,
    url: str | None = None,
    *,
    allowed_kinds: tuple[str, ...] = ALL_MEDIA_KINDS,
    allow_avatar: bool = False,
    emoji: str | None = None,
) -> MediaData:
    """Resuelve la entrada desde emoji, adjunto, URL, historial reciente o avatar."""
    media: MediaData | None = None

    if emoji:
        parsed = parse_custom_emoji(emoji)
        if not parsed:
            raise MediaError(
                "Usa un emoji personalizado de Discord (`<:nombre:id>` o `<a:nombre:id>`) "
                "o adjunta una imagen."
            )
        emoji_id, cdn_url, is_anim = parsed
        media = await fetch_url_media(cdn_url, timeout=20.0)
        if is_anim and media.kind == "image" and _is_animated_bytes(media.data):
            media = MediaData(media.data, f"emoji_{emoji_id}.gif", "gif")
    elif archivo is not None:
        if getattr(archivo, "size", 0) and archivo.size > MAX_INPUT_BYTES:
            mb = MAX_INPUT_BYTES // (1024 * 1024)
            raise MediaError(f"El archivo adjunto supera el máximo de {mb} MiB.")
        try:
            raw = await archivo.read()
        except Exception:
            raise MediaError("No se pudo leer el archivo adjunto.") from None
        if not raw:
            raise MediaError("El archivo adjunto está vacío.")
        kind, ext = detect_media_kind(
            raw,
            getattr(archivo, "filename", "media"),
            getattr(archivo, "content_type", "") or "",
        )
        media = MediaData(raw, _safe_filename(getattr(archivo, "filename", "media"), ext, "media"), kind)
    elif url:
        clean_url = str(url).strip()
        parsed_emoji = parse_custom_emoji(clean_url)
        if parsed_emoji and ("image" in allowed_kinds or "gif" in allowed_kinds):
            emoji_id, cdn_url, is_anim = parsed_emoji
            media = await fetch_url_media(cdn_url, timeout=20.0)
            if is_anim and media.kind == "image" and _is_animated_bytes(media.data):
                media = MediaData(media.data, f"emoji_{emoji_id}.gif", "gif")
        elif allow_avatar and "image" in allowed_kinds and (
            _MEDIA_USER_MENTION_RE.match(clean_url)
            or (clean_url.isdigit() and 17 <= len(clean_url) <= 20)
        ):
            target_user = await _resolve_user_from_token(interaction, clean_url)
            if target_user is not None:
                media = await _fetch_user_avatar_media(target_user, allowed_kinds)
            if media is None:
                raise MediaError("No se pudo obtener el avatar de ese usuario.")
        else:
            media = await fetch_url_media(clean_url)
    else:
        src_msg = getattr(interaction, "_message", None)
        reply_msg = await _resolve_reply_message(interaction)
        if src_msg is not None:
            media = await _extract_media_from_message(src_msg, allowed_kinds)
        if media is None and reply_msg is not None:
            media = await _extract_media_from_message(reply_msg, allowed_kinds)
            # UX tipo NotSoBot: si respondes a un mensaje sin adjunto/imagen (solo texto),
            # usa inmediatamente el avatar del autor del mensaje respondido.
            if media is None and allow_avatar and "image" in allowed_kinds:
                reply_author = getattr(reply_msg, "author", None)
                if reply_author is not None:
                    media = await _fetch_user_avatar_media(reply_author, allowed_kinds)
        if media is None and reply_msg is None:
            media = await _find_recent_channel_media(interaction, allowed_kinds)
        if media is None and allow_avatar and "image" in allowed_kinds:
            fallback_user = (
                getattr(reply_msg, "author", None)
                if reply_msg is not None and getattr(reply_msg, "author", None) is not None
                else getattr(interaction, "user", None)
            )
            media = await _fetch_user_avatar_media(fallback_user, allowed_kinds)

    if media is None:
        raise MediaError(
            "No encontré ningún archivo multimedia. Adjunta un archivo, pasa una URL "
            "o responde tras enviar uno en el canal."
        )
    if media.kind not in allowed_kinds:
        raise MediaError(_kind_error_message(allowed_kinds))
    return media


# ---------------------------------------------------------------------------
# Subprocesos asíncronos (ffmpeg / ffprobe / magick / yt-dlp)
# ---------------------------------------------------------------------------


async def _run_proc(
    args: list[str],
    *,
    timeout: float = SUBPROCESS_TIMEOUT,
    cwd: str | None = None,
) -> tuple[bytes, bytes]:
    """Ejecuta un binario externo de forma asíncrona con timeout estricto."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
        )
    except FileNotFoundError:
        raise MediaError(f"No está disponible la herramienta del sistema `{Path(args[0]).name}`.") from None
    except OSError:
        raise MediaError("No se pudo iniciar el proceso multimedia.") from None

    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass
        raise MediaError("El procesamiento tardó demasiado y se canceló.") from None
    except BaseException:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                pass
        raise

    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="replace").strip()
        out_text = stdout.decode("utf-8", errors="replace").strip()
        detail_lines = err_text.splitlines() or out_text.splitlines()
        hint = detail_lines[-1][:180] if detail_lines else f"código {proc.returncode}"
        bin_name = Path(args[0]).name
        log.warning("media_fx_subprocess_failed bin=%s rc=%s hint=%s", bin_name, proc.returncode, hint)
        combined_detail = "\n".join(part for part in (err_text, out_text) if part)
        raise _SubprocessMediaError(
            f"Error al procesar con `{bin_name}`.",
            detail=combined_detail,
            returncode=proc.returncode,
            bin_name=bin_name,
        )
    return stdout, stderr


async def _detect_h264_encoder() -> str:
    global _H264_ENCODER_CACHE
    if _H264_ENCODER_CACHE is not None:
        return _H264_ENCODER_CACHE
    try:
        out, _ = await _run_proc([FFMPEG_BIN, "-hide_banner", "-encoders"], timeout=10.0)
        txt = out.decode("utf-8", errors="replace")
        if " libx264 " in txt:
            _H264_ENCODER_CACHE = "libx264"
        elif " libopenh264 " in txt:
            _H264_ENCODER_CACHE = "libopenh264"
        else:
            _H264_ENCODER_CACHE = "mpeg4"
    except MediaError:
        _H264_ENCODER_CACHE = "libopenh264"
    return _H264_ENCODER_CACHE


async def _h264_args(*, crf: int = 24, bitrate: str = "1200k", preset: str = "veryfast") -> list[str]:
    enc = await _detect_h264_encoder()
    if enc == "libx264":
        return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]
    if enc == "libopenh264":
        return ["-c:v", "libopenh264", "-b:v", bitrate]
    q = max(2, min(31, int(crf * 0.6)))
    return ["-c:v", "mpeg4", "-q:v", str(q)]


async def _has_magick_lqr() -> bool:
    global _MAGICK_LQR_CACHE
    if _MAGICK_LQR_CACHE is not None:
        return _MAGICK_LQR_CACHE
    if not Path(MAGICK_BIN).exists():
        _MAGICK_LQR_CACHE = False
        return False
    try:
        out, _ = await _run_proc([MAGICK_BIN, "--version"], timeout=10.0)
        txt = out.decode("utf-8", errors="replace").lower()
        _MAGICK_LQR_CACHE = "lqr" in txt
    except MediaError:
        _MAGICK_LQR_CACHE = False
    return _MAGICK_LQR_CACHE


async def _probe_media(path: Path) -> dict[str, object]:
    info: dict[str, object] = {
        "probed": False,
        "has_video": False,
        "has_audio": False,
        "width": 0,
        "height": 0,
        "duration": 0.0,
    }
    try:
        out, _ = await _run_proc(
            [
                FFPROBE_BIN,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,side_data_list:stream_tags=rotate:format=duration",
                "-of",
                "json",
                str(path),
            ],
            timeout=15.0,
        )
        data = json.loads(out.decode("utf-8", errors="replace") or "{}")
    except Exception:
        return info

    info["probed"] = True
    for stream in data.get("streams") or []:
        ctype = stream.get("codec_type")
        if ctype == "video":
            info["has_video"] = True
            w = int(stream.get("width") or info["width"] or 0)
            h = int(stream.get("height") or info["height"] or 0)
            rot = 0
            tags = stream.get("tags")
            if isinstance(tags, dict) and tags.get("rotate") is not None:
                try:
                    rot = int(round(float(tags["rotate"])))
                except (TypeError, ValueError):
                    rot = 0
            if not rot:
                for sd in stream.get("side_data_list") or ():
                    if isinstance(sd, dict) and sd.get("rotation") is not None:
                        try:
                            rot = int(round(float(sd["rotation"])))
                            break
                        except (TypeError, ValueError):
                            continue
            if abs(rot) % 180 == 90:
                w, h = h, w
            info["width"] = w
            info["height"] = h
        elif ctype == "audio":
            info["has_audio"] = True
    try:
        info["duration"] = float((data.get("format") or {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        info["duration"] = 0.0
    return info


def _atempo_chain(factor: float) -> str:
    parts: list[str] = []
    rem = float(factor)
    while rem > 2.0:
        parts.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        parts.append("atempo=0.5")
        rem /= 0.5
    parts.append(f"atempo={rem:.4f}")
    return ",".join(parts)


def _animated_webp_to_gif_bytes(raw: bytes) -> bytes:
    frames, durations, loop = _extract_gif_frames(raw)
    return _save_gif_frames(frames, durations, loop=loop)


def _open_static_image(raw: bytes) -> Image.Image:
    """Abre una imagen estática respetando la orientación EXIF de móviles."""
    im = Image.open(io.BytesIO(raw))
    im.load()
    if not getattr(im, "is_animated", False):
        im = ImageOps.exif_transpose(im)
    return im


async def _write_ffmpeg_input(media: MediaData, tmp: Path) -> Path:
    """Escribe el archivo de entrada para ffmpeg; convierte WebP/APNG/AVIF animado a GIF primero."""
    if media.kind == "gif" and media.ext != ".gif":
        gif_bytes = await asyncio.to_thread(_animated_webp_to_gif_bytes, media.data)
        src = tmp / "in.gif"
        src.write_bytes(gif_bytes)
        return src
    src = tmp / f"in{media.ext}"
    src.write_bytes(media.data)
    return src


async def _ensure_size_limit(media: MediaData, *, max_bytes: int = MAX_OUTPUT_BYTES) -> MediaData:
    """Garantiza que la salida no supere `max_bytes`, recomprimiendo si es necesario."""
    limit = max(256 * 1024, min(MAX_OUTPUT_BYTES, int(max_bytes)))
    if len(media.data) <= limit:
        return media

    limit_txt = _human_size(limit)
    safe_stem = _safe_stem(media.filename, "media")

    if media.kind == "image":
        def _shrink_img(raw: bytes) -> bytes:
            im = _open_static_image(raw)
            rgb = _flatten_rgb(im)
            for max_side, quality in ((1920, 82), (1440, 72), (1080, 60), (800, 48)):
                work = rgb.copy()
                work.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                work.save(buf, format="JPEG", quality=quality, optimize=True)
                if buf.tell() <= limit:
                    return buf.getvalue()
            raise MediaError(f"La imagen resultante supera el límite de {limit_txt} de Discord.")

        shrunk = await asyncio.to_thread(_shrink_img, media.data)
        return MediaData(shrunk, f"{safe_stem}.jpg", "image")

    with tempfile.TemporaryDirectory(prefix="nullrouter_fit_") as tmp_str:
        tmp = Path(tmp_str)
        src = await _write_ffmpeg_input(media, tmp)

        if media.kind == "video":
            probe = await _probe_media(src)
            has_audio = bool(probe.get("has_audio", True))
            audio_kbps = 96 if has_audio else 0
            audio_args = ["-c:a", "aac", "-b:a", f"{audio_kbps}k"] if has_audio else ["-an"]
            duration = float(probe.get("duration") or 0.0)
            presets: list[tuple[str, str, int]] = []
            # Compresión adaptativa al límite real del servidor (10 MiB / 50 MiB / 100 MiB)
            if duration > 0.5:
                target_total_kbps = int((limit * 0.88 * 8) / (duration * 1000))
                target_v_kbps = max(200, min(4800, target_total_kbps - audio_kbps))
                if target_v_kbps >= 1600:
                    smart_scale, smart_crf = "min(1280\\,iw):-2", 26
                elif target_v_kbps >= 750:
                    smart_scale, smart_crf = "min(854\\,iw):-2", 30
                else:
                    smart_scale, smart_crf = "min(640\\,iw):-2", 34
                presets.append((smart_scale, f"{target_v_kbps}k", smart_crf))
            presets.extend(
                [
                    ("min(1280\\,iw):-2", "1800k", 28),
                    ("min(854\\,iw):-2", "900k", 33),
                    ("min(640\\,iw):-2", "450k", 38),
                ]
            )
            for idx_p, (scale, br, crf) in enumerate(presets):
                dst = tmp / f"fit_{idx_p}_{crf}.mp4"
                vargs = await _h264_args(crf=crf, bitrate=br)
                maxrate_args = ["-maxrate", br, "-bufsize", br] if idx_p == 0 and duration > 0.5 else []
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-i",
                        str(src),
                        "-vf",
                        f"scale={scale},scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        *maxrate_args,
                        "-pix_fmt",
                        "yuv420p",
                        *audio_args,
                        "-movflags",
                        "+faststart",
                        str(dst),
                    ],
                    timeout=DOWNLOAD_TIMEOUT,
                )
                if dst.exists() and dst.stat().st_size <= limit:
                    return MediaData(dst.read_bytes(), f"{safe_stem}.mp4", "video")

        elif media.kind == "gif":
            for fps, width in ((10, 420), (8, 320), (6, 240)):
                dst = tmp / f"fit_{width}.gif"
                vf = (
                    f"fps={fps},scale=min({width}\\,iw):-1:flags=lanczos,"
                    "split[s0][s1];[s0]palettegen=max_colors=128[p];[s1][p]paletteuse"
                )
                await _run_proc(
                    [FFMPEG_BIN, "-y", "-i", str(src), "-vf", vf, str(dst)],
                    timeout=EFFECT_TIMEOUT,
                )
                if dst.exists() and dst.stat().st_size <= limit:
                    return MediaData(dst.read_bytes(), f"{safe_stem}.gif", "gif")

        elif media.kind == "audio":
            for br in ("128k", "96k", "64k"):
                dst = tmp / f"fit_{br}.mp3"
                await _run_proc(
                    [FFMPEG_BIN, "-y", "-i", str(src), "-vn", "-c:a", "libmp3lame", "-b:a", br, str(dst)],
                    timeout=SUBPROCESS_TIMEOUT,
                )
                if dst.exists() and dst.stat().st_size <= limit:
                    return MediaData(dst.read_bytes(), f"{safe_stem}.mp3", "audio")

    raise MediaError(f"El archivo resultante supera el límite de {limit_txt} de Discord.")


# ---------------------------------------------------------------------------
# Utilidades de Pillow (fuentes, wrapping, frames GIF, encoding)
# ---------------------------------------------------------------------------


def _load_font(size: int, *, style: str = "caption") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(12, int(size))
    if style == "meme":
        candidates = (
            "/usr/share/fonts/google-noto/NotoSans-CondensedBlack.ttf",
            "/usr/share/fonts/google-noto/NotoSans-ExtraCondensedBlack.ttf",
            "/usr/share/fonts/google-noto/NotoSans-Black.ttf",
            "/usr/share/fonts/msttcore/impact.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Bold.ttf",
        )
    else:
        candidates = (
            "/usr/share/fonts/google-noto/NotoSans-ExtraBold.ttf",
            "/usr/share/fonts/google-noto/NotoSans-Bold.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Bold.ttf",
            "/usr/share/fonts/gnu-free/FreeSansBold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, stroke_width: int = 0) -> int:
    if emoji_render.contains_emoji(text):
        return emoji_render.measure_text(draw, text, font, stroke_width=stroke_width)[0]
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return int(bbox[2] - bbox[0])


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    *,
    stroke_width: int = 0,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip() if current else word
        if _text_width(draw, trial, font, stroke_width) <= max_width:
            current = trial
            continue
        if current:
            lines.append(current)
            current = ""
        if _text_width(draw, word, font, stroke_width) <= max_width:
            current = word
            continue
        # Palabra más ancha que el lienzo: dividir respetando clústeres de emoji completos.
        units: list[str] = []
        for is_em, seg in emoji_render.split_emoji_runs(word):
            if is_em:
                units.append(seg)
            else:
                units.extend(list(seg))
        chunk = ""
        for unit in units:
            if chunk and _text_width(draw, chunk + unit, font, stroke_width) > max_width:
                lines.append(chunk)
                chunk = unit
            else:
                chunk += unit
        current = chunk
    if current:
        lines.append(current)
    return lines


def _extract_gif_frames(
    raw: bytes,
    *,
    max_frames: int = MAX_GIF_FRAMES,
) -> tuple[list[Image.Image], list[int], int]:
    """Extrae frames RGBA compuestos, duraciones en ms y `loop` de un GIF/WebP animado."""
    with Image.open(io.BytesIO(raw)) as im:
        loop = int(im.info.get("loop", 0) or 0)
        frames: list[Image.Image] = []
        durations: list[int] = []
        for frame in ImageSequence.Iterator(im):
            rgba = frame.convert("RGBA")
            dur = int(frame.info.get("duration", im.info.get("duration", 100)) or 100)
            frames.append(rgba)
            durations.append(max(20, min(5000, dur)))

    if not frames:
        raise MediaError("El GIF no contiene fotogramas válidos.")

    if len(frames) > max_frames:
        step = len(frames) / max_frames
        sampled_frames: list[Image.Image] = []
        sampled_durs: list[int] = []
        for i in range(max_frames):
            start = int(i * step)
            end = max(start + 1, int((i + 1) * step))
            sampled_frames.append(frames[start])
            sampled_durs.append(min(5000, sum(durations[start:end])))
        frames, durations = sampled_frames, sampled_durs

    return frames, durations, loop


def _rgba_to_gif_frame(
    frame: Image.Image,
    *,
    colors: int = 256,
    reserve_transparency: bool = False,
) -> tuple[Image.Image, bool]:
    """Convierte un frame RGBA a modo P preservando transparencia limpia si existe."""
    rgba = frame.convert("RGBA")
    alpha = rgba.getchannel("A")
    extrema = alpha.getextrema()
    has_transparency = bool(extrema and extrema[0] < 128)
    if not has_transparency and not reserve_transparency:
        pal = rgba.convert("RGB").quantize(colors=min(256, colors), method=Image.Quantize.MEDIANCUT)
        return pal, False

    max_c = max(2, min(255, colors - 1))
    rgb = rgba.convert("RGB")
    if has_transparency:
        opaque_mask = alpha.point(lambda a: 255 if a >= 128 else 0)
        stat = ImageStat.Stat(rgb, mask=opaque_mask)
        if stat.count and stat.count[0] > 0:
            fill_rgb = tuple(max(0, min(255, int(round(c)))) for c in stat.mean[:3])
        else:
            fill_rgb = (128, 128, 128)
        rgb = Image.composite(rgb, Image.new("RGB", rgba.size, fill_rgb), opaque_mask)

    rgb_q = rgb.quantize(colors=max_c, method=Image.Quantize.MEDIANCUT)
    palette = rgb_q.getpalette() or []
    if len(palette) < 768:
        palette.extend([0] * (768 - len(palette)))
    rgb_q.putpalette(palette[:768])
    if has_transparency:
        trans_mask = alpha.point(lambda a: 255 if a < 128 else 0)
        rgb_q.paste(255, trans_mask)
    return rgb_q, has_transparency


def _save_gif_frames(
    frames: list[Image.Image],
    durations: list[int],
    *,
    loop: int = 0,
    colors: int = 256,
) -> bytes:
    rgba_frames = [f.convert("RGBA") for f in frames]
    any_trans = any(
        bool((extrema := f.getchannel("A").getextrema()) and extrema[0] < 128)
        for f in rgba_frames
    )
    pal_frames = [
        _rgba_to_gif_frame(f, colors=colors, reserve_transparency=any_trans)[0]
        for f in rgba_frames
    ]
    buf = io.BytesIO()
    save_kwargs: dict[str, object] = {
        "format": "GIF",
        "save_all": True,
        "append_images": pal_frames[1:],
        "duration": durations,
        "loop": loop,
        "disposal": 2,
        "optimize": False,
    }
    if any_trans:
        save_kwargs["transparency"] = 255
    pal_frames[0].save(buf, **save_kwargs)
    return buf.getvalue()


def _save_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _flatten_rgb(im: Image.Image, bg: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, bg)
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return im.convert("RGB")


# ---------------------------------------------------------------------------
# 1. /download
# ---------------------------------------------------------------------------


_YOUTUBE_HOSTS = frozenset({"youtube.com", "youtu.be", "youtube-nocookie.com"})

_YTDLP_YOUTUBE_PROFILES: tuple[list[str], ...] = (
    [],
    ["--extractor-args", "youtube:player_client=android,web_safari"],
    ["--extractor-args", "youtube:player_client=ios;formats=missing_pot"],
    ["--extractor-args", "youtube:player_client=tv,mweb"],
)


def _is_youtube_url(url: str) -> bool:
    host = (urlsplit(str(url or "")).hostname or "").strip().lower().rstrip(".")
    return any(host == dom or host.endswith(f".{dom}") for dom in _YOUTUBE_HOSTS)


def _classify_ytdlp_error(detail: str) -> tuple[str, bool]:
    """Clasifica la salida de error de `yt-dlp` en `(mensaje_español, es_reintentable)`."""
    low = str(detail or "").lower()
    if any(k in low for k in ("private video", "this video is private")):
        return "No se puede descargar: el video es privado.", False
    if any(k in low for k in ("confirm your age", "age-restricted", "inappropriate for some users")):
        return "No se puede descargar: el contenido tiene restricción de edad y requiere iniciar sesión.", False
    if any(
        k in low
        for k in (
            "members-only",
            "join this channel",
            "login required",
            "cookies are needed",
            "requires authentication",
            "please sign in",
            "not available to members",
        )
    ):
        return "No se puede descargar: el sitio requiere iniciar sesión o permisos de miembro.", False
    if any(
        k in low
        for k in (
            "video unavailable",
            "this video has been removed",
            "video is no longer available",
            "account associated with this video has been terminated",
            "copyright claim",
            "http error 404",
            "404: not found",
        )
    ):
        return "El video no está disponible o fue eliminado.", False
    if any(k in low for k in ("live event will begin", "is a live event", "live stream", "this live stream")):
        return "No se pueden descargar directos en vivo.", False
    if "unsupported url" in low:
        return "Esa URL no es compatible para descarga directa.", False
    if "larger than max-filesize" in low or "file is larger than max-filesize" in low:
        return "El archivo supera el tamaño máximo permitido para descarga (80 MiB).", False

    # Errores potencialmente transitorios o solucionables cambiando de cliente/perfil
    if any(
        k in low
        for k in (
            "http error 403",
            "403: forbidden",
            "sabr",
            "confirm you’re not a bot",
            "confirm you're not a bot",
            "sign in to confirm",
        )
    ):
        return (
            "El sitio bloqueó temporalmente la descarga (HTTP 403 / verificación antibot). "
            "Inténtalo de nuevo o con otro enlace."
        ), True
    if any(k in low for k in ("requested format is not available", "no video formats found")):
        return "No se encontró un formato descargable compatible para ese enlace.", True
    if any(k in low for k in ("http error 429", "429: too many requests", "rate limit")):
        return "El sitio limitó temporalmente las descargas (HTTP 429). Inténtalo en unos minutos.", True
    if any(k in low for k in ("timed out", "timeout", "connection reset", "unable to download")):
        return "No se pudo completar la descarga por un error temporal del servidor remoto. Inténtalo de nuevo.", True
    return "No se pudo descargar el archivo con `yt-dlp`. Comprueba que el enlace sea público y válido.", True


def _ytdlp_attempt_profiles(url: str) -> list[list[str]]:
    if _is_youtube_url(url):
        return [list(p) for p in _YTDLP_YOUTUBE_PROFILES]
    return [[]]


def _clear_dir_files(directory: Path) -> None:
    for p in directory.iterdir():
        if p.is_file():
            try:
                p.unlink()
            except OSError:
                pass


async def _extract_download_source(
    interaction: discord.Interaction,
    url: str | None,
) -> tuple[str | None, discord.Attachment | None]:
    """Obtiene una URL pública o adjunto multimedia desde `url`, el mensaje actual o el mensaje respondido."""
    raw = str(url or "").strip()
    if raw:
        m = URL_RE.search(raw)
        if m:
            return m.group(0).strip("|<>").rstrip(".,;:!?)]}>|"), None
        return raw.strip("|<>").rstrip(".,;:!?)]}>|"), None

    candidates = []
    src_msg = getattr(interaction, "_message", None)
    if src_msg is not None:
        candidates.append(src_msg)
    reply_msg = await _resolve_reply_message(interaction)
    if reply_msg is not None:
        candidates.append(reply_msg)

    fallback_att = None
    for msg in candidates:
        txt = str(getattr(msg, "content", "") or "")
        for cand in URL_RE.findall(txt):
            clean = cand.strip("|<>").rstrip(".,;:!?)]}>|")
            if clean:
                return clean, None
        for emb in getattr(msg, "embeds", None) or ():
            for emb_url in (
                getattr(emb, "url", None),
                getattr(getattr(emb, "video", None), "url", None),
                getattr(getattr(emb, "image", None), "url", None),
                getattr(getattr(emb, "thumbnail", None), "url", None),
            ):
                if isinstance(emb_url, str) and emb_url.strip().startswith(("http://", "https://")):
                    return emb_url.strip(), None
        if fallback_att is None:
            for att in getattr(msg, "attachments", None) or ():
                if _attachment_matches_kinds(att, ALL_MEDIA_KINDS):
                    fallback_att = att
                    break
    return None, fallback_att


async def fx_download(
    url: str,
    formato: str = "video",
    *,
    max_bytes: int = MAX_OUTPUT_BYTES,
) -> MediaData:
    """Descarga video/audio/gif desde una URL pública con `yt-dlp` adaptado al límite del servidor."""
    clean_url = await ensure_public_dns(url)
    fmt = formato.lower().strip()
    if fmt not in ("video", "audio", "gif"):
        raise MediaError("Formato no válido. Usa `video`, `audio` o `gif`.")

    target_limit = max(256 * 1024, min(MAX_OUTPUT_BYTES, int(max_bytes or MAX_OUTPUT_BYTES)))
    limit_mb = max(10, target_limit // (1024 * 1024))
    dl_max_mb = max(80, min(180, limit_mb * 2))
    pref_mb = max(35, min(120, int(limit_mb * 1.4)))

    with tempfile.TemporaryDirectory(prefix="nullrouter_dl_") as tmp_str:
        tmp = Path(tmp_str)
        out_tpl = str(tmp / "media.%(ext)s")
        base_args = [
            YTDLP_BIN,
            "--no-playlist",
            "--no-warnings",
            "--no-progress",
            "--no-exec",
            "--no-part",
            "--force-ipv4",
            "--retries",
            "2",
            "--fragment-retries",
            "2",
            "--restrict-filenames",
            "--max-filesize",
            f"{dl_max_mb}M",
        ]
        if YTDLP_JS_RUNTIME:
            base_args.extend(["--js-runtimes", YTDLP_JS_RUNTIME])
        base_args.extend(["-o", out_tpl])

        if fmt == "audio":
            fmt_args = [
                "-f",
                f"ba[ext=m4a][filesize<{pref_mb}M]/ba[filesize<{pref_mb}M]/ba/b[filesize<{pref_mb}M]/b",
                "-x",
                "--audio-format",
                "mp3",
                "--audio-quality",
                "192K",
            ]
        elif fmt == "gif":
            fmt_args = [
                "-f",
                f"bv*[vcodec^=avc1][filesize<{pref_mb}M]/b[ext=mp4][filesize<{pref_mb}M]/"
                f"bv*[ext=mp4][filesize<{pref_mb}M]/bv*[filesize<{pref_mb}M]/b[filesize<{pref_mb}M]/b",
                "--merge-output-format",
                "mp4",
            ]
        else:
            fmt_args = [
                "-f",
                f"bv*[vcodec^=avc1][filesize<{pref_mb}M]+ba[ext=m4a]/b[ext=mp4][filesize<{pref_mb}M]/"
                f"bv*[ext=mp4][filesize<{pref_mb}M]+ba[ext=m4a]/bv*[filesize<{pref_mb}M]+ba/"
                f"b[filesize<{pref_mb}M]/b[ext=mp4]/bv*+ba/b",
                "--merge-output-format",
                "mp4",
            ]

        profiles = _ytdlp_attempt_profiles(clean_url)
        files: list[Path] = []
        last_error_msg = "No se encontró ningún archivo descargable en esa URL."

        for idx, extra_args in enumerate(profiles):
            _clear_dir_files(tmp)
            cmd = [*base_args, *extra_args, *fmt_args, "--", clean_url]
            try:
                stdout, stderr = await _run_proc(cmd, timeout=DOWNLOAD_TIMEOUT, cwd=tmp_str)
            except _SubprocessMediaError as exc:
                msg, retryable = _classify_ytdlp_error(exc.detail)
                last_error_msg = msg
                if not retryable or idx == len(profiles) - 1:
                    raise MediaError(msg) from None
                log.info(
                    "media_fx_ytdlp_retrying attempt=%s/%s url=%s reason=%s",
                    idx + 1,
                    len(profiles),
                    clean_url[:80],
                    msg,
                )
                continue
            except MediaError:
                raise

            files = sorted(
                [
                    p
                    for p in tmp.iterdir()
                    if p.is_file() and not p.name.endswith((".part", ".ytdl")) and p.stat().st_size > 0
                ],
                key=lambda p: p.stat().st_size,
                reverse=True,
            )
            if files:
                break

            combined_out = (stdout + b"\n" + stderr).decode("utf-8", errors="replace")
            if combined_out.strip():
                msg, retryable = _classify_ytdlp_error(combined_out)
                last_error_msg = msg
                if not retryable or idx == len(profiles) - 1:
                    raise MediaError(msg)
            elif idx == len(profiles) - 1:
                raise MediaError(last_error_msg)

        if not files:
            raise MediaError(last_error_msg)
        downloaded = files[0]

        if fmt in ("video", "gif"):
            probe = await _probe_media(downloaded)
            if probe.get("probed") and not probe["has_video"]:
                raise MediaError(
                    "El enlace solo contiene audio (sin pista de video). Prueba con `formato: audio`."
                )
        else:
            probe = {"probed": False, "has_video": False, "has_audio": True}

        if fmt == "gif":
            gif_out = tmp / "download.gif"
            vf = (
                "fps=12,scale=min(480\\,iw):-1:flags=lanczos,"
                "split[s0][s1];[s0]palettegen=max_colors=128[p];[s1][p]paletteuse"
            )
            await _run_proc(
                [FFMPEG_BIN, "-y", "-t", "12", "-i", str(downloaded), "-vf", vf, str(gif_out)],
                timeout=EFFECT_TIMEOUT,
            )
            result = MediaData(gif_out.read_bytes(), "download.gif", "gif")
        elif fmt == "audio":
            if downloaded.suffix.lower() != ".mp3":
                mp3_out = tmp / "download.mp3"
                await _run_proc(
                    [FFMPEG_BIN, "-y", "-i", str(downloaded), "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(mp3_out)],
                    timeout=SUBPROCESS_TIMEOUT,
                )
                result = MediaData(mp3_out.read_bytes(), "download.mp3", "audio")
            else:
                result = MediaData(downloaded.read_bytes(), "download.mp3", "audio")
        else:
            if downloaded.suffix.lower() != ".mp4":
                mp4_out = tmp / "download.mp4"
                vargs = await _h264_args(crf=24, bitrate="1600k")
                audio_args = ["-c:a", "aac", "-b:a", "128k"] if probe.get("has_audio", True) else ["-an"]
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-i",
                        str(downloaded),
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        "-pix_fmt",
                        "yuv420p",
                        *audio_args,
                        "-movflags",
                        "+faststart",
                        str(mp4_out),
                    ],
                    timeout=DOWNLOAD_TIMEOUT,
                )
                result = MediaData(mp4_out.read_bytes(), "download.mp4", "video")
            else:
                result = MediaData(downloaded.read_bytes(), "download.mp4", "video")

    return await _ensure_size_limit(result, max_bytes=target_limit)


# ---------------------------------------------------------------------------
# 2. /caption
# ---------------------------------------------------------------------------


def _build_caption_header(width: int, text: str) -> Image.Image:
    clean = " ".join(str(text or "").split())[:300]
    if not clean:
        raise MediaError("Escribe el texto para el caption.")
    pad_x = max(12, int(width * 0.06))
    max_text_w = max(40, width - pad_x * 2)
    base_size = max(16, min(68, int(width * 0.085)))
    if len(clean) > 80:
        base_size = max(14, int(base_size * 0.78))

    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    font = _load_font(base_size, style="caption")
    lines = _wrap_text(probe, clean, font, max_text_w)
    # Reduce tamaño si excede demasiadas líneas
    while len(lines) > 5 and base_size > 14:
        base_size = max(14, int(base_size * 0.85))
        font = _load_font(base_size, style="caption")
        lines = _wrap_text(probe, clean, font, max_text_w)

    line_heights = []
    for ln in lines:
        _, lh = emoji_render.measure_text(probe, ln, font)
        line_heights.append(max(base_size, lh))
    spacing = max(4, int(base_size * 0.28))
    pad_y = max(12, int(base_size * 0.65))
    header_h = pad_y * 2 + sum(line_heights) + spacing * max(0, len(lines) - 1)

    header = Image.new("RGBA", (width, header_h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(header)
    ref_bbox = draw.textbbox((0, 0), "Ag", font=font)
    y = pad_y
    for ln, lh in zip(lines, line_heights):
        if emoji_render.contains_emoji(ln):
            tw, _ = emoji_render.measure_text(draw, ln, font)
            x = (width - tw) / 2
            emoji_render.draw_text(header, draw, (x, y - ref_bbox[1]), ln, font, (0, 0, 0, 255))
        else:
            bbox = draw.textbbox((0, 0), ln, font=font)
            tw = bbox[2] - bbox[0]
            x = (width - tw) / 2 - bbox[0]
            draw.text((x, y - bbox[1]), ln, font=font, fill=(0, 0, 0, 255))
        y += lh + spacing
    return header


def _caption_sync(media: MediaData, texto: str) -> MediaData:
    if media.kind == "gif":
        frames, durations, loop = _extract_gif_frames(media.data)
        w, h = frames[0].size
        header = _build_caption_header(w, texto)
        out_frames: list[Image.Image] = []
        for fr in frames:
            canvas = Image.new("RGBA", (w, header.height + h), (255, 255, 255, 255))
            canvas.paste(header, (0, 0))
            canvas.paste(fr, (0, header.height), fr)
            out_frames.append(canvas)
        return MediaData(_save_gif_frames(out_frames, durations, loop=loop), "caption.gif", "gif")

    rgba = _open_static_image(media.data).convert("RGBA")
    w, h = rgba.size
    header = _build_caption_header(w, texto)
    canvas = Image.new("RGBA", (w, header.height + h), (255, 255, 255, 255))
    canvas.paste(header, (0, 0))
    canvas.paste(rgba, (0, header.height), rgba)
    return MediaData(_save_png(canvas), "caption.png", "image")


async def fx_caption(media: MediaData, texto: str) -> MediaData:
    """Agrega una barra blanca superior con texto negro centrado sobre imagen o GIF."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/caption` solo admite imágenes o GIFs animados.")
    result = await asyncio.to_thread(_caption_sync, media, texto)
    return await _ensure_size_limit(result)


# ---------------------------------------------------------------------------
# 3. /convert
# ---------------------------------------------------------------------------


def _convert_image_sync(media: MediaData, target: str) -> MediaData:
    stem = _safe_stem(media.filename, "convert")
    if media.kind == "gif" and target == "webp":
        frames, durations, loop = _extract_gif_frames(media.data)
        buf = io.BytesIO()
        frames[0].save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=loop,
            quality=85,
        )
        return MediaData(buf.getvalue(), f"{stem}.webp", "gif")

    if target == "gif":
        if media.kind == "gif":
            frames, durations, loop = _extract_gif_frames(media.data)
            return MediaData(_save_gif_frames(frames, durations, loop=loop), f"{stem}.gif", "gif")
        frame = _open_static_image(media.data).convert("RGBA")
        return MediaData(_save_gif_frames([frame], [100], loop=0), f"{stem}.gif", "gif")

    im = _open_static_image(media.data)
    if target == "jpg":
        buf = io.BytesIO()
        _flatten_rgb(im).save(buf, format="JPEG", quality=92, optimize=True)
        return MediaData(buf.getvalue(), f"{stem}.jpg", "image")
    if target == "webp":
        buf = io.BytesIO()
        im.convert("RGBA").save(buf, format="WEBP", quality=90)
        return MediaData(buf.getvalue(), f"{stem}.webp", "image")
    buf = io.BytesIO()
    im.convert("RGBA").save(buf, format="PNG", optimize=True)
    return MediaData(buf.getvalue(), f"{stem}.png", "image")


async def fx_convert(media: MediaData, formato: str) -> MediaData:
    """Convierte entre formatos de imagen, GIF, video y audio."""
    target = formato.lower().strip()
    if target == "jpeg":
        target = "jpg"
    if target not in ("png", "jpg", "webp", "gif", "mp4", "mp3", "ogg", "wav"):
        raise MediaError("Formato destino no soportado.")

    stem = _safe_stem(media.filename, "convert")

    # Imagen/GIF -> imagen/GIF
    if media.kind in VISUAL_KINDS and target in ("png", "jpg", "webp", "gif"):
        res = await asyncio.to_thread(_convert_image_sync, media, target)
        return await _ensure_size_limit(res)

    # Audio -> formatos visuales no permitidos
    if media.kind == "audio" and target in ("png", "jpg", "webp", "gif", "mp4"):
        raise MediaError("No se puede convertir un archivo solo de audio a un formato visual.")

    # Imagen/GIF -> audio no permitido
    if media.kind in VISUAL_KINDS and target in ("mp3", "ogg", "wav"):
        raise MediaError("Necesitas un video o audio para convertir a ese formato de audio.")

    with tempfile.TemporaryDirectory(prefix="nullrouter_conv_") as tmp_str:
        tmp = Path(tmp_str)
        src = await _write_ffmpeg_input(media, tmp)
        dst = tmp / f"out.{target}"

        if target == "gif" and media.kind == "video":
            probe = await _probe_media(src)
            if probe.get("probed") and not probe["has_video"]:
                raise MediaError("Este archivo no contiene una pista de video válida.")
            vf = (
                "fps=12,scale=min(480\\,iw):-1:flags=lanczos,"
                "split[s0][s1];[s0]palettegen=max_colors=128[p];[s1][p]paletteuse"
            )
            await _run_proc(
                [FFMPEG_BIN, "-y", "-t", "15", "-i", str(src), "-vf", vf, str(dst)],
                timeout=EFFECT_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{stem}.gif", "gif"))

        if target in ("png", "jpg", "webp") and media.kind == "video":
            probe = await _probe_media(src)
            if probe.get("probed") and not probe["has_video"]:
                raise MediaError("Este archivo no contiene una pista de video válida.")
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-frames:v", "1", str(dst)],
                timeout=SUBPROCESS_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{stem}.{target}", "image"))

        if target == "mp4":
            vargs = await _h264_args(crf=23, bitrate="1500k")
            if media.kind == "image":
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-loop",
                        "1",
                        "-t",
                        "2",
                        "-i",
                        str(src),
                        "-vf",
                        "scale=min(1920\\,iw):-2,scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        str(dst),
                    ],
                    timeout=SUBPROCESS_TIMEOUT,
                )
            elif media.kind == "gif":
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-i",
                        str(src),
                        "-vf",
                        "scale=min(1920\\,iw):-2,scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        str(dst),
                    ],
                    timeout=EFFECT_TIMEOUT,
                )
            else:
                probe = await _probe_media(src)
                if probe.get("probed") and not probe["has_video"]:
                    raise MediaError("Este archivo solo contiene audio (no tiene pista de video).")
                audio_args = ["-c:a", "aac", "-b:a", "128k"] if probe.get("has_audio", True) else ["-an"]
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-i",
                        str(src),
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        "-pix_fmt",
                        "yuv420p",
                        *audio_args,
                        "-movflags",
                        "+faststart",
                        str(dst),
                    ],
                    timeout=DOWNLOAD_TIMEOUT,
                )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{stem}.mp4", "video"))

        if target in ("mp3", "ogg", "wav"):
            probe = await _probe_media(src)
            if media.kind == "video" and not probe["has_audio"]:
                raise MediaError("Este video no tiene pista de audio.")
            codec_args = {
                "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
                "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
                "wav": ["-c:a", "pcm_s16le"],
            }[target]
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-vn", *codec_args, str(dst)],
                timeout=SUBPROCESS_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{stem}.{target}", "audio"))

    raise MediaError("Combinación de conversión no soportada.")


# ---------------------------------------------------------------------------
# 4. /resize
# ---------------------------------------------------------------------------


def _clamp_dim(value: int) -> int:
    return max(16, min(2048, int(value)))


def _resize_visual_sync(media: MediaData, ancho: int, alto: int | None) -> MediaData:
    w = _clamp_dim(ancho)
    if media.kind == "gif":
        frames, durations, loop = _extract_gif_frames(media.data)
        orig_w, orig_h = frames[0].size
        h = _clamp_dim(alto) if alto is not None else _clamp_dim(round(orig_h * (w / max(1, orig_w))))
        resized = [f.resize((w, h), Image.Resampling.LANCZOS) for f in frames]
        return MediaData(_save_gif_frames(resized, durations, loop=loop), "resize.gif", "gif")

    rgba = _open_static_image(media.data).convert("RGBA")
    orig_w, orig_h = rgba.size
    h = _clamp_dim(alto) if alto is not None else _clamp_dim(round(orig_h * (w / max(1, orig_w))))
    out = rgba.resize((w, h), Image.Resampling.LANCZOS)
    return MediaData(_save_png(out), "resize.png", "image")


async def fx_resize(media: MediaData, ancho: int, alto: int | None = None) -> MediaData:
    """Redimensiona imagen, GIF o video (16..2048 px, preservando proporción si falta alto)."""
    if media.kind not in VISUAL_OR_VIDEO_KINDS:
        raise MediaError("`/resize` solo admite imágenes, GIFs o videos.")
    if media.kind in VISUAL_KINDS:
        res = await asyncio.to_thread(_resize_visual_sync, media, ancho, alto)
        return await _ensure_size_limit(res)

    w = _clamp_dim(ancho)
    w = max(16, (w // 2) * 2)
    with tempfile.TemporaryDirectory(prefix="nullrouter_res_") as tmp_str:
        tmp = Path(tmp_str)
        src = tmp / f"in{media.ext}"
        src.write_bytes(media.data)
        probe = await _probe_media(src)
        if probe.get("probed") and not probe["has_video"]:
            raise MediaError("Este archivo no contiene una pista de video válida.")
        if alto is not None:
            h = max(16, (_clamp_dim(alto) // 2) * 2)
            vf = f"scale={w}:{h}"
        else:
            ow, oh = int(probe["width"] or 0), int(probe["height"] or 0)
            if ow > 0 and oh > 0:
                h = max(16, (_clamp_dim(round(oh * (w / ow))) // 2) * 2)
                vf = f"scale={w}:{h}"
            else:
                vf = f"scale={w}:-2"
        dst = tmp / "resize.mp4"
        vargs = await _h264_args(crf=24, bitrate="1400k")
        audio_args = ["-c:a", "aac", "-b:a", "128k"] if probe["has_audio"] else ["-an"]
        await _run_proc(
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-vf",
                vf,
                *vargs,
                "-pix_fmt",
                "yuv420p",
                *audio_args,
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout=EFFECT_TIMEOUT,
        )
        return await _ensure_size_limit(MediaData(dst.read_bytes(), "resize.mp4", "video"))


# ---------------------------------------------------------------------------
# 5. /enlarge
# ---------------------------------------------------------------------------


def _enlarge_sync(media: MediaData, escala: int) -> MediaData:
    scale = max(2, min(4, int(escala)))
    if media.kind == "gif":
        frames, durations, loop = _extract_gif_frames(media.data)
        ow, oh = frames[0].size
        ratio = min(scale, MAX_STATIC_SIDE / max(ow, oh, 1))
        nw = max(16, min(MAX_STATIC_SIDE, round(ow * ratio)))
        nh = max(16, min(MAX_STATIC_SIDE, round(oh * ratio)))
        out = [f.resize((nw, nh), Image.Resampling.LANCZOS) for f in frames]
        return MediaData(_save_gif_frames(out, durations, loop=loop), "enlarge.gif", "gif")

    rgba = _open_static_image(media.data).convert("RGBA")
    ow, oh = rgba.size
    ratio = min(scale, MAX_STATIC_SIDE / max(ow, oh, 1))
    nw = max(16, min(MAX_STATIC_SIDE, round(ow * ratio)))
    nh = max(16, min(MAX_STATIC_SIDE, round(oh * ratio)))
    out = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    return MediaData(_save_png(out), "enlarge.png", "image")


async def fx_enlarge(media: MediaData, escala: int = 2) -> MediaData:
    """Amplía una imagen, GIF o emoji personalizado con filtro Lanczos (2x-4x)."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/enlarge` solo admite imágenes, GIFs o emojis personalizados.")
    res = await asyncio.to_thread(_enlarge_sync, media, escala)
    return await _ensure_size_limit(res)


# ---------------------------------------------------------------------------
# 6. /compress
# ---------------------------------------------------------------------------


def _compress_image_sync(media: MediaData, nivel: str) -> MediaData:
    im = _open_static_image(media.data)
    rgb = _flatten_rgb(im)
    w, h = rgb.size
    if nivel == "medio":
        rgb.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=45, optimize=True)
        return MediaData(buf.getvalue(), "compress.jpg", "image")

    if nivel == "alto":
        rgb.thumbnail((800, 800), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=16, optimize=True)
        return MediaData(buf.getvalue(), "compress.jpg", "image")

    # extremo: compresión destructiva cómica
    nw = max(64, min(320, int(w * 0.4)))
    nh = max(64, min(320, int(h * 0.4)))
    crunchy = rgb.resize((nw, nh), Image.Resampling.BILINEAR)
    for q in (5, 3):
        buf = io.BytesIO()
        crunchy.save(buf, format="JPEG", quality=q, subsampling=2)
        with Image.open(io.BytesIO(buf.getvalue())) as reloaded:
            crunchy = reloaded.convert("RGB")
    buf = io.BytesIO()
    crunchy.save(buf, format="JPEG", quality=3, subsampling=2)
    return MediaData(buf.getvalue(), "compress.jpg", "image")


async def fx_compress(media: MediaData, nivel: str = "alto") -> MediaData:
    """Comprime imagen, GIF o video en nivel `medio`, `alto` o `extremo`."""
    lvl = nivel.lower().strip()
    if lvl not in ("medio", "alto", "extremo"):
        raise MediaError("Nivel inválido. Usa `medio`, `alto` o `extremo`.")
    if media.kind not in VISUAL_OR_VIDEO_KINDS:
        raise MediaError("`/compress` solo admite imágenes, GIFs o videos.")

    if media.kind == "image":
        return await _ensure_size_limit(await asyncio.to_thread(_compress_image_sync, media, lvl))

    with tempfile.TemporaryDirectory(prefix="nullrouter_cmp_") as tmp_str:
        tmp = Path(tmp_str)
        src = await _write_ffmpeg_input(media, tmp)

        if media.kind == "gif":
            fps, width, colors = {
                "medio": (12, 420, 128),
                "alto": (8, 300, 64),
                "extremo": (6, 180, 16),
            }[lvl]
            dst = tmp / "compress.gif"
            vf = (
                f"fps={fps},scale=min({width}\\,iw):-1:flags=bilinear,"
                f"split[s0][s1];[s0]palettegen=max_colors={colors}[p];[s1][p]paletteuse"
            )
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-vf", vf, str(dst)],
                timeout=EFFECT_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), "compress.gif", "gif"))

        # video
        probe = await _probe_media(src)
        if probe.get("probed") and not probe["has_video"]:
            raise MediaError("Este archivo no contiene una pista de video válida.")
        cfg = {
            "medio": ("min(720\\,iw):-2", 30, "700k", "96k", None),
            "alto": ("min(480\\,iw):-2", 38, "280k", "48k", None),
            "extremo": ("min(240\\,iw):-2", 46, "90k", "24k", "12"),
        }[lvl]
        scale, crf, bitrate, abr, fps_cap = cfg
        vf = f"scale={scale},scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if fps_cap:
            vf = f"fps={fps_cap},{vf}"
        dst = tmp / "compress.mp4"
        vargs = await _h264_args(crf=crf, bitrate=bitrate, preset="ultrafast" if lvl == "extremo" else "veryfast")
        audio_args = ["-c:a", "aac", "-b:a", abr] if probe["has_audio"] else ["-an"]
        await _run_proc(
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-vf",
                vf,
                *vargs,
                "-pix_fmt",
                "yuv420p",
                *audio_args,
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout=DOWNLOAD_TIMEOUT,
        )
        return await _ensure_size_limit(MediaData(dst.read_bytes(), "compress.mp4", "video"))


# ---------------------------------------------------------------------------
# 7. /meme
# ---------------------------------------------------------------------------


def _draw_meme_overlay(base: Image.Image, arriba: str, abajo: str | None) -> Image.Image:
    im = base.convert("RGBA").copy()
    w, h = im.size
    draw = ImageDraw.Draw(im)
    max_w = max(40, int(w * 0.92))
    margin_y = max(8, int(h * 0.03))

    def _fit_block(raw_text: str) -> tuple[list[str], ImageFont.ImageFont, int]:
        text = " ".join(str(raw_text or "").split()).upper()[:220]
        if not text:
            return [], _load_font(20, style="meme"), 2
        size = max(18, min(96, int(w * 0.11)))
        while size >= 14:
            font = _load_font(size, style="meme")
            stroke = max(2, int(size * 0.08))
            lines = _wrap_text(draw, text, font, max_w, stroke_width=stroke)
            est_h = len(lines) * int(size * 1.15)
            if len(lines) <= 3 and est_h <= h * 0.38:
                return lines, font, stroke
            size = int(size * 0.85)
        font = _load_font(14, style="meme")
        return _wrap_text(draw, text, font, max_w, stroke_width=2), font, 2

    top_lines, top_font, top_stroke = _fit_block(arriba)
    top_ref = draw.textbbox((0, 0), "Ag", font=top_font, stroke_width=top_stroke)
    y = margin_y
    for ln in top_lines:
        if emoji_render.contains_emoji(ln):
            tw, th = emoji_render.measure_text(draw, ln, top_font, stroke_width=top_stroke)
            x = (w - tw) / 2
            emoji_render.draw_text(
                im,
                draw,
                (x, y - top_ref[1]),
                ln,
                top_font,
                (255, 255, 255, 255),
                stroke_width=top_stroke,
                stroke_fill=(0, 0, 0, 255),
            )
        else:
            bbox = draw.textbbox((0, 0), ln, font=top_font, stroke_width=top_stroke)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            x = (w - tw) / 2 - bbox[0]
            draw.text(
                (x, y - bbox[1]),
                ln,
                font=top_font,
                fill=(255, 255, 255, 255),
                stroke_width=top_stroke,
                stroke_fill=(0, 0, 0, 255),
            )
        y += th + max(4, int(th * 0.14))

    if abajo:
        bot_lines, bot_font, bot_stroke = _fit_block(abajo)
        bot_ref = draw.textbbox((0, 0), "Ag", font=bot_font, stroke_width=bot_stroke)
        heights = []
        for ln in bot_lines:
            _, th = emoji_render.measure_text(draw, ln, bot_font, stroke_width=bot_stroke)
            heights.append(th)
        gap = max(4, int((heights[0] if heights else 16) * 0.14))
        total_h = sum(heights) + gap * max(0, len(heights) - 1)
        y = max(margin_y, h - margin_y - total_h)
        for ln, th in zip(bot_lines, heights):
            if emoji_render.contains_emoji(ln):
                tw, _ = emoji_render.measure_text(draw, ln, bot_font, stroke_width=bot_stroke)
                x = (w - tw) / 2
                emoji_render.draw_text(
                    im,
                    draw,
                    (x, y - bot_ref[1]),
                    ln,
                    bot_font,
                    (255, 255, 255, 255),
                    stroke_width=bot_stroke,
                    stroke_fill=(0, 0, 0, 255),
                )
            else:
                bbox = draw.textbbox((0, 0), ln, font=bot_font, stroke_width=bot_stroke)
                tw = bbox[2] - bbox[0]
                x = (w - tw) / 2 - bbox[0]
                draw.text(
                    (x, y - bbox[1]),
                    ln,
                    font=bot_font,
                    fill=(255, 255, 255, 255),
                    stroke_width=bot_stroke,
                    stroke_fill=(0, 0, 0, 255),
                )
            y += th + gap
    return im


def _meme_sync(media: MediaData, arriba: str, abajo: str | None) -> MediaData:
    if not str(arriba or "").strip() and not str(abajo or "").strip():
        raise MediaError("Escribe al menos un texto para el meme.")
    if media.kind == "gif":
        frames, durations, loop = _extract_gif_frames(media.data)
        out = [_draw_meme_overlay(f, arriba, abajo) for f in frames]
        return MediaData(_save_gif_frames(out, durations, loop=loop), "meme.gif", "gif")
    out = _draw_meme_overlay(_open_static_image(media.data), arriba, abajo)
    return MediaData(_save_png(out), "meme.png", "image")


async def fx_meme(media: MediaData, arriba: str, abajo: str | None = None) -> MediaData:
    """Superpone texto estilo Impact (blanco con borde negro) arriba y abajo."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/meme` solo admite imágenes o GIFs animados.")
    res = await asyncio.to_thread(_meme_sync, media, arriba, abajo)
    return await _ensure_size_limit(res)


# ---------------------------------------------------------------------------
# 8. /magik y 9. /gmagik
# ---------------------------------------------------------------------------


def _magik_pillow_warp(im: Image.Image, strength: float, phase: float = 0.0) -> Image.Image:
    """Fallback puro con Pillow (`MESH` warp sinusoidal) si falta liblqr."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    cols, rows = 8, 8
    amp_x = w * 0.045 * strength
    amp_y = h * 0.045 * strength

    def _pt(ix: int, iy: int) -> tuple[float, float]:
        x = w * ix / cols
        y = h * iy / rows
        if ix in (0, cols) or iy in (0, rows):
            return x, y
        dx = math.sin(iy * 1.15 + phase) * amp_x + math.cos(ix * 1.4 - phase) * amp_x * 0.5
        dy = math.cos(ix * 1.15 + phase) * amp_y + math.sin(iy * 1.4 + phase) * amp_y * 0.5
        return max(0.0, min(float(w), x + dx)), max(0.0, min(float(h), y + dy))

    mesh = []
    for iy in range(rows):
        for ix in range(cols):
            x0, y0 = int(w * ix / cols), int(h * iy / rows)
            x1, y1 = int(w * (ix + 1) / cols), int(h * (iy + 1) / rows)
            p00 = _pt(ix, iy)
            p01 = _pt(ix, iy + 1)
            p11 = _pt(ix + 1, iy + 1)
            p10 = _pt(ix + 1, iy)
            mesh.append(((x0, y0, x1, y1), (*p00, *p01, *p11, *p10)))
    return rgba.transform((w, h), Image.Transform.MESH, mesh, resample=Image.Resampling.BILINEAR)


def _cap_visual_for_magik(raw: bytes, *, is_gif: bool, max_side: int = 640) -> tuple[bytes, int, int]:
    if is_gif:
        frames, durations, loop = _extract_gif_frames(raw, max_frames=32)
        ow, oh = frames[0].size
        scale = min(1.0, max_side / max(ow, oh, 1))
        nw, nh = max(32, round(ow * scale)), max(32, round(oh * scale))
        if scale < 1.0:
            frames = [f.resize((nw, nh), Image.Resampling.LANCZOS) for f in frames]
        return _save_gif_frames(frames, durations, loop=loop), nw, nh

    rgba = _open_static_image(raw).convert("RGBA")
    ow, oh = rgba.size
    scale = min(1.0, max_side / max(ow, oh, 1))
    nw, nh = max(32, round(ow * scale)), max(32, round(oh * scale))
    if scale < 1.0:
        rgba = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    return _save_png(rgba), nw, nh


async def fx_magik(media: MediaData, intensidad: int = 3) -> MediaData:
    """Aplica liquid-rescale real con ImageMagick (`-liquid-rescale`) o fallback Pillow."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/magik` solo admite imágenes o GIFs animados.")
    level = max(1, min(5, int(intensidad)))
    shrink_pct = {1: 72, 2: 62, 3: 50, 4: 40, 5: 32}[level]
    is_gif = media.kind == "gif"
    prepped, w, h = await asyncio.to_thread(
        _cap_visual_for_magik, media.data, is_gif=is_gif, max_side=400 if is_gif else 640
    )

    if await _has_magick_lqr():
        with tempfile.TemporaryDirectory(prefix="nullrouter_magik_") as tmp_str:
            tmp = Path(tmp_str)
            ext = ".gif" if is_gif else ".png"
            src = tmp / f"in{ext}"
            dst = tmp / f"out{ext}"
            src.write_bytes(prepped)
            if is_gif:
                cmd = [
                    MAGICK_BIN,
                    str(src),
                    "-coalesce",
                    "-liquid-rescale",
                    f"{shrink_pct}%x{shrink_pct}%!",
                    "-resize",
                    f"{w}x{h}!",
                    "-layers",
                    "Optimize",
                    str(dst),
                ]
            else:
                cmd = [
                    MAGICK_BIN,
                    str(src),
                    "-liquid-rescale",
                    f"{shrink_pct}%x{shrink_pct}%!",
                    "-liquid-rescale",
                    f"{w}x{h}!",
                    "-resize",
                    f"{w}x{h}!",
                    str(dst),
                ]
            try:
                await _run_proc(cmd, timeout=EFFECT_TIMEOUT)
                return await _ensure_size_limit(MediaData(dst.read_bytes(), f"magik{ext}", media.kind))
            except MediaError:
                log.warning("magick liquid-rescale falló; usando fallback Pillow")

    # Fallback Pillow
    def _fallback() -> MediaData:
        strength = 0.6 + level * 0.35
        if is_gif:
            frames, durations, loop = _extract_gif_frames(prepped, max_frames=32)
            out = [_magik_pillow_warp(f, strength, phase=i * 0.35) for i, f in enumerate(frames)]
            return MediaData(_save_gif_frames(out, durations, loop=loop), "magik.gif", "gif")
        with Image.open(io.BytesIO(prepped)) as im:
            out = _magik_pillow_warp(im, strength)
        return MediaData(_save_png(out), "magik.png", "image")

    return await _ensure_size_limit(await asyncio.to_thread(_fallback))


async def fx_gmagik(media: MediaData, intensidad: int = 3) -> MediaData:
    """Genera un GIF animado de distorsión liquid-rescale progresiva (8-12 frames o GIF)."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/gmagik` solo admite imágenes o GIFs animados.")
    level = max(1, min(5, int(intensidad)))

    if media.kind == "gif":
        res = await fx_magik(media, intensidad=level)
        return MediaData(res.data, "gmagik.gif", "gif")

    # Imagen estática -> 10 frames progresivos con distorsión creciente y vuelta suave
    prepped, w, h = await asyncio.to_thread(_cap_visual_for_magik, media.data, is_gif=False, max_side=360)
    min_pct = {1: 68, 2: 58, 3: 48, 4: 38, 5: 30}[level]
    # 10 pasos progresivos (ida y vuelta suave)
    steps = [92, 82, 72, 62, 52, 42, 52, 64, 76, 86]
    pcts = [max(min_pct, int(min_pct + (s - 42) * (94 - min_pct) / 50)) for s in steps]

    if await _has_magick_lqr():
        with tempfile.TemporaryDirectory(prefix="nullrouter_gmagik_") as tmp_str:
            tmp = Path(tmp_str)
            src = tmp / "in.png"
            src.write_bytes(prepped)
            sem = asyncio.Semaphore(4)

            async def _make_frame(idx: int, pct: int) -> Path:
                out_p = tmp / f"f_{idx:02d}.png"
                async with sem:
                    await _run_proc(
                        [
                            MAGICK_BIN,
                            str(src),
                            "-liquid-rescale",
                            f"{pct}%x{pct}%!",
                            "-resize",
                            f"{w}x{h}!",
                            str(out_p),
                        ],
                        timeout=EFFECT_TIMEOUT,
                    )
                return out_p

            tasks = [asyncio.create_task(_make_frame(i, p)) for i, p in enumerate(pcts)]
            try:
                paths = await asyncio.gather(*tasks)

                def _assemble() -> bytes:
                    frames = []
                    for p in paths:
                        with Image.open(p) as im:
                            frames.append(im.convert("RGBA"))
                    return _save_gif_frames(frames, [90] * len(frames), loop=0)

                gif_bytes = await asyncio.to_thread(_assemble)
                return await _ensure_size_limit(MediaData(gif_bytes, "gmagik.gif", "gif"))
            except MediaError:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                log.warning("magick gmagik falló; usando fallback Pillow")
            except BaseException:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise

    def _fallback_gif() -> MediaData:
        with Image.open(io.BytesIO(prepped)) as im:
            base = im.convert("RGBA")
        frames = []
        n_frames = 10
        for i in range(n_frames):
            t = math.sin(math.pi * i / (n_frames - 1))
            s = (0.35 + level * 0.3) * (0.3 + 0.9 * t)
            frames.append(_magik_pillow_warp(base, s, phase=i * 0.5))
        return MediaData(_save_gif_frames(frames, [90] * n_frames, loop=0), "gmagik.gif", "gif")

    return await _ensure_size_limit(await asyncio.to_thread(_fallback_gif))


# ---------------------------------------------------------------------------
# 10. /implosion y 11. /explosion
# ---------------------------------------------------------------------------


def _radial_warp_pillow(im: Image.Image, strength: float) -> Image.Image:
    """Fallback Pillow para implosión (+strength) / explosión (-strength)."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    cx, cy = w / 2.0, h / 2.0
    max_r = math.hypot(cx, cy) or 1.0
    cols, rows = 10, 10

    def _pt(ix: int, iy: int) -> tuple[float, float]:
        x = w * ix / cols
        y = h * iy / rows
        if ix in (0, cols) or iy in (0, rows):
            return x, y
        dx, dy = x - cx, y - cy
        r = math.hypot(dx, dy) / max_r
        if r <= 1e-6:
            return x, y
        factor = math.pow(r, 1.0 - max(-0.85, min(0.85, strength * 0.4))) / r
        nx = cx + dx * factor
        ny = cy + dy * factor
        return max(0.0, min(float(w), nx)), max(0.0, min(float(h), ny))

    mesh = []
    for iy in range(rows):
        for ix in range(cols):
            x0, y0 = int(w * ix / cols), int(h * iy / rows)
            x1, y1 = int(w * (ix + 1) / cols), int(h * (iy + 1) / rows)
            mesh.append(
                ((x0, y0, x1, y1), (*_pt(ix, iy), *_pt(ix, iy + 1), *_pt(ix + 1, iy + 1), *_pt(ix + 1, iy)))
            )
    return rgba.transform((w, h), Image.Transform.MESH, mesh, resample=Image.Resampling.BILINEAR)


async def _run_implode(media: MediaData, signed_strength: float, out_stem: str) -> MediaData:
    if media.kind not in VISUAL_KINDS:
        raise MediaError(f"`/{out_stem}` solo admite imágenes o GIFs animados.")
    is_gif = media.kind == "gif"
    ext = ".gif" if is_gif else ".png"

    if Path(MAGICK_BIN).exists():
        with tempfile.TemporaryDirectory(prefix=f"nullrouter_{out_stem}_") as tmp_str:
            tmp = Path(tmp_str)
            if is_gif and media.ext != ".gif":
                src = tmp / "in.gif"
                src.write_bytes(await asyncio.to_thread(_animated_webp_to_gif_bytes, media.data))
            else:
                src = tmp / f"in{media.ext}"
                src.write_bytes(media.data)
            dst = tmp / f"{out_stem}{ext}"
            val = f"{signed_strength:.2f}"
            if is_gif:
                cmd = [MAGICK_BIN, str(src), "-coalesce", "-implode", val, "-layers", "Optimize", str(dst)]
            else:
                cmd = [MAGICK_BIN, str(src), "-auto-orient", "-implode", val, str(dst)]
            try:
                await _run_proc(cmd, timeout=EFFECT_TIMEOUT)
                return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{out_stem}{ext}", media.kind))
            except MediaError:
                log.warning("magick -implode falló; usando fallback Pillow")

    def _fallback() -> MediaData:
        if is_gif:
            frames, durations, loop = _extract_gif_frames(media.data)
            out = [_radial_warp_pillow(f, signed_strength) for f in frames]
            return MediaData(_save_gif_frames(out, durations, loop=loop), f"{out_stem}.gif", "gif")
        out = _radial_warp_pillow(_open_static_image(media.data), signed_strength)
        return MediaData(_save_png(out), f"{out_stem}.png", "image")

    return await _ensure_size_limit(await asyncio.to_thread(_fallback))


async def fx_implosion(media: MediaData, fuerza: float = 0.8) -> MediaData:
    """Aplica implosión hacia el centro (`magick -implode +<fuerza>`)."""
    val = max(0.2, min(2.0, float(fuerza)))
    return await _run_implode(media, +val, "implosion")


async def fx_explosion(media: MediaData, fuerza: float = 0.8) -> MediaData:
    """Aplica explosión desde el centro (`magick -implode -<fuerza>`)."""
    val = max(0.2, min(2.0, float(fuerza)))
    return await _run_implode(media, -val, "explosion")


# ---------------------------------------------------------------------------
# 12. /spin
# ---------------------------------------------------------------------------


def _prepare_spin_canvas(rgba: Image.Image, canvas_side: int | None = None) -> tuple[Image.Image, int]:
    side = min(320, max(64, max(rgba.size)))
    fitted = rgba.copy()
    fitted.thumbnail((side, side), Image.Resampling.LANCZOS)
    diag = int(math.ceil(math.hypot(fitted.width, fitted.height)))
    target_side = canvas_side if canvas_side is not None else min(360, max(side, diag))
    if diag > target_side:
        scale = target_side / diag
        fitted = fitted.resize(
            (max(1, round(fitted.width * scale)), max(1, round(fitted.height * scale))),
            Image.Resampling.LANCZOS,
        )
    base = Image.new("RGBA", (target_side, target_side), (0, 0, 0, 0))
    base.paste(fitted, ((target_side - fitted.width) // 2, (target_side - fitted.height) // 2), fitted)
    return base, target_side


def _spin_sync(media: MediaData, velocidad: str) -> MediaData:
    delay = {"lento": 75, "normal": 40, "rapido": 20}[velocidad]
    if media.kind == "gif":
        src_frames, _, _ = _extract_gif_frames(media.data, max_frames=48)
        first_base, canvas_side = _prepare_spin_canvas(src_frames[0])
        prepared = [first_base]
        for fr in src_frames[1:]:
            b, _ = _prepare_spin_canvas(fr, canvas_side=canvas_side)
            prepared.append(b)
        n_frames = max(24, min(48, len(prepared)))
        frames = [
            prepared[i % len(prepared)].rotate(
                -(360.0 * i / n_frames),
                resample=Image.Resampling.BICUBIC,
                expand=False,
            )
            for i in range(n_frames)
        ]
        return MediaData(_save_gif_frames(frames, [delay] * n_frames, loop=0), "spin.gif", "gif")

    base, _ = _prepare_spin_canvas(_open_static_image(media.data).convert("RGBA"))

    n_frames = 24
    frames = [
        base.rotate(-(360.0 * i / n_frames), resample=Image.Resampling.BICUBIC, expand=False)
        for i in range(n_frames)
    ]
    return MediaData(_save_gif_frames(frames, [delay] * n_frames, loop=0), "spin.gif", "gif")


async def fx_spin(media: MediaData, velocidad: str = "normal") -> MediaData:
    """Convierte una imagen en un GIF giratorio en bucle suave."""
    vel = velocidad.lower().strip()
    if vel not in ("normal", "rapido", "lento"):
        raise MediaError("Velocidad inválida. Usa `normal`, `rapido` o `lento`.")
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/spin` solo admite imágenes o GIFs.")
    res = await asyncio.to_thread(_spin_sync, media, vel)
    return await _ensure_size_limit(res)


# ---------------------------------------------------------------------------
# 13. /deepfry
# ---------------------------------------------------------------------------


def _deepfry_frame(im: Image.Image, level: int) -> Image.Image:
    rgb = _flatten_rgb(im)
    sat = {1: 2.6, 2: 3.8, 3: 5.2}[level]
    con = {1: 1.9, 2: 2.7, 3: 3.6}[level]
    shp = {1: 3.2, 2: 5.0, 3: 7.5}[level]
    jpg_q = {1: 18, 2: 9, 3: 4}[level]
    passes = level

    out = ImageEnhance.Color(rgb).enhance(sat)
    out = ImageEnhance.Contrast(out).enhance(con)
    out = ImageEnhance.Sharpness(out).enhance(shp)
    # Tinte cálido saturado + enfoque agresivo
    warm = Image.new("RGB", out.size, (255, 110, 20))
    out = ImageChops.blend(out, warm, 0.12 + 0.06 * level)
    out = out.filter(ImageFilter.UnsharpMask(radius=2, percent=180 + level * 60, threshold=1))

    for _ in range(passes):
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=jpg_q, subsampling=2)
        with Image.open(io.BytesIO(buf.getvalue())) as reloaded:
            out = reloaded.convert("RGB")
    return out


def _deepfry_sync(media: MediaData, intensidad: int) -> MediaData:
    level = max(1, min(3, int(intensidad)))
    if media.kind == "gif":
        frames, durations, loop = _extract_gif_frames(media.data, max_frames=80)
        fried = [_deepfry_frame(f, level).convert("RGBA") for f in frames]
        return MediaData(_save_gif_frames(fried, durations, loop=loop), "deepfry.gif", "gif")

    fried = _deepfry_frame(_open_static_image(media.data), level)
    buf = io.BytesIO()
    fried.save(buf, format="JPEG", quality=max(4, 20 - level * 5), subsampling=2)
    return MediaData(buf.getvalue(), "deepfry.jpg", "image")


async def fx_deepfry(media: MediaData, intensidad: int = 2) -> MediaData:
    """Aplica efecto deepfry extremo (saturación, contraste, nitidez y ruido JPEG)."""
    if media.kind not in VISUAL_KINDS:
        raise MediaError("`/deepfry` solo admite imágenes o GIFs animados.")
    res = await asyncio.to_thread(_deepfry_sync, media, intensidad)
    return await _ensure_size_limit(res)


# ---------------------------------------------------------------------------
# 14. /reverse
# ---------------------------------------------------------------------------


def _reverse_gif_sync(media: MediaData) -> MediaData:
    frames, durations, loop = _extract_gif_frames(media.data)
    frames.reverse()
    durations.reverse()
    return MediaData(_save_gif_frames(frames, durations, loop=loop), "reverse.gif", "gif")


async def fx_reverse(media: MediaData) -> MediaData:
    """Invierte la reproducción de un GIF animado, video (con audio) o audio."""
    if media.kind not in ANIMATED_OR_AV_KINDS:
        raise MediaError("Solo se pueden invertir GIFs animados, videos o audios.")

    if media.kind == "gif":
        return await _ensure_size_limit(await asyncio.to_thread(_reverse_gif_sync, media))

    with tempfile.TemporaryDirectory(prefix="nullrouter_rev_") as tmp_str:
        tmp = Path(tmp_str)
        src = tmp / f"in{media.ext}"
        src.write_bytes(media.data)

        if media.kind == "audio":
            dst = tmp / "reverse.mp3"
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-af", "areverse", "-c:a", "libmp3lame", "-b:a", "192k", str(dst)],
                timeout=SUBPROCESS_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), "reverse.mp3", "audio"))

        probe = await _probe_media(src)
        if probe.get("probed") and not probe["has_video"]:
            raise MediaError("Este archivo no contiene una pista de video válida.")
        duration = float(probe.get("duration") or 0.0)
        if duration > MAX_REVERSE_VIDEO_SECONDS:
            raise MediaError(
                f"El video dura {int(round(duration))} s y el máximo para `/reverse` es de "
                f"{int(MAX_REVERSE_VIDEO_SECONDS)} segundos."
            )
        dst = tmp / "reverse.mp4"
        vargs = await _h264_args(crf=24, bitrate="1500k")
        audio_args = ["-af", "areverse", "-c:a", "aac", "-b:a", "128k"] if probe["has_audio"] else ["-an"]
        await _run_proc(
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-vf",
                "reverse,scale=trunc(iw/2)*2:trunc(ih/2)*2",
                *vargs,
                "-pix_fmt",
                "yuv420p",
                *audio_args,
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout=DOWNLOAD_TIMEOUT,
        )
        return await _ensure_size_limit(MediaData(dst.read_bytes(), "reverse.mp4", "video"))


# ---------------------------------------------------------------------------
# 15. /speed
# ---------------------------------------------------------------------------


def _speed_gif_sync(media: MediaData, factor: float) -> MediaData:
    frames, durations, loop = _extract_gif_frames(media.data)
    new_durs = [max(20, min(4000, round(d / factor))) for d in durations]
    # Si el factor es alto y las duraciones chocan con el suelo de 20ms, salta frames para acelerar realmente
    if factor > 1.5 and sum(new_durs) > sum(durations) / factor * 1.25 and len(frames) >= 4:
        stride = max(2, int(round(factor)))
        frames = frames[::stride] or frames[:1]
        new_durs = [max(20, round(d * stride / factor)) for d in durations[::stride]] or [20]
    return MediaData(_save_gif_frames(frames, new_durs, loop=loop), "speed.gif", "gif")


async def fx_speed(media: MediaData, factor: float) -> MediaData:
    """Cambia la velocidad de un GIF animado, video o audio (`0.5`..`3.0`)."""
    if media.kind not in ANIMATED_OR_AV_KINDS:
        raise MediaError("Solo se puede cambiar la velocidad de GIFs animados, videos o audios.")
    spd = float(factor)
    if not (0.25 <= spd <= 4.0):
        raise MediaError("El factor de velocidad debe estar entre 0.5 y 3.0.")

    if media.kind == "gif":
        return await _ensure_size_limit(await asyncio.to_thread(_speed_gif_sync, media, spd))

    with tempfile.TemporaryDirectory(prefix="nullrouter_spd_") as tmp_str:
        tmp = Path(tmp_str)
        src = tmp / f"in{media.ext}"
        src.write_bytes(media.data)
        atempo = _atempo_chain(spd)

        if media.kind == "audio":
            dst = tmp / "speed.mp3"
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-af", atempo, "-c:a", "libmp3lame", "-b:a", "192k", str(dst)],
                timeout=SUBPROCESS_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), "speed.mp3", "audio"))

        probe = await _probe_media(src)
        if probe.get("probed") and not probe["has_video"]:
            raise MediaError("Este archivo no contiene una pista de video válida.")
        dst = tmp / "speed.mp4"
        vargs = await _h264_args(crf=24, bitrate="1500k")
        audio_args = ["-af", atempo, "-c:a", "aac", "-b:a", "128k"] if probe["has_audio"] else ["-an"]
        await _run_proc(
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-vf",
                f"setpts=PTS/{spd:.4f},scale=trunc(iw/2)*2:trunc(ih/2)*2",
                *vargs,
                "-pix_fmt",
                "yuv420p",
                *audio_args,
                "-movflags",
                "+faststart",
                str(dst),
            ],
            timeout=DOWNLOAD_TIMEOUT,
        )
        return await _ensure_size_limit(MediaData(dst.read_bytes(), "speed.mp4", "video"))


# ---------------------------------------------------------------------------
# 16. /nightcore, 17. /slowed y 18. /bassboost
# ---------------------------------------------------------------------------


async def _audio_fx_pipeline(
    media: MediaData,
    *,
    audio_filter: str,
    video_speed: float | None,
    out_stem: str,
) -> MediaData:
    if media.kind not in AV_KINDS:
        raise MediaError(f"`/{out_stem}` solo admite archivos de audio o video.")

    with tempfile.TemporaryDirectory(prefix=f"nullrouter_{out_stem}_") as tmp_str:
        tmp = Path(tmp_str)
        src = tmp / f"in{media.ext}"
        src.write_bytes(media.data)
        probe = await _probe_media(src)
        if media.kind == "video" and not probe["has_audio"]:
            raise MediaError("Este video no contiene pista de audio para aplicar el efecto.")

        if media.kind == "audio":
            dst = tmp / f"{out_stem}.mp3"
            await _run_proc(
                [FFMPEG_BIN, "-y", "-i", str(src), "-vn", "-af", audio_filter, "-c:a", "libmp3lame", "-b:a", "192k", str(dst)],
                timeout=SUBPROCESS_TIMEOUT,
            )
            return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{out_stem}.mp3", "audio"))

        dst = tmp / f"{out_stem}.mp4"
        if video_speed is None:
            copy_cmd = [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-c:v",
                "copy",
                "-af",
                audio_filter,
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                str(dst),
            ]
            try:
                await _run_proc(copy_cmd, timeout=DOWNLOAD_TIMEOUT)
            except MediaError:
                vargs = await _h264_args(crf=24, bitrate="1500k")
                await _run_proc(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-i",
                        str(src),
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        *vargs,
                        "-pix_fmt",
                        "yuv420p",
                        "-af",
                        audio_filter,
                        "-c:a",
                        "aac",
                        "-b:a",
                        "160k",
                        "-movflags",
                        "+faststart",
                        str(dst),
                    ],
                    timeout=DOWNLOAD_TIMEOUT,
                )
        else:
            vargs = await _h264_args(crf=24, bitrate="1500k")
            cmd = [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src),
                "-vf",
                f"setpts=PTS/{video_speed:.4f},scale=trunc(iw/2)*2:trunc(ih/2)*2",
                *vargs,
                "-pix_fmt",
                "yuv420p",
                "-af",
                audio_filter,
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                str(dst),
            ]
            await _run_proc(cmd, timeout=DOWNLOAD_TIMEOUT)
        return await _ensure_size_limit(MediaData(dst.read_bytes(), f"{out_stem}.mp4", "video"))


async def fx_nightcore(media: MediaData) -> MediaData:
    """Acelera y sube el tono estilo Nightcore (+25% velocidad y pitch)."""
    return await _audio_fx_pipeline(
        media,
        audio_filter="aresample=44100,asetrate=44100*1.25,aresample=44100",
        video_speed=1.25,
        out_stem="nightcore",
    )


async def fx_slowed(media: MediaData) -> MediaData:
    """Ralentiza y añade reverb suave (Slowed + Reverb)."""
    return await _audio_fx_pipeline(
        media,
        audio_filter="aresample=44100,asetrate=44100*0.82,aresample=44100,aecho=0.8:0.88:60:0.4",
        video_speed=0.82,
        out_stem="slowed",
    )


async def fx_bassboost(media: MediaData, nivel: str = "medio") -> MediaData:
    """Refuerza graves mediante ecualizador `bass` (`suave`, `medio`, `fuerte`)."""
    lvl = nivel.lower().strip()
    if lvl not in ("suave", "medio", "fuerte"):
        raise MediaError("Nivel inválido. Usa `suave`, `medio` o `fuerte`.")
    afilter = {
        "suave": "bass=g=8:f=110:w=0.6",
        "medio": "bass=g=15:f=110:w=0.6,alimiter=limit=0.95",
        "fuerte": "bass=g=24:f=110:w=0.6,alimiter=limit=0.92",
    }[lvl]
    return await _audio_fx_pipeline(
        media,
        audio_filter=afilter,
        video_speed=None,
        out_stem="bassboost",
    )


# ---------------------------------------------------------------------------
# Presentación Discord (embeds blancos minimalistas) y registro de comandos
# ---------------------------------------------------------------------------


def _human_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MiB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes} B"


def _fx_embed(title: str, detail: str, media: MediaData) -> discord.Embed:
    safe_name = _safe_filename(media.filename, media.ext, "media")
    embed = card(title, detail, color=ACCENT, footer=f"{safe_name} · {_human_size(len(media.data))}")
    if media.kind in VISUAL_KINDS:
        embed.set_image(url=f"attachment://{safe_name}")
    return embed


async def _send_result(interaction: discord.Interaction, title: str, detail: str, media: MediaData) -> None:
    max_bytes = _interaction_max_output_bytes(interaction)
    media = await _ensure_size_limit(media, max_bytes=max_bytes)
    safe_name = _safe_filename(media.filename, media.ext, "media")
    if safe_name != media.filename:
        media = MediaData(media.data, safe_name, media.kind)
    file = discord.File(io.BytesIO(media.data), filename=media.filename)
    embed = _fx_embed(title, detail, media)
    try:
        await interaction.followup.send(
            embed=embed,
            file=file,
            allowed_mentions=NO_MENTIONS,
        )
    except discord.HTTPException as exc:
        if getattr(exc, "status", None) == 413 or getattr(exc, "code", None) == 40005:
            await _send_error(
                interaction,
                "El archivo resultante supera el límite de tamaño permitido en este servidor o DM.",
            )
            return
        log.warning(
            "media_fx_send_failed status=%s code=%s err=%s",
            getattr(exc, "status", None),
            getattr(exc, "code", None),
            exc,
        )
        await _send_error(interaction, "Discord rechazó el envío del archivo resultante. Inténtalo de nuevo.")
    finally:
        file.close()


async def _send_error(interaction: discord.Interaction, message: str) -> None:
    embed = card("Media FX", str(message or "No se pudo procesar el archivo.")[:1900], color=ACCENT)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS)
    except discord.HTTPException:
        pass


def _check_not_banned(client: discord.Client, interaction: discord.Interaction) -> None:
    service = getattr(client, "service", None)
    store = getattr(service, "store", None)
    user_obj = getattr(interaction, "user", None)
    uid = getattr(user_obj, "id", None)
    if store is not None and uid is not None:
        store.touch_user(uid, getattr(user_obj, "name", None))
        user = store.user(uid)
        if user.get("banned"):
            raise Denied(banned_text(user.get("ban_reason")))


async def _run_fx_command(
    client: discord.Client,
    interaction: discord.Interaction,
    cmd_name: str,
    runner,
) -> None:
    try:
        _check_not_banned(client, interaction)
    except Denied as exc:
        await _send_error(interaction, str(exc))
        return
    await interaction.response.defer(thinking=True)
    try:
        title, detail, result = await runner()
        await _send_result(interaction, title, detail, result)
    except (Denied, MediaError) as exc:
        await _send_error(interaction, str(exc))
    except Exception:
        uid = getattr(getattr(interaction, "user", None), "id", None)
        log.exception("media_fx_%s_failed uid=%s", cmd_name, uid)
        await _send_error(
            interaction,
            "No se pudo procesar el archivo multimedia. Comprueba que no esté dañado e inténtalo de nuevo.",
        )


def register_media_commands(client: discord.Client) -> None:
    """Registra `/download` y los grupos `/fx` (14) y `/audio` (3) en `client.tree`."""
    tree = client.tree

    @tree.command(
        name="download",
        description="Descarga video, audio MP3 o GIF desde una URL pública o mensaje respondido.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        url="Enlace público HTTP(S) del video o audio (opcional si respondes a un mensaje con link).",
        formato="Formato de salida: video (MP4), audio (MP3) o gif.",
    )
    async def download_cmd(
        interaction: discord.Interaction,
        url: str | None = None,
        formato: Literal["video", "audio", "gif"] = "video",
    ) -> None:
        async def _work():
            max_bytes = _interaction_max_output_bytes(interaction)
            src_url, src_att = await _extract_download_source(interaction, url)
            if src_url:
                result = await fx_download(src_url, formato=formato, max_bytes=max_bytes)
                return "Descarga lista", f"Formato `{formato}`.", result
            if src_att is not None:
                media = await resolve_media(interaction, src_att, None, allowed_kinds=ALL_MEDIA_KINDS)
                if formato == "audio":
                    result = await fx_convert(media, "mp3")
                elif formato == "gif":
                    result = await fx_convert(media, "gif")
                else:
                    result = await fx_convert(media, "mp4") if media.kind != "video" else media
                return "Descarga lista", f"Formato `{formato}`.", result
            raise MediaError(
                "Indica una `url` pública o responde a un mensaje con un enlace o archivo multimedia."
            )

        await _run_fx_command(client, interaction, "download", _work)

    fx = app_commands.Group(
        name="fx",
        description="Edición rápida de imágenes, GIFs y vídeos (memes, magik, compresión, etc.).",
    )
    fx = app_commands.allowed_installs(guilds=True, users=True)(fx)
    fx = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(fx)

    @fx.command(name="caption", description="Añade una barra blanca superior con texto sobre una imagen o GIF.")
    @app_commands.describe(
        texto="Texto centrado del encabezado.",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def caption_cmd(
        interaction: discord.Interaction,
        texto: str,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_caption(media, texto)
            return "Caption", f"«{texto[:120]}»", result

        await _run_fx_command(client, interaction, "caption", _work)

    @fx.command(name="meme", description="Añade texto clásico estilo Impact arriba y abajo de una imagen o GIF.")
    @app_commands.describe(
        arriba="Texto superior.",
        abajo="Texto inferior (opcional).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def meme_cmd(
        interaction: discord.Interaction,
        arriba: str,
        abajo: str | None = None,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_meme(media, arriba, abajo)
            return "Meme", "Texto aplicado.", result

        await _run_fx_command(client, interaction, "meme", _work)

    @fx.command(name="magik", description="Aplica distorsión liquid-rescale a una imagen o GIF.")
    @app_commands.describe(
        intensidad="Intensidad del efecto (1 a 5).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def magik_cmd(
        interaction: discord.Interaction,
        intensidad: app_commands.Range[int, 1, 5] = 3,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_magik(media, intensidad=intensidad)
            return "Magik", f"Intensidad `{intensidad}/5`.", result

        await _run_fx_command(client, interaction, "magik", _work)

    @fx.command(name="gmagik", description="Genera un GIF animado de distorsión liquid-rescale.")
    @app_commands.describe(
        intensidad="Intensidad de la distorsión (1 a 5).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def gmagik_cmd(
        interaction: discord.Interaction,
        intensidad: app_commands.Range[int, 1, 5] = 3,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_gmagik(media, intensidad=intensidad)
            return "GMagik", f"GIF animado · intensidad `{intensidad}/5`.", result

        await _run_fx_command(client, interaction, "gmagik", _work)

    @fx.command(name="deepfry", description="Aplica filtro deepfry extremo a una imagen o GIF.")
    @app_commands.describe(
        intensidad="Intensidad del deepfry (1 a 3).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def deepfry_cmd(
        interaction: discord.Interaction,
        intensidad: app_commands.Range[int, 1, 3] = 2,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_deepfry(media, intensidad=intensidad)
            return "Deepfry", f"Intensidad `{intensidad}/3`.", result

        await _run_fx_command(client, interaction, "deepfry", _work)

    @fx.command(name="spin", description="Convierte una imagen o GIF en un GIF giratorio en bucle.")
    @app_commands.describe(
        velocidad="Velocidad del giro: normal, rapido o lento.",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def spin_cmd(
        interaction: discord.Interaction,
        velocidad: Literal["normal", "rapido", "lento"] = "normal",
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_spin(media, velocidad=velocidad)
            return "Spin", f"Velocidad `{velocidad}`.", result

        await _run_fx_command(client, interaction, "spin", _work)

    @fx.command(name="explosion", description="Expande una imagen o GIF desde el centro.")
    @app_commands.describe(
        fuerza="Fuerza de la explosión (0.2 a 2.0).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def explosion_cmd(
        interaction: discord.Interaction,
        fuerza: app_commands.Range[float, 0.2, 2.0] = 0.8,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_explosion(media, fuerza=fuerza)
            return "Explosión", f"Fuerza `-{fuerza:.2f}`.", result

        await _run_fx_command(client, interaction, "explosion", _work)

    @fx.command(name="implosion", description="Contrae una imagen o GIF hacia el centro.")
    @app_commands.describe(
        fuerza="Fuerza de la implosión (0.2 a 2.0).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def implosion_cmd(
        interaction: discord.Interaction,
        fuerza: app_commands.Range[float, 0.2, 2.0] = 0.8,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True)
            result = await fx_implosion(media, fuerza=fuerza)
            return "Implosión", f"Fuerza `+{fuerza:.2f}`.", result

        await _run_fx_command(client, interaction, "implosion", _work)

    @fx.command(name="compress", description="Comprime una imagen, GIF o video (medio, alto o extremo).")
    @app_commands.describe(
        nivel="Nivel de compresión: medio, alto o extremo.",
        archivo="Imagen, GIF o video adjunto (opcional).",
        url="URL del archivo (opcional).",
    )
    async def compress_cmd(
        interaction: discord.Interaction,
        nivel: Literal["medio", "alto", "extremo"] = "alto",
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=VISUAL_OR_VIDEO_KINDS, allow_avatar=True
            )
            result = await fx_compress(media, nivel=nivel)
            detail = f"Nivel `{nivel}` · {_human_size(len(media.data))} → {_human_size(len(result.data))}."
            return "Compresión", detail, result

        await _run_fx_command(client, interaction, "compress", _work)

    @fx.command(name="convert", description="Convierte imágenes, GIFs, videos o audios a otro formato.")
    @app_commands.describe(
        formato="Formato destino.",
        archivo="Archivo multimedia adjunto (opcional).",
        url="URL del archivo multimedia (opcional).",
    )
    async def convert_cmd(
        interaction: discord.Interaction,
        formato: Literal["png", "jpg", "webp", "gif", "mp4", "mp3", "ogg", "wav"],
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            needs_av = formato in ("mp3", "ogg", "wav")
            allowed = AV_KINDS if needs_av else VISUAL_OR_VIDEO_KINDS
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=allowed, allow_avatar=not needs_av
            )
            result = await fx_convert(media, formato)
            return "Conversión", f"Convertido a `{formato}`.", result

        await _run_fx_command(client, interaction, "convert", _work)

    @fx.command(name="resize", description="Redimensiona una imagen, GIF o video (16 a 2048 px).")
    @app_commands.describe(
        ancho="Ancho destino en píxeles (16-2048).",
        alto="Alto destino en píxeles (opcional; mantiene proporción si se omite).",
        archivo="Imagen, GIF o video adjunto (opcional).",
        url="URL del archivo (opcional).",
    )
    async def resize_cmd(
        interaction: discord.Interaction,
        ancho: app_commands.Range[int, 16, 2048],
        alto: app_commands.Range[int, 16, 2048] | None = None,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=VISUAL_OR_VIDEO_KINDS, allow_avatar=True
            )
            result = await fx_resize(media, ancho, alto)
            dims = f"{ancho}×{alto}px" if alto else f"{ancho}px de ancho"
            return "Redimensionado", dims, result

        await _run_fx_command(client, interaction, "resize", _work)

    @fx.command(name="enlarge", description="Amplía una imagen, GIF o emoji personalizado de Discord.")
    @app_commands.describe(
        escala="Factor de ampliación (2x, 3x o 4x).",
        emoji="Emoji personalizado de Discord (<:nombre:id> o <a:nombre:id>).",
        archivo="Imagen o GIF adjunto (opcional).",
        url="URL de la imagen o GIF (opcional).",
    )
    async def enlarge_cmd(
        interaction: discord.Interaction,
        escala: Literal[2, 3, 4] = 2,
        emoji: str | None = None,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=VISUAL_KINDS, allow_avatar=True, emoji=emoji
            )
            result = await fx_enlarge(media, escala=escala)
            return "Ampliación", f"Escala `{escala}x`.", result

        await _run_fx_command(client, interaction, "enlarge", _work)

    @fx.command(name="reverse", description="Invierte la reproducción de un GIF animado, video o audio.")
    @app_commands.describe(
        archivo="GIF animado, video o audio adjunto (opcional).",
        url="URL del archivo (opcional).",
    )
    async def reverse_cmd(
        interaction: discord.Interaction,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=ANIMATED_OR_AV_KINDS, allow_avatar=False
            )
            result = await fx_reverse(media)
            return "Reverse", "Reproducción invertida.", result

        await _run_fx_command(client, interaction, "reverse", _work)

    @fx.command(name="speed", description="Cambia la velocidad de un GIF animado, video o audio.")
    @app_commands.describe(
        factor="Factor de velocidad.",
        archivo="GIF animado, video o audio adjunto (opcional).",
        url="URL del archivo (opcional).",
    )
    @app_commands.choices(
        factor=[
            app_commands.Choice(name="0.5x", value=0.5),
            app_commands.Choice(name="0.75x", value=0.75),
            app_commands.Choice(name="1.5x", value=1.5),
            app_commands.Choice(name="2.0x", value=2.0),
            app_commands.Choice(name="3.0x", value=3.0),
        ]
    )
    async def speed_cmd(
        interaction: discord.Interaction,
        factor: float,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(
                interaction, archivo, url, allowed_kinds=ANIMATED_OR_AV_KINDS, allow_avatar=False
            )
            result = await fx_speed(media, factor=factor)
            return "Velocidad", f"Factor `{factor:g}x`.", result

        await _run_fx_command(client, interaction, "speed", _work)

    tree.add_command(fx)

    audio = app_commands.Group(
        name="audio",
        description="Efectos de audio y vídeo (bassboost, nightcore, slowed).",
    )
    audio = app_commands.allowed_installs(guilds=True, users=True)(audio)
    audio = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(audio)

    @audio.command(name="bassboost", description="Potencia los graves de un audio o video.")
    @app_commands.describe(
        nivel="Intensidad del refuerzo de graves: suave, medio o fuerte.",
        archivo="Audio o video adjunto (opcional).",
        url="URL del audio o video (opcional).",
    )
    async def bassboost_cmd(
        interaction: discord.Interaction,
        nivel: Literal["suave", "medio", "fuerte"] = "medio",
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=AV_KINDS, allow_avatar=False)
            result = await fx_bassboost(media, nivel=nivel)
            return "Bass Boost", f"Nivel `{nivel}`.", result

        await _run_fx_command(client, interaction, "bassboost", _work)

    @audio.command(name="nightcore", description="Aplica efecto Nightcore (velocidad y tono +25%) a audio o video.")
    @app_commands.describe(
        archivo="Audio o video adjunto (opcional).",
        url="URL del audio o video (opcional).",
    )
    async def nightcore_cmd(
        interaction: discord.Interaction,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=AV_KINDS, allow_avatar=False)
            result = await fx_nightcore(media)
            return "Nightcore", "Velocidad y tono `1.25x`.", result

        await _run_fx_command(client, interaction, "nightcore", _work)

    @audio.command(name="slowed", description="Aplica efecto Slowed + Reverb a un audio o video.")
    @app_commands.describe(
        archivo="Audio o video adjunto (opcional).",
        url="URL del audio o video (opcional).",
    )
    async def slowed_cmd(
        interaction: discord.Interaction,
        archivo: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        async def _work():
            media = await resolve_media(interaction, archivo, url, allowed_kinds=AV_KINDS, allow_avatar=False)
            result = await fx_slowed(media)
            return "Slowed + Reverb", "Velocidad `0.82x` con eco suave.", result

        await _run_fx_command(client, interaction, "slowed", _work)

    tree.add_command(audio)


__all__ = [
    "MAX_OUTPUT_BYTES",
    "MediaData",
    "MediaError",
    "detect_media_kind",
    "fx_bassboost",
    "fx_caption",
    "fx_compress",
    "fx_convert",
    "fx_deepfry",
    "fx_download",
    "fx_enlarge",
    "fx_explosion",
    "fx_gmagik",
    "fx_implosion",
    "fx_magik",
    "fx_meme",
    "fx_nightcore",
    "fx_resize",
    "fx_reverse",
    "fx_slowed",
    "fx_speed",
    "fx_spin",
    "parse_custom_emoji",
    "register_media_commands",
    "resolve_media",
    "validate_media_url",
]
