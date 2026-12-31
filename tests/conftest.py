import os, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["DISABLE_JOBS"] = "1"
os.environ["TZ"] = "America/New_York"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from pathlib import Path
from app import db


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", Path(tmp_path))
    db.init()
    c = db.connect()
    c.execute("INSERT INTO policies VALUES(1,'Standard')")
    c.execute("INSERT INTO leave_types(id,name) VALUES(1,'Vacation')")
    c.execute("INSERT INTO teams VALUES(1,'Ops')")
    yield c
    c.close()


@pytest.fixture
def make(c):
    def user(name="Dana", start="2020-01-01", created="2026-01-01", **kw):
        f = dict(name=name, email=name.lower() + "@example.com", start_date=start, created=created, policy_id=1,
                 team_id=1, feed_token=name) | kw
        i = c.execute(f"INSERT INTO users({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values())).lastrowid
        return db.one(c, "SELECT * FROM users WHERE id=?", i)

    def rule(**kw):
        f = dict(policy_id=1, type_id=1, days=12) | kw
        c.execute(f"INSERT OR REPLACE INTO rules({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values()))
    user.rule = rule
    return user
