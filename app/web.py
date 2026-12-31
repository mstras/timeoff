"""Shared plumbing for the pages: database, sign-in checks, templates and form replies."""
from datetime import date
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import VERSION, auth, db, leave, notify
from .leave import Problem

HERE = Path(__file__).parent
tpl = Jinja2Templates(HERE / "templates")


class SignIn(Exception):
    pass


def conn():
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


def user(request: Request, c=Depends(conn)):
    u = auth.current(c, request)
    if not u:
        raise SignIn
    request.state.user = u
    request.state.approver = u["role"] == "admin" or bool(
        db.one(c, "SELECT 1 FROM users WHERE (approver_id=? OR approver2_id=?) AND active=1", u["id"], u["id"]))
    request.state.waiting = len(queue(c, u)) if request.state.approver else 0
    return u


def admin(u=Depends(user)):
    if u["role"] != "admin":
        raise Problem("Only admins can open that page.")
    return u


def queue(c, u):
    reqs = [leave.load(c, r["id"]) for r in db.rows(c, "SELECT id FROM requests WHERE status='pending' ORDER BY start")]
    return [r for r in reqs if u["id"] != r["user_id"] and u["id"] in leave.waiting_on(c, r)]


def day(v, what="date"):
    try:
        return date.fromisoformat(v or "")
    except ValueError:
        raise Problem(f"Choose a {what}.")


def num(v, what, lo=0, hi=366):
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise Problem(f"{what} should be a number.")
    if not lo <= n <= hi:
        raise Problem(f"{what} should be between {lo:g} and {hi:g}.")
    return n


def page(request, name, status=200, **ctx):
    st = request.state
    flash = auth.unsign("flash", request.cookies.get("flash"), 1)
    ctx |= dict(me=getattr(st, "user", None), approver=getattr(st, "approver", False), waiting=getattr(st, "waiting", 0),
                flash=flash, path=request.url.path)
    r = tpl.TemplateResponse(request, name + ".html", ctx, status_code=status)
    if flash:
        r.delete_cookie("flash")
    return r


def go(request, url, msg=None, bad=False):
    """Finish a form. The page script asks for JSON; without it this is a plain redirect."""
    r = JSONResponse({"go": url}) if request.headers.get("x-form") else RedirectResponse(url, 303)
    if msg:
        r.set_cookie("flash", auth.sign("flash", {"m": msg, "bad": bad}), max_age=60, httponly=True, samesite="lax")
    return r


def site(request):
    return notify.base() or str(request.base_url).rstrip("/")


def tiles(b, day_minutes):
    """One tile per day of the allowance, in the order they get used."""
    if not b["tracked"]:
        return []
    t, k, l, f = (max(0, b[x]) / day_minutes for x in ("taken", "booked", "left", "to_come"))
    n = min(40, -int(-(t + k + l + f) // 1))
    out = []
    for i in range(n):
        x = i + .5
        out.append("taken" if x <= t else "booked" if x <= t + k else "left" if x <= t + k + l else "later")
    return out


STATUS = {"pending": "Waiting", "approved": "Approved", "declined": "Declined", "cancelled": "Cancelled"}
tpl.env.globals.update(fmt=leave.fmt, nice=leave.nice, D=leave.D, when=notify.when, tiles=tiles, version=VERSION, STATUS=STATUS)
tpl.env.filters["dt"] = lambda s: f"{leave.nice(leave.D(s[:10]))}, {s[11:16]}"
