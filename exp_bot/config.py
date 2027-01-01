import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Cuotas por servidor: guild_id -> (tokens, horas). El resto usa la cuota general.
GUILD_QUOTAS = {}
# Servidores con cuota de 1M tokens cuando el modelo elegido es gratuito.
FREE_GUILDS = set()
FREE_QUOTA = (10, 5)
ADMIN_GUILD = int(os.getenv("DISCORD_ADMIN_GUILD_ID", "0") or "0")
# Cuentas con permisos de administración (configuradas vía DISCORD_OWNER_ID / DISCORD_ADMIN_IDS en .env).
ADMIN_IDS: tuple[int, ...] = ()
# Usuarios con rango [PREMIUM] predefinido vía PREMIUM_IDS en .env.
PREMIUM_IDS: tuple[int, ...] = ()
# Feature flag v2.1: "*" habilita funciones para todos los usuarios.
BETA_FEATURE_USERS = ("*",)
# Servidores donde se puede usar el bot ("*" = cualquier servidor).
ALLOWED_GUILDS: tuple[str | int, ...] = ("*",)
ONLY_MODEL = ""
# Canal opcional de logs privados (configurado vía LOG_CHANNEL_ID en .env).
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "0") or "0")
LOG_WEBHOOK = ""

# Jerarquía oficial de rangos personales y de servidor.
PERSONAL_TIERS: tuple[str, ...] = ("freemium", "basic", "premium", "ultra")
SERVER_TIERS: tuple[str, ...] = ("none", "pro", "max")
TIER_LEVEL: dict[str, int] = {
    "freemium": 0,
    "basic": 1,
    "premium": 2,
    "ultra": 3,
}
SERVER_TO_EFFECTIVE_TIER: dict[str, str] = {
    "none": "freemium",
    "pro": "basic",
    "max": "premium",
}


