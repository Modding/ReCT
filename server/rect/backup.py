"""Daily backup of the database to DATA_DIR/backup, with the last BACKUP_KEEP copies kept.

A backup is a complete SQLite file written with VACUUM INTO while the server keeps running. It is
written under a temporary name, checked and only then renamed, so a file with the final name is
never partial or broken. If the day's backup is missing after a restart, it is made up.

`python -m rect.backup` writes one right away, replacing the one of today.

Adapted from rct_backup.py of https://github.com/Inarisee/pv-portal-rct, which is under this license:

MIT License

Copyright (c) 2026 Inarisee

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import asyncio
import logging
import re
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path

from . import config

log = logging.getLogger("rect.backup")

HOUR = 2  # local time from which the day's backup is due
FIRST_CHECK_S = 120
CHECK_S = 600
NAME_RE = re.compile(r"rect-\d{4}-\d{2}-\d{2}\.db")


def existing(folder: Path) -> list[Path]:
    """Finished backups, oldest first."""
    return sorted(p for p in folder.glob("rect-*.db") if NAME_RE.fullmatch(p.name))


def path_for(folder: Path, day: date) -> Path:
    return folder / f"rect-{day.isoformat()}.db"


def due(folder: Path, now: datetime) -> bool:
    return now.hour >= HOUR and not path_for(folder, now.date()).exists()


def write(db_path: Path, final: Path) -> Path:
    """Writes a checked copy of the database to `final`."""
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = final.with_name(final.name + ".tmp")
    for leftover in final.parent.glob(tmp.name + "*"):  # of an aborted run
        leftover.unlink()
    started = time.monotonic()
    try:
        source = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=60)
        try:
            source.execute("VACUUM INTO ?", (str(tmp),))
        finally:
            source.close()
        copy = sqlite3.connect(tmp)
        try:
            result = copy.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            copy.close()
        if result != "ok":
            raise RuntimeError(f"backup check failed: {result}")
        tmp.replace(final)
    except BaseException:
        tmp.unlink(missing_ok=True)  # e.g. disk full: do not keep it full
        raise
    log.info("backup %s written (%.1f MB, %.1f s)", final, final.stat().st_size / 1e6, time.monotonic() - started)
    return final


def run(db_path: Path, folder: Path, day: date, keep: int) -> Path:
    """Writes the backup of the day, then deletes all but the newest `keep` (at least 1)."""
    for leftover in folder.glob("rect-*.db.tmp*"):  # of an aborted run on another day
        leftover.unlink()
    final = write(db_path, path_for(folder, day))
    for old in existing(folder)[: -max(keep, 1)]:
        old.unlink()
    return final


async def loop(db_path: Path) -> None:
    """Writes the daily backup in a worker thread; BACKUP_KEEP=0 turns it off."""
    if config.BACKUP_KEEP <= 0:
        log.info("daily backup is off (BACKUP_KEEP=0)")
        return
    folder = config.DATA_DIR / "backup"
    await asyncio.sleep(FIRST_CHECK_S)
    while True:
        try:
            now = datetime.now(config.TZ)
            if due(folder, now):
                await asyncio.to_thread(run, db_path, folder, now.date(), config.BACKUP_KEEP)
        except Exception:
            log.exception("backup failed; next try in %d s", CHECK_S)
        await asyncio.sleep(CHECK_S)


if __name__ == "__main__":
    print(run(config.DATA_DIR / "rect.db", config.DATA_DIR / "backup", datetime.now(config.TZ).date(), config.BACKUP_KEEP))
