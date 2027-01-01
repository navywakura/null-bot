#!/usr/bin/env python3
"""Instalador interactivo CLI para Null Bot (Edición Open Source)."""

from __future__ import annotations

import getpass
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
ENV_FILE = ROOT / ".env"

BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
CYAN = "\033[96m"
RESET = "\033[0m"

if os.name == "nt":
    os.system("")  # Habilita ANSI en terminales modernos de Windows


def _banner() -> None:
    print(f"""
{BOLD}============================================================
   NULL BOT · INSTALADOR OPEN SOURCE (v2.4.2)
============================================================{RESET}
{DIM}Configura tu token de Discord, elige tus API keys e instala
automáticamente el entorno virtual y dependencias.{RESET}
""")


def _ask(label: str, *, default: str = "", secret: bool = False, required: bool = False) -> str:
    hint = f" [{default}]" if default else (" (obligatorio)" if required else " (Enter para omitir)")
    prompt = f"{CYAN}?{RESET} {BOLD}{label}{RESET}{DIM}{hint}{RESET}: "
    while True:
        try:
            raw = getpass.getpass(prompt) if secret else input(prompt)
        except (EOFError, KeyboardInterrupt):
            print(f"\n{YELLOW}Instalación cancelada por el usuario.{RESET}")
            sys.exit(1)
        val = raw.strip()
        if not val and default:
            return default
        if not val and required:
            print(f"  {RED}Este campo es obligatorio.{RESET}")
            continue
        return val


