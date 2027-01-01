"""Guild structure snapshot and rebuild manager (Skeleton) for Null security."""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Literal, Optional

import discord

from .storage import SecurityDB
from .ui import sec_embed, warn_embed

logger = logging.getLogger(__name__)

RebuildMode = Literal["missing", "full", "clean"]
VALID_REBUILD_MODES: frozenset[str] = frozenset({"missing", "full", "clean"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _channel_kind(channel: Any) -> str:
    ctype = getattr(channel, "type", None)
    kind = getattr(ctype, "name", None)
    if isinstance(kind, str) and kind:
        return kind
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    if isinstance(channel, discord.StageChannel):
        return "stage_voice"
    if isinstance(channel, discord.ForumChannel):
        return "forum"
    return "text"


def _is_category(channel: Any) -> bool:
    return _channel_kind(channel) == "category"


def _iter_all_channels(guild: Any) -> list[Any]:
    channels = list(getattr(guild, "channels", None) or [])
    if channels:
        return channels
    combined: list[Any] = []
    combined.extend(list(getattr(guild, "categories", None) or []))
    combined.extend(list(getattr(guild, "text_channels", None) or []))
    combined.extend(list(getattr(guild, "voice_channels", None) or []))
    combined.extend(list(getattr(guild, "stage_channels", None) or []))
    combined.extend(list(getattr(guild, "forums", None) or []))
    return combined


class SkeletonManager:
    """Capture, store, and rebuild Discord guild skeletons (roles, categories, channels)."""

    SCHEMA_VERSION = 1
    MAX_SNAPSHOTS = 15

    def __init__(
        self,
        db: SecurityDB,
        *,
        antinuke: Any = None,
        rebuild_delay: float = 0.05,
    ) -> None:
        self.db = db
        self.antinuke = antinuke
        self.rebuild_delay = max(0.0, float(rebuild_delay))
        self._rebuild_locks: dict[int, asyncio.Lock] = {}

    # ---------- Serialization ----------

    @staticmethod
    def _new_snapshot_id() -> str:
        stamp = _utcnow().strftime("%Y%m%d%H%M%S")
        return f"{stamp}-{secrets.token_hex(2)}"

    def _serialize_overwrites(self, channel: Any) -> list[dict[str, Any]]:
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
                    "allow": _safe_int(getattr(allow, "value", 0), 0),
                    "deny": _safe_int(getattr(deny, "value", 0), 0),
                }
            )
        return rows

    def _serialize_role(self, role: Any, guild: Any) -> Optional[dict[str, Any]]:
        if getattr(role, "managed", False):
            return None
        default_role = getattr(guild, "default_role", None)
        default_id = getattr(default_role, "id", None)
        if default_id is not None and getattr(role, "id", None) == default_id:
            return None
        if getattr(role, "is_default", None) and callable(role.is_default) and role.is_default():
            return None

        color_obj = getattr(role, "color", None)
        perms_obj = getattr(role, "permissions", None)
        return {
            "original_id": int(role.id),
            "name": str(getattr(role, "name", "role")),
            "permissions": _safe_int(getattr(perms_obj, "value", 0), 0),
            "color": _safe_int(getattr(color_obj, "value", 0), 0),
            "hoist": bool(getattr(role, "hoist", False)),
            "mentionable": bool(getattr(role, "mentionable", False)),
            "position": _safe_int(getattr(role, "position", 0), 0),
        }

    def _serialize_category(self, category: Any) -> dict[str, Any]:
        return {
            "original_id": int(category.id),
            "name": str(getattr(category, "name", "category")),
            "position": _safe_int(getattr(category, "position", 0), 0),
            "nsfw": bool(getattr(category, "nsfw", False)),
            "overwrites": self._serialize_overwrites(category),
        }

    def _serialize_channel(self, channel: Any) -> dict[str, Any]:
        kind = _channel_kind(channel)
        category = getattr(channel, "category", None)
        payload: dict[str, Any] = {
            "original_id": int(channel.id),
            "kind": kind,
            "name": str(getattr(channel, "name", "channel")),
            "position": _safe_int(getattr(channel, "position", 0), 0),
            "category_id": getattr(channel, "category_id", None),
            "category_position": _safe_int(getattr(category, "position", 10000), 10000),
            "overwrites": self._serialize_overwrites(channel),
        }
        topic = getattr(channel, "topic", None)
        if topic is not None:
            payload["topic"] = topic
        if hasattr(channel, "nsfw"):
            payload["nsfw"] = bool(getattr(channel, "nsfw", False))
        if hasattr(channel, "slowmode_delay"):
            payload["slowmode_delay"] = _safe_int(getattr(channel, "slowmode_delay", 0), 0)
        if hasattr(channel, "bitrate"):
            payload["bitrate"] = _safe_int(getattr(channel, "bitrate", 64000), 64000)
        if hasattr(channel, "user_limit"):
            payload["user_limit"] = _safe_int(getattr(channel, "user_limit", 0), 0)
        return payload

    def _collect_payload(self, guild: Any) -> dict[str, Any]:
        roles: list[dict[str, Any]] = []
        for role in list(getattr(guild, "roles", None) or []):
            row = self._serialize_role(role, guild)
            if row is not None:
                roles.append(row)
        roles.sort(key=lambda r: _safe_int(r.get("position", 0), 0))

        raw_categories = list(getattr(guild, "categories", None) or [])
        if not raw_categories:
            raw_categories = [ch for ch in _iter_all_channels(guild) if _is_category(ch)]
        categories = [
            self._serialize_category(cat)
            for cat in sorted(raw_categories, key=lambda c: _safe_int(getattr(c, "position", 0), 0))
        ]

        channels: list[dict[str, Any]] = []
        for ch in _iter_all_channels(guild):
            if _is_category(ch):
                continue
            channels.append(self._serialize_channel(ch))
        channels.sort(
            key=lambda row: (
                _safe_int(row.get("category_position", 10000), 10000),
                _safe_int(row.get("position", 10000), 10000),
                str(row.get("name", "")),
            )
        )

        return {
            "schema_version": self.SCHEMA_VERSION,
            "guild": {"id": int(guild.id), "name": str(getattr(guild, "name", guild.id))},
            "roles": roles,
            "categories": categories,
            "channels": channels,
            "counts": {
                "roles": len(roles),
                "categories": len(categories),
                "channels": len(channels),
            },
        }

    # ---------- CRUD Operations ----------

    async def save_snapshot(
        self,
        guild: Any,
        name: Optional[str] = None,
        author_id: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild.id)
        snapshot_id = self._new_snapshot_id()
        clean_name = str(name or "").strip()[:80] or snapshot_id
        now = _utcnow()
        payload = self._collect_payload(guild)

        await self.db.skeleton_snapshots.update_many(
            {"guild_id": gid, "active": True},
            {"$set": {"active": False}},
        )

        doc: dict[str, Any] = {
            "guild_id": gid,
            "snapshot_id": snapshot_id,
            "name": clean_name,
            "author_id": int(author_id) if author_id is not None else None,
            "created_by": int(author_id) if author_id is not None else None,
            "created_at": now,
            "updated_at": now,
            "active": True,
            "snapshot": payload,
        }
        await self.db.skeleton_snapshots.insert_one(doc)
        await self.purge_old(gid, keep=self.MAX_SNAPSHOTS)
        return doc

    async def update_snapshot(
        self,
        guild: Any,
        name: Optional[str] = None,
        author_id: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild.id)
        existing = await self.get_snapshot(gid, name)
        if existing is None:
            return await self.save_snapshot(guild, name=name, author_id=author_id)

        now = _utcnow()
        payload = self._collect_payload(guild)
        await self.db.skeleton_snapshots.update_many(
            {"guild_id": gid, "active": True},
            {"$set": {"active": False}},
        )
        updates: dict[str, Any] = {
            "snapshot": payload,
            "updated_at": now,
            "active": True,
        }
        if author_id is not None:
            updates["author_id"] = int(author_id)
            updates["created_by"] = int(author_id)

        await self.db.skeleton_snapshots.update_one(
            {"guild_id": gid, "snapshot_id": existing["snapshot_id"]},
            {"$set": updates},
        )
        updated = await self.db.skeleton_snapshots.find_one(
            {"guild_id": gid, "snapshot_id": existing["snapshot_id"]}
        )
        return updated if updated is not None else {**existing, **updates}

    async def list_snapshots(self, guild_id: int, *, limit: int = 25) -> list[dict[str, Any]]:
        gid = int(guild_id)
        cursor = self.db.skeleton_snapshots.find({"guild_id": gid}).sort("created_at", -1).limit(max(1, int(limit)))
        return await cursor.to_list(length=max(1, int(limit)))

    async def get_snapshot(self, guild_id: int, name: Optional[str] = None) -> Optional[dict[str, Any]]:
        gid = int(guild_id)
        token = str(name or "").strip()
        if token:
            docs = (
                await self.db.skeleton_snapshots.find(
                    {
                        "guild_id": gid,
                        "$or": [{"name": token}, {"snapshot_id": token}],
                    }
                )
                .sort("created_at", -1)
                .limit(1)
                .to_list(length=1)
            )
            return docs[0] if docs else None

        active_docs = (
            await self.db.skeleton_snapshots.find({"guild_id": gid, "active": True})
            .sort("created_at", -1)
            .limit(1)
            .to_list(length=1)
        )
        if active_docs:
            return active_docs[0]

        latest_docs = (
            await self.db.skeleton_snapshots.find({"guild_id": gid})
            .sort("created_at", -1)
            .limit(1)
            .to_list(length=1)
        )
        return latest_docs[0] if latest_docs else None

    async def set_active(self, guild_id: int, name: str) -> Optional[dict[str, Any]]:
        gid = int(guild_id)
        doc = await self.get_snapshot(gid, name)
        if doc is None:
            return None

        await self.db.skeleton_snapshots.update_many(
            {"guild_id": gid, "active": True},
            {"$set": {"active": False}},
        )
        await self.db.skeleton_snapshots.update_one(
            {"guild_id": gid, "snapshot_id": doc["snapshot_id"]},
            {"$set": {"active": True}},
        )
        return await self.db.skeleton_snapshots.find_one(
            {"guild_id": gid, "snapshot_id": doc["snapshot_id"]}
        )

    async def delete_snapshot(self, guild_id: int, name: str) -> bool:
        gid = int(guild_id)
        doc = await self.get_snapshot(gid, name)
        if doc is None:
            return False

        was_active = bool(doc.get("active", False))
        res = await self.db.skeleton_snapshots.delete_one(
            {"guild_id": gid, "snapshot_id": doc["snapshot_id"]}
        )
        deleted = int(getattr(res, "deleted_count", 0) or 0) > 0
        if deleted and was_active:
            await self._promote_latest_if_needed(gid)
        return deleted

    async def purge_old(self, guild_id: int, keep: int = 3) -> int:
        gid = int(guild_id)
        keep_count = max(0, int(keep))
        docs = (
            await self.db.skeleton_snapshots.find({"guild_id": gid})
            .sort("created_at", -1)
            .to_list(length=None)
        )
        if len(docs) <= keep_count:
            return 0

        to_remove = docs[keep_count:]
        remove_ids = [d["snapshot_id"] for d in to_remove if d.get("snapshot_id")]
        if not remove_ids:
            return 0

        res = await self.db.skeleton_snapshots.delete_many(
            {"guild_id": gid, "snapshot_id": {"$in": remove_ids}}
        )
        deleted = int(getattr(res, "deleted_count", 0) or 0)
        await self._promote_latest_if_needed(gid)
        return deleted

    async def clear_all(self, guild_id: int) -> int:
        res = await self.db.skeleton_snapshots.delete_many({"guild_id": int(guild_id)})
        return int(getattr(res, "deleted_count", 0) or 0)

    async def _promote_latest_if_needed(self, guild_id: int) -> None:
        active = await self.db.skeleton_snapshots.find_one({"guild_id": guild_id, "active": True})
        if active is not None:
            return
        latest_docs = (
            await self.db.skeleton_snapshots.find({"guild_id": guild_id})
            .sort("created_at", -1)
            .limit(1)
            .to_list(length=1)
        )
        latest = latest_docs[0] if latest_docs else None
        if latest is not None and latest.get("snapshot_id"):
            await self.db.skeleton_snapshots.update_one(
                {"guild_id": guild_id, "snapshot_id": latest["snapshot_id"]},
                {"$set": {"active": True}},
            )

    # ---------- Rebuild Engine ----------

    async def _sleep_pace(self) -> None:
        if self.rebuild_delay > 0:
            await asyncio.sleep(self.rebuild_delay)

    def _build_overwrites(
        self,
        guild: Any,
        rows: list[dict[str, Any]],
        role_map: dict[int, int],
    ) -> dict[Any, discord.PermissionOverwrite]:
        overwrites: dict[Any, discord.PermissionOverwrite] = {}
        for row in rows:
            target_type = row.get("target_type")
            target_id = row.get("target_id")
            if not isinstance(target_id, int):
                continue
            target_obj = None
            if target_type == "role" and hasattr(guild, "get_role"):
                target_obj = guild.get_role(role_map.get(target_id, target_id))
            elif target_type == "member" and hasattr(guild, "get_member"):
                target_obj = guild.get_member(target_id)
            if target_obj is None:
                continue
            allow = discord.Permissions(_safe_int(row.get("allow", 0), 0))
            deny = discord.Permissions(_safe_int(row.get("deny", 0), 0))
            overwrites[target_obj] = discord.PermissionOverwrite.from_pair(allow, deny)
        return overwrites

    async def _wipe_channels(self, guild: Any) -> tuple[int, int]:
        channels = _iter_all_channels(guild)
        non_cats = [c for c in channels if not _is_category(c)]
        cats = [c for c in channels if _is_category(c)]
        non_cats.sort(key=lambda c: _safe_int(getattr(c, "position", 0), 0), reverse=True)
        cats.sort(key=lambda c: _safe_int(getattr(c, "position", 0), 0), reverse=True)

        deleted = 0
        failed = 0
        for ch in [*non_cats, *cats]:
            try:
                await ch.delete(reason="Null Skeleton clean rebuild")
                deleted += 1
            except discord.NotFound:
                pass
            except Exception:
                failed += 1
            await self._sleep_pace()
        return deleted, failed

    async def _ensure_roles(
        self,
        guild: Any,
        role_rows: list[dict[str, Any]],
        *,
        restore_existing: bool,
    ) -> tuple[dict[int, int], int, int, int, int]:
        role_map: dict[int, int] = {}
        created = 0
        restored = 0
        skipped = 0
        failed = 0

        default_role = getattr(guild, "default_role", None)
        if default_role is not None and isinstance(getattr(default_role, "id", None), int):
            role_map[int(default_role.id)] = int(default_role.id)

        existing_by_name = {
            str(getattr(r, "name", "")).lower(): r
            for r in list(getattr(guild, "roles", None) or [])
            if not getattr(r, "managed", False)
        }

        me = getattr(guild, "me", None)
        max_pos: Optional[int] = None
        if me is not None and getattr(me, "top_role", None) is not None:
            max_pos = _safe_int(getattr(me.top_role, "position", 1), 1) - 1

        for row in sorted(role_rows, key=lambda r: _safe_int(r.get("position", 0), 0)):
            orig_id = _safe_int(row.get("original_id"), 0)
            if orig_id <= 0:
                continue

            role = guild.get_role(orig_id) if hasattr(guild, "get_role") else None
            if role is None:
                role = existing_by_name.get(str(row.get("name", "")).lower())

            if role is None:
                try:
                    role = await guild.create_role(
                        name=str(row.get("name", "restored-role")),
                        permissions=discord.Permissions(_safe_int(row.get("permissions", 0), 0)),
                        color=discord.Color(_safe_int(row.get("color", 0), 0)),
                        hoist=bool(row.get("hoist", False)),
                        mentionable=bool(row.get("mentionable", False)),
                        reason="Null Skeleton rebuild: missing role",
                    )
                    created += 1
                    existing_by_name[str(getattr(role, "name", "")).lower()] = role
                    await self._sleep_pace()
                except Exception:
                    failed += 1
                    continue
            else:
                if restore_existing and hasattr(role, "edit"):
                    desired_name = str(row.get("name", getattr(role, "name", "restored-role")))
                    cur_name = str(getattr(role, "name", ""))
                    desired_pos = _safe_int(row.get("position", getattr(role, "position", 1)), 1)
                    if max_pos is not None and max_pos > 0:
                        desired_pos = max(1, min(desired_pos, max_pos))
                    cur_pos = _safe_int(getattr(role, "position", desired_pos), desired_pos)
                    cur_perms = _safe_int(getattr(getattr(role, "permissions", None), "value", 0), 0)
                    cur_color = _safe_int(getattr(getattr(role, "color", None), "value", 0), 0)
                    need_edit = (
                        cur_name != desired_name
                        or cur_pos != desired_pos
                        or cur_perms != _safe_int(row.get("permissions", cur_perms), cur_perms)
                        or cur_color != _safe_int(row.get("color", cur_color), cur_color)
                        or bool(getattr(role, "hoist", False)) != bool(row.get("hoist", False))
                        or bool(getattr(role, "mentionable", False)) != bool(row.get("mentionable", False))
                    )
                    if need_edit:
                        try:
                            await role.edit(
                                name=desired_name,
                                permissions=discord.Permissions(_safe_int(row.get("permissions", 0), 0)),
                                color=discord.Color(_safe_int(row.get("color", 0), 0)),
                                hoist=bool(row.get("hoist", False)),
                                mentionable=bool(row.get("mentionable", False)),
                                position=desired_pos,
                                reason="Null Skeleton rebuild: restore role",
                            )
                            restored += 1
                            await self._sleep_pace()
                        except Exception:
                            logger.warning(
                                "skeleton_role_restore_failed guild=%s role=%s",
                                getattr(guild, "id", 0),
                                getattr(role, "id", 0),
                                exc_info=True,
                            )
                            failed += 1
                    else:
                        skipped += 1
                else:
                    skipped += 1

            role_map[orig_id] = int(role.id)

        return role_map, created, restored, skipped, failed

    async def _ensure_categories(
        self,
        guild: Any,
        category_rows: list[dict[str, Any]],
        role_map: dict[int, int],
        *,
        restore_existing: bool,
    ) -> tuple[dict[int, int], int, int, int, int]:
        category_map: dict[int, int] = {}
        created = 0
        restored = 0
        skipped = 0
        failed = 0

        existing_cats = list(getattr(guild, "categories", None) or [])
        if not existing_cats:
            existing_cats = [ch for ch in _iter_all_channels(guild) if _is_category(ch)]
        existing_by_name = {str(getattr(c, "name", "")).lower(): c for c in existing_cats}

        for row in sorted(category_rows, key=lambda c: _safe_int(c.get("position", 0), 0)):
            orig_id = _safe_int(row.get("original_id"), 0)
            if orig_id <= 0:
                continue

            cat = guild.get_channel(orig_id) if hasattr(guild, "get_channel") else None
            if cat is not None and not _is_category(cat):
                cat = None
            if cat is None:
                cat = existing_by_name.get(str(row.get("name", "")).lower())

            overwrites = self._build_overwrites(guild, list(row.get("overwrites", []) or []), role_map)

            if cat is None:
                try:
                    cat = await guild.create_category(
                        name=str(row.get("name", "restored-category")),
                        overwrites=overwrites,
                        reason="Null Skeleton rebuild: missing category",
                    )
                    created += 1
                    existing_by_name[str(getattr(cat, "name", "")).lower()] = cat
                    await self._sleep_pace()
                except Exception:
                    failed += 1
                    continue
            else:
                desired_name = str(row.get("name", getattr(cat, "name", "restored-category")))
                cur_name = str(getattr(cat, "name", ""))
                desired_pos = _safe_int(row.get("position", getattr(cat, "position", 0)), 0)
                cur_pos = _safe_int(getattr(cat, "position", desired_pos), desired_pos)
                if restore_existing and hasattr(cat, "edit") and (
                    cur_name != desired_name or cur_pos != desired_pos or overwrites
                ):
                    try:
                        await cat.edit(
                            name=desired_name,
                            position=max(0, desired_pos),
                            overwrites=overwrites,
                            reason="Null Skeleton rebuild: restore category",
                        )
                        restored += 1
                        await self._sleep_pace()
                    except Exception:
                        logger.warning(
                            "skeleton_category_restore_failed guild=%s cat=%s",
                            getattr(guild, "id", 0),
                            getattr(cat, "id", 0),
                            exc_info=True,
                        )
                        failed += 1
                else:
                    skipped += 1

            category_map[orig_id] = int(cat.id)

        return category_map, created, restored, skipped, failed

    async def _create_channel(
        self,
        guild: Any,
        row: dict[str, Any],
        category: Optional[Any],
        role_map: dict[int, int],
    ) -> Optional[Any]:
        kind = str(row.get("kind", "text"))
        name = str(row.get("name", "restored-channel"))
        overwrites = self._build_overwrites(guild, list(row.get("overwrites", []) or []), role_map)
        reason = "Null Skeleton rebuild: missing channel"

        try:
            if kind == "forum" and hasattr(guild, "create_forum"):
                return await guild.create_forum(
                    name=name,
                    category=category,
                    nsfw=bool(row.get("nsfw", False)),
                    slowmode_delay=_safe_int(row.get("slowmode_delay", 0), 0),
                    overwrites=overwrites,
                    reason=reason,
                )
            if kind in {"text", "news"}:
                return await guild.create_text_channel(
                    name=name,
                    category=category,
                    topic=row.get("topic"),
                    nsfw=bool(row.get("nsfw", False)),
                    slowmode_delay=_safe_int(row.get("slowmode_delay", 0), 0),
                    overwrites=overwrites,
                    reason=reason,
                )
            if kind == "voice":
                max_br = _safe_int(getattr(guild, "bitrate_limit", 96000), 96000) or 96000
                br = max(8000, min(_safe_int(row.get("bitrate", 64000), 64000), max_br))
                return await guild.create_voice_channel(
                    name=name,
                    category=category,
                    bitrate=br,
                    user_limit=_safe_int(row.get("user_limit", 0), 0),
                    overwrites=overwrites,
                    reason=reason,
                )
            if kind == "stage_voice" and hasattr(guild, "create_stage_channel"):
                max_br = _safe_int(getattr(guild, "bitrate_limit", 96000), 96000) or 96000
                br = max(8000, min(_safe_int(row.get("bitrate", 64000), 64000), max_br))
                return await guild.create_stage_channel(
                    name=name,
                    category=category,
                    bitrate=br,
                    user_limit=_safe_int(row.get("user_limit", 0), 0),
                    overwrites=overwrites,
                    reason=reason,
                )
        except Exception:
            logger.warning(
                "skeleton_channel_create_failed guild=%s name=%s kind=%s",
                getattr(guild, "id", 0),
                name,
                kind,
                exc_info=True,
            )
            return None
        return None

    async def _ensure_channels(
        self,
        guild: Any,
        channel_rows: list[dict[str, Any]],
        category_map: dict[int, int],
        role_map: dict[int, int],
        *,
        restore_existing: bool,
    ) -> tuple[int, int, int, int]:
        created = 0
        restored = 0
        skipped = 0
        failed = 0

        for row in channel_rows:
            orig_id = _safe_int(row.get("original_id"), 0)
            if orig_id <= 0:
                continue

            kind = str(row.get("kind", "text"))
            expected_name = str(row.get("name", "")).lower()

            orig_cat_id = row.get("category_id")
            mapped_cat_id = category_map.get(orig_cat_id, orig_cat_id) if isinstance(orig_cat_id, int) else None
            cat_obj = None
            if isinstance(mapped_cat_id, int) and hasattr(guild, "get_channel"):
                maybe = guild.get_channel(mapped_cat_id)
                if maybe is not None and _is_category(maybe):
                    cat_obj = maybe

            channel = guild.get_channel(orig_id) if hasattr(guild, "get_channel") else None
            if channel is not None and _channel_kind(channel) != kind:
                channel = None

            if channel is None:
                for cand in _iter_all_channels(guild):
                    if _is_category(cand):
                        continue
                    if _channel_kind(cand) != kind:
                        continue
                    if str(getattr(cand, "name", "")).lower() != expected_name:
                        continue
                    cand_cat_id = getattr(cand, "category_id", None)
                    if not isinstance(cand_cat_id, int):
                        cand_cat_id = None
                    if cand_cat_id != mapped_cat_id:
                        continue
                    channel = cand
                    break

            if channel is None:
                created_ch = await self._create_channel(guild, row, cat_obj, role_map)
                if created_ch is None:
                    failed += 1
                    continue
                created += 1
                await self._sleep_pace()
            else:
                desired_name = str(row.get("name", getattr(channel, "name", "restored-channel")))
                cur_name = str(getattr(channel, "name", ""))
                desired_pos = _safe_int(row.get("position", getattr(channel, "position", 0)), 0)
                cur_pos = _safe_int(getattr(channel, "position", desired_pos), desired_pos)
                cur_cat_id = getattr(channel, "category_id", None)
                desired_cat_id = getattr(cat_obj, "id", None) if cat_obj is not None else None
                overwrites = self._build_overwrites(guild, list(row.get("overwrites", []) or []), role_map)

                edit_kw: dict[str, Any] = {}
                if cur_name != desired_name:
                    edit_kw["name"] = desired_name
                if cur_pos != desired_pos:
                    edit_kw["position"] = max(0, desired_pos)
                if cur_cat_id != desired_cat_id:
                    edit_kw["category"] = cat_obj
                if overwrites:
                    edit_kw["overwrites"] = overwrites
                if kind in {"text", "news"} and "topic" in row and getattr(channel, "topic", None) != row.get("topic"):
                    edit_kw["topic"] = row.get("topic")
                if hasattr(channel, "nsfw") and "nsfw" in row and bool(getattr(channel, "nsfw", False)) != bool(row.get("nsfw", False)):
                    edit_kw["nsfw"] = bool(row.get("nsfw", False))
                if hasattr(channel, "slowmode_delay") and "slowmode_delay" in row:
                    desired_sm = _safe_int(row.get("slowmode_delay", 0), 0)
                    if _safe_int(getattr(channel, "slowmode_delay", 0), 0) != desired_sm:
                        edit_kw["slowmode_delay"] = desired_sm
                if kind in {"voice", "stage_voice"} and "bitrate" in row:
                    max_br = _safe_int(getattr(guild, "bitrate_limit", 96000), 96000) or 96000
                    desired_br = max(8000, min(_safe_int(row.get("bitrate", 64000), 64000), max_br))
                    if _safe_int(getattr(channel, "bitrate", desired_br), desired_br) != desired_br:
                        edit_kw["bitrate"] = desired_br
                if kind in {"voice", "stage_voice"} and "user_limit" in row:
                    desired_ul = _safe_int(row.get("user_limit", 0), 0)
                    if _safe_int(getattr(channel, "user_limit", desired_ul), desired_ul) != desired_ul:
                        edit_kw["user_limit"] = desired_ul

                if restore_existing and hasattr(channel, "edit") and edit_kw:
                    try:
                        await channel.edit(
                            reason="Null Skeleton rebuild: restore channel",
                            **edit_kw,
                        )
                        restored += 1
                        await self._sleep_pace()
                    except Exception:
                        logger.warning(
                            "skeleton_channel_restore_failed guild=%s channel=%s",
                            getattr(guild, "id", 0),
                            getattr(channel, "id", 0),
                            exc_info=True,
                        )
                        failed += 1
                else:
                    skipped += 1

        return created, restored, skipped, failed

    async def rebuild_guild(
        self,
        guild: Any,
        name: Optional[str] = None,
        *,
        mode: RebuildMode = "missing",
    ) -> dict[str, Any]:
        chosen_mode = str(mode or "missing").strip().lower()
        if chosen_mode not in VALID_REBUILD_MODES:
            raise ValueError(f"Modo invalido: {mode}. Usa missing, full o clean.")

        doc = await self.get_snapshot(guild.id, name)
        if doc is None:
            raise ValueError("No se encontro un snapshot para reconstruir.")

        lock = self._rebuild_locks.setdefault(int(guild.id), asyncio.Lock())
        async with lock:
            maint_started = False
            if self.antinuke is not None and hasattr(self.antinuke, "begin_maintenance"):
                try:
                    self.antinuke.begin_maintenance(guild.id)
                    maint_started = True
                except Exception:
                    maint_started = False

            try:
                deleted_channels = 0
                delete_failed = 0
                if chosen_mode == "clean":
                    deleted_channels, delete_failed = await self._wipe_channels(guild)

                payload = dict(doc.get("snapshot", {}) or {})
                role_rows = list(payload.get("roles", []) or [])
                cat_rows = list(payload.get("categories", []) or [])
                ch_rows = list(payload.get("channels", []) or [])

                restore_existing = chosen_mode == "full"
                guild_name_restored = False
                saved_guild_name = str((payload.get("guild") or {}).get("name") or "").strip()
                if (
                    chosen_mode in {"full", "clean"}
                    and saved_guild_name
                    and str(getattr(guild, "name", "") or "") != saved_guild_name
                    and hasattr(guild, "edit")
                ):
                    try:
                        await guild.edit(
                            name=saved_guild_name,
                            reason="Null Skeleton rebuild: restore guild name",
                        )
                        guild_name_restored = True
                    except Exception:
                        logger.warning(
                            "skeleton_guild_name_restore_failed guild=%s",
                            getattr(guild, "id", 0),
                            exc_info=True,
                        )

                role_map, r_created, r_restored, r_skipped, r_failed = await self._ensure_roles(
                    guild, role_rows, restore_existing=restore_existing
                )
                cat_map, c_created, c_restored, c_skipped, c_failed = await self._ensure_categories(
                    guild, cat_rows, role_map, restore_existing=restore_existing
                )
                ch_created, ch_restored, ch_skipped, ch_failed = await self._ensure_channels(
                    guild, ch_rows, cat_map, role_map, restore_existing=restore_existing
                )
            finally:
                if maint_started and self.antinuke is not None and hasattr(self.antinuke, "end_maintenance"):
                    try:
                        self.antinuke.end_maintenance(guild.id)
                    except Exception:
                        pass

        return {
            "mode": chosen_mode,
            "snapshot_id": doc.get("snapshot_id"),
            "snapshot_name": doc.get("name"),
            "created": r_created + c_created + ch_created,
            "restored": r_restored + c_restored + ch_restored,
            "skipped": r_skipped + c_skipped + ch_skipped,
            "deleted": deleted_channels,
            "failed": delete_failed + r_failed + c_failed + ch_failed,
            "roles_created": r_created,
            "roles_restored": r_restored,
            "roles_skipped": r_skipped,
            "categories_created": c_created,
            "categories_restored": c_restored,
            "categories_skipped": c_skipped,
            "channels_created": ch_created,
            "channels_restored": ch_restored,
            "channels_skipped": ch_skipped,
            "channels_deleted": deleted_channels,
            "guild_name_restored": guild_name_restored,
        }

    # ---------- Embeds ----------

    def status_embed(self, guild: Any, snapshot_doc: Optional[dict[str, Any]]) -> discord.Embed:
        if not snapshot_doc:
            return warn_embed(
                "No hay snapshots guardados para este servidor.",
                title=f"Skeleton — {getattr(guild, 'name', guild.id)}",
            )

        payload = dict(snapshot_doc.get("snapshot", {}) or {})
        counts = dict(payload.get("counts", {}) or {})
        created_at = snapshot_doc.get("created_at")
        when = created_at.strftime("%Y-%m-%d %H:%M UTC") if isinstance(created_at, datetime) else "desconocido"
        author_id = snapshot_doc.get("author_id")

        desc = (
            f"**Nombre:** `{snapshot_doc.get('name') or 'sin-nombre'}`\n"
            f"**ID:** `{snapshot_doc.get('snapshot_id', 'N/A')}`\n"
            f"**Activo:** {'Si' if snapshot_doc.get('active') else 'No'}\n"
            f"**Creado:** `{when}`\n"
            f"**Autor:** {f'<@{author_id}>' if author_id else 'Sistema'}"
        )
        summary = (
            f"Roles: `{counts.get('roles', 0)}` | "
            f"Categorias: `{counts.get('categories', 0)}` | "
            f"Canales: `{counts.get('channels', 0)}`"
        )
        return sec_embed(
            title=f"Skeleton — {getattr(guild, 'name', guild.id)}",
            description=desc,
            fields=[("Estructura", summary, False)],
        )

    def list_embed(self, guild: Any, docs: list[dict[str, Any]]) -> discord.Embed:
        if not docs:
            return warn_embed(
                "No hay snapshots guardados para este servidor.",
                title=f"Snapshots — {getattr(guild, 'name', guild.id)}",
            )

        lines: list[str] = []
        for doc in docs:
            created_at = doc.get("created_at")
            when = created_at.strftime("%Y-%m-%d %H:%M UTC") if isinstance(created_at, datetime) else "N/A"
            counts = (doc.get("snapshot") or {}).get("counts") or {}
            marker = "[ACTIVO]" if doc.get("active") else "[-----]"
            lines.append(
                f"`{marker}` **{doc.get('name')}** (`{doc.get('snapshot_id')}`) — "
                f"R:{counts.get('roles', 0)} C:{counts.get('categories', 0)} Ch:{counts.get('channels', 0)} | {when}"
            )
        return sec_embed(
            title=f"Snapshots — {getattr(guild, 'name', guild.id)}",
            description="\n".join(lines),
        )

    def rebuild_summary_embed(self, guild: Any, summary: dict[str, Any]) -> discord.Embed:
        desc = (
            f"**Snapshot:** `{summary.get('snapshot_name')}` (`{summary.get('snapshot_id')}`)\n"
            f"**Modo:** `{summary.get('mode')}`\n"
            f"**Creados:** `{summary.get('created', 0)}` | "
            f"**Restaurados:** `{summary.get('restored', 0)}` | "
            f"**Omitidos:** `{summary.get('skipped', 0)}`"
        )
        if summary.get("deleted", 0):
            desc += f" | **Eliminados:** `{summary['deleted']}`"
        if summary.get("failed", 0):
            desc += f" | **Fallidos:** `{summary['failed']}`"
        if summary.get("guild_name_restored"):
            desc += "\n**Nombre del servidor:** restaurado"
        detail = (
            f"Roles: +{summary.get('roles_created', 0)} / ~{summary.get('roles_restored', 0)} / ={summary.get('roles_skipped', 0)}\n"
            f"Categorias: +{summary.get('categories_created', 0)} / ~{summary.get('categories_restored', 0)} / ={summary.get('categories_skipped', 0)}\n"
            f"Canales: +{summary.get('channels_created', 0)} / ~{summary.get('channels_restored', 0)} / ={summary.get('channels_skipped', 0)}"
        )
        fields = [("Detalle", detail, False)]
        if summary.get("failed", 0):
            fields.append(
                (
                    "Aviso",
                    "Algunos elementos fallaron (revisa que el rol de Null esté arriba en la jerarquía y tenga permisos de Gestionar roles/canales).",
                    False,
                )
            )
        return sec_embed(
            title=f"Skeleton Rebuild — {getattr(guild, 'name', guild.id)}",
            description=desc,
            fields=fields,
        )
