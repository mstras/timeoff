import threading
from datetime import date
import pytest
from app import db, leave
from app.leave import Problem

DAY = 480


def bal(c, u, on):
    leave.sync(c, u, on)
    return db.one(c, "SELECT COALESCE(SUM(minutes),0) FROM ledger WHERE user_id=?", u["id"])[0] / DAY


def book(c, u, a, b=None, today=date(2026, 1, 5), **kw):
    return leave.submit(c, u, 1, date.fromisoformat(a), date.fromisoformat(b or a), today=today, **kw)


def test_yearly_posts_once_however_often_it_runs(c, make):
    make.rule(); u = make()
    for _ in range(5):
        assert bal(c, u, date(2026, 3, 1)) == 12


def test_monthly_adds_up_exactly(c, make):
    make.rule(days=10, accrual="monthly"); u = make()
    assert bal(c, u, date(2026, 1, 1)) == round(4800 / 12) / DAY
    for m in range(2, 13):
        bal(c, u, date(2026, m, 1))
    assert bal(c, u, date(2026, 12, 31)) == 10


def test_midyear_hire_gets_a_share(c, make):
    make.rule(); u = make(start="2026-07-15", created="2026-07-15")
    assert bal(c, u, date(2026, 7, 14)) == 0
    assert bal(c, u, date(2026, 7, 15)) == 6


def test_carryover_cap(c, make):
    make.rule(carry_cap=5); u = make()
    bal(c, u, date(2026, 1, 1))
    assert bal(c, u, date(2027, 1, 1)) == 17
    assert bal(c, u, date(2027, 6, 1)) == 17


def test_no_carryover_and_unlimited(c, make):
    make.rule(carry_cap=0); u = make()
    assert bal(c, u, date(2026, 6, 1)) == 12 and bal(c, u, date(2027, 1, 1)) == 12
    make.rule(carry_cap=None); v = make("Vic")
    bal(c, v, date(2026, 6, 1))
    assert bal(c, v, date(2027, 1, 1)) == 24


def test_server_off_over_new_year_catches_up(c, make):
    make.rule(days=12, accrual="monthly", carry_cap=3); u = make()
    bal(c, u, date(2026, 6, 1))
    assert bal(c, u, date(2027, 2, 1)) == 3 + 2


def test_late_cancel_last_year_corrects_carryover(c, make):
    make.rule(carry_cap=5); u = make(role="admin")
    r = book(c, u, "2026-01-12", "2026-01-23")
    r2 = [r]
    bal(c, u, date(2027, 1, 2))   # 12-10 = 2 carried, nothing lost
    used = db.one(c, "SELECT SUM(minutes) FROM request_days")[0] / DAY
    assert used == 10 and bal(c, u, date(2027, 1, 2)) - used == 14
    c.execute("UPDATE requests SET status='cancelled' WHERE id=?", (r2[0],))
    assert bal(c, u, date(2027, 1, 3)) == 17


def test_allowance_change_applies_to_open_year_only(c, make):
    make.rule(); u = make(); bal(c, u, date(2026, 5, 1))
    c.execute("UPDATE rules SET days=15")
    assert bal(c, u, date(2026, 5, 2)) == 15


def test_hire_date_leave_year(c, make):
    make.rule(basis="hire", carry_cap=0); u = make(start="2024-02-29")
    assert leave.leave_year("hire", date(2024, 2, 29), date(2026, 2, 27))[0] == date(2025, 2, 28)
    assert bal(c, u, date(2026, 2, 27)) == 12
    assert bal(c, u, date(2026, 3, 1)) == 12
    c.execute("UPDATE rules SET basis='calendar'")
    assert bal(c, u, date(2026, 3, 2)) == 12


def test_weekends_and_holidays_are_free(c, make):
    make.rule(); u = make()
    c.execute("INSERT INTO holidays VALUES('2026-05-25','Memorial Day')")
    d = leave.split_days(c, u, date(2026, 5, 22), date(2026, 5, 26))
    assert [str(x) for x, _ in d] == ["2026-05-22", "2026-05-26"]
    with pytest.raises(Problem, match="already days off"):
        book(c, u, "2026-05-23", "2026-05-25")


def test_holiday_added_later_gives_the_day_back(c, make):
    make.rule(); u = make(); r = book(c, u, "2026-12-24", "2026-12-28")
    assert leave.load(c, r)["minutes"] == 3 * DAY
    leave.add_us_holidays(c, 2026)
    assert leave.load(c, r)["minutes"] == 2 * DAY


def test_cannot_overspend_including_pending(c, make):
    make.rule(days=5); u = make(); book(c, u, "2026-02-02", "2026-02-05")
    with pytest.raises(Problem, match="1 day more vacation"):
        book(c, u, "2026-03-02", "2026-03-03")
    book(c, u, "2026-03-02")


