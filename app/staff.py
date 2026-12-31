import calendar as cal
import secrets, time
from datetime import date, timedelta

import pyotp, segno
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, Response

from . import auth, db, ics, leave, notify
from .leave import Problem
from .web import conn, day, go, num, page, queue, site, user

r = APIRouter()


def away(c, viewer, start, end, team=None):
    """Who is away between two dates, showing the leave type only to people allowed to see it."""
    out = []
    for x in db.rows(c, """SELECT q.*, u.name, u.team_id, u.approver_id, u.approver2_id, t.name type, t.remote
            FROM requests q JOIN users u ON u.id=q.user_id JOIN leave_types t ON t.id=q.type_id
            WHERE q.status IN ('approved','pending') AND u.active=1 AND q.start<=? AND q.end>=?
            AND EXISTS(SELECT 1 FROM request_days WHERE request_id=q.id AND day BETWEEN ? AND ?)
            AND (? IS NULL OR u.team_id=?) ORDER BY q.start, u.name""", str(end), str(start), str(start), str(end), team, team):
        see = leave.can_see_type(viewer, x)
        if x["status"] == "pending" and not see:
            continue
        out.append(dict(x) | {"label": x["type"] if see else ("Remote" if x["remote"] else "Out"), "see": see})
    return out


@r.get("/")
def home(request: Request, u=Depends(user), c=Depends(conn)):
    t = db.today()
    mine = [leave.load(c, x["id"]) for x in db.rows(c, """SELECT id FROM requests WHERE user_id=?
        AND (end>=? OR (status='declined' AND created>=?)) AND status<>'cancelled' ORDER BY start""", u["id"], str(t), str(t - timedelta(days=14)))]
    past = db.rows(c, "SELECT COUNT(*) n FROM requests WHERE user_id=?", u["id"])[0]["n"]
    today = [a for a in away(c, u, t, t) if a["status"] == "approved"]
    week = [a for a in away(c, u, t + timedelta(days=1), t + timedelta(days=7)) if a["status"] == "approved" and a["user_id"] != u["id"]]
    hol = db.one(c, "SELECT * FROM holidays WHERE day>=? ORDER BY day", str(t))
    return page(request, "home", balances=leave.balances(c, u), mine=mine, past=past, today=today, week=week, hol=hol, t=t)


@r.get("/history")
def history(request: Request, u=Depends(user), c=Depends(conn)):
    reqs = [leave.load(c, x["id"]) for x in db.rows(c, "SELECT id FROM requests WHERE user_id=? ORDER BY start DESC LIMIT 300", u["id"])]
    led = db.rows(c, "SELECT l.*, t.name type, t.unit FROM ledger l JOIN leave_types t ON t.id=l.type_id WHERE user_id=? ORDER BY l.day DESC, l.id DESC LIMIT 300", u["id"])
    return page(request, "history", reqs=reqs, ledger=led, person=u)


def person_for(c, u, for_id):
    """Admins can record leave for someone else."""
    if for_id and u["role"] == "admin" and int(for_id) != u["id"]:
        p = db.one(c, "SELECT * FROM users WHERE id=? AND active=1", int(for_id))
        if not p:
            raise Problem("That person isn't active.")
        return p
    return u


@r.get("/request")
def request_form(request: Request, person: int = 0, u=Depends(user), c=Depends(conn)):
    p = person_for(c, u, person)
    return page(request, "request", person=p, balances=leave.balances(c, p), other=p["id"] != u["id"], t=db.today())


@r.get("/api/preview")
def preview(type_id: int = 0, start: str = "", end: str = "", part: str = "full", hours: str = "", person: int = 0,
            override: str = "", u=Depends(user), c=Depends(conn)):
    p = person_for(c, u, person)
    try:
        a = day(start)
        b = a if part != "full" else day(end or start)
        rule, days, after = leave.check(c, p, type_id, a, b, part, round(float(hours or 0) * 60) if part == "hours" else None,
                                        bool(override) and p["id"] != u["id"])
    except (Problem, ValueError) as e:
        return JSONResponse({"error": str(e) if isinstance(e, Problem) else "Enter the hours as a number."})
    f = lambda m: leave.fmt(m, rule["unit"], p["day_minutes"])
    team = [x["name"] for x in away(c, u, a, b, p["team_id"]) if x["user_id"] != p["id"] and not x["remote"]] if p["team_id"] else []
    return {"uses": f(sum(m for _, m in days)), "after": f(after) if after is not None else None, "type": rule["name"],
            "others": sorted(set(team)), "free": (b - a).days + 1 - len(days)}


