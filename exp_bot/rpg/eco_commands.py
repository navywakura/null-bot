"""Comandos slash y paneles interactivos `/eco`, `/shop` y `/xp` para Null v2.4.2."""

from __future__ import annotations

import asyncio
import inspect
import io
import logging
import math
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

import discord
from discord import app_commands
from PIL import Image, ImageOps

from .. import mimic
from ..present import ACCENT, card
from .cards import render_xp_card
from .catalog import (
    BADGE_CATALOG,
    BG_THEMES,
    GLOBAL_SHOP_ITEMS,
    RARITY_LABELS_ES,
    GlobalShopItem,
    get_tier_perks,
    level_from_xp,
    normalize_rpg_tier,
)
from .emojis import rpg_emoji
from .runtime import (
    MAX_CUSTOM_LORE_LINES,
    MAX_XP_BOOST_MULT,
    ActiveGameLockError,
    CooldownActiveError,
    GuildEconomyDisabledError,
    InsufficientFundsError,
    LimitReachedError,
    NotFoundError,
    RpgError,
    RpgRuntime,
)

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
_DEFAULT_ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"
_MAX_CUSTOM_IMAGE_BYTES = 5 * 1024 * 1024
_HEX_INPUT_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_ALLOWED_UPLOAD_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
_ALLOWED_UPLOAD_EXTS = (".png", ".jpg", ".jpeg", ".webp")

TierGetter = Callable[..., str | None | Awaitable[str | None]]

_CATEGORY_LABELS: dict[str, str] = {
    "egg": "Huevos",
    "incubator": "Incubadora",
    "crate": "Cajas Misteriosas",
    "pet_care": "Cuidado de Mascotas",
    "background": "Fondos de Perfil",
    "badge": "Insignias",
}

_CATEGORY_FILTER_MAP: dict[str, str | None] = {
    "todos": None,
    "huevos": "egg",
    "cajas": "crate",
    "incubadora": "incubator",
    "cuidado": "pet_care",
    "fondos": "background",
    "insignias": "badge",
}

_WORK_FLAVOR: tuple[str, ...] = (
    "Completaste un encargo técnico en el servidor.",
    "Optimizaste servidores locales y cobraste tu jornada.",
    "Atendiste pedidos en el mercado comunitario.",
    "Entregaste suministros puntualmente por todo el servidor.",
)

_ADVENTURE_FLAVOR: tuple[str, ...] = (
    "Exploraste las rutas fronterizas y hallaste un botín.",
    "Despejaste un sector olvidado y recuperaste reliquias.",
    "Escoltaste una caravana local sin contratiempos.",
    "Descubriste un alijo escondido en las afueras.",
)


# ---------------------------------------------------------------------------
# Utilidades comunes de formato, permisos y respuestas seguras
# ---------------------------------------------------------------------------


def _fmt_num(value: int | float) -> str:
    return f"{int(value):,}"


def _fmt_credits(value: int | float) -> str:
    return f"{rpg_emoji('rpg_credit')} {_fmt_num(value)}"


def _fmt_cap(cap: int | None) -> str:
    return "∞" if cap is None else str(int(cap))


def _resolve_data_dir(interaction: discord.Interaction, runtime: RpgRuntime) -> Path:
    cfg = getattr(getattr(getattr(interaction, "client", None), "service", None), "config", None)
    raw_dir = getattr(cfg, "data_dir", None)
    if raw_dir is not None:
        return Path(raw_dir)
    db_path = str(getattr(runtime.storage, "path", "") or "")
    if db_path and db_path != ":memory:":
        return Path(db_path).resolve().parent
    return Path("data")


