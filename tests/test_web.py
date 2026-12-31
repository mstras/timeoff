import io, re
from datetime import date, timedelta
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pathlib import Path
from app import auth, db, ics, jobs, leave, main, notify, staff

H = {"x-form": "1", "origin": "http://testserver"}
PW = "correct horse battery"


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", Path(tmp_path)); monkeypatch.setattr(auth, "_secret", None); auth._fails.clear()
    monkeypatch.setenv("SETUP_CODE", "abc"); monkeypatch.setenv("BASE_URL", "http://testserver")
    sent = []
    monkeypatch.setattr(notify, "email", lambda to, subject, body, link="", label="": sent.append((to, subject, body, link)))
    monkeypatch.setattr(notify, "chat", lambda c, key, text: sent.append((key, text)))
    monkeypatch.setattr(notify, "pool", type("P", (), {"shutdown": lambda s, wait: None, "submit": lambda s, *a: None})())
    with TestClient(main.app) as a:
        a.sent = sent
        r = a.post("/setup", headers=H, data=dict(code="abc", name="Ada Admin", email="ada@example.com", start="2020-01-01", pw=PW))
        assert r.json() == {"go": "/admin"}
        yield a


def add(web, name, **kw):
    d = dict(name=name, email=name.split()[0].lower() + "@example.com", start_date="2020-01-01", policy_id=1, workdays=list("01234"), hours=8) | kw
    r = web.post("/people/new", headers=H, data=d).json()
    pid = int(r["go"].split("/")[-1])
    link = re.search(r'value="http://testserver(/password/[^"]+)"', web.get(f"/people/{pid}").text)[1]
    c = TestClient(main.app)
    assert c.post(link, headers=H, data={"pw": PW}).json() == {"go": "/"}
    assert "expired" in TestClient(main.app).get(link).text
    return pid, c


def monday(weeks=3):
    t = date.today() + timedelta(weeks=weeks)
    d = t - timedelta(days=t.weekday())
    with_hol = {str(h) for y in (d.year, d.year + 1) for h, _ in leave.us_holidays(y)}
    while any(str(d + timedelta(days=i)) in with_hol for i in range(5)):
        d += timedelta(days=7)
    return d


def test_every_page_opens(web):
    pid, dana = add(web, "Dana Diaz", new_team="Ops")
    for p in ["/", "/history", "/request", f"/request?person={pid}", "/approvals", "/calendar", "/calendar?m=2027-02&team=1", "/account", "/admin", "/people",
              "/people?gone=1", "/people/new", f"/people/{pid}", "/people/template.csv", "/policies", "/policies/1", "/holidays", "/reports", "/reports.xlsx", "/settings", "/healthz", "/sw.js"]:
        assert web.get(p).status_code == 200, p
    for p in ["/admin", "/people", f"/people/{pid}", "/policies", "/reports.xlsx", "/settings", "/holidays"]:
        assert dana.get(p).status_code == 400, p
    assert dana.post("/people/new", headers=H, data={"name": "x"}).status_code == 422


def test_request_approve_flow_and_privacy(web):
    _, amy = add(web, "Amy Approver", new_team="Ops")
    pid, dana = add(web, "Dana Diaz", team_id=1, approver_id=2)
    _, rob = add(web, "Rob Other", team_id=1)
    d = monday(); web.sent.clear()
    pv = dana.get("/api/preview", params=dict(type_id=2, start=d, end=d + timedelta(days=1), part="full")).json()
    assert pv["uses"] == "2 days"
    assert dana.post("/request", headers=H, data=dict(type_id=2, start=d, end=d + timedelta(days=1), note="Surgery")).json() == {"go": "/"}
    mail = next(s for s in web.sent if s[0] == "amy@example.com"); chat = next(s for s in web.sent if s[0] == "chat_approvals")
    assert "Sick" not in chat[1] and "sick" not in chat[1] and "Surgery" not in chat[1] and "/decide/" not in chat[1]
    m = f"/calendar?m={d:%Y-%m}"
    assert ">Dana Diaz</b>" not in rob.get(m).text
    assert rob.get("/r/1").status_code == 400
    link = mail[3].replace("http://testserver", "")
    anon = TestClient(main.app)
    assert "Approve" in anon.get(link).text and anon.get(link).status_code == 200
    assert "Waiting" in dana.get("/r/1").text                      # opening the link changed nothing
    assert rob.post("/r/1/decide", headers=H, data={"choice": "approve"}).status_code == 422
    assert dana.post("/r/1/decide", headers=H, data={"choice": "approve"}).status_code == 422
    assert anon.post(link, headers=H, data={"choice": "approve"}).json() == {"go": "/decided/approved"}
    assert anon.post(link, headers=H, data={"choice": "decline", "note": "x"}).status_code == 422
    assert any(s[0] == "dana@example.com" and "approved" in s[1] for s in web.sent)
    t = rob.get(m).text
    assert "Dana Diaz: Out" in t and "Sick" not in t and "Surgery" not in t
    assert "Dana Diaz: Sick" in amy.get(m).text
    c = db.connect()
    feed = lambda n: web.get(f"/feed/{db.one(c, 'SELECT feed_token FROM users WHERE name=?', n)[0]}.ics").text
    assert "Dana Diaz: Out" in feed("Rob Other") and "Sick" not in feed("Rob Other") and "Dana Diaz: Sick" in feed("Amy Approver")
    c.close()
    assert web.get("/feed/nope.ics").status_code == 404
    assert dana.post("/r/1/cancel", headers=H).json() == {"go": "/"}


