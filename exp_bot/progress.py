"""Public operational status, never model reasoning, prompt content or fabricated thoughts."""

import asyncio
import re
import time
from contextlib import suppress

import discord

from . import i18n
from .present import baking_embed, format_for_discord, open_fence_marker

_ZWSP = "\u200b"

_CANCEL_LABELS = {
    "es": "Cancelar respuesta",
    "en": "Cancel response",
    "fr": "Annuler la réponse",
    "zh": "取消回复",
    "ja": "応答をキャンセル",
    "pt": "Cancelar resposta",
    "de": "Antwort abbrechen",
}

_CANCEL_DENIED = {
    "es": "Solo quien inició esta consulta puede cancelarla.",
    "en": "Only the user who started this request can cancel it.",
    "fr": "Seule la personne qui a lancé cette demande peut l'annuler.",
    "zh": "只有发起此请求的用户可以取消。",
    "ja": "このリクエストを開始したユーザーのみがキャンセルできます。",
    "pt": "Apenas quem iniciou esta consulta pode cancelá-la.",
    "de": "Nur die Person, die diese Anfrage gestartet hat, kann sie abbrechen.",
}

_CANCELLED_TEXT = {
    "es": "Respuesta cancelada.",
    "en": "Response cancelled.",
    "fr": "Réponse annulée.",
    "zh": "已取消回复。",
    "ja": "応答をキャンセルしました。",
    "pt": "Resposta cancelada.",
    "de": "Antwort abgebrochen.",
}


def cancel_label(lang: str) -> str:
    code = i18n.normalize_lang(lang)
    return _CANCEL_LABELS.get(code, _CANCEL_LABELS["es"])


def cancelled_notice(lang: str) -> str:
    code = i18n.normalize_lang(lang)
    return _CANCELLED_TEXT.get(code, _CANCELLED_TEXT["es"])


