import asyncio
import calendar
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx

from .db import Denied
from .models import BASES, Model

log = logging.getLogger(__name__)


def _parse_ratelimit_reset(response) -> tuple[int, str]:
    """Extrae `(unix_reset_ts, motivo)` desde cabeceras/cuerpo de un HTTP 429."""
    now = int(time.time())
    headers = getattr(response, "headers", None) or {}
    text = str(getattr(response, "text", "") or "")
    low = text.lower()

    reset_ts = None
    # 1. Cabecera X-RateLimit-Reset (OpenRouter la envía en milisegundos o segundos Unix).
    raw_reset = headers.get("x-ratelimit-reset") or headers.get("X-RateLimit-Reset")
    if not raw_reset:
        try:
            data = response.json() or {}
            meta_h = ((data.get("error") or {}).get("metadata") or {}).get("headers") or {}
            raw_reset = meta_h.get("X-RateLimit-Reset") or meta_h.get("x-ratelimit-reset")
        except Exception:
            raw_reset = None
    if raw_reset:
        try:
            val = float(str(raw_reset).strip())
            if val > 10**11:
                val /= 1000.0
            if val > now:
                reset_ts = int(val)
        except ValueError:
            pass

    # 2. Retry-After en segundos.
    if reset_ts is None:
        raw_after = headers.get("retry-after") or headers.get("Retry-After")
        if raw_after:
            try:
                sec = float(str(raw_after).strip())
                if sec > 0:
                    reset_ts = now + max(10, int(sec))
            except ValueError:
                pass

    # 3. Clasificación del motivo + respaldo de medianoche UTC si es límite diario.
    if any(k in low for k in ("per-day", "daily", "free-models-per-day", "rpd")):
        if reset_ts is None:
            g = time.gmtime(now)
            reset_ts = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0)) + 86400
        reason = "límite diario gratuito del proveedor alcanzado"
    elif any(k in low for k in ("per-min", "rpm", "rate-limited upstream", "temporarily rate-limited")):
        if reset_ts is None:
            reset_ts = now + 60
        reason = "límite temporal por minuto del proveedor saturado"
    else:
        if reset_ts is None:
            reset_ts = now + 60
        reason = "límite temporal de peticiones del proveedor (429)"
    return reset_ts, reason

# DeepSeek DSML (`<｜DSML｜calls>`, `<｜DSML｜function_calls>`, `<｜｜DSML｜｜ ...>`) y Qwen `<tool_call>`.
_DSML_PIPE = r"[|｜]+"
_DSML_BLOCK_RE = re.compile(
    rf"<{_DSML_PIPE}DSML{_DSML_PIPE}\s*(?:function_calls|calls)\s*>.*?"
    rf"</{_DSML_PIPE}DSML{_DSML_PIPE}\s*(?:function_calls|calls)\s*>",
    re.S | re.I,
)
_DSML_INVOKE_RE = re.compile(
    rf"<{_DSML_PIPE}DSML{_DSML_PIPE}\s*invoke\s+name=[\"']([^\"']+)[\"']\s*>(.*?)"
    rf"</{_DSML_PIPE}DSML{_DSML_PIPE}\s*invoke\s*>",
    re.S | re.I,
)
_DSML_PARAM_RE = re.compile(
    rf"<{_DSML_PIPE}DSML{_DSML_PIPE}\s*parameter\s+name=[\"']([^\"']+)[\"'][^>]*>(.*?)"
    rf"</{_DSML_PIPE}DSML{_DSML_PIPE}\s*parameter\s*>",
    re.S | re.I,
)
_DSML_ANY_TAG_RE = re.compile(rf"</?{_DSML_PIPE}DSML{_DSML_PIPE}[^>]*>", re.I)
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S | re.I)
_FUNC_CALLS_TAG_RE = re.compile(r"<function_calls>.*?</function_calls>", re.S | re.I)
_SPECIAL_TOOL_TOKEN_RE = re.compile(
    r"<\|(?:tool_calls_section_begin|tool_calls_section_end|tool_call_begin|tool_call_end|"
    r"tool_call_argument_begin|tool_call_argument_end)\|>",
    re.I,
)
_THINK_TAG_NAMES = r"(?:think|thought|thinking|analysis|reasoning|scratchpad)"
_THINK_TAG_RE = re.compile(rf"<{_THINK_TAG_NAMES}\b[^>]*>.*?</{_THINK_TAG_NAMES}>", re.S | re.I)
_ORPHAN_CLOSE_THINK_RE = re.compile(rf"^.*?</{_THINK_TAG_NAMES}>\s*", re.S | re.I)
_UNCLOSED_THINK_RE = re.compile(rf"<{_THINK_TAG_NAMES}\b[^>]*>.*$", re.S | re.I)
_COT_LEAK_RE = re.compile(
    r"(?:(?<=[.!?¿¡])\s+|\n+)(?:"
    r"Also,\s+I\s+should\b|"
    r"The\s+memory\s+already\s+has\b|"
    r"I'm\s+stuck\s+in\s+(?:a\s+)?loop\b|"
    r"\(End\s+of\s+(?:thinking|internal)\)|"
    r"I\s+will\s+now\s+produce\s+the\s+final\b|"
    r"Okay\.\s+\d+\.\s+(?:Final|Output|Done|End|Write)\b|"
    r"\d+\.\s+(?:Output|Final|Done|End|Write)\.\s+\d+\.\s+"
    r").*$",
    re.S | re.I,
)
_NUMBERED_LOOP_RE = re.compile(
    r"(?:\b\d{1,3}\.\s+(?:Output|Final|Done|End|Write|Okay|Yes|Stop)\b\.?\s*){3,}",
    re.I,
)


