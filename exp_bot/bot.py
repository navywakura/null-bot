import asyncio
import io
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import discord

from . import (
    ai_tools,
    alerts_feeds,
    audio,
    community,
    extras,
    help_ui,
    i18n,
    i18n_runtime,
    info_snipe,
    memory,
    mimic,
    mod_audit,
    modules,
    phoney,
    prefix_runner,
    prompts,
    ranking,
    roleplay,
    vision,
    webhook,
)
from . import images as imaging
from .commands import (
    NO_MENTIONS,
    AdminTree,
    AuthorizedTree,
    CreateThreadButton,
    DeleteResponseButton,
    _accepts_kwarg,
    deliver,
    register,
    register_admin,
    strip_trailing_footer,
)
from .db import Denied
from .icons import load_icons
from .llm import ProviderError
from .present import card
from .progress import CancelResponseView, ProgressDisplay
from .rpg import RpgRuntime, normalize_rpg_tier
from .rpg.cards import render_levelup_card
from .security import SecurityRuntime
from .service import reply_context

log = logging.getLogger(__name__)
VOICE_CHANNEL_ID = 1565308273052225566
GUILD_JOIN_ALERT_CHANNEL_ID = int(os.getenv("GUILD_JOIN_ALERT_CHANNEL_ID", "0") or "0")
AUTO_JOIN_VOICE = False
AI_REPLY_MAX_AGE_SECONDS = 600  # Máximo 10 minutos para continuar por reply a una respuesta de IA
_AI_FOOTER_FALLBACK_RE = re.compile(r"(?m)^-#\s+.+?\b\d[\d,]*\s+tok\b")


def collect_image_urls(message, parent=None, *, limit=imaging.MAX_IMAGES):
    """Recoge hasta `limit` imágenes: adjuntos y links del mensaje actual y del respondido."""
    urls = []
    sources = [
        imaging.attachment_urls(getattr(message, "attachments", None), limit=limit),
        imaging.image_links(getattr(message, "content", "")),
    ]
    if parent is not None:
        sources.append(imaging.attachment_urls(getattr(parent, "attachments", None), limit=limit))
        sources.append(imaging.image_links(getattr(parent, "content", "")))
    for group in sources:
        for url in group:
            if url not in urls:
                urls.append(url)
            if len(urls) >= limit:
                return urls
    return urls


TEXT_FILE_EXTENSIONS = (
    ".txt", ".md", ".markdown", ".log", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".toml", ".xml", ".html", ".htm", ".css", ".js", ".ts", ".jsx", ".tsx",
    ".py", ".sh", ".sql", ".ini", ".cfg", ".conf", ".srt", ".vtt", ".rst", ".tex",
    ".java", ".c", ".cpp", ".h", ".rs", ".go", ".php", ".rb", ".swift", ".kt",
)
MAX_TEXT_FILE_BYTES_FREE = 1 * 1024 * 1024
MAX_TEXT_FILE_BYTES_PREMIUM = 8 * 1024 * 1024
MAX_TEXT_FILE_BYTES = MAX_TEXT_FILE_BYTES_FREE
MAX_TEXT_ATTACH_CHARS = 48_000


def text_file_limit_bytes(is_premium: bool) -> int:
    """Límite de tamaño para adjuntos de texto: 1 MB estándar, 8 MB para [PREMIUM]+."""
    return MAX_TEXT_FILE_BYTES_PREMIUM if is_premium else MAX_TEXT_FILE_BYTES_FREE


def text_file_too_large_msg(
    filename: str,
    size_bytes: int,
    *,
    is_premium: bool,
    lang: str = "es",
) -> str:
    """Mensaje de error cuando un adjunto de texto supera el límite del rango del usuario."""
    safe_name = str(filename or "archivo.txt").replace("`", "'").strip()[:120]
    size_mb = max(0.0, int(size_bytes or 0)) / (1024 * 1024)
    if lang == "es":
        if is_premium:
            return (
                f"El archivo `{safe_name}` es demasiado grande ({size_mb:.2f} MB). "
                "El límite máximo es de **8 MB** (tope de Discord)."
            )
        return (
            f"El archivo `{safe_name}` es demasiado grande ({size_mb:.2f} MB). "
            "El límite actual es de **1 MB**. Con rango **[PREMIUM]** / **[MAX]** / **[ULTRA]** "
            "puedes subir archivos de hasta **8 MB**."
        )
    if is_premium:
        return (
            f"The file `{safe_name}` is too large ({size_mb:.2f} MB). "
            "The maximum limit is **8 MB** (Discord cap)."
        )
    return (
        f"The file `{safe_name}` is too large ({size_mb:.2f} MB). "
        "The current limit is **1 MB**. With **[PREMIUM]** / **[MAX]** / **[ULTRA]** "
        "you can upload files up to **8 MB**."
    )


def find_text_attachments(
    message,
    parent=None,
    *,
    max_files: int = 3,
    max_bytes: int | None = None,
) -> list:
    """Devuelve adjuntos de texto plano/código (`.txt`, `.md`, `.csv`, `.py`, etc.) del mensaje o respondido."""
    def _scan(msg) -> list:
        out = []
        for att in getattr(msg, "attachments", None) or ():
            fname = str(getattr(att, "filename", "") or "").lower()
            ctype = str(getattr(att, "content_type", "") or "").lower().split(";", 1)[0].strip()
            size = int(getattr(att, "size", 0) or 0)
            if max_bytes is not None and size > max_bytes:
                continue
            is_text = ctype.startswith("text/") or ctype in (
                "application/json",
                "application/xml",
                "application/javascript",
                "application/x-yaml",
                "application/toml",
            ) or fname.endswith(TEXT_FILE_EXTENSIONS)
            if is_text:
                out.append(att)
                if len(out) >= max_files:
                    break
        return out

    found = _scan(message)
    if not found and parent is not None:
        found = _scan(parent)
    return found


async def read_text_attachments(
    attachments: list,
    *,
    max_total_chars: int = MAX_TEXT_ATTACH_CHARS,
    max_bytes: int = MAX_TEXT_FILE_BYTES_FREE,
    raise_on_too_large: bool = False,
    is_premium: bool = False,
    lang: str = "es",
) -> tuple[str, list[str]]:
    """Lee adjuntos de texto (UTF-8 con fallback Latin-1) y devuelve `(bloque_combinado, nombres)`."""
    blocks: list[str] = []
    names: list[str] = []
    remaining = max(1000, int(max_total_chars))
    for att in attachments or ():
        if remaining <= 0:
            break
        fname = str(getattr(att, "filename", "archivo.txt") or "archivo.txt").strip()[:120]
        declared_size = int(getattr(att, "size", 0) or 0)
        if declared_size > max_bytes:
            if raise_on_too_large:
                raise Denied(
                    text_file_too_large_msg(
                        fname, declared_size, is_premium=is_premium, lang=lang
                    )
                )
            continue
        reader = getattr(att, "read", None)
        if not callable(reader):
            continue
        try:
            raw = await reader()
        except Exception:
            continue
        if not raw:
            continue
        if len(raw) > max_bytes:
            if raise_on_too_large:
                raise Denied(
                    text_file_too_large_msg(
                        fname, len(raw), is_premium=is_premium, lang=lang
                    )
                )
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")
        text = text.replace("\x00", "").strip()
        if not text:
            continue
        truncated_note = ""
        if len(text) > remaining:
            orig_len = len(text)
            text = text[:remaining].rstrip()
            truncated_note = f"\n[… truncado: mostrando {remaining:,} de {orig_len:,} caracteres]"
        remaining -= len(text)
        blocks.append(f'<archivo_adjunto nombre="{fname}">\n{text}{truncated_note}\n</archivo_adjunto>')
        names.append(fname)
    return "\n\n".join(blocks), names


async def _sync_global_preserving_entry_point(client):
    """Sincroniza comandos globales preservando el comando Entry Point (type=4) de Discord Activities."""
    try:
        return await client.tree.sync()
    except discord.HTTPException as exc:
        http = getattr(client, "http", None)
        app_id = getattr(client, "application_id", None)
        if http is None or app_id is None:
            raise
        existing = await http.get_global_commands(app_id)
        entry_points = [c for c in (existing or []) if isinstance(c, dict) and c.get("type") == 4]
        if not entry_points:
            log.error("global_command_sync_failed code=%s status=%s text=%s", exc.code, exc.status, exc.text)
            raise
        tree = client.tree
        commands = tree._get_all_commands(guild=None)
        translator = tree.translator
        if translator:
            payload = [await command.get_translated_payload(tree, translator) for command in commands]
        else:
            payload = [command.to_dict(tree) for command in commands]
        keep_keys = (
            "name",
            "description",
            "type",
            "handler",
            "integration_types",
            "contexts",
            "name_localizations",
            "description_localizations",
        )
        for ep in entry_points:
            ep_dict = {k: ep[k] for k in keep_keys if k in ep and ep[k] is not None}
            payload.append(ep_dict)
        data = await http.bulk_upsert_global_commands(app_id, payload=payload)
        log.info("global_command_sync_preserved_entry_points count=%s", len(entry_points))
        return [discord.app_commands.AppCommand(data=d, state=tree._state) for d in data]


async def synchronize_commands(client):
    app = await client.application_info()
    guild_config = app.guild_integration_config
    params = (guild_config.oauth2_install_params if guild_config else None) or app.install_params
    scopes = list(dict.fromkeys((params.scopes if params else []) + ["bot", "applications.commands"]))
    permissions = params.permissions if params else discord.Permissions(309238025280)
    try:
        await app.edit(
            guild_install_scopes=scopes,
            guild_install_permissions=permissions,
            user_install_scopes=["applications.commands"],
        )
    except discord.HTTPException as exc:
        log.warning("app_edit_skipped status=%s code=%s", exc.status, exc.code)
    synced = await _sync_global_preserving_entry_point(client)
    if isinstance(synced, (list, tuple)) and hasattr(client, "command_ids"):
        client.command_ids = {
            c.name: int(c.id) for c in synced if getattr(c, "id", None)
        }
    # Former guild copies hide global commands and do not support user installs.
    if client.service.config.guild_id:
        target = discord.Object(id=client.service.config.guild_id)
        client.tree.clear_commands(guild=target)
        try:
            await client.tree.sync(guild=target)
        except discord.HTTPException:
            log.warning("legacy_guild_cleanup_skipped guild=%s", target.id)
    return synced if isinstance(synced, (list, tuple)) else []


_PrefixResponse = prefix_runner._PrefixResponse
_PrefixInteraction = prefix_runner.PrefixInteraction


_ALERT_JUNK_HOSTS = (
    "tavily.com",
    "x.com",
    "twitter.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "linkedin.com",
)


def _filter_alert_news(sources, *, limit=4):
    """Descarta dominios no periodísticos (tavily.com, x.com, docs.*) y duplicados."""
    clean_items = []
    seen_urls = set()
    seen_titles = set()
    for src in sources or []:
        url = str(getattr(src, "url", "") or "").strip()
        title = " ".join(str(getattr(src, "title", "") or "").split()).strip()
        if not url or not title:
            continue
        host = (urlparse(url).hostname or "").lower()
        if any(host == bad or host.endswith("." + bad) for bad in _ALERT_JUNK_HOSTS):
            continue
        if host.startswith("docs.") or "/knowledge/company/" in url.lower():
            continue
        title_key = title.lower()[:60]
        if url in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url)
        seen_titles.add(title_key)
        clean_items.append(src)
        if len(clean_items) >= limit:
            break
    return clean_items


def _format_alert_item(src, *, from_google_news=False):
    """Formatea un titular de alerta como enlace limpio con medio/fecha o extracto breve."""
    title = " ".join(str(getattr(src, "title", "") or "").split())[:120].replace("[", "(").replace("]", ")")
    url = str(getattr(src, "url", "") or "").strip()
    lines = [ln.strip() for ln in str(getattr(src, "text", "") or "").splitlines() if ln.strip()]
    meta = ""
    if from_google_news and lines:
        meta = lines[0][:90]
    elif lines:
        snippet = " ".join(lines)[:150].rstrip(" ,;:")
        if len(" ".join(lines)) > 150:
            snippet += "…"
        meta = snippet
    return f"• [**{title}**]({url})" + (f"\n  *{meta}*" if meta else "")


