"""Email and Google Chat. Sending happens off the request thread and never blocks a decision."""
import html, logging, os, smtplib
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage

import httpx

from . import auth, db
from .leave import D, fmt, load, waiting_on

log = logging.getLogger("timeoff")
pool = ThreadPoolExecutor(2)
env = os.environ.get


def base():
    return env("BASE_URL", "").rstrip("/")


def mail_ready():
    return bool(env("SMTP_HOST") and env("SMTP_FROM") and base())


def _note(key, text):
    c = db.connect()
    try:
        db.put(c, key, text)
    finally:
        c.close()


def _send(to, subject, body, link, label):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = env("SMTP_FROM"), to, " ".join(subject.split())
    m.set_content(body + (f"\n\n{label}: {link}\n" if link else "\n"))
    btn = (f'<p style="margin:24px 0"><a href="{html.escape(link)}" style="background:#123047;color:#fff;padding:12px 20px;'
           f'border-radius:6px;text-decoration:none;font-weight:600">{html.escape(label)}</a></p>') if link else ""
    m.add_alternative(f'<div style="font:16px/1.5 sans-serif;color:#123047">{html.escape(body).replace(chr(10), "<br>")}{btn}</div>', subtype="html")
    port = int(env("SMTP_PORT", "587"))
    cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with cls(env("SMTP_HOST"), port, timeout=20) as s:
        if port != 465 and env("SMTP_TLS", "1") != "0":
            s.starttls()
        if env("SMTP_USER"):
            s.login(env("SMTP_USER"), env("SMTP_PASSWORD", ""))
        s.send_message(m)


def _job(key, fn, *a):
    try:
        fn(*a)
        _note(key, "")
    except Exception as e:
        log.warning("%s: %s", key, type(e).__name__)
        _note(key, f"{db.now().replace('T', ' ')}: {type(e).__name__}. {str(e)[:200] if key == 'mail_error' else ''}")


def email(to, subject, body, link="", label="Open Time Off"):
    if mail_ready():
        pool.submit(_job, "mail_error", _send, to, subject, body, link, label)


def _chat(url, text):
    httpx.post(url, json={"text": text}, timeout=15).raise_for_status()


def chat(c, key, text):
    url = db.get(c, key)
    if url:
        pool.submit(_job, "chat_error", _chat, url, text)


def when(r):
    a, b = D(r["start"]), D(r["end"])
    s = f"{a:%a %b} {a.day}"
    if a != b:
        return s + f" to {b:%a %b} {b.day}"
    return s + {"am": ", morning", "pm": ", afternoon", "hours": f", {(r['hours_minutes'] or 0) / 60:g} hours"}.get(r["part"], "")


def requested(c, rid):
    """Ask whoever has the current step."""
    r = load(c, rid)
    if r["status"] != "pending":
        return
    amount = fmt(r["minutes"], r["unit"], r["day_minutes"])
    for uid in waiting_on(c, r):
        u = db.one(c, "SELECT * FROM users WHERE id=?", uid)
        token = auth.sign("decide", {"r": rid, "u": uid, "s": r["step"]})
        body = f"{r['name']} is asking for {r['type'].lower()}: {when(r)} ({amount})."
        if r["note"]:
            body += f"\n\n“{r['note']}”"
        email(u["email"], f"{r['name']} is asking for time off, {when(r)}", body, f"{base()}/decide/{token}", "Review request")
    link = f"\n{base()}/r/{rid}" if base() else ""
    chat(c, "chat_approvals", f"{r['name']} is asking for time off: {when(r)}.{link}")


def decided(c, rid, actor, note=""):
    r = load(c, rid)
    if r["status"] == "pending":
        return requested(c, rid)
    body = f"{actor} {r['status']} your {r['type'].lower()} for {when(r)}." + (f"\n\n“{note}”" if note else "")
    email(r["email"], f"Your time off was {r['status']}: {when(r)}", body, f"{base()}/r/{rid}", "View request")


def cancelled(c, rid, actor, was):
    r = load(c, rid)
    if actor["id"] != r["user_id"]:
        return email(r["email"], f"Your time off was cancelled: {when(r)}", f"{actor['name']} cancelled your {r['type'].lower()} for {when(r)}.",
                     f"{base()}/r/{rid}", "View request")
    ids = {r["approver_id"], r["approver2_id"]} - {None} if was == "approved" else set(waiting_on(c, r))
    for uid in ids:
        u = db.one(c, "SELECT * FROM users WHERE id=? AND active=1", uid)
        if u:
            email(u["email"], f"{r['name']} cancelled time off: {when(r)}", f"{r['name']} cancelled {r['type'].lower()} for {when(r)}. Nothing for you to do.",
                  f"{base()}/r/{rid}", "View request")


def recorded(c, rid, actor):
    r = load(c, rid)
    email(r["email"], f"Time off recorded for you: {when(r)}", f"{actor} recorded {r['type'].lower()} for you: {when(r)}.", f"{base()}/r/{rid}", "View request")


def digest(c, today):
    rs = db.rows(c, """SELECT u.name, r.part, r.hours_minutes, t.remote FROM request_days d JOIN requests r ON r.id=d.request_id
        JOIN users u ON u.id=r.user_id JOIN leave_types t ON t.id=r.type_id
        WHERE d.day=? AND r.status='approved' AND u.active=1 ORDER BY u.name""", str(today))
    part = {"am": " (morning)", "pm": " (afternoon)", "hours": " (part of the day)"}
    lines = [f"{label}: " + ", ".join(r["name"] + part.get(r["part"], "") for r in rs if r["remote"] == k)
             for k, label in ((0, "Out today"), (1, "Remote today")) if any(r["remote"] == k for r in rs)]
    if lines:
        chat(c, "chat_team", "\n".join(lines))
