"""Módulo de comunidad: /bump, /tag (servidor/global con moderación IA), /reminder y /afk."""

from __future__ import annotations

import asyncio
import colorsys
import io
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import discord
from discord import app_commands

from . import moderation, ranking
from .present import ACCENT, card

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
DISBOARD_BOT_ID = 302050872383242240
DEFAULT_BOT_IDS = str(DISBOARD_BOT_ID)
DEFAULT_COOLDOWN_MINUTES = 120
MAX_ACTIVE_REMINDERS = 15
MIN_DURATION_SECONDS = 10
MAX_DURATION_SECONDS = 90 * 86400
MAX_TAG_CONTENT_LEN = 1900
MAX_GLOBAL_TAGS_PER_USER = 10
MAX_GLOBAL_TAG_MEDIA_URLS = 3
MAX_TAG_MEDIA_BYTES = 8 * 1024 * 1024
MAX_TAG_MEDIA_FILES = 2
ALLOWED_TAG_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif")
ALLOWED_TAG_VIDEO_EXTS = (".mp4", ".webm", ".mov")
ALLOWED_TAG_MEDIA_EXTS = ALLOWED_TAG_IMAGE_EXTS + ALLOWED_TAG_VIDEO_EXTS

_DISCORD_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.(?:gg|io|me|li)|discordapp\.com/invite|discord\.com/invite|dsc\.gg|invite\.gg)/[A-Za-z0-9_-]+",
    re.IGNORECASE,
)
_MD_MASKED_LINK_RE = re.compile(
    r"\[[^\]]+\]\(\s*(?:https?://|www\.|[a-z0-9-]+\.[a-z]{2,}/)[^)]+\)",
    re.IGNORECASE,
)
_HTTP_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_BARE_LINK_RE = re.compile(
    r"(?<![A-Za-z0-9_@.-])(?:"
    r"www\.[a-z0-9-]+\.[a-z]{2,}(?:/[^\s<>\"']*)?"
    r"|[a-z0-9-]+\.(?:com|net|org|gg|io|me|tv|co|xyz|app|dev|es|mx|ar|cl|pe|lat|site|online|store|shop|link|ly|to|be|ru|cn|info|biz|club|vip|top|icu|fun|live|stream|social|ai)(?:/[^\s<>\"']*|\b)"
    r")",
    re.IGNORECASE,
)
_INVITE_OR_SHORTENER_HOSTS = frozenset(
    {
        "discord.gg",
        "www.discord.gg",
        "dsc.gg",
        "www.dsc.gg",
        "discord.io",
        "discord.me",
        "discord.li",
        "invite.gg",
        "bit.ly",
        "tinyurl.com",
        "t.co",
        "goo.gl",
        "ow.ly",
        "is.gd",
        "cutt.ly",
        "rb.gy",
        "shorturl.at",
        "linktr.ee",
        "beacons.ai",
        "t.me",
        "telegram.me",
    }
)
_PURE_GIF_HOSTS = frozenset(
    {
        "tenor.com",
        "www.tenor.com",
        "media.tenor.com",
        "c.tenor.com",
        "giphy.com",
        "www.giphy.com",
        "media.giphy.com",
        "i.giphy.com",
        "media0.giphy.com",
        "media1.giphy.com",
        "media2.giphy.com",
        "media3.giphy.com",
        "media4.giphy.com",
    }
)
MAX_REMINDER_TEXT_LEN = 500
MAX_AFK_REASON_LEN = 200
AFK_NICK_PREFIX = "[AFK] "
MAX_NICK_LEN = 32

_TAG_NAME_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
_MENTION_USER_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_EVERYONE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_DURATION_TOKEN_RE = re.compile(r"(\d+)\s*([a-z]+)")
_BUMP_ERROR_RE = re.compile(r"\berror\b", re.IGNORECASE)

_UNIT_SECONDS = {
    "s": 1,
    "seg": 1,
    "segs": 1,
    "sec": 1,
    "secs": 1,
    "segundo": 1,
    "segundos": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minuto": 60,
    "minutos": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hora": 3600,
    "horas": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "dia": 86400,
    "dias": 86400,
    "day": 86400,
    "days": 86400,
    "w": 7 * 86400,
    "sem": 7 * 86400,
    "semana": 7 * 86400,
    "semanas": 7 * 86400,
    "week": 7 * 86400,
    "weeks": 7 * 86400,
}

# Frases que indican enfriamiento o error (se evalúan ANTES que las palabras de éxito).
_BUMP_NEGATIVE_PHRASES = (
    "please wait",
    "wait another",
    "until the server can be bumped",
    "can be bumped",
    "before you can bump",
    "minutes until",
    "minutes left",
    "minutes remaining",
    "espera otro",
    "espera otros",
    "tienes que esperar",
    "debes esperar",
    "minutos antes",
    "minutos restantes",
    "para poder hacer bump",
    "antes de volver",
    "pueda ser bumpeado",
    "cooldown",
    "try again",
    "intentalo de nuevo",
    "vuelve a intentarlo",
    "cannot bump",
    "no puedes hacer bump",
    "no se pudo",
    "already bumped",
    "ya fue bumpeado",
    "ya se ha hecho bump",
    "bump failed",
)

# Palabras/frases que confirman un bump exitoso (EN, ES, FR, DE, PT, JA, ZH).
_BUMP_SUCCESS_PHRASES = (
    "bump done",
    "bumpeo hecho",
    "¡hecho!",
    "hecho!",
    "bump exitoso",
    "server bumped",
    "servidor bumpeado",
    "bump realizado",
    "bump completado",
    "thanks for bumping",
    "gracias por bumpear",
    "gracias por el bump",
    "bumped!",
    "has bumped",
    "bumped the server",
    "bumped this server",
    "bumped",
    "bump effectue",
    "bump effectué",
    "serveur bumpe",
    "serveur bumpé",
    "merci d'avoir bump",
    "bump erfolgreich",
    "erfolgreich gebumpt",
    "danke fürs bumpen",
    "danke furs bumpen",
    "bump feito",
    "bump concluido",
    "bump concluído",
    "servidor bumpado",
    "obrigado por bumpar",
    "表示順をアップしたよ",
    "バンプ完了",
    "バンプしました",
    "顶贴成功",
    "已顶贴",
    "提升成功",
)

_COMMUNITY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bump_configs(
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER DEFAULT 1,
    channel_id INTEGER DEFAULT 0,
    last_bump_channel_id INTEGER DEFAULT 0,
    bot_ids TEXT DEFAULT '302050872383242240',
    remind_enabled INTEGER DEFAULT 0,
    remind_role_id INTEGER DEFAULT 0,
    cooldown_minutes INTEGER DEFAULT 120,
    last_bump_at INTEGER DEFAULT 0,
    last_bumper_id INTEGER DEFAULT 0,
    remind_sent INTEGER DEFAULT 1,
    updated_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS bump_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    bot_id INTEGER DEFAULT 0,
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS bump_events_guild_ts ON bump_events(guild_id, ts);
CREATE INDEX IF NOT EXISTS bump_events_guild_user_ts ON bump_events(guild_id, user_id, ts);
CREATE TABLE IF NOT EXISTS tags(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    guild_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    media_json TEXT DEFAULT '[]',
    author_id INTEGER NOT NULL,
    uses INTEGER DEFAULT 0,
    hidden INTEGER DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(scope, guild_id, name)
);
CREATE INDEX IF NOT EXISTS tags_scope_guild_uses ON tags(scope, guild_id, hidden, uses DESC);
CREATE TABLE IF NOT EXISTS tag_bans(
    scope TEXT NOT NULL,
    guild_id INTEGER NOT NULL DEFAULT 0,
    user_id INTEGER NOT NULL,
    reason TEXT DEFAULT '',
    banned_by INTEGER DEFAULT 0,
    banned_at INTEGER NOT NULL,
    PRIMARY KEY(scope, guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS tag_guild_settings(
    guild_id INTEGER PRIMARY KEY,
    allow_global INTEGER NOT NULL DEFAULT 1,
    updated_by INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reminders(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    guild_id INTEGER DEFAULT 0,
    channel_id INTEGER DEFAULT 0,
    text TEXT NOT NULL,
    kind TEXT DEFAULT 'custom',
    command_name TEXT DEFAULT '',
    fire_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    fired INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS reminders_fired_fire_at ON reminders(fired, fire_at);
CREATE TABLE IF NOT EXISTS afk_users(
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reason TEXT DEFAULT '',
    set_at INTEGER NOT NULL,
    PRIMARY KEY(guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS afk_nicks(
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    orig_nick TEXT,
    PRIMARY KEY(guild_id, user_id)
);
"""


# ---------------------------------------------------------------------------
# Inicialización de tablas y utilidades comunes
# ---------------------------------------------------------------------------


def _raw_db(db_or_store) -> sqlite3.Connection:
    return getattr(db_or_store, "db", db_or_store)


def _migrate_afk_users_table(conn: sqlite3.Connection) -> None:
    """Migra `afk_users` global (sin `guild_id`) a tabla por servidor `(guild_id, user_id)`."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(afk_users)").fetchall()}
    if not cols or "guild_id" in cols:
        return
    conn.execute("ALTER TABLE afk_users RENAME TO afk_users_legacy")
    conn.execute(
        """
        CREATE TABLE afk_users(
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            reason TEXT DEFAULT '',
            set_at INTEGER NOT NULL,
            PRIMARY KEY(guild_id, user_id)
        )
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO afk_users(guild_id, user_id, reason, set_at)
        SELECT n.guild_id, l.user_id, l.reason, l.set_at
        FROM afk_users_legacy l
        JOIN afk_nicks n ON n.user_id = l.user_id
        WHERE n.guild_id > 0
        """
    )
    conn.execute("DROP TABLE afk_users_legacy")


def _migrate_tag_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tags)").fetchall()}
    if cols and "media_json" not in cols:
        conn.execute("ALTER TABLE tags ADD COLUMN media_json TEXT DEFAULT '[]'")


def init_community_tables(db) -> None:
    """Crea idempotentemente las tablas del módulo de comunidad en `store.db`."""
    conn = _raw_db(db)
    conn.executescript(_COMMUNITY_SCHEMA_SQL)
    _migrate_afk_users_table(conn)
    _migrate_tag_columns(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bump_configs)").fetchall()}
    if "last_bump_channel_id" not in cols:
        conn.execute("ALTER TABLE bump_configs ADD COLUMN last_bump_channel_id INTEGER DEFAULT 0")


def _ensure_tables(db) -> sqlite3.Connection:
    conn = _raw_db(db)
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('afk_users', 'afk_nicks')"
    ).fetchone()
    if not row or int(row[0] or 0) < 2:
        init_community_tables(conn)
    else:
        _migrate_afk_users_table(conn)
        _migrate_tag_columns(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(bump_configs)").fetchall()}
        if "last_bump_channel_id" not in cols:
            conn.execute("ALTER TABLE bump_configs ADD COLUMN last_bump_channel_id INTEGER DEFAULT 0")
    return conn


def _strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in norm if unicodedata.category(c) != "Mn")


def sanitize_pings(text: str) -> str:
    """Neutraliza menciones masivas (`@everyone`, `@here`) y menciones de roles (`<@&id>`)."""
    out = _EVERYONE_RE.sub(lambda m: f"@\u200b{m.group(1)}", str(text or ""))
    out = _ROLE_MENTION_RE.sub(lambda m: f"<@\u200b&{m.group(1)}>", out)
    return out


def parse_duration(raw: str) -> int | None:
    """Parsea duraciones humanas (`30s`, `15m`, `2h30m`, `2d 4h 10m`, `3 horas`, `1 día`) -> segundos.

    Limita el resultado al rango [10 s, 90 días]. Devuelve `None` si la cadena es inválida o <= 0.
    """
    cleaned = _strip_accents(str(raw or "")).lower().strip()
    if not cleaned:
        return None
    cleaned = re.sub(r"[,+]", " ", cleaned)
    cleaned = re.sub(r"\b(?:y|and)\b", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return None

    pos = 0
    total = 0
    for match in _DURATION_TOKEN_RE.finditer(cleaned):
        if cleaned[pos : match.start()].strip():
            return None
        amount = int(match.group(1))
        unit = match.group(2)
        mult = _UNIT_SECONDS.get(unit)
        if mult is None:
            return None
        total += amount * mult
        pos = match.end()
    if pos == 0 or cleaned[pos:].strip():
        return None
    if total <= 0:
        return None
    return max(MIN_DURATION_SECONDS, min(MAX_DURATION_SECONDS, total))


def _format_elapsed(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec}s"
    mins, rem_s = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    days, hours = divmod(hours, 24)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    if not parts and rem_s:
        parts.append(f"{rem_s}s")
    return " ".join(parts[:2]) or "0s"


def _is_bot_admin(uid: int, service) -> bool:
    u = int(uid or 0)
    if not u or service is None:
        return False
    store = getattr(service, "store", None)
    store_admins = getattr(store, "admins", None) or ()
    if u in store_admins:
        return True
    cfg = getattr(service, "config", None)
    if cfg is not None and callable(getattr(cfg, "is_admin", None)):
        return bool(cfg.is_admin(u))
    return False


def _is_server_admin(interaction, service) -> bool:
    user = getattr(interaction, "user", None)
    perms = getattr(user, "guild_permissions", None)
    if getattr(perms, "administrator", False):
        return True
    return _is_bot_admin(getattr(user, "id", 0), service)


def _check_prefix(client) -> str:
    icons = getattr(client, "icons", None) or {}
    chk = icons.get("check")
    return f"{chk} " if chk else ""


def _can_defer(interaction) -> bool:
    if getattr(interaction, "_is_prefix", False):
        return False
    resp = getattr(interaction, "response", None)
    return callable(getattr(resp, "defer", None)) and callable(
        getattr(interaction, "edit_original_response", None)
    )


async def _send(
    interaction,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    ephemeral: bool = False,
    deferred: bool = False,
    allowed_mentions: discord.AllowedMentions | None = None,
    files: list[discord.File] | None = None,
    view: discord.ui.View | None = None,
) -> None:
    am = allowed_mentions or NO_MENTIONS
    extra: dict = {}
    if view is not None:
        extra["view"] = view
    if deferred:
        kw = {"content": content, "embed": embed, "allowed_mentions": am, **extra}
        if files:
            kw["attachments"] = files
        await interaction.edit_original_response(**kw)
        return
    if files:
        extra["files"] = files
    if embed is not None and content:
        await interaction.response.send_message(
            content, embed=embed, ephemeral=ephemeral, allowed_mentions=am, **extra
        )
    elif embed is not None:
        await interaction.response.send_message(
            embed=embed, ephemeral=ephemeral, allowed_mentions=am, **extra
        )
    elif files and not content:
        await interaction.response.send_message(
            ephemeral=ephemeral, allowed_mentions=am, **extra
        )
    else:
        await interaction.response.send_message(
            content or "", ephemeral=ephemeral, allowed_mentions=am, **extra
        )


def _touch_user(store, user_obj) -> None:
    if store is None or user_obj is None:
        return
    uid = getattr(user_obj, "id", None)
    if not uid:
        return
    name = ranking._member_display_name(user_obj)
    if name and callable(getattr(store, "touch_user", None)):
        try:
            store.touch_user(int(uid), name)
        except Exception:
            pass


def _tz_name(service) -> str:
    return str(getattr(getattr(service, "config", None), "timezone", "Europe/Madrid") or "Europe/Madrid")


def _period_start_ts(period: str, *, tz_name: str = "Europe/Madrid", now_ts: int | None = None) -> tuple[int, str]:
    """Devuelve `(start_unix_ts, label)` para periodos `semanal`, `mensual` o `total`."""
    now_dt = ranking.now_local(tz_name, ts=now_ts)
    tz = ranking.tz_for(tz_name)
    if period == "semanal":
        start_iso, _, _, rng = ranking.current_week_window(now_dt, lang="es")
        d = datetime.fromisoformat(start_iso).date()
        start_dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)
        return int(start_dt.timestamp()), f"Semanal ({rng})"
    if period == "mensual":
        start_iso, _, _, rng = ranking.current_month_window(now_dt, lang="es")
        d = datetime.fromisoformat(start_iso).date()
        start_dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)
        return int(start_dt.timestamp()), f"Mensual ({rng})"
    return 0, "Total histórico"


# ---------------------------------------------------------------------------
# Bump: helpers DB + detección de mensajes
# ---------------------------------------------------------------------------


def _parse_bot_ids(raw: str | None) -> set[int]:
    out: set[int] = set()
    for part in re.split(r"[\s,;]+", str(raw or "")):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val > 0:
                out.add(val)
    return out


def _bump_config_get(db, guild_id: int) -> dict | None:
    conn = _ensure_tables(db)
    row = conn.execute(
        "SELECT * FROM bump_configs WHERE guild_id=?", (int(guild_id),)
    ).fetchone()
    return dict(row) if row else None


def _bump_config_upsert(db, guild_id: int, **fields) -> dict:
    conn = _ensure_tables(db)
    gid = int(guild_id)
    now = int(time.time())
    allowed = {
        "enabled",
        "channel_id",
        "last_bump_channel_id",
        "bot_ids",
        "remind_enabled",
        "remind_role_id",
        "cooldown_minutes",
        "last_bump_at",
        "last_bumper_id",
        "remind_sent",
    }
    clean = {k: v for k, v in fields.items() if k in allowed}
    conn.execute(
        "INSERT OR IGNORE INTO bump_configs(guild_id, updated_at) VALUES(?, ?)",
        (gid, now),
    )
    if clean:
        clean["updated_at"] = now
        sets = ", ".join(f"{k}=?" for k in clean)
        conn.execute(
            f"UPDATE bump_configs SET {sets} WHERE guild_id=?",
            (*clean.values(), gid),
        )
    return _bump_config_get(conn, gid) or {}


def _extract_message_text(message) -> str:
    parts: list[str] = []
    content = getattr(message, "content", None)
    if content:
        parts.append(str(content))
    for emb in getattr(message, "embeds", None) or ():
        for attr in ("title", "description"):
            val = getattr(emb, attr, None)
            if val:
                parts.append(str(val))
        author = getattr(emb, "author", None)
        if author and getattr(author, "name", None):
            parts.append(str(author.name))
        footer = getattr(emb, "footer", None)
        if footer and getattr(footer, "text", None):
            parts.append(str(footer.text))
        for fld in getattr(emb, "fields", None) or ():
            if getattr(fld, "name", None):
                parts.append(str(fld.name))
            if getattr(fld, "value", None):
                parts.append(str(fld.value))
    return "\n".join(parts)


def is_bump_success_text(text: str) -> bool:
    """Devuelve True solo si el texto parece una confirmación de bump y NO un cooldown/error."""
    raw = str(text or "").strip()
    if not raw:
        return False
    low = raw.lower()
    folded = _strip_accents(low)
    if _BUMP_ERROR_RE.search(low) or _BUMP_ERROR_RE.search(folded):
        return False
    for bad in _BUMP_NEGATIVE_PHRASES:
        if bad in low or bad in folded:
            return False
    for good in _BUMP_SUCCESS_PHRASES:
        if good in low or good in folded:
            return True
    return False


async def _resolve_bumper(bot, message, text: str, bot_id: int) -> tuple[int, str]:
    """Resuelve `(user_id, display_name)` del usuario que ejecutó el bump."""
    meta = getattr(message, "interaction_metadata", None)
    meta_user = getattr(meta, "user", None) if meta is not None else None
    if meta_user is not None and getattr(meta_user, "id", None):
        return int(meta_user.id), ranking._member_display_name(meta_user)

    inter = getattr(message, "interaction", None)
    inter_user = getattr(inter, "user", None) if inter is not None else None
    if inter_user is not None and getattr(inter_user, "id", None):
        return int(inter_user.id), ranking._member_display_name(inter_user)

    guild = getattr(message, "guild", None)
    uid = 0
    for m in _MENTION_USER_RE.finditer(text):
        cand = int(m.group(1))
        if cand != bot_id:
            uid = cand
            break
    if not uid:
        return 0, ""

    name = ""
    if guild is not None and callable(getattr(guild, "get_member", None)):
        member = guild.get_member(uid)
        if member is not None:
            name = ranking._member_display_name(member)
    if not name and guild is not None and callable(getattr(guild, "fetch_member", None)):
        try:
            member = await guild.fetch_member(uid)
            name = ranking._member_display_name(member)
        except Exception:
            name = ""
    if not name and bot is not None and callable(getattr(bot, "fetch_user", None)):
        try:
            user = await bot.fetch_user(uid)
            name = ranking._member_display_name(user)
        except Exception:
            name = ""
    return uid, name


async def handle_bump_message(bot, message, *, now_ts: int | None = None) -> bool:
    """Detecta un bump exitoso en servidores con `bump_configs.enabled=1` y lo registra."""
    guild = getattr(message, "guild", None)
    author = getattr(message, "author", None)
    if guild is None or author is None:
        return False
    gid = getattr(guild, "id", None)
    aid = getattr(author, "id", None)
    if not gid or not aid:
        return False

    store = getattr(getattr(bot, "service", None), "store", None)
    if store is None:
        return False
    conn = _ensure_tables(store.db)
    cfg = _bump_config_get(conn, int(gid))
    if not cfg:
        br_getter = getattr(store, "bump_ranking_config", None)
        br_cfg = br_getter(int(gid)) if callable(br_getter) else None
        if br_cfg and int(br_cfg.get("enabled") or 0):
            cfg = _bump_config_upsert(conn, int(gid), enabled=1)
    if not cfg or not int(cfg.get("enabled") or 0):
        return False

    bot_ids = _parse_bot_ids(cfg.get("bot_ids") or DEFAULT_BOT_IDS)
    if int(aid) not in bot_ids:
        return False

    ch_filter = int(cfg.get("channel_id") or 0)
    msg_ch_id = int(getattr(getattr(message, "channel", None), "id", 0) or 0)
    if ch_filter and msg_ch_id != ch_filter:
        return False

    msg_id = int(getattr(message, "id", 0) or 0)
    if msg_id > 0:
        seen = getattr(bot, "_bump_processed_msg_ids", None)
        if isinstance(seen, dict) and msg_id in seen:
            return False

    combined = _extract_message_text(message)
    if not is_bump_success_text(combined):
        return False

    uid, display_name = await _resolve_bumper(bot, message, combined, int(aid))
    if not uid:
        return False

    ts = int(time.time()) if now_ts is None else int(now_ts)
    if display_name and callable(getattr(store, "touch_user", None)):
        try:
            store.touch_user(uid, display_name)
        except Exception:
            pass
    elif callable(getattr(store, "touch_user", None)):
        try:
            store.touch_user(uid)
        except Exception:
            pass

    conn.execute(
        "INSERT INTO bump_events(guild_id, user_id, bot_id, ts) VALUES(?, ?, ?, ?)",
        (int(gid), int(uid), int(aid), ts),
    )
    conn.execute(
        "UPDATE bump_configs SET last_bump_at=?, last_bumper_id=?, last_bump_channel_id=?, "
        "remind_sent=0, updated_at=? WHERE guild_id=?",
        (ts, int(uid), int(msg_ch_id), ts, int(gid)),
    )
    if msg_id > 0:
        seen = getattr(bot, "_bump_processed_msg_ids", None)
        if not isinstance(seen, dict):
            seen = {}
            try:
                setattr(bot, "_bump_processed_msg_ids", seen)
            except Exception:
                seen = None
        if isinstance(seen, dict):
            seen[msg_id] = ts
            if len(seen) > 256:
                for old_id in list(seen.keys())[:-128]:
                    seen.pop(old_id, None)
    return True


def bump_leaderboard(
    db,
    guild_id: int,
    *,
    period: str = "semanal",
    tz_name: str = "Europe/Madrid",
    now_ts: int | None = None,
    limit: int = 15,
) -> tuple[list[tuple[int, int]], int, str]:
    """Devuelve `(top_rows[(uid, count)], total_bumps, period_label)` para un servidor."""
    conn = _ensure_tables(db)
    start_ts, label = _period_start_ts(period, tz_name=tz_name, now_ts=now_ts)
    rows = conn.execute(
        "SELECT user_id, COUNT(*) AS cnt FROM bump_events "
        "WHERE guild_id=? AND ts>=? GROUP BY user_id ORDER BY cnt DESC, MAX(ts) ASC LIMIT ?",
        (int(guild_id), start_ts, int(limit)),
    ).fetchall()
    total_row = conn.execute(
        "SELECT COUNT(*) FROM bump_events WHERE guild_id=? AND ts>=?",
        (int(guild_id), start_ts),
    ).fetchone()
    total = int(total_row[0] or 0) if total_row else 0
    return [(int(r["user_id"]), int(r["cnt"])) for r in rows], total, label


# ---------------------------------------------------------------------------
# Tags: normalización, moderación IA y helpers DB
# ---------------------------------------------------------------------------


def normalize_tag_name(raw: str) -> str | None:
    """Normaliza un nombre de tag y valida `[a-z0-9_-]{2,32}`."""
    s = str(raw or "").strip().lower()
    if not _TAG_NAME_RE.fullmatch(s):
        return None
    return s


def _db_scope(ambito: str) -> str:
    return "global" if str(ambito or "").strip().lower() == "global" else "guild"


def _scope_label(db_scope: str) -> str:
    return "Global" if db_scope == "global" else "Servidor"


def _moderation_chunks(text: str, *, window: int = 1400, overlap: int = 200) -> list[str]:
    """Divide textos largos (>1500 chars) en ventanas solapadas para evitar puntos ciegos en el guardrail."""
    if len(text) <= 1500:
        return [text]
    step = max(1, int(window) - int(overlap))
    chunks: list[str] = []
    start = 0
    while start < len(text):
        chunks.append(text[start : start + window])
        if start + window >= len(text):
            break
        start += step
    return chunks


def _clean_extracted_url(raw_url: str) -> str:
    u = str(raw_url or "").strip()
    while u and u[-1] in ".,;:!?'\"`>]}":
        u = u[:-1]
    while u.endswith(")") and u.count(")") > u.count("("):
        u = u[:-1]
    return u


def is_allowed_global_media_url(raw_url: str) -> bool:
    """True solo si `raw_url` es un enlace directo de multimedia (imagen, GIF, WebP o MP4/WebM/MOV)."""
    clean = _clean_extracted_url(raw_url)
    if not clean:
        return False
    if _DISCORD_INVITE_RE.search(clean):
        return False
    try:
        parsed = urllib.parse.urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host or host in ("localhost",):
        return False
    if host in _INVITE_OR_SHORTENER_HOSTS:
        return False
    if host in ("discord.com", "www.discord.com", "discordapp.com", "www.discordapp.com"):
        # En discord.com/discordapp.com nunca permitir /invite/ ni páginas web; solo /attachments/ con ext media
        if not parsed.path.lower().startswith("/attachments/"):
            return False
    path_low = urllib.parse.unquote(parsed.path or "").lower().rstrip("/")
    if any(path_low.endswith(ext) for ext in ALLOWED_TAG_MEDIA_EXTS):
        base = path_low.rsplit("/", 1)[-1]
        stem = base.rsplit(".", 1)[0]
        return len(stem) >= 1
    if host in _PURE_GIF_HOSTS and (
        path_low.startswith(("/view/", "/gifs/", "/media/"))
        or "/view/" in path_low
        or "/gifs/" in path_low
    ):
        return True
    return False


def validate_global_tag_links(text: str) -> moderation.Verdict:
    """Política anti-spam de enlaces para tags globales.

    - Bloquea invitaciones de Discord en cualquier formato (`discord.gg/...`, `discord.com/invite/...`, etc.).
    - Bloquea enlaces externos, acortadores, dominios sueltos y enlaces Markdown camuflados.
    - Permite únicamente hasta `MAX_GLOBAL_TAG_MEDIA_URLS` enlaces directos de multimedia
      (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.avif`, `.mp4`, `.webm`, `.mov` o GIFs de Tenor/Giphy).
    """
    payload = str(text or "")
    if not payload.strip():
        return moderation.Verdict(True, "global_links_ok")

    if _DISCORD_INVITE_RE.search(payload):
        return moderation.Verdict(
            False,
            layer="global_link_policy",
            category="invite_prohibida",
            reason="Las invitaciones de Discord no están permitidas en tags globales (solo en tags de servidor).",
        )

    if _MD_MASKED_LINK_RE.search(payload):
        return moderation.Verdict(
            False,
            layer="global_link_policy",
            category="link_externo",
            reason="No se permiten enlaces camuflados en Markdown en tags globales; usa solo enlaces directos de multimedia o adjuntos.",
        )

    url_matches = list(_HTTP_URL_RE.finditer(payload))
    if len(url_matches) > MAX_GLOBAL_TAG_MEDIA_URLS:
        return moderation.Verdict(
            False,
            layer="global_link_policy",
            category="spam_links",
            reason=f"Demasiados enlaces en un tag global (máximo {MAX_GLOBAL_TAG_MEDIA_URLS} enlaces multimedia directos).",
        )

    stripped_parts: list[str] = []
    last_idx = 0
    for m in url_matches:
        raw_u = m.group(0)
        if not is_allowed_global_media_url(raw_u):
            return moderation.Verdict(
                False,
                layer="global_link_policy",
                category="link_no_permitido",
                reason=(
                    "En tags globales no se permiten enlaces externos ni spam de links: "
                    "solo enlaces directos de multimedia (imágenes, GIF, WebP o MP4) o archivos adjuntos."
                ),
            )
        stripped_parts.append(payload[last_idx : m.start()])
        last_idx = m.end()
    stripped_parts.append(payload[last_idx:])
    remaining = " ".join(stripped_parts)

    if _BARE_LINK_RE.search(remaining):
        return moderation.Verdict(
            False,
            layer="global_link_policy",
            category="link_no_permitido",
            reason=(
                "En tags globales no se permiten dominios o enlaces externos: "
                "solo enlaces directos `https://...` de multimedia (imágenes, GIF, WebP o MP4) o archivos adjuntos."
            ),
        )

    return moderation.Verdict(True, "global_links_ok")


def _tag_media_dir(config) -> Path:
    base = Path(getattr(config, "data_dir", None) or "data") / "tag_media"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _parse_tag_media_list(row: dict | sqlite3.Row | None) -> list[str]:
    if not row:
        return []
    raw = row["media_json"] if "media_json" in row.keys() else "[]"
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x) for x in parsed if isinstance(x, str) and x.strip()]
    except Exception:
        pass
    return []


