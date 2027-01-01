"""Herramientas gratuitas extra para `/agent` (Null).

Incluye:
- Lectura segura de documentos adjuntos (PDF, CSV, JSON, Markdown, código, texto).
- Transcripción y marcas de tiempo de vídeos de YouTube (`youtube-transcript-api`).
- GitHub API pública (repositorios, releases, README).
- Finanzas tradicionales (acciones, ETFs, divisas) vía Yahoo Finance / Stooq.
- Comunidad técnica (Hacker News Algolia + Reddit JSON público).
- Clima y previsión con Open-Meteo (100 % gratis, sin API key).
"""

import asyncio
import csv
import html
import io
import json
import logging
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from . import audio as audio_mod
from .web import Source, validate_url

log = logging.getLogger(__name__)

UA = "Null/2.3.8 (+agent-extras)"
TIMEOUT = httpx.Timeout(18, connect=8)
MAX_DOC_BYTES = 5 * 1024 * 1024
MAX_DOC_CHARS = 18000
YT_MAX_AUDIO_BYTES = 24 * 1024 * 1024
YT_MIN_TRANSCRIPT_CHARS = 40
YT_TRUNCATED_MARKER = "\n[... transcripción truncada ...]"

_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.I)
_VTT_TS_RE = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")
_TS_BRACKET_RE = re.compile(r"\[\d+:\d{2}(?::\d{2})?\]")
_YTDLP_YOUTUBE_PROFILES: tuple[list[str], ...] = (
    [],
    ["--extractor-args", "youtube:player_client=android,web_safari"],
    ["--extractor-args", "youtube:player_client=ios;formats=missing_pot"],
    ["--extractor-args", "youtube:player_client=tv,mweb"],
)

TEXT_EXTENSIONS = (
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".log",
    ".sql",
    ".sh",
    ".rs",
    ".go",
    ".c",
    ".cpp",
    ".h",
    ".java",
)

WMO_CODES = {
    0: "Despejado",
    1: "Mayormente despejado",
    2: "Parcialmente nublado",
    3: "Nublado",
    45: "Niebla",
    48: "Niebla con escarcha",
    51: "Llovizna ligera",
    53: "Llovizna moderada",
    55: "Llovizna densa",
    61: "Lluvia ligera",
    63: "Lluvia moderada",
    65: "Lluvia fuerte",
    71: "Nieve ligera",
    73: "Nieve moderada",
    75: "Nieve intensa",
    80: "Chubascos ligeros",
    81: "Chubascos moderados",
    82: "Chubascos fuertes",
    95: "Tormenta",
    96: "Tormenta con granizo",
    99: "Tormenta fuerte con granizo",
}


class ExtrasError(Exception):
    """Error controlado en herramientas adicionales del agente."""


def extract_document_text(filename: str, raw: bytes, *, max_chars: int = MAX_DOC_CHARS) -> str:
    """Extrae texto limpio de un archivo PDF, CSV, JSON o texto/código."""
    name = str(filename or "archivo").strip()
    low = name.lower()
    if not raw:
        raise ExtrasError("El archivo adjunto está vacío.")
    if len(raw) > MAX_DOC_BYTES:
        raise ExtrasError("El archivo supera el límite de 5 MB.")

    if low.endswith(".pdf"):
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ExtrasError("Falta la librería pypdf para leer archivos PDF.") from None
        try:
            reader = PdfReader(io.BytesIO(raw))
            chunks = []
            total = 0
            for idx, page in enumerate(reader.pages[:60], 1):
                txt = (page.extract_text() or "").strip()
                if not txt:
                    continue
                part = f"[Página {idx}]\n{txt}"
                chunks.append(part)
                total += len(part)
                if total >= max_chars:
                    break
            text = "\n\n".join(chunks).strip()
            if not text:
                raise ExtrasError("El PDF no contiene texto extraíble (puede ser solo escaneado).")
            return text[:max_chars]
        except ExtrasError:
            raise
        except Exception:
            raise ExtrasError("No se pudo leer el PDF adjunto.") from None

    if low.endswith(".json"):
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            return json.dumps(parsed, ensure_ascii=False, indent=2)[:max_chars]
        except Exception:
            return raw.decode("utf-8", errors="replace")[:max_chars]

    if low.endswith(".csv"):
        decoded = raw.decode("utf-8", errors="replace")
        rows = list(csv.reader(io.StringIO(decoded)))
        if not rows:
            raise ExtrasError("El CSV está vacío.")
        preview = "\n".join(" | ".join(r[:16]) for r in rows[:120])
        return f"CSV ({len(rows)} filas):\n{preview}"[:max_chars]

    if low.endswith(TEXT_EXTENSIONS) or b"\x00" not in raw[:2048]:
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            raise ExtrasError("El archivo no contiene texto legible.")
        return text[:max_chars]

    raise ExtrasError("Formato de archivo no soportado (usa PDF, CSV, JSON, Markdown, código o TXT).")


