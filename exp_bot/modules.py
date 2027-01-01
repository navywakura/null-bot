"""Sistema modular por servidor (`/setup modulos`) de Null v2.4.2.

Activos por defecto (8):
  ia, ai_tools, models, media, community, info, mod, system

Desactivados por defecto (3):
  economy, rpg, security

Excepciones garantizadas:
  - El XP global sigue activo por defecto en segundo plano aunque `economy` esté desactivado.
  - `/setup` y `/help` nunca se bloquean para que los admins/dueños siempre puedan abrir el panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import discord

from .present import ACCENT, card

NO_MENTIONS = discord.AllowedMentions.none()
ALWAYS_ALLOWED_COMMANDS: frozenset[str] = frozenset({"setup", "help"})


@dataclass(frozen=True)
class ModuleSpec:
    key: str
    label: str
    short_desc: str
    icon_key: str
    default_enabled: bool
    commands: tuple[str, ...]


GUILD_MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec(
        key="ia",
        label="IA y Chat",
        short_desc="/ask, menciones, /agent, /tono, /memoria, /stream, /byok",
        icon_key="help_ia",
        default_enabled=True,
        commands=("ask", "agent", "tono", "memoria", "stream", "byok"),
    ),
    ModuleSpec(
        key="ai_tools",
        label="Herramientas IA",
        short_desc="/imagen, /edit, /video, /animate, /faceswap, /voz, /tts, /resumir, /alerta",
        icon_key="help_ai_tools",
        default_enabled=True,
        commands=(
            "imagen",
            "edit",
            "video",
            "animate",
            "faceswap",
            "voz",
            "tts",
            "transcribe",
            "translate",
            "resumir",
            "screenshot",
            "alerta",
        ),
    ),
    ModuleSpec(
        key="models",
        label="Modelos disponibles",
        short_desc="/modelo (catálogo de modelos IA, benchmarks y selector rápido)",
        icon_key="help_models",
        default_enabled=True,
        commands=("modelo",),
    ),
    ModuleSpec(
        key="media",
        label="Multimedia y FX",
        short_desc="/download, /fx, /audio e /importar (emojis y stickers)",
        icon_key="help_media",
        default_enabled=True,
        commands=("download", "fx", "audio", "importar"),
    ),
    ModuleSpec(
        key="community",
        label="Comunidad y Servidor",
        short_desc="/ranking, /mimic, /roleplay, /bienvenida, /bump, /tag, /afk, /phoney, /say, /roll, /color",
        icon_key="help_community",
        default_enabled=True,
        commands=(
            "ranking",
            "mimic",
            "roleplay",
            "bienvenida",
            "bump",
            "tag",
            "reminder",
            "afk",
            "phoney",
            "say",
            "roll",
            "color",
        ),
    ),
    ModuleSpec(
        key="info",
        label="Info y Snipe",
        short_desc="/info (usuarios, servidores, avatares, nombres) y /snipe",
        icon_key="help_info",
        default_enabled=True,
        commands=("info", "snipe"),
    ),
    ModuleSpec(
        key="mod",
        label="Moderación y Auditoría",
        short_desc="/mod (sanciones, purge, automod, auditlog), /rol, /permisos y /logs",
        icon_key="help_mod",
        default_enabled=True,
        commands=("mod", "rol", "permisos", "logs"),
    ),
    ModuleSpec(
        key="system",
        label="Ajustes y Sistema",
        short_desc="/perfil, /webhook, /ping, /stats (/setup y /help siempre activos)",
        icon_key="help_system",
        default_enabled=True,
        commands=("setup", "webhook", "perfil", "ping", "stats", "help"),
    ),
    ModuleSpec(
        key="economy",
        label="Economía, Tienda y XP",
        short_desc="/eco, /shop y /xp (el XP global sigue activo en segundo plano por defecto)",
        icon_key="help_economy",
        default_enabled=False,
        commands=("eco", "shop", "xp"),
    ),
    ModuleSpec(
        key="rpg",
        label="Mascotas y Minijuegos",
        short_desc="/pet (PetDex, huevos, exploración, PvP) y /play (pesca, mina, casino, userbattle)",
        icon_key="help_rpg",
        default_enabled=False,
        commands=("pet", "play"),
    ),
    ModuleSpec(
        key="security",
        label="Seguridad y Automatización",
        short_desc="/antinuke, /whitelist, /skeleton, /antiraid, /verificar, /seguridad, /autorole, /filtro",
        icon_key="help_security",
        default_enabled=False,
        commands=(
            "antinuke",
            "antiraid",
            "whitelist",
            "skeleton",
            "seguridad",
            "verificar",
            "autorole",
            "autoresponder",
            "filtro",
        ),
    ),
)

MODULES_BY_KEY: dict[str, ModuleSpec] = {m.key: m for m in GUILD_MODULES}
DEFAULT_MODULE_STATE: dict[str, bool] = {m.key: m.default_enabled for m in GUILD_MODULES}
COMMAND_TO_MODULE: dict[str, str] = {
    cmd: m.key for m in GUILD_MODULES for cmd in m.commands
}


def get_module(key: str) -> ModuleSpec | None:
    return MODULES_BY_KEY.get(str(key or "").strip().lower())


def module_for_command(command_name: str) -> str | None:
    raw = str(command_name or "").strip().lower()
    if not raw:
        return None
    root = raw.split()[0].lstrip("/.!")
    if root in ALWAYS_ALLOWED_COMMANDS:
        return None
    return COMMAND_TO_MODULE.get(root)


def is_setup_admin(interaction: Any, service: Any) -> bool:
    user = getattr(interaction, "user", None)
    uid = int(getattr(user, "id", 0) or 0)
    if not uid:
        return False
    cfg = getattr(service, "config", None)
    if cfg is not None and callable(getattr(cfg, "is_admin", None)) and cfg.is_admin(uid):
        return True
    guild = getattr(interaction, "guild", None)
    if guild is not None and int(getattr(guild, "owner_id", 0) or 0) == uid:
        return True
    perms = getattr(user, "guild_permissions", None)
    return bool(getattr(perms, "administrator", False))


def _resolve_emoji(icons: dict[str, Any] | None, key: str) -> discord.Emoji | discord.PartialEmoji | None:
    if not icons:
        return None
    raw = icons.get(key)
    if isinstance(raw, (discord.Emoji, discord.PartialEmoji)):
        return raw
    if isinstance(raw, str) and raw.startswith("<"):
        try:
            return discord.PartialEmoji.from_str(raw)
        except Exception:
            return None
    return None


def _emoji_str(icons: dict[str, Any] | None, key: str, fallback: str = "") -> str:
    em = _resolve_emoji(icons, key)
    return str(em) if em is not None else fallback


def disabled_module_message(module_key: str) -> str:
    spec = get_module(module_key)
    label = spec.label if spec else module_key
    return (
        f"El módulo **{label}** está desactivado en este servidor.\n"
        "Un administrador o el dueño del servidor puede activarlo desde `/setup modulos`."
    )


def build_modules_embed(
    store: Any,
    guild: Any,
    *,
    guild_id: int | None = None,
    icons: dict[str, Any] | None = None,
    notice: str | None = None,
) -> discord.Embed:
    gid = int(guild_id or getattr(guild, "id", 0) or 0)
    gname = str(getattr(guild, "name", "") or f"Servidor #{gid}")[:60]
    states = store.guild_module_states(gid)
    active_count = sum(1 for m in GUILD_MODULES if states.get(m.key, m.default_enabled))

    dot_on = _emoji_str(icons, "phoney_connected", "🟢")
    dot_off = _emoji_str(icons, "phoney_busy", "🔴")

    on_lines: list[str] = []
    off_lines: list[str] = []
    for m in GUILD_MODULES:
        ico = _emoji_str(icons, m.icon_key, "")
        prefix = f"{ico} " if ico else ""
        enabled = bool(states.get(m.key, m.default_enabled))
        line = f"{dot_on if enabled else dot_off} {prefix}**{m.label}** — *{m.short_desc}*"
        if enabled:
            on_lines.append(line)
        else:
            off_lines.append(line)

    parts: list[str] = []
    if notice:
        parts.append(f"{notice}\n")
    parts.append(f"**Activos ({len(on_lines)} / {len(GUILD_MODULES)}):**")
    parts.append("\n".join(on_lines) if on_lines else "*Ninguno activo*")
    parts.append(f"\n**Desactivados ({len(off_lines)}):**")
    parts.append("\n".join(off_lines) if off_lines else "*Ninguno desactivado*")
    parts.append(
        "\n*Excepciones: el **XP global** sigue activo por defecto en segundo plano (`/xp config` para apagarlo), "
        "y `/setup` + `/help` siempre quedan accesibles.*"
    )

    return card(
        f"Módulos · {gname} ({active_count}/{len(GUILD_MODULES)} ON)",
        "\n".join(parts),
        color=ACCENT,
        footer="Usa el menú desplegable para marcar qué módulos quedan activos o los botones rápidos.",
    )


class SetupModulesView(discord.ui.View):
    """Panel interactivo de `/setup modulos` con selector multi-módulo y botones rápidos."""

    def __init__(
        self,
        service: Any,
        icons: dict[str, Any] | None,
        guild_id: int,
        guild: Any = None,
        *,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self._service = service
        self._icons = icons or {}
        self.guild_id = int(guild_id)
        self.guild = guild
        self.module_select: discord.ui.Select | None = None
        self._rebuild_select()
        self._sync_quick_buttons()

    def _rebuild_select(self) -> None:
        if self.module_select is not None:
            self.remove_item(self.module_select)
        states = self._service.store.guild_module_states(self.guild_id)
        options: list[discord.SelectOption] = []
        for m in GUILD_MODULES:
            enabled = bool(states.get(m.key, m.default_enabled))
            tag = "ON" if enabled else "OFF"
            options.append(
                discord.SelectOption(
                    label=f"{m.label} ({tag})"[:100],
                    value=m.key,
                    description=m.short_desc[:100],
                    emoji=_resolve_emoji(self._icons, m.icon_key),
                    default=enabled,
                )
            )
        sel = discord.ui.Select(
            placeholder="Marca los módulos que quieres ACTIVOS en este servidor…",
            min_values=0,
            max_values=len(options),
            options=options,
            row=0,
        )
        sel.callback = self._on_select_modules
        self.module_select = sel
        self.add_item(sel)

    def _sync_quick_buttons(self) -> None:
        states = self._service.store.guild_module_states(self.guild_id)
        eco_rpg_on = bool(states.get("economy")) and bool(states.get("rpg"))
        sec_on = bool(states.get("security"))
        self.btn_eco_rpg.label = "Desactivar Eco + RPG" if eco_rpg_on else "Activar Eco + RPG"
        self.btn_eco_rpg.style = discord.ButtonStyle.secondary if eco_rpg_on else discord.ButtonStyle.primary
        self.btn_security.label = "Desactivar Seguridad" if sec_on else "Activar Seguridad"
        self.btn_security.style = discord.ButtonStyle.secondary if sec_on else discord.ButtonStyle.primary

        eco_em = _resolve_emoji(self._icons, "help_rpg")
        sec_em = _resolve_emoji(self._icons, "help_security")
        chk_em = _resolve_emoji(self._icons, "check")
        if eco_em is not None:
            self.btn_eco_rpg.emoji = eco_em
        if sec_em is not None:
            self.btn_security.emoji = sec_em
        if chk_em is not None:
            self.btn_enable_all.emoji = chk_em

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_setup_admin(interaction, self._service):
            return True
        await interaction.response.send_message(
            "Solo administradores o el dueño del servidor pueden activar o desactivar módulos.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def _refresh(self, interaction: discord.Interaction, *, notice: str) -> None:
        self._rebuild_select()
        self._sync_quick_buttons()
        emb = build_modules_embed(
            self._service.store,
            self.guild or getattr(interaction, "guild", None),
            guild_id=self.guild_id,
            icons=self._icons,
            notice=notice,
        )
        await interaction.response.edit_message(embed=emb, view=self, allowed_mentions=NO_MENTIONS)

    async def _on_select_modules(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        assert self.module_select is not None
        chosen = set(self.module_select.values)
        new_states = {m.key: (m.key in chosen) for m in GUILD_MODULES}
        self._service.store.set_guild_modules_bulk(
            self.guild_id,
            new_states,
            updated_by=int(interaction.user.id),
        )
        chk = _emoji_str(self._icons, "check", "✅")
        await self._refresh(
            interaction,
            notice=f"{chk} Módulos actualizados (**{len(chosen)}/{len(GUILD_MODULES)}** activos).",
        )

    @discord.ui.button(label="Activar Eco + RPG", style=discord.ButtonStyle.primary, row=1)
    async def btn_eco_rpg(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        states = self._service.store.guild_module_states(self.guild_id)
        turn_on = not (bool(states.get("economy")) and bool(states.get("rpg")))
        self._service.store.set_guild_modules_bulk(
            self.guild_id,
            {"economy": turn_on, "rpg": turn_on},
            updated_by=int(interaction.user.id),
        )
        chk = _emoji_str(self._icons, "check", "✅")
        verb = "**activados**" if turn_on else "**desactivados**"
        await self._refresh(
            interaction,
            notice=f"{chk} Módulos **Economía, Tienda y XP** y **Mascotas y Minijuegos** {verb}.",
        )

    @discord.ui.button(label="Activar Seguridad", style=discord.ButtonStyle.primary, row=1)
    async def btn_security(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        states = self._service.store.guild_module_states(self.guild_id)
        turn_on = not bool(states.get("security"))
        self._service.store.set_guild_module(
            self.guild_id,
            "security",
            turn_on,
            updated_by=int(interaction.user.id),
        )
        chk = _emoji_str(self._icons, "check", "✅")
        verb = "**activado**" if turn_on else "**desactivado**"
        await self._refresh(
            interaction,
            notice=f"{chk} Módulo **Seguridad y Automatización** {verb}.",
        )

    @discord.ui.button(label="Activar todos", style=discord.ButtonStyle.success, row=1)
    async def btn_enable_all(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        self._service.store.set_guild_modules_bulk(
            self.guild_id,
            {m.key: True for m in GUILD_MODULES},
            updated_by=int(interaction.user.id),
        )
        chk = _emoji_str(self._icons, "check", "✅")
        await self._refresh(
            interaction,
            notice=f"{chk} Todos los módulos (**{len(GUILD_MODULES)}/{len(GUILD_MODULES)}**) activados.",
        )

    @discord.ui.button(label="Por defecto", style=discord.ButtonStyle.secondary, row=1)
    async def btn_defaults(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await self._guard(interaction):
            return
        self._service.store.reset_guild_modules(
            self.guild_id,
            updated_by=int(interaction.user.id),
        )
        chk = _emoji_str(self._icons, "check", "✅")
        await self._refresh(
            interaction,
            notice=f"{chk} Restaurados los módulos por defecto (**8 ON** · Economía, RPG y Seguridad **OFF**).",
        )