def _delete_tag_media_files(config, media_items: list[str] | str | None) -> None:
    if not media_items:
        return
    if isinstance(media_items, str):
        try:
            items = json.loads(media_items)
        except Exception:
            items = []
    else:
        items = list(media_items)
    if not items:
        return
    try:
        mdir = _tag_media_dir(config).resolve()
    except Exception:
        return
    for rel in items:
        clean_name = os.path.basename(str(rel or "").strip())
        if not clean_name:
            continue
        target = (mdir / clean_name).resolve()
        if target.parent == mdir and target.is_file():
            try:
                target.unlink()
            except OSError:
                pass


def _load_tag_discord_files(config, row: dict | sqlite3.Row | None) -> list[discord.File]:
    items = _parse_tag_media_list(row)
    if not items:
        return []
    mdir = _tag_media_dir(config).resolve()
    out: list[discord.File] = []
    for rel in items[:MAX_TAG_MEDIA_FILES]:
        clean_name = os.path.basename(rel)
        target = (mdir / clean_name).resolve()
        if target.parent == mdir and target.is_file():
            display_name = clean_name.split("_", 1)[1] if "_" in clean_name else clean_name
            out.append(discord.File(str(target), filename=display_name))
    return out


def _tag_has_media(row: dict | sqlite3.Row | None) -> bool:
    if not row:
        return False
    if _parse_tag_media_list(row):
        return True
    txt = str(row["content"] or "")
    return any(is_allowed_global_media_url(m.group(0)) for m in _HTTP_URL_RE.finditer(txt))


def _is_valid_video_container(data: bytes, ext: str) -> bool:
    if len(data) < 12:
        return False
    if ext in (".mp4", ".mov"):
        return b"ftyp" in data[:32] or data[:4] in (b"\x00\x00\x00\x14", b"\x00\x00\x00\x18", b"\x00\x00\x00\x1c", b"\x00\x00\x00 ")
    if ext == ".webm":
        return data.startswith(b"\x1a\x45\xdf\xa3")
    return False


