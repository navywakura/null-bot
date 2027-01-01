"""Comandos de información de usuario/servidor/rol/canal, historial y snipe/editsnipe."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import shutil
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import aiohttp
import discord
from discord import app_commands
from PIL import Image

from . import cards, i18n
from .present import ACCENT

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
SNIPE_MAXLEN = 15
VIEW_TIMEOUT = 120.0
PROFILE_VIEW_TIMEOUT = 180.0
AVATARS_PER_PAGE = 25
NAMES_PER_PAGE = 10
AVATAR_CACHE_MAX_PER_USER = 100
_AVATAR_MAX_BYTES = 4 * 1024 * 1024
_AVATAR_ALLOWED_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})
_AVATAR_FETCH_SEM: asyncio.Semaphore | None = None
_BG_AVATAR_TASKS: set[asyncio.Task[Any]] = set()
_SNAPSHOT_SEEN: dict[tuple[int, str, int, int], tuple[Any, ...]] = {}
_SNAPSHOT_SEEN_MAX = 4096

_EVERYONE_HERE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_USER_ID_RE = re.compile(r"^(?:<@!?(\d{1,22})>|(\d{1,22}))$")
_GUILD_ID_RE = re.compile(r"^(\d{1,22})$")
_MAX_SNOWFLAKE = (1 << 64) - 1

_PUBLIC_FLAG_LABELS: tuple[tuple[str, str], ...] = (
    ("staff", "Personal de Discord"),
    ("partner", "Socio de Discord"),
    ("hypesquad", "Eventos HypeSquad"),
    ("bug_hunter", "Cazador de Bugs"),
    ("bug_hunter_level_2", "Cazador de Bugs Nv. 2"),
    ("hypesquad_bravery", "HypeSquad Bravery"),
    ("hypesquad_brilliance", "HypeSquad Brilliance"),
    ("hypesquad_balance", "HypeSquad Balance"),
    ("early_supporter", "Early Supporter"),
    ("verified_bot", "Bot verificado"),
    ("early_verified_bot_developer", "Desarrollador verificado"),
    ("verified_bot_developer", "Desarrollador verificado"),
    ("discord_certified_moderator", "Moderador certificado"),
    ("active_developer", "Desarrollador activo"),
    ("spammer", "Marcado como spam"),
)

_VERIFICATION_LEVEL_LABELS: dict[str, str] = {
    "none": "Ninguna",
    "low": "Baja",
    "medium": "Media",
    "high": "Alta",
    "highest": "Máxima",
}

_CONTENT_FILTER_LABELS: dict[str, str] = {
    "disabled": "Desactivado",
    "no_role": "Miembros sin rol",
    "all_members": "Todos los miembros",
}

_MFA_LEVEL_LABELS: dict[str, str] = {
    "disabled": "Desactivado",
    "require_2fa": "Requerido",
}

_GUILD_FEATURE_LABELS: dict[str, str] = {
    "COMMUNITY": "Comunidad",
    "DISCOVERABLE": "Descubrible",
    "PARTNERED": "Socio de Discord",
    "VERIFIED": "Verificado",
    "VANITY_URL": "URL personalizada",
    "BANNER": "Banner",
    "INVITE_SPLASH": "Fondo de invitación",
    "ANIMATED_ICON": "Icono animado",
    "ANIMATED_BANNER": "Banner animado",
    "NEWS": "Canales de anuncios",
    "WELCOME_SCREEN_ENABLED": "Pantalla de bienvenida",
    "MEMBER_VERIFICATION_GATE_ENABLED": "Verificación de miembros",
    "PREVIEW_ENABLED": "Vista previa pública",
    "ROLE_ICONS": "Iconos de roles",
    "AUTO_MODERATION": "AutoMod",
    "THREADS_ENABLED": "Hilos",
    "PRIVATE_THREADS": "Hilos privados",
    "SOUNDBOARD": "Panel de sonidos",
    "MONETIZATION_ENABLED": "Monetización",
    "CREATOR_MONETIZABLE_PROVISIONAL": "Monetización de creador",
    "TICKETED_EVENTS_ENABLED": "Eventos con entradas",
    "VIP_REGIONS": "Regiones VIP",
    "RAID_ALERTS_DISABLED": "Alertas de raid desactivadas",
    "ENABLED_DISCOVERABLE_BEFORE": "Descubrible anteriormente",
}

_KEY_ROLE_PERMS: tuple[tuple[str, str], ...] = (
    ("administrator", "Administrador"),
    ("manage_guild", "Gestionar servidor"),
    ("manage_channels", "Gestionar canales"),
    ("manage_roles", "Gestionar roles"),
    ("manage_messages", "Gestionar mensajes"),
    ("manage_webhooks", "Gestionar webhooks"),
    ("manage_threads", "Gestionar hilos"),
    ("manage_nicknames", "Gestionar apodos"),
    ("kick_members", "Expulsar miembros"),
    ("ban_members", "Banear miembros"),
    ("moderate_members", "Aislar miembros"),
    ("mention_everyone", "Mencionar @\u200beveryone/@\u200bhere"),
    ("view_audit_log", "Ver registro de auditoría"),
    ("mute_members", "Silenciar en voz"),
    ("deafen_members", "Ensordecer en voz"),
    ("move_members", "Mover miembros en voz"),
)

_OVERWRITE_PERM_LABELS: dict[str, str] = {
    "view_channel": "Ver canal",
    "send_messages": "Enviar mensajes",
    "send_messages_in_threads": "Mensajes en hilos",
    "read_message_history": "Leer historial",
    "manage_channels": "Gestionar canal",
    "manage_messages": "Gestionar mensajes",
    "manage_permissions": "Gestionar permisos",
    "manage_webhooks": "Gestionar webhooks",
    "attach_files": "Adjuntar archivos",
    "embed_links": "Insertar enlaces",
    "add_reactions": "Añadir reacciones",
    "mention_everyone": "Mencionar todos",
    "connect": "Conectar",
    "speak": "Hablar",
    "stream": "Transmitir",
    "mute_members": "Silenciar",
    "deafen_members": "Ensordecer",
    "move_members": "Mover miembros",
}

_CHANNEL_TYPE_LABELS: dict[str, str] = {
    "text": "Texto",
    "voice": "Voz",
    "category": "Categoría",
    "news": "Anuncios",
    "stage_voice": "Escenario",
    "forum": "Foro",
    "media": "Multimedia",
    "public_thread": "Hilo público",
    "private_thread": "Hilo privado",
    "news_thread": "Hilo de anuncios",
}


@dataclass(slots=True)
class DeletedMessageEntry:
    channel_id: int
    guild_id: int | None
    message_id: int
    author_id: int
    author_name: str
    author_username: str
    author_avatar: str
    content: str
    attachments: list[dict[str, str]] = field(default_factory=list)
    stickers: list[dict[str, str]] = field(default_factory=list)
    created_at: int = 0
    deleted_at: int = 0


@dataclass(slots=True)
class EditedMessageEntry:
    channel_id: int
    guild_id: int | None
    message_id: int
    author_id: int
    author_name: str
    author_username: str
    author_avatar: str
    before_content: str
    after_content: str
    jump_url: str = ""
    edited_at: int = 0


DELETED_SNIPES: dict[int, deque[DeletedMessageEntry]] = {}
EDITED_SNIPES: dict[int, deque[EditedMessageEntry]] = {}


def clear_snipe_cache(channel_id: int | None = None) -> None:
    """Limpia la caché en memoria de snipe y editsnipe (global o para un canal)."""
    if channel_id is None:
        DELETED_SNIPES.clear()
        EDITED_SNIPES.clear()
        return
    cid = int(channel_id)
    DELETED_SNIPES.pop(cid, None)
    EDITED_SNIPES.pop(cid, None)


def get_deleted_snipes(channel_id: int) -> list[DeletedMessageEntry]:
    """Devuelve hasta 15 mensajes eliminados recientes de `channel_id` (más reciente primero)."""
    dq = DELETED_SNIPES.get(int(channel_id))
    return list(dq) if dq else []


def get_edited_snipes(channel_id: int) -> list[EditedMessageEntry]:
    """Devuelve hasta 15 mensajes editados recientes de `channel_id` (más reciente primero)."""
    dq = EDITED_SNIPES.get(int(channel_id))
    return list(dq) if dq else []


def sanitize_mentions(text: str | None) -> str:
    """Neutraliza menciones peligrosas (`@everyone`, `@here` y menciones de rol `<@&id>`)."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = _EVERYONE_HERE_RE.sub(lambda m: f"@\u200b{m.group(1)}", raw)
    cleaned = _ROLE_MENTION_RE.sub(lambda m: f"<@\u200b&{m.group(1)}>", cleaned)
    return cleaned


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _to_ts(value: Any, *, fallback: int | None = None) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp())
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    return int(time.time()) if fallback is None else int(fallback)


def _get_db(store_or_db: Any) -> sqlite3.Connection | None:
    if store_or_db is None:
        return None
    if isinstance(store_or_db, sqlite3.Connection):
        return store_or_db
    db = getattr(store_or_db, "db", None)
    if isinstance(db, sqlite3.Connection):
        return db
    return db


def _is_dm_channel(channel: Any) -> bool:
    if channel is None:
        return False
    if isinstance(channel, discord.DMChannel):
        return True
    ch_type = getattr(channel, "type", None)
    if ch_type == discord.ChannelType.private:
        return True
    return getattr(ch_type, "name", "") == "private"


def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.strip().startswith(("http://", "https://"))


def _code_inline(text: str) -> str:
    return str(text or "").replace("`", "'")


def _parse_user_id(raw: str | None) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    match = _USER_ID_RE.match(text)
    if match is None:
        return None
    digits = match.group(1) or match.group(2)
    value = int(digits)
    if value <= 0 or value > _MAX_SNOWFLAKE:
        return None
    return value


def _parse_guild_id(raw: str | None) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    match = _GUILD_ID_RE.match(text)
    if match is None:
        return None
    value = int(match.group(1))
    if value <= 0 or value > _MAX_SNOWFLAKE:
        return None
    return value


def _format_public_flags(*objs: Any) -> str:
    seen: set[str] = set()
    labels: list[str] = []
    for obj in objs:
        if obj is None:
            continue
        flags = getattr(obj, "public_flags", None)
        if flags is None:
            continue
        for attr, label in _PUBLIC_FLAG_LABELS:
            if label in seen:
                continue
            if bool(getattr(flags, attr, False)):
                seen.add(label)
                labels.append(label)
    return " · ".join(labels)


def _format_guild_features(features: Any, *, max_items: int = 16, max_chars: int = 1024) -> str:
    raw_list = [str(f).strip() for f in (features or []) if str(f).strip()]
    if not raw_list:
        return ""
    notable: list[str] = []
    other: list[str] = []
    seen: set[str] = set()
    for feat in raw_list:
        key = feat.upper()
        if key in _GUILD_FEATURE_LABELS:
            label = _GUILD_FEATURE_LABELS[key]
            if label not in seen:
                seen.add(label)
                notable.append(label)
        else:
            label = key.replace("_", " ").capitalize()
            if label not in seen:
                seen.add(label)
                other.append(label)
    ordered = notable + other
    total = len(ordered)
    shown: list[str] = []
    sep = ", "
    for idx, item in enumerate(ordered[:max_items]):
        remaining = total - (idx + 1)
        suffix = f"… (+{remaining} más)" if remaining > 0 else ""
        candidate = sep.join([*shown, item]) + (f"{sep}{suffix}" if suffix else "")
        if len(candidate) > max_chars:
            break
        shown.append(item)
    if not shown:
        return _clip(ordered[0], max_chars)
    omitted = total - len(shown)
    text = sep.join(shown)
    if omitted > 0:
        text += f" (+{omitted} más)"
    return _clip(text, max_chars)


def _enum_label(value: Any, mapping: dict[str, str], *, int_map: dict[int, str] | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, int) and not isinstance(value, bool) and int_map and value in int_map:
        return int_map[value]
    name = getattr(value, "name", None)
    if isinstance(name, str) and name.lower() in mapping:
        return mapping[name.lower()]
    raw = str(value).strip()
    if raw.lower() in mapping:
        return mapping[raw.lower()]
    return raw


def _build_error_embed(title: str, message: str) -> discord.Embed:
    embed = discord.Embed(
        title=_clip(title, 256),
        description=_clip(message, 4096),
        color=ACCENT,
    )
    embed.set_footer(text="Null")
    return embed


def _trim_embed_to_6000(embed: discord.Embed, *, limit: int = 6000) -> discord.Embed:
    """Asegura que la suma total de caracteres del embed nunca exceda el límite de Discord."""
    if len(embed) <= limit:
        return embed
    for idx in range(len(embed.fields) - 1, -1, -1):
        excess = len(embed) - limit
        if excess <= 0:
            break
        fld = embed.fields[idx]
        cur_val = str(fld.value or "")
        if len(cur_val) > 32:
            new_len = max(16, len(cur_val) - excess - 2)
            embed.set_field_at(idx, name=fld.name, value=_clip(cur_val, new_len), inline=fld.inline)
    if len(embed) > limit and embed.description:
        excess = len(embed) - limit
        embed.description = _clip(embed.description, max(16, len(embed.description) - excess - 2))
    return embed


def _avatar_url_from_user(user: Any) -> str:
    asset = getattr(user, "display_avatar", None) or getattr(user, "avatar", None)
    raw = getattr(asset, "url", None)
    return raw.strip() if _is_http_url(raw) else ""


def _high_res_url(asset: Any, size: int = 1024) -> str:
    if asset is None:
        return ""
    with_size = getattr(asset, "with_size", None)
    if callable(with_size):
        try:
            sized = with_size(size)
            url = getattr(sized, "url", None)
            if _is_http_url(url):
                return url.strip()
        except Exception:
            pass
    raw = getattr(asset, "url", None)
    return raw.strip() if _is_http_url(raw) else ""


def _extract_accent_color_value(user: Any) -> int | None:
    if user is None:
        return None
    for attr in ("accent_color", "accent_colour"):
        accent = getattr(user, attr, None)
        if accent is None:
            continue
        raw = getattr(accent, "value", accent)
        if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 0xFFFFFF:
            return raw
    return None


def _format_hex_color(color_value: int) -> str:
    return f"#{int(color_value) & 0xFFFFFF:06X}"


def _valid_asset(asset: Any) -> Any:
    if asset is None:
        return None
    return asset if _high_res_url(asset) else None


def _is_distinct_asset(candidate: Any, baseline: Any) -> bool:
    cand = _valid_asset(candidate)
    if cand is None:
        return False
    base = _valid_asset(baseline)
    if base is None:
        return True
    cand_url = _high_res_url(cand, size=1024)
    base_url = _high_res_url(base, size=1024)
    if cand_url == base_url:
        return False
    cand_key = getattr(cand, "key", None)
    base_key = getattr(base, "key", None)
    if (
        isinstance(cand_key, str)
        and cand_key
        and isinstance(base_key, str)
        and base_key
        and cand_key == base_key
        and cand_url.split("?")[0] == base_url.split("?")[0]
    ):
        return False
    return True


def _resolve_global_avatar(target: Any, fetched: Any = None) -> Any:
    candidates = (
        getattr(fetched, "avatar", None) if fetched is not None else None,
        getattr(target, "avatar", None) if target is not None else None,
        getattr(fetched, "default_avatar", None) if fetched is not None else None,
        getattr(target, "default_avatar", None) if target is not None else None,
        getattr(fetched, "display_avatar", None) if fetched is not None else None,
        getattr(target, "display_avatar", None) if target is not None else None,
    )
    for asset in candidates:
        valid = _valid_asset(asset)
        if valid is not None:
            return valid
    return None


def _resolve_guild_avatar(member: Any, global_avatar: Any) -> Any:
    if member is None:
        return None
    guild_av = getattr(member, "guild_avatar", None)
    if _is_distinct_asset(guild_av, global_avatar):
        return guild_av
    return None


def _resolve_global_banner(fetched: Any, target: Any = None) -> Any:
    for obj in (fetched, target):
        if obj is None:
            continue
        banner = _valid_asset(getattr(obj, "banner", None))
        if banner is not None:
            return banner
    return None


def _resolve_guild_banner(member: Any) -> Any:
    if member is None:
        return None
    return _valid_asset(getattr(member, "guild_banner", None))