def is_degenerate_loop(text: str) -> bool:
    """Detecta bucles degenerativos o fugas de monólogo interno de razonamiento."""
    raw = str(text or "")
    if not raw:
        return False
    if _NUMBERED_LOOP_RE.search(raw) or _COT_LEAK_RE.search(raw):
        return True
    if len(raw) >= 400:
        # Comprueba si un fragmento de 45 caracteres se repite >= 4 veces
        sample = raw[-240:]
        for off in range(0, min(120, len(sample) - 45), 15):
            chunk = sample[off : off + 45].strip()
            if len(chunk) >= 30 and raw.count(chunk) >= 4:
                return True
    return False


def _coerce_param(raw: str, header: str):
    val = raw.strip()
    if 'string="false"' in header.lower() or "string='false'" in header.lower():
        try:
            return json.loads(val)
        except ValueError:
            pass
    return val


def extract_inline_tool_calls(text: str) -> tuple[str, list[dict]]:
    """Extrae llamadas a herramientas embebidas en texto (DeepSeek DSML o Qwen `<tool_call>`)."""
    raw = str(text or "")
    if not raw:
        return "", []
    calls: list[dict] = []

    def _add_call(name: str, args_obj):
        clean_name = str(name or "").strip()
        if not clean_name:
            return
        if isinstance(args_obj, str):
            try:
                args_obj = json.loads(args_obj)
            except ValueError:
                args_obj = {}
        if not isinstance(args_obj, dict):
            args_obj = {}
        calls.append(
            {
                "id": f"inline_{len(calls) + 1}_{random.randint(1000, 9999)}",
                "type": "function",
                "function": {
                    "name": clean_name,
                    "arguments": json.dumps(args_obj, ensure_ascii=False),
                },
            }
        )

    for inv in _DSML_INVOKE_RE.finditer(raw):
        name, body = inv.group(1), inv.group(2)
        params = {}
        for pm in _DSML_PARAM_RE.finditer(body):
            params[pm.group(1).strip()] = _coerce_param(pm.group(2), pm.group(0))
        _add_call(name, params)

    for tc in _TOOL_CALL_TAG_RE.finditer(raw):
        try:
            obj = json.loads(tc.group(1))
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("name"):
            _add_call(obj["name"], obj.get("arguments") or obj.get("parameters") or {})

    return strip_tool_markup(raw), calls


