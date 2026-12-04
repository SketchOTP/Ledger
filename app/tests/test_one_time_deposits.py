from datetime import date, timedelta

import pytest
from fastapi import HTTPException

from app.core.account_balances import account_totals
from app.core.cashflow_engine import _income_in_period, _next_pay_date
from app.core.cashflow_plan import build_cashflow_plan
from app.core.financial_snapshot import build_financial_snapshot
from app.core.household_advisor import _monthly_income
from app.core.income_aggregate import annual_income_from_sources
from app.core.income_payment import income_events_in_range, mark_income_received
from app.core.payment_restore import restore_marked_payment
from app.core.stress_forecast import build_stress_forecast
from app.db.models import BorrowerProfile, IncomeSource


@pytest.fixture()
def deposit(session):
    today = date.today()
    source = IncomeSource(
        source_name="One-off transfer",
        amount=200.25,
        pay_frequency="once",
        next_pay_date=today + timedelta(days=5),
    )
    session.add(BorrowerProfile(checking_balance=500))
    session.add(source)
    session.commit()
    session.refresh(source)
    return source


def test_one_time_deposit_is_dated_once_across_forecasts(session, deposit):
    today = date.today()
    due = deposit.next_pay_date
    end = today + timedelta(days=180)
    expected = [(due.isoformat(), 200.25)]
    events = income_events_in_range(session, today, end)
    assert [(row["due_date"], row["amount"]) for row in events] == expected
    forecast = build_cashflow_plan(session, 180)
    assert [(row["date"], row["amount"]) for row in forecast["upcoming_events"]
            if row["name"] == deposit.source_name] == expected
    stress = build_stress_forecast(build_financial_snapshot(session), horizon_days=90)
    assert [(row["date"], row["income"]) for row in stress["timeline"] if row["income"]] == expected
    assert _income_in_period([deposit], today, end) == 200.25
    assert _income_in_period([deposit], today - timedelta(days=30), today) == 0
    assert _next_pay_date([deposit], due + timedelta(days=1)) == (None, 0.0)
    assert annual_income_from_sources([deposit]) == 0
    assert _monthly_income(session) == 0


def test_deposit_can_be_received_once_and_restored_without_crediting_checking(session, deposit):
    today = date.today()
    due = deposit.next_pay_date
    end = today + timedelta(days=180)
    with pytest.raises(HTTPException, match="scheduled date"):
        mark_income_received(session, deposit, due + timedelta(days=1))

    paycheck, next_pay = mark_income_received(session, deposit, due)
    assert paycheck.amount == 200.25
    assert next_pay is None
    assert income_events_in_range(session, today, end) == []
    stress = build_stress_forecast(build_financial_snapshot(session), horizon_days=90)
    assert not any(row["income"] for row in stress["timeline"])
    assert _next_pay_date([deposit], today) == (None, 0.0)
    assert account_totals(session)["checking"] == 500
    with pytest.raises(HTTPException):
        mark_income_received(session, deposit, due)

    restore_marked_payment(session, {
        "kind": "income", "income_source_id": deposit.id, "due_date": due,
    })
    restored = income_events_in_range(session, today, end)
    assert [(row["due_date"], row["amount"]) for row in restored] == [(due.isoformat(), 200.25)]
    assert account_totals(session)["checking"] == 500