def _format_role_chips(roles: list[Any], *, max_roles: int = 15, max_chars: int = 1024) -> str:
    if not roles:
        return "Sin roles"
    total = len(roles)
    limit = min(total, max_roles)
    chips: list[str] = []
    sep = " · "
    for idx, role in enumerate(roles[:limit]):
        clean_name = _code_inline(sanitize_mentions(getattr(role, "name", "rol")).strip() or "rol")
        chip = f"`{_clip(clean_name, 100)}`"
        remaining = total - (idx + 1)
        suffix = f"{sep}… (+{remaining} más)" if remaining > 0 else ""
        candidate = sep.join([*chips, chip]) + suffix
        if len(candidate) > max_chars:
            if not chips:
                avail = max(8, max_chars - len(suffix) - 2)
                chips.append(f"`{_clip(clean_name, avail)}`")
            break
        chips.append(chip)
    omitted = total - len(chips)
    text = sep.join(chips)
    if omitted > 0:
        text += f"{sep}… (+{omitted} más)"
    return _clip(text, max_chars)


def _asset_download_links(asset: Any, size: int = 1024) -> str:
    """Construye enlaces de descarga PNG / JPG / WEBP (y GIF si es animado)."""
    if asset is None:
        return ""
    with_format = getattr(asset, "with_format", None)
    links: list[str] = []
    if callable(with_format):
        formats = ["png", "jpg", "webp"]
        is_anim = getattr(asset, "is_animated", None)
        if callable(is_anim):
            try:
                if is_anim():
                    formats.append("gif")
            except Exception:
                pass
        for fmt in formats:
            try:
                variant = asset.with_format(fmt)
                url = _high_res_url(variant, size=size)
                if url:
                    links.append(f"[{fmt.upper()}]({url})")
            except Exception:
                continue
    if links:
        return " · ".join(links)
    url = _high_res_url(asset, size=size)
    return f"[Abrir imagen]({url})" if url else ""


def _db_file_path(conn: sqlite3.Connection) -> str:
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if len(row) >= 3 and str(row[1]) == "main":
                return str(row[2] or "")
    except Exception:
        return ""
    return ""


def _avatar_cache_dir(store_or_db: Any) -> Path | None:
    conn = _get_db(store_or_db)
    if conn is None:
        return None
    db_file = _db_file_path(conn)
    if not db_file:
        return None
    try:
        return Path(db_file).resolve().parent / "avatars"
    except Exception:
        return None


def _invalidate_snapshot_cache(conn: sqlite3.Connection | None, user_id: int | None = None) -> None:
    if conn is None:
        return
    cid = id(conn)
    if user_id is None:
        for k in [k for k in _SNAPSHOT_SEEN if k[0] == cid]:
            _SNAPSHOT_SEEN.pop(k, None)
    else:
        uid = int(user_id)
        for k in [k for k in _SNAPSHOT_SEEN if k[0] == cid and k[2] == uid]:
            _SNAPSHOT_SEEN.pop(k, None)


def _is_cacheable_avatar_url(url: str) -> bool:
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in _AVATAR_ALLOWED_HOSTS


def _convert_avatar_to_webp(raw: bytes, *, size: int = 256) -> bytes | None:
    if not raw:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            frame = im.convert("RGBA")
            w, h = frame.size
            side = min(w, h)
            if side <= 0:
                return None
            left = (w - side) // 2
            top = (h - side) // 2
            cropped = frame.crop((left, top, left + side, top + side))
            if side != size:
                cropped = cropped.resize((size, size), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            cropped.save(out, format="WEBP", quality=82, method=4)
            return out.getvalue()
    except Exception:
        return None


def _safe_avatar_filename(avatar_hash: str, avatar_url: str, row_id: int) -> str:
    h = re.sub(r"[^a-zA-Z0-9_-]", "", str(avatar_hash or ""))[:48]
    if not h:
        h = hashlib.sha256(f"{row_id}:{avatar_url}".encode("utf-8", errors="ignore")).hexdigest()[:24]
    return f"{h}.webp"


def _prune_user_avatar_dir(user_dir: Path) -> None:
    try:
        files = sorted(
            (p for p in user_dir.glob("*.webp") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in files[AVATAR_CACHE_MAX_PER_USER:]:
            stale.unlink(missing_ok=True)
    except Exception:
        pass


def init_info_tables(db: Any) -> None:
    """Crea de forma idempotente las tablas `name_history`, `avatar_history` y `history_privacy`."""
    conn = _get_db(db)
    if conn is None:
        return
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS name_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            guild_id INTEGER DEFAULT 0,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            recorded_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS name_history_user_ts
            ON name_history(user_id, recorded_at);

        CREATE TABLE IF NOT EXISTS avatar_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL DEFAULT 0,
            avatar_url TEXT NOT NULL,
            avatar_hash TEXT DEFAULT '',
            local_path TEXT NOT NULL DEFAULT '',
            is_animated INTEGER NOT NULL DEFAULT 0,
            expired INTEGER NOT NULL DEFAULT 0,
            recorded_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS avatar_history_user_ts
            ON avatar_history(user_id, recorded_at);

        CREATE TABLE IF NOT EXISTS history_privacy(
            user_id INTEGER PRIMARY KEY,
            block_names INTEGER NOT NULL DEFAULT 0,
            block_avatars INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL
        );
        """
    )
    # Migración idempotente para bases de datos existentes
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(avatar_history)").fetchall()}
    migrations = (
        ("guild_id", "ALTER TABLE avatar_history ADD COLUMN guild_id INTEGER NOT NULL DEFAULT 0"),
        ("local_path", "ALTER TABLE avatar_history ADD COLUMN local_path TEXT NOT NULL DEFAULT ''"),
        ("is_animated", "ALTER TABLE avatar_history ADD COLUMN is_animated INTEGER NOT NULL DEFAULT 0"),
        ("expired", "ALTER TABLE avatar_history ADD COLUMN expired INTEGER NOT NULL DEFAULT 0"),
    )
    migrated = False
    for col_name, ddl in migrations:
        if col_name not in cols:
            conn.execute(ddl)
            migrated = True
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS avatar_history_user_guild_ts
            ON avatar_history(user_id, guild_id, recorded_at)
        """
    )
    if migrated and conn.isolation_level is not None:
        conn.commit()
    _invalidate_snapshot_cache(conn)


def get_history_privacy(store: Any, user_id: int) -> dict[str, bool]:
    """Devuelve las preferencias de privacidad de historial de nombres/avatares de un usuario."""
    conn = _get_db(store)
    if conn is None or not user_id:
        return {"block_names": False, "block_avatars": False}
    uid = int(user_id)
    try:
        row = conn.execute(
            "SELECT block_names, block_avatars FROM history_privacy WHERE user_id = ?",
            (uid,),
        ).fetchone()
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return {"block_names": False, "block_avatars": False}
    if row is None:
        return {"block_names": False, "block_avatars": False}
    return {
        "block_names": bool(row[0]),
        "block_avatars": bool(row[1]),
    }


def set_history_privacy(
    store: Any,
    user_id: int,
    *,
    block_names: bool | None = None,
    block_avatars: bool | None = None,
    now: int | None = None,
) -> dict[str, bool]:
    """Actualiza el bloqueo de registro/visibilidad de nombres y/o avatares del usuario."""
    conn = _get_db(store)
    if conn is None or not user_id:
        return {"block_names": False, "block_avatars": False}
    uid = int(user_id)
    ts = int(time.time()) if now is None else int(now)
    current = get_history_privacy(conn, uid)
    new_names = current["block_names"] if block_names is None else bool(block_names)
    new_avatars = current["block_avatars"] if block_avatars is None else bool(block_avatars)
    try:
        conn.execute(
            """
            INSERT INTO history_privacy(user_id, block_names, block_avatars, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                block_names = excluded.block_names,
                block_avatars = excluded.block_avatars,
                updated_at = excluded.updated_at
            """,
            (uid, int(new_names), int(new_avatars), ts),
        )
        if conn.isolation_level is not None:
            conn.commit()
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return set_history_privacy(
            conn, uid, block_names=new_names, block_avatars=new_avatars, now=ts
        )
    _invalidate_snapshot_cache(conn, uid)
    return {"block_names": new_names, "block_avatars": new_avatars}


def clear_user_history(
    store: Any,
    user_id: int,
    *,
    names: bool = True,
    avatars: bool = True,
) -> dict[str, int]:
    """Elimina permanentemente el historial guardado y las copias locales de avatares del usuario."""
    conn = _get_db(store)
    if conn is None or not user_id:
        return {"names_deleted": 0, "avatars_deleted": 0}
    uid = int(user_id)
    names_del = 0
    avatars_del = 0
    try:
        if names:
            cur = conn.execute("DELETE FROM name_history WHERE user_id = ?", (uid,))
            names_del = int(cur.rowcount or 0)
        if avatars:
            cur = conn.execute("DELETE FROM avatar_history WHERE user_id = ?", (uid,))
            avatars_del = int(cur.rowcount or 0)
        if conn.isolation_level is not None:
            conn.commit()
    except sqlite3.OperationalError:
        init_info_tables(conn)
    if avatars:
        cache_dir = _avatar_cache_dir(conn)
        if cache_dir is not None:
            shutil.rmtree(cache_dir / str(uid), ignore_errors=True)
    _invalidate_snapshot_cache(conn, uid)
    return {"names_deleted": names_del, "avatars_deleted": avatars_del}


def count_user_history(
    store: Any,
    user_id: int,
    *,
    guild_id: int | None = None,
) -> dict[str, int]:
    """Cuenta registros almacenados de nombres y avatares activos del usuario."""
    conn = _get_db(store)
    if conn is None or not user_id:
        return {"names": 0, "avatars": 0}
    uid = int(user_id)
    try:
        n_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM name_history WHERE user_id = ?",
                (uid,),
            ).fetchone()[0]
        )
        if guild_id is not None:
            a_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM avatar_history
                    WHERE user_id = ? AND COALESCE(expired, 0) = 0
                      AND (COALESCE(guild_id, 0) = 0 OR guild_id = ?)
                    """,
                    (uid, int(guild_id)),
                ).fetchone()[0]
            )
        else:
            a_cnt = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM avatar_history
                    WHERE user_id = ? AND COALESCE(expired, 0) = 0
                    """,
                    (uid,),
                ).fetchone()[0]
            )
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return {"names": 0, "avatars": 0}
    return {"names": n_cnt, "avatars": a_cnt}


