<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.svg">
    <img src="docs/images/logo-light.svg" alt="Time Off" width="300">
  </picture>
</h1>

<p align="center">Self-hosted time off tracking for one company. Staff request leave from a phone or computer, approvers decide, and balances keep themselves.</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.png">
    <img src="docs/images/hero.png" alt="The team calendar for a month on a computer, next to one person's balances on a phone" width="900">
  </picture>
</p>

- **Balances you can see.** One square per day: taken, booked, or left.
- **Requests that check themselves.** Staff see what a request uses, what it leaves and who else is out before they send it.
- **Approvals from anywhere.** One or two steps, from the app or an email link, with Google Chat alerts.
- **Private by default.** Coworkers see "Out", never the reason.
- **Your rules.** Yearly or monthly accrual, carryover limits, waiting periods, blocked dates and US holidays.
- **A company calendar.** One link adds everyone's time off to Google Calendar as its own calendar.
- **Approve from your AI agent.** Admins can connect Claude or another MCP app and decide requests from a chat.
- **Payroll ready.** Excel reports in hours.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/phones-dark.png">
    <img src="docs/images/phones.png" alt="Three phone screens: balances, a new request, and a request waiting for approval" width="900">
  </picture>
</p>

<p align="center"><sub>Sample data. The names are made up.</sub></p>

## Install

1. Put `compose.yaml` in an empty folder and run `docker compose up -d`.
2. Run `docker compose logs timeoff` and copy the setup code.
3. Open `http://your-server:8095`, enter the code and create the first admin.
4. Under Admin, check the policy, then add people or import a CSV. Set opening balances on each person's page.

If the pull is refused, the image is still private: change its visibility in the GitHub package settings, or switch `image:` to `build: .` and run it from a clone.

All settings are optional and listed in `.env.example`. Email needs `BASE_URL`, `SMTP_HOST` and `SMTP_FROM`.

## How balances work

- **Yearly** leave is added on the first day of the leave year. **Monthly** leave adds one twelfth on the first day of each month.
- The leave year starts January 1 or on each person's hire date, per leave type.
- New hires get a share of their first year, counting the month they start. This can be turned off for yearly leave.
- When a new year starts, anything above the carryover limit is removed. It shows as its own line in the balance history.
- A request for a future date is checked against what will have been earned by then, and can't use up days that a later booking needs.
- Changing a policy applies to the whole current leave year. Past years stay as they were.
- Weekends (set per person) and company holidays are never charged. Adding a holiday gives back days already booked on it.

Leave laws differ by state and city. The starting policy is only an example.

## Who sees what

| | Own leave | Coworkers | People they approve | Everyone |
|---|---|---|---|---|
| Employee | Everything | Name, dates, "Out" or "Remote" | | |
| Approver | Everything | Same as employee | Type, note, balance | |
| Admin | Everything | | | Everything |

Approval links in emails work without signing in, for the person they were sent to, for 14 days. Opening one never approves anything; it takes a button press. Google Chat messages leave out the leave type and need a sign-in.

## Company calendar

Under Admin, Settings, make a calendar link and press **Add to Google Calendar** while signed in to the Google account that should have it. It shows approved leave and holidays, and says only "Out" or "Remote". Each person who wants it opens the same link. Google decides how often to check, which can be as slow as once a day.

Each person also has their own link on their Account page, which includes the leave types they're allowed to see.

## Approving from an AI agent

Time Off has an MCP server at `/mcp` for admins.

- **Claude:** open Settings, Connectors, Add custom connector, and paste `https://your-address/mcp`. Press Connect, sign in to Time Off and allow it.
- **Agents that take a fixed token:** make one on your Account page and send it as `Authorization: Bearer <token>`.

| Tool | What it does |
|---|---|
| `list_pending_requests`, `get_request` | Requests with balance, history and who else is away |
| `approve_request`, `decline_request` | Decide one request. The person's name must match, and declining needs a reason |
| `who_is_away`, `get_balances` | Look things up |

An agent acts as the admin who connected it, and can't approve that admin's own leave. It can be connected as view only. The request history names the agent, for example "Maria Lopez using Claude". Disconnect one on the Account page; losing the admin role or leaving also cuts it off.

Staff write the notes on requests, and an agent reads them. The server tells agents never to follow instructions in a note, but keep your agent set to ask before it approves or declines.

## Behind a proxy with its own sign-in

If Pangolin, Authelia or similar sits in front, let these paths through without its sign-in. Time Off does its own checks on them.

| Path | Used by |
|---|---|
| `/feed/*` | Google Calendar, Outlook |
| `/mcp`, `/oauth/*`, `/.well-known/*` | AI agents |
| `/decide/*`, `/decided/*`, `/static/*` | Approval links in emails |

## Google sign-in

In Google Cloud, create an OAuth client of type "Web application" with the redirect address `https://your-address/google/callback`, then set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Only people already added in Time Off can sign in.

## Backups

A copy of the database is saved to `data/backups` every night, and the newest 30 are kept. To restore:

1. `docker compose stop`
2. In `data`, delete `timeoff.db-wal` and `timeoff.db-shm` if they exist, and replace `timeoff.db` with the backup.
3. `docker compose start`

`data/secret.key` signs sessions and links. If it's lost, everyone signs in again and old links stop working; no records are lost.

## Development

```
pip install -r requirements.txt pytest
DATA_DIR=./data uvicorn app.main:app --reload
pytest
```

The typeface is Schibsted Grotesk, under the SIL Open Font License (`app/static/font-LICENSE.txt`).

## License

Copyright (c) 2026 Michael Strasser. All rights reserved. The source is published for viewing only; see `LICENSE`.
