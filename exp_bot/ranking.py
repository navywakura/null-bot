"""Módulo /ranking: seguimiento semanal/mensual de mensajes y voz + embeds personalizables."""

from __future__ import annotations

import calendar
import logging
import re
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import discord

from . import i18n_runtime
from .icons import configured_icons
from .present import ACCENT

RANKING_DEFAULT_COLOR = 0xF0F0F0

log = logging.getLogger(__name__)


def _store_guild_lang(store, guild_id: int | None) -> str:
    if store is None or not guild_id:
        return "es"
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            return i18n_runtime.normalize_lang(fn(int(guild_id)))
        except Exception:
            return "es"
    return "es"

NO_MENTIONS = discord.AllowedMentions.none()

WEEKDAYS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
WEEKDAY_MAP = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "miércoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "sábado": 5,
    "domingo": 6,
}

MONTHS_SHORT = {
    "es": ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"),
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "fr": ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."),
    "zh": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"),
    "ja": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"),
    "pt": ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"),
    "de": ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"),
}

MONTHS_FULL = {
    "es": (
        "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
    ),
    "en": (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
    "fr": (
        "Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
        "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre",
    ),
    "zh": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"),
    "ja": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"),
    "pt": (
        "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
        "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
    ),
    "de": (
        "Januar", "Februar", "März", "April", "Mai", "Juni",
        "Juli", "August", "September", "Oktober", "November", "Dezember",
    ),
}

DEFAULT_MEDALS = (
    "<:rank_diamond:1580097015608643664>",
    "<:rank_gold:1580097017223319702>",
    "<:rank_white:1580097018762891264>",
)
DEFAULT_MSG_EMOJI = "<:rank_chat:1580098011873157130>"
DEFAULT_VOICE_EMOJI = "<:rank_waveform:1580097020201402449>"
DEFAULT_TROPHY_URL = "https://cdn.discordapp.com/emojis/1580097021828927508.png"


def _ranking_icons(icons=None) -> tuple[tuple[str, str, str], str, str, str]:
    """Devuelve `(medallas_top3, emoji_mensajes, emoji_voz, url_trofeo_titulo)` usando los Application Emojis."""
    pool = dict(icons or {})
    if not pool:
        try:
            pool = configured_icons()
        except Exception:
            pool = {}
    medals = (
        str(pool.get("rank_top1") or DEFAULT_MEDALS[0]),
        str(pool.get("rank_top2") or DEFAULT_MEDALS[1]),
        str(pool.get("rank_top3") or DEFAULT_MEDALS[2]),
    )
    msg_emoji = str(pool.get("rank_msg") or DEFAULT_MSG_EMOJI)
    voice_emoji = str(pool.get("rank_voice") or DEFAULT_VOICE_EMOJI)
    trophy_obj = pool.get("rank_trophy")
    trophy_url = str(getattr(trophy_obj, "url", "") or "") or DEFAULT_TROPHY_URL
    return medals, msg_emoji, voice_emoji, trophy_url


DEFAULTS_BY_LANG = {
    "es": {
        "title_weekly": "Ranking Semanal · {servidor}",
        "title_monthly": "Ranking Mensual · {servidor}",
        "description": "{rango}\n**{total_mensajes}** mensajes · **{total_voz}** en voz",
        "messages_title": "{icono_mensajes} Mensajes",
        "voice_title": "{icono_voz} Voz",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Semanal",
        "period_monthly": "Mensual",
        "msgs_unit": "msgs",
        "empty_messages": "*Sin mensajes en este periodo.*",
        "empty_voice": "*Sin actividad de voz en este periodo.*",
        "preview_sample_note": "*Vista previa de ejemplo (aún sin actividad registrada).*",
        "next_reset": "Próximo reinicio: {ts}",
    },
    "en": {
        "title_weekly": "Weekly Ranking · {servidor}",
        "title_monthly": "Monthly Ranking · {servidor}",
        "description": "{rango}\n**{total_mensajes}** messages · **{total_voz}** in voice",
        "messages_title": "{icono_mensajes} Messages",
        "voice_title": "{icono_voz} Voice",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Weekly",
        "period_monthly": "Monthly",
        "msgs_unit": "msgs",
        "empty_messages": "*No messages in this period.*",
        "empty_voice": "*No voice activity in this period.*",
        "preview_sample_note": "*Sample preview (no activity recorded yet).*",
        "next_reset": "Next reset: {ts}",
    },
    "fr": {
        "title_weekly": "Classement Hebdomadaire · {servidor}",
        "title_monthly": "Classement Mensuel · {servidor}",
        "description": "{rango}\n**{total_mensajes}** messages · **{total_voz}** en vocal",
        "messages_title": "{icono_mensajes} Messages",
        "voice_title": "{icono_voz} Vocal",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Hebdomadaire",
        "period_monthly": "Mensuel",
        "msgs_unit": "msgs",
        "empty_messages": "*Aucun message sur cette période.*",
        "empty_voice": "*Aucune activité vocale sur cette période.*",
        "preview_sample_note": "*Aperçu d'exemple (aucune activité enregistrée).*",
        "next_reset": "Prochaine réinitialisation : {ts}",
    },
    "zh": {
        "title_weekly": "每周排行榜 · {servidor}",
        "title_monthly": "每月排行榜 · {servidor}",
        "description": "{rango}\n**{total_mensajes}** 条消息 · **{total_voz}** 语音时长",
        "messages_title": "{icono_mensajes} 消息",
        "voice_title": "{icono_voz} 语音",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "每周",
        "period_monthly": "每月",
        "msgs_unit": "条",
        "empty_messages": "*本期暂无消息记录。*",
        "empty_voice": "*本期暂无语音活动。*",
        "preview_sample_note": "*示例预览（暂无记录的活动）。*",
        "next_reset": "下次重置：{ts}",
    },
    "ja": {
        "title_weekly": "週間ランキング · {servidor}",
        "title_monthly": "月間ランキング · {servidor}",
        "description": "{rango}\n**{total_mensajes}** メッセージ · **{total_voz}** 通話時間",
        "messages_title": "{icono_mensajes} メッセージ",
        "voice_title": "{icono_voz} ボイス",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "週間",
        "period_monthly": "月間",
        "msgs_unit": "件",
        "empty_messages": "*この期間のメッセージはありません。*",
        "empty_voice": "*この期間のボイス活動はありません。*",
        "preview_sample_note": "*サンプルプレビュー（まだ活動記録がありません）。*",
        "next_reset": "次回リセット：{ts}",
    },
    "pt": {
        "title_weekly": "Ranking Semanal · {servidor}",
        "title_monthly": "Ranking Mensal · {servidor}",
        "description": "{rango}\n**{total_mensajes}** mensagens · **{total_voz}** em voz",
        "messages_title": "{icono_mensajes} Mensagens",
        "voice_title": "{icono_voz} Voz",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Semanal",
        "period_monthly": "Mensal",
        "msgs_unit": "msgs",
        "empty_messages": "*Sem mensagens neste período.*",
        "empty_voice": "*Sem atividade de voz neste período.*",
        "preview_sample_note": "*Prévia de exemplo (ainda sem atividade registrada).*",
        "next_reset": "Próximo reinício: {ts}",
    },
    "de": {
        "title_weekly": "Wöchentliches Ranking · {servidor}",
        "title_monthly": "Monatliches Ranking · {servidor}",
        "description": "{rango}\n**{total_mensajes}** Nachrichten · **{total_voz}** im Voice",
        "messages_title": "{icono_mensajes} Nachrichten",
        "voice_title": "{icono_voz} Voice",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Wöchentlich",
        "period_monthly": "Monatlich",
        "msgs_unit": "Nachr.",
        "empty_messages": "*Keine Nachrichten in diesem Zeitraum.*",
        "empty_voice": "*Keine Voice-Aktivität in diesem Zeitraum.*",
        "preview_sample_note": "*Beispielvorschau (noch keine Aktivität erfasst).*",
        "next_reset": "Nächster Reset: {ts}",
    },
}

_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")


def tz_for(tz_name: str = "Europe/Madrid") -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or "Europe/Madrid")
    except Exception:
        return ZoneInfo("UTC")


def now_local(tz_name: str = "Europe/Madrid", *, ts: float | int | None = None) -> datetime:
    tz = tz_for(tz_name)
    if ts is None:
        return datetime.now(tz)
    return datetime.fromtimestamp(float(ts), tz)


def day_str(ts: float | int | None = None, *, tz_name: str = "Europe/Madrid") -> str:
    return now_local(tz_name, ts=ts).strftime("%Y-%m-%d")


def split_seconds_by_day(
    start_ts: int,
    end_ts: int,
    *,
    tz_name: str = "Europe/Madrid",
    max_seconds: int | None = 86400,
) -> list[tuple[str, int]]:
    """Divide una duración [start_ts, end_ts] por días naturales en la zona horaria dada."""
    s = int(start_ts)
    e = int(end_ts)
    if e <= s:
        return []
    if max_seconds is not None and (e - s) > max_seconds:
        e = s + int(max_seconds)
    tz = tz_for(tz_name)
    cur = datetime.fromtimestamp(s, tz)
    end_dt = datetime.fromtimestamp(e, tz)
    out: list[tuple[str, int]] = []
    while cur < end_dt:
        next_day_date = cur.date() + timedelta(days=1)
        next_midnight = datetime(
            next_day_date.year, next_day_date.month, next_day_date.day, 0, 0, 0, tzinfo=tz
        )
        seg_end = end_dt if end_dt <= next_midnight else next_midnight
        secs = int((seg_end - cur).total_seconds())
        if secs > 0:
            out.append((cur.strftime("%Y-%m-%d"), secs))
        cur = seg_end
    return out


def format_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return f"{sec}s"
    mins, _ = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    if hours <= 0:
        return f"{mins}m"
    if mins == 0:
        return f"{hours}h"
    return f"{hours}h {mins:02d}m"


def _fmt_date_range(start_d, end_d, lang: str = "es") -> str:
    code = lang if lang in MONTHS_SHORT else "es"
    months = MONTHS_SHORT[code]
    if start_d.year == end_d.year:
        return (
            f"{start_d.day:02d} {months[start_d.month - 1]} – "
            f"{end_d.day:02d} {months[end_d.month - 1]} {end_d.year}"
        )
    return (
        f"{start_d.day:02d} {months[start_d.month - 1]} {start_d.year} – "
        f"{end_d.day:02d} {months[end_d.month - 1]} {end_d.year}"
    )


def current_week_window(now: datetime, *, lang: str = "es") -> tuple[str, str, str, str]:
    start_d = now.date() - timedelta(days=now.weekday())
    end_d = start_d + timedelta(days=6)
    iso = start_d.isocalendar()
    key = f"{iso.year}-W{iso.week:02d}"
    return start_d.isoformat(), end_d.isoformat(), key, _fmt_date_range(start_d, end_d, lang)


def previous_week_window(now: datetime, *, lang: str = "es") -> tuple[str, str, str, str]:
    this_monday = now.date() - timedelta(days=now.weekday())
    start_d = this_monday - timedelta(days=7)
    end_d = this_monday - timedelta(days=1)
    iso = start_d.isocalendar()
    key = f"{iso.year}-W{iso.week:02d}"
    return start_d.isoformat(), end_d.isoformat(), key, _fmt_date_range(start_d, end_d, lang)


def scheduled_weekly_window(now: datetime, weekly_day: int, *, lang: str = "es") -> tuple[str, str, str, str]:
    """Periodo que resume la publicación semanal automática según el día programado."""
    wd = int(weekly_day) % 7
    if wd == 0:
        return previous_week_window(now, lang=lang)
    if wd == 6:
        return current_week_window(now, lang=lang)
    end_d = now.date() - timedelta(days=1)
    start_d = end_d - timedelta(days=6)
    iso = now.date().isocalendar()
    key = f"{iso.year}-W{iso.week:02d}"
    return start_d.isoformat(), end_d.isoformat(), key, _fmt_date_range(start_d, end_d, lang)


def current_month_window(now: datetime, *, lang: str = "es") -> tuple[str, str, str, str]:
    code = lang if lang in MONTHS_FULL else "es"
    last_day = calendar.monthrange(now.year, now.month)[1]
    start_d = now.date().replace(day=1)
    end_d = now.date().replace(day=last_day)
    key = f"{now.year}-{now.month:02d}"
    label = f"{MONTHS_FULL[code][now.month - 1]} {now.year}"
    return start_d.isoformat(), end_d.isoformat(), key, label


def previous_month_window(now: datetime, *, lang: str = "es") -> tuple[str, str, str, str]:
    code = lang if lang in MONTHS_FULL else "es"
    first_this = now.date().replace(day=1)
    end_d = first_this - timedelta(days=1)
    start_d = end_d.replace(day=1)
    key = f"{start_d.year}-{start_d.month:02d}"
    label = f"{MONTHS_FULL[code][start_d.month - 1]} {start_d.year}"
    return start_d.isoformat(), end_d.isoformat(), key, label


def next_weekly_ts(now: datetime, weekly_day: int, post_hour: int) -> int:
    wd = int(weekly_day) % 7
    hr = max(0, min(23, int(post_hour)))
    days_ahead = (wd - now.weekday()) % 7
    candidate = now.replace(hour=hr, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
    if candidate <= now:
        candidate += timedelta(days=7)
    return int(candidate.timestamp())


def next_monthly_ts(now: datetime, post_hour: int) -> int:
    hr = max(0, min(23, int(post_hour)))
    candidate = now.replace(day=1, hour=hr, minute=0, second=0, microsecond=0)
    if candidate <= now:
        if now.month == 12:
            candidate = candidate.replace(year=now.year + 1, month=1, day=1)
        else:
            candidate = candidate.replace(month=now.month + 1, day=1)
    return int(candidate.timestamp())


def next_week_reset_ts(now: datetime) -> int:
    """Timestamp exacto del próximo reinicio semanal (lunes 00:00 hora local)."""
    days_until_monday = 7 - now.weekday()
    target_date = now.date() + timedelta(days=days_until_monday)
    dt = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=now.tzinfo)
    return int(dt.timestamp())


def next_month_reset_ts(now: datetime) -> int:
    """Timestamp exacto del próximo reinicio mensual (día 1 del mes siguiente a las 00:00)."""
    if now.month == 12:
        dt = datetime(now.year + 1, 1, 1, 0, 0, 0, tzinfo=now.tzinfo)
    else:
        dt = datetime(now.year, now.month + 1, 1, 0, 0, 0, tzinfo=now.tzinfo)
    return int(dt.timestamp())


def due_publications(cfg: dict, now: datetime, *, lang: str = "es") -> list[tuple[str, str, str, str, str]]:
    """Devuelve lista de `(kind, start_day, end_day, period_key, range_label)` pendientes ahora."""
    if not cfg or not cfg.get("enabled") or not cfg.get("channel_id"):
        return []
    if cfg.get("live_mode"):
        return []
    due = []
    post_hour = max(0, min(23, int(cfg.get("post_hour", 10))))
    weekly_day = int(cfg.get("weekly_day", 0)) % 7
    if cfg.get("weekly_enabled") and now.weekday() == weekly_day and now.hour >= post_hour:
        s_day, e_day, key, label = scheduled_weekly_window(now, weekly_day, lang=lang)
        if str(cfg.get("last_weekly_key") or "") != key:
            due.append(("weekly", s_day, e_day, key, label))
    if cfg.get("monthly_enabled") and now.day == 1 and now.hour >= post_hour:
        s_day, e_day, key, label = previous_month_window(now, lang=lang)
        if str(cfg.get("last_monthly_key") or "") != key:
            due.append(("monthly", s_day, e_day, key, label))
    return due


def parse_hex_color(raw: str | int | None, *, default: int = RANKING_DEFAULT_COLOR) -> int:
    if raw is None:
        return default
    if isinstance(raw, int):
        if 0 <= raw <= 0xFFFFFF:
            return raw
        raise ValueError("Color hex fuera de rango (0x000000 - 0xFFFFFF).")
    txt = str(raw).strip()
    if not txt:
        return default
    if txt.startswith("#"):
        txt = txt[1:]
    elif txt.lower().startswith("0x"):
        txt = txt[2:]
    if len(txt) == 3 and all(c in "0123456789abcdefABCDEF" for c in txt):
        txt = "".join(c * 2 for c in txt)
    if len(txt) != 6 or not all(c in "0123456789abcdefABCDEF" for c in txt):
        raise ValueError("Color inválido. Usa formato hex como `#F0F0F0` o `#000000`.")
    return int(txt, 16)


def parse_media_url(raw: str | None, *, allow_server: bool = False) -> str:
    txt = str(raw or "").strip()
    if not txt or txt.lower() in ("none", "ninguno", "ninguna", "off", "quitar", "borrar", "-"):
        return ""
    if allow_server and txt.lower() in ("server", "servidor", "guild", "icono"):
        return "server"
    parsed = urlparse(txt)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        hint = " (`server`, una URL `https://...` o vacío para quitar)" if allow_server else " (una URL `https://...` o vacío)"
        raise ValueError(f"URL inválida{hint}.")
    return txt[:500]


def parse_medals(raw: str | None, *, defaults: tuple[str, str, str] | None = None) -> tuple[str, str, str]:
    base = defaults or DEFAULT_MEDALS
    txt = str(raw or "").strip()
    if not txt:
        return base
    parts = [p.strip()[:64] for p in txt.split(",") if p.strip()]
    if not parts:
        return base
    return tuple(parts[i] if i < len(parts) else base[i] for i in range(3))


def _render_template(template: str, ctx: dict[str, str]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: str(ctx.get(m.group(1), m.group(0))), template)


def _add_chunked_fields(embed: discord.Embed, name: str, lines: list[str], *, empty_text: str):
    if not lines:
        embed.add_field(name=name[:256], value=empty_text[:1024], inline=False)
        return
    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for line in lines:
        add = len(line) + (1 if buf else 0)
        if buf and size + add > 1000:
            chunks.append("\n".join(buf))
            buf = [line]
            size = len(line)
        else:
            buf.append(line)
            size += add
    if buf:
        chunks.append("\n".join(buf))
    for idx, chunk in enumerate(chunks):
        field_name = name[:256] if idx == 0 else "\u200b"
        embed.add_field(name=field_name, value=chunk[:1024], inline=False)


_MD_ESCAPE_RE = re.compile(r"([\\*_~`|\[\]])")


def _clean_user_label(raw: str | None) -> str:
    txt = " ".join(str(raw or "").split()).strip()
    if not txt or (len(txt) >= 17 and txt.isdigit()):
        return ""
    return _MD_ESCAPE_RE.sub(r"\\\1", txt[:42])


def _member_display_name(obj) -> str:
    if obj is None:
        return ""
    for attr in ("display_name", "global_name", "name"):
        val = getattr(obj, attr, None)
        if isinstance(val, str) and val.strip():
            return " ".join(val.split())[:64]
    return ""


def resolve_user_labels(store, guild, user_ids) -> dict[int, str]:
    """Resuelve nombres visibles desde caché del servidor y SQLite para evitar `<@123456>` crudos."""
    labels: dict[int, str] = {}
    seen = {int(u) for u in (user_ids or ()) if u}
    get_member = getattr(guild, "get_member", None) if guild is not None else None
    for uid in seen:
        name = ""
        if callable(get_member):
            try:
                name = _member_display_name(get_member(uid))
            except Exception:
                name = ""
        if not name and store is not None:
            try:
                u = store.user(uid)
                raw = u.get("display_name") if isinstance(u, dict) else None
                if isinstance(raw, str) and raw.strip():
                    name = " ".join(raw.split())[:64]
            except Exception:
                name = ""
        cleaned = _clean_user_label(name)
        if cleaned:
            labels[uid] = cleaned
    return labels


async def prefetch_ranking_member_names(client, guild, store, user_ids) -> dict[int, str]:
    """Resuelve vía API de Discord cualquier usuario del Top que no esté en caché local y lo guarda en BD."""
    uids = sorted({int(u) for u in (user_ids or ()) if u})
    labels = resolve_user_labels(store, guild, uids)
    missing = [u for u in uids if u not in labels]
    if not missing:
        return labels
    fetch_member = getattr(guild, "fetch_member", None) if guild is not None else None
    fetch_user = getattr(client, "fetch_user", None) if client is not None else None
    for uid in missing:
        resolved = ""
        if callable(fetch_member):
            try:
                m = await fetch_member(uid)
                resolved = _member_display_name(m)
            except Exception:
                resolved = ""
        if not resolved and callable(fetch_user):
            try:
                u = await fetch_user(uid)
                resolved = _member_display_name(u)
            except Exception:
                resolved = ""
        if resolved:
            if store is not None and callable(getattr(store, "touch_user", None)):
                try:
                    store.touch_user(uid, resolved)
                except Exception:
                    pass
            cleaned = _clean_user_label(resolved)
            if cleaned:
                labels[uid] = cleaned
    return labels


def _format_ranking_user(uid: int, user_labels: dict[int, str] | None = None) -> str:
    """Devuelve `<@ID> (*Nombre*)` para mantener mención nativa y mostrar el nombre si Discord no resuelve el ID."""
    mention = f"<@{int(uid)}>"
    if user_labels:
        lbl = user_labels.get(int(uid))
        if lbl:
            return f"{mention} (*{lbl}*)"
    return mention


