"""Splitting one Reconciliation credit across several tenancies.

A cheque that pays two lettings for one company could only be assigned to one
tenant, so the office booked it with Split payment and the bank's copy stayed
in the queue. `assign_unmatched_credit_split` books it from the queue directly.
These tests pin the booking, arrears-first allocation per tenancy, that a void
still returns the whole credit to the queue (and that it can be split again),
the refusals, and the endpoint.
"""
import datetime as dt
from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.test import APIClient

from apps.accounts.models import AuditLog, Role
from apps.buildings.models import Building, Unit, UnitClassification, UnitStatus
from apps.payments.models import Arrears, CoopIpnEvent, CoopIpnStatus, Payment
from apps.payments.services import (
    CreditAlreadyResolved,
    assign_unmatched_credit_split,
    requeueable_credit,
    void_and_requeue_credit,
)
from apps.tenants.models import Tenant, TenantStatus

PAY_DATE = dt.date(2026, 12, 14)
TXN = "CB0000002_14122026_1"


@pytest.fixture
def coa(db):
    call_command("seed_coa")


@pytest.fixture
def owner(db):
    return get_user_model().objects.create_user(
        username="owner", email="owner@test.com", password="Str0ngPassw0rd!x", role=Role.OWNER,
    )


@pytest.fixture
def api(owner):
    client = APIClient()
    client.force_authenticate(user=owner)
    return client


@pytest.fixture(autouse=True)
def receipts():
    with mock.patch("apps.payments.tasks.send_deposit_receipt.delay") as task:
        yield task


@pytest.fixture
def lettings(db):
    building = Building.objects.create(name="Split Arcade", address="Nairobi")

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

    return tenant("S01", "B1"), tenant("S02", "B2"), tenant("S03", "B3")


def _queued(amount="80000", txn=TXN):
    return CoopIpnEvent.objects.create(
        transaction_id=txn, amount=Decimal(amount), event_type="CREDIT",
        narration="ACME LTD CHQ No.000365",
        raw_payload={"PostingDate": PAY_DATE.isoformat(), "Amount": amount},
        status=CoopIpnStatus.UNMATCHED, detail="No tenant match",
    )


def _arrears(tenant, month, amount):
    return Arrears.objects.create(
        tenant=tenant, period_month=month, period_year=2026,
        expected_rent=Decimal(amount), expected_vat=Decimal("0"),
        amount_paid=Decimal("0"), balance=Decimal(amount), is_cleared=False,
    )


def _parts(*pairs):
    return [{"tenant": t, "amount": Decimal(a)} for t, a in pairs]


def _live():
    return Payment.objects.filter(voided_at__isnull=True)


