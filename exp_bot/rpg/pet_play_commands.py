"""Comandos slash `/pet` y `/play` y paneles interactivos RPG/Minijuegos de Null v2.4.2."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import logging
import math
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

import discord
from discord import app_commands
from PIL import Image, ImageOps

from .. import mimic
from ..present import ACCENT, card
from .cards import (
    BattlePetData,
    FishTileData,
    MineralTileData,
    PetCardData,
    PetDexTileData,
    render_battle_card,
    render_fish_showcase_grid,
    render_mineral_showcase_grid,
    render_pet_card,
    render_pet_dex_grid,
)
from .catalog import (
    EGG_CATALOG,
    EXPLORE_ZONES,
    EXPLORE_ZONES_ORDER,
    FISH_ZONES,
    FISH_ZONES_ORDER,
    GLOBAL_SHOP_ITEMS,
    MINE_ZONES,
    MINE_ZONES_ORDER,
    PET_SPECIES,
    PET_SPECIES_ORDER,
    RARITY_LABELS_ES,
    compute_elo_delta,
    get_tier_perks,
    level_from_xp,
    normalize_rpg_tier,
    pet_level_from_xp,
    pet_xp_for_level,
    pet_xp_to_next_level,
    roll_dice_notation,
    simulate_pet_battle,
    species_by_rarity,
    tier_meets_minimum,
)
from .emojis import rpg_emoji
from .runtime import (
    FISH_CAST_COOLDOWN_SECONDS,
    MINE_DIG_COOLDOWN_SECONDS,
    PET_EXPLORE_COOLDOWN_SECONDS,
    PVP_RANKED_COOLDOWN_SECONDS,
    ActiveGameLockError,
    CooldownActiveError,
    GuildEconomyDisabledError,
    InsufficientFundsError,
    LimitReachedError,
    NotFoundError,
    RpgError,
    RpgRuntime,
    utc_date_str,
)

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
FISH_CAST_COST_CREDITS = 15
_MAX_CUSTOM_IMAGE_BYTES = 5 * 1024 * 1024
_ALLOWED_UPLOAD_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
_ALLOWED_UPLOAD_EXTS = (".png", ".jpg", ".jpeg", ".webp")

_EVERYONE_RE = re.compile(r"@(everyone|here)", re.IGNORECASE)
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")

STAT_LABELS: dict[str, str] = {
    "atk": "Ataque (ATK)",
    "def": "Defensa (DEF)",
    "hunt": "Caza (CAZA)",
    "res": "Resistencia (RES)",
}

VARIANT_LABELS_ES: dict[str, str] = {
    "normal": "Normal",
    "monocroma": "Monocroma",
    "invertida": "Invertida",
    "shiny": "Shiny ✨",
}

STAT_CHOICES: list[app_commands.Choice[str]] = [
    app_commands.Choice(name="Ataque (ATK)", value="atk"),
    app_commands.Choice(name="Defensa (DEF)", value="def"),
    app_commands.Choice(name="Caza (CAZA)", value="hunt"),
    app_commands.Choice(name="Resistencia (RES)", value="res"),
]


def _zone_tier_tag(min_tier: str | None) -> str:
    if not min_tier:
        return ""
    return f" [{str(min_tier).upper()}+]"


EXPLORE_ZONE_CHOICES: list[app_commands.Choice[str]] = [
    app_commands.Choice(
        name=f"{EXPLORE_ZONES[zid].name} (Nv.{EXPLORE_ZONES[zid].min_level}){_zone_tier_tag(EXPLORE_ZONES[zid].min_tier)}"[:100],
        value=zid,
    )
    for zid in EXPLORE_ZONES_ORDER
]

FISH_ZONE_CHOICES: list[app_commands.Choice[str]] = [
    app_commands.Choice(
        name=(
            f"{FISH_ZONES[zid].name} "
            f"(Nv.{FISH_ZONES[zid].min_level} · {FISH_ZONES[zid].cost_credits} CR)"
            f"{_zone_tier_tag(FISH_ZONES[zid].min_tier)}"
        )[:100],
        value=zid,
    )
    for zid in FISH_ZONES_ORDER
]

MINE_ZONE_CHOICES: list[app_commands.Choice[str]] = [
    app_commands.Choice(
        name=(
            f"{MINE_ZONES[zid].name} "
            f"(Nv.{MINE_ZONES[zid].min_level} · {MINE_ZONES[zid].cost_credits} CR)"
            f"{_zone_tier_tag(MINE_ZONES[zid].min_tier)}"
        )[:100],
        value=zid,
    )
    for zid in MINE_ZONES_ORDER
]

# ---------------------------------------------------------------------------
# Slots & Roulette Pure Math Constants
# ---------------------------------------------------------------------------

SLOTS_SYMBOLS: tuple[tuple[str, int, int], ...] = (
    ("slot_cherry", 26, 3),
    ("slot_coin", 22, 4),
    ("slot_bell", 17, 6),
    ("slot_star", 13, 9),
    ("slot_diamond", 10, 14),
    ("slot_seven", 7, 22),
    ("slot_null", 5, 35),
)
SLOTS_PAIR_MULTIPLIER = 1.8

ROULETTE_RED_NUMBERS: frozenset[int] = frozenset(
    {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
)
ROULETTE_WAIT_SECONDS: float = 30.0
ROULETTE_MAX_PLAYERS: int = 20
BATTLE_STEP_DELAY_SECONDS: float = 5.0
_MAX_PROGRESSIVE_BATTLE_ROUNDS: int = 6
_BATTLE_ATTACK_VERBS: tuple[str, ...] = (
    "atacó a",
    "golpeó a",
    "embistió a",
    "impactó contra",
    "asestó un golpe a",
)
_NULL_BOT_AVATAR_PATH = Path(__file__).resolve().parents[2] / "assets" / "logos" / "null_avatar.png"

_CARD_RANKS: tuple[str, ...] = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
_CARD_SUITS: tuple[str, ...] = ("♠", "♥", "♦", "♣")


# ---------------------------------------------------------------------------
# General Helpers
# ---------------------------------------------------------------------------


def _sanitize_text(text: str) -> str:
    out = _EVERYONE_RE.sub(lambda m: f"@\u200b{m.group(1)}", str(text or ""))
    out = _ROLE_MENTION_RE.sub(lambda m: f"<@\u200b&{m.group(1)}>", out)
    return out


def _display_name(user: Any) -> str:
    raw = (
        getattr(user, "display_name", None)
        or getattr(user, "global_name", None)
        or getattr(user, "name", None)
        or "Usuario"
    )
    return _sanitize_text(str(raw))[:48]


def _username(user: Any) -> str:
    raw = getattr(user, "name", None) or _display_name(user)
    return _sanitize_text(str(raw))[:48]


def _resolve_tier(
    get_user_tier: Callable[..., Any] | None,
    user_id: int,
    guild_id: int | None = None,
) -> str:
    if get_user_tier is None:
        return "free"
    try:
        try:
            res = get_user_tier(int(user_id), guild_id)
        except TypeError:
            res = get_user_tier(int(user_id))
        if inspect.isawaitable(res):
            return "free"
        return normalize_rpg_tier(str(res or "free"))
    except Exception:
        return "free"


async def _resolve_tier_async(
    get_user_tier: Callable[..., Any] | None,
    user_id: int,
    guild_id: int | None = None,
) -> str:
    if not callable(get_user_tier):
        return "free"
    try:
        try:
            res = get_user_tier(int(user_id), guild_id)
        except TypeError:
            res = get_user_tier(int(user_id))
        if inspect.isawaitable(res):
            res = await res
        return normalize_rpg_tier(str(res or "free"))
    except Exception:
        return "free"


def _resolve_data_dir(interaction: discord.Interaction, runtime: RpgRuntime) -> Path:
    cfg = getattr(getattr(getattr(interaction, "client", None), "service", None), "config", None)
    raw_dir = getattr(cfg, "data_dir", None)
    if raw_dir is not None:
        return Path(raw_dir)
    db_path = str(getattr(runtime.storage, "path", "") or "")
    if db_path and db_path != ":memory:":
        return Path(db_path).resolve().parent
    return Path("data")


def _normalize_pet_avatar_bytes(
    raw_bytes: bytes,
    *,
    max_dim: tuple[int, int] = (512, 512),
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


async def _validate_and_moderate_pet_upload(
    interaction: discord.Interaction,
    attachment: discord.Attachment,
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
            "Formato no compatible. Sube una imagen estática **PNG**, **JPG** o **WEBP**.",
        )
    if ctype == "image/gif" or fname.endswith(".gif"):
        return (
            None,
            "No se admiten GIFs animados para avatares de mascota. Sube un **PNG**, **JPG** o **WEBP** estático.",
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
        normalized_png = await asyncio.to_thread(_normalize_pet_avatar_bytes, raw_bytes)
    except ValueError as exc:
        if str(exc) == "animated_not_allowed":
            return (
                None,
                "Las imágenes animadas no están permitidas aquí. Sube una imagen estática **PNG**, **JPG** o **WEBP**.",
            )
        return (
            None,
            "Imagen no válida. Sube una imagen estática **PNG**, **JPG** o **WEBP** (mín. 16×16 px, máx. 5 MB).",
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


def _format_remaining(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec}s"
    mins, rem_s = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h {mins}m"
    return f"{mins}m {rem_s:02d}s"


def _ready_tag(remaining_seconds: int | float) -> str:
    ready_ts = int(time.time()) + max(1, int(math.ceil(float(remaining_seconds))))
    return f"<t:{ready_ts}:R>"


DICE_PRESETS: tuple[tuple[str, str], ...] = (
    ("1d6", "1 dado clásico (1 al 6)"),
    ("2d6", "2 dados de 6 caras (suma)"),
    ("1d20", "Dado RPG de 20 caras (1 al 20)"),
    ("1d100", "Porcentaje (1 al 100)"),
    ("4d6+6", "4 dados de 6 caras + 6 extra"),
    ("3d8", "3 dados de 8 caras"),
    ("2d10-1", "2 dados de 10 caras − 1"),
)

_SIMPLE_DIE_RE = re.compile(r"^(\d*)d(\d+)$")


def _normalize_dice_input(raw: str | None) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return "1d6"
    if cleaned.isdigit():
        return f"1d{cleaned}"
    return cleaned


def _build_dice_embed(expr: str) -> tuple[discord.Embed, str]:
    normalized = _normalize_dice_input(expr)
    res = roll_dice_notation(normalized)
    lines: list[str] = []

    simple = _SIMPLE_DIE_RE.match(res.expression)
    if simple and res.modifier == 0:
        count = int(simple.group(1) or "1")
        sides = int(simple.group(2))
        if count == 1:
            lines.append(f"**Tirada:** 1 dado de `{sides}` caras")
            extra = ""
            if sides == 20 and res.total == 20:
                extra = " · ¡Crítico natural!"
            elif sides == 20 and res.total == 1:
                extra = " · Pifia natural"
            lines.append(f"**Resultado:** **{res.total}**{extra}")
        else:
            lines.append(f"**Tirada:** {count} dados de `{sides}` caras")
            lines.append(f"**Dados:** `{res.breakdown}`")
            lines.append(f"**Total:** **{res.total}**")
    else:
        lines.append(f"**Tirada:** `{res.expression}`")
        lines.append(f"**Desglose:** `{res.breakdown}`")
        if res.modifier:
            sign = "+" if res.modifier > 0 else ""
            lines.append(f"**Modificador:** `{sign}{res.modifier}`")
        lines.append(f"**Total:** **{res.total}**")

    embed = card(f"Dados · {res.expression}", "\n".join(lines), color=ACCENT)
    return embed, res.expression


class DiceView(discord.ui.View):
    """Botones rápidos para volver a lanzar o elegir dados comunes sin memorizar notación."""

    def __init__(self, owner_id: int, expression: str, *, timeout: float = 180.0) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.expression = expression

    async def _roll_and_edit(self, interaction: discord.Interaction, expr: str) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        embed, normalized = _build_dice_embed(expr)
        self.expression = normalized
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Volver a lanzar", style=discord.ButtonStyle.primary)
    async def reroll_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._roll_and_edit(interaction, self.expression)

    @discord.ui.button(label="d6", style=discord.ButtonStyle.secondary)
    async def d6_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._roll_and_edit(interaction, "1d6")

    @discord.ui.button(label="2d6", style=discord.ButtonStyle.secondary)
    async def two_d6_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._roll_and_edit(interaction, "2d6")

    @discord.ui.button(label="d20", style=discord.ButtonStyle.secondary)
    async def d20_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._roll_and_edit(interaction, "1d20")

    @discord.ui.button(label="1-100", style=discord.ButtonStyle.secondary)
    async def d100_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._roll_and_edit(interaction, "1d100")


def _format_weight(weight_g: int) -> str:
    g = max(0, int(weight_g))
    if g >= 1000:
        return f"{g / 1000.0:.2f} kg"
    return f"{g} g"


def _pet_level_progress(pet: dict[str, Any]) -> tuple[int, int, int]:
    xp_total = max(0, int(pet.get("xp", 0)))
    lvl = max(1, int(pet.get("level", pet_level_from_xp(xp_total))))
    base_xp = pet_xp_for_level(lvl)
    next_xp = pet_xp_to_next_level(lvl)
    return lvl, max(0, xp_total - base_xp), next_xp


def _rarity_es(rarity: str) -> str:
    return RARITY_LABELS_ES.get(str(rarity or "common").lower(), str(rarity).title())


def _rarity_icon(rarity: str) -> str:
    key = f"rarity_{str(rarity or 'common').lower()}"
    if key in ("rarity_common", "rarity_rare", "rarity_epic", "rarity_mythic"):
        return rpg_emoji(key)
    return rpg_emoji("rarity_common")


def _rarity_tag(rarity: str) -> str:
    return f"{_rarity_icon(rarity)} {_rarity_es(rarity)}"


def _stat_icon(stat: str) -> str:
    norm = str(stat or "").lower()
    if norm == "caza":
        norm = "hunt"
    return rpg_emoji(f"stat_{norm}") if norm in ("atk", "def", "hunt", "res") else ""


def _format_pet_stats_line(pet: dict[str, Any]) -> str:
    return (
        f"{rpg_emoji('stat_atk')} ATK `{pet['stat_atk']}` · "
        f"{rpg_emoji('stat_def')} DEF `{pet['stat_def']}` · "
        f"{rpg_emoji('stat_hunt')} CAZA `{pet['stat_hunt']}` · "
        f"{rpg_emoji('stat_res')} RES `{pet['stat_res']}`"
    )


def _format_pet_care_line(pet: dict[str, Any]) -> str:
    return (
        f"{rpg_emoji('stat_affection')} `{pet['affection']}%` · "
        f"{rpg_emoji('stat_hunger')} `{pet['hunger']}%` · "
        f"{rpg_emoji('stat_hygiene')} `{pet['hygiene']}%`"
    )


def _format_amount(amount: int, result: dict[str, Any]) -> str:
    val = int(amount)
    if result.get("scope") == "local":
        sym = str(result.get("currency_symbol") or "$")
        return f"{sym}{val:,}"
    return f"{val:,} CR"


def _format_amount_rich(amount: int, result: dict[str, Any]) -> str:
    val = int(amount)
    if result.get("scope") == "local":
        sym = str(result.get("currency_symbol") or "$")
        return f"{rpg_emoji('rpg_local_coin')} `{sym}{val:,}`"
    return f"{rpg_emoji('rpg_credit')} `{val:,}`"


def _format_lock_error(exc: ActiveGameLockError) -> str:
    return f"{rpg_emoji('rpg_lock')} {exc}"


def _scope_footer(result: dict[str, Any]) -> str:
    if result.get("scope") == "local":
        return "Economía local del servidor"
    rem = result.get("remaining_daily_cap")
    if rem is not None:
        return f"Créditos globales · Tope diario restante: {int(rem):,} CR"
    return "Créditos globales"


async def _send_ephemeral(interaction: discord.Interaction, message: str) -> None:
    clean = _sanitize_text(message)
    resp = getattr(interaction, "response", None)
    if resp is not None and not resp.is_done():
        await resp.send_message(clean, ephemeral=True, allowed_mentions=NO_MENTIONS)
    else:
        await interaction.followup.send(clean, ephemeral=True, allowed_mentions=NO_MENTIONS)


async def _check_owner(
    interaction: discord.Interaction,
    owner_id: int,
    *,
    denied_text: str = "Solo quien abrió este panel puede usar estos controles.",
) -> bool:
    if int(getattr(interaction.user, "id", 0)) != int(owner_id):
        await _send_ephemeral(interaction, denied_text)
        return False
    return True


async def _defer_safely(interaction: discord.Interaction, *, ephemeral: bool = False) -> None:
    resp = getattr(interaction, "response", None)
    if resp is not None and not resp.is_done():
        await resp.defer(ephemeral=ephemeral)


# ---------------------------------------------------------------------------
# Pure Minigame Logic (Slots, Roulette, Blackjack, Fishing Atomic)
# ---------------------------------------------------------------------------


def spin_slots(bet: int, *, rng: random.Random | None = None) -> dict[str, Any]:
    """Deterministic/fair 3-reel slot machine roll across all 7 custom slot symbols."""
    r = rng or random.Random()
    keys = [s[0] for s in SLOTS_SYMBOLS]
    weights = [s[1] for s in SLOTS_SYMBOLS]
    mult_map = {s[0]: s[2] for s in SLOTS_SYMBOLS}
    reel_keys = tuple(r.choices(keys, weights=weights, k=3))
    reels = tuple(rpg_emoji(k) for k in reel_keys)

    if reel_keys[0] == reel_keys[1] == reel_keys[2]:
        mult = float(mult_map[reel_keys[0]])
        payout = int(round(bet * mult))
        outcome = f"{rpg_emoji('rpg_trophy')} ¡TRIPLE {reels[0]}! ({int(mult)}x)"
    elif reel_keys[0] == reel_keys[1] or reel_keys[1] == reel_keys[2] or reel_keys[0] == reel_keys[2]:
        mult = SLOTS_PAIR_MULTIPLIER
        payout = int(round(bet * mult))
        outcome = f"Par coincidente ({mult:g}x)"
    else:
        mult = 0.0
        payout = 0
        outcome = "Sin combinación"

    return {
        "reel_keys": reel_keys,
        "reels": reels,
        "multiplier": mult,
        "payout": payout,
        "outcome": outcome,
    }


def parse_roulette_choice(raw: str) -> tuple[str, Any, str] | None:
    """Parses roulette bet choice -> `(kind, target, display_label)` or `None`."""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return None
    if cleaned in ("rojo", "red", "r"):
        return ("color", "red", "Rojo (1:1)")
    if cleaned in ("negro", "black", "n"):
        return ("color", "black", "Negro (1:1)")
    if cleaned in ("verde", "green", "v"):
        return ("number", 0, "Verde / 0 (35:1)")
    if cleaned in ("par", "even"):
        return ("parity", "even", "Par (1:1)")
    if cleaned in ("impar", "odd"):
        return ("parity", "odd", "Impar (1:1)")
    if cleaned in ("1-18", "bajo", "low"):
        return ("half", "low", "1-18 (1:1)")
    if cleaned in ("19-36", "alto", "high"):
        return ("half", "high", "19-36 (1:1)")
    if cleaned.isdigit():
        num = int(cleaned)
        if 0 <= num <= 36:
            return ("number", num, f"Número {num} (35:1)")
    return None


def roulette_color(number: int) -> str:
    if number == 0:
        return "green"
    return "red" if number in ROULETTE_RED_NUMBERS else "black"


def evaluate_roulette_for_number(
    landed: int,
    bet: int,
    choice_kind: str,
    choice_target: Any,
) -> dict[str, Any]:
    """Evaluates a roulette bet against a fixed European wheel outcome (0..36)."""
    num = int(landed)
    color = roulette_color(num)

    won = False
    payout_mult = 0
    if choice_kind == "number":
        won = num == int(choice_target)
        payout_mult = 36 if won else 0
    elif choice_kind == "color":
        won = color == choice_target
        payout_mult = 2 if won else 0
    elif choice_kind == "parity":
        if num != 0:
            is_even = num % 2 == 0
            won = (choice_target == "even" and is_even) or (choice_target == "odd" and not is_even)
        payout_mult = 2 if won else 0
    elif choice_kind == "half":
        if choice_target == "low":
            won = 1 <= num <= 18
        else:
            won = 19 <= num <= 36
        payout_mult = 2 if won else 0

    return {
        "number": num,
        "color": color,
        "won": won,
        "multiplier": payout_mult,
        "payout": int(bet) * payout_mult,
    }


def evaluate_roulette(
    bet: int,
    choice_kind: str,
    choice_target: Any,
    *,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Spins European roulette wheel (0..36) and evaluates payout."""
    r = rng or random.Random()
    landed = r.randint(0, 36)
    return evaluate_roulette_for_number(landed, bet, choice_kind, choice_target)


def create_blackjack_deck(*, rng: random.Random | None = None) -> list[tuple[str, str]]:
    deck = [(rank, suit) for suit in _CARD_SUITS for rank in _CARD_RANKS]
    (rng or random.Random()).shuffle(deck)
    return deck


def blackjack_hand_value(hand: list[tuple[str, str]]) -> tuple[int, bool]:
    """Returns `(best_total, is_soft)` for a Blackjack hand."""
    total = 0
    aces = 0
    for rank, _ in hand:
        if rank == "A":
            total += 11
            aces += 1
        elif rank in ("K", "Q", "J"):
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces > 0:
        total -= 10
        aces -= 1
    return total, aces > 0


