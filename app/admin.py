import csv, io, secrets
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, Response

from . import auth, db, jobs, leave, notify, reports
from .leave import Problem
from .web import admin, conn, day, go, num, page, site

r = APIRouter(dependencies=[Depends(admin)])


def person(c, pid):
    p = db.one(c, "SELECT * FROM users WHERE id=?", pid)
    if not p:
        raise Problem("That person doesn't exist.")
    return p


@r.get("/admin")
def hub(request: Request, c=Depends(conn)):
    n = lambda t, w="": db.one(c, f"SELECT COUNT(*) FROM {t} {w}")[0]
    return page(request, "admin", people=n("users", "WHERE active=1"), policies=n("policies"), types=n("leave_types", "WHERE archived=0"),
                trouble=[db.get(c, k) for k in ("mail_error", "chat_error", "backup_error") if db.get(c, k)])


# People

@r.get("/people")
def people(request: Request, gone: int = 0, c=Depends(conn)):
    ps = db.rows(c, """SELECT u.*, t.name team, p.name policy, a.name approver FROM users u LEFT JOIN teams t ON t.id=u.team_id
        LEFT JOIN policies p ON p.id=u.policy_id LEFT JOIN users a ON a.id=u.approver_id WHERE u.active=? ORDER BY u.name""", 0 if gone else 1)
    return page(request, "people", people=ps, gone=gone, teams=db.rows(c, "SELECT * FROM teams ORDER BY name"))


def form_page(request, c, p):
    ctx = {}
    if p:
        ctx = dict(balances=leave.balances(c, p), reqs=[leave.load(c, x["id"]) for x in db.rows(c, "SELECT id FROM requests WHERE user_id=? ORDER BY start DESC LIMIT 30", p["id"])],
                   ledger=db.rows(c, "SELECT l.*, t.name type, t.unit FROM ledger l JOIN leave_types t ON t.id=l.type_id WHERE user_id=? ORDER BY l.id DESC LIMIT 60", p["id"]),
                   invite=f"{site(request)}/password/{auth.password_link_token(p)}" if p["active"] else "")
    return page(request, "person", p=p, teams=db.rows(c, "SELECT * FROM teams ORDER BY name"), policies=db.rows(c, "SELECT * FROM policies ORDER BY id"),
                others=db.rows(c, "SELECT id,name FROM users WHERE active=1 AND id<>? ORDER BY name", p["id"] if p else 0), t=db.today(), mail=notify.mail_ready(), **ctx)


@r.get("/people/new")
def new_person(request: Request, c=Depends(conn)):
    return form_page(request, c, None)


