"""Start ingest (TCP 8899) and web interface (8021) in one process."""

import asyncio
import faulthandler
import logging
import os
import shutil
import signal
import threading
import time
from pathlib import Path

from aiohttp import web

from . import auth, backup, config
from .db import Database
from .ingest import Connection
from .live import Hub
from .economics import MarketPrices
from .notify import Notifier
from .plant import Weather
from .web import make_app

log = logging.getLogger("rect")

STALL_EXIT_S = 300  # the hub ticks every 10 s


def adopt_old_data(old: Path, new: Path) -> bool:
    """Copies the data of the former Docker volume once; it stays unchanged there. The old server
    has ended by now, so the files are at rest. The database comes last and under a temporary
    name: an interrupted copy is started again."""
    if (new / "rect.db").exists() or not (old / "rect.db").is_file():
        return False
    log.info("copying the data of the old Docker volume")
    shutil.copytree(old, new, dirs_exist_ok=True, ignore=shutil.ignore_patterns("rect.db", "rect.db-shm"))
    tmp = new / "rect.db.copy"
    shutil.copy2(old / "rect.db", tmp)
    tmp.replace(new / "rect.db")
    log.info("data copied; the old volume is no longer needed")
    return True


def bootstrap_admin(db: Database) -> None:
    if db.one("SELECT 1 FROM users LIMIT 1"):
        return
    if len(config.ADMIN_PASSWORD) < 8:
        log.warning("no account exists: set ADMIN_PASSWORD (8+ characters) in .env and restart")
        return
    db.run(
        "INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 1, ?)",
        config.ADMIN_USERNAME, auth.hash_password(config.ADMIN_PASSWORD), int(time.time()),
    )
    log.info("created admin account %s", config.ADMIN_USERNAME)


def watchdog(hub: Hub, limit: float = STALL_EXIT_S, interval: float = 10.0, leave=os._exit) -> None:
    """Runs in a thread of its own: ends the process when the event loop hangs, so that Docker
    starts it again. Docker does not restart a container that is merely unhealthy."""
    while time.monotonic() - hub.last_tick <= limit:
        time.sleep(interval)
    log.critical("no sign of life for %d s, restarting", limit)
    faulthandler.dump_traceback()  # shows where it hangs
    leave(1)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    adopt_old_data(config.OLD_DATA_DIR, config.DATA_DIR)
    db = Database(config.DATA_DIR / "rect.db")
    bootstrap_admin(db)
    hub = Hub(db)

    ingest = await asyncio.start_server(
        lambda reader, writer: Connection(hub, reader, writer).run(), "0.0.0.0", config.INGEST_PORT
    )
    notifier = Notifier(db, hub)
    market = MarketPrices(db)
    weather = Weather(db)
    runner = web.AppRunner(make_app(db, hub, notifier, market, weather), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.WEB_PORT).start()
    log.info("ingest on :%d, web on :%d", config.INGEST_PORT, config.WEB_PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    ticker = asyncio.create_task(hub.run())
    notifications = asyncio.create_task(notifier.run())
    prices = asyncio.create_task(market.run())
    forecasts = asyncio.create_task(weather.run())
    backups = asyncio.create_task(backup.loop(db.path))
    threading.Thread(target=watchdog, args=(hub,), name="watchdog", daemon=True).start()
    await stop.wait()

    hub.flush_all()  # keep the running 5-minute bucket
    ticker.cancel()
    notifications.cancel()
    prices.cancel()
    forecasts.cancel()
    backups.cancel()
    await notifier.close()
    await market.close()
    await weather.close()
    ingest.close()
    await runner.cleanup()
    log.info("stopped")


if __name__ == "__main__":
    asyncio.run(main())
