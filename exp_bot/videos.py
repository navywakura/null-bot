"""Generación de vídeos con IA, multi-referencia, FaceSwap en vídeo y animación imagen → GIF (≤ 3 s) vía OpenRouter `/api/v1/videos`."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import socket
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import images
from .web import public_ip, validate_url

log = logging.getLogger(__name__)

OPENROUTER_VIDEOS_URL = "https://openrouter.ai/api/v1/videos"
OPENROUTER_VIDEO_BASE = "https://openrouter.ai"
BAKING_GIF_URL = "https://www.echocore.dev/null/assets/horneando.gif"
WATERMARK_TEXT = "echocore.dev/null"
VIDEO_402_COOLDOWN = 600.0
_VIDEO_402_COOLDOWNS: dict[str, float] = {}

POLL_INTERVAL_SECONDS = 3.0
MAX_POLL_SECONDS = 240.0
MAX_VIDEO_DOWNLOAD_BYTES = 32 * 1024 * 1024
MAX_VIDEO_INPUT_BYTES = 20 * 1024 * 1024
MAX_FACESWAP_INPUT_SECONDS = 5
DISCORD_SAFE_BYTES = 7_800_000

ALL_ASPECT_RATIOS: tuple[str, ...] = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
_RATIO_VALUES: dict[str, float] = {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1.0,
    "4:3": 4 / 3,
    "3:4": 3 / 4,
    "3:2": 3 / 2,
    "2:3": 2 / 3,
    "21:9": 21 / 9,
}

ProgressCallback = Callable[[str], Awaitable[None]]


class VideoError(Exception):
    """Error controlado de generación de vídeo, FaceSwap o animación a GIF."""


@dataclass(frozen=True)
class VideoPreset:
    key: str
    model_id: str
    label: str
    resolution: str
    durations: tuple[int, ...]
    default_duration: int
    aspect_ratios: tuple[str, ...]
    default_aspect: str
    supports_audio: bool
    default_audio: bool
    supports_first_frame: bool
    supports_last_frame: bool
    supports_references: bool
    supports_video_input: bool
    premium_only: bool
    cost_hint: str


VIDEO_PRESETS: dict[str, VideoPreset] = {
    "rapido": VideoPreset(
        key="rapido",
        model_id="tbc/mischief-1",
        label="Mischief 1 (480p sin audio)",
        resolution="480p",
        durations=(3, 5),
        default_duration=5,
        aspect_ratios=("16:9",),
        default_aspect="16:9",
        supports_audio=False,
        default_audio=False,
        supports_first_frame=True,
        supports_last_frame=False,
        supports_references=False,
        supports_video_input=False,
        premium_only=False,
        cost_hint="~$0.025 / 5s",
    ),
    "estandar": VideoPreset(
        key="estandar",
        model_id="tbc/mischief-2",
        label="Mischief 2 (768p con audio)",
        resolution="768p",
        durations=(5,),
        default_duration=5,
        aspect_ratios=("16:9", "9:16"),
        default_aspect="16:9",
        supports_audio=True,
        default_audio=True,
        supports_first_frame=True,
        supports_last_frame=True,
        supports_references=False,
        supports_video_input=False,
        premium_only=True,
        cost_hint="~$0.10 / 5s",
    ),
    "grok": VideoPreset(
        key="grok",
        model_id="x-ai/grok-imagine-video-1.5-lite",
        label="Grok Imagine 1.5 Lite (720p con audio)",
        resolution="720p",
        durations=(2, 3, 4, 5, 6),
        default_duration=5,
        aspect_ratios=("16:9", "9:16", "1:1", "4:3", "3:4", "21:9"),
        default_aspect="16:9",
        supports_audio=True,
        default_audio=True,
        supports_first_frame=True,
        supports_last_frame=False,
        supports_references=False,
        supports_video_input=False,
        premium_only=True,
        cost_hint="~$0.15 / 5s",
    ),
    "seedance": VideoPreset(
        key="seedance",
        model_id="bytedance/seedance-2.0-mini",
        label="Seedance 2.0 Mini (multi-referencia + audio)",
        resolution="480p",
        durations=(4, 5, 6),
        default_duration=5,
        aspect_ratios=("16:9", "9:16", "1:1", "4:3", "3:4", "21:9"),
        default_aspect="16:9",
        supports_audio=True,
        default_audio=True,
        supports_first_frame=True,
        supports_last_frame=True,
        supports_references=True,
        supports_video_input=True,
        premium_only=True,
        cost_hint="~$0.09 / 5s",
    ),
    "happywan": VideoPreset(
        key="happywan",
        model_id="alibaba/happywan",
        label="HappyWan (multi-referencia + vídeo)",
        resolution="480p",
        durations=(3, 4, 5, 6),
        default_duration=5,
        aspect_ratios=("16:9", "9:16", "1:1", "4:3", "3:4", "21:9"),
        default_aspect="16:9",
        supports_audio=True,
        default_audio=True,
        supports_first_frame=True,
        supports_last_frame=True,
        supports_references=True,
        supports_video_input=True,
        premium_only=True,
        cost_hint="~$0.25 / 5s",
    ),
    "veo": VideoPreset(
        key="veo",
        model_id="google/veo-3.1-lite",
        label="Google Veo 3.1 Lite (720p con audio)",
        resolution="720p",
        durations=(4, 6),
        default_duration=4,
        aspect_ratios=("16:9", "9:16"),
        default_aspect="16:9",
        supports_audio=True,
        default_audio=True,
        supports_first_frame=True,
        supports_last_frame=True,
        supports_references=False,
        supports_video_input=False,
        premium_only=True,
        cost_hint="~$0.20 / 4s",
    ),
}


def video_available(openrouter_key: str) -> bool:
    key = str(openrouter_key or "").strip()
    if not key:
        return False
    until = _VIDEO_402_COOLDOWNS.get(key, 0.0)
    if until and time.monotonic() < until:
        return False
    if until:
        _VIDEO_402_COOLDOWNS.pop(key, None)
    return True


def _pick_closest(value: int | None, allowed: tuple[int, ...], default: int) -> int:
    if value is None:
        return default
    if value in allowed:
        return value
    return min(allowed, key=lambda x: abs(x - value))


def infer_aspect_ratio_from_dims(
    width: int,
    height: int,
    allowed: tuple[str, ...] = ALL_ASPECT_RATIOS,
    default: str = "16:9",
) -> str:
    if width <= 0 or height <= 0:
        return default
    ratio = width / height
    valid = [a for a in allowed if a in _RATIO_VALUES]
    if not valid:
        return default
    return min(valid, key=lambda a: abs(_RATIO_VALUES[a] - ratio))


def _infer_aspect_ratio(
    raw_image: bytes,
    allowed: tuple[str, ...] = ALL_ASPECT_RATIOS,
    default: str = "16:9",
) -> str:
    """Elige la relación de aspecto soportada más cercana a la imagen de entrada."""
    try:
        with Image.open(io.BytesIO(raw_image)) as im:
            if not getattr(im, "is_animated", False):
                im = ImageOps.exif_transpose(im)
            w, h = im.size
        return infer_aspect_ratio_from_dims(w, h, allowed=allowed, default=default)
    except Exception:
        return default


def _resolve_polling_url(data: dict) -> str:
    raw = str(data.get("polling_url") or data.get("status_url") or "").strip()
    if raw.startswith("https://") or raw.startswith("http://"):
        return raw
    if raw.startswith("/"):
        return f"{OPENROUTER_VIDEO_BASE}{raw}"
    job_id = str(data.get("id") or data.get("job_id") or "").strip()
    if job_id:
        return f"{OPENROUTER_VIDEOS_URL}/{job_id}"
    return ""


def _extract_video_urls(data: dict) -> list[str]:
    urls: list[str] = []

    def _add(raw_val) -> None:
        s = str(raw_val or "").strip()
        if not s:
            return
        if s.startswith("/"):
            s = f"{OPENROUTER_VIDEO_BASE}{s}"
        if s.startswith(("https://", "http://")) and s not in urls:
            urls.append(s)

    for key in ("unsigned_urls", "urls", "output_urls"):
        val = data.get(key)
        if isinstance(val, list):
            for item in val:
                _add(item)
    for key in ("url", "video_url", "output_url"):
        _add(data.get(key))
    output = data.get("output")
    if isinstance(output, dict):
        for u in _extract_video_urls(output):
            _add(u)
    elif isinstance(output, list):
        for item in output:
            if isinstance(item, dict):
                for u in _extract_video_urls(item):
                    _add(u)
            elif isinstance(item, str):
                _add(item)
    return urls


def _needs_openrouter_auth(url: str) -> bool:
    host = (urlsplit(str(url or "")).hostname or "").lower().rstrip(".")
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


async def _validate_public_video_url(url: str) -> str:
    """Valida esquema/puerto/IP literal y resolución DNS pública contra SSRF."""
    try:
        safe = validate_url(str(url or "").strip())
    except ValueError as exc:
        raise VideoError(f"URL de vídeo no permitida: {exc}.") from None
    host = (urlsplit(safe).hostname or "").strip().rstrip(".")
    if not host:
        raise VideoError("URL de vídeo no válida.")
    try:
        entries = await asyncio.get_running_loop().getaddrinfo(
            host, None, type=socket.SOCK_STREAM
        )
    except OSError:
        raise VideoError("No se pudo resolver el dominio de la URL del vídeo.") from None
    if not entries or any(not public_ip(entry[4][0]) for entry in entries):
        raise VideoError("URL de vídeo bloqueada por seguridad: destino privado o interno.")
    return safe


def _extract_video_error_reason(data: dict, *, max_len: int = 220) -> str:
    for key in ("error", "message", "failure_reason"):
        val = data.get(key)
        if isinstance(val, dict):
            msg = str(val.get("message") or val.get("detail") or val.get("code") or "").strip()
            if msg:
                return msg[:max_len]
        elif val:
            msg = str(val).strip()
            if msg:
                return msg[:max_len]
    return ""


async def _download_video(
    url: str,
    *,
    openrouter_key: str = "",
    max_bytes: int = MAX_VIDEO_DOWNLOAD_BYTES,
) -> bytes:
    """Descarga un vídeo HTTP(S) con validación anti-SSRF (enviando Bearer auth solo a openrouter.ai)."""
    clean_url = str(url or "").strip()
    if clean_url.startswith("/"):
        clean_url = f"{OPENROUTER_VIDEO_BASE}{clean_url}"
    clean_url = await _validate_public_video_url(clean_url)
    or_key = str(openrouter_key or "").strip()

    async def _fetch(start_url: str, allow_or_auth: bool) -> tuple[int, bytes]:
        current = start_url
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120, connect=15),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            for hop in range(5):
                if hop > 0:
                    current = await _validate_public_video_url(current)
                headers = {"User-Agent": "NullBot/2.4"}
                if allow_or_auth and or_key and _needs_openrouter_auth(current):
                    headers["Authorization"] = f"Bearer {or_key}"
                async with client.stream("GET", current, headers=headers) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if hop >= 4 or not loc:
                            raise VideoError("Demasiadas redirecciones al descargar el vídeo.")
                        current = urljoin(current, loc)
                        continue
                    if resp.status_code != 200:
                        return int(resp.status_code), b""
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > max_bytes:
                        raise VideoError("El vídeo supera el límite máximo permitido.")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes(65536):
                        total += len(chunk)
                        if total > max_bytes:
                            raise VideoError("El vídeo generado supera el límite máximo permitido.")
                        chunks.append(chunk)
                    return 200, b"".join(chunks)
        raise VideoError("Demasiadas redirecciones al descargar el vídeo.")

    try:
        initial_auth = bool(or_key) and _needs_openrouter_auth(clean_url)
        status, raw = await _fetch(clean_url, initial_auth)
        if status in (401, 403) and initial_auth:
            status, raw = await _fetch(clean_url, False)
        if status != 200:
            raise VideoError(f"No se pudo descargar el vídeo generado (HTTP {status}).")
    except VideoError:
        raise
    except httpx.HTTPError as err:
        log.warning("video_download_http_error err=%s", err)
        raise VideoError("Error de red al descargar el vídeo generado.") from None
    if len(raw) < 512:
        raise VideoError("El vídeo generado llegó vacío o corrupto.")
    return raw


async def _submit_and_poll_video(
    openrouter_key: str,
    payload: dict,
    *,
    on_progress: ProgressCallback | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    max_wait: float = MAX_POLL_SECONDS,
) -> tuple[bytes, dict]:
    """Envía un trabajo a `POST /api/v1/videos`, espera a `completed` y descarga el MP4."""
    or_key = str(openrouter_key or "").strip()
    if not or_key:
        raise VideoError("Falta la clave de OpenRouter para generar vídeo.")
    if not video_available(or_key):
        raise VideoError("La generación de vídeo no está disponible temporalmente.")

    headers = {
        "Authorization": f"Bearer {or_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://echocore.dev/null",
        "X-Title": "Null",
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15), trust_env=False) as client:
            resp = await client.post(OPENROUTER_VIDEOS_URL, headers=headers, json=payload)
            if resp.status_code == 402:
                _VIDEO_402_COOLDOWNS[or_key] = time.monotonic() + VIDEO_402_COOLDOWN
                log.warning("openrouter_video_http_402 model=%s", payload.get("model"))
                raise VideoError("Saldo insuficiente en OpenRouter para generar vídeo.")
            if resp.status_code in (401, 403):
                raise VideoError("La clave de OpenRouter no es válida o no tiene permiso.")
            if resp.status_code == 429:
                raise VideoError("OpenRouter está saturado temporalmente. Inténtalo en unos segundos.")
            if resp.status_code not in (200, 201, 202):
                err_txt = ""
                try:
                    err_obj = resp.json().get("error")
                    if isinstance(err_obj, dict):
                        err_txt = str(err_obj.get("message") or "")[:200]
                    elif err_obj:
                        err_txt = str(err_obj)[:200]
                except ValueError:
                    err_txt = resp.text[:180]
                log.warning(
                    "openrouter_video_submit_failed model=%s status=%s body=%s",
                    payload.get("model"),
                    resp.status_code,
                    err_txt,
                )
                raise VideoError(
                    f"El motor de vídeo rechazó la petición (HTTP {resp.status_code})"
                    + (f": {err_txt}" if err_txt else ".")
                )

            try:
                submit_data = resp.json()
            except ValueError:
                raise VideoError("Respuesta inválida del motor de vídeo.") from None
            if not isinstance(submit_data, dict):
                raise VideoError("Respuesta inválida del motor de vídeo.")
            _VIDEO_402_COOLDOWNS.pop(or_key, None)

            status = str(submit_data.get("status") or "").strip().lower()
            if status in ("completed", "succeeded", "done"):
                urls = _extract_video_urls(submit_data)
                if urls:
                    return await _download_video(urls[0], openrouter_key=or_key), submit_data
            if status in ("failed", "error", "cancelled", "canceled"):
                reason = _extract_video_error_reason(submit_data)
                raise VideoError(
                    f"El motor de vídeo canceló o falló la generación{': ' + reason if reason else '.'}"
                )

            poll_url = _resolve_polling_url(submit_data)
            if not poll_url:
                raise VideoError("OpenRouter no devolvió URL de seguimiento para el vídeo.")
            if not _needs_openrouter_auth(poll_url):
                poll_url = await _validate_public_video_url(poll_url)
            else:
                try:
                    poll_url = validate_url(poll_url)
                except ValueError:
                    raise VideoError("URL de seguimiento de vídeo no válida.") from None

            if on_progress:
                await on_progress("Horneando...")

            started = time.monotonic()
            last_note_at = started
            poll_headers = {"Accept": "application/json"}
            if _needs_openrouter_auth(poll_url):
                poll_headers["Authorization"] = f"Bearer {or_key}"
            while True:
                elapsed = time.monotonic() - started
                if elapsed > max_wait:
                    raise VideoError(
                        "La generación de vídeo tardó demasiado en responder. Inténtalo de nuevo."
                    )
                await asyncio.sleep(poll_interval)
                try:
                    pr = await client.get(poll_url, headers=poll_headers)
                except httpx.HTTPError:
                    continue
                if pr.status_code in (401, 403):
                    raise VideoError("Error de autenticación al consultar el estado del vídeo.")
                if pr.status_code >= 500 or pr.status_code == 429:
                    continue
                if pr.status_code != 200:
                    raise VideoError(f"Error al consultar estado del vídeo (HTTP {pr.status_code}).")
                try:
                    pdata = pr.json()
                except ValueError:
                    continue
                if not isinstance(pdata, dict):
                    continue
                status = str(pdata.get("status") or "").strip().lower()
                if status in ("completed", "succeeded", "done"):
                    urls = _extract_video_urls(pdata)
                    if not urls:
                        raise VideoError("El vídeo terminó pero no incluyó enlace de descarga.")
                    if on_progress:
                        await on_progress("Horneando... · Descargando resultado…")
                    return await _download_video(urls[0], openrouter_key=or_key), pdata
                if status in ("failed", "error", "cancelled", "canceled"):
                    reason = _extract_video_error_reason(pdata)
                    log.warning(
                        "openrouter_video_job_failed model=%s status=%s reason=%s",
                        payload.get("model"),
                        status,
                        reason,
                    )
                    raise VideoError(
                        f"El motor de vídeo canceló o falló la generación{': ' + reason if reason else '.'}"
                    )
                if on_progress and (time.monotonic() - last_note_at) >= 12.0:
                    last_note_at = time.monotonic()
                    await on_progress(f"Horneando... ({int(time.monotonic() - started)} s)")
    except VideoError:
        raise
    except httpx.HTTPError as err:
        log.warning("openrouter_video_network_error err=%s", err)
        raise VideoError("OpenRouter no responde ahora mismo para generación de vídeo.") from None


async def _run_ffmpeg(args: list[str], *, timeout: float = 90.0) -> tuple[int, bytes]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        raise VideoError("Falta `ffmpeg` en el sistema para procesar vídeo/GIF.") from None
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass
        raise VideoError("La conversión de vídeo/GIF tardó demasiado.") from None
    except BaseException:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                pass
        raise
    return int(proc.returncode or 0), stderr


def _extract_stream_rotation(stream: dict) -> int:
    tags = stream.get("tags")
    if isinstance(tags, dict) and tags.get("rotate") is not None:
        try:
            return int(round(float(tags["rotate"])))
        except (TypeError, ValueError):
            pass
    for item in stream.get("side_data_list") or ():
        if isinstance(item, dict) and item.get("rotation") is not None:
            try:
                return int(round(float(item["rotation"])))
            except (TypeError, ValueError):
                continue
    return 0


async def probe_video_meta(mp4_bytes: bytes) -> dict:
    """Inspecciona ancho, alto, duración y relación de aspecto de un vídeo con `ffprobe`."""
    meta = {"width": 0, "height": 0, "duration": 0.0, "aspect_ratio": "16:9"}
    if not mp4_bytes:
        return meta
    with tempfile.TemporaryDirectory(prefix="null_probe_") as td:
        src = os.path.join(td, "in.mp4")
        Path(src).write_bytes(mp4_bytes)
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,duration,side_data_list:stream_tags=rotate:format=duration",
                "-of",
                "json",
                src,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return meta
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                pass
            return meta
        except BaseException:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except Exception:
                    pass
            raise
        if proc.returncode == 0 and stdout:
            try:
                data = json.loads(stdout.decode("utf-8", errors="replace"))
                st = (data.get("streams") or [{}])[0] or {}
                w = int(st.get("width") or 0)
                h = int(st.get("height") or 0)
                if abs(_extract_stream_rotation(st)) % 180 == 90:
                    w, h = h, w
                dur_raw = st.get("duration") or (data.get("format") or {}).get("duration") or 0
                dur = float(dur_raw or 0.0)
                meta["width"] = w
                meta["height"] = h
                meta["duration"] = dur
                if w > 0 and h > 0:
                    meta["aspect_ratio"] = infer_aspect_ratio_from_dims(w, h)
            except Exception:
                pass
    return meta


async def trim_video_for_input(
    video_bytes: bytes,
    *,
    max_seconds: int = MAX_FACESWAP_INPUT_SECONDS,
    max_width: int = 720,
) -> bytes:
    """Normaliza y recorta un vídeo de referencia a `<= max_seconds` s (MP4 H.264 ligero) para OpenRouter."""
    with tempfile.TemporaryDirectory(prefix="null_trim_") as td:
        src = os.path.join(td, "in.bin")
        dst = os.path.join(td, "out.mp4")
        with open(src, "wb") as f:
            f.write(video_bytes)
        for v_args in (
            ["-c:v", "libopenh264", "-b:v", "1200k"],
            ["-c:v", "libx264", "-preset", "fast", "-crf", "26"],
            ["-c:v", "mpeg4", "-q:v", "5"],
        ):
            rc, _ = await _run_ffmpeg(
                [
                    "-y",
                    "-i",
                    src,
                    "-t",
                    str(max(2, int(max_seconds))),
                    "-vf",
                    f"scale='trunc(min({max_width},iw)/2)*2':-2",
                    *v_args,
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    dst,
                ]
            )
            if rc == 0 and os.path.isfile(dst):
                out = Path(dst).read_bytes()
                if out:
                    return out
    return video_bytes


def _render_watermark_png(text: str = WATERMARK_TEXT, font_size: int = 16) -> bytes:
    """Genera un PNG transparente con texto nítido semi-opaco y sombra suave para overlay en vídeo."""
    font = None
    for path in (
        "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Bold.otf",
        "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-SemiBold.otf",
        "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    ):
        if os.path.isfile(path):
            try:
                font = ImageFont.truetype(path, size=font_size)
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default()
    probe = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    d0 = ImageDraw.Draw(probe)
    bbox = d0.textbbox((0, 0), text, font=font)
    tw = max(10, int(bbox[2] - bbox[0]))
    th = max(10, int(bbox[3] - bbox[1]))
    pad_x, pad_y = 8, 5
    w, h = tw + pad_x * 2, th + pad_y * 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ox, oy = pad_x - bbox[0], pad_y - bbox[1]
    for dx, dy in ((1, 1), (-1, 1), (1, -1), (0, 1)):
        draw.text((ox + dx, oy + dy), text, fill=(0, 0, 0, 130), font=font)
    draw.text((ox, oy), text, fill=(255, 255, 255, 178), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def apply_video_watermark(
    mp4_bytes: bytes,
    *,
    text: str = WATERMARK_TEXT,
    max_bytes: int = DISCORD_SAFE_BYTES,
) -> bytes:
    """Estampa la marca de agua `echocore.dev/null` en la esquina inferior derecha y asegura < 7,8 MB."""
    if not mp4_bytes:
        return mp4_bytes
    with tempfile.TemporaryDirectory(prefix="null_wm_") as td:
        src = os.path.join(td, "in.mp4")
        wm = os.path.join(td, "wm.png")
        dst = os.path.join(td, "out.mp4")
        with open(src, "wb") as f:
            f.write(mp4_bytes)
        with open(wm, "wb") as f:
            f.write(_render_watermark_png(text=text, font_size=15))

        encoder_profiles = (
            (["-c:v", "libopenh264", "-b:v", "2200k"], 1280),
            (["-c:v", "libopenh264", "-b:v", "1400k"], 720),
            (["-c:v", "libopenh264", "-b:v", "900k"], 640),
            (["-c:v", "libx264", "-preset", "fast", "-crf", "24"], 1280),
            (["-c:v", "libx264", "-preset", "fast", "-crf", "28"], 720),
            (["-c:v", "mpeg4", "-q:v", "5"], 720),
        )
        best_watermarked: bytes | None = None
        for v_args, max_w in encoder_profiles:
            fc = (
                f"[0:v]scale='trunc(min({max_w},iw)/2)*2':-2[base];"
                "[base][1:v]overlay='max(2,W-w-12)':'max(2,H-h-10)'[v]"
            )
            for a_args in (["-c:a", "copy"], ["-c:a", "aac", "-b:a", "96k"]):
                rc, _ = await _run_ffmpeg(
                    [
                        "-y",
                        "-i",
                        src,
                        "-i",
                        wm,
                        "-filter_complex",
                        fc,
                        "-map",
                        "[v]",
                        "-map",
                        "0:a?",
                        *v_args,
                        "-pix_fmt",
                        "yuv420p",
                        *a_args,
                        "-movflags",
                        "+faststart",
                        dst,
                    ]
                )
                if rc == 0 and os.path.isfile(dst):
                    out = Path(dst).read_bytes()
                    if out and len(out) <= max_bytes:
                        return out
                    if out and (best_watermarked is None or len(out) < len(best_watermarked)):
                        best_watermarked = out
        log.warning("video_watermark_fallback_raw size=%d", len(mp4_bytes))
    return await compress_mp4_for_discord(best_watermarked or mp4_bytes, max_bytes=max_bytes)


async def compress_mp4_for_discord(mp4_bytes: bytes, *, max_bytes: int = DISCORD_SAFE_BYTES) -> bytes:
    """Comprime un MP4 si excede el límite seguro de Discord (7,8 MB)."""
    if len(mp4_bytes) <= max_bytes:
        return mp4_bytes
    with tempfile.TemporaryDirectory(prefix="null_vid_") as td:
        src = os.path.join(td, "in.mp4")
        dst = os.path.join(td, "out.mp4")
        Path(src).write_bytes(mp4_bytes)
        for v_args, width in (
            (["-c:v", "libopenh264", "-b:v", "1400k"], 720),
            (["-c:v", "libopenh264", "-b:v", "900k"], 640),
            (["-c:v", "libopenh264", "-b:v", "600k"], 480),
            (["-c:v", "libx264", "-preset", "fast", "-crf", "28"], 720),
            (["-c:v", "libx264", "-preset", "fast", "-crf", "32"], 640),
        ):
            rc, _ = await _run_ffmpeg(
                [
                    "-y",
                    "-i",
                    src,
                    "-vf",
                    f"scale='trunc(min({width},iw)/2)*2':-2",
                    *v_args,
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    dst,
                ]
            )
            if rc == 0 and os.path.isfile(dst):
                out = Path(dst).read_bytes()
                if out and len(out) <= max_bytes:
                    return out
    return mp4_bytes


async def mp4_to_gif(
    mp4_bytes: bytes,
    *,
    max_seconds: float = 3.0,
    boomerang: bool = False,
    watermark: bool = False,
    watermark_text: str = WATERMARK_TEXT,
    max_bytes: int = DISCORD_SAFE_BYTES,
) -> bytes:
    """Convierte un clip MP4 en un GIF optimizado de ≤ `max_seconds` segundos listo para Discord."""
    secs = max(1.0, min(float(max_seconds or 3.0), 6.0))
    with tempfile.TemporaryDirectory(prefix="null_gif_") as td:
        src = os.path.join(td, "in.mp4")
        dst = os.path.join(td, "out.gif")
        wm = os.path.join(td, "wm.png")
        with open(src, "wb") as f:
            f.write(mp4_bytes)
        if watermark:
            with open(wm, "wb") as f:
                f.write(_render_watermark_png(text=watermark_text, font_size=13))

        last_err = b""
        for width, fps in ((480, 15), (400, 12), (320, 10)):
            if watermark:
                if boomerang:
                    half = max(0.8, round(secs / 2.0, 2))
                    vf = (
                        f"[0:v]trim=0:{half},setpts=PTS-STARTPTS,fps={fps},"
                        f"scale='min({width},iw)':-2:flags=lanczos,split=2[f][r0];"
                        f"[r0]reverse[r];[f][r]concat=n=2:v=1:a=0[cat];"
                        f"[cat][1:v]overlay='max(2,W-w-8)':'max(2,H-h-6)',split[s0][s1];"
                        f"[s0]palettegen=max_colors=192:stats_mode=diff[p];"
                        f"[s1][p]paletteuse=dither=bayer:bayer_scale=3"
                    )
                else:
                    vf = (
                        f"[0:v]trim=0:{secs:.2f},setpts=PTS-STARTPTS,fps={fps},"
                        f"scale='min({width},iw)':-2:flags=lanczos[base];"
                        f"[base][1:v]overlay='max(2,W-w-8)':'max(2,H-h-6)',split[s0][s1];"
                        f"[s0]palettegen=max_colors=192:stats_mode=diff[p];"
                        f"[s1][p]paletteuse=dither=bayer:bayer_scale=3"
                    )
                args = ["-y", "-i", src, "-i", wm, "-filter_complex", vf, "-loop", "0", dst]
            elif boomerang:
                half = max(0.8, round(secs / 2.0, 2))
                vf = (
                    f"[0:v]trim=0:{half},setpts=PTS-STARTPTS,fps={fps},"
                    f"scale='min({width},iw)':-2:flags=lanczos,split=2[f][r0];"
                    f"[r0]reverse[r];[f][r]concat=n=2:v=1:a=0,split[s0][s1];"
                    f"[s0]palettegen=max_colors=192:stats_mode=diff[p];"
                    f"[s1][p]paletteuse=dither=bayer:bayer_scale=3"
                )
                args = ["-y", "-i", src, "-filter_complex", vf, "-loop", "0", dst]
            else:
                vf = (
                    f"fps={fps},scale='min({width},iw)':-2:flags=lanczos,split[s0][s1];"
                    f"[s0]palettegen=max_colors=192:stats_mode=diff[p];"
                    f"[s1][p]paletteuse=dither=bayer:bayer_scale=3"
                )
                args = ["-y", "-i", src, "-t", f"{secs:.2f}", "-vf", vf, "-loop", "0", dst]

            rc, stderr = await _run_ffmpeg(args)
            last_err = stderr
            if rc == 0 and os.path.isfile(dst):
                out = Path(dst).read_bytes()
                if out and len(out) <= max_bytes:
                    return out
        log.warning("mp4_to_gif_failed stderr=%s", last_err.decode("utf-8", errors="replace")[:240])
        raise VideoError("No se pudo convertir el clip en un GIF optimizado (< 8 MB).")


_NON_RETRYABLE_TOKENS = (
    "saldo insuficiente",
    "no es válida",
    "autenticación",
    "safety",
    "policy",
    "nsfw",
    "inappropriate",
    "moderated",
    "prohibited",
    "sexual",
    "explicit",
    "nudity",
)


def _is_non_retryable_video_error(err: Exception) -> bool:
    low = str(err or "").lower()
    return any(tok in low for tok in _NON_RETRYABLE_TOKENS)


_EXPLICIT_EN_RE = re.compile(
    r"\b(?:in\s+english|en\s+ingl[eé]s|english\s+(?:dialogue|audio|voice|speech))\b",
    re.I,
)
_EXPLICIT_ES_RE = re.compile(
    r"\b(?:en\s+espa[nñ]ol|in\s+spanish|espa[nñ]ol\s+latino|espa[nñ]ol\s+de\s+espa[nñ]a|"
    r"acento\s+(?:espa[nñ]ol|latino|mexicano|argentino|colombiano|chileno|peruano|venezolano))\b",
    re.I,
)
_ES_WORDS_RE = re.compile(
    r"\b(?:diciendo|dice|hablando|habla|grita|gritando|canta|cantando|susurra|susurrando|"
    r"pregunta|responde|exclama|di[aá]logo|hola|hermano|amigo|amigos|chico|chica|hombre|mujer|"
    r"perro|gato|playa|calle|ciudad|noche|ma[nñ]ana|feliz|cumplea[nñ]os|vamos|gracias|porque|"
    r"para|pero|como|est[aá]|est[aá]n|sonr[ií]e|bailando|caminando|corriendo|mirando|una|unos|unas|"
    r"los|las|del|con|sin|sobre|entre|hacia|desde|todo|todos|muy|m[aá]s|aqu[ií]|ah[ií]|qu[eé]|qui[eé]n)\b",
    re.I,
)
_PT_WORDS_RE = re.compile(
    r"(?:[ãõç]|\b(?:voc[eê]|falando|dizendo|gritando|cantando|em\s+portugu[eê]s|obrigado|ol[aá]|n[aã]o|est[aá]|com\s+um)\b)",
    re.I,
)
_FR_WORDS_RE = re.compile(
    r"\b(?:en\s+fran[cç]ais|disant|parlant|criant|bonjour|merci|avec|dans|pour|tr[eè]s|une|les|des|mais)\b",
    re.I,
)
_DE_WORDS_RE = re.compile(
    r"(?:ß|\b(?:auf\s+deutsch|sagt|spricht|schreit|hallo|danke|und|mit|ein|eine|nicht|der|die|das)\b)",
    re.I,
)


def detect_prompt_audio_language(prompt: str) -> str | None:
    """Detecta el idioma hablado del prompt para evitar que los motores de vídeo doblen diálogos al inglés."""
    raw = str(prompt or "").strip()
    if not raw or _EXPLICIT_EN_RE.search(raw):
        return None
    if _EXPLICIT_ES_RE.search(raw):
        return "Spanish"
    if re.search(r"[\u3040-\u30FF]", raw):
        return "Japanese"
    if re.search(r"[\u4E00-\u9FFF]", raw):
        return "Chinese"
    if re.search(r"[\uAC00-\uD7AF]", raw):
        return "Korean"
    es_hits = len(_ES_WORDS_RE.findall(raw))
    has_es_chars = bool(re.search(r"[¿¡ñÑáéíóúÁÉÍÓÚ]", raw))
    pt_hits = len(_PT_WORDS_RE.findall(raw))
    fr_hits = len(_FR_WORDS_RE.findall(raw))
    de_hits = len(_DE_WORDS_RE.findall(raw))
    if (has_es_chars and es_hits >= 1) or es_hits >= 2:
        if pt_hits >= 3 and not re.search(r"[¿¡ñÑ]", raw):
            return "Portuguese"
        return "Spanish"
    if pt_hits >= 2:
        return "Portuguese"
    if fr_hits >= 3:
        return "French"
    if de_hits >= 3:
        return "German"
    return None


def apply_audio_language_hint(prompt: str, *, audio: bool) -> str:
    """Refuerza el idioma original del audio/diálogo cuando `audio=True` y el prompt no está en inglés."""
    clean = str(prompt or "").strip()
    if not audio or not clean:
        return clean
    lang_name = detect_prompt_audio_language(clean)
    if not lang_name:
        return clean
    return (
        f"{clean} (Audio instruction: all spoken dialogue, voice, and singing must be strictly in natural "
        f"{lang_name}; speak every quoted line verbatim in {lang_name} without translating to English.)"
    )


def _build_video_payload(
    preset: VideoPreset,
    *,
    prompt: str,
    duration: int | None,
    target_ar: str,
    resolution: str,
    audio: bool,
    first_frame: bytes | None,
    last_frame: bytes | None,
    refs: list[bytes],
    merge_frames_into_refs: bool = False,
) -> tuple[dict, int, str]:
    dur = _pick_closest(duration, preset.durations, preset.default_duration)
    ar = target_ar if target_ar in preset.aspect_ratios else preset.default_aspect
    effective_prompt = apply_audio_language_hint(prompt, audio=bool(audio and preset.supports_audio))
    payload: dict = {
        "model": preset.model_id,
        "prompt": effective_prompt,
        "duration": dur,
        "resolution": resolution,
        "aspect_ratio": ar,
    }
    if preset.supports_audio:
        payload["generate_audio"] = bool(audio)

    frames: list[dict] = []
    if first_frame and preset.supports_first_frame:
        frames.append(
            {
                "type": "image_url",
                "image_url": {"url": images._resize_jpeg_data_uri(first_frame, max_side=1024)},
                "frame_type": "first_frame",
            }
        )
    if last_frame and preset.supports_last_frame:
        frames.append(
            {
                "type": "image_url",
                "image_url": {"url": images._resize_jpeg_data_uri(last_frame, max_side=1024)},
                "frame_type": "last_frame",
            }
        )

    if merge_frames_into_refs and preset.supports_references and (frames or refs):
        combined = [{"type": "image_url", "image_url": dict(f["image_url"])} for f in frames]
        combined.extend(
            {"type": "image_url", "image_url": {"url": images._resize_jpeg_data_uri(r, max_side=1024)}}
            for r in refs
        )
        payload["input_references"] = combined
    else:
        if frames:
            payload["frame_images"] = frames
        if refs and preset.supports_references:
            payload["input_references"] = [
                {"type": "image_url", "image_url": {"url": images._resize_jpeg_data_uri(r, max_side=1024)}}
                for r in refs
            ]
    return payload, dur, ar


async def generate_video(
    prompt: str,
    openrouter_key: str,
    *,
    preset_key: str = "rapido",
    duration: int | None = None,
    aspect_ratio: str | None = None,
    audio: bool | None = None,
    first_frame: bytes | None = None,
    last_frame: bytes | None = None,
    reference_images: list[bytes] | None = None,
    on_progress: ProgressCallback | None = None,
) -> tuple[bytes, dict]:
    """Genera un vídeo MP4 preservando la relación de aspecto, con multi-referencia y fallback automático."""
    clean_prompt = " ".join(str(prompt or "").split())[:1500]
    if not clean_prompt:
        raise VideoError("Debes escribir una descripción para el vídeo.")

    refs = [r for r in (reference_images or []) if r][:2]
    preset = VIDEO_PRESETS.get(str(preset_key or "rapido").lower(), VIDEO_PRESETS["rapido"])

    # 1. Determina la relación de aspecto objetivo (respeta explícita o hereda la de la imagen principal)
    explicit_ar = str(aspect_ratio or "").strip()
    if explicit_ar in ALL_ASPECT_RATIOS:
        target_ar = explicit_ar
        ar_source = "manual"
    elif first_frame:
        target_ar = _infer_aspect_ratio(first_frame, ALL_ASPECT_RATIOS, "16:9")
        ar_source = "imagen"
    elif refs:
        target_ar = _infer_aspect_ratio(refs[0], ALL_ASPECT_RATIOS, "16:9")
        ar_source = "referencia"
    else:
        target_ar = preset.default_aspect
        ar_source = "default"

    # 2. Enrutado inteligente + cadena de fallback del mismo rango ante fallos internos del proveedor
    routed_reason = ""
    effective_preset = preset
    effective_res = preset.resolution
    effective_audio = preset.default_audio if audio is None else bool(audio)

    if refs and not effective_preset.supports_references:
        effective_preset = VIDEO_PRESETS["seedance"]
        effective_res = "480p"
        routed_reason = "multi-referencia"
    elif last_frame and not effective_preset.supports_last_frame:
        if target_ar in VIDEO_PRESETS["estandar"].aspect_ratios and preset.key != "rapido":
            effective_preset = VIDEO_PRESETS["estandar"]
            effective_res = effective_preset.resolution
        else:
            effective_preset = VIDEO_PRESETS["seedance"]
            effective_res = "480p"
        routed_reason = "fotograma final"
    elif target_ar not in effective_preset.aspect_ratios:
        if preset.key == "rapido":
            effective_preset = VIDEO_PRESETS["grok"]
            effective_res = "480p"
            if audio is None:
                effective_audio = False
        else:
            effective_preset = VIDEO_PRESETS["grok"] if not last_frame else VIDEO_PRESETS["seedance"]
            effective_res = effective_preset.resolution
        routed_reason = f"ratio {target_ar}"

    fallback_chain_keys: dict[str, tuple[tuple[str, str, bool], ...]] = {
        "rapido": (("grok", "480p", False),),
        "estandar": (("grok", "720p", effective_audio), ("seedance", "480p", effective_audio)),
        "grok": (("seedance", "480p", effective_audio), ("happywan", "480p", effective_audio)),
        "seedance": (("happywan", "480p", effective_audio),),
        "happywan": (("seedance", "480p", effective_audio),),
        "veo": (("grok", "720p", effective_audio), ("seedance", "480p", effective_audio)),
    }

    attempts: list[tuple[VideoPreset, str, bool, bool]] = [
        (effective_preset, effective_res, effective_audio, False)
    ]
    seen_models = {effective_preset.model_id}
    for fb_key, fb_res, fb_audio in fallback_chain_keys.get(effective_preset.key, ()):
        fb_preset = VIDEO_PRESETS[fb_key]
        if fb_preset.model_id in seen_models:
            continue
        if refs and not fb_preset.supports_references:
            continue
        if last_frame and not fb_preset.supports_last_frame:
            continue
        if target_ar not in fb_preset.aspect_ratios:
            continue
        seen_models.add(fb_preset.model_id)
        attempts.append((fb_preset, fb_res, fb_audio, bool(refs)))

    mp4_bytes: bytes | None = None
    raw_meta: dict = {}
    used_preset = effective_preset
    used_res = effective_res
    used_dur = effective_preset.default_duration
    used_ar = target_ar
    used_audio = effective_audio
    last_err: VideoError | None = None

    for idx, (cand_preset, cand_res, cand_audio, merge_refs) in enumerate(attempts):
        payload, dur, ar = _build_video_payload(
            cand_preset,
            prompt=clean_prompt,
            duration=duration,
            target_ar=target_ar,
            resolution=cand_res,
            audio=cand_audio,
            first_frame=first_frame,
            last_frame=last_frame,
            refs=refs,
            merge_frames_into_refs=merge_refs,
        )
        if on_progress:
            if idx == 0:
                extra = f" · {routed_reason}" if routed_reason else ""
                await on_progress(
                    f"Enviando trabajo a **{cand_preset.label}** ({dur} s · {cand_res} · `{ar}`{extra})…"
                )
            else:
                await on_progress(
                    f"Horneando... · El motor anterior falló, reintentando con **{cand_preset.label}**…"
                )
        try:
            mp4_bytes, raw_meta = await _submit_and_poll_video(
                openrouter_key, payload, on_progress=on_progress
            )
            used_preset = cand_preset
            used_res = cand_res
            used_dur = dur
            used_ar = ar
            used_audio = bool(payload.get("generate_audio", False))
            break
        except VideoError as err:
            last_err = err
            log.warning(
                "video_generate_attempt_failed idx=%d model=%s err=%s",
                idx,
                cand_preset.model_id,
                err,
            )
            if _is_non_retryable_video_error(err):
                raise
            continue

    if not mp4_bytes:
        raise last_err or VideoError("No se pudo generar el vídeo ahora mismo.")

    if on_progress:
        await on_progress("Horneando... · Aplicando acabado final…")
    mp4_bytes = await apply_video_watermark(mp4_bytes)
    meta = {
        "model": used_preset.model_id,
        "label": used_preset.label,
        "duration": used_dur,
        "resolution": used_res,
        "aspect_ratio": used_ar,
        "aspect_source": ar_source,
        "audio": used_audio,
        "references_count": len(refs),
        "raw": raw_meta,
    }
    return mp4_bytes, meta


async def faceswap_video(
    video_bytes: bytes,
    person_images: list[bytes],
    openrouter_key: str,
    *,
    video_url: str | None = None,
    person_urls: list[str] | None = None,
    stage_video_url: Callable[[bytes], Awaitable[str | None]] | None = None,
    instruction: str = "",
    aspect_ratio: str | None = None,
    audio: bool = True,
    max_duration: int = MAX_FACESWAP_INPUT_SECONDS,
    on_progress: ProgressCallback | None = None,
) -> tuple[bytes, dict]:
    """Reemplaza 1 o 2 personas en un vídeo de referencia usando modelos omni-referencia de OpenRouter.

    OpenRouter exige estrictamente URLs `https://` en `input_references[].video_url.url` (no `data:`).
    Si el vídeo supera `max_duration` s o no tiene URL HTTPS directa, lo recorta y lo aloja
    temporalmente vía `stage_video_url` (CDN HTTPS de Discord) antes de enviarlo.
    """
    persons = [p for p in (person_images or []) if p][:2]
    if not persons:
        raise VideoError("Debes adjuntar al menos 1 imagen de la persona de reemplazo.")
    if not video_bytes and not video_url:
        raise VideoError("Debes proporcionar un vídeo de referencia.")

    probe = await probe_video_meta(video_bytes) if video_bytes else {"duration": 5.0, "aspect_ratio": "16:9"}
    raw_dur = float(probe.get("duration") or 5.0)
    target_dur = max(3, min(int(round(raw_dur)) if raw_dur > 0 else 5, int(max_duration)))

    explicit_ar = str(aspect_ratio or "").strip()
    if explicit_ar in ALL_ASPECT_RATIOS:
        target_ar = explicit_ar
    else:
        target_ar = str(probe.get("aspect_ratio") or "16:9")
        if target_ar not in ALL_ASPECT_RATIOS:
            target_ar = "16:9"

    clean_vid_url = str(video_url or "").strip()
    needs_trim = bool(video_bytes) and raw_dur > float(max_duration) + 0.5
    vid_ref_url = ""

    if clean_vid_url.startswith("https://") and not needs_trim:
        vid_ref_url = clean_vid_url
    else:
        if stage_video_url is not None and video_bytes:
            trimmed = await trim_video_for_input(video_bytes, max_seconds=max_duration) if needs_trim else video_bytes
            try:
                staged = await stage_video_url(trimmed)
                if isinstance(staged, str) and staged.strip().startswith("https://"):
                    vid_ref_url = staged.strip()
            except Exception as err:
                log.warning("faceswap_stage_video_failed err=%s", err)
        if not vid_ref_url and clean_vid_url.startswith("https://"):
            if raw_dur <= 15.0:
                vid_ref_url = clean_vid_url
            else:
                raise VideoError(
                    "El vídeo de referencia dura demasiado (> 15 s) y no se pudo recortar temporalmente. "
                    "Envía un clip corto de hasta 6–10 segundos."
                )

    if not vid_ref_url.startswith("https://"):
        raise VideoError(
            "OpenRouter exige una URL HTTPS pública para el vídeo de referencia. "
            "Adjunta el vídeo directamente en Discord o pasa un enlace directo `https://` a un `.mp4`."
        )

    p_urls = list(person_urls or [])
    ref_items: list[dict] = [{"type": "video_url", "video_url": {"url": vid_ref_url}}]
    for idx, p_raw in enumerate(persons):
        p_url = str(p_urls[idx] or "").strip() if idx < len(p_urls) else ""
        if p_url.startswith("https://"):
            ref_items.append({"type": "image_url", "image_url": {"url": p_url}})
        else:
            ref_items.append(
                {"type": "image_url", "image_url": {"url": images._resize_jpeg_data_uri(p_raw, max_side=1024)}}
            )

    clean_inst = " ".join(str(instruction or "").split())[:600]
    if len(persons) == 1:
        base_prompt = (
            "Face and character replacement on the reference video: replace the main person in the reference "
            "video with the exact person shown in the provided reference photo. Preserve the exact camera motion, "
            "pose, body movement, gestures, lighting, background, clothing context, and timing of the original video "
            "seamlessly and realistically."
        )
    else:
        base_prompt = (
            "Multi-person face and character replacement on the reference video: replace the first person in the "
            "reference video with the person from the first reference photo, and replace the second person with "
            "the person from the second reference photo. Preserve the exact camera motion, poses, movements, "
            "lighting, background, and timing of the original video seamlessly and realistically."
        )
    full_prompt = f"{base_prompt} Extra direction: {clean_inst}" if clean_inst else base_prompt
    if audio and clean_inst:
        inst_lang = detect_prompt_audio_language(clean_inst)
        if inst_lang:
            full_prompt += (
                f" (Audio instruction: all spoken dialogue must be strictly in natural {inst_lang}; "
                f"preserve quoted lines verbatim in {inst_lang}.)"
            )

    candidates = (
        ("bytedance/seedance-2.6-flash", "Seedance 2.6 Flash (Omni FaceSwap 720p)", "720p", _pick_closest(target_dur, (4, 5, 6), 5)),
        ("bytedance/seedance-2.0-mini", "Seedance 2.0 Mini (FaceSwap 480p)", "480p", _pick_closest(target_dur, (4, 5, 6), 5)),
        ("alibaba/happywan", "HappyWan (FaceSwap 480p)", "480p", _pick_closest(target_dur, (3, 4, 5, 6), 5)),
    )

    last_err: VideoError | None = None
    mp4_bytes: bytes | None = None
    used_model = ""
    used_label = ""
    used_res = "480p"
    used_dur = target_dur

    for model_id, label, res, dur in candidates:
        payload = {
            "model": model_id,
            "prompt": full_prompt,
            "duration": dur,
            "resolution": res,
            "aspect_ratio": target_ar,
            "generate_audio": bool(audio),
            "input_references": ref_items,
        }
        try:
            if on_progress:
                await on_progress(
                    f"Enviando trabajo a **{label}** ({dur} s · `{target_ar}` · {len(persons)} persona(s))…"
                )
            mp4_bytes, _ = await _submit_and_poll_video(
                openrouter_key, payload, on_progress=on_progress
            )
            used_model, used_label, used_res, used_dur = model_id, label, res, dur
            break
        except VideoError as err:
            last_err = err
            log.warning("faceswap_attempt_failed model=%s err=%s", model_id, err)
            if _is_non_retryable_video_error(err):
                raise
            continue

    if not mp4_bytes:
        raise last_err or VideoError("No se pudo completar el FaceSwap en vídeo ahora mismo.")

    if on_progress:
        await on_progress("Horneando... · Aplicando acabado final…")
    mp4_bytes = await apply_video_watermark(mp4_bytes)
    return mp4_bytes, {
        "model": used_model,
        "label": used_label,
        "duration": used_dur,
        "resolution": used_res,
        "aspect_ratio": target_ar,
        "audio": bool(audio),
        "persons": len(persons),
    }


async def animate_image_to_gif(
    raw_image: bytes,
    openrouter_key: str,
    *,
    prompt: str = "",
    duration: int = 3,
    aspect_ratio: str | None = None,
    boomerang: bool = False,
    on_progress: ProgressCallback | None = None,
) -> tuple[bytes, dict]:
    """Anima una foto en un GIF optimizado de hasta 3 segundos preservando la relación de aspecto."""
    if not raw_image:
        raise VideoError("Falta una imagen para animar.")
    dur = 2 if int(duration or 3) <= 2 else 3
    clean_prompt = " ".join(str(prompt or "").split())[:900] or (
        "Subtle natural cinematic motion, gentle hair and lighting movement, smooth looping animation, "
        "preserve original subject and art style faithfully."
    )
    frame_uri = images._resize_jpeg_data_uri(raw_image, max_side=768)

    explicit_ar = str(aspect_ratio or "").strip()
    if explicit_ar in ALL_ASPECT_RATIOS:
        target_ar = explicit_ar
    else:
        target_ar = _infer_aspect_ratio(raw_image, ALL_ASPECT_RATIOS, "1:1")

    grok_payload = {
        "model": "x-ai/grok-imagine-video-1.5-lite",
        "prompt": clean_prompt,
        "duration": dur,
        "resolution": "480p",
        "aspect_ratio": target_ar,
        "generate_audio": False,
        "frame_images": [
            {"type": "image_url", "image_url": {"url": frame_uri}, "frame_type": "first_frame"}
        ],
    }
    happywan_payload = {
        "model": "alibaba/happywan",
        "prompt": clean_prompt,
        "duration": dur,
        "resolution": "480p",
        "aspect_ratio": target_ar,
        "generate_audio": False,
        "frame_images": [
            {"type": "image_url", "image_url": {"url": frame_uri}, "frame_type": "first_frame"}
        ],
    }
    mischief_payload = {
        "model": "tbc/mischief-1",
        "prompt": clean_prompt,
        "duration": 3,
        "resolution": "480p",
        "aspect_ratio": "16:9",
        "frame_images": [
            {"type": "image_url", "image_url": {"url": frame_uri}, "frame_type": "first_frame"}
        ],
    }

    # Si es 16:9 y 3 s, Mischief 1 es ultra-barato ($0.015) y conserva el 16:9 exacto;
    # para 1:1, 9:16, 4:3, 3:4 o 21:9 usamos Grok 1.5 Lite / HappyWan para NO deformar la imagen.
    if target_ar == "16:9" and dur == 3:
        attempts = [
            ("tbc/mischief-1", "Mischief 1 (I2V 480p)", mischief_payload),
            ("x-ai/grok-imagine-video-1.5-lite", "Grok Imagine 1.5 Lite (I2V 480p)", grok_payload),
        ]
    else:
        attempts = [
            ("x-ai/grok-imagine-video-1.5-lite", "Grok Imagine 1.5 Lite (I2V 480p)", grok_payload),
            ("alibaba/happywan", "HappyWan (I2V 480p)", happywan_payload),
        ]

    last_err: VideoError | None = None
    mp4_bytes: bytes | None = None
    used_model = ""
    used_label = ""
    for model_id, label, payload in attempts:
        try:
            if on_progress:
                await on_progress(f"Enviando trabajo a **{label}** ({dur} s · `{target_ar}`)…")
            mp4_bytes, _ = await _submit_and_poll_video(
                openrouter_key, payload, on_progress=on_progress
            )
            used_model = model_id
            used_label = label
            break
        except VideoError as err:
            last_err = err
            log.warning("animate_i2v_attempt_failed model=%s err=%s", model_id, err)
            if _is_non_retryable_video_error(err):
                raise
            continue

    if not mp4_bytes:
        raise last_err or VideoError("No se pudo animar la imagen ahora mismo.")

    if on_progress:
        await on_progress("Horneando... · Convirtiendo clip a GIF optimizado…")
    gif_bytes = await mp4_to_gif(
        mp4_bytes, max_seconds=float(dur), boomerang=boomerang, watermark=True
    )
    return gif_bytes, {
        "model": used_model,
        "label": used_label,
        "duration": dur,
        "aspect_ratio": target_ar,
        "boomerang": boomerang,
    }