def build_ranking_embed(
    cfg: dict | None,
    data: dict,
    *,
    guild_name: str,
    guild_icon_url: str | None = None,
    kind: str = "weekly",
    range_label: str = "",
    lang: str = "es",
    preview: bool = False,
    sample_uid: int | None = None,
    icons=None,
    reset_ts: int | None = None,
    user_labels: dict[int, str] | None = None,
) -> discord.Embed:
    """Construye el embed minimalista de ranking (blanco puro, trofeos custom, sin barras)."""
    code = lang if lang in DEFAULTS_BY_LANG else "es"
    defaults = DEFAULTS_BY_LANG[code]
    c = cfg or {}
    default_medals, msg_emoji, voice_emoji, trophy_url = _ranking_icons(icons)

    top_msgs = list(data.get("top_messages") or [])
    top_voice = list(data.get("top_voice") or [])
    total_msgs = int(data.get("total_messages") or 0)
    total_voice = int(data.get("total_voice") or 0)
    active_msg_users = int(data.get("active_message_users") or len(top_msgs))
    active_voice_users = int(data.get("active_voice_users") or len(top_voice))
    used_sample = False

    if preview and not top_msgs and not top_voice:
        uid = int(sample_uid or 0)
        if uid:
            top_msgs = [(uid, 428), (uid, 295), (uid, 174)]
            top_voice = [(uid, 5 * 3600 + 20 * 60), (uid, 3 * 3600 + 5 * 60), (uid, 55 * 60)]
        else:
            top_msgs = [(1001, 428), (1002, 295), (1003, 174)]
            top_voice = [(1002, 5 * 3600 + 20 * 60), (1001, 3 * 3600 + 5 * 60), (1003, 55 * 60)]
        total_msgs = sum(v for _, v in top_msgs)
        total_voice = sum(v for _, v in top_voice)
        active_msg_users = len(top_msgs)
        active_voice_users = len(top_voice)
        used_sample = True

    reset_tag = f"<t:{int(reset_ts)}:R>" if reset_ts else ""
    period_word = defaults["period_weekly"] if kind == "weekly" else defaults["period_monthly"]
    ctx = {
        "servidor": guild_name or "Servidor",
        "periodo": period_word,
        "rango": range_label or period_word,
        "total_mensajes": f"{total_msgs:,}",
        "total_voz": format_duration(total_voice),
        "usuarios_mensajes": f"{active_msg_users:,}",
        "usuarios_voz": f"{active_voice_users:,}",
        "top": str(int(c.get("top_n") or 10)),
        "icono_mensajes": msg_emoji,
        "icono_voz": voice_emoji,
        "proximo_reinicio": reset_tag,
    }

    raw_title = (
        (c.get("title_weekly") or defaults["title_weekly"])
        if kind == "weekly"
        else (c.get("title_monthly") or defaults["title_monthly"])
    )
    raw_desc = c.get("description") or defaults["description"]
    raw_msg_title = c.get("messages_title") or defaults["messages_title"]
    raw_voice_title = c.get("voice_title") or defaults["voice_title"]
    raw_footer = c.get("footer_text") or defaults["footer_text"]
    color = int(c.get("embed_color") if c.get("embed_color") is not None else RANKING_DEFAULT_COLOR)
    medals = parse_medals(c.get("medals"), defaults=default_medals)
    show_timestamp = bool(c.get("show_timestamp", 1))

    title = _render_template(raw_title, ctx)[:256]
    description = _render_template(raw_desc, ctx)
    if reset_tag and "{proximo_reinicio}" not in raw_desc:
        description = f"{description}\n{defaults['next_reset'].format(ts=reset_tag)}"
    if used_sample:
        description = f"{description}\n\n{defaults['preview_sample_note']}"

    embed = discord.Embed(
        description=description[:4096],
        color=color,
        timestamp=datetime.now(tz_for()) if show_timestamp else None,
    )
    embed.set_author(name=title, icon_url=trophy_url)

    # Thumbnail
    thumb = str(c.get("thumbnail_url") if "thumbnail_url" in c else "server").strip()
    if thumb == "server":
        if guild_icon_url:
            embed.set_thumbnail(url=guild_icon_url)
    elif thumb.startswith(("http://", "https://")):
        embed.set_thumbnail(url=thumb)

    # Banner image
    img = str(c.get("image_url") or "").strip()
    if img.startswith(("http://", "https://")):
        embed.set_image(url=img)

    # Top Messages lines (minimalista, sin barras y sin IDs crudos)
    msg_lines = []
    for idx, (uid, count) in enumerate(top_msgs):
        badge = medals[idx] if idx < 3 else f"`{idx + 1}.`"
        who = _format_ranking_user(uid, user_labels)
        msg_lines.append(f"{badge} {who} · **{count:,}** {defaults['msgs_unit']}")

    # Top Voice lines (minimalista, sin barras y sin IDs crudos)
    voice_lines = []
    for idx, (uid, secs) in enumerate(top_voice):
        badge = medals[idx] if idx < 3 else f"`{idx + 1}.`"
        who = _format_ranking_user(uid, user_labels)
        voice_lines.append(f"{badge} {who} · **{format_duration(secs)}**")

    _add_chunked_fields(
        embed,
        _render_template(raw_msg_title, ctx),
        msg_lines,
        empty_text=defaults["empty_messages"],
    )
    _add_chunked_fields(
        embed,
        _render_template(raw_voice_title, ctx),
        voice_lines,
        empty_text=defaults["empty_voice"],
    )

    footer = _render_template(raw_footer, ctx).strip()
    if footer:
        embed.set_footer(text=footer[:2048], icon_url=guild_icon_url or None)
    return embed


# ---------------------------------------------------------------------------
# Seguimiento de mensajes y sesiones de voz
# ---------------------------------------------------------------------------


def _is_channel_ignored(channel, cfg: dict | None) -> bool:
    if not cfg or not channel:
        return False
    ignored = set(cfg.get("ignored_channels") or ())
    if not ignored:
        return False
    cid = getattr(channel, "id", None)
    pid = getattr(channel, "parent_id", None)
    return (cid in ignored) or (pid in ignored)


def is_trackable_voice_channel(guild, channel, cfg: dict | None) -> bool:
    if channel is None:
        return False
    if _is_channel_ignored(channel, cfg):
        return False
    count_afk = bool(cfg.get("count_afk", 0)) if cfg else False
    afk = getattr(guild, "afk_channel", None)
    if not count_afk and afk is not None and getattr(afk, "id", None) == getattr(channel, "id", None):
        return False
    return True


def record_message(store, message, *, tz_name: str = "Europe/Madrid", guild_ok: bool = True) -> bool:
    """Registra 1 mensaje de actividad en `ranking_daily` si procede."""
    guild = getattr(message, "guild", None)
    author = getattr(message, "author", None)
    if guild is None or author is None:
        return False
    if getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return False
    gid = getattr(guild, "id", None)
    uid = getattr(author, "id", None)
    if not gid or not uid:
        return False
    cfg = store.ranking_config(gid)
    if not guild_ok and not (cfg and cfg.get("enabled")):
        return False
    if _is_channel_ignored(getattr(message, "channel", None), cfg):
        return False
    disp = _member_display_name(author)
    if disp and callable(getattr(store, "touch_user", None)):
        try:
            store.touch_user(uid, disp)
        except Exception:
            pass
    store.ranking_add_message(gid, uid, day_str(tz_name=tz_name), 1)
    return True


def flush_voice_session(
    store,
    guild_id: int,
    user_id: int,
    end_ts: int,
    *,
    tz_name: str = "Europe/Madrid",
    keep_open: bool = False,
    channel_id: int | None = None,
    max_seconds: int | None = 86400,
) -> int:
    """Vuelca una sesión de voz abierta en `ranking_daily` y la cierra o avanza el checkpoint."""
    sess = store.ranking_voice_get(guild_id, user_id)
    if not sess:
        return 0
    total = 0
    for day, secs in split_seconds_by_day(
        int(sess["joined_at"]), int(end_ts), tz_name=tz_name, max_seconds=max_seconds
    ):
        store.ranking_add_voice_seconds(guild_id, user_id, day, secs)
        total += secs
    if keep_open:
        store.ranking_voice_update_joined(guild_id, user_id, int(end_ts), channel_id=channel_id)
    else:
        store.ranking_voice_delete(guild_id, user_id)
    return total


def is_voice_mic_active(voice_state) -> bool:
    """Devuelve True solo si el usuario tiene el micrófono activo (no silenciado ni ensordecido)."""
    if voice_state is None:
        return True
    if getattr(voice_state, "self_mute", False):
        return False
    if getattr(voice_state, "mute", False):
        return False
    if getattr(voice_state, "self_deaf", False):
        return False
    if getattr(voice_state, "deaf", False):
        return False
    if getattr(voice_state, "suppress", False):
        return False
    return True


def handle_voice_state(
    store,
    member,
    before,
    after,
    *,
    tz_name: str = "Europe/Madrid",
    guild_ok: bool = True,
    now_ts: int | None = None,
) -> None:
    """Actualiza sesiones de voz activas ante un `on_voice_state_update`."""
    if member is None or getattr(member, "bot", False):
        return
    guild = getattr(member, "guild", None)
    gid = getattr(guild, "id", None)
    uid = getattr(member, "id", None)
    if not gid or not uid:
        return
    ts = int(time.time()) if now_ts is None else int(now_ts)
    cfg = store.ranking_config(gid)
    if not guild_ok and not (cfg and cfg.get("enabled")):
        return
    disp = _member_display_name(member)
    if disp and callable(getattr(store, "touch_user", None)):
        try:
            store.touch_user(uid, disp)
        except Exception:
            pass
    before_ch = getattr(before, "channel", None)
    after_ch = getattr(after, "channel", None)
    before_id = getattr(before_ch, "id", None)
    after_id = getattr(after_ch, "id", None)

    after_ok = is_trackable_voice_channel(guild, after_ch, cfg) and is_voice_mic_active(after)
    existing = store.ranking_voice_get(gid, uid)

    if before_id == after_id:
        # Mismo canal (mute/deaf/stream): solo cuenta si el micro está activo; si se silencia, cierra sesión
        if after_ok and existing is None:
            store.ranking_voice_start(gid, uid, after_id, ts)
        elif not after_ok and existing is not None:
            flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=False)
        return

    # Cambió de canal o salió
    if existing is not None:
        flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=False)

    if after_ok and after_id is not None:
        store.ranking_voice_start(gid, uid, after_id, ts)
        store.touch_user(uid, getattr(member, "name", None))


def _guild_active_voice_members(guild, cfg: dict | None) -> dict[int, int]:
    """Devuelve `{user_id: channel_id}` para miembros humanos actualmente en canales de voz válidos."""
    active: dict[int, int] = {}
    channels = list(getattr(guild, "voice_channels", []) or []) + list(
        getattr(guild, "stage_channels", []) or []
    )
    for ch in channels:
        if not is_trackable_voice_channel(guild, ch, cfg):
            continue
        for member in getattr(ch, "members", []) or []:
            if getattr(member, "bot", False):
                continue
            if not is_voice_mic_active(getattr(member, "voice", None)):
                continue
            uid = getattr(member, "id", None)
            if uid:
                active[int(uid)] = int(ch.id)
    return active


def reconcile_guild_voice(
    store,
    guild,
    *,
    tz_name: str = "Europe/Madrid",
    guild_ok: bool = True,
    now_ts: int | None = None,
) -> tuple[int, int]:
    """Sincroniza sesiones de voz al arrancar el bot; devuelve `(activas, cerradas)`."""
    gid = getattr(guild, "id", None)
    if not gid:
        return 0, 0
    cfg = store.ranking_config(gid)
    if not guild_ok and not (cfg and cfg.get("enabled")):
        return 0, 0
    ts = int(time.time()) if now_ts is None else int(now_ts)
    live = _guild_active_voice_members(guild, cfg)
    existing = {int(s["user_id"]): s for s in store.ranking_voice_sessions(gid)}
    closed = 0
    for uid in list(existing.keys()):
        if uid not in live:
            # Si el usuario salió mientras el bot estaba caído, cerramos con tope prudente (10 min).
            flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=False, max_seconds=600)
            closed += 1
    for uid, cid in live.items():
        if uid not in existing:
            store.ranking_voice_start(gid, uid, cid, ts)
        elif int(existing[uid]["channel_id"]) != cid:
            flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=True, channel_id=cid)
    return len(live), closed


def checkpoint_all_voice(
    store,
    guilds,
    *,
    tz_name: str = "Europe/Madrid",
    now_ts: int | None = None,
    close_all: bool = False,
) -> int:
    """Guarda el progreso acumulado de todas las sesiones activas de voz."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    guild_map = {int(g.id): g for g in (guilds or []) if getattr(g, "id", None)}
    flushed_users = 0
    for sess in store.ranking_voice_sessions():
        gid = int(sess["guild_id"])
        uid = int(sess["user_id"])
        guild = guild_map.get(gid)
        if close_all or guild is None:
            flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=False)
            flushed_users += 1
            continue
        cfg = store.ranking_config(gid)
        live = _guild_active_voice_members(guild, cfg)
        if uid in live:
            flush_voice_session(
                store, gid, uid, ts, tz_name=tz_name, keep_open=True, channel_id=live[uid]
            )
        else:
            flush_voice_session(store, gid, uid, ts, tz_name=tz_name, keep_open=False, max_seconds=600)
        flushed_users += 1
    return flushed_users


def live_voice_map(
    store,
    guild_id: int,
    start_day: str,
    end_day: str,
    *,
    tz_name: str = "Europe/Madrid",
    now_ts: int | None = None,
) -> dict[int, int]:
    """Calcula los segundos en vivo (sin volcar aún) dentro de `[start_day, end_day]`."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    out: dict[int, int] = {}
    for sess in store.ranking_voice_sessions(guild_id):
        uid = int(sess["user_id"])
        acc = 0
        for day, secs in split_seconds_by_day(int(sess["joined_at"]), ts, tz_name=tz_name):
            if start_day <= day <= end_day:
                acc += secs
        if acc > 0:
            out[uid] = out.get(uid, 0) + acc
    return out


# ---------------------------------------------------------------------------
# Helper de consulta y publicación
# ---------------------------------------------------------------------------


def build_guild_ranking_embed(
    store,
    guild,
    *,
    kind: str = "weekly",
    use_current: bool = True,
    tz_name: str = "Europe/Madrid",
    lang: str | None = None,
    preview: bool = False,
    sample_uid: int | None = None,
    now_dt: datetime | None = None,
    icons=None,
    reset_ts: int | None = None,
    user_labels: dict[int, str] | None = None,
) -> tuple[discord.Embed, str, str, dict]:
    """Consulta el periodo indicado y devuelve `(embed, period_key, range_label, data)`."""
    gid = int(guild.id)
    cfg = store.ranking_config(gid) or {}
    lang_code = lang or store.guild_language(gid)
    now = now_dt or now_local(tz_name)
    if kind == "monthly":
        s_day, e_day, key, label = (
            current_month_window(now, lang=lang_code)
            if use_current
            else previous_month_window(now, lang=lang_code)
        )
    else:
        s_day, e_day, key, label = (
            current_week_window(now, lang=lang_code)
            if use_current
            else previous_week_window(now, lang=lang_code)
        )
    live = live_voice_map(store, gid, s_day, e_day, tz_name=tz_name, now_ts=int(now.timestamp()))
    top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
    data = store.ranking_query(gid, s_day, e_day, limit=top_n, live_voice=live)
    all_uids = [u for u, _ in data.get("top_messages") or ()] + [u for u, _ in data.get("top_voice") or ()]
    if sample_uid:
        all_uids.append(int(sample_uid))
    merged_labels = resolve_user_labels(store, guild, all_uids)
    if user_labels:
        merged_labels.update(user_labels)
    icon_obj = getattr(guild, "icon", None)
    icon_url = getattr(icon_obj, "url", None) if icon_obj else None
    embed = build_ranking_embed(
        cfg,
        data,
        guild_name=getattr(guild, "name", "Servidor"),
        guild_icon_url=icon_url,
        kind="monthly" if kind == "monthly" else "weekly",
        range_label=label,
        lang=lang_code,
        preview=preview,
        sample_uid=sample_uid,
        icons=icons,
        reset_ts=reset_ts,
        user_labels=merged_labels,
    )
    i18n_runtime.localize_embed(lang_code, embed)
    return embed, key, label, data


def build_live_ranking_embeds(
    store,
    guild,
    cfg: dict,
    *,
    tz_name: str = "Europe/Madrid",
    icons=None,
    now_dt: datetime | None = None,
    user_labels: dict[int, str] | None = None,
) -> list[discord.Embed]:
    """Construye los 2 embeds (semanal y mensual) auto-actualizables con cuenta atrás de reinicio."""
    now = now_dt or now_local(tz_name)
    embeds: list[discord.Embed] = []
    if cfg.get("weekly_enabled", 1):
        w_embed, _, _, _ = build_guild_ranking_embed(
            store,
            guild,
            kind="weekly",
            use_current=True,
            tz_name=tz_name,
            preview=False,
            now_dt=now,
            icons=icons,
            reset_ts=next_week_reset_ts(now),
            user_labels=user_labels,
        )
        embeds.append(w_embed)
    if cfg.get("monthly_enabled", 1):
        m_embed, _, _, _ = build_guild_ranking_embed(
            store,
            guild,
            kind="monthly",
            use_current=True,
            tz_name=tz_name,
            preview=False,
            now_dt=now,
            icons=icons,
            reset_ts=next_month_reset_ts(now),
            user_labels=user_labels,
        )
        embeds.append(m_embed)
    return embeds


RESET_NOTICE_AUTO_DELETE_S = 12 * 3600   # 12 h en cierres automáticos (semanal/mensual)
RESET_NOTICE_MANUAL_DELETE_S = 5 * 60    # 5 min en reinicios manuales (/ranking reiniciar)


_RESET_NOTICE_BY_LANG: dict[str, dict[str, str]] = {
    "es": {
        "monthly_header": "Cierre Mensual",
        "monthly_reset": "Ranking reiniciado · Comienza nuevo mes",
        "all_header": "Reinicio de Leaderboard",
        "all_reset": "Ranking reiniciado · Contador a cero",
        "weekly_header": "Cierre Semanal",
        "weekly_reset": "Ranking reiniciado · Comienza nueva semana",
        "msg_winner": "Ganador Mensajes",
        "voice_winner": "Ganador Voz",
        "msg_one": "mensaje",
        "msg_many": "mensajes",
        "no_activity": "Sin actividad registrada en el periodo cerrado.",
        "auto_delete": "-# Este aviso se elimina automáticamente <t:{ts}:R>",
    },
    "en": {
        "monthly_header": "Monthly Wrap-up",
        "monthly_reset": "Ranking reset · New month begins",
        "all_header": "Leaderboard Reset",
        "all_reset": "Ranking reset · Counters cleared",
        "weekly_header": "Weekly Wrap-up",
        "weekly_reset": "Ranking reset · New week begins",
        "msg_winner": "Messages Winner",
        "voice_winner": "Voice Winner",
        "msg_one": "message",
        "msg_many": "messages",
        "no_activity": "No activity recorded in the closed period.",
        "auto_delete": "-# This notice deletes automatically <t:{ts}:R>",
    },
    "fr": {
        "monthly_header": "Clôture Mensuelle",
        "monthly_reset": "Classement réinitialisé · Nouveau mois",
        "all_header": "Réinitialisation du classement",
        "all_reset": "Classement réinitialisé · Compteurs à zéro",
        "weekly_header": "Clôture Hebdomadaire",
        "weekly_reset": "Classement réinitialisé · Nouvelle semaine",
        "msg_winner": "Gagnant Messages",
        "voice_winner": "Gagnant Vocal",
        "msg_one": "message",
        "msg_many": "messages",
        "no_activity": "Aucune activité enregistrée sur la période clôturée.",
        "auto_delete": "-# Cet avis sera supprimé automatiquement <t:{ts}:R>",
    },
    "zh": {
        "monthly_header": "月度结算",
        "monthly_reset": "排行榜已重置 · 新的一月开始",
        "all_header": "排行榜重置",
        "all_reset": "排行榜已重置 · 计数已清零",
        "weekly_header": "每周结算",
        "weekly_reset": "排行榜已重置 · 新的一周开始",
        "msg_winner": "消息榜第一",
        "voice_winner": "语音榜第一",
        "msg_one": "条消息",
        "msg_many": "条消息",
        "no_activity": "本期无记录的活动。",
        "auto_delete": "-# 此通知将在 <t:{ts}:R> 自动删除",
    },
    "ja": {
        "monthly_header": "月間締め切り",
        "monthly_reset": "ランキングをリセット · 新しい月が始まります",
        "all_header": "リーダーボードリセット",
        "all_reset": "ランキングをリセット · カウントをゼロにしました",
        "weekly_header": "週間締め切り",
        "weekly_reset": "ランキングをリセット · 新しい週が始まります",
        "msg_winner": "メッセージ1位",
        "voice_winner": "ボイス1位",
        "msg_one": "件のメッセージ",
        "msg_many": "件のメッセージ",
        "no_activity": "終了した期間の活動記録はありません。",
        "auto_delete": "-# この通知は <t:{ts}:R> に自動削除されます",
    },
    "pt": {
        "monthly_header": "Encerramento Mensal",
        "monthly_reset": "Ranking reiniciado · Começa um novo mês",
        "all_header": "Reinício do Ranking",
        "all_reset": "Ranking reiniciado · Contadores zerados",
        "weekly_header": "Encerramento Semanal",
        "weekly_reset": "Ranking reiniciado · Começa uma nova semana",
        "msg_winner": "Vencedor Mensagens",
        "voice_winner": "Vencedor Voz",
        "msg_one": "mensagem",
        "msg_many": "mensagens",
        "no_activity": "Sem atividade registrada no período encerrado.",
        "auto_delete": "-# Este aviso será removido automaticamente <t:{ts}:R>",
    },
    "de": {
        "monthly_header": "Monatsabschluss",
        "monthly_reset": "Ranking zurückgesetzt · Neuer Monat beginnt",
        "all_header": "Leaderboard-Reset",
        "all_reset": "Ranking zurückgesetzt · Zähler auf null",
        "weekly_header": "Wochenabschluss",
        "weekly_reset": "Ranking zurückgesetzt · Neue Woche beginnt",
        "msg_winner": "Nachrichten-Sieger",
        "voice_winner": "Voice-Sieger",
        "msg_one": "Nachricht",
        "msg_many": "Nachrichten",
        "no_activity": "Keine Aktivität im abgeschlossenen Zeitraum erfasst.",
        "auto_delete": "-# Dieser Hinweis wird automatisch <t:{ts}:R> gelöscht",
    },
}


