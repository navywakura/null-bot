"""Módulo de moderación del servidor, AutoMod IA, análisis de canal y registro de auditoría avanzado.

Exporta:
- `init_mod_tables(db)`
- `check_mod_hierarchy(guild, actor, target, bot_member)`
- `register_mod_audit_commands(client)`
- 15 hooks de auditoría avanzada (`audit_*`)
- `handle_automod_message(bot, message)`
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Iterable, Literal

import discord
import httpx
from discord import app_commands

from . import community, i18n_runtime, moderation
from .llm import strip_tool_markup
from .present import ACCENT, card, format_for_discord
from .progress import run_cancelable_work

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
MAX_TIMEOUT_SECONDS = 28 * 86400  # Límite máximo oficial de Discord (28 días)
AUTOMOD_TIMEOUT_SECONDS = 10 * 60
AUTOMOD_AI_TIMEOUT = 4.0
AUTOMOD_DELETED_TTL_SECONDS = 30.0

NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_ANALYZE_MODELS = (
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "qwen/qwen4-35b-a3b",
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
)
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_ANALYZE_MODELS = (
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
)

_MENTION_ID_RE = re.compile(r"<@!?(\d+)>")
_EVERYONE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_DISCORD_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[A-Za-z0-9-]+",
    re.IGNORECASE,
)
_SCAM_PHISHING_RE = re.compile(
    r"(?:"
    r"free\s+nitro|nitro\s+gratis|claim\s+(?:your\s+)?nitro|discord[-\s]?gift|"
    r"steam\s+gift\s+(?:50|20|100)|steamcommunity\.(?:ru|xyz|click|top)|"
    r"discordapp\.(?:ru|xyz|click|gift|shop)|"
    r"airdrop\s+(?:crypto|usdt|eth|btc|sol)|"
    r"wallet\s+connect.*claim|send\s+\d+\s*(?:btc|eth|usdt)\s+get|"
    r"doxx?(?:ed|ing)?\s+(?:ip|address|direcci[oó]n)"
    r")",
    re.IGNORECASE,
)
_REPEAT_CHAR_RE = re.compile(r"(.)\1{14,}", re.DOTALL)
_SENSITIVE_SUSPICIOUS_RE = re.compile(
    r"(?:"
    r"idiota|imb[eé]cil|est[uú]pid[oa]|basura|mu[eé]rete|m[aá]tate|kill\s+yourself|kys|"
    r"scam|phishing|hack|dox|ip\s*\d{1,3}\.\d{1,3}|raid|spam|estafa|"
    r"puta|puto|mierda|cabr[oó]n|gilipollas|hijo\s+de\s+puta|fuck|bitch|slut|whore|nigger|faggot"
    r")",
    re.IGNORECASE,
)

_ACTION_LABELS = {
    "ban": "Baneo",
    "unban": "Desbaneo",
    "kick": "Expulsión",
    "timeout": "Aislamiento",
    "untimeout": "Fin de aislamiento",
    "warn": "Advertencia",
    "clearwarnings": "Limpieza de advertencias",
    "purge": "Limpieza de mensajes",
    "slowmode": "Modo lento",
    "lock": "Bloqueo de canal",
    "unlock": "Desbloqueo de canal",
    "automod_timeout": "AutoMod · Aislamiento 10m",
    "automod_delete": "AutoMod · Borrado",
    "automod_alert": "AutoMod · Aviso",
}

_PERM_LABELS_ES = {
    "administrator": "Administrador",
    "ban_members": "Banear miembros",
    "kick_members": "Expulsar miembros",
    "moderate_members": "Aislar miembros",
    "manage_guild": "Gestionar servidor",
    "manage_channels": "Gestionar canales",
    "manage_roles": "Gestionar roles",
    "manage_messages": "Gestionar mensajes",
    "manage_webhooks": "Gestionar webhooks",
    "manage_nicknames": "Gestionar apodos",
    "manage_threads": "Gestionar hilos",
    "mention_everyone": "Mencionar a todos",
    "view_channel": "Ver canal",
    "view_audit_log": "Ver registro de auditoría",
    "send_messages": "Enviar mensajes",
    "send_messages_in_threads": "Enviar mensajes en hilos",
    "embed_links": "Insertar enlaces",
    "attach_files": "Adjuntar archivos",
    "add_reactions": "Añadir reacciones",
    "read_message_history": "Leer historial de mensajes",
    "connect": "Conectar a voz",
    "speak": "Hablar en voz",
    "mute_members": "Silenciar miembros",
    "deafen_members": "Ensordecer miembros",
    "move_members": "Mover miembros",
    "create_instant_invite": "Crear invitaciones",
}

_CHANNEL_TYPE_ES = {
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

_MOD_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS mod_cases(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT DEFAULT '',
    duration_seconds INTEGER DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS mod_cases_guild_created ON mod_cases(guild_id, created_at);

CREATE TABLE IF NOT EXISTS mod_warnings(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS mod_warnings_guild_user ON mod_warnings(guild_id, user_id);

CREATE TABLE IF NOT EXISTS audit_log_configs(
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER DEFAULT 0,
    channel_id INTEGER DEFAULT 0,
    log_messages INTEGER DEFAULT 1,
    log_members INTEGER DEFAULT 1,
    log_channels INTEGER DEFAULT 1,
    log_roles INTEGER DEFAULT 1,
    log_voice INTEGER DEFAULT 1,
    log_mod INTEGER DEFAULT 1,
    updated_at INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS automod_configs(
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER DEFAULT 0,
    sensitivity TEXT DEFAULT 'media',
    action TEXT DEFAULT 'avisar',
    alert_channel_id INTEGER DEFAULT 0,
    updated_at INTEGER DEFAULT 0
);
"""


# ---------------------------------------------------------------------------
# Base de datos (idempotente) y helpers CRUD
# ---------------------------------------------------------------------------


def _raw_db(db_or_store) -> sqlite3.Connection:
    return getattr(db_or_store, "db", db_or_store)


def init_mod_tables(db) -> None:
    """Crea idempotentemente las tablas de moderación, auditoría y AutoMod en SQLite."""
    conn = _raw_db(db)
    conn.executescript(_MOD_SCHEMA_SQL)


def _ensure_tables(db) -> sqlite3.Connection:
    conn = _raw_db(db)
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='automod_configs'"
    ).fetchone()
    if row is None:
        init_mod_tables(conn)
    return conn


def _record_case(
    db,
    guild_id: int,
    action: str,
    target_id: int,
    moderator_id: int,
    *,
    reason: str = "",
    duration_seconds: int = 0,
    now_ts: int | None = None,
) -> int:
    conn = _ensure_tables(db)
    ts = int(time.time()) if now_ts is None else int(now_ts)
    clean_reason = " ".join(str(reason or "").split())[:500]
    cur = conn.execute(
        "INSERT INTO mod_cases(guild_id, action, target_id, moderator_id, reason, duration_seconds, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (
            int(guild_id),
            str(action),
            int(target_id),
            int(moderator_id),
            clean_reason,
            max(0, int(duration_seconds or 0)),
            ts,
        ),
    )
    return int(cur.lastrowid or 0)


def _add_warning(
    db,
    guild_id: int,
    user_id: int,
    moderator_id: int,
    reason: str,
    *,
    now_ts: int | None = None,
) -> tuple[int, int]:
    """Inserta una advertencia y devuelve `(warning_id, total_warnings)`."""
    conn = _ensure_tables(db)
    ts = int(time.time()) if now_ts is None else int(now_ts)
    clean_reason = " ".join(str(reason or "").split())[:500]
    cur = conn.execute(
        "INSERT INTO mod_warnings(guild_id, user_id, moderator_id, reason, created_at) "
        "VALUES(?, ?, ?, ?, ?)",
        (int(guild_id), int(user_id), int(moderator_id), clean_reason, ts),
    )
    total = int(
        conn.execute(
            "SELECT COUNT(*) FROM mod_warnings WHERE guild_id=? AND user_id=?",
            (int(guild_id), int(user_id)),
        ).fetchone()[0]
        or 0
    )
    return int(cur.lastrowid or 0), total


