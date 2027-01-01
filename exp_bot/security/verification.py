"""Persistent member verification system (button & captcha) for Null."""

from __future__ import annotations

import copy
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Optional

import discord

from ..i18n_runtime import localize_embed, normalize_lang
from .storage import SecurityDB
from .ui import NO_MENTIONS, err_embed, ok_embed, sec_embed, warn_embed

logger = logging.getLogger(__name__)


def _guild_lang_from_client(client: Any, guild_id: Optional[int]) -> str:
    if not guild_id or client is None:
        return "es"
    store = getattr(getattr(client, "service", None), "store", None)
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            return normalize_lang(fn(int(guild_id)))
        except Exception:
            return "es"
    return "es"

VERIFY_BUTTON_CUSTOM_ID = "null:verify:start"
VALID_VERIFICATION_MODES: tuple[str, ...] = ("button", "captcha")
# Unambiguous uppercase alphanumeric alphabet (excludes 0/O, 1/I/L)
_CAPTCHA_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CAPTCHA_LENGTH = 6

DEFAULT_PANEL_TITLE = "Verificación"
DEFAULT_BUTTON_DESCRIPTION = (
    "Bienvenido al servidor.\n\n"
    "Pulsa el botón **Verificarme** para confirmar tu acceso."
)
DEFAULT_CAPTCHA_DESCRIPTION = (
    "Bienvenido al servidor.\n\n"
    "Pulsa el botón **Verificarme** y completa el código de verificación para obtener acceso."
)

