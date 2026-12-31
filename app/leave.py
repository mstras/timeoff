"""Balances and request rules. Everything here is minutes; screens turn minutes into days or hours."""
import calendar
from datetime import date, timedelta

from . import db
from .db import one, rows

ACTIVE = "('pending','approved')"
BACKDATE_DAYS = 30
D = date.fromisoformat
ONE = timedelta(days=1)


class Problem(Exception):
    """A reason a request can't go ahead, worded for the person making it."""


def add_months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def leave_year(basis, hired, d):
    """First and last day of the leave year containing d."""
    if basis == "calendar":
        return date(d.year, 1, 1), date(d.year, 12, 31)
    k = max(0, d.year - hired.year)
    if k and add_months(hired, 12 * k) > d:
        k -= 1
    return add_months(hired, 12 * k), add_months(hired, 12 * (k + 1)) - ONE


def earned(rule, user, ystart, asof):
    """Minutes earned from ystart through asof under this rule."""
    hired = D(user["start_date"])
    total = rule["days"] * user["day_minutes"]
    months = [add_months(ystart, i) for i in range(13)]
    counted = [months[i] for i in range(12) if months[i + 1] > hired]
    if asof < max(ystart, hired) or not counted:
        return 0
    if rule["accrual"] == "yearly":
        return round(total * len(counted) / 12) if rule["prorate"] else round(total)
    return round(total * sum(1 for m in counted if max(m, hired) <= asof) / 12)


def usage(c, uid, tid, statuses=ACTIVE):
    return [(D(r["day"]), r["m"]) for r in rows(c, f"""SELECT day, SUM(minutes) m FROM request_days
        JOIN requests r ON r.id=request_id WHERE user_id=? AND type_id=? AND status IN {statuses}
        GROUP BY day ORDER BY day""", uid, tid)]


def rules_for(c, user):
    return rows(c, """SELECT rules.*, t.name, t.tracked, t.remote, t.unit, t.paid FROM rules
        JOIN leave_types t ON t.id=type_id WHERE policy_id=? AND t.archived=0 ORDER BY rules.id""", user["policy_id"])


def sync(c, user, today=None):
    """Post whatever accrual and carryover is due. Safe to run any number of times."""
    today = today or db.today()
    if not user["active"]:
        return
    with db.tx(c):
        for rule in rules_for(c, user):
            if rule["tracked"]:
                _sync_rule(c, user, rule, today)


def _post(c, uid, tid, day, kind, year, minutes, note):
    if minutes:
        c.execute("INSERT INTO ledger(user_id,type_id,day,kind,year,minutes,note,created) VALUES(?,?,?,?,?,?,?,?)",
                  (uid, tid, str(day), kind, str(year), minutes, note, db.now()))


def _sync_rule(c, user, rule, today):
    uid, tid, hired = user["id"], rule["type_id"], D(user["start_date"])
    posted = {(r["year"], r["kind"]): r["m"] for r in rows(c, """SELECT year, kind, SUM(minutes) m FROM ledger
        WHERE user_id=? AND type_id=? AND year IS NOT NULL GROUP BY year, kind""", uid, tid)}
    ystart, _ = leave_year(rule["basis"], hired, today)
    state = one(c, "SELECT year FROM synced WHERE user_id=? AND type_id=?", uid, tid)
    cur = ystart
    if state:
        last = D(state["year"])
        if leave_year(rule["basis"], hired, last)[0] == last:
            cur = min(last, ystart)
        else:
            # The hire date or leave year basis changed: undo the open year, then post it again on the new dates.
            _post(c, uid, tid, today, "accrual", last, -posted.pop((str(last), "accrual"), 0), "Leave year dates changed")
    while cur <= ystart:
        yend = leave_year(rule["basis"], hired, cur)[1]
        asof = min(today, yend)
        prior = one(c, "SELECT COALESCE(SUM(minutes),0) FROM ledger WHERE user_id=? AND type_id=? AND day<?", uid, tid, str(cur))[0]
        prior -= sum(m for d, m in usage(c, uid, tid, "('approved')") if d < cur)
        lost = 0 if rule["carry_cap"] is None else max(0, prior - round(rule["carry_cap"] * user["day_minutes"]))
        _post(c, uid, tid, cur, "carry", cur, -lost - posted.get((str(cur), "carry"), 0), "Over the carryover limit")
        due = earned(rule, user, cur, asof) - posted.get((str(cur), "accrual"), 0)
        _post(c, uid, tid, asof, "accrual", cur, due, "Earned" if due > 0 else "Allowance changed")
        cur = yend + ONE
    if not state or state["year"] != str(ystart):
        c.execute("INSERT OR REPLACE INTO synced VALUES(?,?,?)", (uid, tid, str(ystart)))


