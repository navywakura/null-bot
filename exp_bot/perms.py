"""Utilidades centralizadas para comprobar y explicar permisos de Discord (usuario y bot)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import discord

MINIMAL_AI_PERMISSIONS_INT = 309238025280

PERM_LABELS_ES: dict[str, str] = {
    "administrator": "Administrador",
    "manage_guild": "Gestionar servidor",
    "manage_roles": "Gestionar roles",
    "manage_channels": "Gestionar canales",
    "manage_messages": "Gestionar mensajes",
    "manage_webhooks": "Gestionar webhooks",
    "manage_expressions": "Gestionar emojis y stickers",
    "manage_emojis_and_stickers": "Gestionar emojis y stickers",
    "kick_members": "Expulsar miembros",
    "ban_members": "Banear miembros",
    "moderate_members": "Aislar miembros (Timeout)",
    "view_audit_log": "Ver el registro de auditoría",
    "send_messages": "Enviar mensajes",
    "embed_links": "Insertar enlaces",
    "attach_files": "Adjuntar archivos",
    "read_message_history": "Leer historial de mensajes",
    "view_channel": "Ver canales",
    "read_messages": "Ver canales",
    "create_public_threads": "Crear hilos públicos",
    "send_messages_in_threads": "Enviar mensajes en hilos",
    "add_reactions": "Añadir reacciones",
    "external_emojis": "Usar emojis externos",
    "use_external_emojis": "Usar emojis externos",
    "manage_nicknames": "Gestionar apodos",
    "mention_everyone": "Mencionar @everyone",
    "move_members": "Mover miembros",
    "mute_members": "Silenciar miembros",
    "deafen_members": "Ensordecer miembros",
    "connect": "Conectar",
    "speak": "Hablar",
}

PERM_LABELS_EN: dict[str, str] = {
    "administrator": "Administrator",
    "manage_guild": "Manage Server",
    "manage_roles": "Manage Roles",
    "manage_channels": "Manage Channels",
    "manage_messages": "Manage Messages",
    "manage_webhooks": "Manage Webhooks",
    "manage_expressions": "Manage Expressions",
    "manage_emojis_and_stickers": "Manage Expressions",
    "kick_members": "Kick Members",
    "ban_members": "Ban Members",
    "moderate_members": "Timeout Members",
    "view_audit_log": "View Audit Log",
    "send_messages": "Send Messages",
    "embed_links": "Embed Links",
    "attach_files": "Attach Files",
    "read_message_history": "Read Message History",
    "view_channel": "View Channels",
    "read_messages": "View Channels",
    "create_public_threads": "Create Public Threads",
    "send_messages_in_threads": "Send Messages in Threads",
    "add_reactions": "Add Reactions",
    "external_emojis": "Use External Emojis",
    "use_external_emojis": "Use External Emojis",
    "manage_nicknames": "Manage Nicknames",
    "mention_everyone": "Mention Everyone",
    "move_members": "Move Members",
    "mute_members": "Mute Members",
    "deafen_members": "Deafen Members",
    "connect": "Connect",
    "speak": "Speak",
}

SECURITY_MODULE_BOT_PERMS: dict[str, tuple[str, ...]] = {
    "antinuke": (
        "view_audit_log",
        "manage_roles",
        "kick_members",
        "ban_members",
        "manage_channels",
        "manage_webhooks",
    ),
    "antiraid": (
        "kick_members",
        "ban_members",
        "moderate_members",
        "manage_channels",
    ),
    "filtro": (
        "manage_messages",
        "moderate_members",
    ),
    "verificar": ("manage_roles",),
    "autorole": ("manage_roles",),
    "skeleton": ("manage_roles", "manage_channels"),
    "rol": ("manage_roles",),
}


def perm_label(perm_name: str, *, lang: str = "es") -> str:
    key = str(perm_name or "").strip().lower()
    table = PERM_LABELS_ES if str(lang or "es").lower().startswith("es") else PERM_LABELS_EN
    if key in table:
        return table[key]
    return key.replace("_", " ").strip().title() or key


def format_perms(perm_names: Iterable[str], *, lang: str = "es") -> str:
    seen: list[str] = []
    for raw in perm_names or ():
        lbl = perm_label(str(raw), lang=lang)
        if lbl and lbl not in seen:
            seen.append(lbl)
    return ", ".join(f"`{lbl}`" for lbl in seen)


def perms_from_permissions(req: discord.Permissions | None) -> list[str]:
    if req is None or not getattr(req, "value", 0):
        return []
    out: list[str] = []
    for name, enabled in req:
        if enabled:
            out.append(name)
    return out


def missing_member_perms(member: Any, required_perms: Iterable[str]) -> list[str]:
    """Devuelve los permisos de `required_perms` que faltan a `member` (o `[]` si es admin/mock)."""
    if member is None:
        return []
    gp = getattr(member, "guild_permissions", None)
    if gp is None:
        return []
    if bool(getattr(gp, "administrator", False)):
        return []
    missing: list[str] = []
    for perm in required_perms or ():
        key = str(perm or "").strip().lower()
        if not key:
            continue
        if not bool(getattr(gp, key, False)):
            missing.append(key)
    return missing


def missing_bot_perms(guild: Any, required_perms: Iterable[str]) -> list[str]:
    """Devuelve los permisos que faltan al bot (`guild.me`) en `guild`."""
    if guild is None:
        return []
    me = getattr(guild, "me", None)
    return missing_member_perms(me, required_perms)


def bot_missing_perms_warning(
    guild: Any,
    module_key: str,
    *,
    module_label: str | None = None,
    lang: str = "es",
) -> str:
    """Aviso para anexar al activar/configurar un módulo si al bot le faltan permisos."""
    req = SECURITY_MODULE_BOT_PERMS.get(module_key, ())
    missing = missing_bot_perms(guild, req)
    if not missing:
        return ""
    label = module_label or module_key.capitalize()
    perms_txt = format_perms(missing, lang=lang)
    if str(lang or "es").lower().startswith("es"):
        return (
            f"\n\n⚠️ **Faltan permisos al bot** para que **{label}** funcione correctamente: "
            f"{perms_txt}.\nConcédelos al rol de **Null** en los ajustes del servidor."
        )
    return (
        f"\n\n⚠️ **Bot is missing permissions** for **{label}** to work properly: "
        f"{perms_txt}.\nGrant them to **Null**'s role in Server Settings."
    )


def bot_missing_perms_error(
    guild: Any,
    required_perms: Iterable[str],
    *,
    action_label: str,
    lang: str = "es",
) -> str | None:
    """Mensaje de error explícito si al bot le faltan permisos para ejecutar una acción directa."""
    missing = missing_bot_perms(guild, required_perms)
    if not missing:
        return None
    perms_txt = format_perms(missing, lang=lang)
    if str(lang or "es").lower().startswith("es"):
        return (
            f"No tengo permisos suficientes para **{action_label}**.\n"
            f"Permisos faltantes del bot: {perms_txt}."
        )
    return (
        f"I don't have enough permissions to **{action_label}**.\n"
        f"Missing bot permissions: {perms_txt}."
    )
