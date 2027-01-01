"""Voice-to-Voice en tiempo real (Null v2.4) vía OpenRouter Realtime API + Discord Voice (DAVE E2EE)."""

from __future__ import annotations

import asyncio
import audioop
import base64
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

from . import byok, i18n
from . import perms as perm_utils
from .db import Denied
from .present import ACCENT, card

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
OPENROUTER_REALTIME_URL = "wss://openrouter.ai/api/alpha/realtime"

# Audio constants (Discord = 48 kHz stereo 16-bit PCM; OpenRouter Realtime = 24 kHz mono 16-bit PCM)
DISCORD_SAMPLE_RATE = 48000
DISCORD_FRAME_BYTES = 3840  # 20 ms @ 48 kHz, 2 channels, 2 bytes/sample
REALTIME_SAMPLE_RATE = 24000
INPUT_CHUNK_BYTES = 4800  # 100 ms @ 24 kHz mono 16-bit PCM
TRAILING_SILENCE_CHUNKS = 20  # 2.0 s de silencio tras DTX de Discord (> max silence_duration_ms)
SPEECH_RMS_THRESHOLD = 300
BARGE_IN_RMS_THRESHOLD = 1100
BARGE_IN_CONSECUTIVE_FRAMES = 8

_ES_MONTHS = (
    "",
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def _today_dt() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Madrid"))
    except Exception:
        return datetime.now(timezone.utc)


def _today_str() -> str:
    return _today_dt().strftime("%Y-%m-%d")


def _today_month_year() -> str:
    dt = _today_dt()
    return f"{_ES_MONTHS[dt.month]} {dt.year}"


def build_web_search_tool_spec() -> dict[str, Any]:
    my = _today_month_year()
    return {
        "type": "function",
        "name": "web_search",
        "description": (
            "Busca información actualizada en internet en tiempo real (presidentes o cargos políticos actuales, "
            "noticias de hoy, resultados deportivos, precios, clima y eventos recientes). "
            f"Para cargos actuales o noticias recientes, incluye '{my}' en la consulta."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": f"Consulta clara y concisa para buscar en la web (usa '{my}' si preguntas por hechos o cargos actuales).",
                }
            },
            "required": ["query"],
        },
    }


WEB_SEARCH_TOOL_SPEC: dict[str, Any] = build_web_search_tool_spec()


@dataclass(frozen=True)
class VoiceEngine:
    key: str
    model_id: str
    label: str
    bucket: str  # "eco" | "standard" | "grok"
    min_tier_label: str
    default_voice: str | None = None
    voices: tuple[str, ...] = ()
    sample_rate: int = REALTIME_SAMPLE_RATE
    supports_text_greet: bool = True
    supports_live_voice_switch: bool = False
    supports_tools: bool = True
    silence_duration_ms: int = 1250
    cost_label: str = ""


VOICE_ENGINES: dict[str, VoiceEngine] = {
    "eco": VoiceEngine(
        key="eco",
        model_id="qwen/qwen3.8-omni-flash-realtime",
        label="Qwen3.8 Omni Flash (Eco)",
        bucket="eco",
        min_tier_label="[FREEMIUM]",
        default_voice=None,
        voices=(),
        supports_text_greet=True,
        supports_live_voice_switch=False,
        supports_tools=True,
        silence_duration_ms=1500,
        cost_label="Eco · prueba gratis",
    ),
    "muse": VoiceEngine(
        key="muse",
        model_id="meta/muse-realtime-voice-1.0",
        label="Meta Muse Realtime Voice",
        bucket="standard",
        min_tier_label="[BASIC]",
        default_voice=None,
        voices=(),
        supports_text_greet=False,
        supports_live_voice_switch=False,
        supports_tools=False,
        silence_duration_ms=1250,
        cost_label="Estándar · natural",
    ),
    "gemini": VoiceEngine(
        key="gemini",
        model_id="google/gemini-4-live",
        label="Gemini 4 Live",
        bucket="standard",
        min_tier_label="[BASIC]",
        default_voice="Aoede",
        voices=("Aoede", "Puck", "Charon", "Kore", "Fenrir"),
        supports_text_greet=True,
        supports_live_voice_switch=False,
        supports_tools=True,
        silence_duration_ms=1250,
        cost_label="Estándar · rápido",
    ),
    "grok": VoiceEngine(
        key="grok",
        model_id="x-ai/grok-voice",
        label="Grok Voice",
        bucket="grok",
        min_tier_label="[ULTRA]",
        default_voice="eve",
        voices=("eve", "ara", "rex", "sal", "leo"),
        supports_text_greet=True,
        supports_live_voice_switch=True,
        supports_tools=True,
        silence_duration_ms=1250,
        cost_label="Ultra · expresivo",
    ),
}

VOICE_LANG_CHOICES = [
    app_commands.Choice(name="Español (predeterminado)", value="es"),
    app_commands.Choice(name="English", value="en"),
    app_commands.Choice(name="Français", value="fr"),
    app_commands.Choice(name="Português", value="pt"),
    app_commands.Choice(name="Deutsch", value="de"),
    app_commands.Choice(name="日本語", value="ja"),
    app_commands.Choice(name="中文", value="zh"),
]

VOICE_ENGINE_CHOICES = [
    app_commands.Choice(name="Automático (según tu rango)", value="auto"),
    app_commands.Choice(name="Grok Voice [ULTRA]", value="grok"),
    app_commands.Choice(name="Meta Muse Voice [BASIC+]", value="muse"),
    app_commands.Choice(name="Gemini 4 Live [BASIC+]", value="gemini"),
    app_commands.Choice(name="Qwen3.8 Omni Flash [FREEMIUM]", value="eco"),
]

VOICE_PERMS_REQUIRED = ("connect", "speak")


def default_engine_for_tier(tier: str, *, has_byok: bool = False) -> VoiceEngine:
    t = str(tier or "freemium").strip().lower()
    if has_byok or t == "ultra":
        return VOICE_ENGINES["grok"]
    if t in ("premium", "basic"):
        return VOICE_ENGINES["gemini"]
    return VOICE_ENGINES["eco"]


def resolve_voice_engine(choice: str | None, *, tier: str, has_byok: bool = False) -> VoiceEngine:
    key = str(choice or "auto").strip().lower()
    if key in VOICE_ENGINES:
        return VOICE_ENGINES[key]
    return default_engine_for_tier(tier, has_byok=has_byok)


def ensure_opus_loaded() -> bool:
    """Garantiza que `libopus` esté cargado en memoria antes de abrir llamadas de voz."""
    if discord.opus.is_loaded():
        return True
    for lib_name in ("libopus.so.0", "libopus.so", "/usr/lib64/libopus.so.0", "/usr/lib/libopus.so.0"):
        try:
            discord.opus.load_opus(lib_name)
            if discord.opus.is_loaded():
                return True
        except Exception:
            continue
    return discord.opus.is_loaded()


