"""Ejecutor universal de comandos con prefijo (`.<comando>`) sobre `client.tree`.

Permite ejecutar todos los comandos slash y sus subcomandos usando el prefijo normal del servidor,
manteniendo 100% de compatibilidad con los alias clásicos (`.caption`, `.meme`, `.bassboost`,
`.avatar`, `.userinfo`, `.editsnipe`, `.ban`, `.massrole`, `.summarize`, `.olvida`, `.uncensored`, etc.),
resolviendo menciones/IDs, adjuntos (del mensaje actual o del mensaje respondido), opciones
`Literal`/`Choice`, y abriendo modals de Discord mediante un botón interactivo automático.
"""

from __future__ import annotations

import inspect
import logging
import re
import shlex
import types
import unicodedata
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

import discord
from discord import app_commands

from . import i18n, i18n_runtime
from . import perms as perm_utils
from .present import ACCENT, baking_embed, card

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()

# ÚNICAMENTE los comandos de generación de vídeo, imagen y GIF muestran el embed de "Horneando...".
_BAKING_PREFIX_COMMANDS = frozenset(
    {
        "imagen",
        "edit",
        "video",
        "faceswap",
        "animate",
    }
)

# Comandos lentos que NO son generación visual: usan su verbo de estado en texto plano (sin GIF).
_STATUS_VERB_PREFIX_COMMANDS: dict[str, str] = {
    "download": "Descargando...",
    "transcribe": "Transcribiendo...",
    "translate": "Traduciendo...",
    "summarize": "Resumiendo...",
    "resumir": "Resumiendo...",
    "resumir canal": "Resumiendo...",
    "resumir video": "Resumiendo...",
    "tts": "Generando audio...",
    "screenshot": "Capturando...",
    "screenshot web": "Capturando...",
    "screenshot post": "Capturando...",
    "screenshot onion": "Capturando...",
    "mod analizar": "Analizando...",
    "seguridad auditar": "Auditando...",
    "seguridad buscar": "Buscando...",
}

# Tabla de enrutamiento retrocompatible para comandos con prefijo consolidados en grupos slash.
# Cada clave (normalizada sin tildes) mapea a `(ruta_slash, preset_kwargs_opcionales)`.
PREFIX_COMMAND_ALIASES: dict[str, tuple[tuple[str, ...], dict[str, Any]]] = {
    # FX (14) -> /fx <subcmd>
    "caption": (("fx", "caption"), {}),
    "meme": (("fx", "meme"), {}),
    "magik": (("fx", "magik"), {}),
    "gmagik": (("fx", "gmagik"), {}),
    "deepfry": (("fx", "deepfry"), {}),
    "spin": (("fx", "spin"), {}),
    "explosion": (("fx", "explosion"), {}),
    "implosion": (("fx", "implosion"), {}),
    "compress": (("fx", "compress"), {}),
    "convert": (("fx", "convert"), {}),
    "resize": (("fx", "resize"), {}),
    "enlarge": (("fx", "enlarge"), {}),
    "reverse": (("fx", "reverse"), {}),
    "speed": (("fx", "speed"), {}),
    # Audio (3) -> /audio <subcmd>
    "bassboost": (("audio", "bassboost"), {}),
    "nightcore": (("audio", "nightcore"), {}),
    "slowed": (("audio", "slowed"), {}),
    # Info (9 + alias multi-idioma de privacidad) -> /info <subcmd>
    "userinfo": (("info", "usuario"), {}),
    "serverinfo": (("info", "servidor"), {}),
    "roleinfo": (("info", "rol"), {}),
    "channelinfo": (("info", "canal"), {}),
    "avatar": (("info", "avatar"), {}),
    "banner": (("info", "banner"), {}),
    "avatars": (("info", "avatars"), {}),
    "names": (("info", "names"), {}),
    "privacidad": (("info", "privacidad"), {}),
    "privacy": (("info", "privacidad"), {}),
    "privacidade": (("info", "privacidad"), {}),
    "datenschutz": (("info", "privacidad"), {}),
    "confidentialite": (("info", "privacidad"), {}),
    # Snipe -> /snipe tipo:editado
    "editsnipe": (("snipe",), {"tipo": "editado"}),
    # Mod shortcuts -> /mod <subcmd>
    "ban": (("mod", "ban"), {}),
    "kick": (("mod", "kick"), {}),
    "aislar": (("mod", "aislar"), {}),
    # IA y configuración
    "summarize": (("resumir", "video"), {}),
    "sumarize": (("resumir", "video"), {}),
    "olvida": (("memoria",), {"accion": "olvidar_todo"}),
    "olvidar": (("memoria",), {"accion": "olvidar_todo"}),
    "forget": (("memoria",), {"accion": "olvidar_todo"}),
    "oublie": (("memoria",), {"accion": "olvidar_todo"}),
    "oublier": (("memoria",), {"accion": "olvidar_todo"}),
    "esquecer": (("memoria",), {"accion": "olvidar_todo"}),
    "vergessen": (("memoria",), {"accion": "olvidar_todo"}),
    "忘记": (("memoria",), {"accion": "olvidar_todo"}),
    "忘れる": (("memoria",), {"accion": "olvidar_todo"}),
    "uncensored": (("setup", "uncensored"), {}),
    # RPG & Hybrid Economy shortcuts -> /eco, /play, /pet, /shop, /xp
    "bal": (("eco", "balance"), {}),
    "balance": (("eco", "balance"), {}),
    "daily": (("eco", "daily"), {}),
    "work": (("eco", "work"), {}),
    "adv": (("eco", "adventure"), {}),
    "adventure": (("eco", "adventure"), {}),
    "crime": (("eco", "crime"), {}),
    "rob": (("eco", "rob"), {}),
    "dep": (("eco", "deposit"), {}),
    "deposit": (("eco", "deposit"), {}),
    "with": (("eco", "withdraw"), {}),
    "withdraw": (("eco", "withdraw"), {}),
    "income": (("eco", "income"), {}),
    "quest": (("eco", "quest"), {}),
    "quests": (("eco", "quest"), {}),
    "fish": (("play", "fish"), {}),
    "mine": (("play", "mine"), {}),
    "dice": (("play", "dice"), {}),
    "slots": (("play", "slots"), {}),
    "bj": (("play", "blackjack"), {}),
    "blackjack": (("play", "blackjack"), {}),
    "roulette": (("play", "roulette"), {}),
    "rl": (("play", "roulette"), {}),
    "userbattle": (("play", "userbattle"), {}),
    "ub": (("play", "userbattle"), {}),
    "petdex": (("pet", "dex"), {}),
    "explore": (("pet", "explore"), {}),
    "battle": (("pet", "battle"), {}),
    "fight": (("pet", "battle"), {}),
    "inv": (("shop", "inv"), {}),
    "inventory": (("shop", "inv"), {}),
    "rank": (("xp", "perfil"), {}),
}

_EXPLORE_ZONE_ALIASES: dict[str, str] = {
    "bosque": "meadow_glade",
    "pradera": "meadow_glade",
    "meadow": "meadow_glade",
    "arrecife": "coral_reef",
    "coral": "coral_reef",
    "cumbres": "frost_peaks",
    "hielo": "frost_peaks",
    "nieve": "frost_peaks",
    "frost": "frost_peaks",
    "caldera": "ember_caldera",
    "volcan": "ember_caldera",
    "ascuas": "ember_caldera",
    "ember": "ember_caldera",
    "ruinas": "chrono_ruins",
    "tiempo": "chrono_ruins",
    "chrono": "chrono_ruins",
    "grieta": "singularity_rift",
    "singularidad": "singularity_rift",
    "singularity": "singularity_rift",
    "nebulosa": "nebula_drift",
    "nebula": "nebula_drift",
    "ciudadela": "astral_citadel",
    "astral": "astral_citadel",
    "citadel": "astral_citadel",
    "horizonte": "event_horizon",
    "sucesos": "event_horizon",
    "horizon": "event_horizon",
}

_FISH_ZONE_ALIASES: dict[str, str] = {
    "muelle": "coastal_pier",
    "costa": "coastal_pier",
    "pier": "coastal_pier",
    "coral": "coral_atoll",
    "atolon": "coral_atoll",
    "atoll": "coral_atoll",
    "abismo": "abyssal_trench",
    "abisal": "abyssal_trench",
    "fosa": "abyssal_trench",
    "abyss": "abyssal_trench",
    "estelar": "stellar_sea",
    "mar": "stellar_sea",
    "stellar": "stellar_sea",
}