def _insert_name_if_changed(
    conn: sqlite3.Connection,
    user_id: int,
    guild_id: int,
    kind: str,
    value: str,
    recorded_at: int,
) -> bool:
    clean = str(value or "").strip()
    if not clean:
        return False
    row = conn.execute(
        """
        SELECT value FROM name_history
        WHERE user_id = ? AND guild_id = ? AND kind = ?
        ORDER BY recorded_at DESC, id DESC
        LIMIT 1
        """,
        (user_id, guild_id, kind),
    ).fetchone()
    if row is not None and str(row[0]) == clean:
        return False
    conn.execute(
        """
        INSERT INTO name_history(user_id, guild_id, kind, value, recorded_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, guild_id, kind, clean, recorded_at),
    )
    return True


def _insert_avatar_if_changed(
    conn: sqlite3.Connection,
    user_id: int,
    avatar_url: str,
    avatar_hash: str,
    recorded_at: int,
    *,
    guild_id: int = 0,
    is_animated: bool = False,
) -> int | None:
    clean_url = str(avatar_url or "").strip()
    clean_hash = str(avatar_hash or "").strip()
    if not clean_url:
        return None
    gid = int(guild_id or 0)
    row = conn.execute(
        """
        SELECT avatar_url, avatar_hash FROM avatar_history
        WHERE user_id = ? AND COALESCE(guild_id, 0) = ?
        ORDER BY recorded_at DESC, id DESC
        LIMIT 1
        """,
        (user_id, gid),
    ).fetchone()
    if row is not None:
        prev_url = str(row[0] or "")
        prev_hash = str(row[1] or "")
        if clean_hash and prev_hash and clean_hash == prev_hash:
            return None
        if clean_url == prev_url:
            return None
    cur = conn.execute(
        """
        INSERT INTO avatar_history(
            user_id, guild_id, avatar_url, avatar_hash, local_path, is_animated, expired, recorded_at
        )
        VALUES (?, ?, ?, ?, '', ?, 0, ?)
        """,
        (user_id, gid, clean_url, clean_hash, int(bool(is_animated)), recorded_at),
    )
    return int(cur.lastrowid or 0) or None


async def cache_avatar_row(
    store: Any,
    user_id: int,
    row_id: int,
    avatar_url: str,
    avatar_hash: str = "",
    *,
    session: aiohttp.ClientSession | None = None,
) -> bytes | None:
    """Descarga y guarda localmente en WebP 256×256 un avatar para evitar 404 futuros del CDN."""
    conn = _get_db(store)
    if conn is None or not user_id or not row_id:
        return None
    uid = int(user_id)
    rid = int(row_id)

    # Si el usuario activó bloqueo mientras estaba en cola, no descargamos ni guardamos nada
    if get_history_privacy(conn, uid)["block_avatars"]:
        return None

    try:
        existing = conn.execute(
            "SELECT local_path, expired FROM avatar_history WHERE id = ?",
            (rid,),
        ).fetchone()
    except sqlite3.OperationalError:
        existing = None
    if existing is not None:
        lp = str(existing[0] or "").strip()
        if lp:
            p = Path(lp)
            if p.is_file():
                try:
                    return p.read_bytes()
                except Exception:
                    pass
        if int(existing[1] or 0) == 1:
            return None

    if not _is_cacheable_avatar_url(avatar_url):
        return None

    global _AVATAR_FETCH_SEM
    if _AVATAR_FETCH_SEM is None:
        _AVATAR_FETCH_SEM = asyncio.Semaphore(4)

    raw_bytes: bytes | None = None
    http_status = 0
    async with _AVATAR_FETCH_SEM:
        own_session = session is None
        sess = session
        try:
            if own_session:
                timeout = aiohttp.ClientTimeout(total=8)
                sess = aiohttp.ClientSession(
                    timeout=timeout,
                    headers={"User-Agent": "NullBot/2.3.8"},
                )
            assert sess is not None
            async with sess.get(avatar_url) as resp:
                http_status = int(resp.status)
                if http_status == 200:
                    buf = bytearray()
                    too_big = False
                    async for chunk in resp.content.iter_chunked(65536):
                        buf.extend(chunk)
                        if len(buf) > _AVATAR_MAX_BYTES:
                            too_big = True
                            break
                    if not too_big and buf:
                        raw_bytes = bytes(buf)
        except Exception:
            log.debug("avatar_cache_fetch_failed uid=%s row=%s", uid, rid, exc_info=True)
            return None
        finally:
            if own_session and sess is not None:
                await sess.close()

    if http_status in (404, 410):
        try:
            conn.execute("UPDATE avatar_history SET expired = 1 WHERE id = ?", (rid,))
            if conn.isolation_level is not None:
                conn.commit()
        except Exception:
            pass
        return None

    if not raw_bytes:
        return None

    webp_bytes = await asyncio.to_thread(_convert_avatar_to_webp, raw_bytes, size=256)
    if not webp_bytes:
        return None

    # Re-comprobar privacidad tras la descarga antes de escribir a disco
    if get_history_privacy(conn, uid)["block_avatars"]:
        return None

    cache_dir = _avatar_cache_dir(conn)
    saved_path = ""
    if cache_dir is not None:
        try:
            user_dir = cache_dir / str(uid)
            user_dir.mkdir(parents=True, exist_ok=True)
            fname = _safe_avatar_filename(avatar_hash, avatar_url, rid)
            dest = user_dir / fname
            tmp_dest = user_dir / f".{fname}.{os.getpid()}.tmp"
            tmp_dest.write_bytes(webp_bytes)
            os.replace(tmp_dest, dest)
            saved_path = str(dest)
            _prune_user_avatar_dir(user_dir)
        except Exception:
            log.debug("avatar_cache_write_failed uid=%s row=%s", uid, rid, exc_info=True)
            saved_path = ""

    if saved_path:
        try:
            conn.execute(
                "UPDATE avatar_history SET local_path = ?, expired = 0 WHERE id = ?",
                (saved_path, rid),
            )
            if conn.isolation_level is not None:
                conn.commit()
        except Exception:
            pass
    return webp_bytes


def schedule_avatar_cache(
    store: Any,
    user_id: int,
    row_id: int,
    avatar_url: str,
    avatar_hash: str = "",
) -> None:
    """Programa en segundo plano la descarga local del avatar recién registrado."""
    if not _is_cacheable_avatar_url(avatar_url):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if len(_BG_AVATAR_TASKS) >= 64:
        return

    async def _runner() -> None:
        try:
            await cache_avatar_row(store, user_id, row_id, avatar_url, avatar_hash)
        except Exception:
            log.debug("avatar_bg_cache_error uid=%s row=%s", user_id, row_id, exc_info=True)

    task = loop.create_task(_runner())
    _BG_AVATAR_TASKS.add(task)
    task.add_done_callback(_BG_AVATAR_TASKS.discard)


async def backfill_avatar_cache(store: Any, *, max_rows: int = 250) -> dict[str, int]:
    """Cachea localmente avatares antiguos aún vivos en CDN y marca como expirados los 404."""
    conn = _get_db(store)
    if conn is None:
        return {"cached": 0, "expired": 0}
    try:
        rows = conn.execute(
            """
            SELECT a.id, a.user_id, a.avatar_url, a.avatar_hash
            FROM avatar_history a
            LEFT JOIN history_privacy p ON p.user_id = a.user_id
            WHERE COALESCE(a.local_path, '') = ''
              AND COALESCE(a.expired, 0) = 0
              AND COALESCE(p.block_avatars, 0) = 0
            ORDER BY a.recorded_at DESC, a.id DESC
            LIMIT ?
            """,
            (max(1, int(max_rows)),),
        ).fetchall()
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return {"cached": 0, "expired": 0}
    if not rows:
        return {"cached": 0, "expired": 0}

    cached = 0
    expired = 0
    timeout = aiohttp.ClientTimeout(total=8)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "NullBot/2.3.8"}) as sess:
        for r in rows:
            rid, uid, url, h = int(r[0]), int(r[1]), str(r[2]), str(r[3] or "")
            if not _is_cacheable_avatar_url(url):
                continue
            blob = await cache_avatar_row(conn, uid, rid, url, h, session=sess)
            if blob:
                cached += 1
            else:
                try:
                    chk = conn.execute("SELECT expired FROM avatar_history WHERE id = ?", (rid,)).fetchone()
                    if chk and int(chk[0] or 0) == 1:
                        expired += 1
                except Exception:
                    pass
            await asyncio.sleep(0.08)
    log.info("avatar_cache_backfill done cached=%s expired=%s scanned=%s", cached, expired, len(rows))
    return {"cached": cached, "expired": expired}


def _avatar_is_animated(asset: Any, avatar_hash: str) -> bool:
    if avatar_hash.startswith("a_"):
        return True
    fn = getattr(asset, "is_animated", None)
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    return False


def track_user_snapshot(
    store: Any,
    user: Any,
    member: Any = None,
    *,
    now: int | None = None,
    schedule_cache: bool = True,
) -> bool:
    """Registra cambios deduplicados de username, global_name, apodo y avatares (global + servidor)."""
    if user is None or getattr(user, "bot", False):
        return False
    if member is not None and getattr(member, "bot", False):
        return False
    conn = _get_db(store)
    if conn is None:
        return False
    uid = getattr(user, "id", None)
    if not uid:
        return False
    uid = int(uid)
    ts = int(time.time()) if now is None else int(now)

    priv = get_history_privacy(conn, uid)
    block_names = priv["block_names"]
    block_avatars = priv["block_avatars"]
    if block_names and block_avatars:
        return False

    effective_member = member if member is not None else (
        user if getattr(user, "guild", None) is not None else None
    )

    username = str(getattr(user, "name", "") or "").strip()
    global_name = str(getattr(user, "global_name", "") or "").strip()
    guild_id = 0
    nick = ""
    if effective_member is not None:
        guild_obj = getattr(effective_member, "guild", None)
        guild_id = int(getattr(guild_obj, "id", 0) or 0)
        nick = str(getattr(effective_member, "nick", "") or "").strip()

    # Avatar global (en Member, `.avatar` es el global; `.guild_avatar` es el de servidor)
    global_asset = getattr(user, "avatar", None)
    if global_asset is None and effective_member is not None:
        global_asset = getattr(effective_member, "avatar", None)
    if global_asset is None:
        global_asset = getattr(user, "display_avatar", None)
        if global_asset is None and effective_member is not None:
            global_asset = getattr(effective_member, "display_avatar", None)
    avatar_url = _high_res_url(global_asset, size=1024) if global_asset is not None else ""
    avatar_hash = str(getattr(global_asset, "key", "") or "").strip() if global_asset is not None else ""
    avatar_anim = _avatar_is_animated(global_asset, avatar_hash) if global_asset is not None else False

    # Avatar de servidor (Nitro) si existe y es distinto del global
    guild_avatar_url = ""
    guild_avatar_hash = ""
    guild_avatar_anim = False
    if guild_id and effective_member is not None:
        g_asset = getattr(effective_member, "guild_avatar", None)
        if g_asset is not None:
            g_url = _high_res_url(g_asset, size=1024)
            g_hash = str(getattr(g_asset, "key", "") or "").strip()
            if g_url and g_url != avatar_url and (not g_hash or g_hash != avatar_hash):
                guild_avatar_url = g_url
                guild_avatar_hash = g_hash
                guild_avatar_anim = _avatar_is_animated(g_asset, g_hash)

    db_key = _db_file_path(conn)
    cache_key = (id(conn), db_key, uid, guild_id)
    sig = (
        username,
        global_name,
        nick,
        avatar_hash,
        avatar_url,
        guild_avatar_hash,
        guild_avatar_url,
        block_names,
        block_avatars,
    )
    if _SNAPSHOT_SEEN.get(cache_key) == sig:
        return False

    new_avatars: list[tuple[int, str, str]] = []

    def _write() -> bool:
        changed = False
        if not block_names:
            if username:
                changed = _insert_name_if_changed(conn, uid, 0, "username", username, ts) or changed
            if global_name:
                changed = _insert_name_if_changed(conn, uid, 0, "global_name", global_name, ts) or changed
            if guild_id and nick:
                changed = _insert_name_if_changed(conn, uid, guild_id, "nick", nick, ts) or changed
        if not block_avatars:
            if avatar_url:
                rid = _insert_avatar_if_changed(
                    conn, uid, avatar_url, avatar_hash, ts, guild_id=0, is_animated=avatar_anim
                )
                if rid is not None:
                    changed = True
                    new_avatars.append((rid, avatar_url, avatar_hash))
            if guild_id and guild_avatar_url:
                grid = _insert_avatar_if_changed(
                    conn,
                    uid,
                    guild_avatar_url,
                    guild_avatar_hash,
                    ts,
                    guild_id=guild_id,
                    is_animated=guild_avatar_anim,
                )
                if grid is not None:
                    changed = True
                    new_avatars.append((grid, guild_avatar_url, guild_avatar_hash))
        if changed and conn.isolation_level is not None:
            conn.commit()
        return changed

    try:
        res = _write()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            try:
                init_info_tables(conn)
                res = _write()
            except Exception:
                log.debug("track_user_snapshot_retry_failed uid=%s", uid, exc_info=True)
                return False
        else:
            log.debug("track_user_snapshot_failed uid=%s", uid, exc_info=True)
            return False
    except Exception:
        log.debug("track_user_snapshot_failed uid=%s", uid, exc_info=True)
        return False

    if len(_SNAPSHOT_SEEN) >= _SNAPSHOT_SEEN_MAX:
        _SNAPSHOT_SEEN.clear()
    _SNAPSHOT_SEEN[cache_key] = sig

    if schedule_cache and new_avatars:
        for rid, a_url, a_hash in new_avatars:
            schedule_avatar_cache(conn, uid, rid, a_url, a_hash)
    return res


def track_user_change(
    store: Any,
    before: Any,
    after: Any,
    *,
    member_before: Any = None,
    member_after: Any = None,
    now: int | None = None,
    schedule_cache: bool = True,
) -> bool:
    """Registra `before` (si faltaba en BD) y luego `after` al detectar cambios en Discord."""
    ts = int(time.time()) if now is None else int(now)
    c1 = False
    if before is not None:
        c1 = track_user_snapshot(
            store,
            before,
            member=member_before,
            now=max(0, ts - 1),
            schedule_cache=schedule_cache,
        )
    c2 = False
    if after is not None:
        c2 = track_user_snapshot(
            store,
            after,
            member=member_after,
            now=ts,
            schedule_cache=schedule_cache,
        )
    return c1 or c2


def get_name_history(
    store: Any,
    user_id: int,
    *,
    guild_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Lee el historial de nombres de `user_id` filtrando apodos solo al `guild_id` actual."""
    conn = _get_db(store)
    if conn is None:
        return []
    uid = int(user_id)
    lim = max(1, int(limit))
    try:
        if guild_id is not None:
            rows = conn.execute(
                """
                SELECT id, user_id, guild_id, kind, value, recorded_at
                FROM name_history
                WHERE user_id = ?
                  AND (kind != 'nick' OR guild_id = ?)
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (uid, int(guild_id), lim),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, user_id, guild_id, kind, value, recorded_at
                FROM name_history
                WHERE user_id = ? AND kind != 'nick'
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (uid, lim),
            ).fetchall()
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return []
    return [
        {
            "id": int(r[0]),
            "user_id": int(r[1]),
            "guild_id": int(r[2]),
            "kind": str(r[3]),
            "value": str(r[4]),
            "recorded_at": int(r[5]),
        }
        for r in rows
    ]


def get_avatar_history(
    store: Any,
    user_id: int,
    *,
    guild_id: int | None = None,
    limit: int = 250,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    """Lee el historial de avatares registrados de `user_id` (global + del servidor actual)."""
    conn = _get_db(store)
    if conn is None:
        return []
    uid = int(user_id)
    lim = max(1, int(limit))
    exp_clause = "" if include_expired else "AND COALESCE(expired, 0) = 0"
    try:
        if guild_id is not None:
            rows = conn.execute(
                f"""
                SELECT id, user_id, COALESCE(guild_id, 0), avatar_url, avatar_hash,
                       COALESCE(local_path, ''), COALESCE(is_animated, 0),
                       COALESCE(expired, 0), recorded_at
                FROM avatar_history
                WHERE user_id = ?
                  AND (COALESCE(guild_id, 0) = 0 OR guild_id = ?)
                  {exp_clause}
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (uid, int(guild_id), lim),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT id, user_id, COALESCE(guild_id, 0), avatar_url, avatar_hash,
                       COALESCE(local_path, ''), COALESCE(is_animated, 0),
                       COALESCE(expired, 0), recorded_at
                FROM avatar_history
                WHERE user_id = ?
                  AND COALESCE(guild_id, 0) = 0
                  {exp_clause}
                ORDER BY recorded_at DESC, id DESC
                LIMIT ?
                """,
                (uid, lim),
            ).fetchall()
    except sqlite3.OperationalError:
        init_info_tables(conn)
        return []
    return [
        {
            "id": int(r[0]),
            "user_id": int(r[1]),
            "guild_id": int(r[2]),
            "avatar_url": str(r[3]),
            "avatar_hash": str(r[4] or ""),
            "local_path": str(r[5] or ""),
            "is_animated": bool(r[6]),
            "expired": bool(r[7]),
            "recorded_at": int(r[8]),
        }
        for r in rows
    ]


def record_deleted_message(message: Any) -> DeletedMessageEntry | None:
    """Almacena un mensaje eliminado en el buffer circular (máx. 15) del canal."""
    if message is None:
        return None
    author = getattr(message, "author", None)
    if author is None or getattr(author, "bot", False):
        return None
    channel = getattr(message, "channel", None)
    if channel is None or _is_dm_channel(channel):
        return None
    channel_id = getattr(channel, "id", None)
    if not channel_id:
        return None

    content = str(getattr(message, "content", "") or "")
    attachments: list[dict[str, str]] = []
    for att in getattr(message, "attachments", None) or []:
        url = str(getattr(att, "url", "") or "").strip()
        proxy_url = str(getattr(att, "proxy_url", "") or "").strip()
        raw_filename = str(getattr(att, "filename", "") or "").strip()
        if not url and not proxy_url and not raw_filename:
            continue
        attachments.append(
            {
                "filename": raw_filename or "archivo",
                "url": url,
                "proxy_url": proxy_url,
                "content_type": str(getattr(att, "content_type", "") or "").strip(),
            }
        )

    stickers: list[dict[str, str]] = []
    for st in getattr(message, "stickers", None) or []:
        st_name = str(getattr(st, "name", "") or "").strip()
        if st_name:
            stickers.append(
                {
                    "name": st_name,
                    "url": str(getattr(st, "url", "") or "").strip(),
                }
            )

    if not content.strip() and not attachments and not stickers:
        return None

    guild = getattr(message, "guild", None)
    guild_id = int(guild.id) if getattr(guild, "id", None) else None
    now_ts = int(time.time())
    created_ts = _to_ts(getattr(message, "created_at", None), fallback=now_ts)

    entry = DeletedMessageEntry(
        channel_id=int(channel_id),
        guild_id=guild_id,
        message_id=int(getattr(message, "id", 0) or 0),
        author_id=int(getattr(author, "id", 0) or 0),
        author_name=str(getattr(author, "display_name", None) or getattr(author, "name", "Usuario")),
        author_username=str(getattr(author, "name", "usuario")),
        author_avatar=_avatar_url_from_user(author),
        content=content,
        attachments=attachments,
        stickers=stickers,
        created_at=created_ts,
        deleted_at=now_ts,
    )
    buf = DELETED_SNIPES.get(entry.channel_id)
    if buf is None:
        buf = deque(maxlen=SNIPE_MAXLEN)
        DELETED_SNIPES[entry.channel_id] = buf
    buf.appendleft(entry)
    return entry


def record_edited_message(before: Any, after: Any) -> EditedMessageEntry | None:
    """Almacena un mensaje editado en el buffer circular (máx. 15) del canal."""
    if before is None or after is None:
        return None
    author = getattr(after, "author", None) or getattr(before, "author", None)
    if author is None or getattr(author, "bot", False):
        return None
    channel = getattr(after, "channel", None) or getattr(before, "channel", None)
    if channel is None or _is_dm_channel(channel):
        return None
    channel_id = getattr(channel, "id", None)
    if not channel_id:
        return None

    before_content = str(getattr(before, "content", "") or "")
    after_content = str(getattr(after, "content", "") or "")
    if before_content == after_content:
        return None

    guild = getattr(after, "guild", None) or getattr(before, "guild", None)
    guild_id = int(guild.id) if getattr(guild, "id", None) else None
    now_ts = int(time.time())
    edited_ts = _to_ts(getattr(after, "edited_at", None), fallback=now_ts)

    entry = EditedMessageEntry(
        channel_id=int(channel_id),
        guild_id=guild_id,
        message_id=int(getattr(after, "id", 0) or getattr(before, "id", 0) or 0),
        author_id=int(getattr(author, "id", 0) or 0),
        author_name=str(getattr(author, "display_name", None) or getattr(author, "name", "Usuario")),
        author_username=str(getattr(author, "name", "usuario")),
        author_avatar=_avatar_url_from_user(author),
        before_content=before_content,
        after_content=after_content,
        jump_url=str(getattr(after, "jump_url", "") or getattr(before, "jump_url", "") or "").strip(),
        edited_at=edited_ts,
    )
    buf = EDITED_SNIPES.get(entry.channel_id)
    if buf is None:
        buf = deque(maxlen=SNIPE_MAXLEN)
        EDITED_SNIPES[entry.channel_id] = buf
    buf.appendleft(entry)
    return entry


class PagerView(discord.ui.View):
    """Vista paginada minimalista con botones Anterior / Siguiente (timeout 120s)."""

    def __init__(
        self,
        pages: list[discord.Embed],
        *,
        owner_id: int,
        start_index: int = 0,
        timeout: float = VIEW_TIMEOUT,
    ):
        super().__init__(timeout=timeout)
        self.pages = pages
        self.owner_id = int(owner_id)
        self.index = max(0, min(int(start_index), max(0, len(pages) - 1)))
        self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        return self.pages[self.index]

    def _sync_buttons(self) -> None:
        total = max(1, len(self.pages))
        self.prev_button.disabled = self.index <= 0 or total <= 1
        self.next_button.disabled = self.index >= total - 1 or total <= 1
        self.counter_button.label = f"{self.index + 1} / {total}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.owner_id:
            return True
        await interaction.response.send_message(
            "Solo quien ejecutó el comando puede navegar este historial.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.index > 0:
            self.index -= 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        return

    @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.secondary)
    async def next_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.index < len(self.pages) - 1:
            self.index += 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True


def _resolve_guild_lang(store: Any, guild_id: int | None) -> str:
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            raw = fn(guild_id)
            if isinstance(raw, str):
                return i18n.normalize_lang(raw)
        except Exception:
            pass
    return "es"


def build_privacy_embed(
    store: Any,
    user: Any,
    *,
    guild_id: int | None = None,
    notice: str | None = None,
) -> discord.Embed:
    """Construye el panel efímero de privacidad del historial de nombres y avatares."""
    uid = int(getattr(user, "id", 0) or 0)
    priv = get_history_privacy(store, uid)
    counts = count_user_history(store, uid, guild_id=guild_id)
    n_state = "Bloqueado" if priv["block_names"] else "Activo"
    a_state = "Bloqueado" if priv["block_avatars"] else "Activo"
    desc_lines = [
        "Controla si Null registra y muestra tu historial en `/info names` y `/info avatars`.",
        "",
        f"• **Historial de nombres (`/info names`):** `{n_state}` ({counts['names']} registros)",
        f"• **Historial de avatares (`/info avatars`):** `{a_state}` ({counts['avatars']} registros)",
        "",
        "Al bloquear un historial, Null deja de registrar nuevos cambios y lo oculta al resto de usuarios. "
        "También puedes borrar definitivamente los datos ya guardados.",
    ]
    if notice:
        desc_lines.extend(["", f"**{notice}**"])
    embed = discord.Embed(
        title="Privacidad de historial",
        description="\n".join(desc_lines),
        color=ACCENT,
    )
    embed.set_footer(text=f"ID: {uid}")
    return embed


class HistoryPrivacyView(discord.ui.View):
    """Panel efímero para bloquear/desbloquear o borrar el historial propio de nombres y avatares."""

    def __init__(
        self,
        store: Any,
        user: Any,
        *,
        guild_id: int | None = None,
        timeout: float = PROFILE_VIEW_TIMEOUT,
    ):
        super().__init__(timeout=timeout)
        self.store = store
        self.user = user
        self.owner_id = int(getattr(user, "id", 0) or 0)
        self.guild_id = guild_id
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        priv = get_history_privacy(self.store, self.owner_id)
        self.toggle_names_button.label = (
            "Permitir nombres" if priv["block_names"] else "Bloquear nombres"
        )
        self.toggle_avatars_button.label = (
            "Permitir avatares" if priv["block_avatars"] else "Bloquear avatares"
        )
        both_blocked = priv["block_names"] and priv["block_avatars"]
        self.toggle_all_button.label = "Permitir todo" if both_blocked else "Bloquear todo"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.owner_id:
            return True
        await interaction.response.send_message(
            "Solo tú puedes modificar tu configuración de privacidad.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def _refresh(self, interaction: discord.Interaction, notice: str) -> None:
        self._sync_buttons()
        embed = build_privacy_embed(
            self.store,
            self.user,
            guild_id=self.guild_id,
            notice=notice,
        )
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Bloquear nombres", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_names_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        cur = get_history_privacy(self.store, self.owner_id)
        nxt = not cur["block_names"]
        set_history_privacy(self.store, self.owner_id, block_names=nxt)
        notice = (
            "Historial de nombres bloqueado."
            if nxt
            else "Historial de nombres activado de nuevo."
        )
        await self._refresh(interaction, notice)

    @discord.ui.button(label="Bloquear avatares", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_avatars_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        cur = get_history_privacy(self.store, self.owner_id)
        nxt = not cur["block_avatars"]
        set_history_privacy(self.store, self.owner_id, block_avatars=nxt)
        notice = (
            "Historial de avatares bloqueado."
            if nxt
            else "Historial de avatares activado de nuevo."
        )
        await self._refresh(interaction, notice)

    @discord.ui.button(label="Bloquear todo", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_all_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        cur = get_history_privacy(self.store, self.owner_id)
        nxt = not (cur["block_names"] and cur["block_avatars"])
        set_history_privacy(self.store, self.owner_id, block_names=nxt, block_avatars=nxt)
        notice = (
            "Registro y visibilidad de nombres y avatares bloqueados."
            if nxt
            else "Registro de nombres y avatares activado de nuevo."
        )
        await self._refresh(interaction, notice)

    @discord.ui.button(label="Borrar mi historial", style=discord.ButtonStyle.danger, row=1)
    async def wipe_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        res = clear_user_history(self.store, self.owner_id, names=True, avatars=True)
        notice = (
            f"Historial borrado permanentemente "
            f"({res['names_deleted']} nombres · {res['avatars_deleted']} avatares)."
        )
        await self._refresh(interaction, notice)

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True


async def _open_privacy_panel(store: Any, interaction: discord.Interaction) -> None:
    gid = getattr(interaction, "guild_id", None)
    view = HistoryPrivacyView(store, interaction.user, guild_id=gid)
    embed = build_privacy_embed(store, interaction.user, guild_id=gid)
    await interaction.response.send_message(
        embed=embed,
        view=view,
        ephemeral=True,
        allowed_mentions=NO_MENTIONS,
    )


class HistoryPrivacyOpenView(discord.ui.View):
    """Vista mínima con un botón 'Privacidad' que abre el panel efímero del usuario que pulsa."""

    def __init__(self, store: Any, *, timeout: float = VIEW_TIMEOUT):
        super().__init__(timeout=timeout)
        self.store = store

    @discord.ui.button(label="Privacidad", style=discord.ButtonStyle.secondary)
    async def privacy_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await _open_privacy_panel(self.store, interaction)

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True


class NamesPagerView(discord.ui.View):
    """Vista paginada para `/names` con botón de Privacidad accesible para cualquier usuario."""

    def __init__(
        self,
        pages: list[discord.Embed],
        *,
        store: Any,
        owner_id: int,
        start_index: int = 0,
        timeout: float = VIEW_TIMEOUT,
    ):
        super().__init__(timeout=timeout)
        self.pages = pages
        self.store = store
        self.owner_id = int(owner_id)
        self.index = max(0, min(int(start_index), max(0, len(pages) - 1)))
        if len(pages) <= 1:
            self.remove_item(self.prev_button)
            self.remove_item(self.counter_button)
            self.remove_item(self.next_button)
        else:
            self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        return self.pages[self.index]

    def _sync_buttons(self) -> None:
        total = max(1, len(self.pages))
        self.prev_button.disabled = self.index <= 0 or total <= 1
        self.next_button.disabled = self.index >= total - 1 or total <= 1
        self.counter_button.label = f"{self.index + 1} / {total}"

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.owner_id:
            return True
        await interaction.response.send_message(
            "Solo quien ejecutó el comando puede navegar este historial.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        if not await self._check_owner(interaction):
            return
        if self.index > 0:
            self.index -= 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del interaction, button
        return

    @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.secondary)
    async def next_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        if not await self._check_owner(interaction):
            return
        if self.index < len(self.pages) - 1:
            self.index += 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Privacidad", style=discord.ButtonStyle.secondary)
    async def privacy_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await _open_privacy_panel(self.store, interaction)

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True


async def _load_avatar_items_bytes(
    store: Any,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Carga los bytes de cada avatar (desde caché local en disco o descargando y cacheando)."""
    if not rows:
        return []

    async def _resolve_one(row: dict[str, Any]) -> tuple[dict[str, Any], bytes | None, bool]:
        lp = str(row.get("local_path") or "").strip()
        if lp:
            p = Path(lp)
            if p.is_file():
                try:
                    return row, p.read_bytes(), False
                except Exception:
                    pass
        url = str(row.get("avatar_url") or "").strip()
        blob: bytes | None = None
        if store is not None and _is_cacheable_avatar_url(url):
            blob = await cache_avatar_row(
                store,
                int(row.get("user_id", 0)),
                int(row.get("id", 0)),
                url,
                str(row.get("avatar_hash") or ""),
            )
            if blob is None:
                # Comprobar si la descarga lo marcó como 404/expirado
                conn = _get_db(store)
                if conn is not None:
                    try:
                        chk = conn.execute(
                            "SELECT expired FROM avatar_history WHERE id = ?",
                            (int(row.get("id", 0)),),
                        ).fetchone()
                        if chk and int(chk[0] or 0) == 1:
                            return row, None, True
                    except Exception:
                        pass
        return row, blob, False

    results = await asyncio.gather(*(_resolve_one(r) for r in rows))
    items: list[dict[str, Any]] = []
    for row, blob, is_expired in results:
        if is_expired:
            continue
        items.append(
            {
                "id": int(row.get("id", 0)),
                "image_bytes": blob,
                "recorded_at": int(row.get("recorded_at", 0)),
                "is_server": int(row.get("guild_id", 0) or 0) > 0,
                "is_animated": bool(row.get("is_animated", False)),
                "avatar_url": str(row.get("avatar_url") or ""),
            }
        )
    return items


class AvatarGridPagerView(discord.ui.View):
    """Vista paginada 5×5 (25 avatares/página) para `/avatars` con botón de Privacidad."""

    def __init__(
        self,
        *,
        store: Any,
        target_id: int,
        username: str,
        display_name: str,
        rows: list[dict[str, Any]],
        lang: str,
        owner_id: int,
        per_page: int = AVATARS_PER_PAGE,
        timeout: float = VIEW_TIMEOUT,
    ):
        super().__init__(timeout=timeout)
        self.store = store
        self.target_id = int(target_id)
        self.username = username
        self.display_name = display_name
        self.rows = list(rows)
        self.lang = lang
        self.owner_id = int(owner_id)
        self.per_page = max(1, min(25, int(per_page)))
        self.index = 0
        self._sync_buttons()

    @property
    def total_pages(self) -> int:
        return max(1, (len(self.rows) + self.per_page - 1) // self.per_page)

    def _sync_buttons(self) -> None:
        total = self.total_pages
        self.index = max(0, min(self.index, total - 1))
        self.prev_button.disabled = self.index <= 0 or total <= 1
        self.next_button.disabled = self.index >= total - 1 or total <= 1
        self.counter_button.label = f"{self.index + 1} / {total}"

    async def render_page(self, page_index: int | None = None) -> tuple[discord.Embed, discord.File]:
        idx = self.index if page_index is None else max(0, min(int(page_index), self.total_pages - 1))
        start = idx * self.per_page
        chunk = self.rows[start : start + self.per_page]
        loaded = await _load_avatar_items_bytes(self.store, chunk)
        # Si alguna fila antigua devolvió 404 en el acto, depurarla de la lista en memoria
        if len(loaded) < len(chunk):
            kept_ids = {int(it["id"]) for it in loaded}
            dead_ids = {int(r["id"]) for r in chunk} - kept_ids
            if dead_ids:
                self.rows = [r for r in self.rows if int(r["id"]) not in dead_ids]
                self._sync_buttons()
                idx = self.index
                start = idx * self.per_page
                chunk = self.rows[start : start + self.per_page]
                loaded = await _load_avatar_items_bytes(self.store, chunk)

        png_bytes = await asyncio.to_thread(
            cards.render_avatar_grid_card,
            username=self.username,
            display_name=self.display_name,
            user_id=self.target_id,
            items=loaded,
            page=idx + 1,
            total_pages=self.total_pages,
            total_count=len(self.rows),
            start_index=start + 1,
            lang=self.lang,
        )
        embed = discord.Embed(color=ACCENT)
        embed.set_image(url="attachment://avatars.png")
        card_file = discord.File(io.BytesIO(png_bytes), filename="avatars.png")
        return embed, card_file

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if getattr(interaction.user, "id", None) == self.owner_id:
            return True
        await interaction.response.send_message(
            "Solo quien ejecutó el comando puede navegar este historial.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def _turn_page(self, interaction: discord.Interaction, delta: int) -> None:
        if not await self._check_owner(interaction):
            return
        self.index = max(0, min(self.index + delta, self.total_pages - 1))
        self._sync_buttons()
        defer_fn = getattr(getattr(interaction, "response", None), "defer", None)
        edit_orig = getattr(interaction, "edit_original_response", None)
        if callable(defer_fn) and callable(edit_orig):
            await defer_fn()
            embed, card_file = await self.render_page(self.index)
            self._sync_buttons()
            await edit_orig(
                embed=embed,
                attachments=[card_file],
                view=self,
                allowed_mentions=NO_MENTIONS,
            )
            return
        embed, card_file = await self.render_page(self.index)
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=embed,
            attachments=[card_file],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self._turn_page(interaction, -1)

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True)
    async def counter_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del interaction, button
        return

    @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.secondary)
    async def next_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await self._turn_page(interaction, +1)

    @discord.ui.button(label="Privacidad", style=discord.ButtonStyle.secondary)
    async def privacy_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        del button
        await _open_privacy_panel(self.store, interaction)

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True


@dataclass(slots=True)
class UserMediaContext:
    user_id: int
    display_name: str
    username: str
    global_avatar: Any
    guild_avatar: Any
    global_banner: Any
    guild_banner: Any
    accent_color: int | None


def _build_user_media_context(target: Any, fetched: Any = None) -> UserMediaContext:
    member = target if getattr(target, "guild", None) is not None else None
    uid = int(getattr(target, "id", None) or getattr(fetched, "id", 0) or 0)
    raw_username = getattr(target, "name", None) or getattr(fetched, "name", None) or "usuario"
    username = sanitize_mentions(raw_username)
    raw_display = (
        getattr(target, "display_name", None)
        or getattr(fetched, "display_name", None)
        or getattr(fetched, "global_name", None)
        or raw_username
    )
    display_name = sanitize_mentions(raw_display)
    global_avatar = _resolve_global_avatar(target, fetched)
    guild_avatar = _resolve_guild_avatar(member, global_avatar)
    global_banner = _resolve_global_banner(fetched, target)
    guild_banner = _resolve_guild_banner(member)
    accent = _extract_accent_color_value(fetched)
    if accent is None and fetched is not target:
        accent = _extract_accent_color_value(target)
    return UserMediaContext(
        user_id=uid,
        display_name=display_name,
        username=username,
        global_avatar=global_avatar,
        guild_avatar=guild_avatar,
        global_banner=global_banner,
        guild_banner=guild_banner,
        accent_color=accent,
    )


def build_avatar_embed(ctx: UserMediaContext, *, server: bool = False) -> discord.Embed:
    """Construye el embed de avatar global o específico del servidor."""
    note = ""
    if server:
        if ctx.guild_avatar is not None:
            asset = ctx.guild_avatar
            title = f"Avatar del servidor · {ctx.display_name}"
        else:
            asset = ctx.global_avatar
            title = f"Avatar global · {ctx.display_name}"
            note = (
                "Este usuario no tiene avatar específico en este servidor; "
                "mostrando su avatar global.\n"
            )
    else:
        asset = ctx.global_avatar
        title = f"Avatar global · {ctx.display_name}"

    img_url = _high_res_url(asset, size=1024)
    links = _asset_download_links(asset, size=1024)
    embed = discord.Embed(
        title=_clip(title, 256),
        description=f"{note}{links}".strip() or "Sin avatar disponible.",
        color=ACCENT,
    )
    if img_url:
        embed.set_image(url=img_url)
    embed.set_footer(text=f"ID: {ctx.user_id}")
    return embed


def build_banner_embed(ctx: UserMediaContext, *, server: bool = False) -> discord.Embed:
    """Construye el embed de banner global/servidor o color de acento si no hay banner."""
    if server:
        if ctx.guild_banner is not None:
            img_url = _high_res_url(ctx.guild_banner, size=1024)
            links = _asset_download_links(ctx.guild_banner, size=1024)
            embed = discord.Embed(
                title=_clip(f"Banner del servidor · {ctx.display_name}", 256),
                description=links or "Banner del servidor",
                color=ACCENT,
            )
            if img_url:
                embed.set_image(url=img_url)
            embed.set_footer(text=f"ID: {ctx.user_id}")
            return embed
        if ctx.global_banner is not None:
            img_url = _high_res_url(ctx.global_banner, size=1024)
            links = _asset_download_links(ctx.global_banner, size=1024)
            note = (
                "Este usuario no tiene banner específico en este servidor; "
                "mostrando su banner global.\n"
            )
            embed = discord.Embed(
                title=_clip(f"Banner global · {ctx.display_name}", 256),
                description=f"{note}{links}".strip(),
                color=ACCENT,
            )
            if img_url:
                embed.set_image(url=img_url)
            embed.set_footer(text=f"ID: {ctx.user_id}")
            return embed
        if ctx.accent_color is not None:
            hex_code = _format_hex_color(ctx.accent_color)
            desc = (
                "Este usuario no tiene banner en este servidor ni banner global.\n"
                f"**Color de acento:** `{hex_code}`"
            )
            embed_color = ctx.accent_color
        else:
            desc = "Este usuario no tiene banner ni color de acento configurado."
            embed_color = ACCENT
        embed = discord.Embed(
            title=_clip(f"Banner · {ctx.display_name}", 256),
            description=desc,
            color=embed_color,
        )
        embed.set_footer(text=f"ID: {ctx.user_id}")
        return embed

    if ctx.global_banner is not None:
        img_url = _high_res_url(ctx.global_banner, size=1024)
        links = _asset_download_links(ctx.global_banner, size=1024)
        embed = discord.Embed(
            title=_clip(f"Banner global · {ctx.display_name}", 256),
            description=links or "Banner de perfil",
            color=ACCENT,
        )
        if img_url:
            embed.set_image(url=img_url)
        embed.set_footer(text=f"ID: {ctx.user_id}")
        return embed

    if ctx.accent_color is not None:
        hex_code = _format_hex_color(ctx.accent_color)
        desc = (
            "Este usuario no tiene un banner de imagen configurado.\n"
            f"**Color de acento:** `{hex_code}`"
        )
        embed_color = ctx.accent_color
    else:
        desc = "Este usuario no tiene banner ni color de acento configurado."
        embed_color = ACCENT
    embed = discord.Embed(
        title=_clip(f"Banner · {ctx.display_name}", 256),
        description=desc,
        color=embed_color,
    )
    embed.set_footer(text=f"ID: {ctx.user_id}")
    return embed


def build_userinfo_embed(target: Any, fetched: Any, ctx: UserMediaContext) -> discord.Embed:
    """Construye la ficha principal de `/userinfo` con banner o color de acento."""
    member = target if getattr(target, "guild", None) is not None else None
    is_bot = bool(getattr(target, "bot", getattr(fetched, "bot", False)))
    title = f"{ctx.display_name} [BOT]" if is_bot else ctx.display_name

    preferred_banner = ctx.global_banner or ctx.guild_banner
    banner_url = _high_res_url(preferred_banner, size=1024) if preferred_banner is not None else ""
    if banner_url:
        embed_color = ACCENT
    else:
        embed_color = ctx.accent_color if ctx.accent_color is not None else ACCENT

    embed = discord.Embed(title=_clip(title, 256), color=embed_color)
    thumb = _high_res_url(
        getattr(target, "display_avatar", None) or ctx.global_avatar,
        size=512,
    )
    if thumb:
        embed.set_thumbnail(url=thumb)

    embed.add_field(name="Usuario", value=f"`@{_code_inline(ctx.username)}`", inline=True)
    embed.add_field(name="ID", value=f"`{ctx.user_id}`", inline=True)
    embed.add_field(name="Tipo", value="Bot" if is_bot else "Humano", inline=True)

    created_at = getattr(target, "created_at", None) or getattr(fetched, "created_at", None)
    if created_at is None and ctx.user_id >= (1 << 22):
        try:
            created_at = discord.utils.snowflake_time(ctx.user_id)
        except Exception:
            created_at = None
    if created_at is not None:
        cts = _to_ts(created_at)
        embed.add_field(
            name="Cuenta creada",
            value=f"<t:{cts}:F>\n<t:{cts}:R>",
            inline=True,
        )

    if member is not None:
        nick = str(getattr(member, "nick", "") or "").strip()
        if nick:
            embed.add_field(
                name="Apodo",
                value=_clip(sanitize_mentions(nick), 1024),
                inline=True,
            )
        joined_at = getattr(member, "joined_at", None)
        if joined_at is not None:
            jts = _to_ts(joined_at)
            embed.add_field(
                name="Se unió al servidor",
                value=f"<t:{jts}:F>\n<t:{jts}:R>",
                inline=True,
            )
        premium_since = getattr(member, "premium_since", None)
        if premium_since is not None:
            bts = _to_ts(premium_since)
            boost_val = f"<t:{bts}:F>\n<t:{bts}:R>"
        else:
            boost_val = "No"
        embed.add_field(name="Boost desde", value=boost_val, inline=True)

    if not banner_url and ctx.accent_color is not None:
        embed.add_field(
            name="Color de acento",
            value=f"`{_format_hex_color(ctx.accent_color)}`",
            inline=True,
        )

    badges = _format_public_flags(fetched, target)
    if badges:
        embed.add_field(name="Insignias", value=_clip(badges, 1024), inline=False)

    if member is not None:
        raw_roles = list(getattr(member, "roles", None) or [])
        default_role_id = getattr(getattr(member, "guild", None), "id", None)
        roles = [
            r
            for r in raw_roles
            if getattr(r, "id", None) != default_role_id and getattr(r, "name", "") != "@everyone"
        ]
        roles.sort(key=lambda r: getattr(r, "position", 0), reverse=True)
        embed.add_field(
            name=f"Roles ({len(roles)})",
            value=_format_role_chips(roles, max_roles=15, max_chars=1024),
            inline=False,
        )

    if banner_url:
        embed.set_image(url=banner_url)

    footer = f"Null · ID: {ctx.user_id}" if member is not None else f"Null · Perfil global · ID: {ctx.user_id}"
    embed.set_footer(text=footer)
    return _trim_embed_to_6000(embed)


class _OwnerView(discord.ui.View):
    """Vista base bloqueada al usuario que invocó el comando."""

    def __init__(self, *, owner_id: int, timeout: float = PROFILE_VIEW_TIMEOUT):
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.message: Any = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if getattr(getattr(interaction, "user", None), "id", None) == self.owner_id:
            return True
        await interaction.response.send_message(
            "Solo quien ejecutó el comando puede usar estos botones.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True
        if self.message is not None:
            edit_fn = getattr(self.message, "edit", None)
            if callable(edit_fn):
                try:
                    await edit_fn(view=self)
                except Exception:
                    pass


class AvatarView(_OwnerView):
    """Vista interactiva con cambio entre avatar global y avatar del servidor."""

    def __init__(
        self,
        ctx: UserMediaContext,
        *,
        owner_id: int,
        server: bool = False,
        timeout: float = PROFILE_VIEW_TIMEOUT,
    ):
        super().__init__(owner_id=owner_id, timeout=timeout)
        self.ctx = ctx
        self.has_server_avatar = ctx.guild_avatar is not None
        self.server = bool(server and self.has_server_avatar)
        self._initial_fallback = bool(server and not self.has_server_avatar)
        self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        return build_avatar_embed(self.ctx, server=(self.server or self._initial_fallback))

    def _sync_buttons(self) -> None:
        self.global_button.disabled = False
        self.global_button.style = (
            discord.ButtonStyle.secondary if self.server else discord.ButtonStyle.primary
        )
        self.server_button.disabled = not self.has_server_avatar
        self.server_button.style = (
            discord.ButtonStyle.primary if self.server else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="Avatar global", style=discord.ButtonStyle.primary)
    async def global_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.server = False
        self._initial_fallback = False
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Avatar del servidor", style=discord.ButtonStyle.secondary)
    async def server_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.has_server_avatar:
            self.server = True
            self._initial_fallback = False
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


class BannerView(_OwnerView):
    """Vista interactiva con cambio entre banner global y banner del servidor."""

    def __init__(
        self,
        ctx: UserMediaContext,
        *,
        owner_id: int,
        server: bool = False,
        timeout: float = PROFILE_VIEW_TIMEOUT,
    ):
        super().__init__(owner_id=owner_id, timeout=timeout)
        self.ctx = ctx
        self.has_server_banner = ctx.guild_banner is not None
        self.server = bool(server and self.has_server_banner)
        self._initial_fallback = bool(server and not self.has_server_banner)
        self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        return build_banner_embed(self.ctx, server=(self.server or self._initial_fallback))

    def _sync_buttons(self) -> None:
        self.global_button.disabled = False
        self.global_button.style = (
            discord.ButtonStyle.secondary if self.server else discord.ButtonStyle.primary
        )
        self.server_button.disabled = not self.has_server_banner
        self.server_button.style = (
            discord.ButtonStyle.primary if self.server else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="Banner global", style=discord.ButtonStyle.primary)
    async def global_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.server = False
        self._initial_fallback = False
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Banner del servidor", style=discord.ButtonStyle.secondary)
    async def server_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.has_server_banner:
            self.server = True
            self._initial_fallback = False
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


class UserProfileView(_OwnerView):
    """Vista interactiva de `/userinfo` con botones Avatar, Banner y Volver a info."""

    def __init__(
        self,
        ctx: UserMediaContext,
        info_embed: discord.Embed,
        *,
        owner_id: int,
        timeout: float = PROFILE_VIEW_TIMEOUT,
    ):
        super().__init__(owner_id=owner_id, timeout=timeout)
        self.ctx = ctx
        self.info_embed = info_embed
        self.mode = "info"
        self.scope = "global"
        self.has_server_avatar = ctx.guild_avatar is not None
        self.has_server_banner = ctx.guild_banner is not None
        self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        if self.mode == "info":
            return self.info_embed
        if self.mode == "avatar":
            return build_avatar_embed(
                self.ctx, server=(self.scope == "server" and self.has_server_avatar)
            )
        return build_banner_embed(
            self.ctx, server=(self.scope == "server" and self.has_server_banner)
        )

    def _sync_buttons(self) -> None:
        self.avatar_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "avatar"
            else discord.ButtonStyle.secondary
        )
        self.banner_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "banner"
            else discord.ButtonStyle.secondary
        )
        self.info_button.style = (
            discord.ButtonStyle.primary if self.mode == "info" else discord.ButtonStyle.secondary
        )
        self.info_button.disabled = self.mode == "info"
        self.avatar_button.disabled = False
        self.banner_button.disabled = False

        if self.mode == "info":
            if self.global_button in self.children:
                self.remove_item(self.global_button)
            if self.server_button in self.children:
                self.remove_item(self.server_button)
            return

        if self.global_button not in self.children:
            self.add_item(self.global_button)
        if self.server_button not in self.children:
            self.add_item(self.server_button)

        if self.mode == "avatar":
            self.global_button.label = "Avatar global"
            self.server_button.label = "Avatar del servidor"
            has_server = self.has_server_avatar
        else:
            self.global_button.label = "Banner global"
            self.server_button.label = "Banner del servidor"
            has_server = self.has_server_banner

        if self.scope == "server" and not has_server:
            self.scope = "global"

        self.global_button.disabled = False
        self.global_button.style = (
            discord.ButtonStyle.primary
            if self.scope == "global"
            else discord.ButtonStyle.secondary
        )
        self.server_button.disabled = not has_server
        self.server_button.style = (
            discord.ButtonStyle.primary
            if self.scope == "server"
            else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="Avatar", style=discord.ButtonStyle.secondary, row=0)
    async def avatar_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.mode = "avatar"
        self.scope = "global"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Banner", style=discord.ButtonStyle.secondary, row=0)
    async def banner_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.mode = "banner"
        self.scope = (
            "server"
            if self.ctx.global_banner is None and self.has_server_banner
            else "global"
        )
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Volver a info", style=discord.ButtonStyle.primary, row=0)
    async def info_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.mode = "info"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Global", style=discord.ButtonStyle.primary, row=1)
    async def global_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.scope = "global"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Servidor", style=discord.ButtonStyle.secondary, row=1)
    async def server_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if (self.mode == "avatar" and self.has_server_avatar) or (
            self.mode == "banner" and self.has_server_banner
        ):
            self.scope = "server"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def on_timeout(self) -> None:
        for btn in (
            self.avatar_button,
            self.banner_button,
            self.info_button,
            self.global_button,
            self.server_button,
        ):
            btn.disabled = True
        await super().on_timeout()


@dataclass(slots=True)
class ServerMediaContext:
    guild_id: int
    name: str
    icon: Any
    banner: Any
    splash: Any
    discovery_splash: Any


def _build_server_media_context(guild_or_preview: Any) -> ServerMediaContext:
    gid = int(getattr(guild_or_preview, "id", 0) or 0)
    raw_name = getattr(guild_or_preview, "name", None) or "Servidor"
    return ServerMediaContext(
        guild_id=gid,
        name=sanitize_mentions(raw_name),
        icon=_valid_asset(getattr(guild_or_preview, "icon", None)),
        banner=_valid_asset(getattr(guild_or_preview, "banner", None)),
        splash=_valid_asset(getattr(guild_or_preview, "splash", None)),
        discovery_splash=_valid_asset(getattr(guild_or_preview, "discovery_splash", None)),
    )


def _server_visual_links(ctx: ServerMediaContext) -> str:
    links: list[str] = []
    if ctx.icon is not None:
        url = _high_res_url(ctx.icon, size=1024)
        if url:
            links.append(f"[Icono]({url})")
    if ctx.banner is not None:
        url = _high_res_url(ctx.banner, size=1024)
        if url:
            links.append(f"[Banner]({url})")
    if ctx.splash is not None:
        url = _high_res_url(ctx.splash, size=1024)
        if url:
            links.append(f"[Fondo (Splash)]({url})")
    if ctx.discovery_splash is not None:
        url = _high_res_url(ctx.discovery_splash, size=1024)
        if url:
            links.append(f"[Fondo Discovery]({url})")
    return " · ".join(links)


def build_server_asset_embed(ctx: ServerMediaContext, kind: str) -> discord.Embed:
    """Construye el embed en alta resolución para Icono, Banner o Fondo del servidor."""
    if kind == "icon":
        asset = ctx.icon
        title = f"Icono · {ctx.name}"
        desc = _asset_download_links(asset, size=1024) if asset is not None else "Este servidor no tiene icono."
    elif kind == "banner":
        asset = ctx.banner
        title = f"Banner · {ctx.name}"
        desc = _asset_download_links(asset, size=1024) if asset is not None else "Este servidor no tiene banner."
    else:
        asset = ctx.splash or ctx.discovery_splash
        title = (
            f"Fondo · {ctx.name}"
            if ctx.splash is not None
            else f"Fondo Discovery · {ctx.name}"
        )
        if ctx.splash is not None and ctx.discovery_splash is not None:
            splash_links = _asset_download_links(ctx.splash, size=1024)
            disc_links = _asset_download_links(ctx.discovery_splash, size=1024)
            parts = []
            if splash_links:
                parts.append(f"**Fondo de invitación:** {splash_links}")
            if disc_links:
                parts.append(f"**Fondo Discovery:** {disc_links}")
            desc = "\n".join(parts) or "Fondo del servidor."
        elif asset is not None:
            desc = _asset_download_links(asset, size=1024) or "Fondo del servidor."
        else:
            desc = "Este servidor no tiene fondo configurado."

    embed = discord.Embed(
        title=_clip(title, 256),
        description=_clip(desc, 4096),
        color=ACCENT,
    )
    img_url = _high_res_url(asset, size=1024) if asset is not None else ""
    if img_url:
        embed.set_image(url=img_url)
    embed.set_footer(text=f"Null · ID: {ctx.guild_id}")
    return embed


def build_serverinfo_embed(
    guild: Any,
    ctx: ServerMediaContext | None = None,
) -> discord.Embed:
    """Construye la ficha completa de `/serverinfo` para un servidor donde está Null."""
    media = ctx or _build_server_media_context(guild)
    embed = discord.Embed(title=_clip(media.name, 256), color=ACCENT)

    if media.icon is not None:
        icon_url = _high_res_url(media.icon, size=1024)
        if icon_url:
            embed.set_thumbnail(url=icon_url)

    hero_asset = media.banner or media.splash or media.discovery_splash
    if hero_asset is not None:
        hero_url = _high_res_url(hero_asset, size=1024)
        if hero_url:
            embed.set_image(url=hero_url)

    # 1. General
    general_lines: list[str] = [f"**ID:** `{media.guild_id}`"]
    owner_id = getattr(guild, "owner_id", None)
    owner = getattr(guild, "owner", None)
    if not owner_id and owner is not None:
        owner_id = getattr(owner, "id", None)
    if owner_id:
        general_lines.append(f"**Propietario:** <@{owner_id}> (`{owner_id}`)")
    else:
        general_lines.append("**Propietario:** Desconocido")

    created_at = getattr(guild, "created_at", None)
    if created_at is None and media.guild_id >= (1 << 22):
        try:
            created_at = discord.utils.snowflake_time(media.guild_id)
        except Exception:
            created_at = None
    if created_at is not None:
        cts = _to_ts(created_at)
        general_lines.append(f"**Creado:** <t:{cts}:D> · <t:{cts}:R>")

    locale = getattr(guild, "preferred_locale", None)
    if locale:
        locale_str = _code_inline(str(getattr(locale, "value", locale)).strip())
        if locale_str:
            general_lines.append(f"**Idioma:** `{locale_str}`")

    vanity = str(getattr(guild, "vanity_url_code", "") or "").strip()
    if vanity:
        general_lines.append(f"**URL personalizada:** `discord.gg/{_code_inline(sanitize_mentions(vanity))}`")

    desc = sanitize_mentions(getattr(guild, "description", None)).strip()
    if desc:
        general_lines.append(f"**Descripción:** {_clip(desc, 350)}")

    embed.add_field(name="General", value=_clip("\n".join(general_lines), 1024), inline=False)

    # 2. Miembros
    members = list(getattr(guild, "members", None) or [])
    total_members = int(getattr(guild, "member_count", None) or len(members))
    member_lines: list[str] = [f"**Total:** {total_members:,}"]
    if members:
        bots = sum(1 for m in members if getattr(m, "bot", False))
        humans = max(0, total_members - bots)
        member_lines.append(f"**Humanos:** {humans:,} · **Bots:** {bots:,}")
    online = 0
    for m in members:
        st = getattr(m, "status", None)
        st_name = str(getattr(st, "name", st) or "").lower()
        if st_name in {"online", "idle", "dnd", "do_not_disturb"}:
            online += 1
    if online == 0:
        approx_online = getattr(guild, "approximate_presence_count", None)
        if isinstance(approx_online, int) and approx_online > 0:
            online = approx_online
    if online > 0:
        member_lines.append(f"**Conectados:** {online:,}")
    max_members = getattr(guild, "max_members", None)
    if isinstance(max_members, int) and max_members > 0:
        member_lines.append(f"**Límite máx.:** {max_members:,}")
    embed.add_field(name="Miembros", value=_clip("\n".join(member_lines), 1024), inline=True)

    # 3. Canales
    text_n = len(getattr(guild, "text_channels", None) or [])
    voice_n = len(getattr(guild, "voice_channels", None) or [])
    cat_n = len(getattr(guild, "categories", None) or [])
    forum_n = len(getattr(guild, "forums", None) or [])
    stage_n = len(getattr(guild, "stage_channels", None) or [])
    threads_n = len(getattr(guild, "threads", None) or [])
    raw_channels = getattr(guild, "channels", None)
    total_ch = (
        len(raw_channels)
        if raw_channels is not None and len(raw_channels) > 0
        else text_n + voice_n + cat_n + forum_n + stage_n
    )
    channel_lines = [
        f"**Total:** {total_ch}",
        f"Texto: **{text_n}** · Voz: **{voice_n}**",
        f"Categorías: **{cat_n}** · Foros: **{forum_n}**",
        f"Escenarios: **{stage_n}** · Hilos activos: **{threads_n}**",
    ]
    embed.add_field(name="Canales", value=_clip("\n".join(channel_lines), 1024), inline=True)

    # 4. Roles y Expresiones
    roles_n = len(getattr(guild, "roles", None) or [])
    emojis = list(getattr(guild, "emojis", None) or [])
    anim_e = sum(1 for e in emojis if bool(getattr(e, "animated", False)))
    static_e = len(emojis) - anim_e
    emoji_limit = getattr(guild, "emoji_limit", None)
    if isinstance(emoji_limit, int) and emoji_limit > 0:
        emoji_str = f"**{len(emojis)}/{emoji_limit}** ({static_e} estáticos · {anim_e} animados)"
    else:
        emoji_str = f"**{len(emojis)}** ({static_e} estáticos · {anim_e} animados)"

    stickers = list(getattr(guild, "stickers", None) or [])
    sticker_limit = getattr(guild, "sticker_limit", None)
    if isinstance(sticker_limit, int) and sticker_limit > 0:
        sticker_str = f"**{len(stickers)}/{sticker_limit}**"
    else:
        sticker_str = f"**{len(stickers)}**"

    expr_lines = [
        f"**Roles:** {roles_n}",
        f"**Emojis:** {emoji_str}",
        f"**Stickers:** {sticker_str}",
    ]
    embed.add_field(name="Roles y Expresiones", value=_clip("\n".join(expr_lines), 1024), inline=True)

    # 5. Boosts y Límites
    tier = int(getattr(guild, "premium_tier", 0) or 0)
    boosts = int(getattr(guild, "premium_subscription_count", 0) or 0)
    boost_lines = [f"**Nivel:** {tier} · **Boosts:** {boosts}"]
    filesize_limit = getattr(guild, "filesize_limit", None)
    if isinstance(filesize_limit, int) and filesize_limit > 0:
        mib = filesize_limit / (1024 * 1024)
        mib_str = f"{int(mib)} MiB" if mib.is_integer() else f"{mib:.1f} MiB"
        boost_lines.append(f"**Subida máx.:** {mib_str}")
    bitrate_limit = getattr(guild, "bitrate_limit", None)
    if isinstance(bitrate_limit, (int, float)) and bitrate_limit > 0:
        boost_lines.append(f"**Bitrate máx.:** {int(bitrate_limit) // 1000} kbps")
    embed.add_field(name="Boosts y Límites", value=_clip("\n".join(boost_lines), 1024), inline=True)

    # 6. Seguridad
    verif = _enum_label(getattr(guild, "verification_level", None), _VERIFICATION_LEVEL_LABELS)
    content_filter = _enum_label(
        getattr(guild, "explicit_content_filter", None),
        _CONTENT_FILTER_LABELS,
    )
    mfa = _enum_label(
        getattr(guild, "mfa_level", None),
        _MFA_LEVEL_LABELS,
        int_map={0: "Desactivado", 1: "Requerido"},
    )
    sec_lines: list[str] = []
    if verif:
        sec_lines.append(f"**Verificación:** {verif}")
    if content_filter:
        sec_lines.append(f"**Filtro explícito:** {content_filter}")
    if mfa:
        sec_lines.append(f"**2FA moderación:** {mfa}")
    if sec_lines:
        embed.add_field(name="Seguridad", value=_clip("\n".join(sec_lines), 1024), inline=True)

    # 7. Recursos visuales
    visual_links = _server_visual_links(media)
    if visual_links:
        embed.add_field(name="Recursos visuales", value=_clip(visual_links, 1024), inline=False)

    # 8. Funciones destacadas
    features_txt = _format_guild_features(getattr(guild, "features", None))
    if features_txt:
        embed.add_field(name="Funciones destacadas", value=_clip(features_txt, 1024), inline=False)

    embed.set_footer(text=f"Null · ID: {media.guild_id}")
    return _trim_embed_to_6000(embed)


def build_guild_preview_embed(
    preview: Any,
    ctx: ServerMediaContext | None = None,
) -> discord.Embed:
    """Construye el embed de vista previa pública para servidores descubribles."""
    media = ctx or _build_server_media_context(preview)
    desc = sanitize_mentions(getattr(preview, "description", None)).strip()
    embed = discord.Embed(
        title=_clip(media.name, 256),
        description=_clip(desc, 1024) if desc else None,
        color=ACCENT,
    )

    if media.icon is not None:
        icon_url = _high_res_url(media.icon, size=1024)
        if icon_url:
            embed.set_thumbnail(url=icon_url)

    hero_asset = media.splash or media.discovery_splash
    if hero_asset is not None:
        hero_url = _high_res_url(hero_asset, size=1024)
        if hero_url:
            embed.set_image(url=hero_url)

    general_lines = [
        f"**ID:** `{media.guild_id}`",
        "**Origen:** Vista previa pública *(Null no está en este servidor)*",
    ]
    created_at = getattr(preview, "created_at", None)
    if created_at is None and media.guild_id >= (1 << 22):
        try:
            created_at = discord.utils.snowflake_time(media.guild_id)
        except Exception:
            created_at = None
    if created_at is not None:
        cts = _to_ts(created_at)
        general_lines.append(f"**Creado:** <t:{cts}:D> · <t:{cts}:R>")
    embed.add_field(name="General", value=_clip("\n".join(general_lines), 1024), inline=False)

    approx_members = int(getattr(preview, "approximate_member_count", 0) or 0)
    approx_online = int(getattr(preview, "approximate_presence_count", 0) or 0)
    embed.add_field(
        name="Miembros (aprox.)",
        value=f"**Total aprox.:** {approx_members:,}\n**Conectados aprox.:** {approx_online:,}",
        inline=True,
    )

    emojis = list(getattr(preview, "emojis", None) or [])
    stickers = list(getattr(preview, "stickers", None) or [])
    embed.add_field(
        name="Expresiones",
        value=f"**Emojis:** {len(emojis)}\n**Stickers:** {len(stickers)}",
        inline=True,
    )

    visual_links = _server_visual_links(media)
    if visual_links:
        embed.add_field(name="Recursos visuales", value=_clip(visual_links, 1024), inline=False)

    features_txt = _format_guild_features(getattr(preview, "features", None))
    if features_txt:
        embed.add_field(name="Funciones destacadas", value=_clip(features_txt, 1024), inline=False)

    embed.set_footer(text=f"Null · Vista previa pública · ID: {media.guild_id}")
    return _trim_embed_to_6000(embed)


class ServerInfoView(_OwnerView):
    """Vista interactiva de `/serverinfo` con botones Icono, Banner, Fondo y Volver a info."""

    def __init__(
        self,
        ctx: ServerMediaContext,
        info_embed: discord.Embed,
        *,
        owner_id: int,
        timeout: float = PROFILE_VIEW_TIMEOUT,
    ):
        super().__init__(owner_id=owner_id, timeout=timeout)
        self.ctx = ctx
        self.info_embed = info_embed
        self.mode = "info"
        self.has_icon = ctx.icon is not None
        self.has_banner = ctx.banner is not None
        self.has_splash = (ctx.splash is not None) or (ctx.discovery_splash is not None)
        self._sync_buttons()

    @property
    def current_embed(self) -> discord.Embed:
        if self.mode == "info":
            return self.info_embed
        return build_server_asset_embed(self.ctx, self.mode)

    def _sync_buttons(self) -> None:
        self.icon_button.disabled = not self.has_icon
        self.icon_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "icon"
            else discord.ButtonStyle.secondary
        )
        self.banner_button.disabled = not self.has_banner
        self.banner_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "banner"
            else discord.ButtonStyle.secondary
        )
        self.splash_button.disabled = not self.has_splash
        self.splash_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "splash"
            else discord.ButtonStyle.secondary
        )
        self.info_button.disabled = self.mode == "info"
        self.info_button.style = (
            discord.ButtonStyle.primary
            if self.mode == "info"
            else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="Icono", style=discord.ButtonStyle.secondary)
    async def icon_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.has_icon:
            self.mode = "icon"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Banner", style=discord.ButtonStyle.secondary)
    async def banner_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.has_banner:
            self.mode = "banner"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Fondo", style=discord.ButtonStyle.secondary)
    async def splash_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.has_splash:
            self.mode = "splash"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Volver a info", style=discord.ButtonStyle.primary)
    async def info_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.mode = "info"
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.current_embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def on_timeout(self) -> None:
        for btn in (
            self.icon_button,
            self.banner_button,
            self.splash_button,
            self.info_button,
        ):
            btn.disabled = True
        await super().on_timeout()


