"""Visión: describe imágenes con VLM (NVIDIA NIM -> Google AI Studio -> OpenRouter) para cualquier modelo."""

import base64
import io
import logging
import time

import httpx
from PIL import Image

from .llm import ProviderError

log = logging.getLogger(__name__)

URL = "https://integrate.api.nvidia.com/v1/chat/completions"
MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS = ("meta/muse-ember-1.1", "google/gemini-3.5-flash")
GOOGLE_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash")
MAX_IMAGES = 2
MAX_BYTES = 10 * 1024 * 1024
MAX_SIDE = 1536
TIMEOUT = 45
_NVIDIA_404_COOLDOWN_SECONDS = 900.0
_nvidia_down_until = 0.0
PROMPT = (
    "Describe esta imagen para otro modelo de texto que no puede verla: sujetos, ropa, entorno, "
    "colores, estilo y detalles relevantes. Si contiene capturas de pantalla, listas, tablas o texto "
    "legible (canciones, artistas, código, mensajes, menús), transcribe con fidelidad todo el texto "
    "visible importante. Español, máximo 220 palabras. Responde solo la descripción, sin preámbulo "
    "ni explicar el proceso."
)


class VisionError(Exception):
    pass


def clean_description(text):
    """Quita prefacios tipo «Final Polish (Spanish):» que añade el VLM."""
    text = str(text or "").strip()
    lines = text.splitlines()
    while lines:
        first = lines[0].strip().strip("*#` ")
        low = first.lower()
        if not first:
            lines.pop(0)
            continue
        if low.startswith(
            ("final polish", "spanish", "descripción", "descripcion", "image description", "analysis")
        ) or (len(first) < 55 and first.endswith(":") and not first.endswith(".")):
            lines.pop(0)
            continue
        break
    text = "\n".join(lines).strip()
    return text[:2400]


def _encode(raw):
    try:
        image = Image.open(io.BytesIO(raw))
        image = image.convert("RGB")
    except Exception:
        raise VisionError("La imagen no se pudo leer.")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


async def _describe_nvidia(client: httpx.AsyncClient, data_url: str, key: str) -> str:
    global _nvidia_down_until
    if not key or time.monotonic() < _nvidia_down_until:
        raise ProviderError("vision_nvidia_unavailable")
    payload = {
        "model": MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "max_tokens": 900,
        "temperature": 0.2,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        response = await client.post(
            URL,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            json=payload,
        )
    except httpx.HTTPError:
        raise VisionError("El modelo de visión no responde.")
    if response.status_code in (404, 410):
        _nvidia_down_until = time.monotonic() + _NVIDIA_404_COOLDOWN_SECONDS
        log.warning("vision_nvidia_404_cooldown model=%s seconds=%s", MODEL, int(_NVIDIA_404_COOLDOWN_SECONDS))
    if response.status_code != 200:
        raise ProviderError(f"vision_{response.status_code}")
    try:
        message = response.json()["choices"][0]["message"]
    except (KeyError, IndexError, ValueError):
        raise VisionError("El modelo de visión devolvió algo inválido.")
    text = clean_description(message.get("content") or message.get("reasoning_content") or "")
    if not text:
        raise VisionError("El modelo de visión no describió la imagen.")
    return text


async def _describe_google(client: httpx.AsyncClient, data_url: str, google_key: str) -> str:
    b64 = data_url.split(",", 1)[1] if "," in data_url else data_url
    last_err: Exception | None = None
    for gmodel in GOOGLE_MODELS:
        try:
            response = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{gmodel}:generateContent",
                params={"key": google_key},
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": PROMPT},
                                {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
                },
            )
            if response.status_code != 200:
                last_err = ProviderError(f"vision_google_{response.status_code}")
                continue
            parts = response.json()["candidates"][0]["content"]["parts"]
            raw_text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
            text = clean_description(raw_text)
            if text:
                return text
            last_err = VisionError("Google vision devolvió vacío.")
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as err:
            last_err = err
    raise last_err or VisionError("Google vision no disponible.")


async def _describe_openrouter(client: httpx.AsyncClient, data_url: str, openrouter_key: str) -> str:
    last_err: Exception | None = None
    for model_id in OPENROUTER_MODELS:
        try:
            response = await client.post(
                OPENROUTER_URL,
                headers={
                    "Authorization": f"Bearer {openrouter_key}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_id,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": PROMPT},
                                {"type": "image_url", "image_url": {"url": data_url}},
                            ],
                        }
                    ],
                    "max_tokens": 900,
                    "temperature": 0.2,
                },
            )
            if response.status_code != 200:
                last_err = ProviderError(f"vision_or_{response.status_code}")
                continue
            message = response.json()["choices"][0]["message"]
            raw_text = message.get("content") or message.get("reasoning_content") or ""
            text = clean_description(raw_text)
            if text:
                return text
            last_err = VisionError("OpenRouter vision devolvió vacío.")
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as err:
            last_err = err
    raise last_err or VisionError("OpenRouter vision no disponible.")


async def describe(raws, key="", *, google_key="", openrouter_key=""):
    """Devuelve una descripción por imagen con fallback NVIDIA -> Google AI Studio -> OpenRouter."""
    if not key and not google_key and not openrouter_key:
        raise VisionError("Falta la clave de visión (NVIDIA/Google/OpenRouter).")
    encoded = []
    for raw in [r for r in raws[:MAX_IMAGES] if r and len(r) <= MAX_BYTES]:
        try:
            encoded.append(_encode(raw))
        except VisionError:
            continue
    if not encoded:
        raise VisionError("No hay imágenes válidas.")
    out = []
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        for data in encoded:
            text = ""
            last_err: Exception | None = None
            providers = []
            if key:
                providers.append(("nvidia", lambda d=data: _describe_nvidia(client, d, key)))
            if google_key:
                providers.append(("google", lambda d=data: _describe_google(client, d, google_key)))
            if openrouter_key:
                providers.append(("openrouter", lambda d=data: _describe_openrouter(client, d, openrouter_key)))
            for name, fn in providers:
                try:
                    text = await fn()
                    if text:
                        break
                except (VisionError, ProviderError, httpx.HTTPError) as err:
                    last_err = err
                    log.debug("vision_provider_failed provider=%s err=%s", name, err)
            if not text:
                raise last_err or VisionError("Ningún proveedor de visión pudo describir la imagen.")
            out.append(text)
    return out