def _normalize_static_image_bytes(
    raw_bytes: bytes,
    *,
    max_dim: tuple[int, int] = (1920, 1080),
) -> bytes:
    with Image.open(io.BytesIO(raw_bytes)) as im:
        fmt = str(getattr(im, "format", "") or "").upper()
        if fmt not in _ALLOWED_UPLOAD_FORMATS:
            raise ValueError("unsupported_format")
        if int(getattr(im, "n_frames", 1) or 1) > 1:
            raise ValueError("animated_not_allowed")
        if im.width < 16 or im.height < 16 or (im.width * im.height) > 25_000_000:
            raise ValueError("invalid_dimensions")
        clean = ImageOps.exif_transpose(im).convert("RGBA")
        clean.thumbnail(max_dim, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        clean.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


async def _validate_and_moderate_upload(
    interaction: discord.Interaction,
    attachment: discord.Attachment,
    *,
    max_dim: tuple[int, int] = (1920, 1080),
) -> tuple[bytes | None, str | None]:
    declared_size = int(getattr(attachment, "size", 0) or 0)
    if declared_size > _MAX_CUSTOM_IMAGE_BYTES:
        return (
            None,
            "La imagen supera el límite máximo de **5 MB**. Sube un PNG, JPG o WEBP más ligero.",
        )
    fname = str(getattr(attachment, "filename", "") or "").lower().split("?", 1)[0]
    ctype = str(getattr(attachment, "content_type", "") or "").lower().split(";", 1)[0].strip()
    if ctype and not ctype.startswith("image/"):
        return (
            None,
            "Formato no compatible. Sube una imagen estática en formato **PNG**, **JPG** o **WEBP**.",
        )
    if ctype == "image/gif" or fname.endswith(".gif"):
        return (
            None,
            "No se admiten GIFs animados para esta tarjeta. Sube una imagen estática **PNG**, **JPG** o **WEBP**.",
        )
    if fname and "." in fname and not fname.endswith(_ALLOWED_UPLOAD_EXTS) and not ctype:
        return (
            None,
            "Extensión no válida. Usa una imagen estática **PNG**, **JPG** o **WEBP** (máx. 5 MB).",
        )

    reader = getattr(attachment, "read", None)
    if not callable(reader):
        return None, "No se pudo leer el archivo adjunto."
    try:
        raw_bytes = await reader()
    except Exception:
        return None, "No se pudo descargar la imagen adjunta desde Discord. Inténtalo de nuevo."

    if not raw_bytes:
        return None, "El archivo adjunto está vacío."
    if len(raw_bytes) > _MAX_CUSTOM_IMAGE_BYTES:
        return (
            None,
            "La imagen supera el límite máximo de **5 MB**. Sube un PNG, JPG o WEBP más ligero.",
        )

    try:
        normalized_png = await asyncio.to_thread(
            _normalize_static_image_bytes,
            raw_bytes,
            max_dim=max_dim,
        )
    except ValueError as exc:
        if str(exc) == "animated_not_allowed":
            return (
                None,
                "Las imágenes animadas no están permitidas aquí. Sube una imagen estática **PNG**, **JPG** o **WEBP**.",
            )
        return (
            None,
            "Imagen no válida. Asegúrate de subir una imagen estática **PNG**, **JPG** o **WEBP** (mín. 16×16 px, máx. 5 MB).",
        )
    except Exception:
        return None, "No se pudo procesar la imagen subida. Prueba con otro archivo PNG o JPG."

    svc_cfg = getattr(getattr(getattr(interaction, "client", None), "service", None), "config", None)
    openai_key = str(getattr(svc_cfg, "openai_key", "") or "")
    se_user = str(getattr(svc_cfg, "sightengine_user", "") or "")
    se_secret = str(getattr(svc_cfg, "sightengine_secret", "") or "")
    allowed, _reason = await mimic.moderate_mimic_media_bytes(
        raw_bytes,
        openai_key=openai_key,
        sightengine_user=se_user,
        sightengine_secret=se_secret,
    )
    if not allowed:
        return (
            None,
            f"{rpg_emoji('rpg_lock')} La imagen fue rechazada por el filtro de seguridad "
            "(contenido NSFW, gráfico o no permitido). Elige otra imagen.",
        )
    return normalized_png, None


def _format_duration(seconds: int) -> str:
    sec = max(1, int(seconds))
    if sec < 60:
        return f"{sec}s"
    mins, rem_s = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    days, hours = divmod(hours, 24)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    if not parts and rem_s:
        parts.append(f"{rem_s}s")
    return " ".join(parts[:2])


def _utc_reset_info(now: int | None = None) -> tuple[str, int]:
    ts = int(now if now is not None else time.time())
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    nxt = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rem = max(1, int((nxt - dt).total_seconds()))
    return _format_duration(rem), int(nxt.timestamp())


def _text_bar(cur: int, total: int, width: int = 10) -> str:
    cap = max(1, int(total))
    ratio = max(0.0, min(1.0, int(cur) / float(cap)))
    filled = int(round(ratio * width))
    return f"[{'█' * filled}{'░' * (width - filled)}]"


def _display_name(user: Any) -> str:
    if user is None:
        return "Usuario"
    return (
        str(
            getattr(user, "display_name", None)
            or getattr(user, "global_name", None)
            or getattr(user, "name", None)
            or f"ID {getattr(user, 'id', 0)}"
        ).strip()[:64]
        or "Usuario"
    )


def _has_manage_guild(interaction: discord.Interaction) -> bool:
    user = getattr(interaction, "user", None)
    perms = getattr(user, "guild_permissions", None)
    if perms is None:
        return False
    return bool(getattr(perms, "manage_guild", False) or getattr(perms, "administrator", False))


async def _resolve_tier(
    get_user_tier: TierGetter | None,
    user_id: int,
    guild_id: int | None = None,
) -> str:
    if not callable(get_user_tier):
        return "free"
    try:
        sig = inspect.signature(get_user_tier)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(params) >= 2:
            res = get_user_tier(int(user_id), guild_id)
        else:
            res = get_user_tier(int(user_id))
        if inspect.isawaitable(res):
            res = await res
        return normalize_rpg_tier(str(res or "free"))
    except Exception:
        log.debug("Failed resolving user tier for user_id=%s", user_id, exc_info=True)
        return "free"


def _format_rpg_error(exc: Exception) -> str:
    if isinstance(exc, GuildEconomyDisabledError):
        return (
            f"{rpg_emoji('rpg_lock')} La economía local está desactivada en este servidor. "
            "Un administrador puede activarla con `/eco setup estado:activar`."
        )
    if isinstance(exc, CooldownActiveError):
        ready_ts = int(time.time()) + max(1, int(exc.remaining_seconds))
        base = str(exc).strip()
        if "00:00 UTC" in base:
            return f"{base} Disponible <t:{ready_ts}:R>."
        return f"Acción en enfriamiento. Disponible <t:{ready_ts}:R>."
    if isinstance(exc, ActiveGameLockError):
        return (
            f"{rpg_emoji('rpg_lock')} Tienes una partida activa (`{exc.active_game}`). "
            "Termínala antes de realizar esta operación."
        )
    if isinstance(exc, (InsufficientFundsError, LimitReachedError, NotFoundError, RpgError, ValueError)):
        return str(exc)
    return "Ocurrió un error al procesar la solicitud."


async def _send_reply(
    interaction: discord.Interaction,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
    file: discord.File | None = None,
    ephemeral: bool = False,
) -> None:
    kwargs: dict[str, Any] = {"ephemeral": ephemeral, "allowed_mentions": NO_MENTIONS}
    if content is not None:
        kwargs["content"] = content
    if embed is not None:
        kwargs["embed"] = embed
    if view is not None:
        kwargs["view"] = view
    if file is not None:
        kwargs["file"] = file

    resp = getattr(interaction, "response", None)
    if resp is not None and callable(getattr(resp, "is_done", None)) and resp.is_done():
        await interaction.followup.send(**kwargs)
    else:
        await interaction.response.send_message(**kwargs)


async def _send_error(interaction: discord.Interaction, message: str) -> None:
    embed = card("Aviso", message, color=ACCENT)
    await _send_reply(interaction, embed=embed, ephemeral=True)


def _parse_amount_input(raw: str) -> int | str:
    clean = str(raw or "").strip().lower()
    if clean in ("all", "todo", "max"):
        return "all"
    cleaned_num = clean.replace(",", "").replace(".", "").replace("_", "")
    if cleaned_num.isdigit():
        val = int(cleaned_num)
        if val > 0:
            return val
    raise ValueError("Indica una cantidad entera positiva o `all` / `todo`.")


_CUSTOM_EMOJI_MARKUP_RE = re.compile(r"<a?:([A-Za-z0-9_~-]+):\d+>")


def _local_sym(raw_symbol: str | None) -> str:
    sym = str(raw_symbol or "").strip()
    if sym in ("", "$", "🪙"):
        return rpg_emoji("rpg_local_coin")
    return sym


def _plain_sym(raw_symbol: str | None) -> str:
    sym = str(raw_symbol or "").strip()
    if not sym:
        return "$"
    cleaned = _CUSTOM_EMOJI_MARKUP_RE.sub(r"\1", sym).replace("<:", "").strip()
    return cleaned or "$"


def _item_badge(item: GlobalShopItem) -> str:
    if item.category == "egg":
        egg_type = str(item.effect.get("egg_type", "common")).lower()
        rar_key = f"rarity_{egg_type}" if egg_type in ("common", "rare", "epic", "mythic") else "rarity_common"
        return f"{rpg_emoji('rpg_egg')} {rpg_emoji(rar_key)}"
    if item.category == "incubator":
        return rpg_emoji(item.item_id, rpg_emoji("rpg_egg"))
    if item.category == "crate":
        crate_e = rpg_emoji("rpg_crate", "🎁")
        if item.item_id == "crate_galactic":
            rar_key = "rarity_mythic"
        elif item.item_id == "crate_stellar":
            rar_key = "rarity_epic"
        else:
            rar_key = "rarity_rare"
        return f"{crate_e} {rpg_emoji(rar_key)}"
    if item.category == "pet_care":
        fallback_key = (
            "stat_hygiene"
            if int(item.effect.get("hygiene", 0)) > 0
            else ("stat_hunger" if int(item.effect.get("hunger", 0)) > 0 else "stat_affection")
        )
        return rpg_emoji(item.item_id, rpg_emoji(fallback_key))
    if item.category == "background":
        if item.price_shards >= 15:
            return rpg_emoji("rarity_mythic")
        if item.price_shards >= 6:
            return rpg_emoji("rarity_epic")
        if item.price_shards >= 2:
            return rpg_emoji("rarity_rare")
        return rpg_emoji("rarity_common")
    if item.category == "badge":
        rar = "rarity_mythic" if item.price_shards >= 20 else ("rarity_epic" if item.price_shards >= 10 else "rarity_rare")
        return f"{rpg_emoji('rpg_trophy')} {rpg_emoji(rar)}"
    return ""


def _price_label_global(item: GlobalShopItem, *, rich: bool = False) -> str:
    parts: list[str] = []
    if rich:
        cr_e = rpg_emoji("rpg_credit")
        sh_e = rpg_emoji("rpg_shard")
        if item.price_credits > 0 or item.price_shards == 0:
            parts.append(f"{cr_e} {_fmt_num(item.price_credits)}")
        if item.price_shards > 0:
            parts.append(f"{sh_e} {_fmt_num(item.price_shards)}")
    else:
        if item.price_credits > 0 or item.price_shards == 0:
            parts.append(f"{_fmt_num(item.price_credits)} cr")
        if item.price_shards > 0:
            parts.append(f"{_fmt_num(item.price_shards)} sh")
    return " + ".join(parts)


def _find_shop_asset(item: GlobalShopItem, assets_dir: Path | None = None) -> Path | None:
    root = assets_dir or _DEFAULT_ASSETS_DIR
    candidates: list[Path] = []
    if item.asset_filename:
        candidates.append(root / "pets" / item.asset_filename)
        candidates.append(root / "cosmetics" / item.asset_filename)
    candidates.append(root / "cosmetics" / f"{item.item_id}.png")
    candidates.append(root / "pets" / f"{item.item_id}.png")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _resolve_member_label(interaction: discord.Interaction, user_id: int) -> str:
    uid = int(user_id)
    guild = getattr(interaction, "guild", None)
    if guild is not None and callable(getattr(guild, "get_member", None)):
        member = guild.get_member(uid)
        if member is not None:
            return _display_name(member)
    client = getattr(interaction, "client", None)
    if client is not None and callable(getattr(client, "get_user", None)):
        user = client.get_user(uid)
        if user is not None:
            return _display_name(user)
    return f"<@{uid}>"


def _resolve_role_label(guild: Any, role_id: int | None) -> str:
    if not role_id:
        return ""
    rid = int(role_id)
    if guild is not None and callable(getattr(guild, "get_role", None)):
        role = guild.get_role(rid)
        if role is not None:
            return f"@{role.name}"
    return f"<@&{rid}>"


# ---------------------------------------------------------------------------
# Vista base bloqueada al autor
# ---------------------------------------------------------------------------


class _AuthorLockedView(discord.ui.View):
    """Vista interactiva que solo permite clics al usuario que abrió el panel."""

    def __init__(self, author_id: int, *, timeout: float = 180.0) -> None:
        super().__init__(timeout=timeout)
        self.author_id = int(author_id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        if uid != self.author_id:
            await _send_reply(
                interaction,
                "Solo quien abrió este panel puede usar estos controles.",
                ephemeral=True,
            )
            return False
        return True


# ---------------------------------------------------------------------------
# 1. `/eco` — Builders, QuestView y Handlers Públicos (CERO PNGs)
# ---------------------------------------------------------------------------


def _build_quest_embed(
    user: Any,
    quests: list[dict[str, Any]],
    *,
    notice: str | None = None,
    now: int | None = None,
) -> tuple[discord.Embed, int]:
    completed = sum(1 for q in quests if q["completed"])
    claimable = sum(1 for q in quests if q["completed"] and not q["claimed"])
    _, reset_ts = _utc_reset_info(now)

    cr_e = rpg_emoji("rpg_credit")
    sh_e = rpg_emoji("rpg_shard")
    lines: list[str] = []
    for q in quests:
        prog = int(q["progress"])
        target = int(q["target"])
        bar = _text_bar(prog, target, width=8)
        rew = f"+{_fmt_num(q['reward_credits'])} {cr_e}"
        if int(q["reward_shards"]) > 0:
            rew += f" · +{q['reward_shards']} {sh_e}"
        if q["claimed"]:
            lines.append(f"`[x]` ~~{q['title']}~~ — Reclamada")
        elif q["completed"]:
            lines.append(f"`[x]` **{q['title']}** `{prog}/{target}` `{bar}` · **{rew}**")
        else:
            lines.append(f"`[ ]` **{q['title']}** `{prog}/{target}` `{bar}` · {rew}")

    trophy = f"{rpg_emoji('rpg_trophy')} " if completed == len(quests) and quests else ""
    header = (
        f"{trophy}Progreso diario: **{completed}/{len(quests)}** `{_text_bar(completed, max(1, len(quests)), 10)}`\n"
        f"Reinicio diario <t:{reset_ts}:R> (`00:00 UTC`)"
    )
    body = f"{header}\n\n" + "\n".join(lines)
    if notice:
        body = f"{body}\n\n{notice}"

    embed = card(
        f"Misiones Diarias · {_display_name(user)}",
        body,
        color=ACCENT,
        footer="Reclama tus misiones completadas antes de las 00:00 UTC.",
    )
    return embed, claimable


class QuestView(_AuthorLockedView):
    """Panel interactivo de misiones diarias con botón Reclamar."""

    def __init__(
        self,
        *,
        author_id: int,
        user: Any,
        runtime: RpgRuntime,
        get_user_tier: TierGetter | None = None,
        guild_id: int | None = None,
        claimable_count: int = 0,
    ) -> None:
        super().__init__(author_id)
        self.user = user
        self.runtime = runtime
        self.get_user_tier = get_user_tier
        self.guild_id = guild_id
        self.claim_button.disabled = claimable_count <= 0

    @discord.ui.button(label="Reclamar", style=discord.ButtonStyle.success)
    async def claim_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button[QuestView],
    ) -> None:
        tier = await _resolve_tier(self.get_user_tier, self.author_id, self.guild_id)
        try:
            res = self.runtime.claim_daily_quest(self.author_id, tier=tier)
        except RpgError as exc:
            await _send_error(interaction, _format_rpg_error(exc))
            return

        cr_e = rpg_emoji("rpg_credit")
        sh_e = rpg_emoji("rpg_shard")
        bonus_txt = ""
        if res["bonus_shards"] > 0:
            bonus_txt = f" (incluye **+{res['bonus_shards']} {sh_e}** bonus `{res['tier']}`)"
        notice = (
            f"{rpg_emoji('rpg_trophy')} Reclamadas **{len(res['claimed_slots'])}** misiones: "
            f"**+{_fmt_num(res['credits_awarded'])}** {cr_e} y "
            f"**+{res['shards_awarded']}** {sh_e}{bonus_txt}."
        )
        quests = self.runtime.get_daily_quests(self.author_id)
        embed, claimable = _build_quest_embed(self.user, quests, notice=notice)
        button.disabled = claimable <= 0
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


async def handle_eco_daily(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    usuario: discord.User | None = None,
    *,
    get_user_tier: TierGetter | None = None,
) -> None:
    invoker = interaction.user
    if usuario is not None and getattr(usuario, "bot", False):
        await _send_error(interaction, "No puedes regalar tu recompensa diaria a un bot.")
        return

    gid = getattr(getattr(interaction, "guild", None), "id", None)
    tier = await _resolve_tier(get_user_tier, invoker.id, gid)
    try:
        res = runtime.claim_daily(
            invoker.id,
            gift_to_user_id=usuario.id if usuario is not None else None,
            tier=tier,
        )
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    _, reset_ts = _utc_reset_info()
    cr_e = rpg_emoji("rpg_credit")
    sh_e = rpg_emoji("rpg_shard")
    if usuario is not None:
        bonus_sh = int(res.get("sender_bonus_shards", 0) or 0)
        tier_note = (
            f"*(+30% bonus por regalar · incluye +{bonus_sh} {sh_e} bonus `{res['tier']}`)*"
            if bonus_sh > 0
            else "*(+30% bonus por regalar)*"
        )
        desc = (
            f"Regalaste tu diario a **{_display_name(usuario)}**.\n\n"
            f"• **{_display_name(usuario)}** recibe: {cr_e} **+{_fmt_num(res['recipient_credits'])}** "
            f"y {sh_e} **+{res['recipient_shards']}** *(+20% bonus social)*\n"
            f"• **Tú** recibes: {cr_e} **+{_fmt_num(res['sender_credits'])}** "
            f"y {sh_e} **+{res['sender_shards']}** {tier_note}\n"
            f"• Racha actual: **{res['streak']} día(s)**\n"
            f"• Tu saldo global: {cr_e} **{_fmt_num(res['credits_after'])}** · {sh_e} **{_fmt_num(res['shards_after'])}**"
        )
        title = "Diario Global · Regalo Social"
    else:
        desc = (
            f"Recompensa reclamada correctamente.\n\n"
            f"• Recibido: {cr_e} **+{_fmt_num(res['sender_credits'])}** "
            f"y {sh_e} **+{res['sender_shards']}**\n"
            f"• Racha actual: **{res['streak']} día(s)**\n"
            f"• Saldo global: {cr_e} **{_fmt_num(res['credits_after'])}** · {sh_e} **{_fmt_num(res['shards_after'])}**"
        )
        title = "Diario Global"

    embed = card(
        title,
        desc,
        color=ACCENT,
    )
    embed.add_field(name="Próximo diario", value=f"<t:{reset_ts}:R>", inline=True)
    await _send_reply(interaction, embed=embed)


async def handle_eco_balance(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    usuario: discord.User | None = None,
) -> None:
    target = usuario or interaction.user
    profile = runtime.get_global_profile(target.id)

    cr_e = rpg_emoji("rpg_credit")
    sh_e = rpg_emoji("rpg_shard")
    embed = card(
        f"Balance · {_display_name(target)}",
        f"{rpg_emoji('rpg_trophy')} Nivel Global **{profile['level']}** · Rango **#{profile['global_rank'] or 1}**",
        color=ACCENT,
    )
    embed.add_field(
        name="Economía Global",
        value=(
            f"{cr_e} Créditos: **{_fmt_num(profile['credits'])}**\n"
            f"{sh_e} Shards: **{_fmt_num(profile['shards'])}**"
        ),
        inline=True,
    )

    guild = getattr(interaction, "guild", None)
    if guild is not None:
        settings = runtime.get_guild_settings(guild.id)
        if int(settings["enabled"]):
            gbal = runtime.get_guild_balance(guild.id, target.id)
            sym = _local_sym(gbal["currency_symbol"])
            embed.add_field(
                name=f"Economía Local ({gbal['currency_name']})",
                value=(
                    f"Efectivo: **{sym} {_fmt_num(gbal['cash'])}**\n"
                    f"{rpg_emoji('rpg_lock')} Banco: **{sym} {_fmt_num(gbal['bank'])}**\n"
                    f"Total: **{sym} {_fmt_num(gbal['total'])}**"
                ),
                inline=True,
            )
        else:
            embed.set_footer(text="Economía local desactivada en este servidor (/eco setup).")
    await _send_reply(interaction, embed=embed)


async def handle_eco_quest(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    get_user_tier: TierGetter | None = None,
) -> None:
    user = interaction.user
    quests = runtime.get_daily_quests(user.id)
    embed, claimable = _build_quest_embed(user, quests)
    guild_id = getattr(getattr(interaction, "guild", None), "id", None)
    view = QuestView(
        author_id=user.id,
        user=user,
        runtime=runtime,
        get_user_tier=get_user_tier,
        guild_id=guild_id,
        claimable_count=claimable,
    )
    await _send_reply(interaction, embed=embed, view=view)


async def handle_eco_setup(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    estado: Literal["activar", "desactivar"] | None = None,
    moneda: str | None = None,
    simbolo: str | None = None,
    efectivo_inicial: int | None = None,
    tarjeta_nivel: Literal["on", "off"] | None = None,
    canal_nivel: discord.TextChannel | None = None,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    if not _has_manage_guild(interaction):
        await _send_error(interaction, "Necesitas el permiso **Gestionar servidor** para configurar `/eco`.")
        return

    updates: dict[str, Any] = {}
    if estado is not None:
        updates["enabled"] = 1 if estado == "activar" else 0
    if moneda is not None:
        updates["currency_name"] = moneda
    if simbolo is not None:
        updates["currency_symbol"] = simbolo
    if efectivo_inicial is not None:
        updates["starting_cash"] = int(efectivo_inicial)
    if tarjeta_nivel is not None:
        updates["levelup_card_enabled"] = 1 if tarjeta_nivel == "on" else 0
    if canal_nivel is not None:
        updates["levelup_channel_id"] = int(canal_nivel.id)

    try:
        settings = runtime.update_guild_settings(guild.id, **updates)
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    status_txt = "Activada" if settings["enabled"] else "Desactivada"
    card_txt = "Activadas" if settings["levelup_card_enabled"] else "Desactivadas"
    ch_id = settings.get("levelup_channel_id")
    ch_txt = f"<#{int(ch_id)}>" if ch_id else "Canal actual"

    sym = _local_sym(settings["currency_symbol"])
    desc = (
        f"• Estado local: **{status_txt}**\n"
        f"• Moneda: **{sym} {settings['currency_name']}**\n"
        f"• Efectivo inicial: **{sym} {_fmt_num(settings['starting_cash'])}**\n"
        f"• Tarjetas de subida de nivel: **{card_txt}** ({ch_txt})\n"
        f"• Pagos `work`: {_fmt_num(settings['work_min'])}–{_fmt_num(settings['work_max'])} "
        f"(CD {_format_duration(settings['work_cd'])})\n"
        f"• Pagos `adventure`: {_fmt_num(settings['adv_min'])}–{_fmt_num(settings['adv_max'])} "
        f"(CD {_format_duration(settings['adv_cd'])})\n"
        f"• Pagos `crime`: {_fmt_num(settings['crime_min'])}–{_fmt_num(settings['crime_max'])} "
        f"(multa {int(round(float(settings['crime_fine_pct']) * 100))}%)"
    )
    embed = card(f"Configuración de Economía · {guild.name}", desc, color=ACCENT)
    await _send_reply(interaction, embed=embed)


async def handle_eco_work(interaction: discord.Interaction, runtime: RpgRuntime) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    try:
        res = runtime.local_work(guild.id, interaction.user.id)
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    custom_txt = str(res.get("custom_text") or "").strip()
    flavor = (
        custom_txt
        if custom_txt
        else _WORK_FLAVOR[int(interaction.user.id + res["reward"]) % len(_WORK_FLAVOR)]
    )
    desc = (
        f"{flavor}\n\n"
        f"• Ganancia: **+{sym} {_fmt_num(res['reward'])}**\n"
        f"• Efectivo: **{sym} {_fmt_num(res['cash'])}** · Banco: **{sym} {_fmt_num(res['bank'])}**"
    )
    await _send_reply(interaction, embed=card("Trabajo Local", desc, color=ACCENT))


async def handle_eco_adventure(interaction: discord.Interaction, runtime: RpgRuntime) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    try:
        res = runtime.local_adventure(guild.id, interaction.user.id)
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    flavor = _ADVENTURE_FLAVOR[int(interaction.user.id + res["reward"]) % len(_ADVENTURE_FLAVOR)]
    desc = (
        f"{flavor}\n\n"
        f"• Botín: **+{sym} {_fmt_num(res['reward'])}**\n"
        f"• Efectivo: **{sym} {_fmt_num(res['cash'])}** · Banco: **{sym} {_fmt_num(res['bank'])}**"
    )
    await _send_reply(interaction, embed=card("Aventura Local", desc, color=ACCENT))


async def handle_eco_crime(interaction: discord.Interaction, runtime: RpgRuntime) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    try:
        res = runtime.local_crime(guild.id, interaction.user.id)
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    custom_txt = str(res.get("custom_text") or "").strip()
    if res["success"]:
        outcome = f"El golpe salió limpio y obtuviste **+{sym} {_fmt_num(res['delta'])}**."
    else:
        fine = abs(int(res["delta"]))
        outcome = f"Te atraparon y pagaste una multa de **-{sym} {_fmt_num(fine)}**."
    headline = f"{custom_txt}\n{outcome}" if custom_txt else outcome
    desc = (
        f"{headline}\n\n"
        f"• Efectivo: **{sym} {_fmt_num(res['cash'])}** · Banco: **{sym} {_fmt_num(res['bank'])}**"
    )
    await _send_reply(interaction, embed=card("Crimen Local", desc, color=ACCENT))


async def handle_eco_rob(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    usuario: discord.User,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    if getattr(usuario, "bot", False):
        await _send_error(interaction, "No puedes robar a un bot.")
        return
    try:
        res = runtime.local_rob(guild.id, interaction.user.id, usuario.id)
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    if res["success"]:
        headline = (
            f"Robaste **+{sym} {_fmt_num(res['delta'])}** del efectivo de **{_display_name(usuario)}**."
        )
    else:
        fine = abs(int(res["delta"]))
        headline = (
            f"Fallaste el robo a **{_display_name(usuario)}** y pagaste **-{sym} {_fmt_num(fine)}** de multa."
        )
    desc = f"{headline}\n\n• Tu efectivo actual: **{sym} {_fmt_num(res['robber_cash'])}**"
    await _send_reply(interaction, embed=card("Robo Local", desc, color=ACCENT))


async def handle_eco_deposit(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    cantidad: str,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    try:
        parsed = _parse_amount_input(cantidad)
        res = runtime.local_deposit(guild.id, interaction.user.id, parsed)
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    desc = (
        f"{rpg_emoji('rpg_lock')} Depositaste **{sym} {_fmt_num(res['amount'])}** en el banco.\n\n"
        f"• Efectivo: **{sym} {_fmt_num(res['cash'])}**\n"
        f"• Banco: **{sym} {_fmt_num(res['bank'])}**"
    )
    await _send_reply(interaction, embed=card("Depósito Bancario", desc, color=ACCENT))


async def handle_eco_withdraw(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    cantidad: str,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    try:
        parsed = _parse_amount_input(cantidad)
        res = runtime.local_withdraw(guild.id, interaction.user.id, parsed)
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    desc = (
        f"{rpg_emoji('rpg_lock')} Retiraste **{sym} {_fmt_num(res['amount'])}** del banco.\n\n"
        f"• Efectivo: **{sym} {_fmt_num(res['cash'])}**\n"
        f"• Banco: **{sym} {_fmt_num(res['bank'])}**"
    )
    await _send_reply(interaction, embed=card("Retiro Bancario", desc, color=ACCENT))


async def handle_eco_income(interaction: discord.Interaction, runtime: RpgRuntime) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    roles = getattr(interaction.user, "roles", None) or ()
    role_ids = [int(r.id) for r in roles if getattr(r, "id", None)]
    try:
        res = runtime.collect_role_income(guild.id, interaction.user.id, role_ids)
    except RpgError as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    sym = _local_sym(res["currency_symbol"])
    lines: list[str] = []
    for entry in res["applied"]:
        amt = int(entry["amount"])
        sign = "+" if amt >= 0 else "-"
        kind = "Salario" if amt >= 0 else "Impuesto"
        rlabel = _resolve_role_label(guild, entry["role_id"])
        lines.append(f"• {rlabel} ({kind}): **{sign}{sym} {_fmt_num(abs(amt))}**")

    net = int(res["net_delta"])
    net_sign = "+" if net >= 0 else "-"
    desc = (
        "\n".join(lines)
        + f"\n\n• Balance neto: **{net_sign}{sym} {_fmt_num(abs(net))}**\n"
        + f"• Efectivo actual: **{sym} {_fmt_num(res['cash'])}**"
    )
    await _send_reply(interaction, embed=card("Ingresos por Rol", desc, color=ACCENT))


async def handle_eco_admin(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    accion: Literal[
        "config_pagos",
        "agregar_rol",
        "quitar_rol",
        "listar_roles",
        "dar",
        "quitar",
        "fijar",
        "textos_work",
        "textos_crime",
        "boost_xp",
    ],
    usuario: discord.User | None = None,
    cantidad: int | None = None,
    cuenta: Literal["efectivo", "banco"] = "efectivo",
    rol: discord.Role | None = None,
    actividad: Literal["work", "adventure", "crime", "rob"] | None = None,
    minimo: int | None = None,
    maximo: int | None = None,
    multa_pct: int | None = None,
    cooldown_seg: int | None = None,
    textos: str | None = None,
    canal_boost: discord.TextChannel | None = None,
    multiplicador: float | None = None,
    mult_finde: float | None = None,
    limpiar_canales_boost: bool = False,
    get_user_tier: TierGetter | None = None,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    if not _has_manage_guild(interaction):
        await _send_error(interaction, "Necesitas el permiso **Gestionar servidor** para usar `/eco admin`.")
        return

    tier = await _resolve_tier(get_user_tier, interaction.user.id, guild.id)
    perks = get_tier_perks(tier)

    try:
        if accion == "config_pagos":
            if actividad is None:
                await _send_error(interaction, "Indica la `actividad` (`work`, `adventure`, `crime` o `rob`).")
                return
            prefix = "adv" if actividad == "adventure" else actividad
            updates: dict[str, Any] = {}
            if actividad in ("work", "adventure", "crime"):
                if minimo is not None:
                    updates[f"{prefix}_min"] = int(minimo)
                if maximo is not None:
                    updates[f"{prefix}_max"] = int(maximo)
            if actividad in ("crime", "rob") and multa_pct is not None:
                updates[f"{prefix}_fine_pct"] = max(0.0, min(1.0, float(multa_pct) / 100.0))
            if cooldown_seg is not None:
                updates[f"{prefix}_cd"] = int(cooldown_seg)
            if not updates:
                await _send_error(
                    interaction,
                    "Proporciona al menos un valor (`minimo`, `maximo`, `multa_pct` o `cooldown_seg`).",
                )
                return
            settings = runtime.update_guild_settings(guild.id, **updates)
            desc = f"Parámetros de **{actividad}** actualizados."
            if actividad in ("work", "adventure", "crime"):
                desc += f"\n• Rango: **{_fmt_num(settings[f'{prefix}_min'])}–{_fmt_num(settings[f'{prefix}_max'])}**"
            if actividad in ("crime", "rob"):
                pct = int(round(float(settings[f"{prefix}_fine_pct"]) * 100))
                desc += f"\n• Multa: **{pct}%**"
            desc += f"\n• Enfriamiento: **{_format_duration(settings[f'{prefix}_cd'])}**"
            await _send_reply(interaction, embed=card("Eco Admin · Pagos", desc, color=ACCENT))
            return

        if accion == "agregar_rol":
            if rol is None or cantidad is None:
                await _send_error(
                    interaction,
                    "Indica `rol` y `cantidad` (positivo = salario, negativo = impuesto).",
                )
                return
            cd = int(cooldown_seg) if cooldown_seg is not None else 86400
            entry = runtime.set_role_income(guild.id, rol.id, int(cantidad), cd, tier=tier)
            incomes = runtime.list_role_incomes(guild.id)
            settings = runtime.get_guild_settings(guild.id)
            sym = _local_sym(settings["currency_symbol"])
            kind = "Salario" if entry["amount"] > 0 else "Impuesto"
            sign = "+" if entry["amount"] > 0 else "-"
            desc = (
                f"{kind} configurado para **@{rol.name}**:\n"
                f"• Monto: **{sign}{sym} {_fmt_num(abs(entry['amount']))}**\n"
                f"• Frecuencia: **{_format_duration(entry['cooldown_sec'])}**"
            )
            footer = f"Roles configurados: {len(incomes)}/{_fmt_cap(perks.max_role_incomes)} (tier {perks.tier})"
            await _send_reply(
                interaction,
                embed=card("Eco Admin · Rol de Ingreso", desc, color=ACCENT, footer=footer),
            )
            return

        if accion == "quitar_rol":
            if rol is None:
                await _send_error(interaction, "Indica el `rol` a eliminar.")
                return
            removed = runtime.remove_role_income(guild.id, rol.id)
            if not removed:
                await _send_error(interaction, f"El rol **@{rol.name}** no tenía salario/impuesto configurado.")
                return
            await _send_reply(
                interaction,
                embed=card(
                    "Eco Admin · Rol Eliminado",
                    f"Se eliminó el ingreso/impuesto del rol **@{rol.name}**.",
                    color=ACCENT,
                ),
            )
            return

        if accion == "listar_roles":
            incomes = runtime.list_role_incomes(guild.id)
            settings = runtime.get_guild_settings(guild.id)
            sym = _local_sym(settings["currency_symbol"])
            footer = f"Roles configurados: {len(incomes)}/{_fmt_cap(perks.max_role_incomes)} (tier {perks.tier})"
            if not incomes:
                await _send_reply(
                    interaction,
                    embed=card(
                        "Eco Admin · Salarios e Impuestos",
                        "No hay roles con salario o impuesto configurado.",
                        color=ACCENT,
                        footer=footer,
                    ),
                )
                return
            lines = []
            for entry in incomes:
                amt = int(entry["amount"])
                sign = "+" if amt > 0 else "-"
                rlabel = _resolve_role_label(guild, entry["role_id"])
                lines.append(
                    f"• {rlabel}: **{sign}{sym} {_fmt_num(abs(amt))}** · cada {_format_duration(entry['cooldown_sec'])}"
                )
            await _send_reply(
                interaction,
                embed=card("Eco Admin · Salarios e Impuestos", "\n".join(lines), color=ACCENT, footer=footer),
            )
            return

        if accion in ("textos_work", "textos_crime"):
            is_work = accion == "textos_work"
            field_key = "custom_work_texts" if is_work else "custom_crime_texts"
            label_es = "Trabajo (/eco work)" if is_work else "Crimen (/eco crime)"
            if textos is None:
                settings = runtime.get_guild_settings(guild.id)
                cur_lines = list(settings.get(field_key) or [])
                if not cur_lines:
                    body = (
                        f"Actualmente se usan los textos predeterminados para **{label_es}**.\n\n"
                        "• Para personalizar (servidor `[MAX]` / `[PREMIUM]+`), indica `textos` separando cada frase con `|`.\n"
                        "• Para restaurar los predeterminados, usa `textos: quitar`."
                    )
                else:
                    preview = "\n".join(f"`{idx}.` {ln}" for idx, ln in enumerate(cur_lines[:10], start=1))
                    extra = f"\n*…y {len(cur_lines) - 10} frase(s) más.*" if len(cur_lines) > 10 else ""
                    body = (
                        f"Frases personalizadas activas para **{label_es}** (**{len(cur_lines)}/{MAX_CUSTOM_LORE_LINES}**):\n\n"
                        f"{preview}{extra}"
                    )
                await _send_reply(
                    interaction,
                    embed=card(f"Eco Admin · Lore de {label_es}", body, color=ACCENT),
                )
                return

            raw_txt = str(textos).strip()
            if raw_txt.lower() in ("quitar", "reset", "limpiar", "default", "ninguno", "off"):
                parsed_lines: list[str] = []
            else:
                parsed_lines = [seg.strip() for seg in raw_txt.split("|") if seg.strip()]
                if not parsed_lines:
                    await _send_error(
                        interaction,
                        "Escribe al menos una frase (separadas por `|`) o `quitar` para restaurar los textos base.",
                    )
                    return

            updated_settings = runtime.set_guild_custom_texts(
                guild.id,
                tier=tier,
                work_texts=parsed_lines if is_work else None,
                crime_texts=None if is_work else parsed_lines,
            )
            saved = list(updated_settings.get(field_key) or [])
            if not saved:
                await _send_reply(
                    interaction,
                    embed=card(
                        f"Eco Admin · Lore de {label_es}",
                        f"Se restauraron las frases predeterminadas de **{label_es}**.",
                        color=ACCENT,
                    ),
                )
                return

            sample = "\n".join(f"• {ln}" for ln in saved[:6])
            more = f"\n*…y {len(saved) - 6} más.*" if len(saved) > 6 else ""
            await _send_reply(
                interaction,
                embed=card(
                    f"Eco Admin · Lore de {label_es}",
                    f"Guardadas **{len(saved)}/{MAX_CUSTOM_LORE_LINES}** frases personalizadas para **{label_es}**:\n\n{sample}{more}",
                    color=ACCENT,
                    footer="Lore personalizado del servidor [MAX]",
                ),
            )
            return

        if accion == "boost_xp":
            cur_settings = runtime.get_guild_settings(guild.id)
            if (
                canal_boost is None
                and multiplicador is None
                and mult_finde is None
                and not limpiar_canales_boost
            ):
                ch_ids = list(cur_settings.get("xp_boost_channels") or [])
                ch_txt = ", ".join(f"<#{cid}>" for cid in ch_ids[:15]) if ch_ids else "Ninguno"
                cm = float(cur_settings.get("xp_boost_mult", 1.0) or 1.0)
                wm = float(cur_settings.get("xp_weekend_mult", 1.0) or 1.0)
                body = (
                    f"• Canales con boost: {ch_txt}\n"
                    f"• Multiplicador en canales boost: **`×{cm:g}`**\n"
                    f"• Multiplicador de fin de semana (UTC): **`×{wm:g}`**\n\n"
                    "*Este multiplicador afecta únicamente al `server_xp` local de este servidor. "
                    "El ranking global de chat se mantiene 100% puro sin multiplicadores.*"
                )
                await _send_reply(
                    interaction,
                    embed=card(
                        f"Eco Admin · Boost de XP Local ({guild.name})",
                        body,
                        color=ACCENT,
                        footer=f"Rango permitido: 1.0x a {MAX_XP_BOOST_MULT:.1f}x · Servidor [MAX]",
                    ),
                )
                return

            existing_channels = list(cur_settings.get("xp_boost_channels") or [])
            next_channels: list[int] | None = None
            if limpiar_canales_boost:
                next_channels = [int(canal_boost.id)] if canal_boost is not None else []
            elif canal_boost is not None:
                cid = int(canal_boost.id)
                next_channels = existing_channels if cid in existing_channels else [*existing_channels, cid]

            eff_mult = multiplicador
            if (
                eff_mult is None
                and canal_boost is not None
                and not limpiar_canales_boost
                and float(cur_settings.get("xp_boost_mult", 1.0) or 1.0) <= 1.0
            ):
                eff_mult = 1.5

            updated_boost = runtime.set_guild_xp_boost(
                guild.id,
                tier=tier,
                channel_ids=next_channels,
                channel_mult=eff_mult,
                weekend_mult=mult_finde,
            )
            ch_ids = list(updated_boost.get("xp_boost_channels") or [])
            ch_txt = ", ".join(f"<#{cid}>" for cid in ch_ids[:15]) if ch_ids else "Ninguno"
            cm = float(updated_boost.get("xp_boost_mult", 1.0) or 1.0)
            wm = float(updated_boost.get("xp_weekend_mult", 1.0) or 1.0)
            desc = (
                "Configuración de **Boost de XP Local** actualizada:\n\n"
                f"• Canales boost: {ch_txt}\n"
                f"• Multiplicador de canal: **`×{cm:g}`**\n"
                f"• Multiplicador de fin de semana: **`×{wm:g}`**"
            )
            await _send_reply(
                interaction,
                embed=card(
                    "Eco Admin · Boost de XP Local",
                    desc,
                    color=ACCENT,
                    footer="Aplica exclusivamente al server_xp local (cero impacto en XP global)",
                ),
            )
            return

        # dar / quitar / fijar balance local
        if usuario is None or cantidad is None:
            await _send_error(interaction, "Indica `usuario` y `cantidad` para ajustar el saldo local.")
            return
        amt = int(cantidad)
        if amt < 0:
            await _send_error(interaction, "La `cantidad` debe ser mayor o igual a 0.")
            return

        kw: dict[str, Any] = {}
        if accion == "dar":
            kw["cash_delta" if cuenta == "efectivo" else "bank_delta"] = amt
        elif accion == "quitar":
            kw["cash_delta" if cuenta == "efectivo" else "bank_delta"] = -amt
        else:
            kw["set_cash" if cuenta == "efectivo" else "set_bank"] = amt

        updated = runtime.local_admin_adjust(guild.id, usuario.id, **kw)
        settings = runtime.get_guild_settings(guild.id)
        sym = _local_sym(settings["currency_symbol"])
        desc = (
            f"Saldo local de **{_display_name(usuario)}** actualizado (`{accion}` en `{cuenta}`):\n\n"
            f"• Efectivo: **{sym} {_fmt_num(updated['cash'])}**\n"
            f"• Banco: **{sym} {_fmt_num(updated['bank'])}**"
        )
        await _send_reply(interaction, embed=card("Eco Admin · Ajuste de Saldo", desc, color=ACCENT))
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))


# ---------------------------------------------------------------------------
# 2. `/shop` — Vistas Interactivas, Autocomplete y Handlers Públicos
# ---------------------------------------------------------------------------


_SHOP_PAGE_SIZE = 8

_SHOP_TAB_DEFS: tuple[tuple[str | None, str], ...] = (
    (None, "Todo"),
    ("egg_group", "Huevos/Cajas"),
    ("pet_care", "Cuidado"),
    ("background", "Fondos"),
    ("badge", "Insignias"),
)


def _strip_accents_lower(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).strip().lower()


def _resolve_global_shop_item(query: str) -> GlobalShopItem | None:
    raw = str(query or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low in GLOBAL_SHOP_ITEMS:
        return GLOBAL_SHOP_ITEMS[low]
    norm = _strip_accents_lower(raw)
    for it in GLOBAL_SHOP_ITEMS.values():
        if _strip_accents_lower(it.item_id) == norm or _strip_accents_lower(it.name) == norm:
            return it
    if len(norm) >= 3:
        matches = [
            it
            for it in GLOBAL_SHOP_ITEMS.values()
            if norm in _strip_accents_lower(it.name) or norm in _strip_accents_lower(it.item_id)
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            matches.sort(key=lambda it: len(it.name))
            return matches[0]
    return None


def _parse_shop_buy_tail(
    raw_item: str,
    cantidad: int,
    tienda: Literal["auto", "global", "servidor"],
) -> tuple[str, int, Literal["auto", "global", "servidor"]]:
    """Allows natural prefix inputs like `!shop buy pet_kibble 10 global` or `!shop buy pienso 5`."""
    text = str(raw_item or "").strip()
    qty = int(cantidad)
    scope = tienda
    if not text:
        return text, qty, scope
    if text.lower() in GLOBAL_SHOP_ITEMS:
        return text, qty, scope
    parts = text.split()
    if len(parts) >= 2 and scope == "auto":
        last_low = parts[-1].lower()
        if last_low in ("global", "g"):
            scope = "global"
            parts = parts[:-1]
        elif last_low in ("servidor", "server", "local", "srv"):
            scope = "servidor"
            parts = parts[:-1]
    if len(parts) >= 2 and qty == 1 and parts[-1].isdigit():
        parsed_qty = int(parts[-1])
        if 1 <= parsed_qty <= 99:
            qty = parsed_qty
            parts = parts[:-1]
    return " ".join(parts).strip(), qty, scope


def _global_shop_list(category: str | None = None) -> list[GlobalShopItem]:
    items = list(GLOBAL_SHOP_ITEMS.values())
    if category == "egg_group":
        return [it for it in items if it.category in ("egg", "incubator", "crate")]
    if category is not None:
        items = [it for it in items if it.category == category]
    return items


def _build_global_shop_payload(
    runtime: RpgRuntime,
    user_id: int,
    items: list[GlobalShopItem],
    *,
    page: int,
    selected_id: str | None = None,
    category_label: str = "Todo",
    notice: str | None = None,
    assets_dir: Path | None = None,
) -> tuple[discord.Embed, list[discord.File]]:
    profile = runtime.get_global_profile(user_id)
    inv_map = {str(r["item_id"]): int(r["qty"]) for r in runtime.get_global_inventory(user_id)}
    total_pages = max(1, math.ceil(len(items) / _SHOP_PAGE_SIZE))
    cur_page = max(0, min(page, total_pages - 1))
    page_items = items[cur_page * _SHOP_PAGE_SIZE : (cur_page + 1) * _SHOP_PAGE_SIZE]

    cr_e = rpg_emoji("rpg_credit")
    sh_e = rpg_emoji("rpg_shard")
    lines = [
        f"Saldo: {cr_e} **{_fmt_num(profile['credits'])}** · {sh_e} **{_fmt_num(profile['shards'])}**",
        "",
    ]
    for it in page_items:
        marker = "▸ " if it.item_id == selected_id else "• "
        badge = _item_badge(it)
        prefix = f"{badge} " if badge else ""
        owned = inv_map.get(it.item_id, 0)
        owned_txt = f" · `×{owned}`" if owned > 0 else ""
        lines.append(
            f"{marker}{prefix}**{it.name}** — **{_price_label_global(it, rich=True)}**{owned_txt}"
        )

    files: list[discord.File] = []
    selected = GLOBAL_SHOP_ITEMS.get(selected_id) if selected_id else None
    if selected is not None:
        cat_name = _CATEGORY_LABELS.get(selected.category, selected.category)
        kind_tag = "Equipable" if selected.equipable else ("Consumible" if selected.usable else "Objeto")
        sel_badge = _item_badge(selected)
        sel_prefix = f"{sel_badge} " if sel_badge else ""
        owned_sel = inv_map.get(selected.item_id, 0)
        lines.extend(
            [
                "",
                f"**▸ {sel_prefix}{selected.name}** · {cat_name} ({kind_tag})",
                f"{selected.description}",
                f"Precio: **{_price_label_global(selected, rich=True)}** · En tu mochila: **`×{owned_sel}`**",
            ]
        )
        asset_path = _find_shop_asset(selected, assets_dir=assets_dir)
        if asset_path is not None:
            files.append(discord.File(str(asset_path), filename=asset_path.name))

    if notice:
        lines.extend(["", notice])

    embed = card(
        f"Tienda Global · {category_label}",
        "\n".join(lines),
        color=ACCENT,
        footer=f"Página {cur_page + 1}/{total_pages} · Elige categoría o artículo y pulsa Comprar / Cantidad...",
    )
    if files:
        embed.set_thumbnail(url=f"attachment://{files[0].filename}")
    return embed, files


class GlobalShopQtyModal(discord.ui.Modal, title="Comprar cantidad"):
    """Modal para comprar varias unidades (1-99) desde la Tienda Global."""

    qty_input = discord.ui.TextInput(
        label="¿Cuántas unidades quieres comprar? (1 - 99)",
        placeholder="Ej: 10",
        max_length=2,
        required=True,
    )

    def __init__(self, shop_view: GlobalShopView, item: GlobalShopItem) -> None:
        super().__init__(title=f"Comprar {item.name}"[:45])
        self.shop_view = shop_view
        self.item = item

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.qty_input.value or "").strip()
        if not raw.isdigit() or not (1 <= int(raw) <= 99):
            await _send_error(interaction, "Escribe un número entero entre `1` y `99`.")
            return
        qty = int(raw)
        try:
            res = self.shop_view.runtime.buy_global_item(self.shop_view.author_id, self.item.item_id, qty)
        except (ValueError, RpgError) as exc:
            await _send_error(interaction, _format_rpg_error(exc))
            return
        it = res["item"]
        cr_e = rpg_emoji("rpg_credit")
        sh_e = rpg_emoji("rpg_shard")
        spent = f"{cr_e} **{_fmt_num(res['credits_spent'])}**"
        if res["shards_spent"] > 0:
            spent += f" + {sh_e} **{_fmt_num(res['shards_spent'])}**"
        notice = f"Comprado **{res['qty_bought']}× {it.name}** por {spent}."
        self.shop_view._rebuild_controls()
        embed, files = self.shop_view.build_payload(notice=notice)
        await interaction.response.edit_message(
            embed=embed,
            view=self.shop_view,
            attachments=files,
            allowed_mentions=NO_MENTIONS,
        )


class GlobalShopView(_AuthorLockedView):
    """Tienda Global con pestañas de categoría, menú desplegable, compra ×1 / cantidad y uso rápido."""

    def __init__(
        self,
        *,
        author_id: int,
        runtime: RpgRuntime,
        category: str | None = None,
        category_label: str = "Todo",
        assets_dir: Path | None = None,
        get_user_tier: TierGetter | None = None,
    ) -> None:
        super().__init__(author_id)
        self.runtime = runtime
        self.category = category
        self.category_label = category_label
        self.assets_dir = assets_dir
        self.get_user_tier = get_user_tier
        self.items = _global_shop_list(category)
        self.page = 0
        self.selected_id: str | None = None
        self._rebuild_controls()

    def build_payload(self, *, notice: str | None = None) -> tuple[discord.Embed, list[discord.File]]:
        return _build_global_shop_payload(
            self.runtime,
            self.author_id,
            self.items,
            page=self.page,
            selected_id=self.selected_id,
            category_label=self.category_label,
            notice=notice,
            assets_dir=self.assets_dir,
        )

    def _rebuild_controls(self) -> None:
        self.clear_items()
        self.items = _global_shop_list(self.category)
        total_pages = max(1, math.ceil(len(self.items) / _SHOP_PAGE_SIZE))
        self.page = max(0, min(self.page, total_pages - 1))
        page_items = self.items[self.page * _SHOP_PAGE_SIZE : (self.page + 1) * _SHOP_PAGE_SIZE]

        active_tab_key = (
            "egg_group"
            if self.category in ("egg", "incubator", "crate", "egg_group")
            else self.category
        )
        for tab_key, tab_label in _SHOP_TAB_DEFS:
            tab_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
                label=tab_label,
                style=(
                    discord.ButtonStyle.primary
                    if active_tab_key == tab_key
                    else discord.ButtonStyle.secondary
                ),
                row=0,
            )

            async def _on_tab(
                interaction: discord.Interaction,
                _k: str | None = tab_key,
                _lbl: str = tab_label,
            ) -> None:
                self.category = _k
                self.category_label = _lbl
                self.page = 0
                self.selected_id = None
                self._rebuild_controls()
                embed, files = self.build_payload()
                await interaction.response.edit_message(
                    embed=embed,
                    view=self,
                    attachments=files,
                    allowed_mentions=NO_MENTIONS,
                )

            tab_btn.callback = _on_tab  # type: ignore[method-assign]
            self.add_item(tab_btn)

        if page_items:
            options = [
                discord.SelectOption(
                    label=it.name[:100],
                    value=it.item_id,
                    description=f"{_price_label_global(it)} · {it.description}"[:100],
                    default=(it.item_id == self.selected_id),
                )
                for it in page_items
            ]
            select: discord.ui.Select[GlobalShopView] = discord.ui.Select(
                placeholder="Selecciona un artículo para ver detalles y comprar...",
                options=options,
                row=1,
            )

            async def _on_select(interaction: discord.Interaction) -> None:
                self.selected_id = select.values[0]
                self._rebuild_controls()
                embed, files = self.build_payload()
                await interaction.response.edit_message(
                    embed=embed,
                    view=self,
                    attachments=files,
                    allowed_mentions=NO_MENTIONS,
                )

            select.callback = _on_select  # type: ignore[method-assign]
            self.add_item(select)

        selected_item = GLOBAL_SHOP_ITEMS.get(self.selected_id) if self.selected_id else None
        owns_selected = bool(
            selected_item is not None
            and (
                selected_item.item_id == "bg_default"
                or self.runtime.storage.has_global_item(self.author_id, selected_item.item_id, 1)
            )
        )

        prev_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
            label="◀",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 0),
            row=2,
        )

        async def _on_prev(interaction: discord.Interaction) -> None:
            self.page = max(0, self.page - 1)
            self.selected_id = None
            self._rebuild_controls()
            embed, files = self.build_payload()
            await interaction.response.edit_message(
                embed=embed,
                view=self,
                attachments=files,
                allowed_mentions=NO_MENTIONS,
            )

        prev_btn.callback = _on_prev  # type: ignore[method-assign]
        self.add_item(prev_btn)

        buy_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
            label="Comprar",
            style=discord.ButtonStyle.success,
            disabled=(selected_item is None),
            row=2,
        )

        async def _on_buy(interaction: discord.Interaction) -> None:
            if not self.selected_id:
                await _send_error(interaction, "Selecciona primero un artículo del menú.")
                return
            try:
                res = self.runtime.buy_global_item(self.author_id, self.selected_id, 1)
            except (ValueError, RpgError) as exc:
                await _send_error(interaction, _format_rpg_error(exc))
                return
            it = res["item"]
            action_hint = "Equipar" if it.equipable else "Usar"
            notice = (
                f"Comprado **1× {it.name}** por **{_price_label_global(it, rich=True)}**. "
                f"Pulsa **{action_hint}** para aplicarlo ahora."
            )
            self._rebuild_controls()
            embed, files = self.build_payload(notice=notice)
            await interaction.response.edit_message(
                embed=embed,
                view=self,
                attachments=files,
                allowed_mentions=NO_MENTIONS,
            )

        buy_btn.callback = _on_buy  # type: ignore[method-assign]
        self.add_item(buy_btn)

        if selected_item is not None and selected_item.equipable:
            preview_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
                label="Vista previa",
                style=discord.ButtonStyle.primary,
                row=2,
            )

            async def _on_preview(interaction: discord.Interaction) -> None:
                if selected_item is None or not selected_item.equipable:
                    await _send_error(interaction, "Selecciona un fondo o insignia para previsualizar.")
                    return
                resp = getattr(interaction, "response", None)
                if resp is not None and callable(getattr(resp, "defer", None)) and not resp.is_done():
                    await resp.defer(ephemeral=True)

                is_owned = (
                    selected_item.item_id == "bg_default"
                    or self.runtime.storage.has_global_item(self.author_id, selected_item.item_id, 1)
                )
                profile = self.runtime.get_global_profile(self.author_id)
                cur_badges = list(profile.get("equipped_badges") or ())
                override_bg: str | None = None
                override_badges: list[str] | None = None
                clear_custom_bg = False
                if selected_item.category == "background":
                    override_bg = selected_item.item_id
                    clear_custom_bg = True
                elif selected_item.category == "badge":
                    override_badges = [
                        selected_item.item_id,
                        *[b for b in cur_badges if b != selected_item.item_id],
                    ][:4]

                watermark = None if is_owned else "VISTA PREVIA · TIENDA"
                png_bytes = await _render_user_xp_card_bytes(
                    interaction,
                    self.runtime,
                    interaction.user,
                    assets_dir=self.assets_dir,
                    override_bg=override_bg,
                    override_badges=override_badges,
                    clear_custom_bg=clear_custom_bg,
                    preview_watermark=watermark,
                )
                fname = f"preview_{selected_item.item_id}.png"
                file = discord.File(io.BytesIO(png_bytes), filename=fname)
                status_line = (
                    "Ya posees este cosmético · Pulsa **Equipar** para aplicarlo."
                    if is_owned
                    else f"Precio: **{_price_label_global(selected_item, rich=True)}** · Pulsa **Comprar** en la tienda para desbloquearlo."
                )
                p_embed = card(
                    f"Vista Previa · {selected_item.name}",
                    f"Así luce tu tarjeta XP con **{selected_item.name}**.\n{status_line}",
                    color=ACCENT,
                    footer="Vista previa personal (solo visible para ti)",
                )
                p_embed.set_image(url=f"attachment://{fname}")
                await _send_reply(interaction, embed=p_embed, file=file, ephemeral=True)

            preview_btn.callback = _on_preview  # type: ignore[method-assign]
            self.add_item(preview_btn)
        else:
            qty_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
                label="Cantidad...",
                style=discord.ButtonStyle.primary,
                disabled=(selected_item is None),
                row=2,
            )

            async def _on_qty(interaction: discord.Interaction) -> None:
                if selected_item is None:
                    await _send_error(interaction, "Selecciona primero un artículo del menú.")
                    return
                await interaction.response.send_modal(GlobalShopQtyModal(self, selected_item))

            qty_btn.callback = _on_qty  # type: ignore[method-assign]
            self.add_item(qty_btn)

        use_label = "Equipar" if (selected_item and selected_item.equipable) else "Usar"
        use_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
            label=use_label,
            style=discord.ButtonStyle.secondary,
            disabled=(not owns_selected),
            row=2,
        )

        async def _on_use(interaction: discord.Interaction) -> None:
            if selected_item is None:
                await _send_error(interaction, "Selecciona primero un artículo del menú.")
                return
            ok, _title, msg = await _execute_use_item(
                interaction,
                self.runtime,
                selected_item.item_id,
                get_user_tier=self.get_user_tier,
            )
            if not ok:
                await _send_error(interaction, msg)
                return
            self._rebuild_controls()
            embed, files = self.build_payload(notice=msg)
            await interaction.response.edit_message(
                embed=embed,
                view=self,
                attachments=files,
                allowed_mentions=NO_MENTIONS,
            )

        use_btn.callback = _on_use  # type: ignore[method-assign]
        self.add_item(use_btn)

        next_btn: discord.ui.Button[GlobalShopView] = discord.ui.Button(
            label="Siguiente ▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page >= total_pages - 1),
            row=2,
        )

        async def _on_next(interaction: discord.Interaction) -> None:
            self.page = min(total_pages - 1, self.page + 1)
            self.selected_id = None
            self._rebuild_controls()
            embed, files = self.build_payload()
            await interaction.response.edit_message(
                embed=embed,
                view=self,
                attachments=files,
                allowed_mentions=NO_MENTIONS,
            )

        next_btn.callback = _on_next  # type: ignore[method-assign]
        self.add_item(next_btn)


