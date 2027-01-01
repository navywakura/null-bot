import re
from dataclasses import dataclass

import discord

ACCENT = 0xFFFFF1
BAKING_GIF_URL = "https://www.echocore.dev/null/assets/horneando.gif"


def baking_embed(title: str = "Horneando...") -> discord.Embed:
    """Embed minimalista de espera: únicamente título + GIF de horneado, sin descripción ni pie."""
    clean_title = str(title or "Horneando...").strip()[:256] or "Horneando..."
    embed = discord.Embed(title=clean_title, color=ACCENT)
    embed.set_image(url=BAKING_GIF_URL)
    return embed


def is_baking_url(url: str | None) -> bool:
    """True si la URL apunta al GIF de espera (`horneando.gif`), incluso a través del proxy CDN de Discord."""
    low = str(url or "").strip().lower()
    if not low:
        return False
    return "horneando.gif" in low or BAKING_GIF_URL.lower() in low


def is_baking_message(msg, *, placeholder_id: int | None = None) -> bool:
    """True si el mensaje es el placeholder temporal de espera (`Horneando...`) de Null."""
    if msg is None:
        return False
    mid = getattr(msg, "id", None)
    if placeholder_id is not None and mid is not None and int(mid) == int(placeholder_id):
        return True
    for emb in getattr(msg, "embeds", None) or ():
        for attr in ("image", "thumbnail"):
            media = getattr(emb, attr, None)
            if media is None:
                continue
            if is_baking_url(getattr(media, "url", None)) or is_baking_url(getattr(media, "proxy_url", None)):
                return True
    return False

_FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_INLINE_FENCE_OPEN_RE = re.compile(r"^(.+?[^\s`~])[ \t]*(`{3,})([a-zA-Z0-9_+#.-]*)[ \t]*$")
_INLINE_FENCE_CLOSE_RE = re.compile(r"^(.+?)[ \t]*(`{3,}|~{3,})[ \t]*$")
_HR_RE = re.compile(r"^\s*(?:[-*_—–]\s*){3,}$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")


def parse_fence_open(line: str) -> tuple[str, str] | None:
    """Devuelve `(marker, lang)` si `line` abre un bloque de código cercado, o `None`."""
    m = _FENCE_OPEN_RE.match(line.rstrip("\r"))
    if not m:
        return None
    marker, info = m.group(2), m.group(3)
    if marker[0] == "`" and "`" in info:
        return None
    return marker, info.strip()


def is_fence_close(line: str, marker: str) -> bool:
    """True si `line` cierra el bloque de código abierto con `marker`."""
    stripped = line.rstrip("\r").strip(" \t")
    return len(stripped) >= len(marker) and set(stripped) == {marker[0]}


def open_fence_marker(text: str) -> str | None:
    """Devuelve el marcador (` ``` ` o `~~~`) si `text` termina con un bloque de código abierto."""
    open_marker: str | None = None
    for line in str(text or "").split("\n"):
        if open_marker is None:
            parsed = parse_fence_open(line)
            if parsed is not None:
                open_marker = parsed[0]
        elif is_fence_close(line, open_marker):
            open_marker = None
    return open_marker


def close_unbalanced_fences(text: str) -> str:
    """Cierra limpiamente cualquier bloque de código dejado abierto al final de `text`."""
    marker = open_fence_marker(text)
    if marker is None:
        return text
    return f"{text.rstrip()}\n{marker}"


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in s.split("|")]


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return bool(s) and "|" in s and not _TABLE_SEP_RE.match(s)


def _strip_outer_bold(cell: str) -> str:
    s = cell.strip()
    if len(s) >= 4 and s.startswith("**") and s.endswith("**") and "**" not in s[2:-2]:
        return s[2:-2].strip()
    return s


def _table_to_bullets(header_line: str, body_lines: list[str]) -> list[str]:
    headers = [_strip_outer_bold(h) for h in _split_table_row(header_line)]
    out: list[str] = []
    for row_line in body_lines:
        cells = _split_table_row(row_line)
        if not any(cells):
            continue
        if len(cells) == 1:
            out.append(f"• {cells[0]}")
            continue
        first = _strip_outer_bold(cells[0])
        if len(cells) == 2:
            val = cells[1].strip()
            if first and val:
                out.append(f"• **{first}:** {val}")
            else:
                out.append(f"• {first or val}")
            continue
        extras = []
        for idx in range(1, len(cells)):
            val = cells[idx].strip()
            if not val:
                continue
            hdr = headers[idx] if idx < len(headers) else ""
            extras.append(f"{hdr}: {val}" if hdr else val)
        if first and extras:
            out.append(f"• **{first}** — " + " · ".join(extras))
        elif first:
            out.append(f"• **{first}**")
        elif extras:
            out.append("• " + " · ".join(extras))
    return out