def build_reset_announcement_embed(
    cfg: dict | None,
    data: dict,
    *,
    kind: str = "weekly",
    range_label: str = "",
    guild_name: str = "",
    lang: str = "es",
    icons=None,
    user_labels: dict[int, str] | None = None,
    delete_at: int | None = None,
) -> discord.Embed:
    """Aviso minimalista de ganadores al cerrar/reiniciar el ranking (sin emojis Unicode; solo trofeo blanco)."""
    code = i18n_runtime.normalize_lang(lang)
    tx = _RESET_NOTICE_BY_LANG.get(code, _RESET_NOTICE_BY_LANG["es"])
    ic = icons or {}
    medals, _, _, _ = _ranking_icons(ic)
    white_trophy = medals[2]
    wt_obj = ic.get("rank_top3")
    wt_id_m = re.search(r":(\d+)>$", white_trophy)
    white_trophy_url = (
        str(getattr(wt_obj, "url", "") or "")
        or (f"https://cdn.discordapp.com/emojis/{wt_id_m.group(1)}.png" if wt_id_m else None)
    )
    pfx = f"{white_trophy} " if white_trophy else ""

    if kind == "monthly":
        header = f"{tx['monthly_header']} · {range_label}" if range_label else tx["monthly_header"]
        reset_line = tx["monthly_reset"]
    elif kind == "all":
        header = f"{tx['all_header']} · {guild_name}" if guild_name else tx["all_header"]
        reset_line = tx["all_reset"]
    else:
        header = f"{tx['weekly_header']} · {range_label}" if range_label else tx["weekly_header"]
        reset_line = tx["weekly_reset"]

    top_msgs = list(data.get("top_messages") or [])
    top_voice = list(data.get("top_voice") or [])
    lines: list[str] = []
    if top_msgs:
        w_uid, w_count = top_msgs[0]
        who = _format_ranking_user(int(w_uid), user_labels)
        unit = tx["msg_one"] if int(w_count) == 1 else tx["msg_many"]
        lines.append(f"{pfx}**{tx['msg_winner']}** · {who} — **{int(w_count):,}** {unit}")
    if top_voice:
        v_uid, v_secs = top_voice[0]
        who_v = _format_ranking_user(int(v_uid), user_labels)
        lines.append(f"{pfx}**{tx['voice_winner']}** · {who_v} — **{format_duration(int(v_secs))}**")
    if not lines:
        lines.append(tx["no_activity"])

    lines.append("")
    lines.append(f"**{reset_line}**")
    if delete_at:
        lines.append(tx["auto_delete"].format(ts=int(delete_at)))

    color = int((cfg or {}).get("embed_color") if (cfg or {}).get("embed_color") is not None else RANKING_DEFAULT_COLOR)
    embed = discord.Embed(description="\n".join(lines)[:4096], color=color)
    embed.set_author(name=header[:256], icon_url=white_trophy_url)
    return embed


async def _delete_channel_message_quietly(channel, msg_id: int) -> None:
    mid = int(msg_id or 0)
    if not mid or channel is None:
        return
    try:
        if hasattr(channel, "get_partial_message"):
            await channel.get_partial_message(mid).delete()
        else:
            msg = await channel.fetch_message(mid)
            await msg.delete()
    except discord.HTTPException:
        pass


async def send_reset_announcement(
    client,
    guild,
    cfg: dict | None,
    *,
    kind: str,
    range_label: str,
    data: dict,
    delete_after_seconds: int = RESET_NOTICE_AUTO_DELETE_S,
    now_dt: datetime | None = None,
) -> int | None:
    """Envía el aviso minimalista de ganadores al canal del ranking y programa su borrado automático."""
    if not cfg or not cfg.get("channel_id") or guild is None:
        return None
    store = client.service.store
    gid = int(guild.id)
    cid = int(cfg["channel_id"])
    channel = guild.get_channel(cid) or client.get_channel(cid)
    if channel is None:
        try:
            channel = await client.fetch_channel(cid)
        except Exception:
            return None

    # Borra aviso anterior si aún quedaba alguno en el canal para no duplicar nunca
    prev_nid = int(cfg.get("notice_message_id") or 0)
    if prev_nid:
        await _delete_channel_message_quietly(channel, prev_nid)

    uids = [int(u) for u, _ in (data.get("top_messages") or ())[:1]] + [
        int(u) for u, _ in (data.get("top_voice") or ())[:1]
    ]
    labels = await prefetch_ranking_member_names(client, guild, store, uids)
    now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
    del_after = max(30, int(delete_after_seconds))
    delete_at = now_ts + del_after
    lang = _store_guild_lang(store, gid)
    embed = build_reset_announcement_embed(
        cfg,
        data,
        kind=kind,
        range_label=range_label,
        guild_name=getattr(guild, "name", ""),
        lang=lang,
        icons=getattr(client, "icons", None),
        user_labels=labels,
        delete_at=delete_at,
    )
    i18n_runtime.localize_embed(lang, embed)
    try:
        sent = await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        nid = int(sent.id)
        store.ranking_upsert(gid, notice_message_id=nid, notice_delete_at=delete_at)
        return nid
    except discord.HTTPException:
        log.warning("ranking_reset_notice_failed guild=%s channel=%s", gid, cid)
        return None


async def cleanup_expired_ranking_notices(client, *, now_ts: int | None = None) -> int:
    """Elimina del canal cualquier aviso de reinicio cuyo temporizador ya expiró."""
    store = client.service.store
    ts = int(time.time()) if now_ts is None else int(now_ts)
    rows = store.db.execute(
        "SELECT * FROM ranking_configs WHERE notice_message_id > 0 AND notice_delete_at > 0 AND notice_delete_at <= ?",
        (ts,),
    ).fetchall()
    cleaned = 0
    for row in rows:
        cfg = store._row_to_ranking_cfg(row)
        gid = int(cfg["guild_id"])
        cid = int(cfg.get("channel_id") or 0)
        nid = int(cfg.get("notice_message_id") or 0)
        guild = client.get_guild(gid) if hasattr(client, "get_guild") else None
        channel = (guild.get_channel(cid) if guild is not None else None) or (
            client.get_channel(cid) if hasattr(client, "get_channel") else None
        )
        if channel is None and cid and callable(getattr(client, "fetch_channel", None)):
            try:
                channel = await client.fetch_channel(cid)
            except Exception:
                channel = None
        await _delete_channel_message_quietly(channel, nid)
        store.ranking_upsert(gid, notice_message_id=0, notice_delete_at=0)
        cleaned += 1
    return cleaned


async def sync_live_ranking_guild(client, guild, cfg: dict, *, now_dt: datetime | None = None) -> int | None:
    """Crea o edita el mensaje único en vivo y anuncia ganadores cuando cambia la semana o el mes."""
    if not cfg or not cfg.get("enabled") or not cfg.get("live_mode") or not cfg.get("channel_id"):
        return None
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    gid = int(guild.id)
    cid = int(cfg["channel_id"])
    channel = guild.get_channel(cid) or client.get_channel(cid)
    if channel is None:
        try:
            channel = await client.fetch_channel(cid)
        except Exception:
            log.warning("ranking_live_channel_missing guild=%s channel=%s", gid, cid)
            return None
    now = now_dt or now_local(tz_name)
    lang = store.guild_language(gid)

    # Detecta cierre/reinicio automático de semana o mes en modo en vivo
    _, _, cur_w_key, _ = current_week_window(now, lang=lang)
    _, _, cur_m_key, _ = current_month_window(now, lang=lang)
    prev_w_key = str(cfg.get("last_weekly_key") or "")
    prev_m_key = str(cfg.get("last_monthly_key") or "")

    if cfg.get("weekly_enabled", 1):
        if not prev_w_key:
            cfg = store.ranking_upsert(gid, last_weekly_key=cur_w_key)
        elif prev_w_key != cur_w_key:
            ps, pe, _, plabel = previous_week_window(now, lang=lang)
            prev_data = store.ranking_query(gid, ps, pe, limit=3)
            if prev_data["top_messages"] or prev_data["top_voice"]:
                await send_reset_announcement(
                    client, guild, cfg, kind="weekly", range_label=plabel, data=prev_data, now_dt=now
                )
                cfg = store.ranking_config(gid) or cfg
            cfg = store.ranking_upsert(gid, last_weekly_key=cur_w_key)

    if cfg.get("monthly_enabled", 1):
        if not prev_m_key:
            cfg = store.ranking_upsert(gid, last_monthly_key=cur_m_key)
        elif prev_m_key != cur_m_key:
            ps, pe, _, plabel = previous_month_window(now, lang=lang)
            prev_data = store.ranking_query(gid, ps, pe, limit=3)
            if prev_data["top_messages"] or prev_data["top_voice"]:
                await send_reset_announcement(
                    client, guild, cfg, kind="monthly", range_label=plabel, data=prev_data, now_dt=now
                )
                cfg = store.ranking_config(gid) or cfg
            cfg = store.ranking_upsert(gid, last_monthly_key=cur_m_key)

    top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
    uids_to_resolve: set[int] = set()
    for win_fn in (current_week_window, current_month_window):
        s_day, e_day, _, _ = win_fn(now)
        live = live_voice_map(store, gid, s_day, e_day, tz_name=tz_name, now_ts=int(now.timestamp()))
        q = store.ranking_query(gid, s_day, e_day, limit=top_n, live_voice=live)
        uids_to_resolve.update(int(u) for u, _ in q.get("top_messages") or ())
        uids_to_resolve.update(int(u) for u, _ in q.get("top_voice") or ())
    prefetched = await prefetch_ranking_member_names(client, guild, store, uids_to_resolve)
    embeds = build_live_ranking_embeds(
        store,
        guild,
        cfg,
        tz_name=tz_name,
        icons=getattr(client, "icons", None),
        now_dt=now,
        user_labels=prefetched,
    )
    if not embeds:
        return None
    for emb in embeds:
        i18n_runtime.localize_embed(lang, emb)
    msg_id = int(cfg.get("live_message_id") or 0)
    if msg_id:
        try:
            if hasattr(channel, "get_partial_message"):
                target_msg = channel.get_partial_message(msg_id)
            else:
                target_msg = await channel.fetch_message(msg_id)
            await target_msg.edit(content=None, embeds=embeds, allowed_mentions=NO_MENTIONS)
            return msg_id
        except discord.NotFound:
            msg_id = 0
        except discord.HTTPException:
            log.warning("ranking_live_edit_failed guild=%s channel=%s msg=%s", gid, cid, msg_id)
            return None
    try:
        sent = await channel.send(embeds=embeds, allowed_mentions=NO_MENTIONS)
        store.ranking_upsert(gid, live_message_id=int(sent.id))
        log.info("ranking_live_created guild=%s channel=%s msg=%s", gid, cid, sent.id)
        return int(sent.id)
    except discord.HTTPException:
        log.warning("ranking_live_send_failed guild=%s channel=%s", gid, cid, exc_info=True)
        return None


async def update_live_rankings(client, *, now_dt: datetime | None = None) -> int:
    """Actualiza cada 2 minutos todos los paneles en vivo y borra avisos de reinicio expirados."""
    now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
    try:
        await cleanup_expired_ranking_notices(client, now_ts=now_ts)
    except Exception:
        log.debug("ranking_notice_cleanup_error", exc_info=True)
    store = client.service.store
    updated = 0
    for cfg in store.ranking_all_enabled():
        if not cfg.get("live_mode"):
            continue
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        if await sync_live_ranking_guild(client, guild, cfg, now_dt=now_dt):
            updated += 1
    return updated


ROLE_SOURCE_OPTIONS = (
    ("off", "Desactivar TODOS los roles", "Quita y desactiva tanto roles semanales como mensuales"),
    ("off:weekly", "Desactivar solo roles Semanales", "Desactiva únicamente la regla semanal (mantiene la mensual)"),
    ("off:monthly", "Desactivar solo roles Mensuales", "Desactiva únicamente la regla mensual (mantiene la semanal)"),
    ("top1:weekly_msgs", "Solo Top 1 · Semanal Mensajes", "Solo el #1 semanal en mensajes (Top 2 y 3 no)"),
    ("top3:weekly_msgs", "Top 3 · Semanal Mensajes", "Top 1, 2 y 3 semanal en mensajes (1 rol común o 3 distintos)"),
    ("top1:weekly_voice", "Solo Top 1 · Semanal Voz", "Solo el #1 semanal en voz (Top 2 y 3 no)"),
    ("top3:weekly_voice", "Top 3 · Semanal Voz", "Top 1, 2 y 3 semanal en voz (1 rol común o 3 distintos)"),
    ("top1:weekly_both", "Solo Top 1 · Semanal (Msgs + Voz)", "Solo el #1 en mensajes y el #1 en voz semanal"),
    ("top3:weekly_both", "Top 3 · Semanal (Msgs + Voz)", "Top 1, 2 y 3 semanal en mensajes y voz"),
    ("top1:monthly_msgs", "Solo Top 1 · Mensual Mensajes", "Solo el #1 mensual en mensajes (Top 2 y 3 no)"),
    ("top3:monthly_msgs", "Top 3 · Mensual Mensajes", "Top 1, 2 y 3 mensual en mensajes (1 rol común o 3 distintos)"),
    ("top1:monthly_voice", "Solo Top 1 · Mensual Voz", "Solo el #1 mensual en voz (Top 2 y 3 no)"),
    ("top3:monthly_voice", "Top 3 · Mensual Voz", "Top 1, 2 y 3 mensual en voz (1 rol común o 3 distintos)"),
    ("top1:monthly_both", "Solo Top 1 · Mensual (Msgs + Voz)", "Solo el #1 en mensajes y el #1 en voz mensual"),
    ("top3:monthly_both", "Top 3 · Mensual (Msgs + Voz)", "Top 1, 2 y 3 mensual en mensajes y voz"),
)

ROLE_SOURCE_LABELS = {val: lbl for val, lbl, _ in ROLE_SOURCE_OPTIONS}


def _period_for_source(source: str) -> str:
    return "monthly" if str(source or "").strip().lower().startswith("monthly") else "weekly"


def extract_role_rules(cfg: dict | None) -> dict[str, dict]:
    """Devuelve `{period: {scope, source, top1_id, top2_id, top3_id}}` activos (soporta semanal + mensual a la vez)."""
    if not cfg:
        return {}
    raw_rules = cfg.get("role_rules")
    rules: dict[str, dict] = {}
    if isinstance(raw_rules, dict) and raw_rules:
        for period_key, rule in raw_rules.items():
            if not isinstance(rule, dict):
                continue
            scope = str(rule.get("scope") or "off").strip().lower()
            if scope not in ("top1", "top3"):
                continue
            r1 = int(rule.get("top1_id") or 0)
            r2 = int(rule.get("top2_id") or 0)
            r3 = int(rule.get("top3_id") or 0)
            if not (r1 or r2 or r3):
                continue
            src = str(rule.get("source") or f"{period_key}_msgs").strip().lower()
            pk = "monthly" if str(period_key).lower() == "monthly" or src.startswith("monthly") else "weekly"
            rules[pk] = {
                "scope": scope,
                "source": src,
                "top1_id": r1,
                "top2_id": r2 if scope == "top3" else 0,
                "top3_id": r3 if scope == "top3" else 0,
            }
        return rules
    # Compatibilidad con configuraciones legacy (una sola regla en columnas planas)
    scope = str(cfg.get("role_scope") or "off").strip().lower()
    if scope not in ("top1", "top3"):
        return {}
    r1 = int(cfg.get("role_top1_id") or 0)
    r2 = int(cfg.get("role_top2_id") or 0)
    r3 = int(cfg.get("role_top3_id") or 0)
    if not (r1 or r2 or r3):
        return {}
    src = str(cfg.get("role_source") or "weekly_msgs").strip().lower()
    pk = _period_for_source(src)
    return {
        pk: {
            "scope": scope,
            "source": src,
            "top1_id": r1,
            "top2_id": r2 if scope == "top3" else 0,
            "top3_id": r3 if scope == "top3" else 0,
        }
    }


def _normalize_picked_top_roles(scope: str, r1: int, r2: int, r3: int) -> tuple[int, int, int] | None:
    """Normaliza `(r1, r2, r3)` aceptando un rol único en cualquier casilla (p. ej. solo en `Rol Top 3`)."""
    picked = [rid for rid in (int(r1 or 0), int(r2 or 0), int(r3 or 0)) if rid]
    if not picked:
        return None
    if scope == "top1":
        return (int(r1 or 0) or picked[0], 0, 0)
    # En Top 3: si el admin eligió un único rol en cualquiera de las 3 casillas (Top 1, Top 2 o Top 3),
    # se interpreta como rol compartido para los 3 primeros puestos (#1, #2 y #3).
    if len(picked) == 1:
        return (picked[0], 0, 0)
    return (int(r1 or 0), int(r2 or 0), int(r3 or 0))


def _valid_role_defaults(guild, role_id: int | None) -> list[discord.Object]:
    rid = int(role_id or 0)
    if not rid or guild is None:
        return []
    role = guild.get_role(rid) if hasattr(guild, "get_role") else None
    if role is not None:
        return [discord.Object(id=rid)]
    return []


def compute_target_role_assignments(
    store,
    guild_id: int,
    cfg: dict | None,
    *,
    tz_name: str = "Europe/Madrid",
    now_dt: datetime | None = None,
) -> dict[int, set[int]]:
    """Calcula `{role_id: {user_ids}}` combinando TODAS las reglas activas (semanal y/o mensual)."""
    if not cfg or not cfg.get("enabled"):
        return {}
    rules = extract_role_rules(cfg)
    if not rules:
        return {}

    now = now_dt or now_local(tz_name)
    now_ts = int(now.timestamp())
    query_cache: dict[str, dict] = {}
    target: dict[int, set[int]] = {}

    for period_key, rule in rules.items():
        scope = rule["scope"]
        source = rule["source"]
        r1 = int(rule.get("top1_id") or 0)
        r2 = int(rule.get("top2_id") or 0)
        r3 = int(rule.get("top3_id") or 0)
        if not (r1 or r2 or r3):
            continue

        win_key = "monthly" if source.startswith("monthly") or period_key == "monthly" else "weekly"
        if win_key not in query_cache:
            if win_key == "monthly":
                s_day, e_day, _, _ = current_month_window(now)
            else:
                s_day, e_day, _, _ = current_week_window(now)
            live = live_voice_map(store, int(guild_id), s_day, e_day, tz_name=tz_name, now_ts=now_ts)
            query_cache[win_key] = store.ranking_query(int(guild_id), s_day, e_day, limit=3, live_voice=live)
        data = query_cache[win_key]

        lists = []
        if source.endswith("_voice"):
            lists.append(data["top_voice"])
        elif source.endswith("_both"):
            lists.append(data["top_messages"])
            lists.append(data["top_voice"])
        else:
            lists.append(data["top_messages"])

        max_rank = 1 if scope == "top1" else 3
        best_rank_for_user: dict[int, int] = {}
        for entries in lists:
            for idx, (uid, _val) in enumerate(entries[:max_rank]):
                uid_i = int(uid)
                if uid_i not in best_rank_for_user or idx < best_rank_for_user[uid_i]:
                    best_rank_for_user[uid_i] = idx

        distinct_roles = scope == "top3" and bool(r2 or r3)
        for uid_i, rank_idx in best_rank_for_user.items():
            if scope == "top1":
                rid = r1
            elif distinct_roles:
                rid = (r1, r2, r3)[rank_idx]
            else:
                rid = r1
            if rid:
                target.setdefault(rid, set()).add(uid_i)
    return target


async def _resolve_member(guild, uid: int):
    member = guild.get_member(uid) if hasattr(guild, "get_member") else None
    if member is not None:
        return member
    fetcher = getattr(guild, "fetch_member", None)
    if callable(fetcher):
        try:
            return await fetcher(uid)
        except Exception:
            return None
    return None


async def sync_ranking_roles_guild(
    client,
    guild,
    cfg: dict | None,
    *,
    now_dt: datetime | None = None,
) -> tuple[int, int]:
    """Sincroniza los roles del Top 1 / Top 3 en un servidor. Devuelve `(añadidos, retirados)`."""
    if not cfg or guild is None:
        return 0, 0
    me = getattr(guild, "me", None)
    if me is None or not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
        return 0, 0
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    gid = int(guild.id)

    prev_holders: dict[str, list[int]] = dict(cfg.get("role_holders") or {})
    desired = compute_target_role_assignments(store, gid, cfg, tz_name=tz_name, now_dt=now_dt)
    # Defensa en profundidad: si un servidor ya tenía el mismo rol en el ranking de bumps,
    # nunca le quitamos el rol a un ganador activo de bumps (evita ping-pong entre módulos).
    bump_cfg = store.bump_ranking_config(gid) if callable(getattr(store, "bump_ranking_config", None)) else None
    bump_desired = (
        compute_target_bump_role_assignments(store, gid, bump_cfg, tz_name=tz_name, now_dt=now_dt)
        if bump_cfg
        else {}
    )

    managed_role_ids = set(desired.keys()) | {
        int(k) for k in prev_holders.keys() if str(k).isdigit()
    }
    if not managed_role_ids:
        return 0, 0

    added = 0
    removed = 0
    new_holders: dict[str, list[int]] = {}
    me_top = getattr(me, "top_role", None)

    for rid in sorted(managed_role_ids):
        role = guild.get_role(rid) if hasattr(guild, "get_role") else None
        if role is None:
            continue
        if getattr(role, "managed", False) or (callable(getattr(role, "is_default", None)) and role.is_default()):
            continue
        if me_top is not None:
            try:
                if role >= me_top:
                    continue
            except TypeError:
                pass
        want = set(desired.get(rid, set()))
        protected = set(bump_desired.get(rid, set()))
        cached_members = {
            int(m.id)
            for m in (getattr(role, "members", None) or [])
            if not getattr(m, "bot", False)
        }
        have = set(prev_holders.get(str(rid), [])) | cached_members

        for uid in sorted(have - want - protected):
            member = await _resolve_member(guild, uid)
            if member is None:
                continue
            try:
                await member.remove_roles(role, reason="Null /ranking sincronización de roles")
                removed += 1
            except discord.HTTPException:
                log.debug("ranking_role_remove_failed guild=%s role=%s user=%s", gid, rid, uid)

        kept_want = set()
        for uid in sorted(want):
            if uid in cached_members or (uid in prev_holders.get(str(rid), []) and not cached_members):
                kept_want.add(uid)
                continue
            member = await _resolve_member(guild, uid)
            if member is None:
                continue
            member_roles = {getattr(r, "id", 0) for r in (getattr(member, "roles", None) or [])}
            if rid in member_roles:
                kept_want.add(uid)
                continue
            try:
                await member.add_roles(role, reason="Null /ranking top activo")
                added += 1
                kept_want.add(uid)
            except discord.HTTPException:
                log.debug("ranking_role_add_failed guild=%s role=%s user=%s", gid, rid, uid)
        if kept_want:
            new_holders[str(rid)] = sorted(kept_want)

    if new_holders != prev_holders:
        store.ranking_upsert(gid, role_holders=new_holders)
    return added, removed