_MINE_ZONE_ALIASES: dict[str, str] = {
    "cantera": "surface_quarry",
    "superficie": "surface_quarry",
    "quarry": "surface_quarry",
    "cristal": "crystal_cavern",
    "caverna": "crystal_cavern",
    "crystal": "crystal_cavern",
    "magma": "magma_core",
    "nucleo": "magma_core",
    "core": "magma_core",
    "asteroides": "asteroid_belt",
    "asteroide": "asteroid_belt",
    "cinturon": "asteroid_belt",
    "asteroid": "asteroid_belt",
}

_VIDEO_AUDIO_EXTS = (
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",
    ".mp3",
    ".ogg",
    ".oga",
    ".opus",
    ".wav",
    ".m4a",
    ".flac",
    ".aac",
)
_ANY_HTTP_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_VIDEO_PLATFORM_URL_RE = re.compile(
    r"https?://(?:[\w-]+\.)?(?:"
    r"youtube\.com|youtu\.be|tiktok\.com|instagram\.com|x\.com|twitter\.com|"
    r"reddit\.com|redd\.it|v\.redd\.it|twitch\.tv|clips\.twitch\.tv|vimeo\.com|"
    r"streamable\.com|facebook\.com|fb\.watch"
    r")/\S+",
    re.IGNORECASE,
)
_SETUP_LANG_ALIASES: dict[str, str] = {
    "es": "es", "esp": "es", "espanol": "es", "spanish": "es",
    "fr": "fr", "fra": "fr", "francais": "fr", "french": "fr", "frances": "fr",
    "en": "en", "eng": "en", "english": "en", "ingles": "en",
    "zh": "zh", "cn": "zh", "zh-cn": "zh", "zh_cn": "zh", "chino": "zh", "chinese": "zh", "中文": "zh", "汉语": "zh", "mandarin": "zh",
    "ja": "ja", "jp": "ja", "jpn": "ja", "japones": "ja", "japanese": "ja", "日本語": "ja",
    "pt": "pt", "por": "pt", "pt-br": "pt", "pt_br": "pt", "portugues": "pt", "portuguese": "pt",
    "de": "de", "deu": "de", "ger": "de", "aleman": "de", "german": "de", "deutsch": "de",
}

_USER_MENTION_RE = re.compile(r"^<@!?(\d+)>$")
_ROLE_MENTION_RE = re.compile(r"^<@&(\d+)>$")
_CHANNEL_MENTION_RE = re.compile(r"^<#(\d+)>$")
_CUSTOM_EMOJI_RE = re.compile(r"^<a?:[A-Za-z0-9_~-]{1,64}:\d{15,22}>$")
_URL_SCHEME_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_SNOWFLAKE_15_20_RE = re.compile(r"^\d{15,20}$")
_SNOWFLAKE_17_20_RE = re.compile(r"^\d{17,20}$")

_SPECIAL_OPTIONAL_STR_PARAMS = frozenset({"url", "video_url", "usuario_id", "emoji"})

_OPTION_TYPE_MAP = {
    discord.AppCommandOptionType.integer: int,
    discord.AppCommandOptionType.number: float,
    discord.AppCommandOptionType.string: str,
    discord.AppCommandOptionType.boolean: bool,
}


def _norm(text: str) -> str:
    raw = unicodedata.normalize("NFKD", str(text or "").strip().lower())
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")


def _is_optional_or_union(ann) -> bool:
    origin = get_origin(ann)
    return origin is Union or origin is types.UnionType


