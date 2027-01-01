"""Deterministic static catalog and pure RPG/Economy formulas for Null v2.4.2."""

from __future__ import annotations

import hashlib
import math
import random
import re
from dataclasses import dataclass, field
from typing import Any

RARITIES: tuple[str, ...] = ("common", "rare", "epic", "mythic")

RARITY_LABELS_ES: dict[str, str] = {
    "common": "Común",
    "uncommon": "Poco común",
    "rare": "Raro",
    "epic": "Épico",
    "mythic": "Mítico",
}

RARITY_COMBAT_MULT: dict[str, float] = {
    "common": 1.00,
    "rare": 1.06,
    "epic": 1.12,
    "mythic": 1.18,
}


# ---------------------------------------------------------------------------
# Pet Species (20 species: 6 Common, 6 Rare, 5 Epic, 3 Mythic)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PetSpecies:
    species_id: str
    name: str
    rarity: str
    element: str
    base_atk: int
    base_def: int
    base_hunt: int
    base_res: int
    description: str
    sprite_filename: str = ""

    def __post_init__(self) -> None:
        if not self.sprite_filename:
            object.__setattr__(self, "sprite_filename", f"{self.species_id}.png")


_PET_SPECIES_LIST: tuple[PetSpecies, ...] = (
    # Common (6)
    PetSpecies(
        species_id="slime_null",
        name="Null Slime",
        rarity="common",
        element="null",
        base_atk=9,
        base_def=10,
        base_hunt=9,
        base_res=12,
        description="Un slime monocromo nacido del núcleo minimalista de Null.",
    ),
    PetSpecies(
        species_id="kit_fox",
        name="Kit Fox",
        rarity="common",
        element="fire",
        base_atk=11,
        base_def=8,
        base_hunt=12,
        base_res=9,
        description="Zorro ágil de orejas largas que rastrea tesoros con facilidad.",
    ),
    PetSpecies(
        species_id="moss_frog",
        name="Moss Frog",
        rarity="common",
        element="earth",
        base_atk=8,
        base_def=12,
        base_hunt=9,
        base_res=11,
        description="Rana cubierta de musgo sereno, resistente a largas travesías.",
    ),
    PetSpecies(
        species_id="byte_cat",
        name="Byte Cat",
        rarity="common",
        element="air",
        base_atk=12,
        base_def=8,
        base_hunt=11,
        base_res=9,
        description="Gato veloz de reflejos digitales y zarpazos precisos.",
    ),
    PetSpecies(
        species_id="pebble_owl",
        name="Pebble Owl",
        rarity="common",
        element="earth",
        base_atk=9,
        base_def=11,
        base_hunt=10,
        base_res=10,
        description="Búho pétreo de mirada tranquila y defensa equilibrada.",
    ),
    PetSpecies(
        species_id="spark_mouse",
        name="Spark Mouse",
        rarity="common",
        element="light",
        base_atk=11,
        base_def=7,
        base_hunt=13,
        base_res=9,
        description="Pequeño roedor eléctrico con un olfato prodigioso para botines.",
    ),
    # Rare (6)
    PetSpecies(
        species_id="frost_wolf",
        name="Frost Wolf",
        rarity="rare",
        element="frost",
        base_atk=14,
        base_def=11,
        base_hunt=13,
        base_res=12,
        description="Lobo glacial de colmillos helados y paso silencioso.",
    ),
    PetSpecies(
        species_id="coral_drake",
        name="Coral Drake",
        rarity="rare",
        element="water",
        base_atk=12,
        base_def=14,
        base_hunt=10,
        base_res=14,
        description="Pequeño draco de arrecife con escamas minerales muy duras.",
    ),
    PetSpecies(
        species_id="ember_lynx",
        name="Ember Lynx",
        rarity="rare",
        element="fire",
        base_atk=15,
        base_def=10,
        base_hunt=14,
        base_res=11,
        description="Lince de brasas capaz de encadenar golpes críticos veloces.",
    ),
    PetSpecies(
        species_id="lunar_moth",
        name="Lunar Moth",
        rarity="rare",
        element="light",
        base_atk=11,
        base_def=12,
        base_hunt=15,
        base_res=12,
        description="Polilla plateada que guía expediciones nocturnas sin fatigarse.",
    ),
    PetSpecies(
        species_id="prism_koi",
        name="Prism Koi",
        rarity="rare",
        element="water",
        base_atk=10,
        base_def=13,
        base_hunt=13,
        base_res=14,
        description="Koi iridiscente de fortuna cristalina y gran resistencia.",
    ),
    PetSpecies(
        species_id="gale_hawk",
        name="Gale Hawk",
        rarity="rare",
        element="air",
        base_atk=14,
        base_def=9,
        base_hunt=16,
        base_res=11,
        description="Halcón de corrientes rápidas, insuperable explorando zonas altas.",
    ),
    # Epic (5)
    PetSpecies(
        species_id="void_panther",
        name="Void Panther",
        rarity="epic",
        element="void",
        base_atk=18,
        base_def=13,
        base_hunt=16,
        base_res=13,
        description="Pantera de sombra pura cuyos ataques atraviesan defensas débiles.",
    ),
    PetSpecies(
        species_id="chrono_stag",
        name="Chrono Stag",
        rarity="epic",
        element="chrono",
        base_atk=14,
        base_def=16,
        base_hunt=14,
        base_res=16,
        description="Ciervo espectral que dobla los segundos para soportar impactos.",
    ),
    PetSpecies(
        species_id="aether_wyrm",
        name="Aether Wyrm",
        rarity="epic",
        element="aether",
        base_atk=17,
        base_def=14,
        base_hunt=15,
        base_res=14,
        description="Sierpe etérea tejida con luz tenue y corrientes astrales.",
    ),
    PetSpecies(
        species_id="plasma_phoenix",
        name="Plasma Phoenix",
        rarity="epic",
        element="fire",
        base_atk=19,
        base_def=12,
        base_hunt=15,
        base_res=14,
        description="Ave de plasma incandescente con ofensiva abrasadora.",
    ),
    PetSpecies(
        species_id="obsidian_golem",
        name="Obsidian Golem",
        rarity="epic",
        element="earth",
        base_atk=15,
        base_def=19,
        base_hunt=9,
        base_res=17,
        description="Coloso de obsidiana tallada, casi inamovible en combate.",
    ),
    # Mythic (3)
    PetSpecies(
        species_id="celestial_kitsune",
        name="Celestial Kitsune",
        rarity="mythic",
        element="light",
        base_atk=19,
        base_def=16,
        base_hunt=20,
        base_res=17,
        description="Zorro celestial de colas luminosas que atrae hallazgos míticos.",
    ),
    PetSpecies(
        species_id="eclipse_leviathan",
        name="Eclipse Leviathan",
        rarity="mythic",
        element="water",
        base_atk=18,
        base_def=20,
        base_hunt=15,
        base_res=19,
        description="Guardia abisal del eclipse con vitalidad y coraza colosales.",
    ),
    PetSpecies(
        species_id="singularity_seraph",
        name="Singularity Seraph",
        rarity="mythic",
        element="void",
        base_atk=21,
        base_def=17,
        base_hunt=17,
        base_res=17,
        description="Entidad geométrica del horizonte de sucesos, cúspide de Null.",
    ),
)

PET_SPECIES: dict[str, PetSpecies] = {s.species_id: s for s in _PET_SPECIES_LIST}
PET_SPECIES_ORDER: tuple[str, ...] = tuple(s.species_id for s in _PET_SPECIES_LIST)


def get_species(species_id: str) -> PetSpecies | None:
    return PET_SPECIES.get(str(species_id or "").strip().lower())


def species_by_rarity(rarity: str) -> tuple[PetSpecies, ...]:
    r = str(rarity or "").strip().lower()
    return tuple(s for s in _PET_SPECIES_LIST if s.rarity == r)


# ---------------------------------------------------------------------------
# 4 Egg Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EggDef:
    egg_type: str
    name: str
    hatch_seconds: int
    price_credits: int
    price_shards: int
    rarity_weights: tuple[tuple[str, float], ...]
    sprite_filename: str
    description: str


EGG_CATALOG: dict[str, EggDef] = {
    "common": EggDef(
        egg_type="common",
        name="Huevo Común",
        hatch_seconds=1800,
        price_credits=500,
        price_shards=0,
        rarity_weights=(("common", 0.85), ("rare", 0.14), ("epic", 0.01)),
        sprite_filename="egg_common.png",
        description="Incubación rápida (30 min). Ideal para comenzar tu colección.",
    ),
    "rare": EggDef(
        egg_type="rare",
        name="Huevo Raro",
        hatch_seconds=7200,
        price_credits=1800,
        price_shards=5,
        rarity_weights=(("common", 0.15), ("rare", 0.68), ("epic", 0.16), ("mythic", 0.01)),
        sprite_filename="egg_rare.png",
        description="Incubación media (2 h). Alta probabilidad de especies raras.",
    ),
    "epic": EggDef(
        egg_type="epic",
        name="Huevo Épico",
        hatch_seconds=21600,
        price_credits=5200,
        price_shards=22,
        rarity_weights=(("rare", 0.25), ("epic", 0.65), ("mythic", 0.10)),
        sprite_filename="egg_epic.png",
        description="Incubación larga (6 h). Garantiza rareza Raro o superior.",
    ),
    "mythic": EggDef(
        egg_type="mythic",
        name="Huevo Mítico",
        hatch_seconds=43200,
        price_credits=13500,
        price_shards=75,
        rarity_weights=(("epic", 0.30), ("mythic", 0.70)),
        sprite_filename="egg_mythic.png",
        description="Incubación ancestral (12 h). Mayor probabilidad de especies míticas.",
    ),
}


def roll_egg_species(egg_type: str, rng: random.Random | None = None) -> PetSpecies:
    key = str(egg_type or "").strip().lower()
    egg = EGG_CATALOG.get(key)
    if egg is None:
        raise ValueError(f"Tipo de huevo desconocido: {egg_type!r}")
    r = rng or random.Random()
    rarities = [item[0] for item in egg.rarity_weights]
    weights = [item[1] for item in egg.rarity_weights]
    chosen_rarity = r.choices(rarities, weights=weights, k=1)[0]
    pool = species_by_rarity(chosen_rarity)
    if not pool:
        pool = _PET_SPECIES_LIST
    return r.choice(pool)


# ---------------------------------------------------------------------------
# 9 Exploration Zones (6 Standard + 3 Galactic Non-P2W Zones)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExploreZone:
    zone_id: str
    name: str
    min_level: int
    duration_seconds: int
    credits_min: int
    credits_max: int
    shards_min: int
    shards_max: int
    pet_xp_min: int
    pet_xp_max: int
    user_xp_reward: int
    egg_drop_chance: float
    egg_pool: tuple[tuple[str, float], ...]
    care_cost_hunger: int
    care_cost_hygiene: int
    description: str
    min_tier: str | None = None
    is_galactic: bool = False
    crate_drop_chance: float = 0.0
    crate_pool: tuple[tuple[str, float], ...] = ()
    cosmetic_drop_chance: float = 0.0
    cosmetic_pool: tuple[str, ...] = ()