def normalize_tier(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    return s if s in TIER_LEVEL else "freemium"


def normalize_server_tier(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    return s if s in SERVER_TO_EFFECTIVE_TIER else "none"


def secret(path: str) -> str:
    p = Path(path).expanduser()
    return p.read_text().strip() if p.is_file() else ""


@dataclass(frozen=True)
class Config:
    default_model: str = "or/meta/muse-ember-1.1"
    only_model: str = ONLY_MODEL
    owner_id: int = 0
    admin_ids: tuple = ADMIN_IDS
    premium_ids: tuple = PREMIUM_IDS
    beta_feature_users: tuple = BETA_FEATURE_USERS
    allowed_guilds: tuple = ALLOWED_GUILDS
    budget: Decimal = Decimal("3")
    data_dir: Path = ROOT / "data"
    token: str = field(default="", repr=False)
    admin_token: str = field(default="", repr=False)
    exp_key: str = field(default="", repr=False)
    abl_key: str = field(default="", repr=False)
    openrouter_key: str = field(default="", repr=False)
    google_key: str = field(default="", repr=False)
    quota_messages: int = 15
    quota_messages_basic: int = 25
    quota_messages_premium: int = 30
    quota_messages_ultra: int = 60
    quota_uncensored: int = 10
    quota_uncensored_basic: int = 15
    quota_uncensored_premium: int = 25
    quota_uncensored_ultra: int = 45
    quota_images: int = 20
    quota_images_basic: int = 35
    quota_images_premium: int = 50
    quota_images_ultra: int = 100
    quota_videos: int = 1
    quota_videos_basic: int = 4
    quota_videos_premium: int = 8
    quota_videos_ultra: int = 15
    video_window_hours: int = 48
    video_window_hours_basic: int = 168
    video_window_hours_premium: int = 168
    video_window_hours_ultra: int = 168
    video_daily_global: int = 40
    quota_animate: int = 2
    quota_animate_basic: int = 5
    quota_animate_premium: int = 8
    quota_animate_ultra: int = 20
    animate_window_hours: int = 24
    animate_daily_global: int = 80
    quota_audio: int = 8
    quota_audio_basic: int = 18
    quota_audio_premium: int = 30
    quota_audio_ultra: int = 60
    audio_max_seconds: int = 90
    audio_max_seconds_basic: int = 180
    audio_max_seconds_premium: int = 300
    audio_max_seconds_ultra: int = 300
    voice_window_hours: int = 168
    voice_daily_global_minutes: int = 120
    voice_idle_timeout_seconds: int = 60
    voice_max_session_seconds: int = 600
    quota_voice_calls_freemium: int = 5
    quota_voice_calls_basic: int = 15
    quota_voice_calls_premium: int = 30
    quota_voice_calls_ultra: int = 60
    mimic_channels_freemium: int = 1
    mimic_channels_basic: int = 3
    mimic_channels_premium: int = 5
    mimic_channels_ultra: int = 8
    mimic_daily_freemium: int = 120
    mimic_daily_basic: int = 300
    mimic_daily_premium: int = 600
    mimic_daily_ultra: int = 1000
    quota_tokens: int = 0
    quota_tokens_premium: int = 0
    quota_hours: int = 5
    memory_limit: int = 40
    memory_limit_basic: int = 60
    memory_limit_premium: int = 100
    memory_limit_ultra: int = 200
    dm_context_tokens: int = 32000
    dm_context_tokens_basic: int = 128000
    dm_context_tokens_premium: int = 500000
    dm_context_tokens_ultra: int = 500000
    max_alerts_basic: int = 1
    max_alerts_premium: int = 3
    max_alerts_ultra: int = 10
    nvidia_rpm: int = 40
    nvidia_daily: int = 10000
    openrouter_rpm: int = 16
    openrouter_daily: int = 850
    image_max_strikes: int = 3
    agent_enabled: bool = True
    agent_quota_basic: int = 5
    agent_quota: int = 10
    agent_quota_ultra: int = 25
    agent_days: int = 30
    answer_tokens: int = 2048
    deep_key: str = field(default="", repr=False)
    nvidia_key: str = field(default="", repr=False)
    tavily_key: str = field(default="", repr=False)
    openai_key: str = field(default="", repr=False)
    jina_key: str = field(default="", repr=False)
    inka_key: str = field(default="", repr=False)
    geoapify_key: str = field(default="", repr=False)
    football_key: str = field(default="", repr=False)
    groq_key: str = field(default="", repr=False)
    sightengine_user: str = field(default="", repr=False)
    sightengine_secret: str = field(default="", repr=False)
    github_token: str = field(default="", repr=False)
    searxng_url: str = "http://127.0.0.1:8888"
    log_webhook: str = field(default="", repr=False)
    searches_per_hour: int = 10
    timezone: str = "Europe/Madrid"
    guild_id: int = 0
    message_content: bool = False

    def is_admin(self, uid):
        try:
            u = int(uid or 0)
        except (TypeError, ValueError):
            return False
        return u in self.admin_ids or u == self.owner_id

    def is_premium(self, uid):
        try:
            u = int(uid or 0)
        except (TypeError, ValueError):
            return False
        return u in self.premium_ids or self.is_admin(u)

    def is_beta(self, uid):
        """True si el usuario tiene activado el feature flag de funciones v2.1 beta."""
        if "*" in self.beta_feature_users:
            return True
        try:
            return int(uid or 0) in self.beta_feature_users
        except (TypeError, ValueError):
            return False

    def guild_ok(self, guild_id):
        try:
            gid = int(guild_id or 0)
        except (TypeError, ValueError):
            return False
        if "*" in self.allowed_guilds:
            return gid > 0
        return bool(self.allowed_guilds) and gid in self.allowed_guilds

    def admin_guild_ok(self, guild_id):
        """Los comandos de admin valen en el servidor de admin y en los permitidos."""
        try:
            gid = int(guild_id or 0)
        except (TypeError, ValueError):
            return False
        return self.guild_ok(gid) or gid == ADMIN_GUILD

    def key_for(self, provider):
        return {
            "exp": self.exp_key,
            "abl": self.abl_key,
            "or": self.openrouter_key,
            "nv": self.nvidia_key,
            "google": self.google_key,
        }.get(provider, "")

    def _resolve_tier_arg(self, tier: str | None, *, premium: bool = False) -> str:
        if tier is not None:
            return normalize_tier(tier)
        return "premium" if premium else "freemium"

    def quota_for(self, guild_id=None, *, free=False, uncensored=False, premium=False, tier: str | None = None):
        """Cuota de mensajes por ventana según rango (`freemium`, `basic`, `premium`, `ultra`)."""
        gid = int(guild_id or 0)
        if free and gid in FREE_GUILDS:
            return FREE_QUOTA
        if gid in GUILD_QUOTAS:
            return GUILD_QUOTAS[gid]
        t = self._resolve_tier_arg(tier, premium=premium)
        if uncensored:
            messages = {
                "freemium": self.quota_uncensored,
                "basic": self.quota_uncensored_basic,
                "premium": self.quota_uncensored_premium,
                "ultra": self.quota_uncensored_ultra,
            }[t]
        else:
            messages = {
                "freemium": self.quota_messages,
                "basic": self.quota_messages_basic,
                "premium": self.quota_messages_premium,
                "ultra": self.quota_messages_ultra,
            }[t]
        return messages, self.quota_hours

    def image_quota_for(self, *, premium=False, tier: str | None = None):
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.quota_images,
            "basic": self.quota_images_basic,
            "premium": self.quota_images_premium,
            "ultra": self.quota_images_ultra,
        }[t]

    def video_quota_for(self, *, premium=False, tier: str | None = None):
        """Devuelve `(cupo, ventana_horas)` para `/video` según rango."""
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": (self.quota_videos, self.video_window_hours),
            "basic": (self.quota_videos_basic, self.video_window_hours_basic),
            "premium": (self.quota_videos_premium, self.video_window_hours_premium),
            "ultra": (self.quota_videos_ultra, self.video_window_hours_ultra),
        }[t]

    def animate_quota_for(self, *, premium=False, tier: str | None = None):
        """Devuelve `(cupo, ventana_horas)` para `/animate` (imagen -> GIF ≤ 3s)."""
        t = self._resolve_tier_arg(tier, premium=premium)
        quota = {
            "freemium": self.quota_animate,
            "basic": self.quota_animate_basic,
            "premium": self.quota_animate_premium,
            "ultra": self.quota_animate_ultra,
        }[t]
        return quota, self.animate_window_hours

    def audio_quota_for(self, *, premium=False, tier: str | None = None):
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.quota_audio,
            "basic": self.quota_audio_basic,
            "premium": self.quota_audio_premium,
            "ultra": self.quota_audio_ultra,
        }[t]

    def audio_max_seconds_for(self, *, premium=False, admin=False, tier: str | None = None):
        if admin:
            return 600
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.audio_max_seconds,
            "basic": self.audio_max_seconds_basic,
            "premium": self.audio_max_seconds_premium,
            "ultra": self.audio_max_seconds_ultra,
        }[t]

    def voice_calls_quota_for(
        self,
        *,
        premium: bool = False,
        tier: str | None = None,
    ) -> tuple[int, int]:
        """Devuelve `(minutos_semanales_unificados, ventana_horas)` para Llamadas (`/voz`) según rango."""
        t = self._resolve_tier_arg(tier, premium=premium)
        mins = {
            "freemium": self.quota_voice_calls_freemium,
            "basic": self.quota_voice_calls_basic,
            "premium": self.quota_voice_calls_premium,
            "ultra": self.quota_voice_calls_ultra,
        }[t]
        return max(0, int(mins)), max(1, int(self.voice_window_hours))

    def voice_engine_allowed(
        self,
        bucket: str,
        *,
        premium: bool = False,
        tier: str | None = None,
    ) -> bool:
        """Indica si el rango del usuario puede seleccionar el motor `eco` | `standard` | `grok`."""
        t = self._resolve_tier_arg(tier, premium=premium)
        b = str(bucket or "eco").strip().lower()
        if b == "grok":
            return t == "ultra"
        if b == "standard":
            return t in ("basic", "premium", "ultra")
        return True

    def voice_quota_minutes_for(
        self,
        bucket: str = "all",
        *,
        premium: bool = False,
        tier: str | None = None,
    ) -> tuple[int, int]:
        """Compatibilidad: devuelve cuota unificada en minutos (0 si el motor específico requiere rango superior)."""
        b = str(bucket or "all").strip().lower()
        if b not in ("all", "calls") and not self.voice_engine_allowed(b, premium=premium, tier=tier):
            return 0, max(1, int(self.voice_window_hours))
        return self.voice_calls_quota_for(premium=premium, tier=tier)

    def mimic_channels_limit_for(self, *, premium: bool = False, tier: str | None = None) -> int:
        """Máximo de canales de lectura para `/mimic` (1 Free, 3 Basic/Pro, 5 Premium/Max, 8 Ultra)."""
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.mimic_channels_freemium,
            "basic": self.mimic_channels_basic,
            "premium": self.mimic_channels_premium,
            "ultra": self.mimic_channels_ultra,
        }[t]

    def mimic_daily_cap_for(self, *, premium: bool = False, tier: str | None = None) -> int:
        """Tope diario de generaciones automáticas `/mimic` por servidor según rango."""
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.mimic_daily_freemium,
            "basic": self.mimic_daily_basic,
            "premium": self.mimic_daily_premium,
            "ultra": self.mimic_daily_ultra,
        }[t]

    def memory_limit_for(self, *, premium=False, tier: str | None = None):
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.memory_limit,
            "basic": self.memory_limit_basic,
            "premium": self.memory_limit_premium,
            "ultra": self.memory_limit_ultra,
        }[t]

    def dm_context_for(self, *, premium=False, tier: str | None = None):
        """Límite de tokens de contexto en el chat privado (DM) del bot."""
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": self.dm_context_tokens,
            "basic": self.dm_context_tokens_basic,
            "premium": self.dm_context_tokens_premium,
            "ultra": self.dm_context_tokens_ultra,
        }[t]

    def agent_quota_for(self, *, premium=False, tier: str | None = None):
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": 0,
            "basic": self.agent_quota_basic,
            "premium": self.agent_quota,
            "ultra": self.agent_quota_ultra,
        }[t]

    def max_alerts_for(self, *, premium=False, tier: str | None = None):
        t = self._resolve_tier_arg(tier, premium=premium)
        return {
            "freemium": 0,
            "basic": self.max_alerts_basic,
            "premium": self.max_alerts_premium,
            "ultra": self.max_alerts_ultra,
        }[t]

    def __post_init__(self):
        if not self.budget.is_finite() or not Decimal(0) <= self.budget <= Decimal(250):
            raise ValueError("MONTHLY_BUDGET_USD debe estar entre 0 y 250 USD.")
        if (
            min(
                self.quota_messages,
                self.quota_messages_basic,
                self.quota_messages_premium,
                self.quota_messages_ultra,
                self.quota_uncensored,
                self.quota_uncensored_basic,
                self.quota_uncensored_premium,
                self.quota_uncensored_ultra,
                self.quota_images,
                self.quota_images_basic,
                self.quota_images_premium,
                self.quota_images_ultra,
                self.quota_videos,
                self.quota_videos_basic,
                self.quota_videos_premium,
                self.quota_videos_ultra,
                self.video_window_hours,
                self.video_window_hours_basic,
                self.video_window_hours_premium,
                self.video_window_hours_ultra,
                self.video_daily_global,
                self.quota_animate,
                self.quota_animate_basic,
                self.quota_animate_premium,
                self.quota_animate_ultra,
                self.animate_window_hours,
                self.animate_daily_global,
                self.quota_audio,
                self.quota_audio_basic,
                self.quota_audio_premium,
                self.quota_audio_ultra,
                self.audio_max_seconds,
                self.audio_max_seconds_basic,
                self.audio_max_seconds_premium,
                self.audio_max_seconds_ultra,
                self.quota_hours,
                self.memory_limit,
                self.memory_limit_basic,
                self.memory_limit_premium,
                self.memory_limit_ultra,
                self.dm_context_tokens,
                self.dm_context_tokens_basic,
                self.dm_context_tokens_premium,
                self.dm_context_tokens_ultra,
                self.max_alerts_basic,
                self.max_alerts_premium,
                self.max_alerts_ultra,
                self.answer_tokens,
                self.searches_per_hour,
                self.nvidia_rpm,
                self.nvidia_daily,
                self.openrouter_rpm,
                self.openrouter_daily,
                self.image_max_strikes,
                self.agent_quota_basic,
                self.agent_quota,
                self.agent_quota_ultra,
                self.agent_days,
            ) <= 0
            or self.answer_tokens > 16000
        ):
            raise ValueError("Límites de tokens/cuota inválidos (salida máxima 16000).")
        if self.quota_tokens < 0:
            raise ValueError("QUOTA_TOKENS no puede ser negativo.")
        if self.quota_tokens_premium < 0:
            raise ValueError("QUOTA_TOKENS_PREMIUM no puede ser negativo.")

    @classmethod
    def load(cls):
        owner_id = int(os.getenv("DISCORD_OWNER_ID", "0") or "0")
        raw_admins = tuple(
            int(tok)
            for x in os.getenv("DISCORD_ADMIN_IDS", "").replace(" ", "").split(",")
            if (tok := x.strip().strip("\"'")) and tok.isdigit()
        )
        admin_ids = raw_admins or ((owner_id,) if owner_id > 0 else ())
        return cls(
            default_model=os.getenv("DEFAULT_MODEL", "or/meta/muse-ember-1.1"),
            only_model=os.getenv("ONLY_MODEL", ONLY_MODEL),
            owner_id=owner_id,
            admin_ids=admin_ids,
            premium_ids=tuple(
                int(tok)
                for x in os.getenv("PREMIUM_IDS", "").replace(" ", "").split(",")
                if (tok := x.strip().strip("\"'")) and tok.isdigit()
            ),
            beta_feature_users=tuple(
                "*" if tok == "*" else int(tok)
                for x in os.getenv("BETA_FEATURE_USERS", "*").replace(" ", "").split(",")
                if (tok := x.strip().strip("\"'"))
            ),
            allowed_guilds=tuple(
                "*" if tok == "*" else int(tok)
                for x in os.getenv("ALLOWED_GUILDS", "*").replace(" ", "").split(",")
                if (tok := x.strip().strip("\"'"))
            ),
            budget=Decimal(os.getenv("MONTHLY_BUDGET_USD", "10")),
            data_dir=Path(os.getenv("DATA_DIR", str(ROOT / "data"))).expanduser(),
            token=os.getenv("DISCORD_TOKEN", ""),
            admin_token=os.getenv("DISCORD_ADMIN_TOKEN", ""),
            exp_key=os.getenv("EXPLABS_API_KEY", ""),
            abl_key=os.getenv("REFUSELESS_API_KEY", ""),
            openrouter_key=os.getenv("OPENROUTER_API_KEY", ""),
            google_key=os.getenv("GOOGLE_AI_API_KEY", ""),
            deep_key=os.getenv("DEEP_KEY", ""),
            nvidia_key=os.getenv("NVIDIA_API_KEY", ""),
            tavily_key=os.getenv("TAVILY_API_KEY", ""),
            openai_key=os.getenv("OPENAI_API_KEY", ""),
            jina_key=os.getenv("JINA_API_KEY", ""),
            inka_key=os.getenv("INKAMAPS_API_KEY", ""),
            geoapify_key=os.getenv("GEOAPIFY_API_KEY", ""),
            football_key=os.getenv("FOOTBALL_DATA_API_KEY", ""),
            groq_key=os.getenv("GROQ_API_KEY", ""),
            sightengine_user=os.getenv("SIGHTENGINE_API_USER", ""),
            sightengine_secret=os.getenv("SIGHTENGINE_API_SECRET", ""),
            searxng_url=os.getenv("SEARXNG_URL", ""),
            log_webhook=os.getenv("LOG_WEBHOOK", ""),
            quota_messages=int(os.getenv("QUOTA_MESSAGES", "15")),
            quota_messages_basic=int(os.getenv("QUOTA_MESSAGES_BASIC", "25")),
            quota_messages_premium=int(os.getenv("QUOTA_MESSAGES_PREMIUM", "30")),
            quota_messages_ultra=int(os.getenv("QUOTA_MESSAGES_ULTRA", "60")),
            quota_uncensored=int(os.getenv("QUOTA_UNCENSORED", "10")),
            quota_uncensored_basic=int(os.getenv("QUOTA_UNCENSORED_BASIC", "15")),
            quota_uncensored_premium=int(os.getenv("QUOTA_UNCENSORED_PREMIUM", "25")),
            quota_uncensored_ultra=int(os.getenv("QUOTA_UNCENSORED_ULTRA", "45")),
            quota_images=int(os.getenv("QUOTA_IMAGES", "20")),
            quota_images_basic=int(os.getenv("QUOTA_IMAGES_BASIC", "35")),
            quota_images_premium=int(os.getenv("QUOTA_IMAGES_PREMIUM", "50")),
            quota_images_ultra=int(os.getenv("QUOTA_IMAGES_ULTRA", "100")),
            quota_videos=int(os.getenv("QUOTA_VIDEOS", "1")),
            quota_videos_basic=int(os.getenv("QUOTA_VIDEOS_BASIC", "4")),
            quota_videos_premium=int(os.getenv("QUOTA_VIDEOS_PREMIUM", "8")),
            quota_videos_ultra=int(os.getenv("QUOTA_VIDEOS_ULTRA", "15")),
            video_window_hours=int(os.getenv("VIDEO_WINDOW_HOURS", "48")),
            video_window_hours_basic=int(os.getenv("VIDEO_WINDOW_HOURS_BASIC", "168")),
            video_window_hours_premium=int(os.getenv("VIDEO_WINDOW_HOURS_PREMIUM", "168")),
            video_window_hours_ultra=int(os.getenv("VIDEO_WINDOW_HOURS_ULTRA", "168")),
            video_daily_global=int(os.getenv("VIDEO_DAILY_GLOBAL", "25")),
            quota_animate=int(os.getenv("QUOTA_ANIMATE", "2")),
            quota_animate_basic=int(os.getenv("QUOTA_ANIMATE_BASIC", "5")),
            quota_animate_premium=int(os.getenv("QUOTA_ANIMATE_PREMIUM", "8")),
            quota_animate_ultra=int(os.getenv("QUOTA_ANIMATE_ULTRA", "20")),
            animate_window_hours=int(os.getenv("ANIMATE_WINDOW_HOURS", "24")),
            animate_daily_global=int(os.getenv("ANIMATE_DAILY_GLOBAL", "60")),
            quota_audio=int(os.getenv("QUOTA_AUDIO", "8")),
            quota_audio_basic=int(os.getenv("QUOTA_AUDIO_BASIC", "18")),
            quota_audio_premium=int(os.getenv("QUOTA_AUDIO_PREMIUM", "30")),
            quota_audio_ultra=int(os.getenv("QUOTA_AUDIO_ULTRA", "60")),
            audio_max_seconds=int(os.getenv("AUDIO_MAX_SECONDS", "90")),
            audio_max_seconds_basic=int(os.getenv("AUDIO_MAX_SECONDS_BASIC", "180")),
            audio_max_seconds_premium=int(os.getenv("AUDIO_MAX_SECONDS_PREMIUM", "300")),
            audio_max_seconds_ultra=int(os.getenv("AUDIO_MAX_SECONDS_ULTRA", "300")),
            voice_window_hours=int(os.getenv("VOICE_WINDOW_HOURS", "168")),
            voice_daily_global_minutes=int(os.getenv("VOICE_DAILY_GLOBAL_MINUTES", "120")),
            voice_idle_timeout_seconds=int(os.getenv("VOICE_IDLE_TIMEOUT_SECONDS", "60")),
            voice_max_session_seconds=int(os.getenv("VOICE_MAX_SESSION_SECONDS", "600")),
            quota_voice_calls_freemium=int(os.getenv("QUOTA_VOICE_CALLS_FREEMIUM", "5")),
            quota_voice_calls_basic=int(os.getenv("QUOTA_VOICE_CALLS_BASIC", "15")),
            quota_voice_calls_premium=int(os.getenv("QUOTA_VOICE_CALLS_PREMIUM", "30")),
            quota_voice_calls_ultra=int(os.getenv("QUOTA_VOICE_CALLS_ULTRA", "60")),
            quota_tokens=int(os.getenv("QUOTA_TOKENS", "0")),
            quota_tokens_premium=int(os.getenv("QUOTA_TOKENS_PREMIUM", "0")),
            quota_hours=int(os.getenv("QUOTA_WINDOW_HOURS", "5")),
            memory_limit=int(os.getenv("MEMORY_LIMIT", "40")),
            memory_limit_basic=int(os.getenv("MEMORY_LIMIT_BASIC", "60")),
            memory_limit_premium=int(os.getenv("MEMORY_LIMIT_PREMIUM", "100")),
            memory_limit_ultra=int(os.getenv("MEMORY_LIMIT_ULTRA", "200")),
            dm_context_tokens=int(os.getenv("DM_CONTEXT_TOKENS", "32000")),
            dm_context_tokens_basic=int(os.getenv("DM_CONTEXT_TOKENS_BASIC", "128000")),
            dm_context_tokens_premium=int(os.getenv("DM_CONTEXT_TOKENS_PREMIUM", "500000")),
            dm_context_tokens_ultra=int(os.getenv("DM_CONTEXT_TOKENS_ULTRA", "500000")),
            max_alerts_basic=int(os.getenv("MAX_ALERTS_BASIC", "1")),
            max_alerts_premium=int(os.getenv("MAX_ALERTS_PREMIUM", "3")),
            max_alerts_ultra=int(os.getenv("MAX_ALERTS_ULTRA", "10")),
            nvidia_rpm=int(os.getenv("NVIDIA_RPM", "40")),
            nvidia_daily=int(os.getenv("NVIDIA_DAILY", "10000")),
            openrouter_rpm=int(os.getenv("OPENROUTER_RPM", "16")),
            openrouter_daily=int(os.getenv("OPENROUTER_DAILY", "850")),
            image_max_strikes=int(os.getenv("IMAGE_MAX_STRIKES", "3")),
            agent_enabled=os.getenv("AGENT_ENABLED", "1") == "1",
            agent_quota_basic=int(os.getenv("AGENT_QUOTA_BASIC", "5")),
            agent_quota=int(os.getenv("AGENT_QUOTA", "10")),
            agent_quota_ultra=int(os.getenv("AGENT_QUOTA_ULTRA", "25")),
            agent_days=int(os.getenv("AGENT_DAYS", "30")),
            github_token=os.getenv("GITHUB_TOKEN") or secret("~/.githubtoken"),
            answer_tokens=int(os.getenv("ANSWER_MAX_TOKENS", "2048")),
            searches_per_hour=int(os.getenv("SEARCHES_PER_HOUR", "10")),
            timezone=os.getenv("BOT_TIMEZONE", "Europe/Madrid"),
            guild_id=int(os.getenv("DISCORD_GUILD_ID", "0")),
            message_content=os.getenv("MESSAGE_CONTENT_INTENT", "0") == "1",
        )
