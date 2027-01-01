"""Transcripción de notas de voz (.ogg) y adjuntos de audio mediante Groq Whisper (`whisper-large-v3-turbo`)."""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path

import discord
import httpx

log = logging.getLogger(__name__)

GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_AUDIO_MODEL = "whisper-large-v3-turbo"
GROQ_AUDIO_MODELS = ("whisper-large-v3-turbo", "whisper-large-v3")
GROQ_AUDIO_PROMPT = (
    "Notas de voz en español e inglés sobre programación, Linux, Fedora, Discord, "
    "Python, SQLite, WAL, Docker, APIs, GPU, Git, servidores y tecnología."
)
GOOGLE_AUDIO_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
OPENAI_TRANSCRIPTION_URL = "https://api.openai.com/v1/audio/transcriptions"
OPENAI_AUDIO_MODEL = "gpt-4o-mini-transcribe"

MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB (Groq admite hasta 25 MB)
GEMINI_MAX_INLINE_BYTES = 14 * 1024 * 1024  # Base64 de >14 MiB excede el tope de 20 MB inline de Gemini
AUDIO_EXTENSIONS = (".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".webm", ".flac")
_EXT_MIME: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}


class AudioError(Exception):
    """Error seguro y legible para el usuario al procesar una nota de voz."""


class NoSpeechError(AudioError):
    """El audio no contenía voz entendible (p. ej. segmento en silencio)."""


@dataclass(frozen=True)
class AudioResult:
    text: str
    duration: float = 0.0
    language: str = ""
    provider: str = "Groq Whisper"


def is_audio_attachment(att, *, is_voice_flag: bool = False) -> bool:
    """True si el adjunto es una nota de voz de Discord (.ogg) o un archivo de audio soportado."""
    if att is None:
        return False
    is_vm = getattr(att, "is_voice_message", None)
    if callable(is_vm):
        try:
            if is_vm():
                return True
        except Exception:
            pass
    if is_voice_flag:
        return True
    ctype = str(getattr(att, "content_type", "") or "").lower().split(";", 1)[0].strip()
    if ctype.startswith("audio/"):
        return True
    fname = str(getattr(att, "filename", "") or "").lower()
    return fname.endswith(AUDIO_EXTENSIONS)


def find_audio_attachment(message):
    """Devuelve el primer adjunto de audio / nota de voz del mensaje, o `None`."""
    attachments = getattr(message, "attachments", None) or ()
    if not attachments:
        return None
    flags = getattr(message, "flags", None)
    voice_flag = bool(getattr(flags, "voice", False))
    for att in attachments:
        if is_audio_attachment(att, is_voice_flag=voice_flag):
            return att
    return None


def validate_audio_attachment(
    att, *, max_seconds: int = 90, max_bytes: int = MAX_AUDIO_BYTES, is_premium: bool = False
) -> float:
    """Valida tamaño y duración antes de descargar. Devuelve la duración estimada en segundos."""
    size = int(getattr(att, "size", 0) or 0)
    if size > max_bytes:
        mb = max_bytes // (1024 * 1024)
        raise AudioError(f"El audio supera el límite de **{mb} MB**.")
    dur_raw = getattr(att, "duration", None)
    dur = float(dur_raw) if dur_raw is not None else 0.0
    if dur > float(max_seconds):
        extra = "" if is_premium else " En `[PREMIUM]` puedes enviar audios de hasta **5 min**."
        raise AudioError(
            f"El audio dura **{int(round(dur))} s** y tu límite actual es de **{max_seconds} s**.{extra}"
        )
    return dur


async def download_audio(att, *, max_bytes: int = MAX_AUDIO_BYTES) -> bytes:
    """Descarga los bytes del adjunto de Discord con tope estricto de tamaño."""
    reader = getattr(att, "read", None)
    try:
        if callable(reader):
            raw = await reader()
        else:
            url = str(getattr(att, "url", "") or "")
            if not url.startswith("https://"):
                raise AudioError("No pude descargar el audio adjunto.")
            async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                r = await client.get(url)
                r.raise_for_status()
                raw = r.content
    except AudioError:
        raise
    except (discord.HTTPException, httpx.HTTPError, TimeoutError, OSError) as err:
        log.warning("audio_download_failed err=%s", err)
        raise AudioError("No pude descargar el audio adjunto. Inténtalo de nuevo.") from None
    if not raw:
        raise AudioError("El archivo de audio está vacío.")
    if len(raw) > max_bytes:
        mb = max_bytes // (1024 * 1024)
        raise AudioError(f"El audio supera el límite de **{mb} MB**.")
    return raw