def test_admin_records_and_overrides(web):
    pid, dana = add(web, "Dana Diaz"); d = monday()
    data = dict(type_id=3, person=pid, start=d, end=d + timedelta(days=4))
    assert "more personal" in web.post("/request", headers=H, data=data).json()["error"]
    assert web.post("/request", headers=H, data=data | {"override": "1"}).json() == {"go": f"/people/{pid}"}
    assert dana.post("/request", headers=H, data=data | {"override": "1", "person": 1}).status_code == 422
    assert web.post("/request", headers=H, data=dict(type_id=1, start=d, end=d)).json() == {"go": "/"}
    assert "Approved" in web.get("/r/2").text


def test_cross_site_and_sessions(web):
    assert web.post("/logout", headers={"origin": "https://evil.example"}).status_code == 403
    assert web.post("/logout").status_code == 403
    pid, dana = add(web, "Dana Diaz")
    form = dict(name="Dana Diaz", email="dana@example.com", start_date="2020-01-01", policy_id=1, workdays=list("01234"), hours=8)
    assert web.post(f"/people/{pid}", headers=H, data=form).json()["go"]   # no "active": has left
    assert dana.get("/", follow_redirects=False).status_code == 303
    assert "at least one admin" in web.post("/people/1", headers=H, data=form | {"name": "Ada", "email": "ada@example.com", "active": "1"}).json()["error"]
    anon = TestClient(main.app)
    for _ in range(8):
        assert "match" in anon.post("/login", headers=H, data=dict(email="ada@example.com", pw="wrong")).json()["error"]
    assert "Too many" in anon.post("/login", headers=H, data=dict(email="ada@example.com", pw=PW)).json()["error"]
    assert anon.get("/login?next=//evil.example").text.count("evil") == 0
    assert anon.get("/setup", follow_redirects=False).status_code == 303


def test_two_step(web):
    import pyotp
    web.post("/account/2fa", headers=H, data={"action": "start"})
    key = re.search(r"type this key: (\w+)", web.get("/account").text)[1]
    assert web.post("/account/2fa", headers=H, data={"action": "on", "code": "000000"}).status_code == 422
    assert web.post("/account/2fa", headers=H, data={"action": "on", "code": pyotp.TOTP(key).now()}).json()["go"]
    a = TestClient(main.app); cred = dict(email="ada@example.com", pw=PW)
    assert a.post("/login", headers=H, data=cred).json() == {"need": "code"}
    assert a.post("/login", headers=H, data=cred | {"code": pyotp.TOTP(key).now()}).status_code == 422  # already used
    auth._used_codes.clear()
    assert a.post("/login", headers=H, data=cred | {"code": pyotp.TOTP(key).now()}).json() == {"go": "/"}


def test_import_is_all_or_nothing(web):
    head = "Name,Email,Start_Date,Team,Policy,Approver_Email\n"
    up = lambda t: web.post("/people/import", headers=H, files={"file": ("s.csv", t.encode("utf-8-sig"))}).json()
    e = up(head + "Bo,bo@example.com,3/15/2024,Ops,,cy@example.com\nCy,cy@example.com,soon,Ops,Gold,\n")["error"]
    assert "Row 3" in e and "Gold" in e and "Bo<" not in web.get("/people").text
    assert up(head + "Bo,bo@example.com,3/15/2024,Ops,,cy@example.com\nCy,cy@example.com,2024-01-02,Ops,standard,\n") == {"go": "/people"}
    assert "approved by Cy" in web.get("/people").text


def test_policy_change_updates_balance(web):
    f = dict(name="Standard", on_1="1", days_1="20", accrual_1="yearly", basis_1="calendar", prorate_1="1", carry_1="", over_1="0", wait_1="0")
    assert web.post("/policies/1", headers=H, data=f).json()["go"]
    t = web.get("/").text
    assert "20 days <small>" in t and "Sick" not in t
    assert web.post("/people/1/balance", headers=H, data=dict(type_id=1, amount="7.5", note="Opening")).json()["go"]
    assert "7.5 days <small>" in web.get("/").text


def test_excel_has_no_live_formulas_and_clips_to_range(web):
    d = monday()
    web.post("/request", headers=H, data=dict(type_id=1, start=d, end=d + timedelta(days=4), note="=1+1"))
    wb = load_workbook(io.BytesIO(web.get(f"/reports.xlsx?start={d}&end={d + timedelta(days=1)}").content))
    assert wb["Payroll totals"]["F2"].value == 16
    assert wb["Leave taken"]["J2"].data_type == "s" and wb["Leave taken"]["I2"].value == 16


def test_backup_and_nightly_work(web, monkeypatch):
    import sqlite3
    from datetime import datetime
    monkeypatch.setenv("BACKUP_KEEP", "2")
    y = date.today().year
    jobs.tick(datetime(y + 1, 1, 4, 8, 30)); jobs.tick(datetime(y + 1, 1, 4, 8, 31))
    f = list(jobs.backup_dir().glob("*.db"))
    assert len(f) == 1 and sqlite3.connect(f[0]).execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    c = db.connect()
    assert db.one(c, "SELECT COUNT(*) FROM holidays WHERE day LIKE ?", f"{y + 2}%")[0] >= 10
    assert db.one(c, "SELECT SUM(minutes) FROM ledger WHERE type_id=1")[0] == (5 + 15) * 480
    c.close()


def test_calendar_lines_fold_and_escape():
    assert ics.esc("a,b;c\n") == "a\\,b\\;c\\n"
    assert all(len(x) <= 75 for x in ics.fold("SUMMARY:" + "é" * 200).split(b"\r\n"))
