"""Registro detallado de peticiones y respuestas en #logs mediante webhook (`Null Logs`)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

import discord
import httpx
from discord import app_commands

from . import i18n_runtime
from . import perms as perm_utils
from .present import ACCENT, card

log = logging.getLogger(__name__)

WEBHOOK_NAME = "Null Logs"
_DISCORD_WEBHOOK_RE = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/(\d{15,22})/([A-Za-z0-9._-]{20,120})(?:\?.*)?$",
    re.IGNORECASE,
)
_NO_MENTIONS = discord.AllowedMentions.none()


def parse_discord_webhook_url(url: str) -> tuple[int, str, str] | None:
    """Valida una URL oficial de webhook de Discord y devuelve `(webhook_id, token, canonical_url)`."""
    raw = str(url or "").strip()
    m = _DISCORD_WEBHOOK_RE.match(raw)
    if not m:
        return None
    wid = int(m.group(1))
    tok = m.group(2)
    return wid, tok, f"https://discord.com/api/webhooks/{wid}/{tok}"


def mask_webhook_url(url: str) -> str:
    parsed = parse_discord_webhook_url(url)
    if not parsed:
        return "Ninguna"
    wid, tok, _ = parsed
    return f"ID `{wid}` (`…{tok[-6:]}`)"

_GUILD_LOG_LABELS: dict[str, dict[str, str]] = {
    "es": {
        "empty": "(vacío)",
        "tone": "tono",
        "server": "Servidor",
        "channel": "Canal",
        "dm_channel": "DM privado · canal",
        "fallback_from": "Fallback desde",
        "user_field": "Usuario",
        "origin_field": "Origen",
        "model_field": "Modelo",
        "prompt_field": "Prompt",
        "tokens": "Tokens",
        "latency": "Latencia",
        "cost": "Coste",
        "free": "Gratis",
        "output_files": "Adjuntos salida",
        "sources": "Fuentes",
        "tools_apis": "Herramientas/APIs",
        "metrics_field": "Métricas",
        "preview_field": "Respuesta (vista previa)",
        "error_field": "Bloqueo / Error",
    },
    "en": {
        "empty": "(empty)",
        "tone": "tone",
        "server": "Server",
        "channel": "Channel",
        "dm_channel": "Private DM · channel",
        "fallback_from": "Fallback from",
        "user_field": "User",
        "origin_field": "Origin",
        "model_field": "Model",
        "prompt_field": "Prompt",
        "tokens": "Tokens",
        "latency": "Latency",
        "cost": "Cost",
        "free": "Free",
        "output_files": "Output attachments",
        "sources": "Sources",
        "tools_apis": "Tools/APIs",
        "metrics_field": "Metrics",
        "preview_field": "Response (preview)",
        "error_field": "Block / Error",
    },
    "fr": {
        "empty": "(vide)",
        "tone": "ton",
        "server": "Serveur",
        "channel": "Salon",
        "dm_channel": "MP privé · salon",
        "fallback_from": "Secours depuis",
        "user_field": "Utilisateur",
        "origin_field": "Origine",
        "model_field": "Modèle",
        "prompt_field": "Prompt",
        "tokens": "Jetons",
        "latency": "Latence",
        "cost": "Coût",
        "free": "Gratuit",
        "output_files": "Pièces jointes",
        "sources": "Sources",
        "tools_apis": "Outils/APIs",
        "metrics_field": "Métriques",
        "preview_field": "Réponse (aperçu)",
        "error_field": "Blocage / Erreur",
    },
    "zh": {
        "empty": "(空)",
        "tone": "语气",
        "server": "服务器",
        "channel": "频道",
        "dm_channel": "私信 · 频道",
        "fallback_from": "回退自",
        "user_field": "用户",
        "origin_field": "来源",
        "model_field": "模型",
        "prompt_field": "提示词",
        "tokens": "Tokens",
        "latency": "延迟",
        "cost": "费用",
        "free": "免费",
        "output_files": "输出附件",
        "sources": "来源数",
        "tools_apis": "工具/API",
        "metrics_field": "指标",
        "preview_field": "回复（预览）",
        "error_field": "拦截 / 错误",
    },
    "ja": {
        "empty": "(空)",
        "tone": "トーン",
        "server": "サーバー",
        "channel": "チャンネル",
        "dm_channel": "DM · チャンネル",
        "fallback_from": "フォールバック元",
        "user_field": "ユーザー",
        "origin_field": "送信元",
        "model_field": "モデル",
        "prompt_field": "プロンプト",
        "tokens": "トークン",
        "latency": "応答時間",
        "cost": "コスト",
        "free": "無料",
        "output_files": "出力ファイル",
        "sources": "参照元",
        "tools_apis": "ツール/API",
        "metrics_field": "メトリクス",
        "preview_field": "応答（プレビュー）",
        "error_field": "ブロック / エラー",
    },
    "pt": {
        "empty": "(vazio)",
        "tone": "tom",
        "server": "Servidor",
        "channel": "Canal",
        "dm_channel": "DM privada · canal",
        "fallback_from": "Fallback de",
        "user_field": "Usuário",
        "origin_field": "Origem",
        "model_field": "Modelo",
        "prompt_field": "Prompt",
        "tokens": "Tokens",
        "latency": "Latência",
        "cost": "Custo",
        "free": "Grátis",
        "output_files": "Anexos de saída",
        "sources": "Fontes",
        "tools_apis": "Ferramentas/APIs",
        "metrics_field": "Métricas",
        "preview_field": "Resposta (prévia)",
        "error_field": "Bloqueio / Erro",
    },
    "de": {
        "empty": "(leer)",
        "tone": "Ton",
        "server": "Server",
        "channel": "Kanal",
        "dm_channel": "Private DM · Kanal",
        "fallback_from": "Fallback von",
        "user_field": "Benutzer",
        "origin_field": "Herkunft",
        "model_field": "Modell",
        "prompt_field": "Prompt",
        "tokens": "Tokens",
        "latency": "Latenz",
        "cost": "Kosten",
        "free": "Kostenlos",
        "output_files": "Ausgabe-Anhänge",
        "sources": "Quellen",
        "tools_apis": "Tools/APIs",
        "metrics_field": "Metriken",
        "preview_field": "Antwort (Vorschau)",
        "error_field": "Sperre / Fehler",
    },
}


def _guild_lang(store, guild_id) -> str:
    if store is None or not guild_id:
        return "es"
    fn = getattr(store, "guild_language", None)
    if callable(fn):
        try:
            return i18n_runtime.normalize_lang(fn(int(guild_id)))
        except Exception:
            return "es"
    return "es"


def _safe_block(text: str, limit: int = 900, *, empty_label: str = "(vacío)") -> str:
    clean = str(text or "").replace("```", "`\u200b``").strip()
    if len(clean) > limit:
        clean = clean[: limit - 1] + "…"
    return f"```{clean or empty_label}```"


def _build_embed(meta: dict, *, for_guild: bool = False, lang: str = "es") -> dict:
    code = i18n_runtime.normalize_lang(lang) if for_guild else "es"
    lb = _GUILD_LOG_LABELS.get(code, _GUILD_LOG_LABELS["es"])
    kind = str(meta.get("kind") or "request")
    uid = meta.get("uid")
    name = meta.get("name") or "-"
    display_name = meta.get("display_name") or ""
    rank = meta.get("rank") or ""
    tone = meta.get("tone") or ""
    guild_id = meta.get("guild_id")
    guild_name = meta.get("guild_name") or ""
    channel_id = meta.get("channel_id")
    channel_name = meta.get("channel_name") or ""
    model = meta.get("model") or "-"
    fallback_from = meta.get("fallback_from") or ""
    images = int(meta.get("images") or 0)
    banned = False if for_guild else meta.get("banned")
    abl_banned = False if for_guild else meta.get("abliterated_banned")
    prompt = meta.get("prompt") or ""

    user_bits = [f"<@{uid}> (`{uid}` · `@{name}`)"]
    if display_name and display_name != name:
        user_bits[0] += f" · {display_name}"
    meta_tags = []
    if rank:
        meta_tags.append(f"**{rank}**")
    if tone:
        meta_tags.append(f"{lb['tone']} `{tone}`")
    if images > 0:
        meta_tags.append(f"`{images}` img")
    if banned:
        meta_tags.append(f"**BANEADO:** {banned}")
    if abl_banned:
        meta_tags.append(f"**SIN ABLITERATED:** {abl_banned}")
    if meta_tags:
        user_bits.append(" · ".join(meta_tags))

    if guild_id:
        srv_part = f"**{guild_name}** (`{guild_id}`)" if guild_name else f"`{guild_id}`"
        ch_part = (
            f"<#{channel_id}> (`#{channel_name}` · `{channel_id}`)"
            if channel_id and channel_name
            else (f"<#{channel_id}> (`{channel_id}`)" if channel_id else "-")
        )
        origin_val = f"{lb['server']}: {srv_part}\n{lb['channel']}: {ch_part}"
    else:
        origin_val = f"{lb['dm_channel']} `{channel_id or '-'}`"

    model_val = f"`{model}`"
    if fallback_from:
        model_val += f"\n{lb['fallback_from']} `{fallback_from}`"

    fields = [
        {"name": lb["user_field"], "value": "\n".join(user_bits)[:1024], "inline": False},
        {"name": lb["origin_field"], "value": origin_val[:1024], "inline": True},
        {"name": lb["model_field"], "value": model_val[:1024], "inline": True},
        {"name": lb["prompt_field"], "value": _safe_block(prompt, 900, empty_label=lb["empty"])[:1024], "inline": False},
    ]

    if meta.get("usage_done"):
        p_tok = int(meta.get("prompt_tokens") or 0)
        c_tok = int(meta.get("completion_tokens") or 0)
        t_tok = int(meta.get("total_tokens") or (p_tok + c_tok))
        secs = meta.get("seconds")
        cost = meta.get("cost_usd")
        notes = meta.get("notes") or []
        files_n = int(meta.get("files_count") or 0)
        sources_n = int(meta.get("sources_count") or 0)

        m_lines = [f"{lb['tokens']}: `{t_tok:,}` (`{p_tok:,}` in · `{c_tok:,}` out)"]
        perf_bits = []
        if secs is not None:
            perf_bits.append(f"{lb['latency']}: `{float(secs):.1f}s`")
        if cost is not None and not for_guild:
            perf_bits.append(
                f"{lb['cost']}: `{lb['free']}`" if float(cost) <= 0 else f"{lb['cost']}: `${float(cost):.5f}`"
            )
        if files_n > 0:
            perf_bits.append(f"{lb['output_files']}: `{files_n}`")
        if sources_n > 0:
            perf_bits.append(f"{lb['sources']}: `{sources_n}`")
        if perf_bits:
            m_lines.append(" · ".join(perf_bits))
        if notes:
            m_lines.append(f"{lb['tools_apis']}: " + " · ".join(str(n) for n in notes[:10]))
        fields.append({"name": lb["metrics_field"], "value": "\n".join(m_lines)[:1024], "inline": False})

        preview = (meta.get("answer_preview") or "").strip()
        if preview:
            fields.append(
                {
                    "name": lb["preview_field"],
                    "value": _safe_block(preview, 450, empty_label=lb["empty"])[:1024],
                    "inline": False,
                }
            )

    if meta.get("error"):
        fields.append(
            {
                "name": lb["error_field"],
                "value": _safe_block(str(meta["error"]), 450, empty_label=lb["empty"])[:1024],
                "inline": False,
            }
        )

    return {
        "author": {"name": f"{WEBHOOK_NAME} · {kind}"},
        "color": int(ACCENT),
        "fields": fields,
        "timestamp": meta.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        "footer": {"text": f"uid={uid} · guild={guild_id or 'DM'}"},
    }


def context_meta(service, user, guild, channel, *, model_override=None, images=0) -> dict:
    """Extrae metadatos enriquecidos del usuario, servidor, canal y modelo seleccionado."""
    uid = getattr(user, "id", 0)
    gid = getattr(guild, "id", None)
    u = service.store.user(uid) if getattr(service, "store", None) else {}
    if service.config.is_admin(uid):
        rank = "[ADMIN]"
    elif hasattr(service, "effective_tier"):
        _, rank = service.effective_tier(uid, guild_id=gid)
    elif service.is_premium(uid):
        rank = "[PREMIUM]"
    else:
        rank = "[FREEMIUM]"
    model_name = model_override
    tone = u.get("tone") or "serio"
    try:
        try:
            m, _ = service.selected(uid, override=model_override, guild_id=gid)
        except TypeError:
            m, _ = service.selected(uid, override=model_override)
        model_name = m.display_name() if hasattr(m, "display_name") else getattr(m, "label", m.key)
        try:
            tone = service.effective_tone(uid, m, guild_id=gid)
        except TypeError:
            tone = service.effective_tone(uid, m)
    except Exception:
        if not model_name and u.get("model_id"):
            model_name = u.get("model_id")
    return {
        "display_name": getattr(user, "display_name", None) or getattr(user, "global_name", None),
        "guild_name": getattr(guild, "name", None),
        "channel_name": getattr(channel, "name", None),
        "model": model_name,
        "rank": rank,
        "tone": tone,
        "images": int(images or 0),
        "banned": u.get("ban_reason") or True if u.get("banned") else False,
        "abliterated_banned": u.get("abliterated_ban_reason") or True if u.get("abliterated_banned") else False,
    }


def answer_usage_meta(answer) -> dict:
    """Extrae métricas detalladas de un `Answer` para `webhook.add_usage`."""
    m = getattr(answer, "model", None)
    model_name = None
    cost_usd = None
    if m is not None:
        model_name = m.display_name() if hasattr(m, "display_name") else getattr(m, "label", getattr(m, "key", None))
        if getattr(m, "zero_cost", False):
            cost_usd = 0.0
        elif hasattr(m, "cost"):
            try:
                cost_usd = float(m.cost(answer.prompt_tokens, answer.completion_tokens))
            except Exception:
                cost_usd = None
        else:
            try:
                pin = float(getattr(m, "input_price", 0) or 0)
                pout = float(getattr(m, "output_price", 0) or 0)
                cost_usd = (answer.prompt_tokens * pin + answer.completion_tokens * pout) / 1_000_000.0
            except Exception:
                cost_usd = None
    return {
        "model": model_name,
        "seconds": getattr(answer, "seconds", None),
        "notes": list(getattr(answer, "notes", None) or []),
        "answer_preview": getattr(answer, "text", None),
        "cost_usd": cost_usd,
        "fallback_from": getattr(answer, "fallback_from", None),
        "files_count": len(getattr(answer, "files", None) or []),
        "sources_count": len(getattr(answer, "sources", None) or []),
    }


def _guild_webhook_url(store, guild_id) -> str | None:
    """Devuelve la URL del webhook de `/logs` del servidor si está configurado y activo."""
    if store is None or not guild_id:
        return None
    getter = getattr(store, "guild_log_get", None)
    if not callable(getter):
        return None
    cfg = getter(guild_id)
    if not cfg or not cfg.get("enabled"):
        return None
    wid = int(cfg.get("webhook_id") or 0)
    wtok = str(cfg.get("webhook_token") or "").strip()
    if not wid or not wtok:
        return None
    return f"https://discord.com/api/v10/webhooks/{wid}/{wtok}"


async def notify(
    config,
    *,
    uid,
    name,
    guild_id,
    channel_id,
    kind,
    prompt,
    model=None,
    banned=False,
    abliterated_banned=False,
    display_name=None,
    guild_name=None,
    channel_name=None,
    rank=None,
    tone=None,
    images=0,
    store=None,
    owner_log: bool = True,
):
    """Manda el registro detallado del prompt al #logs del dueño y (si existe) al `/logs` del servidor."""
    owner_url = config.log_webhook if (owner_log and config is not None) else None
    guild_url = _guild_webhook_url(store, guild_id)
    if not owner_url and not guild_url:
        return None
    meta = {
        "uid": uid,
        "name": name,
        "display_name": display_name,
        "guild_id": guild_id,
        "guild_name": guild_name,
        "channel_id": channel_id,
        "channel_name": channel_name,
        "kind": kind,
        "prompt": prompt,
        "model": model,
        "banned": banned,
        "abliterated_banned": abliterated_banned,
        "rank": rank,
        "tone": tone,
        "images": images,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    owner_msg_id = None
    guild_msg_id = None
    guild_lang = _guild_lang(store, guild_id) if guild_url else "es"
    async with httpx.AsyncClient(timeout=10) as client:
        if owner_url:
            embed = _build_embed(meta, for_guild=False)
            try:
                response = await client.post(
                    owner_url,
                    params={"wait": "true"},
                    json={
                        "username": WEBHOOK_NAME,
                        "embeds": [embed],
                        "allowed_mentions": {"parse": []},
                    },
                )
                data = response.json()
                owner_msg_id = data.get("id")
            except (httpx.HTTPError, ValueError):
                log.debug("webhook_failed")
        if guild_url:
            g_embed = _build_embed(meta, for_guild=True, lang=guild_lang)
            try:
                response = await client.post(
                    guild_url,
                    params={"wait": "true"},
                    json={
                        "username": WEBHOOK_NAME,
                        "embeds": [g_embed],
                        "allowed_mentions": {"parse": []},
                    },
                )
                data = response.json()
                guild_msg_id = data.get("id")
            except (httpx.HTTPError, ValueError):
                log.debug("guild_webhook_failed guild=%s", guild_id)
    if not owner_msg_id and not guild_msg_id:
        return None
    handle: dict = {"url": owner_url, "id": owner_msg_id, "meta": meta}
    if guild_url and guild_msg_id:
        handle["guild_target"] = {"url": guild_url, "id": guild_msg_id, "lang": guild_lang}
    return handle


async def _patch_targets(handle: dict, meta: dict, *, log_tag: str) -> None:
    targets: list[tuple[str, str, bool, str]] = []
    if handle.get("url") and handle.get("id"):
        targets.append((handle["url"], handle["id"], False, "es"))
    gt = handle.get("guild_target")
    if isinstance(gt, dict) and gt.get("url") and gt.get("id"):
        targets.append((gt["url"], gt["id"], True, str(gt.get("lang") or "es")))
    if not targets:
        return
    async with httpx.AsyncClient(timeout=10) as client:
        for url, mid, for_guild, lang in targets:
            embed = _build_embed(meta, for_guild=for_guild, lang=lang)
            try:
                await client.patch(
                    f"{url}/messages/{mid}",
                    json={"embeds": [embed], "allowed_mentions": {"parse": []}},
                )
            except (httpx.HTTPError, ValueError):
                log.debug(log_tag)


async def add_usage(
    handle,
    prompt_tokens,
    completion_tokens,
    total=None,
    *,
    model=None,
    seconds=None,
    notes=None,
    answer_preview=None,
    cost_usd=None,
    fallback_from=None,
    files_count=0,
    sources_count=0,
):
    """Edita el mensaje en #logs añadiendo tokens, latencia, coste, APIs usadas y vista previa de respuesta."""
    if not handle or (not handle.get("id") and not handle.get("guild_target")):
        return
    meta = dict(handle.get("meta") or {})
    meta["usage_done"] = True
    meta["prompt_tokens"] = int(prompt_tokens or 0)
    meta["completion_tokens"] = int(completion_tokens or 0)
    meta["total_tokens"] = int(total if total is not None else meta["prompt_tokens"] + meta["completion_tokens"])
    if model:
        meta["model"] = model
    if seconds is not None:
        meta["seconds"] = seconds
    if notes:
        meta["notes"] = list(notes)
    if answer_preview:
        meta["answer_preview"] = str(answer_preview)
    if cost_usd is not None:
        meta["cost_usd"] = cost_usd
    if fallback_from:
        meta["fallback_from"] = fallback_from
    meta["files_count"] = int(files_count or 0)
    meta["sources_count"] = int(sources_count or 0)
    handle["meta"] = meta
    await _patch_targets(handle, meta, log_tag="webhook_usage_failed")


async def add_error(handle, error):
    """Edita el mensaje en #logs registrando un bloqueo, baneo o error de proveedor."""
    if not handle or (not handle.get("id") and not handle.get("guild_target")):
        return
    meta = dict(handle.get("meta") or {})
    meta["error"] = str(error or "Error desconocido")
    handle["meta"] = meta
    await _patch_targets(handle, meta, log_tag="webhook_error_failed")


async def report_onion_audit(
    config,
    *,
    uid: int,
    username: str,
    guild_id: int | None,
    guild_name: str | None,
    channel_id: int | None,
    channel_name: str | None,
    url: str,
    browser: str,
    verdict: str,
    blocked: bool,
    severe: bool = False,
    category: str = "",
    detail: str = "",
    scores_summary: str = "",
) -> bool:
    """Envía al canal privado del dueño (`Null Logs`) un registro auditable de toda captura `.onion`.

    Nunca adjunta la imagen bloqueada; incluye metadatos completos para revisión o denuncia
    ante Discord Trust & Safety / autoridades competentes si se detectó contenido ilegal.
    """
    owner_url = getattr(config, "log_webhook", "") or ""
    if not owner_url:
        return False

    color = 0xDC2626 if blocked else ACCENT
    title = (
        "🚨 ALERTA .ONION · CONTENIDO ILEGAL / BLOQUEADO"
        if severe
        else ("⚠️ .ONION BLOQUEADO POR MODERACIÓN IA" if blocked else "🧅 Auditoría .onion · APROBADA")
    )
    where = (
        f"Servidor: {guild_name or guild_id} (`{guild_id}`)\nCanal: #{channel_name or channel_id} (`{channel_id}`)"
        if guild_id
        else f"DM privado · canal `{channel_id}`"
    )
    fields = [
        {"name": "Usuario", "value": f"`{username}` (`{uid}`)", "inline": True},
        {"name": "Navegador / Veredicto", "value": f"`{browser}` · **{verdict}**", "inline": True},
        {"name": "Origen", "value": where, "inline": False},
        {"name": "URL .onion (no clicable)", "value": f"```{str(url)[:900]}```", "inline": False},
    ]
    if category or detail:
        fields.append(
            {
                "name": "Motivo / Categoría",
                "value": f"**{category or 'N/A'}**\n{str(detail or '')[:800]}".strip(),
                "inline": False,
            }
        )
    if scores_summary:
        fields.append({"name": "Puntuaciones IA", "value": f"`{scores_summary[:900]}`", "inline": False})
    if blocked:
        fields.append(
            {
                "name": "Acción tomada",
                "value": (
                    "Captura descartada en RAM (0 bytes escritos en disco, nunca enviada a Discord). "
                    + (
                        "Usuario baneado automáticamente por categoría crítica. Revisar para reporte a Discord / autoridades."
                        if severe
                        else "Bloqueada para el usuario y registrada para revisión."
                    )
                ),
                "inline": False,
            }
        )

    embed = {
        "title": title,
        "color": color,
        "fields": fields,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "Null · Auditoría de seguridad Tor/.onion"},
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(
                owner_url,
                json={"username": WEBHOOK_NAME, "embeds": [embed], "allowed_mentions": {"parse": []}},
            )
            return r.status_code < 300
    except httpx.HTTPError:
        log.warning("onion_audit_webhook_failed uid=%s", uid)
        return False


# ---------------------------------------------------------------------------
# Utilidad de servidor: `/webhook create`, `/webhook list`, `/webhook delete`
# ---------------------------------------------------------------------------


def _can_manage_webhooks(interaction: discord.Interaction, config: Any) -> bool:
    uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
    if config.is_admin(uid):
        return True
    perms = getattr(interaction.user, "guild_permissions", None)
    return bool(getattr(perms, "administrator", False) or getattr(perms, "manage_webhooks", False))


class WebhookCreateModal(discord.ui.Modal, title="Crear Webhook"):
    """Popup de setup para crear una webhook con nombre, canal enlazado e imagen subida."""

    def __init__(self, client: Any, guild: discord.Guild, *, default_channel_id: int = 0) -> None:
        super().__init__(title="Crear Webhook")
        self.client = client
        self.guild = guild
        self.guild_id = int(guild.id)

        self.name_input = discord.ui.TextInput(
            placeholder="Ej. PepeBot, El Admin, Null Mimic…",
            min_length=1,
            max_length=80,
            required=True,
        )
        self.add_item(
            discord.ui.Label(
                text="Nombre de la webhook",
                description="Nombre con el que aparecerán los mensajes enviados por esta webhook",
                component=self.name_input,
            )
        )

        ch_defaults = []
        if default_channel_id and guild:
            ch = guild.get_channel(int(default_channel_id))
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) in (
                discord.ChannelType.text,
                discord.ChannelType.news,
            ):
                ch_defaults = [discord.Object(id=int(default_channel_id))]
        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            placeholder="Elige el canal enlazado",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )
        self.add_item(
            discord.ui.Label(
                text="Canal enlazado",
                description="Canal de texto donde vivirá y enviará mensajes la webhook",
                component=self.channel_select,
            )
        )

        self.avatar_upload = discord.ui.FileUpload(required=False, max_values=1)
        self.add_item(
            discord.ui.Label(
                text="Imagen / foto de perfil (opcional)",
                description="Sube PNG, JPG, WEBP o GIF (máx. 8 MB)",
                component=self.avatar_upload,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _can_manage_webhooks(interaction, self.client.service.config):
            req = perm_utils.format_perms(["manage_webhooks"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para crear webhooks.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        name = str(self.name_input.value or "").strip()[:80]
        if not name or any(bad in name.lower() for bad in ("discord", "clyde")):
            await interaction.response.send_message(
                "Ese nombre no está permitido por Discord (evita palabras reservadas como `Discord` o `Clyde`).",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        selected = list(getattr(self.channel_select, "values", ()) or ())
        if not selected:
            await interaction.response.send_message(
                "Debes elegir un canal de texto para enlazar la webhook.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        ch_id = int(getattr(selected[0], "id", 0) or 0)
        target_ch = self.guild.get_channel(ch_id) if callable(getattr(self.guild, "get_channel", None)) else selected[0]
        if target_ch is None or not callable(getattr(target_ch, "create_webhook", None)):
            await interaction.response.send_message(
                "No pude acceder al canal seleccionado. Asegúrate de que sea un canal de texto válido.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        # Comprueba permiso `Gestionar webhooks` del bot en el canal destino
        me = getattr(self.guild, "me", None)
        if me is not None and callable(getattr(target_ch, "permissions_for", None)):
            ch_perms = target_ch.permissions_for(me)
            if not getattr(ch_perms, "administrator", False) and not getattr(ch_perms, "manage_webhooks", False):
                req = perm_utils.format_perms(["manage_webhooks"], lang="es")
                await interaction.response.send_message(
                    f"No tengo permisos suficientes en <#{ch_id}> para crear la webhook.\n"
                    f"Permiso faltante del bot: {req}.",
                    ephemeral=True,
                    allowed_mentions=_NO_MENTIONS,
                )
                return

        await interaction.response.defer(ephemeral=True, thinking=True)

        avatar_bytes: bytes | None = None
        uploaded = list(getattr(self.avatar_upload, "values", ()) or ())
        if uploaded:
            att = uploaded[0]
            ct = str(getattr(att, "content_type", "") or "").lower()
            size = int(getattr(att, "size", 0) or 0)
            if size > 8 * 1024 * 1024:
                await interaction.edit_original_response(
                    content="La imagen supera el límite de `8 MB`.",
                    allowed_mentions=_NO_MENTIONS,
                )
                return
            if ct and not ct.startswith("image/"):
                await interaction.edit_original_response(
                    content="El archivo subido debe ser una imagen (`PNG`, `JPG`, `WEBP` o `GIF`).",
                    allowed_mentions=_NO_MENTIONS,
                )
                return
            try:
                avatar_bytes = await att.read()
            except Exception:
                await interaction.edit_original_response(
                    content="No pude leer la imagen subida. Inténtalo de nuevo.",
                    allowed_mentions=_NO_MENTIONS,
                )
                return

        try:
            kwargs: dict[str, Any] = {
                "name": name,
                "reason": f"Creada por {getattr(interaction.user, 'name', interaction.user.id)} con /webhook create",
            }
            if avatar_bytes is not None:
                kwargs["avatar"] = avatar_bytes
            wh = await target_ch.create_webhook(**kwargs)
        except discord.Forbidden:
            req = perm_utils.format_perms(["manage_webhooks"], lang="es")
            await interaction.edit_original_response(
                content=f"Discord rechazó la creación: falta el permiso {req} en <#{ch_id}>.",
                allowed_mentions=_NO_MENTIONS,
            )
            return
        except discord.HTTPException as exc:
            await interaction.edit_original_response(
                content=f"No pude crear la webhook en Discord ({exc.status}). Comprueba el límite de webhooks del canal (máx. 15).",
                allowed_mentions=_NO_MENTIONS,
            )
            return

        wh_id = int(wh.id)
        wh_tok = str(wh.token or "")
        wh_url = f"https://discord.com/api/webhooks/{wh_id}/{wh_tok}"
        av_url = str(getattr(getattr(wh, "display_avatar", None), "url", "") or "")
        self.client.service.store.guild_webhook_save(
            self.guild_id,
            ch_id,
            wh_id,
            wh_tok,
            name,
            avatar_url=av_url,
            created_by=int(interaction.user.id),
        )

        desc = (
            f"**Nombre:** `{name}`\n"
            f"**Canal enlazado:** <#{ch_id}>\n"
            f"**ID:** `{wh_id}`\n\n"
            f"**Enlace del webhook** *(privado — no lo compartas en público)*:\n"
            f"```{wh_url}```\n"
            "Pégalo en `/mimic config webhook:<url>` o `.mmc conf webhook=<url>` para que `/mimic` responda con este nombre y foto."
        )
        em = card("Webhook creada y guardada", desc, color=ACCENT)
        if av_url:
            em.set_thumbnail(url=av_url)
        await interaction.edit_original_response(
            content=None,
            embed=em,
            allowed_mentions=_NO_MENTIONS,
        )


def register_webhook_commands(client: Any) -> None:
    """Registra el grupo de utilidad `/webhook` (`create`, `list`, `delete`) en `client.tree`."""
    wh_group = app_commands.Group(
        name="webhook",
        description="Utilidad para crear, listar y borrar webhooks del servidor con nombre y foto propios.",
        guild_only=True,
    )

    @wh_group.command(
        name="create",
        description="Abre el popup para crear una webhook con nombre, canal e imagen subida y obtener su enlace.",
    )
    async def webhook_create_cmd(interaction: discord.Interaction) -> None:
        gid = getattr(interaction, "guild_id", None)
        guild = getattr(interaction, "guild", None)
        if not gid or guild is None:
            await interaction.response.send_message(
                "Este comando solo funciona dentro de un servidor.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        if not _can_manage_webhooks(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_webhooks"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para crear webhooks.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        cur_cid = int(getattr(getattr(interaction, "channel", None), "id", 0) or 0)
        modal = WebhookCreateModal(client, guild, default_channel_id=cur_cid)
        await interaction.response.send_modal(modal)

    @wh_group.command(
        name="list",
        description="Muestra las webhooks creadas y guardadas en este servidor (solo visible para ti).",
    )
    async def webhook_list_cmd(interaction: discord.Interaction) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=_NO_MENTIONS)
            return
        if not _can_manage_webhooks(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_webhooks"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para ver las webhooks guardadas.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        rows = client.service.store.guild_webhooks_list(int(gid), limit=15)
        if not rows:
            await interaction.response.send_message(
                "No hay webhooks guardadas en este servidor todavía. Crea una con `/webhook create`.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        lines = []
        for r in rows:
            url = f"https://discord.com/api/webhooks/{r['webhook_id']}/{r['webhook_token']}"
            lines.append(
                f"• **{r['name']}** · <#{r['channel_id']}> · ID `{r['webhook_id']}`\n  `{url}`"
            )
        await interaction.response.send_message(
            embed=card(f"Webhooks del servidor ({len(rows)})", "\n".join(lines)[:3900], color=ACCENT),
            ephemeral=True,
            allowed_mentions=_NO_MENTIONS,
        )

    @wh_group.command(
        name="delete",
        description="Elimina una webhook guardada del servidor (por su ID).",
    )
    @app_commands.describe(webhook_id="ID numérico de la webhook (consulta `/webhook list`)")
    async def webhook_delete_cmd(interaction: discord.Interaction, webhook_id: str) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message("Solo disponible en servidores.", ephemeral=True, allowed_mentions=_NO_MENTIONS)
            return
        if not _can_manage_webhooks(interaction, client.service.config):
            req = perm_utils.format_perms(["manage_webhooks"], lang="es")
            await interaction.response.send_message(
                f"Necesitas permiso de {req} para borrar webhooks.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        raw_id = re.sub(r"\D+", "", str(webhook_id or ""))
        if not raw_id:
            await interaction.response.send_message("Indica un ID numérico válido.", ephemeral=True, allowed_mentions=_NO_MENTIONS)
            return
        wid = int(raw_id)
        row = client.service.store.guild_webhook_get(int(gid), wid)
        if row is None:
            await interaction.response.send_message(
                f"No encontré ninguna webhook guardada con ID `{wid}` en este servidor.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        wh_url = f"https://discord.com/api/webhooks/{row['webhook_id']}/{row['webhook_token']}"
        try:
            wh = discord.Webhook.from_url(wh_url, client=client)
            await wh.delete(reason=f"Eliminada por {interaction.user} con /webhook delete")
        except Exception:
            pass
        client.service.store.guild_webhook_delete(int(gid), wid)
        # Si estaba vinculada a `/mimic`, la desvincula automáticamente
        m_cfg = client.service.store.mimic_config(int(gid))
        if m_cfg.get("webhook_url") and str(wid) in m_cfg["webhook_url"]:
            client.service.store.mimic_set_config(int(gid), webhook_url="")
        await interaction.edit_original_response(
            content=f"Webhook **{row['name']}** (`{wid}`) eliminada del servidor y de la base de datos.",
            allowed_mentions=_NO_MENTIONS,
        )

    client.tree.add_command(wh_group)