def strip_tool_markup(text: str) -> str:
    """Elimina cualquier etiqueta cruda DSML / `<tool_call>` / `<think>` / fuga de CoT del texto."""
    cleaned = str(text or "")
    if not cleaned:
        return ""
    cleaned = _DSML_BLOCK_RE.sub("", cleaned)
    cleaned = _DSML_INVOKE_RE.sub("", cleaned)
    cleaned = _DSML_PARAM_RE.sub("", cleaned)
    cleaned = _DSML_ANY_TAG_RE.sub("", cleaned)
    cleaned = _TOOL_CALL_TAG_RE.sub("", cleaned)
    cleaned = _FUNC_CALLS_TAG_RE.sub("", cleaned)
    cleaned = _SPECIAL_TOOL_TOKEN_RE.sub("", cleaned)
    cleaned = _THINK_TAG_RE.sub("", cleaned)
    m_close = _ORPHAN_CLOSE_THINK_RE.match(cleaned)
    if m_close and "```" not in m_close.group(0):
        cleaned = cleaned[m_close.end() :]
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    m = _COT_LEAK_RE.search(cleaned)
    if m and m.start() >= 8:
        cleaned = cleaned[: m.start()]
    m2 = _NUMBERED_LOOP_RE.search(cleaned)
    if m2 and m2.start() >= 8:
        cleaned = cleaned[: m2.start()]
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def has_tool_markup(text: str) -> bool:
    raw = str(text or "")
    return bool(
        _DSML_ANY_TAG_RE.search(raw)
        or _TOOL_CALL_TAG_RE.search(raw)
        or _FUNC_CALLS_TAG_RE.search(raw)
        or _SPECIAL_TOOL_TOKEN_RE.search(raw)
    )


class ProviderError(Exception):
    def __init__(self, code="unavailable"):
        self.code = str(code)
        super().__init__("El proveedor no está disponible. Inténtalo más tarde o cambia de modelo.")


@dataclass
class Completion:
    message: dict
    model: Model
    tokens: int
    fallback: bool = False
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0


DEFAULT_REQUEST_TIMEOUT = 35.0


