"""Helper for Null v2.4.2 RPG & Economy Discord Application Emojis.

Reads configured emoji IDs from `<repo_root>/emojis.toml` cleanly and falls
back gracefully when offline or in isolated unit tests.
"""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path

from ..config import ROOT

RPG_EMOJI_KEYS: tuple[str, ...] = (
    # Currencies (3)
    "rpg_credit",
    "rpg_shard",
    "rpg_local_coin",
    # Slot machine symbols (7)
    "slot_seven",
    "slot_diamond",
    "slot_star",
    "slot_cherry",
    "slot_bell",
    "slot_coin",
    "slot_null",
    # Pet care & status (3)
    "stat_affection",
    "stat_hunger",
    "stat_hygiene",
    # Pet RPG stats (4)
    "stat_atk",
    "stat_def",
    "stat_hunt",
    "stat_res",
    # UI / rarity badges (7)
    "rpg_lock",
    "rarity_common",
    "rarity_rare",
    "rarity_epic",
    "rarity_mythic",
    "rpg_egg",
    "rpg_trophy",
    # Mining & mystery crates (2)
    "rpg_pickaxe",
    "rpg_crate",
)

DEFAULT_FALLBACKS: dict[str, str] = {
    "rpg_credit": "CR",
    "rpg_shard": "SH",
    "rpg_local_coin": "$",
    "slot_seven": "7️⃣",
    "slot_diamond": "💎",
    "slot_star": "⭐",
    "slot_cherry": "🍒",
    "slot_bell": "🔔",
    "slot_coin": "🪙",
    "slot_null": "Ø",
    "stat_affection": "♥",
    "stat_hunger": "🍖",
    "stat_hygiene": "🫧",
    "stat_atk": "ATK",
    "stat_def": "DEF",
    "stat_hunt": "CAZA",
    "stat_res": "RES",
    "rpg_lock": "🔒",
    "rarity_common": "◆",
    "rarity_rare": "🔷",
    "rarity_epic": "🟣",
    "rarity_mythic": "✦",
    "rpg_egg": "🥚",
    "rpg_trophy": "🏆",
    "rpg_pickaxe": "⛏️",
    "rpg_crate": "🎁",
}

EMOJIS_TOML_PATH: Path = ROOT / "emojis.toml"


@lru_cache(maxsize=4)
def _load_emoji_map(toml_path: str) -> dict[str, str]:
    path = Path(toml_path)
    if not path.is_file():
        return {}
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}

    mapping: dict[str, str] = {}
    for key, data in payload.items():
        if not isinstance(data, dict):
            continue
        name = data.get("name")
        emoji_id = data.get("id")
        if not name or not emoji_id:
            continue
        try:
            eid = int(emoji_id)
        except (TypeError, ValueError):
            continue
        prefix = "a" if data.get("animated") else ""
        mapping[str(key)] = f"<{prefix}:{name}:{eid}>"
    return mapping


def reload_rpg_emojis(path: Path | str | None = None) -> dict[str, str]:
    """Clear the cached emojis.toml parse and return the refreshed mapping."""
    _load_emoji_map.cache_clear()
    target = str(Path(path) if path is not None else EMOJIS_TOML_PATH)
    return dict(_load_emoji_map(target))


def rpg_emoji(key: str, fallback: str = "") -> str:
    """Return the Discord custom emoji markup `<:null_<key>:<id>>` for *key*.

    Accepts either canonical keys (`"rpg_credit"`) or prefixed app names
    (`"null_rpg_credit"`). Falls back to *fallback* (if non-empty) or a clean
    text/symbol fallback when `emojis.toml` is unavailable or missing the key.
    """
    norm = str(key or "").strip()
    if norm.startswith("null_"):
        norm = norm[5:]
    mapping = _load_emoji_map(str(EMOJIS_TOML_PATH))
    found = mapping.get(norm)
    if found:
        return found
    if fallback:
        return fallback
    return DEFAULT_FALLBACKS.get(norm, "")


def all_rpg_emojis() -> dict[str, str]:
    """Return a dict mapping all 26 canonical RPG emoji keys to their rendered strings."""
    return {k: rpg_emoji(k) for k in RPG_EMOJI_KEYS}


__all__ = [
    "DEFAULT_FALLBACKS",
    "EMOJIS_TOML_PATH",
    "RPG_EMOJI_KEYS",
    "all_rpg_emojis",
    "reload_rpg_emojis",
    "rpg_emoji",
]
