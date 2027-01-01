"""Null v2.3.5: /roleplay (contexto global + memoria personal) y /bienvenida con IA gratis vía webhooks."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from decimal import Decimal

import discord
import httpx

from . import audio, prompts, webhook
from .db import NANO, Denied
from .llm import strip_tool_markup
from .models import BASES
from .present import ACCENT, card, format_for_discord
from .ranking import is_guild_admin, parse_media_url

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
MAX_RP_CHANNELS_PER_GUILD = 5
RP_USER_COOLDOWN_S = 2.5
RP_GLOBAL_SUMMARY_INTERVAL = 18
RP_PERSONAL_SUMMARY_INTERVAL = 5

_CHANNEL_LOCKS: dict[int, asyncio.Lock] = {}
_USER_COOLDOWNS: dict[tuple[int, int], float] = {}
_BG_TASKS: set[asyncio.Task] = set()

_MENTION_SANITIZE_RE = re.compile(r"@(everyone|here)|<@&\d+>")
_OOC_PREFIXES = ("//", "((", "(ooc", "[ooc")


_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def _clean_reply(text: str) -> str:
    s = _THINK_RE.sub("", str(text or ""))
    if "</think>" in s:
        s = s.rsplit("</think>", 1)[-1]
    return strip_tool_markup(s).strip()


def _sanitize_pings(text: str, *, allow_user_id: int | None = None) -> str:
    """Elimina @everyone, @here y menciones de roles; opcionalmente protege menciones no autorizadas."""
    out = _MENTION_SANITIZE_RE.sub(lambda m: "`@" + m.group(1) + "`" if m.group(1) else "`@rol`", text or "")
    if allow_user_id is not None:
        return out
    return out


def is_ooc_message(content: str) -> bool:
    """True si el usuario escribe fuera de rol (`//`, `((`, `(ooc`, `[ooc`)."""
    low = str(content or "").lstrip().lower()
    return any(low.startswith(p) for p in _OOC_PREFIXES)


def _channel_lock(channel_id: int) -> asyncio.Lock:
    cid = int(channel_id)
    lock = _CHANNEL_LOCKS.get(cid)
    if lock is None:
        lock = asyncio.Lock()
        _CHANNEL_LOCKS[cid] = lock
    return lock


def _spawn_bg(coro) -> None:
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:
        return
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


# ---------------------------------------------------------------------------
# Motor LLM 100% gratis ($0, sin gastar cuota /ask ni presupuesto de pago)
# ---------------------------------------------------------------------------


def _free_model_candidates(service) -> list:
    """Orden de prioridad de modelos gratuitos para /roleplay y /bienvenida ($0)."""
    preferred_keys = (
        "nv/nvidia/nemotron-3.5-super-vl-120b-a12b",
        "or/nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemini-3.5-flash",
    )
    out = []
    seen = set()
    for key in preferred_keys:
        m = service.catalog.get(key)
        if m is not None and m.zero_cost and service.config.key_for(m.provider):
            out.append(m)
            seen.add(m.key)
    for m in service.catalog.models.values():
        if m.key not in seen and m.zero_cost and service.config.key_for(m.provider):
            if not m.is_expired(tz_name=service.config.timezone):
                out.append(m)
                seen.add(m.key)
    return out


def _has_paid_rp_tier(service, uid: int, guild_id: int | None = None) -> bool:
    u = int(uid or 0)
    if not u:
        return False
    if hasattr(service, "is_paid"):
        return bool(service.is_paid(u, guild_id=guild_id))
    return bool(service.is_premium(u))


def _effective_rp_tier(service, uid: int, guild_id: int | None = None) -> tuple[str, str]:
    u = int(uid or 0)
    if u and hasattr(service, "effective_tier"):
        return service.effective_tier(u, guild_id=guild_id)
    prem = bool(u and service.is_premium(u))
    return ("premium", "[PREMIUM]") if prem else ("freemium", "[FREEMIUM]")


def roleplay_model_choices(service, user_id: int, guild_id: int | None = None) -> list:
    """Modelos seleccionables en `/roleplay setup`.

    - `[FREEMIUM]`: solo modelos gratuitos (`zero_cost`).
    - `[BASIC]`/`[PRO]`+: gratis + modelos de pago (p. ej. DeepSeek V4.1 Flash) + Abliterated/NSFW
      (salvo si el usuario está baneado de modelos abliterated).
    """
    is_paid = _has_paid_rp_tier(service, int(user_id), guild_id=guild_id)
    u = service.store.user(int(user_id)) if getattr(service, "store", None) else {}
    abl_banned = bool(u.get("abliterated_banned"))
    allowed = service.catalog.allowed(premium=is_paid)
    out = []
    for m in allowed:
        if not service.config.key_for(m.provider):
            continue
        if not is_paid and not m.zero_cost:
            continue
        if m.uncensored and (not is_paid or abl_banned):
            continue
        out.append(m)
    if not out:
        out = _free_model_candidates(service)
    # Orden: gratis primero (rápido primero), luego de pago, luego abliterated
    def _sort_key(m):
        tier = 0 if m.zero_cost else (2 if m.uncensored else 1)
        pref = 0 if m.key == "nv/nvidia/nemotron-3.5-super-vl-120b-a12b" else 1
        return (tier, pref, m.label.lower())

    return sorted(out, key=_sort_key)[:25]


def resolve_roleplay_model(service, cfg: dict | None) -> tuple[object | None, bool]:
    """Resuelve el modelo efectivo de un canal de roleplay y si el modo `[UNCENSORED]`/NSFW está activo."""
    free_list = _free_model_candidates(service)
    default_free = free_list[0] if free_list else None
    if not cfg:
        return default_free, False
    key = str(cfg.get("model_key") or "").strip()
    if not key:
        return default_free, False
    m = service.catalog.get(key)
    if m is None or not service.config.key_for(m.provider):
        return default_free, False
    if m.zero_cost and not m.uncensored:
        return m, False
    creator_uid = int(cfg.get("created_by") or 0)
    rp_gid = int(cfg.get("guild_id") or 0) or None
    if not _has_paid_rp_tier(service, creator_uid, guild_id=rp_gid):
        return default_free, False
    u = service.store.user(creator_uid)
    if m.uncensored and u.get("abliterated_banned"):
        return default_free, False
    allow_unc = getattr(service, "is_uncensored_allowed", None)
    if m.uncensored and rp_gid and callable(allow_unc) and not allow_unc(rp_gid):
        return default_free, False
    # Protege el presupuesto mensual para modelos de pago
    if not m.zero_cost:
        try:
            spent = service.store.month_spend()
            budget_usd = Decimal(service.store.budget) / NANO
            if spent >= budget_usd:
                return default_free, False
        except Exception:
            pass
    return m, bool(m.uncensored)


def _model_badge(model) -> str:
    if model is None:
        return "Gratis ($0)"
    if model.uncensored:
        return f"{model.display_name()} · NSFW / Sin censura [PREMIUM]"
    if model.zero_cost:
        return f"{model.display_name()} · Gratis ($0)"
    return f"{model.display_name()} · [PREMIUM]"


def _emergency_fallback_candidates(service, *, uncensored: bool = False) -> list:
    """Modelos ultra-baratos de respaldo cuando los endpoints gratuitos ($0) caen (404/503/timeout)."""
    try:
        if getattr(service, "store", None):
            spent = service.store.month_spend()
            budget_usd = Decimal(service.store.budget) / NANO
            if spent >= budget_usd:
                return []
    except Exception:
        pass
    keys = (
        (
            "abl/qwen4-35b-abliterated",
            "abl/deepseek-v4.1-flash-1214",
            "or/meta/muse-ember-1.1",
        )
        if uncensored
        else (
            "abl/deepseek-v4.1-flash-1214",
            "or/meta/muse-ember-1.1",
        )
    )
    out = []
    for k in keys:
        m = service.catalog.get(k)
        if m is not None and service.config.key_for(m.provider):
            out.append(m)
    return out


async def _call_chat_model(
    service,
    http_client,
    model,
    messages: list[dict],
    *,
    max_output: int = 380,
    temperature: float = 0.75,
    timeout: float = 25.0,
    auto_continue: bool = False,
) -> tuple[str, dict]:
    """Llamada OpenAI-compatible para cualquier modelo del catálogo (gratis o pago/abliterated)."""
    api_key = service.config.key_for(model.provider)
    if not api_key:
        raise RuntimeError(f"Sin clave API para {model.provider}")
    url = BASES[model.provider] + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if model.provider == "or":
        headers["HTTP-Referer"] = "https://github.com/null"
        headers["X-Title"] = "Null"

    min_floor = 2000 if auto_continue else 1200
    out_tokens = (
        max(max_output, min_floor)
        if model.provider in ("nv", "or", "abl", "google")
        else max_output
    )

    def _build_payload(req_msgs: list[dict], tok_limit: int) -> dict:
        p: dict = {
            "model": model.id,
            "messages": req_msgs,
            model.max_field: min(tok_limit, model.max_output),
            "temperature": temperature,
            "stream": False,
        }
        if model.provider == "nv":
            p["reasoning_effort"] = "low"
        elif model.provider == "or":
            eff = "minimal" if "minimal" in (model.reasoning_efforts or ()) else "low"
            p["reasoning"] = {"effort": eff, "exclude": True}
        elif model.provider == "abl":
            efforts = model.reasoning_efforts or ()
            if "off" in efforts:
                p["reasoning_effort"] = "off"
            elif model.reasoning:
                p["reasoning_effort"] = model.reasoning
        return p

    resp = await asyncio.wait_for(
        http_client.post(url, json=_build_payload(messages, out_tokens), headers=headers),
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"{model.key} HTTP {resp.status_code}")
    data = resp.json()
    choice0 = (data.get("choices") or [{}])[0] or {}
    msg = choice0.get("message") or {}
    finish_reason = str(choice0.get("finish_reason") or "").lower()
    raw_text = msg.get("content") or ""
    text = _clean_reply(raw_text)
    if not text:
        raise RuntimeError(f"{model.key} empty reply")
    usage = data.get("usage") or {}
    total_usage = {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }

    # Si el modelo cortó por límite de tokens (`finish_reason == 'length'`), continúa hasta cerrar la respuesta.
    if auto_continue and finish_reason == "length":
        cur_messages = list(messages)
        combined = text
        for _ in range(2):
            if finish_reason != "length":
                break
            cont_msgs = [
                *cur_messages,
                {"role": "assistant", "content": combined},
                {
                    "role": "user",
                    "content": (
                        "Continúa exactamente desde la última palabra o frase donde se cortó tu mensaje anterior, "
                        "sin repetir lo ya dicho ni añadir introducciones, manteniendo el personaje hasta terminar."
                    ),
                },
            ]
            try:
                c_resp = await asyncio.wait_for(
                    http_client.post(
                        url,
                        json=_build_payload(cont_msgs, min(1800, model.max_output)),
                        headers=headers,
                    ),
                    timeout=timeout,
                )
                if c_resp.status_code != 200:
                    break
                c_data = c_resp.json()
                c_choice = (c_data.get("choices") or [{}])[0] or {}
                c_piece = _clean_reply((c_choice.get("message") or {}).get("content") or "")
                if not c_piece:
                    break
                joiner = "" if combined.endswith((" ", "\n")) or c_piece[:1] in (" ", ",", ".", ";", ":", "!", "?") else " "
                combined = f"{combined}{joiner}{c_piece}"
                c_usage = c_data.get("usage") or {}
                total_usage["prompt_tokens"] += int(c_usage.get("prompt_tokens") or 0)
                total_usage["completion_tokens"] += int(c_usage.get("completion_tokens") or 0)
                total_usage["total_tokens"] += int(c_usage.get("total_tokens") or 0)
                finish_reason = str(c_choice.get("finish_reason") or "").lower()
            except Exception:
                break
        text = combined

    return text, total_usage


async def free_complete(
    service,
    messages: list[dict],
    *,
    max_output: int = 380,
    temperature: float = 0.75,
    timeout: float = 25.0,
) -> str:
    """Ejecuta una llamada gratuita con fallback automático (NVIDIA NIM -> OpenRouter -> Gemini -> respaldo rápido)."""
    candidates = list(_free_model_candidates(service))
    seen = {m.key for m in candidates}
    for em in _emergency_fallback_candidates(service, uncensored=False):
        if em.key not in seen:
            candidates.append(em)
            seen.add(em.key)
    if not candidates:
        raise RuntimeError("No hay ningún modelo gratuito configurado.")

    http_client = getattr(getattr(service, "llm", None), "client", None)
    own_client = http_client is None
    if own_client:
        http_client = httpx.AsyncClient(timeout=timeout, trust_env=False)

    last_err = None
    try:
        for model in candidates:
            per_timeout = min(timeout, 14.0) if model.zero_cost else timeout
            try:
                text, _ = await _call_chat_model(
                    service,
                    http_client,
                    model,
                    messages,
                    max_output=max_output,
                    temperature=temperature,
                    timeout=per_timeout,
                )
                return text
            except Exception as err:
                err_txt = str(err).strip() or type(err).__name__
                last_err = f"{model.key}: {err_txt}"
                continue
    finally:
        if own_client:
            await http_client.aclose()
    raise RuntimeError(f"Sin respuesta de los modelos gratuitos ({last_err}).")


async def roleplay_complete(
    service,
    cfg: dict,
    messages: list[dict],
    *,
    max_output: int = 2400,
    temperature: float = 0.8,
    timeout: float = 28.0,
    auto_continue: bool = True,
) -> tuple[str, object | None, dict]:
    """Ejecuta un turno de roleplay usando el modelo elegido en el setup con fallback rápido si un proveedor cae."""
    selected, is_unc = resolve_roleplay_model(service, cfg)
    free_cands = _free_model_candidates(service)
    candidates = []
    seen = set()
    if selected is not None:
        candidates.append(selected)
        seen.add(selected.key)
    # Si el canal es uncensored, prioriza primero otro modelo uncensored/rápido antes de caer a modelos censurados
    if is_unc:
        for em in _emergency_fallback_candidates(service, uncensored=True):
            if em.key not in seen:
                candidates.append(em)
                seen.add(em.key)
    for fm in free_cands:
        if fm.key not in seen:
            candidates.append(fm)
            seen.add(fm.key)
    for em in _emergency_fallback_candidates(service, uncensored=is_unc):
        if em.key not in seen:
            candidates.append(em)
            seen.add(em.key)
    if not candidates:
        raise RuntimeError("No hay ningún modelo disponible para /roleplay.")

    http_client = getattr(getattr(service, "llm", None), "client", None)
    own_client = http_client is None
    if own_client:
        http_client = httpx.AsyncClient(timeout=timeout, trust_env=False)

    last_err = None
    try:
        for model in candidates:
            per_timeout = min(timeout, 15.0) if model.zero_cost else timeout
            try:
                text, usage = await _call_chat_model(
                    service,
                    http_client,
                    model,
                    messages,
                    max_output=max_output,
                    temperature=temperature,
                    timeout=per_timeout,
                    auto_continue=auto_continue,
                )
                # Registra coste real en usage_events (kind='roleplay' está en SKIP_KINDS, no gasta cuota /ask)
                p_tok = usage["prompt_tokens"]
                c_tok = usage["completion_tokens"]
                t_tok = usage["total_tokens"] or (p_tok + c_tok)
                cost = Decimal(0)
                if not model.zero_cost:
                    cost = (
                        Decimal(p_tok) * model.input_price + Decimal(c_tok) * model.output_price
                    ) / Decimal(1_000_000)
                if getattr(service, "store", None) and (t_tok > 0 or cost > 0):
                    uid_owner = int(cfg.get("created_by") or 0)
                    service.store.record(
                        uid_owner, model.key, p_tok, c_tok, t_tok, cost, kind="roleplay"
                    )
                usage["cost_usd"] = float(cost)
                return text, model, usage
            except Exception as err:
                err_txt = str(err).strip() or type(err).__name__
                last_err = f"{model.key}: {err_txt}"
                log.warning("rp_candidate_failed model=%s err=%s", model.key, err_txt)
                continue
    finally:
        if own_client:
            await http_client.aclose()
    raise RuntimeError(f"Sin respuesta de los modelos de roleplay ({last_err}).")


# ---------------------------------------------------------------------------
# Webhooks gestionados por canal
# ---------------------------------------------------------------------------


async def ensure_channel_webhook(channel, *, default_name: str = "Null") -> tuple[int, str]:
    """Reutiliza o crea un webhook en `channel` y devuelve `(webhook_id, webhook_token)`."""
    if hasattr(channel, "webhooks"):
        try:
            existing = await channel.webhooks()
            for wh in existing:
                if getattr(wh, "token", None) and getattr(wh, "name", "") in (
                    default_name,
                    "Null Roleplay",
                    "Null Bienvenidas",
                    "Null Logs",
                    "NullRouter Roleplay",
                    "NullRouter Bienvenidas",
                    "NullRouter Logs",
                ):
                    return int(wh.id), str(wh.token)
        except discord.HTTPException:
            pass
    wh = await channel.create_webhook(name=default_name[:80], reason=f"Setup de {default_name}")
    return int(wh.id), str(wh.token)


async def send_via_webhook(
    service,
    channel,
    *,
    webhook_id: int,
    webhook_token: str,
    username: str,
    avatar_url: str,
    content: str,
    allow_user_id: int | None = None,
    default_webhook_name: str = "Null",
) -> tuple[bool, int, str]:
    """Envía un mensaje por webhook con nombre/avatar custom; recrea el webhook si fue borrado."""
    wid = int(webhook_id or 0)
    wtok = str(webhook_token or "").strip()
    if not wid or not wtok:
        try:
            wid, wtok = await ensure_channel_webhook(channel, default_name=default_webhook_name)
        except Exception:
            log.warning("rp_webhook_create_failed channel=%s", getattr(channel, "id", None))
            return False, 0, ""

    allowed_mentions = (
        {"parse": [], "users": [str(allow_user_id)]} if allow_user_id else {"parse": []}
    )
    sanitized = _sanitize_pings(content, allow_user_id=allow_user_id)
    from .commands import chunks as _split_chunks

    parts = [p for p in _split_chunks(sanitized, size=1950) if p and p.strip()]
    if not parts:
        return False, wid, wtok

    base_payload: dict = {
        "username": (username or default_webhook_name)[:80],
        "allowed_mentions": allowed_mentions,
    }
    if avatar_url and avatar_url.startswith(("http://", "https://")):
        base_payload["avatar_url"] = avatar_url

    http_client = getattr(getattr(service, "llm", None), "client", None)
    own_client = http_client is None
    if own_client:
        http_client = httpx.AsyncClient(timeout=12, trust_env=False)
    sent_any = False
    try:
        for idx, part in enumerate(parts):
            if idx > 0:
                await asyncio.sleep(0.2)
            payload = {**base_payload, "content": part}
            chunk_ok = False
            for attempt in range(2):
                url = f"https://discord.com/api/v10/webhooks/{wid}/{wtok}"
                r = await http_client.post(url, json=payload)
                if r.status_code in (200, 204):
                    chunk_ok = True
                    break
                if r.status_code == 404 and attempt == 0 and channel is not None:
                    # Webhook borrado manualmente: lo recreamos una vez
                    try:
                        wid, wtok = await ensure_channel_webhook(
                            channel, default_name=default_webhook_name
                        )
                        continue
                    except Exception:
                        return sent_any, 0, ""
                log.warning("webhook_send_failed status=%s wid=%s", r.status_code, wid)
                break
            if not chunk_ok:
                return sent_any, wid, wtok
            sent_any = True
        return sent_any, wid, wtok
    except Exception:
        log.warning("webhook_send_exception wid=%s", wid, exc_info=True)
        return sent_any, wid, wtok
    finally:
        if own_client:
            await http_client.aclose()


# ---------------------------------------------------------------------------
# Motor de /roleplay con contexto GLOBAL + memoria PERSONAL
# ---------------------------------------------------------------------------


def build_roleplay_messages(
    cfg: dict,
    recent_msgs: list[dict],
    *,
    speaker_name: str,
    speaker_memory: dict | None,
    current_text: str,
    guild_name: str = "",
    lang: str = "es",
    uncensored: bool = False,
) -> list[dict]:
    """Ensambla el prompt de roleplay uniendo personalidad, objetivo, contexto global y memoria personal."""
    char_name = cfg.get("webhook_name") or "Personaje"
    personality = (cfg.get("personality") or "").strip()
    objective = (cfg.get("objective") or "").strip()
    global_summary = (cfg.get("global_summary") or "").strip()

    lang_rule = {
        "es": "Responde en español natural (o en el idioma en que te hablen si es distinto).",
        "en": "Reply in natural English (or match the speaker's language).",
        "fr": "Réponds en français naturel (ou dans la langue de ton interlocuteur).",
        "zh": "请用自然简体中文回复（如果对方使用其他语言，则匹配对方语言）。",
        "ja": "自然な日本語で返答してください（相手が別言語ならその言語に合わせてください）。",
        "pt": "Responda em português natural (ou no idioma em que falarem com você).",
        "de": "Antworte in natürlichem Deutsch (oder passe dich der Sprache des Gegenübers an).",
    }.get(lang, "Responde en español natural.")

    sys_parts = [
        f"ROLEPLAY INMERSIVO. Eres «{char_name}» en el canal de roleplay de «{guild_name or 'este servidor'}».",
        f"TRASFONDO Y PERSONALIDAD DEL PERSONAJE (úsalo como guía interna de carácter, NO como plantilla de ensayo):\n{personality}",
    ]
    if objective:
        sys_parts.append(f"OBJETIVO DEL ROLEPLAY:\n{objective}")
    if global_summary:
        sys_parts.append(f"MEMORIA GLOBAL DE LA SALA (escena/historia acumulada):\n{global_summary}")
    if speaker_memory:
        notes = (speaker_memory.get("notes") or "").strip()
        inter_n = int(speaker_memory.get("interactions") or 1)
        if notes:
            sys_parts.append(
                f"MEMORIA PERSONAL SOBRE {speaker_name} ({inter_n} interacciones contigo):\n{notes}"
            )
        else:
            sys_parts.append(
                f"INTERLOCUTOR ACTUAL: {speaker_name} (interacción #{inter_n} contigo en esta sala)."
            )

    nsfw_rule = (
        "- MODO SIN CENSURA ([UNCENSORED]): puedes interpretar libremente tonos adultos, explícitos, "
        "eróticos/NSFW, oscuros o sin filtros si la escena y los usuarios adultos lo piden, siempre fiel al personaje.\n"
        "- LÍMITE ABSOLUTO: todos los personajes deben ser adultos (+18); prohibido contenido con menores, "
        "autolesiones, estafas reales o datos privados."
        if uncensored
        else "- LÍMITE DE SEGURIDAD: nunca generes contenido ilegal, explotación de menores, autolesiones ni reveles datos privados o secretos."
    )

    sys_parts.append(
        "REGLAS DE INTERPRETACIÓN:\n"
        f"- {lang_rule}\n"
        "- Mantén SIEMPRE el personaje de principio a fin. Nunca digas que eres una IA, bot ni modelo.\n"
        "- ESTILO DE CHAT ORGÁNICO (MUY IMPORTANTE): conversa de forma natural, humana y directa como en un chat real de Discord (normalmente 1 a 3 frases ágiles, sin relleno). PROHIBIDO soltar muros/bloques enormes de texto, listas numeradas, ensayos o acotaciones teatrales larguísimas, incluso si tu ficha de personalidad es muy extensa. Solo alárgate cuando el usuario te pida explícitamente un discurso/informe extenso o escriba él mismo una escena larga.\n"
        "- Ten en cuenta TANTO lo que ocurre en la sala con todos (contexto global) COMO tu relación e historial personal con quien te habla ahora.\n"
        f"- NO escribas tu propio nombre como prefijo (no pongas «{char_name}:» al inicio); responde directamente en primera persona.\n"
        f"{nsfw_rule}"
    )

    messages: list[dict] = [{"role": "system", "content": "\n\n".join(sys_parts)}]
    for row in recent_msgs:
        if row["role"] == "assistant":
            messages.append({"role": "assistant", "content": row["content"]})
        else:
            messages.append({"role": "user", "content": f"[{row['author_name']}]: {row['content']}"})
    messages.append({"role": "user", "content": f"[{speaker_name}]: {current_text}"})
    return messages


async def _refresh_global_summary(service, channel_id: int, guild_id: int) -> None:
    """Compacta en segundo plano la historia reciente de la sala en `global_summary`."""
    store = service.store
    cfg = store.roleplay_get(channel_id)
    if not cfg:
        return
    recent = store.roleplay_recent_messages(channel_id, limit=28)
    if len(recent) < 6:
        return
    transcript = "\n".join(
        f"{cfg['webhook_name'] if r['role'] == 'assistant' else r['author_name']}: {r['content'][:220]}"
        for r in recent
    )
    prev = (cfg.get("global_summary") or "").strip()
    prompt = [
        {
            "role": "system",
            "content": (
                "Resume en máximo 420 caracteres los hechos clave, escena actual y relaciones del roleplay. "
                "Solo hechos concretos y continuidad de trama, en español, sin adornos."
            ),
        },
        {
            "role": "user",
            "content": (f"Resumen anterior:\n{prev}\n\n" if prev else "") + f"Mensajes recientes:\n{transcript}",
        },
    ]
    try:
        summary = await free_complete(service, prompt, max_output=220, temperature=0.25, timeout=20.0)
        summary = " ".join(summary.split())[:480]
        if summary:
            store.roleplay_upsert(
                channel_id,
                guild_id,
                global_summary=summary,
                summary_at_count=int(cfg.get("msg_count") or 0),
            )
    except Exception:
        log.debug("rp_global_summary_failed channel=%s", channel_id, exc_info=True)


async def _refresh_personal_memory(
    service, channel_id: int, user_id: int, display_name: str
) -> None:
    """Actualiza en segundo plano la memoria personal del personaje sobre un usuario concreto."""
    store = service.store
    cfg = store.roleplay_get(channel_id)
    if not cfg:
        return
    umem = store.roleplay_get_user_memory(channel_id, user_id) or {}
    recent = store.roleplay_recent_messages(channel_id, limit=24)
    # Conserva las líneas de este usuario y las respuestas inmediatamente siguientes del personaje
    rel_lines = []
    for idx, r in enumerate(recent):
        if r["role"] == "user" and int(r["author_id"]) == int(user_id):
            rel_lines.append(f"{display_name}: {r['content'][:200]}")
            if idx + 1 < len(recent) and recent[idx + 1]["role"] == "assistant":
                rel_lines.append(f"{cfg['webhook_name']}: {recent[idx + 1]['content'][:200]}")
    if not rel_lines:
        return
    prev_notes = (umem.get("notes") or "").strip()
    prompt = [
        {
            "role": "system",
            "content": (
                f"Resume en máximo 280 caracteres lo que «{cfg['webhook_name']}» recuerda personalmente "
                f"de {display_name} (relación, actitud, promesas, datos dichos en el roleplay). Solo hechos breves."
            ),
        },
        {
            "role": "user",
            "content": (f"Notas previas:\n{prev_notes}\n\n" if prev_notes else "")
            + "Intercambios recientes:\n"
            + "\n".join(rel_lines[-10:]),
        },
    ]
    try:
        notes = await free_complete(service, prompt, max_output=160, temperature=0.25, timeout=20.0)
        notes = " ".join(notes.split())[:320]
        if notes:
            store.roleplay_save_user_memory(
                channel_id,
                user_id,
                notes,
                display_name=display_name,
                summarized_at=int(umem.get("interactions") or 1),
            )
    except Exception:
        log.debug("rp_personal_memory_failed channel=%s user=%s", channel_id, user_id, exc_info=True)


async def handle_roleplay_message(client, message) -> bool:
    """Si `message.channel` es un canal de roleplay activo, responde como el personaje vía webhook.

    Devuelve `True` si el canal pertenece a `/roleplay` (evitando doble respuesta del bot normal).
    """
    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    if guild is None or channel is None:
        return False
    cid = getattr(channel, "id", None)
    gid = getattr(guild, "id", None)
    if not cid or not gid:
        return False
    store = client.service.store
    cfg = store.roleplay_get(cid)
    if not cfg or not cfg.get("enabled"):
        return False

    content = (getattr(message, "content", "") or "").strip()
    audio_att = audio.find_audio_attachment(message)
    from .bot import (
        MAX_TEXT_FILE_BYTES_FREE,
        MAX_TEXT_FILE_BYTES_PREMIUM,
        find_text_attachments,
        read_text_attachments,
    )

    uid = int(message.author.id)
    is_paid_user = _has_paid_rp_tier(client.service, uid, guild_id=gid)
    max_txt_bytes = MAX_TEXT_FILE_BYTES_PREMIUM if is_paid_user else MAX_TEXT_FILE_BYTES_FREE
    text_atts = find_text_attachments(message, max_bytes=None)

    if not content and audio_att is None and not text_atts:
        return True
    if content and is_ooc_message(content):
        return True
    # Ignora si es comando real con prefijo del servidor (`.perfil`, `.afk`, etc.), pero NO puntos suspensivos (`...`).
    prefix = store.guild_prefix(gid)
    if content and len(content) > len(prefix) and content[: len(prefix)].casefold() == prefix.casefold():
        after = content[len(prefix) :].lstrip()
        if after and after[0].isalnum():
            return False

    u = store.user(uid)
    if u.get("banned"):
        return True

    if text_atts:
        try:
            txt_block, _ = await read_text_attachments(
                text_atts,
                max_bytes=max_txt_bytes,
                raise_on_too_large=True,
                is_premium=is_paid_user,
                lang=store.guild_language(gid),
            )
            if txt_block:
                content = f"{content}\n\n{txt_block}".strip() if content else txt_block
        except Denied as err:
            try:
                await message.reply(
                    str(err), allowed_mentions=NO_MENTIONS, mention_author=False, delete_after=15
                )
            except Exception:
                pass
            return True
        except Exception:
            log.warning("rp_text_attach_read_failed channel=%s", cid, exc_info=True)

    if audio_att is not None:
        eff_tier, _ = _effective_rp_tier(client.service, uid, guild_id=gid)
        is_paid = _has_paid_rp_tier(client.service, uid, guild_id=gid)
        is_beta = (
            bool(client.service.config.is_beta(uid))
            if callable(getattr(client.service.config, "is_beta", None))
            else True
        )
        quota_tier = eff_tier if is_beta else "freemium"
        is_adm = bool(client.service.config.is_admin(uid))
        try:
            store.audio_check(
                uid,
                quota=client.service.config.audio_quota_for(tier=quota_tier),
                hours=client.service.config.quota_hours,
            )
            est_dur = audio.validate_audio_attachment(
                audio_att,
                max_seconds=client.service.config.audio_max_seconds_for(
                    tier=quota_tier, admin=is_adm
                ),
                is_premium=is_paid,
            )
            raw_audio = await audio.download_audio(audio_att)
            aud_res = await audio.transcribe(
                raw_audio,
                filename=getattr(audio_att, "filename", "voice-message.ogg"),
                content_type=getattr(audio_att, "content_type", "audio/ogg") or "audio/ogg",
                groq_key=client.service.config.groq_key,
                google_key=client.service.config.google_key,
                openai_key=client.service.config.openai_key,
            )
            store.audio_record(uid, aud_res.duration or est_dur, aud_res.provider)
            content = f"{content}\n{aud_res.text}".strip() if content else aud_res.text
        except (Denied, audio.AudioError) as err:
            try:
                await message.reply(str(err), allowed_mentions=NO_MENTIONS, mention_author=False, delete_after=15)
            except Exception:
                pass
            return True
        except Exception:
            log.warning("rp_audio_transcribe_failed channel=%s", cid, exc_info=True)
            return True

    if not content:
        return True
    if prompts.mentions_minors(content) or prompts.mentions_fraud(content):
        return True

    now_m = time.monotonic()
    cd_key = (cid, uid)
    if now_m - _USER_COOLDOWNS.get(cd_key, 0.0) < RP_USER_COOLDOWN_S:
        return True
    _USER_COOLDOWNS[cd_key] = now_m

    speaker_name = (
        getattr(message.author, "display_name", None)
        or getattr(message.author, "global_name", None)
        or getattr(message.author, "name", "Usuario")
    )
    lang = store.guild_language(gid)

    async with _channel_lock(cid):
        # Recarga config por si cambió mientras esperaba el lock
        cfg = store.roleplay_get(cid)
        if not cfg or not cfg.get("enabled"):
            return False
        recent = store.roleplay_recent_messages(cid, limit=18)
        umem = store.roleplay_touch_user_memory(cid, uid, speaker_name)
        sel_model, is_uncensored = resolve_roleplay_model(client.service, cfg)
        llm_msgs = build_roleplay_messages(
            cfg,
            recent,
            speaker_name=speaker_name,
            speaker_memory=umem,
            current_text=content,
            guild_name=getattr(guild, "name", ""),
            lang=lang,
            uncensored=is_uncensored,
        )
        t0 = time.monotonic()
        _, rank_badge = _effective_rp_tier(client.service, uid, guild_id=gid)
        glog_entry = await webhook.notify(
            client.service.config,
            uid=uid,
            name=getattr(message.author, "name", None),
            guild_id=gid,
            channel_id=cid,
            kind=f"roleplay:{cfg.get('webhook_name') or 'RP'}",
            prompt=content,
            model=sel_model.display_name() if sel_model else "Gratis",
            display_name=speaker_name,
            guild_name=getattr(guild, "name", None),
            channel_name=getattr(channel, "name", None),
            rank=rank_badge,
            tone="nsfw-rp" if is_uncensored else "roleplay",
            store=store,
            owner_log=False,
        )
        rp_max_out = 2400
        try:
            async with channel.typing():
                reply_text, used_model, usage = await roleplay_complete(
                    client.service,
                    cfg,
                    llm_msgs,
                    max_output=rp_max_out,
                    temperature=0.8,
                    timeout=30.0,
                    auto_continue=True,
                )
        except Exception as err:
            log.warning("rp_llm_failed channel=%s", cid, exc_info=True)
            await webhook.add_error(glog_entry, f"Error generando respuesta de roleplay: {err}")
            try:
                await message.reply(
                    "⚠️ Los proveedores de IA están saturados en este instante; vuelve a enviar tu mensaje en unos segundos.",
                    allowed_mentions=NO_MENTIONS,
                    mention_author=False,
                    delete_after=10,
                )
            except Exception:
                pass
            return True

        # Limpia prefijo redundante "Nombre:" si el modelo lo incluyó y adapta Markdown a Discord
        char_name = cfg.get("webhook_name") or "Personaje"
        reply_text = re.sub(rf"^\s*{re.escape(char_name)}\s*:\s*", "", reply_text, flags=re.I).strip()
        reply_text = format_for_discord(reply_text, close_open_fences=True)
        if not reply_text:
            return True

        ok, new_wid, new_wtok = await send_via_webhook(
            client.service,
            channel,
            webhook_id=int(cfg.get("webhook_id") or 0),
            webhook_token=str(cfg.get("webhook_token") or ""),
            username=char_name,
            avatar_url=str(cfg.get("avatar_url") or ""),
            content=reply_text,
            default_webhook_name="Null Roleplay",
        )
        if ok:
            await webhook.add_usage(
                glog_entry,
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
                usage.get("total_tokens", 0),
                model=used_model.display_name() if used_model else None,
                seconds=time.monotonic() - t0,
                answer_preview=reply_text,
            )
            if new_wid != int(cfg.get("webhook_id") or 0) or new_wtok != str(cfg.get("webhook_token") or ""):
                store.roleplay_upsert(cid, gid, webhook_id=new_wid, webhook_token=new_wtok)
            store.roleplay_add_message(cid, gid, uid, speaker_name, "user", content)
            store.roleplay_add_message(cid, gid, 0, char_name, "assistant", reply_text)

            # Actualización asíncrona de contexto global y memoria personal
            fresh_cfg = store.roleplay_get(cid) or cfg
            msg_count = int(fresh_cfg.get("msg_count") or 0)
            last_sum = int(fresh_cfg.get("summary_at_count") or 0)
            if msg_count - last_sum >= RP_GLOBAL_SUMMARY_INTERVAL:
                _spawn_bg(_refresh_global_summary(client.service, cid, gid))

            interactions = int(umem.get("interactions") or 1)
            last_u_sum = int(umem.get("last_summary_at") or 0)
            if interactions - last_u_sum >= RP_PERSONAL_SUMMARY_INTERVAL:
                _spawn_bg(_refresh_personal_memory(client.service, cid, uid, speaker_name))
    return True


# ---------------------------------------------------------------------------
# Motor de /bienvenida con IA vía webhook (corto y con personalidad)
# ---------------------------------------------------------------------------


async def generate_welcome_text(
    service,
    cfg: dict,
    *,
    user_id: int,
    display_name: str,
    guild_name: str,
    member_count: int | None = None,
    lang: str = "es",
) -> str:
    """Genera un mensaje de bienvenida corto con IA (1-2 frases) siguiendo la personalidad configurada."""
    char_name = cfg.get("webhook_name") or "Bienvenidas"
    personality = (cfg.get("personality") or "").strip() or "Eres un anfitrión simpático, breve y original."
    extra = (cfg.get("extra_prompt") or "").strip()
    mention = f"<@{int(user_id)}>"
    count_hint = f" (miembro #{member_count})" if member_count else ""

    lang_rule = {
        "es": "Razona y escribe en español.",
        "en": "Think and write in English.",
        "fr": "Raisonne et écris en français.",
        "zh": "请用简体中文思考并撰写欢迎语。",
        "ja": "日本語で思考し、歓迎メッセージを書いてください。",
        "pt": "Raciocine e escreva em português.",
        "de": "Denke und schreibe auf Deutsch.",
    }.get(lang, "Razona y escribe en español.")

    sys_prompt = (
        f"Eres «{char_name}», encargado de dar la bienvenida en el servidor de Discord «{guild_name}».\n"
        f"PERSONALIDAD:\n{personality}\n"
        + (f"INSTRUCCIONES EXTRA:\n{extra}\n" if extra else "")
        + "REGLAS OBLIGATORIAS:\n"
        f"- {lang_rule}\n"
        f"- DEBES mencionar al usuario exactamente así: {mention}\n"
        "- MUY CORTO: 1 o 2 frases breves (máximo 240 caracteres en total).\n"
        "- Original, natural y fiel a tu personalidad. Sin listas, sin encabezados, sin decir que eres una IA.\n"
        "- Nunca uses @everyone ni @here."
    )
    user_prompt = (
        f"Acaba de entrar {display_name} ({mention}) al servidor «{guild_name}»{count_hint}. "
        "Dale una bienvenida corta."
    )
    try:
        text = await free_complete(
            service,
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
            max_output=180,
            temperature=0.85,
            timeout=18.0,
        )
        text = " ".join(text.split())
        text = re.sub(rf"^\s*{re.escape(char_name)}\s*:\s*", "", text, flags=re.I).strip()
        if len(text) > 360:
            text = text[:357].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
        if mention not in text:
            text = f"{mention} {text}"
        return _sanitize_pings(text, allow_user_id=int(user_id))
    except Exception:
        log.warning("welcome_llm_failed guild=%s", guild_name, exc_info=True)
        return f"¡Bienvenido/a {mention} a **{guild_name}**!"


async def send_welcome_for_member(client, member, *, is_test: bool = False) -> bool:
    """Envía la bienvenida con IA por webhook para `member`."""
    guild = getattr(member, "guild", None)
    if guild is None or (not is_test and getattr(member, "bot", False)):
        return False
    gid = int(guild.id)
    store = client.service.store
    cfg = store.welcome_get(gid)
    if not cfg or not cfg.get("channel_id"):
        return False
    if not is_test and not cfg.get("enabled"):
        return False
    cid = int(cfg["channel_id"])
    channel = guild.get_channel(cid) or client.get_channel(cid)
    if channel is None:
        try:
            channel = await client.fetch_channel(cid)
        except Exception:
            return False

    display_name = (
        getattr(member, "display_name", None)
        or getattr(member, "global_name", None)
        or getattr(member, "name", "nuevo miembro")
    )
    lang = store.guild_language(gid)
    text = await generate_welcome_text(
        client.service,
        cfg,
        user_id=int(member.id),
        display_name=display_name,
        guild_name=getattr(guild, "name", "el servidor"),
        member_count=getattr(guild, "member_count", None),
        lang=lang,
    )
    ok, new_wid, new_wtok = await send_via_webhook(
        client.service,
        channel,
        webhook_id=int(cfg.get("webhook_id") or 0),
        webhook_token=str(cfg.get("webhook_token") or ""),
        username=str(cfg.get("webhook_name") or "Bienvenidas"),
        avatar_url=str(cfg.get("avatar_url") or ""),
        content=text,
        allow_user_id=int(member.id),
        default_webhook_name="Null Bienvenidas",
    )
    if ok:
        if new_wid != int(cfg.get("webhook_id") or 0) or new_wtok != str(cfg.get("webhook_token") or ""):
            store.welcome_upsert(gid, webhook_id=new_wid, webhook_token=new_wtok)
        if not is_test:
            store.welcome_inc_sent(gid)
    return ok


# ---------------------------------------------------------------------------
# UI minimalista con Popups (Modals + Views sin emojis en botones)
# ---------------------------------------------------------------------------


async def upload_webhook_avatar(
    service,
    attachment,
    *,
    webhook_id: int = 0,
    webhook_token: str = "",
) -> str:
    """Valida una imagen subida en Discord y la fija como avatar permanente del webhook (o devuelve su URL)."""
    max_bytes = 8 * 1024 * 1024
    size = int(getattr(attachment, "size", 0) or 0)
    if size > max_bytes:
        raise ValueError("La imagen supera el límite de 8 MB.")
    ctype = str(getattr(attachment, "content_type", "") or "").lower().split(";", 1)[0].strip()
    fname = str(getattr(attachment, "filename", "") or "").lower()
    allowed_types = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif")
    if ctype and not ctype.startswith("image/"):
        raise ValueError("El archivo subido debe ser una imagen (PNG, JPG, WEBP o GIF).")
    if not ctype:
        if fname.endswith(".png"):
            ctype = "image/png"
        elif fname.endswith((".jpg", ".jpeg")):
            ctype = "image/jpeg"
        elif fname.endswith(".webp"):
            ctype = "image/webp"
        elif fname.endswith(".gif"):
            ctype = "image/gif"
        else:
            raise ValueError("Formato no soportado. Usa PNG, JPG, WEBP o GIF.")
    if ctype == "image/jpg":
        ctype = "image/jpeg"
    if ctype not in allowed_types:
        raise ValueError("Formato no soportado. Usa PNG, JPG, WEBP o GIF.")

    raw = await attachment.read()
    if not raw or len(raw) > max_bytes:
        raise ValueError("No pude leer la imagen o supera los 8 MB.")

    fallback_url = str(getattr(attachment, "url", "") or "").strip()
    wid = int(webhook_id or 0)
    wtok = str(webhook_token or "").strip()
    if not wid or not wtok:
        return fallback_url

    data_uri = f"data:{ctype};base64,{base64.b64encode(raw).decode('ascii')}"
    http_client = getattr(getattr(service, "llm", None), "client", None)
    own_client = http_client is None
    if own_client:
        http_client = httpx.AsyncClient(timeout=15, trust_env=False)
    try:
        r = await http_client.patch(
            f"https://discord.com/api/v10/webhooks/{wid}/{wtok}",
            json={"avatar": data_uri},
        )
        if r.status_code == 200:
            wh_data = r.json()
            av_hash = wh_data.get("avatar")
            if av_hash:
                ext = "gif" if str(av_hash).startswith("a_") else "png"
                return f"https://cdn.discordapp.com/avatars/{wid}/{av_hash}.{ext}"
    except Exception:
        log.debug("webhook_avatar_patch_failed wid=%s", wid, exc_info=True)
    finally:
        if own_client:
            await http_client.aclose()
    return fallback_url


async def _defer_modal_if_supported(
    interaction: discord.Interaction,
    *,
    edit_parent: bool = False,
    ephemeral: bool = False,
) -> bool:
    """Defer seguro para modals que hacen llamadas HTTP (>3s) sin romper stubs de tests."""
    resp = getattr(interaction, "response", None)
    if (
        resp is None
        or not callable(getattr(resp, "defer", None))
        or not callable(getattr(interaction, "edit_original_response", None))
    ):
        return False
    is_done = getattr(resp, "is_done", None)
    if callable(is_done) and is_done():
        return True
    try:
        if edit_parent:
            await resp.defer(thinking=False)
        else:
            await resp.defer(thinking=True, ephemeral=ephemeral)
        return True
    except Exception:
        return False


async def _finish_modal_reply(
    interaction: discord.Interaction,
    *,
    deferred: bool,
    edit_parent: bool,
    content: str,
    embed: discord.Embed | None = None,
    view: discord.ui.View | None = None,
    ephemeral: bool = False,
) -> None:
    if deferred:
        await interaction.edit_original_response(
            content=content,
            embed=embed,
            view=view,
            allowed_mentions=NO_MENTIONS,
        )
        return
    if edit_parent:
        await interaction.response.edit_message(
            content=content,
            embed=embed,
            view=view,
            allowed_mentions=NO_MENTIONS,
        )
        return
    kw: dict = {
        "content": content,
        "ephemeral": ephemeral,
        "allowed_mentions": NO_MENTIONS,
    }
    if embed is not None:
        kw["embed"] = embed
    if view is not None:
        kw["view"] = view
    await interaction.response.send_message(**kw)


async def _send_modal_error(
    interaction: discord.Interaction,
    message: str,
    *,
    deferred: bool = False,
) -> None:
    if deferred and callable(getattr(getattr(interaction, "followup", None), "send", None)):
        await interaction.followup.send(message, ephemeral=True, allowed_mentions=NO_MENTIONS)
        return
    await interaction.response.send_message(message, ephemeral=True, allowed_mentions=NO_MENTIONS)


async def _resolve_text_channel(guild, interaction, channel_id: int):
    cid = int(channel_id or 0)
    if not cid:
        return None
    ch = guild.get_channel(cid) if guild is not None and callable(getattr(guild, "get_channel", None)) else None
    if ch is not None:
        return ch
    client = getattr(interaction, "client", None)
    if client is not None:
        getter = getattr(client, "get_channel", None)
        if callable(getter):
            ch = getter(cid)
            if ch is not None:
                return ch
        fetcher = getattr(client, "fetch_channel", None)
        if callable(fetcher):
            try:
                return await fetcher(cid)
            except Exception:
                return None
    return None


class WebhookAvatarModal(discord.ui.Modal, title="Imagen del webhook"):
    """Popup dedicado para subir la imagen del webhook desde el dispositivo (sin pedir links en bienvenida)."""

    def __init__(
        self,
        service,
        guild,
        *,
        kind: str = "roleplay",
        channel_id: int = 0,
        icons=None,
        parent_view=None,
    ):
        modal_title = "Imagen del webhook" if kind == "welcome" else "Avatar del personaje"
        super().__init__(title=modal_title)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.kind = kind
        self.channel_id = int(channel_id or 0)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = (
            service.store.roleplay_get(self.channel_id)
            if kind == "roleplay"
            else service.store.welcome_get(self.guild_id)
        ) or {}

        self.file_upload = discord.ui.FileUpload(required=(kind == "welcome"), max_values=1)
        self.add_item(
            discord.ui.Label(
                text="Subir imagen desde tu dispositivo",
                description="PNG, JPG, WEBP o GIF (máx. 8 MB)",
                component=self.file_upload,
            )
        )
        self.avatar_url: discord.ui.TextInput | None = None
        if kind != "welcome":
            self.avatar_url = discord.ui.TextInput(
                default=str(cfg.get("avatar_url") or "")[:400],
                placeholder="https://.../avatar.png (deja ambos vacíos para quitar)",
                max_length=400,
                required=False,
            )
            self.add_item(
                discord.ui.Label(
                    text="O pegar URL de imagen (opcional)",
                    description="Déjalo vacío si subes un archivo arriba, o borra ambos para quitar el avatar",
                    component=self.avatar_url,
                )
            )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden cambiar la imagen.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        store = self.service.store
        if self.kind == "roleplay":
            cfg = store.roleplay_get(self.channel_id)
        else:
            cfg = store.welcome_get(self.guild_id)
        if not cfg:
            await interaction.response.send_message(
                "Esa configuración ya no existe.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return

        uploaded = list(getattr(self.file_upload, "values", None) or ())
        if self.kind == "welcome" and not uploaded:
            await interaction.response.send_message(
                "Selecciona una imagen desde tu dispositivo (PNG, JPG, WEBP o GIF).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        edit_parent = self._parent_view is not None
        deferred = await _defer_modal_if_supported(
            interaction, edit_parent=edit_parent, ephemeral=not edit_parent
        )

        wid = int(cfg.get("webhook_id") or 0)
        wtok = str(cfg.get("webhook_token") or "")
        target_cid = int(cfg.get("channel_id") or self.channel_id or 0)
        if uploaded and (not wid or not wtok) and target_cid:
            target_ch = await _resolve_text_channel(self.guild, interaction, target_cid)
            if target_ch is not None:
                try:
                    default_wh = "Null Bienvenidas" if self.kind == "welcome" else "Null Roleplay"
                    wid, wtok = await ensure_channel_webhook(target_ch, default_name=default_wh)
                except Exception:
                    pass

        try:
            if uploaded:
                avatar = await upload_webhook_avatar(
                    self.service, uploaded[0], webhook_id=wid, webhook_token=wtok
                )
            elif self.avatar_url is not None:
                avatar = parse_media_url(self.avatar_url.value, allow_server=False)
            else:
                avatar = ""
        except ValueError as err:
            await _send_modal_error(interaction, str(err), deferred=deferred)
            return

        wh_extra = {}
        if wid and wtok:
            wh_extra = {"webhook_id": wid, "webhook_token": wtok}

        if self.kind == "roleplay":
            saved = store.roleplay_upsert(self.channel_id, self.guild_id, avatar_url=avatar, **wh_extra)
            embed = build_roleplay_card(saved, store, service=self.service)
        else:
            saved = store.welcome_upsert(self.guild_id, avatar_url=avatar, **wh_extra)
            embed = build_welcome_card(saved)
            if self._parent_view is not None and hasattr(self._parent_view, "_sync_buttons"):
                self._parent_view._sync_buttons(saved)

        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        msg_txt = f"{chk}Imagen del webhook actualizada." if avatar else f"{chk}Imagen del webhook eliminada."
        await _finish_modal_reply(
            interaction,
            deferred=deferred,
            edit_parent=edit_parent,
            content=msg_txt,
            embed=embed,
            view=self._parent_view if edit_parent else None,
            ephemeral=not edit_parent,
        )


def build_roleplay_card(cfg: dict, store, *, service=None) -> discord.Embed:
    cid = int(cfg["channel_id"])
    status = "Activo" if cfg.get("enabled") else "Pausado"
    users_n = store.roleplay_user_count(cid)
    msgs_n = int(cfg.get("msg_count") or 0)
    if service is not None:
        eff_model, is_unc = resolve_roleplay_model(service, cfg)
        model_txt = _model_badge(eff_model)
    else:
        mk = str(cfg.get("model_key") or "").strip()
        model_txt = f"`{mk}`" if mk else "Gratis ($0)"
        is_unc = "abliterated" in mk.lower()
    desc = (
        f"Canal: <#{cid}> · Estado: **{status}**\n"
        f"Modelo: **{model_txt}**\n"
        f"Mensajes en escena: **{msgs_n:,}** · Usuarios recordados: **{users_n:,}**\n"
        "Escribe en el canal para hablar con el personaje (usa `//` al inicio para hablar fuera de rol)."
    )
    if is_unc:
        desc += "\nModo **Abliterated / NSFW** activo (solo adultos +18)."
    embed = card(f"Roleplay · {cfg.get('webhook_name') or 'Personaje'}", desc, color=ACCENT)
    avatar = str(cfg.get("avatar_url") or "").strip()
    if avatar.startswith(("http://", "https://")):
        embed.set_thumbnail(url=avatar)
    embed.add_field(
        name="Personalidad",
        value=(cfg.get("personality") or "-")[:500],
        inline=False,
    )
    obj = (cfg.get("objective") or "").strip()
    if obj:
        embed.add_field(name="Objetivo del roleplay", value=obj[:500], inline=False)
    gsum = (cfg.get("global_summary") or "").strip()
    if gsum:
        embed.add_field(name="Memoria global actual", value=gsum[:500], inline=False)
    embed.set_footer(text="Null · Contexto global + memoria personal por usuario")
    return embed


class RoleplaySetupModal(discord.ui.Modal, title="Configurar /roleplay"):
    """Popup de 5 campos limpios: canal, modelo, nombre, personalidad y objetivo (avatar dedicado aparte)."""

    def __init__(
        self,
        service,
        guild,
        *,
        user_id: int = 0,
        icons=None,
        channel_id: int | None = None,
        parent_view: RoleplayControlView | None = None,
        initial_avatar_attachment=None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.user_id = int(user_id or 0)
        self.icons = icons or {}
        self._parent_view = parent_view
        self._initial_avatar_attachment = initial_avatar_attachment

        cfg = service.store.roleplay_get(channel_id) if channel_id else None
        self._orig_channel_id = int(cfg["channel_id"]) if cfg else 0
        ch_defaults = []
        # Solo preselecciona el canal si estamos editando un roleplay existente (evita registrar #general por accidente)
        if self._orig_channel_id and guild:
            ch = guild.get_channel(self._orig_channel_id)
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) == discord.ChannelType.text:
                ch_defaults = [discord.Object(id=self._orig_channel_id)]

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Elige el canal dedicado al roleplay",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )

        is_prem = _has_paid_rp_tier(service, self.user_id, guild_id=self.guild_id)
        choices = roleplay_model_choices(service, self.user_id, guild_id=self.guild_id)
        cur_model = str((cfg or {}).get("model_key") or "").strip()
        if cur_model not in {m.key for m in choices}:
            cur_model = choices[0].key if choices else ""

        model_opts = []
        for m in choices:
            if m.uncensored:
                desc_m = "Sin censura · NSFW / explícito · [PREMIUM]"
            elif m.zero_cost:
                desc_m = "Gratis ($0) · disponible para todos"
            else:
                desc_m = "Modelo rápido de pago · [PREMIUM]"
            model_opts.append(
                discord.SelectOption(
                    label=m.display_name()[:100],
                    value=m.key[:100],
                    description=desc_m[:100],
                    default=(m.key == cur_model),
                )
            )
        if not model_opts:
            model_opts.append(
                discord.SelectOption(label="Modelo gratis por defecto", value="", default=True)
            )

        self.model_select = discord.ui.Select(
            placeholder="Elige el modelo de IA para este personaje",
            min_values=1,
            max_values=1,
            required=True,
            options=model_opts,
        )

        self.webhook_name = discord.ui.TextInput(
            default=(str(cfg.get("webhook_name") or "")[:80] if cfg else ""),
            placeholder="Ej. Lain / Tabernero Marcus / Detective Noir",
            max_length=80,
            required=True,
        )
        self.personality = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=(cfg.get("personality") if cfg else "") or "",
            placeholder="Describe carácter, forma de hablar, manías y relación con los jugadores...",
            max_length=1200,
            required=True,
        )
        self.objective = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=(cfg.get("objective") if cfg else "") or "",
            placeholder="Ej. Dirige una taberna medieval y da misiones sin revelar el secreto final...",
            max_length=1000,
            required=False,
        )

        self.add_item(
            discord.ui.Label(
                text="Canal del roleplay",
                description="Cualquier usuario que escriba ahí hablará con el personaje",
                component=self.channel_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Modelo de IA",
                description=(
                    "Todos tus modelos [PREMIUM] (incluye Abliterated/NSFW y de pago)"
                    if is_prem
                    else "Modelos gratis ($0) · [PREMIUM] desbloquea Abliterated/NSFW y de pago"
                ),
                component=self.model_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Nombre del personaje (webhook)",
                description="El avatar se sube o cambia con el botón «Avatar» (o adjunto en /roleplay setup)",
                component=self.webhook_name,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Prompt de personalidad",
                component=self.personality,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Prompt de objetivo del roleplay",
                description="Trama, misión o reglas de la escena (opcional)",
                component=self.objective,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar `/roleplay`.",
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
        picked = self.channel_select.values[0]
        cid = int(getattr(picked, "id", picked))
        uid = int(interaction.user.id)
        selected_key = str(self.model_select.values[0] if self.model_select.values else "").strip()
        if selected_key:
            model_obj = self.service.catalog.get(selected_key)
            if model_obj is None or not self.service.config.key_for(model_obj.provider):
                await interaction.response.send_message(
                    "El modelo seleccionado no está disponible ahora mismo.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            is_paid = _has_paid_rp_tier(self.service, uid, guild_id=self.guild_id)
            if (not model_obj.zero_cost or model_obj.uncensored) and not is_paid:
                await interaction.response.send_message(
                    "Los modelos Abliterated (NSFW) y de pago en `/roleplay` requieren **`[BASIC]`** / **`[PRO]`** o **`[PREMIUM]`**.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            u = self.service.store.user(uid)
            if model_obj.uncensored and u.get("abliterated_banned"):
                await interaction.response.send_message(
                    "No tienes acceso a modelos Abliterated en este bot.",
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return

        name = " ".join(self.webhook_name.value.split())[:80]
        pers = self.personality.value.strip()[:1200]
        obj = self.objective.value.strip()[:1000]
        if not name or not pers:
            await interaction.response.send_message(
                "Debes indicar nombre del personaje y prompt de personalidad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if prompts.content_gate(f"{name}\n{pers}\n{obj}"):
            await interaction.response.send_message(
                "Ese prompt no está permitido por las normas de seguridad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        store = self.service.store
        moved_from = 0
        if self._orig_channel_id and cid != self._orig_channel_id:
            store.roleplay_move_channel(self._orig_channel_id, cid)
            moved_from = self._orig_channel_id
        existing = store.roleplay_get(cid)
        if existing is None and len(store.roleplay_list(self.guild_id)) >= MAX_RP_CHANNELS_PER_GUILD:
            await interaction.response.send_message(
                f"Máximo **{MAX_RP_CHANNELS_PER_GUILD}** canales de `/roleplay` por servidor. Elimina uno primero.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        edit_parent = self._parent_view is not None
        deferred = await _defer_modal_if_supported(
            interaction, edit_parent=edit_parent, ephemeral=False
        )

        # Prepara el webhook en el canal elegido
        target_ch = await _resolve_text_channel(self.guild, interaction, cid)
        wid = int(existing.get("webhook_id") or 0) if existing else 0
        wtok = str(existing.get("webhook_token") or "") if existing else ""
        warn = ""
        if target_ch is not None and (not wid or not wtok):
            try:
                wid, wtok = await ensure_channel_webhook(target_ch, default_name="Null Roleplay")
            except discord.Forbidden:
                warn = "\nAviso: dale permiso de **Gestionar webhooks** al bot en ese canal para que el personaje pueda responder."
            except Exception:
                warn = "\nAviso: no pude crear el webhook todavía; revisa permisos de **Gestionar webhooks**."

        avatar = str(existing.get("avatar_url") or "") if existing else ""
        if self._initial_avatar_attachment is not None:
            try:
                avatar = await upload_webhook_avatar(
                    self.service,
                    self._initial_avatar_attachment,
                    webhook_id=wid,
                    webhook_token=wtok,
                )
            except ValueError as err:
                warn += f"\nAviso sobre la imagen: {err}"

        saved = store.roleplay_upsert(
            cid,
            self.guild_id,
            enabled=1,
            webhook_id=wid,
            webhook_token=wtok,
            webhook_name=name,
            avatar_url=avatar,
            personality=pers,
            objective=obj,
            model_key=selected_key,
            created_by=uid,
        )
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        moved_note = f" (movido desde <#{moved_from}>)" if moved_from else ""
        embed = build_roleplay_card(saved, store, service=self.service)
        if edit_parent:
            self._parent_view.channel_id = cid
            self._parent_view._sync_buttons(saved)
            await _finish_modal_reply(
                interaction,
                deferred=deferred,
                edit_parent=True,
                content=f"{chk}Roleplay guardado en <#{cid}>{moved_note}.{warn}",
                embed=embed,
                view=self._parent_view,
            )
            return
        view = RoleplayControlView(self.service, self.guild, cid, icons=self.icons)
        await _finish_modal_reply(
            interaction,
            deferred=deferred,
            edit_parent=False,
            content=f"{chk}Roleplay configurado en <#{cid}>{moved_note}.{warn}",
            embed=embed,
            view=view,
            ephemeral=False,
        )


class RoleplayControlView(discord.ui.View):
    """Panel minimalista (sin emojis) para controlar un canal de `/roleplay`."""

    def __init__(self, service, guild, channel_id: int, *, icons=None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.channel_id = int(channel_id)
        self.icons = icons or {}
        self._sync_buttons(service.store.roleplay_get(self.channel_id))

    def _sync_buttons(self, cfg: dict | None):
        on = bool(cfg and cfg.get("enabled"))
        self.toggle_btn.label = "Pausar" if on else "Activar"

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_guild_admin(interaction, self.service):
            return True
        await interaction.response.send_message(
            "Solo administradores del servidor pueden usar este panel.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Editar setup", style=discord.ButtonStyle.primary, row=0)
    async def edit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            RoleplaySetupModal(
                self.service,
                self.guild,
                user_id=interaction.user.id,
                icons=self.icons,
                channel_id=self.channel_id,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Avatar", style=discord.ButtonStyle.secondary, row=0)
    async def avatar_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            WebhookAvatarModal(
                self.service,
                self.guild,
                kind="roleplay",
                channel_id=self.channel_id,
                icons=self.icons,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Probar personaje", style=discord.ButtonStyle.success, row=0)
    async def test_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.roleplay_get(self.channel_id)
        if not cfg:
            await interaction.response.send_message(
                "Este canal de roleplay ya no existe.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        channel = self.guild.get_channel(self.channel_id)
        if channel is None:
            await interaction.response.send_message(
                "No encontré el canal configurado.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lang = self.service.store.guild_language(self.guild_id)
        _, is_uncensored = resolve_roleplay_model(self.service, cfg)
        msgs = build_roleplay_messages(
            cfg,
            [],
            speaker_name=getattr(interaction.user, "display_name", interaction.user.name),
            speaker_memory=None,
            current_text="Preséntate brevemente en personaje para inaugurar la escena.",
            guild_name=self.guild.name,
            lang=lang,
            uncensored=is_uncensored,
        )
        try:
            intro, _, _ = await roleplay_complete(self.service, cfg, msgs, max_output=260, temperature=0.8)
        except Exception as err:
            await interaction.followup.send(
                f"No pude generar el mensaje de prueba: {err}", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        ok, new_wid, new_wtok = await send_via_webhook(
            self.service,
            channel,
            webhook_id=int(cfg.get("webhook_id") or 0),
            webhook_token=str(cfg.get("webhook_token") or ""),
            username=str(cfg.get("webhook_name") or "Personaje"),
            avatar_url=str(cfg.get("avatar_url") or ""),
            content=intro,
            default_webhook_name="Null Roleplay",
        )
        if ok:
            if new_wid != int(cfg.get("webhook_id") or 0) or new_wtok != str(cfg.get("webhook_token") or ""):
                self.service.store.roleplay_upsert(
                    self.channel_id, self.guild_id, webhook_id=new_wid, webhook_token=new_wtok
                )
            chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
            await interaction.followup.send(
                f"{chk}Mensaje de prueba enviado en <#{self.channel_id}>.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.followup.send(
                f"No pude enviar el webhook en <#{self.channel_id}>. Revisa el permiso **Gestionar webhooks**.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @discord.ui.button(label="Pausar", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.roleplay_get(self.channel_id)
        if not cfg:
            await interaction.response.send_message(
                "Este canal de roleplay ya no existe.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        new_state = 0 if cfg.get("enabled") else 1
        saved = self.service.store.roleplay_upsert(self.channel_id, self.guild_id, enabled=new_state)
        self._sync_buttons(saved)
        await interaction.response.edit_message(
            content=f"Roleplay **{'activado' if new_state else 'pausado'}** en <#{self.channel_id}>.",
            embed=build_roleplay_card(saved, self.service.store, service=self.service),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Reiniciar memoria", style=discord.ButtonStyle.secondary, row=1)
    async def reset_mem_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.service.store.roleplay_reset_memory(self.channel_id, scope="todo")
        saved = self.service.store.roleplay_get(self.channel_id)
        if not saved:
            await interaction.response.send_message(
                "Este canal de roleplay ya no existe.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.edit_message(
            content=f"{chk}Memoria global y personal reiniciada para <#{self.channel_id}>.",
            embed=build_roleplay_card(saved, self.service.store, service=self.service),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Eliminar", style=discord.ButtonStyle.danger, row=1)
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        self.service.store.roleplay_delete(self.channel_id)
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.edit_message(
            content=f"{chk}Roleplay eliminado del canal <#{self.channel_id}>.",
            embed=None,
            view=None,
            allowed_mentions=NO_MENTIONS,
        )


def build_welcome_card(cfg: dict) -> discord.Embed:
    cid = int(cfg.get("channel_id") or 0)
    status = "Activas" if cfg.get("enabled") else "Pausadas"
    sent_n = int(cfg.get("sent_count") or 0)
    desc = (
        f"Canal: <#{cid}> · Estado: **{status}** · Modelo: **Gratis ($0)**\n"
        f"Bienvenidas enviadas: **{sent_n:,}**"
    )
    embed = card(f"Bienvenidas con IA · {cfg.get('webhook_name') or 'Bienvenidas'}", desc, color=ACCENT)
    avatar = str(cfg.get("avatar_url") or "").strip()
    if avatar.startswith(("http://", "https://")):
        embed.set_thumbnail(url=avatar)
    embed.add_field(
        name="Personalidad",
        value=(cfg.get("personality") or "-")[:500],
        inline=False,
    )
    extra = (cfg.get("extra_prompt") or "").strip()
    if extra:
        embed.add_field(name="Instrucciones extra", value=extra[:400], inline=False)
    embed.set_footer(text="Null · Bienvenidas cortas generadas por IA vía webhook")
    return embed


class WelcomeSetupModal(discord.ui.Modal, title="Configurar /bienvenida con IA"):
    """Popup de 4 campos limpios para bienvenidas con IA vía webhook (imagen mediante botón dedicado)."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        fallback_channel_id: int | None = None,
        parent_view: WelcomeControlView | None = None,
        initial_avatar_attachment=None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view
        self._initial_avatar_attachment = initial_avatar_attachment

        cfg = service.store.welcome_get(self.guild_id) or {}
        cur_cid = int(cfg.get("channel_id") or 0)
        ch_defaults = []
        if cur_cid and guild:
            ch = guild.get_channel(cur_cid)
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) in (
                discord.ChannelType.text,
                discord.ChannelType.news,
            ):
                ch_defaults = [discord.Object(id=cur_cid)]

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            placeholder="Elige el canal de bienvenidas",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )
        self.webhook_name = discord.ui.TextInput(
            default=cfg.get("webhook_name") or "",
            placeholder="Ej. Anfitrión / Portero / Recepcionista",
            max_length=80,
            required=True,
        )
        self.personality = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=cfg.get("personality") or "",
            placeholder="Ej. Eres un anfitrión simpático con humor ácido que recibe a cada nuevo miembro...",
            max_length=1000,
            required=True,
        )
        self.extra_prompt = discord.ui.TextInput(
            default=cfg.get("extra_prompt") or "",
            placeholder="Ej. Invítale a pasar por #normas y #roles (opcional)",
            max_length=400,
            required=False,
        )

        self.add_item(
            discord.ui.Label(
                text="Canal de bienvenidas",
                description="Donde el webhook saludará a cada nuevo miembro",
                component=self.channel_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Nombre del webhook",
                description="La imagen del webhook se sube con el botón «Imagen» del panel",
                component=self.webhook_name,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Personalidad de la IA",
                description="Mensajes siempre cortos (1-2 frases) con esta personalidad",
                component=self.personality,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Instrucciones extra (opcional)",
                description="Canales a mencionar, bromas internas o detalles del servidor",
                component=self.extra_prompt,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar `/bienvenida`.",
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
        picked = self.channel_select.values[0]
        cid = int(getattr(picked, "id", picked))
        name = " ".join(self.webhook_name.value.split())[:80]
        pers = self.personality.value.strip()[:1000]
        extra = self.extra_prompt.value.strip()[:400]
        if not name or not pers:
            await interaction.response.send_message(
                "Debes indicar nombre del webhook y personalidad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        if prompts.content_gate(f"{name}\n{pers}\n{extra}"):
            await interaction.response.send_message(
                "Esa personalidad no está permitida por las normas de seguridad.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        edit_parent = self._parent_view is not None
        deferred = await _defer_modal_if_supported(
            interaction, edit_parent=edit_parent, ephemeral=False
        )

        store = self.service.store
        prev = store.welcome_get(self.guild_id) or {}
        same_ch = int(prev.get("channel_id") or 0) == cid
        wid = int(prev.get("webhook_id") or 0) if same_ch else 0
        wtok = str(prev.get("webhook_token") or "") if same_ch else ""
        warn = ""
        target_ch = await _resolve_text_channel(self.guild, interaction, cid)
        if target_ch is not None and (not wid or not wtok):
            try:
                wid, wtok = await ensure_channel_webhook(target_ch, default_name="Null Bienvenidas")
            except discord.Forbidden:
                warn = "\nAviso: dale permiso de **Gestionar webhooks** al bot en ese canal."
            except Exception:
                warn = "\nAviso: no pude crear el webhook todavía; revisa permisos de **Gestionar webhooks**."

        avatar = str(prev.get("avatar_url") or "")
        if self._initial_avatar_attachment is not None:
            try:
                avatar = await upload_webhook_avatar(
                    self.service,
                    self._initial_avatar_attachment,
                    webhook_id=wid,
                    webhook_token=wtok,
                )
            except ValueError as err:
                warn += f"\nAviso sobre la imagen: {err}"

        saved = store.welcome_upsert(
            self.guild_id,
            channel_id=cid,
            enabled=1,
            webhook_id=wid,
            webhook_token=wtok,
            webhook_name=name,
            avatar_url=avatar,
            personality=pers,
            extra_prompt=extra,
        )
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        embed = build_welcome_card(saved)
        if edit_parent:
            self._parent_view._sync_buttons(saved)
            await _finish_modal_reply(
                interaction,
                deferred=deferred,
                edit_parent=True,
                content=f"{chk}Bienvenidas con IA guardadas.{warn}",
                embed=embed,
                view=self._parent_view,
            )
            return
        view = WelcomeControlView(self.service, self.guild, icons=self.icons)
        hint_img = "" if avatar else " Pulsa **Imagen** para subir el avatar del webhook."
        await _finish_modal_reply(
            interaction,
            deferred=deferred,
            edit_parent=False,
            content=f"{chk}Bienvenidas con IA configuradas en <#{cid}>.{hint_img}{warn}",
            embed=embed,
            view=view,
            ephemeral=False,
        )


class WelcomeControlView(discord.ui.View):
    """Panel minimalista (sin emojis) para gestionar `/bienvenida` con subida de imagen por botón."""

    def __init__(self, service, guild, *, icons=None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._sync_buttons(service.store.welcome_get(self.guild_id))

    def _sync_buttons(self, cfg: dict | None):
        on = bool(cfg and cfg.get("enabled"))
        has_img = bool(cfg and str(cfg.get("avatar_url") or "").strip())
        self.toggle_btn.label = "Pausar" if on else "Activar"
        self.clear_avatar_btn.disabled = not has_img

    async def on_timeout(self) -> None:
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_guild_admin(interaction, self.service):
            return True
        await interaction.response.send_message(
            "Solo administradores del servidor pueden usar este panel.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Editar setup", style=discord.ButtonStyle.primary, row=0)
    async def edit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            WelcomeSetupModal(
                self.service,
                self.guild,
                icons=self.icons,
                fallback_channel_id=getattr(interaction.channel, "id", None),
                parent_view=self,
            )
        )

    @discord.ui.button(label="Imagen", style=discord.ButtonStyle.primary, row=0)
    async def avatar_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            WebhookAvatarModal(
                self.service,
                self.guild,
                kind="welcome",
                icons=self.icons,
                parent_view=self,
            )
        )

    @discord.ui.button(label="Probar bienvenida", style=discord.ButtonStyle.success, row=0)
    async def test_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        ok = await send_welcome_for_member(interaction.client, interaction.user, is_test=True)
        cfg = self.service.store.welcome_get(self.guild_id) or {}
        cid = int(cfg.get("channel_id") or 0)
        if ok:
            chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
            await interaction.followup.send(
                f"{chk}Bienvenida de prueba enviada en <#{cid}>.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.followup.send(
                f"No pude enviar la bienvenida de prueba en <#{cid}>. Revisa permisos de **Gestionar webhooks**.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )

    @discord.ui.button(label="Pausar", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.welcome_get(self.guild_id)
        if not cfg:
            await interaction.response.send_message(
                "No hay bienvenidas configuradas en este servidor.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        new_state = 0 if cfg.get("enabled") else 1
        saved = self.service.store.welcome_upsert(self.guild_id, enabled=new_state)
        self._sync_buttons(saved)
        await interaction.response.edit_message(
            content=f"Bienvenidas con IA **{'activadas' if new_state else 'pausadas'}**.",
            embed=build_welcome_card(saved),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Quitar imagen", style=discord.ButtonStyle.secondary, row=1)
    async def clear_avatar_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.welcome_get(self.guild_id)
        if not cfg:
            await interaction.response.send_message(
                "No hay bienvenidas configuradas en este servidor.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        saved = self.service.store.welcome_upsert(self.guild_id, avatar_url="")
        self._sync_buttons(saved)
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.edit_message(
            content=f"{chk}Imagen del webhook eliminada.",
            embed=build_welcome_card(saved),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Eliminar", style=discord.ButtonStyle.danger, row=1)
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        deleter = getattr(self.service.store, "welcome_delete", None)
        if callable(deleter):
            deleter(self.guild_id)
        else:
            self.service.store.welcome_upsert(self.guild_id, enabled=0)
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.edit_message(
            content=f"{chk}Configuración de bienvenidas con IA eliminada.",
            embed=None,
            view=None,
            allowed_mentions=NO_MENTIONS,
        )


# ---------------------------------------------------------------------------
# Logs de prompts por servidor (/logs setup / on / off / estado)
# ---------------------------------------------------------------------------


def build_guild_logs_card(cfg: dict, guild_name: str = "") -> discord.Embed:
    cid = int(cfg.get("channel_id") or 0)
    on = bool(cfg.get("enabled"))
    has_wh = bool(cfg.get("webhook_id") and cfg.get("webhook_token"))
    status = "Activos" if on else "Desactivados"
    desc = (
        f"Canal: {f'<#{cid}>' if cid else 'Sin configurar'} · Estado: **{status}**\n"
        f"Webhook: **{'Conectado' if has_wh else 'Pendiente (revisa Gestionar webhooks)'}**\n\n"
        "Registra automáticamente en ese canal los prompts, modelos, tokens, latencia y respuestas "
        "enviados dentro de este servidor (`/ask`, menciones, prefijo, `/agent` y `/roleplay`)."
    )
    title = f"Logs del servidor · {guild_name}" if guild_name else "Logs del servidor"
    embed = card(title, desc, color=ACCENT)
    embed.set_footer(text="Null · Solo actividad de este servidor (nunca DMs)")
    return embed


class GuildLogsSetupModal(discord.ui.Modal, title="Configurar /logs del servidor"):
    """Popup minimalista para elegir el canal de logs de prompts del servidor."""

    def __init__(
        self,
        service,
        guild,
        *,
        icons=None,
        fallback_channel_id: int | None = None,
        parent_view: GuildLogsControlView | None = None,
    ):
        super().__init__()
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._parent_view = parent_view

        cfg = service.store.guild_log_get(self.guild_id) or {}
        cur_cid = int(cfg.get("channel_id") or 0) or int(fallback_channel_id or 0)
        ch_defaults = []
        if cur_cid and guild:
            ch = guild.get_channel(cur_cid)
            if ch is not None and getattr(ch, "type", discord.ChannelType.text) == discord.ChannelType.text:
                ch_defaults = [discord.Object(id=cur_cid)]

        self.channel_select = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="Elige el canal donde se enviarán los logs de prompts",
            min_values=1,
            max_values=1,
            required=True,
            default_values=ch_defaults,
        )
        cur_on = bool(cfg.get("enabled", 1))
        self.state_select = discord.ui.Select(
            placeholder="Estado inicial de los logs",
            min_values=1,
            max_values=1,
            required=True,
            options=[
                discord.SelectOption(label="Activado", value="on", default=cur_on),
                discord.SelectOption(label="Desactivado", value="off", default=not cur_on),
            ],
        )

        self.add_item(
            discord.ui.Label(
                text="Canal de logs",
                description="Recomendado: un canal privado solo para administradores/staff",
                component=self.channel_select,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Estado",
                description="Puedes cambiarlo en cualquier momento con /logs on o /logs off",
                component=self.state_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_guild_admin(interaction, self.service):
            await interaction.response.send_message(
                "Solo administradores del servidor pueden configurar `/logs`.",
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
        picked = self.channel_select.values[0]
        cid = int(getattr(picked, "id", picked))
        enabled = 1 if (not self.state_select.values or self.state_select.values[0] == "on") else 0

        store = self.service.store
        prev = store.guild_log_get(self.guild_id) or {}
        same_ch = int(prev.get("channel_id") or 0) == cid
        wid = int(prev.get("webhook_id") or 0) if same_ch else 0
        wtok = str(prev.get("webhook_token") or "") if same_ch else ""
        warn = ""
        target_ch = self.guild.get_channel(cid)
        if target_ch is not None and (not wid or not wtok):
            try:
                wid, wtok = await ensure_channel_webhook(target_ch, default_name="Null Logs")
            except discord.Forbidden:
                warn = "\nAviso: dale permiso de **Gestionar webhooks** al bot en ese canal para recibir logs."
            except Exception:
                warn = "\nAviso: no pude crear el webhook todavía; revisa permisos de **Gestionar webhooks**."

        saved = store.guild_log_upsert(
            self.guild_id,
            channel_id=cid,
            enabled=enabled,
            webhook_id=wid,
            webhook_token=wtok,
        )
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        embed = build_guild_logs_card(saved, getattr(self.guild, "name", ""))
        if self._parent_view is not None:
            self._parent_view._sync_buttons(saved)
            await interaction.response.edit_message(
                content=f"{chk}Logs del servidor guardados.{warn}",
                embed=embed,
                view=self._parent_view,
                allowed_mentions=NO_MENTIONS,
            )
            return
        view = GuildLogsControlView(self.service, self.guild, icons=self.icons)
        await interaction.response.send_message(
            content=f"{chk}Logs configurados en <#{cid}>.{warn}",
            embed=embed,
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


class GuildLogsControlView(discord.ui.View):
    """Panel minimalista (sin emojis) para administrar `/logs` del servidor."""

    def __init__(self, service, guild, *, icons=None, timeout: float = 600):
        super().__init__(timeout=timeout)
        self.service = service
        self.guild = guild
        self.guild_id = int(guild.id)
        self.icons = icons or {}
        self._sync_buttons(service.store.guild_log_get(self.guild_id))

    def _sync_buttons(self, cfg: dict | None):
        on = bool(cfg and cfg.get("enabled"))
        self.toggle_btn.label = "Desactivar" if on else "Activar"

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if is_guild_admin(interaction, self.service):
            return True
        await interaction.response.send_message(
            "Solo administradores del servidor pueden usar este panel.",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )
        return False

    @discord.ui.button(label="Cambiar canal", style=discord.ButtonStyle.primary, row=0)
    async def edit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        await interaction.response.send_modal(
            GuildLogsSetupModal(
                self.service,
                self.guild,
                icons=self.icons,
                fallback_channel_id=getattr(interaction.channel, "id", None),
                parent_view=self,
            )
        )

    @discord.ui.button(label="Desactivar", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.guild_log_get(self.guild_id)
        if not cfg or not cfg.get("channel_id"):
            await interaction.response.send_message(
                "Primero configura un canal con `/logs setup`.", ephemeral=True, allowed_mentions=NO_MENTIONS
            )
            return
        new_state = 0 if cfg.get("enabled") else 1
        saved = self.service.store.guild_log_upsert(self.guild_id, enabled=new_state)
        self._sync_buttons(saved)
        chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
        await interaction.response.edit_message(
            content=f"{chk}Logs del servidor **{'activados' if new_state else 'desactivados'}**.",
            embed=build_guild_logs_card(saved, getattr(self.guild, "name", "")),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="Probar log", style=discord.ButtonStyle.success, row=0)
    async def test_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._guard(interaction):
            return
        cfg = self.service.store.guild_log_get(self.guild_id)
        if not cfg or not cfg.get("channel_id") or not cfg.get("webhook_id"):
            await interaction.response.send_message(
                "No hay webhook de logs configurado. Usa `/logs setup`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        entry = await webhook.notify(
            self.service.config,
            uid=interaction.user.id,
            name=getattr(interaction.user, "name", None),
            guild_id=self.guild_id,
            channel_id=getattr(interaction.channel, "id", None),
            kind="test",
            prompt="Prueba de registro de logs del servidor.",
            model="Null",
            display_name=getattr(interaction.user, "display_name", None),
            guild_name=getattr(self.guild, "name", None),
            channel_name=getattr(interaction.channel, "name", None),
            store=self.service.store,
            owner_log=False,
        )
        if entry:
            chk = f"{self.icons.get('check')} " if self.icons.get("check") else ""
            await interaction.followup.send(
                f"{chk}Log de prueba enviado a <#{cfg['channel_id']}>.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        else:
            await interaction.followup.send(
                f"No pude enviar el log a <#{cfg['channel_id']}>. Asegúrate de que los logs estén activados y el webhook siga existiendo.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
