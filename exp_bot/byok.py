"""Sistema BYOK (Bring Your Own Key) cifrado con AES-256-GCM + modo opcional solo en RAM.

Seguridad y UX aplicada:
- Clave maestra aislada fuera de SQLite (`BYOK_MASTER_KEY` en `.env` o `data/.byok.key` con `0600`).
- Derivación de subclave por usuario y proveedor mediante `HKDF-SHA256` con sal aleatoria de 128 bits.
- Cifrado autenticado `AES-256-GCM` (nonce de 96 bits + AAD vinculado a `user_id:provider`).
- Modo «Solo en RAM» (zero-persistence): nunca toca SQLite ni el disco; cifrado en memoria con una
  clave efímera por proceso y purgado al reiniciar o al eliminar la clave.
- Entrada exclusiva por Modal en respuestas 100 % efímeras (nunca en argumentos slash ni canales públicos).
- Selección flexible de cualquier modelo del proveedor:
  1) Botón «Cambiar modelo» en `/byok panel` (sin volver a pegar la API key),
  2) `/byok modelo` con autocompletado en vivo contra `GET /models` de su propia API key (caché RAM 10 min),
  3) Desplegable rápido de los últimos 5 modelos usados en BYOK.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import discord
import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from discord import app_commands

from . import icons as icon_mod
from .models import Model
from .present import ACCENT, card

log = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
RECENT_MODELS_LIMIT = 5
MODELS_CACHE_TTL = 600  # 10 minutos en RAM por (user_id, provider)


@dataclass(frozen=True)
class BYOKProviderSpec:
    code: str
    label: str
    base_url: str
    default_model: str
    key_placeholder: str
    models_path: str = "/models"


BYOK_PROVIDERS: dict[str, BYOKProviderSpec] = {
    "or": BYOKProviderSpec(
        code="or",
        label="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4o-mini",
        key_placeholder="sk-or-v1-...",
    ),
    "openai": BYOKProviderSpec(
        code="openai",
        label="OpenAI",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        key_placeholder="sk-proj-...",
    ),
    "google": BYOKProviderSpec(
        code="google",
        label="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        key_placeholder="AIza...",
    ),
    "groq": BYOKProviderSpec(
        code="groq",
        label="Groq",
        base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
        key_placeholder="gsk_...",
    ),
    "nv": BYOKProviderSpec(
        code="nv",
        label="NVIDIA NIM",
        base_url="https://integrate.api.nvidia.com/v1",
        default_model="nvidia/nemotron-3-super-120b-a12b",
        key_placeholder="nvapi-...",
    ),
    "abl": BYOKProviderSpec(
        code="abl",
        label="Refuseless",
        base_url="https://refuseless.com/v1",
        default_model="deepseek-v4.1-flash-1214",
        key_placeholder="sk-...",
    ),
}


@dataclass(frozen=True)
class BYOKCredentials:
    user_id: int
    provider: str
    provider_label: str
    model_id: str
    api_key: str
    key_hint: str
    storage_mode: str  # "ram" | "encrypted"
    enabled: bool


@dataclass(frozen=True)
class BYOKStatus:
    configured: bool
    provider: str = ""
    provider_label: str = ""
    model_id: str = ""
    key_hint: str = ""
    storage_mode: str = ""  # "ram" | "encrypted"
    enabled: bool = False
    recent_models: tuple[str, ...] = ()
    updated_at: int = 0


def mask_key(api_key: str) -> str:
    raw = str(api_key or "").strip()
    if len(raw) <= 8:
        return "••••"
    return f"{raw[:4]}…{raw[-4:]}"


def scrub_secret(text: str, secret_val: str | None) -> str:
    out = str(text or "")
    sec = str(secret_val or "").strip()
    if sec and len(sec) >= 6 and sec in out:
        out = out.replace(sec, "[REDACTED]")
    return out


def _parse_recent_models(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else []
        except ValueError:
            items = []
    else:
        items = []
    out: list[str] = []
    for x in items:
        s = str(x or "").strip()[:160]
        if s and s not in out:
            out.append(s)
        if len(out) >= RECENT_MODELS_LIMIT:
            break
    return out


def _push_recent_model(existing: list[str], model_id: str) -> list[str]:
    clean = str(model_id or "").strip()[:160]
    if not clean:
        return list(existing[:RECENT_MODELS_LIMIT])
    merged = [clean] + [m for m in existing if m != clean]
    return merged[:RECENT_MODELS_LIMIT]


def _derive_subkey(master_key: bytes, *, salt: bytes, user_id: int, provider: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=f"null-byok-v1:{int(user_id)}:{str(provider).strip().lower()}".encode("utf-8"),
    )
    return hkdf.derive(master_key)


def encrypt_api_key(master_key: bytes, *, user_id: int, provider: str, api_key: str) -> str:
    """Cifra una API key con HKDF-SHA256 + AES-256-GCM y AAD vinculado al usuario/proveedor."""
    clean = str(api_key or "").strip()
    if not clean:
        raise ValueError("API key vacía.")
    prov = str(provider or "").strip().lower()
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    subkey = _derive_subkey(master_key, salt=salt, user_id=user_id, provider=prov)
    aad = f"v1:{int(user_id)}:{prov}".encode("utf-8")
    ct = AESGCM(subkey).encrypt(nonce, clean.encode("utf-8"), aad)
    return (
        "v1$"
        + base64.urlsafe_b64encode(salt).decode("ascii")
        + "$"
        + base64.urlsafe_b64encode(nonce).decode("ascii")
        + "$"
        + base64.urlsafe_b64encode(ct).decode("ascii")
    )


def decrypt_api_key(master_key: bytes, *, user_id: int, provider: str, blob: str) -> str:
    """Descifra y autentica una API key cifrada con `encrypt_api_key`."""
    parts = str(blob or "").split("$")
    if len(parts) != 4 or parts[0] != "v1":
        raise ValueError("Formato de clave cifrada inválido.")
    prov = str(provider or "").strip().lower()
    salt = base64.urlsafe_b64decode(parts[1].encode("ascii"))
    nonce = base64.urlsafe_b64decode(parts[2].encode("ascii"))
    ct = base64.urlsafe_b64decode(parts[3].encode("ascii"))
    subkey = _derive_subkey(master_key, salt=salt, user_id=user_id, provider=prov)
    aad = f"v1:{int(user_id)}:{prov}".encode("utf-8")
    try:
        raw = AESGCM(subkey).decrypt(nonce, ct, aad)
    except InvalidTag as exc:
        raise ValueError("Fallo de autenticación al descifrar la clave BYOK.") from exc
    return raw.decode("utf-8")


def _load_or_create_master_key(data_dir: Path | None) -> bytes:
    env_raw = str(os.environ.get("BYOK_MASTER_KEY", "") or "").strip()
    if env_raw:
        try:
            decoded = base64.urlsafe_b64decode(env_raw.encode("ascii"))
            if len(decoded) >= 32:
                return decoded[:32]
        except Exception:
            pass
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"null-byok-env-master-v1",
            info=b"master-key",
        )
        return hkdf.derive(env_raw.encode("utf-8"))

    if data_dir is not None:
        key_path = Path(data_dir) / ".byok.key"
        key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if key_path.is_file():
            raw = key_path.read_text(encoding="utf-8").strip()
            try:
                decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
                if len(decoded) >= 32:
                    return decoded[:32]
            except Exception:
                pass
        fresh = secrets.token_bytes(32)
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, base64.urlsafe_b64encode(fresh))
        finally:
            os.close(fd)
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
        return fresh

    return secrets.token_bytes(32)


def _extract_models_from_payload(payload: dict) -> list[tuple[str, str]]:
    """Extrae lista deduplicada `[(model_id, display_name), ...]` de respuestas `/models`."""
    raw_list = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        raw_list = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("name") or "").strip()
        if mid.startswith("models/"):
            mid = mid[len("models/") :]
        if not mid or len(mid) > 160 or mid in seen:
            continue
        seen.add(mid)
        label = str(item.get("name") or item.get("displayName") or mid).strip()
        if label.startswith("models/"):
            label = label[len("models/") :]
        out.append((mid, label[:100]))
    return out


class BYOKVault:
    """Bóveda cifrada BYOK: soporta modo solo-RAM (zero-persistence) y cifrado AES-256-GCM en disco."""

    def __init__(self, store, *, data_dir: Path | None = None, master_key: bytes | None = None):
        self.store = store
        self._disk_key = master_key if master_key is not None else _load_or_create_master_key(data_dir)
        # Clave efímera por proceso para cifrar también las entradas "solo en RAM"
        self._ram_key = secrets.token_bytes(32)
        self._ram_entries: dict[int, dict] = {}
        # Caché en RAM de modelos descubiertos vía GET /models: (uid, provider) -> (ts, [(id, label), ...])
        self._models_cache: dict[tuple[int, str], tuple[float, list[tuple[str, str]]]] = {}

    def invalidate_models_cache(self, user_id: int) -> None:
        uid = int(user_id or 0)
        for k in [k for k in self._models_cache if k[0] == uid]:
            self._models_cache.pop(k, None)

    def set_key(
        self,
        user_id: int,
        *,
        provider: str,
        api_key: str,
        model_id: str = "",
        storage_mode: str = "ram",
        enabled: bool = True,
    ) -> BYOKStatus:
        uid = int(user_id)
        prov = str(provider or "").strip().lower()
        if prov not in BYOK_PROVIDERS:
            raise ValueError("Proveedor BYOK no soportado.")
        clean_key = str(api_key or "").strip()
        if len(clean_key) < 8 or any(ch.isspace() for ch in clean_key):
            raise ValueError("La API key parece inválida (demasiado corta o con espacios).")
        spec = BYOK_PROVIDERS[prov]
        clean_model = str(model_id or "").strip()[:160] or spec.default_model
        mode = (
            "encrypted"
            if str(storage_mode or "").strip().lower()
            in ("encrypted", "cifrado", "disk", "disco", "persistente")
            else "ram"
        )
        hint = mask_key(clean_key)
        now = int(time.time())

        prev = self.status(uid)
        prev_recent = list(prev.recent_models) if (prev.configured and prev.provider == prov) else []
        recent = _push_recent_model(prev_recent, clean_model)
        self.invalidate_models_cache(uid)

        if mode == "ram":
            # Garantiza que no quede rastro en SQLite si antes usaba modo persistente
            self.store.byok_delete(uid)
            blob = encrypt_api_key(self._ram_key, user_id=uid, provider=prov, api_key=clean_key)
            self._ram_entries[uid] = {
                "user_id": uid,
                "provider": prov,
                "model_id": clean_model,
                "key_ciphertext": blob,
                "key_hint": hint,
                "enabled": 1 if enabled else 0,
                "recent_models": recent,
                "updated_at": now,
            }
        else:
            self._ram_entries.pop(uid, None)
            blob = encrypt_api_key(self._disk_key, user_id=uid, provider=prov, api_key=clean_key)
            self.store.byok_upsert(
                uid,
                provider=prov,
                model_id=clean_model,
                key_ciphertext=blob,
                key_hint=hint,
                enabled=enabled,
                recent_models=json.dumps(recent, ensure_ascii=False),
            )
        return self.status(uid)

    def set_model(self, user_id: int, model_id: str) -> BYOKStatus:
        """Cambia el modelo activo BYOK sin volver a pedir la API key y actualiza últimos 5 recientes."""
        uid = int(user_id)
        clean_model = str(model_id or "").strip()[:160]
        if not clean_model or any(ch.isspace() for ch in clean_model):
            raise ValueError("Indica un ID de modelo válido (sin espacios).")
        if uid in self._ram_entries:
            entry = self._ram_entries[uid]
            recent = _push_recent_model(_parse_recent_models(entry.get("recent_models")), clean_model)
            entry["model_id"] = clean_model
            entry["recent_models"] = recent
            entry["updated_at"] = int(time.time())
            return self.status(uid)
        row = self.store.byok_get(uid)
        if not row:
            raise ValueError("Primero configura una clave en `/byok panel`.")
        recent = _push_recent_model(_parse_recent_models(row.get("recent_models")), clean_model)
        self.store.byok_set_model(
            uid,
            clean_model,
            recent_models=json.dumps(recent, ensure_ascii=False),
        )
        return self.status(uid)

    def status(self, user_id: int) -> BYOKStatus:
        uid = int(user_id or 0)
        if uid <= 0:
            return BYOKStatus(configured=False)
        ram = self._ram_entries.get(uid)
        if ram:
            spec = BYOK_PROVIDERS.get(ram["provider"])
            recent = _push_recent_model(_parse_recent_models(ram.get("recent_models")), ram["model_id"])
            return BYOKStatus(
                configured=True,
                provider=ram["provider"],
                provider_label=spec.label if spec else ram["provider"],
                model_id=ram["model_id"],
                key_hint=ram["key_hint"],
                storage_mode="ram",
                enabled=bool(ram["enabled"]),
                recent_models=tuple(recent),
                updated_at=int(ram.get("updated_at") or 0),
            )
        row = self.store.byok_get(uid)
        if row:
            spec = BYOK_PROVIDERS.get(row["provider"])
            recent = _push_recent_model(_parse_recent_models(row.get("recent_models")), row["model_id"])
            return BYOKStatus(
                configured=True,
                provider=row["provider"],
                provider_label=spec.label if spec else row["provider"],
                model_id=row["model_id"],
                key_hint=row["key_hint"],
                storage_mode="encrypted",
                enabled=bool(row["enabled"]),
                recent_models=tuple(recent),
                updated_at=int(row.get("updated_at") or 0),
            )
        return BYOKStatus(configured=False)

    def toggle_enabled(self, user_id: int) -> BYOKStatus:
        uid = int(user_id)
        if uid in self._ram_entries:
            cur = bool(self._ram_entries[uid]["enabled"])
            self._ram_entries[uid]["enabled"] = 0 if cur else 1
            self._ram_entries[uid]["updated_at"] = int(time.time())
            return self.status(uid)
        row = self.store.byok_get(uid)
        if row:
            self.store.byok_set_enabled(uid, not bool(row["enabled"]))
        return self.status(uid)

    def delete_key(self, user_id: int) -> bool:
        uid = int(user_id)
        self.invalidate_models_cache(uid)
        removed_ram = self._ram_entries.pop(uid, None) is not None
        removed_db = self.store.byok_delete(uid)
        return removed_ram or removed_db

    def get_credentials(self, user_id: int, *, active_only: bool = True) -> BYOKCredentials | None:
        uid = int(user_id or 0)
        if uid <= 0:
            return None
        ram = self._ram_entries.get(uid)
        if ram:
            if active_only and not ram.get("enabled"):
                return None
            prov = ram["provider"]
            spec = BYOK_PROVIDERS.get(prov)
            if spec is None:
                return None
            try:
                api_key = decrypt_api_key(
                    self._ram_key, user_id=uid, provider=prov, blob=ram["key_ciphertext"]
                )
            except Exception:
                return None
            return BYOKCredentials(
                user_id=uid,
                provider=prov,
                provider_label=spec.label,
                model_id=ram["model_id"] or spec.default_model,
                api_key=api_key,
                key_hint=ram["key_hint"],
                storage_mode="ram",
                enabled=bool(ram["enabled"]),
            )
        row = self.store.byok_get(uid)
        if not row:
            return None
        if active_only and not row.get("enabled"):
            return None
        prov = row["provider"]
        spec = BYOK_PROVIDERS.get(prov)
        if spec is None:
            return None
        try:
            api_key = decrypt_api_key(
                self._disk_key, user_id=uid, provider=prov, blob=row["key_ciphertext"]
            )
        except Exception:
            log.warning("byok_decrypt_failed user=%s provider=%s", uid, prov)
            return None
        return BYOKCredentials(
            user_id=uid,
            provider=prov,
            provider_label=spec.label,
            model_id=row["model_id"] or spec.default_model,
            api_key=api_key,
            key_hint=row["key_hint"],
            storage_mode="encrypted",
            enabled=bool(row["enabled"]),
        )

    async def fetch_provider_models(
        self,
        user_id: int,
        *,
        force: bool = False,
        timeout: float = 3.5,
    ) -> list[tuple[str, str]]:
        """Consulta y cachea en RAM (10 min) los modelos disponibles en `GET /models` de su API key."""
        creds = self.get_credentials(user_id, active_only=False)
        if creds is None:
            return []
        cache_key = (int(user_id), creds.provider)
        now = time.monotonic()
        if not force and cache_key in self._models_cache:
            ts, cached = self._models_cache[cache_key]
            if (now - ts) < MODELS_CACHE_TTL:
                return cached
        spec = BYOK_PROVIDERS.get(creds.provider)
        if spec is None:
            return []
        headers = {
            "Authorization": f"Bearer {creds.api_key}",
            "User-Agent": "Null-BYOK/1.0",
        }
        if creds.provider == "or":
            headers["HTTP-Referer"] = "https://github.com/null"
            headers["X-Title"] = "Null"
        url = spec.base_url.rstrip("/") + spec.models_path
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(url, headers=headers)
            if 200 <= resp.status_code < 300:
                models = _extract_models_from_payload(resp.json())
                self._models_cache[cache_key] = (now, models)
                return models
        except Exception:
            pass
        # Si ya había caché expirada, devuélvela como respaldo para no bloquear el autocomplete
        if cache_key in self._models_cache:
            return self._models_cache[cache_key][1]
        return []

    def build_model(self, creds: BYOKCredentials) -> Model:
        """Construye un `Model` de runtime compatible con `LLMClient` usando la clave del usuario."""
        max_field = "max_completion_tokens" if creds.provider == "openai" else "max_tokens"
        return Model(
            key=f"{creds.provider}/{creds.model_id}",
            provider=creds.provider,
            id=creds.model_id,
            label=f"{creds.model_id} (BYOK)",
            input_price=Decimal(0),
            output_price=Decimal(0),
            tools=True,
            max_field=max_field,
            zero_cost=True,
            limits=f"BYOK ({creds.provider_label})",
            max_output=16000,
        )


async def test_provider_key(creds: BYOKCredentials, *, vault: BYOKVault | None = None) -> tuple[bool, str]:
    """Comprueba la validez de la API key consultando `/models` (sin gastar tokens ni loguear la clave)."""
    spec = BYOK_PROVIDERS.get(creds.provider)
    if spec is None:
        return False, "Proveedor BYOK no soportado."
    headers = {
        "Authorization": f"Bearer {creds.api_key}",
        "User-Agent": "Null-BYOK/1.0",
    }
    if creds.provider == "or":
        headers["HTTP-Referer"] = "https://github.com/null"
        headers["X-Title"] = "Null"
    url = spec.base_url.rstrip("/") + spec.models_path
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            resp = await client.get(url, headers=headers)
        if 200 <= resp.status_code < 300:
            count = 0
            try:
                models = _extract_models_from_payload(resp.json())
                count = len(models)
                if vault is not None and models:
                    vault._models_cache[(creds.user_id, creds.provider)] = (time.monotonic(), models)
            except Exception:
                pass
            if count > 0:
                return True, f"Conexión verificada con **{spec.label}** (HTTP {resp.status_code} · {count} modelos disponibles)."
            return True, f"Conexión verificada con **{spec.label}** (HTTP {resp.status_code})."
        if resp.status_code in (401, 403):
            return False, f"**{spec.label}** rechazó la clave (HTTP {resp.status_code}). Comprueba que sea válida."
        if resp.status_code == 402:
            return False, f"Tu cuenta de **{spec.label}** no tiene créditos activos (HTTP 402)."
        return False, f"**{spec.label}** respondió con HTTP {resp.status_code}."
    except httpx.TimeoutException:
        return False, f"Tiempo de espera agotado al conectar con **{spec.label}**."
    except Exception:
        return False, f"No se pudo conectar con **{spec.label}** en este momento."


def filter_autocomplete_models(
    query: str,
    *,
    recent: tuple[str, ...],
    live_models: list[tuple[str, str]],
    default_model: str = "",
    limit: int = 25,
) -> list[app_commands.Choice[str]]:
    """Filtra y ordena hasta 25 opciones de autocompletado (recientes -> prefijo -> subcadena -> ID libre)."""
    q = str(query or "").strip()
    q_low = q.lower()
    choices: list[app_commands.Choice[str]] = []
    seen: set[str] = set()

    def _add(mid: str, label: str) -> None:
        if len(choices) >= limit or not mid or len(mid) > 100 or mid in seen:
            return
        seen.add(mid)
        choices.append(app_commands.Choice(name=label[:100], value=mid))

    # 1. Modelos recientes del usuario primero
    for m in recent:
        if not q_low or q_low in m.lower():
            _add(m, f"★ {m}")

    # 2. Modelos en vivo del proveedor (primero los que empiezan por query, luego los que la contienen)
    if live_models:
        starts: list[tuple[str, str]] = []
        contains: list[tuple[str, str]] = []
        for mid, lbl in live_models:
            if mid in seen or len(mid) > 100:
                continue
            m_low = mid.lower()
            l_low = lbl.lower()
            if not q_low:
                contains.append((mid, lbl))
            elif m_low.startswith(q_low) or l_low.startswith(q_low):
                starts.append((mid, lbl))
            elif q_low in m_low or q_low in l_low:
                contains.append((mid, lbl))
        for mid, lbl in starts + contains:
            display = mid if (lbl.lower() == mid.lower() or not lbl) else f"{mid} · {lbl}"
            _add(mid, display)
            if len(choices) >= limit:
                break

    # 3. Modelo por defecto del proveedor si aplica
    if default_model and (not q_low or q_low in default_model.lower()):
        _add(default_model, default_model)

    # 4. Siempre permitir cualquier ID exacto escrito manualmente por el usuario
    if q and not any(ch.isspace() for ch in q) and len(q) <= 100 and q not in seen:
        if len(choices) >= limit:
            choices[-1] = app_commands.Choice(name=q[:100], value=q)
        else:
            _add(q, q)

    return choices


def _byok_panel_embed(st: BYOKStatus, *, notice: str | None = None, icons: dict | None = None) -> discord.Embed:
    if st.configured:
        state_txt = "Activo" if st.enabled else "Pausado"
        mode_txt = (
            "Solo en RAM (no se guarda en disco; se borra al reiniciar)"
            if st.storage_mode == "ram"
            else "Cifrado AES-256-GCM en disco (clave maestra aislada de la BD)"
        )
        p_emo = icon_mod.provider_emoji(st.provider, icons or {})
        m_emo = (icons or {}).get(icon_mod.family(st.model_id, provider=st.provider))
        prov_str = f"{p_emo} {st.provider_label}" if p_emo else st.provider_label
        mod_str = f"{m_emo} `{st.model_id}`" if m_emo else f"`{st.model_id}`"
        lines = [
            f"**Estado:** {state_txt}",
            f"**Proveedor:** {prov_str}",
            f"**Modelo:** {mod_str}",
            f"**Clave:** `{st.key_hint}`",
            f"**Almacenamiento:** {mode_txt}",
            "",
            "Usa **Cambiar modelo**, el desplegable de recientes o `/byok modelo` (con autocompletado en vivo de tu proveedor) para elegir cualquier modelo.",
        ]
    else:
        lines = [
            "**Estado:** Sin configurar",
            "",
            "Con **BYOK (Bring Your Own Key)** puedes usar tu propia API key de **OpenRouter, OpenAI, Google Gemini, Groq, NVIDIA NIM o Refuseless** sin consumir la cuota de Null.",
            "",
            "**Seguridad y transparencia:**",
            "• La clave se introduce solo por **formulario privado (Modal)** en respuesta efímera; nunca la escribas en un canal.",
            "• **Modo Solo RAM (por defecto):** nunca se escribe en disco ni en SQLite; se mantiene cifrada en memoria y se borra al reiniciar o al eliminarla.",
            "• **Modo Cifrado:** cifrada con **HKDF-SHA256 + AES-256-GCM** usando una clave maestra aislada de la base de datos.",
            "• Nunca se registra en logs, webhooks ni mensajes de error.",
        ]
    if notice:
        lines.insert(0, f"{notice}\n")
    return card(
        "BYOK · Tu propia API Key",
        "\n".join(lines),
        color=ACCENT,
        footer="Solo tú puedes ver este panel · AES-256-GCM / Solo RAM",
    )


class _BYOKModal(discord.ui.Modal, title="Configurar clave BYOK"):
    def __init__(self, vault: BYOKVault, *, user_id: int, provider: str, current: BYOKStatus, view: "BYOKPanelView"):
        super().__init__()
        self._vault = vault
        self._user_id = int(user_id)
        self._provider = provider if provider in BYOK_PROVIDERS else "or"
        self._view = view
        spec = BYOK_PROVIDERS[self._provider]

        self.api_key_input = discord.ui.TextInput(
            label=f"API Key de {spec.label}",
            placeholder=spec.key_placeholder,
            required=True,
            min_length=8,
            max_length=256,
            style=discord.TextStyle.short,
        )
        self.model_input = discord.ui.TextInput(
            label="Modelo (opcional)",
            placeholder=spec.default_model,
            default=current.model_id if (current.configured and current.provider == self._provider) else "",
            required=False,
            max_length=160,
            style=discord.TextStyle.short,
        )
        self.mode_input = discord.ui.TextInput(
            label="Modo de guardado: ram o cifrado",
            placeholder="ram (recomendado, no toca disco) o cifrado (AES-256-GCM)",
            default=(current.storage_mode if current.configured else "ram"),
            required=False,
            max_length=20,
            style=discord.TextStyle.short,
        )
        self.add_item(self.api_key_input)
        self.add_item(self.model_input)
        self.add_item(self.mode_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_mode = str(self.mode_input.value or "ram").strip().lower()
        mode = "encrypted" if raw_mode in ("cifrado", "encrypted", "disk", "disco", "persistente") else "ram"
        try:
            st = self._vault.set_key(
                self._user_id,
                provider=self._provider,
                api_key=self.api_key_input.value,
                model_id=self.model_input.value,
                storage_mode=mode,
                enabled=True,
            )
        except ValueError as exc:
            await interaction.response.send_message(
                str(exc),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        self._view.selected_provider = st.provider
        self._view.refresh(st)
        notice = (
            "Clave guardada solo en memoria RAM (cifrada; no se escribió en disco)."
            if st.storage_mode == "ram"
            else "Clave guardada con cifrado autenticado AES-256-GCM."
        )
        await interaction.response.edit_message(
            embed=_byok_panel_embed(st, notice=notice, icons=self._view._icons),
            view=self._view,
            allowed_mentions=NO_MENTIONS,
        )


class _BYOKModelModal(discord.ui.Modal, title="Cambiar modelo BYOK"):
    """Modal rápido solo para cambiar el ID de modelo sin volver a introducir la API key."""

    def __init__(self, vault: BYOKVault, *, user_id: int, current: BYOKStatus, view: "BYOKPanelView"):
        super().__init__()
        self._vault = vault
        self._user_id = int(user_id)
        self._view = view
        spec = BYOK_PROVIDERS.get(current.provider)
        placeholder = spec.default_model if spec else "openai/gpt-4o-mini"

        self.model_input = discord.ui.TextInput(
            label="ID exacto del modelo",
            placeholder=placeholder,
            default=current.model_id or "",
            required=True,
            min_length=2,
            max_length=160,
            style=discord.TextStyle.short,
        )
        self.add_item(self.model_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            st = self._vault.set_model(self._user_id, self.model_input.value)
        except ValueError as exc:
            await interaction.response.send_message(
                str(exc),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        self._view.refresh(st)
        await interaction.response.edit_message(
            embed=_byok_panel_embed(st, notice=f"Modelo BYOK cambiado a `{st.model_id}`.", icons=self._view._icons),
            view=self._view,
            allowed_mentions=NO_MENTIONS,
        )


class BYOKPanelView(discord.ui.View):
    def __init__(
        self,
        vault: BYOKVault,
        user_id: int,
        *,
        selected_provider: str | None = None,
        icons: dict | None = None,
    ):
        super().__init__(timeout=300.0)
        self._vault = vault
        self._user_id = int(user_id)
        self._icons = icons or {}
        st = vault.status(self._user_id)
        self.selected_provider = (
            selected_provider
            if selected_provider in BYOK_PROVIDERS
            else (st.provider if st.configured and st.provider in BYOK_PROVIDERS else "or")
        )
        self.refresh(st)

    def refresh(self, st: BYOKStatus) -> None:
        self.clear_items()

        # Fila 0: Selector de proveedor con logo oficial
        opts = [
            discord.SelectOption(
                label=spec.label,
                value=spec.code,
                description=f"Modelo base: {spec.default_model}"[:100],
                emoji=icon_mod.provider_emoji(spec.code, self._icons),
                default=(spec.code == self.selected_provider),
            )
            for spec in BYOK_PROVIDERS.values()
        ]
        sel = discord.ui.Select(
            placeholder="Elige proveedor BYOK",
            options=opts,
            row=0,
        )
        sel.callback = self._on_select_provider
        self.add_item(sel)

        # Fila 1: Desplegable rápido con los últimos 5 modelos usados en BYOK (con logo de familia)
        btn_row = 1
        if st.configured and st.recent_models:
            recent_opts = [
                discord.SelectOption(
                    label=m[:100],
                    value=m[:100],
                    emoji=self._icons.get(icon_mod.family(m, provider=st.provider)),
                    default=(m == st.model_id),
                )
                for m in st.recent_models[:RECENT_MODELS_LIMIT]
                if len(m) <= 100
            ]
            if recent_opts:
                recent_sel = discord.ui.Select(
                    placeholder="Modelos recientes (cambio rápido)",
                    options=recent_opts,
                    row=1,
                )
                recent_sel.callback = self._on_select_recent
                self.add_item(recent_sel)
                btn_row = 2

        # Fila de botones (5 botones exactos: Configurar, Cambiar modelo, Probar, Pausar/Activar, Eliminar)
        cfg_btn = discord.ui.Button(
            label="Configurar clave",
            style=discord.ButtonStyle.primary,
            row=btn_row,
        )
        cfg_btn.callback = self._on_configure
        self.add_item(cfg_btn)

        model_btn = discord.ui.Button(
            label="Cambiar modelo",
            style=discord.ButtonStyle.secondary,
            disabled=not st.configured,
            row=btn_row,
        )
        model_btn.callback = self._on_change_model
        self.add_item(model_btn)

        test_btn = discord.ui.Button(
            label="Probar conexión",
            style=discord.ButtonStyle.secondary,
            disabled=not st.configured,
            row=btn_row,
        )
        test_btn.callback = self._on_test
        self.add_item(test_btn)

        toggle_btn = discord.ui.Button(
            label="Pausar BYOK" if (st.configured and st.enabled) else "Activar BYOK",
            style=discord.ButtonStyle.secondary,
            disabled=not st.configured,
            row=btn_row,
        )
        toggle_btn.callback = self._on_toggle
        self.add_item(toggle_btn)

        del_btn = discord.ui.Button(
            label="Eliminar clave",
            style=discord.ButtonStyle.danger,
            disabled=not st.configured,
            row=btn_row,
        )
        del_btn.callback = self._on_delete
        self.add_item(del_btn)

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if getattr(getattr(interaction, "user", None), "id", None) != self._user_id:
            await interaction.response.send_message(
                "Solo quien ejecutó el comando puede usar estos botones.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return False
        return True

    async def _on_select_provider(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        vals = (interaction.data or {}).get("values") or []
        if vals and vals[0] in BYOK_PROVIDERS:
            self.selected_provider = vals[0]
        st = self._vault.status(self._user_id)
        self.refresh(st)
        spec = BYOK_PROVIDERS[self.selected_provider]
        await interaction.response.edit_message(
            embed=_byok_panel_embed(
                st,
                notice=f"Proveedor seleccionado: **{spec.label}**. Pulsa **Configurar clave** para abrir el formulario privado.",
                icons=self._icons,
            ),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _on_select_recent(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        vals = (interaction.data or {}).get("values") or []
        chosen = vals[0] if vals else ""
        if not chosen:
            return
        try:
            st = self._vault.set_model(self._user_id, chosen)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True, allowed_mentions=NO_MENTIONS)
            return
        self.refresh(st)
        await interaction.response.edit_message(
            embed=_byok_panel_embed(st, notice=f"Modelo BYOK cambiado a `{st.model_id}`.", icons=self._icons),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _on_configure(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        st = self._vault.status(self._user_id)
        modal = _BYOKModal(
            self._vault,
            user_id=self._user_id,
            provider=self.selected_provider,
            current=st,
            view=self,
        )
        await interaction.response.send_modal(modal)

    async def _on_change_model(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        st = self._vault.status(self._user_id)
        if not st.configured:
            await interaction.response.send_message(
                "Primero configura una clave en `/byok panel`.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        modal = _BYOKModelModal(
            self._vault,
            user_id=self._user_id,
            current=st,
            view=self,
        )
        await interaction.response.send_modal(modal)

    async def _on_test(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        creds = self._vault.get_credentials(self._user_id, active_only=False)
        if creds is None:
            st = self._vault.status(self._user_id)
            self.refresh(st)
            await interaction.response.edit_message(
                embed=_byok_panel_embed(st, notice="No hay ninguna clave configurada.", icons=self._icons),
                view=self,
                allowed_mentions=NO_MENTIONS,
            )
            return
        await interaction.response.defer()
        _, msg = await test_provider_key(creds, vault=self._vault)
        st = self._vault.status(self._user_id)
        self.refresh(st)
        await interaction.edit_original_response(
            embed=_byok_panel_embed(st, notice=msg, icons=self._icons),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _on_toggle(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        st = self._vault.toggle_enabled(self._user_id)
        self.refresh(st)
        notice = "BYOK activado para tus consultas." if st.enabled else "BYOK pausado (vuelves a usar los modelos de Null)."
        await interaction.response.edit_message(
            embed=_byok_panel_embed(st, notice=notice, icons=self._icons),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    async def _on_delete(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        self._vault.delete_key(self._user_id)
        st = self._vault.status(self._user_id)
        self.refresh(st)
        await interaction.response.edit_message(
            embed=_byok_panel_embed(
                st,
                notice="Tu clave BYOK fue eliminada de memoria y base de datos.",
                icons=self._icons,
            ),
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


def register_byok_commands(client: discord.Client) -> None:
    """Registra el grupo `/byok` (`panel` y `modelo` con autocompletado en vivo) en `client.tree`."""
    tree = client.tree
    service = client.service

    byok_group = app_commands.Group(
        name="byok",
        description="Configura tu propia API key cifrada (AES-256-GCM o solo en RAM) de forma privada.",
    )

    @byok_group.command(
        name="panel",
        description="Abre tu panel privado BYOK (configurar clave, cambiar modelo, recientes y pruebas).",
    )
    async def byok_panel_cmd(interaction: discord.Interaction) -> None:
        if getattr(interaction, "_is_prefix", False):
            await interaction.response.send_message(
                "Por seguridad, usa el comando slash `/byok panel` (respuesta privada efímera) para gestionar tu API key.",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        uid = interaction.user.id
        service.store.touch_user(uid, getattr(interaction.user, "name", None))
        st = service.byok.status(uid)
        icons = getattr(client, "icons", None) or {}
        view = BYOKPanelView(service.byok, uid, icons=icons)
        await interaction.response.send_message(
            embed=_byok_panel_embed(st, icons=icons),
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @byok_group.command(
        name="modelo",
        description="Cambia el modelo BYOK con buscador en vivo de tu proveedor (sin volver a pegar tu clave).",
    )
    @app_commands.describe(
        modelo="Escribe para buscar modelos disponibles en tu proveedor BYOK o escribe un ID exacto.",
    )
    async def byok_model_cmd(interaction: discord.Interaction, modelo: str) -> None:
        if getattr(interaction, "_is_prefix", False):
            await interaction.response.send_message(
                "Por seguridad, usa el comando slash `/byok modelo` (efímero y con autocompletado en vivo).",
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        uid = interaction.user.id
        service.store.touch_user(uid, getattr(interaction.user, "name", None))
        try:
            st = service.byok.set_model(uid, modelo)
        except ValueError as exc:
            await interaction.response.send_message(
                str(exc),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return
        icons = getattr(client, "icons", None) or {}
        view = BYOKPanelView(service.byok, uid, icons=icons)
        await interaction.response.send_message(
            embed=_byok_panel_embed(st, notice=f"Modelo BYOK cambiado a `{st.model_id}`.", icons=icons),
            view=view,
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )

    @byok_model_cmd.autocomplete("modelo")
    async def byok_model_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        uid = getattr(getattr(interaction, "user", None), "id", 0)
        if not uid:
            return []
        st = service.byok.status(uid)
        if not st.configured:
            return []
        spec = BYOK_PROVIDERS.get(st.provider)
        live = await service.byok.fetch_provider_models(uid, timeout=2.5)
        return filter_autocomplete_models(
            current,
            recent=st.recent_models,
            live_models=live,
            default_model=spec.default_model if spec else "",
        )

    tree.add_command(byok_group)