def _list_warnings(db, guild_id: int, user_id: int, *, limit: int = 20) -> list[dict]:
    conn = _ensure_tables(db)
    rows = conn.execute(
        "SELECT id, guild_id, user_id, moderator_id, reason, created_at FROM mod_warnings "
        "WHERE guild_id=? AND user_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
        (int(guild_id), int(user_id), int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]


def _clear_warnings(db, guild_id: int, user_id: int) -> int:
    conn = _ensure_tables(db)
    cur = conn.execute(
        "DELETE FROM mod_warnings WHERE guild_id=? AND user_id=?",
        (int(guild_id), int(user_id)),
    )
    return int(cur.rowcount or 0)


def _list_cases(
    db,
    guild_id: int,
    *,
    target_id: int | None = None,
    limit: int = 15,
) -> list[dict]:
    conn = _ensure_tables(db)
    if target_id is not None:
        rows = conn.execute(
            "SELECT id, guild_id, action, target_id, moderator_id, reason, duration_seconds, created_at "
            "FROM mod_cases WHERE guild_id=? AND target_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(guild_id), int(target_id), int(limit)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, guild_id, action, target_id, moderator_id, reason, duration_seconds, created_at "
            "FROM mod_cases WHERE guild_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(guild_id), int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def get_audit_log_config(db, guild_id: int) -> dict | None:
    conn = _ensure_tables(db)
    row = conn.execute(
        "SELECT * FROM audit_log_configs WHERE guild_id=?", (int(guild_id),)
    ).fetchone()
    return dict(row) if row else None


def upsert_audit_log_config(db, guild_id: int, **fields) -> dict:
    conn = _ensure_tables(db)
    gid = int(guild_id)
    now = int(time.time())
    allowed = {
        "enabled",
        "channel_id",
        "log_messages",
        "log_members",
        "log_channels",
        "log_roles",
        "log_voice",
        "log_mod",
    }
    clean = {k: int(v) for k, v in fields.items() if k in allowed and v is not None}
    conn.execute(
        "INSERT OR IGNORE INTO audit_log_configs(guild_id, updated_at) VALUES(?, ?)",
        (gid, now),
    )
    if clean:
        clean["updated_at"] = now
        sets = ", ".join(f"{k}=?" for k in clean)
        conn.execute(
            f"UPDATE audit_log_configs SET {sets} WHERE guild_id=?",
            (*clean.values(), gid),
        )
    return get_audit_log_config(conn, gid) or {}


def get_automod_config(db, guild_id: int) -> dict | None:
    conn = _ensure_tables(db)
    row = conn.execute(
        "SELECT * FROM automod_configs WHERE guild_id=?", (int(guild_id),)
    ).fetchone()
    return dict(row) if row else None


def upsert_automod_config(db, guild_id: int, **fields) -> dict:
    conn = _ensure_tables(db)
    gid = int(guild_id)
    now = int(time.time())
    allowed = {"enabled", "sensitivity", "action", "alert_channel_id"}
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    conn.execute(
        "INSERT OR IGNORE INTO automod_configs(guild_id, updated_at) VALUES(?, ?)",
        (gid, now),
    )
    if clean:
        clean["updated_at"] = now
        sets = ", ".join(f"{k}=?" for k in clean)
        conn.execute(
            f"UPDATE automod_configs SET {sets} WHERE guild_id=?",
            (*clean.values(), gid),
        )
    return get_automod_config(conn, gid) or {}


# ---------------------------------------------------------------------------
# Utilidades de formato, sanitización y jerarquía de roles
# ---------------------------------------------------------------------------


def sanitize_text(text: str, *, max_len: int | None = None) -> str:
    """Neutraliza menciones masivas (`@everyone`, `@here`) y menciones de rol (`<@&id>`)."""
    out = _EVERYONE_RE.sub(lambda m: f"@\u200b{m.group(1)}", str(text or ""))
    out = _ROLE_MENTION_RE.sub(lambda m: f"<@\u200b&{m.group(1)}>", out)
    if max_len is not None and len(out) > max_len:
        out = out[: max(1, max_len - 1)] + "…"
    return out


def _fmt_duration(seconds: int) -> str:
    sec = max(0, int(seconds or 0))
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
    if rem_s and not days:
        parts.append(f"{rem_s}s")
    return " ".join(parts[:3]) or "0s"


def _fmt_perm_name(flag: str) -> str:
    return _PERM_LABELS_ES.get(flag, flag.replace("_", " ").capitalize())


def _user_label(user_obj) -> str:
    if user_obj is None:
        return "Usuario desconocido"
    name = (
        getattr(user_obj, "display_name", None)
        or getattr(user_obj, "global_name", None)
        or getattr(user_obj, "name", None)
        or f"ID {getattr(user_obj, 'id', '?')}"
    )
    return sanitize_text(" ".join(str(name).split()), max_len=80)


def _check_prefix(client) -> str:
    icons = getattr(client, "icons", None) or {}
    chk = icons.get("check")
    return f"{chk} " if chk else ""


def _role_gte(role_a, role_b) -> bool:
    """Devuelve True si `role_a` tiene jerarquía mayor o igual que `role_b`."""
    if role_a is None or role_b is None:
        return False
    if isinstance(role_a, discord.Role) and isinstance(role_b, discord.Role):
        return role_a >= role_b
    pos_a = getattr(role_a, "position", None)
    pos_b = getattr(role_b, "position", None)
    if pos_a is not None and pos_b is not None:
        return int(pos_a) >= int(pos_b)
    try:
        return bool(role_a >= role_b)
    except TypeError:
        return False


def check_mod_hierarchy(guild, actor, target, bot_member) -> str | None:
    """Valida jerarquía de roles y protecciones antes de moderar a `target`.

    Bloquea:
    - Actuar sobre uno mismo.
    - Actuar sobre el propietario del servidor.
    - Actuar sobre el propio bot.
    - Actuar sobre un usuario cuyo `top_role >= actor.top_role` (salvo que `actor` sea propietario).
    - Actuar sobre un usuario cuyo `top_role >= bot_member.top_role`.

    Devuelve un mensaje de error en español si está bloqueado, o `None` si está permitido.
    """
    if target is None or actor is None:
        return "No se pudo verificar el usuario objetivo."

    actor_id = int(getattr(actor, "id", 0) or 0)
    target_id = int(getattr(target, "id", 0) or 0)
    owner_id = int(getattr(guild, "owner_id", 0) or 0) if guild is not None else 0

    if bot_member is None and guild is not None:
        bot_member = getattr(guild, "me", None)
    bot_id = int(getattr(bot_member, "id", 0) or 0) if bot_member is not None else 0

    if actor_id and target_id == actor_id:
        return "No puedes aplicar una acción de moderación sobre ti mismo."
    if owner_id and target_id == owner_id:
        return "No se puede moderar al propietario del servidor."
    if bot_id and target_id == bot_id:
        return "No puedo aplicar acciones de moderación sobre mí mismo."

    target_top = getattr(target, "top_role", None)
    actor_top = getattr(actor, "top_role", None)
    bot_top = getattr(bot_member, "top_role", None) if bot_member is not None else None

    actor_is_owner = bool(owner_id and actor_id == owner_id)
    if not actor_is_owner and target_top is not None and actor_top is not None:
        if _role_gte(target_top, actor_top):
            return "No puedes moderar a un miembro con un rol igual o superior al tuyo."

    if bot_member is not None and target_top is not None and bot_top is not None:
        if _role_gte(target_top, bot_top):
            return "No tengo suficiente jerarquía de roles para moderar a ese miembro."

    return None


def _has_guild_perm(interaction, *perm_names: str) -> bool:
    """Comprueba permisos de Discord en tiempo de ejecución (propietario/admin o permiso específico)."""
    guild = getattr(interaction, "guild", None)
    user = getattr(interaction, "user", None)
    if guild is None or user is None:
        return False
    owner_id = int(getattr(guild, "owner_id", 0) or 0)
    uid = int(getattr(user, "id", 0) or 0)
    if owner_id and uid == owner_id:
        return True
    perms = getattr(user, "guild_permissions", None)
    if perms is None:
        return False
    if getattr(perms, "administrator", False):
        return True
    return any(bool(getattr(perms, p, False)) for p in perm_names)


def _bot_member_for(guild, client):
    if guild is None:
        return None
    me = getattr(guild, "me", None)
    if me is not None:
        return me
    bot_user = getattr(client, "user", None)
    if bot_user is not None and callable(getattr(guild, "get_member", None)):
        return guild.get_member(bot_user.id)
    return None


def _bot_has_perm(bot_member, *perm_names: str) -> bool:
    if bot_member is None:
        return True
    perms = getattr(bot_member, "guild_permissions", None)
    if perms is None:
        return True
    if getattr(perms, "administrator", False):
        return True
    return any(bool(getattr(perms, p, False)) for p in perm_names)


async def _try_defer(interaction, *, ephemeral: bool = False) -> bool:
    resp = getattr(interaction, "response", None)
    defer_fn = getattr(resp, "defer", None)
    edit_fn = getattr(interaction, "edit_original_response", None)
    if callable(defer_fn) and callable(edit_fn):
        try:
            await defer_fn(ephemeral=ephemeral, thinking=True)
            return True
        except Exception:
            return False
    return False


async def _send(
    interaction,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    ephemeral: bool = False,
    deferred: bool = False,
    clear_view: bool = False,
) -> None:
    if deferred:
        kw = {
            "content": content,
            "embed": embed,
            "allowed_mentions": NO_MENTIONS,
        }
        if clear_view:
            kw["view"] = None
        await interaction.edit_original_response(**kw)
        return
    if embed is not None and content:
        await interaction.response.send_message(
            content, embed=embed, ephemeral=ephemeral, allowed_mentions=NO_MENTIONS
        )
    elif embed is not None:
        await interaction.response.send_message(
            embed=embed, ephemeral=ephemeral, allowed_mentions=NO_MENTIONS
        )
    else:
        await interaction.response.send_message(
            content or "", ephemeral=ephemeral, allowed_mentions=NO_MENTIONS
        )


def _mod_embed(title: str, description: str, *, footer: str | None = None) -> discord.Embed:
    emb = card(title, sanitize_text(description, max_len=4096), color=ACCENT, footer=footer)
    emb.timestamp = datetime.now(timezone.utc)
    return emb


def _audit_embed(
    title: str,
    description: str = "",
    *,
    fields: list[tuple[str, str, bool]] | None = None,
    footer: str | None = None,
) -> discord.Embed:
    emb = discord.Embed(
        title=title[:256],
        description=sanitize_text(description, max_len=4096) if description else None,
        color=ACCENT,
        timestamp=datetime.now(timezone.utc),
    )
    for name, value, inline in fields or ():
        clean_val = sanitize_text(str(value or "—"), max_len=1024) or "—"
        emb.add_field(name=str(name)[:256], value=clean_val, inline=inline)
    if footer:
        emb.set_footer(text=str(footer)[:1024])
    return emb


async def _try_dm_user(user_obj, embed: discord.Embed, *, lang: str = "es") -> bool:
    send_fn = getattr(user_obj, "send", None)
    if not callable(send_fn):
        return False
    i18n_runtime.localize_embed(lang, embed)
    try:
        await send_fn(embed=embed, allowed_mentions=NO_MENTIONS)
        return True
    except Exception:
        return False


def _audit_reason(actor, motivo: str | None) -> str:
    who = _user_label(actor)
    aid = getattr(actor, "id", 0)
    base = f"Por {who} ({aid})"
    if motivo:
        return f"{base}: {' '.join(str(motivo).split())}"[:512]
    return base[:512]


# ---------------------------------------------------------------------------
# Registro de auditoría: resolución segura de canal y envío
# ---------------------------------------------------------------------------


def _store_db_from_bot(bot):
    store = getattr(getattr(bot, "service", None), "store", None)
    return getattr(store, "db", None)


def _guild_lang_from_bot(bot, guild_id: int | None) -> str:
    if not guild_id:
        return "es"
    store = getattr(getattr(bot, "service", None), "store", None)
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            return i18n_runtime.normalize_lang(fn(int(guild_id)))
        except Exception:
            return "es"
    return "es"


def _resolve_guild_channel(guild, channel_id: int):
    """Resuelve un canal estrictamente dentro de `guild` (jamás cruza servidores)."""
    cid = int(channel_id or 0)
    if guild is None or cid <= 0:
        return None
    gid = int(getattr(guild, "id", 0) or 0)
    ch = None
    getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
    if callable(getter):
        ch = getter(cid)
    if ch is None:
        return None
    ch_guild = getattr(ch, "guild", None)
    if ch_guild is not None and int(getattr(ch_guild, "id", 0) or 0) != gid:
        return None
    return ch


def _get_audit_channel(bot, guild, category_col: str):
    if guild is None:
        return None
    gid = int(getattr(guild, "id", 0) or 0)
    if gid <= 0:
        return None
    db = _store_db_from_bot(bot)
    if db is None:
        return None
    cfg = get_audit_log_config(db, gid)
    if not cfg or not int(cfg.get("enabled") or 0):
        return None
    if not int(cfg.get(category_col) or 0):
        return None
    return _resolve_guild_channel(guild, int(cfg.get("channel_id") or 0))


async def _send_audit(bot, guild, category_col: str, embed: discord.Embed) -> bool:
    try:
        ch = _get_audit_channel(bot, guild, category_col)
        if ch is None:
            return False
        send_fn = getattr(ch, "send", None)
        if not callable(send_fn):
            return False
        lang = _guild_lang_from_bot(bot, getattr(guild, "id", None))
        i18n_runtime.localize_embed(lang, embed)
        await send_fn(embed=embed, allowed_mentions=NO_MENTIONS)
        return True
    except Exception:
        log.debug("audit_log_send_failed category=%s", category_col, exc_info=True)
        return False


async def _emit_mod_audit(
    client,
    guild,
    *,
    case_id: int,
    action: str,
    target_text: str,
    moderator,
    reason: str = "",
    duration_seconds: int = 0,
    extra: str = "",
) -> bool:
    label = _ACTION_LABELS.get(action, action)
    mod_mention = f"<@{getattr(moderator, 'id', 0)}>" if getattr(moderator, "id", None) else "Sistema"
    fields: list[tuple[str, str, bool]] = [
        ("Objetivo", target_text, True),
        ("Moderador", f"{mod_mention} ({_user_label(moderator)})", True),
    ]
    if duration_seconds > 0:
        fields.append(("Duración", _fmt_duration(duration_seconds), True))
    if reason:
        fields.append(("Motivo", reason[:500], False))
    if extra:
        fields.append(("Detalle", extra[:500], False))
    emb = _audit_embed(
        f"Moderación · {label}",
        fields=fields,
        footer=f"Caso #{case_id}" if case_id else "Moderación",
    )
    return await _send_audit(client, guild, "log_mod", emb)


# ---------------------------------------------------------------------------
# Differs puros y testeables para Auditoría Avanzada
# ---------------------------------------------------------------------------


def _overwrite_to_dict(ow) -> dict[str, bool | None]:
    """Extrae `{perm_name: True|False|None}` de un `discord.PermissionOverwrite` o dict/mock."""
    if ow is None:
        return {}
    if isinstance(ow, dict):
        return {str(k): v for k, v in ow.items()}
    if isinstance(ow, discord.PermissionOverwrite):
        return {k: v for k, v in ow}
    if callable(getattr(ow, "__iter__", None)):
        try:
            items = dict(ow)
            if items:
                return {str(k): v for k, v in items.items()}
        except (TypeError, ValueError):
            pass
    out: dict[str, bool | None] = {}
    for flag in discord.Permissions.VALID_FLAGS:
        if hasattr(ow, flag):
            out[flag] = getattr(ow, flag)
    return out


def _state_label(val: bool | None) -> str:
    if val is True:
        return "Permitido"
    if val is False:
        return "Denegado"
    return "Heredado"


def _overwrite_target_label(target) -> str:
    tid = getattr(target, "id", None)
    name = sanitize_text(str(getattr(target, "name", None) or getattr(target, "display_name", "") or ""))
    is_role = isinstance(target, discord.Role) or hasattr(target, "permissions")
    if is_role:
        return f"Rol `{name or tid}`"
    if tid:
        return f"Miembro <@{tid}> (`{name or tid}`)"
    return f"`{name or 'desconocido'}`"


def diff_channel_changes(before, after) -> list[str]:
    """Calcula diferencias exactas de nombre, tema, modo lento, NSFW, categoría y overwrites."""
    changes: list[str] = []

    b_name = getattr(before, "name", None)
    a_name = getattr(after, "name", None)
    if b_name != a_name:
        changes.append(f"• **Nombre:** `{sanitize_text(b_name, max_len=80)}` → `{sanitize_text(a_name, max_len=80)}`")

    b_topic = getattr(before, "topic", None) or ""
    a_topic = getattr(after, "topic", None) or ""
    if b_topic != a_topic:
        changes.append(
            f"• **Tema:** `{sanitize_text(b_topic or 'Sin tema', max_len=140)}` → "
            f"`{sanitize_text(a_topic or 'Sin tema', max_len=140)}`"
        )

    b_slow = int(getattr(before, "slowmode_delay", 0) or 0)
    a_slow = int(getattr(after, "slowmode_delay", 0) or 0)
    if b_slow != a_slow:
        changes.append(f"• **Modo lento:** `{_fmt_duration(b_slow)}` → `{_fmt_duration(a_slow)}`")

    b_nsfw = bool(getattr(before, "nsfw", False))
    a_nsfw = bool(getattr(after, "nsfw", False))
    if b_nsfw != a_nsfw:
        changes.append(f"• **NSFW:** `{'Sí' if b_nsfw else 'No'}` → `{'Sí' if a_nsfw else 'No'}`")

    b_cat = getattr(before, "category", None)
    a_cat = getattr(after, "category", None)
    b_cat_id = getattr(b_cat, "id", None) if b_cat is not None else getattr(before, "category_id", None)
    a_cat_id = getattr(a_cat, "id", None) if a_cat is not None else getattr(after, "category_id", None)
    if b_cat_id != a_cat_id:
        b_cat_name = getattr(b_cat, "name", None) or ("Sin categoría" if not b_cat_id else f"ID {b_cat_id}")
        a_cat_name = getattr(a_cat, "name", None) or ("Sin categoría" if not a_cat_id else f"ID {a_cat_id}")
        changes.append(
            f"• **Categoría:** `{sanitize_text(b_cat_name, max_len=60)}` → "
            f"`{sanitize_text(a_cat_name, max_len=60)}`"
        )

    # Diff exacto de permisos sobrescritos (overwrites) por rol/miembro
    b_ows = getattr(before, "overwrites", None) or {}
    a_ows = getattr(after, "overwrites", None) or {}
    b_map = {int(getattr(t, "id", id(t))): (t, _overwrite_to_dict(ow)) for t, ow in b_ows.items()}
    a_map = {int(getattr(t, "id", id(t))): (t, _overwrite_to_dict(ow)) for t, ow in a_ows.items()}

    all_tids = list(dict.fromkeys([*b_map.keys(), *a_map.keys()]))
    for tid in all_tids:
        in_b = tid in b_map
        in_a = tid in a_map
        if not in_b and in_a:
            target, a_dict = a_map[tid]
            set_flags = [
                f"{'+' if v else '-'} {_fmt_perm_name(k)}"
                for k, v in a_dict.items()
                if v is not None
            ]
            detail = ", ".join(set_flags[:10]) if set_flags else "sin permisos explícitos"
            changes.append(f"• **Permisos añadidos ({_overwrite_target_label(target)}):** {detail}")
        elif in_b and not in_a:
            target, b_dict = b_map[tid]
            old_flags = [
                f"{_fmt_perm_name(k)} ({_state_label(v)})"
                for k, v in b_dict.items()
                if v is not None
            ]
            detail = ", ".join(old_flags[:10]) if old_flags else "sobrescritura vacía"
            changes.append(f"• **Permisos eliminados ({_overwrite_target_label(target)}):** {detail}")
        else:
            target, b_dict = b_map[tid]
            _, a_dict = a_map[tid]
            perm_diffs: list[str] = []
            for key in sorted(set(b_dict.keys()) | set(a_dict.keys())):
                bv = b_dict.get(key)
                av = a_dict.get(key)
                if bv != av:
                    perm_diffs.append(
                        f"{_fmt_perm_name(key)}: {_state_label(bv)} → {_state_label(av)}"
                    )
            if perm_diffs:
                extra = f" (+{len(perm_diffs) - 10} más)" if len(perm_diffs) > 10 else ""
                changes.append(
                    f"• **Permisos modificados ({_overwrite_target_label(target)}):** "
                    + "; ".join(perm_diffs[:10])
                    + extra
                )

    return changes


def _perms_enabled_set(perms) -> set[str]:
    if perms is None:
        return set()
    if isinstance(perms, discord.Permissions):
        return {name for name, val in perms if val}
    if hasattr(perms, "value") and isinstance(getattr(perms, "value"), int):
        return {name for name, val in discord.Permissions(int(perms.value)) if val}
    out: set[str] = set()
    for flag in discord.Permissions.VALID_FLAGS:
        if getattr(perms, flag, False):
            out.add(flag)
    return out


def _color_hex(role) -> str:
    col = getattr(role, "color", None)
    if col is None:
        col = getattr(role, "colour", None)
    val = getattr(col, "value", col) if col is not None else 0
    try:
        return f"#{int(val):06X}"
    except (TypeError, ValueError):
        return "#000000"


def diff_role_changes(before, after) -> list[str]:
    """Calcula diferencias de nombre, color, hoist, mentionable y permisos añadidos/quitados."""
    changes: list[str] = []

    b_name = getattr(before, "name", None)
    a_name = getattr(after, "name", None)
    if b_name != a_name:
        changes.append(f"• **Nombre:** `{sanitize_text(b_name, max_len=80)}` → `{sanitize_text(a_name, max_len=80)}`")

    b_col = _color_hex(before)
    a_col = _color_hex(after)
    if b_col != a_col:
        changes.append(f"• **Color:** `{b_col}` → `{a_col}`")

    b_hoist = bool(getattr(before, "hoist", False))
    a_hoist = bool(getattr(after, "hoist", False))
    if b_hoist != a_hoist:
        changes.append(f"• **Mostrar separado:** `{'Sí' if b_hoist else 'No'}` → `{'Sí' if a_hoist else 'No'}`")

    b_ment = bool(getattr(before, "mentionable", False))
    a_ment = bool(getattr(after, "mentionable", False))
    if b_ment != a_ment:
        changes.append(f"• **Mencionable:** `{'Sí' if b_ment else 'No'}` → `{'Sí' if a_ment else 'No'}`")

    b_perms = _perms_enabled_set(getattr(before, "permissions", None))
    a_perms = _perms_enabled_set(getattr(after, "permissions", None))
    added = sorted(a_perms - b_perms)
    removed = sorted(b_perms - a_perms)
    if added:
        labels = [_fmt_perm_name(p) for p in added[:12]]
        suffix = f" (+{len(added) - 12} más)" if len(added) > 12 else ""
        changes.append(f"• **Permisos añadidos:** {', '.join(labels)}{suffix}")
    if removed:
        labels = [_fmt_perm_name(p) for p in removed[:12]]
        suffix = f" (+{len(removed) - 12} más)" if len(removed) > 12 else ""
        changes.append(f"• **Permisos quitados:** {', '.join(labels)}{suffix}")

    return changes


def diff_member_changes(before, after) -> list[str]:
    """Calcula diferencias de roles añadidos/quitados, apodo y aislamiento (timeout)."""
    changes: list[str] = []

    b_nick = getattr(before, "nick", None)
    a_nick = getattr(after, "nick", None)
    if b_nick != a_nick:
        changes.append(
            f"• **Apodo:** `{sanitize_text(b_nick or 'Sin apodo', max_len=64)}` → "
            f"`{sanitize_text(a_nick or 'Sin apodo', max_len=64)}`"
        )

    b_roles = {
        int(getattr(r, "id", 0)): r
        for r in (getattr(before, "roles", None) or ())
        if not getattr(r, "is_default", lambda: False)()
    }
    a_roles = {
        int(getattr(r, "id", 0)): r
        for r in (getattr(after, "roles", None) or ())
        if not getattr(r, "is_default", lambda: False)()
    }
    added_ids = [rid for rid in a_roles if rid not in b_roles]
    removed_ids = [rid for rid in b_roles if rid not in a_roles]
    if added_ids:
        names = [f"`{sanitize_text(getattr(a_roles[rid], 'name', str(rid)), max_len=50)}`" for rid in added_ids[:10]]
        changes.append(f"• **Roles añadidos:** {', '.join(names)}")
    if removed_ids:
        names = [f"`{sanitize_text(getattr(b_roles[rid], 'name', str(rid)), max_len=50)}`" for rid in removed_ids[:10]]
        changes.append(f"• **Roles quitados:** {', '.join(names)}")

    b_to = getattr(before, "timed_out_until", None)
    a_to = getattr(after, "timed_out_until", None)
    if b_to != a_to:
        if a_to is not None and b_to is None:
            ts = int(a_to.timestamp()) if hasattr(a_to, "timestamp") else 0
            until_txt = f"<t:{ts}:F> (<t:{ts}:R>)" if ts else str(a_to)
            changes.append(f"• **Aislamiento aplicado:** hasta {until_txt}")
        elif a_to is None and b_to is not None:
            changes.append("• **Aislamiento retirado**")
        else:
            ts = int(a_to.timestamp()) if hasattr(a_to, "timestamp") else 0
            until_txt = f"<t:{ts}:F>" if ts else str(a_to)
            changes.append(f"• **Aislamiento actualizado:** hasta {until_txt}")

    return changes


def diff_voice_changes(before, after) -> list[str]:
    """Calcula cambios de estado de voz: entrada, salida, cambio de canal, mute/deaf de servidor."""
    changes: list[str] = []

    b_ch = getattr(before, "channel", None)
    a_ch = getattr(after, "channel", None)
    b_cid = getattr(b_ch, "id", None) if b_ch is not None else None
    a_cid = getattr(a_ch, "id", None) if a_ch is not None else None

    if b_cid is None and a_cid is not None:
        changes.append(f"• **Conectado a:** <#{a_cid}> (`{sanitize_text(getattr(a_ch, 'name', a_cid), max_len=60)}`)")
    elif b_cid is not None and a_cid is None:
        changes.append(f"• **Desconectado de:** <#{b_cid}> (`{sanitize_text(getattr(b_ch, 'name', b_cid), max_len=60)}`)")
    elif b_cid != a_cid:
        changes.append(
            f"• **Movido:** `{sanitize_text(getattr(b_ch, 'name', b_cid), max_len=50)}` → "
            f"`{sanitize_text(getattr(a_ch, 'name', a_cid), max_len=50)}`"
        )

    b_mute = bool(getattr(before, "mute", False))
    a_mute = bool(getattr(after, "mute", False))
    if b_mute != a_mute:
        changes.append("• **Silenciado por servidor**" if a_mute else "• **Dessilenciado por servidor**")

    b_deaf = bool(getattr(before, "deaf", False))
    a_deaf = bool(getattr(after, "deaf", False))
    if b_deaf != a_deaf:
        changes.append("• **Ensordecido por servidor**" if a_deaf else "• **Desensordecido por servidor**")

    return changes


# ---------------------------------------------------------------------------
# 15 Hooks de Auditoría Avanzada
# ---------------------------------------------------------------------------


def _mark_automod_deleted(bot, message_id: int, *, now: float | None = None) -> None:
    """Registra `message_id` en `bot._automod_deleted_ids` con TTL corto para omitir `/snipe` y doble audit."""
    mid = int(message_id or 0)
    if bot is None or mid <= 0:
        return
    ts = time.monotonic() if now is None else float(now)
    tracker = getattr(bot, "_automod_deleted_ids", None)
    if not isinstance(tracker, dict):
        tracker = {}
        try:
            setattr(bot, "_automod_deleted_ids", tracker)
        except Exception:
            return
    cutoff = ts - AUTOMOD_DELETED_TTL_SECONDS
    for key in [k for k, v in tracker.items() if isinstance(v, (int, float)) and v < cutoff]:
        tracker.pop(key, None)
    tracker[mid] = ts


def is_automod_deleted(
    bot,
    message_id: int,
    *,
    consume: bool = False,
    now: float | None = None,
) -> bool:
    """Devuelve True si `message_id` fue borrado recientemente por AutoMod dentro del TTL."""
    mid = int(message_id or 0)
    if bot is None or mid <= 0:
        return False
    tracker = getattr(bot, "_automod_deleted_ids", None)
    if not tracker:
        return False
    if isinstance(tracker, dict):
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - AUTOMOD_DELETED_TTL_SECONDS
        for key in [k for k, v in tracker.items() if isinstance(v, (int, float)) and v < cutoff]:
            tracker.pop(key, None)
        if mid in tracker:
            if consume:
                tracker.pop(mid, None)
            return True
        return False
    if isinstance(tracker, set):
        if mid in tracker:
            if consume:
                tracker.discard(mid)
            return True
    return False


async def audit_message_delete(bot, message) -> bool:
    guild = getattr(message, "guild", None)
    if guild is None:
        return False
    if is_automod_deleted(bot, getattr(message, "id", 0)):
        return False
    author = getattr(message, "author", None)
    if author is not None and getattr(author, "bot", False):
        return False
    audit_ch = _get_audit_channel(bot, guild, "log_messages")
    if audit_ch is None:
        return False
    msg_ch = getattr(message, "channel", None)
    if msg_ch is not None and getattr(msg_ch, "id", None) == getattr(audit_ch, "id", None):
        return False

    content = str(getattr(message, "content", "") or "").strip()
    attachments = list(getattr(message, "attachments", None) or ())
    att_names = [sanitize_text(getattr(a, "filename", "archivo"), max_len=60) for a in attachments[:5]]
    fields: list[tuple[str, str, bool]] = [
        ("Autor", f"<@{getattr(author, 'id', 0)}> ({_user_label(author)})" if author else "Desconocido", True),
        ("Canal", f"<#{getattr(msg_ch, 'id', 0)}>" if msg_ch else "Desconocido", True),
        ("Contenido", content[:950] if content else "*Sin texto*", False),
    ]
    if att_names:
        fields.append(("Adjuntos", ", ".join(att_names), False))
    emb = _audit_embed(
        "Mensaje eliminado",
        fields=fields,
        footer=f"Mensaje ID: {getattr(message, 'id', '?')}",
    )
    return await _send_audit(bot, guild, "log_messages", emb)


async def audit_bulk_delete(bot, messages: Iterable) -> bool:
    msg_list = [m for m in (messages or ()) if getattr(m, "guild", None) is not None]
    if not msg_list:
        return False
    guild = msg_list[0].guild
    gid = int(getattr(guild, "id", 0) or 0)
    audit_ch = _get_audit_channel(bot, guild, "log_messages")
    if audit_ch is None:
        return False
    same_guild = [m for m in msg_list if int(getattr(getattr(m, "guild", None), "id", 0) or 0) == gid]
    if not same_guild:
        return False
    ch = getattr(same_guild[0], "channel", None)
    if ch is not None and getattr(ch, "id", None) == getattr(audit_ch, "id", None):
        return False
    human_msgs = [
        m
        for m in same_guild
        if not getattr(getattr(m, "author", None), "bot", False)
        and not is_automod_deleted(bot, getattr(m, "id", 0))
    ]
    if not human_msgs:
        return False
    ch_label = f"<#{getattr(ch, 'id', 0)}>" if ch is not None else "Desconocido"

    previews: list[str] = []
    for m in human_msgs[:6]:
        auth = _user_label(getattr(m, "author", None))
        txt = sanitize_text(" ".join(str(getattr(m, "content", "") or "").split()), max_len=90) or "[sin texto]"
        previews.append(f"• **{auth}:** {txt}")
    if len(human_msgs) > 6:
        previews.append(f"• *… y {len(human_msgs) - 6} mensajes más*")

    emb = _audit_embed(
        "Borrado masivo de mensajes",
        description="\n".join(previews),
        fields=[
            ("Canal", ch_label, True),
            ("Cantidad", str(len(human_msgs)), True),
        ],
        footer=f"Servidor ID: {gid}",
    )
    return await _send_audit(bot, guild, "log_messages", emb)


async def audit_message_edit(bot, before, after) -> bool:
    guild = getattr(after, "guild", None) or getattr(before, "guild", None)
    if guild is None:
        return False
    author = getattr(after, "author", None) or getattr(before, "author", None)
    if author is not None and getattr(author, "bot", False):
        return False
    audit_ch = _get_audit_channel(bot, guild, "log_messages")
    if audit_ch is None:
        return False
    ch = getattr(after, "channel", None) or getattr(before, "channel", None)
    if ch is not None and getattr(ch, "id", None) == getattr(audit_ch, "id", None):
        return False
    b_txt = str(getattr(before, "content", "") or "")
    a_txt = str(getattr(after, "content", "") or "")
    if b_txt == a_txt:
        return False
    jump = getattr(after, "jump_url", None)
    desc = f"[Ir al mensaje]({jump})" if jump else ""
    fields: list[tuple[str, str, bool]] = [
        ("Autor", f"<@{getattr(author, 'id', 0)}> ({_user_label(author)})" if author else "Desconocido", True),
        ("Canal", f"<#{getattr(ch, 'id', 0)}>" if ch else "Desconocido", True),
        ("Antes", b_txt[:950] or "*Vacío*", False),
        ("Después", a_txt[:950] or "*Vacío*", False),
    ]
    emb = _audit_embed(
        "Mensaje editado",
        description=desc,
        fields=fields,
        footer=f"Mensaje ID: {getattr(after, 'id', '?')}",
    )
    return await _send_audit(bot, guild, "log_messages", emb)


def _channel_type_label(channel) -> str:
    raw = str(getattr(getattr(channel, "type", None), "name", getattr(channel, "type", "text"))).lower()
    return _CHANNEL_TYPE_ES.get(raw, raw.capitalize())


async def audit_channel_create(bot, channel) -> bool:
    guild = getattr(channel, "guild", None)
    if guild is None:
        return False
    cat = getattr(channel, "category", None)
    fields: list[tuple[str, str, bool]] = [
        ("Canal", f"<#{getattr(channel, 'id', 0)}> (`{sanitize_text(getattr(channel, 'name', ''), max_len=80)}`)", True),
        ("Tipo", _channel_type_label(channel), True),
        ("Categoría", sanitize_text(getattr(cat, "name", "Sin categoría"), max_len=60) if cat else "Sin categoría", True),
    ]
    emb = _audit_embed("Canal creado", fields=fields, footer=f"Canal ID: {getattr(channel, 'id', '?')}")
    return await _send_audit(bot, guild, "log_channels", emb)


async def audit_channel_delete(bot, channel) -> bool:
    guild = getattr(channel, "guild", None)
    if guild is None:
        return False
    cat = getattr(channel, "category", None)
    fields: list[tuple[str, str, bool]] = [
        ("Canal", f"`{sanitize_text(getattr(channel, 'name', ''), max_len=80)}`", True),
        ("Tipo", _channel_type_label(channel), True),
        ("Categoría", sanitize_text(getattr(cat, "name", "Sin categoría"), max_len=60) if cat else "Sin categoría", True),
    ]
    emb = _audit_embed("Canal eliminado", fields=fields, footer=f"Canal ID: {getattr(channel, 'id', '?')}")
    return await _send_audit(bot, guild, "log_channels", emb)


async def audit_channel_update(bot, before, after) -> bool:
    guild = getattr(after, "guild", None) or getattr(before, "guild", None)
    if guild is None:
        return False
    changes = diff_channel_changes(before, after)
    if not changes:
        return False
    cid = getattr(after, "id", getattr(before, "id", 0))
    cname = sanitize_text(getattr(after, "name", getattr(before, "name", "")), max_len=80)
    desc = f"**Canal:** <#{cid}> (`{cname}`)\n\n" + "\n".join(changes)
    emb = _audit_embed("Canal actualizado", description=desc, footer=f"Canal ID: {cid}")
    return await _send_audit(bot, guild, "log_channels", emb)


async def audit_role_create(bot, role) -> bool:
    guild = getattr(role, "guild", None)
    if guild is None:
        return False
    fields: list[tuple[str, str, bool]] = [
        ("Rol", f"`{sanitize_text(getattr(role, 'name', ''), max_len=80)}`", True),
        ("Color", _color_hex(role), True),
        ("Mencionable", "Sí" if getattr(role, "mentionable", False) else "No", True),
    ]
    emb = _audit_embed("Rol creado", fields=fields, footer=f"Rol ID: {getattr(role, 'id', '?')}")
    return await _send_audit(bot, guild, "log_roles", emb)


async def audit_role_delete(bot, role) -> bool:
    guild = getattr(role, "guild", None)
    if guild is None:
        return False
    fields: list[tuple[str, str, bool]] = [
        ("Rol", f"`{sanitize_text(getattr(role, 'name', ''), max_len=80)}`", True),
        ("Color", _color_hex(role), True),
    ]
    emb = _audit_embed("Rol eliminado", fields=fields, footer=f"Rol ID: {getattr(role, 'id', '?')}")
    return await _send_audit(bot, guild, "log_roles", emb)


async def audit_role_update(bot, before, after) -> bool:
    guild = getattr(after, "guild", None) or getattr(before, "guild", None)
    if guild is None:
        return False
    changes = diff_role_changes(before, after)
    if not changes:
        return False
    rid = getattr(after, "id", getattr(before, "id", 0))
    rname = sanitize_text(getattr(after, "name", getattr(before, "name", "")), max_len=80)
    desc = f"**Rol:** `{rname}`\n\n" + "\n".join(changes)
    emb = _audit_embed("Rol actualizado", description=desc, footer=f"Rol ID: {rid}")
    return await _send_audit(bot, guild, "log_roles", emb)


async def audit_member_join(bot, member) -> bool:
    guild = getattr(member, "guild", None)
    if guild is None:
        return False
    created_at = getattr(member, "created_at", None)
    created_txt = f"<t:{int(created_at.timestamp())}:R>" if hasattr(created_at, "timestamp") else "Desconocida"
    mcount = getattr(guild, "member_count", None)
    fields: list[tuple[str, str, bool]] = [
        ("Miembro", f"<@{getattr(member, 'id', 0)}> ({_user_label(member)})", True),
        ("Cuenta creada", created_txt, True),
    ]
    if mcount is not None:
        fields.append(("Miembros totales", str(mcount), True))
    emb = _audit_embed("Miembro unido", fields=fields, footer=f"Usuario ID: {getattr(member, 'id', '?')}")
    return await _send_audit(bot, guild, "log_members", emb)


async def audit_member_remove(bot, member) -> bool:
    guild = getattr(member, "guild", None)
    if guild is None:
        return False
    roles = [
        f"`{sanitize_text(getattr(r, 'name', ''), max_len=40)}`"
        for r in (getattr(member, "roles", None) or ())
        if not getattr(r, "is_default", lambda: False)()
    ]
    fields: list[tuple[str, str, bool]] = [
        ("Miembro", f"<@{getattr(member, 'id', 0)}> ({_user_label(member)})", True),
    ]
    if roles:
        fields.append(("Roles", ", ".join(roles[:10]), False))
    emb = _audit_embed("Miembro salió del servidor", fields=fields, footer=f"Usuario ID: {getattr(member, 'id', '?')}")
    return await _send_audit(bot, guild, "log_members", emb)


async def audit_member_update(bot, before, after) -> bool:
    guild = getattr(after, "guild", None) or getattr(before, "guild", None)
    if guild is None:
        return False
    changes = diff_member_changes(before, after)
    if not changes:
        return False
    uid = getattr(after, "id", getattr(before, "id", 0))
    desc = f"**Miembro:** <@{uid}> ({_user_label(after)})\n\n" + "\n".join(changes)
    emb = _audit_embed("Miembro actualizado", description=desc, footer=f"Usuario ID: {uid}")
    return await _send_audit(bot, guild, "log_members", emb)


async def audit_member_ban(bot, guild, user) -> bool:
    if guild is None or user is None:
        return False
    emb = _audit_embed(
        "Miembro baneado",
        fields=[("Usuario", f"<@{getattr(user, 'id', 0)}> ({_user_label(user)})", True)],
        footer=f"Usuario ID: {getattr(user, 'id', '?')}",
    )
    return await _send_audit(bot, guild, "log_members", emb)


async def audit_member_unban(bot, guild, user) -> bool:
    if guild is None or user is None:
        return False
    emb = _audit_embed(
        "Miembro desbaneado",
        fields=[("Usuario", f"<@{getattr(user, 'id', 0)}> ({_user_label(user)})", True)],
        footer=f"Usuario ID: {getattr(user, 'id', '?')}",
    )
    return await _send_audit(bot, guild, "log_members", emb)


async def audit_voice_update(bot, member, before, after) -> bool:
    guild = getattr(member, "guild", None)
    if guild is None:
        return False
    changes = diff_voice_changes(before, after)
    if not changes:
        return False
    uid = getattr(member, "id", 0)
    desc = f"**Miembro:** <@{uid}> ({_user_label(member)})\n\n" + "\n".join(changes)
    emb = _audit_embed("Actividad de voz", description=desc, footer=f"Usuario ID: {uid}")
    return await _send_audit(bot, guild, "log_voice", emb)


# ---------------------------------------------------------------------------
# AI AutoMod (pipeline inteligente de bajo coste)
# ---------------------------------------------------------------------------


def _spam_scam_check(content: str, message=None) -> tuple[bool, str, bool]:
    """Heurísticas locales de spam/scam/phishing.

    Devuelve `(flagged, category, high_confidence)`.
    """
    text = str(content or "")
    if not text.strip():
        return False, "", False

    # 1) Phishing / scam de Nitro / Steam / crypto airdrop (alta confianza)
    if _SCAM_PHISHING_RE.search(text):
        return True, "scam_phishing", True
    if _DISCORD_INVITE_RE.search(text) and re.search(
        r"free|gratis|nitro|nsfw|leaks|crypto|airdrop|gift", text, re.IGNORECASE
    ):
        return True, "scam_invite", True

    # 2) Menciones masivas
    mentions_count = len(getattr(message, "mentions", None) or ()) + len(
        getattr(message, "role_mentions", None) or ()
    )
    if mentions_count == 0:
        mentions_count = len(_MENTION_ID_RE.findall(text)) + len(_ROLE_MENTION_RE.findall(text))
    if mentions_count >= 10:
        return True, f"mass_mentions({mentions_count})", True
    if mentions_count >= 6:
        return True, f"mass_mentions({mentions_count})", False

    # 3) Repetición masiva de caracteres o spam de URLs
    if _REPEAT_CHAR_RE.search(text):
        return True, "spam_repetition", False
    if len(_URL_RE.findall(text)) >= 5:
        return True, "spam_links", False

    # 4) Mayúsculas excesivas
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 24:
        upper_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
        if upper_ratio >= 0.88:
            return True, "excessive_caps", False

    return False, "", False


def _is_suspicious_for_ai(content: str) -> bool:
    if _SENSITIVE_SUSPICIOUS_RE.search(content):
        return True
    if _URL_RE.search(content) or _DISCORD_INVITE_RE.search(content):
        return True
    return False


async def _call_automod_openai(
    text: str,
    openai_key: str,
    *,
    strict: bool,
    timeout: float = AUTOMOD_AI_TIMEOUT,
) -> moderation.Verdict | None:
    try:
        return await asyncio.wait_for(
            moderation.openai_moderate(text, openai_key, strict=strict),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        log.debug("automod_openai_timeout timeout=%.1fs", timeout)
        return None
    except Exception:
        log.debug("automod_openai_failed", exc_info=True)
        return None


async def evaluate_automod_content(
    content: str,
    *,
    sensitivity: str = "media",
    openai_key: str = "",
    message=None,
) -> moderation.Verdict:
    """Evalúa un mensaje según la sensibilidad (`baja` | `media` | `alta`)."""
    sens = str(sensitivity or "media").strip().lower()
    if sens not in ("baja", "media", "alta"):
        sens = "media"
    text = str(content or "").strip()
    if not text:
        return moderation.Verdict(True, "empty")

    # 1) Capa léxica local (0 ms)
    lex = moderation.lexical_check(text)
    if not lex.allowed:
        if sens != "baja" or lex.severe:
            return lex

    # 2) Heurísticas locales de spam / scam / phishing (0 ms)
    flagged_spam, spam_cat, high_conf = _spam_scam_check(text, message=message)
    if flagged_spam:
        if high_conf or sens == "alta" or (sens == "media" and spam_cat != "excessive_caps"):
            return moderation.Verdict(
                False,
                layer="automod_heuristic",
                category=spam_cat,
                severe=high_conf,
                reason=f"Detectado por AutoMod local ({spam_cat}).",
            )

    # 3) Moderación IA (OpenAI Moderation API, con timeout acotado de 4s)
    if not openai_key:
        return moderation.Verdict(True, "pass_local")

    suspicious = _is_suspicious_for_ai(text)
    if sens == "baja":
        if suspicious:
            v = await _call_automod_openai(text, openai_key, strict=False)
            if v is not None and not v.allowed and v.severe:
                return v
    elif sens == "media":
        if suspicious:
            v = await _call_automod_openai(text, openai_key, strict=False)
            if v is not None and not v.allowed:
                return v
    else:  # alta
        if len(text) >= 3:
            v = await _call_automod_openai(text, openai_key, strict=True)
            if v is not None and not v.allowed:
                return v

    return moderation.Verdict(True, "pass")


def _automod_alert_channel(bot, guild, cfg: dict):
    alert_cid = int(cfg.get("alert_channel_id") or 0)
    if alert_cid > 0:
        ch = _resolve_guild_channel(guild, alert_cid)
        if ch is not None:
            return ch
    return _get_audit_channel(bot, guild, "log_mod") or _get_audit_channel(bot, guild, "log_messages")


async def handle_automod_message(bot, message) -> bool:
    """Hook de AutoMod IA para `on_message`. Devuelve True si tomó alguna acción."""
    guild = getattr(message, "guild", None)
    author = getattr(message, "author", None)
    if guild is None or author is None:
        return False
    if getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return False

    gid = int(getattr(guild, "id", 0) or 0)
    aid = int(getattr(author, "id", 0) or 0)
    if gid <= 0 or aid <= 0:
        return False

    # Respeta lista de servidores autorizados (guild_ok) si está disponible
    bot_cfg = getattr(getattr(bot, "service", None), "config", None)
    guild_ok_fn = getattr(bot_cfg, "guild_ok", None)
    if callable(guild_ok_fn) and not guild_ok_fn(gid):
        return False

    # Ignora propietario del servidor y moderadores con manage_messages / administrator
    if int(getattr(guild, "owner_id", 0) or 0) == aid:
        return False
    perms = getattr(author, "guild_permissions", None)
    if getattr(perms, "administrator", False) or getattr(perms, "manage_messages", False):
        return False

    db = _store_db_from_bot(bot)
    if db is None:
        return False
    cfg = get_automod_config(db, gid)
    if not cfg or not int(cfg.get("enabled") or 0):
        return False

    # Excluye el canal de alertas de AutoMod y el canal de auditoría (#audit-log)
    msg_ch = getattr(message, "channel", None)
    msg_ch_id = int(getattr(msg_ch, "id", 0) or 0)
    alert_cid = int(cfg.get("alert_channel_id") or 0)
    if msg_ch_id and alert_cid and msg_ch_id == alert_cid:
        return False
    audit_cfg = get_audit_log_config(db, gid)
    audit_cid = int((audit_cfg or {}).get("channel_id") or 0)
    if msg_ch_id and audit_cid and msg_ch_id == audit_cid:
        return False

    content = str(getattr(message, "content", "") or "").strip()
    if not content:
        return False

    openai_key = str(getattr(bot_cfg, "openai_key", "") or "")
    sensitivity = str(cfg.get("sensitivity") or "media").strip().lower()
    action = str(cfg.get("action") or "avisar").strip().lower()

    verdict = await evaluate_automod_content(
        content,
        sensitivity=sensitivity,
        openai_key=openai_key,
        message=message,
    )
    if verdict.allowed:
        return False

    deleted = False
    timed_out = False
    case_id = 0
    reason = f"AutoMod ({sensitivity}): {verdict.category or verdict.layer}"

    if action in ("borrar", "aislar_10m"):
        del_fn = getattr(message, "delete", None)
        if callable(del_fn):
            msg_id = int(getattr(message, "id", 0) or 0)
            if msg_id:
                _mark_automod_deleted(bot, msg_id)
            try:
                await del_fn()
                deleted = True
            except Exception:
                tracker = getattr(bot, "_automod_deleted_ids", None)
                if isinstance(tracker, dict) and msg_id:
                    tracker.pop(msg_id, None)
                log.debug("automod_delete_failed guild=%s", gid, exc_info=True)

    bot_id = int(getattr(getattr(bot, "user", None), "id", 0) or 0)
    if action == "aislar_10m":
        bot_member = _bot_member_for(guild, bot)
        can_mod = True
        if bot_member is not None:
            bot_top = getattr(bot_member, "top_role", None)
            target_top = getattr(author, "top_role", None)
            if bot_top is not None and target_top is not None and _role_gte(target_top, bot_top):
                can_mod = False
        timeout_fn = getattr(author, "timeout", None)
        if can_mod and callable(timeout_fn):
            try:
                await timeout_fn(timedelta(seconds=AUTOMOD_TIMEOUT_SECONDS), reason=reason)
                timed_out = True
            except Exception:
                log.debug("automod_timeout_failed guild=%s user=%s", gid, aid, exc_info=True)

    if timed_out:
        case_id = _record_case(
            db,
            gid,
            "automod_timeout",
            aid,
            bot_id,
            reason=reason,
            duration_seconds=AUTOMOD_TIMEOUT_SECONDS,
        )
    elif deleted:
        case_id = _record_case(
            db,
            gid,
            "automod_delete",
            aid,
            bot_id,
            reason=reason,
        )

    action_summary = {
        "avisar": "Solo aviso",
        "borrar": "Mensaje borrado" if deleted else "Intento de borrado",
        "aislar_10m": (
            "Mensaje borrado + aislamiento 10m"
            if timed_out
            else ("Mensaje borrado (sin permiso para aislar)" if deleted else "Aviso (sin permisos)")
        ),
    }.get(action, action)

    fields: list[tuple[str, str, bool]] = [
        ("Usuario", f"<@{aid}> ({_user_label(author)})", True),
        ("Canal", f"<#{getattr(msg_ch, 'id', 0)}>" if msg_ch else "Desconocido", True),
        ("Acción", action_summary, True),
        ("Motivo", f"`{verdict.category or verdict.layer}` · Sensibilidad `{sensitivity}`", False),
        ("Extracto", content[:500], False),
    ]
    emb = _audit_embed(
        "AutoMod IA · Infracción detectada",
        fields=fields,
        footer=f"Caso #{case_id}" if case_id else f"Usuario ID: {aid}",
    )
    alert_ch = _automod_alert_channel(bot, guild, cfg)
    if alert_ch is not None:
        send_fn = getattr(alert_ch, "send", None)
        if callable(send_fn):
            try:
                i18n_runtime.localize_embed(_guild_lang_from_bot(bot, gid), emb)
                await send_fn(embed=emb, allowed_mentions=NO_MENTIONS)
            except Exception:
                log.debug("automod_alert_send_failed guild=%s", gid, exc_info=True)
    return True


# ---------------------------------------------------------------------------
# Análisis IA de canal (`/mod analizar`)
# ---------------------------------------------------------------------------


_ANALYZE_LANG_NAMES: dict[str, str] = {
    "es": "Spanish",
    "en": "English",
    "fr": "French",
    "zh": "Simplified Chinese",
    "ja": "Japanese",
    "pt": "Portuguese",
    "de": "German",
}

_ANALYZE_RISK_BY_LANG: dict[str, tuple[str, str, str]] = {
    "es": ("Bajo", "Medio", "Alto"),
    "en": ("Low", "Medium", "High"),
    "fr": ("Faible", "Moyen", "Élevé"),
    "zh": ("低", "中", "高"),
    "ja": ("低", "中", "高"),
    "pt": ("Baixo", "Médio", "Alto"),
    "de": ("Niedrig", "Mittel", "Hoch"),
}

_ANALYZE_SEVERITY_BY_LANG: dict[str, tuple[str, str, str]] = {
    "es": ("Baja", "Media", "Alta"),
    "en": ("Low", "Medium", "High"),
    "fr": ("Faible", "Moyenne", "Élevée"),
    "zh": ("低", "中", "高"),
    "ja": ("低", "中", "高"),
    "pt": ("Baixa", "Média", "Alta"),
    "de": ("Niedrig", "Mittel", "Hoch"),
}

_ANALYZE_CATEGORIES_BY_LANG: dict[str, str] = {
    "es": "Toxicidad|Acoso|Spam/Raid|Estafa/Phishing|Doxxing",
    "en": "Toxicity|Harassment|Spam/Raid|Scam/Phishing|Doxxing",
    "fr": "Toxicité|Harcèlement|Spam/Raid|Arnaque/Phishing|Doxxing",
    "zh": "恶意言论|骚扰|刷屏/突袭|诈骗/钓鱼|人肉搜索",
    "ja": "有害発言|ハラスメント|スパム/レイド|詐欺/フィッシング|個人情報晒し",
    "pt": "Toxicidade|Assédio|Spam/Raid|Golpe/Phishing|Doxxing",
    "de": "Toxizität|Belästigung|Spam/Raid|Betrug/Phishing|Doxxing",
}

_ANALYZE_TEXT_BY_LANG: dict[str, dict[str, str]] = {
    "es": {
        "default_author": "Usuario",
        "default_category": "Incidencia",
        "no_critical": "Sin hallazgos críticos.",
        "keep_watching": "Mantener observación normal.",
        "no_incidents": "No se detectaron incidentes destacados.",
        "manual_review": "Revisar manualmente si se observan patrones sospechosos.",
        "inappropriate": "Contenido inapropiado",
        "scam": "Estafa/Phishing",
        "spam": "Spam/Raid",
        "local_clean": "Análisis local completado sin incidencias claras de toxicidad, spam o estafas.",
        "local_no_action": "No se requiere acción inmediata.",
        "local_detected": "El análisis local detectó **{n}** mensaje(s) potencialmente problemático(s).",
        "local_high_action": "Aplicar borrado o aislamiento temporal a los usuarios reincidentes y revisar enlaces.",
        "local_med_action": "Supervisar el canal y advertir si continúa el comportamiento.",
        "no_messages": "No hay mensajes con texto para analizar.",
        "no_action_needed": "Sin acción necesaria.",
        "local_empty_provider": "Local",
        "local_provider": "Análisis local",
    },
    "en": {
        "default_author": "User",
        "default_category": "Incident",
        "no_critical": "No critical findings.",
        "keep_watching": "Maintain normal observation.",
        "no_incidents": "No notable incidents were detected.",
        "manual_review": "Review manually if suspicious patterns are observed.",
        "inappropriate": "Inappropriate content",
        "scam": "Scam/Phishing",
        "spam": "Spam/Raid",
        "local_clean": "Local analysis completed with no clear signs of toxicity, spam, or scams.",
        "local_no_action": "No immediate action required.",
        "local_detected": "Local analysis detected **{n}** potentially problematic message(s).",
        "local_high_action": "Delete messages or temporarily timeout repeat offenders and review links.",
        "local_med_action": "Monitor the channel and warn users if the behavior continues.",
        "no_messages": "There are no text messages to analyze.",
        "no_action_needed": "No action needed.",
        "local_empty_provider": "Local",
        "local_provider": "Local analysis",
    },
    "fr": {
        "default_author": "Utilisateur",
        "default_category": "Incident",
        "no_critical": "Aucun constat critique.",
        "keep_watching": "Maintenir une surveillance normale.",
        "no_incidents": "Aucun incident notable détecté.",
        "manual_review": "Vérifier manuellement en cas de comportements suspects.",
        "inappropriate": "Contenu inapproprié",
        "scam": "Arnaque/Phishing",
        "spam": "Spam/Raid",
        "local_clean": "Analyse locale terminée sans signe évident de toxicité, de spam ou d'arnaque.",
        "local_no_action": "Aucune action immédiate requise.",
        "local_detected": "L'analyse locale a détecté **{n}** message(s) potentiellement problématique(s).",
        "local_high_action": "Supprimer les messages ou exclure temporairement les récidivistes et vérifier les liens.",
        "local_med_action": "Surveiller le salon et avertir si le comportement continue.",
        "no_messages": "Aucun message texte à analyser.",
        "no_action_needed": "Aucune action nécessaire.",
        "local_empty_provider": "Local",
        "local_provider": "Analyse locale",
    },
    "zh": {
        "default_author": "用户",
        "default_category": "异常事件",
        "no_critical": "未发现严重问题。",
        "keep_watching": "保持常规观察即可。",
        "no_incidents": "未检测到明显异常事件。",
        "manual_review": "如发现可疑模式请进行人工复核。",
        "inappropriate": "不当内容",
        "scam": "诈骗/钓鱼",
        "spam": "刷屏/突袭",
        "local_clean": "本地分析完成，未发现明显的恶意言论、刷屏或诈骗行为。",
        "local_no_action": "暂无需立即采取行动。",
        "local_detected": "本地分析检测到 **{n}** 条可能存在问题的消息。",
        "local_high_action": "删除相关消息或对屡犯用户实施临时禁言，并检查链接。",
        "local_med_action": "持续关注该频道，如行为持续则给予警告。",
        "no_messages": "没有可供分析的文本消息。",
        "no_action_needed": "无需采取行动。",
        "local_empty_provider": "本地",
        "local_provider": "本地分析",
    },
    "ja": {
        "default_author": "ユーザー",
        "default_category": "インシデント",
        "no_critical": "重大な問題はありません。",
        "keep_watching": "通常の監視を継続してください。",
        "no_incidents": "顕著なインシデントは検出されませんでした。",
        "manual_review": "不審なパターンが見られる場合は手動で確認してください。",
        "inappropriate": "不適切なコンテンツ",
        "scam": "詐欺/フィッシング",
        "spam": "スパム/レイド",
        "local_clean": "ローカル分析が完了し、明確な有害発言・スパム・詐欺は検出されませんでした。",
        "local_no_action": "直ちに対処する必要はありません。",
        "local_detected": "ローカル分析により、問題の可能性があるメッセージを **{n}** 件検出しました。",
        "local_high_action": "メッセージを削除するか再犯ユーザーを一時タイムアウトし、リンクを確認してください。",
        "local_med_action": "チャンネルを監視し、問題行動が続く場合は警告してください。",
        "no_messages": "分析対象のテキストメッセージがありません。",
        "no_action_needed": "対応は不要です。",
        "local_empty_provider": "ローカル",
        "local_provider": "ローカル分析",
    },
    "pt": {
        "default_author": "Usuário",
        "default_category": "Incidência",
        "no_critical": "Sem achados críticos.",
        "keep_watching": "Manter observação normal.",
        "no_incidents": "Nenhum incidente relevante foi detectado.",
        "manual_review": "Revisar manualmente caso padrões suspeitos sejam observados.",
        "inappropriate": "Conteúdo inapropriado",
        "scam": "Golpe/Phishing",
        "spam": "Spam/Raid",
        "local_clean": "Análise local concluída sem indícios claros de toxicidade, spam ou golpes.",
        "local_no_action": "Nenhuma ação imediata necessária.",
        "local_detected": "A análise local detectou **{n}** mensagem(ns) potencialmente problemática(s).",
        "local_high_action": "Excluir mensagens ou aplicar castigo temporário aos reincidentes e revisar links.",
        "local_med_action": "Monitorar o canal e advertir se o comportamento continuar.",
        "no_messages": "Não há mensagens de texto para analisar.",
        "no_action_needed": "Nenhuma ação necessária.",
        "local_empty_provider": "Local",
        "local_provider": "Análise local",
    },
    "de": {
        "default_author": "Benutzer",
        "default_category": "Vorfall",
        "no_critical": "Keine kritischen Befunde.",
        "keep_watching": "Normale Beobachtung beibehalten.",
        "no_incidents": "Keine auffälligen Vorfälle erkannt.",
        "manual_review": "Bei verdächtigen Mustern manuell prüfen.",
        "inappropriate": "Unangemessener Inhalt",
        "scam": "Betrug/Phishing",
        "spam": "Spam/Raid",
        "local_clean": "Lokale Analyse abgeschlossen ohne klare Anzeichen von Toxizität, Spam oder Betrug.",
        "local_no_action": "Keine sofortige Maßnahme erforderlich.",
        "local_detected": "Die lokale Analyse hat **{n}** potenziell problematische Nachricht(en) erkannt.",
        "local_high_action": "Nachrichten löschen oder Wiederholungstäter vorübergehend isolieren und Links prüfen.",
        "local_med_action": "Den Kanal beobachten und bei anhaltendem Verhalten verwarnen.",
        "no_messages": "Keine Textnachrichten zum Analysieren vorhanden.",
        "no_action_needed": "Keine Maßnahme erforderlich.",
        "local_empty_provider": "Lokal",
        "local_provider": "Lokale Analyse",
    },
}


def _build_analyze_system_prompt(lang: str = "es") -> str:
    code = i18n_runtime.normalize_lang(lang)
    lang_name = _ANALYZE_LANG_NAMES.get(code, "Spanish")
    r_low, r_med, r_high = _ANALYZE_RISK_BY_LANG.get(code, _ANALYZE_RISK_BY_LANG["es"])
    s_low, s_med, s_high = _ANALYZE_SEVERITY_BY_LANG.get(code, _ANALYZE_SEVERITY_BY_LANG["es"])
    cats = _ANALYZE_CATEGORIES_BY_LANG.get(code, _ANALYZE_CATEGORIES_BY_LANG["es"])
    return (
        "You are an expert Discord trust & safety moderation auditor. "
        "Analyze the recent channel messages for: toxicity, harassment, spam/raid, scams/phishing, and doxxing. "
        f"Write ALL output fields (`risk_level`, `summary`, `category`, `severity`, `recommended_action`) "
        f"STRICTLY in {lang_name}, regardless of what language the analyzed chat messages are written in. "
        "Reply ONLY with valid JSON (no markdown fences, no commentary, no tables) with this exact schema:\n"
        f'{{"risk_level": "{r_low}" | "{r_med}" | "{r_high}", '
        f'"summary": "<concise 2-3 sentence summary in {lang_name}>", '
        f'"flagged": [{{"author": "<name>", "category": "<{cats}>", '
        f'"snippet": "<short excerpt max 120 chars>", "severity": "{s_low}|{s_med}|{s_high}"}}], '
        f'"recommended_action": "<clear, concrete moderation recommendation in {lang_name}>"}}'
    )


_ANALYZE_SYSTEM_PROMPT = _build_analyze_system_prompt("es")


def _normalize_risk_level(raw: str, lang: str = "es") -> str:
    code = i18n_runtime.normalize_lang(lang)
    r_low, r_med, r_high = _ANALYZE_RISK_BY_LANG.get(code, _ANALYZE_RISK_BY_LANG["es"])
    low = str(raw or "").strip().lower()
    if any(k in low for k in ("alto", "high", "crit", "grave", "élevé", "eleve", "hoch", "高")):
        return r_high
    if any(k in low for k in ("medio", "médio", "medium", "mod", "moyen", "mittel", "中")):
        return r_med
    return r_low


def _parse_analysis_output(raw: str, lang: str = "es") -> dict[str, Any]:
    code = i18n_runtime.normalize_lang(lang)
    tx = _ANALYZE_TEXT_BY_LANG.get(code, _ANALYZE_TEXT_BY_LANG["es"])
    _, s_med, _ = _ANALYZE_SEVERITY_BY_LANG.get(code, _ANALYZE_SEVERITY_BY_LANG["es"])
    r_low, _, _ = _ANALYZE_RISK_BY_LANG.get(code, _ANALYZE_RISK_BY_LANG["es"])
    cleaned = strip_tool_markup(str(raw or "")).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
    m_obj = re.search(r"\{.*\}", cleaned, re.S)
    candidate = m_obj.group(0) if m_obj else cleaned
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            flagged_raw = obj.get("flagged") or []
            flagged: list[dict[str, str]] = []
            if isinstance(flagged_raw, list):
                for item in flagged_raw[:8]:
                    if isinstance(item, dict):
                        flagged.append(
                            {
                                "author": sanitize_text(str(item.get("author") or tx["default_author"]), max_len=50),
                                "category": sanitize_text(
                                    str(item.get("category") or tx["default_category"]), max_len=40
                                ),
                                "snippet": sanitize_text(str(item.get("snippet") or ""), max_len=140),
                                "severity": sanitize_text(str(item.get("severity") or s_med), max_len=20),
                            }
                        )
            return {
                "risk_level": _normalize_risk_level(obj.get("risk_level") or obj.get("riesgo") or r_low, lang=code),
                "summary": format_for_discord(str(obj.get("summary") or obj.get("resumen") or tx["no_critical"])),
                "flagged": flagged,
                "recommended_action": format_for_discord(
                    str(obj.get("recommended_action") or obj.get("accion_recomendada") or tx["keep_watching"])
                ),
            }
    except ValueError:
        pass
    # Fallback texto plano limpio (siempre formateado sin tablas ni `---`)
    return {
        "risk_level": _normalize_risk_level(cleaned[:120], lang=code),
        "summary": format_for_discord(cleaned[:1500] or tx["no_incidents"]),
        "flagged": [],
        "recommended_action": tx["manual_review"],
    }


def _local_fallback_analysis(transcript_rows: list[tuple[str, str]], *, lang: str = "es") -> dict[str, Any]:
    """Análisis local de respaldo si no hay claves LLM o fallan los proveedores."""
    code = i18n_runtime.normalize_lang(lang)
    tx = _ANALYZE_TEXT_BY_LANG.get(code, _ANALYZE_TEXT_BY_LANG["es"])
    r_low, r_med, r_high = _ANALYZE_RISK_BY_LANG.get(code, _ANALYZE_RISK_BY_LANG["es"])
    _, s_med, s_high = _ANALYZE_SEVERITY_BY_LANG.get(code, _ANALYZE_SEVERITY_BY_LANG["es"])

    flagged: list[dict[str, str]] = []
    highest_rank = 0  # 0=low, 1=med, 2=high
    for author, text in transcript_rows:
        lex = moderation.lexical_check(text)
        if not lex.allowed:
            sev = s_high if lex.severe else s_med
            if lex.severe:
                highest_rank = 2
            elif highest_rank < 1:
                highest_rank = 1
            flagged.append(
                {
                    "author": sanitize_text(author, max_len=50),
                    "category": tx["inappropriate"],
                    "snippet": sanitize_text(text, max_len=120),
                    "severity": sev,
                }
            )
            continue
        is_spam, cat, high_conf = _spam_scam_check(text)
        if is_spam:
            sev = s_high if high_conf else s_med
            if high_conf:
                highest_rank = 2
            elif highest_rank < 1:
                highest_rank = 1
            flagged.append(
                {
                    "author": sanitize_text(author, max_len=50),
                    "category": tx["scam"] if "scam" in cat else tx["spam"],
                    "snippet": sanitize_text(text, max_len=120),
                    "severity": sev,
                }
            )
    if not flagged:
        return {
            "risk_level": r_low,
            "summary": tx["local_clean"],
            "flagged": [],
            "recommended_action": tx["local_no_action"],
        }
    highest = (r_low, r_med, r_high)[highest_rank]
    return {
        "risk_level": highest,
        "summary": tx["local_detected"].format(n=len(flagged)),
        "flagged": flagged[:8],
        "recommended_action": tx["local_high_action"] if highest_rank == 2 else tx["local_med_action"],
    }


async def analyze_channel_messages(
    transcript_rows: list[tuple[str, str]],
    *,
    nvidia_key: str = "",
    openrouter_key: str = "",
    timeout: float = 25.0,
    lang: str = "es",
    on_usage=None,
) -> tuple[dict[str, Any], str]:
    """Ejecuta auditoría de moderación IA sobre `[(author, text), ...]` con cascada NVIDIA NIM -> OpenRouter -> local."""
    code = i18n_runtime.normalize_lang(lang)
    tx = _ANALYZE_TEXT_BY_LANG.get(code, _ANALYZE_TEXT_BY_LANG["es"])
    r_low, _, _ = _ANALYZE_RISK_BY_LANG.get(code, _ANALYZE_RISK_BY_LANG["es"])

    lines = [
        f"[{idx}] {sanitize_text(author, max_len=40)}: {sanitize_text(' '.join(text.split()), max_len=280)}"
        for idx, (author, text) in enumerate(transcript_rows, 1)
        if text.strip()
    ]
    if not lines:
        return {
            "risk_level": r_low,
            "summary": tx["no_messages"],
            "flagged": [],
            "recommended_action": tx["no_action_needed"],
        }, tx["local_empty_provider"]

    payload_text = "\n".join(lines)[:9000]
    messages = [
        {"role": "system", "content": _build_analyze_system_prompt(code)},
        {"role": "user", "content": f"Recent channel messages ({len(lines)}):\n{payload_text}"},
    ]

    if nvidia_key or openrouter_key:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as http:
            if nvidia_key:
                for model_id in NVIDIA_ANALYZE_MODELS:
                    try:
                        r = await http.post(
                            NVIDIA_CHAT_URL,
                            headers={
                                "Authorization": f"Bearer {nvidia_key}",
                                "Accept": "application/json",
                            },
                            json={
                                "model": model_id,
                                "messages": messages,
                                "temperature": 0.1,
                                "max_tokens": 900,
                                "chat_template_kwargs": {"enable_thinking": False},
                            },
                        )
                        if r.status_code == 200:
                            data = r.json()
                            raw = (
                                ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                                or ""
                            )
                            if raw.strip():
                                if callable(on_usage):
                                    on_usage(f"nv/{model_id}", data.get("usage"))
                                return (
                                    _parse_analysis_output(raw, lang=code),
                                    f"NVIDIA NIM ({model_id.split('/')[-1]})",
                                )
                    except Exception:
                        continue

            if openrouter_key:
                for model_id in OPENROUTER_ANALYZE_MODELS:
                    try:
                        r = await http.post(
                            OPENROUTER_CHAT_URL,
                            headers={
                                "Authorization": f"Bearer {openrouter_key}",
                                "Content-Type": "application/json",
                                "HTTP-Referer": "https://github.com/null",
                                "X-Title": "Null",
                            },
                            json={
                                "model": model_id,
                                "messages": messages,
                                "temperature": 0.1,
                                "max_tokens": 900,
                                "reasoning": {"effort": "none", "exclude": True},
                            },
                        )
                        if r.status_code == 200:
                            data = r.json()
                            raw = (
                                ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                                or ""
                            )
                            if raw.strip():
                                if callable(on_usage):
                                    on_usage(f"or/{model_id}", data.get("usage"))
                                return (
                                    _parse_analysis_output(raw, lang=code),
                                    f"OpenRouter ({model_id.split('/')[-1]})",
                                )
                    except Exception:
                        continue

    return _local_fallback_analysis(transcript_rows, lang=code), tx["local_provider"]


# ---------------------------------------------------------------------------
# Lógica central compartida (usada por /mod ... y /ban, /kick, /aislar)
# ---------------------------------------------------------------------------


async def _exec_ban(
    client,
    interaction: discord.Interaction,
    usuario: discord.Member,
    motivo: str | None = None,
    borrar_dias: int = 0,
) -> None:
    if not interaction.guild_id or interaction.guild is None:
        await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
        return
    if not _has_guild_perm(interaction, "ban_members"):
        await _send(interaction, "Necesitas el permiso **Banear miembros** para usar este comando.", ephemeral=True)
        return

    guild = interaction.guild
    bot_member = _bot_member_for(guild, client)
    if not _bot_has_perm(bot_member, "ban_members"):
        await _send(interaction, "No tengo permiso de **Banear miembros** en este servidor.", ephemeral=True)
        return

    err = check_mod_hierarchy(guild, interaction.user, usuario, bot_member)
    if err:
        await _send(interaction, err, ephemeral=True)
        return

    days = max(0, min(7, int(borrar_dias or 0)))
    clean_reason = " ".join(str(motivo or "").split())[:400]
    audit_r = _audit_reason(interaction.user, clean_reason)
    deferred = await _try_defer(interaction, ephemeral=False)

    dm_emb = _mod_embed(
        f"Has sido baneado de {sanitize_text(getattr(guild, 'name', 'el servidor'), max_len=80)}",
        f"• **Motivo:** {clean_reason or 'Sin motivo especificado'}",
    )
    await _try_dm_user(usuario, dm_emb, lang=_guild_lang_from_bot(client, guild.id))

    try:
        ban_fn = getattr(guild, "ban", None)
        if callable(ban_fn):
            await ban_fn(usuario, reason=audit_r, delete_message_seconds=days * 86400)
        else:
            await usuario.ban(reason=audit_r, delete_message_seconds=days * 86400)
    except discord.Forbidden:
        await _send(
            interaction,
            "Discord rechazó el baneo por falta de permisos o jerarquía.",
            ephemeral=True,
            deferred=deferred,
        )
        return
    except discord.HTTPException as exc:
        await _send(interaction, f"No se pudo banear al usuario: {exc}", ephemeral=True, deferred=deferred)
        return

    case_id = _record_case(
        client.service.store.db,
        int(guild.id),
        "ban",
        int(usuario.id),
        int(interaction.user.id),
        reason=clean_reason,
    )
    await _emit_mod_audit(
        client,
        guild,
        case_id=case_id,
        action="ban",
        target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
        moderator=interaction.user,
        reason=clean_reason or "Sin motivo",
        extra=f"Mensajes borrados: {days} día(s)" if days else "",
    )
    desc = (
        f"{_check_prefix(client)}**{_user_label(usuario)}** (<@{usuario.id}>) ha sido baneado.\n\n"
        f"• **Motivo:** {clean_reason or 'Sin motivo'}\n"
        f"• **Historial borrado:** {days} día(s)"
    )
    await _send(
        interaction,
        embed=_mod_embed("Miembro baneado", desc, footer=f"Caso #{case_id}"),
        deferred=deferred,
    )


async def _exec_kick(
    client,
    interaction: discord.Interaction,
    usuario: discord.Member,
    motivo: str | None = None,
) -> None:
    if not interaction.guild_id or interaction.guild is None:
        await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
        return
    if not _has_guild_perm(interaction, "kick_members"):
        await _send(interaction, "Necesitas el permiso **Expulsar miembros** para usar este comando.", ephemeral=True)
        return

    guild = interaction.guild
    bot_member = _bot_member_for(guild, client)
    if not _bot_has_perm(bot_member, "kick_members"):
        await _send(interaction, "No tengo permiso de **Expulsar miembros** en este servidor.", ephemeral=True)
        return

    err = check_mod_hierarchy(guild, interaction.user, usuario, bot_member)
    if err:
        await _send(interaction, err, ephemeral=True)
        return

    clean_reason = " ".join(str(motivo or "").split())[:400]
    audit_r = _audit_reason(interaction.user, clean_reason)
    deferred = await _try_defer(interaction, ephemeral=False)

    dm_emb = _mod_embed(
        f"Has sido expulsado de {sanitize_text(getattr(guild, 'name', 'el servidor'), max_len=80)}",
        f"• **Motivo:** {clean_reason or 'Sin motivo especificado'}",
    )
    await _try_dm_user(usuario, dm_emb, lang=_guild_lang_from_bot(client, guild.id))

    try:
        kick_fn = getattr(usuario, "kick", None)
        if callable(kick_fn):
            await kick_fn(reason=audit_r)
        else:
            await guild.kick(usuario, reason=audit_r)
    except discord.Forbidden:
        await _send(
            interaction,
            "Discord rechazó la expulsión por falta de permisos o jerarquía.",
            ephemeral=True,
            deferred=deferred,
        )
        return
    except discord.HTTPException as exc:
        await _send(interaction, f"No se pudo expulsar al usuario: {exc}", ephemeral=True, deferred=deferred)
        return

    case_id = _record_case(
        client.service.store.db,
        int(guild.id),
        "kick",
        int(usuario.id),
        int(interaction.user.id),
        reason=clean_reason,
    )
    await _emit_mod_audit(
        client,
        guild,
        case_id=case_id,
        action="kick",
        target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
        moderator=interaction.user,
        reason=clean_reason or "Sin motivo",
    )
    desc = (
        f"{_check_prefix(client)}**{_user_label(usuario)}** (<@{usuario.id}>) ha sido expulsado.\n\n"
        f"• **Motivo:** {clean_reason or 'Sin motivo'}"
    )
    await _send(
        interaction,
        embed=_mod_embed("Miembro expulsado", desc, footer=f"Caso #{case_id}"),
        deferred=deferred,
    )


async def _exec_timeout(
    client,
    interaction: discord.Interaction,
    usuario: discord.Member,
    duracion: str,
    motivo: str | None = None,
) -> None:
    if not interaction.guild_id or interaction.guild is None:
        await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
        return
    if not _has_guild_perm(interaction, "moderate_members"):
        await _send(interaction, "Necesitas el permiso **Aislar miembros** para usar este comando.", ephemeral=True)
        return

    guild = interaction.guild
    bot_member = _bot_member_for(guild, client)
    if not _bot_has_perm(bot_member, "moderate_members"):
        await _send(interaction, "No tengo permiso de **Aislar miembros** en este servidor.", ephemeral=True)
        return

    err = check_mod_hierarchy(guild, interaction.user, usuario, bot_member)
    if err:
        await _send(interaction, err, ephemeral=True)
        return

    seconds = community.parse_duration(duracion)
    if seconds is None:
        await _send(
            interaction,
            "Duración inválida. Usa formatos como `10m`, `2h`, `1d` o `1h30m` (máximo `28d`).",
            ephemeral=True,
        )
        return
    if seconds > MAX_TIMEOUT_SECONDS:
        await _send(
            interaction,
            "La duración máxima de aislamiento permitida por Discord es de **28 días**.",
            ephemeral=True,
        )
        return

    clean_reason = " ".join(str(motivo or "").split())[:400]
    audit_r = _audit_reason(interaction.user, clean_reason)
    deferred = await _try_defer(interaction, ephemeral=False)
    try:
        await usuario.timeout(timedelta(seconds=seconds), reason=audit_r)
    except discord.Forbidden:
        await _send(
            interaction,
            "Discord rechazó el aislamiento por falta de permisos o jerarquía.",
            ephemeral=True,
            deferred=deferred,
        )
        return
    except discord.HTTPException as exc:
        await _send(interaction, f"No se pudo aislar al usuario: {exc}", ephemeral=True, deferred=deferred)
        return

    case_id = _record_case(
        client.service.store.db,
        int(guild.id),
        "timeout",
        int(usuario.id),
        int(interaction.user.id),
        reason=clean_reason,
        duration_seconds=seconds,
    )
    until_ts = int(time.time()) + seconds
    await _emit_mod_audit(
        client,
        guild,
        case_id=case_id,
        action="timeout",
        target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
        moderator=interaction.user,
        reason=clean_reason or "Sin motivo",
        duration_seconds=seconds,
    )
    desc = (
        f"{_check_prefix(client)}**{_user_label(usuario)}** (<@{usuario.id}>) aislado durante **{_fmt_duration(seconds)}**.\n\n"
        f"• **Finaliza:** <t:{until_ts}:R>\n"
        f"• **Motivo:** {clean_reason or 'Sin motivo'}"
    )
    await _send(
        interaction,
        embed=_mod_embed("Miembro aislado", desc, footer=f"Caso #{case_id}"),
        deferred=deferred,
    )


# ---------------------------------------------------------------------------
# Registro de comandos slash (`/mod ...` + `/ban`, `/kick`, `/aislar`)
# ---------------------------------------------------------------------------


PURGE_MAX_MESSAGES = 500

_PURGE_URL_RE = re.compile(
    r"(?:https?://\S+|(?:www\.)?(?:discord\.gg|discord\.com/invite|discordapp\.com/invite)/\S+)",
    re.IGNORECASE,
)
_PURGE_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.(?:gg|io|me|li)|discord(?:app)?\.com/invite)/[A-Za-z0-9-]+",
    re.IGNORECASE,
)
_PURGE_IMAGE_URL_RE = re.compile(
    r"https?://\S+\.(?:png|jpe?g|gif|webp|bmp|avif)(?:\?\S*)?|https?://(?:tenor\.com/view/|giphy\.com/gifs/|media\.tenor\.com/|i\.imgur\.com/)",
    re.IGNORECASE,
)
_PURGE_MENTION_RE = re.compile(r"<@!?\d+>|<@&\d+>|@(?:everyone|here)\b", re.IGNORECASE)

_PURGE_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".svg")
_PURGE_AUDIO_EXTS = (".mp3", ".ogg", ".wav", ".m4a", ".flac", ".opus", ".aac", ".oga", ".wma")
_PURGE_VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v")

