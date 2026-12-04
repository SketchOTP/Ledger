"""Recurring bill scheduling tests."""

from datetime import date, timedelta

from sqlmodel import select

from app.core.bill_schedule import expand_bill_occurrences, sum_bills_due_in_period
from app.core.cashflow_engine import calculate_cashflow
from app.db.models import Bill, IncomeSource


def test_monthly_bill_repeats_in_pay_period(session):
    today = date.today()
    # Rent due on 1st — next occurrence must fall inside the pay window
    due = today.replace(day=1)
    if due < today:
        month = today.month % 12 + 1
        year = today.year + (1 if today.month == 12 else 0)
        due = date(year, month, 1)
    pay_period_end = today + timedelta(days=14)
    if due > pay_period_end:
        pay_period_end = due
    session.add(
        IncomeSource(
            source_name="Job",
            amount=2000,
            next_pay_date=pay_period_end,
        )
    )
    session.add(
        Bill(
            name="Rent",
            amount=1200,
            due_date=due,
            recurrence="monthly",
            required=True,
        )
    )
    session.commit()
    total = sum_bills_due_in_period(session, today, pay_period_end)
    assert total >= 1200
    cf = calculate_cashflow(session, starting_cash=500)
    assert cf["required_bills"] >= 1200


def test_once_bill_not_repeated(session):
    today = date.today()
    session.add(
        Bill(
            name="One-off",
            amount=100,
            due_date=today + timedelta(days=5),
            recurrence="once",
            required=True,
        )
    )
    session.commit()
    total = sum_bills_due_in_period(session, today, today + timedelta(days=60))
    assert total == 100
    bill = session.exec(select(Bill)).first()
    occ = expand_bill_occurrences(bill, today, today + timedelta(days=60))
    assert len(occ) == 1


def test_monthly_30th_returns_after_february_in_full_and_later_windows():
    anchor = date(2026, 12, 30)
    through = date(2027, 6, 4)
    expected = [date(2026, 12, 30), date(2027, 1, 30), date(2027, 2, 28),
                date(2027, 3, 30), date(2027, 4, 30), date(2027, 5, 30)]
    bill = {"name": "Sample subscription", "amount": 47.25, "due_date": anchor, "recurrence": "monthly"}
    for as_of, dates in [(date(2026, 12, 4), expected), (date(2027, 3, 1), expected[3:])]:
        assert expand_bill_occurrences(bill, as_of, through) == [(due, 47.25) for due in dates]


def test_monthly_and_quarterly_keep_the_original_day_after_clamping():
    for day in (29, 30, 31):
        anchor = date(2027, 1, day)
        bill = Bill(name="Monthly", amount=1, due_date=anchor, recurrence="monthly")
        assert [due for due, _ in expand_bill_occurrences(bill, anchor, date(2027, 3, 31))] == [
            anchor, date(2027, 2, 28), date(2027, 3, day),
        ]
    anchor = date(2027, 1, 31)
    bill = Bill(name="Quarterly", amount=1, due_date=anchor, recurrence="quarterly")
    assert [due for due, _ in expand_bill_occurrences(bill, anchor, date(2027, 7, 31))] == [
        anchor, date(2027, 4, 30), date(2027, 7, 31),
    ]


def test_annual_leap_day_returns_in_next_leap_year():
    bill = Bill(name="Annual", amount=1, due_date=date(2024, 2, 29), recurrence="annual")
    assert [due for due, _ in expand_bill_occurrences(bill, date(2025, 1, 1), date(2028, 3, 1))] == [
        date(2025, 2, 28), date(2026, 2, 28), date(2027, 2, 28), date(2028, 2, 29),
    ]


def test_monthly_backup_dict_retains_day_and_legacy_short_anchor_stays_short(session):
    from app.core.backup_restore import build_ledger_export

    bill = Bill(name="Sample subscription", amount=47.25, due_date=date(2027, 2, 28),
                recurrence="monthly", recurrence_day=30)
    session.add(bill)
    session.commit()
    saved = next(row for row in build_ledger_export(session)["tables"]["bills"] if row["id"] == bill.id)
    assert expand_bill_occurrences(saved, date(2027, 3, 1), date(2027, 3, 31)) == [
        (date(2027, 3, 30), 47.25),
    ]
    del saved["recurrence_day"]
    assert expand_bill_occurrences(saved, date(2027, 3, 1), date(2027, 3, 31)) == [
        (date(2027, 3, 28), 47.25),
    ]