def _future(rule, user, today, through):
    """Accruals and year ends after today, in date order."""
    hired, out = D(user["start_date"]), []
    ystart, yend = leave_year(rule["basis"], hired, today)
    got = earned(rule, user, ystart, today)
    while True:
        for d in sorted({max(add_months(ystart, i), hired) for i in range(12)}):
            if today < d <= min(yend, through):
                e = earned(rule, user, ystart, d)
                if e != got:
                    out.append((d, 1, e - got))
                    got = e
        if yend >= through:
            return out
        ystart = yend + ONE
        yend = leave_year(rule["basis"], hired, ystart)[1]
        got = 0
        if rule["carry_cap"] is not None:
            out.append((ystart, 0, round(rule["carry_cap"] * user["day_minutes"])))


def project(c, user, rule, today, extra=(), through=None):
    """Play every booking and accrual forward. Returns (lowest balance on or after the first extra day, final balance)."""
    uid, tid = user["id"], rule["type_id"]
    used = usage(c, uid, tid) + list(extra)
    through = max([through or today, today] + [d for d, _ in used])
    bal = one(c, "SELECT COALESCE(SUM(minutes),0) FROM ledger WHERE user_id=? AND type_id=?", uid, tid)[0]
    bal -= sum(m for d, m in used if d <= today)
    since = min((d for d, _ in extra), default=today)
    low = bal if since <= today else None
    for d, kind, v in sorted(_future(rule, user, today, through) + [(d, 2, m) for d, m in used if d > today]):
        if kind == 0:
            bal = min(bal, v)
        elif kind == 1:
            bal += v
        else:
            bal -= v
            if d >= since:
                low = bal if low is None else min(low, bal)
    return (bal if low is None else low), bal


def balances(c, user, today=None):
    today = today or db.today()
    sync(c, user, today)
    out = []
    for rule in rules_for(c, user):
        ystart, yend = leave_year(rule["basis"], D(user["start_date"]), today)
        used = usage(c, user["id"], rule["type_id"])
        in_year = [(d, m) for d, m in used if ystart <= d <= yend]
        b = dict(rule=rule, name=rule["name"], unit=rule["unit"], tracked=rule["tracked"], ystart=ystart, yend=yend,
                 taken=sum(m for d, m in in_year if d <= today), booked=sum(m for d, m in in_year if d > today),
                 ahead=sum(m for d, m in used if d > yend))
        if rule["tracked"]:
            total = one(c, "SELECT COALESCE(SUM(minutes),0) FROM ledger WHERE user_id=? AND type_id=?", user["id"], rule["type_id"])[0]
            total -= sum(m for d, m in used if d < ystart)
            b["total"] = total
            b["left"] = total - b["taken"] - b["booked"]
            b["to_come"] = sum(v for d, k, v in _future(rule, user, today, yend) if k == 1)
        out.append(b)
    return out


def set_balance(c, user, tid, target, note, actor):
    """Adjust so the amount left to book equals target (minutes)."""
    b = next((x for x in balances(c, user) if x["rule"]["type_id"] == tid and x["tracked"]), None)
    if not b:
        raise Problem("That leave type has no balance under this person's policy.")
    if not note.strip():
        raise Problem("Add a note saying why the balance is changing.")
    diff = target - b["left"]
    if diff:
        c.execute("INSERT INTO ledger(user_id,type_id,day,kind,minutes,note,actor,created) VALUES(?,?,?,'adjust',?,?,?,?)",
                  (user["id"], tid, str(db.today()), diff, note.strip(), actor, db.now()))
    return diff


def split_days(c, user, start, end, part="full", hours_minutes=None):
    """Working days in the range with the minutes charged for each."""
    if end < start:
        raise Problem("The last day is before the first day.")
    if (end - start).days > 366:
        raise Problem("A request can cover at most a year.")
    if part != "full" and start != end:
        raise Problem("Half days and hours only work on a single day.")
    full = user["day_minutes"]
    if part == "hours":
        if not hours_minutes or hours_minutes <= 0 or hours_minutes > full:
            raise Problem(f"Enter between 0.25 and {full / 60:g} hours.")
        per = hours_minutes
    else:
        per = full if part == "full" else full // 2
    closed = {r[0] for r in rows(c, "SELECT day FROM holidays WHERE day BETWEEN ? AND ?", str(start), str(end))}
    out, d = [], start
    while d <= end:
        if str(d.weekday()) in user["workdays"] and str(d) not in closed:
            out.append((d, per))
        d += ONE
    return out


def nice(d):
    return f"{d:%b} {d.day}, {d.year}"