class TestSplitAssign:
    def test_books_each_part_and_records_the_credit(self, coa, lettings, owner):
        a, b, _ = lettings
        event = _queued()

        event, rows = assign_unmatched_credit_split(
            event_id=event.pk, parts=_parts((a, "50000"), (b, "30000")), actor=owner
        )

        assert event.status == CoopIpnStatus.RECORDED
        assert event.payment_id == rows[0].pk
        assert {r.reference for r in rows} == {TXN}
        assert len({r.split_group for r in rows}) == 1
        by_tenant = {
            t.pk: sum(r.amount for r in rows if r.tenant_id == t.pk) for t in (a, b)
        }
        assert by_tenant == {a.pk: Decimal("50000"), b.pk: Decimal("30000")}
        assert {(r.tenant_id, r.split_index, r.split_count) for r in rows} == {
            (a.pk, 1, 2), (b.pk, 2, 2),
        }
        assert all(r.split_total == Decimal("80000") for r in rows)
        assert all(r.payment_date == PAY_DATE for r in rows)
        assert AuditLog.objects.filter(action="credit.assign_split", object_id=event.pk).exists()

    def test_each_part_clears_its_tenants_oldest_arrears_first(self, coa, lettings):
        a, b, _ = lettings
        oct_, nov = _arrears(a, 10, "20000"), _arrears(a, 11, "30000")
        event = _queued()

        _, rows = assign_unmatched_credit_split(
            event_id=event.pk, parts=_parts((a, "50000"), (b, "30000"))
        )

        a_rows = sorted((r for r in rows if r.tenant_id == a.pk), key=lambda r: r.period_month)
        assert [(r.period_month, r.amount) for r in a_rows] == [
            (10, Decimal("20000")), (11, Decimal("30000")),
        ]
        assert all(r.split_index == 1 for r in a_rows), "the index numbers the tenancy, not the row"
        oct_.refresh_from_db()
        nov.refresh_from_db()
        assert oct_.balance == 0 and nov.balance == 0

    def test_a_void_returns_the_whole_credit_and_it_can_be_split_again(self, coa, lettings):
        a, b, c = lettings
        event = _queued()
        _, rows = assign_unmatched_credit_split(
            event_id=event.pk, parts=_parts((a, "50000"), (b, "30000"))
        )
        leg = next(r for r in rows if r.tenant_id == b.pk)

        found, unwound = requeueable_credit(leg)
        assert found.pk == event.pk and {r.pk for r in unwound} == {r.pk for r in rows}

        void_and_requeue_credit(leg, reason="wrong split")
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.UNMATCHED
        assert not _live().exists()

        # Same tenant again (a) plus a different one: the requeue generation
        # keeps the void rows' keys from swallowing the new booking.
        _, again = assign_unmatched_credit_split(
            event_id=event.pk, parts=_parts((a, "40000"), (c, "40000"))
        )
        assert sum(r.amount for r in _live()) == Decimal("80000")
        assert {r.tenant_id for r in again} == {a.pk, c.pk}

    def test_one_tenancy_alone_is_not_a_split(self, coa, lettings):
        a, _, _ = lettings
        with pytest.raises(ValueError, match="at least two"):
            assign_unmatched_credit_split(event_id=_queued("50000").pk, parts=_parts((a, "50000")))

    def test_parts_must_add_up_to_the_credit_and_nothing_is_booked(self, coa, lettings):
        a, b, _ = lettings
        event = _queued()
        with pytest.raises(ValueError, match="short by KES 1.00"):
            assign_unmatched_credit_split(
                event_id=event.pk, parts=_parts((a, "50000"), (b, "29999"))
            )
        event.refresh_from_db()
        assert event.status == CoopIpnStatus.UNMATCHED
        assert not Payment.objects.exists()

    def test_a_tenancy_twice_is_refused(self, coa, lettings):
        a, _, _ = lettings
        with pytest.raises(ValueError, match="only once"):
            assign_unmatched_credit_split(
                event_id=_queued().pk, parts=_parts((a, "40000"), (a, "40000"))
            )

    def test_a_zero_part_is_refused(self, coa, lettings):
        a, b, _ = lettings
        with pytest.raises(ValueError, match="greater than 0"):
            assign_unmatched_credit_split(
                event_id=_queued().pk, parts=_parts((a, "80000"), (b, "0"))
            )

    def test_a_credit_already_resolved_is_refused(self, coa, lettings):
        a, b, _ = lettings
        event = _queued()
        assign_unmatched_credit_split(event_id=event.pk, parts=_parts((a, "50000"), (b, "30000")))
        with pytest.raises(CreditAlreadyResolved):
            assign_unmatched_credit_split(
                event_id=event.pk, parts=_parts((a, "50000"), (b, "30000"))
            )
        assert sum(r.amount for r in _live()) == Decimal("80000")


class TestSplitAssignEndpoint:
    def _post(self, api, event, parts):
        return api.post(
            f"/api/unmatched-credits/{event.pk}/assign-split/",
            {"parts": [{"tenant": t.pk, "amount": a} for t, a in parts]},
            format="json",
        )

    def test_splits_sends_a_receipt_per_tenancy_and_leaves_the_queue(
        self, api, coa, lettings, receipts
    ):
        a, b, _ = lettings
        event = _queued()

        res = self._post(api, event, [(a, "50000.00"), (b, "30000.00")])

        assert res.status_code == 200, res.content
        assert "split between" in res.json()["detail"]
        assert api.get("/api/unmatched-credits/").json() == []
        sent = sorted((c.args[0], c.args[1]) for c in receipts.call_args_list)
        assert sent == sorted([(a.pk, "50000.00"), (b.pk, "30000.00")])

    def test_mismatched_total_is_a_400(self, api, coa, lettings):
        a, b, _ = lettings
        res = self._post(api, _queued(), [(a, "50000"), (b, "1")])
        assert res.status_code == 400
        assert "parts" in res.json()

    def test_unknown_tenant_is_a_404(self, api, coa, lettings):
        a, _, _ = lettings
        res = api.post(
            f"/api/unmatched-credits/{_queued().pk}/assign-split/",
            {"parts": [{"tenant": a.pk, "amount": "40000"}, {"tenant": 999999, "amount": "40000"}]},
            format="json",
        )
        assert res.status_code == 404

    def test_a_viewer_cannot_split(self, coa, lettings):
        a, b, _ = lettings
        viewer = get_user_model().objects.create_user(
            username="viewer", email="viewer@test.com", password="Str0ngPassw0rd!x",
            role=Role.VIEWER,
        )
        client = APIClient()
        client.force_authenticate(user=viewer)
        res = self._post(client, _queued(), [(a, "50000"), (b, "30000")])
        assert res.status_code == 403
        assert not Payment.objects.exists()