@r.post("/request")
def request_save(request: Request, type_id: int = Form(0), start: str = Form(""), end: str = Form(""), part: str = Form("full"),
                 hours: str = Form(""), note: str = Form(""), person: int = Form(0), override: str = Form(""), u=Depends(user), c=Depends(conn)):
    p = person_for(c, u, person)
    other = p["id"] != u["id"]
    if part not in ("full", "am", "pm", "hours"):
        raise Problem("Choose how much of the day.")
    a = day(start, "first day")
    b = a if part != "full" else day(end or start, "last day")
    hm = round(num(hours, "Hours", .25, 24) * 60) if part == "hours" else None
    rid = leave.submit(c, p, type_id, a, b, part, hm, note, by=u if other else None, override=bool(override) and other)
    if other:
        notify.recorded(c, rid, u["name"])
        return go(request, f"/people/{p['id']}", "Time off recorded")
    notify.requested(c, rid)
    st = leave.load(c, rid)["status"]
    return go(request, "/", "Request sent" if st == "pending" else "Time off booked")


def detail(request, c, u, req, token=None):
    a, b = leave.D(req["start"]), leave.D(req["end"])
    p = db.one(c, "SELECT * FROM users WHERE id=?", req["user_id"])
    bal = next((x for x in leave.balances(c, p) if x["rule"]["type_id"] == req["type_id"]), None)
    others = [x for x in away(c, u, a, b, p["team_id"]) if x["user_id"] != p["id"]] if p["team_id"] else []
    names = [x["name"] for x in db.rows(c, f"SELECT name FROM users WHERE id IN ({','.join('?' * len(w))})", *w)] if (w := leave.waiting_on(c, req)) else []
    return page(request, "detail", req=req, bal=bal, others=others, token=token, waiting_names=names, viewer=u,
                log=db.rows(c, "SELECT * FROM request_log WHERE request_id=? ORDER BY id", req["id"]),
                decide=leave.can_decide(c, u, req), cancel=not token and leave.can_cancel(u, req))


@r.get("/r/{rid}")
def show(rid: int, request: Request, u=Depends(user), c=Depends(conn)):
    req = leave.load(c, rid)
    if not req or not leave.can_see_type(u, req):
        raise Problem("That request doesn't exist, or you can't see it.")
    return detail(request, c, u, req)


@r.post("/r/{rid}/decide")
def decide(rid: int, request: Request, choice: str = Form(""), note: str = Form(""), step: int = Form(0), u=Depends(user), c=Depends(conn)):
    st = leave.decide(c, u, rid, choice == "approve", note, step)
    notify.decided(c, rid, u["name"], note)
    return go(request, "/approvals", {"approved": "Approved", "declined": "Declined", "pending": "Approved. It now goes to the second approver"}[st])


@r.post("/r/{rid}/cancel")
def cancel(rid: int, request: Request, u=Depends(user), c=Depends(conn)):
    was = (leave.load(c, rid) or {"status": ""})["status"]
    leave.cancel(c, u, rid)
    notify.cancelled(c, rid, u, was)
    return go(request, "/", "Time off cancelled")


def from_link(c, token):
    d = auth.unsign("decide", token, 14)
    u = d and db.one(c, "SELECT * FROM users WHERE id=? AND active=1", d["u"])
    req = u and leave.load(c, d["r"])
    if not req:
        raise Problem("This link has expired. Sign in to see requests waiting for you.")
    return d, u, req


@r.get("/decide/{token}")
def link_page(token: str, request: Request, c=Depends(conn)):
    d, u, req = from_link(c, token)
    if d["s"] != req["step"] or not leave.can_decide(c, u, req):
        return page(request, "message", title="Nothing left to decide", text=f"This request is already {leave_word(req)}.")
    return detail(request, c, u, req, token)


def leave_word(req):
    return "with the second approver" if req["status"] == "pending" else req["status"]


@r.post("/decide/{token}")
def link_decide(token: str, request: Request, choice: str = Form(""), note: str = Form(""), c=Depends(conn)):
    d, u, req = from_link(c, token)
    st = leave.decide(c, u, req["id"], choice == "approve", note, d["s"])
    notify.decided(c, req["id"], u["name"], note)
    return go(request, f"/decided/{'declined' if st == 'declined' else 'approved'}")


@r.get("/decided/{what}")
def decided(what: str, request: Request):
    what = "Declined" if what == "declined" else "Approved"
    return page(request, "message", title=what, text="They'll be told by email. You can close this page.")


@r.get("/approvals")
def approvals(request: Request, u=Depends(user), c=Depends(conn)):
    recent = [leave.load(c, x["request_id"]) for x in db.rows(c, """SELECT request_id, MAX(l.id) m FROM request_log l JOIN requests q ON q.id=l.request_id
        JOIN users p ON p.id=q.user_id WHERE q.status IN ('approved','declined') AND q.user_id<>? AND (?='admin' OR p.approver_id=? OR p.approver2_id=?)
        GROUP BY request_id ORDER BY m DESC LIMIT 15""", u["id"], u["role"], u["id"], u["id"])]
    q = queue(c, u)
    elsewhere = [leave.load(c, x["id"]) for x in db.rows(c, "SELECT id FROM requests WHERE status='pending' AND user_id<>? ORDER BY start", u["id"])
                 ] if u["role"] == "admin" else []
    ids = {x["id"] for x in q}
    return page(request, "approvals", queue=q, recent=recent, elsewhere=[x for x in elsewhere if x["id"] not in ids])


