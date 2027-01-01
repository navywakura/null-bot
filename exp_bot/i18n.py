"""Internacionalización (Español, English, Français, 中文, 日本語, Português, Deutsch) para el sistema del bot, CoT y la IA."""

from .i18n_locales import (
    EXTRA_NOTE_LABELS,
    EXTRA_PREFIX_COMMANDS,
    EXTRA_STRINGS,
    translate_progress_event,
)

LANGS = ("es", "en", "fr", "zh", "ja", "pt", "de")
LANG_LABELS = {
    "es": "Español",
    "en": "English",
    "fr": "Français",
    "zh": "中文 (简体)",
    "ja": "日本語",
    "pt": "Português",
    "de": "Deutsch",
}

# Comandos con prefijo según idioma del servidor (el primero es el nombre principal mostrado en /help).
PREFIX_COMMANDS = {
    "es": {
        "ask": ("ask", "preguntar"),
        "modelo": ("modelo",),
        "tono": ("tono",),
        "perfil": ("perfil",),
        "memoria": ("memoria",),
        "olvida": ("olvida", "olvidar"),
        "help": ("ayuda", "help"),
        "ping": ("ping",),
        "stats": ("stats", "estadisticas"),
        "setup": ("setup", "configurar"),
        "stream": ("stream",),
        "mimic": ("mimic", "mmc"),
        "purge": ("purge", "clean"),
    },
    "fr": {
        "ask": ("ask", "demander"),
        "modelo": ("modele", "modèle"),
        "tono": ("ton",),
        "perfil": ("profil",),
        "memoria": ("memoire", "mémoire"),
        "olvida": ("oublie", "oublier"),
        "help": ("aide", "help"),
        "ping": ("ping",),
        "stats": ("stats", "statistiques"),
        "setup": ("setup", "configurer"),
        "stream": ("stream",),
        "mimic": ("mimic", "mmc"),
        "purge": ("purge", "clean"),
    },
    "en": {
        "ask": ("ask",),
        "modelo": ("model",),
        "tono": ("tone",),
        "perfil": ("profile",),
        "memoria": ("memory",),
        "olvida": ("forget",),
        "help": ("help",),
        "ping": ("ping",),
        "stats": ("stats",),
        "setup": ("setup",),
        "stream": ("stream",),
        "mimic": ("mimic", "mmc"),
        "purge": ("purge", "clean"),
    },
}


def resolve_prefix_command(lang: str, word: str) -> str | None:
    """Devuelve la clave canónica del comando si `word` corresponde al idioma del servidor."""
    code = normalize_lang(lang)
    w = str(word or "").strip().lower()
    if not w:
        return None
    for canonical, aliases in PREFIX_COMMANDS[code].items():
        if w in aliases:
            return canonical
    return None


def primary_prefix_cmd(lang: str, canonical: str) -> str:
    code = normalize_lang(lang)
    return PREFIX_COMMANDS[code].get(canonical, (canonical,))[0]


def normalize_lang(lang) -> str:
    code = str(lang or "es").strip().lower()[:2]
    return code if code in LANGS else "es"


NOTE_LABELS = {
    "es": {
        "web": "SearXNG",
        "noticias": "API Google News",
        "wikipedia": "API Wikipedia",
        "arxiv": "API arXiv",
        "cripto": "API Binance",
        "anime": "API AniList",
        "lectura": "API r.jina.ai",
        "imagen": "visión NVIDIA",
        "imagen generada": "imagen NVIDIA FLUX-3",
        "imagen editada": "edición NVIDIA",
        "imagen editada gemini": "edición Gemini Image",
        "gráfica": "gráfica Binance",
        "tavily": "API Tavily",
        "imagenes web": "API imágenes web",
        "python local": "Python local",
        "youtube": "YouTube",
        "github": "API GitHub",
        "finanzas": "Mercados",
        "futbol": "API football-data.org",
        "comunidad": "HN/Reddit",
        "clima": "Open-Meteo",
        "mapa": "API Mapas",
        "inkamaps": "API InkaMaps",
        "documento": "Documento",
        "archivo": "Entregable",
        "verificado": "Doble verificación",
        "hilo": "Hilo /agent",
        "modo medium": "Agente medium",
        "modo high": "Agente high",
        "moderación OpenAI": "API OpenAI Moderation",
        "compactado": "DM compactado",
        "deep web": "API Onion",
    },
    "fr": {
        "web": "SearXNG",
        "noticias": "API Google News",
        "wikipedia": "API Wikipédia",
        "arxiv": "API arXiv",
        "cripto": "API Binance",
        "anime": "API AniList",
        "lectura": "API r.jina.ai",
        "imagen": "vision NVIDIA",
        "imagen generada": "image NVIDIA FLUX-3",
        "imagen editada": "édition NVIDIA",
        "imagen editada gemini": "édition Gemini Image",
        "gráfica": "graphique",
        "tavily": "API Tavily",
        "imagenes web": "API images web",
        "python local": "Python local",
        "youtube": "YouTube",
        "github": "API GitHub",
        "finanzas": "API Yahoo Finance / Stooq",
        "futbol": "API football-data.org",
        "comunidad": "HN/Reddit",
        "clima": "Open-Meteo",
        "mapa": "API Cartes",
        "inkamaps": "API InkaMaps",
        "documento": "Document",
        "archivo": "Fichier",
        "verificado": "Double vérification",
        "hilo": "Fil /agent",
        "modo medium": "Agent medium",
        "modo high": "Agent high",
        "moderación OpenAI": "API OpenAI Moderation",
        "compactado": "MP compacté",
        "deep web": "API Onion",
    },
    "en": {
        "web": "SearXNG",
        "noticias": "Google News API",
        "wikipedia": "Wikipedia API",
        "arxiv": "arXiv API",
        "cripto": "Binance API",
        "anime": "AniList API",
        "lectura": "r.jina.ai API",
        "imagen": "NVIDIA vision",
        "imagen generada": "NVIDIA FLUX-3 image",
        "imagen editada": "NVIDIA edit",
        "imagen editada gemini": "Gemini Image edit",
        "gráfica": "chart",
        "tavily": "Tavily API",
        "imagenes web": "Web images API",
        "python local": "Local Python",
        "youtube": "YouTube",
        "github": "GitHub API",
        "finanzas": "Yahoo Finance / Stooq API",
        "futbol": "football-data.org API",
        "comunidad": "HN/Reddit",
        "clima": "Open-Meteo",
        "mapa": "Maps API",
        "inkamaps": "InkaMaps API",
        "documento": "Document",
        "archivo": "Export",
        "verificado": "Double check",
        "hilo": "/agent thread",
        "modo medium": "Agent medium",
        "modo high": "Agent high",
        "moderación OpenAI": "OpenAI Moderation API",
        "compactado": "DM compacted",
        "deep web": "Onion API",
    },
}


def note_label(lang: str, key: str) -> str:
    code = normalize_lang(lang)
    return NOTE_LABELS[code].get(key) or NOTE_LABELS["es"].get(key, key)