def _extract_video_moderation_frames(video_bytes: bytes, suffix: str) -> list[bytes]:
    """Extrae hasta 3 fotogramas JPEG de un vídeo usando `ffmpeg` (si está instalado) para moderación visual."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return []
    frames: list[bytes] = []
    with tempfile.TemporaryDirectory(prefix="null_tag_vid_") as tmpdir:
        in_path = os.path.join(tmpdir, f"in{suffix}")
        out_pat = os.path.join(tmpdir, "frame_%02d.jpg")
        with open(in_path, "wb") as f:
            f.write(video_bytes)
        try:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    in_path,
                    "-vf",
                    "fps=1,scale='min(640,iw)':-2",
                    "-frames:v",
                    "3",
                    "-q:v",
                    "4",
                    out_pat,
                ],
                check=False,
                timeout=8,
            )
            for fname in sorted(os.listdir(tmpdir)):
                if fname.startswith("frame_") and fname.endswith(".jpg"):
                    fpath = os.path.join(tmpdir, fname)
                    with open(fpath, "rb") as jf:
                        jb = jf.read()
                        if jb:
                            frames.append(jb)
        except Exception:
            pass
    return frames[:3]


async def validate_and_save_tag_media(
    attachments: list,
    *,
    config,
) -> tuple[bool, list[str], str]:
    """Valida tipo/tamaño, modera visualmente contra NSFW/gore y guarda en `data/tag_media/`."""
    atts = [a for a in (attachments or ()) if a is not None]
    if not atts:
        return True, [], ""
    if len(atts) > MAX_TAG_MEDIA_FILES:
        return False, [], f"Máximo **{MAX_TAG_MEDIA_FILES}** archivos multimedia por tag."

    from PIL import Image

    from . import mimic

    openai_key = str(getattr(config, "openai_key", "") or "")
    se_user = str(getattr(config, "sightengine_user", "") or "")
    se_secret = str(getattr(config, "sightengine_secret", "") or "")

    prepared: list[tuple[str, bytes]] = []
    for att in atts:
        raw_fname = str(getattr(att, "filename", "") or "media").strip()
        safe_base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(raw_fname))[:80] or "media"
        low_fname = safe_base.lower()
        ctype = str(getattr(att, "content_type", "") or "").lower().split(";", 1)[0].strip()

        ext = ""
        for cand_ext in ALLOWED_TAG_MEDIA_EXTS:
            if low_fname.endswith(cand_ext):
                ext = cand_ext
                break
        if not ext:
            ext_map = {
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "image/gif": ".gif",
                "image/webp": ".webp",
                "image/avif": ".avif",
                "video/mp4": ".mp4",
                "video/webm": ".webm",
                "video/quicktime": ".mov",
            }
            ext = ext_map.get(ctype, "")
            if ext:
                safe_base = f"{safe_base}{ext}"
        if not ext:
            return (
                False,
                [],
                f"El archivo `{raw_fname}` no es multimedia compatible. "
                "Solo se permiten imágenes (`PNG`, `JPG`, `GIF`, `WebP`) o vídeos (`MP4`, `WebM`, `MOV`).",
            )
        if ctype and not (ctype.startswith("image/") or ctype.startswith("video/") or ctype == "application/octet-stream"):
            return (
                False,
                [],
                f"Tipo de archivo no permitido (`{ctype}`). Adjunta solo imágenes, GIF, WebP o vídeos MP4.",
            )

        decl_size = int(getattr(att, "size", 0) or 0)
        if decl_size > MAX_TAG_MEDIA_BYTES:
            return False, [], f"El archivo `{raw_fname}` supera el límite de **8 MB**."

        data = await att.read()
        if not data:
            return False, [], f"El archivo `{raw_fname}` está vacío."
        if len(data) > MAX_TAG_MEDIA_BYTES:
            return False, [], f"El archivo `{raw_fname}` supera el límite de **8 MB**."

        is_video = ext in ALLOWED_TAG_VIDEO_EXTS
        if is_video:
            if not _is_valid_video_container(data, ext):
                return False, [], f"El archivo `{raw_fname}` no es un vídeo `{ext}` válido."
            if openai_key or (se_user and se_secret):
                vframes = await asyncio.to_thread(_extract_video_moderation_frames, data, ext)
                for vf in vframes:
                    allowed_v, reason_v = await mimic.moderate_mimic_media_bytes(
                        vf,
                        openai_key=openai_key,
                        sightengine_user=se_user,
                        sightengine_secret=se_secret,
                    )
                    if not allowed_v:
                        return (
                            False,
                            [],
                            f"Vídeo bloqueado por moderación IA ({reason_v or 'contenido inapropiado'}).",
                        )
        else:
            def _verify_img(buf: bytes) -> bool:
                import io

                with Image.open(io.BytesIO(buf)) as im:
                    im.load()
                return True

            try:
                await asyncio.to_thread(_verify_img, data)
            except Exception:
                return False, [], f"El archivo `{raw_fname}` no es una imagen o GIF válido."

            allowed_img, reason_img = await mimic.moderate_mimic_media_bytes(
                data,
                openai_key=openai_key,
                sightengine_user=se_user,
                sightengine_secret=se_secret,
            )
            if not allowed_img:
                return (
                    False,
                    [],
                    f"Imagen/GIF bloqueado por moderación IA ({reason_img or 'contenido NSFW/gore no permitido'}).",
                )

        prepared.append((safe_base, data))

    mdir = _tag_media_dir(config)
    saved_names: list[str] = []
    try:
        for safe_base, data in prepared:
            stored_name = f"{uuid.uuid4().hex[:12]}_{safe_base}"
            (mdir / stored_name).write_bytes(data)
            saved_names.append(stored_name)
    except Exception:
        _delete_tag_media_files(config, saved_names)
        return False, [], "No se pudo guardar el archivo multimedia del tag."

    return True, saved_names, ""


async def moderate_tag_content(text: str, *, scope: str, config) -> moderation.Verdict:
    """Ejecuta moderación en capas para tags.

    - Tags globales (`scope='global'`): política estricta anti-links/invites (`validate_global_tag_links`,
      solo permite links directos de multimedia), `moderation.lexical_check` y `moderation.llm_guardrail`.
    - Tags de servidor (`scope='guild'`): `moderation.lexical_check` y `moderation.moderate_text`
      (sí permite enlaces externos e invitaciones del servidor).
    """
    payload = str(text or "").strip()
    if scope == "global":
        v_links = validate_global_tag_links(payload)
        if not v_links.allowed:
            return v_links

    v1 = moderation.lexical_check(payload)
    if not v1.allowed:
        return v1

    openai_key = str(getattr(config, "openai_key", "") or "")
    nvidia_key = str(getattr(config, "nvidia_key", "") or "")

    if scope == "global":
        chunks = _moderation_chunks(payload, window=1400, overlap=200)
        last_verdict = moderation.Verdict(True, "layer2")
        for chunk in chunks:
            v2 = await moderation.llm_guardrail(chunk, nvidia_key, openai_key=openai_key)
            if not v2.allowed:
                if v2.category == "no_key" and not nvidia_key and not openai_key:
                    v_txt = await moderation.moderate_text(payload, openai_key)
                    if not v_txt.allowed:
                        return v_txt
                    return moderation.Verdict(True, "layer1_only_no_keys")
                return v2
            last_verdict = v2
        return last_verdict

    v_txt = await moderation.moderate_text(payload, openai_key)
    if not v_txt.allowed:
        return v_txt
    return moderation.Verdict(True, "pass")


def _tag_ban_get(db, scope: str, guild_id: int, user_id: int) -> dict | None:
    conn = _ensure_tables(db)
    gid = 0 if scope == "global" else int(guild_id)
    row = conn.execute(
        "SELECT * FROM tag_bans WHERE scope=? AND guild_id=? AND user_id=?",
        (scope, gid, int(user_id)),
    ).fetchone()
    return dict(row) if row else None


def guild_allows_global_tags(db, guild_id: int | None) -> bool:
    """True si los tags globales están permitidos en `guild_id` (siempre True en DM o por defecto)."""
    gid = int(guild_id or 0)
    if gid <= 0:
        return True
    conn = _ensure_tables(db)
    row = conn.execute(
        "SELECT allow_global FROM tag_guild_settings WHERE guild_id=?",
        (gid,),
    ).fetchone()
    if row is None:
        return True
    return bool(int(row["allow_global"]))


def set_guild_global_tags(db, guild_id: int, allow: bool, *, by_uid: int = 0) -> None:
    """Activa o desactiva el uso de tags globales dentro de un servidor."""
    gid = int(guild_id or 0)
    if gid <= 0:
        return
    conn = _ensure_tables(db)
    conn.execute(
        "INSERT INTO tag_guild_settings(guild_id, allow_global, updated_by, updated_at) "
        "VALUES(?, ?, ?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET "
        "allow_global=excluded.allow_global, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
        (gid, 1 if allow else 0, int(by_uid or 0), int(time.time())),
    )


def _is_guild_owner(interaction: discord.Interaction) -> bool:
    guild = getattr(interaction, "guild", None)
    owner_id = getattr(guild, "owner_id", None)
    user = getattr(interaction, "user", None)
    uid = getattr(user, "id", None)
    return owner_id is not None and uid is not None and int(owner_id) == int(uid)


def _tag_get(db, scope: str, guild_id: int, name: str, *, include_hidden: bool = False) -> dict | None:
    conn = _ensure_tables(db)
    gid = 0 if scope == "global" else int(guild_id)
    sql = "SELECT * FROM tags WHERE scope=? AND guild_id=? AND name=?"
    if not include_hidden:
        sql += " AND hidden=0"
    row = conn.execute(sql, (scope, gid, name)).fetchone()
    return dict(row) if row else None


def _tag_resolve(
    db,
    name: str,
    *,
    guild_id: int | None,
    ambito: str = "auto",
    include_hidden: bool = False,
) -> dict | None:
    """Resuelve un tag priorizando el servidor actual antes que los tags globales en modo `auto`."""
    mode = str(ambito or "auto").strip().lower()
    allow_global = guild_allows_global_tags(db, guild_id)
    if mode in ("servidor", "guild"):
        if not guild_id:
            return None
        return _tag_get(db, "guild", int(guild_id), name, include_hidden=include_hidden)
    if mode == "global":
        if not allow_global:
            return None
        return _tag_get(db, "global", 0, name, include_hidden=include_hidden)
    if guild_id:
        local = _tag_get(db, "guild", int(guild_id), name, include_hidden=include_hidden)
        if local is not None:
            return local
    if not allow_global:
        return None
    return _tag_get(db, "global", 0, name, include_hidden=include_hidden)


def _format_raw_codeblock(content: str) -> str:
    safe = str(content or "").replace("```", "`\u200b``")
    if len(safe) > 1950:
        safe = safe[:1947] + "…"
    return f"```\n{safe}\n```"


# ---------------------------------------------------------------------------
# AFK: manejo de mensajes entrantes
# ---------------------------------------------------------------------------


async def _reply_concise(message, content: str, *, delete_after: float | None = None) -> None:
    kw: dict = {"allowed_mentions": NO_MENTIONS, "mention_author": False}
    if delete_after is not None:
        kw["delete_after"] = delete_after
    reply_fn = getattr(message, "reply", None)
    if callable(reply_fn):
        try:
            await reply_fn(content, **kw)
            return
        except discord.HTTPException:
            pass
    ch = getattr(message, "channel", None)
    send_fn = getattr(ch, "send", None)
    if callable(send_fn):
        send_kw = {"allowed_mentions": NO_MENTIONS}
        if delete_after is not None:
            send_kw["delete_after"] = delete_after
        try:
            await send_fn(content, **send_kw)
        except discord.HTTPException:
            pass


def _build_afk_nick(display_name: str) -> str:
    base = str(display_name or "")
    while base.startswith(AFK_NICK_PREFIX):
        base = base[len(AFK_NICK_PREFIX) :]
    return f"{AFK_NICK_PREFIX}{base}"[:MAX_NICK_LEN]


async def _apply_afk_nick(
    conn: sqlite3.Connection, member, guild_id: int, *, was_afk: bool
) -> None:
    if not isinstance(member, discord.Member) or guild_id <= 0:
        return
    uid = int(member.id)
    cur_nick = getattr(member, "nick", None)
    already_prefixed = isinstance(cur_nick, str) and cur_nick.startswith(AFK_NICK_PREFIX)
    if not already_prefixed:
        if not was_afk:
            conn.execute(
                "INSERT OR REPLACE INTO afk_nicks(guild_id, user_id, orig_nick) VALUES(?, ?, ?)",
                (guild_id, uid, cur_nick),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO afk_nicks(guild_id, user_id, orig_nick) VALUES(?, ?, ?)",
                (guild_id, uid, cur_nick),
            )
    base = str(getattr(member, "display_name", "") or getattr(member, "name", "") or "")
    new_nick = _build_afk_nick(base)
    if cur_nick != new_nick:
        try:
            await member.edit(nick=new_nick, reason="Null AFK activado")
        except (discord.Forbidden, discord.HTTPException):
            pass


async def _restore_afk_nick(conn: sqlite3.Connection, author, guild_id: int) -> None:
    uid = int(getattr(author, "id", 0) or 0)
    saved_row = None
    if guild_id > 0 and uid > 0:
        saved_row = conn.execute(
            "SELECT orig_nick FROM afk_nicks WHERE guild_id=? AND user_id=?",
            (guild_id, uid),
        ).fetchone()
        conn.execute(
            "DELETE FROM afk_nicks WHERE guild_id=? AND user_id=?",
            (guild_id, uid),
        )
    if not isinstance(author, discord.Member):
        return
    cur_nick = getattr(author, "nick", None)
    if not (isinstance(cur_nick, str) and cur_nick.startswith(AFK_NICK_PREFIX)):
        return
    if saved_row is not None:
        restored = saved_row["orig_nick"]
    else:
        restored = cur_nick[len(AFK_NICK_PREFIX) :]
    author_name = getattr(author, "name", None)
    if not restored or restored == author_name:
        restored = None
    try:
        await author.edit(nick=restored, reason="Null AFK finalizado")
    except (discord.Forbidden, discord.HTTPException):
        pass


async def handle_afk_message(bot, message, *, now_ts: int | None = None) -> bool:
    """Quita AFK al autor si escribe en ese servidor y avisa si menciona/responde a usuarios AFK."""
    author = getattr(message, "author", None)
    if author is None or getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return False
    uid = getattr(author, "id", None)
    if not uid:
        return False

    guild = getattr(message, "guild", None) or getattr(author, "guild", None)
    gid = int(getattr(guild, "id", 0) or 0)
    if gid <= 0:
        return False

    store = getattr(getattr(bot, "service", None), "store", None)
    if store is None:
        return False
    conn = _ensure_tables(store.db)
    now = int(time.time()) if now_ts is None else int(now_ts)
    acted = False

    # 1) Si el autor estaba AFK en este servidor, limpiarlo solo aquí y dar bienvenida breve.
    own_row = conn.execute(
        "SELECT reason, set_at FROM afk_users WHERE guild_id=? AND user_id=?",
        (gid, int(uid)),
    ).fetchone()
    if own_row is not None:
        conn.execute(
            "DELETE FROM afk_users WHERE guild_id=? AND user_id=?",
            (gid, int(uid)),
        )
        await _restore_afk_nick(conn, author, gid)
        elapsed = _format_elapsed(now - int(own_row["set_at"] or now))
        raw_who = ranking._member_display_name(author)
        if isinstance(raw_who, str) and raw_who.startswith(AFK_NICK_PREFIX):
            raw_who = raw_who[len(AFK_NICK_PREFIX) :] or raw_who
        who = ranking._clean_user_label(raw_who) or "usuario"
        await _reply_concise(
            message,
            f"Bienvenido/a de vuelta, **{who}**. Estuviste AFK **{elapsed}**.",
            delete_after=12,
        )
        acted = True
    else:
        # Limpieza automática si quedó un `[AFK] ` huérfano en este servidor
        orphan = conn.execute(
            "SELECT orig_nick FROM afk_nicks WHERE guild_id=? AND user_id=?",
            (gid, int(uid)),
        ).fetchone()
        if orphan is not None:
            await _restore_afk_nick(conn, author, gid)

    # 2) Comprobar usuarios mencionados y autor del mensaje respondido en este servidor.
    targets: dict[int, object] = {}
    for m_user in getattr(message, "mentions", None) or ():
        mid = getattr(m_user, "id", None)
        if mid and int(mid) != int(uid) and not getattr(m_user, "bot", False):
            targets[int(mid)] = m_user

    ref = getattr(message, "reference", None)
    resolved = getattr(ref, "resolved", None) if ref is not None else None
    ref_author = getattr(resolved, "author", None) if resolved is not None else None
    if ref_author is not None:
        rid = getattr(ref_author, "id", None)
        if rid and int(rid) != int(uid) and not getattr(ref_author, "bot", False):
            targets.setdefault(int(rid), ref_author)

    if targets:
        t_ids = list(targets.keys())[:10]
        placeholders = ",".join("?" for _ in t_ids)
        afk_rows = conn.execute(
            f"SELECT user_id, reason, set_at FROM afk_users WHERE guild_id=? AND user_id IN ({placeholders})",
            (gid, *t_ids),
        ).fetchall()
        if afk_rows:
            lines: list[str] = []
            for row in afk_rows[:5]:
                tid = int(row["user_id"])
                target_obj = targets.get(tid)
                clean_name = (
                    ranking._clean_user_label(ranking._member_display_name(target_obj))
                    or ranking._clean_user_label(store.display_name(tid))
                    or f"Usuario {tid}"
                )
                reason = sanitize_pings(row["reason"] or "Ausente")
                set_at = int(row["set_at"] or now)
                lines.append(f"**{clean_name}** está AFK (<t:{set_at}:R>): {reason}")
            await _reply_concise(message, "\n".join(lines))
            acted = True

    return acted


# ---------------------------------------------------------------------------
# Background tick: recordatorios + recordatorios de bump
# ---------------------------------------------------------------------------


async def _resolve_user(bot, user_id: int):
    get_u = getattr(bot, "get_user", None)
    if callable(get_u):
        u = get_u(int(user_id))
        if u is not None:
            return u
    fetch_u = getattr(bot, "fetch_user", None)
    if callable(fetch_u):
        try:
            return await fetch_u(int(user_id))
        except Exception:
            return None
    return None


def _channel_matches_guild(ch, guild_id: int) -> bool:
    gid = int(guild_id or 0)
    if ch is None:
        return False
    if gid <= 0:
        return True
    if isinstance(ch, (discord.DMChannel, discord.GroupChannel)):
        return False
    ch_guild = getattr(ch, "guild", None)
    if ch_guild is not None:
        return int(getattr(ch_guild, "id", 0) or 0) == gid
    ch_gid = getattr(ch, "guild_id", None)
    if ch_gid is not None:
        return int(ch_gid) == gid
    if isinstance(ch, (discord.abc.GuildChannel, discord.Thread)):
        return False
    return True


async def _resolve_channel(bot, guild_id: int, channel_id: int):
    cid = int(channel_id or 0)
    gid = int(guild_id or 0)
    if not cid:
        return None
    if gid > 0:
        get_g = getattr(bot, "get_guild", None)
        guild = get_g(gid) if callable(get_g) else None
        if guild is not None:
            getter = getattr(guild, "get_channel_or_thread", None) or getattr(
                guild, "get_channel", None
            )
            if callable(getter):
                ch = getter(cid)
                if ch is not None and _channel_matches_guild(ch, gid):
                    return ch
    get_c = getattr(bot, "get_channel", None)
    if callable(get_c):
        ch = get_c(cid)
        if ch is not None:
            return ch if _channel_matches_guild(ch, gid) else None
    fetch_c = getattr(bot, "fetch_channel", None)
    if callable(fetch_c):
        try:
            ch = await fetch_c(cid)
            return ch if _channel_matches_guild(ch, gid) else None
        except Exception:
            return None
    return None


async def _is_guild_member(bot, guild_id: int, user_id: int, *, channel=None) -> bool:
    """Verifica que `user_id` sigue en `guild_id` antes del fallback público en canal."""
    gid = int(guild_id or 0)
    uid = int(user_id or 0)
    if gid <= 0 or uid <= 0:
        return True
    get_g = getattr(bot, "get_guild", None)
    guild = get_g(gid) if callable(get_g) else None
    if guild is None and channel is not None:
        ch_guild = getattr(channel, "guild", None)
        if ch_guild is not None and int(getattr(ch_guild, "id", 0) or 0) == gid:
            guild = ch_guild
    if guild is None:
        return True
    get_m = getattr(guild, "get_member", None)
    if callable(get_m) and get_m(uid) is not None:
        return True
    fetch_m = getattr(guild, "fetch_member", None)
    if callable(fetch_m):
        try:
            return (await fetch_m(uid)) is not None
        except Exception:
            return False
    return False


def _command_quota_title(comando: str) -> str:
    return {
        "bump": "Recordatorio · /bump",
        "ask": "Recordatorio · /ask",
        "imagen": "Recordatorio · Imágenes (/ask · /edit)",
        "audio": "Recordatorio · Voz (notas .ogg)",
    }.get(comando, f"Recordatorio · /{comando}" if comando else "Recordatorio")


def _command_quota_label(comando: str) -> str:
    return {
        "bump": "`/bump`",
        "ask": "`/ask`",
        "imagen": "la cuota de imágenes (`/ask` / `/edit`)",
        "audio": "la cuota de voz (notas `.ogg`)",
    }.get(comando, f"`/{comando}`")


COOLDOWN_COMMAND_CHOICES: tuple[tuple[str, str], ...] = (
    ("eco daily", "eco daily — Diario global (00:00 UTC)"),
    ("eco work", "eco work — Trabajo local"),
    ("eco adventure", "eco adventure — Aventura local"),
    ("eco crime", "eco crime — Crimen local"),
    ("eco rob", "eco rob — Robo local"),
    ("eco income", "eco income — Salario por rol"),
    ("play fish", "play fish — Pesca global"),
    ("play mine", "play mine — Minería global"),
    ("pet explore", "pet explore — Exploración de mascota"),
    ("pet battle", "pet battle — Arena PvP Ranked"),
    ("pet feed", "pet feed — Alimentar mascota"),
    ("pet play", "pet play — Jugar con mascota"),
    ("pet clean", "pet clean — Limpiar mascota"),
    ("pet egg", "pet egg — Próximo huevo en incubación"),
)

_COOLDOWN_COMMAND_ALIASES: dict[str, str] = {
    "eco daily": "eco daily",
    "daily": "eco daily",
    "eco work": "eco work",
    "work": "eco work",
    "eco adventure": "eco adventure",
    "eco adv": "eco adventure",
    "adventure": "eco adventure",
    "adv": "eco adventure",
    "eco crime": "eco crime",
    "crime": "eco crime",
    "eco rob": "eco rob",
    "rob": "eco rob",
    "eco income": "eco income",
    "income": "eco income",
    "play fish": "play fish",
    "fish": "play fish",
    "play mine": "play mine",
    "mine": "play mine",
    "minar": "play mine",
    "mineria": "play mine",
    "pet explore": "pet explore",
    "explore": "pet explore",
    "pet battle": "pet battle",
    "battle": "pet battle",
    "fight": "pet battle",
    "pvp": "pet battle",
    "pet feed": "pet feed",
    "feed": "pet feed",
    "pet play": "pet play",
    "pet clean": "pet clean",
    "clean": "pet clean",
    "pet egg": "pet egg",
    "pet eggs": "pet egg",
    "egg": "pet egg",
    "huevo": "pet egg",
    "huevos": "pet egg",
    "pet dex": "pet dex",
    "petdex": "pet dex",
    "pet hatch": "pet dex",
    "hatch": "pet dex",
}

_GUILD_LOCAL_COOLDOWN_COMMANDS = frozenset(
    {"eco work", "eco adventure", "eco crime", "eco rob", "eco income"}
)

_SUPPORTED_COOLDOWN_COMMANDS = frozenset(_COOLDOWN_COMMAND_ALIASES.values())

_KNOWN_GROUP_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "eco": frozenset(
        {
            "daily",
            "work",
            "adventure",
            "crime",
            "rob",
            "income",
            "balance",
            "deposit",
            "withdraw",
            "quest",
            "setup",
            "admin",
        }
    ),
    "play": frozenset({"fish", "mine", "dice", "slots", "blackjack", "roulette"}),
    "pet": frozenset(
        {
            "panel",
            "dex",
            "train",
            "untrain",
            "explore",
            "battle",
            "estilo",
            "feed",
            "play",
            "clean",
            "egg",
        }
    ),
    "shop": frozenset({"global", "server", "buy", "use", "inv", "admin"}),
    "xp": frozenset({"perfil", "top", "roles", "estilo"}),
    "bump": frozenset({"setup", "ver", "estado", "reset", "ranking", "panel", "roles"}),
    "tag": frozenset(
        {"ver", "crear", "editar", "borrar", "raw", "listar", "info", "mod", "globales"}
    ),
    "reminder": frozenset({"crear", "comando", "listar", "borrar"}),
}

_BACKTICK_SLASH_CMD_RE = re.compile(r"`/([a-z0-9_-]+)(?:\s+([a-z0-9_-]+))?`")
_BRACKET_SLASH_CMD_RE = re.compile(r"\[/([a-z0-9_-]+)(?:\s+([a-z0-9_-]+))?\]")
_BARE_SLASH_CMD_RE = re.compile(
    r"(^|[\s(])/([a-z0-9_-]+)(?:\s+([a-z0-9_-]+))?(?=$|[\s.,;:!?)])"
)


def _lookup_command_id(command_ids: dict[str, int] | None, root: str) -> int:
    if not command_ids or not callable(getattr(command_ids, "get", None)):
        return 0
    raw = command_ids.get(str(root or "").strip().lower())
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.isdigit() and int(raw) > 0:
        return int(raw)
    return 0


def _format_reminder_clickable_commands(
    text: str,
    command_ids: dict[str, int] | None,
) -> str:
    """Convierte `/cmd` o `/grupo sub` conocidos en menciones clicables `</cmd:id>` si hay IDs."""
    if not text or not command_ids or not callable(getattr(command_ids, "get", None)):
        return text

    def _repl_backtick(m: re.Match[str]) -> str:
        root = m.group(1).lower()
        sub = m.group(2).lower() if m.group(2) else None
        cid = _lookup_command_id(command_ids, root)
        if cid <= 0:
            return m.group(0)
        full = f"{root} {sub}" if sub else root
        return f"</{full}:{cid}>"

    def _repl_bracket(m: re.Match[str]) -> str:
        root = m.group(1).lower()
        sub = m.group(2).lower() if m.group(2) else None
        cid = _lookup_command_id(command_ids, root)
        if cid <= 0:
            return m.group(0)
        full = f"{root} {sub}" if sub else root
        return f"[</{full}:{cid}>]"

    def _repl_bare(m: re.Match[str]) -> str:
        lead = m.group(1)
        root = m.group(2).lower()
        sub_raw = m.group(3)
        sub = sub_raw.lower() if sub_raw else None
        cid = _lookup_command_id(command_ids, root)
        if cid <= 0:
            return m.group(0)
        known_subs = _KNOWN_GROUP_SUBCOMMANDS.get(root)
        if sub and known_subs and sub in known_subs:
            return f"{lead}</{root} {sub}:{cid}>"
        if known_subs:
            # Un grupo sin subcomando válido no es clicable como comando hoja en Discord
            return m.group(0)
        tail = f" {sub_raw}" if sub_raw else ""
        return f"{lead}</{root}:{cid}>{tail}"

    out = _BACKTICK_SLASH_CMD_RE.sub(_repl_backtick, text)
    out = _BRACKET_SLASH_CMD_RE.sub(_repl_bracket, out)
    out = _BARE_SLASH_CMD_RE.sub(_repl_bare, out)
    return out


def normalize_cooldown_command(command_key: str | None) -> str:
    """Normaliza un nombre de comando (quitando `/` o `.` inicial y resolviendo alias RPG/Eco)."""
    cleaned = " ".join(str(command_key or "").strip().lstrip("/.").split())[:64]
    if not cleaned:
        return ""
    folded = _strip_accents(cleaned).lower()
    return _COOLDOWN_COMMAND_ALIASES.get(folded, cleaned.lower() if folded in _COOLDOWN_COMMAND_ALIASES else cleaned)


def autocomplete_cooldown_commands(current: str) -> list[app_commands.Choice[str]]:
    """Devuelve opciones de autocompletado en español para `/reminder crear comando:...`."""
    q_norm = _strip_accents(" ".join(str(current or "").strip().lstrip("/.").split())).lower()
    tokens = [t for t in q_norm.split() if t]
    out: list[app_commands.Choice[str]] = []
    for key, label in COOLDOWN_COMMAND_CHOICES:
        haystack = _strip_accents(f"{key} {label}").lower()
        if not tokens or all(tok in haystack for tok in tokens):
            out.append(app_commands.Choice(name=label[:100], value=key))
            if len(out) >= 25:
                break
    return out


def resolve_command_cooldown_seconds(
    rpg,
    user_id: int,
    guild_id: int | None,
    command_key: str,
    now: int | float | None = None,
) -> tuple[str, int | None]:
    """Consulta el enfriamiento restante en segundos en `RpgRuntime` para un comando soportado.

    Devuelve `(canonical_cmd, remaining_seconds)`:
    - `remaining_seconds > 0`: segundos exactos restantes para volver a estar listo.
    - `remaining_seconds == 0`: comando reconocido y ya disponible ahora mismo.
    - `remaining_seconds is None`: comando personalizado/desconocido, falta `rpg`, o falta `guild_id`.
    """
    canonical = normalize_cooldown_command(command_key)
    if not canonical or canonical not in _SUPPORTED_COOLDOWN_COMMANDS:
        return canonical, None
    if rpg is None:
        return canonical, None

    storage = getattr(rpg, "storage", rpg)
    conn = getattr(storage, "conn", None)
    if conn is None:
        return canonical, None

    uid = int(user_id)
    gid = int(guild_id or 0)
    ts = int(now if now is not None else time.time())

    if canonical in _GUILD_LOCAL_COOLDOWN_COMMANDS and gid <= 0:
        return canonical, None

    @contextlib_nullsafe(getattr(storage, "_lock", None))
    def _query() -> int:
        if canonical == "eco daily":
            row = conn.execute(
                "SELECT last_daily_at FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            last_daily = int(row["last_daily_at"] or 0) if row is not None else 0
            if last_daily > 0:
                today_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                last_str = datetime.fromtimestamp(last_daily, tz=timezone.utc).strftime("%Y-%m-%d")
                if last_str == today_str:
                    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                    nxt = (dt + timedelta(days=1)).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    return max(1, int((nxt - dt).total_seconds()))
            return 0

        if canonical in ("eco work", "eco adventure", "eco crime", "eco rob"):
            col_map = {
                "eco work": ("last_work_at", "work_cd", 1800),
                "eco adventure": ("last_adv_at", "adv_cd", 3600),
                "eco crime": ("last_crime_at", "crime_cd", 3600),
                "eco rob": ("last_rob_at", "rob_cd", 5400),
            }
            last_col, cd_col, default_cd = col_map[canonical]
            u_row = conn.execute(
                f"SELECT {last_col} FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            if u_row is None:
                return 0
            last_at = int(u_row[last_col] or 0)
            if last_at <= 0:
                return 0
            s_row = conn.execute(
                f"SELECT {cd_col} FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            cd = (
                int(s_row[cd_col])
                if s_row is not None and s_row[cd_col] is not None
                else default_cd
            )
            return max(0, (last_at + cd) - ts)

        if canonical == "eco income":
            scope_key = f"guild:{gid}"
            cd_rows = conn.execute(
                "SELECT ready_at FROM cooldowns "
                "WHERE scope_key = ? AND user_id = ? AND action LIKE 'role_income:%'",
                (scope_key, uid),
            ).fetchall()
            if cd_rows:
                future = [int(r["ready_at"]) - ts for r in cd_rows if int(r["ready_at"]) > ts]
                return min(future) if future else 0
            u_row = conn.execute(
                "SELECT last_income_at FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            last_inc = int(u_row["last_income_at"] or 0) if u_row is not None else 0
            if last_inc <= 0:
                return 0
            inc_row = conn.execute(
                "SELECT MIN(cooldown_sec) AS min_cd FROM guild_role_incomes WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            cd = (
                int(inc_row["min_cd"])
                if inc_row is not None and inc_row["min_cd"] is not None
                else 86400
            )
            return max(0, (last_inc + cd) - ts)

        if canonical == "play fish":
            return int(storage.get_cooldown_remaining("global", uid, "fish_cast", now=ts))

        if canonical == "play mine":
            return int(storage.get_cooldown_remaining("global", uid, "mine_dig", now=ts))

        if canonical == "pet battle":
            return int(storage.get_cooldown_remaining("global", uid, "pvp_ranked", now=ts))

        if canonical in ("pet feed", "pet play", "pet clean"):
            act = canonical.split()[1]
            u_row = conn.execute(
                "SELECT active_pet_id FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            active_pet_id = (
                int(u_row["active_pet_id"])
                if u_row is not None and u_row["active_pet_id"] is not None
                else None
            )
            if active_pet_id is not None:
                rem = int(
                    storage.get_cooldown_remaining(
                        "global", uid, f"pet_{act}:{active_pet_id}", now=ts
                    )
                )
                if rem <= 0:
                    rem = max(
                        int(storage.get_cooldown_remaining("global", uid, f"pet_{act}", now=ts)),
                        int(
                            storage.get_cooldown_remaining(
                                "global", uid, f"pet_care:{act}", now=ts
                            )
                        ),
                        int(
                            storage.get_cooldown_remaining(
                                "global", uid, f"pet_care:{act}:{active_pet_id}", now=ts
                            )
                        ),
                    )
                return max(0, rem)

            row = conn.execute(
                "SELECT MIN(ready_at) AS min_ready FROM cooldowns "
                "WHERE scope_key = 'global' AND user_id = ? "
                "AND (action = ? OR action = ? OR action LIKE ? OR action LIKE ?) "
                "AND ready_at > ?",
                (uid, f"pet_{act}", f"pet_care:{act}", f"pet_{act}:%", f"pet_care:{act}:%", ts),
            ).fetchone()
            if row is not None and row["min_ready"] is not None:
                return max(0, int(row["min_ready"]) - ts)
            return 0

        if canonical == "pet explore":
            row = conn.execute(
                "SELECT MIN(ends_at) AS min_ends FROM pet_explorations "
                "WHERE user_id = ? AND claimed = 0",
                (uid,),
            ).fetchone()
            active_rem = 0
            if row is not None and row["min_ends"] is not None:
                active_rem = max(0, int(row["min_ends"]) - ts)
            if active_rem > 0:
                return active_rem
            return int(storage.get_cooldown_remaining("global", uid, "pet_explore", now=ts))

        if canonical in ("pet egg", "pet dex"):
            row = conn.execute(
                "SELECT MIN(hatch_at) AS min_hatch FROM pet_eggs "
                "WHERE user_id = ? AND hatched = 0",
                (uid,),
            ).fetchone()
            if row is None or row["min_hatch"] is None:
                return 0
            return max(0, int(row["min_hatch"]) - ts)

        return 0

    return canonical, max(0, int(_query()))


def contextlib_nullsafe(lock):
    """Decorador ligero para ejecutar una lectura bajo `lock` si existe."""

    def _deco(fn):
        if lock is None:
            return fn

        def _wrapped():
            with lock:
                return fn()

        return _wrapped

    return _deco


async def community_background_tick(bot, *, now_ts: int | None = None) -> dict[str, int]:
    """Dispara recordatorios vencidos y avisos de bump vencidos (idempotente)."""
    store = getattr(getattr(bot, "service", None), "store", None)
    if store is None:
        return {"reminders_fired": 0, "bump_reminds_fired": 0}
    conn = _ensure_tables(store.db)
    now = int(time.time()) if now_ts is None else int(now_ts)
    reminders_fired = 0
    bump_reminds_fired = 0

    # 1) Recordatorios personales / de comandos vencidos.
    due_reminders = conn.execute(
        "SELECT * FROM reminders WHERE fired=0 AND fire_at<=? ORDER BY fire_at ASC, id ASC LIMIT 50",
        (now,),
    ).fetchall()
    for row in due_reminders:
        rem = dict(row)
        rem_id = int(rem["id"])
        # Marca fired=1 ANTES de enviar para garantizar idempotencia.
        cur = conn.execute("UPDATE reminders SET fired=1 WHERE id=? AND fired=0", (rem_id,))
        if cur.rowcount != 1:
            continue

        uid = int(rem["user_id"])
        gid = int(rem.get("guild_id") or 0)
        cid = int(rem.get("channel_id") or 0)
        cmd = str(rem.get("command_name") or "").strip()
        title = _command_quota_title(cmd) if rem.get("kind") == "command" and cmd else "Recordatorio"
        body = _format_reminder_clickable_commands(
            sanitize_pings(rem.get("text") or ""),
            getattr(bot, "command_ids", None),
        )
        created_at = int(rem.get("created_at") or now)
        desc = f"{body}\n\nProgramado <t:{created_at}:R>."
        embed = card(title, desc, color=ACCENT, footer=f"Recordatorio #{rem_id}")

        sent = False
        user = await _resolve_user(bot, uid)
        if user is not None and callable(getattr(user, "send", None)):
            try:
                await user.send(embed=embed, allowed_mentions=NO_MENTIONS)
                sent = True
            except (discord.Forbidden, discord.HTTPException):
                sent = False
            except Exception:
                log.warning("reminder_dm_failed id=%s uid=%s", rem_id, uid, exc_info=True)
                sent = False

        if not sent and cid:
            ch = await _resolve_channel(bot, gid, cid)
            if ch is not None and callable(getattr(ch, "send", None)):
                if gid <= 0 or await _is_guild_member(bot, gid, uid, channel=ch):
                    try:
                        await ch.send(
                            content=f"<@{uid}>",
                            embed=embed,
                            allowed_mentions=discord.AllowedMentions(
                                users=True, roles=False, everyone=False
                            ),
                        )
                        sent = True
                    except Exception:
                        log.warning(
                            "reminder_channel_fallback_failed id=%s ch=%s", rem_id, cid, exc_info=True
                        )
        if sent:
            reminders_fired += 1

    # 2) Recordatorios automáticos de bump por servidor.
    due_bumps = conn.execute(
        "SELECT * FROM bump_configs "
        "WHERE enabled=1 AND remind_enabled=1 AND remind_sent=0 "
        "AND last_bump_at > 0 AND (last_bump_at + cooldown_minutes * 60) <= ?",
        (now,),
    ).fetchall()
    for row in due_bumps:
        cfg = dict(row)
        gid = int(cfg["guild_id"])
        # Marca remind_sent=1 ANTES de enviar para evitar duplicados.
        cur = conn.execute(
            "UPDATE bump_configs SET remind_sent=1, updated_at=? WHERE guild_id=? AND remind_sent=0",
            (now, gid),
        )
        if cur.rowcount != 1:
            continue

        cid = int(cfg.get("channel_id") or 0) or int(cfg.get("last_bump_channel_id") or 0)
        ch = await _resolve_channel(bot, gid, cid)
        if ch is None or not callable(getattr(ch, "send", None)):
            continue

        cooldown = int(cfg.get("cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)
        last_uid = int(cfg.get("last_bumper_id") or 0)
        last_bit = f"\nÚltimo bump: <@{last_uid}> (<t:{int(cfg['last_bump_at'])}:R>)" if last_uid else ""
        embed = card(
            "¡Hora de hacer bump!",
            f"El enfriamiento de **{cooldown} min** ha terminado. Ya puedes usar `/bump`.{last_bit}",
            color=ACCENT,
            footer="Recordatorio de bump",
        )
        role_id = int(cfg.get("remind_role_id") or 0)
        try:
            if role_id:
                await ch.send(
                    content=f"<@&{role_id}>",
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(
                        roles=True, users=False, everyone=False
                    ),
                )
            else:
                await ch.send(embed=embed, allowed_mentions=NO_MENTIONS)
            bump_reminds_fired += 1
        except Exception:
            log.warning("bump_remind_send_failed guild=%s ch=%s", gid, cid, exc_info=True)

    return {
        "reminders_fired": reminders_fired,
        "bump_reminds_fired": bump_reminds_fired,
    }


# ---------------------------------------------------------------------------
# Cálculo de disponibilidad de comandos (/reminder comando)
# ---------------------------------------------------------------------------


_BUMP_RANKING_TIER_MSG = (
    "El **sistema de ranking de bumps en vivo** requiere rango **`[BASIC]`** (personal) o **`[PRO]`** (servidor) "
    "(o superior: `[PREMIUM]` / `[MAX]` / `[ULTRA]`).\n"
    "Puedes conseguirlo en el servidor oficial de soporte: https://discord.gg/5ba26EBpCN"
)


def _service_has_bump_tier(service, uid: int, guild_id: int | None) -> bool:
    if hasattr(service, "is_paid"):
        return bool(service.is_paid(uid, guild_id=guild_id))
    return bool(service.is_premium(uid))


class _TieredBumpRankingCustomizerView(ranking.BumpRankingCustomizerView):
    """Subclase de `BumpRankingCustomizerView` que exige rango `[BASIC]`/`[PRO]`+ en cada botón."""

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if not await super()._guard(interaction):
            return False
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        if _service_has_bump_tier(self.service, uid, self.guild_id):
            return True
        await interaction.response.send_message(
            _BUMP_RANKING_TIER_MSG,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False


def make_tiered_bump_customizer_view(
    service,
    guild,
    *,
    kind: str = "weekly",
    icons=None,
    timeout: float = 600,
) -> ranking.BumpRankingCustomizerView:
    return _TieredBumpRankingCustomizerView(
        service, guild, kind=kind, icons=icons, timeout=timeout
    )


def _next_command_ready(
    service,
    uid: int,
    guild_id: int | None,
    comando: str,
    *,
    now_ts: int | None = None,
) -> tuple[int | None, str]:
    """Calcula `(next_available_ts | None, status_note)` para `bump|ask|imagen|audio`."""
    now = int(time.time()) if now_ts is None else int(now_ts)
    store = service.store
    cfg = service.config
    is_beta = bool(cfg.is_beta(uid)) if callable(getattr(cfg, "is_beta", None)) else True
    if callable(getattr(service, "effective_tier", None)):
        eff_tier, _ = service.effective_tier(uid, guild_id=guild_id)
    else:
        is_prem = bool(
            (callable(getattr(service, "is_premium", None)) and service.is_premium(uid))
            or cfg.is_premium(uid)
        )
        eff_tier = "premium" if is_prem else "freemium"
    quota_tier = eff_tier if is_beta else "freemium"

    if comando == "bump":
        if not guild_id:
            return None, "Solo disponible dentro de un servidor."
        bcfg = _bump_config_get(store.db, int(guild_id))
        if bcfg and int(bcfg.get("last_bump_at") or 0) > 0:
            cd = max(1, int(bcfg.get("cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES))
            nxt = int(bcfg["last_bump_at"]) + cd * 60
            if nxt > now:
                return nxt, f"Próximo bump disponible <t:{nxt}:R>."
        return None, "`/bump` ya está disponible ahora mismo."

    if comando == "ask":
        quota, hours = cfg.quota_for(guild_id, tier=quota_tier)
        prof = None
        if callable(getattr(service, "selected", None)) and getattr(service, "catalog", None):
            try:
                try:
                    model, _ = service.selected(uid, guild_id=guild_id)
                except TypeError:
                    model, _ = service.selected(uid)
                m_quota, m_hours = cfg.quota_for(
                    guild_id,
                    free=bool(getattr(model, "zero_cost", False)),
                    uncensored=bool(getattr(model, "uncensored", False)),
                    tier=quota_tier,
                )
                prof = store.profile(
                    uid,
                    now=now,
                    quota=m_quota,
                    hours=m_hours,
                    models=service.catalog.group(model),
                )
            except Exception:
                prof = None
        if prof is None:
            prof = store.profile(uid, now=now, quota=quota, hours=hours)

        reset_at = prof.get("reset_at")
        if not reset_at and prof.get("token_limit") and int(prof.get("token_left") or 0) <= 0:
            reset_at = prof.get("token_reset_at")
        if not reset_at:
            base = store.profile(uid, now=now, quota=quota, hours=hours)
            reset_at = base.get("reset_at")
            if not reset_at and base.get("token_limit") and int(base.get("token_left") or 0) <= 0:
                reset_at = base.get("token_reset_at")
        if reset_at and int(reset_at) > now:
            return int(reset_at), f"Tu cuota de `/ask` se libera <t:{int(reset_at)}:R>."
        return None, f"`/ask` ya está disponible (**{prof['remaining']}/{prof['quota']}** mensajes libres)."

    if comando == "imagen":
        iq = cfg.image_quota_for(tier=quota_tier)
        p_img = store.image_profile(uid, quota=iq, hours=cfg.quota_hours, now=now)
        reset_at = p_img.get("reset_at")
        if reset_at and int(reset_at) > now:
            return (
                int(reset_at),
                f"Tu cuota de imágenes (`/ask` / `/edit`) se libera <t:{int(reset_at)}:R>.",
            )
        return (
            None,
            f"Tu cuota de imágenes (`/ask` / `/edit`) ya está disponible (**{p_img['remaining']}/{p_img['quota']}** libres).",
        )

    if comando == "audio":
        aq = cfg.audio_quota_for(tier=quota_tier)
        p_aud = store.audio_profile(uid, quota=aq, hours=cfg.quota_hours, now=now)
        reset_at = p_aud.get("reset_at")
        if reset_at and int(reset_at) > now:
            return (
                int(reset_at),
                f"Tu cuota de voz (notas `.ogg`) se libera <t:{int(reset_at)}:R>.",
            )
        return (
            None,
            f"Tu cuota de voz (notas `.ogg`) ya está disponible (**{p_aud['remaining']}/{p_aud['quota']}** libres).",
        )

    return None, "Comando no reconocido."


class TagScopeSwitchView(discord.ui.View):
    """Permite alternar en 1 clic entre la versión de Servidor y la Global cuando un tag existe en ambos."""

    def __init__(
        self,
        *,
        service,
        guild_id: int,
        tag_name: str,
        current_scope: str,
        invoker_id: int,
    ):
        super().__init__(timeout=180)
        self.service = service
        self.guild_id = int(guild_id)
        self.tag_name = tag_name
        self.current_scope = current_scope  # "guild" o "global"
        self.invoker_id = int(invoker_id)
        self._counted_scopes: set[str] = {current_scope}
        self._sync_label()

    def _other_scope(self) -> str:
        return "global" if self.current_scope == "guild" else "guild"

    def _sync_label(self) -> None:
        other = self._other_scope()
        target_lbl = "Global" if other == "global" else "Servidor"
        self.switch_btn.label = f"Ver versión {target_lbl} ({self.tag_name})"[:80]

    @discord.ui.button(label="Ver otra versión", style=discord.ButtonStyle.secondary)
    async def switch_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        store = self.service.store
        other = self._other_scope()
        if other == "global" and not guild_allows_global_tags(store.db, self.guild_id):
            await interaction.response.send_message(
                "Los tags globales están desactivados en este servidor por el dueño.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        gid = 0 if other == "global" else self.guild_id
        row = _tag_get(store.db, other, gid, self.tag_name)
        if row is None:
            await interaction.response.send_message(
                f"La versión **{_scope_label(other)}** de `{self.tag_name}` ya no está disponible.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        files = _load_tag_discord_files(self.service.config, row)
        raw_text = sanitize_pings(row["content"])[:2000] if str(row["content"] or "").strip() else None

        # Si pulsa otra persona distinta a quien invocó el comando, se lo mostramos en efímero sin pisar el chat
        if int(interaction.user.id) != self.invoker_id:
            ep_kw: dict = {"ephemeral": True, "allowed_mentions": NO_MENTIONS}
            if files:
                ep_kw["files"] = files
            if raw_text:
                await interaction.response.send_message(raw_text, **ep_kw)
            elif files:
                await interaction.response.send_message(**ep_kw)
            else:
                await interaction.response.send_message("(Tag vacío)", **ep_kw)
            return

        if other not in self._counted_scopes:
            store.db.execute("UPDATE tags SET uses = uses + 1 WHERE id=?", (int(row["id"]),))
            self._counted_scopes.add(other)
        self.current_scope = other
        self._sync_label()
        await interaction.response.edit_message(
            content=raw_text or "",
            attachments=files,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


def _query_tag_list_rows(
    conn: sqlite3.Connection,
    *,
    mode: str,
    guild_id: int | None,
    user_id: int,
    query: str = "",
) -> tuple[list[dict], set[str]]:
    """Devuelve `(filas, nombres_en_ambos)` para `/tag listar` según `mode` (`todos`, `servidor`, `global`, `mios`)."""
    gid = int(guild_id or 0)
    allow_global = guild_allows_global_tags(conn, gid)
    q = str(query or "").strip().lower()
    like = f"%{q}%"

    both_names: set[str] = set()
    if gid > 0 and allow_global:
        dup_rows = conn.execute(
            """
            SELECT l.name FROM tags l
            JOIN tags g ON g.scope='global' AND g.guild_id=0 AND g.hidden=0 AND g.name = l.name
            WHERE l.scope='guild' AND l.guild_id=? AND l.hidden=0
            """,
            (gid,),
        ).fetchall()
        both_names = {str(r["name"]) for r in dup_rows}

    if mode == "global" and not allow_global:
        return [], both_names

    if mode == "mios":
        params: list = [int(user_id)]
        if gid > 0 and allow_global:
            scope_clause = f"((scope='guild' AND guild_id={gid}) OR (scope='global' AND guild_id=0))"
        elif gid > 0:
            scope_clause = f"(scope='guild' AND guild_id={gid})"
        else:
            scope_clause = "(scope='global' AND guild_id=0)"
        sql = f"SELECT * FROM tags WHERE author_id=? AND hidden=0 AND {scope_clause}"
        if q:
            sql += " AND (name LIKE ? OR content LIKE ?)"
            params.extend([like, like])
        sql += " ORDER BY CASE WHEN scope='guild' THEN 0 ELSE 1 END, uses DESC, name ASC LIMIT 120"
        return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()], both_names

    if mode == "todos" and gid > 0:
        params_all: list = [gid]
        if allow_global:
            sql_all = (
                "SELECT * FROM tags WHERE hidden=0 "
                "AND ((scope='guild' AND guild_id=?) OR (scope='global' AND guild_id=0))"
            )
        else:
            sql_all = "SELECT * FROM tags WHERE hidden=0 AND scope='guild' AND guild_id=?"
        if q:
            sql_all += " AND (name LIKE ? OR content LIKE ?)"
            params_all.extend([like, like])
        sql_all += " ORDER BY CASE WHEN scope='guild' THEN 0 ELSE 1 END, uses DESC, name ASC LIMIT 120"
        return [dict(r) for r in conn.execute(sql_all, tuple(params_all)).fetchall()], both_names

    db_sc = "global" if (mode == "global" or gid <= 0) else "guild"
    eff_gid = 0 if db_sc == "global" else gid
    if q:
        rows = conn.execute(
            "SELECT * FROM tags WHERE scope=? AND guild_id=? AND hidden=0 "
            "AND (name LIKE ? OR content LIKE ?) ORDER BY uses DESC, name ASC LIMIT 120",
            (db_sc, eff_gid, like, like),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM tags WHERE scope=? AND guild_id=? AND hidden=0 "
            "ORDER BY uses DESC, name ASC LIMIT 120",
            (db_sc, eff_gid),
        ).fetchall()
    return [dict(r) for r in rows], both_names


def _render_tag_list_embed(
    conn: sqlite3.Connection,
    *,
    mode: str,
    guild_id: int | None,
    user_id: int,
    query: str = "",
    page: int = 0,
    per_page: int = 15,
) -> tuple[discord.Embed, int, int]:
    allow_global = guild_allows_global_tags(conn, guild_id)
    eff_mode = mode
    if eff_mode in ("todos", "servidor") and not guild_id:
        eff_mode = "global"
    rows, both_names = _query_tag_list_rows(
        conn, mode=eff_mode, guild_id=guild_id, user_id=user_id, query=query
    )
    title_map = {
        "todos": "Tags · Servidor y Globales" if allow_global else "Tags · Servidor",
        "servidor": "Tags · Servidor",
        "global": "Tags · Global",
        "mios": "Tags · Mis tags",
    }
    title = title_map.get(eff_mode, "Tags")
    q = str(query or "").strip().lower()

    if eff_mode == "global" and not allow_global:
        return (
            card(
                title,
                "Los tags globales están **desactivados** en este servidor por el dueño.\n"
                "Usa `tipo:servidor` o consúltalos por mensaje privado (DM).",
                color=ACCENT,
            ),
            0,
            1,
        )

    if not rows:
        if q:
            empty_msg = f"No hay tags que coincidan con `{q}`."
        elif eff_mode == "mios":
            empty_msg = "Aún no has creado ningún tag. Crea uno con `/tag crear`."
        elif eff_mode == "todos":
            empty_msg = "Aún no hay tags creados. Usa `/tag crear` para añadir el primero."
        else:
            db_sc = _db_scope(eff_mode)
            empty_msg = f"Aún no hay tags en ámbito **{_scope_label(db_sc)}**."
        return card(title, empty_msg, color=ACCENT), 0, 1

    total = len(rows)
    total_pages = max(1, (total + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    chunk = rows[cur_page * per_page : (cur_page + 1) * per_page]

    show_scope_badge = eff_mode in ("todos", "mios")
    lines: list[str] = []
    for r in chunk:
        uses = int(r.get("uses") or 0)
        uses_lbl = "uso" if uses == 1 else "usos"
        badges: list[str] = []
        if show_scope_badge:
            badges.append("Global" if r["scope"] == "global" else "Servidor")
        if _tag_has_media(r):
            badges.append("media")
        if r["name"] in both_names:
            badges.append("en ambos")
        badge_str = f" `[{ ' · '.join(badges) }]`" if badges else ""
        lines.append(f"• `{r['name']}`{badge_str} · **{uses:,}** {uses_lbl}")

    footer_bits = [f"Página {cur_page + 1}/{total_pages} ({total} tags)"]
    if not allow_global and guild_id:
        footer_bits.append("tags globales desactivados aquí")
    if eff_mode == "mios" and allow_global:
        g_used = int(
            conn.execute(
                "SELECT COUNT(*) FROM tags WHERE scope='global' AND guild_id=0 AND author_id=?",
                (int(user_id),),
            ).fetchone()[0]
            or 0
        )
        footer_bits.append(f"cuota global: {g_used}/{MAX_GLOBAL_TAGS_PER_USER}")
    if q:
        footer_bits.append(f"filtro: {q}")
    if both_names:
        footer_bits.append("usa tipo:global o tipo:servidor para desambiguar")
    embed = card(title, "\n".join(lines), color=ACCENT, footer=" · ".join(footer_bits))
    return embed, cur_page, total_pages


class TagListView(discord.ui.View):
    """Navegador interactivo de `/tag listar` con filtro `Todos / Servidor / Global / Mis tags` y páginas."""

    def __init__(
        self,
        *,
        service,
        guild_id: int | None,
        invoker_id: int,
        mode: str,
        query: str = "",
        page: int = 0,
        total_pages: int = 1,
    ):
        super().__init__(timeout=180)
        self.service = service
        self.guild_id = guild_id
        self.invoker_id = int(invoker_id)
        self.allow_global = guild_allows_global_tags(service.store.db, guild_id)
        self.mode = mode if (guild_id or mode not in ("todos", "servidor")) else "global"
        self.query = query
        self.page = page
        self.total_pages = total_pages
        if not guild_id:
            self.remove_item(self.all_btn)
            self.remove_item(self.srv_btn)
        elif not self.allow_global:
            self.remove_item(self.glob_btn)
            if self.mode == "global":
                self.mode = "servidor"
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        for m_name, btn in (
            ("todos", self.all_btn),
            ("servidor", self.srv_btn),
            ("global", self.glob_btn),
            ("mios", self.mine_btn),
        ):
            btn.style = (
                discord.ButtonStyle.primary
                if self.mode == m_name
                else discord.ButtonStyle.secondary
            )
        self.prev_btn.disabled = self.page <= 0
        self.next_btn.disabled = self.page >= max(0, self.total_pages - 1)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        conn = _ensure_tables(self.service.store.db)
        embed, self.page, self.total_pages = _render_tag_list_embed(
            conn,
            mode=self.mode,
            guild_id=self.guild_id,
            user_id=interaction.user.id,
            query=self.query,
            page=self.page,
        )
        self._sync_buttons()
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    async def _set_mode(self, interaction: discord.Interaction, new_mode: str) -> None:
        if int(interaction.user.id) != self.invoker_id and new_mode != "mios":
            conn = _ensure_tables(self.service.store.db)
            embed, _, _ = _render_tag_list_embed(
                conn,
                mode=new_mode,
                guild_id=self.guild_id,
                user_id=interaction.user.id,
                query=self.query,
                page=0,
            )
            await interaction.response.send_message(
                embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        if int(interaction.user.id) != self.invoker_id and new_mode == "mios":
            conn = _ensure_tables(self.service.store.db)
            embed, _, _ = _render_tag_list_embed(
                conn,
                mode="mios",
                guild_id=self.guild_id,
                user_id=interaction.user.id,
                query=self.query,
                page=0,
            )
            await interaction.response.send_message(
                embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        self.mode = new_mode
        self.page = 0
        await self._refresh(interaction)

    @discord.ui.button(label="Todos", style=discord.ButtonStyle.secondary, row=0)
    async def all_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._set_mode(interaction, "todos")

    @discord.ui.button(label="Servidor", style=discord.ButtonStyle.secondary, row=0)
    async def srv_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._set_mode(interaction, "servidor")

    @discord.ui.button(label="Global", style=discord.ButtonStyle.secondary, row=0)
    async def glob_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._set_mode(interaction, "global")

    @discord.ui.button(label="Mis tags", style=discord.ButtonStyle.secondary, row=0)
    async def mine_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._set_mode(interaction, "mios")

    @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary, row=1)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if int(interaction.user.id) != self.invoker_id:
            await interaction.response.defer()
            return
        self.page = max(0, self.page - 1)
        await self._refresh(interaction)

    @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.secondary, row=1)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if int(interaction.user.id) != self.invoker_id:
            await interaction.response.defer()
            return
        self.page = min(max(0, self.total_pages - 1), self.page + 1)
        await self._refresh(interaction)


def _autocomplete_tag_choices(
    conn: sqlite3.Connection,
    interaction: discord.Interaction,
    current: str,
    *,
    editable_only: bool = False,
    service=None,
) -> list[app_commands.Choice[str]]:
    q = str(current or "").strip().lower()
    ns = getattr(interaction, "namespace", None)
    sel_tipo = str(
        getattr(ns, "tipo", None) or getattr(ns, "ambito", None) or "auto"
    ).strip().lower()
    gid = int(getattr(interaction, "guild_id", 0) or 0)
    uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
    allow_global = guild_allows_global_tags(conn, gid)

    want_guild = gid > 0 and sel_tipo in ("auto", "todos", "servidor", "guild", "")
    want_global = allow_global and (sel_tipo in ("auto", "todos", "global", "") or (gid <= 0))

    clauses: list[str] = []
    params: list = []
    if want_guild:
        clauses.append("(scope='guild' AND guild_id=?)")
        params.append(gid)
    if want_global:
        clauses.append("(scope='global' AND guild_id=0)")
    if not clauses:
        return []

    sql = f"SELECT * FROM tags WHERE hidden=0 AND ({' OR '.join(clauses)})"
    if editable_only and service is not None:
        is_bot_adm = _is_bot_admin(uid, service)
        is_srv_adm = bool(gid > 0) and _is_server_admin(interaction, service)
        if not is_bot_adm:
            if is_srv_adm and gid > 0:
                sql += " AND (scope='guild' OR author_id=?)"
                params.append(uid)
            else:
                sql += " AND author_id=?"
                params.append(uid)
    if q:
        sql += " AND name LIKE ?"
        params.append(f"%{q}%")
    sql += " ORDER BY CASE WHEN scope='guild' THEN 0 ELSE 1 END, uses DESC, name ASC LIMIT 25"
    rows = conn.execute(sql, tuple(params)).fetchall()

    out: list[app_commands.Choice[str]] = []
    seen_labels: set[str] = set()
    for r in rows:
        sc_lbl = "Global" if r["scope"] == "global" else "Servidor"
        uses = int(r["uses"] or 0)
        media_bit = " · media" if _tag_has_media(r) else ""
        label = f"{r['name']} [{sc_lbl} · {uses} usos{media_bit}]"[:100]
        if label in seen_labels:
            continue
        seen_labels.add(label)
        out.append(app_commands.Choice(name=label, value=str(r["name"])))
        if len(out) >= 25:
            break
    return out


# ---------------------------------------------------------------------------
# Registro de comandos slash
# ---------------------------------------------------------------------------


def register_community_commands(client) -> None:
    """Registra `/bump`, `/tag`, `/reminder` y `/afk` en `client.tree`."""
    service = client.service
    store = service.store
    init_community_tables(store.db)

    # =======================================================================
    # 1) /bump (grupo solo en servidores)
    # =======================================================================
    bump_group = app_commands.Group(
        name="bump",
        description="Seguimiento, ranking y recordatorios de bumps del servidor.",
        guild_only=True,
    )

    @bump_group.command(
        name="setup",
        description="Configura la detección y recordatorio de bumps (solo admins).",
    )
    @app_commands.describe(
        activo="Activar o desactivar la detección de bumps",
        canal="Canal donde escuchar/enviar recordatorios de bump",
        bot_id="ID(s) de bot separados por coma (por defecto Disboard)",
        recordatorio="Activar recordatorio automático al terminar el enfriamiento",
        rol_recordatorio="Rol opcional a mencionar en el recordatorio de bump",
        cooldown_min="Minutos de enfriamiento entre bumps (por defecto 120)",
    )
    async def bump_setup(
        interaction: discord.Interaction,
        activo: bool | None = None,
        canal: discord.TextChannel | None = None,
        bot_id: str | None = None,
        recordatorio: bool | None = None,
        rol_recordatorio: discord.Role | None = None,
        cooldown_min: int | None = None,
    ):
        if not interaction.guild_id:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        if not _is_server_admin(interaction, service):
            await _send(
                interaction,
                "Solo administradores del servidor pueden configurar `/bump`.",
                ephemeral=True,
            )
            return

        fields: dict = {}
        if activo is not None:
            fields["enabled"] = 1 if activo else 0
        if canal is not None:
            fields["channel_id"] = int(canal.id)
        if bot_id is not None:
            raw_bid = bot_id.strip().lower()
            if raw_bid in ("default", "disboard"):
                fields["bot_ids"] = DEFAULT_BOT_IDS
            else:
                parsed = sorted(_parse_bot_ids(bot_id))
                if not parsed:
                    await _send(
                        interaction,
                        "Indica uno o más IDs numéricos de bot válidos (ej. `302050872383242240`).",
                        ephemeral=True,
                    )
                    return
                fields["bot_ids"] = ",".join(str(x) for x in parsed)
        if recordatorio is not None:
            fields["remind_enabled"] = 1 if recordatorio else 0
        if rol_recordatorio is not None:
            fields["remind_role_id"] = int(rol_recordatorio.id)
        if cooldown_min is not None:
            if cooldown_min < 1 or cooldown_min > 1440:
                await _send(
                    interaction,
                    "El enfriamiento debe estar entre **1** y **1440** minutos.",
                    ephemeral=True,
                )
                return
            fields["cooldown_minutes"] = int(cooldown_min)

        cfg = _bump_config_upsert(store.db, int(interaction.guild_id), **fields)
        ch_id = int(cfg.get("channel_id") or 0)
        ch_txt = f"<#{ch_id}>" if ch_id else "Cualquier canal"
        role_txt = (
            f"<@&{cfg['remind_role_id']}>" if int(cfg.get("remind_role_id") or 0) else "Ninguno"
        )
        warn_bit = (
            "\n\n⚠️ **Aviso:** No has configurado un `canal` fijo; el recordatorio se enviará en el último canal donde se detecte un bump (o define `canal` para fijarlo)."
            if int(cfg.get("remind_enabled") or 0) and not ch_id
            else ""
        )
        desc = (
            f"{_check_prefix(client)}Configuración guardada.\n\n"
            f"• **Estado:** {'Activo' if cfg.get('enabled') else 'Desactivado'}\n"
            f"• **Canal:** {ch_txt}\n"
            f"• **Bots detectados:** `{cfg.get('bot_ids') or DEFAULT_BOT_IDS}`\n"
            f"• **Enfriamiento:** **{int(cfg.get('cooldown_minutes') or DEFAULT_COOLDOWN_MINUTES)} min**\n"
            f"• **Recordatorio:** {'Activo' if cfg.get('remind_enabled') else 'Desactivado'} "
            f"(rol: {role_txt}){warn_bit}"
        )
        embed = card("Configuración de /bump", desc, color=ACCENT)
        await _send(interaction, embed=embed, ephemeral=True)

    @bump_group.command(name="ver", description="Muestra el ranking de bumps de este servidor.")
    @app_commands.describe(periodo="Periodo del ranking: semanal, mensual o total")
    async def bump_ver(
        interaction: discord.Interaction,
        periodo: Literal["semanal", "mensual", "total"] = "semanal",
    ):
        if not interaction.guild_id:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        gid = int(interaction.guild_id)
        guild = interaction.guild
        tz = _tz_name(service)
        now = int(time.time())
        top_rows, total, period_label = bump_leaderboard(
            store.db, gid, period=periodo, tz_name=tz, now_ts=now, limit=15
        )
        cfg = _bump_config_get(store.db, gid) or {}
        medals, _, _, trophy_url = ranking._ranking_icons(getattr(client, "icons", None))

        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=False)

        user_ids = [uid for uid, _ in top_rows]
        if int(cfg.get("last_bumper_id") or 0):
            user_ids.append(int(cfg["last_bumper_id"]))
        labels = await ranking.prefetch_ranking_member_names(client, guild, store, user_ids)

        last_at = int(cfg.get("last_bump_at") or 0)
        cd_min = int(cfg.get("cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)
        if last_at > 0:
            next_ts = last_at + cd_min * 60
            next_line = (
                f"Próximo bump: <t:{next_ts}:R> (<t:{next_ts}:t>)"
                if next_ts > now
                else "Próximo bump: **¡Disponible ahora!**"
            )
        else:
            next_line = "Próximo bump: **Sin registro aún**"

        guild_name = getattr(guild, "name", None) or "Servidor"
        guild_icon = getattr(getattr(guild, "icon", None), "url", None)

        lines: list[str] = []
        for idx, (uid, cnt) in enumerate(top_rows):
            badge = medals[idx] if idx < 3 else f"`{idx + 1}.`"
            who = ranking._format_ranking_user(uid, labels)
            unit = "bump" if cnt == 1 else "bumps"
            lines.append(f"{badge} {who} · **{cnt:,}** {unit}")

        header = f"{period_label}\n**{total:,}** {'bump' if total == 1 else 'bumps'} · {next_line}"
        body = "\n".join(lines) if lines else "*Sin bumps registrados en este periodo.*"
        embed = discord.Embed(
            description=f"{header}\n\n{body}"[:4096],
            color=ACCENT,
            timestamp=ranking.now_local(tz),
        )
        embed.set_author(name=f"Ranking de Bumps · {guild_name}"[:256], icon_url=trophy_url)
        if guild_icon:
            embed.set_thumbnail(url=guild_icon)
            embed.set_footer(text=f"{guild_name} · {periodo.capitalize()}", icon_url=guild_icon)
        else:
            embed.set_footer(text=f"{guild_name} · {periodo.capitalize()}")
        await _send(interaction, embed=embed, ephemeral=False, deferred=deferred)

    @bump_group.command(name="estado", description="Muestra la configuración y último bump del servidor.")
    async def bump_estado(interaction: discord.Interaction):
        if not interaction.guild_id:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        gid = int(interaction.guild_id)
        guild = interaction.guild
        cfg = _bump_config_get(store.db, gid)
        if cfg is None:
            embed = card(
                "Estado de /bump",
                "La detección de bumps aún no está configurada en este servidor.\n"
                "Un administrador puede activarla con `/bump setup`.",
                color=ACCENT,
            )
            await _send(interaction, embed=embed, ephemeral=False)
            return

        now = int(time.time())
        last_at = int(cfg.get("last_bump_at") or 0)
        last_uid = int(cfg.get("last_bumper_id") or 0)
        cd_min = int(cfg.get("cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)
        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=False)
        labels = (
            await ranking.prefetch_ranking_member_names(client, guild, store, [last_uid])
            if last_uid
            else {}
        )
        total = int(
            store.db.execute(
                "SELECT COUNT(*) FROM bump_events WHERE guild_id=?", (gid,)
            ).fetchone()[0]
            or 0
        )
        if last_at > 0:
            next_ts = last_at + cd_min * 60
            last_str = (
                f"{ranking._format_ranking_user(last_uid, labels)} (<t:{last_at}:R>)"
                if last_uid
                else f"<t:{last_at}:R>"
            )
            next_str = f"<t:{next_ts}:R> (<t:{next_ts}:t>)" if next_ts > now else "**¡Disponible ahora!**"
        else:
            last_str = "Ninguno todavía"
            next_str = "**Disponible**"

        ch_txt = f"<#{cfg['channel_id']}>" if int(cfg.get("channel_id") or 0) else "Cualquier canal"
        role_txt = (
            f"<@&{cfg['remind_role_id']}>" if int(cfg.get("remind_role_id") or 0) else "Ninguno"
        )
        desc = (
            f"• **Detección:** {'Activa' if cfg.get('enabled') else 'Desactivada'}\n"
            f"• **Canal:** {ch_txt}\n"
            f"• **Bots:** `{cfg.get('bot_ids') or DEFAULT_BOT_IDS}`\n"
            f"• **Enfriamiento:** **{cd_min} min**\n"
            f"• **Recordatorio:** {'Activo' if cfg.get('remind_enabled') else 'Desactivado'} "
            f"(rol: {role_txt})\n"
            f"• **Último bump:** {last_str}\n"
            f"• **Próximo bump:** {next_str}\n"
            f"• **Total acumulado:** **{total:,}**"
        )
        embed = card(f"Estado de /bump · {getattr(guild, 'name', 'Servidor')}", desc, color=ACCENT)
        await _send(interaction, embed=embed, ephemeral=False, deferred=deferred)

    @bump_group.command(name="reset", description="Reinicia las estadísticas de bumps del servidor (admins).")
    @app_commands.describe(periodo="Periodo a reiniciar: semanal, mensual o todo")
    async def bump_reset(
        interaction: discord.Interaction,
        periodo: Literal["semanal", "mensual", "todo"] = "semanal",
    ):
        if not interaction.guild_id:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        if not _is_server_admin(interaction, service):
            await _send(
                interaction,
                "Solo administradores del servidor pueden reiniciar los bumps.",
                ephemeral=True,
            )
            return
        gid = int(interaction.guild_id)
        conn = _ensure_tables(store.db)
        tz = _tz_name(service)
        now_dt = ranking.now_local(tz)
        lang = store.guild_language(gid) if callable(getattr(store, "guild_language", None)) else "es"
        prev_data = {"top_bumps": [], "total_bumps": 0, "active_bumpers": 0}
        range_label = ""
        notice_kind = "weekly"
        if periodo == "todo":
            if callable(getattr(store, "bump_ranking_query", None)):
                prev_data = store.bump_ranking_query(gid, 0, int(now_dt.timestamp()) + 86400, limit=3)
            cur = conn.execute("DELETE FROM bump_events WHERE guild_id=?", (gid,))
            conn.execute(
                "UPDATE bump_configs SET last_bump_at=0, last_bumper_id=0, remind_sent=1, updated_at=? "
                "WHERE guild_id=?",
                (int(time.time()), gid),
            )
            notice_kind = "all"
        else:
            start_ts, _ = _period_start_ts(periodo, tz_name=tz)
            if periodo == "mensual":
                _, _, _, range_label = ranking.current_month_window(now_dt, lang=lang)
                notice_kind = "monthly"
            else:
                _, _, _, range_label = ranking.current_week_window(now_dt, lang=lang)
                notice_kind = "weekly"
            if callable(getattr(store, "bump_ranking_query", None)):
                prev_data = store.bump_ranking_query(gid, start_ts, int(now_dt.timestamp()) + 86400, limit=3)
            cur = conn.execute(
                "DELETE FROM bump_events WHERE guild_id=? AND ts>=?", (gid, start_ts)
            )
        deleted = int(cur.rowcount or 0)
        extra_bits: list[str] = []
        br_getter = getattr(store, "bump_ranking_config", None)
        br_cfg = br_getter(gid) if callable(br_getter) else None
        if br_cfg and interaction.guild is not None:
            if br_cfg.get("channel_id"):
                try:
                    nid = await ranking.send_bump_reset_announcement(
                        client,
                        interaction.guild,
                        br_cfg,
                        kind=notice_kind,
                        range_label=range_label,
                        data=prev_data,
                        delete_after_seconds=ranking.RESET_NOTICE_MANUAL_DELETE_S,
                        now_dt=now_dt,
                    )
                    if nid:
                        extra_bits.append("aviso temporal enviado al canal")
                        br_cfg = br_getter(gid) or br_cfg
                except Exception:
                    pass
            if br_cfg.get("enabled") and br_cfg.get("live_mode"):
                try:
                    if await ranking.sync_live_bump_ranking_guild(
                        client, interaction.guild, br_cfg, now_dt=now_dt
                    ):
                        extra_bits.append("embeds en vivo actualizados")
                except Exception:
                    pass
            try:
                add_n, rem_n = await ranking.sync_bump_ranking_roles_guild(
                    client, interaction.guild, br_cfg, now_dt=now_dt
                )
                if add_n or rem_n:
                    extra_bits.append(f"roles sincronizados (+{add_n}/-{rem_n})")
            except Exception:
                pass
        suffix = f" ({', '.join(extra_bits)})." if extra_bits else "."
        await _send(
            interaction,
            f"{_check_prefix(client)}Bumps reiniciados (**{periodo}**): **{deleted}** registro(s) eliminados{suffix}",
            ephemeral=True,
        )

    def _has_bump_ranking_tier(uid: int, guild_id: int | None) -> bool:
        return _service_has_bump_tier(service, uid, guild_id)

    @bump_group.command(
        name="ranking",
        description="Abre el popup para configurar el ranking de bumps en vivo cada 2 min ([BASIC]/[PRO]).",
    )
    async def bump_ranking_setup(interaction: discord.Interaction):
        if not interaction.guild_id or not interaction.guild:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        if not _is_server_admin(interaction, service):
            await _send(
                interaction,
                "Solo administradores del servidor pueden configurar el ranking de bumps.",
                ephemeral=True,
            )
            return
        if not _has_bump_ranking_tier(interaction.user.id, interaction.guild_id):
            await _send(interaction, _BUMP_RANKING_TIER_MSG, ephemeral=True)
            return
        await interaction.response.send_modal(
            ranking.BumpRankingSetupModal(
                service,
                interaction.guild,
                icons=getattr(client, "icons", None),
                fallback_channel_id=getattr(interaction.channel, "id", None),
            )
        )

    @bump_group.command(
        name="panel",
        description="Abre el panel interactivo con vista previa, textos, estilo y roles de bumps ([BASIC]/[PRO]).",
    )
    async def bump_ranking_panel(interaction: discord.Interaction):
        if not interaction.guild_id or not interaction.guild:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        if not _is_server_admin(interaction, service):
            await _send(
                interaction,
                "Solo administradores del servidor pueden usar este panel.",
                ephemeral=True,
            )
            return
        if not _has_bump_ranking_tier(interaction.user.id, interaction.guild_id):
            await _send(interaction, _BUMP_RANKING_TIER_MSG, ephemeral=True)
            return
        view = make_tiered_bump_customizer_view(
            service, interaction.guild, kind="weekly", icons=getattr(client, "icons", None)
        )
        content, embed = view.build_preview(sample_uid=interaction.user.id)
        await interaction.response.send_message(
            content=content,
            embed=embed,
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )

    @bump_group.command(
        name="roles",
        description="Configura roles de recompensa para Top 1, Top 2 y Top 3 en bumps ([BASIC]/[PRO]).",
    )
    async def bump_ranking_roles(interaction: discord.Interaction):
        if not interaction.guild_id or not interaction.guild:
            await _send(interaction, "Este comando solo funciona en servidores.", ephemeral=True)
            return
        if not _is_server_admin(interaction, service):
            await _send(
                interaction,
                "Solo administradores del servidor pueden configurar los roles de bumps.",
                ephemeral=True,
            )
            return
        if not _has_bump_ranking_tier(interaction.user.id, interaction.guild_id):
            await _send(interaction, _BUMP_RANKING_TIER_MSG, ephemeral=True)
            return
        await interaction.response.send_modal(
            ranking.BumpRankingRolesModal(
                service, interaction.guild, icons=getattr(client, "icons", None)
            )
        )

    client.tree.add_command(bump_group)

    # =======================================================================
    # 2) /tag (servidor y global con moderación IA)
    # =======================================================================
    tag_group = app_commands.Group(
        name="tag",
        description="Tags rápidos de servidor y globales moderados con IA.",
    )

    @tag_group.command(
        name="ver",
        description="Muestra un tag (con texto y/o multimedia; usa tipo para elegir servidor o global).",
    )
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(
        nombre="Nombre del tag",
        ambito="Tipo de tag: auto (prioriza servidor), servidor o global",
    )
    async def tag_ver(
        interaction: discord.Interaction,
        nombre: str,
        ambito: Literal["auto", "servidor", "global"] = "auto",
    ):
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(
                interaction,
                "Nombre de tag inválido. Usa entre 2 y 32 caracteres (`a-z`, `0-9`, `_`, `-`).",
                ephemeral=True,
            )
            return

        mode = str(ambito or "auto").strip().lower()
        if mode in ("servidor", "guild") and not interaction.guild_id:
            await _send(
                interaction,
                "Los tags de tipo `servidor` solo pueden verse dentro de un servidor. Usa `tipo:global`.",
                ephemeral=True,
            )
            return

        allow_global = guild_allows_global_tags(store.db, interaction.guild_id)
        local_row = (
            _tag_get(store.db, "guild", int(interaction.guild_id), norm)
            if interaction.guild_id
            else None
        )
        raw_global_row = _tag_get(store.db, "global", 0, norm)
        global_row = raw_global_row if allow_global else None

        if mode in ("servidor", "guild"):
            row = local_row
            if row is None:
                if global_row is not None:
                    await _send(
                        interaction,
                        f"No encontré el tag `{norm}` en tipo **Servidor**, pero sí existe como **Global** "
                        f"(usa `/tag ver {norm} tipo:global`).",
                        ephemeral=True,
                    )
                else:
                    await _send(interaction, f"No encontré el tag `{norm}`.", ephemeral=True)
                return
        elif mode == "global":
            if not allow_global:
                local_hint = (
                    f" Sí existe en este servidor: usa `/tag ver {norm} tipo:servidor`."
                    if local_row is not None
                    else ""
                )
                await _send(
                    interaction,
                    "Los tags globales están **desactivados** en este servidor por el dueño."
                    f"{local_hint} Puedes consultarlos por mensaje privado (DM).",
                    ephemeral=True,
                )
                return
            row = global_row
            if row is None:
                if local_row is not None:
                    await _send(
                        interaction,
                        f"No encontré el tag `{norm}` en tipo **Global**, pero sí existe en este **Servidor** "
                        f"(usa `/tag ver {norm} tipo:servidor`).",
                        ephemeral=True,
                    )
                else:
                    await _send(interaction, f"No encontré el tag `{norm}`.", ephemeral=True)
                return
        else:
            row = local_row if local_row is not None else global_row
            if row is None:
                if not allow_global and raw_global_row is not None:
                    await _send(
                        interaction,
                        f"No encontré el tag `{norm}` en este servidor y los tags globales están "
                        "**desactivados** por el dueño (puedes verlo por DM).",
                        ephemeral=True,
                    )
                else:
                    await _send(interaction, f"No encontré el tag `{norm}`.", ephemeral=True)
                return

        store.db.execute("UPDATE tags SET uses = uses + 1 WHERE id=?", (int(row["id"]),))
        files = _load_tag_discord_files(service.config, row)
        raw_content = str(row.get("content") or "").strip()
        safe_content = sanitize_pings(raw_content)[:2000] if raw_content else None

        switch_view = None
        if mode == "auto" and local_row is not None and global_row is not None and interaction.guild_id:
            switch_view = TagScopeSwitchView(
                service=service,
                guild_id=int(interaction.guild_id),
                tag_name=norm,
                current_scope="guild",
                invoker_id=interaction.user.id,
            )

        await _send(
            interaction,
            safe_content,
            ephemeral=False,
            files=files or None,
            view=switch_view,
        )

    @tag_group.command(
        name="crear",
        description="Crea un tag de servidor o global con texto y/o multimedia (moderado por IA).",
    )
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(
        nombre="Nombre del tag (2-32 caracteres: a-z, 0-9, _, -)",
        contenido="Texto del tag (opcional si adjuntas multimedia)",
        ambito="Tipo de tag: servidor o global",
        archivo="Imagen, GIF, WebP o vídeo MP4 adjunto (máx. 8 MB)",
        archivo2="Segundo archivo multimedia opcional (máx. 8 MB)",
    )
    async def tag_crear(
        interaction: discord.Interaction,
        nombre: str,
        contenido: str | None = None,
        ambito: Literal["servidor", "global"] = "servidor",
        archivo: discord.Attachment | None = None,
        archivo2: discord.Attachment | None = None,
    ):
        db_sc = _db_scope(ambito)
        if db_sc == "guild" and not interaction.guild_id:
            await _send(
                interaction,
                "Los tags de servidor solo pueden crearse dentro de un servidor. Usa ámbito `global`.",
                ephemeral=True,
            )
            return
        if (
            db_sc == "global"
            and interaction.guild_id
            and not guild_allows_global_tags(store.db, interaction.guild_id)
        ):
            await _send(
                interaction,
                "Los tags globales están **desactivados** en este servidor por el dueño. "
                "Crea un tag con `tipo:servidor` o usa `/tag crear` por mensaje privado (DM).",
                ephemeral=True,
            )
            return
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(
                interaction,
                "Nombre inválido. Debe tener 2-32 caracteres alfanuméricos, `_` o `-`.",
                ephemeral=True,
            )
            return
        body = str(contenido or "").strip()
        raw_atts = [a for a in (archivo, archivo2) if a is not None]
        if not body and not raw_atts:
            await _send(
                interaction,
                "El contenido del tag no puede estar vacío (escribe `contenido` o adjunta un `archivo` multimedia).",
                ephemeral=True,
            )
            return
        if body and (len(body) > MAX_TAG_CONTENT_LEN or len(sanitize_pings(body)) > 2000):
            await _send(
                interaction,
                f"El contenido es demasiado largo (máximo **{MAX_TAG_CONTENT_LEN}** caracteres).",
                ephemeral=True,
            )
            return

        uid = int(interaction.user.id)
        gid = 0 if db_sc == "global" else int(interaction.guild_id)
        ban = _tag_ban_get(store.db, db_sc, gid, uid)
        if ban is not None:
            reason_bit = f" Motivo: {ban['reason']}" if ban.get("reason") else ""
            await _send(
                interaction,
                f"No puedes crear tags en ámbito **{_scope_label(db_sc)}** porque estás bloqueado.{reason_bit}",
                ephemeral=True,
            )
            return

        if db_sc == "global" and not _is_bot_admin(uid, service):
            conn = _ensure_tables(store.db)
            global_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM tags WHERE scope='global' AND guild_id=0 AND author_id=?",
                    (uid,),
                ).fetchone()[0]
                or 0
            )
            if global_count >= MAX_GLOBAL_TAGS_PER_USER:
                await _send(
                    interaction,
                    f"Has alcanzado el máximo de **{MAX_GLOBAL_TAGS_PER_USER}** tags globales por usuario. "
                    "Borra alguno con `/tag borrar` o crea un tag de servidor.",
                    ephemeral=True,
                )
                return

        if _tag_get(store.db, db_sc, gid, norm, include_hidden=True) is not None:
            await _send(
                interaction,
                f"Ya existe el tag `{norm}` en ámbito **{_scope_label(db_sc)}**.",
                ephemeral=True,
            )
            return

        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=True)

        mod_target = f"{norm}\n{body}".strip()
        verdict = await moderate_tag_content(mod_target, scope=db_sc, config=service.config)
        if not verdict.allowed:
            await _send(
                interaction,
                f"Tag bloqueado por moderación IA ({verdict.category or verdict.layer}): "
                f"{verdict.reason or 'contenido no permitido.'}",
                ephemeral=True,
                deferred=deferred,
            )
            return

        saved_media: list[str] = []
        if raw_atts:
            ok_m, saved_media, err_m = await validate_and_save_tag_media(
                raw_atts, config=service.config
            )
            if not ok_m:
                await _send(interaction, err_m, ephemeral=True, deferred=deferred)
                return

        _touch_user(store, interaction.user)
        now = int(time.time())
        try:
            store.db.execute(
                "INSERT INTO tags(scope, guild_id, name, content, media_json, author_id, uses, hidden, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, 0, 0, ?, ?)",
                (db_sc, gid, norm, body, json.dumps(saved_media), uid, now, now),
            )
        except sqlite3.IntegrityError:
            _delete_tag_media_files(service.config, saved_media)
            await _send(
                interaction,
                f"Ya existe el tag `{norm}` en ámbito **{_scope_label(db_sc)}**.",
                ephemeral=True,
                deferred=deferred,
            )
            return

        other_exists = False
        if db_sc == "guild" and guild_allows_global_tags(store.db, interaction.guild_id):
            other_exists = _tag_get(store.db, "global", 0, norm) is not None
        elif db_sc == "global" and interaction.guild_id:
            other_exists = _tag_get(store.db, "guild", int(interaction.guild_id), norm) is not None

        media_note = f"\nMultimedia adjunta: **{len(saved_media)}** archivo(s)." if saved_media else ""
        collision_note = ""
        if other_exists:
            other_lbl = "Global" if db_sc == "guild" else "Servidor"
            tipo_val = "servidor" if db_sc == "guild" else "global"
            collision_note = (
                f"\nNota: también existe un tag **{other_lbl}** llamado `{norm}`. "
                f"Puedes elegir cuál mostrar con `/tag ver {norm} tipo:{tipo_val}`."
            )

        embed = card(
            "Tag creado",
            f"{_check_prefix(client)}Tag `{norm}` guardado en tipo **{_scope_label(db_sc)}**.{media_note}\n"
            f"Úsalo con `/tag ver {norm}`.{collision_note}",
            color=ACCENT,
        )
        await _send(interaction, embed=embed, ephemeral=True, deferred=deferred)

    @tag_group.command(
        name="editar",
        description="Edita texto y/o multimedia de un tag existente (autor o admin; pasa moderación IA).",
    )
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(
        nombre="Nombre del tag",
        contenido="Nuevo texto del tag (déjalo vacío para mantener el actual si cambias multimedia)",
        ambito="Tipo de tag: servidor o global",
        archivo="Nuevo archivo multimedia 1 (reemplaza multimedia actual; máx. 8 MB)",
        archivo2="Nuevo archivo multimedia 2 opcional (máx. 8 MB)",
        quitar_media="Si es True, elimina los archivos multimedia adjuntos del tag",
    )
    async def tag_editar(
        interaction: discord.Interaction,
        nombre: str,
        contenido: str | None = None,
        ambito: Literal["servidor", "global"] = "servidor",
        archivo: discord.Attachment | None = None,
        archivo2: discord.Attachment | None = None,
        quitar_media: bool = False,
    ):
        db_sc = _db_scope(ambito)
        if db_sc == "guild" and not interaction.guild_id:
            await _send(interaction, "Usa ámbito `global` fuera de un servidor.", ephemeral=True)
            return
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(interaction, "Nombre de tag inválido.", ephemeral=True)
            return

        uid = int(interaction.user.id)
        gid = 0 if db_sc == "global" else int(interaction.guild_id)
        existing = _tag_get(store.db, db_sc, gid, norm, include_hidden=True)
        if existing is None:
            await _send(
                interaction,
                f"No encontré el tag `{norm}` en ámbito **{_scope_label(db_sc)}**.",
                ephemeral=True,
            )
            return

        is_admin = (
            _is_bot_admin(uid, service)
            if db_sc == "global"
            else _is_server_admin(interaction, service)
        )
        if int(existing["author_id"]) != uid and not is_admin:
            await _send(
                interaction,
                "Solo el autor del tag o un administrador puede editarlo.",
                ephemeral=True,
            )
            return
        if not is_admin and int(existing.get("hidden") or 0):
            await _send(
                interaction,
                "Este tag fue ocultado por moderación y solo un administrador puede editarlo.",
                ephemeral=True,
            )
            return
        if not is_admin and _tag_ban_get(store.db, db_sc, gid, uid) is not None:
            await _send(
                interaction,
                "Estás bloqueado para editar tags en este ámbito.",
                ephemeral=True,
            )
            return

        raw_atts = [a for a in (archivo, archivo2) if a is not None]
        has_text_arg = contenido is not None
        if not has_text_arg and not raw_atts and not quitar_media:
            await _send(
                interaction,
                "Indica un nuevo `contenido`, adjunta un `archivo` multimedia o activa `quitar_media`.",
                ephemeral=True,
            )
            return

        old_media = _parse_tag_media_list(existing)
        new_body = str(contenido).strip() if has_text_arg else str(existing.get("content") or "").strip()
        will_have_media = bool(raw_atts) or (bool(old_media) and not quitar_media)

        if not new_body and not will_have_media:
            await _send(
                interaction,
                f"El contenido debe tener entre 1 y {MAX_TAG_CONTENT_LEN} caracteres o conservar multimedia.",
                ephemeral=True,
            )
            return
        if new_body and (len(new_body) > MAX_TAG_CONTENT_LEN or len(sanitize_pings(new_body)) > 2000):
            await _send(
                interaction,
                f"El contenido debe tener entre 1 y {MAX_TAG_CONTENT_LEN} caracteres.",
                ephemeral=True,
            )
            return

        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=True)

        verdict = await moderate_tag_content(
            f"{norm}\n{new_body}".strip(), scope=db_sc, config=service.config
        )
        if not verdict.allowed:
            await _send(
                interaction,
                f"Edición bloqueada por moderación IA ({verdict.category or verdict.layer}): "
                f"{verdict.reason or 'contenido no permitido.'}",
                ephemeral=True,
                deferred=deferred,
            )
            return

        new_media = old_media
        if raw_atts:
            ok_m, saved_media, err_m = await validate_and_save_tag_media(
                raw_atts, config=service.config
            )
            if not ok_m:
                await _send(interaction, err_m, ephemeral=True, deferred=deferred)
                return
            _delete_tag_media_files(service.config, old_media)
            new_media = saved_media
        elif quitar_media:
            _delete_tag_media_files(service.config, old_media)
            new_media = []

        store.db.execute(
            "UPDATE tags SET content=?, media_json=?, updated_at=? WHERE id=?",
            (new_body, json.dumps(new_media), int(time.time()), int(existing["id"])),
        )
        await _send(
            interaction,
            f"{_check_prefix(client)}Tag `{norm}` (**{_scope_label(db_sc)}**) actualizado.",
            ephemeral=True,
            deferred=deferred,
        )

    @tag_group.command(name="borrar", description="Elimina un tag (autor o administrador).")
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(nombre="Nombre del tag", ambito="Tipo de tag: servidor o global")
    async def tag_borrar(
        interaction: discord.Interaction,
        nombre: str,
        ambito: Literal["servidor", "global"] = "servidor",
    ):
        db_sc = _db_scope(ambito)
        if db_sc == "guild" and not interaction.guild_id:
            await _send(interaction, "Usa ámbito `global` fuera de un servidor.", ephemeral=True)
            return
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(interaction, "Nombre de tag inválido.", ephemeral=True)
            return
        uid = int(interaction.user.id)
        gid = 0 if db_sc == "global" else int(interaction.guild_id)
        existing = _tag_get(store.db, db_sc, gid, norm, include_hidden=True)
        if existing is None:
            await _send(
                interaction,
                f"No encontré el tag `{norm}` en ámbito **{_scope_label(db_sc)}**.",
                ephemeral=True,
            )
            return

        is_admin = (
            _is_bot_admin(uid, service)
            if db_sc == "global"
            else _is_server_admin(interaction, service)
        )
        if int(existing["author_id"]) != uid and not is_admin:
            await _send(
                interaction,
                "Solo el autor del tag o un administrador puede borrarlo.",
                ephemeral=True,
            )
            return
        if not is_admin and _tag_ban_get(store.db, db_sc, gid, uid) is not None:
            await _send(
                interaction,
                "Estás bloqueado para borrar tags en este ámbito.",
                ephemeral=True,
            )
            return
        if not is_admin and int(existing.get("hidden") or 0):
            await _send(
                interaction,
                "Este tag fue ocultado por moderación y solo un administrador puede borrarlo.",
                ephemeral=True,
            )
            return

        _delete_tag_media_files(service.config, _parse_tag_media_list(existing))
        store.db.execute("DELETE FROM tags WHERE id=?", (int(existing["id"]),))
        await _send(
            interaction,
            f"{_check_prefix(client)}Tag `{norm}` (**{_scope_label(db_sc)}**) eliminado.",
            ephemeral=True,
        )

    @tag_group.command(name="raw", description="Muestra el texto sin formato de un tag para copiarlo.")
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(nombre="Nombre del tag", ambito="Tipo: auto (servidor->global), servidor o global")
    async def tag_raw(
        interaction: discord.Interaction,
        nombre: str,
        ambito: Literal["auto", "servidor", "global"] = "auto",
    ):
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(interaction, "Nombre de tag inválido.", ephemeral=True)
            return
        row = _tag_resolve(store.db, norm, guild_id=interaction.guild_id, ambito=ambito)
        if row is None:
            await _send(interaction, f"No encontré el tag `{norm}`.", ephemeral=True)
            return
        media_items = _parse_tag_media_list(row)
        raw_txt = str(row.get("content") or "")
        if not raw_txt and media_items:
            names = [m.split("_", 1)[1] if "_" in m else m for m in media_items]
            raw_txt = f"[Multimedia adjunta: {', '.join(names)}]"
        await _send(interaction, _format_raw_codeblock(raw_txt), ephemeral=False)

    @tag_group.command(name="listar", description="Explora los tags del servidor, globales o creados por ti.")
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(
        ambito="Tipo a listar: todos (servidor + global), servidor, global o mios",
        buscar="Filtro opcional por nombre o contenido",
    )
    async def tag_listar(
        interaction: discord.Interaction,
        ambito: Literal["todos", "servidor", "global", "mios"] = "todos",
        buscar: str | None = None,
    ):
        mode = str(ambito or "todos").strip().lower()
        if mode == "servidor" and not interaction.guild_id:
            await _send(
                interaction,
                "Usa ámbito `global` cuando estés fuera de un servidor.",
                ephemeral=True,
            )
            return
        if mode == "todos" and not interaction.guild_id:
            mode = "global"

        conn = _ensure_tables(store.db)
        q = str(buscar or "").strip().lower()
        embed, cur_page, total_pages = _render_tag_list_embed(
            conn,
            mode=mode,
            guild_id=interaction.guild_id,
            user_id=interaction.user.id,
            query=q,
            page=0,
        )
        view = TagListView(
            service=service,
            guild_id=interaction.guild_id,
            invoker_id=interaction.user.id,
            mode=mode,
            query=q,
            page=cur_page,
            total_pages=total_pages,
        )
        await _send(interaction, embed=embed, ephemeral=False, view=view)

    @tag_group.command(name="info", description="Muestra información detallada de un tag.")
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(nombre="Nombre del tag", ambito="Tipo: auto (servidor->global), servidor o global")
    async def tag_info(
        interaction: discord.Interaction,
        nombre: str,
        ambito: Literal["auto", "servidor", "global"] = "auto",
    ):
        norm = normalize_tag_name(nombre)
        if not norm:
            await _send(interaction, "Nombre de tag inválido.", ephemeral=True)
            return
        uid = int(interaction.user.id)
        is_bot_adm = _is_bot_admin(uid, service)
        is_srv_adm = bool(interaction.guild_id) and _is_server_admin(interaction, service)
        allow_global = guild_allows_global_tags(store.db, interaction.guild_id)
        local_row = (
            _tag_get(store.db, "guild", int(interaction.guild_id), norm, include_hidden=is_srv_adm)
            if interaction.guild_id
            else None
        )
        global_row = (
            _tag_get(store.db, "global", 0, norm, include_hidden=is_bot_adm)
            if (allow_global or is_bot_adm)
            else None
        )

        if ambito == "global":
            if not allow_global and not is_bot_adm:
                await _send(
                    interaction,
                    "Los tags globales están **desactivados** en este servidor por el dueño.",
                    ephemeral=True,
                )
                return
            row = global_row
        elif ambito == "servidor":
            row = local_row
        else:
            row = local_row if local_row is not None else global_row
        if row is None:
            await _send(interaction, f"No encontré el tag `{norm}`.", ephemeral=True)
            return

        is_hidden = bool(int(row.get("hidden") or 0))
        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=is_hidden)

        author_id = int(row["author_id"])
        labels = await ranking.prefetch_ranking_member_names(
            client, interaction.guild, store, [author_id]
        )
        who = ranking._format_ranking_user(author_id, labels)
        status = "Oculto" if is_hidden else "Visible"
        media_items = _parse_tag_media_list(row)
        media_line = ""
        if media_items:
            clean_names = [m.split("_", 1)[1] if "_" in m else m for m in media_items]
            media_line = f"\n• **Multimedia:** {len(media_items)} adjunto(s) (`{', '.join(clean_names)}`)"

        twin_line = ""
        if local_row is not None and global_row is not None:
            other_tipo = "global" if row["scope"] == "guild" else "servidor"
            other_lbl = "Global" if other_tipo == "global" else "Servidor"
            twin_line = (
                f"\n• **Homónimo:** también existe en **{other_lbl}** "
                f"(`/tag info {norm} tipo:{other_tipo}`)"
            )

        desc = (
            f"• **Tipo / Ámbito:** {_scope_label(row['scope'])}\n"
            f"• **Autor:** {who}\n"
            f"• **Usos:** **{int(row['uses']):,}**\n"
            f"• **Estado:** {status}\n"
            f"• **Creado:** <t:{int(row['created_at'])}:f> (<t:{int(row['created_at'])}:R>)\n"
            f"• **Actualizado:** <t:{int(row['updated_at'])}:R>\n"
            f"• **Longitud:** {len(str(row['content']))} caracteres"
            f"{media_line}{twin_line}"
        )
        embed = card(f"Tag `{row['name']}`", desc, color=ACCENT)
        await _send(interaction, embed=embed, ephemeral=is_hidden, deferred=deferred)

    @tag_group.command(name="mod", description="Herramientas de moderación de tags (solo administradores).")
    @app_commands.rename(ambito="tipo")
    @app_commands.describe(
        accion="Acción de moderación",
        nombre="Nombre del tag (requerido para borrar/ocultar/mostrar o deducir autor)",
        usuario="Usuario a bloquear o desbloquear",
        ambito="Tipo: servidor (admins del servidor) o global (admins del bot)",
        motivo="Motivo opcional del bloqueo",
    )
    async def tag_mod(
        interaction: discord.Interaction,
        accion: Literal["borrar", "ocultar", "mostrar", "bloquear_autor", "desbloquear_autor"],
        nombre: str | None = None,
        usuario: discord.User | None = None,
        ambito: Literal["servidor", "global"] = "servidor",
        motivo: str | None = None,
    ):
        db_sc = _db_scope(ambito)
        uid = int(interaction.user.id)
        if db_sc == "global":
            if not _is_bot_admin(uid, service):
                await _send(
                    interaction,
                    "Solo administradores del bot pueden moderar tags globales.",
                    ephemeral=True,
                )
                return
            gid = 0
        else:
            if not interaction.guild_id:
                await _send(
                    interaction,
                    "La moderación de tags de servidor requiere estar en un servidor.",
                    ephemeral=True,
                )
                return
            if not _is_server_admin(interaction, service):
                await _send(
                    interaction,
                    "Solo administradores del servidor pueden moderar tags de este servidor.",
                    ephemeral=True,
                )
                return
            gid = int(interaction.guild_id)

        conn = _ensure_tables(store.db)
        now = int(time.time())

        if accion in ("borrar", "ocultar", "mostrar"):
            norm = normalize_tag_name(nombre or "")
            if not norm:
                await _send(interaction, "Debes indicar un `nombre` de tag válido.", ephemeral=True)
                return
            existing = _tag_get(conn, db_sc, gid, norm, include_hidden=True)
            if existing is None:
                await _send(
                    interaction,
                    f"No encontré el tag `{norm}` en ámbito **{_scope_label(db_sc)}**.",
                    ephemeral=True,
                )
                return
            if accion == "borrar":
                _delete_tag_media_files(service.config, _parse_tag_media_list(existing))
                conn.execute("DELETE FROM tags WHERE id=?", (int(existing["id"]),))
                msg = f"Tag `{norm}` (**{_scope_label(db_sc)}**) borrado."
            elif accion == "ocultar":
                conn.execute(
                    "UPDATE tags SET hidden=1, updated_at=? WHERE id=?", (now, int(existing["id"]))
                )
                msg = f"Tag `{norm}` (**{_scope_label(db_sc)}**) ocultado."
            else:
                conn.execute(
                    "UPDATE tags SET hidden=0, updated_at=? WHERE id=?", (now, int(existing["id"]))
                )
                msg = f"Tag `{norm}` (**{_scope_label(db_sc)}**) vuelto a mostrar."
            await _send(interaction, _check_prefix(client) + msg, ephemeral=True)
            return

        # bloquear_autor / desbloquear_autor
        target_uid = int(usuario.id) if usuario is not None else 0
        if not target_uid and nombre:
            norm = normalize_tag_name(nombre)
            if norm:
                existing = _tag_get(conn, db_sc, gid, norm, include_hidden=True)
                if existing is not None:
                    target_uid = int(existing["author_id"])
        if not target_uid:
            await _send(
                interaction,
                "Indica un `usuario` o el `nombre` de un tag existente para identificar al autor.",
                ephemeral=True,
            )
            return

        if accion == "bloquear_autor":
            clean_reason = " ".join(str(motivo or "").split())[:200]
            conn.execute(
                "INSERT INTO tag_bans(scope, guild_id, user_id, reason, banned_by, banned_at) "
                "VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, guild_id, user_id) DO UPDATE SET "
                "reason=excluded.reason, banned_by=excluded.banned_by, banned_at=excluded.banned_at",
                (db_sc, gid, target_uid, clean_reason, uid, now),
            )
            reason_bit = f" ({clean_reason})" if clean_reason else ""
            await _send(
                interaction,
                f"{_check_prefix(client)}Usuario <@{target_uid}> bloqueado para tags en ámbito "
                f"**{_scope_label(db_sc)}**{reason_bit}.",
                ephemeral=True,
            )
            return

        cur = conn.execute(
            "DELETE FROM tag_bans WHERE scope=? AND guild_id=? AND user_id=?",
            (db_sc, gid, target_uid),
        )
        if cur.rowcount:
            msg = f"Bloqueo retirado a <@{target_uid}> en ámbito **{_scope_label(db_sc)}**."
        else:
            msg = f"<@{target_uid}> no estaba bloqueado en ámbito **{_scope_label(db_sc)}**."
        await _send(interaction, _check_prefix(client) + msg, ephemeral=True)

    @tag_group.command(
        name="globales",
        description="Activa o desactiva los tags globales en este servidor (solo dueño del servidor).",
    )
    @app_commands.describe(accion="estado (consultar), activar o desactivar")
    async def tag_globales(
        interaction: discord.Interaction,
        accion: Literal["estado", "activar", "desactivar"] = "estado",
    ):
        if not interaction.guild_id or not interaction.guild:
            await _send(
                interaction,
                "Este comando solo funciona dentro de un servidor.",
                ephemeral=True,
            )
            return
        gid = int(interaction.guild_id)
        if accion == "estado":
            enabled = guild_allows_global_tags(store.db, gid)
            estado_txt = "**Activados**" if enabled else "**Desactivados**"
            embed = card(
                "Tags globales en este servidor",
                f"• **Estado actual:** {estado_txt}\n"
                "• Solo el **dueño del servidor** puede cambiarlo con `/tag globales activar` o `/tag globales desactivar`.",
                color=ACCENT,
            )
            await _send(interaction, embed=embed, ephemeral=True)
            return
        if not _is_guild_owner(interaction):
            await _send(
                interaction,
                "Solo el **dueño del servidor** puede activar o desactivar los tags globales aquí.",
                ephemeral=True,
            )
            return
        allow = accion == "activar"
        set_guild_global_tags(store.db, gid, allow, by_uid=interaction.user.id)
        if allow:
            msg = (
                f"{_check_prefix(client)}Los tags globales han quedado **activados** en este servidor.\n"
                "Los miembros vuelven a poder usar y explorar tags `tipo:global`."
            )
        else:
            msg = (
                f"{_check_prefix(client)}Los tags globales han quedado **desactivados** en este servidor.\n"
                "Solo estarán disponibles los tags locales (`tipo:servidor`). "
                "Puedes reactivarlos cuando quieras con `/tag globales activar`."
            )
        embed = card("Tags globales en este servidor", msg, color=ACCENT)
        await _send(interaction, embed=embed, ephemeral=True)

    @tag_ver.autocomplete("nombre")
    @tag_raw.autocomplete("nombre")
    @tag_info.autocomplete("nombre")
    async def _tag_read_autocomplete(interaction: discord.Interaction, current: str):
        conn = _ensure_tables(store.db)
        return _autocomplete_tag_choices(conn, interaction, current)

    @tag_editar.autocomplete("nombre")
    @tag_borrar.autocomplete("nombre")
    async def _tag_write_autocomplete(interaction: discord.Interaction, current: str):
        conn = _ensure_tables(store.db)
        return _autocomplete_tag_choices(
            conn, interaction, current, editable_only=True, service=service
        )

    client.tree.add_command(tag_group)

    # =======================================================================
    # 3) /reminder
    # =======================================================================
    reminder_group = app_commands.Group(
        name="reminder",
        description="Recordatorios personales y avisos automáticos de enfriamiento de comandos.",
    )

    @reminder_group.command(name="crear", description="Programa un recordatorio personal.")
    @app_commands.describe(
        en="Duración (ej. 30s, 15m, 2h30m, 1d, 3 horas)",
        mensaje="Texto del recordatorio",
        comando="Comando con cooldown a vigilar (ej: eco work, eco daily, play fish, pet explore)",
    )
    async def reminder_crear(
        interaction: discord.Interaction,
        en: str | None = None,
        mensaje: str | None = None,
        comando: str | None = None,
    ):
        # Compatibilidad con comandos por prefijo (ej. `.reminder crear 2h revisar servidor`
        # o `.reminder crear eco work`) sin alterar llamadas slash.
        if getattr(interaction, "_is_prefix", False):
            if (
                en
                and mensaje
                and comando
                and parse_duration(en) is not None
                and normalize_cooldown_command(comando) not in _SUPPORTED_COOLDOWN_COMMANDS
            ):
                mensaje = f"{mensaje} {comando}"
                comando = None
            elif en and not comando and parse_duration(en) is None:
                combined_cand = normalize_cooldown_command(
                    f"{en} {mensaje}" if mensaje else en
                )
                if combined_cand in _SUPPORTED_COOLDOWN_COMMANDS:
                    comando = combined_cand
                    en = None
                    mensaje = None

        raw_en = str(en or "").strip()
        raw_msg = " ".join(str(mensaje or "").split())
        raw_cmd = str(comando or "").strip()
        clean_cmd = normalize_cooldown_command(raw_cmd) if raw_cmd else ""

        if not raw_en and not clean_cmd:
            await _send(
                interaction,
                "Indica una duración en `en` (ej: `/reminder crear en:15m mensaje:Revisar`) "
                "o elige un `comando` con enfriamiento (ej: `/reminder crear comando:eco work`).",
                ephemeral=True,
            )
            return

        uid = int(interaction.user.id)
        gid = int(interaction.guild_id or 0)
        now = int(time.time())
        rpg = getattr(client, "rpg", None) or getattr(
            getattr(interaction, "client", None), "rpg", None
        )

        if clean_cmd:
            if raw_en:
                secs = parse_duration(raw_en)
                if secs is None:
                    await _send(
                        interaction,
                        "Duración inválida. Ejemplos válidos: `30s`, `15m`, `2h30m`, `1d`, `2 horas`.",
                        ephemeral=True,
                    )
                    return
            else:
                clean_cmd, remaining = resolve_command_cooldown_seconds(
                    rpg, uid, gid, clean_cmd, now=now
                )
                if remaining is None:
                    safe_c = sanitize_pings(clean_cmd)
                    if clean_cmd in _GUILD_LOCAL_COOLDOWN_COMMANDS and gid <= 0:
                        await _send(
                            interaction,
                            f"El comando `/{safe_c}` pertenece a la economía local de un servidor. "
                            "Úsalo dentro del servidor o indica `en` (ej: `en:30m`).",
                            ephemeral=True,
                        )
                    elif clean_cmd in _SUPPORTED_COOLDOWN_COMMANDS and rpg is None:
                        await _send(
                            interaction,
                            f"No pude consultar el enfriamiento automático de `/{safe_c}` ahora mismo. "
                            "Indica `en` manualmente (ej: `en:15m`).",
                            ephemeral=True,
                        )
                    else:
                        await _send(
                            interaction,
                            f"No reconozco el enfriamiento automático de `/{safe_c}`. "
                            "Indica una duración en `en` (ej: `en:15m`).",
                            ephemeral=True,
                        )
                    return
                if remaining <= 0:
                    safe_c = sanitize_pings(clean_cmd)
                    await _send(
                        interaction,
                        f"¡Tu comando `/{safe_c}` ya está disponible ahora mismo! "
                        "(Si quieres un aviso manual de todas formas, indica `en`, ej: `en:30m`.)",
                        ephemeral=True,
                    )
                    return
                secs = min(MAX_DURATION_SECONDS, int(remaining))

            safe_c = sanitize_pings(clean_cmd)
            if raw_msg:
                body = f"[/{safe_c}] {raw_msg}"[:MAX_REMINDER_TEXT_LEN]
            else:
                body = f"Tu comando `/{safe_c}` ya está listo para volver a usarlo."[
                    :MAX_REMINDER_TEXT_LEN
                ]
            kind = "command"
            cmd_col = clean_cmd
        else:
            secs = parse_duration(raw_en)
            if secs is None:
                await _send(
                    interaction,
                    "Duración inválida. Ejemplos válidos: `30s`, `15m`, `2h30m`, `1d`, `2 horas`.",
                    ephemeral=True,
                )
                return
            body = raw_msg[:MAX_REMINDER_TEXT_LEN]
            if not body:
                await _send(
                    interaction,
                    "Escribe un mensaje para el recordatorio (o indica `comando` para vigilar un enfriamiento).",
                    ephemeral=True,
                )
                return
            kind = "custom"
            cmd_col = ""

        conn = _ensure_tables(store.db)
        active = int(
            conn.execute(
                "SELECT COUNT(*) FROM reminders WHERE user_id=? AND fired=0", (uid,)
            ).fetchone()[0]
            or 0
        )
        if active >= MAX_ACTIVE_REMINDERS:
            await _send(
                interaction,
                f"Has alcanzado el máximo de **{MAX_ACTIVE_REMINDERS}** recordatorios activos. "
                "Borra alguno con `/reminder borrar`.",
                ephemeral=True,
            )
            return

        fire_at = now + secs
        cid = int(
            getattr(interaction, "channel_id", None)
            or getattr(interaction.channel, "id", 0)
            or 0
        )
        cur = conn.execute(
            "INSERT INTO reminders(user_id, guild_id, channel_id, text, kind, command_name, fire_at, created_at, fired) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (uid, gid, cid, body, kind, cmd_col, fire_at, now),
        )
        rem_id = int(cur.lastrowid)
        dm_note = (
            "\n\n*Se enviará por MD; si tienes los MDs cerrados, se publicará en este canal.*"
            if gid > 0
            else ""
        )
        cmd_line = f"**Comando:** `/{sanitize_pings(cmd_col)}`\n" if cmd_col else ""
        embed = card(
            "Recordatorio programado",
            f"{_check_prefix(client)}Te avisaré <t:{fire_at}:R> (<t:{fire_at}:f>).\n\n"
            f"{cmd_line}**Mensaje:** {sanitize_pings(body)}{dm_note}",
            color=ACCENT,
            footer=f"ID #{rem_id}",
        )
        await _send(interaction, embed=embed, ephemeral=True)

    @reminder_crear.autocomplete("comando")
    async def _reminder_crear_comando_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        del interaction
        return autocomplete_cooldown_commands(current)

    @reminder_group.command(
        name="comando",
        description="Te avisa cuando vuelva a estar disponible un comando o cuota.",
    )
    @app_commands.describe(
        comando="Recurso a vigilar: bump, ask, cuota de imágenes o cuota de voz (.ogg)",
        tiempo="Temporizador opcional si ya está disponible ahora (ej. 30m, 2h)",
    )
    async def reminder_comando(
        interaction: discord.Interaction,
        comando: Literal["bump", "ask", "imagen", "audio"],
        tiempo: str | None = None,
    ):
        uid = int(interaction.user.id)
        gid = int(interaction.guild_id or 0)
        if comando == "bump" and not gid:
            await _send(
                interaction,
                "El recordatorio de `/bump` solo puede programarse dentro de un servidor.",
                ephemeral=True,
            )
            return

        conn = _ensure_tables(store.db)
        active = int(
            conn.execute(
                "SELECT COUNT(*) FROM reminders WHERE user_id=? AND fired=0", (uid,)
            ).fetchone()[0]
            or 0
        )
        if active >= MAX_ACTIVE_REMINDERS:
            await _send(
                interaction,
                f"Has alcanzado el máximo de **{MAX_ACTIVE_REMINDERS}** recordatorios activos.",
                ephemeral=True,
            )
            return

        now = int(time.time())
        cmd_label = _command_quota_label(comando)
        cmd_title = _command_quota_title(comando)
        avail_title = {
            "bump": "/bump disponible",
            "ask": "/ask disponible",
            "imagen": "Cuota de imágenes disponible",
            "audio": "Cuota de voz disponible",
        }.get(comando, f"/{comando} disponible")
        next_ts, status_note = _next_command_ready(service, uid, gid or None, comando, now_ts=now)
        if next_ts is None:
            if tiempo:
                secs = parse_duration(tiempo)
                if secs is None:
                    await _send(
                        interaction,
                        "Duración opcional inválida. Usa por ejemplo `15m`, `2h` o `1h30m`.",
                        ephemeral=True,
                    )
                    return
                fire_at = now + secs
                note_text = f"Recordatorio rápido para {cmd_label}."
            else:
                embed = card(
                    avail_title,
                    f"{status_note}\n\n"
                    f"Si quieres un temporizador rápido igualmente, indica `tiempo` "
                    f"(ej. `/reminder comando comando:{comando} tiempo:2h`).",
                    color=ACCENT,
                )
                await _send(interaction, embed=embed, ephemeral=True)
                return
        else:
            fire_at = int(next_ts)
            note_text = f"Ya vuelve a estar disponible {cmd_label}."

        cid = int(getattr(interaction, "channel_id", None) or getattr(interaction.channel, "id", 0) or 0)
        cur = conn.execute(
            "INSERT INTO reminders(user_id, guild_id, channel_id, text, kind, command_name, fire_at, created_at, fired) "
            "VALUES(?, ?, ?, ?, 'command', ?, ?, ?, 0)",
            (uid, gid, cid, note_text, comando, fire_at, now),
        )
        rem_id = int(cur.lastrowid)
        dm_note = (
            "\n*Se enviará por MD; si tienes los MDs cerrados, se publicará en este canal.*"
            if gid > 0
            else ""
        )
        embed = card(
            cmd_title,
            f"{_check_prefix(client)}Te avisaré <t:{fire_at}:R> (<t:{fire_at}:f>).\n{note_text}{dm_note}",
            color=ACCENT,
            footer=f"ID #{rem_id}",
        )
        await _send(interaction, embed=embed, ephemeral=True)

    @reminder_group.command(name="listar", description="Lista tus recordatorios activos.")
    async def reminder_listar(interaction: discord.Interaction):
        uid = int(interaction.user.id)
        conn = _ensure_tables(store.db)
        rows = conn.execute(
            "SELECT id, text, kind, command_name, fire_at FROM reminders "
            "WHERE user_id=? AND fired=0 ORDER BY fire_at ASC, id ASC",
            (uid,),
        ).fetchall()
        if not rows:
            embed = card("Tus recordatorios", "No tienes recordatorios activos.", color=ACCENT)
            await _send(interaction, embed=embed, ephemeral=True)
            return

        lines: list[str] = []
        for r in rows:
            cmd_name = str(r["command_name"] or "").strip()
            snippet = sanitize_pings(r["text"])
            prefix = (
                f"{_command_quota_label(cmd_name)} · "
                if r["kind"] == "command" and cmd_name and f"/{cmd_name}" not in snippet
                else ""
            )
            if len(snippet) > 90:
                snippet = snippet[:87] + "…"
            lines.append(
                f"• `#{int(r['id'])}` · <t:{int(r['fire_at'])}:R> (<t:{int(r['fire_at'])}:t>) — "
                f"{prefix}{snippet}"
            )
        embed = card(
            "Tus recordatorios",
            "\n".join(lines),
            color=ACCENT,
            footer=f"{len(rows)}/{MAX_ACTIVE_REMINDERS} activos",
        )
        await _send(interaction, embed=embed, ephemeral=True)

    @reminder_group.command(name="borrar", description="Cancela uno de tus recordatorios activos.")
    @app_commands.describe(id="ID del recordatorio (míralo en /reminder listar)")
    async def reminder_borrar(interaction: discord.Interaction, id: int):
        uid = int(interaction.user.id)
        conn = _ensure_tables(store.db)
        cur = conn.execute(
            "DELETE FROM reminders WHERE id=? AND user_id=? AND fired=0",
            (int(id), uid),
        )
        if cur.rowcount:
            await _send(
                interaction,
                f"{_check_prefix(client)}Recordatorio `#{int(id)}` cancelado.",
                ephemeral=True,
            )
        else:
            await _send(
                interaction,
                f"No encontré un recordatorio activo con ID `#{int(id)}`.",
                ephemeral=True,
            )

    client.tree.add_command(reminder_group)

    # =======================================================================
    # 4) /afk
    # =======================================================================
    @client.tree.command(name="afk", description="Activa tu estado AFK con un motivo opcional.")
    @app_commands.describe(motivo="Motivo de tu ausencia (por defecto: Ausente)")
    async def afk_cmd(interaction: discord.Interaction, motivo: str | None = None):
        guild = getattr(interaction, "guild", None) or getattr(
            interaction.user, "guild", None
        )
        gid = int(getattr(guild, "id", 0) or getattr(interaction, "guild_id", 0) or 0)
        if gid <= 0:
            await _send(
                interaction,
                "El comando `/afk` solo funciona dentro de un servidor.",
                ephemeral=True,
            )
            return
        uid = int(interaction.user.id)
        reason = sanitize_pings(" ".join(str(motivo or "").split()))[:MAX_AFK_REASON_LEN] or "Ausente"
        now = int(time.time())
        conn = _ensure_tables(store.db)
        _touch_user(store, interaction.user)
        was_afk = (
            conn.execute(
                "SELECT 1 FROM afk_users WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            is not None
        )
        conn.execute(
            "INSERT INTO afk_users(guild_id, user_id, reason, set_at) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET reason=excluded.reason, set_at=excluded.set_at",
            (gid, uid, reason, now),
        )
        embed = card(
            "Estado AFK activado",
            f"{_check_prefix(client)}Ahora estás AFK en este servidor (<t:{now}:R>).\n**Motivo:** {reason}",
            color=ACCENT,
        )
        await _send(interaction, embed=embed, ephemeral=False)
        if isinstance(interaction.user, discord.Member):
            await _apply_afk_nick(conn, interaction.user, gid, was_afk=was_afk)

    # =======================================================================
    # 5) /roll (número 1..N o elección entre opciones separadas por |)
    # =======================================================================
    @client.tree.command(
        name="roll",
        description="Elige un número aleatorio (1..N) o una opción separada por |.",
    )
    @app_commands.describe(
        opcion="Número máximo (ej: 100) u opciones separadas por | (ej: si|no|tal vez)"
    )
    async def roll_cmd(interaction: discord.Interaction, opcion: str | None = None):
        ok, title, desc = resolve_roll(opcion)
        if not ok:
            await _send(interaction, desc, ephemeral=True)
            return
        embed = card(title, desc, color=ACCENT)
        await _send(interaction, embed=embed, ephemeral=False)

    # =======================================================================
    # 6) /say (texto plano sin embed + anonymous si/no + hasta 4 archivos <=4MB)
    # =======================================================================
    @client.tree.command(
        name="say",
        description="Envía un mensaje de texto plano a través del bot (opcionalmente anónimo y con archivos).",
    )
    @app_commands.describe(
        mensaje="Texto plano a enviar (sin embed)",
        anonymous="si = oculta quién ejecutó el comando · no = visible",
        archivo1="Archivo adjunto 1 (máx. 4 MB)",
        archivo2="Archivo adjunto 2 (máx. 4 MB)",
        archivo3="Archivo adjunto 3 (máx. 4 MB)",
        archivo4="Archivo adjunto 4 (máx. 4 MB)",
    )
    async def say_cmd(
        interaction: discord.Interaction,
        mensaje: str | None = None,
        anonymous: Literal["si", "no"] = "no",
        archivo1: discord.Attachment | None = None,
        archivo2: discord.Attachment | None = None,
        archivo3: discord.Attachment | None = None,
        archivo4: discord.Attachment | None = None,
    ):
        clean_text = sanitize_pings(str(mensaje or "").strip())[:2000]
        raw_atts = [a for a in (archivo1, archivo2, archivo3, archivo4) if a is not None]
        if not clean_text and not raw_atts:
            await _send(
                interaction,
                "Escribe un `mensaje` o adjunta al menos un archivo.",
                ephemeral=True,
            )
            return

        is_anon = str(anonymous or "no").lower() == "si"
        if len(raw_atts) > MAX_SAY_FILES:
            await _send(
                interaction,
                f"Máximo **{MAX_SAY_FILES}** archivos adjuntos por mensaje.",
                ephemeral=True,
            )
            return
        for att in raw_atts:
            size = int(getattr(att, "size", 0) or 0)
            if size > MAX_SAY_FILE_BYTES:
                fname = getattr(att, "filename", "archivo")
                await _send(
                    interaction,
                    f"El archivo `{fname}` supera el límite de **4 MB**.",
                    ephemeral=True,
                )
                return

        channel = getattr(interaction, "channel", None)
        wh = None
        if not is_anon and channel is not None:
            if hasattr(channel, "webhooks"):
                try:
                    for existing in await channel.webhooks():
                        if getattr(existing, "token", None) and getattr(existing, "name", "") in (
                            "Null Say",
                            "Null",
                        ):
                            wh = existing
                            break
                except (discord.Forbidden, discord.HTTPException):
                    wh = None
            if wh is None and hasattr(channel, "create_webhook"):
                try:
                    wh = await channel.create_webhook(name="Null Say", reason="Comando /say")
                except (discord.Forbidden, discord.HTTPException):
                    wh = None

        use_ephemeral_defer = is_anon or (wh is not None)
        resp = getattr(interaction, "response", None)
        if resp is not None and not resp.is_done():
            await resp.defer(ephemeral=use_ephemeral_defer)

        files: list[discord.File] = []
        for att in raw_atts:
            data = await att.read()
            if len(data) > MAX_SAY_FILE_BYTES:
                fname = getattr(att, "filename", "archivo")
                await interaction.followup.send(
                    f"El archivo `{fname}` supera el límite de **4 MB**.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            files.append(await att.to_file())

        send_kw: dict = {"allowed_mentions": NO_MENTIONS}
        if clean_text:
            send_kw["content"] = clean_text
        if files:
            send_kw["files"] = files

        if is_anon:
            if channel is None or not hasattr(channel, "send"):
                await interaction.followup.send(
                    "No puedo enviar el mensaje en este canal.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            try:
                await channel.send(**send_kw)
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    "No tengo permisos para enviar mensajes o archivos en este canal.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
        elif wh is not None:
            user = interaction.user
            u_name = (
                getattr(user, "display_name", None)
                or getattr(user, "global_name", None)
                or getattr(user, "name", "Usuario")
            )
            avatar_obj = getattr(user, "display_avatar", None) or getattr(user, "avatar", None)
            avatar_url = str(getattr(avatar_obj, "url", "") or "")
            wh_kw = {**send_kw, "username": str(u_name)[:80]}
            if avatar_url.startswith(("http://", "https://")):
                wh_kw["avatar_url"] = avatar_url
            try:
                await wh.send(**wh_kw)
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    "No se pudo enviar el mensaje mediante webhook.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
        else:
            # Fallback sin permiso de webhooks: responde público mostrando quién ejecutó /say
            await interaction.followup.send(**send_kw)
            return

        await interaction.followup.send(
            "Mensaje enviado.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    # =======================================================================
    # 7) /color (vista previa e info local de color HEX o RGB, 0 APIs)
    # =======================================================================
    @client.tree.command(
        name="color",
        description="Muestra un color e información completa (HEX, RGB, HSL, CMYK y contraste).",
    )
    @app_commands.describe(
        hex="Código hexadecimal, ej: f0f0f0, #f0f0f0 o #fff (opcional)",
        rgb="Valores RGB, ej: 240, 240, 240 o 240 240 240 (opcional)",
    )
    async def color_cmd(
        interaction: discord.Interaction,
        hex: str | None = None,
        rgb: str | None = None,
    ):
        ok, info = resolve_color(hex_str=hex, rgb_str=rgb)
        if not ok:
            await _send(interaction, str(info["error"]), ephemeral=True)
            return

        r, g, b = info["r"], info["g"], info["b"]
        swatch_bytes = render_color_swatch(r, g, b)
        title_suffix = " · Aleatorio" if info["is_random"] else ""
        nearest_txt = (
            f"`{info['nearest_name']}` (exacto)"
            if info["nearest_exact"]
            else f"`{info['nearest_name']}` (`{info['nearest_hex']}`)"
        )
        desc = (
            f"**HEX:** `{info['hex']}` · `0x{info['hex'][1:]}`\n"
            f"**RGB:** `rgb({r}, {g}, {b})`\n"
            f"**HSL:** `hsl({info['h']}°, {info['s_hsl']}%, {info['l_hsl']}%)`\n"
            f"**HSV:** `hsv({info['h']}°, {info['s_hsv']}%, {info['v_hsv']}%)`\n"
            f"**CMYK:** `cmyk({info['c']}%, {info['m']}%, {info['y']}%, {info['k']}%)`\n"
            f"**Decimal:** `{info['decimal']}` · **Complementario:** `{info['complementary']}`\n"
            f"**Aproximado:** {nearest_txt}\n"
            f"**Texto legible (WCAG):** `{info['contrast_text']}` (`{info['contrast_ratio']:.1f}:1`)"
        )
        embed = discord.Embed(
            title=f"Color · {info['hex']}{title_suffix}",
            description=desc,
            color=discord.Color(info["decimal"]),
        )
        embed.set_thumbnail(url="attachment://color.png")
        f = discord.File(io.BytesIO(swatch_bytes), filename="color.png")
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, file=f, allowed_mentions=NO_MENTIONS)
        else:
            await interaction.response.send_message(embed=embed, file=f, allowed_mentions=NO_MENTIONS)


MAX_ROLL_NUMBER = 1_000_000_000
MAX_SAY_FILES = 4
MAX_SAY_FILE_BYTES = 4 * 1024 * 1024
ROLL_DICE_EMOJI = "<a:roll_dice:1587193641036685433>"


def resolve_roll(raw: str | None) -> tuple[bool, str, str]:
    """Resuelve `/roll`: vacío -> 1..100, entero N -> 1..N, o `a|b|c` -> elección aleatoria."""
    text = str(raw or "").strip()
    if not text:
        n = 100
        pick = random.randint(1, n)
        return True, f"{ROLL_DICE_EMOJI} Roll", f"Resultado (1–{n}): **{pick}**"
    if "|" in text:
        opts = [sanitize_pings(" ".join(p.split()))[:200] for p in text.split("|")]
        opts = [o for o in opts if o]
        if len(opts) < 2:
            return (
                False,
                "Roll",
                "Escribe al menos 2 opciones separadas por `|` (ej: `/roll si|no|tal vez`).",
            )
        pick = random.choice(opts)
        return True, f"{ROLL_DICE_EMOJI} Roll", f"Opciones: {', '.join(opts)}\nElegido: **{pick}**"
    if re.fullmatch(r"[+-]?\d+", text):
        n = int(text)
        if n < 1:
            return False, "Roll", "El número debe ser mayor o igual a **1**."
        if n > MAX_ROLL_NUMBER:
            return False, "Roll", f"El número máximo permitido es **{MAX_ROLL_NUMBER:,}**."
        pick = random.randint(1, n)
        return True, f"{ROLL_DICE_EMOJI} Roll", f"Resultado (1–{n}): **{pick}**"
    return (
        False,
        "Roll",
        "Usa un número (ej: `/roll 20`) o varias opciones separadas por `|` (ej: `/roll si|no|tal vez`).",
    )


_OFFLINE_COLOR_NAMES: tuple[tuple[str, int, int, int], ...] = (
    ("Black", 0, 0, 0),
    ("White", 255, 255, 255),
    ("WhiteSmoke", 245, 245, 245),
    ("Gainsboro", 220, 220, 220),
    ("LightGray", 211, 211, 211),
    ("Silver", 192, 192, 192),
    ("DarkGray", 169, 169, 169),
    ("Gray", 128, 128, 128),
    ("DimGray", 105, 105, 105),
    ("Charcoal", 54, 69, 79),
    ("Red", 255, 0, 0),
    ("Crimson", 220, 20, 60),
    ("FireBrick", 178, 34, 34),
    ("DarkRed", 139, 0, 0),
    ("Coral", 255, 127, 80),
    ("Tomato", 255, 99, 71),
    ("Salmon", 250, 128, 114),
    ("OrangeRed", 255, 69, 0),
    ("DarkOrange", 255, 140, 0),
    ("Orange", 255, 165, 0),
    ("Gold", 255, 215, 0),
    ("Yellow", 255, 255, 0),
    ("Khaki", 240, 230, 140),
    ("Ivory", 255, 255, 240),
    ("Beige", 245, 245, 220),
    ("Tan", 210, 180, 140),
    ("Sienna", 160, 82, 45),
    ("SaddleBrown", 139, 69, 19),
    ("Brown", 165, 42, 42),
    ("Lime", 0, 255, 0),
    ("LimeGreen", 50, 205, 50),
    ("Green", 0, 128, 0),
    ("ForestGreen", 34, 139, 34),
    ("DarkGreen", 0, 100, 0),
    ("Olive", 128, 128, 0),
    ("SeaGreen", 46, 139, 87),
    ("MediumSpringGreen", 0, 250, 154),
    ("MintCream", 245, 255, 250),
    ("Cyan", 0, 255, 255),
    ("Turquoise", 64, 224, 208),
    ("Teal", 0, 128, 128),
    ("DarkCyan", 0, 139, 139),
    ("SkyBlue", 135, 206, 235),
    ("DeepSkyBlue", 0, 191, 255),
    ("DodgerBlue", 30, 144, 255),
    ("CornflowerBlue", 100, 149, 237),
    ("RoyalBlue", 65, 105, 225),
    ("Blue", 0, 0, 255),
    ("MediumBlue", 0, 0, 205),
    ("DarkBlue", 0, 0, 139),
    ("Navy", 0, 0, 128),
    ("MidnightBlue", 25, 25, 112),
    ("SteelBlue", 70, 130, 180),
    ("SlateBlue", 106, 90, 205),
    ("Indigo", 75, 0, 130),
    ("BlueViolet", 138, 43, 226),
    ("Purple", 128, 0, 128),
    ("DarkViolet", 148, 0, 211),
    ("MediumOrchid", 186, 85, 211),
    ("Violet", 238, 130, 238),
    ("Lavender", 230, 230, 250),
    ("Magenta", 255, 0, 255),
    ("DeepPink", 255, 20, 147),
    ("HotPink", 255, 105, 180),
    ("Pink", 255, 192, 203),
    ("LightPink", 255, 182, 193),
    ("Maroon", 128, 0, 0),
    ("Blurple", 88, 101, 242),
)


def _srgb_luminance(r: int, g: int, b: int) -> float:
    def _lin(ch: int) -> float:
        s = ch / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def resolve_color(
    *,
    hex_str: str | None = None,
    rgb_str: str | None = None,
) -> tuple[bool, dict]:
    """Resuelve un color desde HEX o RGB (o aleatorio si ambos vacíos) 100% offline."""
    raw_hex = str(hex_str or "").strip()
    raw_rgb = str(rgb_str or "").strip()
    is_random = False

    if raw_hex:
        cleaned = raw_hex
        if cleaned.startswith("#"):
            cleaned = cleaned[1:]
        elif cleaned.lower().startswith("0x"):
            cleaned = cleaned[2:]
        if len(cleaned) == 3 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
            cleaned = "".join(c * 2 for c in cleaned)
        if len(cleaned) != 6 or not all(c in "0123456789abcdefABCDEF" for c in cleaned):
            return (
                False,
                {"error": "HEX inválido. Ejemplos válidos: `f0f0f0`, `#f0f0f0`, `#fff` o `0x5865F2`."},
            )
        val = int(cleaned, 16)
        r, g, b = (val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF
    elif raw_rgb:
        cleaned = re.sub(r"(?i)^rgba?\s*\(|\)$", "", raw_rgb).strip()
        parts = [p for p in re.split(r"[\s,;]+", cleaned) if p]
        if len(parts) != 3 or not all(re.fullmatch(r"\d{1,3}", p) for p in parts):
            return (
                False,
                {"error": "RGB inválido. Usa 3 números entre 0 y 255, ej: `240, 240, 240` o `88 101 242`."},
            )
        r, g, b = (int(p) for p in parts)
        if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
            return (
                False,
                {"error": "Cada canal RGB debe estar entre `0` y `255`."},
            )
    else:
        is_random = True
        r, g, b = random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)

    decimal = (r << 16) | (g << 8) | b
    hex_code = f"#{r:02X}{g:02X}{b:02X}"
    comp_hex = f"#{255 - r:02X}{255 - g:02X}{255 - b:02X}"

    h_hls, l_hls, s_hls = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    _, s_hsv, v_hsv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)

    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    k = 1.0 - max(rf, gf, bf)
    if k >= 1.0:
        c = m = y = 0.0
    else:
        c = (1.0 - rf - k) / (1.0 - k)
        m = (1.0 - gf - k) / (1.0 - k)
        y = (1.0 - bf - k) / (1.0 - k)

    lum = _srgb_luminance(r, g, b)
    ratio_black = (lum + 0.05) / 0.05
    ratio_white = 1.05 / (lum + 0.05)
    if ratio_black >= ratio_white:
        contrast_text = "#000000"
        contrast_ratio = ratio_black
    else:
        contrast_text = "#FFFFFF"
        contrast_ratio = ratio_white

    best_name, best_r, best_g, best_b = min(
        _OFFLINE_COLOR_NAMES,
        key=lambda item: (item[1] - r) ** 2 + (item[2] - g) ** 2 + (item[3] - b) ** 2,
    )
    best_dist = (best_r - r) ** 2 + (best_g - g) ** 2 + (best_b - b) ** 2

    return True, {
        "r": r,
        "g": g,
        "b": b,
        "hex": hex_code,
        "decimal": decimal,
        "complementary": comp_hex,
        "h": int(round(h_hls * 360)) % 360,
        "s_hsl": int(round(s_hls * 100)),
        "l_hsl": int(round(l_hls * 100)),
        "s_hsv": int(round(s_hsv * 100)),
        "v_hsv": int(round(v_hsv * 100)),
        "c": int(round(c * 100)),
        "m": int(round(m * 100)),
        "y": int(round(y * 100)),
        "k": int(round(k * 100)),
        "contrast_text": contrast_text,
        "contrast_ratio": contrast_ratio,
        "nearest_name": best_name,
        "nearest_hex": f"#{best_r:02X}{best_g:02X}{best_b:02X}",
        "nearest_exact": best_dist == 0,
        "is_random": is_random,
    }


def render_color_swatch(r: int, g: int, b: int, *, size: int = 96) -> bytes:
    """Genera una muestra cuadrada PNG limpia del color con borde sutil de 1px."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (size, size), (int(r), int(g), int(b)))
    draw = ImageDraw.Draw(img)
    border = (200, 200, 205) if (r + g + b) > 380 else (60, 60, 68)
    draw.rectangle([0, 0, size - 1, size - 1], outline=border, width=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


__all__ = [
    "ALLOWED_TAG_MEDIA_EXTS",
    "COOLDOWN_COMMAND_CHOICES",
    "DEFAULT_BOT_IDS",
    "DEFAULT_COOLDOWN_MINUTES",
    "DISBOARD_BOT_ID",
    "MAX_ACTIVE_REMINDERS",
    "MAX_GLOBAL_TAGS_PER_USER",
    "MAX_GLOBAL_TAG_MEDIA_URLS",
    "MAX_ROLL_NUMBER",
    "MAX_SAY_FILES",
    "MAX_SAY_FILE_BYTES",
    "MAX_TAG_MEDIA_BYTES",
    "MAX_TAG_MEDIA_FILES",
    "TagListView",
    "TagScopeSwitchView",
    "autocomplete_cooldown_commands",
    "bump_leaderboard",
    "community_background_tick",
    "guild_allows_global_tags",
    "handle_afk_message",
    "handle_bump_message",
    "init_community_tables",
    "is_allowed_global_media_url",
    "is_bump_success_text",
    "moderate_tag_content",
    "normalize_cooldown_command",
    "normalize_tag_name",
    "parse_duration",
    "render_color_swatch",
    "resolve_color",
    "resolve_command_cooldown_seconds",
    "resolve_roll",
    "register_community_commands",
    "sanitize_pings",
    "set_guild_global_tags",
    "validate_and_save_tag_media",
    "validate_global_tag_links",
]