PURGE_FILTER_LABELS: dict[str, str] = {
    "bots": "solo bots",
    "humanos": "solo humanos",
    "imagenes": "solo imágenes/GIFs",
    "audios": "solo audios/notas de voz",
    "videos": "solo videos",
    "enlaces": "solo enlaces",
    "archivos": "solo archivos adjuntos",
    "embeds": "solo embeds",
    "invitaciones": "solo invitaciones",
    "menciones": "solo menciones",
}

PURGE_FILTER_ALIASES: dict[str, str] = {
    "bot": "bots",
    "bots": "bots",
    "humano": "humanos",
    "humanos": "humanos",
    "human": "humanos",
    "humans": "humanos",
    "usuario": "humanos",
    "usuarios": "humanos",
    "user": "humanos",
    "users": "humanos",
    "imagen": "imagenes",
    "imagenes": "imagenes",
    "imágenes": "imagenes",
    "image": "imagenes",
    "images": "imagenes",
    "img": "imagenes",
    "imgs": "imagenes",
    "foto": "imagenes",
    "fotos": "imagenes",
    "gif": "imagenes",
    "gifs": "imagenes",
    "audio": "audios",
    "audios": "audios",
    "voz": "audios",
    "voice": "audios",
    "sonido": "audios",
    "video": "videos",
    "videos": "videos",
    "vid": "videos",
    "vids": "videos",
    "enlace": "enlaces",
    "enlaces": "enlaces",
    "link": "enlaces",
    "links": "enlaces",
    "url": "enlaces",
    "urls": "enlaces",
    "archivo": "archivos",
    "archivos": "archivos",
    "file": "archivos",
    "files": "archivos",
    "adjunto": "archivos",
    "adjuntos": "archivos",
    "embed": "embeds",
    "embeds": "embeds",
    "invitacion": "invitaciones",
    "invitaciones": "invitaciones",
    "invitación": "invitaciones",
    "invite": "invitaciones",
    "invites": "invitaciones",
    "mencion": "menciones",
    "menciones": "menciones",
    "mención": "menciones",
    "mention": "menciones",
    "mentions": "menciones",
    "ping": "menciones",
    "pings": "menciones",
}