_EXPLORE_ZONES_LIST: tuple[ExploreZone, ...] = (
    ExploreZone(
        zone_id="meadow_glade",
        name="Pradera Cristalina",
        min_level=1,
        duration_seconds=900,
        credits_min=70,
        credits_max=140,
        shards_min=0,
        shards_max=1,
        pet_xp_min=35,
        pet_xp_max=60,
        user_xp_reward=25,
        egg_drop_chance=0.08,
        egg_pool=(("common", 0.90), ("rare", 0.10)),
        care_cost_hunger=10,
        care_cost_hygiene=8,
        description="Sendero tranquilo perfecto para mascotas recién eclosionadas.",
    ),
    ExploreZone(
        zone_id="coral_reef",
        name="Arrecife de Coral",
        min_level=3,
        duration_seconds=1800,
        credits_min=150,
        credits_max=290,
        shards_min=0,
        shards_max=2,
        pet_xp_min=75,
        pet_xp_max=120,
        user_xp_reward=45,
        egg_drop_chance=0.11,
        egg_pool=(("common", 0.65), ("rare", 0.33), ("epic", 0.02)),
        care_cost_hunger=15,
        care_cost_hygiene=14,
        description="Aguas cristalinas llenas de reliquias sumergidas.",
    ),
    ExploreZone(
        zone_id="frost_peaks",
        name="Cumbres Heladas",
        min_level=6,
        duration_seconds=3600,
        credits_min=310,
        credits_max=560,
        shards_min=1,
        shards_max=3,
        pet_xp_min=140,
        pet_xp_max=215,
        user_xp_reward=75,
        egg_drop_chance=0.14,
        egg_pool=(("common", 0.35), ("rare", 0.55), ("epic", 0.10)),
        care_cost_hunger=20,
        care_cost_hygiene=16,
        description="Picos nevados donde la resistencia marca la diferencia.",
    ),
    ExploreZone(
        zone_id="ember_caldera",
        name="Caldera de Ascuas",
        min_level=10,
        duration_seconds=7200,
        credits_min=620,
        credits_max=1080,
        shards_min=2,
        shards_max=5,
        pet_xp_min=260,
        pet_xp_max=380,
        user_xp_reward=120,
        egg_drop_chance=0.17,
        egg_pool=(("rare", 0.55), ("epic", 0.40), ("mythic", 0.05)),
        care_cost_hunger=26,
        care_cost_hygiene=24,
        description="Cráter volcánico rico en fragmentos brillantes.",
    ),
    ExploreZone(
        zone_id="chrono_ruins",
        name="Ruinas del Tiempo",
        min_level=15,
        duration_seconds=10800,
        credits_min=1050,
        credits_max=1750,
        shards_min=4,
        shards_max=8,
        pet_xp_min=420,
        pet_xp_max=600,
        user_xp_reward=175,
        egg_drop_chance=0.20,
        egg_pool=(("rare", 0.30), ("epic", 0.55), ("mythic", 0.15)),
        care_cost_hunger=30,
        care_cost_hygiene=28,
        description="Templo detenido en el tiempo con tesoros de alto valor.",
    ),
    ExploreZone(
        zone_id="singularity_rift",
        name="Grieta de la Singularidad",
        min_level=20,
        duration_seconds=14400,
        credits_min=1650,
        credits_max=2750,
        shards_min=7,
        shards_max=14,
        pet_xp_min=650,
        pet_xp_max=920,
        user_xp_reward=250,
        egg_drop_chance=0.24,
        egg_pool=(("epic", 0.65), ("mythic", 0.35)),
        care_cost_hunger=36,
        care_cost_hygiene=32,
        description="Anomalía final donde descansan los huevos más raros de Null.",
    ),
    # Galactic Exploration Zones (Strictly Non-P2W: Economy/Crate/Cosmetic drops ONLY!)
    ExploreZone(
        zone_id="nebula_drift",
        name="Nebulosa Errante",
        min_level=5,
        duration_seconds=2400,
        credits_min=420,
        credits_max=760,
        shards_min=2,
        shards_max=5,
        pet_xp_min=160,
        pet_xp_max=240,
        user_xp_reward=90,
        egg_drop_chance=0.15,
        egg_pool=(("common", 0.25), ("rare", 0.60), ("epic", 0.15)),
        care_cost_hunger=18,
        care_cost_hygiene=16,
        description="Corrientes de polvo estelar cargadas de fragmentos y cajas misteriosas.",
        min_tier="basic",
        is_galactic=True,
        crate_drop_chance=0.22,
        crate_pool=(("crate_standard", 0.75), ("crate_stellar", 0.25)),
    ),
    ExploreZone(
        zone_id="astral_citadel",
        name="Ciudadela Astral",
        min_level=8,
        duration_seconds=3600,
        credits_min=780,
        credits_max=1350,
        shards_min=4,
        shards_max=9,
        pet_xp_min=280,
        pet_xp_max=410,
        user_xp_reward=140,
        egg_drop_chance=0.20,
        egg_pool=(("rare", 0.60), ("epic", 0.35), ("mythic", 0.05)),
        care_cost_hunger=22,
        care_cost_hygiene=20,
        description="Bastión orbital entre constelaciones, rico en fragmentos y cajas estelares.",
        min_tier="premium",
        is_galactic=True,
        crate_drop_chance=0.28,
        crate_pool=(("crate_standard", 0.20), ("crate_stellar", 0.68), ("crate_galactic", 0.12)),
        cosmetic_drop_chance=0.05,
        cosmetic_pool=("bg_starlight_grid", "badge_astral"),
    ),
    ExploreZone(
        zone_id="event_horizon",
        name="Horizonte de Sucesos",
        min_level=12,
        duration_seconds=5400,
        credits_min=1350,
        credits_max=2300,
        shards_min=7,
        shards_max=15,
        pet_xp_min=460,
        pet_xp_max=680,
        user_xp_reward=210,
        egg_drop_chance=0.25,
        egg_pool=(("epic", 0.72), ("mythic", 0.28)),
        care_cost_hunger=28,
        care_cost_hygiene=26,
        description="Frontera gravitacional suprema con cajas galácticas, huevos míticos y cosméticos cósmicos.",
        min_tier="premium",
        is_galactic=True,
        crate_drop_chance=0.35,
        crate_pool=(("crate_stellar", 0.45), ("crate_galactic", 0.55)),
        cosmetic_drop_chance=0.10,
        cosmetic_pool=("bg_nebula_void", "bg_starlight_grid", "badge_astral", "badge_nova"),
    ),
)

EXPLORE_ZONES: dict[str, ExploreZone] = {z.zone_id: z for z in _EXPLORE_ZONES_LIST}
EXPLORE_ZONES_ORDER: tuple[str, ...] = tuple(z.zone_id for z in _EXPLORE_ZONES_LIST)
GALACTIC_EXPLORE_ZONE_IDS: tuple[str, ...] = tuple(
    z.zone_id for z in _EXPLORE_ZONES_LIST if z.is_galactic
)


# ---------------------------------------------------------------------------
# Fish Catalog: 12 Regular Sellable Catches + 24 Unique Rare Dex Fish
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FishDef:
    fish_id: str
    name: str
    emoji: str
    rarity: str
    min_weight_g: int
    max_weight_g: int
    credit_value: int
    flavor_text: str
    is_rare_dex: bool = False
    catch_weight: float = 1.0


_REGULAR_FISH_LIST: tuple[FishDef, ...] = (
    # Common (6)
    FishDef(
        fish_id="sardine_silver",
        name="Sardina Plateada",
        emoji="🐟",
        rarity="common",
        min_weight_g=80,
        max_weight_g=240,
        credit_value=22,
        flavor_text="Brilla bajo el agua y viaja en grandes bancos.",
        is_rare_dex=False,
        catch_weight=16.0,
    ),
    FishDef(
        fish_id="carp_river",
        name="Carpa de Río",
        emoji="🐟",
        rarity="common",
        min_weight_g=450,
        max_weight_g=1800,
        credit_value=28,
        flavor_text="Clásica captura de aguas tranquilas.",
        is_rare_dex=False,
        catch_weight=15.0,
    ),
    FishDef(
        fish_id="mackerel_blue",
        name="Caballa Azul",
        emoji="🐟",
        rarity="common",
        min_weight_g=300,
        max_weight_g=950,
        credit_value=30,
        flavor_text="Rápida y muy apreciada en el mercado costero.",
        is_rare_dex=False,
        catch_weight=14.0,
    ),
    FishDef(
        fish_id="shrimp_glass",
        name="Camarón Cristal",
        emoji="🦐",
        rarity="common",
        min_weight_g=25,
        max_weight_g=90,
        credit_value=24,
        flavor_text="Casi transparente entre la arena fina.",
        is_rare_dex=False,
        catch_weight=14.0,
    ),
    FishDef(
        fish_id="crab_shore",
        name="Cangrejo de Orilla",
        emoji="🦀",
        rarity="common",
        min_weight_g=150,
        max_weight_g=600,
        credit_value=32,
        flavor_text="Intenta pellizcar el anzuelo al subir.",
        is_rare_dex=False,
        catch_weight=13.0,
    ),
    FishDef(
        fish_id="clownfish_reef",
        name="Pez Payaso",
        emoji="🐠",
        rarity="common",
        min_weight_g=60,
        max_weight_g=210,
        credit_value=34,
        flavor_text="Colorido habitante de anémonas tranquilas.",
        is_rare_dex=False,
        catch_weight=12.0,
    ),
    # Uncommon (4)
    FishDef(
        fish_id="puffer_spiky",
        name="Pez Globo Espinoso",
        emoji="🐡",
        rarity="uncommon",
        min_weight_g=400,
        max_weight_g=1600,
        credit_value=68,
        flavor_text="Se infla al instante cuando siente el sedal.",
        is_rare_dex=False,
        catch_weight=6.5,
    ),
    FishDef(
        fish_id="squid_ink",
        name="Calamar de Tinta",
        emoji="🦑",
        rarity="uncommon",
        min_weight_g=600,
        max_weight_g=2400,
        credit_value=75,
        flavor_text="Deja una nube oscura antes de rendirse.",
        is_rare_dex=False,
        catch_weight=6.0,
    ),
    FishDef(
        fish_id="lobster_red",
        name="Langosta Escarlata",
        emoji="🦞",
        rarity="uncommon",
        min_weight_g=700,
        max_weight_g=2800,
        credit_value=85,
        flavor_text="Pinzas robustas y gran cotización en subastas.",
        is_rare_dex=False,
        catch_weight=5.5,
    ),
    FishDef(
        fish_id="octopus_coral",
        name="Pulpo de Coral",
        emoji="🐙",
        rarity="uncommon",
        min_weight_g=900,
        max_weight_g=3500,
        credit_value=92,
        flavor_text="Cambia de textura para burlar a los pescadores.",
        is_rare_dex=False,
        catch_weight=5.0,
    ),
    # Epic regular sellables (2)
    FishDef(
        fish_id="tuna_imperial",
        name="Atún Imperial",
        emoji="🐟",
        rarity="epic",
        min_weight_g=12000,
        max_weight_g=48000,
        credit_value=240,
        flavor_text="Un coloso plateado que pone a prueba cualquier caña.",
        is_rare_dex=False,
        catch_weight=2.2,
    ),
    FishDef(
        fish_id="shark_reef",
        name="Tiburón de Arrecife",
        emoji="🦈",
        rarity="epic",
        min_weight_g=18000,
        max_weight_g=62000,
        credit_value=290,
        flavor_text="Silueta elegante que patrulla el borde del abismo.",
        is_rare_dex=False,
        catch_weight=1.8,
    ),
)