STRINGS = {
    "es": {
        "guild_not_allowed": "Este bot solo se puede usar en el servidor {allowed}, por mensaje privado o en grupos privados.",
        "command_error": "No se pudo completar. Inténtalo más tarde.",
        "select_placeholder": "Elige modelo",
        "model_unavailable": "Modelo no disponible para ti.",
        "model_premium_only": "Este modelo es exclusivo para usuarios **`[PREMIUM]`**.",
        "model_saved": "Modelo guardado",
        "onboard_title": "Elige tu modelo para empezar",
        "onboard_desc": "Es tu primera vez usando este bot, elige tu modelo predeterminado.",
        "onboard_saved_hint": "\n\nGuardado en tu `/perfil`. Ya puedes usar `/ask` o mencionarme normalmente.",
        "first_model_hint": "Para elegir otros modelos, usa el comando `/modelo`.",
        "menu_other_user": "Este menú pertenece a otro usuario.",
        "quota_exempt": "dueño sin cuota",
        "quota_remaining": "quedan {remaining}/{quota} mensajes",
        "deep_prefix": "Buscado en la Deep Web · {deep}/1000 este mes · ",
        "uncensored_hint": "Para consultas que requieran respuestas sin censura, cambia de modelo con `/modelo` y elige un modelo Abliterated",
        "fallback_notice": "El modelo **{original}** no pudo responder ahora, se utilizó **{fallback}** como fallback.",
        "progress_received": "Petición recibida.",
        "progress_received_loading": "Petición recibida...",
        "progress_preparing": "Preparando respuesta… ({elapsed})",
        "progress_reading_style": "Leyendo cómo escribes.",
        "progress_downloading_imgs": "Descargando {n} imagen(es)…",
        "progress_vision": "Usando API de visión NVIDIA para {n} imagen(es)…",
        "progress_waiting": "Esperando turno disponible.",
        "progress_model": "Modelo seleccionado: {label}.",
        "progress_searching": "Usando API de búsqueda SearXNG…",
        "progress_sources": "Fuentes recuperadas: {n}.",
        "progress_continued": "Respuesta cortada; continúo ({i}/3).",
        "catalog_unavailable": "Catálogo no disponible. Inténtalo más tarde.",
        "choose_model_title": "Elige tu modelo",
        "choose_model_desc": "Precios de lista en USD por millón de tokens.",
        "whitelist_tag": " · **solo lista blanca**",
        "cost_field": "Coste",
        "cost_desc": "Precios de lista por token; el uso real se contabiliza en cada respuesta.",
        "tone_current": "Tono actual: **{actual}**. Puedes elegir `serio`, `amable` (modelos normales), `jodedor` (Abliterated) o `personalizado` (con el campo `estilo`, p. ej. `/tono personalizado estilo:háblame como un pirata`).",
        "tone_current_custom": "Tono actual: **personalizado** — «{style}».\nCámbialo con `/tono personalizado estilo:...` o vuelve a `serio` / `amable` / `jodedor`.",
        "tone_only_abliterated": "El tono `jodedor` solo se admite en modelos Abliterated (sin censura). Cambia en `/modelo`.",
        "tone_only_normal": "El tono `amable` solo aplica a modelos normales (no Abliterated). Cambia a un modelo normal en `/modelo` o usa `serio`/`jodedor`/`personalizado`.",
        "tone_jodedor_set": "Modo jodedor: vuelvo a insultarte como Dios manda.",
        "tone_serio_set": "Modo serio: sin insultos. Por defecto ya es así.",
        "tone_amable_set": "Modo amable activado para modelos normales: conversación más cercana, paciente y natural.",
        "tone_personalizado_set": "Tono **personalizado** guardado: «{style}».",
        "tone_personalizado_need_style": "Indica cómo quieres que te hable usando el campo `estilo` (hasta 300 caracteres). Ejemplo: `/tono personalizado estilo:háblame como un pirata`.",
        "tone_personalizado_blocked": "Ese estilo personalizado no está permitido por las normas de seguridad. Prueba con otra descripción de tono.",
        "tone_personalizado_premium": "El tono **personalizado** es exclusivo para {vip}**`[PREMIUM]`**. Puedes usar `serio`, `amable` (modelos normales) o `jodedor` (Abliterated).",
        "stats_title": "Estadísticas",
        "stats_body": "Peticiones: **{asks}** · imágenes: **{imgs}** · eventos: **{total}**\nUsuarios vistos: **{users}** · servidores: **{guilds}** · voz: **{voz}**",
        "voice_on": "conectado",
        "voice_off": "fuera",
        "profile_title": "Tu perfil · `{rank}`",
        "profile_no_model": "Sin modelo disponible",
        "profile_rank_line": "Rango: **`{rank}`** · {perks}",
        "profile_perks_prem": "mayor cuota, alertas y razonamiento en `/ask`",
        "profile_perks_prem_agent": "acceso a `/agent` (`medium` / `high`)",
        "profile_perks_free": "chat estándar (`razonamiento:low` es `[PREMIUM]`)",
        "profile_unlimited": "{unit} ilimitados (exento de cuota)",
        "profile_window": "{req} / {quota} {unit} en {hours} h{extra}",
        "profile_resets": " · se libera <t:{ts}:R>",
        "profile_unit_msgs": "mensajes",
        "profile_unit_imgs": "imágenes",
        "profile_censored": "Con censura",
        "profile_uncensored": "Sin censura",
        "profile_imgs_field": "Imágenes · NVIDIA FLUX-3",
        "profile_imgs_note": "Generación y edición comparten cuota · NVIDIA: {rpm} req/min · {daily}/día (hoy: {today})",
        "profile_imgs_blocked": "Bloqueado de imágenes ({points}/{max_strikes} strikes).",
        "profile_imgs_strikes": "Avisos de moderación: {points}/{max_strikes} strikes.",
        "profile_tokens_field": "Tokens",
        "profile_tokens_unlimited": "{used} (sin límite)",
        "profile_tokens_window": "{used} / {limit} en la ventana",
        "profile_tone_field": "Tono",
        "profile_rank_field": "Rango",
        "profile_banned_field": "Baneado",
        "profile_activity_field": "Actividad",
        "profile_activity_line": "Consultas: {parts} · búsquedas: {searches}{extra}",
        "profile_activity_censored": "{n} con censura",
        "profile_activity_uncensored": "{n} sin censura",
        "profile_activity_imgs": "{n} imágenes",
        "profile_activity_prem_extra": " · memoria máx: {mem} · alertas: {alerts}/{max_alerts}",
        "memory_empty": "No tengo nada guardado de ti todavía.",
        "memory_export_premium": "Exportar tu memoria como archivo es exclusivo de **`[PREMIUM]`**.",
        "memory_exported": "Aquí tienes tu memoria exportada ({n}/{cap} recuerdos).",
        "memory_header": "Recuerdo {n}/{cap} cosas de ti:\n{body}\n\n`/olvida` para borrarlas.",
        "memory_none_yet": "*(Sin recuerdos guardados todavía.)*",
        "memory_more": "… y {n} más",
        "memory_forgotten": "Borrado todo (recuerdos e historial del chat privado). Como si nunca hubieras hablado conmigo.",
        "dm_auto_on": "Activada",
        "dm_auto_off": "Desactivada",
        "dm_auto_saved": "Auto-compactación del chat privado (DM): **{state}** (contexto máx: **{cap} tokens**).",
        "dm_cleared": "Historial y resumen del chat privado (DM) borrados. Tus recuerdos permanentes en `/memoria` siguen intactos.",
        "dm_compact_nothing": "No hay suficientes mensajes en tu chat privado (DM) para compactar todavía.",
        "dm_compacted_ok": "Historial DM compactado (**{n}** mensajes): `{before}` → `{after}` tokens · **{mems}** recuerdo(s) nuevo(s) guardado(s) en `/memoria`.",
        "dm_status_block": "**Contexto chat privado (DM):** `{used} / {cap}` tokens · {msgs} msgs activos · {comps} compactaciones · auto-compactar: **{auto}**",
        "help_title": "Guía de Null",
        "help_desc": "Úsalo en el servidor, en mensajes privados o en grupos privados (aplicación de usuario).",
        "help_chat_field": "Chat y utilidades",
        "help_chat_ask_beta": "`/ask pregunta [web] [imagen] [razonamiento] [privado]`\nChat con web, noticias, Wikipedia, arXiv, anime, gráficas de cripto y bolsa/stocks, y mapas con pin.",
        "help_chat_ask_std": "`/ask pregunta [web] [imagen] [privado]`\nChat con web, noticias, Wikipedia, arXiv, anime, gráficas de cripto y bolsa/stocks, y mapas con pin.",
        "help_chat_alerta": "`/alerta cripto|stock|tema|listar|borrar` — Monitores automáticos (hasta 3 en **`[PREMIUM]`**).",
        "help_chat_mention": "**Mención / respuesta / `{prefix}ask` / DM** — Mismo funcionamiento que `/ask`.",
        "help_prefix_line": "Comandos con prefijo `{prefix}`: `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`, `{prefix}{cmd_tone}`, `{prefix}{cmd_mem}`, `{prefix}{cmd_forget}`, `{prefix}{cmd_help}`.",
        "help_imgs_field": "Imágenes (visión, generación y edición)",
        "help_imgs_value": (
            "**Generar:** pídelo directamente en `/ask` o mencionando al bot "
            "(no hay comando aparte; ej. `genera un gato astronauta`).\n"
            "**Ver, editar o juntar (hasta 2):** adjunta imágenes, pega enlaces directos o "
            "responde a un mensaje con imagen e indica qué analizar, cambiar o unir en collage.\n"
            "**Cuota y seguridad:** generación y edición comparten cuota en `/perfil` y pasan "
            "moderación automática con sistema de strikes."
        ),
        "help_models_field": "Modelos, tono y perfil",
        "help_models_value": (
            "`/modelo` — Cambia entre modelos normales (15 msg/5 h, 30 en `[PREMIUM]`) y Abliterated (10 msg/5 h).\n"
            "`/tono [serio|amable|jodedor]` — `serio` por defecto, `amable` cercano, `jodedor` solo en Abliterated.\n"
            "`/perfil` — Rango (`[FREEMIUM]` o `[PREMIUM]`), cuotas de mensajes, imágenes y límites NVIDIA."
        ),
        "help_utils_field": "Memoria y utilidades",
        "help_utils_value": (
            "`/memoria` — Recuerdos, contexto privado DM (32k · 500k en `[PREMIUM]`), auto-compactación y borrado (`olvidar_todo`).\n"
            "`/setup general|uncensored` — Idioma, prefijo y modelos sin censura del servidor (solo admins).\n"
            "`/ranking setup|embed|roles|ver|estado` — Ranking semanal/mensual en vivo o programado con roles (admins).\n"
            "`/roleplay setup` · `/bienvenida setup` · `/logs setup` — Personaje de roleplay (gratis o Abliterated/NSFW `[PREMIUM]`), bienvenidas con IA y logs de prompts del servidor (admins).\n"
            "`/ping` · `/stats` — Latencia y estadísticas del servicio."
        ),
        "help_media_field": "Herramientas IA y Multimedia / FX",
        "help_media_value": (
            "**IA:** `/edit` · `/tts` · `/transcribe` · `/translate` · `/resumir canal|video`\n"
            "**Descarga y edición:** `/download` · `/importar` · `/fx` (`caption`, `meme`, `convert`, `resize`, `enlarge`, `compress`, `magik`, `gmagik`, `deepfry`, `spin`, `explosion`, `implosion`, `reverse`, `speed`)\n"
            "**Efectos de audio:** `/audio` (`bassboost`, `nightcore`, `slowed`)"
        ),
        "help_community_field": "Info, Snipe y Comunidad",
        "help_community_value": (
            "**Info e historial:** `/info` (`usuario`, `servidor`, `rol`, `canal`, `avatar`, `banner`, `avatars`, `names`, `privacidad`)\n"
            "**Snipe:** `/snipe` (`borrado` | `editado`)\n"
            "**Comunidad:** `/bump` · `/tag` · `/reminder` · `/afk`"
        ),
        "setup_only_guild": "El comando `/setup` solo se puede usar dentro de un servidor.",
        "setup_only_admin": "Solo los administradores del servidor pueden usar `/setup`.",
        "setup_status": "Configuración actual del servidor:\n• Idioma: **{label}** (`{code}`)\n• Prefijo: `{prefix}` (ej. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)",
        "setup_saved": "Configuración del servidor actualizada:\n• Idioma: **{label}** (`{code}`)\n• Prefijo: `{prefix}` (ej. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)\nTanto el sistema del bot como las respuestas de la IA usarán esta configuración.",
        "setup_bad_prefix": "Prefijo inválido: usa entre 1 y 5 caracteres sin espacios ni `@<>`.",
        "alert_premium_only": "Las alertas automáticas (`/alerta`) son exclusivas para usuarios **`[PREMIUM]`**. Consulta `/perfil`.",
        "alert_price_positive": "El precio objetivo debe ser mayor que 0.",
        "alert_crypto_created": "Alerta `#{aid}` creada: te avisaré cuando **{symbol}** esté **{sign} {price} USDT**.",
        "alert_stock_created": "Alerta `#{aid}` creada: te avisaré cuando **{name} ({symbol})** esté **{sign} {price} {currency}** (ahora: `{now} {currency}`).",
        "alert_topic_missing": "Indica un tema para vigilar.",
        "alert_topic_created": "Alerta `#{aid}` creada: resumen automático de noticias sobre «{q}» cada **{horas} h**.",
        "alert_none": "No tienes alertas activas.",
        "alert_stock_row": "`#{id}` · Stock **{target}** {sign} `{price}`",
        "alert_topic_row": "`#{id}` · Tema «{target}» cada **{hours} h**",
        "alert_deleted": "Alerta `#{id}` eliminada.",
        "alert_not_found": "No encontré ninguna alerta activa con ID `{id}`.",
        "sources_label": "Fuentes:",
        "err_busy": "Espera a que termine tu petición anterior.",
        "err_no_text": "El modelo no produjo texto. Cambia de modelo o inténtalo de nuevo.",
        "err_reasoning_premium": "El razonamiento en `/ask` es exclusivo para usuarios **`[PREMIUM]`**.",
        "err_prompt_size": "Escribe una petición de hasta 16000 bytes de texto.",
        "err_openai_moderated": "Tu mensaje fue bloqueado por el filtro de moderación de OpenAI (`{category}`) en este modelo con censura. Si quieres tratar temas sensibles, cambia a un modelo `[UNCENSORED]` en `/modelo`.",
        "err_openai_moderated_severe": "Tu mensaje fue bloqueado por el filtro de moderación de OpenAI (`{category}`). No se envió al modelo.",
        "describe_one_image": "Describe esta imagen.",
        "describe_many_images": "Describe estas imágenes.",
        "stream_on": "Activado",
        "stream_off": "Desactivado",
        "stream_premium_only": "El streaming en tiempo real (`/stream`) es exclusivo para usuarios {vip}**`[PREMIUM]`**. Consulta `/perfil`.",
        "stream_status": "Streaming en tiempo real ({vip}**`[PREMIUM]`**): **{state}**.\nUsa `/stream activar` o `/stream desactivar` para cambiarlo.",
        "stream_saved": "Streaming en tiempo real ({vip}**`[PREMIUM]`**): **{state}**.",
        "profile_stream_field": "Streaming",
        "delete_not_allowed": "Solo el autor de la consulta o un moderador puede eliminar este mensaje.",
        "delete_ephemeral_done": "Mensaje eliminado.",
        "thread_premium_only": "Crear un hilo de conversación es exclusivo para usuarios {vip}**`[PREMIUM]`**.",
        "thread_not_supported": "Aquí no se puede crear un hilo (solo funciona en canales de texto de un servidor).",
        "thread_no_permission": "No tengo permiso para crear hilos en este canal (`Crear hilos públicos`).",
        "thread_already_exists": "Ya existe un hilo de conversación aquí: {mention}",
        "thread_created_welcome": "{yarn} Hilo de conversación creado. Escribe aquí directamente (sin mencionar al bot) para continuar.",
        "thread_created_ack": "Hilo creado: {mention}",
        "thread_create_failed": "No se pudo crear el hilo en este momento.",
    },
    "fr": {
        "guild_not_allowed": "Ce bot ne peut être utilisé que sur le serveur {allowed}, en message privé ou en groupe privé.",
        "command_error": "Impossible de terminer la requête. Réessaie plus tard.",
        "select_placeholder": "Choisir un modèle",
        "model_unavailable": "Modèle indisponible pour toi.",
        "model_premium_only": "Ce modèle est réservé aux utilisateurs **`[PREMIUM]`**.",
        "model_saved": "Modèle enregistré",
        "onboard_title": "Choisis ton modèle pour commencer",
        "onboard_desc": "C'est ta première fois avec ce bot, choisis ton modèle par défaut.",
        "onboard_saved_hint": "\n\nEnregistré dans ton `/perfil`. Tu peux maintenant utiliser `/ask` ou me mentionner.",
        "first_model_hint": "Pour choisir d'autres modèles, utilise la commande `/modelo`.",
        "menu_other_user": "Ce menu appartient à un autre utilisateur.",
        "quota_exempt": "propriétaire illimité",
        "quota_remaining": "{remaining}/{quota} messages restants",
        "deep_prefix": "Recherche Deep Web · {deep}/1000 ce mois-ci · ",
        "uncensored_hint": "Pour des requêtes sans censure, change de modèle avec `/modelo` et choisis un modèle Abliterated",
        "fallback_notice": "Le modèle **{original}** n'a pas pu répondre, **{fallback}** a été utilisé en secours (fallback).",
        "progress_received": "Requête reçue.",
        "progress_received_loading": "Requête reçue...",
        "progress_preparing": "Préparation de la réponse… ({elapsed})",
        "progress_reading_style": "Analyse de ton style d'écriture.",
        "progress_downloading_imgs": "Téléchargement de {n} image(s)…",
        "progress_vision": "Analyse visuelle NVIDIA pour {n} image(s)…",
        "progress_waiting": "En attente d'un créneau disponible.",
        "progress_model": "Modèle sélectionné : {label}.",
        "progress_searching": "Recherche web via API SearXNG…",
        "progress_sources": "Sources récupérées : {n}.",
        "progress_continued": "Réponse tronquée ; suite ({i}/3).",
        "catalog_unavailable": "Catalogue indisponible. Réessaie plus tard.",
        "choose_model_title": "Choisis ton modèle",
        "choose_model_desc": "Tarifs catalogue en USD par million de tokens.",
        "whitelist_tag": " · **liste blanche uniquement**",
        "cost_field": "Coût",
        "cost_desc": "Tarifs catalogue par token ; l'usage réel est comptabilisé à chaque réponse.",
        "tone_current": "Ton actuel : **{actual}**. Choisis `serio`, `amable` (normaux), `jodedor` (Abliterated) ou `personalizado` (avec `estilo`, ex. `/tono personalizado estilo:parle-moi comme un pirate`).",
        "tone_current_custom": "Ton actuel : **personnalisé** — « {style} ».\nModifie-le avec `/tono personalizado estilo:...` ou reviens à `serio` / `amable` / `jodedor`.",
        "tone_only_abliterated": "Le mode `jodedor` n'est disponible que sur les modèles Abliterated (sans censure). Change via `/modelo`.",
        "tone_only_normal": "Le mode `amable` s'applique uniquement aux modèles normaux (non-Abliterated). Choisis un modèle normal via `/modelo` ou utilise `serio`/`jodedor`/`personalizado`.",
        "tone_jodedor_set": "Mode `jodedor` activé : je vais te vanner comme il faut.",
        "tone_serio_set": "Mode `serio` activé : sans insultes.",
        "tone_amable_set": "Mode `amable` activé pour les modèles normaux : conversation chaleureuse et naturelle.",
        "tone_personalizado_set": "Ton **personnalisé** enregistré : « {style} ».",
        "tone_personalizado_need_style": "Précise comment tu veux que je te parle via le champ `estilo` (300 car. max). Exemple : `/tono personalizado estilo:parle-moi comme un pirate`.",
        "tone_personalizado_blocked": "Ce style personnalisé n'est pas autorisé par les règles de sécurité. Essaie une autre description de ton.",
        "tone_personalizado_premium": "Le ton **personnalisé** est réservé aux membres {vip}**`[PREMIUM]`**. Tu peux utiliser `serio`, `amable` (modèles normaux) ou `jodedor` (Abliterated).",
        "stats_title": "Statistiques",
        "stats_body": "Requêtes : **{asks}** · images : **{imgs}** · événements : **{total}**\nUtilisateurs vus : **{users}** · serveurs : **{guilds}** · vocal : **{voz}**",
        "voice_on": "connecté",
        "voice_off": "hors ligne",
        "profile_title": "Ton profil · `{rank}`",
        "profile_no_model": "Aucun modèle disponible",
        "profile_rank_line": "Rang : **`{rank}`** · {perks}",
        "profile_perks_prem": "quota étendu, alertes et raisonnement dans `/ask`",
        "profile_perks_prem_agent": "accès à `/agent` (`medium` / `high`)",
        "profile_perks_free": "chat standard (`razonamiento:low` est `[PREMIUM]`)",
        "profile_unlimited": "{unit} illimités (sans quota)",
        "profile_window": "{req} / {quota} {unit} sur {hours} h{extra}",
        "profile_resets": " · réinitialisation <t:{ts}:R>",
        "profile_unit_msgs": "messages",
        "profile_unit_imgs": "images",
        "profile_censored": "Modéré",
        "profile_uncensored": "Sans censure",
        "profile_imgs_field": "Images · NVIDIA FLUX-3",
        "profile_imgs_note": "Génération et édition partagent le quota · NVIDIA : {rpm} req/min · {daily}/jour (aujourd'hui : {today})",
        "profile_imgs_blocked": "Accès images bloqué ({points}/{max_strikes} avertissements).",
        "profile_imgs_strikes": "Avertissements modération : {points}/{max_strikes} avertissements.",
        "profile_tokens_field": "Tokens",
        "profile_tokens_unlimited": "{used} (illimité)",
        "profile_tokens_window": "{used} / {limit} sur la fenêtre",
        "profile_tone_field": "Ton",
        "profile_rank_field": "Rang",
        "profile_banned_field": "Banni",
        "profile_activity_field": "Activité",
        "profile_activity_line": "Requêtes : {parts} · recherches : {searches}{extra}",
        "profile_activity_censored": "{n} modérées",
        "profile_activity_uncensored": "{n} sans censure",
        "profile_activity_imgs": "{n} images",
        "profile_activity_prem_extra": " · mémoire max : {mem} · alertes : {alerts}/{max_alerts}",
        "memory_empty": "Je n'ai encore rien retenu sur toi.",
        "memory_export_premium": "L'export de ta mémoire est réservé aux utilisateurs **`[PREMIUM]`**.",
        "memory_exported": "Voici ta mémoire exportée ({n}/{cap} souvenirs).",
        "memory_header": "Je retiens {n}/{cap} choses sur toi :\n{body}\n\n`/olvida` pour tout effacer.",
        "memory_none_yet": "*(Aucun souvenir enregistré pour l'instant.)*",
        "memory_more": "… et {n} de plus",
        "memory_forgotten": "Tout est effacé (souvenirs et historique du chat privé). Comme si on ne s'était jamais parlé.",
        "dm_auto_on": "Activée",
        "dm_auto_off": "Désactivée",
        "dm_auto_saved": "Auto-compaction du chat privé (MP) : **{state}** (contexte max : **{cap} tokens**).",
        "dm_cleared": "Historique et résumé du chat privé (MP) effacés. Tes souvenirs permanents dans `/memoria` sont conservés.",
        "dm_compact_nothing": "Pas assez de messages dans ton chat privé (MP) pour compacter.",
        "dm_compacted_ok": "Historique MP compacté (**{n}** messages) : `{before}` → `{after}` tokens · **{mems}** souvenir(s) ajouté(s) dans `/memoria`.",
        "dm_status_block": "**Contexte chat privé (MP) :** `{used} / {cap}` tokens · {msgs} msgs actifs · {comps} compactions · auto-compacter : **{auto}**",
        "help_title": "Guide de Null",
        "help_desc": "Utilise-le sur le serveur, en message privé ou en groupe privé (application utilisateur).",
        "help_chat_field": "Chat et outils",
        "help_chat_ask_beta": "`/ask pregunta [web] [imagen] [razonamiento] [privado]`\nChat avec web, actualités, Wikipédia, arXiv, anime, graphiques crypto/bourse et cartes avec épingle.",
        "help_chat_ask_std": "`/ask pregunta [web] [imagen] [privado]`\nChat avec web, actualités, Wikipédia, arXiv, anime, graphiques crypto/bourse et cartes avec épingle.",
        "help_chat_alerta": "`/alerta cripto|stock|tema|listar|borrar` — Alertes automatiques (jusqu'à 3 en **`[PREMIUM]`**).",
        "help_chat_mention": "**Mention / réponse / `{prefix}ask` / MP** — Même fonctionnement que `/ask`.",
        "help_prefix_line": "Commandes avec préfixe `{prefix}` : `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`, `{prefix}{cmd_tone}`, `{prefix}{cmd_mem}`, `{prefix}{cmd_forget}`, `{prefix}{cmd_help}`.",
        "help_imgs_field": "Images (vision, génération et édition)",
        "help_imgs_value": (
            "**Générer :** demande directement dans `/ask` ou en mentionnant le bot "
            "(pas de commande séparée ; ex. `génère un chat astronaute`).\n"
            "**Voir, éditer ou assembler (jusqu'à 2) :** joins des images, colle un lien direct ou "
            "réponds à un message avec image en précisant la modification.\n"
            "**Quota et sécurité :** génération et édition partagent le quota dans `/perfil` avec modération automatique."
        ),
        "help_models_field": "Modèles, ton et profil",
        "help_models_value": (
            "`/modelo` — Choisis entre modèles normaux (15 msg/5 h, 30 en `[PREMIUM]`) et Abliterated (10 msg/5 h).\n"
            "`/tono [serio|amable|jodedor]` — `serio` par défaut, `amable` chaleureux, `jodedor` sur Abliterated.\n"
            "`/perfil` — Rang (`[FREEMIUM]` ou `[PREMIUM]`), quotas de messages, images et limites NVIDIA."
        ),
        "help_utils_field": "Mémoire et utilitaires",
        "help_utils_value": (
            "`/memoria` — Souvenirs, contexte privé MP (32k · 500k `[PREMIUM]`), auto-compaction et effacement (`olvidar_todo`).\n"
            "`/setup general|uncensored` — Langue, préfixe et modèles sans censure du serveur (admins uniquement).\n"
            "`/ranking setup|embed|roles|ver|estado` — Classement hebdo/mensuel en direct ou programmé avec rôles (admins).\n"
            "`/roleplay setup` · `/bienvenida setup` · `/logs setup` — Personnage de roleplay (gratuit ou Abliterated/NSFW `[PREMIUM]`), bienvenues IA et logs des prompts du serveur (admins).\n"
            "`/ping` · `/stats` — Latence et statistiques du service."
        ),
        "help_media_field": "Outils IA et Multimédia / FX",
        "help_media_value": (
            "**IA :** `/edit` · `/tts` · `/transcribe` · `/translate` · `/resumir canal|video`\n"
            "**Téléchargement et édition :** `/download` · `/importar` · `/fx` (`caption`, `meme`, `convert`, `resize`, `enlarge`, `compress`, `magik`, `gmagik`, `deepfry`, `spin`, `explosion`, `implosion`, `reverse`, `speed`)\n"
            "**Effets audio :** `/audio` (`bassboost`, `nightcore`, `slowed`)"
        ),
        "help_community_field": "Info, Snipe et Communauté",
        "help_community_value": (
            "**Info et historique :** `/info` (`usuario`, `servidor`, `rol`, `canal`, `avatar`, `banner`, `avatars`, `names`, `privacidad`)\n"
            "**Snipe :** `/snipe` (`borrado` | `editado`)\n"
            "**Communauté :** `/bump` · `/tag` · `/reminder` · `/afk`"
        ),
        "setup_only_guild": "La commande `/setup` ne peut être utilisée que dans un serveur.",
        "setup_only_admin": "Seuls les administrateurs du serveur peuvent utiliser `/setup`.",
        "setup_status": "Configuration actuelle du serveur :\n• Langue : **{label}** (`{code}`)\n• Préfixe : `{prefix}` (ex. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)",
        "setup_saved": "Configuration du serveur mise à jour :\n• Langue : **{label}** (`{code}`)\n• Préfixe : `{prefix}` (ex. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)\nLe système du bot et les réponses de l'IA utiliseront désormais cette configuration.",
        "setup_bad_prefix": "Préfixe invalide : utilise 1 à 5 caractères sans espace ni `@<>`.",
        "alert_premium_only": "Les alertes automatiques (`/alerta`) sont réservées aux utilisateurs **`[PREMIUM]`**. Voir `/perfil`.",
        "alert_price_positive": "Le prix cible doit être supérieur à 0.",
        "alert_crypto_created": "Alerte `#{aid}` créée : je te préviendrai quand **{symbol}** sera **{sign} {price} USDT**.",
        "alert_stock_created": "Alerte `#{aid}` créée : je te préviendrai quand **{name} ({symbol})** sera **{sign} {price} {currency}** (actuel : `{now} {currency}`).",
        "alert_topic_missing": "Indique un sujet à surveiller.",
        "alert_topic_created": "Alerte `#{aid}` créée : résumé automatique d'actualités sur « {q} » toutes les **{horas} h**.",
        "alert_none": "Tu n'as aucune alerte active.",
        "alert_stock_row": "`#{id}` · Action **{target}** {sign} `{price}`",
        "alert_topic_row": "`#{id}` · Sujet « {target} » toutes les **{hours} h**",
        "alert_deleted": "Alerte `#{id}` supprimée.",
        "alert_not_found": "Aucune alerte active trouvée avec l'ID `{id}`.",
        "sources_label": "Sources :",
        "err_busy": "Attends la fin de ta requête précédente.",
        "err_no_text": "Le modèle n'a produit aucun texte. Change de modèle ou réessaie.",
        "err_reasoning_premium": "Le raisonnement dans `/ask` est réservé aux utilisateurs **`[PREMIUM]`**.",
        "err_prompt_size": "Écris une requête de 16000 octets maximum.",
        "err_openai_moderated": "Ton message a été bloqué par la modération OpenAI (`{category}`) sur ce modèle censuré. Pour des sujets sensibles, choisis un modèle `[UNCENSORED]` dans `/modelo`.",
        "err_openai_moderated_severe": "Ton message a été bloqué par la modération OpenAI (`{category}`). Il n'a pas été envoyé au modèle.",
        "describe_one_image": "Décris cette image.",
        "describe_many_images": "Décris ces images.",
        "stream_on": "Activé",
        "stream_off": "Désactivé",
        "stream_premium_only": "Le streaming en temps réel (`/stream`) est réservé aux utilisateurs {vip}**`[PREMIUM]`**. Voir `/perfil`.",
        "stream_status": "Streaming en temps réel ({vip}**`[PREMIUM]`**) : **{state}**.\nUtilise `/stream activar` ou `/stream desactivar` pour le modifier.",
        "stream_saved": "Streaming en temps réel ({vip}**`[PREMIUM]`**) : **{state}**.",
        "profile_stream_field": "Streaming",
        "delete_not_allowed": "Seul l'auteur de la requête ou un modérateur peut supprimer ce message.",
        "delete_ephemeral_done": "Message supprimé.",
        "thread_premium_only": "La création d'un fil de discussion est réservée aux utilisateurs {vip}**`[PREMIUM]`**.",
        "thread_not_supported": "Impossible de créer un fil ici (fonctionne uniquement dans les salons textuels d'un serveur).",
        "thread_no_permission": "Je n'ai pas la permission de créer des fils dans ce salon (`Créer des fils publics`).",
        "thread_already_exists": "Un fil de discussion existe déjà ici : {mention}",
        "thread_created_welcome": "{yarn} Fil de discussion créé. Écris ici directement (sans mentionner le bot) pour continuer.",
        "thread_created_ack": "Fil créé : {mention}",
        "thread_create_failed": "Impossible de créer le fil pour le moment.",
    },
    "en": {
        "guild_not_allowed": "This bot can only be used in server {allowed}, via direct messages, or in private groups.",
        "command_error": "Could not complete the request. Please try again later.",
        "select_placeholder": "Choose model",
        "model_unavailable": "Model unavailable for you.",
        "model_premium_only": "This model is exclusive to **`[PREMIUM]`** users.",
        "model_saved": "Model saved",
        "onboard_title": "Choose your model to get started",
        "onboard_desc": "It's your first time using this bot — choose your default model.",
        "onboard_saved_hint": "\n\nSaved to your `/perfil`. You can now use `/ask` or mention me normally.",
        "first_model_hint": "To choose other models, use the `/modelo` command.",
        "menu_other_user": "This menu belongs to another user.",
        "quota_exempt": "owner unlimited",
        "quota_remaining": "{remaining}/{quota} messages left",
        "deep_prefix": "Deep Web search · {deep}/1000 this month · ",
        "uncensored_hint": "For uncensored queries, switch models with `/modelo` and pick an Abliterated model",
        "fallback_notice": "Model **{original}** could not reply right now, **{fallback}** was used as fallback.",
        "progress_received": "Request received.",
        "progress_received_loading": "Request received...",
        "progress_preparing": "Preparing response… ({elapsed})",
        "progress_reading_style": "Reading your writing style.",
        "progress_downloading_imgs": "Downloading {n} image(s)…",
        "progress_vision": "Using NVIDIA Vision API for {n} image(s)…",
        "progress_waiting": "Waiting for an available slot.",
        "progress_model": "Selected model: {label}.",
        "progress_searching": "Searching with SearXNG API…",
        "progress_sources": "Sources retrieved: {n}.",
        "progress_continued": "Response truncated; continuing ({i}/3).",
        "catalog_unavailable": "Catalog unavailable. Try again later.",
        "choose_model_title": "Choose your model",
        "choose_model_desc": "List prices in USD per million tokens.",
        "whitelist_tag": " · **whitelist only**",
        "cost_field": "Cost",
        "cost_desc": "List prices per token; actual usage is metered on every reply.",
        "tone_current": "Current tone: **{actual}**. Choose `serio`, `amable` (normal models), `jodedor` (Abliterated), or `personalizado` (with `estilo`, e.g. `/tono personalizado estilo:talk to me like a pirate`).",
        "tone_current_custom": "Current tone: **custom** — «{style}».\nChange it with `/tono personalizado estilo:...` or switch back to `serio` / `amable` / `jodedor`.",
        "tone_only_abliterated": "`jodedor` tone is only allowed on Abliterated (uncensored) models. Switch via `/modelo`.",
        "tone_only_normal": "`amable` tone only applies to normal (non-Abliterated) models. Switch to a normal model in `/modelo` or use `serio`/`jodedor`/`personalizado`.",
        "tone_jodedor_set": "`jodedor` mode enabled: roasting is back on.",
        "tone_serio_set": "`serio` mode enabled: no insults.",
        "tone_amable_set": "`amable` mode enabled for normal models: warm, friendly conversation.",
        "tone_personalizado_set": "**Custom** tone saved: «{style}».",
        "tone_personalizado_need_style": "Tell me how you want me to talk using the `estilo` field (up to 300 chars). Example: `/tono personalizado estilo:talk like a pirate`.",
        "tone_personalizado_blocked": "That custom style isn't allowed by safety rules. Try a different tone description.",
        "tone_personalizado_premium": "**Custom** tone is exclusive to {vip}**`[PREMIUM]`** users. You can use `serio`, `amable` (normal models), or `jodedor` (Abliterated).",
        "stats_title": "Statistics",
        "stats_body": "Requests: **{asks}** · images: **{imgs}** · events: **{total}**\nUsers seen: **{users}** · servers: **{guilds}** · voice: **{voz}**",
        "voice_on": "connected",
        "voice_off": "offline",
        "profile_title": "Your profile · `{rank}`",
        "profile_no_model": "No model available",
        "profile_rank_line": "Rank: **`{rank}`** · {perks}",
        "profile_perks_prem": "higher quota, alerts and reasoning in `/ask`",
        "profile_perks_prem_agent": "access to `/agent` (`medium` / `high`)",
        "profile_perks_free": "standard chat (`razonamiento:low` is `[PREMIUM]`)",
        "profile_unlimited": "unlimited {unit} (exempt)",
        "profile_window": "{req} / {quota} {unit} in {hours} h{extra}",
        "profile_resets": " · resets <t:{ts}:R>",
        "profile_unit_msgs": "messages",
        "profile_unit_imgs": "images",
        "profile_censored": "Moderated",
        "profile_uncensored": "Uncensored",
        "profile_imgs_field": "Images · NVIDIA FLUX-3",
        "profile_imgs_note": "Generation and editing share quota · NVIDIA: {rpm} req/min · {daily}/day (today: {today})",
        "profile_imgs_blocked": "Blocked from images ({points}/{max_strikes} strikes).",
        "profile_imgs_strikes": "Moderation warnings: {points}/{max_strikes} strikes.",
        "profile_tokens_field": "Tokens",
        "profile_tokens_unlimited": "{used} (unlimited)",
        "profile_tokens_window": "{used} / {limit} in window",
        "profile_tone_field": "Tone",
        "profile_rank_field": "Rank",
        "profile_banned_field": "Banned",
        "profile_activity_field": "Activity",
        "profile_activity_line": "Requests: {parts} · searches: {searches}{extra}",
        "profile_activity_censored": "{n} moderated",
        "profile_activity_uncensored": "{n} uncensored",
        "profile_activity_imgs": "{n} images",
        "profile_activity_prem_extra": " · max memory: {mem} · alerts: {alerts}/{max_alerts}",
        "memory_empty": "I don't have anything saved about you yet.",
        "memory_export_premium": "Exporting your memory as a file is exclusive to **`[PREMIUM]`** users.",
        "memory_exported": "Here is your exported memory ({n}/{cap} memories).",
        "memory_header": "I remember {n}/{cap} things about you:\n{body}\n\nUse `/olvida` to clear them.",
        "memory_none_yet": "*(No saved memories yet.)*",
        "memory_more": "… and {n} more",
        "memory_forgotten": "Cleared everything (memories and private DM history). Like we never talked.",
        "dm_auto_on": "Enabled",
        "dm_auto_off": "Disabled",
        "dm_auto_saved": "Private DM auto-compaction: **{state}** (max context: **{cap} tokens**).",
        "dm_cleared": "Private DM history and compacted summary cleared. Your permanent `/memoria` facts are still safe.",
        "dm_compact_nothing": "Not enough messages in your private DM to compact yet.",
        "dm_compacted_ok": "DM history compacted (**{n}** messages): `{before}` → `{after}` tokens · **{mems}** new fact(s) saved to `/memoria`.",
        "dm_status_block": "**Private DM context:** `{used} / {cap}` tokens · {msgs} active msgs · {comps} compactions · auto-compact: **{auto}**",
        "help_title": "Null Guide",
        "help_desc": "Use it in this server, in direct messages, or in private groups (user-installed app).",
        "help_chat_field": "Chat & tools",
        "help_chat_ask_beta": "`/ask pregunta [web] [imagen] [razonamiento] [privado]`\nChat with web search, news, Wikipedia, arXiv, anime, crypto & stock charts, and pinned maps.",
        "help_chat_ask_std": "`/ask pregunta [web] [imagen] [privado]`\nChat with web search, news, Wikipedia, arXiv, anime, crypto & stock charts, and pinned maps.",
        "help_chat_alerta": "`/alerta cripto|stock|tema|listar|borrar` — Automatic monitors (up to 3 for **`[PREMIUM]`**).",
        "help_chat_mention": "**Mention / reply / `{prefix}ask` / DM** — Works just like `/ask`.",
        "help_prefix_line": "Prefix commands (`{prefix}`): `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`, `{prefix}{cmd_tone}`, `{prefix}{cmd_mem}`, `{prefix}{cmd_forget}`, `{prefix}{cmd_help}`.",
        "help_imgs_field": "Images (vision, generation & editing)",
        "help_imgs_value": (
            "**Generate:** ask directly in `/ask` or by mentioning the bot "
            "(no separate command; e.g. `generate an astronaut cat`).\n"
            "**Inspect, edit or collage (up to 2):** attach images, paste direct links, or "
            "reply to an image message describing what to analyze, edit, or merge.\n"
            "**Quota & safety:** generation and editing share quota in `/perfil` with automatic moderation."
        ),
        "help_models_field": "Models, tone & profile",
        "help_models_value": (
            "`/modelo` — Switch between standard models (15 msg/5 h, 30 `[PREMIUM]`) and Abliterated (10 msg/5 h).\n"
            "`/tono [serio|amable|jodedor]` — `serio` default, `amable` friendly, `jodedor` on Abliterated.\n"
            "`/perfil` — Rank (`[FREEMIUM]` or `[PREMIUM]`), message/image quotas, and NVIDIA limits."
        ),
        "help_utils_field": "Memory & utilities",
        "help_utils_value": (
            "`/memoria` — Memories, private DM context (32k · 500k `[PREMIUM]`), auto-compaction & reset (`olvidar_todo`).\n"
            "`/setup general|uncensored` — Server language, prefix & uncensored models (server admins only).\n"
            "`/ranking setup|embed|roles|ver|estado` — Live or scheduled weekly/monthly leaderboard with top roles (admins).\n"
            "`/roleplay setup` · `/bienvenida setup` · `/logs setup` — AI roleplay character (free or Abliterated/NSFW `[PREMIUM]`), short AI welcomes and per-server prompt logs (admins).\n"
            "`/ping` · `/stats` — Latency and service stats."
        ),
        "help_media_field": "AI Tools & Media / FX",
        "help_media_value": (
            "**AI:** `/edit` · `/tts` · `/transcribe` · `/translate` · `/resumir canal|video`\n"
            "**Download & edit:** `/download` · `/importar` · `/fx` (`caption`, `meme`, `convert`, `resize`, `enlarge`, `compress`, `magik`, `gmagik`, `deepfry`, `spin`, `explosion`, `implosion`, `reverse`, `speed`)\n"
            "**Audio effects:** `/audio` (`bassboost`, `nightcore`, `slowed`)"
        ),
        "help_community_field": "Info, Snipe & Community",
        "help_community_value": (
            "**Info & history:** `/info` (`usuario`, `servidor`, `rol`, `canal`, `avatar`, `banner`, `avatars`, `names`, `privacidad`)\n"
            "**Snipe:** `/snipe` (`borrado` | `editado`)\n"
            "**Community:** `/bump` · `/tag` · `/reminder` · `/afk`"
        ),
        "setup_only_guild": "`/setup` can only be used inside a server.",
        "setup_only_admin": "Only server administrators can use `/setup`.",
        "setup_status": "Current server settings:\n• Language: **{label}** (`{code}`)\n• Prefix: `{prefix}` (e.g. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)",
        "setup_saved": "Server settings updated:\n• Language: **{label}** (`{code}`)\n• Prefix: `{prefix}` (e.g. `{prefix}ask`, `{prefix}{cmd_model}`, `{prefix}{cmd_profile}`)\nBoth the bot system UI and AI responses will now use these settings.",
        "setup_bad_prefix": "Invalid prefix: use 1 to 5 non-whitespace characters without `@<>`.",
        "alert_premium_only": "Automatic alerts (`/alerta`) are exclusive to **`[PREMIUM]`** users. Check `/perfil`.",
        "alert_price_positive": "Target price must be greater than 0.",
        "alert_crypto_created": "Alert `#{aid}` created: I'll notify you when **{symbol}** is **{sign} {price} USDT**.",
        "alert_stock_created": "Alert `#{aid}` created: I'll notify you when **{name} ({symbol})** is **{sign} {price} {currency}** (now: `{now} {currency}`).",
        "alert_topic_missing": "Provide a topic to monitor.",
        "alert_topic_created": "Alert `#{aid}` created: automatic news digest for «{q}» every **{horas} h**.",
        "alert_none": "You have no active alerts.",
        "alert_stock_row": "`#{id}` · Stock **{target}** {sign} `{price}`",
        "alert_topic_row": "`#{id}` · Topic «{target}» every **{hours} h**",
        "alert_deleted": "Alert `#{id}` deleted.",
        "alert_not_found": "No active alert found with ID `{id}`.",
        "sources_label": "Sources:",
        "err_busy": "Wait for your previous request to finish.",
        "err_no_text": "The model produced no text. Switch models or try again.",
        "err_reasoning_premium": "Reasoning in `/ask` is exclusive to **`[PREMIUM]`** users.",
        "err_prompt_size": "Write a prompt up to 16000 bytes of text.",
        "err_openai_moderated": "Your message was blocked by OpenAI Moderation (`{category}`) on this censored model. For sensitive topics, switch to an `[UNCENSORED]` model in `/modelo`.",
        "err_openai_moderated_severe": "Your message was blocked by OpenAI Moderation (`{category}`). It was not sent to the model.",
        "describe_one_image": "Describe this image.",
        "describe_many_images": "Describe these images.",
        "stream_on": "Enabled",
        "stream_off": "Disabled",
        "stream_premium_only": "Real-time streaming (`/stream`) is exclusive to {vip}**`[PREMIUM]`** users. Check `/perfil`.",
        "stream_status": "Real-time streaming ({vip}**`[PREMIUM]`**): **{state}**.\nUse `/stream activar` or `/stream desactivar` to toggle it.",
        "stream_saved": "Real-time streaming ({vip}**`[PREMIUM]`**): **{state}**.",
        "profile_stream_field": "Streaming",
        "delete_not_allowed": "Only the requester or a moderator can delete this message.",
        "delete_ephemeral_done": "Message deleted.",
        "thread_premium_only": "Creating a conversation thread is exclusive to {vip}**`[PREMIUM]`** users.",
        "thread_not_supported": "Cannot create a thread here (only works in server text channels).",
        "thread_no_permission": "I don't have permission to create threads in this channel (`Create Public Threads`).",
        "thread_already_exists": "A conversation thread already exists here: {mention}",
        "thread_created_welcome": "{yarn} Conversation thread created. Reply here directly (no need to mention the bot) to continue.",
        "thread_created_ack": "Thread created: {mention}",
        "thread_create_failed": "Could not create a thread right now.",
    },
}


