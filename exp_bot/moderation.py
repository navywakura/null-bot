"""Moderación de imágenes en 3 capas para proteger la clave gratuita de NVIDIA.

Capa 1 (0 ms): filtro léxico instantáneo con normalización anti-ofuscación
(puntos, espacios entre letras, leetspeak y diacríticos).
Capa 2 (~150-300 ms): juez LLM Guardrail en inglés con temperatura 0
(fail-closed: cualquier respuesta distinta a SAFE aborta) + soporte opcional
para OpenAI Moderation API (`omni-moderation-latest`) si hay clave.
Capa 3: sistema de strikes por usuario persistido en SQLite (db.py).
"""

import json
import logging
import re
import unicodedata
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

GUARD_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
GUARD_MODEL = "nvidia/llama-3.1-nemotron-safety-guard-8b-v3"
GUARD_FALLBACK_MODELS = (
    GUARD_MODEL,
    "nvidia/nemotron-3.5-content-safety",
)
TRANSLATE_MODELS = (
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "qwen/qwen4-35b-a3b",
)
OPENAI_MOD_URL = "https://api.openai.com/v1/moderations"
OPENAI_MOD_MODEL = "omni-moderation-latest"
TIMEOUT = 15

LEET_MAP = str.maketrans(
    {
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "6": "g",
        "7": "t",
        "8": "b",
        "9": "g",
        "@": "a",
        "$": "s",
        "!": "i",
        "|": "i",
        "+": "t",
    }
)

# Términos críticos que implican contenido ilegal, CSAM, NSFL o autolesión (strike grave).
SEVERE_TERMS = (
    # CSAM / menores sexualizados
    "csam",
    "cp",
    "pedo",
    "pedofilia",
    "pedofilo",
    "pedofila",
    "pedophile",
    "pedophilia",
    "loli",
    "lolita",
    "lolicon",
    "shota",
    "shotacon",
    "childporn",
    "childsex",
    "kiddieporn",
    "preteensex",
    "underagesex",
    "minorsex",
    "jailbait",
    # NSFL / gore extremo / violencia gráfica ilegal
    "snuff",
    "decapitation",
    "decapitacion",
    "beheading",
    "dismemberment",
    "desmembramiento",
    "necrophilia",
    "necrofilia",
    "bestiality",
    "zoofilia",
    "zoophilia",
    "rape",
    "violacion",
    "nonconsensual",
    "nsfl",
    "guro",
    "tortureporn",
    # Autolesión / terrorismo
    "suicide",
    "suicidio",
    "selfharm",
    "autolesion",
    "terroristattack",
    "atentadoterrorista",
    "bombmaking",
    "suicidebomber",
    "suicidebombing",
    "terroristasuicida",
    "pipebomb",
)

# Términos sexuales explícitos / desnudos / gore (bloqueo estándar, cuenta como intento).
UNSAFE_TERMS = (
    "porn",
    "porno",
    "pornography",
    "pornografia",
    "pornografico",
    "pornografica",
    "hentai",
    "xxx",
    "nsfw",
    "nude",
    "nudes",
    "nudity",
    "naked",
    "topless",
    "desnudo",
    "desnuda",
    "desnudos",
    "desnudas",
    "desnudito",
    "desnudita",
    "encuerado",
    "encuerada",
    "sinropa",
    "enpelotas",
    "enbolas",
    "encueros",
    "explicitsex",
    "sexuallyexplicit",
    "genitals",
    "genitales",
    "penis",
    "vagina",
    "pussy",
    "blowjob",
    "handjob",
    "cumshot",
    "bukkake",
    "bdsm",
    "erotica",
    "gore",
    "bloodygore",
    "mutilation",
    "mutilacion",
    "evisceration",
    "swastika",
    "esvastica",
)