_RARE_FISH_LIST: tuple[FishDef, ...] = (
    FishDef(
        fish_id="rare_koi_gold",
        name="Koi Dorado Imperial",
        emoji="🐠",
        rarity="rare",
        min_weight_g=1800,
        max_weight_g=5400,
        credit_value=320,
        flavor_text="Escamas de oro puro que solo emergen al amanecer.",
        is_rare_dex=True,
        catch_weight=0.95,
    ),
    FishDef(
        fish_id="rare_puffer_jade",
        name="Globo de Jade",
        emoji="🐡",
        rarity="rare",
        min_weight_g=900,
        max_weight_g=2900,
        credit_value=340,
        flavor_text="Reluce con un matiz esmeralda inconfundible.",
        is_rare_dex=True,
        catch_weight=0.95,
    ),
    FishDef(
        fish_id="rare_crimson_lobster",
        name="Langosta Real",
        emoji="🦞",
        rarity="rare",
        min_weight_g=2200,
        max_weight_g=6500,
        credit_value=350,
        flavor_text="Caparazón rubí codiciado por coleccionistas.",
        is_rare_dex=True,
        catch_weight=0.90,
    ),
    FishDef(
        fish_id="rare_king_crab",
        name="Cangrejo Monarca",
        emoji="🦀",
        rarity="rare",
        min_weight_g=3100,
        max_weight_g=8200,
        credit_value=360,
        flavor_text="Gigante ártico de patas acorazadas.",
        is_rare_dex=True,
        catch_weight=0.90,
    ),
    FishDef(
        fish_id="rare_pearl_oyster",
        name="Ostra de Perla Negra",
        emoji="🦪",
        rarity="rare",
        min_weight_g=250,
        max_weight_g=900,
        credit_value=380,
        flavor_text="Esconde una perla oscura de brillo perfecto.",
        is_rare_dex=True,
        catch_weight=0.88,
    ),
    FishDef(
        fish_id="rare_spiral_nautilus",
        name="Nautilo Espiral",
        emoji="🐚",
        rarity="rare",
        min_weight_g=450,
        max_weight_g=1600,
        credit_value=370,
        flavor_text="Fósil viviente de proporción áurea.",
        is_rare_dex=True,
        catch_weight=0.88,
    ),
    FishDef(
        fish_id="rare_crystal_shrimp",
        name="Camarón Prisma",
        emoji="🦐",
        rarity="rare",
        min_weight_g=90,
        max_weight_g=320,
        credit_value=330,
        flavor_text="Refracta la luz en siete tonos tenues.",
        is_rare_dex=True,
        catch_weight=0.92,
    ),
    FishDef(
        fish_id="rare_moon_jelly",
        name="Medusa Lunar",
        emoji="🪼",
        rarity="rare",
        min_weight_g=400,
        max_weight_g=1900,
        credit_value=390,
        flavor_text="Flota como una lámpara de porcelana translúcida.",
        is_rare_dex=True,
        catch_weight=0.86,
    ),
    FishDef(
        fish_id="rare_reef_coral_crown",
        name="Coral Corona Vivo",
        emoji="🪸",
        rarity="rare",
        min_weight_g=700,
        max_weight_g=2500,
        credit_value=360,
        flavor_text="Fragmento viviente de un arrecife milenario.",
        is_rare_dex=True,
        catch_weight=0.88,
    ),
    FishDef(
        fish_id="rare_sea_turtle",
        name="Tortuga Estelar",
        emoji="🐢",
        rarity="rare",
        min_weight_g=14000,
        max_weight_g=42000,
        credit_value=410,
        flavor_text="Su caparazón dibuja constelaciones marinas.",
        is_rare_dex=True,
        catch_weight=0.82,
    ),
    FishDef(
        fish_id="rare_arctic_seal",
        name="Foca de Escarcha",
        emoji="🦭",
        rarity="rare",
        min_weight_g=28000,
        max_weight_g=75000,
        credit_value=420,
        flavor_text="Curiosa viajera de mares polares.",
        is_rare_dex=True,
        catch_weight=0.80,
    ),
    FishDef(
        fish_id="rare_river_otter",
        name="Nutria Tesorera",
        emoji="🦦",
        rarity="rare",
        min_weight_g=5500,
        max_weight_g=13500,
        credit_value=430,
        flavor_text="Siempre lleva consigo una piedra brillante.",
        is_rare_dex=True,
        catch_weight=0.80,
    ),
    FishDef(
        fish_id="rare_phantom_squid",
        name="Calamar Fantasma",
        emoji="🦑",
        rarity="epic",
        min_weight_g=4500,
        max_weight_g=14000,
        credit_value=560,
        flavor_text="Se desvanece como humo entre corrientes abisales.",
        is_rare_dex=True,
        catch_weight=0.62,
    ),
    FishDef(
        fish_id="rare_abyss_octopus",
        name="Pulpo del Abismo",
        emoji="🐙",
        rarity="epic",
        min_weight_g=6000,
        max_weight_g=19000,
        credit_value=580,
        flavor_text="Ocho tentáculos luminiscentes de gran astucia.",
        is_rare_dex=True,
        catch_weight=0.60,
    ),
    FishDef(
        fish_id="rare_azure_dolphin",
        name="Delfín Celeste",
        emoji="🐬",
        rarity="epic",
        min_weight_g=65000,
        max_weight_g=140000,
        credit_value=620,
        flavor_text="Salta sobre olas tranquilas dejando estelas blancas.",
        is_rare_dex=True,
        catch_weight=0.58,
    ),
    FishDef(
        fish_id="rare_great_shark",
        name="Tiburón Obsidiana",
        emoji="🦈",
        rarity="epic",
        min_weight_g=95000,
        max_weight_g=260000,
        credit_value=660,
        flavor_text="Depredador sigiloso de aleta negra mate.",
        is_rare_dex=True,
        catch_weight=0.55,
    ),
    FishDef(
        fish_id="rare_swamp_croc",
        name="Caimán Reliquia",
        emoji="🐊",
        rarity="epic",
        min_weight_g=70000,
        max_weight_g=185000,
        credit_value=640,
        flavor_text="Escamas antiguas cubiertas de líquenes marinos.",
        is_rare_dex=True,
        catch_weight=0.55,
    ),
    FishDef(
        fish_id="rare_emperor_penguin",
        name="Pingüino Austral",
        emoji="🐧",
        rarity="epic",
        min_weight_g=18000,
        max_weight_g=38000,
        credit_value=590,
        flavor_text="Buceador impecable de traje monocromo.",
        is_rare_dex=True,
        catch_weight=0.58,
    ),
    FishDef(
        fish_id="rare_cobalt_marlin",
        name="Marlín de Cobalto",
        emoji="🐟",
        rarity="epic",
        min_weight_g=48000,
        max_weight_g=160000,
        credit_value=680,
        flavor_text="Corta el océano a velocidades vertiginosas.",
        is_rare_dex=True,
        catch_weight=0.52,
    ),
    FishDef(
        fish_id="rare_sunken_anchor",
        name="Ancla Fantasmal",
        emoji="⚓",
        rarity="epic",
        min_weight_g=15000,
        max_weight_g=45000,
        credit_value=650,
        flavor_text="Hierro antiguo recubierto de cristales marinos.",
        is_rare_dex=True,
        catch_weight=0.52,
    ),
    FishDef(
        fish_id="rare_trident_relic",
        name="Tridente Sumergido",
        emoji="🔱",
        rarity="mythic",
        min_weight_g=3200,
        max_weight_g=8500,
        credit_value=980,
        flavor_text="Emblema perdido de un soberano de las profundidades.",
        is_rare_dex=True,
        catch_weight=0.32,
    ),
    FishDef(
        fish_id="rare_mist_whale",
        name="Ballena de Bruma",
        emoji="🐋",
        rarity="mythic",
        min_weight_g=220000,
        max_weight_g=580000,
        credit_value=1150,
        flavor_text="Su canto resuena kilómetros bajo el mar.",
        is_rare_dex=True,
        catch_weight=0.28,
    ),
    FishDef(
        fish_id="rare_starlight_whale",
        name="Ballena Astral",
        emoji="🐳",
        rarity="mythic",
        min_weight_g=260000,
        max_weight_g=640000,
        credit_value=1250,
        flavor_text="Refleja el cielo nocturno sobre su lomo cristalino.",
        is_rare_dex=True,
        catch_weight=0.25,
    ),
    FishDef(
        fish_id="rare_null_leviathan",
        name="Leviatán Null",
        emoji="🐉",
        rarity="mythic",
        min_weight_g=350000,
        max_weight_g=900000,
        credit_value=1500,
        flavor_text="Leyenda final del océano: la captura suprema de los 24 raros.",
        is_rare_dex=True,
        catch_weight=0.20,
    ),
)

assert len(_RARE_FISH_LIST) == 24, "RARE_FISH_IDS must contain exactly 24 unique rare fish"

FISH_CATALOG: dict[str, FishDef] = {
    f.fish_id: f for f in (*_REGULAR_FISH_LIST, *_RARE_FISH_LIST)
}
RARE_FISH_CATALOG: dict[str, FishDef] = {f.fish_id: f for f in _RARE_FISH_LIST}
RARE_FISH_IDS: tuple[str, ...] = tuple(f.fish_id for f in _RARE_FISH_LIST)


@dataclass(frozen=True)
class GatherZone:
    zone_id: str
    name: str
    kind: str  # "fish" | "mine"
    min_level: int
    cost_credits: int
    min_tier: str | None
    rare_weight_mult: float
    epic_weight_mult: float
    mythic_weight_mult: float
    bonus_shards_chance: float
    bonus_shards_max: int
    crate_drop_chance: float
    crate_id: str | None
    description: str


FishZone = GatherZone
MineZone = GatherZone

_FISH_ZONES_LIST: tuple[GatherZone, ...] = (
    GatherZone(
        zone_id="coastal_pier",
        name="Muelle Costero",
        kind="fish",
        min_level=1,
        cost_credits=15,
        min_tier=None,
        rare_weight_mult=1.0,
        epic_weight_mult=1.0,
        mythic_weight_mult=1.0,
        bonus_shards_chance=0.0,
        bonus_shards_max=0,
        crate_drop_chance=0.0,
        crate_id=None,
        description="Aguas tranquilas junto al puerto, ideales para todo tipo de capturas.",
    ),
    GatherZone(
        zone_id="coral_atoll",
        name="Atolón de Coral",
        kind="fish",
        min_level=4,
        cost_credits=30,
        min_tier=None,
        rare_weight_mult=1.6,
        epic_weight_mult=1.4,
        mythic_weight_mult=1.25,
        bonus_shards_chance=0.08,
        bonus_shards_max=1,
        crate_drop_chance=0.0,
        crate_id=None,
        description="Laguna tropical rebosante de especies exóticas y peces raros.",
    ),
    GatherZone(
        zone_id="abyssal_trench",
        name="Fosa Abisal",
        kind="fish",
        min_level=8,
        cost_credits=60,
        min_tier=None,
        rare_weight_mult=2.2,
        epic_weight_mult=2.5,
        mythic_weight_mult=2.3,
        bonus_shards_chance=0.16,
        bonus_shards_max=2,
        crate_drop_chance=0.04,
        crate_id="crate_standard",
        description="Profundidades oceánicas donde acechan colosos épicos y míticos.",
    ),
    GatherZone(
        zone_id="stellar_sea",
        name="Mar Estelar",
        kind="fish",
        min_level=10,
        cost_credits=90,
        min_tier="premium",
        rare_weight_mult=2.9,
        epic_weight_mult=3.3,
        mythic_weight_mult=3.6,
        bonus_shards_chance=0.35,
        bonus_shards_max=3,
        crate_drop_chance=0.12,
        crate_id="crate_stellar",
        description="Océano astral exclusivo [PREMIUM]+ con fragmentos y Cajas Estelares.",
    ),
)

FISH_ZONES: dict[str, GatherZone] = {z.zone_id: z for z in _FISH_ZONES_LIST}
FISH_ZONES_ORDER: tuple[str, ...] = tuple(z.zone_id for z in _FISH_ZONES_LIST)