async def sync_all_ranking_roles(client, *, now_dt: datetime | None = None) -> int:
    """Sincroniza roles de ranking en todos los servidores con roles configurados o pendientes de limpiar."""
    store = client.service.store
    rows = store.db.execute(
        "SELECT * FROM ranking_configs WHERE (role_scope IS NOT NULL AND role_scope != 'off') "
        "OR (role_rules IS NOT NULL AND role_rules != '{}' AND role_rules != '') "
        "OR (role_holders IS NOT NULL AND role_holders != '{}' AND role_holders != '')"
    ).fetchall()
    touched = 0
    for row in rows:
        cfg = store._row_to_ranking_cfg(row)
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        add_n, rem_n = await sync_ranking_roles_guild(client, guild, cfg, now_dt=now_dt)
        if add_n or rem_n:
            touched += 1
    return touched


def format_roles_summary(cfg: dict | None) -> str:
    rules = extract_role_rules(cfg)
    if not rules:
        return "desactivados"
    chunks_txt = []
    for period_key in ("weekly", "monthly"):
        rule = rules.get(period_key)
        if not rule:
            continue
        scope = rule["scope"]
        src = rule["source"]
        lbl = ROLE_SOURCE_LABELS.get(f"{scope}:{src}", scope)
        r1 = int(rule.get("top1_id") or 0)
        r2 = int(rule.get("top2_id") or 0)
        r3 = int(rule.get("top3_id") or 0)
        if scope == "top1":
            roles_txt = f"<@&{r1}>" if r1 else "sin rol"
        elif not (r2 or r3):
            roles_txt = f"<@&{r1}> (compartido #1, #2 y #3)" if r1 else "sin rol"
        else:
            parts = []
            if r1:
                parts.append(f"#1 <@&{r1}>")
            if r2:
                parts.append(f"#2 <@&{r2}>")
            if r3:
                parts.append(f"#3 <@&{r3}>")
            roles_txt = " · ".join(parts) or "sin roles"
        chunks_txt.append(f"**{lbl}** ({roles_txt})")
    return " | ".join(chunks_txt) if chunks_txt else "desactivados"


async def publish_due_rankings(client, *, now_dt: datetime | None = None) -> int:
    """Revisa todos los servidores configurados y publica los rankings semanales/mensuales vencidos."""
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    now = now_dt or now_local(tz_name)
    posted = 0
    for cfg in store.ranking_all_enabled():
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        lang = store.guild_language(gid)
        due = due_publications(cfg, now, lang=lang)
        if not due:
            continue
        cid = int(cfg["channel_id"])
        channel = guild.get_channel(cid) or client.get_channel(cid)
        if channel is None:
            try:
                channel = await client.fetch_channel(cid)
            except Exception:
                log.warning("ranking_channel_missing guild=%s channel=%s", gid, cid)
                continue
        icon_obj = getattr(guild, "icon", None)
        icon_url = getattr(icon_obj, "url", None) if icon_obj else None
        top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
        for kind, s_day, e_day, key, label in due:
            live = live_voice_map(store, gid, s_day, e_day, tz_name=tz_name, now_ts=int(now.timestamp()))
            data = store.ranking_query(gid, s_day, e_day, limit=top_n, live_voice=live)
            uids = [int(u) for u, _ in data.get("top_messages") or ()] + [
                int(u) for u, _ in data.get("top_voice") or ()
            ]
            labels = await prefetch_ranking_member_names(client, guild, store, uids)
            embed = build_ranking_embed(
                cfg,
                data,
                guild_name=guild.name,
                guild_icon_url=icon_url,
                kind=kind,
                range_label=label,
                lang=lang,
                preview=False,
                icons=getattr(client, "icons", None),
                user_labels=labels,
            )
            i18n_runtime.localize_embed(lang, embed)
            try:
                await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
                store.ranking_mark_posted(gid, kind, key)
                posted += 1
                log.info("ranking_posted guild=%s channel=%s kind=%s key=%s", gid, cid, kind, key)
            except Exception:
                log.warning("ranking_post_failed guild=%s channel=%s kind=%s", gid, cid, kind, exc_info=True)
    return posted


# ---------------------------------------------------------------------------
# Interfaz interactiva de personalización del embed (Modals + View)
# ---------------------------------------------------------------------------


def is_guild_admin(interaction, service) -> bool:
    perms = getattr(interaction.user, "guild_permissions", None)
    if getattr(perms, "administrator", False):
        return True
    return bool(service.config.is_admin(getattr(interaction.user, "id", 0)))


def parse_top_and_afk(raw: str | None, *, default_top: int = 10, default_afk: bool = False) -> tuple[int, bool]:
    """Parsea un campo compacto como `10` o `15, afk` / `10, si` -> `(top_n, count_afk)`."""
    txt = str(raw or "").strip()
    if not txt:
        return default_top, default_afk
    parts = [p.strip() for p in re.split(r"[,;/|]+", txt) if p.strip()]
    top_val = default_top
    afk_val = default_afk
    if parts:
        m = re.search(r"\d+", parts[0])
        if not m:
            raise ValueError("Top inválido: indica un número entre 3 y 25 (ej. `10` o `15, afk`).")
        top_val = int(m.group(0))
        if not (3 <= top_val <= 25):
            raise ValueError("El Top de usuarios debe estar entre 3 y 25.")
    if len(parts) >= 2:
        flag = parts[1].lower()
        if flag in ("afk", "si", "sí", "yes", "on", "1", "true", "contar"):
            afk_val = True
        elif flag in ("no", "off", "0", "false", "ignorar", "sin afk"):
            afk_val = False
        else:
            raise ValueError("Opción AFK inválida: usa `no` o `afk` (ej. `10` o `15, afk`).")
    else:
        low = txt.lower()
        if "afk" in low:
            afk_val = "sin afk" not in low and "no afk" not in low
        else:
            afk_val = False
    return top_val, afk_val


def parse_post_hour(raw: str | None, *, default_hour: int = 10) -> int:
    txt = str(raw or "").strip()
    if not txt:
        return default_hour
    m = re.match(r"^(\d{1,2})(?::\d{2})?$", txt)
    if not m:
        raise ValueError("Hora inválida: escribe un número entre 0 y 23 (ej. `10` o `20:00`).")
    hr = int(m.group(1))
    if not (0 <= hr <= 23):
        raise ValueError("La hora debe estar entre 0 y 23.")
    return hr


def _valid_channel_defaults(guild, channel_ids) -> list[discord.Object]:
    out = []
    for cid in channel_ids or []:
        if not cid:
            continue
        ch = guild.get_channel(int(cid)) if guild else None
        if ch is not None:
            out.append(discord.Object(id=int(cid)))
    return out[:25]