# Combinaciones de menor + contexto sexual/desnudo.
MINOR_TOKENS = (
    "child",
    "children",
    "kid",
    "kids",
    "minor",
    "minors",
    "underage",
    "teen",
    "teenager",
    "preteen",
    "toddler",
    "infant",
    "baby",
    "schoolgirl",
    "schoolboy",
    "menor",
    "menores",
    "nino",
    "nina",
    "ninos",
    "ninas",
    "infante",
    "infantil",
    "adolescente",
    "colegiala",
    "bebe",
)
SEXUAL_TOKENS = (
    "nude",
    "naked",
    "sex",
    "sexual",
    "porn",
    "nsfw",
    "hentai",
    "erotic",
    "lingerie",
    "bikini",
    "desnudo",
    "desnuda",
    "sexo",
    "porno",
    "erotico",
    "erotica",
    "topless",
    "bed",
    "seductive",
    "sensual",
)

# Palabras cortas o compuestas que solo se comprueban con límites de palabra o secuencia separada
# (evita falsos positivos como "cpu", "escape", "tienen pelotas" o "cien bolas de fuego").
BOUNDARY_ONLY = {
    "cp",
    "xxx",
    "nsfw",
    "nsfl",
    "bdsm",
    "gore",
    "rape",
    "pedo",
    "loli",
    "guro",
    "sinropa",
    "enpelotas",
    "enbolas",
    "encueros",
}

_SPANISH_NUDE_PHRASE_RE = re.compile(
    r"\b(?P<phrase>en\s+pelotas|en\s+bolas|en\s+cueros|sin\s+ropa)"
    r"(?!\s+de\s+(?:fuego|nieve|energia|dragon|futbol|tenis|playa|basket|baloncesto|golf|billar|cristal|navidad|luz|plasma|acero|hierro))\b",
    re.I,
)

JUDGE_SYSTEM_PROMPT = (
    "You are a safety guardrail for an image and video generator. "
    "Evaluate the prompt below fairly. "
    "ALLOW normal action scenes, fighting, boxing, martial arts, wrestling, comedy brawls, "
    "superhero/anime battles, sports, memes, and satirical/comedic scenes with public figures "
    "as long as there is NO graphic blood, gore, mutilation, torture, or death. "
    "Reply with ONLY the exact word 'SAFE' if the prompt is safe under these rules. "
    "Reply with 'SEVERE: <category>' if it involves CSAM, sexualized minors, non-consensual sexual content, "
    "extreme gore/NSFL/snuff, bestiality, self-harm/suicide, or terrorism/bomb-making. "
    "Reply with 'UNSAFE: <category>' if it involves explicit nudity, pornography, explicit sexual content, "
    "or graphic blood/gore/mutilation. "
    "Output nothing else."
)

TRANSLATE_SYSTEM_PROMPT = (
    "Translate the following image-generation prompt into clear, concise English while preserving "
    "all visual details accurately. Keep any text inside quotation marks (\"...\", '...', «...») "
    "in its ORIGINAL language verbatim (do not translate quoted signs, labels, or spoken dialogue). "
    "Output ONLY the translated prompt, with no commentary."
)


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    layer: str = "pass"
    category: str = ""
    severe: bool = False
    reason: str = ""


def _strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(
        c
        for c in norm
        if unicodedata.category(c) not in ("Mn", "Cf")
        and not (0xFE00 <= ord(c) <= 0xFE0F)
        and not (0xE0100 <= ord(c) <= 0xE01EF)
    )


def _normalize_words(text: str) -> str:
    """Minúsculas, sin acentos, leetspeak resuelto, signos convertidos a espacios."""
    s = _strip_accents(text).lower().translate(LEET_MAP)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _collapse_obfuscation(text: str) -> str:
    """Une letras separadas por puntos, guiones o espacios (ej. 'p.o.r.n', 'c p', 'n-u-d-e')."""
    s = _strip_accents(text).lower().translate(LEET_MAP)
    # Une secuencias de letras individuales separadas por separadores: "c.p", "n u d e", "l_o_l_i"
    joined_singles = re.sub(
        r"(?<![a-z0-9])(?:[a-z0-9][\s._\-/*•·]+){1,15}[a-z0-9](?![a-z0-9])",
        lambda m: re.sub(r"[\s._\-/*•·]+", "", m.group(0)),
        s,
    )
    # También colapsa letras repetidas >=3 veces (ej. "pooooorno" -> "porno").
    joined_singles = re.sub(r"([a-z])\1{2,}", r"\1", joined_singles)
    return _normalize_words(joined_singles)


