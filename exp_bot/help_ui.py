"""Menú interactivo `/help` con selector por módulos y resumidor de chat IA `/resumir`.

Módulo independiente con estética minimalista (`ACCENT = 0xFFFFF1`), soporte multilingüe
(`exp_bot.i18n`) y `allowed_mentions=discord.AllowedMentions.none()`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import discord
import httpx
from discord import app_commands

from . import i18n
from .db import Denied
from .llm import strip_tool_markup
from .present import ACCENT, card, format_for_discord
from .progress import run_cancelable_work
from .prompts import banned_text

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
ZWSP = "\u200b"
PRIVACY_POLICY_URL = "https://echocore.dev/null/privacy"
COMMANDS_URL = "https://echocore.dev/null/commands"
SUPPORT_URL = "https://discord.gg/5ba26EBpCN"

# ---------------------------------------------------------------------------
# Constantes LLM rápido para /resumir
# ---------------------------------------------------------------------------
NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
NVIDIA_SUMMARY_MODELS: tuple[str, ...] = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "qwen/qwen4-35b-a3b",
)
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_SUMMARY_MODELS: tuple[str, ...] = (
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
)
GOOGLE_CHAT_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GOOGLE_SUMMARY_MODEL = "gemini-3.5-flash"

MAX_TRANSCRIPT_CHARS = 12_000
MAX_MESSAGE_CHARS = 1_000
SUMMARY_MIN_MESSAGES = 2
SUMMARY_MIN_COUNT = 10
SUMMARY_MAX_COUNT = 100
SUMMARY_DEFAULT_COUNT = 50

_EVERYONE_HERE_RE = re.compile(r"@(everyone|here)\b", re.IGNORECASE)
_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
_SLASH_CMD_RE = re.compile(r"^/[a-zA-Z0-9_-]+(?:\s|$)")


class SummaryError(Exception):
    """Error controlado y legible para el usuario en `/resumir`."""


# ---------------------------------------------------------------------------
# Definición de módulos del menú interactivo `/help` (IA y Chat primero)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class HelpModule:
    key: str
    labels: dict[str, str]
    descriptions: dict[str, str]

    def label(self, lang: str = "es") -> str:
        code = i18n.normalize_lang(lang)
        return self.labels.get(code) or self.labels["es"]

    def description(self, lang: str = "es") -> str:
        code = i18n.normalize_lang(lang)
        return self.descriptions.get(code) or self.descriptions["es"]

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)


HELP_MODULES: tuple[HelpModule, ...] = (
    HelpModule(
        key="home",
        labels={
            "es": "Inicio · Información principal",
            "en": "Home · Overview & Setup",
            "fr": "Accueil · Informations",
            "zh": "首页 · 核心概览与配置",
            "ja": "ホーム · 基本情報と設定",
            "pt": "Início · Informações principais",
            "de": "Start · Übersicht & Setup",
        },
        descriptions={
            "es": "Resumen general de Null y comandos principales de configuración",
            "en": "Null overview and essential server configuration commands",
            "fr": "Présentation de Null et commandes principales de configuration",
            "zh": "Null 总览与最重要的服务器配置命令",
            "ja": "Nullの概要と主要なサーバー設定コマンド",
            "pt": "Visão geral do Null e comandos principais de configuração",
            "de": "Null-Übersicht und wichtigste Server-Einrichtungsbefehle",
        },
    ),
    HelpModule(
        key="ia",
        labels={
            "es": "IA y Chat",
            "en": "AI & Chat",
            "fr": "IA et Chat",
            "zh": "AI 与聊天",
            "ja": "AI・チャット",
            "pt": "IA e Chat",
            "de": "KI & Chat",
        },
        descriptions={
            "es": "Chat IA, voz, modelos, tono, memoria, agente y alertas",
            "en": "AI chat, voice notes, models, tone, memory, agent & alerts",
            "fr": "Chat IA, notes vocales, modèles, ton, mémoire et agent",
            "zh": "AI 对话、语音消息、模型、语气、记忆、代理与提醒",
            "ja": "AIチャット、音声、モデル、口調、記憶、エージェント",
            "pt": "Chat IA, áudio, modelos, tom, memória, agente e alertas",
            "de": "KI-Chat, Sprachnachrichten, Modelle, Ton, Speicher & Agent",
        },
    ),
    HelpModule(
        key="ai_tools",
        labels={
            "es": "Herramientas IA",
            "en": "AI Tools",
            "fr": "Outils IA",
            "zh": "AI 工具",
            "ja": "AIツール",
            "pt": "Ferramentas IA",
            "de": "KI-Werkzeuge",
        },
        descriptions={
            "es": "Edición Gemini Image, TTS, transcripción, traducción y resumen",
            "en": "Gemini Image edit, neural TTS, transcribe, translate & summary",
            "fr": "Édition Gemini Image, TTS, transcription, traduction et résumé",
            "zh": "Gemini 图像编辑、语音合成、转写、翻译与摘要",
            "ja": "Gemini画像編集、TTS、文字起こし、翻訳、要約",
            "pt": "Edição Gemini Image, TTS, transcrição, tradução e resumo",
            "de": "Gemini-Bildbearbeitung, TTS, Transkription, Übersetzung",
        },
    ),
    HelpModule(
        key="models",
        labels={
            "es": "Modelos disponibles",
            "en": "Available Models",
            "fr": "Modèles disponibles",
            "zh": "可用模型",
            "ja": "利用可能なモデル",
            "pt": "Modelos disponíveis",
            "de": "Verfügbare Modelle",
        },
        descriptions={
            "es": "Catálogo informativo de todos los modelos IA (texto, imagen, vídeo y voz)",
            "en": "Informational list of every AI model (text, image, video & audio)",
            "fr": "Liste informative de tous les modèles IA (texte, image, vidéo et voix)",
            "zh": "机器人使用的全部 AI 模型清单（文本、图像、视频与语音）",
            "ja": "Nullが使用する全AIモデル一覧（テキスト・画像・動画・音声）",
            "pt": "Lista informativa de todos os modelos IA (texto, imagem, vídeo e voz)",
            "de": "Übersicht aller genutzten KI-Modelle (Text, Bild, Video & Audio)",
        },
    ),
    HelpModule(
        key="media",
        labels={
            "es": "Multimedia y FX",
            "en": "Media & FX",
            "fr": "Multimédia & FX",
            "zh": "多媒体与特效",
            "ja": "メディア・FX",
            "pt": "Mídia e FX",
            "de": "Medien & Effekte",
        },
        descriptions={
            "es": "Descargas, emojis/stickers, memes, edición visual, GIFs y audio",
            "en": "Downloads, emojis/stickers, memes, visual edits, GIFs & audio",
            "fr": "Téléchargements, émojis/stickers, mèmes, édition, GIFs et audio",
            "zh": "视频下载、表情/贴纸、表情包、图像编辑、GIF 与音频特效",
            "ja": "ダウンロード、絵文字/ステッカー、ミーム、画像加工、GIF・音声",
            "pt": "Downloads, emojis/figurinhas, memes, edição visual, GIFs e áudio",
            "de": "Downloads, Emojis/Sticker, Memes, Bildbearbeitung, GIFs & Audio",
        },
    ),
    HelpModule(
        key="community",
        labels={
            "es": "Comunidad y Servidor",
            "en": "Community & Server",
            "fr": "Communauté & Serveur",
            "zh": "社区与服务器",
            "ja": "コミュニティ",
            "pt": "Comunidade e Servidor",
            "de": "Community & Server",
        },
        descriptions={
            "es": "Rankings, bump, roleplay, bienvenidas, tags, recordatorios y AFK",
            "en": "Rankings, bump, roleplay, welcomes, tags, reminders & AFK",
            "fr": "Classements, bump, roleplay, bienvenues, tags, rappels et AFK",
            "zh": "排行榜、顶贴、角色扮演、欢迎语、标签、提醒与 AFK",
            "ja": "ランキング、Bump、ロールプレイ、歓迎、タグ、リマインダー",
            "pt": "Rankings, bump, roleplay, boas-vindas, tags, lembretes e AFK",
            "de": "Rankings, Bump, Roleplay, Begrüßung, Tags, Erinnerungen",
        },
    ),
    HelpModule(
        key="economy",
        labels={
            "es": "Economía, Tienda y XP",
            "en": "Economy, Shop & XP",
            "fr": "Économie, Boutique & XP",
            "zh": "经济、商店与经验",
            "ja": "経済・ショップ・XP",
            "pt": "Economia, Loja e XP",
            "de": "Wirtschaft, Shop & XP",
        },
        descriptions={
            "es": "Créditos, misiones, economía local, tienda, inventario y niveles",
            "en": "Credits, quests, local economy, shops, inventory & XP levels",
            "fr": "Crédits, quêtes, économie locale, boutiques, inventaire et XP",
            "zh": "积分、每日任务、服务器经济、商店、背包与等级排行",
            "ja": "クレジット、クエスト、サーバー経済、ショップ、インベントリ、XP",
            "pt": "Créditos, missões, economia local, lojas, inventário e níveis",
            "de": "Credits, Quests, Server-Wirtschaft, Shops, Inventar & XP-Level",
        },
    ),
    HelpModule(
        key="rpg",
        labels={
            "es": "Mascotas y Minijuegos",
            "en": "Pets & Minigames",
            "fr": "Familiers & Mini-jeux",
            "zh": "宠物与小游戏",
            "ja": "ペット・ミニゲーム",
            "pt": "Pets e Minijogos",
            "de": "Haustiere & Minispiele",
        },
        descriptions={
            "es": "Mascotas, PetDex, exploración, batallas PvP, pesca, dados y casino",
            "en": "Pets, PetDex, exploration, PvP battles, fishing, dice & casino",
            "fr": "Familiers, PetDex, exploration, combats PvP, pêche, dés et casino",
            "zh": "宠物养成、图鉴、探索、PvP 对战、钓鱼、骰子与小游戏",
            "ja": "ペット育成、図鑑、探索、PvPバトル、釣り、ダイス、カジノ",
            "pt": "Pets, PetDex, exploração, batalhas PvP, pesca, dados e cassino",
            "de": "Haustiere, PetDex, Erkundung, PvP-Kämpfe, Angeln, Würfel & Casino",
        },
    ),
    HelpModule(
        key="info",
        labels={
            "es": "Info y Snipe",
            "en": "Info & Snipe",
            "fr": "Info & Snipe",
            "zh": "信息与抓取",
            "ja": "情報・スナイプ",
            "pt": "Info e Snipe",
            "de": "Info & Snipe",
        },
        descriptions={
            "es": "Avatares, banners, fichas de usuario/servidor, historial y snipe",
            "en": "Avatars, banners, user/server info, history & snipe",
            "fr": "Avatars, bannières, infos utilisateur/serveur et snipe",
            "zh": "头像、横幅、用户/服务器信息、历史记录与消息抓取",
            "ja": "アバター、バナー、ユーザー/サーバー情報、履歴、スナイプ",
            "pt": "Avatares, banners, info de usuário/servidor, histórico e snipe",
            "de": "Avatare, Banner, Nutzer-/Server-Info, Verlauf & Snipe",
        },
    ),
    HelpModule(
        key="mod",
        labels={
            "es": "Moderación y Auditoría",
            "en": "Moderation & Audit",
            "fr": "Modération & Audit",
            "zh": "管理与审计",
            "ja": "モデレーション・監査",
            "pt": "Moderação e Auditoria",
            "de": "Moderation & Audit",
        },
        descriptions={
            "es": "Sanciones, avisos, purga, bloqueos, análisis IA y auditlog",
            "en": "Bans, kicks, timeouts, warns, purge, AI analysis & audit log",
            "fr": "Bans, kicks, exclusions, avertissements, purge et auditlog",
            "zh": "封禁、踢出、禁言、警告、清理、AI 分析与审计日志",
            "ja": "BAN・キック・タイムアウト・警告・一括削除・監査ログ",
            "pt": "Banimentos, avisos, limpeza, bloqueios, análise IA e auditlog",
            "de": "Banns, Kicks, Timeouts, Verwarnungen, Purge & Auditlog",
        },
    ),
    HelpModule(
        key="security",
        labels={
            "es": "Seguridad y Automatización",
            "en": "Security & Automation",
            "fr": "Sécurité & Automatisation",
            "zh": "安全与自动化",
            "ja": "セキュリティ・自動化",
            "pt": "Segurança e Automação",
            "de": "Sicherheit & Automatisierung",
        },
        descriptions={
            "es": "Anti-nuke, anti-raid, whitelist, filtros, verificación y roles",
            "en": "Anti-nuke, anti-raid, whitelist, filters, verification & roles",
            "fr": "Anti-nuke, anti-raid, whitelist, filtres, vérification et rôles",
            "zh": "反破坏、反突袭、白名单、过滤、验证、自动回复与身份组",
            "ja": "アンチヌーク・アンチレイド・ホワイトリスト・認証・ロール",
            "pt": "Anti-nuke, anti-raid, whitelist, filtros, verificação e cargos",
            "de": "Anti-Nuke, Anti-Raid, Whitelist, Filter, Verifizierung & Rollen",
        },
    ),
    HelpModule(
        key="system",
        labels={
            "es": "Ajustes y Sistema",
            "en": "Settings & System",
            "fr": "Paramètres & Système",
            "zh": "设置与系统",
            "ja": "設定・システム",
            "pt": "Ajustes e Sistema",
            "de": "Einstellungen & System",
        },
        descriptions={
            "es": "Idioma, prefijo, logs, latencia, estadísticas y atajos",
            "en": "Language, prefix, logs, latency, statistics & prefix shortcuts",
            "fr": "Langue, préfixe, logs, latence, statistiques et raccourcis",
            "zh": "语言、前缀、日志、延迟、统计与前缀快捷指令",
            "ja": "言語、プレフィックス、ログ、遅延、統計、ショートカット",
            "pt": "Idioma, prefixo, logs, latência, estatísticas e atalhos",
            "de": "Sprache, Präfix, Logs, Latenz, Statistiken & Kürzel",
        },
    ),
)

_HELP_MODULES_BY_KEY: dict[str, HelpModule] = {m.key: m for m in HELP_MODULES}

MODULE_ICON_KEYS: dict[str, str] = {
    "home": "help_system",
    "ia": "help_ia",
    "ai_tools": "help_ai_tools",
    "models": "help_models",
    "media": "help_media",
    "community": "help_community",
    "economy": "help_economy",
    "rpg": "help_rpg",
    "info": "help_info",
    "mod": "help_mod",
    "security": "help_security",
    "system": "help_system",
}

BANNERS_DIR: Path = Path(__file__).resolve().parent.parent / "assets" / "banners"

MODULE_BANNER_FILES: dict[str, str] = {
    "home": "firstembedbanner.png",
    "ia": "aichat.png",
    "ai_tools": "aitools.png",
    "models": "models.png",
    "media": "mediafx.png",
    "community": "community.png",
    "economy": "economy.png",
    "rpg": "rpg.png",
    "info": "info.png",
    "mod": "moderation.png",
    "security": "security.png",
    "system": "system.png",
}

MODULE_BANNER_FALLBACKS: dict[str, str] = {
    "economy": "community.png",
    "rpg": "community.png",
}


def help_banner_path(module_key: str) -> Path | None:
    """Devuelve la ruta local del banner PNG para `module_key` si existe en disco (con fallback seguro)."""
    fname = MODULE_BANNER_FILES.get(module_key) or MODULE_BANNER_FILES["home"]
    path = BANNERS_DIR / fname
    if path.is_file():
        return path
    fallback_fname = MODULE_BANNER_FALLBACKS.get(module_key)
    if fallback_fname:
        fallback_path = BANNERS_DIR / fallback_fname
        if fallback_path.is_file():
            return fallback_path
    return None


def help_banner_file(module_key: str) -> discord.File | None:
    """Construye un `discord.File` listo para adjuntar como `attachment://<fname>`."""
    path = help_banner_path(module_key)
    if path is None:
        return None
    return discord.File(path, filename=path.name)


def fmt_cmd(
    command_ids: dict[str, int] | None,
    name: str,
    sub: str | None = None,
    args: str = "",
) -> str:
    """Formatea un slash command como mención clicable `</name:id>` o fallback `` `/name` ``."""
    clean_name = str(name or "").strip().lstrip("/")
    clean_sub = str(sub).strip() if sub is not None and str(sub).strip() else None
    clean_args = str(args or "").strip()
    full = f"{clean_name} {clean_sub}" if clean_sub else clean_name

    cmd_id = 0
    if command_ids is not None and callable(getattr(command_ids, "get", None)):
        raw_id = command_ids.get(clean_name)
        if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
            cmd_id = raw_id
        elif isinstance(raw_id, str) and raw_id.isdigit() and int(raw_id) > 0:
            cmd_id = int(raw_id)

    if cmd_id > 0:
        mention = f"</{full}:{cmd_id}>"
        return f"{mention} `{clean_args}`" if clean_args else mention
    if clean_args:
        return f"`/{full} {clean_args}`"
    return f"`/{full}`"


def _resolve_module_emoji(
    icons: dict[str, Any] | None,
    module_key: str,
) -> discord.Emoji | discord.PartialEmoji | None:
    """Resuelve el emoji de aplicación de `module_key` como `Emoji`/`PartialEmoji`, o `None`."""
    if not icons or not callable(getattr(icons, "get", None)):
        return None
    emoji_key = MODULE_ICON_KEYS.get(module_key)
    if not emoji_key:
        return None
    raw = icons.get(emoji_key)
    if raw is None:
        return None
    if isinstance(raw, (discord.Emoji, discord.PartialEmoji)):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = discord.PartialEmoji.from_str(s)
        except Exception:
            return None
        if parsed.is_custom_emoji() and parsed.id:
            return parsed
        if (
            parsed.is_unicode_emoji()
            and parsed.name
            and not (parsed.name.startswith("<") and parsed.name.endswith(">"))
        ):
            return parsed
        return None
    return None

_UI_STRINGS: dict[str, dict[str, str]] = {
    "es": {
        "placeholder": "Elige una categoría",
        "title_prefix": "Guía de Null",
        "footer": "Null · {index}/{total} · Menú interactivo",
        "summary_title": "Resumen",
        "summary_guild_only": "El comando `/resumir canal` solo se puede usar dentro de un servidor.",
        "summary_no_channel": "No se encontró un canal de texto válido para resumir.",
        "summary_cross_guild": "Solo puedes resumir canales que pertenezcan a este servidor.",
        "summary_no_perms": "No tienes permisos para leer el historial de ese canal (`Ver canal` y `Leer el historial de mensajes`).",
        "summary_bot_forbidden": "No tengo permisos suficientes para leer el historial de ese canal.",
        "summary_too_few": "No hay suficientes mensajes legibles en este canal para resumir (mínimo 2).",
        "summary_failed": "No se pudo generar el resumen ahora mismo. Inténtalo de nuevo más tarde.",
        "summary_meta_msgs": "Mensajes",
        "summary_meta_span": "Periodo",
        "summary_unit_msgs": "mensajes",
        "summary_unknown_span": "reciente",
        "summary_footer": "#{channel} · {count} mensajes · {span} · {provider}",
        "btn_setup": "Configurar",
        "btn_rankings": "Rankings",
        "btn_commands": "Comandos",
        "btn_models": "Modelos",
        "btn_home": "Inicio",
        "btn_prev": "Anterior",
        "btn_next": "Siguiente",
        "btn_privacy": "Política de privacidad",
        "btn_support": "Soporte",
        "welcome_heading": "Gracias por invitar a Null",
        "welcome_dm_subtitle": "Añadido a **{guild}**",
        "home_action_hint": "Pulsa **Configurar** para ajustar idioma y prefijo, **Rankings** para tablas en vivo o **Comandos** para explorar todo.",
        "admin_only_hint": "Solo administradores pueden usar Configurar y Rankings.",
        "setup_guild_needed": "Usa este botón o `/setup general` dentro de tu servidor.",
        "rankings_admin_only": "Solo administradores del servidor pueden configurar los rankings.",
    },
    "en": {
        "placeholder": "Select a category",
        "title_prefix": "Null Guide",
        "footer": "Null · {index}/{total} · Interactive menu",
        "summary_title": "Summary",
        "summary_guild_only": "`/resumir canal` can only be used inside a server.",
        "summary_no_channel": "Could not find a valid text channel to summarize.",
        "summary_cross_guild": "You can only summarize channels that belong to this server.",
        "summary_no_perms": "You lack permission to read message history in that channel (`View Channel` and `Read Message History`).",
        "summary_bot_forbidden": "I don't have permission to read message history in that channel.",
        "summary_too_few": "There aren't enough readable messages in this channel to summarize (minimum 2).",
        "summary_failed": "Could not generate the summary right now. Please try again later.",
        "summary_meta_msgs": "Messages",
        "summary_meta_span": "Time span",
        "summary_unit_msgs": "messages",
        "summary_unknown_span": "recent",
        "summary_footer": "#{channel} · {count} messages · {span} · {provider}",
        "btn_setup": "Set up",
        "btn_rankings": "Rankings",
        "btn_commands": "Commands",
        "btn_models": "Models",
        "btn_home": "Home",
        "btn_prev": "Previous",
        "btn_next": "Next",
        "btn_privacy": "Privacy Policy",
        "btn_support": "Support",
        "welcome_heading": "Thanks for adding Null",
        "welcome_dm_subtitle": "Added to **{guild}**",
        "home_action_hint": "Press **Set up** to configure language & prefix, **Rankings** for live leaderboards, or **Commands** to browse every module.",
        "admin_only_hint": "Only server administrators can use Set up and Rankings.",
        "setup_guild_needed": "Use this button or `/setup general` inside your server.",
        "rankings_admin_only": "Only server administrators can configure rankings.",
    },
    "fr": {
        "placeholder": "Choisis une catégorie",
        "title_prefix": "Guide Null",
        "footer": "Null · {index}/{total} · Menu interactif",
        "summary_title": "Résumé",
        "summary_guild_only": "La commande `/resumir canal` ne peut être utilisée que dans un serveur.",
        "summary_no_channel": "Aucun salon textuel valide trouvé à résumer.",
        "summary_cross_guild": "Tu ne peux résumer que des salons appartenant à ce serveur.",
        "summary_no_perms": "Tu n'as pas la permission de lire l'historique de ce salon (`Voir le salon` et `Voir les anciens messages`).",
        "summary_bot_forbidden": "Je n'ai pas la permission de lire l'historique de ce salon.",
        "summary_too_few": "Pas assez de messages lisibles dans ce salon pour faire un résumé (minimum 2).",
        "summary_failed": "Impossible de générer le résumé pour le moment. Réessaie plus tard.",
        "summary_meta_msgs": "Messages",
        "summary_meta_span": "Période",
        "summary_unit_msgs": "messages",
        "summary_unknown_span": "récent",
        "summary_footer": "#{channel} · {count} messages · {span} · {provider}",
        "btn_setup": "Configurer",
        "btn_rankings": "Classements",
        "btn_commands": "Commandes",
        "btn_models": "Modèles",
        "btn_home": "Accueil",
        "btn_prev": "Précédent",
        "btn_next": "Suivant",
        "btn_privacy": "Confidentialité",
        "btn_support": "Support",
        "welcome_heading": "Merci d'avoir ajouté Null",
        "welcome_dm_subtitle": "Ajouté à **{guild}**",
        "home_action_hint": "Clique sur **Configurer** pour la langue et le préfixe, **Classements** pour le live ou **Commandes** pour tout explorer.",
        "admin_only_hint": "Seuls les administrateurs peuvent utiliser Configurer et Classements.",
        "setup_guild_needed": "Utilise ce bouton ou `/setup general` dans ton serveur.",
        "rankings_admin_only": "Seuls les administrateurs du serveur peuvent configurer les classements.",
    },
    "zh": {
        "placeholder": "选择分类",
        "title_prefix": "Null 指南",
        "footer": "Null · {index}/{total} · 交互菜单",
        "summary_title": "聊天摘要",
        "summary_guild_only": "`/resumir canal` 只能在服务器频道中使用。",
        "summary_no_channel": "未找到可总结的有效文本频道。",
        "summary_cross_guild": "只能总结当前服务器内的频道。",
        "summary_no_perms": "你没有查看该频道历史消息的权限（需要“查看频道”和“阅读消息历史”）。",
        "summary_bot_forbidden": "我没有权限读取该频道的消息历史。",
        "summary_too_few": "该频道中没有足够的可读消息可供总结（至少需要 2 条）。",
        "summary_failed": "暂时无法生成摘要，请稍后再试。",
        "summary_meta_msgs": "消息数",
        "summary_meta_span": "时间范围",
        "summary_unit_msgs": "条消息",
        "summary_unknown_span": "近期",
        "summary_footer": "#{channel} · {count} 条消息 · {span} · {provider}",
        "btn_setup": "快速配置",
        "btn_rankings": "排行榜",
        "btn_commands": "全部命令",
        "btn_models": "切换模型",
        "btn_home": "首页",
        "btn_prev": "上一页",
        "btn_next": "下一页",
        "btn_privacy": "隐私政策",
        "btn_support": "支持服务器",
        "welcome_heading": "感谢邀请 Null",
        "welcome_dm_subtitle": "已添加到 **{guild}**",
        "home_action_hint": "点击 **快速配置** 调整语言与前缀，点击 **排行榜** 开启实时榜单，或点击 **全部命令** 浏览模块。",
        "admin_only_hint": "仅服务器管理员可使用快速配置与排行榜。",
        "setup_guild_needed": "请在服务器内使用此按钮或 `/setup general`。",
        "rankings_admin_only": "仅服务器管理员可以配置排行榜。",
    },
    "ja": {
        "placeholder": "カテゴリを選択",
        "title_prefix": "Null ガイド",
        "footer": "Null · {index}/{total} · インタラクティブメニュー",
        "summary_title": "要約",
        "summary_guild_only": "`/resumir canal` はサーバー内でのみ使用できます。",
        "summary_no_channel": "要約できる有効なテキストチャンネルが見つかりませんでした。",
        "summary_cross_guild": "このサーバーに属するチャンネルのみ要約できます。",
        "summary_no_perms": "そのチャンネルのメッセージ履歴を読む権限がありません（チャンネルを見る・メッセージ履歴を読む）。",
        "summary_bot_forbidden": "そのチャンネルの履歴を読む権限がボットにありません。",
        "summary_too_few": "要約するのに十分なメッセージがありません（最低2件必要です）。",
        "summary_failed": "現在要約を生成できません。しばらくしてからもう一度お試しください。",
        "summary_meta_msgs": "メッセージ数",
        "summary_meta_span": "期間",
        "summary_unit_msgs": "件",
        "summary_unknown_span": "最近",
        "summary_footer": "#{channel} · {count}件 · {span} · {provider}",
        "btn_setup": "設定する",
        "btn_rankings": "ランキング",
        "btn_commands": "コマンド",
        "btn_models": "モデル",
        "btn_home": "ホーム",
        "btn_prev": "前へ",
        "btn_next": "次へ",
        "btn_privacy": "プライバシーポリシー",
        "btn_support": "サポート",
        "welcome_heading": "Null を招待してくれてありがとう",
        "welcome_dm_subtitle": "**{guild}** に追加されました",
        "home_action_hint": "**設定する** で言語とプレフィックスを設定、**ランキング** でライブ順位表、**コマンド** で全機能を確認できます。",
        "admin_only_hint": "設定とランキングはサーバー管理者のみ利用できます。",
        "setup_guild_needed": "サーバー内でこのボタンまたは `/setup general` を使ってください。",
        "rankings_admin_only": "ランキング設定はサーバー管理者のみ利用できます。",
    },
    "pt": {
        "placeholder": "Selecione uma categoria",
        "title_prefix": "Guia Null",
        "footer": "Null · {index}/{total} · Menu interativo",
        "summary_title": "Resumo",
        "summary_guild_only": "O comando `/resumir canal` só pode ser usado dentro de um servidor.",
        "summary_no_channel": "Não foi encontrado um canal de texto válido para resumir.",
        "summary_cross_guild": "Você só pode resumir canais que pertencem a este servidor.",
        "summary_no_perms": "Você não tem permissão para ler o histórico desse canal (`Ver canal` e `Ler histórico de mensagens`).",
        "summary_bot_forbidden": "Não tenho permissão suficiente para ler o histórico desse canal.",
        "summary_too_few": "Não há mensagens legíveis suficientes neste canal para resumir (mínimo 2).",
        "summary_failed": "Não foi possível gerar o resumo agora. Tente novamente mais tarde.",
        "summary_meta_msgs": "Mensagens",
        "summary_meta_span": "Período",
        "summary_unit_msgs": "mensagens",
        "summary_unknown_span": "recente",
        "summary_footer": "#{channel} · {count} mensagens · {span} · {provider}",
        "btn_setup": "Configurar",
        "btn_rankings": "Rankings",
        "btn_commands": "Comandos",
        "btn_models": "Modelos",
        "btn_home": "Início",
        "btn_prev": "Anterior",
        "btn_next": "Próximo",
        "btn_privacy": "Privacidade",
        "btn_support": "Suporte",
        "welcome_heading": "Obrigado por adicionar o Null",
        "welcome_dm_subtitle": "Adicionado em **{guild}**",
        "home_action_hint": "Clique em **Configurar** para idioma e prefixo, **Rankings** para placas ao vivo ou **Comandos** para explorar tudo.",
        "admin_only_hint": "Apenas administradores podem usar Configurar e Rankings.",
        "setup_guild_needed": "Use este botão ou `/setup general` dentro do seu servidor.",
        "rankings_admin_only": "Apenas administradores do servidor podem configurar os rankings.",
    },
    "de": {
        "placeholder": "Kategorie auswählen",
        "title_prefix": "Null-Anleitung",
        "footer": "Null · {index}/{total} · Interaktives Menü",
        "summary_title": "Zusammenfassung",
        "summary_guild_only": "`/resumir canal` kann nur innerhalb eines Servers verwendet werden.",
        "summary_no_channel": "Es wurde kein gültiger Textkanal zum Zusammenfassen gefunden.",
        "summary_cross_guild": "Du kannst nur Kanäle zusammenfassen, die zu diesem Server gehören.",
        "summary_no_perms": "Dir fehlen die Berechtigungen für den Verlauf dieses Kanals (`Kanal ansehen` und `Nachrichtenverlauf anzeigen`).",
        "summary_bot_forbidden": "Mir fehlen die Berechtigungen, um den Verlauf dieses Kanals zu lesen.",
        "summary_too_few": "Nicht genügend lesbare Nachrichten in diesem Kanal für eine Zusammenfassung (mindestens 2).",
        "summary_failed": "Die Zusammenfassung konnte gerade nicht erstellt werden. Bitte versuche es später erneut.",
        "summary_meta_msgs": "Nachrichten",
        "summary_meta_span": "Zeitraum",
        "summary_unit_msgs": "Nachrichten",
        "summary_unknown_span": "aktuell",
        "summary_footer": "#{channel} · {count} Nachrichten · {span} · {provider}",
        "btn_setup": "Einrichten",
        "btn_rankings": "Rankings",
        "btn_commands": "Befehle",
        "btn_models": "Modelle",
        "btn_home": "Start",
        "btn_prev": "Zurück",
        "btn_next": "Weiter",
        "btn_privacy": "Datenschutz",
        "btn_support": "Support",
        "welcome_heading": "Danke fürs Einladen von Null",
        "welcome_dm_subtitle": "Hinzugefügt zu **{guild}**",
        "home_action_hint": "Klicke auf **Einrichten** für Sprache & Präfix, **Rankings** für Live-Ranglisten oder **Befehle** für alle Module.",
        "admin_only_hint": "Nur Server-Administratoren können Einrichten und Rankings nutzen.",
        "setup_guild_needed": "Nutze diesen Button oder `/setup general` in deinem Server.",
        "rankings_admin_only": "Nur Server-Administratoren können Rankings konfigurieren.",
    },
}


def _ui(lang: str, key: str, **kwargs: Any) -> str:
    code = i18n.normalize_lang(lang)
    table = _UI_STRINGS.get(code) or _UI_STRINGS["es"]
    raw = table.get(key) or _UI_STRINGS["es"].get(key, key)
    return raw.format(**kwargs) if kwargs else raw


# ---------------------------------------------------------------------------
# Contenido localizado de cada módulo de `/help`
# ---------------------------------------------------------------------------
def _module_sections(
    module_key: str,
    *,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """Devuelve `(intro, [(field_name, field_value), ...])` para el módulo indicado."""
    code = i18n.normalize_lang(lang)
    p = str(prefix or ".").strip() or "."

    def c(name: str, sub: str | None = None, args: str = "") -> str:
        return fmt_cmd(command_ids, name, sub, args)

    cmd_model = i18n.primary_prefix_cmd(code, "modelo")
    cmd_profile = i18n.primary_prefix_cmd(code, "perfil")
    cmd_tone = i18n.primary_prefix_cmd(code, "tono")
    cmd_mem = i18n.primary_prefix_cmd(code, "memoria")
    cmd_forget = i18n.primary_prefix_cmd(code, "olvida")
    cmd_help = i18n.primary_prefix_cmd(code, "help")
    cmd_stream = i18n.primary_prefix_cmd(code, "stream")
    cmd_ping = i18n.primary_prefix_cmd(code, "ping")
    cmd_stats = i18n.primary_prefix_cmd(code, "stats")
    cmd_setup = i18n.primary_prefix_cmd(code, "setup")

    if module_key == "home":
        intros = {
            "es": (
                "Bot todo-en-uno de **IA multimodal**, multimedia/audio FX, rankings en vivo, "
                "roleplay, bienvenidas con IA, moderación y seguridad.\n"
                f"Usa comandos **`/`** o el prefijo **`{p}`** en cualquier canal. "
                "Elige una categoría abajo para ver todos los comandos."
            ),
            "en": (
                "All-in-one bot for **multimodal AI**, media/audio FX, live rankings, "
                "AI roleplay & welcomes, moderation, and server security.\n"
                f"Use **`/`** slash commands or the **`{p}`** prefix anywhere. "
                "Pick a category below to browse every command."
            ),
            "fr": (
                "Bot tout-en-un : **IA multimodale**, effets média/audio, classements en direct, "
                "roleplay/bienvenues IA, modération et sécurité.\n"
                f"Utilise **`/`** ou le préfixe **`{p}`**. Choisis une catégorie ci-dessous."
            ),
            "zh": (
                "集 **多模态 AI**、音视频特效、实时排行榜、AI 角色扮演/欢迎、审核与安全于一体。\n"
                f"支持 **`/`** 斜杠命令与 **`{p}`** 前缀命令。在下方菜单选择模块查看全部命令。"
            ),
            "ja": (
                "**マルチモーダルAI**・メディア/音声FX・ライブランキング・AIロールプレイ＆歓迎・"
                "モデレーション・セキュリティを一台に。\n"
                f"**`/`** またはプレフィックス **`{p}`** で全コマンドが使えます。下のメニューから選択してください。"
            ),
            "pt": (
                "Bot completo com **IA multimodal**, efeitos de mídia/áudio, rankings ao vivo, "
                "roleplay/boas-vindas com IA, moderação e segurança.\n"
                f"Use **`/`** ou o prefixo **`{p}`**. Escolha uma categoria abaixo para ver tudo."
            ),
            "de": (
                "All-in-One-Bot für **multimodale KI**, Medien-/Audio-FX, Live-Rankings, "
                "KI-Roleplay & Begrüßungen, Moderation und Sicherheit.\n"
                f"Nutze **`/`** oder das Präfix **`{p}`**. Wähle unten eine Kategorie."
            ),
        }
        headers = {
            "es": ("Configuración principal (admins)", "Empieza rápido"),
            "en": ("Essential setup (admins)", "Quick start"),
            "fr": ("Configuration principale (admins)", "Démarrage rapide"),
            "zh": ("核心配置命令（管理员）", "快速开始"),
            "ja": ("主要な設定コマンド（管理者）", "クイックスタート"),
            "pt": ("Configuração principal (admins)", "Início rápido"),
            "de": ("Wichtigste Einrichtung (Admins)", "Schnellstart"),
        }
        h1, h2 = headers.get(code, headers["es"])
        c_setup = f"{c('setup', 'general')} · {c('setup', 'modulos')}"
        c_modelo = c("modelo")
        c_rank = f"{c('ranking', 'setup')} · {c('bump', 'ranking')}"
        c_ai_srv = f"{c('bienvenida', 'setup')} · {c('roleplay', 'setup')}"
        c_logs = f"{c('logs', 'setup')} · {c('mod', 'auditlog')}"
        c_sec = c("seguridad", "estado")
        c_ask = c("ask")

        home_descs = {
            "es": (
                f"{c_setup} — Idioma del servidor (7 idiomas) y prefijo `{p}` (con botón de edición).\n"
                f"{c_rank} — Rankings en vivo cada 2 min (mensajes, voz y bumps) con roles Top 1/2/3.\n"
                f"{c_ai_srv} — Bienvenidas cortas con IA y personajes de roleplay por webhook.\n"
                f"{c_logs} — Logs de prompts de IA y auditoría completa del servidor.\n"
                f"{c_sec} — Protección anti-nuke, anti-raid, filtros y verificación.",
                f"• Habla con la IA mencionando al bot, por DM o con {c_ask} / `{p}ask`.\n"
                f"• Cambia de modelo en {c_modelo} (`{p}{cmd_model}`).\n"
                f"• **Todos los comandos** funcionan con `/` y también con `{p}` (ej. `{p}nightcore`, `{p}avatar`).",
            ),
            "en": (
                f"{c_setup} — Server language (7 locales) and `{p}` prefix (with edit button).\n"
                f"{c_rank} — Live 2-min rankings (messages, voice & bumps) with Top 1/2/3 roles.\n"
                f"{c_ai_srv} — AI welcome messages and custom webhook roleplay characters.\n"
                f"{c_logs} — AI prompt logs and full server audit logging.\n"
                f"{c_sec} — Anti-nuke, anti-raid, filters, and verification.",
                f"• Chat with AI by mentioning the bot, in DMs, or via {c_ask} / `{p}ask`.\n"
                f"• Switch models with {c_modelo} (`{p}{cmd_model}`).\n"
                f"• **Every command** works with `/` and also with `{p}` (e.g. `{p}nightcore`, `{p}avatar`).",
            ),
            "fr": (
                f"{c_setup} — Langue du serveur (7 langues) et préfixe `{p}`.\n"
                f"{c_rank} — Classements en direct (2 min : messages, vocal, bumps) et rôles Top 1/2/3.\n"
                f"{c_ai_srv} — Bienvenues IA et personnages roleplay par webhook.\n"
                f"{c_logs} — Logs de prompts IA et journal d'audit complet.\n"
                f"{c_sec} — Protection anti-nuke, anti-raid, filtres et vérification.",
                f"• Parle à l'IA en mentionnant le bot, en MP ou via {c_ask} / `{p}ask`.\n"
                f"• Change de modèle avec {c_modelo} (`{p}{cmd_model}`).\n"
                f"• **Toutes les commandes** marchent avec `/` et avec `{p}`.",
            ),
            "zh": (
                f"{c_setup} — 设置服务器语言（7 种语言）与前缀 `{p}`。\n"
                f"{c_rank} — 每 2 分钟更新的实时排行榜（消息/语音/顶贴）与前 1/2/3 名身份组。\n"
                f"{c_ai_srv} — AI 欢迎语与自定义 Webhook 角色扮演。\n"
                f"{c_logs} — AI 提示词日志与完整服务器审计日志。\n"
                f"{c_sec} — 反破坏、反突袭、过滤与验证防护。",
                f"• @提及机器人、私信或使用 {c_ask} / `{p}ask` 即可对话。\n"
                f"• 使用 {c_modelo} 切换模型。\n"
                f"• **全部命令**同时支持 `/` 与 `{p}` 前缀。",
            ),
            "ja": (
                f"{c_setup} — サーバー言語（7言語）とプレフィックス `{p}` を設定。\n"
                f"{c_rank} — 2分毎更新のライブランキング（メッセージ・通話・Bump）と上位ロール。\n"
                f"{c_ai_srv} — AI歓迎メッセージとWebhookロールプレイ。\n"
                f"{c_logs} — AIプロンプトログとサーバー監査ログ。\n"
                f"{c_sec} — アンチヌーク・アンチレイド・フィルター・認証。",
                f"• メンション、DM、または {c_ask} / `{p}ask` でAIと会話。\n"
                f"• {c_modelo} でモデルを切り替え。\n"
                f"• **全コマンド**が `/` と `{p}` の両方で使えます。",
            ),
            "pt": (
                f"{c_setup} — Idioma do servidor (7 idiomas) e prefixo `{p}`.\n"
                f"{c_rank} — Rankings ao vivo a cada 2 min (mensagens, voz e bumps) e cargos Top 1/2/3.\n"
                f"{c_ai_srv} — Boas-vindas com IA e personagens de roleplay por webhook.\n"
                f"{c_logs} — Logs de prompts de IA e auditoria completa do servidor.\n"
                f"{c_sec} — Anti-nuke, anti-raid, filtros e verificação.",
                f"• Fale com a IA mencionando o bot, por DM ou via {c_ask} / `{p}ask`.\n"
                f"• Troque de modelo com {c_modelo} (`{p}{cmd_model}`).\n"
                f"• **Todos os comandos** funcionam com `/` e também com `{p}`.",
            ),
            "de": (
                f"{c_setup} — Serversprache (7 Sprachen) und Präfix `{p}` festlegen.\n"
                f"{c_rank} — Live-Rankings alle 2 Min. (Nachrichten, Voice, Bumps) & Top-1/2/3-Rollen.\n"
                f"{c_ai_srv} — KI-Begrüßungen und Webhook-Roleplay-Charaktere.\n"
                f"{c_logs} — KI-Prompt-Logs und vollständiges Server-Audit-Log.\n"
                f"{c_sec} — Anti-Nuke, Anti-Raid, Filter und Verifizierung.",
                f"• Sprich mit der KI per Erwähnung, DM oder {c_ask} / `{p}ask`.\n"
                f"• Modell wechseln über {c_modelo} (`{p}{cmd_model}`).\n"
                f"• **Alle Befehle** funktionieren mit `/` und auch mit `{p}`.",
            ),
        }
        v1, v2 = home_descs.get(code, home_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2)]

    if module_key == "ia":
        intros = {
            "es": "Conversa con IA en servidores, mensajes privados o grupos. Selecciona otra categoría abajo.",
            "en": "Chat with AI in servers, DMs, or private groups. Pick another category below.",
            "fr": "Discute avec l'IA sur serveur, en MP ou en groupe privé. Choisis une catégorie ci-dessous.",
            "zh": "在服务器、私信或私密群组中与 AI 对话。可在下方切换分类。",
            "ja": "サーバー・DM・プライベートグループでAIと会話できます。下からカテゴリを選択してください。",
            "pt": "Converse com IA em servidores, DMs ou grupos privados. Escolha outra categoria abaixo.",
            "de": "Chatte mit KI auf Servern, per DM oder in privaten Gruppen. Wähle unten eine Kategorie.",
        }
        headers = {
            "es": ("Chat, voz y contexto", "Modelos, tono y memoria", "Agente, alertas y resumen"),
            "en": ("Chat, voice & context", "Models, tone & memory", "Agent, alerts & summary"),
            "fr": ("Chat, voix et contexte", "Modèles, ton et mémoire", "Agent, alertes et résumé"),
            "zh": ("对话、语音与上下文", "模型、语气与记忆", "代理、提醒与摘要"),
            "ja": ("チャット・音声・文脈", "モデル・口調・記憶", "エージェント・通知・要約"),
            "pt": ("Chat, voz e contexto", "Modelos, tom e memória", "Agente, alertas e resumo"),
            "de": ("Chat, Sprache & Kontext", "Modelle, Ton & Speicher", "Agent, Alarme & Zusammenfassung"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_ask = c("ask")
        c_modelo = c("modelo")
        c_byok = f"{c('byok', 'panel')} · {c('byok', 'modelo')}"
        c_tono = c("tono")
        c_perfil_stream = f"{c('perfil')} · {c('stream')}"
        c_mem = c("memoria")
        c_agent = c("agent")
        c_alerta = (
            f"{c('alerta', 'cripto')} · {c('alerta', 'stock')} · {c('alerta', 'tema')} · "
            f"{c('alerta', 'rss')} · {c('alerta', 'social')} · {c('alerta', 'canal')} · {c('alerta', 'listar')}"
        )
        c_resumir = c("resumir", "canal")

        ia_descs = {
            "es": (
                f"{c_ask} — Chat con búsqueda web, noticias, Wikipedia, arXiv, gráficas, mapas, imágenes y `razonamiento:low` `[PREMIUM]`.\n"
                f"**Menciones · `{p}ask` · DM** — Responde mencionando al bot, respondiendo a una respuesta de IA (<10 min) o por DM.\n"
                f"**Notas de voz `.ogg`** — Envía un audio de voz para transcribirlo y recibir respuesta.",
                f"{c_modelo} — Elige entre modelos normales y Abliterated (sin censura).\n"
                f"{c_byok} — Usa tu propia API key cifrada (`AES-256-GCM` o solo en RAM) de forma privada.\n"
                f"{c_tono} — Ajusta el estilo (`serio`, `amable`, `jodedor` o `personalizado` `[PREMIUM]`).\n"
                f"{c_perfil_stream} — Consulta cuotas, rango y streaming en tiempo real (`[PREMIUM]`).\n"
                f"{c_mem} — Recuerdos persistentes, historial DM, `exportar` (`[PREMIUM]`) y borrado total (`olvidar_todo` / `{p}{cmd_forget}`).",
                f"{c_agent} — Investigación profunda `[PREMIUM]` (`medium`/`high`) con fuentes, Python y archivos.\n"
                f"{c_alerta} — Cripto/stocks/temas por DM + feeds RSS y redes sociales en canal o DM (`[BASIC]`/`[PREMIUM]`).\n"
                f"{c_resumir} — Resume rápidamente la conversación reciente de cualquier canal.",
            ),
            "en": (
                f"{c_ask} — Chat with web search, news, Wikipedia, arXiv, charts, maps, images & `razonamiento:low` `[PREMIUM]`.\n"
                f"**Mentions · `{p}ask` · DM** — Talk via mention, replying to an AI answer (<10 min), prefix, or DM.\n"
                f"**Voice notes `.ogg`** — Send a voice note to transcribe and answer automatically.",
                f"{c_modelo} — Switch between standard and uncensored Abliterated models.\n"
                f"{c_byok} — Privately use your own encrypted API key (`AES-256-GCM` or RAM-only).\n"
                f"{c_tono} — Configure tone (`serio`, `amable`, `jodedor`, or `personalizado` `[PREMIUM]`).\n"
                f"{c_perfil_stream} — Check quotas, rank & live streaming (`[PREMIUM]`).\n"
                f"{c_mem} — Persistent memories, DM context, `exportar` (`[PREMIUM]`) & full reset (`olvidar_todo` / `{p}{cmd_forget}`).",
                f"{c_agent} — Deep `[PREMIUM]` research (`medium`/`high`) with sources, Python & exports.\n"
                f"{c_alerta} — Crypto/stocks/topics via DM + RSS & social feeds to channel or DM (`[BASIC]`/`[PREMIUM]`).\n"
                f"{c_resumir} — Quickly summarize recent chat messages in any channel.",
            ),
            "fr": (
                f"{c_ask} — Chat avec recherche web, actualités, Wikipédia, arXiv, graphiques, cartes et `razonamiento:low` `[PREMIUM]`.\n"
                f"**Mentions · `{p}ask` · DM** — Parle par mention, réponse à une réponse IA (<10 min), préfixe ou DM.\n"
                f"**Notes vocales `.ogg`** — Envoie une note vocale pour transcription et réponse.",
                f"{c_modelo} — Choisis entre modèles normaux et Abliterated (sans censure).\n"
                f"{c_byok} — Utilise en privé ta propre clé API chiffrée (`AES-256-GCM` ou RAM uniquement).\n"
                f"{c_tono} — Règle le ton (`serio`, `amable`, `jodedor` ou `personalizado` `[PREMIUM]`).\n"
                f"{c_perfil_stream} — Quotas, rang et streaming en direct (`[PREMIUM]`).\n"
                f"{c_mem} — Souvenirs persistants, historique DM, `exportar` (`[PREMIUM]`) et effacement (`olvidar_todo` / `{p}{cmd_forget}`).",
                f"{c_agent} — Recherche approfondie `[PREMIUM]` (`medium`/`high`) avec sources et fichiers.\n"
                f"{c_alerta} — Alertes automatiques crypto, bourse et thèmes (`[PREMIUM]`).\n"
                f"{c_resumir} — Résume rapidement les derniers messages d'un salon.",
            ),
            "zh": (
                f"{c_ask} — 支持联网搜索、新闻、百科、图表、地图、视觉与 `razonamiento:low`（`[PREMIUM]`）的 AI 对话。\n"
                f"**提及 · `{p}ask` · DM** — 通过 @机器人、回复 AI 消息（10分钟内）、前缀或私信对话。\n"
                f"**语音消息 `.ogg`** — 发送语音自动转写并回复。",
                f"{c_modelo} — 切换常规模型与无审查 Abliterated 模型。\n"
                f"{c_byok} — 私密使用你自己的加密 API 密钥（`AES-256-GCM` 或仅内存）。\n"
                f"{c_tono} — 设置对话风格（`serio`、`amable`、`jodedor`、`personalizado` `[PREMIUM]`）。\n"
                f"{c_perfil_stream} — 查看额度、身份与实时流式输出（`[PREMIUM]`）。\n"
                f"{c_mem} — 管理长期记忆、私信上下文、`exportar`（`[PREMIUM]`）与清除（`olvidar_todo`）。",
                f"{c_agent} — `[PREMIUM]` 深度研究代理（`medium`/`high`）。\n"
                f"{c_alerta} — 加密货币、股票与新闻自动提醒（`[PREMIUM]`）。\n"
                f"{c_resumir} — 一键总结频道近期对话。",
            ),
            "ja": (
                f"{c_ask} — Web検索・ニュース・Wikipedia・グラフ・地図・画像・`razonamiento:low`（`[PREMIUM]`）対応のAIチャット。\n"
                f"**メンション · `{p}ask` · DM** — メンション、AI応答への返信（10分以内）、プレフィックス、DMで利用可能。\n"
                f"**音声メッセージ `.ogg`** — ボイスメッセージを自動文字起こしして回答。",
                f"{c_modelo} — 通常モデルと Abliterated モデルを切り替え。\n"
                f"{c_byok} — 自分の暗号化APIキー（`AES-256-GCM` / RAM専用）を非公開で設定。\n"
                f"{c_tono} — 口調設定（`serio` / `amable` / `jodedor` / `personalizado` `[PREMIUM]`）。\n"
                f"{c_perfil_stream} — クォータ・ランク・リアルタイム出力（`[PREMIUM]`）を確認。\n"
                f"{c_mem} — 記憶とDM履歴の管理・`exportar`（`[PREMIUM]`）・全削除（`olvidar_todo`）。",
                f"{c_agent} — `[PREMIUM]` 深層リサーチエージェント（`medium`/`high`）。\n"
                f"{c_alerta} — 暗号資産・株価・ニュースの自動通知（`[PREMIUM]`）。\n"
                f"{c_resumir} — チャンネルの最新会話を簡潔に要約。",
            ),
            "pt": (
                f"{c_ask} — Chat com busca web, notícias, Wikipédia, gráficos, mapas, imagens e `razonamiento:low` `[PREMIUM]`.\n"
                f"**Menções · `{p}ask` · DM** — Converse por menção, respondendo a uma resposta de IA (<10 min), prefixo ou DM.\n"
                f"**Notas de voz `.ogg`** — Envie áudio de voz para transcrever e responder.",
                f"{c_modelo} — Alterne entre modelos normais e Abliterated (sem censura).\n"
                f"{c_byok} — Use sua própria chave de API criptografada (`AES-256-GCM` ou apenas RAM) em privado.\n"
                f"{c_tono} — Ajuste o estilo (`serio`, `amable`, `jodedor` ou `personalizado` `[PREMIUM]`).\n"
                f"{c_perfil_stream} — Consulte cotas, plano e streaming ao vivo (`[PREMIUM]`).\n"
                f"{c_mem} — Memórias persistentes, histórico DM, `exportar` (`[PREMIUM]`) e limpeza (`olvidar_todo` / `{p}{cmd_forget}`).",
                f"{c_agent} — Pesquisa profunda `[PREMIUM]` (`medium`/`high`) com fontes e arquivos.\n"
                f"{c_alerta} — Alertas automáticos de cripto, ações e notícias (`[PREMIUM]`).\n"
                f"{c_resumir} — Resuma rapidamente as mensagens recentes do canal.",
            ),
            "de": (
                f"{c_ask} — KI-Chat mit Websuche, News, Wikipedia, Diagrammen, Karten, Bildern & `razonamiento:low` `[PREMIUM]`.\n"
                f"**Erwähnungen · `{p}ask` · DM** — Per Mention, Antwort auf KI-Nachricht (<10 Min.), Präfix oder DM.\n"
                f"**Sprachnachrichten `.ogg`** — Sprachnotiz senden für Transkription & Antwort.",
                f"{c_modelo} — Wechsel zwischen Standard- und Abliterated-Modellen.\n"
                f"{c_byok} — Eigenen verschlüsselten API-Schlüssel (`AES-256-GCM` oder nur RAM) privat nutzen.\n"
                f"{c_tono} — Stil festlegen (`serio`, `amable`, `jodedor`, `personalizado` `[PREMIUM]`).\n"
                f"{c_perfil_stream} — Kontingente, Rang & Live-Streaming (`[PREMIUM]`).\n"
                f"{c_mem} — Langzeitspeicher, DM-Verlauf, `exportar` (`[PREMIUM]`) & Reset (`olvidar_todo` / `{p}{cmd_forget}`).",
                f"{c_agent} — Tiefe `[PREMIUM]`-Recherche (`medium`/`high`) mit Quellen & Export.\n"
                f"{c_alerta} — Automatische Krypto-, Aktien- & News-Alarme (`[PREMIUM]`).\n"
                f"{c_resumir} — Fasst die letzten Nachrichten eines Kanals kompakt zusammen.",
            ),
        }
        v1, v2, v3 = ia_descs.get(code, ia_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "ai_tools":
        intros = {
            "es": "Herramientas especializadas impulsadas por IA para imagen, voz, texto y chat.",
            "en": "Dedicated AI utilities for image editing, neural speech, transcription, translation & summaries.",
            "fr": "Outils IA dédiés pour l'édition d'image, la voix, la transcription, la traduction et le résumé.",
            "zh": "专用于图像编辑、神经语音、音视频转写、翻译与聊天摘要的 AI 工具。",
            "ja": "画像編集・音声合成・文字起こし・翻訳・会話要約のためのAIツール群です。",
            "pt": "Ferramentas de IA dedicadas para imagem, voz neural, transcrição, tradução e resumo.",
            "de": "Dedizierte KI-Werkzeuge für Bildbearbeitung, Sprache, Transkription, Übersetzung & Zusammenfassung.",
        }
        headers = {
            "es": ("Imagen y vídeo con IA", "Voz, texto y resúmenes"),
            "en": ("AI image & video", "Voice, text & summaries"),
            "fr": ("Image et vidéo IA", "Voix, texte et résumés"),
            "zh": ("AI 图像与视频", "语音、文本与摘要"),
            "ja": ("AI画像・動画", "音声・翻訳・要約"),
            "pt": ("Imagem e vídeo com IA", "Voz, texto e resumos"),
            "de": ("KI-Bild & Video", "Sprache, Text & Zusammenfassung"),
        }
        h1, h2 = headers.get(code, headers["es"])
        c_imagen = c("imagen")
        c_edit = c("edit")
        c_voz_in = c("voz", "iniciar")
        c_video = c("video")
        c_faceswap = c("faceswap")
        c_animate = c("animate")
        c_voz = f"{c('voz', 'iniciar')} · {c('voz', 'salir')} · {c('voz', 'estado')}"
        c_mimic = f"{c('mimic', 'hablar')} · {c('mimic', 'meme')} · {c('mimic', 'dialogo')} · {c('mimic', 'config')} · {c('mimic', 'canal')}"
        c_tts = c("tts")
        c_transcribe = c("transcribe")
        c_translate = c("translate")
        c_summarize = c("resumir", "video")
        c_resumir = c("resumir", "canal")
        bodies = {
            "es": (
                f"{c_imagen} — Genera imágenes con IA (FLUX-3 gratis, Gemini 3.1 Flash Image o Nano Banana 3).\n"
                f"{c_edit} — Edición real y fusión de 1–2 fotos con Gemini Image / Nano Banana 3.\n"
                f"{c_video} — Vídeos con IA (respeta ratio, multi-referencia, inicio/final y audio).\n"
                f"{c_faceswap} — `[PREMIUM]` Reemplaza 1–2 personas en un vídeo de referencia usando sus fotos.\n"
                f"{c_animate} — Anima cualquier imagen en un GIF corto (≤ 3 s, respeta ratio, normal/boomerang).",
                f"{c_voz} — Llamada de voz en tiempo real (Grok Voice, Meta Muse, Gemini 4, Qwen Omni).\n"
                f"{c_mimic} — GenAI inteligente con contexto: aprende del servidor, responde coherente y crea memes.\n"
                f"{c_tts} — Texto a voz neuronal en MP3 con 20 idiomas y voces mujer/hombre.\n"
                f"{c_transcribe} — Transcribe vídeos de YouTube, TikTok, Instagram, X o archivos MP4/audio.\n"
                f"{c_summarize} — `[PREMIUM]` Resume cualquier vídeo con IA (YouTube, redes, CDN o adjunto + metadatos).\n"
                f"{c_translate} — Traduce texto a 25 idiomas con detección automática del origen.\n"
                f"{c_resumir} — Resume los últimos 50 mensajes (10–100) de un canal o hilo.",
            ),
            "en": (
                f"{c_imagen} — Generate AI images (free FLUX-3, Gemini 3.1 Flash Image, or Nano Banana 3).\n"
                f"{c_edit} — Real pixel-level editing & merging for 1–2 photos (Gemini Image / Nano Banana 3).\n"
                f"{c_video} — AI videos (preserves aspect ratio, multi-reference images, start/end frames & audio).\n"
                f"{c_faceswap} — `[PREMIUM]` Replace 1–2 people in a reference video using their photos.\n"
                f"{c_animate} — Animate any image into a looping GIF (≤ 3 s, keeps ratio, normal/boomerang).",
                f"{c_voz} — Real-time Voice-to-Voice call (Grok Voice, Meta Muse, Gemini 4, Qwen Omni).\n"
                f"{c_mimic} — Smart context-aware GenAI: learns server chat, replies coherently & generates memes.\n"
                f"{c_tts} — Neural text-to-speech (MP3) across 20 languages.\n"
                f"{c_transcribe} — Transcribe YouTube, TikTok, Instagram, X, or MP4/audio files.\n"
                f"{c_summarize} — `[PREMIUM]` AI summary of any video (YouTube, socials, CDN, or attachment + metadata).\n"
                f"{c_translate} — Translate text into 25 languages with auto-detection.\n"
                f"{c_resumir} — Summarize the last 50 messages (10–100) of a channel or thread.",
            ),
            "fr": (
                f"{c_imagen} — Génère des images IA (FLUX-3 gratuit, Gemini 3.1 Flash Image ou Nano Banana 3).\n"
                f"{c_edit} — Édition réelle et fusion de 1–2 photos (Gemini Image / Nano Banana 3).\n"
                f"{c_video} — Vidéos IA (ratio préservé, multi-références, début/fin et audio).\n"
                f"{c_faceswap} — `[PREMIUM]` Remplace 1 à 2 personnes dans une vidéo de référence avec leurs photos.\n"
                f"{c_animate} — Anime une image en GIF court (≤ 3 s, ratio conservé, normal/boomerang).",
                f"{c_voz} — Appel vocal IA en temps réel (Grok Voice, Meta Muse, Gemini 4, Qwen Omni).\n"
                f"{c_mimic} — GenAI intelligent : apprend du serveur, répond selon le contexte et crée des mèmes.\n"
                f"{c_tts} — Synthèse vocale neuronale (MP3) en 20 langues.\n"
                f"{c_transcribe} — Transcrit YouTube, TikTok, Instagram, X ou fichiers MP4/audio.\n"
                f"{c_summarize} — `[PREMIUM]` Résume n'importe quelle vidéo avec l'IA (YouTube, réseaux, CDN ou fichier).\n"
                f"{c_translate} — Traduit vers 25 langues avec détection automatique.\n"
                f"{c_resumir} — Résume les 50 derniers messages (10–100) d'un salon.",
            ),
            "zh": (
                f"{c_imagen} — AI 生成图像（免费 FLUX-3、Gemini 3.1 Flash Image 或 Nano Banana 3）。\n"
                f"{c_edit} — 使用 Gemini Image / Nano Banana 3 真实编辑或融合 1–2 张图片。\n"
                f"{c_video} — AI 视频生成（自动保持比例、支持多图参考、首尾帧与音频）。\n"
                f"{c_faceswap} — `[PREMIUM]` 使用 1–2 张照片替换参考视频中的人物。\n"
                f"{c_animate} — 将任意图片转为动态 GIF（≤ 3 秒，保持原比例，普通/往返循环）。",
                f"{c_voz} — 实时语音通话（Grok Voice、Meta Muse、Gemini 4、Qwen Omni）。\n"
                f"{c_mimic} — 智能上下文 GenAI：学习服务器聊天风格、连贯回复并生成梗图。\n"
                f"{c_tts} — 支持 20 种语言的神经网络文字转语音（MP3）。\n"
                f"{c_transcribe} — 转写 YouTube、TikTok、Instagram、X 或 MP4/音频文件。\n"
                f"{c_summarize} — `[PREMIUM]` AI 智能总结任意视频（YouTube、社媒、CDN 链接或附件 + 元数据）。\n"
                f"{c_translate} — 自动识别源语言并翻译为 25 种语言。\n"
                f"{c_resumir} — 总结频道或子区最近 50 条（10–100）消息。",
            ),
            "ja": (
                f"{c_imagen} — AI画像生成（無料 FLUX-3、Gemini 3.1 Flash Image、Nano Banana 3）。\n"
                f"{c_edit} — Gemini Image / Nano Banana 3 による1〜2枚の本格的な画像編集・合成。\n"
                f"{c_video} — AI動画生成（比率維持・複数参照画像・開始/終了フレーム・音声対応）。\n"
                f"{c_faceswap} — `[PREMIUM]` 参照動画の人物を1〜2枚の写真で差し替え。\n"
                f"{c_animate} — 画像を最大3秒のループGIFにアニメーション化（比率維持・通常/ブーメラン）。",
                f"{c_voz} — リアルタイム音声通話（Grok Voice、Meta Muse、Gemini 4、Qwen Omni）。\n"
                f"{c_mimic} — 文脈理解型 GenAI：サーバーの会話を学習し自然に返信・ミーム生成。\n"
                f"{c_tts} — 20言語対応のニューラル音声読み上げ（MP3）。\n"
                f"{c_transcribe} — YouTube・TikTok・Instagram・X・MP4/音声ファイルを文字起こし。\n"
                f"{c_summarize} — `[PREMIUM]` あらゆる動画をAI要約（YouTube・SNS・CDN・添付ファイル＋メタデータ）。\n"
                f"{c_translate} — 自動言語検出付きで25言語へ翻訳。\n"
                f"{c_resumir} — チャンネルやスレッドの最新50件（10〜100）を要約。",
            ),
            "pt": (
                f"{c_imagen} — Gera imagens com IA (FLUX-3 grátis, Gemini 3.1 Flash Image ou Nano Banana 3).\n"
                f"{c_edit} — Edição real e fusão de 1–2 fotos (Gemini Image / Nano Banana 3).\n"
                f"{c_video} — Vídeos com IA (mantém proporção, multi-referência, início/fim e áudio).\n"
                f"{c_faceswap} — `[PREMIUM]` Substitui 1–2 pessoas em um vídeo de referência usando suas fotos.\n"
                f"{c_animate} — Anima qualquer imagem em um GIF curto (≤ 3 s, mantém proporção, normal/bumerangue).",
                f"{c_voz} — Chamada de voz em tempo real (Grok Voice, Meta Muse, Gemini 4, Qwen Omni).\n"
                f"{c_mimic} — GenAI inteligente: aprende com o servidor, responde no contexto e gera memes.\n"
                f"{c_tts} — Texto para voz neural (MP3) em 20 idiomas.\n"
                f"{c_transcribe} — Transcreve YouTube, TikTok, Instagram, X ou arquivos MP4/áudio.\n"
                f"{c_summarize} — `[PREMIUM]` Resume qualquer vídeo com IA (YouTube, redes, CDN ou anexo + metadados).\n"
                f"{c_translate} — Traduz texto para 25 idiomas com detecção automática.\n"
                f"{c_resumir} — Resume as últimas 50 mensagens (10–100) de um canal.",
            ),
            "de": (
                f"{c_imagen} — Erzeugt KI-Bilder (kostenloses FLUX-3, Gemini 3.1 Flash Image oder Nano Banana 3).\n"
                f"{c_edit} — Echte Bildbearbeitung & Fusion für 1–2 Fotos (Gemini Image / Nano Banana 3).\n"
                f"{c_video} — KI-Videos (behält Seitenverhältnis, Multi-Referenz, Start-/Endframe & Audio).\n"
                f"{c_faceswap} — `[PREMIUM]` Ersetzt 1–2 Personen in einem Referenzvideo mit ihren Fotos.\n"
                f"{c_animate} — Animiert jedes Bild als Loop-GIF (≤ 3 s, behält Verhältnis, normal/Boomerang).",
                f"{c_voz} — Echtzeit-Sprachanruf (Grok Voice, Meta Muse, Gemini 4, Qwen Omni).\n"
                f"{c_mimic} — Kontextbewusstes GenAI: lernt Server-Chat, antwortet passend & erstellt Memes.\n"
                f"{c_tts} — Neuronale Sprachausgabe (MP3) in 20 Sprachen.\n"
                f"{c_transcribe} — Transkribiert YouTube, TikTok, Instagram, X oder MP4-/Audiodateien.\n"
                f"{c_summarize} — `[PREMIUM]` Fasst jedes Video per KI zusammen (YouTube, Socials, CDN oder Anhang + Metadaten).\n"
                f"{c_translate} — Übersetzt in 25 Sprachen mit automatischer Erkennung.\n"
                f"{c_resumir} — Fasst die letzten 50 Nachrichten (10–100) eines Kanals zusammen.",
            ),
        }
        v1, v2 = bodies.get(code, bodies["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2)]

    if module_key == "media":
        intros = {
            "es": "Descarga de medios, emojis/stickers, edición rápida de imágenes/GIFs y filtros de audio.",
            "en": "Media downloads, emojis/stickers, fast image/GIF editing, visual distortions & audio filters.",
            "fr": "Téléchargement média, émojis/stickers, édition rapide d'images/GIFs et filtres audio.",
            "zh": "媒体下载、表情/贴纸导入、图片/GIF 快速编辑、视觉特效与音频滤镜。",
            "ja": "メディア保存、絵文字・ステッカー、画像・GIF編集、視覚エフェクト、音声加工。",
            "pt": "Download de mídia, emojis/figurinhas, edição rápida de imagens/GIFs e filtros de áudio.",
            "de": "Medien-Downloads, Emojis/Sticker, schnelle Bild-/GIF-Bearbeitung & Audio-Filter.",
        }
        headers = {
            "es": ("Descarga y edición", "Emojis y stickers", "Efectos visuales", "Efectos de audio y velocidad"),
            "en": ("Download & editing", "Emojis & stickers", "Visual effects", "Audio & speed effects"),
            "fr": ("Téléchargement et édition", "Émojis et stickers", "Effets visuels", "Effets audio et vitesse"),
            "zh": ("下载与编辑", "表情与贴纸", "视觉特效", "音频与变速特效"),
            "ja": ("保存・編集", "絵文字・ステッカー", "視覚エフェクト", "音声・速度エフェクト"),
            "pt": ("Download e edição", "Emojis e figurinhas", "Efeitos visuais", "Efeitos de áudio e velocidade"),
            "de": ("Download & Bearbeitung", "Emojis & Sticker", "Visuelle Effekte", "Audio- & Tempo-Effekte"),
        }
        h1, h2, h3, h4 = headers.get(code, headers["es"])
        c_dl = c("download")
        c_ss = f"{c('screenshot', 'post')} · {c('screenshot', 'web')}"
        c_cap_meme = f"{c('fx', 'caption')} · {c('fx', 'meme')}"
        c_conv = f"{c('fx', 'convert')} · {c('fx', 'resize')} · {c('fx', 'enlarge')} · {c('fx', 'compress')}"
        c_imp_emoji = c("importar", "emoji")
        c_imp_sticker = c("importar", "sticker")
        c_imp_imagen = c("importar", "imagen")
        c_magik = f"{c('fx', 'magik')} · {c('fx', 'gmagik')}"
        c_fx = f"{c('fx', 'implosion')} · {c('fx', 'explosion')} · {c('fx', 'spin')} · {c('fx', 'deepfry')}"
        c_rev_spd = f"{c('fx', 'reverse')} · {c('fx', 'speed')}"
        c_audio = f"{c('audio', 'nightcore')} · {c('audio', 'slowed')} · {c('audio', 'bassboost')}"

        media_descs = {
            "es": (
                f"{c_dl} — Descarga vídeos o audios desde enlaces compatibles.\n"
                f"{c_ss} — Captura posts (X, Bluesky, Mastodon, Reddit) o webs (incl. `.onion` vía Tor).\n"
                f"{c_cap_meme} — Añade texto superior/inferior estilo meme.\n"
                f"{c_conv} — Convierte formato, escala o comprime.",
                f"{c_imp_emoji} — Importa uno o varios emojis personalizados (hasta 15) al servidor.\n"
                f"{c_imp_sticker} — Importa el sticker de un mensaje reciente o por ID al servidor.\n"
                f"{c_imp_imagen} — Convierte cualquier imagen o GIF en emoji del servidor.",
                f"{c_magik} — Distorsión líquida en imagen estática o GIF animado.\n"
                f"{c_fx} — Deformación, giro y sobreexposición.",
                f"{c_rev_spd} — Invierte o cambia la velocidad de vídeo/audio/GIF.\n"
                f"{c_audio} — Filtros musicales de pitch, reverb y graves.",
            ),
            "en": (
                f"{c_dl} — Download videos or audio from supported links.\n"
                f"{c_ss} — Screenshot posts (X, Bluesky, Mastodon, Reddit) or web pages (incl. `.onion` via Tor).\n"
                f"{c_cap_meme} — Add meme captions or top/bottom text.\n"
                f"{c_conv} — Convert, scale or compress media.",
                f"{c_imp_emoji} — Import one or more custom emojis (up to 15) into this server.\n"
                f"{c_imp_sticker} — Import a sticker from a recent message or message ID.\n"
                f"{c_imp_imagen} — Convert any image or GIF into a custom server emoji.",
                f"{c_magik} — Liquid distortion on static images or animated GIFs.\n"
                f"{c_fx} — Warp, spin & deep-fry filters.",
                f"{c_rev_spd} — Reverse or change playback speed of video/audio/GIF.\n"
                f"{c_audio} — Pitch, reverb & bass audio filters.",
            ),
            "fr": (
                f"{c_dl} — Télécharge vidéos ou audios depuis des liens compatibles.\n"
                f"{c_ss} — Capture des posts (X, Bluesky, Mastodon, Reddit) ou des pages web (dont `.onion` via Tor).\n"
                f"{c_cap_meme} — Ajoute un texte façon mème.\n"
                f"{c_conv} — Convertit, redimensionne ou compresse.",
                f"{c_imp_emoji} — Importe un ou plusieurs émojis personnalisés (jusqu'à 15) sur ce serveur.\n"
                f"{c_imp_sticker} — Importe l'autocollant d'un message récent ou par ID.\n"
                f"{c_imp_imagen} — Convertit toute image ou GIF en émoji du serveur.",
                f"{c_magik} — Distorsion liquide sur image ou GIF animé.\n"
                f"{c_fx} — Déformation, rotation et surexposition.",
                f"{c_rev_spd} — Inverse ou ajuste la vitesse d'une vidéo/audio/GIF.\n"
                f"{c_audio} — Filtres audio pitch, reverb et basses.",
            ),
            "zh": (
                f"{c_dl} — 从支持的链接下载视频或音频。\n"
                f"{c_ss} — 截取社交帖子（X、Bluesky、Mastodon、Reddit）或网页（含经 Tor 的 `.onion`）。\n"
                f"{c_cap_meme} — 添加表情包字幕或上下文字。\n"
                f"{c_conv} — 转换格式、缩放或压缩媒体。",
                f"{c_imp_emoji} — 批量导入 1 个或多个自定义表情（最多 15 个）到本服。\n"
                f"{c_imp_sticker} — 从近期消息或消息 ID 导入贴纸到本服。\n"
                f"{c_imp_imagen} — 将任意图片或 GIF 转换为服务器表情。",
                f"{c_magik} — 静态图或动图液化扭曲特效。\n"
                f"{c_fx} — 扭曲、旋转与过曝滤镜。",
                f"{c_rev_spd} — 倒放或调整视频/音频/GIF 速度。\n"
                f"{c_audio} — 升降调、混响与重低音特效。",
            ),
            "ja": (
                f"{c_dl} — 対応リンクから動画や音声を保存。\n"
                f"{c_ss} — SNS投稿（X・Bluesky・Mastodon・Reddit）やWebページ（Tor経由の `.onion` 含む）を撮影。\n"
                f"{c_cap_meme} — ミーム風のテキストを追加。\n"
                f"{c_conv} — 形式変換・リサイズ・圧縮。",
                f"{c_imp_emoji} — カスタム絵文字を1つ以上（最大15個）サーバーにインポート。\n"
                f"{c_imp_sticker} — 直近のメッセージまたはIDからステッカーをインポート。\n"
                f"{c_imp_imagen} — 画像やGIFをサーバーのカスタム絵文字に変換して追加。",
                f"{c_magik} — 画像やGIFのゆがみ加工。\n"
                f"{c_fx} — 変形・回転・ディープフライ加工。",
                f"{c_rev_spd} — 動画・音声・GIFの逆再生や速度変更。\n"
                f"{c_audio} — ピッチ・リバーブ・重低音フィルター。",
            ),
            "pt": (
                f"{c_dl} — Baixe vídeos ou áudios de links compatíveis.\n"
                f"{c_ss} — Capture posts (X, Bluesky, Mastodon, Reddit) ou páginas web (incl. `.onion` via Tor).\n"
                f"{c_cap_meme} — Adicione legendas ou texto estilo meme.\n"
                f"{c_conv} — Converta, redimensione ou comprima.",
                f"{c_imp_emoji} — Importe um ou vários emojis personalizados (até 15) para o servidor.\n"
                f"{c_imp_sticker} — Importe a figurinha de uma mensagem recente ou por ID.\n"
                f"{c_imp_imagen} — Converta qualquer imagem ou GIF em emoji do servidor.",
                f"{c_magik} — Distorção líquida em imagem ou GIF animado.\n"
                f"{c_fx} — Deformação, giro e deepfry.",
                f"{c_rev_spd} — Inverta ou altere a velocidade de vídeo/áudio/GIF.\n"
                f"{c_audio} — Filtros musicais de pitch, reverb e graves.",
            ),
            "de": (
                f"{c_dl} — Videos oder Audio von unterstützten Links laden.\n"
                f"{c_ss} — Screenshots von Posts (X, Bluesky, Mastodon, Reddit) oder Webseiten (inkl. `.onion` via Tor).\n"
                f"{c_cap_meme} — Meme-Texte oder Beschriftungen hinzufügen.\n"
                f"{c_conv} — Konvertieren, skalieren oder komprimieren.",
                f"{c_imp_emoji} — Importiere ein oder mehrere eigene Emojis (bis zu 15) auf den Server.\n"
                f"{c_imp_sticker} — Importiere den Sticker einer letzten Nachricht oder per ID.\n"
                f"{c_imp_imagen} — Wandle jedes Bild oder GIF in ein Server-Emoji um.",
                f"{c_magik} — Verzerrungs-Effekt für Bilder oder animierte GIFs.\n"
                f"{c_fx} — Verformung, Drehung & Deepfry.",
                f"{c_rev_spd} — Video/Audio/GIF rückwärts abspielen oder Tempo ändern.\n"
                f"{c_audio} — Pitch-, Hall- und Bass-Filter.",
            ),
        }
        v1, v2, v3, v4 = media_descs.get(code, media_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3), (h4, v4)]

    if module_key == "community":
        intros = {
            "es": "Herramientas sociales y de automatización para mantener activo el servidor.",
            "en": "Social and server-engagement tools for rankings, roleplay, welcomes & reminders.",
            "fr": "Outils communautaires pour classements, roleplay, bienvenues, tags et rappels.",
            "zh": "用于服务器活跃度、角色扮演、欢迎语、标签与提醒的社区功能。",
            "ja": "ランキング、ロールプレイ、歓迎メッセージ、タグなどのコミュニティ機能。",
            "pt": "Ferramentas sociais e de automação para engajamento do servidor.",
            "de": "Community- und Server-Funktionen für Rankings, Roleplay, Begrüßungen & Erinnerungen.",
        }
        headers = {
            "es": ("Actividad y automatización", "Utilidades personales"),
            "en": ("Activity & automation", "Personal utilities"),
            "fr": ("Activité et automatisation", "Utilitaires personnels"),
            "zh": ("活跃度与自动化", "个人实用功能"),
            "ja": ("アクティビティ・自動化", "個人ユーティリティ"),
            "pt": ("Atividade e automação", "Utilidades pessoais"),
            "de": ("Aktivität & Automatisierung", "Persönliche Helfer"),
        }
        h1, h2 = headers.get(code, headers["es"])
        c_ranking = f"{c('ranking', 'ver')} · {c('ranking', 'servers')} · {c('ranking', 'setup')} · {c('ranking', 'bump')}"
        c_bump = f"{c('bump', 'ranking')} · {c('bump', 'roles')} · {c('bump', 'setup')} · {c('bump', 'ver')}"
        c_roleplay = f"{c('roleplay', 'setup')} · {c('roleplay', 'panel')}"
        c_bienvenida = f"{c('bienvenida', 'setup')} · {c('bienvenida', 'estado')}"
        c_phoney = f"{c('phoney', 'call')} · {c('phoney', 'hangup')} · {c('phoney', 'setup')} · {c('phoney', 'block')}"
        c_tag = f"{c('tag', 'ver')} · {c('tag', 'crear')} · {c('tag', 'listar')}"
        c_reminder = f"{c('reminder', 'crear')} · {c('reminder', 'listar')}"
        c_afk = c("afk")
        c_roll_say = f"{c('roll')} · {c('say')} · {c('color')}"

        comm_descs = {
            "es": (
                f"{c_ranking} — Ranking semanal/mensual en vivo o programado, roles automáticos y bumps.\n"
                f"{c_bump} — Recordatorios y control de bumps del servidor.\n"
                f"{c_roleplay} — Personaje de roleplay con IA en el canal configurado.\n"
                f"{c_bienvenida} — Mensajes de bienvenida personalizados con IA.\n"
                f"{c_phoney} — Llamadas en vivo entre servidores con directorio, webhook e imágenes filtradas (`{p}phoney`, `{p}hangup`).",
                f"{c_tag} — Crea, consulta o administra etiquetas rápidas del servidor.\n"
                f"{c_reminder} — Programa recordatorios personales y alertas automáticas de enfriamientos RPG (`work`, `fish`, `mine`, `explore`).\n"
                f"{c_afk} — Marca tu estado ausente y avisa a quien te mencione.\n"
                f"{c_roll_say} — Sorteo rápido, texto plano y vista previa/info de colores HEX/RGB.",
            ),
            "en": (
                f"{c_ranking} — Live or scheduled weekly/monthly rankings, auto-roles & bump leaderboard.\n"
                f"{c_bump} — Server bump tracking, leaderboard & automatic reminders.\n"
                f"{c_roleplay} — AI roleplay character in a configured channel.\n"
                f"{c_bienvenida} — Custom AI-powered welcome messages.\n"
                f"{c_phoney} — Live cross-server calls with directory, webhooks & filtered images (`{p}phoney`, `{p}hangup`).",
                f"{c_tag} — Create, look up or manage server and global quick tags.\n"
                f"{c_reminder} — Schedule personal timers or RPG cooldown alerts (`work`, `fish`, `mine`, `explore`).\n"
                f"{c_afk} — Set your AFK status and notify anyone who mentions you.\n"
                f"{c_roll_say} — Quick random roll, plain-text relay and HEX/RGB color inspector.",
            ),
            "fr": (
                f"{c_ranking} — Classements hebdo/mensuels en direct, rôles automatiques et bumps.\n"
                f"{c_bump} — Suivi, classement et rappels automatiques de bump.\n"
                f"{c_roleplay} — Personnage de roleplay IA dans le salon configuré.\n"
                f"{c_bienvenida} — Messages de bienvenue personnalisés par IA.\n"
                f"{c_phoney} — Appels en direct entre serveurs avec annuaire, webhook et images filtrées (`{p}phoney`, `{p}hangup`).",
                f"{c_tag} — Crée, consulte ou gère des tags serveur et globaux.\n"
                f"{c_reminder} — Programme des rappels personnels et alertes de recharge RPG (`work`, `fish`, `mine`, `explore`).\n"
                f"{c_afk} — Indique ton absence et avertit ceux qui te mentionnent.\n"
                f"{c_roll_say} — Tirage rapide, texte brut et aperçu/info de couleurs HEX/RGB.",
            ),
            "zh": (
                f"{c_ranking} — 每周/每月活跃排行、自动身份组与顶贴榜。\n"
                f"{c_bump} — 服务器顶贴统计、排行与自动提醒。\n"
                f"{c_roleplay} — 在指定频道配置 AI 角色扮演。\n"
                f"{c_bienvenida} — AI 定制新成员欢迎消息。\n"
                f"{c_phoney} — 跨服务器实时通话，含目录、Webhook 转发与图片安全过滤（`{p}phoney`、`{p}hangup`）。",
                f"{c_tag} — 创建、查询或管理服务器/全局快捷标签。\n"
                f"{c_reminder} — 设置个人定时提醒与 RPG 冷却完成通知（`work`、`fish`、`mine`、`explore`）。\n"
                f"{c_afk} — 设置离开状态并自动回复提及你的成员。\n"
                f"{c_roll_say} — 随机抽选、纯文本发送与 HEX/RGB 颜色信息预览。",
            ),
            "ja": (
                f"{c_ranking} — 週間・月間ランキング、自動ロールとBumpランキング。\n"
                f"{c_bump} — Bump集計・ランキング・自動リマインダー。\n"
                f"{c_roleplay} — 指定チャンネルでのAIロールプレイ設定。\n"
                f"{c_bienvenida} — AIによるカスタム歓迎メッセージ。\n"
                f"{c_phoney} — サーバー間リアルタイム通話（一覧・Webhook中継・画像フィルタ対応、`{p}phoney`・`{p}hangup`）。",
                f"{c_tag} — サーバー・グローバルのクイックタグ作成と管理。\n"
                f"{c_reminder} — 個人リマインダーやRPGクールダウン通知（`work`・`fish`・`mine`・`explore`）を設定。\n"
                f"{c_afk} — 離席状態を設定し、メンション時に自動通知。\n"
                f"{c_roll_say} — ランダム抽選、プレーンテキスト送信、HEX/RGBカラー確認。",
            ),
            "pt": (
                f"{c_ranking} — Ranking semanal/mensal ao vivo, cargos automáticos e bumps.\n"
                f"{c_bump} — Controle, ranking e lembretes automáticos de bump.\n"
                f"{c_roleplay} — Personagem de roleplay com IA no canal configurado.\n"
                f"{c_bienvenida} — Mensagens de boas-vindas personalizadas com IA.\n"
                f"{c_phoney} — Chamadas ao vivo entre servidores com diretório, webhook e imagens filtradas (`{p}phoney`, `{p}hangup`).",
                f"{c_tag} — Crie, consulte ou gerencie tags rápidas do servidor ou globais.\n"
                f"{c_reminder} — Agende lembretes pessoais e alertas de recarga RPG (`work`, `fish`, `mine`, `explore`).\n"
                f"{c_afk} — Defina seu status ausente e avise quem mencionar você.\n"
                f"{c_roll_say} — Sorteio rápido, texto simples e inspetor de cores HEX/RGB.",
            ),
            "de": (
                f"{c_ranking} — Wöchentliche/monatliche Rankings, automatische Rollen & Bumps.\n"
                f"{c_bump} — Server-Bump-Tracking, Rangliste & automatische Erinnerungen.\n"
                f"{c_roleplay} — KI-Roleplay-Charakter im eingerichteten Kanal.\n"
                f"{c_bienvenida} — Personalisierte KI-Willkommensnachrichten.\n"
                f"{c_phoney} — Live-Anrufe zwischen Servern mit Verzeichnis, Webhook & Bildfilter (`{p}phoney`, `{p}hangup`).",
                f"{c_tag} — Erstelle, suche oder verwalte Server- und globale Tags.\n"
                f"{c_reminder} — Plane persönliche Erinnerungen & RPG-Cooldown-Alarme (`work`, `fish`, `mine`, `explore`).\n"
                f"{c_afk} — Setze deinen AFK-Status und informiere bei Erwähnungen.\n"
                f"{c_roll_say} — Zufallsauswahl, Klartext-Nachricht und HEX/RGB-Farbvorschau.",
            ),
        }
        v1, v2 = comm_descs.get(code, comm_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2)]

    if module_key == "economy":
        intros = {
            "es": "Economía híbrida (Créditos/Shards globales + monedas locales del servidor), tiendas e inventario, y niveles XP.",
            "en": "Hybrid economy (global Credits/Shards + local server currency), shops, inventory & XP levels.",
            "fr": "Économie hybride (Crédits/Shards globaux + monnaie locale), boutiques, inventaire et niveaux XP.",
            "zh": "混合经济系统（全局积分/碎片 + 服务器本地货币）、商店、背包与经验等级。",
            "ja": "ハイブリッド経済（グローバル通貨＋サーバー独自通貨）、ショップ、インベントリ、XPレベル。",
            "pt": "Economia híbrida (Créditos/Shards globais + moeda local do servidor), lojas, inventário e níveis XP.",
            "de": "Hybrid-Wirtschaft (globale Credits/Shards + lokale Server-Währung), Shops, Inventar & XP-Level.",
        }
        headers = {
            "es": ("Economía (/eco)", "Tienda e inventario (/shop) y XP (/xp)", f"Atajos rápidos (`{p}`)"),
            "en": ("Economy (/eco)", "Shop & inventory (/shop) & XP (/xp)", f"Prefix shortcuts (`{p}`)"),
            "fr": ("Économie (/eco)", "Boutique (/shop) et XP (/xp)", f"Raccourcis (`{p}`)"),
            "zh": ("经济 (/eco)", "商店 (/shop) 与经验 (/xp)", f"快捷指令（`{p}`）"),
            "ja": ("経済 (/eco)", "ショップ (/shop)・XP (/xp)", f"ショートカット（`{p}`）"),
            "pt": ("Economia (/eco)", "Loja (/shop) e XP (/xp)", f"Atalhos rápidos (`{p}`)"),
            "de": ("Wirtschaft (/eco)", "Shop (/shop) & XP (/xp)", f"Kürzel (`{p}`)"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_eco_g = f"{c('eco', 'daily')} · {c('eco', 'balance')} · {c('eco', 'quest')}"
        c_eco_act = f"{c('eco', 'work')} · {c('eco', 'adventure')} · {c('eco', 'crime')} · {c('eco', 'rob')}"
        c_eco_bank = f"{c('eco', 'deposit')} · {c('eco', 'withdraw')} · {c('eco', 'income')}"
        c_eco_adm = f"{c('eco', 'setup')} · {c('eco', 'admin')}"
        c_shop_u = f"{c('shop', 'global')} · {c('shop', 'server')} · {c('shop', 'buy')} · {c('shop', 'use')} · {c('shop', 'inv')}"
        c_shop_adm = c("shop", "admin")
        c_xp = f"{c('xp', 'perfil')} · {c('xp', 'estilo')} · {c('xp', 'top')} · {c('xp', 'roles')} · {c('xp', 'config')}"
        shortcuts = (
            f"`{p}bal` · `{p}daily` · `{p}work` · `{p}adv` · `{p}crime` · `{p}rob` · "
            f"`{p}dep` · `{p}with` · `{p}income` · `{p}quest` · `{p}shop` · `{p}inv` · `{p}xp` · `{p}rank`"
        )
        eco_descs = {
            "es": (
                f"{c_eco_g} — Recompensa diaria, saldo global/local y misiones diarias.\n"
                f"{c_eco_act} — Trabaja, explora, arriesga en crimen o asalta efectivo local.\n"
                f"{c_eco_bank} — Banco local e ingresos periódicos por rol.\n"
                f"{c_eco_adm} — Configura economía local, moneda, lore `[MAX]` y boost de XP local (admins).",
                f"{c_shop_u} — Tienda global (huevos, cajas misteriosas, cosméticos con vista previa)/local e inventario.\n"
                f"{c_shop_adm} — Crea o elimina artículos de la tienda del servidor (admins).\n"
                f"{c_xp} — Tarjeta XP PNG, estilo personalizado (color, modo oscuro, 4 insignias, fondo propio), tops y roles.",
                shortcuts,
            ),
            "en": (
                f"{c_eco_g} — Daily reward, global/local balances & daily quests.\n"
                f"{c_eco_act} — Work, adventure, crime or heist local server cash.\n"
                f"{c_eco_bank} — Local bank deposits/withdrawals & role income.\n"
                f"{c_eco_adm} — Configure local economy, currency, `[MAX]` custom lore & local XP boost (admins).",
                f"{c_shop_u} — Global/server shops (eggs, mystery crates, live cosmetic preview), use & inventory.\n"
                f"{c_shop_adm} — Create or remove custom server shop items (admins).\n"
                f"{c_xp} — Dynamic XP card PNG, custom styling (accent, dark mode, 4 badges, photo bg), rankings & level roles.",
                shortcuts,
            ),
            "fr": (
                f"{c_eco_g} — Récompense quotidienne, solde global/local et quêtes.\n"
                f"{c_eco_act} — Travail, aventure, crime ou braquage en monnaie locale.\n"
                f"{c_eco_bank} — Dépôt, retrait bancaire et revenus de rôle.\n"
                f"{c_eco_adm} — Configuration de l'économie locale, lore `[MAX]` et boost XP local (admins).",
                f"{c_shop_u} — Boutiques globale/serveur (œufs, caisses mystères, aperçu cosmétique), usage et inventaire.\n"
                f"{c_shop_adm} — Gérer les articles de la boutique serveur (admins).\n"
                f"{c_xp} — Carte XP PNG, style personnalisé (couleur, mode sombre, 4 badges, fond), classements et rôles.",
                shortcuts,
            ),
            "zh": (
                f"{c_eco_g} — 每日签到、全局/本地余额与每日任务。\n"
                f"{c_eco_act} — 打工、冒险、高风险行动与本地掠夺。\n"
                f"{c_eco_bank} — 本地银行存取款与身份组周期收益。\n"
                f"{c_eco_adm} — 配置本地经济、文案 `[MAX]` 与服务器经验加成（管理员）。",
                f"{c_shop_u} — 全局/服务器商店（宠物蛋、神秘宝箱、外观实时预览）、使用与背包。\n"
                f"{c_shop_adm} — 管理服务器自定义商店物品（管理员）。\n"
                f"{c_xp} — 动态 XP 卡片、个性化外观（强调色、深色模式、4 徽章、自定义背景）、榜单与等级身份组。",
                shortcuts,
            ),
            "ja": (
                f"{c_eco_g} — デイリー報酬、残高確認、デイリークエスト。\n"
                f"{c_eco_act} — 労働、冒険、ハイリスク行動、ローカル現金強奪。\n"
                f"{c_eco_bank} — 銀行への預入・引出とロール収入。\n"
                f"{c_eco_adm} — サーバー経済・カスタム文言 `[MAX]`・ローカルXPブースト設定（管理者）。",
                f"{c_shop_u} — グローバル/サーバーショップ（卵・ミステリー箱・外観プレビュー）、使用、持ち物。\n"
                f"{c_shop_adm} — サーバーショップ商品の管理（管理者）。\n"
                f"{c_xp} — XPカードPNG、カードスタイル（配色・ダークモード・4バッジ・背景画像）、ランキング、レベルロール。",
                shortcuts,
            ),
            "pt": (
                f"{c_eco_g} — Recompensa diária, saldo global/local e missões.\n"
                f"{c_eco_act} — Trabalhe, aventure-se, arrisque no crime ou saqueie.\n"
                f"{c_eco_bank} — Banco local e renda periódica por cargo.\n"
                f"{c_eco_adm} — Configure economia local, moeda, lore `[MAX]` e boost de XP local (admins).",
                f"{c_shop_u} — Lojas global/servidor (ovos, caixas misteriosas, prévia de cosméticos), uso e inventário.\n"
                f"{c_shop_adm} — Crie ou remova itens da loja do servidor (admins).\n"
                f"{c_xp} — Cartão XP PNG, estilo visual (cor, modo escuro, 4 insígnias, fundo próprio), rankings e cargos.",
                shortcuts,
            ),
            "de": (
                f"{c_eco_g} — Tagesbelohnung, Kontostand & tägliche Quests.\n"
                f"{c_eco_act} — Arbeit, Abenteuer, Risiko-Jobs & lokale Beutezüge.\n"
                f"{c_eco_bank} — Bank-Ein-/Auszahlung & Rollen-Einkommen.\n"
                f"{c_eco_adm} — Server-Wirtschaft, `[MAX]`-Texte & lokaler XP-Boost konfigurieren (Admins).",
                f"{c_shop_u} — Globaler/Server-Shop (Eier, Mystery-Kisten, Kosmetik-Vorschau), Nutzung & Inventar.\n"
                f"{c_shop_adm} — Eigene Server-Shop-Items verwalten (Admins).\n"
                f"{c_xp} — XP-Karte PNG, Kartenstil (Akzentfarbe, Dark Mode, 4 Abzeichen, eigenes Bild), Tops & Level-Rollen.",
                shortcuts,
            ),
        }
        v1, v2, v3 = eco_descs.get(code, eco_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "rpg":
        intros = {
            "es": "Adopta, entrena y combate con mascotas coleccionables, pesca especies raras y juega en el casino o dados.",
            "en": "Adopt, train & battle collectible pets, catch rare fish & play dice or casino minigames.",
            "fr": "Adopte, entraîne et fais combattre tes familiers, pêche des espèces rares et joue aux mini-jeux.",
            "zh": "领养、训练与对战收藏宠物，钓取稀有鱼类，畅玩骰子与休闲小游戏。",
            "ja": "ペットの育成・探索・PvPバトル、レア魚釣り、ダイス＆カジノミニゲーム。",
            "pt": "Adote, treine e batalhe com pets colecionáveis, pesque espécies raras e jogue dados ou cassino.",
            "de": "Adoptiere, trainiere & kämpfe mit Sammel-Haustieren, angle seltene Fische & spiele Minispiele.",
        }
        headers = {
            "es": ("Mascotas (/pet)", "Pesca y minijuegos (/play)", f"Atajos rápidos (`{p}`)"),
            "en": ("Pets (/pet)", "Fishing & minigames (/play)", f"Prefix shortcuts (`{p}`)"),
            "fr": ("Familiers (/pet)", "Pêche et mini-jeux (/play)", f"Raccourcis (`{p}`)"),
            "zh": ("宠物 (/pet)", "钓鱼与小游戏 (/play)", f"快捷指令（`{p}`）"),
            "ja": ("ペット (/pet)", "釣り・ミニゲーム (/play)", f"ショートカット（`{p}`）"),
            "pt": ("Pets (/pet)", "Pesca e minijogos (/play)", f"Atalhos rápidos (`{p}`)"),
            "de": ("Haustiere (/pet)", "Angeln & Minispiele (/play)", f"Kürzel (`{p}`)"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_pet_ui = f"{c('pet', 'panel')} · {c('pet', 'dex')} · {c('pet', 'estilo')}"
        c_pet_stat = f"{c('pet', 'train')} · {c('pet', 'untrain')}"
        c_pet_act = f"{c('pet', 'explore')} · {c('pet', 'battle')}"
        c_play_f = f"{c('play', 'fish')} · {c('play', 'mine')} · {c('play', 'dice')} · {c('play', 'userbattle')}"
        c_play_c = f"{c('play', 'slots')} · {c('play', 'blackjack')} · {c('play', 'roulette')}"
        shortcuts = (
            f"`{p}pet` · `{p}petdex` · `{p}explore` · `{p}battle` · `{p}fight` · `{p}userbattle` · "
            f"`{p}fish` · `{p}mine` · `{p}dice` · `{p}slots` · `{p}bj` · `{p}roulette` · `{p}rl`"
        )
        rpg_descs = {
            "es": (
                f"{c_pet_ui} — Panel interactivo de tu mascota, PetDex 5x5 y variantes visuales/avatar (`shiny`, `monocroma`, `invertida`).\n"
                f"{c_pet_stat} — Reparte o reinicia puntos en ATK, DEF, CAZA y RES.\n"
                f"{c_pet_act} — Explora 9 zonas (incl. 3 galácticas y 2 ranuras `[ULTRA]`) o combate en arena PvP.",
                f"{c_play_f} — Pesca y minería en 4 zonas (vitrinas 5×5 de 24 peces y 24 minerales raros + cajas) y dados (`4d6+6`).\n"
                f"{c_play_c} — Tragaperras, Blackjack interactivo y Ruleta multijugador (local o global).",
                shortcuts,
            ),
            "en": (
                f"{c_pet_ui} — Interactive pet panel, 5x5 PetDex & cosmetic variants/avatar (`shiny`, `monocroma`, `invertida`).\n"
                f"{c_pet_stat} — Allocate or reset stat points across ATK, DEF, HUNT & RES.\n"
                f"{c_pet_act} — Explore 9 zones (incl. 3 galactic & 2 `[ULTRA]` slots) or battle in PvP arena.",
                f"{c_play_f} — Fishing & mining across 4 zones (5×5 showcases of 24 rare fish & 24 rare minerals + crates) & RPG dice (`4d6+6`).\n"
                f"{c_play_c} — Instant Slots, interactive Blackjack & multiplayer Roulette.",
                shortcuts,
            ),
            "fr": (
                f"{c_pet_ui} — Panneau du familier actif, PetDex 5x5 et variantes visuelles/avatar (`shiny`, `monocroma`, `invertida`).\n"
                f"{c_pet_stat} — Entraîne ou réinitialise ATK, DEF, CHASSE et RES.\n"
                f"{c_pet_act} — Explore 9 zones (dont 3 galactiques et 2 emplacements `[ULTRA]`) ou combats PvP.",
                f"{c_play_f} — Pêche et minage sur 4 zones (vitrines 5×5 de 24 poissons et 24 minéraux rares + caisses) et dés (`4d6+6`).\n"
                f"{c_play_c} — Machines à sous, Blackjack interactif et Roulette multijoueur.",
                shortcuts,
            ),
            "zh": (
                f"{c_pet_ui} — 宠物交互面板、5x5 图鉴与外观变体/自定义头像（`shiny`、`monocroma`、`invertida`）。\n"
                f"{c_pet_stat} — 分配或重置 ATK、DEF、HUNT、RES 属性点。\n"
                f"{c_pet_act} — 探索 9 大区域（含 3 个星系区与 `[ULTRA]` 双槽位）或参与 PvP 对战。",
                f"{c_play_f} — 4 大区域钓鱼与挖矿（24 种稀有鱼 + 24 种稀有矿物 5×5 展柜与宝箱）及 RPG 掷骰（`4d6+6`）。\n"
                f"{c_play_c} — 老虎机、交互式 21 点与多人轮盘。",
                shortcuts,
            ),
            "ja": (
                f"{c_pet_ui} — ペット管理パネル、5x5 PetDex図鑑、見た目バリアント・画像設定（`shiny`・`monocroma`・`invertida`）。\n"
                f"{c_pet_stat} — ATK・DEF・HUNT・RES のステータス振分とリセット。\n"
                f"{c_pet_act} — 9エリア探索（銀河3エリア・`[ULTRA]` 2枠同時対応）やPvPアリーナ対戦。",
                f"{c_play_f} — 4エリア対応の釣り＆採掘（レア魚24種・レア鉱物24種の5×5図鑑＆箱ドロップ）とRPGダイス（`4d6+6`）。\n"
                f"{c_play_c} — スロット、ブラックジャック、マルチプレイ・ルーレット。",
                shortcuts,
            ),
            "pt": (
                f"{c_pet_ui} — Painel do pet ativo, PetDex 5x5 e variantes visuais/avatar (`shiny`, `monocroma`, `invertida`).\n"
                f"{c_pet_stat} — Distribua ou reinicie pontos em ATK, DEF, CAÇA e RES.\n"
                f"{c_pet_act} — Explore 9 zonas (incl. 3 galácticas e 2 vagas `[ULTRA]`) ou batalhe na arena PvP.",
                f"{c_play_f} — Pesca e mineração em 4 zonas (vitrines 5×5 de 24 peixes e 24 minerais raros + caixas) e dados (`4d6+6`).\n"
                f"{c_play_c} — Caça-níqueis, Blackjack interativo e Roleta multijogador.",
                shortcuts,
            ),
            "de": (
                f"{c_pet_ui} — Haustier-Panel, 5x5 PetDex & visuelle Varianten/Avatar (`shiny`, `monocroma`, `invertida`).\n"
                f"{c_pet_stat} — Punkte auf ATK, DEF, JAGD & RES verteilen oder zurücksetzen.\n"
                f"{c_pet_act} — 9 Zonen erkunden (inkl. 3 galaktischer & 2 `[ULTRA]`-Slots) oder PvP-Arena kämpfen.",
                f"{c_play_f} — Angeln & Bergbau in 4 Zonen (5×5-Vitrinen mit 24 seltenen Fischen & 24 Mineralien + Kisten) & Würfel (`4d6+6`).\n"
                f"{c_play_c} — Slots, interaktives Blackjack & Mehrspieler-Roulette.",
                shortcuts,
            ),
        }
        v1, v2, v3 = rpg_descs.get(code, rpg_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "info":
        intros = {
            "es": "Inspección rápida de usuarios, servidor, roles, canales y mensajes eliminados o editados.",
            "en": "Quick lookup for avatars, banners, user/server details, history & deleted/edited messages.",
            "fr": "Consultation rapide des avatars, bannières, profils, serveur et messages supprimés/modifiés.",
            "zh": "快速查看头像、横幅、用户/服务器资料、变更历史以及撤回/编辑消息。",
            "ja": "アバター、バナー、ユーザー・サーバー情報、履歴、削除・編集メッセージの確認。",
            "pt": "Consulta rápida de avatares, banners, perfis, servidor, histórico e snipe.",
            "de": "Schnellabfrage für Avatare, Banner, Nutzer-/Server-Infos, Verlauf & Snipe.",
        }
        headers = {
            "es": ("Perfiles y medios", "Información del servidor", "Historial y Snipe"),
            "en": ("Profiles & media", "Server info", "History & Snipe"),
            "fr": ("Profils et médias", "Infos serveur", "Historique et Snipe"),
            "zh": ("头像与资料", "服务器信息", "历史与抓取"),
            "ja": ("プロフィール・画像", "サーバー情報", "履歴・スナイプ"),
            "pt": ("Perfis e mídia", "Info do servidor", "Histórico e Snipe"),
            "de": ("Profile & Medien", "Server-Info", "Verlauf & Snipe"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_av_ban = f"{c('info', 'avatar')} · {c('info', 'banner')}"
        c_uinfo = c("info", "usuario")
        c_srv = f"{c('info', 'servidor')} · {c('info', 'rol')} · {c('info', 'canal')}"
        c_hist = f"{c('info', 'names')} · {c('info', 'avatars')} · {c('info', 'privacidad')}"
        c_snipe = c("snipe")

        info_descs = {
            "es": (
                f"{c_av_ban} — Muestra y descarga el avatar o banner en alta resolución.\n"
                f"{c_uinfo} — Ficha detallada del usuario, roles y fechas.",
                f"{c_srv} — Estadísticas y permisos de servidor, roles y canales.",
                f"{c_hist} — Historial de nombres, tarjeta 5×5 de avatares y bloqueo/borrado de privacidad.\n"
                f"{c_snipe} — Recupera el último mensaje borrado o editado (`tipo:editado` / `{p}editsnipe`).",
            ),
            "en": (
                f"{c_av_ban} — View and download full-resolution user/server avatars and banners.\n"
                f"{c_uinfo} — Detailed user profile, roles, badges & dates.",
                f"{c_srv} — Server, role & channel statistics and permissions.",
                f"{c_hist} — Username history, 5×5 avatar grid & privacy opt-out/wipe.\n"
                f"{c_snipe} — Recover the latest deleted or edited message (`tipo:editado` / `{p}editsnipe`).",
            ),
            "fr": (
                f"{c_av_ban} — Affiche et télécharge l'avatar ou la bannière en HD.\n"
                f"{c_uinfo} — Fiche détaillée d'un utilisateur, rôles et dates.",
                f"{c_srv} — Statistiques et permissions serveur, rôles et salons.",
                f"{c_hist} — Historique des pseudos, grille 5×5 d'avatars et confidentialité.\n"
                f"{c_snipe} — Récupère le dernier message supprimé ou modifié (`tipo:editado` / `{p}editsnipe`).",
            ),
            "zh": (
                f"{c_av_ban} — 查看并下载高清头像或横幅。\n"
                f"{c_uinfo} — 查看用户详细资料、身份组与加入时间。",
                f"{c_srv} — 查看服务器、身份组与频道统计及权限。",
                f"{c_hist} — 历史昵称、5×5 头像网格卡片与隐私屏蔽/清除。\n"
                f"{c_snipe} — 抓取频道最新删除或编辑的消息（`tipo:editado` / `{p}editsnipe`）。",
            ),
            "ja": (
                f"{c_av_ban} — 高画質アバター・バナーを表示・保存。\n"
                f"{c_uinfo} — ユーザー詳細情報・ロール・参加日を表示。",
                f"{c_srv} — サーバー・ロール・チャンネルの統計と権限。",
                f"{c_hist} — 名前履歴、5×5 アバターカード、プライバシー非表示・削除。\n"
                f"{c_snipe} — チャンネルの最新削除・編集メッセージを取得（`tipo:editado` / `{p}editsnipe`）。",
            ),
            "pt": (
                f"{c_av_ban} — Veja e baixe avatar ou banner em alta resolução.\n"
                f"{c_uinfo} — Ficha detalhada do usuário, cargos e datas.",
                f"{c_srv} — Estatísticas e permissões de servidor, cargos e canais.",
                f"{c_hist} — Histórico de nomes, card 5×5 de avatares e controle de privacidade.\n"
                f"{c_snipe} — Recupera a última mensagem apagada ou editada (`tipo:editado` / `{p}editsnipe`).",
            ),
            "de": (
                f"{c_av_ban} — Avatar oder Banner in voller Auflösung anzeigen & laden.\n"
                f"{c_uinfo} — Detailliertes Nutzerprofil, Rollen & Daten.",
                f"{c_srv} — Server-, Rollen- & Kanal-Statistiken und Rechte.",
                f"{c_hist} — Namensverlauf, 5×5-Avatar-Raster & Datenschutz-Sperre/Löschung.\n"
                f"{c_snipe} — Letzte gelöschte oder bearbeitete Nachricht (`tipo:editado` / `{p}editsnipe`).",
            ),
        }
        v1, v2, v3 = info_descs.get(code, info_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "mod":
        intros = {
            "es": "Suite completa de moderación, protección automática y auditoría para el equipo staff.",
            "en": "Complete moderation, automated protection & audit suite for server staff.",
            "fr": "Suite complète de modération, protection automatique et journal d'audit.",
            "zh": "面向服务器管理员的完整审核、自动防护与审计套件。",
            "ja": "スタッフ向けのモデレーション・自動保護・監査ログ機能一式。",
            "pt": "Suíte completa de moderação, proteção automática e auditoria para a equipe.",
            "de": "Komplette Moderations-, AutoMod- und Audit-Suite für Server-Teams.",
        }
        headers = {
            "es": ("Sanciones y atajos", "Gestión de canal y avisos", "Auditoría e IA"),
            "en": ("Sanctions & shortcuts", "Channel & warning tools", "Audit & AI"),
            "fr": ("Sanctions et raccourcis", "Salons et avertissements", "Audit et IA"),
            "zh": ("处罚与快捷指令", "频道与警告管理", "审计与 AI"),
            "ja": ("処罰・ショートカット", "チャンネル・警告管理", "監査・AI分析"),
            "pt": ("Sanções e atalhos", "Canal e avisos", "Auditoria e IA"),
            "de": ("Sanktionen & Kürzel", "Kanal- & Warn-Tools", "Audit & KI"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_sanctions = (
            f"{c('mod', 'ban')} · {c('mod', 'unban')} · {c('mod', 'kick')} · "
            f"{c('mod', 'aislar')} · {c('mod', 'desaislar')}"
        )
        c_shortcuts = f"`{p}ban` · `{p}kick` · `{p}aislar`"
        c_warns = f"{c('mod', 'warn')} · {c('mod', 'warnings')} · {c('mod', 'clearwarnings')}"
        c_ch = f"{c('mod', 'purge')} · {c('mod', 'slowmode')} · {c('mod', 'lock')} · {c('mod', 'unlock')}"
        c_hist = c("mod", "historial")
        c_analizar = c("mod", "analizar")
        c_auto_audit = f"{c('mod', 'automod')} · {c('mod', 'auditlog')} · {c('mod', 'rankingservers')}"

        mod_descs = {
            "es": (
                f"{c_sanctions} — Sanciones con motivo y registro.\n"
                f"{c_shortcuts} — Atajos rápidos de moderación directa.",
                f"{c_warns} — Sistema de advertencias por usuario.\n"
                f"{c_ch} — Limpieza masiva (`{prefix}purge`/`{prefix}clean` hasta 500 o `max` con filtros), slowmode y bloqueo.",
                f"{c_hist} — Consulta el historial de sanciones de un miembro.\n"
                f"{c_analizar} — Análisis asistido por IA del comportamiento reciente.\n"
                f"{c_auto_audit} — Reglas automáticas y canal de auditoría.",
            ),
            "en": (
                f"{c_sanctions} — Sanctions with reason & case log.\n"
                f"{c_shortcuts} — Direct moderation shortcuts.",
                f"{c_warns} — Per-user warning management.\n"
                f"{c_ch} — Bulk delete (`{prefix}purge`/`{prefix}clean` up to 500 or `max` with filters), slowmode & lock.",
                f"{c_hist} — Browse moderation case history.\n"
                f"{c_analizar} — AI-assisted safety audit of recent channel messages.\n"
                f"{c_auto_audit} — Automated moderation rules & audit log channel.",
            ),
            "fr": (
                f"{c_sanctions} — Sanctions avec motif et dossier.\n"
                f"{c_shortcuts} — Raccourcis de modération directe.",
                f"{c_warns} — Gestion des avertissements par membre.\n"
                f"{c_ch} — Purge, mode lent et verrouillage de salon.",
                f"{c_hist} — Historique des sanctions du serveur.\n"
                f"{c_analizar} — Audit IA des messages récents du salon.\n"
                f"{c_auto_audit} — Modération automatique et salon d'audit.",
            ),
            "zh": (
                f"{c_sanctions} — 带原因与记录的封禁、踢出与禁言。\n"
                f"{c_shortcuts} — 快捷管理处罚指令。",
                f"{c_warns} — 成员警告记录与清理。\n"
                f"{c_ch} — 批量清屏、慢速模式与锁定频道。",
                f"{c_hist} — 查看服务器管理处罚历史。\n"
                f"{c_analizar} — AI 辅助分析频道近期风险。\n"
                f"{c_auto_audit} — 配置自动审核与审计日志频道。",
            ),
            "ja": (
                f"{c_sanctions} — 理由・履歴付きの処罰コマンド。\n"
                f"{c_shortcuts} — ダイレクトモデレーションショートカット。",
                f"{c_warns} — ユーザー別の警告管理。\n"
                f"{c_ch} — 一括削除・低速モード・チャンネルロック。",
                f"{c_hist} — モデレーション履歴を参照。\n"
                f"{c_analizar} — AIによる直近メッセージの安全監査。\n"
                f"{c_auto_audit} — AutoModと監査ログチャンネル設定。",
            ),
            "pt": (
                f"{c_sanctions} — Sanções com motivo e registro.\n"
                f"{c_shortcuts} — Atalhos rápidos de moderação direta.",
                f"{c_warns} — Sistema de advertências por membro.\n"
                f"{c_ch} — Limpeza em massa, modo lento e bloqueio.",
                f"{c_hist} — Histórico de casos de moderação.\n"
                f"{c_analizar} — Auditoria IA das mensagens recentes do canal.\n"
                f"{c_auto_audit} — AutoMod IA e canal de registro de auditoria.",
            ),
            "de": (
                f"{c_sanctions} — Sanktionen mit Grund & Fallnummer.\n"
                f"{c_shortcuts} — Direkte Moderations-Kurzbefehle.",
                f"{c_warns} — Verwarnungssystem pro Mitglied.\n"
                f"{c_ch} — Massenlöschung, Slowmode & Kanalsperre.",
                f"{c_hist} — Moderationsverlauf einsehen.\n"
                f"{c_analizar} — KI-gestützte Sicherheitsanalyse aktueller Nachrichten.\n"
                f"{c_auto_audit} — Automatische Moderation & Audit-Log-Kanal.",
            ),
        }
        v1, v2, v3 = mod_descs.get(code, mod_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "security":
        intros = {
            "es": "Protección avanzada contra ataques, verificación de miembros y automatización de roles.",
            "en": "Advanced server protection against attacks, member verification & role automation.",
            "fr": "Protection avancée contre les raids/nukes, vérification et automatisation des rôles.",
            "zh": "高级防破坏与防突袭安全防护、成员验证与身份组自动化。",
            "ja": "高度なアンチヌーク・アンチレイド保護、認証、ロール自動化機能。",
            "pt": "Proteção avançada contra ataques, verificação de membros e automação de cargos.",
            "de": "Erweiterter Schutz gegen Nukes/Raids, Mitglieder-Verifizierung & Rollen-Automatisierung.",
        }
        headers = {
            "es": ("Defensa y seguridad", "Verificación y filtros", "Automatización y permisos"),
            "en": ("Defense & security", "Verification & filters", "Automation & permissions"),
            "fr": ("Défense et sécurité", "Vérification et filtres", "Automatisation et permissions"),
            "zh": ("安全防御", "验证与过滤", "自动化与权限"),
            "ja": ("セキュリティ防御", "認証・フィルター", "自動化・権限管理"),
            "pt": ("Defesa e segurança", "Verificação e filtros", "Automação e permissões"),
            "de": ("Abwehr & Sicherheit", "Verifizierung & Filter", "Automatisierung & Rechte"),
        }
        h1, h2, h3 = headers.get(code, headers["es"])
        c_seg = f"{c('seguridad', 'estado')} · {c('seguridad', 'instalar')}"
        c_anti = f"{c('antinuke', 'panel')} · {c('antiraid', 'panel')}"
        c_gbl = f"{c('antinuke', 'blacklist')} · {c('antinuke', 'bots_no_verificados')}"
        c_wl_sk = f"{c('whitelist', 'listar')} · {c('skeleton', 'guardar')}"
        c_filtro = f"{c('filtro', 'estado')} · {c('filtro', 'flood')} · {c('filtro', 'menciones')}"
        c_verif = c("verificar", "setup")
        c_auto = f"{c('autoresponder', 'agregar')} · {c('autorole', 'agregar')}"
        c_perm_rol = f"{c('permisos', 'listar')} · {c('rol', 'dar')} · {c('rol', 'quitar')}"
        c_massrole = f"{c('rol', 'todos')} · {c('rol', 'humanos')} · {c('rol', 'bots')}"

        sec_descs = {
            "es": (
                f"{c_seg} — Panel central y estado de las protecciones del servidor.\n"
                f"{c_anti} — Antinuke total (canales, roles admin, timeouts, emojis, webhooks, integraciones) y antiraid.\n"
                f"{c_gbl} — Blacklist Global automática (bots y User Apps de raid) y bloqueo de bots no verificados.\n"
                f"{c_wl_sk} — Whitelist virtual granular para staff y copias de estructura.",
                f"{c_filtro} — Anti-flood, menciones masivas, antiscam, invitaciones, enlaces y palabras.\n"
                f"{c_verif} — Sistema de verificación de nuevos miembros antes de acceder.",
                f"{c_auto} — Respuestas automáticas y roles al entrar.\n"
                f"{c_perm_rol} — Control granular de permisos y gestión rápida de roles.\n"
                f"{c_massrole} — Asigna o retira un rol en masa a humanos, bots o todos.",
            ),
            "en": (
                f"{c_seg} — Central security dashboard and server protection status.\n"
                f"{c_anti} — Full antinuke (channels, admin roles, timeouts, emojis, webhooks, integrations) & antiraid.\n"
                f"{c_gbl} — Automatic Global Blacklist (raid bots & User Apps) and unverified bot blocking.\n"
                f"{c_wl_sk} — Granular virtual staff whitelist and server structure snapshots.",
                f"{c_filtro} — Anti-flood, mass mentions, anti-scam, invite, link & word filters.\n"
                f"{c_verif} — Member verification flow for new joins.",
                f"{c_auto} — Keyword auto-replies and join auto-roles.\n"
                f"{c_perm_rol} — Granular command permissions & quick role management.\n"
                f"{c_massrole} — Bulk add or remove a role for humans, bots or everyone.",
            ),
            "fr": (
                f"{c_seg} — Tableau de bord sécurité et état des protections.\n"
                f"{c_anti} — Anti-nuke complet (salons, rôles admin, timeouts, webhooks, intégrations) et anti-raid.\n"
                f"{c_gbl} — Liste noire globale automatique (bots & User Apps) et bots non vérifiés.\n"
                f"{c_wl_sk} — Liste blanche virtuelle et sauvegardes de structure.",
                f"{c_filtro} — Anti-flood, mentions massives, anti-scam, liens et mots interdits.\n"
                f"{c_verif} — Vérification des nouveaux membres à l'arrivée.",
                f"{c_auto} — Réponses automatiques et rôles à l'entrée.\n"
                f"{c_perm_rol} — Permissions fines et gestion rapide des rôles.\n"
                f"{c_massrole} — Ajoute ou retire un rôle en masse (humains, bots ou tous).",
            ),
            "zh": (
                f"{c_seg} — 服务器安全总览与防护面板。\n"
                f"{c_anti} — 全面反破坏（频道、管理员身份组、禁言、Webhook、集成）与反突袭。\n"
                f"{c_gbl} — 自动全局黑名单（恶意机器人与 User Apps）及未验证机器人拦截。\n"
                f"{c_wl_sk} — 细粒度虚拟白名单与服务器结构快照。",
                f"{c_filtro} — 反刷屏、防大量提及、反诈骗、链接与关键词过滤。\n"
                f"{c_verif} — 新成员入群验证系统。",
                f"{c_auto} — 关键词自动回复与入群自动身份组。\n"
                f"{c_perm_rol} — 精细权限控制与快捷身份组管理。\n"
                f"{c_massrole} — 批量为人类、机器人或全体成员添加/移除身份组。",
            ),
            "ja": (
                f"{c_seg} — サーバー保護状況の中央ダッシュボード。\n"
                f"{c_anti} — 総合アンチヌーク（チャンネル・管理者ロール・タイムアウト・Webhook・連携）とアンチレイド。\n"
                f"{c_gbl} — 自動グローバルブラックリスト（荒らしBot・User App）と未認証Bot遮断。\n"
                f"{c_wl_sk} — 仮想ホワイトリストと構造バックアップ。",
                f"{c_filtro} — 連投防止、大量メンション防止、詐欺・リンク・禁止語フィルター。\n"
                f"{c_verif} — 新規参加メンバー向けの認証システム。",
                f"{c_auto} — 自動応答と参加時の自動ロール付与。\n"
                f"{c_perm_rol} — 細かな権限設定とロールのクイック管理。\n"
                f"{c_massrole} — 人間・Bot・全員へロールを一括付与または解除。",
            ),
            "pt": (
                f"{c_seg} — Painel central e estado das proteções do servidor.\n"
                f"{c_anti} — Antinuke completo (canais, cargos admin, timeouts, webhooks, integrações) e antiraid.\n"
                f"{c_gbl} — Blacklist Global automática (bots e User Apps de raid) e bots não verificados.\n"
                f"{c_wl_sk} — Whitelist virtual granular e snapshots de estrutura.",
                f"{c_filtro} — Anti-flood, menções em massa, antiscam, convites, links e palavras.\n"
                f"{c_verif} — Verificação de novos membros antes do acesso.",
                f"{c_auto} — Respostas automáticas e cargos ao entrar.\n"
                f"{c_perm_rol} — Controle de permissões e gestão rápida de cargos.\n"
                f"{c_massrole} — Adiciona ou remove um cargo em massa para humanos, bots ou todos.",
            ),
            "de": (
                f"{c_seg} — Zentrales Sicherheits-Dashboard und Schutzstatus.\n"
                f"{c_anti} — Vollständiger Antinuke (Kanäle, Admin-Rollen, Timeouts, Webhooks, Integrationen) & Antiraid.\n"
                f"{c_gbl} — Automatische globale Blacklist (Raid-Bots & User Apps) & unverifizierte Bots.\n"
                f"{c_wl_sk} — Granulare virtuelle Whitelist & Struktur-Snapshots.",
                f"{c_filtro} — Anti-Flood, Massen-Erwähnungen, Anti-Scam, Links & Wortfilter.\n"
                f"{c_verif} — Verifizierungssystem für neue Mitglieder.",
                f"{c_auto} — Automatische Antworten & Beitritts-Rollen.\n"
                f"{c_perm_rol} — Feine Rechteverwaltung & schnelle Rollensteuerung.\n"
                f"{c_massrole} — Rolle in Masse an Menschen, Bots oder alle vergeben/entfernen.",
            ),
        }
        v1, v2, v3 = sec_descs.get(code, sec_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3)]

    if module_key == "models":
        e_ds = "<:exp_deepseek:1580086433073463328>"
        e_mt = "<:exp_meta:1580442729429602305>"
        e_cl = "<:exp_claude:1580086440912756879>"
        e_oa = "<:exp_openai:1580086438463012997>"
        e_qw = "<:exp_qwen:1580086444410535936>"
        e_nv = "<:exp_nvidia:1580086435594379264>"
        e_gm = "<:exp_gemini:1584963869644951645>"
        e_fl = "<:exp_flux:1580086457039724606>"
        e_or = "<:exp_openrouter:1583066843420168375>"
        e_xa = "<:exp_xai:1583066855398965300>"
        e_bd = "<:exp_bytedance:1584963865207246968>"
        e_al = "<:exp_alibaba:1584963867799462088>"
        e_gq = "<:exp_groq:1583066847329386500>"
        e_ms = "<:exp_microsoft:1583066880095035443>"

        c_modelo = c("modelo")
        c_byok = c("byok")
        c_imagen = c("imagen")
        c_edit = c("edit")
        c_voz_in = c("voz", "iniciar")
        c_animate = c("animate")
        c_transcribe = c("transcribe")
        c_summarize = c("resumir", "video")
        c_tts = c("tts")

        intros = {
            "es": f"Lista de modelos que usa Null en texto, imagen, vídeo y audio. Cambia tu modelo de chat con {c_modelo} o trae el tuyo en {c_byok}.",
            "en": f"Full list of models powering Null across text, image, video, and audio. Switch chat models with {c_modelo} or bring your own via {c_byok}.",
            "fr": f"Liste des modèles utilisés par Null en texte, image, vidéo et audio. Changez de modèle avec {c_modelo} ou ajoutez le vôtre via {c_byok}.",
            "zh": f"Null 在文本、图像、视频与语音中使用的全部模型清单。可使用 {c_modelo} 切换对话模型，或通过 {c_byok} 接入自有模型。",
            "ja": f"Nullがテキスト・画像・動画・音声で使用する全モデル一覧です。{c_modelo} で切替、または {c_byok} で独自モデルを利用できます。",
            "pt": f"Lista de modelos usados pelo Null em texto, imagem, vídeo e áudio. Troque o modelo de chat com {c_modelo} ou use o seu via {c_byok}.",
            "de": f"Alle KI-Modelle von Null für Text, Bild, Video und Audio. Wechsle Chat-Modelle mit {c_modelo} oder nutze eigene Keys per {c_byok}.",
        }
        headers = {
            "es": ("Texto y razonamiento", "Imagen (generación y edición)", "Vídeo, FaceSwap y GIF", "Voz, transcripción y seguridad"),
            "en": ("Text & reasoning", "Image (generation & editing)", "Video, FaceSwap & GIF", "Voice, transcription & safety"),
            "fr": ("Texte et raisonnement", "Image (génération et édition)", "Vidéo, FaceSwap et GIF", "Voix, transcription et sécurité"),
            "zh": ("文本与推理", "图像（生成与编辑）", "视频、换脸与 GIF", "语音、转写与安全审核"),
            "ja": ("テキスト・推論", "画像（生成・編集）", "動画・FaceSwap・GIF", "音声・文字起こし・安全性"),
            "pt": ("Texto e raciocínio", "Imagem (geração e edição)", "Vídeo, FaceSwap e GIF", "Voz, transcrição e segurança"),
            "de": ("Text & Reasoning", "Bild (Generierung & Bearbeitung)", "Video, FaceSwap & GIF", "Sprache, Transkription & Sicherheit"),
        }
        h1, h2, h3, h4 = headers.get(code, headers["es"])

        models_descs = {
            "es": (
                f"• {e_mt} **Meta Muse Ember 1.1** — por defecto (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — rápido y respaldo\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — sin censura `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — sin censura\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — gratis\n"
                f"• {e_gm} **Gemini 3.5 Flash** — respaldo y visión\n"
                f"• {e_or} **BYOK** — cualquier modelo propio vía {c_byok}",
                f"• {e_fl} **NVIDIA FLUX-3** — generación gratis ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — generación y edición ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — calidad ultra `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + audio)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — vídeo 720p + audio y {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap y multi-ref + audio\n"
                f"• {e_al} **HappyWan** — multi-referencia y FaceSwap + audio\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + audio `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — voz en vivo ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — transcripción ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — voz neuronal en 20 idiomas ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — seguridad",
            ),
            "en": (
                f"• {e_mt} **Meta Muse Ember 1.1** — default (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — fast & fallback\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — uncensored `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — uncensored\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — free\n"
                f"• {e_gm} **Gemini 3.5 Flash** — fallback & vision\n"
                f"• {e_or} **BYOK** — any custom model via {c_byok}",
                f"• {e_fl} **NVIDIA FLUX-3** — free image gen ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — gen & real edit ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — ultra quality `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + audio)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — 720p + audio & {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap & multi-ref + audio\n"
                f"• {e_al} **HappyWan** — multi-reference & FaceSwap + audio\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + audio `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — live voice ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — transcription ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — 20-language neural voice ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — safety",
            ),
            "fr": (
                f"• {e_mt} **Meta Muse Ember 1.1** — par défaut (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — rapide et secours\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — sans censure `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — sans censure\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — gratuit\n"
                f"• {e_gm} **Gemini 3.5 Flash** — secours et vision\n"
                f"• {e_or} **BYOK** — tout modèle personnel via {c_byok}",
                f"• {e_fl} **NVIDIA FLUX-3** — génération gratuite ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — génération et édition ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — qualité ultra `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + audio)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — vidéo 720p + audio et {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap et multi-réf + audio\n"
                f"• {e_al} **HappyWan** — multi-référence et FaceSwap + audio\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + audio `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — voix en direct ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — transcription ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — voix neuronale en 20 langues ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — sécurité",
            ),
            "zh": (
                f"• {e_mt} **Meta Muse Ember 1.1** — 默认模型 (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — 高速与备用\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — 无审查 `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — 无审查\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — 免费\n"
                f"• {e_gm} **Gemini 3.5 Flash** — 备用与视觉理解\n"
                f"• {e_or} **BYOK** — 通过 {c_byok} 接入任意自有模型",
                f"• {e_fl} **NVIDIA FLUX-3** — 免费图像生成 ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — 生成与编辑 ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — 超清画质 `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + 音频)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — 720p 有声视频与 {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — 换脸与多参考图 + 音频\n"
                f"• {e_al} **HappyWan** — 多参考图与换脸 + 音频\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + 音频 `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — 实时语音 ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — 语音转写 ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — 20 种语言神经语音 ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — 安全审核",
            ),
            "ja": (
                f"• {e_mt} **Meta Muse Ember 1.1** — デフォルト (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — 高速・予備\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — 無検閲 `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — 無検閲\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — 無料\n"
                f"• {e_gm} **Gemini 3.5 Flash** — フォールバック・視覚認識\n"
                f"• {e_or} **BYOK** — {c_byok} で任意の独自モデルを利用",
                f"• {e_fl} **NVIDIA FLUX-3** — 無料画像生成 ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — 画像生成・編集 ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — 超高画質 `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + 音声)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — 720p音声付き動画・{c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap・複数参照 + 音声\n"
                f"• {e_al} **HappyWan** — 複数参照・FaceSwap + 音声\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + 音声 `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — リアルタイム音声 ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — 文字起こし ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — 20言語ニューラル音声 ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — 安全性保護",
            ),
            "pt": (
                f"• {e_mt} **Meta Muse Ember 1.1** — padrão (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — rápido e fallback\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — sem censura `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — sem censura\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — grátis\n"
                f"• {e_gm} **Gemini 3.5 Flash** — fallback e visão\n"
                f"• {e_or} **BYOK** — qualquer modelo próprio via {c_byok}",
                f"• {e_fl} **NVIDIA FLUX-3** — geração grátis ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — geração e edição ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — qualidade ultra `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + áudio)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — vídeo 720p + áudio e {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap e multi-ref + áudio\n"
                f"• {e_al} **HappyWan** — multirreferência e FaceSwap + áudio\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + áudio `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — voz ao vivo ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — transcrição ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — voz neural em 20 idiomas ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — segurança",
            ),
            "de": (
                f"• {e_mt} **Meta Muse Ember 1.1** — Standard (`[FREEMIUM]`)\n"
                f"• {e_ds} **DeepSeek V4.1 Flash 1214** — schnell & Fallback\n"
                f"• {e_cl} **Claude Haiku 5.5** — Frontier `[PREMIUM]`\n"
                f"• {e_oa} **GPT-6 Luna** — Frontier `[PREMIUM]`\n"
                f"• {e_ds} **DeepSeek V4.1 Flash Abliterated** — unzensiert `[PREMIUM]`\n"
                f"• {e_qw} **Qwen4 35B Abliterated** — unzensiert\n"
                f"• {e_nv} **Nemotron 3.5 Super 120B** & **3 Ultra 550B** — kostenlos\n"
                f"• {e_gm} **Gemini 3.5 Flash** — Fallback & Vision\n"
                f"• {e_or} **BYOK** — eigene Modelle über {c_byok}",
                f"• {e_fl} **NVIDIA FLUX-3** — kostenlose Bilder ({c_imagen})\n"
                f"• {e_gm} **Gemini 3.1 Flash Image** & **Flash Lite** — Generierung & Edit ({c_edit})\n"
                f"• {e_gm} **Gemini Nano Banana 3** — Ultra-Qualität `[PREMIUM]`",
                f"• {e_or} **Mischief 1** (480p) & **Mischief 2** (768p + Audio)\n"
                f"• {e_xa} **Grok Imagine 1.5 Lite** — 720p + Audio & {c_animate}\n"
                f"• {e_bd} **Seedance 2.6 Flash** & **2.0 Mini** — FaceSwap & Multi-Ref + Audio\n"
                f"• {e_al} **HappyWan** — Multi-Referenz & FaceSwap + Audio\n"
                f"• {e_gm} **Google Veo 3.1 Lite** — 720p + Audio `[PREMIUM]`",
                f"• {e_xa} **Grok Voice** (`[ULTRA]`), {e_mt} **Meta Muse Voice** & {e_gm} **Gemini 4 Live** (`[BASIC]`+), {e_qw} **Qwen3.8 Omni** (`[FREEMIUM]`+) — Live-Sprache ({c_voz_in})\n"
                f"• {e_gq} **Groq Whisper Large v3 Turbo** — Transkription ({c_transcribe}, {c_summarize})\n"
                f"• {e_ms} **Microsoft Edge Neural TTS** — neurale Stimme in 20 Sprachen ({c_tts})\n"
                f"• {e_oa} **OpenAI Omni Moderation** & {e_nv} **NVIDIA Safety Guard** — Sicherheit",
            ),
        }
        v1, v2, v3, v4 = models_descs.get(code, models_descs["es"])
        return intros.get(code, intros["es"]), [(h1, v1), (h2, v2), (h3, v3), (h4, v4)]

    # system
    intros = {
        "es": "Configuración del servidor, diagnóstico del bot y comandos rápidos con prefijo.",
        "en": "Server configuration, bot diagnostics & prefix shortcut commands.",
        "fr": "Configuration du serveur, diagnostics du bot et raccourcis par préfixe.",
        "zh": "服务器配置、机器人状态诊断以及前缀快捷指令。",
        "ja": "サーバー設定、ボットの診断情報、プレフィックスコマンド一覧。",
        "pt": "Configuração do servidor, diagnóstico do bot e comandos rápidos com prefixo.",
        "de": "Server-Konfiguration, Bot-Diagnose & schnelle Präfix-Befehle.",
    }
    headers = {
        "es": ("Configuración y diagnóstico", f"Comandos con prefijo `{p}`"),
        "en": ("Configuration & diagnostics", f"Prefix commands (`{p}`)"),
        "fr": ("Configuration et diagnostic", f"Commandes avec préfixe `{p}`"),
        "zh": ("配置与状态诊断", f"前缀指令（`{p}`）"),
        "ja": ("設定・診断", f"プレフィックスコマンド（`{p}`）"),
        "pt": ("Configuração e diagnóstico", f"Comandos com prefixo `{p}`"),
        "de": ("Konfiguration & Diagnose", f"Präfix-Befehle (`{p}`)"),
    }
    h1, h2 = headers.get(code, headers["es"])
    c_setup = f"{c('setup', 'general')} · {c('setup', 'modulos')}"
    c_unc = c("setup", "uncensored")
    c_wh = f"{c('webhook', 'create')} · {c('webhook', 'list')} · {c('webhook', 'delete')}"
    c_logs = f"{c('logs', 'setup')} · {c('logs', 'estado')}"
    c_ping_stats = f"{c('ping')} · {c('stats')} · {c('help')}"
    prefix_list = (
        f"`{p}ask` · `{p}{cmd_model}` · `{p}{cmd_profile}` · `{p}{cmd_tone}` · "
        f"`{p}{cmd_mem}` · `{p}{cmd_forget}` · `{p}{cmd_stream}` · "
        f"`{p}{cmd_ping}` · `{p}{cmd_stats}` · `{p}{cmd_setup}` · `{p}uncensored` · `{p}{cmd_help}`"
    )
    sys_descs = {
        "es": (
            f"{c_setup} — Configura el idioma y el prefijo del servidor (solo admins).\n"
            f"{c_unc} — Activa o desactiva los modelos sin censura (Abliterated) en el servidor (desactivados por defecto; siempre activos en DM).\n"
            f"{c_wh} — Crea, lista o borra webhooks del servidor con popup de nombre, canal e imagen subida.\n"
            f"{c_logs} — Activa o configura el canal de registro de prompts del servidor.\n"
            f"{c_ping_stats} — Latencia en vivo, estadísticas del servicio y esta guía interactiva.",
            f"Atajos disponibles con el prefijo `{p}`:\n{prefix_list}",
        ),
        "en": (
            f"{c_setup} — Configure server language and command prefix (admins only).\n"
            f"{c_unc} — Enable or disable uncensored (Abliterated) models in this server (off by default; always available in DMs).\n"
            f"{c_wh} — Create, list, or delete server webhooks via popup (name, linked channel & uploaded avatar).\n"
            f"{c_logs} — Enable or set the server prompt log channel.\n"
            f"{c_ping_stats} — Live latency, overall service statistics and this interactive guide.",
            f"Shortcuts available with prefix `{p}`:\n{prefix_list}",
        ),
        "fr": (
            f"{c_setup} — Configure la langue et le préfixe du serveur (admins).\n"
            f"{c_unc} — Active ou désactive les modèles sans censure (Abliterated) sur le serveur (désactivés par défaut ; toujours actifs en MP).\n"
            f"{c_wh} — Crée, liste ou supprime des webhooks du serveur via popup (nom, salon et avatar).\n"
            f"{c_logs} — Active ou définit le salon de logs des prompts.\n"
            f"{c_ping_stats} — Latence en direct, statistiques globales et ce guide interactif.",
            f"Raccourcis disponibles avec le préfixe `{p}` :\n{prefix_list}",
        ),
        "zh": (
            f"{c_setup} — 配置服务器语言与命令前缀（仅管理员）。\n"
            f"{c_unc} — 在服务器中开启或关闭无审查（Abliterated）模型（默认关闭，私信中始终可用）。\n"
            f"{c_wh} — 通过弹窗创建、查看或删除服务器 Webhook（支持名称、频道与上传头像）。\n"
            f"{c_logs} — 启用或设置提示词日志频道。\n"
            f"{c_ping_stats} — 查看实时延迟、服务统计与本交互指南。",
            f"使用前缀 `{p}` 可用的快捷指令：\n{prefix_list}",
        ),
        "ja": (
            f"{c_setup} — サーバーの言語とプレフィックスを設定（管理者専用）。\n"
            f"{c_unc} — サーバーで検閲なし（Abliterated）モデルを有効/無効化（デフォルト無効・DMでは常に利用可能）。\n"
            f"{c_wh} — ポップアップでサーバーWebhookを作成・一覧・削除（名前・チャンネル・画像アップロード対応）。\n"
            f"{c_logs} — プロンプト記録チャンネルを設定。\n"
            f"{c_ping_stats} — リアルタイム遅延、サービス統計、このインタラクティブガイドを表示。",
            f"プレフィックス `{p}` のショートカット一覧：\n{prefix_list}",
        ),
        "pt": (
            f"{c_setup} — Configura o idioma e o prefixo do servidor (apenas admins).\n"
            f"{c_unc} — Ativa ou desativa modelos sem censura (Abliterated) no servidor (desativados por padrão; sempre ativos em DM).\n"
            f"{c_wh} — Cria, lista ou exclui webhooks do servidor via popup (nome, canal e avatar).\n"
            f"{c_logs} — Ativa ou define o canal de logs de prompts.\n"
            f"{c_ping_stats} — Latência ao vivo, estatísticas do serviço e este guia interativo.",
            f"Atalhos disponíveis com o prefixo `{p}`:\n{prefix_list}",
        ),
        "de": (
            f"{c_setup} — Sprache und Befehlspräfix des Servers festlegen (Admins).\n"
            f"{c_unc} — Unzensierte (Abliterated) Modelle für diesen Server aktivieren/deaktivieren (standardmäßig aus; in DMs immer verfügbar).\n"
            f"{c_wh} — Server-Webhooks per Popup erstellen, auflisten oder löschen (Name, Kanal & Avatar-Upload).\n"
            f"{c_logs} — Kanal für Prompt-Logs aktivieren oder festlegen.\n"
            f"{c_ping_stats} — Live-Latenz, Dienst-Statistiken und diese interaktive Anleitung.",
            f"Verfügbare Kürzel mit Präfix `{p}`:\n{prefix_list}",
        ),
    }
    v1, v2 = sys_descs.get(code, sys_descs["es"])
    return intros.get(code, intros["es"]), [(h1, v1), (h2, v2)]


def build_help_banner_embed(module_key: str = "home") -> discord.Embed | None:
    """Construye el embed superior dedicado al banner del módulo (aparece ARRIBA del texto)."""
    path = help_banner_path(module_key)
    if path is None:
        return None
    banner_embed = discord.Embed(color=ACCENT)
    banner_embed.set_image(url=f"attachment://{path.name}")
    return banner_embed


def build_help_embed(
    module_key: str = "home",
    *,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
) -> discord.Embed:
    """Construye el embed minimalista (`ACCENT = 0xFFFFF1`) para una categoría de `/help`."""
    code = i18n.normalize_lang(lang)
    mod = _HELP_MODULES_BY_KEY.get(module_key) or HELP_MODULES[0]
    idx = next((i + 1 for i, m in enumerate(HELP_MODULES) if m.key == mod.key), 1)
    label = mod.label(code)
    title = f"{_ui(code, 'title_prefix')} · {label}"
    intro, fields = _module_sections(
        mod.key,
        lang=code,
        prefix=prefix,
        command_ids=command_ids,
    )
    icon = _resolve_module_emoji(icons, mod.key)
    description = f"{icon} **{label}**\n{intro}" if icon is not None else intro
    footer = _ui(code, "footer", index=idx, total=len(HELP_MODULES))
    embed = card(title, description, color=ACCENT, footer=footer)
    for name, value in fields:
        embed.add_field(name=name[:256], value=value[:1024], inline=False)
    return embed


def build_help_embeds(
    module_key: str = "home",
    *,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
) -> list[discord.Embed]:
    """Devuelve `[banner_embed, content_embed]` para mostrar el banner SIEMPRE arriba del texto."""
    mod = _HELP_MODULES_BY_KEY.get(module_key) or HELP_MODULES[0]
    content = build_help_embed(
        mod.key,
        lang=lang,
        prefix=prefix,
        command_ids=command_ids,
        icons=icons,
    )
    banner = build_help_banner_embed(mod.key)
    return [banner, content] if banner is not None else [content]


class HelpSelect(discord.ui.Select):
    """Dropdown selector de categorías para `/help`."""

    def __init__(
        self,
        *,
        lang: str = "es",
        prefix: str = ".",
        current: str = "home",
        command_ids: dict[str, int] | None = None,
        icons: dict[str, Any] | None = None,
    ):
        code = i18n.normalize_lang(lang)
        self.lang = code
        self.prefix = str(prefix or ".").strip() or "."
        self.current = current if current in _HELP_MODULES_BY_KEY else HELP_MODULES[0].key
        self.command_ids = command_ids
        self.icons = icons
        options: list[discord.SelectOption] = []
        for mod in HELP_MODULES:
            opt_emoji = _resolve_module_emoji(icons, mod.key)
            opt_kwargs: dict[str, Any] = {
                "label": mod.label(code)[:100],
                "value": mod.key,
                "description": mod.description(code)[:100],
                "default": (mod.key == self.current),
            }
            if opt_emoji is not None:
                opt_kwargs["emoji"] = opt_emoji
            options.append(discord.SelectOption(**opt_kwargs))
        super().__init__(
            placeholder=_ui(code, "placeholder")[:150],
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        selected = self.values[0] if self.values else HELP_MODULES[0].key
        if selected not in _HELP_MODULES_BY_KEY:
            selected = HELP_MODULES[0].key
        self.current = selected
        for opt in self.options:
            opt.default = opt.value == selected
        if self.view is not None:
            if getattr(self.view, "message", None) is None:
                msg = getattr(interaction, "message", None)
                if msg is not None:
                    self.view.message = msg
            self.view._last_interaction = interaction
        embeds = build_help_embeds(
            selected,
            lang=self.lang,
            prefix=self.prefix,
            command_ids=self.command_ids,
            icons=self.icons,
        )
        banner_file = help_banner_file(selected)
        try:
            await interaction.response.edit_message(
                embeds=embeds,
                view=self.view,
                attachments=[banner_file] if banner_file is not None else [],
                allowed_mentions=NO_MENTIONS,
            )
        finally:
            if banner_file is not None:
                banner_file.close()


class HelpView(discord.ui.View):
    """Vista interactiva de `/help` con selector (bloqueado al autor o público si `user_id=None`)."""

    def __init__(
        self,
        *,
        user_id: int | None,
        lang: str = "es",
        prefix: str = ".",
        current: str = "home",
        timeout: float = 180,
        message: discord.Message | None = None,
        command_ids: dict[str, int] | None = None,
        icons: dict[str, Any] | None = None,
    ):
        super().__init__(timeout=timeout)
        self.user_id = int(user_id) if user_id is not None else None
        self.lang = i18n.normalize_lang(lang)
        self.prefix = str(prefix or ".").strip() or "."
        self.message: Any = message
        self._last_interaction: Any = None
        self.command_ids = command_ids
        self.icons = icons
        self.select = HelpSelect(
            lang=self.lang,
            prefix=self.prefix,
            current=current,
            command_ids=command_ids,
            icons=icons,
        )
        self.add_item(self.select)
        self.add_item(
            discord.ui.Button(
                label=_ui(self.lang, "btn_commands"),
                style=discord.ButtonStyle.link,
                url=COMMANDS_URL,
            )
        )
        self.add_item(
            discord.ui.Button(
                label=_ui(self.lang, "btn_support"),
                style=discord.ButtonStyle.link,
                url=SUPPORT_URL,
            )
        )
        self.add_item(
            discord.ui.Button(
                label=_ui(self.lang, "btn_privacy"),
                style=discord.ButtonStyle.link,
                url=PRIVACY_POLICY_URL,
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.user_id is None or getattr(getattr(interaction, "user", None), "id", None) == self.user_id:
            if self.message is None:
                msg = getattr(interaction, "message", None)
                if msg is not None:
                    self.message = msg
            return True
        await interaction.response.send_message(
            i18n.t(self.lang, "menu_other_user"),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def on_timeout(self) -> None:
        self.select.disabled = True
        for child in self.children:
            if getattr(child, "style", None) == discord.ButtonStyle.link:
                continue
            if hasattr(child, "disabled"):
                child.disabled = True
        msg = self.message
        if msg is not None and callable(getattr(msg, "edit", None)):
            try:
                await msg.edit(view=self)
                return
            except Exception:
                pass
        inter = self._last_interaction
        if inter is not None and callable(getattr(inter, "edit_original_response", None)):
            try:
                await inter.edit_original_response(view=self)
            except Exception:
                pass


def build_help_view(
    client,
    *,
    user_id: int | None,
    guild_id: int | None,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
    default_key: str | None = None,
) -> tuple[discord.Embed, discord.ui.View]:
    """Devuelve `(embed, view)` de `/help` con la portada principal (`home`) por defecto."""
    del guild_id
    code = i18n.normalize_lang(lang)
    clean_prefix = str(prefix or ".").strip() or "."
    resolved_cmd_ids = (
        command_ids
        if command_ids is not None
        else (getattr(client, "command_ids", None) if client is not None else None)
    )
    resolved_icons = (
        icons
        if icons is not None
        else (getattr(client, "icons", None) if client is not None else None)
    )
    key = default_key if default_key in _HELP_MODULES_BY_KEY else HELP_MODULES[0].key
    embed = build_help_embed(
        key,
        lang=code,
        prefix=clean_prefix,
        command_ids=resolved_cmd_ids,
        icons=resolved_icons,
    )
    view = HelpView(
        user_id=user_id,
        lang=code,
        prefix=clean_prefix,
        current=key,
        command_ids=resolved_cmd_ids,
        icons=resolved_icons,
    )
    return embed, view


def build_help_payload(
    client,
    *,
    user_id: int | None,
    guild_id: int | None,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
    default_key: str | None = None,
) -> tuple[list[discord.Embed], discord.ui.View, discord.File | None]:
    """Devuelve `(embeds_con_banner_arriba, view, banner_file)` listos para enviar en Discord."""
    del guild_id
    code = i18n.normalize_lang(lang)
    clean_prefix = str(prefix or ".").strip() or "."
    resolved_cmd_ids = (
        command_ids
        if command_ids is not None
        else (getattr(client, "command_ids", None) if client is not None else None)
    )
    resolved_icons = (
        icons
        if icons is not None
        else (getattr(client, "icons", None) if client is not None else None)
    )
    key = default_key if default_key in _HELP_MODULES_BY_KEY else HELP_MODULES[0].key
    embeds = build_help_embeds(
        key,
        lang=code,
        prefix=clean_prefix,
        command_ids=resolved_cmd_ids,
        icons=resolved_icons,
    )
    view = HelpView(
        user_id=user_id,
        lang=code,
        prefix=clean_prefix,
        current=key,
        command_ids=resolved_cmd_ids,
        icons=resolved_icons,
    )
    banner_file = help_banner_file(key)
    return embeds, view, banner_file


def build_guild_welcome_help(
    client,
    guild,
    *,
    lang: str = "es",
    prefix: str = ".",
    for_dm: bool = False,
) -> tuple[str, list[discord.Embed], discord.ui.View, discord.File | None]:
    """Construye el saludo `¡Gracias por invitarme!` + embed principal (con banner arriba) para `on_guild_join`."""
    code = i18n.normalize_lang(lang)
    gname = getattr(guild, "name", None) or "tu servidor"
    if for_dm:
        greetings = {
            "es": f"¡Gracias por invitarme a **{gname}**! Aquí tienes la guía principal y los comandos clave de configuración:",
            "en": f"Thanks for inviting me to **{gname}**! Here is the main guide and key setup commands:",
            "fr": f"Merci de m'avoir invité sur **{gname}** ! Voici le guide principal et les commandes de configuration :",
            "zh": f"感谢邀请我加入 **{gname}**！以下是主指南和核心配置命令：",
            "ja": f"**{gname}** に招待してくれてありがとう！メインガイドと主要設定コマンドはこちら：",
            "pt": f"Obrigado por me convidar para **{gname}**! Aqui está o guia principal e os comandos de configuração:",
            "de": f"Danke für die Einladung auf **{gname}**! Hier sind die Hauptübersicht und die wichtigsten Setup-Befehle:",
        }
    else:
        greetings = {
            "es": "¡Gracias por invitarme! Aquí tienes la información principal y los comandos más importantes para empezar:",
            "en": "Thanks for inviting me! Here is the main overview and the most important setup commands to get started:",
            "fr": "Merci de m'avoir invité ! Voici la présentation principale et les commandes essentielles pour démarrer :",
            "zh": "感谢邀请我！以下是主要信息与最重要的入门配置命令：",
            "ja": "招待してくれてありがとう！メイン情報と最初に使う主要設定コマンドはこちら：",
            "pt": "Obrigado por me convidar! Aqui estão as informações principais e os comandos mais importantes para começar:",
            "de": "Danke für die Einladung! Hier findest du die Hauptinfos und die wichtigsten Setup-Befehle für den Start:",
        }
    embeds, view, banner_file = build_help_payload(
        client,
        user_id=None,
        guild_id=getattr(guild, "id", None),
        lang=code,
        prefix=prefix,
        default_key="home",
    )
    return greetings.get(code, greetings["es"]), embeds, view, banner_file


# ---------------------------------------------------------------------------
# Components V2: tarjeta única con banner ARRIBA + botones rápidos (estilo CactusFire)
# ---------------------------------------------------------------------------
def _build_layout_markdown(
    module_key: str,
    *,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
    welcome_mode: bool = False,
    guild_name: str | None = None,
    for_dm: bool = False,
) -> tuple[str, str]:
    """Construye `(cuerpo_markdown, footer_markdown)` para una tarjeta única Components V2."""
    code = i18n.normalize_lang(lang)
    mod = _HELP_MODULES_BY_KEY.get(module_key) or HELP_MODULES[0]
    idx = next((i + 1 for i, m in enumerate(HELP_MODULES) if m.key == mod.key), 1)
    label = mod.label(code)
    icon = _resolve_module_emoji(icons, mod.key)
    icon_prefix = f"{icon} " if icon is not None else ""

    intro, fields = _module_sections(
        mod.key,
        lang=code,
        prefix=prefix,
        command_ids=command_ids,
    )

    lines: list[str] = []
    if mod.key == "home" and welcome_mode:
        lines.append(f"## {icon_prefix}{_ui(code, 'welcome_heading')}")
        if for_dm and guild_name:
            lines.append(_ui(code, "welcome_dm_subtitle", guild=guild_name))
    else:
        lines.append(f"## {icon_prefix}{_ui(code, 'title_prefix')} · {label}")

    if intro:
        lines.append(intro)

    for sec_name, sec_value in fields:
        lines.append(f"\n**{sec_name}**\n{sec_value}")

    if mod.key == "home":
        lines.append(f"\n{_ui(code, 'home_action_hint')}")

    body_md = "\n".join(lines).strip()
    if len(body_md) > 3500:
        body_md = body_md[:3497].rstrip() + "…"

    base_footer = _ui(code, "footer", index=idx, total=len(HELP_MODULES))
    if mod.key == "home":
        footer_md = f"-# {_ui(code, 'admin_only_hint')} · {base_footer}"
    else:
        footer_md = f"-# {base_footer}"
    return body_md, footer_md[:300]


class _HelpNavButton(discord.ui.Button):
    def __init__(self, *, label: str, style: discord.ButtonStyle, action: str, target_key: str | None = None):
        super().__init__(label=label[:80], style=style)
        self._action = action
        self._target_key = target_key

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if not isinstance(view, HelpLayoutView):
            return
        view._capture_context(interaction)
        if self._action == "switch" and self._target_key:
            await view._switch_page(interaction, self._target_key)
        elif self._action == "setup":
            await view._open_setup(interaction)
        elif self._action == "rankings":
            await view._open_rankings(interaction)
        elif self._action == "models":
            await view._open_models(interaction)


class _HelpLayoutSelect(discord.ui.Select):
    def __init__(
        self,
        *,
        lang: str = "es",
        current: str = "home",
        icons: dict[str, Any] | None = None,
    ):
        code = i18n.normalize_lang(lang)
        options: list[discord.SelectOption] = []
        for mod in HELP_MODULES:
            opt_emoji = _resolve_module_emoji(icons, mod.key)
            opt_kwargs: dict[str, Any] = {
                "label": mod.label(code)[:100],
                "value": mod.key,
                "description": mod.description(code)[:100],
                "default": (mod.key == current),
            }
            if opt_emoji is not None:
                opt_kwargs["emoji"] = opt_emoji
            options.append(discord.SelectOption(**opt_kwargs))
        super().__init__(
            placeholder=_ui(code, "placeholder")[:150],
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if not isinstance(view, HelpLayoutView):
            return
        view._capture_context(interaction)
        selected = self.values[0] if self.values else HELP_MODULES[0].key
        await view._switch_page(interaction, selected)


class HelpLayoutView(discord.ui.LayoutView):
    """Tarjeta única Components V2 para `/help` y bienvenida de servidor.

    Estructura dentro de un único `Container` (`ACCENT = 0xFFFFF1`):
    1. `MediaGallery` arriba del todo con el banner PNG del módulo actual.
    2. `TextDisplay` con el encabezado, resumen y comandos clicables `</cmd:id>`.
    3. `ActionRow` con botones rápidos (`Configurar`, `Rankings`, `Comandos`, `Modelos` en inicio;
       `Inicio`, `Anterior`, `Siguiente`, `Configurar` en módulos).
    4. `ActionRow` con el selector desplegable de categorías.
    5. `TextDisplay` de pie minimalista (`-# ...`).
    """

    _null_i18n_skip = True

    def __init__(
        self,
        *,
        client: Any = None,
        user_id: int | None = None,
        guild_id: int | None = None,
        lang: str = "es",
        prefix: str = ".",
        current: str = "home",
        timeout: float = 300,
        message: Any = None,
        command_ids: dict[str, int] | None = None,
        icons: dict[str, Any] | None = None,
        welcome_mode: bool = False,
        guild_name: str | None = None,
        for_dm: bool = False,
    ):
        super().__init__(timeout=timeout)
        self.client = client
        self.user_id = int(user_id) if user_id is not None else None
        self.guild_id = int(guild_id) if guild_id is not None else None
        self.lang = i18n.normalize_lang(lang)
        self.prefix = str(prefix or ".").strip() or "."
        self.current = current if current in _HELP_MODULES_BY_KEY else HELP_MODULES[0].key
        self.message: Any = message
        self._last_interaction: Any = None
        self.command_ids = (
            command_ids
            if command_ids is not None
            else (getattr(client, "command_ids", None) if client is not None else None)
        )
        self.icons = (
            icons
            if icons is not None
            else (getattr(client, "icons", None) if client is not None else None)
        )
        self.welcome_mode = bool(welcome_mode)
        self.guild_name = str(guild_name).strip() if guild_name else None
        self.for_dm = bool(for_dm)
        self.select: _HelpLayoutSelect | None = None
        self._rebuild()

    def _capture_context(self, interaction: discord.Interaction) -> None:
        if self.message is None:
            msg = getattr(interaction, "message", None)
            if msg is not None:
                self.message = msg
        self._last_interaction = interaction

    def _rebuild(self) -> None:
        self.clear_items()
        code = self.lang
        items: list[discord.ui.Item[Any]] = []

        banner_path = help_banner_path(self.current)
        if banner_path is not None:
            items.append(
                discord.ui.MediaGallery(
                    discord.MediaGalleryItem(f"attachment://{banner_path.name}")
                )
            )

        body_md, footer_md = _build_layout_markdown(
            self.current,
            lang=code,
            prefix=self.prefix,
            command_ids=self.command_ids,
            icons=self.icons,
            welcome_mode=self.welcome_mode,
            guild_name=self.guild_name,
            for_dm=self.for_dm,
        )
        items.append(discord.ui.TextDisplay(body_md))

        keys = [m.key for m in HELP_MODULES]
        cur_idx = keys.index(self.current) if self.current in keys else 0
        prev_key = keys[(cur_idx - 1) % len(keys)]
        next_key = keys[(cur_idx + 1) % len(keys)]

        if self.current == "home":
            btn_row = discord.ui.ActionRow(
                _HelpNavButton(
                    label=_ui(code, "btn_setup"),
                    style=discord.ButtonStyle.primary,
                    action="setup",
                ),
                _HelpNavButton(
                    label=_ui(code, "btn_rankings"),
                    style=discord.ButtonStyle.success,
                    action="rankings",
                ),
                _HelpNavButton(
                    label=_ui(code, "btn_models"),
                    style=discord.ButtonStyle.secondary,
                    action="models",
                ),
            )
            links_row = discord.ui.ActionRow(
                discord.ui.Button(
                    label=_ui(code, "btn_commands"),
                    style=discord.ButtonStyle.link,
                    url=COMMANDS_URL,
                ),
                discord.ui.Button(
                    label=_ui(code, "btn_support"),
                    style=discord.ButtonStyle.link,
                    url=SUPPORT_URL,
                ),
                discord.ui.Button(
                    label=_ui(code, "btn_privacy"),
                    style=discord.ButtonStyle.link,
                    url=PRIVACY_POLICY_URL,
                ),
            )
            items.append(btn_row)
            items.append(links_row)
        else:
            btn_row = discord.ui.ActionRow(
                _HelpNavButton(
                    label=_ui(code, "btn_home"),
                    style=discord.ButtonStyle.secondary,
                    action="switch",
                    target_key="home",
                ),
                _HelpNavButton(
                    label=_ui(code, "btn_prev"),
                    style=discord.ButtonStyle.secondary,
                    action="switch",
                    target_key=prev_key,
                ),
                _HelpNavButton(
                    label=_ui(code, "btn_next"),
                    style=discord.ButtonStyle.secondary,
                    action="switch",
                    target_key=next_key,
                ),
                _HelpNavButton(
                    label=_ui(code, "btn_setup"),
                    style=discord.ButtonStyle.primary,
                    action="setup",
                ),
                discord.ui.Button(
                    label=_ui(code, "btn_support"),
                    style=discord.ButtonStyle.link,
                    url=SUPPORT_URL,
                ),
            )
            items.append(btn_row)

        self.select = _HelpLayoutSelect(
            lang=code,
            current=self.current,
            icons=self.icons,
        )
        items.append(discord.ui.ActionRow(self.select))
        items.append(discord.ui.TextDisplay(footer_md))

        self.add_item(discord.ui.Container(*items, accent_color=ACCENT))

    def _resolve_guild_and_admin(self, interaction: discord.Interaction) -> tuple[Any, bool]:
        guild = getattr(interaction, "guild", None)
        if guild is None and self.guild_id and self.client is not None:
            getter = getattr(self.client, "get_guild", None)
            if callable(getter):
                guild = getter(self.guild_id)
        service = getattr(self.client, "service", None) if self.client is not None else None
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        is_bot_admin = bool(
            service is not None
            and getattr(service, "config", None) is not None
            and service.config.is_admin(uid)
        )
        perms = getattr(getattr(interaction, "user", None), "guild_permissions", None)
        is_guild_admin = bool(getattr(perms, "administrator", False))
        if not is_guild_admin and guild is not None and uid:
            if getattr(guild, "owner_id", None) == uid:
                is_guild_admin = True
            else:
                m_get = getattr(guild, "get_member", None)
                member = m_get(uid) if callable(m_get) else None
                if member is not None:
                    is_guild_admin = bool(getattr(getattr(member, "guild_permissions", None), "administrator", False))
        return guild, (is_guild_admin or is_bot_admin)

    async def _switch_page(self, interaction: discord.Interaction, target_key: str) -> None:
        if target_key not in _HELP_MODULES_BY_KEY:
            target_key = HELP_MODULES[0].key
        self.current = target_key
        # Refresca idioma/prefijo por si el admin acaba de cambiarlos desde el botón Configurar
        service = getattr(self.client, "service", None) if self.client is not None else None
        gid = getattr(interaction, "guild_id", None) or self.guild_id
        if service is not None and getattr(service, "store", None) is not None:
            try:
                self.lang = i18n.normalize_lang(service.store.guild_language(gid))
                self.prefix = service.store.guild_prefix(gid)
            except Exception:
                pass
        self._rebuild()
        banner_file = help_banner_file(self.current)
        try:
            await interaction.response.edit_message(
                view=self,
                attachments=[banner_file] if banner_file is not None else [],
                allowed_mentions=NO_MENTIONS,
            )
        finally:
            if banner_file is not None:
                banner_file.close()

    async def _open_setup(self, interaction: discord.Interaction) -> None:
        service = getattr(self.client, "service", None) if self.client is not None else None
        guild, is_adm = self._resolve_guild_and_admin(interaction)
        gid = getattr(guild, "id", None) or getattr(interaction, "guild_id", None) or self.guild_id
        if not gid or service is None:
            await interaction.response.send_message(
                _ui(self.lang, "setup_guild_needed"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        cur_lang = service.store.guild_language(gid)
        if not is_adm:
            await interaction.response.send_message(
                i18n.t(cur_lang, "setup_only_admin"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        cur_prefix = service.store.guild_prefix(gid)
        from . import commands as cmd_mod

        modal = cmd_mod.SetupConfigModal(
            service,
            self.icons or getattr(self.client, "icons", None) or {},
            int(gid),
            cur_lang,
            cur_prefix,
        )
        await interaction.response.send_modal(modal)

    async def _open_rankings(self, interaction: discord.Interaction) -> None:
        service = getattr(self.client, "service", None) if self.client is not None else None
        if getattr(interaction, "guild", None) is None or service is None:
            await interaction.response.send_message(
                _ui(self.lang, "setup_guild_needed"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        guild, is_adm = self._resolve_guild_and_admin(interaction)
        if guild is None:
            await interaction.response.send_message(
                _ui(self.lang, "setup_guild_needed"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if not is_adm:
            await interaction.response.send_message(
                _ui(self.lang, "rankings_admin_only"),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        from . import ranking as ranking_mod

        modal = ranking_mod.RankingSetupModal(
            service,
            guild,
            icons=self.icons or getattr(self.client, "icons", None) or {},
            fallback_channel_id=getattr(interaction, "channel_id", None),
        )
        await interaction.response.send_modal(modal)

    async def _open_models(self, interaction: discord.Interaction) -> None:
        service = getattr(self.client, "service", None) if self.client is not None else None
        if service is None:
            await self._switch_page(interaction, "models")
            return
        from . import commands as cmd_mod

        gid = getattr(interaction, "guild_id", None) or self.guild_id
        lang = service.store.guild_language(gid)
        resp = getattr(interaction, "response", None)
        can_edit_orig = callable(getattr(interaction, "edit_original_response", None))
        followup_send = getattr(getattr(interaction, "followup", None), "send", None)
        deferred = False
        if callable(getattr(resp, "defer", None)) and (can_edit_orig or callable(followup_send)):
            await resp.defer(ephemeral=True, thinking=True)
            deferred = True
        embed, chart_file, picker_view = await cmd_mod.build_model_picker(
            service,
            interaction.user.id,
            self.icons or getattr(self.client, "icons", None) or {},
            lang=lang,
            guild_id=gid,
        )
        if embed is None:
            msg = i18n.t(lang, "catalog_unavailable")
            if deferred:
                if can_edit_orig:
                    await interaction.edit_original_response(
                        content=msg,
                        allowed_mentions=NO_MENTIONS,
                    )
                else:
                    await followup_send(msg, ephemeral=True, allowed_mentions=NO_MENTIONS)
            else:
                await interaction.response.send_message(
                    msg,
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
            return
        try:
            if deferred:
                if can_edit_orig:
                    kw: dict[str, Any] = {
                        "embed": embed,
                        "view": picker_view,
                        "allowed_mentions": NO_MENTIONS,
                    }
                    if chart_file is not None:
                        kw["attachments"] = [chart_file]
                    await interaction.edit_original_response(**kw)
                else:
                    kw = {
                        "embed": embed,
                        "view": picker_view,
                        "ephemeral": True,
                        "allowed_mentions": NO_MENTIONS,
                    }
                    if chart_file is not None:
                        kw["file"] = chart_file
                    await followup_send(**kw)
            else:
                kw = {
                    "embed": embed,
                    "view": picker_view,
                    "ephemeral": True,
                    "allowed_mentions": NO_MENTIONS,
                }
                if chart_file is not None:
                    kw["file"] = chart_file
                await interaction.response.send_message(**kw)
        finally:
            if chart_file is not None:
                chart_file.close()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.user_id is None or getattr(getattr(interaction, "user", None), "id", None) == self.user_id:
            self._capture_context(interaction)
            return True
        await interaction.response.send_message(
            i18n.t(self.lang, "menu_other_user"),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    async def on_timeout(self) -> None:
        for child in self.walk_children():
            if getattr(child, "style", None) == discord.ButtonStyle.link:
                continue
            if hasattr(child, "disabled"):
                child.disabled = True
        msg = self.message
        if msg is not None and callable(getattr(msg, "edit", None)):
            try:
                await msg.edit(view=self)
                return
            except Exception:
                pass
        inter = self._last_interaction
        if inter is not None and callable(getattr(inter, "edit_original_response", None)):
            try:
                await inter.edit_original_response(view=self)
            except Exception:
                pass


def build_help_layout(
    client,
    *,
    user_id: int | None,
    guild_id: int | None,
    lang: str = "es",
    prefix: str = ".",
    command_ids: dict[str, int] | None = None,
    icons: dict[str, Any] | None = None,
    default_key: str | None = None,
    welcome_mode: bool = False,
    guild_name: str | None = None,
    for_dm: bool = False,
) -> tuple[HelpLayoutView, discord.File | None]:
    """Construye la tarjeta única Components V2 `(HelpLayoutView, banner_file)` para `/help`."""
    code = i18n.normalize_lang(lang)
    clean_prefix = str(prefix or ".").strip() or "."
    key = default_key if default_key in _HELP_MODULES_BY_KEY else HELP_MODULES[0].key
    view = HelpLayoutView(
        client=client,
        user_id=user_id,
        guild_id=guild_id,
        lang=code,
        prefix=clean_prefix,
        current=key,
        command_ids=command_ids,
        icons=icons,
        welcome_mode=welcome_mode,
        guild_name=guild_name,
        for_dm=for_dm,
    )
    banner_file = help_banner_file(key)
    return view, banner_file


def build_guild_welcome_layout(
    client,
    guild,
    *,
    lang: str = "es",
    prefix: str = ".",
    for_dm: bool = False,
) -> tuple[HelpLayoutView, discord.File | None]:
    """Construye la tarjeta única Components V2 de bienvenida al invitar el bot a un servidor."""
    gname = getattr(guild, "name", None) or None
    return build_help_layout(
        client,
        user_id=None,
        guild_id=getattr(guild, "id", None),
        lang=lang,
        prefix=prefix,
        default_key="home",
        welcome_mode=True,
        guild_name=gname,
        for_dm=for_dm,
    )


def build_guild_media_activation_dm(
    guild_name: str,
    guild_id: int,
    *,
    lang: str = "es",
) -> tuple[str, discord.Embed, discord.ui.View]:
    """Construye el DM de aviso al añadir Null a un servidor (activación temporal de imagen/vídeo IA vía ModMail)."""
    code = i18n.normalize_lang(lang)
    gname = str(guild_name or f"Servidor {guild_id}").strip()
    gid = int(guild_id or 0)

    dm_copy = {
        "es": (
            "Null · Activación de generación de imagen y vídeo IA",
            f"Gracias por añadir **Null** a **{gname}** (`ID: {gid}`).\n\n"
            "**Activo desde ya para todo el servidor:**\n"
            "• Todas las funciones de **IA de texto** (`/ask`, `@Null`, `/resumir canal`, `/resumir video`, `/transcribe`, `/translate`, `/tts`).\n"
            "• **Media FX**, descargas, capturas, rankings en vivo, moderación y seguridad anti-nuke.\n\n"
            "**Bloqueado temporalmente por defecto:**\n"
            "• La generación con IA de **imágenes, vídeos y GIFs** (`/imagen`, `/edit`, `/video`, `/animate`, `/faceswap`).\n\n"
            "**¿Cómo activarlo en tu servidor?**\n"
            f"1. Únete al **servidor oficial de soporte**: {SUPPORT_URL}\n"
            f"2. Escribe al bot de **ModMail** indicando el nombre e ID de tu servidor (`{gid}`).\n"
            "3. Te lo activaremos manualmente en cuanto lo revisemos.",
            "Null v2.3.8 · Activación temporal por servidor · echocore.dev/null",
            "Unirse al soporte",
            "Ver comandos",
            "Privacidad",
        ),
        "en": (
            "Null · Activate AI Image & Video Generation",
            f"Thanks for adding **Null** to **{gname}** (`ID: {gid}`).\n\n"
            "**Ready to use right now:**\n"
            "• All **text-based AI features** (`/ask`, `@Null`, `/resumir canal`, `/resumir video`, `/transcribe`, `/translate`, `/tts`).\n"
            "• **Media FX**, downloads, screenshots, live rankings, moderation, and anti-nuke security.\n\n"
            "**Temporarily disabled by default:**\n"
            "• AI **image, video & GIF generation** (`/imagen`, `/edit`, `/video`, `/animate`, `/faceswap`).\n\n"
            "**How to unlock it for your server:**\n"
            f"1. Join the **official support server**: {SUPPORT_URL}\n"
            f"2. Message our **ModMail** bot with your server name and ID (`{gid}`).\n"
            "3. We will activate it for your server once reviewed.",
            "Null v2.3.8 · Temporary per-server activation · echocore.dev/null",
            "Join Support Server",
            "Commands",
            "Privacy Policy",
        ),
        "fr": (
            "Null · Activation de la génération d'images et vidéos IA",
            f"Merci d'avoir ajouté **Null** sur **{gname}** (`ID: {gid}`).\n\n"
            "**Disponible dès maintenant sur tout le serveur :**\n"
            "• Toutes les fonctions d'**IA textuelle** (`/ask`, `@Null`, `/resumir canal`, `/resumir video`, `/transcribe`, `/translate`, `/tts`).\n"
            "• **Media FX**, téléchargements, captures, classements en direct, modération et sécurité anti-nuke.\n\n"
            "**Désactivé temporairement par défaut :**\n"
            "• La génération IA d'**images, vidéos et GIFs** (`/imagen`, `/edit`, `/video`, `/animate`, `/faceswap`).\n\n"
            "**Comment l'activer sur votre serveur ?**\n"
            f"1. Rejoignez le **serveur officiel de support** : {SUPPORT_URL}\n"
            f"2. Écrivez au bot **ModMail** avec le nom et l'ID de votre serveur (`{gid}`).\n"
            "3. Nous l'activerons manuellement après vérification.",
            "Null v2.3.8 · Activation temporaire par serveur · echocore.dev/null",
            "Rejoindre le support",
            "Commandes",
            "Confidentialité",
        ),
        "zh": (
            "Null · 启用 AI 图像与视频生成功能",
            f"感谢将 **Null** 添加至 **{gname}**（`ID: {gid}`）。\n\n"
            "**目前已可直接使用的功能：**\n"
            "• 全部 **文本与语音 AI 功能**（`/ask`、`@Null`、`/resumir canal`、`/resumir video`、`/transcribe`、`/translate`、`/tts`）。\n"
            "• **媒体特效**、下载、网页截图、实时排行榜、管理审核与防炸服安全系统。\n\n"
            "**默认暂时锁定的功能：**\n"
            "• AI **图像、视频与 GIF 生成**（`/imagen`、`/edit`、`/video`、`/animate`、`/faceswap`）。\n\n"
            "**如何为你的服务器开通？**\n"
            f"1. 加入 **官方支持服务器**：{SUPPORT_URL}\n"
            f"2. 私信 **ModMail** 机器人并提供服务器名称与 ID（`{gid}`）。\n"
            "3. 审核通过后我们将立即为服务器手动开通。",
            "Null v2.3.8 · 服务器媒体权限临时审核机制 · echocore.dev/null",
            "加入支持服务器",
            "指令列表",
            "隐私政策",
        ),
        "ja": (
            "Null · AI画像・動画生成の有効化案内",
            f"**{gname}**（`ID: {gid}`）に **Null** を導入いただきありがとうございます。\n\n"
            "**今すぐ利用できる機能：**\n"
            "• すべての **テキスト・音声AI機能**（`/ask`、`@Null`、`/resumir canal`、`/resumir video`、`/transcribe`、`/translate`、`/tts`）。\n"
            "• **メディアFX**、ダウンロード、スクショ、リアルタイムランキング、モデレーション、Anti-Nuke保護。\n\n"
            "**デフォルトで一時制限中の機能：**\n"
            "• AIによる **画像・動画・GIF生成**（`/imagen`、`/edit`、`/video`、`/animate`、`/faceswap`）。\n\n"
            "**サーバーで有効化する方法：**\n"
            f"1. **公式サポートサーバー** に参加：{SUPPORT_URL}\n"
            f"2. **ModMail** ボットへサーバー名とID（`{gid}`）を送信してください。\n"
            "3. 確認でき次第、手動で有効化いたします。",
            "Null v2.3.8 · サーバー別メディア有効化 · echocore.dev/null",
            "サポートサーバーに参加",
            "コマンド一覧",
            "プライバシーポリシー",
        ),
        "pt": (
            "Null · Ativação de geração de imagem e vídeo IA",
            f"Obrigado por adicionar o **Null** a **{gname}** (`ID: {gid}`).\n\n"
            "**Já ativo para todo o servidor:**\n"
            "• Todos os recursos de **IA de texto** (`/ask`, `@Null`, `/resumir canal`, `/resumir video`, `/transcribe`, `/translate`, `/tts`).\n"
            "• **Media FX**, downloads, capturas, rankings ao vivo, moderação e segurança anti-nuke.\n\n"
            "**Bloqueado temporariamente por padrão:**\n"
            "• Geração com IA de **imagens, vídeos e GIFs** (`/imagen`, `/edit`, `/video`, `/animate`, `/faceswap`).\n\n"
            "**Como ativar no seu servidor?**\n"
            f"1. Entre no **servidor oficial de suporte**: {SUPPORT_URL}\n"
            f"2. Envie mensagem ao bot **ModMail** informando o nome e ID do servidor (`{gid}`).\n"
            "3. Ativaremos manualmente assim que revisarmos.",
            "Null v2.3.8 · Ativação temporária por servidor · echocore.dev/null",
            "Entrar no suporte",
            "Comandos",
            "Privacidade",
        ),
        "de": (
            "Null · Aktivierung der KI-Bild- & Videogenerierung",
            f"Danke, dass du **Null** zu **{gname}** (`ID: {gid}`) hinzugefügt hast.\n\n"
            "**Sofort auf dem gesamten Server verfügbar:**\n"
            "• Alle **Text- & Sprach-KI-Funktionen** (`/ask`, `@Null`, `/resumir canal`, `/resumir video`, `/transcribe`, `/translate`, `/tts`).\n"
            "• **Media FX**, Downloads, Screenshots, Live-Rankings, Moderation und Anti-Nuke-Sicherheit.\n\n"
            "**Standardmäßig vorübergehend deaktiviert:**\n"
            "• KI-Generierung von **Bildern, Videos & GIFs** (`/imagen`, `/edit`, `/video`, `/animate`, `/faceswap`).\n\n"
            "**So schaltest du es für deinen Server frei:**\n"
            f"1. Tritt dem **offiziellen Support-Server** bei: {SUPPORT_URL}\n"
            f"2. Schreibe unserem **ModMail**-Bot den Namen und die ID deines Servers (`{gid}`).\n"
            "3. Nach kurzer Prüfung schalten wir es manuell frei.",
            "Null v2.3.8 · Vorübergehende Freischaltung pro Server · echocore.dev/null",
            "Support-Server beitreten",
            "Befehle",
            "Datenschutz",
        ),
    }
    title, desc, footer, btn_support, btn_cmds, btn_priv = dm_copy.get(code, dm_copy["en"])

    embed = card(title, desc, color=ACCENT, footer=footer)
    embed.set_image(url="https://www.echocore.dev/null/privacy/og-banner.png")
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=btn_support, style=discord.ButtonStyle.link, url=SUPPORT_URL))
    view.add_item(discord.ui.Button(label=btn_cmds, style=discord.ButtonStyle.link, url=COMMANDS_URL))
    view.add_item(discord.ui.Button(label=btn_priv, style=discord.ButtonStyle.link, url=PRIVACY_POLICY_URL))
    content = f"{SUPPORT_URL}"
    return content, embed, view


# ---------------------------------------------------------------------------
# Helpers de `/resumir`: saneamiento, recolección de historial y LLM rápido
# ---------------------------------------------------------------------------
def sanitize_summary_text(
    text: str,
    *,
    user_map: dict[int, str] | None = None,
    role_map: dict[int, str] | None = None,
    channel_map: dict[int, str] | None = None,
) -> str:
    """Neutraliza menciones (`@everyone`, `@here`, `<@id>`, `<@&id>`, `<#id>`) para evitar pings."""
    out = str(text or "")
    if not out:
        return ""
    u_map = user_map or {}
    r_map = role_map or {}
    c_map = channel_map or {}

    out = _USER_MENTION_RE.sub(
        lambda m: f"@{ZWSP}{u_map.get(int(m.group(1)), 'usuario')}",
        out,
    )
    out = _ROLE_MENTION_RE.sub(
        lambda m: f"@{ZWSP}{r_map.get(int(m.group(1)), 'rol')}",
        out,
    )
    out = _CHANNEL_MENTION_RE.sub(
        lambda m: f"#{c_map.get(int(m.group(1)), 'canal')}",
        out,
    )
    out = _EVERYONE_HERE_RE.sub(lambda m: f"@{ZWSP}{m.group(1)}", out)
    return out


def _clean_author_name(author) -> str:
    raw = str(
        getattr(author, "display_name", None) or getattr(author, "name", None) or "Usuario"
    ).strip()
    raw = sanitize_summary_text(raw)
    raw = re.sub(r"[\r\n\[\]]+", " ", raw).strip()
    return raw[:40] or "Usuario"


def _is_command_message(content: str, *, prefix: str = ".") -> bool:
    s = content.strip()
    if not s:
        return True
    if _SLASH_CMD_RE.match(s):
        return True
    p = str(prefix or "").strip()
    if p and s.startswith(p):
        # Evita confundir puntos suspensivos ("...") con un comando con prefijo "."
        if p == "." and s.startswith(".."):
            return False
        rest = s[len(p) :]
        if re.match(r"^[a-zA-Z0-9_-]+(?:\s|$)", rest):
            return True
    return False


def _is_non_chat_message_type(msg) -> bool:
    mtype = getattr(msg, "type", None)
    if mtype is None:
        return False
    allowed = {
        discord.MessageType.default,
        discord.MessageType.reply,
        discord.MessageType.thread_starter_message,
    }
    return isinstance(mtype, discord.MessageType) and mtype not in allowed


def _format_duration(seconds: float, lang: str = "es") -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return "< 1 min"
    mins = sec // 60
    if mins < 60:
        return f"{mins} min"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours} h {rem_m} min" if rem_m else f"{hours} h"
    days, rem_h = divmod(hours, 24)
    day_unit = {"en": "d", "fr": "j", "zh": "天", "ja": "日", "de": "T"}.get(
        i18n.normalize_lang(lang), "d"
    )
    return f"{days} {day_unit} {rem_h} h" if rem_h else f"{days} {day_unit}"


def _format_time_span(
    oldest: datetime | None,
    newest: datetime | None,
    *,
    lang: str = "es",
) -> tuple[str, str]:
    """Devuelve `(display_span, compact_duration)` para el embed y el footer."""
    if oldest is None or newest is None:
        unknown = _ui(lang, "summary_unknown_span")
        return unknown, unknown
    if oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=timezone.utc)
    if newest.tzinfo is None:
        newest = newest.replace(tzinfo=timezone.utc)
    if newest < oldest:
        oldest, newest = newest, oldest
    delta_sec = (newest - oldest).total_seconds()
    dur = _format_duration(delta_sec, lang=lang)
    ts1 = int(oldest.timestamp())
    ts2 = int(newest.timestamp())
    if oldest.date() == newest.date():
        span = f"<t:{ts1}:t> – <t:{ts2}:t> ({dur})"
    else:
        span = f"<t:{ts1}:d> – <t:{ts2}:d> ({dur})"
    return span, dur


@dataclass(frozen=True)
class CollectedChat:
    transcript: str
    message_count: int
    oldest: datetime | None
    newest: datetime | None


async def collect_channel_messages(
    channel,
    *,
    limit: int = SUMMARY_DEFAULT_COUNT,
    prefix: str = ".",
    max_chars: int = MAX_TRANSCRIPT_CHARS,
) -> CollectedChat:
    """Recoge hasta `limit` mensajes legibles en orden cronológico, saneados y acotados."""
    clamped = max(1, min(int(limit), SUMMARY_MAX_COUNT))
    raw_messages: list[Any] = []
    async for msg in channel.history(limit=clamped):
        raw_messages.append(msg)

    # Discord devuelve `history()` de más reciente a más antiguo -> orden cronológico.
    raw_messages.reverse()

    entries: list[tuple[str, datetime | None]] = []
    for msg in raw_messages:
        if _is_non_chat_message_type(msg):
            continue
        raw_content = str(getattr(msg, "content", "") or "").strip()
        author = getattr(msg, "author", None)

        # Omitir mensajes vacíos (incluidos embeds vacíos de bots) y comandos.
        if not raw_content:
            continue
        if _is_command_message(raw_content, prefix=prefix):
            continue

        user_map = {
            int(getattr(u, "id", 0)): _clean_author_name(u)
            for u in (getattr(msg, "mentions", None) or ())
            if getattr(u, "id", None) is not None
        }
        role_map = {
            int(getattr(r, "id", 0)): str(getattr(r, "name", "rol")).strip()[:40]
            for r in (getattr(msg, "role_mentions", None) or ())
            if getattr(r, "id", None) is not None
        }
        channel_map = {
            int(getattr(c, "id", 0)): str(getattr(c, "name", "canal")).strip()[:40]
            for c in (getattr(msg, "channel_mentions", None) or ())
            if getattr(c, "id", None) is not None
        }

        cleaned = sanitize_summary_text(
            raw_content,
            user_map=user_map,
            role_map=role_map,
            channel_map=channel_map,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_MESSAGE_CHARS:
            cleaned = cleaned[: MAX_MESSAGE_CHARS - 1].rstrip() + "…"

        author_name = _clean_author_name(author)
        line = f"[{author_name}]: {cleaned}"
        entries.append((line, getattr(msg, "created_at", None)))

    if not entries:
        return CollectedChat(transcript="", message_count=0, oldest=None, newest=None)

    # Conserva los mensajes más recientes dentro del límite de `max_chars` en orden cronológico.
    budget = max(200, int(max_chars))
    kept: list[tuple[str, datetime | None]] = []
    used = 0
    for line, created in reversed(entries):
        sep = 1 if kept else 0
        if used + sep + len(line) <= budget:
            kept.append((line, created))
            used += sep + len(line)
        else:
            if not kept:
                kept.append((line[: budget - 1].rstrip() + "…", created))
            break
    kept.reverse()

    transcript = "\n".join(line for line, _ in kept)
    timestamps = [ts for _, ts in kept if isinstance(ts, datetime)]
    oldest = min(timestamps) if timestamps else None
    newest = max(timestamps) if timestamps else None
    return CollectedChat(
        transcript=transcript,
        message_count=len(kept),
        oldest=oldest,
        newest=newest,
    )


def _summary_system_prompt(lang: str = "es") -> str:
    code = i18n.normalize_lang(lang)
    lang_label = i18n.LANG_LABELS.get(code, "Español")
    sections = {
        "es": ("Temas principales", "Conclusiones / acuerdos", "Participantes clave", "Pendientes"),
        "en": ("Main topics", "Conclusions / agreements", "Key participants", "Pending / action items"),
        "fr": ("Sujets principaux", "Conclusions / accords", "Participants clés", "Points en suspens"),
        "zh": ("主要话题", "结论与共识", "主要参与者", "待办事项"),
        "ja": ("主なトピック", "結論・合意事項", "主な参加者", "残課題・TODO"),
        "pt": ("Temas principais", "Conclusões / acordos", "Participantes-chave", "Pendências"),
        "de": ("Hauptthemen", "Ergebnisse / Beschlüsse", "Wichtige Teilnehmende", "Offene Punkte"),
    }
    s1, s2, s3, s4 = sections.get(code, sections["es"])
    return (
        f"You are a concise, accurate Discord chat summarizer. Write the entire summary in {lang_label} ({code}).\n"
        "Structure your summary using these exact 4 bold headings with short bullet points (`•`):\n"
        f"**{s1}**\n"
        f"**{s2}**\n"
        f"**{s3}**\n"
        f"**{s4}**\n"
        "Strict rules:\n"
        "- Stay strictly faithful to the provided messages; never invent facts or participants.\n"
        "- If there are no agreements or pending items, briefly state none in one line.\n"
        "- STRICTLY NO Markdown tables (`| col | col |`).\n"
        "- STRICTLY NO horizontal rules or separators (`---`, `***`, `___`).\n"
        "- Never emit `@everyone`, `@here`, or raw Discord mentions (`<@...>`).\n"
        "- Keep it crisp, scannable, and under 2,500 characters."
    )


def format_summary_output(raw_text: str) -> str:
    """Limpia etiquetas de razonamiento/herramientas, elimina tablas/`---` y neutraliza menciones."""
    cleaned = strip_tool_markup(str(raw_text or ""))
    formatted = format_for_discord(cleaned)
    return sanitize_summary_text(formatted).strip()


async def summarize_transcript(
    transcript: str,
    *,
    lang: str = "es",
    nvidia_key: str = "",
    openrouter_key: str = "",
    google_key: str = "",
    timeout: float = 35.0,
    on_usage=None,
) -> tuple[str, str]:
    """Resume `transcript` con NVIDIA NIM (primario) o OpenRouter/Gemini (fallback).

    Devuelve `(formatted_summary, provider_label)`.
    """
    clean = str(transcript or "").strip()
    if not clean:
        raise SummaryError("No hay contenido para resumir.")

    messages = [
        {"role": "system", "content": _summary_system_prompt(lang)},
        {"role": "user", "content": clean[:MAX_TRANSCRIPT_CHARS]},
    ]

    last_err = "sin claves de API configuradas"
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as http:
        # 1) Primario: NVIDIA NIM con enable_thinking=False
        if nvidia_key:
            for model_id in NVIDIA_SUMMARY_MODELS:
                try:
                    r = await http.post(
                        NVIDIA_CHAT_URL,
                        headers={
                            "Authorization": f"Bearer {nvidia_key}",
                            "Accept": "application/json",
                        },
                        json={
                            "model": model_id,
                            "messages": messages,
                            "temperature": 0.2,
                            "max_tokens": 1200,
                            "chat_template_kwargs": {"enable_thinking": False},
                        },
                    )
                    if r.status_code == 200:
                        data = r.json()
                        content = (
                            ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                        ) or ""
                        summary = format_summary_output(content)
                        if summary:
                            if callable(on_usage):
                                on_usage(f"nv/{model_id}", data.get("usage"))
                            return summary, f"NVIDIA NIM ({model_id.split('/')[-1]})"
                    last_err = f"NVIDIA HTTP {r.status_code}"
                except Exception as exc:
                    last_err = f"NVIDIA {type(exc).__name__}"
                    continue

        # 2) Fallback: OpenRouter (:free)
        if openrouter_key:
            for model_id in OPENROUTER_SUMMARY_MODELS:
                try:
                    r = await http.post(
                        OPENROUTER_CHAT_URL,
                        headers={
                            "Authorization": f"Bearer {openrouter_key}",
                            "Content-Type": "application/json",
                            "HTTP-Referer": "https://github.com/null",
                            "X-Title": "Null",
                        },
                        json={
                            "model": model_id,
                            "messages": messages,
                            "temperature": 0.2,
                            "max_tokens": 1200,
                            "reasoning": {"effort": "none", "exclude": True},
                        },
                    )
                    if r.status_code == 200:
                        data = r.json()
                        content = (
                            ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                        ) or ""
                        summary = format_summary_output(content)
                        if summary:
                            if callable(on_usage):
                                on_usage(f"or/{model_id}", data.get("usage"))
                            return summary, f"OpenRouter ({model_id.split('/')[-1]})"
                    last_err = f"OpenRouter HTTP {r.status_code}"
                except Exception as exc:
                    last_err = f"OpenRouter {type(exc).__name__}"
                    continue

        # 3) Fallback adicional: Google Gemini directo
        if google_key:
            try:
                r = await http.post(
                    GOOGLE_CHAT_URL,
                    headers={
                        "Authorization": f"Bearer {google_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": GOOGLE_SUMMARY_MODEL,
                        "messages": messages,
                        "temperature": 0.2,
                        "max_tokens": 1200,
                    },
                )
                if r.status_code == 200:
                    data = r.json()
                    content = (
                        ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                    ) or ""
                    summary = format_summary_output(content)
                    if summary:
                        if callable(on_usage):
                            on_usage(f"google/{GOOGLE_SUMMARY_MODEL}", data.get("usage"))
                        return summary, "Gemini"
                last_err = f"Gemini HTTP {r.status_code}"
            except Exception as exc:
                last_err = f"Gemini {type(exc).__name__}"

    raise SummaryError(f"No se pudo generar el resumen ahora mismo ({last_err}).")


def _is_private_thread(channel) -> bool:
    if getattr(channel, "type", None) == discord.ChannelType.private_thread:
        return True
    is_priv = getattr(channel, "is_private", None)
    if callable(is_priv):
        try:
            return bool(is_priv())
        except Exception:
            return False
    return False


def _channel_is_nsfw(channel) -> bool:
    if channel is None:
        return False
    is_nsfw_fn = getattr(channel, "is_nsfw", None)
    if callable(is_nsfw_fn):
        try:
            return bool(is_nsfw_fn())
        except Exception:
            pass
    if bool(getattr(channel, "nsfw", False)):
        return True
    parent = getattr(channel, "parent", None)
    if parent is not None and parent is not channel:
        return _channel_is_nsfw(parent)
    return False


def _must_force_ephemeral(interaction: discord.Interaction, target_channel) -> bool:
    """Fuerza respuesta efímera si se resume otro canal privado/restringido o NSFW desde un canal distinto."""
    current_ch = getattr(interaction, "channel", None)
    if current_ch is not None and target_channel is not None:
        cur_id = getattr(current_ch, "id", None)
        tgt_id = getattr(target_channel, "id", None)
        if cur_id is not None and tgt_id is not None and int(cur_id) == int(tgt_id):
            return False
        if current_ch is target_channel:
            return False

    if _is_private_thread(target_channel):
        return True
    if _channel_is_nsfw(target_channel) and not _channel_is_nsfw(current_ch):
        return True

    guild = getattr(interaction, "guild", None) or getattr(target_channel, "guild", None)
    default_role = getattr(guild, "default_role", None) if guild is not None else None
    perms_fn = getattr(target_channel, "permissions_for", None)
    if default_role is not None and callable(perms_fn):
        try:
            everyone_perms = perms_fn(default_role)
        except (discord.ClientException, AttributeError, TypeError):
            return True
        if not bool(getattr(everyone_perms, "view_channel", False)):
            return True
    return False


async def _user_can_read_channel(interaction: discord.Interaction, target_channel) -> bool:
    """Comprueba que `interaction.user` tiene `view_channel` y `read_message_history` (y acceso a hilo privado)."""
    perms_fn = getattr(target_channel, "permissions_for", None)
    if not callable(perms_fn):
        return False
    member = getattr(interaction, "user", None)
    if member is None:
        return False
    guild = getattr(interaction, "guild", None) or getattr(target_channel, "guild", None)
    if guild is not None and not isinstance(member, discord.Member):
        uid = int(getattr(member, "id", 0) or 0)
        get_member = getattr(guild, "get_member", None)
        resolved = get_member(uid) if (uid and callable(get_member)) else None
        if resolved is None and uid and callable(getattr(guild, "fetch_member", None)):
            try:
                resolved = await guild.fetch_member(uid)
            except Exception:
                resolved = None
        if resolved is not None:
            member = resolved

    # En objetos reales de discord.py (o si `member` es un `discord.User` sin membresía), exigir `discord.Member`.
    if isinstance(member, discord.User) and not isinstance(member, discord.Member):
        return False
    if isinstance(target_channel, (discord.abc.GuildChannel, discord.Thread)) and not isinstance(
        member, discord.Member
    ):
        return False

    try:
        perms = perms_fn(member)
    except (discord.ClientException, AttributeError, TypeError):
        return False

    if not (
        bool(getattr(perms, "view_channel", False))
        and bool(getattr(perms, "read_message_history", False))
    ):
        return False

    # `discord.Thread.permissions_for` delega al canal padre y NO comprueba pertenencia en hilos privados.
    if _is_private_thread(target_channel):
        if bool(getattr(perms, "manage_threads", False)) or bool(
            getattr(perms, "administrator", False)
        ):
            return True
        uid = int(getattr(member, "id", 0) or 0)
        if not uid:
            return False
        get_tm = getattr(target_channel, "get_member", None)
        if callable(get_tm) and get_tm(uid) is not None:
            return True
        for tm in getattr(target_channel, "members", None) or ():
            if int(getattr(tm, "id", 0) or 0) == uid:
                return True
        fetch_tm = getattr(target_channel, "fetch_member", None)
        if callable(fetch_tm):
            try:
                if await fetch_tm(uid) is not None:
                    return True
            except Exception:
                return False
        return False

    return True


async def _reply_error(
    interaction: discord.Interaction,
    message: str,
    *,
    ephemeral: bool = True,
) -> None:
    text = str(message or "No se pudo completar la operación.")[:1900]
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(
                content=text,
                embed=None,
                attachments=[],
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.response.send_message(
                text,
                ephemeral=ephemeral,
                allowed_mentions=NO_MENTIONS,
            )
    except discord.HTTPException:
        pass


def _ensure_not_banned(service, uid: int) -> None:
    store = getattr(service, "store", None)
    if store is None:
        return
    user = store.user(uid)
    if user.get("banned"):
        raise Denied(banned_text(user.get("ban_reason")))


def build_summary_embed(
    *,
    channel_name: str,
    message_count: int,
    oldest: datetime | None,
    newest: datetime | None,
    summary_body: str,
    provider: str,
    lang: str = "es",
) -> discord.Embed:
    """Construye el embed minimalista `#FFFFF1` de respuesta de `/resumir`."""
    code = i18n.normalize_lang(lang)
    safe_channel = re.sub(r"[\r\n`]+", "", str(channel_name or "canal")).strip()[:80] or "canal"
    span_display, span_short = _format_time_span(oldest, newest, lang=code)
    title = f"{_ui(code, 'summary_title')} · #{safe_channel}"[:256]
    header = (
        f"**{_ui(code, 'summary_meta_msgs')}:** {message_count} · "
        f"**{_ui(code, 'summary_meta_span')}:** {span_display}"
    )
    body = format_summary_output(summary_body)
    max_body = 4096 - len(header) - 4
    if len(body) > max_body:
        body = body[: max(0, max_body - 1)].rstrip() + "…"
    description = f"{header}\n\n{body}"
    footer = _ui(
        code,
        "summary_footer",
        channel=safe_channel,
        count=message_count,
        span=span_short,
        provider=provider,
    )
    return card(title, description, color=ACCENT, footer=footer)


# ---------------------------------------------------------------------------
# Registro del subcomando `/resumir canal` en `client.tree` (NO registrar `/help` aquí)
# ---------------------------------------------------------------------------
def register_help_and_summary_commands(client) -> None:
    """Registra `/resumir canal` sobre el grupo `resumir` en `client.tree`.

    Si `ai_tools`/`commands` ya registró el grupo `resumir` (con `video`), adjunta `canal`;
    si se invoca de forma aislada (p. ej. en tests unitarios), crea el grupo `resumir` y lo añade.
    Nota: `/help` permanece registrado en `exp_bot/commands.py` y llama a `build_help_view(...)`.
    """
    tree = client.tree
    service = client.service

    get_cmd = getattr(tree, "get_command", None)
    existing = get_cmd("resumir") if callable(get_cmd) else None
    created_new_group = False
    if isinstance(existing, app_commands.Group):
        resumir_group = existing
    else:
        if existing is not None:
            rem_cmd = getattr(tree, "remove_command", None)
            if callable(rem_cmd):
                rem_cmd("resumir")
        resumir_group = app_commands.Group(
            name="resumir",
            description="Resume canales/hilos del servidor o vídeos con IA.",
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True,
                dm_channel=True,
                private_channel=True,
            ),
        )
        created_new_group = True

    if resumir_group.get_command("canal") is not None:
        return

    @resumir_group.command(
        name="canal",
        description="Resume con IA los últimos mensajes de un canal o hilo del servidor.",
    )
    @app_commands.describe(
        cantidad="Número de mensajes recientes a analizar (entre 10 y 100, por defecto 50)",
        canal="Canal de texto o hilo a resumir (por defecto, el canal actual)",
        privado="Mostrar el resumen solo para ti (por defecto: Sí)",
    )
    async def resumir_canal_cmd(
        interaction: discord.Interaction,
        cantidad: app_commands.Range[int, 10, 100] = SUMMARY_DEFAULT_COUNT,
        canal: discord.TextChannel | discord.Thread | None = None,
        privado: bool = True,
    ) -> None:
        uid = interaction.user.id
        gid = getattr(interaction, "guild_id", None)
        lang = i18n.normalize_lang(service.store.guild_language(gid))
        prefix = service.store.guild_prefix(gid)

        service.store.touch_user(uid, getattr(interaction.user, "name", None))
        try:
            _ensure_not_banned(service, uid)
            age_fn = getattr(service, "account_age_denial", None)
            age_msg = age_fn(interaction.user, feature="ia", lang=lang) if callable(age_fn) else None
            if age_msg:
                raise Denied(age_msg)
        except Denied as err:
            await _reply_error(interaction, str(err), ephemeral=True)
            return

        if gid is None:
            await _reply_error(interaction, _ui(lang, "summary_guild_only"), ephemeral=True)
            return

        target_channel = canal or getattr(interaction, "channel", None)
        if target_channel is None or not callable(getattr(target_channel, "history", None)):
            await _reply_error(interaction, _ui(lang, "summary_no_channel"), ephemeral=True)
            return

        target_guild_id = getattr(getattr(target_channel, "guild", None), "id", None)
        if target_guild_id is None or int(target_guild_id) != int(gid):
            await _reply_error(interaction, _ui(lang, "summary_cross_guild"), ephemeral=True)
            return

        if not await _user_can_read_channel(interaction, target_channel):
            await _reply_error(interaction, _ui(lang, "summary_no_perms"), ephemeral=True)
            return

        effective_ephemeral = bool(privado) or _must_force_ephemeral(interaction, target_channel)
        await interaction.response.defer(thinking=True, ephemeral=effective_ephemeral)
        try:
            collected = await collect_channel_messages(
                target_channel,
                limit=int(cantidad),
                prefix=prefix,
                max_chars=MAX_TRANSCRIPT_CHARS,
            )
            if collected.message_count < SUMMARY_MIN_MESSAGES:
                await _reply_error(
                    interaction, _ui(lang, "summary_too_few"), ephemeral=effective_ephemeral
                )
                return

            def _log_sum_usage(model_key: str, usage: dict | None) -> None:
                rec = getattr(getattr(service, "store", None), "record_extra_tokens", None)
                if callable(rec):
                    rec(uid, model_key, usage, kind="aux")

            cancelled, res = await run_cancelable_work(
                interaction,
                lambda: summarize_transcript(
                    collected.transcript,
                    lang=lang,
                    nvidia_key=service.config.nvidia_key,
                    openrouter_key=service.config.openrouter_key,
                    google_key=service.config.google_key,
                    on_usage=_log_sum_usage,
                ),
                owner_id=uid,
                lang=lang,
                admin_ids=getattr(getattr(service, "config", None), "admin_ids", ()),
                ephemeral=effective_ephemeral,
                show_baking=False,
                status_text="Resumiendo...",
            )
            if cancelled:
                return
            summary_text, provider = res
            marker = getattr(getattr(service, "store", None), "mark_ai_user", None)
            if callable(marker):
                marker(uid)
            updater = getattr(client, "update_presence", None)
            if callable(updater):
                await updater()

            embed = build_summary_embed(
                channel_name=getattr(target_channel, "name", None) or "canal",
                message_count=collected.message_count,
                oldest=collected.oldest,
                newest=collected.newest,
                summary_body=summary_text,
                provider=provider,
                lang=lang,
            )
            await interaction.edit_original_response(
                content=None,
                embed=embed,
                attachments=[],
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
        except discord.Forbidden:
            await _reply_error(
                interaction, _ui(lang, "summary_bot_forbidden"), ephemeral=effective_ephemeral
            )
        except (Denied, SummaryError) as err:
            await _reply_error(interaction, str(err), ephemeral=effective_ephemeral)
        except Exception:
            log.exception("help_ui_resumir_failed uid=%s", uid)
            await _reply_error(
                interaction, _ui(lang, "summary_failed"), ephemeral=effective_ephemeral
            )

    if created_new_group:
        tree.add_command(resumir_group)


__all__ = [
    "BANNERS_DIR",
    "CollectedChat",
    "HELP_MODULES",
    "HelpLayoutView",
    "HelpModule",
    "HelpSelect",
    "HelpView",
    "MAX_TRANSCRIPT_CHARS",
    "MODULE_BANNER_FILES",
    "MODULE_ICON_KEYS",
    "SummaryError",
    "build_guild_welcome_help",
    "build_guild_welcome_layout",
    "build_help_banner_embed",
    "build_help_embed",
    "build_help_embeds",
    "build_help_layout",
    "build_help_payload",
    "build_help_view",
    "build_summary_embed",
    "collect_channel_messages",
    "fmt_cmd",
    "format_summary_output",
    "help_banner_file",
    "help_banner_path",
    "register_help_and_summary_commands",
    "sanitize_summary_text",
    "summarize_transcript",
]
