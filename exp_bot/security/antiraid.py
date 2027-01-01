"""Antiraid mass-join and suspicious-account protection engine for Null security."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord

from ..i18n_runtime import localize_embed, normalize_lang
from .access import WhitelistManager
from .ai import SecurityAI
from .storage import MemoryCache, SecurityDB
from .ui import NO_MENTIONS, err_embed, ok_embed, sec_embed, warn_embed

ANTIRAID_PENALTIES: frozenset[str] = frozenset({"kick", "ban", "quarantine", "timeout"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AntiraidEngine:
    """Mass-join, account-age, and no-avatar protection engine."""

    DEFAULT_RAID_DURATION_SECONDS = 60.0
    DEFAULT_TIMEOUT_MINUTES = 60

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
        self._raid_mode_active_guilds: set[int] = set()
        self._incident_events: dict[int, list[str]] = {}

    # ---------- Config Management ----------

    @classmethod
    def default_config(cls, guild_id: int) -> dict[str, Any]:
        return {
            "guild_id": int(guild_id),
            "enabled": False,
            "punishment": "kick",
            "timeout_minutes": cls.DEFAULT_TIMEOUT_MINUTES,
            "massjoin_enabled": False,
            "massjoin_threshold": 10,
            "massjoin_timeframe": 10,
            "raid_duration": int(cls.DEFAULT_RAID_DURATION_SECONDS),
            "account_age_enabled": False,
            "min_age_days": 7,
            "no_avatar_enabled": False,
            "logs_channel_id": None,
            "quarantine_role_id": None,
            "owner_dm_alerts": False,
        }

    def _normalize_config(self, guild_id: int, doc: Optional[dict[str, Any]]) -> dict[str, Any]:
        cfg = self.default_config(guild_id)
        if not doc:
            return cfg

        for key in (
            "enabled",
            "punishment",
            "timeout_minutes",
            "massjoin_enabled",
            "massjoin_threshold",
            "massjoin_timeframe",
            "raid_duration",
            "account_age_enabled",
            "min_age_days",
            "no_avatar_enabled",
            "logs_channel_id",
            "quarantine_role_id",
            "owner_dm_alerts",
        ):
            if key in doc:
                cfg[key] = doc[key]

        # Legacy key aliases
        if "punishment" not in doc and doc.get("penalty") in ANTIRAID_PENALTIES:
            cfg["punishment"] = doc["penalty"]
        if cfg["logs_channel_id"] is None and doc.get("log_channel") is not None:
            cfg["logs_channel_id"] = doc["log_channel"]
        if "min_age_days" not in doc and doc.get("min_account_age") is not None:
            cfg["min_age_days"] = int(doc["min_account_age"])

        if cfg["punishment"] not in ANTIRAID_PENALTIES:
            cfg["punishment"] = "kick"
        cfg["timeout_minutes"] = max(1, min(int(cfg.get("timeout_minutes", 60) or 60), 40320))
        cfg["massjoin_threshold"] = max(2, min(int(cfg.get("massjoin_threshold", 10) or 10), 100))
        cfg["massjoin_timeframe"] = max(1, min(int(cfg.get("massjoin_timeframe", 10) or 10), 300))
        cfg["raid_duration"] = max(1, min(int(cfg.get("raid_duration", 60) or 60), 3600))
        cfg["min_age_days"] = max(0, min(int(cfg.get("min_age_days", 7) or 0), 3650))
        return cfg

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        cached = self._config_cache.get(gid)
        if cached is not None:
            return copy.deepcopy(cached)

        doc = await self.db.antiraid.find_one({"guild_id": gid})
        cfg = self._normalize_config(gid, doc)
        self._config_cache[gid] = copy.deepcopy(cfg)
        return cfg

    async def _save_config(self, guild_id: int, cfg: dict[str, Any]) -> dict[str, Any]:
        gid = int(guild_id)
        normalized = self._normalize_config(gid, cfg)
        await self.db.antiraid.update_one(
            {"guild_id": gid},
            {"$set": normalized},
            upsert=True,
        )
        self._config_cache[gid] = copy.deepcopy(normalized)
        await self.cache.delete(f"{self.cache.PREFIX_ANTIRAID}settings:{gid}")
        return normalized

    async def invalidate_cache(self, guild_id: int) -> None:
        gid = int(guild_id)
        self._config_cache.pop(gid, None)
        await self.cache.delete(f"{self.cache.PREFIX_ANTIRAID}settings:{gid}")

    # ---------- Control Methods ----------

    async def enable(self, guild_id: int) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["enabled"] = True
        return await self._save_config(guild_id, cfg)

    async def disable(self, guild_id: int) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["enabled"] = False
        return await self._save_config(guild_id, cfg)

    async def set_punishment(
        self,
        guild_id: int,
        punishment: str,
        *,
        timeout_minutes: Optional[int] = None,
    ) -> dict[str, Any]:
        val = str(punishment or "").strip().lower()
        if val not in ANTIRAID_PENALTIES:
            raise ValueError(
                f"Penalizacion invalida: {punishment}. Opciones: {', '.join(sorted(ANTIRAID_PENALTIES))}."
            )
        cfg = await self.get_config(guild_id)
        cfg["punishment"] = val
        if timeout_minutes is not None:
            mins = int(timeout_minutes)
            if not 1 <= mins <= 40320:
                raise ValueError("`timeout_minutes` debe estar entre 1 y 40320 (28 dias).")
            cfg["timeout_minutes"] = mins
        return await self._save_config(guild_id, cfg)

    async def configure_massjoin(
        self,
        guild_id: int,
        enabled: bool,
        *,
        threshold: Optional[int] = None,
        timeframe: Optional[int] = None,
        raid_duration: Optional[float] = None,
    ) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["massjoin_enabled"] = bool(enabled)
        if threshold is not None:
            t = int(threshold)
            if not 2 <= t <= 100:
                raise ValueError("`threshold` debe estar entre 2 y 100.")
            cfg["massjoin_threshold"] = t
        if timeframe is not None:
            tf = int(timeframe)
            if not 1 <= tf <= 300:
                raise ValueError("`timeframe` debe estar entre 1 y 300 segundos.")
            cfg["massjoin_timeframe"] = tf
        if raid_duration is not None:
            rd = int(raid_duration)
            if not 1 <= rd <= 3600:
                raise ValueError("`raid_duration` debe estar entre 1 y 3600 segundos.")
            cfg["raid_duration"] = rd
        return await self._save_config(guild_id, cfg)

    async def configure_account_age(
        self,
        guild_id: int,
        enabled: bool,
        *,
        min_age_days: Optional[int] = None,
    ) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        if min_age_days is not None:
            days = int(min_age_days)
            if not 0 <= days <= 3650:
                raise ValueError("`min_age_days` debe estar entre 0 y 3650.")
            cfg["min_age_days"] = days
        cfg["account_age_enabled"] = bool(enabled) and cfg["min_age_days"] > 0
        return await self._save_config(guild_id, cfg)

    async def configure_no_avatar(self, guild_id: int, enabled: bool) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["no_avatar_enabled"] = bool(enabled)
        return await self._save_config(guild_id, cfg)

    async def set_logs_channel(self, guild_id: int, channel_id: Optional[int]) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["logs_channel_id"] = int(channel_id) if channel_id is not None else None
        return await self._save_config(guild_id, cfg)

    async def set_quarantine_role(self, guild_id: int, role_id: Optional[int]) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["quarantine_role_id"] = int(role_id) if role_id is not None else None
        return await self._save_config(guild_id, cfg)

    async def set_owner_dm_alerts(self, guild_id: int, enabled: bool) -> dict[str, Any]:
        cfg = await self.get_config(guild_id)
        cfg["owner_dm_alerts"] = bool(enabled)
        return await self._save_config(guild_id, cfg)

    async def is_raid_mode(self, guild_id: int) -> bool:
        return await self.cache.antiraid_is_raid_mode(int(guild_id))

    async def clear_raid_mode(self, guild_id: int) -> bool:
        gid = int(guild_id)
        self._raid_mode_active_guilds.discard(gid)
        self._incident_events.pop(gid, None)
        return await self.cache.delete(f"{self.cache.PREFIX_ANTIRAID}raidmode:{gid}")

    # ---------- Status Embed ----------

    async def status_embed(
        self,
        guild: Any,
        config: Optional[dict[str, Any]] = None,
    ) -> discord.Embed:
        cfg = config if config is not None else await self.get_config(guild.id)
        raid_active = await self.is_raid_mode(guild.id)
        logs_id = cfg.get("logs_channel_id")
        punishment = str(cfg.get("punishment", "kick")).upper()
        if punishment == "TIMEOUT":
            punishment = f"TIMEOUT ({cfg.get('timeout_minutes', 60)}m)"

        desc = (
            f"**Estado:** {'Activo' if cfg.get('enabled') else 'Desactivado'}\n"
            f"**Modo raid:** {'ACTIVO' if raid_active else 'Inactivo'}\n"
            f"**Penalizacion:** `{punishment}`\n"
            f"**Canal de logs:** {f'<#{logs_id}>' if logs_id else 'No configurado'}\n"
            f"**Alertas DM owner:** {'ON' if cfg.get('owner_dm_alerts') else 'OFF'}"
        )

        mj_state = "ON" if cfg.get("massjoin_enabled") else "OFF"
        age_state = "ON" if cfg.get("account_age_enabled") else "OFF"
        av_state = "ON" if cfg.get("no_avatar_enabled") else "OFF"

        rules = (
            f"`[{mj_state}]` **Mass Join:** `{cfg.get('massjoin_threshold', 10)}` ingresos en "
            f"`{cfg.get('massjoin_timeframe', 10)}s` (raid `{cfg.get('raid_duration', 60)}s`)\n"
            f"`[{age_state}]` **Edad minima:** `{cfg.get('min_age_days', 7)}` dias\n"
            f"`[{av_state}]` **Sin avatar:** bloquear cuentas sin avatar personalizado"
        )

        return sec_embed(
            title=f"Antiraid — {getattr(guild, 'name', guild.id)}",
            description=desc,
            fields=[("Protecciones", rules, False)],
        )

    # ---------- Internal Helpers ----------

    def _bot_id(self) -> Optional[int]:
        user = getattr(self.bot, "user", None)
        return int(user.id) if user is not None and getattr(user, "id", None) is not None else None

    def _record_incident(self, guild_id: int, line: str) -> None:
        bucket = self._incident_events.setdefault(int(guild_id), [])
        bucket.append(line)
        if len(bucket) > 50:
            del bucket[:-50]

    async def _resolve_quarantine_role_id(self, guild_id: int, cfg: dict[str, Any]) -> Optional[int]:
        if cfg.get("quarantine_role_id"):
            return int(cfg["quarantine_role_id"])
        an_doc = await self.db.antinuke_servers.find_one({"guild_id": int(guild_id)})
        if an_doc:
            rid = an_doc.get("quarantine_role_id") or an_doc.get("quarantine_role")
            if rid:
                return int(rid)
        return None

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

    async def _send_log_embed(self, guild: Any, cfg: dict[str, Any], embed: discord.Embed) -> None:
        logs_id = cfg.get("logs_channel_id")
        if not logs_id:
            return
        channel = guild.get_channel(int(logs_id)) if hasattr(guild, "get_channel") else None
        if channel is None:
            return
        localize_embed(self._guild_lang(getattr(guild, "id", None)), embed)
        try:
            await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except Exception:
            pass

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
        embed = warn_embed(description, title=title)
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

    async def execute_penalty(
        self,
        member: Any,
        cfg: dict[str, Any],
        reason: str,
        detection_type: str = "Actividad sospechosa",
    ) -> bool:
        guild = member.guild
        penalty = str(cfg.get("punishment", "kick")).lower()

        # Best-effort DM before penalty
        if not getattr(member, "bot", False) and hasattr(member, "send"):
            dm = warn_embed(
                (
                    f"Se aplico **{penalty.upper()}** en **{getattr(guild, 'name', guild.id)}**.\n"
                    f"Deteccion: **{detection_type}**\n"
                    f"Motivo: `{reason}`"
                ),
                title="Null — Accion de Antiraid",
            )
            localize_embed(self._guild_lang(getattr(guild, "id", None)), dm)
            try:
                await asyncio.wait_for(member.send(embed=dm, allowed_mentions=NO_MENTIONS), timeout=0.8)
            except Exception:
                pass

        try:
            if penalty == "ban":
                await member.ban(reason=reason)
            elif penalty == "kick":
                await member.kick(reason=reason)
            elif penalty == "timeout":
                minutes = int(cfg.get("timeout_minutes", self.DEFAULT_TIMEOUT_MINUTES))
                until = _utcnow() + timedelta(minutes=minutes)
                await member.timeout(until, reason=reason)
            elif penalty == "quarantine":
                q_role_id = await self._resolve_quarantine_role_id(guild.id, cfg)
                q_role = guild.get_role(q_role_id) if (q_role_id and hasattr(guild, "get_role")) else None
                if q_role is not None:
                    default_role = getattr(guild, "default_role", None)
                    default_id = getattr(default_role, "id", None)
                    prev_roles = [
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
                                "previous_roles": prev_roles,
                                "moderator_id": self._bot_id(),
                                "reason": reason,
                                "source": "antiraid",
                                "detection_type": detection_type,
                                "timestamp": _utcnow(),
                            }
                        },
                        upsert=True,
                    )
                    await member.edit(roles=[q_role], reason=reason)
                else:
                    await member.kick(reason=f"{reason} (fallback sin rol de cuarentena)")
            else:
                await member.kick(reason=reason)
            return True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return False
        except Exception:
            return False

    # ---------- Raid Mode Auto-Expiry Tick ----------

    async def monitor_raid_mode_tick(self) -> list[int]:
        """Check active raid-mode guilds; emit post-incident AI summary on expiry."""
        expired: list[int] = []
        for guild_id in list(self._raid_mode_active_guilds):
            try:
                still_active = await self.cache.antiraid_is_raid_mode(guild_id)
            except Exception:
                still_active = False

            if still_active:
                continue

            self._raid_mode_active_guilds.discard(guild_id)
            expired.append(guild_id)
            events = self._incident_events.pop(guild_id, [])

            cfg = await self.get_config(guild_id)
            guild = self.bot.get_guild(guild_id) if self.bot and hasattr(self.bot, "get_guild") else None
            if guild is None:
                continue

            if cfg.get("owner_dm_alerts"):
                await self._send_owner_dm(
                    guild,
                    "Antiraid — Modo raid finalizado",
                    "El modo raid expiro y el servidor volvio a estado normal.",
                )

            if self.ai is not None:
                events_text = (
                    "\n".join(events)
                    if events
                    else "Modo raid activado por ingresos masivos y finalizado automaticamente."
                )
                summary = await self.ai.summarize_incident(
                    getattr(guild, "name", str(guild_id)),
                    events_text,
                    guild_id=guild_id,
                    incident_type="antiraid",
                    lang=self._guild_lang(guild_id),
                )
                await self._send_log_embed(
                    guild,
                    cfg,
                    sec_embed(
                        title="Antiraid — Resumen post-incidente",
                        description=summary,
                    ),
                )
            else:
                await self._send_log_embed(
                    guild,
                    cfg,
                    sec_embed(
                        title="Antiraid — Modo raid finalizado",
                        description="La ventana de modo raid expiro y el servidor volvio a estado normal.",
                    ),
                )

        return expired

    # ---------- Event Handler ----------

    async def on_member_join(self, member: Any) -> Optional[str]:
        """Inspect incoming member for raid mode, massjoin, account age, and missing avatar.

        Returns the trigger name if penalized ("raid_mode", "mass_join", "account_age", "no_avatar")
        or None if allowed.
        """
        if getattr(member, "bot", False):
            return None

        guild = member.guild
        cfg = await self.get_config(guild.id)
        if not cfg.get("enabled"):
            return None

        if await self.whitelist.is_whitelisted(
            guild.id,
            member,
            action="all",
            guild=guild,
            bot_id=self._bot_id(),
        ):
            return None

        # 1. Active raid mode -> immediate enforcement
        if await self.cache.antiraid_is_raid_mode(guild.id):
            self._raid_mode_active_guilds.add(int(guild.id))
            ok = await self.execute_penalty(
                member,
                cfg,
                "Null Antiraid: raid_mode",
                "Ingreso durante modo raid activo",
            )
            self._record_incident(
                guild.id,
                f"Ingreso bloqueado durante raid_mode: {member} ({member.id}) -> {'OK' if ok else 'FALLO'}",
            )
            return "raid_mode"

        timeframe = int(cfg.get("massjoin_timeframe", 10))
        await self.cache.antiraid_add_join(
            guild.id,
            member.id,
            ttl=max(float(timeframe) * 2.0, 60.0),
        )

        # 2. Mass-join detection
        if cfg.get("massjoin_enabled"):
            threshold = int(cfg.get("massjoin_threshold", 10))
            recent_ids = await self.cache.antiraid_get_recent_joins(guild.id, timeframe)
            if len(recent_ids) >= threshold:
                duration = float(cfg.get("raid_duration", self.DEFAULT_RAID_DURATION_SECONDS))
                await self.cache.antiraid_set_raid_mode(guild.id, duration=duration)
                newly_active = int(guild.id) not in self._raid_mode_active_guilds
                self._raid_mode_active_guilds.add(int(guild.id))

                if newly_active and cfg.get("owner_dm_alerts"):
                    await self._send_owner_dm(
                        guild,
                        "Antiraid — Modo raid activado",
                        f"Se detectaron **{len(recent_ids)}** ingresos en **{timeframe}s**. "
                        f"Modo raid activo durante **{int(duration)}s**.",
                    )

                await self._send_log_embed(
                    guild,
                    cfg,
                    warn_embed(
                        f"**{len(recent_ids)}** ingresos en `{timeframe}s`. "
                        f"Modo raid activado por `{int(duration)}s`.",
                        title="Antiraid — Raid detectado",
                    ),
                )

                mitigated = 0
                seen: set[int] = set()
                for mid in recent_ids:
                    if mid in seen:
                        continue
                    seen.add(mid)
                    target = guild.get_member(mid) if hasattr(guild, "get_member") else None
                    if target is None and mid == member.id:
                        target = member
                    if target is None or getattr(target, "bot", False):
                        continue
                    if await self.whitelist.is_whitelisted(
                        guild.id,
                        target,
                        action="all",
                        guild=guild,
                        bot_id=self._bot_id(),
                    ):
                        continue
                    if await self.execute_penalty(
                        target,
                        cfg,
                        "Null Antiraid: mass_join",
                        f"Raid detectado ({len(recent_ids)} ingresos en {timeframe}s)",
                    ):
                        mitigated += 1

                self._record_incident(
                    guild.id,
                    f"Mass join detectado: {len(recent_ids)} ingresos en {timeframe}s | "
                    f"mitigados: {mitigated} ({cfg.get('punishment', 'kick')})",
                )
                await self._send_log_embed(
                    guild,
                    cfg,
                    sec_embed(
                        title="Antiraid — Raid mitigado",
                        description=(
                            f"Miembros sancionados: **{mitigated}** (`{str(cfg.get('punishment', 'kick')).upper()}`)."
                        ),
                    ),
                )
                await self.cache.antiraid_clear_joins(guild.id)
                return "mass_join"

        # 3. Minimum account age filter
        if cfg.get("account_age_enabled"):
            min_days = int(cfg.get("min_age_days", 7))
            created_at = getattr(member, "created_at", None)
            if isinstance(created_at, datetime) and min_days > 0:
                age_days = (_utcnow() - _to_utc(created_at)).total_seconds() / 86400.0
                if age_days < min_days:
                    await self.execute_penalty(
                        member,
                        cfg,
                        "Null Antiraid: account_age",
                        f"Cuenta demasiado nueva ({int(age_days)} dias; minimo {min_days} dias)",
                    )
                    await self._send_log_embed(
                        guild,
                        cfg,
                        sec_embed(
                            title="Antiraid — Cuenta bloqueada (edad minima)",
                            description=(
                                f"**{member}** (`{member.id}`) — creada hace **{int(age_days)}** dias "
                                f"(minimo requerido: `{min_days}`)."
                            ),
                        ),
                    )
                    return "account_age"

        # 4. No custom avatar filter
        if cfg.get("no_avatar_enabled"):
            has_avatar = getattr(member, "avatar", None) is not None or (
                getattr(member, "guild_avatar", None) is not None
            )
            if not has_avatar:
                await self.execute_penalty(
                    member,
                    cfg,
                    "Null Antiraid: no_avatar",
                    "Cuenta sin avatar personalizado",
                )
                await self._send_log_embed(
                    guild,
                    cfg,
                    sec_embed(
                        title="Antiraid — Cuenta bloqueada (sin avatar)",
                        description=f"**{member}** (`{member.id}`) no tiene avatar personalizado.",
                    ),
                )
                return "no_avatar"

        return None


# ==============================================================================
# Interactive Settings View
# ==============================================================================


class _AntiraidPunishmentSelect(discord.ui.Select):
    def __init__(self, parent_view: AntiraidSettingsView) -> None:
        self.parent_view = parent_view
        options = [
            discord.SelectOption(label="Kick", value="kick", description="Expulsar del servidor"),
            discord.SelectOption(label="Ban", value="ban", description="Banear permanentemente"),
            discord.SelectOption(label="Quarantine", value="quarantine", description="Aislar con rol cuarentena"),
            discord.SelectOption(label="Timeout", value="timeout", description="Aislar temporalmente (timeout)"),
        ]
        super().__init__(placeholder="Seleccionar penalizacion de Antiraid...", options=options, row=0)

    async def callback(self, interaction: discord.Interaction) -> None:
        val = self.values[0]
        cfg = await self.parent_view.engine.set_punishment(self.parent_view.guild.id, val)
        embed = await self.parent_view.engine.status_embed(self.parent_view.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self.parent_view, allowed_mentions=NO_MENTIONS)


class AntiraidSettingsView(discord.ui.View):
    """Owner-locked interactive settings panel for Null Antiraid."""

    def __init__(
        self,
        engine: AntiraidEngine,
        guild: Any,
        owner_id: int,
        *,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.engine = engine
        self.guild = guild
        self.owner_id = int(owner_id)
        self.message: Optional[discord.Message] = None
        self.add_item(_AntiraidPunishmentSelect(self))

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

    @discord.ui.button(label="Activar/Desactivar", style=discord.ButtonStyle.primary, row=1)
    async def toggle_enabled_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.engine.get_config(self.guild.id)
        if cfg.get("enabled"):
            cfg = await self.engine.disable(self.guild.id)
        else:
            cfg = await self.engine.enable(self.guild.id)
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Mass Join", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_massjoin_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.engine.get_config(self.guild.id)
        cfg = await self.engine.configure_massjoin(self.guild.id, not cfg.get("massjoin_enabled", False))
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Edad Minima", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_age_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.engine.get_config(self.guild.id)
        new_state = not cfg.get("account_age_enabled", False)
        min_days = max(1, int(cfg.get("min_age_days", 7) or 7))
        cfg = await self.engine.configure_account_age(self.guild.id, new_state, min_age_days=min_days)
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Sin Avatar", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_avatar_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cfg = await self.engine.get_config(self.guild.id)
        cfg = await self.engine.configure_no_avatar(self.guild.id, not cfg.get("no_avatar_enabled", False))
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Activar Todo", style=discord.ButtonStyle.secondary, row=2)
    async def enable_all_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.enable(self.guild.id)
        await self.engine.configure_massjoin(self.guild.id, True)
        await self.engine.configure_account_age(self.guild.id, True, min_age_days=7)
        cfg = await self.engine.configure_no_avatar(self.guild.id, True)
        embed = await self.engine.status_embed(self.guild, cfg)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Limpiar Raid", style=discord.ButtonStyle.secondary, row=2)
    async def clear_raid_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.engine.clear_raid_mode(self.guild.id)
        embed = await self.engine.status_embed(self.guild)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
        await interaction.followup.send(
            embed=ok_embed("Modo raid limpiado."),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