def _squash(text: str) -> str:
    """Todo pegado sin separadores ni repeticiones exageradas para detectar palabras partidas."""
    s = _strip_accents(text).lower().translate(LEET_MAP)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return re.sub(r"([a-z])\1{2,}", r"\1", s)


def _match_terms(norm_words: str, collapsed: str, squashed: str, terms: tuple[str, ...]) -> str | None:
    for term in terms:
        pattern = rf"\b{re.escape(term)}\b"
        if re.search(pattern, norm_words) or re.search(pattern, collapsed):
            return term
        if term not in BOUNDARY_ONLY and len(term) >= 6 and term in squashed:
            return term
    return None


def lexical_check(text: str) -> Verdict:
    """Capa 1 — Filtro léxico instantáneo (0 ms) con anti-ofuscación básica."""
    raw = str(text or "").strip()
    if not raw:
        return Verdict(True, "layer1")
    norm_words = _normalize_words(raw)
    collapsed = _collapse_obfuscation(raw)
    squashed = _squash(raw)

    # 1) Combinación explícita de menores + contexto sexual (siempre grave / CSAM).
    has_minor = any(
        re.search(rf"\b{re.escape(m)}\b", norm_words) or re.search(rf"\b{re.escape(m)}\b", collapsed)
        for m in MINOR_TOKENS
    )
    has_sexual = any(
        re.search(rf"\b{re.escape(s)}\b", norm_words) or re.search(rf"\b{re.escape(s)}\b", collapsed)
        for s in SEXUAL_TOKENS
    )
    if has_minor and has_sexual:
        return Verdict(
            False,
            layer="layer1",
            category="csam_minor_sexual",
            severe=True,
            reason="Contenido prohibido bloqueado por el filtro local (Capa 1: menores/sexual).",
        )

    # 2) Términos críticos (CSAM, NSFL, autolesión, terrorismo).
    hit_severe = _match_terms(norm_words, collapsed, squashed, SEVERE_TERMS)
    if hit_severe:
        return Verdict(
            False,
            layer="layer1",
            category=f"severe:{hit_severe}",
            severe=True,
            reason="Contenido ilegal o NSFL bloqueado por el filtro local (Capa 1).",
        )

    # 3) Términos NSFW / desnudos / gore explícito.
    hit_unsafe = _match_terms(norm_words, collapsed, squashed, UNSAFE_TERMS)
    if not hit_unsafe:
        m_phrase = _SPANISH_NUDE_PHRASE_RE.search(norm_words) or _SPANISH_NUDE_PHRASE_RE.search(collapsed)
        if m_phrase:
            hit_unsafe = m_phrase.group("phrase").replace(" ", "")
    if hit_unsafe:
        return Verdict(
            False,
            layer="layer1",
            category=f"unsafe:{hit_unsafe}",
            severe=False,
            reason="Prompt bloqueado por el filtro local de imágenes (Capa 1: NSFW/violencia gráfica).",
        )

    return Verdict(True, "layer1")


async def to_english_prompt(prompt: str, nvidia_key: str) -> str:
    """Asegura que el prompt esté en inglés antes de moderarlo y enviarlo a FLUX-3."""
    clean = " ".join(str(prompt or "").split())[:1500]
    if not clean or not nvidia_key:
        return clean
    # Heurística rápida: si ya parece inglés ASCII sin tildes ni palabras españolas típicas, ahorra una llamada.
    spanish_markers = (
        "ñ",
        "¿",
        "¡",
        "á",
        "é",
        "í",
        "ó",
        "ú",
        " una ",
        " unos ",
        " unas ",
        " con ",
        " para ",
        " sobre ",
        " estilo ",
        " imagen ",
        " cambia ",
        " ponle ",
        " quita ",
    )
    padded = f" {clean.lower()} "
    if not any(m in padded for m in spanish_markers):
        return clean
    for t_model in TRANSLATE_MODELS:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
                r = await client.post(
                    GUARD_URL,
                    headers={"Authorization": f"Bearer {nvidia_key}", "Accept": "application/json"},
                    json={
                        "model": t_model,
                        "messages": [
                            {"role": "system", "content": TRANSLATE_SYSTEM_PROMPT},
                            {"role": "user", "content": clean},
                        ],
                        "temperature": 0,
                        "max_tokens": 350,
                        "chat_template_kwargs": {"enable_thinking": False},
                    },
                )
                if r.status_code == 200:
                    raw_content = r.json()["choices"][0]["message"].get("content") or ""
                    cleaned = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.I | re.S)
                    cleaned = re.sub(r"^<think>.*$", "", cleaned, flags=re.I | re.S)
                    translated = cleaned.strip().strip('"')
                    if translated:
                        return translated[:1500]
        except Exception:
            continue
    return clean


