import asyncio
import inspect
import io
import logging
import re
import time
from typing import Literal

import discord
from discord import app_commands

from . import (
    ai_tools,
    alerts_feeds,
    byok,
    cards,
    community,
    extras,
    help_ui,
    i18n,
    i18n_runtime,
    info_snipe,
    media_fx,
    memory,
    mimic,
    mod_audit,
    modules,
    prompts,
    ranking,
    roleplay,
    screenshot,
    security,
    steal,
    vision,
    voice_live,
    webhook,
)
from . import images as imaging
from . import (
    perms as perm_utils,
)
from . import phoney as phoney_mod
from .config import ADMIN_GUILD
from .db import Denied
from .icons import icon_url, model_emoji
from .llm import ProviderError
from .present import ACCENT, card, close_unbalanced_fences, format_for_discord
from .progress import CancelResponseView, ProgressDisplay
from .rpg import normalize_rpg_tier
from .rpg.eco_commands import register_eco_shop_commands
from .rpg.pet_play_commands import register_pet_play_commands

log = logging.getLogger(__name__)
NOTE_LABELS = {
    "web": "SearXNG",
    "noticias": "API Google News",
    "wikipedia": "API Wikipedia",
    "arxiv": "API arXiv",
    "cripto": "API Binance",
    "anime": "API AniList",
    "lectura": "API r.jina.ai",
    "imagen": "visión NVIDIA",
    "imagen generada": "imagen NVIDIA FLUX-3",
    "imagen editada": "edición NVIDIA",
    "gráfica": "gráfica",
    "tavily": "API Tavily",
    "imagenes web": "API imágenes web",
    "python local": "Python local",
    "youtube": "YouTube",
    "github": "API GitHub",
    "finanzas": "API Yahoo Finance / Stooq",
    "futbol": "API football-data.org",
    "comunidad": "HN/Reddit",
    "clima": "Open-Meteo",
    "mapa": "API Mapas",
    "inkamaps": "API InkaMaps",
    "documento": "Documento",
    "archivo": "Entregable",
    "verificado": "Doble verificación",
    "hilo": "Hilo /agent",
    "modo medium": "Agente medium",
    "modo high": "Agente high",
    "moderación OpenAI": "API OpenAI Moderation",
    "compactado": "DM compactado",
    "deep web": "API Onion",
}
NO_MENTIONS = discord.AllowedMentions.none()


def _is_private_dm(channel, guild_id) -> bool:
    if guild_id is not None:
        return False
    if isinstance(channel, discord.GroupChannel):
        return False
    if getattr(getattr(channel, "type", None), "name", "") == "group":
        return False
    return True


def _check_prefix(icons):
    chk = (icons or {}).get("check")
    return f"{chk} " if chk else ""


def _vip_badge(model, icons):
    if not getattr(model, "premium", False):
        return ""
    vip = (icons or {}).get("vip")
    return f" {vip}" if vip else " [VIP]"


def model_card(model, icons, *, title=None, extra_note="", confirmed=False):
    emoji = model_emoji(model, icons)
    tag = " · lista blanca" if model.restricted else ""
    dname = model.display_name() if hasattr(model, "display_name") else model.label
    vip = _vip_badge(model, icons)
    chk = _check_prefix(icons) if confirmed else ""
    description = (
        f"{chk}"
        + (f"{emoji} **{dname}**{vip}{tag}\n" if emoji else f"**{dname}**{vip}{tag}\n")
        + model.price_label()
        + "\n"
        + model.limits
        + (extra_note or "")
    )
    embed = card(title or dname, description, icon=icon_url(model, icons))
    return embed


_MODEL_CAT_UI: dict[str, dict[str, str]] = {
    "es": {
        "ph_cat": "1. Elige una categoría de modelos…",
        "ph_locked": "2. Elige primero una categoría arriba…",
        "ph_model": "2. Selecciona un modelo…",
        "locked_opt": "Selecciona primero una categoría",
        "standard": "Estándar y gratis",
        "standard_desc": "Modelos rápidos y equilibrados para uso diario",
        "uncensored": "Sin censura (Abliterated)",
        "uncensored_desc": "Modelos sin filtro para consultas libres y roleplay",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 y GPT-6 Luna · exclusivos [PREMIUM]",
        "all": "Todos los modelos",
        "all_desc": "Ver el catálogo completo en una sola lista",
    },
    "en": {
        "ph_cat": "1. Choose a model category…",
        "ph_locked": "2. Pick a category above first…",
        "ph_model": "2. Select a model…",
        "locked_opt": "Select a category first",
        "standard": "Standard & Free",
        "standard_desc": "Fast, balanced models for everyday chat",
        "uncensored": "Uncensored (Abliterated)",
        "uncensored_desc": "Unfiltered models for uncensored chat & roleplay",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 & GPT-6 Luna · [PREMIUM] exclusive",
        "all": "All Models",
        "all_desc": "View the full catalog in one list",
    },
    "fr": {
        "ph_cat": "1. Choisissez une catégorie de modèles…",
        "ph_locked": "2. Choisissez d'abord une catégorie ci-dessus…",
        "ph_model": "2. Sélectionnez un modèle…",
        "locked_opt": "Choisissez d'abord une catégorie",
        "standard": "Standard et gratuit",
        "standard_desc": "Modèles rapides et équilibrés au quotidien",
        "uncensored": "Sans censure (Abliterated)",
        "uncensored_desc": "Modèles sans filtre pour échanges libres et roleplay",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 et GPT-6 Luna · exclusifs [PREMIUM]",
        "all": "Tous les modèles",
        "all_desc": "Afficher tout le catalogue dans une seule liste",
    },
    "zh": {
        "ph_cat": "1. 请先选择模型分类…",
        "ph_locked": "2. 请先在上方选择分类…",
        "ph_model": "2. 选择模型…",
        "locked_opt": "请先选择分类",
        "standard": "标准与免费",
        "standard_desc": "适合日常对话的快速均衡模型",
        "uncensored": "无审查 (Abliterated)",
        "uncensored_desc": "适合自由对话与角色扮演的无过滤模型",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 与 GPT-6 Luna · [PREMIUM] 专属",
        "all": "全部模型",
        "all_desc": "在一个列表中查看所有可用模型",
    },
    "ja": {
        "ph_cat": "1. モデルカテゴリを選択…",
        "ph_locked": "2. 先に上のカテゴリを選んでください…",
        "ph_model": "2. モデルを選択…",
        "locked_opt": "先にカテゴリを選択",
        "standard": "標準・無料",
        "standard_desc": "普段使い向けの高速でバランスの良いモデル",
        "uncensored": "無検閲 (Abliterated)",
        "uncensored_desc": "自由な会話やロールプレイ向けの無検閲モデル",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5・GPT-6 Luna（[PREMIUM] 限定）",
        "all": "すべてのモデル",
        "all_desc": "全モデルを一覧で表示",
    },
    "pt": {
        "ph_cat": "1. Escolha uma categoria de modelos…",
        "ph_locked": "2. Escolha primeiro uma categoria acima…",
        "ph_model": "2. Selecione um modelo…",
        "locked_opt": "Selecione uma categoria primeiro",
        "standard": "Padrão e grátis",
        "standard_desc": "Modelos rápidos e equilibrados para o dia a dia",
        "uncensored": "Sem censura (Abliterated)",
        "uncensored_desc": "Modelos sem filtro para chat livre e roleplay",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 e GPT-6 Luna · exclusivos [PREMIUM]",
        "all": "Todos os modelos",
        "all_desc": "Ver todo o catálogo em uma única lista",
    },
    "de": {
        "ph_cat": "1. Modellkategorie wählen…",
        "ph_locked": "2. Zuerst oben eine Kategorie wählen…",
        "ph_model": "2. Modell auswählen…",
        "locked_opt": "Zuerst eine Kategorie wählen",
        "standard": "Standard & Kostenlos",
        "standard_desc": "Schnelle, ausgewogene Modelle für den Alltag",
        "uncensored": "Unzensiert (Abliterated)",
        "uncensored_desc": "Ungefilterte Modelle für freien Chat & Roleplay",
        "premium": "Frontier [PREMIUM]",
        "premium_desc": "Claude Haiku 5.5 & GPT-6 Luna · exklusiv [PREMIUM]",
        "all": "Alle Modelle",
        "all_desc": "Gesamten Katalog in einer Liste anzeigen",
    },
}


def _mcat_ui(lang: str, key: str) -> str:
    code = i18n.normalize_lang(lang)
    tbl = _MODEL_CAT_UI.get(code) or _MODEL_CAT_UI["es"]
    return tbl.get(key) or _MODEL_CAT_UI["es"].get(key, key)


def _visible_models_for_user(service, uid: int, *, guild_id: int | None = None) -> list:
    paid = (
        service.is_paid(uid, guild_id=guild_id)
        if hasattr(service, "is_paid")
        else service.is_premium(uid)
    )
    whitelisted = service.store.authorized(uid) or paid
    return [
        m
        for m in service.catalog.allowed(premium=True)
        if not m.restricted or whitelisted
    ]


def _categorize_models(models: list) -> dict[str, list]:
    standard = [m for m in models if not getattr(m, "uncensored", False) and not getattr(m, "premium", False)]
    uncensored = [m for m in models if getattr(m, "uncensored", False)]
    prem_std = [m for m in models if getattr(m, "premium", False) and not getattr(m, "uncensored", False)]
    groups: dict[str, list] = {}
    if standard:
        groups["standard"] = standard
    if prem_std:
        groups["premium"] = prem_std
    if uncensored:
        groups["uncensored"] = uncensored
    groups["all"] = list(models)
    return groups


def _active_byok_card_info(service, uid: int) -> dict[str, str] | None:
    if not hasattr(service, "byok"):
        return None
    creds = service.byok.get_credentials(uid, active_only=True)
    if creds is None:
        return None
    return {
        "model_id": creds.model_id,
        "provider": creds.provider_label,
        "key_hint": creds.key_hint,
    }


async def _fetch_avatar_bytes(user) -> bytes | None:
    avatar = getattr(user, "display_avatar", None)
    if avatar is None:
        return None
    try:
        sized = avatar.with_size(128) if callable(getattr(avatar, "with_size", None)) else avatar
        reader = getattr(sized, "read", None)
        if callable(reader):
            raw = await asyncio.wait_for(reader(), timeout=3.0)
            if isinstance(raw, (bytes, bytearray)) and raw:
                return bytes(raw)
    except Exception:
        pass
    return None


async def build_model_picker(service, uid, icons, *, lang="es", onboarding=False, guild_id=None):
    """Construye `(embed, card_file | None, ModelView)` en tarjeta PNG minimalista + 2 dropdowns."""
    models = _visible_models_for_user(service, uid, guild_id=guild_id)
    if not models:
        return None, None, None
    code = i18n.normalize_lang(lang)
    cur_key = None
    try:
        current, _ = service.selected(uid, guild_id=guild_id)
        cur_key = getattr(current, "key", None)
    except Denied:
        pass
    byok_info = _active_byok_card_info(service, uid)
    embed = discord.Embed(color=ACCENT)
    card_file = None
    try:
        png = await asyncio.to_thread(
            cards.render_models_card,
            models,
            lang=code,
            category_key="all",
            selected_key=cur_key,
            byok_info=byok_info,
            onboarding=onboarding,
            step=1,
        )
        card_file = discord.File(io.BytesIO(png), filename="modelos.png")
        embed.set_image(url="attachment://modelos.png")
    except Exception:
        log.warning("models_card_render_failed", exc_info=True)
        embed = card(
            i18n.t(code, "onboard_title" if onboarding else "choose_model_title"),
            i18n.t(code, "onboard_desc" if onboarding else "choose_model_desc"),
        )
    view = ModelView(service, uid, icons, lang=code, onboarding=onboarding, guild_id=guild_id)
    return embed, card_file, view


async def respond(interaction, text, *, title=None, private=False, embed=None, **kwargs):
    """Replies without embeds unless an embed is explicitly provided."""
    if embed:
        await interaction.response.send_message(
            embed=embed, ephemeral=private, allowed_mentions=NO_MENTIONS, **kwargs
        )
        return
    await interaction.response.send_message(
        text, ephemeral=private, allowed_mentions=NO_MENTIONS, **kwargs
    )


class AdminTree(app_commands.CommandTree):
    """Árbol de comandos dedicado a `Null Admin`: solo accesible para administradores del bot."""

    def __init__(self, client):
        super().__init__(
            client,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )

    async def interaction_check(self, interaction):
        config = self.client.service.config
        if config.is_admin(getattr(interaction.user, "id", 0)):
            return True
        await respond(
            interaction,
            "Solo los administradores de Null pueden usar este bot.",
            private=True,
        )
        return False

    async def on_error(self, interaction, error):
        log.warning("admin_command_error type=%s", type(error).__name__)
        text = "No se pudo completar el comando de administración."
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(
                    content=text, embed=None, attachments=[], view=None, allowed_mentions=NO_MENTIONS
                )
            else:
                await respond(interaction, text, private=True)
        except discord.HTTPException:
            pass


def _resolve_interaction_lang(client, interaction) -> str:
    """Resuelve el idioma activo configurado para la interacción (`es` por defecto)."""
    service = getattr(client, "service", None)
    store = getattr(service, "store", None)
    guild_lang_fn = getattr(store, "guild_language", None)
    if callable(guild_lang_fn):
        try:
            raw = guild_lang_fn(getattr(interaction, "guild_id", None))
            if isinstance(raw, str):
                return i18n_runtime.normalize_lang(raw)
        except Exception:
            pass
    return "es"


