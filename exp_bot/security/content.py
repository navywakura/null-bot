"""Content filtering, auto-responder, and auto-role engines for Null."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse

import discord

from ..i18n_runtime import localize_embed, normalize_lang
from .access import WhitelistManager
from .ai import SecurityAI, _heuristic_scam
from .storage import MemoryCache, SecurityDB
from .ui import NO_MENTIONS, sec_embed, warn_embed

logger = logging.getLogger(__name__)

# ==============================================================================
# Patterns & Constants
# ==============================================================================

INVITE_PATTERN = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.(?:gg|io|me|li)|discordapp\.com/invite|discord\.com/invite)/([a-zA-Z0-9-]+)",
    re.IGNORECASE,
)
LINK_PATTERN = re.compile(
    r"https?://[^\s<>\"{}|\\^`\[\]]+",
    re.IGNORECASE,
)
ONION_PATTERN = re.compile(
    r"(?:https?://)?(?:[a-z0-9-]+\.)*[a-z2-7]{16,56}\.onion(?:/[^\s<>\"{}|\\^`\[\]]*)?",
    re.IGNORECASE,
)
SPOOFED_PHISHING_RE = re.compile(
    r"\b(?:dlscord|discorcl|disc0rd|discord-?nitro|nitro-?gift|steamcommunlty|steanncommunity|"
    r"steamcommunity-?gift|discrod|dicsord)\b",
    re.IGNORECASE,
)
SCAM_KEYWORDS_RE = re.compile(
    r"\b("
    r"nitro|steam\s*gift|steamcommunity|airdrop|crypto|wallet|seed\s*phrase|recovery\s*phrase|private\s*key|"
    r"frase\s*semilla|clave\s*privada|"
    r"free\s*(?:nitro|robux|crypto|skin|skins|gift)|nitro\s*gratis|"
    r"claim\s*(?:now|here|reward|gift|your)|reclama|premio|regalo\s*gratis|"
    r"discord\s*(?:support|staff|gift|promo)|qr\s*code|scan\s*(?:this\s+)?qr|escanea\s*(?:este\s+)?qr|"
    r"account\s*(?:suspended|banned|reported|will\s+be\s+(?:suspended|deleted|banned))|"
    r"cuenta\s*(?:suspendida|reportada)|"
    r"verify\s*(?:your\s+)?wallet|connect\s*wallet|binance|usdt|eth\s*giveaway|mrbeast|"
    r"t\.me/|bit\.ly/|tinyurl\.com/|shorturl"
    r")\b",
    re.IGNORECASE,
)

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")

AUTOMOD_DELETED_TTL_SECONDS = 60.0

_TOGGLE_ALIASES: dict[str, str] = {
    "anti_invites": "anti_invites",
    "invites": "anti_invites",
    "invite": "anti_invites",
    "invitaciones": "anti_invites",
    "anti_links": "anti_links",
    "links": "anti_links",
    "link": "anti_links",
    "enlaces": "anti_links",
    "anti_scam": "anti_scam",
    "antiscam": "anti_scam",
    "scam": "anti_scam",
    "phishing": "anti_scam",
    "anti_onion": "anti_onion",
    "onion": "anti_onion",
    "tor": "anti_onion",
    "anti_flood": "anti_flood",
    "flood": "anti_flood",
    "spam": "anti_flood",
    "anti_spam": "anti_flood",
    "anti_mass_mentions": "anti_mass_mentions",
    "mass_mentions": "anti_mass_mentions",
    "menciones": "anti_mass_mentions",
    "menciones_masivas": "anti_mass_mentions",
}

_WHITELIST_TARGET_ALIASES: dict[str, str] = {
    "channel": "whitelist_channels",
    "channels": "whitelist_channels",
    "canal": "whitelist_channels",
    "canales": "whitelist_channels",
    "role": "whitelist_roles",
    "roles": "whitelist_roles",
    "rol": "whitelist_roles",
}

_DEFAULT_FILTER_CONFIG: dict[str, Any] = {
    "anti_invites": False,
    "anti_links": False,
    "anti_onion": False,
    "anti_flood": False,
    "flood_max_messages": 6,
    "flood_window_seconds": 6,
    "flood_timeout_seconds": 60,
    "anti_mass_mentions": False,
    "max_mentions": 6,
    "mass_mentions_timeout_seconds": 60,
    "allowed_domains": [],
    "banned_words": [],
    "image_only_channels": [],
    "anti_scam": False,
    "anti_scam_threshold": 0.80,
    "anti_scam_action": "delete",
    "whitelist_channels": [],
    "whitelist_roles": [],
    "log_channel_id": None,
}

# ReDoS heuristic detectors for untrusted user regex patterns
_NESTED_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d+,)")
_ADJACENT_QUANTIFIER_RE = re.compile(r"(?:[+*]|\{\d+,\})\s*(?:[+*]|\{\d+,\})")
_BACKREF_QUANTIFIER_RE = re.compile(r"\\[1-9]\s*(?:[+*]|\{\d+,)")
_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_EVERYONE_HERE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _record_automod_deleted(bot: Any, message_id: int, *, now: Optional[float] = None) -> bool:
    """Record a message ID in `bot._automod_deleted_ids` so `/snipe` skips automod deletions."""
    mid = int(message_id or 0)
    if bot is None or mid <= 0:
        return False
    tracker = getattr(bot, "_automod_deleted_ids", None)
    if isinstance(tracker, set):
        tracker.add(mid)
        return True
    ts = time.monotonic() if now is None else float(now)
    if not isinstance(tracker, dict):
        tracker = {}
        try:
            setattr(bot, "_automod_deleted_ids", tracker)
        except Exception:
            return False
    cutoff = ts - AUTOMOD_DELETED_TTL_SECONDS
    for key in [k for k, v in tracker.items() if isinstance(v, (int, float)) and v < cutoff]:
        tracker.pop(key, None)
    tracker[mid] = ts
    return True


def _unrecord_automod_deleted(bot: Any, message_id: int) -> None:
    mid = int(message_id or 0)
    if bot is None or mid <= 0:
        return
    tracker = getattr(bot, "_automod_deleted_ids", None)
    if isinstance(tracker, dict):
        tracker.pop(mid, None)
    elif isinstance(tracker, set):
        tracker.discard(mid)


def sanitize_mentions(text: str) -> str:
    """Neutralize `@everyone`, `@here`, and role mentions `<@&id>` in rendered text."""
    out = _EVERYONE_HERE_RE.sub(lambda m: f"@\u200b{m.group(1)}", str(text or ""))
    out = _ROLE_MENTION_RE.sub(lambda m: f"<@\u200b&{m.group(1)}>", out)
    return out


# ==============================================================================
# 1. FilterEngine
# ==============================================================================


class FilterEngine:
    """Per-guild content filters and selective two-stage anti-scam engine for Null."""

    VALID_TOGGLES: tuple[str, ...] = (
        "anti_invites",
        "anti_links",
        "anti_onion",
        "anti_flood",
        "anti_mass_mentions",
        "anti_scam",
    )
    VALID_SCAM_ACTIONS: tuple[str, ...] = ("delete", "timeout", "alert")

    def __init__(
        self,
        bot: Any,
        db: SecurityDB,
        cache: Optional[MemoryCache] = None,
        whitelist: Optional[WhitelistManager] = None,
        ai: Optional[SecurityAI] = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.cache = cache
        self.whitelist = whitelist
        self.ai = ai
        self._config_cache: dict[int, dict[str, Any]] = {}
        self._flood_buckets: dict[tuple[int, int], list[float]] = {}
        self._flood_action_debounce: dict[tuple[int, int], float] = {}

    @staticmethod
    def normalize_domain(raw: str) -> str:
        token = str(raw or "").strip().lower()
        if not token or any(ch.isspace() for ch in token):
            return ""
        if "://" not in token:
            token = f"http://{token}"
        try:
            host = (urlparse(token).hostname or "").lower().strip(".")
        except ValueError:
            return ""
        if not host or "." not in host:
            return ""
        return host

    @staticmethod
    def is_onion_link(link: str) -> bool:
        normalized_link = link if "://" in link else f"http://{link}"
        try:
            host = (urlparse(normalized_link).hostname or "").lower().strip(".")
        except ValueError:
            return False
        return host == "onion" or host.endswith(".onion")

    @classmethod
    def is_domain_allowed(cls, link: str, allowed_domains: list[str]) -> bool:
        if not allowed_domains:
            return False
        normalized_link = link if "://" in link else f"http://{link}"
        try:
            host = (urlparse(normalized_link).hostname or "").lower().strip(".")
        except ValueError:
            return False
        if not host:
            return False
        for raw_domain in allowed_domains:
            domain = cls.normalize_domain(raw_domain)
            if domain and (host == domain or host.endswith(f".{domain}")):
                return True
        return False

    def _normalize_config(self, guild_id: int, doc: Optional[dict[str, Any]]) -> dict[str, Any]:
        cfg = copy.deepcopy(_DEFAULT_FILTER_CONFIG)
        cfg["guild_id"] = int(guild_id)
        if not doc:
            return cfg
        cfg["anti_invites"] = bool(doc.get("anti_invites", False))
        cfg["anti_links"] = bool(doc.get("anti_links", False))
        cfg["anti_onion"] = bool(doc.get("anti_onion", False))
        cfg["anti_flood"] = bool(doc.get("anti_flood", False))
        cfg["anti_mass_mentions"] = bool(doc.get("anti_mass_mentions", False))
        cfg["anti_scam"] = bool(doc.get("anti_scam", False))
        try:
            cfg["flood_max_messages"] = max(2, min(30, int(doc.get("flood_max_messages", 6))))
        except (TypeError, ValueError):
            cfg["flood_max_messages"] = 6
        try:
            cfg["flood_window_seconds"] = max(2, min(60, int(doc.get("flood_window_seconds", 6))))
        except (TypeError, ValueError):
            cfg["flood_window_seconds"] = 6
        try:
            cfg["flood_timeout_seconds"] = max(0, min(86400, int(doc.get("flood_timeout_seconds", 60))))
        except (TypeError, ValueError):
            cfg["flood_timeout_seconds"] = 60
        try:
            cfg["max_mentions"] = max(2, min(50, int(doc.get("max_mentions", 6))))
        except (TypeError, ValueError):
            cfg["max_mentions"] = 6
        try:
            cfg["mass_mentions_timeout_seconds"] = max(
                0, min(86400, int(doc.get("mass_mentions_timeout_seconds", 60)))
            )
        except (TypeError, ValueError):
            cfg["mass_mentions_timeout_seconds"] = 60
        cfg["allowed_domains"] = [str(d).lower() for d in (doc.get("allowed_domains") or []) if d]
        cfg["banned_words"] = [str(w).lower() for w in (doc.get("banned_words") or []) if w]
        cfg["image_only_channels"] = [int(c) for c in (doc.get("image_only_channels") or []) if c is not None]
        cfg["whitelist_channels"] = [int(c) for c in (doc.get("whitelist_channels") or []) if c is not None]
        cfg["whitelist_roles"] = [int(r) for r in (doc.get("whitelist_roles") or []) if r is not None]
        log_id = doc.get("log_channel_id")
        cfg["log_channel_id"] = int(log_id) if log_id is not None else None
        try:
            thr = float(doc.get("anti_scam_threshold", 0.80))
            cfg["anti_scam_threshold"] = max(0.5, min(0.99, thr))
        except (TypeError, ValueError):
            cfg["anti_scam_threshold"] = 0.80
        act = str(doc.get("anti_scam_action") or "delete").lower()
        cfg["anti_scam_action"] = act if act in self.VALID_SCAM_ACTIONS else "delete"
        return cfg

    def _cache_key(self, guild_id: int) -> str:
        prefix = self.cache.PREFIX_GUILD if self.cache is not None else "sec:guild:"
        return f"{prefix}filter:{int(guild_id)}"

    async def invalidate_cache(self, guild_id: int) -> None:
        gid = int(guild_id)
        self._config_cache.pop(gid, None)
        if self.cache is not None:
            await self.cache.delete(self._cache_key(gid))

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        if gid in self._config_cache:
            return copy.deepcopy(self._config_cache[gid])
        if self.cache is not None:
            cached = await self.cache.get_json(self._cache_key(gid))
            if isinstance(cached, dict):
                cfg = self._normalize_config(gid, cached)
                self._config_cache[gid] = cfg
                return copy.deepcopy(cfg)
        doc = await self.db.filter_settings.find_one({"guild_id": gid})
        cfg = self._normalize_config(gid, doc)
        self._config_cache[gid] = cfg
        if self.cache is not None:
            await self.cache.set_json(self._cache_key(gid), cfg, ttl=600)
        return copy.deepcopy(cfg)

    # ---------- Management methods ----------

    async def toggle(self, guild_id: int, feature: str, enabled: Optional[bool] = None) -> bool:
        key = _TOGGLE_ALIASES.get(str(feature or "").strip().lower())
        if key is None:
            raise ValueError(f"Filtro inválido: {feature!r}. Usa: {', '.join(self.VALID_TOGGLES)}")
        gid = int(guild_id)
        cfg = await self.get_config(gid)
        new_state = (not cfg[key]) if enabled is None else bool(enabled)
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {"$set": {"guild_id": gid, key: new_state, "updated_at": _utcnow()}},
            upsert=True,
        )
        await self.invalidate_cache(gid)
        return new_state

    async def add_domain(self, guild_id: int, domain: str) -> bool:
        clean = self.normalize_domain(domain)
        if not clean:
            return False
        gid = int(guild_id)
        cfg = await self.get_config(gid)
        if clean in cfg["allowed_domains"]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"guild_id": gid, "updated_at": _utcnow()},
                "$addToSet": {"allowed_domains": clean},
            },
            upsert=True,
        )
        await self.invalidate_cache(gid)
        return True

    async def remove_domain(self, guild_id: int, domain: str) -> bool:
        clean = self.normalize_domain(domain)
        if not clean:
            return False
        gid = int(guild_id)
        cfg = await self.get_config(gid)
        if clean not in cfg["allowed_domains"]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"updated_at": _utcnow()},
                "$pull": {"allowed_domains": clean},
            },
        )
        await self.invalidate_cache(gid)
        return True

    async def add_word(self, guild_id: int, word: str) -> bool:
        clean = str(word or "").strip().lower()
        if not clean or len(clean) > 100:
            return False
        gid = int(guild_id)
        cfg = await self.get_config(gid)
        if clean in cfg["banned_words"]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"guild_id": gid, "updated_at": _utcnow()},
                "$addToSet": {"banned_words": clean},
            },
            upsert=True,
        )
        await self.invalidate_cache(gid)
        return True

    async def remove_word(self, guild_id: int, word: str) -> bool:
        clean = str(word or "").strip().lower()
        if not clean:
            return False
        gid = int(guild_id)
        cfg = await self.get_config(gid)
        if clean not in cfg["banned_words"]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"updated_at": _utcnow()},
                "$pull": {"banned_words": clean},
            },
        )
        await self.invalidate_cache(gid)
        return True

    async def toggle_image_only(
        self,
        guild_id: int,
        channel_id: int,
        enabled: Optional[bool] = None,
    ) -> bool:
        gid = int(guild_id)
        cid = int(channel_id)
        cfg = await self.get_config(gid)
        currently_on = cid in cfg["image_only_channels"]
        new_state = (not currently_on) if enabled is None else bool(enabled)
        if new_state:
            await self.db.filter_settings.update_one(
                {"guild_id": gid},
                {
                    "$set": {"guild_id": gid, "updated_at": _utcnow()},
                    "$addToSet": {"image_only_channels": cid},
                },
                upsert=True,
            )
        else:
            await self.db.filter_settings.update_one(
                {"guild_id": gid},
                {
                    "$set": {"updated_at": _utcnow()},
                    "$pull": {"image_only_channels": cid},
                },
            )
        await self.invalidate_cache(gid)
        return new_state

    async def add_whitelist(self, guild_id: int, target_type: str, target_id: int) -> bool:
        field = _WHITELIST_TARGET_ALIASES.get(str(target_type or "").strip().lower())
        if field is None:
            raise ValueError(f"Tipo de whitelist inválido: {target_type!r}. Usa 'channel' o 'role'.")
        gid = int(guild_id)
        tid = int(target_id)
        cfg = await self.get_config(gid)
        if tid in cfg[field]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"guild_id": gid, "updated_at": _utcnow()},
                "$addToSet": {field: tid},
            },
            upsert=True,
        )
        await self.invalidate_cache(gid)
        return True

    async def remove_whitelist(self, guild_id: int, target_type: str, target_id: int) -> bool:
        field = _WHITELIST_TARGET_ALIASES.get(str(target_type or "").strip().lower())
        if field is None:
            raise ValueError(f"Tipo de whitelist inválido: {target_type!r}. Usa 'channel' o 'role'.")
        gid = int(guild_id)
        tid = int(target_id)
        cfg = await self.get_config(gid)
        if tid not in cfg[field]:
            return False
        await self.db.filter_settings.update_one(
            {"guild_id": gid},
            {
                "$set": {"updated_at": _utcnow()},
                "$pull": {field: tid},
            },
        )
        await self.invalidate_cache(gid)
        return True

    async def set_logs_channel(self, guild_id: int, channel_id: Optional[int]) -> Optional[int]:
        gid = int(guild_id)
        cid = int(channel_id) if channel_id is not None else None
        if cid is None:
            await self.db.filter_settings.update_one(
                {"guild_id": gid},
                {"$set": {"guild_id": gid, "log_channel_id": None, "updated_at": _utcnow()}},
                upsert=True,
            )
        else:
            await self.db.filter_settings.update_one(
                {"guild_id": gid},
                {"$set": {"guild_id": gid, "log_channel_id": cid, "updated_at": _utcnow()}},
                upsert=True,
            )
        await self.invalidate_cache(gid)
        return cid

    async def set_anti_scam_options(
        self,
        guild_id: int,
        *,
        threshold: Optional[float] = None,
        action: Optional[str] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {"guild_id": gid, "updated_at": _utcnow()}
        if threshold is not None:
            val = float(threshold)
            if not (0.5 <= val <= 0.99):
                raise ValueError("El umbral de anti-scam debe estar entre 0.50 y 0.99.")
            updates["anti_scam_threshold"] = round(val, 2)
        if action is not None:
            act = str(action).strip().lower()
            if act not in self.VALID_SCAM_ACTIONS:
                raise ValueError(f"Acción inválida: {action!r}. Usa: {', '.join(self.VALID_SCAM_ACTIONS)}")
            updates["anti_scam_action"] = act
        await self.db.filter_settings.update_one({"guild_id": gid}, {"$set": updates}, upsert=True)
        await self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def set_flood_options(
        self,
        guild_id: int,
        *,
        enabled: Optional[bool] = None,
        max_messages: Optional[int] = None,
        window_seconds: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {"guild_id": gid, "updated_at": _utcnow()}
        if enabled is not None:
            updates["anti_flood"] = bool(enabled)
        if max_messages is not None:
            val = int(max_messages)
            if not (2 <= val <= 30):
                raise ValueError("El máximo de mensajes de flood debe estar entre 2 y 30.")
            updates["flood_max_messages"] = val
        if window_seconds is not None:
            win = int(window_seconds)
            if not (2 <= win <= 60):
                raise ValueError("La ventana de flood debe estar entre 2 y 60 segundos.")
            updates["flood_window_seconds"] = win
        if timeout_seconds is not None:
            tout = int(timeout_seconds)
            if not (0 <= tout <= 86400):
                raise ValueError("El timeout de flood debe estar entre 0 y 86400 segundos.")
            updates["flood_timeout_seconds"] = tout
        await self.db.filter_settings.update_one({"guild_id": gid}, {"$set": updates}, upsert=True)
        await self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def set_mass_mentions_options(
        self,
        guild_id: int,
        *,
        enabled: Optional[bool] = None,
        max_mentions: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {"guild_id": gid, "updated_at": _utcnow()}
        if enabled is not None:
            updates["anti_mass_mentions"] = bool(enabled)
        if max_mentions is not None:
            val = int(max_mentions)
            if not (2 <= val <= 50):
                raise ValueError("El límite de menciones debe estar entre 2 y 50.")
            updates["max_mentions"] = val
        if timeout_seconds is not None:
            tout = int(timeout_seconds)
            if not (0 <= tout <= 86400):
                raise ValueError("El timeout por menciones masivas debe estar entre 0 y 86400 segundos.")
            updates["mass_mentions_timeout_seconds"] = tout
        await self.db.filter_settings.update_one({"guild_id": gid}, {"$set": updates}, upsert=True)
        await self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def status_embed(self, guild_id: int, *, guild: Optional[Any] = None) -> discord.Embed:
        cfg = await self.get_config(guild_id)
        log_val = f"<#{cfg['log_channel_id']}>" if cfg["log_channel_id"] else "No configurado"
        domains = cfg["allowed_domains"]
        domains_val = ", ".join(f"`{d}`" for d in domains[:10]) if domains else "Ninguno"
        if len(domains) > 10:
            domains_val += f" (+{len(domains) - 10})"
        img_channels = cfg["image_only_channels"]
        img_val = ", ".join(f"<#{cid}>" for cid in img_channels[:8]) if img_channels else "Ninguno"
        wl_ch = cfg["whitelist_channels"]
        wl_rl = cfg["whitelist_roles"]
        wl_parts = []
        if wl_ch:
            wl_parts.append(f"Canales: {', '.join(f'<#{c}>' for c in wl_ch[:6])}")
        if wl_rl:
            wl_parts.append(f"Roles: {', '.join(f'<@&{r}>' for r in wl_rl[:6])}")
        wl_val = "\n".join(wl_parts) if wl_parts else "Ninguno"

        title = "Filtros de Contenido"
        if guild is not None and getattr(guild, "name", None):
            title = f"Filtros de Contenido — {guild.name}"

        return sec_embed(
            title=title,
            description="Estado actual de la protección de contenido.",
            fields=[
                ("Anti-Invitaciones", "Activo" if cfg["anti_invites"] else "Inactivo", True),
                ("Anti-Enlaces", "Activo" if cfg["anti_links"] else "Inactivo", True),
                ("Anti-Onion", "Activo" if cfg["anti_onion"] else "Inactivo", True),
                (
                    "Anti-Flood",
                    f"Activo (`{cfg['flood_max_messages']} msg/{cfg['flood_window_seconds']}s`)"
                    if cfg["anti_flood"]
                    else "Inactivo",
                    True,
                ),
                (
                    "Menciones Masivas",
                    f"Activo (máx `{cfg['max_mentions']}`)"
                    if cfg["anti_mass_mentions"]
                    else "Inactivo",
                    True,
                ),
                ("Anti-Scam", "Activo" if cfg["anti_scam"] else "Inactivo", True),
                ("Palabras prohibidas", f"`{len(cfg['banned_words'])}` registradas", True),
                ("Canal de logs", log_val, True),
                (
                    "Acción Anti-Scam",
                    f"`{cfg['anti_scam_action']}` (umbral `{int(cfg['anti_scam_threshold'] * 100)}%`)",
                    True,
                ),
                ("Dominios permitidos", domains_val, False),
                ("Canales solo imágenes", img_val, False),
                ("Whitelist de filtros", wl_val, False),
            ],
        )

    # ---------- Enforcement internals ----------

    async def is_exempt(self, message: Any, cfg: Optional[dict[str, Any]] = None) -> bool:
        guild = getattr(message, "guild", None)
        author = getattr(message, "author", None)
        if guild is None or author is None:
            return True

        author_id = getattr(author, "id", None)
        if author_id is not None:
            if author_id == getattr(guild, "owner_id", None):
                return True
            me = getattr(guild, "me", None)
            if me is not None and author_id == getattr(me, "id", None):
                return True

        perms = getattr(author, "guild_permissions", None)
        if perms is not None and (
            getattr(perms, "administrator", False) or getattr(perms, "manage_messages", False)
        ):
            return True

        if self.whitelist is not None:
            if await self.whitelist.is_whitelisted(guild.id, author, "all", guild=guild):
                return True

        settings = cfg if cfg is not None else await self.get_config(guild.id)

        channel = getattr(message, "channel", None)
        channel_id = getattr(channel, "id", None)
        if channel_id is not None and int(channel_id) in settings["whitelist_channels"]:
            return True

        author_roles = getattr(author, "roles", None) or ()
        role_ids = {int(getattr(r, "id", r)) for r in author_roles if getattr(r, "id", r) is not None}
        if role_ids and (role_ids & set(settings["whitelist_roles"])):
            return True

        return False

    def is_scam_candidate(
        self,
        message: Any,
        cfg: dict[str, Any],
        links: list[str],
        invites: list[str],
    ) -> bool:
        """Fast local pre-filter so normal chat never invokes AI quota."""
        content = str(getattr(message, "content", "") or "").strip()
        if not content:
            return False

        if SPOOFED_PHISHING_RE.search(content):
            return True

        if len(content) < 10:
            return False

        allowed_domains = cfg.get("allowed_domains", [])
        # Los enlaces .onion (Tor) no se penalizan por sí solos en el prefiltro anti-scam.
        untrusted_links = [
            lk
            for lk in links
            if not self.is_onion_link(lk) and not self.is_domain_allowed(lk, allowed_domains)
        ]
        keyword_hits = len(SCAM_KEYWORDS_RE.findall(content))

        now = _utcnow()
        created = _as_utc(getattr(message.author, "created_at", None))
        joined = _as_utc(getattr(message.author, "joined_at", None))
        account_days = max(0, (now - created).days) if created is not None else 365
        member_hours = max(0.0, (now - joined).total_seconds() / 3600.0) if joined is not None else 720.0
        is_new_member = account_days < 21 or member_hours < 48.0

        has_mass_ping = "@everyone" in content.lower() or "@here" in content.lower()

        if untrusted_links and (keyword_hits >= 1 or is_new_member or has_mass_ping):
            return True
        if invites and keyword_hits >= 1:
            return True
        if keyword_hits >= 2:
            return True
        if keyword_hits >= 1 and is_new_member:
            return True
        return False

    async def _delete_and_track(self, message: Any) -> bool:
        mid = int(getattr(message, "id", 0) or 0)
        recorded = _record_automod_deleted(self.bot, mid)
        try:
            await message.delete()
            return True
        except discord.HTTPException:
            if recorded:
                _unrecord_automod_deleted(self.bot, mid)
            return False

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

    async def _log_violation(
        self,
        message: Any,
        cfg: dict[str, Any],
        filter_name: str,
        detail: str,
    ) -> None:
        log_channel_id = cfg.get("log_channel_id")
        if not log_channel_id:
            return
        guild = getattr(message, "guild", None)
        if guild is None:
            return
        channel = guild.get_channel(log_channel_id)
        if channel is None:
            return
        author = message.author
        author_label = f"{getattr(author, 'mention', author.id)} (`{author.id}`)"
        chan_label = getattr(message.channel, "mention", f"<#{message.channel.id}>")
        snippet = sanitize_mentions(str(getattr(message, "content", "") or "N/A"))[:900]
        embed = sec_embed(
            title=f"Filtro — {filter_name}",
            description=detail[:400],
            fields=[
                ("Usuario", author_label, True),
                ("Canal", chan_label, True),
                ("Contenido", snippet or "N/A", False),
            ],
        )
        localize_embed(self._guild_lang(getattr(guild, "id", None)), embed)
        try:
            await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            pass

    async def _notify_channel(self, message: Any, notice: str) -> None:
        embed = warn_embed(notice, title="Mensaje bloqueado")
        guild_id = getattr(getattr(message, "guild", None), "id", None)
        localize_embed(self._guild_lang(guild_id), embed)
        try:
            await message.channel.send(embed=embed, delete_after=5, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            pass

    @staticmethod
    def _has_image_content(message: Any) -> bool:
        attachments = getattr(message, "attachments", None) or ()
        for att in attachments:
            ctype = str(getattr(att, "content_type", "") or "").lower()
            if ctype.startswith("image/"):
                return True
            fname = str(getattr(att, "filename", "") or "").lower()
            if any(fname.endswith(ext) for ext in IMAGE_EXTENSIONS):
                return True
        embeds = getattr(message, "embeds", None) or ()
        for emb in embeds:
            image = getattr(emb, "image", None)
            thumb = getattr(emb, "thumbnail", None)
            if (image and getattr(image, "url", None)) or (thumb and getattr(thumb, "url", None)):
                return True
        return False

    async def _handle_anti_scam(
        self,
        message: Any,
        cfg: dict[str, Any],
        links: list[str],
        invites: list[str],
    ) -> bool:
        if not self.is_scam_candidate(message, cfg, links, invites):
            return False

        content = str(getattr(message, "content", "") or "")
        # Si el mensaje solo contiene enlaces .onion y no hay patrones locales claros de phishing/scam,
        # no dejar que el clasificador anti-scam lo bloquee únicamente por ser un enlace Tor/.onion.
        if links and all(self.is_onion_link(lk) for lk in links) and not invites:
            local_check = _heuristic_scam(content)
            if not local_check.get("scam"):
                return False

        lang = self._guild_lang(getattr(getattr(message, "guild", None), "id", None))
        if self.ai is not None:
            res = await self.ai.analyze_scam(
                content,
                guild_id=message.guild.id,
                context={
                    "channel": getattr(message.channel, "name", str(message.channel.id)),
                    "has_links": bool(links),
                    "has_invites": bool(invites),
                },
                lang=lang,
            )
        else:
            res = _heuristic_scam(content)

        is_scam = bool(res.get("scam"))
        confidence = float(res.get("confidence", 0.0) or 0.0)
        reason = str(res.get("reason") or "Patrón sospechoso detectado.")
        threshold = float(cfg.get("anti_scam_threshold", 0.75))
        action = str(cfg.get("anti_scam_action", "delete")).lower()

        if not is_scam or confidence < threshold:
            if is_scam and confidence >= 0.55:
                await self._log_violation(
                    message,
                    cfg,
                    "Anti-Scam (Alerta)",
                    f"Confianza: `{int(confidence * 100)}%` | Motivo: {reason}",
                )
            return False

        if action == "alert":
            await self._log_violation(
                message,
                cfg,
                "Anti-Scam (Alerta)",
                f"Confianza: `{int(confidence * 100)}%` | Motivo: {reason} | Acción: solo alerta.",
            )
            return False

        deleted = await self._delete_and_track(message)
        applied = "mensaje eliminado" if deleted else "no se pudo eliminar"
        if action == "timeout" and hasattr(message.author, "timeout"):
            try:
                await message.author.timeout(
                    timedelta(minutes=10),
                    reason=f"Null Anti-Scam ({int(confidence * 100)}%): {reason[:120]}",
                )
                applied = f"{applied} + timeout 10m"
            except discord.HTTPException:
                pass

        await self._log_violation(
            message,
            cfg,
            "Anti-Scam",
            f"Confianza: `{int(confidence * 100)}%` | Motivo: {reason} | Acción: {applied}",
        )
        await self._notify_channel(
            message,
            "Mensaje bloqueado por protección anti-scam de Null.",
        )
        return deleted

    @staticmethod
    def _count_mentions(message: Any) -> int:
        content = str(getattr(message, "content", "") or "")
        user_ids: set[int] = set()
        for u in getattr(message, "mentions", None) or ():
            uid = getattr(u, "id", None)
            if isinstance(uid, int):
                user_ids.add(uid)
        for m in _USER_MENTION_RE.findall(content):
            user_ids.add(int(m))

        role_ids: set[int] = set()
        for r in getattr(message, "role_mentions", None) or ():
            rid = getattr(r, "id", None)
            if isinstance(rid, int):
                role_ids.add(rid)
        for m in _ROLE_MENTION_RE.findall(content):
            role_ids.add(int(m))

        total = len(user_ids) + len(role_ids)
        if bool(getattr(message, "mention_everyone", False)) or _EVERYONE_HERE_RE.search(content):
            total += 2
        return total

    async def _check_flood(self, message: Any, cfg: dict[str, Any]) -> bool:
        gid = int(message.guild.id)
        uid = int(message.author.id)
        max_msgs = int(cfg.get("flood_max_messages", 5))
        window = float(cfg.get("flood_window_seconds", 5))
        now = time.monotonic()

        key = (gid, uid)
        timestamps = [ts for ts in self._flood_buckets.get(key, []) if (now - ts) <= window]
        timestamps.append(now)
        self._flood_buckets[key] = timestamps

        if len(timestamps) < max_msgs:
            return False

        deleted = await self._delete_and_track(message)
        last_action = self._flood_action_debounce.get(key, 0.0)
        if (now - last_action) >= max(window, 5.0):
            self._flood_action_debounce[key] = now
            timeout_sec = int(cfg.get("flood_timeout_seconds", 60))
            applied = "mensaje eliminado" if deleted else "detectado"
            if timeout_sec > 0 and hasattr(message.author, "timeout"):
                try:
                    await message.author.timeout(
                        timedelta(seconds=timeout_sec),
                        reason=f"Null Anti-Flood ({len(timestamps)} mensajes en {int(window)}s)",
                    )
                    applied = f"{applied} + timeout {timeout_sec}s"
                except discord.HTTPException:
                    pass
            await self._log_violation(
                message,
                cfg,
                "Anti-Flood",
                f"Spam/flood detectado (`{len(timestamps)}` mensajes en `{int(window)}s`) | Acción: {applied}",
            )
            await self._notify_channel(message, "Envías mensajes demasiado rápido (anti-flood).")
        return True

    async def on_message(self, message: Any) -> bool:
        """Inspect a message against configured guild filters. Returns True if deleted/handled."""
        if message is None or getattr(message, "guild", None) is None:
            return False
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return False

        cfg = await self.get_config(message.guild.id)
        if not (
            cfg["anti_invites"]
            or cfg["anti_links"]
            or cfg["anti_onion"]
            or cfg["anti_flood"]
            or cfg["anti_mass_mentions"]
            or cfg["banned_words"]
            or cfg["image_only_channels"]
            or cfg["anti_scam"]
        ):
            return False

        if await self.is_exempt(message, cfg):
            return False

        # 0a. Anti-Flood / Anti-Spam burst detection
        if cfg["anti_flood"]:
            if await self._check_flood(message, cfg):
                return True

        # 0b. Anti-Mass Mentions (users + roles)
        if cfg["anti_mass_mentions"]:
            mention_count = self._count_mentions(message)
            max_m = int(cfg.get("max_mentions", 5))
            if mention_count >= max_m:
                deleted = await self._delete_and_track(message)
                timeout_sec = int(cfg.get("mass_mentions_timeout_seconds", 60))
                applied = "mensaje eliminado" if deleted else "detectado"
                if timeout_sec > 0 and hasattr(message.author, "timeout"):
                    try:
                        await message.author.timeout(
                            timedelta(seconds=timeout_sec),
                            reason=f"Null Anti-Menciones ({mention_count} menciones)",
                        )
                        applied = f"{applied} + timeout {timeout_sec}s"
                    except discord.HTTPException:
                        pass
                await self._log_violation(
                    message,
                    cfg,
                    "Menciones Masivas",
                    f"`{mention_count}` menciones (límite `{max_m}`) | Acción: {applied}",
                )
                await self._notify_channel(
                    message,
                    f"Demasiadas menciones en un solo mensaje (máximo {max_m - 1}).",
                )
                return deleted or True

        content = str(getattr(message, "content", "") or "")
        invites = INVITE_PATTERN.findall(content)
        links = LINK_PATTERN.findall(content)

        # 1. Anti-invites
        if cfg["anti_invites"] and invites:
            deleted = await self._delete_and_track(message)
            await self._log_violation(message, cfg, "Invitaciones", "Invitación de Discord bloqueada.")
            await self._notify_channel(message, "No puedes enviar invitaciones en este canal.")
            return deleted

        # 2. Anti-links (respecting allowed_domains)
        if cfg["anti_links"] and links:
            allowed_domains = cfg["allowed_domains"]
            if any(not self.is_domain_allowed(lk, allowed_domains) for lk in links):
                deleted = await self._delete_and_track(message)
                await self._log_violation(message, cfg, "Enlaces", "Enlace fuera de dominios permitidos.")
                await self._notify_channel(message, "No puedes enviar enlaces no autorizados en este canal.")
                return deleted

        # 2b. Anti-Onion (toggle opcional por servidor, desactivado por defecto)
        if cfg["anti_onion"] and (
            any(self.is_onion_link(lk) for lk in links) or bool(ONION_PATTERN.search(content))
        ):
            deleted = await self._delete_and_track(message)
            await self._log_violation(message, cfg, "Enlaces .onion", "Enlace Tor (.onion) bloqueado.")
            await self._notify_channel(message, "No puedes enviar enlaces `.onion` en este canal.")
            return deleted

        # 3. Banned words
        if cfg["banned_words"] and content:
            content_lower = content.lower()
            for word in cfg["banned_words"]:
                if word and word in content_lower:
                    deleted = await self._delete_and_track(message)
                    await self._log_violation(message, cfg, "Palabras", f"Palabra prohibida detectada: `{word}`")
                    await self._notify_channel(message, "Tu mensaje contenía una palabra prohibida.")
                    return deleted

        # 4. Image-only channels
        channel_id = getattr(getattr(message, "channel", None), "id", None)
        if channel_id is not None and int(channel_id) in cfg["image_only_channels"]:
            if not self._has_image_content(message):
                deleted = await self._delete_and_track(message)
                await self._log_violation(message, cfg, "Solo Imágenes", "Mensaje sin imagen en canal multimedia.")
                await self._notify_channel(message, "Este canal admite únicamente imágenes.")
                return deleted

        # 5. Two-stage Anti-Scam (local heuristics first, AI only on suspicious candidates)
        if cfg["anti_scam"]:
            return await self._handle_anti_scam(message, cfg, links, invites)

        return False


# ==============================================================================
# 2. AutoResponderEngine
# ==============================================================================


def _validate_regex_pattern(pattern: str, *, max_length: int = 150) -> re.Pattern[str]:
    if not pattern or len(pattern) > max_length:
        raise ValueError(f"El patrón regex debe tener entre 1 y {max_length} caracteres.")
    if (
        _NESTED_QUANTIFIER_RE.search(pattern)
        or _ADJACENT_QUANTIFIER_RE.search(pattern)
        or _BACKREF_QUANTIFIER_RE.search(pattern)
    ):
        raise ValueError("Patrón regex rechazado por riesgo de retroceso catastrófico (ReDoS).")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Expresión regular inválida: {exc}") from exc


async def _safe_regex_search(pattern: str, text: str, *, timeout: float = 0.08) -> bool:
    try:
        compiled = _validate_regex_pattern(pattern)
    except ValueError:
        return False

    clipped = text[: AutoResponderEngine.MAX_CONTENT_FOR_REGEX]

    def _run() -> bool:
        return bool(compiled.search(clipped))

    try:
        return await asyncio.wait_for(asyncio.to_thread(_run), timeout=timeout)
    except (asyncio.TimeoutError, Exception):
        return False


class AutoResponderEngine:
    """Per-guild auto-responder supporting 5 match modes, variables, anti-ping, and cooldowns."""

    VALID_MATCH_TYPES: tuple[str, ...] = ("exact", "contains", "startswith", "endswith", "regex")
    MAX_TRIGGERS_PER_GUILD = 50
    MAX_REGEX_LENGTH = 150
    MAX_CONTENT_FOR_REGEX = 1000
    DEFAULT_COOLDOWN_SECONDS = 3.0

    def __init__(
        self,
        db: SecurityDB,
        *,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
    ) -> None:
        self.db = db
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._cache: dict[int, list[dict[str, Any]]] = {}
        # {(guild_id, channel_id, trigger_key): monotonic_ts}
        self._cooldowns: dict[tuple[int, int, str], float] = {}

    def invalidate_cache(self, guild_id: int) -> None:
        self._cache.pop(int(guild_id), None)

    async def _load_enabled_triggers(self, guild_id: int) -> list[dict[str, Any]]:
        gid = int(guild_id)
        if gid in self._cache:
            return self._cache[gid]
        docs = await self.db.autoresponder.find({"guild_id": gid, "enabled": True}).to_list(length=None)
        self._cache[gid] = docs
        return docs

    @staticmethod
    def _normalize_trigger(trigger: str) -> str:
        return str(trigger or "").strip().lower()

    @staticmethod
    def render_response(template: str, message: Any) -> str:
        """Substitute `{user}`, `{username}`, `{guild}`, `{channel}` and sanitize mass/role pings."""
        author = getattr(message, "author", None)
        guild = getattr(message, "guild", None)
        channel = getattr(message, "channel", None)

        user_mention = getattr(author, "mention", "") if author is not None else ""
        username = (
            getattr(author, "name", None)
            or getattr(author, "display_name", "")
            if author is not None
            else ""
        )
        guild_name = getattr(guild, "name", "") if guild is not None else ""
        channel_mention = getattr(channel, "mention", "") if channel is not None else ""

        rendered = str(template or "")
        replacements = {
            "{user}": str(user_mention),
            "{username}": str(username),
            "{guild}": str(guild_name),
            "{server}": str(guild_name),
            "{channel}": str(channel_mention),
        }
        for token, val in replacements.items():
            if token in rendered:
                rendered = rendered.replace(token, val)
        return sanitize_mentions(rendered)[:2000]

    def _check_and_touch_cooldown(
        self,
        guild_id: int,
        channel_id: int,
        trigger_key: str,
        *,
        now: Optional[float] = None,
    ) -> bool:
        """Return True if allowed to fire (and records timestamp); False if still on cooldown."""
        if self.cooldown_seconds <= 0:
            return True
        ts = time.monotonic() if now is None else float(now)
        key = (int(guild_id), int(channel_id), trigger_key)
        last = self._cooldowns.get(key)
        if last is not None and (ts - last) < self.cooldown_seconds:
            return False
        if len(self._cooldowns) > 1024:
            cutoff = ts - max(self.cooldown_seconds * 4.0, 30.0)
            for k in [k for k, v in self._cooldowns.items() if v < cutoff]:
                self._cooldowns.pop(k, None)
        self._cooldowns[key] = ts
        return True

    async def _matches(self, trigger_doc: dict[str, Any], content: str) -> bool:
        match_type = str(trigger_doc.get("match_type") or "contains").lower()
        raw_trigger = str(trigger_doc.get("raw_trigger") or trigger_doc.get("trigger") or "")
        trig_lower = raw_trigger.lower()
        content_lower = content.lower()

        if match_type == "exact":
            return content_lower == trig_lower
        if match_type == "startswith":
            return content_lower.startswith(trig_lower)
        if match_type == "endswith":
            return content_lower.endswith(trig_lower)
        if match_type == "regex":
            return await _safe_regex_search(raw_trigger, content)
        return trig_lower in content_lower

    async def on_message(self, bot: Any, message: Any) -> bool:
        """Check incoming message against enabled triggers and reply if matched."""
        if message is None or getattr(message, "guild", None) is None:
            return False
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return False

        content = str(getattr(message, "content", "") or "")
        if not content:
            return False

        guild_id = int(message.guild.id)
        triggers = await self._load_enabled_triggers(guild_id)
        if not triggers:
            return False

        channel_id = int(getattr(getattr(message, "channel", None), "id", 0) or 0)

        for trig in triggers:
            if not await self._matches(trig, content):
                continue

            trig_key = str(trig.get("trigger") or "").lower()
            if not self._check_and_touch_cooldown(guild_id, channel_id, trig_key):
                return False

            rendered = self.render_response(str(trig.get("response") or ""), message)
            if not rendered:
                return False

            try:
                if trig.get("reply", True) and hasattr(message, "reply"):
                    await message.reply(rendered, mention_author=False, allowed_mentions=NO_MENTIONS)
                else:
                    await message.channel.send(rendered, allowed_mentions=NO_MENTIONS)
            except discord.HTTPException:
                return False

            await self.db.autoresponder.update_one(
                {"guild_id": guild_id, "trigger": trig_key},
                {"$inc": {"uses": 1}},
            )
            trig["uses"] = int(trig.get("uses", 0)) + 1
            return True

        return False

    # ---------- CRUD methods ----------

    async def add_trigger(
        self,
        guild_id: int,
        trigger: str,
        response: str,
        *,
        match_type: str = "contains",
        enabled: bool = True,
        reply: bool = True,
        created_by: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        raw_trigger = str(trigger or "").strip()
        trig_key = self._normalize_trigger(raw_trigger)
        resp_text = str(response or "").strip()
        mtype = str(match_type or "contains").strip().lower()

        if not trig_key or len(raw_trigger) > 150:
            raise ValueError("El trigger debe tener entre 1 y 150 caracteres.")
        if not resp_text or len(resp_text) > 2000:
            raise ValueError("La respuesta debe tener entre 1 y 2000 caracteres.")
        if mtype not in self.VALID_MATCH_TYPES:
            raise ValueError(f"Tipo inválido: {mtype!r}. Usa: {', '.join(self.VALID_MATCH_TYPES)}")
        if mtype == "regex":
            _validate_regex_pattern(raw_trigger, max_length=self.MAX_REGEX_LENGTH)

        existing = await self.db.autoresponder.find_one({"guild_id": gid, "trigger": trig_key})
        if existing is not None:
            raise ValueError(f"Ya existe un trigger para `{trig_key}`.")

        count = await self.db.autoresponder.count_documents({"guild_id": gid})
        if count >= self.MAX_TRIGGERS_PER_GUILD:
            raise ValueError(f"Límite máximo de {self.MAX_TRIGGERS_PER_GUILD} auto-respuestas alcanzado.")

        now = _utcnow()
        doc: dict[str, Any] = {
            "guild_id": gid,
            "trigger": trig_key,
            "raw_trigger": raw_trigger,
            "response": resp_text,
            "match_type": mtype,
            "enabled": bool(enabled),
            "reply": bool(reply),
            "uses": 0,
            "created_by": int(created_by) if created_by is not None else None,
            "created_at": now,
            "updated_at": now,
        }
        res = await self.db.autoresponder.insert_one(doc)
        doc["_id"] = res.inserted_id
        self.invalidate_cache(gid)
        return doc

    async def remove_trigger(self, guild_id: int, trigger: str) -> bool:
        gid = int(guild_id)
        trig_key = self._normalize_trigger(trigger)
        res = await self.db.autoresponder.delete_one({"guild_id": gid, "trigger": trig_key})
        if res.deleted_count > 0:
            self.invalidate_cache(gid)
            return True
        return False

    async def edit_trigger(self, guild_id: int, trigger: str, response: str) -> Optional[dict[str, Any]]:
        gid = int(guild_id)
        trig_key = self._normalize_trigger(trigger)
        resp_text = str(response or "").strip()
        if not resp_text or len(resp_text) > 2000:
            raise ValueError("La respuesta debe tener entre 1 y 2000 caracteres.")
        updated = await self.db.autoresponder.find_one_and_update(
            {"guild_id": gid, "trigger": trig_key},
            {"$set": {"response": resp_text, "updated_at": _utcnow()}},
            return_document=True,
        )
        if updated is not None:
            self.invalidate_cache(gid)
        return updated

    async def list_triggers(
        self,
        guild_id: int,
        *,
        only_enabled: bool = False,
    ) -> list[dict[str, Any]]:
        gid = int(guild_id)
        flt: dict[str, Any] = {"guild_id": gid}
        if only_enabled:
            flt["enabled"] = True
        return (
            await self.db.autoresponder.find(flt)
            .sort([("uses", -1), ("trigger", 1)])
            .to_list(length=None)
        )

    async def get_trigger(self, guild_id: int, trigger: str) -> Optional[dict[str, Any]]:
        gid = int(guild_id)
        trig_key = self._normalize_trigger(trigger)
        return await self.db.autoresponder.find_one({"guild_id": gid, "trigger": trig_key})

    async def toggle_trigger(
        self,
        guild_id: int,
        trigger: str,
        enabled: Optional[bool] = None,
    ) -> Optional[bool]:
        gid = int(guild_id)
        trig_key = self._normalize_trigger(trigger)
        doc = await self.db.autoresponder.find_one({"guild_id": gid, "trigger": trig_key})
        if doc is None:
            return None
        new_state = (not bool(doc.get("enabled", True))) if enabled is None else bool(enabled)
        await self.db.autoresponder.update_one(
            {"guild_id": gid, "trigger": trig_key},
            {"$set": {"enabled": new_state, "updated_at": _utcnow()}},
        )
        self.invalidate_cache(gid)
        return new_state

    async def set_match_type(
        self,
        guild_id: int,
        trigger: str,
        match_type: str,
    ) -> Optional[dict[str, Any]]:
        gid = int(guild_id)
        trig_key = self._normalize_trigger(trigger)
        mtype = str(match_type or "").strip().lower()
        if mtype not in self.VALID_MATCH_TYPES:
            raise ValueError(f"Tipo inválido: {mtype!r}. Usa: {', '.join(self.VALID_MATCH_TYPES)}")

        doc = await self.db.autoresponder.find_one({"guild_id": gid, "trigger": trig_key})
        if doc is None:
            return None
        if mtype == "regex":
            raw_pattern = str(doc.get("raw_trigger") or doc.get("trigger") or "")
            _validate_regex_pattern(raw_pattern, max_length=self.MAX_REGEX_LENGTH)

        updated = await self.db.autoresponder.find_one_and_update(
            {"guild_id": gid, "trigger": trig_key},
            {"$set": {"match_type": mtype, "updated_at": _utcnow()}},
            return_document=True,
        )
        if updated is not None:
            self.invalidate_cache(gid)
        return updated

    async def clear_triggers(self, guild_id: int) -> int:
        gid = int(guild_id)
        res = await self.db.autoresponder.delete_many({"guild_id": gid})
        self.invalidate_cache(gid)
        return int(res.deleted_count)

    async def list_embed(self, guild_id: int, *, guild: Optional[Any] = None) -> discord.Embed:
        triggers = await self.list_triggers(guild_id)
        title = "Auto-Respuestas"
        if guild is not None and getattr(guild, "name", None):
            title = f"Auto-Respuestas — {guild.name}"
        if not triggers:
            return sec_embed(title=title, description="No hay auto-respuestas configuradas.")
        lines = []
        for idx, t in enumerate(triggers[:20], 1):
            state = "Activo" if t.get("enabled", True) else "Inactivo"
            lines.append(
                f"`{idx}.` `{t['trigger']}` · `{t.get('match_type', 'contains')}` · {state} ({t.get('uses', 0)} usos)"
            )
        extra = f"\n… y {len(triggers) - 20} más." if len(triggers) > 20 else ""
        return sec_embed(title=title, description="\n".join(lines) + extra)


# ==============================================================================
# 3. AutoRoleEngine
# ==============================================================================


class AutoRoleEngine:
    """Per-guild automatic join roles (human/bot aware) for Null."""

    VALID_TARGETS: tuple[str, ...] = ("human", "bot", "all")
    MAX_ROLES_PER_GUILD = 10

    def __init__(self, db: SecurityDB) -> None:
        self.db = db
        # {guild_id: {"human": list[int], "bot": list[int]}}
        self._cache: dict[int, dict[str, list[int]]] = {}

    def invalidate_cache(self, guild_id: int) -> None:
        self._cache.pop(int(guild_id), None)

    @classmethod
    def _normalize_target(cls, target: str) -> str:
        t = str(target or "human").strip().lower()
        aliases = {"humans": "human", "bots": "bot", "both": "all", "todos": "all"}
        t = aliases.get(t, t)
        if t not in cls.VALID_TARGETS:
            raise ValueError(f"Destino inválido: {target!r}. Usa: {', '.join(cls.VALID_TARGETS)}")
        return t

    async def get_config(self, guild_id: int) -> dict[str, list[int]]:
        gid = int(guild_id)
        if gid in self._cache:
            return copy.deepcopy(self._cache[gid])
        doc = await self.db.autoroles.find_one({"guild_id": gid})
        human = [int(r) for r in ((doc or {}).get("roles") or []) if r is not None]
        bot = [int(r) for r in ((doc or {}).get("bot_roles") or []) if r is not None]
        cfg = {"human": human, "bot": bot}
        self._cache[gid] = cfg
        return copy.deepcopy(cfg)

    async def add_role(self, guild_id: int, role_id: int, *, target: str = "human") -> bool:
        gid = int(guild_id)
        rid = int(role_id)
        t = self._normalize_target(target)
        cfg = await self.get_config(gid)

        fields: list[str] = []
        if t in ("human", "all") and rid not in cfg["human"]:
            if len(cfg["human"]) >= self.MAX_ROLES_PER_GUILD:
                raise ValueError(f"Máximo {self.MAX_ROLES_PER_GUILD} autoroles por servidor.")
            fields.append("roles")
        if t in ("bot", "all") and rid not in cfg["bot"]:
            if len(cfg["bot"]) >= self.MAX_ROLES_PER_GUILD:
                raise ValueError(f"Máximo {self.MAX_ROLES_PER_GUILD} autoroles de bots por servidor.")
            fields.append("bot_roles")

        if not fields:
            return False

        add_to_set = {f: rid for f in fields}
        await self.db.autoroles.update_one(
            {"guild_id": gid},
            {
                "$set": {"guild_id": gid, "updated_at": _utcnow()},
                "$addToSet": add_to_set,
            },
            upsert=True,
        )
        self.invalidate_cache(gid)
        return True

    async def remove_role(self, guild_id: int, role_id: int, *, target: str = "human") -> bool:
        gid = int(guild_id)
        rid = int(role_id)
        t = self._normalize_target(target)
        cfg = await self.get_config(gid)

        pull: dict[str, int] = {}
        if t in ("human", "all") and rid in cfg["human"]:
            pull["roles"] = rid
        if t in ("bot", "all") and rid in cfg["bot"]:
            pull["bot_roles"] = rid
        if not pull:
            return False

        await self.db.autoroles.update_one(
            {"guild_id": gid},
            {
                "$set": {"updated_at": _utcnow()},
                "$pull": pull,
            },
        )
        self.invalidate_cache(gid)
        return True

    async def list_roles(self, guild_id: int, *, target: str = "human") -> list[int]:
        t = self._normalize_target(target)
        cfg = await self.get_config(guild_id)
        if t == "human":
            return list(cfg["human"])
        if t == "bot":
            return list(cfg["bot"])
        seen: set[int] = set()
        merged: list[int] = []
        for rid in cfg["human"] + cfg["bot"]:
            if rid not in seen:
                seen.add(rid)
                merged.append(rid)
        return merged

    async def clear_roles(self, guild_id: int, *, target: str = "all") -> int:
        gid = int(guild_id)
        t = self._normalize_target(target)
        cfg = await self.get_config(gid)

        if t == "all":
            removed = len(cfg["human"]) + len(cfg["bot"])
            await self.db.autoroles.delete_one({"guild_id": gid})
            self.invalidate_cache(gid)
            return removed

        field = "roles" if t == "human" else "bot_roles"
        removed = len(cfg[t])
        await self.db.autoroles.update_one(
            {"guild_id": gid},
            {"$set": {field: [], "updated_at": _utcnow()}},
        )
        self.invalidate_cache(gid)
        return removed

    async def set_flood_options(
        self,
        guild_id: int,
        *,
        enabled: Optional[bool] = None,
        max_messages: Optional[int] = None,
        window_seconds: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {"guild_id": gid, "updated_at": _utcnow()}
        if enabled is not None:
            updates["anti_flood"] = bool(enabled)
        if max_messages is not None:
            val = int(max_messages)
            if not (2 <= val <= 30):
                raise ValueError("El máximo de mensajes de flood debe estar entre 2 y 30.")
            updates["flood_max_messages"] = val
        if window_seconds is not None:
            win = int(window_seconds)
            if not (2 <= win <= 60):
                raise ValueError("La ventana de flood debe estar entre 2 y 60 segundos.")
            updates["flood_window_seconds"] = win
        if timeout_seconds is not None:
            tout = int(timeout_seconds)
            if not (0 <= tout <= 86400):
                raise ValueError("El timeout de flood debe estar entre 0 y 86400 segundos.")
            updates["flood_timeout_seconds"] = tout
        await self.db.filter_settings.update_one({"guild_id": gid}, {"$set": updates}, upsert=True)
        await self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def set_mass_mentions_options(
        self,
        guild_id: int,
        *,
        enabled: Optional[bool] = None,
        max_mentions: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        updates: dict[str, Any] = {"guild_id": gid, "updated_at": _utcnow()}
        if enabled is not None:
            updates["anti_mass_mentions"] = bool(enabled)
        if max_mentions is not None:
            val = int(max_mentions)
            if not (2 <= val <= 50):
                raise ValueError("El límite de menciones debe estar entre 2 y 50.")
            updates["max_mentions"] = val
        if timeout_seconds is not None:
            tout = int(timeout_seconds)
            if not (0 <= tout <= 86400):
                raise ValueError("El timeout por menciones masivas debe estar entre 0 y 86400 segundos.")
            updates["mass_mentions_timeout_seconds"] = tout
        await self.db.filter_settings.update_one({"guild_id": gid}, {"$set": updates}, upsert=True)
        await self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def status_embed(self, guild_id: int, *, guild: Optional[Any] = None) -> discord.Embed:
        cfg = await self.get_config(guild_id)
        human_val = "\n".join(f"- <@&{rid}> (`{rid}`)" for rid in cfg["human"]) or "Ninguno"
        bot_val = "\n".join(f"- <@&{rid}> (`{rid}`)" for rid in cfg["bot"]) or "Ninguno"
        title = "Autoroles"
        if guild is not None and getattr(guild, "name", None):
            title = f"Autoroles — {guild.name}"
        return sec_embed(
            title=title,
            description="Roles asignados automáticamente al ingresar al servidor.",
            fields=[
                ("Miembros", human_val, False),
                ("Bots", bot_val, False),
            ],
        )

    async def on_member_join(self, member: Any) -> list[int]:
        """Assign configured join roles to `member`, respecting bot role hierarchy and catching Forbidden."""
        if member is None or getattr(member, "guild", None) is None:
            return []

        guild = member.guild
        target = "bot" if getattr(member, "bot", False) else "human"
        role_ids = await self.list_roles(guild.id, target=target)
        if not role_ids:
            return []

        me = getattr(guild, "me", None)
        bot_top_role = getattr(me, "top_role", None) if me is not None else None
        existing_ids = {
            int(getattr(r, "id", r))
            for r in (getattr(member, "roles", None) or ())
            if getattr(r, "id", r) is not None
        }

        roles_to_add: list[Any] = []
        for rid in role_ids:
            if rid in existing_ids:
                continue
            role = guild.get_role(rid)
            if role is None:
                continue
            if getattr(role, "managed", False):
                continue
            is_default = getattr(role, "is_default", None)
            if callable(is_default) and is_default():
                continue
            if bot_top_role is not None:
                try:
                    if not (role < bot_top_role):
                        continue
                except TypeError:
                    if getattr(role, "position", 0) >= getattr(bot_top_role, "position", 0):
                        continue
            roles_to_add.append(role)

        if not roles_to_add:
            return []

        try:
            await member.add_roles(*roles_to_add, reason="Null Autorole")
            return [int(r.id) for r in roles_to_add]
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("[AutoRole] No se pudieron asignar roles en guild=%s: %s", guild.id, exc)
            return []
