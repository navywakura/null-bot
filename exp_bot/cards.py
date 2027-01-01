"""Renderizador de tarjetas PNG minimalistas de Null (`/perfil` y `/modelo`).

Estética oficial de Null:
- Fondo blanco puro (`#FFFFFF`), tinta negra (`#000000`), acento gris (`#6B7280`).
- Tipografía `JetBrains Mono` (con respaldo `Noto Sans CJK` para chino y japonés).
- Bordes estrictamente rectangulares a 90 grados (`border-radius: 0`, sin redondeos).
- Localización completa en los 7 idiomas (`es`, `en`, `fr`, `zh`, `ja`, `pt`, `de`).
"""

from __future__ import annotations

import io
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from . import emoji_render, i18n

# Paleta oficial Null (estética echocore.dev/null invertida, 90 grados)
BG = (255, 255, 255)
SURFACE = (247, 247, 248)
TRACK = (238, 240, 243)
LINE = (224, 227, 232)
BORDER_DARK = (17, 17, 17)
INK = (0, 0, 0)
BODY = (31, 35, 40)
MUTED = (107, 114, 128)
WHITE = (255, 255, 255)

_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"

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
# Localización completa en los 7 idiomas para tarjetas PNG
# ---------------------------------------------------------------------------

CARD_STRINGS: dict[str, dict[str, str]] = {
    "es": {
        "profile_hdr": "NULL // PERFIL",
        "models_hdr": "NULL // MODELOS",
        "onboard_hdr": "NULL // BIENVENIDA · ELIGE MODELO",
        "byok_active": "BYOK ACTIVO",
        "byok_chat": "CHAT IA (BYOK)",
        "byok_unlimited": "ILIMITADO · TU PROPIA API KEY (0 CUOTA NULL)",
        "byok_override": "BYOK ACTIVO: {model} ({provider}) · ANULA EL CATÁLOGO",
        "chat_std": "CHAT ESTÁNDAR",
        "chat_abl": "SIN CENSURA (ABLITERATED)",
        "images": "IMÁGENES",
        "voice": "VOZ (.OGG)",
        "calls": "LLAMADAS",
        "min_unit": "min",
        "videos": "VÍDEOS IA",
        "animate": "GIF ANIMADO",
        "agent": "CUOTA AGENT",
        "tokens": "TOKENS",
        "tone": "TONO",
        "stream": "STREAM",
        "searches": "BÚSQUEDAS",
        "activity": "ACTIVIDAD",
        "unlimited": "ILIMITADO",
        "premium_only": "SOLO [PREMIUM]",
        "on": "ACTIVO",
        "off": "INACTIVO",
        "msg_unit": "msg",
        "img_unit": "img",
        "aud_unit": "aud",
        "web_unit": "web",
        "uses_unit": "usos",
        "days_unit": "d",
        "max_sec": "máx {sec}s",
        "restricted": "RESTRINGIDO",
        "banned": "BLOQUEADO",
        "strikes": "STRIKES {p}/{m}",
        "cat_all": "TODOS",
        "cat_standard": "ESTÁNDAR Y GRATIS",
        "cat_uncensored": "SIN CENSURA",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · ELIGE UNA CATEGORÍA ABAJO PARA DESBLOQUEAR EL SELECTOR DE MODELO",
        "step2_hint": "02 · ELIGE TU MODELO EN EL SEGUNDO DESPLEGABLE ABAJO",
        "saved_banner": "MODELO SELECCIONADO Y GUARDADO",
        "active_tag": "ACTIVO",
        "default_tag": "DEFECTO",
        "free_tag": "GRATIS",
        "uncensored_tag": "SIN CENSURA",
        "intel": "INTELIGENCIA",
        "speed": "VELOCIDAD",
        "context": "CONTEXTO / PRECIO",
        "onboard_note": "Listo: vuelve a enviar tu mensaje para empezar.",
        "no_models": "Sin modelos disponibles en esta categoría.",
        "ctx_1m": "1M contexto",
        "models_word": "MODELOS",
        "step_word": "PASO",
        "price_free": "Gratis ($0 / 1M)",
        "price_paid": "${inp} in / ${out} out por 1M",
        "avatars_hdr": "NULL // HISTORIAL DE AVATARES",
        "page_of": "PÁG {p} / {t}",
        "avatars_total": "{n} AVATARES",
        "avatar_srv": "SRV",
        "avatar_priv_hint": "PRIVACIDAD: /info privacidad",
        "avatar_empty": "SIN IMAGEN",
    },
    "en": {
        "profile_hdr": "NULL // PROFILE",
        "models_hdr": "NULL // MODELS",
        "onboard_hdr": "NULL // WELCOME · CHOOSE MODEL",
        "byok_active": "BYOK ACTIVE",
        "byok_chat": "AI CHAT (BYOK)",
        "byok_unlimited": "UNLIMITED · OWN API KEY (0 NULL QUOTA)",
        "byok_override": "BYOK ACTIVE: {model} ({provider}) · OVERRIDES CATALOG",
        "chat_std": "STANDARD CHAT",
        "chat_abl": "UNCENSORED (ABLITERATED)",
        "images": "IMAGES",
        "voice": "VOICE (.OGG)",
        "calls": "VOICE CALLS",
        "min_unit": "min",
        "videos": "AI VIDEOS",
        "animate": "ANIMATED GIF",
        "agent": "AGENTIC QUOTA",
        "tokens": "TOKENS",
        "tone": "TONE",
        "stream": "STREAM",
        "searches": "SEARCHES",
        "activity": "ACTIVITY",
        "unlimited": "UNLIMITED",
        "premium_only": "[PREMIUM] ONLY",
        "on": "ON",
        "off": "OFF",
        "msg_unit": "msg",
        "img_unit": "img",
        "aud_unit": "aud",
        "web_unit": "web",
        "uses_unit": "uses",
        "days_unit": "d",
        "max_sec": "max {sec}s",
        "restricted": "RESTRICTED",
        "banned": "BANNED",
        "strikes": "STRIKES {p}/{m}",
        "cat_all": "ALL MODELS",
        "cat_standard": "STANDARD & FREE",
        "cat_uncensored": "UNCENSORED",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · PICK A CATEGORY BELOW TO UNLOCK THE MODEL SELECTOR",
        "step2_hint": "02 · SELECT YOUR MODEL IN THE SECOND DROPDOWN BELOW",
        "saved_banner": "MODEL SELECTED AND SAVED",
        "active_tag": "ACTIVE",
        "default_tag": "DEFAULT",
        "free_tag": "FREE",
        "uncensored_tag": "UNCENSORED",
        "intel": "INTELLIGENCE",
        "speed": "SPEED",
        "context": "CONTEXT / PRICE",
        "onboard_note": "All set: resend your message to start chatting.",
        "no_models": "No models available in this category.",
        "ctx_1m": "1M context",
        "models_word": "MODELS",
        "step_word": "STEP",
        "price_free": "Free ($0 / 1M)",
        "price_paid": "${inp} in / ${out} out per 1M",
        "avatars_hdr": "NULL // AVATAR HISTORY",
        "page_of": "PAGE {p} / {t}",
        "avatars_total": "{n} AVATARS",
        "avatar_srv": "SRV",
        "avatar_priv_hint": "PRIVACY: /info privacidad",
        "avatar_empty": "NO IMAGE",
    },
    "fr": {
        "profile_hdr": "NULL // PROFIL",
        "models_hdr": "NULL // MODÈLES",
        "onboard_hdr": "NULL // BIENVENUE · CHOISIR MODÈLE",
        "byok_active": "BYOK ACTIF",
        "byok_chat": "CHAT IA (BYOK)",
        "byok_unlimited": "ILLIMITÉ · VOTRE CLÉ API (0 QUOTA NULL)",
        "byok_override": "BYOK ACTIF : {model} ({provider}) · REMPLACE LE CATALOGUE",
        "chat_std": "CHAT STANDARD",
        "chat_abl": "SANS CENSURE (ABLITERATED)",
        "images": "IMAGES",
        "voice": "VOIX (.OGG)",
        "calls": "APPELS VOCAUX",
        "min_unit": "min",
        "videos": "VIDÉOS IA",
        "animate": "GIF ANIMÉ",
        "agent": "QUOTA AGENT",
        "tokens": "JETONS",
        "tone": "TON",
        "stream": "STREAM",
        "searches": "RECHERCHES",
        "activity": "ACTIVITÉ",
        "unlimited": "ILLIMITÉ",
        "premium_only": "[PREMIUM] UNIQUEMENT",
        "on": "ACTIF",
        "off": "INACTIF",
        "msg_unit": "msg",
        "img_unit": "img",
        "aud_unit": "aud",
        "web_unit": "web",
        "uses_unit": "usages",
        "days_unit": "j",
        "max_sec": "max {sec}s",
        "restricted": "RESTREINT",
        "banned": "BANNI",
        "strikes": "STRIKES {p}/{m}",
        "cat_all": "TOUS",
        "cat_standard": "STANDARD ET GRATUIT",
        "cat_uncensored": "SANS CENSURE",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · CHOISISSEZ UNE CATÉGORIE CI-DESSOUS POUR DÉBLOQUER LES MODÈLES",
        "step2_hint": "02 · SÉLECTIONNEZ VOTRE MODÈLE DANS LE SECOND MENU CI-DESSOUS",
        "saved_banner": "MODÈLE SÉLECTIONNÉ ET ENREGISTRÉ",
        "active_tag": "ACTIF",
        "default_tag": "DÉFAUT",
        "free_tag": "GRATUIT",
        "uncensored_tag": "SANS CENSURE",
        "intel": "INTELLIGENCE",
        "speed": "VITESSE",
        "context": "CONTEXTE / PRIX",
        "onboard_note": "C'est prêt : renvoyez votre message pour démarrer.",
        "no_models": "Aucun modèle disponible dans cette catégorie.",
        "ctx_1m": "1M contexte",
        "models_word": "MODÈLES",
        "step_word": "ÉTAPE",
        "price_free": "Gratuit ($0 / 1M)",
        "price_paid": "${inp} in / ${out} out / 1M",
        "avatars_hdr": "NULL // HISTORIQUE D'AVATARS",
        "page_of": "PAGE {p} / {t}",
        "avatars_total": "{n} AVATARS",
        "avatar_srv": "SRV",
        "avatar_priv_hint": "CONFIDENTIALITÉ : /info privacidad",
        "avatar_empty": "INDISPONIBLE",
    },
    "zh": {
        "profile_hdr": "NULL // 个人档案",
        "models_hdr": "NULL // 模型列表",
        "onboard_hdr": "NULL // 欢迎 · 选择模型",
        "byok_active": "BYOK 已启用",
        "byok_chat": "AI 聊天 (BYOK)",
        "byok_unlimited": "不限额度 · 自带 API 密钥 (0 NULL 消耗)",
        "byok_override": "BYOK 已启用：{model} ({provider}) · 优先于默认目录",
        "chat_std": "标准聊天",
        "chat_abl": "无审查 (ABLITERATED)",
        "images": "图像生成",
        "voice": "语音 (.OGG)",
        "calls": "语音通话",
        "min_unit": "分钟",
        "videos": "AI 视频",
        "animate": "动态 GIF",
        "agent": "智能体额度",
        "tokens": "TOKEN",
        "tone": "语气",
        "stream": "流式输出",
        "searches": "搜索次数",
        "activity": "使用统计",
        "unlimited": "无限制",
        "premium_only": "仅限 [PREMIUM]",
        "on": "开启",
        "off": "关闭",
        "msg_unit": "条",
        "img_unit": "图",
        "aud_unit": "音",
        "web_unit": "搜",
        "uses_unit": "次",
        "days_unit": "天",
        "max_sec": "最长 {sec}s",
        "restricted": "已限制",
        "banned": "已封禁",
        "strikes": "警告 {p}/{m}",
        "cat_all": "全部模型",
        "cat_standard": "标准与免费",
        "cat_uncensored": "无审查",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · 先在下方选择分类以解锁模型下拉菜单",
        "step2_hint": "02 · 在下方第二个菜单中选择你的模型",
        "saved_banner": "已保存所选模型",
        "active_tag": "当前",
        "default_tag": "默认",
        "free_tag": "免费",
        "uncensored_tag": "无审查",
        "intel": "智能指数",
        "speed": "生成速度",
        "context": "上下文 / 价格",
        "onboard_note": "配置完成：重新发送你的消息即可开始对话。",
        "no_models": "此分类下暂无可用模型。",
        "ctx_1m": "1M 上下文",
        "models_word": "模型",
        "step_word": "步骤",
        "price_free": "免费 ($0 / 1M)",
        "price_paid": "输入 ${inp} / 输出 ${out} 每1M",
        "avatars_hdr": "NULL // 头像历史记录",
        "page_of": "第 {p} / {t} 页",
        "avatars_total": "{n} 个头像",
        "avatar_srv": "服务器",
        "avatar_priv_hint": "隐私设置: /info privacidad",
        "avatar_empty": "无图像",
    },
    "ja": {
        "profile_hdr": "NULL // プロフィール",
        "models_hdr": "NULL // モデル一覧",
        "onboard_hdr": "NULL // モデル選択",
        "byok_active": "BYOK 有効",
        "byok_chat": "AIチャット (BYOK)",
        "byok_unlimited": "無制限 · 自分のAPIキー (NULL枠 0消費)",
        "byok_override": "BYOK 有効: {model} ({provider}) · 標準モデルを上書き",
        "chat_std": "標準チャット",
        "chat_abl": "無検閲 (ABLITERATED)",
        "images": "画像生成",
        "voice": "音声 (.OGG)",
        "calls": "音声通話",
        "min_unit": "分",
        "videos": "AI動画",
        "animate": "アニメGIF",
        "agent": "エージェント枠",
        "tokens": "トークン",
        "tone": "口調",
        "stream": "ストリーミング",
        "searches": "検索",
        "activity": "利用状況",
        "unlimited": "無制限",
        "premium_only": "[PREMIUM] 限定",
        "on": "ON",
        "off": "OFF",
        "msg_unit": "件",
        "img_unit": "画像",
        "aud_unit": "音声",
        "web_unit": "検索",
        "uses_unit": "回",
        "days_unit": "日",
        "max_sec": "最大 {sec}秒",
        "restricted": "制限中",
        "banned": "利用停止",
        "strikes": "警告 {p}/{m}",
        "cat_all": "すべて",
        "cat_standard": "標準・無料",
        "cat_uncensored": "無検閲",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · 下のカテゴリを選ぶとモデル選択メニューが有効になります",
        "step2_hint": "02 · 下の2つ目のメニューからモデルを選択してください",
        "saved_banner": "モデルを保存しました",
        "active_tag": "使用中",
        "default_tag": "既定",
        "free_tag": "無料",
        "uncensored_tag": "無検閲",
        "intel": "知能指数",
        "speed": "生成速度",
        "context": "コンテキスト / 価格",
        "onboard_note": "準備完了：もう一度メッセージを送ってください。",
        "no_models": "このカテゴリに利用可能なモデルがありません。",
        "ctx_1m": "1M コンテキスト",
        "models_word": "モデル",
        "step_word": "ステップ",
        "price_free": "無料 ($0 / 1M)",
        "price_paid": "入力 ${inp} / 出力 ${out} (1M)",
        "avatars_hdr": "NULL // アバター履歴",
        "page_of": "ページ {p} / {t}",
        "avatars_total": "{n} 件",
        "avatar_srv": "鯖",
        "avatar_priv_hint": "プライバシー: /info privacidad",
        "avatar_empty": "画像なし",
    },
    "pt": {
        "profile_hdr": "NULL // PERFIL",
        "models_hdr": "NULL // MODELOS",
        "onboard_hdr": "NULL // BEM-VINDO · ESCOLHA MODELO",
        "byok_active": "BYOK ATIVO",
        "byok_chat": "CHAT IA (BYOK)",
        "byok_unlimited": "ILIMITADO · SUA API KEY (0 COTA NULL)",
        "byok_override": "BYOK ATIVO: {model} ({provider}) · SUBSTITUI CATÁLOGO",
        "chat_std": "CHAT PADRÃO",
        "chat_abl": "SEM CENSURA (ABLITERATED)",
        "images": "IMAGENS",
        "voice": "VOZ (.OGG)",
        "calls": "CHAMADAS",
        "min_unit": "min",
        "videos": "VÍDEOS IA",
        "animate": "GIF ANIMADO",
        "agent": "COTA AGENT",
        "tokens": "TOKENS",
        "tone": "TOM",
        "stream": "STREAM",
        "searches": "BUSCAS",
        "activity": "ATIVIDADE",
        "unlimited": "ILIMITADO",
        "premium_only": "APENAS [PREMIUM]",
        "on": "ATIVO",
        "off": "INATIVO",
        "msg_unit": "msg",
        "img_unit": "img",
        "aud_unit": "aud",
        "web_unit": "web",
        "uses_unit": "usos",
        "days_unit": "d",
        "max_sec": "máx {sec}s",
        "restricted": "RESTRITO",
        "banned": "BANIDO",
        "strikes": "STRIKES {p}/{m}",
        "cat_all": "TODOS",
        "cat_standard": "PADRÃO E GRÁTIS",
        "cat_uncensored": "SEM CENSURA",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · ESCOLHA UMA CATEGORIA ABAIXO PARA LIBERAR OS MODELOS",
        "step2_hint": "02 · SELECIONE SEU MODELO NO SEGUNDO MENU ABAIXO",
        "saved_banner": "MODELO SELECIONADO E SALVO",
        "active_tag": "ATIVO",
        "default_tag": "PADRÃO",
        "free_tag": "GRÁTIS",
        "uncensored_tag": "SEM CENSURA",
        "intel": "INTELIGÊNCIA",
        "speed": "VELOCIDADE",
        "context": "CONTEXTO / PREÇO",
        "onboard_note": "Pronto: reenvie sua mensagem para começar.",
        "no_models": "Nenhum modelo disponível nesta categoria.",
        "ctx_1m": "1M contexto",
        "models_word": "MODELOS",
        "step_word": "PASSO",
        "price_free": "Grátis ($0 / 1M)",
        "price_paid": "${inp} in / ${out} out por 1M",
        "avatars_hdr": "NULL // HISTÓRICO DE AVATARES",
        "page_of": "PÁG {p} / {t}",
        "avatars_total": "{n} AVATARES",
        "avatar_srv": "SRV",
        "avatar_priv_hint": "PRIVACIDADE: /info privacidad",
        "avatar_empty": "SEM IMAGEM",
    },
    "de": {
        "profile_hdr": "NULL // PROFIL",
        "models_hdr": "NULL // MODELLE",
        "onboard_hdr": "NULL // WILLKOMMEN · MODELL WÄHLEN",
        "byok_active": "BYOK AKTIV",
        "byok_chat": "KI-CHAT (BYOK)",
        "byok_unlimited": "UNBEGRENZT · EIGENER API-KEY (0 NULL-LIMIT)",
        "byok_override": "BYOK AKTIV: {model} ({provider}) · ÜBERSCHREIBT KATALOG",
        "chat_std": "STANDARD-CHAT",
        "chat_abl": "UNZENSIERT (ABLITERATED)",
        "images": "BILDER",
        "voice": "SPRACHE (.OGG)",
        "calls": "SPRACHANRUFE",
        "min_unit": "Min",
        "videos": "KI-VIDEOS",
        "animate": "ANIMIERTES GIF",
        "agent": "AGENT-LIMIT",
        "tokens": "TOKENS",
        "tone": "TON",
        "stream": "STREAM",
        "searches": "SUCHEN",
        "activity": "AKTIVITÄT",
        "unlimited": "UNBEGRENZT",
        "premium_only": "NUR [PREMIUM]",
        "on": "AN",
        "off": "AUS",
        "msg_unit": "msg",
        "img_unit": "img",
        "aud_unit": "aud",
        "web_unit": "web",
        "uses_unit": "Nutz.",
        "days_unit": "T",
        "max_sec": "max {sec}s",
        "restricted": "EINGESCHRÄNKT",
        "banned": "GESPERRT",
        "strikes": "STRIKES {p}/{m}",
        "cat_all": "ALLE",
        "cat_standard": "STANDARD & KOSTENLOS",
        "cat_uncensored": "UNZENSIERT",
        "cat_premium": "FRONTIER [PREMIUM]",
        "step1_hint": "01 · KATEGORIE UNTEN WÄHLEN, UM DIE MODELLAUSWAHL FREIZUSCHALTEN",
        "step2_hint": "02 · MODELL IM ZWEITEN MENÜ UNTEN AUSWÄHLEN",
        "saved_banner": "MODELL AUSGEWÄHLT UND GESPEICHERT",
        "active_tag": "AKTIV",
        "default_tag": "STANDARD",
        "free_tag": "GRATIS",
        "uncensored_tag": "UNZENSIERT",
        "intel": "INTELLIGENZ",
        "speed": "TEMPO",
        "context": "KONTEXT / PREIS",
        "onboard_note": "Fertig: sende deine Nachricht erneut, um zu starten.",
        "no_models": "Keine Modelle in dieser Kategorie verfügbar.",
        "ctx_1m": "1M Kontext",
        "models_word": "MODELLE",
        "step_word": "SCHRITT",
        "price_free": "Gratis ($0 / 1M)",
        "price_paid": "${inp} in / ${out} out je 1M",
        "avatars_hdr": "NULL // AVATAR-VERLAUF",
        "page_of": "SEITE {p} / {t}",
        "avatars_total": "{n} AVATARE",
        "avatar_srv": "SRV",
        "avatar_priv_hint": "DATENSCHUTZ: /info privacidad",
        "avatar_empty": "KEIN BILD",
    },
}