_DEFAULT_VERIFICATION_CONFIG: dict[str, Any] = {
    "enabled": False,
    "mode": "button",
    "verified_role_id": None,
    "unverified_role_id": None,
    "channel_id": None,
    "panel_title": DEFAULT_PANEL_TITLE,
    "panel_description": "",
    "log_channel_id": None,
    "configured": False,
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _can_manage_role(guild: Any, role: Any) -> bool:
    if role is None:
        return False
    if getattr(role, "managed", False):
        return False
    is_default = getattr(role, "is_default", None)
    if callable(is_default) and is_default():
        return False
    me = getattr(guild, "me", None)
    bot_top_role = getattr(me, "top_role", None) if me is not None else None
    if bot_top_role is None:
        return True
    try:
        return bool(role < bot_top_role)
    except TypeError:
        return getattr(role, "position", 0) < getattr(bot_top_role, "position", 0)


def _member_has_role(member: Any, role_id: int) -> bool:
    roles = getattr(member, "roles", None) or ()
    for role in roles:
        rid = role if isinstance(role, int) else getattr(role, "id", None)
        if rid is not None and int(rid) == int(role_id):
            return True
    return False


def _resolve_member(interaction: Any) -> Any:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        return None
    user = getattr(interaction, "user", None)
    if user is None:
        return None
    if isinstance(user, discord.Member) or hasattr(user, "add_roles"):
        return user
    get_member = getattr(guild, "get_member", None)
    return get_member(user.id) if callable(get_member) else None


def generate_captcha_code(length: int = CAPTCHA_LENGTH) -> str:
    """Generate a crisp alphanumeric verification challenge code."""
    size = max(4, min(12, int(length)))
    return "".join(secrets.choice(_CAPTCHA_ALPHABET) for _ in range(size))


class VerificationCaptchaModal(discord.ui.Modal, title="Verificación"):
    """Modal presenting a 6-char alphanumeric challenge verified case-insensitively."""

    def __init__(
        self,
        engine: "VerificationEngine",
        *,
        code: Optional[str] = None,
    ) -> None:
        super().__init__(title="Verificación")
        self.engine = engine
        self.expected_code = str(code or generate_captcha_code()).strip().upper()
        self.code_input = discord.ui.TextInput(
            label=f"Escribe el código: {self.expected_code}",
            placeholder="Ingresa el código mostrado arriba",
            min_length=len(self.expected_code),
            max_length=len(self.expected_code),
            required=True,
        )
        self.add_item(self.code_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = getattr(interaction, "guild", None)
        if guild is None:
            await interaction.response.send_message(
                embed=err_embed("Este panel solo funciona dentro de un servidor."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        member = _resolve_member(interaction)
        if member is None:
            await interaction.response.send_message(
                embed=err_embed("No fue posible identificar tu perfil en este servidor."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        submitted = str(self.code_input.value or "").strip().upper()
        if submitted != self.expected_code:
            await interaction.response.send_message(
                embed=err_embed("Código incorrecto. Inténtalo nuevamente.", title="Verificación fallida"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        ok, msg = await self.engine.verify_member(
            guild,
            member,
            reason="Null Verificación (captcha)",
            lang=_guild_lang_from_client(getattr(interaction, "client", None), getattr(guild, "id", None)),
        )
        embed = ok_embed(msg, title="Verificación completada") if ok else err_embed(msg)
        await interaction.response.send_message(
            embed=embed,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


class VerificationView(discord.ui.View):
    """Persistent verification panel view compatible with `client.add_view(VerificationView(engine))`."""

    def __init__(
        self,
        engine: "VerificationEngine",
        *,
        timeout: Optional[float] = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.engine = engine

    @discord.ui.button(
        label="Verificarme",
        style=discord.ButtonStyle.secondary,
        custom_id=VERIFY_BUTTON_CUSTOM_ID,
    )
    async def start_verification(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        guild = getattr(interaction, "guild", None)
        if guild is None:
            await interaction.response.send_message(
                embed=err_embed("Este panel solo funciona dentro de un servidor."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        member = _resolve_member(interaction)
        if member is None:
            await interaction.response.send_message(
                embed=err_embed("No fue posible identificar tu perfil en este servidor."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        cfg = await self.engine.get_config(guild.id)
        if not cfg["configured"] or not cfg["enabled"]:
            await interaction.response.send_message(
                embed=warn_embed("El sistema de verificación no está activo en este servidor."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        verified_role_id = cfg["verified_role_id"]
        unverified_role_id = cfg["unverified_role_id"]
        already_verified = (
            verified_role_id is not None
            and _member_has_role(member, verified_role_id)
            and not (unverified_role_id is not None and _member_has_role(member, unverified_role_id))
        )
        if already_verified:
            await interaction.response.send_message(
                embed=ok_embed("Ya estás verificado en este servidor.", title="Verificación"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        if cfg["mode"] == "captcha":
            modal = VerificationCaptchaModal(self.engine)
            await interaction.response.send_modal(modal)
            return

        ok, msg = await self.engine.verify_member(
            guild,
            member,
            reason="Null Verificación (botón)",
            lang=_guild_lang_from_client(getattr(interaction, "client", None), getattr(guild, "id", None)),
        )
        embed = ok_embed(msg, title="Verificación completada") if ok else err_embed(msg)
        await interaction.response.send_message(
            embed=embed,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


class VerificationEngine:
    """Per-guild member verification manager (button / captcha) backed by SecurityDB."""

    VALID_MODES: tuple[str, ...] = VALID_VERIFICATION_MODES

    def __init__(self, db: SecurityDB) -> None:
        self.db = db
        self._cache: dict[int, dict[str, Any]] = {}

    def invalidate_cache(self, guild_id: int) -> None:
        self._cache.pop(int(guild_id), None)

    @staticmethod
    def generate_captcha_code(length: int = CAPTCHA_LENGTH) -> str:
        return generate_captcha_code(length)

    def _normalize_config(self, guild_id: int, doc: Optional[dict[str, Any]]) -> dict[str, Any]:
        cfg = copy.deepcopy(_DEFAULT_VERIFICATION_CONFIG)
        cfg["guild_id"] = int(guild_id)
        if not doc:
            return cfg
        cfg["configured"] = True
        cfg["enabled"] = bool(doc.get("enabled", False))
        raw_mode = str(doc.get("mode") or "button").strip().lower()
        cfg["mode"] = raw_mode if raw_mode in self.VALID_MODES else "button"
        for id_field in ("verified_role_id", "unverified_role_id", "channel_id", "log_channel_id"):
            val = doc.get(id_field)
            cfg[id_field] = int(val) if val is not None else None
        title = str(doc.get("panel_title") or "").strip()
        cfg["panel_title"] = title[:256] if title else DEFAULT_PANEL_TITLE
        cfg["panel_description"] = str(doc.get("panel_description") or "").strip()[:4096]
        return cfg

    # ---------- Management methods ----------

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        if gid in self._cache:
            return copy.deepcopy(self._cache[gid])
        doc = await self.db.verification_settings.find_one({"guild_id": gid})
        cfg = self._normalize_config(gid, doc)
        self._cache[gid] = cfg
        return copy.deepcopy(cfg)

    async def setup(
        self,
        guild_id: int,
        *,
        verified_role_id: int,
        mode: str = "button",
        unverified_role_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        panel_title: Optional[str] = None,
        panel_description: Optional[str] = None,
        log_channel_id: Optional[int] = None,
    ) -> dict[str, Any]:
        gid = int(guild_id)
        clean_mode = str(mode or "button").strip().lower()
        if clean_mode not in self.VALID_MODES:
            raise ValueError(f"Modo inválido: {mode!r}. Usa: {', '.join(self.VALID_MODES)}")

        clean_title = (str(panel_title).strip()[:256] if panel_title else DEFAULT_PANEL_TITLE)
        clean_desc = str(panel_description).strip()[:4096] if panel_description else ""

        payload: dict[str, Any] = {
            "guild_id": gid,
            "enabled": True,
            "mode": clean_mode,
            "verified_role_id": int(verified_role_id),
            "unverified_role_id": int(unverified_role_id) if unverified_role_id is not None else None,
            "channel_id": int(channel_id) if channel_id is not None else None,
            "panel_title": clean_title,
            "panel_description": clean_desc,
            "log_channel_id": int(log_channel_id) if log_channel_id is not None else None,
            "updated_at": _utcnow(),
        }
        await self.db.verification_settings.update_one(
            {"guild_id": gid},
            {"$set": payload, "$setOnInsert": {"created_at": _utcnow()}},
            upsert=True,
        )
        self.invalidate_cache(gid)
        return await self.get_config(gid)

    async def disable(self, guild_id: int) -> bool:
        gid = int(guild_id)
        res = await self.db.verification_settings.update_one(
            {"guild_id": gid},
            {"$set": {"enabled": False, "updated_at": _utcnow()}},
        )
        self.invalidate_cache(gid)
        return res.matched_count > 0

    async def remove(self, guild_id: int) -> bool:
        gid = int(guild_id)
        res = await self.db.verification_settings.delete_one({"guild_id": gid})
        self.invalidate_cache(gid)
        return res.deleted_count > 0

    async def build_panel_embed(
        self,
        guild_id: int,
        *,
        guild: Optional[Any] = None,
    ) -> discord.Embed:
        cfg = await self.get_config(guild_id)
        title = cfg["panel_title"] or DEFAULT_PANEL_TITLE
        description = cfg["panel_description"]
        if not description:
            description = (
                DEFAULT_CAPTCHA_DESCRIPTION if cfg["mode"] == "captcha" else DEFAULT_BUTTON_DESCRIPTION
            )
        return sec_embed(title=title, description=description)

    async def status_embed(
        self,
        guild_id: int,
        *,
        guild: Optional[Any] = None,
    ) -> discord.Embed:
        cfg = await self.get_config(guild_id)
        title = "Verificación"
        if guild is not None and getattr(guild, "name", None):
            title = f"Verificación — {guild.name}"

        if not cfg["configured"]:
            return sec_embed(
                title=title,
                description="El sistema de verificación no está configurado en este servidor.",
            )

        state = "Activo" if cfg["enabled"] else "Desactivado"
        verified_val = f"<@&{cfg['verified_role_id']}>" if cfg["verified_role_id"] else "No configurado"
        unverified_val = (
            f"<@&{cfg['unverified_role_id']}>" if cfg["unverified_role_id"] else "No configurado"
        )
        channel_val = f"<#{cfg['channel_id']}>" if cfg["channel_id"] else "No configurado"

        return sec_embed(
            title=title,
            description="Configuración actual del sistema de verificación.",
            fields=[
                ("Estado", state, True),
                ("Modo", f"`{cfg['mode']}`", True),
                ("Canal del panel", channel_val, True),
                ("Rol verificado", verified_val, True),
                ("Rol no verificado", unverified_val, True),
            ],
        )

    # ---------- Runtime hooks & verification execution ----------

    async def on_member_join(self, member: Any) -> bool:
        """Assign the configured `unverified_role_id` to new human members when verification is enabled."""
        if member is None or getattr(member, "guild", None) is None:
            return False
        if getattr(member, "bot", False):
            return False

        guild = member.guild
        cfg = await self.get_config(guild.id)
        if not cfg["enabled"] or not cfg["unverified_role_id"]:
            return False

        role = guild.get_role(cfg["unverified_role_id"])
        if not _can_manage_role(guild, role):
            return False
        if _member_has_role(member, role.id):
            return False

        try:
            await member.add_roles(role, reason="Null Verificación: pendiente de verificación")
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("[Verification] No se pudo asignar rol no verificado en guild=%s: %s", guild.id, exc)
            return False

    async def verify_member(
        self,
        guild: Any,
        member: Any,
        *,
        reason: str = "Null Verificación completada",
        lang: str = "es",
    ) -> tuple[bool, str]:
        """Grant `verified_role_id` and remove `unverified_role_id` for `member`."""
        cfg = await self.get_config(guild.id)
        if not cfg["configured"] or not cfg["enabled"]:
            return False, "El sistema de verificación no está activo en este servidor."

        verified_role_id = cfg["verified_role_id"]
        if verified_role_id is not None:
            v_role = guild.get_role(verified_role_id)
            if v_role is None:
                return False, "El rol de verificado configurado ya no existe."
            if not _can_manage_role(guild, v_role):
                return False, "No tengo jerarquía suficiente para asignar el rol de verificado."
            if not _member_has_role(member, v_role.id):
                try:
                    await member.add_roles(v_role, reason=reason)
                except (discord.Forbidden, discord.HTTPException):
                    return False, "No pude asignar el rol de verificado por falta de permisos."

        unverified_role_id = cfg["unverified_role_id"]
        if unverified_role_id is not None:
            u_role = guild.get_role(unverified_role_id)
            if u_role is not None and _can_manage_role(guild, u_role) and _member_has_role(member, u_role.id):
                try:
                    await member.remove_roles(u_role, reason=reason)
                except (discord.Forbidden, discord.HTTPException):
                    pass

        log_channel_id = cfg.get("log_channel_id")
        if log_channel_id:
            log_channel = guild.get_channel(log_channel_id)
            if log_channel is not None:
                embed = sec_embed(
                    title="Miembro verificado",
                    description=f"{getattr(member, 'mention', member.id)} (`{member.id}`) completó la verificación.",
                    fields=[("Modo", f"`{cfg['mode']}`", True)],
                )
                eff_lang = normalize_lang(lang)
                if eff_lang == "es":
                    state_client = getattr(getattr(guild, "_state", None), "_get_client", None)
                    bot_client = state_client() if callable(state_client) else getattr(self, "bot", None)
                    eff_lang = _guild_lang_from_client(bot_client, getattr(guild, "id", None))
                localize_embed(eff_lang, embed)
                try:
                    await log_channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
                except discord.HTTPException:
                    pass

        return True, "Verificación completada. Bienvenido al servidor."
