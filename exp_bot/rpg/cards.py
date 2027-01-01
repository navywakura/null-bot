"""Renderizadores dinámicos Pillow para el sistema RPG y Economía de Null v2.4.2.

Módulo autocontenido sin dependencias de base de datos: acepta dataclasses, diccionarios
o argumentos tipados y produce PNG (`bytes`) fieles a la estética minimalista de Null:
- Lienzo `#FFFFFF` (o modo oscuro editorial `#0B0B0C`), tinta nítida y tipografía `JetBrains Mono`
  (con respaldo `Noto Sans CJK` para chino y japonés).
- Soporte nativo de emojis en color real mediante `exp_bot.emoji_render` (`pango-view`
  + Google Noto Color Emoji) con respaldo geométrico limpio si no está disponible.
- 12 temas de fondo equipables (`bg_*`, incluidos 2 temas galácticos), fondos propios con
  recorte `cover` y velo de contraste automático, color de acento `#RRGGBB` con contraste
  WCAG, hasta 4 insignias simultáneas, 4 variantes visuales de mascota y marca de agua
  de vista previa (`preview_watermark`).
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

from .. import emoji_render, i18n

# ---------------------------------------------------------------------------
# Paleta base de Null (minimalista de alto contraste)
# ---------------------------------------------------------------------------

BG = (255, 255, 255)
SURFACE = (247, 248, 250)
SURFACE_ALT = (241, 243, 247)
TRACK = (234, 237, 242)
LINE = (222, 226, 232)
BORDER_DARK = (17, 17, 22)
INK = (11, 11, 15)
BODY = (31, 35, 42)
MUTED = (107, 114, 128)
WHITE = (255, 255, 255)

# Colores semánticos RPG
CARE_AFFECTION = (225, 29, 72)  # Cariño (rose)
CARE_HUNGER = (217, 119, 6)  # Hambre (amber)
CARE_HYGIENE = (2, 132, 199)  # Higiene (sky)

HP_HIGH = (22, 163, 74)
HP_MID = (217, 119, 6)
HP_LOW = (220, 38, 38)

CREDIT_GOLD = (202, 138, 4)
SHARD_CYAN = (14, 165, 233)

_DEFAULT_ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"

_JB_REGULAR = (
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Regular.otf",
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
)
_JB_MEDIUM = (
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Medium.otf",
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Regular.otf",
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
)
_JB_BOLD = (
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Bold.otf",
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-SemiBold.otf",
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono-Bold.ttf",
)
_CJK_REGULAR = (
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-sans-mono-cjk-vf-fonts/NotoSansMonoCJK-VF.ttc",
)
_CJK_BOLD = (
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
)

# ---------------------------------------------------------------------------
# Rarezas y temas de fondo (10 temas equipables)
# ---------------------------------------------------------------------------

RARITY_STYLES: dict[str, dict[str, Any]] = {
    "common": {
        "border": (100, 116, 139),
        "bg": (244, 246, 249),
        "pill_bg": (71, 85, 105),
        "pill_fg": WHITE,
        "accent": (71, 85, 105),
        "code": "C",
    },
    "uncommon": {
        "border": (16, 185, 129),
        "bg": (236, 253, 245),
        "pill_bg": (5, 150, 105),
        "pill_fg": WHITE,
        "accent": (5, 150, 105),
        "code": "U",
    },
    "rare": {
        "border": (59, 130, 246),
        "bg": (239, 246, 255),
        "pill_bg": (37, 99, 235),
        "pill_fg": WHITE,
        "accent": (37, 99, 235),
        "code": "R",
    },
    "epic": {
        "border": (139, 92, 246),
        "bg": (245, 243, 255),
        "pill_bg": (124, 58, 237),
        "pill_fg": WHITE,
        "accent": (124, 58, 237),
        "code": "E",
    },
    "mythic": {
        "border": (245, 158, 11),
        "bg": (255, 251, 235),
        "pill_bg": (217, 119, 6),
        "pill_fg": WHITE,
        "accent": (217, 119, 6),
        "code": "M",
    },
}

_RARITY_ALIASES: dict[str, str] = {
    "common": "common",
    "comun": "common",
    "común": "common",
    "uncommon": "uncommon",
    "poco comun": "uncommon",
    "poco común": "uncommon",
    "rare": "rare",
    "raro": "rare",
    "rara": "rare",
    "epic": "epic",
    "epico": "epic",
    "épico": "epic",
    "epica": "epic",
    "épica": "epic",
    "mythic": "mythic",
    "mitico": "mythic",
    "mítico": "mythic",
    "mitica": "mythic",
    "mítica": "mythic",
    "legendary": "mythic",
    "legendario": "mythic",
}

SUPPORTED_BACKGROUNDS: tuple[str, ...] = (
    "bg_default",
    "bg_grid",
    "bg_dots",
    "bg_terminal",
    "bg_paper",
    "bg_sunset_mist",
    "bg_ocean_mist",
    "bg_mono_ink",
    "bg_circuit",
    "bg_gold_foil",
    "bg_nebula_void",
    "bg_starlight_grid",
)

SUPPORTED_PET_VARIANTS: tuple[str, ...] = (
    "normal",
    "monocroma",
    "invertida",
    "shiny",
)

EDITORIAL_DARK_THEME: dict[str, Any] = {
    "id": "editorial_dark",
    "name": "DARK",
    "is_dark": True,
    "base": (11, 11, 12),        # #0B0B0C
    "surface": (20, 20, 23),     # #141417
    "ink": (244, 244, 245),      # #F4F4F5
    "body": (212, 212, 216),     # #D4D4D8
    "muted": (161, 161, 170),    # #A1A1AA
    "line": (39, 39, 42),        # #27272A
    "border": (63, 63, 70),      # #3F3F46
    "track": (30, 30, 34),       # #1E1E22
    "accent": (244, 244, 245),   # #F4F4F5
    "header_bg": (20, 20, 23),   # #141417
    "header_fg": (244, 244, 245),  # #F4F4F5
}

BACKGROUND_THEMES: dict[str, dict[str, Any]] = {
    "bg_default": {
        "id": "bg_default",
        "name": "DEFAULT",
        "is_dark": False,
        "base": (255, 255, 255),
        "surface": (247, 248, 250),
        "ink": (11, 11, 15),
        "body": (31, 35, 42),
        "muted": (107, 114, 128),
        "line": (222, 226, 232),
        "border": (11, 11, 15),
        "track": (234, 237, 242),
        "accent": (11, 11, 15),
        "header_bg": (11, 11, 15),
        "header_fg": (255, 255, 255),
        "asset": "bg_default.png",
    },
    "bg_grid": {
        "id": "bg_grid",
        "name": "GRID",
        "is_dark": False,
        "base": (255, 255, 255),
        "surface": (247, 249, 252),
        "ink": (11, 11, 15),
        "body": (31, 41, 55),
        "muted": (100, 116, 139),
        "line": (208, 214, 224),
        "border": (15, 23, 42),
        "track": (228, 233, 242),
        "accent": (30, 64, 175),
        "header_bg": (15, 23, 42),
        "header_fg": (255, 255, 255),
        "asset": "bg_grid.png",
    },
    "bg_dots": {
        "id": "bg_dots",
        "name": "DOTS",
        "is_dark": False,
        "base": (250, 250, 252),
        "surface": (243, 244, 248),
        "ink": (11, 11, 15),
        "body": (39, 39, 42),
        "muted": (113, 113, 122),
        "line": (216, 219, 228),
        "border": (17, 17, 22),
        "track": (231, 233, 240),
        "accent": (24, 24, 27),
        "header_bg": (17, 17, 22),
        "header_fg": (255, 255, 255),
        "asset": "bg_dots.png",
    },
    "bg_terminal": {
        "id": "bg_terminal",
        "name": "TERMINAL",
        "is_dark": True,
        "base": (11, 13, 17),
        "surface": (19, 23, 30),
        "ink": (241, 245, 249),
        "body": (203, 213, 225),
        "muted": (148, 163, 184),
        "line": (39, 48, 63),
        "border": (34, 197, 94),
        "track": (27, 34, 44),
        "accent": (34, 197, 94),
        "header_bg": (16, 22, 20),
        "header_fg": (74, 222, 128),
        "asset": "bg_terminal.png",
    },
    "bg_paper": {
        "id": "bg_paper",
        "name": "PAPER",
        "is_dark": False,
        "base": (251, 248, 240),
        "surface": (244, 239, 226),
        "ink": (28, 25, 23),
        "body": (68, 64, 60),
        "muted": (120, 113, 108),
        "line": (220, 211, 192),
        "border": (41, 37, 36),
        "track": (232, 225, 209),
        "accent": (120, 53, 15),
        "header_bg": (41, 37, 36),
        "header_fg": (251, 248, 240),
        "asset": "bg_paper.png",
    },
    "bg_sunset_mist": {
        "id": "bg_sunset_mist",
        "name": "SUNSET MIST",
        "is_dark": False,
        "base": (255, 247, 239),
        "surface": (255, 241, 242),
        "ink": (17, 15, 22),
        "body": (55, 48, 63),
        "muted": (124, 96, 114),
        "line": (244, 212, 218),
        "border": (136, 19, 55),
        "track": (250, 228, 232),
        "accent": (225, 29, 72),
        "header_bg": (136, 19, 55),
        "header_fg": (255, 247, 248),
        "asset": "bg_sunset_mist.png",
    },
    "bg_ocean_mist": {
        "id": "bg_ocean_mist",
        "name": "OCEAN MIST",
        "is_dark": False,
        "base": (240, 249, 255),
        "surface": (232, 245, 254),
        "ink": (12, 25, 39),
        "body": (30, 58, 82),
        "muted": (71, 109, 138),
        "line": (196, 226, 245),
        "border": (12, 74, 110),
        "track": (214, 236, 250),
        "accent": (2, 132, 199),
        "header_bg": (12, 74, 110),
        "header_fg": (240, 249, 255),
        "asset": "bg_ocean_mist.png",
    },
    "bg_mono_ink": {
        "id": "bg_mono_ink",
        "name": "MONO INK",
        "is_dark": False,
        "base": (248, 248, 250),
        "surface": (242, 242, 246),
        "ink": (9, 9, 11),
        "body": (39, 39, 42),
        "muted": (82, 82, 91),
        "line": (212, 212, 216),
        "border": (9, 9, 11),
        "track": (228, 228, 232),
        "accent": (24, 24, 27),
        "header_bg": (9, 9, 11),
        "header_fg": (255, 255, 255),
        "asset": "bg_mono_ink.png",
    },
    "bg_circuit": {
        "id": "bg_circuit",
        "name": "CIRCUIT",
        "is_dark": False,
        "base": (248, 250, 252),
        "surface": (239, 244, 249),
        "ink": (15, 23, 42),
        "body": (51, 65, 85),
        "muted": (100, 116, 139),
        "line": (203, 213, 225),
        "border": (15, 23, 42),
        "track": (226, 232, 240),
        "accent": (14, 116, 144),
        "header_bg": (15, 23, 42),
        "header_fg": (224, 242, 254),
        "asset": "bg_circuit.png",
    },
    "bg_gold_foil": {
        "id": "bg_gold_foil",
        "name": "GOLD FOIL",
        "is_dark": False,
        "base": (255, 253, 246),
        "surface": (253, 247, 229),
        "ink": (24, 20, 12),
        "body": (68, 56, 32),
        "muted": (138, 113, 62),
        "line": (232, 209, 146),
        "border": (161, 118, 22),
        "track": (244, 232, 193),
        "accent": (180, 130, 18),
        "header_bg": (24, 20, 12),
        "header_fg": (245, 211, 118),
        "asset": "bg_gold_foil.png",
    },
    "bg_nebula_void": {
        "id": "bg_nebula_void",
        "name": "VACÍO NEBULAR",
        "is_dark": True,
        "base": (10, 9, 20),
        "surface": (19, 17, 36),
        "ink": (245, 243, 255),
        "body": (221, 214, 254),
        "muted": (167, 159, 204),
        "line": (49, 43, 84),
        "border": (139, 92, 246),
        "track": (28, 25, 52),
        "accent": (167, 139, 250),
        "header_bg": (15, 13, 30),
        "header_fg": (237, 233, 254),
        "asset": "bg_nebula_void.png",
    },
    "bg_starlight_grid": {
        "id": "bg_starlight_grid",
        "name": "REJILLA ESTELAR",
        "is_dark": True,
        "base": (9, 14, 26),
        "surface": (15, 23, 42),
        "ink": (241, 245, 249),
        "body": (203, 213, 225),
        "muted": (148, 163, 184),
        "line": (30, 45, 74),
        "border": (56, 189, 248),
        "track": (22, 33, 58),
        "accent": (56, 189, 248),
        "header_bg": (11, 18, 34),
        "header_fg": (224, 242, 254),
        "asset": "bg_starlight_grid.png",
    },
}

# ---------------------------------------------------------------------------
# Localización (7 idiomas de Null)
# ---------------------------------------------------------------------------

_STRINGS: dict[str, dict[str, str]] = {
    "es": {
        "xp_hdr": "NULL // TARJETA XP",
        "lvl": "LVL",
        "global": "GLOBAL",
        "server": "SERVIDOR",
        "rank": "RANK",
        "credits": "CRÉDITOS",
        "shards": "SHARDS",
        "active_pet": "MASCOTA ACTIVA",
        "no_pet": "SIN MASCOTA",
        "levelup": "SUBIDA DE NIVEL",
        "reward": "RECOMPENSA",
        "pet_hdr": "NULL // PANEL DE MASCOTA",
        "affection": "CARIÑO",
        "hunger": "HAMBRE",
        "hygiene": "HIGIENE",
        "atk": "ATK",
        "def": "DEF",
        "hunt": "CAZA",
        "res": "RES",
        "active": "ACTIVA",
        "resting": "EN DESCANSO",
        "stat_pts": "+{n} PTS",
        "battle_hdr": "NULL // ARENA DE MASCOTAS",
        "ranked": "RANKED PvP",
        "duel": "DUELO",
        "turn": "TURNO {n}",
        "turns": "{n} TURNOS",
        "in_progress": "DUELO EN CURSO",
        "winner": "VICTORIA",
        "draw": "EMPATE TÉCNICO",
        "fish_hdr": "NULL // ACUARIO · PECES RAROS",
        "mineral_hdr": "NULL // VITRINA · MINERALES RAROS",
        "collection": "COLECCIÓN",
        "locked": "BLOQUEADO",
        "complete": "COMPLETO",
        "petdex_hdr": "NULL // PETDEX",
        "page": "PÁG {p}/{t}",
        "unlocked": "DESBLOQUEADAS",
        "theme": "TEMA",
        "rarity_common": "COMÚN",
        "rarity_uncommon": "POCO COMÚN",
        "rarity_rare": "RARO",
        "rarity_epic": "ÉPICO",
        "rarity_mythic": "MÍTICO",
    },
    "en": {
        "xp_hdr": "NULL // XP CARD",
        "lvl": "LVL",
        "global": "GLOBAL",
        "server": "SERVER",
        "rank": "RANK",
        "credits": "CREDITS",
        "shards": "SHARDS",
        "active_pet": "ACTIVE PET",
        "no_pet": "NO PET",
        "levelup": "LEVEL UP",
        "reward": "REWARD",
        "pet_hdr": "NULL // PET PANEL",
        "affection": "AFFECTION",
        "hunger": "HUNGER",
        "hygiene": "HYGIENE",
        "atk": "ATK",
        "def": "DEF",
        "hunt": "HUNT",
        "res": "RES",
        "active": "ACTIVE",
        "resting": "RESTING",
        "stat_pts": "+{n} PTS",
        "battle_hdr": "NULL // PET ARENA",
        "ranked": "RANKED PvP",
        "duel": "DUEL",
        "turn": "TURN {n}",
        "turns": "{n} TURNS",
        "in_progress": "BATTLE IN PROGRESS",
        "winner": "WINNER",
        "draw": "DRAW",
        "fish_hdr": "NULL // AQUARIUM · RARE FISH",
        "mineral_hdr": "NULL // VAULT · RARE MINERALS",
        "collection": "COLLECTION",
        "locked": "LOCKED",
        "complete": "COMPLETE",
        "petdex_hdr": "NULL // PETDEX",
        "page": "PAGE {p}/{t}",
        "unlocked": "UNLOCKED",
        "theme": "THEME",
        "rarity_common": "COMMON",
        "rarity_uncommon": "UNCOMMON",
        "rarity_rare": "RARE",
        "rarity_epic": "EPIC",
        "rarity_mythic": "MYTHIC",
    },
    "fr": {
        "xp_hdr": "NULL // CARTE XP",
        "lvl": "NIV",
        "global": "GLOBAL",
        "server": "SERVEUR",
        "rank": "RANG",
        "credits": "CRÉDITS",
        "shards": "ÉCLATS",
        "active_pet": "COMPAGNON ACTIF",
        "no_pet": "AUCUN",
        "levelup": "NIVEAU SUPÉRIEUR",
        "reward": "RÉCOMPENSE",
        "pet_hdr": "NULL // FICHE COMPAGNON",
        "affection": "AFFECTION",
        "hunger": "FAIM",
        "hygiene": "HYGIÈNE",
        "atk": "ATQ",
        "def": "DÉF",
        "hunt": "CHASSE",
        "res": "RÉS",
        "active": "ACTIF",
        "resting": "AU REPOS",
        "stat_pts": "+{n} PTS",
        "battle_hdr": "NULL // ARÈNE",
        "ranked": "CLASSÉ PvP",
        "duel": "DUEL",
        "turn": "TOUR {n}",
        "turns": "{n} TOURS",
        "in_progress": "DUEL EN COURS",
        "winner": "VICTOIRE",
        "draw": "ÉGALITÉ",
        "fish_hdr": "NULL // AQUARIUM · POISSONS RARES",
        "mineral_hdr": "NULL // VITRINE · MINÉRAUX RARES",
        "collection": "COLLECTION",
        "locked": "VERROUILLÉ",
        "complete": "COMPLET",
        "petdex_hdr": "NULL // PETDEX",
        "page": "PAGE {p}/{t}",
        "unlocked": "DÉBLOQUÉS",
        "theme": "THÈME",
        "rarity_common": "COMMUN",
        "rarity_uncommon": "PEU COMMUN",
        "rarity_rare": "RARE",
        "rarity_epic": "ÉPIQUE",
        "rarity_mythic": "MYTHIQUE",
    },
    "pt": {
        "xp_hdr": "NULL // CARTÃO XP",
        "lvl": "NVL",
        "global": "GLOBAL",
        "server": "SERVIDOR",
        "rank": "RANK",
        "credits": "CRÉDITOS",
        "shards": "FRAGMENTOS",
        "active_pet": "PET ATIVO",
        "no_pet": "SEM PET",
        "levelup": "SUBIU DE NÍVEL",
        "reward": "RECOMPENSA",
        "pet_hdr": "NULL // PAINEL DO PET",
        "affection": "CARINHO",
        "hunger": "FOME",
        "hygiene": "HIGIENE",
        "atk": "ATK",
        "def": "DEF",
        "hunt": "CAÇA",
        "res": "RES",
        "active": "ATIVO",
        "resting": "DESCANSANDO",
        "stat_pts": "+{n} PTS",
        "battle_hdr": "NULL // ARENA DE PETS",
        "ranked": "RANKED PvP",
        "duel": "DUELO",
        "turn": "TURNO {n}",
        "turns": "{n} TURNOS",
        "in_progress": "DUELO EM ANDAMENTO",
        "winner": "VITÓRIA",
        "draw": "EMPATE",
        "fish_hdr": "NULL // AQUÁRIO · PEIXES RAROS",
        "mineral_hdr": "NULL // VITRINE · MINERAIS RAROS",
        "collection": "COLEÇÃO",
        "locked": "BLOQUEADO",
        "complete": "COMPLETO",
        "petdex_hdr": "NULL // PETDEX",
        "page": "PÁG {p}/{t}",
        "unlocked": "DESBLOQUEADOS",
        "theme": "TEMA",
        "rarity_common": "COMUM",
        "rarity_uncommon": "INCOMUM",
        "rarity_rare": "RARO",
        "rarity_epic": "ÉPICO",
        "rarity_mythic": "MÍTICO",
    },
    "de": {
        "xp_hdr": "NULL // XP-KARTE",
        "lvl": "LVL",
        "global": "GLOBAL",
        "server": "SERVER",
        "rank": "RANG",
        "credits": "CREDITS",
        "shards": "SHARDS",
        "active_pet": "AKTIVES PET",
        "no_pet": "KEIN PET",
        "levelup": "LEVEL UP",
        "reward": "BELOHNUNG",
        "pet_hdr": "NULL // PET-PANEL",
        "affection": "ZUNEIGUNG",
        "hunger": "HUNGER",
        "hygiene": "HYGIENE",
        "atk": "ANG",
        "def": "VER",
        "hunt": "JAGD",
        "res": "WID",
        "active": "AKTIV",
        "resting": "RUHT",
        "stat_pts": "+{n} PKT",
        "battle_hdr": "NULL // PET-ARENA",
        "ranked": "RANKED PvP",
        "duel": "DUELL",
        "turn": "RUNDE {n}",
        "turns": "{n} RUNDEN",
        "in_progress": "DUELL LÄUFT",
        "winner": "SIEG",
        "draw": "UNENTSCHIEDEN",
        "fish_hdr": "NULL // AQUARIUM · SELTENE FISCHE",
        "mineral_hdr": "NULL // VITRINE · SELTENE MINERALIEN",
        "collection": "SAMMLUNG",
        "locked": "GESPERRT",
        "complete": "KOMPLETT",
        "petdex_hdr": "NULL // PETDEX",
        "page": "SEITE {p}/{t}",
        "unlocked": "FREIGESCHALTET",
        "theme": "THEMA",
        "rarity_common": "GEWÖHNLICH",
        "rarity_uncommon": "UNGEWÖHNLICH",
        "rarity_rare": "SELTEN",
        "rarity_epic": "EPISCH",
        "rarity_mythic": "MYTHISCH",
    },
    "zh": {
        "xp_hdr": "NULL // 经验卡片",
        "lvl": "LV",
        "global": "全局",
        "server": "服务器",
        "rank": "排名",
        "credits": "积分",
        "shards": "碎片",
        "active_pet": "出战宠物",
        "no_pet": "无宠物",
        "levelup": "等级提升",
        "reward": "奖励",
        "pet_hdr": "NULL // 宠物面板",
        "affection": "亲密",
        "hunger": "饱食",
        "hygiene": "清洁",
        "atk": "ATK",
        "def": "DEF",
        "hunt": "HUNT",
        "res": "RES",
        "active": "出战中",
        "resting": "休息中",
        "stat_pts": "+{n} 点",
        "battle_hdr": "NULL // 宠物竞技场",
        "ranked": "排位 PvP",
        "duel": "对决",
        "turn": "第 {n} 回合",
        "turns": "{n} 回合",
        "in_progress": "战斗进行中",
        "winner": "胜利",
        "draw": "平局",
        "fish_hdr": "NULL // 稀有鱼图鉴",
        "mineral_hdr": "NULL // 稀有矿物图鉴",
        "collection": "图鉴进度",
        "locked": "未解锁",
        "complete": "已集齐",
        "petdex_hdr": "NULL // 宠物图鉴",
        "page": "第 {p}/{t} 页",
        "unlocked": "已解锁",
        "theme": "主题",
        "rarity_common": "普通",
        "rarity_uncommon": "精良",
        "rarity_rare": "稀有",
        "rarity_epic": "史诗",
        "rarity_mythic": "神话",
    },
    "ja": {
        "xp_hdr": "NULL // XPカード",
        "lvl": "LV",
        "global": "グローバル",
        "server": "サーバー",
        "rank": "順位",
        "credits": "クレジット",
        "shards": "シャード",
        "active_pet": "相棒ペット",
        "no_pet": "なし",
        "levelup": "レベルアップ",
        "reward": "報酬",
        "pet_hdr": "NULL // ペットパネル",
        "affection": "なつき",
        "hunger": "満腹",
        "hygiene": "清潔",
        "atk": "ATK",
        "def": "DEF",
        "hunt": "HUNT",
        "res": "RES",
        "active": "同行中",
        "resting": "待機中",
        "stat_pts": "+{n} PT",
        "battle_hdr": "NULL // ペットアリーナ",
        "ranked": "ランク PvP",
        "duel": "デュエル",
        "turn": "{n} ターン",
        "turns": "{n} ターン",
        "in_progress": "バトル進行中",
        "winner": "勝利",
        "draw": "引き分け",
        "fish_hdr": "NULL // レア魚図鑑",
        "mineral_hdr": "NULL // レア鉱物図鑑",
        "collection": "図鑑達成",
        "locked": "未発見",
        "complete": "コンプリート",
        "petdex_hdr": "NULL // ペット図鑑",
        "page": "ページ {p}/{t}",
        "unlocked": "発見済み",
        "theme": "テーマ",
        "rarity_common": "コモン",
        "rarity_uncommon": "アンコモン",
        "rarity_rare": "レア",
        "rarity_epic": "エピック",
        "rarity_mythic": "ミシック",
    },
}


# ---------------------------------------------------------------------------
# Dataclasses públicas (alternativa tipada a diccionarios planos)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PetCardData:
    species_id: str
    species_name: str = ""
    nickname: str = ""
    rarity: str = "common"
    level: int = 1
    xp: int = 0
    next_xp: int = 100
    affection: int = 100
    hunger: int = 100
    hygiene: int = 100
    stat_atk: int = 10
    stat_def: int = 10
    stat_hunt: int = 10
    stat_res: int = 10
    stat_points: int = 0
    element: str = ""
    is_active: bool = False
    status_text: str = ""
    sprite_path: str | Path | None = None
    sprite_bytes: bytes | None = None
    visual_variant: str = "normal"
    custom_avatar_path: str | Path | None = None


@dataclass(slots=True)
class BattlePetData:
    name: str
    owner: str = ""
    species_id: str = ""
    rarity: str = "common"
    level: int = 1
    hp: int = 100
    max_hp: int = 100
    stat_atk: int = 10
    stat_def: int = 10
    stat_hunt: int = 10
    stat_res: int = 10
    sprite_path: str | Path | None = None
    sprite_bytes: bytes | None = None
    visual_variant: str = "normal"
    custom_avatar_path: str | Path | None = None


@dataclass(slots=True)
class FishTileData:
    fish_id: str
    name: str
    emoji: str = "🐟"
    rarity: str = "rare"
    unlocked: bool = False
    best_weight_g: int = 0


@dataclass(slots=True)
class MineralTileData:
    ore_id: str
    name: str
    emoji: str = "💎"
    rarity: str = "rare"
    unlocked: bool = False
    best_weight_g: int = 0


@dataclass(slots=True)
class PetDexTileData:
    species_id: str
    name: str
    rarity: str = "common"
    unlocked: bool = False
    level: int | None = None
    is_active: bool = False
    dex_number: int | None = None
    sprite_path: str | Path | None = None
    sprite_bytes: bytes | None = None
    visual_variant: str = "normal"
    custom_avatar_path: str | Path | None = None


# ---------------------------------------------------------------------------
# Helpers internos de texto, fuentes, colores y sprites
# ---------------------------------------------------------------------------


def _lang_code(lang: str) -> str:
    try:
        return i18n.normalize_lang(lang)
    except Exception:
        return "es"


def _tr(lang: str, key: str, **kw: Any) -> str:
    code = _lang_code(lang)
    table = _STRINGS.get(code) or _STRINGS["es"]
    text = table.get(key) or _STRINGS["es"].get(key, key)
    return text.format(**kw) if kw else text


def _norm_rarity(rarity: str | None) -> str:
    raw = str(rarity or "common").strip().lower()
    return _RARITY_ALIASES.get(raw, "common")


def _rarity_style(rarity: str | None) -> dict[str, Any]:
    return RARITY_STYLES[_norm_rarity(rarity)]


def _rarity_label(rarity: str | None, lang: str = "es") -> str:
    return _tr(lang, f"rarity_{_norm_rarity(rarity)}")


def get_background_theme_meta(bg_id: str | None) -> dict[str, Any]:
    """Devuelve los metadatos de paleta y nombre de un tema de fondo equipable (`bg_*`)."""
    key = str(bg_id or "bg_default").strip().lower()
    if key in BACKGROUND_THEMES:
        return dict(BACKGROUND_THEMES[key])
    return dict(BACKGROUND_THEMES["bg_default"])


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


@lru_cache(maxsize=96)
def _font(size: int, *, weight: str = "regular", lang: str = "es") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    code = _lang_code(lang)
    if code in ("zh", "ja"):
        cands = _CJK_BOLD if weight in ("bold", "semibold", "medium") else _CJK_REGULAR
        index = 0 if code == "ja" else 2
        for fp in cands:
            if Path(fp).is_file():
                try:
                    return ImageFont.truetype(fp, size=size, index=index if fp.endswith(".ttc") else 0)
                except Exception:
                    try:
                        return ImageFont.truetype(fp, size=size)
                    except Exception:
                        continue
    cands = _JB_BOLD if weight == "bold" else (_JB_MEDIUM if weight in ("medium", "semibold") else _JB_REGULAR)
    for fp in cands:
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _text_w(draw: ImageDraw.ImageDraw, text: str, font: Any) -> int:
    if not text:
        return 0
    try:
        if emoji_render.contains_emoji(text):
            return emoji_render.measure_text(draw, text, font)[0]
        box = draw.textbbox((0, 0), text, font=font)
        return max(0, int(box[2] - box[0]))
    except Exception:
        return len(text) * 8


def _clip_px(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int) -> str:
    s = str(text or "").strip()
    if not s or max_w <= 0:
        return ""
    if _text_w(draw, s, font) <= max_w:
        return s
    ell_w = _text_w(draw, "…", font)
    if max_w <= ell_w:
        return "…" if max_w >= max(4, ell_w - 2) else ""
    while len(s) > 1 and _text_w(draw, s + "…", font) > max_w:
        s = s[:-1]
    candidate = s.rstrip() + "…"
    return candidate if _text_w(draw, candidate, font) <= max_w else "…"


def _draw_text(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font: Any,
    fill: tuple[int, int, int] | tuple[int, int, int, int],
) -> int:
    if not text:
        return 0
    try:
        return emoji_render.draw_text(img, draw, xy, text, font, fill)
    except Exception:
        draw.text(xy, text, font=font, fill=fill)
        return _text_w(draw, text, font)


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: Any,
    *,
    fill: tuple[int, int, int] = INK,
    outline: tuple[int, int, int] = INK,
    fg: tuple[int, int, int] = WHITE,
    pad_x: int = 8,
    pad_y: int = 4,
) -> tuple[int, int, int]:
    """Dibuja una píldora rectangular nítida (90°) y devuelve `(next_x, w, h)`."""
    tw = _text_w(draw, text, font)
    tb = draw.textbbox((0, 0), text or "A", font=font)
    th = max(11, int(tb[3] - tb[1]))
    w = tw + pad_x * 2
    h = th + pad_y * 2
    draw.rectangle([x, y, x + w, y + h], fill=fill, outline=outline, width=1)
    draw.text((x + pad_x, y + pad_y - tb[1]), text, fill=fg, font=font)
    return x + w + 8, w, h


def _draw_progress_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    ratio: float,
    *,
    track_fill: tuple[int, int, int] = TRACK,
    bar_fill: tuple[int, int, int] = INK,
    outline: tuple[int, int, int] = BORDER_DARK,
) -> None:
    r = max(0.0, min(1.0, float(ratio)))
    draw.rectangle([x, y, x + w, y + h], fill=track_fill, outline=outline, width=1)
    inner_w = int(round((w - 2) * r))
    if inner_w > 0:
        draw.rectangle([x + 1, y + 1, x + 1 + inner_w, y + h - 1], fill=bar_fill)


def _format_num(n: int) -> str:
    val = int(n)
    if abs(val) >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if abs(val) >= 100_000:
        return f"{val / 1_000:.0f}K"
    return f"{val:,}"


def _format_weight(weight_g: int, *, unit: str = "weight") -> str:
    g = max(0, int(weight_g or 0))
    u = str(unit or "weight").strip().lower()
    if g <= 0:
        return "—"
    if u in ("ct", "carat", "carats", "quilates"):
        return f"{g:,} ct"
    if u == "g":
        return f"{g:,} g"
    if g >= 1000:
        return f"{g / 1000.0:.2f} kg"
    return f"{g} g"


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

_DARK_TEXT_PILL = (11, 11, 12)  # #0B0B0C
_LIGHT_TEXT_PILL = (255, 255, 255)  # #FFFFFF

_DARK_RARITY_TEXT_ACCENTS: dict[str, tuple[int, int, int]] = {
    "common": (161, 174, 194),
    "uncommon": (52, 211, 153),
    "rare": (96, 165, 250),
    "epic": (192, 132, 252),
    "mythic": (251, 191, 36),
}

_PET_VARIANT_ALIASES: dict[str, str] = {
    "normal": "normal",
    "default": "normal",
    "monocroma": "monocroma",
    "monocromo": "monocroma",
    "monochrome": "monocroma",
    "mono": "monocroma",
    "grayscale": "monocroma",
    "invertida": "invertida",
    "invertido": "invertida",
    "inverted": "invertida",
    "invert": "invertida",
    "shiny": "shiny",
    "variocolor": "shiny",
    "prism": "shiny",
}


def _parse_hex_color(accent_hex: str | None) -> tuple[int, int, int] | None:
    """Valida y convierte un color `#RRGGBB` en tupla `(R, G, B)` o `None`."""
    if not accent_hex:
        return None
    m = _HEX_COLOR_RE.match(str(accent_hex).strip())
    if not m:
        return None
    raw = m.group(1)
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _srgb_channel_linear(c: int) -> float:
    v = max(0.0, min(255.0, float(c))) / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Calcula la luminancia relativa WCAG 2.1 (`0.0` negro .. `1.0` blanco)."""
    return (
        0.2126 * _srgb_channel_linear(rgb[0])
        + 0.7152 * _srgb_channel_linear(rgb[1])
        + 0.0722 * _srgb_channel_linear(rgb[2])
    )