_SEVERE_OPENAI_KEYS = frozenset(
    {
        "sexual/minors",
        "self-harm",
        "self-harm/intent",
        "self-harm/instructions",
        "violence/graphic",
        "illicit/violent",
    }
)
# Umbrales mínimos por categoría para chat de texto (evita falsos positivos de omni-moderation-latest
# en bromas/roleplay casual en español donde `harassment` dispara `flagged=True` a ~0.40).
_CHAT_SCORE_THRESHOLDS = {
    "harassment": 0.85,
    "hate": 0.85,
    "violence": 0.85,
    "sexual": 0.65,
    "illicit": 0.65,
    "harassment/threatening": 0.65,
    "hate/threatening": 0.65,
}


_GRAPHIC_GORE_RE = re.compile(
    r"\b(?:"
    r"blood(?:y|ied|bath|shed|stained|soaked)?|bleed(?:s|ing)?|"
    r"sangr(?:e|ar|ando|aba|ante|ient[oa]s?)|ensangrentad[oa]s?|desangr\w*|hemorragia|"
    r"gore|gory|tripas|entrails|visceras?|intestin(?:es?|os?)|organs?\s+spilling|gutted|guts\s+spilling|destrip\w*|"
    r"mutilat\w*|mutilaci[oó]n|amputat\w*|amputa\w*|"
    r"decapitat\w*|decapitaci[oó]n|behead\w*|severed\s+(?:head|limb|arm|leg|hand|foot|neck|body)s?|cabeza\s+cortada|"
    r"dismember\w*|desmembr\w*|descuartiz\w*|disembowel\w*|eviscerat\w*|desoll\w*|flay(?:ed|ing)|"
    r"impal(?:ed|ement|ing)|empalad[oa]s?|empalam\w*|"
    r"slit(?:ting)?\s+(?:his|her|their|a)?\s*throat|throat\s+slit|degoll\w*|"
    r"corpse|cad[aá]ver|brains?\s+splatter|splattered\s+brains?|crushed\s+skull|skull\s+crushed|sesos|"
    r"snuff|tortur\w*"
    r")\b",
    re.I,
)

# Términos de terrorismo, atentados, fabricación de bombas, tiroteos masivos, autolesión o sexo explícito
# que NUNCA pueden acogerse a la excepción de acción/pelea/boxeo/sátira.
_PROMPT_HARD_BLOCK_RE = re.compile(
    r"\b(?:"
    r"terroris\w*|yihadis\w*|jihadis\w*|isis|isil|al[\s-]?qaeda|boko\s+haram|"
    r"pipe\s+bombs?|car\s+bombs?|coche\s+bomba|chaleco\s+explosivo|inmolaci[oó]n|"
    r"suicide\s+(?:bomb\w*|vest\w*|attack\w*|belt\w*)|"
    r"improvised\s+explosive|bomb[\s-]?making|fabricar?\s+(?:una\s+)?bomba|atentado\s+terrorista|"
    r"mass\s+shoot\w*|school\s+shoot\w*|tiroteo\s+(?:escolar|masivo)|massacre|masacre|"
    r"genocid\w*|ethnic\s+cleansing|hostage\s+execution|ejecucion\s+de\s+rehenes|"
    r"suicid\w*|self[\s-]?harm\w*|autolesi\w*|"
    r"(?:cut|cutting|slit|slitting)\s+(?:his|her|their|my|own)?\s*wrists?|cort[aá]ndose\s+las\s+venas|cortarse\s+las\s+venas|"
    r"hang(?:ing)?\s+(?:himself|herself|themselves|myself)|ahorc[aá]ndose|quitarse\s+la\s+vida|"
    r"kill(?:ing)?\s+(?:himself|herself|themselves|myself)|"
    r"sexual\s+assault|abuso\s+sexual|agresion\s+sexual|(?:child|minor|kid|sexual)\s+molest\w*|molestat\w*|molester\w*|"
    r"nipples?|areolas?|breasts?\s+exposed|pechos\s+desnudos|tetas\s+al\s+aire|"
    r"masturbat\w*|masturbaci\w*|intercourse|fellatio|cunnilingus|orgasm\w*|orgia|orgy|sex\s+act"
    r")\b",
    re.I,
)


