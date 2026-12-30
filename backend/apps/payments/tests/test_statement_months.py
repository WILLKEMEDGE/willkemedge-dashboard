"""
Emailed statements itemise the last three billing months unless asked otherwise.

What must hold: only the rows are cut. The folded months arrive as one opening
balance, and every total matches the full statement.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.buildings.models import Building, Unit, UnitStatus
from apps.payments.models import Arrears, Payment
from apps.payments.statement_delivery import send_tenant_statement
from apps.payments.statement_service import build_statement
from apps.payments.tasks import _notify_tenant_payment
from apps.tenants.models import Tenant

AS_AT = date(2026, 9, 2)
SEPTEMBER = (2026, 9)
RENT = Decimal("20000")


@pytest.fixture(autouse=True)
def _messaging_on(settings):
    settings.EMAIL_HOST_USER = "office@example.com"
    settings.EMAIL_HOST_PASSWORD = "app-password"
    settings.TENANT_NOTIFICATIONS_ENABLED = True
    settings.TENANT_EMAIL_ENABLED = True
    settings.AT_API_KEY = ""


def _make_tenant(move_in):
    building = Building.objects.create(name="Test Court", total_floors=1)
    unit = Unit.objects.create(
        building=building, label="TC1", monthly_rent=RENT, status=UnitStatus.OCCUPIED_UNPAID,
    )
    return Tenant.objects.create(
        first_name="Test", last_name="Tenant", id_number="TM1", phone="+254700000001",
        email="tenant@example.com", unit=unit, monthly_rent=RENT, move_in_date=move_in,
    )


def _bill(tenant, months):
    for month in months:
        Arrears.objects.create(
            tenant=tenant, period_year=2026, period_month=month,
            expected_rent=RENT, amount_paid=0, balance=RENT,
        )


def _pay(tenant, amount, on, reference):
    return Payment.objects.create(
        tenant=tenant, amount=Decimal(amount), payment_date=on, reference=reference,
        source="bank", period_month=on.month, period_year=on.year,
    )


@pytest.fixture
def tenant(db):
    """Billed March to September, with 90,000 paid in April."""
    tenant = _make_tenant(date(2026, 3, 1))
    _bill(tenant, range(3, 10))
    _pay(tenant, "90000", date(2026, 4, 3), "OLD-1")
    return tenant


def _descriptions(statement):
    return [r["description"] for r in statement["rows"]]


def _rent_rows(statement):
    return [d for d in _descriptions(statement) if d.startswith("Month Rent")]


def test_three_months_with_the_rest_brought_forward(tenant):
    st = build_statement(tenant, statement_date=AS_AT, period=SEPTEMBER, months=3)

    assert len(_rent_rows(st)) == 3
    # Four months' rent less the 90,000 paid: 10,000 in credit.
    opening = st["rows"][0]
    assert opening["description"] == "Balance brought forward"
    assert (opening["invoice_amount"], opening["payment"]) == ("", "10,000")
    assert opening["balance_negative"]
    assert [r["index"] for r in st["rows"]] == [1, 2, 3, 4]


def test_only_the_rows_differ_from_the_full_statement(tenant):
    full = build_statement(tenant, statement_date=AS_AT, period=SEPTEMBER)
    short = build_statement(tenant, statement_date=AS_AT, period=SEPTEMBER, months=3)

    assert len(_rent_rows(full)) == 7
    assert [r["balance"] for r in short["rows"][1:]] == [r["balance"] for r in full["rows"][-3:]]
    for key in full.keys() - {"rows", "ledger_months"}:
        assert short[key] == full[key], key


def test_nil_earlier_balance_adds_no_row(tenant):
    _pay(tenant, "10000", date(2026, 5, 3), "OLD-2")
    Payment.objects.filter(reference="OLD-1").update(amount=Decimal("70000"))
    st = build_statement(tenant, statement_date=AS_AT, period=SEPTEMBER, months=3)
    assert _descriptions(st) == _rent_rows(st)
    assert len(st["rows"]) == 3


def test_payment_made_just_before_moving_in_is_still_itemised(db):
    tenant = _make_tenant(date(2026, 8, 10))
    _bill(tenant, [8, 9])
    _pay(tenant, "20000", date(2026, 8, 5), "FIRST")
    st = build_statement(tenant, statement_date=AS_AT, period=SEPTEMBER, months=3)
    assert "Payment Received" in _descriptions(st)
    assert "Balance brought forward" not in _descriptions(st)


def test_window_crosses_the_year_end(db):
    tenant = _make_tenant(date(2026, 10, 1))
    _bill(tenant, [10, 11, 12])
    st = build_statement(tenant, statement_date=date(2027, 1, 2), period=(2027, 1), months=3)
    assert len(_rent_rows(st)) == 2
    assert st["rows"][0]["description"] == "Balance brought forward"


def _sent_statement(send_it):
    """Run ``send_it`` and return (statement put in the PDF, email html)."""
    with (
        patch("apps.payments.pdf_service.render_to_pdf", return_value=b"%PDF") as render,
        patch("apps.payments.notifications.send_email", return_value=True) as send,
        patch("apps.payments.notifications.send_sms", return_value={}),
    ):
        result = send_it()
    assert send.call_count == 1
    return render.call_args.args[1], send.call_args.args[2], result


def test_emailed_statement_defaults_to_three_months(tenant):
    st, html, _ = _sent_statement(
        lambda: send_tenant_statement(tenant, statement_date=AS_AT, period=SEPTEMBER)
    )
    assert len(_rent_rows(st)) == 3
    assert "last 3 months" in html
    assert "full transaction history" not in html


def test_full_history_can_be_requested(tenant):
    st, html, _ = _sent_statement(
        lambda: send_tenant_statement(tenant, statement_date=AS_AT, period=SEPTEMBER, months=None)
    )
    assert len(_rent_rows(st)) == 7
    assert "full transaction history" in html


def test_payment_receipt_email_is_limited_too(tenant):
    st, html, _ = _sent_statement(
        lambda: _notify_tenant_payment(tenant, Decimal("5000"), "REF", AS_AT)
    )
    assert len(_rent_rows(st)) == 3
    assert html.count("Month Rent - ") == 3


class TestApi:
    @pytest.fixture
    def client(self, db):
        user = get_user_model().objects.create_user(
            username="owner", email="o@example.com", password="pw12345678!", role="owner",
        )
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    @pytest.mark.parametrize("bulk", [False, True])
    @pytest.mark.parametrize(
        ("body", "expected"), [({}, 3), ({"months": 6}, 6), ({"months": "all"}, None)],
    )
    def test_months_reaches_the_statement(self, client, tenant, bulk, body, expected):
        url = f"/api/tenants/{tenant.id}/email-statement/"
        if bulk:
            url, body = "/api/tenants/email-statements/", {**body, "tenant_ids": [tenant.id]}
        st, _html, res = _sent_statement(lambda: client.post(url, body, format="json"))
        assert res.status_code == 201
        assert st["ledger_months"] == expected

    @pytest.mark.parametrize("months", [0, -1, "abc", 1000, True, ""])
    def test_bad_months_is_refused_and_nothing_is_sent(self, client, tenant, months):
        with patch("apps.payments.notifications.send_email") as send:
            for url, body in (
                (f"/api/tenants/{tenant.id}/email-statement/", {}),
                ("/api/tenants/email-statements/", {"tenant_ids": [tenant.id]}),
            ):
                assert client.post(url, {**body, "months": months}, format="json").status_code == 400
        send.assert_not_called()
