import asyncio
import json
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx

from .config import ROOT, Config

BASES = {
    "exp": "https://api.experientiallabs.ai/v1",
    "abl": "https://refuseless.com/v1",
    "or": "https://openrouter.ai/api/v1",
    "nv": "https://integrate.api.nvidia.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
}


@dataclass(frozen=True)
class Model:
    key: str
    provider: str
    id: str
    label: str
    input_price: Decimal
    output_price: Decimal
    tools: bool = False
    max_field: str = "max_tokens"
    reasoning: str | None = None
    reasoning_efforts: tuple[str, ...] = ()
    premium: bool = False
    restricted: bool = False
    stateless: bool = False
    uncensored: bool = False
    tone: str | None = None
    zero_cost: bool = False
    limits: str = "Sujeto a límites del proveedor."
    max_output: int = 16000
    temperature: float | None = None
    frequency_penalty: float | None = None
    reserve_input_price: Decimal = Decimal(0)
    reserve_output_price: Decimal = Decimal(0)
    intelligence_index: float | None = None
    token_speed: float | None = None
    conversation_score: float | None = None
    tag: str = ""
    hidden: bool = False
    expires_at: str = ""

    def is_expired(self, *, tz_name: str = "Europe/Madrid", today: str | None = None) -> bool:
        """True si el modelo promocional superó su fecha `expires_at` (`YYYY-MM-DD`, inclusive)."""
        exp = str(self.expires_at or "").strip()
        if not exp:
            return False
        if today is None:
            try:
                today = datetime.now(ZoneInfo(tz_name or "Europe/Madrid")).strftime("%Y-%m-%d")
            except Exception:
                today = time.strftime("%Y-%m-%d", time.gmtime())
        return str(today) > exp

    def display_name(self):
        return f"{self.label} {self.tag}".strip() if self.tag else self.label

    def price_label(self):
        if self.zero_cost:
            return "Gratis ($0 / 1M tok)"
        return f"${self.input_price:g} entrada / ${self.output_price:g} salida por 1M tok"