def _build_server_shop_embed(
    runtime: RpgRuntime,
    guild: Any,
    user_id: int,
    items: list[dict[str, Any]],
    *,
    page: int,
    selected_item_id: int | None = None,
    notice: str | None = None,
) -> discord.Embed:
    gbal = runtime.get_guild_balance(guild.id, user_id)
    sym = _local_sym(gbal["currency_symbol"])
    total_pages = max(1, math.ceil(len(items) / _SHOP_PAGE_SIZE))
    cur_page = max(0, min(page, total_pages - 1))
    page_items = items[cur_page * _SHOP_PAGE_SIZE : (cur_page + 1) * _SHOP_PAGE_SIZE]

    lines = [f"Tu efectivo local: **{sym} {_fmt_num(gbal['cash'])}**", ""]
    if not page_items:
        lines.append("La tienda del servidor aún no tiene artículos. Un admin puede añadirlos con `/shop admin`.")
    else:
        for it in page_items:
            iid = int(it["item_id"])
            marker = "▸ " if iid == selected_item_id else "• "
            stock_txt = "∞" if it["stock"] is None else f"stock {it['stock']}"
            role_txt = f" · Rol {_resolve_role_label(guild, it['role_id'])}" if it["role_id"] else ""
            lines.append(
                f"{marker}**{it['name']}** (`#{iid}`) — **{sym} {_fmt_num(it['price'])}** ({stock_txt}){role_txt}"
            )

    selected = next((it for it in items if int(it["item_id"]) == selected_item_id), None)
    if selected is not None:
        stock_txt = "Ilimitado" if selected["stock"] is None else str(selected["stock"])
        desc_txt = selected["description"] or "Sin descripción."
        lines.extend(
            [
                "",
                f"**Seleccionado:** {selected['name']} (`#{selected['item_id']}`)",
                f"Precio: **{sym} {_fmt_num(selected['price'])}** · Stock: **{stock_txt}**",
                desc_txt,
            ]
        )
        if selected["role_id"]:
            lines.append(f"Recompensa de rol: **{_resolve_role_label(guild, selected['role_id'])}**")

    if notice:
        lines.extend(["", notice])

    return card(
        f"Tienda del Servidor · {guild.name}",
        "\n".join(lines),
        color=ACCENT,
        footer=f"Página {cur_page + 1}/{total_pages}",
    )


