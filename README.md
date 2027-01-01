# Null Bot

Bot modular open source para Discord en Python (`discord.py` + SQLite): IA multimodal, llamadas de voz en vivo, generación de imágenes y vídeo, Mimic, Roleplay, rankings, economía, mascotas RPG, minijuegos, moderación y seguridad.

> **¿Prefieres usarlo sin instalar nada?** Invita la instancia oficial desde **[echocore.dev/null](https://echocore.dev/null)**.

---

## Requisitos

- **Python 3.11+** (recomendado `3.14`)
- **Git** *(opcional)* y **FFmpeg** *(opcional, para audio FX, descargas y voz)*
- Token de bot en [Discord Developer Portal](https://discord.com/developers/applications) con **Message Content**, **Server Members** y **Presence** intents activados
- Al menos una clave API de IA *(OpenRouter, Google AI Studio, NVIDIA NIM, Groq u OpenAI — opcional si solo usas los módulos sin IA)*

---

## Instalación rápida (CLI)

```bash
git clone https://github.com/navywakura/null-bot.git
cd null-bot
python3 install.py
```

- **Linux / macOS:** `./install.sh`
- **Windows:** doble clic en `install.bat`

El instalador crea `.venv`, instala las dependencias, te pide tu token de Discord y las API keys que quieras usar, genera `.env` (`0600`) y te ofrece arrancar el bot al instante.

### Instalación manual

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env
python -m exp_bot
```

---

## Primeros pasos en Discord

- `/setup general` — Idioma (7 idiomas) y prefijo de texto (`.` por defecto).
- `/setup modulos` — Activa o desactiva cualquiera de los **11 módulos** desde un panel interactivo.
- `/help` — Lista interactiva de comandos.

---

## Enlaces

- Web oficial y documentación: **[echocore.dev/null](https://echocore.dev/null)**
- Lista de comandos: **[echocore.dev/null/commands](https://echocore.dev/null/commands)**
- Guía RPG y economía: **[echocore.dev/null/rpg](https://echocore.dev/null/rpg)**

## Licencia

[MIT](LICENSE)