def build_voice_instructions(
    *,
    lang: str = "es",
    tone: str = "serio",
    custom_tone: str = "",
    uncensored_allowed: bool = False,
    memories: list[str] | None = None,
    caller_name: str = "",
    supports_tools: bool = True,
    today: str | None = None,
) -> str:
    """Construye el prompt de sistema conciso para conversación por voz en vivo."""
    code = i18n.normalize_lang(lang)
    lang_name = i18n.LANG_LABELS.get(code, "Español")
    today_s = today or _today_str()
    year_s = today_s[:4]
    parts = [
        f"Eres Null, un asistente de voz en tiempo real dentro de Discord. Hoy es {today_s}. Habla siempre en {lang_name}.",
        "Responde de forma natural, directa y breve (1 a 3 frases cortas por turno) como en una llamada real.",
        "No uses Markdown, asteriscos, listas numeradas ni emojis: todo lo que digas se pronuncia en voz alta.",
    ]
    if supports_tools:
        parts.append(
            f"Tienes la herramienta `web_search` conectada a internet en vivo. "
            f"Si te preguntan por presidentes, políticos o cargos actuales, noticias recientes, precios, clima, "
            f"resultados deportivos o cualquier dato que haya podido cambiar hasta {year_s}, "
            f"LLAMA SIEMPRE a `web_search` antes de responder. Nunca inventes ni contestes con datos viejos de memoria."
        )
    else:
        parts.append(
            f"Este motor de voz no tiene búsqueda web en directo. Si te preguntan por cargos políticos actuales, "
            f"noticias o datos recientes de {year_s} de los que no tengas certeza absoluta, dilo con sinceridad "
            f"sin inventar y sugiere usar Grok Voice, Gemini 4 Live o Qwen Eco."
        )
    if caller_name:
        parts.append(f"Estás hablando con {caller_name}.")
    if tone == "personalizado" and custom_tone.strip():
        parts.append(f"Estilo solicitado por el usuario: {custom_tone.strip()[:220]}")
    elif tone == "jodedor" and uncensored_allowed:
        parts.append("Usa un tono sarcástico, bromista, directo y sin sermonear, manteniendo humor colegueo.")
    elif tone == "amable":
        parts.append("Usa un tono cercano, cálido, natural y amable.")
    else:
        parts.append("Usa un tono natural, ágil y sin formalismos innecesarios.")
    if not uncensored_allowed:
        parts.append("Mantén un lenguaje apto para un servidor general de Discord.")
    if memories:
        mem_lines = "; ".join(str(m).strip()[:120] for m in memories[:10] if str(m).strip())
        if mem_lines:
            parts.append(f"Recuerdos útiles sobre el usuario (úsalos solo si viene al caso): {mem_lines}")
    return "\n".join(parts)


def build_session_update_payload(
    engine: VoiceEngine,
    *,
    instructions: str,
    voice: str | None = None,
) -> dict[str, Any]:
    """Genera el evento `session.update` compatible con OpenRouter Realtime (`openai_realtime`)."""
    out_audio: dict[str, Any] = {
        "format": {"type": "audio/pcm", "rate": engine.sample_rate},
    }
    chosen_voice = voice if voice is not None else engine.default_voice
    if chosen_voice:
        out_audio["voice"] = chosen_voice
    session_cfg: dict[str, Any] = {
        "type": "realtime",
        "instructions": instructions,
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": {"type": "audio/pcm", "rate": engine.sample_rate},
                "turn_detection": {
                    "type": "server_vad",
                    "silence_duration_ms": int(engine.silence_duration_ms),
                    "prefix_padding_ms": 350,
                },
            },
            "output": out_audio,
        },
    }
    if engine.supports_tools:
        session_cfg["tools"] = [build_web_search_tool_spec()]
    return {
        "type": "session.update",
        "session": session_cfg,
    }


def _pcm48_stereo_to_24_mono(
    pcm48_stereo: bytes,
    rate_state: Any = None,
) -> tuple[bytes, Any]:
    if not pcm48_stereo:
        return b"", rate_state
    # Asegura alineación a frames de 4 bytes (2 canales * 16 bits)
    rem = len(pcm48_stereo) % 4
    if rem:
        pcm48_stereo = pcm48_stereo[:-rem]
    if not pcm48_stereo:
        return b"", rate_state
    mono48 = audioop.tomono(pcm48_stereo, 2, 0.5, 0.5)
    mono24, new_state = audioop.ratecv(mono48, 2, 1, DISCORD_SAMPLE_RATE, REALTIME_SAMPLE_RATE, rate_state)
    return mono24, new_state


def _pcm24_mono_to_48_stereo(
    pcm24_mono: bytes,
    rate_state: Any = None,
) -> tuple[bytes, Any]:
    if not pcm24_mono:
        return b"", rate_state
    rem = len(pcm24_mono) % 2
    if rem:
        pcm24_mono = pcm24_mono[:-rem]
    if not pcm24_mono:
        return b"", rate_state
    mono48, new_state = audioop.ratecv(pcm24_mono, 2, 1, REALTIME_SAMPLE_RATE, DISCORD_SAMPLE_RATE, rate_state)
    stereo48 = audioop.tostereo(mono48, 2, 1.0, 1.0)
    return stereo48, new_state