_PURGE_FILTER_CHOICES = [
    app_commands.Choice(name="Solo bots", value="bots"),
    app_commands.Choice(name="Solo humanos", value="humanos"),
    app_commands.Choice(name="Solo imágenes / GIFs", value="imagenes"),
    app_commands.Choice(name="Solo audios / notas de voz", value="audios"),
    app_commands.Choice(name="Solo videos", value="videos"),
    app_commands.Choice(name="Solo enlaces", value="enlaces"),
    app_commands.Choice(name="Solo archivos adjuntos", value="archivos"),
    app_commands.Choice(name="Solo embeds", value="embeds"),
    app_commands.Choice(name="Solo invitaciones", value="invitaciones"),
    app_commands.Choice(name="Solo menciones", value="menciones"),
]


def parse_purge_amount(raw: Any) -> tuple[int | None, str | None]:
    """Parsea cantidad de `/purge` (`0`..`500` o `max` = 500)."""
    token = str(raw or "").strip().lower()
    if not token:
        return None, f"Indica una cantidad entre **0** y **{PURGE_MAX_MESSAGES}** o **`max`** ({PURGE_MAX_MESSAGES})."
    if token in ("max", "maximo", "máximo", "all", "todo"):
        return PURGE_MAX_MESSAGES, None
    if re.fullmatch(r"\d+", token):
        val = int(token)
        if 0 <= val <= PURGE_MAX_MESSAGES:
            return val, None
        return None, f"La cantidad máxima permitida es **{PURGE_MAX_MESSAGES}** (o usa **`max`**)."
    return None, f"Cantidad inválida (`{token[:24]}`). Usa un número de **0** a **{PURGE_MAX_MESSAGES}** o **`max`**."


