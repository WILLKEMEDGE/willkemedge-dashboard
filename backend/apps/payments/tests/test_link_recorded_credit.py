"""Clearing a Reconciliation entry whose money was already recorded by hand.

The office records a cheque that pays two tenancies with Split payment, or as
two manual payments, because the queue can only assign to one tenant. The
bank's copy of the cheque then stays in Reconciliation, and assigning it would
book the money twice. `link_credit_to_payments` marks it recorded against the
existing payments without booking anything. These tests pin that it books
nothing, that a later void still sends the credit back whole, and the cases it
must refuse.
"""
import datetime as dt
from decimal import Decimal

import pytest
from django.core.management import CommandError, call_command
from rest_framework.test import APIClient

from apps.accounts.models import AuditLog
from apps.buildings.models import Building, Unit, UnitClassification, UnitStatus
from apps.payments.models import CoopIpnEvent, CoopIpnStatus, Payment
from apps.payments.services import (
    CreditAlreadyResolved,
    CreditLinkError,
    link_credit_to_payments,
    process_payment,
    record_split_payment,
    requeueable_credit,
)
from apps.tenants.models import Tenant, TenantStatus

PAY_DATE = dt.date(2026, 12, 14)
TXN = "CB0000001_14122026_1"


@pytest.fixture
def coa(db):
    call_command("seed_coa")


@pytest.fixture
def owner(db):
    from django.contrib.auth import get_user_model

    from apps.accounts.models import Role

    return get_user_model().objects.create_user(
        username="owner", email="owner@test.com", password="Str0ngPassw0rd!x", role=Role.OWNER,
    )


@pytest.fixture
def two_lettings(db):
    building = Building.objects.create(name="Link Arcade", address="Nairobi")

    def tenant(label, idn):
        unit = Unit.objects.create(
            building=building, label=label, monthly_rent=Decimal("50000"),
            classification=UnitClassification.RESIDENTIAL, status=UnitStatus.OCCUPIED_UNPAID,
        )
        return Tenant.objects.create(
            first_name="Co", last_name=idn, id_number=idn, phone="254700000000",
            unit=unit, monthly_rent=Decimal("50000"), move_in_date=dt.date(2026, 1, 1),
            status=TenantStatus.ACTIVE,
        )

    return tenant("L01", "A1"), tenant("L02", "A2")


def _queued(amount, txn=TXN):
    return CoopIpnEvent.objects.create(
        transaction_id=txn, amount=Decimal(amount), event_type="CREDIT",
        narration="ACME LTD CHQ No.000364",
        raw_payload={"PostingDate": PAY_DATE.isoformat(), "Amount": amount},
        status=CoopIpnStatus.UNMATCHED, detail="No tenant match",
    )


def _manual(tenant, amount, reference=""):
    return process_payment(
        tenant=tenant, amount=Decimal(amount), payment_date=PAY_DATE,
        period_month=12, period_year=2026, source="bank", reference=reference,
    )


def _split(a, b, amounts=("30000", "20000")):
    return record_split_payment(
        amount=sum(Decimal(x) for x in amounts), payment_date=PAY_DATE, source="bank",
        parts=[
            {"tenant": a, "amount": amounts[0], "period_month": 12, "period_year": 2026},
            {"tenant": b, "amount": amounts[1], "period_month": 12, "period_year": 2026},
        ],
    )


def _ids(api):
    data = api.get("/api/unmatched-credits/").json()
    return [e["id"] for e in (data["results"] if isinstance(data, dict) else data)]


def _books():
    return (
        Payment.objects.filter(voided_at__isnull=True).count(),
        sum(Payment.objects.filter(voided_at__isnull=True).values_list("amount", flat=True)),
    )