def _unwrap_annotation(ann):
    """Extrae el tipo base quitando `None` en `T | None` y `app_commands.Range[T, ...]`."""
    if ann is inspect.Parameter.empty or ann is None:
        return str
    origin = get_origin(ann)
    if origin is Union or origin is types.UnionType:
        args = [a for a in get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return _unwrap_annotation(args[0])
        return tuple(_unwrap_annotation(a) for a in args)
    # app_commands.Range[int, min, max] -> Annotated[int, Range(...)]
    if str(origin) in ("typing.Annotated", "<class 'typing.Annotated'>"):
        args = get_args(ann)
        if args:
            return _unwrap_annotation(args[0])
    # app_commands.Transform[T, ...]
    if hasattr(ann, "__metadata__") and get_args(ann):
        return _unwrap_annotation(get_args(ann)[0])
    # discord.py 2.x RangeTransformer / Transformer con `.type: AppCommandOptionType`
    opt_type = getattr(ann, "type", None)
    if isinstance(opt_type, discord.AppCommandOptionType) and opt_type in _OPTION_TYPE_MAP:
        return _OPTION_TYPE_MAP[opt_type]
    return ann


def _extract_range_bounds(ann, meta=None) -> tuple[int | float | None, int | float | None]:
    """Extrae `(min_value, max_value)` de `app_commands.Range` o metadatos del parámetro."""
    lo = None
    hi = None
    if ann is not inspect.Parameter.empty and ann is not None:
        origin = get_origin(ann)
        if origin is Union or origin is types.UnionType:
            args = [a for a in get_args(ann) if a is not type(None)]
            if len(args) == 1:
                lo, hi = _extract_range_bounds(args[0])
        elif str(origin) in ("typing.Annotated", "<class 'typing.Annotated'>") or hasattr(ann, "__metadata__"):
            for item in getattr(ann, "__metadata__", ()) or ():
                m_lo, m_hi = _extract_range_bounds(item)
                if m_lo is not None or m_hi is not None:
                    lo, hi = m_lo, m_hi
                    break
            if lo is None and hi is None:
                args = get_args(ann)
                if args:
                    lo, hi = _extract_range_bounds(args[0])
        else:
            for attr in ("min_value", "_min", "min"):
                val = getattr(ann, attr, None)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    lo = val
                    break
            for attr in ("max_value", "_max", "max"):
                val = getattr(ann, attr, None)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    hi = val
                    break
    if meta is not None:
        if lo is None:
            val = getattr(meta, "min_value", None)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                lo = val
        if hi is None:
            val = getattr(meta, "max_value", None)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                hi = val
    return lo, hi


def _validate_range(
    pname: str,
    val: int | float | str,
    min_val: int | float | None,
    max_val: int | float | None,
    *,
    is_str: bool = False,
) -> str | None:
    if min_val is None and max_val is None:
        return None
    if is_str:
        length = len(str(val))
        if min_val is not None and max_val is not None and not (int(min_val) <= length <= int(max_val)):
            return f"`{pname}` debe tener entre `{int(min_val)}` y `{int(max_val)}` caracteres."
        if min_val is not None and length < int(min_val):
            return f"`{pname}` debe tener al menos `{int(min_val)}` caracteres."
        if max_val is not None and length > int(max_val):
            return f"`{pname}` no puede superar `{int(max_val)}` caracteres."
        return None
    if min_val is not None and max_val is not None and not (min_val <= val <= max_val):
        return f"`{pname}` debe estar entre `{min_val}` y `{max_val}`."
    if min_val is not None and val < min_val:
        return f"`{pname}` debe ser como mínimo `{min_val}`."
    if max_val is not None and val > max_val:
        return f"`{pname}` debe ser como máximo `{max_val}`."
    return None


def _matches_special_optional_str(pname: str, token: str) -> bool:
    tok = str(token or "").strip()
    if not tok:
        return False
    if pname in ("url", "video_url"):
        return bool(
            _URL_SCHEME_RE.match(tok)
            or _USER_MENTION_RE.match(tok)
            or _CUSTOM_EMOJI_RE.match(tok)
            or _SNOWFLAKE_17_20_RE.match(tok)
        )
    if pname == "usuario_id":
        return bool(_USER_MENTION_RE.match(tok) or _SNOWFLAKE_15_20_RE.match(tok))
    if pname == "emoji":
        return bool(_CUSTOM_EMOJI_RE.match(tok))
    return True


class _ModalBridgeView(discord.ui.View):
    """Botón puente para abrir un Modal de Discord desde un comando ejecutado con prefijo."""

    def __init__(self, modal: discord.ui.Modal, user_id: int, *, timeout: float = 180):
        super().__init__(timeout=timeout)
        self._modal = modal
        self._user_id = int(user_id)

    @discord.ui.button(label="Abrir configuración", style=discord.ButtonStyle.primary)
    async def open_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if getattr(getattr(interaction, "user", None), "id", None) != self._user_id:
            await interaction.response.send_message(
                "Solo quien ejecutó el comando puede abrir este formulario.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.send_modal(self._modal)


class _PrefixFollowup:
    def __init__(self, adapter: PrefixInteraction):
        self._adapter = adapter

    async def send(
        self,
        content=None,
        *,
        embed=None,
        embeds=None,
        file=None,
        files=None,
        view=None,
        ephemeral=False,
        allowed_mentions=None,
        **kwargs,
    ):
        del ephemeral, kwargs
        is_v2 = isinstance(view, discord.ui.LayoutView)
        kw: dict[str, Any] = {
            "allowed_mentions": allowed_mentions or NO_MENTIONS,
            "mention_author": False,
        }
        if not is_v2:
            if embeds is not None:
                kw["embeds"] = list(embeds)
            elif embed is not None:
                kw["embed"] = embed
        if files is not None:
            kw["files"] = list(files)
        elif file is not None:
            kw["file"] = file
        if view is not None:
            kw["view"] = view

        if self._adapter._is_placeholder and self._adapter._reply is not None:
            if not is_v2 and file is None and files is None:
                edit_kw: dict[str, Any] = {
                    "content": content or None,
                    "allowed_mentions": allowed_mentions or NO_MENTIONS,
                }
                if embeds is not None:
                    edit_kw["embeds"] = list(embeds)
                elif embed is not None:
                    edit_kw["embed"] = embed
                else:
                    edit_kw["embed"] = None
                if view is not None:
                    edit_kw["view"] = view
                try:
                    await self._adapter._reply.edit(**edit_kw)
                    self._adapter._is_placeholder = False
                    return self._adapter._reply
                except (TypeError, AttributeError, discord.HTTPException):
                    pass
            await self._adapter._delete_reply_safely()
            self._adapter._is_placeholder = False

        if is_v2:
            sent = await self._adapter._reply_or_send(None, is_v2=True, **kw)
        else:
            sent = await self._adapter._reply_or_send(content or None, **kw)
        if self._adapter._reply is None:
            self._adapter._reply = sent
        return sent

    async def edit_message(self, message_id: int, **kwargs):
        del message_id
        return await self._adapter.edit_original_response(**kwargs)


class _PrefixResponse:
    def __init__(self, adapter: PrefixInteraction):
        self._adapter = adapter
        self._done = False

    def is_done(self) -> bool:
        return self._done

    async def defer(self, *, thinking: bool = True, ephemeral: bool = False):
        del thinking, ephemeral
        if self._done:
            return
        self._done = True
        cmd = str(getattr(self._adapter, "_command_name", "") or "").strip().lower()
        root = cmd.split(" ", 1)[0] if cmd else ""
        if cmd in _BAKING_PREFIX_COMMANDS or root in _BAKING_PREFIX_COMMANDS:
            self._adapter._reply = await self._adapter._reply_or_send(
                None,
                embed=baking_embed(),
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            self._adapter._is_placeholder = True
            return
        verb = _STATUS_VERB_PREFIX_COMMANDS.get(cmd) or _STATUS_VERB_PREFIX_COMMANDS.get(root)
        if verb:
            lang = "es"
            store = getattr(getattr(self._adapter.client, "service", None), "store", None)
            guild_lang_fn = getattr(store, "guild_language", None)
            if callable(guild_lang_fn):
                try:
                    raw_lang = guild_lang_fn(self._adapter.guild_id)
                    if isinstance(raw_lang, str):
                        lang = i18n_runtime.normalize_lang(raw_lang)
                except Exception:
                    lang = "es"
            shown = i18n_runtime.translate_ui_text(lang, verb) if lang != "es" else verb
            self._adapter._reply = await self._adapter._reply_or_send(
                shown,
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            self._adapter._is_placeholder = True
            return
        # Comandos instantáneos (avatar, banner, userinfo, perfil, etc.): sin mensaje placeholder.
        self._adapter._is_placeholder = False

    async def send_message(
        self,
        content=None,
        *,
        embed=None,
        embeds=None,
        file=None,
        files=None,
        view=None,
        ephemeral=False,
        allowed_mentions=None,
        **kwargs,
    ):
        del ephemeral, kwargs
        self._done = True
        is_v2 = isinstance(view, discord.ui.LayoutView)
        kw: dict[str, Any] = {
            "allowed_mentions": allowed_mentions or NO_MENTIONS,
            "mention_author": False,
        }
        if not is_v2:
            if embeds is not None:
                kw["embeds"] = list(embeds)
            elif embed is not None:
                kw["embed"] = embed
        if files is not None:
            kw["files"] = list(files)
        elif file is not None:
            kw["file"] = file
        if view is not None:
            kw["view"] = view
        if is_v2:
            self._adapter._reply = await self._adapter._reply_or_send(None, is_v2=True, **kw)
        else:
            self._adapter._reply = await self._adapter._reply_or_send(content or None, **kw)
        self._adapter._is_placeholder = False
        return self._adapter._reply

    async def edit_message(self, **kwargs):
        self._done = True
        return await self._adapter.edit_original_response(**kwargs)

    async def send_modal(self, modal: discord.ui.Modal):
        self._done = True
        title = str(getattr(modal, "title", None) or "Configuración")[:256]
        embed = card(
            title,
            "Pulsa el botón para abrir el formulario interactivo.",
            color=ACCENT,
        )
        view = _ModalBridgeView(modal, self._adapter.user.id)
        self._adapter._reply = await self._adapter._reply_or_send(
            None,
            embed=embed,
            view=view,
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        self._adapter._is_placeholder = False
        return self._adapter._reply


class PrefixInteraction:
    """Adaptador completo de `discord.Interaction` para ejecutar cualquier comando slash con prefijo."""

    _is_prefix = True

    def __init__(self, message, client, *, reply_message=None, command_name: str = ""):
        self._message = message
        self._reply_message = reply_message
        self._command_name = str(command_name or "").strip().lower()
        self._reply = None
        self._is_placeholder = False
        self.client = client
        self.user = message.author
        self.guild = message.guild
        self.guild_id = getattr(message.guild, "id", None)
        self.channel = message.channel
        self.channel_id = getattr(message.channel, "id", None)
        self.locale = discord.Locale.spain_spanish
        self.extras: dict[str, Any] = {}
        self.response = _PrefixResponse(self)
        self.followup = _PrefixFollowup(self)

    @staticmethod
    def _rewind_files(kw: dict[str, Any]) -> None:
        items = []
        if "file" in kw and kw["file"] is not None:
            items.append(kw["file"])
        if "files" in kw and kw["files"]:
            items.extend(kw["files"])
        for f in items:
            fp = getattr(f, "fp", None)
            seek = getattr(fp, "seek", None)
            if callable(seek):
                try:
                    seek(0)
                except Exception:
                    pass

    async def _reply_or_send(self, content=None, *, is_v2: bool = False, **kw):
        try:
            if is_v2:
                return await self._message.reply(**kw)
            if content is None and "embed" in kw and "view" in kw and len(kw) <= 4:
                return await self._message.reply(**kw)
            return await self._message.reply(content, **kw)
        except discord.HTTPException:
            ch_send = getattr(getattr(self._message, "channel", None), "send", None)
            if not callable(ch_send):
                raise
            fallback_kw = {k: v for k, v in kw.items() if k != "mention_author"}
            self._rewind_files(fallback_kw)
            if is_v2:
                return await ch_send(**fallback_kw)
            return await ch_send(content, **fallback_kw)

    async def _delete_reply_safely(self) -> None:
        reply = self._reply
        self._reply = None
        if reply is None:
            return
        delete_fn = getattr(reply, "delete", None)
        if callable(delete_fn):
            try:
                await delete_fn()
            except Exception:
                pass

    async def delete_original_response(self) -> None:
        await self._delete_reply_safely()

    async def original_response(self):
        return self._reply

    async def edit_original_response(self, **kwargs):
        attachments = kwargs.pop("attachments", None)
        file_obj = kwargs.pop("file", None)
        files_obj = kwargs.pop("files", None)
        if attachments is not None and files_obj is None and file_obj is None:
            att_list = list(attachments)
            if att_list:
                files_obj = att_list

        clean_kw: dict[str, Any] = {}
        is_v2 = isinstance(kwargs.get("view"), discord.ui.LayoutView)
        allowed_keys = ("view", "allowed_mentions") if is_v2 else ("content", "embed", "embeds", "view", "allowed_mentions")
        for k in allowed_keys:
            if k in kwargs:
                clean_kw[k] = kwargs[k]
        if "allowed_mentions" not in clean_kw:
            clean_kw["allowed_mentions"] = NO_MENTIONS

        was_placeholder = self._is_placeholder
        if was_placeholder and not is_v2:
            if "content" not in clean_kw:
                clean_kw["content"] = None
            if "embed" not in clean_kw and "embeds" not in clean_kw:
                clean_kw["embed"] = None

        if self._reply is not None:
            # Discord rechaza editar un mensaje estándar (embed) a Components V2 (`IS_COMPONENTS_V2`).
            if is_v2 and was_placeholder:
                await self._delete_reply_safely()
                send_kw = {k: v for k, v in clean_kw.items() if v is not None}
                send_kw["mention_author"] = False
                if files_obj is not None:
                    if len(files_obj) == 1:
                        send_kw["file"] = files_obj[0]
                    elif files_obj:
                        send_kw["files"] = files_obj
                elif file_obj is not None:
                    send_kw["file"] = file_obj
                self._reply = await self._reply_or_send(None, is_v2=is_v2, **send_kw)
                self._is_placeholder = False
                return self._reply

            if files_obj is not None:
                try:
                    await self._reply.edit(attachments=files_obj, **clean_kw)
                    self._is_placeholder = False
                    return self._reply
                except (TypeError, discord.HTTPException):
                    # Fallback limpio si el mensaje placeholder no acepta edición de adjuntos
                    await self._delete_reply_safely()
                    send_kw = {k: v for k, v in clean_kw.items() if v is not None}
                    send_kw["mention_author"] = False
                    if len(files_obj) == 1:
                        send_kw["file"] = files_obj[0]
                    else:
                        send_kw["files"] = files_obj
                    self._rewind_files(send_kw)
                    self._reply = await self._reply_or_send(send_kw.pop("content", None), is_v2=is_v2, **send_kw)
                    self._is_placeholder = False
                    return self._reply
            if file_obj is not None:
                try:
                    await self._reply.edit(attachments=[file_obj], **clean_kw)
                    self._is_placeholder = False
                    return self._reply
                except (TypeError, discord.HTTPException):
                    await self._delete_reply_safely()
                    send_kw = {k: v for k, v in clean_kw.items() if v is not None}
                    send_kw["mention_author"] = False
                    send_kw["file"] = file_obj
                    self._rewind_files(send_kw)
                    self._reply = await self._reply_or_send(send_kw.pop("content", None), is_v2=is_v2, **send_kw)
                    self._is_placeholder = False
                    return self._reply
            await self._reply.edit(**clean_kw)
            self._is_placeholder = False
            return self._reply

        send_kw = {k: v for k, v in clean_kw.items() if v is not None}
        send_kw["mention_author"] = False
        if files_obj is not None:
            if len(files_obj) == 1:
                send_kw["file"] = files_obj[0]
            elif files_obj:
                send_kw["files"] = files_obj
        elif file_obj is not None:
            send_kw["file"] = file_obj
        self._reply = await self._reply_or_send(send_kw.pop("content", None), is_v2=is_v2, **send_kw)
        self._is_placeholder = False
        return self._reply


def _tokenize(raw: str) -> list[str]:
    s = str(raw or "").strip()
    if not s:
        return []
    try:
        return shlex.split(s)
    except ValueError:
        return s.split()


def _split_first_token(raw: str) -> tuple[str, str]:
    s = str(raw or "").lstrip()
    if not s:
        return "", ""
    if s[0] in ('"', "'"):
        q = s[0]
        end = s.find(q, 1)
        if end != -1:
            return s[1:end], s[end + 1 :].lstrip()
    parts = s.split(None, 1)
    return parts[0], (parts[1].lstrip() if len(parts) > 1 else "")


def _check_default_permissions(command_or_group, message, client) -> str | None:
    """Comprueba `default_permissions` (y `guild_only`) del comando o grupo padre."""
    chain = []
    cur = command_or_group
    while cur is not None:
        chain.append(cur)
        cur = getattr(cur, "parent", None)

    is_guild_only = any(bool(getattr(c, "guild_only", False)) for c in chain)
    if is_guild_only and getattr(message, "guild", None) is None:
        return "Este comando solo se puede usar dentro de un servidor."

    if getattr(message, "guild", None) is None:
        return None

    service = getattr(client, "service", None)
    cfg = getattr(service, "config", None)
    if cfg is not None and callable(getattr(cfg, "is_admin", None)):
        if cfg.is_admin(getattr(message.author, "id", 0)):
            return None

    user_perms = getattr(message.author, "guild_permissions", None)
    store = getattr(service, "store", None)
    gid = getattr(getattr(message, "guild", None), "id", None)
    lang = "es"
    if store is not None and callable(getattr(store, "guild_language", None)):
        try:
            raw_lang = store.guild_language(gid)
            if isinstance(raw_lang, str):
                lang = i18n_runtime.normalize_lang(raw_lang)
        except Exception:
            lang = "es"

    for node in chain:
        req = getattr(node, "default_permissions", None)
        if req is None or not getattr(req, "value", 0):
            continue
        req_names = perm_utils.perms_from_permissions(req)
        if user_perms is None:
            perms_txt = perm_utils.format_perms(req_names, lang=lang)
            return (
                f"No tienes permisos suficientes en este servidor para usar este comando. Permisos requeridos: {perms_txt}."
                if perms_txt
                else "No tienes permisos suficientes en este servidor para usar este comando."
            )
        if getattr(user_perms, "administrator", False):
            continue
        if (int(getattr(user_perms, "value", 0)) & int(req.value)) != int(req.value):
            missing = [p for p in req_names if not bool(getattr(user_perms, p, False))] or req_names
            perms_txt = perm_utils.format_perms(missing, lang=lang)
            return (
                f"No tienes permisos suficientes en este servidor para usar este comando. Permisos requeridos: {perms_txt}."
                if perms_txt
                else "No tienes permisos suficientes en este servidor para usar este comando."
            )
    return None


def _command_usage(prefix: str, cmd: app_commands.Command) -> str:
    parts = []
    cur = cmd
    while cur is not None:
        parts.append(cur.name)
        cur = getattr(cur, "parent", None)
    full_name = " ".join(reversed(parts))

    sig = inspect.signature(cmd.callback)
    skip = 2 if getattr(cmd, "binding", None) is not None else 1
    arg_bits = []
    for idx, (pname, param) in enumerate(sig.parameters.items()):
        if idx < skip:
            continue
        if param.default is inspect.Parameter.empty:
            arg_bits.append(f"<{pname}>")
        else:
            arg_bits.append(f"[{pname}]")
    args_str = (" " + " ".join(arg_bits)) if arg_bits else ""
    return f"`{prefix}{full_name}{args_str}`"


def _group_help_embed(prefix: str, group: app_commands.Group) -> discord.Embed:
    parts = []
    cur = group
    while cur is not None:
        parts.append(cur.name)
        cur = getattr(cur, "parent", None)
    full_name = " ".join(reversed(parts))

    lines = []
    for sub in group.commands:
        desc = (getattr(sub, "description", "") or "").strip()
        lines.append(f"• `{prefix}{full_name} {sub.name}` — {desc}" if desc else f"• `{prefix}{full_name} {sub.name}`")
    return card(
        f"Comandos de {prefix}{full_name}",
        "\n".join(lines)[:4000] or "Sin subcomandos.",
        color=ACCENT,
        footer=f"También disponible con /{full_name}",
    )


async def _coerce_member_or_user(token: str, message, client, *, want_member: bool):
    guild = getattr(message, "guild", None)
    m = _USER_MENTION_RE.match(token)
    uid = int(m.group(1)) if m else (int(token) if token.isdigit() and len(token) >= 15 else 0)

    if uid:
        if guild is not None:
            member = guild.get_member(uid) if callable(getattr(guild, "get_member", None)) else None
            if member is not None:
                return member
            fetcher = getattr(guild, "fetch_member", None)
            if callable(fetcher):
                try:
                    return await fetcher(uid)
                except Exception:
                    pass
        if not want_member:
            u = client.get_user(uid) if callable(getattr(client, "get_user", None)) else None
            if u is not None:
                return u
            fetch_u = getattr(client, "fetch_user", None)
            if callable(fetch_u):
                try:
                    return await fetch_u(uid)
                except Exception:
                    return None
        return None

    needle = token.lstrip("@").lower()
    if guild is not None and needle:
        for member in getattr(guild, "members", None) or ():
            if (
                str(getattr(member, "name", "")).lower() == needle
                or str(getattr(member, "display_name", "")).lower() == needle
            ):
                return member
        for member in getattr(guild, "members", None) or ():
            if (
                str(getattr(member, "name", "")).lower().startswith(needle)
                or str(getattr(member, "display_name", "")).lower().startswith(needle)
            ):
                return member
    return None


def _coerce_role(token: str, message):
    guild = getattr(message, "guild", None)
    if guild is None:
        return None
    m = _ROLE_MENTION_RE.match(token)
    rid = int(m.group(1)) if m else (int(token) if token.isdigit() and len(token) >= 15 else 0)
    if rid:
        return guild.get_role(rid) if callable(getattr(guild, "get_role", None)) else None
    needle = token.lstrip("@").lower()
    for role in getattr(guild, "roles", None) or ():
        if str(getattr(role, "name", "")).lower() == needle:
            return role
    for role in getattr(guild, "roles", None) or ():
        if needle and needle in str(getattr(role, "name", "")).lower():
            return role
    return None


def _coerce_channel(token: str, message, client):
    guild = getattr(message, "guild", None)
    m = _CHANNEL_MENTION_RE.match(token)
    cid = int(m.group(1)) if m else (int(token) if token.isdigit() and len(token) >= 15 else 0)
    if cid:
        if guild is not None:
            getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
            if callable(getter):
                ch = getter(cid)
                if ch is not None:
                    return ch
        if callable(getattr(client, "get_channel", None)):
            return client.get_channel(cid)
        return None
    needle = token.lstrip("#").lower()
    if guild is not None and needle:
        for ch in getattr(guild, "channels", None) or ():
            if str(getattr(ch, "name", "")).lower() == needle:
                return ch
        for th in getattr(guild, "threads", None) or ():
            if str(getattr(th, "name", "")).lower() == needle:
                return th
    return None


def _coerce_bool(token: str) -> bool | None:
    low = _norm(token)
    if low in ("true", "si", "yes", "on", "1", "activar", "enable"):
        return True
    if low in ("false", "no", "off", "0", "desactivar", "disable"):
        return False
    return None


def _coerce_choice(
    token: str,
    choices: list[app_commands.Choice],
    literal_vals: tuple,
    *,
    allow_prefix: bool = True,
) -> tuple[bool, Any]:
    low = _norm(token)
    if not low:
        return False, None
    # Soporta sufijos de horas en opciones enteras (ej. `6h` -> `6` en `/alerta tema`)
    low_int_alias = low[:-1] if len(low) >= 2 and low.endswith("h") and low[:-1].isdigit() else None
    if literal_vals:
        for val in literal_vals:
            nval = _norm(str(val))
            if nval == low or (
                low_int_alias is not None
                and isinstance(val, int)
                and not isinstance(val, bool)
                and nval == low_int_alias
            ):
                return True, val
        if allow_prefix:
            for val in literal_vals:
                if _norm(str(val)).startswith(low) and len(low) >= 2:
                    return True, val
    if choices:
        for ch in choices:
            nval = _norm(str(ch.value))
            nname = _norm(str(ch.name))
            if (
                nval == low
                or nname == low
                or (
                    low_int_alias is not None
                    and isinstance(ch.value, int)
                    and not isinstance(ch.value, bool)
                    and nval == low_int_alias
                )
            ):
                return True, ch.value
        if allow_prefix:
            for ch in choices:
                if len(low) >= 2 and (_norm(str(ch.value)).startswith(low) or _norm(str(ch.name)).startswith(low)):
                    return True, ch.value
    return False, None


async def _resolve_reply_author(reply_message, message, *, want_member: bool):
    """Obtiene el autor del mensaje respondido (promovido a `Member` del servidor si está disponible)."""
    if reply_message is None:
        return None
    author = getattr(reply_message, "author", None)
    if author is None:
        return None
    guild = getattr(message, "guild", None)
    uid = int(getattr(author, "id", 0) or 0)
    if guild is not None and uid:
        getter = getattr(guild, "get_member", None)
        member = getter(uid) if callable(getter) else None
        if member is not None:
            return member
        if want_member:
            if getattr(author, "guild", None) is not None:
                return author
            fetcher = getattr(guild, "fetch_member", None)
            if callable(fetcher):
                try:
                    return await fetcher(uid)
                except Exception:
                    return None
            return None
        return author
    if want_member:
        return author if getattr(author, "guild", None) is not None else None
    return author


_REPLY_TEXT_PARAM_NAMES = frozenset(
    {"texto", "text", "mensaje", "pregunta", "consulta", "emojis", "prompt", "tarea"}
)


async def _bind_prefix_arguments(
    cmd: app_commands.Command,
    rest: str,
    message,
    client,
    *,
    reply_message=None,
    preset_kwargs: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Parsea los argumentos de texto/adjuntos para `cmd.callback`."""
    sig = inspect.signature(cmd.callback)
    try:
        hints = get_type_hints(cmd.callback, include_extras=True)
    except Exception:
        hints = {}

    preset = dict(preset_kwargs or {})
    cmd_params_meta = {
        k: p
        for p in getattr(cmd, "parameters", ())
        for k in (p.name, getattr(p, "_param_name", p.name))
    }
    skip = 2 if getattr(cmd, "binding", None) is not None else 1
    params = [
        (pname, param)
        for pname, param in list(sig.parameters.items())[skip:]
        if pname not in preset
    ]  # salta `self` (si bound) + `interaction` y parámetros preasignados por alias

    # Cola de adjuntos disponibles: primero el mensaje actual, luego el mensaje respondido
    att_pool: list[Any] = list(getattr(message, "attachments", None) or ())
    if reply_message is not None:
        att_pool.extend(getattr(reply_message, "attachments", None) or ())
    att_idx = 0
    used_reply_author = False
    used_reply_text = False
    reply_text = str(getattr(reply_message, "content", "") or "").strip() if reply_message is not None else ""

    # Identifica cuál es el último parámetro de texto libre (`str` sin Literal/Choices)
    # Excluye parámetros opcionales especializados (`url`, `usuario_id`, `emoji`) para que no
    # roben el texto multilínea de `texto`/`instruccion`/`abajo`/`consulta`/`motivo`.
    def _is_free_str(pname, param, ann) -> bool:
        if param.default is not inspect.Parameter.empty and pname in _SPECIAL_OPTIONAL_STR_PARAMS:
            return False
        base = _unwrap_annotation(ann)
        meta = cmd_params_meta.get(pname)
        choices = list(getattr(meta, "choices", None) or ()) if meta else []
        return base is str and get_origin(base) is not Literal and not choices

    free_str_indices = [
        idx
        for idx, (pname, param) in enumerate(params)
        if _is_free_str(pname, param, hints.get(pname, param.annotation))
    ]
    last_free_str_idx = free_str_indices[-1] if free_str_indices else -1

    remaining = str(rest or "").strip()
    kwargs: dict[str, Any] = dict(preset)

    for idx, (pname, param) in enumerate(params):
        raw_ann = hints.get(pname, param.annotation)
        base = _unwrap_annotation(raw_ann)
        base_types = base if isinstance(base, tuple) else (base,)
        required = param.default is inspect.Parameter.empty
        meta = cmd_params_meta.get(pname)
        choices = list(getattr(meta, "choices", None) or ()) if meta else []
        lit_vals = get_args(base) if get_origin(base) is Literal else ()
        range_min, range_max = _extract_range_bounds(raw_ann, meta)
        is_user_param = discord.Member in base_types or discord.User in base_types

        # 1. discord.Attachment -> toma del mensaje o del mensaje respondido sin consumir texto
        if base is discord.Attachment or (
            isinstance(base, tuple) and discord.Attachment in base
        ):
            if att_idx < len(att_pool):
                kwargs[pname] = att_pool[att_idx]
                att_idx += 1
            elif required:
                return None, f"Debes adjuntar un archivo (o responder a un mensaje con uno) para `{pname}`."
            continue

        # 2. Si no queda texto: resuelve automáticamente autor o texto del mensaje respondido (UX tipo NotSoBot)
        if not remaining:
            if is_user_param and not used_reply_author and reply_message is not None:
                want_member = discord.Member in base_types and discord.User not in base_types
                reply_author = await _resolve_reply_author(
                    reply_message, message, want_member=want_member
                )
                if reply_author is not None:
                    kwargs[pname] = reply_author
                    used_reply_author = True
                    continue
            if (
                pname in _REPLY_TEXT_PARAM_NAMES
                and base is str
                and not lit_vals
                and not choices
                and not used_reply_text
                and reply_text
            ):
                kwargs[pname] = reply_text
                used_reply_text = True
                continue
            if required:
                return None, f"Falta el parámetro obligatorio `{pname}`."
            continue

        # 3. Último parámetro de texto libre -> consume el resto de la línea (o usa texto respondido)
        if idx == last_free_str_idx:
            later_non_att = [
                (n, p)
                for n, p in params[idx + 1 :]
                if _unwrap_annotation(hints.get(n, p.annotation)) is not discord.Attachment
            ]
            later_req_params = [
                (n, p) for n, p in later_non_att if p.default is inspect.Parameter.empty
            ]
            has_later_optional_url = any(
                n in ("url", "video_url") and p.default is not inspect.Parameter.empty
                for n, p in later_non_att
            )
            # Caso con un único parámetro posterior (obligatorio u opcional):
            # - `.translate en` en reply / `.translate Hola mundo en`
            # - `.download https://youtu.be/... audio` / `.alerta tema bitcoin 6h`
            # - `.caption hola mundo https://...` / `.edit ponle sombrero https://...`
            if len(later_non_att) == 1:
                next_name, next_param = later_non_att[0]
                next_is_req = next_param.default is inspect.Parameter.empty
                next_ann = _unwrap_annotation(hints.get(next_name, next_param.annotation))
                next_meta = cmd_params_meta.get(next_name)
                next_choices = list(getattr(next_meta, "choices", None) or ()) if next_meta else []
                next_lit = get_args(next_ann) if get_origin(next_ann) is Literal else ()
                if next_choices or next_lit:
                    # Si el texto restante entero es la opción del siguiente parámetro (ej. `.translate en` en reply)
                    ok_whole, _ = _coerce_choice(
                        remaining, next_choices, next_lit, allow_prefix=next_is_req
                    )
                    if ok_whole and pname in _REPLY_TEXT_PARAM_NAMES and not used_reply_text and reply_text:
                        range_err = _validate_range(pname, reply_text, range_min, range_max, is_str=True)
                        if range_err:
                            return None, range_err
                        kwargs[pname] = reply_text
                        used_reply_text = True
                        continue
                    # Si el último token coincide con la opción (ej. `.download <url> audio`, `.alerta tema bitcoin 6h`)
                    rparts = remaining.rsplit(None, 1)
                    if len(rparts) == 2:
                        ok_tail, _ = _coerce_choice(
                            rparts[1], next_choices, next_lit, allow_prefix=next_is_req
                        )
                        if ok_tail:
                            head_val = rparts[0].strip()
                            range_err = _validate_range(pname, head_val, range_min, range_max, is_str=True)
                            if range_err:
                                return None, range_err
                            kwargs[pname] = head_val
                            remaining = rparts[1].strip()
                            continue
            if has_later_optional_url and not later_req_params:
                if not required and _URL_SCHEME_RE.match(remaining):
                    continue
                rparts = remaining.rsplit(None, 1)
                if len(rparts) == 2 and _URL_SCHEME_RE.match(rparts[1]):
                    head_val = rparts[0].strip()
                    range_err = _validate_range(pname, head_val, range_min, range_max, is_str=True)
                    if range_err:
                        return None, range_err
                    kwargs[pname] = head_val
                    remaining = rparts[1].strip()
                    continue
            if not later_req_params:
                range_err = _validate_range(pname, remaining, range_min, range_max, is_str=True)
                if range_err:
                    return None, range_err
                kwargs[pname] = remaining
                remaining = ""
                continue

        tok, next_rest = _split_first_token(remaining)

        # 4. Literal / Choices
        if lit_vals or choices:
            ok, val = _coerce_choice(tok, choices, lit_vals)
            if ok:
                kwargs[pname] = val
                remaining = next_rest
                continue
            if required:
                opts = [str(v) for v in lit_vals] or [str(c.value) for c in choices]
                return None, f"Valor inválido para `{pname}`. Opciones: {', '.join(f'`{o}`' for o in opts[:10])}."
            # Si era opcional y el token no encaja, no lo consumimos (puede pertenecer al siguiente parámetro)
            continue

        # 5. discord.Member / discord.User
        if is_user_param:
            want_member = discord.Member in base_types and discord.User not in base_types
            resolved = await _coerce_member_or_user(tok, message, client, want_member=want_member)
            if resolved is not None:
                kwargs[pname] = resolved
                remaining = next_rest
                continue
            # UX NotSoBot: si respondes a alguien y escribes `.kick spam` o `.aislar 10m flood`,
            # el objetivo es el autor del mensaje respondido y `tok` pasa al siguiente parámetro.
            if not used_reply_author and reply_message is not None:
                reply_author = await _resolve_reply_author(
                    reply_message, message, want_member=want_member
                )
                if reply_author is not None:
                    kwargs[pname] = reply_author
                    used_reply_author = True
                    continue
            if required:
                return None, f"No encontré el usuario `{tok}` para `{pname}` (usa mención `@usuario` o ID)."
            continue

        # 6. discord.Role
        if discord.Role in base_types:
            role = _coerce_role(tok, message)
            if role is not None:
                kwargs[pname] = role
                remaining = next_rest
                continue
            if required:
                return None, f"No encontré el rol `{tok}` para `{pname}`."
            continue

        # 7. Canales / Hilos
        channel_classes = (
            discord.TextChannel,
            discord.VoiceChannel,
            discord.StageChannel,
            discord.CategoryChannel,
            discord.ForumChannel,
            discord.Thread,
            discord.abc.GuildChannel,
        )
        if any(c in base_types for c in channel_classes):
            ch = _coerce_channel(tok, message, client)
            if ch is not None:
                kwargs[pname] = ch
                remaining = next_rest
                continue
            if required:
                return None, f"No encontré el canal `{tok}` para `{pname}` (usa `#canal` o ID)."
            continue

        # 8. bool
        if bool in base_types:
            bval = _coerce_bool(tok)
            if bval is not None:
                kwargs[pname] = bval
                remaining = next_rest
                continue
            if required:
                return None, f"Valor inválido para `{pname}` (usa `si` o `no`)."
            continue

        # 9. int
        if int in base_types:
            try:
                ival = int(tok)
            except ValueError:
                if required:
                    return None, f"`{pname}` debe ser un número entero."
                continue
            range_err = _validate_range(pname, ival, range_min, range_max)
            if range_err:
                if not required and _SNOWFLAKE_17_20_RE.match(tok):
                    has_later_target = any(
                        n in ("url", "usuario_id")
                        or discord.Member in (
                            _unwrap_annotation(hints.get(n, p.annotation))
                            if isinstance(_unwrap_annotation(hints.get(n, p.annotation)), tuple)
                            else (_unwrap_annotation(hints.get(n, p.annotation)),)
                        )
                        or discord.User in (
                            _unwrap_annotation(hints.get(n, p.annotation))
                            if isinstance(_unwrap_annotation(hints.get(n, p.annotation)), tuple)
                            else (_unwrap_annotation(hints.get(n, p.annotation)),)
                        )
                        for n, p in params[idx + 1 :]
                    )
                    if has_later_target:
                        continue
                return None, range_err
            kwargs[pname] = ival
            remaining = next_rest
            continue

        # 10. float
        if float in base_types:
            try:
                fval = float(tok.replace(",", "."))
            except ValueError:
                if required:
                    return None, f"`{pname}` debe ser un número (ej. `1.5`)."
                continue
            range_err = _validate_range(pname, fval, range_min, range_max)
            if range_err:
                return None, range_err
            kwargs[pname] = fval
            remaining = next_rest
            continue

        # 11. str u otro
        if not required and pname in _SPECIAL_OPTIONAL_STR_PARAMS:
            if not _matches_special_optional_str(pname, tok):
                continue
        if base is str:
            range_err = _validate_range(pname, tok, range_min, range_max, is_str=True)
            if range_err:
                return None, range_err
        kwargs[pname] = tok
        remaining = next_rest

    return kwargs, None


def _qualified_cmd_name(node) -> str:
    q = str(getattr(node, "qualified_name", "") or "").strip()
    if q:
        return q
    parts: list[str] = []
    cur = node
    while cur is not None:
        n = str(getattr(cur, "name", "") or "").strip()
        if n:
            parts.append(n)
        cur = getattr(cur, "parent", None)
    return " ".join(reversed(parts))


def find_tree_command(client, cmd_word: str, *, lang: str = "es"):
    """Resuelve un comando top-level en `client.tree` por nombre exacto, sin tildes o alias i18n."""
    tree = getattr(client, "tree", None)
    if tree is None:
        return None
    canonical = i18n.resolve_prefix_command(lang, cmd_word) or cmd_word
    wanted = {_norm(cmd_word), _norm(canonical)}
    for cmd in tree.get_commands():
        if _norm(cmd.name) in wanted:
            return cmd
    return None


def _find_tree_path(client, path: tuple[str, ...]):
    """Busca una ruta `(root, [sub, ...])` en `client.tree`."""
    if not path:
        return None
    node = find_tree_command(client, path[0], lang="es")
    if node is None:
        return None
    for part in path[1:]:
        if not isinstance(node, app_commands.Group):
            return None
        want = _norm(part)
        node = next((c for c in node.commands if _norm(c.name) == want), None)
        if node is None:
            return None
    return node


def _has_media_attachment(msg) -> bool:
    for att in getattr(msg, "attachments", None) or ():
        ct = str(getattr(att, "content_type", "") or "").lower()
        fn = str(getattr(att, "filename", "") or "").lower()
        is_voice = callable(getattr(att, "is_voice_message", None)) and bool(att.is_voice_message())
        if ct.startswith(("video/", "audio/")) or fn.endswith(_VIDEO_AUDIO_EXTS) or is_voice:
            return True
    return False


def _has_video_url_in_msg(msg) -> bool:
    if msg is None:
        return False
    txt = str(getattr(msg, "content", "") or "")
    for m in _ANY_HTTP_URL_RE.finditer(txt):
        u = m.group(0).rstrip(".,;:!?)]}>|")
        low_u = u.lower().split("?", 1)[0]
        if _VIDEO_PLATFORM_URL_RE.match(u) or low_u.endswith(_VIDEO_AUDIO_EXTS):
            return True
    for emb in getattr(msg, "embeds", None) or ():
        vid = getattr(emb, "video", None)
        if str(getattr(vid, "url", "") or "").strip().startswith(("http://", "https://")):
            return True
        eurl = str(getattr(emb, "url", "") or "").strip()
        if eurl and (_VIDEO_PLATFORM_URL_RE.match(eurl) or eurl.lower().split("?", 1)[0].endswith(_VIDEO_AUDIO_EXTS)):
            return True
    return False


def _looks_like_video_summary_request(message, rest: str, *, reply_message=None) -> bool:
    """True si `.resumir` apunta a un vídeo/audio (URL, adjunto o mensaje respondido con vídeo)."""
    s = str(rest or "").strip()
    if _ANY_HTTP_URL_RE.search(s):
        return True
    if _has_media_attachment(message):
        return True
    # Si no se pasó cantidad/canal (solo vacío o nivel de detalle), inspecciona el mensaje respondido
    norm_s = _norm(s)
    if norm_s in ("", "breve", "normal", "detallado") and reply_message is not None:
        if _has_media_attachment(reply_message) or _has_video_url_in_msg(reply_message):
            return True
    return False


def _rewrite_massrole_prefix(rest: str) -> tuple[str, str]:
    """Convierte `.massrole [todos|humanos|bots] [dar|agregar|quitar] <@rol>` a `(subcmd_rol, args)`."""
    scope_map = {
        "todos": "todos",
        "all": "todos",
        "humanos": "humanos",
        "humans": "humanos",
        "bots": "bots",
        "bot": "bots",
    }
    action_map = {
        "dar": "agregar",
        "agregar": "agregar",
        "add": "agregar",
        "+": "agregar",
        "quitar": "quitar",
        "retirar": "quitar",
        "remove": "quitar",
        "del": "quitar",
        "-": "quitar",
    }
    s = str(rest or "").strip()
    if not s:
        return "todos", ""

    t1, after1 = _split_first_token(s)
    n1 = _norm(t1)
    if n1 in scope_map:
        sub = scope_map[n1]
        rem = after1
    else:
        sub = "todos"
        rem = s

    if not rem:
        return sub, ""

    t2, after2 = _split_first_token(rem)
    n2 = _norm(t2)
    if n2 in action_map and after2:
        act = action_map[n2]
        role_tok = f'"{after2}"' if (" " in after2 and not after2.startswith(('"', "'"))) else after2
        return sub, f"{role_tok} {act}"

    rparts = rem.rsplit(None, 1)
    if len(rparts) == 2 and _norm(rparts[1]) in action_map:
        act = action_map[_norm(rparts[1])]
        role_part = rparts[0].strip()
        role_tok = f'"{role_part}"' if (" " in role_part and not role_part.startswith(('"', "'"))) else role_part
        return sub, f"{role_tok} {act}"

    return sub, rem


def _normalize_uncensored_arg(rest: str) -> str:
    s = str(rest or "").strip()
    if not s:
        return ""
    tok, after = _split_first_token(s)
    low = _norm(tok)
    if low in ("activar", "on", "si", "true", "1", "enable"):
        return f"activar {after}".strip()
    if low in ("desactivar", "off", "no", "false", "0", "disable"):
        return f"desactivar {after}".strip()
    return s


def _normalize_zone_alias_arg(rest: str, alias_map: dict[str, str]) -> str:
    s = str(rest or "").strip()
    if not s:
        return ""
    tok, after = _split_first_token(s)
    mapped = alias_map.get(_norm(tok))
    if mapped:
        return f"{mapped} {after}".strip()
    return s


def _normalize_explore_zone_arg(rest: str) -> str:
    return _normalize_zone_alias_arg(rest, _EXPLORE_ZONE_ALIASES)


def _normalize_fish_zone_arg(rest: str) -> str:
    return _normalize_zone_alias_arg(rest, _FISH_ZONE_ALIASES)


def _normalize_mine_zone_arg(rest: str) -> str:
    return _normalize_zone_alias_arg(rest, _MINE_ZONE_ALIASES)


def _normalize_setup_general_args(rest: str) -> str:
    s = str(rest or "").strip()
    if not s:
        return ""
    out_tokens: list[str] = []
    mapped_lang = False
    for tok in s.split():
        low = _norm(tok)
        raw_low = tok.strip().lower()
        code = _SETUP_LANG_ALIASES.get(low) or _SETUP_LANG_ALIASES.get(raw_low)
        if not mapped_lang and code:
            out_tokens.append(code)
            mapped_lang = True
        else:
            out_tokens.append(tok)
    return " ".join(out_tokens)


async def _resolve_reply_msg_if_needed(message, reply_message):
    if reply_message is not None:
        return reply_message
    ref = getattr(message, "reference", None)
    if ref is None:
        return None
    resolved = getattr(ref, "resolved", None)
    if (
        isinstance(resolved, discord.Message)
        or getattr(resolved, "attachments", None) is not None
        or getattr(resolved, "author", None) is not None
    ):
        return resolved
    if getattr(ref, "message_id", None):
        fetcher = getattr(getattr(message, "channel", None), "fetch_message", None)
        if callable(fetcher):
            try:
                return await fetcher(ref.message_id)
            except Exception:
                return None
    return None


def resolve_prefix_target(
    client,
    message,
    cmd_word: str,
    rest: str,
    *,
    lang: str = "es",
    reply_message=None,
) -> tuple[Any, str, dict[str, Any]]:
    """Resuelve `(node, remaining_rest, preset_kwargs)` aplicando `PREFIX_COMMAND_ALIASES` y enrutado inteligente."""
    raw_word = str(cmd_word or "").strip()
    n_cmd = _norm(raw_word)
    raw_low = raw_word.lower()
    rem = str(rest or "").strip()

    # 1) .massrole -> /rol <todos|humanos|bots> <rol> [agregar|quitar]
    if n_cmd == "massrole":
        sub_rol, rewritten = _rewrite_massrole_prefix(rem)
        rol_target = _find_tree_path(client, ("rol", sub_rol))
        if rol_target is not None:
            return rol_target, rewritten, {}
        legacy_mr = find_tree_command(client, "massrole", lang=lang)
        return legacy_mr, rem, {}

    # 2) Tabla directa de alias (.caption -> /fx caption, .avatar -> /info avatar, .editsnipe -> /snipe, .olvida -> /memoria, etc.)
    alias_entry = PREFIX_COMMAND_ALIASES.get(n_cmd) or PREFIX_COMMAND_ALIASES.get(raw_low)
    if alias_entry is not None:
        target_path, base_preset = alias_entry
        if target_path == ("setup", "uncensored"):
            alias_rem = _normalize_uncensored_arg(rem)
        elif target_path == ("pet", "explore"):
            alias_rem = _normalize_explore_zone_arg(rem)
        elif target_path == ("play", "fish"):
            alias_rem = _normalize_fish_zone_arg(rem)
        elif target_path == ("play", "mine"):
            alias_rem = _normalize_mine_zone_arg(rem)
        else:
            alias_rem = rem
        target_node = _find_tree_path(client, target_path)
        if target_node is not None:
            preset = dict(base_preset)
            if isinstance(target_node, app_commands.Command) and preset:
                cb_params = inspect.signature(target_node.callback).parameters
                if not all(k in cb_params for k in preset):
                    # Fallback seguro si el comando aún tiene la firma antigua en un mock parcial
                    legacy = find_tree_command(client, raw_word, lang=lang)
                    if legacy is not None and legacy is not target_node:
                        return legacy, rem, {}
                    preset = {k: v for k, v in preset.items() if k in cb_params}
            return target_node, alias_rem, preset
        legacy_node = find_tree_command(client, raw_word, lang=lang)
        return legacy_node, rem, {}

    node = find_tree_command(client, raw_word, lang=lang)
    if node is None:
        return None, rem, {}

    # 3) .resumir inteligente: URL/adjunto de vídeo -> /resumir video; si no -> /resumir canal
    if isinstance(node, app_commands.Group) and _norm(node.name) == "resumir":
        sub_tok, after_sub = _split_first_token(rem)
        sub_norm = _norm(sub_tok)
        if sub_norm in ("canal", "video"):
            sub_node = _find_tree_path(client, ("resumir", sub_norm))
            if sub_node is not None:
                return sub_node, after_sub, {}
        want_sub = (
            "video"
            if _looks_like_video_summary_request(message, rem, reply_message=reply_message)
            else "canal"
        )
        sub_node = _find_tree_path(client, ("resumir", want_sub))
        if sub_node is not None:
            return sub_node, rem, {}

    # 4) .setup sin subcomando general/uncensored -> /setup general
    if isinstance(node, app_commands.Group) and _norm(node.name) == "setup":
        sub_tok, after_sub = _split_first_token(rem)
        sub_norm = _norm(sub_tok)
        if sub_norm == "uncensored":
            sub_node = _find_tree_path(client, ("setup", "uncensored"))
            if sub_node is not None:
                return sub_node, _normalize_uncensored_arg(after_sub), {}
        elif sub_norm == "general":
            sub_node = _find_tree_path(client, ("setup", "general"))
            if sub_node is not None:
                return sub_node, _normalize_setup_general_args(after_sub), {}
        else:
            sub_node = _find_tree_path(client, ("setup", "general"))
            if sub_node is not None:
                return sub_node, _normalize_setup_general_args(rem), {}
    elif isinstance(node, app_commands.Command) and _norm(node.name) == "setup":
        return node, _normalize_setup_general_args(rem), {}

    # 5) .tag <nombre> [servidor|global] directo -> /tag ver <nombre> [tipo]
    if isinstance(node, app_commands.Group) and _norm(node.name) == "tag" and rem.strip():
        sub_tok, _ = _split_first_token(rem)
        sub_norm = _norm(sub_tok)
        known_tag_subs = {c.name for c in node.commands}
        if sub_norm not in known_tag_subs:
            ver_node = _find_tree_path(client, ("tag", "ver"))
            if ver_node is not None:
                return ver_node, rem, {}

    # 6) Atajos directos en grupos RPG: .pet -> /pet panel, .shop -> /shop global, .xp [@user] -> /xp perfil
    if isinstance(node, app_commands.Group) and _norm(node.name) == "pet":
        if not rem:
            panel_node = _find_tree_path(client, ("pet", "panel"))
            if panel_node is not None:
                return panel_node, "", {}
        else:
            sub_tok, after_sub = _split_first_token(rem)
            if _norm(sub_tok) == "explore":
                exp_node = _find_tree_path(client, ("pet", "explore"))
                if exp_node is not None:
                    return exp_node, _normalize_explore_zone_arg(after_sub), {}

    if isinstance(node, app_commands.Group) and _norm(node.name) == "play" and rem:
        sub_tok, after_sub = _split_first_token(rem)
        sub_n = _norm(sub_tok)
        if sub_n == "fish":
            fish_node = _find_tree_path(client, ("play", "fish"))
            if fish_node is not None:
                return fish_node, _normalize_fish_zone_arg(after_sub), {}
        elif sub_n == "mine":
            mine_node = _find_tree_path(client, ("play", "mine"))
            if mine_node is not None:
                return mine_node, _normalize_mine_zone_arg(after_sub), {}

    if isinstance(node, app_commands.Group) and _norm(node.name) == "shop":
        if not rem:
            glb_node = _find_tree_path(client, ("shop", "global"))
            if glb_node is not None:
                return glb_node, "", {}
        else:
            sub_tok, _ = _split_first_token(rem)
            known_shop_subs = {_norm(c.name) for c in node.commands}
            if _norm(sub_tok) not in known_shop_subs:
                glb_node = _find_tree_path(client, ("shop", "global"))
                if glb_node is not None:
                    return glb_node, rem, {}

    if isinstance(node, app_commands.Group) and _norm(node.name) == "xp":
        if not rem:
            xp_node = _find_tree_path(client, ("xp", "perfil"))
            if xp_node is not None:
                return xp_node, "", {}
        else:
            sub_tok, _ = _split_first_token(rem)
            known_xp_subs = {_norm(c.name) for c in node.commands}
            if _norm(sub_tok) not in known_xp_subs:
                xp_node = _find_tree_path(client, ("xp", "perfil"))
                if xp_node is not None:
                    return xp_node, rem, {}

    return node, rem, {}


async def dispatch_prefix_command(
    client,
    message,
    cmd_word: str,
    rest: str,
    *,
    reply_message=None,
) -> bool:
    """Intenta resolver y ejecutar `cmd_word` desde `client.tree` como comando con prefijo.

    Devuelve `True` si el comando existía en el árbol (aunque falle validación), `False` si no existe.
    """
    gid = getattr(message.guild, "id", None)
    store = client.service.store
    lang = store.guild_language(gid)
    prefix = store.guild_prefix(gid)

    _n_cmd = _norm(cmd_word)
    if _n_cmd in ("purge", "clean"):
        if gid and callable(getattr(store, "is_guild_module_enabled", None)):
            if not store.is_guild_module_enabled(gid, "mod"):
                from . import modules

                await message.reply(
                    modules.disabled_module_message("mod"),
                    allowed_mentions=NO_MENTIONS,
                    mention_author=False,
                )
                return True
        from . import mod_audit

        return await mod_audit.handle_prefix_purge(client, message, rest, reply_message=reply_message)

    reply_message = await _resolve_reply_msg_if_needed(message, reply_message)
    node, rem, preset_kwargs = resolve_prefix_target(
        client,
        message,
        cmd_word,
        rest,
        lang=lang,
        reply_message=reply_message,
    )
    if node is None:
        return False

    # Si es un grupo, resolver subcomando(s)
    while isinstance(node, app_commands.Group):
        if not rem:
            await message.reply(
                embed=_group_help_embed(prefix, node),
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return True
        sub_tok, after_sub = _split_first_token(rem)
        sub_norm = _norm(sub_tok)
        matched = next((c for c in node.commands if _norm(c.name) == sub_norm), None)
        if matched is None:
            await message.reply(
                embed=_group_help_embed(prefix, node),
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return True
        node = matched
        rem = after_sub

    if not isinstance(node, app_commands.Command):
        return False

    if gid and callable(getattr(store, "is_guild_module_enabled", None)):
        from . import modules

        mod_key = modules.module_for_command(_qualified_cmd_name(node))
        if mod_key and not store.is_guild_module_enabled(gid, mod_key):
            await message.reply(
                modules.disabled_module_message(mod_key),
                allowed_mentions=NO_MENTIONS,
                mention_author=False,
            )
            return True

    perm_err = _check_default_permissions(node, message, client)
    if perm_err:
        await message.reply(perm_err, allowed_mentions=NO_MENTIONS, mention_author=False)
        return True

    kwargs, err = await _bind_prefix_arguments(
        node,
        rem,
        message,
        client,
        reply_message=reply_message,
        preset_kwargs=preset_kwargs,
    )
    if err is not None or kwargs is None:
        usage = _command_usage(prefix, node)
        await message.reply(
            f"{err}\nUso: {usage}",
            allowed_mentions=NO_MENTIONS,
            mention_author=False,
        )
        return True

    adapter = PrefixInteraction(
        message,
        client,
        reply_message=reply_message,
        command_name=_qualified_cmd_name(node),
    )
    loc_fn = getattr(client, "_localize_interaction", None)
    if callable(loc_fn):
        try:
            loc_fn(adapter)
        except Exception:
            pass

    try:
        # Ejecutar interaction_check de grupos padre (ej. baneo RPG global)
        parents: list[Any] = []
        cur_parent = getattr(node, "parent", None)
        while cur_parent is not None:
            parents.append(cur_parent)
            cur_parent = getattr(cur_parent, "parent", None)
        for grp in reversed(parents):
            check_fn = getattr(grp, "interaction_check", None)
            if callable(check_fn):
                ok = await check_fn(adapter)
                if not ok:
                    return True

        binding = getattr(node, "binding", None)
        if binding is not None:
            await node.callback(binding, adapter, **kwargs)
        else:
            await node.callback(adapter, **kwargs)
    except Exception:
        log.warning("universal_prefix_error cmd=%s", node.name, exc_info=True)
        if not adapter.response.is_done():
            try:
                await message.reply(
                    "Ocurrió un error ejecutando ese comando.",
                    allowed_mentions=NO_MENTIONS,
                    mention_author=False,
                )
            except Exception:
                pass
    return True