async def _resolve_user_by_args(
    client: Any,
    interaction: discord.Interaction,
    usuario: discord.User | None,
    usuario_id: str | None,
    *,
    fetch_full: bool = True,
) -> tuple[Any, Any, str | None]:
    raw_id = str(usuario_id or "").strip()
    if raw_id:
        uid = _parse_user_id(raw_id)
        if uid is None:
            return (
                None,
                None,
                "ID de usuario inválido. Introduce un ID numérico de Discord o una mención válida (`<@ID>`).",
            )
        guild = getattr(interaction, "guild", None)
        get_member = getattr(guild, "get_member", None) if guild is not None else None
        member = get_member(uid) if callable(get_member) else None
        fetch_fn = getattr(client, "fetch_user", None)
        fetched: Any = None
        if callable(fetch_fn):
            try:
                fetched = await fetch_fn(uid)
            except discord.NotFound:
                if member is None:
                    return (
                        None,
                        None,
                        f"No se encontró ningún usuario de Discord con el ID `{uid}`.",
                    )
            except discord.HTTPException:
                if member is None:
                    return (
                        None,
                        None,
                        f"No se pudo consultar el usuario `{uid}` en Discord en este momento.",
                    )
            except Exception:
                log.debug("fetch_user_by_id_failed uid=%s", uid, exc_info=True)
                if member is None:
                    return (
                        None,
                        None,
                        f"No se pudo consultar el usuario `{uid}` en Discord en este momento.",
                    )
        if fetched is None and member is None:
            get_user_fn = getattr(client, "get_user", None)
            cached = get_user_fn(uid) if callable(get_user_fn) else None
            if cached is not None:
                fetched = cached
        if fetched is None and member is None:
            return (
                None,
                None,
                f"No se encontró ningún usuario de Discord con el ID `{uid}`.",
            )
        target = member if member is not None else fetched
        return target, (fetched or member), None

    target = _resolve_target_member(interaction, usuario or _default_target_user(interaction))
    fetched = await _fetch_full_user(client, target) if fetch_full else None
    return target, fetched, None


