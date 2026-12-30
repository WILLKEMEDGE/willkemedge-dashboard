"""
Celery tasks for the payments app.

Tasks:
  send_payment_confirmation  — SMS + email after every payment
  recalculate_all_statuses   — nightly unit status sweep
  generate_monthly_arrears   — 25th + 28th (+ 1st catch-up): create arrears records
  send_rent_reminders        — daily: SMS N days before each tenant's due day
  send_arrears_reminders     — daily: SMS on/after due day when rent unpaid
  send_monthly_statements    — 25th + 28th (+ 1st catch-up): statement PDF + summary SMS per tenant
  poll_bank_statement        — hourly fallback for banks without webhooks

Every tenant is invoiced a month ahead, and the two monthly jobs run on two
days because the two kinds of letting are invoiced on different ones: the 25th
for commercial tenants and the 28th for residential ones. Either way the invoice
carries next month's rent and this month's water, and the rent falls due on the
5th. The 1st runs both jobs again as a catch-up. Both jobs read each tenant's
month from ``billing_calendar.tenant_billing_period`` rather than deciding for
themselves — see that module for what else depends on it.

All tasks use bind=True + max_retries=3 with exponential backoff.
"""
import logging

from celery import shared_task
from django.db import models
from django.utils import timezone

from apps.common.task_retry import retry_later