def fmt(minutes, unit, day_minutes=480):
    n = minutes / (day_minutes if unit == "day" else 60)
    s = f"{round(n, 2):g}"
    return f"{s} {unit}{'' if s in ('1', '-1') else 's'}"


def check(c, user, type_id, start, end, part="full", hours_minutes=None, override=False, today=None):
    """Validate a request. Returns (rule, days, balance after) or raises Problem."""
    today = today or db.today()
    rule = next((r for r in rules_for(c, user) if r["type_id"] == type_id), None)
    if not rule:
        raise Problem("Choose a leave type.")
    days = split_days(c, user, start, end, part, hours_minutes)
    if not days:
        raise Problem("Those dates are already days off: weekends or company holidays.")
    hired = D(user["start_date"])
    if start < hired:
        raise Problem("Those dates are before the start date.")
    if start > add_months(today, 24):
        raise Problem("Requests can be made up to two years ahead.")
    if not override:
        if start < today - timedelta(days=BACKDATE_DAYS):
            raise Problem(f"Ask an admin to record leave from more than {BACKDATE_DAYS} days ago.")
        if rule["waiting_days"] and start < hired + timedelta(days=rule["waiting_days"]):
            raise Problem(f"{rule['name']} can be used from {nice(hired + timedelta(days=rule['waiting_days']))}.")
        for b in rows(c, "SELECT * FROM blackouts WHERE start<=? AND end>=? AND (team_id IS NULL OR team_id=?)",
                      str(end), str(start), user["team_id"]):
            if any(b["start"] <= str(d) <= b["end"] for d, _ in days):
                raise Problem(f"No leave can be booked during {b['name']} ({nice(D(b['start']))} to {nice(D(b['end']))}).")
    taken = {}
    for r in rows(c, f"""SELECT day, minutes, part FROM request_days JOIN requests r ON r.id=request_id
            WHERE user_id=? AND status IN {ACTIVE} AND day BETWEEN ? AND ?""", user["id"], str(start), str(end)):
        taken.setdefault(r["day"], []).append((r["minutes"], r["part"]))
    for d, m in days:
        other = taken.get(str(d), [])
        if sum(x for x, _ in other) + m > user["day_minutes"] or (part in ("am", "pm") and any(p == part for _, p in other)):
            raise Problem(f"There is already leave booked on {nice(d)}.")
    after = None
    if rule["tracked"]:
        sync(c, user, today)
        low, after = project(c, user, rule, today, days)
        if low < -round(rule["overdraft"] * user["day_minutes"]) and not override:
            short = -low - round(rule["overdraft"] * user["day_minutes"])
            raise Problem(f"That is {fmt(short, rule['unit'], user['day_minutes'])} more {rule['name'].lower()} than will be available.")
        after = low
    return rule, days, after


def log(c, rid, actor, action, note=""):
    c.execute("INSERT INTO request_log(request_id,at,actor,action,note) VALUES(?,?,?,?,?)", (rid, db.now(), actor, action, note))


def submit(c, user, type_id, start, end, part="full", hours_minutes=None, note="", by=None, override=False, today=None):
    """Create a request. `by` is the admin recording it for someone else, which approves it on the spot."""
    with db.tx(c):
        _, days, _ = check(c, user, type_id, start, end, part, hours_minutes, override, today)
        auto = by is not None or (user["role"] == "admin" and not user["approver_id"])
        rid = c.execute("""INSERT INTO requests(user_id,type_id,start,end,part,hours_minutes,note,status,created)
            VALUES(?,?,?,?,?,?,?,?,?)""", (user["id"], type_id, str(start), str(end), part, hours_minutes, note.strip()[:1000],
            "approved" if auto else "pending", db.now())).lastrowid
        c.executemany("INSERT INTO request_days VALUES(?,?,?)", [(rid, str(d), m) for d, m in days])
        if by:
            log(c, rid, by["name"], "Recorded")
        else:
            log(c, rid, user["name"], "Requested")
            if auto:
                log(c, rid, "Time Off", "Approved", "No approver is set for this admin")
    return rid


def load(c, rid):
    return one(c, """SELECT r.*, u.name, u.email, u.role, u.team_id, u.approver_id, u.approver2_id, u.day_minutes, t.name type, t.unit, t.remote,
        (SELECT COALESCE(SUM(minutes),0) FROM request_days WHERE request_id=r.id) minutes
        FROM requests r JOIN users u ON u.id=r.user_id JOIN leave_types t ON t.id=r.type_id WHERE r.id=?""", rid)