def _default_target_user(interaction: Any) -> Any:
    """Devuelve el autor del mensaje respondido (UX NotSoBot) si existe, si no `interaction.user`."""
    reply_msg = getattr(interaction, "_reply_message", None)
    reply_author = getattr(reply_msg, "author", None) if reply_msg is not None else None
    if reply_author is not None:
        return reply_author
    return interaction.user


async def _fetch_full_user(client: Any, target: Any) -> Any:
    uid = int(getattr(target, "id", 0) or 0)
    fetch_fn = getattr(client, "fetch_user", None)
    if uid and callable(fetch_fn):
        try:
            fetched = await fetch_fn(uid)
            if fetched is not None:
                return fetched
        except Exception:
            log.debug("fetch_user_failed uid=%s", uid, exc_info=True)
    return target


async def _defer_safely(interaction: Any) -> bool:
    resp = getattr(interaction, "response", None)
    defer_fn = getattr(resp, "defer", None)
    if not callable(defer_fn):
        return False
    edit_fn = getattr(interaction, "edit_original_response", None)
    followup = getattr(interaction, "followup", None)
    followup_send = getattr(followup, "send", None) if followup is not None else None
    if not callable(edit_fn) and not callable(followup_send):
        return False
    is_done_fn = getattr(resp, "is_done", None)
    if callable(is_done_fn) and is_done_fn():
        return True
    try:
        await defer_fn(thinking=True)
        return True
    except Exception:
        log.debug("interaction_defer_failed", exc_info=True)
        return False