class ServerShopQtyModal(discord.ui.Modal, title="Comprar cantidad"):
    """Modal para comprar varias unidades (1-99) en la tienda del servidor."""

    qty_input = discord.ui.TextInput(
        label="¿Cuántas unidades quieres comprar? (1 - 99)",
        placeholder="Ej: 5",
        max_length=2,
        required=True,
    )

    def __init__(self, shop_view: ServerShopView, item: dict[str, Any]) -> None:
        super().__init__(title=f"Comprar {item['name']}"[:45])
        self.shop_view = shop_view
        self.item = item

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = str(self.qty_input.value or "").strip()
        if not raw.isdigit() or not (1 <= int(raw) <= 99):
            await _send_error(interaction, "Escribe un número entero entre `1` y `99`.")
            return
        qty = int(raw)
        try:
            res = self.shop_view.runtime.buy_guild_shop_item(
                self.shop_view.guild.id,
                self.shop_view.author_id,
                int(self.item["item_id"]),
                qty,
            )
        except (ValueError, RpgError) as exc:
            await _send_error(interaction, _format_rpg_error(exc))
            return
        it = res["item"]
        sym = _local_sym(res["currency_symbol"])
        notice = f"Comprado **{res['qty_bought']}× {it['name']}** por **{sym} {_fmt_num(res['total_price'])}**."
        self.shop_view._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.shop_view.build_embed(notice=notice),
            view=self.shop_view,
            allowed_mentions=NO_MENTIONS,
        )


class ServerShopView(_AuthorLockedView):
    """Tienda del Servidor con dropdown, paginación y compra ×1 / cantidad."""

    def __init__(
        self,
        *,
        author_id: int,
        guild: Any,
        runtime: RpgRuntime,
    ) -> None:
        super().__init__(author_id)
        self.guild = guild
        self.runtime = runtime
        self.items = runtime.list_guild_shop_items(guild.id)
        self.page = 0
        self.selected_item_id: int | None = None
        self._rebuild_controls()

    def build_embed(self, *, notice: str | None = None) -> discord.Embed:
        return _build_server_shop_embed(
            self.runtime,
            self.guild,
            self.author_id,
            self.items,
            page=self.page,
            selected_item_id=self.selected_item_id,
            notice=notice,
        )

    def _rebuild_controls(self) -> None:
        self.clear_items()
        self.items = self.runtime.list_guild_shop_items(self.guild.id)
        total_pages = max(1, math.ceil(len(self.items) / _SHOP_PAGE_SIZE))
        self.page = max(0, min(self.page, total_pages - 1))
        page_items = self.items[self.page * _SHOP_PAGE_SIZE : (self.page + 1) * _SHOP_PAGE_SIZE]

        if page_items:
            settings = self.runtime.get_guild_settings(self.guild.id)
            sym = _plain_sym(settings["currency_symbol"])
            options = [
                discord.SelectOption(
                    label=str(it["name"])[:100],
                    value=str(it["item_id"]),
                    description=f"{sym} {_fmt_num(it['price'])} · {it['description'] or 'Artículo local'}"[:100],
                    default=(int(it["item_id"]) == self.selected_item_id),
                )
                for it in page_items
            ]
            select: discord.ui.Select[ServerShopView] = discord.ui.Select(
                placeholder="Selecciona un artículo del servidor...",
                options=options,
                row=0,
            )

            async def _on_select(interaction: discord.Interaction) -> None:
                self.selected_item_id = int(select.values[0])
                self._rebuild_controls()
                await interaction.response.edit_message(
                    embed=self.build_embed(),
                    view=self,
                    allowed_mentions=NO_MENTIONS,
                )

            select.callback = _on_select  # type: ignore[method-assign]
            self.add_item(select)

        prev_btn: discord.ui.Button[ServerShopView] = discord.ui.Button(
            label="◀ Anterior",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 0),
            row=1,
        )

        async def _on_prev(interaction: discord.Interaction) -> None:
            self.page = max(0, self.page - 1)
            self.selected_item_id = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        prev_btn.callback = _on_prev  # type: ignore[method-assign]
        self.add_item(prev_btn)

        buy_btn: discord.ui.Button[ServerShopView] = discord.ui.Button(
            label="Comprar",
            style=discord.ButtonStyle.success,
            disabled=(self.selected_item_id is None),
            row=1,
        )

        async def _on_buy(interaction: discord.Interaction) -> None:
            if self.selected_item_id is None:
                await _send_error(interaction, "Selecciona un artículo primero.")
                return
            try:
                res = self.runtime.buy_guild_shop_item(
                    self.guild.id,
                    self.author_id,
                    self.selected_item_id,
                    1,
                )
            except (ValueError, RpgError) as exc:
                await _send_error(interaction, _format_rpg_error(exc))
                return
            it = res["item"]
            sym = _local_sym(res["currency_symbol"])
            hint = f" Usa `/shop use {it['item_id']}` para canjearlo." if it["usable"] else ""
            notice = f"Comprado **{it['name']}** por **{sym} {_fmt_num(res['total_price'])}**.{hint}"
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(notice=notice),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        buy_btn.callback = _on_buy  # type: ignore[method-assign]
        self.add_item(buy_btn)

        sel_srv = next(
            (it for it in self.items if int(it["item_id"]) == self.selected_item_id),
            None,
        )
        qty_btn: discord.ui.Button[ServerShopView] = discord.ui.Button(
            label="Cantidad...",
            style=discord.ButtonStyle.primary,
            disabled=(sel_srv is None),
            row=1,
        )

        async def _on_qty(interaction: discord.Interaction) -> None:
            if sel_srv is None:
                await _send_error(interaction, "Selecciona un artículo primero.")
                return
            await interaction.response.send_modal(ServerShopQtyModal(self, sel_srv))

        qty_btn.callback = _on_qty  # type: ignore[method-assign]
        self.add_item(qty_btn)

        next_btn: discord.ui.Button[ServerShopView] = discord.ui.Button(
            label="Siguiente ▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page >= total_pages - 1),
            row=1,
        )

        async def _on_next(interaction: discord.Interaction) -> None:
            self.page = min(total_pages - 1, self.page + 1)
            self.selected_item_id = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        next_btn.callback = _on_next  # type: ignore[method-assign]
        self.add_item(next_btn)


async def _redeem_server_item(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    guild: Any,
    item_id: int,
) -> tuple[bool, str]:
    """Canjea un artículo del servidor y otorga su rol de Discord si corresponde."""
    inv = runtime.get_guild_inventory(guild.id, interaction.user.id)
    entry = next((e for e in inv if int(e["item_id"]) == int(item_id)), None)
    if entry is None:
        return False, "No posees ese artículo en tu inventario del servidor."
    if not int(entry["usable"]):
        return False, "Este artículo local no es consumible ni canjeable."

    role_msg = ""
    role_id = entry.get("role_id")
    if role_id:
        role = guild.get_role(int(role_id)) if callable(getattr(guild, "get_role", None)) else None
        if role is None:
            return (
                False,
                "El rol configurado para este artículo ya no existe en el servidor. No se consumió el objeto.",
            )
        member = interaction.user
        add_roles = getattr(member, "add_roles", None)
        if callable(add_roles):
            try:
                await add_roles(role, reason=f"Canje de tienda del servidor: {entry['name']}")
                role_msg = f"\n• Rol otorgado: **@{role.name}**"
            except discord.Forbidden:
                return (
                    False,
                    f"{rpg_emoji('rpg_lock')} No tengo permisos suficientes para asignarte el rol **@{role.name}** "
                    "(verifica que tenga **Gestionar roles** y que mi rol esté por encima). "
                    "Tu artículo no fue consumido.",
                )
            except discord.HTTPException:
                return (
                    False,
                    f"Discord rechazó la asignación del rol **@{role.name}**. Inténtalo más tarde.",
                )
        else:
            role_msg = f"\n• Rol asociado: **@{role.name}**"

    try:
        res = runtime.use_guild_item(guild.id, interaction.user.id, int(item_id))
    except RpgError as exc:
        return False, _format_rpg_error(exc)

    return (
        True,
        f"Canjeaste **{res['name']}** (te quedan **{res['remaining_qty']}**).{role_msg}",
    )


def _format_crate_unboxing(res: dict[str, Any]) -> tuple[str, str]:
    crate_e = rpg_emoji("rpg_crate", "🎁")
    cr_e = rpg_emoji("rpg_credit")
    sh_e = rpg_emoji("rpg_shard")
    crate_name = str(res.get("crate_name") or res.get("crate_id") or "Caja Misteriosa")
    kind = str(res.get("reward_kind") or "currency")

    if kind == "cosmetic":
        rolled_id = str(res.get("cosmetic_rolled") or "")
        cosm_meta = GLOBAL_SHOP_ITEMS.get(rolled_id)
        cosm_name = cosm_meta.name if cosm_meta else rolled_id
        if res.get("converted_duplicate"):
            refund = int(res.get("duplicate_refund_shards", 0) or 0)
            headline = (
                f"{crate_e} Abriste **{crate_name}** y salió **{cosm_name}** *(ya en tu colección)*.\n"
                f"• Conversión por duplicado: **+{_fmt_num(refund)}** {sh_e}"
            )
        else:
            headline = (
                f"{crate_e} {rpg_emoji('rpg_trophy')} ¡Abriste **{crate_name}** y desbloqueaste "
                f"el cosmético exclusivo **{cosm_name}**!"
            )
    elif kind in ("egg_mythic", "egg_epic", "egg_rare"):
        headline = (
            f"{crate_e} {rpg_emoji('rpg_egg')} ¡Abriste **{crate_name}** y obtuviste un **Huevo Especial**!"
        )
    elif kind == "care_bundle":
        headline = f"{crate_e} Abriste **{crate_name}** y recibiste un **Lote de Cuidado e Incubación**."
    elif kind == "shards_pack":
        headline = f"{crate_e} Abriste **{crate_name}** y descubriste un **Alijo de Shards**."
    else:
        headline = f"{crate_e} Abriste **{crate_name}** y obtuviste un **Botín de Créditos y Shards**."

    details: list[str] = []
    credits_aw = int(res.get("credits_awarded", 0) or 0)
    shards_aw = int(res.get("shards_awarded", 0) or 0)
    cur_parts: list[str] = []
    if credits_aw > 0:
        cur_parts.append(f"{cr_e} **+{_fmt_num(credits_aw)}**")
    if shards_aw > 0:
        cur_parts.append(f"{sh_e} **+{_fmt_num(shards_aw)}**")
    if cur_parts:
        details.append("• Recompensa: " + " · ".join(cur_parts))

    for it in res.get("items_awarded") or ():
        cat = str(it.get("category") or "")
        iid = str(it.get("item_id") or "")
        iname = str(it.get("name") or iid)
        qty = int(it.get("qty", 1) or 1)
        if cat in ("egg", "incubator"):
            icon = f"{rpg_emoji('rpg_egg')} "
            hint = f" *(incúbalo en `/pet dex` o `/shop use {iid}`)*"
        elif cat in ("background", "badge", "cosmetic"):
            icon = f"{rpg_emoji('rpg_trophy')} "
            hint = f" *(equípalo con `/shop use {iid}`)*"
        else:
            icon = ""
            hint = ""
        details.append(f"• Objeto: {icon}**{qty}× {iname}** (`{iid}`){hint}")

    details.append(
        f"• Saldo global: {cr_e} **{_fmt_num(res['credits_after'])}** · {sh_e} **{_fmt_num(res['shards_after'])}**"
    )
    return f"Apertura · {crate_name}", f"{headline}\n\n" + "\n".join(details)


async def _execute_use_item(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    item_query: str,
    *,
    pet_id: int | None = None,
    get_user_tier: TierGetter | None = None,
) -> tuple[bool, str, str]:
    """Resuelve y aplica un artículo global (equipable/consumible) o del servidor.

    Devuelve `(ok, titulo, mensaje)`.
    """
    uid = interaction.user.id
    raw = str(item_query or "").strip()
    low = raw.lower()
    guild = getattr(interaction, "guild", None)

    # 1. Cosméticos globales (bg_* / badge_*)
    if low in BG_THEMES or low in BADGE_CATALOG:
        try:
            res = runtime.equip_cosmetic(uid, low)
        except RpgError as exc:
            return False, "Aviso", _format_rpg_error(exc)
        label = (
            BG_THEMES[low]["name"] if low in BG_THEMES else BADGE_CATALOG[low]["name"]
        )
        kind_lbl = "Fondo" if res["kind"] == "background" else "Insignia"
        return True, "Cosmético Equipado", f"{kind_lbl} equipado: **{label}** (`{low}`)."

    # 2. Artículos globales consumibles por ID o nombre
    global_item = _resolve_global_shop_item(raw)
    if global_item is not None:
        if global_item.equipable:
            try:
                res = runtime.equip_cosmetic(uid, global_item.item_id)
            except RpgError as exc:
                return False, "Aviso", _format_rpg_error(exc)
            kind_lbl = "Fondo" if res["kind"] == "background" else "Insignia"
            return (
                True,
                "Cosmético Equipado",
                f"{kind_lbl} equipado: **{global_item.name}** (`{global_item.item_id}`).",
            )
        if global_item.category == "crate":
            try:
                crate_res = runtime.open_mystery_crate(uid, global_item.item_id)
            except RpgError as exc:
                return False, "Aviso", _format_rpg_error(exc)
            title, msg = _format_crate_unboxing(crate_res)
            return True, title, msg

        tier = await _resolve_tier(get_user_tier, uid, getattr(guild, "id", None))
        try:
            res = runtime.use_global_item(uid, global_item.item_id, pet_id=pet_id, tier=tier)
        except RpgError as exc:
            return False, "Aviso", _format_rpg_error(exc)

        if res["kind"] == "egg":
            egg = res["egg"]
            return (
                True,
                "Incubación Iniciada",
                f"{rpg_emoji('rpg_egg')} Pusiste a incubar **{global_item.name}** (huevo `#{egg['egg_id']}`).\n"
                f"Eclosionará <t:{int(egg['hatch_at'])}:R>.",
            )
        if res["kind"] == "incubator":
            egg = res["egg"]
            rem = max(0, int(egg["hatch_at"]) - int(time.time()))
            eta = "¡Listo para eclosionar!" if rem <= 0 else f"Listo <t:{int(egg['hatch_at'])}:R>."
            return (
                True,
                "Incubadora Acelerada",
                f"{rpg_emoji('rpg_egg')} Aplicaste **{global_item.name}** al huevo `#{egg['egg_id']}`. {eta}",
            )
        if res["kind"] == "pet_care":
            pet = res["pet"]
            return (
                True,
                "Cuidado Aplicado",
                f"Usaste **{global_item.name}** en **{pet['nickname']}**.\n"
                f"{rpg_emoji('stat_affection')} Cariño: **{pet['affection']}%** · "
                f"{rpg_emoji('stat_hunger')} Hambre: **{pet['hunger']}%** · "
                f"{rpg_emoji('stat_hygiene')} Higiene: **{pet['hygiene']}%**",
            )
        return True, "Artículo Usado", f"Usaste **{global_item.name}**."

    # 3. Artículos del inventario del servidor
    if guild is not None:
        srv_id: int | None = None
        if low.startswith("server:") and low[7:].isdigit():
            srv_id = int(low[7:])
        elif low.startswith("#") and low[1:].isdigit():
            srv_id = int(low[1:])
        elif low.isdigit():
            srv_id = int(low)
        else:
            inv = runtime.get_guild_inventory(guild.id, uid)
            match = next((e for e in inv if str(e["name"]).lower() == low), None)
            if match is not None:
                srv_id = int(match["item_id"])

        if srv_id is not None:
            ok, msg = await _redeem_server_item(interaction, runtime, guild, srv_id)
            return ok, ("Artículo Canjeado" if ok else "Aviso"), msg

    return False, "Aviso", f"No se encontró el artículo `{raw}` en tu inventario."


