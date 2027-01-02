"""
Tests for the rent-reminder SMS job (Day 4 · Feature 5).

Covers the acceptance criteria:
  - fires N days before each tenant's due day (configurable lead window)
  - message includes tenant name, amount due, and due date
  - no duplicate sends on re-schedule (idempotent per tenant per period)
  - skips tenants with no phone / not active
  - Africa's Talking delivery receipt is logged on the notification
"""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

from apps.buildings.models import Building, Unit, UnitStatus
from apps.payments.models import Arrears, NotificationStatus, TenantNotification
from apps.payments.tasks import send_rent_reminders
from apps.tenants.models import Tenant, TenantStatus

# Mid-month so a ±lead-day window never crosses a month boundary.
FIXED_TODAY = date(2026, 6, 15)


@pytest.fixture(autouse=True)
def _no_live_sms(settings):
    # No AT key → send_sms is a no-op that returns None (no network in tests).
    settings.AT_API_KEY = ""
    settings.RENT_REMINDER_LEAD_DAYS = 3


@pytest.fixture
def building(db):
    return Building.objects.create(name="Road Block", total_floors=4)


def _make_tenant(building, due_day, *, phone="+254726012481", id_number="T1",
                 status=TenantStatus.ACTIVE):
    unit = Unit.objects.create(
        building=building, label=f"RB-{id_number}", monthly_rent=Decimal("20000"),
        status=UnitStatus.OCCUPIED_UNPAID,
    )
    return Tenant.objects.create(
        first_name="Sarah", last_name="Hamisi", id_number=id_number, phone=phone,
        unit=unit, monthly_rent=Decimal("20000"), move_in_date="2026-01-01",
        due_day=due_day, status=status,
    )


def _run(today=FIXED_TODAY):
    with patch("apps.payments.tasks.timezone.localdate", return_value=today):
        return send_rent_reminders()