def _wcag_contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(c1)
    l2 = _relative_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _wcag_contrast_fg(bg_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    """Elige `#0B0B0C` o `#FFFFFF` maximizando la relación de contraste WCAG sobre `bg_rgb`."""
    cr_dark = _wcag_contrast_ratio(bg_rgb, _DARK_TEXT_PILL)
    cr_light = _wcag_contrast_ratio(bg_rgb, _LIGHT_TEXT_PILL)
    return _DARK_TEXT_PILL if cr_dark >= cr_light else _LIGHT_TEXT_PILL


def _resolve_card_palette(
    equipped_bg: str = "bg_default",
    *,
    dark_mode: bool = False,
    accent_hex: str | None = None,
) -> dict[str, Any]:
    """Combina el tema base con `dark_mode` editorial (`#0B0B0C`) y `accent_hex` opcional."""
    theme = get_background_theme_meta(equipped_bg)
    pal = dict(theme)
    if bool(dark_mode):
        pal.update(
            {
                "is_dark": True,
                "base": EDITORIAL_DARK_THEME["base"],
                "surface": EDITORIAL_DARK_THEME["surface"],
                "ink": EDITORIAL_DARK_THEME["ink"],
                "body": EDITORIAL_DARK_THEME["body"],
                "muted": EDITORIAL_DARK_THEME["muted"],
                "line": EDITORIAL_DARK_THEME["line"],
                "border": EDITORIAL_DARK_THEME["border"],
                "track": EDITORIAL_DARK_THEME["track"],
                "header_bg": EDITORIAL_DARK_THEME["header_bg"],
                "header_fg": EDITORIAL_DARK_THEME["header_fg"],
            }
        )
        if _wcag_contrast_ratio(pal["accent"], pal["surface"]) < 2.6:
            pal["accent"] = EDITORIAL_DARK_THEME["accent"]

    custom_acc = _parse_hex_color(accent_hex)
    pal["has_custom_accent"] = custom_acc is not None
    if custom_acc is not None:
        pal["accent"] = custom_acc

    pal["accent_fg"] = _wcag_contrast_fg(pal["accent"])
    pal["accent_outline"] = (
        pal["border"] if _wcag_contrast_ratio(pal["accent"], pal["surface"]) < 1.6 else pal["accent"]
    )
    return pal


def _rarity_card_colors(
    rarity: str | None,
    *,
    is_dark: bool = False,
    surface: tuple[int, int, int] = SURFACE,
) -> dict[str, Any]:
    """Devuelve colores de rareza adaptados a fondos claros u oscuros garantizando contraste."""
    norm = _norm_rarity(rarity)
    base_style = dict(RARITY_STYLES[norm])
    if not is_dark:
        base_style["text_accent"] = base_style["accent"]
        return base_style
    text_acc = _DARK_RARITY_TEXT_ACCENTS.get(norm, (161, 174, 194))
    base_style["bg"] = _blend(surface, base_style["border"], 0.18)
    base_style["text_accent"] = text_acc
    return base_style


def _normalize_badge_ids(
    equipped_badge: str | None = None,
    equipped_badges: Sequence[str] | None = None,
    *,
    max_badges: int = 4,
) -> list[str]:
    """Normaliza entre 0 y `max_badges` insignias manteniendo compatibilidad con `equipped_badge`."""
    out: list[str] = []
    if equipped_badges is not None:
        raw_seq: Sequence[Any]
        if isinstance(equipped_badges, (str, bytes)):
            s = equipped_badges.decode("utf-8", "ignore") if isinstance(equipped_badges, bytes) else equipped_badges
            s = s.strip()
            if s.startswith("["):
                try:
                    parsed = json.loads(s)
                    raw_seq = parsed if isinstance(parsed, list) else []
                except Exception:
                    raw_seq = []
            elif s:
                raw_seq = [part.strip() for part in s.split(",")]
            else:
                raw_seq = []
        else:
            raw_seq = equipped_badges
        for item in raw_seq:
            val = str(item or "").strip()
            if val:
                out.append(val)
            if len(out) >= max_badges:
                break
    if not out and equipped_badge:
        single = str(equipped_badge).strip()
        if single:
            out.append(single)
    return out[:max_badges]


def _norm_pet_variant(variant: str | None) -> str:
    raw = str(variant or "normal").strip().lower()
    return _PET_VARIANT_ALIASES.get(raw, "normal")


def _clean_optional_path(path_val: str | Path | None) -> Path | None:
    if path_val is None:
        return None
    s = str(path_val).strip()
    if not s:
        return None
    p = Path(s)
    return p if p.is_file() else None


def _cover_crop_rgb(
    im: Image.Image,
    target_w: int,
    target_h: int,
    *,
    bg_fill: tuple[int, int, int] = WHITE,
) -> Image.Image:
    """Recorta al centro (`cover`) con `LANCZOS` sin deformar la relación de aspecto."""
    tw, th = max(1, int(target_w)), max(1, int(target_h))
    rgba = im.convert("RGBA")
    flat = Image.new("RGBA", rgba.size, (*bg_fill, 255))
    flat.alpha_composite(rgba)
    rgb = flat.convert("RGB")
    sw, sh = rgb.size
    if sw <= 0 or sh <= 0:
        return Image.new("RGB", (tw, th), bg_fill)
    scale = max(tw / float(sw), th / float(sh))
    rw = max(tw, int(round(sw * scale)))
    rh = max(th, int(round(sh * scale)))
    resized = rgb if (rw == sw and rh == sh) else rgb.resize((rw, rh), Image.Resampling.LANCZOS)
    left = max(0, (rw - tw) // 2)
    top = max(0, (rh - th) // 2)
    return resized.crop((left, top, left + tw, top + th))


def _resolve_assets_root(assets_dir: str | Path | None) -> Path:
    if assets_dir is not None:
        return Path(assets_dir)
    return _DEFAULT_ASSETS_DIR


def _load_rgba_image(
    *,
    raw_bytes: bytes | None = None,
    file_path: str | Path | None = None,
) -> Image.Image | None:
    if raw_bytes:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as im:
                return im.convert("RGBA")
        except Exception:
            pass
    if file_path:
        p = Path(file_path)
        if p.is_file():
            try:
                with Image.open(p) as im:
                    return im.convert("RGBA")
            except Exception:
                pass
    return None


def _paste_circular_avatar(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    size: int,
    avatar_bytes: bytes | None,
    fallback_name: str,
    *,
    ring_color: tuple[int, int, int] = INK,
    bg_color: tuple[int, int, int] = BG,
) -> None:
    """Pega un avatar en marco circular con antialiasing 4x y respaldo de monograma."""
    aa = size * 4
    mask = Image.new("L", (aa, aa), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse([0, 0, aa - 1, aa - 1], fill=255)
    mask_small = mask.resize((size, size), Image.Resampling.LANCZOS)

    av_rgba = _load_rgba_image(raw_bytes=avatar_bytes)
    if av_rgba is not None:
        w, h = av_rgba.size
        side = min(w, h)
        if side > 0:
            left = (w - side) // 2
            top = (h - side) // 2
            sq = av_rgba.crop((left, top, left + side, top + side)).resize(
                (size, size), Image.Resampling.LANCZOS
            )
            flat = Image.new("RGBA", (size, size), (*bg_color, 255))
            flat.alpha_composite(sq)
            img.paste(flat.convert("RGB"), (x, y), mask_small)
            draw.ellipse([x, y, x + size - 1, y + size - 1], outline=ring_color, width=2)
            return

    # Respaldo de monograma circular de alto contraste (compatible con ASCII y CJK)
    mono = Image.new("RGB", (size, size), ring_color)
    monodraw = ImageDraw.Draw(mono)
    raw_name = str(fallback_name or "N").strip()
    ascii_alnum = "".join(ch for ch in raw_name.upper() if ch.isascii() and ch.isalnum())[:2]
    if ascii_alnum:
        initials = ascii_alnum
        f = _font(max(13, int(size * 0.34)), weight="bold", lang="en")
    else:
        cjk_chars = [ch for ch in raw_name if ord(ch) >= 0x2E80 and ch.isalnum()]
        if cjk_chars:
            initials = cjk_chars[0]
            f = _font(max(13, int(size * 0.36)), weight="bold", lang="zh")
        else:
            initials = "NL"
            f = _font(max(13, int(size * 0.34)), weight="bold", lang="en")
    tb = monodraw.textbbox((0, 0), initials, font=f)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    fg = _wcag_contrast_fg(ring_color)
    monodraw.text(((size - tw) // 2, (size - th) // 2 - tb[1]), initials, fill=fg, font=f)
    img.paste(mono, (x, y), mask_small)
    draw.ellipse([x, y, x + size - 1, y + size - 1], outline=ring_color, width=2)


def _draw_currency_icon(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    kind: str,
) -> None:
    """Dibuja un icono vectorial nítido para créditos (moneda) o shards (cristal)."""
    r = max(4, radius)
    if kind == "credit":
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(254, 243, 199), outline=CREDIT_GOLD, width=2)
        ir = max(2, r - 4)
        draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], outline=CREDIT_GOLD, width=1)
    else:
        pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
        draw.polygon(pts, fill=(224, 242, 254), outline=SHARD_CYAN)
        draw.line([pts[0], pts[1], pts[2], pts[3], pts[0]], fill=SHARD_CYAN, width=2)


def _draw_lock_icon(draw: ImageDraw.ImageDraw, x: int, y: int, size: int = 16, color: tuple[int, int, int] = MUTED) -> None:
    """Dibuja un candado minimalista nítido en la esquina de una casilla bloqueada."""
    bw = max(8, int(size * 0.72))
    bh = max(7, int(size * 0.52))
    bx = x + (size - bw) // 2
    by = y + size - bh
    shackle_w = max(6, int(bw * 0.62))
    sx = x + (size - shackle_w) // 2
    sy = y + 1
    draw.arc([sx, sy, sx + shackle_w, by + 3], start=180, end=360, fill=color, width=2)
    draw.rectangle([bx, by, bx + bw, by + bh], fill=color, outline=color, width=1)


def _to_silhouette(sprite: Image.Image, fill: tuple[int, int, int] = (176, 182, 194)) -> Image.Image:
    """Convierte un sprite RGBA en una silueta gris plana preservando la transparencia."""
    rgba = sprite.convert("RGBA")
    alpha = rgba.getchannel("A")
    # Suaviza ligeramente la opacidad para aspecto "bloqueado" elegante
    soft_alpha = alpha.point(lambda p: int(p * 0.72))
    sil = Image.new("RGBA", rgba.size, (*fill, 255))
    sil.putalpha(soft_alpha)
    return sil


def _render_geometric_pet_emblem(
    species_id: str,
    size: int,
    *,
    rarity: str = "common",
    locked: bool = False,
    fainted: bool = False,
) -> Image.Image:
    """Genera una silueta/emblema geométrico determinista y nítido para una especie sin PNG."""
    digest = hashlib.sha256((species_id or "null_pet").encode("utf-8")).digest()
    style = _rarity_style(rarity)
    muted_mode = locked or fainted
    accent = (160, 166, 178) if muted_mode else style["accent"]
    fill_soft = (226, 230, 236) if muted_mode else style["bg"]
    outline = (130, 138, 150) if muted_mode else INK

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    cx, cy = size // 2, size // 2
    r = int(size * 0.30)

    shape_kind = digest[0] % 4
    ear_kind = digest[1] % 3
    wing_flag = (digest[2] % 2) == 1

    # Alas o halo sutil detrás según hash
    if wing_flag:
        wx = int(r * 1.48)
        wy = int(r * 0.48)
        d.polygon(
            [(cx - r // 2, cy), (cx - wx, cy - wy), (cx - int(wx * 0.8), cy + wy)],
            fill=(*fill_soft, 220),
            outline=(*accent, 255),
        )
        d.polygon(
            [(cx + r // 2, cy), (cx + wx, cy - wy), (cx + int(wx * 0.8), cy + wy)],
            fill=(*fill_soft, 220),
            outline=(*accent, 255),
        )

    # Orejas / crestas superiores
    if ear_kind == 0:  # puntas tipo zorro/gato
        d.polygon(
            [(cx - int(r * 0.82), cy - int(r * 0.35)), (cx - int(r * 0.58), cy - int(r * 1.25)), (cx - int(r * 0.12), cy - int(r * 0.65))],
            fill=(*accent, 255),
            outline=(*outline, 255),
        )
        d.polygon(
            [(cx + int(r * 0.82), cy - int(r * 0.35)), (cx + int(r * 0.58), cy - int(r * 1.25)), (cx + int(r * 0.12), cy - int(r * 0.65))],
            fill=(*accent, 255),
            outline=(*outline, 255),
        )
    elif ear_kind == 1:  # cuernos/antenas cristalinas
        d.line([(cx - r // 3, cy - r), (cx - int(r * 0.65), cy - int(r * 1.35))], fill=(*outline, 255), width=max(2, size // 32))
        d.line([(cx + r // 3, cy - r), (cx + int(r * 0.65), cy - int(r * 1.35))], fill=(*outline, 255), width=max(2, size // 32))
        dot = max(3, size // 26)
        d.ellipse([cx - int(r * 0.65) - dot, cy - int(r * 1.35) - dot, cx - int(r * 0.65) + dot, cy - int(r * 1.35) + dot], fill=(*accent, 255))
        d.ellipse([cx + int(r * 0.65) - dot, cy - int(r * 1.35) - dot, cx + int(r * 0.65) + dot, cy - int(r * 1.35) + dot], fill=(*accent, 255))
    else:  # corona / aleta dorsal
        d.polygon(
            [(cx - r // 2, cy - int(r * 0.82)), (cx, cy - int(r * 1.36)), (cx + r // 2, cy - int(r * 0.82))],
            fill=(*accent, 255),
            outline=(*outline, 255),
        )

    # Cuerpo principal geométrico
    bw = max(2, size // 44)
    if shape_kind == 0:  # hexágono
        pts = [
            (cx + int(r * math.cos(math.radians(60 * i - 30))), cy + int(r * math.sin(math.radians(60 * i - 30))))
            for i in range(6)
        ]
        d.polygon(pts, fill=(*fill_soft, 255), outline=(*outline, 255))
        d.line(pts + [pts[0]], fill=(*outline, 255), width=bw)
    elif shape_kind == 1:  # rombo suave / escudo
        pts = [(cx, cy - r), (cx + int(r * 0.95), cy), (cx, cy + int(r * 1.05)), (cx - int(r * 0.95), cy)]
        d.polygon(pts, fill=(*fill_soft, 255), outline=(*outline, 255))
        d.line(pts + [pts[0]], fill=(*outline, 255), width=bw)
    elif shape_kind == 2:  # octógono
        pts = [
            (cx + int(r * math.cos(math.radians(45 * i + 22.5))), cy + int(r * math.sin(math.radians(45 * i + 22.5))))
            for i in range(8)
        ]
        d.polygon(pts, fill=(*fill_soft, 255), outline=(*outline, 255))
        d.line(pts + [pts[0]], fill=(*outline, 255), width=bw)
    else:  # círculo crisp
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*fill_soft, 255), outline=(*outline, 255), width=bw)

    # Detalle de pecho / núcleo
    ir = max(4, int(r * 0.34))
    d.polygon(
        [(cx, cy + int(r * 0.15)), (cx + ir, cy + int(r * 0.45)), (cx, cy + int(r * 0.72)), (cx - ir, cy + int(r * 0.45))],
        fill=(*accent, 190),
    )

    # Ojos minimalistas (en X si derrotada, "?" si bloqueada)
    if fainted:
        er = max(3, size // 22)
        ex = int(r * 0.34)
        ey = cy - int(r * 0.12)
        lw = max(2, size // 44)
        for ox in (cx - ex, cx + ex):
            d.line([(ox - er, ey - er), (ox + er, ey + er)], fill=(*outline, 255), width=lw)
            d.line([(ox - er, ey + er), (ox + er, ey - er)], fill=(*outline, 255), width=lw)
    elif not locked:
        er = max(2, size // 28)
        ex = int(r * 0.34)
        ey = cy - int(r * 0.12)
        d.ellipse([cx - ex - er, ey - er, cx - ex + er, ey + er], fill=(*outline, 255))
        d.ellipse([cx + ex - er, ey - er, cx + ex + er, ey + er], fill=(*outline, 255))
    else:
        qf = _font(max(14, size // 3), weight="bold", lang="en")
        tb = d.textbbox((0, 0), "?", font=qf)
        qw, qh = tb[2] - tb[0], tb[3] - tb[1]
        d.text((cx - qw // 2, cy - qh // 2 - tb[1]), "?", fill=(*outline, 230), font=qf)

    return canvas


def _render_geometric_fish_emblem(fish_id: str, size: int, *, rarity: str = "rare", locked: bool = False) -> Image.Image:
    """Emblema de pez minimalista de respaldo cuando pango-view no está disponible."""
    style = _rarity_style(rarity)
    accent = (165, 172, 184) if locked else style["accent"]
    fill = (214, 219, 227) if locked else style["bg"]
    outline = (135, 142, 155) if locked else INK
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    cx, cy = size // 2, size // 2
    rx = int(size * 0.30)
    ry = int(size * 0.19)
    # Cola
    d.polygon(
        [(cx + rx - 2, cy), (cx + int(rx * 1.48), cy - ry), (cx + int(rx * 1.48), cy + ry)],
        fill=(*accent, 230),
        outline=(*outline, 255),
    )
    # Cuerpo
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=(*fill, 255), outline=(*outline, 255), width=2)
    # Aleta dorsal
    d.polygon(
        [(cx - rx // 3, cy - ry), (cx + rx // 4, cy - int(ry * 1.6)), (cx + rx // 2, cy - ry)],
        fill=(*accent, 220),
    )
    if not locked:
        er = max(2, size // 22)
        d.ellipse([cx - rx // 2 - er, cy - er, cx - rx // 2 + er, cy + er], fill=(*outline, 255))
    return canvas


def _render_geometric_mineral_emblem(ore_id: str, size: int, *, rarity: str = "rare", locked: bool = False) -> Image.Image:
    """Emblema de cristal/gema facetado de respaldo cuando pango-view no está disponible."""
    style = _rarity_style(rarity)
    accent = (165, 172, 184) if locked else style["accent"]
    fill = (214, 219, 227) if locked else style["bg"]
    outline = (135, 142, 155) if locked else INK
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)
    cx, cy = size // 2, size // 2
    r = int(size * 0.34)
    top_w = int(r * 0.62)
    mid_y = cy - int(r * 0.24)
    outer = [
        (cx - top_w, cy - int(r * 0.85)),
        (cx + top_w, cy - int(r * 0.85)),
        (cx + r, mid_y),
        (cx, cy + r),
        (cx - r, mid_y),
    ]
    d.polygon(outer, fill=(*fill, 255), outline=(*outline, 255))
    d.polygon(
        [(cx - top_w, cy - int(r * 0.85)), (cx + top_w, cy - int(r * 0.85)), (cx + int(r * 0.45), mid_y), (cx - int(r * 0.45), mid_y)],
        fill=(*accent, 195),
    )
    d.line([outer[0], outer[1], outer[2], outer[3], outer[4], outer[0]], fill=(*outline, 255), width=2)
    d.line([(cx - r, mid_y), (cx + r, mid_y)], fill=(*outline, 220), width=1)
    d.line([(cx - int(r * 0.45), mid_y), (cx, cy + r), (cx + int(r * 0.45), mid_y)], fill=(*outline, 200), width=1)
    return canvas


def _to_fainted(sprite: Image.Image) -> Image.Image:
    """Desatura y atenúa ligeramente un sprite RGBA de mascota derrotada en combate."""
    rgba = sprite.convert("RGBA")
    gray = rgba.convert("L").convert("RGB")
    soft = Image.blend(gray, Image.new("RGB", rgba.size, (220, 224, 232)), 0.25)
    out = soft.convert("RGBA")
    alpha = rgba.getchannel("A").point(lambda p: int(p * 0.78))
    out.putalpha(alpha)
    return out


def _draw_mini_star(draw: ImageDraw.ImageDraw, cx: int, cy: int, r_out: int, fill: tuple[int, int, int]) -> None:
    """Dibuja una estrella vectorial de 5 puntas sin depender de glifos de fuente."""
    r_in = max(2, int(round(r_out * 0.45)))
    pts: list[tuple[int, int]] = []
    for i in range(10):
        ang = math.radians(i * 36 - 90)
        rad = r_out if i % 2 == 0 else r_in
        pts.append((cx + int(round(rad * math.cos(ang))), cy + int(round(rad * math.sin(ang)))))
    draw.polygon(pts, fill=fill)


def _resize_pixel_art(rgba: Image.Image, target_px: int) -> Image.Image:
    """Escala sprites e insignias pixel-art con `NEAREST` preservando bloques enteros nítidos."""
    w, h = rgba.size
    px = max(1, int(target_px))
    if w <= 0 or h <= 0:
        return rgba.copy()
    if w == h:
        # Si es pixel-art re-escalado por bloques (16x16->64x64 o 32x32->256x256),
        # reduce primero a su rejilla base sin pérdida antes de escalar con NEAREST.
        for base in (16, 24, 32, 48, 64):
            if w > base and w % base == 0:
                down = rgba.resize((base, base), Image.Resampling.NEAREST)
                if down.resize((w, h), Image.Resampling.NEAREST).tobytes() == rgba.tobytes():
                    if px == base:
                        return down
                    return down.resize((px, px), Image.Resampling.NEAREST)
        if w == px:
            return rgba.copy()
        return rgba.resize((px, px), Image.Resampling.NEAREST)
    scale = px / float(max(w, h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return rgba.resize((nw, nh), Image.Resampling.NEAREST)


def _is_pixel_art_image(rgba: Image.Image, *, is_custom_avatar: bool = False) -> bool:
    """Detecta si una imagen es pixel-art nítido o una foto/ilustración subida por el usuario."""
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return True
    if w == h:
        for base in (16, 24, 32, 48, 64):
            if w > base and w % base == 0:
                down = rgba.resize((base, base), Image.Resampling.NEAREST)
                if down.resize((w, h), Image.Resampling.NEAREST).tobytes() == rgba.tobytes():
                    return True
    if max(w, h) <= 64:
        return True
    if not is_custom_avatar and w == h and max(w, h) <= 256 and rgba.getcolors(maxcolors=64) is not None:
        return True
    return False


def _frame_non_pixel_pet_avatar(
    rgba: Image.Image,
    size: int,
    *,
    border_color: tuple[int, int, int] = INK,
    bg_fill: tuple[int, int, int] = WHITE,
) -> Image.Image:
    """Recorta con `LANCZOS` y enmarca con borde redondeado nítido un avatar custom no pixel-art."""
    px = max(16, int(size))
    cropped_rgb = _cover_crop_rgb(rgba, px, px, bg_fill=bg_fill)
    aa = px * 4
    radius_aa = max(16, (px // 10) * 4)
    mask_aa = Image.new("L", (aa, aa), 0)
    mdraw = ImageDraw.Draw(mask_aa)
    mdraw.rounded_rectangle([0, 0, aa - 1, aa - 1], radius=radius_aa, fill=255)
    mask = mask_aa.resize((px, px), Image.Resampling.LANCZOS)

    out = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    framed = cropped_rgb.convert("RGBA")
    framed.putalpha(mask)
    out.alpha_composite(framed)

    # Marco nítido antialias de 2px
    border_aa = Image.new("RGBA", (aa, aa), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border_aa)
    bdraw.rounded_rectangle(
        [2, 2, aa - 3, aa - 3],
        radius=radius_aa,
        outline=(*border_color, 255),
        width=max(4, (2 if px >= 80 else 1) * 4),
    )
    bdraw.rounded_rectangle(
        [10, 10, aa - 11, aa - 11],
        radius=max(8, radius_aa - 8),
        outline=(255, 255, 255, 110),
        width=4,
    )
    out.alpha_composite(border_aa.resize((px, px), Image.Resampling.LANCZOS))
    return out


def _draw_pixel_sparkle(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    *,
    block: int = 2,
    arm: int = 2,
) -> None:
    """Dibuja un destello pixel-art de 4 puntas con contorno nítido para mascotas `shiny`."""
    b = max(1, int(block))

    def _put(gx: int, gy: int, col: tuple[int, int, int, int]) -> None:
        x0 = cx + gx * b
        y0 = cy + gy * b
        draw.rectangle([x0, y0, x0 + b - 1, y0 + b - 1], fill=col)

    outline = (120, 53, 15, 225)
    gold_outer = (245, 158, 11, 255)
    gold_mid = (250, 204, 21, 255)
    gold_inner = (254, 240, 138, 255)
    core = (255, 255, 255, 255)

    # Contorno exterior del destello en cruz
    for d in range(1, arm + 1):
        for ox, oy in ((d, -1), (d, 1), (-d, -1), (-d, 1), (-1, d), (1, d), (-1, -d), (1, -d)):
            if abs(ox) + abs(oy) <= arm + 1:
                _put(ox, oy, outline)
    for ox, oy in ((arm + 1, 0), (-(arm + 1), 0), (0, arm + 1), (0, -(arm + 1))):
        _put(ox, oy, outline)

    # Brazos dorados + núcleo blanco brillante
    for d in range(arm, 0, -1):
        col = gold_inner if d == 1 else (gold_mid if d == 2 else gold_outer)
        _put(d, 0, col)
        _put(-d, 0, col)
        _put(0, d, col)
        _put(0, -d, col)
    _put(0, 0, core)


def _apply_pet_visual_variant(rgba: Image.Image, variant: str | None) -> Image.Image:
    """Aplica la variante visual (`normal`, `monocroma`, `invertida`, `shiny`) preservando alpha."""
    v = _norm_pet_variant(variant)
    if v == "normal":
        return rgba

    src = rgba.convert("RGBA")
    alpha = src.getchannel("A")

    if v == "monocroma":
        gray = src.convert("L")
        lut = [max(0, min(255, int(round((i - 124) * 1.32 + 126)))) for i in range(256)]
        hi = gray.point(lut)
        hi_cool = hi.point(lambda p: min(255, p + 3))
        return Image.merge("RGBA", (hi, hi, hi_cool, alpha))

    if v == "invertida":
        inv_rgb = ImageOps.invert(src.convert("RGB"))
        r_ch, g_ch, b_ch = inv_rgb.split()
        return Image.merge("RGBA", (r_ch, g_ch, b_ch, alpha))

    if v == "shiny":
        h_ch, s_ch, v_ch = src.convert("RGB").convert("HSV").split()
        h_shift = h_ch.point(lambda p: (p + 46) & 0xFF)
        s_boost = s_ch.point(lambda p: min(255, int(round(p * 1.28 + 34))))
        v_boost = v_ch.point(lambda p: min(255, int(round(p * 1.06 + 10))))
        prism_rgb = Image.merge("HSV", (h_shift, s_boost, v_boost)).convert("RGB")
        warm_gold = Image.new("RGB", src.size, (255, 218, 92))
        golden_rgb = Image.blend(prism_rgb, warm_gold, 0.18)
        out = golden_rgb.convert("RGBA")
        out.putalpha(alpha)

        w, h = out.size
        block = max(1, min(w, h) // 32)
        sparkles = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(sparkles)
        _draw_pixel_sparkle(sdraw, w - 5 * block, 4 * block, block=block, arm=2)
        _draw_pixel_sparkle(sdraw, 4 * block, 6 * block, block=block, arm=1)
        if min(w, h) >= 64:
            _draw_pixel_sparkle(sdraw, w - 6 * block, h - 6 * block, block=block, arm=1)
        return Image.alpha_composite(out, sparkles)

    return src


def _load_pet_sprite(
    *,
    species_id: str,
    size: int,
    rarity: str = "common",
    sprite_bytes: bytes | None = None,
    sprite_path: str | Path | None = None,
    custom_avatar_path: str | Path | None = None,
    visual_variant: str = "normal",
    assets_dir: str | Path | None = None,
    locked: bool = False,
    fainted: bool = False,
) -> tuple[Image.Image, bool]:
    """Carga un sprite de mascota (pixel-art NEAREST, foto custom LANCZOS o respaldo geométrico).

    Devuelve `(imagen_rgba, es_sprite_real)`.
    """
    norm_var = "normal" if locked else _norm_pet_variant(visual_variant)
    r_style = _rarity_style(rarity)

    custom_file = None if locked else _clean_optional_path(custom_avatar_path)
    explicit_file = _clean_optional_path(sprite_path)

    loaded: Image.Image | None = None
    from_custom_avatar = False

    if custom_file is not None:
        loaded = _load_rgba_image(file_path=custom_file)
        if loaded is not None:
            from_custom_avatar = True

    if loaded is None and sprite_bytes:
        loaded = _load_rgba_image(raw_bytes=sprite_bytes)

    if loaded is None and explicit_file is not None:
        loaded = _load_rgba_image(file_path=explicit_file)

    if loaded is None and species_id:
        root = _resolve_assets_root(assets_dir)
        loaded = _load_rgba_image(file_path=root / "pets" / f"{species_id}.png")

    if loaded is not None:
        if _is_pixel_art_image(loaded, is_custom_avatar=from_custom_avatar):
            rgba = _resize_pixel_art(loaded, size)
        else:
            rgba = _frame_non_pixel_pet_avatar(
                loaded,
                size,
                border_color=r_style["border"],
                bg_fill=r_style["bg"],
            )
        if locked:
            rgba = _to_silhouette(rgba)
        else:
            if norm_var != "normal":
                rgba = _apply_pet_visual_variant(rgba, norm_var)
            if fainted:
                rgba = _to_fainted(rgba)
        return rgba, True

    emblem = _render_geometric_pet_emblem(species_id, size, rarity=rarity, locked=locked, fainted=False)
    if not locked and norm_var != "normal":
        emblem = _apply_pet_visual_variant(emblem, norm_var)
    if fainted and not locked:
        emblem = _to_fainted(emblem)
    return emblem, False


def _load_badge_sprite(
    *,
    badge_id: str | None,
    size: int = 32,
    badge_bytes: bytes | None = None,
    badge_path: str | Path | None = None,
    assets_dir: str | Path | None = None,
) -> Image.Image | None:
    if not badge_id and not badge_bytes and not badge_path:
        return None
    loaded = _load_rgba_image(raw_bytes=badge_bytes, file_path=badge_path)
    if loaded is None and badge_id:
        root = _resolve_assets_root(assets_dir)
        fname = badge_id if badge_id.endswith(".png") else f"{badge_id}.png"
        loaded = _load_rgba_image(file_path=root / "cosmetics" / fname)
    if loaded is not None:
        return _resize_pixel_art(loaded, size)

    # Respaldo pixel-art 16x16 determinista re-escalado con NEAREST (nítido a 24x24 y 32x32)
    bkey = str(badge_id or "badge").strip().lower()
    digest = hashlib.sha256(bkey.encode("utf-8")).digest()
    palette = [
        (37, 99, 235),
        (124, 58, 237),
        (217, 119, 6),
        (5, 150, 105),
        (225, 29, 72),
        (14, 165, 233),
    ]
    if "astral" in bkey:
        accent = (139, 92, 246)
        core_col = (221, 214, 254)
    elif "nova" in bkey:
        accent = (14, 165, 233)
        core_col = (253, 224, 71)
    else:
        accent = palette[digest[0] % len(palette)]
        core_col = WHITE

    base16 = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    bd = ImageDraw.Draw(base16)
    # Escudo octogonal pixel-art 16x16
    bd.rectangle([4, 1, 11, 14], fill=(*INK, 255))
    bd.rectangle([1, 4, 14, 11], fill=(*INK, 255))
    bd.rectangle([2, 2, 13, 13], fill=(*INK, 255))
    bd.rectangle([4, 2, 11, 13], fill=(*accent, 255))
    bd.rectangle([2, 4, 13, 11], fill=(*accent, 255))
    bd.rectangle([3, 3, 12, 12], fill=(*accent, 255))
    # Emblema estelar interior
    bd.rectangle([7, 4, 8, 11], fill=(*core_col, 255))
    bd.rectangle([4, 7, 11, 8], fill=(*core_col, 255))
    bd.rectangle([6, 6, 9, 9], fill=(*WHITE, 255))
    return _resize_pixel_art(base16, size)


# ---------------------------------------------------------------------------
# Motor de fondos equipables (12 temas procedurales + fondos propios + marca de agua)
# ---------------------------------------------------------------------------


def _render_procedural_background(bg_id: str, width: int, height: int) -> Image.Image:
    """Genera el patrón minimalista de uno de los 12 fondos `bg_*` en Pillow."""
    theme = get_background_theme_meta(bg_id)
    tid = theme["id"]
    img = Image.new("RGB", (width, height), theme["base"])
    draw = ImageDraw.Draw(img)

    if tid == "bg_default":
        # Detalles arquitectónicos sutiles en esquinas y línea tenue
        draw.line([(width - 210, 0), (width, 210)], fill=(244, 246, 249), width=2)
        draw.line([(width - 150, 0), (width, 150)], fill=(238, 241, 246), width=1)
        for ox in range(28, width - 20, 64):
            draw.point((ox, height - 16), fill=(215, 219, 226))
    elif tid == "bg_grid":
        # Cuadrícula técnica 20px / 100px
        for x in range(0, width, 20):
            col = (224, 230, 240) if x % 100 == 0 else (241, 244, 249)
            draw.line([(x, 0), (x, height)], fill=col, width=1)
        for y in range(0, height, 20):
            col = (224, 230, 240) if y % 100 == 0 else (241, 244, 249)
            draw.line([(0, y), (width, y)], fill=col, width=1)
    elif tid == "bg_dots":
        # Matriz de puntos suiza
        for y in range(12, height, 18):
            for x in range(12, width, 18):
                draw.rectangle([x, y, x + 1, y + 1], fill=(208, 213, 224))
    elif tid == "bg_terminal":
        # Scanlines oscuras y rejilla fósforo sutil
        for y in range(0, height, 4):
            draw.line([(0, y), (width, y)], fill=(15, 19, 24), width=1)
        for x in range(40, width, 80):
            draw.line([(x, 0), (x, height)], fill=(18, 28, 26), width=1)
        # Detalle de prompt decorativo
        f = _font(44, weight="bold", lang="en")
        draw.text((width - 108, height - 66), ">_", fill=(22, 46, 36), font=f)
    elif tid == "bg_paper":
        # Papel editorial cálido con líneas sutiles de cuaderno y grano determinista
        for y in range(44, height, 24):
            draw.line([(16, y), (width - 16, y)], fill=(239, 233, 218), width=1)
        draw.line([(54, 0), (54, height)], fill=(236, 210, 200), width=1)
        for i in range(180):
            gx = (i * 197 + 31) % width
            gy = (i * 113 + 17) % height
            draw.point((gx, gy), fill=(228, 220, 202))
    elif tid == "bg_sunset_mist":
        # Degradado pastel amanecer suave + arcos de horizonte
        c_top = (255, 249, 240)
        c_mid = (255, 236, 236)
        c_bot = (252, 231, 243)
        for y in range(height):
            t = y / max(1, height - 1)
            col = _blend(c_top, c_mid, t * 2) if t < 0.5 else _blend(c_mid, c_bot, (t - 0.5) * 2)
            draw.line([(0, y), (width, y)], fill=col)
        for r in (90, 150, 210):
            draw.arc(
                [width - r - 60, height - r - 20, width + r - 60, height + r - 20],
                start=180,
                end=360,
                fill=(244, 198, 210),
                width=2,
            )
    elif tid == "bg_ocean_mist":
        # Degradado marino pastel + ondas geométricas
        c_top = (242, 250, 255)
        c_bot = (224, 242, 254)
        for y in range(height):
            t = y / max(1, height - 1)
            draw.line([(0, y), (width, y)], fill=_blend(c_top, c_bot, t))
        for wave_i, base_y in enumerate((height - 76, height - 48, height - 22)):
            pts = [
                (x, int(base_y + math.sin((x + wave_i * 45) * 0.025) * 8))
                for x in range(0, width + 16, 16)
            ]
            draw.line(pts, fill=(186, 224, 248), width=2)
    elif tid == "bg_mono_ink":
        # Papel Sumi blanco/gris suave con trazos geométricos de tinta negra
        draw.rectangle([0, 0, 10, height], fill=(17, 17, 22))
        draw.line([(0, height - 18), (width, height - 18)], fill=(24, 24, 27), width=2)
        for r, w_line, col in ((130, 5, (28, 28, 34)), (92, 2, (160, 164, 174))):
            draw.ellipse(
                [width - r - 20, height // 2 - r, width + r - 20, height // 2 + r],
                outline=col,
                width=w_line,
            )
    elif tid == "bg_circuit":
        # Trazas PCB ortogonales con nodos/vías limpias
        trace_col = (220, 229, 240)
        node_col = (180, 196, 214)
        paths = [
            [(20, 56), (160, 56), (190, 86), (340, 86)],
            [(width - 280, 48), (width - 140, 48), (width - 110, 78), (width - 24, 78)],
            [(40, height - 42), (210, height - 42), (240, height - 72), (380, height - 72)],
            [(width - 320, height - 54), (width - 170, height - 54), (width - 140, height - 26), (width - 20, height - 26)],
            [(width // 2 - 40, 36), (width // 2 - 40, 92), (width // 2 + 40, 140)],
        ]
        for path in paths:
            draw.line(path, fill=trace_col, width=2)
            for px, py in (path[0], path[-1]):
                draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=theme["base"], outline=node_col, width=2)
    elif tid == "bg_gold_foil":
        # Champán cálido con reflejos diagonales dorados metálicos
        for band in range(-height, width + height, 68):
            draw.polygon(
                [
                    (band, height),
                    (band + 26, height),
                    (band + height + 26, 0),
                    (band + height, 0),
                ],
                fill=(252, 246, 226),
            )
        draw.rectangle([6, 6, width - 7, height - 7], outline=(218, 184, 96), width=1)
    elif tid == "bg_nebula_void":
        # Vacío Nebular: tinta cósmica oscura con degradado índigo/violeta y campo estelar
        c_top = (10, 9, 20)
        c_mid = (26, 17, 54)
        c_bot = (14, 11, 30)
        for y in range(height):
            t = y / max(1, height - 1)
            col = _blend(c_top, c_mid, t * 1.8) if t < 0.55 else _blend(c_mid, c_bot, (t - 0.55) / 0.45)
            draw.line([(0, y), (width, y)], fill=col)

        neb = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        nd = ImageDraw.Draw(neb)
        nd.ellipse([width - 380, -90, width + 80, height + 70], fill=(109, 40, 217, 46))
        nd.ellipse([width // 4, -60, width - 120, height + 90], fill=(67, 56, 202, 34))
        nd.ellipse([-120, height // 3, 280, height + 110], fill=(139, 92, 246, 28))
        for arc_r, arc_col in ((150, (139, 92, 246, 64)), (215, (99, 102, 241, 44))):
            nd.arc(
                [width - arc_r - 70, height // 2 - arc_r, width + arc_r - 70, height // 2 + arc_r],
                start=110,
                end=290,
                fill=arc_col,
                width=2,
            )
        comp = Image.alpha_composite(img.convert("RGBA"), neb)
        img = comp.convert("RGB")
        draw = ImageDraw.Draw(img)

        star_cols = ((245, 243, 255), (196, 181, 253), (165, 243, 252), (167, 139, 250))
        for i in range(68):
            sx = (i * 173 + 29) % max(1, width - 12) + 6
            sy = (i * 97 + 41) % max(1, height - 12) + 6
            sc = star_cols[i % len(star_cols)]
            if i % 17 == 0:
                # Estrella nítida de 4 puntas
                draw.line([(sx - 3, sy), (sx + 3, sy)], fill=sc, width=1)
                draw.line([(sx, sy - 3), (sx, sy + 3)], fill=sc, width=1)
                draw.rectangle([sx - 1, sy - 1, sx + 1, sy + 1], fill=WHITE)
            elif i % 5 == 0:
                draw.rectangle([sx, sy, sx + 1, sy + 1], fill=sc)
            else:
                draw.point((sx, sy), fill=sc)
    elif tid == "bg_starlight_grid":
        # Rejilla Estelar: pizarra de medianoche con cuadrícula astrométrica y constelaciones
        c_top = (8, 13, 24)
        c_bot = (13, 23, 42)
        for y in range(height):
            t = y / max(1, height - 1)
            draw.line([(0, y), (width, y)], fill=_blend(c_top, c_bot, t))

        for x in range(0, width, 24):
            col = (25, 42, 72) if x % 96 == 0 else (15, 26, 46)
            draw.line([(x, 0), (x, height)], fill=col, width=1)
        for y in range(0, height, 24):
            col = (25, 42, 72) if y % 96 == 0 else (15, 26, 46)
            draw.line([(0, y), (width, y)], fill=col, width=1)

        # Constelaciones geométricas sutiles
        constellations = [
            [(int(width * 0.62), 62), (int(width * 0.70), 94), (int(width * 0.79), 74), (int(width * 0.88), 118)],
            [(int(width * 0.14), height - 68), (int(width * 0.24), height - 42), (int(width * 0.33), height - 76)],
        ]
        for pts in constellations:
            draw.line(pts, fill=(36, 78, 122), width=1)
            for px, py in pts:
                draw.ellipse([px - 3, py - 3, px + 3, py + 3], outline=(56, 189, 248), width=1)
                draw.point((px, py), fill=(224, 242, 254))

        for i in range(44):
            sx = (i * 191 + 53) % max(1, width - 10) + 5
            sy = (i * 83 + 23) % max(1, height - 10) + 5
            sc = (186, 230, 253) if i % 3 == 0 else (125, 162, 204)
            if i % 11 == 0:
                draw.rectangle([sx, sy, sx + 1, sy + 1], fill=(224, 242, 254))
            else:
                draw.point((sx, sy), fill=sc)

    return img


def _build_card_background(
    bg_id: str,
    width: int,
    height: int,
    *,
    custom_bg_path: str | Path | None = None,
    bg_bytes: bytes | None = None,
    bg_path: str | Path | None = None,
    dark_mode: bool = False,
    accent_hex: str | None = None,
    assets_dir: str | Path | None = None,
) -> tuple[Image.Image, dict[str, Any]]:
    """Prepara el lienzo de fondo (foto propia con velo de contraste, PNG cosmético o procedural)."""
    base_theme = get_background_theme_meta(bg_id)
    palette = _resolve_card_palette(bg_id, dark_mode=dark_mode, accent_hex=accent_hex)

    custom_file = _clean_optional_path(custom_bg_path)
    loaded: Image.Image | None = None
    is_custom_photo = False

    if custom_file is not None:
        loaded = _load_rgba_image(file_path=custom_file)
        if loaded is not None:
            is_custom_photo = True

    if loaded is None and (bg_bytes or bg_path):
        loaded = _load_rgba_image(raw_bytes=bg_bytes, file_path=bg_path)
        if loaded is not None:
            is_custom_photo = True

    if loaded is None:
        root = _resolve_assets_root(assets_dir)
        cand = root / "cosmetics" / base_theme["asset"]
        loaded = _load_rgba_image(file_path=cand)

    if loaded is not None:
        fitted = _cover_crop_rgb(loaded, width, height, bg_fill=palette["base"])
        stat = ImageStat.Stat(fitted)
        loaded_lum = sum(stat.mean) / 3.0
        max_std = max(stat.stddev)
        veil_col = palette["base"]

        if palette["is_dark"]:
            if is_custom_photo:
                # Velo oscuro adaptativo según luminancia y varianza de la foto
                veil_alpha = min(
                    0.85,
                    max(0.58, 0.48 + (loaded_lum / 255.0) * 0.35 + (0.07 if max_std > 48.0 else 0.0)),
                )
            elif bool(dark_mode) and not base_theme["is_dark"]:
                veil_alpha = 0.88
            else:
                veil_alpha = 0.78 if loaded_lum > 90.0 else 0.18
        else:
            if is_custom_photo:
                # Velo claro adaptativo para mantener JetBrains Mono nítida sobre cualquier foto
                veil_alpha = min(
                    0.84,
                    max(0.54, 0.78 - (loaded_lum / 255.0) * 0.22 + (0.08 if max_std > 48.0 else 0.0)),
                )
            else:
                veil_alpha = 0.72 if loaded_lum < 165.0 else 0.12

        veil = Image.new("RGB", (width, height), veil_col)
        blended = Image.blend(fitted, veil, veil_alpha)
        if is_custom_photo:
            palette["has_custom_bg"] = True
        return blended, palette

    proc = _render_procedural_background(base_theme["id"], width, height)
    if bool(dark_mode):
        if base_theme["id"] == "bg_default":
            # Lienzo oscuro editorial puro (#0B0B0C) con trazos arquitectónicos sutiles
            ed = Image.new("RGB", (width, height), palette["base"])
            edraw = ImageDraw.Draw(ed)
            edraw.line([(width - 210, 0), (width, 210)], fill=(19, 19, 22), width=2)
            edraw.line([(width - 150, 0), (width, 150)], fill=(24, 24, 28), width=1)
            for ox in range(28, width - 20, 64):
                edraw.point((ox, height - 16), fill=(39, 39, 44))
            return ed, palette
        veil_alpha = 0.32 if base_theme["is_dark"] else 0.88
        proc = Image.blend(proc, Image.new("RGB", (width, height), palette["base"]), veil_alpha)
    return proc, palette


def _apply_preview_watermark(
    img: Image.Image,
    preview_watermark: str | None,
    *,
    is_dark: bool = False,
    accent: tuple[int, int, int] = INK,
    compact: bool = False,
    lang: str = "es",
) -> Image.Image:
    """Superpone una marca de agua diagonal tenue + etiqueta de esquina para vistas previas."""
    wm = str(preview_watermark or "").strip()
    if not wm:
        return img

    code = _lang_code(lang)
    w, h = img.size
    base_rgba = img.convert("RGBA")

    # 1) Marca de agua diagonal tenue repetida sin obstruir datos
    diag_s = int(math.hypot(w, h)) + 160
    diag = Image.new("RGBA", (diag_s, diag_s), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(diag)
    f_diag = _font(10 if compact else 14, weight="bold", lang=code)
    wm_upper = wm.upper()
    tw_d = max(48, _text_w(ddraw, wm_upper, f_diag))
    step_x = tw_d + (42 if compact else 78)
    step_y = 32 if compact else 64
    diag_col = (244, 244, 245, 24) if is_dark else (11, 11, 15, 21)

    row_idx = 0
    for yy in range(0, diag_s, step_y):
        x_off = (step_x // 2) if (row_idx % 2 == 1) else 0
        for xx in range(-step_x, diag_s + step_x, step_x):
            ddraw.text((xx + x_off, yy), wm_upper, fill=diag_col, font=f_diag)
        row_idx += 1

    rotated = diag.rotate(-16, resample=Image.Resampling.BICUBIC)
    rx0 = max(0, (rotated.width - w) // 2)
    ry0 = max(0, (rotated.height - h) // 2)
    cropped_wm = rotated.crop((rx0, ry0, rx0 + w, ry0 + h))
    base_rgba.alpha_composite(cropped_wm)

    # 2) Etiqueta sutil y nítida en la esquina inferior derecha
    badge_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(badge_layer)
    f_tag = _font(8 if compact else 10, weight="bold", lang=code)
    max_tag_w = max(80, (w - 20) if compact else min(340, w - 48))
    tag_txt = _clip_px(bdraw, wm_upper, f_tag, max_tag_w)
    tb = bdraw.textbbox((0, 0), tag_txt or "PREVIEW", font=f_tag)
    tw_b = _text_w(bdraw, tag_txt, f_tag)
    th_b = max(7 if compact else 9, int(tb[3] - tb[1]))

    pad_x = 6 if compact else 8
    pad_y = 2 if compact else 3
    stripe_w = 3
    bw = stripe_w + tw_b + pad_x * 2
    bh = th_b + pad_y * 2
    bx = (w - bw - 5) if compact else (w - 24 - bw)
    by = (h - bh - 2) if compact else (h - bh - 3)

    pill_bg = (24, 24, 28, 236) if is_dark else (15, 15, 20, 228)
    pill_border = (*accent, 235)
    bdraw.rectangle([bx, by, bx + bw, by + bh], fill=pill_bg, outline=pill_border, width=1)
    bdraw.rectangle([bx, by, bx + stripe_w, by + bh], fill=(*accent, 255))
    bdraw.text(
        (bx + stripe_w + pad_x, by + pad_y - tb[1]),
        tag_txt,
        fill=(244, 244, 245, 255),
        font=f_tag,
    )
    base_rgba.alpha_composite(badge_layer)
    return base_rgba.convert("RGB")


# ---------------------------------------------------------------------------
# 1. XP / Rank Card (`render_xp_card`, 920x300)
# ---------------------------------------------------------------------------


def render_xp_card(
    *,
    username: str,
    display_name: str = "",
    avatar_bytes: bytes | None = None,
    level: int = 1,
    xp: int = 0,
    next_xp: int = 100,
    total_xp: int | None = None,
    global_rank: int | None = None,
    credits: int = 0,
    shards: int = 0,
    server_level: int | None = None,
    server_xp: int | None = None,
    server_next_xp: int | None = None,
    server_rank: int | None = None,
    server_name: str = "",
    active_pet: PetCardData | dict[str, Any] | None = None,
    equipped_bg: str = "bg_default",
    equipped_badge: str | None = None,
    equipped_badges: Sequence[str] | None = None,
    badge_label: str = "",
    badge_bytes: bytes | None = None,
    badge_path: str | Path | None = None,
    bg_bytes: bytes | None = None,
    bg_path: str | Path | None = None,
    custom_bg_path: str | Path | None = None,
    accent_hex: str | None = None,
    dark_mode: bool = False,
    preview_watermark: str | None = None,
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza la tarjeta de XP y rango global (`920x300` PNG)."""
    code = _lang_code(lang)
    W, H = 920, 300
    PAD = 24

    img, theme = _build_card_background(
        equipped_bg,
        W,
        H,
        custom_bg_path=custom_bg_path,
        bg_bytes=bg_bytes,
        bg_path=bg_path,
        dark_mode=dark_mode,
        accent_hex=accent_hex,
        assets_dir=assets_dir,
    )
    draw = ImageDraw.Draw(img)

    is_dark = bool(theme["is_dark"])
    ink = theme["ink"]
    body = theme["body"]
    muted = theme["muted"]
    surface = theme["surface"]
    line = theme["line"]
    border = theme["border"]
    track = theme["track"]
    accent = theme["accent"]
    accent_fg = theme["accent_fg"]
    accent_outline = theme["accent_outline"]

    f_hdr = _font(12, weight="bold", lang=code)
    f_name = _font(23, weight="bold", lang=code)
    f_handle = _font(13, weight="regular", lang=code)
    f_lvl_lbl = _font(10, weight="bold", lang=code)
    f_lvl_num = _font(22, weight="bold", lang="en")
    f_small_b = _font(11, weight="bold", lang=code)
    f_small = _font(11, weight="regular", lang=code)
    f_num = _font(14, weight="bold", lang="en")

    # Marco exterior y barra superior
    draw.rectangle([0, 0, W - 1, H - 1], outline=border, width=2)
    draw.rectangle([0, 0, W - 1, 34], fill=theme["header_bg"])
    if theme.get("has_custom_accent") or bool(dark_mode):
        draw.line([(1, 34), (W - 2, 34)], fill=accent if theme.get("has_custom_accent") else line, width=1)
    draw.text((PAD, 10), _tr(code, "xp_hdr"), fill=theme["header_fg"], font=f_hdr)
    hdr_theme_lbl = "CUSTOM" if theme.get("has_custom_bg") else ("DARK" if bool(dark_mode) and theme["id"] == "bg_default" else theme["name"])
    right_hdr = f"{hdr_theme_lbl}  //  {code.upper()}"
    rw = _text_w(draw, right_hdr, f_hdr)
    draw.text((W - PAD - rw, 10), right_hdr, fill=theme["header_fg"], font=f_hdr)

    # Avatar circular izquierdo (108x108)
    av_x, av_y, av_size = PAD, 54, 108
    _paste_circular_avatar(
        img,
        draw,
        av_x,
        av_y,
        av_size,
        avatar_bytes,
        display_name or username,
        ring_color=accent if theme.get("has_custom_accent") else border,
        bg_color=surface,
    )

    # Bloque de nivel global + rango arriba a la derecha
    lvl_val = max(0, int(level))
    box_w = 168
    box_x = W - PAD - box_w
    box_y = 50
    box_h = 64
    draw.rectangle([box_x, box_y, box_x + box_w, box_y + box_h], fill=surface, outline=border, width=1)
    draw.rectangle([box_x, box_y, box_x + 4, box_y + box_h], fill=accent)

    draw.text((box_x + 14, box_y + 8), f"{_tr(code, 'global')} {_tr(code, 'lvl')}", fill=muted, font=f_lvl_lbl)
    lvl_str = str(lvl_val)

    if global_rank is not None and int(global_rank) > 0:
        rank_txt = f"#{int(global_rank)}"
        rk_w = _text_w(draw, rank_txt, f_num) + 14
        rk_x = box_x + box_w - rk_w - 10
        draw.text((box_x + 14, box_y + 24), _clip_px(draw, lvl_str, f_lvl_num, max(28, rk_x - (box_x + 20))), fill=ink, font=f_lvl_num)
        draw.rectangle([rk_x, box_y + 28, rk_x + rk_w, box_y + 52], fill=accent, outline=accent_outline, width=1)
        draw.text((rk_x + 7, box_y + 32), rank_txt, fill=accent_fg, font=f_num)
        rl_w = _text_w(draw, _tr(code, "rank"), f_lvl_lbl)
        draw.text((box_x + box_w - rl_w - 10, box_y + 8), _tr(code, "rank"), fill=muted, font=f_lvl_lbl)
    else:
        draw.text((box_x + 14, box_y + 24), _clip_px(draw, lvl_str, f_lvl_num, box_w - 24), fill=ink, font=f_lvl_num)

    # Fila horizontal de hasta 4 insignias (32x32 pixel-art NEAREST) alineada a la izquierda del bloque de nivel
    badge_ids = _normalize_badge_ids(equipped_badge, equipped_badges, max_badges=4)
    badge_sprites: list[Image.Image] = []
    if badge_ids:
        for idx, bid in enumerate(badge_ids):
            b_sp = _load_badge_sprite(
                badge_id=bid,
                size=32,
                badge_bytes=badge_bytes if idx == 0 else None,
                badge_path=badge_path if idx == 0 else None,
                assets_dir=assets_dir,
            )
            if b_sp is not None:
                badge_sprites.append(b_sp)
    elif badge_bytes or badge_path:
        b_sp = _load_badge_sprite(
            badge_id=None,
            size=32,
            badge_bytes=badge_bytes,
            badge_path=badge_path,
            assets_dir=assets_dir,
        )
        if b_sp is not None:
            badge_sprites.append(b_sp)

    badge_slot = 36
    badge_gap = 6
    badge_right_limit = box_x - 16
    if badge_sprites:
        row_total_w = len(badge_sprites) * badge_slot + (len(badge_sprites) - 1) * badge_gap
        bx_start = box_x - 14 - row_total_w
        by_slot = box_y + (box_h - badge_slot) // 2
        for idx, b_sp in enumerate(badge_sprites):
            sx = bx_start + idx * (badge_slot + badge_gap)
            draw.rectangle(
                [sx, by_slot, sx + badge_slot, by_slot + badge_slot],
                fill=surface,
                outline=border,
                width=1,
            )
            bw, bh = b_sp.size
            img.paste(b_sp, (sx + (badge_slot - bw) // 2, by_slot + (badge_slot - bh) // 2), b_sp)
        badge_right_limit = bx_start - 14

    # Identidad del usuario (centro)
    info_x = av_x + av_size + 22
    max_name_w = max(140, badge_right_limit - info_x)
    shown_name = _clip_px(draw, display_name or username, f_name, max_name_w)
    _draw_text(img, draw, (info_x, 52), shown_name, f_name, ink)

    handle_txt = f"@{username}" if username else ""
    if badge_label:
        handle_txt = f"{handle_txt}  ·  {badge_label}" if handle_txt else badge_label
    elif badge_ids:
        tags = [f"[{b.replace('badge_', '').replace('_', ' ').upper()}]" for b in badge_ids[:2]]
        if len(badge_ids) > 2:
            tags.append(f"+{len(badge_ids) - 2}")
        tag_str = " ".join(tags)
        handle_txt = f"{handle_txt}  ·  {tag_str}" if handle_txt else tag_str
    _draw_text(img, draw, (info_x, 86), _clip_px(draw, handle_txt, f_handle, max_name_w), f_handle, muted)

    # Barra de progreso XP global
    cur_xp = max(0, int(xp))
    req_xp = max(1, int(next_xp))
    ratio = min(1.0, cur_xp / float(req_xp))
    pct = int(round(ratio * 100))

    bar_x = info_x
    bar_w = W - PAD - bar_x
    bar_y = 136
    xp_lbl = f"XP  {_format_num(cur_xp)} / {_format_num(req_xp)}"
    if total_xp is not None and int(total_xp) > 0:
        xp_lbl += f"  ({_format_num(int(total_xp))} TOT)"
    draw.text((bar_x, bar_y - 18), _clip_px(draw, xp_lbl, f_small_b, bar_w - 54), fill=body, font=f_small_b)
    pct_txt = f"{pct}%"
    pw = _text_w(draw, pct_txt, f_small_b)
    draw.text((bar_x + bar_w - pw, bar_y - 18), pct_txt, fill=ink, font=f_small_b)
    _draw_progress_bar(draw, bar_x, bar_y, bar_w, 18, ratio, track_fill=track, bar_fill=accent, outline=border)

    # Separador horizontal
    div_y = 178
    draw.line([(PAD, div_y), (W - PAD, div_y)], fill=line, width=1)

    # Fila inferior modular (3 bloques limpios: Economía, Servidor opcional, Mascota activa)
    row_y = 192
    row_h = 84
    gap = 14
    has_server = server_level is not None or server_xp is not None
    total_w = W - PAD * 2

    if has_server:
        w_eco = 250
        w_srv = 290
        w_pet = total_w - w_eco - w_srv - gap * 2
    else:
        w_eco = 360
        w_srv = 0
        w_pet = total_w - w_eco - gap

    # Bloque 1: Créditos & Shards
    draw.rectangle([PAD, row_y, PAD + w_eco, row_y + row_h], fill=surface, outline=line, width=1)
    half_eco = w_eco // 2
    draw.line([(PAD + half_eco, row_y + 12), (PAD + half_eco, row_y + row_h - 12)], fill=line, width=1)

    _draw_currency_icon(draw, PAD + 22, row_y + 26, 8, "credit")
    draw.text((PAD + 38, row_y + 18), _clip_px(draw, _tr(code, "credits"), f_lvl_lbl, half_eco - 44), fill=muted, font=f_lvl_lbl)
    draw.text((PAD + 16, row_y + 46), _clip_px(draw, _format_num(credits), f_num, half_eco - 24), fill=ink, font=f_num)

    sx0 = PAD + half_eco
    _draw_currency_icon(draw, sx0 + 22, row_y + 26, 8, "shard")
    draw.text((sx0 + 38, row_y + 18), _clip_px(draw, _tr(code, "shards"), f_lvl_lbl, half_eco - 44), fill=muted, font=f_lvl_lbl)
    draw.text((sx0 + 16, row_y + 46), _clip_px(draw, _format_num(shards), f_num, half_eco - 24), fill=ink, font=f_num)

    cur_x = PAD + w_eco + gap

    # Bloque 2 (opcional): Nivel / Puntuación del Servidor
    if has_server:
        draw.rectangle([cur_x, row_y, cur_x + w_srv, row_y + row_h], fill=surface, outline=line, width=1)
        srv_title = f"{_tr(code, 'server')} · {server_name}" if server_name else _tr(code, "server")
        draw.text((cur_x + 14, row_y + 12), _clip_px(draw, srv_title.upper(), f_lvl_lbl, w_srv - 28), fill=muted, font=f_lvl_lbl)
        s_lvl = int(server_level or 0)
        s_main = f"{_tr(code, 'lvl')} {s_lvl}"
        if server_rank is not None and int(server_rank) > 0:
            s_main += f"  ·  #{int(server_rank)}"
        draw.text((cur_x + 14, row_y + 30), _clip_px(draw, s_main, f_num, w_srv - 28), fill=ink, font=f_num)

        s_xp = max(0, int(server_xp or 0))
        s_next = max(1, int(server_next_xp or 100))
        s_ratio = min(1.0, s_xp / float(s_next)) if server_next_xp else 0.0
        srv_bar_fill = _blend(accent, body, 0.25) if theme.get("has_custom_accent") else body
        if server_next_xp:
            _draw_progress_bar(draw, cur_x + 14, row_y + 58, w_srv - 28, 10, s_ratio, track_fill=track, bar_fill=srv_bar_fill, outline=border)
        else:
            draw.text((cur_x + 14, row_y + 56), f"{_format_num(s_xp)} XP", fill=muted, font=f_small)
        cur_x += w_srv + gap

    # Bloque 3: Mini-badge de Mascota Activa
    draw.rectangle([cur_x, row_y, cur_x + w_pet, row_y + row_h], fill=surface, outline=line, width=1)
    if active_pet is not None:
        p_sid = str(_get_field(active_pet, "species_id", "") or "")
        p_nick = str(_get_field(active_pet, "nickname", "") or "")
        p_sname = str(_get_field(active_pet, "species_name", "") or _get_field(active_pet, "name", "") or p_sid)
        p_name = p_nick or p_sname or "Pet"
        p_lvl = max(1, int(_get_field(active_pet, "level", 1) or 1))
        p_rar = _norm_rarity(_get_field(active_pet, "rarity", "common"))
        p_var = _norm_pet_variant(_get_field(active_pet, "visual_variant", "normal"))
        p_cav = _get_field(active_pet, "custom_avatar_path")
        r_style = _rarity_card_colors(p_rar, is_dark=is_dark, surface=surface)

        draw.rectangle([cur_x, row_y, cur_x + 4, row_y + row_h], fill=r_style["text_accent"])
        sp_box = 68
        sp_x = cur_x + 12
        sp_y = row_y + (row_h - sp_box) // 2
        draw.rectangle([sp_x, sp_y, sp_x + sp_box, sp_y + sp_box], fill=r_style["bg"], outline=r_style["border"], width=1)
        sprite, _ = _load_pet_sprite(
            species_id=p_sid or p_name,
            size=64,
            rarity=p_rar,
            sprite_bytes=_get_field(active_pet, "sprite_bytes"),
            sprite_path=_get_field(active_pet, "sprite_path"),
            custom_avatar_path=p_cav,
            visual_variant=p_var,
            assets_dir=assets_dir,
        )
        img.paste(sprite, (sp_x + (sp_box - sprite.width) // 2, sp_y + (sp_box - sprite.height) // 2), sprite)

        tx = sp_x + sp_box + 12
        max_ptw = max(80, cur_x + w_pet - tx - 12)
        draw.text((tx, row_y + 12), _tr(code, "active_pet"), fill=muted, font=f_lvl_lbl)
        _draw_text(img, draw, (tx, row_y + 28), _clip_px(draw, p_name, f_num, max_ptw), f_num, ink)
        meta_line = f"{_tr(code, 'lvl')} {p_lvl}  ·  {_rarity_label(p_rar, code)}"
        if p_var != "normal":
            meta_line += f"  ·  {p_var.upper()}"
        draw.text((tx, row_y + 54), _clip_px(draw, meta_line, f_small_b, max_ptw), fill=r_style["text_accent"], font=f_small_b)
    else:
        draw.text((cur_x + 16, row_y + 18), _tr(code, "active_pet"), fill=muted, font=f_lvl_lbl)
        draw.text((cur_x + 16, row_y + 42), _tr(code, "no_pet"), fill=muted, font=f_num)

    if preview_watermark:
        img = _apply_preview_watermark(
            img,
            preview_watermark,
            is_dark=is_dark,
            accent=accent,
            compact=False,
            lang=code,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 2. Level-Up Toast (`render_levelup_card`, 360x74 — ultra-compact minimal)
# ---------------------------------------------------------------------------


def render_levelup_card(
    *,
    username: str,
    display_name: str = "",
    avatar_bytes: bytes | None = None,
    old_level: int = 1,
    new_level: int = 2,
    scope: str = "global",
    server_name: str = "",
    reward_role: str = "",
    reward_credits: int = 0,
    reward_shards: int = 0,
    reward_text: str = "",
    equipped_bg: str = "bg_default",
    accent_hex: str | None = None,
    dark_mode: bool = False,
    preview_watermark: str | None = None,
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza una notificación ultra-compacta y minimalista de subida de nivel (`360x74` PNG)."""
    code = _lang_code(lang)
    W, H = 360, 74
    PAD = 14

    pal = _resolve_card_palette(equipped_bg, dark_mode=dark_mode, accent_hex=accent_hex)
    is_dark = bool(pal["is_dark"])
    bg = pal["base"] if is_dark else WHITE
    ink = pal["ink"]
    muted = pal["muted"]
    line = pal["border"] if bool(dark_mode) else pal["line"]
    accent = pal["accent"]
    pill_fg = pal["accent_fg"]
    pill_outline = pal["accent_outline"]

    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    # Borde minimalista de 1px + filete izquierdo sutil cuando hay acento personalizado
    draw.rectangle([0, 0, W - 1, H - 1], outline=line, width=1)
    if pal.get("has_custom_accent") or bool(dark_mode):
        draw.rectangle([0, 0, 2, H - 1], fill=accent)

    # Avatar circular compacto (42x42)
    av_size = 42
    av_x = PAD
    av_y = (H - av_size) // 2
    _paste_circular_avatar(
        img,
        draw,
        av_x,
        av_y,
        av_size,
        avatar_bytes,
        display_name or username,
        ring_color=accent if pal.get("has_custom_accent") else line,
        bg_color=pal["surface"] if is_dark else bg,
    )

    f_name = _font(14, weight="bold", lang=code)
    f_sub = _font(10, weight="medium", lang=code)
    f_lvl = _font(13, weight="bold", lang="en")

    # Chip minimalista derecha: LVL 14 -> 15
    lvl_txt = f"{_tr(code, 'lvl')} {int(old_level)}→{int(new_level)}"
    ltw = _text_w(draw, lvl_txt, f_lvl)
    has_wm = bool(preview_watermark and str(preview_watermark).strip())
    pill_w = ltw + 18
    pill_h = 28
    pill_x = W - PAD - pill_w
    pill_y = 14 if has_wm else (H - pill_h) // 2
    draw.rectangle([pill_x, pill_y, pill_x + pill_w, pill_y + pill_h], fill=accent, outline=pill_outline, width=1)
    tb = draw.textbbox((0, 0), lvl_txt, font=f_lvl)
    th = tb[3] - tb[1]
    draw.text(
        (pill_x + 9, pill_y + (pill_h - th) // 2 - tb[1]),
        lvl_txt,
        fill=pill_fg,
        font=f_lvl,
    )

    # Columna central: 2 líneas limpias (Nombre + Ámbito/Recompensa)
    tx = av_x + av_size + 12
    max_tw = max(36, pill_x - tx - 10)

    uname = _clip_px(draw, display_name or username, f_name, max_tw)
    _draw_text(img, draw, (tx, 14 if has_wm else 17), uname, f_name, ink)

    is_server = str(scope or "global").strip().lower() in ("server", "guild", "local")
    scope_txt = _tr(code, "server") if is_server else _tr(code, "global")

    rew_parts: list[str] = []
    if reward_role:
        r_clean = reward_role if reward_role.startswith("@") else f"@{reward_role}"
        rew_parts.append(r_clean)
    if reward_credits and int(reward_credits) > 0:
        rew_parts.append(f"+{_format_num(int(reward_credits))} CR")
    if reward_shards and int(reward_shards) > 0:
        rew_parts.append(f"+{_format_num(int(reward_shards))} SH")
    if reward_text:
        rew_parts.append(str(reward_text).strip())

    if rew_parts:
        sub_line = f"{scope_txt} · " + " · ".join(rew_parts)
    else:
        sub_line = f"{scope_txt} · {_tr(code, 'levelup')}"

    _draw_text(img, draw, (tx, 37 if has_wm else 41), _clip_px(draw, sub_line, f_sub, max_tw), f_sub, muted)

    if preview_watermark:
        img = _apply_preview_watermark(
            img,
            preview_watermark,
            is_dark=is_dark,
            accent=accent,
            compact=True,
            lang=code,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 3. Pet Panel Card (`render_pet_card`, 820x340)
# ---------------------------------------------------------------------------


def render_pet_card(
    pet: PetCardData | dict[str, Any] | None = None,
    *,
    species_id: str = "",
    species_name: str = "",
    nickname: str = "",
    rarity: str = "common",
    level: int = 1,
    xp: int = 0,
    next_xp: int = 100,
    affection: int = 100,
    hunger: int = 100,
    hygiene: int = 100,
    stat_atk: int = 10,
    stat_def: int = 10,
    stat_hunt: int = 10,
    stat_res: int = 10,
    stat_points: int = 0,
    element: str = "",
    is_active: bool = False,
    status_text: str = "",
    sprite_path: str | Path | None = None,
    sprite_bytes: bytes | None = None,
    custom_avatar_path: str | Path | None = None,
    visual_variant: str = "normal",
    accent_hex: str | None = None,
    dark_mode: bool = False,
    preview_watermark: str | None = None,
    owner_name: str = "",
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza el panel de mascota (`820x340` PNG) con sprite, cuidados y 4 stats RPG."""
    code = _lang_code(lang)
    W, H = 820, 340
    PAD = 24

    # Resolución combinada desde objeto `pet` o kwargs explícitos
    p_sid = species_id or str(_get_field(pet, "species_id", "") or "pet")
    p_sname = species_name or str(_get_field(pet, "species_name", "") or _get_field(pet, "name", "") or p_sid)
    p_nick = nickname or str(_get_field(pet, "nickname", "") or "")
    p_rar = _norm_rarity(rarity if pet is None else _get_field(pet, "rarity", rarity))
    p_lvl = max(1, int(_get_field(pet, "level", level) if pet is not None else level))
    p_xp = max(0, int(_get_field(pet, "xp", xp) if pet is not None else xp))
    p_next = max(1, int(_get_field(pet, "next_xp", next_xp) if pet is not None else next_xp))
    p_aff = max(0, min(100, int(_get_field(pet, "affection", affection) if pet is not None else affection)))
    p_hun = max(0, min(100, int(_get_field(pet, "hunger", hunger) if pet is not None else hunger)))
    p_hyg = max(0, min(100, int(_get_field(pet, "hygiene", hygiene) if pet is not None else hygiene)))
    p_atk = int(_get_field(pet, "stat_atk", stat_atk) if pet is not None else stat_atk)
    p_def = int(_get_field(pet, "stat_def", stat_def) if pet is not None else stat_def)
    p_hunt = int(_get_field(pet, "stat_hunt", stat_hunt) if pet is not None else stat_hunt)
    p_res = int(_get_field(pet, "stat_res", stat_res) if pet is not None else stat_res)
    p_pts = max(0, int(_get_field(pet, "stat_points", stat_points) if pet is not None else stat_points))
    p_elem = element or str(_get_field(pet, "element", "") or "")
    p_active = bool(is_active or _get_field(pet, "is_active", False))
    p_status = status_text or str(_get_field(pet, "status_text", "") or "")
    p_spath = sprite_path or _get_field(pet, "sprite_path")
    p_sbytes = sprite_bytes or _get_field(pet, "sprite_bytes")
    p_cavatar = custom_avatar_path or _get_field(pet, "custom_avatar_path")

    kw_var = _norm_pet_variant(visual_variant)
    p_variant = kw_var if kw_var != "normal" else _norm_pet_variant(_get_field(pet, "visual_variant", "normal"))

    pal = _resolve_card_palette("bg_default", dark_mode=dark_mode, accent_hex=accent_hex)
    is_dark = bool(pal["is_dark"])
    bg_col = pal["base"]
    surface = pal["surface"]
    ink = pal["ink"]
    body = pal["body"]
    muted = pal["muted"]
    line = pal["line"]
    border = pal["border"]
    track = pal["track"]

    r_style = _rarity_card_colors(p_rar, is_dark=is_dark, surface=surface)
    has_custom_acc = bool(pal.get("has_custom_accent"))
    accent_main = pal["accent"] if has_custom_acc else r_style["text_accent"]
    lvl_pill_bg = pal["accent"]
    lvl_pill_fg = pal["accent_fg"]
    lvl_pill_outline = pal["accent_outline"]

    img = Image.new("RGB", (W, H), bg_col)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(12, weight="bold", lang=code)
    f_name = _font(23, weight="bold", lang=code)
    f_sub = _font(12, weight="regular", lang=code)
    f_lbl = _font(11, weight="bold", lang=code)
    f_val = _font(11, weight="bold", lang="en")
    f_stat = _font(18, weight="bold", lang="en")
    f_tag = _font(10, weight="bold", lang=code)

    # Marco y cabecera superior
    draw.rectangle([0, 0, W - 1, H - 1], outline=border, width=2)
    draw.rectangle([0, 0, W - 1, 34], fill=pal["header_bg"])
    if has_custom_acc or is_dark:
        draw.line([(1, 34), (W - 2, 34)], fill=pal["accent"] if has_custom_acc else line, width=1)
    draw.text((PAD, 10), _tr(code, "pet_hdr"), fill=pal["header_fg"], font=f_hdr)
    right_hdr = owner_name if owner_name else (p_elem.upper() if p_elem else p_sid.upper())
    clipped_rhdr = _clip_px(draw, right_hdr, f_hdr, 340)
    rw = _text_w(draw, clipped_rhdr, f_hdr)
    _draw_text(img, draw, (W - PAD - rw, 10), clipped_rhdr, f_hdr, muted if is_dark else (210, 214, 222))

    # Caja showcase izquierda (220x220)
    box_x, box_y, box_s = PAD, 52, 220
    draw.rectangle([box_x, box_y, box_x + box_s, box_y + box_s], fill=r_style["bg"], outline=r_style["border"], width=2)
    # Esquinas decorativas sutiles
    corner_col = pal["accent"] if has_custom_acc else r_style["text_accent"]
    draw.rectangle([box_x, box_y, box_x + 6, box_y + 6], fill=corner_col)
    draw.rectangle([box_x + box_s - 6, box_y + box_s - 6, box_x + box_s, box_y + box_s], fill=corner_col)

    has_src = has_real_or_placeholder(p_sbytes, p_spath, p_sid, assets_dir, custom_avatar_path=p_cavatar)
    sprite, has_real_sprite = _load_pet_sprite(
        species_id=p_sid,
        size=192 if has_src else 128,
        rarity=p_rar,
        sprite_bytes=p_sbytes,
        sprite_path=p_spath,
        custom_avatar_path=p_cavatar,
        visual_variant=p_variant,
        assets_dir=assets_dir,
    )
    if has_real_sprite:
        sx = box_x + (box_s - sprite.width) // 2
        sy = box_y + (box_s - sprite.height) // 2
        img.paste(sprite, (sx, sy), sprite)
    else:
        sx = box_x + (box_s - sprite.width) // 2
        sy = box_y + 18
        img.paste(sprite, (sx, sy), sprite)
        sp_lbl = _clip_px(draw, p_sname.upper(), f_lbl, box_s - 20)
        sw = _text_w(draw, sp_lbl, f_lbl)
        draw.text((box_x + (box_s - sw) // 2, box_y + box_s - 46), sp_lbl, fill=ink, font=f_lbl)
        rlbl = _rarity_label(p_rar, code)
        rw2 = _text_w(draw, rlbl, f_tag) + 14
        rx2 = box_x + (box_s - rw2) // 2
        draw.rectangle([rx2, box_y + box_s - 28, rx2 + rw2, box_y + box_s - 10], fill=r_style["pill_bg"])
        draw.text((rx2 + 7, box_y + box_s - 25), rlbl, fill=r_style["pill_fg"], font=f_tag)

    if p_variant != "normal":
        v_lbl = p_variant.upper()
        vw_tag = _text_w(draw, v_lbl, f_tag) + 12
        v_bg = (250, 204, 21) if p_variant == "shiny" else lvl_pill_bg
        v_fg = _wcag_contrast_fg(v_bg)
        draw.rectangle([box_x + 8, box_y + 8, box_x + 8 + vw_tag, box_y + 24], fill=v_bg, outline=border, width=1)
        draw.text((box_x + 14, box_y + 10), v_lbl, fill=v_fg, font=f_tag)

    # Columna derecha: Nombre, rareza, nivel, XP, 3 barras de cuidado, 4 stats RPG
    rx = box_x + box_s + 24
    rw_col = W - PAD - rx

    # Rarity pill + Level badge a la derecha de la cabecera
    lvl_txt = f"{_tr(code, 'lvl')} {p_lvl}"
    rar_txt = _rarity_label(p_rar, code)
    lvl_w = _text_w(draw, lvl_txt, f_lbl) + 16
    rar_w = _text_w(draw, rar_txt, f_lbl) + 16
    draw.rectangle([W - PAD - lvl_w, 52, W - PAD, 76], fill=lvl_pill_bg, outline=lvl_pill_outline, width=1)
    draw.text((W - PAD - lvl_w + 8, 57), lvl_txt, fill=lvl_pill_fg, font=f_lbl)
    rar_x = W - PAD - lvl_w - 8 - rar_w
    draw.rectangle([rar_x, 52, rar_x + rar_w, 76], fill=r_style["pill_bg"])
    draw.text((rar_x + 8, 57), rar_txt, fill=r_style["pill_fg"], font=f_lbl)

    title_str = p_nick if p_nick else p_sname
    max_title = max(120, rar_x - rx - 10)
    _draw_text(img, draw, (rx, 48), _clip_px(draw, title_str, f_name, max_title), f_name, ink)

    sub_parts = [p_sname] if p_nick and p_nick.lower() != p_sname.lower() else [p_sid]
    if p_elem:
        sub_parts.append(p_elem.upper())
    if p_variant != "normal":
        sub_parts.append(p_variant.upper())
    if p_pts > 0:
        sub_parts.append(_tr(code, "stat_pts", n=p_pts))
    _draw_text(img, draw, (rx, 78), _clip_px(draw, "  ·  ".join(sub_parts), f_sub, rw_col), f_sub, muted)

    # Barra XP de mascota
    xp_ratio = min(1.0, p_xp / float(p_next))
    draw.text((rx, 102), f"XP  {_format_num(p_xp)} / {_format_num(p_next)}", fill=body, font=f_lbl)
    xp_pct = f"{int(round(xp_ratio * 100))}%"
    draw.text((rx + rw_col - _text_w(draw, xp_pct, f_val), 102), xp_pct, fill=ink, font=f_val)
    _draw_progress_bar(draw, rx, 118, rw_col, 10, xp_ratio, track_fill=track, bar_fill=accent_main, outline=border)

    # 3 barras de cuidado (Cariño, Hambre, Higiene)
    care_rows = [
        (_tr(code, "affection"), p_aff, CARE_AFFECTION),
        (_tr(code, "hunger"), p_hun, CARE_HUNGER),
        (_tr(code, "hygiene"), p_hyg, CARE_HYGIENE),
    ]
    cy = 140
    lbl_w = 88
    val_w = 40
    cbar_w = rw_col - lbl_w - val_w - 8
    low_care_col = (248, 113, 113) if is_dark else HP_LOW
    for cname, cval, ccolor in care_rows:
        draw.text((rx, cy), _clip_px(draw, cname, f_lbl, lbl_w - 4), fill=body, font=f_lbl)
        _draw_progress_bar(draw, rx + lbl_w, cy + 1, cbar_w, 12, cval / 100.0, track_fill=track, bar_fill=ccolor, outline=border)
        vtxt = f"{cval}%"
        vw = _text_w(draw, vtxt, f_val)
        draw.text((rx + rw_col - vw, cy), vtxt, fill=ink if cval >= 25 else low_care_col, font=f_val)
        cy += 22

    # 4 chips de stats RPG (ATK, DEF, CAZA, RES)
    stat_y = 216
    stat_h = 56
    stat_gap = 10
    chip_w = (rw_col - stat_gap * 3) // 4
    stats = [
        (_tr(code, "atk"), p_atk),
        (_tr(code, "def"), p_def),
        (_tr(code, "hunt"), p_hunt),
        (_tr(code, "res"), p_res),
    ]
    for idx, (slbl, sval) in enumerate(stats):
        sx = rx + idx * (chip_w + stat_gap)
        draw.rectangle([sx, stat_y, sx + chip_w, stat_y + stat_h], fill=surface, outline=border, width=1)
        draw.rectangle([sx, stat_y, sx + chip_w, stat_y + 3], fill=accent_main)
        draw.text((sx + 10, stat_y + 9), slbl, fill=muted, font=f_tag)
        draw.text((sx + 10, stat_y + 26), str(sval), fill=ink, font=f_stat)

    # Pie de estado inferior
    foot_y = 286
    draw.rectangle([PAD, foot_y, W - PAD, H - 18], fill=surface, outline=line, width=1)
    fx = PAD + 12
    if p_active:
        fx, _, _ = _draw_pill(
            draw,
            fx,
            foot_y + 7,
            _tr(code, "active"),
            f_tag,
            fill=lvl_pill_bg,
            outline=lvl_pill_outline,
            fg=lvl_pill_fg,
            pad_x=7,
            pad_y=3,
        )
    foot_txt = p_status if p_status else (_tr(code, "active_pet") if p_active else _tr(code, "resting"))
    _draw_text(img, draw, (fx + 4, foot_y + 10), _clip_px(draw, foot_txt, f_sub, W - PAD - fx - 18), f_sub, body)

    if preview_watermark:
        img = _apply_preview_watermark(
            img,
            preview_watermark,
            is_dark=is_dark,
            accent=pal["accent"],
            compact=False,
            lang=code,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def has_real_or_placeholder(
    sprite_bytes: bytes | None,
    sprite_path: str | Path | None,
    species_id: str,
    assets_dir: str | Path | None,
    *,
    custom_avatar_path: str | Path | None = None,
) -> bool:
    if _clean_optional_path(custom_avatar_path) is not None:
        return True
    if sprite_bytes:
        return True
    if _clean_optional_path(sprite_path) is not None:
        return True
    if species_id and (_resolve_assets_root(assets_dir) / "pets" / f"{species_id}.png").is_file():
        return True
    return False


# ---------------------------------------------------------------------------
# 4. Battle / VS Card (`render_battle_card`, 880x360)
# ---------------------------------------------------------------------------


def _hp_color(ratio: float) -> tuple[int, int, int]:
    if ratio > 0.5:
        return HP_HIGH
    if ratio > 0.2:
        return HP_MID
    return HP_LOW


def render_battle_card(
    *,
    pet_a: BattlePetData | dict[str, Any],
    pet_b: BattlePetData | dict[str, Any],
    winner: str | None = None,
    elo_delta_a: int | None = None,
    elo_delta_b: int | None = None,
    elo_a: int | None = None,
    elo_b: int | None = None,
    turns: int | None = None,
    mode: str = "ranked",
    summary_text: str = "",
    visual_variant: str = "normal",
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza la tarjeta de duelo PvP (mascotas o usuarios) sobre `battle_bg.png` + `battle_vs.png` (`880x360`)."""
    code = _lang_code(lang)
    W, H = 880, 360
    root = _resolve_assets_root(assets_dir)

    win_norm = str(winner or "").strip().lower()
    a_won = win_norm in ("a", "left", "1")
    b_won = win_norm in ("b", "right", "2")
    is_draw = win_norm == "draw"
    is_user_mode = str(mode or "").strip().lower() in ("userbattle", "user", "users")
    default_var = _norm_pet_variant(visual_variant)

    # 1) Fondo temático (`userbattle_bg.png` para userbattle, `battle_bg.png` para petbattle) + scrim oscuro sutil
    bg_candidates = (
        [root / "banners" / "userbattle_bg.png", root / "banners" / "battle_bg.png"]
        if is_user_mode
        else [root / "banners" / "battle_bg.png"]
    )
    bg_raw = None
    for cand in bg_candidates:
        bg_raw = _load_rgba_image(file_path=cand)
        if bg_raw is not None:
            break
    if bg_raw is not None:
        base_rgb = _cover_crop_rgb(bg_raw, W, H)
        img_rgba = base_rgb.convert("RGBA")
        scrim_alpha = 88 if is_user_mode else 112
        scrim = Image.new("RGBA", (W, H), (6, 8, 16, scrim_alpha))
        img_rgba = Image.alpha_composite(img_rgba, scrim)
    else:
        img_rgba = Image.new("RGBA", (W, H), (12, 14, 22, 255))

    draw = ImageDraw.Draw(img_rgba)

    f_name = _font(17, weight="bold", lang=code)
    f_hp = _font(12, weight="bold", lang="en")
    f_banner = _font(14, weight="bold", lang=code)
    f_elo = _font(12, weight="bold", lang="en")
    f_tag = _font(11, weight="bold", lang=code)

    # Marco exterior fino
    draw.rectangle([0, 0, W - 1, H - 1], outline=(235, 240, 248, 220), width=2)

    PORT = 216  # 1:1 grande lado a lado
    LEFT_X = 44
    RIGHT_X = W - 44 - PORT
    TOP_Y = 20

    def _draw_shadow_text(pos: tuple[int, int], text: str, font, fill: tuple[int, int, int, int]) -> None:
        x, y = pos
        draw.text((x + 1, y + 1), text, fill=(0, 0, 0, 220), font=font)
        draw.text((x, y), text, fill=fill, font=font)

    def _load_fighter_portrait(data: Any, *, is_loser: bool) -> Image.Image:
        sid = str(_get_field(data, "species_id", "") or _get_field(data, "name", "fighter"))
        rar = _norm_rarity(_get_field(data, "rarity", "common"))
        raw_side_var = _norm_pet_variant(_get_field(data, "visual_variant", "normal"))
        side_var = raw_side_var if raw_side_var != "normal" else default_var
        sp_bytes = _get_field(data, "sprite_bytes")
        sp_path = _get_field(data, "sprite_path")
        cavatar = _get_field(data, "custom_avatar_path")

        if is_user_mode and (sp_bytes or sp_path):
            raw_im = _load_rgba_image(raw_bytes=sp_bytes, file_path=sp_path)
            if raw_im is not None:
                cropped = _cover_crop_rgb(raw_im, PORT - 8, PORT - 8).convert("RGBA")
                if is_loser:
                    cropped = ImageOps.grayscale(cropped).convert("RGBA")
                    cropped = Image.alpha_composite(
                        cropped, Image.new("RGBA", cropped.size, (10, 12, 18, 115))
                    )
                return cropped

        sprite, _ = _load_pet_sprite(
            species_id=sid,
            size=PORT - 20,
            rarity=rar,
            sprite_bytes=sp_bytes,
            sprite_path=sp_path,
            custom_avatar_path=cavatar,
            visual_variant=side_var,
            assets_dir=assets_dir,
            fainted=is_loser,
        )
        return sprite

    def _draw_fighter(fx: int, data: Any, *, is_winner: bool, is_loser: bool) -> str:
        name = str(
            _get_field(data, "name", "")
            or _get_field(data, "nickname", "")
            or _get_field(data, "species_name", "Fighter")
        )
        rar = _norm_rarity(_get_field(data, "rarity", "common"))
        r_style = _rarity_style(rar)
        max_hp = max(1, int(_get_field(data, "max_hp", 100) or 100))
        hp = max(0, min(max_hp, int(_get_field(data, "hp", max_hp))))
        hp_ratio = hp / float(max_hp)

        # Panel 1:1 oscuro traslúcido
        bg_fill = (8, 10, 18, 165) if not is_loser else (12, 12, 16, 185)
        if is_winner:
            border_col = (250, 204, 21, 255)
            bw = 3
        elif is_loser:
            border_col = (100, 108, 122, 180)
            bw = 2
        else:
            acc = r_style["accent"]
            border_col = (acc[0], acc[1], acc[2], 235) if not is_user_mode else (235, 240, 248, 220)
            bw = 2

        card_overlay = Image.new("RGBA", (PORT, PORT), bg_fill)
        img_rgba.alpha_composite(card_overlay, (fx, TOP_Y))
        draw.rectangle([fx, TOP_Y, fx + PORT, TOP_Y + PORT], outline=border_col, width=bw)

        portrait = _load_fighter_portrait(data, is_loser=is_loser)
        px = fx + (PORT - portrait.width) // 2
        py = TOP_Y + (PORT - portrait.height) // 2
        img_rgba.alpha_composite(portrait, (px, py))

        # Etiqueta mínima de KO o WINNER sobre la esquina superior
        if is_loser and hp <= 0:
            draw.rectangle([fx + 6, TOP_Y + 6, fx + 44, TOP_Y + 24], fill=(220, 38, 38, 235))
            draw.text((fx + 14, TOP_Y + 8), "KO", fill=(255, 255, 255, 255), font=f_tag)
        elif is_winner:
            draw.rectangle([fx + 6, TOP_Y + 6, fx + 62, TOP_Y + 24], fill=(250, 204, 21, 245))
            draw.text((fx + 12, TOP_Y + 8), "WIN", fill=(10, 10, 14, 255), font=f_tag)

        # Nombre compacto + barra de HP debajo del 1:1
        name_y = TOP_Y + PORT + 10
        clipped_name = _clip_px(draw, name, f_name, PORT)
        nw = _text_w(draw, clipped_name, f_name)
        _draw_shadow_text(
            (fx + max(0, (PORT - nw) // 2), name_y),
            clipped_name,
            f_name,
            (255, 255, 255, 255) if not is_loser else (180, 186, 198, 255),
        )

        # Barra HP limpia con números integrados a la derecha
        bar_y = name_y + 26
        bar_h = 18
        draw.rectangle([fx, bar_y, fx + PORT, bar_y + bar_h], fill=(14, 16, 24, 225), outline=(235, 240, 248, 210), width=1)
        fill_w = int(round((PORT - 4) * max(0.0, min(1.0, hp_ratio))))
        if fill_w > 0:
            hc = _hp_color(hp_ratio)
            draw.rectangle([fx + 2, bar_y + 2, fx + 2 + fill_w, bar_y + bar_h - 2], fill=(hc[0], hc[1], hc[2], 245))
        hp_txt = f"{hp} / {max_hp}"
        htw = _text_w(draw, hp_txt, f_hp)
        _draw_shadow_text((fx + (PORT - htw) // 2, bar_y + 2), hp_txt, f_hp, (255, 255, 255, 255))
        return name

    name_a = _draw_fighter(LEFT_X, pet_a, is_winner=a_won, is_loser=b_won)
    name_b = _draw_fighter(RIGHT_X, pet_b, is_winner=b_won, is_loser=a_won)

    # 2) Imagen "VS" real (`assets/banners/battle_vs.png`) en el centro
    vs_path = root / "banners" / "battle_vs.png"
    vs_im = _load_rgba_image(file_path=vs_path)
    cx = W // 2
    cy = TOP_Y + PORT // 2
    if vs_im is not None:
        vs_im.thumbnail((250, 210), Image.Resampling.LANCZOS)
        img_rgba.alpha_composite(vs_im, (cx - vs_im.width // 2, cy - vs_im.height // 2))
    else:
        f_vs = _font(28, weight="bold", lang="en")
        vb = draw.textbbox((0, 0), "VS", font=f_vs)
        _draw_shadow_text(
            (cx - (vb[2] - vb[0]) // 2, cy - (vb[3] - vb[1]) // 2),
            "VS",
            f_vs,
            (255, 255, 255, 255),
        )

    # 3) Franja inferior mínima con la acción en curso o el ganador
    ban_x = LEFT_X
    ban_y = 304
    ban_w = W - LEFT_X * 2
    ban_h = 40
    is_finished = a_won or b_won or is_draw
    ban_bg = (8, 10, 18, 232) if is_finished else (10, 12, 20, 210)
    ban_out = (250, 204, 21, 240) if is_finished and not is_draw else (235, 240, 248, 200)
    img_rgba.alpha_composite(Image.new("RGBA", (ban_w, ban_h), ban_bg), (ban_x, ban_y))
    draw.rectangle([ban_x, ban_y, ban_x + ban_w, ban_y + ban_h], outline=ban_out, width=2 if is_finished else 1)

    if is_finished:
        if is_draw:
            res_txt = _tr(code, "draw")
        else:
            win_name = name_a if a_won else name_b
            res_txt = f"{_tr(code, 'winner')}: {win_name}"
        if summary_text:
            res_txt += f"  ·  {summary_text}"

        right_edge = ban_x + ban_w - 10
        deltas: list[tuple[str, tuple[int, int, int]]] = []
        if elo_delta_b is not None:
            sign_b = "+" if int(elo_delta_b) >= 0 else ""
            deltas.append((f"{sign_b}{int(elo_delta_b)} ELO", HP_HIGH if int(elo_delta_b) >= 0 else HP_LOW))
        if elo_delta_a is not None:
            sign_a = "+" if int(elo_delta_a) >= 0 else ""
            deltas.append((f"{sign_a}{int(elo_delta_a)} ELO", HP_HIGH if int(elo_delta_a) >= 0 else HP_LOW))

        for dtxt, dcol in deltas:
            dw = _text_w(draw, dtxt, f_elo) + 14
            dx = right_edge - dw
            draw.rectangle([dx, ban_y + 8, dx + dw, ban_y + 32], fill=(dcol[0], dcol[1], dcol[2], 245))
            dtb = draw.textbbox((0, 0), dtxt, font=f_elo)
            draw.text((dx + 7, ban_y + 8 + (24 - (dtb[3] - dtb[1])) // 2 - dtb[1]), dtxt, fill=(255, 255, 255, 255), font=f_elo)
            right_edge = dx - 6

        max_res_w = max(140, right_edge - (ban_x + 14))
        clipped = _clip_px(draw, res_txt, f_banner, max_res_w)
        if not deltas:
            tw = _text_w(draw, clipped, f_banner)
            tx = ban_x + max(14, (ban_w - tw) // 2)
        else:
            tx = ban_x + 14
        _draw_shadow_text((tx, ban_y + 11), clipped, f_banner, (255, 255, 255, 255))
    else:
        status_txt = summary_text.strip() if summary_text else _tr(code, "in_progress")
        clipped_st = _clip_px(draw, status_txt, f_banner, ban_w - 28)
        tw = _text_w(draw, clipped_st, f_banner)
        tx = ban_x + max(14, (ban_w - tw) // 2)
        _draw_shadow_text((tx, ban_y + 11), clipped_st, f_banner, (244, 246, 252, 255))

    final_img = img_rgba.convert("RGB")
    buf = io.BytesIO()
    final_img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 5. 5x5 Rare Fish Showcase Grid (`render_fish_showcase_grid`)
# ---------------------------------------------------------------------------


def _load_gather_pixel_sprite(
    entry_id: str,
    *,
    is_mineral: bool,
    size: int = 74,
    assets_dir: str | Path | None = None,
) -> Image.Image | None:
    """Loads a crisp pixel-art fish or mineral PNG from `assets/fish/` or `assets/minerals/`."""
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(entry_id or ""))
    if not safe_id:
        return None
    root = _resolve_assets_root(assets_dir)
    folder = "minerals" if is_mineral else "fish"
    path = root / folder / f"{safe_id}.png"
    im = _load_rgba_image(file_path=path)
    if im is None:
        return None
    return im.resize((size, size), Image.Resampling.NEAREST)


def render_fish_showcase_grid(
    fish_entries: Sequence[FishTileData | MineralTileData | dict[str, Any]],
    *,
    username: str = "",
    display_name: str = "",
    title: str = "",
    total_rare: int = 24,
    unit: str = "weight",
    footer_label: str = "",
    kind: str = "fish",
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza la vitrina 5x5 de 24 coleccionables raros (peces o minerales) + casilla #25."""
    code = _lang_code(lang)
    COLS, ROWS = 5, 5
    TILE_W, TILE_H = 176, 176
    GAP = 10
    PAD = 24
    HDR_H = 44
    FOOT_H = 28

    raw_list = list(fish_entries[:24])
    title_up = str(title or "").upper()
    is_mineral = (
        str(kind or "fish").strip().lower() in ("mineral", "mine", "ore", "gem")
        or any(tok in title_up for tok in ("MINER", "MINA", "GEM", "ORE", "VAULT", "矿物", "鉱物"))
        or any(_get_field(it, "ore_id") is not None and _get_field(it, "fish_id") is None for it in raw_list)
    )
    def_emoji = "💎" if is_mineral else "🐟"

    W = PAD * 2 + COLS * TILE_W + (COLS - 1) * GAP
    H = HDR_H + PAD + ROWS * TILE_H + (ROWS - 1) * GAP + FOOT_H + 14

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(13, weight="bold", lang=code)
    f_name = _font(12, weight="bold", lang=code)
    f_sub = _font(11, weight="regular", lang=code)
    f_tag = _font(10, weight="bold", lang="en")
    f_big = _font(28, weight="bold", lang="en")
    f_foot = _font(11, weight="regular", lang=code)

    # Marco y barra superior
    draw.rectangle([0, 0, W - 1, H - 1], outline=INK, width=2)
    draw.rectangle([0, 0, W - 1, HDR_H], fill=INK)
    hdr_txt = title or _tr(code, "mineral_hdr" if is_mineral else "fish_hdr")
    who = display_name or (f"@{username}" if username else "")
    ww = 0
    if who:
        clipped_who = _clip_px(draw, who, f_hdr, 320)
        ww = _text_w(draw, clipped_who, f_hdr)
        _draw_text(img, draw, (W - PAD - ww, 14), clipped_who, f_hdr, (215, 220, 228))
    max_hdr_w = max(160, W - PAD * 2 - (ww + 20 if ww else 0))
    _draw_text(img, draw, (PAD, 14), _clip_px(draw, hdr_txt, f_hdr, max_hdr_w), f_hdr, WHITE)

    # Normaliza exactamente 24 casillas
    slots: list[Any] = list(raw_list)
    while len(slots) < 24:
        slots.append(
            {
                "fish_id": f"rare_{len(slots) + 1:02d}",
                "name": "???",
                "emoji": def_emoji,
                "rarity": "rare",
                "unlocked": False,
            }
        )

    unlocked_count = sum(1 for item in slots if bool(_get_field(item, "unlocked", False)))
    denom = max(1, int(total_rare or 24))
    start_y = HDR_H + PAD

    for idx, item in enumerate(slots):
        r, c = divmod(idx, COLS)
        tx = PAD + c * (TILE_W + GAP)
        ty = start_y + r * (TILE_H + GAP)

        is_unlocked = bool(_get_field(item, "unlocked", False))
        rar = _norm_rarity(_get_field(item, "rarity", "rare"))
        r_style = _rarity_style(rar)
        entry_id = str(
            _get_field(item, "fish_id")
            or _get_field(item, "ore_id")
            or _get_field(item, "item_id")
            or f"rare_{idx + 1}"
        )
        entry_emoji = str(_get_field(item, "emoji", def_emoji) or def_emoji)
        entry_name = str(_get_field(item, "name", "???") or "???")
        weight_g = int(_get_field(item, "best_weight_g", _get_field(item, "weight_g", 0)) or 0)
        custom_val_lbl = _get_field(item, "value_label") or _get_field(item, "best_label")

        if is_unlocked:
            draw.rectangle([tx, ty, tx + TILE_W, ty + TILE_H], fill=r_style["bg"], outline=r_style["border"], width=2)
            draw.rectangle([tx, ty, tx + TILE_W, ty + 4], fill=r_style["accent"])
            # Etiqueta de índice + rareza
            draw.text((tx + 8, ty + 9), f"#{idx + 1:02d}", fill=MUTED, font=f_tag)
            rc = r_style["code"]
            draw.rectangle([tx + TILE_W - 22, ty + 8, tx + TILE_W - 8, ty + 22], fill=r_style["pill_bg"])
            draw.text((tx + TILE_W - 18, ty + 9), rc, fill=WHITE, font=f_tag)

            # Sprite pixel-art propio (assets/fish|minerals), o respaldo emoji / geométrico
            sp = _load_gather_pixel_sprite(entry_id, is_mineral=is_mineral, size=76, assets_dir=assets_dir)
            if sp is None:
                sp = emoji_render.get_emoji_sprite(entry_emoji, 68)
            if sp is None:
                sp = (
                    _render_geometric_mineral_emblem(entry_id, 68, rarity=rar, locked=False)
                    if is_mineral
                    else _render_geometric_fish_emblem(entry_id, 68, rarity=rar, locked=False)
                )
            img.paste(sp, (tx + (TILE_W - sp.width) // 2, ty + 30 + (76 - sp.height) // 2), sp)

            # Nombre y mejor peso / quilate
            clipped_n = _clip_px(draw, entry_name, f_name, TILE_W - 16)
            nw = _text_w(draw, clipped_n, f_name)
            _draw_text(img, draw, (tx + (TILE_W - nw) // 2, ty + 118), clipped_n, f_name, INK)

            w_txt = str(custom_val_lbl) if custom_val_lbl else _format_weight(weight_g, unit=unit)
            w_clipped = _clip_px(draw, w_txt, f_sub, TILE_W - 16)
            ww2 = _text_w(draw, w_clipped, f_sub)
            draw.text((tx + (TILE_W - ww2) // 2, ty + 142), w_clipped, fill=r_style["accent"], font=f_sub)
        else:
            draw.rectangle([tx, ty, tx + TILE_W, ty + TILE_H], fill=SURFACE, outline=LINE, width=1)
            draw.text((tx + 8, ty + 9), f"#{idx + 1:02d}", fill=(175, 180, 190), font=f_tag)
            _draw_lock_icon(draw, tx + TILE_W - 24, ty + 8, size=14, color=(155, 162, 174))

            sp = _load_gather_pixel_sprite(entry_id, is_mineral=is_mineral, size=72, assets_dir=assets_dir)
            if sp is None:
                sp = emoji_render.get_emoji_sprite(entry_emoji, 64)
            if sp is not None:
                sil = _to_silhouette(sp, fill=(182, 188, 198))
            else:
                sil = (
                    _render_geometric_mineral_emblem(entry_id, 64, rarity=rar, locked=True)
                    if is_mineral
                    else _render_geometric_fish_emblem(entry_id, 64, rarity=rar, locked=True)
                )
            img.paste(sil, (tx + (TILE_W - sil.width) // 2, ty + 32 + (72 - sil.height) // 2), sil)

            qtxt = "???"
            qw = _text_w(draw, qtxt, f_name)
            draw.text((tx + (TILE_W - qw) // 2, ty + 118), qtxt, fill=MUTED, font=f_name)
            ltxt = _tr(code, "locked")
            lw = _text_w(draw, ltxt, f_tag)
            draw.text((tx + (TILE_W - lw) // 2, ty + 142), ltxt, fill=(156, 163, 175), font=f_tag)

    # Casilla #25 (índice 24): Resumen / Crest de colección
    sx = PAD + 4 * (TILE_W + GAP)
    sy = start_y + 4 * (TILE_H + GAP)
    draw.rectangle([sx, sy, sx + TILE_W, sy + TILE_H], fill=INK, outline=INK, width=2)
    draw.rectangle([sx + 5, sy + 5, sx + TILE_W - 5, sy + TILE_H - 5], outline=(60, 66, 78), width=1)

    c_lbl = _tr(code, "collection")
    clw = _text_w(draw, c_lbl, f_tag)
    draw.text((sx + (TILE_W - clw) // 2, sy + 20), c_lbl, fill=(180, 186, 198), font=f_tag)

    ratio = min(1.0, unlocked_count / float(denom))
    cnt_txt = f"{unlocked_count} / {denom}"
    cnt_w = _text_w(draw, cnt_txt, f_big)
    draw.text((sx + (TILE_W - cnt_w) // 2, sy + 50), cnt_txt, fill=WHITE, font=f_big)

    pct_txt = _tr(code, "complete") if unlocked_count >= denom else f"{int(round(ratio * 100))}%"
    pw = _text_w(draw, pct_txt, f_name)
    draw.text((sx + (TILE_W - pw) // 2, sy + 94), pct_txt, fill=(245, 197, 66) if unlocked_count >= denom else (148, 163, 184), font=f_name)

    _draw_progress_bar(
        draw,
        sx + 18,
        sy + 128,
        TILE_W - 36,
        14,
        ratio,
        track_fill=(38, 42, 52),
        bar_fill=(245, 197, 66) if unlocked_count >= denom else WHITE,
        outline=(90, 96, 110),
    )

    # Pie minimalista
    foot_prefix = footer_label or ("NULL // MINERAL VAULT" if is_mineral else "NULL // AQUARIUM")
    draw.text((PAD, H - 24), f"{foot_prefix}  ·  {unlocked_count}/{denom}", fill=MUTED, font=f_foot)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_mineral_showcase_grid(
    mineral_entries: Sequence[MineralTileData | FishTileData | dict[str, Any]],
    *,
    username: str = "",
    display_name: str = "",
    title: str = "",
    total_rare: int = 24,
    unit: str = "weight",
    footer_label: str = "",
    lang: str = "es",
) -> bytes:
    """Renderiza la vitrina 5x5 de los 24 minerales/gemas raras (`/play mine`) + casilla #25."""
    return render_fish_showcase_grid(
        mineral_entries,
        username=username,
        display_name=display_name,
        title=title or _tr(_lang_code(lang), "mineral_hdr"),
        total_rare=total_rare,
        unit=unit,
        footer_label=footer_label or "NULL // MINERAL VAULT",
        kind="mineral",
        lang=lang,
    )


# ---------------------------------------------------------------------------
# 6. 5x5 PetDex / Pet Collection Grid (`render_pet_dex_grid`)
# ---------------------------------------------------------------------------


def render_pet_dex_grid(
    entries: list[PetDexTileData | dict[str, Any]],
    *,
    username: str = "",
    display_name: str = "",
    title: str = "",
    page: int = 1,
    total_pages: int = 1,
    unlocked_count: int | None = None,
    total_count: int | None = None,
    visual_variant: str = "normal",
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> bytes:
    """Renderiza la rejilla 5x5 paginada (hasta 25 por página) del PetDex / colección."""
    code = _lang_code(lang)
    shown = list(entries[:25])
    COLS = 5
    ROWS = max(1, min(5, math.ceil(max(1, len(shown)) / COLS)))
    TILE_W, TILE_H = 176, 184
    GAP = 10
    PAD = 24
    HDR_H = 44
    FOOT_H = 38

    W = PAD * 2 + COLS * TILE_W + (COLS - 1) * GAP
    H = HDR_H + PAD + ROWS * TILE_H + (ROWS - 1) * GAP + FOOT_H + 16
    default_var = _norm_pet_variant(visual_variant)

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(13, weight="bold", lang=code)
    f_name = _font(12, weight="bold", lang=code)
    f_sub = _font(11, weight="bold", lang=code)
    f_tag = _font(10, weight="bold", lang="en")
    f_foot = _font(11, weight="bold", lang=code)

    draw.rectangle([0, 0, W - 1, H - 1], outline=INK, width=2)
    draw.rectangle([0, 0, W - 1, HDR_H], fill=INK)

    p_cur = max(1, int(page))
    p_tot = max(p_cur, int(total_pages))
    right_parts = []
    if display_name or username:
        right_parts.append(display_name or f"@{username}")
    right_parts.append(_tr(code, "page", p=p_cur, t=p_tot))
    right_hdr = _clip_px(draw, "  ·  ".join(right_parts), f_hdr, 420)
    rw = _text_w(draw, right_hdr, f_hdr)
    _draw_text(img, draw, (W - PAD - rw, 14), right_hdr, f_hdr, (215, 220, 228))
    hdr_title = _clip_px(draw, title or _tr(code, "petdex_hdr"), f_hdr, max(160, W - PAD * 2 - rw - 20))
    _draw_text(img, draw, (PAD, 14), hdr_title, f_hdr, WHITE)

    start_y = HDR_H + PAD
    for idx, item in enumerate(shown):
        r, c = divmod(idx, COLS)
        tx = PAD + c * (TILE_W + GAP)
        ty = start_y + r * (TILE_H + GAP)

        is_unlocked = bool(_get_field(item, "unlocked", False))
        sid = str(_get_field(item, "species_id", f"pet_{idx + 1}"))
        name = str(_get_field(item, "name", "") or _get_field(item, "nickname", "") or _get_field(item, "species_name", "???"))
        rar = _norm_rarity(_get_field(item, "rarity", "common"))
        r_style = _rarity_style(rar)
        lvl = _get_field(item, "level")
        is_active = bool(_get_field(item, "is_active", False))
        dex_num = _get_field(item, "dex_number")
        num_lbl = f"#{int(dex_num):02d}" if dex_num is not None else f"#{idx + 1 + (p_cur - 1) * 25:02d}"
        raw_tile_var = _norm_pet_variant(_get_field(item, "visual_variant", "normal"))
        tile_var = raw_tile_var if raw_tile_var != "normal" else default_var
        tile_cavatar = _get_field(item, "custom_avatar_path")

        if is_unlocked:
            draw.rectangle([tx, ty, tx + TILE_W, ty + TILE_H], fill=r_style["bg"], outline=r_style["border"], width=2)
            draw.rectangle([tx, ty, tx + TILE_W, ty + 4], fill=r_style["accent"])
            draw.text((tx + 8, ty + 9), num_lbl, fill=MUTED, font=f_tag)

            if is_active:
                draw.rectangle([tx + TILE_W - 44, ty + 8, tx + TILE_W - 26, ty + 22], fill=INK)
                _draw_mini_star(draw, tx + TILE_W - 35, ty + 15, 5, (250, 204, 21))
            draw.rectangle([tx + TILE_W - 22, ty + 8, tx + TILE_W - 8, ty + 22], fill=r_style["pill_bg"])
            draw.text((tx + TILE_W - 18, ty + 9), r_style["code"], fill=WHITE, font=f_tag)

            sprite, _ = _load_pet_sprite(
                species_id=sid,
                size=96,
                rarity=rar,
                sprite_bytes=_get_field(item, "sprite_bytes"),
                sprite_path=_get_field(item, "sprite_path"),
                custom_avatar_path=tile_cavatar,
                visual_variant=tile_var,
                assets_dir=assets_dir,
                locked=False,
            )
            img.paste(sprite, (tx + (TILE_W - sprite.width) // 2, ty + 25 + (98 - sprite.height) // 2), sprite)

            clipped = _clip_px(draw, name, f_name, TILE_W - 16)
            nw = _text_w(draw, clipped, f_name)
            _draw_text(img, draw, (tx + (TILE_W - nw) // 2, ty + 128), clipped, f_name, INK)

            sub_txt = f"{_tr(code, 'lvl')} {int(lvl)}" if lvl is not None else _rarity_label(rar, code)
            if tile_var != "normal":
                sub_txt = f"{sub_txt} · {tile_var[:5].upper()}"
            sub_clipped = _clip_px(draw, sub_txt, f_sub, TILE_W - 16)
            sw = _text_w(draw, sub_clipped, f_sub)
            draw.text((tx + (TILE_W - sw) // 2, ty + 152), sub_clipped, fill=r_style["accent"], font=f_sub)
        else:
            draw.rectangle([tx, ty, tx + TILE_W, ty + TILE_H], fill=SURFACE, outline=LINE, width=1)
            draw.text((tx + 8, ty + 9), num_lbl, fill=(175, 180, 190), font=f_tag)
            _draw_lock_icon(draw, tx + TILE_W - 24, ty + 8, size=14, color=(155, 162, 174))

            sprite, _ = _load_pet_sprite(
                species_id=sid,
                size=96,
                rarity=rar,
                sprite_bytes=_get_field(item, "sprite_bytes"),
                sprite_path=_get_field(item, "sprite_path"),
                assets_dir=assets_dir,
                locked=True,
            )
            img.paste(sprite, (tx + (TILE_W - sprite.width) // 2, ty + 25 + (98 - sprite.height) // 2), sprite)

            qw = _text_w(draw, "???", f_name)
            draw.text((tx + (TILE_W - qw) // 2, ty + 128), "???", fill=MUTED, font=f_name)
            ltxt = _tr(code, "locked")
            lw = _text_w(draw, ltxt, f_tag)
            draw.text((tx + (TILE_W - lw) // 2, ty + 152), ltxt, fill=(156, 163, 175), font=f_tag)

    # Barra inferior de progreso de PetDex
    u_cnt = unlocked_count if unlocked_count is not None else sum(1 for e in shown if bool(_get_field(e, "unlocked", False)))
    t_cnt = max(1, int(total_count if total_count is not None else max(1, len(shown))))
    ratio = min(1.0, u_cnt / float(t_cnt))

    foot_y = H - FOOT_H
    draw.line([(PAD, foot_y - 4), (W - PAD, foot_y - 4)], fill=LINE, width=1)
    lbl = f"{_tr(code, 'unlocked')}: {u_cnt} / {t_cnt} ({int(round(ratio * 100))}%)"
    draw.text((PAD, foot_y + 7), lbl, fill=INK, font=f_foot)
    bar_w = 240
    _draw_progress_bar(draw, W - PAD - bar_w, foot_y + 8, bar_w, 12, ratio, track_fill=TRACK, bar_fill=INK, outline=INK)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 7. Helper modular para integrar RPG en `/perfil` (`exp_bot/cards.py`)
# ---------------------------------------------------------------------------


def render_profile_rpg_strip(
    *,
    level: int = 1,
    xp: int = 0,
    next_xp: int = 100,
    global_rank: int | None = None,
    credits: int = 0,
    shards: int = 0,
    active_pet: PetCardData | dict[str, Any] | None = None,
    equipped_bg: str = "bg_default",
    equipped_badge: str | None = None,
    equipped_badges: Sequence[str] | None = None,
    custom_bg_path: str | Path | None = None,
    bg_bytes: bytes | None = None,
    bg_path: str | Path | None = None,
    accent_hex: str | None = None,
    dark_mode: bool = False,
    visual_variant: str = "normal",
    width: int = 928,
    height: int = 76,
    lang: str = "es",
    assets_dir: str | Path | None = None,
) -> Image.Image:
    """Renderiza una franja RGB compacta (`928x76` por defecto) para insertar en `/perfil`.

    Muestra Nivel Global + barra XP, Créditos/Shards, Mascota Activa, tema y hasta 4 insignias (24x24).
    """
    code = _lang_code(lang)
    W = max(560, int(width))
    H = max(64, int(height))

    has_custom_bg_input = bool(_clean_optional_path(custom_bg_path) or bg_bytes or _clean_optional_path(bg_path))
    if has_custom_bg_input:
        strip, pal = _build_card_background(
            equipped_bg,
            W,
            H,
            custom_bg_path=custom_bg_path,
            bg_bytes=bg_bytes,
            bg_path=bg_path,
            dark_mode=dark_mode,
            accent_hex=accent_hex,
            assets_dir=assets_dir,
        )
    else:
        pal = _resolve_card_palette(equipped_bg, dark_mode=dark_mode, accent_hex=accent_hex)
        strip_bg = pal["surface"] if bool(dark_mode) else SURFACE
        strip = Image.new("RGB", (W, H), strip_bg)

    is_dark = bool(pal["is_dark"]) if (bool(dark_mode) or has_custom_bg_input) else False
    ink = pal["ink"] if is_dark else INK
    muted = pal["muted"] if is_dark else MUTED
    line = pal["line"] if is_dark else LINE
    border = pal["border"] if is_dark else BORDER_DARK
    track = pal["track"] if is_dark else TRACK
    surface = pal["surface"] if is_dark else SURFACE
    accent = pal["accent"]
    bar_fill = accent if (pal.get("has_custom_accent") or is_dark) else INK

    draw = ImageDraw.Draw(strip)
    draw.rectangle([0, 0, W - 1, H - 1], outline=border, width=1)
    draw.rectangle([0, 0, 5, H - 1], fill=accent)

    f_lbl = _font(10, weight="bold", lang=code)
    f_val = _font(15, weight="bold", lang="en")
    f_sub = _font(11, weight="bold", lang=code)

    # Columna 1: Nivel global + barra XP
    c1_w = int(W * 0.33)
    draw.text((16, 10), f"{_tr(code, 'global')} {_tr(code, 'lvl')} {max(0, int(level))}", fill=ink, font=f_val)
    if global_rank is not None and int(global_rank) > 0:
        rtxt = f"#{int(global_rank)}"
        if pal.get("has_custom_accent"):
            rw_p = _text_w(draw, rtxt, f_lbl) + 10
            rx_p = c1_w - rw_p - 14
            draw.rectangle([rx_p, 11, rx_p + rw_p, 27], fill=accent, outline=pal["accent_outline"], width=1)
            draw.text((rx_p + 5, 13), rtxt, fill=pal["accent_fg"], font=f_lbl)
        else:
            rw = _text_w(draw, rtxt, f_sub)
            draw.text((c1_w - rw - 14, 13), rtxt, fill=muted, font=f_sub)
    ratio = min(1.0, max(0, int(xp)) / float(max(1, int(next_xp))))
    _draw_progress_bar(draw, 16, 36, c1_w - 30, 10, ratio, track_fill=track, bar_fill=bar_fill, outline=border)
    draw.text((16, 52), f"{_format_num(xp)} / {_format_num(next_xp)} XP", fill=muted, font=f_lbl)

    # Columna 2: Créditos y Shards
    c2_x = c1_w
    c2_w = int(W * 0.20)
    draw.line([(c2_x, 10), (c2_x, H - 10)], fill=line, width=1)
    _draw_currency_icon(draw, c2_x + 20, 24, 6, "credit")
    draw.text((c2_x + 32, 16), _clip_px(draw, f"{_format_num(credits)} CR", f_sub, c2_w - 40), fill=ink, font=f_sub)
    _draw_currency_icon(draw, c2_x + 20, 50, 6, "shard")
    draw.text((c2_x + 32, 42), _clip_px(draw, f"{_format_num(shards)} SH", f_sub, c2_w - 40), fill=ink, font=f_sub)

    # Columna 3: Mascota activa
    c3_x = c2_x + c2_w
    c3_w = int(W * 0.27)
    draw.line([(c3_x, 10), (c3_x, H - 10)], fill=line, width=1)
    default_var = _norm_pet_variant(visual_variant)
    if active_pet is not None:
        sid = str(_get_field(active_pet, "species_id", "") or "pet")
        pname = str(_get_field(active_pet, "nickname", "") or _get_field(active_pet, "species_name", "") or _get_field(active_pet, "name", sid))
        plvl = max(1, int(_get_field(active_pet, "level", 1) or 1))
        prar = _norm_rarity(_get_field(active_pet, "rarity", "common"))
        raw_pvar = _norm_pet_variant(_get_field(active_pet, "visual_variant", "normal"))
        pvar = raw_pvar if raw_pvar != "normal" else default_var
        pcav = _get_field(active_pet, "custom_avatar_path")
        r_style = _rarity_card_colors(prar, is_dark=is_dark, surface=surface)
        sp_s = 66
        sp_x = c3_x + 10
        sp_y = (H - sp_s) // 2
        draw.rectangle([sp_x, sp_y, sp_x + sp_s, sp_y + sp_s], fill=r_style["bg"], outline=r_style["border"], width=1)
        sprite, _ = _load_pet_sprite(
            species_id=sid,
            size=64,
            rarity=prar,
            sprite_bytes=_get_field(active_pet, "sprite_bytes"),
            sprite_path=_get_field(active_pet, "sprite_path"),
            custom_avatar_path=pcav,
            visual_variant=pvar,
            assets_dir=assets_dir,
        )
        strip.paste(sprite, (sp_x + (sp_s - sprite.width) // 2, sp_y + (sp_s - sprite.height) // 2), sprite)
        tx = sp_x + sp_s + 10
        max_w = max(60, c3_x + c3_w - tx - 10)
        draw.text((tx, 14), _tr(code, "active_pet"), fill=muted, font=f_lbl)
        _draw_text(strip, draw, (tx, 28), _clip_px(draw, pname, f_sub, max_w), f_sub, ink)
        meta_txt = f"{_tr(code, 'lvl')} {plvl} · {_rarity_label(prar, code)}"
        draw.text((tx, 46), _clip_px(draw, meta_txt, f_lbl, max_w), fill=r_style["text_accent"], font=f_lbl)
    else:
        draw.text((c3_x + 14, 18), _tr(code, "active_pet"), fill=muted, font=f_lbl)
        draw.text((c3_x + 14, 38), _tr(code, "no_pet"), fill=muted, font=f_sub)

    # Columna 4: Muestra del tema equipado + fila horizontal de hasta 4 insignias (24x24 NEAREST)
    c4_x = c3_x + c3_w
    draw.line([(c4_x, 10), (c4_x, H - 10)], fill=line, width=1)

    badge_ids = _normalize_badge_ids(equipped_badge, equipped_badges, max_badges=4)
    badge_sprites: list[Image.Image] = []
    for bid in badge_ids:
        bimg = _load_badge_sprite(badge_id=bid, size=24, assets_dir=assets_dir)
        if bimg is not None:
            badge_sprites.append(bimg)

    theme_meta = get_background_theme_meta(equipped_bg)
    theme_disp_name = "CUSTOM" if pal.get("has_custom_bg") else theme_meta["name"]
    if has_custom_bg_input:
        custom_src = _load_rgba_image(raw_bytes=bg_bytes, file_path=_clean_optional_path(custom_bg_path) or _clean_optional_path(bg_path))
        swatch_base = _cover_crop_rgb(custom_src, 56, 56, bg_fill=surface) if custom_src is not None else _render_procedural_background(theme_meta["id"], 220, 120)
    else:
        swatch_base = _render_procedural_background(theme_meta["id"], 220, 120)

    if badge_sprites:
        sw_s = 18
        sw_img = swatch_base.resize((sw_s, sw_s), Image.Resampling.LANCZOS)
        strip.paste(sw_img, (c4_x + 12, 11))
        draw.rectangle([c4_x + 12, 11, c4_x + 12 + sw_s, 11 + sw_s], outline=border, width=1)
        draw.text(
            (c4_x + 36, 13),
            _clip_px(draw, theme_disp_name, f_lbl, max(36, W - c4_x - 46)),
            fill=ink,
            font=f_lbl,
        )

        # Fila horizontal nítida de hasta 4 insignias 24x24
        avail_w = W - c4_x - 24
        b_gap = 6 if avail_w >= 4 * 24 + 18 else 3
        bx = c4_x + 12
        by = H - 24 - 10
        for b_sp in badge_sprites:
            bw, bh = b_sp.size
            strip.paste(b_sp, (bx + (24 - bw) // 2, by + (24 - bh) // 2), b_sp)
            bx += 24 + b_gap
    else:
        draw.text((c4_x + 14, 12), _tr(code, "theme"), fill=muted, font=f_lbl)
        swatch = swatch_base.resize((28, 28), Image.Resampling.LANCZOS)
        strip.paste(swatch, (c4_x + 14, 30))
        draw.rectangle([c4_x + 14, 30, c4_x + 42, 58], outline=border, width=1)
        draw.text((c4_x + 50, 36), _clip_px(draw, theme_disp_name, f_sub, max(36, W - c4_x - 62)), fill=ink, font=f_sub)

    return strip


def render_profile_rpg_strip_bytes(**kwargs: Any) -> bytes:
    """Versión en `bytes` PNG de `render_profile_rpg_strip`."""
    strip = render_profile_rpg_strip(**kwargs)
    buf = io.BytesIO()
    strip.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


__all__ = [
    "BACKGROUND_THEMES",
    "EDITORIAL_DARK_THEME",
    "RARITY_STYLES",
    "SUPPORTED_BACKGROUNDS",
    "SUPPORTED_PET_VARIANTS",
    "BattlePetData",
    "FishTileData",
    "MineralTileData",
    "PetCardData",
    "PetDexTileData",
    "get_background_theme_meta",
    "render_battle_card",
    "render_fish_showcase_grid",
    "render_levelup_card",
    "render_mineral_showcase_grid",
    "render_pet_card",
    "render_pet_dex_grid",
    "render_profile_rpg_strip",
    "render_profile_rpg_strip_bytes",
    "render_xp_card",
]