def _normalized_upload(filename: str, content_type: str) -> tuple[str, str]:
    fname = str(filename or "voice-message.ogg").strip() or "voice-message.ogg"
    low = fname.lower()
    if low.endswith(".opus") or low.endswith(".oga"):
        fname = fname.rsplit(".", 1)[0] + ".ogg"
    elif not any(low.endswith(ext) for ext in AUDIO_EXTENSIONS):
        fname = "voice-message.ogg"
    ctype = str(content_type or "").split(";", 1)[0].strip().lower()
    if not ctype.startswith("audio/"):
        ext = Path(fname).suffix.lower()
        ctype = _EXT_MIME.get(ext, "audio/ogg")
    return fname, ctype


def _classify_http_status(status: int) -> str:
    if status == 429:
        return "rate_limit"
    if status in (401, 403):
        return "auth"
    if status == 413:
        return "too_large"
    if status == 400:
        return "bad_request"
    return "upstream"


def _friendly_audio_error(kind: str) -> str:
    if kind == "rate_limit":
        return "El servicio de transcripción está temporalmente saturado. Inténtalo de nuevo en unos segundos."
    if kind == "auth":
        return "El servicio de transcripción no está disponible temporalmente por un problema de configuración."
    if kind == "too_large":
        return "El archivo de audio es demasiado grande para el servicio de transcripción."
    if kind == "bad_request":
        return "No se pudo procesar el formato de este audio."
    if kind == "timeout":
        return "El servicio de transcripción tardó demasiado en responder. Inténtalo de nuevo."
    return "No pude transcribir el audio ahora mismo. Inténtalo de nuevo en unos momentos."


