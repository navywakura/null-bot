import argparse
import asyncio
import fcntl
import logging
import os

import discord

from .bot import AdminBot, Bot
from .commands import register, register_admin
from .config import Config
from .db import Store
from .models import Catalog
from .service import Service


async def main(check=False):
    os.umask(0o077)
    config = Config.load()
    if not config.token:
        raise ValueError("Falta el token de Discord en DISCORD_TOKEN_FILE.")
    config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (config.data_dir / "bot.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Ya hay una instancia de este bot en ejecución.") from None
        store = Store(
            config.data_dir / "bot.sqlite3",
            owner=config.owner_id,
            admins=config.admin_ids,
            tokens=config.quota_tokens,
            premium_tokens=config.quota_tokens_premium,
            premium_ids=config.premium_ids,
            budget=config.budget,
            quota=config.quota_messages,
            hours=config.quota_hours,
            searches=config.searches_per_hour,
        )
        catalog = Catalog(config)
        service = Service(config, catalog, store)
        bot = Bot(service)
        admin_bot = AdminBot(service, main_bot=bot) if config.admin_token else None
        try:
            if check:
                await catalog.refresh()
                register(bot, include_admin=not bool(admin_bot))
                if admin_bot is not None:
                    register_admin(admin_bot)
                print(
                    f"CHECK OK: commands={len(bot.tree.get_commands())} "
                    f"admin_commands={len(admin_bot.tree.get_commands()) if admin_bot else 0} "
                    f"models={len(catalog.models)} monthly_budget={config.budget}"
                )
            elif admin_bot is not None:
                await asyncio.gather(
                    bot.start(config.token, reconnect=True),
                    admin_bot.start(config.admin_token, reconnect=True),
                )
            else:
                await bot.start(config.token, reconnect=True)
        finally:
            if admin_bot is not None:
                await admin_bot.close()
            await bot.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate config, catalog, commands and sandbox, no Discord writes",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ["httpx", "httpcore", "discord", "ddgs", "primp", "trafilatura", "asyncio"]:
        logging.getLogger(name).setLevel(logging.CRITICAL)
    if os.getenv("VOICE_DEBUG") == "1":
        logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)
        logging.getLogger("discord.voice_client").setLevel(logging.DEBUG)
    try:
        asyncio.run(main(args.check))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except (ValueError, discord.LoginFailure, discord.PrivilegedIntentsRequired) as error:
        # These types have controlled messages except the library exceptions.
        print(
            str(error)
            if isinstance(error, ValueError)
            else "Discord rechazó token o intents; revisa la configuración."
        )
        raise SystemExit(1)
    except Exception as error:
        print(f"No se pudo iniciar el bot ({type(error).__name__}).")
        raise SystemExit(1)