async def _send_interaction(
    interaction: Any,
    *,
    embed: discord.Embed,
    view: discord.ui.View | None = None,
    file: discord.File | None = None,
    ephemeral: bool = False,
    deferred: bool = False,
) -> Any:
    kw: dict[str, Any] = {"embed": embed, "allowed_mentions": NO_MENTIONS}
    if view is not None:
        kw["view"] = view
    if deferred:
        edit_fn = getattr(interaction, "edit_original_response", None)
        if callable(edit_fn):
            if getattr(interaction, "_is_prefix", False):
                kw["content"] = None
            if file is not None:
                kw["attachments"] = [file]
            return await edit_fn(**kw)
        followup = getattr(interaction, "followup", None)
        followup_send = getattr(followup, "send", None) if followup is not None else None
        if callable(followup_send):
            if file is not None:
                kw["file"] = file
            if ephemeral:
                kw["ephemeral"] = True
            return await followup_send(**kw)
    if file is not None:
        kw["file"] = file
    if ephemeral:
        kw["ephemeral"] = True
    return await interaction.response.send_message(**kw)


def _resolve_target_member(interaction: discord.Interaction, target: Any) -> Any:
    guild = getattr(interaction, "guild", None)
    if guild is None or target is None:
        return target
    if getattr(target, "guild", None) is not None:
        return target
    get_member = getattr(guild, "get_member", None)
    if callable(get_member):
        found = get_member(getattr(target, "id", 0))
        if found is not None:
            return found
    return target


