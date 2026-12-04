"""Bill mark-paid and cashflow exclusion tests."""

from datetime import date, timedelta

import pytest

from app.core.bill_payment import list_unpaid_past_due, mark_bill_paid, paid_keys
from app.core.bill_schedule import next_due_date_after_payment, sum_bills_due_in_period
from app.core.cashflow_engine import calculate_cashflow
from app.core.cashflow_plan import build_cashflow_plan
from app.core.payment_restore import restore_marked_payment
from app.core.risk_engine import scan_risks
from app.core.v2_today import build_today
from app.db.models import Bill, IncomeSource


def test_mark_paid_excludes_from_cashflow(session):
    today = date.today()
    due = today + timedelta(days=5)
    session.add(
        IncomeSource(
            source_name="Job",
            amount=3000,
            next_pay_date=today + timedelta(days=14),
        )
    )
    bill = Bill(
        name="Electric",
        amount=150,
        due_date=due,
        recurrence="monthly",
        required=True,
    )
    session.add(bill)
    session.commit()
    session.refresh(bill)

    start = today
    end = today + timedelta(days=14)
    before = sum_bills_due_in_period(session, start, end)
    assert before == 150

    mark_bill_paid(session, bill, due)
    after = sum_bills_due_in_period(session, start, end)
    assert after == 0

    past_due = today - timedelta(days=10)
    mark_bill_paid(session, bill, past_due)
    unpaid = list_unpaid_past_due(session)
    assert not any(u["bill_id"] == bill.id and u["due_date"] == past_due.isoformat() for u in unpaid)


def test_paid_anchor_not_flagged_overdue(session):
    today = date.today()
    due = today - timedelta(days=30)
    bill = Bill(
        name="Internet",
        amount=80,
        due_date=due,
        recurrence="monthly",
        required=True,
    )
    session.add(bill)
    session.commit()
    session.refresh(bill)
    mark_bill_paid(session, bill, due)

    risks = scan_risks(session, calculate_cashflow(session, starting_cash=2000))
    overdue = [r for r in risks if r.get("code") == "bill_overdue" and r.get("entity_id") == bill.id]
    assert overdue == []


def test_unpaid_past_due_lists_occurrence(session):
    today = date.today()
    due = today - timedelta(days=5)
    bill = Bill(name="Water", amount=45, due_date=due, recurrence="monthly", required=True)
    session.add(bill)
    session.commit()
    session.refresh(bill)

    items = list_unpaid_past_due(session)
    assert any(i["name"] == "Water" for i in items)
    _, next_due = mark_bill_paid(session, bill, due)
    session.refresh(bill)
    assert not any(i["name"] == "Water" for i in list_unpaid_past_due(session))
    assert (bill.id, due) in paid_keys(session)
    assert next_due is not None
    assert next_due >= today
    assert bill.due_date == next_due


def test_mark_paid_advances_due_date_monthly(session):
    today = date.today()
    due = today - timedelta(days=45)
    bill = Bill(name="Rent", amount=1200, due_date=due, recurrence="monthly", required=True)
    session.add(bill)
    session.commit()
    session.refresh(bill)

    _, nxt = mark_bill_paid(session, bill, due)
    session.refresh(bill)
    expected = next_due_date_after_payment(due, "monthly", today)
    assert nxt == expected
    assert bill.due_date == expected
    assert bill.due_date >= today


def test_stale_anchor_syncs_after_paid_cycle(session):
    """Paid cycle still on bill.due_date (e.g. after edit) must advance on read."""
    today = date.today()
    due = today + timedelta(days=4)
    bill = Bill(name="Electric", amount=230, due_date=due, recurrence="monthly", required=True)
    session.add(bill)
    session.commit()
    session.refresh(bill)

    mark_bill_paid(session, bill, due)
    session.refresh(bill)
    assert bill.due_date > due

    # Simulate edit resetting anchor to the paid cycle.
    bill.due_date = due
    session.add(bill)
    session.commit()
    session.refresh(bill)

    from app.core.bill_payment import bill_payment_summary
    from app.core.bill_schedule import bill_events_in_range

    summary = bill_payment_summary(session, bill)
    session.refresh(bill)
    assert bill.due_date > due
    assert summary["due_date"] == bill.due_date.isoformat()

    events = bill_events_in_range([bill], today, today + timedelta(days=60), session)
    assert not any(e["due_date"] == due.isoformat() for e in events)


