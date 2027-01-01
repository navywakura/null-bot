"""Whitelist and FakePerms access control managers for Null security."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional, Union

from .storage import MemoryCache, SecurityDB

# Canonical Antinuke / security virtual whitelist permissions
WHITELIST_ACTIONS: tuple[str, ...] = (
    "ban",
    "kick",
    "timeout",
    "channel_create",
    "channel_delete",
    "channel_update",
    "role_create",
    "role_delete",
    "role_update",
    "guild_update",
    "webhook",
    "emoji",
    "emoji_delete",
    "sticker",
    "sticker_delete",
    "everyone",
    "bot_add",
    "integration",
)

WHITELIST_PERMS: tuple[str, ...] = (
    *WHITELIST_ACTIONS,
    "all",
    "antinuke_bypass",
    "security_manage",
    "skeleton",
    "ai_tools",
)

WHITELIST_PRESETS: dict[str, list[str]] = {
    "admin": [
        *WHITELIST_ACTIONS,
        "all",
        "antinuke_bypass",
        "security_manage",
        "skeleton",
        "ai_tools",
    ],
    "mod": [
        "ban",
        "kick",
        "timeout",
        "everyone",
        "webhook",
    ],
    "helper": [
        "kick",
        "everyone",
    ],
    "all": [
        *WHITELIST_ACTIONS,
        "all",
        "antinuke_bypass",
    ],
    "bypass": [
        "all",
        "antinuke_bypass",
    ],
    "security": [
        "all",
        "antinuke_bypass",
        "security_manage",
        "skeleton",
        "ai_tools",
    ],
}

WHITELIST_ALIASES: dict[str, str] = {
    "an": "antinuke_bypass",
    "antinuke": "antinuke_bypass",
    "bypass_antinuke": "antinuke_bypass",
    "full": "all",
    "*": "all",
    "trusted_admin": "admin",
    "sec": "security_manage",
    "ai": "ai_tools",
    "audit": "ai_tools",
    "bot": "bot_add",
    "antibot": "bot_add",
    "webhooks": "webhook",
    "emojis": "emoji",
    "borrar_emojis": "emoji_delete",
    "delete_emojis": "emoji_delete",
    "stickers": "sticker",
    "borrar_stickers": "sticker_delete",
    "delete_stickers": "sticker_delete",
    "massping": "everyone",
    "here": "everyone",
    "editar_roles": "role_update",
    "modificar_roles": "role_update",
    "update_roles": "role_update",
    "silenciar": "timeout",
    "timeouts": "timeout",
    "aislar": "timeout",
    "mute": "timeout",
    "integracion": "integration",
    "integraciones": "integration",
    "integrations": "integration",
    "apps": "integration",
}


def _normalize_token(token: str) -> str:
    norm = str(token or "").strip().lower()
    norm = norm.replace("-", "_").replace(" ", "_")
    norm = re.sub(r"_+", "_", norm)
    return norm


def _extract_member_id(member: Any) -> int:
    if isinstance(member, int):
        return member
    return int(getattr(member, "id", 0))


def _extract_role_ids(member: Any) -> set[int]:
    roles = getattr(member, "roles", None) or ()
    result: set[int] = set()
    for role in roles:
        rid = role if isinstance(role, int) else getattr(role, "id", None)
        if rid is not None:
            result.add(int(rid))
    return result


class WhitelistManager:
    """Owner-controlled virtual whitelist, role bypass, and trusted admin manager."""

    PERMS = WHITELIST_PERMS
    ACTIONS = WHITELIST_ACTIONS
    PRESETS = WHITELIST_PRESETS
    ALIASES = WHITELIST_ALIASES

    def __init__(
        self,
        db: SecurityDB,
        cache: Optional[MemoryCache] = None,
        *,
        bot_id: Optional[int] = None,
    ) -> None:
        self.db = db
        self.cache = cache
        self.bot_id = int(bot_id) if bot_id is not None else None
        # {guild_id: {user_id: set[str]}}
        self._user_perms: dict[int, dict[int, set[str]]] = {}
        # {guild_id: set[int]}
        self._role_bypass: dict[int, set[int]] = {}
        # {guild_id: set[int]}
        self._trusted: dict[int, set[int]] = {}

    def expand_permissions(self, raw_tokens: Union[str, Iterable[str]]) -> list[str]:
        tokens: Iterable[str] = [raw_tokens] if isinstance(raw_tokens, str) else raw_tokens
        resolved: set[str] = set()
        for raw in tokens:
            for piece in str(raw or "").replace(",", " ").split():
                tok = _normalize_token(piece)
                if not tok:
                    continue
                tok = WHITELIST_ALIASES.get(tok, tok)
                if tok in WHITELIST_PRESETS:
                    resolved.update(WHITELIST_PRESETS[tok])
                else:
                    resolved.add(tok)
        return sorted(resolved)

    async def _ensure_users_loaded(self, guild_id: int) -> dict[int, set[str]]:
        gid = int(guild_id)
        if gid in self._user_perms:
            return self._user_perms[gid]
        mapping: dict[int, set[str]] = {}
        async for doc in self.db.virtual_whitelist.find({"guild_id": gid}):
            uid = int(doc["user_id"])
            perms = {_normalize_token(p) for p in (doc.get("permissions") or []) if p}
            if perms:
                mapping[uid] = perms
        self._user_perms[gid] = mapping
        return mapping

    async def _ensure_roles_loaded(self, guild_id: int) -> set[int]:
        gid = int(guild_id)
        if gid in self._role_bypass:
            return self._role_bypass[gid]
        docs = await self.db.antinuke_whitelist.find(
            {"guild_id": gid, "role_id": {"$exists": True}}
        ).to_list(length=None)
        roles = {int(d["role_id"]) for d in docs if d.get("role_id") is not None}
        self._role_bypass[gid] = roles
        return roles

    async def _ensure_trusted_loaded(self, guild_id: int) -> set[int]:
        gid = int(guild_id)
        if gid in self._trusted:
            return self._trusted[gid]
        docs = await self.db.trusted_users.find({"guild_id": gid}).to_list(length=None)
        trusted = {int(d["user_id"]) for d in docs if d.get("user_id") is not None}
        self._trusted[gid] = trusted
        return trusted

    async def _invalidate_cache(self, guild_id: int) -> None:
        if self.cache is not None:
            await self.cache.delete(f"{self.cache.PREFIX_ANTINUKE}whitelist:{int(guild_id)}")

    async def sync_cache(self) -> None:
        new_users: dict[int, dict[int, set[str]]] = {}
        async for doc in self.db.virtual_whitelist.find({}):
            gid = int(doc["guild_id"])
            uid = int(doc["user_id"])
            perms = {_normalize_token(p) for p in (doc.get("permissions") or []) if p}
            if perms:
                new_users.setdefault(gid, {})[uid] = perms
        self._user_perms = new_users

        new_roles: dict[int, set[int]] = {}
        async for doc in self.db.antinuke_whitelist.find({"role_id": {"$exists": True}}):
            gid = int(doc["guild_id"])
            rid = int(doc["role_id"])
            new_roles.setdefault(gid, set()).add(rid)
        self._role_bypass = new_roles

        new_trusted: dict[int, set[int]] = {}
        async for doc in self.db.trusted_users.find({}):
            gid = int(doc["guild_id"])
            uid = int(doc["user_id"])
            new_trusted.setdefault(gid, set()).add(uid)
        self._trusted = new_trusted

    # ---------- User virtual permissions ----------

    async def grant(
        self,
        guild_id: int,
        user_id: int,
        permissions: Union[str, Iterable[str]] = ("all",),
        *,
        granted_by: Optional[int] = None,
    ) -> list[str]:
        gid = int(guild_id)
        uid = int(user_id)
        to_grant = self.expand_permissions(permissions)
        if not to_grant:
            to_grant = list(WHITELIST_PRESETS["all"])

        mapping = await self._ensure_users_loaded(gid)
        merged = sorted(mapping.get(uid, set()) | set(to_grant))
        now = datetime.now(timezone.utc)
        await self.db.virtual_whitelist.update_one(
            {"guild_id": gid, "user_id": uid},
            {
                "$set": {
                    "guild_id": gid,
                    "user_id": uid,
                    "permissions": merged,
                    "granted_by": int(granted_by) if granted_by is not None else None,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        mapping[uid] = set(merged)
        await self._invalidate_cache(gid)
        return merged

    async def revoke(
        self,
        guild_id: int,
        user_id: int,
        permissions: Optional[Union[str, Iterable[str]]] = None,
    ) -> list[str]:
        gid = int(guild_id)
        uid = int(user_id)
        mapping = await self._ensure_users_loaded(gid)
        existing = set(mapping.get(uid, set()))

        raw_list = (
            []
            if permissions is None
            else ([permissions] if isinstance(permissions, str) else list(permissions))
        )
        remove_all = not raw_list or any(_normalize_token(p) in {"all", "*"} for p in raw_list)
        if remove_all:
            await self.db.virtual_whitelist.delete_one({"guild_id": gid, "user_id": uid})
            await self.db.antinuke_whitelist.delete_many({"guild_id": gid, "user_id": uid})
            mapping.pop(uid, None)
            await self._invalidate_cache(gid)
            return []

        to_remove = set(self.expand_permissions(raw_list))
        remaining = sorted(existing - to_remove)
        if not remaining:
            await self.db.virtual_whitelist.delete_one({"guild_id": gid, "user_id": uid})
            mapping.pop(uid, None)
        else:
            await self.db.virtual_whitelist.update_one(
                {"guild_id": gid, "user_id": uid},
                {"$set": {"permissions": remaining, "updated_at": datetime.now(timezone.utc)}},
            )
            mapping[uid] = set(remaining)

        await self._invalidate_cache(gid)
        return remaining

    async def get_permissions(self, guild_id: int, user_id: int) -> set[str]:
        mapping = await self._ensure_users_loaded(guild_id)
        return set(mapping.get(int(user_id), set()))

    async def has_virtual_perm(self, guild_id: int, user_id: int, perm: str) -> bool:
        perms = await self.get_permissions(guild_id, user_id)
        if not perms:
            return False
        req = _normalize_token(perm)
        req = WHITELIST_ALIASES.get(req, req)
        if req in perms:
            return True
        if req == "emoji_delete" and "emoji" in perms:
            return True
        if req == "sticker_delete" and "sticker" in perms:
            return True
        if "all" in perms or "antinuke_bypass" in perms:
            return req in WHITELIST_ACTIONS or req in {"all", "antinuke_bypass"}
        return False

    async def list_users(self, guild_id: int) -> dict[int, list[str]]:
        mapping = await self._ensure_users_loaded(guild_id)
        return {uid: sorted(perms) for uid, perms in sorted(mapping.items())}

    # ---------- Role-based bypass ----------

    async def add_role(
        self,
        guild_id: int,
        role_id: int,
        *,
        added_by: Optional[int] = None,
    ) -> bool:
        gid = int(guild_id)
        rid = int(role_id)
        roles = await self._ensure_roles_loaded(gid)
        if rid in roles:
            return False
        await self.db.antinuke_whitelist.insert_one(
            {
                "guild_id": gid,
                "role_id": rid,
                "type": "role",
                "added_by": int(added_by) if added_by is not None else None,
                "added_at": datetime.now(timezone.utc),
            }
        )
        roles.add(rid)
        await self._invalidate_cache(gid)
        return True

    async def remove_role(self, guild_id: int, role_id: int) -> bool:
        gid = int(guild_id)
        rid = int(role_id)
        res = await self.db.antinuke_whitelist.delete_many({"guild_id": gid, "role_id": rid})
        roles = await self._ensure_roles_loaded(gid)
        existed = rid in roles or res.deleted_count > 0
        roles.discard(rid)
        if existed:
            await self._invalidate_cache(gid)
        return existed

    async def list_roles(self, guild_id: int) -> list[int]:
        roles = await self._ensure_roles_loaded(guild_id)
        return sorted(roles)

    # ---------- Trusted users ----------

    async def add_trusted(
        self,
        guild_id: int,
        user_id: int,
        *,
        added_by: Optional[int] = None,
    ) -> bool:
        gid = int(guild_id)
        uid = int(user_id)
        trusted = await self._ensure_trusted_loaded(gid)
        if uid in trusted:
            return False
        await self.db.trusted_users.update_one(
            {"guild_id": gid, "user_id": uid},
            {
                "$set": {
                    "guild_id": gid,
                    "user_id": uid,
                    "added_by": int(added_by) if added_by is not None else None,
                    "added_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )
        trusted.add(uid)
        await self._invalidate_cache(gid)
        return True

    async def remove_trusted(self, guild_id: int, user_id: int) -> bool:
        gid = int(guild_id)
        uid = int(user_id)
        res = await self.db.trusted_users.delete_many({"guild_id": gid, "user_id": uid})
        trusted = await self._ensure_trusted_loaded(gid)
        existed = uid in trusted or res.deleted_count > 0
        trusted.discard(uid)
        if existed:
            await self._invalidate_cache(gid)
        return existed

    async def list_trusted(self, guild_id: int) -> list[int]:
        trusted = await self._ensure_trusted_loaded(guild_id)
        return sorted(trusted)

    async def is_trusted(
        self,
        guild_id: int,
        user_id: int,
        *,
        owner_id: Optional[int] = None,
    ) -> bool:
        uid = int(user_id)
        if owner_id is not None and uid == int(owner_id):
            return True
        trusted = await self._ensure_trusted_loaded(guild_id)
        if uid in trusted:
            return True
        perms = await self.get_permissions(guild_id, uid)
        return "security_manage" in perms

    # ---------- Clearing & queries ----------

    async def clear(self, guild_id: int) -> None:
        gid = int(guild_id)
        await self.db.virtual_whitelist.delete_many({"guild_id": gid})
        await self.db.antinuke_whitelist.delete_many({"guild_id": gid})
        await self.db.trusted_users.delete_many({"guild_id": gid})
        self._user_perms[gid] = {}
        self._role_bypass[gid] = set()
        self._trusted[gid] = set()
        await self._invalidate_cache(gid)

    async def get_guild_summary(self, guild_id: int) -> dict[str, Any]:
        return {
            "users": await self.list_users(guild_id),
            "roles": await self.list_roles(guild_id),
            "trusted": await self.list_trusted(guild_id),
        }

    async def is_whitelisted(
        self,
        guild_id: int,
        member: Any,
        action: str = "all",
        *,
        guild: Optional[Any] = None,
        bot_id: Optional[int] = None,
    ) -> bool:
        """Return True if member is exempt from security enforcement for `action`.

        Always returns True for the guild owner and for the bot itself.
        """
        gid = int(guild_id)
        uid = _extract_member_id(member)
        if not uid:
            return False

        resolved_guild = guild if guild is not None else getattr(member, "guild", None)
        if resolved_guild is not None:
            owner_id = getattr(resolved_guild, "owner_id", None)
            if owner_id is not None and uid == int(owner_id):
                return True
            me = getattr(resolved_guild, "me", None)
            if me is not None and getattr(me, "id", None) is not None and uid == int(me.id):
                return True

        effective_bot_id = bot_id if bot_id is not None else self.bot_id
        if effective_bot_id is not None and uid == int(effective_bot_id):
            return True

        trusted = await self._ensure_trusted_loaded(gid)
        if uid in trusted:
            return True

        req = _normalize_token(action)
        req = WHITELIST_ALIASES.get(req, req)
        perms = await self.get_permissions(gid, uid)
        if "all" in perms or "antinuke_bypass" in perms or (req and req in perms):
            return True

        role_ids = _extract_role_ids(member)
        if role_ids:
            bypass_roles = await self._ensure_roles_loaded(gid)
            if role_ids & bypass_roles:
                return True

        return False


# ==============================================================================
# FakePerms Manager (with explicit allow/deny precedence)
# ==============================================================================

FAKEPERM_CATALOG: dict[str, list[str]] = {
    "moderation": [
        "administrator",
        "moderate_members",
        "kick_members",
        "ban_members",
        "manage_nicknames",
        "mute_members",
        "deafen_members",
        "move_members",
    ],
    "management": [
        "manage_guild",
        "manage_roles",
        "manage_channels",
        "manage_webhooks",
        "manage_emojis",
        "manage_expressions",
        "view_audit_log",
    ],
    "messages": [
        "manage_messages",
        "mention_everyone",
        "send_messages",
        "embed_links",
        "attach_files",
        "add_reactions",
        "use_external_emojis",
    ],
    "mod_actions": [
        "warn",
        "warn_list",
        "warn_remove",
        "warn_clear",
        "kick",
        "masskick",
        "ban",
        "massban",
        "unban",
        "softban",
        "timeout",
        "untimeout",
        "quarantine",
        "unquarantine",
        "note",
        "history",
        "purge",
        "nuke",
        "slowmode",
        "lock",
        "unlock",
    ],
    "case_actions": [
        "case_view",
        "case_edit",
        "case_delete",
        "case_list",
        "case_search",
        "case_recent",
        "case_clear",
    ],
    "role_actions": [
        "role",
        "role_create",
        "role_delete",
        "role_all",
        "role_humans",
        "role_bots",
    ],
    "security_actions": [
        "security_manage",
        "antinuke_bypass",
        "skeleton",
        "ai_tools",
    ],
}

VALID_FAKEPERMS: tuple[str, ...] = tuple(
    sorted({perm for perms in FAKEPERM_CATALOG.values() for perm in perms})
)

FAKEPERM_ALIASES: dict[str, str] = {
    "admin": "administrator",
    "modperm": "moderate_members",
    "muteperm": "moderate_members",
    "messages": "manage_messages",
    "msgmanage": "manage_messages",
    "logs": "manage_guild",
    "server": "manage_guild",
    "warnlist": "warn_list",
    "warnremove": "warn_remove",
    "warnclear": "warn_clear",
    "deletecases": "case_delete",
    "delete_cases": "case_delete",
    "caseview": "case_view",
    "casedelete": "case_delete",
    "caselist": "case_list",
    "casesearch": "case_search",
    "caserecent": "case_recent",
    "caseclear": "case_clear",
    "rolecreate": "role_create",
    "roledelete": "role_delete",
}

FAKEPERM_PRESETS: dict[str, list[str]] = {
    "moderation": [
        "warn",
        "warn_list",
        "warn_remove",
        "kick",
        "masskick",
        "ban",
        "massban",
        "unban",
        "softban",
        "timeout",
        "untimeout",
        "quarantine",
        "unquarantine",
        "note",
        "history",
        "purge",
    ],
    "mod": ["warn", "kick", "ban", "timeout", "purge"],
    "cases": [
        "case_view",
        "case_edit",
        "case_delete",
        "case_list",
        "case_search",
        "case_recent",
        "case_clear",
    ],
    "roles": ["role", "role_create", "role_delete", "role_all", "role_humans", "role_bots"],
    "channels": ["nuke", "slowmode", "lock", "unlock"],
}

_ACTION_TO_DISCORD_PERM: dict[str, str] = {
    "ban": "ban_members",
    "massban": "ban_members",
    "unban": "ban_members",
    "softban": "ban_members",
    "kick": "kick_members",
    "masskick": "kick_members",
    "timeout": "moderate_members",
    "untimeout": "moderate_members",
    "quarantine": "moderate_members",
    "unquarantine": "moderate_members",
    "warn": "moderate_members",
    "warn_list": "moderate_members",
    "warn_remove": "moderate_members",
    "warn_clear": "moderate_members",
    "note": "moderate_members",
    "history": "moderate_members",
    "purge": "manage_messages",
    "nuke": "manage_channels",
    "slowmode": "manage_channels",
    "lock": "manage_channels",
    "unlock": "manage_channels",
    "role": "manage_roles",
    "role_create": "manage_roles",
    "role_delete": "manage_roles",
    "role_all": "manage_roles",
    "role_humans": "manage_roles",
    "role_bots": "manage_roles",
    "case_view": "moderate_members",
    "case_list": "moderate_members",
    "case_search": "moderate_members",
    "case_recent": "moderate_members",
    "case_edit": "manage_guild",
    "case_delete": "manage_guild",
    "case_clear": "administrator",
    "security_manage": "administrator",
    "skeleton": "administrator",
    "ai_tools": "manage_guild",
}


class FakePermsManager:
    """Bot-internal allow/deny permission rules per user or role (deny takes precedence over allow)."""

    CATALOG = FAKEPERM_CATALOG
    VALID_PERMS = VALID_FAKEPERMS
    ALIASES = FAKEPERM_ALIASES
    PRESETS = FAKEPERM_PRESETS

    def __init__(
        self,
        db: SecurityDB,
        cache: Optional[MemoryCache] = None,
        *,
        whitelist: Optional[WhitelistManager] = None,
    ) -> None:
        self.db = db
        self.cache = cache
        self.whitelist = whitelist
        # {guild_id: {target_id: {"target_type": str, "allow": set[str], "deny": set[str]}}}
        self._rules: dict[int, dict[int, dict[str, Any]]] = {}

    def normalize_perm(self, token: str) -> str:
        norm = _normalize_token(token)
        return FAKEPERM_ALIASES.get(norm, norm)

    def resolve_perm_spec(self, spec: str) -> tuple[list[str], str]:
        """Resolve a permission spec into (perms, kind) where kind is preset|single|custom."""
        token = _normalize_token(spec)
        if token in FAKEPERM_PRESETS:
            return list(FAKEPERM_PRESETS[token]), "preset"
        if token in VALID_FAKEPERMS:
            return [token], "single"
        mapped = FAKEPERM_ALIASES.get(token, token)
        if mapped in FAKEPERM_PRESETS:
            return list(FAKEPERM_PRESETS[mapped]), "preset"
        if mapped in VALID_FAKEPERMS:
            return [mapped], "single"
        return [mapped], "custom"

    async def _ensure_guild_loaded(self, guild_id: int) -> dict[int, dict[str, Any]]:
        gid = int(guild_id)
        if gid in self._rules:
            return self._rules[gid]
        guild_map: dict[int, dict[str, Any]] = {}
        async for doc in self.db.fakeperms.find({"guild_id": gid}):
            tid = int(doc["target_id"])
            raw_allow = doc.get("allow")
            if raw_allow is None:
                raw_allow = doc.get("permissions") or []
            raw_deny = doc.get("deny") or []
            allow_set = {self.normalize_perm(p) for p in raw_allow if p}
            deny_set = {self.normalize_perm(p) for p in raw_deny if p}
            if allow_set or deny_set:
                guild_map[tid] = {
                    "target_type": str(doc.get("target_type") or "user"),
                    "allow": allow_set,
                    "deny": deny_set,
                }
        self._rules[gid] = guild_map
        return guild_map

    async def _save_target(
        self,
        guild_id: int,
        target_id: int,
        target_type: str,
        allow_set: set[str],
        deny_set: set[str],
    ) -> None:
        gid = int(guild_id)
        tid = int(target_id)
        guild_map = await self._ensure_guild_loaded(gid)
        if allow_set or deny_set:
            allow_sorted = sorted(allow_set)
            deny_sorted = sorted(deny_set)
            await self.db.fakeperms.update_one(
                {"guild_id": gid, "target_id": tid},
                {
                    "$set": {
                        "guild_id": gid,
                        "target_id": tid,
                        "target_type": target_type,
                        "allow": allow_sorted,
                        "deny": deny_sorted,
                        "permissions": allow_sorted,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
            guild_map[tid] = {
                "target_type": target_type,
                "allow": set(allow_sorted),
                "deny": set(deny_sorted),
            }
        else:
            await self.db.fakeperms.delete_one({"guild_id": gid, "target_id": tid})
            guild_map.pop(tid, None)

        if self.cache is not None:
            await self.cache.delete(f"{self.cache.PREFIX_GUILD}fakeperms:{gid}")

    async def sync_cache(self) -> None:
        new_rules: dict[int, dict[int, dict[str, Any]]] = {}
        async for doc in self.db.fakeperms.find({}):
            gid = int(doc["guild_id"])
            tid = int(doc["target_id"])
            raw_allow = doc.get("allow")
            if raw_allow is None:
                raw_allow = doc.get("permissions") or []
            raw_deny = doc.get("deny") or []
            allow_set = {self.normalize_perm(p) for p in raw_allow if p}
            deny_set = {self.normalize_perm(p) for p in raw_deny if p}
            if allow_set or deny_set:
                new_rules.setdefault(gid, {})[tid] = {
                    "target_type": str(doc.get("target_type") or "user"),
                    "allow": allow_set,
                    "deny": deny_set,
                }
        self._rules = new_rules

    async def allow(
        self,
        guild_id: int,
        target_id: int,
        permission: str,
        *,
        target_type: str = "user",
    ) -> list[str]:
        """Grant permission(s) to target_id (clears any matching deny on the same target)."""
        gid = int(guild_id)
        tid = int(target_id)
        resolved, _ = self.resolve_perm_spec(permission)
        guild_map = await self._ensure_guild_loaded(gid)
        entry = guild_map.get(tid, {"target_type": target_type, "allow": set(), "deny": set()})
        allow_set = set(entry["allow"]) | set(resolved)
        deny_set = set(entry["deny"]) - set(resolved)
        await self._save_target(gid, tid, target_type, allow_set, deny_set)
        return sorted(resolved)

    async def deny(
        self,
        guild_id: int,
        target_id: int,
        permission: str,
        *,
        target_type: str = "user",
    ) -> list[str]:
        """Explicitly deny permission(s) for target_id (overrides allows on user/roles)."""
        gid = int(guild_id)
        tid = int(target_id)
        resolved, _ = self.resolve_perm_spec(permission)
        guild_map = await self._ensure_guild_loaded(gid)
        entry = guild_map.get(tid, {"target_type": target_type, "allow": set(), "deny": set()})
        allow_set = set(entry["allow"]) - set(resolved)
        deny_set = set(entry["deny"]) | set(resolved)
        await self._save_target(gid, tid, target_type, allow_set, deny_set)
        return sorted(resolved)

    async def remove(
        self,
        guild_id: int,
        target_id: int,
        permission: str,
    ) -> list[str]:
        """Remove permission(s) from both allow and deny lists for target_id."""
        gid = int(guild_id)
        tid = int(target_id)
        resolved, _ = self.resolve_perm_spec(permission)
        guild_map = await self._ensure_guild_loaded(gid)
        entry = guild_map.get(tid)
        if not entry:
            return []
        allow_set = set(entry["allow"])
        deny_set = set(entry["deny"])
        removed = sorted((allow_set | deny_set) & set(resolved))
        if not removed:
            return []
        allow_set -= set(resolved)
        deny_set -= set(resolved)
        await self._save_target(gid, tid, entry["target_type"], allow_set, deny_set)
        return removed

    async def clear(self, guild_id: int, target_id: int) -> bool:
        """Delete all fakeperm rules for target_id in guild_id."""
        gid = int(guild_id)
        tid = int(target_id)
        guild_map = await self._ensure_guild_loaded(gid)
        existed = tid in guild_map
        res = await self.db.fakeperms.delete_one({"guild_id": gid, "target_id": tid})
        guild_map.pop(tid, None)
        if self.cache is not None:
            await self.cache.delete(f"{self.cache.PREFIX_GUILD}fakeperms:{gid}")
        return existed or res.deleted_count > 0

    async def clear_all(self, guild_id: int) -> int:
        """Delete all fakeperm rules in guild_id. Returns number of cleared targets."""
        gid = int(guild_id)
        res = await self.db.fakeperms.delete_many({"guild_id": gid})
        self._rules[gid] = {}
        if self.cache is not None:
            await self.cache.delete(f"{self.cache.PREFIX_GUILD}fakeperms:{gid}")
        return res.deleted_count

    async def get_target_rules(self, guild_id: int, target_id: int) -> dict[str, list[str]]:
        guild_map = await self._ensure_guild_loaded(guild_id)
        entry = guild_map.get(int(target_id))
        if not entry:
            return {"allow": [], "deny": []}
        return {
            "allow": sorted(entry["allow"]),
            "deny": sorted(entry["deny"]),
        }

    async def list_all(self, guild_id: int) -> list[dict[str, Any]]:
        guild_map = await self._ensure_guild_loaded(guild_id)
        rows = []
        for tid, entry in sorted(guild_map.items()):
            rows.append(
                {
                    "target_id": tid,
                    "target_type": entry["target_type"],
                    "allow": sorted(entry["allow"]),
                    "deny": sorted(entry["deny"]),
                }
            )
        return rows

    async def effective_details(self, guild: Any, member: Any) -> dict[str, list[str]]:
        """Compute effective allow/deny sets for member across direct rules, roles, and whitelist."""
        gid = int(getattr(guild, "id", 0))
        uid = _extract_member_id(member)
        guild_map = await self._ensure_guild_loaded(gid)

        allows: set[str] = set()
        denies: set[str] = set()

        if self.whitelist is not None:
            allows.update(await self.whitelist.get_permissions(gid, uid))

        for rid in _extract_role_ids(member):
            role_entry = guild_map.get(rid)
            if role_entry:
                allows.update(role_entry["allow"])
                denies.update(role_entry["deny"])

        user_entry = guild_map.get(uid)
        if user_entry:
            allows.update(user_entry["allow"])
            denies.update(user_entry["deny"])

        if "all" in denies:
            effective_set: set[str] = set()
        else:
            effective_set = allows - denies

        return {
            "allow": sorted(allows),
            "deny": sorted(denies),
            "effective": sorted(effective_set),
        }

    async def effective(self, guild: Any, member: Any) -> list[str]:
        """Return sorted list of effective allowed fakeperms (deny overrides allow)."""
        details = await self.effective_details(guild, member)
        return details["effective"]

    async def has_effective_perm(self, guild: Any, member: Any, perm_name: str) -> bool:
        """Check whether member effectively has `perm_name` (owner > deny > allow > Discord perms)."""
        return await has_effective_perm(
            guild,
            member,
            perm_name,
            fakeperms=self,
            whitelist=self.whitelist,
        )


def _has_native_discord_perm(member: Any, perm: str) -> bool:
    gperms = getattr(member, "guild_permissions", None)
    if gperms is None:
        return False
    if bool(getattr(gperms, "administrator", False)):
        return True
    if bool(getattr(gperms, perm, False)):
        return True
    mapped = _ACTION_TO_DISCORD_PERM.get(perm)
    if mapped and bool(getattr(gperms, mapped, False)):
        return True
    return False


async def has_effective_perm(
    guild: Any,
    member: Any,
    perm_name: str,
    *,
    fakeperms: Optional[FakePermsManager] = None,
    whitelist: Optional[WhitelistManager] = None,
) -> bool:
    """Evaluate effective permission with precedence: guild owner > explicit deny > fakeperm/whitelist allow > Discord perm."""
    if guild is None or member is None:
        return False

    uid = _extract_member_id(member)
    owner_id = getattr(guild, "owner_id", None)
    if owner_id is not None and uid == int(owner_id):
        return True

    norm = _normalize_token(perm_name)
    perm = FAKEPERM_ALIASES.get(norm, norm)
    if not perm:
        return False

    if fakeperms is not None:
        details = await fakeperms.effective_details(guild, member)
        denies = set(details["deny"])
        if perm in denies or "all" in denies:
            return False
        effective_allows = set(details["effective"])
        if perm in effective_allows or "administrator" in effective_allows or "all" in effective_allows:
            return True

    if whitelist is not None:
        gid = int(getattr(guild, "id", 0))
        if await whitelist.has_virtual_perm(gid, uid, perm):
            return True

    return _has_native_discord_perm(member, perm)
