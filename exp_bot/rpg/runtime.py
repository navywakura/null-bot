"""High-level runtime engine for Null v2.4.2 hybrid Economy + Pet RPG + Minigames + XP."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Union

from .catalog import (
    BADGE_CATALOG,
    BG_THEMES,
    EGG_CATALOG,
    EXPLORE_ZONES,
    FISH_CATALOG,
    FISH_ZONES,
    GLOBAL_SHOP_ITEMS,
    MINE_ZONES,
    MYSTERY_CRATE_IDS,
    MYSTERY_CRATE_LOOT_TABLES,
    ORE_CATALOG,
    PET_SPECIES,
    PET_VISUAL_VARIANTS,
    QUEST_TEMPLATE_BY_KEY,
    RARE_FISH_IDS,
    RARE_ORE_IDS,
    compute_decayed_care,
    compute_elo_delta,
    generate_daily_quests,
    get_species,
    get_tier_perks,
    level_from_xp,
    normalize_rpg_tier,
    pet_level_from_xp,
    roll_egg_species,
    roll_fish_catch,
    roll_mine_drop,
    simulate_pet_battle,
    species_by_rarity,
    tier_meets_minimum,
    xp_progress,
)
from .storage import RpgStorage

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Domain Exceptions
# ---------------------------------------------------------------------------


class RpgError(Exception):
    """Base user-safe domain error for Null RPG & Economy."""

    def __init__(self, message: str, *, code: str = "rpg_error") -> None:
        super().__init__(message)
        self.code = code


class InsufficientFundsError(RpgError):
    def __init__(self, message: str = "Fondos insuficientes.") -> None:
        super().__init__(message, code="insufficient_funds")


class CooldownActiveError(RpgError):
    def __init__(self, remaining_seconds: int, message: str | None = None) -> None:
        rem = max(1, int(remaining_seconds))
        super().__init__(
            message or f"Acción en enfriamiento. Espera {rem}s.",
            code="cooldown_active",
        )
        self.remaining_seconds = rem


class ActiveGameLockError(RpgError):
    def __init__(self, active_game: str) -> None:
        super().__init__(
            f"Tienes una partida activa ({active_game}). Termínala antes de usar esta acción.",
            code="active_game_lock",
        )
        self.active_game = active_game


class GuildEconomyDisabledError(RpgError):
    def __init__(self) -> None:
        super().__init__(
            "La economía local de este servidor está desactivada.",
            code="guild_economy_disabled",
        )


class NotFoundError(RpgError):
    def __init__(self, message: str = "Elemento no encontrado.") -> None:
        super().__init__(message, code="not_found")


class LimitReachedError(RpgError):
    def __init__(self, message: str = "Has alcanzado el límite permitido.") -> None:
        super().__init__(message, code="limit_reached")


class RpgBannedError(RpgError):
    def __init__(self, reason: str = "") -> None:
        clean = str(reason or "").strip()
        msg = (
            f"Estás baneado del sistema RPG global de Null. Motivo: {clean}"
            if clean
            else "Estás baneado del sistema RPG global de Null."
        )
        super().__init__(msg, code="rpg_banned")
        self.reason = clean


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

XP_COOLDOWN_SECONDS = 120
XP_FLUSH_INTERVAL_SECONDS = 45.0
GAME_LOCK_TTL_SECONDS = 180
GLOBAL_CASINO_DAILY_WAGER_CAP = 2000

PET_CARE_COOLDOWN_SECONDS = 900
PET_EXPLORE_COOLDOWN_SECONDS = 1800
FISH_CAST_COOLDOWN_SECONDS = 300
MINE_DIG_COOLDOWN_SECONDS = 300
PVP_RANKED_COOLDOWN_SECONDS = 60

MAX_CUSTOM_LORE_LINES = 20
MAX_XP_BOOST_MULT = 3.0
MAX_XP_BOOST_CHANNELS = 50

_SENTINEL = object()
_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_MENTION_GUARD_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)


def _parse_json_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x).strip() for x in parsed if str(x).strip()]


def _parse_json_int_list(raw: Any) -> list[int]:
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        try:
            items = json.loads(str(raw))
        except (ValueError, TypeError):
            return []
    if not isinstance(items, list):
        return []
    out: list[int] = []
    for x in items:
        if isinstance(x, bool):
            continue
        try:
            val = int(x)
        except (ValueError, TypeError):
            continue
        if val > 0:
            out.append(val)
    return out

_ALLOWED_GUILD_SETTINGS: dict[str, tuple[type, Any, Any]] = {
    "enabled": (int, 0, 1),
    "global_xp_enabled": (int, 0, 1),
    "server_xp_enabled": (int, 0, 1),
    "currency_name": (str, 1, 32),
    "currency_symbol": (str, 1, 16),
    "starting_cash": (int, 0, 1_000_000),
    "work_min": (int, 0, 1_000_000),
    "work_max": (int, 0, 1_000_000),
    "work_cd": (int, 5, 86400),
    "adv_min": (int, 0, 1_000_000),
    "adv_max": (int, 0, 1_000_000),
    "adv_cd": (int, 5, 86400),
    "crime_min": (int, 0, 1_000_000),
    "crime_max": (int, 0, 1_000_000),
    "crime_fine_pct": (float, 0.0, 1.0),
    "crime_fail_rate": (float, 0.0, 1.0),
    "crime_cd": (int, 5, 86400),
    "rob_cd": (int, 5, 86400),
    "rob_fine_pct": (float, 0.0, 1.0),
    "rob_fail_rate": (float, 0.0, 1.0),
    "levelup_card_enabled": (int, 0, 1),
    "levelup_channel_id": (int, 0, None),
}

_PET_STAT_COL: dict[str, str] = {
    "atk": "stat_atk",
    "def": "stat_def",
    "hunt": "stat_hunt",
    "caza": "stat_hunt",
    "res": "stat_res",
}

_PET_BASE_STAT_ATTR: dict[str, str] = {
    "atk": "base_atk",
    "def": "base_def",
    "hunt": "base_hunt",
    "caza": "base_hunt",
    "res": "base_res",
}


def utc_date_str(now: int | None = None) -> str:
    ts = int(now if now is not None else time.time())
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _seconds_until_next_utc_day(now: int) -> int:
    dt = datetime.fromtimestamp(now, tz=timezone.utc)
    nxt = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((nxt - dt).total_seconds()))


class RpgRuntime:
    """Deterministic hybrid Economy + Pet RPG + Minigames + XP runtime engine."""

    def __init__(
        self,
        db_path: Union[Path, str] = "data/rpg.sqlite3",
        *,
        storage: RpgStorage | None = None,
        xp_cooldown_seconds: int = XP_COOLDOWN_SECONDS,
        xp_flush_interval_seconds: float = XP_FLUSH_INTERVAL_SECONDS,
        xp_per_message: int = 20,
        game_lock_ttl_seconds: int = GAME_LOCK_TTL_SECONDS,
        global_casino_daily_cap: int = GLOBAL_CASINO_DAILY_WAGER_CAP,
    ) -> None:
        self.storage = storage if storage is not None else RpgStorage(db_path)
        self.xp_cooldown_seconds = max(1, int(xp_cooldown_seconds))
        self.xp_flush_interval_seconds = max(0.05, float(xp_flush_interval_seconds))
        self.xp_per_message = max(1, int(xp_per_message))
        self.game_lock_ttl_seconds = max(1, int(game_lock_ttl_seconds))
        self.global_casino_daily_cap = max(1, int(global_casino_daily_cap))

        # RAM state for anti-spam XP buffer and active game locks
        self._ram_lock = threading.RLock()
        self._xp_last_seen: dict[tuple[int, int], float] = {}
        self._pending_global_xp: dict[int, tuple[int, int]] = {}  # uid -> (xp_delta, chat_xp_delta)
        self._pending_server_xp: dict[tuple[int, int], int] = {}  # (gid, uid) -> server_xp_delta
        self._pending_quest_chat: dict[int, int] = {}  # uid -> count
        self._cached_global_xp: dict[int, int] = {}
        self._cached_server_xp: dict[tuple[int, int], int] = {}
        self._cached_guild_xp_boost: dict[int, tuple[frozenset[int], float, float, bool, bool]] = {}
        self._active_games: dict[int, tuple[str, float]] = {}  # uid -> (game_name, expires_at)
        self._banned_user_ids: set[int] = self.storage.all_rpg_banned_ids()

        # Async background flush task
        self._flush_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None

    # ------------------------------------------------------------------
    # Lifecycle & Background XP Flush Task
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Starts the 45-second background XP batch flush loop."""
        if self._flush_task is not None and not self._flush_task.done():
            return
        self._stop_event = asyncio.Event()
        self._flush_task = asyncio.create_task(self._flush_loop(), name="rpg-xp-flusher")

    async def stop(self) -> None:
        """Stops the background flush loop and persists all buffered XP immediately."""
        if self._stop_event is not None:
            self._stop_event.set()
        task = self._flush_task
        self._flush_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.flush_xp_now()

    async def _flush_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.xp_flush_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass
            try:
                self.flush_xp_now()
            except Exception:
                log.exception("Failed periodic RPG XP batch flush")

    def close(self) -> None:
        try:
            self.flush_xp_now()
        finally:
            self.storage.close()

    # ------------------------------------------------------------------
    # RAM Anti-Spam XP Buffer (120s cooldown, zero P2W, 45s batch flush)
    # ------------------------------------------------------------------

    def _get_guild_xp_boost_cached(
        self, guild_id: int
    ) -> tuple[frozenset[int], float, float, bool, bool]:
        gid = int(guild_id)
        cached = self._cached_guild_xp_boost.get(gid)
        if cached is not None:
            return cached
        settings = self.storage.get_guild_settings(gid)
        channels = frozenset(_parse_json_int_list(settings.get("xp_boost_channels_json")))
        raw_cm = float(settings.get("xp_boost_mult", 1.0) or 1.0)
        raw_wm = float(settings.get("xp_weekend_mult", 1.0) or 1.0)
        cm = min(MAX_XP_BOOST_MULT, max(1.0, raw_cm if math.isfinite(raw_cm) else 1.0))
        wm = min(MAX_XP_BOOST_MULT, max(1.0, raw_wm if math.isfinite(raw_wm) else 1.0))
        g_xp_on = bool(int(settings.get("global_xp_enabled", 1)))
        s_xp_on = bool(int(settings.get("server_xp_enabled", 1)))
        entry = (channels, cm, wm, g_xp_on, s_xp_on)
        self._cached_guild_xp_boost[gid] = entry
        return entry

    def record_chat_message(
        self,
        user_id: int,
        guild_id: int = 0,
        *,
        channel_id: int = 0,
        is_bot: bool = False,
        allow_server_xp: bool = True,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Records a chat message in RAM with a 120s per-(user, guild) anti-spam window.

        NEVER applies tier or guild multipliers to `global_xp` or `chat_activity_xp` —
        global Chat Activity XP is 100% pure chat participation.
        Optional `[MAX]` guild channel/weekend multipliers apply STRICTLY ONLY to `server_xp`.
        Respects per-guild `global_xp_enabled` and `server_xp_enabled` toggles.
        """
        if is_bot:
            return None
        uid = int(user_id)
        if uid in self._banned_user_ids:
            return None
        gid = max(0, int(guild_id or 0))
        cid = max(0, int(channel_id or 0))
        ts = float(now if now is not None else time.time())
        key = (uid, gid)

        with self._ram_lock:
            boost_channels: frozenset[int] = frozenset()
            ch_mult = 1.0
            wk_mult = 1.0
            global_xp_on = True
            server_xp_on = gid > 0
            if gid > 0:
                boost_channels, ch_mult, wk_mult, global_xp_on, server_xp_on = (
                    self._get_guild_xp_boost_cached(gid)
                )
                if not allow_server_xp:
                    server_xp_on = False
                if not global_xp_on and not server_xp_on:
                    return None

            last = self._xp_last_seen.get(key)
            if last is not None and (ts - last) < self.xp_cooldown_seconds:
                return None
            self._xp_last_seen[key] = ts

            base_delta = self.xp_per_message
            g_delta = base_delta if global_xp_on else 0
            global_level_up: dict[str, Any] | None = None

            if global_xp_on:
                if uid not in self._cached_global_xp:
                    row = self.storage.get_global_user(uid)
                    self._cached_global_xp[uid] = int(row["xp"]) if row else 0
                old_g_xp = self._cached_global_xp[uid]
                new_g_xp = old_g_xp + g_delta
                self._cached_global_xp[uid] = new_g_xp
                old_g_lv = level_from_xp(old_g_xp)
                new_g_lv = level_from_xp(new_g_xp)

                prev_g, prev_chat = self._pending_global_xp.get(uid, (0, 0))
                self._pending_global_xp[uid] = (prev_g + g_delta, prev_chat + g_delta)
                self._pending_quest_chat[uid] = self._pending_quest_chat.get(uid, 0) + 1

                if new_g_lv > old_g_lv:
                    global_level_up = {
                        "user_id": uid,
                        "old_level": old_g_lv,
                        "new_level": new_g_lv,
                        "xp": new_g_xp,
                    }

            server_level_up: dict[str, Any] | None = None
            s_delta = 0
            eff_mult = 1.0
            if gid > 0 and server_xp_on:
                if cid > 0 and cid in boost_channels and ch_mult > 1.0:
                    eff_mult *= ch_mult
                if wk_mult > 1.0 and datetime.fromtimestamp(ts, tz=timezone.utc).weekday() >= 5:
                    eff_mult *= wk_mult
                eff_mult = min(MAX_XP_BOOST_MULT, max(1.0, eff_mult))
                s_delta = max(1, int(round(base_delta * eff_mult)))

                s_key = (gid, uid)
                if s_key not in self._cached_server_xp:
                    s_row = self.storage.get_guild_user(gid, uid)
                    self._cached_server_xp[s_key] = int(s_row["server_xp"]) if s_row else 0
                old_s_xp = self._cached_server_xp[s_key]
                new_s_xp = old_s_xp + s_delta
                self._cached_server_xp[s_key] = new_s_xp
                old_s_lv = level_from_xp(old_s_xp)
                new_s_lv = level_from_xp(new_s_xp)
                self._pending_server_xp[s_key] = self._pending_server_xp.get(s_key, 0) + s_delta

                if new_s_lv > old_s_lv:
                    settings = self.storage.get_guild_settings(gid)
                    unlocked_roles = self._get_level_roles_in_range(gid, old_s_lv + 1, new_s_lv)
                    server_level_up = {
                        "guild_id": gid,
                        "user_id": uid,
                        "old_level": old_s_lv,
                        "new_level": new_s_lv,
                        "server_xp": new_s_xp,
                        "unlocked_roles": unlocked_roles,
                        "levelup_card_enabled": bool(settings["levelup_card_enabled"]),
                        "levelup_channel_id": settings["levelup_channel_id"],
                    }

            return {
                "awarded": True,
                "user_id": uid,
                "guild_id": gid,
                "global_xp_delta": g_delta,
                "chat_activity_xp_delta": g_delta,
                "server_xp_delta": s_delta,
                "server_xp_mult": round(eff_mult, 4),
                "global_level_up": global_level_up,
                "server_level_up": server_level_up,
            }

    def flush_xp_now(self, *, now: int | None = None) -> dict[str, int]:
        """Flushes all pending RAM XP batches atomically into SQLite WAL."""
        with self._ram_lock:
            if (
                not self._pending_global_xp
                and not self._pending_server_xp
                and not self._pending_quest_chat
            ):
                return {"global_users_flushed": 0, "guild_users_flushed": 0}
            pending_g = dict(self._pending_global_xp)
            pending_s = dict(self._pending_server_xp)
            pending_q = dict(self._pending_quest_chat)
            self._pending_global_xp.clear()
            self._pending_server_xp.clear()
            self._pending_quest_chat.clear()

        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)

        with self.storage.transaction() as con:
            for uid, (dxp, dchat) in pending_g.items():
                con.execute(
                    """
                    INSERT OR IGNORE INTO global_users (user_id, created_at, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (uid, ts, ts),
                )
                row = con.execute(
                    "SELECT xp, chat_activity_xp FROM global_users WHERE user_id = ?",
                    (uid,),
                ).fetchone()
                new_xp = int(row["xp"]) + dxp
                new_chat_xp = int(row["chat_activity_xp"]) + dchat
                new_lv = level_from_xp(new_xp)
                con.execute(
                    """
                    UPDATE global_users
                    SET xp = ?, chat_activity_xp = ?, level = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (new_xp, new_chat_xp, new_lv, ts, uid),
                )
                with self._ram_lock:
                    self._cached_global_xp[uid] = new_xp + self._pending_global_xp.get(uid, (0, 0))[0]

            for (gid, uid), dsxp in pending_s.items():
                con.execute(
                    "INSERT OR IGNORE INTO guild_eco_settings (guild_id) VALUES (?)",
                    (gid,),
                )
                s_row = con.execute(
                    "SELECT starting_cash FROM guild_eco_settings WHERE guild_id = ?",
                    (gid,),
                ).fetchone()
                starting_cash = int(s_row["starting_cash"]) if s_row else 500
                con.execute(
                    "INSERT OR IGNORE INTO guild_users (guild_id, user_id, cash) VALUES (?, ?, ?)",
                    (gid, uid, starting_cash),
                )
                u_row = con.execute(
                    "SELECT server_xp FROM guild_users WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                new_s_xp = int(u_row["server_xp"]) + dsxp
                new_s_lv = level_from_xp(new_s_xp)
                con.execute(
                    """
                    UPDATE guild_users
                    SET server_xp = ?, server_level = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_s_xp, new_s_lv, gid, uid),
                )
                with self._ram_lock:
                    self._cached_server_xp[(gid, uid)] = (
                        new_s_xp + self._pending_server_xp.get((gid, uid), 0)
                    )

            for uid, count in pending_q.items():
                self._advance_quest_in_tx(con, uid, "chat_msg", count, today, ts)

        return {
            "global_users_flushed": len(pending_g),
            "guild_users_flushed": len(pending_s),
        }

    def _get_level_roles_in_range(self, guild_id: int, min_lv: int, max_lv: int) -> list[dict[str, int]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                """
                SELECT level, role_id FROM guild_level_roles
                WHERE guild_id = ? AND level >= ? AND level <= ?
                ORDER BY level ASC
                """,
                (int(guild_id), int(min_lv), int(max_lv)),
            ).fetchall()
            return [{"level": int(r["level"]), "role_id": int(r["role_id"])} for r in rows]

    # ------------------------------------------------------------------
    # Active Game Lock (RAM guard with automatic stale TTL)
    # ------------------------------------------------------------------

    def get_active_game(self, user_id: int, *, now: float | None = None) -> str | None:
        uid = int(user_id)
        ts = float(now if now is not None else time.time())
        with self._ram_lock:
            entry = self._active_games.get(uid)
            if entry is None:
                return None
            game_name, expires_at = entry
            if ts >= expires_at:
                self._active_games.pop(uid, None)
                return None
            return game_name

    def acquire_game_lock(
        self,
        user_id: int,
        game_name: str,
        *,
        ttl_seconds: int | None = None,
        now: float | None = None,
    ) -> bool:
        uid = int(user_id)
        ts = float(now if now is not None else time.time())
        ttl = max(1, int(ttl_seconds if ttl_seconds is not None else self.game_lock_ttl_seconds))
        with self._ram_lock:
            current = self.get_active_game(uid, now=ts)
            if current is not None:
                return False
            self._active_games[uid] = (str(game_name), ts + ttl)
            return True

    def release_game_lock(self, user_id: int, game_name: str | None = None) -> bool:
        uid = int(user_id)
        with self._ram_lock:
            entry = self._active_games.get(uid)
            if entry is None:
                return False
            if game_name is not None and entry[0] != str(game_name):
                return False
            self._active_games.pop(uid, None)
            return True

    def assert_no_active_game(self, user_id: int, *, now: float | None = None) -> None:
        active = self.get_active_game(user_id, now=now)
        if active is not None:
            raise ActiveGameLockError(active)

    @contextmanager
    def active_game_lock(
        self,
        user_id: int,
        game_name: str,
        *,
        ttl_seconds: int | None = None,
    ) -> Iterator[str]:
        if not self.acquire_game_lock(user_id, game_name, ttl_seconds=ttl_seconds):
            existing = self.get_active_game(user_id) or game_name
            raise ActiveGameLockError(existing)
        try:
            yield str(game_name)
        finally:
            self.release_game_lock(user_id, game_name)

    # ------------------------------------------------------------------
    # Global Economy & Daily Quests
    # ------------------------------------------------------------------

    def get_global_profile(self, user_id: int, *, now: int | None = None) -> dict[str, Any]:
        uid = int(user_id)
        user = self.storage.ensure_global_user(uid, now=now)
        lv, cur_xp, next_xp = xp_progress(int(user["xp"]))
        active_pet = (
            self.get_pet(int(user["active_pet_id"]), now=now)
            if user.get("active_pet_id") is not None
            else None
        )
        equipped_badges = _parse_json_str_list(user.get("equipped_badges_json"))
        if not equipped_badges and user.get("equipped_badge"):
            equipped_badges = [str(user["equipped_badge"])]
        with self.storage._lock:
            rare_count = int(
                self.storage.conn.execute(
                    "SELECT COUNT(*) FROM fish_rare_dex WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
            rare_ore_count = int(
                self.storage.conn.execute(
                    "SELECT COUNT(*) FROM mine_rare_dex WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
            pet_count = int(
                self.storage.conn.execute(
                    "SELECT COUNT(*) FROM pets WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
        return {
            **user,
            "equipped_badges": equipped_badges,
            "level": lv,
            "level_xp": cur_xp,
            "next_level_xp": next_xp,
            "active_pet": active_pet,
            "pet_count": pet_count,
            "rare_fish_count": rare_count,
            "rare_fish_total": len(RARE_FISH_IDS),
            "rare_ore_count": rare_ore_count,
            "rare_ore_total": len(RARE_ORE_IDS),
            "global_rank": self.get_global_rank(uid, kind="xp"),
            "chat_rank": self.get_global_rank(uid, kind="chat_xp"),
        }

    def grant_global_currency(
        self,
        user_id: int,
        *,
        credits: int = 0,
        shards: int = 0,
        xp: int = 0,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Atomically adjusts global credits/shards/XP (never touches pure `chat_activity_xp`)."""
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            new_credits = max(0, int(user["credits"]) + int(credits))
            new_shards = max(0, int(user["shards"]) + int(shards))
            new_xp = max(0, int(user["xp"]) + int(xp))
            new_lv = level_from_xp(new_xp)
            con.execute(
                """
                UPDATE global_users
                SET credits = ?, shards = ?, xp = ?, level = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_credits, new_shards, new_xp, new_lv, ts, uid),
            )
            with self._ram_lock:
                self._cached_global_xp[uid] = new_xp + self._pending_global_xp.get(uid, (0, 0))[0]
            row = con.execute("SELECT * FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert row is not None
            return dict(row)

    def claim_daily(
        self,
        user_id: int,
        *,
        gift_to_user_id: int | None = None,
        tier: str = "free",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Claims global daily reward (resets at 00:00 UTC) with optional social gift bonus."""
        uid = int(user_id)
        gift_uid = int(gift_to_user_id) if gift_to_user_id is not None else None
        if gift_uid is not None and gift_uid == uid:
            raise RpgError("No puedes regalarte el diario a ti mismo.", code="invalid_target")

        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        yesterday = (
            datetime.fromtimestamp(ts, tz=timezone.utc) - timedelta(days=1)
        ).strftime("%Y-%m-%d")
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            last_daily = int(user["last_daily_at"])
            if last_daily > 0 and (last_daily >= ts or utc_date_str(last_daily) >= today):
                raise CooldownActiveError(
                    _seconds_until_next_utc_day(ts),
                    "Ya reclamaste tu diario hoy (se reinicia a las 00:00 UTC).",
                )

            if last_daily > 0 and utc_date_str(last_daily) == yesterday:
                streak = max(1, int(user["daily_streak"])) + 1
            else:
                streak = 1

            base_credits = 250 + min(streak - 1, 14) * 25
            base_shards = 2 if (streak % 7 == 0) else 1

            sender_credits = 0
            sender_shards = 0
            sender_bonus_shards = 0
            recipient_credits = 0
            recipient_shards = 0

            if gift_uid is not None:
                self.storage.ensure_global_user(gift_uid, now=ts)
                # Social gift bonus: recipient gets +20% credits; sender gets +30% credits & +1 shard + tier generosity bonus
                recipient_credits = int(round(base_credits * 1.20))
                recipient_shards = base_shards
                sender_credits = int(round(base_credits * 0.30))
                sender_bonus_shards = perks.daily_gift_sender_bonus_shards
                sender_shards = 1 + sender_bonus_shards
                con.execute(
                    """
                    UPDATE global_users
                    SET credits = credits + ?, shards = shards + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (recipient_credits, recipient_shards, ts, gift_uid),
                )
            else:
                sender_credits = base_credits
                sender_shards = base_shards

            con.execute(
                """
                UPDATE global_users
                SET credits = credits + ?, shards = shards + ?,
                    daily_streak = ?, last_daily_at = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (sender_credits, sender_shards, streak, ts, ts, uid),
            )
            self._advance_quest_in_tx(con, uid, "daily_claim", 1, today, ts)

            sender_row = con.execute("SELECT * FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert sender_row is not None

        return {
            "user_id": uid,
            "gift_to_user_id": gift_uid,
            "tier": perks.tier,
            "streak": streak,
            "base_credits": base_credits,
            "base_shards": base_shards,
            "sender_credits": sender_credits,
            "sender_shards": sender_shards,
            "sender_bonus_shards": sender_bonus_shards,
            "recipient_credits": recipient_credits,
            "recipient_shards": recipient_shards,
            "credits_after": int(sender_row["credits"]),
            "shards_after": int(sender_row["shards"]),
            "utc_date": today,
        }

    def _ensure_daily_quests_in_tx(
        self,
        con: Any,
        user_id: int,
        utc_date: str,
        ts: int,
    ) -> list[dict[str, Any]]:
        con.execute(
            "INSERT OR IGNORE INTO global_users (user_id, created_at, updated_at) VALUES (?, ?, ?)",
            (user_id, ts, ts),
        )
        rows = con.execute(
            """
            SELECT * FROM daily_quests
            WHERE user_id = ? AND utc_date = ?
            ORDER BY slot_idx ASC
            """,
            (user_id, utc_date),
        ).fetchall()
        if len(rows) == 5:
            return [dict(r) for r in rows]

        templates = generate_daily_quests(user_id, utc_date)
        for idx, tmpl in enumerate(templates):
            con.execute(
                """
                INSERT OR IGNORE INTO daily_quests
                (user_id, utc_date, slot_idx, quest_key, target, progress, reward_credits, reward_shards, claimed)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, 0)
                """,
                (
                    user_id,
                    utc_date,
                    idx,
                    tmpl.quest_key,
                    tmpl.target,
                    tmpl.reward_credits,
                    tmpl.reward_shards,
                ),
            )
        rows = con.execute(
            """
            SELECT * FROM daily_quests
            WHERE user_id = ? AND utc_date = ?
            ORDER BY slot_idx ASC
            """,
            (user_id, utc_date),
        ).fetchall()
        return [dict(r) for r in rows]

    def _enrich_quest_row(self, row: dict[str, Any]) -> dict[str, Any]:
        tmpl = QUEST_TEMPLATE_BY_KEY.get(row["quest_key"])
        return {
            **row,
            "action_type": tmpl.action_type if tmpl else "",
            "title": tmpl.title if tmpl else row["quest_key"],
            "description": tmpl.description if tmpl else "",
            "completed": int(row["progress"]) >= int(row["target"]),
            "claimed": bool(row["claimed"]),
        }

    def _advance_quest_in_tx(
        self,
        con: Any,
        user_id: int,
        action_type: str,
        amount: int,
        utc_date: str,
        ts: int,
    ) -> list[dict[str, Any]]:
        if amount <= 0:
            return []
        quests = self._ensure_daily_quests_in_tx(con, user_id, utc_date, ts)
        updated: list[dict[str, Any]] = []
        for q in quests:
            tmpl = QUEST_TEMPLATE_BY_KEY.get(q["quest_key"])
            if tmpl is None or tmpl.action_type != action_type or q["claimed"]:
                continue
            new_prog = min(int(q["target"]), int(q["progress"]) + int(amount))
            if new_prog != int(q["progress"]):
                con.execute(
                    """
                    UPDATE daily_quests SET progress = ?
                    WHERE user_id = ? AND utc_date = ? AND slot_idx = ?
                    """,
                    (new_prog, user_id, utc_date, int(q["slot_idx"])),
                )
                q["progress"] = new_prog
                updated.append(self._enrich_quest_row(q))
        return updated

    def get_daily_quests(self, user_id: int, *, now: int | None = None) -> list[dict[str, Any]]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        with self.storage.transaction() as con:
            rows = self._ensure_daily_quests_in_tx(con, uid, today, ts)
        return [self._enrich_quest_row(r) for r in rows]

    def advance_quest(
        self,
        user_id: int,
        action_type: str,
        amount: int = 1,
        *,
        now: int | None = None,
    ) -> list[dict[str, Any]]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        with self.storage.transaction() as con:
            return self._advance_quest_in_tx(con, uid, str(action_type), int(amount), today, ts)

    def claim_daily_quest(
        self,
        user_id: int,
        slot_idx: int | None = None,
        *,
        tier: str = "free",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Claims one (by `slot_idx`) or all completed unclaimed daily quests for today."""
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            quests = self._ensure_daily_quests_in_tx(con, uid, today, ts)
            targets = (
                [q for q in quests if int(q["slot_idx"]) == int(slot_idx)]
                if slot_idx is not None
                else quests
            )
            if slot_idx is not None and not targets:
                raise NotFoundError("Misión diaria no encontrada.")

            claimed_slots: list[int] = []
            total_credits = 0
            total_base_shards = 0
            total_bonus_shards = 0

            for q in targets:
                if q["claimed"]:
                    if slot_idx is not None:
                        raise RpgError("Esta misión ya fue reclamada.", code="already_claimed")
                    continue
                if int(q["progress"]) < int(q["target"]):
                    if slot_idx is not None:
                        raise RpgError("Aún no has completado esta misión.", code="quest_incomplete")
                    continue
                con.execute(
                    """
                    UPDATE daily_quests SET claimed = 1
                    WHERE user_id = ? AND utc_date = ? AND slot_idx = ?
                    """,
                    (uid, today, int(q["slot_idx"])),
                )
                base_s = int(q["reward_shards"])
                if base_s > 0 and perks.quest_shard_bonus_pct > 0:
                    total_s = int(math.ceil(base_s * (1.0 + perks.quest_shard_bonus_pct / 100.0)))
                else:
                    total_s = base_s
                total_credits += int(q["reward_credits"])
                total_base_shards += base_s
                total_bonus_shards += max(0, total_s - base_s)
                claimed_slots.append(int(q["slot_idx"]))

            if not claimed_slots:
                raise RpgError("No tienes misiones completadas pendientes de reclamar.", code="none_claimable")

            total_shards = total_base_shards + total_bonus_shards
            con.execute(
                """
                UPDATE global_users
                SET credits = credits + ?, shards = shards + ?, updated_at = ?
                WHERE user_id = ?
                """,
                (total_credits, total_shards, ts, uid),
            )
            u_row = con.execute("SELECT credits, shards FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert u_row is not None

        return {
            "user_id": uid,
            "utc_date": today,
            "claimed_slots": claimed_slots,
            "credits_awarded": total_credits,
            "shards_awarded": total_shards,
            "bonus_shards": total_bonus_shards,
            "tier": perks.tier,
            "credits_after": int(u_row["credits"]),
            "shards_after": int(u_row["shards"]),
        }

    # ------------------------------------------------------------------
    # Local Guild Sandbox Economy (`(guild_id, user_id)` — strictly isolated)
    # ------------------------------------------------------------------

    def _enrich_guild_settings(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "custom_work_texts": _parse_json_str_list(row.get("custom_work_texts_json")),
            "custom_crime_texts": _parse_json_str_list(row.get("custom_crime_texts_json")),
            "xp_boost_channels": _parse_json_int_list(row.get("xp_boost_channels_json")),
        }

    def get_guild_settings(self, guild_id: int) -> dict[str, Any]:
        return self._enrich_guild_settings(self.storage.get_guild_settings(int(guild_id)))

    def update_guild_settings(self, guild_id: int, **kwargs: Any) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {}
        for key, raw_val in kwargs.items():
            if key not in _ALLOWED_GUILD_SETTINGS:
                raise ValueError(f"Configuración de economía local no válida: {key!r}")
            typ, lo, hi = _ALLOWED_GUILD_SETTINGS[key]
            if key == "levelup_channel_id" and raw_val is None:
                updates[key] = None
                continue
            if typ is str:
                sval = str(raw_val).strip()
                if not (lo <= len(sval) <= hi):
                    raise ValueError(f"{key} debe tener entre {lo} y {hi} caracteres.")
                updates[key] = sval
            elif typ is int:
                if isinstance(raw_val, bool) and key not in ("enabled", "levelup_card_enabled"):
                    raise ValueError(f"{key} debe ser un entero.")
                ival = int(raw_val)
                if ival < lo or (hi is not None and ival > hi):
                    raise ValueError(f"{key} fuera de rango.")
                updates[key] = ival
            elif typ is float:
                if isinstance(raw_val, bool):
                    raise ValueError(f"{key} debe ser numérico.")
                fval = float(raw_val)
                if not math.isfinite(fval) or fval < lo or (hi is not None and fval > hi):
                    raise ValueError(f"{key} fuera de rango.")
                updates[key] = fval

        with self.storage.transaction() as con:
            current = self.storage.ensure_guild_settings(gid)
            merged = {**current, **updates}
            for prefix in ("work", "adv", "crime"):
                if int(merged[f"{prefix}_min"]) > int(merged[f"{prefix}_max"]):
                    raise ValueError(f"{prefix}_min no puede ser mayor que {prefix}_max.")
            if updates:
                cols = ", ".join(f"{k} = ?" for k in updates)
                con.execute(
                    f"UPDATE guild_eco_settings SET {cols} WHERE guild_id = ?",
                    (*updates.values(), gid),
                )
            row = con.execute(
                "SELECT * FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            assert row is not None
        with self._ram_lock:
            self._cached_guild_xp_boost.pop(gid, None)
        return self._enrich_guild_settings(dict(row))

    def set_guild_custom_texts(
        self,
        guild_id: int,
        *,
        tier: str = "free",
        work_texts: Iterable[str] | None = None,
        crime_texts: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Configures up to 20 custom lore lines for `local_work` and `local_crime` (`[MAX]`/`[PREMIUM]+`)."""
        gid = int(guild_id)
        perks = get_tier_perks(tier)

        def _clean_lines(lines: Iterable[str] | None) -> list[str] | None:
            if lines is None:
                return None
            if isinstance(lines, (str, bytes)):
                raise ValueError("Debes proporcionar una lista de textos, no una cadena suelta.")
            cleaned: list[str] = []
            for raw_line in lines:
                txt = "".join(ch for ch in str(raw_line or "").strip() if ord(ch) >= 32)
                txt = _MENTION_GUARD_RE.sub(lambda m: f"@\u200b{m.group(1)}", txt)[:240].strip()
                if txt:
                    cleaned.append(txt)
            if len(cleaned) > MAX_CUSTOM_LORE_LINES:
                raise LimitReachedError(
                    f"Máximo {MAX_CUSTOM_LORE_LINES} textos personalizados permitidos por categoría."
                )
            return cleaned

        clean_work = _clean_lines(work_texts)
        clean_crime = _clean_lines(crime_texts)

        if not perks.allow_guild_custom_lore_and_xp_boost and (
            (clean_work and len(clean_work) > 0) or (clean_crime and len(clean_crime) > 0)
        ):
            raise RpgError(
                "Los textos personalizados de economía local requieren servidor [MAX] / rango [PREMIUM] o superior.",
                code="tier_required",
            )

        with self.storage.transaction() as con:
            current = self.storage.ensure_guild_settings(gid)
            new_work_json = (
                json.dumps(clean_work, ensure_ascii=False)
                if clean_work is not None
                else str(current.get("custom_work_texts_json", "[]"))
            )
            new_crime_json = (
                json.dumps(clean_crime, ensure_ascii=False)
                if clean_crime is not None
                else str(current.get("custom_crime_texts_json", "[]"))
            )
            con.execute(
                """
                UPDATE guild_eco_settings
                SET custom_work_texts_json = ?, custom_crime_texts_json = ?
                WHERE guild_id = ?
                """,
                (new_work_json, new_crime_json, gid),
            )
            row = con.execute(
                "SELECT * FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            assert row is not None
            return self._enrich_guild_settings(dict(row))

    def set_guild_xp_boost(
        self,
        guild_id: int,
        *,
        tier: str = "free",
        channel_ids: Iterable[int] | None = None,
        channel_mult: float | None = None,
        weekend_mult: float | None = None,
    ) -> dict[str, Any]:
        """Configures `[MAX]`/`[PREMIUM]+` local server XP boost (strictly `1.0..3.0`, server_xp ONLY)."""
        gid = int(guild_id)
        perks = get_tier_perks(tier)

        clean_channels: list[int] | None = None
        if channel_ids is not None:
            dedup: list[int] = []
            seen: set[int] = set()
            for raw_cid in channel_ids:
                if isinstance(raw_cid, bool):
                    raise ValueError("channel_id inválido.")
                cid = int(raw_cid)
                if cid <= 0:
                    raise ValueError("channel_id debe ser un entero positivo.")
                if cid not in seen:
                    seen.add(cid)
                    dedup.append(cid)
            if len(dedup) > MAX_XP_BOOST_CHANNELS:
                raise LimitReachedError(f"Máximo {MAX_XP_BOOST_CHANNELS} canales con boost de XP.")
            clean_channels = dedup

        clean_cm: float | None = None
        if channel_mult is not None:
            if isinstance(channel_mult, bool):
                raise ValueError("channel_mult debe ser numérico.")
            cm = float(channel_mult)
            if not math.isfinite(cm) or cm < 1.0 or cm > MAX_XP_BOOST_MULT:
                raise ValueError(f"channel_mult debe estar entre 1.0 y {MAX_XP_BOOST_MULT:.1f}.")
            clean_cm = round(cm, 4)

        clean_wm: float | None = None
        if weekend_mult is not None:
            if isinstance(weekend_mult, bool):
                raise ValueError("weekend_mult debe ser numérico.")
            wm = float(weekend_mult)
            if not math.isfinite(wm) or wm < 1.0 or wm > MAX_XP_BOOST_MULT:
                raise ValueError(f"weekend_mult debe estar entre 1.0 y {MAX_XP_BOOST_MULT:.1f}.")
            clean_wm = round(wm, 4)

        enabling_boost = (
            (clean_channels is not None and len(clean_channels) > 0)
            or (clean_cm is not None and clean_cm > 1.0)
            or (clean_wm is not None and clean_wm > 1.0)
        )
        if enabling_boost and not perks.allow_guild_custom_lore_and_xp_boost:
            raise RpgError(
                "El boost de XP local requiere servidor [MAX] / rango [PREMIUM] o superior.",
                code="tier_required",
            )

        with self.storage.transaction() as con:
            current = self.storage.ensure_guild_settings(gid)
            final_channels = (
                clean_channels
                if clean_channels is not None
                else _parse_json_int_list(current.get("xp_boost_channels_json"))
            )
            final_cm = (
                clean_cm
                if clean_cm is not None
                else float(current.get("xp_boost_mult", 1.0) or 1.0)
            )
            final_wm = (
                clean_wm
                if clean_wm is not None
                else float(current.get("xp_weekend_mult", 1.0) or 1.0)
            )
            con.execute(
                """
                UPDATE guild_eco_settings
                SET xp_boost_channels_json = ?, xp_boost_mult = ?, xp_weekend_mult = ?
                WHERE guild_id = ?
                """,
                (json.dumps(final_channels), final_cm, final_wm, gid),
            )
            row = con.execute(
                "SELECT * FROM guild_eco_settings WHERE guild_id = ?",
                (gid,),
            ).fetchone()
            assert row is not None

        with self._ram_lock:
            self._cached_guild_xp_boost[gid] = (
                frozenset(final_channels),
                final_cm,
                final_wm,
                bool(int(row["global_xp_enabled"])),
                bool(int(row["server_xp_enabled"])),
            )
        return self._enrich_guild_settings(dict(row))

    def _require_guild_eco_enabled(self, guild_id: int) -> dict[str, Any]:
        settings = self.storage.ensure_guild_settings(int(guild_id))
        if not int(settings["enabled"]):
            raise GuildEconomyDisabledError()
        return settings

    def get_guild_balance(self, guild_id: int, user_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        uid = int(user_id)
        settings = self.storage.ensure_guild_settings(gid)
        user = self.storage.ensure_guild_user(gid, uid)
        lv, cur_xp, next_xp = xp_progress(int(user["server_xp"]))
        return {
            **user,
            "total": int(user["cash"]) + int(user["bank"]),
            "server_level": lv,
            "server_level_xp": cur_xp,
            "server_next_level_xp": next_xp,
            "enabled": bool(settings["enabled"]),
            "currency_name": settings["currency_name"],
            "currency_symbol": settings["currency_symbol"],
        }

    def local_work(
        self,
        guild_id: int,
        user_id: int,
        *,
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        ts = int(now if now is not None else time.time())
        self.assert_no_active_game(uid, now=ts)
        r = rng or random.Random()

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            elapsed = ts - int(user["last_work_at"])
            cd = int(settings["work_cd"])
            if int(user["last_work_at"]) > 0 and elapsed < cd:
                raise CooldownActiveError(cd - elapsed)

            lo = int(settings["work_min"])
            hi = max(lo, int(settings["work_max"]))
            reward = r.randint(lo, hi)
            custom_lines = _parse_json_str_list(settings.get("custom_work_texts_json"))
            custom_text = r.choice(custom_lines) if custom_lines else None
            new_cash = int(user["cash"]) + reward
            con.execute(
                "UPDATE guild_users SET cash = ?, last_work_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, ts, gid, uid),
            )
            self._advance_quest_in_tx(con, uid, "local_work", 1, utc_date_str(ts), ts)

        return {
            "guild_id": gid,
            "user_id": uid,
            "action": "work",
            "reward": reward,
            "custom_text": custom_text,
            "cash": new_cash,
            "bank": int(user["bank"]),
            "currency_symbol": settings["currency_symbol"],
            "currency_name": settings["currency_name"],
        }

    def local_adventure(
        self,
        guild_id: int,
        user_id: int,
        *,
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        ts = int(now if now is not None else time.time())
        self.assert_no_active_game(uid, now=ts)
        r = rng or random.Random()

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            elapsed = ts - int(user["last_adv_at"])
            cd = int(settings["adv_cd"])
            if int(user["last_adv_at"]) > 0 and elapsed < cd:
                raise CooldownActiveError(cd - elapsed)

            lo = int(settings["adv_min"])
            hi = max(lo, int(settings["adv_max"]))
            reward = r.randint(lo, hi)
            new_cash = int(user["cash"]) + reward
            con.execute(
                "UPDATE guild_users SET cash = ?, last_adv_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, ts, gid, uid),
            )
            self._advance_quest_in_tx(con, uid, "local_work", 1, utc_date_str(ts), ts)

        return {
            "guild_id": gid,
            "user_id": uid,
            "action": "adventure",
            "reward": reward,
            "cash": new_cash,
            "bank": int(user["bank"]),
            "currency_symbol": settings["currency_symbol"],
            "currency_name": settings["currency_name"],
        }

    def local_crime(
        self,
        guild_id: int,
        user_id: int,
        *,
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        ts = int(now if now is not None else time.time())
        self.assert_no_active_game(uid, now=ts)
        r = rng or random.Random()

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            elapsed = ts - int(user["last_crime_at"])
            cd = int(settings["crime_cd"])
            if int(user["last_crime_at"]) > 0 and elapsed < cd:
                raise CooldownActiveError(cd - elapsed)

            failed = r.random() < float(settings["crime_fail_rate"])
            cash = int(user["cash"])
            if failed:
                fine = min(cash, max(0, int(round(cash * float(settings["crime_fine_pct"])))))
                new_cash = cash - fine
                delta = -fine
            else:
                lo = int(settings["crime_min"])
                hi = max(lo, int(settings["crime_max"]))
                reward = r.randint(lo, hi)
                new_cash = cash + reward
                delta = reward

            custom_lines = _parse_json_str_list(settings.get("custom_crime_texts_json"))
            custom_text = r.choice(custom_lines) if custom_lines else None

            con.execute(
                "UPDATE guild_users SET cash = ?, last_crime_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, ts, gid, uid),
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "action": "crime",
            "success": not failed,
            "delta": delta,
            "custom_text": custom_text,
            "cash": new_cash,
            "bank": int(user["bank"]),
            "currency_symbol": settings["currency_symbol"],
            "currency_name": settings["currency_name"],
        }

    def local_rob(
        self,
        guild_id: int,
        robber_id: int,
        target_id: int,
        *,
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        gid, rid, tid = int(guild_id), int(robber_id), int(target_id)
        if rid == tid:
            raise RpgError("No puedes robarte a ti mismo.", code="invalid_target")
        ts = int(now if now is not None else time.time())
        self.assert_no_active_game(rid, now=ts)
        r = rng or random.Random()

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            robber = self.storage.ensure_guild_user(gid, rid)
            target = self.storage.ensure_guild_user(gid, tid)

            elapsed = ts - int(robber["last_rob_at"])
            cd = int(settings["rob_cd"])
            if int(robber["last_rob_at"]) > 0 and elapsed < cd:
                raise CooldownActiveError(cd - elapsed)

            target_cash = int(target["cash"])
            if target_cash <= 0:
                raise RpgError("El objetivo no tiene efectivo fuera del banco.", code="no_target_cash")

            failed = r.random() < float(settings["rob_fail_rate"])
            robber_cash = int(robber["cash"])
            if failed:
                fine = min(robber_cash, max(0, int(round(robber_cash * float(settings["rob_fine_pct"])))))
                new_robber_cash = robber_cash - fine
                new_target_cash = target_cash
                delta = -fine
            else:
                steal_pct = r.uniform(0.15, 0.45)
                stolen = max(1, min(target_cash, int(round(target_cash * steal_pct))))
                new_robber_cash = robber_cash + stolen
                new_target_cash = target_cash - stolen
                delta = stolen

            con.execute(
                "UPDATE guild_users SET cash = ?, last_rob_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_robber_cash, ts, gid, rid),
            )
            if not failed:
                con.execute(
                    "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                    (new_target_cash, gid, tid),
                )

        return {
            "guild_id": gid,
            "robber_id": rid,
            "target_id": tid,
            "success": not failed,
            "delta": delta,
            "robber_cash": new_robber_cash,
            "target_cash": new_target_cash,
            "currency_symbol": settings["currency_symbol"],
        }

    def local_deposit(
        self,
        guild_id: int,
        user_id: int,
        amount: int | str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        self.assert_no_active_game(uid, now=now)

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            cash = int(user["cash"])
            bank = int(user["bank"])
            if isinstance(amount, str) and amount.strip().lower() in ("all", "todo", "max"):
                amt = cash
            else:
                amt = int(amount)
            if amt <= 0:
                raise InsufficientFundsError("La cantidad a depositar debe ser mayor que 0.")
            if amt > cash:
                raise InsufficientFundsError("No tienes suficiente efectivo para depositar.")
            new_cash = cash - amt
            new_bank = bank + amt
            con.execute(
                "UPDATE guild_users SET cash = ?, bank = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, new_bank, gid, uid),
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "amount": amt,
            "cash": new_cash,
            "bank": new_bank,
            "currency_symbol": settings["currency_symbol"],
        }

    def local_withdraw(
        self,
        guild_id: int,
        user_id: int,
        amount: int | str,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        self.assert_no_active_game(uid, now=now)

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            cash = int(user["cash"])
            bank = int(user["bank"])
            if isinstance(amount, str) and amount.strip().lower() in ("all", "todo", "max"):
                amt = bank
            else:
                amt = int(amount)
            if amt <= 0:
                raise InsufficientFundsError("La cantidad a retirar debe ser mayor que 0.")
            if amt > bank:
                raise InsufficientFundsError("No tienes suficiente saldo en el banco.")
            new_cash = cash + amt
            new_bank = bank - amt
            con.execute(
                "UPDATE guild_users SET cash = ?, bank = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, new_bank, gid, uid),
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "amount": amt,
            "cash": new_cash,
            "bank": new_bank,
            "currency_symbol": settings["currency_symbol"],
        }

    def local_transfer(
        self,
        guild_id: int,
        from_user_id: int,
        to_user_id: int,
        amount: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        gid, fid, tid = int(guild_id), int(from_user_id), int(to_user_id)
        if fid == tid:
            raise RpgError("No puedes transferirte dinero a ti mismo.", code="invalid_target")
        amt = int(amount)
        if amt <= 0:
            raise ValueError("La cantidad debe ser mayor que 0.")
        self.assert_no_active_game(fid, now=now)

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            sender = self.storage.ensure_guild_user(gid, fid)
            receiver = self.storage.ensure_guild_user(gid, tid)
            if int(sender["cash"]) < amt:
                raise InsufficientFundsError("Efectivo insuficiente para transferir.")
            new_sender_cash = int(sender["cash"]) - amt
            new_receiver_cash = int(receiver["cash"]) + amt
            con.execute(
                "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                (new_sender_cash, gid, fid),
            )
            con.execute(
                "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                (new_receiver_cash, gid, tid),
            )

        return {
            "guild_id": gid,
            "from_user_id": fid,
            "to_user_id": tid,
            "amount": amt,
            "sender_cash": new_sender_cash,
            "receiver_cash": new_receiver_cash,
            "currency_symbol": settings["currency_symbol"],
        }

    def local_admin_adjust(
        self,
        guild_id: int,
        user_id: int,
        *,
        cash_delta: int = 0,
        bank_delta: int = 0,
        set_cash: int | None = None,
        set_bank: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = int(guild_id), int(user_id)
        with self.storage.transaction() as con:
            user = self.storage.ensure_guild_user(gid, uid)
            new_cash = int(set_cash) if set_cash is not None else int(user["cash"]) + int(cash_delta)
            new_bank = int(set_bank) if set_bank is not None else int(user["bank"]) + int(bank_delta)
            new_cash = max(0, new_cash)
            new_bank = max(0, new_bank)
            con.execute(
                "UPDATE guild_users SET cash = ?, bank = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, new_bank, gid, uid),
            )
            row = con.execute(
                "SELECT * FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            assert row is not None
            return dict(row)

    # ------------------------------------------------------------------
    # Guild Role Incomes (salary / tax) & Level Roles
    # ------------------------------------------------------------------

    def set_role_income(
        self,
        guild_id: int,
        role_id: int,
        amount: int,
        cooldown_sec: int = 86400,
        *,
        tier: str = "free",
    ) -> dict[str, Any]:
        gid, rid = int(guild_id), int(role_id)
        cd = max(60, int(cooldown_sec))
        amt = int(amount)
        if amt == 0:
            raise ValueError("amount no puede ser 0 (positivo = salario, negativo = impuesto).")
        perks = get_tier_perks(tier)
        with self.storage.transaction() as con:
            self.storage.ensure_guild_settings(gid)
            existing = con.execute(
                "SELECT 1 FROM guild_role_incomes WHERE guild_id = ? AND role_id = ?",
                (gid, rid),
            ).fetchone()
            if existing is None and perks.max_role_incomes is not None:
                cnt = int(
                    con.execute(
                        "SELECT COUNT(*) FROM guild_role_incomes WHERE guild_id = ?",
                        (gid,),
                    ).fetchone()[0]
                )
                if cnt >= perks.max_role_incomes:
                    raise LimitReachedError(
                        f"Este servidor alcanzó el máximo de {perks.max_role_incomes} salarios/impuestos por rol."
                    )
            con.execute(
                """
                INSERT INTO guild_role_incomes (guild_id, role_id, amount, cooldown_sec)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, role_id) DO UPDATE SET
                    amount = excluded.amount,
                    cooldown_sec = excluded.cooldown_sec
                """,
                (gid, rid, amt, cd),
            )
            row = con.execute(
                "SELECT * FROM guild_role_incomes WHERE guild_id = ? AND role_id = ?",
                (gid, rid),
            ).fetchone()
            assert row is not None
            return dict(row)

    def remove_role_income(self, guild_id: int, role_id: int) -> bool:
        with self.storage.transaction() as con:
            cur = con.execute(
                "DELETE FROM guild_role_incomes WHERE guild_id = ? AND role_id = ?",
                (int(guild_id), int(role_id)),
            )
            return cur.rowcount > 0

    def list_role_incomes(self, guild_id: int) -> list[dict[str, Any]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM guild_role_incomes WHERE guild_id = ? ORDER BY amount DESC",
                (int(guild_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def collect_role_income(
        self,
        guild_id: int,
        user_id: int,
        role_ids: Iterable[int],
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Collects eligible role salaries and taxes for user's matching guild roles."""
        gid, uid = int(guild_id), int(user_id)
        ts = int(now if now is not None else time.time())
        self.assert_no_active_game(uid, now=ts)
        user_roles = {int(r) for r in role_ids}

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            rows = con.execute(
                "SELECT role_id, amount, cooldown_sec FROM guild_role_incomes WHERE guild_id = ?",
                (gid,),
            ).fetchall()
            matching = [dict(r) for r in rows if int(r["role_id"]) in user_roles]
            if not matching:
                raise NotFoundError("No tienes roles con salario o impuesto configurado.")

            applied: list[dict[str, Any]] = []
            net_delta = 0
            min_wait: int | None = None
            scope_key = f"guild:{gid}"

            for entry in matching:
                rid = int(entry["role_id"])
                action_key = f"role_income:{rid}"
                rem = self.storage.get_cooldown_remaining(scope_key, uid, action_key, now=ts)
                if rem > 0:
                    min_wait = rem if min_wait is None else min(min_wait, rem)
                    continue
                amt = int(entry["amount"])
                net_delta += amt
                applied.append({"role_id": rid, "amount": amt})
                self.storage.set_cooldown(scope_key, uid, action_key, int(entry["cooldown_sec"]), now=ts)

            if not applied:
                raise CooldownActiveError(min_wait or 60)

            new_cash = max(0, int(user["cash"]) + net_delta)
            con.execute(
                "UPDATE guild_users SET cash = ?, last_income_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, ts, gid, uid),
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "applied": applied,
            "net_delta": net_delta,
            "cash": new_cash,
            "bank": int(user["bank"]),
            "currency_symbol": settings["currency_symbol"],
        }

    def set_level_role(
        self,
        guild_id: int,
        level: int,
        role_id: int,
        *,
        tier: str = "free",
    ) -> dict[str, Any]:
        gid, lv, rid = int(guild_id), int(level), int(role_id)
        if lv < 1:
            raise ValueError("El nivel debe ser >= 1.")
        perks = get_tier_perks(tier)
        with self.storage.transaction() as con:
            self.storage.ensure_guild_settings(gid)
            existing = con.execute(
                "SELECT 1 FROM guild_level_roles WHERE guild_id = ? AND level = ?",
                (gid, lv),
            ).fetchone()
            if existing is None and perks.max_level_roles is not None:
                cnt = int(
                    con.execute(
                        "SELECT COUNT(*) FROM guild_level_roles WHERE guild_id = ?",
                        (gid,),
                    ).fetchone()[0]
                )
                if cnt >= perks.max_level_roles:
                    raise LimitReachedError(
                        f"Este servidor alcanzó el máximo de {perks.max_level_roles} roles por nivel."
                    )
            con.execute(
                """
                INSERT INTO guild_level_roles (guild_id, level, role_id)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, level) DO UPDATE SET role_id = excluded.role_id
                """,
                (gid, lv, rid),
            )
            return {"guild_id": gid, "level": lv, "role_id": rid}

    def remove_level_role(self, guild_id: int, level: int) -> bool:
        with self.storage.transaction() as con:
            cur = con.execute(
                "DELETE FROM guild_level_roles WHERE guild_id = ? AND level = ?",
                (int(guild_id), int(level)),
            )
            return cur.rowcount > 0

    def list_level_roles(self, guild_id: int) -> list[dict[str, Any]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                "SELECT guild_id, level, role_id FROM guild_level_roles WHERE guild_id = ? ORDER BY level ASC",
                (int(guild_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Pet RPG System
    # ------------------------------------------------------------------

    def _hydrate_pet(self, row: dict[str, Any], *, now: int | None = None) -> dict[str, Any]:
        ts = int(now if now is not None else time.time())
        elapsed = max(0, ts - int(row["last_care_at"]))
        aff, hun, hyg = compute_decayed_care(
            int(row["affection"]),
            int(row["hunger"]),
            int(row["hygiene"]),
            elapsed,
        )
        species = PET_SPECIES.get(row["species_id"])
        return {
            **row,
            "affection": aff,
            "hunger": hun,
            "hygiene": hyg,
            "species_name": species.name if species else row["species_id"],
            "element": species.element if species else "null",
            "sprite_filename": species.sprite_filename if species else f"{row['species_id']}.png",
        }

    def adopt_starter_pet(
        self,
        user_id: int,
        species_id: str | None = None,
        nickname: str = "",
        *,
        tier: str = "free",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Adopts a free Common starter pet for a user who currently owns 0 pets."""
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        commons = species_by_rarity("common")
        if species_id is None:
            species = commons[0]
        else:
            species = get_species(species_id)
            if species is None or species.rarity != "common":
                raise RpgError("La mascota inicial debe ser una especie común válida.", code="invalid_species")

        perks = get_tier_perks(tier)
        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            count = int(
                con.execute("SELECT COUNT(*) FROM pets WHERE user_id = ?", (uid,)).fetchone()[0]
            )
            if count > 0:
                raise LimitReachedError("Ya adoptaste tu mascota inicial. Consigue más incubando huevos.")
            if count >= perks.max_pets:
                raise LimitReachedError(f"Límite máximo de mascotas alcanzado ({perks.max_pets}).")
            clean_nick = str(nickname or "").strip()[:32] or species.name
            cur = con.execute(
                """
                INSERT INTO pets (
                    user_id, species_id, nickname, rarity, level, xp,
                    affection, hunger, hygiene,
                    stat_atk, stat_def, stat_hunt, stat_res, stat_points,
                    last_care_at, created_at
                ) VALUES (?, ?, ?, ?, 1, 0, 90, 90, 90, ?, ?, ?, ?, 2, ?, ?)
                """,
                (
                    uid,
                    species.species_id,
                    clean_nick,
                    species.rarity,
                    species.base_atk,
                    species.base_def,
                    species.base_hunt,
                    species.base_res,
                    ts,
                    ts,
                ),
            )
            pet_id = int(cur.lastrowid)
            con.execute(
                "UPDATE global_users SET active_pet_id = ?, updated_at = ? WHERE user_id = ?",
                (pet_id, ts, uid),
            )
            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (pet_id,)).fetchone()
            assert row is not None
            return self._hydrate_pet(dict(row), now=ts)

    def start_egg_incubation(
        self,
        user_id: int,
        egg_type: str,
        *,
        tier: str = "free",
        consume_inventory: bool = True,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        key = str(egg_type or "").strip().lower()
        egg_def = EGG_CATALOG.get(key)
        if egg_def is None:
            raise NotFoundError(f"Tipo de huevo desconocido: {egg_type!r}")
        ts = int(now if now is not None else time.time())
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            active_count = int(
                con.execute(
                    "SELECT COUNT(*) FROM pet_eggs WHERE user_id = ? AND hatched = 0",
                    (uid,),
                ).fetchone()[0]
            )
            if active_count >= perks.max_active_eggs:
                raise LimitReachedError(
                    f"Solo puedes incubar hasta {perks.max_active_eggs} huevo(s) simultáneamente."
                )
            if consume_inventory:
                inv_item = f"egg_{key}"
                if not self.storage.consume_global_item(uid, inv_item, 1):
                    raise NotFoundError(f"No tienes un {egg_def.name} en tu inventario global.")
            hatch_at = ts + egg_def.hatch_seconds
            cur = con.execute(
                """
                INSERT INTO pet_eggs (user_id, egg_type, started_at, hatch_at, hatched)
                VALUES (?, ?, ?, ?, 0)
                """,
                (uid, key, ts, hatch_at),
            )
            row = con.execute("SELECT * FROM pet_eggs WHERE egg_id = ?", (int(cur.lastrowid),)).fetchone()
            assert row is not None
            return dict(row)

    def list_eggs(self, user_id: int, *, include_hatched: bool = False) -> list[dict[str, Any]]:
        with self.storage._lock:
            if include_hatched:
                rows = self.storage.conn.execute(
                    "SELECT * FROM pet_eggs WHERE user_id = ? ORDER BY egg_id ASC",
                    (int(user_id),),
                ).fetchall()
            else:
                rows = self.storage.conn.execute(
                    "SELECT * FROM pet_eggs WHERE user_id = ? AND hatched = 0 ORDER BY hatch_at ASC",
                    (int(user_id),),
                ).fetchall()
            return [dict(r) for r in rows]

    def speedup_egg(
        self,
        user_id: int,
        egg_id: int,
        seconds: int,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid, eid = int(user_id), int(egg_id)
        ts = int(now if now is not None else time.time())
        with self.storage.transaction() as con:
            row = con.execute(
                "SELECT * FROM pet_eggs WHERE egg_id = ? AND user_id = ? AND hatched = 0",
                (eid, uid),
            ).fetchone()
            if row is None:
                raise NotFoundError("Huevo en incubación no encontrado.")
            new_hatch = min(int(row["hatch_at"]), max(ts, int(row["hatch_at"]) - max(0, int(seconds))))
            con.execute("UPDATE pet_eggs SET hatch_at = ? WHERE egg_id = ?", (new_hatch, eid))
            updated = con.execute("SELECT * FROM pet_eggs WHERE egg_id = ?", (eid,)).fetchone()
            assert updated is not None
            return dict(updated)

    def hatch_egg(
        self,
        user_id: int,
        egg_id: int,
        *,
        nickname: str = "",
        tier: str = "free",
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        uid, eid = int(user_id), int(egg_id)
        ts = int(now if now is not None else time.time())
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            egg = con.execute(
                "SELECT * FROM pet_eggs WHERE egg_id = ? AND user_id = ?",
                (eid, uid),
            ).fetchone()
            if egg is None:
                raise NotFoundError("Huevo no encontrado.")
            if int(egg["hatched"]):
                raise RpgError("Este huevo ya eclosionó.", code="already_hatched")
            remaining = int(egg["hatch_at"]) - ts
            if remaining > 0:
                raise CooldownActiveError(remaining, f"Al huevo aún le faltan {remaining}s para eclosionar.")

            pet_count = int(
                con.execute("SELECT COUNT(*) FROM pets WHERE user_id = ?", (uid,)).fetchone()[0]
            )
            if pet_count >= perks.max_pets:
                raise LimitReachedError(f"Has alcanzado tu límite de {perks.max_pets} mascotas.")

            species = roll_egg_species(str(egg["egg_type"]), rng=rng)
            clean_nick = str(nickname or "").strip()[:32] or species.name
            con.execute("UPDATE pet_eggs SET hatched = 1 WHERE egg_id = ?", (eid,))
            cur = con.execute(
                """
                INSERT INTO pets (
                    user_id, species_id, nickname, rarity, level, xp,
                    affection, hunger, hygiene,
                    stat_atk, stat_def, stat_hunt, stat_res, stat_points,
                    last_care_at, created_at
                ) VALUES (?, ?, ?, ?, 1, 0, 90, 90, 90, ?, ?, ?, ?, 2, ?, ?)
                """,
                (
                    uid,
                    species.species_id,
                    clean_nick,
                    species.rarity,
                    species.base_atk,
                    species.base_def,
                    species.base_hunt,
                    species.base_res,
                    ts,
                    ts,
                ),
            )
            pet_id = int(cur.lastrowid)
            if user.get("active_pet_id") is None:
                con.execute(
                    "UPDATE global_users SET active_pet_id = ?, updated_at = ? WHERE user_id = ?",
                    (pet_id, ts, uid),
                )
            pet_row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (pet_id,)).fetchone()
            assert pet_row is not None
            return self._hydrate_pet(dict(pet_row), now=ts)

    def get_pet(self, pet_id: int, *, now: int | None = None) -> dict[str, Any] | None:
        with self.storage._lock:
            row = self.storage.conn.execute(
                "SELECT * FROM pets WHERE pet_id = ?",
                (int(pet_id),),
            ).fetchone()
            if row is None:
                return None
            return self._hydrate_pet(dict(row), now=now)

    def list_pets(self, user_id: int, *, now: int | None = None) -> list[dict[str, Any]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM pets WHERE user_id = ? ORDER BY level DESC, pet_id ASC",
                (int(user_id),),
            ).fetchall()
            return [self._hydrate_pet(dict(r), now=now) for r in rows]

    def get_active_pet(self, user_id: int, *, now: int | None = None) -> dict[str, Any] | None:
        user = self.storage.get_global_user(int(user_id))
        if user is None or user.get("active_pet_id") is None:
            return None
        return self.get_pet(int(user["active_pet_id"]), now=now)

    def _resolve_user_pet_in_tx(self, con: Any, user_id: int, pet_id: int | None) -> dict[str, Any]:
        if pet_id is not None:
            row = con.execute(
                "SELECT * FROM pets WHERE pet_id = ? AND user_id = ?",
                (int(pet_id), int(user_id)),
            ).fetchone()
        else:
            u = con.execute(
                "SELECT active_pet_id FROM global_users WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if u is None or u["active_pet_id"] is None:
                row = None
            else:
                row = con.execute(
                    "SELECT * FROM pets WHERE pet_id = ? AND user_id = ?",
                    (int(u["active_pet_id"]), int(user_id)),
                ).fetchone()
        if row is None:
            raise NotFoundError("No se encontró la mascota especificada (o no tienes una activa).")
        return dict(row)

    def set_active_pet(self, user_id: int, pet_id: int) -> dict[str, Any]:
        uid, pid = int(user_id), int(pet_id)
        ts = int(time.time())
        with self.storage.transaction() as con:
            pet = self._resolve_user_pet_in_tx(con, uid, pid)
            con.execute(
                "UPDATE global_users SET active_pet_id = ?, updated_at = ? WHERE user_id = ?",
                (pid, ts, uid),
            )
            return self._hydrate_pet(pet, now=ts)

    def rename_pet(self, user_id: int, pet_id: int, nickname: str) -> dict[str, Any]:
        uid, pid = int(user_id), int(pet_id)
        clean = str(nickname or "").strip()[:32]
        if not clean:
            raise ValueError("El apodo no puede estar vacío.")
        with self.storage.transaction() as con:
            self._resolve_user_pet_in_tx(con, uid, pid)
            con.execute("UPDATE pets SET nickname = ? WHERE pet_id = ?", (clean, pid))
            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (pid,)).fetchone()
            assert row is not None
            return self._hydrate_pet(dict(row))

    def _add_pet_xp_in_tx(self, con: Any, pet: dict[str, Any], xp_gain: int) -> tuple[int, int, int]:
        pid = int(pet["pet_id"])
        fresh = con.execute(
            "SELECT level, xp, stat_points FROM pets WHERE pet_id = ?",
            (pid,),
        ).fetchone()
        cur_lv = int(fresh["level"]) if fresh is not None else int(pet["level"])
        cur_xp = int(fresh["xp"]) if fresh is not None else int(pet["xp"])
        cur_pts = int(fresh["stat_points"]) if fresh is not None else int(pet["stat_points"])
        new_xp = cur_xp + max(0, int(xp_gain))
        new_lv = pet_level_from_xp(new_xp)
        gained_levels = max(0, new_lv - cur_lv)
        new_points = cur_pts + gained_levels * 2
        con.execute(
            "UPDATE pets SET xp = ?, level = ?, stat_points = ? WHERE pet_id = ?",
            (new_xp, new_lv, new_points, pid),
        )
        return new_lv, new_xp, gained_levels

    def care_pet(
        self,
        user_id: int,
        pet_id: int | None,
        action: str,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Performs a pet care action (`feed`, `play`, `clean`) with live decay + XP gain."""
        uid = int(user_id)
        act = str(action or "").strip().lower()
        deltas = {
            "feed": (5, 30, 0),
            "play": (30, -5, -5),
            "clean": (5, 0, 35),
        }
        if act not in deltas:
            raise ValueError("Acción de cuidado inválida (usa: feed, play, clean).")
        ts = int(now if now is not None else time.time())

        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
            cd_action = f"pet_{act}:{pet['pet_id']}"
            rem = self.storage.get_cooldown_remaining("global", uid, cd_action, now=ts)
            if rem > 0:
                raise CooldownActiveError(rem)

            aff, hun, hyg = compute_decayed_care(
                int(pet["affection"]),
                int(pet["hunger"]),
                int(pet["hygiene"]),
                max(0, ts - int(pet["last_care_at"])),
            )
            da, dh, dhy = deltas[act]
            aff = max(0, min(100, aff + da))
            hun = max(0, min(100, hun + dh))
            hyg = max(0, min(100, hyg + dhy))

            con.execute(
                """
                UPDATE pets SET affection = ?, hunger = ?, hygiene = ?, last_care_at = ?
                WHERE pet_id = ?
                """,
                (aff, hun, hyg, ts, int(pet["pet_id"])),
            )
            new_lv, new_xp, gained_lv = self._add_pet_xp_in_tx(con, pet, 15)
            self.storage.set_cooldown("global", uid, cd_action, PET_CARE_COOLDOWN_SECONDS, now=ts)
            self._advance_quest_in_tx(con, uid, "pet_care", 1, utc_date_str(ts), ts)

            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(pet["pet_id"]),)).fetchone()
            assert row is not None

        return {
            "action": act,
            "pet": self._hydrate_pet(dict(row), now=ts),
            "xp_gained": 15,
            "levels_gained": gained_lv,
            "new_level": new_lv,
            "new_xp": new_xp,
        }

    def train_pet_stat(
        self,
        user_id: int,
        pet_id: int | None,
        stat: str,
        points: int = 1,
    ) -> dict[str, Any]:
        uid = int(user_id)
        pts = int(points)
        if pts <= 0:
            raise ValueError("Debes asignar al menos 1 punto.")
        col = _PET_STAT_COL.get(str(stat or "").strip().lower())
        if col is None:
            raise ValueError("Estadística inválida (usa: atk, def, hunt, res).")

        with self.storage.transaction() as con:
            pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
            if int(pet["stat_points"]) < pts:
                raise InsufficientFundsError("No tienes suficientes puntos de estadística disponibles.")
            con.execute(
                f"UPDATE pets SET {col} = {col} + ?, stat_points = stat_points - ? WHERE pet_id = ?",
                (pts, pts, int(pet["pet_id"])),
            )
            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(pet["pet_id"]),)).fetchone()
            assert row is not None
            return self._hydrate_pet(dict(row))

    def untrain_pet_stat(
        self,
        user_id: int,
        pet_id: int | None,
        stat: str,
        points: int = 1,
        *,
        tier: str = "free",
        cost_credits: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        pts = int(points)
        if pts <= 0:
            raise ValueError("Debes retirar al menos 1 punto.")
        perks = get_tier_perks(tier)
        fee = (
            max(0, int(cost_credits))
            if cost_credits is not None
            else (perks.untrain_cost_per_point * pts)
        )
        key = str(stat or "").strip().lower()
        col = _PET_STAT_COL.get(key)
        base_attr = _PET_BASE_STAT_ATTR.get(key)
        if col is None or base_attr is None:
            raise ValueError("Estadística inválida (usa: atk, def, hunt, res).")

        ts = int(time.time())
        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
            species = PET_SPECIES[pet["species_id"]]
            base_val = int(getattr(species, base_attr))
            removable = int(pet[col]) - base_val
            if pts > removable:
                raise RpgError(
                    f"No puedes reducir {key.upper()} por debajo de su base ({base_val}).",
                    code="below_base_stat",
                )
            if int(user["credits"]) < fee:
                raise InsufficientFundsError(f"Necesitas {fee} créditos globales para reentrenar.")
            if fee > 0:
                con.execute(
                    "UPDATE global_users SET credits = credits - ?, updated_at = ? WHERE user_id = ?",
                    (fee, ts, uid),
                )
            con.execute(
                f"UPDATE pets SET {col} = {col} - ?, stat_points = stat_points + ? WHERE pet_id = ?",
                (pts, pts, int(pet["pet_id"])),
            )
            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(pet["pet_id"]),)).fetchone()
            assert row is not None
            return self._hydrate_pet(dict(row), now=ts)

    def set_pet_visual(
        self,
        user_id: int,
        pet_id: int | None = None,
        *,
        tier: str = "free",
        variant: Any = _SENTINEL,
        custom_avatar_path: Any = _SENTINEL,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Configures cosmetic pet visual variant (`normal`/`monocroma`/`invertida`/`shiny`) or custom avatar.

        Strictly cosmetic (`[PREMIUM]+` for non-normal or custom avatar); NEVER modifies ATK/DEF/CAZA/RES!
        """
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
            new_variant = str(pet.get("visual_variant", "normal") or "normal")
            new_avatar = str(pet.get("custom_avatar_path", "") or "")

            if variant is not _SENTINEL and variant is not None:
                v = str(variant).strip().lower() or "normal"
                if v not in PET_VISUAL_VARIANTS:
                    raise ValueError(
                        f"Variante visual inválida: {variant!r}. Usa: {', '.join(PET_VISUAL_VARIANTS)}."
                    )
                if v != "normal" and not perks.allow_custom_bg_and_pet_variant:
                    raise RpgError(
                        "Las variantes visuales de mascota requieren rango [PREMIUM] o superior.",
                        code="tier_required",
                    )
                new_variant = v

            if custom_avatar_path is not _SENTINEL:
                clean_path = str(custom_avatar_path or "").strip()
                if clean_path:
                    if not perks.allow_custom_bg_and_pet_variant:
                        raise RpgError(
                            "El avatar personalizado de mascota requiere rango [PREMIUM] o superior.",
                            code="tier_required",
                        )
                    if len(clean_path) > 512 or any(ord(c) < 32 for c in clean_path):
                        raise ValueError("Ruta de avatar personalizado inválida.")
                new_avatar = clean_path

            con.execute(
                "UPDATE pets SET visual_variant = ?, custom_avatar_path = ? WHERE pet_id = ?",
                (new_variant, new_avatar, int(pet["pet_id"])),
            )
            row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(pet["pet_id"]),)).fetchone()
            assert row is not None
            return self._hydrate_pet(dict(row), now=ts)

    def get_pet_exploration(self, user_id: int) -> dict[str, Any] | None:
        uid = int(user_id)
        with self.storage._lock:
            row = self.storage.conn.execute(
                """
                SELECT * FROM pet_explorations
                WHERE user_id = ? AND claimed = 0
                ORDER BY ends_at ASC, exploration_id ASC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            if row is None:
                row = self.storage.conn.execute(
                    """
                    SELECT * FROM pet_explorations
                    WHERE user_id = ?
                    ORDER BY exploration_id DESC
                    LIMIT 1
                    """,
                    (uid,),
                ).fetchone()
            if row is None:
                return None
            zdef = EXPLORE_ZONES.get(str(row["zone_id"]))
            return {**dict(row), "zone_name": zdef.name if zdef else str(row["zone_id"])}

    def list_active_explorations(self, user_id: int) -> list[dict[str, Any]]:
        """Returns all active/unclaimed explorations for `user_id` ordered by soonest `ends_at`."""
        uid = int(user_id)
        with self.storage._lock:
            rows = self.storage.conn.execute(
                """
                SELECT * FROM pet_explorations
                WHERE user_id = ? AND claimed = 0
                ORDER BY ends_at ASC, exploration_id ASC
                """,
                (uid,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            zdef = EXPLORE_ZONES.get(str(r["zone_id"]))
            out.append({**dict(r), "zone_name": zdef.name if zdef else str(r["zone_id"])})
        return out

    def start_pet_exploration(
        self,
        user_id: int,
        zone_id: str,
        pet_id: int | None = None,
        *,
        tier: str = "free",
        notify_channel_id: int = 0,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        z_key = str(zone_id or "").strip().lower()
        zone = EXPLORE_ZONES.get(z_key)
        if zone is None:
            raise NotFoundError(f"Zona de exploración desconocida: {zone_id!r}")
        norm_tier = normalize_rpg_tier(tier)
        perks = get_tier_perks(norm_tier)
        if zone.min_tier is not None and not tier_meets_minimum(norm_tier, zone.min_tier):
            raise RpgError(
                f"La zona {zone.name} requiere rango [{zone.min_tier.upper()}] o superior.",
                code="tier_required",
            )

        ts = int(now if now is not None else time.time())
        ch_id = max(0, int(notify_channel_id or 0))

        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            cd_rem = self.storage.get_cooldown_remaining("global", uid, "pet_explore", now=ts)
            if cd_rem > 0:
                raise CooldownActiveError(cd_rem)
            active = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT * FROM pet_explorations
                    WHERE user_id = ? AND claimed = 0
                    ORDER BY ends_at ASC, exploration_id ASC
                    """,
                    (uid,),
                ).fetchall()
            ]
            if len(active) >= perks.max_concurrent_explorations:
                if any(int(e["ends_at"]) <= ts for e in active):
                    raise LimitReachedError(
                        "Tienes una exploración terminada sin reclamar. Reclámala primero."
                    )
                raise LimitReachedError(
                    f"Has alcanzado el límite de {perks.max_concurrent_explorations} exploración(es) simultánea(s)."
                )

            pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
            pid = int(pet["pet_id"])
            if any(int(e["pet_id"]) == pid for e in active):
                raise RpgError(
                    "Esta mascota ya se encuentra en una expedición activa o pendiente de reclamar.",
                    code="pet_already_exploring",
                )
            if int(pet["level"]) < zone.min_level:
                raise RpgError(
                    f"Tu mascota necesita nivel {zone.min_level} para explorar {zone.name}.",
                    code="level_too_low",
                )

            reduction = perks.explore_time_reduction_pct
            effective_dur = max(60, int(round(zone.duration_seconds * (100 - reduction) / 100)))
            ends_at = ts + effective_dur
            cur = con.execute(
                """
                INSERT INTO pet_explorations (
                    user_id, pet_id, zone_id, started_at, ends_at, claimed, notify_channel_id, notified
                )
                VALUES (?, ?, ?, ?, ?, 0, ?, 0)
                """,
                (uid, pid, z_key, ts, ends_at, ch_id),
            )
            exp_id = int(cur.lastrowid)
            row = con.execute(
                "SELECT * FROM pet_explorations WHERE exploration_id = ?",
                (exp_id,),
            ).fetchone()
            assert row is not None
            return {
                **dict(row),
                "zone_name": zone.name,
                "effective_duration_seconds": effective_dur,
                "time_reduction_pct": reduction,
            }

    def pop_due_exploration_notifications(
        self,
        *,
        now: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Atomically fetches completed, unnotified pet explorations and marks them notified by `exploration_id`."""
        ts = int(now if now is not None else time.time())
        lim = max(1, min(200, int(limit)))
        with self.storage.transaction() as con:
            rows = con.execute(
                """
                SELECT e.exploration_id, e.user_id, e.pet_id, e.zone_id, e.started_at, e.ends_at,
                       e.notify_channel_id, p.species_id, p.nickname
                FROM pet_explorations e
                LEFT JOIN pets p ON p.pet_id = e.pet_id
                WHERE e.claimed = 0 AND e.notified = 0 AND e.ends_at <= ?
                ORDER BY e.ends_at ASC, e.exploration_id ASC
                LIMIT ?
                """,
                (ts, lim),
            ).fetchall()
            due: list[dict[str, Any]] = []
            for r in rows:
                exp_id = int(r["exploration_id"])
                uid = int(r["user_id"])
                con.execute(
                    "UPDATE pet_explorations SET notified = 1 WHERE exploration_id = ?",
                    (exp_id,),
                )
                zdef = EXPLORE_ZONES.get(str(r["zone_id"]))
                sp = get_species(str(r["species_id"] or "")) if r["species_id"] else None
                pet_name = str(r["nickname"] or "").strip() or (sp.name if sp else "tu mascota")
                due.append(
                    {
                        "exploration_id": exp_id,
                        "user_id": uid,
                        "pet_id": int(r["pet_id"]),
                        "zone_id": str(r["zone_id"]),
                        "zone_name": zdef.name if zdef else str(r["zone_id"]),
                        "pet_name": pet_name,
                        "started_at": int(r["started_at"]),
                        "ends_at": int(r["ends_at"]),
                        "notify_channel_id": int(r["notify_channel_id"] or 0),
                    }
                )
            return due

    def claim_pet_exploration(
        self,
        user_id: int,
        exploration_id: int | None = None,
        *,
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        r = rng or random.Random()

        with self.storage.transaction() as con:
            if exploration_id is not None:
                exp = con.execute(
                    "SELECT * FROM pet_explorations WHERE exploration_id = ? AND user_id = ?",
                    (int(exploration_id), uid),
                ).fetchone()
                if exp is None or int(exp["claimed"]):
                    raise NotFoundError("No tienes esa exploración pendiente por reclamar.")
            else:
                exp = con.execute(
                    """
                    SELECT * FROM pet_explorations
                    WHERE user_id = ? AND claimed = 0
                    ORDER BY ends_at ASC, exploration_id ASC
                    LIMIT 1
                    """,
                    (uid,),
                ).fetchone()
                if exp is None:
                    raise NotFoundError("No tienes ninguna exploración pendiente por reclamar.")

            exp_id = int(exp["exploration_id"])
            rem = int(exp["ends_at"]) - ts
            if rem > 0:
                raise CooldownActiveError(rem, f"La exploración terminará en {rem}s.")

            zone = EXPLORE_ZONES.get(str(exp["zone_id"]))
            if zone is None:
                raise NotFoundError(f"Zona de exploración desconocida: {exp['zone_id']!r}")
            pet_row = con.execute(
                "SELECT * FROM pets WHERE pet_id = ?",
                (int(exp["pet_id"]),),
            ).fetchone()
            if pet_row is None:
                raise NotFoundError("Mascota de exploración no encontrada.")
            pet = dict(pet_row)

            # HUNT boosts rewards & egg/crate drop chance; RES reduces care fatigue
            hunt_bonus = 1.0 + min(0.60, int(pet["stat_hunt"]) * 0.015)
            res_reduction = max(0.45, 1.0 - min(0.55, int(pet["stat_res"]) * 0.012))

            credits_reward = int(round(r.randint(zone.credits_min, zone.credits_max) * hunt_bonus))
            shards_reward = r.randint(zone.shards_min, zone.shards_max)
            if shards_reward > 0 and r.random() < min(0.35, int(pet["stat_hunt"]) * 0.01):
                shards_reward += 1
            pet_xp_reward = r.randint(zone.pet_xp_min, zone.pet_xp_max)
            user_xp_reward = zone.user_xp_reward

            egg_chance = min(0.65, zone.egg_drop_chance * hunt_bonus)
            dropped_egg: str | None = None
            if zone.egg_pool and r.random() < egg_chance:
                egg_types = [e[0] for e in zone.egg_pool]
                egg_weights = [e[1] for e in zone.egg_pool]
                dropped_egg = r.choices(egg_types, weights=egg_weights, k=1)[0]
                self.storage.add_global_item(uid, f"egg_{dropped_egg}", 1)

            dropped_crate: str | None = None
            if zone.crate_drop_chance > 0 and zone.crate_pool:
                crate_chance = min(0.75, zone.crate_drop_chance * hunt_bonus)
                if r.random() < crate_chance:
                    crate_ids = [c[0] for c in zone.crate_pool]
                    crate_weights = [c[1] for c in zone.crate_pool]
                    dropped_crate = r.choices(crate_ids, weights=crate_weights, k=1)[0]
                    self.storage.add_global_item(uid, dropped_crate, 1)

            dropped_cosmetic: str | None = None
            cosmetic_refund_shards = 0
            if zone.cosmetic_drop_chance > 0 and zone.cosmetic_pool:
                cosm_chance = min(0.35, zone.cosmetic_drop_chance * hunt_bonus)
                if r.random() < cosm_chance:
                    rolled_cosm = r.choice(zone.cosmetic_pool)
                    if self.storage.has_global_item(uid, rolled_cosm, 1):
                        cosmetic_refund_shards = 12
                        shards_reward += cosmetic_refund_shards
                    else:
                        dropped_cosmetic = rolled_cosm
                        self.storage.add_global_item(uid, rolled_cosm, 1)

            # Apply decayed care minus reduced fatigue
            aff, hun, hyg = compute_decayed_care(
                int(pet["affection"]),
                int(pet["hunger"]),
                int(pet["hygiene"]),
                max(0, ts - int(pet["last_care_at"])),
            )
            hun_loss = max(2, int(round(zone.care_cost_hunger * res_reduction)))
            hyg_loss = max(2, int(round(zone.care_cost_hygiene * res_reduction)))
            con.execute(
                """
                UPDATE pets SET affection = ?, hunger = ?, hygiene = ?, last_care_at = ?
                WHERE pet_id = ?
                """,
                (aff, max(0, hun - hun_loss), max(0, hyg - hyg_loss), ts, int(pet["pet_id"])),
            )
            new_pet_lv, _, pet_levels_gained = self._add_pet_xp_in_tx(con, pet, pet_xp_reward)

            # Credit global user (adds to global XP, never pure chat_activity_xp)
            u = con.execute("SELECT xp FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            new_u_xp = int(u["xp"]) + user_xp_reward
            new_u_lv = level_from_xp(new_u_xp)
            con.execute(
                """
                UPDATE global_users
                SET credits = credits + ?, shards = shards + ?, xp = ?, level = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (credits_reward, shards_reward, new_u_xp, new_u_lv, ts, uid),
            )
            with self._ram_lock:
                self._cached_global_xp[uid] = new_u_xp + self._pending_global_xp.get(uid, (0, 0))[0]

            con.execute("UPDATE pet_explorations SET claimed = 1 WHERE exploration_id = ?", (exp_id,))
            self.storage.set_cooldown("global", uid, "pet_explore", PET_EXPLORE_COOLDOWN_SECONDS, now=ts)
            self._advance_quest_in_tx(con, uid, "pet_explore", 1, utc_date_str(ts), ts)

        return {
            "exploration_id": exp_id,
            "user_id": uid,
            "pet_id": int(pet["pet_id"]),
            "zone_id": zone.zone_id,
            "zone_name": zone.name,
            "credits_reward": credits_reward,
            "shards_reward": shards_reward,
            "pet_xp_reward": pet_xp_reward,
            "pet_new_level": new_pet_lv,
            "pet_levels_gained": pet_levels_gained,
            "user_xp_reward": user_xp_reward,
            "dropped_egg": dropped_egg,
            "dropped_crate": dropped_crate,
            "dropped_cosmetic": dropped_cosmetic,
            "cosmetic_refund_shards": cosmetic_refund_shards,
            "hunger_cost": hun_loss,
            "hygiene_cost": hyg_loss,
        }

    def battle_pets(
        self,
        user_a_id: int,
        user_b_id: int,
        *,
        ranked: bool = True,
        pet_a_id: int | None = None,
        pet_b_id: int | None = None,
        seed: int | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Runs a deterministic Pet PvP battle (ranked ELO or friendly duel) with ZERO P2W."""
        ua, ub = int(user_a_id), int(user_b_id)
        if ua == ub:
            raise RpgError("No puedes luchar contra tu propia mascota.", code="invalid_target")
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)

        with self.storage.transaction() as con:
            user_a = self.storage.ensure_global_user(ua, now=ts)
            user_b = self.storage.ensure_global_user(ub, now=ts)

            if ranked:
                rem = self.storage.get_cooldown_remaining("global", ua, "pvp_ranked", now=ts)
                if rem > 0:
                    raise CooldownActiveError(rem)

            raw_a = self._resolve_user_pet_in_tx(con, ua, pet_a_id)
            raw_b = self._resolve_user_pet_in_tx(con, ub, pet_b_id)
            pet_a = self._hydrate_pet(raw_a, now=ts)
            pet_b = self._hydrate_pet(raw_b, now=ts)

            result = simulate_pet_battle(pet_a, pet_b, seed=seed)
            a_won = result.winner == "a"
            winner_uid = ua if a_won else ub
            loser_uid = ub if a_won else ua

            delta_a, delta_b = 0, 0
            winner_credits = 0
            if ranked:
                delta_a, delta_b = compute_elo_delta(int(user_a["pvp_elo"]), int(user_b["pvp_elo"]), a_won)
                new_elo_a = max(100, int(user_a["pvp_elo"]) + delta_a)
                new_elo_b = max(100, int(user_b["pvp_elo"]) + delta_b)
                winner_credits = 95
                con.execute(
                    """
                    UPDATE global_users
                    SET pvp_elo = ?, pvp_wins = pvp_wins + ?, pvp_losses = pvp_losses + ?,
                        credits = credits + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (new_elo_a, 1 if a_won else 0, 0 if a_won else 1, winner_credits if a_won else 0, ts, ua),
                )
                con.execute(
                    """
                    UPDATE global_users
                    SET pvp_elo = ?, pvp_wins = pvp_wins + ?, pvp_losses = pvp_losses + ?,
                        credits = credits + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (new_elo_b, 0 if a_won else 1, 1 if a_won else 0, 0 if a_won else winner_credits, ts, ub),
                )
                self.storage.set_cooldown("global", ua, "pvp_ranked", PVP_RANKED_COOLDOWN_SECONDS, now=ts)
            else:
                new_elo_a = int(user_a["pvp_elo"])
                new_elo_b = int(user_b["pvp_elo"])

            # Pet battle XP (winner +35, loser +15 for ranked; +15 / +10 for friendly)
            win_xp = 35 if ranked else 15
            lose_xp = 15 if ranked else 10
            self._add_pet_xp_in_tx(con, raw_a, win_xp if a_won else lose_xp)
            self._add_pet_xp_in_tx(con, raw_b, lose_xp if a_won else win_xp)

            self._advance_quest_in_tx(con, ua, "pet_battle", 1, today, ts)
            self._advance_quest_in_tx(con, ub, "pet_battle", 1, today, ts)

        return {
            "ranked": ranked,
            "winner_user_id": winner_uid,
            "loser_user_id": loser_uid,
            "pet_a": pet_a,
            "pet_b": pet_b,
            "battle": result,
            "elo_delta_a": delta_a,
            "elo_delta_b": delta_b,
            "elo_a_after": new_elo_a,
            "elo_b_after": new_elo_b,
            "winner_credits": winner_credits,
        }

    # ------------------------------------------------------------------
    # Fishing System + 24 Unique Rare Fish Showcase Dex
    # ------------------------------------------------------------------

    def fish_cast(
        self,
        user_id: int,
        *,
        zone_id: str | None = None,
        tier: str = "free",
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        explicit_zone = zone_id is not None
        z_key = str(zone_id or "coastal_pier").strip().lower()
        zone = FISH_ZONES.get(z_key)
        if zone is None:
            raise NotFoundError(f"Zona de pesca desconocida: {zone_id!r}")
        norm_tier = normalize_rpg_tier(tier)
        if zone.min_tier is not None and not tier_meets_minimum(norm_tier, zone.min_tier):
            raise RpgError(
                f"La zona {zone.name} requiere rango [{zone.min_tier.upper()}] o superior.",
                code="tier_required",
            )
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        r = rng or random.Random()

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            user_lv = level_from_xp(int(user["xp"]))
            if user_lv < zone.min_level:
                raise RpgError(
                    f"Necesitas nivel global {zone.min_level} para pescar en {zone.name}.",
                    code="level_too_low",
                )
            rem = self.storage.get_cooldown_remaining("global", uid, "fish_cast", now=ts)
            if rem > 0:
                raise CooldownActiveError(rem)

            # Backward-compatible cost handling:
            # When `zone_id` is explicitly selected (e.g. `/play fish zona:...`), enforce and deduct `zone.cost_credits`.
            # Legacy `fish_cast(uid)` callers (where `pet_play_commands._execute_fish_cast` already charged 15 CR
            # or legacy unit tests run with 0 CR) are never double-charged!
            cost = zone.cost_credits if explicit_zone else 0
            if cost > 0 and int(user["credits"]) < cost:
                raise InsufficientFundsError(
                    f"Necesitas {cost} créditos globales para pescar en {zone.name}."
                )

            fish, weight_g = roll_fish_catch(rng=r, zone_id=zone.zone_id)
            con.execute(
                """
                INSERT INTO fish_inventory (user_id, fish_id, qty, first_caught_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, fish_id) DO UPDATE SET qty = qty + 1
                """,
                (uid, fish.fish_id, ts),
            )

            is_new_rare = False
            is_new_record = False
            if fish.is_rare_dex:
                existing = con.execute(
                    "SELECT best_weight_g FROM fish_rare_dex WHERE user_id = ? AND fish_id = ?",
                    (uid, fish.fish_id),
                ).fetchone()
                if existing is None:
                    is_new_rare = True
                    is_new_record = True
                    con.execute(
                        """
                        INSERT INTO fish_rare_dex (user_id, fish_id, caught_at, best_weight_g)
                        VALUES (?, ?, ?, ?)
                        """,
                        (uid, fish.fish_id, ts, weight_g),
                    )
                elif weight_g > int(existing["best_weight_g"]):
                    is_new_record = True
                    con.execute(
                        """
                        UPDATE fish_rare_dex SET best_weight_g = ?
                        WHERE user_id = ? AND fish_id = ?
                        """,
                        (weight_g, uid, fish.fish_id),
                    )

            bonus_shards = 0
            if (
                zone.bonus_shards_chance > 0
                and zone.bonus_shards_max > 0
                and r.random() < zone.bonus_shards_chance
            ):
                bonus_shards = r.randint(1, zone.bonus_shards_max)

            dropped_crate: str | None = None
            if (
                zone.crate_drop_chance > 0
                and zone.crate_id
                and r.random() < zone.crate_drop_chance
            ):
                dropped_crate = zone.crate_id
                self.storage.add_global_item(uid, dropped_crate, 1)

            if cost > 0 or bonus_shards > 0:
                con.execute(
                    """
                    UPDATE global_users
                    SET credits = credits - ?, shards = shards + ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (cost, bonus_shards, ts, uid),
                )

            self.storage.set_cooldown("global", uid, "fish_cast", FISH_CAST_COOLDOWN_SECONDS, now=ts)
            self._advance_quest_in_tx(con, uid, "fish_cast", 1, today, ts)

            rare_count = int(
                con.execute(
                    "SELECT COUNT(*) FROM fish_rare_dex WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
            u_after = con.execute(
                "SELECT credits, shards FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            assert u_after is not None

        return {
            "user_id": uid,
            "zone_id": zone.zone_id,
            "zone_name": zone.name,
            "cost_credits": cost,
            "fish": fish,
            "fish_id": fish.fish_id,
            "weight_g": weight_g,
            "credit_value": fish.credit_value,
            "is_rare_dex": fish.is_rare_dex,
            "is_new_rare": is_new_rare,
            "is_new_record": is_new_record,
            "bonus_shards": bonus_shards,
            "dropped_crate": dropped_crate,
            "rare_unlocked_count": rare_count,
            "rare_total": len(RARE_FISH_IDS),
            "credits_after": int(u_after["credits"]),
            "shards_after": int(u_after["shards"]),
        }

    def fish_sell_all(self, user_id: int, *, fish_id: str | None = None) -> dict[str, Any]:
        """Batch sells fish from `fish_inventory` for global credits (never wipes `fish_rare_dex`)."""
        uid = int(user_id)
        ts = int(time.time())
        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            if fish_id is not None:
                rows = con.execute(
                    "SELECT fish_id, qty FROM fish_inventory WHERE user_id = ? AND fish_id = ? AND qty > 0",
                    (uid, str(fish_id)),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT fish_id, qty FROM fish_inventory WHERE user_id = ? AND qty > 0",
                    (uid,),
                ).fetchall()

            if not rows:
                raise NotFoundError("No tienes peces para vender.")

            sold_count = 0
            total_credits = 0
            for r in rows:
                fid = str(r["fish_id"])
                qty = int(r["qty"])
                fdef = FISH_CATALOG.get(fid)
                val = fdef.credit_value if fdef else 20
                sold_count += qty
                total_credits += qty * val

            if fish_id is not None:
                con.execute(
                    "DELETE FROM fish_inventory WHERE user_id = ? AND fish_id = ?",
                    (uid, str(fish_id)),
                )
            else:
                con.execute("DELETE FROM fish_inventory WHERE user_id = ?", (uid,))

            con.execute(
                "UPDATE global_users SET credits = credits + ?, updated_at = ? WHERE user_id = ?",
                (total_credits, ts, uid),
            )
            u = con.execute("SELECT credits FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert u is not None

        return {
            "user_id": uid,
            "sold_count": sold_count,
            "credits_earned": total_credits,
            "credits_after": int(u["credits"]),
        }

    def get_fish_collection(self, user_id: int) -> dict[str, Any]:
        uid = int(user_id)
        with self.storage._lock:
            inv_rows = self.storage.conn.execute(
                "SELECT fish_id, qty, first_caught_at FROM fish_inventory WHERE user_id = ? AND qty > 0",
                (uid,),
            ).fetchall()
            dex_rows = self.storage.conn.execute(
                "SELECT fish_id, caught_at, best_weight_g FROM fish_rare_dex WHERE user_id = ?",
                (uid,),
            ).fetchall()

        dex_map = {str(r["fish_id"]): dict(r) for r in dex_rows}
        rare_slots: list[dict[str, Any]] = []
        for fid in RARE_FISH_IDS:
            fdef = FISH_CATALOG[fid]
            entry = dex_map.get(fid)
            rare_slots.append(
                {
                    "fish_id": fid,
                    "name": fdef.name,
                    "emoji": fdef.emoji,
                    "rarity": fdef.rarity,
                    "credit_value": fdef.credit_value,
                    "flavor_text": fdef.flavor_text,
                    "unlocked": entry is not None,
                    "caught_at": int(entry["caught_at"]) if entry else None,
                    "best_weight_g": int(entry["best_weight_g"]) if entry else 0,
                }
            )

        inventory = []
        for r in inv_rows:
            fid = str(r["fish_id"])
            fdef = FISH_CATALOG.get(fid)
            inventory.append(
                {
                    "fish_id": fid,
                    "name": fdef.name if fdef else fid,
                    "emoji": fdef.emoji if fdef else "🐟",
                    "rarity": fdef.rarity if fdef else "common",
                    "qty": int(r["qty"]),
                    "unit_value": fdef.credit_value if fdef else 20,
                    "first_caught_at": int(r["first_caught_at"]),
                }
            )

        return {
            "user_id": uid,
            "inventory": inventory,
            "rare_dex": rare_slots,
            "unlocked_count": len(dex_map),
            "total_rare": len(RARE_FISH_IDS),
        }

    # ------------------------------------------------------------------
    # Mining System + 24 Unique Rare Minerals Showcase Dex
    # ------------------------------------------------------------------

    def mine_dig(
        self,
        user_id: int,
        *,
        zone_id: str = "surface_quarry",
        tier: str = "free",
        now: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        z_key = str(zone_id or "surface_quarry").strip().lower()
        zone = MINE_ZONES.get(z_key)
        if zone is None:
            raise NotFoundError(f"Zona de minería desconocida: {zone_id!r}")
        norm_tier = normalize_rpg_tier(tier)
        if zone.min_tier is not None and not tier_meets_minimum(norm_tier, zone.min_tier):
            raise RpgError(
                f"La zona {zone.name} requiere rango [{zone.min_tier.upper()}] o superior.",
                code="tier_required",
            )
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)
        r = rng or random.Random()
        cost = zone.cost_credits

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            user_lv = level_from_xp(int(user["xp"]))
            if user_lv < zone.min_level:
                raise RpgError(
                    f"Necesitas nivel global {zone.min_level} para minar en {zone.name}.",
                    code="level_too_low",
                )
            rem = self.storage.get_cooldown_remaining("global", uid, "mine_dig", now=ts)
            if rem > 0:
                raise CooldownActiveError(rem)
            if int(user["credits"]) < cost:
                raise InsufficientFundsError(
                    f"Necesitas {cost} créditos globales para minar en {zone.name}."
                )

            ore, weight_g = roll_mine_drop(zone_id=zone.zone_id, rng=r)
            con.execute(
                """
                INSERT INTO mine_inventory (user_id, ore_id, qty, first_mined_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, ore_id) DO UPDATE SET qty = qty + 1
                """,
                (uid, ore.ore_id, ts),
            )

            is_new_rare = False
            is_new_record = False
            if ore.is_rare_dex:
                existing = con.execute(
                    "SELECT best_weight_g FROM mine_rare_dex WHERE user_id = ? AND ore_id = ?",
                    (uid, ore.ore_id),
                ).fetchone()
                if existing is None:
                    is_new_rare = True
                    is_new_record = True
                    con.execute(
                        """
                        INSERT INTO mine_rare_dex (user_id, ore_id, mined_at, best_weight_g)
                        VALUES (?, ?, ?, ?)
                        """,
                        (uid, ore.ore_id, ts, weight_g),
                    )
                elif weight_g > int(existing["best_weight_g"]):
                    is_new_record = True
                    con.execute(
                        """
                        UPDATE mine_rare_dex SET best_weight_g = ?
                        WHERE user_id = ? AND ore_id = ?
                        """,
                        (weight_g, uid, ore.ore_id),
                    )

            bonus_shards = 0
            if (
                zone.bonus_shards_chance > 0
                and zone.bonus_shards_max > 0
                and r.random() < zone.bonus_shards_chance
            ):
                bonus_shards = r.randint(1, zone.bonus_shards_max)

            dropped_crate: str | None = None
            if (
                zone.crate_drop_chance > 0
                and zone.crate_id
                and r.random() < zone.crate_drop_chance
            ):
                dropped_crate = zone.crate_id
                self.storage.add_global_item(uid, dropped_crate, 1)

            con.execute(
                """
                UPDATE global_users
                SET credits = credits - ?, shards = shards + ?, updated_at = ?
                WHERE user_id = ?
                """,
                (cost, bonus_shards, ts, uid),
            )

            self.storage.set_cooldown("global", uid, "mine_dig", MINE_DIG_COOLDOWN_SECONDS, now=ts)
            self._advance_quest_in_tx(con, uid, "minigame_play", 1, today, ts)

            rare_count = int(
                con.execute(
                    "SELECT COUNT(*) FROM mine_rare_dex WHERE user_id = ?",
                    (uid,),
                ).fetchone()[0]
            )
            u_after = con.execute(
                "SELECT credits, shards FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            assert u_after is not None

        return {
            "user_id": uid,
            "zone_id": zone.zone_id,
            "zone_name": zone.name,
            "cost_credits": cost,
            "ore": ore,
            "ore_id": ore.ore_id,
            "weight_g": weight_g,
            "credit_value": ore.credit_value,
            "is_rare_dex": ore.is_rare_dex,
            "is_new_rare": is_new_rare,
            "is_new_record": is_new_record,
            "bonus_shards": bonus_shards,
            "dropped_crate": dropped_crate,
            "rare_unlocked_count": rare_count,
            "rare_total": len(RARE_ORE_IDS),
            "credits_after": int(u_after["credits"]),
            "shards_after": int(u_after["shards"]),
        }

    def mine_sell_all(
        self,
        user_id: int,
        *,
        ore_id: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Batch sells minerals from `mine_inventory` for global credits (never wipes `mine_rare_dex`)."""
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            if ore_id is not None:
                rows = con.execute(
                    "SELECT ore_id, qty FROM mine_inventory WHERE user_id = ? AND ore_id = ? AND qty > 0",
                    (uid, str(ore_id)),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT ore_id, qty FROM mine_inventory WHERE user_id = ? AND qty > 0",
                    (uid,),
                ).fetchall()

            if not rows:
                raise NotFoundError("No tienes minerales para vender.")

            sold_count = 0
            total_credits = 0
            for r in rows:
                oid = str(r["ore_id"])
                qty = int(r["qty"])
                odef = ORE_CATALOG.get(oid)
                val = odef.credit_value if odef else 20
                sold_count += qty
                total_credits += qty * val

            if ore_id is not None:
                con.execute(
                    "DELETE FROM mine_inventory WHERE user_id = ? AND ore_id = ?",
                    (uid, str(ore_id)),
                )
            else:
                con.execute("DELETE FROM mine_inventory WHERE user_id = ?", (uid,))

            con.execute(
                "UPDATE global_users SET credits = credits + ?, updated_at = ? WHERE user_id = ?",
                (total_credits, ts, uid),
            )
            u = con.execute("SELECT credits FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert u is not None

        return {
            "user_id": uid,
            "sold_count": sold_count,
            "credits_earned": total_credits,
            "credits_after": int(u["credits"]),
        }

    def get_mine_collection(self, user_id: int) -> dict[str, Any]:
        uid = int(user_id)
        with self.storage._lock:
            inv_rows = self.storage.conn.execute(
                "SELECT ore_id, qty, first_mined_at FROM mine_inventory WHERE user_id = ? AND qty > 0",
                (uid,),
            ).fetchall()
            dex_rows = self.storage.conn.execute(
                "SELECT ore_id, mined_at, best_weight_g FROM mine_rare_dex WHERE user_id = ?",
                (uid,),
            ).fetchall()

        dex_map = {str(r["ore_id"]): dict(r) for r in dex_rows}
        rare_slots: list[dict[str, Any]] = []
        for oid in RARE_ORE_IDS:
            odef = ORE_CATALOG[oid]
            entry = dex_map.get(oid)
            rare_slots.append(
                {
                    "ore_id": oid,
                    "name": odef.name,
                    "emoji": odef.emoji,
                    "rarity": odef.rarity,
                    "credit_value": odef.credit_value,
                    "flavor_text": odef.flavor_text,
                    "unlocked": entry is not None,
                    "mined_at": int(entry["mined_at"]) if entry else None,
                    "best_weight_g": int(entry["best_weight_g"]) if entry else 0,
                }
            )

        inventory = []
        for r in inv_rows:
            oid = str(r["ore_id"])
            odef = ORE_CATALOG.get(oid)
            inventory.append(
                {
                    "ore_id": oid,
                    "name": odef.name if odef else oid,
                    "emoji": odef.emoji if odef else "🪨",
                    "rarity": odef.rarity if odef else "common",
                    "qty": int(r["qty"]),
                    "unit_value": odef.credit_value if odef else 20,
                    "first_mined_at": int(r["first_mined_at"]),
                }
            )

        return {
            "user_id": uid,
            "inventory": inventory,
            "rare_dex": rare_slots,
            "unlocked_count": len(dex_map),
            "total_rare": len(RARE_ORE_IDS),
        }

    # ------------------------------------------------------------------
    # Casino Atomic Bet / Payout Helpers (Local Sandbox OR Global Daily Cap)
    # ------------------------------------------------------------------

    def get_global_casino_daily(self, user_id: int, *, now: int | None = None) -> dict[str, Any]:
        uid = int(user_id)
        today = utc_date_str(now)
        with self.storage._lock:
            row = self.storage.conn.execute(
                "SELECT * FROM global_casino_daily WHERE user_id = ? AND utc_date = ?",
                (uid, today),
            ).fetchone()
        wagered = int(row["wagered"]) if row else 0
        net_won = int(row["net_won"]) if row else 0
        return {
            "user_id": uid,
            "utc_date": today,
            "wagered": wagered,
            "net_won": net_won,
            "daily_cap": self.global_casino_daily_cap,
            "remaining_cap": max(0, self.global_casino_daily_cap - wagered),
        }

    def casino_place_bet(
        self,
        user_id: int,
        amount: int,
        *,
        guild_id: int | None = None,
        game_name: str = "casino",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Atomically reserves a bet in local cash (if enabled) or capped global credits."""
        uid = int(user_id)
        bet = int(amount)
        if bet <= 0:
            raise ValueError("La apuesta debe ser mayor que 0.")
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)

        with self.storage.transaction() as con:
            use_local = False
            gid = int(guild_id) if guild_id is not None and int(guild_id) > 0 else None
            if gid is not None:
                settings = self.storage.ensure_guild_settings(gid)
                use_local = bool(int(settings["enabled"]))

            if use_local and gid is not None:
                guser = self.storage.ensure_guild_user(gid, uid)
                if int(guser["cash"]) < bet:
                    raise InsufficientFundsError("No tienes suficiente efectivo local para apostar.")
                new_bal = int(guser["cash"]) - bet
                con.execute(
                    "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, gid, uid),
                )
                self._advance_quest_in_tx(con, uid, "minigame_play", 1, today, ts)
                return {
                    "scope": "local",
                    "guild_id": gid,
                    "user_id": uid,
                    "game": game_name,
                    "bet": bet,
                    "balance_after": new_bal,
                    "currency_symbol": settings["currency_symbol"],
                }

            # Global fallback with strict daily wager cap
            user = self.storage.ensure_global_user(uid, now=ts)
            cap_row = con.execute(
                "SELECT wagered, net_won FROM global_casino_daily WHERE user_id = ? AND utc_date = ?",
                (uid, today),
            ).fetchone()
            cur_wagered = int(cap_row["wagered"]) if cap_row else 0
            if cur_wagered + bet > self.global_casino_daily_cap:
                rem_cap = max(0, self.global_casino_daily_cap - cur_wagered)
                raise LimitReachedError(
                    f"Límite diario de apuestas globales alcanzado (te quedan {rem_cap} créditos hoy)."
                )
            if int(user["credits"]) < bet:
                raise InsufficientFundsError("No tienes suficientes créditos globales para apostar.")

            new_bal = int(user["credits"]) - bet
            con.execute(
                "UPDATE global_users SET credits = ?, updated_at = ? WHERE user_id = ?",
                (new_bal, ts, uid),
            )
            con.execute(
                """
                INSERT INTO global_casino_daily (user_id, utc_date, wagered, net_won)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, utc_date) DO UPDATE SET
                    wagered = wagered + excluded.wagered,
                    net_won = net_won + excluded.net_won
                """,
                (uid, today, bet, -bet),
            )
            self._advance_quest_in_tx(con, uid, "minigame_play", 1, today, ts)
            return {
                "scope": "global",
                "guild_id": gid,
                "user_id": uid,
                "game": game_name,
                "bet": bet,
                "balance_after": new_bal,
                "remaining_daily_cap": max(0, self.global_casino_daily_cap - (cur_wagered + bet)),
            }

    def casino_payout(
        self,
        user_id: int,
        payout: int,
        *,
        scope: str,
        guild_id: int | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        pay = int(payout)
        if pay < 0:
            raise ValueError("payout no puede ser negativo.")
        ts = int(now if now is not None else time.time())
        today = utc_date_str(ts)

        with self.storage.transaction() as con:
            if scope == "local":
                if guild_id is None:
                    raise ValueError("guild_id requerido para payout local.")
                gid = int(guild_id)
                guser = self.storage.ensure_guild_user(gid, uid)
                new_bal = int(guser["cash"]) + pay
                con.execute(
                    "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, gid, uid),
                )
                return {
                    "scope": "local",
                    "guild_id": gid,
                    "user_id": uid,
                    "payout": pay,
                    "balance_after": new_bal,
                }

            user = self.storage.ensure_global_user(uid, now=ts)
            new_bal = int(user["credits"]) + pay
            con.execute(
                "UPDATE global_users SET credits = ?, updated_at = ? WHERE user_id = ?",
                (new_bal, ts, uid),
            )
            con.execute(
                """
                INSERT INTO global_casino_daily (user_id, utc_date, wagered, net_won)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(user_id, utc_date) DO UPDATE SET
                    net_won = net_won + excluded.net_won
                """,
                (uid, today, pay),
            )
            return {
                "scope": "global",
                "guild_id": guild_id,
                "user_id": uid,
                "payout": pay,
                "balance_after": new_bal,
            }

    def casino_settle_game(
        self,
        user_id: int,
        bet: int,
        payout: int,
        *,
        guild_id: int | None = None,
        game_name: str = "casino",
        now: int | None = None,
    ) -> dict[str, Any]:
        """Single atomic bet + payout for instant casino games."""
        with self.storage.transaction():
            placed = self.casino_place_bet(
                user_id,
                bet,
                guild_id=guild_id,
                game_name=game_name,
                now=now,
            )
            paid = self.casino_payout(
                user_id,
                payout,
                scope=placed["scope"],
                guild_id=placed["guild_id"],
                now=now,
            )
        return {
            **placed,
            "payout": int(payout),
            "net": int(payout) - int(bet),
            "balance_after": paid["balance_after"],
        }

    # ------------------------------------------------------------------
    # Global Shop & Local Server Shop CRUD
    # ------------------------------------------------------------------

    def buy_global_item(self, user_id: int, item_id: str, qty: int = 1) -> dict[str, Any]:
        uid = int(user_id)
        amount = int(qty)
        if amount <= 0:
            raise ValueError("La cantidad debe ser >= 1.")
        item = GLOBAL_SHOP_ITEMS.get(str(item_id or "").strip())
        if item is None:
            raise NotFoundError(f"Artículo global no encontrado: {item_id!r}")
        if item.equipable and amount > 1:
            raise ValueError("Los cosméticos permanentes solo se compran de uno en uno.")

        ts = int(time.time())
        total_credits = item.price_credits * amount
        total_shards = item.price_shards * amount

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            if item.equipable:
                if item.item_id == "bg_default" or self.storage.has_global_item(uid, item.item_id, 1):
                    raise RpgError("Ya posees este cosmético.", code="already_owned")
            if int(user["credits"]) < total_credits:
                raise InsufficientFundsError(f"Necesitas {total_credits} créditos globales.")
            if int(user["shards"]) < total_shards:
                raise InsufficientFundsError(f"Necesitas {total_shards} fragmentos globales.")

            con.execute(
                """
                UPDATE global_users
                SET credits = credits - ?, shards = shards - ?, updated_at = ?
                WHERE user_id = ?
                """,
                (total_credits, total_shards, ts, uid),
            )
            new_qty = self.storage.add_global_item(uid, item.item_id, amount)
            u_row = con.execute("SELECT credits, shards FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert u_row is not None

        return {
            "user_id": uid,
            "item": item,
            "qty_bought": amount,
            "qty_owned": new_qty,
            "credits_spent": total_credits,
            "shards_spent": total_shards,
            "credits_after": int(u_row["credits"]),
            "shards_after": int(u_row["shards"]),
        }

    def use_global_item(
        self,
        user_id: int,
        item_id: str,
        *,
        pet_id: int | None = None,
        egg_id: int | None = None,
        tier: str = "free",
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        item = GLOBAL_SHOP_ITEMS.get(str(item_id or "").strip())
        if item is None:
            raise NotFoundError(f"Artículo global no encontrado: {item_id!r}")
        if not item.usable:
            raise RpgError("Este artículo no es consumible; usa equipar si es cosmético.", code="not_usable")
        ts = int(now if now is not None else time.time())

        if item.category == "egg":
            egg = self.start_egg_incubation(
                uid,
                str(item.effect["egg_type"]),
                tier=tier,
                consume_inventory=True,
                now=ts,
            )
            return {"used": item.item_id, "kind": "egg", "egg": egg}

        if item.category == "crate":
            crate_res = self.open_mystery_crate(uid, item.item_id, now=ts)
            return {"used": item.item_id, "kind": "crate", "crate": crate_res, **crate_res}

        with self.storage.transaction() as con:
            if not self.storage.has_global_item(uid, item.item_id, 1):
                raise NotFoundError(f"No tienes {item.name} en tu inventario.")

            if item.category == "incubator":
                target_egg_id = egg_id
                if target_egg_id is None:
                    row = con.execute(
                        """
                        SELECT egg_id, hatch_at FROM pet_eggs
                        WHERE user_id = ? AND hatched = 0 AND hatch_at > ?
                        ORDER BY hatch_at ASC LIMIT 1
                        """,
                        (uid, ts),
                    ).fetchone()
                    if row is None:
                        any_active = con.execute(
                            "SELECT egg_id FROM pet_eggs WHERE user_id = ? AND hatched = 0 LIMIT 1",
                            (uid,),
                        ).fetchone()
                        if any_active is not None:
                            raise RpgError(
                                "Tus huevos en incubación ya están listos para eclosionar.",
                                code="egg_already_ready",
                            )
                        raise NotFoundError("No tienes ningún huevo en incubación.")
                    target_egg_id = int(row["egg_id"])
                else:
                    egg_row = con.execute(
                        "SELECT egg_id, hatch_at FROM pet_eggs WHERE egg_id = ? AND user_id = ? AND hatched = 0",
                        (int(target_egg_id), uid),
                    ).fetchone()
                    if egg_row is None:
                        raise NotFoundError("Huevo en incubación no encontrado.")
                    if int(egg_row["hatch_at"]) <= ts:
                        raise RpgError(
                            "Este huevo ya está listo para eclosionar.",
                            code="egg_already_ready",
                        )
                egg = self.speedup_egg(uid, target_egg_id, int(item.effect["speedup_seconds"]), now=ts)
                self.storage.consume_global_item(uid, item.item_id, 1)
                return {"used": item.item_id, "kind": "incubator", "egg": egg}

            if item.category == "pet_care":
                pet = self._resolve_user_pet_in_tx(con, uid, pet_id)
                aff, hun, hyg = compute_decayed_care(
                    int(pet["affection"]),
                    int(pet["hunger"]),
                    int(pet["hygiene"]),
                    max(0, ts - int(pet["last_care_at"])),
                )
                aff = max(0, min(100, aff + int(item.effect.get("affection", 0))))
                hun = max(0, min(100, hun + int(item.effect.get("hunger", 0))))
                hyg = max(0, min(100, hyg + int(item.effect.get("hygiene", 0))))
                con.execute(
                    """
                    UPDATE pets SET affection = ?, hunger = ?, hygiene = ?, last_care_at = ?
                    WHERE pet_id = ?
                    """,
                    (aff, hun, hyg, ts, int(pet["pet_id"])),
                )
                xp_gain = int(item.effect.get("pet_xp", 0))
                if xp_gain > 0:
                    self._add_pet_xp_in_tx(con, pet, xp_gain)
                self.storage.consume_global_item(uid, item.item_id, 1)
                self._advance_quest_in_tx(con, uid, "pet_care", 1, utc_date_str(ts), ts)
                updated = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(pet["pet_id"]),)).fetchone()
                assert updated is not None
                return {
                    "used": item.item_id,
                    "kind": "pet_care",
                    "pet": self._hydrate_pet(dict(updated), now=ts),
                }

        raise RpgError("Efecto de artículo no soportado.")

    def open_mystery_crate(
        self,
        user_id: int,
        crate_id: str,
        *,
        rng: random.Random | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Atomically consumes 1 Mystery Crate and awards deterministic weighted loot.

        Duplicate permanent cosmetics automatically convert into a generous shard refund!
        """
        uid = int(user_id)
        key = str(crate_id or "").strip().lower()
        crate_item = GLOBAL_SHOP_ITEMS.get(key)
        loot_table = MYSTERY_CRATE_LOOT_TABLES.get(key)
        if crate_item is None or crate_item.category != "crate" or key not in MYSTERY_CRATE_IDS or not loot_table:
            raise NotFoundError(f"Caja misteriosa desconocida: {crate_id!r}")

        ts = int(now if now is not None else time.time())
        r = rng or random.Random()

        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            if not self.storage.consume_global_item(uid, key, 1):
                raise NotFoundError(f"No tienes {crate_item.name} en tu inventario.")

            weights = [float(entry["weight"]) for entry in loot_table]
            chosen = r.choices(list(loot_table), weights=weights, k=1)[0]
            reward_kind = str(chosen["kind"])

            c_lo, c_hi = chosen.get("credits", (0, 0))
            s_lo, s_hi = chosen.get("shards", (0, 0))
            credits_awarded = r.randint(int(c_lo), max(int(c_lo), int(c_hi))) if int(c_hi) > 0 else 0
            shards_awarded = r.randint(int(s_lo), max(int(s_lo), int(s_hi))) if int(s_hi) > 0 else 0

            items_awarded: list[dict[str, Any]] = []
            cosmetic_rolled: str | None = None
            converted_duplicate = False
            duplicate_refund_shards = 0

            for drop_id, drop_qty in chosen.get("items", ()):
                qty_val = max(1, int(drop_qty))
                self.storage.add_global_item(uid, str(drop_id), qty_val)
                drop_meta = GLOBAL_SHOP_ITEMS.get(str(drop_id))
                items_awarded.append(
                    {
                        "item_id": str(drop_id),
                        "qty": qty_val,
                        "name": drop_meta.name if drop_meta else str(drop_id),
                        "category": drop_meta.category if drop_meta else "item",
                    }
                )

            if reward_kind == "cosmetic":
                pool = tuple(chosen.get("cosmetics", ()))
                if pool:
                    cosmetic_rolled = str(r.choice(pool))
                    cosm_meta = GLOBAL_SHOP_ITEMS.get(cosmetic_rolled)
                    if cosmetic_rolled == "bg_default" or self.storage.has_global_item(
                        uid, cosmetic_rolled, 1
                    ):
                        converted_duplicate = True
                        base_refund = int(chosen.get("duplicate_shards", 15))
                        shop_shards = cosm_meta.price_shards if cosm_meta else 0
                        duplicate_refund_shards = max(base_refund, shop_shards)
                        shards_awarded += duplicate_refund_shards
                    else:
                        self.storage.add_global_item(uid, cosmetic_rolled, 1)
                        items_awarded.append(
                            {
                                "item_id": cosmetic_rolled,
                                "qty": 1,
                                "name": cosm_meta.name if cosm_meta else cosmetic_rolled,
                                "category": cosm_meta.category if cosm_meta else "cosmetic",
                            }
                        )

            con.execute(
                """
                UPDATE global_users
                SET credits = credits + ?, shards = shards + ?, updated_at = ?
                WHERE user_id = ?
                """,
                (credits_awarded, shards_awarded, ts, uid),
            )
            self._advance_quest_in_tx(con, uid, "minigame_play", 1, utc_date_str(ts), ts)
            u_row = con.execute(
                "SELECT credits, shards FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            assert u_row is not None

        return {
            "user_id": uid,
            "crate_id": key,
            "crate_name": crate_item.name,
            "reward_kind": reward_kind,
            "credits_awarded": credits_awarded,
            "shards_awarded": shards_awarded,
            "items_awarded": items_awarded,
            "cosmetic_rolled": cosmetic_rolled,
            "converted_duplicate": converted_duplicate,
            "duplicate_refund_shards": duplicate_refund_shards,
            "credits_after": int(u_row["credits"]),
            "shards_after": int(u_row["shards"]),
        }

    def set_card_customization(
        self,
        user_id: int,
        *,
        tier: str = "free",
        accent_hex: Any = _SENTINEL,
        dark_mode: Any = _SENTINEL,
        badges: Any = _SENTINEL,
        custom_bg_path: Any = _SENTINEL,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Updates non-P2W XP/Profile card visual personalization with tier gate validation.

        Keeps `equipped_badge` synchronized with `badges[0]` (or `None`) for full backward compatibility.
        """
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            new_accent = str(user.get("card_accent_hex", "") or "")
            new_dark = int(user.get("card_dark_mode", 0) or 0)
            cur_badges = _parse_json_str_list(user.get("equipped_badges_json"))
            if not cur_badges and user.get("equipped_badge"):
                cur_badges = [str(user["equipped_badge"])]
            new_badges = list(cur_badges)
            new_custom_bg = str(user.get("custom_bg_path", "") or "")

            if accent_hex is not _SENTINEL:
                raw_hex = str(accent_hex or "").strip()
                if not raw_hex:
                    new_accent = ""
                else:
                    if not perks.allow_accent_and_dark_card:
                        raise RpgError(
                            "El color de acento personalizado requiere rango [BASIC] o superior.",
                            code="tier_required",
                        )
                    m = _HEX_COLOR_RE.match(raw_hex)
                    if m is None:
                        raise ValueError("Color HEX inválido. Usa el formato #RRGGBB.")
                    new_accent = f"#{m.group(1).upper()}"

            if dark_mode is not _SENTINEL and dark_mode is not None:
                want_dark = bool(dark_mode)
                if want_dark and not perks.allow_accent_and_dark_card:
                    raise RpgError(
                        "El modo oscuro editorial (#0B0B0C) requiere rango [BASIC] o superior.",
                        code="tier_required",
                    )
                new_dark = 1 if want_dark else 0

            if badges is not _SENTINEL:
                if badges is None:
                    raw_badges: list[str] = []
                elif isinstance(badges, (str, bytes)):
                    s_val = str(badges).strip()
                    raw_badges = [s_val] if s_val else []
                else:
                    raw_badges = [str(b).strip() for b in badges if str(b).strip()]

                dedup_badges: list[str] = []
                for b_id in raw_badges:
                    if b_id not in dedup_badges:
                        dedup_badges.append(b_id)

                if len(dedup_badges) > perks.max_badges:
                    raise LimitReachedError(
                        f"Tu rango permite equipar hasta {perks.max_badges} insignia(s) simultáneamente."
                    )
                for b_id in dedup_badges:
                    if b_id not in BADGE_CATALOG:
                        raise NotFoundError(f"Insignia desconocida: {b_id!r}")
                    if not self.storage.has_global_item(uid, b_id, 1):
                        raise NotFoundError(
                            f"No posees la insignia {b_id}. Cómprala o desbloquéala primero."
                        )
                new_badges = dedup_badges

            if custom_bg_path is not _SENTINEL:
                clean_bg = str(custom_bg_path or "").strip()
                if clean_bg:
                    if not perks.allow_custom_bg_and_pet_variant:
                        raise RpgError(
                            "El fondo personalizado requiere rango [PREMIUM] o superior.",
                            code="tier_required",
                        )
                    if len(clean_bg) > 512 or any(ord(c) < 32 for c in clean_bg):
                        raise ValueError("Ruta de fondo personalizado inválida.")
                new_custom_bg = clean_bg

            primary_badge = new_badges[0] if new_badges else None
            badges_json = json.dumps(new_badges)
            con.execute(
                """
                UPDATE global_users
                SET card_accent_hex = ?, card_dark_mode = ?,
                    equipped_badge = ?, equipped_badges_json = ?,
                    custom_bg_path = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_accent, new_dark, primary_badge, badges_json, new_custom_bg, ts, uid),
            )
            updated = con.execute("SELECT * FROM global_users WHERE user_id = ?", (uid,)).fetchone()
            assert updated is not None

        return {
            **dict(updated),
            "card_dark_mode": bool(new_dark),
            "equipped_badges": new_badges,
        }

    def equip_cosmetic(
        self,
        user_id: int,
        item_id: str | None,
        *,
        kind: str | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        ts = int(time.time())
        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            if item_id is None:
                if kind == "background":
                    con.execute(
                        "UPDATE global_users SET equipped_bg = 'bg_default', updated_at = ? WHERE user_id = ?",
                        (ts, uid),
                    )
                    return {"user_id": uid, "kind": "background", "equipped": "bg_default"}
                con.execute(
                    """
                    UPDATE global_users
                    SET equipped_badge = NULL, equipped_badges_json = '[]', updated_at = ?
                    WHERE user_id = ?
                    """,
                    (ts, uid),
                )
                return {"user_id": uid, "kind": "badge", "equipped": None, "equipped_badges": []}

            key = str(item_id).strip()
            if key in BG_THEMES:
                if key != "bg_default" and not self.storage.has_global_item(uid, key, 1):
                    raise NotFoundError("No posees ese fondo. Cómpralo primero en /shop global.")
                con.execute(
                    "UPDATE global_users SET equipped_bg = ?, updated_at = ? WHERE user_id = ?",
                    (key, ts, uid),
                )
                return {"user_id": uid, "kind": "background", "equipped": key}

            if key in BADGE_CATALOG:
                if not self.storage.has_global_item(uid, key, 1):
                    raise NotFoundError("No posees esa insignia. Cómprala primero en /shop global.")
                cur_badges = _parse_json_str_list(user.get("equipped_badges_json"))
                if key in cur_badges:
                    new_badges = [key] + [b for b in cur_badges if b != key]
                elif len(cur_badges) > 1:
                    new_badges = [key] + cur_badges[1:]
                else:
                    new_badges = [key]
                con.execute(
                    """
                    UPDATE global_users
                    SET equipped_badge = ?, equipped_badges_json = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (key, json.dumps(new_badges), ts, uid),
                )
                return {
                    "user_id": uid,
                    "kind": "badge",
                    "equipped": key,
                    "equipped_badges": new_badges,
                }

            raise NotFoundError(f"Cosmético desconocido: {item_id!r}")

    def get_global_inventory(
        self,
        user_id: int,
        *,
        include_gathered: bool = False,
        now: int | None = None,
    ) -> list[dict[str, Any]]:
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        raw = self.storage.get_global_inventory(uid)
        out: list[dict[str, Any]] = []
        for entry in raw:
            item = GLOBAL_SHOP_ITEMS.get(entry["item_id"])
            out.append(
                {
                    "item_id": entry["item_id"],
                    "raw_id": entry["item_id"],
                    "source": "shop",
                    "qty": int(entry["qty"]),
                    "name": item.name if item else entry["item_id"],
                    "category": item.category if item else "unknown",
                    "usable": item.usable if item else False,
                    "equipable": item.equipable if item else False,
                    "sellable": False,
                }
            )
        if not include_gathered:
            return out

        with self.storage._lock:
            u_row = self.storage.conn.execute(
                "SELECT active_pet_id FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            active_pet_id = (
                int(u_row["active_pet_id"])
                if u_row is not None and u_row["active_pet_id"] is not None
                else None
            )
            pet_rows = self.storage.conn.execute(
                """
                SELECT pet_id, species_id, nickname, rarity, level
                FROM pets
                WHERE user_id = ?
                ORDER BY (pet_id = COALESCE(?, -1)) DESC, level DESC, pet_id ASC
                """,
                (uid, active_pet_id),
            ).fetchall()
            egg_rows = self.storage.conn.execute(
                """
                SELECT egg_id, egg_type, hatch_at
                FROM pet_eggs
                WHERE user_id = ? AND hatched = 0
                ORDER BY hatch_at ASC, egg_id ASC
                """,
                (uid,),
            ).fetchall()
            fish_rows = self.storage.conn.execute(
                """
                SELECT fish_id, qty, first_caught_at
                FROM fish_inventory
                WHERE user_id = ? AND qty > 0
                ORDER BY first_caught_at DESC, fish_id ASC
                """,
                (uid,),
            ).fetchall()
            mine_rows = self.storage.conn.execute(
                """
                SELECT ore_id, qty, first_mined_at
                FROM mine_inventory
                WHERE user_id = ? AND qty > 0
                ORDER BY first_mined_at DESC, ore_id ASC
                """,
                (uid,),
            ).fetchall()

        for r in pet_rows:
            pid = int(r["pet_id"])
            sid = str(r["species_id"])
            sp = get_species(sid)
            sp_name = sp.name if sp else sid
            nick = str(r["nickname"] or "").strip()
            disp_name = f"{nick} ({sp_name})" if nick and nick.lower() != sp_name.lower() else sp_name
            is_active = active_pet_id is not None and pid == active_pet_id
            out.append(
                {
                    "item_id": f"pet:{pid}",
                    "raw_id": sid,
                    "source": "pet",
                    "pet_id": pid,
                    "species_id": sid,
                    "species_name": sp_name,
                    "nickname": nick,
                    "rarity": str(r["rarity"] or (sp.rarity if sp else "common")),
                    "level": int(r["level"] or 1),
                    "is_active": is_active,
                    "qty": 1,
                    "name": disp_name,
                    "category": "pet",
                    "usable": False,
                    "equipable": not is_active,
                    "sellable": False,
                }
            )

        for r in egg_rows:
            eid = int(r["egg_id"])
            etype = str(r["egg_type"])
            hatch_at = int(r["hatch_at"])
            edef = EGG_CATALOG.get(etype)
            ready = hatch_at <= ts
            out.append(
                {
                    "item_id": f"incubating_egg:{eid}",
                    "raw_id": f"egg_{etype}",
                    "source": "egg_incubating",
                    "egg_id": eid,
                    "egg_type": etype,
                    "hatch_at": hatch_at,
                    "ready": ready,
                    "qty": 1,
                    "name": edef.name if edef else f"Huevo ({etype})",
                    "category": "egg_incubating",
                    "usable": ready,
                    "equipable": False,
                    "sellable": False,
                }
            )

        for r in fish_rows:
            fid = str(r["fish_id"])
            fdef = FISH_CATALOG.get(fid)
            out.append(
                {
                    "item_id": f"fish:{fid}",
                    "raw_id": fid,
                    "source": "fish",
                    "qty": int(r["qty"]),
                    "name": fdef.name if fdef else fid,
                    "emoji": fdef.emoji if fdef else "🐟",
                    "rarity": fdef.rarity if fdef else "common",
                    "unit_value": fdef.credit_value if fdef else 20,
                    "category": "fish",
                    "usable": False,
                    "equipable": False,
                    "sellable": True,
                }
            )

        for r in mine_rows:
            oid = str(r["ore_id"])
            odef = ORE_CATALOG.get(oid)
            out.append(
                {
                    "item_id": f"mine:{oid}",
                    "raw_id": oid,
                    "source": "mine",
                    "qty": int(r["qty"]),
                    "name": odef.name if odef else oid,
                    "emoji": odef.emoji if odef else "🪨",
                    "rarity": odef.rarity if odef else "common",
                    "unit_value": odef.credit_value if odef else 20,
                    "category": "mine",
                    "usable": False,
                    "equipable": False,
                    "sellable": True,
                }
            )

        return out

    # Local Server Shop CRUD

    def create_guild_shop_item(
        self,
        guild_id: int,
        *,
        name: str,
        price: int,
        description: str = "",
        role_id: int | None = None,
        stock: int | None = None,
        usable: bool = False,
        created_by: int = 0,
        tier: str = "free",
        now: int | None = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        clean_name = str(name or "").strip()[:64]
        if not clean_name:
            raise ValueError("El nombre del artículo no puede estar vacío.")
        clean_price = int(price)
        if clean_price < 0:
            raise ValueError("El precio no puede ser negativo.")
        clean_stock = None if stock is None else max(0, int(stock))
        ts = int(now if now is not None else time.time())
        perks = get_tier_perks(tier)

        with self.storage.transaction() as con:
            self.storage.ensure_guild_settings(gid)
            cnt = int(
                con.execute(
                    "SELECT COUNT(*) FROM guild_shop_items WHERE guild_id = ?",
                    (gid,),
                ).fetchone()[0]
            )
            if perks.max_server_shop_items is not None and cnt >= perks.max_server_shop_items:
                raise LimitReachedError(
                    f"Este servidor alcanzó el máximo de {perks.max_server_shop_items} artículos de tienda."
                )
            cur = con.execute(
                """
                INSERT INTO guild_shop_items
                (guild_id, name, description, price, role_id, stock, usable, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    clean_name,
                    str(description or "").strip()[:240],
                    clean_price,
                    int(role_id) if role_id is not None else None,
                    clean_stock,
                    1 if usable else 0,
                    int(created_by),
                    ts,
                ),
            )
            row = con.execute(
                "SELECT * FROM guild_shop_items WHERE item_id = ?",
                (int(cur.lastrowid),),
            ).fetchone()
            assert row is not None
            return dict(row)

    def delete_guild_shop_item(self, guild_id: int, item_id: int) -> bool:
        with self.storage.transaction() as con:
            cur = con.execute(
                "DELETE FROM guild_shop_items WHERE guild_id = ? AND item_id = ?",
                (int(guild_id), int(item_id)),
            )
            return cur.rowcount > 0

    def list_guild_shop_items(self, guild_id: int) -> list[dict[str, Any]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                "SELECT * FROM guild_shop_items WHERE guild_id = ? ORDER BY price ASC, item_id ASC",
                (int(guild_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def buy_guild_shop_item(
        self,
        guild_id: int,
        user_id: int,
        item_id: int,
        qty: int = 1,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        gid, uid, iid, amount = int(guild_id), int(user_id), int(item_id), int(qty)
        if amount <= 0:
            raise ValueError("La cantidad debe ser >= 1.")
        self.assert_no_active_game(uid, now=now)

        with self.storage.transaction() as con:
            settings = self._require_guild_eco_enabled(gid)
            user = self.storage.ensure_guild_user(gid, uid)
            item = con.execute(
                "SELECT * FROM guild_shop_items WHERE guild_id = ? AND item_id = ?",
                (gid, iid),
            ).fetchone()
            if item is None:
                raise NotFoundError("Artículo de tienda local no encontrado.")

            if item["stock"] is not None and int(item["stock"]) < amount:
                raise LimitReachedError("Stock insuficiente en la tienda del servidor.")

            total_price = int(item["price"]) * amount
            if int(user["cash"]) < total_price:
                raise InsufficientFundsError("No tienes suficiente efectivo local.")

            new_cash = int(user["cash"]) - total_price
            con.execute(
                "UPDATE guild_users SET cash = ? WHERE guild_id = ? AND user_id = ?",
                (new_cash, gid, uid),
            )
            if item["stock"] is not None:
                con.execute(
                    "UPDATE guild_shop_items SET stock = stock - ? WHERE item_id = ?",
                    (amount, iid),
                )
            con.execute(
                """
                INSERT INTO guild_inventory (guild_id, user_id, item_id, qty)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = qty + excluded.qty
                """,
                (gid, uid, iid, amount),
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "item": dict(item),
            "qty_bought": amount,
            "total_price": total_price,
            "cash_after": new_cash,
            "role_id": item["role_id"],
            "currency_symbol": settings["currency_symbol"],
        }

    def use_guild_item(self, guild_id: int, user_id: int, item_id: int) -> dict[str, Any]:
        gid, uid, iid = int(guild_id), int(user_id), int(item_id)
        with self.storage.transaction() as con:
            self._require_guild_eco_enabled(gid)
            row = con.execute(
                """
                SELECT gi.qty, s.name, s.description, s.usable, s.role_id
                FROM guild_inventory gi
                JOIN guild_shop_items s ON s.item_id = gi.item_id
                WHERE gi.guild_id = ? AND gi.user_id = ? AND gi.item_id = ?
                """,
                (gid, uid, iid),
            ).fetchone()
            if row is None or int(row["qty"]) <= 0:
                raise NotFoundError("No posees ese artículo en tu inventario local.")
            if not int(row["usable"]):
                raise RpgError("Este artículo local no es consumible.", code="not_usable")
            rem = int(row["qty"]) - 1
            if rem <= 0:
                con.execute(
                    "DELETE FROM guild_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                    (gid, uid, iid),
                )
            else:
                con.execute(
                    "UPDATE guild_inventory SET qty = ? WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                    (rem, gid, uid, iid),
                )
        return {
            "guild_id": gid,
            "user_id": uid,
            "item_id": iid,
            "name": row["name"],
            "remaining_qty": rem,
            "role_id": row["role_id"],
        }

    def get_guild_inventory(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        with self.storage._lock:
            rows = self.storage.conn.execute(
                """
                SELECT gi.item_id, gi.qty, s.name, s.description, s.usable, s.role_id, s.price
                FROM guild_inventory gi
                JOIN guild_shop_items s ON s.item_id = gi.item_id
                WHERE gi.guild_id = ? AND gi.user_id = ? AND gi.qty > 0
                ORDER BY s.name ASC
                """,
                (int(guild_id), int(user_id)),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Leaderboards & Ranks
    # ------------------------------------------------------------------

    def get_global_leaderboard(self, kind: str = "xp", limit: int = 10) -> list[dict[str, Any]]:
        col_map = {
            "xp": "xp",
            "chat_xp": "chat_activity_xp",
            "chat_activity_xp": "chat_activity_xp",
            "credits": "credits",
            "pvp_elo": "pvp_elo",
            "elo": "pvp_elo",
        }
        col = col_map.get(str(kind or "xp").lower())
        if col is None:
            raise ValueError(f"Tipo de ranking global desconocido: {kind!r}")
        lim = max(1, min(100, int(limit)))
        with self.storage._lock:
            rows = self.storage.conn.execute(
                f"""
                SELECT user_id, credits, shards, xp, chat_activity_xp, level,
                       pvp_elo, pvp_wins, pvp_losses, active_pet_id
                FROM global_users
                WHERE user_id NOT IN (SELECT user_id FROM rpg_bans)
                ORDER BY {col} DESC, user_id ASC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
            return [{"rank": i + 1, **dict(r)} for i, r in enumerate(rows)]

    def get_guild_leaderboard(
        self,
        guild_id: int,
        kind: str = "cash",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        gid = int(guild_id)
        lim = max(1, min(100, int(limit)))
        k = str(kind or "cash").lower()
        if k in ("cash", "wealth", "eco"):
            order = "(cash + bank) DESC, user_id ASC"
        elif k in ("server_xp", "xp", "level"):
            order = "server_xp DESC, user_id ASC"
        else:
            raise ValueError(f"Tipo de ranking local desconocido: {kind!r}")
        with self.storage._lock:
            rows = self.storage.conn.execute(
                f"""
                SELECT guild_id, user_id, cash, bank, (cash + bank) AS total,
                       server_xp, server_level
                FROM guild_users
                WHERE guild_id = ?
                ORDER BY {order}
                LIMIT ?
                """,
                (gid, lim),
            ).fetchall()
            return [{"rank": i + 1, **dict(r)} for i, r in enumerate(rows)]

    def get_global_rank(self, user_id: int, kind: str = "xp") -> int:
        col_map = {
            "xp": "xp",
            "chat_xp": "chat_activity_xp",
            "chat_activity_xp": "chat_activity_xp",
            "credits": "credits",
            "pvp_elo": "pvp_elo",
            "elo": "pvp_elo",
        }
        col = col_map.get(str(kind or "xp").lower(), "xp")
        uid = int(user_id)
        with self.storage._lock:
            if self.storage.get_rpg_ban(uid) is not None:
                return 0
            row = self.storage.conn.execute(
                f"SELECT {col} AS val FROM global_users WHERE user_id = ?",
                (uid,),
            ).fetchone()
            if row is None:
                return 0
            val = int(row["val"])
            higher = int(
                self.storage.conn.execute(
                    f"""
                    SELECT COUNT(*) FROM global_users
                    WHERE user_id NOT IN (SELECT user_id FROM rpg_bans)
                      AND ({col} > ? OR ({col} = ? AND user_id < ?))
                    """,
                    (val, val, uid),
                ).fetchone()[0]
            )
            return higher + 1

    # ------------------------------------------------------------------
    # NullAdmin Global RPG Moderation & Economy Controls (GLOBAL ONLY!)
    # ------------------------------------------------------------------

    def get_rpg_ban(self, user_id: int) -> dict[str, Any] | None:
        uid = int(user_id)
        ban = self.storage.get_rpg_ban(uid)
        with self._ram_lock:
            if ban is not None:
                self._banned_user_ids.add(uid)
            else:
                self._banned_user_ids.discard(uid)
        return ban

    def is_rpg_banned(self, user_id: int) -> bool:
        return self.get_rpg_ban(user_id) is not None

    def ban_rpg_user(
        self,
        user_id: int,
        reason: str = "",
        *,
        banned_by: int = 0,
        now: int | None = None,
    ) -> dict[str, Any]:
        uid = int(user_id)
        ban = self.storage.set_rpg_ban(uid, reason=reason, banned_by=banned_by, now=now)
        with self._ram_lock:
            self._banned_user_ids.add(uid)
            self._pending_global_xp.pop(uid, None)
            self._pending_quest_chat.pop(uid, None)
            self._active_games.pop(uid, None)
        return ban

    def unban_rpg_user(self, user_id: int) -> bool:
        uid = int(user_id)
        removed = self.storage.remove_rpg_ban(uid)
        with self._ram_lock:
            self._banned_user_ids.discard(uid)
        return removed

    def list_rpg_bans(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.storage.list_rpg_bans(limit=limit)

    def admin_adjust_global_currency(
        self,
        user_id: int,
        *,
        mode: str = "add",
        credits: int = 0,
        shards: int = 0,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Modifica EXCLUSIVAMENTE créditos/shards globales (nunca economías locales de servidor)."""
        uid = int(user_id)
        op = str(mode or "add").strip().lower()
        if op not in ("add", "remove", "set"):
            raise ValueError("Modo inválido. Usa: add, remove o set.")
        c_val = int(credits)
        s_val = int(shards)
        if c_val < 0 or s_val < 0:
            raise ValueError("Las cantidades deben ser >= 0.")
        ts = int(now if now is not None else time.time())

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            old_c = int(user["credits"])
            old_s = int(user["shards"])
            if op == "add":
                new_c = old_c + c_val
                new_s = old_s + s_val
            elif op == "remove":
                new_c = max(0, old_c - c_val)
                new_s = max(0, old_s - s_val)
            else:
                new_c = c_val
                new_s = s_val
            con.execute(
                "UPDATE global_users SET credits = ?, shards = ?, updated_at = ? WHERE user_id = ?",
                (new_c, new_s, ts, uid),
            )
            return {
                "user_id": uid,
                "mode": op,
                "old_credits": old_c,
                "credits": new_c,
                "old_shards": old_s,
                "shards": new_s,
            }

    def admin_adjust_global_xp(
        self,
        user_id: int,
        *,
        mode: str = "add",
        xp: int = 0,
        include_chat_activity: bool = False,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Modifica EXCLUSIVAMENTE el XP/nivel global (nunca el XP de servidor)."""
        uid = int(user_id)
        op = str(mode or "add").strip().lower()
        if op not in ("add", "remove", "set"):
            raise ValueError("Modo inválido. Usa: add, remove o set.")
        amount = int(xp)
        if amount < 0:
            raise ValueError("La cantidad de XP debe ser >= 0.")
        ts = int(now if now is not None else time.time())

        # Persist buffered RAM XP before mutating so cache and SQLite never drift
        self.flush_xp_now(now=ts)

        with self.storage.transaction() as con:
            user = self.storage.ensure_global_user(uid, now=ts)
            old_xp = int(user["xp"])
            old_level = int(user["level"])
            old_chat_xp = int(user["chat_activity_xp"])
            if op == "add":
                new_xp = old_xp + amount
                new_chat_xp = old_chat_xp + amount if include_chat_activity else old_chat_xp
            elif op == "remove":
                new_xp = max(0, old_xp - amount)
                new_chat_xp = max(0, old_chat_xp - amount) if include_chat_activity else old_chat_xp
            else:
                new_xp = amount
                new_chat_xp = amount if include_chat_activity else old_chat_xp
            new_level = level_from_xp(new_xp)
            con.execute(
                """
                UPDATE global_users
                SET xp = ?, chat_activity_xp = ?, level = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (new_xp, new_chat_xp, new_level, ts, uid),
            )

        with self._ram_lock:
            self._cached_global_xp[uid] = new_xp

        return {
            "user_id": uid,
            "mode": op,
            "old_xp": old_xp,
            "xp": new_xp,
            "old_level": old_level,
            "level": new_level,
            "old_chat_activity_xp": old_chat_xp,
            "chat_activity_xp": new_chat_xp,
        }

    def admin_reset_global_user(
        self,
        user_id: int,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Reinicia únicamente el perfil RPG global (créditos, shards, XP, nivel, ELO). Nunca servidores."""
        uid = int(user_id)
        ts = int(now if now is not None else time.time())
        self.flush_xp_now(now=ts)
        with self.storage.transaction() as con:
            self.storage.ensure_global_user(uid, now=ts)
            con.execute(
                """
                UPDATE global_users
                SET credits = 0, shards = 0, xp = 0, chat_activity_xp = 0,
                    level = 1, daily_streak = 0, pvp_elo = 1000, pvp_wins = 0,
                    pvp_losses = 0, updated_at = ?
                WHERE user_id = ?
                """,
                (ts, uid),
            )
        with self._ram_lock:
            self._cached_global_xp[uid] = 0
        return {"user_id": uid, "credits": 0, "shards": 0, "xp": 0, "level": 1, "pvp_elo": 1000}

    def get_guild_rank(self, guild_id: int, user_id: int, kind: str = "server_xp") -> int:
        gid, uid = int(guild_id), int(user_id)
        k = str(kind or "server_xp").lower()
        with self.storage._lock:
            row = self.storage.conn.execute(
                "SELECT cash, bank, server_xp FROM guild_users WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            if row is None:
                return 0
            if k in ("cash", "wealth", "eco"):
                val = int(row["cash"]) + int(row["bank"])
                higher = int(
                    self.storage.conn.execute(
                        """
                        SELECT COUNT(*) FROM guild_users
                        WHERE guild_id = ? AND ((cash + bank) > ? OR ((cash + bank) = ? AND user_id < ?))
                        """,
                        (gid, val, val, uid),
                    ).fetchone()[0]
                )
            else:
                val = int(row["server_xp"])
                higher = int(
                    self.storage.conn.execute(
                        """
                        SELECT COUNT(*) FROM guild_users
                        WHERE guild_id = ? AND (server_xp > ? OR (server_xp = ? AND user_id < ?))
                        """,
                        (gid, val, val, uid),
                    ).fetchone()[0]
                )
            return higher + 1
