"""Clear a Reconciliation entry whose money was already recorded by hand.

A bank credit stays UNMATCHED in Reconciliation when its money was booked some
other way, for example with Split payment because the queue can only assign to
one tenant. Assigning it would book the money twice. This links the credit to
the payments that already record it and marks it recorded. Nothing is booked,
voided or re-posted. See ``link_credit_to_payments``.

The preview runs the real change inside a transaction and rolls it back, so the
preview shows the actual outcome. ``--apply`` keeps it.

    python manage.py link_recorded_credit --event 456 --payments 710,711
    python manage.py link_recorded_credit --event 456 --payments 710,711 --apply
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction

from apps.payments.models import CoopIpnEvent, Payment
from apps.payments.services import (
    CreditAlreadyResolved,
    CreditLinkError,
    link_credit_to_payments,
)


class _Preview(Exception):
    """Raised to roll the preview back."""


class Command(BaseCommand):
    help = "Link an unmatched bank credit to payments that already record it."

    def add_arguments(self, parser):
        parser.add_argument("--event", type=int, required=True, help="CoopIpnEvent id.")
        parser.add_argument(
            "--payments", required=True, help="Comma-separated payment ids, e.g. 710,711."
        )
        parser.add_argument("--reason", default="", help="Why, for the audit log.")
        parser.add_argument("--apply", action="store_true", help="Keep it. Default is a preview.")

    def handle(self, *args, **opts):
        try:
            ids = [int(x) for x in opts["payments"].split(",") if x.strip()]
        except ValueError as exc:
            raise CommandError("--payments must be comma-separated ids.") from exc
        reason = opts["reason"] or "Already recorded by hand; cleared from Reconciliation"

        event = CoopIpnEvent.objects.filter(pk=opts["event"]).first()
        if event is None:
            raise CommandError(f"No bank credit with id {opts['event']}.")
        self.stdout.write(
            f"Credit #{event.pk} {event.transaction_id}  KES {event.amount:,.2f}  "
            f"[{event.status}]  {event.narration[:60]}"
        )
        for p in Payment.objects.filter(pk__in=ids).select_related("tenant").order_by("pk"):
            self.stdout.write(
                f"  payment #{p.pk}  {p.tenant}  KES {p.amount:,.2f}  "
                f"{p.period_month}/{p.period_year}  ref={p.reference or '-'}  "
                f"split={p.split_group[:8] or '-'}{'  VOID' if p.voided_at else ''}"
            )

        try:
            with db_transaction.atomic():
                event, rows = link_credit_to_payments(
                    event_id=event.pk, payment_ids=ids, reason=reason
                )
                self.stdout.write(self.style.SUCCESS(
                    f"\nCredit #{event.pk} -> {event.status}, linked to payment #{event.payment_id}"
                ))
                for p in rows:
                    self.stdout.write(
                        f"  payment #{p.pk}  ref={p.reference}  "
                        f"split={p.split_group[:8] or '-'} {p.split_index or ''}/{p.split_count or ''}"
                    )
                if not opts["apply"]:
                    raise _Preview
        except _Preview:
            self.stdout.write(self.style.WARNING("\nNothing written. Re-run with --apply to keep it."))
        except (CreditAlreadyResolved, CreditLinkError) as exc:
            raise CommandError(str(exc)) from exc