async def _chat_thread_context(message, bot_id, chat_thread, *, max_bytes=8000):
    """Recoge el historial reciente de un hilo creado con el botón yarn."""
    history_msgs = []
    channel = getattr(message, "channel", None)
    hist_fn = getattr(channel, "history", None)
    if callable(hist_fn):
        try:
            async for m in hist_fn(limit=14, before=message):
                if getattr(m, "id", None) == getattr(message, "id", None):
                    continue
                author = getattr(m, "author", None)
                aid = getattr(author, "id", None)
                if aid == bot_id:
                    txt = strip_trailing_footer(getattr(m, "content", "") or "")
                    if not txt or "Hilo de conversación creado" in txt or "Conversation thread created" in txt or "Fil de discussion créé" in txt:
                        continue
                    history_msgs.append({"role": "assistant", "content": txt})
                elif not getattr(author, "bot", False):
                    txt = re.sub(rf"<@!?{bot_id}>", "", str(getattr(m, "content", "") or "")).strip()
                    if txt:
                        history_msgs.append({"role": "user", "content": txt})
        except (discord.Forbidden, discord.HTTPException):
            pass
    history_msgs.reverse()
    out = []
    seed_u = (chat_thread.get("seed_user") or "").strip()
    seed_a = (chat_thread.get("seed_assistant") or "").strip()
    if seed_u:
        out.append({"role": "user", "content": seed_u})
    if seed_a:
        out.append({"role": "assistant", "content": seed_a})
    out.extend(history_msgs)
    # Trim oldest entries if over max_bytes
    kept, size = [], 0
    for item in reversed(out):
        b = item["content"].encode("utf-8", errors="ignore")
        if size + len(b) > max_bytes:
            avail = max_bytes - size
            if avail > 120:
                kept.append({"role": item["role"], "content": b[-avail:].decode("utf-8", errors="ignore")})
            break
        kept.append(item)
        size += len(b)
    return list(reversed(kept))


_MOBILE_IDENTIFY_PATCHED = False


def _install_mobile_identify_patch() -> None:
    """Hace que el cliente principal se identifique como Discord iOS para mostrar el icono online de teléfono."""
    global _MOBILE_IDENTIFY_PATCHED
    if _MOBILE_IDENTIFY_PATCHED:
        return
    try:
        import sys as _sys

        import discord.gateway as _gw
    except Exception:
        return

    orig_identify = _gw.DiscordWebSocket.identify

    async def _mobile_identify(self) -> None:
        state = getattr(self, "_connection", None)
        if not getattr(state, "_null_mobile_presence", False):
            await orig_identify(self)
            return
        payload = {
            "op": self.IDENTIFY,
            "d": {
                "token": self.token,
                "properties": {
                    "os": _sys.platform,
                    "browser": "Discord iOS",
                    "device": "Discord iOS",
                },
                "compress": True,
                "large_threshold": 250,
            },
        }
        if self.shard_id is not None and self.shard_count is not None:
            payload["d"]["shard"] = [self.shard_id, self.shard_count]
        if state._activity is not None or state._status is not None:
            payload["d"]["presence"] = {
                "status": state._status,
                "game": state._activity,
                "since": 0,
                "afk": False,
            }
        if state._intents is not None:
            payload["d"]["intents"] = state._intents.value
        await self.call_hooks("before_identify", self.shard_id, initial=self._initial_identify)
        await self.send_as_json(payload)

    _gw.DiscordWebSocket.identify = _mobile_identify
    _MOBILE_IDENTIFY_PATCHED = True


