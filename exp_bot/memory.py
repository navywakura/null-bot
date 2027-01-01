"""Perfil de estilo por usuario, leído del historial visible y cacheado en SQLite."""

import re
from collections import Counter

import discord

from .prompts import INSULTS

STOP = set(
    """de la que el en y a los del se las por un para con no una su al lo como más pero sus le ya o
    este sí porque esta entre cuando muy sin sobre también me hasta hay donde quien desde todo nos
    durante todos uno les ni contra otros ese eso ante ellos e esto mí antes algunos qué unos yo otro
    otras otra él tanto esa estos mucho quienes nada muchos cual poco ella estar estas algunas algo
    nosotros mi mis tú te ti tu tus ellas nosotras vosostros vosostras os mío mía míos mías tuyo tuya
    tuyos tuyas suyo suya suyos suyas nuestro nuestra nuestros nuestras vuestro vuestra vuestros vuestras
    esos esas estoy estás está estamos estáis están esté estés estemos estéis estén estaré estarás estará
    estaremos estaréis estarán estaría estarías estaríamos estaríais estarían estaba estabas estábamos
    estabais estaban estuve estuviste estuvo estuvimos estuvisteis estuvieron estuviera estuvieras
    estuviéramos estuvierais estuvieran estuviese estuvieses estuviésemos estuvieseis estuviesen
    estando estado estada estados estadas estad he has ha hemos habéis han haya hayas hayamos hayáis
    hayan habré habrás habrá habremos habréis habrán habría habrías habríamos habríais habrían había
    habías habíamos habíais habían hube hubiste hubo hubimos hubisteis hubieron hubiera hubieras
    hubiéramos hubierais hubieran hubiese hubieses hubiésemos hubieseis hubiesen habiendo habido habida
    habidos habidas soy eres es somos sois son sea seas seamos seáis sean seré serás será seremos seréis
    serán sería serías seríamos seríais serían era eras éramos erais eran fui fuiste fue fuimos fuisteis
    fueron fuera fueras fuéramos fuerais fueran fuese fueses fuésemos fueseis fuesen siendo sido tengo
    tienes tiene tenemos tenéis tienen tenga tengas tengamos tengáis tengan tendré tendrás tendrá
    tendremos tendréis tendrán tendría tendrías tendríamos tendríais tendrían tenía tenías teníamos
    teníais tenían tuve tuviste tuvo tuvimos tuvisteis tuvieron tuviera tuvieras tuviéramos tuvierais
    tuvieran tuviese tuvieses tuviésemos tuvieseis tuviesen teniendo tenido tenida tenidos tenidas tened""".split()
)
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
WORD = re.compile(r"[a-záéíóúñü]{3,}")


def _clean(text):
    text = re.sub(r"<@!?\d+>", "", text or "")
    text = re.sub(r"https?://\S+", " ", text)
    return " ".join(text.split()).strip()


def traits(messages):
    """Rasgos baratos y explicables; sin llamadas al modelo."""
    msgs = [m for m in (_clean(x) for x in messages) if m and not m.startswith(("/", "rx ask"))]
    if not msgs:
        return None
    words = [len(m.split()) for m in msgs]
    lower = sum(1 for m in msgs if m == m.lower())
    upper = sum(1 for m in msgs if m[:1].isupper())
    emojis = sum(1 for m in msgs if EMOJI.search(m))
    bangs = sum(1 for m in msgs if "!" in m)
    questions = sum(1 for m in msgs if "?" in m)
    letters = sum(1 for m in msgs for c in m if c.isalpha())
    caps = sum(1 for m in msgs for c in m if c.isupper())
    shouting = sum(
        1 for m in msgs if any(re.search(rf"\b{re.escape(w)}\b", m.lower()) for w in INSULTS)
    )
    freq = Counter(w for m in msgs for w in WORD.findall(m.lower()) if w not in STOP)
    n = len(msgs)
    lines = [f"mensajes analizados: {n}", f"palabras por mensaje: {sum(words) / n:.1f}"]
    if lower / n > 0.7:
        lines.append("escribe casi todo en minúsculas")
    if upper / n > 0.7:
        lines.append("empieza frases con mayúscula")
    if emojis / n > 0.25:
        lines.append("usa emojis a menudo")
    if bangs / n > 0.25:
        lines.append("abusa de las exclamaciones")
    if questions / n > 0.5:
        lines.append("pregunta mucho")
    if letters and caps / letters > 0.6:
        lines.append("suele escribir en mayúsculas")
    if shouting / n > 0.3:
        lines.append("insulta a menudo")
    if sum(words) / n > 25:
        lines.append("se explaya")
    elif sum(words) / n < 6:
        lines.append("escribe telegráfico")
    common = [w for w, c in freq.most_common(8) if c > 1]
    if common:
        lines.append("palabras que repite: " + ", ".join(common))
    samples = sorted(msgs, key=len, reverse=True)[:3] + msgs[-7:]
    seen, picked = set(), []
    for s in samples:
        key = s.lower()[:40]
        if key in seen:
            continue
        seen.add(key)
        picked.append(s[:140])
    lines.append("muestras:")
    lines += [f"- {s}" for s in picked[:8]]
    return "\n".join(lines)


async def collect(channel, uid, guild=None, *, per_channel=120, extra_channels=4):
    """Lee el canal actual y algunos más del servidor donde el bot pueda leer."""
    texts = []
    history = getattr(channel, "history", None)
    if history is not None:
        try:
            async for m in history(limit=per_channel):
                if m.author.id == uid and not m.author.bot:
                    texts.append(m.content)
        except (discord.HTTPException, AttributeError, TypeError):
            pass
    me = getattr(guild, "me", None) if guild is not None else None
    if me is not None:
        count = 0
        for ch in getattr(guild, "text_channels", []):
            if count >= extra_channels or getattr(ch, "id", None) == getattr(channel, "id", None):
                continue
            perms = getattr(ch, "permissions_for", None)
            if perms is None or not perms(me).read_message_history:
                continue
            count += 1
            try:
                async for m in ch.history(limit=60):
                    if m.author.id == uid and not m.author.bot:
                        texts.append(m.content)
            except (discord.HTTPException, AttributeError, TypeError):
                continue
    return traits(texts)


def prompt_block(style, memories):
    parts = []
    if memories:
        parts.append("MEMORIA DEL USUARIO (datos que ya te contó):\n" + "\n".join(f"- {m}" for m in memories))
    if style:
        parts.append(
            "CÓMO ESCRIBE ESTE USUARIO (solo referencia de contexto; mantén siempre español castellano "
            "neutro de España y nunca imites voseo ni acentos extranjeros):\n" + style
        )
    if parts:
        parts.append(
            "Usa la memoria cuando venga a cuento sin recitarla. Si detectas un dato nuevo y duradero "
            "(nombre, ciudad, trabajo, gustos, proyectos), guárdalo con remember."
        )
    return "\n\n".join(parts)


def profile_block(store, uid):
    """Ficha de otro usuario para que el bot pueda hablar de él con datos."""
    name = store.display_name(uid)
    memories = store.memories(uid, limit=15)
    style = store.style(uid, max_age=7 * 86400)
    if not (name or memories or style):
        return None
    parts = [f"usuario {uid}" + (f" (@{name})" if name else "")]
    if memories:
        parts.append("lo que sabemos de él/ella:\n" + "\n".join(f"- {m}" for m in memories))
    if style:
        parts.append("cómo escribe:\n" + style)
    return "\n".join(parts)
