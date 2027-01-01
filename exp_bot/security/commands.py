"""Slash command groups (11 guild-only security groups) and setup wizard for Null."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import discord
from discord import app_commands

from .. import perms as perm_utils
from ..i18n_runtime import localize_embed, localize_view, normalize_lang
from ..progress import run_cancelable_work
from .access import _ACTION_TO_DISCORD_PERM, FAKEPERM_CATALOG, WHITELIST_PERMS, WHITELIST_PRESETS
from .antinuke import AntinukeAction, AntinukeSettingsView
from .antiraid import AntiraidSettingsView
from .runtime import SecurityRuntime
from .ui import NO_MENTIONS, err_embed, ok_embed, sec_embed, warn_embed
from .verification import VerificationView

logger = logging.getLogger(__name__)


def _guild_lang(client: Any, guild_id: Optional[int]) -> str:
    if not guild_id:
        return "es"
    store = getattr(getattr(client, "service", None), "store", None)
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            return normalize_lang(fn(int(guild_id)))
        except Exception:
            return "es"
    return "es"

_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

SECURITY_GROUP_NAMES: tuple[str, ...] = (
    "seguridad",
    "antinuke",
    "antiraid",
    "whitelist",
    "filtro",
    "skeleton",
    "verificar",
    "autoresponder",
    "autorole",
    "permisos",
    "rol",
)

# Reusable app_commands choices (all <= 25 choices)
_PROFILE_CHOICES = [
    app_commands.Choice(name="Estricto", value="strict"),
    app_commands.Choice(name="Defecto", value="default"),
    app_commands.Choice(name="Permisivo", value="permisivo"),
]

_ANTINUKE_PUNISHMENT_CHOICES = [
    app_commands.Choice(name="Banear", value="ban"),
    app_commands.Choice(name="Expulsar", value="kick"),
    app_commands.Choice(name="Quitar roles", value="strip"),
    app_commands.Choice(name="Cuarentena", value="quarantine"),
]

_ANTINUKE_ACTION_PUNISHMENT_CHOICES = [
    app_commands.Choice(name="Usar castigo global", value="default"),
    *_ANTINUKE_PUNISHMENT_CHOICES,
]

_ANTINUKE_ACTION_CHOICES = [
    app_commands.Choice(name="Banear miembros", value=AntinukeAction.BAN_MEMBERS.value),
    app_commands.Choice(name="Expulsar miembros", value=AntinukeAction.KICK_MEMBERS.value),
    app_commands.Choice(name="Silenciar miembros (timeout)", value=AntinukeAction.TIMEOUT_MEMBERS.value),
    app_commands.Choice(name="Crear canales", value=AntinukeAction.CREATE_CHANNELS.value),
    app_commands.Choice(name="Eliminar canales", value=AntinukeAction.DELETE_CHANNELS.value),
    app_commands.Choice(name="Renombrar/editar canales", value=AntinukeAction.UPDATE_CHANNELS.value),
    app_commands.Choice(name="Crear roles", value=AntinukeAction.CREATE_ROLES.value),
    app_commands.Choice(name="Eliminar roles", value=AntinukeAction.DELETE_ROLES.value),
    app_commands.Choice(name="Editar/modificar roles", value=AntinukeAction.UPDATE_ROLES.value),
    app_commands.Choice(name="Crear emojis", value=AntinukeAction.CREATE_EMOJIS.value),
    app_commands.Choice(name="Eliminar emojis", value=AntinukeAction.DELETE_EMOJIS.value),
    app_commands.Choice(name="Crear stickers", value=AntinukeAction.CREATE_STICKERS.value),
    app_commands.Choice(name="Eliminar stickers", value=AntinukeAction.DELETE_STICKERS.value),
    app_commands.Choice(name="Crear webhooks", value=AntinukeAction.CREATE_WEBHOOKS.value),
    app_commands.Choice(name="Mencionar everyone/here", value=AntinukeAction.MENTION_EVERYONE.value),
    app_commands.Choice(name="Añadir bots", value=AntinukeAction.ADD_BOT.value),
    app_commands.Choice(name="Añadir integraciones/apps", value=AntinukeAction.INTEGRATION_ADD.value),
    app_commands.Choice(name="Editar servidor", value=AntinukeAction.GUILD_UPDATE.value),
]

_GLOBAL_BLACKLIST_ACTION_CHOICES = [
    app_commands.Choice(name="Estado / Listar", value="estado"),
    app_commands.Choice(name="Activar en servidor", value="activar"),
    app_commands.Choice(name="Desactivar en servidor", value="desactivar"),
    app_commands.Choice(name="Agregar ID global (staff Null)", value="agregar"),
    app_commands.Choice(name="Quitar ID global (staff Null)", value="quitar"),
]

_ANTIRAID_PUNISHMENT_CHOICES = [
    app_commands.Choice(name="Expulsar", value="kick"),
    app_commands.Choice(name="Banear", value="ban"),
    app_commands.Choice(name="Cuarentena", value="quarantine"),
    app_commands.Choice(name="Aislar (timeout)", value="timeout"),
]

_MODE_TOGGLE_CHOICES = [
    app_commands.Choice(name="Activar", value="activar"),
    app_commands.Choice(name="Desactivar", value="desactivar"),
    app_commands.Choice(name="Estado", value="estado"),
]

_EVERYONE_BYPASS_CHOICES = [
    app_commands.Choice(name="Agregar usuario", value="agregar_usuario"),
    app_commands.Choice(name="Quitar usuario", value="quitar_usuario"),
    app_commands.Choice(name="Agregar rol", value="agregar_rol"),
    app_commands.Choice(name="Quitar rol", value="quitar_rol"),
    app_commands.Choice(name="Permitir en ataque", value="en_ataque"),
    app_commands.Choice(name="Estado", value="estado"),
]

_CRUD_LIST_CHOICES = [
    app_commands.Choice(name="Agregar", value="agregar"),
    app_commands.Choice(name="Quitar", value="quitar"),
    app_commands.Choice(name="Listar", value="listar"),
]

_SCAM_ACTION_CHOICES = [
    app_commands.Choice(name="Eliminar mensaje", value="delete"),
    app_commands.Choice(name="Eliminar y aislar", value="timeout"),
    app_commands.Choice(name="Solo alertar", value="alert"),
]

_REBUILD_MODE_CHOICES = [
    app_commands.Choice(name="Solo faltantes", value="missing"),
    app_commands.Choice(name="Completo", value="full"),
    app_commands.Choice(name="Limpio (recrear)", value="clean"),
]

_VERIFY_MODE_CHOICES = [
    app_commands.Choice(name="Botón", value="button"),
    app_commands.Choice(name="Captcha", value="captcha"),
]

_MATCH_TYPE_CHOICES = [
    app_commands.Choice(name="Contiene", value="contains"),
    app_commands.Choice(name="Exacto", value="exact"),
    app_commands.Choice(name="Empieza con", value="startswith"),
    app_commands.Choice(name="Termina con", value="endswith"),
    app_commands.Choice(name="Expresión regular", value="regex"),
]

_AUTOROLE_TARGET_CHOICES = [
    app_commands.Choice(name="Humanos", value="human"),
    app_commands.Choice(name="Bots", value="bot"),
    app_commands.Choice(name="Todos", value="all"),
]

_BULK_ROLE_ACTION_CHOICES = [
    app_commands.Choice(name="Agregar rol", value="agregar"),
    app_commands.Choice(name="Quitar rol", value="quitar"),
]


# ==============================================================================
# Runtime & Interaction Helpers
# ==============================================================================


def _choice_val(value: Any) -> Any:
    return getattr(value, "value", value)


def _resolve_config(client: Any) -> Any:
    cfg = getattr(client, "config", None)
    if cfg is not None:
        return cfg
    service = getattr(client, "service", None)
    if service is not None and getattr(service, "config", None) is not None:
        return service.config
    return SimpleNamespace(data_dir=Path("data"))


def get_security_runtime(client: Any) -> SecurityRuntime:
    """Attach or reuse `client.security` as a `SecurityRuntime` instance."""
    existing = getattr(client, "security", None)
    if isinstance(existing, SecurityRuntime):
        return existing
    runtime = SecurityRuntime(client, _resolve_config(client))
    try:
        setattr(client, "security", runtime)
    except Exception:
        pass
    return runtime


async def _reply(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    view: Optional[discord.ui.View] = None,
    ephemeral: bool = False,
) -> None:
    kwargs: dict[str, Any] = {
        "embed": embed,
        "ephemeral": ephemeral,
        "allowed_mentions": NO_MENTIONS,
    }
    if view is not None:
        kwargs["view"] = view

    response = getattr(interaction, "response", None)
    is_done = bool(response.is_done()) if response is not None and callable(getattr(response, "is_done", None)) else False
    if is_done:
        await interaction.followup.send(**kwargs)
    else:
        await interaction.response.send_message(**kwargs)


async def _defer(interaction: discord.Interaction, *, ephemeral: bool = False) -> None:
    response = getattr(interaction, "response", None)
    if response is None:
        return
    is_done = bool(response.is_done()) if callable(getattr(response, "is_done", None)) else False
    if not is_done and callable(getattr(response, "defer", None)):
        try:
            await response.defer(thinking=True, ephemeral=ephemeral)
        except Exception:
            pass


async def _finish_deferred_reply(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    ephemeral: bool = False,
) -> None:
    edit_fn = getattr(interaction, "edit_original_response", None)
    if callable(edit_fn):
        try:
            await edit_fn(
                content=None,
                embed=embed,
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
            return
        except Exception:
            pass
    await _reply(interaction, embed=embed, ephemeral=ephemeral)


def _is_guild_owner(guild: Any, user: Any) -> bool:
    owner_id = getattr(guild, "owner_id", None)
    uid = getattr(user, "id", None)
    return owner_id is not None and uid is not None and int(owner_id) == int(uid)


def _is_bot_operator(client: Any, user: Any) -> bool:
    uid = getattr(user, "id", None)
    if uid is None:
        return False
    cfg = _resolve_config(client)
    owner_id = getattr(cfg, "owner_id", None)
    if owner_id is not None and int(owner_id) == int(uid):
        return True
    admin_ids = getattr(cfg, "admin_ids", ()) or ()
    return int(uid) in {int(x) for x in admin_ids}


async def _require_guild(interaction: discord.Interaction) -> Optional[Any]:
    guild = getattr(interaction, "guild", None)
    if guild is None or not getattr(interaction, "guild_id", None):
        await _reply(
            interaction,
            embed=err_embed("Este comando solo funciona dentro de un servidor."),
            ephemeral=True,
        )
        return None
    return guild


async def _has_security_access(
    runtime: SecurityRuntime,
    guild: Any,
    member: Any,
    *perms: str,
    allow_trusted: bool = True,
) -> bool:
    if _is_guild_owner(guild, member):
        return True

    check_perms = perms or ("security_manage",)
    details = await runtime.fakeperms.effective_details(guild, member)
    denies = set(details.get("deny", ()))
    if "all" in denies:
        return False

    for perm in check_perms:
        if perm in denies:
            continue
        if await runtime.fakeperms.has_effective_perm(guild, member, perm):
            return True

    if allow_trusted:
        uid = int(getattr(member, "id", 0) or 0)
        if uid and await runtime.whitelist.is_trusted(guild.id, uid, owner_id=getattr(guild, "owner_id", None)):
            if not any(p in denies for p in check_perms):
                return True

    return False


async def _require_security_perm(
    interaction: discord.Interaction,
    runtime: SecurityRuntime,
    *perms: str,
    allow_trusted: bool = True,
) -> Optional[Any]:
    guild = await _require_guild(interaction)
    if guild is None:
        return None
    user = getattr(interaction, "user", None)
    if user is None:
        await _reply(
            interaction,
            embed=err_embed("No se pudo verificar tu identidad en este servidor."),
            ephemeral=True,
        )
        return None

    allowed = await _has_security_access(
        runtime,
        guild,
        user,
        *perms,
        allow_trusted=allow_trusted,
    )
    if not allowed:
        discord_perms = [
            _ACTION_TO_DISCORD_PERM.get(p, p) for p in perms if str(p or "").strip()
        ] or ["administrator"]
        perms_txt = perm_utils.format_perms(discord_perms, lang="es")
        await _reply(
            interaction,
            embed=err_embed(
                f"No tienes permisos suficientes para usar este comando de seguridad.\n"
                f"Permisos requeridos: {perms_txt} (o acceso delegado en `/permisos`).",
                title="Acceso denegado",
            ),
            ephemeral=True,
        )
        return None
    return guild


async def _require_owner(interaction: discord.Interaction) -> Optional[Any]:
    guild = await _require_guild(interaction)
    if guild is None:
        return None
    user = getattr(interaction, "user", None)
    if not _is_guild_owner(guild, user):
        await _reply(
            interaction,
            embed=err_embed(
                "Solo el dueño del servidor puede ejecutar esta acción.",
                title="Solo propietario",
            ),
            ephemeral=True,
        )
        return None
    return guild


def _role_position(role: Any) -> int:
    return int(getattr(role, "position", 0) or 0)


def _is_default_role(role: Any, guild: Any) -> bool:
    is_default = getattr(role, "is_default", None)
    if callable(is_default):
        try:
            if is_default():
                return True
        except Exception:
            pass
    return int(getattr(role, "id", 0) or 0) == int(getattr(guild, "id", -1) or -1)


def _check_role_hierarchy(guild: Any, actor: Any, role: Any) -> Optional[str]:
    """Return an error string if `role` cannot be managed by `actor` or the bot."""
    if role is None:
        return "Rol inválido."
    if _is_default_role(role, guild):
        return "No se puede modificar el rol `@everyone`."
    if bool(getattr(role, "managed", False)):
        return "No se puede modificar un rol gestionado por integraciones o bots."

    me = getattr(guild, "me", None)
    bot_top = getattr(me, "top_role", None) if me is not None else None
    if bot_top is not None and _role_position(role) >= _role_position(bot_top):
        return f"El rol **{role.name}** está por encima o al mismo nivel que mi rol más alto."

    if not _is_guild_owner(guild, actor):
        actor_top = getattr(actor, "top_role", None)
        if actor_top is not None and _role_position(role) >= _role_position(actor_top):
            return f"No puedes gestionar el rol **{role.name}** porque iguala o supera tu rol más alto."

    return None


def _parse_hex_color(raw: Optional[str]) -> Optional[discord.Color]:
    if not raw:
        return None
    match = _HEX_COLOR_RE.match(str(raw).strip())
    if not match:
        raise ValueError("Color hexadecimal inválido. Usa el formato `#RRGGBB`, por ejemplo `#FFFFFF`.")
    return discord.Color(int(match.group(1), 16))


def _bool_label(flag: Any) -> str:
    return "Activo" if flag else "Inactivo"


def _build_command_catalog(tree: Any) -> str:
    lines: list[str] = []
    if tree is not None and callable(getattr(tree, "get_commands", None)):
        for cmd in tree.get_commands():
            if isinstance(cmd, app_commands.Group) and cmd.name in SECURITY_GROUP_NAMES:
                for sub in cmd.commands:
                    lines.append(f"/{cmd.name} {sub.name} — {sub.description}")
    if lines:
        return "\n".join(lines)
    return "\n".join(
        [
            "/seguridad instalar — Asistente interactivo de instalación de seguridad",
            "/seguridad estado — Panel general de seguridad",
            "/seguridad auditar — Auditoría inteligente de seguridad con IA",
            "/seguridad buscar — Buscar un comando de seguridad",
            "/antinuke activar — Activar protección antinuke",
            "/antiraid activar — Activar protección antiraid",
            "/whitelist otorgar — Otorgar permisos de lista blanca",
            "/filtro invitaciones — Bloquear invitaciones de Discord",
            "/skeleton guardar — Guardar snapshot estructural del servidor",
            "/verificar setup — Configurar verificación por botón o captcha",
            "/autoresponder agregar — Crear respuesta automática",
            "/autorole agregar — Asignar rol automático al entrar",
            "/permisos permitir — Permitir permiso virtual en Null",
            "/rol dar — Asignar rol respetando jerarquía",
        ]
    )


# ==============================================================================
# Interactive Setup Wizard View (/seguridad instalar)
# ==============================================================================


class _WizardProfileSelect(discord.ui.Select):
    def __init__(self, parent_view: "InstallWizardView") -> None:
        self.parent_view = parent_view
        options = [
            discord.SelectOption(
                label="Perfil Defecto (recomendado)",
                value="default",
                description="Equilibrio entre protección y operación diaria",
                default=(parent_view.selected_profile == "default"),
            ),
            discord.SelectOption(
                label="Perfil Estricto",
                value="strict",
                description="Tolerancia mínima ante cambios masivos",
                default=(parent_view.selected_profile == "strict"),
            ),
            discord.SelectOption(
                label="Perfil Permisivo",
                value="permisivo",
                description="Límites más amplios para equipos grandes",
                default=(parent_view.selected_profile == "permisivo"),
            ),
        ]
        super().__init__(
            placeholder="Seleccionar perfil de Antinuke",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _is_guild_owner(self.parent_view.guild, interaction.user):
            await interaction.response.send_message(
                embed=err_embed("Solo el dueño del servidor puede cambiar la configuración de Antinuke."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        profile = self.values[0]
        self.parent_view.selected_profile = profile
        await self.parent_view.runtime.antinuke.apply_profile(self.parent_view.guild.id, profile)
        for opt in self.options:
            opt.default = opt.value == profile
        embed = await self.parent_view.build_embed(f"Perfil Antinuke actualizado a **{profile}**.")
        await interaction.response.edit_message(embed=embed, view=self.parent_view, allowed_mentions=NO_MENTIONS)


class InstallWizardView(discord.ui.View):
    """Interactive minimalist white (#FFFFF1) security setup wizard for Null."""

    def __init__(
        self,
        runtime: SecurityRuntime,
        guild: Any,
        owner_id: int,
        *,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.guild = guild
        self.owner_id = int(owner_id)
        self.selected_profile = "default"
        self.add_item(_WizardProfileSelect(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=err_embed("Solo el autor del comando puede usar este asistente."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return False
        return True

    async def build_embed(self, note: str = "") -> discord.Embed:
        gid = self.guild.id
        an_cfg = await self.runtime.antinuke.get_config(gid)
        ar_cfg = await self.runtime.antiraid.get_config(gid)
        fl_cfg = await self.runtime.filter.get_config(gid)
        vr_cfg = await self.runtime.verification.get_config(gid)
        snaps = await self.runtime.skeleton.list_snapshots(gid, limit=5)

        desc = (
            "Asistente interactivo de instalación de seguridad para **Null**.\n"
            "Usa los controles inferiores para activar módulos o aplicar la configuración recomendada."
        )
        if note:
            desc = f"{desc}\n\n{note}"

        fields = [
            (
                "Antinuke",
                f"Estado: **{_bool_label(an_cfg.get('enabled'))}** · Perfil: `{an_cfg.get('profile', 'default')}` · Castigo: `{an_cfg.get('punishment', 'strip')}`",
                False,
            ),
            (
                "Antiraid",
                f"Estado: **{_bool_label(ar_cfg.get('enabled'))}** · Massjoin: **{_bool_label(ar_cfg.get('massjoin_enabled'))}** · Edad cuenta: **{_bool_label(ar_cfg.get('account_age_enabled'))}**",
                False,
            ),
            (
                "Filtros",
                f"Invitaciones: **{_bool_label(fl_cfg.get('anti_invites'))}** · Enlaces: **{_bool_label(fl_cfg.get('anti_links'))}** · Antiscam: **{_bool_label(fl_cfg.get('anti_scam'))}**",
                False,
            ),
            (
                "Verificación y Skeleton",
                f"Verificación: **{_bool_label(vr_cfg.get('enabled'))}** · Snapshots: **{len(snaps)}**",
                False,
            ),
        ]
        return sec_embed(
            title=f"Instalación de Seguridad — {getattr(self.guild, 'name', 'Servidor')}",
            description=desc,
            fields=fields,
        )

    @discord.ui.button(label="Aplicar recomendado", style=discord.ButtonStyle.primary, row=1)
    async def apply_recommended_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self.guild.id
        is_owner = _is_guild_owner(self.guild, interaction.user)
        if is_owner:
            await self.runtime.antinuke.enable(gid, profile=self.selected_profile)
        await self.runtime.antiraid.enable(gid)
        await self.runtime.antiraid.configure_massjoin(gid, True, threshold=8, timeframe=10)
        await self.runtime.antiraid.configure_account_age(gid, True, min_age_days=7)
        await self.runtime.filter.toggle(gid, "anti_invites", True)
        await self.runtime.filter.toggle(gid, "anti_scam", True)
        await self.runtime.filter.toggle(gid, "anti_flood", True)
        await self.runtime.filter.toggle(gid, "anti_mass_mentions", True)
        await self.runtime.skeleton.save_snapshot(self.guild, name="inicial", author_id=self.owner_id)
        note = (
            f"Configuración recomendada aplicada (perfil `{self.selected_profile}`, antiraid, filtros y snapshot `inicial`)."
            if is_owner
            else "Antiraid, filtros y snapshot `inicial` aplicados. **Antinuke permanece desactivado** (solo el dueño del servidor puede activarlo)."
        )
        embed = await self.build_embed(note)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Toggle Antinuke", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_antinuke_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not _is_guild_owner(self.guild, interaction.user):
            await interaction.response.send_message(
                embed=err_embed(
                    "Solo el dueño del servidor puede activar o desactivar Antinuke.",
                    title="Solo propietario",
                ),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        gid = self.guild.id
        cfg = await self.runtime.antinuke.get_config(gid)
        if cfg.get("enabled"):
            await self.runtime.antinuke.disable(gid)
            note = "Antinuke desactivado."
        else:
            await self.runtime.antinuke.enable(gid, profile=self.selected_profile)
            created_snap, snap_doc = await self.runtime.ensure_initial_skeleton(
                self.guild, author_id=interaction.user.id
            )
            if created_snap and snap_doc:
                note = (
                    f"Antinuke activado con perfil `{self.selected_profile}` "
                    f"+ backup inicial `{snap_doc.get('name', 'inicial')}` guardado automáticamente."
                )
            else:
                note = f"Antinuke activado con perfil `{self.selected_profile}`."
        embed = await self.build_embed(note)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Toggle Antiraid", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_antiraid_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self.guild.id
        cfg = await self.runtime.antiraid.get_config(gid)
        if cfg.get("enabled"):
            await self.runtime.antiraid.disable(gid)
            note = "Antiraid desactivado."
        else:
            await self.runtime.antiraid.enable(gid)
            await self.runtime.antiraid.configure_massjoin(gid, True)
            note = "Antiraid activado con protección massjoin."
        embed = await self.build_embed(note)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Toggle Filtros", style=discord.ButtonStyle.secondary, row=2)
    async def toggle_filters_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        gid = self.guild.id
        cfg = await self.runtime.filter.get_config(gid)
        new_state = not (cfg.get("anti_invites") or cfg.get("anti_scam"))
        await self.runtime.filter.toggle(gid, "anti_invites", new_state)
        await self.runtime.filter.toggle(gid, "anti_scam", new_state)
        note = "Filtros de invitaciones y antiscam activados." if new_state else "Filtros de invitaciones y antiscam desactivados."
        embed = await self.build_embed(note)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Guardar Snapshot", style=discord.ButtonStyle.secondary, row=2)
    async def save_snapshot_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        doc = await self.runtime.skeleton.save_snapshot(self.guild, author_id=self.owner_id)
        embed = await self.build_embed(f"Snapshot `{doc.get('name', 'default')}` guardado correctamente.")
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Cerrar", style=discord.ButtonStyle.secondary, row=2)
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True
        self.stop()
        embed = await self.build_embed("Asistente cerrado.")
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)


# ==============================================================================
# Registration of All 11 Guild-Only Security Command Groups
# ==============================================================================


def register_security_commands(client: Any) -> SecurityRuntime:
    """Register all 11 guild-only Null security command groups on `client.tree`."""
    rt = get_security_runtime(client)

    # ==========================================================================
    # 1. /seguridad
    # ==========================================================================
    seguridad_group = app_commands.Group(
        name="seguridad",
        description="Centro de seguridad, auditoría IA e instalación de Null",
        guild_only=True,
    )

    @seguridad_group.command(name="instalar", description="Abre el asistente interactivo de instalación de seguridad")
    async def seguridad_instalar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        view = InstallWizardView(rt, guild, interaction.user.id)
        embed = await view.build_embed()
        await _reply(interaction, embed=embed, view=view)

    @seguridad_group.command(name="estado", description="Muestra el resumen general de seguridad del servidor")
    async def seguridad_estado(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        gid = guild.id
        an_cfg = await rt.antinuke.get_config(gid)
        ar_cfg = await rt.antiraid.get_config(gid)
        fl_cfg = await rt.filter.get_config(gid)
        vr_cfg = await rt.verification.get_config(gid)
        wl_sum = await rt.whitelist.get_guild_summary(gid)
        fp_rules = await rt.fakeperms.list_all(gid)
        snaps = await rt.skeleton.list_snapshots(gid, limit=25)
        triggers = await rt.autoresponder.list_triggers(gid)
        ar_roles = await rt.autorole.get_config(gid)
        ai_status = rt.ai.get_status()

        active_snap = next((s.get("name") for s in snaps if s.get("active")), None)
        attack_on, attack_rem = rt.antinuke.get_attack_mode_state(gid)
        raid_on = await rt.antiraid.is_raid_mode(gid)

        fields = [
            (
                "Antinuke",
                f"Estado: **{_bool_label(an_cfg.get('enabled'))}**\n"
                f"Perfil: `{an_cfg.get('profile', 'default')}` · Castigo: `{an_cfg.get('punishment', 'strip')}`\n"
                f"Ataque: **{'Activo (' + str(attack_rem) + 's)' if attack_on else 'No'}** · "
                f"Mantenimiento: **{'Sí' if rt.antinuke.is_maintenance_mode(gid) else 'No'}**",
                True,
            ),
            (
                "Antiraid",
                f"Estado: **{_bool_label(ar_cfg.get('enabled'))}**\n"
                f"Castigo: `{ar_cfg.get('punishment', 'kick')}` · Modo raid: **{'Activo' if raid_on else 'No'}**\n"
                f"Massjoin: **{_bool_label(ar_cfg.get('massjoin_enabled'))}** · Edad: **{_bool_label(ar_cfg.get('account_age_enabled'))}**",
                True,
            ),
            (
                "Filtros",
                f"Invitaciones: **{_bool_label(fl_cfg.get('anti_invites'))}**\n"
                f"Enlaces: **{_bool_label(fl_cfg.get('anti_links'))}** · Antiscam: **{_bool_label(fl_cfg.get('anti_scam'))}**\n"
                f"Palabras bloqueadas: **{len(fl_cfg.get('banned_words', []))}**",
                True,
            ),
            (
                "Verificación y Skeleton",
                f"Verificación: **{_bool_label(vr_cfg.get('enabled'))}** (`{vr_cfg.get('mode', 'button')}`)\n"
                f"Snapshots: **{len(snaps)}** · Activo: `{active_snap or 'ninguno'}`",
                True,
            ),
            (
                "Control de acceso",
                f"Whitelist: **{len(wl_sum.get('users', {}))}** usuarios · **{len(wl_sum.get('roles', []))}** roles\n"
                f"Trusted: **{len(wl_sum.get('trusted', []))}** · Reglas Permisos: **{len(fp_rules)}**",
                True,
            ),
            (
                "Automatización e IA",
                f"AutoResponder: **{len(triggers)}** triggers\n"
                f"AutoRole: **{len(ar_roles.get('human', []))}** humanos · **{len(ar_roles.get('bot', []))}** bots\n"
                f"IA: **{_bool_label(ai_status.get('enabled'))}**",
                True,
            ),
        ]
        all_sec_perms = (
            "view_audit_log",
            "manage_roles",
            "manage_channels",
            "manage_messages",
            "manage_webhooks",
            "kick_members",
            "ban_members",
            "moderate_members",
        )
        missing_bot = perm_utils.missing_bot_perms(guild, all_sec_perms)
        if missing_bot:
            fields.append(
                (
                    "⚠️ Permisos faltantes del bot",
                    f"Para usar todos los módulos de seguridad/moderación, concédele a **Null**: "
                    f"{perm_utils.format_perms(missing_bot, lang='es')}.",
                    False,
                )
            )
        embed = sec_embed(
            title=f"Estado de Seguridad — {getattr(guild, 'name', 'Servidor')}",
            description="Resumen consolidado de todos los módulos de seguridad de **Null**.",
            fields=fields,
        )
        await _reply(interaction, embed=embed)

    @seguridad_group.command(name="auditar", description="Ejecuta una auditoría de seguridad del servidor con IA")
    async def seguridad_auditar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage", "ai_tools")
        if guild is None:
            return
        await _defer(interaction, ephemeral=False)
        gid = guild.id
        lang = _guild_lang(client, gid)
        cfg = getattr(getattr(client, "service", None), "config", None) or getattr(client, "config", None)
        snapshot = {
            "guild_name": getattr(guild, "name", ""),
            "member_count": getattr(guild, "member_count", 0),
            "antinuke": await rt.antinuke.get_config(gid),
            "antiraid": await rt.antiraid.get_config(gid),
            "filter": await rt.filter.get_config(gid),
            "verification": await rt.verification.get_config(gid),
            "whitelist": await rt.whitelist.get_guild_summary(gid),
            "snapshots_count": len(await rt.skeleton.list_snapshots(gid, limit=25)),
        }
        _sec_uid = getattr(getattr(interaction, "user", None), "id", 0)
        _sec_store = getattr(getattr(client, "service", None), "store", None)

        def _log_sec_usage(model_key: str, usage: dict | None) -> None:
            rec = getattr(_sec_store, "record_extra_tokens", None)
            if callable(rec):
                rec(_sec_uid, model_key, usage, kind="aux")

        cancelled, report = await run_cancelable_work(
            interaction,
            lambda: rt.ai.audit_server_security(
                snapshot,
                guild_id=gid,
                guild_name=str(getattr(guild, "name", "")),
                lang=lang,
                on_usage=_log_sec_usage,
            ),
            owner_id=_sec_uid,
            lang=lang,
            admin_ids=getattr(cfg, "admin_ids", ()),
            ephemeral=False,
            show_baking=False,
            status_text="Auditando...",
        )
        if cancelled:
            return
        if callable(getattr(_sec_store, "mark_ai_user", None)) and _sec_uid:
            _sec_store.mark_ai_user(_sec_uid)
        _sec_upd = getattr(client, "update_presence", None)
        if callable(_sec_upd):
            await _sec_upd()
        embed = sec_embed(
            title=f"Auditoría de Seguridad — {getattr(guild, 'name', 'Servidor')}",
            description=report or "No se pudo generar un informe de auditoría.",
        )
        await _finish_deferred_reply(interaction, embed=embed, ephemeral=False)

    @seguridad_group.command(name="buscar", description="Busca comandos de seguridad mediante lenguaje natural")
    @app_commands.describe(consulta="Qué deseas configurar o proteger")
    async def seguridad_buscar(interaction: discord.Interaction, consulta: str) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage", "ai_tools")
        if guild is None:
            return
        await _defer(interaction, ephemeral=True)
        lang = _guild_lang(client, guild.id)
        cfg = getattr(getattr(client, "service", None), "config", None) or getattr(client, "config", None)
        catalog = _build_command_catalog(getattr(client, "tree", None))
        _sec_uid = getattr(getattr(interaction, "user", None), "id", 0)
        _sec_store = getattr(getattr(client, "service", None), "store", None)

        def _log_sec_usage(model_key: str, usage: dict | None) -> None:
            rec = getattr(_sec_store, "record_extra_tokens", None)
            if callable(rec):
                rec(_sec_uid, model_key, usage, kind="aux")

        cancelled, result = await run_cancelable_work(
            interaction,
            lambda: rt.ai.find_command(
                consulta,
                catalog,
                guild_id=guild.id,
                lang=lang,
                on_usage=_log_sec_usage,
            ),
            owner_id=_sec_uid,
            lang=lang,
            admin_ids=getattr(cfg, "admin_ids", ()),
            ephemeral=True,
            show_baking=False,
            status_text="Buscando...",
        )
        if cancelled:
            return
        if callable(getattr(_sec_store, "mark_ai_user", None)) and _sec_uid:
            _sec_store.mark_ai_user(_sec_uid)
        _sec_upd = getattr(client, "update_presence", None)
        if callable(_sec_upd):
            await _sec_upd()
        embed = sec_embed(
            title="Búsqueda de Comandos",
            description=result or "No se encontraron comandos coincidentes.",
            fields=[("Consulta", consulta[:256], False)],
        )
        await _finish_deferred_reply(interaction, embed=embed, ephemeral=True)

    @seguridad_group.command(name="ia", description="Consulta el estado de los proveedores de IA de seguridad")
    async def seguridad_ia(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage", "ai_tools")
        if guild is None:
            return
        status = rt.ai.get_status()
        providers = status.get("providers")
        prov_lines = []
        if isinstance(providers, dict) and providers:
            for pname, pinfo in providers.items():
                if isinstance(pinfo, dict):
                    configured = "Configurado" if pinfo.get("configured", pinfo.get("enabled")) else "No configurado"
                    prov_lines.append(f"`{pname}`: **{configured}**")
                else:
                    prov_lines.append(f"`{pname}`: **{pinfo}**")
        else:
            for pname, cfg_key in (
                ("nvidia", "nvidia_configured"),
                ("groq", "groq_configured"),
                ("openrouter", "openrouter_configured"),
            ):
                if cfg_key in status or pname in status:
                    is_cfg = bool(status.get(cfg_key))
                    configured = "Configurado" if is_cfg else "No configurado"
                    prov_lines.append(f"`{pname}`: **{configured}**")
        embed = sec_embed(
            title="IA de Seguridad",
            description="Estado de asistencia IA para antiscam, auditorías y resúmenes de incidentes.",
            fields=[
                ("Estado general", f"**{_bool_label(status.get('enabled'))}** (fallback local siempre activo)", False),
                ("Proveedores", "\n".join(prov_lines) if prov_lines else "Modo heurístico local", False),
            ],
        )
        await _reply(interaction, embed=embed)

    @seguridad_group.command(name="alertas", description="Activa o desactiva las alertas por DM al dueño del servidor")
    @app_commands.describe(dm_dueno="Enviar alertas críticas por mensaje directo al propietario")
    async def seguridad_alertas(interaction: discord.Interaction, dm_dueno: bool) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antinuke.toggle_flag(guild.id, "owner_dm_alerts", dm_dueno)
        await rt.antiraid.set_owner_dm_alerts(guild.id, dm_dueno)
        state = "activadas" if dm_dueno else "desactivadas"
        await _reply(
            interaction,
            embed=ok_embed(f"Alertas por DM al dueño **{state}** para Antinuke y Antiraid.", title="Alertas de Seguridad"),
        )

    @seguridad_group.command(name="logs", description="Define o limpia el canal unificado de logs de seguridad")
    @app_commands.describe(canal="Canal de texto para logs (déjalo vacío para desactivar)")
    async def seguridad_logs(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        cid = canal.id if canal is not None else None
        await rt.antinuke.set_logs_channel(guild.id, cid)
        await rt.antiraid.set_logs_channel(guild.id, cid)
        await rt.filter.set_logs_channel(guild.id, cid)
        if canal is not None:
            msg = f"Canal de logs unificado establecido en {canal.mention} para Antinuke, Antiraid y Filtros."
        else:
            msg = "Canal de logs unificado desactivado para Antinuke, Antiraid y Filtros."
        await _reply(interaction, embed=ok_embed(msg, title="Logs de Seguridad"))

    # ==========================================================================
    # 2. /antinuke
    # ==========================================================================
    antinuke_group = app_commands.Group(
        name="antinuke",
        description="Protección antinuke, límites, castigos y panel de control",
        guild_only=True,
    )

    @antinuke_group.command(name="estado", description="Muestra la configuración y estado actual del antinuke")
    async def antinuke_estado(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.antinuke.status_embed(guild)
        await _reply(interaction, embed=embed)

    @antinuke_group.command(name="activar", description="Activa el motor antinuke en este servidor (solo dueño)")
    @app_commands.choices(perfil=_PROFILE_CHOICES)
    @app_commands.describe(perfil="Perfil de límites opcional al activar")
    async def antinuke_activar(
        interaction: discord.Interaction,
        perfil: Optional[str] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        prof = _choice_val(perfil)
        try:
            cfg = await rt.antinuke.enable(guild.id, profile=prof)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        created_snap, snap_doc = await rt.ensure_initial_skeleton(guild, author_id=interaction.user.id)
        snap_line = ""
        if created_snap and snap_doc is not None:
            ch_count = len(snap_doc.get("channels") or [])
            rl_count = len(snap_doc.get("roles") or [])
            snap_line = (
                f"\nBackup estructural inicial (`{snap_doc.get('name', 'inicial')}`) guardado automáticamente "
                f"(**{ch_count}** canales, **{rl_count}** roles)."
            )
        elif snap_doc is not None:
            snap_line = f"\nBackup activo existente: `{snap_doc.get('name', 'inicial')}` (usa `/skeleton actualizar` tras cambios grandes)."
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "antinuke", module_label="Antinuke")
        await _reply(
            interaction,
            embed=ok_embed(
                f"Antinuke **activado** · Perfil: `{cfg.get('profile', 'default')}` · Castigo: `{cfg.get('punishment', 'strip')}`.{snap_line}{warn_bot}",
                title="Antinuke Activado",
            ),
        )

    @antinuke_group.command(name="desactivar", description="Desactiva el motor antinuke en este servidor (solo dueño)")
    async def antinuke_desactivar(interaction: discord.Interaction) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        await rt.antinuke.disable(guild.id)
        await _reply(interaction, embed=warn_embed("Antinuke **desactivado** en este servidor.", title="Antinuke Desactivado"))

    @antinuke_group.command(name="perfil", description="Aplica un perfil predefinido de límites antinuke (solo dueño)")
    @app_commands.choices(perfil=_PROFILE_CHOICES)
    @app_commands.describe(perfil="Perfil de sensibilidad del antinuke")
    async def antinuke_perfil(interaction: discord.Interaction, perfil: str) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        try:
            cfg = await rt.antinuke.apply_profile(guild.id, _choice_val(perfil))
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Perfil Antinuke actualizado a `{cfg.get('profile')}`.", title="Perfil Antinuke"),
        )

    @antinuke_group.command(name="castigo", description="Configura el castigo global del antinuke (solo dueño)")
    @app_commands.choices(castigo=_ANTINUKE_PUNISHMENT_CHOICES)
    @app_commands.describe(castigo="Sanción aplicada al superar límites")
    async def antinuke_castigo(interaction: discord.Interaction, castigo: str) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        try:
            cfg = await rt.antinuke.set_punishment(guild.id, _choice_val(castigo))
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Castigo global de Antinuke fijado en `{cfg.get('punishment')}`.", title="Castigo Antinuke"),
        )

    @antinuke_group.command(name="castigo_accion", description="Configura un castigo específico para una acción (solo dueño)")
    @app_commands.choices(accion=_ANTINUKE_ACTION_CHOICES, castigo=_ANTINUKE_ACTION_PUNISHMENT_CHOICES)
    @app_commands.describe(accion="Acción vigilada por antinuke", castigo="Castigo personalizado o global")
    async def antinuke_castigo_accion(
        interaction: discord.Interaction,
        accion: str,
        castigo: str,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        act = _choice_val(accion)
        pun = _choice_val(castigo)
        try:
            await rt.antinuke.set_action_punishment(guild.id, act, None if pun == "default" else pun)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        label = "castigo global" if pun == "default" else f"`{pun}`"
        await _reply(
            interaction,
            embed=ok_embed(f"Acción `{act}` ahora usa {label}.", title="Castigo por Acción"),
        )

    @antinuke_group.command(name="limite", description="Ajusta el límite permitido para una acción destructiva (solo dueño)")
    @app_commands.choices(accion=_ANTINUKE_ACTION_CHOICES)
    @app_commands.describe(accion="Acción vigilada", limite="Cantidad máxima permitida en ventana de 15s")
    async def antinuke_limite(
        interaction: discord.Interaction,
        accion: str,
        limite: app_commands.Range[int, 1, 50],
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        act = _choice_val(accion)
        try:
            await rt.antinuke.set_limit(guild.id, act, int(limite))
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Límite de `{act}` actualizado a **{limite}**.", title="Límite Antinuke"),
        )

    @antinuke_group.command(name="botkick", description="Activa o desactiva la expulsión automática de bots no autorizados (solo dueño)")
    @app_commands.describe(activo="Estado de botkick (omitir para alternar)")
    async def antinuke_botkick(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        _, new_val = await rt.antinuke.toggle_flag(guild.id, "botkick", activo)
        await _reply(
            interaction,
            embed=ok_embed(f"Expulsión automática de bots (botkick): **{_bool_label(new_val)}**.", title="Antinuke Botkick"),
        )

    @antinuke_group.command(
        name="bots_no_verificados",
        description="Expulsa bots no verificados sin banear al invitador (solo dueño)",
    )
    @app_commands.describe(activo="Activar o desactivar el bloqueo de bots no verificados (omitir para alternar)")
    async def antinuke_bots_no_verificados(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        _, new_val = await rt.antinuke.toggle_flag(guild.id, "block_unverified_bots", activo)
        await _reply(
            interaction,
            embed=ok_embed(
                f"Bloqueo de bots sospechosos no verificados: **{_bool_label(new_val)}**.",
                title="Bots No Verificados",
            ),
        )

    @antinuke_group.command(
        name="blacklist",
        description="Gestiona y consulta la Blacklist Global de bots y apps maliciosas",
    )
    @app_commands.choices(accion=_GLOBAL_BLACKLIST_ACTION_CHOICES)
    @app_commands.describe(
        accion="Ver estado/lista, activar/desactivar en el servidor o gestionar IDs globales",
        bot_id="ID numérica del bot o aplicación (solo agregar/quitar)",
        nombre="Nombre descriptivo del bot/app (solo agregar)",
        motivo="Motivo del bloqueo global (solo agregar)",
    )
    async def antinuke_blacklist(
        interaction: discord.Interaction,
        accion: str = "estado",
        bot_id: Optional[str] = None,
        nombre: Optional[str] = None,
        motivo: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        act = _choice_val(accion)
        if act in ("activar", "desactivar"):
            if not _is_guild_owner(guild, interaction.user):
                await _reply(
                    interaction,
                    embed=err_embed(
                        "Solo el dueño del servidor puede activar o desactivar la Blacklist Global.",
                        title="Solo propietario",
                    ),
                    ephemeral=True,
                )
                return
            new_state = act == "activar"
            await rt.antinuke.toggle_flag(guild.id, "global_blacklist", new_state)
            await _reply(
                interaction,
                embed=ok_embed(
                    f"Blacklist Global en este servidor: **{_bool_label(new_state)}**.",
                    title="Blacklist Global",
                ),
            )
            return

        if act in ("agregar", "quitar"):
            if not _is_bot_operator(client, interaction.user):
                await _reply(
                    interaction,
                    embed=err_embed(
                        "Solo los operadores de Null pueden modificar la Blacklist Global.",
                        title="Acceso restringido",
                    ),
                    ephemeral=True,
                )
                return
            raw_id = re.sub(r"[^0-9]", "", str(bot_id or ""))
            if not raw_id:
                await _reply(
                    interaction,
                    embed=err_embed("Debes indicar una `bot_id` numérica válida."),
                    ephemeral=True,
                )
                return
            tid = int(raw_id)
            if act == "agregar":
                doc = await rt.db.add_global_blacklist(
                    tid,
                    name=nombre or f"App {tid}",
                    reason=motivo or "Bot/app maliciosa reportada",
                    added_by=interaction.user.id,
                    auto_detected=False,
                    source_guild_id=guild.id,
                    source_guild_name=str(getattr(guild, "name", guild.id)),
                )
                await rt.antinuke.send_global_security_log(
                    ok_embed(
                        f"**{doc.get('name')}** (`{tid}`) añadido manualmente a la Blacklist Global por {interaction.user} (`{interaction.user.id}`).\n"
                        f"Motivo: {doc.get('reason')}",
                        title="Blacklist Global — Alta manual",
                    )
                )
                await _reply(
                    interaction,
                    embed=ok_embed(
                        f"**{doc.get('name')}** (`{tid}`) agregado a la Blacklist Global.",
                        title="Blacklist Global Actualizada",
                    ),
                )
            else:
                removed = await rt.db.remove_global_blacklist(tid, mark_exempt=True)
                if removed:
                    await rt.antinuke.send_global_security_log(
                        warn_embed(
                            f"ID `{tid}` retirada de la Blacklist Global (y exenta de auto-blacklist) por {interaction.user} (`{interaction.user.id}`).",
                            title="Blacklist Global — Baja manual",
                        )
                    )
                msg = (
                    f"ID `{tid}` eliminada de la Blacklist Global (no volverá a añadirse automáticamente)."
                    if removed
                    else f"La ID `{tid}` no estaba en la Blacklist Global."
                )
                await _reply(interaction, embed=ok_embed(msg, title="Blacklist Global"))
            return

        cfg = await rt.antinuke.get_config(guild.id)
        entries = await rt.db.list_global_blacklist()
        auto_count = sum(1 for item in entries if item.get("auto_detected"))
        is_op = _is_bot_operator(client, interaction.user)
        fields: list[tuple[str, str, bool]] = []
        if is_op:
            lines = []
            for item in entries[:25]:
                kind = str(item.get("kind") or "bot")
                tag = "AUTO" if item.get("auto_detected") else "MANUAL"
                owner_str = f" · {item['owner']}" if item.get("owner") and not item.get("auto_detected") else ""
                lines.append(
                    f"- **{item.get('name', 'Desconocido')}** (`{item.get('target_id')}`) `[{tag}]` [{kind}{owner_str}]\n"
                    f"  _{item.get('reason', 'Bot/app maliciosa')}_"
                )
            fields.append(("Entradas activas (solo staff Null)", "\n".join(lines) if lines else "Ninguna", False))
        await _reply(
            interaction,
            embed=sec_embed(
                title="Blacklist Global de Null",
                description=(
                    f"Estado en este servidor: **{_bool_label(cfg.get('global_blacklist', True))}**\n"
                    f"Amenazas registradas: **{len(entries)}** (`{auto_count}` auto-detectadas)\n"
                    "La lista interna es privada para evitar evasiones; se aplica automáticamente mientras Antinuke esté activo."
                ),
                fields=fields,
            ),
            ephemeral=is_op,
        )

    @antinuke_group.command(name="revertir", description="Activa o desactiva la reversión automática de cambios (solo dueño)")
    @app_commands.describe(activo="Estado de reversión automática (omitir para alternar)")
    async def antinuke_revertir(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        _, new_val = await rt.antinuke.toggle_flag(guild.id, "revert", activo)
        await _reply(
            interaction,
            embed=ok_embed(f"Reversión automática de acciones: **{_bool_label(new_val)}**.", title="Antinuke Revertir"),
        )

    @antinuke_group.command(name="ataque", description="Controla el modo ataque de emergencia del antinuke (solo dueño)")
    @app_commands.choices(accion=_MODE_TOGGLE_CHOICES)
    @app_commands.describe(accion="Activar, desactivar o consultar", duracion="Duración en segundos al activar")
    async def antinuke_ataque(
        interaction: discord.Interaction,
        accion: str,
        duracion: Optional[app_commands.Range[int, 30, 3600]] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "activar":
            rt.antinuke.activate_attack_mode(
                guild.id,
                duration=float(duracion) if duracion is not None else None,
                reason=f"Activado manualmente por {interaction.user}",
            )
            _, rem = rt.antinuke.get_attack_mode_state(guild.id)
            await _reply(
                interaction,
                embed=warn_embed(f"Modo ataque **activado** durante **{rem}s**.", title="Modo Ataque"),
            )
        elif act == "desactivar":
            cleared = rt.antinuke.clear_attack_mode(guild.id)
            msg = "Modo ataque **desactivado**." if cleared else "El modo ataque no estaba activo."
            await _reply(interaction, embed=ok_embed(msg, title="Modo Ataque"))
        else:
            active, rem = rt.antinuke.get_attack_mode_state(guild.id)
            msg = f"Modo ataque **activo** ({rem}s restantes)." if active else "Modo ataque **inactivo**."
            await _reply(interaction, embed=sec_embed(title="Modo Ataque", description=msg))

    @antinuke_group.command(name="mantenimiento", description="Pausa temporalmente el antinuke para cambios legítimos (solo dueño)")
    @app_commands.choices(accion=_MODE_TOGGLE_CHOICES)
    @app_commands.describe(accion="Activar, desactivar o consultar", minutos="Duración del mantenimiento en minutos")
    async def antinuke_mantenimiento(
        interaction: discord.Interaction,
        accion: str,
        minutos: Optional[app_commands.Range[int, 1, 180]] = 15,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "activar":
            ttl = rt.antinuke.begin_maintenance(guild.id, ttl_seconds=int(minutos or 15) * 60)
            await _reply(
                interaction,
                embed=warn_embed(f"Modo mantenimiento **activado** por **{ttl}s**.", title="Mantenimiento Antinuke"),
            )
        elif act == "desactivar":
            rt.antinuke.end_maintenance(guild.id)
            await _reply(
                interaction,
                embed=ok_embed("Modo mantenimiento **finalizado**.", title="Mantenimiento Antinuke"),
            )
        else:
            active = rt.antinuke.is_maintenance_mode(guild.id)
            rem = rt.antinuke.get_maintenance_remaining_seconds(guild.id)
            msg = f"Mantenimiento **activo** ({rem}s restantes)." if active else "Mantenimiento **inactivo**."
            await _reply(interaction, embed=sec_embed(title="Mantenimiento Antinuke", description=msg))

    @antinuke_group.command(name="everyone_bypass", description="Gestiona excepciones para menciones @everyone y @here (solo dueño)")
    @app_commands.choices(accion=_EVERYONE_BYPASS_CHOICES)
    @app_commands.describe(
        accion="Operación a realizar",
        usuario="Usuario para agregar o quitar del bypass",
        rol="Rol para agregar o quitar del bypass",
        permitir_en_ataque="Permitir el bypass incluso durante modo ataque",
    )
    async def antinuke_everyone_bypass(
        interaction: discord.Interaction,
        accion: str,
        usuario: Optional[discord.Member] = None,
        rol: Optional[discord.Role] = None,
        permitir_en_ataque: Optional[bool] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "estado":
            cfg = await rt.antinuke.get_config(guild.id)
            eb = cfg.get("everyone_bypass") if isinstance(cfg.get("everyone_bypass"), dict) else {}
            users = eb.get("users") if "users" in eb else (cfg.get("everyone_bypass_users") or [])
            roles = eb.get("roles") if "roles" in eb else (cfg.get("everyone_bypass_roles") or [])
            in_atk = bool(
                eb.get("bypass_in_attack")
                if "bypass_in_attack" in eb
                else cfg.get("everyone_bypass_in_attack", False)
            )
            await _reply(
                interaction,
                embed=sec_embed(
                    title="Bypass de @everyone / @here",
                    fields=[
                        ("Usuarios", ", ".join(f"<@{u}>" for u in users) or "Ninguno", False),
                        ("Roles", ", ".join(f"<@&{r}>" for r in roles) or "Ninguno", False),
                        ("Válido en ataque", "Sí" if in_atk else "No", False),
                    ],
                ),
            )
            return

        if act in ("agregar_usuario", "quitar_usuario") and usuario is None:
            await _reply(interaction, embed=err_embed("Debes indicar un usuario."), ephemeral=True)
            return
        if act in ("agregar_rol", "quitar_rol") and rol is None:
            await _reply(interaction, embed=err_embed("Debes indicar un rol."), ephemeral=True)
            return
        if act == "en_ataque" and permitir_en_ataque is None:
            await _reply(interaction, embed=err_embed("Debes indicar `permitir_en_ataque` (`True` o `False`)."), ephemeral=True)
            return

        kwargs: dict[str, Any] = {}
        if act == "agregar_usuario":
            kwargs["add_user"] = usuario.id
        elif act == "quitar_usuario":
            kwargs["remove_user"] = usuario.id
        elif act == "agregar_rol":
            kwargs["add_role"] = rol.id
        elif act == "quitar_rol":
            kwargs["remove_role"] = rol.id
        elif act == "en_ataque":
            kwargs["bypass_in_attack"] = permitir_en_ataque

        await rt.antinuke.configure_everyone_bypass(guild.id, **kwargs)
        await _reply(interaction, embed=ok_embed("Configuración de bypass `@everyone/@here` actualizada.", title="Everyone Bypass"))

    @antinuke_group.command(name="logs", description="Configura o desactiva el canal de logs del antinuke")
    @app_commands.describe(canal="Canal de logs del antinuke (vacío para quitar)")
    async def antinuke_logs(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antinuke.set_logs_channel(guild.id, canal.id if canal else None)
        msg = f"Logs de Antinuke configurados en {canal.mention}." if canal else "Logs de Antinuke desactivados."
        await _reply(interaction, embed=ok_embed(msg, title="Logs Antinuke"))

    @antinuke_group.command(name="alertrole", description="Define o quita el rol de alertas del antinuke")
    @app_commands.describe(rol="Rol a notificar en incidentes (vacío para quitar)")
    async def antinuke_alertrole(
        interaction: discord.Interaction,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antinuke.set_alert_role(guild.id, rol.id if rol else None)
        msg = f"Rol de alerta configurado en {rol.mention}." if rol else "Rol de alerta eliminado."
        await _reply(interaction, embed=ok_embed(msg, title="Rol de Alerta"))

    @antinuke_group.command(name="roles", description="Configura o consulta los roles de cuarentena y alerta")
    @app_commands.describe(cuarentena="Rol de cuarentena para castigos", alerta="Rol de alertas antinuke")
    async def antinuke_roles(
        interaction: discord.Interaction,
        cuarentena: Optional[discord.Role] = None,
        alerta: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        changes: list[str] = []
        if cuarentena is not None:
            err = _check_role_hierarchy(guild, interaction.user, cuarentena)
            if err:
                await _reply(interaction, embed=err_embed(err), ephemeral=True)
                return
            await rt.antinuke.set_quarantine_role(guild.id, cuarentena.id)
            await rt.antiraid.set_quarantine_role(guild.id, cuarentena.id)
            changes.append(f"Cuarentena: {cuarentena.mention}")
        if alerta is not None:
            await rt.antinuke.set_alert_role(guild.id, alerta.id)
            changes.append(f"Alerta: {alerta.mention}")

        if changes:
            await _reply(interaction, embed=ok_embed("\n".join(changes), title="Roles Antinuke"))
            return

        cfg = await rt.antinuke.get_config(guild.id)
        q_id = cfg.get("quarantine_role_id")
        a_id = cfg.get("alert_role_id")
        await _reply(
            interaction,
            embed=sec_embed(
                title="Roles Antinuke",
                fields=[
                    ("Rol de cuarentena", f"<@&{q_id}>" if q_id else "No configurado", True),
                    ("Rol de alerta", f"<@&{a_id}>" if a_id else "No configurado", True),
                ],
            ),
        )

    @antinuke_group.command(name="panel", description="Abre el panel interactivo de configuración del antinuke (solo dueño)")
    async def antinuke_panel(interaction: discord.Interaction) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        view = AntinukeSettingsView(rt.antinuke, guild, interaction.user.id, skeleton=rt.skeleton)
        embed = await view.build_embed()
        await _reply(interaction, embed=embed, view=view)

    # ==========================================================================
    # 3. /antiraid
    # ==========================================================================
    antiraid_group = app_commands.Group(
        name="antiraid",
        description="Protección antiraid contra ingresos masivos y cuentas nuevas",
        guild_only=True,
    )

    @antiraid_group.command(name="estado", description="Muestra la configuración y estado actual del antiraid")
    async def antiraid_estado(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.antiraid.status_embed(guild)
        await _reply(interaction, embed=embed)

    @antiraid_group.command(name="activar", description="Activa el sistema antiraid en este servidor")
    async def antiraid_activar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antiraid.enable(guild.id)
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "antiraid", module_label="Antiraid")
        await _reply(
            interaction,
            embed=ok_embed(f"Protección Antiraid **activada**.{warn_bot}", title="Antiraid Activado"),
        )

    @antiraid_group.command(name="desactivar", description="Desactiva el sistema antiraid en este servidor")
    async def antiraid_desactivar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antiraid.disable(guild.id)
        await _reply(interaction, embed=warn_embed("Protección Antiraid **desactivada**.", title="Antiraid Desactivado"))

    @antiraid_group.command(name="castigo", description="Define la sanción antiraid ante cuentas sospechosas")
    @app_commands.choices(castigo=_ANTIRAID_PUNISHMENT_CHOICES)
    @app_commands.describe(castigo="Sanción a aplicar", minutos_timeout="Duración en minutos si el castigo es timeout")
    async def antiraid_castigo(
        interaction: discord.Interaction,
        castigo: str,
        minutos_timeout: Optional[app_commands.Range[int, 1, 40320]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        try:
            cfg = await rt.antiraid.set_punishment(
                guild.id,
                _choice_val(castigo),
                timeout_minutes=int(minutos_timeout) if minutos_timeout is not None else None,
            )
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(
                f"Castigo Antiraid fijado en `{cfg.get('punishment')}` (timeout: `{cfg.get('timeout_minutes')}m`).",
                title="Castigo Antiraid",
            ),
        )

    @antiraid_group.command(name="massjoin", description="Configura la detección de ingresos masivos")
    @app_commands.describe(
        activo="Activar o desactivar massjoin",
        limite="Cantidad de ingresos para activar modo raid",
        segundos="Ventana de tiempo en segundos",
        duracion="Duración del modo raid en segundos",
    )
    async def antiraid_massjoin(
        interaction: discord.Interaction,
        activo: bool,
        limite: Optional[app_commands.Range[int, 2, 100]] = None,
        segundos: Optional[app_commands.Range[int, 1, 300]] = None,
        duracion: Optional[app_commands.Range[int, 10, 3600]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        cfg = await rt.antiraid.configure_massjoin(
            guild.id,
            activo,
            threshold=int(limite) if limite is not None else None,
            timeframe=int(segundos) if segundos is not None else None,
            raid_duration=float(duracion) if duracion is not None else None,
        )
        await _reply(
            interaction,
            embed=ok_embed(
                f"Massjoin: **{_bool_label(cfg.get('massjoin_enabled'))}** · "
                f"Umbral: **{cfg.get('massjoin_threshold')}** en **{cfg.get('massjoin_timeframe')}s** · "
                f"Duración raid: **{cfg.get('raid_duration')}s**.",
                title="Antiraid Massjoin",
            ),
        )

    @antiraid_group.command(name="edad_cuenta", description="Configura el filtro de antigüedad mínima de cuentas")
    @app_commands.describe(activo="Activar o desactivar filtro de antigüedad", dias_minimos="Días mínimos de antigüedad")
    async def antiraid_edad_cuenta(
        interaction: discord.Interaction,
        activo: bool,
        dias_minimos: Optional[app_commands.Range[int, 0, 3650]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        cfg = await rt.antiraid.configure_account_age(
            guild.id,
            activo,
            min_age_days=int(dias_minimos) if dias_minimos is not None else None,
        )
        await _reply(
            interaction,
            embed=ok_embed(
                f"Filtro de edad de cuenta: **{_bool_label(cfg.get('account_age_enabled'))}** · "
                f"Mínimo: **{cfg.get('min_age_days')} días**.",
                title="Antiraid Edad de Cuenta",
            ),
        )

    @antiraid_group.command(name="sin_avatar", description="Activa o desactiva la protección contra cuentas sin avatar")
    @app_commands.describe(activo="Sancionar cuentas que ingresan sin avatar personalizado")
    async def antiraid_sin_avatar(interaction: discord.Interaction, activo: bool) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        cfg = await rt.antiraid.configure_no_avatar(guild.id, activo)
        await _reply(
            interaction,
            embed=ok_embed(
                f"Protección contra cuentas sin avatar: **{_bool_label(cfg.get('no_avatar_enabled'))}**.",
                title="Antiraid Sin Avatar",
            ),
        )

    @antiraid_group.command(name="logs", description="Define o quita el canal de logs del antiraid")
    @app_commands.describe(canal="Canal de logs antiraid (vacío para desactivar)")
    async def antiraid_logs(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.antiraid.set_logs_channel(guild.id, canal.id if canal else None)
        msg = f"Logs de Antiraid configurados en {canal.mention}." if canal else "Logs de Antiraid desactivados."
        await _reply(interaction, embed=ok_embed(msg, title="Logs Antiraid"))

    @antiraid_group.command(name="panel", description="Abre el panel interactivo de configuración del antiraid")
    async def antiraid_panel(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        view = AntiraidSettingsView(rt.antiraid, guild, interaction.user.id)
        embed = await view.build_embed()
        await _reply(interaction, embed=embed, view=view)

    # ==========================================================================
    # 4. /whitelist
    # ==========================================================================
    whitelist_group = app_commands.Group(
        name="whitelist",
        description="Gestión de lista blanca virtual, roles exentos y confianza",
        guild_only=True,
    )

    @whitelist_group.command(name="listar", description="Lista usuarios, roles exentos y trusted en la whitelist")
    async def whitelist_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        summary = await rt.whitelist.get_guild_summary(guild.id)
        users_map = summary.get("users") or {}
        roles_list = summary.get("roles") or []
        trusted_list = summary.get("trusted") or []

        user_lines = [
            f"<@{uid}>: `{'`, `'.join(perms[:8])}`" + (f" (+{len(perms) - 8})" if len(perms) > 8 else "")
            for uid, perms in list(users_map.items())[:20]
        ]
        embed = sec_embed(
            title=f"Whitelist — {getattr(guild, 'name', 'Servidor')}",
            fields=[
                ("Usuarios", "\n".join(user_lines) if user_lines else "Ninguno", False),
                ("Roles exentos", ", ".join(f"<@&{rid}>" for rid in roles_list[:20]) or "Ninguno", False),
                ("Trusted", ", ".join(f"<@{uid}>" for uid in trusted_list[:20]) or "Ninguno", False),
            ],
        )
        await _reply(interaction, embed=embed)

    @whitelist_group.command(name="otorgar", description="Otorga permisos virtuales de lista blanca (solo dueño)")
    @app_commands.describe(usuario="Miembro a autorizar", permisos="Permisos o preset separados por coma (ej. all, mod, ban)")
    async def whitelist_otorgar(
        interaction: discord.Interaction,
        usuario: discord.Member,
        permisos: str = "all",
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        granted = await rt.whitelist.grant(guild.id, usuario.id, permisos, granted_by=interaction.user.id)
        if not granted:
            await _reply(interaction, embed=err_embed("No se especificaron permisos válidos."), ephemeral=True)
            return
        preview = ", ".join(f"`{p}`" for p in granted[:10])
        if len(granted) > 10:
            preview += f" (+{len(granted) - 10})"
        await _reply(
            interaction,
            embed=ok_embed(f"Permisos otorgados a {usuario.mention}: {preview}.", title="Whitelist Actualizada"),
        )

    @whitelist_group.command(name="revocar", description="Revoca permisos de whitelist de un usuario (solo dueño)")
    @app_commands.describe(usuario="Miembro a revocar", permisos="Permisos a quitar (vacío para revocar todos)")
    async def whitelist_revocar(
        interaction: discord.Interaction,
        usuario: discord.Member,
        permisos: Optional[str] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        remaining = await rt.whitelist.revoke(guild.id, usuario.id, permisos)
        if remaining:
            msg = f"Permisos actualizados para {usuario.mention}. Restantes: **{len(remaining)}**."
        else:
            msg = f"Se revocaron todos los permisos de whitelist de {usuario.mention}."
        await _reply(interaction, embed=ok_embed(msg, title="Whitelist Actualizada"))

    @whitelist_group.command(name="consultar", description="Consulta los permisos de whitelist de un usuario")
    @app_commands.describe(usuario="Miembro a consultar")
    async def whitelist_consultar(interaction: discord.Interaction, usuario: discord.Member) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        perms = sorted(await rt.whitelist.get_permissions(guild.id, usuario.id))
        trusted = await rt.whitelist.is_trusted(guild.id, usuario.id, owner_id=getattr(guild, "owner_id", None))
        is_wl = await rt.whitelist.is_whitelisted(guild.id, usuario, "all", guild=guild)
        embed = sec_embed(
            title=f"Whitelist de {getattr(usuario, 'display_name', usuario.id)}",
            fields=[
                ("Exento global", "Sí" if is_wl else "No", True),
                ("Trusted", "Sí" if trusted else "No", True),
                ("Permisos virtuales", ", ".join(f"`{p}`" for p in perms) if perms else "Ninguno", False),
            ],
        )
        await _reply(interaction, embed=embed)

    @whitelist_group.command(name="permisos", description="Muestra el catálogo de permisos y presets de whitelist")
    async def whitelist_permisos(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = sec_embed(
            title="Permisos de Whitelist",
            fields=[
                ("Permisos disponibles", ", ".join(f"`{p}`" for p in WHITELIST_PERMS), False),
                ("Presets", ", ".join(f"`{k}` ({len(v)})" for k, v in WHITELIST_PRESETS.items()), False),
            ],
        )
        await _reply(interaction, embed=embed)

    @whitelist_group.command(name="limpiar", description="Limpia toda la whitelist del servidor (solo dueño)")
    async def whitelist_limpiar(interaction: discord.Interaction) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        await rt.whitelist.clear(guild.id)
        await _reply(interaction, embed=warn_embed("Se ha limpiado toda la whitelist del servidor.", title="Whitelist Limpiada"))

    @whitelist_group.command(name="rol_agregar", description="Agrega un rol exento a la whitelist (solo dueño)")
    @app_commands.describe(rol="Rol a exentar del antinuke")
    async def whitelist_rol_agregar(interaction: discord.Interaction, rol: discord.Role) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        added = await rt.whitelist.add_role(guild.id, rol.id, added_by=interaction.user.id)
        msg = f"Rol {rol.mention} agregado a la whitelist." if added else f"El rol {rol.mention} ya estaba en la whitelist."
        await _reply(interaction, embed=ok_embed(msg, title="Whitelist Roles"))

    @whitelist_group.command(name="rol_quitar", description="Quita un rol exento de la whitelist (solo dueño)")
    @app_commands.describe(rol="Rol a retirar de la whitelist")
    async def whitelist_rol_quitar(interaction: discord.Interaction, rol: discord.Role) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        removed = await rt.whitelist.remove_role(guild.id, rol.id)
        msg = f"Rol {rol.mention} retirado de la whitelist." if removed else f"El rol {rol.mention} no estaba en la whitelist."
        await _reply(interaction, embed=ok_embed(msg, title="Whitelist Roles"))

    @whitelist_group.command(name="trusted_agregar", description="Añade un administrador de confianza (solo dueño)")
    @app_commands.describe(usuario="Usuario a marcar como trusted")
    async def whitelist_trusted_agregar(interaction: discord.Interaction, usuario: discord.Member) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        added = await rt.whitelist.add_trusted(guild.id, usuario.id, added_by=interaction.user.id)
        msg = f"{usuario.mention} agregado como usuario trusted." if added else f"{usuario.mention} ya era trusted."
        await _reply(interaction, embed=ok_embed(msg, title="Usuarios Trusted"))

    @whitelist_group.command(name="trusted_quitar", description="Quita un administrador de confianza (solo dueño)")
    @app_commands.describe(usuario="Usuario a retirar de trusted")
    async def whitelist_trusted_quitar(interaction: discord.Interaction, usuario: discord.Member) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        removed = await rt.whitelist.remove_trusted(guild.id, usuario.id)
        msg = f"{usuario.mention} retirado de usuarios trusted." if removed else f"{usuario.mention} no figuraba como trusted."
        await _reply(interaction, embed=ok_embed(msg, title="Usuarios Trusted"))

    @whitelist_group.command(name="trusted_listar", description="Lista los usuarios de confianza del servidor")
    async def whitelist_trusted_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        trusted = await rt.whitelist.list_trusted(guild.id)
        desc = "\n".join(f"- <@{uid}> (`{uid}`)" for uid in trusted) if trusted else "No hay usuarios trusted configurados."
        await _reply(interaction, embed=sec_embed(title="Usuarios Trusted", description=desc))

    # ==========================================================================
    # 5. /filtro
    # ==========================================================================
    filtro_group = app_commands.Group(
        name="filtro",
        description="Filtros de invitaciones, enlaces, palabras y antiscam",
        guild_only=True,
    )

    @filtro_group.command(name="estado", description="Muestra la configuración actual de los filtros de contenido")
    async def filtro_estado(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.filter.status_embed(guild.id, guild=guild)
        await _reply(interaction, embed=embed)

    @filtro_group.command(name="invitaciones", description="Activa o desactiva el bloqueo de invitaciones de Discord")
    @app_commands.describe(activo="Estado del filtro (omitir para alternar)")
    async def filtro_invitaciones(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        new_val = await rt.filter.toggle(guild.id, "anti_invites", activo)
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Filtros") if new_val else ""
        await _reply(
            interaction,
            embed=ok_embed(
                f"Filtro anti-invitaciones: **{_bool_label(new_val)}**.{warn_bot}",
                title="Filtro de Invitaciones",
            ),
        )

    @filtro_group.command(name="enlaces", description="Activa o desactiva el bloqueo de enlaces externos")
    @app_commands.describe(activo="Estado del filtro (omitir para alternar)")
    async def filtro_enlaces(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        new_val = await rt.filter.toggle(guild.id, "anti_links", activo)
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Filtros") if new_val else ""
        await _reply(
            interaction,
            embed=ok_embed(
                f"Filtro anti-enlaces: **{_bool_label(new_val)}**.{warn_bot}",
                title="Filtro de Enlaces",
            ),
        )

    @filtro_group.command(name="onion", description="Activa o desactiva el bloqueo de enlaces .onion (Tor)")
    @app_commands.describe(activo="Estado del filtro .onion (omitir para alternar)")
    async def filtro_onion(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        new_val = await rt.filter.toggle(guild.id, "anti_onion", activo)
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Filtros") if new_val else ""
        await _reply(
            interaction,
            embed=ok_embed(
                f"Filtro anti-onion: **{_bool_label(new_val)}**.{warn_bot}",
                title="Filtro .onion",
            ),
        )

    @filtro_group.command(name="dominios", description="Administra los dominios permitidos cuando anti-enlaces está activo")
    @app_commands.choices(accion=_CRUD_LIST_CHOICES)
    @app_commands.describe(accion="Agregar, quitar o listar dominios", dominio="Dominio (ej. github.com)")
    async def filtro_dominios(
        interaction: discord.Interaction,
        accion: str,
        dominio: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "listar":
            cfg = await rt.filter.get_config(guild.id)
            doms = cfg.get("allowed_domains") or []
            desc = ", ".join(f"`{d}`" for d in doms) if doms else "No hay dominios permitidos registrados."
            await _reply(interaction, embed=sec_embed(title="Dominios Permitidos", description=desc))
            return
        if not dominio:
            await _reply(interaction, embed=err_embed("Debes indicar un dominio."), ephemeral=True)
            return
        if act == "agregar":
            added = await rt.filter.add_domain(guild.id, dominio)
            msg = f"Dominio `{dominio}` agregado." if added else f"El dominio `{dominio}` ya estaba permitido o es inválido."
            await _reply(interaction, embed=ok_embed(msg, title="Dominios Permitidos"))
        else:
            removed = await rt.filter.remove_domain(guild.id, dominio)
            msg = f"Dominio `{dominio}` eliminado." if removed else f"El dominio `{dominio}` no estaba en la lista."
            await _reply(interaction, embed=ok_embed(msg, title="Dominios Permitidos"))

    @filtro_group.command(name="palabras", description="Administra la lista de palabras bloqueadas")
    @app_commands.choices(accion=_CRUD_LIST_CHOICES)
    @app_commands.describe(accion="Agregar, quitar o listar palabras", palabra="Palabra o frase a filtrar")
    async def filtro_palabras(
        interaction: discord.Interaction,
        accion: str,
        palabra: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "listar":
            cfg = await rt.filter.get_config(guild.id)
            words = cfg.get("banned_words") or []
            desc = ", ".join(f"`{w}`" for w in words[:40]) if words else "No hay palabras bloqueadas."
            await _reply(interaction, embed=sec_embed(title="Palabras Bloqueadas", description=desc))
            return
        if not palabra:
            await _reply(interaction, embed=err_embed("Debes indicar una palabra."), ephemeral=True)
            return
        if act == "agregar":
            added = await rt.filter.add_word(guild.id, palabra)
            msg = f"Palabra `{palabra}` agregada al filtro." if added else f"La palabra `{palabra}` ya estaba filtrada."
            await _reply(interaction, embed=ok_embed(msg, title="Palabras Bloqueadas"))
        else:
            removed = await rt.filter.remove_word(guild.id, palabra)
            msg = f"Palabra `{palabra}` eliminada del filtro." if removed else f"La palabra `{palabra}` no estaba en la lista."
            await _reply(interaction, embed=ok_embed(msg, title="Palabras Bloqueadas"))

    @filtro_group.command(name="solo_imagenes", description="Activa o desactiva el modo solo imágenes en un canal")
    @app_commands.describe(canal="Canal a configurar (por defecto el actual)", activo="Activar o desactivar")
    async def filtro_solo_imagenes(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        target = canal or getattr(interaction, "channel", None)
        if target is None or getattr(target, "id", None) is None:
            await _reply(interaction, embed=err_embed("Debes indicar un canal válido."), ephemeral=True)
            return
        new_val = await rt.filter.toggle_image_only(guild.id, int(target.id), activo)
        mention = getattr(target, "mention", f"<#{target.id}>")
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Solo Imágenes") if new_val else ""
        await _reply(
            interaction,
            embed=ok_embed(
                f"Modo solo imágenes en {mention}: **{_bool_label(new_val)}**.{warn_bot}",
                title="Solo Imágenes",
            ),
        )

    @filtro_group.command(name="flood", description="Configura el filtro anti-flood / anti-spam de mensajes rápidos")
    @app_commands.describe(
        activo="Activar o desactivar anti-flood (omitir para alternar)",
        mensajes="Cantidad máxima de mensajes permitidos en la ventana (2-30)",
        segundos="Ventana de tiempo en segundos (2-60)",
        timeout_segundos="Duración del aislamiento automático en segundos (0 para solo borrar)",
    )
    async def filtro_flood(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
        mensajes: Optional[app_commands.Range[int, 2, 30]] = None,
        segundos: Optional[app_commands.Range[int, 2, 60]] = None,
        timeout_segundos: Optional[app_commands.Range[int, 0, 86400]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        if activo is None and mensajes is None and segundos is None and timeout_segundos is None:
            state = await rt.filter.toggle(guild.id, "anti_flood", None)
            warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Anti-Flood") if state else ""
            await _reply(
                interaction,
                embed=ok_embed(f"Filtro anti-flood: **{_bool_label(state)}**.{warn_bot}", title="Anti-Flood"),
            )
            return
        try:
            cfg = await rt.filter.set_flood_options(
                guild.id,
                enabled=activo,
                max_messages=int(mensajes) if mensajes is not None else None,
                window_seconds=int(segundos) if segundos is not None else None,
                timeout_seconds=int(timeout_segundos) if timeout_segundos is not None else None,
            )
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        warn_bot = (
            perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Anti-Flood")
            if cfg.get("anti_flood")
            else ""
        )
        await _reply(
            interaction,
            embed=ok_embed(
                f"Anti-Flood: **{_bool_label(cfg.get('anti_flood'))}** · "
                f"Límite: **{cfg.get('flood_max_messages')} msg / {cfg.get('flood_window_seconds')}s** · "
                f"Timeout: `{cfg.get('flood_timeout_seconds')}s`.{warn_bot}",
                title="Filtro Anti-Flood",
            ),
        )

    @filtro_group.command(name="menciones", description="Configura el bloqueo de menciones masivas de usuarios o roles")
    @app_commands.describe(
        activo="Activar o desactivar el bloqueo de menciones masivas (omitir para alternar)",
        max_menciones="Número mínimo de menciones para bloquear un mensaje (2-50)",
        timeout_segundos="Duración del aislamiento automático en segundos (0 para solo borrar)",
    )
    async def filtro_menciones(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
        max_menciones: Optional[app_commands.Range[int, 2, 50]] = None,
        timeout_segundos: Optional[app_commands.Range[int, 0, 86400]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        if activo is None and max_menciones is None and timeout_segundos is None:
            state = await rt.filter.toggle(guild.id, "anti_mass_mentions", None)
            warn_bot = (
                perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Menciones Masivas")
                if state
                else ""
            )
            await _reply(
                interaction,
                embed=ok_embed(
                    f"Filtro de menciones masivas: **{_bool_label(state)}**.{warn_bot}",
                    title="Menciones Masivas",
                ),
            )
            return
        try:
            cfg = await rt.filter.set_mass_mentions_options(
                guild.id,
                enabled=activo,
                max_mentions=int(max_menciones) if max_menciones is not None else None,
                timeout_seconds=int(timeout_segundos) if timeout_segundos is not None else None,
            )
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        warn_bot = (
            perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Menciones Masivas")
            if cfg.get("anti_mass_mentions")
            else ""
        )
        await _reply(
            interaction,
            embed=ok_embed(
                f"Menciones masivas: **{_bool_label(cfg.get('anti_mass_mentions'))}** · "
                f"Umbral: **{cfg.get('max_mentions')} menciones** · "
                f"Timeout: `{cfg.get('mass_mentions_timeout_seconds')}s`.{warn_bot}",
                title="Filtro Menciones Masivas",
            ),
        )

    @filtro_group.command(name="antiscam", description="Configura el filtro antiscam y antiphishing con IA")
    @app_commands.choices(accion=_SCAM_ACTION_CHOICES)
    @app_commands.describe(
        activo="Activar o desactivar antiscam",
        accion="Acción al detectar estafa",
        umbral="Confianza mínima entre 0.1 y 1.0",
    )
    async def filtro_antiscam(
        interaction: discord.Interaction,
        activo: Optional[bool] = None,
        accion: Optional[str] = None,
        umbral: Optional[app_commands.Range[float, 0.5, 0.99]] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        if activo is None and accion is None and umbral is None:
            state = await rt.filter.toggle(guild.id, "anti_scam", None)
            warn_bot = perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Antiscam") if state else ""
            await _reply(
                interaction,
                embed=ok_embed(f"Filtro antiscam: **{_bool_label(state)}**.{warn_bot}", title="Antiscam"),
            )
            return
        if accion is not None or umbral is not None:
            try:
                await rt.filter.set_anti_scam_options(
                    guild.id,
                    threshold=float(umbral) if umbral is not None else None,
                    action=_choice_val(accion) if accion is not None else None,
                )
            except ValueError as exc:
                await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
                return
        if activo is not None:
            await rt.filter.toggle(guild.id, "anti_scam", activo)
        cfg = await rt.filter.get_config(guild.id)
        warn_bot = (
            perm_utils.bot_missing_perms_warning(guild, "filtro", module_label="Antiscam")
            if cfg.get("anti_scam")
            else ""
        )
        await _reply(
            interaction,
            embed=ok_embed(
                f"Antiscam: **{_bool_label(cfg.get('anti_scam'))}** · "
                f"Acción: `{cfg.get('anti_scam_action')}` · Umbral: `{cfg.get('anti_scam_threshold')}`.{warn_bot}",
                title="Filtro Antiscam",
            ),
        )

    @filtro_group.command(name="whitelist", description="Gestiona canales y roles exentos de los filtros")
    @app_commands.choices(accion=_CRUD_LIST_CHOICES)
    @app_commands.describe(accion="Agregar, quitar o listar", canal="Canal exento", rol="Rol exento")
    async def filtro_whitelist(
        interaction: discord.Interaction,
        accion: str,
        canal: Optional[discord.TextChannel] = None,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        act = _choice_val(accion)
        if act == "listar":
            cfg = await rt.filter.get_config(guild.id)
            chans = cfg.get("whitelist_channels") or []
            roles = cfg.get("whitelist_roles") or []
            await _reply(
                interaction,
                embed=sec_embed(
                    title="Whitelist de Filtros",
                    fields=[
                        ("Canales", ", ".join(f"<#{c}>" for c in chans) or "Ninguno", False),
                        ("Roles", ", ".join(f"<@&{r}>" for r in roles) or "Ninguno", False),
                    ],
                ),
            )
            return
        if canal is None and rol is None:
            await _reply(interaction, embed=err_embed("Indica al menos un canal o un rol."), ephemeral=True)
            return
        notes: list[str] = []
        if canal is not None:
            if act == "agregar":
                await rt.filter.add_whitelist(guild.id, "channel", canal.id)
                notes.append(f"Canal {canal.mention} agregado.")
            else:
                await rt.filter.remove_whitelist(guild.id, "channel", canal.id)
                notes.append(f"Canal {canal.mention} quitado.")
        if rol is not None:
            if act == "agregar":
                await rt.filter.add_whitelist(guild.id, "role", rol.id)
                notes.append(f"Rol {rol.mention} agregado.")
            else:
                await rt.filter.remove_whitelist(guild.id, "role", rol.id)
                notes.append(f"Rol {rol.mention} quitado.")
        await _reply(interaction, embed=ok_embed("\n".join(notes), title="Whitelist de Filtros"))

    @filtro_group.command(name="logs", description="Define o desactiva el canal de logs de filtros")
    @app_commands.describe(canal="Canal de logs de filtros (vacío para desactivar)")
    async def filtro_logs(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.filter.set_logs_channel(guild.id, canal.id if canal else None)
        msg = f"Logs de filtros configurados en {canal.mention}." if canal else "Logs de filtros desactivados."
        await _reply(interaction, embed=ok_embed(msg, title="Logs de Filtros"))

    # ==========================================================================
    # 6. /skeleton
    # ==========================================================================
    skeleton_group = app_commands.Group(
        name="skeleton",
        description="Snapshots estructurales y reconstrucción del servidor",
        guild_only=True,
    )

    @skeleton_group.command(name="estado", description="Muestra el detalle del snapshot activo o indicado")
    @app_commands.describe(nombre="Nombre del snapshot (opcional)")
    async def skeleton_estado(
        interaction: discord.Interaction,
        nombre: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        doc = await rt.skeleton.get_snapshot(guild.id, nombre)
        embed = rt.skeleton.status_embed(guild, doc)
        await _reply(interaction, embed=embed)

    @skeleton_group.command(name="guardar", description="Guarda un nuevo snapshot estructural del servidor")
    @app_commands.describe(nombre="Nombre opcional para el snapshot")
    async def skeleton_guardar(
        interaction: discord.Interaction,
        nombre: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        doc = await rt.skeleton.save_snapshot(guild, name=nombre, author_id=interaction.user.id)
        embed = rt.skeleton.status_embed(guild, doc)
        await _reply(interaction, embed=embed)

    @skeleton_group.command(name="actualizar", description="Actualiza el snapshot activo o indicado con el estado actual")
    @app_commands.describe(nombre="Nombre del snapshot a actualizar (opcional)")
    async def skeleton_actualizar(
        interaction: discord.Interaction,
        nombre: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        doc = await rt.skeleton.update_snapshot(guild, name=nombre, author_id=interaction.user.id)
        await _reply(
            interaction,
            embed=ok_embed(f"Snapshot `{doc.get('name')}` actualizado correctamente.", title="Skeleton Actualizado"),
        )

    @skeleton_group.command(name="listar", description="Lista todos los snapshots guardados en este servidor")
    async def skeleton_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        docs = await rt.skeleton.list_snapshots(guild.id)
        embed = rt.skeleton.list_embed(guild, docs)
        await _reply(interaction, embed=embed)

    @skeleton_group.command(name="usar", description="Marca un snapshot como activo para reconstrucciones")
    @app_commands.describe(nombre="Nombre del snapshot")
    async def skeleton_usar(interaction: discord.Interaction, nombre: str) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        doc = await rt.skeleton.set_active(guild.id, nombre)
        if doc is None:
            await _reply(interaction, embed=err_embed(f"No existe el snapshot `{nombre}`."), ephemeral=True)
            return
        await _reply(interaction, embed=ok_embed(f"Snapshot activo establecido en `{doc.get('name')}`.", title="Skeleton Activo"))

    @skeleton_group.command(name="eliminar", description="Elimina un snapshot guardado por nombre")
    @app_commands.describe(nombre="Nombre del snapshot a eliminar")
    async def skeleton_eliminar(interaction: discord.Interaction, nombre: str) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        deleted = await rt.skeleton.delete_snapshot(guild.id, nombre)
        if not deleted:
            await _reply(interaction, embed=err_embed(f"No se encontró el snapshot `{nombre}`."), ephemeral=True)
            return
        await _reply(interaction, embed=ok_embed(f"Snapshot `{nombre}` eliminado.", title="Skeleton Eliminado"))

    @skeleton_group.command(name="purgar", description="Elimina snapshots antiguos conservando los más recientes")
    @app_commands.describe(conservar="Cantidad de snapshots recientes a conservar")
    async def skeleton_purgar(
        interaction: discord.Interaction,
        conservar: app_commands.Range[int, 1, 25] = 3,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        removed = await rt.skeleton.purge_old(guild.id, keep=int(conservar))
        await _reply(
            interaction,
            embed=ok_embed(f"Se eliminaron **{removed}** snapshot(s) antiguos.", title="Skeleton Purgado"),
        )

    @skeleton_group.command(name="limpiar", description="Elimina todos los snapshots estructurales del servidor")
    async def skeleton_limpiar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        removed = await rt.skeleton.clear_all(guild.id)
        await _reply(
            interaction,
            embed=warn_embed(f"Se eliminaron **{removed}** snapshot(s) del servidor.", title="Skeleton Limpiado"),
        )

    @skeleton_group.command(name="reconstruir", description="Reconstruye roles y canales desde un snapshot guardado")
    @app_commands.choices(modo=_REBUILD_MODE_CHOICES)
    @app_commands.describe(modo="Estrategia de reconstrucción", nombre="Nombre del snapshot (opcional)")
    async def skeleton_reconstruir(
        interaction: discord.Interaction,
        modo: str = "missing",
        nombre: Optional[str] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "skeleton", "security_manage")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild,
            perm_utils.SECURITY_MODULE_BOT_PERMS["skeleton"],
            action_label="reconstruir el servidor",
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        await _defer(interaction, ephemeral=False)
        try:
            summary = await rt.skeleton.rebuild_guild(guild, name=nombre, mode=_choice_val(modo))
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        embed = rt.skeleton.rebuild_summary_embed(guild, summary)
        try:
            await _reply(interaction, embed=embed)
        except discord.HTTPException:
            # En modo `clean`, el canal desde donde se ejecutó el comando fue eliminado:
            # enviamos el resumen al primer canal reconstruido (o por DM al admin).
            sent = False
            for ch in list(getattr(guild, "text_channels", None) or []):
                send_fn = getattr(ch, "send", None)
                if callable(send_fn):
                    try:
                        await send_fn(
                            content=f"<@{interaction.user.id}>",
                            embed=embed,
                            allowed_mentions=NO_MENTIONS,
                        )
                        sent = True
                        break
                    except Exception:
                        continue
            if not sent:
                try:
                    await interaction.user.send(embed=embed, allowed_mentions=NO_MENTIONS)
                except Exception:
                    pass

    # ==========================================================================
    # 7. /verificar
    # ==========================================================================
    verificar_group = app_commands.Group(
        name="verificar",
        description="Sistema de verificación persistente por botón o captcha",
        guild_only=True,
    )

    @verificar_group.command(name="setup", description="Configura el sistema de verificación del servidor")
    @app_commands.choices(modo=_VERIFY_MODE_CHOICES)
    @app_commands.describe(
        rol_verificado="Rol otorgado al completar la verificación",
        modo="Tipo de verificación: botón o captcha",
        rol_no_verificado="Rol temporal al entrar (opcional)",
        canal="Canal donde publicar el panel (opcional)",
        titulo="Título personalizado del panel (opcional)",
        descripcion="Descripción personalizada del panel (opcional)",
        canal_logs="Canal de logs de verificación (opcional)",
    )
    async def verificar_setup(
        interaction: discord.Interaction,
        rol_verificado: discord.Role,
        modo: str = "button",
        rol_no_verificado: Optional[discord.Role] = None,
        canal: Optional[discord.TextChannel] = None,
        titulo: Optional[str] = None,
        descripcion: Optional[str] = None,
        canal_logs: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        err = _check_role_hierarchy(guild, interaction.user, rol_verificado)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        if rol_no_verificado is not None:
            err_unv = _check_role_hierarchy(guild, interaction.user, rol_no_verificado)
            if err_unv:
                await _reply(interaction, embed=err_embed(err_unv), ephemeral=True)
                return
        try:
            cfg = await rt.verification.setup(
                guild.id,
                verified_role_id=rol_verificado.id,
                mode=_choice_val(modo),
                unverified_role_id=rol_no_verificado.id if rol_no_verificado else None,
                channel_id=canal.id if canal else None,
                panel_title=titulo,
                panel_description=descripcion,
                log_channel_id=canal_logs.id if canal_logs else None,
            )
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "verificar", module_label="Verificación")
        await _reply(
            interaction,
            embed=ok_embed(
                f"Verificación configurada en modo `{cfg.get('mode')}` con rol {rol_verificado.mention}.{warn_bot}",
                title="Verificación Configurada",
            ),
        )

    @verificar_group.command(name="panel", description="Publica el panel interactivo de verificación en un canal")
    @app_commands.describe(canal="Canal de destino (por defecto el configurado o actual)")
    async def verificar_panel(
        interaction: discord.Interaction,
        canal: Optional[discord.TextChannel] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        cfg = await rt.verification.get_config(guild.id)
        if not cfg.get("enabled") or not cfg.get("verified_role_id"):
            await _reply(
                interaction,
                embed=err_embed("Configura primero la verificación con `/verificar setup`."),
                ephemeral=True,
            )
            return

        target_channel = canal
        if target_channel is None and cfg.get("channel_id"):
            get_channel = getattr(guild, "get_channel", None)
            target_channel = get_channel(int(cfg["channel_id"])) if callable(get_channel) else None
        if target_channel is None:
            target_channel = getattr(interaction, "channel", None)
        if target_channel is None or not callable(getattr(target_channel, "send", None)):
            await _reply(interaction, embed=err_embed("No se encontró un canal válido para publicar el panel."), ephemeral=True)
            return

        panel_embed = await rt.verification.build_panel_embed(guild.id, guild=guild)
        view = VerificationView(rt.verification)
        lang = _guild_lang(client, guild.id)
        localize_embed(lang, panel_embed)
        localize_view(lang, view)
        try:
            await target_channel.send(embed=panel_embed, view=view, allowed_mentions=NO_MENTIONS)
        except discord.Forbidden:
            await _reply(interaction, embed=err_embed("No tengo permiso para enviar mensajes en ese canal."), ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _reply(interaction, embed=err_embed(f"No se pudo enviar el panel: {exc}"), ephemeral=True)
            return

        mention = getattr(target_channel, "mention", f"<#{getattr(target_channel, 'id', 0)}>")
        await _reply(
            interaction,
            embed=ok_embed(f"Panel de verificación publicado en {mention}.", title="Panel Enviado"),
            ephemeral=True,
        )

    @verificar_group.command(name="estado", description="Muestra el estado actual del sistema de verificación")
    async def verificar_estado(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.verification.status_embed(guild.id, guild=guild)
        await _reply(interaction, embed=embed)

    @verificar_group.command(name="desactivar", description="Desactiva temporalmente la verificación sin borrar su configuración")
    async def verificar_desactivar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        await rt.verification.disable(guild.id)
        await _reply(interaction, embed=warn_embed("Verificación **desactivada**.", title="Verificación Desactivada"))

    @verificar_group.command(name="quitar", description="Elimina por completo la configuración de verificación")
    async def verificar_quitar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        removed = await rt.verification.remove(guild.id)
        msg = "Configuración de verificación eliminada." if removed else "No había una configuración de verificación guardada."
        await _reply(interaction, embed=ok_embed(msg, title="Verificación Eliminada"))

    # ==========================================================================
    # 8. /autoresponder
    # ==========================================================================
    autoresponder_group = app_commands.Group(
        name="autoresponder",
        description="Respuestas automáticas personalizadas por disparador",
        guild_only=True,
    )

    @autoresponder_group.command(name="agregar", description="Crea una nueva respuesta automática")
    @app_commands.choices(tipo=_MATCH_TYPE_CHOICES)
    @app_commands.describe(
        trigger="Texto o patrón disparador",
        respuesta="Mensaje de respuesta (admite {user}, {server}, {channel})",
        tipo="Modo de coincidencia",
        responder="Responder citando el mensaje original",
    )
    async def autoresponder_agregar(
        interaction: discord.Interaction,
        trigger: str,
        respuesta: str,
        tipo: str = "contains",
        responder: bool = True,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        try:
            doc = await rt.autoresponder.add_trigger(
                guild.id,
                trigger,
                respuesta,
                match_type=_choice_val(tipo),
                reply=responder,
                created_by=interaction.user.id,
            )
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(
                f"Disparador `{doc.get('trigger')}` guardado con modo `{doc.get('match_type')}`.",
                title="AutoResponder Agregado",
            ),
        )

    @autoresponder_group.command(name="eliminar", description="Elimina una respuesta automática existente")
    @app_commands.describe(trigger="Disparador a eliminar")
    async def autoresponder_eliminar(interaction: discord.Interaction, trigger: str) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        deleted = await rt.autoresponder.remove_trigger(guild.id, trigger)
        if not deleted:
            await _reply(interaction, embed=err_embed(f"No se encontró el disparador `{trigger}`."), ephemeral=True)
            return
        await _reply(interaction, embed=ok_embed(f"Disparador `{trigger}` eliminado.", title="AutoResponder Eliminado"))

    @autoresponder_group.command(name="editar", description="Actualiza el texto de respuesta de un disparador")
    @app_commands.describe(trigger="Disparador existente", respuesta="Nuevo texto de respuesta")
    async def autoresponder_editar(interaction: discord.Interaction, trigger: str, respuesta: str) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        try:
            doc = await rt.autoresponder.edit_trigger(guild.id, trigger, respuesta)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        if doc is None:
            await _reply(interaction, embed=err_embed(f"No se encontró el disparador `{trigger}`."), ephemeral=True)
            return
        await _reply(interaction, embed=ok_embed(f"Respuesta actualizada para `{trigger}`.", title="AutoResponder Editado"))

    @autoresponder_group.command(name="listar", description="Lista todas las respuestas automáticas del servidor")
    async def autoresponder_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.autoresponder.list_embed(guild.id, guild=guild)
        await _reply(interaction, embed=embed)

    @autoresponder_group.command(name="info", description="Muestra detalles de una respuesta automática")
    @app_commands.describe(trigger="Disparador a consultar")
    async def autoresponder_info(interaction: discord.Interaction, trigger: str) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        doc = await rt.autoresponder.get_trigger(guild.id, trigger)
        if doc is None:
            await _reply(interaction, embed=err_embed(f"No existe el disparador `{trigger}`."), ephemeral=True)
            return
        embed = sec_embed(
            title=f"AutoResponder — {doc.get('trigger')}",
            fields=[
                ("Estado", _bool_label(doc.get("enabled", True)), True),
                ("Modo", f"`{doc.get('match_type', 'contains')}`", True),
                ("Responder citando", "Sí" if doc.get("reply", True) else "No", True),
                ("Respuesta", str(doc.get("response", ""))[:1024], False),
            ],
        )
        await _reply(interaction, embed=embed)

    @autoresponder_group.command(name="toggle", description="Activa o desactiva un disparador sin eliminarlo")
    @app_commands.describe(trigger="Disparador a alternar", activo="Nuevo estado (omitir para alternar)")
    async def autoresponder_toggle(
        interaction: discord.Interaction,
        trigger: str,
        activo: Optional[bool] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        state = await rt.autoresponder.toggle_trigger(guild.id, trigger, enabled=activo)
        if state is None:
            await _reply(interaction, embed=err_embed(f"No existe el disparador `{trigger}`."), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Disparador `{trigger}` ahora está **{_bool_label(state)}**.", title="AutoResponder"),
        )

    @autoresponder_group.command(name="tipo", description="Cambia el tipo de coincidencia de un disparador")
    @app_commands.choices(tipo=_MATCH_TYPE_CHOICES)
    @app_commands.describe(trigger="Disparador existente", tipo="Nuevo modo de coincidencia")
    async def autoresponder_tipo(interaction: discord.Interaction, trigger: str, tipo: str) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        try:
            doc = await rt.autoresponder.set_match_type(guild.id, trigger, _choice_val(tipo))
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        if doc is None:
            await _reply(interaction, embed=err_embed(f"No existe el disparador `{trigger}`."), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Modo de `{trigger}` cambiado a `{doc.get('match_type')}`.", title="AutoResponder"),
        )

    @autoresponder_group.command(name="limpiar", description="Elimina todas las respuestas automáticas del servidor")
    async def autoresponder_limpiar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        removed = await rt.autoresponder.clear_triggers(guild.id)
        await _reply(
            interaction,
            embed=warn_embed(f"Se eliminaron **{removed}** respuesta(s) automática(s).", title="AutoResponder Limpiado"),
        )

    # ==========================================================================
    # 9. /autorole
    # ==========================================================================
    autorole_group = app_commands.Group(
        name="autorole",
        description="Asignación automática de roles al ingresar al servidor",
        guild_only=True,
    )

    @autorole_group.command(name="agregar", description="Añade un rol para asignar automáticamente al entrar")
    @app_commands.choices(destino=_AUTOROLE_TARGET_CHOICES)
    @app_commands.describe(rol="Rol a asignar automáticamente", destino="A quién asignar el rol")
    async def autorole_agregar(
        interaction: discord.Interaction,
        rol: discord.Role,
        destino: str = "human",
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        err = _check_role_hierarchy(guild, interaction.user, rol)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        target = _choice_val(destino)
        try:
            added = await rt.autorole.add_role(guild.id, rol.id, target=target)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        warn_bot = perm_utils.bot_missing_perms_warning(guild, "autorole", module_label="AutoRole")
        msg = (
            f"Rol {rol.mention} agregado a AutoRole (`{target}`).{warn_bot}"
            if added
            else f"El rol {rol.mention} ya estaba configurado en AutoRole (`{target}`).{warn_bot}"
        )
        await _reply(interaction, embed=ok_embed(msg, title="AutoRole Actualizado"))

    @autorole_group.command(name="eliminar", description="Elimina un rol de la lista de asignación automática")
    @app_commands.choices(destino=_AUTOROLE_TARGET_CHOICES)
    @app_commands.describe(rol="Rol a retirar", destino="Lista de destino")
    async def autorole_eliminar(
        interaction: discord.Interaction,
        rol: discord.Role,
        destino: str = "human",
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        target = _choice_val(destino)
        removed = await rt.autorole.remove_role(guild.id, rol.id, target=target)
        msg = (
            f"Rol {rol.mention} eliminado de AutoRole (`{target}`)."
            if removed
            else f"El rol {rol.mention} no estaba en AutoRole (`{target}`)."
        )
        await _reply(interaction, embed=ok_embed(msg, title="AutoRole Actualizado"))

    @autorole_group.command(name="listar", description="Muestra los roles automáticos configurados")
    async def autorole_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        embed = await rt.autorole.status_embed(guild.id, guild=guild)
        await _reply(interaction, embed=embed)

    @autorole_group.command(name="limpiar", description="Limpia los roles automáticos de una categoría o todos")
    @app_commands.choices(destino=_AUTOROLE_TARGET_CHOICES)
    @app_commands.describe(destino="Qué lista de autoroles limpiar")
    async def autorole_limpiar(
        interaction: discord.Interaction,
        destino: str = "all",
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        target = _choice_val(destino)
        removed = await rt.autorole.clear_roles(guild.id, target=target)
        await _reply(
            interaction,
            embed=warn_embed(f"Se retiraron **{removed}** rol(es) automático(s) (`{target}`).", title="AutoRole Limpiado"),
        )

    # ==========================================================================
    # 10. /permisos
    # ==========================================================================
    permisos_group = app_commands.Group(
        name="permisos",
        description="Permisos virtuales de Null con precedencia de denegación",
        guild_only=True,
    )

    def _resolve_perm_target(
        usuario: Optional[discord.Member],
        rol: Optional[discord.Role],
    ) -> tuple[Optional[int], Optional[str], Optional[str], Optional[str]]:
        if (usuario is None and rol is None) or (usuario is not None and rol is not None):
            return None, None, None, "Indica exactamente un objetivo: `usuario` o `rol`."
        if usuario is not None:
            return int(usuario.id), "user", getattr(usuario, "mention", f"<@{usuario.id}>"), None
        return int(rol.id), "role", getattr(rol, "mention", f"<@&{rol.id}>"), None

    @permisos_group.command(name="permitir", description="Concede un permiso virtual a un usuario o rol (solo dueño)")
    @app_commands.describe(
        permiso="Permiso o preset del catálogo de Null",
        usuario="Usuario objetivo",
        rol="Rol objetivo",
    )
    async def permisos_permitir(
        interaction: discord.Interaction,
        permiso: str,
        usuario: Optional[discord.Member] = None,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        target_id, target_type, label, err = _resolve_perm_target(usuario, rol)
        if err or target_id is None or target_type is None:
            await _reply(interaction, embed=err_embed(err or "Objetivo inválido."), ephemeral=True)
            return
        try:
            applied = await rt.fakeperms.allow(guild.id, target_id, permiso, target_type=target_type)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        if not applied:
            await _reply(interaction, embed=err_embed(f"Permiso `{permiso}` no reconocido. Consulta `/permisos catalogo`."), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(
                f"Permitido para {label}: {', '.join(f'`{p}`' for p in applied[:10])}.",
                title="Permisos Virtuales",
            ),
        )

    @permisos_group.command(name="denegar", description="Deniega explícitamente un permiso virtual (solo dueño)")
    @app_commands.describe(
        permiso="Permiso o preset a denegar",
        usuario="Usuario objetivo",
        rol="Rol objetivo",
    )
    async def permisos_denegar(
        interaction: discord.Interaction,
        permiso: str,
        usuario: Optional[discord.Member] = None,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        target_id, target_type, label, err = _resolve_perm_target(usuario, rol)
        if err or target_id is None or target_type is None:
            await _reply(interaction, embed=err_embed(err or "Objetivo inválido."), ephemeral=True)
            return
        try:
            applied = await rt.fakeperms.deny(guild.id, target_id, permiso, target_type=target_type)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return
        if not applied:
            await _reply(interaction, embed=err_embed(f"Permiso `{permiso}` no reconocido. Consulta `/permisos catalogo`."), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(
                f"Denegado para {label}: {', '.join(f'`{p}`' for p in applied[:10])}.",
                title="Permisos Virtuales",
            ),
        )

    @permisos_group.command(name="eliminar", description="Elimina una regla de permiso virtual (solo dueño)")
    @app_commands.describe(
        permiso="Permiso a retirar",
        usuario="Usuario objetivo",
        rol="Rol objetivo",
    )
    async def permisos_eliminar(
        interaction: discord.Interaction,
        permiso: str,
        usuario: Optional[discord.Member] = None,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        target_id, _, label, err = _resolve_perm_target(usuario, rol)
        if err or target_id is None:
            await _reply(interaction, embed=err_embed(err or "Objetivo inválido."), ephemeral=True)
            return
        removed = await rt.fakeperms.remove(guild.id, target_id, permiso)
        msg = (
            f"Reglas eliminadas de {label}: {', '.join(f'`{p}`' for p in removed[:10])}."
            if removed
            else f"No se encontró la regla `{permiso}` en {label}."
        )
        await _reply(interaction, embed=ok_embed(msg, title="Permisos Virtuales"))

    @permisos_group.command(name="limpiar", description="Elimina todas las reglas de permisos virtuales de un objetivo (solo dueño)")
    @app_commands.describe(usuario="Usuario objetivo", rol="Rol objetivo")
    async def permisos_limpiar(
        interaction: discord.Interaction,
        usuario: Optional[discord.Member] = None,
        rol: Optional[discord.Role] = None,
    ) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        target_id, _, label, err = _resolve_perm_target(usuario, rol)
        if err or target_id is None:
            await _reply(interaction, embed=err_embed(err or "Objetivo inválido."), ephemeral=True)
            return
        cleared = await rt.fakeperms.clear(guild.id, target_id)
        msg = f"Permisos virtuales limpiados para {label}." if cleared else f"{label} no tenía reglas virtuales."
        await _reply(interaction, embed=ok_embed(msg, title="Permisos Virtuales"))

    @permisos_group.command(name="limpiar_todo", description="Elimina todas las reglas de permisos virtuales del servidor (solo dueño)")
    async def permisos_limpiar_todo(interaction: discord.Interaction) -> None:
        guild = await _require_owner(interaction)
        if guild is None:
            return
        count = await rt.fakeperms.clear_all(guild.id)
        await _reply(
            interaction,
            embed=warn_embed(f"Se eliminaron **{count}** registro(s) de permisos virtuales.", title="Permisos Limpiados"),
        )

    @permisos_group.command(name="efectivos", description="Muestra los permisos virtuales efectivos de un miembro")
    @app_commands.describe(usuario="Miembro a inspeccionar (por defecto tú)")
    async def permisos_efectivos(
        interaction: discord.Interaction,
        usuario: Optional[discord.Member] = None,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        target = usuario or interaction.user
        details = await rt.fakeperms.effective_details(guild, target)
        embed = sec_embed(
            title=f"Permisos Efectivos — {getattr(target, 'display_name', target.id)}",
            fields=[
                ("Permitidos", ", ".join(f"`{p}`" for p in details.get("allow", [])[:20]) or "Ninguno", False),
                ("Denegados", ", ".join(f"`{p}`" for p in details.get("deny", [])[:20]) or "Ninguno", False),
                ("Efectivos", ", ".join(f"`{p}`" for p in details.get("effective", [])[:25]) or "Ninguno", False),
            ],
        )
        await _reply(interaction, embed=embed)

    @permisos_group.command(name="listar", description="Lista todas las reglas de permisos virtuales del servidor")
    async def permisos_listar(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        rules = await rt.fakeperms.list_all(guild.id)
        if not rules:
            await _reply(interaction, embed=sec_embed(title="Permisos Virtuales", description="No hay reglas configuradas."))
            return
        lines: list[str] = []
        for entry in rules[:20]:
            tid = entry.get("target_id")
            ttype = entry.get("target_type", "user")
            mention = f"<@&{tid}>" if ttype == "role" else f"<@{tid}>"
            allows = entry.get("allow") or []
            denies = entry.get("deny") or []
            lines.append(f"{mention} · allow: `{len(allows)}` · deny: `{len(denies)}`")
        await _reply(interaction, embed=sec_embed(title="Permisos Virtuales", description="\n".join(lines)))

    @permisos_group.command(name="catalogo", description="Muestra el catálogo completo de permisos virtuales de Null")
    async def permisos_catalogo(interaction: discord.Interaction) -> None:
        guild = await _require_security_perm(interaction, rt, "security_manage")
        if guild is None:
            return
        fields = [
            (cat.replace("_", " ").title(), ", ".join(f"`{p}`" for p in plist), False)
            for cat, plist in FAKEPERM_CATALOG.items()
        ]
        await _reply(
            interaction,
            embed=sec_embed(
                title="Catálogo de Permisos Virtuales",
                description="Usa estos nombres en `/permisos permitir`, `/permisos denegar` o `/permisos eliminar`.",
                fields=fields,
            ),
        )

    # ==========================================================================
    # 11. /rol
    # ==========================================================================
    rol_group = app_commands.Group(
        name="rol",
        description="Gestión segura de roles respetando la jerarquía del servidor",
        guild_only=True,
    )

    @rol_group.command(name="dar", description="Asigna un rol a un miembro respetando la jerarquía")
    @app_commands.describe(miembro="Miembro que recibirá el rol", rol="Rol a asignar")
    async def rol_dar(
        interaction: discord.Interaction,
        miembro: discord.Member,
        rol: discord.Role,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "role", "manage_roles")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild, perm_utils.SECURITY_MODULE_BOT_PERMS["rol"], action_label="asignar roles"
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        err = _check_role_hierarchy(guild, interaction.user, rol)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        try:
            await miembro.add_roles(rol, reason=f"Null /rol dar por {interaction.user}")
        except discord.Forbidden:
            await _reply(interaction, embed=err_embed("No tengo permisos para asignar ese rol."), ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _reply(interaction, embed=err_embed(f"No se pudo asignar el rol: {exc}"), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Se asignó {rol.mention} a {miembro.mention}.", title="Rol Asignado"),
        )

    @rol_group.command(name="quitar", description="Retira un rol de un miembro respetando la jerarquía")
    @app_commands.describe(miembro="Miembro al que retirar el rol", rol="Rol a retirar")
    async def rol_quitar(
        interaction: discord.Interaction,
        miembro: discord.Member,
        rol: discord.Role,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "role", "manage_roles")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild, perm_utils.SECURITY_MODULE_BOT_PERMS["rol"], action_label="retirar roles"
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        err = _check_role_hierarchy(guild, interaction.user, rol)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        try:
            await miembro.remove_roles(rol, reason=f"Null /rol quitar por {interaction.user}")
        except discord.Forbidden:
            await _reply(interaction, embed=err_embed("No tengo permisos para retirar ese rol."), ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _reply(interaction, embed=err_embed(f"No se pudo retirar el rol: {exc}"), ephemeral=True)
            return
        await _reply(
            interaction,
            embed=ok_embed(f"Se retiró {rol.mention} de {miembro.mention}.", title="Rol Retirado"),
        )

    @rol_group.command(name="crear", description="Crea un nuevo rol en el servidor")
    @app_commands.describe(
        nombre="Nombre del rol",
        color="Color hexadecimal opcional (#RRGGBB)",
        separado="Mostrar separado en la lista de miembros",
        mencionable="Permitir que cualquiera mencione el rol",
    )
    async def rol_crear(
        interaction: discord.Interaction,
        nombre: str,
        color: Optional[str] = None,
        separado: bool = False,
        mencionable: bool = False,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, "role_create", "manage_roles")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild, perm_utils.SECURITY_MODULE_BOT_PERMS["rol"], action_label="crear roles"
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        clean_name = nombre.strip()[:100]
        if not clean_name:
            await _reply(interaction, embed=err_embed("El nombre del rol no puede estar vacío."), ephemeral=True)
            return
        try:
            parsed_color = _parse_hex_color(color)
        except ValueError as exc:
            await _reply(interaction, embed=err_embed(str(exc)), ephemeral=True)
            return

        kwargs: dict[str, Any] = {
            "name": clean_name,
            "hoist": bool(separado),
            "mentionable": bool(mencionable),
            "reason": f"Null /rol crear por {interaction.user}",
        }
        if parsed_color is not None:
            kwargs["colour"] = parsed_color
        try:
            created = await guild.create_role(**kwargs)
        except discord.Forbidden:
            await _reply(interaction, embed=err_embed("No tengo permiso para crear roles."), ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _reply(interaction, embed=err_embed(f"No se pudo crear el rol: {exc}"), ephemeral=True)
            return
        mention = getattr(created, "mention", f"**{clean_name}**")
        await _reply(interaction, embed=ok_embed(f"Rol {mention} creado correctamente.", title="Rol Creado"))

    @rol_group.command(name="eliminar", description="Elimina un rol del servidor respetando la jerarquía")
    @app_commands.describe(rol="Rol a eliminar")
    async def rol_eliminar(interaction: discord.Interaction, rol: discord.Role) -> None:
        guild = await _require_security_perm(interaction, rt, "role_delete", "manage_roles")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild, perm_utils.SECURITY_MODULE_BOT_PERMS["rol"], action_label="eliminar roles"
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        err = _check_role_hierarchy(guild, interaction.user, rol)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        role_name = getattr(rol, "name", str(rol.id))
        try:
            await rol.delete(reason=f"Null /rol eliminar por {interaction.user}")
        except discord.Forbidden:
            await _reply(interaction, embed=err_embed("No tengo permiso para eliminar ese rol."), ephemeral=True)
            return
        except discord.HTTPException as exc:
            await _reply(interaction, embed=err_embed(f"No se pudo eliminar el rol: {exc}"), ephemeral=True)
            return
        await _reply(interaction, embed=ok_embed(f"Rol **{role_name}** eliminado.", title="Rol Eliminado"))

    async def _bulk_role_apply(
        interaction: discord.Interaction,
        *,
        rol: discord.Role,
        accion: str,
        scope: str,
        required_perm: str,
    ) -> None:
        guild = await _require_security_perm(interaction, rt, required_perm, "manage_roles")
        if guild is None:
            return
        bot_err = perm_utils.bot_missing_perms_error(
            guild, perm_utils.SECURITY_MODULE_BOT_PERMS["rol"], action_label="modificar roles masivamente"
        )
        if bot_err:
            await _reply(interaction, embed=err_embed(bot_err), ephemeral=True)
            return
        err = _check_role_hierarchy(guild, interaction.user, rol)
        if err:
            await _reply(interaction, embed=err_embed(err), ephemeral=True)
            return
        await _defer(interaction, ephemeral=False)

        act = str(_choice_val(accion) or "agregar").strip().lower()
        is_add = act in ("agregar", "dar")
        members = list(getattr(guild, "members", ()) or ())
        if scope == "humans":
            targets = [m for m in members if not bool(getattr(m, "bot", False))]
        elif scope == "bots":
            targets = [m for m in members if bool(getattr(m, "bot", False))]
        else:
            targets = members

        updated = 0
        failed = 0
        for member in targets:
            member_roles = getattr(member, "roles", ()) or ()
            has_role = any(getattr(r, "id", None) == rol.id for r in member_roles)
            try:
                if is_add:
                    if has_role:
                        continue
                    await member.add_roles(rol, reason=f"Null /rol {scope} por {interaction.user}")
                else:
                    if not has_role:
                        continue
                    await member.remove_roles(rol, reason=f"Null /rol {scope} por {interaction.user}")
                updated += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1

        verb = "asignado a" if is_add else "retirado de"
        desc = f"Rol {rol.mention} {verb} **{updated}** miembro(s) (`{scope}`)."
        if failed:
            desc += f"\nFallidos por permisos o límite: **{failed}**."
        await _reply(interaction, embed=ok_embed(desc, title="Operación Masiva de Roles"))

    @rol_group.command(name="todos", description="Asigna o retira un rol a todos los miembros del servidor")
    @app_commands.choices(accion=_BULK_ROLE_ACTION_CHOICES)
    @app_commands.describe(rol="Rol a modificar", accion="Agregar o quitar el rol")
    async def rol_todos(
        interaction: discord.Interaction,
        rol: discord.Role,
        accion: str = "agregar",
    ) -> None:
        await _bulk_role_apply(interaction, rol=rol, accion=accion, scope="todos", required_perm="role_all")

    @rol_group.command(name="humanos", description="Asigna o retira un rol a todos los miembros humanos")
    @app_commands.choices(accion=_BULK_ROLE_ACTION_CHOICES)
    @app_commands.describe(rol="Rol a modificar", accion="Agregar o quitar el rol")
    async def rol_humanos(
        interaction: discord.Interaction,
        rol: discord.Role,
        accion: str = "agregar",
    ) -> None:
        await _bulk_role_apply(interaction, rol=rol, accion=accion, scope="humans", required_perm="role_humans")

    @rol_group.command(name="bots", description="Asigna o retira un rol a todos los bots del servidor")
    @app_commands.choices(accion=_BULK_ROLE_ACTION_CHOICES)
    @app_commands.describe(rol="Rol a modificar", accion="Agregar o quitar el rol")
    async def rol_bots(
        interaction: discord.Interaction,
        rol: discord.Role,
        accion: str = "agregar",
    ) -> None:
        await _bulk_role_apply(interaction, rol=rol, accion=accion, scope="bots", required_perm="role_bots")

    # Register all 11 groups on client.tree
    groups = (
        seguridad_group,
        antinuke_group,
        antiraid_group,
        whitelist_group,
        filtro_group,
        skeleton_group,
        verificar_group,
        autoresponder_group,
        autorole_group,
        permisos_group,
        rol_group,
    )
    for group in groups:
        client.tree.add_command(group)

    return rt


__all__ = [
    "InstallWizardView",
    "SECURITY_GROUP_NAMES",
    "get_security_runtime",
    "register_security_commands",
]