def _format_slowmode(seconds: int) -> str:
    sec = max(0, int(seconds or 0))
    if sec == 0:
        return "Desactivado"
    if sec < 60:
        return f"{sec} s"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins} min" if rem == 0 else f"{mins} min {rem} s"
    hours, rem_m = divmod(mins, 60)
    return f"{hours} h" if rem_m == 0 else f"{hours} h {rem_m} min"


def _summarize_role_permissions(perms: Any) -> str:
    if perms is None:
        return "Sin información"
    if bool(getattr(perms, "administrator", False)):
        return "Administrador *(todos los permisos)*"
    found = [label for attr, label in _KEY_ROLE_PERMS if bool(getattr(perms, attr, False))]
    if not found:
        return "Sin permisos administrativos clave"
    return " · ".join(found)


def _summarize_overwrites(overwrites: dict[Any, Any] | None) -> str:
    if not overwrites:
        return "Sin sobrescrituras explícitas"
    lines: list[str] = []
    for target, overwrite in overwrites.items():
        pair_fn = getattr(overwrite, "pair", None)
        if callable(pair_fn):
            allow, deny = pair_fn()
        else:
            allow, deny = None, None
        allowed_labels: list[str] = []
        denied_labels: list[str] = []
        for attr, label in _OVERWRITE_PERM_LABELS.items():
            if allow is not None and bool(getattr(allow, attr, False)):
                allowed_labels.append(label)
            if deny is not None and bool(getattr(deny, attr, False)):
                denied_labels.append(label)
        if not allowed_labels and not denied_labels:
            allow_val = int(getattr(allow, "value", 0) or 0)
            deny_val = int(getattr(deny, "value", 0) or 0)
            if not allow_val and not deny_val:
                continue
        is_role = isinstance(target, discord.Role) or hasattr(target, "position")
        prefix = "Rol" if is_role else "Miembro"
        raw_name = getattr(target, "display_name", None) or getattr(target, "name", str(target))
        tname = sanitize_mentions(raw_name)
        parts: list[str] = []
        if allowed_labels:
            shown = ", ".join(allowed_labels[:3])
            extra = f" (+{len(allowed_labels) - 3})" if len(allowed_labels) > 3 else ""
            parts.append(f"+ {shown}{extra}")
        if denied_labels:
            shown = ", ".join(denied_labels[:3])
            extra = f" (+{len(denied_labels) - 3})" if len(denied_labels) > 3 else ""
            parts.append(f"- {shown}{extra}")
        if not parts:
            parts.append("Permisos personalizados")
        lines.append(f"• **{prefix} `{tname}`:** {' · '.join(parts)}")

    if not lines:
        return "Sin sobrescrituras explícitas"
    max_lines = 8
    shown_lines = lines[:max_lines]
    if len(lines) > max_lines:
        shown_lines.append(f"… (+{len(lines) - max_lines} más)")
    return _clip("\n".join(shown_lines), 1024)


def _is_image_attachment(att: dict[str, str]) -> bool:
    ctype = (att.get("content_type") or "").lower()
    if ctype.startswith("image/"):
        return True
    name = (att.get("filename") or "").lower()
    return name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))


def build_snipe_embed(entry: DeletedMessageEntry, index: int, total: int) -> discord.Embed:
    """Construye el embed minimalista `#FFFFF1` para un mensaje eliminado."""
    body = sanitize_mentions(entry.content).strip()
    desc = _clip(body, 3800) if body else "*(Sin texto)*"
    embed = discord.Embed(description=desc, color=ACCENT)
    author_label = _clip(sanitize_mentions(entry.author_name), 256) or "Usuario"
    if _is_http_url(entry.author_avatar):
        embed.set_author(name=author_label, icon_url=entry.author_avatar)
    else:
        embed.set_author(name=author_label)

    if entry.attachments:
        valid_atts = [
            att
            for att in entry.attachments
            if isinstance(att, dict)
            and (
                str(att.get("url") or "").strip()
                or str(att.get("proxy_url") or "").strip()
                or str(att.get("filename") or "").strip()
            )
        ]
        att_lines: list[str] = []
        first_image_url = ""
        for idx, att in enumerate(valid_atts[:8]):
            fname = sanitize_mentions(att.get("filename") or "archivo").strip() or "archivo"
            url = str(att.get("url") or att.get("proxy_url") or "").strip()
            if _is_http_url(url):
                line = f"• [{_clip(fname, 120)}]({url})"
                if not first_image_url and _is_image_attachment(att):
                    first_image_url = url
            else:
                line = f"• {_clip(fname, 120)}"
            remaining = len(valid_atts) - (idx + 1)
            suffix = f"\n… (+{remaining} más)" if remaining > 0 else ""
            candidate = "\n".join([*att_lines, line]) + suffix
            if len(candidate) > 1024:
                if not att_lines:
                    att_lines.append(_clip(f"• {fname}", 1024 - len(suffix)))
                break
            att_lines.append(line)
        omitted = len(valid_atts) - len(att_lines)
        if att_lines:
            if omitted > 0:
                att_lines.append(f"… (+{omitted} más)")
            embed.add_field(
                name="Adjuntos",
                value=_clip("\n".join(att_lines), 1024),
                inline=False,
            )
        if first_image_url:
            embed.set_image(url=first_image_url)

    if entry.stickers:
        valid_stickers = [
            _code_inline(sanitize_mentions(s.get("name") or "").strip())
            for s in entry.stickers[:6]
            if isinstance(s, dict) and str(s.get("name") or "").strip()
        ]
        if valid_stickers:
            st_names = ", ".join(f"`{name}`" for name in valid_stickers)
            embed.add_field(name="Stickers", value=_clip(st_names, 1024), inline=False)

    embed.add_field(
        name="Marca de tiempo",
        value=f"Enviado <t:{entry.created_at}:R> · Eliminado <t:{entry.deleted_at}:R>",
        inline=False,
    )
    embed.set_footer(text=f"Snipe {index}/{total} · ID autor: {entry.author_id}")
    return embed


def build_editsnipe_embed(entry: EditedMessageEntry, index: int, total: int) -> discord.Embed:
    """Construye el embed minimalista `#FFFFF1` para un mensaje editado (Antes → Después)."""
    embed = discord.Embed(color=ACCENT)
    author_label = _clip(sanitize_mentions(entry.author_name), 256) or "Usuario"
    if _is_http_url(entry.author_avatar):
        embed.set_author(name=author_label, icon_url=entry.author_avatar)
    else:
        embed.set_author(name=author_label)

    before_txt = sanitize_mentions(entry.before_content).strip()
    after_txt = sanitize_mentions(entry.after_content).strip()
    embed.add_field(
        name="Antes",
        value=_clip(before_txt, 1024) if before_txt else "*(Vacío)*",
        inline=False,
    )
    embed.add_field(
        name="Después",
        value=_clip(after_txt, 1024) if after_txt else "*(Vacío)*",
        inline=False,
    )
    meta = f"Editado <t:{entry.edited_at}:R>"
    if _is_http_url(entry.jump_url):
        meta += f" · [Ir al mensaje]({entry.jump_url})"
    embed.add_field(name="Detalles", value=meta, inline=False)
    embed.set_footer(text=f"EditSnipe {index}/{total} · ID autor: {entry.author_id}")
    return embed


def _build_name_history_pages(
    target: Any,
    rows: list[dict[str, Any]],
    *,
    per_page: int = 10,
) -> list[discord.Embed]:
    kind_labels = {
        "username": "Usuario",
        "global_name": "Nombre global",
        "nick": "Apodo",
    }
    display_name = sanitize_mentions(getattr(target, "display_name", None) or getattr(target, "name", "Usuario"))
    uid = getattr(target, "id", 0)
    avatar_url = _avatar_url_from_user(target)

    if not rows:
        embed = discord.Embed(
            title=_clip(f"Historial de nombres · {display_name}", 256),
            description="No hay cambios de nombre registrados para este usuario.",
            color=ACCENT,
        )
        if avatar_url:
            embed.set_thumbnail(url=avatar_url)
        embed.set_footer(text=f"ID: {uid}")
        return [embed]

    chunks = [rows[i : i + per_page] for i in range(0, len(rows), per_page)]
    total_pages = len(chunks)
    pages: list[discord.Embed] = []
    for p_idx, chunk in enumerate(chunks, start=1):
        lines = []
        for item in chunk:
            klabel = kind_labels.get(item["kind"], item["kind"])
            val = _code_inline(sanitize_mentions(item["value"]))
            ts = item["recorded_at"]
            lines.append(f"• **{klabel}:** `{val}` — <t:{ts}:d> (<t:{ts}:R>)")
        embed = discord.Embed(
            title=_clip(f"Historial de nombres · {display_name}", 256),
            description=_clip("\n".join(lines), 4096),
            color=ACCENT,
        )
        if avatar_url:
            embed.set_thumbnail(url=avatar_url)
        embed.set_footer(
            text=f"Página {p_idx}/{total_pages} · {len(rows)} registro(s) · ID: {uid}"
        )
        pages.append(embed)
    return pages


def _build_avatar_history_pages(target: Any, rows: list[dict[str, Any]]) -> list[discord.Embed]:
    display_name = sanitize_mentions(getattr(target, "display_name", None) or getattr(target, "name", "Usuario"))
    uid = getattr(target, "id", 0)
    total = len(rows)
    pages: list[discord.Embed] = []
    for idx, item in enumerate(rows, start=1):
        url = str(item.get("avatar_url") or "").strip()
        ts = item["recorded_at"]
        desc = f"Registrado <t:{ts}:F> (<t:{ts}:R>)"
        if _is_http_url(url):
            desc += f"\n[Abrir imagen]({url})"
        embed = discord.Embed(
            title=_clip(f"Historial de avatares · {display_name}", 256),
            description=desc,
            color=ACCENT,
        )
        if _is_http_url(url):
            embed.set_image(url=url)
        embed.set_footer(text=f"Avatar {idx} de {total} · ID: {uid}")
        pages.append(embed)
    return pages