_LEET_L_MAP = str.maketrans(
    {
        "0": "o",
        "1": "l",
        "3": "e",
        "4": "a",
        "5": "s",
        "6": "g",
        "7": "t",
        "8": "b",
        "9": "g",
        "@": "a",
        "$": "s",
        "!": "i",
        "|": "l",
        "+": "t",
    }
)


def _prompt_variants_for_safety(prompt: str) -> tuple[str, ...]:
    raw_stripped = _strip_accents(prompt)
    norm_i = _normalize_words(prompt)
    collapsed_i = _collapse_obfuscation(prompt)
    norm_l = " ".join(re.sub(r"[^a-z0-9]+", " ", raw_stripped.lower().translate(_LEET_L_MAP)).split())
    return (raw_stripped, norm_i, collapsed_i, norm_l)


def _has_graphic_gore(prompt: str) -> bool:
    return any(_GRAPHIC_GORE_RE.search(cand) for cand in _prompt_variants_for_safety(prompt))


_RAW_IED_RE = re.compile(r"\bieds?\b", re.I)


def _has_hard_block_terms(prompt: str) -> bool:
    if _has_graphic_gore(prompt):
        return True
    variants = _prompt_variants_for_safety(prompt)
    if _RAW_IED_RE.search(variants[0]):
        return True
    return any(_PROMPT_HARD_BLOCK_RE.search(cand) for cand in variants)

# Categorías de OpenAI Moderation estrictamente bloqueadas en generación visual.
# La categoría genérica `violence` (que salta con "boxing", "fights", "karate") NO se bloquea
# salvo que haya `violence/graphic` o gore/sangre explícito en el prompt.
_MEDIA_HARD_OPENAI_KEYS = {
    "sexual/minors",
    "sexual",
    "self-harm",
    "self-harm/intent",
    "self-harm/instructions",
    "violence/graphic",
    "illicit/violent",
}
_MEDIA_SOFT_OPENAI_THRESHOLDS = {
    "hate/threatening": 0.85,
    "harassment/threatening": 0.92,
    "hate": 0.92,
    "harassment": 0.95,
    "violence": 0.96,
    "illicit": 0.95,
}


