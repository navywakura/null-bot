"""Unified security runtime coordinating all Null security engines and event hooks."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .access import FakePermsManager, WhitelistManager
from .ai import SecurityAI
from .antinuke import AntinukeEngine
from .antiraid import AntiraidEngine
from .content import AutoResponderEngine, AutoRoleEngine, FilterEngine
from .skeleton import SkeletonManager
from .storage import MemoryCache, SecurityDB
from .verification import VerificationEngine, VerificationView

logger = logging.getLogger(__name__)


class SecurityRuntime:
    """Lifecycle and event dispatch hub for Null security subsystems."""

    def __init__(self, bot: Any, config: Any) -> None:
        self.bot = bot
        self.config = config

        raw_data_dir = getattr(config, "data_dir", None)
        data_dir = Path(raw_data_dir) if raw_data_dir is not None else Path("data")
        data_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = data_dir / "security.sqlite3"
        self.db = SecurityDB(self.db_path)
        self.cache = MemoryCache()
        self.ai = SecurityAI(config)

        bot_user = getattr(bot, "user", None)
        bot_id = int(bot_user.id) if bot_user is not None and getattr(bot_user, "id", None) is not None else None

        self.whitelist = WhitelistManager(self.db, self.cache, bot_id=bot_id)
        self.fakeperms = FakePermsManager(self.db, self.cache, whitelist=self.whitelist)
        self.antinuke = AntinukeEngine(bot, self.db, self.cache, self.whitelist, ai=self.ai)
        self.antiraid = AntiraidEngine(bot, self.db, self.cache, self.whitelist, ai=self.ai)
        self.skeleton = SkeletonManager(self.db, antinuke=self.antinuke)
        self.filter = FilterEngine(bot, self.db, self.cache, self.whitelist, ai=self.ai)
        self.autoresponder = AutoResponderEngine(self.db)
        self.autorole = AutoRoleEngine(self.db)
        self.verification = VerificationEngine(self.db)

        self._views_registered = False
        self._closed = False

    async def ensure_initial_skeleton(
        self,
        guild: Any,
        *,
        author_id: Optional[int] = None,
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        """Crea un backup Skeleton inicial automáticamente si el servidor todavía no tiene ninguno."""
        gid = int(getattr(guild, "id", 0) or 0)
        if not gid:
            return False, None
        existing = await self.skeleton.list_snapshots(gid, limit=5)
        if existing:
            active = next((s for s in existing if s.get("active")), existing[0])
            return False, active
        try:
            doc = await self.skeleton.save_snapshot(guild, name="inicial", author_id=author_id)
            return True, doc
        except Exception:
            logger.debug("ensure_initial_skeleton_failed guild=%s", gid, exc_info=True)
            return False, None

    def _sync_bot_id(self) -> None:
        bot_user = getattr(self.bot, "user", None)
        uid = getattr(bot_user, "id", None) if bot_user is not None else None
        if uid is not None and self.whitelist.bot_id != int(uid):
            self.whitelist.bot_id = int(uid)

    async def _safe_call(
        self,
        label: str,
        fn: Callable[..., Awaitable[Any]],
        *args: Any,
        default: Any = None,
        **kwargs: Any,
    ) -> Any:
        try:
            return await fn(*args, **kwargs)
        except Exception:
            logger.exception("security_runtime_hook_error hook=%s", label)
            return default

    def register_persistent_views(self, bot: Optional[Any] = None) -> VerificationView:
        """Register persistent security UI views on the Discord client."""
        target_bot = bot if bot is not None else self.bot
        view = VerificationView(self.verification)
        add_view = getattr(target_bot, "add_view", None)
        if callable(add_view):
            try:
                add_view(view)
                self._views_registered = True
            except Exception:
                logger.exception("security_runtime_register_views_failed")
        return view

    # ==========================================================================
    # Unified Discord Event Hooks
    # ==========================================================================

    async def on_bot_message(self, message: Any) -> bool:
        """Run antinuke checks on bot/webhook/User-App messages (Global Blacklist, webhook flood, @everyone)."""
        self._sync_bot_id()
        return bool(
            await self._safe_call("antinuke.on_message", self.antinuke.on_message, message, default=False)
        )

    async def on_message(self, message: Any) -> bool:
        """Run antinuke + content filter; if deleted return True, else run autoresponder."""
        self._sync_bot_id()
        antinuke_acted = bool(
            await self._safe_call("antinuke.on_message", self.antinuke.on_message, message, default=False)
        )
        filter_deleted = bool(
            await self._safe_call("filter.on_message", self.filter.on_message, message, default=False)
        )
        if antinuke_acted or filter_deleted:
            return True

        await self._safe_call(
            "autoresponder.on_message",
            self.autoresponder.on_message,
            self.bot,
            message,
            default=False,
        )
        return False

    async def on_member_join(self, member: Any) -> None:
        """Dispatch member join through antinuke (antibot), antiraid, autorole, and verification."""
        self._sync_bot_id()
        await self._safe_call("antinuke.on_member_join", self.antinuke.on_member_join, member)
        await self._safe_call("antiraid.on_member_join", self.antiraid.on_member_join, member)
        await self._safe_call("autorole.on_member_join", self.autorole.on_member_join, member)
        await self._safe_call("verification.on_member_join", self.verification.on_member_join, member)

    async def on_member_ban(self, guild: Any, user: Any) -> None:
        self._sync_bot_id()
        await self._safe_call("antinuke.on_member_ban", self.antinuke.on_member_ban, guild, user)

    async def on_member_remove(self, member: Any) -> None:
        self._sync_bot_id()
        await self._safe_call("antinuke.on_member_remove", self.antinuke.on_member_remove, member)

    async def on_member_update(self, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_member_update",
            self.antinuke.on_member_update,
            before,
            after,
        )

    async def on_guild_channel_create(self, channel: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_channel_create",
            self.antinuke.on_guild_channel_create,
            channel,
        )

    async def on_guild_channel_delete(self, channel: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_channel_delete",
            self.antinuke.on_guild_channel_delete,
            channel,
        )

    async def on_guild_channel_update(self, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_channel_update",
            self.antinuke.on_guild_channel_update,
            before,
            after,
        )

    async def on_guild_role_create(self, role: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_role_create",
            self.antinuke.on_guild_role_create,
            role,
        )

    async def on_guild_role_delete(self, role: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_role_delete",
            self.antinuke.on_guild_role_delete,
            role,
        )

    async def on_guild_role_update(self, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_role_update",
            self.antinuke.on_guild_role_update,
            before,
            after,
        )

    async def on_guild_integrations_update(self, guild: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_integrations_update",
            self.antinuke.on_guild_integrations_update,
            guild,
        )

    async def on_guild_update(self, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_update",
            self.antinuke.on_guild_update,
            before,
            after,
        )

    async def on_webhooks_update(self, channel: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_webhooks_update",
            self.antinuke.on_webhooks_update,
            channel,
        )

    async def on_guild_emojis_update(self, guild: Any, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_emojis_update",
            self.antinuke.on_guild_emojis_update,
            guild,
            before,
            after,
        )

    async def on_guild_stickers_update(self, guild: Any, before: Any, after: Any) -> None:
        self._sync_bot_id()
        await self._safe_call(
            "antinuke.on_guild_stickers_update",
            self.antinuke.on_guild_stickers_update,
            guild,
            before,
            after,
        )

    # ==========================================================================
    # Background Tick & Shutdown
    # ==========================================================================

    async def background_tick(self) -> dict[str, Any]:
        """Run periodic maintenance tasks for attack expiry, raid expiry, and cache pruning."""
        expired_attacks = await self._safe_call(
            "antinuke.check_attack_expiry_tick",
            self.antinuke.check_attack_expiry_tick,
            default=[],
        )
        ended_raids = await self._safe_call(
            "antiraid.monitor_raid_mode_tick",
            self.antiraid.monitor_raid_mode_tick,
            default=[],
        )
        try:
            purged_cache = int(self.cache.purge_expired())
        except Exception:
            logger.exception("security_runtime_hook_error hook=cache.purge_expired")
            purged_cache = 0
        return {
            "expired_attacks": expired_attacks,
            "ended_raids": ended_raids,
            "purged_cache": purged_cache,
        }

    async def close(self) -> None:
        """Close AI HTTP client and SQLite database cleanly."""
        if self._closed:
            return
        self._closed = True
        try:
            await self.ai.close()
        except Exception:
            logger.exception("security_runtime_close_ai_failed")
        try:
            self.db.close()
        except Exception:
            logger.exception("security_runtime_close_db_failed")


__all__ = ["SecurityRuntime"]
