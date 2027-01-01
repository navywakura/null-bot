"""Imágenes: generación FLUX-3, edición guiada y gráficas con Pillow.

NVIDIA solo permite editar sus imágenes de ejemplo, no las del usuario. Para no
mentir, la edición se hace recreando la imagen a partir de la descripción del
modelo de visión y aplicando el cambio pedido. Si el usuario pide juntar dos
imágenes, se componen localmente sin gastar una petición a NVIDIA.
"""

import base64
import io
import logging
import re
import socket
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
import httpx
from aiohttp.abc import AbstractResolver
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .config import ROOT
from .llm import ProviderError, strip_tool_markup
from .web import public_ip, validate_url

log = logging.getLogger(__name__)

GEN_URL = "https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux-3-image-klein"
GEN_MODEL = "black-forest-labs/flux-3-image-klein"
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_EDIT_MODELS = (
    "google/gemini-3.1-flash-image",
    "google/gemini-3.1-flash-lite-image",
)
OPENROUTER_EDIT_TIERS: dict[str, tuple[str, ...]] = {
    "rapida": ("google/gemini-3.1-flash-lite-image", "google/gemini-3.1-flash-image"),
    "alta": ("google/gemini-3.1-flash-image", "google/gemini-3.1-flash-lite-image"),
    "ultra": ("google/gemini-nano-banana-3", "google/gemini-3.1-flash-image"),
}
OPENROUTER_GEN_TIERS: dict[str, tuple[str, ...]] = {
    "rapida": ("google/gemini-3.1-flash-lite-image", "google/gemini-3.1-flash-image"),
    "gemini": ("google/gemini-3.1-flash-image", "google/gemini-3.1-flash-lite-image"),
    "ultra": ("google/gemini-nano-banana-3", "google/gemini-3.1-flash-image"),
}
ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
}
OPENROUTER_402_COOLDOWN = 600.0  # 10 min de pausa tras HTTP 402 para evitar reintentos con saldo $0
_OPENROUTER_402_COOLDOWNS: dict[str, float] = {}
VISION_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
MAX_IMAGES = 2
MAX_BYTES = 10 * 1024 * 1024
MAX_SIDE = 1024
TIMEOUT = 180
NVIDIA_RPM = 40
NVIDIA_DAILY = 10000

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif")
URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"']+", re.I)
COLLAGE_EXPLICIT_WORDS = (
    "collage",
    "lado a lado",
    "side by side",
    "uno al lado del otro",
    "una al lado de la otra",
    "cuadrícula",
    "cuadricula",
    "grid",
    "split screen",
)
JOIN_WORDS = (
    "junta",
    "juntar",
    "juntas",
    "unir",
    "une ",
    "unelas",
    "únelas",
    "combina",
    "combinar",
    "collage",
    "lado a lado",
    "pega",
    "pegar",
    "mezcla",
)


class ImageError(Exception):
    """Error controlado de generación, edición o descarga."""


def image_links(text):
    """URLs de imagen escritas en el mensaje, en orden y sin duplicados."""
    out = []
    for raw in URL_RE.findall(str(text or "")):
        url = raw.rstrip(".,;:!?)]}>")
        path = urlsplit(url).path.lower()
        if path.endswith(IMAGE_EXTENSIONS):
            if url not in out:
                out.append(url)
    return out[:MAX_IMAGES]


def attachment_urls(attachments, limit=MAX_IMAGES):
    """Adjuntos que parecen imágenes, tolerando content_type vacío."""
    out = []
    for attachment in attachments or []:
        content_type = (getattr(attachment, "content_type", None) or "").lower()
        url = getattr(attachment, "url", "") or ""
        path = urlsplit(url).path.lower()
        if url and (
            content_type.startswith("image/") or (not content_type and path.endswith(IMAGE_EXTENSIONS))
        ):
            if url not in out:
                out.append(url)
        if len(out) >= limit:
            break
    return out


def wants_collage(instruction, count, *, has_real_edit: bool = False):
    if count < 2:
        return False
    text = str(instruction or "").lower()
    words = COLLAGE_EXPLICIT_WORDS if has_real_edit else JOIN_WORDS
    return any(word in text for word in words)


def _open(raw):
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
        if not getattr(image, "is_animated", False):
            image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            return canvas
        return image.convert("RGB")
    except Exception:
        raise ImageError("La imagen no se pudo leer.")


def _jpeg(image, quality=90):
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def _prompt(prompt):
    prompt = " ".join(str(prompt or "").split())
    if not prompt:
        raise ImageError("Falta la descripción de la imagen.")
    return prompt[:1500]


REWRITE_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
REWRITE_MODELS = (
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "qwen/qwen4-35b-a3b",
)
REWRITE_SYSTEM_PROMPT = (
    "The following safe image-generation prompt triggered an overly strict keyword filter on FLUX-3 "
    "(which sometimes falsely blocks character names like 'Santa Claus' or 'Santa hat', holiday names, "
    "or proper nouns). Rewrite the prompt in clear, concrete, purely visual English describing the exact "
    "same harmless scene using physical/visual attributes instead of proper or character names "
    "(for example, 'jolly elderly man with a white beard in a red velvet winter coat with white fur trim "
    "and a red holiday cap' instead of 'Santa Claus', or 'red velvet winter cap with white fluffy trim and "
    "pom-pom' instead of 'Santa hat'). Keep it 100% family-friendly and faithful. Output ONLY the rewritten prompt."
)