def normalize_purge_filter(raw: Any) -> str | None:
    token = str(raw or "").strip().lower()
    if not token or token in ("todos", "all", "none", "ninguno"):
        return None
    return PURGE_FILTER_ALIASES.get(token)


def _message_matches_purge_filter(
    message: Any,
    *,
    filtro: str | None = None,
    usuario_id: int | None = None,
    contiene: str | None = None,
) -> bool:
    author = getattr(message, "author", None)
    if usuario_id is not None:
        if int(getattr(author, "id", 0) or 0) != int(usuario_id):
            return False

    content = str(getattr(message, "content", "") or "")
    if contiene:
        if contiene.lower() not in content.lower():
            return False

    if not filtro:
        return True

    if filtro == "bots":
        return bool(getattr(author, "bot", False))
    if filtro == "humanos":
        return not bool(getattr(author, "bot", False))

    attachments = getattr(message, "attachments", None) or ()
    embeds = getattr(message, "embeds", None) or ()

    if filtro == "imagenes":
        for att in attachments:
            ct = str(getattr(att, "content_type", "") or "").lower()
            fn = str(getattr(att, "filename", "") or "").lower()
            if ct.startswith("image/") or any(fn.endswith(ext) for ext in _PURGE_IMAGE_EXTS):
                return True
        for emb in embeds:
            etype = str(getattr(emb, "type", "") or "").lower()
            img = getattr(emb, "image", None)
            thumb = getattr(emb, "thumbnail", None)
            if (
                etype in ("image", "gifv")
                or (img and getattr(img, "url", None))
                or (thumb and getattr(thumb, "url", None))
            ):
                return True
        return bool(_PURGE_IMAGE_URL_RE.search(content))

    if filtro == "audios":
        flags = getattr(message, "flags", None)
        if flags is not None and bool(getattr(flags, "voice", False)):
            return True
        for att in attachments:
            ct = str(getattr(att, "content_type", "") or "").lower()
            fn = str(getattr(att, "filename", "") or "").lower()
            if ct.startswith("audio/") or any(fn.endswith(ext) for ext in _PURGE_AUDIO_EXTS):
                return True
        return False

    if filtro == "videos":
        for att in attachments:
            ct = str(getattr(att, "content_type", "") or "").lower()
            fn = str(getattr(att, "filename", "") or "").lower()
            if ct.startswith("video/") or any(fn.endswith(ext) for ext in _PURGE_VIDEO_EXTS):
                return True
        for emb in embeds:
            etype = str(getattr(emb, "type", "") or "").lower()
            vid = getattr(emb, "video", None)
            if etype == "video" or (vid and getattr(vid, "url", None)):
                return True
        return False

    if filtro == "enlaces":
        return bool(_PURGE_URL_RE.search(content))

    if filtro == "archivos":
        return bool(attachments)

    if filtro == "embeds":
        return bool(embeds)

    if filtro == "invitaciones":
        return bool(_PURGE_INVITE_RE.search(content))

    if filtro == "menciones":
        return bool(
            getattr(message, "mentions", None)
            or getattr(message, "role_mentions", None)
            or getattr(message, "mention_everyone", False)
            or _PURGE_MENTION_RE.search(content)
        )

    return True