def format_for_discord(text: str, *, close_open_fences: bool = True) -> str:
    """Adapta Markdown a lo que Discord soporta realmente:

    - Convierte tablas Markdown (`| col | col |`) en listas claras con viñetas (fuera de código).
    - Elimina líneas separadoras horizontales (`---`, `***`, `___`) fuera de código.
    - Normaliza fences pegados a texto/código (`texto: ```py` o `x=1``` `) para que no rompan bloques.
    - Opcionalmente cierra bloques de código abiertos al final para proteger el pie de respuesta.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw:
        return ""

    # 1. Normaliza fences mal pegados a texto o al final de una línea de código
    norm_lines: list[str] = []
    open_m: str | None = None
    for line in raw.split("\n"):
        if open_m is None:
            parsed = parse_fence_open(line)
            if parsed is not None:
                open_m = parsed[0]
                norm_lines.append(line)
                continue
            m_in = _INLINE_FENCE_OPEN_RE.match(line)
            if m_in and "`" not in m_in.group(1):
                norm_lines.append(m_in.group(1).rstrip())
                fence_hdr = f"{m_in.group(2)}{m_in.group(3)}"
                norm_lines.append(fence_hdr)
                open_m = m_in.group(2)
                continue
            norm_lines.append(line)
        else:
            if is_fence_close(line, open_m):
                open_m = None
                norm_lines.append(line)
                continue
            m_cl = _INLINE_FENCE_CLOSE_RE.match(line)
            if m_cl and m_cl.group(2)[0] == open_m[0] and len(m_cl.group(2)) >= len(open_m):
                norm_lines.append(m_cl.group(1).rstrip())
                norm_lines.append(m_cl.group(2))
                open_m = None
                continue
            norm_lines.append(line)

    # 2. Fuera de bloques de código: convierte tablas Markdown y elimina líneas `---` / `***` / `___`
    out: list[str] = []
    open_m = None
    i = 0
    n = len(norm_lines)
    while i < n:
        line = norm_lines[i]
        if open_m is not None:
            out.append(line)
            if is_fence_close(line, open_m):
                open_m = None
            i += 1
            continue

        parsed = parse_fence_open(line)
        if parsed is not None:
            open_m = parsed[0]
            out.append(line)
            i += 1
            continue

        # Detección de tabla Markdown: cabecera con `|` + separador `|---|---|`
        if _is_table_row(line) and i + 1 < n and _TABLE_SEP_RE.match(norm_lines[i + 1]):
            j = i + 2
            body: list[str] = []
            while j < n and _is_table_row(norm_lines[j]):
                body.append(norm_lines[j])
                j += 1
            if body:
                bullets = _table_to_bullets(line, body)
                if out and out[-1].strip():
                    out.append("")
                out.extend(bullets)
                if j < n and norm_lines[j].strip():
                    out.append("")
            i = j
            continue

        # Separador suelto de tabla mal formada o línea horizontal (`---`, `***`, `___`)
        if _TABLE_SEP_RE.match(line) or _HR_RE.match(line):
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue

        out.append(line)
        i += 1

    # Colapsa 3+ saltos seguidos fuera de código en un máximo de 2 (`\n\n`)
    collapsed: list[str] = []
    open_m = None
    blank_run = 0
    for line in out:
        if open_m is not None:
            collapsed.append(line)
            if is_fence_close(line, open_m):
                open_m = None
            blank_run = 0
            continue
        parsed = parse_fence_open(line)
        if parsed is not None:
            open_m = parsed[0]
            collapsed.append(line)
            blank_run = 0
            continue
        if not line.strip():
            blank_run += 1
            if blank_run <= 1:
                collapsed.append("")
        else:
            blank_run = 0
            collapsed.append(line)

    result = "\n".join(collapsed).strip()
    if close_open_fences and result:
        result = close_unbalanced_fences(result)
    return result


@dataclass
class Presentation:
    embed: discord.Embed
    attachment: bytes | None = None


def card(title, description, *, color=ACCENT, footer=None, icon=None):
    embed = discord.Embed(title=title[:256], description=description[:4096], color=color)
    if footer:
        embed.set_footer(text=footer[:1200], icon_url=icon)
    elif icon:
        embed.set_thumbnail(url=icon)
    return embed


def render(text, footer, *, title="Respuesta", icon=None):
    attachment = None
    if len(text) > 3800:
        attachment = text.encode()
        text = text[:3700] + "\n\nTexto completo adjunto en **respuesta.md**."
    return Presentation(card(title, text, footer=footer, icon=icon), attachment)