class CancelResponseView(discord.ui.View):
    """Botón rojo de aborto mientras la IA está generando (antes de entregar la respuesta final)."""

    def __init__(
        self,
        owner_id: int,
        *,
        lang: str = "es",
        admin_ids=(),
        ephemeral: bool = False,
        interaction=None,
        message=None,
        timeout: float = 300.0,
    ):
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id or 0)
        self.lang = i18n.normalize_lang(lang)
        self.admin_ids = {int(a) for a in (admin_ids or ())}
        self.ephemeral = bool(ephemeral)
        self.interaction = interaction
        self.message = message
        self.work_task: asyncio.Task | None = None
        self.progress: ProgressDisplay | None = None
        self.cancelled = False
        self._cleaned = False

        btn = discord.ui.Button(
            label=cancel_label(self.lang),
            style=discord.ButtonStyle.danger,
        )
        btn.callback = self._on_cancel
        self.add_item(btn)

    def bind(self, work_task: asyncio.Task, progress: "ProgressDisplay | None" = None) -> None:
        self.work_task = work_task
        self.progress = progress

    def _allowed(self, user) -> bool:
        uid = int(getattr(user, "id", 0) or 0)
        if uid and (uid == self.owner_id or uid in self.admin_ids):
            return True
        perms = getattr(user, "guild_permissions", None)
        if perms and (getattr(perms, "manage_messages", False) or getattr(perms, "administrator", False)):
            return True
        return False

    async def cleanup_message(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        if self.ephemeral:
            if self.interaction is not None:
                try:
                    await self.interaction.edit_original_response(
                        content=cancelled_notice(self.lang),
                        embed=None,
                        view=None,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except Exception:
                    pass
            return
        if self.message is not None:
            try:
                await self.message.delete()
                return
            except Exception:
                try:
                    await self.message.edit(
                        content=cancelled_notice(self.lang),
                        embed=None,
                        view=None,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    return
                except Exception:
                    pass
        if self.interaction is not None:
            deleter = getattr(self.interaction, "delete_original_response", None)
            if callable(deleter):
                try:
                    await deleter()
                    return
                except Exception:
                    pass
            try:
                await self.interaction.edit_original_response(
                    content=cancelled_notice(self.lang),
                    embed=None,
                    view=None,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                pass

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        if not self._allowed(getattr(interaction, "user", None)):
            await interaction.response.send_message(
                _CANCEL_DENIED.get(self.lang, _CANCEL_DENIED["es"]),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        self.cancelled = True
        if self.progress is not None:
            self.progress.stop()
        if self.work_task is not None and not self.work_task.done():
            self.work_task.cancel()
        self.stop()
        try:
            if not interaction.response.is_done():
                await interaction.response.defer()
        except Exception:
            pass
        await self.cleanup_message()


async def run_cancelable_work(
    interaction,
    coro_fn,
    *,
    owner_id: int,
    lang: str = "es",
    admin_ids=(),
    ephemeral: bool = False,
    show_baking: bool = True,
    baking_title: str = "Horneando...",
    status_text: str | None = None,
):
    """Ejecuta `coro_fn()` en un Task cancelable con botón rojo `CancelResponseView`.

    - `show_baking=True` (vídeos, imágenes y GIFs): muestra `baking_embed()`.
    - `show_baking=False` con `status_text`: muestra el verbo de estado en texto plano (sin GIF).

    Devuelve `(cancelled: bool, result: Any)`.
    Si el usuario pulsa el botón rojo de cancelar, se cancela el `Task` en vuelo, se limpia
    el mensaje y devuelve `(True, None)` para que el comando no grabe cuota ni sobrescriba el mensaje.
    """
    cancel_view = CancelResponseView(
        owner_id,
        lang=lang,
        admin_ids=admin_ids,
        ephemeral=ephemeral,
        interaction=interaction,
        message=getattr(interaction, "_placeholder_msg", None),
    )
    edit_fn = getattr(interaction, "edit_original_response", None)
    if callable(edit_fn):
        if show_baking:
            try:
                await edit_fn(
                    content=None,
                    embed=baking_embed(baking_title),
                    view=cancel_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                pass
        elif status_text:
            try:
                await edit_fn(
                    content=str(status_text),
                    embed=None,
                    view=cancel_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                pass

    work_task = asyncio.create_task(coro_fn())
    cancel_view.bind(work_task)
    try:
        res = await work_task
        if cancel_view.cancelled:
            await cancel_view.cleanup_message()
            return True, None
        return False, res
    except asyncio.CancelledError:
        if cancel_view.cancelled:
            await cancel_view.cleanup_message()
            return True, None
        raise
    finally:
        cancel_view.stop()


def _sanitize_stream(text: str) -> str:
    text = re.sub(r"@(everyone|here)\b", lambda m: "@" + _ZWSP + m.group(1), str(text or ""))
    return re.sub(r"<@&(\d+)>", lambda m: f"<@{_ZWSP}&{m.group(1)}>", text)


class ProgressDisplay:
    def __init__(self, editor, icons, *, interval=4, lang="es", stream_interval=1.0, view=None):
        self.editor, self.icons, self.interval = editor, icons, interval
        self.stream_interval = max(0.5, float(stream_interval))
        self.lang = i18n.normalize_lang(lang)
        self.view = view
        self.started = time.monotonic()
        self.last = 0.0
        self.events = [i18n.t(self.lang, "progress_received")]
        self.task = None
        self.finished = False
        self.streaming = False
        self._last_stream = 0.0
        self._stream_text = ""

    def stop(self):
        """Detiene inmediatamente futuras ediciones de estado o streaming (p. ej. al cancelar)."""
        self.finished = True
        if self.task and not self.task.done():
            self.task.cancel()

    async def _edit(self, *, content: str):
        kw = {
            "content": content,
            "embed": None,
            "allowed_mentions": discord.AllowedMentions.none(),
        }
        if self.view is not None:
            kw["view"] = self.view
        try:
            await self.editor(**kw)
        except TypeError:
            if "view" in kw:
                kw.pop("view", None)
                await self.editor(**kw)
            else:
                raise

    def stream_reset(self):
        """Reanuda el modo de progreso normal (p. ej. si empieza una ronda de herramientas)."""
        self.streaming = False
        self._stream_text = ""

    async def stream(self, text: str):
        """Actualiza el mensaje en tiempo real (~1 edit/s) con el GIF typing al final sin romper bloques de código."""
        if self.finished:
            return
        clean = format_for_discord(_sanitize_stream(text), close_open_fences=False).strip()
        if not clean or clean == self._stream_text:
            return
        now = time.monotonic()
        first = not self.streaming
        if not first and (now - self._last_stream) < self.stream_interval:
            return
        self.streaming = True
        self._last_stream = now
        self._stream_text = clean
        typing = self.icons.get("typing")
        suffix = f" {typing}" if typing else " ▌"
        # Reserva espacio por si hay un bloque de código abierto que cerrar antes del emoji typing
        close_reserve = 5  # "\n```" + margen
        max_body = 1995 - len(suffix) - close_reserve
        truncated = len(clean) > max_body
        body = clean[:max_body].rstrip() if truncated else clean
        marker = open_fence_marker(body)
        if marker:
            if truncated:
                shown = f"{body}\n…\n{marker}\n{suffix.strip()}"
            else:
                shown = f"{body}\n{marker}\n{suffix.strip()}"
        else:
            shown = (f"{body}…" if truncated else body) + suffix
        if len(shown) > 2000:
            shown = shown[:2000]
        try:
            await self._edit(content=shown)
        except discord.HTTPException:
            pass

    async def record(self, event):
        if self.finished:
            return
        raw_ev = str(event)
        is_received = raw_ev.lower().startswith("respuesta recibida")
        ev = i18n.translate_progress(self.lang, raw_ev)[:160]
        self.events.append(ev)
        self.events = self.events[-8:]
        if self.streaming:
            # No pisar el texto en directo con el aviso de «Respuesta recibida».
            if is_received:
                return
            self.streaming = False
        # Muestra los pasos («Usando API de …») sin esperar al siguiente ciclo de 4 s.
        now = time.monotonic()
        if now - self.last < 1.0:
            return
        self.last = now
        try:
            await self.update()
        except discord.HTTPException:
            pass

    async def update(self):
        if self.streaming or self.finished:
            return
        loading = self.icons.get("loading")
        prefix = f"{loading} " if loading else ""
        seconds = int(time.monotonic() - self.started)
        elapsed = f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds} s"
        text = (
            prefix
            + i18n.t(self.lang, "progress_preparing", elapsed=elapsed)
            + "\n"
            + "\n".join(f"• {e}" for e in self.events)
        )[:2000]
        await self._edit(content=text)

    async def loop(self):
        while True:
            await asyncio.sleep(self.interval)
            if self.streaming or self.finished:
                continue
            try:
                await self.update()
            except discord.HTTPException:
                return  # A failed status edit must not interrupt the actual request.

    async def __aenter__(self):
        try:
            await self.update()
            self.last = time.monotonic()
        except discord.HTTPException:
            pass
        self.task = asyncio.create_task(self.loop())
        return self

    async def __aexit__(self, *args):
        self.finished = True
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
