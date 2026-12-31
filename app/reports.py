import csv, io
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font

from . import db, leave
from .leave import D, Problem


def _sheet(wb, title, head, data, widths):
    ws = wb.create_sheet(title)
    for n, row in enumerate([head] + data, 1):
        for i, v in enumerate(row, 1):
            cell = ws.cell(n, i, v)
            if isinstance(v, str):
                cell.data_type = "s"  # never a formula, whatever someone typed in a note
            elif isinstance(v, date):
                cell.number_format = "yyyy-mm-dd"
    for i, w in enumerate(widths):
        ws.column_dimensions["ABCDEFGHIJKLMN"[i]].width = w
        ws.cell(1, i + 1).font = Font(bold=True)
    ws.freeze_panes = "A2"


def taken(c, start, end):
    """Approved leave with only the days that fall inside the range."""
    return db.rows(c, """SELECT u.name, u.email, COALESCE(m.name,'') team, t.name type, t.paid, r.start, r.end, r.note,
        MIN(d.day) first, MAX(d.day) last, SUM(d.minutes) minutes, u.day_minutes
        FROM request_days d JOIN requests r ON r.id=d.request_id JOIN users u ON u.id=r.user_id
        JOIN leave_types t ON t.id=r.type_id LEFT JOIN teams m ON m.id=u.team_id
        WHERE r.status='approved' AND d.day BETWEEN ? AND ? GROUP BY r.id ORDER BY u.name, first""", str(start), str(end))


def workbook(c, start, end):
    wb = Workbook()
    wb.remove(wb.active)
    t = taken(c, start, end)
    totals = {}
    for r in t:
        k = (r["name"], r["email"], r["team"], r["type"], r["paid"])
        totals[k] = totals.get(k, 0) + r["minutes"]
    _sheet(wb, "Payroll totals", ["Name", "Email", "Team", "Leave type", "Paid", "Hours"],
           [[*k[:4], "Yes" if k[4] else "No", v / 60] for k, v in totals.items()], [24, 30, 18, 18, 8, 10])
    _sheet(wb, "Leave taken", ["Name", "Email", "Team", "Leave type", "Paid", "First day in range", "Last day in range", "Days", "Hours", "Note"],
           [[r["name"], r["email"], r["team"], r["type"], "Yes" if r["paid"] else "No", D(r["first"]), D(r["last"]),
             round(r["minutes"] / r["day_minutes"], 2), r["minutes"] / 60, r["note"]] for r in t], [24, 30, 18, 18, 8, 18, 18, 8, 8, 40])
    bal = []
    for u in db.rows(c, "SELECT * FROM users WHERE active=1 ORDER BY name"):
        for b in leave.balances(c, u):
            if b["tracked"]:
                dm = u["day_minutes"]
                bal.append([u["name"], u["email"], b["name"], *(round(b[k] / dm, 2) for k in ("total", "taken", "booked", "left")), round(b["left"] / 60, 2)])
    _sheet(wb, f"Balances {db.today()}", ["Name", "Email", "Leave type", "Earned (days)", "Taken", "Booked", "Left (days)", "Left (hours)"],
           bal, [24, 30, 18, 14, 10, 10, 12, 12])
    f = io.BytesIO()
    wb.save(f)
    return f.getvalue()


COLUMNS = ["name", "email", "start_date", "team", "policy", "approver_email", "second_approver_email", "role", "hours_per_day"]


def parse_people(c, text):
    """Read the staff CSV. All rows are checked before anything is saved."""
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    heads = [h.strip().lower() for h in rd.fieldnames or []]
    missing = [x for x in COLUMNS[:3] if x not in heads]
    if missing:
        raise Problem("The file needs these columns: " + ", ".join(missing) + ".")
    rd.fieldnames = heads
    policies = {r["name"].lower(): r["id"] for r in db.rows(c, "SELECT * FROM policies")}
    default = next(iter(policies.values()), None)
    known = {r["email"].lower() for r in db.rows(c, "SELECT email FROM users")}
    out, errs, seen = [], [], set()
    for n, raw in enumerate(rd, 2):
        r = {k: (v or "").strip() for k, v in raw.items() if isinstance(k, str) and not isinstance(v, list)}
        if not any(r.values()):
            continue
        bad = []
        em = r.get("email", "").lower()
        if not r.get("name"):
            bad.append("name is missing")
        if "@" not in em:
            bad.append("email is missing")
        elif em in known or em in seen:
            bad.append(f"{em} is already used")
        seen.add(em)
        try:
            s = r["start_date"]
            if "/" in s:
                m, d, y = s.split("/")
                s = f"{int(y) + 2000 if len(y) == 2 else int(y):04d}-{int(m):02d}-{int(d):02d}"
            r["start_date"] = str(D(s))
        except ValueError:
            bad.append("start_date should look like 2024-03-15 or 3/15/2024")
        pol = r.get("policy", "").lower()
        if pol and pol not in policies:
            bad.append(f"there is no policy called {r['policy']}")
        try:
            hrs = float(r.get("hours_per_day") or 8)
            if not 1 <= hrs <= 24:
                raise ValueError
        except ValueError:
            hrs = 8
            bad.append("hours_per_day should be a number")
        if r.get("role", "").lower() not in ("", "employee", "admin"):
            bad.append("role should be employee or admin")
        r |= dict(email=em, policy_id=policies.get(pol, default), day_minutes=round(hrs * 60), role=r.get("role", "").lower() or "employee")
        out.append((n, r))
        errs += [f"Row {n}: {b}" for b in bad]
    for n, r in out:
        for k in ("approver_email", "second_approver_email"):
            a = r.get(k, "").lower()
            if a and a not in known | seen:
                errs.append(f"Row {n}: nobody has the approver email {a}")
            if a and a == r["email"]:
                errs.append(f"Row {n}: people can't approve their own leave")
    if errs:
        raise Problem("Nothing was imported. " + "; ".join(errs[:8]) + (f"; and {len(errs) - 8} more" if len(errs) > 8 else "") + ".")
    if not out:
        raise Problem("The file has no people in it.")
    return [r for _, r in out]