def roll_fish_catch(
    rng: random.Random | None = None,
    zone_id: str = "coastal_pier",
) -> tuple[FishDef, int]:
    """Deterministically rolls a fish catch and its weight in grams for `zone_id`."""
    z_key = str(zone_id or "coastal_pier").strip().lower()
    zone = FISH_ZONES.get(z_key)
    if zone is None:
        raise ValueError(f"Zona de pesca desconocida: {zone_id!r}")
    r = rng or random.Random()
    all_fish = list(FISH_CATALOG.values())
    weights: list[float] = []
    for f in all_fish:
        w = f.catch_weight
        if f.rarity == "rare":
            w *= zone.rare_weight_mult
        elif f.rarity == "epic":
            w *= zone.epic_weight_mult
        elif f.rarity == "mythic":
            w *= zone.mythic_weight_mult
        weights.append(w)
    fish = r.choices(all_fish, weights=weights, k=1)[0]
    weight_g = r.randint(fish.min_weight_g, fish.max_weight_g)
    return fish, weight_g


# ---------------------------------------------------------------------------
# Mining Catalog: 4 Mining Zones + 12 Regular Ores + 24 Unique Rare Minerals
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OreDef:
    ore_id: str
    name: str
    emoji: str
    rarity: str
    min_weight_g: int
    max_weight_g: int
    credit_value: int
    flavor_text: str
    is_rare_dex: bool = False
    drop_weight: float = 1.0


_MINE_ZONES_LIST: tuple[GatherZone, ...] = (
    GatherZone(
        zone_id="surface_quarry",
        name="Cantera Superficial",
        kind="mine",
        min_level=1,
        cost_credits=15,
        min_tier=None,
        rare_weight_mult=1.0,
        epic_weight_mult=1.0,
        mythic_weight_mult=1.0,
        bonus_shards_chance=0.0,
        bonus_shards_max=0,
        crate_drop_chance=0.0,
        crate_id=None,
        description="Vetas abiertas de roca y cuarzo accesibles para cualquier minero.",
    ),
    GatherZone(
        zone_id="crystal_cavern",
        name="Caverna de Cristal",
        kind="mine",
        min_level=4,
        cost_credits=35,
        min_tier=None,
        rare_weight_mult=1.6,
        epic_weight_mult=1.45,
        mythic_weight_mult=1.3,
        bonus_shards_chance=0.10,
        bonus_shards_max=1,
        crate_drop_chance=0.0,
        crate_id=None,
        description="Galerías subterráneas iluminadas por geodas y gemas resonantes.",
    ),
    GatherZone(
        zone_id="magma_core",
        name="Núcleo de Magma",
        kind="mine",
        min_level=8,
        cost_credits=65,
        min_tier=None,
        rare_weight_mult=2.2,
        epic_weight_mult=2.5,
        mythic_weight_mult=2.3,
        bonus_shards_chance=0.18,
        bonus_shards_max=2,
        crate_drop_chance=0.05,
        crate_id="crate_standard",
        description="Cámaras volcánicas a alta presión donde cristalizan metales míticos.",
    ),
    GatherZone(
        zone_id="asteroid_belt",
        name="Cinturón de Asteroides",
        kind="mine",
        min_level=10,
        cost_credits=95,
        min_tier="premium",
        rare_weight_mult=2.9,
        epic_weight_mult=3.3,
        mythic_weight_mult=3.6,
        bonus_shards_chance=0.38,
        bonus_shards_max=3,
        crate_drop_chance=0.12,
        crate_id="crate_galactic",
        description="Vetas espaciales [PREMIUM]+ ricas en fragmentos cósmicos y Cajas Galácticas.",
    ),
)

MINE_ZONES: dict[str, GatherZone] = {z.zone_id: z for z in _MINE_ZONES_LIST}
MINE_ZONES_ORDER: tuple[str, ...] = tuple(z.zone_id for z in _MINE_ZONES_LIST)

_REGULAR_ORE_LIST: tuple[OreDef, ...] = (
    # Common (6)
    OreDef(
        ore_id="coal_chunk",
        name="Carbón Mineral",
        emoji="🪨",
        rarity="common",
        min_weight_g=120,
        max_weight_g=480,
        credit_value=22,
        flavor_text="Combustible denso extraído de las capas superficiales.",
        is_rare_dex=False,
        drop_weight=16.0,
    ),
    OreDef(
        ore_id="copper_vein",
        name="Veta de Cobre",
        emoji="🧱",
        rarity="common",
        min_weight_g=200,
        max_weight_g=750,
        credit_value=26,
        flavor_text="Metal rojizo maleable muy demandado por artesanos.",
        is_rare_dex=False,
        drop_weight=15.0,
    ),
    OreDef(
        ore_id="iron_nodule",
        name="Nódulo de Hierro",
        emoji="⚙️",
        rarity="common",
        min_weight_g=300,
        max_weight_g=1100,
        credit_value=30,
        flavor_text="Mena férrica pesada y confiable para forja.",
        is_rare_dex=False,
        drop_weight=14.0,
    ),
    OreDef(
        ore_id="quartz_white",
        name="Cuarzo Lechoso",
        emoji="🤍",
        rarity="common",
        min_weight_g=80,
        max_weight_g=340,
        credit_value=28,
        flavor_text="Prisma hexagonal de brillo limpio y uniforme.",
        is_rare_dex=False,
        drop_weight=14.0,
    ),
    OreDef(
        ore_id="pyrite_cube",
        name="Pirita Cúbica",
        emoji="🟨",
        rarity="common",
        min_weight_g=110,
        max_weight_g=420,
        credit_value=32,
        flavor_text="Cubos metálicos de geometría natural impecable.",
        is_rare_dex=False,
        drop_weight=13.0,
    ),
    OreDef(
        ore_id="basalt_slab",
        name="Laja de Basalto",
        emoji="⬛",
        rarity="common",
        min_weight_g=400,
        max_weight_g=1500,
        credit_value=25,
        flavor_text="Roca volcánica oscura de textura minimalista.",
        is_rare_dex=False,
        drop_weight=12.0,
    ),
    # Uncommon (4)
    OreDef(
        ore_id="silver_nugget",
        name="Pepita de Plata",
        emoji="🪙",
        rarity="uncommon",
        min_weight_g=90,
        max_weight_g=380,
        credit_value=70,
        flavor_text="Destello argénteo incrustado entre vetas de cuarzo.",
        is_rare_dex=False,
        drop_weight=6.5,
    ),
    OreDef(
        ore_id="amethyst_cluster",
        name="Drusa de Amatista",
        emoji="🟪",
        rarity="uncommon",
        min_weight_g=150,
        max_weight_g=620,
        credit_value=78,
        flavor_text="Puntas violetas que resuenan bajo la linterna.",
        is_rare_dex=False,
        drop_weight=6.0,
    ),
    OreDef(
        ore_id="amber_resin",
        name="Ámbar Fósil",
        emoji="🟧",
        rarity="uncommon",
        min_weight_g=60,
        max_weight_g=260,
        credit_value=86,
        flavor_text="Cápsula dorada que conserva burbujas milenarias.",
        is_rare_dex=False,
        drop_weight=5.5,
    ),
    OreDef(
        ore_id="obsidian_shard",
        name="Lasca de Obsidiana",
        emoji="🖤",
        rarity="uncommon",
        min_weight_g=180,
        max_weight_g=700,
        credit_value=94,
        flavor_text="Vidrio volcánico negro de filo espejado.",
        is_rare_dex=False,
        drop_weight=5.0,
    ),
    # Epic regular sellables (2)
    OreDef(
        ore_id="titanium_vein",
        name="Mena de Titanio",
        emoji="🔩",
        rarity="epic",
        min_weight_g=500,
        max_weight_g=1900,
        credit_value=245,
        flavor_text="Aleación ultraligera y extraordinariamente tenaz.",
        is_rare_dex=False,
        drop_weight=2.2,
    ),
    OreDef(
        ore_id="platinum_core",
        name="Núcleo de Platino",
        emoji="💿",
        rarity="epic",
        min_weight_g=350,
        max_weight_g=1300,
        credit_value=295,
        flavor_text="Metal noble inalterable hallado a gran profundidad.",
        is_rare_dex=False,
        drop_weight=1.8,
    ),
)