def register_info_snipe_commands(client: Any) -> None:
    """Registra el grupo `/info` (9 subcomandos) y `/snipe` en `client.tree`."""
    tree = client.tree
    service = getattr(client, "service", None)
    store = getattr(service, "store", None)
    if store is not None:
        init_info_tables(store.db)

    def _current_store() -> Any:
        svc = getattr(client, "service", None)
        return getattr(svc, "store", None)

    info = app_commands.Group(
        name="info",
        description="Información de usuarios, servidor, roles, canales, avatares y privacidad.",
        allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
        allowed_contexts=app_commands.AppCommandContext(
            guild=True, dm_channel=True, private_channel=True
        ),
    )

    @info.command(
        name="avatar",
        description="Muestra el avatar en alta resolución de un usuario.",
    )
    @app_commands.describe(
        usuario="Usuario del que quieres ver el avatar (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
        servidor="Mostrar el avatar específico de este servidor si tiene uno.",
    )
    async def avatar_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
        servidor: bool = False,
    ) -> None:
        has_raw_id = bool(str(usuario_id or "").strip())
        deferred = await _defer_safely(interaction) if has_raw_id else False
        target, fetched, err = await _resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=has_raw_id,
        )
        if err is not None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed("Avatar", err),
                ephemeral=not deferred,
                deferred=deferred,
            )
            return
        ctx = _build_user_media_context(target, fetched)
        view = AvatarView(
            ctx,
            owner_id=int(interaction.user.id),
            server=servidor,
            timeout=PROFILE_VIEW_TIMEOUT,
        )
        msg = await _send_interaction(
            interaction,
            embed=view.current_embed,
            view=view,
            deferred=deferred,
        )
        view.message = msg

    @info.command(
        name="banner",
        description="Muestra el banner de perfil o color de acento de un usuario.",
    )
    @app_commands.describe(
        usuario="Usuario del que quieres ver el banner (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
        servidor="Mostrar el banner específico de este servidor si tiene uno.",
    )
    async def banner_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
        servidor: bool = False,
    ) -> None:
        deferred = await _defer_safely(interaction)
        target, fetched, err = await _resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=True,
        )
        if err is not None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed("Banner", err),
                ephemeral=not deferred,
                deferred=deferred,
            )
            return
        ctx = _build_user_media_context(target, fetched)
        view = BannerView(
            ctx,
            owner_id=int(interaction.user.id),
            server=servidor,
            timeout=PROFILE_VIEW_TIMEOUT,
        )
        msg = await _send_interaction(
            interaction,
            embed=view.current_embed,
            view=view,
            deferred=deferred,
        )
        view.message = msg

    @info.command(
        name="usuario",
        description="Muestra información detallada de un usuario.",
    )
    @app_commands.describe(
        usuario="Usuario a consultar (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
    )
    async def userinfo_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
    ) -> None:
        deferred = await _defer_safely(interaction)
        target, fetched, err = await _resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=True,
        )
        if err is not None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed("Información de usuario", err),
                ephemeral=not deferred,
                deferred=deferred,
            )
            return
        ctx = _build_user_media_context(target, fetched)
        embed = build_userinfo_embed(target, fetched, ctx)
        view = UserProfileView(
            ctx,
            embed,
            owner_id=int(interaction.user.id),
            timeout=PROFILE_VIEW_TIMEOUT,
        )
        msg = await _send_interaction(
            interaction,
            embed=embed,
            view=view,
            deferred=deferred,
        )
        view.message = msg

    @info.command(
        name="servidor",
        description="Muestra información completa del servidor actual o de otro por ID.",
    )
    @app_commands.describe(
        servidor_id="ID de un servidor de Discord (opcional; obligatorio fuera de un servidor).",
    )
    async def serverinfo_cmd(
        interaction: discord.Interaction,
        servidor_id: str | None = None,
    ) -> None:
        raw_sid = str(servidor_id or "").strip()
        current_guild = getattr(interaction, "guild", None)
        if not raw_sid and current_guild is None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed(
                    "Información del servidor",
                    "Fuera de un servidor necesitas indicar un `servidor_id` para consultar su información.",
                ),
                ephemeral=True,
                deferred=False,
            )
            return

        deferred = await _defer_safely(interaction)

        if raw_sid:
            gid = _parse_guild_id(raw_sid)
            if gid is None:
                await _send_interaction(
                    interaction,
                    embed=_build_error_embed(
                        "Información del servidor",
                        "ID de servidor inválido. Introduce un ID numérico de Discord.",
                    ),
                    deferred=deferred,
                )
                return

            get_guild = getattr(client, "get_guild", None)
            target_guild = get_guild(gid) if callable(get_guild) else None
            if target_guild is None and getattr(current_guild, "id", None) == gid:
                target_guild = current_guild

            if target_guild is not None:
                media = _build_server_media_context(target_guild)
                embed = build_serverinfo_embed(target_guild, media)
                view = ServerInfoView(
                    media,
                    embed,
                    owner_id=int(interaction.user.id),
                    timeout=PROFILE_VIEW_TIMEOUT,
                )
                msg = await _send_interaction(
                    interaction,
                    embed=embed,
                    view=view,
                    deferred=deferred,
                )
                view.message = msg
                return

            fetch_preview = getattr(client, "fetch_guild_preview", None)
            preview = None
            if callable(fetch_preview):
                try:
                    preview = await fetch_preview(gid)
                except (discord.NotFound, discord.Forbidden):
                    await _send_interaction(
                        interaction,
                        embed=_build_error_embed(
                            "Servidor no disponible",
                            (
                                f"Null no está en el servidor `{gid}` y no tiene una vista previa pública "
                                "(solo los servidores descubribles de Discord permiten vista previa)."
                            ),
                        ),
                        deferred=deferred,
                    )
                    return
                except discord.HTTPException:
                    await _send_interaction(
                        interaction,
                        embed=_build_error_embed(
                            "Servidor no disponible",
                            f"No se pudo consultar el servidor `{gid}` desde Discord en este momento.",
                        ),
                        deferred=deferred,
                    )
                    return
                except Exception:
                    log.debug("fetch_guild_preview_failed gid=%s", gid, exc_info=True)
                    await _send_interaction(
                        interaction,
                        embed=_build_error_embed(
                            "Servidor no disponible",
                            (
                                f"Null no está en el servidor `{gid}` y no se pudo obtener una vista previa pública."
                            ),
                        ),
                        deferred=deferred,
                    )
                    return

            if preview is None:
                await _send_interaction(
                    interaction,
                    embed=_build_error_embed(
                        "Servidor no disponible",
                        f"Null no está en el servidor `{gid}` y no tiene una vista previa pública disponible.",
                    ),
                    deferred=deferred,
                )
                return

            media = _build_server_media_context(preview)
            embed = build_guild_preview_embed(preview, media)
            view = ServerInfoView(
                media,
                embed,
                owner_id=int(interaction.user.id),
                timeout=PROFILE_VIEW_TIMEOUT,
            )
            msg = await _send_interaction(
                interaction,
                embed=embed,
                view=view,
                deferred=deferred,
            )
            view.message = msg
            return

        media = _build_server_media_context(current_guild)
        embed = build_serverinfo_embed(current_guild, media)
        view = ServerInfoView(
            media,
            embed,
            owner_id=int(interaction.user.id),
            timeout=PROFILE_VIEW_TIMEOUT,
        )
        msg = await _send_interaction(
            interaction,
            embed=embed,
            view=view,
            deferred=deferred,
        )
        view.message = msg

    @info.command(
        name="rol",
        description="Muestra información y permisos clave de un rol del servidor.",
    )
    @app_commands.describe(rol="Rol del servidor a inspeccionar.")
    async def roleinfo_cmd(
        interaction: discord.Interaction,
        rol: discord.Role,
    ) -> None:
        if getattr(interaction, "guild", None) is None:
            await interaction.response.send_message(
                "Este comando solo funciona dentro de un servidor.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        rname = sanitize_mentions(getattr(rol, "name", "Rol"))
        color_obj = getattr(rol, "color", None) or getattr(rol, "colour", None)
        color_val = int(getattr(color_obj, "value", 0) or 0)
        hex_str = f"`#{color_val:06X}`" if color_val else "Predeterminado (`#000000`)"

        embed = discord.Embed(title=_clip(f"Rol · {rname}", 256), color=ACCENT)
        embed.add_field(name="ID", value=f"`{rol.id}`", inline=True)
        embed.add_field(name="Color", value=hex_str, inline=True)
        embed.add_field(name="Posición", value=str(getattr(rol, "position", 0)), inline=True)

        members_count = len(getattr(rol, "members", None) or [])
        embed.add_field(name="Miembros", value=str(members_count), inline=True)
        embed.add_field(
            name="Propiedades",
            value=(
                f"Mencionable: **{'Sí' if getattr(rol, 'mentionable', False) else 'No'}**\n"
                f"Separado: **{'Sí' if getattr(rol, 'hoist', False) else 'No'}**\n"
                f"Gestionado: **{'Sí' if getattr(rol, 'managed', False) else 'No'}**"
            ),
            inline=True,
        )
        created_at = getattr(rol, "created_at", None)
        if created_at is not None:
            cts = _to_ts(created_at)
            embed.add_field(name="Creado", value=f"<t:{cts}:F>\n<t:{cts}:R>", inline=True)

        perms_summary = _summarize_role_permissions(getattr(rol, "permissions", None))
        embed.add_field(name="Permisos clave", value=_clip(perms_summary, 1024), inline=False)
        embed.set_footer(text=f"ID: {rol.id}")
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)

    @info.command(
        name="canal",
        description="Muestra información y permisos sobrescritos de un canal.",
    )
    @app_commands.describe(canal="Canal a inspeccionar (por defecto el canal actual).")
    async def channelinfo_cmd(
        interaction: discord.Interaction,
        canal: discord.abc.GuildChannel | None = None,
    ) -> None:
        if getattr(interaction, "guild", None) is None:
            await interaction.response.send_message(
                "Este comando solo funciona dentro de un servidor.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        ch = canal or interaction.channel
        if ch is None:
            await interaction.response.send_message(
                "No se pudo identificar el canal.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        cname = sanitize_mentions(getattr(ch, "name", "canal"))
        ch_type_raw = getattr(getattr(ch, "type", None), "name", "text")
        ch_type_label = _CHANNEL_TYPE_LABELS.get(ch_type_raw, str(ch_type_raw))

        embed = discord.Embed(title=_clip(f"Canal · {cname}", 256), color=ACCENT)
        embed.add_field(name="ID", value=f"`{ch.id}`", inline=True)
        embed.add_field(name="Tipo", value=ch_type_label, inline=True)

        category = getattr(ch, "category", None)
        cat_name = sanitize_mentions(category.name) if category is not None else "Sin categoría"
        embed.add_field(name="Categoría", value=_clip(cat_name, 1024), inline=True)

        created_at = getattr(ch, "created_at", None)
        if created_at is not None:
            cts = _to_ts(created_at)
            embed.add_field(name="Creado", value=f"<t:{cts}:F>\n<t:{cts}:R>", inline=True)

        if hasattr(ch, "slowmode_delay"):
            embed.add_field(
                name="Modo lento",
                value=_format_slowmode(getattr(ch, "slowmode_delay", 0)),
                inline=True,
            )

        is_nsfw_fn = getattr(ch, "is_nsfw", None)
        if callable(is_nsfw_fn):
            nsfw = bool(is_nsfw_fn())
            embed.add_field(name="NSFW", value="Sí" if nsfw else "No", inline=True)
        elif hasattr(ch, "nsfw"):
            embed.add_field(name="NSFW", value="Sí" if getattr(ch, "nsfw", False) else "No", inline=True)

        if hasattr(ch, "bitrate") and getattr(ch, "bitrate", None):
            bitrate_kbps = int(getattr(ch, "bitrate", 0)) // 1000
            embed.add_field(name="Bitrate", value=f"{bitrate_kbps} kbps", inline=True)
        if hasattr(ch, "user_limit"):
            ulimit = int(getattr(ch, "user_limit", 0) or 0)
            embed.add_field(
                name="Límite de usuarios",
                value=str(ulimit) if ulimit > 0 else "Sin límite",
                inline=True,
            )

        topic = str(getattr(ch, "topic", "") or "").strip()
        if topic:
            embed.add_field(
                name="Tema",
                value=_clip(sanitize_mentions(topic), 1024),
                inline=False,
            )

        overwrites_txt = _summarize_overwrites(getattr(ch, "overwrites", None))
        embed.add_field(
            name="Permisos sobrescritos",
            value=overwrites_txt,
            inline=False,
        )
        embed.set_footer(text=f"ID: {ch.id}")
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)

    @info.command(
        name="names",
        description="Muestra el historial de nombres y apodos registrados de un usuario.",
    )
    @app_commands.describe(
        usuario="Usuario a consultar (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
    )
    async def names_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
    ) -> None:
        has_raw_id = bool(str(usuario_id or "").strip())
        deferred = await _defer_safely(interaction) if has_raw_id else False
        target, _fetched, err = await _resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=False,
        )
        if err or target is None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed("Historial de nombres", err or "Usuario no encontrado."),
                ephemeral=not deferred,
                deferred=deferred,
            )
            return

        cur_store = _current_store()
        target_uid = int(getattr(target, "id", 0) or 0)
        caller_uid = int(getattr(interaction.user, "id", 0) or 0)
        gid = getattr(interaction, "guild_id", None)
        display_name = sanitize_mentions(
            getattr(target, "display_name", None) or getattr(target, "name", "Usuario")
        )

        if cur_store is not None and get_history_privacy(cur_store, target_uid)["block_names"]:
            msg_desc = (
                "Tienes bloqueado el registro y la visibilidad de tu historial de nombres.\n"
                "Usa el botón **Privacidad** o `/info privacidad` si quieres volver a activarlo."
                if target_uid == caller_uid
                else "Este usuario ha bloqueado la visibilidad de su historial de nombres."
            )
            embed = discord.Embed(
                title=_clip(f"Historial de nombres · {display_name}", 256),
                description=msg_desc,
                color=ACCENT,
            )
            embed.set_footer(text=f"ID: {target_uid}")
            await _send_interaction(
                interaction,
                embed=embed,
                view=HistoryPrivacyOpenView(cur_store),
                deferred=deferred,
            )
            return

        if cur_store is not None:
            member_obj = target if getattr(target, "guild", None) is not None else None
            track_user_snapshot(cur_store, target, member=member_obj)
            rows = get_name_history(
                cur_store,
                target_uid,
                guild_id=gid,
            )
        else:
            rows = []

        pages = _build_name_history_pages(target, rows, per_page=NAMES_PER_PAGE)
        view = NamesPagerView(
            pages,
            store=cur_store,
            owner_id=caller_uid,
            timeout=VIEW_TIMEOUT,
        )
        await _send_interaction(
            interaction,
            embed=view.current_embed,
            view=view,
            deferred=deferred,
        )

    @info.command(
        name="avatars",
        description="Explora el historial de avatares registrados de un usuario (tarjeta 5×5).",
    )
    @app_commands.describe(
        usuario="Usuario a consultar (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
    )
    async def avatars_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
    ) -> None:
        deferred = await _defer_safely(interaction)
        target, _fetched, err = await _resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=False,
        )
        if err or target is None:
            await _send_interaction(
                interaction,
                embed=_build_error_embed("Historial de avatares", err or "Usuario no encontrado."),
                ephemeral=not deferred,
                deferred=deferred,
            )
            return

        cur_store = _current_store()
        target_uid = int(getattr(target, "id", 0) or 0)
        caller_uid = int(getattr(interaction.user, "id", 0) or 0)
        gid = getattr(interaction, "guild_id", None)
        display_name = sanitize_mentions(
            getattr(target, "display_name", None) or getattr(target, "name", "Usuario")
        )
        username = sanitize_mentions(getattr(target, "name", None) or str(target_uid))

        if cur_store is not None and get_history_privacy(cur_store, target_uid)["block_avatars"]:
            msg_desc = (
                "Tienes bloqueado el registro y la visibilidad de tu historial de avatares.\n"
                "Usa el botón **Privacidad** o `/info privacidad` si quieres volver a activarlo."
                if target_uid == caller_uid
                else "Este usuario ha bloqueado la visibilidad de su historial de avatares."
            )
            embed = discord.Embed(
                title=_clip(f"Historial de avatares · {display_name}", 256),
                description=msg_desc,
                color=ACCENT,
            )
            embed.set_footer(text=f"ID: {target_uid}")
            await _send_interaction(
                interaction,
                embed=embed,
                view=HistoryPrivacyOpenView(cur_store),
                deferred=deferred,
            )
            return

        if cur_store is not None:
            member_obj = target if getattr(target, "guild", None) is not None else None
            track_user_snapshot(cur_store, target, member=member_obj, schedule_cache=False)
            rows = get_avatar_history(cur_store, target_uid, guild_id=gid, limit=250)
        else:
            rows = []

        if not rows:
            embed = discord.Embed(
                title=_clip(f"Historial de avatares · {display_name}", 256),
                description="No hay avatares registrados para este usuario.",
                color=ACCENT,
            )
            embed.set_footer(text=f"ID: {target_uid}")
            await _send_interaction(
                interaction,
                embed=embed,
                view=HistoryPrivacyOpenView(cur_store),
                deferred=deferred,
            )
            return

        lang = _resolve_guild_lang(cur_store, gid)
        view = AvatarGridPagerView(
            store=cur_store,
            target_id=target_uid,
            username=username,
            display_name=display_name,
            rows=rows,
            lang=lang,
            owner_id=caller_uid,
            per_page=AVATARS_PER_PAGE,
            timeout=VIEW_TIMEOUT,
        )
        embed, card_file = await view.render_page(0)
        if not view.rows:
            empty_embed = discord.Embed(
                title=_clip(f"Historial de avatares · {display_name}", 256),
                description="No hay avatares registrados para este usuario.",
                color=ACCENT,
            )
            empty_embed.set_footer(text=f"ID: {target_uid}")
            await _send_interaction(
                interaction,
                embed=empty_embed,
                view=HistoryPrivacyOpenView(cur_store),
                deferred=deferred,
            )
            return
        await _send_interaction(
            interaction,
            embed=embed,
            file=card_file,
            view=view,
            deferred=deferred,
        )

    @info.command(
        name="privacidad",
        description="Controla si Null registra/muestra tu historial de nombres y avatares, o bórralo.",
    )
    async def privacidad_cmd(interaction: discord.Interaction) -> None:
        cur_store = _current_store()
        gid = getattr(interaction, "guild_id", None)
        view = HistoryPrivacyView(cur_store, interaction.user, guild_id=gid)
        embed = build_privacy_embed(cur_store, interaction.user, guild_id=gid)
        await interaction.response.send_message(
            embed=embed,
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    tree.add_command(info)

    @tree.command(
        name="snipe",
        description="Muestra el último mensaje eliminado o editado en este canal (hasta 15).",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        indice="Posición del mensaje eliminado o editado (1 = más reciente, hasta 15).",
        tipo="Tipo de mensaje a mostrar: borrado (por defecto) o editado.",
        historial="Abrir vista paginada con los últimos mensajes guardados.",
    )
    async def snipe_cmd(
        interaction: discord.Interaction,
        indice: app_commands.Range[int, 1, 15] = 1,
        tipo: Literal["borrado", "editado"] = "borrado",
        historial: bool = False,
    ) -> None:
        cid = getattr(interaction, "channel_id", None) or getattr(getattr(interaction, "channel", None), "id", 0)
        kind = str(getattr(tipo, "value", tipo) or "borrado").strip().lower()
        is_edited = kind == "editado"

        if is_edited:
            edit_entries = get_edited_snipes(int(cid)) if cid else []
            if not edit_entries:
                embed = discord.Embed(
                    title="EditSnipe",
                    description="No hay mensajes editados recientes en este canal.",
                    color=ACCENT,
                )
                await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
                return

            if historial:
                pages = [build_editsnipe_embed(e, i + 1, len(edit_entries)) for i, e in enumerate(edit_entries)]
                start_idx = min(max(0, int(indice) - 1), len(pages) - 1)
                view = PagerView(
                    pages,
                    owner_id=int(interaction.user.id),
                    start_index=start_idx,
                    timeout=VIEW_TIMEOUT,
                )
                await interaction.response.send_message(
                    embed=view.current_embed,
                    view=view,
                    allowed_mentions=NO_MENTIONS,
                )
                return

            pos = int(indice)
            if pos > len(edit_entries):
                embed = discord.Embed(
                    title="EditSnipe",
                    description=f"Solo hay **{len(edit_entries)}** mensaje(s) editado(s) guardado(s) en este canal.",
                    color=ACCENT,
                )
                await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
                return

            embed = build_editsnipe_embed(edit_entries[pos - 1], pos, len(edit_entries))
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
            return

        entries = get_deleted_snipes(int(cid)) if cid else []
        if not entries:
            embed = discord.Embed(
                title="Snipe",
                description="No hay mensajes eliminados recientes en este canal.",
                color=ACCENT,
            )
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
            return

        if historial:
            pages = [build_snipe_embed(e, i + 1, len(entries)) for i, e in enumerate(entries)]
            start_idx = min(max(0, int(indice) - 1), len(pages) - 1)
            view = PagerView(
                pages,
                owner_id=int(interaction.user.id),
                start_index=start_idx,
                timeout=VIEW_TIMEOUT,
            )
            await interaction.response.send_message(
                embed=view.current_embed,
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
            return

        pos = int(indice)
        if pos > len(entries):
            embed = discord.Embed(
                title="Snipe",
                description=f"Solo hay **{len(entries)}** mensaje(s) eliminado(s) guardado(s) en este canal.",
                color=ACCENT,
            )
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
            return

        embed = build_snipe_embed(entries[pos - 1], pos, len(entries))
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