def _ask_yes_no(label: str, *, default: bool = False) -> bool:
    hint = "[S/n]" if default else "[s/N]"
    raw = _ask(label, default="s" if default else "n")
    low = raw.strip().lower()
    if not low:
        return default
    return low in ("s", "si", "sí", "y", "yes", "1", "true")


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def _run(cmd: list[str], *, desc: str) -> None:
    print(f"{CYAN}->{RESET} {desc}...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        print(f"{RED}Error ejecutando: {' '.join(cmd)}{RESET}")
        sys.exit(proc.returncode)


def _setup_environment() -> Path:
    if sys.version_info < (3, 11):
        print(
            f"{RED}Se requiere Python 3.11 o superior "
            f"(actual: {platform.python_version()}).{RESET}"
        )
        sys.exit(1)

    uv_bin = shutil.which("uv")
    py_exe = _venv_python()

    if not py_exe.exists():
        if uv_bin:
            _run([uv_bin, "venv", str(VENV_DIR)], desc="Creando entorno virtual (.venv) con uv")
        else:
            _run([sys.executable, "-m", "venv", str(VENV_DIR)], desc="Creando entorno virtual (.venv)")
    else:
        print(f"{GREEN}✓{RESET} Entorno virtual detectado en {VENV_DIR}")

    if uv_bin:
        _run(
            [uv_bin, "pip", "install", "--python", str(py_exe), "-e", "."],
            desc="Instalando dependencias con uv",
        )
    else:
        _run([str(py_exe), "-m", "pip", "install", "--upgrade", "pip"], desc="Actualizando pip")
        _run([str(py_exe), "-m", "pip", "install", "-e", "."], desc="Instalando dependencias del bot")

    return py_exe


def _write_env(values: dict[str, str]) -> None:
    lines = [
        "# Generado automáticamente por install.py (Null Bot Open Source)",
        "",
        "# --- Discord ---",
        f"DISCORD_TOKEN={values['DISCORD_TOKEN']}",
        f"DISCORD_OWNER_ID={values['DISCORD_OWNER_ID']}",
        f"DISCORD_ADMIN_IDS={values['DISCORD_ADMIN_IDS']}",
        f"ALLOWED_GUILDS={values['ALLOWED_GUILDS']}",
        f"DISCORD_ADMIN_GUILD_ID={values['DISCORD_ADMIN_GUILD_ID']}",
        "DISCORD_ADMIN_TOKEN=",
        "",
        "# --- Proveedores de IA ---",
        f"DEFAULT_MODEL={values['DEFAULT_MODEL']}",
        f"OPENROUTER_API_KEY={values['OPENROUTER_API_KEY']}",
        f"GOOGLE_AI_API_KEY={values['GOOGLE_AI_API_KEY']}",
        f"NVIDIA_API_KEY={values['NVIDIA_API_KEY']}",
        f"OPENAI_API_KEY={values['OPENAI_API_KEY']}",
        f"GROQ_API_KEY={values['GROQ_API_KEY']}",
        f"REFUSELESS_API_KEY={values['REFUSELESS_API_KEY']}",
        "",
        "# --- Herramientas opcionales y logs ---",
        f"TAVILY_API_KEY={values['TAVILY_API_KEY']}",
        f"SIGHTENGINE_API_USER={values['SIGHTENGINE_API_USER']}",
        f"SIGHTENGINE_API_SECRET={values['SIGHTENGINE_API_SECRET']}",
        f"LOG_CHANNEL_ID={values['LOG_CHANNEL_ID']}",
        f"SECURITY_LOG_CHANNEL_ID={values['SECURITY_LOG_CHANNEL_ID']}",
        "",
        "# --- Almacenamiento y cuotas ---",
        "DATA_DIR=./data",
        f"TIMEZONE={values['TIMEZONE']}",
        "MONTHLY_BUDGET_USD=10",
        "QUOTA_MESSAGES=15",
        "QUOTA_MESSAGES_BASIC=25",
        "QUOTA_MESSAGES_PREMIUM=30",
        "QUOTA_MESSAGES_ULTRA=60",
        "QUOTA_WINDOW_HOURS=5",
        "QUOTA_UNCENSORED=10",
        "QUOTA_IMAGES=20",
        "QUOTA_IMAGES_BASIC=35",
        "QUOTA_IMAGES_PREMIUM=50",
        "QUOTA_IMAGES_ULTRA=100",
        "QUOTA_VIDEOS=1",
        "QUOTA_VIDEOS_BASIC=4",
        "QUOTA_VIDEOS_PREMIUM=8",
        "QUOTA_VIDEOS_ULTRA=15",
        "VIDEO_WINDOW_HOURS=48",
        "VIDEO_WINDOW_HOURS_BASIC=168",
        "VIDEO_WINDOW_HOURS_PREMIUM=168",
        "VIDEO_WINDOW_HOURS_ULTRA=168",
        "VIDEO_DAILY_GLOBAL=40",
        "",
    ]
    ENV_FILE.write_text("\n".join(lines), encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(ENV_FILE, 0o600)
        except OSError:
            pass


def main() -> None:
    _banner()

    if ENV_FILE.exists():
        print(f"{YELLOW}Aviso: ya existe un archivo .env en esta carpeta.{RESET}")
        if not _ask_yes_no("¿Quieres sobrescribir .env con una nueva configuración?", default=False):
            py_exe = _setup_environment()
            print(f"\n{GREEN}✓ Dependencias listas.{RESET} Arranca con: {BOLD}{py_exe} -m exp_bot{RESET}")
            return

    print(f"{BOLD}[1/3] Configuración de Discord{RESET}")
    token = _ask("Token del bot de Discord (DISCORD_TOKEN)", secret=True, required=True)
    while True:
        owner_id = _ask("Tu User ID de Discord (DISCORD_OWNER_ID)", required=True)
        if owner_id.isdigit():
            break
        print(f"  {RED}Introduce solo números (tu Discord User ID).{RESET}")
    allowed_guilds = _ask("Servidores permitidos (* = todos, o IDs separados por comas)", default="*")

    print(f"\n{BOLD}[2/3] Claves de API de IA (pulsa Enter en las que no uses){RESET}")
    openrouter_key = _ask("OpenRouter API Key (recomendado: chat, visión, imagen, vídeo)", secret=True)
    google_key = _ask("Google AI Studio Key (Gemini · visión/audio gratis)", secret=True)
    nvidia_key = _ask("NVIDIA NIM API Key (Nemotron / FLUX)", secret=True)
    groq_key = _ask("Groq API Key (transcripción Whisper ultra-rápida)", secret=True)
    openai_key = _ask("OpenAI API Key (moderación / BYOK)", secret=True)
    refuseless_key = _ask("Refuseless API Key (DeepSeek / modelos Abliterated)", secret=True)

    if not any((openrouter_key, google_key, nvidia_key, groq_key, openai_key, refuseless_key)):
        print(
            f"  {YELLOW}Nota: no introdujiste ninguna API key de IA. "
            f"Los módulos sin IA (RPG, economía, moderación, rankings, phoney) funcionarán igualmente "
            f"y podrás añadir claves luego en .env.{RESET}"
        )

    # Elegir modelo por defecto coherente con las claves introducidas
    default_model_guess = "or/meta/muse-ember-1.1"
    if not openrouter_key:
        if refuseless_key:
            default_model_guess = "abl/deepseek-v4.1-flash-1214"
        elif nvidia_key:
            default_model_guess = "nv/nvidia/nemotron-3.5-super-vl-120b-a12b"
        elif google_key:
            default_model_guess = "google/gemini-3.5-flash"

    tavily_key = se_user = se_secret = ""
    log_ch = sec_ch = admin_guild = "0"
    tz_name = "Europe/Madrid"
    default_model = default_model_guess

    if _ask_yes_no("\n¿Configurar opciones avanzadas (búsqueda Tavily, Sightengine, logs, zona horaria)?", default=False):
        default_model = _ask("Modelo por defecto (DEFAULT_MODEL)", default=default_model_guess)
        tz_name = _ask("Zona horaria (TIMEZONE)", default="Europe/Madrid")
        tavily_key = _ask("Tavily API Key (búsqueda web)", secret=True)
        se_user = _ask("Sightengine API User (moderación anti-NSFW)", secret=True)
        se_secret = _ask("Sightengine API Secret", secret=True)
        log_ch = _ask("Canal de logs opcional (LOG_CHANNEL_ID)", default="0") or "0"
        sec_ch = _ask("Canal de alertas de seguridad opcional (SECURITY_LOG_CHANNEL_ID)", default="0") or "0"
        admin_guild = _ask("Servidor privado admin opcional (DISCORD_ADMIN_GUILD_ID)", default="0") or "0"

    (ROOT / "data").mkdir(parents=True, exist_ok=True)
    _write_env(
        {
            "DISCORD_TOKEN": token,
            "DISCORD_OWNER_ID": owner_id,
            "DISCORD_ADMIN_IDS": owner_id,
            "ALLOWED_GUILDS": allowed_guilds,
            "DISCORD_ADMIN_GUILD_ID": admin_guild if admin_guild.isdigit() else "0",
            "DEFAULT_MODEL": default_model,
            "OPENROUTER_API_KEY": openrouter_key,
            "GOOGLE_AI_API_KEY": google_key,
            "NVIDIA_API_KEY": nvidia_key,
            "OPENAI_API_KEY": openai_key,
            "GROQ_API_KEY": groq_key,
            "REFUSELESS_API_KEY": refuseless_key,
            "TAVILY_API_KEY": tavily_key,
            "SIGHTENGINE_API_USER": se_user,
            "SIGHTENGINE_API_SECRET": se_secret,
            "LOG_CHANNEL_ID": log_ch if log_ch.isdigit() else "0",
            "SECURITY_LOG_CHANNEL_ID": sec_ch if sec_ch.isdigit() else "0",
            "TIMEZONE": tz_name,
        }
    )
    print(f"\n{GREEN}✓{RESET} Archivo {BOLD}.env{RESET} guardado de forma segura.")

    print(f"\n{BOLD}[3/3] Instalando entorno Python y dependencias{RESET}")
    py_exe = _setup_environment()

    # Verificación rápida de importación
    _run(
        [str(py_exe), "-c", "import discord, exp_bot; print('Import OK:', discord.__version__)"],
        desc="Verificando instalación",
    )

    print(f"""
{GREEN}{BOLD}============================================================
   ¡INSTALACIÓN COMPLETADA!
============================================================{RESET}
Para arrancar el bot en el futuro usa:
  {BOLD}{py_exe} -m exp_bot{RESET}   (o {BOLD}./scripts/run.sh{RESET})

Dentro de Discord empieza con:
  {BOLD}/setup general{RESET} · {BOLD}/setup modulos{RESET} · {BOLD}/help{RESET}
""")

    if _ask_yes_no("¿Quieres arrancar Null Bot ahora mismo?", default=True):
        # Cargar .env antes de lanzar
        env = os.environ.copy()
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
        os.execve(str(py_exe), [str(py_exe), "-m", "exp_bot"], env)


if __name__ == "__main__":
    main()