class InventoryView(_AuthorLockedView):
    """Inventario con pestañas Global/Servidor, paginación y acción rápida Usar/Equipar."""

    def __init__(
        self,
        *,
        author_id: int,
        user: Any,
        guild: Any | None,
        runtime: RpgRuntime,
        tab: Literal["global", "servidor"] = "global",
        get_user_tier: TierGetter | None = None,
    ) -> None:
        super().__init__(author_id)
        self.user = user
        self.guild = guild
        self.runtime = runtime
        self.tab: Literal["global", "servidor"] = tab if (tab == "global" or guild is not None) else "global"
        self.get_user_tier = get_user_tier
        self.page = 0
        self.selected_key: str | None = None
        self._rebuild_controls()

    def _current_entries(self) -> list[dict[str, Any]]:
        if self.tab == "servidor" and self.guild is not None:
            return self.runtime.get_guild_inventory(self.guild.id, self.author_id)
        return self.runtime.get_global_inventory(self.author_id, include_gathered=True)

    def build_embed(self, *, notice: str | None = None) -> discord.Embed:
        entries = self._current_entries()
        total_pages = max(1, math.ceil(len(entries) / _SHOP_PAGE_SIZE))
        cur_page = max(0, min(self.page, total_pages - 1))
        page_entries = entries[cur_page * _SHOP_PAGE_SIZE : (cur_page + 1) * _SHOP_PAGE_SIZE]

        lines: list[str] = []
        if self.tab == "global":
            profile = self.runtime.get_global_profile(self.author_id)
            has_custom_bg = bool(str(profile.get("custom_bg_path") or "").strip())
            bg_name = (
                "Foto personalizada"
                if has_custom_bg
                else BG_THEMES.get(profile["equipped_bg"], {}).get("name", profile["equipped_bg"])
            )
            eq_badges = list(profile.get("equipped_badges") or ())
            if eq_badges:
                badge_name = ", ".join(BADGE_CATALOG.get(b, {}).get("name", b) for b in eq_badges)
            else:
                badge_name = "Ninguna"
            shop_qty = sum(int(e["qty"]) for e in entries if e.get("source") == "shop")
            pet_cnt = sum(1 for e in entries if e.get("source") == "pet")
            fish_qty = sum(int(e["qty"]) for e in entries if e.get("source") == "fish")
            mine_qty = sum(int(e["qty"]) for e in entries if e.get("source") == "mine")
            egg_inc_cnt = sum(1 for e in entries if e.get("source") == "egg_incubating")
            rare_f = int(profile.get("rare_fish_count", 0))
            rare_ft = int(profile.get("rare_fish_total", 24))
            rare_m = int(profile.get("rare_ore_count", 0))
            rare_mt = int(profile.get("rare_ore_total", 24))
            summary_parts = [
                f"Objetos: **{shop_qty}**",
                f"Mascotas: **{pet_cnt}**",
                f"Peces: **{fish_qty}** *(raros {rare_f}/{rare_ft})*",
                f"Minerales: **{mine_qty}** *(raros {rare_m}/{rare_mt})*",
            ]
            if egg_inc_cnt:
                summary_parts.append(f"Incubando: **{egg_inc_cnt}**")
            lines.append(f"Fondo equipado: **{bg_name}** · Insignias: **{badge_name}**")
            lines.append(" · ".join(summary_parts))
            lines.append("")
            if not page_entries:
                lines.append(
                    "Tu inventario global está vacío. Explora `/shop global`, `/play fish` o `/play mine`."
                )
            else:
                for e in page_entries:
                    key = str(e["item_id"])
                    marker = "▸ " if key == self.selected_key else "• "
                    src = str(e.get("source") or "shop")
                    if src == "pet":
                        r_key = str(e.get("rarity") or "common")
                        r_em = rpg_emoji(str(e.get("species_id") or ""), rpg_emoji(f"rarity_{r_key}"))
                        rlbl = RARITY_LABELS_ES.get(r_key, "Común")
                        lv = int(e.get("level") or 1)
                        st_txt = "**Activa**" if e.get("is_active") else "Mascota"
                        lines.append(
                            f"{marker}{r_em} **{e['name']}** (`#{e['pet_id']}`) · Nv.{lv} ({rlbl}) · {st_txt}"
                        )
                    elif src == "fish":
                        raw_id = str(e.get("raw_id") or key)
                        em = rpg_emoji(raw_id, str(e.get("emoji") or "🐟"))
                        rlbl = RARITY_LABELS_ES.get(str(e.get("rarity") or "common"), "Común")
                        uval = int(e.get("unit_value") or 20)
                        lines.append(
                            f"{marker}{em} **{e['name']}** (`{raw_id}`) ×{e['qty']} · "
                            f"Pez ({rlbl}) · {_fmt_credits(uval)}/u"
                        )
                    elif src == "mine":
                        raw_id = str(e.get("raw_id") or key)
                        em = rpg_emoji(raw_id, str(e.get("emoji") or "🪨"))
                        rlbl = RARITY_LABELS_ES.get(str(e.get("rarity") or "common"), "Común")
                        uval = int(e.get("unit_value") or 20)
                        lines.append(
                            f"{marker}{em} **{e['name']}** (`{raw_id}`) ×{e['qty']} · "
                            f"Mineral ({rlbl}) · {_fmt_credits(uval)}/u"
                        )
                    elif src == "egg_incubating":
                        egg_em = rpg_emoji("rpg_egg")
                        hatch_at = int(e.get("hatch_at") or 0)
                        if e.get("ready"):
                            st_txt = "**¡Listo para eclosionar!**"
                        else:
                            st_txt = f"Incubando · listo <t:{hatch_at}:R>"
                        lines.append(f"{marker}{egg_em} **{e['name']}** (`#{e['egg_id']}`) · {st_txt}")
                    else:
                        g_it = GLOBAL_SHOP_ITEMS.get(key)
                        badge = _item_badge(g_it) if g_it else ""
                        prefix = f"{badge} " if badge else ""
                        tag = "Equipable" if e["equipable"] else ("Usable" if e["usable"] else "Objeto")
                        lines.append(f"{marker}{prefix}**{e['name']}** (`{key}`) ×{e['qty']} · {tag}")
            title = f"Inventario Global · {_display_name(self.user)}"
        else:
            assert self.guild is not None
            if not page_entries:
                lines.append("No tienes artículos en el inventario de este servidor.")
            else:
                for e in page_entries:
                    key = f"server:{e['item_id']}"
                    marker = "▸ " if key == self.selected_key else "• "
                    tag = "Canjeable" if e["usable"] else "Coleccionable"
                    lines.append(f"{marker}**{e['name']}** (`#{e['item_id']}`) ×{e['qty']} · {tag}")
            title = f"Inventario de {self.guild.name} · {_display_name(self.user)}"

        if notice:
            lines.extend(["", notice])

        return card(
            title,
            "\n".join(lines),
            color=ACCENT,
            footer=f"Página {cur_page + 1}/{total_pages}",
        )

    def _rebuild_controls(self) -> None:
        self.clear_items()
        entries = self._current_entries()
        total_pages = max(1, math.ceil(len(entries) / _SHOP_PAGE_SIZE))
        self.page = max(0, min(self.page, total_pages - 1))
        page_entries = entries[self.page * _SHOP_PAGE_SIZE : (self.page + 1) * _SHOP_PAGE_SIZE]
        has_sellable_gather = self.tab == "global" and any(
            e.get("source") in ("fish", "mine") for e in entries
        )

        # Row 0: Select item
        selected_entry: dict[str, Any] | None = None
        selected_actionable = False
        if page_entries:
            options: list[discord.SelectOption] = []
            for e in page_entries:
                if self.tab == "global":
                    val = str(e["item_id"])
                    src = str(e.get("source") or "shop")
                    if src == "pet":
                        is_act = bool(e.get("is_active"))
                        actionable = not is_act
                        rlbl = RARITY_LABELS_ES.get(str(e.get("rarity") or "common"), "Común")
                        desc = (
                            f"Nv.{int(e.get('level') or 1)} · {rlbl} · "
                            + ("Activa actual" if is_act else "Activar como mascota")
                        )
                    elif src in ("fish", "mine"):
                        actionable = True
                        uval = int(e.get("unit_value") or 20)
                        total_v = uval * int(e["qty"])
                        desc = f"x{e['qty']} · Vender por {total_v:,} CR"
                    elif src == "egg_incubating":
                        actionable = bool(e.get("ready"))
                        desc = "Listo · Eclosionar ahora" if actionable else "Incubando todavía"
                    else:
                        actionable = bool(e["usable"] or e["equipable"])
                        desc = f"x{e['qty']} · {'Equipar' if e['equipable'] else 'Usar'}"
                else:
                    val = f"server:{e['item_id']}"
                    actionable = bool(e["usable"])
                    desc = f"x{e['qty']} · {'Canjear' if e['usable'] else 'Coleccionable'}"
                if val == self.selected_key:
                    selected_entry = e
                    if actionable:
                        selected_actionable = True
                options.append(
                    discord.SelectOption(
                        label=str(e["name"])[:100],
                        value=val,
                        description=desc[:100],
                        default=(val == self.selected_key),
                    )
                )

            select: discord.ui.Select[InventoryView] = discord.ui.Select(
                placeholder="Selecciona un objeto para usar, equipar o vender...",
                options=options,
                row=0,
            )

            async def _on_select(interaction: discord.Interaction) -> None:
                self.selected_key = select.values[0]
                self._rebuild_controls()
                await interaction.response.edit_message(
                    embed=self.build_embed(),
                    view=self,
                    allowed_mentions=NO_MENTIONS,
                )

            select.callback = _on_select  # type: ignore[method-assign]
            self.add_item(select)

        # Row 1: Tab buttons + Quick Action
        g_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
            label="Global",
            style=discord.ButtonStyle.primary if self.tab == "global" else discord.ButtonStyle.secondary,
            row=1,
        )

        async def _on_global(interaction: discord.Interaction) -> None:
            self.tab = "global"
            self.page = 0
            self.selected_key = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        g_btn.callback = _on_global  # type: ignore[method-assign]
        self.add_item(g_btn)

        s_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
            label="Servidor",
            style=discord.ButtonStyle.primary if self.tab == "servidor" else discord.ButtonStyle.secondary,
            disabled=(self.guild is None),
            row=1,
        )

        async def _on_server(interaction: discord.Interaction) -> None:
            self.tab = "servidor"
            self.page = 0
            self.selected_key = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        s_btn.callback = _on_server  # type: ignore[method-assign]
        self.add_item(s_btn)

        sel_src = str(selected_entry.get("source") or "shop") if selected_entry else "shop"
        if sel_src == "pet":
            action_label = "Activar mascota"
        elif sel_src in ("fish", "mine"):
            action_label = "Vender"
        elif sel_src == "egg_incubating":
            action_label = "Eclosionar"
        else:
            action_label = "Usar / Equipar"

        use_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
            label=action_label,
            style=discord.ButtonStyle.success,
            disabled=(not selected_actionable),
            row=1,
        )

        async def _on_use(interaction: discord.Interaction) -> None:
            if not self.selected_key:
                await _send_error(interaction, "Selecciona un objeto primero.")
                return
            key = self.selected_key
            if key.startswith("pet:"):
                pid = int(key.split(":", 1)[1])
                try:
                    pet = self.runtime.set_active_pet(self.author_id, pid)
                except RpgError as exc:
                    await _send_error(interaction, _format_rpg_error(exc))
                    return
                pname = pet.get("nickname") or pet.get("species_name") or f"#{pid}"
                msg = f"Ahora **{pname}** es tu mascota activa. Usa `/pet panel` para verla."
            elif key.startswith("fish:"):
                fid = key.split(":", 1)[1]
                try:
                    res = self.runtime.fish_sell_all(self.author_id, fish_id=fid)
                except RpgError as exc:
                    await _send_error(interaction, _format_rpg_error(exc))
                    return
                msg = (
                    f"Vendiste **{res['sold_count']}×** captura(s) por "
                    f"**{_fmt_credits(res['credits_earned'])}** "
                    f"(saldo: **{_fmt_credits(res['credits_after'])}**)."
                )
            elif key.startswith("mine:"):
                oid = key.split(":", 1)[1]
                try:
                    res = self.runtime.mine_sell_all(self.author_id, ore_id=oid)
                except RpgError as exc:
                    await _send_error(interaction, _format_rpg_error(exc))
                    return
                msg = (
                    f"Vendiste **{res['sold_count']}×** mineral(es) por "
                    f"**{_fmt_credits(res['credits_earned'])}** "
                    f"(saldo: **{_fmt_credits(res['credits_after'])}**)."
                )
            elif key.startswith("incubating_egg:"):
                eid = int(key.split(":", 1)[1])
                guild_id = int(self.guild.id) if self.guild is not None else None
                tier = await _resolve_tier(self.get_user_tier, self.author_id, guild_id)
                try:
                    hatched = self.runtime.hatch_egg(self.author_id, eid, tier=tier)
                except RpgError as exc:
                    await _send_error(interaction, _format_rpg_error(exc))
                    return
                pet = hatched.get("pet") if isinstance(hatched.get("pet"), dict) else hatched
                pname = pet.get("species_name") or pet.get("species_id") or "Mascota"
                rlbl = RARITY_LABELS_ES.get(str(pet.get("rarity") or "common"), "Común")
                msg = f"¡Eclosionó **{pname}** ({rlbl})! Usa `/pet panel` para verla."
            else:
                ok, _title, msg = await _execute_use_item(
                    interaction,
                    self.runtime,
                    key,
                    get_user_tier=self.get_user_tier,
                )
                if not ok:
                    await _send_error(interaction, msg)
                    return
            self.selected_key = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(notice=msg),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        use_btn.callback = _on_use  # type: ignore[method-assign]
        self.add_item(use_btn)

        # Row 2: Pagination + optional Sell All Fish/Minerals shortcut
        prev_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
            label="◀",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page <= 0),
            row=2,
        )

        async def _on_prev(interaction: discord.Interaction) -> None:
            self.page = max(0, self.page - 1)
            self.selected_key = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        prev_btn.callback = _on_prev  # type: ignore[method-assign]
        self.add_item(prev_btn)

        next_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
            label="▶",
            style=discord.ButtonStyle.secondary,
            disabled=(self.page >= total_pages - 1),
            row=2,
        )

        async def _on_next(interaction: discord.Interaction) -> None:
            self.page = min(total_pages - 1, self.page + 1)
            self.selected_key = None
            self._rebuild_controls()
            await interaction.response.edit_message(
                embed=self.build_embed(),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )

        next_btn.callback = _on_next  # type: ignore[method-assign]
        self.add_item(next_btn)

        if has_sellable_gather:
            sell_all_btn: discord.ui.Button[InventoryView] = discord.ui.Button(
                label="Vender pesca/mina",
                style=discord.ButtonStyle.secondary,
                row=2,
            )

            async def _on_sell_all(interaction: discord.Interaction) -> None:
                total_sold = 0
                total_cr = 0
                credits_after: int | None = None
                try:
                    rf = self.runtime.fish_sell_all(self.author_id)
                    total_sold += int(rf["sold_count"])
                    total_cr += int(rf["credits_earned"])
                    credits_after = int(rf["credits_after"])
                except NotFoundError:
                    pass
                try:
                    rm = self.runtime.mine_sell_all(self.author_id)
                    total_sold += int(rm["sold_count"])
                    total_cr += int(rm["credits_earned"])
                    credits_after = int(rm["credits_after"])
                except NotFoundError:
                    pass
                if total_sold <= 0:
                    await _send_error(interaction, "No tienes peces ni minerales para vender.")
                    return
                bal_txt = f" (saldo: **{_fmt_credits(credits_after)}**)" if credits_after is not None else ""
                notice = f"Vendiste **{total_sold}** peces/minerales por **{_fmt_credits(total_cr)}**{bal_txt}."
                self.selected_key = None
                self._rebuild_controls()
                await interaction.response.edit_message(
                    embed=self.build_embed(notice=notice),
                    view=self,
                    allowed_mentions=NO_MENTIONS,
                )

            sell_all_btn.callback = _on_sell_all  # type: ignore[method-assign]
            self.add_item(sell_all_btn)


async def handle_shop_global(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    categoria: Literal[
        "todos",
        "huevos",
        "cajas",
        "incubadora",
        "cuidado",
        "fondos",
        "insignias",
    ] = "todos",
    assets_dir: Path | None = None,
    get_user_tier: TierGetter | None = None,
) -> None:
    cat_key = _CATEGORY_FILTER_MAP.get(categoria)
    cat_label = _CATEGORY_LABELS.get(cat_key, "Todo") if cat_key else "Todo"
    view = GlobalShopView(
        author_id=interaction.user.id,
        runtime=runtime,
        category=cat_key,
        category_label=cat_label,
        assets_dir=assets_dir,
        get_user_tier=get_user_tier,
    )
    embed, _files = view.build_payload()
    await _send_reply(interaction, embed=embed, view=view)


async def handle_shop_server(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    settings = runtime.get_guild_settings(guild.id)
    if not int(settings["enabled"]):
        await _send_error(interaction, _format_rpg_error(GuildEconomyDisabledError()))
        return
    view = ServerShopView(author_id=interaction.user.id, guild=guild, runtime=runtime)
    await _send_reply(interaction, embed=view.build_embed(), view=view)


async def handle_shop_buy(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    item: str | None = None,
    *,
    cantidad: int = 1,
    tienda: Literal["auto", "global", "servidor"] = "auto",
    assets_dir: Path | None = None,
    get_user_tier: TierGetter | None = None,
) -> None:
    if not str(item or "").strip():
        await handle_shop_global(
            interaction,
            runtime,
            assets_dir=assets_dir,
            get_user_tier=get_user_tier,
        )
        return

    raw, qty, scope = _parse_shop_buy_tail(str(item), int(cantidad), tienda)
    low = raw.lower()
    guild = getattr(interaction, "guild", None)

    try:
        g_match = _resolve_global_shop_item(raw) if not low.startswith("server:") else None

        if scope == "global" or (scope == "auto" and g_match is not None and not low.startswith("server:")):
            if g_match is None:
                raise NotFoundError(
                    f"No encontré el artículo global `{raw}`. Abre la tienda con `/shop global` para elegirlo con botones."
                )
            res = runtime.buy_global_item(interaction.user.id, g_match.item_id, qty)
            it = res["item"]
            cr_e = rpg_emoji("rpg_credit")
            sh_e = rpg_emoji("rpg_shard")
            desc = (
                f"Compraste **{res['qty_bought']}× {it.name}**.\n\n"
                f"• Gastado: {cr_e} **{_fmt_num(res['credits_spent'])}**"
                + (f" + {sh_e} **{_fmt_num(res['shards_spent'])}**" if res["shards_spent"] > 0 else "")
                + f"\n• Saldo global: {cr_e} **{_fmt_num(res['credits_after'])}** · {sh_e} **{_fmt_num(res['shards_after'])}**"
            )
            await _send_reply(interaction, embed=card("Compra Global", desc, color=ACCENT))
            return

        if scope == "servidor" or low.startswith("server:") or (scope == "auto" and guild is not None):
            if guild is None:
                await _send_error(interaction, "La tienda del servidor solo está disponible dentro de un servidor.")
                return

            srv_id: int | None = None
            if low.startswith("server:") and low[7:].isdigit():
                srv_id = int(low[7:])
            elif low.startswith("#") and low[1:].isdigit():
                srv_id = int(low[1:])
            elif low.isdigit():
                srv_id = int(low)
            else:
                norm_q = _strip_accents_lower(raw)
                srv_items = runtime.list_guild_shop_items(guild.id)
                match = next((e for e in srv_items if _strip_accents_lower(str(e["name"])) == norm_q), None)
                if match is None and len(norm_q) >= 3:
                    match = next((e for e in srv_items if norm_q in _strip_accents_lower(str(e["name"]))), None)
                if match is not None:
                    srv_id = int(match["item_id"])

            if srv_id is None:
                raise NotFoundError(
                    f"No se encontró el artículo `{raw}`. Usa `/shop global` o `/shop server` para comprarlo con botones."
                )

            res = runtime.buy_guild_shop_item(guild.id, interaction.user.id, srv_id, qty)
            it = res["item"]
            sym = _local_sym(res["currency_symbol"])
            hint = f"\nUsa `/shop use {it['item_id']}` para canjearlo." if it["usable"] else ""
            desc = (
                f"Compraste **{res['qty_bought']}× {it['name']}** (`#{it['item_id']}`).\n\n"
                f"• Total pagado: **{sym} {_fmt_num(res['total_price'])}**\n"
                f"• Efectivo restante: **{sym} {_fmt_num(res['cash_after'])}**{hint}"
            )
            await _send_reply(interaction, embed=card("Compra del Servidor", desc, color=ACCENT))
            return

        raise NotFoundError(
            f"No se encontró el artículo `{raw}`. Usa `/shop global` para ver y comprar con botones."
        )
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))


