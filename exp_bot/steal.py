"""Comandos slash de importación de expresiones (emojis/stickers) y utilidades de jerarquía de roles para Null.

Incluye `/importar` (`guild_only=True`):
- `/importar` (grupo):
  - `/importar emoji <emojis>` — importa uno o varios emojis personalizados (hasta 15, o enlace CDN) con autocompresión <= 256 KiB.
  - `/importar sticker [mensaje_id]` — importa un sticker de un mensaje o del historial reciente y lo normaliza a PNG 320x320 <= 512 KiB.
  - `/importar imagen <nombre> [imagen] [url]` — convierte cualquier imagen/GIF (PNG, JPG, WEBP, AVIF, BMP, GIF) en emoji del servidor.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp
import discord
from discord import app_commands
from PIL import Image, ImageSequence

from .present import ACCENT, is_baking_message, is_baking_url
from .web import PublicResolver, validate_url

log = logging.getLogger(__name__)

BOT_NAME = "Null"
NO_MENTIONS = discord.AllowedMentions.none()

MAX_EMOJI_BYTES = 256 * 1024
MAX_STICKER_BYTES = 512 * 1024
MAX_DOWNLOAD_BYTES = 12 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000

MAX_STEAL_BATCH = 15
STEAL_UPLOAD_DELAY = 0.3
STICKER_HISTORY_LIMIT = 15
IMAGE_HISTORY_LIMIT = 15
STICKER_SIZE = 320
EMOJI_SIZE = 128

MASSROLE_MAX_UPDATES = 500
MASSROLE_STEP_DELAY = 0.2
MASSROLE_PROGRESS_EVERY = 25

CUSTOM_EMOJI_RE = re.compile(r"<(?P<anim>a)?:(?P<name>[A-Za-z0-9_~-]{1,64}):(?P<id>\d{15,22})>")
CDN_EMOJI_URL_RE = re.compile(
    r"https?://(?:cdn\.discordapp\.com|media\.discordapp\.net)/emojis/"
    r"(?P<id>\d{15,22})(?:\.(?P<ext>gif|png|webp|jpe?g))?(?:\?(?P<query>[^\s<>()\[\]{}\"']*))?",
    re.I,
)
MESSAGE_ID_RE = re.compile(r"(\d{15,22})\s*$")
URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"']+", re.I)
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".avif", ".bmp", ".gif")


class StealError(Exception):
    """Error controlado con mensaje claro en español para el usuario."""


@dataclass(slots=True)
class ParsedEmoji:
    emoji_id: str
    name: str
    animated: bool
    cdn_url: str


# ==============================================================================
# Embeds, Interaction & Permission Helpers
# ==============================================================================


def _embed(
    title: str,
    description: str = "",
    *,
    fields: list[tuple[str, str, bool]] | None = None,
    image_url: str | None = None,
    thumbnail_url: str | None = None,
) -> discord.Embed:
    embed = discord.Embed(
        title=str(title)[:256],
        description=str(description)[:4096] if description else None,
        color=ACCENT,
    )
    for name, value, inline in fields or ():
        embed.add_field(
            name=str(name)[:256] or "\u200b",
            value=str(value)[:1024] or "\u200b",
            inline=inline,
        )
    if image_url:
        embed.set_image(url=image_url)
    if thumbnail_url:
        embed.set_thumbnail(url=thumbnail_url)
    embed.set_footer(text=BOT_NAME)
    return embed


async def _reply(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    ephemeral: bool = False,
    file: discord.File | None = None,
) -> None:
    kwargs: dict[str, Any] = {
        "embed": embed,
        "ephemeral": ephemeral,
        "allowed_mentions": NO_MENTIONS,
    }
    if file is not None:
        kwargs["file"] = file

    response = getattr(interaction, "response", None)
    is_done = bool(response.is_done()) if response is not None and callable(getattr(response, "is_done", None)) else False
    if is_done:
        await interaction.followup.send(**kwargs)
    else:
        await interaction.response.send_message(**kwargs)


async def _defer(interaction: discord.Interaction, *, ephemeral: bool = False) -> None:
    response = getattr(interaction, "response", None)
    if response is None:
        return
    is_done = bool(response.is_done()) if callable(getattr(response, "is_done", None)) else False
    if not is_done and callable(getattr(response, "defer", None)):
        try:
            await response.defer(thinking=True, ephemeral=ephemeral)
        except Exception:
            pass


def _choice_val(value: Any) -> Any:
    return getattr(value, "value", value)


def _is_guild_owner(guild: Any, user: Any) -> bool:
    owner_id = getattr(guild, "owner_id", None)
    uid = getattr(user, "id", None)
    return owner_id is not None and uid is not None and int(owner_id) == int(uid)


def _perms_allow_expressions(perms: Any) -> bool:
    if perms is None:
        return False
    return bool(
        getattr(perms, "administrator", False)
        or getattr(perms, "manage_expressions", False)
        or getattr(perms, "manage_emojis_and_stickers", False)
        or getattr(perms, "manage_emojis", False)
    )


def _perms_allow_roles(perms: Any) -> bool:
    if perms is None:
        return False
    return bool(getattr(perms, "administrator", False) or getattr(perms, "manage_roles", False))


async def _require_guild(interaction: discord.Interaction) -> Any | None:
    guild = getattr(interaction, "guild", None)
    if guild is None or not getattr(interaction, "guild_id", None):
        await _reply(
            interaction,
            embed=_embed("Solo en servidores", "Este comando solo funciona dentro de un servidor."),
            ephemeral=True,
        )
        return None
    return guild


async def _require_expressions_perms(interaction: discord.Interaction) -> Any | None:
    guild = await _require_guild(interaction)
    if guild is None:
        return None
    user = getattr(interaction, "user", None)
    if user is None:
        await _reply(
            interaction,
            embed=_embed("Acceso denegado", "No se pudo verificar tu identidad en este servidor."),
            ephemeral=True,
        )
        return None

    caller_ok = _is_guild_owner(guild, user) or _perms_allow_expressions(getattr(user, "guild_permissions", None))
    if not caller_ok:
        await _reply(
            interaction,
            embed=_embed(
                "Permisos insuficientes",
                "Necesitas el permiso **Gestionar expresiones** (`manage_expressions`) para usar este comando.",
            ),
            ephemeral=True,
        )
        return None

    me = getattr(guild, "me", None)
    if me is not None and not _perms_allow_expressions(getattr(me, "guild_permissions", None)):
        await _reply(
            interaction,
            embed=_embed(
                "Permisos insuficientes",
                "Necesito el permiso **Gestionar expresiones** (`manage_expressions`) para crear emojis o stickers aquí.",
            ),
            ephemeral=True,
        )
        return None
    return guild


async def _require_manage_roles_perms(interaction: discord.Interaction) -> Any | None:
    guild = await _require_guild(interaction)
    if guild is None:
        return None
    user = getattr(interaction, "user", None)
    if user is None:
        await _reply(
            interaction,
            embed=_embed("Acceso denegado", "No se pudo verificar tu identidad en este servidor."),
            ephemeral=True,
        )
        return None

    caller_ok = _is_guild_owner(guild, user) or _perms_allow_roles(getattr(user, "guild_permissions", None))
    if not caller_ok:
        await _reply(
            interaction,
            embed=_embed(
                "Permisos insuficientes",
                "Necesitas el permiso **Gestionar roles** (`manage_roles`) para usar este comando.",
            ),
            ephemeral=True,
        )
        return None

    me = getattr(guild, "me", None)
    if me is not None and not _perms_allow_roles(getattr(me, "guild_permissions", None)):
        await _reply(
            interaction,
            embed=_embed(
                "Permisos insuficientes",
                "Necesito el permiso **Gestionar roles** (`manage_roles`) para asignar o retirar roles.",
            ),
            ephemeral=True,
        )
        return None
    return guild


def _role_position(role: Any) -> int:
    return int(getattr(role, "position", 0) or 0)


def _is_default_role(role: Any, guild: Any) -> bool:
    is_default = getattr(role, "is_default", None)
    if callable(is_default):
        try:
            if is_default():
                return True
        except Exception:
            pass
    return int(getattr(role, "id", 0) or 0) == int(getattr(guild, "id", -1) or -1)


def check_role_hierarchy(guild: Any, actor: Any, role: Any) -> str | None:
    """Devuelve un mensaje de error en español si `role` no puede gestionarse de forma segura."""
    if role is None:
        return "Rol inválido."
    role_guild = getattr(role, "guild", None)
    if role_guild is not None and int(getattr(role_guild, "id", 0) or 0) != int(getattr(guild, "id", 0) or 0):
        return "Ese rol no pertenece a este servidor."
    if _is_default_role(role, guild):
        return "No se puede asignar ni retirar el rol `@everyone`."
    if bool(getattr(role, "managed", False)):
        return "No se puede modificar un rol gestionado por integraciones o bots."

    me = getattr(guild, "me", None)
    bot_top = getattr(me, "top_role", None) if me is not None else None
    if bot_top is not None and _role_position(role) >= _role_position(bot_top):
        return f"El rol **{role.name}** está por encima o al mismo nivel que mi rol más alto."

    if not _is_guild_owner(guild, actor):
        actor_top = getattr(actor, "top_role", None)
        if actor_top is not None and _role_position(role) >= _role_position(actor_top):
            return f"No puedes gestionar el rol **{role.name}** porque iguala o supera tu rol más alto."

    return None


# ==============================================================================
# Parsing & Name Sanitization
# ==============================================================================


def sanitize_emoji_name(raw: str, *, fallback: str | None = "emoji") -> str:
    """Normaliza un nombre de emoji al formato válido de Discord `[a-zA-Z0-9_]{2,32}`."""
    normalized = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", normalized)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        if fallback is None:
            return ""
        cleaned = fallback
    if len(cleaned) == 1:
        cleaned = f"{cleaned}_"
    return cleaned[:32]


def sanitize_sticker_name(raw: str, *, fallback: str = "sticker") -> str:
    """Normaliza el nombre de un sticker a 2-30 caracteres limpios."""
    cleaned = " ".join(str(raw or "").split())
    cleaned = "".join(ch for ch in cleaned if ch.isprintable()).strip()
    if len(cleaned) < 2:
        cleaned = fallback
    return cleaned[:30]


def parse_emojis_input(raw: str, *, limit: int = MAX_STEAL_BATCH) -> tuple[list[ParsedEmoji], int]:
    """Extrae emojis personalizados `<a?:name:id>` y/o una URL directa del CDN de Discord.

    Devuelve `(lista_recortada_a_limit, cantidad_omitida_por_limite)`.
    """
    text = str(raw or "").strip()
    if not text:
        return [], 0

    found: list[ParsedEmoji] = []
    seen_ids: set[str] = set()

    for match in CUSTOM_EMOJI_RE.finditer(text):
        eid = match.group("id")
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        animated = bool(match.group("anim"))
        ext = "gif" if animated else "png"
        cdn_url = f"https://cdn.discordapp.com/emojis/{eid}.{ext}?size=128&quality=lossless"
        name = sanitize_emoji_name(match.group("name"), fallback=f"emoji_{eid[-6:]}")
        found.append(ParsedEmoji(emoji_id=eid, name=name, animated=animated, cdn_url=cdn_url))

    if not found:
        url_match = CDN_EMOJI_URL_RE.search(text)
        if url_match:
            eid = url_match.group("id")
            ext_raw = (url_match.group("ext") or "").lower()
            query = parse_qs(url_match.group("query") or "")
            anim_flag = any(v.lower() in ("true", "1") for v in query.get("animated", []))
            animated = ext_raw == "gif" or anim_flag
            ext = "gif" if animated else "png"
            cdn_url = f"https://cdn.discordapp.com/emojis/{eid}.{ext}?size=128&quality=lossless"
            found.append(
                ParsedEmoji(
                    emoji_id=eid,
                    name=f"emoji_{eid[-6:]}",
                    animated=animated,
                    cdn_url=cdn_url,
                )
            )

    overflow = max(0, len(found) - limit)
    return found[:limit], overflow


# ==============================================================================
# Safe SSRF-Validated Asset Download
# ==============================================================================


async def download_asset(
    url: str,
    *,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    timeout: float = 20.0,
) -> bytes:
    """Descarga una imagen/GIF de forma segura validando SSRF y DNS público en cada salto."""
    current_url = str(url or "").strip()
    if not current_url:
        raise StealError("Proporciona una URL válida.")

    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    headers = {"User-Agent": "Null/2.5 (+expressions)", "Accept": "image/*,*/*;q=0.5"}

    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=client_timeout,
        headers=headers,
    ) as session:
        for hop in range(4):
            try:
                current_url = validate_url(current_url)
            except ValueError as exc:
                raise StealError(f"URL bloqueada por seguridad: {exc}.") from None
            try:
                async with session.get(current_url, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        if hop == 3 or "Location" not in resp.headers:
                            raise StealError("Demasiadas redirecciones al descargar el archivo.")
                        current_url = urljoin(current_url, resp.headers["Location"])
                        continue
                    if resp.status != 200:
                        raise StealError(f"No se pudo descargar el recurso (HTTP {resp.status}).")
                    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if ctype and not (
                        ctype.startswith("image/")
                        or ctype in ("application/octet-stream", "binary/octet-stream")
                    ):
                        raise StealError("El enlace no apunta a una imagen o GIF válido.")
                    if resp.content_length is not None and resp.content_length > max_bytes:
                        raise StealError(f"El archivo supera el límite máximo ({max_bytes // (1024 * 1024)} MiB).")
                    buf = bytearray()
                    async for chunk in resp.content.iter_chunked(32768):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise StealError(f"El archivo supera el límite máximo ({max_bytes // (1024 * 1024)} MiB).")
                    if not buf:
                        raise StealError("El archivo descargado está vacío.")
                    return bytes(buf)
            except StealError:
                raise
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                log.warning("importar_download_failed url=%s err=%s", current_url, exc)
                if "dns no público" in str(exc).lower():
                    raise StealError("URL bloqueada por seguridad: destino privado o interno.") from None
                raise StealError("No se pudo descargar el archivo desde ese enlace.") from None
    raise StealError("No se pudo descargar el archivo.")


# ==============================================================================
# Pillow Image / GIF / Sticker Normalization & Compression
# ==============================================================================


def _fit_square_rgba(im: Image.Image, side: int) -> Image.Image:
    """Escala proporcionalmente `im` dentro de `side x side` sobre lienzo RGBA transparente."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    if w <= 0 or h <= 0:
        raise StealError("Dimensiones de imagen inválidas.")
    scale = side / max(w, h)
    new_w = max(1, min(side, round(w * scale)))
    new_h = max(1, min(side, round(h * scale)))
    resized = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    offset = ((side - new_w) // 2, (side - new_h) // 2)
    canvas.paste(resized, offset, resized)
    return canvas


def _fit_within_rgba(im: Image.Image, max_side: int) -> Image.Image:
    """Reduce `im` si supera `max_side`, manteniendo proporción y canal alfa."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    if max(w, h) > max_side:
        scale = max_side / max(w, h)
        new_w = max(1, round(w * scale))
        new_h = max(1, round(h * scale))
        return rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)
    return rgba


def _encode_png(im: Image.Image, *, colors: int | None = None) -> bytes:
    target = im
    if colors is not None:
        target = im.convert("RGBA").quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
    buf = io.BytesIO()
    target.save(buf, format="PNG", optimize=True, compress_level=9)
    return buf.getvalue()


def _rgba_to_gif_frame(frame: Image.Image, colors: int = 256) -> Image.Image:
    """Convierte un fotograma RGBA a paleta GIF conservando transparencia en índice 255."""
    rgba = frame.convert("RGBA")
    alpha = rgba.getchannel("A")
    palette_colors = max(2, min(255, colors - 1))
    p_frame = rgba.convert("RGB").quantize(colors=palette_colors, method=Image.Quantize.MEDIANCUT)
    mask = alpha.point(lambda a: 255 if a < 128 else 0)
    p_frame.paste(255, mask)
    p_frame.info["transparency"] = 255
    return p_frame


def _sample_frames(
    frames: list[Image.Image],
    durations: list[int],
    max_frames: int,
) -> tuple[list[Image.Image], list[int]]:
    n = len(frames)
    if n <= max_frames:
        return frames, durations
    indices = [round(i * (n - 1) / (max_frames - 1)) for i in range(max_frames)]
    # Garantiza índices estrictamente crecientes y acumula duraciones de frames omitidos.
    dedup: list[int] = []
    for idx in indices:
        if not dedup or idx > dedup[-1]:
            dedup.append(idx)
    sampled_frames: list[Image.Image] = []
    sampled_durations: list[int] = []
    for pos, start_idx in enumerate(dedup):
        end_idx = dedup[pos + 1] if pos + 1 < len(dedup) else n
        dur = sum(durations[start_idx:end_idx])
        sampled_frames.append(frames[start_idx])
        sampled_durations.append(max(20, min(2000, dur)))
    return sampled_frames, sampled_durations


def _encode_animated_gif(
    frames: list[Image.Image],
    durations: list[int],
    *,
    side: int,
    max_frames: int,
    colors: int,
) -> bytes:
    s_frames, s_durations = _sample_frames(frames, durations, max_frames)
    p_frames = [_rgba_to_gif_frame(_fit_within_rgba(f, side), colors=colors) for f in s_frames]
    buf = io.BytesIO()
    p_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        loop=0,
        duration=s_durations,
        disposal=2,
        transparency=255,
        optimize=True,
    )
    return buf.getvalue()


def prepare_emoji_bytes(
    raw: bytes,
    *,
    force_square: bool = False,
    prefer_animated: bool | None = None,
    max_bytes: int = MAX_EMOJI_BYTES,
) -> tuple[bytes, bool]:
    """Normaliza y comprime una imagen o animación para cumplir el límite de 256 KiB de Discord.

    Devuelve `(bytes_finales, es_animado)`.
    """
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        raise StealError("No se pudo leer la imagen o animación.") from None

    w, h = im.size
    if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
        raise StealError("La imagen tiene dimensiones no soportadas.")

    is_anim = bool(getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1)
    if prefer_animated is False:
        is_anim = False

    if is_anim:
        fmt = (im.format or "").upper()
        if not force_square and fmt == "GIF" and len(raw) <= max_bytes:
            return raw, True

        frames: list[Image.Image] = []
        durations: list[int] = []
        for frame in ImageSequence.Iterator(im):
            frames.append(frame.convert("RGBA"))
            dur = int(frame.info.get("duration") or im.info.get("duration") or 80)
            durations.append(max(20, min(2000, dur)))
            if len(frames) >= 120:
                break

        if len(frames) < 2:
            is_anim = False
        else:
            ladder = (
                (EMOJI_SIZE, 60, 256),
                (EMOJI_SIZE, 48, 128),
                (112, 40, 128),
                (96, 36, 96),
                (96, 28, 64),
                (80, 24, 64),
                (64, 20, 48),
                (48, 16, 32),
                (32, 12, 16),
            )
            for side, cap, colors in ladder:
                encoded = _encode_animated_gif(frames, durations, side=side, max_frames=cap, colors=colors)
                if len(encoded) <= max_bytes:
                    return encoded, True
            raise StealError("No se pudo comprimir la animación por debajo de 256 KiB.")

    # Ruta estática (PNG RGBA)
    fmt = (im.format or "").upper()
    if not force_square and fmt == "PNG" and len(raw) <= max_bytes:
        return raw, False

    if force_square:
        sides = (EMOJI_SIZE, 96, 64, 48)
    else:
        sides = (EMOJI_SIZE, 96, 80, 64, 48)

    for side in sides:
        canvas = _fit_square_rgba(im, side) if force_square else _fit_within_rgba(im, side)
        encoded = _encode_png(canvas)
        if len(encoded) <= max_bytes:
            return encoded, False
        for colors in (256, 128, 64, 32):
            quantized = _encode_png(canvas, colors=colors)
            if len(quantized) <= max_bytes:
                return quantized, False

    raise StealError("No se pudo comprimir la imagen por debajo de 256 KiB.")


def prepare_sticker_bytes(raw: bytes, *, max_bytes: int = MAX_STICKER_BYTES) -> bytes:
    """Normaliza un sticker PNG/APNG/GIF/WEBP a PNG 320x320 RGBA <= 512 KiB."""
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception:
        raise StealError("No se pudo leer la imagen del sticker.") from None

    w, h = im.size
    if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
        raise StealError("El sticker tiene dimensiones no soportadas.")

    canvas = _fit_square_rgba(im, STICKER_SIZE)
    encoded = _encode_png(canvas)
    if len(encoded) <= max_bytes:
        return encoded

    for colors in (256, 128, 64, 32):
        quantized = _encode_png(canvas, colors=colors)
        if len(quantized) <= max_bytes:
            return quantized

    raise StealError("No se pudo comprimir el sticker por debajo de 512 KiB.")


# ==============================================================================
# Channel History & Asset Resolvers
# ==============================================================================


def _looks_like_image_attachment(att: Any) -> bool:
    ctype = str(getattr(att, "content_type", "") or "").lower()
    if ctype.startswith("image/"):
        return True
    fname = str(getattr(att, "filename", "") or "").lower()
    if fname.endswith(IMAGE_EXTENSIONS):
        return True
    url_path = urlsplit(str(getattr(att, "url", "") or "")).path.lower()
    return url_path.endswith(IMAGE_EXTENSIONS)


async def _read_attachment_bytes(att: Any) -> bytes:
    size = getattr(att, "size", None)
    if isinstance(size, int) and size > MAX_DOWNLOAD_BYTES:
        raise StealError(f"La imagen adjunta supera el límite máximo ({MAX_DOWNLOAD_BYTES // (1024 * 1024)} MiB).")
    reader = getattr(att, "read", None)
    if callable(reader):
        try:
            data = await reader()
            if data:
                if len(data) > MAX_DOWNLOAD_BYTES:
                    raise StealError("La imagen adjunta supera el límite máximo permitido.")
                return bytes(data)
        except StealError:
            raise
        except Exception as exc:
            log.warning("importar_attachment_read_failed err=%s", exc)
    att_url = str(getattr(att, "url", "") or "")
    if att_url:
        return await download_asset(att_url)
    raise StealError("No se pudo leer el archivo adjunto.")


async def _find_recent_image_bytes(
    channel: Any,
    *,
    limit: int = IMAGE_HISTORY_LIMIT,
    skip_msg_id: int | None = None,
) -> bytes | None:
    history_fn = getattr(channel, "history", None)
    if not callable(history_fn):
        return None
    try:
        async for msg in history_fn(limit=limit):
            if is_baking_message(msg, placeholder_id=skip_msg_id):
                continue
            for att in getattr(msg, "attachments", ()) or ():
                if _looks_like_image_attachment(att):
                    return await _read_attachment_bytes(att)
            for emb in getattr(msg, "embeds", ()) or ():
                img = getattr(emb, "image", None)
                thumb = getattr(emb, "thumbnail", None)
                cand_url = str(getattr(img, "url", "") or getattr(thumb, "url", "") or "")
                if cand_url and not is_baking_url(cand_url):
                    return await download_asset(cand_url)
            content = str(getattr(msg, "content", "") or "")
            for raw_url in URL_RE.findall(content):
                clean = raw_url.rstrip(".,;:!?)]}>")
                if is_baking_url(clean):
                    continue
                if urlsplit(clean).path.lower().endswith(IMAGE_EXTENSIONS):
                    return await download_asset(clean)
    except StealError:
        raise
    except (discord.Forbidden, discord.HTTPException):
        return None
    return None


async def _find_sticker(
    channel: Any,
    mensaje_id: str | None,
    *,
    reply_message: Any = None,
    source_message: Any = None,
) -> Any | None:
    if mensaje_id:
        match = MESSAGE_ID_RE.search(str(mensaje_id).strip())
        if not match:
            raise StealError("ID de mensaje inválido. Indica el ID numérico del mensaje o déjalo vacío.")
        mid = int(match.group(1))
        fetch_fn = getattr(channel, "fetch_message", None)
        if not callable(fetch_fn):
            raise StealError("No puedo leer mensajes en este canal.")
        try:
            msg = await fetch_fn(mid)
        except discord.NotFound:
            raise StealError("No se encontró ningún mensaje con ese ID en este canal.") from None
        except discord.Forbidden:
            raise StealError("No tengo permiso para leer el historial de este canal.") from None
        except discord.HTTPException:
            raise StealError("No se pudo obtener el mensaje indicado.") from None
        stickers = list(getattr(msg, "stickers", ()) or ())
        if not stickers:
            raise StealError("Ese mensaje no contiene ningún sticker.")
        return stickers[0]

    for candidate_msg in (reply_message, source_message):
        if candidate_msg is None:
            continue
        stickers = list(getattr(candidate_msg, "stickers", ()) or ())
        if stickers:
            return stickers[0]

    history_fn = getattr(channel, "history", None)
    if not callable(history_fn):
        raise StealError("No puedo revisar el historial de este canal.")
    try:
        async for msg in history_fn(limit=STICKER_HISTORY_LIMIT):
            stickers = list(getattr(msg, "stickers", ()) or ())
            if stickers:
                return stickers[0]
    except discord.Forbidden:
        raise StealError("No tengo permiso para leer el historial de este canal.") from None
    except discord.HTTPException:
        raise StealError("No se pudo revisar el historial de mensajes.") from None
    return None


def _is_lottie_sticker(sticker: Any) -> bool:
    fmt = getattr(sticker, "format", None)
    if fmt == discord.StickerFormatType.lottie:
        return True
    if str(getattr(fmt, "name", "") or "").lower() == "lottie":
        return True
    url = str(getattr(sticker, "url", "") or "").lower()
    return urlsplit(url).path.endswith(".json")


async def _fetch_sticker_bytes(sticker: Any) -> bytes:
    url = str(getattr(sticker, "url", "") or "").strip()
    if url:
        return await download_asset(url)
    reader = getattr(sticker, "read", None)
    if callable(reader):
        try:
            raw = await reader()
            if raw:
                return bytes(raw)
        except Exception as exc:
            log.warning("importar_sticker_read_failed err=%s", exc)
    raise StealError("No se pudo descargar el archivo del sticker.")


# ==============================================================================
# Slash Command Registration
# ==============================================================================


def register_steal_commands(client: Any) -> None:
    """Registra el grupo `/importar` (`emoji`, `sticker`, `imagen`) en `client.tree`."""
    tree = client.tree

    importar_group = app_commands.Group(
        name="importar",
        description="Importa emojis, stickers o imágenes como emoji al servidor.",
        guild_only=True,
        default_permissions=discord.Permissions(manage_expressions=True),
    )

    # ------------------------------------------------------------------
    # 1. /importar emoji <emojis>
    # ------------------------------------------------------------------
    @importar_group.command(
        name="emoji",
        description="Importa uno o varios emojis personalizados (hasta 15) o una URL CDN al servidor.",
    )
    @app_commands.describe(
        emojis="Uno o varios emojis personalizados (<:nombre:id> / <a:nombre:id>) o una URL del CDN de Discord.",
    )
    async def importar_emoji_cmd(interaction: discord.Interaction, emojis: str) -> None:
        guild = await _require_expressions_perms(interaction)
        if guild is None:
            return

        parsed, overflow = parse_emojis_input(emojis, limit=MAX_STEAL_BATCH)
        if not parsed:
            await _reply(
                interaction,
                embed=_embed(
                    "Sin emojis válidos",
                    "Pega uno o varios emojis personalizados (`<:nombre:id>` o `<a:nombre:id>`) "
                    "o un enlace directo del CDN de Discord (`https://cdn.discordapp.com/emojis/...`).",
                ),
                ephemeral=True,
            )
            return

        await _defer(interaction, ephemeral=False)

        emoji_limit = int(getattr(guild, "emoji_limit", 50) or 50)
        existing = list(getattr(guild, "emojis", ()) or ())
        static_used = sum(1 for e in existing if not bool(getattr(e, "animated", False)))
        anim_used = sum(1 for e in existing if bool(getattr(e, "animated", False)))
        static_left = max(0, emoji_limit - static_used)
        anim_left = max(0, emoji_limit - anim_used)

        added_lines: list[str] = []
        failed_lines: list[str] = []
        last_created: Any = None

        for idx, item in enumerate(parsed):
            if item.animated and anim_left <= 0:
                failed_lines.append(f"`:{item.name}:` — sin espacios para emojis animados ({anim_used}/{emoji_limit}).")
                continue
            if not item.animated and static_left <= 0:
                failed_lines.append(f"`:{item.name}:` — sin espacios para emojis estáticos ({static_used}/{emoji_limit}).")
                continue

            try:
                raw = await download_asset(item.cdn_url)
                img_bytes, is_anim = await asyncio.to_thread(
                    prepare_emoji_bytes,
                    raw,
                    force_square=False,
                    prefer_animated=item.animated,
                )
                created = await guild.create_custom_emoji(
                    name=item.name,
                    image=img_bytes,
                    reason=f"Null /importar emoji por {interaction.user}",
                )
            except StealError as exc:
                failed_lines.append(f"`:{item.name}:` — {exc}")
            except discord.Forbidden:
                failed_lines.append(f"`:{item.name}:` — sin permisos para subir emojis.")
            except discord.HTTPException as exc:
                code = getattr(exc, "code", None)
                if code == 30008:
                    reason = "límite de emojis del servidor alcanzado."
                else:
                    reason = f"error de Discord ({getattr(exc, 'status', 'HTTP')})."
                failed_lines.append(f"`:{item.name}:` — {reason}")
            else:
                last_created = created
                created_name = getattr(created, "name", item.name)
                created_anim = bool(getattr(created, "animated", is_anim))
                if created_anim:
                    anim_left = max(0, anim_left - 1)
                    anim_used += 1
                else:
                    static_left = max(0, static_left - 1)
                    static_used += 1
                added_lines.append(f"{created} `:{created_name}:`")

            if STEAL_UPLOAD_DELAY > 0 and idx < len(parsed) - 1:
                await asyncio.sleep(STEAL_UPLOAD_DELAY)

        fields: list[tuple[str, str, bool]] = []
        if added_lines:
            fields.append((f"Importados ({len(added_lines)})", "\n".join(added_lines)[:1024], False))
        if failed_lines:
            fields.append((f"Omitidos / Fallidos ({len(failed_lines)})", "\n".join(failed_lines)[:1024], False))

        if added_lines:
            title = "Emoji importado" if len(added_lines) == 1 else f"{len(added_lines)} emojis importados"
            desc = f"Espacios restantes: **{static_left}** estáticos · **{anim_left}** animados."
        else:
            title = "No se importó ningún emoji"
            desc = "Revisa los detalles de los elementos omitidos o fallidos."

        if overflow > 0:
            desc += f"\nSe procesaron los primeros **{MAX_STEAL_BATCH}** emojis ({overflow} omitido(s) por límite de lote)."

        thumb = str(getattr(last_created, "url", "")) if len(added_lines) == 1 and last_created is not None else None
        await _reply(
            interaction,
            embed=_embed(title, desc, fields=fields, thumbnail_url=thumb or None),
        )

    # ------------------------------------------------------------------
    # 2. /importar sticker [mensaje_id]
    # ------------------------------------------------------------------
    @importar_group.command(
        name="sticker",
        description="Importa un sticker de un mensaje del canal o del historial reciente al servidor.",
    )
    @app_commands.describe(
        mensaje_id="ID opcional del mensaje con el sticker (si se omite, busca en los últimos 15 mensajes).",
    )
    async def importar_sticker_cmd(
        interaction: discord.Interaction,
        mensaje_id: str | None = None,
    ) -> None:
        guild = await _require_expressions_perms(interaction)
        if guild is None:
            return

        sticker_limit = int(getattr(guild, "sticker_limit", 5) or 0)
        used_stickers = len(list(getattr(guild, "stickers", ()) or ()))
        if sticker_limit <= 0 or used_stickers >= sticker_limit:
            await _reply(
                interaction,
                embed=_embed(
                    "Límite de stickers alcanzado",
                    f"Este servidor ya usa **{used_stickers}/{sticker_limit}** espacios de stickers.",
                ),
                ephemeral=True,
            )
            return

        await _defer(interaction, ephemeral=False)

        try:
            sticker = await _find_sticker(
                interaction.channel,
                mensaje_id,
                reply_message=getattr(interaction, "_reply_message", None),
                source_message=getattr(interaction, "_message", None),
            )
        except StealError as exc:
            await _reply(interaction, embed=_embed("No se pudo obtener el sticker", str(exc)), ephemeral=True)
            return

        if sticker is None:
            await _reply(
                interaction,
                embed=_embed(
                    "Sin stickers recientes",
                    f"No se encontró ningún sticker en los últimos **{STICKER_HISTORY_LIMIT}** mensajes de este canal.",
                ),
                ephemeral=True,
            )
            return

        if _is_lottie_sticker(sticker):
            await _reply(
                interaction,
                embed=_embed(
                    "Sticker Lottie no compatible",
                    "Ese sticker está en formato **Lottie (JSON vectorial)**. Discord no permite subir stickers Lottie "
                    "como imagen PNG desde bots en servidores normales.",
                ),
                ephemeral=True,
            )
            return

        try:
            raw = await _fetch_sticker_bytes(sticker)
            png_bytes = await asyncio.to_thread(prepare_sticker_bytes, raw)
        except StealError as exc:
            await _reply(interaction, embed=_embed("Error al procesar el sticker", str(exc)), ephemeral=True)
            return

        clean_name = sanitize_sticker_name(getattr(sticker, "name", "sticker"))
        desc_text = str(getattr(sticker, "description", "") or f"Sticker {clean_name}").strip()[:100] or f"Sticker {clean_name}"

        try:
            created = await guild.create_sticker(
                name=clean_name,
                description=desc_text,
                emoji="⭐",
                file=discord.File(io.BytesIO(png_bytes), filename=f"{clean_name}.png"),
                reason=f"Null /importar sticker por {interaction.user}",
            )
        except discord.Forbidden:
            await _reply(
                interaction,
                embed=_embed("Permisos insuficientes", "No tengo permiso para crear stickers en este servidor."),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await _reply(
                interaction,
                embed=_embed("Error de Discord", f"No se pudo subir el sticker (HTTP {getattr(exc, 'status', '?')})."),
                ephemeral=True,
            )
            return

        created_name = getattr(created, "name", clean_name)
        created_url = str(getattr(created, "url", "") or "").strip()
        size_kb = len(png_bytes) / 1024

        preview_file: discord.File | None = None
        image_url: str | None = created_url if created_url.startswith(("http://", "https://")) else None
        if image_url is None:
            preview_file = discord.File(io.BytesIO(png_bytes), filename="sticker_preview.png")
            image_url = "attachment://sticker_preview.png"

        await _reply(
            interaction,
            embed=_embed(
                "Sticker importado",
                f"**{created_name}** se importó al servidor (`320×320 PNG` · `{size_kb:.1f} KiB`).",
                fields=[("Espacios", f"{used_stickers + 1}/{sticker_limit}", True)],
                image_url=image_url,
            ),
            file=preview_file,
        )

    # ------------------------------------------------------------------
    # 3. /importar imagen <nombre> [imagen] [url]
    # ------------------------------------------------------------------
    @importar_group.command(
        name="imagen",
        description="Convierte cualquier imagen o GIF (adjunto, URL o reciente) en un emoji del servidor.",
    )
    @app_commands.describe(
        nombre="Nombre del nuevo emoji (2-32 caracteres alfanuméricos o _).",
        imagen="Imagen o GIF adjunto (PNG, JPG, WEBP, AVIF, BMP, GIF).",
        url="URL pública de una imagen o GIF (opcional).",
    )
    async def importar_imagen_cmd(
        interaction: discord.Interaction,
        nombre: str,
        imagen: discord.Attachment | None = None,
        url: str | None = None,
    ) -> None:
        guild = await _require_expressions_perms(interaction)
        if guild is None:
            return

        clean_name = sanitize_emoji_name(nombre, fallback=None)
        if not clean_name:
            await _reply(
                interaction,
                embed=_embed(
                    "Nombre inválido",
                    "El nombre del emoji debe contener al menos 2 caracteres válidos (`a-z`, `0-9`, `_`).",
                ),
                ephemeral=True,
            )
            return

        await _defer(interaction, ephemeral=False)

        try:
            if imagen is not None:
                raw = await _read_attachment_bytes(imagen)
            elif url is not None and str(url).strip():
                raw = await download_asset(url)
            else:
                raw_recent = await _find_recent_image_bytes(interaction.channel)
                if raw_recent is None:
                    raise StealError(
                        "No se encontró ninguna imagen. Adjunta un archivo, pasa una URL pública "
                        "o asegúrate de que haya una imagen reciente en el canal."
                    )
                raw = raw_recent

            emoji_bytes, is_anim = await asyncio.to_thread(
                prepare_emoji_bytes,
                raw,
                force_square=True,
            )
        except StealError as exc:
            await _reply(interaction, embed=_embed("No se pudo convertir la imagen", str(exc)), ephemeral=True)
            return

        emoji_limit = int(getattr(guild, "emoji_limit", 50) or 50)
        existing = list(getattr(guild, "emojis", ()) or ())
        used = sum(1 for e in existing if bool(getattr(e, "animated", False)) == is_anim)
        if used >= emoji_limit:
            kind_label = "animados" if is_anim else "estáticos"
            await _reply(
                interaction,
                embed=_embed(
                    "Límite de emojis alcanzado",
                    f"No quedan espacios disponibles para emojis {kind_label} (**{used}/{emoji_limit}**).",
                ),
                ephemeral=True,
            )
            return

        try:
            created = await guild.create_custom_emoji(
                name=clean_name,
                image=emoji_bytes,
                reason=f"Null /importar imagen por {interaction.user}",
            )
        except discord.Forbidden:
            await _reply(
                interaction,
                embed=_embed("Permisos insuficientes", "No tengo permiso para crear emojis en este servidor."),
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await _reply(
                interaction,
                embed=_embed("Error de Discord", f"No se pudo crear el emoji (HTTP {getattr(exc, 'status', '?')})."),
                ephemeral=True,
            )
            return

        created_name = getattr(created, "name", clean_name)
        fmt_label = "GIF animado" if is_anim else "PNG 128×128"
        size_kb = len(emoji_bytes) / 1024
        thumb = str(getattr(created, "url", "") or "").strip() or None

        await _reply(
            interaction,
            embed=_embed(
                "Emoji importado",
                f"{created} `:{created_name}:` importado correctamente al servidor.",
                fields=[
                    ("Formato", fmt_label, True),
                    ("Tamaño", f"{size_kb:.1f} KiB", True),
                ],
                thumbnail_url=thumb,
            ),
        )

    tree.add_command(importar_group)


__all__ = [
    "ACCENT",
    "BOT_NAME",
    "MAX_EMOJI_BYTES",
    "MAX_STEAL_BATCH",
    "MAX_STICKER_BYTES",
    "ParsedEmoji",
    "StealError",
    "check_role_hierarchy",
    "download_asset",
    "parse_emojis_input",
    "prepare_emoji_bytes",
    "prepare_sticker_bytes",
    "register_steal_commands",
    "sanitize_emoji_name",
    "sanitize_sticker_name",
]