class TestLink:
    def test_split_payment_with_no_reference_clears_the_queue_entry(self, coa, two_lettings, owner):
        a, b = two_lettings
        rows = _split(a, b)
        event = _queued("50000")
        before = _books()

        event, linked = link_credit_to_payments(
            event_id=event.pk, payment_ids=[p.pk for p in rows], actor=owner
        )

        assert event.status == CoopIpnStatus.RECORDED
        assert event.payment_id == rows[0].pk
        assert _books() == before, "linking must not book or void anything"
        assert {p.reference for p in Payment.objects.filter(pk__in=[r.pk for r in rows])} == {TXN}
        assert AuditLog.objects.filter(action="credit.link", object_id=event.pk).exists()

    def test_separate_payments_across_tenancies_become_one_split(self, coa, two_lettings):
        a, b = two_lettings
        p1, p2 = _manual(a, "30000", TXN), _manual(b, "20000", TXN)
        event = _queued("50000")

        link_credit_to_payments(event_id=event.pk, payment_ids=[p1.pk, p2.pk])

        p1.refresh_from_db()
        p2.refresh_from_db()
        assert p1.split_group and p1.split_group == p2.split_group
        assert (p1.split_index, p2.split_index) == (1, 2)
        assert p1.split_count == p2.split_count == 2
        assert p1.split_total == Decimal("50000")

    def test_a_linked_credit_can_still_be_voided_back_to_the_queue_whole(self, coa, two_lettings):
        a, b = two_lettings
        p1, p2 = _manual(a, "30000", TXN), _manual(b, "20000", TXN)
        event = _queued("50000")
        link_credit_to_payments(event_id=event.pk, payment_ids=[p1.pk, p2.pk])

        found, rows = requeueable_credit(Payment.objects.get(pk=p2.pk))
        assert found.pk == event.pk
        assert {r.pk for r in rows} == {p1.pk, p2.pk}

    def test_one_tenant_needs_no_split(self, coa, two_lettings):
        a, _ = two_lettings
        p = _manual(a, "50000")
        event = _queued("50000")

        link_credit_to_payments(event_id=event.pk, payment_ids=[p.pk])

        p.refresh_from_db()
        assert p.split_group == ""
        assert p.reference == TXN

    def test_command_previews_by_default_and_applies_with_flag(self, coa, two_lettings):
        a, b = two_lettings
        rows = _split(a, b)
        event = _queued("50000")
        ids = ",".join(str(p.pk) for p in rows)

        call_command("link_recorded_credit", event=event.pk, payments=ids)
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.UNMATCHED
        assert not Payment.objects.filter(reference=TXN).exists()

        call_command("link_recorded_credit", event=event.pk, payments=ids, apply=True)
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.RECORDED

    def test_linked_credit_leaves_the_queue_endpoint(self, coa, two_lettings, owner):
        a, b = two_lettings
        rows = _split(a, b)
        event = _queued("50000")
        api = APIClient()
        api.force_authenticate(user=owner)
        assert event.pk in _ids(api)

        link_credit_to_payments(event_id=event.pk, payment_ids=[p.pk for p in rows])

        assert event.pk not in _ids(api)


class TestLinkRefuses:
    def test_amounts_must_match_the_credit(self, coa, two_lettings):
        a, b = two_lettings
        rows = _split(a, b)
        event = _queued("50001")
        with pytest.raises(CreditLinkError, match="add up"):
            link_credit_to_payments(event_id=event.pk, payment_ids=[p.pk for p in rows])
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.UNMATCHED

    def test_half_a_split_is_refused_and_nothing_changes(self, coa, two_lettings):
        a, b = two_lettings
        rows = _split(a, b)
        event = _queued("30000")
        with pytest.raises(CreditLinkError, match="whole of one credit"):
            link_credit_to_payments(event_id=event.pk, payment_ids=[rows[0].pk])
        rows[0].refresh_from_db()
        assert rows[0].reference == "", "the failed link must roll back"
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.UNMATCHED

    def test_voided_payments_are_refused(self, coa, two_lettings):
        from apps.payments.services import void_payment

        a, _ = two_lettings
        p = _manual(a, "50000")
        void_payment(p, reason="test")
        with pytest.raises(CreditLinkError, match="voided"):
            link_credit_to_payments(event_id=_queued("50000").pk, payment_ids=[p.pk])

    def test_payment_with_another_reference_is_refused(self, coa, two_lettings):
        a, _ = two_lettings
        p = _manual(a, "50000", "CB_SOMETHING_ELSE")
        with pytest.raises(CreditLinkError, match="another reference"):
            link_credit_to_payments(event_id=_queued("50000").pk, payment_ids=[p.pk])

    def test_payment_already_standing_for_another_credit_is_refused(self, coa, two_lettings):
        a, _ = two_lettings
        p = _manual(a, "50000")
        first = _queued("50000", txn="CB_FIRST")
        link_credit_to_payments(event_id=first.pk, payment_ids=[p.pk])
        with pytest.raises(CreditLinkError):
            link_credit_to_payments(event_id=_queued("50000").pk, payment_ids=[p.pk])

    def test_a_credit_already_resolved_is_refused(self, coa, two_lettings):
        a, _ = two_lettings
        p = _manual(a, "50000")
        event = _queued("50000")
        event.status = CoopIpnStatus.RECORDED
        event.save()
        with pytest.raises(CreditAlreadyResolved):
            link_credit_to_payments(event_id=event.pk, payment_ids=[p.pk])

    def test_command_reports_errors(self, coa, two_lettings):
        a, _ = two_lettings
        p = _manual(a, "40000")
        with pytest.raises(CommandError, match="add up"):
            call_command("link_recorded_credit", event=_queued("50000").pk, payments=str(p.pk), apply=True)