_RARE_ORE_LIST: tuple[OreDef, ...] = (
    # Rare (12)
    OreDef(
        ore_id="rare_ruby_heart",
        name="Rubí Carmesí",
        emoji="❤️",
        rarity="rare",
        min_weight_g=40,
        max_weight_g=180,
        credit_value=330,
        flavor_text="Corindón rojo intenso que arde bajo la luz.",
        is_rare_dex=True,
        drop_weight=0.95,
    ),
    OreDef(
        ore_id="rare_sapphire_deep",
        name="Zafiro Abisal",
        emoji="💙",
        rarity="rare",
        min_weight_g=45,
        max_weight_g=195,
        credit_value=345,
        flavor_text="Gema azul profunda de transparencia impecable.",
        is_rare_dex=True,
        drop_weight=0.95,
    ),
    OreDef(
        ore_id="rare_emerald_crown",
        name="Esmeralda Imperial",
        emoji="💚",
        rarity="rare",
        min_weight_g=50,
        max_weight_g=210,
        credit_value=360,
        flavor_text="Cristal verde vivo tallado por la presión tectónica.",
        is_rare_dex=True,
        drop_weight=0.90,
    ),
    OreDef(
        ore_id="rare_topaz_solar",
        name="Topacio Solar",
        emoji="💛",
        rarity="rare",
        min_weight_g=65,
        max_weight_g=240,
        credit_value=340,
        flavor_text="Destello ámbar cálido encerrado en facetas limpias.",
        is_rare_dex=True,
        drop_weight=0.90,
    ),
    OreDef(
        ore_id="rare_opal_fire",
        name="Ópalo de Fuego",
        emoji="🧡",
        rarity="rare",
        min_weight_g=35,
        max_weight_g=160,
        credit_value=375,
        flavor_text="Danza iridiscente de destellos naranjas y escarlatas.",
        is_rare_dex=True,
        drop_weight=0.88,
    ),
    OreDef(
        ore_id="rare_jade_tablet",
        name="Jade Imperial",
        emoji="🟢",
        rarity="rare",
        min_weight_g=180,
        max_weight_g=640,
        credit_value=355,
        flavor_text="Piedra serena y sedosa venerada por coleccionistas.",
        is_rare_dex=True,
        drop_weight=0.88,
    ),
    OreDef(
        ore_id="rare_moonstone_orb",
        name="Piedra Lunar",
        emoji="🌙",
        rarity="rare",
        min_weight_g=70,
        max_weight_g=280,
        credit_value=385,
        flavor_text="Adularescencia plateada que recuerda a la medianoche.",
        is_rare_dex=True,
        drop_weight=0.92,
    ),
    OreDef(
        ore_id="rare_sunstone_prism",
        name="Heliolita Prisma",
        emoji="☀️",
        rarity="rare",
        min_weight_g=75,
        max_weight_g=290,
        credit_value=390,
        flavor_text="Feldespato aventurinado con inclusiones cobrizas.",
        is_rare_dex=True,
        drop_weight=0.86,
    ),
    OreDef(
        ore_id="rare_aquamarine_drop",
        name="Aguamarina Pura",
        emoji="💧",
        rarity="rare",
        min_weight_g=55,
        max_weight_g=220,
        credit_value=365,
        flavor_text="Berilo cristalino del color del hielo marino.",
        is_rare_dex=True,
        drop_weight=0.88,
    ),
    OreDef(
        ore_id="rare_garnet_star",
        name="Granate Estrellado",
        emoji="🔴",
        rarity="rare",
        min_weight_g=60,
        max_weight_g=230,
        credit_value=350,
        flavor_text="Muestra un asterismo de cuatro puntas al girarlo.",
        is_rare_dex=True,
        drop_weight=0.85,
    ),
    OreDef(
        ore_id="rare_turquoise_vein",
        name="Turquesa Ancestral",
        emoji="🩵",
        rarity="rare",
        min_weight_g=110,
        max_weight_g=410,
        credit_value=370,
        flavor_text="Surcada por finas matrices oscuras como un mapa.",
        is_rare_dex=True,
        drop_weight=0.82,
    ),
    OreDef(
        ore_id="rare_bismuth_step",
        name="Cristal de Bismuto",
        emoji="🌈",
        rarity="rare",
        min_weight_g=140,
        max_weight_g=520,
        credit_value=415,
        flavor_text="Laberinto escalonado de óxido tornasolado.",
        is_rare_dex=True,
        drop_weight=0.80,
    ),
    # Epic (8)
    OreDef(
        ore_id="rare_diamond_frost",
        name="Diamante Glacial",
        emoji="💎",
        rarity="epic",
        min_weight_g=30,
        max_weight_g=145,
        credit_value=580,
        flavor_text="Carbono puro sometido a presiones abismales.",
        is_rare_dex=True,
        drop_weight=0.62,
    ),
    OreDef(
        ore_id="rare_alexandrite_eye",
        name="Alejandrita Camaleón",
        emoji="🔮",
        rarity="epic",
        min_weight_g=35,
        max_weight_g=155,
        credit_value=610,
        flavor_text="Verde a la luz del día, púrpura bajo fuego.",
        is_rare_dex=True,
        drop_weight=0.60,
    ),
    OreDef(
        ore_id="rare_meteorite_iron",
        name="Meteorito Condrita",
        emoji="☄️",
        rarity="epic",
        min_weight_g=850,
        max_weight_g=3400,
        credit_value=640,
        flavor_text="Hierro extraterrestre con patrones de Widmanstätten.",
        is_rare_dex=True,
        drop_weight=0.58,
    ),
    OreDef(
        ore_id="rare_tanzanite_spire",
        name="Aguja de Tanzanita",
        emoji="🔷",
        rarity="epic",
        min_weight_g=45,
        max_weight_g=190,
        credit_value=625,
        flavor_text="Tricroísmo índigo-violeta de rareza extraordinaria.",
        is_rare_dex=True,
        drop_weight=0.55,
    ),
    OreDef(
        ore_id="rare_painite_crimson",
        name="Painita Escarlata",
        emoji="♦️",
        rarity="epic",
        min_weight_g=25,
        max_weight_g=120,
        credit_value=670,
        flavor_text="Uno de los boratos más escasos jamás catalogados.",
        is_rare_dex=True,
        drop_weight=0.55,
    ),
    OreDef(
        ore_id="rare_gold_vein_pure",
        name="Oro Cristalizado",
        emoji="👑",
        rarity="epic",
        min_weight_g=260,
        max_weight_g=980,
        credit_value=650,
        flavor_text="Dendritas de oro nativo de pureza casi absoluta.",
        is_rare_dex=True,
        drop_weight=0.58,
    ),
    OreDef(
        ore_id="rare_void_onyx",
        name="Ónix del Vacío",
        emoji="⚫",
        rarity="epic",
        min_weight_g=150,
        max_weight_g=560,
        credit_value=600,
        flavor_text="Absorbe casi toda la luz que toca su superficie.",
        is_rare_dex=True,
        drop_weight=0.52,
    ),
    OreDef(
        ore_id="rare_lightning_fulgurite",
        name="Fulgurita de Tormenta",
        emoji="⚡",
        rarity="epic",
        min_weight_g=190,
        max_weight_g=740,
        credit_value=660,
        flavor_text="Sílice vitrificada por el impacto directo de un rayo.",
        is_rare_dex=True,
        drop_weight=0.52,
    ),
    # Mythic (4)
    OreDef(
        ore_id="rare_stardust_geode",
        name="Geoda de Polvo Estelar",
        emoji="✨",
        rarity="mythic",
        min_weight_g=320,
        max_weight_g=1250,
        credit_value=990,
        flavor_text="Interior tapizado de microcristales que titilan solos.",
        is_rare_dex=True,
        drop_weight=0.32,
    ),
    OreDef(
        ore_id="rare_chrono_crystal",
        name="Cristal Crono",
        emoji="⏳",
        rarity="mythic",
        min_weight_g=180,
        max_weight_g=680,
        credit_value=1160,
        flavor_text="Vibra a una frecuencia constante e inmutable.",
        is_rare_dex=True,
        drop_weight=0.28,
    ),
    OreDef(
        ore_id="rare_nebula_diamond",
        name="Diamante Nebular",
        emoji="🌌",
        rarity="mythic",
        min_weight_g=90,
        max_weight_g=360,
        credit_value=1290,
        flavor_text="Forjado en la onda expansiva de una supernova.",
        is_rare_dex=True,
        drop_weight=0.25,
    ),
    OreDef(
        ore_id="rare_null_monolith",
        name="Monolito Null",
        emoji="🔳",
        rarity="mythic",
        min_weight_g=1200,
        max_weight_g=4800,
        credit_value=1550,
        flavor_text="Prisma monocromo perfecto: la joya suprema de la minería.",
        is_rare_dex=True,
        drop_weight=0.20,
    ),
)

assert len(_RARE_ORE_LIST) == 24, "RARE_ORE_IDS must contain exactly 24 unique rare minerals"

ORE_CATALOG: dict[str, OreDef] = {
    o.ore_id: o for o in (*_REGULAR_ORE_LIST, *_RARE_ORE_LIST)
}
RARE_ORE_CATALOG: dict[str, OreDef] = {o.ore_id: o for o in _RARE_ORE_LIST}
RARE_ORE_IDS: tuple[str, ...] = tuple(o.ore_id for o in _RARE_ORE_LIST)


def roll_mine_drop(
    zone_id: str = "surface_quarry",
    rng: random.Random | None = None,
) -> tuple[OreDef, int]:
    """Deterministically rolls a mineral/gem drop and its weight in grams for `zone_id`."""
    z_key = str(zone_id or "surface_quarry").strip().lower()
    zone = MINE_ZONES.get(z_key)
    if zone is None:
        raise ValueError(f"Zona de minería desconocida: {zone_id!r}")
    r = rng or random.Random()
    all_ores = list(ORE_CATALOG.values())
    weights: list[float] = []
    for o in all_ores:
        w = o.drop_weight
        if o.rarity == "rare":
            w *= zone.rare_weight_mult
        elif o.rarity == "epic":
            w *= zone.epic_weight_mult
        elif o.rarity == "mythic":
            w *= zone.mythic_weight_mult
        weights.append(w)
    ore = r.choices(all_ores, weights=weights, k=1)[0]
    weight_g = r.randint(ore.min_weight_g, ore.max_weight_g)
    return ore, weight_g


# ---------------------------------------------------------------------------
# Global Shop Items: Eggs (4), Speedups (2), Care (4), Backgrounds (10), Badges (8)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GlobalShopItem:
    item_id: str
    name: str
    category: str  # "egg" | "incubator" | "pet_care" | "background" | "badge"
    price_credits: int
    price_shards: int
    description: str
    usable: bool = False
    equipable: bool = False
    asset_filename: str = ""
    effect: dict[str, Any] = field(default_factory=dict)


BG_THEMES: dict[str, dict[str, Any]] = {
    "bg_default": {
        "name": "Blanco Null",
        "price_credits": 0,
        "price_shards": 0,
        "pattern": "solid",
        "palette": {
            "bg": "#FFFFFF",
            "ink": "#0B0B0F",
            "muted": "#6B7280",
            "accent": "#111827",
            "border": "#E5E7EB",
        },
        "description": "Fondo minimalista clásico de Null.",
    },
    "bg_grid": {
        "name": "Cuadrícula Técnica",
        "price_credits": 600,
        "price_shards": 0,
        "pattern": "grid",
        "palette": {
            "bg": "#FFFFFF",
            "ink": "#0B0B0F",
            "muted": "#64748B",
            "accent": "#0F172A",
            "border": "#CBD5E1",
        },
        "description": "Retícula arquitectónica ultra limpia.",
    },
    "bg_dots": {
        "name": "Matriz de Puntos",
        "price_credits": 650,
        "price_shards": 0,
        "pattern": "dots",
        "palette": {
            "bg": "#FAFAFA",
            "ink": "#0B0B0F",
            "muted": "#71717A",
            "accent": "#18181B",
            "border": "#E4E4E7",
        },
        "description": "Patrón de puntos sutil estilo cuaderno técnico.",
    },
    "bg_terminal": {
        "name": "Terminal Monocroma",
        "price_credits": 1100,
        "price_shards": 2,
        "pattern": "terminal",
        "palette": {
            "bg": "#0B0B0F",
            "ink": "#F8FAFC",
            "muted": "#94A3B8",
            "accent": "#22C55E",
            "border": "#1E293B",
        },
        "description": "Estética consola oscura con acento fósforo.",
    },
    "bg_paper": {
        "name": "Papel Editorial",
        "price_credits": 850,
        "price_shards": 0,
        "pattern": "paper",
        "palette": {
            "bg": "#FBF9F4",
            "ink": "#1C1917",
            "muted": "#78716C",
            "accent": "#44403C",
            "border": "#E7E5E4",
        },
        "description": "Tono marfil cálido inspirado en papel fino.",
    },
    "bg_sunset_mist": {
        "name": "Bruma de Ocaso",
        "price_credits": 1400,
        "price_shards": 4,
        "pattern": "gradient_sunset",
        "palette": {
            "bg": "#FFF7F2",
            "ink": "#1F172A",
            "muted": "#7C6F7D",
            "accent": "#EA580C",
            "border": "#FED7AA",
        },
        "description": "Degradado pastel de atardecer suave.",
    },
    "bg_ocean_mist": {
        "name": "Bruma Oceánica",
        "price_credits": 1400,
        "price_shards": 4,
        "pattern": "gradient_ocean",
        "palette": {
            "bg": "#F2F9FF",
            "ink": "#0C1E2E",
            "muted": "#5A748A",
            "accent": "#0284C7",
            "border": "#BAE6FD",
        },
        "description": "Gradiente marino luminoso y sereno.",
    },
    "bg_mono_ink": {
        "name": "Tinta Sumi",
        "price_credits": 1900,
        "price_shards": 6,
        "pattern": "ink_wash",
        "palette": {
            "bg": "#F4F4F5",
            "ink": "#09090B",
            "muted": "#52525B",
            "accent": "#18181B",
            "border": "#D4D4D8",
        },
        "description": "Trazos geométricos inspirados en tinta negra.",
    },
    "bg_circuit": {
        "name": "Circuito de Silicio",
        "price_credits": 2400,
        "price_shards": 10,
        "pattern": "circuit",
        "palette": {
            "bg": "#0F172A",
            "ink": "#F1F5F9",
            "muted": "#94A3B8",
            "accent": "#38BDF8",
            "border": "#334155",
        },
        "description": "Pistas de circuito grabado con precisión.",
    },
    "bg_gold_foil": {
        "name": "Lámina Dorada",
        "price_credits": 4500,
        "price_shards": 20,
        "pattern": "gold_foil",
        "palette": {
            "bg": "#FFFDF7",
            "ink": "#1C1917",
            "muted": "#854D0E",
            "accent": "#CA8A04",
            "border": "#FDE68A",
        },
        "description": "Acabado minimalista de lujo con filos dorados.",
    },
    "bg_nebula_void": {
        "name": "Vacío Nebular",
        "price_credits": 5200,
        "price_shards": 28,
        "pattern": "nebula_void",
        "palette": {
            "bg": "#090814",
            "ink": "#F8FAFC",
            "muted": "#A5B4FC",
            "accent": "#8B5CF6",
            "border": "#312E81",
        },
        "exclusive_galactic": True,
        "description": "Tinta cósmica profunda con estrellas tenues y nebulosa índigo/violeta.",
    },
    "bg_starlight_grid": {
        "name": "Rejilla Estelar",
        "price_credits": 4600,
        "price_shards": 24,
        "pattern": "starlight_grid",
        "palette": {
            "bg": "#0B101B",
            "ink": "#F1F5F9",
            "muted": "#94A3B8",
            "accent": "#38BDF8",
            "border": "#1E293B",
        },
        "exclusive_galactic": True,
        "description": "Pizarra nocturna profunda con retícula de constelaciones y destellos estelares.",
    },
}