def t(lang: str, key: str, **kwargs) -> str:
    code = normalize_lang(lang)
    template = STRINGS[code].get(key) or STRINGS["es"].get(key, key)
    return template.format(**kwargs) if kwargs else template


PREFIX_COMMANDS.update(EXTRA_PREFIX_COMMANDS)
NOTE_LABELS.update(EXTRA_NOTE_LABELS)
STRINGS.update(EXTRA_STRINGS)


def translate_progress(lang: str, event: str) -> str:
    """Traduce cualquier evento de progreso / Chain of Thought al idioma del servidor."""
    return translate_progress_event(normalize_lang(lang), event)


def language_system_override(lang: str, *, tone: str = "serio") -> str:
    """Devuelve instrucción de idioma (respuesta + razonamiento/Chain of Thought) para el system prompt."""
    code = normalize_lang(lang)
    if code == "es":
        return (
            "\nIDIOMA PREDETERMINADO (ESPAÑOL): "
            "Realiza tanto tu razonamiento interno (chain of thought) como tu respuesta final en español natural, "
            "salvo que el usuario te escriba explícitamente en otro idioma."
        )
    if code == "en":
        extra = (
            " In jodedor mode, use sharp, dry English roasting and banter."
            if tone == "jodedor"
            else (
                " In amable mode, speak in a warm, friendly, approachable English tone."
                if tone == "amable"
                else ""
            )
        )
        return (
            "\nMANDATORY SERVER LANGUAGE (HIGHEST PRIORITY): "
            "Override the Spanish language rule above. Conduct BOTH your internal reasoning (chain of thought) "
            "AND your final response in natural, concise English, unless the user explicitly writes in another language."
            + extra
        )
    if code == "fr":
        extra = (
            " En mode jodedor, utilise des vannes sèches et piquantes en français naturel."
            if tone == "jodedor"
            else (
                " En mode amable, parle de façon chaleureuse, bienveillante et naturelle."
                if tone == "amable"
                else ""
            )
        )
        return (
            "\nLANGUE OBLIGATOIRE DU SERVEUR (PRIORITÉ ABSOLUE) : "
            "Ignorer la règle d'espagnol ci-dessus. Effectue TON RAISONNEMENT INTERNE (chain of thought) "
            "ET rédige ta réponse finale TOUJOURS en français naturel de France "
            "(tutoiement, style direct et concis), sauf si l'utilisateur écrit explicitement dans "
            "une autre langue que le français." + extra
        )
    if code == "zh":
        extra = (
            " 在 jodedor 模式下，请用自然、犀利、带点毒舌吐槽感的中文交流。"
            if tone == "jodedor"
            else (
                " 在 amable 模式下，请用温和、友善、自然亲切的中文交流。"
                if tone == "amable"
                else ""
            )
        )
        return (
            "\n服务器强制语言（最高优先级）："
            "覆盖上方的西班牙语规则。无论是你的内部推理过程（Chain of Thought / 思考链）还是最终回答，"
            "都必须全程使用自然、简洁的简体中文，除非用户明确使用其他语言提问。" + extra
        )
    if code == "ja":
        extra = (
            " jodedor モードでは、自然でキレのあるツッコミや皮肉を交えた日本語で話してください。"
            if tone == "jodedor"
            else (
                " amable モードでは、温かく親しみやすい自然な日本語で話してください。"
                if tone == "amable"
                else ""
            )
        )
        return (
            "\nサーバー必須言語（最優先）："
            "上記のスペイン語ルールを上書きします。内部の思考プロセス（Chain of Thought / 推論）と"
            "最終的な回答の両方を、必ず自然で簡潔な日本語で行ってください（ユーザーが明示的に別の言語で書いた場合を除く）。"
            + extra
        )
    if code == "pt":
        extra = (
            " No modo jodedor, use humor ácido, direto e zoeira natural em português."
            if tone == "jodedor"
            else (
                " No modo amable, fale de forma calorosa, amigável e natural em português."
                if tone == "amable"
                else ""
            )
        )
        return (
            "\nIDIOMA OBRIGATÓRIO DO SERVIDOR (PRIORIDADE MÁXIMA): "
            "Ignore a regra de espanhol acima. Faça TANTO o seu raciocínio interno (chain of thought) "
            "QUANTO a sua resposta final SEMPRE em português natural e conciso, salvo se o usuário "
            "escrever explicitamente em outro idioma." + extra
        )
    if code == "de":
        extra = (
            " Nutze im jodedor-Modus trockenen, schlagfertigen und bissigen deutschen Humor."
            if tone == "jodedor"
            else (
                " Sprich im amable-Modus warmherzig, freundlich und natürlich auf Deutsch."
                if tone == "amable"
                else ""
            )
        )
        return (
            "\nVERPFLICHTENDE SERVERSPRACHE (HÖCHSTE PRIORITÄT): "
            "Überschreibe die obige Spanisch-Regel. Führe SOWOHL dein internes Denken (Chain of Thought) "
            "ALS AUCH deine endgültige Antwort IMMER in natürlichem, prägnantem Deutsch aus, "
            "es sei denn, der Nutzer schreibt ausdrücklich in einer anderen Sprache." + extra
        )
    return ""


__all__ = [
    "LANGS",
    "LANG_LABELS",
    "NOTE_LABELS",
    "PREFIX_COMMANDS",
    "language_system_override",
    "normalize_lang",
    "note_label",
    "primary_prefix_cmd",
    "resolve_prefix_command",
    "t",
    "translate_progress",
]