@r.get("/calendar")
def calendar_page(request: Request, m: str = "", team: str = "", u=Depends(user), c=Depends(conn)):
    t = db.today()
    try:
        first = date.fromisoformat(m + "-01")
    except ValueError:
        first = t.replace(day=1)
    last = first.replace(day=cal.monthrange(first.year, first.month)[1])
    tid = int(team) if team.isdigit() else None
    days = [first + timedelta(days=i) for i in range(last.day)]
    hol = {x["day"]: x["name"] for x in db.rows(c, "SELECT * FROM holidays WHERE day BETWEEN ? AND ?", str(first), str(last))}
    entries = away(c, u, first, last, tid)
    marks = {}
    for e in entries:
        for d in db.rows(c, "SELECT day FROM request_days WHERE request_id=? AND day BETWEEN ? AND ?", e["id"], str(first), str(last)):
            marks.setdefault((e["user_id"], d["day"]), e)
    people = db.rows(c, "SELECT id, name, workdays FROM users WHERE active=1 AND (? IS NULL OR team_id=?) ORDER BY id<>?, name", tid, tid, u["id"])
    return page(request, "calendar", first=first, days=days, hol=hol, marks=marks, people=people, entries=entries, t=t, team=tid,
                teams=db.rows(c, "SELECT * FROM teams ORDER BY name"), prev=f"{first - timedelta(days=1):%Y-%m}", next=f"{last + timedelta(days=1):%Y-%m}")


@r.get("/feed/{token}.ics")
def feed(token: str, c=Depends(conn)):
    company = db.get(c, "company_feed")
    u = db.one(c, "SELECT * FROM users WHERE feed_token=? AND active=1", token)
    if not u and not (company and secrets.compare_digest(company.encode(), token.encode())):
        return Response(status_code=404)
    return Response(ics.feed(c, u), media_type="text/calendar; charset=utf-8", headers={"Cache-Control": "private, max-age=900"})


@r.get("/account")
def account(request: Request, u=Depends(user), c=Depends(conn)):
    qr = None
    if u["totp"] and not u["totp_on"]:
        qr = segno.make(pyotp.TOTP(u["totp"]).provisioning_uri(u["email"], issuer_name="Time Off")).svg_inline(scale=5, light="#fff")
    ap = [x["name"] for x in db.rows(c, "SELECT name, id FROM users WHERE id IN (?,?)", u["approver_id"], u["approver2_id"])]
    agents = db.rows(c, "SELECT * FROM agent_tokens WHERE user_id=? AND COALESCE(refresh_expires,access_expires)>? ORDER BY id DESC", u["id"], time.time())
    return page(request, "account", agents=agents, mcp=site(request) + "/mcp", public=notify.base().startswith("https"), feed=f"{site(request)}/feed/{u['feed_token']}.ics", qr=qr, approvers=ap)


@r.post("/account/password")
def password(request: Request, old: str = Form(""), new: str = Form(""), u=Depends(user), c=Depends(conn)):
    auth.throttle(f"pw{u['id']}")
    if u["pw"] and not auth.check_pw(u, old):
        auth.failed(f"pw{u['id']}")
        raise Problem("The current password isn't right.")
    c.execute("UPDATE users SET pw=?, session_ver=session_ver+1 WHERE id=?", (auth.hash_pw(new), u["id"]))
    res = go(request, "/account", "Password changed. Other devices were signed out")
    set_session(res, db.one(c, "SELECT * FROM users WHERE id=?", u["id"]))
    return res


def set_session(res, u):
    res.set_cookie(auth.COOKIE, auth.session_token(u), max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                   secure=notify.base().startswith("https"))


@r.post("/account/2fa")
def twofa(request: Request, action: str = Form(""), code: str = Form(""), pw: str = Form(""), u=Depends(user), c=Depends(conn)):
    if action == "start" and not u["totp_on"]:
        c.execute("UPDATE users SET totp=? WHERE id=?", (pyotp.random_base32(), u["id"]))
        return go(request, "/account#two-step")
    key = f"code{u['id']}"
    auth.throttle(key)
    if not auth.check_code(u, code):
        auth.failed(key)
        raise Problem("That code didn't match. Use the newest one in your authenticator app.")
    on = action != "off"
    c.execute("UPDATE users SET totp_on=?, totp=CASE WHEN ? THEN totp END WHERE id=?", (on, on, u["id"]))
    return go(request, "/account", "Two-step sign-in is on" if on else "Two-step sign-in is off")


@r.post("/account/feed")
def new_feed(request: Request, u=Depends(user), c=Depends(conn)):
    c.execute("UPDATE users SET feed_token=? WHERE id=?", (secrets.token_urlsafe(24), u["id"]))
    return go(request, "/account", "New calendar link made. The old one no longer works")