async def _rewrite_for_flux_filter(prompt: str, key: str) -> str | None:
    """Reescribe un prompt ya aprobado por moderación si FLUX-3 devuelve falso positivo CONTENT_FILTERED."""
    if not key:
        return None
    from . import moderation

    for model_id in REWRITE_MODELS:
        try:
            async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                r = await client.post(
                    REWRITE_URL,
                    headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                    json={
                        "model": model_id,
                        "messages": [
                            {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                            {"role": "user", "content": prompt[:1400]},
                        ],
                        "temperature": 0.2,
                        "max_tokens": 350,
                        "chat_template_kwargs": {"enable_thinking": False},
                    },
                )
            if r.status_code == 200:
                raw_content = r.json()["choices"][0]["message"].get("content") or ""
                rewritten = strip_tool_markup(raw_content).strip().strip('"')
                if rewritten and rewritten.lower() != prompt.lower():
                    # Verificación léxica obligatoria sobre el prompt reescrito.
                    if moderation.lexical_check(rewritten).allowed:
                        return rewritten[:1500]
        except Exception:
            continue
    return None


async def _generate_nvidia_flux(prompt, key, *, width=1024, height=1024, retry_on_filter=True):
    """Genera una imagen con FLUX-3 en el nivel gratuito de NVIDIA."""
    if not key:
        raise ImageError("Falta la clave de NVIDIA.")
    clean_prompt = _prompt(prompt)
    payload = {
        "prompt": clean_prompt,
        "mode": "t2i",
        "width": int(width),
        "height": int(height),
        "steps": 32,
        "cfg_scale": 3.5,
        "samples": 1,
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(
                GEN_URL,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                json=payload,
            )
    except httpx.HTTPError:
        raise ImageError("NVIDIA no responde; inténtalo en un rato.") from None
    if response.status_code in (401, 403):
        raise ImageError("La clave de NVIDIA no es válida o no tiene permiso.")
    if response.status_code == 429:
        raise ImageError("NVIDIA limitó las peticiones; espera un momento.")
    if response.status_code != 200:
        raise ImageError(f"NVIDIA rechazó la generación (HTTP {response.status_code}).")
    try:
        artifact = (response.json().get("artifacts") or [])[0]
        finish = artifact.get("finishReason")
        if finish == "CONTENT_FILTERED":
            if retry_on_filter:
                rewritten = await _rewrite_for_flux_filter(clean_prompt, key)
                if rewritten:
                    return await _generate_nvidia_flux(
                        rewritten,
                        key,
                        width=width,
                        height=height,
                        retry_on_filter=False,
                    )
            raise ImageError(
                "El filtro interno de NVIDIA FLUX-3 bloqueó este prompt. Prueba a describirlo con otras palabras."
            )
        if finish not in (None, "SUCCESS"):
            raise ImageError("NVIDIA no terminó la imagen.")
        raw = base64.b64decode(artifact["base64"])
    except ImageError:
        raise
    except (KeyError, IndexError, ValueError, TypeError):
        raise ImageError("NVIDIA devolvió una respuesta sin imagen.") from None
    if not raw:
        raise ImageError("NVIDIA devolvió una imagen vacía.")
    return raw


async def generate(
    prompt,
    key,
    *,
    width=1024,
    height=1024,
    retry_on_filter=True,
    openrouter_key="",
    engine="auto",
    aspect_ratio=None,
):
    """Genera una imagen con FLUX-3 (NVIDIA) o Gemini Image / Nano Banana (OpenRouter)."""
    raw, _ = await generate_with_meta(
        prompt,
        key,
        width=width,
        height=height,
        retry_on_filter=retry_on_filter,
        openrouter_key=openrouter_key,
        engine=engine,
        aspect_ratio=aspect_ratio,
    )
    return raw


async def generate_with_meta(
    prompt,
    key,
    *,
    width=1024,
    height=1024,
    retry_on_filter=True,
    openrouter_key="",
    engine="auto",
    aspect_ratio=None,
) -> tuple[bytes, str]:
    """Genera una imagen y devuelve `(bytes, motor_usado)` con fallback automático entre motores."""
    clean_prompt = _prompt(prompt)
    clean_engine = str(engine or "auto").strip().lower()
    clean_ratio = str(aspect_ratio or "").strip()
    if clean_ratio in ASPECT_RATIOS:
        width, height = ASPECT_RATIOS[clean_ratio]
    else:
        clean_ratio = ""
    or_key = str(openrouter_key or "").strip()
    has_or = openrouter_edit_available(or_key)

    if clean_engine in ("gemini", "ultra", "rapida"):
        if not has_or:
            if key:
                raw = await _generate_nvidia_flux(
                    clean_prompt, key, width=width, height=height, retry_on_filter=retry_on_filter
                )
                return raw, "flux"
            raise ImageError("OpenRouter no está disponible para generar imágenes ahora mismo.")
        models = OPENROUTER_GEN_TIERS.get(clean_engine, OPENROUTER_GEN_TIERS["gemini"])
        try:
            return await generate_openrouter(
                clean_prompt,
                or_key,
                models=models,
                aspect_ratio=clean_ratio or None,
                respect_cooldown=True,
            )
        except ImageError:
            if key:
                raw = await _generate_nvidia_flux(
                    clean_prompt, key, width=width, height=height, retry_on_filter=retry_on_filter
                )
                return raw, "flux"
            raise

    # Modo auto / flux: NVIDIA FLUX-3 gratis primero, fallback automático a Gemini Flash Lite Image.
    if key:
        try:
            raw = await _generate_nvidia_flux(
                clean_prompt, key, width=width, height=height, retry_on_filter=retry_on_filter
            )
            return raw, "flux"
        except ImageError as err:
            if has_or:
                log.warning("flux_generate_fallback_to_openrouter err=%s", err)
                try:
                    return await generate_openrouter(
                        clean_prompt,
                        or_key,
                        models=OPENROUTER_GEN_TIERS["rapida"],
                        aspect_ratio=clean_ratio or None,
                        respect_cooldown=True,
                    )
                except ImageError:
                    pass
            raise
    if has_or:
        return await generate_openrouter(
            clean_prompt,
            or_key,
            models=OPENROUTER_GEN_TIERS["gemini"],
            aspect_ratio=clean_ratio or None,
            respect_cooldown=True,
        )
    raise ImageError("Falta la clave de NVIDIA.")


def _resize_jpeg_data_uri(raw: bytes, *, max_side: int = MAX_SIDE, quality: int = 90) -> str:
    """Normaliza una imagen de entrada a JPEG <= max_side px en formato data URI."""
    im = _open(raw)
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    b64 = base64.b64encode(_jpeg(im, quality=quality)).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _extract_openrouter_image_bytes(data: dict) -> bytes | None:
    """Extrae los bytes base64 de la imagen devuelta por OpenRouter (`message.images` o partes inline)."""
    msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
    for item in msg.get("images") or []:
        if not isinstance(item, dict):
            continue
        b64_raw = str(item.get("b64_json") or "").strip()
        if b64_raw:
            try:
                raw = base64.b64decode(b64_raw)
                if raw:
                    return raw
            except Exception:
                pass
        url = str(
            ((item.get("image_url") or {}).get("url") if isinstance(item.get("image_url"), dict) else item.get("url"))
            or ""
        )
        if url.startswith("data:image/") and "," in url:
            try:
                raw = base64.b64decode(url.split(",", 1)[1])
                if raw:
                    return raw
            except Exception:
                continue
    content = msg.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            b64_raw = str(part.get("b64_json") or "").strip()
            if b64_raw:
                try:
                    raw = base64.b64decode(b64_raw)
                    if raw:
                        return raw
                except Exception:
                    pass
            url = str(((part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("url")) or "")
            if url.startswith("data:image/") and "," in url:
                try:
                    raw = base64.b64decode(url.split(",", 1)[1])
                    if raw:
                        return raw
                except Exception:
                    continue
    return None


def _extract_openrouter_image_urls(data: dict) -> list[str]:
    """Extrae URLs HTTPS de imagen devueltas por OpenRouter cuando no vienen inline como data URI."""
    urls: list[str] = []
    msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
    for item in msg.get("images") or []:
        if not isinstance(item, dict):
            continue
        url = str(
            ((item.get("image_url") or {}).get("url") if isinstance(item.get("image_url"), dict) else item.get("url"))
            or ""
        ).strip()
        if url.startswith(("https://", "http://")) and url not in urls:
            urls.append(url)
    content = msg.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            url = str(
                ((part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else part.get("url"))
                or ""
            ).strip()
            if url.startswith(("https://", "http://")) and url not in urls:
                urls.append(url)
    return urls


async def _extract_openrouter_image(data: dict) -> bytes | None:
    """Extrae bytes de imagen de una respuesta OpenRouter (base64 inline o descarga HTTPS)."""
    raw = _extract_openrouter_image_bytes(data)
    if raw:
        return raw
    for url in _extract_openrouter_image_urls(data):
        try:
            downloaded = await download(url)
            if downloaded:
                return downloaded
        except Exception:
            continue
    return None


def _extract_openrouter_text_hint(data: dict) -> str:
    msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return " ".join(content.split())[:220]
    if isinstance(content, list):
        texts = [str(p.get("text") or "").strip() for p in content if isinstance(p, dict) and p.get("text")]
        return " ".join(" ".join(texts).split())[:220]
    return ""


async def _post_openrouter_image(
    or_key: str,
    model_id: str,
    messages: list[dict],
    *,
    aspect_ratio: str | None = None,
) -> httpx.Response:
    """Envía una petición multimodal de generación/edición de imagen a OpenRouter."""
    payload: dict = {
        "model": model_id,
        "modalities": ["image", "text"],
        "max_tokens": 4096,
        "messages": messages,
    }
    if aspect_ratio and aspect_ratio in ASPECT_RATIOS:
        payload["image_config"] = {"aspect_ratio": aspect_ratio}
    headers = {
        "Authorization": f"Bearer {or_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://echocore.dev/null",
        "X-Title": "Null",
    }
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
        resp = await client.post(OPENROUTER_CHAT_URL, headers=headers, json=payload)
        if resp.status_code in (400, 404) and "image_config" in payload:
            payload.pop("image_config", None)
            resp = await client.post(OPENROUTER_CHAT_URL, headers=headers, json=payload)
        return resp


def openrouter_edit_available(openrouter_key: str) -> bool:
    """True si hay clave de OpenRouter y no está en pausa temporal tras un HTTP 402."""
    key = str(openrouter_key or "").strip()
    if not key:
        return False
    until = _OPENROUTER_402_COOLDOWNS.get(key, 0.0)
    if until and time.monotonic() < until:
        return False
    if until:
        _OPENROUTER_402_COOLDOWNS.pop(key, None)
    return True


async def generate_openrouter(
    prompt: str,
    openrouter_key: str,
    *,
    models: tuple[str, ...] = OPENROUTER_GEN_TIERS["gemini"],
    aspect_ratio: str | None = None,
    respect_cooldown: bool = True,
) -> tuple[bytes, str]:
    """Genera una imagen desde texto usando Gemini Image / Nano Banana vía OpenRouter."""
    or_key = str(openrouter_key or "").strip()
    if not or_key:
        raise ImageError("Falta la clave de OpenRouter para generar imágenes.")
    if respect_cooldown and not openrouter_edit_available(or_key):
        raise ImageError("La generación con OpenRouter no está disponible temporalmente.")
    clean_prompt = _prompt(prompt)
    messages = [
        {
            "role": "user",
            "content": (
                f"Generate a high-quality, detailed image matching this exact description: {clean_prompt}. "
                "Return only the generated image with no watermarks or unwanted borders."
            ),
        }
    ]
    last_err = "No se pudo generar la imagen con Gemini Image (OpenRouter)."
    for model_id in models:
        try:
            resp = await _post_openrouter_image(
                or_key, model_id, messages, aspect_ratio=aspect_ratio
            )
        except httpx.HTTPError as err:
            log.warning("openrouter_gen_network_error model=%s err=%s", model_id, err)
            last_err = "El servicio de generación de imágenes no responde ahora mismo."
            continue
        if resp.status_code == 402:
            _OPENROUTER_402_COOLDOWNS[or_key] = time.monotonic() + OPENROUTER_402_COOLDOWN
            log.warning("openrouter_gen_http_402 model=%s", model_id)
            raise ImageError("Créditos de OpenRouter agotados temporalmente.")
        if resp.status_code in (401, 403):
            log.warning("openrouter_gen_http_auth model=%s status=%s", model_id, resp.status_code)
            raise ImageError("La clave de OpenRouter no es válida o no tiene permiso.")
        if resp.status_code == 429:
            log.warning("openrouter_gen_rate_limited model=%s", model_id)
            last_err = "El servicio de generación está saturado temporalmente. Inténtalo en unos segundos."
            continue
        if resp.status_code != 200:
            log.warning("openrouter_gen_http_error model=%s status=%s body=%s", model_id, resp.status_code, resp.text[:240])
            last_err = f"El motor de imagen rechazó la solicitud (HTTP {resp.status_code})."
            continue
        try:
            body = resp.json()
        except ValueError:
            last_err = "Respuesta inválida del motor de imagen."
            continue
        raw_out = await _extract_openrouter_image(body)
        if raw_out:
            _OPENROUTER_402_COOLDOWNS.pop(or_key, None)
            tag = "nano_banana" if "nano-banana" in model_id else ("gemini_lite" if "lite" in model_id else "gemini")
            return _jpeg(_open(raw_out), quality=92), tag
        hint = _extract_openrouter_text_hint(body)
        log.warning("openrouter_gen_no_image model=%s hint=%s", model_id, hint)
        last_err = (
            f"El modelo no devolvió ninguna imagen ({hint})."
            if hint
            else "Gemini Image no devolvió ninguna imagen."
        )
    raise ImageError(last_err)


async def edit_openrouter(
    raws: list[bytes],
    instruction: str,
    openrouter_key: str,
    *,
    models: tuple[str, ...] | None = None,
    quality: str = "alta",
    aspect_ratio: str | None = None,
    respect_cooldown: bool = False,
) -> bytes:
    """Edición real pixel-a-pixel y fusión coherente de 1-2 fotos con Gemini Image / Nano Banana vía OpenRouter."""
    or_key = str(openrouter_key or "").strip()
    if not or_key:
        raise ImageError("Falta la clave de OpenRouter para edición real de imágenes.")
    if respect_cooldown and not openrouter_edit_available(or_key):
        raise ImageError(
            "La edición real con IA no está disponible temporalmente. Inténtalo de nuevo más tarde."
        )
    target_models = models or OPENROUTER_EDIT_TIERS.get(str(quality or "alta").lower(), OPENROUTER_EDIT_MODELS)
    parts: list[dict] = []
    for raw in raws[:MAX_IMAGES]:
        parts.append({"type": "image_url", "image_url": {"url": _resize_jpeg_data_uri(raw)}})
    if len(raws) == 1:
        prompt_txt = (
            f"Edit the provided photo strictly following this instruction: {instruction}. "
            "Preserve the person's exact face, identity, facial features, expression, pose, hair, "
            "clothing, lighting, and background completely unchanged — modify ONLY what is explicitly "
            "requested. Return only the final edited image."
        )
    else:
        prompt_txt = (
            f"Seamlessly combine and merge these two photos into ONE single coherent, natural, "
            f"realistic image following this instruction: {instruction}. "
            "Preserve the exact faces, identities, appearances, and key visual details from both "
            "images naturally (do NOT make a side-by-side collage unless explicitly requested). "
            "Return only the final merged image."
        )
    parts.append({"type": "text", "text": prompt_txt})
    messages = [{"role": "user", "content": parts}]

    last_err = "No se pudo editar la imagen con Gemini Image (OpenRouter)."
    for model_id in target_models:
        try:
            resp = await _post_openrouter_image(
                or_key, model_id, messages, aspect_ratio=aspect_ratio
            )
        except httpx.HTTPError as err:
            log.warning("openrouter_edit_network_error model=%s err=%s", model_id, err)
            last_err = "El servicio de edición de imágenes no responde ahora mismo."
            continue

        if resp.status_code == 402:
            _OPENROUTER_402_COOLDOWNS[or_key] = time.monotonic() + OPENROUTER_402_COOLDOWN
            log.warning(
                "openrouter_edit_http_402 model=%s cooldown_s=%d",
                model_id,
                int(OPENROUTER_402_COOLDOWN),
            )
            raise ImageError(
                "La edición real con IA no está disponible temporalmente. Inténtalo de nuevo más tarde."
            )
        if resp.status_code in (401, 403):
            log.warning("openrouter_edit_http_auth model=%s status=%s", model_id, resp.status_code)
            raise ImageError(
                "La edición real con IA no está disponible temporalmente por un problema de configuración."
            )
        if resp.status_code == 429:
            log.warning("openrouter_edit_rate_limited model=%s", model_id)
            last_err = "El servicio de edición está temporalmente saturado. Inténtalo de nuevo en unos segundos."
            continue
        if resp.status_code != 200:
            log.warning("openrouter_edit_http_error model=%s status=%s body=%s", model_id, resp.status_code, resp.text[:240])
            last_err = "El servicio de edición de imágenes no pudo completar la solicitud ahora mismo."
            continue
        try:
            body = resp.json()
        except ValueError:
            last_err = "Respuesta inválida del servicio de edición de imágenes."
            continue
        raw_out = await _extract_openrouter_image(body)
        if raw_out:
            _OPENROUTER_402_COOLDOWNS.pop(or_key, None)
            # Re-encode limpio a JPEG para consistencia en Discord
            return _jpeg(_open(raw_out), quality=92)
        hint = _extract_openrouter_text_hint(body)
        log.warning("openrouter_edit_no_image model=%s hint=%s", model_id, hint)
        last_err = (
            f"Gemini Image no devolvió imagen editada ({hint})."
            if hint
            else "Gemini Image no devolvió ninguna imagen editada."
        )
    raise ImageError(last_err)


async def edit(
    raws,
    instruction,
    key,
    *,
    descriptions=None,
    moderate=None,
    openrouter_key="",
    quality="alta",
    aspect_ratio=None,
):
    """Edita conservando píxeles reales (Gemini Image / Nano Banana vía OpenRouter) o collage local / fallback NVIDIA."""
    raws = [raw for raw in (raws or []) if raw][:MAX_IMAGES]
    if not raws:
        raise ImageError("No hay ninguna imagen que editar.")
    instruction = " ".join(str(instruction or "").split())[:1200]
    if not instruction:
        raise ImageError("Falta decir qué cambio quieres.")
    or_key = str(openrouter_key or "").strip()
    has_real = openrouter_edit_available(or_key)
    if wants_collage(instruction, len(raws), has_real_edit=has_real):
        return collage(raws), "collage"

    if has_real:
        try:
            edited = await edit_openrouter(
                raws,
                instruction,
                or_key,
                quality=quality,
                aspect_ratio=aspect_ratio,
                respect_cooldown=True,
            )
            return edited, "edit_gemini"
        except ImageError as err:
            log.warning("openrouter_edit_fallback err=%s", err)
            if wants_collage(instruction, len(raws), has_real_edit=False):
                return collage(raws), "collage"
            if not key:
                raise
            # Si OpenRouter falla (ej. saldo agotado o fallo temporal), cae con elegancia al fallback NVIDIA.
    elif or_key and not key:
        raise ImageError(
            "La edición real con IA no está disponible temporalmente. Inténtalo de nuevo más tarde."
        )

    if not descriptions:
        from . import vision

        try:
            descriptions = await vision.describe(raws, key, openrouter_key=or_key)
        except (vision.VisionError, ProviderError) as err:
            log.warning("vision_describe_fallback_failed err=%s", err)
            raise ImageError(
                "No se pudo analizar la imagen para editarla ahora mismo. Inténtalo de nuevo."
            ) from None
    descriptions = [str(d).strip()[:900] for d in descriptions if str(d).strip()]
    if len(raws) == 1:
        base = descriptions[0] if descriptions else "a user-provided image"
        prompt = (
            f"Faithfully recreate this image: {base}. Preserve composition, lighting, colors, and style. "
            f"Requested change: {instruction}. Return only the final image with no text overlays or frames."
        )
    else:
        first = descriptions[0] if descriptions else "the first image"
        second = descriptions[1] if len(descriptions) > 1 else "the second image"
        prompt = (
            f"Combine these two elements into one coherent scene: (1) {first}. (2) {second}. "
            f"Instruction: {instruction}. Respect the look of each element and return only the final image."
        )
    if moderate is not None:
        prompt = await moderate(prompt)
    return await generate(prompt, key), "edit"


def collage(raws):
    """Pega dos imágenes lado a lado, con un fondo oscuro y sin deformarlas."""
    images = [_open(raw) for raw in (raws or []) if raw][:MAX_IMAGES]
    if len(images) < 2:
        raise ImageError("Hacen falta dos imágenes para juntarlas.")
    height = 768
    gap = 12
    resized = []
    for image in images:
        ratio = height / image.height
        width = max(1, round(image.width * ratio))
        resized.append(image.resize((width, height), Image.Resampling.LANCZOS))
    total_width = sum(image.width for image in resized) + gap
    if total_width > 2000:
        # Demasiado ancho: reduce todo manteniendo la proporción.
        scale = 2000 / total_width
        height = round(height * scale)
        resized = [
            image.resize((max(1, round(image.width * scale)), height), Image.Resampling.LANCZOS)
            for image in resized
        ]
        total_width = sum(image.width for image in resized) + gap
    canvas = Image.new("RGB", (total_width, height), (13, 16, 23))
    x = 0
    for image in resized:
        canvas.paste(image, (x, 0))
        x += image.width + gap
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def _font(size, bold=False):
    candidates = (
        (
            "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Bold.otf",
            "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-SemiBold.otf",
            str(Path.home() / ".local/share/fonts/JetBrainsMonoNerd/JetBrainsMonoNerdFontMono-Bold.ttf"),
            "/usr/share/fonts/fira-code/FiraCode-SemiBold.ttf",
            "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
        )
        if bold
        else (
            "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Regular.otf",
            "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Medium.otf",
            str(Path.home() / ".local/share/fonts/JetBrainsMonoNerd/JetBrainsMonoNerdFontMono-Regular.ttf"),
            "/usr/share/fonts/fira-code/FiraCode-Regular.ttf",
            "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
        )
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _money(value):
    value = float(value)
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 1:
        return f"{value:,.2f}"
    if value >= 0.01:
        return f"{value:,.4f}"
    return f"{value:,.8f}"


def crypto_chart(symbol, candles, *, interval="7 días"):
    """Gráfica de línea con cierres de Binance, sin dependencias externas."""
    closes, stamps = [], []
    for row in candles or []:
        try:
            closes.append(float(row[4]))
            stamps.append(int(row[0]))
        except (IndexError, TypeError, ValueError):
            continue
    if len(closes) < 2:
        raise ImageError("Binance no devolvió suficientes velas.")
    width, height = 1000, 520
    left, right, top, bottom = 92, 30, 82, 58
    plot_w, plot_h = width - left - right, height - top - bottom
    background, panel, grid, border = (255, 255, 255), (250, 250, 252), (228, 228, 232), (0, 0, 0)
    accent, green, red, muted, ink = (
        (0, 0, 0),
        (12, 138, 79),
        (212, 38, 56),
        (96, 96, 106),
        (0, 0, 0),
    )
    canvas = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((left, top, width - right, height - bottom), fill=panel, outline=border, width=1)
    low, high = min(closes), max(closes)
    pad = (high - low) * 0.08 or max(high * 0.01, 0.00000001)
    low, high = low - pad, high + pad
    span = high - low

    def y_of(value):
        return top + (high - value) / span * plot_h

    def x_of(index):
        return left + index / (len(closes) - 1) * plot_w

    for step in range(5):
        value = high - span * step / 4
        y = y_of(value)
        draw.line((left, y, width - right, y), fill=grid, width=1)
        draw.text((left - 10, y), _money(value), font=_font(14), fill=muted, anchor="rm")

    points = [(x_of(i), y_of(value)) for i, value in enumerate(closes)]
    area = points + [(points[-1][0], top + plot_h), (points[0][0], top + plot_h)]
    draw.polygon(area, fill=(236, 236, 240))
    draw.line(points, fill=accent, width=3, joint="curve")

    change = (closes[-1] - closes[0]) / closes[0] * 100 if closes[0] else 0
    color = green if change >= 0 else red
    draw.text((left, 22), f"{symbol} · {interval}", font=_font(26, True), fill=ink)
    draw.text((left, 52), _money(closes[-1]) + " USDT", font=_font(18), fill=ink)
    change_text = f"{change:+.2f} %"
    draw.text((width - right, 30), change_text, font=_font(22, True), fill=color, anchor="ra")
    draw.text(
        (width - right, 58),
        f"máx {_money(max(closes))} · mín {_money(min(closes))}",
        font=_font(13),
        fill=muted,
        anchor="ra",
    )

    labels = 5
    for step in range(labels):
        index = round((len(closes) - 1) * step / (labels - 1))
        try:
            label = time.strftime("%d/%m %H:%M", time.gmtime(stamps[index] / 1000))
        except (IndexError, ValueError, OSError):
            label = ""
        anchor = "lm" if step == 0 else ("rm" if step == labels - 1 else "mm")
        draw.text((x_of(index), height - bottom + 16), label, font=_font(12), fill=muted, anchor=anchor)
    draw.text(
        (left, height - 22),
        "Datos públicos de Binance · hora UTC · no es consejo financiero",
        font=_font(11),
        fill=muted,
    )
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()

def _compact_num(value):
    value = float(value)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return f"{int(round(value))}"


def usage_chart(daily, *, title="Uso global · Null"):
    """Gráfica de barras (mensajes e imágenes) y línea de tokens por día con Pillow."""
    rows = list(daily or [])
    if not rows:
        raise ImageError("No hay datos de uso para graficar.")
    width, height = 1000, 520
    left, right, top, bottom = 78, 34, 88, 68
    plot_w, plot_h = width - left - right, height - top - bottom
    background, panel, grid, border = (255, 255, 255), (250, 250, 252), (228, 228, 232), (0, 0, 0)
    bar_main, bar_img, line_tok, muted, ink = (
        (0, 0, 0),
        (132, 132, 144),
        (46, 46, 54),
        (96, 96, 106),
        (0, 0, 0),
    )

    canvas = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((left, top, width - right, height - bottom), fill=panel, outline=border, width=1)

    reqs = [int(r.get("requests", 0)) for r in rows]
    imgs = [int(r.get("images", 0)) for r in rows]
    toks = [int(r.get("tokens", 0)) for r in rows]
    max_count = max(max(reqs, default=0), max(imgs, default=0), 4)
    # Redondea techo del eje Y a múltiplo limpio de 4.
    y_max = ((max_count + 3) // 4) * 4
    max_tok = max(toks, default=0)

    def y_count(val):
        return top + plot_h - (val / y_max) * plot_h

    for step in range(5):
        val = y_max * (4 - step) / 4
        y = y_count(val)
        draw.line((left, y, width - right, y), fill=grid, width=1)
        draw.text((left - 10, y), str(int(round(val))), font=_font(13), fill=muted, anchor="rm")

    n = len(rows)
    slot = plot_w / n
    bar_w = max(4, min(22, int(slot * 0.34)))
    tok_points = []
    for idx, row in enumerate(rows):
        cx = left + (idx + 0.5) * slot
        r_val = reqs[idx]
        i_val = imgs[idx]
        if r_val > 0:
            y0 = y_count(r_val)
            draw.rectangle((cx - bar_w - 1, y0, cx - 1, top + plot_h), fill=bar_main)
        if i_val > 0:
            y0 = y_count(i_val)
            draw.rectangle((cx + 1, y0, cx + bar_w + 1, top + plot_h), fill=bar_img)
        if max_tok > 0:
            ty = top + plot_h - (toks[idx] / max_tok) * (plot_h * 0.92)
            tok_points.append((cx, ty))

    if len(tok_points) >= 2:
        draw.line(tok_points, fill=line_tok, width=3, joint="curve")
    for px, py in tok_points:
        draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=ink)

    # Encabezado y totales del periodo.
    sum_reqs, sum_imgs, sum_toks = sum(reqs), sum(imgs), sum(toks)
    draw.text((left, 20), title, font=_font(24, True), fill=ink)
    draw.text(
        (left, 52),
        f"Últimos {n} días (UTC) · pico diario: {max(reqs, default=0)} msg / {_compact_num(max_tok)} tok",
        font=_font(14),
        fill=muted,
    )
    draw.text(
        (width - right, 26),
        f"{sum_reqs:,} msg · {sum_imgs:,} img",
        font=_font(20, True),
        fill=ink,
        anchor="ra",
    )
    draw.text(
        (width - right, 54),
        f"{_compact_num(sum_toks)} tokens totales",
        font=_font(14, True),
        fill=ink,
        anchor="ra",
    )

    # Etiquetas del eje X espaciadas limpiamente.
    stride = max(1, (n + 7) // 8)
    for idx in range(0, n, stride):
        cx = left + (idx + 0.5) * slot
        draw.text(
            (cx, height - bottom + 14),
            str(rows[idx].get("day", "")),
            font=_font(12),
            fill=muted,
            anchor="mm",
        )
    if (n - 1) % stride != 0:
        cx = left + (n - 0.5) * slot
        draw.text(
            (cx, height - bottom + 14),
            str(rows[-1].get("day", "")),
            font=_font(12),
            fill=muted,
            anchor="mm",
        )

    # Leyenda inferior.
    ly = height - 24
    draw.rectangle((left, ly - 6, left + 12, ly + 6), fill=bar_main)
    draw.text((left + 18, ly), "Mensajes", font=_font(12), fill=ink, anchor="lm")
    draw.rectangle((left + 108, ly - 6, left + 120, ly + 6), fill=bar_img)
    draw.text((left + 126, ly), "Imágenes", font=_font(12), fill=ink, anchor="lm")
    draw.line((left + 216, ly, left + 234, ly), fill=line_tok, width=3)
    draw.text((left + 240, ly), "Tokens (tendencia)", font=_font(12), fill=ink, anchor="lm")

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def model_benchmark_chart(models, *, lang="es"):
    """Gráfica técnica blanca con acento negro puro (0px, JetBrains Mono) para `/modelo`."""
    items = [m for m in (models or []) if getattr(m, "intelligence_index", None) is not None]
    if not items:
        raise ImageError("No hay puntuaciones de benchmark disponibles.")
    n = len(items)
    width = 920
    row_h = 66
    header_h = 74
    axis_h = 26
    footer_h = 36
    height = header_h + n * row_h + axis_h + footer_h

    bg = (255, 255, 255)
    panel = (255, 255, 255)
    track = (242, 242, 245)
    grid = (230, 230, 234)
    border = (212, 212, 218)
    ink = (0, 0, 0)
    white = (255, 255, 255)
    muted = (96, 96, 106)

    code = str(lang or "es").lower()[:2]
    labels = {
        "es": ("ESCALA 0–100 · MAYOR = MEJOR", "GRATIS", "NULL // ARTIFICIAL ANALYSIS INTELLIGENCE INDEX v5 (artificialanalysis.ai)"),
        "fr": ("ÉCHELLE 0–100 · PLUS HAUT = MIEUX", "GRATUIT", "NULL // ARTIFICIAL ANALYSIS INTELLIGENCE INDEX v5 (artificialanalysis.ai)"),
        "en": ("0–100 SCALE · HIGHER = BETTER", "FREE", "NULL // ARTIFICIAL ANALYSIS INTELLIGENCE INDEX v5 (artificialanalysis.ai)"),
    }.get(code, ("ESCALA 0–100 · MAYOR = MEJOR", "GRATIS", "NULL // ARTIFICIAL ANALYSIS INTELLIGENCE INDEX v5 (artificialanalysis.ai)"))
    higher_txt, free_lbl, foot_txt = labels

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((14, 14, width - 14, height - 14), fill=panel, outline=ink, width=1)
    # Línea superior técnica de acento negro puro
    draw.rectangle((14, 14, width - 14, 17), fill=ink)

    draw.text((34, 30), "BENCHMARK // INTELLIGENCE INDEX v5 (/ 100)", font=_font(18, True), fill=ink)
    draw.text((width - 34, 34), higher_txt, font=_font(11, True), fill=muted, anchor="ra")
    draw.line((34, 62, width - 34, 62), fill=border, width=1)

    ceil_score = 100
    bar_x0 = 34
    bar_x1 = width - 118
    bar_w = bar_x1 - bar_x0
    grid_y0 = header_h
    grid_y1 = header_h + n * row_h

    # Rejilla vertical real de 0 a 100 (ticks cada 10 puntos)
    for tick in range(0, ceil_score + 1, 10):
        tx = bar_x0 + round((tick / ceil_score) * bar_w)
        draw.line((tx, grid_y0, tx, grid_y1), fill=grid, width=1)
        draw.text((tx, grid_y1 + 10), str(tick), font=_font(10), fill=muted, anchor="mm")

    for idx, m in enumerate(items):
        y_top = header_h + idx * row_h + 8
        score = float(getattr(m, "intelligence_index", 0))
        label = str(getattr(m, "label", "Modelo"))[:34]
        price = free_lbl if getattr(m, "zero_cost", False) else f"${m.input_price:g}/${m.output_price:g} · 1M"

        # Nombre + tags rectos `[FAST]` / `[UNCENSORED]` / `[VIP]` + precio
        draw.text((bar_x0, y_top), label, font=_font(14, True), fill=ink)
        bbox = draw.textbbox((bar_x0, y_top), label, font=_font(14, True))
        cur_x = bbox[2] + 10

        role_tag = str(getattr(m, "tag", "") or "").strip()
        if role_tag:
            tbbox = draw.textbbox((0, 0), role_tag, font=_font(10, True))
            tw = (tbbox[2] - tbbox[0]) + 12
            draw.rectangle((cur_x, y_top + 1, cur_x + tw, y_top + 18), fill=bg, outline=ink, width=1)
            draw.text((cur_x + tw / 2, y_top + 9), role_tag, font=_font(10, True), fill=ink, anchor="mm")
            cur_x += tw + 6

        if getattr(m, "premium", False):
            v_txt = "VIP"
            vbbox = draw.textbbox((0, 0), v_txt, font=_font(10, True))
            vw = (vbbox[2] - vbbox[0]) + 12
            draw.rectangle((cur_x, y_top + 1, cur_x + vw, y_top + 18), fill=ink, outline=ink, width=1)
            draw.text((cur_x + vw / 2, y_top + 9), v_txt, font=_font(10, True), fill=white, anchor="mm")

        draw.text((bar_x1, y_top + 2), price, font=_font(11), fill=muted, anchor="ra")

        # Barra recta afilada en negro puro (proporcional sobre 100)
        by0 = y_top + 26
        by1 = by0 + 14
        draw.rectangle((bar_x0, by0, bar_x1, by1), fill=track, outline=border, width=1)
        clamped = max(0.0, min(score, float(ceil_score)))
        fill_w = max(8, round((clamped / ceil_score) * bar_w))
        draw.rectangle((bar_x0, by0, bar_x0 + fill_w, by1), fill=ink)

        # Caja cuadrada de puntuación a la derecha (negro sólido con texto blanco, sobre 100)
        px0 = bar_x1 + 12
        px1 = width - 34
        draw.rectangle((px0, by0 - 5, px1, by1 + 5), fill=ink, outline=ink, width=1)
        draw.text(((px0 + px1) / 2, (by0 + by1) / 2), f"{score:g}/100", font=_font(12, True), fill=white, anchor="mm")

    draw.line((34, height - 38, width - 34, height - 38), fill=border, width=1)
    draw.text((34, height - 25), foot_txt, font=_font(10), fill=muted)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


_LOGO_FILES = (
    ("muse", "meta.png"),
    ("meta", "meta.png"),
    ("gemini", "google-gemini.png"),
    ("nemotron", "nvidia.png"),
    ("nvidia", "nvidia.png"),
    ("qwen", "qwen.webp"),
    ("deepseek", "deepseek.png"),
)


def _load_model_logo(model, box_size: int = 38) -> Image.Image | None:
    """Carga el logo RGBA del modelo desde `assets/logos/` escalado con proporción."""
    mid = str(getattr(model, "id", "") or "").lower()
    fname = next((fn for key, fn in _LOGO_FILES if key in mid), None)
    if not fname:
        return None
    logo_dir = Path(ROOT) / "assets" / "logos"
    path = logo_dir / fname
    if not path.is_file():
        return None
    try:
        with Image.open(path) as raw:
            logo = raw.convert("RGBA")
        logo.thumbnail((box_size, box_size), Image.Resampling.LANCZOS)
        return logo
    except Exception:
        return None


def _onboarding_summary(model, lang: str) -> str:
    """Descripción breve (1 línea) de para qué sirve cada modelo en la tarjeta de onboarding."""
    mid = str(getattr(model, "id", "") or "").lower()
    code = str(lang or "es").lower()[:2]
    table = {
        "es": {
            "meta": "Disponible en FREEMIUM · alta inteligencia y velocidad (IDX 41)",
            "deepseek-fast": "Rápido para chat diario, dudas y herramientas",
            "qwen": "Sin censura · admite tono jodedor · freemium",
            "deepseek-abl": "El mejor sin censura · tono jodedor · exclusivo PREMIUM",
            "nemotron-ultra": "Razonamiento profundo 550B · lógica y análisis · gratis",
            "nemotron-super": "Ultra-rápido 120B (NVIDIA NIM) · chat y herramientas · gratis",
            "gemini": "Ultra-rápido para chat y preguntas rápidas · gratis",
        },
        "fr": {
            "meta": "Disponible en FREEMIUM · haute intelligence et vitesse (IDX 41)",
            "deepseek-fast": "Rapide pour le chat quotidien et les outils",
            "qwen": "Sans censure · ton jodedor · freemium",
            "deepseek-abl": "Le meilleur sans censure · exclusif PREMIUM",
            "nemotron-ultra": "Raisonnement profond 550B · logique · gratuit",
            "nemotron-super": "Ultra-rapide 120B (NVIDIA NIM) · chat et outils · gratuit",
            "gemini": "Ultra-rapide pour le chat et questions rapides · gratuit",
        },
        "en": {
            "meta": "Available in FREEMIUM · high intelligence & speed (IDX 41)",
            "deepseek-fast": "Fast all-rounder for daily chat and tools",
            "qwen": "Uncensored · supports banter tone · freemium",
            "deepseek-abl": "Top uncensored model · PREMIUM exclusive",
            "nemotron-ultra": "550B deep reasoning & complex analysis · free",
            "nemotron-super": "Ultra-fast 120B (NVIDIA NIM) · quick chat & tools · free",
            "gemini": "Ultra-fast for quick chat & answers · free",
        },
    }.get(code, {})
    if "muse" in mid or "meta" in mid:
        return table.get("meta", "")
    if "gemini" in mid:
        return table.get("gemini", "")
    if "nemotron-3.5" in mid or "super-vl" in mid:
        return table.get("nemotron-super", "")
    if "nemotron" in mid:
        return table.get("nemotron-ultra", "")
    if "qwen" in mid:
        return table.get("qwen", "")
    if "deepseek" in mid and getattr(model, "uncensored", False):
        return table.get("deepseek-abl", "")
    if "deepseek" in mid:
        return table.get("deepseek-fast", "")
    return str(getattr(model, "limits", "") or "")[:64]


def model_onboarding_chart(models, *, lang="es"):
    """Tarjeta PNG compacta con los 5 modelos y sus logos reales para el onboarding inicial."""
    items = list(models or [])
    if not items:
        raise ImageError("No hay modelos disponibles para mostrar.")
    n = len(items)
    width = 920
    header_h = 74
    row_h = 76
    row_gap = 10
    footer_h = 40
    height = header_h + n * row_h + max(0, n - 1) * row_gap + footer_h + 18

    bg = (255, 255, 255)
    panel = (255, 255, 255)
    card_bg = (248, 248, 250)
    icon_bg = (255, 255, 255)
    border = (212, 212, 218)
    ink = (0, 0, 0)
    white = (255, 255, 255)
    sub_fg = (72, 72, 82)
    muted = (104, 104, 114)

    code = str(lang or "es").lower()[:2]
    ui = {
        "es": (
            "NULL // MODELOS DISPONIBLES",
            "ELIGE EN EL MENÚ INFERIOR",
            "GRATIS",
            "FREEMIUM",
            "PUEDES CAMBIAR DE MODELO EN CUALQUIER MOMENTO CON /MODELO",
        ),
        "fr": (
            "NULL // MODÈLES DISPONIBLES",
            "CHOISIS DANS LE MENU CI-DESSOUS",
            "GRATUIT",
            "FREEMIUM",
            "CHANGE DE MODÈLE À TOUT MOMENT AVEC /MODELO",
        ),
        "en": (
            "NULL // AVAILABLE MODELS",
            "PICK FROM THE MENU BELOW",
            "FREE",
            "FREEMIUM",
            "YOU CAN SWITCH MODELS ANYTIME WITH /MODELO",
        ),
    }.get(
        code,
        (
            "NULL // MODELOS DISPONIBLES",
            "ELIGE EN EL MENÚ INFERIOR",
            "GRATIS",
            "FREEMIUM",
            "PUEDES CAMBIAR DE MODELO EN CUALQUIER MOMENTO CON /MODELO",
        ),
    )
    head_left, head_right, free_lbl, freemium_lbl, foot_txt = ui

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((14, 14, width - 14, height - 14), fill=panel, outline=ink, width=1)
    draw.rectangle((14, 14, width - 14, 17), fill=ink)

    draw.text((34, 30), head_left, font=_font(17, True), fill=ink)
    draw.text((width - 34, 34), head_right, font=_font(10, True), fill=muted, anchor="ra")
    draw.line((34, 62, width - 34, 62), fill=border, width=1)

    for idx, m in enumerate(items):
        y0 = header_h + idx * (row_h + row_gap)
        y1 = y0 + row_h
        x0, x1 = 34, width - 34

        # Tarjeta afilada blanca/gris suave + banda izquierda negro puro
        draw.rectangle((x0, y0, x1, y1), fill=card_bg, outline=border, width=1)
        draw.rectangle((x0, y0, x0 + 3, y1), fill=ink)

        # Caja del logo (52x52) con el PNG/WEBP real centrado
        lx0, ly0 = x0 + 14, y0 + (row_h - 52) // 2
        lx1, ly1 = lx0 + 52, ly0 + 52
        draw.rectangle((lx0, ly0, lx1, ly1), fill=icon_bg, outline=ink, width=1)
        logo = _load_model_logo(m, box_size=36)
        if logo is not None:
            px = lx0 + (52 - logo.width) // 2
            py = ly0 + (52 - logo.height) // 2
            canvas.paste(logo, (px, py), logo)
        else:
            monogram = str(getattr(m, "label", "?"))[:2].upper()
            draw.text((lx0 + 26, ly0 + 26), monogram, font=_font(16, True), fill=ink, anchor="mm")

        # Nombre + tags [FAST]/[UNCENSORED]/[REASONING] + VIP
        tx = lx1 + 16
        label = str(getattr(m, "label", "Modelo"))[:34]
        draw.text((tx, y0 + 15), label, font=_font(15, True), fill=ink)
        bbox = draw.textbbox((tx, y0 + 15), label, font=_font(15, True))
        cur_x = bbox[2] + 10

        role_tag = str(getattr(m, "tag", "") or "").strip()
        if role_tag:
            tbbox = draw.textbbox((0, 0), role_tag, font=_font(10, True))
            tw = (tbbox[2] - tbbox[0]) + 12
            draw.rectangle((cur_x, y0 + 16, cur_x + tw, y0 + 33), fill=bg, outline=ink, width=1)
            draw.text((cur_x + tw / 2, y0 + 24), role_tag, font=_font(10, True), fill=ink, anchor="mm")
            cur_x += tw + 6

        if getattr(m, "premium", False):
            vbbox = draw.textbbox((0, 0), "VIP", font=_font(10, True))
            vw = (vbbox[2] - vbbox[0]) + 12
            draw.rectangle((cur_x, y0 + 16, cur_x + vw, y0 + 33), fill=ink, outline=ink, width=1)
            draw.text((cur_x + vw / 2, y0 + 24), "VIP", font=_font(10, True), fill=white, anchor="mm")

        # Línea descriptiva breve
        summary = _onboarding_summary(m, code)[:64]
        draw.text((tx, y0 + 44), summary, font=_font(11), fill=sub_fg)

        # Telemetría compacta a la derecha
        if getattr(m, "premium", False):
            tier_txt = "PREMIUM"
        elif getattr(m, "zero_cost", False):
            tier_txt = free_lbl
        else:
            tier_txt = freemium_lbl
        draw.text((x1 - 16, y0 + 17), tier_txt, font=_font(12, True), fill=ink, anchor="ra")

        idx_v = getattr(m, "intelligence_index", None)
        spd_v = getattr(m, "token_speed", None)
        if idx_v is not None and spd_v is not None:
            meta_txt = f"IDX {idx_v:g}/100 · {spd_v:g} t/s"
        elif idx_v is not None:
            meta_txt = f"IDX {idx_v:g}/100"
        else:
            meta_txt = ""
        if meta_txt:
            draw.text((x1 - 16, y0 + 44), meta_txt, font=_font(11), fill=muted, anchor="ra")

    draw.line((34, height - 38, width - 34, height - 38), fill=border, width=1)
    draw.text((34, height - 25), foot_txt, font=_font(10), fill=muted)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def model_detail_chart(model, *, lang="es"):
    """Tarjeta PNG técnica (sin bordes redondeados, JetBrains Mono) con 3 gráficas individuales:
    01 Inteligencia · 02 Token Speed · 03 Conversación.
    """
    if model is None:
        raise ImageError("Modelo no disponible.")
    code = str(lang or "es").lower()[:2]
    ui = {
        "es": {
            "intel": "01 // INTELIGENCIA",
            "intel_sub": "Intelligence Index v5",
            "speed": "02 // VELOCIDAD",
            "speed_sub": "Token speed salida",
            "conv": "03 // CONVERSACIÓN",
            "conv_sub": "Fluidez y coherencia",
            "free": "GRATIS ($0)",
            "footer": "PERFIL DEL MODELO SELECCIONADO // ESCALA RELATIVA DE REFERENCIA",
        },
        "fr": {
            "intel": "01 // INTELLIGENCE",
            "intel_sub": "Intelligence Index v5",
            "speed": "02 // VITESSE",
            "speed_sub": "Débit de tokens",
            "conv": "03 // CONVERSATION",
            "conv_sub": "Fluidité et cohérence",
            "free": "GRATUIT ($0)",
            "footer": "PROFIL DU MODÈLE SÉLECTIONNÉ // ÉCHELLE DE RÉFÉRENCE",
        },
        "en": {
            "intel": "01 // INTELLIGENCE",
            "intel_sub": "Intelligence Index v5",
            "speed": "02 // TOKEN SPEED",
            "speed_sub": "Output throughput",
            "conv": "03 // CONVERSATION",
            "conv_sub": "Natural chat quality",
            "free": "FREE ($0)",
            "footer": "SELECTED MODEL TELEMETRY // RELATIVE REFERENCE SCALE",
        },
    }.get(code)
    if ui is None:
        ui = {
            "intel": "01 // INTELIGENCIA",
            "intel_sub": "Intelligence Index v5",
            "speed": "02 // VELOCIDAD",
            "speed_sub": "Token speed salida",
            "conv": "03 // CONVERSACIÓN",
            "conv_sub": "Fluidez y coherencia",
            "free": "GRATIS ($0)",
            "footer": "PERFIL DEL MODELO SELECCIONADO // ESCALA RELATIVA DE REFERENCIA",
        }

    raw_intel = getattr(model, "intelligence_index", None)
    intel = float(raw_intel) if raw_intel is not None else None
    speed = float(getattr(model, "token_speed", None) or 120)
    conv = float(getattr(model, "conversation_score", None) or 80)

    width, height = 960, 380
    bg = (255, 255, 255)
    panel = (255, 255, 255)
    subpanel = (248, 248, 250)
    cell_off = (228, 228, 234)
    border = (212, 212, 218)
    ink = (0, 0, 0)
    white = (255, 255, 255)
    muted = (96, 96, 106)

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((14, 14, width - 14, height - 14), fill=panel, outline=ink, width=1)
    draw.rectangle((14, 14, width - 14, 17), fill=ink)

    # Cabecera del modelo
    label = str(getattr(model, "label", "Modelo"))[:38]
    draw.text((34, 30), label, font=_font(20, True), fill=ink)
    bbox = draw.textbbox((34, 30), label, font=_font(20, True))
    cur_x = min(bbox[2] + 14, width - 310)

    role_tag = str(getattr(model, "tag", "") or "").strip()
    if role_tag:
        tbbox = draw.textbbox((0, 0), role_tag, font=_font(11, True))
        tw = (tbbox[2] - tbbox[0]) + 14
        draw.rectangle((cur_x, 31, cur_x + tw, 52), fill=bg, outline=ink, width=1)
        draw.text((cur_x + tw / 2, 41), role_tag, font=_font(11, True), fill=ink, anchor="mm")
        cur_x += tw + 8

    if getattr(model, "premium", False):
        v_txt = "VIP"
        vbbox = draw.textbbox((0, 0), v_txt, font=_font(11, True))
        vw = (vbbox[2] - vbbox[0]) + 14
        draw.rectangle((cur_x, 31, cur_x + vw, 52), fill=ink, outline=ink, width=1)
        draw.text((cur_x + vw / 2, 41), v_txt, font=_font(11, True), fill=white, anchor="mm")

    price = ui["free"] if getattr(model, "zero_cost", False) else f"${model.input_price:g}/${model.output_price:g} · 1M"
    draw.text((width - 34, 35), price, font=_font(12), fill=muted, anchor="ra")
    draw.line((34, 68, width - 34, 68), fill=border, width=1)

    intel_panel = (
        (ui["intel"], ui["intel_sub"], f"{intel:g}", "/ 100", min(intel / 100.0, 1.0), ink)
        if intel is not None
        else (ui["intel"], ui["intel_sub"], "N/A", "", 0.0, ink)
    )
    panels = [
        intel_panel,
        (ui["speed"], ui["speed_sub"], f"{speed:g}", "tok/s", min(speed / 200.0, 1.0), ink),
        (ui["conv"], ui["conv_sub"], f"{conv:g}", "/ 100", min(conv / 100.0, 1.0), ink),
    ]

    gap = 16
    margin_x = 34
    panel_w = (width - margin_x * 2 - gap * 2) // 3
    py0, py1 = 86, height - 50

    for i, (title, sub, val_txt, unit_txt, ratio, color) in enumerate(panels):
        px0 = margin_x + i * (panel_w + gap)
        px1 = px0 + panel_w
        draw.rectangle((px0, py0, px1, py1), fill=subpanel, outline=border, width=1)
        # Regla superior de acento negro puro
        draw.rectangle((px0, py0, px1, py0 + 2), fill=color)

        draw.text((px0 + 18, py0 + 18), title, font=_font(12, True), fill=color)
        draw.text((px0 + 18, py0 + 38), sub, font=_font(11), fill=muted)

        # Lectura numérica grande estilo terminal
        draw.text((px0 + 18, py0 + 76), val_txt, font=_font(44, True), fill=ink)
        vbbox = draw.textbbox((px0 + 18, py0 + 76), val_txt, font=_font(44, True))
        draw.text((vbbox[2] + 8, py0 + 102), unit_txt, font=_font(14), fill=muted)

        # Barra segmentada técnica de 20 celdas rectas
        bx0, bx1 = px0 + 18, px1 - 18
        by0, by1 = py1 - 54, py1 - 30
        n_cells = 20
        cell_gap = 3
        cell_w = (bx1 - bx0 - cell_gap * (n_cells - 1)) / n_cells
        lit = 0 if ratio <= 0 else max(1, round(n_cells * max(0.0, min(ratio, 1.0))))
        for c in range(n_cells):
            cx0 = round(bx0 + c * (cell_w + cell_gap))
            cx1 = round(cx0 + cell_w)
            draw.rectangle((cx0, by0, cx1, by1), fill=color if c < lit else cell_off)

        pct = round(max(0.0, min(ratio, 1.0)) * 100)
        draw.text((bx0, py1 - 18), "0%", font=_font(10), fill=muted)
        draw.text(((bx0 + bx1) / 2, py1 - 18), f"{pct}%", font=_font(10, True), fill=ink, anchor="ma")
        draw.text((bx1, py1 - 18), "100%", font=_font(10), fill=muted, anchor="ra")

    draw.text((34, height - 30), ui["footer"], font=_font(10), fill=muted)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def custom_chart(title, labels, values, *, kind="bar", ylabel=""):
    """Gráfica personalizada (barras o línea) generada desde `/agent` con Pillow."""
    clean_labels = [str(x)[:18] for x in (labels or [])][:24]
    clean_vals = []
    for v in (values or [])[: len(clean_labels)]:
        try:
            clean_vals.append(float(v))
        except (TypeError, ValueError):
            clean_vals.append(0.0)
    if len(clean_vals) < 2:
        raise ImageError("Se necesitan al menos 2 puntos para dibujar una gráfica.")
    clean_labels = clean_labels[: len(clean_vals)]

    width, height = 960, 500
    left, right, top, bottom = 84, 34, 78, 66
    plot_w, plot_h = width - left - right, height - top - bottom
    bg, panel, grid, border = (255, 255, 255), (250, 250, 252), (228, 228, 232), (0, 0, 0)
    accent, ink, muted = (0, 0, 0), (0, 0, 0), (96, 96, 106)

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((left, top, width - right, height - bottom), fill=panel, outline=border, width=1)

    lo = min(0.0, min(clean_vals)) if kind == "bar" else min(clean_vals)
    hi = max(clean_vals)
    pad = (hi - lo) * 0.12 or max(abs(hi) * 0.1, 1.0)
    if kind != "bar":
        lo -= pad
    hi += pad
    span = hi - lo or 1.0

    def y_of(v):
        return top + (hi - v) / span * plot_h

    for step in range(5):
        v = hi - span * step / 4
        y = y_of(v)
        draw.line((left, y, width - right, y), fill=grid, width=1)
        draw.text((left - 10, y), _compact_num(v) if abs(v) >= 1000 else f"{v:.2g}", font=_font(13), fill=muted, anchor="rm")

    n = len(clean_vals)
    slot = plot_w / n
    if kind == "line":
        pts = [(left + (i + 0.5) * slot, y_of(v)) for i, v in enumerate(clean_vals)]
        draw.line(pts, fill=accent, width=3, joint="curve")
        for px, py in pts:
            draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=accent)
    else:
        bw = max(8, min(48, int(slot * 0.6)))
        y_zero = y_of(0.0)
        for i, v in enumerate(clean_vals):
            cx = left + (i + 0.5) * slot
            yv = y_of(v)
            draw.rectangle(
                (cx - bw / 2, min(yv, y_zero), cx + bw / 2, max(yv, y_zero)),
                fill=accent,
            )

    stride = max(1, (n + 7) // 8)
    for i in range(0, n, stride):
        cx = left + (i + 0.5) * slot
        draw.text((cx, height - bottom + 16), clean_labels[i], font=_font(12), fill=muted, anchor="mm")

    draw.text((left, 22), str(title or "Gráfica")[:64], font=_font(23, True), fill=ink)
    if ylabel:
        draw.text((left, 50), str(ylabel)[:40], font=_font(13), fill=muted)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def compare_chart(series_list, *, title="Evolución financiera"):
    """Dibuja 1 serie (precio real) o 2 series normalizadas (% cambio) con Pillow."""
    valid = [(str(name), [(str(x), float(y)) for x, y in pts]) for name, pts in (series_list or []) if len(pts) >= 2]
    if not valid:
        raise ImageError("No hay suficientes puntos financieros para graficar.")

    normalized = len(valid) >= 2
    width, height = 1000, 520
    left, right, top, bottom = 84, 34, 82, 64
    plot_w, plot_h = width - left - right, height - top - bottom
    bg, panel, grid, border = (255, 255, 255), (250, 250, 252), (228, 228, 232), (0, 0, 0)
    colors = [(0, 0, 0), (110, 110, 122), (165, 165, 176)]
    ink, muted = (0, 0, 0), (96, 96, 106)

    plotted = []
    for name, pts in valid[:2]:
        base = pts[0][1] or 1.0
        vals = [((v - base) / base * 100.0) if normalized else v for _, v in pts]
        plotted.append((name, [x for x, _ in pts], vals, pts[-1][1], (pts[-1][1] - base) / base * 100.0))

    all_vals = [v for _, _, vals, _, _ in plotted for v in vals]
    lo, hi = min(all_vals), max(all_vals)
    pad = (hi - lo) * 0.1 or 1.0
    lo, hi = lo - pad, hi + pad
    span = hi - lo or 1.0

    def y_of(v):
        return top + (hi - v) / span * plot_h

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((left, top, width - right, height - bottom), fill=panel, outline=border, width=1)

    for step in range(5):
        v = hi - span * step / 4
        y = y_of(v)
        draw.line((left, y, width - right, y), fill=grid, width=1)
        lbl = f"{v:+.1f}%" if normalized else _money(v)
        draw.text((left - 10, y), lbl, font=_font(13), fill=muted, anchor="rm")

    for idx, (name, labels, vals, last_raw, chg) in enumerate(plotted):
        color = colors[idx % len(colors)]
        n = len(vals)
        pts = [(left + i / max(1, n - 1) * plot_w, y_of(v)) for i, v in enumerate(vals)]
        draw.line(pts, fill=color, width=3, joint="curve")
        if idx == 0:
            for step in range(5):
                pos = round((n - 1) * step / 4)
                anchor = "lm" if step == 0 else ("rm" if step == 4 else "mm")
                draw.text((pts[pos][0], height - bottom + 15), labels[pos], font=_font(12), fill=muted, anchor=anchor)

    draw.text((left, 20), title[:64], font=_font(24, True), fill=ink)
    summary = "  ·  ".join(f"{name}: {_money(last_raw)} ({chg:+.2f}%)" for name, _, _, last_raw, chg in plotted)
    draw.text((left, 52), summary[:95], font=_font(14), fill=muted)

    ly = height - 22
    lx = left
    for idx, (name, _, _, _, _) in enumerate(plotted):
        color = colors[idx % len(colors)]
        draw.line((lx, ly, lx + 20, ly), fill=color, width=3)
        draw.text((lx + 26, ly), name, font=_font(12, True), fill=ink, anchor="lm")
        lx += 130
    draw.text(
        (width - right, ly),
        "Datos públicos · no es consejo financiero",
        font=_font(11),
        fill=muted,
        anchor="rm",
    )
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


class _PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        import asyncio

        entries = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, family=family
        )
        if not entries or any(not public_ip(e[4][0]) for e in entries):
            raise OSError("DNS no público")
        return [
            {
                "hostname": host,
                "host": e[4][0],
                "port": port,
                "family": e[0],
                "proto": e[2],
                "flags": socket.AI_NUMERICHOST,
            }
            for e in entries
        ]

    async def close(self):
        pass


async def download(url, *, timeout=20):
    """Descarga una imagen con protección SSRF, límite de tamaño y validación."""
    connector = aiohttp.TCPConnector(resolver=_PublicResolver(), use_dns_cache=False)
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    headers = {"User-Agent": "Null/2.2 (+imagenes)", "Accept": "image/*"}
    async with aiohttp.ClientSession(
        connector=connector,
        trust_env=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=client_timeout,
        headers=headers,
    ) as session:
        for hop in range(4):
            try:
                url = validate_url(url)
            except ValueError:
                raise ImageError("Esa URL de imagen no es válida.") from None
            try:
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        if hop == 3 or "Location" not in response.headers:
                            raise ImageError("Demasiadas redirecciones en la imagen.")
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if response.status != 200:
                        raise ImageError("No se pudo descargar la imagen.")
                    content_type = (response.headers.get("Content-Type") or "").split(";")[0].lower()
                    if content_type and not (
                        content_type.startswith("image/") or content_type == "application/octet-stream"
                    ):
                        raise ImageError("El enlace no apunta a una imagen.")
                    if response.content_length is not None and response.content_length > MAX_BYTES:
                        raise ImageError("La imagen pesa demasiado (máximo 10 MB).")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(32768):
                        body.extend(chunk)
                        if len(body) > MAX_BYTES:
                            raise ImageError("La imagen pesa demasiado (máximo 10 MB).")
                    raw = bytes(body)
            except ImageError:
                raise
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                log.warning("image_download_failed url=%s err=%s", url, err)
                if "dns no público" in str(err).lower():
                    raise ImageError("Esa URL de imagen no es pública o no es válida.") from None
                raise ImageError("No se pudo descargar la imagen desde ese enlace.") from None
            try:
                with Image.open(io.BytesIO(raw)) as check:
                    check.verify()
            except Exception:
                raise ImageError("El enlace no contiene una imagen válida.") from None
            return raw
    raise ImageError("No se pudo descargar la imagen.")


async def download_many(urls, *, limit=MAX_IMAGES):
    """Descarga hasta `limit` imágenes; las que fallen se omiten."""
    out = []
    for url in (urls or [])[:limit]:
        try:
            out.append(await download(url))
        except (ImageError, aiohttp.ClientError, TimeoutError, OSError):
            continue
    return out


__all__ = [
    "GEN_MODEL",
    "MAX_IMAGES",
    "NVIDIA_DAILY",
    "NVIDIA_RPM",
    "ImageError",
    "attachment_urls",
    "collage",
    "compare_chart",
    "crypto_chart",
    "custom_chart",
    "download",
    "download_many",
    "edit",
    "generate",
    "image_links",
    "model_benchmark_chart",
    "model_detail_chart",
    "model_onboarding_chart",
    "openrouter_edit_available",
    "usage_chart",
    "wants_collage",
]
