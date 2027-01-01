"""Phoney (Beta / Staging) — Llamadas entre servidores estilo --userphone para Null v2.4.2.

Características:
- SQLite WAL dedicado (`data/phoney.sqlite3`) sin competir con `bot.sqlite3` ni `rpg.sqlite3`.
- Botones permanentes vía `discord.ui.DynamicItem` (sobreviven reinicios del bot):
  * `Responder` (`phoney_ans:<call_id>`) — funciona en cualquier momento mientras la llamada esté
    sonando; si ya terminó/fue cancelada ofrece botón de `Devolver llamada` en 1 clic.
  * `Rechazar / Cancelar` (`phoney_dec:<call_id>`)
  * `Colgar` (`phoney_end:<call_id>`) — cualquiera en la cabina puede colgar.
  * `Devolver llamada` (`phoney_redial:<target_guild_id>`)
  * `Llamar a un servidor` (`phoney_panel:<guild_id>`) — panel fijo opcional en el canal cabina.
- Directorio de servidores configurados + llamada por código (`NULL-XXXX`) + llamada aleatoria.
- Reenvío fluido vía Webhook (avatar + nombre + servidor) con fallback a embed limpio.
- Imágenes y GIFs permitidos, filtrados en RAM con Sightengine + OpenAI moderation (`mimic.moderate_mimic_media_bytes`).
- Seguridad: `AllowedMentions.none()`, anti-invites (`discord.gg`), anti-flood (1.2s), bloqueo de servidores
  y auto-colgado tras 10 min de inactividad.
"""

from __future__ import annotations

import hashlib
import io
import logging
import random
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Literal

import discord
from discord import app_commands

from . import mimic
from .present import ACCENT, card
from .rpg.emojis import rpg_emoji

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()

# ---------------------------------------------------------------------------
# Staging / Beta pre-configuration (ONLY these 2 servers during beta)
# ---------------------------------------------------------------------------

STAGING_PHONEY_GUILDS: tuple[int, ...] = ()

STAGING_PRESEED_CONFIG: tuple[dict[str, Any], ...] = ()

IDLE_AUTO_HANGUP_SECONDS = 600  # 10 min sin mensajes -> auto-colgar
USER_FLOOD_COOLDOWN_SECONDS = 1.2
MAX_IMAGES_PER_MESSAGE = 2
MAX_IMAGE_BYTES = 8 * 1024 * 1024