def _cs(lang: str, key: str, **kw) -> str:
    code = i18n.normalize_lang(lang)
    table = CARD_STRINGS.get(code) or CARD_STRINGS["es"]
    text = table.get(key) or CARD_STRINGS["es"].get(key, key)
    return text.format(**kw) if kw else text


@lru_cache(maxsize=64)
def _font(size: int, *, weight: str = "regular", lang: str = "es") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    code = i18n.normalize_lang(lang)
    if code in ("zh", "ja"):
        cands = _CJK_BOLD if weight in ("bold", "semibold", "medium") else _CJK_REGULAR
        index = 0 if code == "ja" else 2  # NotoSansCJK.ttc: 0=JP, 2=SC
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


def _text_w(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    try:
        if emoji_render.contains_emoji(text):
            return emoji_render.measure_text(draw, text, font)[0]
        box = draw.textbbox((0, 0), text, font=font)
        return max(0, int(box[2] - box[0]))
    except Exception:
        return len(text) * 8


def _clip_px(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    s = str(text or "").strip()
    if not s or _text_w(draw, s, font) <= max_w:
        return s
    while len(s) > 1 and _text_w(draw, s + "…", font) > max_w:
        s = s[:-1]
    return s.rstrip() + "…"


def _draw_tag(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font,
    *,
    inverted: bool = False,
    dark_border: bool = True,
    pad_x: int = 10,
    pad_y: int = 5,
) -> int:
    """Dibuja una etiqueta rectangular estricta (90 grados) y devuelve el nuevo X."""
    tw = _text_w(draw, text, font)
    tb = draw.textbbox((0, 0), text, font=font)
    th = max(12, int(tb[3] - tb[1]))
    w = tw + pad_x * 2
    h = th + pad_y * 2
    fill = INK if inverted else BG
    outline = INK if (inverted or dark_border) else LINE
    fg = WHITE if inverted else (INK if dark_border else MUTED)
    draw.rectangle([x, y, x + w, y + h], fill=fill, outline=outline, width=1)
    draw.text((x + pad_x, y + pad_y - tb[1]), text, fill=fg, font=font)
    return x + w + 8


def _draw_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    ratio: float,
    *,
    solid_dark: bool = True,
) -> None:
    """Barra de progreso rectangular a 90 grados con marco nítido de 1px."""
    r = max(0.0, min(1.0, float(ratio)))
    draw.rectangle([x, y, x + w, y + h], fill=TRACK, outline=BORDER_DARK, width=1)
    inner_w = int(round((w - 2) * r))
    if inner_w > 0:
        fill = INK if solid_dark else BODY
        draw.rectangle([x + 1, y + 1, x + 1 + inner_w, y + h - 1], fill=fill)


def _load_logo_for_model(model: Any, size: int = 36) -> Image.Image | None:
    """Carga el icono PNG local del proveedor/modelo si existe en `assets/icons/`."""
    mid = str(getattr(model, "id", "") or "").lower()
    prov = str(getattr(model, "provider", "") or "").lower()
    candidates: list[Path] = []
    if "deepseek" in mid:
        candidates.append(_ASSETS_DIR / "deepseek.png")
    elif "qwen" in mid or "qwq" in mid or "qvq" in mid:
        candidates.append(_ASSETS_DIR / "qwen.png")
    elif "nemotron" in mid or "nvidia" in mid or prov == "nv":
        candidates.append(_ASSETS_DIR / "nvidia.png")
    elif "glm" in mid or "z-ai" in mid or "zhipu" in mid:
        candidates.append(_ASSETS_DIR / "glm.png")
    elif "claude" in mid or "anthropic" in mid:
        candidates.append(_ASSETS_DIR / "claude.png")
    elif "gpt" in mid or "openai" in mid or prov == "openai":
        candidates.append(_ASSETS_DIR / "openai.png")
    elif "gemini" in mid or "gemma" in mid or "google" in mid or "veo" in mid or prov == "google":
        candidates.append(_ASSETS_DIR / "providers" / "gemini.png")
        candidates.append(_ASSETS_DIR.parent / "logos" / "google-gemini.png")
    elif "muse" in mid or "llama" in mid or "meta" in mid:
        candidates.append(_ASSETS_DIR.parent / "logos" / "meta.png")
    elif "grok" in mid or "x-ai" in mid or "xai" in mid or prov == "xai":
        candidates.append(_ASSETS_DIR / "providers" / "xai.png")
    elif "mistral" in mid or "mixtral" in mid or "codestral" in mid or "pixtral" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "mistral.png")
    elif "kimi" in mid or "moonshot" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "moonshot.png")
    elif "minimax" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "minimax.png")
    elif "cohere" in mid or "command-" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "cohere.png")
    elif "perplexity" in mid or "sonar" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "perplexity.png")
    elif "microsoft" in mid or "phi-" in mid or "phi3" in mid or "phi4" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "microsoft.png")
    elif "amazon" in mid or "nova-" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "amazon.png")
    elif "bytedance" in mid or "seedance" in mid or "doubao" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "bytedance.png")
    elif "alibaba" in mid or "happywan" in mid or "wan2" in mid or "wan-" in mid:
        candidates.append(_ASSETS_DIR / "providers" / "alibaba.png")
    if prov == "or":
        candidates.append(_ASSETS_DIR / "providers" / "openrouter.png")
    elif prov == "abl":
        candidates.append(_ASSETS_DIR / "providers" / "refuseless.png")
    elif prov == "groq":
        candidates.append(_ASSETS_DIR / "providers" / "groq.png")

    for p in candidates:
        if p.is_file():
            try:
                with Image.open(p) as im:
                    rgba = im.convert("RGBA")
                    rgba.thumbnail((size, size), Image.Resampling.LANCZOS)
                    return rgba
            except Exception:
                continue
    return None


