"""Antinuke protection engine for Null security."""

from __future__ import annotations

import asyncio
import copy
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Optional

import discord
from discord import AuditLogAction

from ..i18n_runtime import localize_embed, normalize_lang
from .access import WhitelistManager
from .ai import SecurityAI
from .storage import SAFE_AUTO_BLACKLIST_IDS, MemoryCache, SecurityDB
from .ui import NO_MENTIONS, err_embed, ok_embed, sec_embed, warn_embed


class Punishment(Enum):
    """Supported antinuke punishments."""

    BAN = "ban"
    KICK = "kick"
    STRIP = "strip"
    QUARANTINE = "quarantine"


PUNISHMENT_VALUES: set[str] = {p.value for p in Punishment}

GLOBAL_SECURITY_LOG_CHANNEL_ID = int(os.getenv("SECURITY_LOG_CHANNEL_ID", "0") or "0")
GLOBAL_SECURITY_LOG_FALLBACK_CHANNEL_ID = 0
_APP_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_APP_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
VERIFIED_BOT_CATASTROPHIC_THRESHOLD = 5
VERIFIED_BOT_CATASTROPHIC_WINDOW_SECONDS = 15.0
AUTO_BLACKLIST_MIN_BURST = 3


def _is_verified_or_safe_bot(actor: Any) -> bool:
    """Devuelve True si el actor es un bot verificado por Discord o un bot legítimo conocido (Logger, MEE6, Nekotina, etc.)."""
    if actor is None:
        return False
    aid = actor if isinstance(actor, int) else getattr(actor, "id", None)
    if isinstance(aid, int) and aid in SAFE_AUTO_BLACKLIST_IDS:
        return True
    if not getattr(actor, "bot", False):
        return False
    flags = getattr(actor, "public_flags", None)
    if bool(getattr(flags, "verified_bot", False)):
        return True
    alt_flags = getattr(actor, "flags", None)
    return bool(getattr(alt_flags, "verified_bot", False))


class AntinukeAction(Enum):
    """Destructive actions monitored by AntinukeEngine."""

    BAN_MEMBERS = "ban_members"
    KICK_MEMBERS = "kick_members"
    TIMEOUT_MEMBERS = "timeout_members"
    CREATE_CHANNELS = "create_channels"
    DELETE_CHANNELS = "delete_channels"
    UPDATE_CHANNELS = "update_channels"
    CREATE_ROLES = "create_roles"
    DELETE_ROLES = "delete_roles"
    UPDATE_ROLES = "update_roles"
    CREATE_EMOJIS = "create_emojis"
    DELETE_EMOJIS = "delete_emojis"
    CREATE_STICKERS = "create_stickers"
    DELETE_STICKERS = "delete_stickers"
    CREATE_WEBHOOKS = "create_webhooks"
    MENTION_EVERYONE = "mention_everyone"
    ADD_BOT = "add_bot"
    INTEGRATION_ADD = "integration_add"
    GUILD_UPDATE = "guild_update"


ACTION_VALUES: set[str] = {a.value for a in AntinukeAction}

_VERIFIED_BOT_CATASTROPHIC_ACTIONS: frozenset[AntinukeAction] = frozenset(
    {
        AntinukeAction.DELETE_CHANNELS,
        AntinukeAction.DELETE_ROLES,
        AntinukeAction.BAN_MEMBERS,
        AntinukeAction.KICK_MEMBERS,
    }
)

# Only genuinely destructive nuke burst actions may ever auto-blacklist an unverified bot.
_AUTO_BLACKLIST_NUKE_ACTIONS: frozenset[AntinukeAction] = frozenset(
    {
        AntinukeAction.DELETE_CHANNELS,
        AntinukeAction.DELETE_ROLES,
        AntinukeAction.BAN_MEMBERS,
        AntinukeAction.KICK_MEMBERS,
        AntinukeAction.CREATE_CHANNELS,
        AntinukeAction.CREATE_ROLES,
        AntinukeAction.UPDATE_CHANNELS,
        AntinukeAction.UPDATE_ROLES,
        AntinukeAction.TIMEOUT_MEMBERS,
    }
)

ACTION_TO_WHITELIST_PERM: dict[AntinukeAction, str] = {
    AntinukeAction.BAN_MEMBERS: "ban",
    AntinukeAction.KICK_MEMBERS: "kick",
    AntinukeAction.TIMEOUT_MEMBERS: "timeout",
    AntinukeAction.CREATE_CHANNELS: "channel_create",
    AntinukeAction.DELETE_CHANNELS: "channel_delete",
    AntinukeAction.UPDATE_CHANNELS: "channel_update",
    AntinukeAction.CREATE_ROLES: "role_create",
    AntinukeAction.DELETE_ROLES: "role_delete",
    AntinukeAction.UPDATE_ROLES: "role_update",
    AntinukeAction.CREATE_EMOJIS: "emoji",
    AntinukeAction.DELETE_EMOJIS: "emoji_delete",
    AntinukeAction.CREATE_STICKERS: "sticker",
    AntinukeAction.DELETE_STICKERS: "sticker_delete",
    AntinukeAction.CREATE_WEBHOOKS: "webhook",
    AntinukeAction.MENTION_EVERYONE: "everyone",
    AntinukeAction.ADD_BOT: "bot_add",
    AntinukeAction.INTEGRATION_ADD: "integration",
    AntinukeAction.GUILD_UPDATE: "guild_update",
}

DANGEROUS_ROLE_PERMS: tuple[str, ...] = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
    "manage_webhooks",
)

PROFILE_ACTION_LIMITS: dict[str, dict[str, int]] = {
    # All thresholds apply within a 15-second burst window so normal single admin/mod
    # actions NEVER cause false-positive bans.
    "strict": {
        AntinukeAction.BAN_MEMBERS.value: 3,
        AntinukeAction.KICK_MEMBERS.value: 3,
        AntinukeAction.TIMEOUT_MEMBERS.value: 4,
        AntinukeAction.CREATE_CHANNELS.value: 3,
        AntinukeAction.DELETE_CHANNELS.value: 3,
        AntinukeAction.UPDATE_CHANNELS.value: 4,
        AntinukeAction.CREATE_ROLES.value: 3,
        AntinukeAction.DELETE_ROLES.value: 3,
        AntinukeAction.UPDATE_ROLES.value: 4,
        AntinukeAction.CREATE_EMOJIS.value: 4,
        AntinukeAction.DELETE_EMOJIS.value: 4,
        AntinukeAction.CREATE_STICKERS.value: 4,
        AntinukeAction.DELETE_STICKERS.value: 4,
        AntinukeAction.CREATE_WEBHOOKS.value: 3,
        AntinukeAction.MENTION_EVERYONE.value: 5,
        AntinukeAction.ADD_BOT.value: 3,
        AntinukeAction.INTEGRATION_ADD.value: 3,
        AntinukeAction.GUILD_UPDATE.value: 3,
    },
    "default": {
        AntinukeAction.BAN_MEMBERS.value: 4,
        AntinukeAction.KICK_MEMBERS.value: 5,
        AntinukeAction.TIMEOUT_MEMBERS.value: 6,
        AntinukeAction.CREATE_CHANNELS.value: 5,
        AntinukeAction.DELETE_CHANNELS.value: 4,
        AntinukeAction.UPDATE_CHANNELS.value: 6,
        AntinukeAction.CREATE_ROLES.value: 5,
        AntinukeAction.DELETE_ROLES.value: 4,
        AntinukeAction.UPDATE_ROLES.value: 6,
        AntinukeAction.CREATE_EMOJIS.value: 6,
        AntinukeAction.DELETE_EMOJIS.value: 6,
        AntinukeAction.CREATE_STICKERS.value: 6,
        AntinukeAction.DELETE_STICKERS.value: 6,
        AntinukeAction.CREATE_WEBHOOKS.value: 4,
        AntinukeAction.MENTION_EVERYONE.value: 5,
        AntinukeAction.ADD_BOT.value: 4,
        AntinukeAction.INTEGRATION_ADD.value: 4,
        AntinukeAction.GUILD_UPDATE.value: 4,
    },
    "permisivo": {
        AntinukeAction.BAN_MEMBERS.value: 6,
        AntinukeAction.KICK_MEMBERS.value: 7,
        AntinukeAction.TIMEOUT_MEMBERS.value: 8,
        AntinukeAction.CREATE_CHANNELS.value: 7,
        AntinukeAction.DELETE_CHANNELS.value: 5,
        AntinukeAction.UPDATE_CHANNELS.value: 8,
        AntinukeAction.CREATE_ROLES.value: 7,
        AntinukeAction.DELETE_ROLES.value: 5,
        AntinukeAction.UPDATE_ROLES.value: 8,
        AntinukeAction.CREATE_EMOJIS.value: 8,
        AntinukeAction.DELETE_EMOJIS.value: 8,
        AntinukeAction.CREATE_STICKERS.value: 8,
        AntinukeAction.DELETE_STICKERS.value: 8,
        AntinukeAction.CREATE_WEBHOOKS.value: 6,
        AntinukeAction.MENTION_EVERYONE.value: 7,
        AntinukeAction.ADD_BOT.value: 6,
        AntinukeAction.INTEGRATION_ADD.value: 6,
        AntinukeAction.GUILD_UPDATE.value: 5,
    },
}

PROFILE_ALIASES: dict[str, str] = {
    "strict": "strict",
    "estricto": "strict",
    "default": "default",
    "defecto": "default",
    "normal": "default",
    "permisivo": "permisivo",
    "permissive": "permisivo",
}

FLAG_ALIASES: dict[str, str] = {
    "revert": "revert",
    "revert_actions": "revert",
    "restore": "revert",
    "botkick": "botkick",
    "antibot": "botkick",
    "bot_quarantine_kick": "botkick",
    "block_unverified_bots": "block_unverified_bots",
    "unverified_bots": "block_unverified_bots",
    "bots_no_verificados": "block_unverified_bots",
    "suspicious_bots": "block_unverified_bots",
    "global_blacklist": "global_blacklist",
    "blacklist_global": "global_blacklist",
    "gbl": "global_blacklist",
    "blacklist": "global_blacklist",
    "owner_dm_alerts": "owner_dm_alerts",
    "owner_dm": "owner_dm_alerts",
    "dm_alerts": "owner_dm_alerts",
    "guild_name_guard": "guild_name_guard",
    "name_guard": "guild_name_guard",
    "everyone_bypass_in_attack": "everyone_bypass_in_attack",
    "attack_mode": "attack_mode",
    "maintenance_mode": "maintenance_mode",
    "maintenance": "maintenance_mode",
}


_LEET_MAP = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "7": "t",
        "@": "a",
        "$": "s",
        "!": "i",
    }
)
_SAFE_RAID_CONTEXT_RE = re.compile(r"\banti[\s_\-]*raid\b", re.IGNORECASE)
_RAID_CHANNEL_WORD_RE = re.compile(
    r"(?:"
    r"\braided\b|\braidead[oa]s?\b|\braid[\s_\-]*(?:by|por|server|sv|ez)\b|\b(?:get|ez|server|sv)[\s_\-]*raided?\b"
    r"|\bfuck(?:ed|ing|er|s)?\b|\bfck(?:ed|d)?\b|\bfollad[oa]s?\b|\bjodid[oa]s?\b"
    r"|\bnuked?\b|\bnukead[oa]s?\b|\bnuke[\s_\-]*(?:by|por|server|sv)\b"
    r"|\bhacked\b|\bhackead[oa]s?\b|\bpwned\b|\bowned[\s_\-]*(?:by|por)\b"
    r"|\bdestroyed[\s_\-]*(?:by|por)\b|\bdestruid[oa]s?\b|\btrashed\b|\bbombed\b"
    r"|discord\.gg/"
    r")",
    re.IGNORECASE,
)
_RAID_COMPACT_TOKENS: tuple[str, ...] = (
    "raided",
    "raideado",
    "raideada",
    "fucked",
    "nuked",
    "nukeado",
    "hacked",
    "hackeado",
    "pwned",
    "follado",
    "destruido",
    "raidby",
    "fuckedby",
    "nukeby",
    "ownedby",
)


def is_raid_channel_name(name: Optional[str]) -> bool:
    """Detecta nombres típicos de ataque/raid/nuke en canales de texto, voz o categorías."""
    raw = str(name or "").strip()
    if not raw:
        return False
    # Normalizar acentos y compatibilidad Unicode (p. ej. fuentes matemáticas/fullwidth)
    norm = unicodedata.normalize("NFKD", raw)
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()
    if _SAFE_RAID_CONTEXT_RE.search(norm):
        return False
    leet = norm.translate(_LEET_MAP)
    if _RAID_CHANNEL_WORD_RE.search(norm) or _RAID_CHANNEL_WORD_RE.search(leet):
        return True
    # Colapsar separadores y letras repetidas (ej. r-a-i-d-e-d, fuuuucked, r_4_1_d_3_d)
    compact = re.sub(r"[^a-z0-9]+", "", leet)
    dedup = re.sub(r"(.)\1{2,}", r"\1", compact)
    if "antiraid" in compact or "antiraid" in dedup:
        return False
    return any(tok in compact or tok in dedup for tok in _RAID_COMPACT_TOKENS)


def _has_dangerous_role_perms(role: Any) -> list[str]:
    perms = getattr(role, "permissions", None)
    if perms is None:
        return []
    return [name for name in DANGEROUS_ROLE_PERMS if bool(getattr(perms, name, False))]


def _added_dangerous_role_perms(before: Any, after: Any) -> list[str]:
    before_p = getattr(before, "permissions", None)
    after_p = getattr(after, "permissions", None)
    if after_p is None:
        return []
    check_list = list(DANGEROUS_ROLE_PERMS)
    is_def = False
    is_def_fn = getattr(after, "is_default", None)
    if callable(is_def_fn):
        try:
            is_def = bool(is_def_fn())
        except Exception:
            is_def = False
    if is_def:
        check_list.append("mention_everyone")
    added: list[str] = []
    for name in check_list:
        if bool(getattr(after_p, name, False)) and not bool(getattr(before_p, name, False)):
            added.append(name)
    return added


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_int_ids(values: Any) -> list[int]:
    if not isinstance(values, (list, tuple, set)):
        return []
    out: set[int] = set()
    for item in values:
        try:
            out.add(int(item))
        except (TypeError, ValueError):
            continue
    return sorted(out)


def _channel_kind(channel: Any) -> str:
    ctype = getattr(channel, "type", None)
    name = getattr(ctype, "name", None)
    if isinstance(name, str) and name:
        return name
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    if isinstance(channel, discord.StageChannel):
        return "stage_voice"
    if isinstance(channel, discord.ForumChannel):
        return "forum"
    return "text"