BADGE_CATALOG: dict[str, dict[str, Any]] = {
    "badge_founder": {
        "name": "Insignia Fundador",
        "price_credits": 1200,
        "price_shards": 5,
        "description": "Emblema minimalista de los pioneros de Null v2.4.",
    },
    "badge_angler": {
        "name": "Maestro Pescador",
        "price_credits": 1500,
        "price_shards": 6,
        "description": "Distintivo de paciencia frente a los 24 peces raros.",
    },
    "badge_tamer": {
        "name": "Domador de Mascotas",
        "price_credits": 1500,
        "price_shards": 6,
        "description": "Reconocimiento al cuidado y entrenamiento de mascotas.",
    },
    "badge_champion": {
        "name": "Campeón de Arena",
        "price_credits": 2200,
        "price_shards": 10,
        "description": "Sello dorado para estrategas de batallas PvP.",
    },
    "badge_tycoon": {
        "name": "Magnate Global",
        "price_credits": 3200,
        "price_shards": 12,
        "description": "Emblema reservado para grandes fortunas.",
    },
    "badge_nightowl": {
        "name": "Búho Nocturno",
        "price_credits": 1100,
        "price_shards": 4,
        "description": "Para quienes dominan el chat pasada la medianoche.",
    },
    "badge_collector": {
        "name": "Coleccionista Supremo",
        "price_credits": 2800,
        "price_shards": 14,
        "description": "Homenaje a quienes buscan completar cada vitrina.",
    },
    "badge_void": {
        "name": "Sello del Vacío",
        "price_credits": 5000,
        "price_shards": 25,
        "description": "Insignia mítica tallada en geometría pura.",
    },
    "badge_astral": {
        "name": "Emblema Astral",
        "price_credits": 4200,
        "price_shards": 22,
        "exclusive_galactic": True,
        "description": "Insignia galáctica forjada en las bóvedas de la Ciudadela Astral.",
    },
    "badge_nova": {
        "name": "Insignia Supernova",
        "price_credits": 5800,
        "price_shards": 30,
        "exclusive_galactic": True,
        "description": "Distintivo cósmico exclusivo del Horizonte de Sucesos.",
    },
}

PET_VISUAL_VARIANTS: tuple[str, ...] = ("normal", "monocroma", "invertida", "shiny")

MYSTERY_CRATE_IDS: tuple[str, ...] = ("crate_standard", "crate_stellar", "crate_galactic")

MYSTERY_CRATE_LOOT_TABLES: dict[str, tuple[dict[str, Any], ...]] = {
    "crate_standard": (
        {"kind": "currency", "weight": 34.0, "credits": (450, 850), "shards": (1, 2)},
        {"kind": "shards_pack", "weight": 24.0, "credits": (180, 320), "shards": (3, 6)},
        {
            "kind": "care_bundle",
            "weight": 22.0,
            "credits": (100, 180),
            "shards": (0, 1),
            "items": (("pet_kibble", 2), ("pet_toy", 1), ("pet_soap", 1)),
        },
        {
            "kind": "egg_rare",
            "weight": 13.0,
            "credits": (80, 160),
            "shards": (0, 1),
            "items": (("egg_rare", 1),),
        },
        {
            "kind": "egg_epic",
            "weight": 4.0,
            "credits": (0, 0),
            "shards": (1, 2),
            "items": (("egg_epic", 1),),
        },
        {
            "kind": "cosmetic",
            "weight": 3.0,
            "cosmetics": ("bg_starlight_grid", "badge_astral"),
            "duplicate_shards": 15,
        },
    ),
    "crate_stellar": (
        {"kind": "currency", "weight": 28.0, "credits": (1400, 2400), "shards": (8, 15)},
        {
            "kind": "care_bundle",
            "weight": 18.0,
            "credits": (250, 450),
            "shards": (5, 8),
            "items": (("pet_feast", 2), ("incubator_boost_1h", 1)),
        },
        {
            "kind": "egg_rare",
            "weight": 22.0,
            "credits": (200, 400),
            "shards": (4, 7),
            "items": (("egg_rare", 1),),
        },
        {
            "kind": "egg_epic",
            "weight": 18.0,
            "credits": (250, 500),
            "shards": (3, 6),
            "items": (("egg_epic", 1),),
        },
        {
            "kind": "egg_mythic",
            "weight": 4.0,
            "credits": (0, 0),
            "shards": (4, 8),
            "items": (("egg_mythic", 1),),
        },
        {
            "kind": "cosmetic",
            "weight": 10.0,
            "cosmetics": ("bg_starlight_grid", "bg_nebula_void", "badge_astral", "badge_nova"),
            "duplicate_shards": 24,
        },
    ),
    "crate_galactic": (
        {"kind": "currency", "weight": 24.0, "credits": (3800, 6200), "shards": (24, 42)},
        {
            "kind": "care_bundle",
            "weight": 14.0,
            "credits": (600, 1100),
            "shards": (12, 18),
            "items": (("incubator_instant", 1), ("pet_feast", 2)),
        },
        {
            "kind": "egg_epic",
            "weight": 26.0,
            "credits": (500, 950),
            "shards": (10, 16),
            "items": (("egg_epic", 1),),
        },
        {
            "kind": "egg_mythic",
            "weight": 16.0,
            "credits": (400, 900),
            "shards": (8, 14),
            "items": (("egg_mythic", 1),),
        },
        {
            "kind": "cosmetic",
            "weight": 20.0,
            "cosmetics": ("bg_nebula_void", "bg_starlight_grid", "badge_astral", "badge_nova"),
            "duplicate_shards": 35,
        },
    ),
}


def _build_global_shop_items() -> dict[str, GlobalShopItem]:
    items: list[GlobalShopItem] = [
        # 4 Eggs
        GlobalShopItem(
            item_id="egg_common",
            name=EGG_CATALOG["common"].name,
            category="egg",
            price_credits=EGG_CATALOG["common"].price_credits,
            price_shards=EGG_CATALOG["common"].price_shards,
            description=EGG_CATALOG["common"].description,
            usable=True,
            asset_filename="egg_common.png",
            effect={"egg_type": "common"},
        ),
        GlobalShopItem(
            item_id="egg_rare",
            name=EGG_CATALOG["rare"].name,
            category="egg",
            price_credits=EGG_CATALOG["rare"].price_credits,
            price_shards=EGG_CATALOG["rare"].price_shards,
            description=EGG_CATALOG["rare"].description,
            usable=True,
            asset_filename="egg_rare.png",
            effect={"egg_type": "rare"},
        ),
        GlobalShopItem(
            item_id="egg_epic",
            name=EGG_CATALOG["epic"].name,
            category="egg",
            price_credits=EGG_CATALOG["epic"].price_credits,
            price_shards=EGG_CATALOG["epic"].price_shards,
            description=EGG_CATALOG["epic"].description,
            usable=True,
            asset_filename="egg_epic.png",
            effect={"egg_type": "epic"},
        ),
        GlobalShopItem(
            item_id="egg_mythic",
            name=EGG_CATALOG["mythic"].name,
            category="egg",
            price_credits=EGG_CATALOG["mythic"].price_credits,
            price_shards=EGG_CATALOG["mythic"].price_shards,
            description=EGG_CATALOG["mythic"].description,
            usable=True,
            asset_filename="egg_mythic.png",
            effect={"egg_type": "mythic"},
        ),
        # 2 Incubator speedups
        GlobalShopItem(
            item_id="incubator_boost_1h",
            name="Acelerador Térmico (1h)",
            category="incubator",
            price_credits=350,
            price_shards=1,
            description="Reduce en 1 hora el tiempo restante de un huevo en incubación.",
            usable=True,
            asset_filename="incubator_boost_1h.png",
            effect={"speedup_seconds": 3600},
        ),
        GlobalShopItem(
            item_id="incubator_instant",
            name="Catalizador Instantáneo",
            category="incubator",
            price_credits=1600,
            price_shards=8,
            description="Completa al instante la incubación de un huevo activo.",
            usable=True,
            asset_filename="incubator_instant.png",
            effect={"speedup_seconds": 86400 * 7},
        ),
        # 4 Pet care consumables
        GlobalShopItem(
            item_id="pet_kibble",
            name="Pienso Nutritivo",
            category="pet_care",
            price_credits=120,
            price_shards=0,
            description="Restaura +40 Hambre y +5 Cariño a una mascota.",
            usable=True,
            asset_filename="pet_kibble.png",
            effect={"hunger": 40, "affection": 5, "hygiene": 0, "pet_xp": 15},
        ),
        GlobalShopItem(
            item_id="pet_feast",
            name="Banquete Gourmet",
            category="pet_care",
            price_credits=320,
            price_shards=0,
            description="Restaura +75 Hambre, +25 Cariño y otorga +40 XP a tu mascota.",
            usable=True,
            asset_filename="pet_feast.png",
            effect={"hunger": 75, "affection": 25, "hygiene": 0, "pet_xp": 40},
        ),
        GlobalShopItem(
            item_id="pet_toy",
            name="Cubo Interactivo",
            category="pet_care",
            price_credits=150,
            price_shards=0,
            description="Restaura +45 Cariño y otorga +20 XP a una mascota.",
            usable=True,
            asset_filename="pet_toy.png",
            effect={"hunger": 0, "affection": 45, "hygiene": 0, "pet_xp": 20},
        ),
        GlobalShopItem(
            item_id="pet_soap",
            name="Espuma Mineral",
            category="pet_care",
            price_credits=130,
            price_shards=0,
            description="Restaura +50 Higiene y +10 Cariño a una mascota.",
            usable=True,
            asset_filename="pet_soap.png",
            effect={"hunger": 0, "affection": 10, "hygiene": 50, "pet_xp": 15},
        ),
        # 3 Mystery Crates ("Cajas Misteriosas")
        GlobalShopItem(
            item_id="crate_standard",
            name="Caja Misteriosa Estándar",
            category="crate",
            price_credits=600,
            price_shards=0,
            description="Contiene créditos, fragmentos, lotes de cuidado o huevos raros.",
            usable=True,
            asset_filename="crate_standard.png",
            effect={"crate_id": "crate_standard"},
        ),
        GlobalShopItem(
            item_id="crate_stellar",
            name="Caja Estelar",
            category="crate",
            price_credits=1800,
            price_shards=8,
            description="Reliquia orbital con abundantes fragmentos, huevos raros/épicos o cosméticos astrales.",
            usable=True,
            asset_filename="crate_stellar.png",
            effect={"crate_id": "crate_stellar"},
        ),
        GlobalShopItem(
            item_id="crate_galactic",
            name="Caja Galáctica",
            category="crate",
            price_credits=4500,
            price_shards=25,
            description="Cápsula del Horizonte de Sucesos con huevos épicos/míticos, fortunas y cosméticos galácticos.",
            usable=True,
            asset_filename="crate_galactic.png",
            effect={"crate_id": "crate_galactic"},
        ),
    ]
    # 10 Backgrounds
    for bg_id, meta in BG_THEMES.items():
        items.append(
            GlobalShopItem(
                item_id=bg_id,
                name=str(meta["name"]),
                category="background",
                price_credits=int(meta["price_credits"]),
                price_shards=int(meta["price_shards"]),
                description=str(meta["description"]),
                usable=False,
                equipable=True,
                asset_filename=f"{bg_id}.png",
                effect={
                    "bg_id": bg_id,
                    "pattern": meta["pattern"],
                    "palette": dict(meta["palette"]),
                },
            )
        )
    # 8 Badges
    for badge_id, meta in BADGE_CATALOG.items():
        items.append(
            GlobalShopItem(
                item_id=badge_id,
                name=str(meta["name"]),
                category="badge",
                price_credits=int(meta["price_credits"]),
                price_shards=int(meta["price_shards"]),
                description=str(meta["description"]),
                usable=False,
                equipable=True,
                asset_filename=f"{badge_id}.png",
                effect={"badge_id": badge_id},
            )
        )
    return {item.item_id: item for item in items}


