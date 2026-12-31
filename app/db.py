import os, sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "./data"))

SCHEMA = """
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE policies(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE leave_types(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  tracked INTEGER NOT NULL DEFAULT 1,   -- has a balance
  remote INTEGER NOT NULL DEFAULT 0,    -- working, just not in the office
  paid INTEGER NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT 'day',     -- how amounts are shown: day | hour
  archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE rules(
  id INTEGER PRIMARY KEY,
  policy_id INTEGER NOT NULL REFERENCES policies ON DELETE CASCADE,
  type_id INTEGER NOT NULL REFERENCES leave_types,
  days REAL NOT NULL DEFAULT 0,
  accrual TEXT NOT NULL DEFAULT 'yearly',  -- yearly | monthly
  basis TEXT NOT NULL DEFAULT 'calendar',  -- calendar | hire
  prorate INTEGER NOT NULL DEFAULT 1,
  carry_cap REAL,                          -- days; NULL = unlimited
  waiting_days INTEGER NOT NULL DEFAULT 0,
  overdraft REAL NOT NULL DEFAULT 0,       -- days below zero allowed
  UNIQUE(policy_id, type_id));
CREATE TABLE users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw TEXT, role TEXT NOT NULL DEFAULT 'employee',  -- employee | admin
  team_id INTEGER REFERENCES teams ON DELETE SET NULL,
  policy_id INTEGER REFERENCES policies ON DELETE SET NULL,
  approver_id INTEGER REFERENCES users, approver2_id INTEGER REFERENCES users,
  start_date TEXT NOT NULL, workdays TEXT NOT NULL DEFAULT '01234',
  day_minutes INTEGER NOT NULL DEFAULT 480, active INTEGER NOT NULL DEFAULT 1,
  totp TEXT, totp_on INTEGER NOT NULL DEFAULT 0, session_ver INTEGER NOT NULL DEFAULT 0,
  feed_token TEXT NOT NULL UNIQUE, created TEXT NOT NULL);
CREATE TABLE holidays(day TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE blackouts(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
  team_id INTEGER REFERENCES teams ON DELETE CASCADE);
CREATE TABLE requests(
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users, type_id INTEGER NOT NULL REFERENCES leave_types,
  start TEXT NOT NULL, end TEXT NOT NULL,
  part TEXT NOT NULL DEFAULT 'full',    -- full | am | pm | hours
  hours_minutes INTEGER, note TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending', -- pending | approved | declined | cancelled
  step INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL);
CREATE TABLE request_days(
  request_id INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE,
  day TEXT NOT NULL, minutes INTEGER NOT NULL, PRIMARY KEY(request_id, day));
CREATE INDEX rd_day ON request_days(day);
CREATE INDEX rq_user ON requests(user_id, status);
CREATE TABLE request_log(
  id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE,
  at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE ledger(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
  type_id INTEGER NOT NULL REFERENCES leave_types, day TEXT NOT NULL,
  kind TEXT NOT NULL,                   -- accrual | carry | adjust
  year TEXT,                            -- first day of the leave year (accrual and carry)
  minutes INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT 'Time Off',
  created TEXT NOT NULL);
CREATE INDEX lg_user ON ledger(user_id, type_id);
CREATE TABLE synced(  -- the leave year last posted for each balance
  user_id INTEGER NOT NULL, type_id INTEGER NOT NULL, year TEXT NOT NULL, PRIMARY KEY(user_id, type_id));
CREATE TABLE audit(id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL,
  action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
"""

# Each entry brings an existing database from version n to n+1. Never edit one that has shipped.
MIGRATIONS = ["""
CREATE TABLE oauth_clients(id TEXT PRIMARY KEY, name TEXT NOT NULL, redirects TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE oauth_codes(
  hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, user_id INTEGER NOT NULL, redirect TEXT NOT NULL,
  challenge TEXT NOT NULL, can_decide INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE agent_tokens(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users, name TEXT NOT NULL, client_id TEXT,
  can_decide INTEGER NOT NULL DEFAULT 0, access_hash TEXT NOT NULL UNIQUE, access_expires REAL NOT NULL,
  refresh_hash TEXT UNIQUE, refresh_expires REAL, created TEXT NOT NULL, last_used TEXT);
"""]


def path():
    return DATA / "timeoff.db"


def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path(), isolation_level=None, check_same_thread=False, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init():
    c = connect()
    c.execute("PRAGMA journal_mode=WAL")
    if c.execute("PRAGMA user_version").fetchone()[0] == 0:
        c.executescript("BEGIN;" + SCHEMA + "PRAGMA user_version=1;COMMIT;")
    for v in range(c.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS) + 1):
        c.executescript(f"BEGIN;{MIGRATIONS[v - 1]}PRAGMA user_version={v + 1};COMMIT;")
    c.close()


@contextmanager
def tx(c):
    """Take the write lock up front, so a check and the write that follows it can't be split."""
    if c.in_transaction:
        yield c
        return
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def now():
    return datetime.now().isoformat(timespec="seconds")


def today():
    return date.today()


def one(c, sql, *a):
    return c.execute(sql, a).fetchone()


def rows(c, sql, *a):
    return c.execute(sql, a).fetchall()


def get(c, key, default=""):
    r = one(c, "SELECT value FROM settings WHERE key=?", key)
    return r[0] if r else default


def put(c, key, value):
    c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def audit(c, actor, action, detail=""):
    c.execute("INSERT INTO audit(at,actor,action,detail) VALUES(?,?,?,?)", (now(), actor, action, detail))