_ALLOWED_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite|dsc\.gg|invite\.gg)/[A-Za-z0-9_-]+",
    re.IGNORECASE,
)
_EVERYONE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_PHONEY_PREFIX_CMDS = frozenset({"phoney", "call", "userphone", "hangup", "colgar"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS phoney_guilds (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    visibility TEXT NOT NULL DEFAULT 'public',
    allow_images INTEGER NOT NULL DEFAULT 1,
    phone_code TEXT NOT NULL UNIQUE,
    guild_name TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS phoney_calls (
    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
    caller_guild_id INTEGER NOT NULL,
    caller_channel_id INTEGER NOT NULL,
    caller_user_id INTEGER NOT NULL,
    callee_guild_id INTEGER NOT NULL,
    callee_channel_id INTEGER NOT NULL,
    answered_by_user_id INTEGER,
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    answered_at INTEGER,
    last_activity_at INTEGER NOT NULL,
    ended_at INTEGER,
    end_reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_phoney_calls_status
    ON phoney_calls(status, caller_guild_id, callee_guild_id);

CREATE TABLE IF NOT EXISTS phoney_blocks (
    guild_id INTEGER NOT NULL,
    blocked_guild_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (guild_id, blocked_guild_id)
);
"""


def _default_phone_code(guild_id: int) -> str:
    digest = hashlib.sha256(f"null-phoney:{int(guild_id)}".encode("utf-8")).hexdigest()
    num = int(digest[:8], 16) % 9000 + 1000
    return f"NULL-{num}"


def _clean_text(text: str | None, *, limit: int = 1800) -> str:
    raw = str(text or "").strip()
    raw = _EVERYONE_RE.sub(lambda m: f"@\u200b{m.group(1)}", raw)
    return raw[:limit]


def _fmt_duration(seconds: int) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m {rem:02d}s" if rem else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def _guild_label(bot: Any, guild_id: int, fallback: str = "") -> str:
    g = bot.get_guild(int(guild_id)) if bot is not None and callable(getattr(bot, "get_guild", None)) else None
    if g is not None and getattr(g, "name", None):
        return " ".join(str(g.name).split())[:64]
    clean = " ".join(str(fallback or "").split())[:64]
    return clean or f"Servidor {guild_id}"


def _user_display(user: Any) -> str:
    for attr in ("display_name", "global_name", "name"):
        val = getattr(user, attr, None)
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:42]
    return "Usuario"


def _ph_icon(key: str) -> str:
    """Devuelve el emoji personalizado Icons8 desde `emojis.toml` (sin emojis Unicode por defecto)."""
    return rpg_emoji(key, "")


def _ph_partial(key: str) -> discord.PartialEmoji | None:
    raw = _ph_icon(key)
    if raw.startswith("<"):
        try:
            return discord.PartialEmoji.from_str(raw)
        except Exception:
            return None
    return None


def _ph_title(icon_key: str, text: str) -> str:
    ic = _ph_icon(icon_key)
    return f"{ic} {text}" if ic else text


def _has_manage_guild(interaction: discord.Interaction) -> bool:
    perms = getattr(getattr(interaction, "user", None), "guild_permissions", None)
    return bool(perms and (perms.manage_guild or perms.administrator))


# ---------------------------------------------------------------------------
# SQLite Storage & Runtime
# ---------------------------------------------------------------------------


class PhoneyManager:
    """Gestiona configuración, llamadas activas/sonando, bloqueos y caché de webhooks de Phoney."""

    def __init__(self, db_path: str | Path, *, preseed_staging: bool = True) -> None:
        self.path = str(db_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.executescript(_SCHEMA_SQL)
        self.conn.commit()
        self._last_user_msg: dict[int, float] = {}
        self._webhook_cache: dict[int, discord.Webhook] = {}
        if preseed_staging:
            self._preseed_staging_guilds()

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def _preseed_staging_guilds(self) -> None:
        ts = int(time.time())
        with self._lock:
            for item in STAGING_PRESEED_CONFIG:
                gid = int(item["guild_id"])
                row = self.conn.execute(
                    "SELECT guild_id FROM phoney_guilds WHERE guild_id = ?", (gid,)
                ).fetchone()
                if row is not None:
                    continue
                code = self._allocate_code_locked(gid)
                self.conn.execute(
                    """
                    INSERT INTO phoney_guilds
                        (guild_id, channel_id, enabled, visibility, allow_images, phone_code, guild_name, updated_at)
                    VALUES (?, ?, 1, ?, ?, ?, ?, ?)
                    """,
                    (
                        gid,
                        int(item["channel_id"]),
                        str(item.get("visibility", "public")),
                        int(item.get("allow_images", 1)),
                        code,
                        str(item.get("guild_name", "")),
                        ts,
                    ),
                )
            self.conn.commit()

    def _allocate_code_locked(self, guild_id: int) -> str:
        base = _default_phone_code(guild_id)
        exists = self.conn.execute(
            "SELECT guild_id FROM phoney_guilds WHERE phone_code = ?", (base,)
        ).fetchone()
        if exists is None or int(exists["guild_id"]) == int(guild_id):
            return base
        for _ in range(50):
            cand = f"NULL-{random.randint(1000, 9999)}"
            if (
                self.conn.execute(
                    "SELECT 1 FROM phoney_guilds WHERE phone_code = ?", (cand,)
                ).fetchone()
                is None
            ):
                return cand
        return f"NULL-{int(guild_id) % 100000:05d}"

    # --- Guild config ---

    def get_guild(self, guild_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM phoney_guilds WHERE guild_id = ?", (int(guild_id),)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_guild_by_code(self, phone_code: str) -> dict[str, Any] | None:
        clean = str(phone_code or "").strip().upper()
        if not clean:
            return None
        if clean.isdigit() and len(clean) == 4:
            clean = f"NULL-{clean}"
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM phoney_guilds WHERE UPPER(phone_code) = ?", (clean,)
            ).fetchone()
            return dict(row) if row is not None else None

    def upsert_guild(
        self,
        guild_id: int,
        *,
        channel_id: int | None = None,
        enabled: bool | None = None,
        visibility: str | None = None,
        allow_images: bool | None = None,
        guild_name: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        ts = int(now if now is not None else time.time())
        with self._lock:
            existing = self.conn.execute(
                "SELECT * FROM phoney_guilds WHERE guild_id = ?", (gid,)
            ).fetchone()
            if existing is None:
                if channel_id is None:
                    raise ValueError("Debes indicar un canal para activar Phoney por primera vez.")
                code = self._allocate_code_locked(gid)
                vis = visibility if visibility in ("public", "code_only", "dnd") else "public"
                en = 1 if (enabled is None or enabled) else 0
                imgs = 1 if (allow_images is None or allow_images) else 0
                gname = str(guild_name or "")[:64]
                self.conn.execute(
                    """
                    INSERT INTO phoney_guilds
                        (guild_id, channel_id, enabled, visibility, allow_images, phone_code, guild_name, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (gid, int(channel_id), en, vis, imgs, code, gname, ts),
                )
            else:
                new_ch = int(channel_id) if channel_id is not None else int(existing["channel_id"])
                new_en = (1 if enabled else 0) if enabled is not None else int(existing["enabled"])
                new_vis = (
                    visibility
                    if visibility in ("public", "code_only", "dnd")
                    else str(existing["visibility"])
                )
                new_imgs = (
                    (1 if allow_images else 0)
                    if allow_images is not None
                    else int(existing["allow_images"])
                )
                new_name = str(guild_name)[:64] if guild_name is not None else str(existing["guild_name"])
                self.conn.execute(
                    """
                    UPDATE phoney_guilds
                    SET channel_id = ?, enabled = ?, visibility = ?, allow_images = ?, guild_name = ?, updated_at = ?
                    WHERE guild_id = ?
                    """,
                    (new_ch, new_en, new_vis, new_imgs, new_name, ts, gid),
                )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM phoney_guilds WHERE guild_id = ?", (gid,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def list_directory(self, caller_guild_id: int) -> list[dict[str, Any]]:
        """Lista todos los servidores públicos con Phoney activo (excluyendo propio y bloqueados)."""
        cgid = int(caller_guild_id)
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT g.*
                FROM phoney_guilds g
                WHERE g.enabled = 1
                  AND g.visibility = 'public'
                  AND g.guild_id != ?
                  AND NOT EXISTS (
                      SELECT 1 FROM phoney_blocks b
                      WHERE (b.guild_id = ? AND b.blocked_guild_id = g.guild_id)
                         OR (b.guild_id = g.guild_id AND b.blocked_guild_id = ?)
                  )
                ORDER BY g.guild_name COLLATE NOCASE ASC, g.guild_id ASC
                """,
                (cgid, cgid, cgid),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["busy"] = self.get_active_call_for_guild(int(d["guild_id"])) is not None
                out.append(d)
            return out

    # --- Blocks ---

    def is_blocked(self, guild_a: int, guild_b: int) -> bool:
        ga, gb = int(guild_a), int(guild_b)
        with self._lock:
            row = self.conn.execute(
                """
                SELECT 1 FROM phoney_blocks
                WHERE (guild_id = ? AND blocked_guild_id = ?)
                   OR (guild_id = ? AND blocked_guild_id = ?)
                LIMIT 1
                """,
                (ga, gb, gb, ga),
            ).fetchone()
            return row is not None

    def toggle_block(self, guild_id: int, target_guild_id: int, *, now: int | None = None) -> bool:
        gid, tid = int(guild_id), int(target_guild_id)
        ts = int(now if now is not None else time.time())
        with self._lock:
            existing = self.conn.execute(
                "SELECT 1 FROM phoney_blocks WHERE guild_id = ? AND blocked_guild_id = ?",
                (gid, tid),
            ).fetchone()
            if existing is not None:
                self.conn.execute(
                    "DELETE FROM phoney_blocks WHERE guild_id = ? AND blocked_guild_id = ?",
                    (gid, tid),
                )
                self.conn.commit()
                return False
            self.conn.execute(
                "INSERT INTO phoney_blocks (guild_id, blocked_guild_id, created_at) VALUES (?, ?, ?)",
                (gid, tid, ts),
            )
            self.conn.commit()
            return True

    def list_blocks(self, guild_id: int) -> list[int]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT blocked_guild_id FROM phoney_blocks WHERE guild_id = ? ORDER BY created_at DESC",
                (int(guild_id),),
            ).fetchall()
            return [int(r["blocked_guild_id"]) for r in rows]

    # --- Calls lifecycle ---

    def get_call(self, call_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM phoney_calls WHERE call_id = ?", (int(call_id),)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_active_call_for_guild(self, guild_id: int) -> dict[str, Any] | None:
        gid = int(guild_id)
        with self._lock:
            row = self.conn.execute(
                """
                SELECT * FROM phoney_calls
                WHERE status = 'active' AND (caller_guild_id = ? OR callee_guild_id = ?)
                ORDER BY call_id DESC LIMIT 1
                """,
                (gid, gid),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_open_call_for_guild(self, guild_id: int) -> dict[str, Any] | None:
        """Devuelve la llamada `active` o `ringing` más reciente del servidor."""
        gid = int(guild_id)
        with self._lock:
            row = self.conn.execute(
                """
                SELECT * FROM phoney_calls
                WHERE status IN ('active', 'ringing')
                  AND (caller_guild_id = ? OR callee_guild_id = ?)
                ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, call_id DESC
                LIMIT 1
                """,
                (gid, gid),
            ).fetchone()
            return dict(row) if row is not None else None

    def create_call(
        self,
        caller_guild_id: int,
        caller_user_id: int,
        callee_guild_id: int,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        cgid, uid, tgid = int(caller_guild_id), int(caller_user_id), int(callee_guild_id)
        ts = int(now if now is not None else time.time())
        if cgid == tgid:
            raise ValueError("No puedes llamar a tu propio servidor.")

        with self._lock:
            caller_cfg = self.get_guild(cgid)
            if not caller_cfg or not int(caller_cfg["enabled"]):
                raise ValueError("Este servidor no tiene Phoney activado. Un admin debe usar `/phoney setup`.")
            callee_cfg = self.get_guild(tgid)
            if not callee_cfg or not int(callee_cfg["enabled"]):
                raise ValueError("El servidor destino no tiene Phoney activado.")
            if str(callee_cfg["visibility"]) == "dnd":
                raise ValueError("Ese servidor está en modo **No molestar** ahora mismo.")
            if self.is_blocked(cgid, tgid):
                raise ValueError("No es posible llamar a ese servidor (bloqueo activo).")
            if self.get_active_call_for_guild(cgid) is not None:
                raise ValueError("Tu servidor ya está en una llamada activa. Cuelga primero con `/phoney hangup`.")
            if self.get_active_call_for_guild(tgid) is not None:
                raise ValueError("El servidor destino está ocupado en otra llamada ahora mismo.")

            # Si ya había una llamada sonando entre exactamente estos dos servidores, reutilizarla o cerrarla
            prev_ring = self.conn.execute(
                """
                SELECT call_id FROM phoney_calls
                WHERE status = 'ringing' AND caller_guild_id = ? AND callee_guild_id = ?
                """,
                (cgid, tgid),
            ).fetchall()
            for pr in prev_ring:
                self.conn.execute(
                    "UPDATE phoney_calls SET status = 'missed', ended_at = ?, end_reason = 'replaced' WHERE call_id = ?",
                    (ts, int(pr["call_id"])),
                )

            cur = self.conn.execute(
                """
                INSERT INTO phoney_calls (
                    caller_guild_id, caller_channel_id, caller_user_id,
                    callee_guild_id, callee_channel_id,
                    status, created_at, last_activity_at
                )
                VALUES (?, ?, ?, ?, ?, 'ringing', ?, ?)
                """,
                (
                    cgid,
                    int(caller_cfg["channel_id"]),
                    uid,
                    tgid,
                    int(callee_cfg["channel_id"]),
                    ts,
                    ts,
                ),
            )
            self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM phoney_calls WHERE call_id = ?", (int(cur.lastrowid),)
            ).fetchone()
            assert row is not None
            return dict(row)

    def answer_call(
        self,
        call_id: int,
        answering_guild_id: int,
        answering_user_id: int,
        *,
        now: int | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Contesta una llamada `ringing` en cualquier momento si ambos servidores siguen libres."""
        cid, agid, auid = int(call_id), int(answering_guild_id), int(answering_user_id)
        ts = int(now if now is not None else time.time())
        with self._lock:
            row = self.conn.execute("SELECT * FROM phoney_calls WHERE call_id = ?", (cid,)).fetchone()
            if row is None:
                return False, "not_found", None
            call = dict(row)
            if int(call["callee_guild_id"]) != agid:
                return False, "wrong_guild", call
            if call["status"] == "active":
                return False, "already_active", call
            if call["status"] != "ringing":
                return False, "already_ended", call
            if self.is_blocked(call["caller_guild_id"], call["callee_guild_id"]):
                return False, "blocked", call
            if self.get_active_call_for_guild(call["caller_guild_id"]) is not None:
                return False, "caller_busy", call
            if self.get_active_call_for_guild(call["callee_guild_id"]) is not None:
                return False, "callee_busy", call

            # Actualizar canales actuales por si cambiaron tras sonar
            c_cfg = self.get_guild(int(call["caller_guild_id"]))
            t_cfg = self.get_guild(int(call["callee_guild_id"]))
            if not c_cfg or not int(c_cfg["enabled"]) or not t_cfg or not int(t_cfg["enabled"]):
                return False, "disabled", call

            self.conn.execute(
                """
                UPDATE phoney_calls
                SET status = 'active',
                    answered_by_user_id = ?,
                    answered_at = ?,
                    last_activity_at = ?,
                    caller_channel_id = ?,
                    callee_channel_id = ?
                WHERE call_id = ?
                """,
                (auid, ts, ts, int(c_cfg["channel_id"]), int(t_cfg["channel_id"]), cid),
            )
            self.conn.commit()
            updated = self.conn.execute("SELECT * FROM phoney_calls WHERE call_id = ?", (cid,)).fetchone()
            assert updated is not None
            return True, "connected", dict(updated)

    def end_call(
        self,
        call_id: int,
        *,
        status: str = "ended",
        reason: str = "hangup",
        now: int | None = None,
    ) -> dict[str, Any] | None:
        cid = int(call_id)
        ts = int(now if now is not None else time.time())
        with self._lock:
            row = self.conn.execute("SELECT * FROM phoney_calls WHERE call_id = ?", (cid,)).fetchone()
            if row is None:
                return None
            call = dict(row)
            if call["status"] not in ("ringing", "active"):
                return None
            self.conn.execute(
                """
                UPDATE phoney_calls
                SET status = ?, ended_at = ?, end_reason = ?
                WHERE call_id = ?
                """,
                (status, ts, reason, cid),
            )
            self.conn.commit()
            updated = self.conn.execute("SELECT * FROM phoney_calls WHERE call_id = ?", (cid,)).fetchone()
            return dict(updated) if updated is not None else None

    def touch_call_activity(self, call_id: int, *, now: int | None = None) -> None:
        ts = int(now if now is not None else time.time())
        with self._lock:
            self.conn.execute(
                "UPDATE phoney_calls SET last_activity_at = ? WHERE call_id = ? AND status = 'active'",
                (ts, int(call_id)),
            )
            self.conn.commit()

    def pop_idle_active_calls(
        self,
        *,
        idle_seconds: int = IDLE_AUTO_HANGUP_SECONDS,
        now: int | None = None,
    ) -> list[dict[str, Any]]:
        ts = int(now if now is not None else time.time())
        cutoff = ts - max(60, int(idle_seconds))
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT * FROM phoney_calls
                WHERE status = 'active' AND last_activity_at <= ?
                """,
                (cutoff,),
            ).fetchall()
            ended: list[dict[str, Any]] = []
            for r in rows:
                cid = int(r["call_id"])
                self.conn.execute(
                    "UPDATE phoney_calls SET status = 'ended', ended_at = ?, end_reason = 'idle_timeout' WHERE call_id = ?",
                    (ts, cid),
                )
                d = dict(r)
                d["status"] = "ended"
                d["ended_at"] = ts
                d["end_reason"] = "idle_timeout"
                ended.append(d)
            if ended:
                self.conn.commit()
            return ended

    def check_user_flood(self, user_id: int, *, now: float | None = None) -> bool:
        """Devuelve True si el usuario puede enviar (no está haciendo flood)."""
        uid = int(user_id)
        ts = float(now if now is not None else time.monotonic())
        with self._lock:
            last = self._last_user_msg.get(uid)
            if last is not None and (ts - last) < USER_FLOOD_COOLDOWN_SECONDS:
                return False
            self._last_user_msg[uid] = ts
            return True


# ---------------------------------------------------------------------------
# Helpers de envío entre servidores (Channel + Webhook + Sightengine)
# ---------------------------------------------------------------------------


def _get_manager(client: Any) -> PhoneyManager | None:
    return getattr(client, "phoney", None)


async def _resolve_channel(bot: Any, channel_id: int) -> discord.TextChannel | None:
    cid = int(channel_id)
    ch = bot.get_channel(cid) if callable(getattr(bot, "get_channel", None)) else None
    if ch is None and callable(getattr(bot, "fetch_channel", None)):
        try:
            ch = await bot.fetch_channel(cid)
        except Exception:
            ch = None
    return ch  # type: ignore[return-value]


async def _send_channel_safe(
    bot: Any,
    channel_id: int,
    *,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
    content: str | None = None,
) -> discord.Message | None:
    ch = await _resolve_channel(bot, channel_id)
    if ch is None:
        return None
    try:
        return await ch.send(
            content=content,
            embed=embed,
            view=view,
            allowed_mentions=NO_MENTIONS,
        )
    except (discord.Forbidden, discord.HTTPException):
        log.debug("phoney_send_failed channel=%s", channel_id)
        return None


async def _get_or_create_phoney_webhook(
    manager: PhoneyManager,
    channel: Any,
) -> discord.Webhook | None:
    cid = int(getattr(channel, "id", 0) or 0)
    cached = manager._webhook_cache.get(cid)
    if cached is not None:
        return cached
    if not callable(getattr(channel, "webhooks", None)):
        return None
    try:
        hooks = await channel.webhooks()
        for wh in hooks:
            if getattr(wh, "name", "") == "Null Phoney" and getattr(wh, "token", None):
                manager._webhook_cache[cid] = wh
                return wh
        if callable(getattr(channel, "create_webhook", None)):
            wh = await channel.create_webhook(name="Null Phoney", reason="Null Phoney cross-server bridge")
            manager._webhook_cache[cid] = wh
            return wh
    except (discord.Forbidden, discord.HTTPException):
        return None
    return None


def _build_incoming_call_view(call_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PhoneyAnswerButton(call_id))
    view.add_item(PhoneyDeclineButton(call_id, label="Rechazar"))
    return view


def _build_outgoing_ring_view(call_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PhoneyDeclineButton(call_id, label="Cancelar llamada"))
    return view


def _build_connected_view(call_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PhoneyHangupButton(call_id))
    return view


def _build_redial_view(target_guild_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PhoneyRedialButton(target_guild_id))
    return view


def _build_cabin_panel_view(guild_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(PhoneyPanelDialButton(guild_id))
    return view


async def _initiate_call_and_notify(
    bot: Any,
    manager: PhoneyManager,
    *,
    caller_guild: Any,
    caller_user: Any,
    target_guild_id: int,
) -> tuple[bool, str, discord.Embed | None, discord.ui.View | None]:
    """Crea la llamada, envía la llamada entrante permanente al destino y prepara la respuesta al emisor."""
    cgid = int(caller_guild.id)
    tgid = int(target_guild_id)
    try:
        call = manager.create_call(cgid, int(caller_user.id), tgid)
    except ValueError as exc:
        return False, str(exc), None, None

    call_id = int(call["call_id"])
    caller_cfg = manager.get_guild(cgid) or {}
    callee_cfg = manager.get_guild(tgid) or {}
    caller_name = _guild_label(bot, cgid, caller_cfg.get("guild_name", ""))
    callee_name = _guild_label(bot, tgid, callee_cfg.get("guild_name", ""))
    caller_code = str(caller_cfg.get("phone_code") or "")
    callee_code = str(callee_cfg.get("phone_code") or "")

    # Notificación permanente de "Llamada entrante" en el servidor destino
    in_embed = card(
        _ph_title("phoney_incoming", "Llamada entrante · Phoney"),
        (
            f"**{caller_name}** (`{caller_code}`) está llamando a este servidor.\n"
            f"Iniciada por **{_user_display(caller_user)}**.\n\n"
            "Pulsa **Responder** en cualquier momento para conectar la línea."
        ),
        color=ACCENT,
        footer=f"Llamada #{call_id} · Cualquiera en este canal puede responder o colgar",
    )
    sent_in = await _send_channel_safe(
        bot,
        int(call["callee_channel_id"]),
        embed=in_embed,
        view=_build_incoming_call_view(call_id),
    )
    if sent_in is None:
        manager.end_call(call_id, status="missed", reason="unreachable")
        return (
            False,
            f"No pude avisar al canal de **{callee_name}** (sin permisos o canal eliminado).",
            None,
            None,
        )

    out_embed = card(
        _ph_title("phoney_call", "Llamando... · Phoney"),
        (
            f"Marcando a **{callee_name}** (`{callee_code}`)...\n"
            "En cuanto alguien pulse **Responder** en su cabina se abrirá el chat en vivo."
        ),
        color=ACCENT,
        footer=f"Llamada #{call_id} · Usa Colgar o .hangup si deseas cancelar",
    )
    return True, "", out_embed, _build_outgoing_ring_view(call_id)


# ---------------------------------------------------------------------------
# Botones Permanentes (`discord.ui.DynamicItem`) — sobreviven reinicios!
# ---------------------------------------------------------------------------


class PhoneyAnswerButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"phoney_ans:(?P<call_id>\d+)",
):
    """Botón permanente para responder una llamada entrante en cualquier momento."""

    def __init__(self, call_id: int) -> None:
        self.call_id = int(call_id)
        super().__init__(
            discord.ui.Button(
                label="Responder",
                emoji=_ph_partial("phoney_call"),
                style=discord.ButtonStyle.success,
                custom_id=f"phoney_ans:{self.call_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PhoneyAnswerButton:
        return cls(int(match.group("call_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        manager = _get_manager(bot)
        guild = interaction.guild
        if manager is None or guild is None:
            await interaction.response.send_message(
                "Phoney no está disponible ahora mismo.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return

        cfg = manager.get_guild(guild.id)
        if not cfg or int(cfg["channel_id"]) != int(getattr(interaction, "channel_id", 0) or 0):
            ch_txt = f"<#{int(cfg['channel_id'])}>" if cfg else "la cabina configurada"
            await interaction.response.send_message(
                f"Solo se puede responder desde {ch_txt}.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return

        ok, code, call = manager.answer_call(self.call_id, guild.id, interaction.user.id)
        if not ok:
            if call is not None and code in ("already_ended", "caller_busy"):
                caller_gid = int(call["caller_guild_id"])
                caller_name = _guild_label(bot, caller_gid)
                msg = (
                    f"**{caller_name}** está ahora en otra llamada."
                    if code == "caller_busy"
                    else f"Esta llamada de **{caller_name}** ya terminó o fue cancelada."
                )
                await interaction.response.send_message(
                    embed=card("Phoney · Línea no activa", f"{msg}\nPuedes devolver la llamada en 1 clic.", color=ACCENT),
                    view=_build_redial_view(caller_gid),
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            err_map = {
                "already_active": "Esta llamada ya está conectada.",
                "callee_busy": "Tu servidor ya tiene una llamada activa. Cuelga primero con `.hangup`.",
                "wrong_guild": "Esta llamada no pertenece a este servidor.",
                "blocked": "No se puede conectar por un bloqueo activo.",
                "disabled": "Uno de los dos servidores desactivó Phoney.",
                "not_found": "No se encontró esta llamada.",
            }
            await interaction.response.send_message(
                err_map.get(code, "No se pudo contestar la llamada."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        assert call is not None
        caller_gid = int(call["caller_guild_id"])
        callee_gid = int(call["callee_guild_id"])
        caller_name = _guild_label(bot, caller_gid)
        callee_name = _guild_label(bot, callee_gid)
        ans_name = _user_display(interaction.user)

        both_imgs = bool(int((manager.get_guild(caller_gid) or {}).get("allow_images", 1))) and bool(
            int((manager.get_guild(callee_gid) or {}).get("allow_images", 1))
        )
        media_note = "Texto e imágenes (filtradas)" if both_imgs else "Solo texto"

        callee_emb = card(
            _ph_title("phoney_connected", "Llamada conectada · Phoney"),
            (
                f"Conectados con **{caller_name}**.\n"
                f"Respondió **{ans_name}** · Todo lo que escribas en este canal se enviará al otro servidor.\n"
                f"Modo: **{media_note}** · Cualquiera puede colgar con el botón o `.hangup`."
            ),
            color=ACCENT,
            footer=f"Llamada #{self.call_id} · Auto-colgado tras 10 min de inactividad",
        )
        await interaction.response.edit_message(
            embed=callee_emb,
            view=_build_connected_view(self.call_id),
            allowed_mentions=NO_MENTIONS,
        )

        caller_emb = card(
            _ph_title("phoney_connected", "¡Conectado! · Phoney"),
            (
                f"**{callee_name}** ha respondido tu llamada (**{ans_name}**).\n"
                "Todo lo que escribas en este canal se enviará en vivo al otro servidor.\n"
                f"Modo: **{media_note}** · Cualquiera puede colgar con el botón o `.hangup`."
            ),
            color=ACCENT,
            footer=f"Llamada #{self.call_id} · Auto-colgado tras 10 min de inactividad",
        )
        await _send_channel_safe(
            bot,
            int(call["caller_channel_id"]),
            embed=caller_emb,
            view=_build_connected_view(self.call_id),
        )


class PhoneyDeclineButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"phoney_dec:(?P<call_id>\d+)",
):
    """Botón permanente para rechazar o cancelar una llamada mientras suena."""

    def __init__(self, call_id: int, *, label: str = "Rechazar") -> None:
        self.call_id = int(call_id)
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=_ph_partial("phoney_hangup"),
                style=discord.ButtonStyle.danger,
                custom_id=f"phoney_dec:{self.call_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PhoneyDeclineButton:
        return cls(int(match.group("call_id")), label=item.label or "Rechazar")

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        manager = _get_manager(bot)
        guild = interaction.guild
        if manager is None or guild is None:
            await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
            return

        call = manager.get_call(self.call_id)
        if call is None or call["status"] != "ringing":
            await interaction.response.send_message(
                "Esta llamada ya no está sonando.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        if guild.id not in (int(call["caller_guild_id"]), int(call["callee_guild_id"])):
            await interaction.response.send_message("No perteneces a esta llamada.", ephemeral=True)
            return

        is_caller = guild.id == int(call["caller_guild_id"])
        ended = manager.end_call(
            self.call_id,
            status="declined",
            reason="caller_cancelled" if is_caller else "callee_declined",
        )
        if ended is None:
            await interaction.response.send_message("La llamada ya había terminado.", ephemeral=True)
            return

        who = _user_display(interaction.user)
        other_gid = int(call["callee_guild_id"]) if is_caller else int(call["caller_guild_id"])
        other_ch = int(call["callee_channel_id"]) if is_caller else int(call["caller_channel_id"])
        this_name = _guild_label(bot, guild.id)
        other_name = _guild_label(bot, other_gid)

        local_txt = (
            f"Llamada a **{other_name}** cancelada por **{who}**."
            if is_caller
            else f"Llamada de **{other_name}** rechazada por **{who}**."
        )
        await interaction.response.edit_message(
            embed=card(_ph_title("phoney_hangup", "Llamada cancelada · Phoney"), local_txt, color=ACCENT),
            view=_build_redial_view(other_gid),
            allowed_mentions=NO_MENTIONS,
        )

        remote_txt = (
            f"**{this_name}** canceló la llamada entrante."
            if is_caller
            else f"**{this_name}** rechazó la llamada."
        )
        await _send_channel_safe(
            bot,
            other_ch,
            embed=card(_ph_title("phoney_hangup", "Llamada finalizada · Phoney"), remote_txt, color=ACCENT),
            view=_build_redial_view(guild.id),
        )


class PhoneyHangupButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"phoney_end:(?P<call_id>\d+)",
):
    """Botón permanente para colgar una llamada activa (cualquiera en la cabina puede pulsarlo)."""

    def __init__(self, call_id: int) -> None:
        self.call_id = int(call_id)
        super().__init__(
            discord.ui.Button(
                label="Colgar",
                emoji=_ph_partial("phoney_hangup"),
                style=discord.ButtonStyle.danger,
                custom_id=f"phoney_end:{self.call_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PhoneyHangupButton:
        return cls(int(match.group("call_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        manager = _get_manager(bot)
        guild = interaction.guild
        if manager is None or guild is None:
            await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
            return

        call = manager.get_call(self.call_id)
        if call is None or call["status"] != "active":
            await interaction.response.send_message(
                "Esta llamada ya había finalizado.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        if guild.id not in (int(call["caller_guild_id"]), int(call["callee_guild_id"])):
            await interaction.response.send_message("No perteneces a esta llamada.", ephemeral=True)
            return

        ended = manager.end_call(self.call_id, status="ended", reason="hangup")
        if ended is None:
            await interaction.response.send_message("La llamada ya había finalizado.", ephemeral=True)
            return

        who = _user_display(interaction.user)
        dur = _fmt_duration(int(ended["ended_at"] or 0) - int(ended["answered_at"] or ended["created_at"]))
        is_caller = guild.id == int(call["caller_guild_id"])
        other_gid = int(call["callee_guild_id"]) if is_caller else int(call["caller_guild_id"])
        other_ch = int(call["callee_channel_id"]) if is_caller else int(call["caller_channel_id"])
        this_name = _guild_label(bot, guild.id)
        other_name = _guild_label(bot, other_gid)

        await interaction.response.edit_message(
            embed=card(
                _ph_title("phoney_hangup", "Llamada finalizada · Phoney"),
                f"**{who}** colgó la llamada con **{other_name}**.\nDuración: `{dur}`.",
                color=ACCENT,
            ),
            view=_build_redial_view(other_gid),
            allowed_mentions=NO_MENTIONS,
        )
        await _send_channel_safe(
            bot,
            other_ch,
            embed=card(
                _ph_title("phoney_hangup", "Llamada finalizada · Phoney"),
                f"**{this_name}** colgó la llamada.\nDuración: `{dur}`.",
                color=ACCENT,
            ),
            view=_build_redial_view(guild.id),
        )


class PhoneyRedialButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"phoney_redial:(?P<target_guild_id>\d+)",
):
    """Botón permanente para devolver la llamada en 1 clic."""

    def __init__(self, target_guild_id: int) -> None:
        self.target_guild_id = int(target_guild_id)
        super().__init__(
            discord.ui.Button(
                label="Devolver llamada",
                emoji=_ph_partial("phoney_redial"),
                style=discord.ButtonStyle.secondary,
                custom_id=f"phoney_redial:{self.target_guild_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PhoneyRedialButton:
        return cls(int(match.group("target_guild_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        manager = _get_manager(bot)
        guild = interaction.guild
        if manager is None or guild is None:
            await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
            return
        cfg = manager.get_guild(guild.id)
        if not cfg or not int(cfg["enabled"]):
            await interaction.response.send_message("Phoney no está activo en este servidor.", ephemeral=True)
            return
        if int(cfg["channel_id"]) != int(getattr(interaction, "channel_id", 0) or 0):
            await interaction.response.send_message(
                f"Usa el canal cabina <#{int(cfg['channel_id'])}> para llamar.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        ok, err, embed, view = await _initiate_call_and_notify(
            bot,
            manager,
            caller_guild=guild,
            caller_user=interaction.user,
            target_guild_id=self.target_guild_id,
        )
        if not ok or embed is None:
            await interaction.response.send_message(err or "No se pudo llamar.", ephemeral=True)
            return
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)


class PhoneyPanelDialButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"phoney_panel:(?P<guild_id>\d+)",
):
    """Botón permanente del panel fijo de cabina: abre el directorio de servidores."""

    def __init__(self, guild_id: int) -> None:
        self.guild_id = int(guild_id)
        super().__init__(
            discord.ui.Button(
                label="Llamar a un servidor",
                emoji=_ph_partial("phoney_call"),
                style=discord.ButtonStyle.primary,
                custom_id=f"phoney_panel:{self.guild_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PhoneyPanelDialButton:
        return cls(int(match.group("guild_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot = interaction.client
        manager = _get_manager(bot)
        if manager is None or interaction.guild is None:
            await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
            return
        await _open_directory_response(interaction, bot, manager, ephemeral=True)


# ---------------------------------------------------------------------------
# Directorio interactivo (`/phoney call` / `.phoney`)
# ---------------------------------------------------------------------------


class PhoneyDirectoryView(discord.ui.View):
    """Selector de servidores públicos + botón de llamada aleatoria."""

    def __init__(
        self,
        bot: Any,
        manager: PhoneyManager,
        *,
        caller_guild: Any,
        author_id: int,
        entries: list[dict[str, Any]],
    ) -> None:
        super().__init__(timeout=180.0)
        self.bot = bot
        self.manager = manager
        self.caller_guild = caller_guild
        self.author_id = int(author_id)
        self.entries = entries[:25]

        if self.entries:
            opts: list[discord.SelectOption] = []
            for e in self.entries:
                gid = int(e["guild_id"])
                name = _guild_label(bot, gid, e.get("guild_name", ""))
                g_obj = bot.get_guild(gid) if callable(getattr(bot, "get_guild", None)) else None
                members_txt = f" · {getattr(g_obj, 'member_count', 0)} miembros" if g_obj and getattr(g_obj, "member_count", None) else ""
                st = "En llamada" if e.get("busy") else "Disponible"
                opt_emoji = _ph_partial("phoney_busy" if e.get("busy") else "phoney_connected")
                opts.append(
                    discord.SelectOption(
                        label=name[:100],
                        value=str(gid),
                        description=f"{st} · {e['phone_code']}{members_txt}"[:100],
                        emoji=opt_emoji,
                    )
                )
            sel: discord.ui.Select[PhoneyDirectoryView] = discord.ui.Select(
                placeholder="Elige un servidor al que llamar...",
                options=opts,
                row=0,
            )

            async def _on_select(interaction: discord.Interaction) -> None:
                if interaction.user.id != self.author_id:
                    await interaction.response.send_message(
                        "Abre tu propio directorio con `/phoney call` o `.phoney`.",
                        ephemeral=True,
                    )
                    return
                target_gid = int(sel.values[0])
                ok, err, embed, view = await _initiate_call_and_notify(
                    self.bot,
                    self.manager,
                    caller_guild=self.caller_guild,
                    caller_user=interaction.user,
                    target_guild_id=target_gid,
                )
                if not ok or embed is None:
                    await interaction.response.send_message(err or "No se pudo llamar.", ephemeral=True)
                    return
                await interaction.response.edit_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
                self.stop()

            sel.callback = _on_select  # type: ignore[method-assign]
            self.add_item(sel)

        avail = [e for e in self.entries if not e.get("busy")]
        rnd_btn: discord.ui.Button[PhoneyDirectoryView] = discord.ui.Button(
            label="Llamada aleatoria",
            emoji=_ph_partial("phoney_random"),
            style=discord.ButtonStyle.primary,
            disabled=(not avail),
            row=1,
        )

        async def _on_random(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.author_id:
                await interaction.response.send_message(
                    "Abre tu propio directorio con `/phoney call` o `.phoney`.",
                    ephemeral=True,
                )
                return
            fresh = [e for e in self.manager.list_directory(int(self.caller_guild.id)) if not e.get("busy")]
            if not fresh:
                await interaction.response.send_message(
                    "No hay servidores libres ahora mismo.", ephemeral=True
                )
                return
            chosen = random.choice(fresh)
            ok, err, embed, view = await _initiate_call_and_notify(
                self.bot,
                self.manager,
                caller_guild=self.caller_guild,
                caller_user=interaction.user,
                target_guild_id=int(chosen["guild_id"]),
            )
            if not ok or embed is None:
                await interaction.response.send_message(err or "No se pudo llamar.", ephemeral=True)
                return
            await interaction.response.edit_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            self.stop()

        rnd_btn.callback = _on_random  # type: ignore[method-assign]
        self.add_item(rnd_btn)


async def _open_directory_response(
    target: Any,
    bot: Any,
    manager: PhoneyManager,
    *,
    codigo: str | None = None,
    ephemeral: bool = False,
) -> None:
    """Responde a una Interaction o Message abriendo el directorio o llamando por código."""
    is_interaction = isinstance(target, discord.Interaction) or hasattr(target, "response")
    guild = target.guild
    user = target.user if is_interaction else target.author
    channel_id = int(getattr(target, "channel_id", None) or getattr(getattr(target, "channel", None), "id", 0) or 0)

    async def _reply(*, content: str | None = None, embed: discord.Embed | None = None, view: discord.ui.View | None = None, eph: bool = False) -> None:
        if is_interaction:
            if target.response.is_done():
                await target.followup.send(content=content, embed=embed, view=view, ephemeral=eph, allowed_mentions=NO_MENTIONS)
            else:
                await target.response.send_message(content=content, embed=embed, view=view, ephemeral=eph, allowed_mentions=NO_MENTIONS)
        else:
            await target.reply(content=content, embed=embed, view=view, mention_author=False, allowed_mentions=NO_MENTIONS)

    if guild is None:
        await _reply(content="Phoney solo funciona dentro de un servidor.", eph=True)
        return

    cfg = manager.get_guild(guild.id)
    if not cfg or not int(cfg["enabled"]):
        await _reply(
            embed=card(
                "Phoney no configurado",
                "Un administrador debe configurar el canal cabina con `/phoney setup canal:#canal`.",
                color=ACCENT,
            ),
            eph=True,
        )
        return

    if int(cfg["channel_id"]) != channel_id:
        await _reply(
            embed=card(
                "Canal incorrecto · Phoney",
                f"Las llamadas de Phoney en este servidor se realizan en <#{int(cfg['channel_id'])}>.",
                color=ACCENT,
            ),
            eph=True,
        )
        return

    # Refrescar nombre del servidor si cambió
    if getattr(guild, "name", "") and guild.name != cfg.get("guild_name"):
        manager.upsert_guild(guild.id, guild_name=guild.name)

    # Si ya hay una llamada activa, mostrar estado + Colgar
    active = manager.get_active_call_for_guild(guild.id)
    if active is not None:
        other_gid = (
            int(active["callee_guild_id"])
            if int(active["caller_guild_id"]) == guild.id
            else int(active["caller_guild_id"])
        )
        other_name = _guild_label(bot, other_gid)
        dur = _fmt_duration(int(time.time()) - int(active["answered_at"] or active["created_at"]))
        await _reply(
            embed=card(
                _ph_title("phoney_connected", "Llamada en curso · Phoney"),
                f"Estás conectado con **{other_name}** (`{dur}`).\nPulsa **Colgar** o escribe `.hangup` para terminar.",
                color=ACCENT,
            ),
            view=_build_connected_view(int(active["call_id"])),
            eph=ephemeral,
        )
        return

    # Llamada directa por código o ID
    if codigo:
        clean_code = str(codigo).strip()
        target_cfg = manager.get_guild_by_code(clean_code)
        if target_cfg is None and clean_code.isdigit():
            target_cfg = manager.get_guild(int(clean_code))
        if target_cfg is None:
            await _reply(
                embed=card(
                    "Número no encontrado · Phoney",
                    f"No existe ningún servidor con código `{clean_code}`.",
                    color=ACCENT,
                ),
                eph=True,
            )
            return
        ok, err, emb, vw = await _initiate_call_and_notify(
            bot,
            manager,
            caller_guild=guild,
            caller_user=user,
            target_guild_id=int(target_cfg["guild_id"]),
        )
        if not ok or emb is None:
            await _reply(embed=card("No se pudo llamar · Phoney", err, color=ACCENT), eph=True)
            return
        await _reply(embed=emb, view=vw, eph=False)
        return

    # Directorio de servidores disponibles
    entries = manager.list_directory(guild.id)
    lines = [
        f"Tu número: **`{cfg['phone_code']}`** · Cabina: <#{int(cfg['channel_id'])}>",
        "",
    ]
    if not entries:
        lines.append("No hay otros servidores públicos disponibles ahora mismo.")
        lines.append("Si conoces un código privado usa `/phoney call codigo:NULL-XXXX`.")
    else:
        lines.append("**Servidores disponibles:**")
        ic_ok = _ph_icon("phoney_connected")
        ic_busy = _ph_icon("phoney_busy")
        for e in entries[:15]:
            gid = int(e["guild_id"])
            gname = _guild_label(bot, gid, e.get("guild_name", ""))
            dot = f"{ic_busy} En llamada" if e.get("busy") else f"{ic_ok} Disponible"
            lines.append(f"• **{gname}** (`{e['phone_code']}`) — {dot.strip()}")

    emb = card(
        _ph_title("phoney_call", "Phoney · Directorio"),
        "\n".join(lines),
        color=ACCENT,
        footer="Elige un servidor abajo o pulsa Llamada aleatoria",
    )
    view = PhoneyDirectoryView(
        bot,
        manager,
        caller_guild=guild,
        author_id=int(user.id),
        entries=entries,
    )
    await _reply(embed=emb, view=view, eph=ephemeral)


async def _do_hangup_command(target: Any, bot: Any, manager: PhoneyManager) -> None:
    is_interaction = isinstance(target, discord.Interaction) or hasattr(target, "response")
    guild = target.guild
    user = target.user if is_interaction else target.author
    channel_id = int(getattr(target, "channel_id", None) or getattr(getattr(target, "channel", None), "id", 0) or 0)

    async def _reply(*, embed: discord.Embed, view: discord.ui.View | None = None, eph: bool = False) -> None:
        if is_interaction:
            await target.response.send_message(embed=embed, view=view, ephemeral=eph, allowed_mentions=NO_MENTIONS)
        else:
            await target.reply(embed=embed, view=view, mention_author=False, allowed_mentions=NO_MENTIONS)

    if guild is None:
        await _reply(embed=card("Phoney", "Solo funciona dentro de un servidor.", color=ACCENT), eph=True)
        return

    cfg = manager.get_guild(guild.id)
    if cfg and int(cfg["channel_id"]) != channel_id:
        await _reply(
            embed=card("Phoney", f"Usa <#{int(cfg['channel_id'])}> para colgar la llamada.", color=ACCENT),
            eph=True,
        )
        return

    open_call = manager.get_open_call_for_guild(guild.id)
    if open_call is None:
        await _reply(
            embed=card("Phoney", "No hay ninguna llamada activa ni sonando en este servidor.", color=ACCENT),
            eph=True,
        )
        return

    was_active = open_call["status"] == "active"
    ended = manager.end_call(
        int(open_call["call_id"]),
        status="ended" if was_active else "declined",
        reason="hangup",
    )
    if ended is None:
        await _reply(embed=card("Phoney", "La llamada ya había terminado.", color=ACCENT), eph=True)
        return

    who = _user_display(user)
    is_caller = guild.id == int(open_call["caller_guild_id"])
    other_gid = int(open_call["callee_guild_id"]) if is_caller else int(open_call["caller_guild_id"])
    other_ch = int(open_call["callee_channel_id"]) if is_caller else int(open_call["caller_channel_id"])
    this_name = _guild_label(bot, guild.id)
    other_name = _guild_label(bot, other_gid)

    dur_line = ""
    if was_active:
        dur = _fmt_duration(int(ended["ended_at"] or 0) - int(ended["answered_at"] or ended["created_at"]))
        dur_line = f"\nDuración: `{dur}`."

    await _reply(
        embed=card(
            _ph_title("phoney_hangup", "Llamada finalizada · Phoney"),
            f"**{who}** colgó la llamada con **{other_name}**.{dur_line}",
            color=ACCENT,
        ),
        view=_build_redial_view(other_gid),
        eph=False,
    )
    await _send_channel_safe(
        bot,
        other_ch,
        embed=card(
            _ph_title("phoney_hangup", "Llamada finalizada · Phoney"),
            f"**{this_name}** colgó la llamada.{dur_line}",
            color=ACCENT,
        ),
        view=_build_redial_view(guild.id),
    )


# ---------------------------------------------------------------------------
# Reenvío de mensajes en llamada activa + prefijos `.phoney` / `.hangup`
# ---------------------------------------------------------------------------


async def handle_phoney_message(bot: Any, message: discord.Message, *, prefix: str = ".") -> bool:
    """Gestiona prefijos `.phoney`/`.hangup` y reenvío en vivo si el canal está en llamada.

    Devuelve `True` si el mensaje fue consumido por Phoney.
    """
    manager = _get_manager(bot)
    guild = getattr(message, "guild", None)
    author = getattr(message, "author", None)
    if manager is None or guild is None or author is None:
        return False
    if getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return False

    gid = int(guild.id)
    cid = int(getattr(getattr(message, "channel", None), "id", 0) or 0)
    content = str(getattr(message, "content", "") or "")
    stripped = content.lstrip()

    # 1) Comandos con prefijo (solo en servidores configurados o staging)
    if len(stripped) > len(prefix) and stripped[: len(prefix)].casefold() == prefix.casefold():
        after = stripped[len(prefix) :].lstrip()
        if after and after[0].isalnum():
            parts = after.split(None, 1)
            cmd_word = parts[0].lower()
            rest = parts[1].strip() if len(parts) > 1 else ""
            if cmd_word in _PHONEY_PREFIX_CMDS:
                if cmd_word in ("hangup", "colgar"):
                    await _do_hangup_command(message, bot, manager)
                    return True
                # `.phoney hangup` / `.phoney colgar`
                if rest.lower() in ("hangup", "colgar"):
                    await _do_hangup_command(message, bot, manager)
                    return True
                code_arg = rest
                if rest.lower().startswith("call "):
                    code_arg = rest[5:].strip()
                elif rest.lower() == "call":
                    code_arg = ""
                await _open_directory_response(message, bot, manager, codigo=code_arg or None)
                return True

    # 2) Reenvío de mensajes si este canal es la cabina con llamada activa
    cfg = manager.get_guild(gid)
    if not cfg or not int(cfg["enabled"]) or int(cfg["channel_id"]) != cid:
        return False

    active = manager.get_active_call_for_guild(gid)
    if active is None:
        return False

    # Ignorar comandos con prefijo que no son de Phoney (deja que el bot los procese normalmente)
    if len(stripped) > len(prefix) and stripped[: len(prefix)].casefold() == prefix.casefold():
        return False

    # Anti-flood por usuario
    if not manager.check_user_flood(int(author.id)):
        return True

    # Bloqueo de invites de Discord
    if _INVITE_RE.search(content):
        try:
            await message.reply(
                "No se permiten enlaces de invitación de Discord en llamadas Phoney.",
                mention_author=False,
                delete_after=6.0,
                allowed_mentions=NO_MENTIONS,
            )
        except Exception:
            pass
        return True

    is_caller = gid == int(active["caller_guild_id"])
    dest_gid = int(active["callee_guild_id"]) if is_caller else int(active["caller_guild_id"])
    dest_cid = int(active["callee_channel_id"]) if is_caller else int(active["caller_channel_id"])
    dest_cfg = manager.get_guild(dest_gid) or {}
    allow_imgs = bool(int(cfg.get("allow_images", 1))) and bool(int(dest_cfg.get("allow_images", 1)))

    # Moderación de imágenes/GIFs adjuntos vía Sightengine + OpenAI moderation
    files_to_send: list[discord.File] = []
    blocked_media = False
    attachments = list(getattr(message, "attachments", None) or ())
    if attachments and allow_imgs:
        svc_cfg = getattr(getattr(bot, "service", None), "config", None)
        openai_key = str(getattr(svc_cfg, "openai_key", "") or "")
        se_user = str(getattr(svc_cfg, "sightengine_user", "") or "")
        se_secret = str(getattr(svc_cfg, "sightengine_secret", "") or "")
        for att in attachments[:MAX_IMAGES_PER_MESSAGE]:
            fname = str(getattr(att, "filename", "image.png") or "image.png")
            ctype = str(getattr(att, "content_type", "") or "").lower()
            is_img = ctype.startswith("image/") or fname.lower().endswith(_ALLOWED_IMAGE_EXTS)
            if not is_img or int(getattr(att, "size", 0) or 0) > MAX_IMAGE_BYTES:
                continue
            try:
                raw = await att.read()
            except Exception:
                continue
            if not raw or len(raw) > MAX_IMAGE_BYTES:
                continue
            ok_media, _reason = await mimic.moderate_mimic_media_bytes(
                raw,
                openai_key=openai_key,
                sightengine_user=se_user,
                sightengine_secret=se_secret,
            )
            if not ok_media:
                blocked_media = True
                continue
            files_to_send.append(discord.File(io.BytesIO(raw), filename=fname[:64]))

    if blocked_media:
        try:
            await message.reply(
                "Una imagen fue bloqueada por el filtro anti-NSFW/gore de Phoney.",
                mention_author=False,
                delete_after=6.0,
                allowed_mentions=NO_MENTIONS,
            )
        except Exception:
            pass

    # Cita breve si responde a otro mensaje
    quote_prefix = ""
    if message.reference and message.reference.message_id:
        ref_msg = getattr(message.reference, "resolved", None)
        if ref_msg is not None and getattr(ref_msg, "author", None) is not None:
            ref_author = _user_display(ref_msg.author)
            ref_txt = _clean_text(getattr(ref_msg, "content", ""), limit=90).replace("\n", " ")
            if ref_txt:
                quote_prefix = f"> **{ref_author}:** {ref_txt}\n"

    clean_body = _clean_text(content, limit=1850)
    full_text = f"{quote_prefix}{clean_body}".strip()
    if not full_text and not files_to_send:
        return True

    dest_ch = await _resolve_channel(bot, dest_cid)
    if dest_ch is None:
        return True

    src_guild_name = _guild_label(bot, gid, cfg.get("guild_name", ""))
    wh_name = f"{_user_display(author)} · {src_guild_name}"[:80]
    avatar_url = str(getattr(getattr(author, "display_avatar", None), "url", "") or "")

    sent_ok = False
    wh = await _get_or_create_phoney_webhook(manager, dest_ch)
    if wh is not None:
        try:
            await wh.send(
                content=full_text or None,
                username=wh_name,
                avatar_url=avatar_url or None,
                files=files_to_send if files_to_send else discord.utils.MISSING,
                allowed_mentions=NO_MENTIONS,
            )
            sent_ok = True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            manager._webhook_cache.pop(dest_cid, None)
            # Rebobinar buffers para fallback
            for f in files_to_send:
                try:
                    f.fp.seek(0)
                except Exception:
                    pass

    if not sent_ok:
        emb = discord.Embed(description=full_text or "\u200b", color=ACCENT)
        emb.set_author(name=wh_name, icon_url=avatar_url or None)
        try:
            await dest_ch.send(
                embed=emb,
                files=files_to_send if files_to_send else discord.utils.MISSING,
                allowed_mentions=NO_MENTIONS,
            )
            sent_ok = True
        except (discord.Forbidden, discord.HTTPException):
            log.debug("phoney_relay_failed dest_channel=%s", dest_cid)

    if sent_ok:
        manager.touch_call_activity(int(active["call_id"]))
    return True


async def phoney_background_tick(bot: Any) -> int:
    """Auto-cuelga llamadas activas inactivas (> 10 min) y notifica a ambos servidores."""
    manager = _get_manager(bot)
    if manager is None:
        return 0
    timed_out = manager.pop_idle_active_calls(idle_seconds=IDLE_AUTO_HANGUP_SECONDS)
    for call in timed_out:
        cgid = int(call["caller_guild_id"])
        tgid = int(call["callee_guild_id"])
        emb = card(
            _ph_title("phoney_hangup", "Llamada cerrada por inactividad · Phoney"),
            "Pasaron 10 minutos sin mensajes y se colgó la línea automáticamente.",
            color=ACCENT,
        )
        await _send_channel_safe(bot, int(call["caller_channel_id"]), embed=emb, view=_build_redial_view(tgid))
        await _send_channel_safe(bot, int(call["callee_channel_id"]), embed=emb, view=_build_redial_view(cgid))
    return len(timed_out)


# ---------------------------------------------------------------------------
# Grupo Slash `/phoney` (Staging: solo registrado en STAGING_PHONEY_GUILDS)
# ---------------------------------------------------------------------------


class PhoneyGroup(app_commands.Group):
    """Grupo global `/phoney` para llamadas en vivo entre servidores."""

    def __init__(self, bot: Any) -> None:
        super().__init__(
            name="phoney",
            description="Llamadas en vivo entre servidores.",
        )
        self.bot = bot

        @self.command(name="call", description="Abre el directorio de servidores o marca por código.")
        @app_commands.describe(codigo="Código opcional del servidor (ej. NULL-4821)")
        async def call(interaction: discord.Interaction, codigo: str | None = None) -> None:
            manager = _get_manager(bot)
            if manager is None:
                await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
                return
            await _open_directory_response(interaction, bot, manager, codigo=codigo)

        @self.command(name="hangup", description="Cuelga la llamada activa o cancela la que está sonando.")
        async def hangup(interaction: discord.Interaction) -> None:
            manager = _get_manager(bot)
            if manager is None:
                await interaction.response.send_message("Phoney no disponible.", ephemeral=True)
                return
            await _do_hangup_command(interaction, bot, manager)

        @self.command(name="setup", description="Configura el canal cabina y opciones de Phoney (solo admins).")
        @app_commands.describe(
            canal="Canal de texto donde funcionarán las llamadas Phoney",
            visibilidad="Público (directorio), Solo por código o No molestar",
            imagenes="Permitir imágenes filtradas con Sightengine o solo texto",
            estado="Activa o desactiva Phoney en este servidor",
            publicar_panel="Publicar un mensaje fijo permanente con botón de llamar en la cabina",
        )
        async def setup(
            interaction: discord.Interaction,
            canal: discord.TextChannel | None = None,
            visibilidad: Literal["public", "code_only", "dnd"] | None = None,
            imagenes: Literal["permitir", "solo_texto"] | None = None,
            estado: Literal["activar", "desactivar"] | None = None,
            publicar_panel: bool = False,
        ) -> None:
            manager = _get_manager(bot)
            guild = interaction.guild
            if manager is None or guild is None:
                await interaction.response.send_message("Solo disponible dentro de un servidor.", ephemeral=True)
                return

            modifying = any(v is not None for v in (canal, visibilidad, imagenes, estado)) or publicar_panel
            if not modifying:
                cfg = manager.get_guild(guild.id)
                if cfg is None:
                    await interaction.response.send_message(
                        embed=card("Phoney · Configuración", "Aún no configurado. Usa `/phoney setup canal:#canal`.", color=ACCENT),
                        ephemeral=True,
                    )
                    return
                vis_map = {"public": "Público (directorio)", "code_only": "Solo por código", "dnd": "No molestar"}
                await interaction.response.send_message(
                    embed=card(
                        _ph_title("phoney_call", f"Phoney · {guild.name}"),
                        (
                            f"• **Estado:** {'Activado' if int(cfg['enabled']) else 'Desactivado'}\n"
                            f"• **Canal cabina:** <#{int(cfg['channel_id'])}>\n"
                            f"• **Número:** `{cfg['phone_code']}`\n"
                            f"• **Visibilidad:** {vis_map.get(str(cfg['visibility']), cfg['visibility'])}\n"
                            f"• **Imágenes:** {'Permitidas (filtradas)' if int(cfg['allow_images']) else 'Solo texto'}"
                        ),
                        color=ACCENT,
                    ),
                    allowed_mentions=NO_MENTIONS,
                )
                return

            if not _has_manage_guild(interaction):
                await interaction.response.send_message(
                    "Necesitas el permiso **Gestionar servidor** para configurar Phoney.",
                    ephemeral=True,
                )
                return

            try:
                cfg = manager.upsert_guild(
                    guild.id,
                    channel_id=int(canal.id) if canal is not None else None,
                    enabled=(estado == "activar") if estado is not None else None,
                    visibility=visibilidad,
                    allow_images=(imagenes == "permitir") if imagenes is not None else None,
                    guild_name=guild.name,
                )
            except ValueError as exc:
                await interaction.response.send_message(str(exc), ephemeral=True)
                return

            if publicar_panel and int(cfg["enabled"]):
                panel_emb = card(
                    _ph_title("phoney_call", "Cabina Phoney"),
                    (
                        f"Número de este servidor: **`{cfg['phone_code']}`**\n"
                        "Pulsa el botón para ver servidores disponibles o escribe `.phoney` / `/phoney call`."
                    ),
                    color=ACCENT,
                    footer="Cualquiera puede llamar, responder y colgar (.hangup)",
                )
                await _send_channel_safe(
                    bot,
                    int(cfg["channel_id"]),
                    embed=panel_emb,
                    view=_build_cabin_panel_view(guild.id),
                )

            vis_map = {"public": "Público (directorio)", "code_only": "Solo por código", "dnd": "No molestar"}
            await interaction.response.send_message(
                embed=card(
                    _ph_title("phoney_call", "Phoney · Configuración guardada"),
                    (
                        f"• **Estado:** {'Activado' if int(cfg['enabled']) else 'Desactivado'}\n"
                        f"• **Canal cabina:** <#{int(cfg['channel_id'])}>\n"
                        f"• **Número:** `{cfg['phone_code']}`\n"
                        f"• **Visibilidad:** {vis_map.get(str(cfg['visibility']), cfg['visibility'])}\n"
                        f"• **Imágenes:** {'Permitidas (filtradas)' if int(cfg['allow_images']) else 'Solo texto'}"
                    ),
                    color=ACCENT,
                ),
                allowed_mentions=NO_MENTIONS,
            )

        @self.command(name="block", description="Bloquea o desbloquea un servidor por código o ID (solo admins).")
        @app_commands.describe(servidor="Código del servidor (ej. NULL-4821) o su ID numérico")
        async def block(interaction: discord.Interaction, servidor: str) -> None:
            manager = _get_manager(bot)
            guild = interaction.guild
            if manager is None or guild is None:
                await interaction.response.send_message("Solo disponible dentro de un servidor.", ephemeral=True)
                return
            if not _has_manage_guild(interaction):
                await interaction.response.send_message(
                    "Necesitas el permiso **Gestionar servidor** para bloquear servidores.",
                    ephemeral=True,
                )
                return
            raw = str(servidor or "").strip()
            target_cfg = manager.get_guild_by_code(raw)
            if target_cfg is not None:
                tid = int(target_cfg["guild_id"])
            elif raw.isdigit():
                tid = int(raw)
            else:
                await interaction.response.send_message(
                    f"No reconocí `{raw}`. Indica un código `NULL-XXXX` o un ID de servidor.",
                    ephemeral=True,
                )
                return
            if tid == guild.id:
                await interaction.response.send_message("No puedes bloquear a tu propio servidor.", ephemeral=True)
                return
            now_blocked = manager.toggle_block(guild.id, tid)
            tname = _guild_label(bot, tid, (target_cfg or {}).get("guild_name", ""))
            txt = (
                f"Se bloqueó a **{tname}** (`{tid}`). Ya no podrá llamaros."
                if now_blocked
                else f"Se desbloqueó a **{tname}** (`{tid}`)."
            )
            await interaction.response.send_message(
                embed=card(_ph_title("phoney_hangup", "Phoney · Bloqueos"), txt, color=ACCENT),
                allowed_mentions=NO_MENTIONS,
            )


def register_phoney_dynamic_items(bot: Any) -> None:
    """Registra los botones permanentes de Phoney para que funcionen tras cualquier reinicio."""
    bot.add_dynamic_items(
        PhoneyAnswerButton,
        PhoneyDeclineButton,
        PhoneyHangupButton,
        PhoneyRedialButton,
        PhoneyPanelDialButton,
    )


def register_phoney_command(bot: Any) -> None:
    """Registra `/phoney` globalmente para todos los servidores."""
    tree = getattr(bot, "tree", None)
    if tree is None:
        return
    tree.add_command(PhoneyGroup(bot), override=True)


async def clear_phoney_staging_guilds(bot: Any) -> None:
    """Limpia copias guild-scoped antiguas de staging para evitar duplicados con el comando global."""
    tree = getattr(bot, "tree", None)
    if tree is None:
        return
    for gid in STAGING_PHONEY_GUILDS:
        target = discord.Object(id=int(gid))
        tree.clear_commands(guild=target)
        try:
            await tree.sync(guild=target)
            log.info("phoney_staging_cleared guild=%s", gid)
        except discord.HTTPException as exc:
            log.debug("phoney_staging_clear_skipped guild=%s status=%s code=%s", gid, exc.status, exc.code)


def register_phoney_staging_commands(bot: Any) -> None:
    """Compatibilidad: registra `/phoney` únicamente en los servidores de staging."""
    tree = getattr(bot, "tree", None)
    if tree is None:
        return
    for gid in STAGING_PHONEY_GUILDS:
        try:
            tree.add_command(PhoneyGroup(bot), guild=discord.Object(id=int(gid)), override=True)
        except Exception:
            log.warning("phoney_staging_register_failed guild=%s", gid, exc_info=True)


async def sync_phoney_staging_guilds(bot: Any) -> None:
    """Compatibilidad: sincroniza servidores de staging."""
    tree = getattr(bot, "tree", None)
    if tree is None:
        return
    for gid in STAGING_PHONEY_GUILDS:
        try:
            synced = await tree.sync(guild=discord.Object(id=int(gid)))
            log.info("phoney_staging_synced guild=%s count=%s", gid, len(synced))
        except discord.HTTPException as exc:
            log.warning("phoney_staging_sync_skipped guild=%s status=%s code=%s", gid, exc.status, exc.code)


__all__ = [
    "IDLE_AUTO_HANGUP_SECONDS",
    "PhoneyAnswerButton",
    "PhoneyDeclineButton",
    "PhoneyDirectoryView",
    "PhoneyGroup",
    "PhoneyHangupButton",
    "PhoneyManager",
    "PhoneyPanelDialButton",
    "PhoneyRedialButton",
    "STAGING_PHONEY_GUILDS",
    "STAGING_PRESEED_CONFIG",
    "clear_phoney_staging_guilds",
    "handle_phoney_message",
    "phoney_background_tick",
    "register_phoney_command",
    "register_phoney_dynamic_items",
    "register_phoney_staging_commands",
    "sync_phoney_staging_guilds",
]