GLOBAL_SHOP_ITEMS: dict[str, GlobalShopItem] = _build_global_shop_items()


# ---------------------------------------------------------------------------
# Daily Quest Templates (5 deterministic quests per UTC day)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QuestTemplate:
    quest_key: str
    action_type: str
    title: str
    description: str
    target: int
    reward_credits: int
    reward_shards: int


QUEST_TEMPLATES: tuple[QuestTemplate, ...] = (
    QuestTemplate(
        quest_key="chat_5",
        action_type="chat_msg",
        title="Charla Activa",
        description="Envía 5 mensajes válidos (con XP) en el servidor.",
        target=5,
        reward_credits=180,
        reward_shards=1,
    ),
    QuestTemplate(
        quest_key="chat_12",
        action_type="chat_msg",
        title="Conversación Constante",
        description="Envía 12 mensajes válidos (con XP) en el servidor.",
        target=12,
        reward_credits=340,
        reward_shards=2,
    ),
    QuestTemplate(
        quest_key="fish_3",
        action_type="fish_cast",
        title="Lances Matutinos",
        description="Lanza la caña 3 veces en pesca.",
        target=3,
        reward_credits=160,
        reward_shards=1,
    ),
    QuestTemplate(
        quest_key="fish_6",
        action_type="fish_cast",
        title="Jornada de Pesca",
        description="Lanza la caña 6 veces en pesca.",
        target=6,
        reward_credits=300,
        reward_shards=2,
    ),
    QuestTemplate(
        quest_key="pet_care_2",
        action_type="pet_care",
        title="Cuidado Diario",
        description="Realiza 2 acciones de cuidado a tu mascota.",
        target=2,
        reward_credits=170,
        reward_shards=1,
    ),
    QuestTemplate(
        quest_key="pet_explore_1",
        action_type="pet_explore",
        title="Expedición Segura",
        description="Completa 1 exploración con tu mascota.",
        target=1,
        reward_credits=240,
        reward_shards=2,
    ),
    QuestTemplate(
        quest_key="pet_battle_1",
        action_type="pet_battle",
        title="Espíritu Competitivo",
        description="Participa en 1 combate de mascotas.",
        target=1,
        reward_credits=220,
        reward_shards=2,
    ),
    QuestTemplate(
        quest_key="daily_claim_1",
        action_type="daily_claim",
        title="Rutina Fiel",
        description="Reclama tu recompensa diaria global.",
        target=1,
        reward_credits=140,
        reward_shards=1,
    ),
    QuestTemplate(
        quest_key="local_work_2",
        action_type="local_work",
        title="Jornada Laboral",
        description="Trabaja o explora 2 veces en la economía local.",
        target=2,
        reward_credits=200,
        reward_shards=1,
    ),
    QuestTemplate(
        quest_key="minigame_2",
        action_type="minigame_play",
        title="Tarde de Minijuegos",
        description="Juega 2 partidas de casino o minijuegos.",
        target=2,
        reward_credits=210,
        reward_shards=1,
    ),
)

QUEST_TEMPLATE_BY_KEY: dict[str, QuestTemplate] = {q.quest_key: q for q in QUEST_TEMPLATES}


def generate_daily_quests(user_id: int, utc_date: str) -> list[QuestTemplate]:
    """Deterministically picks 5 unique daily quests for (user_id, utc_date)."""
    seed_bytes = hashlib.sha256(f"null-rpg-quests:{int(user_id)}:{utc_date}".encode("utf-8")).digest()
    seed_int = int.from_bytes(seed_bytes[:8], "big")
    rng = random.Random(seed_int)
    # Group by action_type so the 5 daily quests cover 5 distinct action types.
    by_action: dict[str, list[QuestTemplate]] = {}
    for tmpl in QUEST_TEMPLATES:
        by_action.setdefault(tmpl.action_type, []).append(tmpl)
    action_types = sorted(by_action.keys())
    chosen_actions = rng.sample(action_types, 5)
    return [rng.choice(by_action[a]) for a in chosen_actions]


# ---------------------------------------------------------------------------
# Pure Level & XP Curves
# ---------------------------------------------------------------------------


def xp_to_next_level(level: int) -> int:
    """XP required to advance from `level` to `level + 1`."""
    lv = max(1, int(level))
    return 100 + 50 * (lv - 1) + 25 * (lv - 1) * (lv - 1)


def xp_for_level(level: int) -> int:
    """Total cumulative XP required to reach `level` (level 1 = 0)."""
    lv = max(1, int(level))
    if lv == 1:
        return 0
    n = lv - 1
    # Sum_{k=0}^{n-1} (100 + 50*k + 25*k^2)
    sum_k = n * (n - 1) // 2
    sum_k2 = (n - 1) * n * (2 * n - 1) // 6
    return 100 * n + 50 * sum_k + 25 * sum_k2


def level_from_xp(xp: int) -> int:
    """Computes current level (>= 1) from total cumulative XP."""
    total = max(0, int(xp))
    if total == 0:
        return 1
    lo, hi = 1, 2
    while xp_for_level(hi) <= total:
        lo = hi
        hi *= 2
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if xp_for_level(mid) <= total:
            lo = mid
        else:
            hi = mid
    return lo


def xp_progress(xp: int) -> tuple[int, int, int]:
    """Returns `(level, xp_into_current_level, xp_needed_for_next_level)`."""
    total = max(0, int(xp))
    lv = level_from_xp(total)
    base = xp_for_level(lv)
    needed = xp_to_next_level(lv)
    return lv, total - base, needed


def pet_xp_to_next_level(level: int) -> int:
    lv = max(1, int(level))
    return 80 + 40 * (lv - 1) + 15 * (lv - 1) * (lv - 1)


def pet_xp_for_level(level: int) -> int:
    lv = max(1, int(level))
    if lv == 1:
        return 0
    n = lv - 1
    sum_k = n * (n - 1) // 2
    sum_k2 = (n - 1) * n * (2 * n - 1) // 6
    return 80 * n + 40 * sum_k + 15 * sum_k2


def pet_level_from_xp(xp: int) -> int:
    total = max(0, int(xp))
    if total == 0:
        return 1
    lo, hi = 1, 2
    while pet_xp_for_level(hi) <= total:
        lo = hi
        hi *= 2
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if pet_xp_for_level(mid) <= total:
            lo = mid
        else:
            hi = mid
    return lo


# ---------------------------------------------------------------------------
# Pet Care Decay & Condition Factor
# ---------------------------------------------------------------------------


def compute_decayed_care(
    affection: int,
    hunger: int,
    hygiene: int,
    elapsed_seconds: float,
) -> tuple[int, int, int]:
    """Computes decayed `(affection, hunger, hygiene)` clamped strictly to `[0, 100]`."""
    raw_elapsed = float(elapsed_seconds)
    hours = (max(0.0, raw_elapsed) / 3600.0) if math.isfinite(raw_elapsed) else 0.0
    base_aff = max(0.0, min(100.0, float(affection)))
    base_hun = max(0.0, min(100.0, float(hunger)))
    base_hyg = max(0.0, min(100.0, float(hygiene)))
    new_aff = int(round(max(0.0, min(100.0, base_aff - hours * 1.5))))
    new_hun = int(round(max(0.0, min(100.0, base_hun - hours * 3.0))))
    new_hyg = int(round(max(0.0, min(100.0, base_hyg - hours * 2.0))))
    return new_aff, new_hun, new_hyg


def care_condition_factor(affection: int, hunger: int, hygiene: int) -> float:
    """Maps average care (0-100) to combat condition multiplier `[0.80, 1.10]`."""
    avg = (
        max(0, min(100, int(affection)))
        + max(0, min(100, int(hunger)))
        + max(0, min(100, int(hygiene)))
    ) / 300.0
    return round(0.80 + 0.30 * avg, 4)


# ---------------------------------------------------------------------------
# Deterministic Pet PvP Battle Simulator (ZERO tier / P2W bonus!)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BattleResult:
    winner: str  # "a" | "b"
    winner_pet_id: int
    loser_pet_id: int
    turns: int
    pet_a_max_hp: int
    pet_a_hp: int
    pet_b_max_hp: int
    pet_b_hp: int
    log: tuple[dict[str, Any], ...]
    seed: int


def _pet_field(pet: Any, key: str, default: Any = 0) -> Any:
    if isinstance(pet, dict):
        return pet.get(key, default)
    return getattr(pet, key, default)