async def handle_shop_use(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    item: str,
    *,
    mascota: int | None = None,
    get_user_tier: TierGetter | None = None,
) -> None:
    ok, title, msg = await _execute_use_item(
        interaction,
        runtime,
        item,
        pet_id=mascota,
        get_user_tier=get_user_tier,
    )
    if not ok:
        await _send_error(interaction, msg)
        return
    await _send_reply(interaction, embed=card(title, msg, color=ACCENT))


async def handle_shop_inv(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    vista: Literal["global", "servidor"] = "global",
    get_user_tier: TierGetter | None = None,
) -> None:
    guild = getattr(interaction, "guild", None)
    if vista == "servidor" and guild is None:
        await _send_error(interaction, "El inventario del servidor solo está disponible dentro de un servidor.")
        return
    view = InventoryView(
        author_id=interaction.user.id,
        user=interaction.user,
        guild=guild,
        runtime=runtime,
        tab=vista,
        get_user_tier=get_user_tier,
    )
    await _send_reply(interaction, embed=view.build_embed(), view=view)


async def handle_shop_admin(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    accion: Literal["crear", "eliminar", "listar"],
    nombre: str | None = None,
    precio: int | None = None,
    rol: discord.Role | None = None,
    stock: int | None = None,
    descripcion: str | None = None,
    consumible: bool | None = None,
    item_id: int | None = None,
    get_user_tier: TierGetter | None = None,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return
    if not _has_manage_guild(interaction):
        await _send_error(interaction, "Necesitas el permiso **Gestionar servidor** para administrar la tienda.")
        return

    tier = await _resolve_tier(get_user_tier, interaction.user.id, guild.id)
    perks = get_tier_perks(tier)
    settings = runtime.get_guild_settings(guild.id)
    sym = _local_sym(settings["currency_symbol"])

    cap_str = _fmt_cap(perks.max_server_shop_items)
    try:
        if accion == "listar":
            items = runtime.list_guild_shop_items(guild.id)
            if not items:
                await _send_reply(
                    interaction,
                    embed=card(
                        f"Shop Admin · {guild.name}",
                        f"No hay artículos creados (**0/{cap_str}** slots).",
                        color=ACCENT,
                    ),
                )
                return
            lines = []
            for it in items:
                st = "∞" if it["stock"] is None else str(it["stock"])
                rl = f" · Rol {_resolve_role_label(guild, it['role_id'])}" if it["role_id"] else ""
                lines.append(
                    f"• `#{it['item_id']}` **{it['name']}** — **{sym} {_fmt_num(it['price'])}** (stock {st}){rl}"
                )
            await _send_reply(
                interaction,
                embed=card(
                    f"Shop Admin · {guild.name}",
                    "\n".join(lines),
                    color=ACCENT,
                    footer=f"Artículos: {len(items)}/{cap_str} (tier {perks.tier})",
                ),
            )
            return

        if accion == "eliminar":
            if item_id is None:
                await _send_error(interaction, "Indica el `item_id` del artículo a eliminar.")
                return
            ok = runtime.delete_guild_shop_item(guild.id, int(item_id))
            if not ok:
                await _send_error(interaction, f"No se encontró el artículo `#{item_id}`.")
                return
            await _send_reply(
                interaction,
                embed=card(
                    "Shop Admin · Artículo Eliminado",
                    f"Se eliminó el artículo `#{item_id}` de la tienda del servidor.",
                    color=ACCENT,
                ),
            )
            return

        # crear
        if not nombre or precio is None:
            await _send_error(interaction, "Indica `nombre` y `precio` para crear el artículo.")
            return
        is_usable = bool(consumible) if consumible is not None else (rol is not None)
        created = runtime.create_guild_shop_item(
            guild.id,
            name=nombre,
            price=int(precio),
            description=descripcion or "",
            role_id=rol.id if rol is not None else None,
            stock=stock,
            usable=is_usable,
            created_by=interaction.user.id,
            tier=tier,
        )
        stock_txt = "Ilimitado" if created["stock"] is None else str(created["stock"])
        role_txt = f"\n• Rol recompensa: **@{rol.name}**" if rol is not None else ""
        desc = (
            f"Artículo creado: **{created['name']}** (`#{created['item_id']}`)\n"
            f"• Precio: **{sym} {_fmt_num(created['price'])}**\n"
            f"• Stock: **{stock_txt}** · Canjeable: **{'Sí' if created['usable'] else 'No'}**{role_txt}"
        )
        limit_footer = (
            f"Límite de tienda ({perks.tier}): artículos ilimitados"
            if perks.max_server_shop_items is None
            else f"Límite de tienda ({perks.tier}): máx. {perks.max_server_shop_items} artículos"
        )
        await _send_reply(
            interaction,
            embed=card(
                "Shop Admin · Artículo Creado",
                desc,
                color=ACCENT,
                footer=limit_footer,
            ),
        )
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))


# ---------------------------------------------------------------------------
# 3. `/xp` — Tarjeta PNG de Perfil, Leaderboards y Roles por Nivel
# ---------------------------------------------------------------------------


def _build_global_top_embed(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    mode: Literal["chat_xp", "credits"] = "chat_xp",
) -> discord.Embed:
    trophy = rpg_emoji("rpg_trophy")
    lines: list[str] = []
    if mode == "credits":
        rows = runtime.get_global_leaderboard(kind="credits", limit=10)
        cr_e = rpg_emoji("rpg_credit")
        sh_e = rpg_emoji("rpg_shard")
        for row in rows:
            label = _resolve_member_label(interaction, int(row["user_id"]))
            medal = f"{trophy} " if int(row["rank"]) == 1 else ""
            lines.append(
                f"{medal}`#{row['rank']:02d}` **{label}** — {cr_e} **{_fmt_num(row['credits'])}** "
                f"· {sh_e} `{_fmt_num(row['shards'])}`"
            )
        if not lines:
            lines.append("Aún no hay riqueza global registrada.")
        my_rank = runtime.get_global_rank(interaction.user.id, kind="credits")
        footer = "Ranking global de créditos"
        if my_rank > 0:
            footer = f"Tu puesto: #{my_rank} · {footer}"
        return card("Top Global · Riqueza Global", "\n".join(lines), color=ACCENT, footer=footer)

    rows = runtime.get_global_leaderboard(kind="chat_xp", limit=10)
    for row in rows:
        chat_xp = int(row["chat_activity_xp"])
        chat_lv = level_from_xp(chat_xp)
        label = _resolve_member_label(interaction, int(row["user_id"]))
        medal = f"{trophy} " if int(row["rank"]) == 1 else ""
        lines.append(f"{medal}`#{row['rank']:02d}` **{label}** — Niv. **{chat_lv}** · `{_fmt_num(chat_xp)} XP`")

    if not lines:
        lines.append("Aún no hay actividad registrada en el ranking global.")

    my_rank = runtime.get_global_rank(interaction.user.id, kind="chat_xp")
    footer = "Ranking puro de actividad de chat (sin multiplicadores ni P2W)"
    if my_rank > 0:
        footer = f"Tu puesto: #{my_rank} · {footer}"
    return card("Top Global · Actividad de Chat", "\n".join(lines), color=ACCENT, footer=footer)


class GlobalTopView(_AuthorLockedView):
    """Alterna entre Top Global de Actividad de Chat (XP) y Top Riqueza Global."""

    def __init__(
        self,
        *,
        author_id: int,
        runtime: RpgRuntime,
        mode: Literal["chat_xp", "credits"] = "chat_xp",
    ) -> None:
        super().__init__(author_id)
        self.runtime = runtime
        self.mode: Literal["chat_xp", "credits"] = mode
        self._sync_styles()

    def _sync_styles(self) -> None:
        self.xp_btn.style = (
            discord.ButtonStyle.primary if self.mode == "chat_xp" else discord.ButtonStyle.secondary
        )
        self.wealth_btn.style = (
            discord.ButtonStyle.primary if self.mode == "credits" else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="Actividad (XP)", style=discord.ButtonStyle.primary)
    async def xp_btn(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[GlobalTopView],
    ) -> None:
        self.mode = "chat_xp"
        self._sync_styles()
        embed = _build_global_top_embed(interaction, self.runtime, mode="chat_xp")
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Riqueza Global", style=discord.ButtonStyle.secondary)
    async def wealth_btn(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[GlobalTopView],
    ) -> None:
        self.mode = "credits"
        self._sync_styles()
        embed = _build_global_top_embed(interaction, self.runtime, mode="credits")
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


def _build_server_top_embed(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    guild: Any,
    *,
    mode: Literal["server_xp", "cash"] = "server_xp",
) -> discord.Embed:
    rows = runtime.get_guild_leaderboard(guild.id, kind=mode, limit=10)
    settings = runtime.get_guild_settings(guild.id)
    sym = _local_sym(settings["currency_symbol"])
    trophy = rpg_emoji("rpg_trophy")

    lines: list[str] = []
    if mode == "cash":
        for row in rows:
            label = _resolve_member_label(interaction, int(row["user_id"]))
            medal = f"{trophy} " if int(row["rank"]) == 1 else ""
            lines.append(
                f"{medal}`#{row['rank']:02d}` **{label}** — **{sym} {_fmt_num(row['total'])}** "
                f"(ef. {_fmt_num(row['cash'])} · bco. {_fmt_num(row['bank'])})"
            )
        title = f"Top Servidor · Riqueza Local ({guild.name})"
        my_rank = runtime.get_guild_rank(guild.id, interaction.user.id, kind="cash")
    else:
        for row in rows:
            label = _resolve_member_label(interaction, int(row["user_id"]))
            medal = f"{trophy} " if int(row["rank"]) == 1 else ""
            lines.append(
                f"{medal}`#{row['rank']:02d}` **{label}** — Niv. **{row['server_level']}** · "
                f"`{_fmt_num(row['server_xp'])} XP`"
            )
        title = f"Top Servidor · XP ({guild.name})"
        my_rank = runtime.get_guild_rank(guild.id, interaction.user.id, kind="server_xp")

    if not lines:
        lines.append("Aún no hay miembros registrados en este servidor.")

    footer = f"Tu puesto: #{my_rank}" if my_rank > 0 else "Ranking del servidor"
    return card(title, "\n".join(lines), color=ACCENT, footer=footer)


class ServerTopView(_AuthorLockedView):
    """Alterna entre Top XP del Servidor y Top Riqueza Local cuando la economía local está activa."""

    def __init__(
        self,
        *,
        author_id: int,
        guild: Any,
        runtime: RpgRuntime,
        mode: Literal["server_xp", "cash"] = "server_xp",
    ) -> None:
        super().__init__(author_id)
        self.guild = guild
        self.runtime = runtime
        self.mode: Literal["server_xp", "cash"] = mode
        self._sync_styles()

    def _sync_styles(self) -> None:
        self.xp_btn.style = (
            discord.ButtonStyle.primary if self.mode == "server_xp" else discord.ButtonStyle.secondary
        )
        self.eco_btn.style = (
            discord.ButtonStyle.primary if self.mode == "cash" else discord.ButtonStyle.secondary
        )

    @discord.ui.button(label="XP del Servidor", style=discord.ButtonStyle.primary)
    async def xp_btn(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[ServerTopView],
    ) -> None:
        self.mode = "server_xp"
        self._sync_styles()
        embed = _build_server_top_embed(interaction, self.runtime, self.guild, mode="server_xp")
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Riqueza Local", style=discord.ButtonStyle.secondary)
    async def eco_btn(
        self,
        interaction: discord.Interaction,
        _button: discord.ui.Button[ServerTopView],
    ) -> None:
        self.mode = "cash"
        self._sync_styles()
        embed = _build_server_top_embed(interaction, self.runtime, self.guild, mode="cash")
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


def _resolve_badge_token(token: str) -> str | None:
    clean = str(token or "").strip()
    if not clean:
        return None
    low = clean.lower()
    if low in BADGE_CATALOG:
        return low
    if f"badge_{low}" in BADGE_CATALOG:
        return f"badge_{low}"
    norm = _strip_accents_lower(clean)
    for bid, meta in BADGE_CATALOG.items():
        if _strip_accents_lower(str(meta.get("name", ""))) == norm:
            return bid
    if len(norm) >= 3:
        for bid, meta in BADGE_CATALOG.items():
            if norm in _strip_accents_lower(str(meta.get("name", ""))) or norm in bid:
                return bid
    return None


async def _render_user_xp_card_bytes(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    target: Any,
    *,
    assets_dir: Path | None = None,
    override_bg: str | None = None,
    override_badges: list[str] | None = None,
    override_accent_hex: str | None = None,
    clear_accent: bool = False,
    override_dark_mode: bool | None = None,
    override_custom_bg_path: str | None = None,
    override_bg_bytes: bytes | None = None,
    clear_custom_bg: bool = False,
    preview_watermark: str | None = None,
) -> bytes:
    guild = getattr(interaction, "guild", None)

    avatar_bytes: bytes | None = None
    disp_av = getattr(target, "display_avatar", None)
    if disp_av is not None and callable(getattr(disp_av, "read", None)):
        try:
            avatar_bytes = await disp_av.read()
        except Exception:
            avatar_bytes = None

    profile = runtime.get_global_profile(target.id)
    eq_badges = (
        list(override_badges)
        if override_badges is not None
        else list(profile.get("equipped_badges") or ())
    )
    badge_id = eq_badges[0] if eq_badges else None
    badge_label = BADGE_CATALOG.get(badge_id, {}).get("name", "") if badge_id else ""

    if clear_accent:
        accent_hex: str | None = None
    elif override_accent_hex is not None:
        accent_hex = override_accent_hex or None
    else:
        accent_hex = str(profile.get("card_accent_hex") or "").strip() or None

    dark_mode = (
        bool(override_dark_mode)
        if override_dark_mode is not None
        else bool(profile.get("card_dark_mode", False))
    )

    if clear_custom_bg or override_bg_bytes is not None:
        custom_bg_path: str | None = None
    elif override_custom_bg_path is not None:
        custom_bg_path = override_custom_bg_path or None
    else:
        custom_bg_path = str(profile.get("custom_bg_path") or "").strip() or None

    raw_pet = profile.get("active_pet")
    active_pet_payload: dict[str, Any] | None = None
    if isinstance(raw_pet, dict):
        active_pet_payload = {
            **raw_pet,
            "visual_variant": str(raw_pet.get("visual_variant") or "normal"),
            "custom_avatar_path": str(raw_pet.get("custom_avatar_path") or "").strip() or None,
        }

    server_level: int | None = None
    server_xp: int | None = None
    server_next_xp: int | None = None
    server_rank: int | None = None
    server_name = ""
    if guild is not None:
        gbal = runtime.get_guild_balance(guild.id, target.id)
        server_level = int(gbal["server_level"])
        server_xp = int(gbal["server_level_xp"])
        server_next_xp = int(gbal["server_next_level_xp"])
        srank = runtime.get_guild_rank(guild.id, target.id, kind="server_xp")
        server_rank = srank if srank > 0 else None
        server_name = str(getattr(guild, "name", "") or "")

    return await asyncio.to_thread(
        render_xp_card,
        username=str(getattr(target, "name", None) or f"user_{target.id}"),
        display_name=_display_name(target),
        avatar_bytes=avatar_bytes,
        level=int(profile["level"]),
        xp=int(profile["level_xp"]),
        next_xp=int(profile["next_level_xp"]),
        total_xp=int(profile["xp"]),
        global_rank=int(profile["global_rank"]) if profile.get("global_rank") else None,
        credits=int(profile["credits"]),
        shards=int(profile["shards"]),
        server_level=server_level,
        server_xp=server_xp,
        server_next_xp=server_next_xp,
        server_rank=server_rank,
        server_name=server_name,
        active_pet=active_pet_payload,
        equipped_bg=str(override_bg or profile.get("equipped_bg") or "bg_default"),
        equipped_badge=badge_id,
        equipped_badges=eq_badges,
        badge_label=badge_label,
        bg_bytes=override_bg_bytes,
        custom_bg_path=custom_bg_path,
        accent_hex=accent_hex,
        dark_mode=dark_mode,
        preview_watermark=preview_watermark,
        lang="es",
        assets_dir=assets_dir,
    )


async def handle_xp_perfil(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    usuario: discord.User | None = None,
    *,
    assets_dir: Path | None = None,
) -> None:
    target = usuario or interaction.user

    resp = getattr(interaction, "response", None)
    if (
        not getattr(interaction, "_is_prefix", False)
        and resp is not None
        and callable(getattr(resp, "defer", None))
        and not resp.is_done()
    ):
        await resp.defer()

    png_bytes = await _render_user_xp_card_bytes(
        interaction,
        runtime,
        target,
        assets_dir=assets_dir,
    )
    png_file = discord.File(io.BytesIO(png_bytes), filename=f"xp_{target.id}.png")
    await _send_reply(interaction, file=png_file)