def _serialize_overwrites(channel: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    overwrites = getattr(channel, "overwrites", None)
    if not isinstance(overwrites, dict):
        return rows

    for target, overwrite in overwrites.items():
        target_id = getattr(target, "id", None)
        if not isinstance(target_id, int):
            continue

        if isinstance(target, discord.Role):
            target_type = "role"
        elif isinstance(target, discord.Member):
            target_type = "member"
        elif hasattr(target, "roles") or getattr(target, "bot", None) is not None:
            target_type = "member"
        elif hasattr(target, "permissions") or hasattr(target, "hoist"):
            target_type = "role"
        else:
            continue

        try:
            allow, deny = overwrite.pair()
        except Exception:
            continue
        rows.append(
            {
                "target_type": target_type,
                "target_id": target_id,
                "allow": int(getattr(allow, "value", 0) or 0),
                "deny": int(getattr(deny, "value", 0) or 0),
            }
        )
    return rows


def _build_overwrites(guild: Any, rows: list[dict[str, Any]]) -> dict[Any, discord.PermissionOverwrite]:
    overwrites: dict[Any, discord.PermissionOverwrite] = {}
    for row in rows:
        target_type = row.get("target_type")
        target_id = row.get("target_id")
        if not isinstance(target_id, int):
            continue
        target_obj = None
        if target_type == "role":
            target_obj = guild.get_role(target_id)
        elif target_type == "member":
            target_obj = guild.get_member(target_id)
        if target_obj is None:
            continue
        allow = discord.Permissions(int(row.get("allow", 0) or 0))
        deny = discord.Permissions(int(row.get("deny", 0) or 0))
        overwrites[target_obj] = discord.PermissionOverwrite.from_pair(allow, deny)
    return overwrites


class AntinukeEngine:
    """Core Antinuke detection, mitigation, reversion, and configuration engine."""

    CONFIG_VERSION = 2
    DEFAULT_PROFILE = "default"
    # Sliding burst window for destructive admin/nuke actions (15s avoids punishing normal admin work).
    ACTION_WINDOW_SECONDS = 15.0
    # Per-user sliding window & minimum burst threshold for @everyone/@here mass-ping spam.
    MENTION_EVERYONE_WINDOW_SECONDS = 15.0
    MENTION_EVERYONE_MIN_BURST = 5
    MENTION_EVERYONE_TIMEOUT_MINUTES = 10
    PUNISHMENT_DEBOUNCE_SECONDS = 60.0
    ATTACK_ACTIVE_TTL_SECONDS = 60.0
    MAINTENANCE_DEFAULT_TTL_SECONDS = 1800
    MAINTENANCE_MAX_TTL_SECONDS = 7200
    AUDIT_MAX_AGE_SECONDS = 15.0
    AUDIT_FETCH_LIMIT = 25

    def __init__(
        self,
        bot: Any,
        db: SecurityDB,
        cache: MemoryCache,
        whitelist: WhitelistManager,
        ai: Optional[SecurityAI] = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.cache = cache
        self.whitelist = whitelist
        self.ai = ai

        self._config_cache: dict[int, dict[str, Any]] = {}
        self._recent_punishments: dict[tuple[int, int, str], float] = {}
        self._punish_locks: dict[tuple[int, int, str], asyncio.Lock] = {}
        self._attack_windows: dict[int, float] = {}
        self._maintenance_windows: dict[int, float] = {}
        self._guild_name_revert_guard: dict[int, tuple[str, float]] = {}
        self._channel_name_revert_guard: dict[int, tuple[str, float]] = {}
        self._recent_channel_renames: dict[tuple[int, int], list[tuple[int, str, float]]] = {}
        self._role_revert_guard: dict[int, tuple[str, int, float]] = {}
        self._recent_role_edits: dict[tuple[int, int], list[tuple[int, str, int, float]]] = {}
        self._recent_timeouts: dict[tuple[int, int], list[tuple[int, float]]] = {}
        self._incident_events: dict[int, list[str]] = {}

    # ---------- Profile & Config Normalization ----------

    @classmethod
    def normalize_profile(cls, profile: Optional[str]) -> Optional[str]:
        if not profile:
            return None
        return PROFILE_ALIASES.get(str(profile).strip().lower())

    @classmethod
    def available_profiles(cls) -> list[str]:
        return list(PROFILE_ACTION_LIMITS.keys())

    @classmethod
    def build_profile_actions(cls, profile: str = DEFAULT_PROFILE) -> dict[str, dict[str, Any]]:
        resolved = cls.normalize_profile(profile) or cls.DEFAULT_PROFILE
        limits = PROFILE_ACTION_LIMITS[resolved]
        actions: dict[str, dict[str, Any]] = {}
        for action in AntinukeAction:
            actions[action.value] = {
                "enabled": True,
                "limit": int(limits.get(action.value, 2)),
                "punishment": None,
            }
        return actions

    @classmethod
    def default_config(cls, guild_id: int) -> dict[str, Any]:
        return {
            "guild_id": int(guild_id),
            "config_version": cls.CONFIG_VERSION,
            "enabled": False,
            "profile": cls.DEFAULT_PROFILE,
            "punishment": Punishment.STRIP.value,
            "logs_channel_id": None,
            "alert_role_id": None,
            "quarantine_role_id": None,
            "owner_dm_alerts": False,
            "revert": True,
            "botkick": True,
            "block_unverified_bots": True,
            "global_blacklist": True,
            "guild_name_guard": True,
            "everyone_bypass": {
                "users": [],
                "roles": [],
                "bypass_in_attack": False,
            },
            "actions": cls.build_profile_actions(cls.DEFAULT_PROFILE),
        }

    def _normalize_config(self, guild_id: int, doc: Optional[dict[str, Any]]) -> dict[str, Any]:
        cfg = self.default_config(guild_id)
        if not doc:
            return cfg

        try:
            doc_version = int(doc.get("config_version", 1) or 1)
        except (TypeError, ValueError):
            doc_version = 1
        is_legacy_v1 = doc_version < self.CONFIG_VERSION

        profile = self.normalize_profile(doc.get("profile")) or self.DEFAULT_PROFILE
        cfg["profile"] = profile
        profile_actions = self.build_profile_actions(profile)
        cfg["actions"] = copy.deepcopy(profile_actions)

        for key in (
            "enabled",
            "punishment",
            "logs_channel_id",
            "alert_role_id",
            "quarantine_role_id",
            "owner_dm_alerts",
            "revert",
            "botkick",
            "block_unverified_bots",
            "global_blacklist",
            "guild_name_guard",
        ):
            if key in doc:
                cfg[key] = doc[key]

        # Backwards-compatible field aliases
        if cfg["logs_channel_id"] is None and doc.get("log_channel") is not None:
            cfg["logs_channel_id"] = doc.get("log_channel")
        if cfg["alert_role_id"] is None and doc.get("alert_role") is not None:
            cfg["alert_role_id"] = doc.get("alert_role")
        if cfg["quarantine_role_id"] is None and doc.get("quarantine_role") is not None:
            cfg["quarantine_role_id"] = doc.get("quarantine_role")
        if "revert" not in doc and "revert_actions" in doc:
            cfg["revert"] = bool(doc["revert_actions"])
        if "botkick" not in doc and "bot_quarantine_kick" in doc:
            cfg["botkick"] = bool(doc["bot_quarantine_kick"])

        if cfg["punishment"] not in PUNISHMENT_VALUES:
            cfg["punishment"] = Punishment.STRIP.value
        elif is_legacy_v1 and cfg["punishment"] == Punishment.BAN.value:
            # Upgrade pre-hotfix forced default "ban" to reversible "strip" so existing servers
            # stop permanently banning staff/friends on normal actions.
            cfg["punishment"] = Punishment.STRIP.value

        raw_actions = doc.get("actions")
        if isinstance(raw_actions, dict):
            for action_name, action_cfg in raw_actions.items():
                if action_name in cfg["actions"] and isinstance(action_cfg, dict):
                    merged = dict(cfg["actions"][action_name])
                    if "enabled" in action_cfg:
                        merged["enabled"] = bool(action_cfg["enabled"])
                    if "limit" in action_cfg:
                        try:
                            stored_lim = max(1, int(action_cfg["limit"]))
                            if is_legacy_v1:
                                min_lim = int(profile_actions[action_name]["limit"])
                                merged["limit"] = max(stored_lim, min_lim)
                            else:
                                merged["limit"] = stored_lim
                        except (TypeError, ValueError):
                            pass
                    if "punishment" in action_cfg:
                        pval = action_cfg["punishment"]
                        merged["punishment"] = pval if pval in PUNISHMENT_VALUES else None
                    cfg["actions"][action_name] = merged

        # Enforce humane minimum burst floor for @everyone/@here even on legacy configs
        if AntinukeAction.MENTION_EVERYONE.value in cfg["actions"]:
            cur_me = int(cfg["actions"][AntinukeAction.MENTION_EVERYONE.value].get("limit", self.MENTION_EVERYONE_MIN_BURST))
            cfg["actions"][AntinukeAction.MENTION_EVERYONE.value]["limit"] = max(self.MENTION_EVERYONE_MIN_BURST, cur_me)

        cfg["config_version"] = self.CONFIG_VERSION

        raw_bypass = doc.get("everyone_bypass")
        if isinstance(raw_bypass, dict):
            cfg["everyone_bypass"] = {
                "users": _normalize_int_ids(raw_bypass.get("users", [])),
                "roles": _normalize_int_ids(raw_bypass.get("roles", [])),
                "bypass_in_attack": bool(raw_bypass.get("bypass_in_attack", False)),
            }

        return cfg

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        cached = self._config_cache.get(gid)
        if cached is not None:
            return copy.deepcopy(cached)

        doc = await self.db.antinuke_servers.find_one({"guild_id": gid})
        cfg = self._normalize_config(gid, doc)
        self._config_cache[gid] = copy.deepcopy(cfg)
        return cfg

    async def _save_config(self, guild_id: int, cfg: dict[str, Any]) -> dict[str, Any]:
        gid = int(guild_id)
        normalized = self._normalize_config(gid, cfg)
        await self.db.antinuke_servers.update_one(
            {"guild_id": gid},
            {"$set": normalized},
            upsert=True,
        )
        self._config_cache[gid] = copy.deepcopy(normalized)
        await self.cache.delete(f"{self.cache.PREFIX_ANTINUKE}settings:{gid}")
        return normalized

    async def invalidate_cache(self, guild_id: int) -> None:
        gid = int(guild_id)
        self._config_cache.pop(gid, None)
        await self.cache.delete(f"{self.cache.PREFIX_ANTINUKE}settings:{gid}")

    # ---------- Control Methods (for slash commands / views) ----------

    async def enable(self, guild_id: int, *, profile: Optional[str] = None) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["enabled"] = True
        if profile is not None:
            resolved = self.normalize_profile(profile)
            if resolved is None:
                raise ValueError(f"Perfil invalido: {profile}. Usa strict, default o permisivo.")
            cfg["profile"] = resolved
            cfg["actions"] = self.build_profile_actions(resolved)
        return await self._save_config(guild_id, cfg)

    async def disable(self, guild_id: int) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["enabled"] = False
        return await self._save_config(guild_id, cfg)

    async def apply_profile(self, guild_id: int, profile: str) -> dict[str, Any]:
        resolved = self.normalize_profile(profile)
        if resolved is None:
            raise ValueError(f"Perfil invalido: {profile}. Usa strict, default o permisivo.")
        cfg = await self.get_config(guild_id)
        cfg["profile"] = resolved
        new_actions = self.build_profile_actions(resolved)
        for name, acfg in new_actions.items():
            old_pun = (cfg.get("actions", {}).get(name) or {}).get("punishment")
            if old_pun in PUNISHMENT_VALUES:
                acfg["punishment"] = old_pun
        cfg["actions"] = new_actions
        return await self._save_config(guild_id, cfg)

    async def set_punishment(self, guild_id: int, punishment: str) -> dict[str, Any]:
        val = str(punishment or "").strip().lower()
        if val not in PUNISHMENT_VALUES:
            raise ValueError(f"Castigo invalido: {punishment}. Opciones: {', '.join(sorted(PUNISHMENT_VALUES))}.")
        cfg = await self.get_config(guild_id)
        cfg["punishment"] = val
        return await self._save_config(guild_id, cfg)

    async def set_action_punishment(
        self,
        guild_id: int,
        action: str,
        punishment: Optional[str],
    ) -> dict[str, Any]:
        action_key = str(action or "").strip().lower()
        if action_key not in ACTION_VALUES:
            raise ValueError(f"Accion invalida: {action}.")

        resolved_pun: Optional[str]
        if punishment is None or str(punishment).strip().lower() in {"", "default", "global", "none"}:
            resolved_pun = None
        else:
            val = str(punishment).strip().lower()
            if val not in PUNISHMENT_VALUES:
                raise ValueError(f"Castigo invalido: {punishment}.")
            resolved_pun = val

        cfg = await self.get_config(guild_id)
        cfg["actions"][action_key]["punishment"] = resolved_pun
        return await self._save_config(guild_id, cfg)

    async def set_limit(self, guild_id: int, action: str, limit: int) -> dict[str, Any]:
        action_key = str(action or "").strip().lower()
        if action_key not in ACTION_VALUES:
            raise ValueError(f"Accion invalida: {action}.")
        lim = int(limit)
        if not 1 <= lim <= 50:
            raise ValueError("El limite debe estar entre 1 y 50.")
        cfg = await self.get_config(guild_id)
        cfg["actions"][action_key]["limit"] = lim
        return await self._save_config(guild_id, cfg)

    async def toggle_flag(
        self,
        guild_id: int,
        flag: str,
        value: Optional[bool] = None,
    ) -> tuple[str, bool]:
        """Toggle a boolean feature flag, runtime mode, or individual action."""
        token = str(flag or "").strip().lower()

        if token in ACTION_VALUES:
            cfg = await self.get_config(guild_id)
            cur = bool(cfg["actions"][token].get("enabled", True))
            new_val = (not cur) if value is None else bool(value)
            cfg["actions"][token]["enabled"] = new_val
            await self._save_config(guild_id, cfg)
            return token, new_val

        canonical = FLAG_ALIASES.get(token)
        if canonical is None:
            raise ValueError(f"Flag desconocido: {flag}.")

        if canonical == "attack_mode":
            cur = self.is_attack_mode(guild_id)
            new_val = (not cur) if value is None else bool(value)
            if new_val:
                self.activate_attack_mode(guild_id, reason="Activado manualmente")
            else:
                self.clear_attack_mode(guild_id)
            return canonical, new_val

        if canonical == "maintenance_mode":
            cur = self.is_maintenance_mode(guild_id)
            new_val = (not cur) if value is None else bool(value)
            if new_val:
                self.begin_maintenance(guild_id)
            else:
                self.end_maintenance(guild_id)
            return canonical, new_val

        cfg = await self.get_config(guild_id)
        if canonical == "everyone_bypass_in_attack":
            cur = bool(cfg["everyone_bypass"].get("bypass_in_attack", False))
            new_val = (not cur) if value is None else bool(value)
            cfg["everyone_bypass"]["bypass_in_attack"] = new_val
            await self._save_config(guild_id, cfg)
            return canonical, new_val

        cur = bool(cfg.get(canonical, False))
        new_val = (not cur) if value is None else bool(value)
        cfg[canonical] = new_val
        await self._save_config(guild_id, cfg)
        return canonical, new_val

    async def set_logs_channel(self, guild_id: int, channel_id: Optional[int]) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["logs_channel_id"] = int(channel_id) if channel_id is not None else None
        return await self._save_config(guild_id, cfg)

    async def set_alert_role(self, guild_id: int, role_id: Optional[int]) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["alert_role_id"] = int(role_id) if role_id is not None else None
        return await self._save_config(guild_id, cfg)

    async def set_quarantine_role(self, guild_id: int, role_id: Optional[int]) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["quarantine_role_id"] = int(role_id) if role_id is not None else None
        return await self._save_config(guild_id, cfg)

    async def configure_everyone_bypass(
        self,
        guild_id: int,
        *,
        add_user: Optional[int] = None,
        remove_user: Optional[int] = None,
        add_role: Optional[int] = None,
        remove_role: Optional[int] = None,
        bypass_in_attack: Optional[bool] = None,
    ) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        users = set(cfg["everyone_bypass"].get("users", []))
        roles = set(cfg["everyone_bypass"].get("roles", []))
        if add_user is not None:
            users.add(int(add_user))
        if remove_user is not None:
            users.discard(int(remove_user))
        if add_role is not None:
            roles.add(int(add_role))
        if remove_role is not None:
            roles.discard(int(remove_role))
        cfg["everyone_bypass"]["users"] = sorted(users)
        cfg["everyone_bypass"]["roles"] = sorted(roles)
        if bypass_in_attack is not None:
            cfg["everyone_bypass"]["bypass_in_attack"] = bool(bypass_in_attack)
        return await self._save_config(guild_id, cfg)

    # ---------- Runtime Modes (Attack / Maintenance) ----------

    def activate_attack_mode(
        self,
        guild_id: int,
        *,
        duration: Optional[float] = None,
        reason: str = "",
    ) -> bool:
        """Activate or extend attack mode. Returns True if newly activated."""
        gid = int(guild_id)
        was_active = self.is_attack_mode(gid)
        ttl = self.ATTACK_ACTIVE_TTL_SECONDS if duration is None else max(5.0, float(duration))
        self._attack_windows[gid] = time.monotonic() + ttl
        if reason:
            self._record_incident(gid, f"Modo ataque activado: {reason}")
        return not was_active

    def is_attack_mode(self, guild_id: int) -> bool:
        gid = int(guild_id)
        exp = self._attack_windows.get(gid)
        if exp is None:
            return False
        if time.monotonic() >= exp:
            return False
        return True

    def get_attack_mode_state(self, guild_id: int) -> tuple[bool, int]:
        gid = int(guild_id)
        exp = self._attack_windows.get(gid)
        if exp is None:
            return False, 0
        rem = int(max(0.0, exp - time.monotonic()))
        return rem > 0, rem

    def clear_attack_mode(self, guild_id: int) -> bool:
        gid = int(guild_id)
        existed = self._attack_windows.pop(gid, None) is not None
        self._incident_events.pop(gid, None)
        return existed

    def begin_maintenance(self, guild_id: int, ttl_seconds: Optional[int] = None) -> int:
        gid = int(guild_id)
        ttl = self.MAINTENANCE_DEFAULT_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds)
        ttl = max(30, min(ttl, self.MAINTENANCE_MAX_TTL_SECONDS))
        self._maintenance_windows[gid] = time.monotonic() + float(ttl)
        return ttl

    def end_maintenance(self, guild_id: int) -> None:
        self._maintenance_windows.pop(int(guild_id), None)

    def is_maintenance_mode(self, guild_id: int) -> bool:
        gid = int(guild_id)
        exp = self._maintenance_windows.get(gid)
        if exp is None:
            return False
        if time.monotonic() >= exp:
            self._maintenance_windows.pop(gid, None)
            return False
        return True

    def get_maintenance_remaining_seconds(self, guild_id: int) -> int:
        gid = int(guild_id)
        exp = self._maintenance_windows.get(gid)
        if exp is None:
            return 0
        rem = int(exp - time.monotonic())
        if rem <= 0:
            self._maintenance_windows.pop(gid, None)
            return 0
        return rem

    def _record_incident(self, guild_id: int, line: str) -> None:
        bucket = self._incident_events.setdefault(int(guild_id), [])
        bucket.append(line)
        if len(bucket) > 50:
            del bucket[:-50]

    async def check_attack_expiry_tick(self) -> list[int]:
        """Detect expired attack-mode windows, notify owner, and emit AI summary."""
        now = time.monotonic()
        expired = [gid for gid, exp in list(self._attack_windows.items()) if now >= exp]
        for gid in expired:
            self._attack_windows.pop(gid, None)
            events = self._incident_events.pop(gid, [])
            cfg = await self.get_config(gid)
            guild = self.bot.get_guild(gid) if self.bot and hasattr(self.bot, "get_guild") else None

            if guild is not None and cfg.get("owner_dm_alerts"):
                await self._send_owner_dm(
                    guild,
                    "Antinuke — Modo ataque finalizado",
                    "La ventana de ataque activo finalizo y el servidor volvio a estado normal.",
                )

            if guild is not None and self.ai is not None and events:
                summary = await self.ai.summarize_incident(
                    getattr(guild, "name", str(gid)),
                    "\n".join(events),
                    guild_id=gid,
                    incident_type="antinuke",
                    lang=self._guild_lang(gid),
                )
                await self._send_log_embed(
                    guild,
                    cfg,
                    sec_embed(
                        title="Antinuke — Resumen post-incidente",
                        description=summary,
                    ),
                )
        return expired

    # ---------- Status Embed ----------

    async def status_embed(
        self,
        guild: Any,
        config: Optional[dict[str, Any]] = None,
    ) -> discord.Embed:
        cfg = config if config is not None else await self.get_config(guild.id)
        enabled_txt = "Activo" if cfg.get("enabled") else "Desactivado"
        attack_active, attack_rem = self.get_attack_mode_state(guild.id)
        maint_rem = self.get_maintenance_remaining_seconds(guild.id)

        logs_id = cfg.get("logs_channel_id")
        alert_id = cfg.get("alert_role_id")
        quarantine_id = cfg.get("quarantine_role_id")

        desc = (
            f"**Estado:** {enabled_txt}\n"
            f"**Perfil:** `{cfg.get('profile', self.DEFAULT_PROFILE)}`\n"
            f"**Castigo global:** `{str(cfg.get('punishment', 'strip')).upper()}`\n"
            f"**Ventana de rafaga:** `{int(self.ACTION_WINDOW_SECONDS)}s` "
            f"(`@everyone/@here`: `>={self.MENTION_EVERYONE_MIN_BURST}` en `{int(self.MENTION_EVERYONE_WINDOW_SECONDS)}s`)\n"
            f"**Logs:** {f'<#{logs_id}>' if logs_id else 'No configurado'}\n"
            f"**Rol alerta:** {f'<@&{alert_id}>' if alert_id else 'No configurado'}\n"
            f"**Rol cuarentena:** {f'<@&{quarantine_id}>' if quarantine_id else 'No configurado'}\n"
            f"**Modo ataque:** {f'ACTIVO ({attack_rem}s)' if attack_active else 'Inactivo'}\n"
            f"**Mantenimiento:** {f'ACTIVO ({maint_rem}s)' if maint_rem > 0 else 'Inactivo'}"
        )

        flags_txt = (
            f"Revertir cambios: **{'ON' if cfg.get('revert', True) else 'OFF'}**\n"
            f"Antibot / Botkick: **{'ON' if cfg.get('botkick', True) else 'OFF'}**\n"
            f"Bots no verificados: **{'ON' if cfg.get('block_unverified_bots', True) else 'OFF'}**\n"
            f"Blacklist global: **{'ON' if cfg.get('global_blacklist', True) else 'OFF'}**\n"
            f"Proteccion nombre: **{'ON' if cfg.get('guild_name_guard', True) else 'OFF'}**\n"
            f"Alertas DM owner: **{'ON' if cfg.get('owner_dm_alerts', False) else 'OFF'}**"
        )

        global_pun = str(cfg.get("punishment", "strip")).upper()
        action_lines: list[str] = []
        for action in AntinukeAction:
            acfg = cfg.get("actions", {}).get(action.value, {})
            st = "ON" if acfg.get("enabled", True) else "OFF"
            lim = int(acfg.get("limit", 1))
            ap = acfg.get("punishment")
            ptxt = str(ap).upper() if ap else f"GLOBAL({global_pun})"
            action_lines.append(f"`[{st}]` `{action.value}` — lim `{lim}` | `{ptxt}`")

        bypass = cfg.get("everyone_bypass", {}) or {}
        bypass_txt = (
            f"Usuarios: `{len(bypass.get('users', []))}` | "
            f"Roles: `{len(bypass.get('roles', []))}` | "
            f"En ataque: `{'ON' if bypass.get('bypass_in_attack') else 'OFF'}`"
        )

        return sec_embed(
            title=f"Antinuke — {getattr(guild, 'name', guild.id)}",
            description=desc,
            fields=[
                ("Opciones", flags_txt, False),
                ("Protecciones", "\n".join(action_lines), False),
                ("Bypass @everyone/@here", bypass_txt, False),
            ],
        )

    # ---------- Internal Enforcement Helpers ----------

    def _bot_id(self) -> Optional[int]:
        user = getattr(self.bot, "user", None)
        return int(user.id) if user is not None and getattr(user, "id", None) is not None else None

    async def _resolve_is_verified_or_safe_bot(
        self,
        guild: Any,
        actor: Any = None,
        *,
        user_id: Optional[int] = None,
    ) -> bool:
        """Reliably determine whether an actor/bot ID is Discord-verified or a known safe bot.

        Checks `SAFE_AUTO_BLACKLIST_IDS`, `public_flags.verified_bot`, guild/bot user caches,
        and falls back to `bot.fetch_user(uid)` when flags are unhydrated on gateway payloads.
        """
        if _is_verified_or_safe_bot(actor):
            return True

        aid = (
            int(user_id)
            if isinstance(user_id, int) and user_id > 0
            else (actor if isinstance(actor, int) else getattr(actor, "id", None))
        )
        if not isinstance(aid, int) or aid <= 0:
            return False
        if aid in SAFE_AUTO_BLACKLIST_IDS:
            return True

        # Explicitly human user objects cannot be verified bots
        if actor is not None and not isinstance(actor, int):
            if getattr(actor, "bot", None) is False:
                return False

        if guild is not None and hasattr(guild, "get_member"):
            cached_member = guild.get_member(aid)
            if cached_member is not None and _is_verified_or_safe_bot(cached_member):
                return True

        if self.bot is not None and hasattr(self.bot, "get_user"):
            cached_user = self.bot.get_user(aid)
            if cached_user is not None and _is_verified_or_safe_bot(cached_user):
                return True

        # Hydrate authoritative public_flags via REST fetch_user when actor is a bot or bare ID
        is_bot_or_id = (
            actor is None
            or isinstance(actor, int)
            or bool(getattr(actor, "bot", False))
            or getattr(actor, "public_flags", None) is None
        )
        if is_bot_or_id and self.bot is not None and hasattr(self.bot, "fetch_user"):
            try:
                fetched = await asyncio.wait_for(self.bot.fetch_user(aid), timeout=2.0)
                if fetched is not None and _is_verified_or_safe_bot(fetched):
                    return True
            except Exception:
                pass

        return False

    async def _is_exempt(self, guild: Any, actor: Any, action: AntinukeAction) -> bool:
        if actor is None:
            return False
        actor_id = actor if isinstance(actor, int) else getattr(actor, "id", None)
        if not actor_id:
            return False
        bot_id = self._bot_id()
        if bot_id is not None and int(actor_id) == bot_id:
            return True
        if getattr(guild, "owner_id", None) is not None and int(actor_id) == int(guild.owner_id):
            return True
        wl_action = ACTION_TO_WHITELIST_PERM.get(action, "all")
        return await self.whitelist.is_whitelisted(
            guild.id,
            actor,
            action=wl_action,
            guild=guild,
            bot_id=bot_id,
        )

    def _has_everyone_bypass(
        self,
        cfg: dict[str, Any],
        user_id: int,
        member: Any,
        attack_mode: bool,
    ) -> bool:
        bypass = cfg.get("everyone_bypass", {}) or {}
        if attack_mode and not bool(bypass.get("bypass_in_attack", False)):
            return False
        if int(user_id) in set(bypass.get("users", [])):
            return True
        bypass_roles = set(bypass.get("roles", []))
        if member is not None and bypass_roles:
            for role in getattr(member, "roles", None) or ():
                rid = role if isinstance(role, int) else getattr(role, "id", None)
                if rid is not None and int(rid) in bypass_roles:
                    return True
        return False

    def resolve_punishment(self, cfg: dict[str, Any], action: AntinukeAction, member: Any = None) -> Punishment:
        global_val = cfg.get("punishment", Punishment.STRIP.value)
        if global_val not in PUNISHMENT_VALUES:
            global_val = Punishment.STRIP.value
        acfg = (cfg.get("actions", {}) or {}).get(action.value, {}) or {}
        action_val = acfg.get("punishment") or global_val
        if action_val not in PUNISHMENT_VALUES:
            action_val = global_val
        pun = Punishment(action_val)
        # Bots have Discord-managed roles that cannot be removed via strip/quarantine;
        # kick a rogue bot that actually breached a nuke threshold when botkick is enabled.
        if member is not None and getattr(member, "bot", False) and pun in (Punishment.QUARANTINE, Punishment.STRIP):
            if cfg.get("botkick", True):
                return Punishment.KICK
        return pun

    async def _get_audit_entry(
        self,
        guild: Any,
        audit_action: AuditLogAction,
        *,
        target_id: Optional[int] = None,
        max_age_seconds: Optional[float] = None,
    ) -> Optional[Any]:
        if guild is None or not hasattr(guild, "audit_logs"):
            return None

        me = getattr(guild, "me", None)
        if me is not None:
            perms = getattr(me, "guild_permissions", None)
            if perms is not None and not (
                getattr(perms, "view_audit_log", True) or getattr(perms, "administrator", False)
            ):
                return None

        max_age = self.AUDIT_MAX_AGE_SECONDS if max_age_seconds is None else float(max_age_seconds)
        now = _utcnow()
        fallback = None

        try:
            async for entry in guild.audit_logs(action=audit_action, limit=self.AUDIT_FETCH_LIMIT):
                created_at = getattr(entry, "created_at", None)
                if isinstance(created_at, datetime):
                    if (now - _to_utc(created_at)).total_seconds() > max_age:
                        continue
                if fallback is None:
                    fallback = entry
                if target_id is None:
                    return entry
                entry_target_id = getattr(getattr(entry, "target", None), "id", None)
                if entry_target_id == target_id:
                    return entry
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return None
        except Exception:
            return None

        return fallback if target_id is None else None

    def _can_punish_member(self, guild: Any, member: Any) -> bool:
        if member is None:
            return False
        if getattr(guild, "owner_id", None) == getattr(member, "id", None):
            return False
        me = getattr(guild, "me", None)
        if me is None:
            return True
        me_top = getattr(me, "top_role", None)
        mem_top = getattr(member, "top_role", None)
        if me_top is not None and mem_top is not None:
            try:
                if mem_top >= me_top:
                    return False
            except TypeError:
                me_pos = getattr(me_top, "position", 0)
                mem_pos = getattr(mem_top, "position", 0)
                if mem_pos >= me_pos:
                    return False
        return True

    async def execute_punishment(
        self,
        guild: Any,
        member: Any,
        action: AntinukeAction,
        punishment: Punishment,
        cfg: Optional[dict[str, Any]] = None,
    ) -> bool:
        if not self._can_punish_member(guild, member):
            return False

        reason = f"Null Antinuke: {action.value}"
        config_doc = cfg if cfg is not None else await self.get_config(guild.id)

        try:
            if punishment == Punishment.BAN:
                await guild.ban(member, reason=reason)
            elif punishment == Punishment.KICK:
                await guild.kick(member, reason=reason)
            elif punishment == Punishment.STRIP:
                await self._strip_roles(guild, member, reason)
            elif punishment == Punishment.QUARANTINE:
                await self._apply_quarantine(guild, member, config_doc, reason)
            else:
                return False
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return False

        # Best-effort DM notification to perpetrator
        if not getattr(member, "bot", False) and hasattr(member, "send"):
            dm = warn_embed(
                (
                    f"Se aplico **{punishment.value.upper()}** en **{getattr(guild, 'name', guild.id)}**.\n"
                    f"Motivo: `{action.value}`"
                ),
                title="Null — Accion de Antinuke",
            )
            localize_embed(self._guild_lang(getattr(guild, "id", None)), dm)
            try:
                await asyncio.wait_for(member.send(embed=dm, allowed_mentions=NO_MENTIONS), timeout=0.8)
            except Exception:
                pass

        return True

    async def _strip_roles(self, guild: Any, member: Any, reason: str) -> None:
        default_role = getattr(guild, "default_role", None)
        default_id = getattr(default_role, "id", None)
        roles_to_remove = [
            r
            for r in (getattr(member, "roles", None) or ())
            if r is not default_role and getattr(r, "id", None) != default_id and not getattr(r, "managed", False)
        ]
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason=reason)

    async def _apply_quarantine(
        self,
        guild: Any,
        member: Any,
        cfg: dict[str, Any],
        reason: str,
    ) -> None:
        q_role_id = cfg.get("quarantine_role_id")
        q_role = guild.get_role(int(q_role_id)) if q_role_id else None
        if q_role is None:
            await self._strip_roles(guild, member, f"{reason} (fallback strip)")
            return

        default_role = getattr(guild, "default_role", None)
        default_id = getattr(default_role, "id", None)
        previous_roles = [
            int(r.id)
            for r in (getattr(member, "roles", None) or ())
            if r is not default_role and getattr(r, "id", None) not in (default_id, q_role.id)
        ]

        await self.db.quarantine.update_one(
            {"guild_id": int(guild.id), "user_id": int(member.id)},
            {
                "$set": {
                    "guild_id": int(guild.id),
                    "user_id": int(member.id),
                    "previous_roles": previous_roles,
                    "moderator_id": self._bot_id(),
                    "reason": reason,
                    "source": "antinuke",
                    "timestamp": _utcnow(),
                }
            },
            upsert=True,
        )

        if hasattr(member, "edit"):
            await member.edit(roles=[q_role], reason=reason)
        else:
            await self._strip_roles(guild, member, reason)
            await member.add_roles(q_role, reason=reason)

    def _guild_lang(self, guild_id: Optional[int]) -> str:
        if not guild_id:
            return "es"
        store = getattr(getattr(self.bot, "service", None), "store", None)
        fn = getattr(store, "guild_language", None)
        if callable(fn):
            try:
                return normalize_lang(fn(int(guild_id)))
            except Exception:
                return "es"
        return "es"

    async def _send_log_embed(
        self,
        guild: Any,
        cfg: dict[str, Any],
        embed: discord.Embed,
        *,
        include_alert_role: bool = False,
    ) -> None:
        logs_id = cfg.get("logs_channel_id")
        if not logs_id:
            return
        channel = guild.get_channel(int(logs_id)) if hasattr(guild, "get_channel") else None
        if channel is None:
            return
        content = None
        mentions = NO_MENTIONS
        if include_alert_role and cfg.get("alert_role_id"):
            alert_rid = int(cfg["alert_role_id"])
            content = f"<@&{alert_rid}>"
            mentions = discord.AllowedMentions(
                everyone=False,
                users=False,
                roles=[discord.Object(id=alert_rid)],
            )
        localize_embed(self._guild_lang(getattr(guild, "id", None)), embed)
        try:
            await channel.send(content=content, embed=embed, allowed_mentions=mentions)
        except Exception:
            pass

    async def send_global_security_log(self, embed: discord.Embed) -> bool:
        """Envía telemetría y alertas de Blacklist Global / auto-detección a #logs del server de pruebas."""
        if self.bot is None:
            return False
        for cid in (GLOBAL_SECURITY_LOG_CHANNEL_ID, GLOBAL_SECURITY_LOG_FALLBACK_CHANNEL_ID):
            if not cid:
                continue
            ch = self.bot.get_channel(cid) if hasattr(self.bot, "get_channel") else None
            if ch is None and hasattr(self.bot, "fetch_channel"):
                try:
                    ch = await self.bot.fetch_channel(cid)
                except Exception:
                    ch = None
            if ch is not None and hasattr(ch, "send"):
                try:
                    await ch.send(embed=embed, allowed_mentions=NO_MENTIONS)
                    return True
                except Exception:
                    continue
        return False

    async def _auto_blacklist_and_report(
        self,
        *,
        target_id: int,
        name: str,
        kind: str,
        reason: str,
        guild: Any,
        cfg: Optional[dict[str, Any]] = None,
        extra_fields: Optional[list[tuple[str, str, bool]]] = None,
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        """Auto-añade un bot o User App maliciosa desconocida a la Blacklist Global y reporta al server de pruebas."""
        tid = int(target_id or 0)
        bot_id = self._bot_id()
        if tid <= 0 or (bot_id is not None and tid == bot_id):
            return False, None

        gname = str(getattr(guild, "name", "") or getattr(guild, "id", "Desconocido"))
        gid = int(getattr(guild, "id", 0) or 0)
        newly_added, doc = await self.db.auto_add_global_blacklist(
            tid,
            name=name or f"{kind} {tid}",
            reason=reason,
            kind=kind,
            source_guild_id=gid or None,
            source_guild_name=gname,
        )
        if not newly_added:
            return False, doc

        fields: list[tuple[str, str, bool]] = [
            ("Objetivo", f"**{name or tid}** (`{tid}`)", True),
            ("Tipo", f"`{kind}`", True),
            ("Servidor origen", f"{gname} (`{gid}`)", True),
            ("Motivo", reason[:500], False),
        ]
        if extra_fields:
            fields.extend(extra_fields)
        fields.append(
            (
                "Revertir (si fue falso positivo)",
                f"`/antinuke blacklist accion:quitar bot_id:{tid}`",
                False,
            )
        )
        global_embed = warn_embed(
            "Se detectó una nueva amenaza desconocida y se añadió automáticamente a la **Blacklist Global** de Null.",
            title="Blacklist Global — Nueva amenaza auto-añadida",
        )
        for fname, fval, finline in fields:
            global_embed.add_field(name=fname, value=fval, inline=finline)

        await self.send_global_security_log(global_embed)
        if cfg is not None and guild is not None:
            await self._send_log_embed(guild, cfg, global_embed, include_alert_role=True)
        return True, doc

    async def _send_owner_dm(self, guild: Any, title: str, description: str) -> None:
        owner = getattr(guild, "owner", None)
        owner_id = getattr(guild, "owner_id", None)
        if owner is None and owner_id is not None and hasattr(guild, "get_member"):
            owner = guild.get_member(owner_id)
        if owner is None and owner_id is not None and self.bot and hasattr(self.bot, "fetch_user"):
            try:
                owner = await self.bot.fetch_user(owner_id)
            except Exception:
                owner = None
        if owner is None or not hasattr(owner, "send"):
            return

        embed = warn_embed(
            description,
            title=title,
        )
        embed.add_field(
            name="Servidor",
            value=f"{getattr(guild, 'name', guild.id)} (`{guild.id}`)",
            inline=False,
        )
        localize_embed(self._guild_lang(getattr(guild, "id", None)), embed)
        try:
            await owner.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except Exception:
            pass

    async def _log_enforcement(
        self,
        guild: Any,
        cfg: dict[str, Any],
        actor: Any,
        action: AntinukeAction,
        punishment: str,
        success: bool,
        *,
        count: int,
        limit: int,
    ) -> None:
        actor_id = getattr(actor, "id", 0)
        actor_name = str(actor)

        await self.db.antinuke_logs.insert_one(
            {
                "guild_id": int(guild.id),
                "actor_id": int(actor_id),
                "actor_name": actor_name,
                "action": action.value,
                "punishment": punishment,
                "success": bool(success),
                "count": int(count),
                "limit": int(limit),
                "timestamp": _utcnow(),
            }
        )

        self._record_incident(
            guild.id,
            f"Actor {actor_name} ({actor_id}) | accion={action.value} ({count}/{limit}) | castigo={punishment} ({'OK' if success else 'FALLO'})",
        )

        status_text = "Accion ejecutada" if success else "No se pudo aplicar el castigo"
        embed = sec_embed(
            title="Antinuke Activado",
            description=f"Se detecto actividad no autorizada en **{getattr(guild, 'name', guild.id)}**.",
            fields=[
                ("Actor", f"{actor_name} (`{actor_id}`)", True),
                ("Accion", f"`{action.value}` ({count}/{limit})", True),
                ("Castigo", f"`{punishment.upper()}`", True),
                ("Estado", status_text, False),
            ],
        )
        await self._send_log_embed(guild, cfg, embed, include_alert_role=True)

        if cfg.get("owner_dm_alerts"):
            await self._send_owner_dm(
                guild,
                "Antinuke — Evento critico",
                (
                    f"Actor: **{actor_name}** (`{actor_id}`)\n"
                    f"Accion: `{action.value}` ({count}/{limit})\n"
                    f"Castigo: `{punishment.upper()}` — {status_text}"
                ),
            )

    async def check_and_punish(
        self,
        guild: Any,
        user_id: int,
        action: AntinukeAction,
        *,
        actor_obj: Any = None,
        force_trigger: bool = False,
    ) -> bool:
        """Evaluate threshold for (guild, user_id, action) and punish if breached."""
        if self.is_maintenance_mode(guild.id):
            return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        action_cfg = (cfg.get("actions", {}) or {}).get(action.value, {}) or {}
        if not action_cfg.get("enabled", False) and not force_trigger:
            return False

        member = actor_obj
        if member is None and hasattr(guild, "get_member"):
            member = guild.get_member(int(user_id))
        actor_ref = member if member is not None else int(user_id)

        if await self._is_exempt(guild, actor_ref, action):
            return False

        # Proteger bots verificados / conocidos (Logger, MEE6, Nekotina, Carl-bot, Ticket Tool, etc.) de falsos positivos:
        # crear un rol, crear un canal, crear un webhook, borrar un ticket o editar canales normales NO debe expulsarlos ni blacklistearlos.
        # Solo se actúa si están en la Blacklist Global explícitamente, si cometen escalación/raid (force_trigger),
        # o si cometen una ráfaga catastrófica (>= 5 borrados/bans/kicks en 15s).
        is_verified_safe = await self._resolve_is_verified_or_safe_bot(
            guild,
            member if member is not None else actor_ref,
            user_id=int(user_id),
        )
        if is_verified_safe and not await self.db.is_globally_blacklisted(int(user_id)):
            if not force_trigger:
                if action not in _VERIFIED_BOT_CATASTROPHIC_ACTIONS:
                    return False
                cat_count = await self.cache.increment_action_count(
                    int(guild.id),
                    int(user_id),
                    f"verified_cat:{action.value}",
                    window_seconds=VERIFIED_BOT_CATASTROPHIC_WINDOW_SECONDS,
                )
                if cat_count < VERIFIED_BOT_CATASTROPHIC_THRESHOLD:
                    return False

        key = (int(guild.id), int(user_id), action.value)
        lock = self._punish_locks.setdefault(key, asyncio.Lock())

        async with lock:
            now_mono = time.monotonic()
            recent = self._recent_punishments.get(key)
            if recent is not None and (now_mono - recent) < self.PUNISHMENT_DEBOUNCE_SECONDS:
                return False

            limit = max(1, int(action_cfg.get("limit", 1)))
            effective_limit = 1 if (force_trigger or self.is_attack_mode(guild.id)) else limit
            count = await self.cache.increment_action_count(
                int(guild.id),
                int(user_id),
                action.value,
                window_seconds=self.ACTION_WINDOW_SECONDS,
            )

            if not force_trigger and count < effective_limit:
                return False

            if action != AntinukeAction.MENTION_EVERYONE:
                newly_activated = self.activate_attack_mode(
                    guild.id,
                    reason=f"{action.value} por {user_id}",
                )
                if newly_activated and cfg.get("owner_dm_alerts"):
                    await self._send_owner_dm(
                        guild,
                        "Antinuke — Modo ataque activado",
                        f"Actividad de nuke detectada (`{action.value}`) por <@{user_id}> (`{user_id}`).",
                    )

            self._recent_punishments[key] = now_mono
            punishment = self.resolve_punishment(cfg, action, member)
            success = False
            if member is not None:
                success = await self.execute_punishment(guild, member, action, punishment, cfg)

            await self._log_enforcement(
                guild,
                cfg,
                member if member is not None else f"<@{user_id}>",
                action,
                punishment.value,
                success,
                count=count,
                limit=effective_limit,
            )

            # Auto-blacklist strictly reserved for unverified bots that actually commit a verified
            # destructive nuke burst (e.g. >= 3 channel/role deletions, mass bans, or raid-named nuke).
            # Verified/known bots (Logger, MEE6, Nekotina, etc.) are NEVER auto-blacklisted.
            if (
                member is not None
                and getattr(member, "bot", False)
                and cfg.get("global_blacklist", True)
                and action in _AUTO_BLACKLIST_NUKE_ACTIONS
            ):
                if is_verified_safe:
                    review_embed = warn_embed(
                        (
                            f"El bot verificado **{member}** (`{user_id}`) disparó una protección crítica (`{action.value}`) en "
                            f"**{getattr(guild, 'name', guild.id)}** (`{guild.id}`).\n"
                            "No se añadió automáticamente a la Blacklist Global por estar verificado (revisión manual)."
                        ),
                        title="Antinuke — Revisión manual (bot verificado)",
                    )
                    await self.send_global_security_log(review_embed)
                elif count >= AUTO_BLACKLIST_MIN_BURST or force_trigger:
                    await self._auto_blacklist_and_report(
                        target_id=int(user_id),
                        name=str(getattr(member, "name", member)),
                        kind="bot",
                        reason=f"Auto-blacklist: ráfaga destructiva verificada `{action.value}` ({count}/{effective_limit})",
                        guild=guild,
                        cfg=cfg,
                        extra_fields=[("Castigo aplicado", f"`{punishment.value.upper()}`", True)],
                    )
            return success

    # ---------- Best-effort Reversion Helpers ----------

    async def _restore_deleted_channel(self, channel: Any) -> Optional[Any]:
        guild = getattr(channel, "guild", None)
        if guild is None:
            return None
        kind = _channel_kind(channel)
        name = str(getattr(channel, "name", "restored-channel"))
        overwrites = _build_overwrites(guild, _serialize_overwrites(channel))
        category = getattr(channel, "category", None)
        if category is None and getattr(channel, "category_id", None) is not None and hasattr(guild, "get_channel"):
            maybe_cat = guild.get_channel(channel.category_id)
            if maybe_cat is not None and _channel_kind(maybe_cat) == "category":
                category = maybe_cat
        reason = "Null Antinuke: restauracion de canal eliminado"
        try:
            if kind == "category":
                return await guild.create_category(name=name, overwrites=overwrites, reason=reason)
            if kind == "voice":
                return await guild.create_voice_channel(
                    name=name,
                    category=category,
                    bitrate=int(getattr(channel, "bitrate", 64000) or 64000),
                    user_limit=int(getattr(channel, "user_limit", 0) or 0),
                    overwrites=overwrites,
                    reason=reason,
                )
            if kind == "stage_voice" and hasattr(guild, "create_stage_channel"):
                return await guild.create_stage_channel(
                    name=name,
                    category=category,
                    overwrites=overwrites,
                    reason=reason,
                )
            if kind == "forum" and hasattr(guild, "create_forum"):
                return await guild.create_forum(
                    name=name,
                    category=category,
                    nsfw=bool(getattr(channel, "nsfw", False)),
                    slowmode_delay=int(getattr(channel, "slowmode_delay", 0) or 0),
                    overwrites=overwrites,
                    reason=reason,
                )
            return await guild.create_text_channel(
                name=name,
                category=category,
                topic=getattr(channel, "topic", None),
                nsfw=bool(getattr(channel, "nsfw", False)),
                slowmode_delay=int(getattr(channel, "slowmode_delay", 0) or 0),
                overwrites=overwrites,
                reason=reason,
            )
        except Exception:
            return None

    async def _restore_deleted_role(self, role: Any) -> Optional[Any]:
        guild = getattr(role, "guild", None)
        if guild is None:
            return None
        perms_obj = getattr(role, "permissions", None)
        perms_val = int(getattr(perms_obj, "value", 0) or 0)
        color_obj = getattr(role, "color", None)
        color_val = int(getattr(color_obj, "value", 0) or 0)
        try:
            return await guild.create_role(
                name=str(getattr(role, "name", "restored-role")),
                permissions=discord.Permissions(perms_val),
                color=discord.Color(color_val),
                hoist=bool(getattr(role, "hoist", False)),
                mentionable=bool(getattr(role, "mentionable", False)),
                reason="Null Antinuke: restauracion de rol eliminado",
            )
        except Exception:
            return None

    async def _delete_webhook_by_id(self, channel: Any, webhook_id: int, reason: str) -> bool:
        if channel is None or not hasattr(channel, "webhooks"):
            parent = getattr(channel, "parent", None)
            channel = parent if parent is not None and hasattr(parent, "webhooks") else None
        if channel is None:
            return False
        try:
            hooks = await channel.webhooks()
            for hook in hooks:
                if getattr(hook, "id", None) == webhook_id:
                    await hook.delete(reason=reason)
                    return True
        except Exception:
            pass
        return False

    async def _revert_role(
        self,
        role: Any,
        orig_name: str,
        orig_perms_val: int,
        reason: str,
    ) -> bool:
        rid = getattr(role, "id", None)
        if rid is None or not hasattr(role, "edit"):
            return False
        is_def = False
        is_def_fn = getattr(role, "is_default", None)
        if callable(is_def_fn):
            try:
                is_def = bool(is_def_fn())
            except Exception:
                is_def = False
        try:
            self._role_revert_guard[int(rid)] = (
                str(orig_name),
                int(orig_perms_val),
                time.monotonic() + 12.0,
            )
            kwargs: dict[str, Any] = {
                "permissions": discord.Permissions(int(orig_perms_val)),
                "reason": reason,
            }
            if not is_def:
                kwargs["name"] = str(orig_name)
            await role.edit(**kwargs)
            return True
        except Exception:
            self._role_revert_guard.pop(int(rid), None)
            return False

    async def _delete_integration_by_id(
        self,
        guild: Any,
        integration_id: Optional[int],
        app_id: Optional[int],
        reason: str,
    ) -> bool:
        if guild is None or not hasattr(guild, "integrations"):
            return False
        try:
            integrations = await guild.integrations()
            for integ in integrations:
                iid = getattr(integ, "id", None)
                iapp = getattr(getattr(integ, "application", None), "id", None)
                if (integration_id is not None and iid == integration_id) or (
                    app_id is not None and iapp == app_id
                ):
                    if hasattr(integ, "delete"):
                        await integ.delete(reason=reason)
                        return True
        except Exception:
            pass
        return False

    async def _find_global_blacklist_match(self, candidate_ids: list[int]) -> Optional[dict[str, Any]]:
        seen: set[int] = set()
        for raw_id in candidate_ids:
            try:
                tid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if tid <= 0 or tid in seen:
                continue
            seen.add(tid)
            entry = await self.db.get_global_blacklist_entry(tid)
            if entry is not None:
                return entry
        return None

    # ---------- Async Event Handlers ----------

    async def on_member_ban(self, guild: Any, user: Any) -> bool:
        entry = await self._get_audit_entry(guild, AuditLogAction.ban, target_id=getattr(user, "id", None))
        if not entry or not getattr(entry, "user", None):
            return False
        return await self.check_and_punish(guild, entry.user.id, AntinukeAction.BAN_MEMBERS)

    async def on_member_remove(self, member: Any) -> bool:
        guild = member.guild
        entry = await self._get_audit_entry(
            guild,
            AuditLogAction.kick,
            target_id=member.id,
            max_age_seconds=8.0,
        )
        if not entry or not getattr(entry, "user", None):
            return False
        return await self.check_and_punish(guild, entry.user.id, AntinukeAction.KICK_MEMBERS)

    async def on_member_join(self, member: Any) -> bool:
        """Antibot + Global Blacklist + Unverified bot protection on member join."""
        guild = member.guild
        if self.is_maintenance_mode(guild.id):
            return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        # 1. Global Blacklist (always ban known raid/nuke bots & accounts even if botkick is off)
        if cfg.get("global_blacklist", True):
            bl_entry = await self.db.get_global_blacklist_entry(getattr(member, "id", 0))
            if bl_entry is not None:
                bl_name = str(bl_entry.get("name") or getattr(member, "name", member.id))
                bl_reason = str(bl_entry.get("reason") or "Bot/cuenta en Blacklist Global")
                ban_reason = f"Null Blacklist Global: {bl_name} — {bl_reason}"
                neutralized = False
                try:
                    await guild.ban(member, reason=ban_reason)
                    neutralized = True
                except Exception:
                    try:
                        await member.kick(reason=ban_reason)
                        neutralized = True
                    except Exception:
                        neutralized = False

                inviter_txt = "Desconocido"
                if getattr(member, "bot", False):
                    entry = await self._get_audit_entry(
                        guild,
                        AuditLogAction.bot_add,
                        target_id=member.id,
                        max_age_seconds=20.0,
                    )
                    if entry is not None and getattr(entry, "user", None):
                        adder_id = int(entry.user.id)
                        inviter_txt = f"{entry.user} (`{adder_id}`)"
                        adder = guild.get_member(adder_id) if hasattr(guild, "get_member") else None
                        if adder_id != getattr(guild, "owner_id", None) and adder_id != self._bot_id():
                            await self.check_and_punish(
                                guild,
                                adder_id,
                                AntinukeAction.ADD_BOT,
                                actor_obj=adder,
                                force_trigger=True,
                            )

                embed = warn_embed(
                    (
                        f"Se detectó y neutralizó a **{bl_name}** (`{member.id}`) desde la **Blacklist Global**.\n"
                        f"Motivo: {bl_reason}\n"
                        f"Invitado por: {inviter_txt}\n"
                        f"Estado: {'Baneado/Expulsado' if neutralized else 'Sin permisos para banear'}"
                    ),
                    title="Antinuke — Blacklist Global Activada",
                )
                await self._send_log_embed(guild, cfg, embed, include_alert_role=True)
                global_hit_embed = warn_embed(
                    (
                        f"**Bot/cuenta bloqueada al entrar:** **{bl_name}** (`{member.id}`)\n"
                        f"**Servidor:** {getattr(guild, 'name', guild.id)} (`{guild.id}`)\n"
                        f"**Invitado por:** {inviter_txt}\n"
                        f"**Motivo:** {bl_reason}\n"
                        f"**Estado:** {'Baneado/Expulsado' if neutralized else 'Sin permisos'}"
                    ),
                    title="Blacklist Global — Bloqueo al entrar",
                )
                await self.send_global_security_log(global_hit_embed)
                if cfg.get("owner_dm_alerts"):
                    await self._send_owner_dm(
                        guild,
                        "Antinuke — Bot en Blacklist Global bloqueado",
                        f"**{bl_name}** (`{member.id}`) intentó entrar al servidor ({bl_reason}). Invitador: {inviter_txt}.",
                    )
                return True

        if not getattr(member, "bot", False):
            return False

        # 2. Verified / Known Legitimate Bots (Logger, MEE6, Carl-bot, Dyno, Nekotina, etc.):
        # NEVER kick verified bots, NEVER ban/punish the human inviter, NEVER auto-blacklist!
        is_verified_safe = await self._resolve_is_verified_or_safe_bot(
            guild,
            member,
            user_id=int(getattr(member, "id", 0) or 0),
        )
        if is_verified_safe:
            return False

        action_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.ADD_BOT.value, {}) or {}
        block_unverified = bool(cfg.get("block_unverified_bots", True))
        should_kick_unverified = block_unverified or (
            bool(cfg.get("botkick", True)) and bool(action_cfg.get("enabled", False))
        )
        if not should_kick_unverified:
            return False

        if await self._is_exempt(guild, member, AntinukeAction.ADD_BOT):
            return False

        entry = await self._get_audit_entry(
            guild,
            AuditLogAction.bot_add,
            target_id=member.id,
            max_age_seconds=20.0,
        )
        inviter_txt = "Desconocido"
        if entry is not None and getattr(entry, "user", None):
            adder_id = int(entry.user.id)
            inviter_txt = f"{entry.user} (`{adder_id}`)"
            adder = guild.get_member(adder_id) if hasattr(guild, "get_member") else None
            if await self._is_exempt(guild, adder if adder is not None else adder_id, AntinukeAction.ADD_BOT):
                return False

        # Unknown unverified (non-blacklisted) bot:
        # NEVER ban/kick the human inviter and NEVER auto-blacklist the bot just for joining!
        # At most kick the unverified bot itself and send a friendly alert explaining how to whitelist it.
        kick_reason = (
            "Null Antinuke: bot no verificado expulsado preventivamente "
            "(el dueño puede autorizarlo con /whitelist otorgar)"
        )
        bot_kicked = False
        try:
            await member.kick(reason=kick_reason)
            bot_kicked = True
        except Exception:
            bot_kicked = False

        if bot_kicked:
            await self._notify_unverified_bot_blocked(
                guild,
                cfg,
                member,
                inviter_txt=inviter_txt,
            )
        return bot_kicked

    async def _notify_unverified_bot_blocked(
        self,
        guild: Any,
        cfg: dict[str, Any],
        member: Any,
        *,
        inviter_txt: str,
    ) -> None:
        """Send a friendly log/DM alert when an unverified bot is kicked (without punishing the inviter)."""
        bot_name = str(getattr(member, "name", member))
        bot_id = int(getattr(member, "id", 0) or 0)
        description = (
            f"Se expulsó preventivamente al bot no verificado **{bot_name}** (`{bot_id}`).\n"
            "El usuario que lo invitó **no** fue sancionado y el bot **no** fue añadido a la Blacklist Global.\n\n"
            f"Si este bot es de confianza, el dueño del servidor puede autorizarlo con:\n"
            f"• `/whitelist otorgar usuario:{bot_id} permisos:bot_add`\n"
            "• O desactivar el bloqueo con `/antinuke bots_no_verificados activo:False`"
        )
        obs_embed = sec_embed(
            title="Antinuke — Bot no verificado expulsado",
            description=description,
            fields=[
                ("Bot", f"**{bot_name}** (`{bot_id}`)", True),
                ("Invitado por", inviter_txt, True),
            ],
        )
        await self._send_log_embed(guild, cfg, obs_embed, include_alert_role=False)
        if cfg.get("owner_dm_alerts"):
            await self._send_owner_dm(
                guild,
                "Antinuke — Bot no verificado expulsado",
                description,
            )

    async def on_member_update(self, before: Any, after: Any) -> bool:
        """Detect mass member timeouts (silenciamiento masivo) and revert on attack."""
        guild = getattr(after, "guild", None) or getattr(before, "guild", None)
        if guild is None:
            return False
        if self.is_maintenance_mode(guild.id):
            return False

        before_until = getattr(before, "timed_out_until", None)
        after_until = getattr(after, "timed_out_until", None)
        if after_until is None or after_until == before_until:
            return False
        if isinstance(after_until, datetime) and _to_utc(after_until) <= _utcnow():
            return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        target_id = int(getattr(after, "id", 0) or 0)
        entry = await self._get_audit_entry(
            guild,
            AuditLogAction.member_update,
            target_id=target_id,
            max_age_seconds=10.0,
        )
        if not entry or not getattr(entry, "user", None):
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.TIMEOUT_MEMBERS):
            return False

        actor_id = int(entry.user.id)
        now_mono = time.monotonic()
        burst_key = (int(guild.id), actor_id)
        burst = [
            item
            for item in self._recent_timeouts.get(burst_key, [])
            if (now_mono - item[1]) <= self.ACTION_WINDOW_SECONDS
        ]
        if all(item[0] != target_id for item in burst):
            burst.append((target_id, now_mono))
        self._recent_timeouts[burst_key] = burst

        punished = await self.check_and_punish(
            guild,
            actor_id,
            AntinukeAction.TIMEOUT_MEMBERS,
        )
        if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
            victims = self._recent_timeouts.pop(burst_key, [(target_id, now_mono)])
            for vid, _ts in victims:
                victim = after if vid == target_id else (
                    guild.get_member(vid) if hasattr(guild, "get_member") else None
                )
                if victim is not None and hasattr(victim, "timeout"):
                    try:
                        await victim.timeout(
                            None,
                            reason="Null Antinuke: revirtiendo silenciamiento masivo",
                        )
                    except Exception:
                        pass
        return punished

    async def on_guild_channel_create(self, channel: Any) -> bool:
        guild = channel.guild
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        ch_name = str(getattr(channel, "name", "") or "")
        raid_name = is_raid_channel_name(ch_name)

        entry = await self._get_audit_entry(guild, AuditLogAction.channel_create, target_id=channel.id)
        if not entry or not getattr(entry, "user", None):
            if (self.is_attack_mode(guild.id) or raid_name) and cfg.get("revert", True):
                try:
                    await channel.delete(reason="Null Antinuke: revirtiendo canal malicioso/en modo ataque")
                    return True
                except Exception:
                    return False
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.CREATE_CHANNELS):
            return False

        punished = await self.check_and_punish(
            guild,
            entry.user.id,
            AntinukeAction.CREATE_CHANNELS,
            actor_obj=guild.get_member(entry.user.id) if hasattr(guild, "get_member") else entry.user,
            force_trigger=raid_name,
        )
        actor_member = guild.get_member(entry.user.id) if hasattr(guild, "get_member") else entry.user
        if cfg.get("revert", True) and (
            punished or raid_name or (self.is_attack_mode(guild.id) and not _is_verified_or_safe_bot(actor_member))
        ):
            try:
                await channel.delete(reason="Null Antinuke: revirtiendo canal malicioso")
            except Exception:
                pass
        return punished or raid_name

    async def _revert_channel_name(self, channel: Any, original_name: str, reason: str) -> bool:
        cid = getattr(channel, "id", None)
        if cid is None or not hasattr(channel, "edit"):
            return False
        try:
            self._channel_name_revert_guard[int(cid)] = (str(original_name), time.monotonic() + 12.0)
            await channel.edit(name=str(original_name), reason=reason)
            return True
        except Exception:
            self._channel_name_revert_guard.pop(int(cid), None)
            return False

    async def on_guild_channel_update(self, before: Any, after: Any) -> bool:
        """Detecta cambios de nombre maliciosos (raided/fucked/nuked) o renombrados rápidos en canales/voz."""
        before_name = str(getattr(before, "name", "") or "")
        after_name = str(getattr(after, "name", "") or "")
        if not after_name or before_name == after_name:
            return False

        guild = getattr(after, "guild", None) or getattr(before, "guild", None)
        if guild is None:
            return False
        if self.is_maintenance_mode(guild.id):
            return False

        cid = int(getattr(after, "id", 0) or 0)
        guard = self._channel_name_revert_guard.get(cid)
        if guard is not None:
            expected_name, expires_at = guard
            if time.monotonic() < expires_at and after_name == expected_name:
                self._channel_name_revert_guard.pop(cid, None)
                return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        raid_name = is_raid_channel_name(after_name) and not is_raid_channel_name(before_name)
        entry = await self._get_audit_entry(guild, AuditLogAction.channel_update, target_id=cid)

        if not entry or not getattr(entry, "user", None):
            if (raid_name or self.is_attack_mode(guild.id)) and cfg.get("revert", True):
                reverted = await self._revert_channel_name(
                    after,
                    before_name,
                    "Null Antinuke: revirtiendo nombre de canal malicioso",
                )
                if reverted:
                    embed = sec_embed(
                        title="Antinuke — Nombre de canal revertido",
                        description=(
                            f"Se restauró `{before_name}` tras un renombrado sospechoso a `{after_name}`."
                        ),
                    )
                    await self._send_log_embed(guild, cfg, embed, include_alert_role=True)
                return reverted
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.UPDATE_CHANNELS):
            return False

        actor_id = int(entry.user.id)
        now_mono = time.monotonic()
        burst_key = (int(guild.id), actor_id)
        burst = [
            item
            for item in self._recent_channel_renames.get(burst_key, [])
            if (now_mono - item[2]) <= self.ACTION_WINDOW_SECONDS
        ]
        # Conserva el primer nombre original visto por cada canal en la ráfaga
        if all(item[0] != cid for item in burst):
            burst.append((cid, before_name, now_mono))
        self._recent_channel_renames[burst_key] = burst

        punished = await self.check_and_punish(
            guild,
            actor_id,
            AntinukeAction.UPDATE_CHANNELS,
            force_trigger=raid_name,
        )
        should_revert = cfg.get("revert", True) and (
            punished or raid_name or self.is_attack_mode(guild.id)
        )
        reverted_any = False
        if should_revert:
            # Revertir el canal actual y todos los renombrados en la misma ráfaga
            to_revert = self._recent_channel_renames.pop(burst_key, [(cid, before_name, now_mono)])
            seen_ids: set[int] = set()
            for r_cid, orig_name, _ts in to_revert:
                if r_cid in seen_ids:
                    continue
                seen_ids.add(r_cid)
                target_ch = (
                    after
                    if r_cid == cid
                    else (guild.get_channel(r_cid) if hasattr(guild, "get_channel") else None)
                )
                if target_ch is not None and str(getattr(target_ch, "name", "")) != orig_name:
                    ok = await self._revert_channel_name(
                        target_ch,
                        orig_name,
                        "Null Antinuke: revirtiendo renombrado masivo/raid de canal",
                    )
                    reverted_any = reverted_any or ok
            if not punished and raid_name and reverted_any:
                embed = sec_embed(
                    title="Antinuke — Renombrado de raid detenido",
                    description=(
                        f"Actor: **{entry.user}** (`{actor_id}`)\n"
                        f"Canal restaurado a `{before_name}` (intentó renombrar a `{after_name}`)."
                    ),
                )
                await self._send_log_embed(guild, cfg, embed, include_alert_role=True)

        return punished or reverted_any

    async def on_guild_channel_delete(self, channel: Any) -> bool:
        guild = channel.guild
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        entry = await self._get_audit_entry(guild, AuditLogAction.channel_delete, target_id=channel.id)
        if not entry or not getattr(entry, "user", None):
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.DELETE_CHANNELS):
            return False

        punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.DELETE_CHANNELS)
        if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
            await self._restore_deleted_channel(channel)
        return punished

    async def on_guild_role_create(self, role: Any) -> bool:
        guild = role.guild
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        # Only force-trigger immediately on actual Administrator role creation (not regular Mod roles
        # with kick_members/manage_channels, which follow the normal multi-action burst threshold).
        has_admin = bool(getattr(getattr(role, "permissions", None), "administrator", False))
        is_admin_role = has_admin

        entry = await self._get_audit_entry(guild, AuditLogAction.role_create, target_id=role.id)
        if not entry or not getattr(entry, "user", None):
            if (self.is_attack_mode(guild.id) or is_admin_role) and cfg.get("revert", True):
                try:
                    await role.delete(
                        reason="Null Antinuke: revirtiendo rol admin/peligroso o en modo ataque"
                    )
                    return True
                except Exception:
                    return False
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.CREATE_ROLES):
            return False

        actor_member = guild.get_member(entry.user.id) if hasattr(guild, "get_member") else entry.user
        is_verified_actor = await self._resolve_is_verified_or_safe_bot(
            guild,
            actor_member,
            user_id=int(entry.user.id),
        )

        punished = await self.check_and_punish(
            guild,
            entry.user.id,
            AntinukeAction.CREATE_ROLES,
            actor_obj=actor_member,
            force_trigger=is_admin_role,
        )
        if cfg.get("revert", True) and (
            punished or is_admin_role or (self.is_attack_mode(guild.id) and not is_verified_actor)
        ):
            try:
                await role.delete(
                    reason=(
                        "Null Antinuke: rol admin no autorizado (administrator)"
                        if is_admin_role
                        else "Null Antinuke: revirtiendo rol malicioso"
                    )
                )
            except Exception:
                pass
        return punished or is_admin_role

    async def on_guild_role_update(self, before: Any, after: Any) -> bool:
        """Detect unauthorized role permission escalation or mass role edits and revert them."""
        guild = getattr(after, "guild", None) or getattr(before, "guild", None)
        if guild is None:
            return False
        if self.is_maintenance_mode(guild.id):
            return False

        before_name = str(getattr(before, "name", "") or "")
        after_name = str(getattr(after, "name", "") or "")
        before_perms_val = int(getattr(getattr(before, "permissions", None), "value", 0) or 0)
        after_perms_val = int(getattr(getattr(after, "permissions", None), "value", 0) or 0)
        changed = (
            before_name != after_name
            or before_perms_val != after_perms_val
            or getattr(before, "color", None) != getattr(after, "color", None)
            or bool(getattr(before, "hoist", False)) != bool(getattr(after, "hoist", False))
            or bool(getattr(before, "mentionable", False)) != bool(getattr(after, "mentionable", False))
        )
        if not changed:
            return False

        rid = int(getattr(after, "id", 0) or 0)
        guard = self._role_revert_guard.get(rid)
        if guard is not None:
            exp_name, exp_perms, expires_at = guard
            if time.monotonic() < expires_at and after_name == exp_name and after_perms_val == exp_perms:
                self._role_revert_guard.pop(rid, None)
                return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        added_dangerous = _added_dangerous_role_perms(before, after)
        is_default_role = False
        is_def_fn = getattr(after, "is_default", None)
        if callable(is_def_fn):
            try:
                is_default_role = bool(is_def_fn())
            except Exception:
                is_default_role = False
        # Only force-trigger immediately on actual Administrator escalation or dangerous perms added to @everyone;
        # normal single role edits (e.g. granting kick/manage_channels to a Mod role) follow the burst threshold.
        escalated = ("administrator" in added_dangerous) or (is_default_role and bool(added_dangerous))
        raid_name = is_raid_channel_name(after_name) and not is_raid_channel_name(before_name)

        entry = await self._get_audit_entry(guild, AuditLogAction.role_update, target_id=rid)
        if not entry or not getattr(entry, "user", None):
            if (escalated or raid_name or self.is_attack_mode(guild.id)) and cfg.get("revert", True):
                reverted = await self._revert_role(
                    after,
                    before_name,
                    before_perms_val,
                    "Null Antinuke: revirtiendo escalación/edición maliciosa de rol",
                )
                return reverted
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.UPDATE_ROLES):
            return False

        actor_id = int(entry.user.id)
        now_mono = time.monotonic()
        burst_key = (int(guild.id), actor_id)
        burst = [
            item
            for item in self._recent_role_edits.get(burst_key, [])
            if (now_mono - item[3]) <= self.ACTION_WINDOW_SECONDS
        ]
        if all(item[0] != rid for item in burst):
            burst.append((rid, before_name, before_perms_val, now_mono))
        self._recent_role_edits[burst_key] = burst

        punished = await self.check_and_punish(
            guild,
            actor_id,
            AntinukeAction.UPDATE_ROLES,
            force_trigger=(escalated or raid_name),
        )
        reverted_any = False
        if cfg.get("revert", True) and (punished or escalated or raid_name or self.is_attack_mode(guild.id)):
            to_revert = self._recent_role_edits.pop(
                burst_key, [(rid, before_name, before_perms_val, now_mono)]
            )
            seen: set[int] = set()
            for r_id, orig_name, orig_perms, _ts in to_revert:
                if r_id in seen:
                    continue
                seen.add(r_id)
                target_role = (
                    after
                    if r_id == rid
                    else (guild.get_role(r_id) if hasattr(guild, "get_role") else None)
                )
                if target_role is not None:
                    ok = await self._revert_role(
                        target_role,
                        orig_name,
                        orig_perms,
                        "Null Antinuke: revirtiendo edición/escalación masiva de rol",
                    )
                    reverted_any = reverted_any or ok
        return punished or escalated or reverted_any

    async def on_guild_role_delete(self, role: Any) -> bool:
        guild = role.guild
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        entry = await self._get_audit_entry(guild, AuditLogAction.role_delete, target_id=role.id)
        if not entry or not getattr(entry, "user", None):
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.DELETE_ROLES):
            return False

        punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.DELETE_ROLES)
        if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
            await self._restore_deleted_role(role)
        return punished

    async def on_guild_update(self, before: Any, after: Any) -> bool:
        name_changed = getattr(before, "name", None) != getattr(after, "name", None)
        other_changed = (
            getattr(before, "vanity_url_code", None) != getattr(after, "vanity_url_code", None)
            or getattr(before, "icon", None) != getattr(after, "icon", None)
            or getattr(before, "banner", None) != getattr(after, "banner", None)
            or getattr(before, "description", None) != getattr(after, "description", None)
            or getattr(before, "verification_level", None) != getattr(after, "verification_level", None)
        )
        if not name_changed and not other_changed:
            return False
        if self.is_maintenance_mode(after.id):
            return False

        if name_changed:
            guard = self._guild_name_revert_guard.get(after.id)
            if guard is not None:
                expected_name, expires_at = guard
                if time.monotonic() < expires_at and after.name == expected_name:
                    self._guild_name_revert_guard.pop(after.id, None)
                    return False

        cfg = await self.get_config(after.id)
        if not cfg.get("enabled"):
            return False
        if name_changed and not cfg.get("guild_name_guard", True) and not cfg.get("revert", True):
            return False

        entry = await self._get_audit_entry(after, AuditLogAction.guild_update, target_id=after.id)
        if entry and getattr(entry, "user", None):
            if await self._is_exempt(after, entry.user, AntinukeAction.GUILD_UPDATE):
                return False

        raid_name = name_changed and is_raid_channel_name(getattr(after, "name", ""))

        punished = False
        if entry and getattr(entry, "user", None):
            punished = await self.check_and_punish(
                after,
                entry.user.id,
                AntinukeAction.GUILD_UPDATE,
                force_trigger=raid_name,
            )

        reverted = False
        if (
            name_changed
            and (raid_name or punished or self.is_attack_mode(after.id))
            and (cfg.get("revert", True) or cfg.get("guild_name_guard", True))
        ):
            try:
                self._guild_name_revert_guard[after.id] = (str(before.name), time.monotonic() + 12.0)
                await after.edit(name=before.name, reason="Null Antinuke: revirtiendo nombre del servidor")
                reverted = True
            except Exception:
                reverted = False
            if reverted and not punished:
                embed = sec_embed(
                    title="Antinuke — Nombre del servidor revertido",
                    description=f"Se restauro `{before.name}` (cambio no autorizado a `{after.name}`).",
                )
                await self._send_log_embed(after, cfg, embed)

        return reverted or punished

    async def on_webhooks_update(self, channel: Any) -> bool:
        guild = channel.guild
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        entry = await self._get_audit_entry(guild, AuditLogAction.webhook_create, max_age_seconds=8.0)
        if not entry or not getattr(entry, "user", None):
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.CREATE_WEBHOOKS):
            return False

        # Verified/safe bots (e.g. Logger, Carl-bot, MEE6) routinely create webhooks for logging/feeds.
        actor_member = guild.get_member(entry.user.id) if hasattr(guild, "get_member") else entry.user
        if await self._resolve_is_verified_or_safe_bot(guild, actor_member, user_id=int(entry.user.id)):
            return False

        punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.CREATE_WEBHOOKS)
        if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
            hook_id = getattr(getattr(entry, "target", None), "id", None)
            if isinstance(hook_id, int):
                await self._delete_webhook_by_id(
                    channel,
                    hook_id,
                    "Null Antinuke: revirtiendo webhook malicioso",
                )
        return punished

    async def on_guild_emojis_update(self, guild: Any, before: list[Any], after: list[Any]) -> bool:
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        before_ids = {getattr(e, "id", None) for e in before}
        after_ids = {getattr(e, "id", None) for e in after}
        created = [e for e in after if getattr(e, "id", None) not in before_ids]
        deleted = [e for e in before if getattr(e, "id", None) not in after_ids]

        acted = False
        create_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.CREATE_EMOJIS.value, {}) or {}
        if created and create_cfg.get("enabled", False):
            audit_create = getattr(AuditLogAction, "emoji_create", None) or AuditLogAction.emoji_update
            for emoji in created:
                entry = await self._get_audit_entry(guild, audit_create, target_id=getattr(emoji, "id", None))
                if entry and getattr(entry, "user", None):
                    if await self._is_exempt(guild, entry.user, AntinukeAction.CREATE_EMOJIS):
                        continue
                    punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.CREATE_EMOJIS)
                    acted = acted or punished
                    if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
                        try:
                            await emoji.delete(reason="Null Antinuke: revirtiendo emoji malicioso")
                        except Exception:
                            pass
                elif self.is_attack_mode(guild.id) and cfg.get("revert", True):
                    try:
                        await emoji.delete(reason="Null Antinuke: revirtiendo emoji en modo ataque")
                        acted = True
                    except Exception:
                        pass

        delete_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.DELETE_EMOJIS.value, {}) or {}
        if deleted and delete_cfg.get("enabled", False):
            audit_delete = getattr(AuditLogAction, "emoji_delete", None) or AuditLogAction.emoji_update
            for emoji in deleted:
                entry = await self._get_audit_entry(guild, audit_delete, target_id=getattr(emoji, "id", None))
                if entry and getattr(entry, "user", None):
                    if await self._is_exempt(guild, entry.user, AntinukeAction.DELETE_EMOJIS):
                        continue
                    punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.DELETE_EMOJIS)
                    acted = acted or punished

        return acted

    async def on_guild_stickers_update(self, guild: Any, before: list[Any], after: list[Any]) -> bool:
        if self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        before_ids = {getattr(s, "id", None) for s in before}
        after_ids = {getattr(s, "id", None) for s in after}
        created = [s for s in after if getattr(s, "id", None) not in before_ids]
        deleted = [s for s in before if getattr(s, "id", None) not in after_ids]

        acted = False
        create_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.CREATE_STICKERS.value, {}) or {}
        if created and create_cfg.get("enabled", False):
            audit_create = getattr(AuditLogAction, "sticker_create", None) or AuditLogAction.sticker_update
            for sticker in created:
                entry = await self._get_audit_entry(guild, audit_create, target_id=getattr(sticker, "id", None))
                if entry and getattr(entry, "user", None):
                    if await self._is_exempt(guild, entry.user, AntinukeAction.CREATE_STICKERS):
                        continue
                    punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.CREATE_STICKERS)
                    acted = acted or punished
                    if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
                        try:
                            await sticker.delete(reason="Null Antinuke: revirtiendo sticker malicioso")
                        except Exception:
                            pass
                elif self.is_attack_mode(guild.id) and cfg.get("revert", True):
                    try:
                        await sticker.delete(reason="Null Antinuke: revirtiendo sticker en modo ataque")
                        acted = True
                    except Exception:
                        pass

        delete_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.DELETE_STICKERS.value, {}) or {}
        if deleted and delete_cfg.get("enabled", False):
            audit_delete = getattr(AuditLogAction, "sticker_delete", None) or AuditLogAction.sticker_update
            for sticker in deleted:
                entry = await self._get_audit_entry(guild, audit_delete, target_id=getattr(sticker, "id", None))
                if entry and getattr(entry, "user", None):
                    if await self._is_exempt(guild, entry.user, AntinukeAction.DELETE_STICKERS):
                        continue
                    punished = await self.check_and_punish(guild, entry.user.id, AntinukeAction.DELETE_STICKERS)
                    acted = acted or punished

        return acted

    async def on_guild_integrations_update(self, guild: Any) -> bool:
        """Block globally blacklisted external integrations & apps without punishing verified bots or human inviters."""
        if guild is None or self.is_maintenance_mode(guild.id):
            return False
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        audit_action = getattr(AuditLogAction, "integration_create", None)
        if audit_action is None:
            return False
        entry = await self._get_audit_entry(guild, audit_action, max_age_seconds=15.0)
        if not entry or not getattr(entry, "user", None):
            return False

        target = getattr(entry, "target", None)
        target_id = getattr(target, "id", None)
        app_obj = getattr(target, "application", None)
        app_id = getattr(app_obj, "id", None)
        bot_user = getattr(app_obj, "bot", None) or getattr(target, "user", None)
        integ_type = str(getattr(target, "type", "") or "").lower()

        # Hydrate integration details from guild.integrations() when audit log target is a bare Object
        matched_integ = None
        if hasattr(guild, "integrations"):
            try:
                integrations = await guild.integrations()
                for integ in integrations:
                    iid = getattr(integ, "id", None)
                    iapp = getattr(integ, "application", None)
                    iapp_id = getattr(iapp, "id", None)
                    if (isinstance(target_id, int) and iid == target_id) or (
                        isinstance(app_id, int) and iapp_id == app_id
                    ):
                        matched_integ = integ
                        break
            except Exception:
                matched_integ = None

        if matched_integ is not None:
            integ_type = str(getattr(matched_integ, "type", "") or integ_type).lower()
            m_app = getattr(matched_integ, "application", None)
            if m_app is not None:
                app_obj = m_app
                if getattr(m_app, "id", None) is not None:
                    app_id = getattr(m_app, "id", None)
            m_bot = getattr(app_obj, "bot", None) or getattr(matched_integ, "user", None)
            if m_bot is not None:
                bot_user = m_bot

        bot_user_id = getattr(bot_user, "id", None)
        candidate_ids = [x for x in (target_id, app_id, bot_user_id) if isinstance(x, int)]

        # 1. Confirmed Global Blacklist check on the integration/app/bot
        if cfg.get("global_blacklist", True) and candidate_ids:
            bl_entry = await self._find_global_blacklist_match(candidate_ids)
            if bl_entry is not None:
                deleted = await self._delete_integration_by_id(
                    guild,
                    target_id if isinstance(target_id, int) else None,
                    app_id if isinstance(app_id, int) else int(bl_entry["target_id"]),
                    f"Null Blacklist Global: integración maliciosa ({bl_entry.get('name')})",
                )
                actor_id = int(entry.user.id)
                if actor_id != getattr(guild, "owner_id", None) and actor_id != self._bot_id():
                    await self.check_and_punish(
                        guild,
                        actor_id,
                        AntinukeAction.INTEGRATION_ADD,
                        force_trigger=True,
                    )
                embed = warn_embed(
                    (
                        f"Se bloqueó la integración en **Blacklist Global**: **{bl_entry.get('name')}** (`{bl_entry.get('target_id')}`).\n"
                        f"Actor: **{entry.user}** (`{actor_id}`)\n"
                        f"Integración eliminada: **{'Sí' if deleted else 'Revisar manualmente'}**"
                    ),
                    title="Antinuke — Integración en Blacklist Global",
                )
                await self._send_log_embed(guild, cfg, embed, include_alert_role=True)
                await self.send_global_security_log(embed)
                return True

        # 2. Allow standard platform integrations (Twitch/YouTube/Server Subscriptions) and verified/safe bots
        if integ_type in {"twitch", "youtube", "guild_subscription"}:
            return False

        if await self._resolve_is_verified_or_safe_bot(
            guild,
            bot_user,
            user_id=bot_user_id if isinstance(bot_user_id, int) else (app_id if isinstance(app_id, int) else None),
        ):
            return False
        if isinstance(app_id, int) and await self._resolve_is_verified_or_safe_bot(guild, None, user_id=app_id):
            return False

        # Fallback: when Discord emits integration_create alongside bot_add for a verified bot
        # without exposing application details, correlate with the recent bot_add audit entry.
        if app_id is None and bot_user is None:
            bot_entry = await self._get_audit_entry(guild, AuditLogAction.bot_add, max_age_seconds=15.0)
            if (
                bot_entry is not None
                and getattr(getattr(bot_entry, "user", None), "id", None) == getattr(entry.user, "id", None)
            ):
                b_target = getattr(bot_entry, "target", None)
                b_tid = getattr(b_target, "id", None)
                if await self._resolve_is_verified_or_safe_bot(
                    guild,
                    b_target,
                    user_id=b_tid if isinstance(b_tid, int) else None,
                ):
                    return False

        action_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.INTEGRATION_ADD.value, {}) or {}
        if not action_cfg.get("enabled", False):
            return False

        if await self._is_exempt(guild, entry.user, AntinukeAction.INTEGRATION_ADD):
            return False

        # 3. Non-blacklisted unverified integration:
        # NEVER ban the human inviter on a single integration and NEVER auto-blacklist merely for being added!
        is_confirmed_bot_integ = (bot_user is not None) or (app_id is not None)
        if is_confirmed_bot_integ and cfg.get("block_unverified_bots", True):
            removed = False
            if cfg.get("revert", True):
                removed = await self._delete_integration_by_id(
                    guild,
                    target_id if isinstance(target_id, int) else None,
                    app_id if isinstance(app_id, int) else None,
                    "Null Antinuke: integración no verificada retirada preventivamente",
                )
            if removed:
                tname = str(
                    getattr(app_obj, "name", None)
                    or getattr(bot_user, "name", None)
                    or getattr(target, "name", None)
                    or f"Integración {app_id or target_id}"
                )
                ref_id = bot_user_id or app_id or target_id
                notice = sec_embed(
                    title="Antinuke — Integración no verificada retirada",
                    description=(
                        f"Se retiró preventivamente la integración no verificada **{tname}** (`{ref_id}`).\n"
                        f"El usuario **{entry.user}** (`{entry.user.id}`) **no** fue sancionado y la integración "
                        "**no** fue añadida a la Blacklist Global.\n"
                        f"Para autorizarla: `/whitelist otorgar usuario:{entry.user.id} permisos:integration`"
                    ),
                )
                await self._send_log_embed(guild, cfg, notice, include_alert_role=False)
            return removed

        # Only trigger burst punishment if a non-exempt user adds a genuine burst (>= limit, default 4 in 15s).
        punished = await self.check_and_punish(
            guild,
            entry.user.id,
            AntinukeAction.INTEGRATION_ADD,
        )
        if cfg.get("revert", True) and (punished or self.is_attack_mode(guild.id)):
            await self._delete_integration_by_id(
                guild,
                target_id if isinstance(target_id, int) else None,
                app_id if isinstance(app_id, int) else None,
                "Null Antinuke: revirtiendo integración no autorizada",
            )
        return punished

    async def on_message(self, message: Any) -> bool:
        """Detect blacklisted bots/User Apps, malicious webhook flood, and unauthorized @everyone/@here."""
        guild = getattr(message, "guild", None)
        if guild is None:
            return False
        author = getattr(message, "author", None)
        if author is None:
            return False
        bot_id = self._bot_id()
        if bot_id is not None and getattr(author, "id", None) == bot_id:
            return False
        if self.is_maintenance_mode(guild.id):
            return False

        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return False

        # 1. Global Blacklist check (catches Discord User Apps like Mike Tyson 1559636633794383883 & raid bots)
        if cfg.get("global_blacklist", True):
            candidate_ids: list[int] = []
            for raw in (getattr(author, "id", None), getattr(message, "application_id", None)):
                if isinstance(raw, int):
                    candidate_ids.append(raw)
            imeta = getattr(message, "interaction_metadata", None)
            if imeta is not None:
                for attr in ("application_id", "id"):
                    val = getattr(imeta, attr, None)
                    if isinstance(val, int):
                        candidate_ids.append(val)
                owners = getattr(imeta, "authorizing_integration_owners", None)
                if isinstance(owners, dict):
                    for ov in owners.values():
                        if isinstance(ov, int):
                            candidate_ids.append(ov)

            bl_entry = await self._find_global_blacklist_match(candidate_ids)
            if bl_entry is not None:
                try:
                    await message.delete()
                except Exception:
                    pass

                invoker = getattr(imeta, "user", None) if imeta is not None else None
                if invoker is None:
                    legacy_inter = getattr(message, "interaction", None)
                    invoker = getattr(legacy_inter, "user", None) if legacy_inter is not None else None

                invoker_txt = "Desconocido"
                if invoker is not None:
                    inv_id = int(getattr(invoker, "id", 0) or 0)
                    invoker_txt = f"{invoker} (`{inv_id}`)"
                    if inv_id and inv_id != getattr(guild, "owner_id", None) and inv_id != bot_id:
                        inv_member = guild.get_member(inv_id) if hasattr(guild, "get_member") else None
                        if not await self._is_exempt(
                            guild,
                            inv_member if inv_member is not None else inv_id,
                            AntinukeAction.INTEGRATION_ADD,
                        ):
                            punished_inv = await self.check_and_punish(
                                guild,
                                inv_id,
                                AntinukeAction.INTEGRATION_ADD,
                                actor_obj=inv_member,
                                force_trigger=True,
                            )
                            if not punished_inv and inv_member is not None and hasattr(inv_member, "timeout"):
                                try:
                                    await inv_member.timeout(
                                        timedelta(minutes=30),
                                        reason=f"Null Blacklist Global: uso de app maliciosa ({bl_entry.get('name')})",
                                    )
                                except Exception:
                                    pass

                bl_name = str(bl_entry.get("name") or bl_entry.get("target_id"))
                bl_reason = str(bl_entry.get("reason") or "App/bot maliciosa")
                embed = warn_embed(
                    (
                        f"Mensaje bloqueado de **{bl_name}** (`{bl_entry.get('target_id')}`) — **Blacklist Global**.\n"
                        f"Motivo: {bl_reason}\n"
                        f"Invocado por: {invoker_txt}"
                    ),
                    title="Antinuke — App/Bot en Blacklist Global",
                )
                await self._send_log_embed(guild, cfg, embed, include_alert_role=True)
                global_msg_embed = warn_embed(
                    (
                        f"**App/Bot interceptada:** **{bl_name}** (`{bl_entry.get('target_id')}`)\n"
                        f"**Servidor:** {getattr(guild, 'name', guild.id)} (`{guild.id}`)\n"
                        f"**Invocado por:** {invoker_txt}\n"
                        f"**Motivo:** {bl_reason}"
                    ),
                    title="Blacklist Global — Interceptada en chat",
                )
                await self.send_global_security_log(global_msg_embed)
                if cfg.get("owner_dm_alerts"):
                    await self._send_owner_dm(
                        guild,
                        "Antinuke — App en Blacklist Global interceptada",
                        f"**{bl_name}** (`{bl_entry.get('target_id')}`) intentó actuar en el servidor. Invocador: {invoker_txt}.",
                    )
                return True

        webhook_id = getattr(message, "webhook_id", None)
        is_webhook = isinstance(webhook_id, int)
        content_raw = str(getattr(message, "content", "") or "")
        content_lower = content_raw.lower()
        has_mass_ping = bool(getattr(message, "mention_everyone", False)) or (
            "@everyone" in content_lower or "@here" in content_lower
        )

        # 1b. Auto-detección de bots y User Apps desconocidas con comportamiento malicioso/raid
        if (
            getattr(author, "bot", False)
            and not is_webhook
            and not (await self._resolve_is_verified_or_safe_bot(guild, author))
            and cfg.get("global_blacklist", True)
        ):
            imeta = getattr(message, "interaction_metadata", None)
            app_id_raw = (
                getattr(message, "application_id", None)
                or (getattr(imeta, "application_id", None) if imeta is not None else None)
                or getattr(author, "id", None)
            )
            app_id = int(app_id_raw) if isinstance(app_id_raw, int) else int(getattr(author, "id", 0) or 0)
            in_guild = (
                guild.get_member(int(getattr(author, "id", 0) or 0)) is not None
                if hasattr(guild, "get_member")
                else True
            )
            is_user_app = bool(
                (not in_guild)
                or imeta is not None
                or getattr(message, "application_id", None) is not None
            )

            if app_id and app_id != bot_id and not await self._is_exempt(guild, author, AntinukeAction.INTEGRATION_ADD):
                mention_hits = len(set(_APP_USER_MENTION_RE.findall(content_raw))) + len(
                    set(_APP_ROLE_MENTION_RE.findall(content_raw))
                )
                for u in getattr(message, "mentions", None) or ():
                    if getattr(u, "id", None) is not None:
                        mention_hits = max(mention_hits, len(getattr(message, "mentions", ()) or ()))
                app_flood_key = f"{self.cache.PREFIX_ANTINUKE}appflood:{guild.id}:{app_id}"
                recent_app_msgs = await self.cache.zwindow_add(
                    app_flood_key,
                    str(getattr(message, "id", time.monotonic_ns())),
                    6.0,
                )

                detect_reason: Optional[str] = None
                if is_user_app and has_mass_ping and is_raid_channel_name(content_raw):
                    detect_reason = "User App desconocida enviando raid/nuke con @everyone/@here"
                elif is_user_app and mention_hits >= 5 and (has_mass_ping or len(recent_app_msgs) >= 2):
                    detect_reason = f"User App desconocida con menciones masivas ({mention_hits})"
                elif is_user_app and len(recent_app_msgs) >= 4:
                    detect_reason = f"User App desconocida haciendo flood/raid ({len(recent_app_msgs)} msgs/6s)"
                elif is_user_app and self.is_attack_mode(guild.id) and (has_mass_ping or is_raid_channel_name(content_raw)):
                    detect_reason = "User App desconocida actuando con payload de raid durante modo ataque"
                elif (not is_user_app) and len(recent_app_msgs) >= 6 and (has_mass_ping or is_raid_channel_name(content_raw)):
                    detect_reason = f"Bot desconocido en flood/raid ({len(recent_app_msgs)} msgs/6s)"

                if detect_reason is not None:
                    try:
                        await message.delete()
                    except Exception:
                        pass

                    invoker = getattr(imeta, "user", None) if imeta is not None else None
                    if invoker is None:
                        legacy_inter = getattr(message, "interaction", None)
                        invoker = getattr(legacy_inter, "user", None) if legacy_inter is not None else None
                    invoker_txt = "Desconocido"
                    if invoker is not None:
                        inv_id = int(getattr(invoker, "id", 0) or 0)
                        invoker_txt = f"{invoker} (`{inv_id}`)"
                        if inv_id and inv_id != getattr(guild, "owner_id", None) and inv_id != bot_id:
                            inv_member = guild.get_member(inv_id) if hasattr(guild, "get_member") else None
                            if not await self._is_exempt(
                                guild,
                                inv_member if inv_member is not None else inv_id,
                                AntinukeAction.INTEGRATION_ADD,
                            ):
                                # Reversible timeout for human invoking an unblacklisted spam app (never instant ban)
                                if inv_member is not None and hasattr(inv_member, "timeout"):
                                    try:
                                        await inv_member.timeout(
                                            timedelta(minutes=15),
                                            reason=f"Null Auto-Protección: {detect_reason}",
                                        )
                                    except Exception:
                                        pass

                    app_name = str(getattr(author, "name", "") or f"App {app_id}")
                    await self._auto_blacklist_and_report(
                        target_id=app_id,
                        name=app_name,
                        kind="user_app" if is_user_app else "bot",
                        reason=f"Auto-blacklist: {detect_reason}",
                        guild=guild,
                        cfg=cfg,
                        extra_fields=[
                            ("Invocador", invoker_txt, True),
                            ("Extracto", (content_raw[:180] or "N/A"), False),
                        ],
                    )
                    auth_id = int(getattr(author, "id", 0) or 0)
                    if auth_id and auth_id != app_id and auth_id != bot_id:
                        await self.db.auto_add_global_blacklist(
                            auth_id,
                            name=app_name,
                            reason=f"Auto-blacklist (alias de {app_id}): {detect_reason}",
                            kind="user_app" if is_user_app else "bot",
                            source_guild_id=guild.id,
                            source_guild_name=str(getattr(guild, "name", guild.id)),
                        )
                    return True

        # 2. Malicious webhook flood detection (>= 5 messages in 5s from same webhook)
        if is_webhook:
            wh_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.CREATE_WEBHOOKS.value, {}) or {}
            if wh_cfg.get("enabled", False):
                wh_key = f"{self.cache.PREFIX_ANTINUKE}whflood:{guild.id}:{webhook_id}"
                recent_wh = await self.cache.zwindow_add(
                    wh_key,
                    str(getattr(message, "id", time.monotonic_ns())),
                    5.0,
                )
                if len(recent_wh) >= 5:
                    try:
                        await message.delete()
                    except Exception:
                        pass
                    if cfg.get("revert", True):
                        await self._delete_webhook_by_id(
                            getattr(message, "channel", None),
                            webhook_id,
                            "Null Antinuke: webhook eliminado por flood/spam masivo",
                        )
                    await self._send_log_embed(
                        guild,
                        cfg,
                        warn_embed(
                            f"Webhook `{webhook_id}` eliminado tras enviar `{len(recent_wh)}` mensajes en 5s.",
                            title="Antinuke — Webhook Flood Detenido",
                        ),
                        include_alert_role=True,
                    )
                    return True

        # 3. @everyone / @here burst spam protection
        # NEVER ban or kick on a single @here or @everyone!
        # Require a genuine per-user burst: >= 5 @everyone/@here messages within <= 15 seconds
        # (configurable higher via action limit; minimum burst floor is always 5 in 15s).
        mention_cfg = (cfg.get("actions", {}) or {}).get(AntinukeAction.MENTION_EVERYONE.value, {}) or {}
        if not mention_cfg.get("enabled", False):
            return False

        if not has_mass_ping:
            return False

        attack_mode = self.is_attack_mode(guild.id)

        if is_webhook:
            wh_ping_key = f"{self.cache.PREFIX_ANTINUKE}whping:{guild.id}:{webhook_id}"
            recent_wh_pings = await self.cache.zwindow_add(
                wh_ping_key,
                str(getattr(message, "id", time.monotonic_ns())),
                self.MENTION_EVERYONE_WINDOW_SECONDS,
            )
            if (not attack_mode) and len(recent_wh_pings) < 3:
                return False
            try:
                await message.delete()
            except Exception:
                pass
            if cfg.get("revert", True):
                await self._delete_webhook_by_id(
                    getattr(message, "channel", None),
                    webhook_id,
                    "Null Antinuke: webhook bloqueado por spam de @everyone/@here",
                )
            return True

        if self._has_everyone_bypass(cfg, author.id, author, attack_mode):
            return False
        if (not attack_mode) and await self._is_exempt(guild, author, AntinukeAction.MENTION_EVERYONE):
            return False
        if (not attack_mode) and await self._resolve_is_verified_or_safe_bot(guild, author):
            return False

        msg_token = f"{getattr(message, 'id', 0) or time.monotonic_ns()}:{time.monotonic_ns()}"
        ping_key = f"{self.cache.PREFIX_ANTINUKE}everyone:{guild.id}:{author.id}"
        recent_pings = await self.cache.zwindow_add(
            ping_key,
            msg_token,
            self.MENTION_EVERYONE_WINDOW_SECONDS,
        )
        burst_limit = max(
            self.MENTION_EVERYONE_MIN_BURST,
            int(mention_cfg.get("limit", self.MENTION_EVERYONE_MIN_BURST) or self.MENTION_EVERYONE_MIN_BURST),
        )

        # Below burst threshold (1..4 @here/@everyone in 15s):
        # Never ban/kick/timeout; only suppress during an already-active nuke attack.
        if len(recent_pings) < burst_limit:
            if attack_mode:
                try:
                    await message.delete()
                except Exception:
                    pass
                return True
            return False

        # Genuine @everyone/@here spam burst (>= 5 in <= 15s from the same user):
        # Delete the spam message and apply reversible protection (timeout / strip) by default.
        try:
            await message.delete()
        except Exception:
            pass

        key = (int(guild.id), int(author.id), AntinukeAction.MENTION_EVERYONE.value)
        lock = self._punish_locks.setdefault(key, asyncio.Lock())
        async with lock:
            now_mono = time.monotonic()
            recent_pun = self._recent_punishments.get(key)
            if recent_pun is not None and (now_mono - recent_pun) < self.PUNISHMENT_DEBOUNCE_SECONDS:
                return True
            self._recent_punishments[key] = now_mono

            explicit_pun = mention_cfg.get("punishment")
            pun_label = "timeout"
            success = False

            if explicit_pun in PUNISHMENT_VALUES:
                pun = Punishment(explicit_pun)
                pun_label = pun.value
                success = await self.execute_punishment(
                    guild,
                    author,
                    AntinukeAction.MENTION_EVERYONE,
                    pun,
                    cfg,
                )
            else:
                # Default humane escalation: reversible timeout (10m); if Discord blocks timeout
                # (e.g. actor has Administrator), fall back to reversible role strip (never instant ban).
                if self._can_punish_member(guild, author) and hasattr(author, "timeout"):
                    try:
                        await author.timeout(
                            timedelta(minutes=self.MENTION_EVERYONE_TIMEOUT_MINUTES),
                            reason=(
                                f"Null Antinuke: spam de @everyone/@here "
                                f"({len(recent_pings)}/{burst_limit} en {int(self.MENTION_EVERYONE_WINDOW_SECONDS)}s)"
                            ),
                        )
                        success = True
                        pun_label = f"timeout_{self.MENTION_EVERYONE_TIMEOUT_MINUTES}m"
                    except Exception:
                        success = False
                if not success and self._can_punish_member(guild, author):
                    pun_label = Punishment.STRIP.value
                    success = await self.execute_punishment(
                        guild,
                        author,
                        AntinukeAction.MENTION_EVERYONE,
                        Punishment.STRIP,
                        cfg,
                    )

            await self._log_enforcement(
                guild,
                cfg,
                author,
                AntinukeAction.MENTION_EVERYONE,
                pun_label,
                success,
                count=len(recent_pings),
                limit=burst_limit,
            )
            return True