def _paste_avatar(img: Image.Image, draw: ImageDraw.ImageDraw, x: int, y: int, size: int, avatar_bytes: bytes | None, username: str) -> None:
    """Pega el avatar del usuario en un marco rectangular estricto 90° (o monograma monocromo)."""
    if avatar_bytes:
        try:
            with Image.open(io.BytesIO(avatar_bytes)) as av:
                av_rgb = av.convert("RGBA")
                # Recorte cuadrado centrado
                w, h = av_rgb.size
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                sq = av_rgb.crop((left, top, left + side, top + side)).resize(
                    (size, size), Image.Resampling.LANCZOS
                )
                bg_sq = Image.new("RGBA", (size, size), (*BG, 255))
                bg_sq.alpha_composite(sq)
                img.paste(bg_sq.convert("RGB"), (x, y))
                draw.rectangle([x, y, x + size - 1, y + size - 1], outline=INK, width=2)
                return
        except Exception:
            pass
    # Fallback monograma minimalista blanco/negro 90 grados
    draw.rectangle([x, y, x + size - 1, y + size - 1], fill=INK, outline=INK, width=2)
    initials = "".join(ch for ch in str(username or "N").upper() if ch.isalnum())[:2] or "NL"
    f = _font(int(size * 0.36), weight="bold", lang="en")
    tb = draw.textbbox((0, 0), initials, font=f)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    draw.text((x + (size - tw) // 2, y + (size - th) // 2 - tb[1]), initials, fill=WHITE, font=f)


# ---------------------------------------------------------------------------
# 1. Tarjeta `/perfil`
# ---------------------------------------------------------------------------


_PAID_RANK_BADGES = frozenset(
    {
        "[BASIC]",
        "[PRO]",
        "[PREMIUM]",
        "[MAX]",
        "[ULTRA]",
        "BASIC",
        "PRO",
        "PREMIUM",
        "MAX",
        "ULTRA",
    }
)


def render_profile_card(
    *,
    username: str,
    display_name: str = "",
    avatar_bytes: bytes | None = None,
    rank: str = "[FREEMIUM]",
    is_premium: bool | None = None,
    lang: str = "es",
    byok_info: dict[str, str] | None = None,
    chat_std: dict[str, Any] | None = None,
    chat_abl: dict[str, Any] | None = None,
    images_quota: dict[str, Any] | None = None,
    voice_quota: dict[str, Any] | None = None,
    voice_max_s: int = 90,
    voice_calls_quota: dict[str, Any] | None = None,
    video_quota: dict[str, Any] | None = None,
    animate_quota: dict[str, Any] | None = None,
    agent_quota: dict[str, Any] | None = None,
    agent_enabled: bool = False,
    tokens_used: int = 0,
    tokens_limit: int = 0,
    tokens_exempt: bool = False,
    tone: str = "serio",
    stream_enabled: bool | None = None,
    searches: int = 0,
    total_msgs: int = 0,
    total_imgs: int = 0,
    ban_reason: str | None = None,
    abl_ban_reason: str | None = None,
    strikes_points: int = 0,
    strikes_max: int = 0,
    rpg_info: dict[str, Any] | None = None,
) -> bytes:
    """Renderiza la tarjeta `/perfil` (fondo blanco, JetBrains Mono, 90°, 7 idiomas)."""
    code = i18n.normalize_lang(lang)
    rank_clean = str(rank or "[FREEMIUM]").strip() or "[FREEMIUM]"
    if is_premium is None:
        is_premium = rank_clean.upper() in _PAID_RANK_BADGES
    else:
        is_premium = bool(is_premium)
    eff_strikes_max = strikes_max if strikes_max > 0 else max(3, strikes_points)
    W = 1000
    PAD = 36

    # Calcula altura dinámica exacta según secciones activas
    has_byok = bool(byok_info)
    chat_rows = 1 if has_byok else ((1 if chat_std else 0) + (1 if chat_abl else 0))
    has_alert = bool(ban_reason or abl_ban_reason or strikes_points > 0)
    show_agent = bool(agent_enabled and agent_quota is not None and is_premium)
    show_calls = voice_calls_quota is not None

    H = 44  # top black header bar
    H += 126  # identity row
    H += 20 + chat_rows * 68  # chat bars
    H += 82  # 2-col images + voice row
    if video_quota is not None or animate_quota is not None:
        H += 66  # 2-col video + animate GIF row
    if show_calls:
        H += 66  # unified Llamadas (/voz) minutes bar
    if show_agent:
        H += 68
    H += 108  # bottom 4-col stats grid
    if rpg_info is not None:
        H += 90  # compact RPG strip (76px + 14px gap)
    if has_alert:
        H += 50
    H += 34  # footer

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(13, weight="bold", lang=code)
    f_hdr_ascii = _font(13, weight="medium", lang="en")
    f_name = _font(25, weight="bold", lang=code)
    f_sub = _font(14, weight="regular", lang=code)
    f_lbl = _font(12, weight="bold", lang=code)
    f_val = _font(13, weight="medium", lang=code)
    f_stat_val = _font(16, weight="bold", lang=code)
    f_tag = _font(13, weight="bold", lang="en")
    f_foot = _font(11, weight="regular", lang=code)

    # Marco exterior 2px negro puro (90 grados)
    draw.rectangle([0, 0, W - 1, H - 1], outline=INK, width=2)

    # Franja superior negra (44px)
    draw.rectangle([0, 0, W - 1, 44], fill=INK)
    draw.text((PAD, 14), _cs(code, "profile_hdr"), fill=WHITE, font=f_hdr)
    right_hdr = f"v2.4  //  {code.upper()}"
    rw = _text_w(draw, right_hdr, f_hdr_ascii)
    draw.text((W - PAD - rw, 14), right_hdr, fill=(210, 214, 220), font=f_hdr_ascii)

    # Fila de identidad
    y = 66
    _paste_avatar(img, draw, PAD, y, 80, avatar_bytes, display_name or username)

    # Badge de rango a la derecha (rectangular 90°)
    rank_txt = rank_clean
    r_tw = _text_w(draw, rank_txt, f_tag)
    r_w = r_tw + 24
    r_x = W - PAD - r_w
    draw.rectangle(
        [r_x, y + 4, r_x + r_w, y + 36],
        fill=INK if is_premium else BG,
        outline=INK,
        width=2,
    )
    draw.text(
        (r_x + 12, y + 12),
        rank_txt,
        fill=WHITE if is_premium else INK,
        font=f_tag,
    )

    name_x = PAD + 100
    max_name_w = max(180, r_x - name_x - 16)
    title_name = _clip_px(draw, display_name or username, f_name, max_name_w)
    emoji_render.draw_text(img, draw, (name_x, y + 2), title_name, f_name, INK)

    if has_byok and byok_info:
        sub_txt = (
            f"@{username}  ·  {byok_info.get('model_id', '')} ({byok_info.get('provider', '')})"
        )
        emoji_render.draw_text(img, draw, (name_x, y + 38), _clip_px(draw, sub_txt, f_sub, max_name_w), f_sub, BODY)
        kh = str(byok_info.get("key_hint") or "").strip()
        byok_tag = f"{_cs(code, 'byok_active')} · {kh}" if kh else _cs(code, "byok_active")
        _draw_tag(
            draw,
            name_x,
            y + 60,
            byok_tag,
            _font(11, weight="bold", lang=code),
            inverted=True,
            pad_x=8,
            pad_y=3,
        )
    else:
        emoji_render.draw_text(img, draw, (name_x, y + 38), _clip_px(draw, f"@{username}", f_sub, max_name_w), f_sub, MUTED)
        if strikes_points > 0:
            _draw_tag(
                draw,
                name_x,
                y + 60,
                _cs(code, "strikes", p=strikes_points, m=eff_strikes_max),
                _font(11, weight="bold", lang=code),
                inverted=False,
                dark_border=True,
                pad_x=8,
                pad_y=3,
            )

    y = 170
    draw.line([(PAD, y), (W - PAD, y)], fill=LINE, width=1)
    y += 18

    # Helper de fila de barra completa
    def draw_quota_row(label: str, req: int, quota: int, *, exempt: bool, right_extra: str = "", force_full_text: str = "") -> None:
        nonlocal y
        draw.text((PAD, y), label, fill=INK, font=f_lbl)
        if force_full_text:
            val_txt = force_full_text
            ratio = 1.0
        elif exempt:
            val_txt = _cs(code, "unlimited") + (f" · {right_extra}" if right_extra else "")
            ratio = 1.0
        else:
            ratio = min(req / quota, 1.0) if quota > 0 else 0.0
            val_txt = f"{req} / {quota}" + (f" · {right_extra}" if right_extra else "")
        vw = _text_w(draw, val_txt, f_val)
        draw.text((W - PAD - vw, y - 1), val_txt, fill=BODY if not force_full_text else INK, font=f_val)
        _draw_bar(draw, PAD, y + 22, W - PAD * 2, 16, ratio)
        y += 66

    # Barras de chat IA
    if has_byok:
        draw_quota_row(
            _cs(code, "byok_chat"),
            0,
            1,
            exempt=True,
            force_full_text=_cs(code, "byok_unlimited"),
        )
    else:
        if chat_std:
            draw_quota_row(
                _cs(code, "chat_std"),
                int(chat_std.get("requests", 0)),
                int(chat_std.get("quota", 0)),
                exempt=bool(chat_std.get("exempt")),
                right_extra=f"{chat_std.get('hours', 5)}h",
            )
        if chat_abl:
            draw_quota_row(
                _cs(code, "chat_abl"),
                int(chat_abl.get("requests", 0)),
                int(chat_abl.get("quota", 0)),
                exempt=bool(chat_abl.get("exempt")),
                right_extra=f"{chat_abl.get('hours', 5)}h",
            )

    # Fila 2 columnas: Imágenes (izq) + Voz .ogg (der)
    col_gap = 28
    col_w = (W - PAD * 2 - col_gap) // 2

    def draw_half_bar(x0: int, label: str, q_obj: dict[str, Any] | None, extra: str = "") -> None:
        q_obj = q_obj or {}
        req = int(q_obj.get("requests", 0))
        q = int(q_obj.get("quota", 0))
        ex = bool(q_obj.get("exempt"))
        draw.text((x0, y), label, fill=INK, font=f_lbl)
        txt = _cs(code, "unlimited") if ex else f"{req}/{q}"
        if extra:
            txt = f"{txt} · {extra}"
        txt = _clip_px(draw, txt, f_val, col_w - _text_w(draw, label, f_lbl) - 10)
        vw = _text_w(draw, txt, f_val)
        draw.text((x0 + col_w - vw, y - 1), txt, fill=BODY, font=f_val)
        ratio = 1.0 if ex else (min(req / q, 1.0) if q > 0 else 0.0)
        _draw_bar(draw, x0, y + 22, col_w, 14, ratio)

    draw_half_bar(PAD, _cs(code, "images"), images_quota)
    draw_half_bar(
        PAD + col_w + col_gap,
        _cs(code, "voice"),
        voice_quota,
        extra=_cs(code, "max_sec", sec=voice_max_s),
    )
    y += 66

    # Fila 2 columnas: Vídeos IA (izq) + GIF animado (der)
    if video_quota is not None or animate_quota is not None:
        def _win_label(q_obj: dict[str, Any] | None) -> str:
            hrs = int((q_obj or {}).get("hours", 0) or 0)
            if hrs >= 24 and hrs % 24 == 0:
                return f"{hrs // 24}{_cs(code, 'days_unit')}"
            return f"{hrs}h" if hrs > 0 else ""

        if video_quota is not None:
            draw_half_bar(PAD, _cs(code, "videos"), video_quota, extra=_win_label(video_quota))
        if animate_quota is not None:
            draw_half_bar(
                PAD + col_w + col_gap,
                _cs(code, "animate"),
                animate_quota,
                extra=_win_label(animate_quota),
            )
        y += 66

    # Barra unificada de Llamadas (`/voz`) en minutos
    if show_calls and voice_calls_quota is not None:
        c_byok = bool(voice_calls_quota.get("byok"))
        c_ex = bool(voice_calls_quota.get("exempt"))
        c_hrs = int(voice_calls_quota.get("hours", 168) or 168)
        c_win = f"{c_hrs // 24}{_cs(code, 'days_unit')}" if (c_hrs >= 24 and c_hrs % 24 == 0) else f"{c_hrs}h"
        if c_byok:
            draw_quota_row(
                _cs(code, "calls"),
                0,
                1,
                exempt=True,
                force_full_text=_cs(code, "byok_unlimited"),
            )
        else:
            q_min = int(voice_calls_quota.get("limit_minutes", voice_calls_quota.get("quota_minutes", 0)) or 0)
            used_sec = int(voice_calls_quota.get("used_seconds", 0) or 0)
            used_min = used_sec / 60.0
            min_u = _cs(code, "min_unit")
            draw.text((PAD, y), _cs(code, "calls"), fill=INK, font=f_lbl)
            if c_ex:
                val_txt = f"{_cs(code, 'unlimited')} · {c_win}"
                ratio = 1.0
            else:
                val_txt = f"{used_min:.1f} / {q_min} {min_u} · {c_win}"
                ratio = min(used_min / q_min, 1.0) if q_min > 0 else 0.0
            vw = _text_w(draw, val_txt, f_val)
            draw.text((W - PAD - vw, y - 1), val_txt, fill=BODY, font=f_val)
            _draw_bar(draw, PAD, y + 22, W - PAD * 2, 16, ratio)
            y += 66

    # Barra de Agentic quota (solo visible para usuarios [PREMIUM])
    if show_agent:
        if has_byok:
            draw_quota_row(
                _cs(code, "agent"),
                0,
                1,
                exempt=True,
                force_full_text=_cs(code, "byok_unlimited"),
            )
        else:
            a_req = int(agent_quota.get("requests", 0))
            a_q = int(agent_quota.get("quota", 0))
            a_days = int(agent_quota.get("days", 7))
            draw_quota_row(
                _cs(code, "agent"),
                a_req,
                a_q,
                exempt=bool(agent_quota.get("exempt")),
                right_extra=f"{a_days}{_cs(code, 'days_unit')}",
            )

    # Rejilla inferior de 4 estadísticas (borde rectangular 1px)
    y += 6
    grid_h = 84
    grid_w = W - PAD * 2
    cell_w = grid_w // 4
    draw.rectangle([PAD, y, PAD + grid_w, y + grid_h], fill=SURFACE, outline=BORDER_DARK, width=1)
    for i in range(1, 4):
        cx = PAD + cell_w * i
        draw.line([(cx, y), (cx, y + grid_h)], fill=LINE, width=1)

    if has_byok:
        tok_val = "∞ BYOK"
    elif tokens_exempt or not tokens_limit:
        tok_val = f"{tokens_used:,} / ∞"
    else:
        tok_val = f"{tokens_used:,}/{tokens_limit:,}"

    third_lbl = _cs(code, "stream") if is_premium and stream_enabled is not None else _cs(code, "searches")
    third_val = (
        (_cs(code, "on") if stream_enabled else _cs(code, "off"))
        if (is_premium and stream_enabled is not None)
        else str(searches)
    )
    act_val = f"{total_msgs}{_cs(code, 'msg_unit')} · {total_imgs}{_cs(code, 'img_unit')}"

    cells = [
        (_cs(code, "tokens"), tok_val),
        (_cs(code, "tone"), str(tone or "serio")),
        (third_lbl, third_val),
        (_cs(code, "activity"), act_val),
    ]
    for idx, (clbl, cval) in enumerate(cells):
        cx = PAD + idx * cell_w + 14
        draw.text((cx, y + 14), _clip_px(draw, clbl, f_lbl, cell_w - 24), fill=MUTED, font=f_lbl)
        emoji_render.draw_text(img, draw, (cx, y + 40), _clip_px(draw, cval, f_stat_val, cell_w - 24), f_stat_val, INK)

    y += grid_h + 14

    if rpg_info is not None:
        from .rpg.cards import render_profile_rpg_strip

        strip_img = render_profile_rpg_strip(
            level=int(rpg_info.get("level", 1) or 1),
            xp=int(rpg_info.get("xp", rpg_info.get("level_xp", 0)) or 0),
            next_xp=int(rpg_info.get("next_xp", rpg_info.get("next_level_xp", 100)) or 100),
            global_rank=rpg_info.get("global_rank"),
            credits=int(rpg_info.get("credits", 0) or 0),
            shards=int(rpg_info.get("shards", 0) or 0),
            active_pet=rpg_info.get("active_pet"),
            equipped_bg=str(rpg_info.get("equipped_bg") or "bg_default"),
            equipped_badge=rpg_info.get("equipped_badge"),
            width=W - PAD * 2,
            height=76,
            lang=code,
        )
        img.paste(strip_img, (PAD, y))
        y += strip_img.height + 14

    if has_alert:
        alerts = []
        if ban_reason:
            alerts.append(f"{_cs(code, 'banned')}: {ban_reason}")
        if abl_ban_reason:
            alerts.append(f"ABLITERATED {_cs(code, 'restricted')}: {abl_ban_reason}")
        if strikes_points > 0 and not alerts:
            alerts.append(_cs(code, "strikes", p=strikes_points, m=eff_strikes_max))
        alert_txt = "  |  ".join(alerts)
        draw.rectangle([PAD, y, W - PAD, y + 34], fill=INK)
        draw.text(
            (PAD + 12, y + 9),
            _clip_px(draw, alert_txt, f_lbl, W - PAD * 2 - 24),
            fill=WHITE,
            font=f_lbl,
        )
        y += 44

    # Pie minimalista
    foot_left = f"NULL  ·  {rank_clean}"
    foot_right = "echocore.dev/null/commands"
    draw.text((PAD, H - 24), foot_left, fill=MUTED, font=f_foot)
    frw = _text_w(draw, foot_right, _font(11, weight="regular", lang="en"))
    draw.text((W - PAD - frw, H - 24), foot_right, fill=MUTED, font=_font(11, weight="regular", lang="en"))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
def _model_price_localized(model: Any, code: str) -> str:
    if getattr(model, "zero_cost", False):
        return _cs(code, "price_free")
    inp = getattr(model, "input_price", None)
    out = getattr(model, "output_price", None)
    if inp is not None and out is not None:
        return _cs(code, "price_paid", inp=f"{float(inp):.2f}", out=f"{float(out):.2f}")
    return model.price_label() if hasattr(model, "price_label") else _cs(code, "price_free")


def _localize_limits(text: str, code: str) -> str:
    clean = str(text or "").strip()
    if not clean or code == "es":
        return clean
    try:
        from .i18n_runtime import translate_ui_text
        return translate_ui_text(code, clean)
    except Exception:
        return clean


def render_models_card(
    models: list[Any],
    *,
    lang: str = "es",
    category_key: str = "all",
    selected_key: str | None = None,
    byok_info: dict[str, str] | None = None,
    onboarding: bool = False,
    step: int = 1,
) -> bytes:
    """Renderiza la tarjeta `/modelo` minimalista (fondo blanco, JetBrains Mono, 90°, 7 idiomas)."""
    code = i18n.normalize_lang(lang)
    W = 1040
    PAD = 36
    ROW_H = 102
    ROW_GAP = 12

    shown = list(models)[:10]
    has_byok = bool(byok_info)

    H = 44  # top black strip
    H += 52  # sub-bar / category + step hint
    if has_byok:
        H += 42
    H += max(1, len(shown)) * (ROW_H + ROW_GAP) + 12
    H += 46  # bottom instruction strip
    H += 28  # footer

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(13, weight="bold", lang=code)
    f_cat = _font(15, weight="bold", lang=code)
    f_mname = _font(18, weight="bold", lang="en")
    f_sub = _font(12, weight="regular", lang=code)
    f_lbl = _font(11, weight="bold", lang=code)
    f_num = _font(12, weight="bold", lang="en")
    f_tag = _font(11, weight="bold", lang=code)
    f_foot = _font(11, weight="regular", lang=code)

    draw.rectangle([0, 0, W - 1, H - 1], outline=INK, width=2)
    draw.rectangle([0, 0, W - 1, 44], fill=INK)
    hdr_txt = _cs(code, "onboard_hdr" if onboarding else "models_hdr")
    draw.text((PAD, 14), hdr_txt, fill=WHITE, font=f_hdr)
    right_hdr = f"{len(shown)} {_cs(code, 'models_word')}  //  {code.upper()}"
    rw = _text_w(draw, right_hdr, f_hdr)
    draw.text((W - PAD - rw, 14), right_hdr, fill=(210, 214, 220), font=f_hdr)

    y = 60
    cat_label = _cs(code, f"cat_{category_key}") if f"cat_{category_key}" in CARD_STRINGS["es"] else category_key.upper()
    draw.text((PAD, y), cat_label, fill=INK, font=f_cat)
    step_badge = f"{_cs(code, 'step_word')} {step}/2"
    sbw = _text_w(draw, step_badge, f_lbl) + 18
    draw.rectangle([W - PAD - sbw, y - 2, W - PAD, y + 22], fill=SURFACE, outline=BORDER_DARK, width=1)
    draw.text((W - PAD - sbw + 9, y + 3), step_badge, fill=INK, font=f_lbl)
    y += 34

    if has_byok and byok_info:
        btxt = _cs(
            code,
            "byok_override",
            model=byok_info.get("model_id", ""),
            provider=byok_info.get("provider", ""),
        )
        draw.rectangle([PAD, y, W - PAD, y + 30], fill=INK)
        draw.text((PAD + 12, y + 7), _clip_px(draw, btxt, f_lbl, W - PAD * 2 - 24), fill=WHITE, font=f_lbl)
        y += 40

    if not shown:
        draw.rectangle([PAD, y, W - PAD, y + ROW_H], fill=SURFACE, outline=LINE, width=1)
        draw.text((PAD + 20, y + 40), _cs(code, "no_models"), fill=MUTED, font=f_sub)
        y += ROW_H + ROW_GAP
    else:
        for m in shown:
            is_sel = bool(selected_key and getattr(m, "key", None) == selected_key and not has_byok)
            box_bg = SURFACE if is_sel else BG
            box_border = INK if is_sel else LINE
            box_w = 2 if is_sel else 1
            draw.rectangle([PAD, y, W - PAD, y + ROW_H], fill=box_bg, outline=box_border, width=box_w)

            # Barra lateral negra de 5px si es el modelo activo
            if is_sel:
                draw.rectangle([PAD, y, PAD + 5, y + ROW_H], fill=INK)

            # Logo del modelo/proveedor (36x36)
            lx = PAD + 18
            ly = y + (ROW_H - 38) // 2
            logo = _load_logo_for_model(m, size=34)
            draw.rectangle([lx, ly, lx + 38, ly + 38], fill=BG, outline=LINE, width=1)
            if logo is not None:
                lw, lh = logo.size
                tile = Image.new("RGBA", (36, 36), (*BG, 255))
                tile.alpha_composite(logo, ((36 - lw) // 2, (36 - lh) // 2))
                img.paste(tile.convert("RGB"), (lx + 1, ly + 1))
            else:
                abbr = (str(getattr(m, "label", "AI"))[:2]).upper()
                draw.text((lx + 9, ly + 10), abbr, fill=INK, font=f_num)

            # Columna central: nombre, tags y resumen
            tx = lx + 54
            metrics_x = W - PAD - 310
            max_title_w = metrics_x - tx - 16
            dname = m.display_name() if hasattr(m, "display_name") else str(getattr(m, "label", ""))
            draw.text((tx, y + 14), _clip_px(draw, dname, f_mname, max_title_w), fill=INK, font=f_mname)

            # Tags rectangulares
            tag_x = tx
            tag_y = y + 42
            if is_sel:
                tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "active_tag"), f_tag, inverted=True, pad_x=7, pad_y=3)
            if getattr(m, "premium", False):
                tag_x = _draw_tag(draw, tag_x, tag_y, "PREMIUM", f_tag, inverted=True, pad_x=7, pad_y=3)
            elif getattr(m, "zero_cost", False):
                tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "free_tag"), f_tag, inverted=False, dark_border=True, pad_x=7, pad_y=3)
            if getattr(m, "uncensored", False):
                tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "uncensored_tag"), f_tag, inverted=False, dark_border=True, pad_x=7, pad_y=3)
            if getattr(m, "default", False):
                tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "default_tag"), f_tag, inverted=False, dark_border=False, pad_x=7, pad_y=3)

            # Línea inferior descriptiva
            price_line = _model_price_localized(m, code)
            sub_info = f"{_cs(code, 'ctx_1m')}  ·  {price_line}" if price_line else _cs(code, "ctx_1m")
            draw.text((tx, y + 74), _clip_px(draw, sub_info, f_sub, max_title_w), fill=MUTED, font=f_sub)

            # Columna derecha: 2 micro-barras (Inteligencia + Velocidad)
            draw.line([(metrics_x - 14, y + 12), (metrics_x - 14, y + ROW_H - 12)], fill=LINE, width=1)
            bar_w = 290
            intel = int(getattr(m, "intelligence_index", 0) or 0)
            speed = int(getattr(m, "token_speed", 0) or 0)

            # Inteligencia (/ 100)
            draw.text((metrics_x, y + 16), _cs(code, "intel"), fill=MUTED, font=f_lbl)
            itxt = f"{intel}/100" if intel > 0 else "—"
            iw = _text_w(draw, itxt, f_num)
            draw.text((metrics_x + bar_w - iw, y + 15), itxt, fill=INK, font=f_num)
            _draw_bar(draw, metrics_x, y + 34, bar_w, 10, intel / 60.0 if intel > 0 else 0.0)

            # Velocidad (tok/s)
            draw.text((metrics_x, y + 58), _cs(code, "speed"), fill=MUTED, font=f_lbl)
            stxt = f"{speed} t/s" if speed > 0 else "—"
            sw = _text_w(draw, stxt, f_num)
            draw.text((metrics_x + bar_w - sw, y + 57), stxt, fill=INK, font=f_num)
            _draw_bar(draw, metrics_x, y + 76, bar_w, 10, speed / 220.0 if speed > 0 else 0.0, solid_dark=False)

            y += ROW_H + ROW_GAP

    # Franja inferior de instrucción de paso
    hint_key = "step1_hint" if step == 1 else "step2_hint"
    draw.rectangle([PAD, y + 2, W - PAD, y + 38], fill=SURFACE, outline=BORDER_DARK, width=1)
    draw.text((PAD + 14, y + 12), _clip_px(draw, _cs(code, hint_key), f_lbl, W - PAD * 2 - 28), fill=INK, font=f_lbl)

    # Pie
    draw.text((PAD, H - 22), "NULL // CATALOG", fill=MUTED, font=f_foot)
    fr = "BYOK: /byok panel"
    frw = _text_w(draw, fr, _font(11, weight="regular", lang="en"))
    draw.text((W - PAD - frw, H - 22), fr, fill=MUTED, font=_font(11, weight="regular", lang="en"))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