class LLM:
    def __init__(self, config, catalog, store, *, client=None):
        self.config, self.catalog, self.store = config, catalog, store
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(120, connect=12), trust_env=False)

    async def close(self):
        await self.client.aclose()

    def estimate(self, model, payload, max_output, *, max_context=100000):
        # One UTF-8 byte per input token is a conservative upper bound for text;
        # add protocol/tool overhead and 2x margin on published list prices.
        size = len(json.dumps(payload, ensure_ascii=False).encode())
        if size > max_context:
            raise Denied("Contexto demasiado grande; acorta la petición.")
        return (
            (
                Decimal(size + 2048) * max(model.input_price, model.reserve_input_price)
                + Decimal(max_output) * max(model.output_price, model.reserve_output_price)
            )
            * 2
            / 1000000
        )

    @staticmethod
    def resolve_reasoning(candidate, requested):
        if not requested:
            return candidate.reasoning
        efforts = tuple(getattr(candidate, "reasoning_efforts", ()) or ())
        # Refuseless /v1/models anuncia "medium" en Qwen4, pero /chat/completions solo admite off/low/high/xhigh.
        if candidate.provider == "abl" and requested == "medium":
            efforts = tuple(e for e in efforts if e != "medium")
        if not efforts:
            return "low" if (candidate.provider == "abl" and requested == "medium") else requested
        fallbacks = {
            "off": ("off", "none", "minimal", "low"),
            "none": ("none", "off", "minimal", "low"),
            "minimal": ("minimal", "low", "off", "none"),
            "low": ("low", "minimal", "off", "medium"),
            "medium": ("medium", "low", "high"),
            "high": ("high", "max", "xhigh", "medium", "low"),
            "max": ("max", "xhigh", "high", "medium"),
        }
        for option in fallbacks.get(requested, (requested,)):
            if option in efforts:
                return option
        return candidate.reasoning

    async def _post_stream(self, url, payload, headers, *, timeout, on_stream):
        """Ejecuta una petición SSE (`stream=True`) y devuelve `(error_resp_or_None, data_dict_or_None)`."""
        stream_payload = dict(payload)
        stream_payload["stream"] = True
        stream_payload["stream_options"] = {"include_usage": True}

        async def _consume(req_body):
            content_parts: list[str] = []
            tool_calls_map: dict[int, dict] = {}
            finish_reason = None
            usage = None
            extra_content = None
            last_emitted_len = 0
            async with self.client.stream(
                "POST", url, json=req_body, headers=headers, timeout=timeout
            ) as resp:
                if resp.status_code >= 400:
                    raw_bytes = await resp.aread()
                    safe_headers = [
                        (k, v)
                        for k, v in resp.headers.raw
                        if k.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")
                    ]
                    return (
                        httpx.Response(
                            resp.status_code,
                            headers=safe_headers,
                            content=raw_bytes,
                        ),
                        None,
                    )
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        if raw == "[DONE]":
                            break
                        continue
                    try:
                        chunk = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(chunk.get("usage"), dict) and chunk["usage"].get("total_tokens"):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    ch = choices[0] or {}
                    if ch.get("finish_reason"):
                        finish_reason = ch["finish_reason"]
                    delta = ch.get("delta") or {}
                    if delta.get("extra_content") and not extra_content:
                        extra_content = delta["extra_content"]
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        slot = tool_calls_map.setdefault(
                            idx,
                            {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        if tc.get("type"):
                            slot["type"] = str(tc["type"])
                        if tc.get("extra_content"):
                            slot["extra_content"] = tc["extra_content"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += str(fn["arguments"])
                    piece = delta.get("content")
                    if isinstance(piece, list):
                        piece = "".join(
                            p.get("text", "") for p in piece if isinstance(p, dict) and p.get("type") == "text"
                        )
                    if piece:
                        content_parts.append(str(piece))
                        if not tool_calls_map and on_stream is not None:
                            joined = "".join(content_parts)
                            if not has_tool_markup(joined) and not is_degenerate_loop(joined):
                                cleaned = strip_tool_markup(joined)
                                if cleaned and len(cleaned) > last_emitted_len:
                                    last_emitted_len = len(cleaned)
                                    await on_stream(cleaned)
            msg: dict = {"role": "assistant", "content": "".join(content_parts)}
            if extra_content:
                msg["extra_content"] = extra_content
            if tool_calls_map:
                msg["tool_calls"] = [tool_calls_map[i] for i in sorted(tool_calls_map)]
            data = {
                "choices": [{"message": msg, "finish_reason": finish_reason}],
                "usage": usage or {},
            }
            return None, data

        err_resp, data = await asyncio.wait_for(_consume(stream_payload), timeout=timeout)
        if err_resp is not None and err_resp.status_code == 400 and "stream_options" in err_resp.text.lower():
            stream_payload.pop("stream_options", None)
            err_resp, data = await asyncio.wait_for(_consume(stream_payload), timeout=timeout)
        return err_resp, data

    async def complete(
        self,
        uid,
        model,
        messages,
        *,
        tools=None,
        max_output=None,
        kind="ask",
        on_progress=None,
        on_stream=None,
        quota=None,
        hours=None,
        timeout=None,
        reasoning_effort=None,
        max_context=100000,
        api_key_override=None,
        skip_quota=False,
    ):
        max_output = min(max_output or self.config.answer_tokens, model.max_output)
        is_byok = bool(api_key_override)
        candidates = [model] if is_byok else ([model] + self.catalog.fallbacks(model))
        quota_models = tuple(
            dict.fromkeys((*self.catalog.group(model), *(c.key for c in candidates[1:])))
        )
        total = 0
        for index, candidate in enumerate(candidates):
            # Never silently move a paid selection to another paid model.
            cand_effort = reasoning_effort
            effort = self.resolve_reasoning(candidate, cand_effort)
            base_output = min(max_output, candidate.max_output)
            # Los tokens de razonamiento comparten max_tokens con la respuesta visible.
            if effort == "minimal":
                base_output = min(max(base_output, 900), candidate.max_output)
            elif effort and effort not in ("off", "none"):
                base_output = min(max(base_output, 2200), candidate.max_output)
            output = base_output
            max_field = candidate.max_field
            drop_reasoning = False
            req_messages = list(messages)
            nudged_no_tools = False
            for attempt in range(4):
                if not is_byok and not candidate.zero_cost and not self.catalog.fresh(candidate):
                    if index < len(candidates) - 1:
                        log.info("fallback_on_stale_catalog user=%s model=%s", uid, candidate.key)
                        break
                    raise Denied("Precios sin actualizar; inténtalo más tarde.")
                key = str(api_key_override) if is_byok else self.config.key_for(candidate.provider)
                if not key:
                    break
                payload = {
                    "model": candidate.id,
                    "messages": req_messages,
                    max_field: output,
                    "stream": False,
                }
                effort = None if drop_reasoning else self.resolve_reasoning(candidate, cand_effort)
                if effort:
                    if candidate.provider == "or":
                        if effort in ("off", "none"):
                            payload["reasoning"] = {"effort": "none", "exclude": True}
                        else:
                            payload["reasoning"] = {"effort": effort, "exclude": True}
                    elif candidate.provider == "nv":
                        if effort in ("off", "none"):
                            payload["chat_template_kwargs"] = {"enable_thinking": False}
                        else:
                            payload["reasoning_effort"] = effort
                    elif candidate.provider == "google":
                        payload["reasoning_effort"] = "none" if effort in ("off", "none") else effort
                    elif candidate.provider in ("openai", "groq"):
                        if effort not in ("off", "none"):
                            payload["reasoning_effort"] = effort
                    else:
                        payload["reasoning_effort"] = effort
                if candidate.temperature is not None:
                    payload["temperature"] = candidate.temperature
                if getattr(candidate, "frequency_penalty", None) is not None:
                    payload["frequency_penalty"] = candidate.frequency_penalty
                if tools and candidate.tools and not candidate.stateless:
                    payload["tools"] = tools
                estimate = self.estimate(candidate, payload, output, max_context=max_context)
                payload_bytes = len(json.dumps(payload, ensure_ascii=False).encode())
                estimated_prompt = max(1, payload_bytes // 3) + 1024
                ambiguous_usage = {
                    "prompt_tokens": estimated_prompt,
                    "completion_tokens": output,
                    "total_tokens": estimated_prompt + output,
                }
                or_rid = None
                if candidate.provider == "or" and candidate.zero_cost and not (is_byok or skip_quota):
                    try:
                        or_rid = self.store.openrouter_check(
                            rpm=self.config.openrouter_rpm,
                            daily=self.config.openrouter_daily,
                        )
                    except Denied:
                        if index < len(candidates) - 1:
                            log.info("fallback_on_openrouter_guard user=%s model=%s", uid, candidate.key)
                            break
                        raise
                try:
                    if on_progress:
                        await on_progress(
                            f"Consultando {candidate.label}" + (" (reintento)." if attempt else ".")
                        )
                    rid = (
                        None
                        if (is_byok or skip_quota)
                        else self.store.reserve(
                            uid,
                            estimate,
                            quota=quota,
                            hours=hours,
                            tokens=estimated_prompt + output,
                            models=quota_models,
                            kind=kind,
                        )
                    )
                    settled = rid is None
                    sent = False
                    try:
                        req_headers = {
                            "Authorization": "Bearer " + key,
                            "User-Agent": "exp-discord-bot/0.1",
                        }
                        if candidate.provider == "or":
                            req_headers["HTTP-Referer"] = "https://github.com/null"
                            req_headers["X-Title"] = "Null"
                        total_timeout = float(timeout) if timeout is not None else DEFAULT_REQUEST_TIMEOUT
                        sent = True
                        streamed_data = None
                        if on_stream is not None:
                            response, streamed_data = await self._post_stream(
                                BASES[candidate.provider] + "/chat/completions",
                                payload,
                                req_headers,
                                timeout=total_timeout,
                                on_stream=on_stream,
                            )
                        else:
                            response = await asyncio.wait_for(
                                self.client.post(
                                    BASES[candidate.provider] + "/chat/completions",
                                    json=payload,
                                    headers=req_headers,
                                    timeout=total_timeout,
                                ),
                                timeout=total_timeout,
                            )
                        if response is not None and response.status_code >= 400:
                            # Rejections before inference: no quota consumption. Server failures
                            # may be ambiguous and retain the conservative cost.
                            if rid is not None:
                                if response.status_code < 500:
                                    self.store.release(rid)
                                else:
                                    self.store.settle(
                                        rid,
                                        uid,
                                        candidate.key,
                                        ambiguous_usage,
                                        kind="error",
                                        free=candidate.zero_cost,
                                    )
                            settled = True
                            if or_rid:
                                self.store.openrouter_release(or_rid)
                                or_rid = None
                            code = response.status_code
                            log.info("request_error user=%s model=%s code=%s byok=%s", uid, candidate.key, code, is_byok)
                            if is_byok and code in (401, 403):
                                raise Denied(
                                    f"Tu clave BYOK fue rechazada por el proveedor (HTTP {code}). Revísala en `/byok`."
                                )
                            if is_byok and code == 402:
                                raise Denied(
                                    "Tu cuenta BYOK no tiene créditos suficientes en el proveedor (HTTP 402)."
                                )
                            if is_byok and code == 404:
                                raise Denied(
                                    f"El modelo `{candidate.id}` no existe o no está disponible en tu proveedor BYOK (HTTP 404)."
                                )
                            err_low = response.text.lower()
                            if code == 400 and attempt < 2:
                                if "max_completion_tokens" in err_low and max_field != "max_completion_tokens":
                                    max_field = "max_completion_tokens"
                                    continue
                                if "max_tokens" in err_low and max_field != "max_tokens":
                                    max_field = "max_tokens"
                                    continue
                            if code == 400 and "reasoning" in err_low and attempt < 2:
                                if is_byok and (effort in ("off", "none", "low") or attempt >= 1):
                                    drop_reasoning = True
                                elif effort in ("off", "none"):
                                    cand_effort = "minimal"
                                else:
                                    cand_effort = "low" if cand_effort != "low" else "off"
                                continue
                            if is_byok and code == 400:
                                raise Denied(
                                    f"El proveedor BYOK rechazó la petición para `{candidate.id}` (HTTP 400). "
                                    "Comprueba en `/byok` que el ID del modelo sea válido para chat."
                                )
                            if code == 429 and "model_requires_purchase" in response.text:
                                if index < len(candidates) - 1:
                                    break
                                raise Denied(
                                    f"{candidate.label} está bloqueado en la cuenta hasta comprar créditos."
                                )
                            if code == 429 and any(
                                k in response.text.lower()
                                for k in ("per-day", "daily", "free-models-per-day", "rpd")
                            ):
                                if index < len(candidates) - 1:
                                    log.info("fallback_on_daily_429 user=%s model=%s", uid, candidate.key)
                                    break
                                reset_ts, reason = _parse_ratelimit_reset(response)
                                raise Denied(
                                    f"Rate limit en **{candidate.label}**: {reason}.\n"
                                    f"Podrás volver a usarlo <t:{reset_ts}:R> (<t:{reset_ts}:t>) "
                                    "o cambiar a otro modelo en `/modelo`."
                                )
                            upstream_429 = code == 429 and "upstream" in response.text.lower()
                            if code == 429 or code >= 500:
                                max_retries = (
                                    1 if upstream_429 else (1 if index < len(candidates) - 1 else 3)
                                )
                                if attempt < max_retries:
                                    try:
                                        delay = float(response.headers.get("retry-after", ""))
                                    except ValueError:
                                        delay = 1.2 if upstream_429 else 2**attempt
                                    delay = min(max(delay, 0.5), 15) + random.uniform(0, 0.5)
                                    log.info(
                                        "request_retry user=%s model=%s code=%s wait=%.1f",
                                        uid,
                                        candidate.key,
                                        code,
                                        delay,
                                    )
                                    await asyncio.sleep(delay)
                                    continue
                                if code == 429 and index == len(candidates) - 1:
                                    reset_ts, reason = _parse_ratelimit_reset(response)
                                    raise Denied(
                                        f"Rate limit en **{candidate.label}**: {reason}.\n"
                                        f"Podrás volver a usarlo <t:{reset_ts}:R> (<t:{reset_ts}:t>) "
                                        "o cambiar a otro modelo en `/modelo`."
                                    )
                                break
                            if index < len(candidates) - 1:
                                log.info(
                                    "fallback_on_http_error user=%s model=%s code=%s",
                                    uid,
                                    candidate.key,
                                    code,
                                )
                                break
                            raise ProviderError(code)
                        data = streamed_data if streamed_data is not None else response.json()
                        u = data.get("usage") or {}
                        # Missing usage must never create unlimited unmetered requests.
                        if not u.get("total_tokens"):
                            u["prompt_tokens"] = int(u.get("prompt_tokens") or 0) or (
                                len(json.dumps(payload).encode()) + 2048
                            )
                            u["completion_tokens"] = int(u.get("completion_tokens") or 0) or output
                            u["total_tokens"] = u["prompt_tokens"] + u["completion_tokens"]
                        total += int(u.get("total_tokens", 0))
                        choices = data.get("choices") or []
                        choice = choices[0] if choices else {}
                        message = dict(choice.get("message") or {})
                        # Nunca exponer ni hacer fallback a reasoning_content / reasoning del proveedor.
                        message.pop("reasoning_content", None)
                        message.pop("reasoning", None)
                        content = message.get("content")
                        if isinstance(content, list):
                            content = "".join(p.get("text", "") for p in content if p.get("type") == "text")
                        raw_content = content or ""
                        leaked_markup = has_tool_markup(raw_content)
                        if (
                            tools
                            and candidate.tools
                            and not candidate.stateless
                            and not message.get("tool_calls")
                            and leaked_markup
                        ):
                            allowed_names = {
                                t.get("function", {}).get("name")
                                for t in tools
                                if isinstance(t, dict)
                            }
                            cleaned, inline_calls = extract_inline_tool_calls(raw_content)
                            valid_calls = [
                                c
                                for c in inline_calls
                                if c.get("function", {}).get("name") in allowed_names
                            ]
                            if valid_calls:
                                message["tool_calls"] = valid_calls
                                raw_content = cleaned
                        loop_detected = is_degenerate_loop(raw_content)
                        message["content"] = strip_tool_markup(raw_content)
                        if not message["content"] and not message.get("tool_calls"):
                            if rid is not None:
                                self.store.settle(
                                    rid, uid, candidate.key, u, kind="search_round", free=candidate.zero_cost
                                )
                            settled = True
                            if or_rid:
                                self.store.openrouter_release(or_rid)
                                or_rid = None
                            if on_progress:
                                await on_progress(
                                    f"Respuesta recibida: {int(u.get('total_tokens', 0)):,} tokens."
                                )
                            if leaked_markup and not nudged_no_tools and attempt < 3:
                                nudged_no_tools = True
                                req_messages.append(
                                    {
                                        "role": "user",
                                        "content": (
                                            "No hay más herramientas disponibles en este turno. "
                                            "Responde ya directamente en el idioma del usuario en texto "
                                            "plano con la información recopilada, sin etiquetas DSML ni XML."
                                        ),
                                    }
                                )
                                continue
                            if attempt == 0:
                                if kind == "mimic" and index < len(candidates) - 1:
                                    break
                                output = min(max(output * 2, 1600), candidate.max_output, 4000)
                                continue
                            if attempt == 1 and effort and effort not in ("off", "none", "minimal"):
                                cand_effort = (
                                    "off"
                                    if (
                                        not candidate.reasoning_efforts
                                        or "off" in candidate.reasoning_efforts
                                    )
                                    else "minimal"
                                )
                                continue
                            break
                        if rid is not None:
                            self.store.settle(rid, uid, candidate.key, u, kind=kind, free=candidate.zero_cost)
                        settled = True
                        if or_rid:
                            self.store.openrouter_release(or_rid)
                            or_rid = None
                        if on_progress:
                            await on_progress(
                                f"Respuesta recibida: {int(u.get('total_tokens', 0)):,} tokens."
                            )
                        log.info(
                            "request user=%s model=%s tokens=%s cost=%s",
                            uid,
                            candidate.key,
                            u.get("total_tokens"),
                            u.get("cost", "reserved"),
                        )
                        return Completion(
                            message,
                            candidate,
                            total,
                            index > 0,
                            "stop" if loop_detected else choice.get("finish_reason"),
                            int(u.get("prompt_tokens") or 0),
                            int(u.get("completion_tokens") or 0),
                        )
                    except (httpx.TransportError, TimeoutError, ValueError, KeyError, TypeError):
                        log.info("request_error user=%s model=%s code=transport_or_protocol", uid, candidate.key)
                        if attempt == 0:
                            await asyncio.sleep(random.uniform(0.5, 1.0))
                        elif index < len(candidates) - 1:
                            break
                        elif attempt < 3:
                            await asyncio.sleep(0.5 * (2**attempt) + random.uniform(0, 0.5))
                    finally:
                        if not settled and rid is not None:
                            if sent:
                                # Includes timeouts, protocol failures and cancellation after sending.
                                self.store.settle(
                                    rid,
                                    uid,
                                    candidate.key,
                                    ambiguous_usage,
                                    kind="error",
                                    free=candidate.zero_cost,
                                )
                            else:
                                self.store.release(rid)
                finally:
                    if or_rid:
                        self.store.openrouter_release(or_rid)
        raise ProviderError()