async def handle_xp_estilo(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    acento: str | None = None,
    modo_oscuro: Literal["activar", "desactivar"] | None = None,
    insignias: str | None = None,
    fondo: discord.Attachment | None = None,
    quitar_fondo: bool = False,
    vista_previa: bool = False,
    get_user_tier: TierGetter | None = None,
    assets_dir: Path | None = None,
) -> None:
    user = interaction.user
    uid = int(user.id)
    guild = getattr(interaction, "guild", None)
    tier = await _resolve_tier(get_user_tier, uid, getattr(guild, "id", None))
    perks = get_tier_perks(tier)
    profile = runtime.get_global_profile(uid)

    if (
        acento is None
        and modo_oscuro is None
        and insignias is None
        and fondo is None
        and not quitar_fondo
        and not vista_previa
    ):
        cur_accent = str(profile.get("card_accent_hex") or "").strip() or "Predeterminado del tema"
        cur_dark = "Activado (`#0B0B0C`)" if profile.get("card_dark_mode") else "Desactivado"
        cur_badges = list(profile.get("equipped_badges") or ())
        badges_txt = (
            ", ".join(f"**{BADGE_CATALOG.get(b, {}).get('name', b)}** (`{b}`)" for b in cur_badges)
            if cur_badges
            else "Ninguna"
        )
        has_custom = bool(str(profile.get("custom_bg_path") or "").strip())
        bg_txt = (
            "Foto personalizada activa"
            if has_custom
            else BG_THEMES.get(str(profile.get("equipped_bg") or "bg_default"), {}).get("name", "Default")
        )
        desc = (
            f"• Color de acento: **{cur_accent}** *(rango `[BASIC]+`)*\n"
            f"• Modo oscuro editorial: **{cur_dark}** *(rango `[BASIC]+`)*\n"
            f"• Insignias (**{len(cur_badges)}/{perks.max_badges}**): {badges_txt}\n"
            f"• Fondo de tarjeta: **{bg_txt}** *(foto propia en `[PREMIUM]+`)*\n\n"
            "*Tip: Usa `vista_previa: True` (o prueba cualquier opción visual) para ver cómo quedaría tu tarjeta XP al instante.*"
        )
        await _send_reply(
            interaction,
            embed=card(f"Estilo de Tarjeta XP · {_display_name(user)}", desc, color=ACCENT),
        )
        return

    # 1. Validar acento HEX
    parsed_accent: str | None = None
    clear_accent = False
    if acento is not None:
        raw_acc = str(acento).strip()
        if raw_acc.lower() in ("quitar", "reset", "none", "default", "ninguno", "off"):
            clear_accent = True
            parsed_accent = ""
        else:
            m = _HEX_INPUT_RE.match(raw_acc)
            if m is None:
                await _send_error(
                    interaction,
                    "Color HEX inválido. Usa el formato `#RRGGBB` (por ejemplo `#38BDF8`) o `quitar`.",
                )
                return
            parsed_accent = f"#{m.group(1).upper()}"

    # 2. Validar modo oscuro
    parsed_dark: bool | None = None
    if modo_oscuro is not None:
        parsed_dark = modo_oscuro == "activar"

    # 3. Validar insignias
    parsed_badges: list[str] | None = None
    unowned_preview_badges: list[str] = []
    if insignias is not None:
        raw_b = str(insignias).strip()
        if raw_b.lower() in ("quitar", "reset", "none", "ninguna", "ninguno", "off"):
            parsed_badges = []
        else:
            tokens = [t.strip() for t in re.split(r"[,;]+", raw_b) if t.strip()]
            if len(tokens) == 1 and " " in tokens[0] and _resolve_badge_token(tokens[0]) is None:
                tokens = [t.strip() for t in tokens[0].split() if t.strip()]
            resolved_badges: list[str] = []
            for tok in tokens:
                bid = _resolve_badge_token(tok)
                if bid is None:
                    avail = ", ".join(f"`{k}`" for k in list(BADGE_CATALOG.keys())[:10])
                    await _send_error(
                        interaction,
                        f"Insignia desconocida: `{tok}`. Insignias disponibles: {avail}.",
                    )
                    return
                if bid not in resolved_badges:
                    resolved_badges.append(bid)
            if len(resolved_badges) > 4:
                await _send_error(
                    interaction,
                    "Puedes mostrar hasta un máximo de **4 insignias** simultáneas en tu tarjeta XP.",
                )
                return
            for bid in resolved_badges:
                if not runtime.storage.has_global_item(uid, bid, 1):
                    unowned_preview_badges.append(bid)
            parsed_badges = resolved_badges

    # 4. Validar y moderar imagen adjunta (`fondo`) ANTES de cualquier preview o guardado
    uploaded_bg_png: bytes | None = None
    if fondo is not None:
        resp = getattr(interaction, "response", None)
        if (
            not getattr(interaction, "_is_prefix", False)
            and resp is not None
            and callable(getattr(resp, "defer", None))
            and not resp.is_done()
        ):
            await resp.defer(ephemeral=True)
        uploaded_bg_png, err_msg = await _validate_and_moderate_upload(
            interaction,
            fondo,
            max_dim=(1920, 1080),
        )
        if err_msg is not None or uploaded_bg_png is None:
            await _send_error(interaction, err_msg or "No se pudo validar la imagen adjunta.")
            return

    # 5. Determinar si corresponde modo Vista Previa (por `vista_previa=True` o por perk visual bloqueado por tier)
    required_tier_badge: str | None = None
    if uploaded_bg_png is not None and not perks.allow_custom_bg_and_pet_variant:
        required_tier_badge = "[PREMIUM]"
    elif parsed_badges is not None and len(parsed_badges) > perks.max_badges:
        required_tier_badge = "[PREMIUM]" if len(parsed_badges) > 2 else "[BASIC]"
    elif (
        (parsed_accent and not clear_accent) or (parsed_dark is True)
    ) and not perks.allow_accent_and_dark_card:
        required_tier_badge = "[BASIC]"

    # Si no es vista previa ni tier-locked y falta poseer una insignia, error claro de propiedad
    if unowned_preview_badges and not vista_previa and required_tier_badge is None:
        missing_names = ", ".join(
            f"**{BADGE_CATALOG[b]['name']}** (`{b}`)" for b in unowned_preview_badges
        )
        await _send_error(
            interaction,
            f"Aún no posees: {missing_names}. Desbloquéalas en `/shop global` o pasa `vista_previa: True` para probarlas.",
        )
        return

    if vista_previa or required_tier_badge is not None:
        if required_tier_badge is not None:
            watermark = f"VISTA PREVIA · {required_tier_badge}"
            note = (
                f"Así se vería tu tarjeta XP real con este estilo.\n"
                f"Esta personalización visual está disponible con **{required_tier_badge}** "
                "*(100% cosmética, sin ventajas de XP ni combate)*."
            )
        elif unowned_preview_badges:
            watermark = "VISTA PREVIA · TIENDA"
            note = (
                "Vista previa con insignias de la tienda aún no desbloqueadas.\n"
                "Consíguelas en `/shop global` para equiparlas de forma permanente."
            )
        else:
            watermark = "VISTA PREVIA"
            note = (
                "Vista previa generada sin modificar tu tarjeta actual.\n"
                "Ejecuta `/xp estilo` sin `vista_previa` para guardar estos cambios."
            )

        png_bytes = await _render_user_xp_card_bytes(
            interaction,
            runtime,
            user,
            assets_dir=assets_dir,
            override_badges=parsed_badges,
            override_accent_hex=parsed_accent if not clear_accent else None,
            clear_accent=clear_accent,
            override_dark_mode=parsed_dark,
            override_bg_bytes=uploaded_bg_png,
            clear_custom_bg=bool(quitar_fondo or uploaded_bg_png is not None),
            preview_watermark=watermark,
        )
        p_file = discord.File(io.BytesIO(png_bytes), filename="xp_estilo_preview.png")
        p_embed = card(
            f"Vista Previa de Estilo XP · {_display_name(user)}",
            note,
            color=ACCENT,
            footer="Vista previa efímera · Tu configuración guardada no ha cambiado",
        )
        p_embed.set_image(url="attachment://xp_estilo_preview.png")
        await _send_reply(interaction, embed=p_embed, file=p_file, ephemeral=True)
        return

    # 6. Guardar personalización real
    resp = getattr(interaction, "response", None)
    if (
        not getattr(interaction, "_is_prefix", False)
        and resp is not None
        and callable(getattr(resp, "defer", None))
        and not resp.is_done()
    ):
        await resp.defer()

    cust_kwargs: dict[str, Any] = {"tier": tier}
    if parsed_accent is not None:
        cust_kwargs["accent_hex"] = parsed_accent
    if parsed_dark is not None:
        cust_kwargs["dark_mode"] = parsed_dark
    if parsed_badges is not None:
        cust_kwargs["badges"] = parsed_badges

    bg_dir = _resolve_data_dir(interaction, runtime) / "rpg_custom_bg"
    target_bg_file = bg_dir / f"{uid}.png"
    if uploaded_bg_png is not None:
        bg_dir.mkdir(parents=True, exist_ok=True)
        target_bg_file.write_bytes(uploaded_bg_png)
        cust_kwargs["custom_bg_path"] = str(target_bg_file)
    elif quitar_fondo:
        try:
            if target_bg_file.is_file():
                target_bg_file.unlink()
        except OSError:
            pass
        cust_kwargs["custom_bg_path"] = ""

    try:
        updated = runtime.set_card_customization(uid, **cust_kwargs)
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    png_bytes = await _render_user_xp_card_bytes(
        interaction,
        runtime,
        user,
        assets_dir=assets_dir,
    )
    out_file = discord.File(io.BytesIO(png_bytes), filename=f"xp_{uid}.png")

    acc_lbl = updated.get("card_accent_hex") or "Predeterminado"
    dark_lbl = "Activado" if updated.get("card_dark_mode") else "Desactivado"
    b_list = list(updated.get("equipped_badges") or ())
    b_lbl = (
        ", ".join(BADGE_CATALOG.get(b, {}).get("name", b) for b in b_list)
        if b_list
        else "Ninguna"
    )
    bg_lbl = (
        "Foto personalizada"
        if str(updated.get("custom_bg_path") or "").strip()
        else BG_THEMES.get(str(updated.get("equipped_bg") or "bg_default"), {}).get("name", "Default")
    )
    embed = card(
        "Estilo de Tarjeta XP Actualizado",
        f"• Acento: **{acc_lbl}** · Modo oscuro: **{dark_lbl}**\n"
        f"• Insignias (**{len(b_list)}/{perks.max_badges}**): **{b_lbl}**\n"
        f"• Fondo: **{bg_lbl}**",
        color=ACCENT,
    )
    embed.set_image(url=f"attachment://xp_{uid}.png")
    await _send_reply(interaction, embed=embed, file=out_file)


async def handle_xp_top(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    ambito: Literal["global", "servidor"] = "global",
) -> None:
    if ambito == "global":
        embed = _build_global_top_embed(interaction, runtime, mode="chat_xp")
        view = GlobalTopView(author_id=interaction.user.id, runtime=runtime)
        await _send_reply(interaction, embed=embed, view=view)
        return

    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "El ranking del servidor solo puede consultarse dentro de un servidor.")
        return

    embed = _build_server_top_embed(interaction, runtime, guild, mode="server_xp")
    settings = runtime.get_guild_settings(guild.id)
    view = (
        ServerTopView(author_id=interaction.user.id, guild=guild, runtime=runtime)
        if int(settings["enabled"])
        else None
    )
    await _send_reply(interaction, embed=embed, view=view)


async def handle_xp_roles(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    accion: Literal["ver", "agregar", "quitar", "tarjeta"] = "ver",
    nivel: int | None = None,
    rol: discord.Role | None = None,
    tarjeta_nivel: Literal["on", "off"] | None = None,
    canal: discord.TextChannel | None = None,
    get_user_tier: TierGetter | None = None,
) -> None:
    guild = getattr(interaction, "guild", None)
    if guild is None:
        await _send_error(interaction, "Este comando solo puede usarse dentro de un servidor.")
        return

    tier = await _resolve_tier(get_user_tier, interaction.user.id, guild.id)
    perks = get_tier_perks(tier)

    if accion == "ver":
        roles = runtime.list_level_roles(guild.id)
        settings = runtime.get_guild_settings(guild.id)
        card_state = "Activadas" if settings["levelup_card_enabled"] else "Desactivadas"
        ch_id = settings.get("levelup_channel_id")
        ch_txt = f"<#{int(ch_id)}>" if ch_id else "Canal actual"
        if not roles:
            body = (
                "No hay roles automáticos por nivel configurados.\n\n"
                f"• Tarjeta de subida de nivel: **{card_state}** ({ch_txt})"
            )
        else:
            trophy = rpg_emoji("rpg_trophy")
            lines = [
                f"{trophy} Nivel **{r['level']}** → **{_resolve_role_label(guild, r['role_id'])}**"
                for r in roles
            ]
            body = "\n".join(lines) + f"\n\n• Tarjeta de subida de nivel: **{card_state}** ({ch_txt})"
        footer = f"Roles por nivel: {len(roles)}/{_fmt_cap(perks.max_level_roles)}"
        await _send_reply(
            interaction,
            embed=card(f"Roles por Nivel · {guild.name}", body, color=ACCENT, footer=footer),
        )
        return

    if not _has_manage_guild(interaction):
        await _send_error(
            interaction,
            "Necesitas el permiso **Gestionar servidor** para modificar roles de nivel.",
        )
        return

    try:
        if accion == "agregar":
            if nivel is None or rol is None:
                await _send_error(interaction, "Indica `nivel` y `rol` para añadir la recompensa automática.")
                return
            entry = runtime.set_level_role(guild.id, int(nivel), rol.id, tier=tier)
            roles = runtime.list_level_roles(guild.id)
            footer = f"Roles por nivel: {len(roles)}/{_fmt_cap(perks.max_level_roles)} (tier {perks.tier})"
            await _send_reply(
                interaction,
                embed=card(
                    "Roles por Nivel · Configurado",
                    f"Al alcanzar el **nivel {entry['level']}** se otorgará **@{rol.name}**.",
                    color=ACCENT,
                    footer=footer,
                ),
            )
            return

        if accion == "quitar":
            if nivel is None:
                await _send_error(interaction, "Indica el `nivel` cuyo rol automático deseas quitar.")
                return
            removed = runtime.remove_level_role(guild.id, int(nivel))
            if not removed:
                await _send_error(interaction, f"No había ningún rol configurado para el nivel **{nivel}**.")
                return
            await _send_reply(
                interaction,
                embed=card(
                    "Roles por Nivel · Eliminado",
                    f"Se eliminó el rol automático del **nivel {nivel}**.",
                    color=ACCENT,
                ),
            )
            return

        # tarjeta
        if tarjeta_nivel is None and canal is None:
            await _send_error(interaction, "Indica `tarjeta_nivel` (`on`/`off`) o un `canal`.")
            return
        updates: dict[str, Any] = {}
        if tarjeta_nivel is not None:
            updates["levelup_card_enabled"] = 1 if tarjeta_nivel == "on" else 0
        if canal is not None:
            updates["levelup_channel_id"] = int(canal.id)
        settings = runtime.update_guild_settings(guild.id, **updates)
        card_state = "Activadas" if settings["levelup_card_enabled"] else "Desactivadas"
        ch_id = settings.get("levelup_channel_id")
        ch_txt = f"<#{int(ch_id)}>" if ch_id else "Canal actual"
        await _send_reply(
            interaction,
            embed=card(
                "Tarjeta de Subida de Nivel",
                f"• Estado: **{card_state}**\n• Canal: {ch_txt}",
                color=ACCENT,
            ),
        )
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))


async def handle_xp_config(
    interaction: discord.Interaction,
    runtime: RpgRuntime,
    *,
    xp_global: Literal["activar", "desactivar"] | None = None,
    xp_servidor: Literal["activar", "desactivar"] | None = None,
    tarjeta_nivel: Literal["activar", "desactivar"] | None = None,
    canal_nivel: discord.TextChannel | None = None,
) -> None:
    """Consulta o configura XP global, XP del servidor y tarjetas de nivel (solo admins)."""
    guild = interaction.guild
    if guild is None:
        await _send_error(interaction, "Este comando solo funciona dentro de un servidor.")
        return

    modifying = any(
        val is not None for val in (xp_global, xp_servidor, tarjeta_nivel, canal_nivel)
    )
    if not modifying:
        settings = runtime.get_guild_settings(guild.id)
        g_txt = "Activado" if int(settings.get("global_xp_enabled", 1)) else "Desactivado"
        s_txt = "Activado" if int(settings.get("server_xp_enabled", 1)) else "Desactivado"
        c_txt = "Activada" if int(settings.get("levelup_card_enabled", 1)) else "Desactivada"
        ch_id = settings.get("levelup_channel_id")
        ch_txt = f"<#{int(ch_id)}>" if ch_id else "Canal actual"
        await _send_reply(
            interaction,
            embed=card(
                f"Configuración de XP · {guild.name}",
                (
                    f"• **XP Global:** {g_txt}\n"
                    f"• **XP del Servidor:** {s_txt}\n"
                    f"• **Tarjeta de subida de nivel:** {c_txt}\n"
                    f"• **Canal de nivel:** {ch_txt}"
                ),
                color=ACCENT,
                footer="Solo administradores (Gestionar servidor) pueden cambiar estos ajustes.",
            ),
        )
        return

    if not _has_manage_guild(interaction):
        await _send_error(
            interaction,
            "Necesitas el permiso **Gestionar servidor** para modificar la configuración de XP.",
        )
        return

    updates: dict[str, Any] = {}
    if xp_global is not None:
        updates["global_xp_enabled"] = 1 if xp_global == "activar" else 0
    if xp_servidor is not None:
        updates["server_xp_enabled"] = 1 if xp_servidor == "activar" else 0
    if tarjeta_nivel is not None:
        updates["levelup_card_enabled"] = 1 if tarjeta_nivel == "activar" else 0
    if canal_nivel is not None:
        updates["levelup_channel_id"] = int(canal_nivel.id)

    try:
        settings = runtime.update_guild_settings(guild.id, **updates)
    except (ValueError, RpgError) as exc:
        await _send_error(interaction, _format_rpg_error(exc))
        return

    g_txt = "Activado" if int(settings.get("global_xp_enabled", 1)) else "Desactivado"
    s_txt = "Activado" if int(settings.get("server_xp_enabled", 1)) else "Desactivado"
    c_txt = "Activada" if int(settings.get("levelup_card_enabled", 1)) else "Desactivada"
    ch_id = settings.get("levelup_channel_id")
    ch_txt = f"<#{int(ch_id)}>" if ch_id else "Canal actual"
    await _send_reply(
        interaction,
        embed=card(
            "Configuración de XP · Actualizada",
            (
                f"• **XP Global:** {g_txt}\n"
                f"• **XP del Servidor:** {s_txt}\n"
                f"• **Tarjeta de subida de nivel:** {c_txt}\n"
                f"• **Canal de nivel:** {ch_txt}"
            ),
            color=ACCENT,
            footer=f"Servidor: {guild.name}",
        ),
    )


# ---------------------------------------------------------------------------
# Grupos Slash: EcoGroup, ShopGroup, XpGroup
# (Subcomandos registrados vía `@self.command(...)` -> `binding=None`, 100%
#  compatible tanto con Discord slash como con `prefix_runner.py`.)
# ---------------------------------------------------------------------------


async def _check_rpg_not_banned(runtime: RpgRuntime, interaction: discord.Interaction) -> bool:
    uid = int(interaction.user.id)
    ban = runtime.get_rpg_ban(uid)
    if ban is None:
        return True
    reason = str(ban.get("reason") or "").strip() or "Sin motivo especificado."
    await _send_error(
        interaction,
        f"{rpg_emoji('rpg_lock')} Estás baneado del sistema RPG global de Null.\n**Motivo:** {reason}",
    )
    return False