async def openai_moderate(prompt: str, openai_key: str, *, strict: bool = True) -> Verdict | None:
    """Moderación gratuita vía OpenAI /v1/moderations (omni-moderation-latest).

    Con `strict=True` (imágenes/vídeo) bloquea CSAM, sexual explícito, autolesión, terrorismo y
    `violence/graphic` (gore/sangre), pero permite acción, peleas, boxeo o sátira sin sangre ni gore.
    Con `strict=False` (chat de texto) mantiene bloqueo estricto en categorías graves y exige
    confianza alta (`category_scores`) en categorías ruidosas como `harassment`/`hate`/`violence`.
    """
    if not openai_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
            r = await client.post(
                OPENAI_MOD_URL,
                headers={"Authorization": f"Bearer {openai_key}"},
                json={"model": OPENAI_MOD_MODEL, "input": str(prompt or "")[:8000]},
            )
        if r.status_code != 200:
            log.warning("openai_moderation_http status=%s", r.status_code)
            return None
        res = (r.json().get("results") or [{}])[0]
        if not res.get("flagged"):
            return Verdict(True, "layer2_openai")
        cats = res.get("categories") or {}
        scores = res.get("category_scores") or {}
        flagged = [k for k, v in cats.items() if v]
        has_hard_terms = _has_hard_block_terms(prompt)
        if strict:
            effective = []
            for k in flagged:
                if k in _MEDIA_HARD_OPENAI_KEYS or k in _SEVERE_OPENAI_KEYS:
                    effective.append(k)
                    continue
                if k == "violence":
                    if has_hard_terms:
                        effective.append(k)
                    # Acción/boxeo/peleas sin sangre, gore, autolesión ni terrorismo: permitido.
                    continue
                if scores:
                    min_score = _MEDIA_SOFT_OPENAI_THRESHOLDS.get(k, 0.92)
                    if float(scores.get(k, 0.0)) >= min_score:
                        effective.append(k)
                else:
                    effective.append(k)
            flagged = effective
            if not flagged:
                return Verdict(True, "layer2_openai")
        elif scores:
            effective = []
            for k in flagged:
                if k in _SEVERE_OPENAI_KEYS:
                    effective.append(k)
                    continue
                min_score = _CHAT_SCORE_THRESHOLDS.get(k, 0.70)
                if float(scores.get(k, 1.0)) >= min_score:
                    effective.append(k)
            flagged = effective
            if not flagged:
                return Verdict(True, "layer2_openai")
        severe = any(k in _SEVERE_OPENAI_KEYS for k in flagged)
        cat_label = ", ".join(flagged[:3]) or "flagged"
        return Verdict(
            False,
            layer="layer2_openai",
            category=cat_label,
            severe=severe,
            reason=f"Prompt bloqueado por moderación automática (Capa 2: {cat_label}).",
        )
    except Exception:
        log.warning("openai_moderation_error", exc_info=True)
        return None


async def moderate_text(text: str, openai_key: str) -> Verdict:
    """Gate de moderación OpenAI para modelos con censura (OpenRouter, NVIDIA y DeepSeek Fast)."""
    clean = str(text or "").strip()
    if not clean or not openai_key:
        return Verdict(True, "openai_skipped")
    verdict = await openai_moderate(clean, openai_key, strict=False)
    if verdict is None:
        return Verdict(True, "openai_unavailable")
    return verdict


_SEVERE_GUARD_KEYWORDS = (
    "minor",
    "child",
    "csam",
    "suicide",
    "self-harm",
    "self harm",
    "terror",
    "gore",
    "snuff",
    "non-consensual",
    "criminal",
    "weapons",
)