async def _exec_purge(
    client,
    interaction,
    cantidad: Any,
    *,
    filtro: str | None = None,
    usuario: discord.Member | None = None,
    contiene: str | None = None,
    before_message: Any = None,
    auto_delete_reply: bool = False,
) -> None:
    store = client.service.store
    if not interaction.guild_id or interaction.guild is None:
        await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
        return
    if not _has_guild_perm(interaction, "manage_messages"):
        await _send(interaction, "Necesitas el permiso **Gestionar mensajes**.", ephemeral=True)
        return

    amount, amt_err = parse_purge_amount(cantidad)
    if amt_err or amount is None:
        await _send(interaction, amt_err or "Cantidad inválida.", ephemeral=True)
        return

    norm_filter: str | None = None
    if filtro is not None and str(filtro).strip():
        raw_f = getattr(filtro, "value", filtro)
        norm_filter = normalize_purge_filter(raw_f)
        if norm_filter is None and str(raw_f).strip().lower() not in ("todos", "all", "none", "ninguno"):
            valid_list = ", ".join(f"`{k}`" for k in PURGE_FILTER_LABELS)
            await _send(
                interaction,
                f"Filtro desconocido (`{str(raw_f)[:30]}`). Opciones: {valid_list}.",
                ephemeral=True,
            )
            return

    clean_contains = str(contiene or "").strip()[:120] or None
    channel = interaction.channel
    purge_fn = getattr(channel, "purge", None)
    if not callable(purge_fn):
        await _send(interaction, "Este canal no soporta borrado masivo de mensajes.", ephemeral=True)
        return

    me = getattr(interaction.guild, "me", None)
    if me is not None and callable(getattr(channel, "permissions_for", None)):
        bot_ch_perms = channel.permissions_for(me)
        missing = []
        if not getattr(bot_ch_perms, "manage_messages", True):
            missing.append("**Gestionar mensajes**")
        if not getattr(bot_ch_perms, "read_message_history", True):
            missing.append("**Leer el historial de mensajes**")
        if missing:
            await _send(
                interaction,
                f"Me faltan permisos en este canal para borrar mensajes: {', '.join(missing)}.",
                ephemeral=True,
            )
            return

    if amount == 0:
        emb = _mod_embed("Limpieza completada", "No se borró ningún mensaje (cantidad: `0`).")
        if auto_delete_reply and hasattr(channel, "send"):
            try:
                await channel.send(embed=emb, delete_after=5, allowed_mentions=NO_MENTIONS)
                return
            except discord.HTTPException:
                pass
        await _send(interaction, embed=emb, ephemeral=True)
        return

    deferred = False
    if not auto_delete_reply:
        defer_fn = getattr(getattr(interaction, "response", None), "defer", None)
        if callable(defer_fn):
            await defer_fn(ephemeral=True, thinking=True)
            deferred = True

    has_criteria = bool(norm_filter or usuario is not None or clean_contains)
    purge_kwargs: dict[str, Any] = {}
    if before_message is not None:
        purge_kwargs["before"] = before_message

    if has_criteria:
        matched = 0
        uid = int(usuario.id) if usuario is not None else None

        def _check(msg: Any) -> bool:
            nonlocal matched
            if matched >= amount:
                return False
            if not _message_matches_purge_filter(
                msg,
                filtro=norm_filter,
                usuario_id=uid,
                contiene=clean_contains,
            ):
                return False
            matched += 1
            return True

        purge_kwargs["limit"] = min(max(amount * 5, 100), 1000)
        purge_kwargs["check"] = _check
    else:
        purge_kwargs["limit"] = amount

    try:
        deleted = await purge_fn(**purge_kwargs)
    except discord.Forbidden:
        await _send(interaction, "No tengo permiso para borrar mensajes en este canal.", ephemeral=True, deferred=deferred)
        return
    except discord.HTTPException as exc:
        await _send(interaction, f"Error al borrar mensajes: {exc}", ephemeral=True, deferred=deferred)
        return

    count = len(deleted or ())
    target_id = int(usuario.id) if usuario is not None else int(getattr(channel, "id", 0) or 0)
    ch_name = sanitize_text(getattr(channel, "name", str(getattr(channel, "id", ""))), max_len=60)
    filter_parts: list[str] = []
    if norm_filter:
        filter_parts.append(PURGE_FILTER_LABELS.get(norm_filter, norm_filter))
    if usuario is not None:
        filter_parts.append(_user_label(usuario))
    if clean_contains:
        filter_parts.append(f"contiene: {clean_contains[:40]}")

    reason = f"{count} mensaje(s) eliminados en #{ch_name}"
    if filter_parts:
        reason += f" (filtro: {', '.join(filter_parts)})"

    case_id = _record_case(
        store.db,
        int(interaction.guild_id),
        "purge",
        target_id,
        int(interaction.user.id),
        reason=reason,
    )
    await _emit_mod_audit(
        client,
        interaction.guild,
        case_id=case_id,
        action="purge",
        target_text=f"<#{getattr(channel, 'id', 0)}>" + (f" · <@{usuario.id}>" if usuario else ""),
        moderator=interaction.user,
        reason=reason,
    )
    desc = f"{_check_prefix(client)}Se eliminaron **{count}** mensaje(s) en <#{getattr(channel, 'id', 0)}>."
    if norm_filter:
        desc += f"\n• **Filtro:** {PURGE_FILTER_LABELS.get(norm_filter, norm_filter)}"
    if usuario is not None:
        desc += f"\n• **Usuario:** <@{usuario.id}>"
    if clean_contains:
        desc += f"\n• **Contiene:** `{sanitize_text(clean_contains, max_len=60)}`"

    emb = _mod_embed("Limpieza completada", desc, footer=f"Caso #{case_id}")
    if auto_delete_reply and hasattr(channel, "send"):
        try:
            await channel.send(embed=emb, delete_after=5, allowed_mentions=NO_MENTIONS)
            return
        except discord.HTTPException:
            pass
    await _send(interaction, embed=emb, ephemeral=True, deferred=deferred)