def render_model_confirmed_card(
    model: Any,
    *,
    lang: str = "es",
    onboarding: bool = False,
) -> bytes:
    """Renderiza la tarjeta de confirmación minimalista tras elegir un modelo en `/modelo`."""
    code = i18n.normalize_lang(lang)
    W = 920
    H = 340 if not onboarding else 372
    PAD = 36

    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_hdr = _font(13, weight="bold", lang=code)
    f_name = _font(26, weight="bold", lang="en")
    f_lbl = _font(12, weight="bold", lang=code)
    f_stat = _font(20, weight="bold", lang="en")
    f_sub = _font(13, weight="regular", lang=code)
    f_tag = _font(11, weight="bold", lang=code)

    draw.rectangle([0, 0, W - 1, H - 1], outline=INK, width=2)
    draw.rectangle([0, 0, W - 1, 44], fill=INK)
    draw.text((PAD, 14), f"✓  {_cs(code, 'saved_banner')}", fill=WHITE, font=f_hdr)

    # Cabecera del modelo
    y = 66
    logo = _load_logo_for_model(model, size=56)
    draw.rectangle([PAD, y, PAD + 66, y + 66], fill=BG, outline=INK, width=2)
    if logo is not None:
        lw, lh = logo.size
        tile = Image.new("RGBA", (62, 62), (*BG, 255))
        tile.alpha_composite(logo, ((62 - lw) // 2, (62 - lh) // 2))
        img.paste(tile.convert("RGB"), (PAD + 2, y + 2))
    else:
        abbr = (str(getattr(model, "label", "AI"))[:2]).upper()
        draw.text((PAD + 18, y + 20), abbr, fill=INK, font=f_stat)

    tx = PAD + 86
    dname = model.display_name() if hasattr(model, "display_name") else str(getattr(model, "label", ""))
    draw.text((tx, y + 2), _clip_px(draw, dname, f_name, W - tx - PAD), fill=INK, font=f_name)

    tag_x = tx
    tag_y = y + 40
    tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "active_tag"), f_tag, inverted=True, pad_x=8, pad_y=3)
    if getattr(model, "premium", False):
        tag_x = _draw_tag(draw, tag_x, tag_y, "PREMIUM", f_tag, inverted=True, pad_x=8, pad_y=3)
    elif getattr(model, "zero_cost", False):
        tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "free_tag"), f_tag, inverted=False, dark_border=True, pad_x=8, pad_y=3)
    if getattr(model, "uncensored", False):
        tag_x = _draw_tag(draw, tag_x, tag_y, _cs(code, "uncensored_tag"), f_tag, inverted=False, dark_border=True, pad_x=8, pad_y=3)

    # Rejilla de 3 métricas rectangulares
    y = 156
    grid_w = W - PAD * 2
    cell_w = grid_w // 3
    cell_h = 104
    draw.rectangle([PAD, y, PAD + grid_w, y + cell_h], fill=SURFACE, outline=BORDER_DARK, width=1)
    for i in range(1, 3):
        draw.line([(PAD + cell_w * i, y), (PAD + cell_w * i, y + cell_h)], fill=LINE, width=1)

    intel = int(getattr(model, "intelligence_index", 0) or 0)
    speed = int(getattr(model, "token_speed", 0) or 0)
    price = _model_price_localized(model, code)

    # Celda 1: Inteligencia
    c1x = PAD + 16
    draw.text((c1x, y + 14), _cs(code, "intel"), fill=MUTED, font=f_lbl)
    draw.text((c1x, y + 36), f"{intel} / 100" if intel else "—", fill=INK, font=f_stat)
    _draw_bar(draw, c1x, y + 74, cell_w - 32, 12, intel / 60.0 if intel else 0.0)

    # Celda 2: Velocidad
    c2x = PAD + cell_w + 16
    draw.text((c2x, y + 14), _cs(code, "speed"), fill=MUTED, font=f_lbl)
    draw.text((c2x, y + 36), f"{speed} tok/s" if speed else "—", fill=INK, font=f_stat)
    _draw_bar(draw, c2x, y + 74, cell_w - 32, 12, speed / 220.0 if speed else 0.0, solid_dark=False)

    # Celda 3: Contexto / Precio
    c3x = PAD + cell_w * 2 + 16
    draw.text((c3x, y + 14), _cs(code, "context"), fill=MUTED, font=f_lbl)
    draw.text((c3x, y + 38), _cs(code, "ctx_1m"), fill=INK, font=_font(16, weight="bold", lang=code))
    draw.text((c3x, y + 68), _clip_px(draw, price, f_sub, cell_w - 32), fill=MUTED, font=f_sub)

    y += cell_h + 18
    limits = _localize_limits(str(getattr(model, "limits", "") or ""), code)
    if limits:
        draw.text((PAD, y), _clip_px(draw, limits, f_sub, W - PAD * 2), fill=BODY, font=f_sub)
    if onboarding:
        draw.text((PAD, y + 26), _clip_px(draw, _cs(code, "onboard_note"), f_lbl, W - PAD * 2), fill=INK, font=f_lbl)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_avatar_grid_card(
    *,
    username: str,
    display_name: str,
    user_id: int,
    items: list[dict[str, Any]],
    page: int = 1,
    total_pages: int = 1,
    total_count: int | None = None,
    start_index: int = 1,
    lang: str = "es",
) -> bytes:
    """Renderiza únicamente la rejilla pura de avatares (hasta 5×5 = 25/página), sin títulos ni fondo blanco."""
    page_items = list(items[:25])
    count = max(1, len(page_items))
    cols = min(5, count)
    rows = max(1, min(5, math.ceil(count / cols)))
    TILE = 200
    W = cols * TILE
    H = rows * TILE

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    for i, item in enumerate(page_items):
        r = i // cols
        c = i % cols
        tx = c * TILE
        ty = r * TILE

        raw_img = item.get("image_bytes")
        pasted = False
        if raw_img:
            try:
                with Image.open(io.BytesIO(raw_img)) as av:
                    rgba = av.convert("RGBA")
                    aw, ah = rgba.size
                    side = min(aw, ah)
                    if side > 0:
                        left = (aw - side) // 2
                        top = (ah - side) // 2
                        sq = rgba.crop((left, top, left + side, top + side))
                        sq = sq.resize((TILE, TILE), Image.Resampling.LANCZOS)
                        img.paste(sq, (tx, ty))
                        pasted = True
            except Exception:
                pasted = False

        if not pasted:
            draw.rectangle([tx, ty, tx + TILE - 1, ty + TILE - 1], fill=(24, 24, 28, 255))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