async def transcribe(
    raw: bytes,
    *,
    filename: str = "voice-message.ogg",
    content_type: str = "audio/ogg",
    groq_key: str = "",
    google_key: str = "",
    openai_key: str = "",
    language: str | None = None,
    prompt: str | None = GROQ_AUDIO_PROMPT,
    timeout: float = 25.0,
    client: httpx.AsyncClient | None = None,
    allow_empty: bool = False,
) -> AudioResult:
    """Transcribe bytes de audio (.ogg/Opus, etc.) usando Groq Whisper con fallback gratis a Gemini."""
    if not raw:
        raise AudioError("El audio está vacío.")
    if not groq_key and not google_key and not openai_key:
        raise AudioError("La transcripción de audio no está configurada en este bot.")

    fname, ctype = _normalized_upload(filename, content_type)
    prompt_text = str(prompt).strip() if prompt else ""
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=timeout, trust_env=False)

    last_err_kind = "upstream"
    try:
        if groq_key:
            for g_model in GROQ_AUDIO_MODELS:
                data_fields = {
                    "model": g_model,
                    "response_format": "verbose_json",
                    "temperature": "0",
                }
                if language and len(language) == 2:
                    data_fields["language"] = language.lower()
                if prompt_text:
                    data_fields["prompt"] = prompt_text
                try:
                    r = await client.post(
                        GROQ_TRANSCRIPTION_URL,
                        headers={"Authorization": f"Bearer {groq_key}"},
                        data=data_fields,
                        files={"file": (fname, raw, ctype)},
                    )
                    if r.status_code == 200:
                        payload = r.json()
                        text = " ".join(str(payload.get("text") or "").split()).strip()
                        if not text:
                            if allow_empty:
                                return AudioResult(
                                    text="",
                                    duration=float(payload.get("duration") or 0.0),
                                    language=str(payload.get("language") or ""),
                                    provider="Groq Whisper",
                                )
                            raise NoSpeechError("No se detectó voz entendible en el audio.")
                        return AudioResult(
                            text=text,
                            duration=float(payload.get("duration") or 0.0),
                            language=str(payload.get("language") or ""),
                            provider="Groq Whisper",
                        )
                    last_err_kind = _classify_http_status(r.status_code)
                    log.warning(
                        "groq_audio_http model=%s status=%s body=%s",
                        g_model,
                        r.status_code,
                        str(getattr(r, "text", ""))[:200],
                    )
                    if r.status_code in (400, 401, 403, 413):
                        break
                except AudioError:
                    raise
                except Exception as err:
                    last_err_kind = "timeout" if isinstance(err, (TimeoutError, httpx.TimeoutException)) else "upstream"
                    log.warning("groq_audio_failed model=%s err=%s", g_model, err)

        if google_key:
            if len(raw) > GEMINI_MAX_INLINE_BYTES:
                log.warning("gemini_audio_skipped_too_large bytes=%s", len(raw))
                if not groq_key:
                    last_err_kind = "too_large"
            else:
                try:
                    b64 = base64.b64encode(raw).decode("ascii")
                    r = await client.post(
                        GOOGLE_AUDIO_URL,
                        headers={"x-goog-api-key": google_key},
                        json={
                            "contents": [
                                {
                                    "parts": [
                                        {
                                            "text": (
                                                "Transcribe verbatim the spoken audio in its original language. "
                                                "Output ONLY the transcription text, no explanations or quotes."
                                            )
                                        },
                                        {"inline_data": {"mime_type": ctype, "data": b64}},
                                    ]
                                }
                            ]
                        },
                    )
                    if r.status_code == 200:
                        payload = r.json()
                        parts = (((payload.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                        text = " ".join(" ".join(str(p.get("text") or "") for p in parts).split()).strip()
                        if not text:
                            if allow_empty:
                                return AudioResult(
                                    text="",
                                    duration=0.0,
                                    language=language or "",
                                    provider="Gemini Audio",
                                )
                            raise NoSpeechError("No se detectó voz entendible en el audio.")
                        return AudioResult(
                            text=text,
                            duration=0.0,
                            language=language or "",
                            provider="Gemini Audio",
                        )
                    last_err_kind = _classify_http_status(r.status_code)
                    log.warning(
                        "gemini_audio_http status=%s body=%s",
                        r.status_code,
                        str(getattr(r, "text", ""))[:200],
                    )
                except AudioError:
                    raise
                except Exception as err:
                    last_err_kind = "timeout" if isinstance(err, (TimeoutError, httpx.TimeoutException)) else "upstream"
                    log.warning("gemini_audio_failed err=%s", err)

        if openai_key:
            data_fields = {"model": OPENAI_AUDIO_MODEL, "response_format": "json"}
            if language and len(language) == 2:
                data_fields["language"] = language.lower()
            if prompt_text:
                data_fields["prompt"] = prompt_text
            try:
                r = await client.post(
                    OPENAI_TRANSCRIPTION_URL,
                    headers={"Authorization": f"Bearer {openai_key}"},
                    data=data_fields,
                    files={"file": (fname, raw, ctype)},
                )
                if r.status_code == 200:
                    payload = r.json()
                    text = " ".join(str(payload.get("text") or "").split()).strip()
                    if not text:
                        if allow_empty:
                            return AudioResult(
                                text="",
                                duration=0.0,
                                language=language or "",
                                provider="OpenAI Audio",
                            )
                        raise NoSpeechError("No se detectó voz entendible en el audio.")
                    return AudioResult(
                        text=text,
                        duration=0.0,
                        language=language or "",
                        provider="OpenAI Audio",
                    )
                last_err_kind = _classify_http_status(r.status_code)
                log.warning(
                    "openai_audio_http status=%s body=%s",
                    r.status_code,
                    str(getattr(r, "text", ""))[:200],
                )
            except AudioError:
                raise
            except Exception as err:
                last_err_kind = "timeout" if isinstance(err, (TimeoutError, httpx.TimeoutException)) else "upstream"
                log.warning("openai_audio_failed err=%s", err)
    finally:
        if own_client:
            await client.aclose()

    raise AudioError(_friendly_audio_error(last_err_kind))