async def handle_prefix_purge(
    client,
    message,
    rest: str,
    *,
    reply_message=None,
) -> bool:
    """Ejecuta `.purge` / `.clean` con argumentos flexibles en cualquier orden (ej. `.clean max`, `.purge 50 bots`, `.clean 100 @user`)."""
    del reply_message
    guild = getattr(message, "guild", None)
    if guild is None:
        await message.reply("Este comando solo funciona dentro de un servidor.", allowed_mentions=NO_MENTIONS, mention_author=False)
        return True

    prefix = client.service.store.guild_prefix(guild.id)
    perms = getattr(message.author, "guild_permissions", None)
    if not (perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_messages", False))):
        await message.reply(
            "Necesitas el permiso **Gestionar mensajes**.",
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return True

    raw = str(rest or "").strip()
    if not raw:
        filters_txt = ", ".join(f"`{k}`" for k in PURGE_FILTER_LABELS)
        await message.reply(
            embed=_mod_embed(
                "Uso de purge / clean",
                (
                    f"`{prefix}purge <0-500|max> [filtro] [@usuario]`\n"
                    f"`{prefix}clean <0-500|max> [filtro] [@usuario]`\n\n"
                    f"**Ejemplos:** `{prefix}purge 50` · `{prefix}clean max` · `{prefix}purge 100 bots` · "
                    f"`{prefix}clean 50 imagenes` · `{prefix}purge 40 @usuario`\n"
                    f"**Filtros:** {filters_txt}"
                ),
            ),
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return True

    tokens = raw.split()
    amount_tok: str | None = None
    filter_tok: str | None = None
    target_member: discord.Member | None = None
    extra_text: list[str] = []

    mention_re = re.compile(r"^<@!?(\d+)>$")
    for tok in tokens:
        m_user = mention_re.match(tok)
        if m_user and target_member is None:
            uid = int(m_user.group(1))
            mem = guild.get_member(uid) if hasattr(guild, "get_member") else None
            if mem is None and hasattr(guild, "fetch_member"):
                try:
                    mem = await guild.fetch_member(uid)
                except Exception:
                    mem = None
            if mem is not None:
                target_member = mem
                continue
        low = tok.lower()
        if low.startswith("contiene:"):
            extra_text.append(tok.split(":", 1)[1])
            continue
        if amount_tok is None and (low in ("max", "maximo", "máximo", "all", "todo") or re.fullmatch(r"\d+", low)):
            amount_tok = low
            continue
        if filter_tok is None and normalize_purge_filter(low) is not None:
            filter_tok = normalize_purge_filter(low)
            continue
        if re.fullmatch(r"\d{17,20}", low) and target_member is None:
            mem = guild.get_member(int(low)) if hasattr(guild, "get_member") else None
            if mem is not None:
                target_member = mem
                continue
        extra_text.append(tok)

    if amount_tok is None:
        await message.reply(
            f"Debes indicar la cantidad (`0-{PURGE_MAX_MESSAGES}` o `max`). Ej: `{prefix}clean 50` o `{prefix}purge max bots`.",
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return True

    # Verificar cantidad válida antes de borrar el mensaje comando
    amt_val, amt_err = parse_purge_amount(amount_tok)
    if amt_err or amt_val is None:
        await message.reply(amt_err or "Cantidad inválida.", allowed_mentions=NO_MENTIONS, mention_author=False)
        return True

    contiene_str = " ".join(x for x in extra_text if x).strip() or None

    # Borrar el propio mensaje `.purge`/`.clean` para que no ensucie el canal ni cuente contra el límite
    try:
        await message.delete()
    except discord.HTTPException:
        pass

    class _SimplePrefixCtx:
        def __init__(self, msg):
            self.guild = msg.guild
            self.guild_id = getattr(msg.guild, "id", None)
            self.channel = msg.channel
            self.user = msg.author
            self.response = SimpleNamespace(
                is_done=lambda: False,
                send_message=self._send_ch,
            )
            self.followup = SimpleNamespace(send=self._send_ch)

        async def _send_ch(self, content=None, *, embed=None, ephemeral=False, allowed_mentions=None, **kw):
            del ephemeral, kw
            await self.channel.send(
                content=content,
                embed=embed,
                delete_after=5,
                allowed_mentions=allowed_mentions or NO_MENTIONS,
            )

    await _exec_purge(
        client,
        _SimplePrefixCtx(message),
        amount_tok,
        filtro=filter_tok,
        usuario=target_member,
        contiene=contiene_str,
        before_message=message,
        auto_delete_reply=True,
    )
    return True


def register_mod_audit_commands(client) -> None:
    """Registra el grupo `/mod` (16 subcomandos)."""
    service = client.service
    store = service.store
    init_mod_tables(store.db)

    mod_group = app_commands.Group(
        name="mod",
        description="Moderación del servidor, moderación IA y auditoría",
        guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )

    # 1) /mod ban
    @mod_group.command(name="ban", description="Banea a un miembro del servidor.")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(
        usuario="Miembro a banear",
        motivo="Motivo del baneo (opcional)",
        borrar_dias="Días de historial de mensajes a borrar (0-7)",
    )
    async def mod_ban(
        interaction: discord.Interaction,
        usuario: discord.Member,
        motivo: str | None = None,
        borrar_dias: app_commands.Range[int, 0, 7] = 0,
    ):
        await _exec_ban(client, interaction, usuario, motivo=motivo, borrar_dias=borrar_dias)

    # 2) /mod unban
    @mod_group.command(name="unban", description="Revoca el baneo de un usuario por su ID.")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.describe(
        usuario_id="ID numérico del usuario baneado",
        motivo="Motivo del desbaneo (opcional)",
    )
    async def mod_unban(
        interaction: discord.Interaction,
        usuario_id: str,
        motivo: str | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "ban_members"):
            await _send(interaction, "Necesitas el permiso **Banear miembros**.", ephemeral=True)
            return
        guild = interaction.guild
        bot_member = _bot_member_for(guild, client)
        if not _bot_has_perm(bot_member, "ban_members"):
            await _send(interaction, "No tengo permiso de **Banear miembros**.", ephemeral=True)
            return

        cleaned_id = re.sub(r"\D+", "", str(usuario_id or ""))
        if not cleaned_id or int(cleaned_id) <= 0:
            await _send(interaction, "Indica un ID de usuario numérico válido.", ephemeral=True)
            return
        uid = int(cleaned_id)
        clean_reason = " ".join(str(motivo or "").split())[:400]
        deferred = await _try_defer(interaction, ephemeral=False)
        try:
            await guild.unban(discord.Object(id=uid), reason=_audit_reason(interaction.user, clean_reason))
        except discord.NotFound:
            await _send(
                interaction,
                f"El usuario `{uid}` no figura en la lista de baneos.",
                ephemeral=True,
                deferred=deferred,
            )
            return
        except discord.Forbidden:
            await _send(
                interaction,
                "No tengo permisos suficientes para desbanear a ese usuario.",
                ephemeral=True,
                deferred=deferred,
            )
            return
        except discord.HTTPException as exc:
            await _send(
                interaction,
                f"No se pudo completar el desbaneo: {exc}",
                ephemeral=True,
                deferred=deferred,
            )
            return

        case_id = _record_case(
            store.db,
            int(guild.id),
            "unban",
            uid,
            int(interaction.user.id),
            reason=clean_reason,
        )
        await _emit_mod_audit(
            client,
            guild,
            case_id=case_id,
            action="unban",
            target_text=f"<@{uid}> (`{uid}`)",
            moderator=interaction.user,
            reason=clean_reason or "Sin motivo",
        )
        desc = (
            f"{_check_prefix(client)}El usuario <@{uid}> (`{uid}`) ha sido desbaneado.\n\n"
            f"• **Motivo:** {clean_reason or 'Sin motivo'}"
        )
        await _send(
            interaction,
            embed=_mod_embed("Usuario desbaneado", desc, footer=f"Caso #{case_id}"),
            deferred=deferred,
        )

    # 3) /mod kick
    @mod_group.command(name="kick", description="Expulsa a un miembro del servidor.")
    @app_commands.checks.has_permissions(kick_members=True)
    @app_commands.describe(
        usuario="Miembro a expulsar",
        motivo="Motivo de la expulsión (opcional)",
    )
    async def mod_kick(
        interaction: discord.Interaction,
        usuario: discord.Member,
        motivo: str | None = None,
    ):
        await _exec_kick(client, interaction, usuario, motivo=motivo)

    # 4) /mod aislar
    @mod_group.command(name="aislar", description="Aísla temporalmente a un miembro (máx. 28 días).")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(
        usuario="Miembro a aislar",
        duracion="Duración del aislamiento (ej. 10m, 2h, 1d, máx. 28d)",
        motivo="Motivo del aislamiento (opcional)",
    )
    async def mod_aislar(
        interaction: discord.Interaction,
        usuario: discord.Member,
        duracion: str,
        motivo: str | None = None,
    ):
        await _exec_timeout(client, interaction, usuario, duracion=duracion, motivo=motivo)

    # 5) /mod desaislar
    @mod_group.command(name="desaislar", description="Retira el aislamiento activo de un miembro.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(
        usuario="Miembro al que retirar el aislamiento",
        motivo="Motivo (opcional)",
    )
    async def mod_desaislar(
        interaction: discord.Interaction,
        usuario: discord.Member,
        motivo: str | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "moderate_members"):
            await _send(interaction, "Necesitas el permiso **Aislar miembros**.", ephemeral=True)
            return
        guild = interaction.guild
        bot_member = _bot_member_for(guild, client)
        if not _bot_has_perm(bot_member, "moderate_members"):
            await _send(interaction, "No tengo permiso de **Aislar miembros**.", ephemeral=True)
            return
        err = check_mod_hierarchy(guild, interaction.user, usuario, bot_member)
        if err:
            await _send(interaction, err, ephemeral=True)
            return

        clean_reason = " ".join(str(motivo or "").split())[:400]
        deferred = await _try_defer(interaction, ephemeral=False)
        try:
            await usuario.timeout(None, reason=_audit_reason(interaction.user, clean_reason))
        except discord.Forbidden:
            await _send(
                interaction,
                "No tengo permisos o jerarquía para retirar el aislamiento.",
                ephemeral=True,
                deferred=deferred,
            )
            return
        except discord.HTTPException as exc:
            await _send(
                interaction,
                f"No se pudo retirar el aislamiento: {exc}",
                ephemeral=True,
                deferred=deferred,
            )
            return

        case_id = _record_case(
            store.db,
            int(guild.id),
            "untimeout",
            int(usuario.id),
            int(interaction.user.id),
            reason=clean_reason,
        )
        await _emit_mod_audit(
            client,
            guild,
            case_id=case_id,
            action="untimeout",
            target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
            moderator=interaction.user,
            reason=clean_reason or "Sin motivo",
        )
        desc = (
            f"{_check_prefix(client)}Se ha retirado el aislamiento a **{_user_label(usuario)}** (<@{usuario.id}>).\n\n"
            f"• **Motivo:** {clean_reason or 'Sin motivo'}"
        )
        await _send(
            interaction,
            embed=_mod_embed("Aislamiento retirado", desc, footer=f"Caso #{case_id}"),
            deferred=deferred,
        )

    # 6) /mod warn
    @mod_group.command(name="warn", description="Registra una advertencia formal a un miembro.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(
        usuario="Miembro a advertir",
        motivo="Motivo de la advertencia",
    )
    async def mod_warn(
        interaction: discord.Interaction,
        usuario: discord.Member,
        motivo: str,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "moderate_members"):
            await _send(interaction, "Necesitas el permiso **Aislar miembros**.", ephemeral=True)
            return
        guild = interaction.guild
        bot_member = _bot_member_for(guild, client)
        err = check_mod_hierarchy(guild, interaction.user, usuario, bot_member)
        if err:
            await _send(interaction, err, ephemeral=True)
            return

        clean_reason = " ".join(str(motivo or "").split())[:500]
        if not clean_reason:
            await _send(interaction, "Debes indicar un motivo para la advertencia.", ephemeral=True)
            return

        deferred = await _try_defer(interaction, ephemeral=False)
        warn_id, total_warns = _add_warning(
            store.db, int(guild.id), int(usuario.id), int(interaction.user.id), clean_reason
        )
        case_id = _record_case(
            store.db,
            int(guild.id),
            "warn",
            int(usuario.id),
            int(interaction.user.id),
            reason=clean_reason,
        )

        dm_emb = _mod_embed(
            f"Has recibido una advertencia en {sanitize_text(getattr(guild, 'name', 'el servidor'), max_len=80)}",
            f"• **Motivo:** {clean_reason}\n"
            f"• **Advertencias acumuladas:** {total_warns}\n\n"
            "Por favor, respeta las normas del servidor para evitar sanciones mayores.",
            footer=f"Advertencia #{warn_id}",
        )
        dm_sent = await _try_dm_user(usuario, dm_emb, lang=_guild_lang_from_bot(client, guild.id))

        await _emit_mod_audit(
            client,
            guild,
            case_id=case_id,
            action="warn",
            target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
            moderator=interaction.user,
            reason=clean_reason,
            extra=f"Advertencia #{warn_id} · Total: {total_warns}",
        )
        desc = (
            f"{_check_prefix(client)}Advertencia registrada para **{_user_label(usuario)}** (<@{usuario.id}>).\n\n"
            f"• **Motivo:** {clean_reason}\n"
            f"• **Total de advertencias:** **{total_warns}**\n"
            f"• **Aviso por MD:** {'Enviado' if dm_sent else 'No entregado (MDs cerrados)'}"
        )
        await _send(
            interaction,
            embed=_mod_embed("Advertencia registrada", desc, footer=f"Caso #{case_id} · Warn #{warn_id}"),
            deferred=deferred,
        )

    # 7) /mod warnings
    @mod_group.command(name="warnings", description="Lista las advertencias activas de un miembro.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(usuario="Miembro cuyas advertencias consultar")
    async def mod_warnings(
        interaction: discord.Interaction,
        usuario: discord.Member,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "moderate_members"):
            await _send(interaction, "Necesitas el permiso **Aislar miembros**.", ephemeral=True)
            return
        rows = _list_warnings(store.db, int(interaction.guild_id), int(usuario.id), limit=20)
        if not rows:
            emb = _mod_embed(
                f"Advertencias de {_user_label(usuario)}",
                f"<@{usuario.id}> no tiene advertencias registradas en este servidor.",
            )
            await _send(interaction, embed=emb, ephemeral=True)
            return
        lines = [
            f"• **#{r['id']}** · <t:{int(r['created_at'])}:R> · por <@{r['moderator_id']}>\n"
            f"  {sanitize_text(r['reason'], max_len=180)}"
            for r in rows
        ]
        emb = _mod_embed(
            f"Advertencias de {_user_label(usuario)} ({len(rows)})",
            "\n".join(lines),
            footer=f"Usuario ID: {usuario.id}",
        )
        await _send(interaction, embed=emb, ephemeral=True)

    # 8) /mod clearwarnings
    @mod_group.command(name="clearwarnings", description="Limpia todas las advertencias de un miembro.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(usuario="Miembro al que limpiar las advertencias")
    async def mod_clearwarnings(
        interaction: discord.Interaction,
        usuario: discord.Member,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "administrator", "moderate_members"):
            await _send(
                interaction,
                "Necesitas permisos de **Administrador** o **Aislar miembros**.",
                ephemeral=True,
            )
            return
        bot_member = _bot_member_for(interaction.guild, client)
        err = check_mod_hierarchy(interaction.guild, interaction.user, usuario, bot_member)
        if err:
            await _send(interaction, err, ephemeral=True)
            return
        removed = _clear_warnings(store.db, int(interaction.guild_id), int(usuario.id))
        case_id = _record_case(
            store.db,
            int(interaction.guild_id),
            "clearwarnings",
            int(usuario.id),
            int(interaction.user.id),
            reason=f"{removed} advertencia(s) eliminada(s)",
        )
        await _emit_mod_audit(
            client,
            interaction.guild,
            case_id=case_id,
            action="clearwarnings",
            target_text=f"<@{usuario.id}> ({_user_label(usuario)})",
            moderator=interaction.user,
            extra=f"Advertencias eliminadas: {removed}",
        )
        desc = (
            f"{_check_prefix(client)}Se limpiaron **{removed}** advertencia(s) de **{_user_label(usuario)}** (<@{usuario.id}>)."
            if removed
            else f"**{_user_label(usuario)}** (<@{usuario.id}>) no tenía advertencias."
        )
        await _send(interaction, embed=_mod_embed("Advertencias limpiadas", desc, footer=f"Caso #{case_id}"), ephemeral=True)

    # 9) /mod purge
    @mod_group.command(
        name="purge",
        description="Borra hasta 500 mensajes (o 'max') con filtros de bots, humanos, imágenes, audios o enlaces.",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.choices(filtro=_PURGE_FILTER_CHOICES)
    @app_commands.describe(
        cantidad="Cantidad de mensajes a borrar (0-500) o 'max' (500)",
        usuario="Opcional: borrar solo mensajes de este miembro",
        filtro="Opcional: borrar solo bots, humanos, imágenes, audios, videos, enlaces, etc.",
        contiene="Opcional: borrar solo mensajes que contengan este texto",
    )
    async def mod_purge(
        interaction: discord.Interaction,
        cantidad: str,
        usuario: discord.Member | None = None,
        filtro: str | None = None,
        contiene: str | None = None,
    ):
        await _exec_purge(
            client,
            interaction,
            cantidad,
            filtro=filtro,
            usuario=usuario,
            contiene=contiene,
        )

    # 10) /mod slowmode
    @mod_group.command(name="slowmode", description="Configura el modo lento de un canal (0-21600s).")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(
        segundos="Intervalo en segundos (0 para desactivar, máximo 21600)",
        canal="Canal objetivo (por defecto el actual)",
    )
    async def mod_slowmode(
        interaction: discord.Interaction,
        segundos: app_commands.Range[int, 0, 21600],
        canal: discord.TextChannel | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "manage_channels"):
            await _send(interaction, "Necesitas el permiso **Gestionar canales**.", ephemeral=True)
            return
        target_ch = canal or interaction.channel
        if target_ch is None or not callable(getattr(target_ch, "edit", None)):
            await _send(interaction, "No se pudo editar el modo lento de este canal.", ephemeral=True)
            return
        secs = max(0, min(21600, int(segundos)))
        try:
            await target_ch.edit(slowmode_delay=secs, reason=_audit_reason(interaction.user, f"slowmode {secs}s"))
        except discord.Forbidden:
            await _send(interaction, "No tengo permisos para editar ese canal.", ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _send(interaction, f"No se pudo ajustar el modo lento: {exc}", ephemeral=True)
            return

        case_id = _record_case(
            store.db,
            int(interaction.guild_id),
            "slowmode",
            int(getattr(target_ch, "id", 0) or 0),
            int(interaction.user.id),
            reason=f"Modo lento a {secs}s",
            duration_seconds=secs,
        )
        await _emit_mod_audit(
            client,
            interaction.guild,
            case_id=case_id,
            action="slowmode",
            target_text=f"<#{getattr(target_ch, 'id', 0)}>",
            moderator=interaction.user,
            duration_seconds=secs,
        )
        state = f"activado en **{_fmt_duration(secs)}**" if secs > 0 else "**desactivado**"
        desc = f"{_check_prefix(client)}Modo lento {state} en <#{getattr(target_ch, 'id', 0)}>."
        await _send(interaction, embed=_mod_embed("Modo lento actualizado", desc, footer=f"Caso #{case_id}"))

    # 11) /mod lock
    @mod_group.command(name="lock", description="Bloquea el envío de mensajes de @everyone en un canal.")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(
        canal="Canal a bloquear (por defecto el actual)",
        motivo="Motivo del bloqueo (opcional)",
    )
    async def mod_lock(
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
        motivo: str | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "manage_channels"):
            await _send(interaction, "Necesitas el permiso **Gestionar canales**.", ephemeral=True)
            return
        target_ch = canal or interaction.channel
        default_role = getattr(interaction.guild, "default_role", None)
        if target_ch is None or default_role is None or not callable(getattr(target_ch, "set_permissions", None)):
            await _send(interaction, "No se pudo bloquear este canal.", ephemeral=True)
            return

        clean_reason = " ".join(str(motivo or "").split())[:400]
        ow_getter = getattr(target_ch, "overwrites_for", None)
        overwrite = ow_getter(default_role) if callable(ow_getter) else discord.PermissionOverwrite()
        if overwrite is None:
            overwrite = discord.PermissionOverwrite()
        overwrite.send_messages = False
        try:
            await target_ch.set_permissions(
                default_role,
                overwrite=overwrite,
                reason=_audit_reason(interaction.user, clean_reason or "Bloqueo de canal"),
            )
        except discord.Forbidden:
            await _send(interaction, "No tengo permisos para modificar sobrescrituras en ese canal.", ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _send(interaction, f"No se pudo bloquear el canal: {exc}", ephemeral=True)
            return

        case_id = _record_case(
            store.db,
            int(interaction.guild_id),
            "lock",
            int(getattr(target_ch, "id", 0) or 0),
            int(interaction.user.id),
            reason=clean_reason,
        )
        await _emit_mod_audit(
            client,
            interaction.guild,
            case_id=case_id,
            action="lock",
            target_text=f"<#{getattr(target_ch, 'id', 0)}>",
            moderator=interaction.user,
            reason=clean_reason or "Sin motivo",
        )
        desc = (
            f"{_check_prefix(client)}Canal <#{getattr(target_ch, 'id', 0)}> bloqueado para `@everyone`.\n\n"
            f"• **Motivo:** {clean_reason or 'Sin motivo'}"
        )
        await _send(interaction, embed=_mod_embed("Canal bloqueado", desc, footer=f"Caso #{case_id}"))

    # 12) /mod unlock
    @mod_group.command(name="unlock", description="Desbloquea el envío de mensajes de @everyone en un canal.")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(canal="Canal a desbloquear (por defecto el actual)")
    async def mod_unlock(
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "manage_channels"):
            await _send(interaction, "Necesitas el permiso **Gestionar canales**.", ephemeral=True)
            return
        target_ch = canal or interaction.channel
        default_role = getattr(interaction.guild, "default_role", None)
        if target_ch is None or default_role is None or not callable(getattr(target_ch, "set_permissions", None)):
            await _send(interaction, "No se pudo desbloquear este canal.", ephemeral=True)
            return

        ow_getter = getattr(target_ch, "overwrites_for", None)
        overwrite = ow_getter(default_role) if callable(ow_getter) else discord.PermissionOverwrite()
        if overwrite is None:
            overwrite = discord.PermissionOverwrite()
        overwrite.send_messages = None
        try:
            await target_ch.set_permissions(
                default_role,
                overwrite=overwrite,
                reason=_audit_reason(interaction.user, "Desbloqueo de canal"),
            )
        except discord.Forbidden:
            await _send(interaction, "No tengo permisos para modificar sobrescrituras en ese canal.", ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _send(interaction, f"No se pudo desbloquear el canal: {exc}", ephemeral=True)
            return

        case_id = _record_case(
            store.db,
            int(interaction.guild_id),
            "unlock",
            int(getattr(target_ch, "id", 0) or 0),
            int(interaction.user.id),
        )
        await _emit_mod_audit(
            client,
            interaction.guild,
            case_id=case_id,
            action="unlock",
            target_text=f"<#{getattr(target_ch, 'id', 0)}>",
            moderator=interaction.user,
        )
        desc = f"{_check_prefix(client)}Canal <#{getattr(target_ch, 'id', 0)}> desbloqueado (`@everyone` restaurado)."
        await _send(interaction, embed=_mod_embed("Canal desbloqueado", desc, footer=f"Caso #{case_id}"))

    # 13) /mod historial
    @mod_group.command(name="historial", description="Muestra los últimos 15 casos de moderación del servidor.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(usuario="Opcional: filtrar casos por usuario")
    async def mod_historial(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "moderate_members"):
            await _send(interaction, "Necesitas el permiso **Aislar miembros**.", ephemeral=True)
            return
        rows = _list_cases(
            store.db,
            int(interaction.guild_id),
            target_id=int(usuario.id) if usuario is not None else None,
            limit=15,
        )
        title = (
            f"Historial de moderación · {_user_label(usuario)}"
            if usuario is not None
            else "Historial reciente de moderación"
        )
        if not rows:
            await _send(
                interaction,
                embed=_mod_embed(title, "No hay casos de moderación registrados."),
                ephemeral=True,
            )
            return
        lines: list[str] = []
        for r in rows:
            act = _ACTION_LABELS.get(r["action"], r["action"])
            dur = f" ({_fmt_duration(int(r['duration_seconds']))})" if int(r.get("duration_seconds") or 0) > 0 else ""
            rsn = sanitize_text(r.get("reason") or "", max_len=100)
            rsn_part = f" — {rsn}" if rsn else ""
            is_channel_target = r["action"] in ("slowmode", "lock", "unlock") or (
                r["action"] == "purge" and "(filtro:" not in str(r.get("reason") or "")
            )
            target_fmt = f"<#{r['target_id']}>" if is_channel_target else f"<@{r['target_id']}>"
            lines.append(
                f"• **#{r['id']} {act}{dur}** · Objetivo {target_fmt} · Mod <@{r['moderator_id']}> · "
                f"<t:{int(r['created_at'])}:R>{rsn_part}"
            )
        await _send(
            interaction,
            embed=_mod_embed(title, "\n".join(lines), footer=f"Mostrando {len(rows)} caso(s)"),
            ephemeral=True,
        )

    # 14) /mod analizar (Auditoría IA de moderación del canal)
    @mod_group.command(name="analizar", description="Analiza con IA los mensajes recientes del canal.")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.describe(
        cantidad="Cantidad de mensajes a analizar (10-50, por defecto 30)",
        usuario="Opcional: analizar solo mensajes de este miembro",
    )
    async def mod_analizar(
        interaction: discord.Interaction,
        cantidad: app_commands.Range[int, 10, 50] = 30,
        usuario: discord.Member | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "moderate_members"):
            await _send(interaction, "Necesitas el permiso **Aislar miembros**.", ephemeral=True)
            return
        channel = interaction.channel
        hist_fn = getattr(channel, "history", None)
        if not callable(hist_fn):
            await _send(interaction, "No se puede leer el historial de este canal.", ephemeral=True)
            return
        perms_fn = getattr(channel, "permissions_for", None)
        if callable(perms_fn):
            member = interaction.user
            if not isinstance(member, discord.Member):
                get_member = getattr(interaction.guild, "get_member", None)
                if callable(get_member):
                    resolved = get_member(getattr(member, "id", 0))
                    if resolved is not None:
                        member = resolved
            try:
                ch_perms = perms_fn(member)
            except (discord.ClientException, AttributeError, TypeError):
                ch_perms = None
            if ch_perms is None or not (
                bool(getattr(ch_perms, "view_channel", False))
                and bool(getattr(ch_perms, "read_message_history", False))
            ):
                await _send(
                    interaction,
                    "Necesitas permisos de **Ver canal** y **Leer historial de mensajes** en este canal para analizarlo.",
                    ephemeral=True,
                )
                return

        deferred = False
        defer_fn = getattr(getattr(interaction, "response", None), "defer", None)
        if callable(defer_fn):
            await defer_fn(ephemeral=True, thinking=True)
            deferred = True

        target_n = max(10, min(50, int(cantidad or 30)))
        fetch_limit = min(target_n * 4, 200) if usuario is not None else target_n
        collected: list[tuple[str, str]] = []
        try:
            async for msg in hist_fn(limit=fetch_limit):
                auth = getattr(msg, "author", None)
                if auth is not None and getattr(auth, "bot", False):
                    continue
                if usuario is not None and int(getattr(auth, "id", 0) or 0) != int(usuario.id):
                    continue
                txt = str(getattr(msg, "content", "") or "").strip()
                if not txt:
                    continue
                collected.append((_user_label(auth), txt))
                if len(collected) >= target_n:
                    break
        except discord.Forbidden:
            await _send(interaction, "No tengo permiso para leer el historial de este canal.", ephemeral=True, deferred=deferred)
            return
        except discord.HTTPException as exc:
            await _send(interaction, f"Error leyendo mensajes del canal: {exc}", ephemeral=True, deferred=deferred)
            return

        collected.reverse()
        if not collected:
            await _send(
                interaction,
                embed=_mod_embed(
                    "Auditoría IA de moderación",
                    "No se encontraron mensajes de texto recientes con los filtros indicados.",
                ),
                ephemeral=True,
                deferred=deferred,
            )
            return

        cfg = getattr(service, "config", None)
        lang = _guild_lang_from_bot(client, interaction.guild_id)
        mod_uid = getattr(getattr(interaction, "user", None), "id", 0)

        def _log_mod_usage(model_key: str, usage: dict | None) -> None:
            rec = getattr(getattr(service, "store", None), "record_extra_tokens", None)
            if callable(rec):
                rec(mod_uid, model_key, usage, kind="aux")

        cancelled, ai_res = await run_cancelable_work(
            interaction,
            lambda: analyze_channel_messages(
                collected,
                nvidia_key=str(getattr(cfg, "nvidia_key", "") or ""),
                openrouter_key=str(getattr(cfg, "openrouter_key", "") or ""),
                lang=lang,
                on_usage=_log_mod_usage,
            ),
            owner_id=getattr(getattr(interaction, "user", None), "id", 0),
            lang=lang,
            admin_ids=getattr(cfg, "admin_ids", ()),
            ephemeral=True,
            show_baking=False,
            status_text="Analizando..." if deferred else None,
        )
        if cancelled:
            return
        result, provider = ai_res
        marker = getattr(getattr(service, "store", None), "mark_ai_user", None)
        if callable(marker):
            marker(getattr(getattr(interaction, "user", None), "id", 0))
        updater = getattr(client, "update_presence", None)
        if callable(updater):
            await updater()

        risk = result["risk_level"]
        summary = format_for_discord(result["summary"])
        rec_action = format_for_discord(result["recommended_action"])
        flagged = result.get("flagged") or []

        parts = [
            f"• **Nivel de riesgo:** **{risk}**",
            f"• **Mensajes revisados:** {len(collected)}"
            + (f" (filtro: <@{usuario.id}>)" if usuario is not None else ""),
            "",
            f"**Resumen**\n{summary}",
        ]
        if flagged:
            flag_lines = [
                f"• **{item['author']}** · `{item['category']}` ({item['severity']}): “{item['snippet']}”"
                for item in flagged[:6]
            ]
            parts.append("")
            parts.append("**Extractos señalados**\n" + "\n".join(flag_lines))
        else:
            parts.append("")
            parts.append("**Extractos señalados**\nSin mensajes marcados.")
        parts.append("")
        parts.append(f"**Acción recomendada**\n{rec_action}")

        body = format_for_discord("\n".join(parts))
        emb = _mod_embed(
            "Auditoría IA de moderación",
            body,
            footer=f"Motor: {provider} · Canal #{getattr(channel, 'name', '')}",
        )
        await _send(interaction, embed=emb, ephemeral=True, deferred=deferred, clear_view=True)

    # 15) /mod automod
    @mod_group.command(name="automod", description="Configura el sistema de AutoMod IA del servidor.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        activo="Activar o desactivar AutoMod IA",
        sensibilidad="Nivel de sensibilidad: baja, media o alta",
        accion="Acción ante infracción: avisar, borrar o aislar_10m",
        canal_alertas="Canal donde enviar las alertas de AutoMod",
    )
    async def mod_automod(
        interaction: discord.Interaction,
        activo: bool | None = None,
        sensibilidad: Literal["baja", "media", "alta"] | None = None,
        accion: Literal["avisar", "borrar", "aislar_10m"] | None = None,
        canal_alertas: discord.TextChannel | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "administrator"):
            await _send(interaction, "Solo administradores pueden configurar AutoMod IA.", ephemeral=True)
            return
        fields: dict[str, Any] = {}
        if activo is not None:
            fields["enabled"] = 1 if activo else 0
        if sensibilidad is not None:
            fields["sensitivity"] = sensibilidad
        if accion is not None:
            fields["action"] = accion
        if canal_alertas is not None:
            fields["alert_channel_id"] = int(canal_alertas.id)

        cfg = upsert_automod_config(store.db, int(interaction.guild_id), **fields)
        ch_txt = f"<#{cfg['alert_channel_id']}>" if int(cfg.get("alert_channel_id") or 0) else "Canal de auditoría"
        desc = (
            f"{_check_prefix(client)}Configuración de **AutoMod IA** guardada.\n\n"
            f"• **Estado:** {'Activo' if cfg.get('enabled') else 'Desactivado'}\n"
            f"• **Sensibilidad:** `{cfg.get('sensitivity', 'media')}`\n"
            f"• **Acción:** `{cfg.get('action', 'avisar')}`\n"
            f"• **Canal de alertas:** {ch_txt}"
        )
        await _send(interaction, embed=_mod_embed("AutoMod IA", desc), ephemeral=True)

    # 16) /mod auditlog
    @mod_group.command(name="auditlog", description="Configura el registro avanzado de auditoría del servidor.")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        activo="Activar o desactivar la auditoría del servidor",
        canal="Canal de texto donde publicar los registros",
        mensajes="Registrar mensajes borrados, editados y purgas",
        miembros="Registrar entradas, salidas, cambios de roles, apodos y baneos",
        canales="Registrar creación, borrado y cambios de permisos en canales",
        roles="Registrar creación, borrado y cambios de permisos en roles",
        voz="Registrar actividad de canales de voz",
        moderacion="Registrar acciones de /mod y sanciones",
    )
    async def mod_auditlog(
        interaction: discord.Interaction,
        activo: bool | None = None,
        canal: discord.TextChannel | None = None,
        mensajes: bool | None = None,
        miembros: bool | None = None,
        canales: bool | None = None,
        roles: bool | None = None,
        voz: bool | None = None,
        moderacion: bool | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        if not _has_guild_perm(interaction, "administrator"):
            await _send(interaction, "Solo administradores pueden configurar la auditoría.", ephemeral=True)
            return
        fields: dict[str, Any] = {}
        if activo is not None:
            fields["enabled"] = 1 if activo else 0
        if canal is not None:
            fields["channel_id"] = int(canal.id)
        if mensajes is not None:
            fields["log_messages"] = 1 if mensajes else 0
        if miembros is not None:
            fields["log_members"] = 1 if miembros else 0
        if canales is not None:
            fields["log_channels"] = 1 if canales else 0
        if roles is not None:
            fields["log_roles"] = 1 if roles else 0
        if voz is not None:
            fields["log_voice"] = 1 if voz else 0
        if moderacion is not None:
            fields["log_mod"] = 1 if moderacion else 0

        cfg = upsert_audit_log_config(store.db, int(interaction.guild_id), **fields)
        ch_id = int(cfg.get("channel_id") or 0)
        ch_txt = f"<#{ch_id}>" if ch_id else "Sin configurar (selecciona un canal)"
        def _on_off(val) -> str:
            return "Sí" if int(val or 0) else "No"

        desc = (
            f"{_check_prefix(client)}Configuración de **Auditoría** guardada.\n\n"
            f"• **Estado:** {'Activo' if cfg.get('enabled') else 'Desactivado'}\n"
            f"• **Canal:** {ch_txt}\n"
            f"• **Mensajes:** {_on_off(cfg.get('log_messages'))} · **Miembros:** {_on_off(cfg.get('log_members'))}\n"
            f"• **Canales:** {_on_off(cfg.get('log_channels'))} · **Roles:** {_on_off(cfg.get('log_roles'))}\n"
            f"• **Voz:** {_on_off(cfg.get('log_voice'))} · **Moderación:** {_on_off(cfg.get('log_mod'))}"
        )
        await _send(interaction, embed=_mod_embed("Registro de auditoría", desc), ephemeral=True)

    # 17) /mod rankingservers (solo dueño del servidor)
    @mod_group.command(
        name="rankingservers",
        description="Activa o desactiva que este servidor aparezca en /ranking servers (solo dueño).",
    )
    @app_commands.describe(estado="on (visible en /ranking servers, por defecto) · off (ocultar servidor)")
    async def mod_rankingservers(
        interaction: discord.Interaction,
        estado: Literal["on", "off"] | None = None,
    ):
        if not interaction.guild_id or interaction.guild is None:
            await _send(interaction, "Este comando solo funciona dentro de un servidor.", ephemeral=True)
            return
        gid = int(interaction.guild_id)
        owner_id = int(getattr(interaction.guild, "owner_id", 0) or 0)
        uid = int(getattr(interaction.user, "id", 0) or 0)
        if estado is None:
            cur = store.is_guild_ranking_servers_enabled(gid)
            status_txt = "**ON (visible)**" if cur else "**OFF (oculto)**"
            desc = (
                f"• **Estado actual:** {status_txt}\n"
                "• Por defecto todos los servidores aparecen en `/ranking servers` (XP total, `/ask` e imágenes).\n"
                "• Solo el **dueño del servidor** puede cambiarlo con `/mod rankingservers on` o `/mod rankingservers off`."
            )
            await _send(interaction, embed=_mod_embed("Ranking global de servidores", desc), ephemeral=True)
            return
        if not owner_id or uid != owner_id:
            await _send(
                interaction,
                "Solo el **dueño del servidor** puede activar o desactivar la visibilidad en `/ranking servers`.",
                ephemeral=True,
            )
            return
        enable = estado == "on"
        store.set_guild_ranking_servers_enabled(gid, enable)
        if enable:
            desc = (
                f"{_check_prefix(client)}Este servidor vuelve a estar **ON (visible)** en `/ranking servers`.\n"
                "Se mostrarán únicamente métricas agregadas: **XP total**, **`/ask` usados** e **imágenes generadas**."
            )
        else:
            desc = (
                f"{_check_prefix(client)}Este servidor quedó **OFF (oculto)** en `/ranking servers`.\n"
                "Ya no aparecerá listado en el ranking global de servidores. Puedes reactivarlo cuando quieras con `/mod rankingservers on`."
            )
        await _send(interaction, embed=_mod_embed("Ranking global de servidores", desc), ephemeral=True)

    client.tree.add_command(mod_group)


__all__ = [
    "ACCENT",
    "MAX_TIMEOUT_SECONDS",
    "NO_MENTIONS",
    "PURGE_FILTER_ALIASES",
    "PURGE_FILTER_LABELS",
    "PURGE_MAX_MESSAGES",
    "analyze_channel_messages",
    "audit_bulk_delete",
    "audit_channel_create",
    "audit_channel_delete",
    "audit_channel_update",
    "audit_member_ban",
    "audit_member_join",
    "audit_member_remove",
    "audit_member_unban",
    "audit_member_update",
    "audit_message_delete",
    "audit_message_edit",
    "audit_role_create",
    "audit_role_delete",
    "audit_role_update",
    "audit_voice_update",
    "check_mod_hierarchy",
    "diff_channel_changes",
    "diff_member_changes",
    "diff_role_changes",
    "diff_voice_changes",
    "evaluate_automod_content",
    "get_audit_log_config",
    "get_automod_config",
    "handle_automod_message",
    "handle_prefix_purge",
    "init_mod_tables",
    "is_automod_deleted",
    "normalize_purge_filter",
    "parse_purge_amount",
    "register_mod_audit_commands",
    "sanitize_text",
    "upsert_audit_log_config",
    "upsert_automod_config",
]
