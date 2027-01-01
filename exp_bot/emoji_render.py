"""Renderizado de Google Noto Color Emoji (COLRv1) para tarjetas y Media FX en Pillow.

Usa `pango-view` con la fuente del sistema `Noto Color Emoji` (Google, nunca Microsoft)
para rasterizar cada clúster emoji en RGBA transparente a alta resolución (128 px),
cachearlo en memoria y escalarlo limpiamente sobre cualquier lienzo Pillow junto al texto.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

PANGO_VIEW_BIN = shutil.which("pango-view") or "/usr/bin/pango-view"
NOTO_COLOR_FONT_FAMILY = "Noto Color Emoji"

# Bloques Unicode de emojis (sin capturar texto latino, CJK ni puntuación común como · — … •).
_EMOJI_BASE = (
    r"(?:"
    r"[\U0001F1E6-\U0001F1FF]{2}"  # banderas ISO
    r"|[0-9#*]\uFE0F?\u20E3"  # keycaps 1️⃣ #️⃣ *️⃣
    r"|[\u00A9\u00AE]\uFE0F"  # ©️ ®️ con presentación emoji explícita
    r"|\U0001F3F4[\U000E0061-\U000E007A]{2,}\U000E007F"  # tag flags (🏴󠁧󠁢󠁥󠁮󠁧󠁿)
    r"|(?:"
    r"[\U0001F300-\U0001FAFF"  # pictographs, emoticons, transport, supplemental, extended-A
    r"\U0001F000-\U0001F0FF"  # mahjong, playing cards
    r"\U0001F100-\U0001F1FF"  # enclosed alphanumeric supplement
    r"\u2600-\u27BF"  # misc symbols & dingbats (☀️ ❤️ ✨ ⚡ ✔️ ❌)
    r"\u231A-\u231B\u23E9-\u23F3\u23F8-\u23FA"  # watch, hourglass, media controls
    r"\u25AA-\u25AB\u25B6\u25C0\u25FB-\u25FE"  # geometric squares/triangles
    r"\u2934-\u2935\u2B05-\u2B07\u2B1B-\u2B1C\u2B50\u2B55"  # arrows, star, circle
    r"\u3030\u303D\u3297\u3299"  # wavy dash, part alternation, CJK circled
    r"\u203C\u2049\u2122\u2139\u2194-\u2199\u21A9-\u21AA]"
    r"[\uFE0F\uFE0E]?[\U0001F3FB-\U0001F3FF]?"
    r")"
    r")"
)
_EMOJI_CLUSTER_RE = re.compile(
    rf"{_EMOJI_BASE}(?:\u200D{_EMOJI_BASE})*",
    re.UNICODE,
)


def contains_emoji(text: str) -> bool:
    """Devuelve `True` si `text` contiene al menos un emoji renderizable."""
    if not text:
        return False
    return any(not m.group(0).endswith("\uFE0E") for m in _EMOJI_CLUSTER_RE.finditer(text))


def split_emoji_runs(text: str) -> list[tuple[bool, str]]:
    """Divide `text` en una lista de `(is_emoji, segment)` preservando el orden exacto."""
    if not text:
        return []
    runs: list[tuple[bool, str]] = []
    pos = 0
    for m in _EMOJI_CLUSTER_RE.finditer(text):
        start, end = m.span()
        if start > pos:
            runs.append((False, text[pos:start]))
        seg = m.group(0)
        # Si tiene selector de texto explícito (\uFE0E), se deja al motor de texto normal.
        if seg.endswith("\uFE0E"):
            runs.append((False, seg))
        else:
            runs.append((True, seg))
        pos = end
    if pos < len(text):
        runs.append((False, text[pos:]))
    return runs


def _font_px_size(font: ImageFont.FreeTypeFont | ImageFont.ImageFont) -> int:
    size = getattr(font, "size", None)
    if isinstance(size, (int, float)) and size > 0:
        return max(10, int(round(size)))
    return 16


@lru_cache(maxsize=512)
def render_noto_emoji_master(seq: str) -> Image.Image | None:
    """Rasteriza un emoji con Google Noto Color Emoji (`pango-view`) a 128 px en RGBA."""
    if not seq or not os.path.isfile(PANGO_VIEW_BIN):
        return None
    # Fuerza presentación emoji (\uFE0F) en caracteres BMP ambiguos como ❤ o ☀ para color completo.
    render_seq = seq
    if len(seq) == 1 and ord(seq) < 0x10000:
        render_seq = seq + "\uFE0F"
    try:
        with tempfile.TemporaryDirectory(prefix="null_emoji_") as td:
            out_path = os.path.join(td, "g.png")
            proc = subprocess.run(
                [
                    PANGO_VIEW_BIN,
                    "--no-display",
                    "--background=transparent",
                    "--margin=0",
                    "--dpi=72",
                    f"--font={NOTO_COLOR_FONT_FAMILY} 96",
                    f"--output={out_path}",
                    "-t",
                    render_seq,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                check=False,
            )
            if proc.returncode != 0 or not os.path.isfile(out_path):
                return None
            with Image.open(out_path) as raw:
                rgba = raw.convert("RGBA")
                bbox = rgba.getbbox()
                if not bbox:
                    return None
                return rgba.crop(bbox).copy()
    except Exception:
        log.debug("noto_emoji_render_failed seq=%r", seq, exc_info=True)
        return None


@lru_cache(maxsize=1024)
def get_emoji_sprite(seq: str, target_px: int) -> Image.Image | None:
    """Devuelve un sprite RGBA de Google Noto Color Emoji escalado limpiamente a `target_px`."""
    master = render_noto_emoji_master(seq)
    if master is None:
        return None
    px = max(10, int(target_px))
    w, h = master.size
    if w <= 0 or h <= 0:
        return None
    scale = px / float(max(w, h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = master.resize((nw, nh), Image.Resampling.LANCZOS)
    resized.load()
    return resized


def measure_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    *,
    stroke_width: int = 0,
) -> tuple[int, int]:
    """Mide `(width, height)` de `text` contemplando los sprites de Google Noto Color Emoji."""
    if not text:
        return 0, _font_px_size(font)
    if not contains_emoji(text):
        box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
        return max(0, int(box[2] - box[0])), max(1, int(box[3] - box[1]))

    px = _font_px_size(font)
    emoji_px = max(10, int(round(px * 1.06)))
    pad = max(1, int(round(px * 0.08)))
    cur_w = 0.0
    max_h = px

    for is_emoji, seg in split_emoji_runs(text):
        if is_emoji:
            sp = get_emoji_sprite(seg, emoji_px)
            if sp is not None:
                cur_w += sp.width + pad * 2
                max_h = max(max_h, sp.height)
                continue
        adv = draw.textlength(seg, font=font)
        box = draw.textbbox((0, 0), seg, font=font, stroke_width=stroke_width)
        cur_w += adv
        max_h = max(max_h, int(box[3] - box[1]))

    return max(0, int(round(cur_w))) + stroke_width * 2, max_h


def _composite_sprite(img: Image.Image, sp: Image.Image, x: int, y: int) -> None:
    """Pega un sprite RGBA sobre `img` (RGB o RGBA) tolerando bordes o coordenadas negativas."""
    iw, ih = img.size
    sw, sh = sp.size
    if x >= iw or y >= ih or x + sw <= 0 or y + sh <= 0:
        return
    src_x0 = max(0, -x)
    src_y0 = max(0, -y)
    src_x1 = min(sw, iw - x)
    src_y1 = min(sh, ih - y)
    if src_x1 <= src_x0 or src_y1 <= src_y0:
        return
    crop = sp if (src_x0 == 0 and src_y0 == 0 and src_x1 == sw and src_y1 == sh) else sp.crop((src_x0, src_y0, src_x1, src_y1))
    dst = (max(0, x), max(0, y))
    if img.mode == "RGBA":
        img.alpha_composite(crop, dst)
    else:
        img.paste(crop, dst, crop)


def draw_text(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill,
    *,
    stroke_width: int = 0,
    stroke_fill=None,
) -> int:
    """Dibuja `text` con soporte nativo para Google Noto Color Emoji en color real.

    Devuelve el ancho total avanzado en píxeles.
    """
    if not text:
        return 0
    x0, y0 = float(xy[0]), float(xy[1])
    if not contains_emoji(text):
        draw.text(
            (x0, y0),
            text,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
        )
        box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
        return max(0, int(box[2] - box[0]))

    px = _font_px_size(font)
    emoji_px = max(10, int(round(px * 1.06)))
    pad = max(1, int(round(px * 0.08)))

    # Métricas de línea del texto de referencia para alinear verticalmente los emojis al centro visual.
    ref_box = draw.textbbox((0, 0), "Ag", font=font, stroke_width=stroke_width)
    ref_top = ref_box[1]
    ref_bot = ref_box[3]
    ref_mid = (ref_top + ref_bot) / 2.0

    cur_x = x0
    for is_emoji, seg in split_emoji_runs(text):
        if is_emoji:
            sp = get_emoji_sprite(seg, emoji_px)
            if sp is not None:
                paste_x = int(round(cur_x + pad))
                paste_y = int(round(y0 + ref_mid - sp.height / 2.0))
                _composite_sprite(img, sp, paste_x, paste_y)
                cur_x += sp.width + pad * 2
                continue
        draw.text(
            (cur_x, y0),
            seg,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
        )
        adv = draw.textlength(seg, font=font)
        cur_x += adv

    return max(0, int(round(cur_x - x0)))