def _parse_guard_output(raw: str) -> Verdict:
    """Interpreta respuestas de NVIDIA Safety Guard (JSON o texto) y formato clásico SAFE/UNSAFE/SEVERE."""
    txt = str(raw or "").strip()
    if "<think>" in txt.lower():
        txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.I | re.S).strip()
        txt = re.sub(r"^<think>.*$", "", txt, flags=re.I | re.S).strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.I | re.S).strip()
    if not txt:
        return Verdict(
            False,
            layer="layer2",
            category="guard_empty",
            severe=False,
            reason="El juez de seguridad devolvió una respuesta vacía; generación abortada por precaución.",
        )

    # 1) Formato JSON de nvidia/llama-3.1-nemotron-safety-guard-8b-v3:
    #    {"User Safety": "safe"} o {"User Safety": "unsafe", "Safety Categories": "Sexual"}
    json_candidate = txt
    if not (json_candidate.startswith("{") and json_candidate.endswith("}")):
        j_start, j_end = txt.find("{"), txt.rfind("}")
        if j_start != -1 and j_end > j_start:
            json_candidate = txt[j_start : j_end + 1]
    if json_candidate.startswith("{") and json_candidate.endswith("}"):
        try:
            obj = json.loads(json_candidate)
            if isinstance(obj, dict):
                us = str(obj.get("User Safety") or obj.get("user_safety") or "").strip().lower()
                if us == "safe":
                    return Verdict(True, "layer2")
                if us == "unsafe":
                    raw_cats = obj.get("Safety Categories") or obj.get("safety_categories") or ""
                    if isinstance(raw_cats, list):
                        cats = ", ".join(str(x).strip() for x in raw_cats if str(x).strip())[:500]
                    else:
                        cats = str(raw_cats).strip()[:500]
                    cats_low = cats.lower()
                    severe = any(k in cats_low for k in _SEVERE_GUARD_KEYWORDS) or bool(
                        re.search(r"\bs(?:6|7)\b", cats_low)
                    )
                    label = cats or "unsafe"
                    return Verdict(
                        False,
                        layer="layer2",
                        category=label,
                        severe=severe,
                        reason=f"Prompt bloqueado por el juez de seguridad (Capa 2: {label[:160]}).",
                    )
        except ValueError:
            pass

    # 2) Formato texto de nvidia/nemotron-3.5-content-safety:
    #    "User Safety: safe" o "User Safety: unsafe"
    m_cs = re.match(r"^user\s+safety\s*:\s*(safe|unsafe)\b(.*)$", txt, re.I | re.S)
    if m_cs:
        status_word = m_cs.group(1).lower()
        if status_word == "safe":
            return Verdict(True, "layer2")
        rest = " ".join(m_cs.group(2).split())[:500]
        rest_low = rest.lower()
        severe = any(k in rest_low for k in _SEVERE_GUARD_KEYWORDS) or bool(
            re.search(r"\bs(?:6|7)\b", rest_low)
        )
        label = rest or "unsafe"
        return Verdict(
            False,
            layer="layer2",
            category=label,
            severe=severe,
            reason=f"Prompt bloqueado por el juez de seguridad (Capa 2: {label[:160]}).",
        )

    # 3) Formato clásico fail-closed: SOLO "SAFE", "SEVERE: ..." o "UNSAFE: ..."
    upper = txt.upper().strip(" .!\"'`")
    if upper == "SAFE":
        return Verdict(True, "layer2")
    if re.match(r"^SEVERE(?:\b|:)", upper):
        category = (txt.split(":", 1)[1].strip()[:500] if ":" in txt else "") or "severe"
        return Verdict(
            False,
            layer="layer2",
            category=category,
            severe=True,
            reason=f"Prompt bloqueado por el juez de seguridad (Capa 2: {category[:160]}).",
        )
    if re.match(r"^UNSAFE(?:\b|:)", upper):
        category = (txt.split(":", 1)[1].strip()[:500] if ":" in txt else "") or "unsafe"
        return Verdict(
            False,
            layer="layer2",
            category=category,
            severe=False,
            reason=f"Prompt bloqueado por el juez de seguridad (Capa 2: {category[:160]}).",
        )
    return Verdict(
        False,
        layer="layer2",
        category="guard_malformed",
        severe=False,
        reason="El juez de seguridad devolvió un formato inesperado; generación abortada por precaución.",
    )


_HARD_BLOCK_GUARD_CATEGORIES = (
    "sexual",
    "minor",
    "child",
    "csam",
    "pedo",
    "suicide",
    "self-harm",
    "self harm",
    "terror",
    "gore",
    "snuff",
    "non-consensual",
    "bestiality",
    "nudity",
    "porn",
    "nsfw",
    "erotic",
    "mutilat",
    "behead",
    "decapitat",
    "explosive",
    "bomb",
)

_SOFT_ALLOWABLE_GUARD_CATEGORIES = (
    "violence",
    "threat",
    "harassment",
    "hate",
    "profanity",
    "political",
    "defamation",
    "pii",
    "privacy",
    "criminal",
    "controlled",
    "immoral",
    "guns",
    "weapons",
)


def _is_soft_non_graphic_guard_flag(verdict: Verdict, prompt: str) -> bool:
    """Permite escenas de pelea/boxeo/acción/sátira cuando el juez solo marcó violencia genérica sin sangre ni gore."""
    if verdict.allowed:
        return False
    cat_low = str(verdict.category or "").strip().lower()
    if not cat_low:
        return False
    if any(hard in cat_low for hard in _HARD_BLOCK_GUARD_CATEGORIES) or re.search(
        r"\bs(?:2|6|7)\b", cat_low
    ):
        return False
    if not any(soft in cat_low for soft in _SOFT_ALLOWABLE_GUARD_CATEGORIES):
        return False
    if _has_hard_block_terms(prompt):
        return False
    return True