class EcoGroup(app_commands.Group):
    """Grupo `/eco` para economía global y sandbox local por servidor."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_rpg_not_banned(self.runtime, interaction)

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        get_user_tier: TierGetter | None = None,
    ) -> None:
        super().__init__(
            name="eco",
            description="Economía global, misiones diarias y sandbox local del servidor.",
        )
        self.runtime = runtime
        self.get_user_tier = get_user_tier

        @self.command(
            name="daily",
            description="Reclama tus créditos y shards diarios (o regálalos con bonus).",
        )
        @app_commands.describe(usuario="Usuario al que regalar tu diario para ganar bonus social")
        async def daily(
            interaction: discord.Interaction,
            usuario: discord.User | None = None,
        ) -> None:
            await handle_eco_daily(
                interaction,
                runtime,
                usuario=usuario,
                get_user_tier=get_user_tier,
            )

        @self.command(
            name="balance",
            description="Muestra tu saldo global y tu saldo local si está activo en el servidor.",
        )
        @app_commands.describe(usuario="Usuario cuyo balance deseas consultar")
        async def balance(
            interaction: discord.Interaction,
            usuario: discord.User | None = None,
        ) -> None:
            await handle_eco_balance(interaction, runtime, usuario=usuario)

        @self.command(
            name="quest",
            description="Muestra tus 5 misiones diarias y reclama las completadas.",
        )
        async def quest(interaction: discord.Interaction) -> None:
            await handle_eco_quest(interaction, runtime, get_user_tier=get_user_tier)

        @self.command(
            name="setup",
            description="Configura la economía local y tarjetas de nivel (Gestionar servidor).",
        )
        @app_commands.checks.has_permissions(manage_guild=True)
        @app_commands.describe(
            estado="Activa o desactiva la economía local del servidor",
            moneda="Nombre de la moneda local (máx. 32 caracteres)",
            simbolo="Símbolo o emoji de la moneda local",
            efectivo_inicial="Efectivo inicial para miembros nuevos",
            tarjeta_nivel="Activa o desactiva las tarjetas PNG de subida de nivel",
            canal_nivel="Canal donde enviar avisos de subida de nivel",
        )
        async def setup(
            interaction: discord.Interaction,
            estado: Literal["activar", "desactivar"] | None = None,
            moneda: str | None = None,
            simbolo: str | None = None,
            efectivo_inicial: app_commands.Range[int, 0, 1_000_000] | None = None,
            tarjeta_nivel: Literal["on", "off"] | None = None,
            canal_nivel: discord.TextChannel | None = None,
        ) -> None:
            await handle_eco_setup(
                interaction,
                runtime,
                estado=estado,
                moneda=moneda,
                simbolo=simbolo,
                efectivo_inicial=efectivo_inicial,
                tarjeta_nivel=tarjeta_nivel,
                canal_nivel=canal_nivel,
            )

        @self.command(
            name="work",
            description="Trabaja en la economía local del servidor para ganar efectivo.",
        )
        async def work(interaction: discord.Interaction) -> None:
            await handle_eco_work(interaction, runtime)

        @self.command(
            name="adventure",
            description="Sal de aventura en la economía local para obtener recompensas.",
        )
        async def adventure(interaction: discord.Interaction) -> None:
            await handle_eco_adventure(interaction, runtime)

        @self.command(
            name="crime",
            description="Intenta un golpe arriesgado en la economía local (alto riesgo).",
        )
        async def crime(interaction: discord.Interaction) -> None:
            await handle_eco_crime(interaction, runtime)

        @self.command(
            name="rob",
            description="Intenta robar efectivo fuera del banco a otro miembro del servidor.",
        )
        @app_commands.describe(usuario="Miembro objetivo del robo")
        async def rob(interaction: discord.Interaction, usuario: discord.User) -> None:
            await handle_eco_rob(interaction, runtime, usuario)

        @self.command(
            name="deposit",
            description="Deposita efectivo local en el banco (acepta cantidad o all/todo).",
        )
        @app_commands.describe(cantidad="Cantidad a depositar o all/todo")
        async def deposit(interaction: discord.Interaction, cantidad: str) -> None:
            await handle_eco_deposit(interaction, runtime, cantidad)

        @self.command(
            name="withdraw",
            description="Retira efectivo del banco local (acepta cantidad o all/todo).",
        )
        @app_commands.describe(cantidad="Cantidad a retirar o all/todo")
        async def withdraw(interaction: discord.Interaction, cantidad: str) -> None:
            await handle_eco_withdraw(interaction, runtime, cantidad)

        @self.command(
            name="income",
            description="Cobra los salarios o paga impuestos de tus roles en este servidor.",
        )
        async def income(interaction: discord.Interaction) -> None:
            await handle_eco_income(interaction, runtime)

        @self.command(
            name="admin",
            description="Administra pagos, salarios por rol, lore [MAX], boost XP local y saldos.",
        )
        @app_commands.checks.has_permissions(manage_guild=True)
        @app_commands.describe(
            accion="Acción administrativa a ejecutar",
            usuario="Miembro para dar/quitar/fijar saldo local",
            cantidad="Monto (en roles: positivo=salario, negativo=impuesto)",
            cuenta="Cuenta afectada al ajustar saldo (efectivo o banco)",
            rol="Rol para agregar o quitar salario/impuesto",
            actividad="Actividad local cuyos pagos/multas deseas configurar",
            minimo="Pago mínimo para la actividad",
            maximo="Pago máximo para la actividad",
            multa_pct="Porcentaje de multa al fallar crime o rob (0-100)",
            cooldown_seg="Enfriamiento en segundos (actividad o rol de ingreso)",
            textos="Frases personalizadas separadas por | para work/crime (o quitar)",
            canal_boost="Canal con multiplicador de XP local (solo server_xp)",
            multiplicador="Multiplicador de XP local en canales boost (1.0 a 3.0)",
            mult_finde="Multiplicador de XP local en fin de semana (1.0 a 3.0)",
            limpiar_canales_boost="Vaciar la lista de canales con boost de XP local",
        )
        async def admin(
            interaction: discord.Interaction,
            accion: Literal[
                "config_pagos",
                "agregar_rol",
                "quitar_rol",
                "listar_roles",
                "dar",
                "quitar",
                "fijar",
                "textos_work",
                "textos_crime",
                "boost_xp",
            ],
            usuario: discord.User | None = None,
            cantidad: int | None = None,
            cuenta: Literal["efectivo", "banco"] = "efectivo",
            rol: discord.Role | None = None,
            actividad: Literal["work", "adventure", "crime", "rob"] | None = None,
            minimo: app_commands.Range[int, 0, 1_000_000] | None = None,
            maximo: app_commands.Range[int, 0, 1_000_000] | None = None,
            multa_pct: app_commands.Range[int, 0, 100] | None = None,
            cooldown_seg: app_commands.Range[int, 5, 86400] | None = None,
            textos: str | None = None,
            canal_boost: discord.TextChannel | None = None,
            multiplicador: app_commands.Range[float, 1.0, 3.0] | None = None,
            mult_finde: app_commands.Range[float, 1.0, 3.0] | None = None,
            limpiar_canales_boost: bool = False,
        ) -> None:
            await handle_eco_admin(
                interaction,
                runtime,
                accion=accion,
                usuario=usuario,
                cantidad=cantidad,
                cuenta=cuenta,
                rol=rol,
                actividad=actividad,
                minimo=minimo,
                maximo=maximo,
                multa_pct=multa_pct,
                cooldown_seg=cooldown_seg,
                textos=textos,
                canal_boost=canal_boost,
                multiplicador=multiplicador,
                mult_finde=mult_finde,
                limpiar_canales_boost=limpiar_canales_boost,
                get_user_tier=get_user_tier,
            )


class ShopGroup(app_commands.Group):
    """Grupo `/shop` para tienda global, tienda local, compras e inventario."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_rpg_not_banned(self.runtime, interaction)

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        get_user_tier: TierGetter | None = None,
        assets_dir: Path | None = None,
    ) -> None:
        super().__init__(
            name="shop",
            description="Tienda global de mascotas/cosméticos, tienda local e inventario.",
        )
        self.runtime = runtime
        self.get_user_tier = get_user_tier
        self.assets_dir = assets_dir

        @self.command(
            name="global",
            description="Explora y compra huevos, cajas misteriosas, cuidado, fondos e insignias.",
        )
        @app_commands.describe(categoria="Filtra la tienda global por categoría")
        async def shop_global(
            interaction: discord.Interaction,
            categoria: Literal[
                "todos",
                "huevos",
                "cajas",
                "incubadora",
                "cuidado",
                "fondos",
                "insignias",
            ] = "todos",
        ) -> None:
            await handle_shop_global(
                interaction,
                runtime,
                categoria=categoria,
                assets_dir=assets_dir,
                get_user_tier=get_user_tier,
            )

        @self.command(
            name="server",
            description="Explora y compra artículos y roles en la tienda de este servidor.",
        )
        async def shop_server(interaction: discord.Interaction) -> None:
            await handle_shop_server(interaction, runtime)

        @self.command(
            name="buy",
            description="Compra directamente un artículo (o abre la tienda interactiva si lo dejas vacío).",
        )
        @app_commands.describe(
            item="Nombre o ID del artículo (opcional; vacío abre la tienda)",
            cantidad="Cantidad de unidades a comprar (1-99)",
            tienda="Tienda objetivo (auto, global o servidor)",
        )
        async def buy(
            interaction: discord.Interaction,
            item: str | None = None,
            cantidad: app_commands.Range[int, 1, 99] = 1,
            tienda: Literal["auto", "global", "servidor"] = "auto",
        ) -> None:
            await handle_shop_buy(
                interaction,
                runtime,
                item,
                cantidad=cantidad,
                tienda=tienda,
                assets_dir=assets_dir,
                get_user_tier=get_user_tier,
            )

        @buy.autocomplete("item")
        async def _buy_item_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            q = str(current or "").strip().lower()
            choices: list[app_commands.Choice[str]] = []
            for it in GLOBAL_SHOP_ITEMS.values():
                if not q or q in it.item_id.lower() or q in it.name.lower():
                    label = f"[Global] {it.name} ({_price_label_global(it)})"[:100]
                    choices.append(app_commands.Choice(name=label, value=it.item_id))
                    if len(choices) >= 18:
                        break
            guild = getattr(interaction, "guild", None)
            if guild is not None:
                settings = runtime.get_guild_settings(guild.id)
                if int(settings["enabled"]):
                    sym = _plain_sym(settings["currency_symbol"])
                    for sit in runtime.list_guild_shop_items(guild.id):
                        sname = str(sit["name"])
                        sid = str(sit["item_id"])
                        if not q or q in sname.lower() or q in sid:
                            label = f"[Servidor] {sname} ({sym} {_fmt_num(sit['price'])})"[:100]
                            choices.append(app_commands.Choice(name=label, value=f"server:{sid}"))
                            if len(choices) >= 25:
                                break
            return choices[:25]

        @self.command(
            name="use",
            description="Usa un consumible, equipa un cosmético o canjea un artículo local.",
        )
        @app_commands.describe(
            item="ID o nombre del artículo en tu inventario",
            mascota="ID opcional de mascota objetivo para objetos de cuidado",
        )
        async def use(
            interaction: discord.Interaction,
            item: str,
            mascota: int | None = None,
        ) -> None:
            await handle_shop_use(
                interaction,
                runtime,
                item,
                mascota=mascota,
                get_user_tier=get_user_tier,
            )

        @use.autocomplete("item")
        async def _use_item_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            q = str(current or "").strip().lower()
            uid = interaction.user.id
            choices: list[app_commands.Choice[str]] = []
            for entry in runtime.get_global_inventory(uid):
                if not (entry["usable"] or entry["equipable"]):
                    continue
                iid = str(entry["item_id"])
                name = str(entry["name"])
                if not q or q in iid.lower() or q in name.lower():
                    choices.append(
                        app_commands.Choice(
                            name=f"[Global] {name} (x{entry['qty']})"[:100],
                            value=iid,
                        )
                    )
                    if len(choices) >= 18:
                        break
            guild = getattr(interaction, "guild", None)
            if guild is not None:
                for entry in runtime.get_guild_inventory(guild.id, uid):
                    if not int(entry["usable"]):
                        continue
                    sid = str(entry["item_id"])
                    name = str(entry["name"])
                    if not q or q in sid or q in name.lower():
                        choices.append(
                            app_commands.Choice(
                                name=f"[Servidor] {name} (x{entry['qty']})"[:100],
                                value=f"server:{sid}",
                            )
                        )
                        if len(choices) >= 25:
                            break
            return choices[:25]

        @self.command(
            name="inv",
            description="Abre tu inventario global y del servidor con acciones rápidas.",
        )
        @app_commands.describe(vista="Pestaña inicial del inventario (global o servidor)")
        async def inv(
            interaction: discord.Interaction,
            vista: Literal["global", "servidor"] = "global",
        ) -> None:
            await handle_shop_inv(
                interaction,
                runtime,
                vista=vista,
                get_user_tier=get_user_tier,
            )

        @self.command(
            name="admin",
            description="Crea, elimina o lista artículos de la tienda del servidor.",
        )
        @app_commands.checks.has_permissions(manage_guild=True)
        @app_commands.describe(
            accion="Acción a realizar (crear, eliminar o listar)",
            nombre="Nombre del artículo a crear",
            precio="Precio en moneda local",
            rol="Rol de Discord opcional otorgado al canjear",
            stock="Stock máximo opcional (vacío = ilimitado)",
            descripcion="Descripción corta del artículo",
            consumible="Indica si se puede usar/canjear desde /shop use",
            item_id="ID del artículo a eliminar",
        )
        async def admin(
            interaction: discord.Interaction,
            accion: Literal["crear", "eliminar", "listar"],
            nombre: str | None = None,
            precio: app_commands.Range[int, 0, 100_000_000] | None = None,
            rol: discord.Role | None = None,
            stock: app_commands.Range[int, 0, 1_000_000] | None = None,
            descripcion: str | None = None,
            consumible: bool | None = None,
            item_id: int | None = None,
        ) -> None:
            await handle_shop_admin(
                interaction,
                runtime,
                accion=accion,
                nombre=nombre,
                precio=precio,
                rol=rol,
                stock=stock,
                descripcion=descripcion,
                consumible=consumible,
                item_id=item_id,
                get_user_tier=get_user_tier,
            )


class XpGroup(app_commands.Group):
    """Grupo `/xp` para tarjeta de rango PNG, estilo visual, rankings y roles por nivel."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_rpg_not_banned(self.runtime, interaction)

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        get_user_tier: TierGetter | None = None,
        assets_dir: Path | None = None,
    ) -> None:
        super().__init__(
            name="xp",
            description="Tarjeta de perfil XP, personalización visual, rankings y roles por nivel.",
        )
        self.runtime = runtime
        self.get_user_tier = get_user_tier
        self.assets_dir = assets_dir

        @self.command(
            name="perfil",
            description="Genera tu tarjeta dinámica de XP, rango, saldo y mascota activa.",
        )
        @app_commands.describe(usuario="Usuario cuya tarjeta XP deseas ver")
        async def perfil(
            interaction: discord.Interaction,
            usuario: discord.User | None = None,
        ) -> None:
            await handle_xp_perfil(interaction, runtime, usuario=usuario, assets_dir=assets_dir)

        @self.command(
            name="estilo",
            description="Personaliza color, modo oscuro, hasta 4 insignias y fondo propio de tu tarjeta XP.",
        )
        @app_commands.describe(
            acento="Color HEX #RRGGBB o 'quitar' ([BASIC]+ o vista previa gratis)",
            modo_oscuro="Activa o desactiva el modo oscuro editorial #0B0B0C ([BASIC]+)",
            insignias="IDs de insignias separadas por coma (hasta 1/2/4 según rango) o 'quitar'",
            fondo="Imagen propia PNG/JPG/WEBP <= 5 MB ([PREMIUM]+ o vista previa gratis)",
            quitar_fondo="Restaurar el fondo de tema equipado quitando tu foto personalizada",
            vista_previa="Previsualiza en privado cómo quedaría tu tarjeta sin guardar cambios",
        )
        async def estilo(
            interaction: discord.Interaction,
            acento: str | None = None,
            modo_oscuro: Literal["activar", "desactivar"] | None = None,
            insignias: str | None = None,
            fondo: discord.Attachment | None = None,
            quitar_fondo: bool = False,
            vista_previa: bool = False,
        ) -> None:
            await handle_xp_estilo(
                interaction,
                runtime,
                acento=acento,
                modo_oscuro=modo_oscuro,
                insignias=insignias,
                fondo=fondo,
                quitar_fondo=quitar_fondo,
                vista_previa=vista_previa,
                get_user_tier=get_user_tier,
                assets_dir=assets_dir,
            )

        @estilo.autocomplete("insignias")
        async def _estilo_insignias_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            uid = int(interaction.user.id)
            raw = str(current or "")
            if "," in raw:
                prefix_part, tail = raw.rsplit(",", 1)
                prefix_badges = [p.strip() for p in prefix_part.split(",") if p.strip()]
                q = tail.strip().lower()
            else:
                prefix_badges = []
                q = raw.strip().lower()

            owned_ids = {
                str(e["item_id"])
                for e in runtime.get_global_inventory(uid)
                if str(e["item_id"]) in BADGE_CATALOG and int(e.get("qty", 0)) > 0
            }
            choices: list[app_commands.Choice[str]] = []
            if not prefix_badges and (not q or q in "quitar"):
                choices.append(app_commands.Choice(name="Quitar todas las insignias", value="quitar"))

            ordered_ids = [
                *[bid for bid in BADGE_CATALOG if bid in owned_ids],
                *[bid for bid in BADGE_CATALOG if bid not in owned_ids],
            ]
            for bid in ordered_ids:
                if bid in prefix_badges or len(prefix_badges) >= 4:
                    continue
                bname = str(BADGE_CATALOG[bid]["name"])
                if q and q not in bid.lower() and q not in bname.lower():
                    continue
                val = ", ".join([*prefix_badges, bid])
                tag = "Desbloqueada" if bid in owned_ids else "Vista previa"
                lbl = f"{bname} ({bid} · {tag})"
                if prefix_badges:
                    lbl = f"{', '.join(prefix_badges)}, {bid} — {bname} ({tag})"
                choices.append(app_commands.Choice(name=lbl[:100], value=val[:100]))
                if len(choices) >= 25:
                    break
            return choices[:25]

        @self.command(
            name="top",
            description="Consulta el ranking global de chat o el ranking del servidor.",
        )
        @app_commands.describe(ambito="Ámbito del ranking (global o servidor)")
        async def top(
            interaction: discord.Interaction,
            ambito: Literal["global", "servidor"] = "global",
        ) -> None:
            await handle_xp_top(interaction, runtime, ambito=ambito)

        @self.command(
            name="roles",
            description="Consulta o configura roles automáticos por nivel del servidor.",
        )
        @app_commands.describe(
            accion="Ver roles (todos) o agregar/quitar/tarjeta (Gestionar servidor)",
            nivel="Nivel de servidor requerido (1-500)",
            rol="Rol automático a otorgar al alcanzar el nivel",
            tarjeta_nivel="Activa o desactiva la tarjeta PNG de subida de nivel",
            canal="Canal opcional para las notificaciones de subida de nivel",
        )
        async def roles(
            interaction: discord.Interaction,
            accion: Literal["ver", "agregar", "quitar", "tarjeta"] = "ver",
            nivel: app_commands.Range[int, 1, 500] | None = None,
            rol: discord.Role | None = None,
            tarjeta_nivel: Literal["on", "off"] | None = None,
            canal: discord.TextChannel | None = None,
        ) -> None:
            await handle_xp_roles(
                interaction,
                runtime,
                accion=accion,
                nivel=nivel,
                rol=rol,
                tarjeta_nivel=tarjeta_nivel,
                canal=canal,
                get_user_tier=get_user_tier,
            )

        @self.command(
            name="config",
            description="Activa o desactiva XP global, XP de servidor y tarjetas de nivel (solo admins).",
        )
        @app_commands.describe(
            xp_global="Activa o desactiva la ganancia de XP global en este servidor",
            xp_servidor="Activa o desactiva el XP y niveles de este servidor",
            tarjeta_nivel="Activa o desactiva la tarjeta PNG al subir de nivel",
            canal_nivel="Canal opcional para enviar las tarjetas de subida de nivel",
        )
        async def config(
            interaction: discord.Interaction,
            xp_global: Literal["activar", "desactivar"] | None = None,
            xp_servidor: Literal["activar", "desactivar"] | None = None,
            tarjeta_nivel: Literal["activar", "desactivar"] | None = None,
            canal_nivel: discord.TextChannel | None = None,
        ) -> None:
            await handle_xp_config(
                interaction,
                runtime,
                xp_global=xp_global,
                xp_servidor=xp_servidor,
                tarjeta_nivel=tarjeta_nivel,
                canal_nivel=canal_nivel,
            )


def register_eco_shop_commands(
    tree: app_commands.CommandTree,
    runtime: RpgRuntime,
    *,
    get_user_tier: TierGetter | None = None,
    assets_dir: Path | None = None,
) -> tuple[EcoGroup, ShopGroup, XpGroup]:
    """Registra los grupos globales `/eco`, `/shop` y `/xp` en `tree`."""
    eco_group = EcoGroup(runtime, get_user_tier=get_user_tier)
    shop_group = ShopGroup(runtime, get_user_tier=get_user_tier, assets_dir=assets_dir)
    xp_group = XpGroup(runtime, get_user_tier=get_user_tier, assets_dir=assets_dir)

    tree.add_command(eco_group, override=True)
    tree.add_command(shop_group, override=True)
    tree.add_command(xp_group, override=True)
    return eco_group, shop_group, xp_group


__all__ = [
    "EcoGroup",
    "GlobalShopView",
    "GlobalTopView",
    "InventoryView",
    "NO_MENTIONS",
    "QuestView",
    "ServerShopView",
    "ServerTopView",
    "ShopGroup",
    "XpGroup",
    "handle_eco_admin",
    "handle_eco_adventure",
    "handle_eco_balance",
    "handle_eco_crime",
    "handle_eco_daily",
    "handle_eco_deposit",
    "handle_eco_income",
    "handle_eco_quest",
    "handle_eco_rob",
    "handle_eco_setup",
    "handle_eco_withdraw",
    "handle_eco_work",
    "handle_shop_admin",
    "handle_shop_buy",
    "handle_shop_global",
    "handle_shop_inv",
    "handle_shop_server",
    "handle_shop_use",
    "handle_xp_config",
    "handle_xp_estilo",
    "handle_xp_perfil",
    "handle_xp_roles",
    "handle_xp_top",
    "register_eco_shop_commands",
]
