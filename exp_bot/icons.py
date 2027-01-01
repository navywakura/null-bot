"""Reuse existing application emoji. No upload or third-party credential lookup."""

import tomllib

import discord

from .config import ROOT

FAMILIES = (
    "glm",
    "deepseek",
    "nvidia",
    "openai",
    "claude",
    "qwen",
    "tor",
    "flux",
    "particle",
    "flint",
    "google",
    "meta",
    "openrouter",
    "groq",
    "refuseless",
    "xai",
    "mistral",
    "cohere",
    "perplexity",
    "moonshot",
    "minimax",
    "microsoft",
    "amazon",
    "bytedance",
    "alibaba",
    "gemini",
    "mimo",
)
PROVIDER_ICON_KEYS = {
    "or": "openrouter",
    "openrouter": "openrouter",
    "openai": "openai",
    "google": "google",
    "groq": "groq",
    "nv": "nvidia",
    "nvidia": "nvidia",
    "abl": "refuseless",
    "refuseless": "refuseless",
    "exp": "openai",
}
ATTRIBUTION = "Iconos: [Icons8](https://icons8.com/) · LobeHub AI Icons · Qwen, Z.ai, Particle y Flint aportados por el dueño."
HELP_EMOJIS = {
    "help_ia": ("help_ia", 1582443054256881944),
    "help_ai_tools": ("help_ai_tools", 1582443057750745140),
    "help_models": ("help_models", 1584963871611945092),
    "help_media": ("help_media", 1582443061554843708),
    "help_community": ("help_community", 1582443067552563480),
    "help_economy": ("help_economy", 1587574623820841104),
    "help_rpg": ("help_rpg", 1587574626861580600),
    "help_info": ("help_info", 1582443071172517938),
    "help_mod": ("help_mod", 1582443074678689923),
    "help_security": ("help_security", 1582443078256693369),
    "help_system": ("help_system", 1582443081733767228),
}


def family(model_id, *, provider=None):
    low = str(model_id or "").strip().lower()
    tail = low.rsplit("/", 1)[-1]
    for text, key in [
        ("particle", "particle"),
        ("flint", "flint"),
        ("grok", "xai"),
        ("x-ai/", "xai"),
        ("xai/", "xai"),
        ("mistral", "mistral"),
        ("mixtral", "mistral"),
        ("codestral", "mistral"),
        ("pixtral", "mistral"),
        ("ministral", "mistral"),
        ("devstral", "mistral"),
        ("magistral", "mistral"),
        ("cohere", "cohere"),
        ("command-", "cohere"),
        ("perplexity", "perplexity"),
        ("sonar", "perplexity"),
        ("kimi", "moonshot"),
        ("moonshot", "moonshot"),
        ("minimax", "minimax"),
        ("microsoft", "microsoft"),
        ("phi-", "microsoft"),
        ("phi3", "microsoft"),
        ("phi4", "microsoft"),
        ("amazon", "amazon"),
        ("nova-", "amazon"),
        ("seedance", "bytedance"),
        ("bytedance", "bytedance"),
        ("doubao", "bytedance"),
        ("happywan", "alibaba"),
        ("wan2", "alibaba"),
        ("wan-", "alibaba"),
        ("alibaba", "alibaba"),
        ("muse", "meta"),
        ("llama", "meta"),
        ("meta", "meta"),
        ("gemini", "google"),
        ("gemma", "google"),
        ("google", "google"),
        ("deepseek", "deepseek"),
        ("nemotron", "nvidia"),
        ("nvidia", "nvidia"),
        ("gpt", "openai"),
        ("chatgpt", "openai"),
        ("openai", "openai"),
        ("claude", "claude"),
        ("anthropic", "claude"),
        ("qwen", "qwen"),
        ("qwq", "qwen"),
        ("qvq", "qwen"),
        ("mimo", "mimo"),
        ("flux", "flux"),
        ("glm", "glm"),
        ("z-ai", "glm"),
        ("zhipu", "glm"),
    ]:
        if text in low:
            return key
    if tail in ("o1", "o3", "o4") or tail.startswith(("o1-", "o3-", "o4-")):
        return "openai"
    if provider:
        prov_key = PROVIDER_ICON_KEYS.get(str(provider).strip().lower())
        if prov_key:
            return prov_key
    return "glm"


def provider_emoji(provider, icons):
    if not icons:
        return None
    key = PROVIDER_ICON_KEYS.get(str(provider or "").strip().lower())
    return icons.get(key) if key else None


def configured_icons():
    payload = tomllib.loads((ROOT / "emojis.toml").read_text())
    icons = {
        key: discord.PartialEmoji(name=data["name"], id=int(data["id"]), animated=data.get("animated", False))
        for key, data in payload.items()
    }
    for key, (name, emoji_id) in HELP_EMOJIS.items():
        icons.setdefault(key, discord.PartialEmoji(name=name, id=emoji_id, animated=False))
    return icons


async def load_icons(client):
    icons = configured_icons()
    try:
        fetched = await client.fetch_application_emojis()
    except discord.HTTPException:
        return icons
    by_id = {e.id: e for e in fetched}
    by_name = {e.name: e for e in fetched}
    return {key: by_id.get(e.id) or by_name.get(e.name, e) for key, e in icons.items()}


def model_emoji(model, icons):
    if not icons or model is None:
        return None
    mid = getattr(model, "id", model)
    prov = getattr(model, "provider", None)
    return icons.get(family(mid, provider=prov))


def icon_url(model, icons):
    e = model_emoji(model, icons) if model else None
    return str(e.url) if e else None