class Bot(discord.Client):
    def __init__(self, service):
        intents = discord.Intents.default()
        intents.message_content = service.config.message_content
        intents.members = True
        intents.moderation = True
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS, max_messages=2000)
        _install_mobile_identify_patch()
        self._connection._null_mobile_presence = True
        self.service = service
        self.tree = AuthorizedTree(self)
        self.icons = {}
        self.command_ids: dict[str, int] = {}
        self.prefix_handlers = {}
        self.catalog_task = None
        self._voice_task = None
        self._voice_reconnecting = False
        self._alerts_task = None
        self._presence_task = None
        self._presence_index = 0
        self._ranking_task = None
        self._community_task = None
        self._security_task = None
        self._rpg_notify_task = None
        self._avatar_backfill_task = None
        self._welcomed_guilds: set[int] = set()
        self.security = SecurityRuntime(self, self.service.config)
        raw_data_dir = getattr(self.service.config, "data_dir", None)
        data_dir = Path(raw_data_dir) if raw_data_dir is not None else Path("data")
        data_dir.mkdir(parents=True, exist_ok=True)
        self.rpg = RpgRuntime(db_path=data_dir / "rpg.sqlite3")
        self.phoney = phoney.PhoneyManager(db_path=data_dir / "phoney.sqlite3")
        self._install_view_i18n_hooks()

    def resolve_rpg_tier(self, user_id: int, guild_id: int | None = None) -> str:
        """Resuelve el tier efectivo del usuario (`free`/`basic`/`premium`/`ultra`) incluyendo perks de servidor."""
        svc = self.service
        try:
            if hasattr(svc, "effective_tier"):
                eff_tier, _ = svc.effective_tier(int(user_id), guild_id=guild_id)
                return normalize_rpg_tier(eff_tier)
            return "premium" if svc.is_premium(int(user_id)) else "free"
        except Exception:
            return "free"

    def _localize_interaction(self, interaction) -> None:
        store = getattr(getattr(self, "service", None), "store", None)
        guild_lang_fn = getattr(store, "guild_language", None)
        lang = "es"
        if callable(guild_lang_fn):
            try:
                raw = guild_lang_fn(getattr(interaction, "guild_id", None))
                if isinstance(raw, str):
                    lang = i18n_runtime.normalize_lang(raw)
            except Exception:
                lang = "es"
        i18n_runtime.wrap_interaction_for_lang(interaction, lang)

    def _install_view_i18n_hooks(self) -> None:
        conn = getattr(self, "_connection", None)
        view_store = getattr(conn, "_view_store", None)
        if view_store is None or getattr(view_store, "_null_i18n_hooked", False):
            return
        orig_dispatch_view = view_store.dispatch_view
        orig_dispatch_modal = view_store.dispatch_modal

        def _wrapped_dispatch_view(component_type, custom_id, interaction):
            self._localize_interaction(interaction)
            return orig_dispatch_view(component_type, custom_id, interaction)

        def _wrapped_dispatch_modal(custom_id, interaction, components, resolved):
            self._localize_interaction(interaction)
            return orig_dispatch_modal(custom_id, interaction, components, resolved)

        view_store.dispatch_view = _wrapped_dispatch_view
        view_store.dispatch_modal = _wrapped_dispatch_modal
        view_store._null_i18n_hooked = True

    async def on_interaction(self, interaction):
        itype = getattr(interaction, "type", None)
        if itype in (
            discord.InteractionType.component,
            discord.InteractionType.modal_submit,
        ):
            self._localize_interaction(interaction)
        user = getattr(interaction, "user", None)
        if user is not None and not getattr(user, "bot", False):
            try:
                member = user if getattr(user, "guild", None) is not None else None
                info_snipe.track_user_snapshot(self.service.store, user, member=member)
            except Exception:
                log.debug("interaction_user_snapshot_error", exc_info=True)

    async def setup_hook(self):
        await self.service.catalog.refresh()
        self.icons = await load_icons(self)
        self.add_dynamic_items(DeleteResponseButton, CreateThreadButton)
        self.add_view(ai_tools.ImageActionView(self.service, 0, None))
        self.add_view(ai_tools.VideoActionView(0, None))
        self.security.register_persistent_views(self)
        await self.rpg.start()
        from .rpg.pet_play_commands import ExploreClaimView

        self.add_view(ExploreClaimView(self.rpg, 0))
        phoney.register_phoney_dynamic_items(self)
        register(self, include_admin=not bool(self.service.config.admin_token))
        await self.tree.set_translator(i18n_runtime.NullCommandTranslator())
        synced = await synchronize_commands(self)
        await phoney.clear_phoney_staging_guilds(self)
        if isinstance(synced, (list, tuple)):
            self.command_ids = {
                c.name: int(c.id) for c in synced if getattr(c, "id", None)
            }
        self.catalog_task = asyncio.create_task(self.service.catalog.refresh_loop())
        log.info(
            "commands_registered global=%s installs=guild,user contexts=0,1,2 models=%s icons=%s command_ids=%s",
            len(self.tree.get_commands()),
            len(self.service.catalog.models),
            len(self.icons),
            len(self.command_ids),
        )

    def presence_slides(self) -> list[tuple[str, int]]:
        """Devuelve lista de (texto, duracion_segundos): web 5 min, resto 2 min."""
        tokens, users = self.service.store.presence_stats()
        slides: list[tuple[str, int]] = [
            ("www.echocore.dev/null", 300),
            (f"{tokens:,} tokens · {users:,} users", 120),
        ]
        media_fn = getattr(self.service.store, "presence_media_stats", None)
        if callable(media_fn):
            try:
                m = media_fn()
                slides.append(
                    (f"{int(m['images']):,} imgs · {int(m['videos']):,} videos · {int(m['gifs']):,} gifs", 120)
                )
                audio_min = round(float(m["audio_seconds"]) / 60.0, 1)
                audio_lbl = f"{audio_min:.1f}m" if audio_min >= 0.1 else f"{int(round(float(m['audio_seconds'])))}s"
                servers = len(getattr(self, "guilds", None) or ())
                slides.append(
                    (f"{servers:,} servers · {audio_lbl} audio · {int(m['agents']):,} agents", 120)
                )
            except Exception:
                pass
        return slides

    def presence_texts(self) -> list[str]:
        return [text for text, _ in self.presence_slides()]

    def presence_text(self) -> str:
        slides = self.presence_slides()
        return slides[self._presence_index % len(slides)][0]

    def presence_duration(self) -> int:
        slides = self.presence_slides()
        return slides[self._presence_index % len(slides)][1]

    def presence_activities(self) -> list[discord.BaseActivity]:
        """Devuelve Watching /modelo + CustomActivity (stats rotativos)."""
        text = self.presence_text()
        return [
            discord.Activity(type=discord.ActivityType.watching, name="/modelo", state=text),
            discord.CustomActivity(name=text),
        ]

    @staticmethod
    def _clean_activity_dict(act: discord.BaseActivity) -> dict:
        if isinstance(act, discord.CustomActivity):
            return {"type": 4, "name": "Custom Status", "state": str(act.name or "")[:128]}
        d: dict = {
            "type": int(getattr(act.type, "value", act.type)),
            "name": str(getattr(act, "name", "") or "")[:128],
        }
        state = getattr(act, "state", None)
        if state:
            d["state"] = str(state)[:128]
        details = getattr(act, "details", None)
        if details:
            d["details"] = str(details)[:128]
        return d

    async def update_presence(self):
        try:
            activities = self.presence_activities()
            ws = getattr(self, "ws", None)
            if ws is not None and hasattr(ws, "send"):
                act_dicts = [self._clean_activity_dict(a) for a in activities]
                self._connection._status = "online"
                self._connection._activity = act_dicts[0]
                payload = {
                    "op": ws.PRESENCE,
                    "d": {
                        "activities": act_dicts,
                        "afk": False,
                        "since": 0.0,
                        "status": "online",
                    },
                }
                await ws.send(discord.utils._to_json(payload))
                for guild in self._connection.guilds:
                    me = guild.me
                    if me is not None:
                        me.activities = tuple(activities)
                        me.status = discord.Status.online
                log.info("presence_updated status=online activities=%s", act_dicts)
            else:
                await self.change_presence(
                    status=discord.Status.online,
                    activity=activities[0],
                )
        except Exception:
            log.warning("presence_update_failed", exc_info=True)

    async def _presence_loop(self):
        """Rota el estado del bot (www.echocore.dev/null 5 min; resto de stats cada 2 min)."""
        while not self.is_closed():
            await asyncio.sleep(self.presence_duration())
            slides = self.presence_slides()
            self._presence_index = (self._presence_index + 1) % max(1, len(slides))
            await self.update_presence()

    async def on_ready(self):
        await self.update_presence()
        log.info("discord_ready bot_id=%s guilds=%s", self.user.id, len(self.guilds))
        if AUTO_JOIN_VOICE:
            await self.join_voice()
        else:
            for vc in list(self.voice_clients or ()):
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    pass
            # Asegura desconexión en Discord gateway si quedó estado de voz pegado
            for g in self.guilds:
                me = getattr(g, "me", None)
                if getattr(getattr(me, "voice", None), "channel", None) is not None:
                    try:
                        await g.change_voice_state(channel=None)
                    except Exception:
                        pass
        tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
        for g in self.guilds:
            try:
                ranking.reconcile_guild_voice(
                    self.service.store,
                    g,
                    tz_name=tz_name,
                    guild_ok=self.service.config.guild_ok(g.id),
                )
            except Exception:
                log.debug("ranking_reconcile_failed guild=%s", g.id, exc_info=True)
        if not self._alerts_task or self._alerts_task.done():
            self._alerts_task = asyncio.create_task(self._alerts_loop())
        if not self._presence_task or self._presence_task.done():
            self._presence_task = asyncio.create_task(self._presence_loop())
        if not self._ranking_task or self._ranking_task.done():
            self._ranking_task = asyncio.create_task(self._ranking_loop())
        if not self._community_task or self._community_task.done():
            self._community_task = asyncio.create_task(self._community_loop())
        if not self._security_task or self._security_task.done():
            self._security_task = asyncio.create_task(self._security_loop())
        if not self._rpg_notify_task or self._rpg_notify_task.done():
            self._rpg_notify_task = asyncio.create_task(self._rpg_explore_notify_loop())
        if self._avatar_backfill_task is None:
            self._avatar_backfill_task = asyncio.create_task(
                info_snipe.backfill_avatar_cache(self.service.store, max_rows=500)
            )

    async def _security_loop(self):
        """Ejecuta tareas periódicas de seguridad (expiración de ataques/raids y caché) cada 15 s."""
        while not self.is_closed():
            await asyncio.sleep(15)
            try:
                await self.security.background_tick()
            except Exception:
                log.warning("security_loop_error", exc_info=True)

    async def _rpg_explore_notify_loop(self):
        """Avisa automáticamente por MD (o canal de origen si MD cerrado) al terminar exploraciones."""
        while not self.is_closed():
            await asyncio.sleep(15)
            try:
                await self._dispatch_due_rpg_explorations()
            except Exception:
                log.warning("rpg_explore_notify_loop_error", exc_info=True)

    async def _dispatch_due_rpg_explorations(self) -> int:
        rpg = getattr(self, "rpg", None)
        if rpg is None:
            return 0
        due = rpg.pop_due_exploration_notifications()
        if not due:
            return 0
        from .rpg.pet_play_commands import ExploreClaimView

        sent = 0
        for item in due:
            uid = int(item["user_id"])
            ch_id = int(item.get("notify_channel_id") or 0)
            pet_name = str(item.get("pet_name") or "tu mascota")
            zone_name = str(item.get("zone_name") or item["zone_id"])
            embed = card(
                f"Exploración completada — {zone_name}",
                f"**{pet_name}** regresó de **{zone_name}** con recompensas listas.\n"
                "Pulsa **Recoger recompensa** o usa `/pet explore` para reclamar tu botín.",
            )
            exp_id = int(item.get("exploration_id") or 0) or None
            view = ExploreClaimView(rpg, uid, exploration_id=exp_id)

            delivered = False
            try:
                user = self.get_user(uid)
                if user is None:
                    user = await self.fetch_user(uid)
                if user is not None:
                    await user.send(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
                    delivered = True
            except (discord.Forbidden, discord.HTTPException):
                delivered = False
            except Exception:
                delivered = False

            if not delivered and ch_id > 0:
                try:
                    ch = self.get_channel(ch_id)
                    if ch is None:
                        ch = await self.fetch_channel(ch_id)
                    if ch is not None and callable(getattr(ch, "send", None)):
                        await ch.send(
                            content=f"<@{uid}>",
                            embed=embed,
                            view=view,
                            allowed_mentions=discord.AllowedMentions(
                                users=True, roles=False, everyone=False
                            ),
                        )
                        delivered = True
                except (discord.Forbidden, discord.HTTPException):
                    pass
                except Exception:
                    pass

            if delivered:
                sent += 1
        return sent

    async def _community_loop(self):
        """Comprueba recordatorios personales y avisos de bump cada 25 segundos."""
        while not self.is_closed():
            await asyncio.sleep(25)
            try:
                await community.community_background_tick(self)
            except Exception:
                log.warning("community_loop_error", exc_info=True)
            try:
                await phoney.phoney_background_tick(self)
            except Exception:
                log.warning("phoney_loop_error", exc_info=True)

    async def _ranking_loop(self):
        """Actualiza paneles en vivo cada 2 min, guarda voz cada 5 min y publica rankings programados."""
        ticks = 0
        while not self.is_closed():
            await asyncio.sleep(60)
            ticks += 1
            tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
            if ticks % 2 == 0:
                try:
                    await ranking.update_live_rankings(self)
                except Exception:
                    log.warning("ranking_live_update_error", exc_info=True)
                try:
                    await ranking.sync_all_ranking_roles(self)
                except Exception:
                    log.warning("ranking_roles_sync_error", exc_info=True)
                try:
                    await ranking.update_live_bump_rankings(self)
                except Exception:
                    log.warning("bump_ranking_live_update_error", exc_info=True)
                try:
                    await ranking.sync_all_bump_ranking_roles(self)
                except Exception:
                    log.warning("bump_ranking_roles_sync_error", exc_info=True)
            if ticks % 5 == 0:
                try:
                    ranking.checkpoint_all_voice(self.service.store, self.guilds, tz_name=tz_name)
                except Exception:
                    log.warning("ranking_voice_checkpoint_error", exc_info=True)
            try:
                await ranking.publish_due_rankings(self)
            except Exception:
                log.warning("ranking_publish_loop_error", exc_info=True)
            try:
                await ranking.publish_due_bump_rankings(self)
            except Exception:
                log.warning("bump_ranking_publish_loop_error", exc_info=True)

    async def _alerts_loop(self):
        """Comprueba alertas [PREMIUM] cada 5 minutos (cripto, stocks y resúmenes de noticias)."""
        while not self.is_closed():
            await asyncio.sleep(300)
            try:
                await self.check_alerts_once()
            except Exception:
                log.warning("alerts_loop_error", exc_info=True)

    async def _send_personal_alert(self, alert: dict, *, content: str | None = None, embed=None) -> bool:
        """Envía alertas personales (cripto, stock, tema) por DM privado; fallback al canal solo si el DM falla."""
        uid = int(alert["user_id"])
        user = self.get_user(uid) if hasattr(self, "get_user") else None
        if user is None and hasattr(self, "fetch_user"):
            try:
                user = await self.fetch_user(uid)
            except Exception:
                user = None
        if user is not None and hasattr(user, "send"):
            try:
                await user.send(
                    content=content,
                    embed=embed,
                    allowed_mentions=NO_MENTIONS,
                )
                return True
            except Exception:
                pass
        # Fallback al canal original si el usuario tiene los DMs cerrados
        cid = int(alert.get("channel_id") or 0)
        ch = self.get_channel(cid) if cid else None
        if ch is None and cid:
            try:
                ch = await self.fetch_channel(cid)
            except Exception:
                ch = None
        if ch is not None and hasattr(ch, "send"):
            try:
                fallback_content = f"<@{uid}>" if content is None else content
                await ch.send(
                    content=fallback_content,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
                return True
            except Exception:
                pass
        return False

    async def _send_feed_alert(self, alert: dict, *, embed) -> bool:
        """Envía alertas RSS / Social al canal de servidor configurado o por DM privado."""
        delivery = str(alert.get("delivery") or "dm").lower()
        cid = int(alert.get("channel_id") or 0)
        role_id = int(alert.get("mention_role_id") or 0)
        if delivery == "channel" and cid:
            ch = self.get_channel(cid)
            if ch is None:
                try:
                    ch = await self.fetch_channel(cid)
                except Exception:
                    ch = None
            if ch is not None and hasattr(ch, "send"):
                content = f"<@&{role_id}>" if role_id else None
                mentions = (
                    discord.AllowedMentions(roles=[discord.Object(id=role_id)])
                    if role_id
                    else NO_MENTIONS
                )
                try:
                    await ch.send(content=content, embed=embed, allowed_mentions=mentions)
                    return True
                except Exception:
                    return False
            return False
        return await self._send_personal_alert(alert, embed=embed)

    async def check_alerts_once(self):
        now = int(time.time())
        for alert in self.service.store.active_alerts():
            uid = alert["user_id"]
            if self.service.store.user(uid).get("banned"):
                continue
            has_paid_fn = hasattr(self.service, "is_paid")
            paid = bool(self.service.is_paid(uid) if has_paid_fn else self.service.is_premium(uid))
            alert_gid = int(alert.get("guild_id") or 0)
            if not paid and not alert_gid and alert.get("channel_id"):
                ch_tmp = self.get_channel(alert["channel_id"])
                if ch_tmp is not None:
                    alert_gid = int(
                        getattr(getattr(ch_tmp, "guild", None), "id", 0)
                        or getattr(ch_tmp, "guild_id", 0)
                        or 0
                    )
            if not paid and alert_gid:
                paid = bool(
                    self.service.is_paid(uid, guild_id=alert_gid)
                    if has_paid_fn
                    else self.service.is_premium(uid)
                )
            if not paid:
                continue

            kind = str(alert.get("kind") or "")
            if kind == "cripto":
                try:
                    sym, data = await self.service.realtime._ticker(alert["target"])
                    price = float(data["lastPrice"])
                    th = float(alert["threshold"] or 0)
                    hit = (price >= th) if alert["condition"] == "sube" else (price <= th)
                    if hit:
                        sign = ">=" if alert["condition"] == "sube" else "<="
                        sent = await self._send_personal_alert(
                            alert,
                            content=(
                                f"Alerta `#{alert['id']}`: **{sym}** llegó a "
                                f"**{price:,.4f} USDT** (objetivo {sign} {th:,.4f})."
                            ),
                        )
                        if sent:
                            self.service.store.mark_alert_triggered(alert["id"], deactivate=True)
                except Exception:
                    continue
            elif kind == "stock":
                try:
                    quote = await extras.stock_quote(alert["target"])
                    price = float(quote["price"])
                    th = float(alert["threshold"] or 0)
                    hit = (price >= th) if alert["condition"] == "sube" else (price <= th)
                    if hit:
                        sign = ">=" if alert["condition"] == "sube" else "<="
                        cur = quote.get("currency") or "USD"
                        chg = float(quote.get("change_pct") or 0.0)
                        sent = await self._send_personal_alert(
                            alert,
                            content=(
                                f"Alerta `#{alert['id']}`: **{quote['name']} ({quote['symbol']})** llegó a "
                                f"**{price:,.2f} {cur}** ({chg:+.2f} % · objetivo {sign} {th:,.2f} {cur})."
                            ),
                        )
                        if sent:
                            self.service.store.mark_alert_triggered(alert["id"], deactivate=True)
                except Exception:
                    continue
            elif kind == "tema":
                interval = max(1, int(alert["interval_hours"] or 24)) * 3600
                if alert["last_triggered"] and (now - int(alert["last_triggered"])) < interval:
                    continue
                try:
                    found = []
                    source_label = "Google News"
                    from_gnews = True
                    try:
                        raw_news = await self.service.realtime.news(alert["target"], "dia")
                        found = _filter_alert_news(raw_news, limit=4)
                        if not found:
                            raw_week = await self.service.realtime.news(alert["target"], "semana")
                            found = _filter_alert_news(raw_week, limit=4)
                    except Exception:
                        found = []
                    if not found and self.service.tavily.available:
                        from_gnews = False
                        source_label = "Tavily News"
                        raw_tav, _ = await self.service.tavily.search(
                            alert["target"], depth="basic", max_results=6, topic="news", time_range="day"
                        )
                        found = _filter_alert_news(raw_tav, limit=4)
                    if found:
                        bullets = "\n\n".join(
                            _format_alert_item(src, from_google_news=from_gnews) for src in found[:4]
                        )
                        embed = card(
                            f"Alerta #{alert['id']} · {alert['target']}",
                            bullets,
                        )
                        embed.set_footer(
                            text=f"{source_label} · cada {alert['interval_hours']} h · /alerta borrar {alert['id']}"
                        )
                        sent = await self._send_personal_alert(alert, embed=embed)
                        if sent:
                            self.service.store.mark_alert_triggered(alert["id"], deactivate=False)
                except Exception:
                    continue
            elif kind in ("rss", "social"):
                interval_min = int(alert.get("interval_minutes") or 0) or (
                    max(1, int(alert.get("interval_hours") or 1)) * 60
                )
                interval_sec = max(5, interval_min) * 60
                if alert["last_triggered"] and (now - int(alert["last_triggered"])) < interval_sec:
                    continue
                try:
                    if kind == "rss":
                        res = await alerts_feeds.fetch_rss_feed(
                            alert["target"],
                            etag=str(alert.get("etag") or ""),
                            last_modified=str(alert.get("last_modified") or ""),
                            discover=False,
                        )
                    else:
                        plat = str(alert.get("condition") or "youtube")
                        res = await alerts_feeds.fetch_social_feed(
                            plat,
                            alert["target"],
                            resolved_target=alert["target"],
                            etag=str(alert.get("etag") or ""),
                            last_modified=str(alert.get("last_modified") or ""),
                        )
                    if res.not_modified:
                        self.service.store.update_alert_feed_state(
                            alert["id"],
                            etag=res.etag,
                            last_modified=res.last_modified,
                            triggered=True,
                        )
                        continue
                    seen = alerts_feeds.parse_seen_keys(str(alert.get("seen_keys") or "[]"))
                    seen_set = set(seen)
                    fresh = [it for it in res.items if it.key not in seen_set]
                    keywords = str(alert.get("keywords") or "")
                    if keywords:
                        fresh = alerts_feeds.filter_items_by_keywords(fresh, keywords)

                    feed_title = str(alert.get("title") or res.title or alert["target"])[:100]
                    # Enviar los más recientes (hasta 3 por ciclo) del más antiguo al más nuevo
                    to_send = list(reversed(fresh[:3]))
                    for item in to_send:
                        body_lines = []
                        if item.link:
                            body_lines.append(f"**[{item.title}]({item.link})**")
                        else:
                            body_lines.append(f"**{item.title}**")
                        if item.summary:
                            body_lines.append(item.summary)
                        emb = card(feed_title, "\n\n".join(body_lines))
                        if item.image_url:
                            emb.set_image(url=item.image_url)
                        lbl_int = f"{interval_min}m" if interval_min < 60 else f"{interval_min // 60}h"
                        emb.set_footer(
                            text=f"Alerta #{alert['id']} · {kind.upper()} · cada {lbl_int} · /alerta borrar {alert['id']}"
                        )
                        await self._send_feed_alert(alert, embed=emb)

                    new_seen = seen + [it.key for it in res.items]
                    self.service.store.update_alert_feed_state(
                        alert["id"],
                        seen_keys=alerts_feeds.dump_seen_keys(new_seen),
                        etag=res.etag,
                        last_modified=res.last_modified,
                        title=feed_title,
                        triggered=True,
                    )
                except Exception:
                    log.debug("alert_feed_poll_error id=%s kind=%s", alert.get("id"), kind, exc_info=True)
                    continue

    async def join_voice(self):
        """Mantiene la conexión de voz; se reinicia sola si la echan."""
        if self._voice_task and not self._voice_task.done():
            self._voice_task.cancel()
        self._voice_task = asyncio.create_task(self._voice_loop())

    async def _voice_loop(self):
        while not self.is_closed():
            try:
                channel = self.get_channel(VOICE_CHANNEL_ID) or await self.fetch_channel(VOICE_CHANNEL_ID)
            except discord.HTTPException:
                await asyncio.sleep(30)
                continue
            voice = self.voice_clients[0] if self.voice_clients else None
            guild = channel.guild
            me = guild.me if guild else None
            state = getattr(me, "voice", None)
            in_channel = bool(state and state.channel and state.channel.id == channel.id)
            log.debug(
                "voice_check connected=%s in_channel=%s vc=%s",
                bool(voice and voice.is_connected()), in_channel,
                getattr(getattr(voice, "channel", None), "id", None),
            )
            if voice and voice.is_connected() and in_channel:
                await asyncio.sleep(30)
                continue
            self._voice_reconnecting = True
            try:
                if voice and voice.is_connected() and not in_channel:
                    log.info("voice_state_lost channel=%s", channel.id)
                    try:
                        await voice.disconnect(force=True)
                    except Exception:
                        pass
                    voice = None
                try:
                    if voice:
                        await voice.move_to(channel)
                    else:
                        await channel.connect(self_deaf=True, reconnect=True)
                    log.info("voice_joined channel=%s", channel.id)
                except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
                    log.warning("voice_join_failed channel=%s", channel.id)
            finally:
                self._voice_reconnecting = False
            await asyncio.sleep(20)

    async def on_voice_state_update(self, member, before, after):
        if not self.user:
            return
        vl = getattr(self, "voice_live", None)
        if vl is not None:
            try:
                await vl.on_voice_state_update(member, before, after)
            except Exception:
                log.debug("voice_live_state_update_error", exc_info=True)
        if member.id != self.user.id:
            if not getattr(member, "bot", False):
                gid = getattr(getattr(member, "guild", None), "id", None)
                try:
                    ranking.handle_voice_state(
                        self.service.store,
                        member,
                        before,
                        after,
                        tz_name=getattr(self.service.config, "timezone", "Europe/Madrid"),
                        guild_ok=self.service.config.guild_ok(gid),
                    )
                except Exception:
                    log.debug("ranking_voice_track_error", exc_info=True)
            try:
                await mod_audit.audit_voice_update(self, member, before, after)
            except Exception:
                log.debug("audit_voice_update_error", exc_info=True)
            return
        if not AUTO_JOIN_VOICE or self._voice_reconnecting:
            return
        if after.channel is None or after.channel.id != VOICE_CHANNEL_ID:
            await self.join_voice()

    async def on_error(self, event, *args, **kwargs):
        log.exception("discord_event_error event=%s", event)

    async def _find_guild_inviter(self, guild):
        """Intenta localizar a quien invitó al bot vía audit log (`bot_add`), con fallback al dueño."""
        me = getattr(guild, "me", None)
        bot_id = getattr(self.user, "id", None) or getattr(me, "id", None)
        can_audit = bool(
            me is not None
            and getattr(getattr(me, "guild_permissions", None), "view_audit_log", False)
        )
        audit_fn = getattr(guild, "audit_logs", None)
        if can_audit and callable(audit_fn):
            try:
                async for entry in audit_fn(limit=5, action=discord.AuditLogAction.bot_add):
                    target = getattr(entry, "target", None)
                    inviter = getattr(entry, "user", None)
                    if inviter is not None and (
                        bot_id is None or getattr(target, "id", None) == bot_id
                    ):
                        return inviter
            except (discord.Forbidden, discord.HTTPException):
                pass
            except Exception:
                log.debug("guild_join_audit_lookup_failed guild=%s", getattr(guild, "id", None))
        return None

    @staticmethod
    def _pick_guild_welcome_channel(guild):
        """Elige el mejor canal de texto escribible para enviar la bienvenida inicial del bot."""
        me = getattr(guild, "me", None)

        def _can_send(ch, *, require_attach: bool = True) -> bool:
            if ch is None:
                return False
            if me is None or not callable(getattr(ch, "permissions_for", None)):
                return callable(getattr(ch, "send", None))
            perms = ch.permissions_for(me)
            if not getattr(perms, "view_channel", True):
                return False
            if require_attach and not getattr(perms, "attach_files", True):
                return False
            return bool(getattr(perms, "send_messages", False) and getattr(perms, "embed_links", False))

        sys_ch = getattr(guild, "system_channel", None)
        text_channels = list(getattr(guild, "text_channels", None) or ())
        preferred_tokens = ("general", "chat", "bienvenida", "welcome", "bot", "comandos", "commands")
        for require_attach in (True, False):
            if _can_send(sys_ch, require_attach=require_attach):
                return sys_ch
            for tok in preferred_tokens:
                for ch in text_channels:
                    if tok in str(getattr(ch, "name", "") or "").lower() and _can_send(
                        ch, require_attach=require_attach
                    ):
                        return ch
            for ch in text_channels:
                if _can_send(ch, require_attach=require_attach):
                    return ch
        return None

    async def on_guild_remove(self, guild):
        gid = getattr(guild, "id", None)
        if gid:
            self._welcomed_guilds.discard(int(gid))

    async def _notify_guild_join_channel(self, guild, *, inviter=None, owner=None) -> None:
        """Envía aviso al canal de actividad (si GUILD_JOIN_ALERT_CHANNEL_ID está configurado) cuando añaden el bot a un servidor."""
        cid = int(GUILD_JOIN_ALERT_CHANNEL_ID or 0)
        if not cid:
            return
        alert_ch = self.get_channel(cid)
        if alert_ch is None:
            http = getattr(self, "http", None)
            if getattr(http, "token", None):
                try:
                    alert_ch = await self.fetch_channel(cid)
                except Exception:
                    alert_ch = None
        if alert_ch is None or not callable(getattr(alert_ch, "send", None)):
            return
        gname = str(getattr(guild, "name", None) or "Servidor sin nombre")
        gid = int(getattr(guild, "id", 0) or 0)
        mcount = getattr(guild, "member_count", None)
        lines = [
            f"**Servidor:** {gname}",
            f"**ID:** `{gid}`",
        ]
        if mcount is not None:
            lines.append(f"**Miembros:** {int(mcount):,}")
        owner_id = getattr(owner, "id", None) or getattr(guild, "owner_id", None)
        if owner is not None:
            lines.append(f"**Dueño:** {owner} (`{owner_id}`)")
        elif owner_id:
            lines.append(f"**Dueño ID:** `{owner_id}`")
        if inviter is not None:
            lines.append(f"**Invitado por:** {inviter} (`{getattr(inviter, 'id', 0)}`)")
        try:
            total_guilds = len(getattr(self, "guilds", ()) or ())
            if total_guilds:
                lines.append(f"**Total servidores:** {total_guilds}")
        except Exception:
            pass
        embed = card("Nuevo servidor añadido", "\n".join(lines))
        embed.timestamp = datetime.now(timezone.utc)
        icon = getattr(guild, "icon", None)
        if getattr(icon, "url", None):
            embed.set_thumbnail(url=str(icon.url))
        try:
            await alert_ch.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except Exception:
            log.warning("guild_join_alert_send_failed guild=%s channel=%s", gid, cid, exc_info=True)

    async def on_guild_join(self, guild):
        """Al entrar a un servidor nuevo, avisa en #ssss y envía saludo + guía principal por DM y en un canal."""
        gid = getattr(guild, "id", None)
        if not gid:
            return
        if int(gid) in self._welcomed_guilds:
            return
        self._welcomed_guilds.add(int(gid))

        lang = self.service.store.guild_language(gid)
        prefix = self.service.store.guild_prefix(gid)

        # 1) DM al usuario que invitó al bot o al dueño del servidor
        recipients = []
        inviter = await self._find_guild_inviter(guild)
        if inviter is not None and not getattr(inviter, "bot", False):
            recipients.append(inviter)
        owner = getattr(guild, "owner", None)
        if owner is None and getattr(guild, "owner_id", None):
            try:
                owner = await self.fetch_user(int(guild.owner_id))
            except Exception:
                owner = None
        if owner is not None and not getattr(owner, "bot", False):
            if all(getattr(r, "id", None) != getattr(owner, "id", None) for r in recipients):
                recipients.append(owner)

        # 0) Aviso opcional en canal de actividad
        await self._notify_guild_join_channel(guild, inviter=inviter, owner=owner)

        media_enabled = self.service.store.is_guild_media_enabled(int(gid))
        for target_user in recipients:
            if not callable(getattr(target_user, "send", None)):
                continue
            dm_view, dm_file = help_ui.build_guild_welcome_layout(
                self, guild, lang=lang, prefix=prefix, for_dm=True
            )
            try:
                kw = {
                    "view": dm_view,
                    "allowed_mentions": NO_MENTIONS,
                }
                if dm_file is not None:
                    kw["file"] = dm_file
                sent_dm = await target_user.send(**kw)
                dm_view.message = sent_dm
                if not media_enabled:
                    notice_content, notice_embed, notice_view = help_ui.build_guild_media_activation_dm(
                        getattr(guild, "name", "") or f"Servidor {gid}",
                        int(gid),
                        lang=lang,
                    )
                    await target_user.send(
                        content=notice_content,
                        embed=notice_embed,
                        view=notice_view,
                        allowed_mentions=NO_MENTIONS,
                    )
            except (discord.Forbidden, discord.HTTPException):
                continue
            except Exception:
                log.debug("guild_join_dm_error guild=%s user=%s", gid, getattr(target_user, "id", None))
                continue
            finally:
                if dm_file is not None:
                    dm_file.close()

        # 2) Mensaje de bienvenida en un canal de texto del servidor
        ch = self._pick_guild_welcome_channel(guild)
        if ch is not None and callable(getattr(ch, "send", None)):
            ch_view, ch_file = help_ui.build_guild_welcome_layout(
                self, guild, lang=lang, prefix=prefix, for_dm=False
            )
            try:
                kw = {
                    "view": ch_view,
                    "allowed_mentions": NO_MENTIONS,
                }
                if ch_file is not None:
                    kw["file"] = ch_file
                sent_ch = await ch.send(**kw)
                ch_view.message = sent_ch
            except (discord.Forbidden, discord.HTTPException):
                log.debug("guild_join_channel_send_failed guild=%s channel=%s", gid, getattr(ch, "id", None))
            except Exception:
                log.warning("guild_join_channel_error guild=%s", gid, exc_info=True)
            finally:
                if ch_file is not None:
                    ch_file.close()

    async def on_member_join(self, member):
        guild = getattr(member, "guild", None)
        if guild is not None:
            try:
                await mod_audit.audit_member_join(self, member)
            except Exception:
                log.debug("audit_member_join_error", exc_info=True)
            try:
                await self.security.on_member_join(member)
            except Exception:
                log.debug("security_member_join_error", exc_info=True)
        if not self.user or getattr(member, "bot", False):
            return
        try:
            info_snipe.track_user_snapshot(self.service.store, member, member=member)
        except Exception:
            log.debug("member_join_snapshot_error", exc_info=True)
        if guild is None:
            return
        if not self.service.config.guild_ok(guild.id):
            return
        try:
            await roleplay.send_welcome_for_member(self, member, is_test=False)
        except Exception:
            log.warning("welcome_member_join_error guild=%s", guild.id, exc_info=True)

    async def on_member_remove(self, member):
        try:
            await mod_audit.audit_member_remove(self, member)
        except Exception:
            log.debug("audit_member_remove_error", exc_info=True)
        try:
            await self.security.on_member_remove(member)
        except Exception:
            log.debug("security_member_remove_error", exc_info=True)

    async def on_member_ban(self, guild, user):
        try:
            await mod_audit.audit_member_ban(self, guild, user)
        except Exception:
            log.debug("audit_member_ban_error", exc_info=True)
        try:
            await self.security.on_member_ban(guild, user)
        except Exception:
            log.debug("security_member_ban_error", exc_info=True)

    async def on_member_unban(self, guild, user):
        try:
            await mod_audit.audit_member_unban(self, guild, user)
        except Exception:
            log.debug("audit_member_unban_error", exc_info=True)

    async def on_bulk_message_delete(self, messages):
        try:
            await mod_audit.audit_bulk_delete(self, messages)
        except Exception:
            log.debug("audit_bulk_delete_error", exc_info=True)

    async def on_guild_channel_create(self, channel):
        try:
            await mod_audit.audit_channel_create(self, channel)
        except Exception:
            log.debug("audit_channel_create_error", exc_info=True)
        try:
            await self.security.on_guild_channel_create(channel)
        except Exception:
            log.debug("security_channel_create_error", exc_info=True)

    async def on_guild_channel_delete(self, channel):
        try:
            await mod_audit.audit_channel_delete(self, channel)
        except Exception:
            log.debug("audit_channel_delete_error", exc_info=True)
        try:
            await self.security.on_guild_channel_delete(channel)
        except Exception:
            log.debug("security_channel_delete_error", exc_info=True)
        try:
            mimic_mgr = getattr(self, "mimic", None)
            if mimic_mgr is not None and callable(getattr(mimic_mgr, "on_guild_channel_delete", None)):
                mimic_mgr.on_guild_channel_delete(channel)
        except Exception:
            log.debug("mimic_channel_delete_error", exc_info=True)

    async def on_guild_channel_update(self, before, after):
        try:
            await mod_audit.audit_channel_update(self, before, after)
        except Exception:
            log.debug("audit_channel_update_error", exc_info=True)
        try:
            await self.security.on_guild_channel_update(before, after)
        except Exception:
            log.debug("security_channel_update_error", exc_info=True)

    async def on_guild_role_create(self, role):
        try:
            await mod_audit.audit_role_create(self, role)
        except Exception:
            log.debug("audit_role_create_error", exc_info=True)
        try:
            await self.security.on_guild_role_create(role)
        except Exception:
            log.debug("security_role_create_error", exc_info=True)

    async def on_guild_role_delete(self, role):
        try:
            await mod_audit.audit_role_delete(self, role)
        except Exception:
            log.debug("audit_role_delete_error", exc_info=True)
        try:
            await self.security.on_guild_role_delete(role)
        except Exception:
            log.debug("security_role_delete_error", exc_info=True)

    async def on_guild_role_update(self, before, after):
        try:
            await mod_audit.audit_role_update(self, before, after)
        except Exception:
            log.debug("audit_role_update_error", exc_info=True)
        try:
            await self.security.on_guild_role_update(before, after)
        except Exception:
            log.debug("security_role_update_error", exc_info=True)

    async def on_guild_integrations_update(self, guild):
        try:
            await self.security.on_guild_integrations_update(guild)
        except Exception:
            log.debug("security_integrations_update_error", exc_info=True)

    async def on_guild_update(self, before, after):
        try:
            await self.security.on_guild_update(before, after)
        except Exception:
            log.debug("security_guild_update_error", exc_info=True)

    async def on_webhooks_update(self, channel):
        try:
            await self.security.on_webhooks_update(channel)
        except Exception:
            log.debug("security_webhooks_update_error", exc_info=True)

    async def on_guild_emojis_update(self, guild, before, after):
        try:
            await self.security.on_guild_emojis_update(guild, before, after)
        except Exception:
            log.debug("security_guild_emojis_update_error", exc_info=True)

    async def on_guild_stickers_update(self, guild, before, after):
        try:
            await self.security.on_guild_stickers_update(guild, before, after)
        except Exception:
            log.debug("security_guild_stickers_update_error", exc_info=True)

    async def budget_notice(self):
        if self.service.store.warn_once():
            try:
                user = await self.fetch_user(self.service.config.owner_id)
                await user.send(
                    embed=card(
                        "Presupuesto al 80 %",
                        f"Presupuesto mensual: ${self.service.config.budget}. Consulta /perfil.",
                    ),
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                log.warning("budget_notice_delivery_failed")

    async def on_message_delete(self, message):
        try:
            if mod_audit.is_automod_deleted(self, getattr(message, "id", 0)):
                return
        except Exception:
            log.debug("automod_deleted_check_error", exc_info=True)
        try:
            info_snipe.record_deleted_message(message)
        except Exception:
            log.debug("snipe_delete_track_error", exc_info=True)
        try:
            await mod_audit.audit_message_delete(self, message)
        except Exception:
            log.debug("audit_message_delete_error", exc_info=True)

    async def on_message_edit(self, before, after):
        try:
            info_snipe.record_edited_message(before, after)
        except Exception:
            log.debug("snipe_edit_track_error", exc_info=True)
        try:
            await mod_audit.audit_message_edit(self, before, after)
        except Exception:
            log.debug("audit_message_edit_error", exc_info=True)

    async def on_user_update(self, before, after):
        if after is None or getattr(after, "bot", False):
            return
        try:
            info_snipe.track_user_change(self.service.store, before, after)
        except Exception:
            log.debug("user_update_snapshot_error", exc_info=True)

    async def on_member_update(self, before, after):
        if after is not None and not getattr(after, "bot", False):
            try:
                info_snipe.track_user_change(
                    self.service.store,
                    before,
                    after,
                    member_before=before,
                    member_after=after,
                )
            except Exception:
                log.debug("member_update_snapshot_error", exc_info=True)
        try:
            await mod_audit.audit_member_update(self, before, after)
        except Exception:
            log.debug("audit_member_update_error", exc_info=True)
        try:
            await self.security.on_member_update(before, after)
        except Exception:
            log.debug("security_member_update_error", exc_info=True)

    def _guild_mod_on(self, guild_id, module_key: str) -> bool:
        if not guild_id:
            return True
        fn = getattr(getattr(getattr(self, "service", None), "store", None), "is_guild_module_enabled", None)
        if not callable(fn):
            return True
        try:
            return bool(fn(guild_id, module_key))
        except Exception:
            return True

    async def on_message(self, message):
        if not self.user:
            return
        if message.author.id == self.user.id:
            return
        msg_gid = getattr(getattr(message, "guild", None), "id", None)
        if message.author.bot:
            if message.guild is not None and self._guild_mod_on(msg_gid, "security"):
                try:
                    if await self.security.on_bot_message(message):
                        return
                except Exception:
                    log.debug("security_bot_message_error", exc_info=True)
            if self._guild_mod_on(msg_gid, "community"):
                try:
                    await community.handle_bump_message(self, message)
                except Exception:
                    log.debug("bump_message_track_error", exc_info=True)
            return
        if message.guild is not None:
            if self._guild_mod_on(msg_gid, "mod"):
                try:
                    acted = await mod_audit.handle_automod_message(self, message)
                except Exception:
                    log.debug("automod_message_error", exc_info=True)
                    acted = False
                if acted:
                    try:
                        cfg = mod_audit.get_automod_config(self.service.store.db, message.guild.id)
                    except Exception:
                        cfg = None
                    action = str((cfg or {}).get("action") or "").strip().lower()
                    if cfg is None or action in ("borrar", "aislar_10m"):
                        return
            if self._guild_mod_on(msg_gid, "security"):
                try:
                    sec_handled = await self.security.on_message(message)
                except Exception:
                    log.debug("security_message_error", exc_info=True)
                    sec_handled = False
                if sec_handled:
                    return
        try:
            info_snipe.track_user_snapshot(
                self.service.store,
                message.author,
                member=message.author if message.guild else None,
            )
        except Exception:
            log.debug("message_user_snapshot_error", exc_info=True)
        if (message.guild is None or self.service.config.guild_ok(message.guild.id)) and self._guild_mod_on(msg_gid, "community"):
            try:
                await community.handle_afk_message(self, message)
            except Exception:
                log.debug("afk_message_error", exc_info=True)
        if message.guild is not None and self._guild_mod_on(msg_gid, "community"):
            try:
                ranking.record_message(
                    self.service.store,
                    message,
                    tz_name=getattr(self.service.config, "timezone", "Europe/Madrid"),
                    guild_ok=self.service.config.guild_ok(message.guild.id),
                )
            except Exception:
                log.debug("ranking_msg_track_error", exc_info=True)
        try:
            await self._handle_rpg_message_xp(message)
        except Exception:
            log.debug("rpg_message_xp_error", exc_info=True)
        if message.guild is not None and self._guild_mod_on(msg_gid, "community"):
            if self.service.config.guild_ok(message.guild.id):
                try:
                    if await roleplay.handle_roleplay_message(self, message):
                        return
                except Exception:
                    log.warning("roleplay_message_error channel=%s", getattr(message.channel, "id", None), exc_info=True)
        msg_type = getattr(message, "type", None)
        if msg_type is not None and msg_type not in (
            discord.MessageType.default,
            discord.MessageType.reply,
        ):
            return
        content = message.content or ""
        stripped = content.lstrip()
        # Solo responde a una mención si `@Null` es la primera palabra del mensaje
        # (evita disparar IA en `!avatar @Null` o "Mirad este bot @Null tiene IA").
        leading_mention = bool(re.match(rf"^<@!?{self.user.id}>(?:[\s,:;!?]|$)", stripped))
        replied = False
        parent = None
        if message.reference and message.reference.message_id:
            try:
                parent = await message.channel.fetch_message(message.reference.message_id)
            except (discord.HTTPException, AttributeError):
                resolved = getattr(message.reference, "resolved", None)
                parent = resolved if getattr(resolved, "author", None) is not None else None
            if parent is not None and getattr(getattr(parent, "author", None), "id", None) == self.user.id:
                replied = self._is_recent_ai_parent(parent)
        mentioned = leading_mention
        gid = getattr(message.guild, "id", None)
        prefix = self.service.store.guild_prefix(gid)
        lang = self.service.store.guild_language(gid)

        if message.guild is not None:
            try:
                if await phoney.handle_phoney_message(self, message, prefix=prefix):
                    return
            except Exception:
                log.warning("phoney_message_error channel=%s", getattr(message.channel, "id", None), exc_info=True)

        # Comandos con prefijo (por defecto `.`, configurable en `/setup`; admite `.ask` y `. ask`,
        # e ignora mayúsculas/minúsculas si el prefijo contiene letras o palabras).
        prefixed_ask_rest = None
        if len(stripped) > len(prefix) and stripped[: len(prefix)].casefold() == prefix.casefold():
            after = stripped[len(prefix) :].lstrip()
            if after and after[0].isalnum():
                parts = after.split(None, 1)
                cmd_word = parts[0].lower()
                rest = parts[1].strip() if len(parts) > 1 else ""
                # Comandos de administración del dueño (`.servers`, `.invite <id>`, `.status`).
                # Si existe `Null Admin` (`admin_token`), solo viven en el bot de administración.
                if cmd_word in ("servers", "invite", "status"):
                    if (
                        not self.service.config.admin_token
                        and self.service.config.is_admin(message.author.id)
                        and self.service.config.admin_guild_ok(gid)
                    ):
                        await self.admin_command(message, after.strip())
                    return
                if self.service.config.admin_token and cmd_word in (
                    "admin",
                    "activar",
                    "permitir",
                    "quitar",
                    "banear",
                    "desbanear",
                ):
                    return
                is_dm_check = message.guild is None
                if is_dm_check or self.service.config.guild_ok(gid):
                    canonical = i18n.resolve_prefix_command(lang, cmd_word)
                    if canonical == "ask":
                        prefixed_ask_rest = rest
                    elif canonical in self.prefix_handlers:
                        if _accepts_kwarg(self._dispatch_prefix, "reply_message"):
                            await self._dispatch_prefix(message, canonical, rest, reply_message=parent)
                        else:
                            await self._dispatch_prefix(message, canonical, rest)
                        return
                    elif await prefix_runner.dispatch_prefix_command(
                        self, message, cmd_word, rest, reply_message=parent
                    ):
                        return

        is_dm = message.guild is None
        if not is_dm and not self.service.config.guild_ok(gid):
            return
        prefixed = prefixed_ask_rest is not None

        # Si el usuario responde en un servidor a un mensaje enviado por `/mimic`, contesta en modo mimic
        # (nunca dispara mimic al responder a mensajes normales de `/ask`, `.avatar`, etc.).
        if (
            not is_dm
            and not prefixed
            and not mentioned
            and message.reference
            and message.reference.message_id
            and self._guild_mod_on(gid, "community")
        ):
            mimic_mgr = getattr(self, "mimic", None)
            ref_mid = getattr(parent, "id", None) or message.reference.message_id
            if mimic_mgr is not None and mimic_mgr.is_mimic_message(ref_mid):
                await mimic_mgr.handle_reply_to_mimic(message, parent=parent)
                return
        thread_ctx = None
        chat_thread_ctx = None
        ch_id = getattr(message.channel, "id", None)
        def _user_has_paid_tier(u_id: int) -> bool:
            if hasattr(self.service, "is_paid"):
                return bool(self.service.is_paid(u_id, guild_id=gid))
            return bool(self.service.is_premium(u_id))

        if (
            ch_id is not None
            and self.service.config.agent_enabled
            and self.service.config.is_beta(message.author.id)
        ):
            saved = self.service.store.get_agent_thread(ch_id)
            if saved and saved["user_id"] == message.author.id and _user_has_paid_tier(message.author.id):
                thread_ctx = saved
        if ch_id is not None and not thread_ctx:
            saved_chat = self.service.store.get_chat_thread(ch_id)
            if saved_chat and (
                saved_chat["user_id"] == message.author.id
                or _user_has_paid_tier(message.author.id)
            ):
                chat_thread_ctx = saved_chat
        if not (mentioned or replied or prefixed or thread_ctx or chat_thread_ctx or is_dm):
            if message.guild is not None and self._guild_mod_on(gid, "community"):
                mimic_mgr = getattr(self, "mimic", None)
                if mimic_mgr is not None:
                    asyncio.create_task(mimic_mgr.handle_guild_message(message))
            return
        if not is_dm and not self._guild_mod_on(gid, "ia"):
            if prefixed:
                try:
                    await message.reply(
                        modules.disabled_module_message("ia"),
                        allowed_mentions=NO_MENTIONS,
                        mention_author=False,
                    )
                except discord.HTTPException:
                    pass
            return
        self.service.store.touch_user(message.author.id, getattr(message.author, "name", None))
        age_fn = getattr(self.service, "account_age_denial", None)
        age_msg = age_fn(message.author, feature="ia", lang=lang) if callable(age_fn) else None
        if age_msg:
            try:
                await message.reply(age_msg, allowed_mentions=NO_MENTIONS, mention_author=False)
            except discord.HTTPException:
                pass
            return
        image_urls = collect_image_urls(message, parent, limit=imaging.MAX_IMAGES)
        text_atts = find_text_attachments(message, parent, max_files=3)
        audio_att = audio.find_audio_attachment(message)
        is_prem_txt = (
            bool(self.service.is_premium(message.author.id, guild_id=gid))
            if _accepts_kwarg(self.service.is_premium, "guild_id")
            else bool(self.service.is_premium(message.author.id))
        )
        txt_max_bytes = text_file_limit_bytes(is_prem_txt)
        if text_atts:
            for att in text_atts:
                att_size = int(getattr(att, "size", 0) or 0)
                if att_size > txt_max_bytes:
                    err_msg = text_file_too_large_msg(
                        getattr(att, "filename", "archivo.txt"),
                        att_size,
                        is_premium=is_prem_txt,
                        lang=lang,
                    )
                    try:
                        await message.reply(err_msg, allowed_mentions=NO_MENTIONS, mention_author=False)
                    except discord.HTTPException:
                        pass
                    return
        if prefixed:
            question = prefixed_ask_rest
        elif mentioned:
            question = re.sub(rf"^<@!?{self.user.id}>[,:;]?\s*", "", stripped, count=1).strip()
        else:
            question = re.sub(rf"<@!?{self.user.id}>", "", content).strip()
        if not question and image_urls and audio_att is None and not text_atts:
            question = i18n.t(lang, "describe_one_image" if len(image_urls) == 1 else "describe_many_images")
        if not question and text_atts and audio_att is None:
            question = (
                "Lee y responde al contenido del archivo adjunto."
                if lang == "es"
                else "Read and respond to the attached file content."
            )
        if not question and audio_att is None and not text_atts:
            return
        first_ask_hint = bool(self.service.store.needs_model_onboarding(message.author.id))

        est_audio_dur = 0.0
        if audio_att is not None:
            uid_a = message.author.id
            u_a = self.service.store.user(uid_a)
            if u_a.get("banned"):
                try:
                    await message.reply(
                        prompts.banned_text(u_a.get("ban_reason")),
                        allowed_mentions=NO_MENTIONS,
                        mention_author=False,
                    )
                except discord.HTTPException:
                    pass
                return
            if hasattr(self.service, "effective_tier"):
                eff_tier_a, _ = self.service.effective_tier(uid_a, guild_id=gid)
            else:
                eff_tier_a = "premium" if self.service.is_premium(uid_a) else "freemium"
            quota_tier_a = eff_tier_a if self.service.config.is_beta(uid_a) else "freemium"
            is_paid_a = _user_has_paid_tier(uid_a)
            is_adm_a = self.service.config.is_admin(uid_a)
            try:
                self.service.store.audio_check(
                    uid_a,
                    quota=self.service.config.audio_quota_for(tier=quota_tier_a),
                    hours=self.service.config.quota_hours,
                )
                est_audio_dur = audio.validate_audio_attachment(
                    audio_att,
                    max_seconds=self.service.config.audio_max_seconds_for(
                        tier=quota_tier_a, admin=is_adm_a
                    ),
                    is_premium=is_paid_a,
                )
            except (Denied, audio.AudioError) as err:
                try:
                    await message.reply(str(err), allowed_mentions=NO_MENTIONS, mention_author=False)
                except discord.HTTPException:
                    pass
                return

        msg_kind = (
            "DM"
            if is_dm
            else (
                "hilo-agent"
                if thread_ctx
                else (
                    "hilo-chat"
                    if chat_thread_ctx
                    else ("prefijo" if prefixed else ("mención" if mentioned else "respuesta"))
                )
            )
        )
        if audio_att is not None:
            msg_kind = f"{msg_kind}+audio"
        entry = None
        if audio_att is None:
            entry = await webhook.notify(
                self.service.config,
                uid=message.author.id,
                name=getattr(message.author, "name", None),
                guild_id=gid,
                channel_id=getattr(message.channel, "id", None),
                kind=msg_kind,
                prompt=question,
                store=self.service.store,
                **webhook.context_meta(
                    self.service,
                    message.author,
                    getattr(message, "guild", None),
                    getattr(message, "channel", None),
                    images=len(image_urls),
                ),
            )
        # Exactly one bot reply; progress and final answer edit this same message.
        loading = f"{self.icons.get('loading', '')} {i18n.t(lang, 'progress_received_loading')}".strip()
        cancel_view = CancelResponseView(
            message.author.id,
            lang=lang,
            admin_ids=self.service.config.admin_ids,
        )
        try:
            response = await message.reply(
                loading, view=cancel_view, allowed_mentions=NO_MENTIONS, mention_author=False
            )
        except discord.HTTPException:
            log.warning("reply_failed channel=%s", getattr(message.channel, "id", None))
            try:
                response = await message.channel.send(
                    loading, view=cancel_view, allowed_mentions=NO_MENTIONS
                )
            except discord.HTTPException:
                log.exception("send_failed channel=%s", getattr(message.channel, "id", None))
                cancel_view.stop()
                return
        cancel_view.message = response
        audio_provider_note = None
        try:
            async with ProgressDisplay(
                response.edit, self.icons, lang=lang, view=cancel_view
            ) as progress:
                async def _run_generation():
                    nonlocal question, entry, audio_provider_note
                    if audio_att is not None:
                        oa_ico = (self.icons or {}).get("openai", "")
                        tr_prefix = f"{oa_ico} " if oa_ico else ""
                        await progress.record(f"{tr_prefix}Transcribiendo nota de voz (Groq Whisper)…")
                        try:
                            raw_audio = await audio.download_audio(audio_att)
                            aud_res = await audio.transcribe(
                                raw_audio,
                                filename=getattr(audio_att, "filename", "voice-message.ogg"),
                                content_type=getattr(audio_att, "content_type", "audio/ogg") or "audio/ogg",
                                groq_key=self.service.config.groq_key,
                                google_key=self.service.config.google_key,
                                openai_key=self.service.config.openai_key,
                            )
                        except audio.AudioError as err:
                            raise Denied(str(err)) from None
                        except Exception:
                            raise Denied("No pude transcribir la nota de voz. Inténtalo de nuevo.") from None
                        self.service.store.audio_record(
                            message.author.id, aud_res.duration or est_audio_dur, aud_res.provider
                        )
                        prov_low = aud_res.provider.lower()
                        aud_icon = (
                            (self.icons or {}).get("google", "")
                            if "gemini" in prov_low or "google" in prov_low
                            else (self.icons or {}).get("openai", "")
                        )
                        audio_provider_note = f"{aud_icon} API {aud_res.provider}".strip()
                        if question:
                            question = f"{question}\n\n[Audio transcrito]: {aud_res.text}"
                        else:
                            question = aud_res.text
                        entry = await webhook.notify(
                            self.service.config,
                            uid=message.author.id,
                            name=getattr(message.author, "name", None),
                            guild_id=gid,
                            channel_id=getattr(message.channel, "id", None),
                            kind=msg_kind,
                            prompt=question,
                            store=self.service.store,
                            **webhook.context_meta(
                                self.service,
                                message.author,
                                getattr(message, "guild", None),
                                getattr(message, "channel", None),
                                images=len(image_urls),
                            ),
                        )
                    if chat_thread_ctx:
                        context = await _chat_thread_context(message, self.user.id, chat_thread_ctx)
                    else:
                        context = await reply_context(message, message.author.id, self.user.id)
                    style = self.service.store.style(message.author.id)
                    if style is None:
                        await progress.record(i18n.t(lang, "progress_reading_style"))
                        style = await memory.collect(message.channel, message.author.id, message.guild)
                        if style:
                            self.service.store.save_style(message.author.id, style)
                    seen = None
                    raws = []
                    attached_text = ""
                    if text_atts:
                        await progress.record(
                            f"Leyendo archivo adjunto ({', '.join(getattr(a, 'filename', 'archivo.txt') for a in text_atts)})…"
                        )
                        attached_text, _ = await read_text_attachments(
                            text_atts,
                            max_bytes=txt_max_bytes,
                            raise_on_too_large=True,
                            is_premium=is_prem_txt,
                            lang=lang,
                        )
                    if image_urls:
                        await progress.record(i18n.t(lang, "progress_downloading_imgs", n=len(image_urls)))
                        try:
                            raws = await imaging.download_many(image_urls, limit=imaging.MAX_IMAGES)
                        except Exception:
                            raws = []
                    if raws and (
                        self.service.config.nvidia_key
                        or self.service.config.google_key
                        or self.service.config.openrouter_key
                    ):
                        await progress.record(i18n.t(lang, "progress_vision", n=len(raws)))
                        try:
                            seen = await vision.describe(
                                raws,
                                self.service.config.nvidia_key,
                                google_key=self.service.config.google_key,
                                openrouter_key=self.service.config.openrouter_key,
                            )
                        except Exception:
                            log.warning("vision_describe_failed ctx=message", exc_info=True)
                            seen = None
                    if hasattr(self.service, "effective_tier"):
                        eff_tier_m, _ = self.service.effective_tier(message.author.id, guild_id=gid)
                    else:
                        eff_tier_m = "premium" if self.service.is_premium(message.author.id) else "freemium"
                    mem_tier_m = eff_tier_m if self.service.config.is_beta(message.author.id) else "freemium"
                    if thread_ctx:
                        mem_limit = self.service.config.memory_limit_for(tier=mem_tier_m)
                        agent_kw = {
                            "mode": thread_ctx["mode"],
                            "on_progress": progress.record,
                            "style": style,
                            "memories": self.service.store.memories(message.author.id, limit=mem_limit),
                            "guild_id": gid,
                            "vision": seen,
                            "raw_images": raws,
                            "thread_context": thread_ctx,
                        }
                        if _accepts_kwarg(self.service.agent, "lang"):
                            agent_kw["lang"] = lang
                        if _accepts_kwarg(self.service.agent, "on_stream"):
                            agent_kw["on_stream"] = progress.stream
                        ans = await self.service.agent(message.author.id, question, **agent_kw)
                        self.service.store.save_agent_thread(
                            thread_ctx["thread_id"],
                            message.author.id,
                            thread_ctx["mode"],
                            ans.text,
                            ans.sources or thread_ctx["sources"],
                            model_key=getattr(ans.model, "key", None) or thread_ctx.get("model_key"),
                        )
                        return ans
                    is_private_dm = (
                        is_dm
                        and not isinstance(message.channel, discord.GroupChannel)
                        and getattr(getattr(message.channel, "type", None), "name", "") != "group"
                    )
                    mem_limit = self.service.config.memory_limit_for(tier=mem_tier_m)
                    ans_kw = {
                        "context": context,
                        "on_progress": progress.record,
                        "style": style,
                        "memories": self.service.store.memories(message.author.id, limit=mem_limit),
                        "guild_id": gid,
                        "vision": seen,
                        "raw_images": raws,
                        "lang": lang,
                        "dm_context": is_private_dm,
                    }
                    if attached_text and _accepts_kwarg(self.service.answer, "attached_text"):
                        ans_kw["attached_text"] = attached_text
                    if _accepts_kwarg(self.service.answer, "on_stream"):
                        ans_kw["on_stream"] = progress.stream
                    ans = await self.service.answer(message.author.id, question, **ans_kw)
                    if chat_thread_ctx:
                        self.service.store.touch_chat_thread(chat_thread_ctx["thread_id"])
                    return ans

                work_task = asyncio.create_task(_run_generation())
                cancel_view.bind(work_task, progress)
                answer = await work_task

            if cancel_view.cancelled:
                await cancel_view.cleanup_message()
                return
            cancel_view.stop()
            if audio_provider_note and hasattr(answer, "notes"):
                existing_notes = list(getattr(answer, "notes", None) or [])
                if audio_provider_note not in existing_notes:
                    answer.notes = tuple([audio_provider_note] + existing_notes)
            await webhook.add_usage(
                entry,
                answer.prompt_tokens,
                answer.completion_tokens,
                answer.tokens,
                **webhook.answer_usage_meta(answer),
            )
            target = SimpleNamespace(
                user=message.author,
                guild_id=gid,
                guild=getattr(message, "guild", None),
                channel=getattr(message, "channel", None),
                edit_original_response=response.edit,
            )
            deliver_kw = {
                "icons": self.icons,
                "send_more": message.channel.send,
                "user_message": message,
                "bot_message": response,
            }
            if _accepts_kwarg(deliver, "first_model_hint"):
                deliver_kw["first_model_hint"] = first_ask_hint
            await deliver(target, answer, self.service, **deliver_kw)
            if first_ask_hint:
                self.service.store.mark_model_onboarded(message.author.id)
            await self.update_presence()
            await self.budget_notice()
        except asyncio.CancelledError:
            cancel_view.stop()
            if cancel_view.cancelled:
                log.info("ai_request_cancelled user=%s", message.author.id)
                await cancel_view.cleanup_message()
                return
            raise
        except (Denied, ProviderError) as error:
            cancel_view.stop()
            await webhook.add_error(entry, error)
            try:
                await response.edit(
                    content=str(error), embed=None, view=None, allowed_mentions=NO_MENTIONS
                )
            except discord.HTTPException:
                pass
        except Exception:
            cancel_view.stop()
            log.exception("mention_request_failed")
            try:
                await response.edit(
                    content="...la señal se cortó a mitad de la respuesta. Inténtalo de nuevo.",
                    embed=None,
                    view=None,
                    allowed_mentions=NO_MENTIONS,
                )
            except discord.HTTPException:
                pass

    async def _handle_rpg_message_xp(self, message) -> None:
        """Otorga XP de chat con ventana anti-spam de 120s, roles de nivel y tarjeta PNG de subida."""
        rpg = getattr(self, "rpg", None)
        if rpg is None:
            return
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False) or getattr(message, "webhook_id", None):
            return
        msg_type = getattr(message, "type", None)
        if msg_type is not None and msg_type not in (
            discord.MessageType.default,
            discord.MessageType.reply,
        ):
            return
        guild = getattr(message, "guild", None)
        gid = int(getattr(guild, "id", 0) or 0)
        if gid and not self.service.config.guild_ok(gid):
            return

        uid = int(author.id)
        cid = int(getattr(getattr(message, "channel", None), "id", 0) or 0)
        # Excepción: el XP global siempre sigue activo por defecto aunque el módulo `economy` esté OFF;
        # el XP de servidor, roles de nivel y tarjetas solo aplican si `economy` está ON.
        eco_module_on = self._guild_mod_on(gid, "economy") if gid else True
        res = rpg.record_chat_message(
            uid,
            gid,
            channel_id=cid,
            is_bot=bool(getattr(author, "bot", False)),
            allow_server_xp=eco_module_on,
        )
        if not res or not res.get("awarded"):
            return
        if gid and not eco_module_on:
            return

        srv_up = res.get("server_level_up")
        glb_up = res.get("global_level_up")
        granted_role_names: list[str] = []

        if srv_up and guild is not None:
            new_srv_level = int(srv_up.get("new_level", 0) or 0)
            try:
                level_roles = rpg.list_level_roles(gid)
            except Exception:
                level_roles = []
            existing_role_ids = {
                int(getattr(r, "id", 0) or 0) for r in (getattr(author, "roles", None) or ())
            }
            roles_to_add = []
            get_role = getattr(guild, "get_role", None)
            if callable(get_role):
                for lr in level_roles:
                    if int(lr.get("level", 0) or 0) <= new_srv_level:
                        rid = int(lr.get("role_id", 0) or 0)
                        if rid and rid not in existing_role_ids:
                            role_obj = get_role(rid)
                            if role_obj is not None:
                                roles_to_add.append(role_obj)
            if roles_to_add and callable(getattr(author, "add_roles", None)):
                try:
                    await author.add_roles(
                        *roles_to_add,
                        reason=f"Null RPG nivel {new_srv_level}",
                    )
                    granted_role_names = [
                        str(getattr(r, "name", "") or f"@{getattr(r, 'id', '')}")
                        for r in roles_to_add
                    ]
                except (discord.Forbidden, discord.HTTPException):
                    log.debug("rpg_level_role_grant_failed guild=%s user=%s", gid, uid)

        if guild is not None and (srv_up or glb_up):
            try:
                settings = rpg.get_guild_settings(gid)
            except Exception:
                settings = {}
            if settings.get("levelup_card_enabled"):
                await self._send_rpg_levelup_card(
                    message,
                    guild=guild,
                    settings=settings,
                    server_level_up=srv_up,
                    global_level_up=glb_up,
                    granted_role_names=granted_role_names,
                )

    async def _send_rpg_levelup_card(
        self,
        message,
        *,
        guild,
        settings: dict,
        server_level_up: dict | None,
        global_level_up: dict | None,
        granted_role_names: list[str],
    ) -> None:
        author = message.author
        gid = int(getattr(guild, "id", 0) or 0)
        uid = int(author.id)
        lang = i18n.normalize_lang(self.service.store.guild_language(gid))

        if server_level_up:
            scope = "server"
            old_lv = int(server_level_up.get("old_level", 1) or 1)
            new_lv = int(server_level_up.get("new_level", old_lv + 1) or (old_lv + 1))
            reward_text = (
                f"Global Nv.{int(global_level_up['new_level'])}"
                if global_level_up
                else ""
            )
        else:
            scope = "global"
            old_lv = int((global_level_up or {}).get("old_level", 1) or 1)
            new_lv = int((global_level_up or {}).get("new_level", old_lv + 1) or (old_lv + 1))
            reward_text = ""

        equipped_bg = "bg_default"
        accent_hex: str | None = None
        dark_mode = False
        try:
            guser = self.rpg.storage.get_global_user(uid)
            if guser:
                if guser.get("equipped_bg"):
                    equipped_bg = str(guser["equipped_bg"])
                raw_acc = str(guser.get("card_accent_hex") or "").strip()
                if raw_acc:
                    accent_hex = raw_acc
                dark_mode = bool(guser.get("card_dark_mode", False))
        except Exception:
            pass

        avatar_bytes = None
        disp_av = getattr(author, "display_avatar", None)
        if disp_av is not None and callable(getattr(disp_av, "read", None)):
            try:
                avatar_bytes = await disp_av.read()
            except Exception:
                avatar_bytes = None

        png_bytes = await asyncio.to_thread(
            render_levelup_card,
            username=str(getattr(author, "name", "") or uid),
            display_name=str(getattr(author, "display_name", "") or getattr(author, "name", "") or uid),
            avatar_bytes=avatar_bytes,
            old_level=old_lv,
            new_level=new_lv,
            scope=scope,
            server_name=str(getattr(guild, "name", "") or ""),
            reward_role=", ".join(granted_role_names),
            reward_text=reward_text,
            equipped_bg=equipped_bg,
            accent_hex=accent_hex,
            dark_mode=dark_mode,
            lang=lang,
        )

        target_ch = None
        lvl_ch_id = settings.get("levelup_channel_id")
        if lvl_ch_id:
            try:
                cid = int(lvl_ch_id)
                get_g_ch = getattr(guild, "get_channel", None)
                target_ch = get_g_ch(cid) if callable(get_g_ch) else None
                if target_ch is None and callable(getattr(self, "get_channel", None)):
                    target_ch = self.get_channel(cid)
            except Exception:
                target_ch = None
        if target_ch is None or not callable(getattr(target_ch, "send", None)):
            target_ch = getattr(message, "channel", None)
        if target_ch is None or not callable(getattr(target_ch, "send", None)):
            return

        card_file = discord.File(io.BytesIO(png_bytes), filename="levelup.png")
        try:
            await target_ch.send(file=card_file, allowed_mentions=NO_MENTIONS)
        except (discord.Forbidden, discord.HTTPException):
            log.debug("rpg_levelup_card_send_failed guild=%s channel=%s", gid, getattr(target_ch, "id", None))
        finally:
            card_file.close()

    def _is_recent_ai_parent(self, parent) -> bool:
        """True solo si `parent` es una respuesta de IA de este bot enviada hace <= 10 minutos."""
        if parent is None or not self.user:
            return False
        if getattr(getattr(parent, "author", None), "id", None) != self.user.id:
            return False
        parent_id = getattr(parent, "id", None)
        rec_ts = None
        getter = getattr(getattr(self.service, "store", None), "get_ai_message_ts", None)
        if callable(getter) and parent_id:
            try:
                rec_ts = getter(parent_id)
            except Exception:
                rec_ts = None
        is_ai = rec_ts is not None
        if not is_ai:
            # Compatibilidad con mensajes de IA enviados justo antes de un reinicio:
            # nunca coincide con embeds ni comandos utilitarios (.avatar, /help, /serverinfo, etc.).
            if not getattr(parent, "embeds", None):
                p_content = str(getattr(parent, "content", "") or "")
                if _AI_FOOTER_FALLBACK_RE.search(p_content):
                    is_ai = True
        if not is_ai:
            return False
        parent_ts = None
        created_at = getattr(parent, "created_at", None)
        if created_at is not None and callable(getattr(created_at, "timestamp", None)):
            try:
                parent_ts = float(created_at.timestamp())
            except Exception:
                parent_ts = None
        if parent_ts is None and rec_ts is not None:
            parent_ts = float(rec_ts)
        if parent_ts is not None and (time.time() - parent_ts) > AI_REPLY_MAX_AGE_SECONDS:
            return False
        return True

    async def _dispatch_prefix(self, message, canonical: str, rest: str, *, reply_message=None):
        handler = self.prefix_handlers.get(canonical)
        if handler is None:
            return
        gid = getattr(getattr(message, "guild", None), "id", None)
        if gid:
            mod_key = modules.module_for_command(canonical)
            if mod_key and not self._guild_mod_on(gid, mod_key):
                try:
                    await message.reply(
                        modules.disabled_module_message(mod_key),
                        allowed_mentions=NO_MENTIONS,
                        mention_author=False,
                    )
                except discord.HTTPException:
                    pass
                return
        if reply_message is None:
            ref = getattr(message, "reference", None)
            if ref is not None:
                resolved = getattr(ref, "resolved", None)
                if (
                    isinstance(resolved, discord.Message)
                    or getattr(resolved, "attachments", None) is not None
                    or getattr(resolved, "author", None) is not None
                ):
                    reply_message = resolved
                elif getattr(ref, "message_id", None):
                    fetcher = getattr(getattr(message, "channel", None), "fetch_message", None)
                    if callable(fetcher):
                        try:
                            reply_message = await fetcher(ref.message_id)
                        except Exception:
                            reply_message = None
        fn = getattr(handler, "callback", handler)
        adapter = _PrefixInteraction(message, self, reply_message=reply_message)
        self._localize_interaction(adapter)
        self.service.store.touch_user(message.author.id, getattr(message.author, "name", None))
        try:
            if canonical in ("mimic", "mmc"):
                await mimic.handle_prefix_command(self, message, rest, reply_message=reply_message)
                return
            if canonical == "tono":
                parts_t = rest.strip().split(None, 1)
                first_t = parts_t[0].lower() if parts_t else ""
                style_t = parts_t[1].strip() if len(parts_t) > 1 else None
                tone_aliases = {
                    "jodedor": "jodedor",
                    "serio": "serio",
                    "serious": "serio",
                    "sérieux": "serio",
                    "serieux": "serio",
                    "amable": "amable",
                    "friendly": "amable",
                    "kind": "amable",
                    "sympa": "amable",
                    "gentil": "amable",
                    "personalizado": "personalizado",
                    "custom": "personalizado",
                    "personnalise": "personalizado",
                    "personnalisé": "personalizado",
                }
                val = tone_aliases.get(first_t)
                if val == "personalizado":
                    await fn(adapter, "personalizado", style_t)
                else:
                    await fn(adapter, val)
            elif canonical == "stream":
                arg = rest.strip().lower()
                if arg in ("activar", "on", "si", "sí", "true", "1", "enable", "activer"):
                    await fn(adapter, "activar")
                elif arg in (
                    "desactivar",
                    "off",
                    "no",
                    "false",
                    "0",
                    "disable",
                    "desactiver",
                    "désactiver",
                ):
                    await fn(adapter, "desactivar")
                else:
                    await fn(adapter, None)
            elif canonical == "setup":
                setup_rest = rest.strip()
                first_s = setup_rest.split(None, 1)
                sub_s = first_s[0].lower() if first_s else ""
                if sub_s == "uncensored":
                    await prefix_runner.dispatch_prefix_command(
                        self, message, "setup", setup_rest, reply_message=reply_message
                    )
                    return
                if sub_s == "general":
                    setup_rest = first_s[1].strip() if len(first_s) > 1 else ""
                lang_map = {
                    "es": "es", "esp": "es", "español": "es", "espanol": "es", "spanish": "es",
                    "fr": "fr", "fra": "fr", "français": "fr", "francais": "fr", "french": "fr", "frances": "fr", "francés": "fr",
                    "en": "en", "eng": "en", "english": "en", "ingles": "en", "inglés": "en",
                    "zh": "zh", "cn": "zh", "zh-cn": "zh", "zh_cn": "zh", "chino": "zh", "chinese": "zh", "中文": "zh", "汉语": "zh", "mandarin": "zh", "mandarín": "zh",
                    "ja": "ja", "jp": "ja", "jpn": "ja", "japones": "ja", "japonés": "ja", "japanese": "ja", "日本語": "ja",
                    "pt": "pt", "por": "pt", "pt-br": "pt", "pt_br": "pt", "portugues": "pt", "portugués": "pt", "português": "pt", "portuguese": "pt",
                    "de": "de", "deu": "de", "ger": "de", "aleman": "de", "alemán": "de", "german": "de", "deutsch": "de",
                }
                idioma = None
                new_prefix = None
                for tok in setup_rest.split():
                    low = tok.lower()
                    if idioma is None and low in lang_map:
                        idioma = lang_map[low]
                    elif new_prefix is None:
                        new_prefix = tok
                await fn(adapter, idioma, new_prefix)
            elif canonical == "olvida":
                await fn(adapter, False, False, None, "olvidar_todo")
            elif canonical == "memoria":
                arg = rest.strip().lower()
                if arg in ("exportar", "export", "exporter", "exportieren", "导出", "エクスポート"):
                    await fn(adapter, False, True)
                elif arg in ("compactar", "compact", "compacter"):
                    await fn(adapter, False, False, None, "compactar")
                elif arg in ("limpiar", "limpiar_dm", "clear", "reset"):
                    await fn(adapter, False, False, None, "limpiar_dm")
                elif arg in (
                    "olvidar_todo",
                    "olvida",
                    "olvidar",
                    "forget",
                    "oublie",
                    "oublier",
                    "esquecer",
                    "vergessen",
                    "borrar",
                    "wipe",
                ):
                    await fn(adapter, False, False, None, "olvidar_todo")
                elif arg in ("auto on", "activar", "on"):
                    await fn(adapter, False, False, "activar", "ver")
                elif arg in ("auto off", "desactivar", "off"):
                    await fn(adapter, False, False, "desactivar", "ver")
                else:
                    await fn(adapter)
            elif canonical == "perfil":
                tok = rest.strip().split()[0] if rest.strip() else ""
                if tok:
                    resolved_u = await prefix_runner._coerce_member_or_user(
                        tok, message, self, want_member=False
                    )
                    if resolved_u is not None:
                        await fn(adapter, resolved_u, None, False)
                    else:
                        await fn(adapter, None, tok, False)
                else:
                    await fn(adapter)
            else:
                await fn(adapter)
        except Exception:
            log.warning("prefix_command_error cmd=%s", canonical, exc_info=True)

    async def admin_command(self, message, args):
        async def say(text):
            await message.reply(text, allowed_mentions=NO_MENTIONS, mention_author=False)

        if not self.service.config.is_admin(message.author.id):
            await say("Solo el dueño.")
            return
        if not self.service.config.admin_guild_ok(getattr(message.guild, "id", None)):
            await say("Solo en el servidor de administración o en el servidor del bot.")
            return
        name, _, rest = args.partition(" ")
        name = name.lower()
        if name == "servers":
            lines = [f"{g.name} ({g.id}) · {g.member_count} miembros" for g in self.guilds]
            await say(("\n".join(lines) or "Sin servidores.")[:1900])
        elif name == "status":
            voz = self.voice_clients[0] if self.voice_clients else None
            vch = getattr(voz, "channel", None) if voz and voz.is_connected() else None
            await say(
                f"voz: {'conectado a ' + str(vch.id) if vch else 'fuera'}\n"
                f"servidores: {len(self.guilds)} · comandos: {len(self.tree.get_commands())}"
            )
        elif name == "invite":
            gid = rest.strip()
            pref = self.service.store.guild_prefix(getattr(message.guild, "id", None))
            if not gid.isdigit():
                await say(f"Uso: {pref}invite <id del servidor>")
                return
            guild = self.get_guild(int(gid))
            if not guild:
                await say("No estoy en ese servidor.")
                return
            me = getattr(guild, "me", None)
            channel = guild.system_channel
            if (
                channel is None
                or me is None
                or not channel.permissions_for(me).create_instant_invite
            ):
                channel = next(
                    (
                        c
                        for c in (getattr(guild, "text_channels", None) or ())
                        if me is not None and c.permissions_for(me).create_instant_invite
                    ),
                    None,
                )
            if channel is None:
                await say("No tengo permiso para crear invitaciones ahí.")
                return
            try:
                invite = await channel.create_invite(max_age=0, max_uses=0, reason="rx!invite")
            except discord.HTTPException:
                await say("Discord no dejó crear la invitación.")
                return
            await say(f"{guild.name}: {invite.url}")
        else:
            pref = self.service.store.guild_prefix(getattr(message.guild, "id", None))
            await say(f"Comandos: {pref}servers · {pref}invite <id>")

    async def close(self):
        vl = getattr(self, "voice_live", None)
        if vl is not None:
            try:
                await vl.shutdown_all()
            except Exception:
                pass
        if self.catalog_task:
            self.catalog_task.cancel()
            await asyncio.gather(self.catalog_task, return_exceptions=True)
        if self._voice_task:
            self._voice_task.cancel()
            await asyncio.gather(self._voice_task, return_exceptions=True)
        if self._alerts_task:
            self._alerts_task.cancel()
            await asyncio.gather(self._alerts_task, return_exceptions=True)
        if self._presence_task:
            self._presence_task.cancel()
            await asyncio.gather(self._presence_task, return_exceptions=True)
        if self._ranking_task:
            self._ranking_task.cancel()
            await asyncio.gather(self._ranking_task, return_exceptions=True)
        if self._community_task:
            self._community_task.cancel()
            await asyncio.gather(self._community_task, return_exceptions=True)
        if self._security_task:
            self._security_task.cancel()
            await asyncio.gather(self._security_task, return_exceptions=True)
        if self._rpg_notify_task:
            self._rpg_notify_task.cancel()
            await asyncio.gather(self._rpg_notify_task, return_exceptions=True)
        try:
            await self.security.close()
        except Exception:
            log.debug("security_close_failed", exc_info=True)
        rpg = getattr(self, "rpg", None)
        if rpg is not None:
            try:
                await rpg.stop()
            except Exception:
                log.debug("rpg_stop_failed", exc_info=True)
            try:
                rpg.close()
            except Exception:
                log.debug("rpg_close_failed", exc_info=True)
        phoney_mgr = getattr(self, "phoney", None)
        if phoney_mgr is not None:
            try:
                phoney_mgr.close()
            except Exception:
                log.debug("phoney_close_failed", exc_info=True)
        try:
            ranking.checkpoint_all_voice(
                self.service.store,
                self.guilds,
                tz_name=getattr(self.service.config, "timezone", "Europe/Madrid"),
                close_all=False,
            )
        except Exception:
            log.debug("ranking_close_checkpoint_failed", exc_info=True)
        await super().close()
        await self.service.close()


class AdminBot(discord.Client):
    """Bot dedicado exclusivamente a los comandos de administración (`Null Admin`)."""

    is_admin_bot = True

    def __init__(self, service, *, main_bot=None):
        intents = discord.Intents.default()
        intents.message_content = service.config.message_content
        intents.members = True
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS, max_messages=None)
        self.service = service
        self.main_bot = main_bot
        self.tree = AdminTree(self)
        self.icons = {}

    async def setup_hook(self):
        try:
            app_emojis = await self.fetch_application_emojis()
            by_name = {e.name: e for e in app_emojis}
            if "white_check" in by_name:
                self.icons["check"] = by_name["white_check"]
            elif "red_check" in by_name:
                self.icons["check"] = by_name["red_check"]
            if "vip" in by_name:
                self.icons["vip"] = by_name["vip"]
        except discord.HTTPException:
            pass
        register_admin(self)
        await synchronize_commands(self)
        log.info(
            "admin_commands_registered global=%s icons=%s",
            len(self.tree.get_commands()),
            len(self.icons),
        )

    async def on_ready(self):
        try:
            await self.change_presence(
                status=discord.Status.dnd,
                activity=discord.CustomActivity(name="Null Admin · panel privado"),
            )
        except Exception:
            pass
        log.info("admin_bot_ready bot_id=%s guilds=%s", self.user.id, len(self.guilds))

    async def on_error(self, event, *args, **kwargs):
        log.exception("admin_bot_event_error event=%s", event)

    async def on_message(self, message):
        if not self.user or message.author.id == self.user.id or message.author.bot:
            return
        if not self.service.config.is_admin(message.author.id):
            return
        stripped = (message.content or "").lstrip()
        gid = getattr(message.guild, "id", None)
        prefix = self.service.store.guild_prefix(gid)
        if not (len(stripped) > len(prefix) and stripped[: len(prefix)].casefold() == prefix.casefold()):
            return
        after = stripped[len(prefix) :].lstrip()
        if not after:
            return
        parts = after.split(None, 1)
        cmd_word = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if cmd_word in ("servers", "invite", "status"):
            await self.admin_command(message, after.strip())
        elif after[0].isalnum():
            await prefix_runner.dispatch_prefix_command(self, message, cmd_word, rest)

    async def admin_command(self, message, args):
        async def say(text):
            await message.reply(text, allowed_mentions=NO_MENTIONS, mention_author=False)

        if not self.service.config.is_admin(message.author.id):
            await say("Solo administradores de Null.")
            return
        target = self.main_bot or self
        name, _, rest = args.partition(" ")
        name = name.lower()
        if name == "servers":
            lines = [f"{g.name} ({g.id}) · {g.member_count} miembros" for g in target.guilds]
            await say(("\n".join(lines) or "Sin servidores.")[:1900])
        elif name == "status":
            voz = target.voice_clients[0] if target.voice_clients else None
            vch = getattr(voz, "channel", None) if voz and voz.is_connected() else None
            await say(
                f"voz: {'conectado a ' + str(vch.id) if vch else 'fuera'}\n"
                f"servidores Null: {len(target.guilds)} · comandos: {len(target.tree.get_commands())} · "
                f"admin comandos: {len(self.tree.get_commands())}"
            )
        elif name == "invite":
            gid = rest.strip()
            pref = self.service.store.guild_prefix(getattr(message.guild, "id", None))
            if not gid.isdigit():
                await say(f"Uso: {pref}invite <id del servidor>")
                return
            guild = target.get_guild(int(gid))
            if not guild:
                await say("Null no está en ese servidor.")
                return
            me = getattr(guild, "me", None)
            channel = guild.system_channel
            if (
                channel is None
                or me is None
                or not channel.permissions_for(me).create_instant_invite
            ):
                channel = next(
                    (
                        c
                        for c in (getattr(guild, "text_channels", None) or ())
                        if me is not None and c.permissions_for(me).create_instant_invite
                    ),
                    None,
                )
            if channel is None:
                await say("Null no tiene permiso para crear invitaciones ahí.")
                return
            try:
                invite = await channel.create_invite(max_age=0, max_uses=0, reason="Null Admin invite")
            except discord.HTTPException:
                await say("Discord no dejó crear la invitación.")
                return
            await say(f"{guild.name}: {invite.url}")
        else:
            pref = self.service.store.guild_prefix(getattr(message.guild, "id", None))
            await say(f"Comandos: {pref}servers · {pref}status · {pref}invite <id>")

    async def close(self):
        await super().close()
