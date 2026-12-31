import asyncio, logging, os, sqlite3
from datetime import datetime
from pathlib import Path

from . import db, leave, notify

log = logging.getLogger("timeoff")


def backup_dir():
    return Path(os.environ.get("BACKUP_DIR") or db.DATA / "backups")


def backup():
    """A consistent copy, safe to take while people are using the app."""
    d = backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"timeoff-{datetime.now():%Y%m%d-%H%M%S}.db"
    tmp = out.with_suffix(".part")
    src, dst = db.connect(), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close(); src.close()
    os.chmod(tmp, 0o600)
    tmp.rename(out)
    for old in sorted(d.glob("timeoff-*.db"))[:-int(os.environ.get("BACKUP_KEEP", "30"))]:
        old.unlink()
    return out


def tick(now=None):
    now = now or datetime.now()
    day = str(now.date())
    c = db.connect()
    try:
        def due(key, hour):
            if now.hour >= hour and db.get(c, key) != day:
                db.put(c, key, day)
                return True
        if due("job_accrual", 0):
            for u in db.rows(c, "SELECT * FROM users WHERE active=1"):
                try:
                    leave.sync(c, u, now.date())
                except Exception:
                    log.exception("Could not update balances for user %s", u["id"])
            if db.get(c, "us_holidays") == "1" and db.get(c, "holiday_year") < str(now.year + 1):
                with db.tx(c):
                    leave.add_us_holidays(c, now.year + 1)
                    db.put(c, "holiday_year", now.year + 1)
        if due("job_backup", 2):
            try:
                backup()
                db.put(c, "backup_error", "")
            except Exception as e:
                log.exception("Backup failed")
                db.put(c, "backup_error", f"{day}: {type(e).__name__}. {e}")
        if due("job_digest", 8) and now.hour < 12 and now.weekday() < 5:
            notify.digest(c, now.date())
    finally:
        c.close()


async def run():
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception:
            log.exception("Scheduled work failed")
        await asyncio.sleep(60)