@r.get("/people/template.csv")
def template():
    text = ",".join(reports.COLUMNS) + "\nJordan Lee,jordan@example.com,2024-03-15,Operations,Standard,sam@example.com,,employee,8\n"
    return Response(text, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=staff-template.csv"})


@r.post("/people/import")
def import_people(request: Request, file: UploadFile = File(...), c=Depends(conn)):
    raw = file.file.read(2_000_001)
    if len(raw) > 2_000_000:
        raise Problem("That file is too big for a staff list.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    try:
        ps = reports.parse_people(c, text)
    except csv.Error:
        raise Problem("That doesn't look like a CSV file.")
    with db.tx(c):
        for p in ps:
            tid = None
            if p.get("team"):
                c.execute("INSERT OR IGNORE INTO teams(name) VALUES(?)", (p["team"],))
                tid = db.one(c, "SELECT id FROM teams WHERE name=?", p["team"])[0]
            c.execute("""INSERT INTO users(name,email,role,team_id,policy_id,start_date,day_minutes,feed_token,created) VALUES(?,?,?,?,?,?,?,?,?)""",
                      (p["name"], p["email"], p["role"], tid, p["policy_id"], p["start_date"], p["day_minutes"], secrets.token_urlsafe(24), db.now()))
        for p in ps:
            for col, k in (("approver_id", "approver_email"), ("approver2_id", "second_approver_email")):
                if p.get(k):
                    c.execute(f"UPDATE users SET {col}=(SELECT id FROM users WHERE email=?) WHERE email=?", (p[k], p["email"]))
            leave.sync(c, db.one(c, "SELECT * FROM users WHERE email=?", p["email"]))
        db.audit(c, request.state.user["name"], "Imported staff", f"{len(ps)} people")
    return go(request, "/people", f"{len(ps)} people added. Open each one to send an invite or set an opening balance")


@r.get("/people/{pid}")
def show_person(pid: int, request: Request, c=Depends(conn)):
    return form_page(request, c, person(c, pid))


@r.post("/people/{pid}")
async def save_person(pid: str, request: Request, c=Depends(conn)):
    f = await request.form()
    p = person(c, int(pid)) if pid != "new" else None
    name, email = f.get("name", "").strip(), f.get("email", "").strip().lower()
    if not name or "@" not in email:
        raise Problem("Enter a name and an email address.")
    if db.one(c, "SELECT 1 FROM users WHERE email=? AND id<>?", email, p["id"] if p else 0):
        raise Problem("Someone already uses that email address.")
    wd = "".join(sorted(x for x in f.getlist("workdays") if x in "0123456" and len(x) == 1))
    if not wd:
        raise Problem("Choose at least one working day.")
    ref = lambda k: int(f[k]) if f.get(k, "").isdigit() else None
    team = ref("team_id")
    v = dict(name=name, email=email, role="admin" if f.get("role") == "admin" else "employee", team_id=team, policy_id=ref("policy_id"),
             approver_id=ref("approver_id"), approver2_id=ref("approver2_id"), start_date=str(day(f.get("start_date"), "start date")),
             workdays=wd, day_minutes=round(num(f.get("hours"), "Hours per day", 1, 24) * 60), active=1 if not p or f.get("active") else 0)
    if p and p["id"] in (v["approver_id"], v["approver2_id"]):
        raise Problem("People can't approve their own leave.")
    if v["approver2_id"] and not v["approver_id"]:
        v["approver_id"], v["approver2_id"] = v["approver2_id"], None
    if v["approver_id"] == v["approver2_id"]:
        v["approver2_id"] = None
    with db.tx(c):
        if f.get("new_team", "").strip():
            c.execute("INSERT OR IGNORE INTO teams(name) VALUES(?)", (f["new_team"].strip(),))
            v["team_id"] = db.one(c, "SELECT id FROM teams WHERE name=?", f["new_team"].strip())[0]
        if p:
            if p["role"] == "admin" and p["active"] and (v["role"] != "admin" or not v["active"]) and \
                    db.one(c, "SELECT COUNT(*) FROM users WHERE role='admin' AND active=1")[0] == 1:
                raise Problem("Time Off needs at least one admin.")
            c.execute(f"UPDATE users SET {','.join(k + '=?' for k in v)} WHERE id=?", (*v.values(), p["id"]))
            if p["active"] and not v["active"]:
                c.execute("UPDATE users SET session_ver=session_ver+1 WHERE id=?", (p["id"],))
            if v["role"] != "admin" or not v["active"]:
                c.execute("DELETE FROM agent_tokens WHERE user_id=?", (p["id"],))
            new = person(c, p["id"])
            if any(p[k] != new[k] for k in ("workdays", "day_minutes")):
                leave.recount(c, user_id=p["id"])
            changed = ", ".join(k.replace("_id", "").replace("_", " ") for k in v if p[k] != new[k])
            if changed:
                db.audit(c, request.state.user["name"], f"Changed {name}", changed)
        else:
            v |= dict(feed_token=secrets.token_urlsafe(24), created=db.now())
            i = c.execute(f"INSERT INTO users({','.join(v)}) VALUES({','.join('?' * len(v))})", tuple(v.values())).lastrowid
            new = person(c, i)
            db.audit(c, request.state.user["name"], f"Added {name}")
        leave.sync(c, new)
    return go(request, f"/people/{new['id']}", "Saved" if p else f"{name} added. Send the invite so they can sign in")


@r.post("/people/{pid}/invite")
def invite(pid: int, request: Request, c=Depends(conn)):
    p = person(c, pid)
    if not notify.mail_ready():
        raise Problem("Email isn't set up. Copy the link and send it yourself.")
    notify.email(p["email"], "Set up your Time Off sign-in", f"Hi {p['name'].split()[0]},\n\n{request.state.user['name']} added you to Time Off, where you request time off and see your balance. "
                 "Choose a password to get started. The link works for 7 days.", f"{notify.base()}/password/{auth.password_link_token(p)}", "Choose a password")
    return go(request, f"/people/{pid}", f"Invite sent to {p['email']}")


@r.post("/people/{pid}/reset-2fa")
def reset_2fa(pid: int, request: Request, c=Depends(conn)):
    p = person(c, pid)
    c.execute("UPDATE users SET totp=NULL, totp_on=0, session_ver=session_ver+1 WHERE id=?", (pid,))
    db.audit(c, request.state.user["name"], f"Turned off two-step sign-in for {p['name']}")
    return go(request, f"/people/{pid}", "Two-step sign-in is off for this person")


@r.post("/people/{pid}/balance")
def balance(pid: int, request: Request, type_id: int = Form(0), amount: str = Form(""), note: str = Form(""), c=Depends(conn)):
    p = person(c, pid)
    t = db.one(c, "SELECT * FROM leave_types WHERE id=?", type_id)
    if not t:
        raise Problem("Choose a leave type.")
    n = num(amount, "The balance", -2000, 5000)
    with db.tx(c):
        diff = leave.set_balance(c, p, type_id, round(n * (p["day_minutes"] if t["unit"] == "day" else 60)), note, request.state.user["name"])
        db.audit(c, request.state.user["name"], f"Set {p['name']}'s {t['name']} balance", f"{leave.fmt(diff, t['unit'], p['day_minutes'])} change. {note.strip()}")
    return go(request, f"/people/{pid}", "Balance updated" if diff else "The balance was already that amount")


@r.post("/teams/{tid}")
def team(tid: int, request: Request, name: str = Form(""), remove: str = Form(""), c=Depends(conn)):
    if remove:
        c.execute("DELETE FROM teams WHERE id=?", (tid,))
        return go(request, "/people", "Team removed. Its people are kept")
    if not name.strip() or db.one(c, "SELECT 1 FROM teams WHERE name=? AND id<>?", name.strip(), tid):
        raise Problem("Enter a team name that isn't already used.")
    c.execute("UPDATE teams SET name=? WHERE id=?", (name.strip(), tid))
    return go(request, "/people", "Team renamed")


# Policies and leave types

@r.get("/policies")
def policies(request: Request, c=Depends(conn)):
    ps = [dict(p) | {"rules": db.rows(c, "SELECT r.*, t.name, t.tracked, t.unit FROM rules r JOIN leave_types t ON t.id=type_id WHERE policy_id=? AND archived=0 ORDER BY r.id", p["id"]),
                     "n": db.one(c, "SELECT COUNT(*) FROM users WHERE policy_id=? AND active=1", p["id"])[0]} for p in db.rows(c, "SELECT * FROM policies ORDER BY id")]
    return page(request, "policies", policies=ps, types=db.rows(c, "SELECT * FROM leave_types ORDER BY archived, id"))


def sync_policy(c, pid):
    for u in db.rows(c, "SELECT * FROM users WHERE policy_id=? AND active=1", pid):
        leave.sync(c, u)


@r.post("/policies")
def add_policy(request: Request, name: str = Form(""), source: int = Form(0), c=Depends(conn)):
    name = name.strip()
    if not name or db.one(c, "SELECT 1 FROM policies WHERE name=?", name):
        raise Problem("Enter a policy name that isn't already used.")
    with db.tx(c):
        pid = c.execute("INSERT INTO policies(name) VALUES(?)", (name,)).lastrowid
        cols = "type_id,days,accrual,basis,prorate,carry_cap,waiting_days,overdraft"
        c.execute(f"INSERT INTO rules(policy_id,{cols}) SELECT ?,{cols} FROM rules WHERE policy_id=?", (pid, source))
        db.audit(c, request.state.user["name"], f"Added policy {name}")
    return go(request, f"/policies/{pid}")


@r.get("/policies/{pid}")
def policy(pid: int, request: Request, c=Depends(conn)):
    p = db.one(c, "SELECT * FROM policies WHERE id=?", pid)
    if not p:
        raise Problem("That policy doesn't exist.")
    rs = {x["type_id"]: x for x in db.rows(c, "SELECT * FROM rules WHERE policy_id=?", pid)}
    return page(request, "policy", p=p, rules=rs, types=db.rows(c, "SELECT * FROM leave_types WHERE archived=0 ORDER BY id"),
                n=db.one(c, "SELECT COUNT(*) FROM users WHERE policy_id=? AND active=1", pid)[0])


@r.post("/policies/{pid}")
async def save_policy(pid: int, request: Request, c=Depends(conn)):
    f = await request.form()
    p = db.one(c, "SELECT * FROM policies WHERE id=?", pid)
    name = f.get("name", "").strip()
    if not p or not name or db.one(c, "SELECT 1 FROM policies WHERE name=? AND id<>?", name, pid):
        raise Problem("Enter a policy name that isn't already used.")
    with db.tx(c):
        c.execute("UPDATE policies SET name=? WHERE id=?", (name, pid))
        for t in db.rows(c, "SELECT * FROM leave_types WHERE archived=0"):
            g = lambda k: f.get(f"{k}_{t['id']}", "").strip()
            if not g("on"):
                c.execute("DELETE FROM rules WHERE policy_id=? AND type_id=?", (pid, t["id"]))
                continue
            v = dict(days=0, accrual="yearly", basis="calendar", prorate=1, carry_cap=None, waiting_days=int(num(g("wait") or 0, "The waiting period", 0, 730)), overdraft=0)
            if t["tracked"]:
                v |= dict(days=num(g("days") or 0, f"{t['name']} days per year"), accrual="monthly" if g("accrual") == "monthly" else "yearly",
                          basis="hire" if g("basis") == "hire" else "calendar", prorate=1 if g("prorate") else 0,
                          carry_cap=None if g("carry") == "" else num(g("carry"), "Carryover"), overdraft=num(g("over") or 0, "Days below zero"))
            c.execute(f"""INSERT INTO rules(policy_id,type_id,{','.join(v)}) VALUES(?,?,{','.join('?' * len(v))})
                ON CONFLICT(policy_id,type_id) DO UPDATE SET {','.join(k + '=excluded.' + k for k in v)}""", (pid, t["id"], *v.values()))
        sync_policy(c, pid)
        db.audit(c, request.state.user["name"], f"Changed policy {name}")
    return go(request, "/policies", "Policy saved and balances updated")


@r.post("/policies/{pid}/delete")
def delete_policy(pid: int, request: Request, c=Depends(conn)):
    if db.one(c, "SELECT 1 FROM users WHERE policy_id=?", pid):
        raise Problem("People still use this policy. Move them to another one first.")
    c.execute("DELETE FROM policies WHERE id=?", (pid,))
    return go(request, "/policies", "Policy deleted")


@r.post("/types/{tid}")
def save_type(tid: str, request: Request, name: str = Form(""), tracked: str = Form(""), remote: str = Form(""), paid: str = Form(""),
              unit: str = Form("day"), archived: str = Form(""), c=Depends(conn)):
    i = int(tid) if tid.isdigit() else 0
    name = name.strip()
    if not name or db.one(c, "SELECT 1 FROM leave_types WHERE name=? AND id<>?", name, i):
        raise Problem("Enter a leave type name that isn't already used.")
    v = (name, bool(remote), bool(paid), "hour" if unit == "hour" else "day")
    if i:
        c.execute("UPDATE leave_types SET name=?, remote=?, paid=?, unit=?, archived=? WHERE id=?", (*v, bool(archived), i))
    else:
        c.execute("INSERT INTO leave_types(name,remote,paid,unit,tracked) VALUES(?,?,?,?,?)", (*v, bool(tracked)))
    db.audit(c, request.state.user["name"], f"Saved leave type {name}")
    return go(request, "/policies", "Leave type saved" if i else "Leave type added. Turn it on in each policy that offers it")


# Company days

@r.get("/holidays")
def holidays(request: Request, c=Depends(conn)):
    t = db.today()
    return page(request, "holidays", hol=db.rows(c, "SELECT * FROM holidays WHERE day>=? ORDER BY day", f"{t.year}-01-01"), t=t,
                blackouts=db.rows(c, "SELECT b.*, t.name team FROM blackouts b LEFT JOIN teams t ON t.id=team_id WHERE end>=? ORDER BY start", str(t)),
                teams=db.rows(c, "SELECT * FROM teams ORDER BY name"))


@r.post("/holidays")
def save_holiday(request: Request, action: str = Form("add"), when: str = Form(""), name: str = Form(""), year: int = Form(0), c=Depends(conn)):
    with db.tx(c):
        if action == "us":
            if not 2000 <= year <= 2100:
                raise Problem("Enter a year.")
            msg = f"{leave.add_us_holidays(c, year)} holidays added for {year}"
        else:
            d = str(day(when))
            if action == "remove":
                c.execute("DELETE FROM holidays WHERE day=?", (d,))
                msg = "Holiday removed"
            else:
                if not name.strip():
                    raise Problem("Enter a name for the holiday.")
                c.execute("INSERT OR REPLACE INTO holidays VALUES(?,?)", (d, name.strip()))
                msg = "Holiday added"
            leave.recount(c, day=d)
        db.audit(c, request.state.user["name"], msg, f"{when} {name}".strip())
    return go(request, "/holidays", msg)


@r.post("/blackouts")
def save_blackout(request: Request, remove: int = Form(0), name: str = Form(""), start: str = Form(""), end: str = Form(""), team_id: str = Form(""), c=Depends(conn)):
    if remove:
        c.execute("DELETE FROM blackouts WHERE id=?", (remove,))
        return go(request, "/holidays", "Blocked dates removed")
    a, b = day(start, "first day"), day(end or start, "last day")
    if b < a or not name.strip():
        raise Problem("Enter a reason, and a last day that isn't before the first day.")
    c.execute("INSERT INTO blackouts(name,start,end,team_id) VALUES(?,?,?,?)", (name.strip(), str(a), str(b), int(team_id) if team_id.isdigit() else None))
    db.audit(c, request.state.user["name"], "Blocked dates", f"{name}: {a} to {b}")
    return go(request, "/holidays", "Dates blocked. Leave already booked is not affected")


# Reports

def span(start, end):
    t = db.today()
    a = day(start) if start else t.replace(day=1)
    b = day(end) if end else (leave.add_months(a.replace(day=1), 1) - timedelta(days=1))
    if b < a:
        raise Problem("The last day is before the first day.")
    return a, b


@r.get("/reports")
def report(request: Request, start: str = "", end: str = "", c=Depends(conn)):
    a, b = span(start, end)
    return page(request, "reports", start=a, end=b, rows=reports.taken(c, a, b))


@r.get("/reports.xlsx")
def report_file(start: str = "", end: str = "", c=Depends(conn)):
    a, b = span(start, end)
    return Response(reports.workbook(c, a, b), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=time-off-{a}-to-{b}.xlsx"})


# Settings

@r.get("/settings")
def settings(request: Request, c=Depends(conn)):
    token = db.get(c, "company_feed")
    feed = f"{site(request)}/feed/{token}.ics" if token else ""
    add = "https://calendar.google.com/calendar/r?" + urlencode({"cid": "webcal://" + feed.split("://", 1)[1]}) if feed else ""
    files = sorted(jobs.backup_dir().glob("timeoff-*.db"), reverse=True)
    return page(request, "settings", feed=feed, add=add, public=notify.base().startswith("https"), s={k: db.get(c, k) for k in ("chat_approvals", "chat_team", "mail_error", "chat_error", "backup_error", "us_holidays")},
                mail=notify.mail_ready(), base=notify.base(), backups=[f.name for f in files[:5]], google=bool(notify.env("GOOGLE_CLIENT_ID")),
                audit=db.rows(c, "SELECT * FROM audit ORDER BY id DESC LIMIT 60"))


@r.post("/settings")
def save_settings(request: Request, action: str = Form("save"), chat_approvals: str = Form(""), chat_team: str = Form(""), us_holidays: str = Form(""), c=Depends(conn)):
    u = request.state.user
    if action == "mail":
        if not notify.mail_ready():
            raise Problem("Set BASE_URL, SMTP_HOST and SMTP_FROM first, then restart.")
        notify.email(u["email"], "Time Off test email", "Email from Time Off is working.", notify.base())
        return go(request, "/settings", f"Test sent to {u['email']}. Reload this page if it doesn't arrive; any error shows here")
    if action in ("feed", "feed_off"):
        db.put(c, "company_feed", secrets.token_urlsafe(24) if action == "feed" else "")
        db.audit(c, u["name"], "Made a company calendar link" if action == "feed" else "Turned off the company calendar link")
        return go(request, "/settings#calendar", "Company calendar link is ready" if action == "feed" else "Company calendar link is off")
    if action == "backup":
        return go(request, "/settings", f"Saved {jobs.backup().name}")
    for k, v in (("chat_approvals", chat_approvals.strip()), ("chat_team", chat_team.strip())):
        if v and not v.startswith("https://chat.googleapis.com/"):
            raise Problem("Google Chat links start with https://chat.googleapis.com/")
        new = v != db.get(c, k)
        db.put(c, k, v)
        if v and new:
            notify.chat(c, k, "Time Off is connected to this space.")
    db.put(c, "us_holidays", "1" if us_holidays else "0")
    db.audit(c, u["name"], "Changed settings")
    return go(request, "/settings", "Settings saved")


@r.get("/backups/{name}")
def download(name: str):
    f = next((x for x in jobs.backup_dir().glob("timeoff-*.db") if x.name == name), None)
    if not f:
        raise Problem("That backup no longer exists.")
    return FileResponse(f, filename=name)