class Catalog:
    def __init__(self, config: Config, entries=None):
        self.config = config
        self.entries = (
            entries if entries is not None else tomllib.loads((ROOT / "models.toml").read_text())["model"]
        )
        self.models: dict[str, Model] = {}
        self.updated: dict[str, float] = {}
        self._last_refresh_ok: bool = True
        self.seed()

    def seed(self):
        """Modelos con precio fijado en models.toml: válidos aunque la API no responda."""
        for e in self.entries:
            provider = e.get("provider")
            if provider not in BASES or "input_price" not in e or "output_price" not in e:
                continue
            price_in = Decimal(str(e["input_price"]))
            price_out = Decimal(str(e["output_price"]))
            key = provider + "/" + e["id"]
            self.models[key] = Model(
                key,
                provider,
                e["id"],
                e["label"],
                price_in,
                price_out,
                tools=e.get("tools", False),
                max_field=e.get("max_field", "max_tokens"),
                reasoning=e.get("reasoning"),
                reasoning_efforts=tuple(e.get("reasoning_efforts") or ()),
                premium=e.get("owner_only", False),
                restricted=e.get("restricted", False),
                stateless=e.get("stateless", False),
                uncensored=e.get("uncensored", False),
                tone=e.get("tone"),
                zero_cost=price_in == 0 and price_out == 0,
                limits=e.get("limits", "Precio fijado en models.toml; sujeto a 429."),
                max_output=e.get("max_output", 16000),
                temperature=e.get("temperature"),
                frequency_penalty=e.get("frequency_penalty"),
                reserve_input_price=price_in,
                reserve_output_price=price_out,
                intelligence_index=e.get("intelligence_index"),
                token_speed=e.get("token_speed"),
                conversation_score=e.get("conversation_score"),
                tag=str(e.get("tag") or "").strip(),
                hidden=bool(e.get("hidden", False)),
                expires_at=str(e.get("expires_at") or "").strip(),
            )
            self.updated[provider] = time.time()

    def load_metadata(self, provider, payload, *, timestamp=None):
        if provider == "abl":
            return self._load_abl(payload, timestamp)
        if provider == "or":
            return self._load_openrouter(payload, timestamp)
        if provider != "exp":
            return
        meta = {m["id"]: m for m in payload.get("data", [])}
        self.models = {k: v for k, v in self.models.items() if v.provider != provider}
        for e in self.entries:
            if e["provider"] != provider:
                continue
            # Free variants (":free") are not listed by the provider; reuse the base metadata.
            free_variant = e["id"].endswith(":free")
            base_id = e["id"][:-5] if free_variant else e["id"]
            if base_id not in meta:
                continue
            m = meta[base_id]
            if (
                m.get("emits_images")
                or m.get("supports_image_generation")
                or m.get("supports_completions") is False
            ):
                continue
            p = m.get("pricing") or {}
            if any(
                p.get(k) is None
                for k in ("input_nano_usd_per_million_tokens", "output_nano_usd_per_million_tokens")
            ):
                continue  # Unknown prices cannot be safely reserved.
            try:
                raw_in = Decimal(str(p["input_nano_usd_per_million_tokens"]))
                raw_out = Decimal(str(p["output_nano_usd_per_million_tokens"]))
            except Exception:
                continue
            if not raw_in.is_finite() or not raw_out.is_finite() or raw_in < 0 or raw_out < 0:
                continue
            free = free_variant or not (
                p["input_nano_usd_per_million_tokens"] or p["output_nano_usd_per_million_tokens"]
            )
            key = provider + "/" + e["id"]
            efforts = m.get("supported_reasoning_efforts") or []
            effort = next((x for x in ("none", "minimal", "low", "medium") if x in efforts), None)
            limits = "Límite diario no publicado; sujeto a 429."
            if provider == "exp":
                limits = "Free: 240 req/min y 4M tok/min; topes hora/día no publicados por modelo."
            self.models[key] = Model(
                key,
                provider,
                e["id"],
                e["label"],
                Decimal(0) if free else Decimal(str(p["input_nano_usd_per_million_tokens"])) / 10**9,
                Decimal(0) if free else Decimal(str(p["output_nano_usd_per_million_tokens"])) / 10**9,
                tools=m.get("supports_tools", free),
                max_field=m.get("chat_max_tokens_field") or "max_tokens",
                reasoning=effort,
                reasoning_efforts=tuple(efforts),
                premium=e.get("owner_only", False),
                restricted=e.get("restricted", False),
                stateless=e.get("stateless", False),
                uncensored=e.get("uncensored", False),
                tone=e.get("tone"),
                zero_cost=free,
                limits=limits,
                max_output=m.get("maximum_output_tokens") or 16000,
                temperature=e.get("temperature"),
                frequency_penalty=e.get("frequency_penalty"),
                reserve_input_price=Decimal(0)
                if free
                else max(
                    Decimal(str(p["input_nano_usd_per_million_tokens"])),
                    Decimal(str((p.get("long_context") or {}).get("input_nano_usd_per_million_tokens") or 0)),
                )
                / 10**9,
                reserve_output_price=Decimal(0)
                if free
                else max(
                    Decimal(str(p["output_nano_usd_per_million_tokens"])),
                    Decimal(
                        str((p.get("long_context") or {}).get("output_nano_usd_per_million_tokens") or 0)
                    ),
                    Decimal(str(p.get("reasoning_nano_usd_per_million_tokens") or 0)),
                )
                / 10**9,
                intelligence_index=e.get("intelligence_index"),
                token_speed=e.get("token_speed"),
                conversation_score=e.get("conversation_score"),
                tag=str(e.get("tag") or "").strip(),
                hidden=bool(e.get("hidden", False)),
                expires_at=str(e.get("expires_at") or "").strip(),
            )
        self.updated[provider] = timestamp or time.time()

    def _load_abl(self, payload, timestamp=None):
        """Catálogo de refuseless: precios en USD por millón, no en nano-USD."""
        meta = {m["id"]: m for m in payload.get("data", [])}
        for e in self.entries:
            if e["provider"] != "abl":
                continue
            m = meta.get(e["id"])
            if not m:
                continue
            p = m.get("pricing") or {}
            if p.get("input_per_m") is None or p.get("output_per_m") is None:
                continue  # Sin precio publicado no se puede reservar con seguridad.
            try:
                price_in = Decimal(str(p["input_per_m"]))
                price_out = Decimal(str(p["output_per_m"]))
            except Exception:
                continue
            if not price_in.is_finite() or not price_out.is_finite() or price_in < 0 or price_out < 0:
                continue
            efforts = m.get("reasoning_efforts") or []
            cfg_reasoning = e.get("reasoning")
            reasoning = (
                cfg_reasoning
                if cfg_reasoning and (not efforts or cfg_reasoning in efforts)
                else ("off" if "off" in efforts else None)
            )
            key = "abl/" + e["id"]
            self.models[key] = Model(
                key,
                "abl",
                e["id"],
                e["label"],
                price_in,
                price_out,
                tools=e.get("tools", True),
                max_field="max_tokens",
                reasoning=reasoning,
                reasoning_efforts=tuple(efforts or e.get("reasoning_efforts") or ()),
                premium=e.get("owner_only", False),
                restricted=e.get("restricted", False),
                stateless=e.get("stateless", False),
                uncensored=e.get("uncensored", bool(m.get("abliterated"))),
                tone=e.get("tone"),
                zero_cost=(price_in == 0 and price_out == 0),
                limits=e.get("limits", "Contexto 1M."),
                max_output=e.get("max_output", 16000),
                temperature=e.get("temperature"),
                frequency_penalty=e.get("frequency_penalty"),
                reserve_input_price=price_in,
                reserve_output_price=price_out,
                intelligence_index=e.get("intelligence_index"),
                token_speed=e.get("token_speed"),
                conversation_score=e.get("conversation_score"),
                tag=str(e.get("tag") or "").strip(),
                hidden=bool(e.get("hidden", False)),
                expires_at=str(e.get("expires_at") or "").strip(),
            )
        self.updated["abl"] = timestamp or time.time()

    def _load_openrouter(self, payload, timestamp=None):
        """Catálogo de OpenRouter: actualiza metadatos conservando los precios gratis y etiquetas."""
        meta = {m["id"]: m for m in payload.get("data", []) if isinstance(m, dict) and "id" in m}
        for e in self.entries:
            if e["provider"] != "or":
                continue
            m = meta.get(e["id"])
            if not m:
                continue
            p = m.get("pricing") or {}
            try:
                price_in = Decimal(str(p.get("prompt", "0"))) * Decimal(1000000)
                price_out = Decimal(str(p.get("completion", "0"))) * Decimal(1000000)
                if not price_in.is_finite() or not price_out.is_finite() or price_in < 0 or price_out < 0:
                    raise ValueError("negative_or_nonfinite_price")
            except Exception:
                price_in = Decimal(str(e.get("input_price", 0)))
                price_out = Decimal(str(e.get("output_price", 0)))
            free = price_in == 0 and price_out == 0
            key = "or/" + e["id"]
            self.models[key] = Model(
                key,
                "or",
                e["id"],
                e["label"],
                Decimal(0) if free else price_in,
                Decimal(0) if free else price_out,
                tools=e.get("tools", True),
                max_field="max_tokens",
                reasoning=e.get("reasoning"),
                reasoning_efforts=tuple(e.get("reasoning_efforts") or ()),
                premium=e.get("owner_only", False),
                restricted=e.get("restricted", False),
                stateless=e.get("stateless", False),
                uncensored=e.get("uncensored", False),
                tone=e.get("tone"),
                zero_cost=free,
                limits=e.get("limits", "Gratis vía OpenRouter."),
                max_output=e.get("max_output", 8000),
                temperature=e.get("temperature"),
                frequency_penalty=e.get("frequency_penalty"),
                reserve_input_price=Decimal(0) if free else price_in,
                reserve_output_price=Decimal(0) if free else price_out,
                intelligence_index=e.get("intelligence_index"),
                token_speed=e.get("token_speed"),
                conversation_score=e.get("conversation_score"),
                tag=str(e.get("tag") or "").strip(),
                hidden=bool(e.get("hidden", False)),
                expires_at=str(e.get("expires_at") or "").strip(),
            )
        self.updated["or"] = timestamp or time.time()

    async def refresh(self, client=None):
        own = client is None
        client = client or httpx.AsyncClient(timeout=25, trust_env=False)
        all_ok = True
        try:
            for provider, key in [
                ("exp", self.config.exp_key),
                ("abl", self.config.abl_key),
                ("or", self.config.openrouter_key),
            ]:
                if not key:
                    continue
                cache = self.config.data_dir / f"{provider}-models.json"
                try:
                    headers = {"User-Agent": "exp-discord-bot/0.1"}
                    headers["Authorization"] = "Bearer " + key
                    r = await client.get(BASES[provider] + "/models", headers=headers)
                    r.raise_for_status()
                    payload = r.json()
                    self.load_metadata(provider, payload)
                    try:
                        cache.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                        cache.write_text(json.dumps({"ts": time.time(), "payload": payload}))
                    except OSError:
                        pass
                except (httpx.HTTPError, ValueError, OSError):
                    all_ok = False
                    if provider in self.updated:
                        continue
                    if cache.is_file():
                        try:
                            saved = json.loads(cache.read_text())
                            # Paid catalog may only use a recent cache. Free IDs are still explicit.
                            if time.time() - saved["ts"] < 21600:
                                self.load_metadata(provider, saved["payload"], timestamp=saved["ts"])
                        except (ValueError, KeyError, OSError):
                            pass
        finally:
            if own:
                await client.aclose()
        self._last_refresh_ok = all_ok
        return all_ok

    async def refresh_loop(self):
        delay = 14400 if self._last_refresh_ok else 300
        while True:
            await asyncio.sleep(delay)
            ok = await self.refresh()
            delay = 14400 if ok else 300

    def _active(self, model: Model | None) -> bool:
        return bool(model is not None and not model.is_expired(tz_name=self.config.timezone))

    def get(self, key, *, include_expired: bool = False):
        m = self.models.get(key)
        if m is None:
            return None
        if not include_expired and m.is_expired(tz_name=self.config.timezone):
            return None
        return m

    def default(self):
        if self.config.only_model:
            forced = self.models.get(self.config.only_model)
            if forced and not forced.hidden and self._active(forced):
                return forced
        configured = self.models.get(self.config.default_model)
        if configured and not configured.hidden and self._active(configured):
            return configured
        fallback_default = self.models.get("exp/gpt-6-luna")
        if fallback_default and not fallback_default.hidden and self._active(fallback_default):
            return fallback_default
        return next((m for m in self.models.values() if not m.hidden and self._active(m)), None)

    def allowed(self, premium=False):
        models = [
            m
            for m in self.models.values()
            if not m.hidden and self._active(m) and (not m.premium or premium)
        ]
        if self.config.only_model:
            only = [m for m in models if m.key == self.config.only_model]
            if only:
                return only
        return models

    def group(self, model):
        """Modelos que comparten cuota: mismos mensajes con censura o sin censura (sin modelos ocultos)."""
        return tuple(
            m.key
            for m in self.models.values()
            if (not m.hidden or m.key == model.key) and m.uncensored == model.uncensored
        )

    def fallbacks(self, model):
        """Fallback: Muse Ember 1.1 -> DeepSeek V4.1 Flash -> Nemotron 3.5 Super 120B -> Gemini 3.5 Flash."""
        out = []
        if model.key == "or/meta/muse-ember-1.1" and self.config.abl_key:
            ds_fb = self.get("abl/deepseek-v4.1-flash-1214")
            if ds_fb and ds_fb.key != model.key:
                out.append(ds_fb)
        if self.config.nvidia_key and model.provider != "nv":
            nv_fb = self.get("nv/nvidia/nemotron-3.5-super-vl-120b-a12b")
            if nv_fb and nv_fb.key != model.key:
                out.append(nv_fb)
        if self.config.google_key and model.provider != "google":
            g_fb = self.get("google/gemini-3.5-flash")
            if g_fb and g_fb.key != model.key:
                out.append(g_fb)
        return out

    def fresh(self, model):
        return time.time() - self.updated.get(model.provider, 0) < 21600
