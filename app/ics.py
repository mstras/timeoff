from datetime import datetime, timedelta, timezone

from . import db
from .leave import D, can_see_type


def esc(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def fold(line):
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > 74:
            out.append(cur)
            cur = b" "
        cur += b
    return b"\r\n".join(out + [cur])


def feed(c, viewer=None):
    """A person's own feed, or with no viewer the company calendar, which never shows a leave type."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    since = str(db.today() - timedelta(days=90))
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Time Off//EN", "X-WR-CALNAME:Time off", "REFRESH-INTERVAL;VALUE=DURATION:PT4H"]

    def event(uid, a, b, title):
        L.extend(["BEGIN:VEVENT", f"UID:{uid}@timeoff", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{a:%Y%m%d}",
                  f"DTEND;VALUE=DATE:{b + timedelta(days=1):%Y%m%d}", f"SUMMARY:{esc(title)}", "TRANSP:TRANSPARENT", "END:VEVENT"])
    for r in db.rows(c, """SELECT r.*, u.name, u.approver_id, u.approver2_id, t.name type, t.remote FROM requests r
            JOIN users u ON u.id=r.user_id JOIN leave_types t ON t.id=r.type_id
            WHERE r.status='approved' AND u.active=1 AND r.end>=? ORDER BY r.start""", since):
        what = r["type"] if viewer and can_see_type(viewer, r) else ("Remote" if r["remote"] else "Out")
        part = {"am": ", morning", "pm": ", afternoon", "hours": f", {(r['hours_minutes'] or 0) / 60:g} hours"}.get(r["part"], "")
        event(f"r{r['id']}", D(r["start"]), D(r["end"]), f"{r['name']}: {what}{part}")
    for h in db.rows(c, "SELECT * FROM holidays WHERE day>=?", since):
        event(f"h{h['day']}", D(h["day"]), D(h["day"]), h["name"])
    L.append("END:VCALENDAR")
    return b"\r\n".join(fold(x) for x in L) + b"\r\n"