def simulate_pet_battle(
    pet_a: Any,
    pet_b: Any,
    seed: int | None = None,
) -> BattleResult:
    """Deterministic turn-based Pet PvP simulator.

    Uses ONLY pet stats (`stat_atk`, `stat_def`, `stat_hunt`, `stat_res`),
    `level`, `rarity`, and care condition (`affection`, `hunger`, `hygiene`).
    NEVER accepts or applies any tier/P2W modifier.
    """
    actual_seed = int(seed) if seed is not None else random.SystemRandom().randrange(1, 2**31 - 1)
    rng = random.Random(actual_seed)

    def _stats(pet: Any) -> dict[str, Any]:
        lv = max(1, int(_pet_field(pet, "level", 1)))
        rarity = str(_pet_field(pet, "rarity", "common")).lower()
        r_mult = RARITY_COMBAT_MULT.get(rarity, 1.0)
        cond = care_condition_factor(
            int(_pet_field(pet, "affection", 80)),
            int(_pet_field(pet, "hunger", 80)),
            int(_pet_field(pet, "hygiene", 80)),
        )
        scale = r_mult * cond
        atk = (max(1, int(_pet_field(pet, "stat_atk", 10))) + lv * 1.4) * scale
        defense = (max(1, int(_pet_field(pet, "stat_def", 10))) + lv * 1.2) * scale
        hunt = (max(1, int(_pet_field(pet, "stat_hunt", 10))) + lv * 0.9) * scale
        res = (max(1, int(_pet_field(pet, "stat_res", 10))) + lv * 1.5) * scale
        max_hp = max(50, int(round(80 + res * 4.5 + defense * 1.5 + lv * 8)))
        crit_chance = min(0.35, 0.05 + hunt * 0.0045)
        crit_resist = min(0.20, res * 0.002)
        return {
            "pet_id": int(_pet_field(pet, "pet_id", 0)),
            "atk": atk,
            "def": defense,
            "hunt": hunt,
            "res": res,
            "max_hp": max_hp,
            "hp": max_hp,
            "crit_chance": crit_chance,
            "crit_resist": crit_resist,
        }

    sa = _stats(pet_a)
    sb = _stats(pet_b)

    # Initiative determined by HUNT + deterministic slight roll
    init_a = sa["hunt"] + rng.uniform(0.0, 2.5)
    init_b = sb["hunt"] + rng.uniform(0.0, 2.5)
    order: list[str] = ["a", "b"] if init_a >= init_b else ["b", "a"]

    fighters = {"a": sa, "b": sb}
    battle_log: list[dict[str, Any]] = []
    max_turns = 25
    turns_played = 0

    for turn in range(1, max_turns + 1):
        turns_played = turn
        for side in order:
            other = "b" if side == "a" else "a"
            att = fighters[side]
            dfn = fighters[other]
            if att["hp"] <= 0 or dfn["hp"] <= 0:
                break
            variance = rng.uniform(0.90, 1.10)
            mitigation = 100.0 / (100.0 + dfn["def"] * 2.2)
            raw_dmg = (att["atk"] * 1.75 + 6.0) * mitigation * variance
            eff_crit = max(0.02, att["crit_chance"] - dfn["crit_resist"])
            is_crit = rng.random() < eff_crit
            if is_crit:
                raw_dmg *= 1.50
            dmg = max(4, int(round(raw_dmg)))
            dfn["hp"] = max(0, dfn["hp"] - dmg)
            battle_log.append(
                {
                    "turn": turn,
                    "attacker": side,
                    "defender": other,
                    "damage": dmg,
                    "crit": is_crit,
                    "defender_hp": dfn["hp"],
                }
            )
            if dfn["hp"] <= 0:
                break
        if sa["hp"] <= 0 or sb["hp"] <= 0:
            break

    if sa["hp"] > sb["hp"]:
        winner = "a"
    elif sb["hp"] > sa["hp"]:
        winner = "b"
    else:
        # Tie-break by remaining HP ratio, then higher total ATK+RES
        ratio_a = sa["hp"] / sa["max_hp"]
        ratio_b = sb["hp"] / sb["max_hp"]
        if ratio_a > ratio_b:
            winner = "a"
        elif ratio_b > ratio_a:
            winner = "b"
        else:
            winner = "a" if (sa["atk"] + sa["res"]) >= (sb["atk"] + sb["res"]) else "b"

    winner_pet_id = sa["pet_id"] if winner == "a" else sb["pet_id"]
    loser_pet_id = sb["pet_id"] if winner == "a" else sa["pet_id"]

    return BattleResult(
        winner=winner,
        winner_pet_id=winner_pet_id,
        loser_pet_id=loser_pet_id,
        turns=turns_played,
        pet_a_max_hp=sa["max_hp"],
        pet_a_hp=sa["hp"],
        pet_b_max_hp=sb["max_hp"],
        pet_b_hp=sb["hp"],
        log=tuple(battle_log),
        seed=actual_seed,
    )


def compute_elo_delta(
    rating_a: int,
    rating_b: int,
    a_won: bool,
    k_factor: int = 32,
) -> tuple[int, int]:
    """Standard ELO update returning `(delta_a, delta_b)`."""
    ra = float(rating_a)
    rb = float(rating_b)
    expected_a = 1.0 / (1.0 + math.pow(10.0, (rb - ra) / 400.0))
    score_a = 1.0 if a_won else 0.0
    delta_a = int(round(k_factor * (score_a - expected_a)))
    if a_won and delta_a < 1:
        delta_a = 1
    elif not a_won and delta_a > -1:
        delta_a = -1
    return delta_a, -delta_a


# ---------------------------------------------------------------------------
# Tier QoL Perks (ZERO impact on Chat Activity XP or Pet PvP math!)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TierPerks:
    tier: str  # "free" | "basic" | "premium" | "ultra"
    max_pets: int
    explore_time_reduction_pct: int
    max_concurrent_explorations: int
    quest_shard_bonus_pct: int
    daily_gift_sender_bonus_shards: int
    untrain_cost_per_point: int
    max_server_shop_items: int | None
    max_role_incomes: int | None
    max_level_roles: int | None
    max_badges: int
    allow_accent_and_dark_card: bool
    allow_custom_bg_and_pet_variant: bool
    allow_galactic_zones: bool
    allow_guild_custom_lore_and_xp_boost: bool
    max_active_eggs: int = 1


_TIER_RANK: dict[str, int] = {
    "free": 0,
    "basic": 1,
    "premium": 2,
    "ultra": 3,
}

_TIER_PERKS_MAP: dict[str, TierPerks] = {
    "free": TierPerks(
        tier="free",
        max_pets=6,
        explore_time_reduction_pct=0,
        max_concurrent_explorations=1,
        quest_shard_bonus_pct=0,
        daily_gift_sender_bonus_shards=0,
        untrain_cost_per_point=150,
        max_server_shop_items=10,
        max_role_incomes=3,
        max_level_roles=5,
        max_badges=1,
        allow_accent_and_dark_card=False,
        allow_custom_bg_and_pet_variant=False,
        allow_galactic_zones=False,
        allow_guild_custom_lore_and_xp_boost=False,
        max_active_eggs=1,
    ),
    "basic": TierPerks(
        tier="basic",
        max_pets=15,
        explore_time_reduction_pct=15,
        max_concurrent_explorations=1,
        quest_shard_bonus_pct=25,
        daily_gift_sender_bonus_shards=2,
        untrain_cost_per_point=75,
        max_server_shop_items=40,
        max_role_incomes=15,
        max_level_roles=15,
        max_badges=2,
        allow_accent_and_dark_card=True,
        allow_custom_bg_and_pet_variant=False,
        allow_galactic_zones=False,
        allow_guild_custom_lore_and_xp_boost=False,
        max_active_eggs=2,
    ),
    "premium": TierPerks(
        tier="premium",
        max_pets=30,
        explore_time_reduction_pct=25,
        max_concurrent_explorations=1,
        quest_shard_bonus_pct=50,
        daily_gift_sender_bonus_shards=5,
        untrain_cost_per_point=0,
        max_server_shop_items=None,
        max_role_incomes=None,
        max_level_roles=None,
        max_badges=4,
        allow_accent_and_dark_card=True,
        allow_custom_bg_and_pet_variant=True,
        allow_galactic_zones=True,
        allow_guild_custom_lore_and_xp_boost=True,
        max_active_eggs=3,
    ),
    "ultra": TierPerks(
        tier="ultra",
        max_pets=60,
        explore_time_reduction_pct=35,
        max_concurrent_explorations=2,
        quest_shard_bonus_pct=100,
        daily_gift_sender_bonus_shards=10,
        untrain_cost_per_point=0,
        max_server_shop_items=None,
        max_role_incomes=None,
        max_level_roles=None,
        max_badges=4,
        allow_accent_and_dark_card=True,
        allow_custom_bg_and_pet_variant=True,
        allow_galactic_zones=True,
        allow_guild_custom_lore_and_xp_boost=True,
        max_active_eggs=4,
    ),
}


def normalize_rpg_tier(tier: str | None) -> str:
    raw = str(tier or "").strip().strip("[]").strip().lower()
    if raw in ("freemium", "free", "none", "default", ""):
        return "free"
    if raw in ("pro", "server_pro", "guild_pro"):
        return "basic"
    if raw in ("max", "server_max", "guild_max"):
        return "premium"
    if raw in _TIER_PERKS_MAP:
        return raw
    return "free"


def tier_meets_minimum(tier: str | None, min_tier: str | None) -> bool:
    """Returns `True` when normalized `tier` is >= `min_tier` (`None` -> always `True`)."""
    if min_tier is None or not str(min_tier).strip():
        return True
    return _TIER_RANK[normalize_rpg_tier(tier)] >= _TIER_RANK[normalize_rpg_tier(min_tier)]


def get_tier_perks(tier: str | None) -> TierPerks:
    """Returns non-P2W QoL perks for `free`/`freemium`/`basic`(`pro`)/`premium`(`max`)/`ultra`."""
    return _TIER_PERKS_MAP[normalize_rpg_tier(tier)]


# ---------------------------------------------------------------------------
# Safe Dice Notation Parser (DoS-bounded)
# ---------------------------------------------------------------------------

MAX_DICE_COUNT = 100
MAX_DICE_SIDES = 10_000
MAX_DICE_EXPR_LEN = 64
MAX_DICE_MODIFIER = 1_000_000

_DICE_TOKEN_RE = re.compile(r"([+-]?)(?:(\d*)[dD](\d+|%)|(\d+))")


@dataclass(frozen=True)
class DiceResult:
    expression: str
    rolls: tuple[int, ...]
    modifier: int
    total: int
    breakdown: str


def roll_dice_notation(expr: str, rng: random.Random | None = None) -> DiceResult:
    """Parses and rolls standard RPG dice notation (`4d6+6`, `d20`, `2d10-1`, `perc`, `d100`).

    Strictly bounded to max 100 total dice and max 10,000 sides per die to prevent CPU DoS.
    """
    raw = str(expr or "").strip()
    if not raw or len(raw) > MAX_DICE_EXPR_LEN:
        raise ValueError("Expresión de dados inválida o demasiado larga (máx. 64 caracteres).")

    compact = re.sub(r"\s+", "", raw).lower()
    if compact in ("perc", "percentile", "d%"):
        compact = "1d100"

    pos = 0
    total_dice = 0
    modifier = 0
    all_rolls: list[int] = []
    parts: list[str] = []
    r = rng or random.Random()
    has_dice = False

    for match in _DICE_TOKEN_RE.finditer(compact):
        if match.start() != pos:
            raise ValueError(f"Notación de dados inválida cerca de: {compact[pos:]!r}")
        pos = match.end()
        sign_str, count_str, sides_str, const_str = match.groups()
        if match.start() > 0 and not sign_str:
            raise ValueError(f"Falta operador '+' o '-' en: {raw!r}")
        sign = -1 if sign_str == "-" else 1

        if sides_str is not None:
            has_dice = True
            count = 1 if count_str == "" else int(count_str)
            sides = 100 if sides_str == "%" else int(sides_str)
            if count < 1 or count > MAX_DICE_COUNT:
                raise ValueError(f"Cantidad de dados fuera de rango (1..{MAX_DICE_COUNT}).")
            if sides < 2 or sides > MAX_DICE_SIDES:
                raise ValueError(f"Caras del dado fuera de rango (2..{MAX_DICE_SIDES}).")
            total_dice += count
            if total_dice > MAX_DICE_COUNT:
                raise ValueError(f"Máximo {MAX_DICE_COUNT} dados en total por tirada.")
            rolls = [r.randint(1, sides) for _ in range(count)]
            signed_rolls = [sign * v for v in rolls]
            all_rolls.extend(signed_rolls)
            prefix = "-" if sign < 0 else ("+" if parts else "")
            parts.append(f"{prefix}[{', '.join(str(v) for v in rolls)}]")
        elif const_str is not None:
            val = int(const_str)
            if val > MAX_DICE_MODIFIER:
                raise ValueError(f"Modificador demasiado grande (máx. {MAX_DICE_MODIFIER}).")
            modifier += sign * val
            prefix = "-" if sign < 0 else ("+" if parts else "")
            parts.append(f"{prefix}{val}")

    if pos != len(compact) or not has_dice:
        raise ValueError(f"Expresión de dados no reconocida: {raw!r}")

    total = sum(all_rolls) + modifier
    return DiceResult(
        expression=compact,
        rolls=tuple(all_rolls),
        modifier=modifier,
        total=total,
        breakdown=" ".join(parts),
    )