def test_marking_clamped_occurrence_paid_keeps_the_configured_day(session):
    bill = Bill(name="Sample subscription", amount=47.25, due_date=date(2027, 1, 30), recurrence="monthly")
    session.add(bill)
    session.commit()
    bill_id = bill.id

    january, next_due = mark_bill_paid(session, bill, date(2027, 1, 30), paid_date=date(2027, 1, 30))
    assert next_due == date(2027, 2, 28)
    session.expire_all()
    bill = session.get(Bill, bill_id)
    february, next_due = mark_bill_paid(session, bill, date(2027, 2, 28), paid_date=date(2027, 2, 28))
    assert next_due == date(2027, 3, 30)
    assert january.due_date == date(2027, 1, 30)
    assert february.due_date == date(2027, 2, 28)


@pytest.mark.parametrize("legacy", [False, True])
def test_paid_one_time_bill_leaves_forecasts_until_archive_restore(session, legacy):
    today = date.today()
    due = today + timedelta(days=2)
    bill = Bill(name="Sample annual park pass", amount=28.25, due_date=due, recurrence="once")
    undated = Bill(name="Sample undated expense", amount=12.50, recurrence="once")
    session.add_all([bill, undated])
    session.commit()

    def forecast_dates():
        cashflow = build_cashflow_plan(session, 30)
        today_rows = build_today(session)["immediate_obligations"]
        return (
            [row["due_date"] for row in cashflow["upcoming_events"] if row["name"] == bill.name],
            [row["due_date"] for row in today_rows if row["name"] == bill.name],
        )

    assert forecast_dates() == ([due.isoformat()], [due.isoformat()])
    payment, next_due = mark_bill_paid(session, bill, due, paid_date=today)
    assert next_due is None
    assert payment.paid and payment.due_date == due
    if legacy:
        # Older versions dropped both the due date and the explicit 'once' value.
        bill.due_date = None
        bill.recurrence = "none"
        session.add(bill)
        session.commit()
    assert forecast_dates() == ([], [])
    assert (bill.id, due) in paid_keys(session)
    paid_plan = build_cashflow_plan(session, 30)
    assert any(row["name"] == undated.name for row in paid_plan["upcoming_events"])
    warnings = paid_plan["current_cashflow"]["warnings"]
    assert not any(f'"{bill.name}"' in warning for warning in warnings)
    assert any(f'"{undated.name}"' in warning for warning in warnings)

    restore_marked_payment(session, {"kind": "bill", "bill_id": bill.id, "due_date": due})
    assert (bill.id, due) not in paid_keys(session)
    assert forecast_dates() == ([due.isoformat()], [due.isoformat()])


@pytest.mark.parametrize("scheduled", [False, True])
def test_one_time_payment_rejects_the_wrong_date_without_changing_history(session, scheduled):
    due = date.today() + timedelta(days=2)
    bill = Bill(name="Sample park pass", amount=28.25, due_date=due if scheduled else None, recurrence="once")
    session.add(bill)
    session.commit()

    if scheduled:
        with pytest.raises(ValueError, match="scheduled date"):
            mark_bill_paid(session, bill, due + timedelta(days=1))
        assert bill.due_date == due
        assert not paid_keys(session)

    payment, _ = mark_bill_paid(session, bill, due)
    same_payment, _ = mark_bill_paid(session, bill, due)
    assert same_payment.id == payment.id
    with pytest.raises(ValueError, match="recorded payment date"):
        mark_bill_paid(session, bill, due + timedelta(days=1))
    assert paid_keys(session) == {(bill.id, due)}
