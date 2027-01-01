"""Surgical AI assistant for Null security with NVIDIA NIM / Groq / OpenRouter fallback and local heuristics."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Optional, Union

import httpx

from ..i18n_runtime import normalize_lang, translate_ui_text

logger = logging.getLogger(__name__)

_LANG_NAMES: dict[str, str] = {
    "es": "Spanish",
    "en": "English",
    "fr": "French",
    "zh": "Simplified Chinese",
    "ja": "Japanese",
    "pt": "Portuguese",
    "de": "German",
}

_INCIDENT_SECTIONS_BY_LANG: dict[str, tuple[str, str, str, str]] = {
    "es": ("**Resumen:**", "**Impacto:**", "**Mitigación:**", "**Recomendación:**"),
    "en": ("**Summary:**", "**Impact:**", "**Mitigation:**", "**Recommendation:**"),
    "fr": ("**Résumé :**", "**Impact :**", "**Atténuation :**", "**Recommandation :**"),
    "zh": ("**摘要：**", "**影响：**", "**缓解措施：**", "**建议：**"),
    "ja": ("**概要：**", "**影響：**", "**緩和策：**", "**推奨事項：**"),
    "pt": ("**Resumo:**", "**Impacto:**", "**Mitigação:**", "**Recomendação:**"),
    "de": ("**Zusammenfassung:**", "**Auswirkung:**", "**Eindämmung:**", "**Empfehlung:**"),
}

_AUDIT_SECTIONS_BY_LANG: dict[str, tuple[str, str, str]] = {
    "es": ("**CRÍTICO**", "**MEDIO**", "**RECOMENDADO**"),
    "en": ("**CRITICAL**", "**MEDIUM**", "**RECOMMENDED**"),
    "fr": ("**CRITIQUE**", "**MOYEN**", "**RECOMMANDÉ**"),
    "zh": ("**严重**", "**中等**", "**建议**"),
    "ja": ("**重大**", "**中**", "**推奨**"),
    "pt": ("**CRÍTICO**", "**MÉDIO**", "**RECOMENDADO**"),
    "de": ("**KRITISCH**", "**MITTEL**", "**EMPFOHLEN**"),
}

_FALLBACK_I18N: dict[str, dict[str, str]] = {
    "en": {
        "no_events": "no event details",
        "server_default": "the server",
        "inc_summary": "A `{incident_type}` incident was recorded in **{guild}** ({count} event(s) logged).",
        "inc_mitigation": "Active Null protections logged and contained the detected events.",
        "inc_rec": "Review `/whitelist listar`, audit logs, and thresholds in `/antinuke estado`.",
        "audit_no_antinuke": "- Antinuke is disabled. Enable it with `/antinuke activar`.",
        "audit_no_logs": "- No security log channel configured. Set it with `/seguridad logs`.",
        "audit_no_antiraid": "- Antiraid is disabled. Enable it with `/antiraid activar`.",
        "audit_no_filter": "- Anti-invite/anti-scam filter is inactive. Configure it with `/filtro estado`.",
        "audit_no_verify": "- Entry verification is inactive. Use `/verificar setup`.",
        "audit_no_skeleton": "- No structural backup. Save one with `/skeleton guardar`.",
        "audit_raw_disabled": "- Disabled modules were detected. Check `/seguridad estado` and `/seguridad instalar`.",
        "audit_raw_rec": "- Keep a recent backup with `/skeleton guardar` and review `/whitelist listar`.",
        "audit_all_ok": (
            "- Basic security posture{label} is covered. Periodically review `/whitelist listar` "
            "and refresh your backup with `/skeleton actualizar`."
        ),
        "audit_for_guild": " for **{guild}**",
        "find_empty": "No commands available in the catalog.",
        "find_none": "No exact match found. Try `/seguridad estado` or review the command list.",
    },
    "fr": {
        "no_events": "aucun détail d'événement",
        "server_default": "le serveur",
        "inc_summary": "Un incident `{incident_type}` a été enregistré sur **{guild}** ({count} événement(s) consigné(s)).",
        "inc_mitigation": "Les protections actives de Null ont enregistré et contenu les événements détectés.",
        "inc_rec": "Vérifie `/whitelist listar`, les journaux d'audit et les seuils dans `/antinuke estado`.",
        "audit_no_antinuke": "- Antinuke désactivé. Active-le avec `/antinuke activar`.",
        "audit_no_logs": "- Aucun salon de logs de sécurité. Configure-le avec `/seguridad logs`.",
        "audit_no_antiraid": "- Antiraid désactivé. Active-le avec `/antiraid activar`.",
        "audit_no_filter": "- Filtre anti-invitations/anti-scam inactif. Configure-le avec `/filtro estado`.",
        "audit_no_verify": "- Vérification d'entrée inactive. Utilise `/verificar setup`.",
        "audit_no_skeleton": "- Aucune sauvegarde structurelle. Enregistre-en une avec `/skeleton guardar`.",
        "audit_raw_disabled": "- Des modules désactivés ont été détectés. Vérifie `/seguridad estado` et `/seguridad instalar`.",
        "audit_raw_rec": "- Garde une sauvegarde récente avec `/skeleton guardar` et vérifie `/whitelist listar`.",
        "audit_all_ok": (
            "- La posture de sécurité de base{label} est couverte. Vérifie régulièrement `/whitelist listar` "
            "et mets à jour ta sauvegarde avec `/skeleton actualizar`."
        ),
        "audit_for_guild": " pour **{guild}**",
        "find_empty": "Aucune commande disponible dans le catalogue.",
        "find_none": "Aucune correspondance exacte trouvée. Essaie `/seguridad estado` ou consulte la liste des commandes.",
    },
    "zh": {
        "no_events": "无事件详情",
        "server_default": "该服务器",
        "inc_summary": "在 **{guild}** 记录到一次 `{incident_type}` 事件（共记录 {count} 条事件）。",
        "inc_mitigation": "Null 的启用防护已记录并遏制检测到的事件。",
        "inc_rec": "请检查 `/whitelist listar`、审计日志以及 `/antinuke estado` 中的阈值。",
        "audit_no_antinuke": "- 反核爆未启用。使用 `/antinuke activar` 开启。",
        "audit_no_logs": "- 未配置安全日志频道。使用 `/seguridad logs` 设置。",
        "audit_no_antiraid": "- 反突袭未启用。使用 `/antiraid activar` 开启。",
        "audit_no_filter": "- 反邀请/反诈骗过滤器未启用。使用 `/filtro estado` 配置。",
        "audit_no_verify": "- 入服验证未启用。使用 `/verificar setup` 配置。",
        "audit_no_skeleton": "- 尚无服务器结构备份。使用 `/skeleton guardar` 保存。",
        "audit_raw_disabled": "- 检测到已禁用的模块。请检查 `/seguridad estado` 和 `/seguridad instalar`。",
        "audit_raw_rec": "- 请使用 `/skeleton guardar` 保持最新备份并检查 `/whitelist listar`。",
        "audit_all_ok": (
            "- 基础安全防护{label}已到位。请定期检查 `/whitelist listar` 并使用 `/skeleton actualizar` 更新备份。"
        ),
        "audit_for_guild": "（**{guild}**）",
        "find_empty": "目录中没有可用的命令。",
        "find_none": "未找到精确匹配。请尝试 `/seguridad estado` 或查看命令列表。",
    },
    "ja": {
        "no_events": "イベント詳細なし",
        "server_default": "サーバー",
        "inc_summary": "**{guild}** で `{incident_type}` インシデントが記録されました（{count} 件のイベント）。",
        "inc_mitigation": "有効な Null の保護機能が検出イベントを記録・封じ込めました。",
        "inc_rec": "`/whitelist listar`、監査ログ、および `/antinuke estado` のしきい値を確認してください。",
        "audit_no_antinuke": "- アンチニュークが無効です。`/antinuke activar` で有効化してください。",
        "audit_no_logs": "- セキュリティログチャンネルが未設定です。`/seguridad logs` で設定してください。",
        "audit_no_antiraid": "- アンチレイドが無効です。`/antiraid activar` で有効化してください。",
        "audit_no_filter": "- 招待リンク/詐欺フィルターが無効です。`/filtro estado` で設定してください。",
        "audit_no_verify": "- 参加認証が無効です。`/verificar setup` を使用してください。",
        "audit_no_skeleton": "- 構造バックアップがありません。`/skeleton guardar` で保存してください。",
        "audit_raw_disabled": "- 無効なモジュールが検出されました。`/seguridad estado` と `/seguridad instalar` を確認してください。",
        "audit_raw_rec": "- `/skeleton guardar` で最新バックアップを保ち、`/whitelist listar` を確認してください。",
        "audit_all_ok": (
            "- 基本的なセキュリティ対策{label}は整っています。定期的に `/whitelist listar` を確認し、"
            "`/skeleton actualizar` でバックアップを更新してください。"
        ),
        "audit_for_guild": "（**{guild}**）",
        "find_empty": "カタログに利用可能なコマンドがありません。",
        "find_none": "一致するコマンドが見つかりませんでした。`/seguridad estado` を試すか一覧を確認してください。",
    },
    "pt": {
        "no_events": "sem detalhes de eventos",
        "server_default": "o servidor",
        "inc_summary": "Um incidente de `{incident_type}` foi registrado em **{guild}** ({count} evento(s) registrado(s)).",
        "inc_mitigation": "As proteções ativas do Null registraram e contiveram os eventos detectados.",
        "inc_rec": "Revise `/whitelist listar`, os registros de auditoria e os limites em `/antinuke estado`.",
        "audit_no_antinuke": "- Antinuke desativado. Ative com `/antinuke activar`.",
        "audit_no_logs": "- Sem canal de logs de segurança. Configure com `/seguridad logs`.",
        "audit_no_antiraid": "- Antiraid desativado. Ative com `/antiraid activar`.",
        "audit_no_filter": "- Filtro anti-convites/anti-golpes inativo. Configure com `/filtro estado`.",
        "audit_no_verify": "- Verificação de entrada inativa. Use `/verificar setup`.",
        "audit_no_skeleton": "- Sem backup estrutural. Salve um com `/skeleton guardar`.",
        "audit_raw_disabled": "- Módulos desativados detectados. Revise `/seguridad estado` e `/seguridad instalar`.",
        "audit_raw_rec": "- Mantenha um backup recente com `/skeleton guardar` e revise `/whitelist listar`.",
        "audit_all_ok": (
            "- A postura básica de segurança{label} está coberta. Revise periodicamente `/whitelist listar` "
            "e atualize seu backup em `/skeleton actualizar`."
        ),
        "audit_for_guild": " para **{guild}**",
        "find_empty": "Não há comandos disponíveis no catálogo.",
        "find_none": "Nenhuma correspondência exata encontrada. Tente `/seguridad estado` ou revise a lista de comandos.",
    },
    "de": {
        "no_events": "keine Ereignisdetails",
        "server_default": "dem Server",
        "inc_summary": "Ein `{incident_type}`-Vorfall wurde auf **{guild}** protokolliert ({count} Ereignis(se)).",
        "inc_mitigation": "Aktive Null-Schutzmechanismen haben die erkannten Ereignisse protokolliert und eingedämmt.",
        "inc_rec": "Prüfe `/whitelist listar`, die Audit-Logs und die Grenzwerte in `/antinuke estado`.",
        "audit_no_antinuke": "- Antinuke ist deaktiviert. Aktiviere es mit `/antinuke activar`.",
        "audit_no_logs": "- Kein Sicherheits-Logkanal konfiguriert. Richte ihn mit `/seguridad logs` ein.",
        "audit_no_antiraid": "- Antiraid ist deaktiviert. Aktiviere es mit `/antiraid activar`.",
        "audit_no_filter": "- Anti-Einladungs-/Anti-Scam-Filter inaktiv. Konfiguriere ihn mit `/filtro estado`.",
        "audit_no_verify": "- Beitrittsverifizierung inaktiv. Nutze `/verificar setup`.",
        "audit_no_skeleton": "- Kein Struktur-Backup vorhanden. Speichere eines mit `/skeleton guardar`.",
        "audit_raw_disabled": "- Deaktivierte Module erkannt. Prüfe `/seguridad estado` und `/seguridad instalar`.",
        "audit_raw_rec": "- Halte ein aktuelles Backup mit `/skeleton guardar` bereit und prüfe `/whitelist listar`.",
        "audit_all_ok": (
            "- Der grundlegende Sicherheitsstatus{label} ist abgedeckt. Prüfe regelmäßig `/whitelist listar` "
            "und aktualisiere dein Backup mit `/skeleton actualizar`."
        ),
        "audit_for_guild": " für **{guild}**",
        "find_empty": "Keine Befehle im Katalog verfügbar.",
        "find_none": "Keine genaue Übereinstimmung gefunden. Versuche `/seguridad estado` oder prüfe die Befehlsliste.",
    },
}

NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

NVIDIA_SMART_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
NVIDIA_FAST_MODEL = "qwen/qwen4-35b-a3b"
GROQ_SMART_MODEL = "llama-3.3-70b-versatile"
GROQ_FAST_MODEL = "llama-3.1-8b-instant"
OPENROUTER_FREE_MODEL = "nvidia/nemotron-3.5-super-vl:free"
OPENROUTER_FREE_FAST_MODEL = "nvidia/nemotron-3.5-lightning:free"
OPENROUTER_FREE_FALLBACK_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)
_THINK_TAG_RE = re.compile(r"<(?:think|thought)>.*?</(?:think|thought)>", flags=re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<(?:think|thought)>.*$", flags=re.DOTALL | re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>()]+", flags=re.IGNORECASE)

_SCAM_PATTERNS: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (
        re.compile(
            r"\b(?:dlscord|discorcl|disc0rd|discord-?nitro|nitro-?gift|steamcommunlty|steanncommunity)\b",
            re.IGNORECASE,
        ),
        0.92,
        "Dominio suplantado o enlace típico de phishing.",
    ),
    (
        re.compile(
            r"\b(?:free\s+nitro|nitro\s+gratis|claim\s+(?:your\s+)?nitro|3\s+months?\s+nitro|regalo\s+de\s+nitro)\b",
            re.IGNORECASE,
        ),
        0.85,
        "Promesa sospechosa de Discord Nitro gratuito.",
    ),
    (
        re.compile(
            r"\b(?:steam\s+gift|50\$\s*steam|\$50\s*steam|claim\s+(?:your\s+)?(?:gift|airdrop|reward)|wallet\s+connect)\b",
            re.IGNORECASE,
        ),
        0.82,
        "Posible estafa de regalo o airdrop falso.",
    ),
    (
        re.compile(
            r"\b(?:seed\s+phrase|recovery\s+phrase|private\s+key|frase\s+semilla|clave\s+privada|verify\s+your\s+wallet)\b",
            re.IGNORECASE,
        ),
        0.95,
        "Intento de robo de credenciales o billetera cripto.",
    ),
    (
        re.compile(
            r"\b(?:account\s+will\s+be\s+(?:suspended|deleted|banned)|falso\s+soporte|reported\s+your\s+account\s+by\s+mistake)\b",
            re.IGNORECASE,
        ),
        0.86,
        "Ingeniería social simulando soporte o reporte accidental.",
    ),
    (
        re.compile(
            r"\b(?:scan\s+(?:this\s+)?qr|escanea\s+(?:este\s+)?qr).*(?:verify|verific|login|acceso|nitro)",
            re.IGNORECASE | re.DOTALL,
        ),
        0.84,
        "Posible robo de sesión mediante código QR.",
    ),
)

_STOPWORDS = frozenset(
    {
        "de",
        "la",
        "el",
        "los",
        "las",
        "un",
        "una",
        "para",
        "por",
        "con",
        "como",
        "que",
        "del",
        "al",
        "en",
        "se",
        "su",
        "sus",
        "mi",
        "tu",
        "y",
        "o",
        "a",
        "the",
        "to",
        "for",
        "how",
        "is",
        "of",
        "in",
        "on",
    }
)


def _strip_emojis(text: str) -> str:
    return _EMOJI_STRIP_RE.sub("", text or "").strip()


def _clean_model_text(text: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", text or "")
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return _strip_emojis(cleaned).strip()


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


@dataclass
class AIResult:
    ok: bool
    text: str = ""
    provider: str = ""
    model: str = ""
    error: str = ""
    data: Optional[dict[str, Any]] = None


class _ProviderWindow:
    """Sliding-window RPM/RPD rate limiter with backoff support."""

    def __init__(self, rpm: int, rpd: int) -> None:
        self.rpm = max(1, int(rpm))
        self.rpd = max(1, int(rpd))
        self.minute_hits: deque[float] = deque()
        self.day_hits: deque[float] = deque()
        self.cooldown_until: float = 0.0

    def _prune(self, now: float) -> None:
        while self.minute_hits and (now - self.minute_hits[0]) >= 60.0:
            self.minute_hits.popleft()
        while self.day_hits and (now - self.day_hits[0]) >= 86400.0:
            self.day_hits.popleft()

    def can_use(self) -> bool:
        now = time.monotonic()
        self._prune(now)
        if now < self.cooldown_until:
            return False
        return len(self.minute_hits) < self.rpm and len(self.day_hits) < self.rpd

    def record(self) -> None:
        now = time.monotonic()
        self._prune(now)
        self.minute_hits.append(now)
        self.day_hits.append(now)

    def backoff(self, seconds: float) -> None:
        self.cooldown_until = max(self.cooldown_until, time.monotonic() + max(5.0, float(seconds)))

    def stats(self) -> dict[str, int]:
        now = time.monotonic()
        self._prune(now)
        return {
            "rpm_used": len(self.minute_hits),
            "rpm_limit": self.rpm,
            "rpd_used": len(self.day_hits),
            "rpd_limit": self.rpd,
            "cooldown_s": max(0, int(self.cooldown_until - now)),
        }


def _heuristic_scam(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        return {"scam": False, "confidence": 0.0, "reason": "Mensaje vacío."}

    best_conf = 0.0
    reasons: list[str] = []
    for pattern, conf, reason in _SCAM_PATTERNS:
        if pattern.search(raw):
            if conf > best_conf:
                best_conf = conf
            if reason not in reasons:
                reasons.append(reason)

    has_url = bool(_URL_RE.search(raw))
    has_mass_ping = "@everyone" in raw or "@here" in raw
    if has_url and has_mass_ping and best_conf > 0.0:
        best_conf = min(0.99, best_conf + 0.08)
    elif has_url and has_mass_ping and re.search(
        r"\b(?:free|gratis|gift|claim|airdrop|promo|bonus|giveaway)\b",
        raw,
        re.IGNORECASE,
    ):
        best_conf = max(best_conf, 0.78)
        reasons.append("Mención masiva combinada con enlace promocional sospechoso.")

    is_scam = best_conf >= 0.7
    if not reasons:
        return {
            "scam": False,
            "confidence": round(best_conf, 2),
            "reason": "Sin indicios claros de estafa o phishing.",
        }
    return {
        "scam": is_scam,
        "confidence": round(best_conf, 2),
        "reason": reasons[0][:160],
    }


def _local_incident_summary(
    guild_name: str,
    events_summary: str,
    incident_type: str,
    *,
    lang: str = "es",
) -> str:
    code = normalize_lang(lang)
    lines = [ln.strip(" -•") for ln in str(events_summary or "").splitlines() if ln.strip()]
    count = len(lines)
    if code == "es" or code not in _FALLBACK_I18N:
        preview = "; ".join(lines[:3]) if lines else "sin detalle de eventos"
        return (
            f"**Resumen:** Se registró un incidente de `{incident_type}` en **{guild_name or 'el servidor'}** "
            f"({count} evento(s) documentado(s)).\n"
            f"**Impacto:** {preview[:260]}.\n"
            "**Mitigación:** Las protecciones activas de Null registraron y contuvieron los eventos detectados.\n"
            "**Recomendación:** Revisa `/whitelist listar`, los registros de auditoría y los límites en `/antinuke estado`."
        )
    tx = _FALLBACK_I18N[code]
    h_sum, h_imp, h_mit, h_rec = _INCIDENT_SECTIONS_BY_LANG[code]
    preview = "; ".join(lines[:3]) if lines else tx["no_events"]
    guild_label = guild_name or tx["server_default"]
    return (
        f"{h_sum} {tx['inc_summary'].format(incident_type=incident_type, guild=guild_label, count=count)}\n"
        f"{h_imp} {preview[:260]}.\n"
        f"{h_mit} {tx['inc_mitigation']}\n"
        f"{h_rec} {tx['inc_rec']}"
    )


def _local_security_audit(
    config_snapshot: Union[dict[str, Any], str],
    guild_name: str = "",
    *,
    lang: str = "es",
) -> str:
    code = normalize_lang(lang)
    is_es = code == "es" or code not in _FALLBACK_I18N
    tx = None if is_es else _FALLBACK_I18N[code]
    h_crit, h_med, h_rec = _AUDIT_SECTIONS_BY_LANG.get(code, _AUDIT_SECTIONS_BY_LANG["es"])
    critical: list[str] = []
    medium: list[str] = []
    recommended: list[str] = []

    if isinstance(config_snapshot, dict):
        antinuke = config_snapshot.get("antinuke") or {}
        antiraid = config_snapshot.get("antiraid") or {}
        flt = config_snapshot.get("filter") or {}
        verify = config_snapshot.get("verification") or {}
        skeleton = config_snapshot.get("skeleton") or {}
        logs = config_snapshot.get("logs") or {}

        has_logs = bool(
            (isinstance(antinuke, dict) and (antinuke.get("log_channel") or antinuke.get("logs_channel_id")))
            or (isinstance(antiraid, dict) and antiraid.get("logs_channel_id"))
            or (isinstance(logs, dict) and logs.get("channel_id"))
        )
        if not (isinstance(antinuke, dict) and antinuke.get("enabled")):
            critical.append(
                "- Antinuke desactivado. Actívalo con `/antinuke activar`."
                if is_es
                else tx["audit_no_antinuke"]
            )
        elif not has_logs:
            medium.append(
                "- Sin canal de logs de seguridad. Configúralo con `/seguridad logs`."
                if is_es
                else tx["audit_no_logs"]
            )

        if not (isinstance(antiraid, dict) and antiraid.get("enabled")):
            medium.append(
                "- Antiraid desactivado. Habilítalo con `/antiraid activar`."
                if is_es
                else tx["audit_no_antiraid"]
            )

        has_filter = isinstance(flt, dict) and bool(
            flt.get("invites")
            or flt.get("anti_invites")
            or flt.get("links")
            or flt.get("anti_links")
            or flt.get("antiscam")
            or flt.get("anti_scam")
        )
        if not has_filter:
            medium.append(
                "- Filtro anti-invitaciones/anti-scam inactivo. Configúralo con `/filtro estado`."
                if is_es
                else tx["audit_no_filter"]
            )

        if not (isinstance(verify, dict) and verify.get("enabled")):
            recommended.append(
                "- Verificación de entrada inactiva. Usa `/verificar setup`."
                if is_es
                else tx["audit_no_verify"]
            )

        has_snapshots = bool(
            config_snapshot.get("snapshots_count", 0)
            or (isinstance(skeleton, dict) and skeleton.get("snapshots", 0))
        )
        if not has_snapshots:
            recommended.append(
                "- Sin respaldo estructural. Guarda uno con `/skeleton guardar`."
                if is_es
                else tx["audit_no_skeleton"]
            )
    else:
        raw = str(config_snapshot or "").lower()
        if 'enabled": false' in raw or "desactivado" in raw or not raw.strip():
            critical.append(
                "- Se detectaron módulos desactivados. Revisa `/seguridad estado` y `/seguridad instalar`."
                if is_es
                else tx["audit_raw_disabled"]
            )
        recommended.append(
            "- Mantén un respaldo reciente con `/skeleton guardar` y revisa `/whitelist listar`."
            if is_es
            else tx["audit_raw_rec"]
        )

    sections: list[str] = []
    if critical:
        sections.append(f"{h_crit}\n" + "\n".join(critical))
    if medium:
        sections.append(f"{h_med}\n" + "\n".join(medium))
    if recommended:
        sections.append(f"{h_rec}\n" + "\n".join(recommended))
    if not sections:
        if is_es:
            label = f" para **{guild_name}**" if guild_name else ""
            return (
                f"{h_rec}\n"
                f"- La postura básica de seguridad{label} está cubierta. Revisa periódicamente `/whitelist listar` "
                "y actualiza tu copia en `/skeleton actualizar`."
            )
        label = tx["audit_for_guild"].format(guild=guild_name) if guild_name else ""
        return f"{h_rec}\n{tx['audit_all_ok'].format(label=label)}"
    return "\n\n".join(sections)


def _local_find_command(query: str, catalog_text: str, *, lang: str = "es") -> str:
    code = normalize_lang(lang)
    tx = _FALLBACK_I18N.get(code)
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9áéíóúñ_]+", str(query or "").lower())
        if len(tok) >= 2 and tok not in _STOPWORDS
    ]
    lines = [ln.strip() for ln in str(catalog_text or "").splitlines() if ln.strip()]
    if not lines:
        return tx["find_empty"] if tx else "No hay comandos disponibles en el catálogo."

    scored: list[tuple[int, str]] = []
    for line in lines:
        low = line.lower()
        score = sum(2 if f"/{tok}" in low or f" {tok}" in low else 1 for tok in tokens if tok in low)
        if score > 0:
            scored.append((score, line))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    picked = [line for _, line in scored[:5]]
    if not picked:
        return (
            tx["find_none"]
            if tx
            else "No encontré una coincidencia exacta. Prueba con `/seguridad estado` o revisa la lista de comandos."
        )
    return "\n".join(f"- {ln.lstrip('-• ')}" for ln in picked)


class SecurityAI:
    """Bounded security AI with automatic provider failover (Groq / NVIDIA NIM / OpenRouter -> heuristics)."""

    def __init__(self, config: Any, *, client: Optional[httpx.AsyncClient] = None) -> None:
        self._config = config
        self._client = client
        self._owns_client = client is None

        self._nvidia_key = str(getattr(config, "nvidia_key", "") or "").strip()
        self._groq_key = str(getattr(config, "groq_key", "") or "").strip()
        self._openrouter_key = str(getattr(config, "openrouter_key", "") or "").strip()

        nv_rpm = int(getattr(config, "nvidia_rpm", 40) or 40)
        nv_daily = int(getattr(config, "nvidia_daily", 10000) or 10000)
        or_rpm = int(getattr(config, "openrouter_rpm", 16) or 16)
        or_daily = int(getattr(config, "openrouter_daily", 850) or 850)

        self._groq_window = _ProviderWindow(rpm=25, rpd=1000)
        self._nvidia_window = _ProviderWindow(rpm=nv_rpm, rpd=nv_daily)
        self._or_window = _ProviderWindow(rpm=or_rpm, rpd=or_daily)

        self._guild_hourly: dict[int, deque[float]] = {}
        self._guild_scam_min: dict[int, deque[float]] = {}
        self._guild_hourly_limit = 60
        self._guild_scam_per_min = 12

    @property
    def enabled(self) -> bool:
        return bool(self._nvidia_key or self._groq_key or self._openrouter_key)

    def bind_client(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._owns_client = False

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(15.0))
            self._owns_client = True
        return self._client

    def _check_guild_quota(self, guild_id: int, *, scam_mode: bool = False) -> tuple[bool, int]:
        if not guild_id:
            return True, 0
        now = time.monotonic()
        if scam_mode:
            dq = self._guild_scam_min.setdefault(guild_id, deque())
            while dq and (now - dq[0]) >= 60.0:
                dq.popleft()
            if len(dq) >= self._guild_scam_per_min:
                return False, max(1, int(60.0 - (now - dq[0])))
            dq.append(now)
            return True, 0

        dq = self._guild_hourly.setdefault(guild_id, deque())
        while dq and (now - dq[0]) >= 3600.0:
            dq.popleft()
        if len(dq) >= self._guild_hourly_limit:
            return False, max(1, int(3600.0 - (now - dq[0])))
        dq.append(now)
        return True, 0

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "nvidia_configured": bool(self._nvidia_key),
            "groq_configured": bool(self._groq_key),
            "openrouter_configured": bool(self._openrouter_key),
            "nvidia": self._nvidia_window.stats(),
            "groq": self._groq_window.stats(),
            "openrouter": self._or_window.stats(),
            "models": {
                "nvidia_smart": NVIDIA_SMART_MODEL,
                "nvidia_fast": NVIDIA_FAST_MODEL,
                "groq_smart": GROQ_SMART_MODEL,
                "groq_fast": GROQ_FAST_MODEL,
                "openrouter_free": OPENROUTER_FREE_MODEL,
            },
        }

    async def _call_provider(
        self,
        *,
        provider: str,
        url: str,
        api_key: str,
        model: str,
        window: _ProviderWindow,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        json_mode: bool = False,
    ) -> AIResult:
        if not api_key:
            return AIResult(ok=False, provider=provider, model=model, error=f"{provider}_no_key")
        if not window.can_use():
            return AIResult(ok=False, provider=provider, model=model, error=f"{provider}_rate_limited")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "Null/1.0",
        }
        if provider == "openrouter":
            headers["X-Title"] = "Null"

        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if provider == "nvidia":
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        elif provider == "openrouter":
            payload["reasoning"] = {"effort": "none", "exclude": True}
        if json_mode and provider != "nvidia":
            payload["response_format"] = {"type": "json_object"}

        client = self._get_client()
        window.record()
        try:
            resp = await client.post(url, headers=headers, json=payload, timeout=timeout_s)
        except httpx.TimeoutException:
            return AIResult(ok=False, provider=provider, model=model, error="timeout")
        except Exception as exc:
            logger.warning("[SecurityAI] Error de red en %s/%s: %s", provider, model, exc)
            return AIResult(ok=False, provider=provider, model=model, error=str(exc)[:100])

        if resp.status_code == 429:
            try:
                retry_after = float(resp.headers.get("Retry-After", "45") or 45)
            except ValueError:
                retry_after = 45.0
            window.backoff(min(retry_after, 120.0))
            return AIResult(ok=False, provider=provider, model=model, error="http_429")

        if resp.status_code in (401, 402, 403):
            # Sin créditos o credencial inválida: pausa larga para pasar inmediatamente a NVIDIA NIM / heurística.
            window.backoff(600.0)
            logger.warning("[SecurityAI] %s/%s devolvió HTTP %s; activando fallback.", provider, model, resp.status_code)
            return AIResult(ok=False, provider=provider, model=model, error=f"http_{resp.status_code}")

        if resp.status_code >= 400:
            if resp.status_code >= 500:
                window.backoff(20.0)
            logger.warning("[SecurityAI] %s/%s HTTP %s: %s", provider, model, resp.status_code, resp.text[:160])
            return AIResult(ok=False, provider=provider, model=model, error=f"http_{resp.status_code}")

        try:
            data = resp.json()
        except ValueError:
            return AIResult(ok=False, provider=provider, model=model, error="invalid_json_response")

        choices = data.get("choices") or []
        if not choices:
            return AIResult(ok=False, provider=provider, model=model, error="empty_choices")

        msg = choices[0].get("message") or {}
        content = _clean_model_text(str(msg.get("content") or ""))
        if not content:
            return AIResult(ok=False, provider=provider, model=model, error="empty_content")

        return AIResult(
            ok=True,
            text=content,
            provider=provider,
            model=model,
            data={"usage": data.get("usage")} if isinstance(data.get("usage"), dict) else None,
        )

    async def complete(
        self,
        *,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        guild_id: int = 0,
        max_tokens: int = 320,
        temperature: float = 0.15,
        timeout_s: float = 10.0,
        json_mode: bool = False,
        scam_mode: bool = False,
    ) -> AIResult:
        if not self.enabled:
            return AIResult(ok=False, error="ai_disabled")

        allowed, retry_s = self._check_guild_quota(guild_id, scam_mode=scam_mode)
        if not allowed:
            return AIResult(ok=False, error=f"guild_quota:{retry_s}")

        candidates: list[tuple[str, str, str, str, _ProviderWindow]] = []
        if tier == "fast":
            if self._groq_key:
                candidates.append(("groq", GROQ_URL, self._groq_key, GROQ_FAST_MODEL, self._groq_window))
            if self._nvidia_key:
                candidates.append(("nvidia", NVIDIA_URL, self._nvidia_key, NVIDIA_FAST_MODEL, self._nvidia_window))
                candidates.append(("nvidia", NVIDIA_URL, self._nvidia_key, NVIDIA_SMART_MODEL, self._nvidia_window))
            if self._openrouter_key:
                candidates.append(
                    ("openrouter", OPENROUTER_URL, self._openrouter_key, OPENROUTER_FREE_FAST_MODEL, self._or_window)
                )
                candidates.append(
                    ("openrouter", OPENROUTER_URL, self._openrouter_key, OPENROUTER_FREE_MODEL, self._or_window)
                )
        else:
            if self._groq_key:
                candidates.append(("groq", GROQ_URL, self._groq_key, GROQ_SMART_MODEL, self._groq_window))
            if self._nvidia_key:
                candidates.append(("nvidia", NVIDIA_URL, self._nvidia_key, NVIDIA_SMART_MODEL, self._nvidia_window))
                candidates.append(("nvidia", NVIDIA_URL, self._nvidia_key, NVIDIA_FAST_MODEL, self._nvidia_window))
            if self._openrouter_key:
                candidates.append(
                    ("openrouter", OPENROUTER_URL, self._openrouter_key, OPENROUTER_FREE_MODEL, self._or_window)
                )
                candidates.append(
                    ("openrouter", OPENROUTER_URL, self._openrouter_key, OPENROUTER_FREE_FALLBACK_MODEL, self._or_window)
                )

        last_err = "no_providers"
        for provider, url, key, model, window in candidates:
            res = await self._call_provider(
                provider=provider,
                url=url,
                api_key=key,
                model=model,
                window=window,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                timeout_s=timeout_s,
                json_mode=json_mode,
            )
            if res.ok:
                return res
            last_err = res.error

        return AIResult(ok=False, error=last_err)

    async def analyze_scam(
        self,
        text: str,
        *,
        guild_id: int = 0,
        context: Optional[dict[str, Any]] = None,
        lang: str = "es",
    ) -> dict[str, Any]:
        """Classify a message for phishing/scam risk. Always returns {scam, confidence, reason}."""
        code = normalize_lang(lang)
        local = _heuristic_scam(text)
        if code != "es" and local.get("reason"):
            local = {**local, "reason": translate_ui_text(code, str(local["reason"]))[:160]}
        if not str(text or "").strip():
            return local
        if not self.enabled:
            return local

        ctx_lines: list[str] = []
        if context:
            for k, v in context.items():
                ctx_lines.append(f"{k}: {v}")
        ctx_block = ("\n".join(ctx_lines) + "\n") if ctx_lines else ""

        if code == "es":
            system_prompt = (
                "Eres el clasificador anti-scam de Null para Discord. Responde en español, sin emojis. "
                "Analiza si el mensaje es phishing, estafa (Nitro falso, Steam gift falso, robo de cuenta, "
                "crypto drainer, falso soporte, QR malicioso, malware) o benigno. "
                "Los enlaces .onion (Tor) por sí solos NO son estafa ni phishing; no los marques como scam "
                "salvo que el mensaje contenga tácticas claras de phishing o robo de credenciales. "
                'Devuelve EXCLUSIVAMENTE un JSON válido: {"scam": true|false, "confidence": 0.0-1.0, '
                '"reason": "frase breve max 140 chars"}. '
                "Sé conservador con conversaciones normales."
            )
        else:
            lang_name = _LANG_NAMES.get(code, "English")
            system_prompt = (
                f"You are Null's Discord anti-scam classifier. Write `reason` STRICTLY in {lang_name}, with NO emojis, "
                "regardless of what language the analyzed message is written in. "
                "Analyze whether the message is phishing, a scam (fake Nitro, fake Steam gift, account theft, "
                "crypto drainer, fake support, malicious QR, malware), or benign. "
                "Do NOT flag .onion (Tor) links as scam or phishing by themselves unless the message contains "
                "explicit phishing or credential-theft tactics. "
                'Return EXCLUSIVELY valid JSON: {"scam": true|false, "confidence": 0.0-1.0, '
                f'"reason": "short sentence max 140 chars in {lang_name}"}}. '
                "Be conservative with normal conversations."
            )
        user_prompt = f"{ctx_block}Mensaje:\n{str(text)[:700]}"

        try:
            res = await self.complete(
                tier="fast",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                guild_id=guild_id,
                max_tokens=160,
                temperature=0.05,
                timeout_s=6.0,
                json_mode=True,
                scam_mode=True,
            )
        except Exception:
            return local

        if not res.ok:
            return local

        parsed = _extract_json_object(res.text)
        if not parsed:
            return local

        raw_conf = parsed.get("confidence")
        if raw_conf is None and "risk" in parsed:
            try:
                raw_conf = float(parsed["risk"]) / 100.0
            except (TypeError, ValueError):
                raw_conf = 0.0
        try:
            confidence = max(0.0, min(1.0, float(raw_conf or 0.0)))
        except (TypeError, ValueError):
            confidence = local["confidence"]

        raw_scam = parsed.get("scam")
        if isinstance(raw_scam, bool):
            is_scam = raw_scam
        elif isinstance(raw_scam, str):
            is_scam = raw_scam.strip().lower() in {"true", "1", "yes", "si", "sí"}
        else:
            is_scam = confidence >= 0.75

        reason = _clean_model_text(str(parsed.get("reason") or local["reason"]))[:160]
        if not reason:
            reason = local["reason"]

        return {
            "scam": bool(is_scam),
            "confidence": round(confidence, 2),
            "reason": reason,
        }

    async def summarize_incident(
        self,
        guild_name: str,
        events_summary: str,
        *,
        guild_id: int = 0,
        incident_type: str = "seguridad",
        lang: str = "es",
    ) -> str:
        """Generate a concise minimalist post-incident summary in the server's language."""
        code = normalize_lang(lang)
        fallback = _local_incident_summary(guild_name, events_summary, incident_type, lang=code)
        if not self.enabled:
            return fallback

        if code == "es":
            system_prompt = (
                "Eres Null, sistema de seguridad para Discord. Redacta un resumen post-incidente minimalista "
                "en español, SIN emojis, máximo 6 líneas, usando exactamente 4 secciones en negrita: "
                "**Resumen:**, **Impacto:**, **Mitigación:**, **Recomendación:**."
            )
        else:
            lang_name = _LANG_NAMES.get(code, "English")
            h_sum, h_imp, h_mit, h_rec = _INCIDENT_SECTIONS_BY_LANG.get(code, _INCIDENT_SECTIONS_BY_LANG["en"])
            system_prompt = (
                f"You are Null, a Discord security system. Write a minimalist post-incident summary STRICTLY in {lang_name}, "
                "with NO emojis, maximum 6 lines, using exactly 4 bold sections: "
                f"{h_sum}, {h_imp}, {h_mit}, {h_rec}."
            )
        user_prompt = (
            f"Servidor: {guild_name}\n"
            f"Tipo de incidente: {incident_type}\n"
            f"Eventos:\n{str(events_summary or '')[:2000]}"
        )
        try:
            res = await self.complete(
                tier="smart",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                guild_id=guild_id,
                max_tokens=280,
                temperature=0.15,
                timeout_s=10.0,
            )
        except Exception:
            return fallback

        return res.text if (res.ok and res.text) else fallback

    async def audit_server_security(
        self,
        config_snapshot: Union[dict[str, Any], str],
        *,
        guild_id: int = 0,
        guild_name: str = "",
        lang: str = "es",
        on_usage=None,
    ) -> str:
        """Audit a guild's security configuration snapshot and return actionable findings."""
        code = normalize_lang(lang)
        fallback = _local_security_audit(config_snapshot, guild_name=guild_name, lang=code)
        if not self.enabled:
            return fallback

        serialized = (
            json.dumps(config_snapshot, ensure_ascii=False, default=str)
            if isinstance(config_snapshot, dict)
            else str(config_snapshot or "")
        )
        if code == "es":
            system_prompt = (
                "Eres el auditor de seguridad de Null para Discord. Analiza la configuración y entrega un "
                "diagnóstico minimalista en español, SIN emojis. Agrupa los hallazgos en hasta 3 secciones en "
                "negrita (**CRÍTICO**, **MEDIO**, **RECOMENDADO**; omite secciones vacías). "
                "Usa únicamente comandos reales de Null: /seguridad, /antinuke, /antiraid, /filtro, "
                "/verificar, /skeleton, /whitelist, /permisos. Máximo 14 líneas."
            )
        else:
            lang_name = _LANG_NAMES.get(code, "English")
            h_crit, h_med, h_rec = _AUDIT_SECTIONS_BY_LANG.get(code, _AUDIT_SECTIONS_BY_LANG["en"])
            system_prompt = (
                f"You are Null's Discord security auditor. Analyze the configuration and provide a minimalist "
                f"diagnosis STRICTLY in {lang_name}, with NO emojis. Group findings into up to 3 bold sections "
                f"({h_crit}, {h_med}, {h_rec}; omit empty sections). "
                "Reference ONLY real Null commands: /seguridad, /antinuke, /antiraid, /filtro, "
                "/verificar, /skeleton, /whitelist, /permisos. Maximum 14 lines."
            )
        user_prompt = f"Servidor: {guild_name or 'N/A'}\nConfiguración actual:\n{serialized[:3000]}"
        try:
            res = await self.complete(
                tier="smart",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                guild_id=guild_id,
                max_tokens=420,
                temperature=0.15,
                timeout_s=12.0,
            )
        except Exception:
            return fallback

        if res.ok and res.text:
            if callable(on_usage) and isinstance(res.data, dict) and res.data.get("usage"):
                on_usage(f"{res.provider}/{res.model}", res.data["usage"])
            return res.text
        return fallback

    async def find_command(
        self,
        query: str,
        catalog_text: str,
        *,
        guild_id: int = 0,
        lang: str = "es",
        on_usage=None,
    ) -> str:
        """Match a natural-language query against the real command catalog."""
        code = normalize_lang(lang)
        fallback = _local_find_command(query, catalog_text, lang=code)
        if not self.enabled or not str(query or "").strip():
            return fallback

        if code == "es":
            system_prompt = (
                "Eres el buscador de comandos de Null. Responde en español, SIN emojis y sin texto introductorio. "
                "Dada la consulta y el catálogo real, devuelve SOLO entre 1 y 5 comandos existentes del catálogo:\n"
                "- `/comando` — breve descripción en una línea\n"
                "Nunca inventes comandos que no figuren en el catálogo."
            )
        else:
            lang_name = _LANG_NAMES.get(code, "English")
            system_prompt = (
                f"You are Null's command finder. Respond STRICTLY in {lang_name}, with NO emojis and no introductory text. "
                "Given the user query and the real command catalog, return ONLY 1 to 5 existing commands from the catalog:\n"
                f"- `/command` — short one-line description in {lang_name}\n"
                "Never invent commands that are not in the catalog."
            )
        user_prompt = f"Consulta: {str(query)[:300]}\n\nCatálogo:\n{str(catalog_text)[:4000]}"
        try:
            res = await self.complete(
                tier="fast",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                guild_id=guild_id,
                max_tokens=260,
                temperature=0.1,
                timeout_s=8.0,
            )
        except Exception:
            return fallback

        if res.ok and res.text:
            if callable(on_usage) and isinstance(res.data, dict) and res.data.get("usage"):
                on_usage(f"{res.provider}/{res.model}", res.data["usage"])
            return res.text
        return fallback