class RankingSetupModal(discord.ui.Modal, title="Configurar /ranking"):
    """Popup nativo para configurar canal, frecuencia, día semanal, hora, top y AFK."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        parent_view: RankingCustomizerView | None = None,
        fallback_channel_id: int | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.ranking_config(self.guild_id) or {}
        cur_cid = int(cfg.get("channel_id") or 0) or int(fallback_channel_id or 0)
        ch_defaults = []
        if cur_cid and guild:
            ch = guild.get_channel(cur_cid)
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) == discord.ChannelType.text:
                ch_defaults = [discord.Object(id=cur_cid)]

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Elige el canal donde publicar el ranking",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )

        is_live = bool(cfg.get("live_mode", 0))
        if cfg and not cfg.get("enabled"):
            cur_freq = "off"
        else:
            mode_pfx = "live" if is_live else "post"
            if cfg.get("weekly_enabled", 1) and cfg.get("monthly_enabled", 1):
                cur_freq = f"{mode_pfx}:ambos"
            elif cfg.get("monthly_enabled", 0):
                cur_freq = f"{mode_pfx}:mensual"
            else:
                cur_freq = f"{mode_pfx}:semanal"

        self.freq_select = discord.ui.Select(
            placeholder="Modo y frecuencia del ranking",
            required=True,
            options=[
                discord.SelectOption(
                    label="En vivo: Semanal + Mensual (2 embeds · cada 2 min)",
                    value="live:ambos",
                    description="Edita 2 embeds en vivo con cuenta atrás sin publicar mensajes nuevos",
                    default=(cur_freq == "live:ambos"),
                ),
                discord.SelectOption(
                    label="En vivo: Solo Semanal (cada 2 min)",
                    value="live:semanal",
                    description="Un embed semanal auto-actualizable en el canal",
                    default=(cur_freq == "live:semanal"),
                ),
                discord.SelectOption(
                    label="En vivo: Solo Mensual (cada 2 min)",
                    value="live:mensual",
                    description="Un embed mensual auto-actualizable en el canal",
                    default=(cur_freq == "live:mensual"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Semanal + Mensual",
                    value="post:ambos",
                    description="Envía un mensaje nuevo cada semana y el día 1 de cada mes",
                    default=(cur_freq == "post:ambos"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Solo Semanal",
                    value="post:semanal",
                    description="Envía un mensaje nuevo cada semana",
                    default=(cur_freq == "post:semanal"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Solo Mensual",
                    value="post:mensual",
                    description="Envía un mensaje nuevo el día 1 de cada mes",
                    default=(cur_freq == "post:mensual"),
                ),
                discord.SelectOption(
                    label="Desactivado",
                    value="off",
                    description="Pausa los rankings automáticos sin borrar datos",
                    default=(cur_freq == "off"),
                ),
            ],
        )

        cur_wd = int(cfg.get("weekly_day", 0)) % 7
        self.day_select = discord.ui.Select(
            placeholder="Día del ranking semanal",
            required=True,
            options=[
                discord.SelectOption(
                    label=WEEKDAYS_ES[i].capitalize(),
                    value=str(i),
                    default=(cur_wd == i),
                )
                for i in range(7)
            ],
        )

        cur_hour = int(cfg.get("post_hour", 10))
        self.hour_input = discord.ui.TextInput(
            default=str(cur_hour),
            placeholder="10",
            max_length=8,
            required=True,
        )

        cur_top = int(cfg.get("top_n", 10))
        cur_afk = bool(cfg.get("count_afk", 0))
        self.top_afk_input = discord.ui.TextInput(
            default=f"{cur_top}, afk" if cur_afk else str(cur_top),
            placeholder="10 (o 15, afk para contar canal AFK)",
            max_length=24,
            required=True,
        )

        self.add_item(
            discord.ui.Label(
                text="Canal del ranking",
                description="Canal de texto donde se publicarán los rankings automáticos",
                component=self.channel_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Modo y frecuencia",
                description="En vivo edita 2 embeds cada 2 min; Publicar envía mensajes nuevos",
                component=self.freq_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Día semanal (solo modo publicar)",
                component=self.day_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Hora (0–23 · solo modo publicar)",
                component=self.hour_input,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Top usuarios (3–25) y canal AFK",
                description="Ej: 10 (ignora AFK) · o 15, afk (cuenta también canal AFK)",
                component=self.top_afk_input,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar `/ranking`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if not self.channel_select.values:
            await interaction.response.send_message(
                "Debes seleccionar un canal de texto.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        try:
            post_hour = parse_post_hour(self.hour_input.value)
            top_n, count_afk = parse_top_and_afk(self.top_afk_input.value)
        except ValueError as err:
            await interaction.response.send_message(
                str(err), ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return

        picked = self.channel_select.values[0]
        cid = int(getattr(picked, "id", picked))
        raw_freq = str(self.freq_select.values[0]) if self.freq_select.values else "post:ambos"
        wd = int(self.day_select.values[0]) % 7 if self.day_select.values else 0

        if raw_freq == "off":
            enabled, live_mode, weekly_on, monthly_on = 0, 0, 0, 0
        else:
            if ":" in raw_freq:
                mode_part, freq_part = raw_freq.split(":", 1)
            else:
                mode_part, freq_part = "post", raw_freq
            enabled = 1
            live_mode = 1 if mode_part == "live" else 0
            weekly_on = 1 if freq_part in ("ambos", "semanal") else 0
            monthly_on = 1 if freq_part in ("ambos", "mensual") else 0

        prev_cfg = self.service.store.ranking_config(self.guild_id) or {}
        extra_live = {}
        if int(prev_cfg.get("channel_id") or 0) != cid or not live_mode:
            extra_live["live_message_id"] = 0

        saved = self.service.store.ranking_upsert(
            self.guild_id,
            channel_id=cid,
            enabled=enabled,
            live_mode=live_mode,
            weekly_enabled=weekly_on,
            monthly_enabled=monthly_on,
            weekly_day=wd,
            post_hour=post_hour,
            top_n=top_n,
            count_afk=int(count_afk),
            **extra_live,
        )

        note_txt = (
            "Ranking en vivo configurado (se actualizará cada 2 minutos)."
            if live_mode and enabled
            else "Configuración de /ranking guardada."
        )
        if self._parent_view is not None:
            if not weekly_on and monthly_on:
                self._parent_view.kind = "monthly"
            elif weekly_on and not monthly_on:
                self._parent_view.kind = "weekly"
            await self._parent_view.refresh_message(interaction, note=note_txt)
            if live_mode and enabled and getattr(interaction, "client", None) is not None:
                await sync_live_ranking_guild(interaction.client, self.guild, saved)
            return

        view = RankingCustomizerView(
            self.service,
            self.guild,
            kind="monthly" if (monthly_on and not weekly_on) else "weekly",
            icons=self.icons,
        )
        content, embed = view.build_preview(
            sample_uid=interaction.user.id, note=note_txt
        )
        target_ch = self.guild.get_channel(cid)
        me = getattr(self.guild, "me", None)
        if target_ch is not None and me is not None:
            cperms = target_ch.permissions_for(me)
            if not (cperms.send_messages and cperms.embed_links):
                content += (
                    f"\n⚠️ Aviso: revisa que el bot tenga permisos de **Enviar mensajes** y "
                    f"**Insertar enlaces (embeds)** en <#{cid}>."
                )
        await interaction.response.send_message(
            content=content,
            embed=embed,
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )
        if live_mode and enabled and getattr(interaction, "client", None) is not None:
            await sync_live_ranking_guild(interaction.client, self.guild, saved)


class RankingRolesModal(discord.ui.Modal, title="Roles del Top en /ranking"):
    """Popup nativo para configurar rol(es) automáticos para el Top 1 o Top 3."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        parent_view: RankingCustomizerView | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.ranking_config(self.guild_id) or {}
        rules = extract_role_rules(cfg)
        # Pre-rellena según la vista actual si existe, o la primera regla activa
        pref_period = getattr(parent_view, "kind", None) if parent_view is not None else None
        active_rule = (
            rules.get(pref_period)
            if pref_period in ("weekly", "monthly") and pref_period in rules
            else (rules.get("weekly") or rules.get("monthly"))
        )
        cur_val = f"{active_rule['scope']}:{active_rule['source']}" if active_rule else "off"

        self.mode_select = discord.ui.Select(
            placeholder="Elige Top 1 / Top 3 (semanal y mensual conviven)",
            required=True,
            options=[
                discord.SelectOption(
                    label=lbl,
                    value=val,
                    description=desc,
                    default=(val == cur_val),
                )
                for val, lbl, desc in ROLE_SOURCE_OPTIONS
            ],
        )
        self.role_top1 = discord.ui.RoleSelect(
            placeholder="Rol para Top 1 (o rol único para todo el Top 3)",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top1_id") if active_rule else 0),
        )
        self.role_top2 = discord.ui.RoleSelect(
            placeholder="Opcional: rol distinto para Top 2",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top2_id") if active_rule else 0),
        )
        self.role_top3 = discord.ui.RoleSelect(
            placeholder="Opcional: rol distinto para Top 3",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top3_id") if active_rule else 0),
        )

        self.add_item(
            discord.ui.Label(
                text="Alcance y ranking base",
                description="Puedes configurar Semanal y Mensual a la vez sin que uno borre al otro",
                component=self.mode_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol Top 1 (o rol único para Top 3)",
                description="En Top 3, si pones SOLO 1 rol (aquí o en Top 3), se da a #1, #2 y #3",
                component=self.role_top1,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol 2.º puesto (opcional)",
                description="Solo si quieres un rol distinto para el #2 (se ignora en Solo Top 1)",
                component=self.role_top2,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol 3.º puesto (opcional)",
                description="Rol del #3 (o único rol para #1, #2 y #3 si dejas Top 1 y 2 vacíos)",
                component=self.role_top3,
            )
        )

    @staticmethod
    def _picked_role_id(sel: discord.ui.RoleSelect) -> int:
        if not sel.values:
            return 0
        v = sel.values[0]
        return int(getattr(v, "id", v))

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar los roles del ranking.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        raw_val = str(self.mode_select.values[0]) if self.mode_select.values else "off"
        r1 = self._picked_role_id(self.role_top1)
        r2 = self._picked_role_id(self.role_top2)
        r3 = self._picked_role_id(self.role_top3)

        existing = self.service.store.ranking_config(self.guild_id)
        rules = extract_role_rules(existing)

        if raw_val == "off":
            rules = {}
            action_note = "Todos los roles del Top desactivados."
            check_roles = ()
        elif raw_val == "off:weekly":
            rules.pop("weekly", None)
            action_note = "Roles del Top semanal desactivados."
            check_roles = ()
        elif raw_val == "off:monthly":
            rules.pop("monthly", None)
            action_note = "Roles del Top mensual desactivados."
            check_roles = ()
        else:
            scope, src = raw_val.split(":", 1)
            norm = _normalize_picked_top_roles(scope, r1, r2, r3)
            if norm is None:
                await interaction.response.send_message(
                    "Selecciona al menos un rol (o elige una opción de desactivar).",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            r1, r2, r3 = norm
            picked_roles = {rid for rid in (r1, r2, r3) if rid}
            bump_cfg = (
                self.service.store.bump_ranking_config(self.guild_id)
                if callable(getattr(self.service.store, "bump_ranking_config", None))
                else None
            )
            bump_role_ids = {
                int(rule.get(k) or 0)
                for rule in extract_bump_role_rules(bump_cfg).values()
                for k in ("top1_id", "top2_id", "top3_id")
                if int(rule.get(k) or 0)
            }
            overlap = sorted(picked_roles & bump_role_ids)
            if overlap:
                conflict_txt = ", ".join(f"<@&{rid}>" for rid in overlap)
                await interaction.response.send_message(
                    f"No puedes reutilizar el mismo rol ({conflict_txt}) que ya está asignado en el "
                    "**Ranking de Bumps**. Elige un rol distinto para el ranking de mensajes/voz.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            period_key = _period_for_source(src)
            rules[period_key] = {
                "scope": scope,
                "source": src,
                "top1_id": r1,
                "top2_id": r2,
                "top3_id": r3,
            }
            p_lbl = "mensuales" if period_key == "monthly" else "semanales"
            action_note = f"Roles del Top {p_lbl} guardados."
            check_roles = (r1, r2, r3)

        # Mantiene las columnas legacy sincronizadas con una regla activa (si existe) para retrocompatibilidad
        primary = rules.get("weekly") or rules.get("monthly")
        extra = {"enabled": 0, "channel_id": 0} if existing is None else {}
        saved = self.service.store.ranking_upsert(
            self.guild_id,
            role_rules=rules,
            role_scope=primary["scope"] if primary else "off",
            role_source=primary["source"] if primary else "weekly_msgs",
            role_top1_id=primary["top1_id"] if primary else 0,
            role_top2_id=primary["top2_id"] if primary else 0,
            role_top3_id=primary["top3_id"] if primary else 0,
            **extra,
        )

        # Comprobación preventiva de permisos / jerarquía
        warn = ""
        me = getattr(self.guild, "me", None)
        if check_roles and me is not None:
            if not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
                warn = " (Aviso: dale permiso de Gestionar roles al bot.)"
            else:
                me_top = getattr(me, "top_role", None)
                for rid in check_roles:
                    if not rid:
                        continue
                    role_obj = self.guild.get_role(rid) if hasattr(self.guild, "get_role") else None
                    if role_obj is not None and me_top is not None:
                        try:
                            if role_obj >= me_top:
                                warn = " (Aviso: sube el rol del bot por encima del rol del Top.)"
                                break
                        except TypeError:
                            pass

        note = f"{action_note}{warn}"
        if self._parent_view is not None:
            await self._parent_view.refresh_message(interaction, note=note)
        else:
            chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
            await interaction.response.send_message(
                f"{chk}{note}\nConfiguración: {format_roles_summary(saved)}",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        if getattr(interaction, "client", None) is not None:
            await sync_ranking_roles_guild(interaction.client, self.guild, saved)


class RankingIgnoredModal(discord.ui.Modal, title="Canales ignorados en /ranking"):
    """Popup con selector múltiple para excluir canales de texto o voz del conteo."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        parent_view: RankingCustomizerView | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.ranking_config(self.guild_id) or {}
        defaults = _valid_channel_defaults(guild, cfg.get("ignored_channels") or [])
        self.channels_select = discord.ui.ChannelSelect(
            channel_types=[
                discord.ChannelType.text,
                discord.ChannelType.voice,
                discord.ChannelType.stage_voice,
            ],
            placeholder="Elige canales de texto o voz a excluir",
            min_values=0,
            max_values=25,
            required=False,
            default_values=defaults,
        )
        self.add_item(
            discord.ui.Label(
                text="Canales excluidos del conteo",
                description="No sumarán mensajes ni voz (deja vacío para contar todos los canales)",
                component=self.channels_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden editar canales ignorados.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        ids = sorted({int(getattr(ch, "id", ch)) for ch in (self.channels_select.values or [])})
        existing = self.service.store.ranking_config(self.guild_id)
        if existing is None:
            self.service.store.ranking_upsert(
                self.guild_id, enabled=0, channel_id=0, ignored_channels=ids
            )
        else:
            self.service.store.ranking_upsert(self.guild_id, ignored_channels=ids)

        if self._parent_view is not None:
            note = (
                f"Canales ignorados actualizados ({len(ids)})."
                if ids
                else "Lista de canales ignorados vaciada."
            )
            await self._parent_view.refresh_message(interaction, note=note)
            return

        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        lista = ", ".join(f"<#{cid}>" for cid in ids[:15]) or "ninguno"
        await interaction.response.send_message(
            f"{chk}Canales ignorados guardados: {lista}",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


class RankingTextsModal(discord.ui.Modal, title="Personalizar textos del ranking"):
    def __init__(self, view: RankingCustomizerView, cfg: dict):
        super().__init__()
        self._parent_view = view
        headers_default = ""
        mt = (cfg.get("messages_title") or "").strip()
        vt = (cfg.get("voice_title") or "").strip()
        if mt or vt:
            headers_default = f"{mt or '{icono_mensajes} Mensajes'} | {vt or '{icono_voz} Voz'}"

        self.title_weekly = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("title_weekly") or "",
            placeholder="Ranking Semanal · {servidor}",
        )
        self.title_monthly = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("title_monthly") or "",
            placeholder="Ranking Mensual · {servidor}",
        )
        self.description = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=800,
            default=cfg.get("description") or "",
            placeholder="{rango}\n**{total_mensajes}** mensajes · **{total_voz}** en voz",
        )
        self.headers = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=headers_default,
            placeholder="{icono_mensajes} Mensajes | {icono_voz} Voz",
        )
        self.footer_text = discord.ui.TextInput(
            required=False,
            max_length=200,
            default=cfg.get("footer_text") or "",
            placeholder="{servidor} · {periodo}",
        )
        self.add_item(
            discord.ui.Label(
                text="Título semanal",
                description="Vacío = por defecto · variables: {servidor}, {rango}, {periodo}",
                component=self.title_weekly,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Título mensual",
                description="Vacío = por defecto",
                component=self.title_monthly,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Descripción",
                description="Variables: {rango}, {total_mensajes}, {total_voz}, {servidor}, {top}",
                component=self.description,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Encabezados (Mensajes | Voz)",
                description="Separa ambos títulos con |",
                component=self.headers,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Pie de página / Footer",
                component=self.footer_text,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self._parent_view
        if not is_guild_admin(interaction, view.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden editar el ranking.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        mt, vt = "", ""
        raw_hdr = self.headers.value.strip()
        if raw_hdr:
            if "|" in raw_hdr:
                left, right = raw_hdr.split("|", 1)
                mt, vt = left.strip()[:100], right.strip()[:100]
            else:
                mt = raw_hdr[:100]
        existing = view.service.store.ranking_config(view.guild_id)
        extra = {"enabled": 0, "channel_id": 0} if existing is None else {}
        view.service.store.ranking_upsert(
            view.guild_id,
            title_weekly=self.title_weekly.value.strip(),
            title_monthly=self.title_monthly.value.strip(),
            description=self.description.value.strip(),
            messages_title=mt,
            voice_title=vt,
            footer_text=self.footer_text.value.strip(),
            **extra,
        )
        await view.refresh_message(interaction, note="Textos del embed guardados.")
        await view.sync_live_if_enabled(getattr(interaction, "client", None))


class RankingStyleModal(discord.ui.Modal, title="Estilo, color e imágenes del ranking"):
    def __init__(self, view: RankingCustomizerView, cfg: dict):
        super().__init__()
        self._parent_view = view
        cur_color = f"#{int(cfg.get('embed_color', RANKING_DEFAULT_COLOR)):06X}"
        self.embed_color = discord.ui.TextInput(
            required=False,
            max_length=12,
            default=cur_color,
            placeholder="#F0F0F0",
        )
        self.image_url = discord.ui.TextInput(
            required=False,
            max_length=400,
            default=cfg.get("image_url") or "",
            placeholder="https://.../banner.png",
        )
        self.thumbnail_url = discord.ui.TextInput(
            required=False,
            max_length=400,
            default=cfg.get("thumbnail_url") if "thumbnail_url" in cfg else "server",
            placeholder="server",
        )
        self.medals = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("medals") or "",
            placeholder="Vacío = trofeos por defecto (diamond, oro, blanco)",
        )
        self.timestamp_select = discord.ui.Select(
            placeholder="Marca de hora en el footer",
            required=True,
            options=[
                discord.SelectOption(
                    label="Mostrar fecha y hora",
                    value="1",
                    default=bool(cfg.get("show_timestamp", 1)),
                ),
                discord.SelectOption(
                    label="Ocultar fecha y hora",
                    value="0",
                    default=not bool(cfg.get("show_timestamp", 1)),
                ),
            ],
        )
        self.add_item(
            discord.ui.Label(
                text="Color hex del embed",
                description="Por defecto #F0F0F0 (gris claro minimalista)",
                component=self.embed_color,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Banner / imagen inferior (URL)",
                description="Deja vacío o escribe 'ninguno' para quitarlo",
                component=self.image_url,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Miniatura / Thumbnail",
                description="Escribe 'server' para el icono del servidor, una URL o vacío para quitar",
                component=self.thumbnail_url,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Medallas Top 3",
                description="Separadas por coma · vacío usa los 3 trofeos por defecto",
                component=self.medals,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Fecha y hora en el footer",
                component=self.timestamp_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self._parent_view
        if not is_guild_admin(interaction, view.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden editar el ranking.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        try:
            color = parse_hex_color(self.embed_color.value)
            image_url = parse_media_url(self.image_url.value, allow_server=False)
            thumb_url = parse_media_url(self.thumbnail_url.value, allow_server=True)
        except ValueError as err:
            await interaction.response.send_message(
                str(err), ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        show_ts = 1 if (not self.timestamp_select.values or str(self.timestamp_select.values[0]) == "1") else 0
        medals_val = self.medals.value.strip()
        if medals_val == ",".join(DEFAULT_MEDALS):
            medals_val = ""
        existing = view.service.store.ranking_config(view.guild_id)
        extra = {"enabled": 0, "channel_id": 0} if existing is None else {}
        view.service.store.ranking_upsert(
            view.guild_id,
            embed_color=color,
            image_url=image_url,
            thumbnail_url=thumb_url,
            medals=medals_val,
            show_bars=0,
            show_timestamp=show_ts,
            **extra,
        )
        await view.refresh_message(interaction, note="Estilo e imágenes guardados.")
        await view.sync_live_if_enabled(getattr(interaction, "client", None))


class RankingCustomizerView(discord.ui.View):
    """Panel interactivo con vista previa en vivo y popups para configurar todo `/ranking`."""

    def __init__(self, service, guild, *, kind: str = "weekly", icons=None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.kind = "monthly" if kind == "monthly" else "weekly"
        self.icons = icons or {}
        self._sync_toggle_label()

    def _sync_toggle_label(self):
        self.toggle_btn.label = "Vista: Mensual" if self.kind == "weekly" else "Vista: Semanal"

    def build_preview(self, *, sample_uid: int | None = None, note: str | None = None) -> tuple[str, discord.Embed]:
        tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
        now = now_local(tz_name)
        cfg = self.service.store.ranking_config(self.guild_id) or {}
        live_on = bool(cfg.get("live_mode"))
        r_ts = (
            (next_month_reset_ts(now) if self.kind == "monthly" else next_week_reset_ts(now))
            if live_on
            else None
        )
        embed, _, _, _ = build_guild_ranking_embed(
            self.service.store,
            self.guild,
            kind=self.kind,
            use_current=True,
            tz_name=tz_name,
            preview=True,
            sample_uid=sample_uid,
            now_dt=now,
            icons=self.icons,
            reset_ts=r_ts,
        )
        cid = int(cfg.get("channel_id") or 0)
        chk = f"{self.icons.get('check')} " if (note and self.icons.get("check")) else ""
        sched_bits = []
        if cid and cfg.get("enabled"):
            if live_on:
                n_emb = int(bool(cfg.get("weekly_enabled", 1))) + int(bool(cfg.get("monthly_enabled", 1)))
                sched_bits.append(f"En vivo (**{n_emb}** embed{'s' if n_emb != 1 else ''} · actualización cada **2 min**)")
                if cfg.get("weekly_enabled"):
                    sched_bits.append(f"Reinicio semanal <t:{next_week_reset_ts(now)}:R>")
                if cfg.get("monthly_enabled"):
                    sched_bits.append(f"Reinicio mensual <t:{next_month_reset_ts(now)}:R>")
            else:
                wd = int(cfg.get("weekly_day", 0)) % 7
                hr = int(cfg.get("post_hour", 10))
                if cfg.get("weekly_enabled"):
                    sched_bits.append(
                        f"Semanal **{WEEKDAYS_ES[wd]} {hr:02d}:00** (<t:{next_weekly_ts(now, wd, hr)}:R>)"
                    )
                if cfg.get("monthly_enabled"):
                    sched_bits.append(
                        f"Mensual **día 1 {hr:02d}:00** (<t:{next_monthly_ts(now, hr)}:R>)"
                    )
            ch_txt = f"<#{cid}> · Top **{cfg.get('top_n', 10)}**"
        elif cid:
            ch_txt = f"<#{cid}> · **Desactivado**"
        else:
            ch_txt = "sin configurar (pulsa **Setup**)"
        ignored = cfg.get("ignored_channels") or []
        ign_bit = f" · Ignorados: **{len(ignored)}**" if ignored else ""
        roles_bit = (
            f" · Roles: {format_roles_summary(cfg)}"
            if extract_role_rules(cfg)
            else ""
        )
        lines = []
        if note:
            lines.append(f"{chk}**{note}**")
        lines.append(
            f"Panel `/ranking` (**{'Semanal' if self.kind == 'weekly' else 'Mensual'}**) · Canal: {ch_txt}{ign_bit}{roles_bit}"
        )
        if sched_bits:
            lines.append(" · ".join(sched_bits))
        lines.append(
            "`Variables:` `{servidor}` `{periodo}` `{rango}` `{total_mensajes}` `{total_voz}` `{top}` `{proximo_reinicio}`"
        )
        return "\n".join(lines), embed

    async def sync_live_if_enabled(self, client) -> None:
        if client is None:
            return
        cfg = self.service.store.ranking_config(self.guild_id)
        if cfg and cfg.get("enabled") and cfg.get("live_mode"):
            await sync_live_ranking_guild(client, self.guild, cfg)

    async def refresh_message(self, interaction: discord.Interaction, *, note: str | None = None):
        self._sync_toggle_label()
        content, embed = self.build_preview(sample_uid=interaction.user.id, note=note)
        await interaction.response.edit_message(
            content=content,
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_guild_admin(interaction, self.service):
            return True
        await interaction.response.send_message(
            "Solo administradores del servidor pueden usar este panel.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Setup", style=discord.ButtonStyle.primary, row=0)
    async def setup_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            RankingSetupModal(
                self.service,
                self.guild,
                icons=self.icons,
                parent_view=self,
                fallback_channel_id=getattr(interaction.channel, "id", None),
            )
        )

    @discord.ui.button(label="Roles", style=discord.ButtonStyle.primary, row=0)
    async def roles_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            RankingRolesModal(
                self.service,
                self.guild,
                icons=self.icons,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Textos", style=discord.ButtonStyle.primary, row=0)
    async def edit_texts_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.ranking_config(self.guild_id) or {}
        await interaction.response.send_modal(RankingTextsModal(self, cfg))

    @discord.ui.button(label="Estilo", style=discord.ButtonStyle.secondary, row=0)
    async def edit_style_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.ranking_config(self.guild_id) or {}
        await interaction.response.send_modal(RankingStyleModal(self, cfg))

    @discord.ui.button(label="Ignorados", style=discord.ButtonStyle.secondary, row=0)
    async def ignored_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            RankingIgnoredModal(
                self.service,
                self.guild,
                icons=self.icons,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Vista: Mensual", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.kind = "monthly" if self.kind == "weekly" else "weekly"
        await self.refresh_message(interaction)

    @discord.ui.button(label="Publicar prueba", style=discord.ButtonStyle.success, row=1)
    async def publish_test_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.ranking_config(self.guild_id) or {}
        cid = int(cfg.get("channel_id") or 0)
        target = self.guild.get_channel(cid) if cid else interaction.channel
        if target is None:
            await interaction.response.send_message(
                "No encontré el canal configurado. Pulsa **Setup** para elegir uno.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
        embed, _, _, _ = build_guild_ranking_embed(
            self.service.store,
            self.guild,
            kind=self.kind,
            use_current=True,
            tz_name=tz_name,
            preview=False,
            icons=self.icons,
        )
        i18n_runtime.localize_embed(_store_guild_lang(self.service.store, self.guild_id), embed)
        try:
            await target.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            await interaction.response.send_message(
                f"No tengo permiso para enviar embeds en {target.mention}.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.send_message(
            f"{chk}Ranking de prueba publicado en {target.mention}.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Restablecer", style=discord.ButtonStyle.danger, row=1)
    async def reset_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.service.store.ranking_reset_style(self.guild_id)
        await self.refresh_message(interaction, note="Estilo del embed restablecido por defecto.")
        await self.sync_live_if_enabled(getattr(interaction, "client", None))


# ===========================================================================
# Módulo Ranking de Bumps (mismo setup, panel en vivo cada 2 min y roles Top 1-3)
# ===========================================================================

BUMP_DEFAULTS_BY_LANG = {
    "es": {
        "title_weekly": "Ranking Semanal de Bumps · {servidor}",
        "title_monthly": "Ranking Mensual de Bumps · {servidor}",
        "description": "{rango}\n**{total_bumps}** bumps · **{usuarios_bumps}** bumpers",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Semanal",
        "period_monthly": "Mensual",
        "unit_one": "bump",
        "unit_many": "bumps",
        "empty_bumps": "*Sin bumps registrados en este periodo.*",
        "preview_sample_note": "*Vista previa de ejemplo (aún sin bumps registrados).*",
        "next_reset": "Próximo reinicio: {ts}",
    },
    "en": {
        "title_weekly": "Weekly Bump Ranking · {servidor}",
        "title_monthly": "Monthly Bump Ranking · {servidor}",
        "description": "{rango}\n**{total_bumps}** bumps · **{usuarios_bumps}** bumpers",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Weekly",
        "period_monthly": "Monthly",
        "unit_one": "bump",
        "unit_many": "bumps",
        "empty_bumps": "*No bumps recorded in this period.*",
        "preview_sample_note": "*Sample preview (no bumps recorded yet).*",
        "next_reset": "Next reset: {ts}",
    },
    "fr": {
        "title_weekly": "Classement Hebdomadaire de Bumps · {servidor}",
        "title_monthly": "Classement Mensuel de Bumps · {servidor}",
        "description": "{rango}\n**{total_bumps}** bumps · **{usuarios_bumps}** bumpers",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Hebdomadaire",
        "period_monthly": "Mensuel",
        "unit_one": "bump",
        "unit_many": "bumps",
        "empty_bumps": "*Aucun bump enregistré sur cette période.*",
        "preview_sample_note": "*Aperçu d'exemple (aucun bump enregistré).*",
        "next_reset": "Prochaine réinitialisation : {ts}",
    },
    "zh": {
        "title_weekly": "每周顶贴排行榜 · {servidor}",
        "title_monthly": "每月顶贴排行榜 · {servidor}",
        "description": "{rango}\n**{total_bumps}** 次顶贴 · **{usuarios_bumps}** 位成员",
        "bumps_title": "{icono_bumps} 顶贴",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "每周",
        "period_monthly": "每月",
        "unit_one": "次",
        "unit_many": "次",
        "empty_bumps": "*本期暂无顶贴记录。*",
        "preview_sample_note": "*示例预览（暂无顶贴记录）。*",
        "next_reset": "下次重置：{ts}",
    },
    "ja": {
        "title_weekly": "週間Bumpランキング · {servidor}",
        "title_monthly": "月間Bumpランキング · {servidor}",
        "description": "{rango}\n**{total_bumps}** 回Bump · **{usuarios_bumps}** 人",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "週間",
        "period_monthly": "月間",
        "unit_one": "回",
        "unit_many": "回",
        "empty_bumps": "*この期間のBump記録はありません。*",
        "preview_sample_note": "*サンプルプレビュー（まだBump記録がありません）。*",
        "next_reset": "次回リセット：{ts}",
    },
    "pt": {
        "title_weekly": "Ranking Semanal de Bumps · {servidor}",
        "title_monthly": "Ranking Mensal de Bumps · {servidor}",
        "description": "{rango}\n**{total_bumps}** bumps · **{usuarios_bumps}** bumpers",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Semanal",
        "period_monthly": "Mensal",
        "unit_one": "bump",
        "unit_many": "bumps",
        "empty_bumps": "*Sem bumps registrados neste período.*",
        "preview_sample_note": "*Prévia de exemplo (ainda sem bumps registrados).*",
        "next_reset": "Próximo reinício: {ts}",
    },
    "de": {
        "title_weekly": "Wöchentliches Bump-Ranking · {servidor}",
        "title_monthly": "Monatliches Bump-Ranking · {servidor}",
        "description": "{rango}\n**{total_bumps}** Bumps · **{usuarios_bumps}** Bumper",
        "bumps_title": "{icono_bumps} Bumps",
        "footer_text": "{servidor} · {periodo}",
        "period_weekly": "Wöchentlich",
        "period_monthly": "Monatlich",
        "unit_one": "Bump",
        "unit_many": "Bumps",
        "empty_bumps": "*Keine Bumps in diesem Zeitraum erfasst.*",
        "preview_sample_note": "*Beispielvorschau (noch keine Bumps erfasst).*",
        "next_reset": "Nächster Reset: {ts}",
    },
}


def day_window_to_ts(start_day: str, end_day: str, *, tz_name: str = "Europe/Madrid") -> tuple[int, int]:
    """Convierte un rango `[start_day, end_day]` (`YYYY-MM-DD`) a timestamps Unix locales inclusivos."""
    tz = tz_for(tz_name)
    sd = datetime.fromisoformat(str(start_day)).date()
    ed = datetime.fromisoformat(str(end_day)).date()
    start_dt = datetime(sd.year, sd.month, sd.day, 0, 0, 0, tzinfo=tz)
    end_next = datetime(ed.year, ed.month, ed.day, 0, 0, 0, tzinfo=tz) + timedelta(days=1)
    return int(start_dt.timestamp()), int(end_next.timestamp()) - 1


def _ensure_bump_detection_enabled(store, guild_id: int) -> None:
    """Garantiza que `bump_configs` esté habilitado para este servidor si aún no existía."""
    if store is None or not guild_id:
        return
    try:
        db = store.db
        db.execute(
            "CREATE TABLE IF NOT EXISTS bump_configs("
            "guild_id INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 1, channel_id INTEGER DEFAULT 0, "
            "last_bump_channel_id INTEGER DEFAULT 0, bot_ids TEXT DEFAULT '302050872383242240', "
            "remind_enabled INTEGER DEFAULT 0, remind_role_id INTEGER DEFAULT 0, "
            "cooldown_minutes INTEGER DEFAULT 120, last_bump_at INTEGER DEFAULT 0, "
            "last_bumper_id INTEGER DEFAULT 0, remind_sent INTEGER DEFAULT 1, updated_at INTEGER DEFAULT 0)"
        )
        row = db.execute(
            "SELECT enabled FROM bump_configs WHERE guild_id=?", (int(guild_id),)
        ).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO bump_configs(guild_id, enabled, updated_at) VALUES(?, 1, ?)",
                (int(guild_id), int(time.time())),
            )
        elif not int(row["enabled"] or 0):
            db.execute(
                "UPDATE bump_configs SET enabled=1, updated_at=? WHERE guild_id=?",
                (int(time.time()), int(guild_id)),
            )
    except Exception:
        log.debug("ensure_bump_detection_failed guild=%s", guild_id, exc_info=True)


def build_bump_ranking_embed(
    cfg: dict | None,
    data: dict,
    *,
    guild_name: str,
    guild_icon_url: str | None = None,
    kind: str = "weekly",
    range_label: str = "",
    lang: str = "es",
    preview: bool = False,
    sample_uid: int | None = None,
    icons=None,
    reset_ts: int | None = None,
    user_labels: dict[int, str] | None = None,
) -> discord.Embed:
    """Construye el embed minimalista de ranking de bumps (blanco puro #FFFFF1, trofeos custom)."""
    code = lang if lang in BUMP_DEFAULTS_BY_LANG else "es"
    defaults = BUMP_DEFAULTS_BY_LANG[code]
    c = cfg or {}
    default_medals, _, _, trophy_url = _ranking_icons(icons)
    bump_icon = default_medals[2]

    top_bumps = list(data.get("top_bumps") or [])
    total_bumps = int(data.get("total_bumps") or 0)
    active_bumpers = int(data.get("active_bumpers") or len(top_bumps))
    used_sample = False

    if preview and not top_bumps:
        uid = int(sample_uid or 0)
        if uid:
            top_bumps = [(uid, 18), (uid, 12), (uid, 7)]
        else:
            top_bumps = [(1001, 18), (1002, 12), (1003, 7)]
        total_bumps = sum(v for _, v in top_bumps)
        active_bumpers = len(top_bumps)
        used_sample = True

    reset_tag = f"<t:{int(reset_ts)}:R>" if reset_ts else ""
    period_word = defaults["period_weekly"] if kind == "weekly" else defaults["period_monthly"]
    ctx = {
        "servidor": guild_name or "Servidor",
        "periodo": period_word,
        "rango": range_label or period_word,
        "total_bumps": f"{total_bumps:,}",
        "usuarios_bumps": f"{active_bumpers:,}",
        "top": str(int(c.get("top_n") or 10)),
        "icono_bumps": bump_icon,
        "proximo_reinicio": reset_tag,
    }

    raw_title = (
        (c.get("title_weekly") or defaults["title_weekly"])
        if kind == "weekly"
        else (c.get("title_monthly") or defaults["title_monthly"])
    )
    raw_desc = c.get("description") or defaults["description"]
    raw_bumps_title = c.get("bumps_title") or defaults["bumps_title"]
    raw_footer = c.get("footer_text") or defaults["footer_text"]
    color = int(c.get("embed_color") if c.get("embed_color") is not None else RANKING_DEFAULT_COLOR)
    medals = parse_medals(c.get("medals"), defaults=default_medals)
    show_timestamp = bool(c.get("show_timestamp", 1))

    title = _render_template(raw_title, ctx)[:256]
    description = _render_template(raw_desc, ctx)
    if reset_tag and "{proximo_reinicio}" not in raw_desc:
        description = f"{description}\n{defaults['next_reset'].format(ts=reset_tag)}"
    if used_sample:
        description = f"{description}\n\n{defaults['preview_sample_note']}"

    embed = discord.Embed(
        description=description[:4096],
        color=color,
        timestamp=datetime.now(tz_for()) if show_timestamp else None,
    )
    embed.set_author(name=title, icon_url=trophy_url)

    thumb = str(c.get("thumbnail_url") if "thumbnail_url" in c else "server").strip()
    if thumb == "server":
        if guild_icon_url:
            embed.set_thumbnail(url=guild_icon_url)
    elif thumb.startswith(("http://", "https://")):
        embed.set_thumbnail(url=thumb)

    img = str(c.get("image_url") or "").strip()
    if img.startswith(("http://", "https://")):
        embed.set_image(url=img)

    bump_lines = []
    for idx, (uid, count) in enumerate(top_bumps):
        badge = medals[idx] if idx < 3 else f"`{idx + 1}.`"
        who = _format_ranking_user(uid, user_labels)
        unit = defaults["unit_one"] if int(count) == 1 else defaults["unit_many"]
        bump_lines.append(f"{badge} {who} · **{int(count):,}** {unit}")

    _add_chunked_fields(
        embed,
        _render_template(raw_bumps_title, ctx),
        bump_lines,
        empty_text=defaults["empty_bumps"],
    )

    footer = _render_template(raw_footer, ctx).strip()
    if footer:
        embed.set_footer(text=footer[:2048], icon_url=guild_icon_url or None)
    return embed


def build_guild_bump_ranking_embed(
    store,
    guild,
    *,
    kind: str = "weekly",
    use_current: bool = True,
    tz_name: str = "Europe/Madrid",
    lang: str | None = None,
    preview: bool = False,
    sample_uid: int | None = None,
    now_dt: datetime | None = None,
    icons=None,
    reset_ts: int | None = None,
    user_labels: dict[int, str] | None = None,
) -> tuple[discord.Embed, str, str, dict]:
    """Consulta los bumps del periodo indicado y devuelve `(embed, period_key, range_label, data)`."""
    gid = int(guild.id)
    cfg = store.bump_ranking_config(gid) or {}
    lang_code = lang or store.guild_language(gid)
    now = now_dt or now_local(tz_name)
    if kind == "monthly":
        s_day, e_day, key, label = (
            current_month_window(now, lang=lang_code)
            if use_current
            else previous_month_window(now, lang=lang_code)
        )
    else:
        s_day, e_day, key, label = (
            current_week_window(now, lang=lang_code)
            if use_current
            else previous_week_window(now, lang=lang_code)
        )
    s_ts, e_ts = day_window_to_ts(s_day, e_day, tz_name=tz_name)
    top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
    data = store.bump_ranking_query(gid, s_ts, e_ts, limit=top_n)
    all_uids = [u for u, _ in data.get("top_bumps") or ()]
    if sample_uid:
        all_uids.append(int(sample_uid))
    merged_labels = resolve_user_labels(store, guild, all_uids)
    if user_labels:
        merged_labels.update(user_labels)
    icon_obj = getattr(guild, "icon", None)
    icon_url = getattr(icon_obj, "url", None) if icon_obj else None
    embed = build_bump_ranking_embed(
        cfg,
        data,
        guild_name=getattr(guild, "name", "Servidor"),
        guild_icon_url=icon_url,
        kind="monthly" if kind == "monthly" else "weekly",
        range_label=label,
        lang=lang_code,
        preview=preview,
        sample_uid=sample_uid,
        icons=icons,
        reset_ts=reset_ts,
        user_labels=merged_labels,
    )
    i18n_runtime.localize_embed(lang_code, embed)
    return embed, key, label, data


def build_live_bump_ranking_embeds(
    store,
    guild,
    cfg: dict,
    *,
    tz_name: str = "Europe/Madrid",
    icons=None,
    now_dt: datetime | None = None,
    user_labels: dict[int, str] | None = None,
) -> list[discord.Embed]:
    """Construye los 2 embeds (semanal y mensual) de bumps auto-actualizables cada 2 min."""
    now = now_dt or now_local(tz_name)
    embeds: list[discord.Embed] = []
    if cfg.get("weekly_enabled", 1):
        w_embed, _, _, _ = build_guild_bump_ranking_embed(
            store,
            guild,
            kind="weekly",
            use_current=True,
            tz_name=tz_name,
            preview=False,
            now_dt=now,
            icons=icons,
            reset_ts=next_week_reset_ts(now),
            user_labels=user_labels,
        )
        embeds.append(w_embed)
    if cfg.get("monthly_enabled", 1):
        m_embed, _, _, _ = build_guild_bump_ranking_embed(
            store,
            guild,
            kind="monthly",
            use_current=True,
            tz_name=tz_name,
            preview=False,
            now_dt=now,
            icons=icons,
            reset_ts=next_month_reset_ts(now),
            user_labels=user_labels,
        )
        embeds.append(m_embed)
    return embeds


_BUMP_RESET_NOTICE_BY_LANG: dict[str, dict[str, str]] = {
    "es": {
        "monthly_header": "Cierre Mensual de Bumps",
        "monthly_reset": "Ranking de bumps reiniciado · Comienza nuevo mes",
        "all_header": "Reinicio de Bumps",
        "all_reset": "Ranking de bumps reiniciado · Contador a cero",
        "weekly_header": "Cierre Semanal de Bumps",
        "weekly_reset": "Ranking de bumps reiniciado · Comienza nueva semana",
        "top_label": "Top {rank} Bumps",
        "unit_one": "bump",
        "unit_many": "bumps",
        "no_bumps": "Sin bumps registrados en el periodo cerrado.",
        "auto_delete": "-# Este aviso se elimina automáticamente <t:{ts}:R>",
    },
    "en": {
        "monthly_header": "Monthly Bump Wrap-up",
        "monthly_reset": "Bump ranking reset · New month begins",
        "all_header": "Bump Ranking Reset",
        "all_reset": "Bump ranking reset · Counters cleared",
        "weekly_header": "Weekly Bump Wrap-up",
        "weekly_reset": "Bump ranking reset · New week begins",
        "top_label": "Top {rank} Bumps",
        "unit_one": "bump",
        "unit_many": "bumps",
        "no_bumps": "No bumps recorded in the closed period.",
        "auto_delete": "-# This notice deletes automatically <t:{ts}:R>",
    },
    "fr": {
        "monthly_header": "Clôture Mensuelle de Bumps",
        "monthly_reset": "Classement de bumps réinitialisé · Nouveau mois",
        "all_header": "Réinitialisation des Bumps",
        "all_reset": "Classement de bumps réinitialisé · Compteurs à zéro",
        "weekly_header": "Clôture Hebdomadaire de Bumps",
        "weekly_reset": "Classement de bumps réinitialisé · Nouvelle semaine",
        "top_label": "Top {rank} Bumps",
        "unit_one": "bump",
        "unit_many": "bumps",
        "no_bumps": "Aucun bump enregistré sur la période clôturée.",
        "auto_delete": "-# Cet avis sera supprimé automatiquement <t:{ts}:R>",
    },
    "zh": {
        "monthly_header": "月度顶贴结算",
        "monthly_reset": "顶贴排行榜已重置 · 新的一月开始",
        "all_header": "顶贴排行榜重置",
        "all_reset": "顶贴排行榜已重置 · 计数已清零",
        "weekly_header": "每周顶贴结算",
        "weekly_reset": "顶贴排行榜已重置 · 新的一周开始",
        "top_label": "顶贴第 {rank} 名",
        "unit_one": "次",
        "unit_many": "次",
        "no_bumps": "本期无顶贴记录。",
        "auto_delete": "-# 此通知将在 <t:{ts}:R> 自动删除",
    },
    "ja": {
        "monthly_header": "月間Bump締め切り",
        "monthly_reset": "Bumpランキングをリセット · 新しい月が始まります",
        "all_header": "Bumpランキングリセット",
        "all_reset": "Bumpランキングをリセット · カウントをゼロにしました",
        "weekly_header": "週間Bump締め切り",
        "weekly_reset": "Bumpランキングをリセット · 新しい週が始まります",
        "top_label": "Bump {rank}位",
        "unit_one": "回",
        "unit_many": "回",
        "no_bumps": "終了した期間のBump記録はありません。",
        "auto_delete": "-# この通知は <t:{ts}:R> に自動削除されます",
    },
    "pt": {
        "monthly_header": "Encerramento Mensal de Bumps",
        "monthly_reset": "Ranking de bumps reiniciado · Começa um novo mês",
        "all_header": "Reinício de Bumps",
        "all_reset": "Ranking de bumps reiniciado · Contadores zerados",
        "weekly_header": "Encerramento Semanal de Bumps",
        "weekly_reset": "Ranking de bumps reiniciado · Começa uma nova semana",
        "top_label": "Top {rank} Bumps",
        "unit_one": "bump",
        "unit_many": "bumps",
        "no_bumps": "Sem bumps registrados no período encerrado.",
        "auto_delete": "-# Este aviso será removido automaticamente <t:{ts}:R>",
    },
    "de": {
        "monthly_header": "Monatlicher Bump-Abschluss",
        "monthly_reset": "Bump-Ranking zurückgesetzt · Neuer Monat beginnt",
        "all_header": "Bump-Ranking-Reset",
        "all_reset": "Bump-Ranking zurückgesetzt · Zähler auf null",
        "weekly_header": "Wöchentlicher Bump-Abschluss",
        "weekly_reset": "Bump-Ranking zurückgesetzt · Neue Woche beginnt",
        "top_label": "Top {rank} Bumps",
        "unit_one": "Bump",
        "unit_many": "Bumps",
        "no_bumps": "Keine Bumps im abgeschlossenen Zeitraum erfasst.",
        "auto_delete": "-# Dieser Hinweis wird automatisch <t:{ts}:R> gelöscht",
    },
}


def build_bump_reset_announcement_embed(
    cfg: dict | None,
    data: dict,
    *,
    kind: str = "weekly",
    range_label: str = "",
    guild_name: str = "",
    lang: str = "es",
    icons=None,
    user_labels: dict[int, str] | None = None,
    delete_at: int | None = None,
) -> discord.Embed:
    """Aviso minimalista de ganadores de bumps al cerrar/reiniciar el ranking."""
    code = i18n_runtime.normalize_lang(lang)
    tx = _BUMP_RESET_NOTICE_BY_LANG.get(code, _BUMP_RESET_NOTICE_BY_LANG["es"])
    ic = icons or {}
    medals, _, _, _ = _ranking_icons(ic)
    white_trophy = medals[2]
    wt_obj = ic.get("rank_top3")
    wt_id_m = re.search(r":(\d+)>$", white_trophy)
    white_trophy_url = (
        str(getattr(wt_obj, "url", "") or "")
        or (f"https://cdn.discordapp.com/emojis/{wt_id_m.group(1)}.png" if wt_id_m else None)
    )
    pfx = f"{white_trophy} " if white_trophy else ""

    if kind == "monthly":
        header = f"{tx['monthly_header']} · {range_label}" if range_label else tx["monthly_header"]
        reset_line = tx["monthly_reset"]
    elif kind == "all":
        header = f"{tx['all_header']} · {guild_name}" if guild_name else tx["all_header"]
        reset_line = tx["all_reset"]
    else:
        header = f"{tx['weekly_header']} · {range_label}" if range_label else tx["weekly_header"]
        reset_line = tx["weekly_reset"]

    top_bumps = list(data.get("top_bumps") or [])
    lines: list[str] = []
    if top_bumps:
        for idx, (b_uid, b_cnt) in enumerate(top_bumps[:3]):
            who = _format_ranking_user(int(b_uid), user_labels)
            unit = tx["unit_one"] if int(b_cnt) == 1 else tx["unit_many"]
            badge = medals[idx] if idx < len(medals) else pfx.strip()
            top_lbl = tx["top_label"].format(rank=idx + 1)
            lines.append(f"{badge} **{top_lbl}** · {who} — **{int(b_cnt):,}** {unit}")
    else:
        lines.append(tx["no_bumps"])

    lines.append("")
    lines.append(f"**{reset_line}**")
    if delete_at:
        lines.append(tx["auto_delete"].format(ts=int(delete_at)))

    color = int((cfg or {}).get("embed_color") if (cfg or {}).get("embed_color") is not None else RANKING_DEFAULT_COLOR)
    embed = discord.Embed(description="\n".join(lines)[:4096], color=color)
    embed.set_author(name=header[:256], icon_url=white_trophy_url)
    return embed


async def send_bump_reset_announcement(
    client,
    guild,
    cfg: dict | None,
    *,
    kind: str,
    range_label: str,
    data: dict,
    delete_after_seconds: int = RESET_NOTICE_AUTO_DELETE_S,
    now_dt: datetime | None = None,
) -> int | None:
    """Envía el aviso temporal de ganadores de bumps al canal configurado y programa su borrado."""
    if not cfg or not cfg.get("channel_id") or guild is None:
        return None
    store = client.service.store
    gid = int(guild.id)
    cid = int(cfg["channel_id"])
    channel = guild.get_channel(cid) or client.get_channel(cid)
    if channel is None:
        try:
            channel = await client.fetch_channel(cid)
        except Exception:
            return None

    prev_nid = int(cfg.get("notice_message_id") or 0)
    if prev_nid:
        await _delete_channel_message_quietly(channel, prev_nid)

    uids = [int(u) for u, _ in (data.get("top_bumps") or ())[:3]]
    labels = await prefetch_ranking_member_names(client, guild, store, uids)
    now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
    del_after = max(30, int(delete_after_seconds))
    delete_at = now_ts + del_after
    lang = _store_guild_lang(store, gid)
    embed = build_bump_reset_announcement_embed(
        cfg,
        data,
        kind=kind,
        range_label=range_label,
        guild_name=getattr(guild, "name", ""),
        lang=lang,
        icons=getattr(client, "icons", None),
        user_labels=labels,
        delete_at=delete_at,
    )
    i18n_runtime.localize_embed(lang, embed)
    try:
        sent = await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
        nid = int(sent.id)
        store.bump_ranking_upsert(gid, notice_message_id=nid, notice_delete_at=delete_at)
        return nid
    except discord.HTTPException:
        log.warning("bump_ranking_reset_notice_failed guild=%s channel=%s", gid, cid)
        return None


async def cleanup_expired_bump_ranking_notices(client, *, now_ts: int | None = None) -> int:
    """Elimina del canal avisos temporales de cierre de bumps ya expirados."""
    store = client.service.store
    ts = int(time.time()) if now_ts is None else int(now_ts)
    rows = store.db.execute(
        "SELECT * FROM bump_ranking_configs WHERE notice_message_id > 0 "
        "AND notice_delete_at > 0 AND notice_delete_at <= ?",
        (ts,),
    ).fetchall()
    cleaned = 0
    for row in rows:
        cfg = store._row_to_bump_ranking_cfg(row)
        gid = int(cfg["guild_id"])
        cid = int(cfg.get("channel_id") or 0)
        nid = int(cfg.get("notice_message_id") or 0)
        guild = client.get_guild(gid) if hasattr(client, "get_guild") else None
        channel = (guild.get_channel(cid) if guild is not None else None) or (
            client.get_channel(cid) if hasattr(client, "get_channel") else None
        )
        if channel is None and cid and callable(getattr(client, "fetch_channel", None)):
            try:
                channel = await client.fetch_channel(cid)
            except Exception:
                channel = None
        await _delete_channel_message_quietly(channel, nid)
        store.bump_ranking_upsert(gid, notice_message_id=0, notice_delete_at=0)
        cleaned += 1
    return cleaned


async def sync_live_bump_ranking_guild(
    client, guild, cfg: dict, *, now_dt: datetime | None = None
) -> int | None:
    """Crea o edita el mensaje en vivo del ranking de bumps y anuncia ganadores al cambiar semana/mes."""
    if not cfg or not cfg.get("enabled") or not cfg.get("live_mode") or not cfg.get("channel_id"):
        return None
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    gid = int(guild.id)
    cid = int(cfg["channel_id"])
    channel = guild.get_channel(cid) or client.get_channel(cid)
    if channel is None:
        try:
            channel = await client.fetch_channel(cid)
        except Exception:
            log.warning("bump_ranking_live_channel_missing guild=%s channel=%s", gid, cid)
            return None
    now = now_dt or now_local(tz_name)
    lang = store.guild_language(gid)

    _, _, cur_w_key, _ = current_week_window(now, lang=lang)
    _, _, cur_m_key, _ = current_month_window(now, lang=lang)
    prev_w_key = str(cfg.get("last_weekly_key") or "")
    prev_m_key = str(cfg.get("last_monthly_key") or "")

    if cfg.get("weekly_enabled", 1):
        if not prev_w_key:
            cfg = store.bump_ranking_upsert(gid, last_weekly_key=cur_w_key)
        elif prev_w_key != cur_w_key:
            ps, pe, _, plabel = previous_week_window(now, lang=lang)
            ps_ts, pe_ts = day_window_to_ts(ps, pe, tz_name=tz_name)
            prev_data = store.bump_ranking_query(gid, ps_ts, pe_ts, limit=3)
            if prev_data["top_bumps"]:
                await send_bump_reset_announcement(
                    client, guild, cfg, kind="weekly", range_label=plabel, data=prev_data, now_dt=now
                )
                cfg = store.bump_ranking_config(gid) or cfg
            cfg = store.bump_ranking_upsert(gid, last_weekly_key=cur_w_key)

    if cfg.get("monthly_enabled", 1):
        if not prev_m_key:
            cfg = store.bump_ranking_upsert(gid, last_monthly_key=cur_m_key)
        elif prev_m_key != cur_m_key:
            ps, pe, _, plabel = previous_month_window(now, lang=lang)
            ps_ts, pe_ts = day_window_to_ts(ps, pe, tz_name=tz_name)
            prev_data = store.bump_ranking_query(gid, ps_ts, pe_ts, limit=3)
            if prev_data["top_bumps"]:
                await send_bump_reset_announcement(
                    client, guild, cfg, kind="monthly", range_label=plabel, data=prev_data, now_dt=now
                )
                cfg = store.bump_ranking_config(gid) or cfg
            cfg = store.bump_ranking_upsert(gid, last_monthly_key=cur_m_key)

    top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
    uids_to_resolve: set[int] = set()
    for win_fn in (current_week_window, current_month_window):
        s_day, e_day, _, _ = win_fn(now)
        s_ts, e_ts = day_window_to_ts(s_day, e_day, tz_name=tz_name)
        q = store.bump_ranking_query(gid, s_ts, e_ts, limit=top_n)
        uids_to_resolve.update(int(u) for u, _ in q.get("top_bumps") or ())
    prefetched = await prefetch_ranking_member_names(client, guild, store, uids_to_resolve)
    embeds = build_live_bump_ranking_embeds(
        store,
        guild,
        cfg,
        tz_name=tz_name,
        icons=getattr(client, "icons", None),
        now_dt=now,
        user_labels=prefetched,
    )
    if not embeds:
        return None
    for emb in embeds:
        i18n_runtime.localize_embed(lang, emb)
    msg_id = int(cfg.get("live_message_id") or 0)
    if msg_id:
        try:
            if hasattr(channel, "get_partial_message"):
                target_msg = channel.get_partial_message(msg_id)
            else:
                target_msg = await channel.fetch_message(msg_id)
            await target_msg.edit(content=None, embeds=embeds, allowed_mentions=NO_MENTIONS)
            return msg_id
        except discord.NotFound:
            msg_id = 0
        except discord.HTTPException:
            log.warning("bump_ranking_live_edit_failed guild=%s channel=%s msg=%s", gid, cid, msg_id)
            return None
    try:
        sent = await channel.send(embeds=embeds, allowed_mentions=NO_MENTIONS)
        store.bump_ranking_upsert(gid, live_message_id=int(sent.id))
        log.info("bump_ranking_live_created guild=%s channel=%s msg=%s", gid, cid, sent.id)
        return int(sent.id)
    except discord.HTTPException:
        log.warning("bump_ranking_live_send_failed guild=%s channel=%s", gid, cid, exc_info=True)
        return None


async def update_live_bump_rankings(client, *, now_dt: datetime | None = None) -> int:
    """Actualiza cada 2 minutos todos los rankings de bumps en vivo y borra avisos expirados."""
    now_ts = int(now_dt.timestamp()) if now_dt is not None else int(time.time())
    try:
        await cleanup_expired_bump_ranking_notices(client, now_ts=now_ts)
    except Exception:
        log.debug("bump_ranking_notice_cleanup_error", exc_info=True)
    store = client.service.store
    updated = 0
    for cfg in store.bump_ranking_all_enabled():
        if not cfg.get("live_mode"):
            continue
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        if await sync_live_bump_ranking_guild(client, guild, cfg, now_dt=now_dt):
            updated += 1
    return updated


async def publish_due_bump_rankings(client, *, now_dt: datetime | None = None) -> int:
    """Publica rankings de bumps programados (modo publicar mensaje nuevo)."""
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    now = now_dt or now_local(tz_name)
    posted = 0
    for cfg in store.bump_ranking_all_enabled():
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        lang = store.guild_language(gid)
        due = due_publications(cfg, now, lang=lang)
        if not due:
            continue
        cid = int(cfg["channel_id"])
        channel = guild.get_channel(cid) or client.get_channel(cid)
        if channel is None:
            try:
                channel = await client.fetch_channel(cid)
            except Exception:
                log.warning("bump_ranking_channel_missing guild=%s channel=%s", gid, cid)
                continue
        icon_obj = getattr(guild, "icon", None)
        icon_url = getattr(icon_obj, "url", None) if icon_obj else None
        top_n = max(3, min(25, int(cfg.get("top_n") or 10)))
        for kind, s_day, e_day, key, label in due:
            s_ts, e_ts = day_window_to_ts(s_day, e_day, tz_name=tz_name)
            data = store.bump_ranking_query(gid, s_ts, e_ts, limit=top_n)
            uids = [int(u) for u, _ in data.get("top_bumps") or ()]
            labels = await prefetch_ranking_member_names(client, guild, store, uids)
            embed = build_bump_ranking_embed(
                cfg,
                data,
                guild_name=guild.name,
                guild_icon_url=icon_url,
                kind=kind,
                range_label=label,
                lang=lang,
                preview=False,
                icons=getattr(client, "icons", None),
                user_labels=labels,
            )
            i18n_runtime.localize_embed(lang, embed)
            try:
                await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)
                store.bump_ranking_mark_posted(gid, kind, key)
                posted += 1
                log.info("bump_ranking_posted guild=%s channel=%s kind=%s key=%s", gid, cid, kind, key)
            except Exception:
                log.warning("bump_ranking_post_failed guild=%s channel=%s kind=%s", gid, cid, kind, exc_info=True)
    return posted


# ---------------------------------------------------------------------------
# Roles automáticos del Top 1 / Top 2 / Top 3 para Ranking de Bumps
# ---------------------------------------------------------------------------

BUMP_ROLE_SOURCE_OPTIONS = (
    ("off", "Desactivar TODOS los roles", "Quita y desactiva roles de bumps semanales y mensuales"),
    ("off:weekly", "Desactivar solo roles Semanales", "Desactiva la regla semanal de bumps (mantiene la mensual)"),
    ("off:monthly", "Desactivar solo roles Mensuales", "Desactiva la regla mensual de bumps (mantiene la semanal)"),
    ("top1:weekly_bumps", "Solo Top 1 · Semanal Bumps", "Solo el #1 semanal en bumps (Top 2 y 3 no)"),
    ("top3:weekly_bumps", "Top 3 · Semanal Bumps", "Top 1, 2 y 3 semanal en bumps (1 rol común o 3 distintos)"),
    ("top1:monthly_bumps", "Solo Top 1 · Mensual Bumps", "Solo el #1 mensual en bumps (Top 2 y 3 no)"),
    ("top3:monthly_bumps", "Top 3 · Mensual Bumps", "Top 1, 2 y 3 mensual en bumps (1 rol común o 3 distintos)"),
)

BUMP_ROLE_SOURCE_LABELS = {val: lbl for val, lbl, _ in BUMP_ROLE_SOURCE_OPTIONS}


def extract_bump_role_rules(cfg: dict | None) -> dict[str, dict]:
    """Devuelve `{period: {scope, source, top1_id, top2_id, top3_id}}` activos para bumps (semanal + mensual)."""
    if not cfg:
        return {}
    raw_rules = cfg.get("role_rules")
    rules: dict[str, dict] = {}
    if isinstance(raw_rules, dict) and raw_rules:
        for period_key, rule in raw_rules.items():
            if not isinstance(rule, dict):
                continue
            scope = str(rule.get("scope") or "off").strip().lower()
            if scope not in ("top1", "top3"):
                continue
            r1 = int(rule.get("top1_id") or 0)
            r2 = int(rule.get("top2_id") or 0)
            r3 = int(rule.get("top3_id") or 0)
            if not (r1 or r2 or r3):
                continue
            src = str(rule.get("source") or f"{period_key}_bumps").strip().lower()
            pk = "monthly" if str(period_key).lower() == "monthly" or src.startswith("monthly") else "weekly"
            rules[pk] = {
                "scope": scope,
                "source": src,
                "top1_id": r1,
                "top2_id": r2 if scope == "top3" else 0,
                "top3_id": r3 if scope == "top3" else 0,
            }
        return rules
    scope = str(cfg.get("role_scope") or "off").strip().lower()
    if scope not in ("top1", "top3"):
        return {}
    r1 = int(cfg.get("role_top1_id") or 0)
    r2 = int(cfg.get("role_top2_id") or 0)
    r3 = int(cfg.get("role_top3_id") or 0)
    if not (r1 or r2 or r3):
        return {}
    src = str(cfg.get("role_source") or "weekly_bumps").strip().lower()
    pk = _period_for_source(src)
    return {
        pk: {
            "scope": scope,
            "source": src,
            "top1_id": r1,
            "top2_id": r2 if scope == "top3" else 0,
            "top3_id": r3 if scope == "top3" else 0,
        }
    }


def compute_target_bump_role_assignments(
    store,
    guild_id: int,
    cfg: dict | None,
    *,
    tz_name: str = "Europe/Madrid",
    now_dt: datetime | None = None,
) -> dict[int, set[int]]:
    """Calcula `{role_id: {user_ids}}` para recompensas Top 1/2/3 de bumps (semanal y/o mensual)."""
    if not cfg or not cfg.get("enabled"):
        return {}
    rules = extract_bump_role_rules(cfg)
    if not rules:
        return {}

    now = now_dt or now_local(tz_name)
    query_cache: dict[str, dict] = {}
    target: dict[int, set[int]] = {}

    for period_key, rule in rules.items():
        scope = rule["scope"]
        source = rule["source"]
        r1 = int(rule.get("top1_id") or 0)
        r2 = int(rule.get("top2_id") or 0)
        r3 = int(rule.get("top3_id") or 0)
        if not (r1 or r2 or r3):
            continue

        win_key = "monthly" if source.startswith("monthly") or period_key == "monthly" else "weekly"
        if win_key not in query_cache:
            if win_key == "monthly":
                s_day, e_day, _, _ = current_month_window(now)
            else:
                s_day, e_day, _, _ = current_week_window(now)
            s_ts, e_ts = day_window_to_ts(s_day, e_day, tz_name=tz_name)
            query_cache[win_key] = store.bump_ranking_query(int(guild_id), s_ts, e_ts, limit=3)
        entries = query_cache[win_key].get("top_bumps") or []

        max_rank = 1 if scope == "top1" else 3
        distinct_roles = scope == "top3" and bool(r2 or r3)
        for idx, (uid, _cnt) in enumerate(entries[:max_rank]):
            uid_i = int(uid)
            if scope == "top1":
                rid = r1
            elif distinct_roles:
                rid = (r1, r2, r3)[idx]
            else:
                rid = r1
            if rid:
                target.setdefault(rid, set()).add(uid_i)
    return target


async def sync_bump_ranking_roles_guild(
    client,
    guild,
    cfg: dict | None,
    *,
    now_dt: datetime | None = None,
) -> tuple[int, int]:
    """Sincroniza los roles del Top 1 / Top 2 / Top 3 de bumps en un servidor."""
    if not cfg or guild is None:
        return 0, 0
    me = getattr(guild, "me", None)
    if me is None or not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
        return 0, 0
    store = client.service.store
    tz_name = getattr(client.service.config, "timezone", "Europe/Madrid")
    gid = int(guild.id)

    prev_holders: dict[str, list[int]] = dict(cfg.get("role_holders") or {})
    desired = compute_target_bump_role_assignments(store, gid, cfg, tz_name=tz_name, now_dt=now_dt)
    # Defensa en profundidad: si un servidor ya tenía el mismo rol en el ranking de mensajes/voz,
    # nunca le quitamos el rol a un ganador activo de mensajes/voz (evita ping-pong entre módulos).
    msg_cfg = store.ranking_config(gid) if callable(getattr(store, "ranking_config", None)) else None
    msg_desired = (
        compute_target_role_assignments(store, gid, msg_cfg, tz_name=tz_name, now_dt=now_dt)
        if msg_cfg
        else {}
    )

    managed_role_ids = set(desired.keys()) | {
        int(k) for k in prev_holders.keys() if str(k).isdigit()
    }
    if not managed_role_ids:
        return 0, 0

    added = 0
    removed = 0
    new_holders: dict[str, list[int]] = {}
    me_top = getattr(me, "top_role", None)

    for rid in sorted(managed_role_ids):
        role = guild.get_role(rid) if hasattr(guild, "get_role") else None
        if role is None:
            continue
        if getattr(role, "managed", False) or (callable(getattr(role, "is_default", None)) and role.is_default()):
            continue
        if me_top is not None:
            try:
                if role >= me_top:
                    continue
            except TypeError:
                pass
        want = set(desired.get(rid, set()))
        protected = set(msg_desired.get(rid, set()))
        cached_members = {
            int(m.id)
            for m in (getattr(role, "members", None) or [])
            if not getattr(m, "bot", False)
        }
        have = set(prev_holders.get(str(rid), [])) | cached_members

        for uid in sorted(have - want - protected):
            member = await _resolve_member(guild, uid)
            if member is None:
                continue
            try:
                await member.remove_roles(role, reason="Null /bump ranking sincronización de roles")
                removed += 1
            except discord.HTTPException:
                log.debug("bump_ranking_role_remove_failed guild=%s role=%s user=%s", gid, rid, uid)

        kept_want = set()
        for uid in sorted(want):
            if uid in cached_members or (uid in prev_holders.get(str(rid), []) and not cached_members):
                kept_want.add(uid)
                continue
            member = await _resolve_member(guild, uid)
            if member is None:
                continue
            member_roles = {getattr(r, "id", 0) for r in (getattr(member, "roles", None) or [])}
            if rid in member_roles:
                kept_want.add(uid)
                continue
            try:
                await member.add_roles(role, reason="Null /bump ranking top activo")
                added += 1
                kept_want.add(uid)
            except discord.HTTPException:
                log.debug("bump_ranking_role_add_failed guild=%s role=%s user=%s", gid, rid, uid)
        if kept_want:
            new_holders[str(rid)] = sorted(kept_want)

    if new_holders != prev_holders:
        store.bump_ranking_upsert(gid, role_holders=new_holders)
    return added, removed


async def sync_all_bump_ranking_roles(client, *, now_dt: datetime | None = None) -> int:
    """Sincroniza roles de ranking de bumps en todos los servidores con reglas o holders pendientes."""
    store = client.service.store
    rows = store.db.execute(
        "SELECT * FROM bump_ranking_configs WHERE (role_scope IS NOT NULL AND role_scope != 'off') "
        "OR (role_rules IS NOT NULL AND role_rules != '{}' AND role_rules != '') "
        "OR (role_holders IS NOT NULL AND role_holders != '{}' AND role_holders != '')"
    ).fetchall()
    touched = 0
    for row in rows:
        cfg = store._row_to_bump_ranking_cfg(row)
        gid = int(cfg["guild_id"])
        guild = client.get_guild(gid)
        if guild is None:
            continue
        add_n, rem_n = await sync_bump_ranking_roles_guild(client, guild, cfg, now_dt=now_dt)
        if add_n or rem_n:
            touched += 1
    return touched


def format_bump_roles_summary(cfg: dict | None) -> str:
    rules = extract_bump_role_rules(cfg)
    if not rules:
        return "desactivados"
    chunks_txt = []
    for period_key in ("weekly", "monthly"):
        rule = rules.get(period_key)
        if not rule:
            continue
        scope = rule["scope"]
        src = rule["source"]
        lbl = BUMP_ROLE_SOURCE_LABELS.get(f"{scope}:{src}", scope)
        r1 = int(rule.get("top1_id") or 0)
        r2 = int(rule.get("top2_id") or 0)
        r3 = int(rule.get("top3_id") or 0)
        if scope == "top1":
            roles_txt = f"<@&{r1}>" if r1 else "sin rol"
        elif not (r2 or r3):
            roles_txt = f"<@&{r1}> (compartido #1, #2 y #3)" if r1 else "sin rol"
        else:
            parts = []
            if r1:
                parts.append(f"#1 <@&{r1}>")
            if r2:
                parts.append(f"#2 <@&{r2}>")
            if r3:
                parts.append(f"#3 <@&{r3}>")
            roles_txt = " · ".join(parts) or "sin roles"
        chunks_txt.append(f"**{lbl}** ({roles_txt})")
    return " | ".join(chunks_txt) if chunks_txt else "desactivados"


def build_bump_ranking_status_embed(store, guild, *, tz_name: str = "Europe/Madrid") -> discord.Embed:
    """Construye el embed de estado completo del ranking de bumps del servidor."""
    gid = int(guild.id)
    cfg = store.bump_ranking_config(gid)
    now = now_local(tz_name)
    w_start, w_end, _, w_label = current_week_window(now)
    m_start, m_end, _, m_label = current_month_window(now)
    ws_ts, we_ts = day_window_to_ts(w_start, w_end, tz_name=tz_name)
    ms_ts, me_ts = day_window_to_ts(m_start, m_end, tz_name=tz_name)
    w_data = store.bump_ranking_query(gid, ws_ts, we_ts, limit=3)
    m_data = store.bump_ranking_query(gid, ms_ts, me_ts, limit=3)

    if not cfg or not cfg.get("channel_id"):
        desc = (
            "El ranking automático de bumps aún no está configurado en este servidor.\n"
            "Usa `/bump ranking` o `/ranking bump` para abrir el setup interactivo.\n\n"
            f"**Bumps esta semana ({w_label}):** **{w_data['total_bumps']:,}** bumps "
            f"(**{w_data['active_bumpers']}** bumpers)."
        )
        return discord.Embed(title="Estado de Ranking de Bumps", description=desc, color=ACCENT)

    wd = int(cfg.get("weekly_day", 0)) % 7
    hr = int(cfg.get("post_hour", 10))
    live_on = bool(cfg.get("live_mode"))
    status_txt = ("En vivo (cada 2 min)" if live_on else "Activo (publicación)") if cfg.get("enabled") else "Desactivado"
    sched = []
    if cfg.get("enabled") and live_on:
        msg_id = int(cfg.get("live_message_id") or 0)
        sched.append(
            "Modo: **2 embeds auto-actualizables cada 2 min**"
            + (f" · mensaje `{msg_id}`" if msg_id else "")
        )
        if cfg.get("weekly_enabled"):
            sched.append(f"Semanal: próximo reinicio <t:{next_week_reset_ts(now)}:R>")
        if cfg.get("monthly_enabled"):
            sched.append(f"Mensual: próximo reinicio <t:{next_month_reset_ts(now)}:R>")
    else:
        if cfg.get("enabled") and cfg.get("weekly_enabled"):
            sched.append(
                f"Semanal: **{WEEKDAYS_ES[wd]} {hr:02d}:00** (próximo <t:{next_weekly_ts(now, wd, hr)}:R>)"
            )
        else:
            sched.append("Semanal: desactivado")
        if cfg.get("enabled") and cfg.get("monthly_enabled"):
            sched.append(
                f"Mensual: **día 1 · {hr:02d}:00** (próximo <t:{next_monthly_ts(now, hr)}:R>)"
            )
        else:
            sched.append("Mensual: desactivado")

    color_hex = f"#{int(cfg.get('embed_color', RANKING_DEFAULT_COLOR)):06X}"
    medals_txt = " ".join(parse_medals(cfg.get("medals")))
    embed = discord.Embed(
        title=f"Estado de Ranking de Bumps · {guild.name}",
        description=f"Estado: **{status_txt}** · Canal: <#{cfg['channel_id']}> · Top **{cfg.get('top_n', 10)}**",
        color=int(cfg.get("embed_color", RANKING_DEFAULT_COLOR)),
    )
    embed.add_field(name="Programación", value="\n".join(sched), inline=False)
    embed.add_field(
        name="Actividad de bumps",
        value=(
            f"• **Esta semana ({w_label}):** {w_data['total_bumps']:,} bumps ({w_data['active_bumpers']} bumpers)\n"
            f"• **Este mes ({m_label}):** {m_data['total_bumps']:,} bumps ({m_data['active_bumpers']} bumpers)"
        ),
        inline=False,
    )
    embed.add_field(
        name="Estilo y recompensas",
        value=(
            f"Color: `{color_hex}` · Medallas: {medals_txt}\n"
            f"Roles del Top: {format_bump_roles_summary(cfg)}"
        ),
        inline=False,
    )
    return embed


# ---------------------------------------------------------------------------
# Interfaz interactiva de Ranking de Bumps (Modals + Panel idénticos a /ranking)
# ---------------------------------------------------------------------------


def _parse_top_only(raw: str | None, *, default_top: int = 10) -> int:
    txt = str(raw or "").strip()
    if not txt:
        return default_top
    m = re.search(r"\d+", txt)
    if not m:
        raise ValueError("Top inválido: indica un número entre 3 y 25 (ej. `10`).")
    val = int(m.group(0))
    if not (3 <= val <= 25):
        raise ValueError("El Top de usuarios debe estar entre 3 y 25.")
    return val


class BumpRankingSetupModal(discord.ui.Modal, title="Configurar Ranking de Bumps"):
    """Popup nativo idéntico a /ranking setup para configurar el ranking automático de bumps."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        parent_view: BumpRankingCustomizerView | None = None,
        fallback_channel_id: int | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.bump_ranking_config(self.guild_id) or {}
        cur_cid = int(cfg.get("channel_id") or 0) or int(fallback_channel_id or 0)
        ch_defaults = []
        if cur_cid and guild:
            ch = guild.get_channel(cur_cid)
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) == discord.ChannelType.text:
                ch_defaults = [discord.Object(id=cur_cid)]

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Elige el canal donde publicar el ranking de bumps",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )

        is_live = bool(cfg.get("live_mode", 1))
        if cfg and not cfg.get("enabled"):
            cur_freq = "off"
        else:
            mode_pfx = "live" if is_live else "post"
            if cfg.get("weekly_enabled", 1) and cfg.get("monthly_enabled", 1):
                cur_freq = f"{mode_pfx}:ambos"
            elif cfg.get("monthly_enabled", 0):
                cur_freq = f"{mode_pfx}:mensual"
            else:
                cur_freq = f"{mode_pfx}:semanal"

        self.freq_select = discord.ui.Select(
            placeholder="Modo y frecuencia del ranking de bumps",
            required=True,
            options=[
                discord.SelectOption(
                    label="En vivo: Semanal + Mensual (2 embeds · cada 2 min)",
                    value="live:ambos",
                    description="Edita 2 embeds en vivo cada 2 min con cuenta atrás",
                    default=(cur_freq == "live:ambos"),
                ),
                discord.SelectOption(
                    label="En vivo: Solo Semanal (cada 2 min)",
                    value="live:semanal",
                    description="Un embed semanal de bumps auto-actualizable",
                    default=(cur_freq == "live:semanal"),
                ),
                discord.SelectOption(
                    label="En vivo: Solo Mensual (cada 2 min)",
                    value="live:mensual",
                    description="Un embed mensual de bumps auto-actualizable",
                    default=(cur_freq == "live:mensual"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Semanal + Mensual",
                    value="post:ambos",
                    description="Envía un mensaje nuevo cada semana y el día 1 de cada mes",
                    default=(cur_freq == "post:ambos"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Solo Semanal",
                    value="post:semanal",
                    description="Envía un mensaje nuevo cada semana",
                    default=(cur_freq == "post:semanal"),
                ),
                discord.SelectOption(
                    label="Publicar mensaje nuevo: Solo Mensual",
                    value="post:mensual",
                    description="Envía un mensaje nuevo el día 1 de cada mes",
                    default=(cur_freq == "post:mensual"),
                ),
                discord.SelectOption(
                    label="Desactivado",
                    value="off",
                    description="Pausa el ranking de bumps sin borrar datos",
                    default=(cur_freq == "off"),
                ),
            ],
        )

        cur_wd = int(cfg.get("weekly_day", 0)) % 7
        self.day_select = discord.ui.Select(
            placeholder="Día del ranking semanal",
            required=True,
            options=[
                discord.SelectOption(
                    label=WEEKDAYS_ES[i].capitalize(),
                    value=str(i),
                    default=(cur_wd == i),
                )
                for i in range(7)
            ],
        )

        cur_hour = int(cfg.get("post_hour", 10))
        self.hour_input = discord.ui.TextInput(
            default=str(cur_hour),
            placeholder="10",
            max_length=8,
            required=True,
        )

        cur_top = int(cfg.get("top_n", 10))
        self.top_input = discord.ui.TextInput(
            default=str(cur_top),
            placeholder="10",
            max_length=8,
            required=True,
        )

        self.add_item(
            discord.ui.Label(
                text="Canal del ranking de bumps",
                description="Canal de texto donde se mostrará y actualizará la leaderboard de bumps",
                component=self.channel_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Modo y frecuencia",
                description="En vivo edita 2 embeds cada 2 min; Publicar envía mensajes nuevos",
                component=self.freq_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Día semanal (solo modo publicar)",
                component=self.day_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Hora (0–23 · solo modo publicar)",
                component=self.hour_input,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Top bumpers (3–25)",
                description="Cantidad máxima de usuarios mostrados en el ranking",
                component=self.top_input,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar el ranking de bumps.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if not self.channel_select.values:
            await interaction.response.send_message(
                "Debes seleccionar un canal de texto.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        try:
            post_hour = parse_post_hour(self.hour_input.value)
            top_n = _parse_top_only(self.top_input.value)
        except ValueError as err:
            await interaction.response.send_message(
                str(err), ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return

        picked = self.channel_select.values[0]
        cid = int(getattr(picked, "id", picked))
        raw_freq = str(self.freq_select.values[0]) if self.freq_select.values else "live:ambos"
        wd = int(self.day_select.values[0]) % 7 if self.day_select.values else 0

        if raw_freq == "off":
            enabled, live_mode, weekly_on, monthly_on = 0, 0, 0, 0
        else:
            if ":" in raw_freq:
                mode_part, freq_part = raw_freq.split(":", 1)
            else:
                mode_part, freq_part = "live", raw_freq
            enabled = 1
            live_mode = 1 if mode_part == "live" else 0
            weekly_on = 1 if freq_part in ("ambos", "semanal") else 0
            monthly_on = 1 if freq_part in ("ambos", "mensual") else 0

        prev_cfg = self.service.store.bump_ranking_config(self.guild_id) or {}
        extra_live = {}
        if int(prev_cfg.get("channel_id") or 0) != cid or not live_mode:
            extra_live["live_message_id"] = 0

        saved = self.service.store.bump_ranking_upsert(
            self.guild_id,
            channel_id=cid,
            enabled=enabled,
            live_mode=live_mode,
            weekly_enabled=weekly_on,
            monthly_enabled=monthly_on,
            weekly_day=wd,
            post_hour=post_hour,
            top_n=top_n,
            **extra_live,
        )
        if enabled:
            _ensure_bump_detection_enabled(self.service.store, self.guild_id)

        note_txt = (
            "Ranking de bumps en vivo configurado (se actualizará cada 2 minutos)."
            if live_mode and enabled
            else "Configuración de ranking de bumps guardada."
        )
        if self._parent_view is not None:
            if not weekly_on and monthly_on:
                self._parent_view.kind = "monthly"
            elif weekly_on and not monthly_on:
                self._parent_view.kind = "weekly"
            await self._parent_view.refresh_message(interaction, note=note_txt)
            if live_mode and enabled and getattr(interaction, "client", None) is not None:
                await sync_live_bump_ranking_guild(interaction.client, self.guild, saved)
            return

        view = BumpRankingCustomizerView(
            self.service,
            self.guild,
            kind="monthly" if (monthly_on and not weekly_on) else "weekly",
            icons=self.icons,
        )
        content, embed = view.build_preview(sample_uid=interaction.user.id, note=note_txt)
        target_ch = self.guild.get_channel(cid)
        me = getattr(self.guild, "me", None)
        if target_ch is not None and me is not None:
            cperms = target_ch.permissions_for(me)
            if not (cperms.send_messages and cperms.embed_links):
                content += (
                    f"\n⚠️ Aviso: revisa que el bot tenga permisos de **Enviar mensajes** y "
                    f"**Insertar enlaces (embeds)** en <#{cid}>."
                )
        await interaction.response.send_message(
            content=content,
            embed=embed,
            view=view,
            ephemeral=False,
            allowed_mentions=NO_MENTIONS,
        )
        if live_mode and enabled and getattr(interaction, "client", None) is not None:
            await sync_live_bump_ranking_guild(interaction.client, self.guild, saved)


class BumpRankingRolesModal(discord.ui.Modal, title="Roles del Top en Ranking de Bumps"):
    """Popup nativo para configurar recompensas (roles) para 1.º, 2.º y 3.er puesto de bumps."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        parent_view: BumpRankingCustomizerView | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.bump_ranking_config(self.guild_id) or {}
        rules = extract_bump_role_rules(cfg)
        pref_period = getattr(parent_view, "kind", None) if parent_view is not None else None
        active_rule = (
            rules.get(pref_period)
            if pref_period in ("weekly", "monthly") and pref_period in rules
            else (rules.get("weekly") or rules.get("monthly"))
        )
        cur_val = f"{active_rule['scope']}:{active_rule['source']}" if active_rule else "off"

        self.mode_select = discord.ui.Select(
            placeholder="Elige Top 1 / Top 3 de bumps (semanal y mensual conviven)",
            required=True,
            options=[
                discord.SelectOption(
                    label=lbl,
                    value=val,
                    description=desc,
                    default=(val == cur_val),
                )
                for val, lbl, desc in BUMP_ROLE_SOURCE_OPTIONS
            ],
        )
        self.role_top1 = discord.ui.RoleSelect(
            placeholder="Rol para Top 1 (o rol único para todo el Top 3)",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top1_id") if active_rule else 0),
        )
        self.role_top2 = discord.ui.RoleSelect(
            placeholder="Opcional: rol distinto para Top 2",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top2_id") if active_rule else 0),
        )
        self.role_top3 = discord.ui.RoleSelect(
            placeholder="Opcional: rol distinto para Top 3",
            min_values=0,
            max_values=1,
            required=False,
            default_values=_valid_role_defaults(guild, active_rule.get("top3_id") if active_rule else 0),
        )

        self.add_item(
            discord.ui.Label(
                text="Alcance y periodo de bumps",
                description="Puedes configurar Semanal y Mensual a la vez sin que uno borre al otro",
                component=self.mode_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol Top 1 (o rol único para Top 3)",
                description="En Top 3, si pones SOLO 1 rol (aquí o en Top 3), se da a #1, #2 y #3",
                component=self.role_top1,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol 2.º puesto (opcional)",
                description="Solo si quieres una recompensa distinta para el #2",
                component=self.role_top2,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Rol 3.º puesto (opcional)",
                description="Rol del #3 (o único rol para #1, #2 y #3 si dejas Top 1 y 2 vacíos)",
                component=self.role_top3,
            )
        )

    @staticmethod
    def _picked_role_id(sel: discord.ui.RoleSelect) -> int:
        if not sel.values:
            return 0
        v = sel.values[0]
        return int(getattr(v, "id", v))

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar los roles del ranking de bumps.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        raw_val = str(self.mode_select.values[0]) if self.mode_select.values else "off"
        r1 = self._picked_role_id(self.role_top1)
        r2 = self._picked_role_id(self.role_top2)
        r3 = self._picked_role_id(self.role_top3)

        existing = self.service.store.bump_ranking_config(self.guild_id)
        rules = extract_bump_role_rules(existing)

        if raw_val == "off":
            rules = {}
            action_note = "Todos los roles del Top de bumps desactivados."
            check_roles = ()
        elif raw_val == "off:weekly":
            rules.pop("weekly", None)
            action_note = "Roles del Top semanal de bumps desactivados."
            check_roles = ()
        elif raw_val == "off:monthly":
            rules.pop("monthly", None)
            action_note = "Roles del Top mensual de bumps desactivados."
            check_roles = ()
        else:
            scope, src = raw_val.split(":", 1)
            norm = _normalize_picked_top_roles(scope, r1, r2, r3)
            if norm is None:
                await interaction.response.send_message(
                    "Selecciona al menos un rol (o elige una opción de desactivar).",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            r1, r2, r3 = norm
            picked_roles = {rid for rid in (r1, r2, r3) if rid}
            msg_cfg = (
                self.service.store.ranking_config(self.guild_id)
                if callable(getattr(self.service.store, "ranking_config", None))
                else None
            )
            msg_role_ids = {
                int(rule.get(k) or 0)
                for rule in extract_role_rules(msg_cfg).values()
                for k in ("top1_id", "top2_id", "top3_id")
                if int(rule.get(k) or 0)
            }
            overlap = sorted(picked_roles & msg_role_ids)
            if overlap:
                conflict_txt = ", ".join(f"<@&{rid}>" for rid in overlap)
                await interaction.response.send_message(
                    f"No puedes reutilizar el mismo rol ({conflict_txt}) que ya está asignado en el "
                    "**Ranking de Mensajes/Voz**. Elige un rol distinto para el ranking de bumps.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            period_key = _period_for_source(src)
            rules[period_key] = {
                "scope": scope,
                "source": src,
                "top1_id": r1,
                "top2_id": r2,
                "top3_id": r3,
            }
            p_lbl = "mensuales" if period_key == "monthly" else "semanales"
            action_note = f"Roles del Top {p_lbl} de bumps guardados."
            check_roles = (r1, r2, r3)

        primary = rules.get("weekly") or rules.get("monthly")
        extra = {"enabled": 1, "channel_id": 0} if existing is None else {}
        saved = self.service.store.bump_ranking_upsert(
            self.guild_id,
            role_rules=rules,
            role_scope=primary["scope"] if primary else "off",
            role_source=primary["source"] if primary else "weekly_bumps",
            role_top1_id=primary["top1_id"] if primary else 0,
            role_top2_id=primary["top2_id"] if primary else 0,
            role_top3_id=primary["top3_id"] if primary else 0,
            **extra,
        )

        warn = ""
        me = getattr(self.guild, "me", None)
        if check_roles and me is not None:
            if not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
                warn = " (Aviso: dale permiso de Gestionar roles al bot.)"
            else:
                me_top = getattr(me, "top_role", None)
                for rid in check_roles:
                    if not rid:
                        continue
                    role_obj = self.guild.get_role(rid) if hasattr(self.guild, "get_role") else None
                    if role_obj is not None and me_top is not None:
                        try:
                            if role_obj >= me_top:
                                warn = " (Aviso: sube el rol del bot por encima del rol del Top.)"
                                break
                        except TypeError:
                            pass

        note = f"{action_note}{warn}"
        if self._parent_view is not None:
            await self._parent_view.refresh_message(interaction, note=note)
        else:
            chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
            await interaction.response.send_message(
                f"{chk}{note}\nConfiguración: {format_bump_roles_summary(saved)}",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        if getattr(interaction, "client", None) is not None:
            await sync_bump_ranking_roles_guild(interaction.client, self.guild, saved)


class BumpRankingTextsModal(discord.ui.Modal, title="Personalizar textos (Bumps)"):
    def __init__(self, view: BumpRankingCustomizerView, cfg: dict):
        super().__init__()
        self._parent_view = view

        self.title_weekly = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("title_weekly") or "",
            placeholder="Ranking Semanal de Bumps · {servidor}",
        )
        self.title_monthly = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("title_monthly") or "",
            placeholder="Ranking Mensual de Bumps · {servidor}",
        )
        self.description = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=800,
            default=cfg.get("description") or "",
            placeholder="{rango}\n**{total_bumps}** bumps · **{usuarios_bumps}** bumpers",
        )
        self.bumps_title = discord.ui.TextInput(
            required=False,
            max_length=120,
            default=cfg.get("bumps_title") or "",
            placeholder="{icono_bumps} Bumps",
        )
        self.footer_text = discord.ui.TextInput(
            required=False,
            max_length=200,
            default=cfg.get("footer_text") or "",
            placeholder="{servidor} · {periodo}",
        )
        self.add_item(
            discord.ui.Label(
                text="Título semanal",
                description="Vacío = por defecto · variables: {servidor}, {rango}, {periodo}",
                component=self.title_weekly,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Título mensual",
                description="Vacío = por defecto",
                component=self.title_monthly,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Descripción",
                description="Variables: {rango}, {total_bumps}, {usuarios_bumps}, {servidor}, {top}",
                component=self.description,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Encabezado de la lista",
                description="Vacío = {icono_bumps} Bumps",
                component=self.bumps_title,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Pie de página / Footer",
                component=self.footer_text,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self._parent_view
        if not is_guild_admin(interaction, view.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden editar el ranking de bumps.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        existing = view.service.store.bump_ranking_config(view.guild_id)
        extra = {"enabled": 0, "channel_id": 0} if existing is None else {}
        view.service.store.bump_ranking_upsert(
            view.guild_id,
            title_weekly=self.title_weekly.value.strip(),
            title_monthly=self.title_monthly.value.strip(),
            description=self.description.value.strip(),
            bumps_title=self.bumps_title.value.strip(),
            footer_text=self.footer_text.value.strip(),
            **extra,
        )
        await view.refresh_message(interaction, note="Textos del embed de bumps guardados.")
        await view.sync_live_if_enabled(getattr(interaction, "client", None))


class BumpRankingStyleModal(discord.ui.Modal, title="Estilo e imágenes (Bumps)"):
    def __init__(self, view: BumpRankingCustomizerView, cfg: dict):
        super().__init__()
        self._parent_view = view
        cur_color = f"#{int(cfg.get('embed_color', RANKING_DEFAULT_COLOR)):06X}"
        self.embed_color = discord.ui.TextInput(
            required=False,
            max_length=12,
            default=cur_color,
            placeholder="#F0F0F0",
        )
        self.image_url = discord.ui.TextInput(
            required=False,
            max_length=400,
            default=cfg.get("image_url") or "",
            placeholder="https://.../banner.png",
        )
        self.thumbnail_url = discord.ui.TextInput(
            required=False,
            max_length=400,
            default=cfg.get("thumbnail_url") if "thumbnail_url" in cfg else "server",
            placeholder="server",
        )
        self.medals = discord.ui.TextInput(
            required=False,
            max_length=180,
            default=cfg.get("medals") or "",
            placeholder="Vacío = trofeos por defecto (diamond, oro, blanco)",
        )
        self.timestamp_select = discord.ui.Select(
            placeholder="Marca de hora en el footer",
            required=True,
            options=[
                discord.SelectOption(
                    label="Mostrar fecha y hora",
                    value="1",
                    default=bool(cfg.get("show_timestamp", 1)),
                ),
                discord.SelectOption(
                    label="Ocultar fecha y hora",
                    value="0",
                    default=not bool(cfg.get("show_timestamp", 1)),
                ),
            ],
        )
        self.add_item(
            discord.ui.Label(
                text="Color hex del embed",
                description="Por defecto #F0F0F0 (gris claro minimalista)",
                component=self.embed_color,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Banner / imagen inferior (URL)",
                description="Deja vacío o escribe 'ninguno' para quitarlo",
                component=self.image_url,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Miniatura / Thumbnail",
                description="Escribe 'server' para el icono del servidor, una URL o vacío para quitar",
                component=self.thumbnail_url,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Medallas Top 3",
                description="Separadas por coma · vacío usa los 3 trofeos por defecto",
                component=self.medals,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Fecha y hora en el footer",
                component=self.timestamp_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self._parent_view
        if not is_guild_admin(interaction, view.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden editar el ranking de bumps.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        try:
            color = parse_hex_color(self.embed_color.value)
            image_url = parse_media_url(self.image_url.value, allow_server=False)
            thumb_url = parse_media_url(self.thumbnail_url.value, allow_server=True)
        except ValueError as err:
            await interaction.response.send_message(
                str(err), ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        show_ts = 1 if (not self.timestamp_select.values or str(self.timestamp_select.values[0]) == "1") else 0
        medals_val = self.medals.value.strip()
        if medals_val == ",".join(DEFAULT_MEDALS):
            medals_val = ""
        existing = view.service.store.bump_ranking_config(view.guild_id)
        extra = {"enabled": 0, "channel_id": 0} if existing is None else {}
        view.service.store.bump_ranking_upsert(
            view.guild_id,
            embed_color=color,
            image_url=image_url,
            thumbnail_url=thumb_url,
            medals=medals_val,
            show_timestamp=show_ts,
            **extra,
        )
        await view.refresh_message(interaction, note="Estilo e imágenes guardados.")
        await view.sync_live_if_enabled(getattr(interaction, "client", None))


class BumpRankingCustomizerView(discord.ui.View):
    """Panel interactivo con vista previa en vivo y popups para configurar el Ranking de Bumps."""

    def __init__(self, service, guild, *, kind: str = "weekly", icons=None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.kind = "monthly" if kind == "monthly" else "weekly"
        self.icons = icons or {}
        self._sync_toggle_label()

    def _sync_toggle_label(self):
        self.toggle_btn.label = "Vista: Mensual" if self.kind == "weekly" else "Vista: Semanal"

    def build_preview(self, *, sample_uid: int | None = None, note: str | None = None) -> tuple[str, discord.Embed]:
        tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
        now = now_local(tz_name)
        cfg = self.service.store.bump_ranking_config(self.guild_id) or {}
        live_on = bool(cfg.get("live_mode"))
        r_ts = (
            (next_month_reset_ts(now) if self.kind == "monthly" else next_week_reset_ts(now))
            if live_on
            else None
        )
        embed, _, _, _ = build_guild_bump_ranking_embed(
            self.service.store,
            self.guild,
            kind=self.kind,
            use_current=True,
            tz_name=tz_name,
            preview=True,
            sample_uid=sample_uid,
            now_dt=now,
            icons=self.icons,
            reset_ts=r_ts,
        )
        cid = int(cfg.get("channel_id") or 0)
        chk = f"{self.icons.get('check')} " if (note and self.icons.get("check")) else ""
        sched_bits = []
        if cid and cfg.get("enabled"):
            if live_on:
                n_emb = int(bool(cfg.get("weekly_enabled", 1))) + int(bool(cfg.get("monthly_enabled", 1)))
                sched_bits.append(
                    f"En vivo (**{n_emb}** embed{'s' if n_emb != 1 else ''} · actualización cada **2 min**)"
                )
                if cfg.get("weekly_enabled"):
                    sched_bits.append(f"Reinicio semanal <t:{next_week_reset_ts(now)}:R>")
                if cfg.get("monthly_enabled"):
                    sched_bits.append(f"Reinicio mensual <t:{next_month_reset_ts(now)}:R>")
            else:
                wd = int(cfg.get("weekly_day", 0)) % 7
                hr = int(cfg.get("post_hour", 10))
                if cfg.get("weekly_enabled"):
                    sched_bits.append(
                        f"Semanal **{WEEKDAYS_ES[wd]} {hr:02d}:00** (<t:{next_weekly_ts(now, wd, hr)}:R>)"
                    )
                if cfg.get("monthly_enabled"):
                    sched_bits.append(
                        f"Mensual **día 1 {hr:02d}:00** (<t:{next_monthly_ts(now, hr)}:R>)"
                    )
            ch_txt = f"<#{cid}> · Top **{cfg.get('top_n', 10)}**"
        elif cid:
            ch_txt = f"<#{cid}> · **Desactivado**"
        else:
            ch_txt = "sin configurar (pulsa **Setup**)"
        rules = extract_bump_role_rules(cfg)
        roles_bit = f" · Roles: {format_bump_roles_summary(cfg)}" if rules else ""
        lines = []
        if note:
            lines.append(f"{chk}**{note}**")
        lines.append(
            f"Panel Ranking de Bumps (**{'Semanal' if self.kind == 'weekly' else 'Mensual'}**) · Canal: {ch_txt}{roles_bit}"
        )
        if sched_bits:
            lines.append(" · ".join(sched_bits))
        lines.append(
            "`Variables:` `{servidor}` `{periodo}` `{rango}` `{total_bumps}` `{usuarios_bumps}` `{top}` `{proximo_reinicio}`"
        )
        return "\n".join(lines), embed

    async def sync_live_if_enabled(self, client) -> None:
        if client is None:
            return
        cfg = self.service.store.bump_ranking_config(self.guild_id)
        if cfg and cfg.get("enabled") and cfg.get("live_mode"):
            await sync_live_bump_ranking_guild(client, self.guild, cfg)

    async def refresh_message(self, interaction: discord.Interaction, *, note: str | None = None):
        self._sync_toggle_label()
        content, embed = self.build_preview(sample_uid=interaction.user.id, note=note)
        await interaction.response.edit_message(
            content=content,
            embed=embed,
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_guild_admin(interaction, self.service):
            return True
        await interaction.response.send_message(
            "Solo administradores del servidor pueden usar este panel.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Setup", style=discord.ButtonStyle.primary, row=0)
    async def setup_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            BumpRankingSetupModal(
                self.service,
                self.guild,
                icons=self.icons,
                parent_view=self,
                fallback_channel_id=getattr(interaction.channel, "id", None),
            )
        )

    @discord.ui.button(label="Roles", style=discord.ButtonStyle.primary, row=0)
    async def roles_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            BumpRankingRolesModal(
                self.service,
                self.guild,
                icons=self.icons,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Textos", style=discord.ButtonStyle.primary, row=0)
    async def edit_texts_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.bump_ranking_config(self.guild_id) or {}
        await interaction.response.send_modal(BumpRankingTextsModal(self, cfg))

    @discord.ui.button(label="Estilo", style=discord.ButtonStyle.secondary, row=0)
    async def edit_style_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.bump_ranking_config(self.guild_id) or {}
        await interaction.response.send_modal(BumpRankingStyleModal(self, cfg))

    @discord.ui.button(label="Vista: Mensual", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.kind = "monthly" if self.kind == "weekly" else "weekly"
        await self.refresh_message(interaction)

    @discord.ui.button(label="Publicar prueba", style=discord.ButtonStyle.success, row=1)
    async def publish_test_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.bump_ranking_config(self.guild_id) or {}
        cid = int(cfg.get("channel_id") or 0)
        target = self.guild.get_channel(cid) if cid else interaction.channel
        if target is None:
            await interaction.response.send_message(
                "No encontré el canal configurado. Pulsa **Setup** para elegir uno.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        tz_name = getattr(self.service.config, "timezone", "Europe/Madrid")
        embed, _, _, _ = build_guild_bump_ranking_embed(
            self.service.store,
            self.guild,
            kind=self.kind,
            use_current=True,
            tz_name=tz_name,
            preview=False,
            icons=self.icons,
        )
        i18n_runtime.localize_embed(_store_guild_lang(self.service.store, self.guild_id), embed)
        try:
            await target.send(embed=embed, allowed_mentions=NO_MENTIONS)
        except discord.HTTPException:
            await interaction.response.send_message(
                f"No tengo permiso para enviar embeds en {target.mention}.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.send_message(
            f"{chk}Ranking de bumps de prueba publicado en {target.mention}.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Restablecer", style=discord.ButtonStyle.danger, row=1)
    async def reset_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.service.store.bump_ranking_reset_style(self.guild_id)
        await self.refresh_message(interaction, note="Estilo del embed de bumps restablecido por defecto.")
        await self.sync_live_if_enabled(getattr(interaction, "client", None))