def extract_youtube_id(url_or_id: str) -> str | None:
    s = str(url_or_id or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    try:
        p = urlsplit(s)
    except ValueError:
        return None
    host = (p.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        vid = p.path.strip("/").split("/")[0]
        return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
    if host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if p.path == "/watch":
            vid = (parse_qs(p.query).get("v") or [""])[0]
            return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if p.path.startswith(prefix):
                vid = p.path[len(prefix) :].split("/")[0]
                return vid if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None
    return None


def _fmt_ts(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _fetch_yt_transcript_sync(video_id: str, languages=("es", "es-ES", "es-419", "en")) -> list[dict]:
    from youtube_transcript_api import YouTubeTranscriptApi

    api = YouTubeTranscriptApi()
    if hasattr(api, "fetch"):
        fetched = api.fetch(video_id, languages=list(languages))
        return [{"start": getattr(x, "start", 0), "text": getattr(x, "text", "")} for x in fetched]
    return list(YouTubeTranscriptApi.get_transcript(video_id, languages=list(languages)))


async def youtube_transcript(url_or_id: str, *, max_chars: int = 8000) -> list[Source]:
    """Obtiene título (oEmbed) y transcripción con marcas de tiempo de un vídeo de YouTube."""
    vid = extract_youtube_id(url_or_id)
    if not vid:
        raise ExtrasError("Enlace o ID de YouTube no válido.")
    watch_url = f"https://www.youtube.com/watch?v={vid}"
    title = f"Vídeo de YouTube ({vid})"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as c:
            r = await c.get(
                "https://www.youtube.com/oembed",
                params={"url": watch_url, "format": "json"},
            )
            if r.status_code == 200:
                meta = r.json()
                t = str(meta.get("title") or "").strip()
                author = str(meta.get("author_name") or "").strip()
                if t:
                    title = f"{t} — {author}" if author else t
    except Exception:
        pass

    try:
        entries = await asyncio.to_thread(_fetch_yt_transcript_sync, vid)
    except Exception as e:
        raise ExtrasError(f"No se pudieron obtener subtítulos del vídeo ({type(e).__name__}).") from None

    lines = []
    size = 0
    for item in entries:
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        line = f"[{_fmt_ts(float(item.get('start') or 0))}] {text}"
        lines.append(line)
        size += len(line) + 1
        if size >= max_chars:
            lines.append("... (transcripción recortada por longitud)")
            break
    if not lines:
        raise ExtrasError("El vídeo no devolvió subtítulos legibles.")
    return [Source(1, title[:200], watch_url, "\n".join(lines)[:max_chars], True)]


def is_youtube_url(url: str) -> bool:
    """True si `url` es una URL HTTP(S) válida de un vídeo/short/directo de YouTube."""
    s = str(url or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        return False
    return extract_youtube_id(s) is not None


def extract_youtube_urls(text: str, *, limit: int = 2) -> list[str]:
    """Extrae hasta `limit` URLs únicas de vídeos de YouTube presentes en `text`."""
    cap = max(0, int(limit or 0))
    if not cap:
        return []
    found: list[str] = []
    seen_ids: set[str] = set()
    for raw in _URL_RE.findall(str(text or "")):
        candidate = raw.rstrip(".,;:!?)]}\"'")
        try:
            clean = validate_url(candidate)
        except ValueError:
            continue
        vid = extract_youtube_id(clean)
        if not vid or vid in seen_ids:
            continue
        seen_ids.add(vid)
        found.append(clean)
        if len(found) >= cap:
            break
    return found


def parse_vtt_text(vtt: str) -> str:
    """Limpia subtítulos WebVTT/SRT eliminando cabeceras, timestamps, etiquetas y líneas repetidas."""
    raw = str(vtt or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""
    kept: list[str] = []
    in_cue = False
    skip_block = False
    for raw_line in raw.split("\n"):
        stripped = raw_line.strip()
        if not stripped:
            in_cue = False
            skip_block = False
            continue
        if _VTT_TS_RE.match(stripped):
            in_cue = True
            skip_block = False
            continue
        if skip_block:
            continue
        if not in_cue:
            if stripped.startswith(("NOTE", "STYLE", "REGION")):
                skip_block = True
            continue
        no_tags = _VTT_TAG_RE.sub("", raw_line)
        clean = " ".join(html.unescape(no_tags).split()).strip()
        if not clean:
            continue
        norm = clean.casefold()
        if kept:
            prev_norm = kept[-1].casefold()
            if norm == prev_norm or (len(kept) >= 2 and norm == kept[-2].casefold()):
                continue
            if norm.startswith(prev_norm) and len(clean) > len(kept[-1]):
                kept[-1] = clean
                continue
            if prev_norm.endswith(norm):
                continue
        kept.append(clean)
    return " ".join(kept).strip()


def _find_ytdlp_bin() -> str | None:
    """Prioriza `yt-dlp` del virtualenv activo sobre el del PATH del sistema."""
    venv_bin = Path(sys.executable).parent / "yt-dlp"
    if venv_bin.is_file():
        return str(venv_bin)
    found = shutil.which("yt-dlp")
    if found:
        return found
    if Path("/usr/bin/yt-dlp").is_file():
        return "/usr/bin/yt-dlp"
    return None


def _detect_js_runtime() -> str | None:
    """Devuelve `node:/usr/bin/node` si existe, o busca `node`/`deno` en PATH."""
    if Path("/usr/bin/node").is_file():
        return "node:/usr/bin/node"
    for name in ("node", "deno"):
        found = shutil.which(name)
        if found:
            return f"{name}:{found}"
    return None


def _usable_transcript_len(text: str) -> int:
    stripped = _TS_BRACKET_RE.sub("", str(text or ""))
    return len(" ".join(stripped.split()))


def _truncate_transcript(text: str, max_chars: int) -> str:
    clean = str(text or "").strip()
    if max_chars <= 0 or len(clean) <= max_chars:
        return clean
    if max_chars > len(YT_TRUNCATED_MARKER) + 16:
        cutoff = max_chars - len(YT_TRUNCATED_MARKER)
        head = clean[:cutoff].rstrip()
        if cutoff > 80 and " " in head[-60:]:
            head = head.rsplit(" ", 1)[0].rstrip()
        return head + YT_TRUNCATED_MARKER
    return clean[:max_chars].rstrip() + YT_TRUNCATED_MARKER


async def _run_ytdlp(
    args: list[str],
    *,
    timeout: float = 18.0,
    cwd: str | None = None,
) -> tuple[int, str, str]:
    """Ejecuta `yt-dlp` de forma asíncrona con timeout estricto y limpieza del subproceso."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
        )
    except (FileNotFoundError, OSError) as err:
        return -1, "", str(err)

    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass
        return -2, "", "timeout"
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

    return (
        int(proc.returncode or 0),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _pick_sub_lang(subs: dict, auto_subs: dict, video_lang: str = "") -> tuple[str | None, bool]:
    """Selecciona un único idioma de subtítulos (manual primero, luego auto) evitando `live_chat`."""
    manual = {k: v for k, v in (subs or {}).items() if k and k != "live_chat"}
    auto = {k: v for k, v in (auto_subs or {}).items() if k and k != "live_chat"}
    vlang = str(video_lang or "").strip()

    def _choose(pool: dict, *, prefer_orig: bool) -> str | None:
        if not pool:
            return None
        keys = list(pool.keys())
        priorities = (
            ("es-orig", "es", "es-ES", "es-419")
            if prefer_orig
            else ("es", "es-ES", "es-419")
        )
        for cand in priorities:
            if cand in pool:
                return cand
        for k in keys:
            if k.lower().startswith("es"):
                return k
        en_priorities = (
            ("en-orig", "en", "en-US", "en-GB")
            if prefer_orig
            else ("en", "en-US", "en-GB")
        )
        for cand in en_priorities:
            if cand in pool:
                return cand
        for k in keys:
            if k.lower().startswith("en"):
                return k
        if prefer_orig:
            for k in keys:
                if k.lower().endswith("-orig"):
                    return k
        if vlang:
            if vlang in pool:
                return vlang
            prefix = vlang.split("-", 1)[0].lower()
            for k in keys:
                if k.lower() == prefix or k.lower().startswith(prefix + "-"):
                    return k
        return keys[0]

    picked = _choose(manual, prefer_orig=False)
    if picked:
        return picked, True
    picked = _choose(auto, prefer_orig=True)
    if picked:
        return picked, False
    return None, False


async def _probe_youtube_metadata(
    watch_url: str, ytdlp_bin: str | None, js_rt: str | None
) -> dict:
    """Capa 0: obtiene metadatos del vídeo con `yt-dlp --dump-single-json` sin descargar media."""
    if not ytdlp_bin:
        return {}
    cmd = [
        ytdlp_bin,
        "--dump-single-json",
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        "--no-exec",
        "--force-ipv4",
    ]
    if js_rt:
        cmd.extend(["--js-runtimes", js_rt])
    cmd.append(watch_url)
    rc, stdout, _ = await _run_ytdlp(cmd, timeout=18.0)
    if rc != 0 or not stdout.strip():
        return {}
    raw = stdout.strip()
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except ValueError:
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        return data
                except ValueError:
                    continue
    return {}


async def _fetch_ytdlp_subtitles(
    watch_url: str,
    ytdlp_bin: str | None,
    js_rt: str | None,
    meta: dict,
) -> str:
    """Capa 1b: descarga subtítulos/auto-captions con `yt-dlp --skip-download` y limpia el `.vtt`."""
    if not ytdlp_bin:
        return ""
    if meta:
        chosen_lang, is_manual = _pick_sub_lang(
            meta.get("subtitles") or {},
            meta.get("automatic_captions") or {},
            str(meta.get("language") or ""),
        )
        if not chosen_lang:
            return ""
        sub_flags = ["--write-subs"] if is_manual else ["--write-auto-subs"]
        sub_langs = chosen_lang
    else:
        sub_flags = ["--write-subs", "--write-auto-subs"]
        sub_langs = "es-orig,es,es-ES,es-419,en-orig,en,en-US,-live_chat"

    with tempfile.TemporaryDirectory(prefix="null_yt_subs_") as tmp_str:
        tmp = Path(tmp_str)
        cmd = [
            ytdlp_bin,
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            "--no-progress",
            "--no-exec",
            "--force-ipv4",
            *sub_flags,
            "--sub-langs",
            sub_langs,
            "--sub-format",
            "vtt/srt/ttml/best",
            "--convert-subs",
            "vtt",
        ]
        if js_rt:
            cmd.extend(["--js-runtimes", js_rt])
        cmd.extend(["-o", str(tmp / "sub.%(ext)s"), watch_url])

        await _run_ytdlp(cmd, timeout=25.0)
        candidates = sorted(
            (p for p in tmp.iterdir() if p.is_file() and p.suffix.lower() in (".vtt", ".srt")),
            key=lambda p: (
                0 if ".es" in p.name.lower() else (1 if ".en" in p.name.lower() else 2),
                -p.stat().st_size,
            ),
        )
        for sub_file in candidates:
            try:
                content = sub_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parsed = parse_vtt_text(content)
            if _usable_transcript_len(parsed) >= YT_MIN_TRANSCRIPT_CHARS:
                return parsed
    return ""


async def _download_youtube_audio(
    watch_url: str,
    ytdlp_bin: str | None,
    js_rt: str | None,
    *,
    max_audio_seconds: int,
) -> tuple[bytes | None, str]:
    """Capa 2a: descarga solo pista ligera de audio (<24 MB) con respaldo multiproveedor de clientes."""
    if not ytdlp_bin:
        return None, "yt-dlp no disponible"
    last_detail = ""
    non_retryable = (
        "private video",
        "this video is private",
        "video unavailable",
        "this video has been removed",
        "members-only",
        "age-restricted",
        "confirm your age",
        "live event",
        "is a live stream",
        "larger than max-filesize",
        "does not pass filter",
    )
    with tempfile.TemporaryDirectory(prefix="null_yt_audio_") as tmp_str:
        tmp = Path(tmp_str)
        out_tpl = str(tmp / "audio.%(ext)s")
        for profile in _YTDLP_YOUTUBE_PROFILES:
            for existing in list(tmp.iterdir()):
                if existing.is_file():
                    try:
                        existing.unlink()
                    except OSError:
                        pass
            cmd = [
                ytdlp_bin,
                "--no-playlist",
                "--no-warnings",
                "--no-progress",
                "--no-exec",
                "--no-part",
                "--force-ipv4",
                "--retries",
                "2",
                "--fragment-retries",
                "2",
                "--restrict-filenames",
                "-f",
                "bestaudio[filesize<20M]/bestaudio/worst",
                "--max-filesize",
                "24M",
                "--match-filter",
                f"duration <=? {int(max_audio_seconds)} & !is_live",
            ]
            if js_rt:
                cmd.extend(["--js-runtimes", js_rt])
            cmd.extend(profile)
            cmd.extend(["-o", out_tpl, watch_url])

            rc, stdout, stderr = await _run_ytdlp(cmd, timeout=45.0)
            detail = "\n".join(p for p in (stderr.strip(), stdout.strip()) if p)
            last_detail = detail

            files = sorted(
                (p for p in tmp.iterdir() if p.is_file() and not p.name.endswith(".part")),
                key=lambda p: p.stat().st_size,
                reverse=True,
            )
            if rc == 0 and files:
                audio_file = files[0]
                size = audio_file.stat().st_size
                if 0 < size <= YT_MAX_AUDIO_BYTES:
                    try:
                        return audio_file.read_bytes(), audio_file.name
                    except OSError as err:
                        last_detail = str(err)
                elif size > YT_MAX_AUDIO_BYTES:
                    return None, "larger than max-filesize"
            low = detail.lower()
            if any(tok in low for tok in non_retryable):
                break
    return None, last_detail[:240]


async def fetch_youtube_context(
    url: str,
    *,
    groq_api_key: str = "",
    google_api_key: str = "",
    max_audio_seconds: int = 600,
    max_chars: int = 10000,
) -> dict:
    """Lector gratuito de YouTube en 2 capas (0 MB subtítulos -> audio Whisper <= 10 min).

    Capa 0: Sonda de metadatos (`--dump-single-json --skip-download`, 0 MB).
    Capa 1: Subtítulos / auto-captions (`youtube_transcript` -> `yt-dlp --skip-download` VTT),
            sin límite de duración y 0 MB de vídeo descargado.
    Capa 2: Solo si Capa 1 no dio transcripción utilizable (<40 chars):
            - Si `duration > max_audio_seconds`, NO descarga nada y devuelve `too_long_no_subs`.
            - Si `duration <= max_audio_seconds` (o desconocida con `--match-filter`), descarga
              solo audio ligero y transcribe gratis con Groq Whisper / Gemini Flash Lite.
    """
    vid = extract_youtube_id(url)
    if not vid:
        return {
            "ok": False,
            "status": "invalid_url",
            "source": "metadata_only",
            "title": "",
            "channel": "",
            "duration": None,
            "description": "",
            "text": "",
            "note": "Enlace de YouTube no válido.",
            "url": str(url or ""),
        }

    watch_url = f"https://www.youtube.com/watch?v={vid}"
    ytdlp_bin = _find_ytdlp_bin()
    js_rt = _detect_js_runtime()

    # Capa 0: Metadatos (0 MB de vídeo)
    meta: dict = {}
    try:
        meta = await _probe_youtube_metadata(watch_url, ytdlp_bin, js_rt)
    except Exception as err:
        log.debug("yt_metadata_probe_failed vid=%s err=%s", vid, err)
        meta = {}

    title = str(meta.get("title") or "").strip()
    channel = str(meta.get("channel") or meta.get("uploader") or "").strip()
    description = " ".join(str(meta.get("description") or "").split())[:600]
    duration: int | None = None
    raw_dur = meta.get("duration")
    if raw_dur is not None:
        try:
            dur_val = float(raw_dur)
            if dur_val >= 0:
                duration = int(round(dur_val))
        except (TypeError, ValueError):
            duration = None
    is_live = bool(meta.get("is_live"))

    # Capa 1a: Subtítulos vía youtube-transcript-api (0 MB, cualquier duración)
    sub_text = ""
    try:
        sources = await youtube_transcript(watch_url, max_chars=max(max_chars + 500, 12000))
        if sources:
            cand = str(sources[0].text or "").strip()
            if not title and sources[0].title:
                raw_t = str(sources[0].title).strip()
                if " — " in raw_t:
                    t_part, c_part = raw_t.rsplit(" — ", 1)
                    title = t_part.strip()
                    if not channel:
                        channel = c_part.strip()
                else:
                    title = raw_t
            if _usable_transcript_len(cand) >= YT_MIN_TRANSCRIPT_CHARS:
                sub_text = cand
    except Exception:
        pass

    # Capa 1b: Subtítulos / auto-captions vía yt-dlp --skip-download (0 MB, cualquier duración)
    if not sub_text:
        try:
            cand_vtt = await _fetch_ytdlp_subtitles(watch_url, ytdlp_bin, js_rt, meta)
            if _usable_transcript_len(cand_vtt) >= YT_MIN_TRANSCRIPT_CHARS:
                sub_text = cand_vtt
        except Exception as err:
            log.debug("yt_vtt_subs_failed vid=%s err=%s", vid, err)

    if sub_text:
        return {
            "ok": True,
            "status": "ok",
            "source": "subtitles",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": _truncate_transcript(sub_text, max_chars),
            "note": "Transcripción obtenida gratis desde subtítulos de YouTube (0 MB descargados).",
            "url": watch_url,
        }

    # Capa 2: Fallback de transcripción de audio con tope estricto de duración
    if is_live:
        return {
            "ok": False,
            "status": "live_stream_no_subs",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": "El vídeo es un directo en vivo sin subtítulos disponibles.",
            "url": watch_url,
        }

    if duration is not None and duration > int(max_audio_seconds):
        return {
            "ok": False,
            "status": "too_long_no_subs",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": (
                f"El vídeo no tiene subtítulos disponibles y dura {_fmt_ts(duration)}, "
                f"superando el límite de {_fmt_ts(int(max_audio_seconds))} para transcripción de audio."
            ),
            "url": watch_url,
        }

    if not groq_api_key and not google_api_key:
        return {
            "ok": False,
            "status": "no_transcript",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": "El vídeo no tiene subtítulos y no hay clave gratuita de transcripción configurada.",
            "url": watch_url,
        }

    audio_bytes, audio_info = await _download_youtube_audio(
        watch_url,
        ytdlp_bin,
        js_rt,
        max_audio_seconds=int(max_audio_seconds),
    )
    if not audio_bytes:
        low_err = str(audio_info or "").lower()
        if "does not pass filter" in low_err:
            return {
                "ok": False,
                "status": "too_long_no_subs",
                "source": "metadata_only",
                "title": title,
                "channel": channel,
                "duration": duration,
                "description": description,
                "text": "",
                "note": (
                    f"El vídeo no tiene subtítulos disponibles y supera el límite de "
                    f"{_fmt_ts(int(max_audio_seconds))} para transcripción de audio."
                ),
                "url": watch_url,
            }
        return {
            "ok": False,
            "status": "no_transcript",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": "El vídeo no tiene subtítulos y no se pudo obtener su pista de audio.",
            "url": watch_url,
        }

    try:
        tr = await audio_mod.transcribe(
            audio_bytes,
            filename=audio_info,
            groq_key=groq_api_key,
            google_key=google_api_key,
            timeout=60.0,
        )
    except Exception as err:
        log.warning("yt_whisper_failed vid=%s err=%s", vid, err)
        return {
            "ok": False,
            "status": "no_transcript",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": "El vídeo no tiene subtítulos y no se pudo transcribir su audio en este momento.",
            "url": watch_url,
        }

    tr_text = str(getattr(tr, "text", "") or "").strip()
    if not tr_text:
        return {
            "ok": False,
            "status": "no_transcript",
            "source": "metadata_only",
            "title": title,
            "channel": channel,
            "duration": duration,
            "description": description,
            "text": "",
            "note": "No se detectó voz entendible en el audio del vídeo.",
            "url": watch_url,
        }

    if duration is None and getattr(tr, "duration", 0):
        try:
            duration = int(round(float(tr.duration)))
        except (TypeError, ValueError):
            pass

    provider = str(getattr(tr, "provider", "Groq Whisper") or "Groq Whisper")
    return {
        "ok": True,
        "status": "ok",
        "source": "whisper",
        "title": title,
        "channel": channel,
        "duration": duration,
        "description": description,
        "text": _truncate_transcript(tr_text, max_chars),
        "note": f"Audio transcrito gratis con {provider}.",
        "url": watch_url,
    }


async def github_search(query: str, *, limit: int = 5, token: str = "") -> list[Source]:
    """Busca repositorios en la API pública de GitHub (con token opcional)."""
    q = " ".join(str(query or "").split())[:200]
    if not q:
        raise ExtrasError("Consulta de GitHub vacía.")
    limit = max(1, min(int(limit or 5), 8))
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    tok = str(token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers=headers) as c:
        r = await c.get(
            "https://api.github.com/search/repositories",
            params={"q": q, "sort": "stars", "order": "desc", "per_page": limit},
        )
        if r.status_code == 403:
            raise ExtrasError("Límite temporal de la API pública de GitHub alcanzado.")
        if r.status_code != 200:
            raise ExtrasError(f"GitHub respondió HTTP {r.status_code}.")
        items = (r.json() or {}).get("items") or []

    sources = []
    for item in items:
        raw_url = item.get("html_url") or ""
        try:
            url = validate_url(raw_url)
        except ValueError:
            continue
        full_name = str(item.get("full_name") or "repo")
        stars = int(item.get("stargazers_count") or 0)
        forks = int(item.get("forks_count") or 0)
        lang = item.get("language") or "?"
        updated = str(item.get("pushed_at") or "")[:10]
        desc = str(item.get("description") or "Sin descripción.")[:400]
        lic = ((item.get("license") or {}).get("spdx_id")) or "?"
        body = (
            f"{full_name} · ⭐ {stars:,} · forks {forks:,} · {lang} · licencia {lic} · act. {updated}\n"
            f"{desc}"
        )
        sources.append(Source(len(sources) + 1, full_name, url, body, True))
    return sources


STOCK_ALIASES = {
    "apple": "AAPL",
    "nvidia": "NVDA",
    "tesla": "TSLA",
    "microsoft": "MSFT",
    "google": "GOOGL",
    "alphabet": "GOOGL",
    "amazon": "AMZN",
    "meta": "META",
    "facebook": "META",
    "netflix": "NFLX",
    "amd": "AMD",
    "intel": "INTC",
    "tsmc": "TSM",
    "broadcom": "AVGO",
    "oracle": "ORCL",
    "palantir": "PLTR",
    "spotify": "SPOT",
    "uber": "UBER",
    "disney": "DIS",
    "coca-cola": "KO",
    "cocacola": "KO",
    "berkshire": "BRK-B",
    "sp500": "^GSPC",
    "s&p500": "^GSPC",
    "s&p 500": "^GSPC",
    "nasdaq": "^IXIC",
    "nasdaq100": "^NDX",
    "dow": "^DJI",
    "dowjones": "^DJI",
    "ibex": "^IBEX",
    "ibex35": "^IBEX",
    "santander": "SAN.MC",
    "bbva": "BBVA.MC",
    "inditex": "ITX.MC",
    "telefonica": "TEF.MC",
    "iberdrola": "IBE.MC",
    "oro": "GC=F",
    "gold": "GC=F",
    "plata": "SI=F",
    "petroleo": "CL=F",
    "brent": "BZ=F",
    "eurusd": "EURUSD=X",
    "eur/usd": "EURUSD=X",
    "gbpusd": "GBPUSD=X",
    "usdjpy": "USDJPY=X",
}


def stock_symbol(ticker: str) -> str:
    """Normaliza un ticker o alias común de acción/ETF/índice/divisa."""
    raw = str(ticker or "").strip().lstrip("$")
    folded = re.sub(r"\s+", " ", raw.lower())
    compact = folded.replace(" ", "")
    if folded in STOCK_ALIASES:
        return STOCK_ALIASES[folded]
    if compact in STOCK_ALIASES:
        return STOCK_ALIASES[compact]
    return re.sub(r"[^A-Za-z0-9.^=\-]", "", raw.upper())[:20]


async def finance_series(ticker: str, *, period: str = "1mo") -> tuple[str, list[tuple[str, float]], Source]:
    """Obtiene cotización y serie histórica de acciones/ETFs/divisas (Yahoo Finance / Stooq)."""
    sym = stock_symbol(ticker)
    if not sym:
        raise ExtrasError("Símbolo financiero vacío (ej. AAPL, NVDA, MSFT, SPY, EURUSD=X).")
    valid_range = period if period in ("5d", "1mo", "3mo", "6mo", "1y") else "1mo"
    interval = "1h" if valid_range == "5d" else "1d"

    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as c:
        # 1) Intenta Yahoo Finance chart API pública.
        try:
            r = await c.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}",
                params={"range": valid_range, "interval": interval},
            )
            if r.status_code == 200:
                res = (((r.json() or {}).get("chart") or {}).get("result") or [None])[0]
                if res:
                    meta = res.get("meta") or {}
                    stamps = res.get("timestamp") or []
                    closes = ((((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close")) or []
                    points = []
                    for ts, val in zip(stamps, closes):
                        if val is None:
                            continue
                        import time as _time

                        fmt = "%d/%m %H:%M" if interval == "1h" else "%d/%m"
                        points.append((_time.strftime(fmt, _time.gmtime(int(ts))), float(val)))
                    if len(points) >= 2:
                        currency = meta.get("currency") or "USD"
                        name = meta.get("shortName") or meta.get("symbol") or sym
                        last_v = float(meta.get("regularMarketPrice") or points[-1][1])
                        first_v = points[0][1]
                        chg = (last_v - first_v) / first_v * 100 if first_v else 0.0
                        hi = max(v for _, v in points)
                        lo = min(v for _, v in points)
                        text = (
                            f"{name} ({sym})\n"
                            f"Precio actual: {last_v:,.2f} {currency} ({valid_range}: {chg:+.2f} %)\n"
                            f"Máximo periodo: {hi:,.2f} · Mínimo periodo: {lo:,.2f}"
                        )
                        url = f"https://finance.yahoo.com/quote/{quote(sym, safe='')}"
                        return sym, points, Source(1, f"{sym} en Yahoo Finance", url, text, True)
        except Exception:
            pass

        # 2) Respaldo Stooq CSV público (ej. aapl.us).
        stooq_sym = sym.lower() if "." in sym else f"{sym.lower()}.us"
        try:
            r = await c.get("https://stooq.com/q/d/l/", params={"s": stooq_sym, "i": "d"})
            if r.status_code == 200 and "Date,Open,High,Low,Close" in r.text:
                rows = list(csv.DictReader(io.StringIO(r.text)))
                take = {"5d": 7, "1mo": 22, "3mo": 66, "6mo": 130, "1y": 252}[valid_range]
                rows = [x for x in rows if x.get("Close")][-take:]
                points = [(x["Date"][5:].replace("-", "/"), float(x["Close"])) for x in rows]
                if len(points) >= 2:
                    last_v, first_v = points[-1][1], points[0][1]
                    chg = (last_v - first_v) / first_v * 100 if first_v else 0.0
                    text = (
                        f"{sym} (Stooq)\n"
                        f"Último cierre: {last_v:,.2f} ({valid_range}: {chg:+.2f} %)\n"
                        f"Máximo: {max(v for _, v in points):,.2f} · Mínimo: {min(v for _, v in points):,.2f}"
                    )
                    url = f"https://stooq.com/q/?s={quote(stooq_sym, safe='')}"
                    return sym, points, Source(1, f"{sym} en Stooq", url, text, True)
        except Exception:
            pass

    raise ExtrasError(f"No se encontraron datos financieros para `{sym}`.")


async def stock_quote(ticker: str) -> dict:
    """Cotización rápida actual de una acción, ETF, índice o divisa (Yahoo Finance / Stooq)."""
    sym = stock_symbol(ticker)
    if not sym:
        raise ExtrasError("Símbolo financiero vacío (ej. AAPL, NVDA, MSFT, SPY, SAN.MC).")

    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as c:
        try:
            r = await c.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}",
                params={"range": "5d", "interval": "1d"},
            )
            if r.status_code == 200:
                res = (((r.json() or {}).get("chart") or {}).get("result") or [None])[0]
                if res:
                    meta = res.get("meta") or {}
                    closes = [
                        float(v)
                        for v in ((((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or [])
                        if v is not None
                    ]
                    price = meta.get("regularMarketPrice")
                    if price is None and closes:
                        price = closes[-1]
                    if price is not None:
                        price = float(price)
                        prev = meta.get("chartPreviousClose") or (closes[-2] if len(closes) >= 2 else price)
                        prev = float(prev) if prev else price
                        chg = ((price - prev) / prev * 100.0) if prev else 0.0
                        return {
                            "symbol": str(meta.get("symbol") or sym).upper(),
                            "name": str(meta.get("shortName") or meta.get("symbol") or sym),
                            "price": price,
                            "currency": str(meta.get("currency") or "USD"),
                            "change_pct": chg,
                            "url": f"https://finance.yahoo.com/quote/{quote(sym, safe='')}",
                        }
        except Exception:
            pass

        stooq_sym = sym.lower() if "." in sym else f"{sym.lower()}.us"
        try:
            r = await c.get("https://stooq.com/q/d/l/", params={"s": stooq_sym, "i": "d"})
            if r.status_code == 200 and "Date,Open,High,Low,Close" in r.text:
                rows = [x for x in csv.DictReader(io.StringIO(r.text)) if x.get("Close")][-5:]
                if rows:
                    price = float(rows[-1]["Close"])
                    prev = float(rows[-2]["Close"]) if len(rows) >= 2 else price
                    chg = ((price - prev) / prev * 100.0) if prev else 0.0
                    return {
                        "symbol": sym,
                        "name": sym,
                        "price": price,
                        "currency": "USD",
                        "change_pct": chg,
                        "url": f"https://stooq.com/q/?s={quote(stooq_sym, safe='')}",
                    }
        except Exception:
            pass

    raise ExtrasError(f"No se encontró la cotización para `{sym}`.")


async def community_search(query: str, *, source: str = "auto", limit: int = 5) -> list[Source]:
    """Busca discusiones reales en Hacker News (Algolia) y/o Reddit (JSON público)."""
    q = " ".join(str(query or "").split())[:200]
    if not q:
        raise ExtrasError("Consulta de comunidad vacía.")
    limit = max(1, min(int(limit or 5), 8))
    src = str(source or "auto").lower()
    out: list[Source] = []

    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as c:
        if src in ("auto", "hn", "hackernews"):
            try:
                r = await c.get(
                    "https://hn.algolia.com/api/v1/search",
                    params={"query": q, "tags": "story", "hitsPerPage": limit},
                )
                if r.status_code == 200:
                    for hit in (r.json() or {}).get("hits") or []:
                        oid = hit.get("objectID")
                        title = str(hit.get("title") or "").strip()
                        raw_url = hit.get("url") or (f"https://news.ycombinator.com/item?id={oid}" if oid else "")
                        if not title or not raw_url:
                            continue
                        try:
                            url = validate_url(raw_url)
                        except ValueError:
                            continue
                        pts = hit.get("points") or 0
                        cmts = hit.get("num_comments") or 0
                        date = str(hit.get("created_at") or "")[:10]
                        body = f"Hacker News · {pts} pts · {cmts} comentarios · {date}"
                        out.append(Source(len(out) + 1, title[:200], url, body, True))
            except Exception:
                pass

        if src in ("auto", "reddit") and len(out) < limit:
            try:
                r = await c.get(
                    "https://www.reddit.com/search.json",
                    params={"q": q, "limit": limit, "sort": "relevance"},
                )
                if r.status_code == 200:
                    children = (((r.json() or {}).get("data") or {}).get("children")) or []
                    for item in children:
                        d = item.get("data") or {}
                        title = str(d.get("title") or "").strip()
                        permalink = d.get("permalink") or ""
                        if not title or not permalink:
                            continue
                        try:
                            url = validate_url("https://www.reddit.com" + permalink)
                        except ValueError:
                            continue
                        sub = d.get("subreddit_name_prefixed") or "r/reddit"
                        score = d.get("score") or 0
                        cmts = d.get("num_comments") or 0
                        snippet = " ".join(str(d.get("selftext") or "").split())[:450]
                        body = f"{sub} · {score} pts · {cmts} comentarios\n{snippet}".strip()
                        out.append(Source(len(out) + 1, title[:200], url, body, True))
                        if len(out) >= limit:
                            break
            except Exception:
                pass

    return out[:limit]


async def weather_forecast(city: str) -> list[Source]:
    """Clima actual y previsión a 5 días con Open-Meteo (100 % gratis, sin API key)."""
    q = " ".join(str(city or "").split())[:100]
    if not q:
        raise ExtrasError("Indica una ciudad para consultar el clima.")
    async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False, headers={"User-Agent": UA}) as c:
        geo = await c.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": q, "count": 1, "language": "es", "format": "json"},
        )
        if geo.status_code != 200:
            raise ExtrasError("No se pudo geocodificar la ciudad.")
        results = (geo.json() or {}).get("results") or []
        if not results:
            raise ExtrasError(f"No encuentro la ciudad `{q}`.")
        loc = results[0]
        lat, lon = loc["latitude"], loc["longitude"]
        label = ", ".join(x for x in (loc.get("name"), loc.get("admin1"), loc.get("country")) if x)

        w = await c.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "forecast_days": 5,
                "timezone": "auto",
            },
        )
        if w.status_code != 200:
            raise ExtrasError("Open-Meteo no devolvió la previsión.")
        data = w.json() or {}

    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    cur_desc = WMO_CODES.get(int(cur.get("weather_code") or 0), "Variable")
    lines = [
        f"Ubicación: {label} ({lat:.2f}, {lon:.2f})",
        f"Ahora: {cur.get('temperature_2m')} °C (sensación {cur.get('apparent_temperature')} °C) · "
        f"{cur_desc} · humedad {cur.get('relative_humidity_2m')} % · viento {cur.get('wind_speed_10m')} km/h",
        "Previsión 5 días:",
    ]
    dates = daily.get("time") or []
    tmins = daily.get("temperature_2m_min") or []
    tmaxs = daily.get("temperature_2m_max") or []
    probs = daily.get("precipitation_probability_max") or []
    codes = daily.get("weather_code") or []
    for d, tmin, tmax, prob, code in zip(dates, tmins, tmaxs, probs, codes):
        desc = WMO_CODES.get(int(code or 0), "Variable")
        lines.append(f"- {d}: {tmin}°C / {tmax}°C · lluvia {prob}% · {desc}")

    return [Source(1, f"Clima en {label}", "https://open-meteo.com/", "\n".join(lines), True)]


__all__ = [
    "ExtrasError",
    "community_search",
    "extract_document_text",
    "extract_youtube_id",
    "extract_youtube_urls",
    "fetch_youtube_context",
    "finance_series",
    "github_search",
    "is_youtube_url",
    "parse_vtt_text",
    "stock_quote",
    "stock_symbol",
    "weather_forecast",
    "youtube_transcript",
]