class AuthorizedTree(app_commands.CommandTree):
    def __init__(self, client):
        super().__init__(
            client,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )

    ADMIN_COMMANDS = {"activar", "permitir", "quitar", "banear", "desbanear"}

    async def interaction_check(self, interaction):
        config = self.client.service.config
        ctx = getattr(interaction, "context", None)
        is_private_or_dm = interaction.guild_id is None or bool(
            getattr(ctx, "dm_channel", False) or getattr(ctx, "private_channel", False)
        )
        is_user_app = bool(
            callable(getattr(interaction, "is_user_integration", None))
            and interaction.is_user_integration()
            and not (
                callable(getattr(interaction, "is_guild_integration", None))
                and interaction.is_guild_integration()
            )
        )
        command = getattr(interaction, "command", None)
        name = getattr(command, "qualified_name", "") or ""
        is_admin_cmd = name.startswith("admin") or name in self.ADMIN_COMMANDS
        if (
            ((is_private_or_dm or is_user_app) and not is_admin_cmd)
            or config.guild_ok(interaction.guild_id)
            or (interaction.guild_id == ADMIN_GUILD and is_admin_cmd)
        ):
            lang = _resolve_interaction_lang(self.client, interaction)
            i18n_runtime.wrap_interaction_for_lang(interaction, lang)
            if interaction.guild_id is not None and not is_private_or_dm and not is_user_app and not is_admin_cmd:
                mod_key = modules.module_for_command(name)
                store_ref = getattr(getattr(self.client, "service", None), "store", None)
                mod_fn = getattr(store_ref, "is_guild_module_enabled", None)
                if mod_key and callable(mod_fn) and not mod_fn(interaction.guild_id, mod_key):
                    await interaction.response.send_message(
                        modules.disabled_module_message(mod_key),
                        ephemeral=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                    return False
            return True
        allowed = (
            "cualquier servidor"
            if "*" in config.allowed_guilds
            else (", ".join(str(g) for g in config.allowed_guilds) or "este servidor")
        )
        lang = _resolve_interaction_lang(self.client, interaction)
        await interaction.response.send_message(
            i18n.t(lang, "guild_not_allowed", allowed=allowed),
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def on_error(self, interaction, error):
        log.warning("command_error type=%s", type(error).__name__)
        lang = _resolve_interaction_lang(self.client, interaction)
        i18n_runtime.wrap_interaction_for_lang(interaction, lang)
        is_perm_error = isinstance(
            error,
            (
                app_commands.MissingPermissions,
                app_commands.BotMissingPermissions,
                app_commands.CheckFailure,
            ),
        )
        if isinstance(error, app_commands.MissingPermissions):
            missing = getattr(error, "missing_permissions", None) or ()
            perms_txt = perm_utils.format_perms(missing, lang=lang)
            text = (
                f"No tienes permisos suficientes para usar este comando. Permisos requeridos: {perms_txt}."
                if perms_txt
                else "No tienes permisos suficientes para usar este comando."
            )
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = getattr(error, "missing_permissions", None) or ()
            perms_txt = perm_utils.format_perms(missing, lang=lang)
            text = (
                f"No tengo permisos suficientes para ejecutar este comando. Permisos faltantes: {perms_txt}."
                if perms_txt
                else "No tengo permisos suficientes para ejecutar este comando."
            )
        elif isinstance(error, app_commands.CheckFailure):
            text = "No tienes permisos para usar este comando."
        else:
            text = i18n.t(lang, "command_error")
        try:
            if interaction.response.is_done():
                if is_perm_error:
                    followup = getattr(interaction, "followup", None)
                    send_fn = getattr(followup, "send", None) if followup is not None else None
                    if callable(send_fn):
                        await send_fn(text, ephemeral=True, allowed_mentions=NO_MENTIONS)
                        return
                await interaction.edit_original_response(
                    content=text, embed=None, attachments=[], view=None, allowed_mentions=NO_MENTIONS
                )
            else:
                await respond(interaction, text, private=is_perm_error)
        except discord.HTTPException:
            pass


class ModelCategorySelect(discord.ui.Select):
    """Paso 1 de `/modelo`: elige la categoría y desbloquea el selector de modelos."""

    def __init__(self, groups: dict[str, list], *, lang: str = "es", selected_category: str | None = None):
        self.lang = i18n.normalize_lang(lang)
        options: list[discord.SelectOption] = []
        for cat_key, cat_models in groups.items():
            lbl = f"{_mcat_ui(self.lang, cat_key)} ({len(cat_models)})"
            options.append(
                discord.SelectOption(
                    label=lbl[:100],
                    value=cat_key,
                    description=_mcat_ui(self.lang, f"{cat_key}_desc")[:100],
                    default=(selected_category == cat_key),
                )
            )
        super().__init__(
            placeholder=_mcat_ui(self.lang, "ph_cat")[:150],
            options=options[:25],
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        if not isinstance(view, ModelView):
            return
        chosen = self.values[0]
        await view.select_category(interaction, chosen)


class ModelSelect(discord.ui.Select):
    """Paso 2 de `/modelo`: bloqueado hasta elegir categoría en el primer desplegable."""

    def __init__(
        self,
        service,
        uid,
        icons,
        *,
        lang="es",
        onboarding=False,
        category: str | None = None,
        models_subset: list | None = None,
        guild_id: int | None = None,
    ):
        self.service, self.icons = service, icons
        self.lang = i18n.normalize_lang(lang)
        self.onboarding = onboarding
        self.category = category
        self.guild_id = guild_id

        if category is None or not models_subset:
            super().__init__(
                placeholder=_mcat_ui(self.lang, "ph_locked")[:150],
                options=[
                    discord.SelectOption(
                        label=_mcat_ui(self.lang, "locked_opt")[:100],
                        value="__locked__",
                    )
                ],
                disabled=True,
                row=1,
            )
            return

        is_paid = (
            service.is_paid(uid, guild_id=guild_id)
            if hasattr(service, "is_paid")
            else service.is_premium(uid)
        )
        can_sel = getattr(service, "can_select_model", None)
        selectable = [
            m
            for m in models_subset
            if (can_sel(uid, m, guild_id=guild_id) if callable(can_sel) else (not m.premium or is_paid))
        ] or list(models_subset)
        options = []
        for m in selectable[:25]:
            base_lbl = m.display_name() if hasattr(m, "display_name") else m.label
            if m.premium:
                base_lbl = f"{base_lbl} [VIP]"
            options.append(
                discord.SelectOption(
                    label=base_lbl[:100],
                    value=m.key,
                    description=cards._model_price_localized(m, self.lang)[:100],
                    emoji=model_emoji(m, icons),
                )
            )
        super().__init__(
            placeholder=_mcat_ui(self.lang, "ph_model")[:150],
            options=options,
            disabled=False,
            row=1,
        )

    async def callback(self, interaction):
        s = self.service
        lang = s.store.guild_language(getattr(interaction, "guild_id", None)) or self.lang
        val = self.values[0]
        if val == "__locked__":
            await respond(interaction, _mcat_ui(lang, "ph_locked"), private=True)
            return
        model = s.catalog.get(val)
        await _apply_model_selection(
            interaction,
            s,
            self.icons,
            model,
            lang=lang,
            onboarding=self.onboarding,
            view=self.view,
            ephemeral=True,
            is_select_callback=True,
        )


def _resolve_model_query(models: list, query: str):
    """Resuelve un nombre, alias o ID de modelo (case-insensitive, exacto o parcial)."""
    raw = str(query or "").strip()
    if not raw:
        return None
    q = raw.casefold()
    q_norm = re.sub(r"\s+", " ", q)
    # 1) Exact match on key, id, label, or display_name
    for m in models:
        disp = m.display_name() if hasattr(m, "display_name") else m.label
        for cand in (m.key, m.id, m.label, disp):
            if str(cand or "").casefold() == q_norm:
                return m
    # 2) Substring match on label/display_name/id/key (prefer shortest matching label)
    matches = []
    for m in models:
        disp = m.display_name() if hasattr(m, "display_name") else m.label
        hay = " ".join((str(m.key), str(m.id), str(m.label), str(disp))).casefold()
        if q_norm in hay:
            matches.append((len(str(disp)), m))
    if not matches:
        tokens = [t for t in q_norm.split() if t]
        if tokens:
            for m in models:
                disp = m.display_name() if hasattr(m, "display_name") else m.label
                hay = " ".join((str(m.key), str(m.id), str(m.label), str(disp))).casefold()
                if all(t in hay for t in tokens):
                    matches.append((len(str(disp)), m))
    if matches:
        matches.sort(key=lambda item: item[0])
        return matches[0][1]
    return None


async def _apply_model_selection(
    interaction: discord.Interaction,
    service,
    icons,
    model,
    *,
    lang: str,
    onboarding: bool = False,
    view: discord.ui.View | None = None,
    ephemeral: bool = True,
    is_select_callback: bool = False,
) -> bool:
    uid = interaction.user.id
    gid = getattr(interaction, "guild_id", None)
    is_paid = service.is_paid(uid, guild_id=gid) if hasattr(service, "is_paid") else service.is_premium(uid)
    whitelisted = service.store.authorized(uid) or is_paid
    if not model or (model.restricted and not whitelisted):
        await respond(interaction, i18n.t(lang, "model_unavailable"), private=True)
        return False
    can_sel = getattr(service, "can_select_model", None)
    allowed_model = can_sel(uid, model, guild_id=gid) if callable(can_sel) else (not model.premium or is_paid)
    if model.premium and not allowed_model:
        await respond(interaction, i18n.t(lang, "model_premium_only"), private=True)
        return False
    if getattr(model, "uncensored", False):
        abl_msg = service.abliterated_banned_message(uid)
        if abl_msg:
            await respond(interaction, abl_msg, private=True)
            return False
        allow_unc = getattr(service, "is_uncensored_allowed", None)
        if gid is not None and callable(allow_unc) and not allow_unc(gid):
            deny_fn = getattr(service, "guild_uncensored_denied_message", None)
            deny_msg = (
                deny_fn(lang)
                if callable(deny_fn)
                else "Los modelos sin censura están desactivados en este servidor. Un administrador puede activarlos con `/setup uncensored`, o puedes usarlos en DM."
            )
            await respond(interaction, deny_msg, private=True)
            return False
    service.store.set_user(uid, model_id=model.key)
    service.store.mark_model_onboarded(uid)
    if not model.uncensored and service.store.user(uid)["tone"] == "jodedor":
        service.store.set_user(uid, tone="serio")

    deferred = _can_defer(interaction)
    if deferred:
        if is_select_callback:
            await interaction.response.defer()
        else:
            await interaction.response.defer(thinking=True, ephemeral=ephemeral)
    embed = discord.Embed(color=ACCENT)
    detail_file = None
    try:
        detail_png = await asyncio.to_thread(
            cards.render_model_confirmed_card,
            model,
            lang=lang,
            onboarding=onboarding,
        )
        detail_file = discord.File(io.BytesIO(detail_png), filename="modelo-guardado.png")
        embed.set_image(url="attachment://modelo-guardado.png")
    except Exception:
        extra_note = i18n.t(lang, "onboard_saved_hint") if onboarding else ""
        embed = model_card(
            model,
            icons,
            title=i18n.t(lang, "model_saved"),
            extra_note=extra_note,
            confirmed=True,
        )
    try:
        if is_select_callback:
            edit_fn = interaction.edit_original_response if deferred else interaction.response.edit_message
            await edit_fn(
                content=None,
                embed=embed,
                attachments=[detail_file] if detail_file is not None else [],
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
        elif deferred:
            kw = {"embed": embed, "allowed_mentions": NO_MENTIONS}
            if detail_file is not None:
                kw["attachments"] = [detail_file]
            await interaction.edit_original_response(**kw)
        elif detail_file is not None:
            await interaction.response.send_message(
                embed=embed,
                file=detail_file,
                ephemeral=ephemeral,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await respond(interaction, "", embed=embed, private=ephemeral)
    finally:
        if detail_file is not None:
            detail_file.close()
    return True


class ModelView(discord.ui.View):
    """Vista en 2 pasos para `/modelo`: 1) Categoría -> 2) Modelo (bloqueado inicialmente)."""

    def __init__(
        self,
        service,
        uid,
        icons,
        *,
        lang="es",
        onboarding=False,
        category: str | None = None,
        guild_id: int | None = None,
    ):
        super().__init__(timeout=180)
        self.service = service
        self.uid = uid
        self.icons = icons
        self.lang = i18n.normalize_lang(lang)
        self.onboarding = onboarding
        self.category = category
        self.guild_id = guild_id
        self.category_select: ModelCategorySelect | None = None
        self.model_select: ModelSelect | None = None
        self._rebuild()

    def _rebuild(self) -> None:
        self.clear_items()
        models = _visible_models_for_user(self.service, self.uid, guild_id=self.guild_id)
        if not models:
            return
        groups = _categorize_models(models)
        subset = groups.get(self.category) if self.category else None
        self.category_select = ModelCategorySelect(groups, lang=self.lang, selected_category=self.category)
        self.model_select = ModelSelect(
            self.service,
            self.uid,
            self.icons,
            lang=self.lang,
            onboarding=self.onboarding,
            category=self.category if subset else None,
            models_subset=subset,
            guild_id=self.guild_id,
        )
        self.add_item(self.category_select)
        self.add_item(self.model_select)

    async def select_category(self, interaction: discord.Interaction, category_key: str) -> None:
        gid = getattr(interaction, "guild_id", None)
        if gid is not None:
            self.guild_id = gid
        lang = self.service.store.guild_language(self.guild_id) or self.lang
        self.lang = i18n.normalize_lang(lang)
        models = _visible_models_for_user(self.service, self.uid, guild_id=self.guild_id)
        groups = _categorize_models(models)
        if category_key not in groups:
            category_key = "all"
        self.category = category_key
        self._rebuild()

        cur_key = None
        try:
            current, _ = self.service.selected(self.uid, guild_id=self.guild_id)
            cur_key = getattr(current, "key", None)
        except Denied:
            pass
        byok_info = _active_byok_card_info(self.service, self.uid)
        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer()
        embed = discord.Embed(color=ACCENT)
        card_file = None
        try:
            png = await asyncio.to_thread(
                cards.render_models_card,
                groups[category_key],
                lang=self.lang,
                category_key=category_key,
                selected_key=cur_key,
                byok_info=byok_info,
                onboarding=self.onboarding,
                step=2,
            )
            card_file = discord.File(io.BytesIO(png), filename="modelos.png")
            embed.set_image(url="attachment://modelos.png")
        except Exception:
            log.warning("models_category_card_failed", exc_info=True)
            embed = card(i18n.t(self.lang, "choose_model_title"), _mcat_ui(self.lang, category_key))
        try:
            edit_fn = interaction.edit_original_response if deferred else interaction.response.edit_message
            await edit_fn(
                content=None,
                embed=embed,
                attachments=[card_file] if card_file is not None else [],
                view=self,
                allowed_mentions=NO_MENTIONS,
            )
        finally:
            if card_file is not None:
                card_file.close()

    async def interaction_check(self, interaction):
        if interaction.user.id == self.uid:
            return True
        await respond(
            interaction,
            i18n.t(self.lang, "menu_other_user"),
            private=True,
        )
        return False


class AgentConfirmView(discord.ui.View):
    """Confirmación Sí/Cancelar antes de gastar una Agentic quota."""

    def __init__(self, run, *, uid, timeout=180):
        super().__init__(timeout=timeout)
        self.run, self.uid = run, uid

    async def interaction_check(self, interaction):
        if interaction.user.id == self.uid:
            return True
        await respond(interaction, "Esta confirmación es de otro usuario.", private=True)
        return False

    def _disable(self):
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Sí", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction, button):
        self._disable()
        await interaction.response.edit_message(
            content="Modo agent confirmado. Investigando…", view=self, allowed_mentions=NO_MENTIONS
        )
        self.stop()
        await self.run(interaction)

    @discord.ui.button(label="Cancelar", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def cancel(self, interaction, button):
        self._disable()
        await interaction.response.edit_message(
            content="Modo agent cancelado. No se ha gastado ninguna Agentic quota.",
            view=self,
            allowed_mentions=NO_MENTIONS,
        )
        self.stop()


def _msg_id(msg) -> int:
    mid = getattr(msg, "id", None)
    return int(mid) if isinstance(mid, int) and mid > 0 else 0


async def _safe_delete_message(msg) -> bool:
    if msg is None or not callable(getattr(msg, "delete", None)):
        return False
    try:
        await msg.delete()
        return True
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        return False


def _can_delete_response(interaction, service, owner_uid: int) -> bool:
    actor = getattr(getattr(interaction, "user", None), "id", None)
    if actor is None:
        return False
    if int(actor) == int(owner_uid):
        return True
    if service is not None and service.config.is_admin(actor):
        return True
    perms = getattr(interaction.user, "guild_permissions", None)
    if perms is not None and bool(getattr(perms, "manage_messages", False)):
        return True
    return False


async def handle_delete_interaction(
    interaction,
    service,
    *,
    owner_uid: int,
    user_message=None,
    user_msg_id: int = 0,
    extra_messages=None,
    extra_msg_ids=(),
):
    lang = (
        service.store.guild_language(getattr(interaction, "guild_id", None))
        if service is not None
        else "es"
    )
    if not _can_delete_response(interaction, service, owner_uid):
        await respond(interaction, i18n.t(lang, "delete_not_allowed"), private=True)
        return
    msg = getattr(interaction, "message", None)
    flags = getattr(msg, "flags", None)
    is_ephemeral = bool(flags and getattr(flags, "ephemeral", False))
    if is_ephemeral:
        try:
            await interaction.response.edit_message(
                content=i18n.t(lang, "delete_ephemeral_done"),
                embed=None,
                attachments=[],
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
        except discord.HTTPException:
            pass
        return
    try:
        resp = getattr(interaction, "response", None)
        if resp is not None and callable(getattr(resp, "defer", None)) and not resp.is_done():
            await resp.defer()
    except discord.HTTPException:
        pass
    seen_ids: set[int] = set()
    to_delete = []
    if msg is not None:
        to_delete.append(msg)
    for extra in extra_messages or ():
        if extra is not None:
            to_delete.append(extra)
    if user_message is not None:
        to_delete.append(user_message)
    deleted_primary = False
    for m in to_delete:
        mid = _msg_id(m)
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        ok = await _safe_delete_message(m)
        if m is msg:
            deleted_primary = ok
    channel = getattr(interaction, "channel", None)
    fetch_fn = getattr(channel, "fetch_message", None)
    if channel is not None and callable(fetch_fn):
        ids_to_fetch = list(extra_msg_ids or ())
        if user_msg_id:
            ids_to_fetch.append(int(user_msg_id))
        for target_id in ids_to_fetch:
            if not target_id or target_id in seen_ids:
                continue
            seen_ids.add(target_id)
            try:
                fetched = await fetch_fn(int(target_id))
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                fetched = None
            if fetched is not None:
                await _safe_delete_message(fetched)
    if msg is not None and not deleted_primary:
        edit_orig = getattr(interaction, "edit_original_response", None)
        if callable(edit_orig):
            try:
                await edit_orig(
                    content=i18n.t(lang, "delete_ephemeral_done"),
                    embed=None,
                    attachments=[],
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass


class DeleteResponseButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"exp_del:(?P<uid>\d+):(?P<user_msg_id>\d+)(?::(?P<extra>[0-9,]+))?",
):
    """Botón persistente con icono de papelera para borrar respuesta del bot + prompt del usuario."""

    def __init__(
        self,
        uid: int,
        *,
        user_msg_id: int = 0,
        extra_ids: tuple[int, ...] = (),
        emoji=None,
        service=None,
        user_message=None,
        extra_messages=None,
    ):
        self.uid = int(uid)
        self.user_msg_id = int(user_msg_id or 0)
        self.extra_ids = tuple(int(x) for x in extra_ids if int(x) > 0)
        self.service = service
        self.user_message = user_message
        self.extra_messages = list(extra_messages or [])
        base = f"exp_del:{self.uid}:{self.user_msg_id}"
        if self.extra_ids:
            suffix = ""
            for eid in self.extra_ids:
                part = f"{',' if suffix else ':'}{eid}"
                if len(base) + len(suffix) + len(part) <= 100:
                    suffix += part
            base += suffix
        super().__init__(
            discord.ui.Button(
                style=discord.ButtonStyle.secondary,
                emoji=emoji or "🗑️",
                custom_id=base,
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        uid = int(match.group("uid"))
        user_msg_id = int(match.group("user_msg_id"))
        raw_extra = match.group("extra") or ""
        extra_ids = tuple(int(x) for x in raw_extra.split(",") if x.isdigit())
        client = getattr(interaction, "client", None)
        service = getattr(client, "service", None)
        return cls(
            uid,
            user_msg_id=user_msg_id,
            extra_ids=extra_ids,
            emoji=getattr(item, "emoji", None) or "🗑️",
            service=service,
        )

    async def callback(self, interaction: discord.Interaction):
        service = self.service or getattr(getattr(interaction, "client", None), "service", None)
        await handle_delete_interaction(
            interaction,
            service,
            owner_uid=self.uid,
            user_message=self.user_message,
            user_msg_id=self.user_msg_id,
            extra_messages=self.extra_messages,
            extra_msg_ids=self.extra_ids,
        )


class CreateThreadButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"exp_thread:(?P<uid>\d+)",
):
    """Botón persistente con icono de ovillo (yarn) para crear un hilo de conversación ([PREMIUM])."""

    def __init__(self, uid: int, *, emoji=None, service=None, icons=None):
        self.uid = int(uid)
        self.service = service
        self.icons = icons
        super().__init__(
            discord.ui.Button(
                style=discord.ButtonStyle.secondary,
                emoji=emoji or "🧶",
                custom_id=f"exp_thread:{self.uid}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ):
        uid = int(match.group("uid"))
        client = getattr(interaction, "client", None)
        return cls(
            uid,
            emoji=getattr(item, "emoji", None) or "🧶",
            service=getattr(client, "service", None),
            icons=getattr(client, "icons", None),
        )

    async def callback(self, interaction: discord.Interaction):
        client = getattr(interaction, "client", None)
        service = self.service or getattr(client, "service", None)
        icons = self.icons if self.icons is not None else getattr(client, "icons", None)
        await handle_create_thread_interaction(
            interaction, service, owner_uid=self.uid, icons=icons
        )


def _thread_title_from_text(text: str) -> str:
    cleaned = strip_trailing_footer(text or "")
    for line in cleaned.splitlines():
        s = re.sub(r"[#*_`~>\[\]]+", "", line).strip()
        if len(s) >= 3:
            return (" ".join(s.split()))[:90]
    return "Conversación"


async def handle_create_thread_interaction(
    interaction, service, *, owner_uid: int, icons=None
):
    gid = getattr(interaction, "guild_id", None)
    lang = service.store.guild_language(gid) if service is not None else "es"
    icons = icons or {}
    vip = icons.get("vip")
    vip_prefix = f"{vip} " if vip else ""
    actor = getattr(getattr(interaction, "user", None), "id", None)
    can_thread_tier = (
        service.is_paid(actor, guild_id=gid)
        if (service is not None and actor is not None and hasattr(service, "is_paid"))
        else (service is not None and actor is not None and service.is_premium(actor))
    )
    if not can_thread_tier:
        await respond(
            interaction,
            i18n.t(lang, "thread_premium_only", vip=vip_prefix),
            private=True,
        )
        return
    msg = getattr(interaction, "message", None)
    channel = getattr(interaction, "channel", None)
    flags = getattr(msg, "flags", None)
    is_ephemeral = bool(flags and getattr(flags, "ephemeral", False))
    in_thread = isinstance(channel, discord.Thread) or getattr(
        getattr(channel, "type", None), "name", ""
    ) in ("public_thread", "private_thread", "news_thread")
    if (
        gid is None
        or msg is None
        or is_ephemeral
        or in_thread
        or not callable(getattr(msg, "create_thread", None))
    ):
        await respond(interaction, i18n.t(lang, "thread_not_supported"), private=True)
        return
    existing_thread = getattr(msg, "thread", None)
    if existing_thread is not None:
        mention = getattr(existing_thread, "mention", f"<#{getattr(existing_thread, 'id', 0)}>")
        await respond(
            interaction,
            i18n.t(lang, "thread_already_exists", mention=mention),
            private=True,
        )
        return
    guild = getattr(interaction, "guild", None) or getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    if me is not None and callable(getattr(channel, "permissions_for", None)):
        perms = channel.permissions_for(me)
        if not getattr(perms, "create_public_threads", True):
            await respond(interaction, i18n.t(lang, "thread_no_permission"), private=True)
            return
    seed_user = ""
    ref = getattr(msg, "reference", None)
    if ref and getattr(ref, "message_id", None) and callable(getattr(channel, "fetch_message", None)):
        try:
            parent = await channel.fetch_message(ref.message_id)
            seed_user = str(getattr(parent, "content", "") or "").strip()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            seed_user = ""
    seed_assistant = strip_trailing_footer(str(getattr(msg, "content", "") or ""))
    title = _thread_title_from_text(seed_user or seed_assistant)
    try:
        thread = await msg.create_thread(name=title, auto_archive_duration=1440)
    except discord.Forbidden:
        await respond(interaction, i18n.t(lang, "thread_no_permission"), private=True)
        return
    except discord.HTTPException as e:
        if getattr(e, "code", None) == 160004:
            mention = getattr(getattr(msg, "thread", None), "mention", "#hilo")
            await respond(
                interaction,
                i18n.t(lang, "thread_already_exists", mention=mention),
                private=True,
            )
            return
        await respond(interaction, i18n.t(lang, "thread_create_failed"), private=True)
        return
    service.store.save_chat_thread(
        thread.id,
        int(actor),
        title=title,
        seed_user=seed_user,
        seed_assistant=seed_assistant,
    )
    yarn = icons.get("yarn") or "🧶"
    try:
        await thread.send(
            i18n.t(lang, "thread_created_welcome", yarn=yarn),
            allowed_mentions=NO_MENTIONS,
        )
    except discord.HTTPException:
        pass
    mention = getattr(thread, "mention", f"<#{thread.id}>")
    await respond(
        interaction,
        i18n.t(lang, "thread_created_ack", mention=mention),
        private=True,
    )


class ResponseActionsView(discord.ui.View):
    """Acciones de cada respuesta: papelera (todos) + hilo yarn ([VIP]) + `:vip: [RANGO]` desactivado."""

    def __init__(
        self,
        service,
        uid: int,
        icons=None,
        *,
        user_message=None,
        extra_messages=None,
        can_thread: bool = False,
        guild_id: int | None = None,
    ):
        super().__init__(timeout=None)
        icons = icons or {}
        user_msg_id = _msg_id(user_message)
        extra_ids = tuple(_msg_id(m) for m in (extra_messages or ()) if _msg_id(m) > 0)
        self.delete_button = DeleteResponseButton(
            uid,
            user_msg_id=user_msg_id,
            extra_ids=extra_ids,
            emoji=icons.get("trash") or "🗑️",
            service=service,
            user_message=user_message,
            extra_messages=extra_messages,
        )
        self.add_item(self.delete_button)
        self.thread_button = None
        has_vip = False
        vip_label = "[PREMIUM]"
        if service is not None:
            if hasattr(service, "effective_tier") and hasattr(service, "is_paid"):
                _, vip_label = service.effective_tier(uid, guild_id=guild_id)
                has_vip = bool(service.is_paid(uid, guild_id=guild_id))
            else:
                has_vip = bool(service.is_premium(uid))
        if has_vip:
            if can_thread:
                self.thread_button = CreateThreadButton(
                    uid,
                    emoji=icons.get("yarn") or "🧶",
                    service=service,
                    icons=icons,
                )
                self.add_item(self.thread_button)
            vip_emoji = icons.get("vip")
            self.add_item(
                discord.ui.Button(
                    label=vip_label,
                    style=discord.ButtonStyle.secondary,
                    emoji=vip_emoji or None,
                    disabled=True,
                    custom_id=f"exp_vip:{int(uid)}",
                )
            )


def answer_message(
    answer,
    service,
    uid,
    icons=None,
    guild_id=None,
    *,
    lang=None,
    first_model_hint: bool = False,
):
    lang = i18n.normalize_lang(lang or service.store.guild_language(guild_id))
    model = answer.model
    if model is not None:
        if hasattr(service, "effective_tier"):
            eff_tier, _ = service.effective_tier(uid, guild_id=guild_id)
        else:
            eff_tier = "premium" if service.is_premium(uid) else "freemium"
        quota_tier = eff_tier if service.config.is_beta(uid) else "freemium"
        quota, hours = service.config.quota_for(
            guild_id,
            free=model.zero_cost,
            uncensored=model.uncensored,
            tier=quota_tier,
        )
        profile = service.store.profile(
            uid, quota=quota, hours=hours, models=service.catalog.group(model)
        )
    else:
        profile = service.store.profile(uid)
    is_byok_ans = (
        (model is not None and str(getattr(model, "key", "")).startswith("byok/"))
        or any(str(n).startswith("BYOK") for n in (answer.notes or ()))
    )
    if is_byok_ans:
        quota = {
            "es": "BYOK · sin cuota",
            "en": "BYOK · unlimited",
            "fr": "BYOK · sans quota",
            "zh": "BYOK · 不计额度",
            "ja": "BYOK · 制限なし",
            "pt": "BYOK · sem cota",
            "de": "BYOK · ohne Limit",
        }.get(lang, "BYOK · sin cuota")
    else:
        quota = (
            i18n.t(lang, "quota_exempt")
            if profile["exempt"]
            else i18n.t(lang, "quota_remaining", remaining=profile["remaining"], quota=profile["quota"])
        )
    emoji = model_emoji(answer.model, icons or {})
    prefix = f"{emoji} · " if emoji else ""
    deep = ""
    if answer.deep is not None:
        tor = (icons or {}).get("tor")
        deep_txt = i18n.t(lang, "deep_prefix", deep=answer.deep)
        deep = f"{tor} {deep_txt}" if tor else deep_txt
    tok = f"{answer.tokens:,} tok"
    if answer.prompt_tokens or answer.completion_tokens:
        tok += f" ({answer.prompt_tokens:,} in · {answer.completion_tokens:,} out)"
    footer = f"-# {deep}{prefix}{answer.model.label} · {answer.seconds:.1f} s · {tok} · {quota}"
    fb_from = getattr(answer, "fallback_from", None)
    if fb_from:
        fb_icon = f"{emoji} " if emoji else ""
        fb_line = f"-# {fb_icon}" + i18n.t(
            lang, "fallback_notice", original=fb_from, fallback=answer.model.label
        )
        footer = f"{fb_line}\n{footer}"
    allow_unc_fn = getattr(service, "is_uncensored_allowed", None)
    unc_allowed_here = allow_unc_fn(guild_id) if callable(allow_unc_fn) else True
    if answer.model is not None and not getattr(answer.model, "uncensored", False) and unc_allowed_here:
        footer += "\n-# " + i18n.t(lang, "uncensored_hint")
    if first_model_hint:
        footer += "\n-# " + i18n.t(lang, "first_model_hint")
    if answer.notes:
        footer += " · " + " · ".join(i18n.note_label(lang, n) for n in answer.notes)
    return footer


ZWSP = "\u200b"


def sanitize_mentions(text):
    """Deja @everyone, @here y los roles como texto: nunca generan mención."""
    text = re.sub(r"@(everyone|here)\b", lambda m: "@" + ZWSP + m.group(1), text)
    return re.sub(r"<@&(\d+)>", lambda m: f"<@{ZWSP}&{m.group(1)}>", text)


_FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")


def _parse_fence_open(line: str):
    """Return `(marker, lang)` if `line` opens a Markdown code fence, else `None`."""
    m = _FENCE_OPEN_RE.match(line.rstrip("\r"))
    if not m:
        return None
    marker, info = m.group(2), m.group(3)
    if marker[0] == "`" and "`" in info:
        return None
    return marker, info.strip()


def _is_fence_close(line: str, marker: str) -> bool:
    """Return True if `line` closes an open Markdown fence started with `marker`."""
    stripped = line.rstrip("\r").strip(" \t")
    return len(stripped) >= len(marker) and set(stripped) == {marker[0]}


def chunks(text, size=1900):
    """Corta markdown en trozos respetando líneas y bloques de código cercados."""
    if not text:
        return [""]
    if size <= 0:
        return [close_unbalanced_fences(text)]
    if len(text) <= size:
        closed = close_unbalanced_fences(text)
        if len(closed) <= size:
            return [closed]
        text = closed

    lines = text.split("\n")
    out: list[str] = []
    buf = ""
    open_fence: tuple[str, str] | None = None
    buf_has_fence_body = False
    buf_is_reopen_only = False

    def flush_plain():
        nonlocal buf
        piece = buf.rstrip()
        if piece:
            out.append(piece)
        buf = ""

    def flush_fenced(fence: tuple[str, str]):
        nonlocal buf, buf_has_fence_body, buf_is_reopen_only
        marker, lang = fence
        if buf and not buf_is_reopen_only:
            out.append(f"{buf}\n{marker}")
        buf = f"{marker}{lang}"
        buf_has_fence_body = False
        buf_is_reopen_only = True

    def append_long_plain(line: str):
        nonlocal buf
        rem = line
        if buf and len(buf) < size // 2:
            avail = size - len(buf) - 1
            if avail >= 1:
                cut = rem.rfind(" ", 0, avail + 1)
                if cut < avail // 2 or cut == 0:
                    piece = rem[:avail].rstrip()
                    rem = rem[avail:].lstrip(" ")
                else:
                    piece = rem[:cut].rstrip()
                    rem = rem[cut + 1 :].lstrip(" ")
                first = f"{buf}\n{piece}".rstrip()
                if first:
                    out.append(first)
                buf = ""
        elif buf:
            flush_plain()
        while len(rem) > size:
            cut = rem.rfind(" ", 0, size + 1)
            if cut < size // 2 or cut == 0:
                piece = rem[:size].rstrip()
                rem = rem[size:].lstrip(" ")
            else:
                piece = rem[:cut].rstrip()
                rem = rem[cut + 1 :].lstrip(" ")
            if piece:
                out.append(piece)
        if rem:
            buf = rem

    def append_long_fenced(line: str, fence: tuple[str, str]):
        nonlocal buf, buf_has_fence_body, buf_is_reopen_only
        marker, lang = fence
        close_sfx = f"\n{marker}"
        rem = line
        while rem:
            avail = size - len(buf) - 1 - len(close_sfx)
            if len(rem) <= avail:
                buf = f"{buf}\n{rem}"
                buf_has_fence_body = True
                buf_is_reopen_only = False
                break
            if avail < 1:
                flush_fenced(fence)
                avail = size - len(buf) - 1 - len(close_sfx)
                if avail < 1:
                    break
            cut = rem.rfind(" ", 0, avail + 1)
            if cut < avail // 2 or cut == 0:
                piece = rem[:avail]
                rem = rem[avail:]
            else:
                piece = rem[:cut]
                rem = rem[cut + 1 :]
            out.append(f"{buf}\n{piece}{close_sfx}")
            buf = f"{marker}{lang}"
            buf_has_fence_body = False
            buf_is_reopen_only = True

    for idx, line in enumerate(lines):
        if open_fence is None:
            parsed = _parse_fence_open(line) if idx + 1 < len(lines) else None
            if parsed is not None:
                marker, lang = parsed
                close_sfx = f"\n{marker}"
                reopen_lang = (
                    lang if len(marker) + len(lang) + 2 + len(close_sfx) <= size else ""
                )
                reopen_hdr = f"{marker}{reopen_lang}"
                can_manage = (
                    len(line) + 2 + len(close_sfx) <= size
                    and len(reopen_hdr) + 2 + len(close_sfx) <= size
                )
                if can_manage:
                    max_code = size - len(reopen_hdr) - 1 - len(close_sfx)
                    if buf:
                        nxt = lines[idx + 1]
                        if _is_fence_close(nxt, marker):
                            need = len(buf) + 1 + len(line) + 1 + len(nxt)
                        else:
                            first_need = (
                                len(nxt) if 0 < len(nxt) <= max_code else min(40, max_code)
                            )
                            need = len(buf) + 1 + len(line) + 1 + first_need + len(close_sfx)
                        if need > size:
                            flush_plain()
                    buf = f"{buf}\n{line}" if buf else line
                    open_fence = (marker, reopen_lang)
                    buf_has_fence_body = False
                    buf_is_reopen_only = False
                    continue

            if not buf:
                if not line:
                    continue
                if len(line) <= size:
                    buf = line
                else:
                    append_long_plain(line)
            elif len(buf) + 1 + len(line) <= size:
                buf = f"{buf}\n{line}"
            elif len(line) > size:
                append_long_plain(line)
            else:
                flush_plain()
                if line:
                    buf = line
        else:
            marker, _ = open_fence
            close_sfx = f"\n{marker}"
            if _is_fence_close(line, marker):
                if buf_is_reopen_only:
                    buf = ""
                elif len(buf) + 1 + len(line) <= size:
                    buf = f"{buf}\n{line}"
                else:
                    buf = f"{buf}{close_sfx}"
                open_fence = None
                buf_has_fence_body = False
                buf_is_reopen_only = False
                continue

            if buf_is_reopen_only and not line:
                continue

            if len(buf) + 1 + len(line) + len(close_sfx) <= size:
                buf = f"{buf}\n{line}"
                buf_has_fence_body = True
                buf_is_reopen_only = False
            else:
                if buf_has_fence_body:
                    flush_fenced(open_fence)
                    if len(buf) + 1 + len(line) + len(close_sfx) <= size:
                        buf = f"{buf}\n{line}"
                        buf_has_fence_body = True
                        buf_is_reopen_only = False
                        continue
                append_long_fenced(line, open_fence)

    if buf:
        if open_fence is not None:
            if not buf_is_reopen_only:
                out.append(f"{buf}\n{open_fence[0]}")
        else:
            flush_plain()

    return out or [""]


_FAKE_FOOTER_RE = re.compile(
    r"(?:\btok\b|\bmensajes\b|\bmessages\b|dueño sin cuota|owner unlimited|propriétaire illimité|"
    r"sin censura|uncensored|sans censure|`/modelo`|Abliterated|DeepSeek|Qwen)",
    re.I,
)


def strip_trailing_footer(text):
    """Elimina cualquier pie `-#` imitado por el modelo para no duplicar el footer real."""
    lines = str(text or "").rstrip().split("\n")
    while lines:
        tail = lines[-1].strip()
        if not tail:
            lines.pop()
            continue
        if tail.startswith("-#") and _FAKE_FOOTER_RE.search(tail):
            lines.pop()
            continue
        break
    return "\n".join(lines).rstrip()


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in sig.parameters.values()
    )


def _can_defer(interaction) -> bool:
    if getattr(interaction, "_is_prefix", False):
        return False
    return callable(getattr(getattr(interaction, "response", None), "defer", None)) and callable(
        getattr(interaction, "edit_original_response", None)
    )


def _can_create_thread_here(interaction, *, private=False, user_message=None, bot_message=None) -> bool:
    if private:
        return False
    gid = getattr(interaction, "guild_id", None)
    if gid is None:
        return False
    channel = (
        getattr(interaction, "channel", None)
        or getattr(user_message, "channel", None)
        or getattr(bot_message, "channel", None)
    )
    if isinstance(channel, discord.Thread) or getattr(
        getattr(channel, "type", None), "name", ""
    ) in ("public_thread", "private_thread", "news_thread"):
        return False
    guild = getattr(interaction, "guild", None) or getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    if me is not None and callable(getattr(channel, "permissions_for", None)):
        perms = channel.permissions_for(me)
        if not getattr(perms, "create_public_threads", True):
            return False
    return True


async def deliver(
    interaction,
    answer,
    service,
    *,
    private=False,
    icons=None,
    send_more=None,
    user_message=None,
    bot_message=None,
    first_model_hint: bool = False,
):
    text = strip_trailing_footer(answer.text)
    emoji = model_emoji(answer.model, icons or {})
    if emoji:
        text = re.sub(rf"(?:\s*{re.escape(str(emoji))})+\s*$", "", text)
    text = format_for_discord(text, close_open_fences=True)
    parts = [p for p in chunks(sanitize_mentions(text), size=1900) if p and p.strip()] or ["(sin contenido)"]
    footer = answer_message(
        answer,
        service,
        interaction.user.id,
        icons,
        getattr(interaction, "guild_id", None),
        first_model_hint=first_model_hint,
    )[:1990]
    if len(parts[-1]) + len(footer) + 2 > 2000:
        parts.append(footer)
    else:
        parts[-1] = f"{parts[-1]}\n\n{footer}"
    handles = [
        discord.File(io.BytesIO(data), filename=name)
        for name, data in (getattr(answer, "files", None) or [])
    ]
    can_thread = _can_create_thread_here(
        interaction, private=private, user_message=user_message, bot_message=bot_message
    )
    gid = getattr(interaction, "guild_id", None)
    multi_with_view = len(parts) > 1 and send_more is not None and _accepts_kwarg(send_more, "view")
    first_view = (
        None
        if multi_with_view
        else ResponseActionsView(
            service,
            interaction.user.id,
            icons=icons,
            user_message=user_message,
            can_thread=can_thread,
            guild_id=gid,
        )
    )
    first_msg = None
    try:
        first_msg = await interaction.edit_original_response(
            content=parts[0],
            embed=None,
            attachments=handles or [],
            view=first_view,
            allowed_mentions=NO_MENTIONS,
        )
    finally:
        for handle in handles:
            handle.close()
    if first_msg is None:
        first_msg = bot_message
    _store_rec = getattr(getattr(service, "store", None), "record_ai_message", None)
    _ch_id = getattr(getattr(interaction, "channel", None), "id", None) or getattr(
        interaction, "channel_id", 0
    )
    if callable(_store_rec) and first_msg is not None and getattr(first_msg, "id", None):
        try:
            _store_rec(first_msg.id, _ch_id or 0)
        except Exception:
            pass
    if send_more:
        kw = {"allowed_mentions": NO_MENTIONS}
        if _accepts_kwarg(send_more, "ephemeral"):
            kw["ephemeral"] = private
        extra_msgs = [first_msg] if first_msg is not None else []
        for idx, part in enumerate(parts[1:]):
            is_last = idx == len(parts) - 2
            call_kw = dict(kw)
            if multi_with_view and is_last:
                call_kw["view"] = ResponseActionsView(
                    service,
                    interaction.user.id,
                    icons=icons,
                    user_message=user_message,
                    extra_messages=extra_msgs,
                    can_thread=can_thread,
                    guild_id=gid,
                )
            safe_part = part if len(part) <= 2000 else close_unbalanced_fences(part[:1994])[:2000]
            try:
                sent_msg = await send_more(content=safe_part, **call_kw)
            except TypeError:
                if "ephemeral" in call_kw and not private:
                    call_kw.pop("ephemeral")
                    kw.pop("ephemeral", None)
                    sent_msg = await send_more(content=safe_part, **call_kw)
                else:
                    raise
            except discord.HTTPException:
                await asyncio.sleep(0.8)
                sent_msg = await send_more(content=safe_part[:1990], **call_kw)
            if sent_msg is not None and getattr(sent_msg, "id", None) and callable(_store_rec):
                try:
                    _store_rec(sent_msg.id, _ch_id or 0)
                except Exception:
                    pass
            if sent_msg is not None and not is_last:
                extra_msgs.append(sent_msg)


def register_admin(client):
    """Registra los comandos de administración global del bot (`/admin`, `/banear`, `/desbanear`, `/permitir`, `/quitar`)."""
    tree, s = client.tree, client.service
    dedicated = bool(getattr(client, "is_admin_bot", False))

    def _parse_target_uid(raw_user: str) -> int | None:
        cleaned = str(raw_user or "").strip()
        if not cleaned:
            return None
        m = re.match(r"^<@!?(\d+)>$", cleaned)
        if m:
            return int(m.group(1))
        if cleaned.isdigit():
            return int(cleaned)
        return s.store.find_user(cleaned)

    async def owner(interaction):
        if not s.config.is_admin(interaction.user.id):
            await respond(interaction, "Solo el dueño puede usar este comando.", private=True)
            return False
        if not dedicated and not s.config.admin_guild_ok(getattr(interaction, "guild_id", None)):
            allowed = (
                "cualquier servidor"
                if "*" in s.config.allowed_guilds
                else ", ".join(str(g) for g in s.config.allowed_guilds)
            )
            await respond(
                interaction,
                f"Los comandos de administración solo funcionan en el servidor {ADMIN_GUILD}"
                + (f" o en {allowed}." if allowed else "."),
                private=True,
            )
            return False
        return True

    @tree.command(
        name="activar",
        description="Admin: activa o desactiva la generación IA de imagen/vídeo/GIF en un servidor.",
    )
    @app_commands.describe(
        servidor="ID o nombre del servidor donde activar/desactivar imagen y vídeo IA",
        estado="activar (por defecto) o desactivar",
        nota="Nota opcional (ej. usuario que lo pidió por ModMail)",
        privado="Oculto solo para ti (por defecto no)",
    )
    async def activar(
        interaction: discord.Interaction,
        servidor: str,
        estado: Literal["activar", "desactivar"] = "activar",
        nota: str | None = None,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        target_bot = getattr(client, "main_bot", None) or client
        guilds = list(getattr(target_bot, "guilds", None) or ())
        raw = str(servidor or "").strip()
        gid = 0
        matched_guild = None
        if raw.isdigit():
            gid = int(raw)
            matched_guild = next((g for g in guilds if int(g.id) == gid), None)
        else:
            low = raw.lower()
            matched_guild = next(
                (g for g in guilds if low == str(g.name or "").lower()),
                None,
            )
            if matched_guild is None:
                matched_guild = next(
                    (g for g in guilds if low and low in str(g.name or "").lower()),
                    None,
                )
            if matched_guild is not None:
                gid = int(matched_guild.id)
            else:
                id_match = re.search(r"\b(\d{15,22})\b", raw)
                if id_match:
                    gid = int(id_match.group(1))
                    matched_guild = next((g for g in guilds if int(g.id) == gid), None)
        if gid <= 0:
            await respond(
                interaction,
                "No encontré ese servidor. Escribe su ID numérico o selecciónalo en el autocompletado.",
                private=True,
            )
            return

        enable = estado == "activar"
        s.store.set_guild_media_enabled(
            gid,
            enable,
            by_uid=interaction.user.id,
            note=nota or "",
        )
        active_total = len(s.store.list_media_enabled_guilds())
        gname = getattr(matched_guild, "name", None) or f"Servidor {gid}"
        members = getattr(matched_guild, "member_count", None)
        member_txt = f" · `{members}` miembros" if members else ""
        status_txt = "Activado" if enable else "Bloqueado"
        note_line = f"\n**Nota:** {nota.strip()[:200]}" if (nota and nota.strip()) else ""
        embed = card(
            f"Generación IA Imagen/Vídeo · {status_txt}",
            f"**Servidor:** {gname} (`{gid}`){member_txt}\n"
            f"**Estado:** `{status_txt}` (imagen, `/edit`, `/video`, `/animate`, `/faceswap`){note_line}\n"
            f"**Servidores activos actualmente:** `{active_total}`",
            footer="Null Admin · /activar",
        )
        await respond(interaction, "", embed=embed, private=privado)

    if hasattr(activar, "autocomplete"):
        @activar.autocomplete("servidor")
        async def activar_servidor_ac(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            if not s.config.is_admin(interaction.user.id):
                return []
            target_bot = getattr(client, "main_bot", None) or client
            guilds = sorted(
                list(getattr(target_bot, "guilds", None) or ()),
                key=lambda g: str(getattr(g, "name", "") or "").lower(),
            )
            enabled_ids = {int(r["guild_id"]) for r in s.store.list_media_enabled_guilds()}
            q = str(current or "").strip().lower()
            choices: list[app_commands.Choice[str]] = []
            for g in guilds:
                gid = int(g.id)
                gname = str(getattr(g, "name", "") or f"Guild {gid}")
                if q and q not in gname.lower() and q not in str(gid):
                    continue
                tag = "[ON]" if gid in enabled_ids else "[OFF]"
                label = f"{tag} {gname} ({gid})"[:100]
                choices.append(app_commands.Choice(name=label, value=str(gid)))
                if len(choices) >= 25:
                    break
            if q.isdigit() and 1 <= len(q) <= 22 and all(c.value != q for c in choices):
                tag = "[ON]" if int(q) in enabled_ids else "[OFF]"
                custom = app_commands.Choice(name=f"{tag} ID: {q}"[:100], value=q)
                if len(choices) >= 25:
                    choices[-1] = custom
                else:
                    choices.append(custom)
            return choices

    @tree.command(name="permitir", description="Admin: autoriza un usuario por su ID de Discord.")
    async def permitir(interaction: discord.Interaction, usuario: discord.User, privado: bool = False):
        if await owner(interaction):
            s.store.allow(usuario.id, True)
            await respond(
                interaction, f"ID {usuario.id} autorizado.", title="Acceso concedido", private=privado
            )

    @tree.command(name="quitar", description="Admin: retira acceso a un usuario.")
    async def quitar(interaction: discord.Interaction, usuario: discord.User, privado: bool = False):
        if await owner(interaction):
            if s.config.is_admin(usuario.id):
                await respond(interaction, "Los administradores siempre conservan acceso.", private=privado)
            else:
                s.store.allow(usuario.id, False)
                await respond(
                    interaction,
                    f"Acceso retirado al ID {usuario.id}.",
                    title="Acceso retirado",
                    private=privado,
                )

    @tree.command(name="banear", description="Banea a un usuario; le avisa con la razón (solo admin).")
    @app_commands.describe(usuario="ID o nombre del usuario", razon="Motivo del baneo", privado="Solo tú lo ves")
    async def banear(
        interaction: discord.Interaction,
        usuario: str,
        razon: str,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        s.store.set_user(uid, banned=1, ban_reason=razon.strip()[:200])
        await respond(interaction, f"Baneado `{uid}` · {razon.strip()[:200]}", private=privado)

    @tree.command(name="desbanear", description="Levanta el baneo de un usuario (solo admin).")
    @app_commands.describe(usuario="ID o nombre del usuario", privado="Solo tú lo ves")
    async def desbanear(interaction: discord.Interaction, usuario: str, privado: bool = False):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        s.store.set_user(uid, banned=0, ban_reason=None)
        await respond(interaction, f"Baneo levantado a `{uid}`.", private=privado)

    admin = app_commands.Group(name="admin", description="Administración de Null")

    @admin.command(name="help", description="Lista los comandos de administración.")
    async def admin_help(interaction: discord.Interaction, privado: bool = False):
        if not await owner(interaction):
            return
        embed = card(
            "Null Admin · Comandos",
            "`/admin metricas [dias] [privado]` · métricas globales, gráfica de uso y APIs\n"
            "`/admin rango usuario rango` · asigna rango personal (`[FREEMIUM]`, `[BASIC]`, `[PREMIUM]`, `[ULTRA]`)\n"
            "`/admin servidor_rango servidor rango` · asigna rango de servidor (`[PRO]` ≈ BASIC · `[MAX]` ≈ PREMIUM)\n"
            "`/admin premium usuario activo` · atajo rápido `[PREMIUM]` / `[FREEMIUM]`\n"
            "`/admin cuota usuario mensajes` · aumenta cuota (`0` restablece el valor general)\n"
            "`/admin limpiar_cuota usuario` · limpia la cuota de tokens y mensajes de 5 h\n"
            "`/admin limpiar_strikes usuario` · limpia strikes y desbloquea imágenes\n"
            + (
                "`/admin limpiar_agent usuario` · reinicia la Agentic quota (10/30 días)\n"
                if s.config.agent_enabled
                else ""
            )
            + "`/activar servidor [estado] [nota]` · activa/bloquea generación IA de imagen/vídeo/GIF en un servidor\n"
            "`/admin usuarios` · lista usuarios autorizados y consumo\n"
            "`/admin ban_abliterated usuario razon` · `/admin unban_abliterated usuario` · restringe solo modelos Abliterated\n"
            "`/admin rpg_ban usuario razon` · `/admin rpg_unban usuario` · `/admin rpg_bans` · baneo RPG global\n"
            "`/admin rpg_xp usuario accion cantidad` · `/admin rpg_eco usuario accion [creditos] [shards]` · `/admin rpg_perfil usuario` *(solo global, nunca servidores)*\n"
            "`/banear usuario razon` · `/desbanear usuario` · acepta ID o nombre\n"
            "`/permitir usuario` · `/quitar usuario`\n"
            "`.servers` · `.status` · `.invite <id>` · gestión de servidores de Null\n\n"
            "Solo para administradores de Null.",
        )
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(
        name="metricas",
        description="Métricas globales, gráfica de uso y estado de APIs (solo admin).",
    )
    @app_commands.describe(
        dias="Ventana de días para la gráfica (3 a 30, por defecto 14)",
        privado="Oculto solo para ti (por defecto sí)",
    )
    async def metricas(
        interaction: discord.Interaction,
        dias: app_commands.Range[int, 3, 30] = 14,
        privado: bool = True,
    ):
        if not await owner(interaction):
            return
        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=privado)
        m = s.store.global_metrics(days=dias)
        chart_bytes = await asyncio.to_thread(imaging.usage_chart, m["daily"])
        chart_file = discord.File(io.BytesIO(chart_bytes), filename="uso-global.png")

        premium_count = len(
            {s.config.owner_id}
            | set(s.config.premium_ids)
            | set(s.config.admin_ids)
            | {
                r[0]
                for r in s.store.db.execute(
                    "SELECT user_id FROM users WHERE premium=1 OR LOWER(COALESCE(tier, '')) IN ('premium', 'ultra')"
                ).fetchall()
            }
        )
        target_bot = getattr(client, "main_bot", None) or getattr(interaction, "client", client)
        guilds = len(getattr(target_bot, "guilds", []) or [])
        voice_clients = getattr(target_bot, "voice_clients", []) or []
        voice_status = "conectada" if any(getattr(v, "is_connected", lambda: False)() for v in voice_clients) else "fuera"

        active_models = len(s.catalog.allowed(premium=True))
        embed = card(
            f"Métricas globales · últimos {m['days']} días",
            f"Servidores: **{guilds}** · voz: **{voice_status}** · modelos activos: **{active_models}**",
        )
        embed.add_field(
            name="Actividad y gasto",
            value=(
                f"Mensajes: **{m['requests_24h']:,}** (24 h) · **{m['total_requests']:,}** (histórico)\n"
                f"Tokens 24 h: **{m['tokens_24h']:,}** · mes: **{m['total_tokens_month']:,}** "
                f"({m['prompt_tokens_month']:,} in · {m['completion_tokens_month']:,} out)\n"
                f"Gasto mes: **${m['month_spend']:.4f} / ${s.config.budget}**"
            ),
            inline=False,
        )
        embed.add_field(
            name="Usuarios y moderación",
            value=(
                f"Usuarios: **{m['users_total']:,}** totales · **{m['users_active_24h']:,}** (24 h) · "
                f"**{m['users_active_7d']:,}** (7 d)\n"
                f"Rangos `[PREMIUM]`: **{premium_count}** · baneados: **{m['users_banned']}**\n"
                f"Imágenes: **{m['images_today']}** hoy · **{m['images_total']}** totales · "
                f"strikes: **{m['image_strikes_total']}** (bloqueados: **{m['image_blocked_users']}**)\n"
                f"Búsquedas web (24 h): **{m['searches_24h']}**"
                + (f" · Deep Web mes: **{m['deep_month']}/1000**" if s.config.deep_key else "")
            ),
            inline=False,
        )
        if m["by_model"]:
            model_lines = [
                f"`{key}`: **{reqs:,}** msg · **{toks:,}** tok"
                for key, reqs, toks in m["by_model"][:6]
            ]
            embed.add_field(
                name=f"Uso por modelo ({m['days']} d)",
                value="\n".join(model_lines),
                inline=False,
            )

        def status_tag(ok, optional=False):
            if ok:
                return "Activa"
            return "Opcional (sin clave)" if optional else "Sin configurar"

        apis = [
            f"• **Refuseless (chat/abliterated):** {status_tag(bool(s.config.abl_key))}",
            f"• **OpenRouter (Nemotron 3 Ultra 550B · Nemotron 3.5 :free):** {status_tag(bool(s.config.openrouter_key))}",
            f"• **Google AI Studio (fallback oculto Gemini 3.5 Flash):** {status_tag(bool(s.config.google_key), optional=True)}",
            f"• **NVIDIA NIM (Nemotron 3.5 Super 120B · visión · FLUX-3 · Guardrail):** {status_tag(bool(s.config.nvidia_key))}",
            *(
                [f"• **Tavily (`/agent` búsqueda y extracto):** {status_tag(bool(s.config.tavily_key))}"]
                if s.config.agent_enabled
                else []
            ),
            "• **Búsqueda e imágenes gratuitas:** Activa (SearXNG · DuckDuckGo Images · Wikimedia Commons)",
            f"• **InkaMaps (direcciones de Perú):** {status_tag(bool(s.config.inka_key), optional=True)}",
            f"• **Geoapify + Nominatim + staticmap (mapas con pin):** {status_tag(bool(s.config.geoapify_key))} / Nominatim",
            "• **Tiempo real:** Activa (Binance · Yahoo Finance / Stooq · Google News · Wikipedia · arXiv · AniList · r.jina.ai)",
            f"• **football-data.org (fútbol en tiempo real):** {status_tag(bool(s.config.football_key), optional=True)}",
            f"• **OpenAI Moderation (gate modelos con censura + imágenes):** {status_tag(bool(s.config.openai_key), optional=True)}",
            f"• **Onion Search Engine (deep web):** {status_tag(bool(s.config.deep_key), optional=True)}",
            f"• **Webhook `#logs`:** {status_tag(bool(s.config.log_webhook))}",
        ]
        embed.add_field(name="Listado de APIs", value="\n".join(apis), inline=False)
        embed.set_image(url="attachment://uso-global.png")
        try:
            if deferred:
                await interaction.edit_original_response(
                    embed=embed,
                    attachments=[chart_file],
                    allowed_mentions=NO_MENTIONS,
                )
            else:
                await interaction.response.send_message(
                    embed=embed,
                    file=chart_file,
                    ephemeral=privado,
                    allowed_mentions=NO_MENTIONS,
                )
        finally:
            chart_file.close()

    @admin.command(name="usuarios", description="Lista autorizados y consumo reciente.")
    async def usuarios(interaction: discord.Interaction, privado: bool = False):
        if not await owner(interaction):
            return
        rows = s.store.db.execute(
            "SELECT user_id FROM users WHERE allowed=1 ORDER BY user_id LIMIT 100"
        ).fetchall()
        text = "\n".join(f"ID {r[0]} · {s.store.profile(r[0])['used']:,} tok" for r in rows)
        embed = card("Usuarios autorizados", (text or "Solo el dueño.")[:3900])
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(name="premium", description="Asigna rango [PREMIUM] o vuelve a [FREEMIUM].")
    async def premium(
        interaction: discord.Interaction, usuario: discord.User, activo: bool, privado: bool = False
    ):
        if await owner(interaction):
            tier = "premium" if activo else "freemium"
            if hasattr(s.store, "set_user_tier"):
                s.store.set_user_tier(usuario.id, tier)
            else:
                s.store.set_user(usuario.id, premium=int(activo))
            rank = "[PREMIUM]" if activo else "[FREEMIUM]"
            await respond(
                interaction,
                _check_prefix(client.icons) + f"Rango de `{usuario.id}` actualizado a **`{rank}`**.",
                private=privado,
            )

    @admin.command(
        name="rango",
        description="Asigna rango personal ([FREEMIUM], [BASIC], [PREMIUM] o [ULTRA]).",
    )
    @app_commands.describe(
        usuario="Usuario de Discord al que asignar el rango personal",
        rango="freemium ($0) · basic ($3) · premium ($5) · ultra ($11)",
        privado="Solo tú ves la respuesta",
    )
    async def admin_rango(
        interaction: discord.Interaction,
        usuario: discord.User,
        rango: Literal["freemium", "basic", "premium", "ultra"],
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        clean = s.store.set_user_tier(usuario.id, rango)
        badge = f"[{clean.upper()}]"
        await respond(
            interaction,
            _check_prefix(client.icons)
            + f"Rango personal de `{usuario.id}` (<@{usuario.id}>) actualizado a **`{badge}`**.",
            private=privado,
        )

    @admin.command(
        name="servidor_rango",
        description="Asigna rango a un servidor ([PRO] ≈ BASIC · [MAX] ≈ PREMIUM · none).",
    )
    @app_commands.describe(
        servidor="ID o nombre del servidor",
        rango="none (sin rango) · pro ($7 · equiv. BASIC) · max ($15 · equiv. PREMIUM)",
        nota="Nota opcional (ej. pago USDC / ModMail)",
        privado="Solo tú ves la respuesta",
    )
    async def admin_servidor_rango(
        interaction: discord.Interaction,
        servidor: str,
        rango: Literal["none", "pro", "max"],
        nota: str | None = None,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        target_bot = getattr(client, "main_bot", None) or client
        guilds = list(getattr(target_bot, "guilds", None) or ())
        raw = str(servidor or "").strip()
        gid = 0
        matched_guild = None
        if raw.isdigit():
            gid = int(raw)
            matched_guild = next((g for g in guilds if int(g.id) == gid), None)
        else:
            m_paren = re.search(r"\((\d{15,22})\)\s*$", raw)
            if m_paren:
                gid = int(m_paren.group(1))
                matched_guild = next((g for g in guilds if int(g.id) == gid), None)
            else:
                low = raw.lower()
                for g in guilds:
                    if low == str(g.name or "").lower():
                        matched_guild = g
                        gid = int(g.id)
                        break
                if gid <= 0:
                    for g in guilds:
                        if low and low in str(g.name or "").lower():
                            matched_guild = g
                            gid = int(g.id)
                            break
                if gid <= 0:
                    id_match = re.search(r"\b(\d{15,22})\b", raw)
                    if id_match:
                        gid = int(id_match.group(1))
                        matched_guild = next((g for g in guilds if int(g.id) == gid), None)
        if gid <= 0:
            await respond(
                interaction,
                "No encontré ese servidor. Introduce su ID numérico o selecciónalo en el autocompletado.",
                private=True,
            )
            return
        s.store.set_guild_tier(gid, rango, by_uid=interaction.user.id, note=nota or "")
        gname = getattr(matched_guild, "name", None) or f"Servidor {gid}"
        badge = {"none": "[FREEMIUM]", "pro": "[PRO] (≈ BASIC)", "max": "[MAX] (≈ PREMIUM)"}[rango]
        note_line = f"\n**Nota:** {nota.strip()[:200]}" if (nota and nota.strip()) else ""
        embed = card(
            f"Rango de servidor · {badge}",
            f"**Servidor:** {gname} (`{gid}`)\n**Plan aplicado a todos sus miembros:** `{badge}`{note_line}",
            footer="Null Admin · /admin servidor_rango",
        )
        await respond(interaction, "", embed=embed, private=privado)

    if hasattr(admin_servidor_rango, "autocomplete"):
        @admin_servidor_rango.autocomplete("servidor")
        async def admin_servidor_rango_ac(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            if not s.config.is_admin(interaction.user.id):
                return []
            target_bot = getattr(client, "main_bot", None) or client
            guilds = sorted(
                list(getattr(target_bot, "guilds", None) or ()),
                key=lambda g: str(getattr(g, "name", "") or "").lower(),
            )
            tier_map = {int(r["guild_id"]): r["tier"].upper() for r in s.store.list_guild_tiers()}
            q = str(current or "").strip().lower()
            choices: list[app_commands.Choice[str]] = []
            for g in guilds:
                gid = int(g.id)
                gname = str(getattr(g, "name", "") or f"Guild {gid}")
                if q and q not in gname.lower() and q not in str(gid):
                    continue
                tag = f"[{tier_map.get(gid, 'FREE')}]"
                choices.append(app_commands.Choice(name=f"{tag} {gname} ({gid})"[:100], value=str(gid)))
                if len(choices) >= 25:
                    break
            if q.isdigit() and 1 <= len(q) <= 22 and all(c.value != q for c in choices):
                tag = f"[{tier_map.get(int(q), 'FREE')}]"
                custom = app_commands.Choice(name=f"{tag} ID: {q}"[:100], value=q)
                if len(choices) >= 25:
                    choices[-1] = custom
                else:
                    choices.append(custom)
            return choices

    @admin.command(name="cuota", description="Aumenta/ajusta cuota de mensajes; 0 restablece el valor general.")
    async def cuota(
        interaction: discord.Interaction,
        usuario: discord.User,
        mensajes: app_commands.Range[int, 0, 1000000],
        privado: bool = False,
    ):
        if await owner(interaction):
            s.store.set_user(usuario.id, quota_override=mensajes or None)
            msg = (
                f"Cuota de `{usuario.id}` fijada en **{mensajes:,}** mensajes/ventana."
                if mensajes
                else f"Cuota de `{usuario.id}` restablecida al valor general."
            )
            await respond(interaction, _check_prefix(client.icons) + msg, private=privado)

    @admin.command(
        name="limpiar_cuota",
        description="Limpia la cuota de tokens y mensajes de 5 horas de un usuario.",
    )
    async def limpiar_cuota(
        interaction: discord.Interaction, usuario: discord.User, privado: bool = False
    ):
        if await owner(interaction):
            prev = s.store.clear_quota(usuario.id)
            await respond(
                interaction,
                _check_prefix(client.icons)
                + f"Cuota de 5 h limpiada para `{usuario.id}` "
                f"(antes: **{prev['used']:,}** tok · **{prev['requests']}** msg).",
                private=privado,
            )

    @admin.command(
        name="ban_abliterated",
        description="Banea a un usuario únicamente de los modelos Abliterated (puede seguir usando los normales).",
    )
    @app_commands.describe(
        usuario="ID o nombre del usuario",
        razon="Motivo de la restricción en modelos Abliterated",
        privado="Solo tú lo ves",
    )
    async def ban_abliterated(
        interaction: discord.Interaction,
        usuario: str,
        razon: str,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        reason_clean = razon.strip()[:200]
        cur_u = s.store.user(uid)
        cur_model = s.catalog.get(cur_u.get("model_id"))
        updates = {"abliterated_banned": 1, "abliterated_ban_reason": reason_clean}
        switched = False
        if cur_model and getattr(cur_model, "uncensored", False):
            updates["model_id"] = None
            switched = True
        if cur_u.get("tone") == "jodedor":
            updates["tone"] = "serio"
        s.store.set_user(uid, **updates)
        extra = " (modelo cambiado al normal por defecto)" if switched else ""
        await respond(
            interaction,
            _check_prefix(client.icons)
            + f"Restringido acceso a modelos **Abliterated** para `{uid}` · {reason_clean}{extra}.",
            private=privado,
        )

    @admin.command(
        name="unban_abliterated",
        description="Levanta el baneo de modelos Abliterated a un usuario.",
    )
    @app_commands.describe(usuario="ID o nombre del usuario", privado="Solo tú lo ves")
    async def unban_abliterated(
        interaction: discord.Interaction, usuario: str, privado: bool = False
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        s.store.set_user(uid, abliterated_banned=0, abliterated_ban_reason=None)
        await respond(
            interaction,
            _check_prefix(client.icons)
            + f"Restricción de modelos **Abliterated** levantada para `{uid}`.",
            private=privado,
        )

    @admin.command(
        name="limpiar_strikes",
        description="Limpia strikes de moderación de imágenes y desbloquea al usuario.",
    )
    async def limpiar_strikes(
        interaction: discord.Interaction, usuario: discord.User, privado: bool = False
    ):
        if await owner(interaction):
            s.store.image_clear_strikes(usuario.id)
            await respond(
                interaction,
                _check_prefix(client.icons) + f"Strikes de imágenes limpiados para `{usuario.id}`.",
                private=privado,
            )

    if s.config.agent_enabled:
        @admin.command(
            name="limpiar_agent",
            description="Reinicia la Agentic quota (10 usos / 30 días) de un usuario.",
        )
        async def limpiar_agent(
            interaction: discord.Interaction, usuario: discord.User, privado: bool = False
        ):
            if await owner(interaction):
                s.store.agent_clear(usuario.id)
                await respond(
                    interaction,
                    _check_prefix(client.icons) + f"Agentic quota reiniciada para `{usuario.id}`.",
                    private=privado,
                )

    def _get_rpg_runtime():
        main_rpg = getattr(getattr(client, "main_bot", None), "rpg", None)
        if main_rpg is not None:
            return main_rpg
        own_rpg = getattr(client, "rpg", None)
        if own_rpg is not None:
            return own_rpg
        cached = getattr(client, "_admin_rpg_runtime", None)
        if cached is not None:
            return cached
        from .rpg import RpgRuntime

        rt = RpgRuntime(db_path=s.config.data_dir / "rpg.sqlite3")
        client._admin_rpg_runtime = rt
        return rt

    @admin.command(
        name="rpg_ban",
        description="Banea a un usuario del sistema RPG global (bloquea comandos RPG, XP y rankings).",
    )
    @app_commands.describe(
        usuario="ID, mención o nombre del usuario",
        razon="Motivo del baneo RPG global",
        privado="Oculto solo para ti (por defecto no)",
    )
    async def rpg_ban(
        interaction: discord.Interaction,
        usuario: str,
        razon: str,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        if s.config.is_admin(uid):
            await respond(interaction, "No puedes banear del RPG a un administrador de Null.", private=True)
            return
        rpg = _get_rpg_runtime()
        ban = rpg.ban_rpg_user(uid, razon, banned_by=interaction.user.id)
        embed = card(
            "RPG Global · Usuario baneado",
            f"**Usuario:** `{uid}` (<@{uid}>)\n"
            f"**Motivo:** {ban['reason'] or 'Sin motivo'}\n"
            f"**Efecto:** Bloqueado en `/eco`, `/pet`, `/play`, `/shop`, `/xp`, XP y rankings globales.",
            footer="Null Admin · Solo ámbito RPG global",
        )
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(
        name="rpg_unban",
        description="Levanta el baneo del sistema RPG global a un usuario.",
    )
    @app_commands.describe(
        usuario="ID, mención o nombre del usuario",
        privado="Oculto solo para ti (por defecto no)",
    )
    async def rpg_unban(
        interaction: discord.Interaction,
        usuario: str,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        rpg = _get_rpg_runtime()
        removed = rpg.unban_rpg_user(uid)
        if not removed:
            await respond(interaction, f"El usuario `{uid}` no estaba baneado del RPG.", private=True)
            return
        await respond(
            interaction,
            _check_prefix(client.icons) + f"Baneo RPG global levantado para `{uid}` (<@{uid}>).",
            private=privado,
        )

    @admin.command(
        name="rpg_bans",
        description="Lista los usuarios baneados actualmente del sistema RPG global.",
    )
    @app_commands.describe(privado="Oculto solo para ti (por defecto sí)")
    async def rpg_bans(interaction: discord.Interaction, privado: bool = True):
        if not await owner(interaction):
            return
        rpg = _get_rpg_runtime()
        bans = rpg.list_rpg_bans(limit=30)
        if not bans:
            await respond(interaction, "No hay usuarios baneados del RPG global.", private=privado)
            return
        lines = [
            f"• `{b['user_id']}` (<@{b['user_id']}>) — {b['reason'] or 'Sin motivo'} (<t:{int(b['banned_at'])}:R>)"
            for b in bans
        ]
        embed = card(
            f"RPG Global · Baneados ({len(bans)})",
            "\n".join(lines)[:3800],
            footer="Null Admin · /admin rpg_unban para levantar",
        )
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(
        name="rpg_xp",
        description="Añade, quita o fija XP global de un usuario (nunca toca XP de servidores).",
    )
    @app_commands.describe(
        usuario="ID, mención o nombre del usuario",
        accion="añadir, quitar o fijar",
        cantidad="Cantidad de XP global (0 a 100000000)",
        chat_xp="También ajustar chat_activity_xp del ranking global (por defecto no)",
        privado="Oculto solo para ti (por defecto no)",
    )
    async def rpg_xp(
        interaction: discord.Interaction,
        usuario: str,
        accion: Literal["añadir", "quitar", "fijar"],
        cantidad: app_commands.Range[int, 0, 100_000_000],
        chat_xp: bool = False,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        mode_map = {"añadir": "add", "quitar": "remove", "fijar": "set"}
        rpg = _get_rpg_runtime()
        res = rpg.admin_adjust_global_xp(
            uid,
            mode=mode_map[accion],
            xp=int(cantidad),
            include_chat_activity=bool(chat_xp),
        )
        embed = card(
            f"RPG Global · XP ({accion})",
            f"**Usuario:** `{uid}` (<@{uid}>)\n"
            f"**XP Global:** `{res['old_xp']:,}` → **`{res['xp']:,}`**\n"
            f"**Nivel Global:** `{res['old_level']}` → **`{res['level']}`**\n"
            f"**Chat Activity XP:** `{res['old_chat_activity_xp']:,}` → `{res['chat_activity_xp']:,}`",
            footer="Null Admin · Solo ámbito global (servidores intactos)",
        )
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(
        name="rpg_eco",
        description="Modifica créditos y/o shards globales de un usuario (nunca economías de servidores).",
    )
    @app_commands.describe(
        usuario="ID, mención o nombre del usuario",
        accion="añadir, quitar o fijar",
        creditos="Cantidad de créditos globales (opcional)",
        shards="Cantidad de shards globales (opcional)",
        privado="Oculto solo para ti (por defecto no)",
    )
    async def rpg_eco(
        interaction: discord.Interaction,
        usuario: str,
        accion: Literal["añadir", "quitar", "fijar"],
        creditos: app_commands.Range[int, 0, 100_000_000] | None = None,
        shards: app_commands.Range[int, 0, 10_000_000] | None = None,
        privado: bool = False,
    ):
        if not await owner(interaction):
            return
        if creditos is None and shards is None:
            await respond(
                interaction,
                "Indica al menos `creditos` o `shards` para modificar la economía global.",
                private=True,
            )
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        mode_map = {"añadir": "add", "quitar": "remove", "fijar": "set"}
        rpg = _get_rpg_runtime()
        if accion == "fijar":
            cur = rpg.get_global_profile(uid)
            c_val = int(cur["credits"]) if creditos is None else int(creditos)
            s_val = int(cur["shards"]) if shards is None else int(shards)
        else:
            c_val = int(creditos or 0)
            s_val = int(shards or 0)
        res = rpg.admin_adjust_global_currency(
            uid,
            mode=mode_map[accion],
            credits=c_val,
            shards=s_val,
        )
        embed = card(
            f"RPG Global · Economía ({accion})",
            f"**Usuario:** `{uid}` (<@{uid}>)\n"
            f"**Créditos Globales:** `{res['old_credits']:,}` → **`{res['credits']:,}`**\n"
            f"**Shards Globales:** `{res['old_shards']:,}` → **`{res['shards']:,}`**",
            footer="Null Admin · Solo economía global (servidores intactos)",
        )
        await respond(interaction, "", embed=embed, private=privado)

    @admin.command(
        name="rpg_perfil",
        description="Inspecciona el perfil RPG global y estado de baneo de un usuario.",
    )
    @app_commands.describe(
        usuario="ID, mención o nombre del usuario",
        privado="Oculto solo para ti (por defecto sí)",
    )
    async def rpg_perfil(
        interaction: discord.Interaction,
        usuario: str,
        privado: bool = True,
    ):
        if not await owner(interaction):
            return
        uid = _parse_target_uid(usuario)
        if not uid:
            await respond(interaction, "No encuentro a ese usuario.", private=True)
            return
        rpg = _get_rpg_runtime()
        rpg.flush_xp_now()
        prof = rpg.get_global_profile(uid)
        pets = rpg.list_pets(uid)
        ban = rpg.get_rpg_ban(uid)
        ban_txt = (
            f"**BANEADO** ({ban['reason'] or 'Sin motivo'} · <t:{int(ban['banned_at'])}:R>)"
            if ban
            else "`Activo (sin baneo)`"
        )
        embed = card(
            f"RPG Global · Inspección `{uid}`",
            f"**Usuario:** <@{uid}> (`{uid}`)\n"
            f"**Estado RPG:** {ban_txt}\n"
            f"**Créditos Globales:** `{int(prof['credits']):,}` · **Shards:** `{int(prof['shards']):,}`\n"
            f"**Nivel Global:** `{int(prof['level'])}` (`{int(prof['xp']):,}` XP · Chat puro: `{int(prof['chat_activity_xp']):,}`)\n"
            f"**PvP ELO:** `{int(prof['pvp_elo'])}` (`{int(prof['pvp_wins'])}W / {int(prof['pvp_losses'])}L`) · **Mascotas:** `{len(pets)}`",
            footer="Null Admin · Solo datos globales",
        )
        await respond(interaction, "", embed=embed, private=privado)

    tree.add_command(admin)


class SetupConfigModal(discord.ui.Modal, title="Editar configuración del servidor"):
    """Popup interactivo de `/setup` para cambiar idioma (7 idiomas) y prefijo."""

    def __init__(
        self,
        service,
        icons,
        guild_id: int,
        cur_lang: str,
        cur_prefix: str,
        *,
        parent_view=None,
    ):
        super().__init__()
        self._service = service
        self._icons = icons or {}
        self.guild_id = int(guild_id)
        self._parent_view = parent_view
        self.lang_select = discord.ui.Select(
            placeholder="Elige el idioma del servidor",
            min_values=1,
            max_values=1,
            required=True,
            options=[
                discord.SelectOption(
                    label=f"{i18n.LANG_LABELS[code]} ({code})",
                    value=code,
                    default=(code == cur_lang),
                )
                for code in i18n.LANGS
            ],
        )
        self.prefix_input = discord.ui.TextInput(
            default=cur_prefix,
            placeholder="Ej. .  !  ?  -",
            min_length=1,
            max_length=5,
            required=True,
        )
        self.add_item(
            discord.ui.Label(
                text="Idioma del servidor",
                description="Afecta respuestas, botones, embeds y pasos CoT de Null",
                component=self.lang_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Prefijo de comandos de texto",
                description="Entre 1 y 5 caracteres sin espacios ni @<> (ej. ., !, ?)",
                component=self.prefix_input,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        s = self._service
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        perms = getattr(interaction.user, "guild_permissions", None)
        is_adm = bool(getattr(perms, "administrator", False) or s.config.is_admin(uid))
        if not is_adm:
            guild = getattr(interaction, "guild", None)
            if guild is None and self.guild_id:
                getter = getattr(getattr(interaction, "client", None), "get_guild", None)
                if callable(getter):
                    guild = getter(self.guild_id)
            if guild is not None and uid:
                if getattr(guild, "owner_id", None) == uid:
                    is_adm = True
                else:
                    m_get = getattr(guild, "get_member", None)
                    member = m_get(uid) if callable(m_get) else None
                    if member is not None:
                        is_adm = bool(
                            getattr(getattr(member, "guild_permissions", None), "administrator", False)
                        )
        cur_lang = s.store.guild_language(self.guild_id)
        if not is_adm:
            await interaction.response.send_message(
                i18n.t(cur_lang, "setup_only_admin"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        picked_lang = str(self.lang_select.values[0]) if self.lang_select.values else cur_lang
        new_lang = s.store.set_guild_language(self.guild_id, picked_lang)
        try:
            new_prefix = s.store.set_guild_prefix(self.guild_id, self.prefix_input.value)
        except ValueError:
            await interaction.response.send_message(
                i18n.t(new_lang, "setup_bad_prefix"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        msg_txt = _check_prefix(self._icons) + i18n.t(
            new_lang,
            "setup_saved",
            label=i18n.LANG_LABELS[new_lang],
            code=new_lang,
            prefix=new_prefix,
            cmd_model=i18n.primary_prefix_cmd(new_lang, "modelo"),
            cmd_profile=i18n.primary_prefix_cmd(new_lang, "perfil"),
        )
        if self._parent_view is not None:
            await interaction.response.edit_message(
                content=msg_txt,
                view=self._parent_view,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.send_message(
            content=msg_txt,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )


class SetupControlView(discord.ui.View):
    """Vista de `/setup` con botones directos para editar idioma/prefijo y gestionar módulos."""

    def __init__(self, service, icons, guild_id: int, *, timeout: float = 300):
        super().__init__(timeout=timeout)
        self._service = service
        self._icons = icons or {}
        self.guild_id = int(guild_id)
        mod_em = modules._resolve_emoji(self._icons, "help_system")
        if mod_em is not None:
            self.open_modules_btn.emoji = mod_em

    @discord.ui.button(label="Editar configuración", style=discord.ButtonStyle.primary)
    async def edit_setup_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        s = self._service
        cur_lang = s.store.guild_language(self.guild_id)
        if not modules.is_setup_admin(interaction, s):
            await interaction.response.send_message(
                i18n.t(cur_lang, "setup_only_admin"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        cur_prefix = s.store.guild_prefix(self.guild_id)
        await interaction.response.send_modal(
            SetupConfigModal(s, self._icons, self.guild_id, cur_lang, cur_prefix, parent_view=self)
        )

    @discord.ui.button(label="Módulos", style=discord.ButtonStyle.secondary)
    async def open_modules_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        s = self._service
        cur_lang = s.store.guild_language(self.guild_id)
        if not modules.is_setup_admin(interaction, s):
            await interaction.response.send_message(
                i18n.t(cur_lang, "setup_only_admin"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        guild = getattr(interaction, "guild", None)
        emb = modules.build_modules_embed(s.store, guild, guild_id=self.guild_id, icons=self._icons)
        view = modules.SetupModulesView(s, self._icons, self.guild_id, guild=guild)
        await interaction.response.send_message(
            embed=emb,
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


def register(client, *, include_admin: bool | None = None):
    tree, s = client.tree, client.service

    async def ask_work(interaction, question, web, privado, imagen=None, razonamiento="off", audio="no"):
        gid = getattr(interaction, "guild_id", None)
        uid = interaction.user.id
        lang = s.store.guild_language(gid)
        want_audio = str(audio or "no").strip().lower() == "si"
        s.store.touch_user(uid, getattr(interaction.user, "name", None))
        age_fn = getattr(s, "account_age_denial", None)
        age_msg = age_fn(interaction.user, feature="ia", lang=lang) if callable(age_fn) else None
        if age_msg:
            await interaction.response.send_message(
                age_msg, ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        if want_audio:
            is_paid_aud = (
                s.is_paid(uid, guild_id=gid)
                if hasattr(s, "is_paid")
                else s.is_premium(uid)
            )
            if not is_paid_aud and not s.config.is_admin(uid):
                await interaction.response.send_message(
                    "La opción `audio:si` en `/ask` requiere rango `[BASIC]`, `[PRO]`, `[PREMIUM]`, `[MAX]` o `[ULTRA]`.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            byok_c = s.byok.get_credentials(uid, active_only=True) if hasattr(s, "byok") else None
            sel_uncensored = False
            if byok_c is not None:
                mid_low = str(getattr(byok_c, "model_id", "") or "").lower()
                sel_uncensored = ("abliterated" in mid_low) or ("uncensored" in mid_low)
            else:
                try:
                    sel_m, _ = s.selected(uid, guild_id=gid)
                    sel_uncensored = bool(getattr(sel_m, "uncensored", False))
                except Denied:
                    sel_uncensored = False
            if sel_uncensored:
                await interaction.response.send_message(
                    "La respuesta en audio (`audio:si`) no está disponible con modelos sin censura (`Abliterated`).\n"
                    "Cambia a un modelo estándar en `/modelo` (ej. Meta Muse Ember 1.1, DeepSeek V4.1, Haiku 5.5 o GPT-6 Luna).",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
        first_ask_hint = bool(s.store.needs_model_onboarding(uid))
        await interaction.response.defer(thinking=True, ephemeral=privado)
        entry = await webhook.notify(
            s.config,
            uid=interaction.user.id,
            name=getattr(interaction.user, "name", None),
            guild_id=gid,
            channel_id=getattr(interaction, "channel_id", None),
            kind="ask",
            prompt=question,
            store=s.store,
            **webhook.context_meta(
                s,
                interaction.user,
                getattr(interaction, "guild", None),
                getattr(interaction, "channel", None),
                images=1 if imagen is not None else 0,
            ),
        )
        cancel_view = CancelResponseView(
            interaction.user.id,
            lang=lang,
            admin_ids=s.config.admin_ids,
            ephemeral=privado,
            interaction=interaction,
        )
        try:
            async with ProgressDisplay(
                interaction.edit_original_response, client.icons, lang=lang, view=cancel_view
            ) as progress:
                async def _run_ask():
                    uid = interaction.user.id
                    s.store.touch_user(uid, getattr(interaction.user, "name", None))
                    style = s.store.style(uid)
                    if style is None:
                        await progress.record(i18n.t(lang, "progress_reading_style"))
                        style = await memory.collect(
                            getattr(interaction, "channel", None), uid, getattr(interaction, "guild", None)
                        )
                        if style:
                            s.store.save_style(uid, style)
                    image_urls = []
                    if imagen is not None:
                        image_urls.extend(imaging.attachment_urls([imagen], limit=imaging.MAX_IMAGES))
                    for link in imaging.image_links(question):
                        if link not in image_urls and len(image_urls) < imaging.MAX_IMAGES:
                            image_urls.append(link)
                    raws, seen = [], None
                    if image_urls:
                        await progress.record(i18n.t(lang, "progress_downloading_imgs", n=len(image_urls)))
                        try:
                            raws = await imaging.download_many(image_urls, limit=imaging.MAX_IMAGES)
                        except Exception:
                            raws = []
                    if raws and (s.config.nvidia_key or s.config.google_key or s.config.openrouter_key):
                        await progress.record(i18n.t(lang, "progress_vision", n=len(raws)))
                        try:
                            seen = await vision.describe(
                                raws,
                                s.config.nvidia_key,
                                google_key=s.config.google_key,
                                openrouter_key=s.config.openrouter_key,
                            )
                        except Exception:
                            log.warning("vision_describe_failed ctx=ask", exc_info=True)
                            seen = None
                    eff_tier_ask = (
                        s.effective_tier(uid, guild_id=gid)[0]
                        if hasattr(s, "effective_tier")
                        else ("premium" if s.is_premium(uid) else "freemium")
                    )
                    mem_tier_ask = eff_tier_ask if s.config.is_beta(uid) else "freemium"
                    return await s.answer(
                        uid,
                        question,
                        web=web,
                        on_progress=progress.record,
                        on_stream=progress.stream,
                        style=style,
                        memories=s.store.memories(
                            uid, limit=s.config.memory_limit_for(tier=mem_tier_ask)
                        ),
                        guild_id=gid,
                        vision=seen,
                        raw_images=raws,
                        reasoning_effort=razonamiento if razonamiento != "off" else None,
                        lang=lang,
                        dm_context=_is_private_dm(getattr(interaction, "channel", None), gid),
                    )

                work_task = asyncio.create_task(_run_ask())
                cancel_view.bind(work_task, progress)
                answer = await work_task

            if cancel_view.cancelled:
                await cancel_view.cleanup_message()
                return
            cancel_view.stop()
            await webhook.add_usage(
                entry,
                answer.prompt_tokens,
                answer.completion_tokens,
                answer.tokens,
                **webhook.answer_usage_meta(answer),
            )
            if want_audio and not getattr(answer.model, "uncensored", False):
                speech_txt = ai_tools.strip_markdown_for_speech(answer.text)
                if not speech_txt:
                    speech_txt = "No pude leer la respuesta en voz alta."
                tts_loc = ai_tools.lang_to_tts_locale(lang)
                tts_voice, _ = ai_tools.resolve_tts_voice(tts_loc, "mujer")
                mp3_bytes = await ai_tools.synthesize_tts(speech_txt, tts_voice)
                sent_native = False
                dur_s = 0.0
                ch_id_aud = getattr(interaction, "channel_id", None) or getattr(
                    getattr(interaction, "channel", None), "id", None
                )
                if not privado and ch_id_aud:
                    try:
                        ogg_bytes, dur_s, wf_b64 = await ai_tools.mp3_to_voice_ogg(mp3_bytes)
                        sent_native = await ai_tools.send_discord_voice_message(
                            client, int(ch_id_aud), ogg_bytes, dur_s, wf_b64
                        )
                    except Exception:
                        sent_native = False
                m_emoji = model_emoji(answer.model, client.icons)
                m_lbl = getattr(answer.model, "label", "IA")
                dur_tag = f" · `{dur_s:.1f}s` audio" if dur_s > 0 else " · audio"
                hint_line = f"\n-# {i18n.t(lang, 'first_model_hint')}" if first_ask_hint else ""
                footer_txt = f"-# {m_emoji} {m_lbl} · {answer.seconds:.1f}s{dur_tag}{hint_line}"
                if sent_native:
                    await interaction.edit_original_response(
                        content=footer_txt,
                        embed=None,
                        attachments=[],
                        view=None,
                        allowed_mentions=NO_MENTIONS,
                    )
                else:
                    af = discord.File(io.BytesIO(mp3_bytes), filename="respuesta.mp3")
                    try:
                        await interaction.edit_original_response(
                            content=footer_txt,
                            embed=None,
                            attachments=[af],
                            view=None,
                            allowed_mentions=NO_MENTIONS,
                        )
                    finally:
                        af.close()
            else:
                await deliver(
                    interaction,
                    answer,
                    s,
                    private=privado,
                    icons=client.icons,
                    send_more=interaction.followup.send,
                    first_model_hint=first_ask_hint,
                )
            if first_ask_hint:
                s.store.mark_model_onboarded(uid)
            updater = getattr(client, "update_presence", None)
            if callable(updater):
                await updater()
            await client.budget_notice()
        except asyncio.CancelledError:
            cancel_view.stop()
            if cancel_view.cancelled:
                await cancel_view.cleanup_message()
                return
            raise
        except (Denied, ProviderError) as error:
            cancel_view.stop()
            await webhook.add_error(entry, error)
            try:
                await interaction.edit_original_response(
                    content=str(error),
                    embed=None,
                    attachments=[],
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass
        except Exception as error:
            cancel_view.stop()
            log.exception("ask_work_failed")
            await webhook.add_error(entry, error)
            try:
                await interaction.edit_original_response(
                    content=i18n.t(lang, "command_error"),
                    embed=None,
                    attachments=[],
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass

    @tree.command(name="ask", description="Pregunta a la IA; busca en la web con web:si.")
    @app_commands.describe(
        pregunta="Tu pregunta",
        web="auto: decide el modelo; si: busca siempre",
        privado="Solo tú ves la respuesta",
        imagen="Imagen opcional para analizar o editar",
        razonamiento="off por defecto; low opcional para [PREMIUM]",
        audio="Enviar la respuesta en mensaje de audio [BASIC/PRO/PREMIUM/MAX/ULTRA · no Abliterated]",
    )
    async def ask(
        interaction: discord.Interaction,
        pregunta: str,
        web: Literal["auto", "si", "no"] = "auto",
        privado: bool = False,
        imagen: discord.Attachment | None = None,
        razonamiento: Literal["off", "low"] = "off",
        audio: Literal["no", "si"] = "no",
    ):
        await ask_work(interaction, pregunta, web, privado, imagen, razonamiento, audio)

    async def agent_work(
        interaction, tarea, modo, modelo, imagen, archivo, formato, hilo, privado
    ):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        s.store.touch_user(uid, getattr(interaction.user, "name", None))
        age_fn = getattr(s, "account_age_denial", None)
        age_msg = age_fn(interaction.user, feature="ia", lang=lang) if callable(age_fn) else None
        if age_msg:
            await respond(interaction, age_msg, private=True)
            return
        entry = await webhook.notify(
            s.config,
            uid=uid,
            name=getattr(interaction.user, "name", None),
            guild_id=gid,
            channel_id=getattr(interaction, "channel_id", None),
            kind=f"agent:{modo}",
            prompt=tarea,
            store=s.store,
            **webhook.context_meta(
                s,
                interaction.user,
                getattr(interaction, "guild", None),
                getattr(interaction, "channel", None),
                model_override=modelo,
                images=1 if imagen is not None else 0,
            ),
        )
        cancel_view = CancelResponseView(
            uid,
            lang=lang,
            admin_ids=s.config.admin_ids,
            ephemeral=privado,
            interaction=interaction,
        )
        try:
            async with ProgressDisplay(
                interaction.edit_original_response, client.icons, interval=5, lang=lang, view=cancel_view
            ) as progress:
                async def _run_agent():
                    style = s.store.style(uid)
                    image_urls = []
                    if imagen is not None:
                        image_urls.extend(imaging.attachment_urls([imagen], limit=imaging.MAX_IMAGES))
                    for link in imaging.image_links(tarea):
                        if link not in image_urls and len(image_urls) < imaging.MAX_IMAGES:
                            image_urls.append(link)
                    raws, seen = [], None
                    if image_urls:
                        await progress.record(f"Descargando {len(image_urls)} imagen(es)…")
                        try:
                            raws = await imaging.download_many(image_urls, limit=imaging.MAX_IMAGES)
                        except Exception:
                            raws = []
                    if raws and (s.config.nvidia_key or s.config.google_key or s.config.openrouter_key):
                        await progress.record(f"Analizando {len(raws)} imagen(es)…")
                        try:
                            seen = await vision.describe(
                                raws,
                                s.config.nvidia_key,
                                google_key=s.config.google_key,
                                openrouter_key=s.config.openrouter_key,
                            )
                        except Exception:
                            log.warning("vision_describe_failed ctx=agent", exc_info=True)
                            seen = None
                    document = None
                    if archivo is not None:
                        await progress.record(f"Leyendo archivo adjunto: {archivo.filename}…")
                        try:
                            if (getattr(archivo, "size", 0) or 0) > extras.MAX_DOC_BYTES:
                                raise extras.ExtrasError("El archivo supera el límite de 5 MB.")
                            raw_doc = await archivo.read()
                            if len(raw_doc) > extras.MAX_DOC_BYTES:
                                raise extras.ExtrasError("El archivo supera el límite de 5 MB.")
                            doc_text = await asyncio.to_thread(
                                extras.extract_document_text, archivo.filename, raw_doc
                            )
                            if not doc_text.strip():
                                raise extras.ExtrasError("El archivo no contiene texto legible.")
                            document = (archivo.filename, doc_text[:26000])
                        except extras.ExtrasError as e:
                            raise Denied(str(e)) from None
                        except Exception:
                            raise Denied("No se pudo leer el archivo adjunto.") from None
                    eff_tier_ag = (
                        s.effective_tier(uid, guild_id=gid)[0]
                        if hasattr(s, "effective_tier")
                        else ("premium" if s.is_premium(uid) else "freemium")
                    )
                    mem_tier_ag = eff_tier_ag if s.config.is_beta(uid) else "freemium"
                    agent_kw = {
                        "mode": modo,
                        "on_progress": progress.record,
                        "style": style,
                        "memories": s.store.memories(
                            uid, limit=s.config.memory_limit_for(tier=mem_tier_ag)
                        ),
                        "guild_id": gid,
                        "vision": seen,
                        "raw_images": raws,
                        "document": document,
                        "formato": formato,
                        "model_override": modelo,
                    }
                    if _accepts_kwarg(s.agent, "lang"):
                        agent_kw["lang"] = lang
                    if _accepts_kwarg(s.agent, "on_stream"):
                        agent_kw["on_stream"] = progress.stream
                    return await s.agent(uid, tarea, **agent_kw)

                work_task = asyncio.create_task(_run_agent())
                cancel_view.bind(work_task, progress)
                answer = await work_task

            if cancel_view.cancelled:
                await cancel_view.cleanup_message()
                return
            cancel_view.stop()
            await webhook.add_usage(
                entry,
                answer.prompt_tokens,
                answer.completion_tokens,
                answer.tokens,
                **webhook.answer_usage_meta(answer),
            )
            await deliver(
                interaction,
                answer,
                s,
                private=privado,
                icons=client.icons,
                send_more=interaction.followup.send,
            )
            if hilo and not privado:
                try:
                    orig = await interaction.original_response()
                    if hasattr(orig, "create_thread"):
                        title = ("Agente: " + " ".join(tarea.split()))[:90]
                        thread = await orig.create_thread(name=title, auto_archive_duration=1440)
                        s.store.save_agent_thread(
                            thread.id,
                            uid,
                            modo,
                            answer.text,
                            answer.sources,
                            model_key=getattr(answer.model, "key", None) or modelo,
                        )
                        await thread.send(
                            "Hilo de seguimiento activo. Escribe aquí para continuar esta investigación "
                            "conservando las fuentes reunidas.",
                            allowed_mentions=NO_MENTIONS,
                        )
                except Exception:
                    pass
            updater = getattr(client, "update_presence", None)
            if callable(updater):
                await updater()
            await client.budget_notice()
        except asyncio.CancelledError:
            cancel_view.stop()
            if cancel_view.cancelled:
                await cancel_view.cleanup_message()
                return
            raise
        except (Denied, ProviderError) as error:
            cancel_view.stop()
            await webhook.add_error(entry, error)
            try:
                await interaction.edit_original_response(
                    content=str(error),
                    embed=None,
                    attachments=[],
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass
        except Exception:
            cancel_view.stop()
            log.exception("agent_work_failed")
            try:
                await interaction.edit_original_response(
                    content="...la señal se cortó durante la investigación. Inténtalo de nuevo.",
                    embed=None,
                    attachments=[],
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass

    if s.config.agent_enabled:
        agent_model_choices = [
            app_commands.Choice(name=m.label[:100], value=m.key)
            for m in s.catalog.allowed(premium=True)[:25]
        ]

        @tree.command(
            name="agent",
            description="Agente de investigación profunda [PREMIUM] con Tavily y razonamiento medium/high.",
        )
        @app_commands.describe(
            tarea="Qué quieres investigar, contrastar o resolver",
            modo="medium: investigación rápida (hasta 3 min) · high: profunda + doble verificación (hasta 6 min)",
            modelo="Opcional: usa otro modelo solo para este /agent (sin cambiar tu /modelo de chat)",
            imagen="Imagen opcional para analizar o editar",
            archivo="Documento opcional (PDF, CSV, JSON, Markdown, código o TXT hasta 5 MB)",
            formato="auto, resumen, tabla o informe completo",
            hilo="Abre un hilo propio para seguir preguntando con el contexto guardado",
            privado="Solo tú ves la respuesta",
        )
        @app_commands.choices(modelo=agent_model_choices)
        async def agent(
            interaction: discord.Interaction,
            tarea: str,
            modo: Literal["medium", "high"] = "medium",
            modelo: str | None = None,
            imagen: discord.Attachment | None = None,
            archivo: discord.Attachment | None = None,
            formato: Literal["auto", "resumen", "tabla", "informe"] = "auto",
            hilo: bool = False,
            privado: bool = False,
        ):
            uid = interaction.user.id
            gid = getattr(interaction, "guild_id", None)
            if hasattr(s, "effective_tier") and hasattr(s, "is_paid"):
                eff_tier, rank_badge = s.effective_tier(uid, guild_id=gid)
                can_agent = bool(s.is_paid(uid, guild_id=gid))
            else:
                can_agent = bool(s.is_premium(uid))
                eff_tier = "premium" if can_agent else "freemium"
                rank_badge = "[PREMIUM]" if can_agent else "[FREEMIUM]"
            if not can_agent:
                await respond(
                    interaction,
                    "El comando `/agent` (razonamiento `medium`/`high` + API de Tavily + imágenes web) "
                    "es exclusivo para rangos de pago (**`[BASIC]`**, **`[PRO]`**, **`[PREMIUM]`**, **`[MAX]`**, **`[ULTRA]`**). "
                    f"Tu rango actual es **`{rank_badge}`**. Consulta `/perfil`.",
                    private=privado,
                )
                return
            if (archivo is not None or formato != "auto" or hilo) and not s.config.is_beta(uid):
                await respond(
                    interaction,
                    "Las opciones `archivo`, `formato` e `hilo` requieren v2.1 activo.",
                    private=privado,
                )
                return
            byok_agent_active = (
                modelo is None
                and hasattr(s, "byok")
                and s.byok.get_credentials(uid, active_only=True) is not None
            )
            aq = s.config.agent_quota_for(tier=eff_tier) or s.config.agent_quota
            profile = s.store.agent_profile(
                uid, quota=aq, days=s.config.agent_days
            )
            if not byok_agent_active and profile["remaining"] <= 0:
                await respond(
                    interaction,
                    f"**Agentic quota agotada**: {profile['requests']}/{profile['quota']} usos en "
                    f"{profile['days']} días. Se libera <t:{profile['reset_at']}:R>.",
                    private=privado,
                )
                return

            async def confirmed(button_interaction):
                await agent_work(
                    button_interaction,
                    tarea,
                    modo,
                    modelo,
                    imagen,
                    archivo,
                    formato,
                    hilo,
                    privado,
                )

            await interaction.response.send_message(
                "¿Estás seguro que quieres utilizar el modo agent? Este consume muchos más tokens.\n"
                f"Modo: **{modo}** · "
                f"Agentic quota: **{profile['remaining']}/{profile['quota']}** usos en "
                f"{profile['days']} días.",
                view=AgentConfirmView(confirmed, uid=uid),
                ephemeral=privado,
                allowed_mentions=NO_MENTIONS,
            )

    setup_group = app_commands.Group(
        name="setup",
        description="Configuración del servidor: idioma, prefijo, módulos y modelos sin censura.",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @setup_group.command(
        name="general",
        description="Configura idioma (7 idiomas) y prefijo del servidor (solo admins).",
    )
    @app_commands.describe(
        idioma="Idioma del sistema del bot, pasos CoT y respuestas de la IA en este servidor",
        prefix="Prefijo para comandos de texto (por defecto `.`, ej. `.`, `!`, `?`)",
    )
    @app_commands.choices(
        idioma=[
            app_commands.Choice(name="Español (predeterminado)", value="es"),
            app_commands.Choice(name="English", value="en"),
            app_commands.Choice(name="Français", value="fr"),
            app_commands.Choice(name="中文 (简体)", value="zh"),
            app_commands.Choice(name="日本語", value="ja"),
            app_commands.Choice(name="Português", value="pt"),
            app_commands.Choice(name="Deutsch", value="de"),
        ]
    )
    async def setup_general(
        interaction: discord.Interaction,
        idioma: str | None = None,
        prefix: str | None = None,
    ):
        gid = getattr(interaction, "guild_id", None)
        cur_lang = s.store.guild_language(gid)
        cur_prefix = s.store.guild_prefix(gid)
        if not gid:
            await respond(interaction, i18n.t(cur_lang, "setup_only_guild"), private=True)
            return
        perms = getattr(interaction.user, "guild_permissions", None)
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        is_adm = bool(
            getattr(perms, "administrator", False)
            or s.config.is_admin(uid)
            or getattr(getattr(interaction, "guild", None), "owner_id", None) == uid
        )
        if not is_adm:
            await respond(interaction, i18n.t(cur_lang, "setup_only_admin"), private=True)
            return
        view = SetupControlView(s, client.icons, gid)
        if idioma is None and prefix is None:
            await respond(
                interaction,
                i18n.t(
                    cur_lang,
                    "setup_status",
                    label=i18n.LANG_LABELS[cur_lang],
                    code=cur_lang,
                    prefix=cur_prefix,
                    cmd_model=i18n.primary_prefix_cmd(cur_lang, "modelo"),
                    cmd_profile=i18n.primary_prefix_cmd(cur_lang, "perfil"),
                ),
                view=view,
                private=False,
            )
            return
        new_lang = cur_lang
        new_prefix = cur_prefix
        if idioma is not None:
            new_lang = s.store.set_guild_language(gid, idioma)
        if prefix is not None:
            try:
                new_prefix = s.store.set_guild_prefix(gid, prefix)
            except ValueError:
                await respond(interaction, i18n.t(new_lang, "setup_bad_prefix"), private=True)
                return
        await respond(
            interaction,
            _check_prefix(client.icons)
            + i18n.t(
                new_lang,
                "setup_saved",
                label=i18n.LANG_LABELS[new_lang],
                code=new_lang,
                prefix=new_prefix,
                cmd_model=i18n.primary_prefix_cmd(new_lang, "modelo"),
                cmd_profile=i18n.primary_prefix_cmd(new_lang, "perfil"),
            ),
            view=view,
            private=False,
        )

    @setup_group.command(
        name="uncensored",
        description="Activa o desactiva los modelos sin censura (Abliterated) en este servidor (solo admins).",
    )
    @app_commands.describe(
        estado="activar: permite modelos Abliterated en este servidor · desactivar: solo disponibles por DM",
    )
    @app_commands.choices(
        estado=[
            app_commands.Choice(name="Activar en este servidor", value="activar"),
            app_commands.Choice(name="Desactivar (solo DMs)", value="desactivar"),
        ]
    )
    async def setup_uncensored(
        interaction: discord.Interaction,
        estado: str | None = None,
    ):
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        if not gid:
            await respond(
                interaction,
                "En mensajes privados (DM) los modelos sin censura (Abliterated) siempre están disponibles sin necesidad de activarlos.",
                private=True,
            )
            return
        perms = getattr(interaction.user, "guild_permissions", None)
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        is_adm = bool(
            getattr(perms, "administrator", False)
            or getattr(perms, "manage_guild", False)
            or s.config.is_admin(uid)
            or getattr(getattr(interaction, "guild", None), "owner_id", None) == uid
        )
        if not is_adm:
            perms_txt = perm_utils.format_perms(("administrator", "manage_guild"), lang=lang)
            await respond(
                interaction,
                f"No tienes permisos suficientes para configurar modelos sin censura. Permisos requeridos: {perms_txt}.",
                private=True,
            )
            return
        cur_enabled = s.store.is_guild_uncensored_enabled(gid)
        if estado is None:
            st_lbl = "**Activados**" if cur_enabled else "**Desactivados** (por defecto)"
            await respond(
                interaction,
                "",
                embed=card(
                    "Modelos sin censura (Abliterated)",
                    f"Estado en este servidor: {st_lbl}.\n\n"
                    "• Usa `/setup uncensored estado:activar` para permitir modelos Abliterated en este servidor.\n"
                    "• Usa `/setup uncensored estado:desactivar` para volver a desactivarlos.\n"
                    "• En mensajes privados (DM) siempre están disponibles para los usuarios.",
                ),
                private=False,
            )
            return
        new_enabled = str(estado).strip().lower() in ("activar", "on", "true", "1", "si", "sí", "enable")
        s.store.set_guild_uncensored(gid, new_enabled)
        if new_enabled:
            desc = (
                "Los modelos sin censura (**Abliterated**) han quedado **activados** en este servidor.\n"
                "Los miembros ya pueden seleccionarlos desde `/modelo` (sujetos a la política de tolerancia cero y a los ToS de Discord)."
            )
        else:
            desc = (
                "Los modelos sin censura (**Abliterated**) han quedado **desactivados** en este servidor.\n"
                "En mensajes privados (DM) siguen estando disponibles normalmente."
            )
        await respond(
            interaction,
            "",
            embed=card("Modelos sin censura (Abliterated)", desc),
            private=False,
        )

    @setup_group.command(
        name="modulos",
        description="Activa o desactiva módulos de Null en este servidor (admins y dueño).",
    )
    async def setup_modulos(interaction: discord.Interaction):
        gid = getattr(interaction, "guild_id", None)
        cur_lang = s.store.guild_language(gid)
        if not gid:
            await respond(interaction, i18n.t(cur_lang, "setup_only_guild"), private=True)
            return
        if not modules.is_setup_admin(interaction, s):
            await respond(
                interaction,
                "Solo administradores o el dueño del servidor pueden activar o desactivar módulos.",
                private=True,
            )
            return
        guild = getattr(interaction, "guild", None)
        emb = modules.build_modules_embed(s.store, guild, guild_id=int(gid), icons=client.icons)
        view = modules.SetupModulesView(s, client.icons, int(gid), guild=guild)
        await interaction.response.send_message(
            embed=emb,
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )

    @tree.command(name="modelo", description="Elige modelo para utilizar en tus preguntas")
    @app_commands.describe(
        nombre="Nombre o ID opcional del modelo para cambiar directamente (vacío = abrir panel)",
        privado="Solo tú ves la respuesta",
    )
    async def modelo(
        interaction: discord.Interaction,
        nombre: str | None = None,
        privado: bool = True,
    ):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        if nombre and nombre.strip():
            visible = _visible_models_for_user(s, uid, guild_id=gid)
            all_known = list(s.catalog.models.values()) if hasattr(s.catalog, "models") else visible
            matched = _resolve_model_query(visible, nombre) or _resolve_model_query(all_known, nombre)
            if matched is None:
                names_txt = ", ".join(
                    f"`{m.display_name() if hasattr(m, 'display_name') else m.label}`"
                    for m in visible[:12]
                )
                hint = f"\nModelos disponibles: {names_txt}" if names_txt else ""
                await respond(
                    interaction,
                    f"No encontré ningún modelo que coincida con `{nombre.strip()[:60]}`.{hint}",
                    private=True,
                )
                return
            await _apply_model_selection(
                interaction,
                s,
                client.icons,
                matched,
                lang=lang,
                onboarding=False,
                ephemeral=privado,
                is_select_callback=False,
            )
            return
        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=privado)
        picker_kw = {"lang": lang, "onboarding": False}
        if _accepts_kwarg(build_model_picker, "guild_id"):
            picker_kw["guild_id"] = gid
        embed, chart_file, view = await build_model_picker(
            s, uid, client.icons, **picker_kw
        )
        if embed is None:
            if deferred:
                await interaction.edit_original_response(
                    content=i18n.t(lang, "catalog_unavailable"), allowed_mentions=NO_MENTIONS
                )
            else:
                await respond(interaction, i18n.t(lang, "catalog_unavailable"), private=privado)
            return
        if deferred:
            try:
                kw = {"embed": embed, "view": view, "allowed_mentions": NO_MENTIONS}
                if chart_file is not None:
                    kw["attachments"] = [chart_file]
                await interaction.edit_original_response(**kw)
            finally:
                if chart_file is not None:
                    chart_file.close()
        elif chart_file is not None:
            try:
                await interaction.response.send_message(
                    embed=embed,
                    file=chart_file,
                    ephemeral=privado,
                    view=view,
                    allowed_mentions=NO_MENTIONS,
                )
            finally:
                chart_file.close()
        else:
            await respond(interaction, "", embed=embed, private=privado, view=view)

    async def modelo_nombre_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        visible = _visible_models_for_user(s, uid, guild_id=gid)
        needle = str(current or "").strip().casefold()
        choices: list[app_commands.Choice[str]] = []
        for m in visible:
            disp = m.display_name() if hasattr(m, "display_name") else m.label
            label = f"{disp} [VIP]" if getattr(m, "premium", False) else str(disp)
            hay = f"{label} {m.key} {m.id}".casefold()
            if not needle or needle in hay:
                choices.append(app_commands.Choice(name=label[:100], value=str(m.key)[:100]))
        return choices[:25]

    if hasattr(modelo, "autocomplete"):
        modelo.autocomplete("nombre")(modelo_nombre_autocomplete)

    @tree.command(
        name="tono",
        description="Elige cómo te habla: serio, amable, jodedor o personalizado ([PREMIUM]).",
    )
    @app_commands.describe(
        tono="serio · amable (normales) · jodedor (Abliterated) · personalizado ([PREMIUM])",
        estilo="Exclusivo [PREMIUM] (personalizado): describe cómo quieres que te hable",
        privado="Solo tú ves la respuesta",
    )
    async def tono(
        interaction: discord.Interaction,
        tono: Literal["serio", "amable", "jodedor", "personalizado"] | None = None,
        estilo: str | None = None,
        privado: bool = False,
    ):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        byok_creds = s.byok.get_credentials(uid, active_only=True) if hasattr(s, "byok") else None
        if byok_creds is not None:
            model = s.byok.build_model(byok_creds)
        else:
            try:
                model, _ = s.selected(uid, guild_id=gid)
            except Denied as e:
                await respond(interaction, str(e), private=privado)
                return
        try:
            actual = s.effective_tone(uid, model, guild_id=gid)
        except TypeError:
            actual = s.effective_tone(uid, model)
        clean_style = " ".join(str(estilo or "").split())[:300]
        if tono is None and clean_style:
            tono = "personalizado"
        if tono is None:
            if actual == "personalizado":
                saved_style = s.custom_tone(uid)
                await respond(
                    interaction,
                    i18n.t(lang, "tone_current_custom", style=saved_style),
                    private=privado,
                )
            else:
                await respond(
                    interaction,
                    i18n.t(lang, "tone_current", actual=actual),
                    private=privado,
                )
            return
        if tono == "personalizado":
            is_paid = s.is_paid(uid, guild_id=gid) if hasattr(s, "is_paid") else s.is_premium(uid)
            if not is_paid:
                vip = str(client.icons.get("vip") or "").strip()
                vip_pfx = f"{vip} " if vip else ""
                await respond(
                    interaction,
                    i18n.t(lang, "tone_personalizado_premium", vip=vip_pfx),
                    private=privado,
                )
                return
            target_style = clean_style or s.custom_tone(uid)
            if not target_style:
                await respond(
                    interaction,
                    i18n.t(lang, "tone_personalizado_need_style"),
                    private=privado,
                )
                return
            if prompts.content_gate(target_style):
                await respond(
                    interaction,
                    i18n.t(lang, "tone_personalizado_blocked"),
                    private=privado,
                )
                return
            s.store.set_user(uid, tone="personalizado", custom_tone=target_style)
            texto = _check_prefix(client.icons) + i18n.t(
                lang, "tone_personalizado_set", style=target_style
            )
            await respond(interaction, texto, private=privado)
            return
        if tono == "jodedor" and not model.uncensored:
            await respond(
                interaction,
                i18n.t(lang, "tone_only_abliterated"),
                private=privado,
            )
            return
        if tono == "amable" and model.uncensored:
            await respond(
                interaction,
                i18n.t(lang, "tone_only_normal"),
                private=privado,
            )
            return
        s.store.set_user(uid, tone=tono)
        key_map = {
            "jodedor": "tone_jodedor_set",
            "amable": "tone_amable_set",
            "serio": "tone_serio_set",
        }
        texto = _check_prefix(client.icons) + i18n.t(lang, key_map.get(tono, "tone_serio_set"))
        await respond(interaction, texto, private=privado)

    @tree.command(
        name="stream",
        description="Activa o desactiva la escritura en tiempo real (exclusivo [PREMIUM]).",
    )
    @app_commands.describe(
        estado="activar: escribe en directo · desactivar: muestra la respuesta completa al final",
        privado="Solo tú ves la respuesta",
    )
    async def stream_cmd(
        interaction: discord.Interaction,
        estado: Literal["activar", "desactivar"] | None = None,
        privado: bool = False,
    ):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        s.store.touch_user(uid, getattr(interaction.user, "name", None))
        vip = (client.icons or {}).get("vip")
        vip_prefix = f"{vip} " if vip else ""
        is_paid = s.is_paid(uid, guild_id=gid) if hasattr(s, "is_paid") else s.is_premium(uid)
        if not is_paid:
            await respond(
                interaction,
                i18n.t(lang, "stream_premium_only", vip=vip_prefix),
                private=privado,
            )
            return
        if estado is None:
            on = s.store.stream_enabled(uid)
            state_lbl = i18n.t(lang, "stream_on" if on else "stream_off")
            await respond(
                interaction,
                i18n.t(lang, "stream_status", vip=vip_prefix, state=state_lbl),
                private=privado,
            )
            return
        enabled = estado == "activar"
        s.store.set_stream_enabled(uid, enabled)
        state_lbl = i18n.t(lang, "stream_on" if enabled else "stream_off")
        await respond(
            interaction,
            _check_prefix(client.icons)
            + i18n.t(lang, "stream_saved", vip=vip_prefix, state=state_lbl),
            private=privado,
        )

    @tree.command(name="ping", description="Latencia del bot y de la API.")
    async def ping(interaction: discord.Interaction, privado: bool = False):
        inicio = time.perf_counter()
        await interaction.response.defer(thinking=True, ephemeral=privado)
        disco = (time.perf_counter() - inicio) * 1000
        await interaction.edit_original_response(
            content=f"Disco {disco:.0f} ms · gateway {interaction.client.latency * 1000:.0f} ms"
        )

    @tree.command(name="stats", description="Uso del bot y estado del servicio.")
    async def stats(interaction: discord.Interaction, privado: bool = False):
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        db = s.store.db
        total = db.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0]
        asks = db.execute("SELECT COUNT(*) FROM usage_events WHERE kind='ask'").fetchone()[0]
        imgs_legacy = db.execute("SELECT COUNT(*) FROM usage_events WHERE kind='image'").fetchone()[0]
        imgs_new = db.execute("SELECT COUNT(*) FROM image_events").fetchone()[0]
        imgs = imgs_legacy + imgs_new
        users = s.store.ai_users_count()
        guilds = len(interaction.client.guilds)
        voz = i18n.t(lang, "voice_on" if interaction.client.voice_clients else "voice_off")
        embed = card(
            i18n.t(lang, "stats_title"),
            i18n.t(
                lang,
                "stats_body",
                asks=asks,
                imgs=imgs,
                total=total,
                users=users,
                guilds=guilds,
                voz=voz,
            ),
        )
        await respond(interaction, "", embed=embed, private=privado)

    @tree.command(name="perfil", description="Consulta tu rango, modelo, tono, cuotas e imágenes.")
    @app_commands.describe(
        usuario="Usuario a consultar (por defecto tú).",
        usuario_id="ID numérico o mención de cualquier usuario de Discord.",
        privado="Solo tú ves la respuesta",
    )
    async def perfil(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        usuario_id: str | None = None,
        privado: bool = False,
    ):
        gid = getattr(interaction, "guild_id", None)
        lang = i18n.normalize_lang(s.store.guild_language(gid))
        if usuario_id and info_snipe._parse_user_id(str(usuario_id).strip()) is None:
            await respond(
                interaction,
                "ID de usuario inválido. Introduce un ID numérico de Discord o una mención válida (`<@ID>`).",
                private=True,
            )
            return

        deferred = _can_defer(interaction)
        if deferred:
            await interaction.response.defer(thinking=True, ephemeral=privado)

        target_user, _fetched, err = await info_snipe._resolve_user_by_args(
            client,
            interaction,
            usuario,
            usuario_id,
            fetch_full=False,
        )
        if err or target_user is None:
            msg_err = err or "No se encontró el usuario indicado."
            if deferred:
                await interaction.edit_original_response(
                    content=msg_err,
                    allowed_mentions=NO_MENTIONS,
                )
            else:
                await respond(interaction, msg_err, private=True)
            return

        uid = int(target_user.id)
        caller_uid = int(interaction.user.id)
        viewing_other = uid != caller_uid
        caller_is_admin = s.config.is_admin(caller_uid)

        byok_creds = (
            s.byok.get_credentials(uid, active_only=True) if hasattr(s, "byok") else None
        )
        byok_info = _active_byok_card_info(s, uid)
        if byok_info and viewing_other:
            byok_info = {**byok_info, "key_hint": ""}
        model = None
        if byok_creds is not None:
            model = s.byok.build_model(byok_creds)
        else:
            try:
                model, _ = s.selected(uid, guild_id=gid)
            except Denied:
                pass

        if hasattr(s, "effective_tier"):
            eff_tier, rank = s.effective_tier(uid, guild_id=gid)
            paid = s.is_paid(uid, guild_id=gid)
            premium = s.is_premium(uid, guild_id=gid)
        else:
            premium = s.is_premium(uid)
            paid = premium
            eff_tier = "premium" if premium else "freemium"
            rank = "[PREMIUM]" if premium else "[FREEMIUM]"
        beta = s.config.is_beta(uid)
        quota_tier = eff_tier if beta else "freemium"
        models = s.catalog.allowed(premium=paid)
        fast = next((m for m in models if not m.uncensored), None)
        abl = next((m for m in models if m.uncensored), None)

        fast_keys = s.catalog.group(fast) if fast else ()
        abl_keys = s.catalog.group(abl) if abl else ()
        fast_ref = model if (model is not None and not getattr(model, "uncensored", False)) else fast
        q_fast, h_fast = s.config.quota_for(gid, free=bool(fast_ref and fast_ref.zero_cost), tier=quota_tier)
        p_fast = s.store.profile(uid, quota=q_fast, hours=h_fast, models=fast_keys) if fast_keys else None
        q_abl, h_abl = s.config.quota_for(
            gid, free=bool(abl and abl.zero_cost), uncensored=True, tier=quota_tier
        )
        p_abl = s.store.profile(uid, quota=q_abl, hours=h_abl, models=abl_keys) if abl_keys else None
        img_quota = s.config.image_quota_for(tier=quota_tier)
        p_img = s.store.image_profile(uid, quota=img_quota, hours=s.config.quota_hours)
        aud_quota = s.config.audio_quota_for(tier=quota_tier)
        p_aud = s.store.audio_profile(uid, quota=aud_quota, hours=s.config.quota_hours)
        aud_max_s = s.config.audio_max_seconds_for(
            tier=quota_tier, admin=s.config.is_admin(uid)
        )
        vq, vh = s.config.video_quota_for(tier=eff_tier)
        p_vid = {**s.store.video_profile(uid, kind="video", quota=vq, hours=vh), "hours": vh}
        aq, ah = s.config.animate_quota_for(tier=eff_tier)
        p_anim = {**s.store.video_profile(uid, kind="animate", quota=aq, hours=ah), "hours": ah}
        has_or_byok = bool(byok_creds is not None and getattr(byok_creds, "provider", "") == "openrouter")
        _vc_q, _vc_h = s.config.voice_calls_quota_for(tier=quota_tier)
        if has_or_byok:
            p_voice_calls = {
                "byok": True,
                "used_seconds": 0,
                "limit_minutes": 0,
                "hours": _vc_h,
                "exempt": True,
            }
        else:
            p_voice_calls = {
                **s.store.voice_live_profile(uid, bucket="all", quota_minutes=_vc_q, hours=_vc_h),
                "hours": _vc_h,
            }
        aq_agent = s.config.agent_quota_for(tier=eff_tier) or s.config.agent_quota
        p_agent = s.store.agent_profile(
            uid, quota=aq_agent, days=s.config.agent_days
        )
        strikes = s.store.image_strike_status(uid, max_strikes=s.config.image_max_strikes)
        base = p_fast or p_abl or s.store.profile(uid)
        u_row = s.store.user(uid)

        tono = s.effective_tone(uid, model, guild_id=gid) if (model and hasattr(s, "effective_tier")) else (s.effective_tone(uid, model) if model else "serio")
        show_mod_flags = (not viewing_other) or caller_is_admin
        profile_ban = (
            u_row["ban_reason"] if (show_mod_flags and u_row.get("banned")) else None
        )
        abl_ban = (
            (u_row.get("abliterated_ban_reason") or "Restringido").strip()
            if (show_mod_flags and u_row.get("abliterated_banned"))
            else None
        )
        st_on = s.store.stream_enabled(uid) if paid else None
        total_msgs = (p_fast["requests"] if p_fast else 0) + (p_abl["requests"] if p_abl else 0)

        avatar_bytes = await _fetch_avatar_bytes(target_user)
        uname = str(getattr(target_user, "name", "") or uid)
        dname = str(getattr(target_user, "display_name", "") or uname)

        chat_std = (
            {**p_fast, "hours": h_fast} if (fast and p_fast) else None
        )
        chat_abl = (
            {**p_abl, "hours": h_abl} if (abl and p_abl) else None
        )

        rpg_info = None
        rpg_rt = getattr(client, "rpg", None)
        if rpg_rt is not None:
            try:
                gprof = rpg_rt.get_global_profile(uid)
                raw_pet = gprof.get("active_pet")
                pet_payload = None
                if isinstance(raw_pet, dict):
                    pet_payload = {
                        **raw_pet,
                        "visual_variant": str(raw_pet.get("visual_variant") or "normal"),
                        "custom_avatar_path": str(raw_pet.get("custom_avatar_path") or "").strip() or None,
                    }
                elif raw_pet is not None:
                    pet_payload = raw_pet
                rpg_info = {
                    "level": int(gprof.get("level", 1) or 1),
                    "xp": int(gprof.get("level_xp", 0) or 0),
                    "next_xp": int(gprof.get("next_level_xp", 100) or 100),
                    "global_rank": gprof.get("global_rank"),
                    "credits": int(gprof.get("credits", 0) or 0),
                    "shards": int(gprof.get("shards", 0) or 0),
                    "active_pet": pet_payload,
                    "equipped_bg": str(gprof.get("equipped_bg") or "bg_default"),
                    "equipped_badge": gprof.get("equipped_badge"),
                    "equipped_badges": list(gprof.get("equipped_badges") or ()),
                    "custom_bg_path": str(gprof.get("custom_bg_path") or "").strip() or None,
                    "accent_hex": str(gprof.get("card_accent_hex") or "").strip() or None,
                    "dark_mode": bool(gprof.get("card_dark_mode", False)),
                    "visual_variant": (
                        str(pet_payload.get("visual_variant") or "normal")
                        if isinstance(pet_payload, dict)
                        else "normal"
                    ),
                }
            except Exception:
                log.debug("perfil_rpg_info_error user=%s", uid, exc_info=True)
                rpg_info = None

        card_png = await asyncio.to_thread(
            cards.render_profile_card,
            username=uname,
            display_name=dname,
            avatar_bytes=avatar_bytes,
            rank=rank,
            is_premium=paid,
            lang=lang,
            byok_info=byok_info,
            chat_std=chat_std,
            chat_abl=chat_abl,
            images_quota=p_img,
            voice_quota=p_aud,
            voice_max_s=aud_max_s,
            voice_calls_quota=p_voice_calls,
            video_quota=p_vid,
            animate_quota=p_anim,
            agent_quota=p_agent,
            agent_enabled=bool(s.config.agent_enabled),
            tokens_used=int(base.get("used", 0)),
            tokens_limit=int(base.get("token_limit", 0)),
            tokens_exempt=bool(base.get("exempt")),
            tone=tono,
            stream_enabled=st_on,
            searches=int(base.get("searches", 0)),
            total_msgs=total_msgs,
            total_imgs=int(p_img.get("requests", 0)),
            ban_reason=profile_ban,
            abl_ban_reason=abl_ban,
            strikes_points=int(strikes.get("points", 0)) if show_mod_flags else 0,
            strikes_max=int(strikes.get("max_strikes", 0)) if show_mod_flags else 0,
            rpg_info=rpg_info,
        )

        embed = discord.Embed(color=ACCENT)
        embed.set_image(url="attachment://perfil.png")
        card_file = discord.File(io.BytesIO(card_png), filename="perfil.png")
        try:
            if deferred:
                await interaction.edit_original_response(
                    content=None,
                    embed=embed,
                    attachments=[card_file],
                    allowed_mentions=NO_MENTIONS,
                )
            else:
                await interaction.response.send_message(
                    embed=embed,
                    file=card_file,
                    ephemeral=privado,
                    allowed_mentions=NO_MENTIONS,
                )
        finally:
            card_file.close()

    @tree.command(
        name="memoria",
        description="Tu memoria, contexto privado (DM), auto-compactación, exportación y borrado.",
    )
    @app_commands.describe(
        privado="Solo tú ves la respuesta",
        exportar="Descarga tus recuerdos y resumen DM como memoria.md (solo [PREMIUM])",
        auto_compactar="Activa o desactiva la compactación automática del chat privado (DM)",
        accion="ver: estado · compactar: resumir DM · limpiar_dm: vaciar DM · olvidar_todo: borrar todo",
    )
    async def memoria(
        interaction: discord.Interaction,
        privado: bool = False,
        exportar: bool = False,
        auto_compactar: Literal["activar", "desactivar"] | None = None,
        accion: Literal["ver", "compactar", "limpiar_dm", "olvidar_todo"] = "ver",
    ):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        if hasattr(s, "effective_tier") and hasattr(s, "is_paid"):
            eff_tier, _ = s.effective_tier(uid, guild_id=gid)
            paid = bool(s.is_paid(uid, guild_id=gid))
        else:
            paid = bool(s.is_premium(uid))
            eff_tier = "premium" if paid else "freemium"
        v21_paid = paid and s.config.is_beta(uid)
        cap = s.config.memory_limit_for(tier=eff_tier if s.config.is_beta(uid) else "freemium")
        dm_cap = s.config.dm_context_for(tier=eff_tier)

        if auto_compactar is not None:
            enabled = auto_compactar == "activar"
            s.store.set_dm_auto_compact(uid, enabled)
            state_lbl = i18n.t(lang, "dm_auto_on" if enabled else "dm_auto_off")
            await respond(
                interaction,
                _check_prefix(client.icons)
                + i18n.t(lang, "dm_auto_saved", state=state_lbl, cap=f"{dm_cap:,}"),
                private=privado,
            )
            return

        if accion == "olvidar_todo":
            s.store.forget(uid)
            s.store.db.execute("DELETE FROM style_cache WHERE user_id=?", (uid,))
            await respond(
                interaction,
                _check_prefix(client.icons) + i18n.t(lang, "memory_forgotten"),
                private=privado,
            )
            return

        if accion == "limpiar_dm":
            s.store.dm_clear(uid)
            await respond(
                interaction,
                _check_prefix(client.icons) + i18n.t(lang, "dm_cleared"),
                private=privado,
            )
            return

        if accion == "compactar":
            await interaction.response.defer(thinking=True, ephemeral=privado)
            try:
                res = await s.compact_dm(uid, lang=lang, keep_recent=4, force=True)
            except Denied as e:
                await interaction.edit_original_response(
                    content=str(e),
                    allowed_mentions=NO_MENTIONS,
                )
                return
            if res["compacted"] <= 0:
                await interaction.edit_original_response(
                    content=i18n.t(lang, "dm_compact_nothing"),
                    allowed_mentions=NO_MENTIONS,
                )
                return
            await interaction.edit_original_response(
                content=_check_prefix(client.icons)
                + i18n.t(
                    lang,
                    "dm_compacted_ok",
                    n=res["compacted"],
                    before=f"{res['before_tokens']:,}",
                    after=f"{res['after_tokens']:,}",
                    mems=res["memories_added"],
                ),
                allowed_mentions=NO_MENTIONS,
            )
            return

        rows = s.store.memories(uid, limit=cap)
        dm = s.store.dm_state(uid)
        if exportar:
            if not v21_paid:
                await respond(
                    interaction,
                    i18n.t(lang, "memory_export_premium"),
                    private=privado,
                )
                return
            if not rows and not dm["summary"] and dm["message_count"] == 0:
                await respond(interaction, i18n.t(lang, "memory_empty"), private=privado)
                return
            parts = ["# Memoria guardada\n"]
            if rows:
                parts.append("\n".join(f"{i}. {m}" for i, m in enumerate(rows, 1)) + "\n")
            else:
                parts.append("*(Sin recuerdos sueltos todavía.)*\n")
            if dm["summary"]:
                parts.append("\n## Resumen compactado del chat privado (DM)\n\n" + dm["summary"] + "\n")
            md = "\n".join(parts)
            fh = discord.File(io.BytesIO(md.encode("utf-8")), filename="memoria.md")
            try:
                await interaction.response.send_message(
                    i18n.t(lang, "memory_exported", n=len(rows), cap=cap),
                    file=fh,
                    ephemeral=privado,
                    allowed_mentions=NO_MENTIONS,
                )
            finally:
                fh.close()
            return

        if not rows and dm["total_tokens"] == 0 and dm["message_count"] == 0:
            await respond(interaction, i18n.t(lang, "memory_empty"), private=privado)
            return

        lines, total = [], 0
        for i, m in enumerate(rows, 1):
            line = f"{i}. {m}"
            if total + len(line) + 1 > 1250:
                lines.append(i18n.t(lang, "memory_more", n=len(rows) - i + 1))
                break
            lines.append(line)
            total += len(line) + 1
        auto_lbl = i18n.t(lang, "dm_auto_on" if dm["auto_compact"] else "dm_auto_off")
        dm_block = i18n.t(
            lang,
            "dm_status_block",
            used=f"{dm['total_tokens']:,}",
            cap=f"{dm_cap:,}",
            msgs=dm["message_count"],
            comps=dm["compactions"],
            auto=auto_lbl,
        )
        if dm["summary"]:
            preview = dm["summary"].replace("\n", " ")[:260]
            if len(dm["summary"]) > 260:
                preview += "…"
            dm_block += f"\n> {preview}"
        body = "\n".join(lines) if lines else i18n.t(lang, "memory_none_yet")
        await respond(
            interaction,
            i18n.t(lang, "memory_header", n=len(rows), cap=cap, body=body) + "\n\n" + dm_block,
            private=privado,
        )

    @tree.command(name="help", description="Guía de uso y comandos de Null.")
    async def help_cmd(interaction: discord.Interaction, privado: bool = False):
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        prefix = s.store.guild_prefix(gid)
        view, banner_file = help_ui.build_help_layout(
            client,
            user_id=interaction.user.id,
            guild_id=gid,
            lang=lang,
            prefix=prefix,
        )
        try:
            send_fn = getattr(getattr(interaction, "response", None), "send_message", None)
            if callable(send_fn):
                kw = {
                    "view": view,
                    "ephemeral": privado,
                    "allowed_mentions": NO_MENTIONS,
                }
                if banner_file is not None:
                    kw["file"] = banner_file
                await send_fn(**kw)
            else:
                await respond(interaction, "", view=view, private=privado)
        finally:
            if banner_file is not None:
                banner_file.close()
        if getattr(view, "message", None) is None:
            reply_msg = getattr(interaction, "_reply", None)
            if reply_msg is not None:
                view.message = reply_msg
            elif callable(getattr(interaction, "original_response", None)):
                try:
                    view.message = await interaction.original_response()
                except Exception:
                    view._last_interaction = interaction
            else:
                view._last_interaction = interaction

    alerta = app_commands.Group(
        name="alerta",
        description="Alertas [BASIC+] (cripto, stocks, temas por DM; RSS y redes sociales en canal o DM).",
    )

    def _alert_max_for(interaction) -> int:
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        if hasattr(s, "effective_tier"):
            eff_tier, _ = s.effective_tier(uid, guild_id=gid)
            return s.config.max_alerts_for(tier=eff_tier) or s.config.max_alerts_premium
        return s.config.max_alerts_premium

    def _is_guild_admin(interaction) -> bool:
        if not getattr(interaction, "guild_id", None) or not getattr(interaction, "guild", None):
            return False
        if getattr(interaction.guild, "owner_id", None) == interaction.user.id:
            return True
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)))

    async def require_premium_alert(interaction):
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = s.store.guild_language(gid)
        paid = s.is_paid(uid, guild_id=gid) if hasattr(s, "is_paid") else s.is_premium(uid)
        if paid and s.config.is_beta(uid):
            return True
        await respond(
            interaction,
            i18n.t(lang, "alert_premium_only"),
            private=False,
        )
        return False

    @alerta.command(name="cripto", description="Avisa por DM cuando una cripto cruza un precio en Binance.")
    @app_commands.describe(
        par="Ej. BTCUSDT, ETHUSDT o bitcoin",
        direccion="sube (>= precio) o baja (<= precio)",
        precio="Precio objetivo en USDT",
    )
    async def alerta_cripto(
        interaction: discord.Interaction,
        par: str,
        direccion: Literal["sube", "baja"],
        precio: float,
    ):
        if not await require_premium_alert(interaction):
            return
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        if precio <= 0:
            await respond(interaction, i18n.t(lang, "alert_price_positive"), private=False)
            return
        try:
            symbol = s.realtime.crypto_symbol(par)
            aid = s.store.add_alert(
                interaction.user.id,
                getattr(interaction, "channel_id", 0) or 0,
                kind="cripto",
                target=symbol,
                condition=direccion,
                threshold=precio,
                delivery="dm",
                guild_id=getattr(interaction, "guild_id", 0) or 0,
                max_alerts=_alert_max_for(interaction),
            )
            sign = ">=" if direccion == "sube" else "<="
            await respond(
                interaction,
                _check_prefix(client.icons)
                + i18n.t(
                    lang,
                    "alert_crypto_created",
                    aid=aid,
                    symbol=symbol,
                    sign=sign,
                    price=f"{precio:,.4f}",
                )
                + " *(aviso por DM)*",
                private=False,
            )
        except Exception as e:
            await respond(interaction, str(e), private=False)

    @alerta.command(
        name="stock",
        description="Avisa por DM cuando una acción, ETF o índice cruza un precio (Yahoo Finance).",
    )
    @app_commands.describe(
        ticker="Ej. AAPL, NVDA, TSLA, SPY, SAN.MC o nvidia",
        direccion="sube (>= precio) o baja (<= precio)",
        precio="Precio objetivo en la divisa del activo (ej. USD o EUR)",
    )
    async def alerta_stock(
        interaction: discord.Interaction,
        ticker: str,
        direccion: Literal["sube", "baja"],
        precio: float,
    ):
        if not await require_premium_alert(interaction):
            return
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        if precio <= 0:
            await respond(interaction, i18n.t(lang, "alert_price_positive"), private=False)
            return
        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            quote = await extras.stock_quote(ticker)
            symbol = quote["symbol"]
            aid = s.store.add_alert(
                interaction.user.id,
                getattr(interaction, "channel_id", 0) or 0,
                kind="stock",
                target=symbol,
                condition=direccion,
                threshold=precio,
                delivery="dm",
                guild_id=getattr(interaction, "guild_id", 0) or 0,
                max_alerts=_alert_max_for(interaction),
            )
            sign = ">=" if direccion == "sube" else "<="
            await interaction.edit_original_response(
                content=_check_prefix(client.icons)
                + i18n.t(
                    lang,
                    "alert_stock_created",
                    aid=aid,
                    name=quote["name"],
                    symbol=symbol,
                    sign=sign,
                    price=f"{precio:,.2f}",
                    currency=quote["currency"],
                    now=f"{quote['price']:,.2f}",
                )
                + " *(aviso por DM)*",
                allowed_mentions=NO_MENTIONS,
            )
        except Exception as e:
            await interaction.edit_original_response(content=str(e), allowed_mentions=NO_MENTIONS)

    @alerta.command(name="tema", description="Resumen periódico por DM de noticias sobre un tema.")
    @app_commands.describe(consulta="Tema a vigilar", horas="Cada cuántas horas avisar (6, 12 o 24)")
    async def alerta_tema(
        interaction: discord.Interaction,
        consulta: str,
        horas: Literal[6, 12, 24] = 24,
    ):
        if not await require_premium_alert(interaction):
            return
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        q = " ".join(consulta.split())[:140]
        if not q:
            await respond(interaction, i18n.t(lang, "alert_topic_missing"), private=False)
            return
        try:
            aid = s.store.add_alert(
                interaction.user.id,
                getattr(interaction, "channel_id", 0) or 0,
                kind="tema",
                target=q,
                interval_hours=horas,
                delivery="dm",
                guild_id=getattr(interaction, "guild_id", 0) or 0,
                max_alerts=_alert_max_for(interaction),
            )
            await respond(
                interaction,
                _check_prefix(client.icons)
                + i18n.t(lang, "alert_topic_created", aid=aid, q=q, horas=horas)
                + " *(aviso por DM)*",
                private=False,
            )
        except Exception as e:
            await respond(interaction, str(e), private=False)

    async def _rss_fuente_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        del interaction
        q = str(current or "").strip().lower()
        choices: list[app_commands.Choice[str]] = []
        for key, (label, _url) in alerts_feeds.RSS_PRESETS.items():
            if not q or q in key or q in label.lower():
                choices.append(app_commands.Choice(name=f"{label} ({key})", value=key))
            if len(choices) >= 25:
                break
        return choices

    @alerta.command(
        name="rss",
        description="Feed RSS/Atom automático (noticias, anime, cine, tech, GitHub, Reddit o cualquier web).",
    )
    @app_commands.autocomplete(fuente=_rss_fuente_autocomplete)
    @app_commands.describe(
        fuente="Elige un preset o pega la URL de una web/feed RSS (ej. xataka, ann, github:owner/repo)",
        intervalo="Frecuencia de comprobación (15m, 30m, 1h, 6h, 12h, 24h)",
        palabras="Opcional: palabras clave separadas por coma (ej. IA, ciberseguridad)",
        canal="Opcional (solo admins): canal del servidor donde publicar el feed",
        rol="Opcional (solo admins): rol a mencionar al publicar en un canal",
    )
    async def alerta_rss(
        interaction: discord.Interaction,
        fuente: str,
        intervalo: Literal["15m", "30m", "1h", "6h", "12h", "24h"] = "1h",
        palabras: str | None = None,
        canal: discord.TextChannel | None = None,
        rol: discord.Role | None = None,
    ):
        if not await require_premium_alert(interaction):
            return
        gid = getattr(interaction, "guild_id", 0) or 0
        is_admin = _is_guild_admin(interaction)
        if (canal is not None or rol is not None) and not is_admin:
            await respond(
                interaction,
                "Solo administradores del servidor pueden elegir un canal o rol destino. "
                "Sin especificar `canal`, recibirás el feed por DM (o en el canal RSS por defecto del servidor).",
                private=True,
            )
            return

        target_cid = 0
        delivery = "dm"
        if canal is not None:
            target_cid = int(canal.id)
            delivery = "channel"
        elif gid:
            defaults = s.store.get_guild_alert_channels(gid)
            if defaults["rss_channel_id"] and is_admin:
                target_cid = defaults["rss_channel_id"]
                delivery = "channel"

        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            preset_label, resolved_url = alerts_feeds.resolve_rss_shortcut(fuente)
            res = await alerts_feeds.fetch_rss_feed(resolved_url, discover=True)
            title = preset_label or res.title or fuente[:80]
            seen_json = alerts_feeds.dump_seen_keys([it.key for it in res.items])
            interval_min = alerts_feeds.INTERVAL_MINUTES_MAP.get(intervalo, 60)
            kw_clean = ", ".join(k.strip() for k in str(palabras or "").split(",") if k.strip())[:180]
            aid = s.store.add_alert(
                interaction.user.id,
                target_cid,
                kind="rss",
                target=res.feed_url,
                interval_hours=max(1, interval_min // 60),
                interval_minutes=interval_min,
                title=title,
                keywords=kw_clean,
                seen_keys=seen_json,
                etag=res.etag,
                last_modified=res.last_modified,
                mention_role_id=int(rol.id) if (rol is not None and delivery == "channel") else 0,
                delivery=delivery,
                guild_id=gid,
                max_alerts=_alert_max_for(interaction),
            )
            dest_txt = f"<#{target_cid}>" if delivery == "channel" else "DM privado"
            latest_line = ""
            if res.items:
                top = res.items[0]
                latest_line = f"\n• **Último detectado:** [{top.title[:120]}]({top.link})" if top.link else f"\n• **Último detectado:** {top.title[:120]}"
            extra_kw = f"\n• **Filtro palabras:** `{kw_clean}`" if kw_clean else ""
            extra_rol = f"\n• **Rol mención:** {rol.mention}" if (rol is not None and delivery == "channel") else ""
            emb = card(
                f"Alerta RSS #{aid} activada",
                (
                    f"{_check_prefix(client.icons)}**{title}**\n"
                    f"• **Frecuencia:** cada `{intervalo}`\n"
                    f"• **Destino:** {dest_txt}{extra_kw}{extra_rol}{latest_line}"
                ),
            )
            emb.set_footer(text=f"Solo enviará publicaciones nuevas · /alerta borrar {aid}")
            await interaction.edit_original_response(embed=emb, allowed_mentions=NO_MENTIONS)
        except Exception as e:
            await interaction.edit_original_response(content=str(e), allowed_mentions=NO_MENTIONS)

    @alerta.command(
        name="social",
        description="Avisa cuando una cuenta publica en YouTube, Twitch, X, Instagram, TikTok, Bluesky, Reddit o GitHub.",
    )
    @app_commands.choices(
        plataforma=[
            app_commands.Choice(name="YouTube", value="youtube"),
            app_commands.Choice(name="Twitch (en directo)", value="twitch"),
            app_commands.Choice(name="X (Twitter)", value="x"),
            app_commands.Choice(name="Instagram", value="instagram"),
            app_commands.Choice(name="TikTok", value="tiktok"),
            app_commands.Choice(name="Bluesky", value="bluesky"),
            app_commands.Choice(name="Reddit", value="reddit"),
            app_commands.Choice(name="GitHub", value="github"),
        ]
    )
    @app_commands.describe(
        plataforma="Red social a vigilar",
        cuenta="Usuario, @handle o enlace del canal/perfil",
        intervalo="Frecuencia de comprobación (15m, 30m, 1h, 6h, 12h, 24h)",
        canal="Opcional (solo admins): canal del servidor donde publicar los avisos",
        rol="Opcional (solo admins): rol a mencionar al publicar en un canal",
    )
    async def alerta_social(
        interaction: discord.Interaction,
        plataforma: str,
        cuenta: str,
        intervalo: Literal["15m", "30m", "1h", "6h", "12h", "24h"] = "30m",
        canal: discord.TextChannel | None = None,
        rol: discord.Role | None = None,
    ):
        if not await require_premium_alert(interaction):
            return
        gid = getattr(interaction, "guild_id", 0) or 0
        is_admin = _is_guild_admin(interaction)
        if (canal is not None or rol is not None) and not is_admin:
            await respond(
                interaction,
                "Solo administradores del servidor pueden elegir un canal o rol destino. "
                "Sin especificar `canal`, recibirás los avisos por DM.",
                private=True,
            )
            return

        target_cid = 0
        delivery = "dm"
        if canal is not None:
            target_cid = int(canal.id)
            delivery = "channel"
        elif gid:
            defaults = s.store.get_guild_alert_channels(gid)
            if defaults["social_channel_id"] and is_admin:
                target_cid = defaults["social_channel_id"]
                delivery = "channel"

        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            plat = getattr(plataforma, "value", plataforma)
            res = await alerts_feeds.fetch_social_feed(plat, cuenta)
            seen_json = alerts_feeds.dump_seen_keys([it.key for it in res.items])
            interval_min = alerts_feeds.INTERVAL_MINUTES_MAP.get(intervalo, 30)
            aid = s.store.add_alert(
                interaction.user.id,
                target_cid,
                kind="social",
                target=res.feed_url,
                condition=str(plat),
                interval_hours=max(1, interval_min // 60),
                interval_minutes=interval_min,
                title=res.title,
                seen_keys=seen_json,
                etag=res.etag,
                last_modified=res.last_modified,
                mention_role_id=int(rol.id) if (rol is not None and delivery == "channel") else 0,
                delivery=delivery,
                guild_id=gid,
                max_alerts=_alert_max_for(interaction),
            )
            dest_txt = f"<#{target_cid}>" if delivery == "channel" else "DM privado"
            latest_line = ""
            if res.items:
                top = res.items[0]
                latest_line = f"\n• **Último detectado:** [{top.title[:120]}]({top.link})" if top.link else f"\n• **Último detectado:** {top.title[:120]}"
            extra_rol = f"\n• **Rol mención:** {rol.mention}" if (rol is not None and delivery == "channel") else ""
            emb = card(
                f"Alerta Social #{aid} activada",
                (
                    f"{_check_prefix(client.icons)}**{res.title}**\n"
                    f"• **Frecuencia:** cada `{intervalo}`\n"
                    f"• **Destino:** {dest_txt}{extra_rol}{latest_line}"
                ),
            )
            emb.set_footer(text=f"Solo avisará de publicaciones nuevas · /alerta borrar {aid}")
            await interaction.edit_original_response(embed=emb, allowed_mentions=NO_MENTIONS)
        except Exception as e:
            await interaction.edit_original_response(content=str(e), allowed_mentions=NO_MENTIONS)

    @alerta.command(
        name="canal",
        description="Configura el canal por defecto del servidor para alertas RSS y Social (solo admins).",
    )
    @app_commands.describe(
        tipo="Tipo de feed al que asignar canal por defecto",
        canal="Canal de texto destino (déjalo vacío para quitarlo y usar DM)",
    )
    async def alerta_canal(
        interaction: discord.Interaction,
        tipo: Literal["rss", "social", "ambos"] = "ambos",
        canal: discord.TextChannel | None = None,
    ):
        if not getattr(interaction, "guild_id", None) or not getattr(interaction, "guild", None):
            await respond(interaction, "Este comando solo funciona dentro de un servidor.", private=True)
            return
        if not _is_guild_admin(interaction):
            await respond(
                interaction,
                "Solo administradores del servidor pueden configurar los canales por defecto de `/alerta`.",
                private=True,
            )
            return
        gid = int(interaction.guild_id)
        updated = s.store.set_guild_alert_channel(gid, tipo, int(canal.id) if canal is not None else 0)
        rss_txt = f"<#{updated['rss_channel_id']}>" if updated["rss_channel_id"] else "DM privado"
        soc_txt = f"<#{updated['social_channel_id']}>" if updated["social_channel_id"] else "DM privado"
        emb = card(
            "Canales por defecto de alertas",
            (
                f"{_check_prefix(client.icons)}Configuración actualizada para este servidor.\n"
                f"• **RSS:** {rss_txt}\n"
                f"• **Social:** {soc_txt}\n"
                "• **Cripto / Stock / Tema:** siempre por **DM privado**"
            ),
        )
        await interaction.response.send_message(embed=emb, allowed_mentions=NO_MENTIONS)

    @alerta.command(name="listar", description="Muestra tus alertas activas.")
    async def alerta_listar(interaction: discord.Interaction):
        if not await require_premium_alert(interaction):
            return
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        rows = s.store.list_alerts(interaction.user.id)
        if not rows:
            await respond(interaction, i18n.t(lang, "alert_none"), private=False)
            return
        lines = []
        for r in rows:
            kind = r["kind"]
            if kind == "cripto":
                sign = ">=" if r["condition"] == "sube" else "<="
                lines.append(f"`#{r['id']}` · Cripto **{r['target']}** {sign} `{r['threshold']:,.4f} USDT` *(DM)*")
            elif kind == "stock":
                sign = ">=" if r["condition"] == "sube" else "<="
                lines.append(
                    i18n.t(
                        lang,
                        "alert_stock_row",
                        id=r["id"],
                        target=r["target"],
                        sign=sign,
                        price=f"{r['threshold']:,.2f}",
                    )
                    + " *(DM)*"
                )
            elif kind in ("rss", "social"):
                im = int(r.get("interval_minutes") or 0) or (int(r.get("interval_hours") or 1) * 60)
                lbl_int = f"{im}m" if im < 60 else f"{im // 60}h"
                dest = f"<#{r['channel_id']}>" if (r.get("delivery") == "channel" and r.get("channel_id")) else "DM"
                name = r.get("title") or r["target"]
                kw_part = f" · filtro `{r['keywords']}`" if r.get("keywords") else ""
                lines.append(f"`#{r['id']}` · {kind.upper()} **{name}** · cada `{lbl_int}` · {dest}{kw_part}")
            else:
                lines.append(
                    i18n.t(lang, "alert_topic_row", id=r["id"], target=r["target"], hours=r["interval_hours"])
                    + " *(DM)*"
                )
        await respond(interaction, "\n".join(lines), private=False)

    @alerta.command(name="borrar", description="Elimina una alerta activa por ID.")
    async def alerta_borrar(interaction: discord.Interaction, id: int):
        lang = s.store.guild_language(getattr(interaction, "guild_id", None))
        ok = s.store.delete_alert(
            interaction.user.id,
            id,
            guild_id=getattr(interaction, "guild_id", None),
            is_admin=_is_guild_admin(interaction),
        )
        prefix_ok = _check_prefix(client.icons) if ok else ""
        await respond(
            interaction,
            prefix_ok + i18n.t(lang, "alert_deleted" if ok else "alert_not_found", id=id),
            private=False,
        )

    ranking_group = app_commands.Group(
        name="ranking",
        description="Rankings de actividad de servidor (mensajes/voz/bumps) y ranking global de servidores.",
    )

    async def require_ranking_admin(interaction: discord.Interaction) -> bool:
        if not getattr(interaction, "guild_id", None) or not getattr(interaction, "guild", None):
            await respond(
                interaction,
                "El módulo `/ranking` solo se puede usar dentro de un servidor.",
                private=True,
            )
            return False
        if not ranking.is_guild_admin(interaction, s):
            await respond(
                interaction,
                "Solo los administradores del servidor pueden configurar `/ranking`.",
                private=True,
            )
            return False
        return True

    @ranking_group.command(
        name="setup",
        description="Abre el popup interactivo para configurar el ranking semanal y mensual.",
    )
    async def ranking_setup(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            ranking.RankingSetupModal(
                s,
                interaction.guild,
                icons=client.icons,
                fallback_channel_id=getattr(interaction.channel, "id", None),
            )
        )

    @ranking_group.command(
        name="embed",
        description="Abre el panel con vista previa en vivo y popups para personalizar el embed.",
    )
    async def ranking_embed(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        view = ranking.RankingCustomizerView(s, interaction.guild, kind="weekly", icons=client.icons)
        content, embed = view.build_preview(sample_uid=interaction.user.id)
        await interaction.response.send_message(
            content=content,
            embed=embed,
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )

    @ranking_group.command(
        name="ver",
        description="Muestra el ranking actual o del periodo anterior.",
    )
    @app_commands.describe(
        periodo="Periodo a consultar (semanal/mensual en curso o anterior)",
        privado="Mostrar solo para ti (por defecto: Sí)",
    )
    async def ranking_ver(
        interaction: discord.Interaction,
        periodo: Literal["semanal", "mensual", "semana_anterior", "mes_anterior"] = "semanal",
        privado: bool = True,
    ):
        if not await require_ranking_admin(interaction):
            return
        kind = "monthly" if periodo in ("mensual", "mes_anterior") else "weekly"
        use_current = periodo in ("semanal", "mensual")
        tz_name = getattr(s.config, "timezone", "Europe/Madrid")
        embed, _, _, data = ranking.build_guild_ranking_embed(
            s.store,
            interaction.guild,
            kind=kind,
            use_current=use_current,
            tz_name=tz_name,
            preview=False,
            icons=client.icons,
        )
        uids = [int(u) for u, _ in data.get("top_messages") or ()] + [
            int(u) for u, _ in data.get("top_voice") or ()
        ]
        if uids and getattr(interaction, "client", None) is not None:
            labels = await ranking.prefetch_ranking_member_names(
                interaction.client, interaction.guild, s.store, uids
            )
            if labels:
                embed, _, _, _ = ranking.build_guild_ranking_embed(
                    s.store,
                    interaction.guild,
                    kind=kind,
                    use_current=use_current,
                    tz_name=tz_name,
                    preview=False,
                    icons=client.icons,
                    user_labels=labels,
                )
        await respond(interaction, "", embed=embed, private=privado)

    @ranking_group.command(
        name="publicar",
        description="Publica ahora el ranking semanal o mensual directamente en el canal.",
    )
    @app_commands.describe(
        periodo="Qué ranking publicar ahora (semanal, mensual o ambos)",
        datos="Usar actividad del periodo en curso o del periodo anterior cerrado",
        canal="Canal destino (opcional; por defecto usa el canal configurado en /ranking setup)",
    )
    async def ranking_publicar(
        interaction: discord.Interaction,
        periodo: Literal["semanal", "mensual", "ambos"] = "semanal",
        datos: Literal["actual", "anterior"] = "actual",
        canal: discord.TextChannel | None = None,
    ):
        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        cfg = s.store.ranking_config(gid) or {}
        target = canal
        if target is None:
            cid = int(cfg.get("channel_id") or 0)
            target = interaction.guild.get_channel(cid) if cid else None
        if target is None:
            await respond(
                interaction,
                "No hay canal configurado. Indica `canal` o ejecuta primero `/ranking setup`.",
                private=True,
            )
            return
        tz_name = getattr(s.config, "timezone", "Europe/Madrid")
        kinds = ["weekly", "monthly"] if periodo == "ambos" else [
            "monthly" if periodo == "mensual" else "weekly"
        ]
        use_current = datos == "actual"
        sent = 0
        for kind in kinds:
            embed, _, _, data = ranking.build_guild_ranking_embed(
                s.store,
                interaction.guild,
                kind=kind,
                use_current=use_current,
                tz_name=tz_name,
                preview=False,
                icons=client.icons,
            )
            uids = [int(u) for u, _ in data.get("top_messages") or ()] + [
                int(u) for u, _ in data.get("top_voice") or ()
            ]
            if uids and getattr(interaction, "client", None) is not None:
                labels = await ranking.prefetch_ranking_member_names(
                    interaction.client, interaction.guild, s.store, uids
                )
                if labels:
                    embed, _, _, _ = ranking.build_guild_ranking_embed(
                        s.store,
                        interaction.guild,
                        kind=kind,
                        use_current=use_current,
                        tz_name=tz_name,
                        preview=False,
                        icons=client.icons,
                        user_labels=labels,
                    )
            try:
                await target.send(embed=embed, allowed_mentions=NO_MENTIONS)
                sent += 1
            except discord.HTTPException:
                await respond(
                    interaction,
                    f"No pude publicar el embed en {target.mention}. Revisa permisos del bot.",
                    private=True,
                )
                return
        await respond(
            interaction,
            _check_prefix(client.icons)
            + f"Publicado{'s' if sent > 1 else ''} **{sent}** ranking{'s' if sent > 1 else ''} en {target.mention}.",
            private=True,
        )

    @ranking_group.command(
        name="estado",
        description="Muestra la configuración, horarios y actividad registrada del ranking.",
    )
    async def ranking_estado(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        cfg = s.store.ranking_config(gid)
        tz_name = getattr(s.config, "timezone", "Europe/Madrid")
        now = ranking.now_local(tz_name)
        w_start, w_end, _, w_label = ranking.current_week_window(now)
        m_start, m_end, _, m_label = ranking.current_month_window(now)
        live_w = ranking.live_voice_map(s.store, gid, w_start, w_end, tz_name=tz_name, now_ts=int(now.timestamp()))
        live_m = ranking.live_voice_map(s.store, gid, m_start, m_end, tz_name=tz_name, now_ts=int(now.timestamp()))
        w_data = s.store.ranking_query(gid, w_start, w_end, limit=3, live_voice=live_w)
        m_data = s.store.ranking_query(gid, m_start, m_end, limit=3, live_voice=live_m)
        active_voice = len(s.store.ranking_voice_sessions(gid))

        if not cfg or not cfg.get("channel_id"):
            desc = (
                "El ranking automático aún no está configurado en este servidor.\n"
                "Usa `/ranking setup canal:#tu-canal` para activarlo.\n\n"
                f"**Seguimiento ya activo ({w_label}):** "
                f"**{w_data['total_messages']:,}** msgs · **{ranking.format_duration(w_data['total_voice'])}** en voz "
                f"(**{active_voice}** en voz ahora)."
            )
            await respond(interaction, "", embed=card("Estado de /ranking", desc), private=True)
            return

        wd = int(cfg.get("weekly_day", 0)) % 7
        hr = int(cfg.get("post_hour", 10))
        live_on = bool(cfg.get("live_mode"))
        status_txt = ("En vivo (cada 2 min)" if live_on else "Activo (publicación)") if cfg.get("enabled") else "Desactivado"
        sched = []
        if cfg.get("enabled") and live_on:
            msg_id = int(cfg.get("live_message_id") or 0)
            sched.append(
                "Modo: **2 embeds auto-actualizables cada 2 min**"
                + (f" · mensaje `{msg_id}`" if msg_id else "")
            )
            if cfg.get("weekly_enabled"):
                sched.append(f"Semanal: próximo reinicio <t:{ranking.next_week_reset_ts(now)}:R>")
            if cfg.get("monthly_enabled"):
                sched.append(f"Mensual: próximo reinicio <t:{ranking.next_month_reset_ts(now)}:R>")
        else:
            if cfg.get("enabled") and cfg.get("weekly_enabled"):
                sched.append(
                    f"Semanal: **{ranking.WEEKDAYS_ES[wd]} {hr:02d}:00** (próximo <t:{ranking.next_weekly_ts(now, wd, hr)}:R>)"
                )
            else:
                sched.append("Semanal: desactivado")
            if cfg.get("enabled") and cfg.get("monthly_enabled"):
                sched.append(
                    f"Mensual: **día 1 · {hr:02d}:00** (próximo <t:{ranking.next_monthly_ts(now, hr)}:R>)"
                )
            else:
                sched.append("Mensual: desactivado")

        ignored = cfg.get("ignored_channels") or []
        ignored_txt = ", ".join(f"<#{cid}>" for cid in ignored[:12]) or "ninguno"
        color_hex = f"#{int(cfg.get('embed_color', ACCENT)):06X}"
        medals_txt = " ".join(ranking.parse_medals(cfg.get("medals")))
        embed = card(
            f"Estado de /ranking · {interaction.guild.name}",
            f"Estado: **{status_txt}** · Canal: <#{cfg['channel_id']}> · Top **{cfg.get('top_n', 10)}**",
            color=int(cfg.get("embed_color", ACCENT)),
        )
        embed.add_field(name="Programación", value="\n".join(sched), inline=False)
        embed.add_field(
            name="Actividad registrada",
            value=(
                f"• **Esta semana ({w_label}):** {w_data['total_messages']:,} msgs · "
                f"{ranking.format_duration(w_data['total_voice'])} en voz\n"
                f"• **Este mes ({m_label}):** {m_data['total_messages']:,} msgs · "
                f"{ranking.format_duration(m_data['total_voice'])} en voz\n"
                f"• **Sesiones de voz en vivo ahora:** {active_voice}"
            ),
            inline=False,
        )
        embed.add_field(
            name="Estilo y filtros",
            value=(
                f"Color: `{color_hex}` · Medallas: {medals_txt}\n"
                f"Roles del Top: {ranking.format_roles_summary(cfg)}\n"
                f"Canal AFK: **{'Contado' if cfg.get('count_afk') else 'Ignorado'}** · "
                f"Canales ignorados: {ignored_txt}"
            ),
            inline=False,
        )
        await respond(interaction, "", embed=embed, private=True)

    @ranking_group.command(
        name="roles",
        description="Abre el popup para asignar un rol automático al Top 1 o al Top 3.",
    )
    async def ranking_roles(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            ranking.RankingRolesModal(s, interaction.guild, icons=client.icons)
        )

    @ranking_group.command(
        name="ignorar",
        description="Abre el popup para elegir canales de texto o voz excluidos del ranking.",
    )
    async def ranking_ignorar(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            ranking.RankingIgnoredModal(s, interaction.guild, icons=client.icons)
        )

    @ranking_group.command(
        name="reiniciar",
        description="Fuerza el reinicio de la leaderboard (semanal, mensual o todo).",
    )
    @app_commands.describe(
        alcance="Qué periodo reiniciar a cero: semana actual, mes actual o todo el histórico"
    )
    async def ranking_reiniciar(
        interaction: discord.Interaction,
        alcance: Literal["semanal", "mensual", "todo"] = "semanal",
    ):
        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        tz_name = getattr(s.config, "timezone", "Europe/Madrid")
        now = ranking.now_local(tz_name)
        now_ts = int(now.timestamp())
        lang = s.store.guild_language(gid)
        if alcance == "semanal":
            s_day, e_day, _, label = ranking.current_week_window(now, lang=lang)
            live_before = ranking.live_voice_map(s.store, gid, s_day, e_day, tz_name=tz_name, now_ts=now_ts)
            prev_data = s.store.ranking_query(gid, s_day, e_day, limit=3, live_voice=live_before)
            deleted = s.store.ranking_reset(gid, start_day=s_day, end_day=e_day, now_ts=now_ts)
            scope_txt = f"la leaderboard **semanal** ({label})"
            notice_kind = "weekly"
        elif alcance == "mensual":
            s_day, e_day, _, label = ranking.current_month_window(now, lang=lang)
            live_before = ranking.live_voice_map(s.store, gid, s_day, e_day, tz_name=tz_name, now_ts=now_ts)
            prev_data = s.store.ranking_query(gid, s_day, e_day, limit=3, live_voice=live_before)
            deleted = s.store.ranking_reset(gid, start_day=s_day, end_day=e_day, now_ts=now_ts)
            scope_txt = f"la leaderboard **mensual** ({label})"
            notice_kind = "monthly"
        else:
            label = ""
            live_before = ranking.live_voice_map(s.store, gid, "2000-01-01", "2099-12-31", tz_name=tz_name, now_ts=now_ts)
            prev_data = s.store.ranking_query(gid, "2000-01-01", "2099-12-31", limit=3, live_voice=live_before)
            deleted = s.store.ranking_reset(gid, now_ts=now_ts)
            scope_txt = "**todo el histórico** de la leaderboard"
            notice_kind = "all"

        cfg = s.store.ranking_config(gid)
        extra_bits = []
        if cfg and cfg.get("channel_id"):
            try:
                nid = await ranking.send_reset_announcement(
                    interaction.client,
                    interaction.guild,
                    cfg,
                    kind=notice_kind,
                    range_label=label,
                    data=prev_data,
                    delete_after_seconds=ranking.RESET_NOTICE_MANUAL_DELETE_S,
                    now_dt=now,
                )
                if nid:
                    extra_bits.append("aviso temporal enviado al canal")
                    cfg = s.store.ranking_config(gid) or cfg
            except Exception:
                pass
        if cfg and cfg.get("enabled") and cfg.get("live_mode"):
            try:
                if await ranking.sync_live_ranking_guild(interaction.client, interaction.guild, cfg, now_dt=now):
                    extra_bits.append("embeds en vivo actualizados")
            except Exception:
                pass
        if cfg:
            try:
                add_n, rem_n = await ranking.sync_ranking_roles_guild(
                    interaction.client, interaction.guild, cfg, now_dt=now
                )
                if add_n or rem_n:
                    extra_bits.append(f"roles sincronizados (+{add_n}/-{rem_n})")
            except Exception:
                pass
        suffix = f" ({', '.join(extra_bits)})." if extra_bits else "."
        await respond(
            interaction,
            _check_prefix(client.icons)
            + f"Reiniciada {scope_txt} · **{deleted}** registros borrados{suffix}",
            private=True,
        )

    @ranking_group.command(
        name="desactivar",
        description="Desactiva la publicación automática semanal, mensual o ambas.",
    )
    @app_commands.describe(tipo="Qué publicación automática desactivar")
    async def ranking_desactivar(
        interaction: discord.Interaction,
        tipo: Literal["ambos", "semanal", "mensual"] = "ambos",
    ):
        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        cfg = s.store.ranking_config(gid)
        if not cfg:
            await respond(interaction, "No hay ningún ranking configurado en este servidor.", private=True)
            return
        if tipo == "ambos":
            s.store.ranking_upsert(gid, enabled=0, weekly_enabled=0, monthly_enabled=0)
            msg = "Publicación automática semanal y mensual **desactivada**."
        elif tipo == "semanal":
            still_on = 1 if cfg.get("monthly_enabled") else 0
            s.store.ranking_upsert(gid, weekly_enabled=0, enabled=still_on)
            msg = "Publicación automática **semanal** desactivada."
        else:
            still_on = 1 if cfg.get("weekly_enabled") else 0
            s.store.ranking_upsert(gid, monthly_enabled=0, enabled=still_on)
            msg = "Publicación automática **mensual** desactivada."
        await respond(interaction, _check_prefix(client.icons) + msg, private=True)

    @ranking_group.command(
        name="bump",
        description="Configura o consulta el ranking de bumps en vivo, roles Top 1-3 y panel (admins).",
    )
    @app_commands.describe(
        periodo="Periodo a ver/reiniciar: semanal, mensual o total",
        accion="setup (popup) · panel · roles (Top 1-3) · estado · publicar · reiniciar · desactivar",
    )
    async def ranking_bump(
        interaction: discord.Interaction,
        periodo: Literal["semanal", "mensual", "total"] | None = None,
        accion: Literal["setup", "panel", "roles", "estado", "publicar", "reiniciar", "desactivar"] | None = None,
    ):
        # Compatibilidad directa: `/ranking bump periodo:semanal|mensual|total` muestra el ranking
        if accion is None and periodo is not None:
            get_cmd = getattr(tree, "get_command", None)
            bump_grp = get_cmd("bump") if callable(get_cmd) else None
            sub_get = getattr(bump_grp, "get_command", None)
            bump_ver = sub_get("ver") if callable(sub_get) else None
            if bump_ver is not None:
                await bump_ver.callback(interaction, periodo)
                return
            await respond(
                interaction,
                "El módulo de bumps no está disponible en este momento.",
                private=True,
            )
            return

        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        has_bump_tier = (
            s.is_paid(interaction.user.id, guild_id=gid)
            if hasattr(s, "is_paid")
            else s.is_premium(interaction.user.id)
        )
        if not has_bump_tier and accion not in ("desactivar", "reiniciar"):
            await respond(
                interaction,
                "El **sistema de ranking de bumps en vivo** requiere rango **`[BASIC]`** (personal) o **`[PRO]`** (servidor) "
                "(o superior: `[PREMIUM]` / `[MAX]` / `[ULTRA]`).\n"
                "Puedes conseguirlo en el servidor oficial de soporte: https://discord.gg/5ba26EBpCN",
                private=True,
            )
            return
        cfg = s.store.bump_ranking_config(gid)

        # Sin argumentos: abre el setup popup si no está configurado, o el panel interactivo si ya existe
        effective = accion or ("panel" if (cfg and cfg.get("channel_id")) else "setup")

        if effective == "setup":
            await interaction.response.send_modal(
                ranking.BumpRankingSetupModal(
                    s,
                    interaction.guild,
                    icons=client.icons,
                    fallback_channel_id=getattr(interaction.channel, "id", None),
                )
            )
            return

        if effective == "panel":
            view = community.make_tiered_bump_customizer_view(
                s,
                interaction.guild,
                kind="monthly" if periodo == "mensual" else "weekly",
                icons=client.icons,
            )
            content, embed = view.build_preview(sample_uid=interaction.user.id)
            await interaction.response.send_message(
                content=content,
                embed=embed,
                view=view,
                ephemeral=False,
                allowed_mentions=NO_MENTIONS,
            )
            return

        if effective == "roles":
            await interaction.response.send_modal(
                ranking.BumpRankingRolesModal(s, interaction.guild, icons=client.icons)
            )
            return

        if effective == "estado":
            tz_name = getattr(s.config, "timezone", "Europe/Madrid")
            embed = ranking.build_bump_ranking_status_embed(
                s.store, interaction.guild, tz_name=tz_name
            )
            await respond(interaction, "", embed=embed, private=True)
            return

        if effective == "publicar":
            cid = int((cfg or {}).get("channel_id") or 0)
            target = interaction.guild.get_channel(cid) if cid else interaction.channel
            if target is None:
                await respond(
                    interaction,
                    "No hay canal configurado. Ejecuta primero `/ranking bump accion:setup`.",
                    private=True,
                )
                return
            tz_name = getattr(s.config, "timezone", "Europe/Madrid")
            kinds = ["monthly"] if periodo == "mensual" else (
                ["weekly", "monthly"] if periodo == "total" else ["weekly"]
            )
            sent = 0
            for kind in kinds:
                embed, _, _, data = ranking.build_guild_bump_ranking_embed(
                    s.store,
                    interaction.guild,
                    kind=kind,
                    use_current=True,
                    tz_name=tz_name,
                    preview=False,
                    icons=client.icons,
                )
                uids = [int(u) for u, _ in data.get("top_bumps") or ()]
                if uids and getattr(interaction, "client", None) is not None:
                    labels = await ranking.prefetch_ranking_member_names(
                        interaction.client, interaction.guild, s.store, uids
                    )
                    if labels:
                        embed, _, _, _ = ranking.build_guild_bump_ranking_embed(
                            s.store,
                            interaction.guild,
                            kind=kind,
                            use_current=True,
                            tz_name=tz_name,
                            preview=False,
                            icons=client.icons,
                            user_labels=labels,
                        )
                try:
                    await target.send(embed=embed, allowed_mentions=NO_MENTIONS)
                    sent += 1
                except discord.HTTPException:
                    await respond(
                        interaction,
                        f"No pude publicar el embed en {target.mention}. Revisa permisos del bot.",
                        private=True,
                    )
                    return
            await respond(
                interaction,
                _check_prefix(client.icons)
                + f"Publicado{'s' if sent > 1 else ''} **{sent}** ranking{'s' if sent > 1 else ''} de bumps en {target.mention}.",
                private=True,
            )
            return

        if effective == "reiniciar":
            get_cmd = getattr(tree, "get_command", None)
            bump_grp = get_cmd("bump") if callable(get_cmd) else None
            sub_get = getattr(bump_grp, "get_command", None)
            bump_reset = sub_get("reset") if callable(sub_get) else None
            if bump_reset is not None:
                await bump_reset.callback(interaction, periodo or "semanal")
                return
            await respond(interaction, "El módulo de bumps no está disponible.", private=True)
            return

        if effective == "desactivar":
            if not cfg:
                await respond(
                    interaction,
                    "No hay ningún ranking de bumps configurado en este servidor.",
                    private=True,
                )
                return
            s.store.bump_ranking_upsert(gid, enabled=0, weekly_enabled=0, monthly_enabled=0)
            await respond(
                interaction,
                _check_prefix(client.icons) + "Ranking automático de bumps **desactivado**.",
                private=True,
            )
            return

    def _clean_guild_display_name(raw_name: str, gid: int) -> str:
        safe = re.sub(r"@(everyone|here)", lambda m: f"@\u200b{m.group(1)}", str(raw_name or f"Servidor {gid}"))
        safe = safe.replace("`", "").replace("\n", " ").strip()
        return safe[:42] or f"Servidor {gid}"

    def _collect_server_ranking_entries(sort_by: str = "xp") -> list[dict]:
        live_guilds = list(getattr(client, "guilds", ()) or ())
        name_map = {int(g.id): _clean_guild_display_name(getattr(g, "name", ""), int(g.id)) for g in live_guilds}
        guild_ids = [int(g.id) for g in live_guilds] if live_guilds else None
        rpg_rt = getattr(client, "rpg", None)
        xp_by_guild: dict[int, int] = {}
        if rpg_rt is not None and callable(getattr(getattr(rpg_rt, "storage", None), "get_all_guilds_total_server_xp", None)):
            try:
                xp_by_guild = rpg_rt.storage.get_all_guilds_total_server_xp()
            except Exception:
                xp_by_guild = {}
        rows = s.store.ranking_servers_snapshot(guild_ids=guild_ids, xp_by_guild=xp_by_guild)
        for row in rows:
            gid_r = int(row["guild_id"])
            row["name"] = name_map.get(gid_r, f"Servidor #{gid_r}")
        if sort_by == "ask":
            rows.sort(key=lambda r: (r["ask_count"], r["total_xp"], r["image_count"], r["name"].casefold()), reverse=True)
        elif sort_by == "imagenes":
            rows.sort(key=lambda r: (r["image_count"], r["total_xp"], r["ask_count"], r["name"].casefold()), reverse=True)
        else:
            rows.sort(key=lambda r: (r["total_xp"], r["ask_count"], r["image_count"], r["name"].casefold()), reverse=True)
        return rows

    def _build_server_ranking_embed(
        entries: list[dict],
        *,
        sort_by: str = "xp",
        page: int = 1,
        current_gid: int | None = None,
    ) -> tuple[discord.Embed, int, int]:
        per_page = 10
        total_pages = max(1, (len(entries) + per_page - 1) // per_page)
        cur_page = max(1, min(total_pages, int(page)))
        start = (cur_page - 1) * per_page
        chunk = entries[start : start + per_page]

        medals, _, _, trophy_url = ranking._ranking_icons(client.icons)
        sort_labels = {
            "xp": "XP total (mensajes)",
            "ask": "Comandos /ask",
            "imagenes": "Imágenes generadas",
        }
        total_xp_all = sum(int(e["total_xp"]) for e in entries)
        total_ask_all = sum(int(e["ask_count"]) for e in entries)
        total_img_all = sum(int(e["image_count"]) for e in entries)

        if not chunk:
            desc = "No hay servidores visibles en el ranking ahora mismo."
        else:
            lines: list[str] = [
                f"**{len(entries)}** servidores visibles · Orden: **{sort_labels.get(sort_by, 'XP total')}**\n"
                f"Totales: **`{total_xp_all:,}` XP** · **`{total_ask_all:,}` /ask** · **`{total_img_all:,}` imgs**\n"
            ]
            for idx, item in enumerate(chunk, start=start + 1):
                prefix_rank = medals[idx - 1] if idx <= 3 else f"`#{idx}`"
                here_tag = " *(este servidor)*" if current_gid and int(item["guild_id"]) == int(current_gid) else ""
                lines.append(
                    f"{prefix_rank} **{item['name']}**{here_tag}\n"
                    f"╰ **`{int(item['total_xp']):,}` XP** · **`{int(item['ask_count']):,}` /ask** · **`{int(item['image_count']):,}` imgs**"
                )
            desc = "\n".join(lines)

        emb = card(
            "Ranking Global de Servidores",
            desc,
            color=ACCENT,
            footer=f"Página {cur_page}/{total_pages} · Dueños: /mod rankingservers off para ocultar su servidor",
        )
        if trophy_url:
            emb.set_thumbnail(url=trophy_url)
        return emb, cur_page, total_pages

    def _resolve_btn_emoji(key: str) -> discord.Emoji | discord.PartialEmoji | None:
        raw = (client.icons or {}).get(key)
        if isinstance(raw, (discord.Emoji, discord.PartialEmoji)):
            return raw
        if isinstance(raw, str) and raw.startswith("<"):
            try:
                return discord.PartialEmoji.from_str(raw)
            except Exception:
                return None
        return None

    class ServerRankingView(discord.ui.View):
        def __init__(self, owner_id: int, *, sort_by: str = "xp", current_gid: int | None = None):
            super().__init__(timeout=180.0)
            self.owner_id = int(owner_id)
            self.sort_by = sort_by
            self.current_gid = current_gid
            self.page = 1
            self.total_pages = 1

            # Aplicar iconos blancos de Icons8 (Application Emojis) a los botones
            xp_em = _resolve_btn_emoji("rank_trophy")
            ask_em = _resolve_btn_emoji("help_ia")
            img_em = _resolve_btn_emoji("phoney_image")
            prev_em = _resolve_btn_emoji("ui_prev")
            next_em = _resolve_btn_emoji("ui_next")
            if xp_em is not None:
                self.btn_xp.emoji = xp_em
            if ask_em is not None:
                self.btn_ask.emoji = ask_em
            if img_em is not None:
                self.btn_img.emoji = img_em
            if prev_em is not None:
                self.btn_prev.emoji = prev_em
                self.btn_prev.label = None
            if next_em is not None:
                self.btn_next.emoji = next_em
                self.btn_next.label = None
            self._sync_buttons()

        def _sync_buttons(self) -> None:
            self.btn_xp.style = discord.ButtonStyle.primary if self.sort_by == "xp" else discord.ButtonStyle.secondary
            self.btn_ask.style = discord.ButtonStyle.primary if self.sort_by == "ask" else discord.ButtonStyle.secondary
            self.btn_img.style = discord.ButtonStyle.primary if self.sort_by == "imagenes" else discord.ButtonStyle.secondary
            self.btn_prev.disabled = self.page <= 1
            self.btn_next.disabled = self.page >= self.total_pages

        def render(self) -> discord.Embed:
            entries = _collect_server_ranking_entries(self.sort_by)
            emb, self.page, self.total_pages = _build_server_ranking_embed(
                entries,
                sort_by=self.sort_by,
                page=self.page,
                current_gid=self.current_gid,
            )
            self._sync_buttons()
            return emb

        async def _guard(self, interaction: discord.Interaction) -> bool:
            if int(interaction.user.id) != self.owner_id:
                await respond(interaction, "Solo quien abrió este ranking puede cambiar el orden o página.", private=True)
                return False
            return True

        @discord.ui.button(label="XP total", style=discord.ButtonStyle.primary, row=0)
        async def btn_xp(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.sort_by = "xp"
            self.page = 1
            await interaction.response.edit_message(embed=self.render(), view=self, allowed_mentions=NO_MENTIONS)

        @discord.ui.button(label="/ask", style=discord.ButtonStyle.secondary, row=0)
        async def btn_ask(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.sort_by = "ask"
            self.page = 1
            await interaction.response.edit_message(embed=self.render(), view=self, allowed_mentions=NO_MENTIONS)

        @discord.ui.button(label="Imágenes", style=discord.ButtonStyle.secondary, row=0)
        async def btn_img(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.sort_by = "imagenes"
            self.page = 1
            await interaction.response.edit_message(embed=self.render(), view=self, allowed_mentions=NO_MENTIONS)

        @discord.ui.button(label="Anterior", style=discord.ButtonStyle.secondary, row=1)
        async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.page = max(1, self.page - 1)
            await interaction.response.edit_message(embed=self.render(), view=self, allowed_mentions=NO_MENTIONS)

        @discord.ui.button(label="Siguiente", style=discord.ButtonStyle.secondary, row=1)
        async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
            if not await self._guard(interaction):
                return
            self.page = min(self.total_pages, self.page + 1)
            await interaction.response.edit_message(embed=self.render(), view=self, allowed_mentions=NO_MENTIONS)

    @ranking_group.command(
        name="servers",
        description="Ranking global de actividad de servidores (XP total de mensajes, /ask e imágenes).",
    )
    @app_commands.describe(ordenar="Métrica principal para ordenar: xp (por defecto), ask o imagenes")
    async def ranking_servers(
        interaction: discord.Interaction,
        ordenar: Literal["xp", "ask", "imagenes"] = "xp",
    ):
        view = ServerRankingView(
            interaction.user.id,
            sort_by=ordenar,
            current_gid=getattr(interaction, "guild_id", None),
        )
        embed = view.render()
        await interaction.response.send_message(
            embed=embed,
            view=view,
            allowed_mentions=NO_MENTIONS,
        )

    roleplay_group = app_commands.Group(
        name="roleplay",
        description="Personaje de roleplay con IA vía webhook (gratis o Abliterated/NSFW [PREMIUM] · admins).",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @roleplay_group.command(
        name="setup",
        description="Abre el popup para configurar canal, modelo, nombre, personalidad y objetivo.",
    )
    @app_commands.describe(imagen="Avatar opcional del personaje (también puedes subirlo con el botón Avatar)")
    async def roleplay_setup(
        interaction: discord.Interaction,
        imagen: discord.Attachment | None = None,
    ):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            roleplay.RoleplaySetupModal(
                s,
                interaction.guild,
                user_id=interaction.user.id,
                icons=client.icons,
                channel_id=getattr(interaction.channel, "id", None),
                initial_avatar_attachment=imagen,
            )
        )

    @roleplay_group.command(
        name="panel",
        description="Abre el panel de control de un canal de roleplay ya configurado.",
    )
    @app_commands.describe(canal="Canal de roleplay (opcional; por defecto el actual o el primero)")
    async def roleplay_panel(
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
    ):
        if not await require_ranking_admin(interaction):
            return
        gid = interaction.guild_id
        cfg = None
        if canal is not None:
            cfg = s.store.roleplay_get(canal.id)
        else:
            cfg = s.store.roleplay_get(getattr(interaction.channel, "id", 0))
            if cfg is None:
                items = s.store.roleplay_list(gid)
                cfg = items[0] if items else None
        if cfg is None or int(cfg["guild_id"]) != int(gid):
            await respond(
                interaction,
                "No hay ningún canal de roleplay configurado ahí. Usa `/roleplay setup`.",
                private=True,
            )
            return
        view = roleplay.RoleplayControlView(s, interaction.guild, int(cfg["channel_id"]), icons=client.icons)
        await interaction.response.send_message(
            embed=roleplay.build_roleplay_card(cfg, s.store, service=s),
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )

    @roleplay_group.command(
        name="listar",
        description="Lista todos los canales de roleplay configurados en este servidor.",
    )
    async def roleplay_listar(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        items = s.store.roleplay_list(interaction.guild_id)
        if not items:
            await respond(
                interaction,
                "No hay canales de roleplay configurados. Usa `/roleplay setup` para crear uno.",
                private=True,
            )
            return
        lines = []
        for it in items:
            cid = int(it["channel_id"])
            st = "Activo" if it.get("enabled") else "Pausado"
            users_n = s.store.roleplay_user_count(cid)
            eff_m, is_unc = roleplay.resolve_roleplay_model(s, it)
            m_lbl = eff_m.display_name() if eff_m else "Gratis ($0)"
            nsfw_tag = " · NSFW" if is_unc else ""
            lines.append(
                f"• <#{cid}> · **{it.get('webhook_name')}** ({st} · `{m_lbl}`{nsfw_tag}) · "
                f"{int(it.get('msg_count') or 0):,} msgs · {users_n} usuarios"
            )
        embed = card(
            f"Canales de /roleplay · {interaction.guild.name}",
            "\n".join(lines)[:3900],
            color=ACCENT,
        )
        await respond(interaction, "", embed=embed, private=True)

    @roleplay_group.command(
        name="reiniciar",
        description="Reinicia la memoria global, personal o total de un canal de roleplay.",
    )
    @app_commands.describe(
        canal="Canal de roleplay (por defecto el canal actual)",
        alcance="Qué memoria reiniciar: todo, global (historia) o personal (usuarios)",
    )
    async def roleplay_reiniciar(
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
        alcance: Literal["todo", "global", "personal"] = "todo",
    ):
        if not await require_ranking_admin(interaction):
            return
        cid = canal.id if canal is not None else getattr(interaction.channel, "id", 0)
        cfg = s.store.roleplay_get(cid)
        if not cfg or int(cfg["guild_id"]) != int(interaction.guild_id):
            await respond(
                interaction,
                "Ese canal no tiene roleplay configurado.",
                private=True,
            )
            return
        s.store.roleplay_reset_memory(cid, scope=alcance)
        await respond(
            interaction,
            _check_prefix(client.icons) + f"Memoria (**{alcance}**) reiniciada en <#{cid}>.",
            private=True,
        )

    @roleplay_group.command(
        name="desactivar",
        description="Elimina la configuración de roleplay de un canal.",
    )
    @app_commands.describe(canal="Canal de roleplay a desactivar (por defecto el actual)")
    async def roleplay_desactivar(
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
    ):
        if not await require_ranking_admin(interaction):
            return
        cid = canal.id if canal is not None else getattr(interaction.channel, "id", 0)
        cfg = s.store.roleplay_get(cid)
        if not cfg or int(cfg["guild_id"]) != int(interaction.guild_id):
            await respond(interaction, "Ese canal no tiene roleplay configurado.", private=True)
            return
        s.store.roleplay_delete(cid)
        await respond(
            interaction,
            _check_prefix(client.icons) + f"Roleplay eliminado del canal <#{cid}>.",
            private=True,
        )

    bienvenida_group = app_commands.Group(
        name="bienvenida",
        description="Bienvenidas cortas con IA gratis vía webhook con personalidad (solo admins).",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @bienvenida_group.command(
        name="setup",
        description="Abre el popup para configurar el webhook y personalidad de bienvenidas con IA.",
    )
    @app_commands.describe(imagen="Imagen opcional del webhook (también puedes subirla con el botón Imagen)")
    async def bienvenida_setup(
        interaction: discord.Interaction,
        imagen: discord.Attachment | None = None,
    ):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            roleplay.WelcomeSetupModal(
                s,
                interaction.guild,
                icons=client.icons,
                fallback_channel_id=getattr(interaction.channel, "id", None),
                initial_avatar_attachment=imagen,
            )
        )

    @bienvenida_group.command(
        name="estado",
        description="Muestra la configuración y controles de las bienvenidas con IA.",
    )
    async def bienvenida_estado(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.welcome_get(interaction.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await respond(
                interaction,
                "Las bienvenidas con IA aún no están configuradas. Usa `/bienvenida setup`.",
                private=True,
            )
            return
        view = roleplay.WelcomeControlView(s, interaction.guild, icons=client.icons)
        await interaction.response.send_message(
            embed=roleplay.build_welcome_card(cfg),
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )

    @bienvenida_group.command(
        name="probar",
        description="Envía una bienvenida de prueba generada por IA en el canal configurado.",
    )
    async def bienvenida_probar(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.welcome_get(interaction.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await respond(
                interaction,
                "Primero configura el canal y la personalidad con `/bienvenida setup`.",
                private=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok = await roleplay.send_welcome_for_member(interaction.client, interaction.user, is_test=True)
        if ok:
            await interaction.followup.send(
                _check_prefix(client.icons) + f"Bienvenida de prueba enviada en <#{cfg['channel_id']}>.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.followup.send(
                f"No pude enviar la bienvenida en <#{cfg['channel_id']}>. Revisa el permiso **Gestionar webhooks**.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @bienvenida_group.command(
        name="desactivar",
        description="Desactiva las bienvenidas automáticas con IA en este servidor.",
    )
    async def bienvenida_desactivar(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.welcome_get(interaction.guild_id)
        if not cfg:
            await respond(interaction, "No hay bienvenidas configuradas en este servidor.", private=True)
            return
        s.store.welcome_upsert(interaction.guild_id, enabled=0)
        await respond(
            interaction,
            _check_prefix(client.icons) + "Bienvenidas con IA desactivadas.",
            private=True,
        )

    logs_group = app_commands.Group(
        name="logs",
        description="Registra prompts y uso de IA de este servidor en un canal de logs (solo admins).",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @logs_group.command(
        name="setup",
        description="Abre el popup para elegir el canal de logs de prompts del servidor.",
    )
    async def logs_setup(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        await interaction.response.send_modal(
            roleplay.GuildLogsSetupModal(
                s,
                interaction.guild,
                icons=client.icons,
                fallback_channel_id=getattr(interaction.channel, "id", None),
            )
        )

    @logs_group.command(
        name="on",
        description="Activa los logs de prompts en el canal configurado de este servidor.",
    )
    async def logs_on(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.guild_log_get(interaction.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await respond(
                interaction,
                "Primero elige el canal de logs con `/logs setup`.",
                private=True,
            )
            return
        cid = int(cfg["channel_id"])
        wid = int(cfg.get("webhook_id") or 0)
        wtok = str(cfg.get("webhook_token") or "")
        warn = ""
        if not wid or not wtok:
            ch = interaction.guild.get_channel(cid)
            if ch is not None:
                try:
                    wid, wtok = await roleplay.ensure_channel_webhook(ch, default_name="Null Logs")
                except Exception:
                    warn = " Revisa el permiso **Gestionar webhooks** en ese canal."
        s.store.guild_log_upsert(
            interaction.guild_id, enabled=1, webhook_id=wid, webhook_token=wtok
        )
        await respond(
            interaction,
            _check_prefix(client.icons) + f"Logs del servidor **activados** en <#{cid}>.{warn}",
            private=True,
        )

    @logs_group.command(
        name="off",
        description="Desactiva temporalmente los logs de prompts en este servidor.",
    )
    async def logs_off(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.guild_log_get(interaction.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await respond(
                interaction,
                "Los logs no están configurados en este servidor.",
                private=True,
            )
            return
        s.store.guild_log_upsert(interaction.guild_id, enabled=0)
        await respond(
            interaction,
            _check_prefix(client.icons) + "Logs del servidor **desactivados**.",
            private=True,
        )

    @logs_group.command(
        name="estado",
        description="Muestra el estado y controles de `/logs` en este servidor.",
    )
    async def logs_estado(interaction: discord.Interaction):
        if not await require_ranking_admin(interaction):
            return
        cfg = s.store.guild_log_get(interaction.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await respond(
                interaction,
                "Los logs del servidor aún no están configurados. Usa `/logs setup`.",
                private=True,
            )
            return
        view = roleplay.GuildLogsControlView(s, interaction.guild, icons=client.icons)
        await interaction.response.send_message(
            embed=roleplay.build_guild_logs_card(cfg, interaction.guild.name),
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    tree.add_command(setup_group)
    tree.add_command(logs_group)
    tree.add_command(roleplay_group)
    tree.add_command(bienvenida_group)
    tree.add_command(ranking_group)
    tree.add_command(alerta)
    media_fx.register_media_commands(client)
    ai_tools.register_ai_tool_commands(client)
    info_snipe.register_info_snipe_commands(client)
    community.register_community_commands(client)
    help_ui.register_help_and_summary_commands(client)
    mod_audit.register_mod_audit_commands(client)
    security.register_security_commands(client)
    steal.register_steal_commands(client)
    byok.register_byok_commands(client)
    screenshot.register_screenshot_commands(client)
    voice_live.register_voice_commands(client)
    mimic.register_mimic_commands(client)
    webhook.register_webhook_commands(client)
    phoney_mod.register_phoney_command(client)
    rpg_runtime = getattr(client, "rpg", None)
    if rpg_runtime is not None:
        tier_getter = getattr(client, "resolve_rpg_tier", None)
        if not callable(tier_getter):
            def tier_getter(user_id: int, guild_id: int | None = None) -> str:
                if hasattr(s, "effective_tier"):
                    eff_t, _ = s.effective_tier(int(user_id), guild_id=guild_id)
                    return normalize_rpg_tier(eff_t)
                return "premium" if s.is_premium(int(user_id)) else "free"
        register_eco_shop_commands(tree, rpg_runtime, get_user_tier=tier_getter)
        register_pet_play_commands(tree, rpg_runtime, get_user_tier=tier_getter)
    if include_admin is None:
        include_admin = not bool(s.config.admin_token)
    if include_admin:
        register_admin(client)
    client.prefix_handlers = {
        "modelo": modelo,
        "tono": tono,
        "stream": stream_cmd,
        "ping": ping,
        "stats": stats,
        "perfil": perfil,
        "memoria": memoria,
        "olvida": memoria,
        "help": help_cmd,
        "setup": setup_general,
        "mimic": mimic.handle_prefix_command,
        "mmc": mimic.handle_prefix_command,
    }