class TestRentReminders:
    def test_fires_within_lead_window_with_message_content(self, building):
        tenant = _make_tenant(building, due_day=18)  # 3 days from FIXED_TODAY
        assert _run() == 1
        note = TenantNotification.objects.get(tenant=tenant, template_key="rent_reminder")
        assert note.status == NotificationStatus.SENT
        assert "Sarah Hamisi" in note.body   # tenant name
        assert "20,000" in note.body          # amount due
        assert "18" in note.body              # due date (day)

    @pytest.mark.parametrize("balance, month, reminded", [
        ("0", 6, 0),       # this month paid: nothing to remind them of
        ("5000", 6, 1),    # part paid: still owes
        ("0", 5, 1),       # last month paid says nothing about this one
    ])
    def test_paid_tenants_are_left_out(self, building, balance, month, reminded):
        tenant = _make_tenant(building, due_day=18)
        Arrears.objects.create(
            tenant=tenant, period_month=month, period_year=2026, expected_rent=Decimal("20000"),
            amount_paid=Decimal("20000") - Decimal(balance), balance=Decimal(balance),
            is_cleared=balance == "0",
        )
        assert _run() == reminded

    def test_does_not_fire_outside_window(self, building):
        _make_tenant(building, due_day=28)  # 13 days away
        assert _run() == 0
        assert TenantNotification.objects.count() == 0

    def test_does_not_fire_after_due_date(self, building):
        _make_tenant(building, due_day=10)  # 5 days past
        assert _run() == 0
        assert TenantNotification.objects.count() == 0

    def test_lead_days_is_configurable(self, building, settings):
        settings.RENT_REMINDER_LEAD_DAYS = 7
        _make_tenant(building, due_day=21)  # 6 days out — inside a 7-day window
        assert _run() == 1

    def test_idempotent_no_duplicate_on_rerun(self, building):
        _make_tenant(building, due_day=18)
        assert _run() == 1
        assert _run() == 0  # second run dedupes on the per-period key
        assert TenantNotification.objects.filter(template_key="rent_reminder").count() == 1

    def test_skips_tenant_without_phone(self, building):
        _make_tenant(building, due_day=18, phone="")
        assert _run() == 0
        assert TenantNotification.objects.count() == 0

    def test_skips_non_active_tenant(self, building):
        _make_tenant(building, due_day=18, status=TenantStatus.MOVED_OUT)
        assert _run() == 0

    def test_clamps_due_day_to_short_month(self, building):
        # due_day 31 in June (30 days) clamps to the 30th; from the 15th that's
        # 15 days out — outside the 3-day window, so it must NOT fire (and must
        # not raise on the invalid date(2026, 6, 31)).
        _make_tenant(building, due_day=31)
        assert _run() == 0

    @patch("apps.payments.notification_services.send_sms")
    def test_delivery_receipt_persisted(self, mock_send, building):
        mock_send.return_value = {
            "SMSMessageData": {
                "Recipients": [
                    {"messageId": "ATXid_test123", "status": "Success", "cost": "KES 0.8000"}
                ]
            }
        }
        _make_tenant(building, due_day=18)
        assert _run() == 1
        note = TenantNotification.objects.get(template_key="rent_reminder")
        assert note.provider_message_id == "ATXid_test123"
        assert "ATXid_test123" in note.provider_response

    def _bill(self, tenant, *, paid="0"):
        from apps.payments.models import Payment, PaymentSource

        balance = Decimal("20000") - Decimal(paid)
        Arrears.objects.create(
            tenant=tenant, period_month=6, period_year=2026, expected_rent=Decimal("20000"),
            amount_paid=Decimal(paid), balance=balance, is_cleared=not balance,
        )
        if Decimal(paid):
            Payment.objects.create(
                tenant=tenant, amount=Decimal(paid), payment_date=date(2026, 6, 2),
                period_month=6, period_year=2026, source=PaymentSource.CASH, reference="PART-1",
            )

    def test_quotes_what_is_left_to_pay_and_where_to_pay_it(self, building):
        from apps.payments.models import UtilityCharge

        tenant = _make_tenant(building, due_day=18)
        self._bill(tenant, paid="12000")
        UtilityCharge.objects.create(
            tenant=tenant, label="Water", amount=Decimal("750"), period_month=6, period_year=2026,
            posting_date=date(2026, 6, 1),
        )
        assert _run() == 1
        body = TenantNotification.objects.get(tenant=tenant).body
        assert "KES 8,750" in body  # 20,000 rent less 12,000 paid, plus water
        assert "20,000" not in body
        assert "Paybill 400222, Account 90290#RB-T1" in body

    def test_rent_starting_in_a_later_month_is_not_asked_for_now(self, building):
        tenant = _make_tenant(building, due_day=18)
        Tenant.objects.filter(pk=tenant.pk).update(first_rent_month=date(2026, 7, 1))
        assert _run() == 0

    @pytest.mark.parametrize("held_by", ["switch off", "no credit"])
    def test_one_that_did_not_go_is_sent_the_next_day(self, building, settings, held_by):
        tenant = _make_tenant(building, due_day=18)
        self._bill(tenant)
        if held_by == "switch off":
            settings.SMS_ENABLED = False
            assert _run() == 0
            settings.SMS_ENABLED = True
        else:
            with patch("apps.payments.notification_services.send_sms",
                       side_effect=RuntimeError("InsufficientBalance")):
                assert _run() == 0
        assert TenantNotification.objects.get().status != NotificationStatus.SENT

        # They pay part of it in between: the retry must not quote the old figure.
        Arrears.objects.all().delete()
        self._bill(tenant, paid="5000")
        assert _run(date(2026, 6, 16)) == 1

        note = TenantNotification.objects.get()  # the same row, not a second one
        assert (note.status, note.error) == (NotificationStatus.SENT, "")
        assert "15,000" in note.body
        assert _run(date(2026, 6, 17)) == 0

    def test_a_held_reminder_is_dropped_once_they_pay(self, building, settings):
        tenant = _make_tenant(building, due_day=18)
        self._bill(tenant)
        settings.SMS_ENABLED = False
        assert _run() == 0
        settings.SMS_ENABLED = True
        Arrears.objects.all().delete()
        self._bill(tenant, paid="20000")
        assert _run(date(2026, 6, 16)) == 0