# ==============================================================================
# Interactive Settings View
# ==============================================================================


class _ProfileSelect(discord.ui.Select):
    def __init__(self, parent_view: AntinukeSettingsView) -> None:
        self.parent_view = parent_view
        options = [
            discord.SelectOption(label="Strict", value="strict", description="Rafagas estrictas (3-5 en 15s)"),
            discord.SelectOption(label="Default", value="default", description="Perfil equilibrado (4-6 en 15s)"),
            discord.SelectOption(label="Permisivo", value="permisivo", description="Umbrales mas holgados (5-8 en 15s)"),
        ]
        super().__init__(placeholder="Seleccionar perfil de Antinuke...", options=options, row=0)

    async def callback(self, interaction: discord.Interaction) -> None:
        profile = self.values[0]
        cfg = await self.parent_view.engine.apply_profile(self.parent_view.guild.id, profile)
        embed = await self.parent_view.engine.status_embed(self.parent_view.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self.parent_view, allowed_mentions=NO_MENTIONS)


class _PunishmentSelect(discord.ui.Select):
    def __init__(self, parent_view: AntinukeSettingsView) -> None:
        self.parent_view = parent_view
        options = [
            discord.SelectOption(label="Ban", value="ban", description="Banear al infractor"),
            discord.SelectOption(label="Kick", value="kick", description="Expulsar del servidor"),
            discord.SelectOption(label="Strip", value="strip", description="Quitar todos los roles"),
            discord.SelectOption(label="Quarantine", value="quarantine", description="Aislar con rol cuarentena"),
        ]
        super().__init__(placeholder="Seleccionar castigo global...", options=options, row=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        pun = self.values[0]
        cfg = await self.parent_view.engine.set_punishment(self.parent_view.guild.id, pun)
        embed = await self.parent_view.engine.status_embed(self.parent_view.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self.parent_view, allowed_mentions=NO_MENTIONS)


class AntinukeSettingsView(discord.ui.View):
    """Owner-locked interactive settings panel for Null Antinuke."""

    def __init__(
        self,
        engine: AntinukeEngine,
        guild: Any,
        owner_id: int,
        *,
        skeleton: Optional[Any] = None,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.engine = engine
        self.guild = guild
        self.owner_id = int(owner_id)
        self.skeleton = skeleton
        self.message: Optional[discord.Message] = None
        self.add_item(_ProfileSelect(self))
        self.add_item(_PunishmentSelect(self))

    async def build_embed(self) -> discord.Embed:
        return await self.engine.status_embed(self.guild)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=err_embed("Solo el autor del comando puede usar este panel."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Activar/Desactivar", style=discord.ButtonStyle.primary, row=2)
    async def toggle_enabled_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.engine.get_config(self.guild.id)
        snap_note: Optional[str] = None
        if cfg.get("enabled"):
            cfg = await self.engine.disable(self.guild.id)
        else:
            cfg = await self.engine.enable(self.guild.id)
            sk = self.skeleton or getattr(getattr(self.engine.bot, "security", None), "skeleton", None)
            if sk is not None:
                try:
                    existing = await sk.list_snapshots(self.guild.id, limit=1)
                    if not existing:
                        doc = await sk.save_snapshot(self.guild, name="inicial", author_id=interaction.user.id)
                        snap_note = f"Backup inicial de Skeleton `{doc.get('name', 'inicial')}` guardado automáticamente."
                except Exception:
                    pass
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
        if snap_note:
            await interaction.followup.send(
                embed=ok_embed(snap_note, title="Backup Inicial Creado"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @discord.ui.button(label="Revertir", style=discord.ButtonStyle.secondary, row=2)
    async def toggle_revert_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.toggle_flag(self.guild.id, "revert")
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Antibot", style=discord.ButtonStyle.secondary, row=2)
    async def toggle_botkick_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.toggle_flag(self.guild.id, "botkick")
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="DM Owner", style=discord.ButtonStyle.secondary, row=2)
    async def toggle_dm_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.toggle_flag(self.guild.id, "owner_dm_alerts")
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Mantenimiento", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_maint_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        _, state = await self.engine.toggle_flag(self.guild.id, "maintenance_mode")
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
        await interaction.followup.send(
            embed=ok_embed(f"Modo mantenimiento **{'activado' if state else 'desactivado'}**."),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Blacklist Global", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_blacklist_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.toggle_flag(self.guild.id, "global_blacklist")
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Limpiar Ataque", style=discord.ButtonStyle.secondary, row=3)
    async def clear_attack_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.engine.clear_attack_mode(self.guild.id)
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
