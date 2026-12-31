# Time Off: design

Self-hosted time off tracking for one company. Staff request leave, approvers decide, balances keep themselves.

**Goals:** correct balances nobody has to maintain; requests and approvals that take seconds on a phone; staff records stay on the owner's server.
**Not included:** time clock, timesheets, Slack, Teams, native apps, multiple companies.
**Never:** show coworkers why someone is out; let a balance change without a record; put company or server details in the repo.

## Approaches considered
1. **One container, FastAPI + server-rendered pages + SQLite (chosen).** One folder to back up, and the same Python stack as the owner's other apps.
2. Same app with Postgres. Better for heavy concurrent writes, which a single company's leave requests never produce.
3. Separate API and JavaScript front end. More to build and maintain, with no gain for forms and a calendar.

## Rules
- Amounts are stored as whole minutes. A "day" is the person's own day length.
- Every grant, monthly accrual, carryover loss and manual change is a ledger row. Rows are never edited; corrections are new rows.
- Accrual is "post the difference between what should be earned so far this leave year and what has been posted", so it can run any number of times.
- Leave years run January to December or from the hire date, per policy rule. Carryover above the cap is removed when a new year starts.
- Monthly accrual lands on the first day of each month of the leave year. Mid-year hires get a share by month, counting the hire month.
- A future request is checked against what will have been earned by then, including pending and approved bookings on every later date.
- Weekends (per person) and holidays are not charged.
- Approval: first approver, then an optional second. No approver set means any admin. Nobody decides their own request; an admin with no approver is approved automatically and logged.
- Coworkers see "Out" or "Remote". The leave type is visible to the person, their approvers and admins.
- Email links open a page with buttons; opening a link never decides anything. Chat messages carry no sign-in token and no leave type.

## Files
`db.py` schema; `leave.py` balances and request rules; `auth.py` passwords, sessions, tokens; `notify.py` email and Google Chat; `jobs.py` nightly work and backups; `ics.py` calendar feed; `reports.py` Excel and CSV; `agents.py` agent sign-in and MCP tools; `main.py`, `staff.py`, `admin.py` pages.

## Review focus
Double posting after restarts; leave that crosses New Year; two requests racing for the last day; a mail scanner opening an approval link; spreadsheet cells that begin with `=`.