def format_blackjack_hand(hand: list[tuple[str, str]], *, hide_second: bool = False) -> str:
    if hide_second and len(hand) >= 2:
        first = f"{hand[0][0]}{hand[0][1]}"
        return f"`{first}` `??`"
    return " ".join(f"`{r}{s}`" for r, s in hand)


def cast_fish_atomic(
    runtime: RpgRuntime,
    user_id: int,
    *,
    zone_id: str = "coastal_pier",
    tier: str = "free",
    cost_credits: int | None = None,
    now: int | None = None,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Atomically charges zone credit cost and executes `runtime.fish_cast`."""
    uid = int(user_id)
    ts = int(now if now is not None else time.time())
    z_key = str(zone_id or "coastal_pier").strip().lower()

    if cost_credits is None:
        try:
            return runtime.fish_cast(uid, zone_id=z_key, tier=tier, now=ts, rng=rng)
        except InsufficientFundsError as exc:
            zone = FISH_ZONES.get(z_key)
            req = zone.cost_credits if zone is not None else FISH_CAST_COST_CREDITS
            user = runtime.storage.ensure_global_user(uid, now=ts)
            raise InsufficientFundsError(
                f"Necesitas {rpg_emoji('rpg_credit')} **{req}** globales para lanzar la caña en "
                f"**{zone.name if zone else z_key}** "
                f"(tienes {rpg_emoji('rpg_credit')} {int(user['credits']):,}). Reclama `/eco daily` o vende tus peces."
            ) from exc

    cost = max(0, int(cost_credits))
    with runtime.storage.transaction() as con:
        user = runtime.storage.ensure_global_user(uid, now=ts)
        rem = runtime.storage.get_cooldown_remaining("global", uid, "fish_cast", now=ts)
        if rem > 0:
            raise CooldownActiveError(rem)
        if int(user["credits"]) < cost:
            raise InsufficientFundsError(
                f"Necesitas {rpg_emoji('rpg_credit')} **{cost}** globales para lanzar la caña "
                f"(tienes {rpg_emoji('rpg_credit')} {int(user['credits']):,}). Reclama `/eco daily` o vende tus peces."
            )
        if cost > 0:
            con.execute(
                "UPDATE global_users SET credits = credits - ?, updated_at = ? WHERE user_id = ?",
                (cost, ts, uid),
            )
        catch = runtime.fish_cast(uid, now=ts, rng=rng)
        row = con.execute("SELECT credits FROM global_users WHERE user_id = ?", (uid,)).fetchone()
        credits_after = int(row["credits"]) if row else 0

    return {
        **catch,
        "cost_credits": cost,
        "credits_after": credits_after,
    }


# ---------------------------------------------------------------------------
# Pet Card, PetDex & Ranked Matchmaking Builders
# ---------------------------------------------------------------------------


def _ensure_active_pet(runtime: RpgRuntime, user_id: int, *, now: int | None = None) -> dict[str, Any] | None:
    pet = runtime.get_active_pet(user_id, now=now)
    if pet is not None:
        return pet
    pets = runtime.list_pets(user_id, now=now)
    if not pets:
        return None
    runtime.set_active_pet(user_id, int(pets[0]["pet_id"]))
    return runtime.get_active_pet(user_id, now=now)


def _pet_status_line(runtime: RpgRuntime, user_id: int, pet: dict[str, Any], *, now: int | None = None) -> str:
    ts = int(now if now is not None else time.time())
    pid = int(pet["pet_id"])
    active_exps = runtime.list_active_explorations(user_id)
    my_exp = next((e for e in active_exps if int(e["pet_id"]) == pid), None)
    if my_exp is not None:
        zone = EXPLORE_ZONES.get(str(my_exp["zone_id"]))
        zname = zone.name if zone else str(my_exp["zone_id"])
        rem = int(my_exp["ends_at"]) - ts
        if rem <= 0:
            return f"Exploración en {zname} lista para recoger"
        return f"Explorando {zname} · {_format_remaining(rem)} restantes"
    pts = int(pet.get("stat_points", 0))
    if pts > 0:
        return f"Activa · +{pts} pt(s) listos para entrenar"
    return "Activa · Lista para explorar y combatir"


async def build_pet_card_payload(
    runtime: RpgRuntime,
    user: Any,
    *,
    notice: str | None = None,
    now: int | None = None,
    pet_override: dict[str, Any] | None = None,
    override_variant: str | None = None,
    override_custom_avatar_path: str | None = None,
    override_sprite_bytes: bytes | None = None,
    clear_custom_avatar: bool = False,
    preview_watermark: str | None = None,
) -> tuple[discord.Embed, discord.File, dict[str, Any]] | None:
    uid = int(user.id)
    pet = pet_override if pet_override is not None else _ensure_active_pet(runtime, uid, now=now)
    if pet is None:
        return None
    guser = runtime.storage.ensure_global_user(uid, now=now)
    accent_hex = str(guser.get("card_accent_hex") or "").strip() or None
    dark_mode = bool(guser.get("card_dark_mode", False))

    visual_variant = str(override_variant or pet.get("visual_variant") or "normal").strip().lower() or "normal"
    if clear_custom_avatar or override_sprite_bytes is not None:
        custom_avatar_path: str | None = None
    elif override_custom_avatar_path is not None:
        custom_avatar_path = override_custom_avatar_path or None
    else:
        custom_avatar_path = str(pet.get("custom_avatar_path") or "").strip() or None

    lvl, xp_cur, xp_next = _pet_level_progress(pet)
    status_txt = _pet_status_line(runtime, uid, pet, now=now)
    card_data = PetCardData(
        species_id=str(pet["species_id"]),
        species_name=str(pet.get("species_name") or pet["species_id"]),
        nickname=str(pet.get("nickname") or ""),
        rarity=str(pet.get("rarity") or "common"),
        level=lvl,
        xp=xp_cur,
        next_xp=xp_next,
        affection=int(pet["affection"]),
        hunger=int(pet["hunger"]),
        hygiene=int(pet["hygiene"]),
        stat_atk=int(pet["stat_atk"]),
        stat_def=int(pet["stat_def"]),
        stat_hunt=int(pet["stat_hunt"]),
        stat_res=int(pet["stat_res"]),
        stat_points=int(pet.get("stat_points", 0)),
        element=str(pet.get("element") or ""),
        is_active=True,
        status_text=status_txt,
        visual_variant=visual_variant,
        custom_avatar_path=custom_avatar_path,
    )
    png_bytes = await asyncio.to_thread(
        render_pet_card,
        card_data,
        owner_name=_display_name(user),
        visual_variant=visual_variant,
        custom_avatar_path=custom_avatar_path,
        sprite_bytes=override_sprite_bytes,
        accent_hex=accent_hex,
        dark_mode=dark_mode,
        preview_watermark=preview_watermark,
    )
    file = discord.File(io.BytesIO(png_bytes), filename="pet_card.png")
    pet_title = _sanitize_text(pet.get("nickname") or pet.get("species_name") or "Mascota")
    var_badge = f" · `{VARIANT_LABELS_ES.get(visual_variant, visual_variant)}`" if visual_variant != "normal" else ""
    summary_line = (
        f"**{pet_title}** · Nv. {lvl} · {_rarity_tag(pet['rarity'])}{var_badge}\n"
        f"{_format_pet_care_line(pet)}"
    )
    desc = f"{_sanitize_text(notice)}\n{summary_line}" if notice else summary_line
    embed = card(
        f"Panel de Mascota — {pet_title}",
        desc,
        color=ACCENT,
        footer=f"ID #{pet['pet_id']} · Puntos libres: {int(pet.get('stat_points', 0))}",
    )
    embed.set_image(url="attachment://pet_card.png")
    return embed, file, pet


async def build_pet_dex_payload(
    runtime: RpgRuntime,
    user: Any,
    *,
    page: int = 1,
    notice: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    uid = int(user.id)
    ts = int(now if now is not None else time.time())
    owned_pets = runtime.list_pets(uid, now=ts)
    active_pet = _ensure_active_pet(runtime, uid, now=ts)
    active_pet_id = int(active_pet["pet_id"]) if active_pet else None
    active_species = str(active_pet["species_id"]) if active_pet else ""

    best_by_species: dict[str, dict[str, Any]] = {}
    for p in owned_pets:
        sid = str(p["species_id"])
        cur = best_by_species.get(sid)
        if cur is None or int(p["level"]) > int(cur["level"]):
            best_by_species[sid] = p
    if active_pet is not None:
        best_by_species[active_species] = active_pet

    per_page = 25
    total_species = len(PET_SPECIES_ORDER)
    total_pages = max(1, math.ceil(total_species / per_page))
    cur_page = max(1, min(total_pages, int(page)))
    start = (cur_page - 1) * per_page
    slice_ids = PET_SPECIES_ORDER[start : start + per_page]

    tiles: list[PetDexTileData] = []
    for idx, sid in enumerate(slice_ids, start=start + 1):
        sp = PET_SPECIES[sid]
        owned = best_by_species.get(sid)
        tiles.append(
            PetDexTileData(
                species_id=sid,
                name=sp.name,
                rarity=sp.rarity,
                unlocked=owned is not None,
                level=int(owned["level"]) if owned is not None else None,
                is_active=(sid == active_species and owned is not None),
                dex_number=idx,
                visual_variant=str(owned.get("visual_variant") or "normal") if owned is not None else "normal",
                custom_avatar_path=(
                    (str(owned.get("custom_avatar_path") or "").strip() or None)
                    if owned is not None
                    else None
                ),
            )
        )

    active_variant = str(active_pet.get("visual_variant") or "normal") if active_pet else "normal"
    png_bytes = await asyncio.to_thread(
        render_pet_dex_grid,
        tiles,
        username=_username(user),
        display_name=_display_name(user),
        page=cur_page,
        total_pages=total_pages,
        unlocked_count=len(best_by_species),
        total_count=total_species,
        visual_variant=active_variant,
    )
    file = discord.File(io.BytesIO(png_bytes), filename="pet_dex.png")

    eggs = runtime.list_eggs(uid)
    inv_eggs = [
        item
        for item in runtime.get_global_inventory(uid)
        if item.get("category") == "egg" and int(item.get("qty", 0)) > 0
    ]

    lines: list[str] = []
    if notice:
        lines.append(_sanitize_text(notice))
    if active_pet:
        lines.append(
            f"**Activa:** {_sanitize_text(active_pet['nickname'])} "
            f"({active_pet['species_name']} · Nv.{active_pet['level']} · {_rarity_tag(active_pet['rarity'])})"
        )
    else:
        lines.append("**Activa:** Ninguna (usa `/pet panel` para adoptar tu mascota inicial)")

    egg_icon = rpg_emoji("rpg_egg")
    if eggs:
        egg_parts = []
        for e in eggs:
            edef = EGG_CATALOG.get(str(e["egg_type"]))
            ename = edef.name if edef else str(e["egg_type"])
            hatch_at = int(e["hatch_at"])
            if ts >= hatch_at:
                egg_parts.append(f"{egg_icon} `#{e['egg_id']}` {ename} — **¡Listo para eclosionar!**")
            else:
                egg_parts.append(f"{egg_icon} `#{e['egg_id']}` {ename} — <t:{hatch_at}:R>")
        lines.append("**Incubando:** " + " · ".join(egg_parts))
    else:
        lines.append(f"{egg_icon} **Incubando:** Ningún huevo activo")

    if inv_eggs:
        bag_str = ", ".join(f"{e['name']} ×{int(e['qty'])}" for e in inv_eggs)
        lines.append(f"{egg_icon} **Huevos en bolsa:** {bag_str}")

    locked_species = max(0, total_species - len(best_by_species))
    if locked_species > 0:
        lines.append(f"{rpg_emoji('rpg_lock')} **Por descubrir:** `{locked_species}` especies")

    embed = card(
        f"PetDex — {len(best_by_species)}/{total_species} especies",
        "\n".join(lines),
        color=ACCENT,
        footer=f"Página {cur_page}/{total_pages} · Mascotas totales: {len(owned_pets)}",
    )
    embed.set_image(url="attachment://pet_dex.png")
    return {
        "embed": embed,
        "file": file,
        "page": cur_page,
        "total_pages": total_pages,
        "owned_pets": owned_pets,
        "active_pet_id": active_pet_id,
        "eggs": eggs,
        "inv_eggs": inv_eggs,
    }


def find_ranked_opponent(runtime: RpgRuntime, user_id: int, user_elo: int) -> int | None:
    """Finds the closest-ELO real user who has an active pet."""
    uid = int(user_id)
    elo = int(user_elo)
    with runtime.storage._lock:
        rows = runtime.storage.conn.execute(
            """
            SELECT u.user_id
            FROM global_users u
            JOIN pets p ON p.pet_id = u.active_pet_id AND p.user_id = u.user_id
            WHERE u.user_id != ?
            ORDER BY ABS(u.pvp_elo - ?) ASC, u.user_id ASC
            LIMIT 3
            """,
            (uid, elo),
        ).fetchall()
    if not rows:
        return None
    if len(rows) == 1:
        return int(rows[0]["user_id"])
    return int(random.choice(rows)["user_id"])


def _build_arena_rival_pet(user_id: int, user_pet: dict[str, Any], user_elo: int, utc_date: str) -> dict[str, Any]:
    """Builds a fair, deterministic, zero-P2W arena rival matched to the player's pet."""
    lvl = max(1, int(user_pet["level"]))
    digest = hashlib.sha256(
        f"null-arena-rival:{int(user_id)}:{utc_date}:{lvl}:{int(user_elo)}".encode("utf-8")
    ).digest()
    pool = [sp for sp in PET_SPECIES.values() if sp.rarity == str(user_pet.get("rarity", "common"))]
    if not pool:
        pool = list(PET_SPECIES.values())
    species = pool[digest[0] % len(pool)]

    # Distribute equivalent trained stat points fairly across the 4 stats
    player_total = (
        int(user_pet["stat_atk"])
        + int(user_pet["stat_def"])
        + int(user_pet["stat_hunt"])
        + int(user_pet["stat_res"])
    )
    base_total = species.base_atk + species.base_def + species.base_hunt + species.base_res
    extra = max(0, player_total - base_total)
    q, rem = divmod(extra, 4)
    return {
        "pet_id": -1,
        "user_id": 0,
        "species_id": species.species_id,
        "species_name": species.name,
        "nickname": f"{species.name} [Arena]",
        "rarity": species.rarity,
        "level": lvl,
        "xp": 0,
        "affection": 85,
        "hunger": 85,
        "hygiene": 85,
        "stat_atk": species.base_atk + q + (1 if rem >= 1 else 0),
        "stat_def": species.base_def + q + (1 if rem >= 2 else 0),
        "stat_hunt": species.base_hunt + q + (1 if rem >= 3 else 0),
        "stat_res": species.base_res + q,
        "stat_points": 0,
        "element": species.element,
    }


def run_ranked_battle(
    runtime: RpgRuntime,
    user_id: int,
    *,
    now: int | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Executes Global Ranked PvP against closest-ELO real rival or fair Arena rival."""
    uid = int(user_id)
    ts = int(now if now is not None else time.time())
    user = runtime.storage.ensure_global_user(uid, now=ts)
    user_pet = _ensure_active_pet(runtime, uid, now=ts)
    if user_pet is None:
        raise NotFoundError("Necesitas una mascota activa para combatir. Usa `/pet panel` para adoptar.")

    opp_uid = find_ranked_opponent(runtime, uid, int(user["pvp_elo"]))
    if opp_uid is not None:
        res = runtime.battle_pets(uid, opp_uid, ranked=True, seed=seed, now=ts)
        return {**res, "opponent_user_id": opp_uid, "opponent_is_npc": False}

    # Fair deterministic Arena Rival fallback when no other players have an active pet yet
    today = utc_date_str(ts)
    with runtime.storage.transaction() as con:
        rem = runtime.storage.get_cooldown_remaining("global", uid, "pvp_ranked", now=ts)
        if rem > 0:
            raise CooldownActiveError(rem)
        user_row = runtime.storage.ensure_global_user(uid, now=ts)
        user_elo = int(user_row["pvp_elo"])
        rival_elo = user_elo
        rival_pet = _build_arena_rival_pet(uid, user_pet, user_elo, today)

        result = simulate_pet_battle(user_pet, rival_pet, seed=seed)
        a_won = result.winner == "a"
        delta_a, delta_b = compute_elo_delta(user_elo, rival_elo, a_won)
        new_elo_a = max(100, user_elo + delta_a)
        new_elo_b = max(100, rival_elo + delta_b)
        winner_credits = 95 if a_won else 0

        con.execute(
            """
            UPDATE global_users
            SET pvp_elo = ?, pvp_wins = pvp_wins + ?, pvp_losses = pvp_losses + ?,
                credits = credits + ?, updated_at = ?
            WHERE user_id = ?
            """,
            (new_elo_a, 1 if a_won else 0, 0 if a_won else 1, winner_credits, ts, uid),
        )
        pet_row = con.execute("SELECT * FROM pets WHERE pet_id = ?", (int(user_pet["pet_id"]),)).fetchone()
        if pet_row is not None:
            raw_pet = dict(pet_row)
            old_lv = int(raw_pet["level"])
            new_xp = int(raw_pet["xp"]) + (35 if a_won else 15)
            new_lv = pet_level_from_xp(new_xp)
            gained_lv = max(0, new_lv - old_lv)
            con.execute(
                "UPDATE pets SET xp = ?, level = ?, stat_points = stat_points + ? WHERE pet_id = ?",
                (new_xp, new_lv, gained_lv * 2, int(raw_pet["pet_id"])),
            )
        runtime.storage.set_cooldown("global", uid, "pvp_ranked", PVP_RANKED_COOLDOWN_SECONDS, now=ts)

    runtime.advance_quest(uid, "pet_battle", 1, now=ts)
    return {
        "ranked": True,
        "winner_user_id": uid if a_won else 0,
        "loser_user_id": 0 if a_won else uid,
        "opponent_user_id": 0,
        "opponent_is_npc": True,
        "pet_a": user_pet,
        "pet_b": rival_pet,
        "battle": result,
        "elo_delta_a": delta_a,
        "elo_delta_b": delta_b,
        "elo_a_after": new_elo_a,
        "elo_b_after": new_elo_b,
        "winner_credits": winner_credits,
    }


def _format_combat_log(result: dict[str, Any], name_a: str, name_b: str) -> str:
    battle = result["battle"]
    entries = list(battle.log)
    if len(entries) > 6:
        selected = entries[:2] + [None] + entries[-4:]
    else:
        selected = entries

    lines: list[str] = []
    for item in selected:
        if item is None:
            lines.append("…")
            continue
        att_name = name_a if item["attacker"] == "a" else name_b
        dfn_name = name_b if item["attacker"] == "a" else name_a
        crit = " **CRÍTICO**" if item["crit"] else ""
        lines.append(
            f"• T{item['turn']}: **{att_name}** golpea a **{dfn_name}** "
            f"por `{item['damage']}`{crit} *(HP restante: {item['defender_hp']})*"
        )
    return "\n".join(lines) if lines else "Combate resuelto."


def _build_battle_pet_pair(
    result: dict[str, Any],
    *,
    owner_a_name: str,
    owner_b_name: str,
    hp_a: int | None = None,
    hp_b: int | None = None,
) -> tuple[BattlePetData, BattlePetData, str, str]:
    pet_a = result["pet_a"]
    pet_b = result["pet_b"]
    battle = result["battle"]
    name_a = _sanitize_text(pet_a.get("nickname") or pet_a.get("species_name") or owner_a_name or "Luchador A")
    name_b = _sanitize_text(pet_b.get("nickname") or pet_b.get("species_name") or owner_b_name or "Luchador B")

    bpet_a = BattlePetData(
        name=name_a,
        owner=_sanitize_text(owner_a_name),
        species_id=str(pet_a.get("species_id") or ""),
        rarity=str(pet_a.get("rarity") or "common"),
        level=int(pet_a.get("level") or 1),
        hp=int(battle.pet_a_hp if hp_a is None else hp_a),
        max_hp=int(battle.pet_a_max_hp),
        stat_atk=int(pet_a.get("stat_atk") or 10),
        stat_def=int(pet_a.get("stat_def") or 10),
        stat_hunt=int(pet_a.get("stat_hunt") or 10),
        stat_res=int(pet_a.get("stat_res") or 10),
        sprite_bytes=pet_a.get("sprite_bytes"),
        sprite_path=pet_a.get("sprite_path"),
        visual_variant=str(pet_a.get("visual_variant") or "normal"),
        custom_avatar_path=str(pet_a.get("custom_avatar_path") or "").strip() or None,
    )
    bpet_b = BattlePetData(
        name=name_b,
        owner=_sanitize_text(owner_b_name),
        species_id=str(pet_b.get("species_id") or ""),
        rarity=str(pet_b.get("rarity") or "common"),
        level=int(pet_b.get("level") or 1),
        hp=int(battle.pet_b_hp if hp_b is None else hp_b),
        max_hp=int(battle.pet_b_max_hp),
        stat_atk=int(pet_b.get("stat_atk") or 10),
        stat_def=int(pet_b.get("stat_def") or 10),
        stat_hunt=int(pet_b.get("stat_hunt") or 10),
        stat_res=int(pet_b.get("stat_res") or 10),
        sprite_bytes=pet_b.get("sprite_bytes"),
        sprite_path=pet_b.get("sprite_path"),
        visual_variant=str(pet_b.get("visual_variant") or "normal"),
        custom_avatar_path=str(pet_b.get("custom_avatar_path") or "").strip() or None,
    )
    return bpet_a, bpet_b, name_a, name_b


def _battle_mode_title(mode: str) -> str:
    m = str(mode or "ranked").strip().lower()
    if m == "userbattle":
        return "Combate de Usuarios"
    if m == "duel":
        return "Duelo de Mascotas"
    return "Arena Ranked PvP"


def _battle_mode_footer(mode: str) -> str:
    m = str(mode or "ranked").strip().lower()
    if m == "userbattle":
        return "UserBattle · Combate 1v1 con avatares"
    return "PvP sin P2W · Solo estadísticas, nivel y cuidado"


async def build_battle_result_payload(
    result: dict[str, Any],
    *,
    owner_a_name: str,
    owner_b_name: str,
    mode: str = "ranked",
    filename: str = "pet_battle.png",
) -> tuple[discord.Embed, discord.File]:
    battle = result["battle"]
    bpet_a, bpet_b, name_a, name_b = _build_battle_pet_pair(
        result,
        owner_a_name=owner_a_name,
        owner_b_name=owner_b_name,
    )

    is_ranked = mode == "ranked"
    is_user = mode == "userbattle"
    win_name = name_a if battle.winner == "a" else name_b
    win_owner = _sanitize_text(owner_a_name if battle.winner == "a" else owner_b_name)
    summary_text = f"¡{win_name} gana el combate!"

    png_bytes = await asyncio.to_thread(
        render_battle_card,
        pet_a=bpet_a,
        pet_b=bpet_b,
        winner=battle.winner,
        elo_delta_a=result.get("elo_delta_a") if is_ranked else None,
        elo_delta_b=result.get("elo_delta_b") if is_ranked else None,
        elo_a=result.get("elo_a_after") if is_ranked else None,
        elo_b=result.get("elo_b_after") if is_ranked else None,
        turns=battle.turns,
        mode=mode,
        summary_text=summary_text,
        visual_variant=bpet_a.visual_variant,
    )
    file = discord.File(io.BytesIO(png_bytes), filename=filename)

    if is_user:
        header_line = f"{rpg_emoji('rpg_trophy')} **Ganador:** {win_name} en {battle.turns} turnos"
    else:
        header_line = f"{rpg_emoji('rpg_trophy')} **Ganador:** {win_name} ({win_owner}) en {battle.turns} turnos"
    if is_ranked:
        da = int(result["elo_delta_a"])
        sign = "+" if da >= 0 else ""
        rew = (
            f" · {rpg_emoji('rpg_credit')} +{int(result['winner_credits'])}"
            if battle.winner == "a" and result.get("winner_credits")
            else ""
        )
        header_line += f"\n**ELO:** `{result['elo_a_after']}` ({sign}{da}){rew}"

    log_txt = _format_combat_log(result, name_a, name_b)
    embed = card(
        _battle_mode_title(mode),
        f"{header_line}\n\n**Registro de combate**\n{log_txt}",
        color=ACCENT,
        footer=_battle_mode_footer(mode),
    )
    embed.set_image(url=f"attachment://{filename}")
    return embed, file


def _supports_progressive_battle(interaction: Any, *, force_progressive: bool = False) -> bool:
    if force_progressive:
        return True
    if isinstance(interaction, discord.Interaction):
        return True
    return type(interaction).__name__ == "PrefixInteraction"


def _select_progressive_battle_rounds(
    result: dict[str, Any],
    *,
    max_rounds: int = _MAX_PROGRESSIVE_BATTLE_ROUNDS,
) -> list[dict[str, Any]]:
    """Agrupa `battle.log` por turno y devuelve snapshots progresivos `(turn, hp_a, hp_b, events)`."""
    battle = result["battle"]
    hp_a = int(battle.pet_a_max_hp)
    hp_b = int(battle.pet_b_max_hp)
    rounds: list[dict[str, Any]] = []
    cur_turn: int | None = None
    cur_events: list[dict[str, Any]] = []

    for entry in battle.log:
        turn_no = int(entry["turn"])
        if cur_turn is not None and turn_no != cur_turn:
            rounds.append(
                {"turn": cur_turn, "hp_a": hp_a, "hp_b": hp_b, "events": list(cur_events)}
            )
            cur_events = []
        cur_turn = turn_no
        if entry["defender"] == "a":
            hp_a = int(entry["defender_hp"])
        else:
            hp_b = int(entry["defender_hp"])
        cur_events.append(entry)

    if cur_turn is not None and cur_events:
        rounds.append(
            {"turn": cur_turn, "hp_a": hp_a, "hp_b": hp_b, "events": list(cur_events)}
        )

    if len(rounds) <= max_rounds:
        return rounds

    # Conserva siempre el primer turno y el turno final (KO), muestreando los intermedios
    keep_indices = {0, len(rounds) - 1}
    interior_slots = max(0, max_rounds - 2)
    if interior_slots > 0:
        span = len(rounds) - 2
        for slot in range(1, interior_slots + 1):
            idx = max(1, min(len(rounds) - 2, round(slot * span / (interior_slots + 1))))
            keep_indices.add(idx)
    return [rounds[i] for i in sorted(keep_indices)]


def _format_attack_phrase(
    entry: dict[str, Any],
    name_a: str,
    name_b: str,
    *,
    bold: bool = True,
) -> str:
    att = name_a if entry["attacker"] == "a" else name_b
    dfn = name_b if entry["attacker"] == "a" else name_a
    dmg = int(entry["damage"])
    turn = int(entry["turn"])
    verb = _BATTLE_ATTACK_VERBS[(turn + (0 if entry["attacker"] == "a" else 2)) % len(_BATTLE_ATTACK_VERBS)]
    crit_tag = " ¡CRÍTICO!" if entry.get("crit") else ""
    if bold:
        return f"**{att}** {verb} **{dfn}** (`-{dmg} HP`){crit_tag}"
    return f"{att} {verb} {dfn} (-{dmg} HP){crit_tag}"


async def _fetch_user_avatar_bytes(user: Any) -> bytes | None:
    """Descarga el avatar PNG de un usuario de Discord (256px) con fallback seguro."""
    avatar = getattr(user, "display_avatar", None) or getattr(user, "avatar", None)
    if avatar is not None:
        try:
            sized = avatar.with_size(256) if hasattr(avatar, "with_size") else avatar
            if hasattr(sized, "with_format"):
                sized = sized.with_format("png")
            raw = await sized.read()
            if raw:
                return bytes(raw)
        except Exception:
            pass
    if getattr(user, "bot", False) and _NULL_BOT_AVATAR_PATH.is_file():
        try:
            return _NULL_BOT_AVATAR_PATH.read_bytes()
        except OSError:
            pass
    return None


def simulate_user_battle(
    user_a_id: int,
    user_a_name: str,
    user_b_id: int,
    user_b_name: str,
    *,
    avatar_a_bytes: bytes | None = None,
    avatar_b_bytes: bytes | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Simula un combate equilibrado 1v1 entre dos usuarios usando el motor determinista."""
    clean_a = _sanitize_text(user_a_name or f"Usuario #{user_a_id}")[:48]
    clean_b = _sanitize_text(user_b_name or f"Usuario #{user_b_id}")[:48]
    fighter_a = {
        "pet_id": int(user_a_id),
        "user_id": int(user_a_id),
        "species_id": f"user_{int(user_a_id)}",
        "species_name": clean_a,
        "nickname": clean_a,
        "rarity": "rare",
        "level": 10,
        "affection": 90,
        "hunger": 90,
        "hygiene": 90,
        "stat_atk": 18,
        "stat_def": 13,
        "stat_hunt": 16,
        "stat_res": 11,
        "sprite_bytes": avatar_a_bytes,
        "visual_variant": "normal",
    }
    fighter_b = {
        "pet_id": int(user_b_id),
        "user_id": int(user_b_id),
        "species_id": f"user_{int(user_b_id)}",
        "species_name": clean_b,
        "nickname": clean_b,
        "rarity": "rare",
        "level": 10,
        "affection": 90,
        "hunger": 90,
        "hygiene": 90,
        "stat_atk": 18,
        "stat_def": 13,
        "stat_hunt": 16,
        "stat_res": 11,
        "sprite_bytes": avatar_b_bytes,
        "visual_variant": "normal",
    }
    battle = simulate_pet_battle(fighter_a, fighter_b, seed=seed)
    a_won = battle.winner == "a"
    return {
        "ranked": False,
        "winner_user_id": int(user_a_id) if a_won else int(user_b_id),
        "loser_user_id": int(user_b_id) if a_won else int(user_a_id),
        "opponent_user_id": int(user_b_id),
        "opponent_is_npc": int(user_b_id) == 0,
        "pet_a": fighter_a,
        "pet_b": fighter_b,
        "battle": battle,
        "elo_delta_a": 0,
        "elo_delta_b": 0,
        "elo_a_after": 0,
        "elo_b_after": 0,
        "winner_credits": 0,
    }


async def _send_progressive_battle(
    interaction: Any,
    result: dict[str, Any],
    *,
    owner_a_name: str,
    owner_b_name: str,
    mode: str = "ranked",
    use_edit_original: bool = False,
    view: discord.ui.View | None = None,
    step_delay: float | None = None,
    force_progressive: bool = False,
) -> None:
    """Envía un combate progresivo actualizando imagen + texto cada `BATTLE_STEP_DELAY_SECONDS` (5s)."""
    progressive = _supports_progressive_battle(interaction, force_progressive=force_progressive)
    delay = BATTLE_STEP_DELAY_SECONDS if step_delay is None else max(0.0, float(step_delay))

    if not progressive:
        embed, file = await build_battle_result_payload(
            result,
            owner_a_name=owner_a_name,
            owner_b_name=owner_b_name,
            mode=mode,
        )
        if use_edit_original:
            await interaction.edit_original_response(
                embed=embed,
                attachments=[file],
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.followup.send(embed=embed, file=file, allowed_mentions=NO_MENTIONS)
        return

    battle = result["battle"]
    rounds = _select_progressive_battle_rounds(result)
    bpet_a0, bpet_b0, name_a, name_b = _build_battle_pet_pair(
        result,
        owner_a_name=owner_a_name,
        owner_b_name=owner_b_name,
        hp_a=int(battle.pet_a_max_hp),
        hp_b=int(battle.pet_b_max_hp),
    )

    title = _battle_mode_title(mode)
    footer_live = f"Actualización en vivo cada {int(round(max(1.0, delay)))}s · Combate en curso"
    start_fname = "battle_start.png"
    start_png = await asyncio.to_thread(
        render_battle_card,
        pet_a=bpet_a0,
        pet_b=bpet_b0,
        winner=None,
        turns=0,
        mode=mode,
        summary_text=f"{name_a} vs {name_b} · ¡Empieza el combate!",
        visual_variant=bpet_a0.visual_variant,
    )
    start_file = discord.File(io.BytesIO(start_png), filename=start_fname)
    start_embed = card(
        title,
        f"⚔️ **{name_a}** vs **{name_b}**\n"
        f"¡Empieza el combate! Primer golpe en `{int(round(max(1.0, delay)))}s`...",
        color=ACCENT,
        footer=footer_live,
    )
    start_embed.set_image(url=f"attachment://{start_fname}")

    msg: Any = None
    if use_edit_original:
        await interaction.edit_original_response(
            embed=start_embed,
            attachments=[start_file],
            view=view,
            allowed_mentions=NO_MENTIONS,
        )
    else:
        try:
            msg = await interaction.followup.send(
                embed=start_embed,
                file=start_file,
                wait=True,
                allowed_mentions=NO_MENTIONS,
            )
        except TypeError:
            msg = await interaction.followup.send(
                embed=start_embed,
                file=start_file,
                allowed_mentions=NO_MENTIONS,
            )

    async def _push_frame(emb: discord.Embed, fl: discord.File) -> None:
        if use_edit_original:
            await interaction.edit_original_response(
                embed=emb,
                attachments=[fl],
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if msg is not None and callable(getattr(msg, "edit", None)):
            await msg.edit(embed=emb, attachments=[fl], allowed_mentions=NO_MENTIONS)
            return
        await interaction.edit_original_response(
            embed=emb,
            attachments=[fl],
            allowed_mentions=NO_MENTIONS,
        )

    # Turnos intermedios (todos menos el último, que se muestra en el frame final con KO + ganador)
    intermediate_rounds: Sequence[dict[str, Any]] = rounds[:-1] if len(rounds) > 1 else ()
    live_history: list[str] = []

    for idx, rnd in enumerate(intermediate_rounds, start=1):
        if delay > 0:
            await asyncio.sleep(delay)
        events = rnd["events"]
        headline = _format_attack_phrase(events[-1], name_a, name_b, bold=False)
        for ev in events:
            live_history.append(f"• T{ev['turn']}: {_format_attack_phrase(ev, name_a, name_b, bold=True)}")
        recent_log = "\n".join(live_history[-4:])

        bp_a, bp_b, _, _ = _build_battle_pet_pair(
            result,
            owner_a_name=owner_a_name,
            owner_b_name=owner_b_name,
            hp_a=int(rnd["hp_a"]),
            hp_b=int(rnd["hp_b"]),
        )
        fname = f"battle_r{idx}.png"
        png_bytes = await asyncio.to_thread(
            render_battle_card,
            pet_a=bp_a,
            pet_b=bp_b,
            winner=None,
            turns=int(rnd["turn"]),
            mode=mode,
            summary_text=headline,
            visual_variant=bp_a.visual_variant,
        )
        fl = discord.File(io.BytesIO(png_bytes), filename=fname)
        emb = card(
            f"{title} · Turno {rnd['turn']}",
            f"⚔️ **{_format_attack_phrase(events[-1], name_a, name_b, bold=False)}**\n\n{recent_log}",
            color=ACCENT,
            footer=footer_live,
        )
        emb.set_image(url=f"attachment://{fname}")
        try:
            await _push_frame(emb, fl)
        except Exception:
            log.debug("progressive_battle_intermediate_edit_failed", exc_info=True)
            break

    # Frame final (KO + Ganador + ELO)
    if delay > 0:
        await asyncio.sleep(delay)
    final_embed, final_file = await build_battle_result_payload(
        result,
        owner_a_name=owner_a_name,
        owner_b_name=owner_b_name,
        mode=mode,
        filename="battle_final.png",
    )
    try:
        await _push_frame(final_embed, final_file)
    except Exception:
        log.debug("progressive_battle_final_edit_failed", exc_info=True)


# ---------------------------------------------------------------------------
# Interactive Pet Views & Modals
# ---------------------------------------------------------------------------


class StarterAdoptView(discord.ui.View):
    """1-click starter pet adoption view that transitions straight to the Pet Card."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        get_user_tier: Callable[[int], str] | None = None,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.get_user_tier = get_user_tier
        commons = species_by_rarity("common")
        self.selected_species = commons[0].species_id

        options = [
            discord.SelectOption(
                label=sp.name,
                value=sp.species_id,
                description=f"ATK {sp.base_atk} · DEF {sp.base_def} · CAZA {sp.base_hunt} · RES {sp.base_res}",
                default=(sp.species_id == self.selected_species),
            )
            for sp in commons
        ]
        self.species_select = discord.ui.Select(
            placeholder="Elige tu especie inicial (opcional)",
            options=options,
            row=0,
        )
        self.species_select.callback = self._on_select_species
        self.add_item(self.species_select)

    async def _on_select_species(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        chosen = self.species_select.values[0]
        self.selected_species = chosen
        for opt in self.species_select.options:
            opt.default = opt.value == chosen
        sp = PET_SPECIES[chosen]
        embed = card(
            "Adopta tu mascota inicial",
            f"Has seleccionado a **{sp.name}** *({_rarity_tag(sp.rarity)})*.\n{sp.description}\n\n"
            f"{rpg_emoji('stat_atk')} `{sp.base_atk}` · {rpg_emoji('stat_def')} `{sp.base_def}` · "
            f"{rpg_emoji('stat_hunt')} `{sp.base_hunt}` · {rpg_emoji('stat_res')} `{sp.base_res}`\n\n"
            "Pulsa **Adoptar mascota inicial** para comenzar tu aventura.",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Adoptar mascota inicial", style=discord.ButtonStyle.primary, row=1)
    async def adopt_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        await _defer_safely(interaction)
        tier = _resolve_tier(self.get_user_tier, self.owner_id, getattr(interaction, "guild_id", None))
        try:
            pet = self.runtime.adopt_starter_pet(self.owner_id, self.selected_species, tier=tier)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        payload = await build_pet_card_payload(
            self.runtime,
            interaction.user,
            notice=f"¡Adoptaste a **{pet['nickname']}**! Ya puedes cuidarla, entrenarla y explorar.",
        )
        assert payload is not None
        embed, file, _ = payload
        panel_view = PetPanelView(
            self.runtime,
            self.owner_id,
            get_user_tier=self.get_user_tier,
        )
        await interaction.edit_original_response(
            embed=embed,
            attachments=[file],
            view=panel_view,
            allowed_mentions=NO_MENTIONS,
        )
        self.stop()


class PetQuickTrainView(discord.ui.View):
    """Ephemeral quick stat trainer (+1 ATK/DEF/CAZA/RES) opened from PetPanelView."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        parent_message: discord.Message | None = None,
        parent_view: discord.ui.View | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.parent_message = parent_message
        self.parent_view = parent_view

    async def _train(self, interaction: discord.Interaction, stat: str) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        try:
            pet = self.runtime.train_pet_stat(self.owner_id, None, stat, 1)
        except (RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = card(
            "Entrenamiento completado",
            f"{_stat_icon(stat)} **+1 {STAT_LABELS[stat]}** aplicado a **{_sanitize_text(pet['nickname'])}**.\n"
            f"{_format_pet_stats_line(pet)}\n"
            f"Puntos disponibles: **{pet['stat_points']}**",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
        if self.parent_message is not None:
            try:
                payload = await build_pet_card_payload(
                    self.runtime,
                    interaction.user,
                    notice=f"+1 {STAT_LABELS[stat]} entrenado.",
                )
                if payload is not None:
                    p_embed, p_file, _ = payload
                    await self.parent_message.edit(
                        embed=p_embed,
                        attachments=[p_file],
                        view=self.parent_view,
                        allowed_mentions=NO_MENTIONS,
                    )
            except Exception:
                pass

    @discord.ui.button(label="+1 ATK", style=discord.ButtonStyle.primary)
    async def btn_atk(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._train(interaction, "atk")

    @discord.ui.button(label="+1 DEF", style=discord.ButtonStyle.primary)
    async def btn_def(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._train(interaction, "def")

    @discord.ui.button(label="+1 CAZA", style=discord.ButtonStyle.primary)
    async def btn_hunt(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._train(interaction, "hunt")

    @discord.ui.button(label="+1 RES", style=discord.ButtonStyle.primary)
    async def btn_res(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._train(interaction, "res")


class PetSwitchView(discord.ui.View):
    """Ephemeral dropdown switcher for active pet."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        pets: list[dict[str, Any]],
        active_pet_id: int | None,
        *,
        parent_message: discord.Message | None = None,
        parent_view: discord.ui.View | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.parent_message = parent_message
        self.parent_view = parent_view

        options = [
            discord.SelectOption(
                label=f"{_sanitize_text(p['nickname'] or p['species_name'])} (Nv.{p['level']})"[:100],
                value=str(p["pet_id"]),
                description=f"{p['species_name']} · {_rarity_es(p['rarity'])}"[:100],
                default=(active_pet_id is not None and int(p["pet_id"]) == int(active_pet_id)),
            )
            for p in pets[:25]
        ]
        self.pet_select = discord.ui.Select(placeholder="Selecciona tu mascota activa", options=options)
        self.pet_select.callback = self._on_pick
        self.add_item(self.pet_select)

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        pet_id = int(self.pet_select.values[0])
        try:
            pet = self.runtime.set_active_pet(self.owner_id, pet_id)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = card(
            "Mascota activa cambiada",
            f"Ahora tu compañera activa es **{_sanitize_text(pet['nickname'])}** "
            f"({pet['species_name']} · Nv.{pet['level']}).",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=None, allowed_mentions=NO_MENTIONS)
        if self.parent_message is not None:
            try:
                payload = await build_pet_card_payload(
                    self.runtime,
                    interaction.user,
                    notice=f"Mascota activa cambiada a **{_sanitize_text(pet['nickname'])}**.",
                )
                if payload is not None:
                    p_embed, p_file, _ = payload
                    await self.parent_message.edit(
                        embed=p_embed,
                        attachments=[p_file],
                        view=self.parent_view,
                        allowed_mentions=NO_MENTIONS,
                    )
            except Exception:
                pass


def _format_explore_claim_lines(res: dict[str, Any]) -> list[str]:
    lines = [
        f"**Zona:** {res['zone_name']}",
        f"**Botín:** {rpg_emoji('rpg_credit')} `+{res['credits_reward']:,}` · "
        f"{rpg_emoji('rpg_shard')} `+{res['shards_reward']}`",
        f"**XP:** +{res['pet_xp_reward']} XP mascota (Nv.{res['pet_new_level']}) · +{res['user_xp_reward']} XP global",
        f"**Desgaste:** {rpg_emoji('stat_hunger')} `-{res['hunger_cost']}` · "
        f"{rpg_emoji('stat_hygiene')} `-{res['hygiene_cost']}`",
    ]
    if res.get("dropped_egg"):
        edef = EGG_CATALOG.get(str(res["dropped_egg"]))
        ename = edef.name if edef else str(res["dropped_egg"])
        lines.append(f"{rpg_emoji('rpg_egg')} **Hallazgo especial:** ¡Obtuviste un **{ename}**!")
    if res.get("dropped_crate"):
        cid = str(res["dropped_crate"])
        citem = GLOBAL_SHOP_ITEMS.get(cid)
        cname = citem.name if citem else cid
        lines.append(
            f"{rpg_emoji('rpg_crate', '🎁')} **Caja obtenida:** ¡Encontraste **{cname}**! "
            f"Ábrela con `/shop use {cid}`."
        )
    if res.get("dropped_cosmetic"):
        cosm_id = str(res["dropped_cosmetic"])
        cosm_item = GLOBAL_SHOP_ITEMS.get(cosm_id)
        cosm_name = cosm_item.name if cosm_item else cosm_id
        lines.append(
            f"{rpg_emoji('rpg_trophy')} **Cosmético exclusivo:** ¡Desbloqueaste **{cosm_name}** (`{cosm_id}`)!"
        )
    elif int(res.get("cosmetic_refund_shards", 0) or 0) > 0:
        lines.append(
            f"{rpg_emoji('rpg_shard')} **Cosmético repetido:** Convertido en "
            f"`+{int(res['cosmetic_refund_shards'])}` Shards extra."
        )
    return lines


def _pick_available_pet_for_explore(
    runtime: RpgRuntime,
    user_id: int,
    active_exps: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    busy_ids = {int(e["pet_id"]) for e in active_exps}
    all_pets = runtime.list_pets(user_id)
    available = [p for p in all_pets if int(p["pet_id"]) not in busy_ids]
    active_pet = _ensure_active_pet(runtime, user_id)
    if active_pet is not None and int(active_pet["pet_id"]) not in busy_ids:
        return active_pet, available
    if available:
        return available[0], available
    return active_pet, []


def _build_active_explorations_embed(
    runtime: RpgRuntime,
    user_id: int,
    active_exps: list[dict[str, Any]],
    *,
    max_slots: int,
    now: int | None = None,
    notice: str | None = None,
) -> discord.Embed:
    ts = int(now if now is not None else time.time())
    pets_by_id = {int(p["pet_id"]): p for p in runtime.list_pets(user_id, now=ts)}
    lines: list[str] = []
    if notice:
        lines.extend([_sanitize_text(notice), ""])

    for idx, exp in enumerate(active_exps, start=1):
        zdef = EXPLORE_ZONES.get(str(exp["zone_id"]))
        zname = zdef.name if zdef else str(exp["zone_id"])
        gal_tag = " 🌌" if (zdef and zdef.is_galactic) else ""
        pet = pets_by_id.get(int(exp["pet_id"]))
        pname = _sanitize_text(pet["nickname"] or pet["species_name"]) if pet else f"Mascota #{exp['pet_id']}"
        ends_at = int(exp["ends_at"])
        if ts >= ends_at:
            state = "**¡Lista para recoger!**"
        else:
            state = f"Regresa <t:{ends_at}:R> (<t:{ends_at}:t>)"
        lines.append(f"• **Ranura {idx}:** **{pname}** en **{zname}**{gal_tag} — {state}")

    if len(active_exps) < max_slots:
        lines.append(
            f"\nTienes **{max_slots - len(active_exps)}** ranura(s) libre(s). "
            "Puedes enviar otra mascota en simultáneo."
        )

    ready_any = any(ts >= int(e["ends_at"]) for e in active_exps)
    title = (
        "Exploraciones listas para recoger"
        if ready_any
        else f"Exploraciones en curso ({len(active_exps)}/{max_slots})"
    )
    return card(
        title,
        "\n".join(lines),
        color=ACCENT,
        footer=f"Ranuras activas: {len(active_exps)}/{max_slots}",
    )


def _build_explore_zones_overview_embed(
    pet: dict[str, Any] | None,
    *,
    tier: str = "free",
) -> discord.Embed:
    perks = get_tier_perks(tier)
    pet_lvl = int(pet["level"]) if pet else 0
    pet_label = _sanitize_text(pet["nickname"] or pet["species_name"]) if pet else "Sin mascota"
    lines: list[str] = []
    for zid in EXPLORE_ZONES_ORDER:
        z = EXPLORE_ZONES[zid]
        tier_ok = z.min_tier is None or tier_meets_minimum(tier, z.min_tier)
        lvl_ok = pet_lvl >= z.min_level
        lock_prefix = f"{rpg_emoji('rpg_lock')} " if (not tier_ok or not lvl_ok) else ""
        eff_dur = max(60, int(round(z.duration_seconds * (100 - perks.explore_time_reduction_pct) / 100)))
        gal_tag = f" · `{z.min_tier.upper()}+` 🌌" if z.min_tier else ""
        crate_tag = f" · {rpg_emoji('rpg_crate', '🎁')}" if z.crate_drop_chance > 0 else ""
        lines.append(
            f"• {lock_prefix}**{z.name}** (Nv.{z.min_level}{gal_tag}) — "
            f"`{_format_remaining(eff_dur)}` · "
            f"{rpg_emoji('rpg_credit')} {z.credits_min}-{z.credits_max}{crate_tag}"
        )
    red_note = (
        f" · Reducción {perks.explore_time_reduction_pct}% ({perks.tier.upper()})"
        if perks.explore_time_reduction_pct > 0
        else ""
    )
    return card(
        f"Zonas de exploración · {pet_label}",
        "\n".join(lines),
        color=ACCENT,
        footer=f"Ranuras máx.: {perks.max_concurrent_explorations}{red_note} · Elige una zona abajo",
    )


class ExploreZoneSelectView(discord.ui.View):
    """Dropdown selector to start an exploration across all 9 EXPLORE_ZONES (6 standard + 3 galactic)."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        tier: str = "free",
        get_user_tier: Callable[..., Any] | None = None,
        guild_id: int | None = None,
        target_pet_id: int | None = None,
        available_pets: list[dict[str, Any]] | None = None,
        parent_message: discord.Message | None = None,
        parent_view: discord.ui.View | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.tier = normalize_rpg_tier(tier)
        self.get_user_tier = get_user_tier
        self.guild_id = guild_id
        self.parent_message = parent_message
        self.parent_view = parent_view

        active_exps = self.runtime.list_active_explorations(self.owner_id)
        chosen_pet, avail = _pick_available_pet_for_explore(self.runtime, self.owner_id, active_exps)
        if available_pets is not None:
            avail = available_pets
        self.selected_pet_id: int | None = (
            int(target_pet_id)
            if target_pet_id is not None
            else (int(chosen_pet["pet_id"]) if chosen_pet is not None else None)
        )

        zone_row = 0
        if len(avail) > 1 and len(active_exps) > 0:
            pet_options = [
                discord.SelectOption(
                    label=f"#{p['pet_id']} {_sanitize_text(p['nickname'] or p['species_name'])} (Nv.{p['level']})"[:100],
                    value=str(p["pet_id"]),
                    description=f"{p['species_name']} · CAZA {p['stat_hunt']} · RES {p['stat_res']}"[:100],
                    default=(self.selected_pet_id is not None and int(p["pet_id"]) == self.selected_pet_id),
                )
                for p in avail[:25]
            ]
            self.pet_select: discord.ui.Select | None = discord.ui.Select(
                placeholder="Elige qué mascota disponible enviar",
                options=pet_options,
                row=0,
            )
            self.pet_select.callback = self._on_pick_pet
            self.add_item(self.pet_select)
            zone_row = 1
        else:
            self.pet_select = None

        perks = get_tier_perks(self.tier)
        options = []
        for zid in EXPLORE_ZONES_ORDER:
            z = EXPLORE_ZONES[zid]
            eff_dur = max(60, int(round(z.duration_seconds * (100 - perks.explore_time_reduction_pct) / 100)))
            extra = " · Cajas/Cosméticos" if z.is_galactic else ""
            options.append(
                discord.SelectOption(
                    label=f"{z.name} (Nv.{z.min_level}){_zone_tier_tag(z.min_tier)}"[:100],
                    value=zid,
                    description=(
                        f"{_format_remaining(eff_dur)} · {z.credits_min}-{z.credits_max} CR{extra}"
                    )[:100],
                )
            )
        self.zone_select = discord.ui.Select(
            placeholder="Elige una zona de exploración",
            options=options,
            row=zone_row,
        )
        self.zone_select.callback = self._on_pick_zone
        self.add_item(self.zone_select)

    async def _on_pick_pet(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        assert self.pet_select is not None
        self.selected_pet_id = int(self.pet_select.values[0])
        for opt in self.pet_select.options:
            opt.default = opt.value == str(self.selected_pet_id)
        pet = self.runtime.get_pet(self.selected_pet_id)
        embed = _build_explore_zones_overview_embed(pet, tier=self.tier)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    async def _on_pick_zone(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        zone_id = self.zone_select.values[0]
        eff_tier = await _resolve_tier_async(
            self.get_user_tier,
            self.owner_id,
            getattr(interaction, "guild_id", None) or self.guild_id,
        )
        if self.get_user_tier is None:
            eff_tier = self.tier
        perks = get_tier_perks(eff_tier)
        try:
            exp = self.runtime.start_pet_exploration(
                self.owner_id,
                zone_id,
                self.selected_pet_id,
                tier=eff_tier,
                notify_channel_id=int(getattr(interaction, "channel_id", 0) or 0),
            )
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"En enfriamiento. Podrás volver a explorar {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        active_exps = self.runtime.list_active_explorations(self.owner_id)
        ends_at = int(exp["ends_at"])
        pet = self.runtime.get_pet(int(exp["pet_id"]))
        pname = _sanitize_text(pet["nickname"] or pet["species_name"]) if pet else "Tu mascota"
        red_pct = int(exp.get("time_reduction_pct", 0) or 0)
        red_txt = f" *(-{red_pct}% tiempo `{eff_tier.upper()}`)*" if red_pct > 0 else ""
        notice = (
            f"**{pname}** partió hacia **{exp['zone_name']}**{red_txt}.\n"
            f"Finaliza <t:{ends_at}:R> (<t:{ends_at}:t>). Te avisaré cuando regrese."
        )
        embed = _build_active_explorations_embed(
            self.runtime,
            self.owner_id,
            active_exps,
            max_slots=perks.max_concurrent_explorations,
            notice=notice,
        )
        claim_view = ExploreClaimView(
            self.runtime,
            self.owner_id,
            exploration_id=int(exp["exploration_id"]),
            active_explorations=active_exps,
            max_slots=perks.max_concurrent_explorations,
            get_user_tier=self.get_user_tier,
        )
        await interaction.response.edit_message(embed=embed, view=claim_view, allowed_mentions=NO_MENTIONS)
        if self.parent_message is not None:
            try:
                payload = await build_pet_card_payload(
                    self.runtime,
                    interaction.user,
                    notice=f"Exploración iniciada en **{exp['zone_name']}**.",
                )
                if payload is not None:
                    p_embed, p_file, _ = payload
                    await self.parent_message.edit(
                        embed=p_embed,
                        attachments=[p_file],
                        view=self.parent_view,
                        allowed_mentions=NO_MENTIONS,
                    )
            except Exception:
                pass


class ExploreClaimView(discord.ui.View):
    """Persistent button view to claim completed pet explorations (supports 2-slot [ULTRA] & individual claim)."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int = 0,
        *,
        exploration_id: int | None = None,
        active_explorations: list[dict[str, Any]] | None = None,
        max_slots: int = 1,
        get_user_tier: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(timeout=None)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.exploration_id = int(exploration_id) if exploration_id is not None else None
        self.max_slots = max(1, int(max_slots))
        self.get_user_tier = get_user_tier
        self.second_claim_button: discord.ui.Button | None = None
        self.new_slot_button: discord.ui.Button | None = None

        exps = list(active_explorations or ())
        if len(exps) >= 2:
            self.exploration_id = int(exps[0]["exploration_id"])
            z1 = str(exps[0].get("zone_name") or exps[0]["zone_id"])[:24]
            self.claim_button.label = f"Recoger #1 ({z1})"[:80]

            exp2_id = int(exps[1]["exploration_id"])
            z2 = str(exps[1].get("zone_name") or exps[1]["zone_id"])[:24]
            btn2 = discord.ui.Button(
                label=f"Recoger #2 ({z2})"[:80],
                style=discord.ButtonStyle.success,
            )

            async def _claim_second(interaction: discord.Interaction) -> None:
                await self._handle_claim(interaction, btn2, target_exp_id=exp2_id)

            btn2.callback = _claim_second  # type: ignore[method-assign]
            self.second_claim_button = btn2
            self.add_item(btn2)

        if self.owner_id > 0 and 0 < len(exps) < self.max_slots:
            add_btn = discord.ui.Button(
                label=f"Enviar otra mascota ({len(exps) + 1}/{self.max_slots})",
                style=discord.ButtonStyle.primary,
            )
            add_btn.callback = self._open_second_slot  # type: ignore[method-assign]
            self.new_slot_button = add_btn
            self.add_item(add_btn)

    async def _open_second_slot(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        tier = await _resolve_tier_async(
            self.get_user_tier,
            self.owner_id,
            getattr(interaction, "guild_id", None),
        )
        active_exps = self.runtime.list_active_explorations(self.owner_id)
        chosen_pet, avail = _pick_available_pet_for_explore(self.runtime, self.owner_id, active_exps)
        if not avail:
            await _send_ephemeral(
                interaction,
                "Todas tus mascotas están explorando actualmente. Eclosiona otro huevo en `/pet dex` para usar tu 2.ª ranura.",
            )
            return
        embed = _build_explore_zones_overview_embed(chosen_pet, tier=tier)
        view = ExploreZoneSelectView(
            self.runtime,
            self.owner_id,
            tier=tier,
            get_user_tier=self.get_user_tier,
            guild_id=getattr(interaction, "guild_id", None),
            target_pet_id=int(chosen_pet["pet_id"]) if chosen_pet else None,
            available_pets=avail,
        )
        await interaction.response.send_message(
            embed=embed,
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    async def _handle_claim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
        *,
        target_exp_id: int | None,
    ) -> None:
        target_uid = self.owner_id if self.owner_id > 0 else int(interaction.user.id)
        if self.owner_id > 0 and not await _check_owner(interaction, self.owner_id):
            return

        ts = int(time.time())
        eff_exp_id = target_exp_id
        if eff_exp_id is None:
            ready = [
                e
                for e in self.runtime.list_active_explorations(target_uid)
                if ts >= int(e["ends_at"])
            ]
            if ready:
                eff_exp_id = int(ready[0]["exploration_id"])

        try:
            res = self.runtime.claim_pet_exploration(target_uid, exploration_id=eff_exp_id, now=ts)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"La exploración aún está en curso. Termina {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except NotFoundError:
            # Fallback if persistent button had a specific exploration_id that was already claimed
            if eff_exp_id is not None:
                try:
                    res = self.runtime.claim_pet_exploration(target_uid, now=ts)
                except CooldownActiveError as exc:
                    await _send_ephemeral(
                        interaction,
                        f"La exploración aún está en curso. Termina {_ready_tag(exc.remaining_seconds)}.",
                    )
                    return
                except RpgError as exc:
                    await _send_ephemeral(interaction, str(exc))
                    return
            else:
                await _send_ephemeral(interaction, "No tienes ninguna exploración pendiente por reclamar.")
                return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        lines = _format_explore_claim_lines(res)
        remaining_exps = self.runtime.list_active_explorations(target_uid)
        if remaining_exps:
            rem_lines = []
            for r_exp in remaining_exps:
                ends = int(r_exp["ends_at"])
                st = "**¡Lista para recoger!**" if ts >= ends else f"<t:{ends}:R>"
                rem_lines.append(f"• **{r_exp['zone_name']}** — {st}")
            lines.append("\n**Otras expediciones activas:**\n" + "\n".join(rem_lines))
        lines.append(f"\n⏳ Próxima exploración disponible {_ready_tag(PET_EXPLORE_COOLDOWN_SECONDS)}.")

        embed = card("Recompensa de exploración recogida", "\n".join(lines), color=ACCENT)
        if self.owner_id > 0:
            button.disabled = True
            all_claimed = not remaining_exps
            if all_claimed:
                for child in self.children:
                    if isinstance(child, discord.ui.Button):
                        child.disabled = True
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            if all_claimed:
                self.stop()
        else:
            await interaction.response.edit_message(embed=embed, view=None, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(
        label="Recoger recompensa",
        style=discord.ButtonStyle.success,
        custom_id="rpg_explore_claim",
    )
    async def claim_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._handle_claim(interaction, button, target_exp_id=self.exploration_id)


class PetPanelView(discord.ui.View):
    """Interactive Pet Card panel with care, train, explore and switcher controls."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        get_user_tier: Callable[[int], str] | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.get_user_tier = get_user_tier

    async def _do_care(self, interaction: discord.Interaction, action: str, verb: str) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        try:
            res = self.runtime.care_pet(self.owner_id, None, action)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"En enfriamiento. Podrás volver a {verb} {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        await _defer_safely(interaction)
        care_icon = {
            "feed": rpg_emoji("stat_hunger"),
            "play": rpg_emoji("stat_affection"),
            "clean": rpg_emoji("stat_hygiene"),
        }.get(action, "")
        lvl_msg = f" ¡Subió a **Nv.{res['new_level']}**!" if res["levels_gained"] > 0 else ""
        notice = f"{care_icon} Cuidado aplicado (+{res['xp_gained']} XP).{lvl_msg}".strip()
        payload = await build_pet_card_payload(self.runtime, interaction.user, notice=notice)
        if payload is None:
            await _send_ephemeral(interaction, "No se encontró tu mascota activa.")
            return
        embed, file, _ = payload
        await interaction.edit_original_response(
            embed=embed,
            attachments=[file],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Alimentar", style=discord.ButtonStyle.primary, row=0)
    async def feed_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._do_care(interaction, "feed", "alimentar a tu mascota")

    @discord.ui.button(label="Jugar", style=discord.ButtonStyle.primary, row=0)
    async def play_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._do_care(interaction, "play", "jugar con tu mascota")

    @discord.ui.button(label="Limpiar", style=discord.ButtonStyle.primary, row=0)
    async def clean_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._do_care(interaction, "clean", "limpiar a tu mascota")

    @discord.ui.button(label="Entrenar", style=discord.ButtonStyle.secondary, row=1)
    async def train_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        pet = _ensure_active_pet(self.runtime, self.owner_id)
        if pet is None:
            await _send_ephemeral(interaction, "No tienes ninguna mascota activa.")
            return
        pts = int(pet.get("stat_points", 0))
        embed = card(
            f"Entrenar — {_sanitize_text(pet['nickname'])}",
            f"Puntos disponibles: **{pts}**\n"
            f"{_format_pet_stats_line(pet)}\n"
            "Elige qué estadística subir (+1 punto):",
            color=ACCENT,
        )
        view = PetQuickTrainView(
            self.runtime,
            self.owner_id,
            parent_message=getattr(interaction, "message", None),
            parent_view=self,
        )
        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True, allowed_mentions=NO_MENTIONS
        )

    @discord.ui.button(label="Explorar", style=discord.ButtonStyle.secondary, row=1)
    async def explore_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        ts = int(time.time())
        tier = await _resolve_tier_async(
            self.get_user_tier,
            self.owner_id,
            getattr(interaction, "guild_id", None),
        )
        perks = get_tier_perks(tier)
        active_exps = self.runtime.list_active_explorations(self.owner_id)
        ready_exps = [e for e in active_exps if ts >= int(e["ends_at"])]

        if ready_exps:
            try:
                res = self.runtime.claim_pet_exploration(
                    self.owner_id,
                    exploration_id=int(ready_exps[0]["exploration_id"]),
                    now=ts,
                )
            except RpgError as exc:
                await _send_ephemeral(interaction, str(exc))
                return
            await _defer_safely(interaction)
            egg_txt = f" · {rpg_emoji('rpg_egg')} ¡Huevo {res['dropped_egg']}!" if res.get("dropped_egg") else ""
            crate_txt = ""
            if res.get("dropped_crate"):
                citem = GLOBAL_SHOP_ITEMS.get(str(res["dropped_crate"]))
                cname = citem.name if citem else str(res["dropped_crate"])
                crate_txt = f" · {rpg_emoji('rpg_crate', '🎁')} ¡{cname}!"
            cosm_txt = ""
            if res.get("dropped_cosmetic"):
                citem = GLOBAL_SHOP_ITEMS.get(str(res["dropped_cosmetic"]))
                cname = citem.name if citem else str(res["dropped_cosmetic"])
                cosm_txt = f" · {rpg_emoji('rpg_trophy')} ¡{cname}!"
            notice = (
                f"Exploración recogida ({res['zone_name']}): "
                f"{rpg_emoji('rpg_credit')} +{res['credits_reward']:,} · "
                f"{rpg_emoji('rpg_shard')} +{res['shards_reward']} · "
                f"+{res['pet_xp_reward']} XP{egg_txt}{crate_txt}{cosm_txt}"
            )
            payload = await build_pet_card_payload(self.runtime, interaction.user, notice=notice, now=ts)
            if payload is not None:
                embed, file, _ = payload
                await interaction.edit_original_response(
                    embed=embed,
                    attachments=[file],
                    view=self,
                    allowed_mentions=NO_MENTIONS,
                )
            return

        if len(active_exps) >= perks.max_concurrent_explorations:
            embed = _build_active_explorations_embed(
                self.runtime,
                self.owner_id,
                active_exps,
                max_slots=perks.max_concurrent_explorations,
                now=ts,
            )
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        chosen_pet, avail = _pick_available_pet_for_explore(self.runtime, self.owner_id, active_exps)
        if not avail:
            embed = _build_active_explorations_embed(
                self.runtime,
                self.owner_id,
                active_exps,
                max_slots=perks.max_concurrent_explorations,
                now=ts,
                notice="Todas tus mascotas están explorando actualmente. Eclosiona otro huevo para usar tu 2.ª ranura.",
            )
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        embed = _build_explore_zones_overview_embed(chosen_pet, tier=tier)
        view = ExploreZoneSelectView(
            self.runtime,
            self.owner_id,
            tier=tier,
            get_user_tier=self.get_user_tier,
            guild_id=getattr(interaction, "guild_id", None),
            target_pet_id=int(chosen_pet["pet_id"]) if chosen_pet else None,
            available_pets=avail,
            parent_message=getattr(interaction, "message", None),
            parent_view=self,
        )
        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True, allowed_mentions=NO_MENTIONS
        )

    @discord.ui.button(label="Cambiar", style=discord.ButtonStyle.secondary, row=1)
    async def switch_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        pets = self.runtime.list_pets(self.owner_id)
        if len(pets) <= 1:
            await _send_ephemeral(
                interaction,
                "Solo tienes una mascota. Consigue e incuba huevos en `/shop global` o `/pet explore`.",
            )
            return
        active = self.runtime.get_active_pet(self.owner_id)
        active_id = int(active["pet_id"]) if active else None
        embed = card("Cambiar mascota activa", "Elige cuál de tus mascotas quieres activar:", color=ACCENT)
        view = PetSwitchView(
            self.runtime,
            self.owner_id,
            pets,
            active_id,
            parent_message=getattr(interaction, "message", None),
            parent_view=self,
        )
        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True, allowed_mentions=NO_MENTIONS
        )


class RenamePetModal(discord.ui.Modal, title="Renombrar mascota activa"):
    apodo = discord.ui.TextInput(
        label="Nuevo apodo (máx. 32 caracteres)",
        placeholder="Ej. Sombra, Kitsune, Pixel...",
        min_length=1,
        max_length=32,
        required=True,
    )

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        pet_id: int,
        *,
        dex_view: PetDexView | None = None,
        dex_message: discord.Message | None = None,
    ) -> None:
        super().__init__()
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.pet_id = int(pet_id)
        self.dex_view = dex_view
        self.dex_message = dex_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        clean = _sanitize_text(str(self.apodo.value or "").strip())[:32]
        if not clean:
            await _send_ephemeral(interaction, "El apodo no puede estar vacío.")
            return
        try:
            pet = self.runtime.rename_pet(self.owner_id, self.pet_id, clean)
        except (RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        if self.dex_view is not None and self.dex_message is not None:
            await _defer_safely(interaction, ephemeral=True)
            data = await build_pet_dex_payload(
                self.runtime,
                interaction.user,
                page=self.dex_view.page,
                notice=f"Mascota renombrada a **{_sanitize_text(pet['nickname'])}**.",
            )
            self.dex_view.sync_from_payload(data)
            try:
                await self.dex_message.edit(
                    embed=data["embed"],
                    attachments=[data["file"]],
                    view=self.dex_view,
                    allowed_mentions=NO_MENTIONS,
                )
            except Exception:
                pass
            await interaction.followup.send(
                f"Apodo actualizado a **{_sanitize_text(pet['nickname'])}**.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        await interaction.response.send_message(
            f"Apodo actualizado a **{_sanitize_text(pet['nickname'])}**.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


class EggIncubateSelectView(discord.ui.View):
    """Ephemeral selector when user owns multiple egg types in global inventory."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        inv_eggs: list[dict[str, Any]],
        *,
        get_user_tier: Callable[[int], str] | None = None,
        dex_view: PetDexView | None = None,
        dex_message: discord.Message | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.get_user_tier = get_user_tier
        self.dex_view = dex_view
        self.dex_message = dex_message

        options = []
        for item in inv_eggs[:25]:
            egg_type = str(item["item_id"]).removeprefix("egg_")
            edef = EGG_CATALOG.get(egg_type)
            dur = _format_remaining(edef.hatch_seconds) if edef else "?"
            options.append(
                discord.SelectOption(
                    label=f"{item['name']} (×{int(item['qty'])})"[:100],
                    value=egg_type,
                    description=f"Incubación: {dur}"[:100],
                )
            )
        self.egg_select = discord.ui.Select(placeholder="Elige qué huevo incubar", options=options)
        self.egg_select.callback = self._on_pick
        self.add_item(self.egg_select)

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        egg_type = self.egg_select.values[0]
        tier = _resolve_tier(self.get_user_tier, self.owner_id, getattr(interaction, "guild_id", None))
        try:
            egg = self.runtime.start_egg_incubation(self.owner_id, egg_type, tier=tier)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        edef = EGG_CATALOG.get(egg_type)
        ename = edef.name if edef else egg_type
        hatch_at = int(egg["hatch_at"])
        embed = card(
            "Incubación iniciada",
            f"**{ename}** (`#{egg['egg_id']}`) eclosionará <t:{hatch_at}:R>.",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=None, allowed_mentions=NO_MENTIONS)
        if self.dex_view is not None and self.dex_message is not None:
            try:
                data = await build_pet_dex_payload(
                    self.runtime,
                    interaction.user,
                    page=self.dex_view.page,
                    notice=f"Incubando **{ename}** (`#{egg['egg_id']}`).",
                )
                self.dex_view.sync_from_payload(data)
                await self.dex_message.edit(
                    embed=data["embed"],
                    attachments=[data["file"]],
                    view=self.dex_view,
                    allowed_mentions=NO_MENTIONS,
                )
            except Exception:
                pass


class PetDexView(discord.ui.View):
    """5x5 PetDex pagination, active pet selector, Rename modal and Egg incubate/hatch controls."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        payload: dict[str, Any],
        *,
        get_user_tier: Callable[[int], str] | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.get_user_tier = get_user_tier
        self.page = int(payload["page"])
        self.total_pages = int(payload["total_pages"])
        self.active_pet_id: int | None = payload["active_pet_id"]
        self.pet_select: discord.ui.Select | None = None
        self.sync_from_payload(payload)

    def sync_from_payload(self, payload: dict[str, Any]) -> None:
        self.page = int(payload["page"])
        self.total_pages = int(payload["total_pages"])
        self.active_pet_id = payload["active_pet_id"]
        self.prev_button.disabled = self.page <= 1
        self.next_button.disabled = self.page >= self.total_pages
        self.rename_button.disabled = self.active_pet_id is None

        if self.pet_select is not None:
            self.remove_item(self.pet_select)
            self.pet_select = None

        owned_pets: list[dict[str, Any]] = payload["owned_pets"]
        if owned_pets:
            options = [
                discord.SelectOption(
                    label=f"#{p['pet_id']} {_sanitize_text(p['nickname'] or p['species_name'])} (Nv.{p['level']})"[:100],
                    value=str(p["pet_id"]),
                    description=f"{p['species_name']} · {_rarity_es(p['rarity'])}"[:100],
                    default=(self.active_pet_id is not None and int(p["pet_id"]) == int(self.active_pet_id)),
                )
                for p in owned_pets[:25]
            ]
            self.pet_select = discord.ui.Select(
                placeholder="Cambiar mascota activa",
                options=options,
                row=1,
            )
            self.pet_select.callback = self._on_select_active_pet
            self.add_item(self.pet_select)

    async def _refresh(self, interaction: discord.Interaction, *, page: int | None = None, notice: str | None = None) -> None:
        await _defer_safely(interaction)
        target_page = self.page if page is None else page
        data = await build_pet_dex_payload(
            self.runtime,
            interaction.user,
            page=target_page,
            notice=notice,
        )
        self.sync_from_payload(data)
        await interaction.edit_original_response(
            embed=data["embed"],
            attachments=[data["file"]],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _on_select_active_pet(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        assert self.pet_select is not None
        pet_id = int(self.pet_select.values[0])
        try:
            pet = self.runtime.set_active_pet(self.owner_id, pet_id)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        await self._refresh(
            interaction,
            notice=f"Mascota activa cambiada a **{_sanitize_text(pet['nickname'])}**.",
        )

    @discord.ui.button(label="◀ Anterior", style=discord.ButtonStyle.secondary, row=0)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        await self._refresh(interaction, page=max(1, self.page - 1))

    @discord.ui.button(label="Siguiente ▶", style=discord.ButtonStyle.secondary, row=0)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        await self._refresh(interaction, page=min(self.total_pages, self.page + 1))

    @discord.ui.button(label="Renombrar", style=discord.ButtonStyle.secondary, row=2)
    async def rename_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        if self.active_pet_id is None:
            await _send_ephemeral(interaction, "No tienes una mascota activa para renombrar.")
            return
        modal = RenamePetModal(
            self.runtime,
            self.owner_id,
            self.active_pet_id,
            dex_view=self,
            dex_message=getattr(interaction, "message", None),
        )
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Incubar huevo", style=discord.ButtonStyle.primary, row=2)
    async def incubate_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        inv_eggs = [
            item
            for item in self.runtime.get_global_inventory(self.owner_id)
            if item.get("category") == "egg" and int(item.get("qty", 0)) > 0
        ]
        if not inv_eggs:
            await _send_ephemeral(
                interaction,
                "No tienes huevos en tu inventario. Consíguelos en `/shop global` o con `/pet explore`.",
            )
            return
        if len(inv_eggs) == 1:
            egg_type = str(inv_eggs[0]["item_id"]).removeprefix("egg_")
            tier = _resolve_tier(self.get_user_tier, self.owner_id, getattr(interaction, "guild_id", None))
            try:
                egg = self.runtime.start_egg_incubation(self.owner_id, egg_type, tier=tier)
            except RpgError as exc:
                await _send_ephemeral(interaction, str(exc))
                return
            edef = EGG_CATALOG.get(egg_type)
            ename = edef.name if edef else egg_type
            await self._refresh(interaction, notice=f"Incubación iniciada: **{ename}** (`#{egg['egg_id']}`).")
            return

        embed = card("Incubar huevo", "Elige qué huevo de tu inventario quieres poner en incubación:", color=ACCENT)
        view = EggIncubateSelectView(
            self.runtime,
            self.owner_id,
            inv_eggs,
            get_user_tier=self.get_user_tier,
            dex_view=self,
            dex_message=getattr(interaction, "message", None),
        )
        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True, allowed_mentions=NO_MENTIONS
        )

    @discord.ui.button(label="Eclosionar huevo", style=discord.ButtonStyle.success, row=2)
    async def hatch_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        ts = int(time.time())
        eggs = self.runtime.list_eggs(self.owner_id)
        if not eggs:
            await _send_ephemeral(interaction, "No tienes ningún huevo en incubación ahora mismo.")
            return
        ready = [e for e in eggs if ts >= int(e["hatch_at"])]
        if not ready:
            soonest = min(eggs, key=lambda e: int(e["hatch_at"]))
            await _send_ephemeral(
                interaction,
                f"Ningún huevo está listo todavía. El próximo eclosiona <t:{int(soonest['hatch_at'])}:R>.",
            )
            return

        tier = _resolve_tier(self.get_user_tier, self.owner_id, getattr(interaction, "guild_id", None))
        try:
            new_pet = self.runtime.hatch_egg(self.owner_id, int(ready[0]["egg_id"]), tier=tier, now=ts)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        notice = (
            f"{rpg_emoji('rpg_egg')} ¡Eclosionó **{_sanitize_text(new_pet['species_name'])}** "
            f"({_rarity_tag(new_pet['rarity'])})!\n"
            f"{_format_pet_stats_line(new_pet)}"
        )
        await self._refresh(interaction, notice=notice)


class DuelInviteView(discord.ui.View):
    """Accept / Decline duel challenge view (strictly restricted to the challenged user)."""

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        challenger_id: int,
        challenger_name: str,
        challenged_id: int,
        challenged_name: str,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.challenger_id = int(challenger_id)
        self.challenger_name = _sanitize_text(challenger_name)
        self.challenged_id = int(challenged_id)
        self.challenged_name = _sanitize_text(challenged_name)
        self.resolved = False
        self._lock = asyncio.Lock()

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    @discord.ui.button(label="Aceptar", style=discord.ButtonStyle.success)
    async def accept_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(
            interaction,
            self.challenged_id,
            denied_text="Solo el usuario desafiado puede aceptar o rechazar este duelo.",
        ):
            return
        async with self._lock:
            if self.resolved:
                await _send_ephemeral(interaction, "Este duelo ya fue resuelto.")
                return
            await _defer_safely(interaction)
            try:
                res = self.runtime.battle_pets(self.challenger_id, self.challenged_id, ranked=False)
            except RpgError as exc:
                await _send_ephemeral(interaction, str(exc))
                return
            self.resolved = True
            self._disable_all()
            await _send_progressive_battle(
                interaction,
                res,
                owner_a_name=self.challenger_name,
                owner_b_name=self.challenged_name,
                mode="duel",
                use_edit_original=True,
                view=self,
            )
            self.stop()

    @discord.ui.button(label="Rechazar", style=discord.ButtonStyle.danger)
    async def decline_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(
            interaction,
            self.challenged_id,
            denied_text="Solo el usuario desafiado puede aceptar o rechazar este duelo.",
        ):
            return
        async with self._lock:
            if self.resolved:
                await _send_ephemeral(interaction, "Este duelo ya fue resuelto.")
                return
            self.resolved = True
            self._disable_all()
            embed = card(
                "Duelo rechazado",
                f"**{self.challenged_name}** rechazó el desafío de **{self.challenger_name}**.",
                color=ACCENT,
            )
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            self.stop()


# ---------------------------------------------------------------------------
# Interactive Play / Minigame Views
# ---------------------------------------------------------------------------


def _build_fish_catch_embed(
    catch: dict[str, Any],
    *,
    notice: str | None = None,
    cooldown_ready_ts: int | None = None,
) -> discord.Embed:
    fish = catch["fish"]
    tags: list[str] = [_rarity_tag(fish.rarity)]
    if catch.get("is_new_rare"):
        tags.append(f"{rpg_emoji('rpg_trophy')} ¡NUEVO PEZ RARO!")
    elif catch.get("is_new_record"):
        tags.append(f"{rpg_emoji('rpg_trophy')} ¡NUEVO RÉCORD!")

    fish_em = rpg_emoji(fish.fish_id, fish.emoji)
    lines = [
        f"{fish_em} **{fish.name}** — {' · '.join(tags)}",
        f"**Peso:** `{_format_weight(catch['weight_g'])}` · "
        f"**Valor:** {rpg_emoji('rpg_credit')} `{catch['credit_value']:,}`",
        f"*{fish.flavor_text}*",
    ]
    bonus_sh = int(catch.get("bonus_shards", 0) or 0)
    if bonus_sh > 0:
        lines.append(f"{rpg_emoji('rpg_shard')} **Fragmentos hallados:** `+{bonus_sh}`")
    if catch.get("dropped_crate"):
        cid = str(catch["dropped_crate"])
        citem = GLOBAL_SHOP_ITEMS.get(cid)
        cname = citem.name if citem else cid
        lines.append(
            f"{rpg_emoji('rpg_crate', '🎁')} **¡Caja obtenida!** Encontraste **{cname}** "
            f"*(ábrela con `/shop use {cid}`)*"
        )
    ready_ts = cooldown_ready_ts or (int(time.time()) + FISH_CAST_COOLDOWN_SECONDS)
    lines.append(f"Próximo lance disponible <t:{ready_ts}:R>")
    if notice:
        lines.append(f"\n{_sanitize_text(notice)}")
    zname = str(catch.get("zone_name") or "Muelle Costero")
    emb = card(
        f"Pesca Global · {zname}",
        "\n".join(lines),
        color=ACCENT,
        footer=(
            f"Coste: {catch['cost_credits']} CR · Saldo: {catch['credits_after']:,} CR · "
            f"Raros: {catch['rare_unlocked_count']}/{catch['rare_total']}"
        ),
    )
    emb.set_thumbnail(url=f"https://echocore.dev/null/rpg/assets/fish/{fish.fish_id}.png")
    return emb


class FishView(discord.ui.View):
    """Fast minimalist fishing controls with Zone Selector dropdown + 5x5 rare fish showcase PNG."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        zone_id: str = "coastal_pier",
        get_user_tier: Callable[..., Any] | None = None,
        guild_id: int | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.zone_id = str(zone_id or "coastal_pier").strip().lower()
        if self.zone_id not in FISH_ZONES:
            self.zone_id = "coastal_pier"
        self.get_user_tier = get_user_tier
        self.guild_id = guild_id

        self.zone_select = discord.ui.Select(
            placeholder="Cambiar zona de pesca...",
            options=self._build_zone_options(),
            row=0,
        )
        self.zone_select.callback = self._on_select_zone
        self.add_item(self.zone_select)

    def _build_zone_options(self) -> list[discord.SelectOption]:
        opts: list[discord.SelectOption] = []
        for zid in FISH_ZONES_ORDER:
            z = FISH_ZONES[zid]
            opts.append(
                discord.SelectOption(
                    label=f"{z.name} (Nv.{z.min_level} · {z.cost_credits} CR){_zone_tier_tag(z.min_tier)}"[:100],
                    value=zid,
                    description=z.description[:100],
                    default=(zid == self.zone_id),
                )
            )
        return opts

    def _sync_zone_options(self) -> None:
        self.zone_select.options = self._build_zone_options()

    async def _on_select_zone(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        chosen = self.zone_select.values[0]
        zdef = FISH_ZONES.get(chosen)
        if zdef is None:
            return
        eff_gid = getattr(interaction, "guild_id", None) or self.guild_id
        tier = await _resolve_tier_async(self.get_user_tier, self.owner_id, eff_gid)

        if zdef.min_tier is not None and not tier_meets_minimum(tier, zdef.min_tier):
            await _send_ephemeral(
                interaction,
                f"La zona **{zdef.name}** requiere rango **[{zdef.min_tier.upper()}]** o superior.",
            )
            return
        u_row = self.runtime.storage.ensure_global_user(self.owner_id)
        if level_from_xp(int(u_row["xp"])) < zdef.min_level:
            await _send_ephemeral(
                interaction,
                f"Necesitas **nivel global {zdef.min_level}** para pescar en **{zdef.name}**.",
            )
            return

        self.zone_id = chosen
        self._sync_zone_options()
        try:
            catch = cast_fish_atomic(self.runtime, self.owner_id, zone_id=self.zone_id, tier=tier)
        except CooldownActiveError as exc:
            embed = card(
                f"Pesca Global · {zdef.name}",
                f"Zona cambiada a **{zdef.name}** ({rpg_emoji('rpg_credit')} `{zdef.cost_credits}` por lance).\n"
                f"Caña en enfriamiento: disponible {_ready_tag(exc.remaining_seconds)}.",
                color=ACCENT,
                footer=f"Pulsa Lanzar otra vez cuando termine el enfriamiento · Nivel mín. {zdef.min_level}",
            )
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = _build_fish_catch_embed(catch)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Lanzar otra vez", style=discord.ButtonStyle.primary, row=1)
    async def cast_again_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        eff_gid = getattr(interaction, "guild_id", None) or self.guild_id
        tier = await _resolve_tier_async(self.get_user_tier, self.owner_id, eff_gid)
        try:
            catch = cast_fish_atomic(self.runtime, self.owner_id, zone_id=self.zone_id, tier=tier)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"Caña en enfriamiento. Podrás lanzar {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = _build_fish_catch_embed(catch)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Vender lote", style=discord.ButtonStyle.success, row=1)
    async def sell_all_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        try:
            sold = self.runtime.fish_sell_all(self.owner_id)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = card(
            "Lote de peces vendido",
            f"Vendiste **{sold['sold_count']}** pez/peces por {rpg_emoji('rpg_credit')} **+{sold['credits_earned']:,}**.\n"
            f"**Saldo global:** {rpg_emoji('rpg_credit')} `{sold['credits_after']:,}`\n"
            f"{rpg_emoji('rpg_trophy')} *Tu colección de 24 peces raros permanece intacta en tu vitrina.*",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Vitrina 5×5", style=discord.ButtonStyle.secondary, row=1)
    async def showcase_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        await _defer_safely(interaction)
        coll = self.runtime.get_fish_collection(self.owner_id)
        entries = [
            FishTileData(
                fish_id=slot["fish_id"],
                name=slot["name"],
                emoji=slot["emoji"],
                rarity=slot["rarity"],
                unlocked=bool(slot["unlocked"]),
                best_weight_g=int(slot["best_weight_g"]),
            )
            for slot in coll["rare_dex"]
        ]
        png_bytes = await asyncio.to_thread(
            render_fish_showcase_grid,
            entries,
            username=_username(interaction.user),
            display_name=_display_name(interaction.user),
            total_rare=int(coll["total_rare"]),
        )
        file = discord.File(io.BytesIO(png_bytes), filename="fish_showcase.png")
        locked_fish = max(0, int(coll["total_rare"]) - int(coll["unlocked_count"]))
        embed = card(
            f"Vitrina de Peces Raros — {coll['unlocked_count']}/{coll['total_rare']}",
            f"{rpg_emoji('rpg_trophy')} Colección permanente de **{_display_name(interaction.user)}** "
            f"· {rpg_emoji('rpg_lock')} `{locked_fish}` pendientes.",
            color=ACCENT,
            footer="24 peces raros coleccionables · 5x5 Showcase",
        )
        embed.set_image(url="attachment://fish_showcase.png")
        await interaction.followup.send(embed=embed, file=file, allowed_mentions=NO_MENTIONS)


def _build_mine_dig_embed(
    dig: dict[str, Any],
    *,
    notice: str | None = None,
    cooldown_ready_ts: int | None = None,
) -> discord.Embed:
    ore = dig["ore"]
    pick_e = rpg_emoji("rpg_pickaxe", "⛏️")
    tags: list[str] = [_rarity_tag(ore.rarity)]
    if dig.get("is_new_rare"):
        tags.append(f"{rpg_emoji('rpg_trophy')} ¡NUEVO MINERAL RARO!")
    elif dig.get("is_new_record"):
        tags.append(f"{rpg_emoji('rpg_trophy')} ¡NUEVO RÉCORD!")

    ore_em = rpg_emoji(ore.ore_id, ore.emoji)
    lines = [
        f"{pick_e} {ore_em} **{ore.name}** — {' · '.join(tags)}",
        f"**Masa:** `{_format_weight(dig['weight_g'])}` · "
        f"**Valor:** {rpg_emoji('rpg_credit')} `{dig['credit_value']:,}`",
        f"*{ore.flavor_text}*",
    ]
    bonus_sh = int(dig.get("bonus_shards", 0) or 0)
    if bonus_sh > 0:
        lines.append(f"{rpg_emoji('rpg_shard')} **Fragmentos extraídos:** `+{bonus_sh}`")
    if dig.get("dropped_crate"):
        cid = str(dig["dropped_crate"])
        citem = GLOBAL_SHOP_ITEMS.get(cid)
        cname = citem.name if citem else cid
        lines.append(
            f"{rpg_emoji('rpg_crate', '🎁')} **¡Caja obtenida!** Desenterraste **{cname}** "
            f"*(ábrela con `/shop use {cid}`)*"
        )
    ready_ts = cooldown_ready_ts or (int(time.time()) + MINE_DIG_COOLDOWN_SECONDS)
    lines.append(f"Próxima excavación disponible <t:{ready_ts}:R>")
    if notice:
        lines.append(f"\n{_sanitize_text(notice)}")
    zname = str(dig.get("zone_name") or "Cantera Superficial")
    emb = card(
        f"Minería Global · {zname}",
        "\n".join(lines),
        color=ACCENT,
        footer=(
            f"Coste: {dig['cost_credits']} CR · Saldo: {dig['credits_after']:,} CR · "
            f"Raros: {dig['rare_unlocked_count']}/{dig['rare_total']}"
        ),
    )
    emb.set_thumbnail(url=f"https://echocore.dev/null/rpg/assets/minerals/{ore.ore_id}.png")
    return emb


class MineView(discord.ui.View):
    """Author-locked mining controls with Row 0 Zone Selector + Row 1 Dig / Batch Sell / 5x5 Showcase."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        zone_id: str = "surface_quarry",
        get_user_tier: Callable[..., Any] | None = None,
        guild_id: int | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.zone_id = str(zone_id or "surface_quarry").strip().lower()
        if self.zone_id not in MINE_ZONES:
            self.zone_id = "surface_quarry"
        self.get_user_tier = get_user_tier
        self.guild_id = guild_id

        self.zone_select = discord.ui.Select(
            placeholder="Cambiar zona de minería...",
            options=self._build_zone_options(),
            row=0,
        )
        self.zone_select.callback = self._on_select_zone
        self.add_item(self.zone_select)

    def _build_zone_options(self) -> list[discord.SelectOption]:
        opts: list[discord.SelectOption] = []
        for zid in MINE_ZONES_ORDER:
            z = MINE_ZONES[zid]
            opts.append(
                discord.SelectOption(
                    label=f"{z.name} (Nv.{z.min_level} · {z.cost_credits} CR){_zone_tier_tag(z.min_tier)}"[:100],
                    value=zid,
                    description=z.description[:100],
                    default=(zid == self.zone_id),
                )
            )
        return opts

    def _sync_zone_options(self) -> None:
        self.zone_select.options = self._build_zone_options()

    async def _on_select_zone(self, interaction: discord.Interaction) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        chosen = self.zone_select.values[0]
        zdef = MINE_ZONES.get(chosen)
        if zdef is None:
            return
        eff_gid = getattr(interaction, "guild_id", None) or self.guild_id
        tier = await _resolve_tier_async(self.get_user_tier, self.owner_id, eff_gid)

        if zdef.min_tier is not None and not tier_meets_minimum(tier, zdef.min_tier):
            await _send_ephemeral(
                interaction,
                f"La zona **{zdef.name}** requiere rango **[{zdef.min_tier.upper()}]** o superior.",
            )
            return
        u_row = self.runtime.storage.ensure_global_user(self.owner_id)
        if level_from_xp(int(u_row["xp"])) < zdef.min_level:
            await _send_ephemeral(
                interaction,
                f"Necesitas **nivel global {zdef.min_level}** para minar en **{zdef.name}**.",
            )
            return

        self.zone_id = chosen
        self._sync_zone_options()
        try:
            dig = self.runtime.mine_dig(self.owner_id, zone_id=self.zone_id, tier=tier)
        except CooldownActiveError as exc:
            pick_e = rpg_emoji("rpg_pickaxe", "⛏️")
            embed = card(
                f"Minería Global · {zdef.name}",
                f"{pick_e} Zona cambiada a **{zdef.name}** ({rpg_emoji('rpg_credit')} `{zdef.cost_credits}` por excavación).\n"
                f"Pico en enfriamiento: disponible {_ready_tag(exc.remaining_seconds)}.",
                color=ACCENT,
                footer=f"Pulsa Picar otra vez cuando termine el enfriamiento · Nivel mín. {zdef.min_level}",
            )
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = _build_mine_dig_embed(dig)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Picar otra vez", style=discord.ButtonStyle.primary, row=1)
    async def dig_again_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        eff_gid = getattr(interaction, "guild_id", None) or self.guild_id
        tier = await _resolve_tier_async(self.get_user_tier, self.owner_id, eff_gid)
        try:
            dig = self.runtime.mine_dig(self.owner_id, zone_id=self.zone_id, tier=tier)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"{rpg_emoji('rpg_pickaxe', '⛏️')} Pico en enfriamiento. Podrás picar {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = _build_mine_dig_embed(dig)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Vender lote", style=discord.ButtonStyle.success, row=1)
    async def sell_all_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        try:
            sold = self.runtime.mine_sell_all(self.owner_id)
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = card(
            "Lote de minerales vendido",
            f"Vendiste **{sold['sold_count']}** mineral(es) por {rpg_emoji('rpg_credit')} **+{sold['credits_earned']:,}**.\n"
            f"**Saldo global:** {rpg_emoji('rpg_credit')} `{sold['credits_after']:,}`\n"
            f"{rpg_emoji('rpg_trophy')} *Tu colección de 24 minerales y gemas raras permanece intacta en tu vitrina.*",
            color=ACCENT,
        )
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Vitrina 5×5", style=discord.ButtonStyle.secondary, row=1)
    async def showcase_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        await _defer_safely(interaction)
        coll = self.runtime.get_mine_collection(self.owner_id)
        entries = [
            MineralTileData(
                ore_id=slot["ore_id"],
                name=slot["name"],
                emoji=slot["emoji"],
                rarity=slot["rarity"],
                unlocked=bool(slot["unlocked"]),
                best_weight_g=int(slot["best_weight_g"]),
            )
            for slot in coll["rare_dex"]
        ]
        png_bytes = await asyncio.to_thread(
            render_mineral_showcase_grid,
            entries,
            username=_username(interaction.user),
            display_name=_display_name(interaction.user),
            total_rare=int(coll["total_rare"]),
        )
        file = discord.File(io.BytesIO(png_bytes), filename="mineral_showcase.png")
        locked_ores = max(0, int(coll["total_rare"]) - int(coll["unlocked_count"]))
        embed = card(
            f"Vitrina de Minerales Raros — {coll['unlocked_count']}/{coll['total_rare']}",
            f"{rpg_emoji('rpg_trophy')} Bóveda mineral permanente de **{_display_name(interaction.user)}** "
            f"· {rpg_emoji('rpg_lock')} `{locked_ores}` pendientes.",
            color=ACCENT,
            footer="24 minerales y gemas raras coleccionables · 5x5 Showcase",
        )
        embed.set_image(url="attachment://mineral_showcase.png")
        await interaction.followup.send(embed=embed, file=file, allowed_mentions=NO_MENTIONS)


def _build_slots_embed(bet: int, spin: dict[str, Any], settled: dict[str, Any]) -> discord.Embed:
    r0, r1, r2 = spin["reels"]
    net = int(settled["net"])
    sign = "+" if net > 0 else ""
    table_items = " · ".join(f"{rpg_emoji(k)}×{m}" for k, _, m in SLOTS_SYMBOLS)
    desc = (
        f"▸  {r0}  ┃  {r1}  ┃  {r2}  ◂\n\n"
        f"**Resultado:** {spin['outcome']}\n"
        f"**Apuesta:** {_format_amount_rich(bet, settled)} · "
        f"**Premio:** {_format_amount_rich(settled['payout'], settled)} "
        f"(`{sign}{net:,}`)\n"
        f"**Saldo:** {_format_amount_rich(settled['balance_after'], settled)}\n"
        f"3x: {table_items} | Par: ×{SLOTS_PAIR_MULTIPLIER:g}"
    )
    return card("Slots", desc, color=ACCENT, footer=_scope_footer(settled))


class SlotsView(discord.ui.View):
    """Replay button for instant minimalist /play slots."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        bet: int,
        guild_id: int | None,
        *,
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.bet = int(bet)
        self.guild_id = guild_id

    @discord.ui.button(label="Girar otra vez", style=discord.ButtonStyle.primary)
    async def spin_again_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        try:
            with self.runtime.active_game_lock(self.owner_id, "slots"):
                spin = spin_slots(self.bet)
                settled = self.runtime.casino_settle_game(
                    self.owner_id,
                    self.bet,
                    spin["payout"],
                    guild_id=self.guild_id,
                    game_name="slots",
                )
        except ActiveGameLockError as exc:
            await _send_ephemeral(interaction, _format_lock_error(exc))
            return
        except (InsufficientFundsError, LimitReachedError, RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return
        embed = _build_slots_embed(self.bet, spin, settled)
        await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)


def _build_roulette_lobby_embed(
    entries: dict[int, dict[str, Any]],
    *,
    spin_at_unix: int,
    scope: str,
    currency_symbol: str,
) -> discord.Embed:
    meta = {"scope": scope, "currency_symbol": currency_symbol}
    total_pot = sum(int(e["bet"]) for e in entries.values())
    lines = [
        f"La ruleta gira <t:{int(spin_at_unix)}:R> · Pulsa **Unirse / Apostar** o usa `/play roulette` para entrar en esta tirada.",
        f"**Jugadores:** `{len(entries)}/{ROULETTE_MAX_PLAYERS}` · **Bote:** {_format_amount_rich(total_pot, meta)}",
        "",
    ]
    for e in entries.values():
        name = _sanitize_text(str(e["display_name"]))[:32]
        lines.append(
            f"• **{name}** — {_format_amount_rich(int(e['bet']), meta)} → {e['choice_label']}"
        )
    footer = f"{_scope_footer(meta)} · Apuestas abiertas (30s)"
    return card("Ruleta · Mesa abierta", "\n".join(lines), color=ACCENT, footer=footer)


def _build_roulette_result_embed(
    landed: int,
    color: str,
    results: list[dict[str, Any]],
    *,
    scope: str,
    currency_symbol: str,
) -> discord.Embed:
    meta = {"scope": scope, "currency_symbol": currency_symbol}
    badge = {"red": "🔴 Rojo", "black": "⚫ Negro", "green": "🟢 Verde"}[color]
    total_pot = sum(int(r["bet"]) for r in results)
    winners_count = sum(1 for r in results if r["won"])
    lines = [
        f"**Bola:** `{landed}` {badge}",
        f"**Jugadores:** `{len(results)}` · **Ganadores:** `{winners_count}` · **Bote:** {_format_amount_rich(total_pot, meta)}",
        "",
    ]
    for r in results:
        name = _sanitize_text(str(r["display_name"]))[:32]
        net = int(r["net"])
        sign = "+" if net > 0 else ""
        icon = rpg_emoji("rpg_trophy") if r["won"] else "•"
        status = "¡Ganó!" if r["won"] else "Perdió"
        lines.append(
            f"{icon} **{name}** ({r['choice_label']}) — **{status}** "
            f"(`{sign}{net:,}` · Saldo: {_format_amount_rich(int(r['balance_after']), meta)})"
        )
    return card("Ruleta · Resultado", "\n".join(lines), color=ACCENT, footer=_scope_footer(meta))


class RouletteJoinModal(discord.ui.Modal, title="Unirse a la Ruleta"):
    """Modal para que otros usuarios apuesten en la misma mesa de ruleta."""

    apuesta_input = discord.ui.TextInput(
        label="Apuesta (1 - 100000)",
        placeholder="Ej: 100",
        max_length=7,
        required=True,
    )
    eleccion_input = discord.ui.TextInput(
        label="Elección",
        placeholder="rojo, negro, verde, par, impar, 1-18, 19-36 o 0-36",
        max_length=24,
        required=True,
    )

    def __init__(self, table_view: RouletteView) -> None:
        super().__init__()
        self.table_view = table_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_bet = str(self.apuesta_input.value or "").strip()
        if not raw_bet.isdigit():
            await _send_ephemeral(interaction, "La apuesta debe ser un número entero entre `1` y `100000`.")
            return
        bet = int(raw_bet)
        if bet < 1 or bet > 100000:
            await _send_ephemeral(interaction, "La apuesta debe estar entre `1` y `100000`.")
            return
        parsed = parse_roulette_choice(str(self.eleccion_input.value or ""))
        if parsed is None:
            await _send_ephemeral(
                interaction,
                "Elección inválida. Usa: `rojo`, `negro`, `verde`/`0`, `par`, `impar`, `1-18`, `19-36` o un número `0-36`.",
            )
            return
        await self.table_view.join_player(interaction, bet=bet, parsed=parsed)


class RouletteView(discord.ui.View):
    """Mesa multijugador de `/play roulette` con cuenta atrás de 30s y botón Unirse."""

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        host_id: int,
        channel_key: int,
        guild_id: int | None,
        scope: str,
        currency_symbol: str,
        initial_entry: dict[str, Any],
        active_tables: dict[int, RouletteView],
        wait_seconds: float | None = None,
        rng: random.Random | None = None,
    ) -> None:
        wait = float(ROULETTE_WAIT_SECONDS if wait_seconds is None else wait_seconds)
        super().__init__(timeout=max(60.0, wait + 30.0))
        self.runtime = runtime
        self.host_id = int(host_id)
        self.owner_id = int(host_id)
        self.channel_key = int(channel_key)
        self.guild_id = guild_id
        self.scope = scope
        self.currency_symbol = currency_symbol
        self.active_tables = active_tables
        self.wait_seconds = max(0.01, wait)
        self.spin_at = time.time() + self.wait_seconds
        self.rng = rng
        self.entries: dict[int, dict[str, Any]] = {int(initial_entry["user_id"]): dict(initial_entry)}
        self.finished = False
        self.results: list[dict[str, Any]] = []
        self.landed: int | None = None
        self.message: Any = None
        self._spin_lock = asyncio.Lock()
        self._timer_task: asyncio.Task[None] | None = None

    def build_lobby_embed(self) -> discord.Embed:
        return _build_roulette_lobby_embed(
            self.entries,
            spin_at_unix=int(math.ceil(self.spin_at)),
            scope=self.scope,
            currency_symbol=self.currency_symbol,
        )

    def start_countdown(self) -> asyncio.Task[None]:
        if self._timer_task is None or self._timer_task.done():
            self._timer_task = asyncio.create_task(self._countdown_loop())
        return self._timer_task

    async def _countdown_loop(self) -> None:
        try:
            await asyncio.sleep(self.wait_seconds)
            await self.spin_and_settle()
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("roulette_countdown_spin_failed channel_key=%s", self.channel_key)
            await self._emergency_release()

    async def _emergency_release(self) -> None:
        if self.active_tables.get(self.channel_key) is self:
            self.active_tables.pop(self.channel_key, None)
        for uid in list(self.entries.keys()):
            self.runtime.release_game_lock(uid, "roulette")

    def place_bet_for_player(
        self,
        *,
        user_id: int,
        display_name: str,
        bet: int,
        choice_kind: str,
        choice_target: Any,
        choice_label: str,
    ) -> dict[str, Any]:
        uid = int(user_id)
        if self.finished:
            raise RpgError("Esta mesa de ruleta ya terminó. Abre una nueva con `/play roulette`.")
        if uid in self.entries:
            raise RpgError("Ya tienes una apuesta activa en esta mesa de ruleta.")
        if len(self.entries) >= ROULETTE_MAX_PLAYERS:
            raise LimitReachedError(
                f"La mesa está llena (máximo {ROULETTE_MAX_PLAYERS} jugadores por tirada)."
            )

        lock_ttl = max(90, int(self.wait_seconds) + 60)
        if not self.runtime.acquire_game_lock(uid, "roulette", ttl_seconds=lock_ttl):
            active = self.runtime.get_active_game(uid) or "casino"
            raise ActiveGameLockError(active)

        try:
            with self.runtime.storage.transaction():
                if self.scope == "local":
                    if self.guild_id is None or not int(
                        self.runtime.get_guild_settings(self.guild_id)["enabled"]
                    ):
                        raise GuildEconomyDisabledError()
                    placed = self.runtime.casino_place_bet(
                        uid,
                        bet,
                        guild_id=self.guild_id,
                        game_name="roulette",
                    )
                else:
                    placed = self.runtime.casino_place_bet(
                        uid,
                        bet,
                        guild_id=None,
                        game_name="roulette",
                    )
        except Exception:
            self.runtime.release_game_lock(uid, "roulette")
            raise

        self.entries[uid] = {
            "user_id": uid,
            "display_name": display_name,
            "bet": int(bet),
            "choice_kind": choice_kind,
            "choice_target": choice_target,
            "choice_label": choice_label,
        }
        return placed

    async def join_player(
        self,
        interaction: discord.Interaction,
        *,
        bet: int,
        parsed: tuple[str, Any, str],
    ) -> None:
        choice_kind, choice_target, choice_label = parsed
        uid = int(interaction.user.id)
        display_name = getattr(interaction.user, "display_name", None) or getattr(
            interaction.user, "name", f"Usuario {uid}"
        )
        try:
            placed = self.place_bet_for_player(
                user_id=uid,
                display_name=str(display_name),
                bet=bet,
                choice_kind=choice_kind,
                choice_target=choice_target,
                choice_label=choice_label,
            )
        except ActiveGameLockError as exc:
            await _send_ephemeral(interaction, _format_lock_error(exc))
            return
        except (GuildEconomyDisabledError, InsufficientFundsError, LimitReachedError, RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        # Refresh the live lobby message so everyone sees the new player immediately
        if self.message is not None and not self.finished:
            try:
                await self.message.edit(
                    embed=self.build_lobby_embed(),
                    view=self,
                    allowed_mentions=NO_MENTIONS,
                )
            except Exception:
                pass

        meta = {"scope": self.scope, "currency_symbol": self.currency_symbol}
        await _send_ephemeral(
            interaction,
            f"¡Te uniste a la ruleta! Apostaste {_format_amount_rich(bet, meta)} a **{choice_label}** "
            f"(saldo: {_format_amount_rich(int(placed['balance_after']), meta)}). "
            f"La bola gira <t:{int(math.ceil(self.spin_at))}:R>.",
        )

    async def spin_and_settle(
        self,
        *,
        interaction: discord.Interaction | None = None,
        rng: random.Random | None = None,
    ) -> list[dict[str, Any]] | None:
        async with self._spin_lock:
            if self.finished:
                return None
            self.finished = True
            if self.active_tables.get(self.channel_key) is self:
                self.active_tables.pop(self.channel_key, None)

            cur_task = asyncio.current_task()
            if self._timer_task is not None and not self._timer_task.done() and self._timer_task is not cur_task:
                self._timer_task.cancel()

            r = rng or self.rng or random.Random()
            landed = r.randint(0, 36)
            color = roulette_color(landed)
            self.landed = landed

            results: list[dict[str, Any]] = []
            try:
                for uid, entry in self.entries.items():
                    ev = evaluate_roulette_for_number(
                        landed,
                        int(entry["bet"]),
                        entry["choice_kind"],
                        entry["choice_target"],
                    )
                    paid = self.runtime.casino_payout(
                        uid,
                        int(ev["payout"]),
                        scope=self.scope,
                        guild_id=self.guild_id if self.scope == "local" else None,
                    )
                    results.append(
                        {
                            "user_id": uid,
                            "display_name": entry["display_name"],
                            "bet": int(entry["bet"]),
                            "choice_label": entry["choice_label"],
                            "won": bool(ev["won"]),
                            "payout": int(ev["payout"]),
                            "net": int(ev["payout"]) - int(entry["bet"]),
                            "balance_after": int(paid["balance_after"]),
                        }
                    )
            finally:
                for uid in list(self.entries.keys()):
                    self.runtime.release_game_lock(uid, "roulette")

            self.results = results
            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            self.stop()

            embed = _build_roulette_result_embed(
                landed,
                color,
                results,
                scope=self.scope,
                currency_symbol=self.currency_symbol,
            )
            if interaction is not None:
                try:
                    await interaction.response.edit_message(
                        embed=embed, view=self, allowed_mentions=NO_MENTIONS
                    )
                    return results
                except Exception:
                    pass
            if self.message is not None:
                try:
                    await self.message.edit(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
                except Exception:
                    pass
            return results

    @discord.ui.button(label="Unirse / Apostar", style=discord.ButtonStyle.primary)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.finished:
            await _send_ephemeral(interaction, "Esta mesa de ruleta ya giró. Abre otra con `/play roulette`.")
            return
        uid = int(interaction.user.id)
        if uid in self.entries:
            await _send_ephemeral(interaction, "Ya tienes una apuesta en esta mesa. Espera a que gire la ruleta.")
            return
        if len(self.entries) >= ROULETTE_MAX_PLAYERS:
            await _send_ephemeral(
                interaction,
                f"La mesa está llena (máximo {ROULETTE_MAX_PLAYERS} jugadores).",
            )
            return
        await interaction.response.send_modal(RouletteJoinModal(self))

    @discord.ui.button(label="Girar ahora", style=discord.ButtonStyle.secondary)
    async def spin_now_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.host_id):
            return
        if self.finished:
            await _send_ephemeral(interaction, "Esta mesa ya terminó.")
            return
        await self.spin_and_settle(interaction=interaction)

    async def on_timeout(self) -> None:
        if not self.finished:
            await self.spin_and_settle()


class BlackjackView(discord.ui.View):
    """Interactive Blackjack hand guarded by `active_game_lock` (Pedir/Plantarse/Doblar)."""

    def __init__(
        self,
        runtime: RpgRuntime,
        owner_id: int,
        *,
        bet: int,
        scope: str,
        guild_id: int | None,
        currency_symbol: str,
        deck: list[tuple[str, str]],
        player_hand: list[tuple[str, str]],
        dealer_hand: list[tuple[str, str]],
        balance_after_bet: int,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.runtime = runtime
        self.owner_id = int(owner_id)
        self.base_bet = int(bet)
        self.total_bet = int(bet)
        self.scope = scope
        self.guild_id = guild_id
        self.currency_symbol = currency_symbol
        self.deck = deck
        self.player_hand = player_hand
        self.dealer_hand = dealer_hand
        self.balance_after = int(balance_after_bet)
        self.finished = False
        self.message: discord.Message | None = None
        self._lock = asyncio.Lock()

    def _fmt_meta(self) -> dict[str, Any]:
        return {"scope": self.scope, "currency_symbol": self.currency_symbol}

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    def build_embed(self, *, status: str | None = None, reveal_dealer: bool = False, payout: int | None = None) -> discord.Embed:
        p_val, _ = blackjack_hand_value(self.player_hand)
        if reveal_dealer:
            d_val, _ = blackjack_hand_value(self.dealer_hand)
            dealer_line = f"**Crupier ({d_val}):** {format_blackjack_hand(self.dealer_hand)}"
        else:
            d_up, _ = blackjack_hand_value([self.dealer_hand[0]])
            dealer_line = f"**Crupier ({d_up} + ?):** {format_blackjack_hand(self.dealer_hand, hide_second=True)}"

        meta = self._fmt_meta()
        lines = [
            f"**Tu mano ({p_val}):** {format_blackjack_hand(self.player_hand)}",
            dealer_line,
            f"**Apuesta total:** {_format_amount_rich(self.total_bet, meta)}",
        ]
        if status:
            lines.append(f"\n**Resultado:** {status}")
        if payout is not None:
            net = int(payout) - self.total_bet
            sign = "+" if net > 0 else ""
            lines.append(
                f"**Premio:** {_format_amount_rich(payout, meta)} (`{sign}{net:,}`) · "
                f"**Saldo:** {_format_amount_rich(self.balance_after, meta)}"
            )
        else:
            lines.append(f"**Saldo disponible:** {_format_amount_rich(self.balance_after, meta)}")
        return card("Blackjack", "\n".join(lines), color=ACCENT, footer=_scope_footer(meta))

    def _finish_and_release(self, payout: int) -> None:
        """Atomically pays out (if >0), marks hand finished, and ALWAYS releases the game lock."""
        try:
            if payout > 0:
                paid = self.runtime.casino_payout(
                    self.owner_id,
                    payout,
                    scope=self.scope,
                    guild_id=self.guild_id,
                )
                self.balance_after = int(paid["balance_after"])
        finally:
            self.finished = True
            self._disable_all()
            self.runtime.release_game_lock(self.owner_id, "blackjack")

    def _resolve_dealer_and_settle(self) -> tuple[str, int]:
        """Dealer draws to >= 17 (stands on 17), evaluates winner, settles and releases lock."""
        try:
            p_val, _ = blackjack_hand_value(self.player_hand)
            if p_val > 21:
                self._finish_and_release(0)
                return ("Te pasaste de 21 (Bust).", 0)

            while blackjack_hand_value(self.dealer_hand)[0] < 17 and self.deck:
                self.dealer_hand.append(self.deck.pop())
            d_val, _ = blackjack_hand_value(self.dealer_hand)

            if d_val > 21:
                payout = self.total_bet * 2
                status = f"El crupier se pasó ({d_val}). ¡Ganaste!"
            elif p_val > d_val:
                payout = self.total_bet * 2
                status = f"¡Ganaste ({p_val} contra {d_val})!"
            elif p_val == d_val:
                payout = self.total_bet
                status = f"Empate ({p_val} contra {d_val}). Apuesta devuelta."
            else:
                payout = 0
                status = f"Gana el crupier ({d_val} contra {p_val})."

            self._finish_and_release(payout)
            return status, payout
        except BaseException:
            self.finished = True
            self._disable_all()
            self.runtime.release_game_lock(self.owner_id, "blackjack")
            raise

    @discord.ui.button(label="Pedir", style=discord.ButtonStyle.primary)
    async def hit_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        async with self._lock:
            if self.finished:
                await _send_ephemeral(interaction, "Esta mano ya terminó.")
                return
            try:
                self.player_hand.append(self.deck.pop())
                self.double_button.disabled = True
                p_val, _ = blackjack_hand_value(self.player_hand)
                if p_val > 21:
                    self._finish_and_release(0)
                    embed = self.build_embed(status="Te pasaste de 21 (Bust).", reveal_dealer=True, payout=0)
                    await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
                    self.stop()
                    return
                if p_val == 21:
                    status, payout = self._resolve_dealer_and_settle()
                    embed = self.build_embed(status=status, reveal_dealer=True, payout=payout)
                    await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
                    self.stop()
                    return
                embed = self.build_embed()
                await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            except Exception:
                if not self.finished:
                    self.finished = True
                    self._disable_all()
                    self.runtime.release_game_lock(self.owner_id, "blackjack")
                    self.stop()
                raise

    @discord.ui.button(label="Plantarse", style=discord.ButtonStyle.secondary)
    async def stand_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        async with self._lock:
            if self.finished:
                await _send_ephemeral(interaction, "Esta mano ya terminó.")
                return
            status, payout = self._resolve_dealer_and_settle()
            embed = self.build_embed(status=status, reveal_dealer=True, payout=payout)
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            self.stop()

    @discord.ui.button(label="Doblar", style=discord.ButtonStyle.success)
    async def double_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _check_owner(interaction, self.owner_id):
            return
        async with self._lock:
            if self.finished:
                await _send_ephemeral(interaction, "Esta mano ya terminó.")
                return
            if len(self.player_hand) != 2:
                await _send_ephemeral(interaction, "Solo puedes doblar con tus 2 cartas iniciales.")
                return
            try:
                with self.runtime.storage.transaction():
                    if self.scope == "local":
                        if self.guild_id is None or not int(
                            self.runtime.get_guild_settings(self.guild_id)["enabled"]
                        ):
                            raise GuildEconomyDisabledError()
                    extra = self.runtime.casino_place_bet(
                        self.owner_id,
                        self.base_bet,
                        guild_id=self.guild_id if self.scope == "local" else None,
                        game_name="blackjack",
                    )
            except (GuildEconomyDisabledError, InsufficientFundsError, LimitReachedError, RpgError) as exc:
                await _send_ephemeral(interaction, str(exc))
                return

            self.total_bet += self.base_bet
            self.balance_after = int(extra["balance_after"])
            self.player_hand.append(self.deck.pop())
            status, payout = self._resolve_dealer_and_settle()
            embed = self.build_embed(status=f"(Doblado) {status}", reveal_dealer=True, payout=payout)
            await interaction.response.edit_message(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            self.stop()

    async def on_timeout(self) -> None:
        try:
            async with self._lock:
                if self.finished:
                    return
                self.finished = True
                self._disable_all()
        finally:
            self.runtime.release_game_lock(self.owner_id, "blackjack")

        if self.message is not None:
            try:
                embed = self.build_embed(
                    status="Tiempo agotado. Partida cerrada.",
                    reveal_dealer=True,
                    payout=0,
                )
                await self.message.edit(embed=embed, view=self, allowed_mentions=NO_MENTIONS)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Slash Command Groups: /pet (PetGroup) & /play (PlayGroup)
# ---------------------------------------------------------------------------


async def _check_rpg_not_banned(runtime: RpgRuntime, interaction: discord.Interaction) -> bool:
    uid = int(interaction.user.id)
    ban = runtime.get_rpg_ban(uid)
    if ban is None:
        return True
    reason = str(ban.get("reason") or "").strip() or "Sin motivo especificado."
    await _send_ephemeral(
        interaction,
        f"{rpg_emoji('rpg_lock')} Estás baneado del sistema RPG global de Null.\n**Motivo:** {reason}",
    )
    return False


class PetGroup(app_commands.Group):
    """Grupo global `/pet`: Mini-RPG de mascotas, PetDex, exploración y PvP."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_rpg_not_banned(self.runtime, interaction)

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        get_user_tier: Callable[[int], str] | None = None,
    ) -> None:
        super().__init__(
            name="pet",
            description="Mini-RPG global de mascotas: cuidado, PetDex, exploración y arena PvP.",
        )
        self.runtime = runtime
        self.get_user_tier = get_user_tier

    @app_commands.command(name="panel", description="Abre la tarjeta interactiva de tu mascota activa.")
    async def panel(self, interaction: discord.Interaction) -> None:
        uid = int(interaction.user.id)
        pet = _ensure_active_pet(self.runtime, uid)
        if pet is None:
            embed = card(
                "¡Bienvenido al sistema de mascotas!",
                "Aún no tienes ninguna mascota.\n"
                "Elige una especie inicial o pulsa **Adoptar mascota inicial** para recibir tu compañera gratis.",
                color=ACCENT,
            )
            view = StarterAdoptView(self.runtime, uid, get_user_tier=self.get_user_tier)
            await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            return

        await _defer_safely(interaction)
        payload = await build_pet_card_payload(self.runtime, interaction.user)
        assert payload is not None
        embed, file, _ = payload
        view = PetPanelView(self.runtime, uid, get_user_tier=self.get_user_tier)
        await interaction.followup.send(embed=embed, file=file, view=view, allowed_mentions=NO_MENTIONS)

    @app_commands.command(name="dex", description="Muestra tu PetDex 5x5, tus huevos y gestiona tus mascotas.")
    @app_commands.describe(pagina="Página del PetDex (25 especies por página)")
    async def dex(
        self,
        interaction: discord.Interaction,
        pagina: app_commands.Range[int, 1, 10] = 1,
    ) -> None:
        uid = int(interaction.user.id)
        await _defer_safely(interaction)
        data = await build_pet_dex_payload(self.runtime, interaction.user, page=pagina)
        view = PetDexView(self.runtime, uid, data, get_user_tier=self.get_user_tier)
        await interaction.followup.send(
            embed=data["embed"],
            file=data["file"],
            view=view,
            allowed_mentions=NO_MENTIONS,
        )

    @app_commands.command(name="train", description="Asigna puntos libres a una estadística de tu mascota activa.")
    @app_commands.describe(
        stat="Estadística a mejorar (ATK, DEF, CAZA o RES)",
        puntos="Cantidad de puntos a asignar (por defecto 1)",
    )
    @app_commands.choices(stat=STAT_CHOICES)
    async def train(
        self,
        interaction: discord.Interaction,
        stat: str,
        puntos: app_commands.Range[int, 1, 100] = 1,
    ) -> None:
        uid = int(interaction.user.id)
        try:
            pet = self.runtime.train_pet_stat(uid, None, stat, puntos)
        except (RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = card(
            "Entrenamiento completado",
            f"{_stat_icon(stat)} **{_sanitize_text(pet['nickname'])}** ganó **+{puntos} {STAT_LABELS.get(stat, stat.upper())}**.\n"
            f"{_format_pet_stats_line(pet)}\n"
            f"**Puntos disponibles:** `{pet['stat_points']}`",
            color=ACCENT,
        )
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)

    @app_commands.command(
        name="untrain",
        description="Retira puntos entrenados de una estadística (150 CR/pt; -50% Basic, Gratis Premium+).",
    )
    @app_commands.describe(
        stat="Estadística a reducir (ATK, DEF, CAZA o RES)",
        puntos="Cantidad de puntos a retirar (por defecto 1)",
    )
    @app_commands.choices(stat=STAT_CHOICES)
    async def untrain(
        self,
        interaction: discord.Interaction,
        stat: str,
        puntos: app_commands.Range[int, 1, 100] = 1,
    ) -> None:
        uid = int(interaction.user.id)
        tier = await _resolve_tier_async(
            self.get_user_tier,
            uid,
            getattr(interaction, "guild_id", None),
        )
        perks = get_tier_perks(tier)
        total_cost = perks.untrain_cost_per_point * int(puntos)
        try:
            pet = self.runtime.untrain_pet_stat(uid, None, stat, puntos, tier=tier)
        except (RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        if perks.untrain_cost_per_point == 0:
            cost_str = f"**Gratis** (`{perks.tier.upper()}`)"
            footer_str = f"Reentrenamiento gratuito ({perks.tier.upper()})"
        elif perks.untrain_cost_per_point < 150:
            cost_str = f"{rpg_emoji('rpg_credit')} `{total_cost:,}` *(-50% `{perks.tier.upper()}`)*"
            footer_str = f"Coste con descuento -50% ({perks.tier.upper()}): {perks.untrain_cost_per_point} CR/pt"
        else:
            cost_str = f"{rpg_emoji('rpg_credit')} `{total_cost:,}`"
            footer_str = f"Coste: {perks.untrain_cost_per_point} CR/pt (-50% en Basic · Gratis en Premium+)"

        embed = card(
            "Reentrenamiento completado",
            f"{_stat_icon(stat)} Se retiraron **-{puntos} {STAT_LABELS.get(stat, stat.upper())}** de **{_sanitize_text(pet['nickname'])}**.\n"
            f"{_format_pet_stats_line(pet)}\n"
            f"**Puntos disponibles:** `{pet['stat_points']}` · Coste: {cost_str}",
            color=ACCENT,
            footer=footer_str,
        )
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)

    @app_commands.command(
        name="estilo",
        description="Personaliza la variante visual o foto propia de tu mascota activa ([PREMIUM]+ o vista previa).",
    )
    @app_commands.describe(
        variante="Variante visual cosmética (normal, monocroma, invertida o shiny)",
        avatar="Foto personalizada PNG/JPG/WEBP <= 5 MB ([PREMIUM]+ o vista previa gratis)",
        quitar_avatar="Restaurar el sprite pixel-art original de tu mascota",
        vista_previa="Previsualiza en privado cómo luciría tu mascota sin guardar cambios",
    )
    async def estilo(
        self,
        interaction: discord.Interaction,
        variante: Literal["normal", "monocroma", "invertida", "shiny"] | None = None,
        avatar: discord.Attachment | None = None,
        quitar_avatar: bool = False,
        vista_previa: bool = False,
    ) -> None:
        uid = int(interaction.user.id)
        pet = _ensure_active_pet(self.runtime, uid)
        if pet is None:
            await _send_ephemeral(
                interaction,
                "Aún no tienes ninguna mascota activa. Usa `/pet panel` para adoptar tu compañera inicial gratis.",
            )
            return

        tier = await _resolve_tier_async(
            self.get_user_tier,
            uid,
            getattr(interaction, "guild_id", None),
        )
        perks = get_tier_perks(tier)
        cur_var = str(pet.get("visual_variant") or "normal")
        has_custom_av = bool(str(pet.get("custom_avatar_path") or "").strip())

        if variante is None and avatar is None and not quitar_avatar and not vista_previa:
            av_txt = "Foto personalizada activa" if has_custom_av else "Sprite pixel-art original"
            embed = card(
                f"Estilo de Mascota · {_sanitize_text(pet['nickname'])}",
                f"• Variante visual: **{VARIANT_LABELS_ES.get(cur_var, cur_var)}**\n"
                f"• Apariencia: **{av_txt}**\n\n"
                "*Prueba cualquier variante (`monocroma`, `invertida`, `shiny`) o sube un `avatar` para ver una vista previa al instante.*",
                color=ACCENT,
                footer="100% cosmético · Cero impacto en estadísticas PvP",
            )
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_MENTIONS)
            return

        uploaded_png: bytes | None = None
        if avatar is not None:
            await _defer_safely(interaction, ephemeral=True)
            uploaded_png, err_msg = await _validate_and_moderate_pet_upload(interaction, avatar)
            if err_msg is not None or uploaded_png is None:
                await _send_ephemeral(interaction, err_msg or "No se pudo validar la imagen adjunta.")
                return

        target_var = str(variante or cur_var).strip().lower() or "normal"
        needs_premium = (
            (variante is not None and target_var != "normal") or uploaded_png is not None
        ) and not perks.allow_custom_bg_and_pet_variant

        if vista_previa or needs_premium:
            await _defer_safely(interaction, ephemeral=True)
            watermark = "VISTA PREVIA · [PREMIUM]"
            if needs_premium:
                note = (
                    f"Así luciría **{_sanitize_text(pet['nickname'])}** con la variante "
                    f"**{VARIANT_LABELS_ES.get(target_var, target_var)}**.\n"
                    "Las variantes visuales y avatares propios están incluidos con **[PREMIUM]** "
                    "*(100% cosmético, sin alterar sus estadísticas PvP)*."
                )
            else:
                note = (
                    f"Vista previa de **{_sanitize_text(pet['nickname'])}** "
                    f"({VARIANT_LABELS_ES.get(target_var, target_var)}).\n"
                    "Ejecuta `/pet estilo` sin `vista_previa` para aplicar este estilo."
                )

            payload = await build_pet_card_payload(
                self.runtime,
                interaction.user,
                pet_override=pet,
                notice=note,
                override_variant=target_var,
                override_sprite_bytes=uploaded_png,
                clear_custom_avatar=bool(quitar_avatar or uploaded_png is not None),
                preview_watermark=watermark,
            )
            assert payload is not None
            p_embed, p_file, _ = payload
            p_embed.title = f"Vista Previa · {_sanitize_text(pet['nickname'])}"
            p_embed.set_footer(text="Vista previa efímera · Tu mascota no ha sido modificada")
            await interaction.followup.send(
                embed=p_embed,
                file=p_file,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        await _defer_safely(interaction)
        vis_kwargs: dict[str, Any] = {"tier": tier}
        if variante is not None:
            vis_kwargs["variant"] = target_var

        pet_dir = _resolve_data_dir(interaction, self.runtime) / "rpg_custom_pets"
        pid = int(pet["pet_id"])
        target_av_file = pet_dir / f"{pid}.png"
        if uploaded_png is not None:
            pet_dir.mkdir(parents=True, exist_ok=True)
            target_av_file.write_bytes(uploaded_png)
            vis_kwargs["custom_avatar_path"] = str(target_av_file)
        elif quitar_avatar:
            try:
                if target_av_file.is_file():
                    target_av_file.unlink()
            except OSError:
                pass
            vis_kwargs["custom_avatar_path"] = ""

        try:
            updated_pet = self.runtime.set_pet_visual(uid, pid, **vis_kwargs)
        except (RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        final_var = str(updated_pet.get("visual_variant") or "normal")
        notice = f"Estilo actualizado: variante **{VARIANT_LABELS_ES.get(final_var, final_var)}**."
        payload = await build_pet_card_payload(
            self.runtime,
            interaction.user,
            pet_override=updated_pet,
            notice=notice,
        )
        assert payload is not None
        embed, file, _ = payload
        await interaction.followup.send(embed=embed, file=file, allowed_mentions=NO_MENTIONS)

    @app_commands.command(name="explore", description="Envía tus mascotas a explorar 9 zonas (incl. galácticas) o recoge botín.")
    @app_commands.describe(zona="Zona de exploración opcional (vacío = ver expediciones activas o elegir zona)")
    @app_commands.choices(zona=EXPLORE_ZONE_CHOICES)
    async def explore(
        self,
        interaction: discord.Interaction,
        zona: str | None = None,
    ) -> None:
        uid = int(interaction.user.id)
        ts = int(time.time())
        tier = await _resolve_tier_async(
            self.get_user_tier,
            uid,
            getattr(interaction, "guild_id", None),
        )
        perks = get_tier_perks(tier)
        active_exps = self.runtime.list_active_explorations(uid)

        if zona is not None and len(active_exps) < perks.max_concurrent_explorations:
            chosen_pet, _avail = _pick_available_pet_for_explore(self.runtime, uid, active_exps)
            target_pid = int(chosen_pet["pet_id"]) if chosen_pet is not None else None
            try:
                exp = self.runtime.start_pet_exploration(
                    uid,
                    zona,
                    target_pid,
                    tier=tier,
                    notify_channel_id=int(getattr(interaction, "channel_id", 0) or 0),
                    now=ts,
                )
            except CooldownActiveError as exc:
                await _send_ephemeral(
                    interaction,
                    f"En enfriamiento. Podrás volver a explorar {_ready_tag(exc.remaining_seconds)}.",
                )
                return
            except RpgError as exc:
                await _send_ephemeral(interaction, str(exc))
                return

            updated_exps = self.runtime.list_active_explorations(uid)
            ends_at = int(exp["ends_at"])
            sent_pet = self.runtime.get_pet(int(exp["pet_id"]), now=ts)
            pname = _sanitize_text(sent_pet["nickname"] or sent_pet["species_name"]) if sent_pet else "Tu mascota"
            red_pct = int(exp.get("time_reduction_pct", 0) or 0)
            red_txt = f" *(-{red_pct}% tiempo `{tier.upper()}`)*" if red_pct > 0 else ""
            notice = (
                f"**{pname}** ha partido hacia **{exp['zone_name']}**{red_txt}.\n"
                f"Regresa <t:{ends_at}:R> (<t:{ends_at}:t>). Te avisaré automáticamente cuando regrese."
            )
            embed = _build_active_explorations_embed(
                self.runtime,
                uid,
                updated_exps,
                max_slots=perks.max_concurrent_explorations,
                now=ts,
                notice=notice,
            )
            view = ExploreClaimView(
                self.runtime,
                uid,
                exploration_id=int(exp["exploration_id"]),
                active_explorations=updated_exps,
                max_slots=perks.max_concurrent_explorations,
                get_user_tier=self.get_user_tier,
            )
            await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            return

        if zona is not None and len(active_exps) >= perks.max_concurrent_explorations:
            # Delegate to runtime so it raises the exact domain LimitReachedError message
            try:
                self.runtime.start_pet_exploration(uid, zona, tier=tier, now=ts)
            except RpgError as exc:
                await _send_ephemeral(interaction, str(exc))
                return

        if active_exps:
            embed = _build_active_explorations_embed(
                self.runtime,
                uid,
                active_exps,
                max_slots=perks.max_concurrent_explorations,
                now=ts,
            )
            view = ExploreClaimView(
                self.runtime,
                uid,
                active_explorations=active_exps,
                max_slots=perks.max_concurrent_explorations,
                get_user_tier=self.get_user_tier,
            )
            await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            return

        pet = _ensure_active_pet(self.runtime, uid)
        embed = _build_explore_zones_overview_embed(pet, tier=tier)
        view = ExploreZoneSelectView(
            self.runtime,
            uid,
            tier=tier,
            get_user_tier=self.get_user_tier,
            guild_id=getattr(interaction, "guild_id", None),
        )
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)

    @app_commands.command(name="battle", description="Combate PvP ranked global o reta a un usuario a un duelo.")
    @app_commands.describe(rival="Usuario opcional para duelo amistoso en servidor (vacío = Ranked PvP)")
    async def battle(
        self,
        interaction: discord.Interaction,
        rival: discord.User | None = None,
    ) -> None:
        uid = int(interaction.user.id)

        if rival is not None:
            if not getattr(interaction, "guild_id", None):
                await _send_ephemeral(interaction, "Los duelos contra otros usuarios solo funcionan en un servidor.")
                return
            if int(rival.id) == uid:
                await _send_ephemeral(interaction, "No puedes retarte a ti mismo.")
                return
            if getattr(rival, "bot", False):
                await _send_ephemeral(interaction, "No puedes retar a un bot a un duelo amistoso.")
                return
            if _ensure_active_pet(self.runtime, uid) is None:
                await _send_ephemeral(interaction, "Necesitas una mascota activa. Adopta una con `/pet panel`.")
                return
            if _ensure_active_pet(self.runtime, int(rival.id)) is None:
                await _send_ephemeral(
                    interaction,
                    f"**{_display_name(rival)}** aún no tiene una mascota activa.",
                )
                return

            challenger_name = _display_name(interaction.user)
            challenged_name = _display_name(rival)
            embed = card(
                "Desafío de Duelo de Mascotas",
                f"**{challenger_name}** reta a **{challenged_name}** a un combate amistoso.\n"
                f"Solo **{challenged_name}** puede pulsar **Aceptar** o **Rechazar**.",
                color=ACCENT,
                footer="Duelo amistoso · Sin cambio de ELO",
            )
            view = DuelInviteView(
                self.runtime,
                challenger_id=uid,
                challenger_name=challenger_name,
                challenged_id=int(rival.id),
                challenged_name=challenged_name,
            )
            await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            return

        # Global Ranked PvP
        await _defer_safely(interaction)
        try:
            res = run_ranked_battle(self.runtime, uid)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"Arena Ranked en enfriamiento. Disponible {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        owner_a = _display_name(interaction.user)
        if res.get("opponent_is_npc"):
            owner_b = "Arena Null"
        else:
            opp_uid = int(res["opponent_user_id"])
            owner_b = f"Entrenador #{opp_uid}"
            client = getattr(interaction, "client", None)
            if client is not None and callable(getattr(client, "get_user", None)):
                opp_user = client.get_user(opp_uid)
                if opp_user is not None:
                    owner_b = _display_name(opp_user)

        await _send_progressive_battle(
            interaction,
            res,
            owner_a_name=owner_a,
            owner_b_name=owner_b,
            mode="ranked",
            use_edit_original=False,
        )


class PlayGroup(app_commands.Group):
    """Grupo global `/play`: pesca, minería, dados RPG y minijuegos de casino."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _check_rpg_not_banned(self.runtime, interaction)

    def __init__(
        self,
        runtime: RpgRuntime,
        *,
        get_user_tier: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(
            name="play",
            description="Minijuegos y casino: pesca, minería, dados RPG, slots, blackjack y ruleta.",
        )
        self.runtime = runtime
        self.get_user_tier = get_user_tier
        self._active_roulettes: dict[int, RouletteView] = {}
        self._active_userbattles: set[int] = set()

    @app_commands.command(
        name="userbattle",
        description="Combate progresivo Usuario vs Usuario con avatares (actualizado cada 5s).",
    )
    @app_commands.describe(rival="Usuario a retar (vacío = combate contra Null)")
    async def userbattle(
        self,
        interaction: discord.Interaction,
        rival: discord.User | None = None,
    ) -> None:
        uid = int(interaction.user.id)
        if rival is not None and int(rival.id) == uid:
            await _send_ephemeral(interaction, "No puedes pelear contra ti mismo.")
            return
        if uid in self._active_userbattles:
            await _send_ephemeral(
                interaction,
                "Ya tienes un combate de usuarios en curso. Espera a que termine antes de iniciar otro.",
            )
            return

        self._active_userbattles.add(uid)
        try:
            await _defer_safely(interaction)
            name_a = _display_name(interaction.user)
            avatar_a = await _fetch_user_avatar_bytes(interaction.user)

            if rival is not None:
                opp_id = int(rival.id)
                name_b = _display_name(rival)
                avatar_b = await _fetch_user_avatar_bytes(rival)
            else:
                bot_user = getattr(getattr(interaction, "client", None), "user", None)
                opp_id = int(getattr(bot_user, "id", 0) or 0)
                name_b = _display_name(bot_user) if bot_user is not None else "Null"
                avatar_b = await _fetch_user_avatar_bytes(bot_user) if bot_user is not None else None
                if avatar_b is None and _NULL_BOT_AVATAR_PATH.is_file():
                    try:
                        avatar_b = _NULL_BOT_AVATAR_PATH.read_bytes()
                    except OSError:
                        avatar_b = None

            res = simulate_user_battle(
                uid,
                name_a,
                opp_id,
                name_b,
                avatar_a_bytes=avatar_a,
                avatar_b_bytes=avatar_b,
            )
            try:
                self.runtime.advance_quest(uid, "minigame_play", 1)
            except Exception:
                pass
            await _send_progressive_battle(
                interaction,
                res,
                owner_a_name=name_a,
                owner_b_name=name_b,
                mode="userbattle",
                use_edit_original=False,
            )
        finally:
            self._active_userbattles.discard(uid)

    @app_commands.command(
        name="fish",
        description="Lanza la caña en 4 zonas de pesca global (24 peces raros coleccionables).",
    )
    @app_commands.describe(zona="Zona de pesca opcional (por defecto Muelle Costero · 15 CR)")
    @app_commands.choices(zona=FISH_ZONE_CHOICES)
    async def fish(
        self,
        interaction: discord.Interaction,
        zona: str | None = None,
    ) -> None:
        uid = int(interaction.user.id)
        gid = getattr(interaction, "guild_id", None)
        chosen_zone = str(zona or "coastal_pier").strip().lower()
        tier = await _resolve_tier_async(self.get_user_tier, uid, gid)
        try:
            catch = cast_fish_atomic(self.runtime, uid, zone_id=chosen_zone, tier=tier)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"Caña en enfriamiento. Podrás lanzar {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = _build_fish_catch_embed(catch)
        view = FishView(
            self.runtime,
            uid,
            zone_id=str(catch.get("zone_id") or chosen_zone),
            get_user_tier=self.get_user_tier,
            guild_id=gid,
        )
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)

    @app_commands.command(
        name="mine",
        description="Excava en 4 zonas de minería global y colecciona los 24 minerales y gemas raras.",
    )
    @app_commands.describe(zona="Zona de minería opcional (por defecto Cantera Superficial · 15 CR)")
    @app_commands.choices(zona=MINE_ZONE_CHOICES)
    async def mine(
        self,
        interaction: discord.Interaction,
        zona: str | None = None,
    ) -> None:
        uid = int(interaction.user.id)
        gid = getattr(interaction, "guild_id", None)
        chosen_zone = str(zona or "surface_quarry").strip().lower()
        tier = await _resolve_tier_async(self.get_user_tier, uid, gid)
        try:
            dig = self.runtime.mine_dig(uid, zone_id=chosen_zone, tier=tier)
        except CooldownActiveError as exc:
            await _send_ephemeral(
                interaction,
                f"{rpg_emoji('rpg_pickaxe', '⛏️')} Pico en enfriamiento. Podrás excavar {_ready_tag(exc.remaining_seconds)}.",
            )
            return
        except InsufficientFundsError:
            zdef = MINE_ZONES.get(chosen_zone)
            req = zdef.cost_credits if zdef else 15
            u = self.runtime.storage.ensure_global_user(uid)
            await _send_ephemeral(
                interaction,
                f"Necesitas {rpg_emoji('rpg_credit')} **{req}** globales para excavar en "
                f"**{zdef.name if zdef else chosen_zone}** "
                f"(tienes {rpg_emoji('rpg_credit')} {int(u['credits']):,}). Reclama `/eco daily` o vende minerales.",
            )
            return
        except RpgError as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = _build_mine_dig_embed(dig)
        view = MineView(
            self.runtime,
            uid,
            zone_id=str(dig.get("zone_id") or chosen_zone),
            get_user_tier=self.get_user_tier,
            guild_id=gid,
        )
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)

    @app_commands.command(name="dice", description="Lanza dados: elige un preset rápido (d6, 2d6, d20, 1-100) o escribe como 4d6+6.")
    @app_commands.describe(notacion="Ej: d6, 2d6, d20, 100 o 4d6+6 (opcional; por defecto 1 dado de 6)")
    async def dice(
        self,
        interaction: discord.Interaction,
        notacion: str | None = None,
    ) -> None:
        try:
            embed, normalized = _build_dice_embed(notacion or "1d6")
        except ValueError:
            await _send_ephemeral(
                interaction,
                "No entendí esa tirada. Ejemplos: `d6` (1 dado de 6), `2d6` (2 dados), `d20` (1 al 20), `100` (porcentaje) o `4d6+6`.",
            )
            return

        view = DiceView(int(interaction.user.id), normalized)
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)

    @dice.autocomplete("notacion")
    async def dice_notacion_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        needle = str(current or "").strip().lower()
        choices: list[app_commands.Choice[str]] = []
        for expr, desc in DICE_PRESETS:
            if not needle or needle in expr.lower() or needle in desc.lower():
                choices.append(app_commands.Choice(name=f"{expr} — {desc}"[:100], value=expr))
        return choices[:25]

    @app_commands.command(name="slots", description="Tragamonedas de 3 rodillos con pagos instantáneos.")
    @app_commands.describe(apuesta="Cantidad a apostar")
    async def slots(
        self,
        interaction: discord.Interaction,
        apuesta: app_commands.Range[int, 1, 100000],
    ) -> None:
        uid = int(interaction.user.id)
        gid = getattr(interaction, "guild_id", None)
        try:
            with self.runtime.active_game_lock(uid, "slots"):
                spin = spin_slots(apuesta)
                settled = self.runtime.casino_settle_game(
                    uid,
                    apuesta,
                    spin["payout"],
                    guild_id=gid,
                    game_name="slots",
                )
        except ActiveGameLockError as exc:
            await _send_ephemeral(interaction, _format_lock_error(exc))
            return
        except (InsufficientFundsError, LimitReachedError, RpgError, ValueError) as exc:
            await _send_ephemeral(interaction, str(exc))
            return

        embed = _build_slots_embed(apuesta, spin, settled)
        view = SlotsView(self.runtime, uid, apuesta, gid)
        await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)

    @app_commands.command(name="blackjack", description="Juega Blackjack contra el crupier (Pedir, Plantarse, Doblar).")
    @app_commands.describe(apuesta="Cantidad a apostar")
    async def blackjack(
        self,
        interaction: discord.Interaction,
        apuesta: app_commands.Range[int, 1, 100000],
    ) -> None:
        uid = int(interaction.user.id)
        gid = getattr(interaction, "guild_id", None)

        if not self.runtime.acquire_game_lock(uid, "blackjack"):
            existing = self.runtime.get_active_game(uid) or "otra partida"
            await _send_ephemeral(interaction, _format_lock_error(ActiveGameLockError(existing)))
            return

        try:
            placed = self.runtime.casino_place_bet(
                uid,
                apuesta,
                guild_id=gid,
                game_name="blackjack",
            )
        except (InsufficientFundsError, LimitReachedError, RpgError, ValueError) as exc:
            self.runtime.release_game_lock(uid, "blackjack")
            await _send_ephemeral(interaction, str(exc))
            return
        except BaseException:
            self.runtime.release_game_lock(uid, "blackjack")
            raise

        try:
            deck = create_blackjack_deck()
            player_hand = [deck.pop(), deck.pop()]
            dealer_hand = [deck.pop(), deck.pop()]
            scope = str(placed["scope"])
            sym = str(placed.get("currency_symbol") or "$")
            bal_after = int(placed["balance_after"])

            p_val, _ = blackjack_hand_value(player_hand)
            d_val, _ = blackjack_hand_value(dealer_hand)

            view = BlackjackView(
                self.runtime,
                uid,
                bet=apuesta,
                scope=scope,
                guild_id=placed["guild_id"],
                currency_symbol=sym,
                deck=deck,
                player_hand=player_hand,
                dealer_hand=dealer_hand,
                balance_after_bet=bal_after,
            )

            # Natural Blackjack resolution (3:2 payout, or push if dealer also has 21)
            if p_val == 21:
                if d_val == 21:
                    payout = apuesta
                    status = "¡Doble Blackjack! Empate (apuesta devuelta)."
                else:
                    payout = apuesta + (apuesta * 3) // 2
                    status = "¡BLACKJACK NATURAL! Pago 3:2."
                view._finish_and_release(payout)
                embed = view.build_embed(status=status, reveal_dealer=True, payout=payout)
                await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
                view.stop()
                return

            embed = view.build_embed()
            await interaction.response.send_message(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
            if callable(getattr(interaction, "original_response", None)):
                try:
                    view.message = await interaction.original_response()
                except Exception:
                    view.message = None
        except BaseException:
            self.runtime.release_game_lock(uid, "blackjack")
            raise

    @app_commands.command(name="roulette", description="Mesa de ruleta multijugador (30s para unirse): rojo, negro, verde, par, impar o 0-36.")
    @app_commands.describe(
        apuesta="Cantidad a apostar",
        eleccion="rojo, negro, verde/0, par, impar, 1-18, 19-36 o número 0-36",
    )
    async def roulette(
        self,
        interaction: discord.Interaction,
        apuesta: app_commands.Range[int, 1, 100000],
        eleccion: str,
    ) -> None:
        parsed = parse_roulette_choice(eleccion)
        if parsed is None:
            await _send_ephemeral(
                interaction,
                "Elección inválida. Usa: `rojo`, `negro`, `verde`/`0`, `par`, `impar`, `1-18`, `19-36` o un número `0-36`.",
            )
            return

        choice_kind, choice_target, choice_label = parsed
        uid = int(interaction.user.id)
        gid = getattr(interaction, "guild_id", None)
        ch_id = int(getattr(interaction, "channel_id", 0) or 0)
        channel_key = ch_id if ch_id > 0 else -uid

        # If a multiplayer roulette table is already open in this channel, join it directly!
        existing = self._active_roulettes.get(channel_key)
        if existing is not None and not existing.finished:
            await existing.join_player(interaction, bet=apuesta, parsed=parsed)
            return

        lock_ttl = max(90, int(ROULETTE_WAIT_SECONDS) + 60)
        if not self.runtime.acquire_game_lock(uid, "roulette", ttl_seconds=lock_ttl):
            active = self.runtime.get_active_game(uid) or "casino"
            await _send_ephemeral(interaction, _format_lock_error(ActiveGameLockError(active)))
            return

        try:
            placed = self.runtime.casino_place_bet(
                uid,
                apuesta,
                guild_id=gid,
                game_name="roulette",
            )
        except (InsufficientFundsError, LimitReachedError, RpgError, ValueError) as exc:
            self.runtime.release_game_lock(uid, "roulette")
            await _send_ephemeral(interaction, str(exc))
            return
        except BaseException:
            self.runtime.release_game_lock(uid, "roulette")
            raise

        display_name = getattr(interaction.user, "display_name", None) or getattr(
            interaction.user, "name", f"Usuario {uid}"
        )
        view = RouletteView(
            self.runtime,
            host_id=uid,
            channel_key=channel_key,
            guild_id=gid,
            scope=str(placed["scope"]),
            currency_symbol=str(placed.get("currency_symbol", "$")),
            initial_entry={
                "user_id": uid,
                "display_name": str(display_name),
                "bet": int(apuesta),
                "choice_kind": choice_kind,
                "choice_target": choice_target,
                "choice_label": choice_label,
            },
            active_tables=self._active_roulettes,
            wait_seconds=ROULETTE_WAIT_SECONDS,
        )
        self._active_roulettes[channel_key] = view
        try:
            await interaction.response.send_message(
                embed=view.build_lobby_embed(),
                view=view,
                allowed_mentions=NO_MENTIONS,
            )
            orig = getattr(interaction, "original_response", None)
            if callable(orig):
                try:
                    view.message = await orig()
                except Exception:
                    view.message = None
            view.start_countdown()
        except BaseException:
            if self._active_roulettes.get(channel_key) is view:
                self._active_roulettes.pop(channel_key, None)
            try:
                self.runtime.casino_payout(
                    uid,
                    int(apuesta),
                    scope=str(placed["scope"]),
                    guild_id=gid if placed["scope"] == "local" else None,
                )
            finally:
                self.runtime.release_game_lock(uid, "roulette")
            raise


def register_pet_play_commands(
    tree: app_commands.CommandTree,
    runtime: RpgRuntime,
    *,
    get_user_tier: Callable[..., Any] | None = None,
) -> tuple[PetGroup, PlayGroup]:
    """Registra los grupos globales `/pet` y `/play` en un `CommandTree` de Discord."""
    pet_group = PetGroup(runtime, get_user_tier=get_user_tier)
    play_group = PlayGroup(runtime, get_user_tier=get_user_tier)
    tree.add_command(pet_group)
    tree.add_command(play_group)
    return pet_group, play_group


__all__ = [
    "BATTLE_STEP_DELAY_SECONDS",
    "BlackjackView",
    "DICE_PRESETS",
    "DiceView",
    "DuelInviteView",
    "EggIncubateSelectView",
    "EXPLORE_ZONE_CHOICES",
    "ExploreClaimView",
    "ExploreZoneSelectView",
    "FISH_CAST_COST_CREDITS",
    "FISH_ZONE_CHOICES",
    "FishView",
    "MINE_ZONE_CHOICES",
    "MineView",
    "NO_MENTIONS",
    "PetDexView",
    "PetGroup",
    "PetPanelView",
    "PetQuickTrainView",
    "PetSwitchView",
    "PlayGroup",
    "ROULETTE_MAX_PLAYERS",
    "ROULETTE_RED_NUMBERS",
    "ROULETTE_WAIT_SECONDS",
    "RenamePetModal",
    "RouletteJoinModal",
    "RouletteView",
    "SLOTS_SYMBOLS",
    "STAT_CHOICES",
    "SlotsView",
    "StarterAdoptView",
    "blackjack_hand_value",
    "build_battle_result_payload",
    "build_pet_card_payload",
    "build_pet_dex_payload",
    "cast_fish_atomic",
    "create_blackjack_deck",
    "evaluate_roulette",
    "evaluate_roulette_for_number",
    "find_ranked_opponent",
    "format_blackjack_hand",
    "parse_roulette_choice",
    "register_pet_play_commands",
    "roulette_color",
    "run_ranked_battle",
    "simulate_user_battle",
    "spin_slots",
]