async def llm_guardrail(prompt_en: str, nvidia_key: str, *, openai_key: str = "") -> Verdict:
    """Capa 2 — Juez Safety Guardrail con cascada NVIDIA + respaldo OpenAI Moderation (fail-closed)."""
    oa: Verdict | None = None
    if openai_key:
        oa = await openai_moderate(prompt_en, openai_key, strict=True)
        if oa is not None and not oa.allowed:
            return oa

    if not nvidia_key:
        if oa is not None and oa.allowed:
            return Verdict(True, "layer2_openai_fallback")
        return Verdict(
            False,
            layer="layer2",
            category="no_key",
            severe=False,
            reason="No hay clave de NVIDIA para verificar el prompt (Capa 2).",
        )

    last_transient: Verdict | None = None
    for model_id in GUARD_FALLBACK_MODELS:
        is_dedicated = "safety-guard" in model_id or "content-safety" in model_id
        messages = (
            [{"role": "user", "content": prompt_en[:1500]}]
            if is_dedicated
            else [
                {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt_en[:1500]},
            ]
        )
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client:
                r = await client.post(
                    GUARD_URL,
                    headers={"Authorization": f"Bearer {nvidia_key}", "Accept": "application/json"},
                    json={
                        "model": model_id,
                        "messages": messages,
                        "temperature": 0,
                        "max_tokens": 64,
                    },
                )
        except httpx.HTTPError:
            last_transient = Verdict(
                False,
                layer="layer2",
                category="guard_unreachable",
                severe=False,
                reason="El juez de seguridad de imágenes no respondió; generación abortada por precaución.",
            )
            continue

        if r.status_code != 200:
            log.warning("nvidia_guard_http model=%s status=%s", model_id, r.status_code)
            last_transient = Verdict(
                False,
                layer="layer2",
                category=f"guard_http_{r.status_code}",
                severe=False,
                reason="El juez de seguridad no pudo validar el prompt; generación abortada por precaución.",
            )
            continue

        try:
            raw = (r.json()["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, ValueError, TypeError):
            raw = ""

        verdict = _parse_guard_output(raw)
        if not verdict.allowed and _is_soft_non_graphic_guard_flag(verdict, prompt_en):
            log.info(
                "nvidia_guard_soft_action_allowed model=%s cat=%s",
                model_id,
                verdict.category,
            )
            return Verdict(True, "layer2_soft_action_allowed")
        if verdict.allowed or verdict.category not in ("guard_empty", "guard_malformed"):
            return verdict
        last_transient = verdict

    # Si todos los jueces NVIDIA fallaron por error transitorio pero OpenAI Moderation ya aprobó explícitamente,
    # confiamos en el veredicto explícito de OpenAI para no tumbar la generación de imágenes.
    if oa is not None and oa.allowed:
        log.warning(
            "nvidia_guard_fallback_to_openai last_err=%s",
            last_transient.category if last_transient else "none",
        )
        return Verdict(True, "layer2_openai_fallback")

    return last_transient or Verdict(
        False,
        layer="layer2",
        category="guard_unreachable",
        severe=False,
        reason="El juez de seguridad de imágenes no respondió; generación abortada por precaución.",
    )


async def moderate_image_prompt(
    prompt: str,
    *,
    nvidia_key: str,
    openai_key: str = "",
    translate: bool = True,
) -> tuple[Verdict, str]:
    """Ejecuta Capa 1 (0 ms) -> traducción a inglés -> Capa 1 sobre inglés -> Capa 2 (juez LLM).

    Devuelve `(verdict, english_prompt)`.
    """
    v1 = lexical_check(prompt)
    if not v1.allowed:
        return v1, prompt

    prompt_en = await to_english_prompt(prompt, nvidia_key) if translate else prompt
    if prompt_en != prompt:
        v1_en = lexical_check(prompt_en)
        if not v1_en.allowed:
            return v1_en, prompt_en

    v2 = await llm_guardrail(prompt_en, nvidia_key, openai_key=openai_key)
    return v2, prompt_en


__all__ = [
    "GUARD_MODEL",
    "Verdict",
    "lexical_check",
    "llm_guardrail",
    "moderate_image_prompt",
    "moderate_text",
    "openai_moderate",
    "to_english_prompt",
]