class PCMStreamAudioSource(discord.AudioSource):
    """Fuente de audio PCM en streaming continuo para Discord (`48 kHz` estéreo, frames de `20 ms`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buf = bytearray()
        self._rate_state: Any = None
        self._closed = False
        self._last_audio_ts = 0.0

    def is_opus(self) -> bool:
        return False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return len(self._buf) >= DISCORD_FRAME_BYTES or (
                self._last_audio_ts > 0 and (time.monotonic() - self._last_audio_ts) < 0.25
            )

    def feed_pcm24(self, pcm24_mono: bytes) -> None:
        if self._closed or not pcm24_mono:
            return
        with self._lock:
            stereo48, self._rate_state = _pcm24_mono_to_48_stereo(pcm24_mono, self._rate_state)
            if stereo48:
                # Tope de seguridad (~12 segundos de buffer) para evitar acumulación infinita
                if len(self._buf) > DISCORD_FRAME_BYTES * 600:
                    del self._buf[: len(self._buf) - DISCORD_FRAME_BYTES * 300]
                self._buf.extend(stereo48)
                self._last_audio_ts = time.monotonic()

    def clear(self) -> None:
        """Limpia al instante el buffer saliente (barge-in cuando el usuario interrumpe)."""
        with self._lock:
            self._buf.clear()
            self._rate_state = None
            self._last_audio_ts = 0.0

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._buf.clear()

    def read(self) -> bytes:
        with self._lock:
            if self._closed:
                return b""
            if len(self._buf) >= DISCORD_FRAME_BYTES:
                frame = bytes(self._buf[:DISCORD_FRAME_BYTES])
                del self._buf[:DISCORD_FRAME_BYTES]
                self._last_audio_ts = time.monotonic()
                return frame
            if self._buf:
                frame = bytes(self._buf) + b"\x00" * (DISCORD_FRAME_BYTES - len(self._buf))
                self._buf.clear()
                self._last_audio_ts = time.monotonic()
                return frame
        # Silencio de 20 ms para mantener vivo el stream continuo sin cortes
        return b"\x00" * DISCORD_FRAME_BYTES

    def cleanup(self) -> None:
        self.close()


def _build_dave_voice_recv_classes():
    """Construye `DaveVoiceRecvClient` y `RealtimeVoiceSink` con soporte DAVE E2EE (`davey`)."""
    try:
        import davey
        from discord.ext import voice_recv
        from discord.ext.voice_recv import reader as vr_reader
        from discord.ext.voice_recv import rtp as vr_rtp
        from discord.ext.voice_recv import voice_client as vr_vc
        from discord.voice_state import VoiceConnectionState
    except ImportError as exc:
        raise RuntimeError(
            "Faltan dependencias de recepción de voz (`discord-ext-voice-recv` / `davey`)."
        ) from exc

    async def _safe_voice_hook(ws_self, msg: dict[str, Any]):
        op = msg.get("op")
        if op == ws_self.SESSION_DESCRIPTION:
            vc = getattr(ws_self._connection, "voice_client", None)
            reader = getattr(vc, "_reader", None) if vc is not None else None
            sk = getattr(ws_self, "secret_key", None) or getattr(ws_self._connection, "secret_key", None)
            if reader is not None and sk:
                try:
                    reader.update_secret_key(bytes(sk))
                except Exception:
                    pass
            return
        try:
            await vr_vc.hook(ws_self, msg)
        except Exception:
            log.debug("voice_recv_hook_ignored op=%s", op, exc_info=True)

    class DaveAudioReader(vr_reader.AudioReader):
        """AudioReader con descifrado DAVE (E2EE) y tolerancia a frames corruptos."""

        def callback(self, packet_data: bytes) -> None:
            packet = rtp_packet = rtcp_packet = None
            try:
                if not vr_rtp.is_rtcp(packet_data):
                    packet = rtp_packet = vr_rtp.decode_rtp(packet_data)
                    packet.decrypted_data = self.decryptor.decrypt_rtp(packet)
                else:
                    packet = rtcp_packet = vr_rtp.decode_rtcp(self.decryptor.decrypt_rtcp(packet_data))
            except Exception:
                if self._is_ip_discovery_packet(packet_data):
                    return
                return
            if self.error or not packet:
                return

            if rtcp_packet:
                try:
                    self.packet_router.feed_rtcp(rtcp_packet)
                except Exception:
                    pass
                return

            ssrc = rtp_packet.ssrc
            uid = self.voice_client._ssrc_to_id.get(ssrc)
            if uid is None:
                return

            # Descifrado DAVE (E2EE) cuando la sesión MLS está activa en Discord
            conn = getattr(self.voice_client, "_connection", None)
            dave = getattr(conn, "dave_session", None)
            if (
                dave is not None
                and getattr(dave, "ready", False)
                and rtp_packet.decrypted_data
                and not rtp_packet.is_silence()
            ):
                try:
                    decrypted = dave.decrypt(int(uid), davey.MediaType.audio, bytes(rtp_packet.decrypted_data))
                    if decrypted:
                        rtp_packet.decrypted_data = decrypted
                        self._dave_ok = getattr(self, "_dave_ok", 0) + 1
                    else:
                        return
                except Exception as exc:
                    can_pt = False
                    try:
                        can_pt = bool(dave.can_passthrough(int(uid)))
                    except Exception:
                        can_pt = False
                    if can_pt:
                        self._dave_pt = getattr(self, "_dave_pt", 0) + 1
                    else:
                        if "UnencryptedWhenPassthroughDisabled" in str(exc):
                            log.debug("voice_dave_unencrypted_frame_dropped uid=%s", uid)
                            return
                        self._dave_err = getattr(self, "_dave_err", 0) + 1
                        if self._dave_err in (1, 10, 50):
                            log.warning(
                                "voice_dave_decrypt_error uid=%s err=%s count=%s",
                                uid,
                                exc,
                                self._dave_err,
                            )
                        return

            self.speaking_timer.notify(ssrc)
            try:
                self.packet_router.feed_rtp(rtp_packet)
            except Exception as exc:
                self._rtp_err = getattr(self, "_rtp_err", 0) + 1
                if self._rtp_err in (1, 10, 50):
                    log.warning("voice_recv_rtp_frame_dropped ssrc=%s uid=%s err=%s count=%s", ssrc, uid, exc, self._rtp_err)

    class DaveVoiceRecvClient(voice_recv.VoiceRecvClient):
        def create_connection_state(self) -> VoiceConnectionState:
            return VoiceConnectionState(self, hook=_safe_voice_hook)

        def listen(self, sink: voice_recv.AudioSink, *, after=None) -> None:
            if not self.is_connected():
                raise discord.ClientException("Not connected to voice.")
            if not isinstance(sink, voice_recv.AudioSink):
                raise TypeError(f"sink must be an AudioSink not {sink.__class__.__name__}")
            if self.is_listening():
                raise discord.ClientException("Already receiving audio.")
            self._reader = DaveAudioReader(sink, self, after=after)
            self._reader.start()

    class RealtimeVoiceSink(voice_recv.AudioSink):
        """Sink que filtra por `owner_id` (por defecto solo escucha al llamante) y envía PCM 24k mono."""

        def __init__(self, session: VoiceLiveSession) -> None:
            super().__init__()
            self._session = session
            self._rate_states: dict[int, Any] = {}
            self._acc = bytearray()
            self._barge_frames = 0

        def wants_opus(self) -> bool:
            return False

        def write(self, user: discord.User | discord.Member | None, data: Any) -> None:
            if user is None or getattr(user, "bot", False):
                return
            uid = int(getattr(user, "id", 0) or 0)
            if not self._session.should_accept_speaker(uid):
                return
            pcm = getattr(data, "pcm", None)
            if not pcm:
                return
            mono24, st = _pcm48_stereo_to_24_mono(bytes(pcm), self._rate_states.get(uid))
            self._rate_states[uid] = st
            if not mono24:
                return
            rms = audioop.rms(mono24, 2)
            if rms >= SPEECH_RMS_THRESHOLD:
                self._session.note_user_speech()
                if self._session.source.is_speaking and rms >= BARGE_IN_RMS_THRESHOLD:
                    self._barge_frames += 1
                    if self._barge_frames >= BARGE_IN_CONSECUTIVE_FRAMES:
                        self._barge_frames = 0
                        self._session.trigger_barge_in()
                else:
                    self._barge_frames = 0
            else:
                self._barge_frames = 0

            self._acc.extend(mono24)
            if len(self._acc) >= INPUT_CHUNK_BYTES:
                chunk = bytes(self._acc)
                self._acc.clear()
                self._session.enqueue_input_pcm(chunk)

        def flush_tail(self) -> bytes:
            if not self._acc:
                return b""
            tail = bytes(self._acc)
            self._acc.clear()
            if len(tail) < INPUT_CHUNK_BYTES:
                tail = tail + b"\x00" * (INPUT_CHUNK_BYTES - len(tail))
            return tail

        def cleanup(self) -> None:
            self._acc.clear()
            self._rate_states.clear()

    return DaveVoiceRecvClient, RealtimeVoiceSink


class VoiceControlView(discord.ui.View):
    """Panel minimalista en vivo para controlar una sesión `/voz`."""

    def __init__(self, session: VoiceLiveSession) -> None:
        super().__init__(timeout=None)
        self.session = session
        self._sync_components()

    def _allowed(self, interaction: discord.Interaction) -> bool:
        uid = int(getattr(getattr(interaction, "user", None), "id", 0) or 0)
        if uid == self.session.owner_id:
            return True
        if self.session.service.config.is_admin(uid):
            return True
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(getattr(perms, "administrator", False) or getattr(perms, "move_members", False))

    def _sync_components(self) -> None:
        self.clear_items()
        if self.session.stopped:
            return
        mode_lbl = "Escuchar: Solo yo" if self.session.only_caller else "Escuchar: Todos"
        mode_btn = discord.ui.Button(
            label=mode_lbl,
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        mode_btn.callback = self._toggle_mode
        self.add_item(mode_btn)

        pause_lbl = "Reanudar" if self.session.paused else "Pausar escucha"
        pause_btn = discord.ui.Button(
            label=pause_lbl,
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        pause_btn.callback = self._toggle_pause
        self.add_item(pause_btn)

        hang_btn = discord.ui.Button(
            label="Colgar",
            style=discord.ButtonStyle.danger,
            row=0,
        )
        hang_btn.callback = self._hangup
        self.add_item(hang_btn)

        if self.session.engine.voices and self.session.engine.supports_live_voice_switch:
            sel = discord.ui.Select(
                placeholder=f"Voz actual: {self.session.voice or self.session.engine.default_voice}",
                options=[
                    discord.SelectOption(
                        label=v.capitalize(),
                        value=v,
                        default=(v == (self.session.voice or self.session.engine.default_voice)),
                    )
                    for v in self.session.engine.voices[:25]
                ],
                row=1,
            )
            sel.callback = self._change_voice
            self.add_item(sel)

    async def _toggle_mode(self, interaction: discord.Interaction) -> None:
        if not self._allowed(interaction):
            await interaction.response.send_message(
                "Solo quien inició la llamada (o un admin) puede cambiar este ajuste.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        self.session.only_caller = not self.session.only_caller
        self._sync_components()
        await interaction.response.edit_message(
            embed=self.session.build_panel_embed(),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _toggle_pause(self, interaction: discord.Interaction) -> None:
        if not self._allowed(interaction):
            await interaction.response.send_message(
                "Solo quien inició la llamada (o un admin) puede pausar la escucha.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        self.session.paused = not self.session.paused
        if self.session.paused:
            self.session.source.clear()
        self._sync_components()
        await interaction.response.edit_message(
            embed=self.session.build_panel_embed(),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _change_voice(self, interaction: discord.Interaction) -> None:
        if not self._allowed(interaction):
            await interaction.response.send_message(
                "Solo quien inició la llamada puede cambiar la voz.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        vals = getattr(interaction, "data", {}).get("values") or []
        chosen = str(vals[0]) if vals else None
        if chosen and chosen in self.session.engine.voices:
            await self.session.update_voice(chosen)
        self._sync_components()
        await interaction.response.edit_message(
            embed=self.session.build_panel_embed(),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _hangup(self, interaction: discord.Interaction) -> None:
        if not self._allowed(interaction):
            await interaction.response.send_message(
                "Solo quien inició la llamada (o un admin) puede colgar.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.defer()
        await self.session.stop(reason="Llamada finalizada por el usuario.")


class VoiceLiveSession:
    """Sesión activa bidireccional Discord Voice <-> OpenRouter Realtime WebSocket."""

    def __init__(
        self,
        *,
        manager: VoiceLiveManager,
        service: Any,
        guild_id: int,
        voice_channel: Any,
        owner_id: int,
        owner_name: str,
        engine: VoiceEngine,
        api_key: str,
        is_byok: bool,
        max_seconds: int,
        idle_timeout: int,
        instructions: str,
        lang: str = "es",
        voice: str | None = None,
    ) -> None:
        self.manager = manager
        self.service = service
        self.guild_id = int(guild_id)
        self.voice_channel = voice_channel
        self.owner_id = int(owner_id)
        self.owner_name = str(owner_name or "")
        self.engine = engine
        self._api_key = api_key
        self.is_byok = bool(is_byok)
        self.max_seconds = max(30, int(max_seconds))
        self.idle_timeout = max(20, int(idle_timeout))
        self.instructions = instructions
        self.lang = lang
        self.voice = voice or engine.default_voice

        self.only_caller: bool = True
        self.paused: bool = False
        self.stopped: bool = False
        self.stop_reason: str = ""
        self.started_at: float = time.monotonic()
        self.last_activity_at: float = self.started_at
        self.last_transcript: str = ""
        self.elapsed_seconds: int = 0

        self.loop = asyncio.get_running_loop()
        self.source = PCMStreamAudioSource()
        self.vc: Any = None
        self.ws: Any = None
        self._sink: Any = None
        self.panel_message: Any = None
        self.panel_view: VoiceControlView | None = None
        self._in_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=64)
        self._tasks: list[asyncio.Task] = []
        self._stop_lock = asyncio.Lock()
        self._rx_pcm_chunks: int = 0
        self._tx_audio_chunks: int = 0
        self._trailing_silence_sent: int = 0
        self._response_in_progress: bool = False
        self._response_cancelled: bool = False
        self._response_done_event: asyncio.Event = asyncio.Event()
        self._response_done_event.set()
        self._seen_tool_calls: set[str] = set()
        self._tool_calls_count: int = 0

    def should_accept_speaker(self, uid: int) -> bool:
        if self.stopped or self.paused:
            return False
        if self.only_caller and int(uid) != self.owner_id:
            return False
        return True

    def note_user_speech(self) -> None:
        self.last_activity_at = time.monotonic()

    def trigger_barge_in(self) -> None:
        self.source.clear()
        if not self.stopped and self.ws is not None and self._response_in_progress and not self._response_cancelled:
            self.loop.call_soon_threadsafe(self._schedule_cancel_response)

    def _schedule_cancel_response(self) -> None:
        if self.stopped or self.ws is None or not self._response_in_progress or self._response_cancelled:
            return
        self._response_cancelled = True
        asyncio.create_task(self._send_ws_json({"type": "response.cancel"}))

    def enqueue_input_pcm(self, chunk: bytes) -> None:
        if self.stopped or not chunk:
            return

        def _put():
            if self._in_queue.full():
                try:
                    self._in_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                self._in_queue.put_nowait(chunk)
            except asyncio.QueueFull:
                pass

        self.loop.call_soon_threadsafe(_put)

    async def _send_ws_json(self, payload: dict[str, Any]) -> None:
        if self.ws is None or self.stopped:
            return
        try:
            await self.ws.send(json.dumps(payload))
        except Exception:
            pass

    async def update_voice(self, new_voice: str) -> None:
        self.voice = new_voice
        payload = build_session_update_payload(
            self.engine,
            instructions=self.instructions,
            voice=self.voice,
        )
        await self._send_ws_json(payload)

    def build_panel_embed(self) -> discord.Embed:
        ch_name = getattr(self.voice_channel, "name", "Canal de voz")
        mode_str = f"Solo <@{self.owner_id}>" if self.only_caller else "Todos en el canal"
        voice_line = f" · Voz: `{self.voice}`" if self.voice else ""
        if self.stopped:
            mins_used = self.elapsed_seconds / 60.0
            quota_note = "BYOK · sin cuota" if self.is_byok else f"Consumido: **{mins_used:.1f} min**"
            desc = (
                f"**Motor:** {self.engine.label}{voice_line}\n"
                f"**Canal:** {ch_name}\n"
                f"**Duración:** {self.elapsed_seconds // 60}m {self.elapsed_seconds % 60:02d}s · {quota_note}\n"
                f"**Motivo:** {self.stop_reason or 'Desconectado.'}"
            )
            return card("Llamada de voz finalizada", desc, color=ACCENT)

        state_lbl = "Pausada (sin escuchar)" if self.paused else "Escuchando en vivo"
        max_min = round(self.max_seconds / 60.0, 1)
        quota_str = "BYOK · ilimitado" if self.is_byok else f"Tope sesión: **{max_min:.1f} min**"
        web_str = "En vivo (`web_search`)" if self.engine.supports_tools else "Sin búsqueda en vivo"
        lines = [
            f"**Estado:** {state_lbl}",
            f"**Motor:** {self.engine.label}{voice_line} · **Web:** {web_str}",
            f"**Canal:** {ch_name} · **Modo:** {mode_str}",
            f"**Cuota:** {quota_str} · Auto-cuelgue tras `{self.idle_timeout} s` de silencio",
        ]
        if not self.engine.supports_text_greet:
            lines.append("Háblame directamente para empezar.")
        return card("Null Voz en Directo", "\n".join(lines), color=ACCENT)

    async def start(self) -> None:
        import websockets

        if not ensure_opus_loaded():
            raise RuntimeError("No se pudo cargar `libopus` en el servidor para el audio de Discord.")
        DaveVoiceRecvClient, RealtimeVoiceSink = _build_dave_voice_recv_classes()

        ws_url = f"{OPENROUTER_REALTIME_URL}?model={self.engine.model_id}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": "exp-discord-bot/2.4",
        }
        self.ws = await websockets.connect(
            ws_url,
            additional_headers=headers,
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
            max_size=8 * 1024 * 1024,
        )
        try:
            # 1) Drena handshake inicial (`openrouter.session.started` / `session.created`)
            for _ in range(3):
                try:
                    ev0 = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=1.0))
                    if ev0.get("type") == "session.created":
                        break
                except asyncio.TimeoutError:
                    break
                except Exception:
                    break
            # 2) Envía `session.update` y espera `session.updated` antes de saludar o enviar audio
            await self._send_ws_json(
                build_session_update_payload(
                    self.engine,
                    instructions=self.instructions,
                    voice=self.voice,
                )
            )
            for _ in range(6):
                try:
                    ev1 = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=1.5))
                    et1 = str(ev1.get("type") or "")
                    if et1 == "session.updated":
                        break
                    if et1 == "error":
                        log.warning("voice_session_update_error model=%s ev=%s", self.engine.model_id, ev1)
                        break
                except asyncio.TimeoutError:
                    break
                except Exception:
                    break
            self.vc = await self.voice_channel.connect(cls=DaveVoiceRecvClient, self_deaf=False)
            self.started_at = time.monotonic()
            self.last_activity_at = self.started_at
            self.vc.play(self.source)
            self._sink = RealtimeVoiceSink(self)
            self.vc.listen(self._sink)
            log.info(
                "voice_live_started guild=%s uid=%s model=%s lang=%s voice=%s",
                self.guild_id,
                self.owner_id,
                self.engine.model_id,
                self.lang,
                self.voice,
            )
        except Exception:
            await self.stop(reason="Error al iniciar la conexión de voz.", record_usage=False)
            raise

        self._tasks = [
            asyncio.create_task(self._sender_loop(), name=f"voice_send_{self.guild_id}"),
            asyncio.create_task(self._receiver_loop(), name=f"voice_recv_{self.guild_id}"),
            asyncio.create_task(self._watchdog_loop(), name=f"voice_watch_{self.guild_id}"),
        ]

        if self.engine.supports_text_greet:
            greet_map = {
                "es": "Saluda en español en 4 palabras diciendo que ya me escuchas.",
                "en": "Greet in English in 4 words saying you are listening.",
                "fr": "Salue en français en 4 mots en disant que tu écoutes.",
                "pt": "Cumprimente em português em 4 palavras dizendo que está ouvindo.",
                "de": "Begrüße auf Deutsch in 4 Wörtern und sag, dass du zuhörst.",
                "ja": "日本語で4語程度で挨拶して聞いていると伝えて。",
                "zh": "用中文简短打个招呼，说你正在听。",
            }
            greet = greet_map.get(i18n.normalize_lang(self.lang), greet_map["es"])
            await self._send_ws_json(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": greet}],
                    },
                }
            )
            await self._send_ws_json({"type": "response.create"})

    async def _sender_loop(self) -> None:
        """Envía PCM 24k mono al WebSocket e inyecta silencio final tras DTX de Discord para disparar `server_vad`."""
        silence_b64 = base64.b64encode(b"\x00" * INPUT_CHUNK_BYTES).decode("ascii")
        needs_trailing_silence = 0
        try:
            while not self.stopped:
                try:
                    chunk = await asyncio.wait_for(self._in_queue.get(), timeout=0.10)
                except asyncio.TimeoutError:
                    # Discord usa DTX y deja de mandar RTP al dejar de hablar:
                    # volcamos la cola parcial y enviamos ~1.0s de silencio para que `server_vad` dispare al instante.
                    if self._sink is not None:
                        tail = self._sink.flush_tail()
                        if tail:
                            b64_tail = base64.b64encode(tail).decode("ascii")
                            await self._send_ws_json({"type": "input_audio_buffer.append", "audio": b64_tail})
                            self._rx_pcm_chunks += 1
                            needs_trailing_silence = TRAILING_SILENCE_CHUNKS
                            continue
                    if needs_trailing_silence > 0 and not self.paused:
                        await self._send_ws_json({"type": "input_audio_buffer.append", "audio": silence_b64})
                        needs_trailing_silence -= 1
                        self._trailing_silence_sent += 1
                    continue

                if chunk is None or self.stopped:
                    break
                b64 = base64.b64encode(chunk).decode("ascii")
                await self._send_ws_json({"type": "input_audio_buffer.append", "audio": b64})
                self._rx_pcm_chunks += 1
                needs_trailing_silence = TRAILING_SILENCE_CHUNKS
                if self._rx_pcm_chunks == 1:
                    log.info("voice_live_first_user_audio guild=%s uid=%s model=%s", self.guild_id, self.owner_id, self.engine.model_id)
        except asyncio.CancelledError:
            pass
        except Exception:
            log.debug("voice_sender_loop_error guild=%s", self.guild_id, exc_info=True)

    async def _run_voice_web_search(self, query: str) -> str:
        """Ejecuta una búsqueda web ultrarrápida (snippets SearXNG/DDGS + respaldo Tavily) para voz en vivo."""
        q = " ".join(str(query or "").split())[:300]
        if not q:
            return "Consulta vacía."
        today_s = _today_str()
        lines: list[str] = [
            f"Fecha actual: {today_s}. Prioriza los hechos más cercanos a {today_s} y descarta mandatos o cargos ya terminados antes de hoy.",
            f"Resultados web para '{q}':",
        ]
        found = 0
        search_client = getattr(self.service, "search", None)
        if search_client is not None and callable(getattr(search_client, "dork_batch", None)):
            try:
                batch = await asyncio.wait_for(
                    search_client.dork_batch(self.owner_id, [q], per_query=5),
                    timeout=5.0,
                )
                for item in (batch[0].get("results") or [])[:5] if batch else []:
                    title = str(item.get("title") or "").strip()[:140]
                    snippet = " ".join(str(item.get("snippet") or "").split())[:260]
                    if title or snippet:
                        found += 1
                        lines.append(f"{found}. {title}: {snippet}")
            except Denied as err:
                return f"Límite de búsquedas alcanzado ({err}). Dilo sin inventar."
            except Exception:
                log.debug("voice_web_search_dork_failed query=%s", q, exc_info=True)

        if found == 0:
            tavily_client = getattr(self.service, "tavily", None)
            if tavily_client is not None and getattr(tavily_client, "available", False):
                try:
                    sources, _ = await asyncio.wait_for(
                        tavily_client.search(q, depth="basic", max_results=3),
                        timeout=5.0,
                    )
                    for src in (sources or [])[:3]:
                        title = str(getattr(src, "title", "") or "").strip()[:140]
                        snippet = " ".join(str(getattr(src, "text", "") or "").split())[:300]
                        if title or snippet:
                            found += 1
                            lines.append(f"{found}. {title}: {snippet}")
                except Exception:
                    log.debug("voice_web_search_tavily_failed query=%s", q, exc_info=True)

        if found == 0:
            return (
                f"Fecha actual: {today_s}. No se encontraron resultados web fiables para '{q}'. "
                "Indícalo brevemente sin inventar."
            )
        return "\n".join(lines)[:1600]

    async def _handle_function_call(self, call_id: str, name: str, raw_args: str) -> None:
        self.last_activity_at = time.monotonic()
        try:
            args = json.loads(raw_args) if raw_args else {}
        except Exception:
            args = {}
        query = str(args.get("query") or "").strip() if isinstance(args, dict) else ""
        log.info(
            "voice_live_tool_call guild=%s model=%s name=%s query=%s",
            self.guild_id,
            self.engine.model_id,
            name,
            query[:140],
        )
        if name == "web_search":
            output = await self._run_voice_web_search(query)
        else:
            output = f"Herramienta no soportada: {name}"
        if self.stopped or self.ws is None:
            return
        # Espera brevemente a que termine la respuesta actual (ej. frase corta de transición) antes de pedir otra
        try:
            await asyncio.wait_for(self._response_done_event.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
        if self.stopped or self.ws is None:
            return
        self._tool_calls_count += 1
        self.last_activity_at = time.monotonic()
        await self._send_ws_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                },
            }
        )
        await self._send_ws_json({"type": "response.create"})

    async def _receiver_loop(self) -> None:
        try:
            async for raw in self.ws:
                if self.stopped:
                    break
                try:
                    ev = json.loads(raw)
                except Exception:
                    continue
                et = str(ev.get("type") or "")
                if et == "response.created":
                    self._response_in_progress = True
                    self._response_cancelled = False
                    self._response_done_event.clear()
                elif et == "response.done":
                    self._response_in_progress = False
                    self._response_cancelled = False
                    self._response_done_event.set()
                    status = str((ev.get("response") or {}).get("status") or "")
                    log.debug(
                        "voice_live_response_done guild=%s model=%s status=%s tx_chunks=%s",
                        self.guild_id,
                        self.engine.model_id,
                        status,
                        self._tx_audio_chunks,
                    )
                elif et in ("response.output_audio.delta", "response.audio.delta"):
                    delta = ev.get("delta") or ""
                    if delta:
                        try:
                            pcm24 = base64.b64decode(delta)
                            self.source.feed_pcm24(pcm24)
                            self._tx_audio_chunks += 1
                            self.last_activity_at = time.monotonic()
                        except Exception:
                            pass
                elif et == "response.function_call_arguments.done":
                    call_id = str(ev.get("call_id") or "").strip()
                    fn_name = str(ev.get("name") or "").strip()
                    raw_args = str(ev.get("arguments") or "{}")
                    if call_id and call_id not in self._seen_tool_calls:
                        self._seen_tool_calls.add(call_id)
                        self.last_activity_at = time.monotonic()
                        t = asyncio.create_task(
                            self._handle_function_call(call_id, fn_name, raw_args),
                            name=f"voice_tool_{self.guild_id}_{call_id[:8]}",
                        )
                        self._tasks.append(t)
                elif et == "input_audio_buffer.speech_started":
                    log.info("voice_live_vad_speech_started guild=%s model=%s", self.guild_id, self.engine.model_id)
                    self.source.clear()
                    self.last_activity_at = time.monotonic()
                elif et == "input_audio_buffer.speech_stopped":
                    log.info("voice_live_vad_speech_stopped guild=%s model=%s", self.guild_id, self.engine.model_id)
                    self.last_activity_at = time.monotonic()
                elif et in ("response.output_audio_transcript.done", "response.audio_transcript.done"):
                    txt = str(ev.get("transcript") or "").strip()
                    if txt:
                        self.last_transcript = txt[:240]
                elif et == "error":
                    err_obj = ev.get("error") or {}
                    err_msg = str(err_obj.get("message") or err_obj or "Error de motor de voz.")
                    log.warning("voice_realtime_error guild=%s model=%s err=%s", self.guild_id, self.engine.model_id, err_msg)
                    if not err_obj.get("retryable", True):
                        asyncio.create_task(self.stop(reason=f"Error del motor de voz: {err_msg[:180]}"))
                        break
        except asyncio.CancelledError:
            pass
        except Exception:
            if not self.stopped:
                log.debug("voice_receiver_closed guild=%s", self.guild_id, exc_info=True)
                asyncio.create_task(self.stop(reason="Conexión de voz cerrada por el proveedor."))

    async def _watchdog_loop(self) -> None:
        try:
            while not self.stopped:
                await asyncio.sleep(2.0)
                if self.stopped:
                    break
                now = time.monotonic()
                elapsed = now - self.started_at
                if elapsed >= self.max_seconds:
                    asyncio.create_task(
                        self.stop(reason="Límite de tiempo de sesión / cuota semanal alcanzado.")
                    )
                    return
                if not self.source.is_speaking and (now - self.last_activity_at) >= self.idle_timeout:
                    asyncio.create_task(
                        self.stop(reason=f"Desconectado por inactividad ({self.idle_timeout} s sin voz).")
                    )
                    return
                if self.vc is not None and not self.vc.is_connected():
                    asyncio.create_task(self.stop(reason="Desconectado del canal de voz."))
                    return
                members = getattr(self.voice_channel, "members", None)
                if members is not None:
                    human_ids = [int(m.id) for m in members if not getattr(m, "bot", False)]
                    if self.owner_id not in human_ids:
                        asyncio.create_task(self.stop(reason="El usuario salió del canal de voz."))
                        return
        except asyncio.CancelledError:
            pass

    async def stop(self, *, reason: str = "Llamada finalizada.", record_usage: bool = True) -> None:
        async with self._stop_lock:
            if self.stopped:
                return
            self.stopped = True
            self.stop_reason = reason
            self.elapsed_seconds = max(0, int(round(time.monotonic() - self.started_at)))

            try:
                self._in_queue.put_nowait(None)
            except Exception:
                pass

            cur = asyncio.current_task()
            for task in self._tasks:
                if task is not cur and not task.done():
                    task.cancel()
            self._tasks.clear()

            if self.ws is not None:
                try:
                    await self.ws.close()
                except Exception:
                    pass
                self.ws = None

            self.source.close()

            if self.vc is not None:
                try:
                    if hasattr(self.vc, "is_listening") and self.vc.is_listening():
                        self.vc.stop_listening()
                except Exception:
                    pass
                try:
                    if self.vc.is_playing():
                        self.vc.stop()
                except Exception:
                    pass
                try:
                    if self.vc.is_connected():
                        await self.vc.disconnect(force=True)
                except Exception:
                    pass
                self.vc = None

            self.manager._drop_session(self.guild_id, self)
            log.info(
                "voice_live_stopped guild=%s uid=%s model=%s elapsed=%ss rx_chunks=%s trail_sil=%s tx_chunks=%s reason=%s",
                self.guild_id,
                self.owner_id,
                self.engine.model_id,
                self.elapsed_seconds,
                self._rx_pcm_chunks,
                self._trailing_silence_sent,
                self._tx_audio_chunks,
                reason,
            )

            if record_usage and self.elapsed_seconds >= 3:
                try:
                    self.service.store.voice_live_record(
                        self.owner_id,
                        guild_id=self.guild_id,
                        bucket=self.engine.bucket,
                        model=self.engine.model_id,
                        seconds=self.elapsed_seconds,
                        byok=self.is_byok,
                    )
                except Exception:
                    log.debug("voice_live_record_failed", exc_info=True)

            if self.panel_view is not None:
                self.panel_view._sync_components()
                self.panel_view.stop()

            if self.panel_message is not None:
                edit_fn = getattr(self.panel_message, "edit", None)
                if callable(edit_fn):
                    try:
                        await edit_fn(
                            embed=self.build_panel_embed(),
                            view=None,
                            allowed_mentions=NO_MENTIONS,
                        )
                    except Exception:
                        pass


class VoiceLiveManager:
    """Gestor de sesiones activas de `/voz` (máximo 1 sesión simultánea por servidor)."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self._sessions: dict[int, VoiceLiveSession] = {}

    def get(self, guild_id: int) -> VoiceLiveSession | None:
        return self._sessions.get(int(guild_id))

    def _drop_session(self, guild_id: int, session: VoiceLiveSession) -> None:
        if self._sessions.get(int(guild_id)) is session:
            self._sessions.pop(int(guild_id), None)

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        guild = getattr(member, "guild", None)
        if guild is None:
            return
        sess = self._sessions.get(int(guild.id))
        if sess is None or sess.stopped:
            return
        bot_uid = int(getattr(getattr(self.client, "user", None), "id", 0) or 0)
        if int(member.id) == bot_uid and getattr(after, "channel", None) is None:
            await sess.stop(reason="Null fue desconectado del canal de voz.")
            return
        if int(member.id) == sess.owner_id:
            ch_id = getattr(sess.voice_channel, "id", None)
            after_id = getattr(getattr(after, "channel", None), "id", None)
            if after_id != ch_id:
                await sess.stop(reason="El usuario salió del canal de voz.")

    async def shutdown_all(self) -> None:
        for sess in list(self._sessions.values()):
            try:
                await sess.stop(reason="Reinicio de mantenimiento del bot.")
            except Exception:
                pass
        self._sessions.clear()

    def _resolve_openrouter_key(self, service: Any, uid: int) -> tuple[str, bool]:
        """Devuelve `(api_key, is_byok)`: prioriza clave `/byok` OpenRouter si está activa."""
        try:
            active_byok = byok.resolve_active_byok(service.store, uid, service.config)
            if active_byok and active_byok.provider == "openrouter" and active_byok.api_key:
                return active_byok.api_key, True
        except Exception:
            pass
        return str(getattr(service.config, "openrouter_key", "") or ""), False

    async def start_call(
        self,
        interaction: discord.Interaction,
        *,
        motor: str = "auto",
        voz: str | None = None,
        idioma: str = "es",
    ) -> None:
        service = self.client.service
        gid = getattr(interaction, "guild_id", None)
        guild = getattr(interaction, "guild", None)
        uid = int(interaction.user.id)
        lang = i18n.normalize_lang(idioma or "es")

        if not gid or guild is None:
            await interaction.response.send_message(
                "El comando `/voz` solo funciona dentro de un canal de voz de un servidor.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        service.store.touch_user(uid, getattr(interaction.user, "name", None))
        u = service.store.user(uid)
        if u.get("banned"):
            from .prompts import banned_text

            await interaction.response.send_message(
                banned_text(u.get("ban_reason")),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        age_fn = getattr(service, "account_age_denial", None)
        age_msg = age_fn(interaction.user, feature="ia", lang=lang) if callable(age_fn) else None
        if age_msg:
            await interaction.response.send_message(
                age_msg,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        # Verifica si el usuario está en un canal de voz
        member = guild.get_member(uid) if callable(getattr(guild, "get_member", None)) else interaction.user
        vstate = getattr(member, "voice", None) or getattr(interaction.user, "voice", None)
        vchan = getattr(vstate, "channel", None) if vstate is not None else None
        if vchan is None:
            await interaction.response.send_message(
                "Únete primero a un canal de voz antes de usar `/voz`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        # Comprueba permisos explícitos del bot (`Conectar`, `Hablar`) en el servidor/canal
        me = getattr(guild, "me", None)
        if me is not None:
            perms_fn = getattr(vchan, "permissions_for", None)
            ch_perms = perms_fn(me) if callable(perms_fn) else getattr(me, "guild_permissions", None)
            if ch_perms is not None and not getattr(ch_perms, "administrator", False):
                missing = [p for p in VOICE_PERMS_REQUIRED if not bool(getattr(ch_perms, p, False))]
                if missing:
                    perms_txt = perm_utils.format_perms(missing, lang=lang)
                    await interaction.response.send_message(
                        f"No tengo permisos suficientes en **{getattr(vchan, 'name', 'ese canal')}** para iniciar `/voz`.\n"
                        f"Permisos faltantes del bot: {perms_txt}.",
                        ephemeral=True,
                        allowed_mentions=NO_MENTIONS,
                    )
                    return

        existing = self._sessions.get(int(gid))
        if existing is not None and not existing.stopped:
            await interaction.response.send_message(
                f"Ya hay una llamada de voz activa en **{getattr(existing.voice_channel, 'name', 'el servidor')}** "
                f"(iniciada por <@{existing.owner_id}>). Usa `/voz salir` para colgarla primero.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        api_key, is_byok = self._resolve_openrouter_key(service, uid)
        if not api_key:
            await interaction.response.send_message(
                "La API de voz en tiempo real no está configurada en este momento.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return

        eff_tier = (
            service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(service, "effective_tier")
            else ("premium" if service.is_premium(uid) else "freemium")
        )
        quota_tier = eff_tier if service.config.is_beta(uid) else "freemium"
        engine = resolve_voice_engine(motor, tier=quota_tier, has_byok=is_byok)

        max_sess_sec = int(service.config.voice_max_session_seconds)
        if not is_byok:
            q_mins, q_hours = service.config.voice_calls_quota_for(tier=quota_tier)
            eng_ok = service.config.voice_engine_allowed(engine.bucket, tier=quota_tier)
            try:
                prof = service.store.voice_live_check(
                    uid,
                    bucket="all",
                    quota_minutes=q_mins,
                    hours=q_hours,
                    daily_minutes=service.config.voice_daily_global_minutes,
                    engine_bucket=engine.bucket,
                    engine_allowed=eng_ok,
                    engine_label=engine.label,
                )
            except Denied as err:
                await interaction.response.send_message(
                    str(err),
                    ephemeral=True,
                    allowed_mentions=NO_MENTIONS,
                )
                return
            if not prof["exempt"]:
                max_sess_sec = min(max_sess_sec, max(30, int(prof["remaining_seconds"])))

        chosen_voice = None
        if voz and engine.voices:
            for v in engine.voices:
                if v.lower() == str(voz).strip().lower():
                    chosen_voice = v
                    break

        unc_allowed = (
            bool(service.is_uncensored_allowed(gid))
            if hasattr(service, "is_uncensored_allowed")
            else False
        )
        tone = str(u.get("tone") or "serio")
        custom_tone = service.custom_tone(uid) if hasattr(service, "custom_tone") else ""
        mem_limit = service.config.memory_limit_for(tier=quota_tier)
        memories = service.store.memories(uid, limit=min(10, mem_limit)) if quota_tier in ("premium", "ultra") or is_byok else []
        instructions = build_voice_instructions(
            lang=lang,
            tone=tone,
            custom_tone=custom_tone,
            uncensored_allowed=unc_allowed,
            memories=memories,
            caller_name=getattr(interaction.user, "display_name", None) or getattr(interaction.user, "name", ""),
            supports_tools=engine.supports_tools,
        )

        await interaction.response.defer(thinking=True)

        session = VoiceLiveSession(
            manager=self,
            service=service,
            guild_id=int(gid),
            voice_channel=vchan,
            owner_id=uid,
            owner_name=getattr(interaction.user, "name", ""),
            engine=engine,
            api_key=api_key,
            is_byok=is_byok,
            max_seconds=max_sess_sec,
            idle_timeout=service.config.voice_idle_timeout_seconds,
            instructions=instructions,
            lang=lang,
            voice=chosen_voice,
        )
        self._sessions[int(gid)] = session

        try:
            await session.start()
        except Exception as exc:
            self._drop_session(int(gid), session)
            log.exception("voice_live_start_failed guild=%s uid=%s model=%s", gid, uid, engine.model_id)
            await interaction.edit_original_response(
                content=f"No pude iniciar la llamada de voz ({type(exc).__name__}). Inténtalo de nuevo.",
                embed=None,
                view=None,
                allowed_mentions=NO_MENTIONS,
            )
            return

        service.store.mark_ai_user(uid)
        updater = getattr(self.client, "update_presence", None)
        if callable(updater):
            try:
                await updater()
            except Exception:
                pass

        view = VoiceControlView(session)
        session.panel_view = view
        msg = await interaction.edit_original_response(
            content=None,
            embed=session.build_panel_embed(),
            view=view,
            allowed_mentions=NO_MENTIONS,
        )
        session.panel_message = msg


def register_voice_commands(client: Any) -> VoiceLiveManager:
    """Registra el grupo `/voz` (`iniciar`, `salir`, `estado`) en `client.tree`."""
    manager = getattr(client, "voice_live", None)
    if manager is None:
        manager = VoiceLiveManager(client)
        client.voice_live = manager

    voz_group = app_commands.Group(
        name="voz",
        description="Llamada de voz en tiempo real con IA (Voice-to-Voice · solo te escucha a ti).",
        guild_only=True,
    )

    @voz_group.command(
        name="iniciar",
        description="Entra a tu canal de voz y habla con Null en tiempo real (Grok / Muse / Gemini / Qwen).",
    )
    @app_commands.choices(motor=VOICE_ENGINE_CHOICES, idioma=VOICE_LANG_CHOICES)
    @app_commands.describe(
        motor="Motor de voz en tiempo real (por defecto elige el mejor de tu rango)",
        idioma="Idioma en el que hablará Null (Español por defecto)",
        voz="Voz opcional (Grok: eve, ara, rex, sal, leo · Gemini: Aoede, Puck, Charon, Kore, Fenrir)",
    )
    async def voz_iniciar(
        interaction: discord.Interaction,
        motor: str = "auto",
        idioma: str = "es",
        voz: str | None = None,
    ) -> None:
        await manager.start_call(interaction, motor=motor, voz=voz, idioma=idioma)

    @voz_group.command(
        name="salir",
        description="Cuelga la llamada de voz activa de Null en este servidor.",
    )
    async def voz_salir(interaction: discord.Interaction) -> None:
        gid = getattr(interaction, "guild_id", None)
        if not gid:
            await interaction.response.send_message(
                "Este comando solo funciona en servidores.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        sess = manager.get(int(gid))
        if sess is None or sess.stopped:
            await interaction.response.send_message(
                "No hay ninguna llamada de voz activa en este servidor.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        uid = int(interaction.user.id)
        perms = getattr(interaction.user, "guild_permissions", None)
        allowed = (
            uid == sess.owner_id
            or client.service.config.is_admin(uid)
            or bool(getattr(perms, "administrator", False) or getattr(perms, "move_members", False))
        )
        if not allowed:
            await interaction.response.send_message(
                f"Solo <@{sess.owner_id}> o un administrador puede colgar esta llamada.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.defer(ephemeral=True)
        await sess.stop(reason=f"Llamada finalizada por <@{uid}>.")
        await interaction.edit_original_response(
            content=f"Llamada finalizada ({sess.elapsed_seconds // 60}m {sess.elapsed_seconds % 60:02d}s).",
            allowed_mentions=NO_MENTIONS,
        )

    @voz_group.command(
        name="estado",
        description="Consulta tus minutos semanales disponibles de Voice-to-Voice por motor.",
    )
    async def voz_estado(interaction: discord.Interaction) -> None:
        service = client.service
        gid = getattr(interaction, "guild_id", None)
        uid = int(interaction.user.id)
        eff_tier = (
            service.effective_tier(uid, guild_id=gid)[0]
            if hasattr(service, "effective_tier")
            else ("premium" if service.is_premium(uid) else "freemium")
        )
        quota_tier = eff_tier if service.config.is_beta(uid) else "freemium"
        _, is_byok = manager._resolve_openrouter_key(service, uid)

        lines = [f"**Tu rango:** `[{quota_tier.upper()}]`"]
        q_mins, q_hours = service.config.voice_calls_quota_for(tier=quota_tier)
        prof = service.store.voice_live_profile(
            uid, bucket="all", quota_minutes=q_mins, hours=q_hours
        )
        if is_byok:
            lines.append("**Llamadas (BYOK OpenRouter):** **ilimitadas** en todos los motores.")
        elif prof["exempt"]:
            lines.append("**Llamadas:** **sin límite** (admin) en todos los motores.")
        else:
            lines.append(
                f"**Llamadas (7 días):** **{prof['remaining_minutes']:.1f} / {q_mins} min** restantes "
                f"(usados: {prof['used_minutes']:.1f} min)"
            )
        unlocked = []
        for eng_key in ("eco", "muse", "gemini", "grok"):
            eng = VOICE_ENGINES[eng_key]
            if is_byok or prof["exempt"] or service.config.voice_engine_allowed(eng.bucket, tier=quota_tier):
                unlocked.append(eng.label)
        lines.append("**Motores disponibles:** " + ", ".join(unlocked))
        sess = manager.get(int(gid)) if gid else None
        if sess is not None and not sess.stopped:
            lines.append(
                f"\n**Llamada activa:** {sess.engine.label} en **{getattr(sess.voice_channel, 'name', 'voz')}** (<@{sess.owner_id}>)."
            )
        await interaction.response.send_message(
            embed=card("Estado de Llamadas (/voz)", "\n".join(lines), color=ACCENT),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    client.tree.add_command(voz_group)
    return manager