def test_monthly_checks_the_date_of_the_leave(c, make):
    make.rule(accrual="monthly"); u = make()
    with pytest.raises(Problem):
        book(c, u, "2026-02-02", "2026-02-04")
    book(c, u, "2026-06-01", "2026-06-05")      # 6 earned by June
    with pytest.raises(Problem):
        book(c, u, "2026-03-02", "2026-03-03")  # would starve the June booking
    book(c, u, "2026-03-02")


def test_leave_across_new_year_uses_both_years(c, make):
    make.rule(days=3, carry_cap=0); u = make()
    r = book(c, u, "2026-12-29", "2027-01-05", today=date(2026, 6, 1))
    assert leave.load(c, r)["minutes"] == 6 * DAY
    with pytest.raises(Problem):
        book(c, u, "2027-02-01", today=date(2026, 6, 1))


def test_halves_hours_and_overlap(c, make):
    make.rule(); u = make(); book(c, u, "2026-02-02", part="am")
    with pytest.raises(Problem, match="already leave"):
        book(c, u, "2026-02-02", part="am")
    book(c, u, "2026-02-02", part="pm")
    book(c, u, "2026-02-03", part="hours", hours_minutes=90)
    with pytest.raises(Problem):
        book(c, u, "2026-02-03")
    with pytest.raises(Problem):
        book(c, u, "2026-02-04", part="hours", hours_minutes=600)


def test_waiting_blackout_overdraft(c, make):
    make.rule(waiting_days=90, overdraft=2, days=1); u = make(start="2026-01-01")
    with pytest.raises(Problem, match="Apr 1, 2026"):
        book(c, u, "2026-02-02")
    c.execute("INSERT INTO blackouts(name,start,end) VALUES('Year end close','2026-12-14','2026-12-18')")
    with pytest.raises(Problem, match="Year end close"):
        book(c, u, "2026-12-15")
    book(c, u, "2026-05-04", "2026-05-06")
    with pytest.raises(Problem):
        book(c, u, "2026-06-01")


def test_two_step_approval_and_no_self_approval(c, make):
    make.rule(); a = make("Ann"); b = make("Bob"); u = make(approver_id=a["id"], approver2_id=b["id"])
    r = book(c, u, "2026-02-02")
    for who in (u, b):
        with pytest.raises(Problem):
            leave.decide(c, who, r, True)
    assert leave.decide(c, a, r, True, step=1) == "pending"
    with pytest.raises(Problem):
        leave.decide(c, a, r, True)
    assert leave.decide(c, b, r, True, step=2) == "approved"
    with pytest.raises(Problem):
        leave.decide(c, b, r, False, "no")


def test_decline_frees_the_days(c, make):
    make.rule(days=1); a = make("Ann", role="admin"); u = make()
    r = book(c, u, "2026-02-02")
    with pytest.raises(Problem, match="note"):
        leave.decide(c, a, r, False)
    leave.decide(c, a, r, False, "Closing that day")
    book(c, u, "2026-02-03")


def test_inactive_approver_falls_back_to_admin(c, make):
    make.rule(); a = make("Ann", active=0); ad = make("Ada", role="admin"); u = make(approver_id=a["id"])
    assert leave.waiting_on(c, leave.load(c, book(c, u, "2026-02-02"))) == [ad["id"]]


def test_race_for_last_day(c, make):
    make.rule(days=1); u = make(); res = []

    def go(d):
        k = db.connect()
        try:
            book(k, u, d); res.append("ok")
        except Problem:
            res.append("no")
        finally:
            k.close()
    ts = [threading.Thread(target=go, args=(f"2026-02-0{i}",)) for i in range(2, 7)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert res.count("ok") == 1


def test_set_balance(c, make):
    make.rule(); u = make(created=str(date.today()))
    leave.set_balance(c, u, 1, 7 * DAY, "Opening balance", "Ann")
    assert leave.balances(c, u)[0]["left"] == 7 * DAY
    with pytest.raises(Problem):
        leave.set_balance(c, u, 1, 0, " ", "Ann")


def test_us_holidays():
    h = {n: str(d) for d, n in leave.us_holidays(2027)}
    assert h["Thanksgiving Day"] == "2027-11-25" and h["Memorial Day"] == "2027-05-31"
    assert h["Independence Day"] == "2027-07-05" and h["Juneteenth"] == "2027-06-18"


def test_new_or_zeroed_allowance_leaves_past_years_alone(c, make):
    make.rule(); u = make(); bal(c, u, date(2026, 5, 1)); bal(c, u, date(2027, 1, 1))
    c.execute("UPDATE rules SET days=0")
    assert bal(c, u, date(2027, 1, 2)) == 12
    assert bal(c, u, date(2027, 1, 3)) == 12
    c.execute("INSERT INTO leave_types(id,name) VALUES(2,'Sick')")
    make.rule(type_id=2, days=5)
    assert bal(c, u, date(2028, 1, 3)) == 12 + 5