from .billing_calendar import (
    billed_through,
    next_period,
    parse_period,
    period_end,
    period_start,
    tenant_billing_period,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Task 5.8 / 5.9 — payment confirmation (SMS + email)
# ---------------------------------------------------------------------------

def _notify_tenant_payment(tenant, amount, reference: str, payment_date) -> None:
    """Send the tenant an SMS + (if they have email) a rent-statement email.

    Shared by send_payment_confirmation (per-Payment) and send_deposit_receipt
    (per-deposit total, so a FIFO-split credit produces ONE receipt for the full
    amount rather than one per period chunk). Raises on failure so the caller
    can retry.
    """
    from django.conf import settings

    from . import messaging_switches
    from .notifications import (
        payment_sms_message,
        payment_statement_email_html,
        send_email,
        send_sms,
    )
    from .pdf_service import render_to_pdf
    from .statement_service import EMAIL_STATEMENT_MONTHS, build_statement

    # Master switch — see TENANT_NOTIFICATIONS_ENABLED in settings/base.py.
    # Returning cleanly (not raising) so the caller does not retry: the payment
    # itself is already recorded, and suppression is a deliberate state rather
    # than a failure to recover from.
    if not getattr(settings, "TENANT_NOTIFICATIONS_ENABLED", True):
        logger.info(
            "Receipt for tenant %s suppressed: TENANT_NOTIFICATIONS_ENABLED=false", tenant.id
        )
        return

    # Plain hyphen, not an en dash: any character outside GSM-7 forces the whole
    # SMS to UCS-2, which cuts the segment size from 160 chars to 70 and roughly
    # triples the billed parts on every receipt.
    unit_label = f"{tenant.unit.building.name} - {tenant.unit.label}"

    # Build the statement once — the SMS now carries the same five named totals
    # as the email receipt, so both channels agree.
    statement = build_statement(
        tenant, statement_date=payment_date, as_of=payment_date,
        months=EMAIL_STATEMENT_MONTHS,
    )

    msg = payment_sms_message(tenant.full_name, amount, unit_label, reference, statement)
    send_sms(tenant.phone, msg)

    if tenant.email and messaging_switches.can_send(messaging_switches.EMAIL):
        html = payment_statement_email_html(tenant.full_name, amount, reference, statement)
        attachments = []
        pdf = render_to_pdf("payments/statement_pdf.html", statement)
        if pdf:
            safe_name = tenant.full_name.replace(" ", "_")
            attachments.append((f"Rent_Statement_{safe_name}.pdf", pdf, "application/pdf"))
        send_email(
            tenant.email,
            f"Rent Statement – {tenant.unit.building.name} {tenant.unit.label}",
            html,
            attachments=attachments,
        )


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_payment_confirmation(self, payment_id: int) -> None:
    """Fire SMS + email to the tenant after a single payment is recorded."""
    from .models import Payment

    try:
        payment = Payment.objects.select_related(
            "tenant", "tenant__unit", "tenant__unit__building"
        ).get(pk=payment_id)
    except Payment.DoesNotExist:
        logger.error("send_payment_confirmation: Payment %s not found", payment_id)
        return

    ref = payment.reference or str(payment.id)
    try:
        _notify_tenant_payment(payment.tenant, payment.amount, ref, payment.payment_date)
    except Exception as exc:
        logger.warning("send_payment_confirmation retry %s: %s", self.request.retries, exc)
        return retry_later(self, exc, 60 * (2 ** self.request.retries))


@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def send_deposit_receipt(self, tenant_id: int, amount: str, reference: str, payment_date: str) -> None:
    """One tenant receipt for a full deposit (used by the IPN path, where a
    credit may be FIFO-split across several periods). `amount` is the total
    received; `payment_date` is an ISO date string."""
    import datetime as _dt
    from decimal import Decimal

    from apps.tenants.models import Tenant

    try:
        tenant = Tenant.objects.select_related("unit", "unit__building").get(pk=tenant_id)
    except Tenant.DoesNotExist:
        logger.error("send_deposit_receipt: Tenant %s not found", tenant_id)
        return

    try:
        pay_date = _dt.date.fromisoformat(payment_date[:10])
    except (ValueError, TypeError):
        pay_date = timezone.now().date()

    try:
        _notify_tenant_payment(tenant, Decimal(str(amount)), reference, pay_date)
    except Exception as exc:
        logger.warning("send_deposit_receipt retry %s: %s", self.request.retries, exc)
        return retry_later(self, exc, 60 * (2 ** self.request.retries))


@shared_task(bind=True, max_retries=3, default_retry_delay=120)
def send_unmatched_credit_alert(self, event_id: int) -> None:
    """Alert the admin and the director (SMS + email) when an IPN credit can't
    be auto-assigned and needs manual reconciliation (review item M1).

    Recipients: ADMIN_ALERT_* and DIRECTOR_ALERT_* together, deduplicated — the
    director carries the `owner` role, so he can clear the queue himself from
    Reconciliation without waiting on the admin. Unlike the reversal alert this
    is not a fallback chain: an unmatched credit is money already in the bank
    that nobody has been told about, so both contacts are notified."""
    from django.conf import settings

    from .models import CoopIpnEvent
    from .notifications import custom_email_html, send_email, send_sms

    try:
        event = CoopIpnEvent.objects.get(pk=event_id)
    except CoopIpnEvent.DoesNotExist:
        logger.error("send_unmatched_credit_alert: event %s not found", event_id)
        return

    if not getattr(settings, "ADMIN_ALERTS_ENABLED", True):
        logger.info(
            "send_unmatched_credit_alert: event %s suppressed, ADMIN_ALERTS_ENABLED=false",
            event_id,
        )
        return

    phones = {
        p for p in (
            getattr(settings, "ADMIN_ALERT_PHONE", ""),
            getattr(settings, "DIRECTOR_ALERT_PHONE", ""),
        ) if p
    }
    emails = {
        e for e in (
            getattr(settings, "ADMIN_ALERT_EMAIL", ""),
            getattr(settings, "DIRECTOR_ALERT_EMAIL", ""),
        ) if e
    }
    if not phones and not emails:
        logger.warning(
            "send_unmatched_credit_alert: no ADMIN_ALERT_*/DIRECTOR_ALERT_* contact set "
            "— alert skipped"
        )
        return

    sms_text = (
        f"Wilkem Edge: unmatched payment KES {event.amount} (ref {event.transaction_id}). "
        f"Reason: {event.detail}. Open Reconciliation in the dashboard to assign it."
    )
    email_body = (
        "A bank credit could not be automatically assigned to a tenant and needs review.\n\n"
        f"Amount: KES {event.amount}\n"
        f"Transaction ID: {event.transaction_id}\n"
        f"Payment Ref: {event.payment_ref}\n"
        f"Account: {event.account_number}\n"
        f"Reason: {event.detail}\n\n"
        f"Narration: {event.narration}\n\n"
        "Open Reconciliation in the dashboard to assign it to a tenant."
    )
    try:
        for phone in phones:
            send_sms(phone, sms_text)
        for email in emails:
            send_email(email, "Action needed: unmatched bank credit", custom_email_html(
                "Unmatched bank credit", email_body))
    except Exception as exc:
        logger.warning("send_unmatched_credit_alert retry %s: %s", self.request.retries, exc)
        return retry_later(self, exc, 120 * (2 ** self.request.retries))


@shared_task(bind=True, max_retries=2, default_retry_delay=300)
def send_daily_reconciliation(self, target_iso: str | None = None) -> None:
    """One-page summary of yesterday's IPN events emailed (and SMSed) to the
    admin + director. Wire up nightly via Render Cron Job or Celery Beat.

    `target_iso` (YYYY-MM-DD) lets the caller backfill a specific day; default
    is yesterday in the project timezone."""
    import datetime as _dt

    from django.conf import settings

    from .notifications import custom_email_html, send_email, send_sms
    from .reconciliation import (
        build_daily_reconciliation_summary,
        render_summary_sms,
        render_summary_text,
    )

    target = None
    if target_iso:
        try:
            target = _dt.date.fromisoformat(target_iso)
        except ValueError:
            logger.warning("send_daily_reconciliation: bad target_iso=%r — using yesterday", target_iso)

    summary = build_daily_reconciliation_summary(target)
    body = render_summary_text(summary)
    sms = render_summary_sms(summary)

    emails = {
        e for e in (
            getattr(settings, "ADMIN_ALERT_EMAIL", ""),
            getattr(settings, "DIRECTOR_ALERT_EMAIL", ""),
        ) if e
    }
    phones = {
        p for p in (
            getattr(settings, "ADMIN_ALERT_PHONE", ""),
            getattr(settings, "DIRECTOR_ALERT_PHONE", ""),
        ) if p
    }
    if not getattr(settings, "ADMIN_ALERTS_ENABLED", True):
        logger.info("send_daily_reconciliation: suppressed, ADMIN_ALERTS_ENABLED=false")
        return

    if not emails and not phones:
        logger.warning("send_daily_reconciliation: no recipients configured — skipping")
        return

    subject = f"Wilkem Edge — rent collections summary, {summary['date']}"
    html = custom_email_html(subject, body)

    try:
        for email in emails:
            send_email(email, subject, html)
        for phone in phones:
            send_sms(phone, sms)
    except Exception as exc:
        logger.warning("send_daily_reconciliation retry %s: %s", self.request.retries, exc)
        return retry_later(self, exc, 300 * (2 ** self.request.retries))


@shared_task(bind=True, max_retries=3, default_retry_delay=120)
def send_reversal_authorization_alert(self, event_id: int) -> None:
    """Alert the authorising director (Dr. Osoro) that the bank has notified a
    reversal, which must be authorized before any tenant payment is undone.

    Recipients: DIRECTOR_ALERT_PHONE / DIRECTOR_ALERT_EMAIL, falling back to the
    ADMIN_ALERT_* values so the alert always reaches someone."""
    from django.conf import settings

    from .models import CoopIpnEvent
    from .notifications import custom_email_html, send_email, send_sms

    try:
        event = CoopIpnEvent.objects.get(pk=event_id)
    except CoopIpnEvent.DoesNotExist:
        logger.error("send_reversal_authorization_alert: event %s not found", event_id)
        return

    # WARNING, not INFO: a reversal is money leaving the account. Suppression is
    # safe in that nothing is auto-undone, but nobody learns one is waiting, so
    # this must be loud in the logs.
    if not getattr(settings, "ADMIN_ALERTS_ENABLED", True):
        logger.warning(
            "send_reversal_authorization_alert: event %s SUPPRESSED by "
            "ADMIN_ALERTS_ENABLED=false — a reversal of KES %s is awaiting "
            "authorization and nobody has been notified",
            event_id, event.amount,
        )
        return

    phone = getattr(settings, "DIRECTOR_ALERT_PHONE", "") or getattr(settings, "ADMIN_ALERT_PHONE", "")
    email = getattr(settings, "DIRECTOR_ALERT_EMAIL", "") or getattr(settings, "ADMIN_ALERT_EMAIL", "")
    if not phone and not email:
        logger.warning("send_reversal_authorization_alert: no director/admin contact set — alert skipped")
        return

    sms_text = (
        f"Wilkem Edge: bank REVERSAL of KES {event.amount} (ref {event.transaction_id}) "
        f"requires your authorization. No tenant payment has been undone. "
        f"Please review in the dashboard."
    )
    email_body = (
        "The bank has notified a REVERSAL on the collection account. It has NOT been "
        "applied — a tenant's recorded payment will only be undone after you authorize it.\n\n"
        f"Amount: KES {event.amount}\n"
        f"Transaction ID: {event.transaction_id}\n"
        f"Payment Ref: {event.payment_ref}\n"
        f"Account: {event.account_number}\n"
        f"Detail: {event.detail}\n\n"
        f"Narration: {event.narration}\n\n"
        "To authorize: open the dashboard (Admin → Co-op IPN events, filter "
        "'Reversal — awaiting authorization') and confirm the reversal."
    )
    try:
        if phone:
            send_sms(phone, sms_text)
        if email:
            send_email(email, "AUTHORIZATION NEEDED: bank reversal", custom_email_html(
                "Bank reversal — authorization required", email_body))
    except Exception as exc:
        logger.warning("send_reversal_authorization_alert retry %s: %s", self.request.retries, exc)
        return retry_later(self, exc, 120 * (2 ** self.request.retries))


# ---------------------------------------------------------------------------
# Task 5.7 — bank polling fallback (runs hourly via Celery Beat)
# ---------------------------------------------------------------------------

@shared_task(bind=True, max_retries=2)
def poll_bank_statement(self) -> None:
    """
    Backfill safety net for the Co-op IPN feed (review item M4).

    IPN has no replay once Co-op's delivery retries are exhausted, so if the
    endpoint is down past their window those credits are lost. This task is the
    intended fallback: poll Co-op Connect `/Enquiry/AccountTransactions/1.0.0`
    and reconcile any credit not already captured as a CoopIpnEvent.

    Stub for now — needs Co-op Connect OAuth credentials (separate enrolment
    from IPN). Skips quietly until those are configured.
    """
    from django.conf import settings

    consumer_key = getattr(settings, "COOP_CONNECT_CONSUMER_KEY", "")
    if not consumer_key:
        logger.debug("poll_bank_statement: Co-op Connect not configured — skipping backfill")
        return

    # TODO (Phase 3): implement Co-op Connect AccountTransactions backfill.
    # Pattern:
    #   1. OAuth client_credentials → bearer token
    #   2. Fetch transactions since last_poll_ts (store in cache/DB)
    #   3. For each credit: skip if CoopIpnEvent.objects.filter(transaction_id=ref).exists()
    #   4. Else reconcile via the same path as CoopIpnView
    #   5. Update last_poll_ts
    logger.info("poll_bank_statement: stub executed — wire up Co-op Connect client here")


# ---------------------------------------------------------------------------
# Nightly jobs — unit status sweep + monthly arrears
# ---------------------------------------------------------------------------

@shared_task
def recalculate_all_statuses() -> None:
    """
    Nightly at 00:30 EAT. Recalculate every occupied unit's status
    based on current-month payments to catch anything missed intraday.

    A tenant who has given notice still holds the unit until they move out —
    the same "current tenant" every other occupancy check uses. This sweep used
    to look for ACTIVE alone, so the first night after notice was given it
    marked the unit vacant: MCF12 read Vacant from 22 Sept 2026 while Sidai was
    still in it and still being billed. A unit it has wrongly vacated is
    re-examined too, or that mistake would never be undone.

    The other units of a combined space hold no tenancy of their own; they
    mirror their head and are kept in step with it here rather than vacated.
    """
    from decimal import Decimal

    from django.db.models import Exists, OuterRef, Q

    from apps.buildings.models import Unit, UnitStatus
    from apps.buildings.services import recalculate_unit_status
    from apps.tenants.models import Tenant, TenantStatus

    from .services import expected_vat_for, rent_payments_for

    current = [TenantStatus.ACTIVE, TenantStatus.NOTICE_GIVEN]
    now = timezone.now()
    has_tenant = Tenant.objects.filter(unit=OuterRef("pk"), status__in=current)
    heads = (
        Unit.objects.filter(combined_into__isnull=True)
        .filter(~Q(status=UnitStatus.VACANT) | Exists(has_tenant))
        .select_related("building")
    )
    updated = 0

    for unit in heads:
        tenant = Tenant.objects.filter(unit=unit, status__in=current).first()
        if not tenant:
            unit.status = UnitStatus.VACANT
            unit.save(update_fields=["status", "updated_at"])
            updated += 1
            continue
        if unit.status == UnitStatus.VACANT:
            # recalculate_unit_status will not touch a vacant unit; a unit with
            # a current tenant is occupied before it is anything else.
            unit.status = UnitStatus.OCCUPIED_UNPAID
            unit.save(update_fields=["status", "updated_at"])

        # Only non-void RENT settles rent, and a commercial tenant's obligation
        # includes the VAT they actually pay — same basis as _update_arrears.
        total_paid = rent_payments_for(tenant, now.month, now.year).aggregate(
            total=models.Sum("amount")
        )["total"] or Decimal("0")
        obligation = tenant.monthly_rent + expected_vat_for(tenant, tenant.monthly_rent)

        recalculate_unit_status(unit, total_paid, obligation=obligation)
        updated += 1

    # Unit.save mirrors a head's status onto its space only when the head's
    # status changes; a member that drifted while the head stood still is
    # brought back here.
    for head in Unit.objects.filter(combined_units__isnull=False).distinct():
        head.combined_units.exclude(status=head.status).update(status=head.status)

    logger.info("recalculate_all_statuses: updated %d units", updated)


def billable_active_tenants(*select_related: str):
    """Current tenants who are actually charged rent.

    The monthly rent run, both reminder jobs and the statement run all walk
    these. "Current" includes a tenant who has given notice: they hold the unit
    and owe rent until they leave. Walking ACTIVE alone stopped billing them the
    day notice was recorded — no rent raised for their last month, no reminder,
    no statement — and their payments fell into the unmatched queue. How far a
    notice tenant is billed is ``last_billable_period``'s job, not this filter's.

    A caretaker housed rent-free as part of their job is active
    and does occupy a unit, so without this filter each of those four jobs would
    treat them as a letting: a 0.00 arrears row raised every month, a reminder
    SMS chasing it, and a statement email for a balance that does not exist.

    One definition, four callers — see ``Tenant.is_billable``.
    """
    from apps.tenants.models import CURRENT_STATUSES, Tenant

    return Tenant.objects.filter(
        status__in=CURRENT_STATUSES, is_billable=True
    ).select_related(*select_related)


def billing_floor() -> tuple[int, int] | None:
    """The first month the books charge rent for — the month after cutover.

    Each tenant's opening position carries everything owed up to the changeover,
    so rent accrues from the month after it. Without this floor, catching up
    would walk back to each tenant's move-in and re-bill years that the opening
    balance already settled.

    The cutover is the earliest month of anybody's opening position: an Arrears
    row marked ``OPENING_MARKER`` or an earlier row of the same tenant (the
    go-live load's June rows — see ``ledger.posting._is_opening``). The go-live
    journal entries (``opening_ar``, ``opening_deposit``) are read too, so a
    database whose opening rows were never marked still finds its cutover.

    None when there is no opening position at all (a fresh install), in which
    case each tenant is simply billed from their move-in month.
    """
    from django.db.models import Exists, OuterRef, Q

    from apps.ledger.models import JournalEntry

    from .models import Arrears
    from .monthly_ledger import OPENING_MARKER

    marked_later = Arrears.objects.filter(
        Q(period_year__gt=OuterRef("period_year"))
        | Q(period_year=OuterRef("period_year"), period_month__gte=OuterRef("period_month")),
        tenant_id=OuterRef("tenant_id"),
        waive_notes__contains=OPENING_MARKER,
    )
    candidates = []
    first_opening_row = (
        Arrears.objects.filter(Exists(marked_later))
        .order_by("period_year", "period_month")
        .values_list("period_year", "period_month")
        .first()
    )
    if first_opening_row:
        candidates.append(first_opening_row)
    go_live = (
        JournalEntry.objects.filter(source_type__in=("opening_ar", "opening_deposit"))
        .order_by("date")
        .values_list("date", flat=True)
        .first()
    )
    if go_live:
        candidates.append((go_live.year, go_live.month))
    return next_period(*min(candidates)) if candidates else None


def first_billable_period(tenant, floor) -> tuple[int, int] | None:
    """The first month this tenant should be charged rent for.

    Whichever is later of their first rent month — the move-in month unless the
    letting was agreed to start paying later, since nobody owes rent for a
    month they had no keys — and the books' billing floor.
    """
    from .books import opening_for

    bounds = [b for b in (floor, tenant.first_rent_period) if b]
    opening = opening_for(tenant)
    if opening is not None:
        # A restarted account is never billed for a month before its books.
        bounds.append((opening.books_year, opening.books_month))
    return max(bounds) if bounds else None


def last_billable_period(tenant) -> tuple[int, int] | None:
    """The last month this tenant is charged rent for, or None if open-ended.

    A tenant on notice is billed up to and including the month of their
    intended move-out date: someone leaving on 30 October owes October but must
    not be invoiced November on the 28th. A part month is billed in full, as it
    is for a move-in — prorating is the landlord's call, made on the tenant's
    account, not by the run.
    """
    from apps.tenants.models import TenantStatus

    leaving = tenant.intended_move_out_date
    if tenant.status == TenantStatus.NOTICE_GIVEN and leaving:
        return (leaving.year, leaving.month)
    return None


def periods_due(tenant, floor, through: tuple[int, int]):
    """Every (year, month) this tenant should have been billed, oldest first."""
    cursor = first_billable_period(tenant, floor)
    if cursor is None:
        return
    last = last_billable_period(tenant)
    if last is not None:
        through = min(through, last)
    while cursor <= through:
        yield cursor
        cursor = next_period(*cursor)


def raise_due_periods(tenant, *, today=None, floor=None) -> tuple[int, int]:
    """Raise every month this tenant is short of. Returns (raised, drew on credit).

    The body of :func:`generate_monthly_arrears`, one tenant at a time, so a
    command that changes how one letting is billed can bring just that letting
    up to date rather than running the whole roster.
    """
    from django.db import transaction

    from .credits import apply_account_credits
    from .models import Arrears
    from .services import apply_available_credit, expected_vat_for

    today = today or timezone.localdate()
    floor = floor if floor is not None else billing_floor()
    created = 0
    credited = 0

    # Per tenant, not per run: the two cycles are a month apart, so the same
    # 25 August run raises September for the arcade and stops at August for
    # everybody else. A quarterly letting runs on to the end of its quarter.
    through = billed_through(tenant, today)
    have = set(
        Arrears.objects.filter(tenant=tenant)
        .values_list("period_year", "period_month")
    )
    expected_vat = expected_vat_for(tenant, tenant.monthly_rent)

    for year, month in periods_due(tenant, floor, through):
        if (year, month) in have:
            continue
        arrears = Arrears.objects.create(
            tenant=tenant,
            period_month=month,
            period_year=year,
            expected_rent=tenant.monthly_rent,
            expected_vat=expected_vat,
            amount_paid=0,
            balance=tenant.monthly_rent + expected_vat,
            is_cleared=False,
        )
        created += 1
        # Oldest period first, so banked credit pays down the earliest debt:
        # overpaid rent first, then the tenant's numbered credits (Add
        # Credit) that are not on hold.
        before = arrears.credit_applied
        apply_available_credit(arrears)
        try:
            # A credit that cannot post must not stop the month being
            # raised for everyone else; it is logged and stays available
            # for the next run or for the owner to apply.
            with transaction.atomic():
                apply_account_credits(arrears)
        except Exception:  # noqa: BLE001
            logger.exception(
                "generate_monthly_arrears: could not apply account credit to arrears #%s",
                arrears.pk,
            )
        arrears.refresh_from_db()
        if arrears.credit_applied != before:
            credited += 1
    return created, credited


@shared_task
def generate_monthly_arrears() -> int:
    """
    Creates the Arrears records every active tenant is missing.

    Runs on the 25th and the 28th, ahead of each statement run, and raises
    whichever month each tenant's own run day has reached:

      * A COMMERCIAL tenant is billed on the 25th for the month ahead — 25
        September raises October — so the VAT invoice that goes out the same
        morning states an October the ledger has actually charged.
      * A RESIDENTIAL tenant is billed on the 28th for the month ahead. The
        25th run raises nothing new for them; their next month is not due to
        be raised for three more days.

    It runs again on the 1st as a catch-up: a statement cannot state a month
    that has not been raised, so a failed 25th or 28th has to be repaired
    before the rent falls due on the 5th. Every run bills every month a tenant
    is short of, so a missed trigger is a delay rather than a write-off.

    A period raised in advance is charged, not overdue. Nothing that reports
    debt counts it: the rent roll, the aging table and the unit-status sweep all
    stop at the current calendar month. See billing_calendar.

    The period is raised at the FULL obligation — base rent plus VAT for a
    commercial unit, since that is the figure the tenant actually pays — and any
    credit the tenant has banked from an earlier overpayment is drawn down
    against it, so a prepaying tenant is not billed twice.

    It bills every month a tenant is short of, not just the current one. There
    is no Celery beat in production — a free external scheduler calls the cron
    endpoint (see cron_views) — so a missed or failed trigger used to drop that
    month's rent permanently: the task only ever looked at ``now``, and the
    following month's run would not go back for it. August 2026 was never raised
    for 54 of 82 active tenants, and 10 tenants who moved in after the last run
    had never been billed at all, leaving them invisible to the arrears report
    and the reminders. Catching up makes a missed trigger a delay rather than a
    write-off.

    Returns the number of rows raised, so the cron endpoint's response says what
    actually happened.
    """

    today = timezone.localdate()
    floor = billing_floor()
    created = 0
    credited = 0
    for tenant in billable_active_tenants("unit"):
        raised, drew = raise_due_periods(tenant, today=today, floor=floor)
        created += raised
        credited += drew

    logger.info(
        "generate_monthly_arrears: created %d new arrears records (%d drew on credit)",
        created, credited,
    )
    return created


# ---------------------------------------------------------------------------
# Rent reminders (Feature 5) — SMS N days before each tenant's due day
# ---------------------------------------------------------------------------

@shared_task
def send_rent_reminders() -> int:
    """
    Daily at 08:00 EAT. Send each active tenant a rent-reminder SMS when their
    rent due date is within RENT_REMINDER_LEAD_DAYS days.

    Idempotent: one reminder per tenant per period, keyed by dedupe_key, so
    re-running the job (or a missed-then-recovered scheduler) never double-sends.
    The Africa's Talking delivery receipt is persisted on the notification by
    dispatch_notification.
    """
    import calendar
    from datetime import date

    from django.conf import settings

    from .models import NotificationChannel, NotificationStatus, TenantNotification
    from .notification_services import dispatch_notification
    from .notification_templates import get_template

    lead_days = int(getattr(settings, "RENT_REMINDER_LEAD_DAYS", 3))
    today = timezone.localdate()
    last_day = calendar.monthrange(today.year, today.month)[1]
    template = get_template("rent_reminder")
    sent = 0

    active = billable_active_tenants("unit", "unit__building")
    for tenant in active:
        if not tenant.unit_id or not tenant.phone:
            continue
        # Clamp the due day to the current month's length (e.g. 31 → 30 / 28).
        due_day = min(int(tenant.due_day or 5), last_day)
        due_date = date(today.year, today.month, due_day)
        days_until = (due_date - today).days
        if not 0 <= days_until <= lead_days:
            continue
        # Nothing is billed after a notice tenant's move-out month, so there
        # is no rent to remind them of.
        last = last_billable_period(tenant)
        if last is not None and (due_date.year, due_date.month) > last:
            continue

        dedupe_key = f"rent_reminder:{tenant.id}:{due_date:%Y-%m}"
        if TenantNotification.objects.filter(dedupe_key=dedupe_key).exists():
            continue

        notification = TenantNotification.objects.create(
            tenant=tenant,
            channel=NotificationChannel.SMS,
            subject=template["subject"],
            body=template["body"],
            template_key="rent_reminder",
            dedupe_key=dedupe_key,
            status=NotificationStatus.PENDING,
        )
        dispatch_notification(notification)
        notification.refresh_from_db()
        if notification.status == NotificationStatus.SENT:
            sent += 1

    logger.info("send_rent_reminders: sent %d reminders (lead=%d days)", sent, lead_days)
    return sent


# ---------------------------------------------------------------------------
# Arrears reminders (Feature 6) — SMS on/after due day when rent is unpaid
# ---------------------------------------------------------------------------

@shared_task
def send_arrears_reminders() -> int:
    """
    Daily at 09:00 EAT. Send an overdue-rent SMS to each active tenant whose
    rent for the current period is still unpaid once their due day has passed.

    Unpaid is sourced from the canonical Arrears row for the current period
    (so the figure matches the tenant statement). One reminder per tenant per
    period via dedupe_key — re-running the job never double-sends.
    """
    import calendar
    from datetime import date

    from .models import (
        Arrears,
        NotificationChannel,
        NotificationStatus,
        TenantNotification,
    )
    from .notification_services import dispatch_notification
    from .notification_templates import get_template

    today = timezone.localdate()
    last_day = calendar.monthrange(today.year, today.month)[1]
    template = get_template("rent_overdue")
    sent = 0

    active = billable_active_tenants("unit", "unit__building")
    for tenant in active:
        if not tenant.unit_id or not tenant.phone:
            continue
        due_day = min(int(tenant.due_day or 5), last_day)
        due_date = date(today.year, today.month, due_day)
        if today < due_date:
            continue  # rent not due yet this period

        arrears = Arrears.objects.filter(
            tenant=tenant,
            period_month=today.month,
            period_year=today.year,
            is_cleared=False,
        ).first()
        if not arrears or arrears.balance <= 0:
            continue  # nothing outstanding for the current period

        dedupe_key = f"rent_overdue:{tenant.id}:{due_date:%Y-%m}"
        if TenantNotification.objects.filter(dedupe_key=dedupe_key).exists():
            continue

        notification = TenantNotification.objects.create(
            tenant=tenant,
            channel=NotificationChannel.SMS,
            subject=template["subject"],
            body=template["body"],
            template_key="rent_overdue",
            dedupe_key=dedupe_key,
            status=NotificationStatus.PENDING,
        )
        dispatch_notification(notification)
        notification.refresh_from_db()
        if notification.status == NotificationStatus.SENT:
            sent += 1

    logger.info("send_arrears_reminders: sent %d arrears reminders", sent)
    return sent


# ---------------------------------------------------------------------------
# Monthly rent statements — emailed PDF, one per tenant
# ---------------------------------------------------------------------------

def _statement_target(period_iso: str | None):
    """Resolve ``(as_at, period)`` for a statement run.

    ``as_at`` is the date printed on the statement — when it was drawn.
    ``period`` is the month it is *about*, which is not the month ``as_at``
    falls in for a commercial tenant: their statement drawn on 25 August 2026
    is the September 2026 one.

    A ``period`` of ``None`` means "each tenant's own month", which is what the
    scheduled run wants — the roster is on two cycles and one run serves both.
    Only an explicit ``YYYY-MM`` pins every tenant to the same month, because
    re-issuing a closed month is a deliberate instruction about which month.

    Accepts:
      * nothing       — today, each tenant on their own cycle. The scheduled run.
      * ``YYYY-MM``   — re-issue that month for everyone. Dated its last day, or
                        today when the month has not closed yet, since a
                        statement cannot honestly be drawn on a date that has
                        not happened.
      * ``YYYY-MM-DD``— run as though it were that date, cycle rules and all.
    """
    import datetime as _dt

    today = timezone.localdate()
    if not period_iso:
        return today, None
    try:
        if len(period_iso) == 7:
            period = parse_period(period_iso)
            return min(period_end(period), today), period
        return _dt.date.fromisoformat(period_iso[:10]), None
    except (ValueError, TypeError):
        logger.warning(
            "send_monthly_statements: bad period=%r — using today", period_iso
        )
        return today, None


@shared_task
def send_monthly_statements(period_iso: str | None = None) -> dict:
    """
    Email every active tenant their rent statement with the PDF attached.

    Runs on the 25th and the 28th, and each tenant is sent the month THEIR run
    day has reached: a commercial tenant gets October on 25 September and a
    residential tenant gets October on 28 September, each with September's
    water and each due 5 October. `billing_calendar.tenant_billing_period`
    works out which.

    One run therefore serves both kinds of letting and no run sends twice,
    because the dedupe key is the month STATED. On 25 September a residential
    tenant is still on September, which went out on 28 August, so they are
    skipped; on 28 September a commercial tenant is on October, which went out
    on the 25th, so they are skipped. The catch-up run on the 1st finds
    everyone already sent unless one of those days failed. Nobody has to
    reason about who a given day's run is "for".

    A tenant whose meter has been read before but has no reading for the
    month their invoice carries water for is still sent the invoice — rent
    cannot wait on a meter — and is listed under ``missing_water`` so the
    office can enter the reading. It then appears on the following invoice.

    Schedule this *after* `monthly-arrears` on the same morning: that job is
    what raises the month's rent, and a statement sent before it has run states
    a balance with the stated month missing from it.

    Idempotent per tenant per month via dedupe_key, so re-running the job — or a
    scheduler that fires twice — does not send the same statement again. A
    tenant whose send *failed* is retried on a re-run, which is the whole point
    of keeping the failures on record.

    Tenants with no email address are counted, not recorded: most of the roster
    has no address on file yet, and writing a failure row for each of them every
    month would bury the real failures.

    Every tenant with a phone number is also texted the statement summary —
    including the many with no email, for whom the SMS is the only copy. The SMS
    has its own dedupe key, so one that failed is retried on a re-run even when
    the email already went. STATEMENT_SMS_ENABLED switches the SMS off on its
    own, without stopping the email.

    Returns per-outcome counts, which the cron endpoint echoes in its response so
    the scheduler's log says what actually happened.
    """
    from .billing_calendar import previous_period
    from .meter_service import missing_usage_reading
    from .models import NotificationStatus, TenantNotification
    from .statement_delivery import (
        open_mail_connection,
        send_tenant_statement,
        send_tenant_statement_sms,
        statement_dedupe_key,
        statement_sms_dedupe_key,
    )

    as_at, forced_period = _statement_target(period_iso)
    counts = {
        "sent": 0, "failed": 0, "skipped": 0, "no_email": 0,
        "sms_sent": 0, "sms_failed": 0, "sms_skipped": 0, "no_phone": 0,
        "as_at": as_at.isoformat(),
        # Which months this run emailed, and how many tenants each. A single
        # "period" cannot describe a mixed roster: the 25 September run states
        # October for the arcade and September (already sent) for the houses.
        "periods": {},
        # Units invoiced without the water reading their invoice was due to
        # carry. The invoice still goes; the reading is owed.
        "missing_water": [],
        # Tenants on notice whose invoice month is after the month they leave:
        # nothing is billed for it, so no invoice goes either.
        "past_move_out": 0,
    }

    def _already_sent(key):
        return TenantNotification.objects.filter(
            dedupe_key=key, status=NotificationStatus.SENT
        ).exists()

    tenants = billable_active_tenants("unit", "unit__building")
    with open_mail_connection() as mail:
        for tenant in tenants:
            if not tenant.unit_id:
                counts["no_email"] += 1
                counts["no_phone"] += 1
                continue

            period = forced_period or tenant_billing_period(tenant, as_at)
            last = last_billable_period(tenant)
            if not forced_period and last is not None and period > last:
                counts["past_move_out"] += 1
                continue
            email_key = statement_dedupe_key(tenant.id, period_start(period))
            sms_key = statement_sms_dedupe_key(tenant.id, period_start(period))
            if (
                # Once per invoice: a tenant already reached on either
                # channel was flagged by the run that reached them.
                not (_already_sent(email_key) or _already_sent(sms_key))
                and missing_usage_reading(tenant, previous_period(*period))
            ):
                counts["missing_water"].append(tenant.unit.label)

            if not tenant.email:
                counts["no_email"] += 1
            else:
                label = f"{period[0]:04d}-{period[1]:02d}"
                counts["periods"][label] = counts["periods"].get(label, 0) + 1

                # Dedupe on the month the statement is *about*, not the day it
                # was drawn. Keyed on the send date, the residential run on 1
                # September and the commercial run on 25 August would both land
                # in the month they fired in, and the two cycles would collide.
                key = email_key
                if _already_sent(key):
                    counts["skipped"] += 1
                else:
                    notification = send_tenant_statement(
                        tenant, statement_date=as_at, period=period, dedupe_key=key,
                        connection=mail,
                    )
                    if notification.status == NotificationStatus.SENT:
                        counts["sent"] += 1
                    else:
                        counts["failed"] += 1

            if not tenant.phone:
                counts["no_phone"] += 1
                continue
            if _already_sent(sms_key):
                counts["sms_skipped"] += 1
                continue
            sms = send_tenant_statement_sms(
                tenant, statement_date=as_at, period=period, dedupe_key=sms_key,
            )
            if sms.status == NotificationStatus.SENT:
                counts["sms_sent"] += 1
            else:
                counts["sms_failed"] += 1

    logger.info(
        "send_monthly_statements (as at %s): email %d sent %s, %d failed, "
        "%d already sent, %d with no email; SMS %d sent, %d failed, "
        "%d already sent, %d with no phone; %d missing a water reading %s",
        as_at, counts["sent"], counts["periods"] or "{}", counts["failed"],
        counts["skipped"], counts["no_email"], counts["sms_sent"],
        counts["sms_failed"], counts["sms_skipped"], counts["no_phone"],
        len(counts["missing_water"]), counts["missing_water"],
    )
    return counts