def waiting_on(c, req):
    """Ids of the people who should decide this step. Falls back to admins when the approver is missing or inactive."""
    aid = req["approver_id"] if req["step"] == 1 else req["approver2_id"]
    a = one(c, "SELECT id FROM users WHERE id=? AND active=1", aid) if aid else None
    if a:
        return [a["id"]]
    return [r["id"] for r in rows(c, "SELECT id FROM users WHERE role='admin' AND active=1 AND id<>?", req["user_id"])]


def can_decide(c, user, req):
    return (req["status"] == "pending" and user["id"] != req["user_id"] and user["active"]
            and (user["role"] == "admin" or user["id"] in waiting_on(c, req)))


def can_see_type(viewer, person):
    return viewer["role"] == "admin" or viewer["id"] in (person["user_id"], person["approver_id"], person["approver2_id"])


def decide(c, actor, rid, approve, note="", step=None, via=""):
    """Returns the new status. `via` names the agent the actor used, for the history. `step` guards against a stale page or link deciding the wrong step."""
    name = actor["name"] + (f" using {via}" if via else "")
    with db.tx(c):
        req = load(c, rid)
        if not req or not can_decide(c, actor, req) or (step and step != req["step"]):
            raise Problem("This request has already been decided, or it isn't yours to decide.")
        if not approve and not note.strip():
            raise Problem("Add a short note so they know why.")
        second = req["approver2_id"] and req["approver2_id"] != req["user_id"]
        if approve and req["step"] == 1 and second and actor["id"] != req["approver2_id"]:
            c.execute("UPDATE requests SET step=2 WHERE id=?", (rid,))
            log(c, rid, name, "Approved, first step", note)
            return "pending"
        status = "approved" if approve else "declined"
        c.execute("UPDATE requests SET status=? WHERE id=?", (status, rid))
        log(c, rid, name, status.capitalize(), note)
        return status


def can_cancel(user, req, today=None):
    if req["status"] not in ("pending", "approved"):
        return False
    if user["role"] == "admin":
        return True
    return user["id"] == req["user_id"] and (req["status"] == "pending" or D(req["start"]) > (today or db.today()))


def cancel(c, actor, rid, note=""):
    with db.tx(c):
        req = load(c, rid)
        if not req or not can_cancel(actor, req):
            raise Problem("Leave that has started can only be cancelled by an admin.")
        c.execute("UPDATE requests SET status='cancelled' WHERE id=?", (rid,))
        log(c, rid, actor["name"], "Cancelled", note)


def recount(c, day=None, user_id=None):
    """Work out charged days again for upcoming leave after a holiday or a person's schedule changes."""
    q, a = f"SELECT * FROM requests WHERE status IN {ACTIVE}", []
    if day:
        q += " AND start<=? AND end>=?"
        a += [day, day]
    if user_id:
        q += " AND user_id=? AND start>?"
        a += [user_id, str(db.today())]
    for r in rows(c, q, *a):
        u = one(c, "SELECT * FROM users WHERE id=?", r["user_id"])
        hm = min(r["hours_minutes"], u["day_minutes"]) if r["hours_minutes"] else None
        days = split_days(c, u, D(r["start"]), D(r["end"]), r["part"], hm)
        c.execute("DELETE FROM request_days WHERE request_id=?", (r["id"],))
        c.executemany("INSERT INTO request_days VALUES(?,?,?)", [(r["id"], str(d), m) for d, m in days])


def us_holidays(y):
    def nth(m, wd, n):
        first = date(y, m, 1)
        return first + timedelta(days=(wd - first.weekday()) % 7 + 7 * (n - 1))

    def last_mon(m):
        d = date(y, m, calendar.monthrange(y, m)[1])
        return d - timedelta(days=d.weekday())

    def seen(m, d):
        x = date(y, m, d)
        return x - ONE if x.weekday() == 5 else x + ONE if x.weekday() == 6 else x
    return [(seen(1, 1), "New Year's Day"), (nth(1, 0, 3), "Martin Luther King Jr. Day"), (nth(2, 0, 3), "Presidents' Day"),
            (last_mon(5), "Memorial Day"), (seen(6, 19), "Juneteenth"), (seen(7, 4), "Independence Day"),
            (nth(9, 0, 1), "Labor Day"), (nth(10, 0, 2), "Columbus Day"), (seen(11, 11), "Veterans Day"),
            (nth(11, 3, 4), "Thanksgiving Day"), (seen(12, 25), "Christmas Day")]


def add_us_holidays(c, year):
    n = 0
    for d, name in us_holidays(year):
        if c.execute("INSERT OR IGNORE INTO holidays VALUES(?,?)", (str(d), name)).rowcount:
            n += 1
            recount(c, day=str(d))
    return n
