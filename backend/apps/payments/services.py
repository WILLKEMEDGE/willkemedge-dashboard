"""
Payment processing service.

Records a payment, creates an immutable Transaction (with tax applied via
tax_service), updates/creates the arrears record for the period, and
recalculates the tenant's unit status.

Tax logic lives exclusively in tax_service.py — this module never hardcodes
rates or classification rules.
"""
import uuid
from decimal import Decimal

from django.db import IntegrityError, models, transaction
from django.utils import timezone

from apps.buildings.models import UnitClassification
from apps.buildings.services import recalculate_unit_status

from .models import Arrears, Payment, PaymentMode, PaymentType, Transaction
from .tax_service import calculate_tax, split_tax_inclusive

ZERO = Decimal("0")

#: Only rent discharges a rent obligation. A security deposit is a refundable
#: liability and a late fee is separate income — neither is rent, and counting
#: them used to mark a tenant's rent "paid" when no rent had been received.
SETTLES_RENT = (PaymentType.RENT,)


class IdempotencyConflict(Exception):
    """A replayed idempotency key describes a *different* payment.

    Raised instead of silently returning the stored record, which used to hand
    tenant B a `201 Created` carrying tenant A's payment while B's cash was
    never recorded at all.
    """

    def __init__(self, existing: Payment, message: str):
        self.existing = existing
        super().__init__(message)


class RentBeforeFirstMonth(ValueError):
    """Rent booked to a month before the tenant's first rent month."""

    def __init__(self, tenant, period: tuple[int, int]):
        first_year, first_month = tenant.first_rent_period
        super().__init__(
            f"{tenant.full_name}'s rent starts {first_month}/{first_year}; "
            f"rent cannot be booked to {period[1]}/{period[0]}."
        )


def _generate_transaction_id() -> str:
    """Return a unique, traceable transaction ID: TXN-<16 hex chars>."""
    return f"TXN-{uuid.uuid4().hex[:16].upper()}"


def expected_vat_for(tenant, base_rent: Decimal) -> Decimal:
    """VAT owed on top of a BUSINESS unit's base rent; zero for residential.

    Zero, too, for a letting marked ``vat_exempt``.

    `Tenant.monthly_rent` / `Arrears.expected_rent` hold the VAT-EXCLUSIVE rent
    for commercial units (see import_matasia), while cash received is
    VAT-INCLUSIVE. This is the bridge between the two.
    """
    base = Decimal(str(base_rent or 0))
    if base <= 0 or getattr(tenant, "vat_exempt", False):
        return ZERO
    classification = getattr(getattr(tenant, "unit", None), "classification", None)
    if classification != UnitClassification.BUSINESS:
        return ZERO
    return calculate_tax(base, UnitClassification.BUSINESS).tax_amount


def rent_payments_for(tenant, period_month: int, period_year: int):
    """Live (non-void) rent payments that settle one period's obligation."""
    return Payment.objects.filter(
        tenant=tenant,
        period_month=period_month,
        period_year=period_year,
        payment_type__in=SETTLES_RENT,
        voided_at__isnull=True,
    )


def _source_to_payment_mode(source: str) -> str:
    """Map PaymentSource values to PaymentMode values (case-insensitive)."""
    mapping = {
        "mpesa": PaymentMode.MPESA,
        "bank": PaymentMode.BANK,
        "cash": PaymentMode.CASH,
        "cheque": PaymentMode.CHEQUE,
    }
    return mapping.get(source.lower(), PaymentMode.CASH)


def process_payment(
    *,
    tenant,
    amount: Decimal,
    payment_date,
    period_month: int,
    period_year: int,
    source: str = "cash",
    reference: str = "",
    notes: str = "",
    idempotency_key: str = "",
    payment_type: str = PaymentType.RENT,
    created_by=None,
    split: dict | None = None,
) -> Payment:
    """
    Record a payment, compute VAT, persist a Transaction, and update arrears.

    ``split`` carries the ``split_*`` fields when this row is one part of a
    payment shared across tenancies (see ``record_split_payment``).

    Flow
    ----
    1. Read unit.classification from the tenant's current unit.
    2. Run calculate_tax(base_amount, classification) — no rates hardcoded here.
    3. Create immutable Payment record (base amount, as before).
    4. Create immutable Transaction record (all tax fields stored at write time).
    5. Update/create Arrears for the period.
    6. Recalculate unit status.

    Returns the Payment instance (callers can follow .transaction for tax data).

    Idempotency
    -----------
    When ``idempotency_key`` is non-blank, this call is treated as a single,
    de-duplicated payment: a genuine re-submission with the same key returns the
    already-recorded Payment instead of double-booking (and double-reducing
    arrears). The key is scoped to the TENANT and enforced by a partial unique
    constraint at the DB level, so concurrent retries that both pass the
    pre-check are still caught via IntegrityError. FIFO allocation passes a
    per-chunk key derived from the bank transaction id (see
    `allocate_payment_fifo`), so a replayed credit is de-duplicated there too.

    A stored payment only counts as "the same payment" if the amount and date
    match too. Anything else is a key collision — two different receipts sharing
    a reference — and raises `IdempotencyConflict` rather than silently
    discarding the second one.
    """
    if idempotency_key:
        existing = _existing_for_key(tenant, idempotency_key, amount, payment_date)
        if existing:
            return existing
    try:
        return _process_payment_atomic(
            tenant=tenant,
            amount=amount,
            payment_date=payment_date,
            period_month=period_month,
            period_year=period_year,
            source=source,
            reference=reference,
            notes=notes,
            idempotency_key=idempotency_key,
            payment_type=payment_type,
            created_by=created_by,
            split=split,
        )
    except IntegrityError:
        # A concurrent retry won the race and inserted the row first; return it
        # rather than surfacing the constraint violation.
        if idempotency_key:
            existing = _existing_for_key(tenant, idempotency_key, amount, payment_date)
            if existing:
                return existing
        raise


def _existing_for_key(tenant, idempotency_key: str, amount, payment_date):
    """Return the already-recorded Payment for this key, or None.

    Raises IdempotencyConflict when a row exists under the key but describes a
    materially different payment.
    """
    existing = Payment.objects.filter(
        tenant=tenant, idempotency_key=idempotency_key
    ).first()
    if existing is None:
        return None
    if existing.amount != Decimal(str(amount)) or existing.payment_date != payment_date:
        raise IdempotencyConflict(
            existing,
            f"Reference already recorded for this tenant as KES {existing.amount} "
            f"on {existing.payment_date} (payment #{existing.pk}). Use a distinct "
            f"reference for a different payment.",
        )
    return existing


@transaction.atomic
def _process_payment_atomic(
    *,
    tenant,
    amount: Decimal,
    payment_date,
    period_month: int,
    period_year: int,
    source: str,
    reference: str,
    notes: str,
    idempotency_key: str,
    payment_type: str = PaymentType.RENT,
    created_by=None,
    split: dict | None = None,
) -> Payment:
    unit = tenant.unit
    classification = unit.classification  # the trigger field

    # --- Tax split (centralised) ---
    # `amount` is the cash actually received. For commercial units that figure
    # is VAT-INCLUSIVE (rent + 16% paid as one), so VAT is split OUT of it,
    # never grossed up on top. Residential is exempt (net == gross). Only rent
    # carries VAT: a security deposit is refundable money held for the tenant,
    # not a supply, so its receipt records none — it used to show 16% of every
    # commercial deposit as VAT. Payment.amount stays the gross received.
    gross = Decimal(str(amount))
    vat_basis = classification if payment_type in SETTLES_RENT else UnitClassification.RESIDENTIAL
    tax_result = split_tax_inclusive(gross, vat_basis)

    # --- Immutable Payment (stores the gross cash received) ---
    payment = Payment.objects.create(
        tenant=tenant,
        amount=gross,
        payment_date=payment_date,
        period_month=period_month,
        period_year=period_year,
        source=source,
        payment_type=payment_type,
        reference=reference,
        notes=notes,
        idempotency_key=idempotency_key,
        created_by=created_by,
        **(split or {}),
    )

    # --- Immutable Transaction (net / VAT / gross stored at write time) ---
    Transaction.objects.create(
        transaction_id=_generate_transaction_id(),
        tenant=tenant,
        payment=payment,
        unit_classification=classification,
        base_amount=tax_result.base_amount,   # net income
        tax_amount=tax_result.tax_amount,     # 16% VAT (0 for residential)
        total_amount=tax_result.total_amount,  # gross received (== payment.amount)
        payment_mode=_source_to_payment_mode(source),
        reference_code=reference,  # stored exactly as received
    )

    # Only rent settles a rent obligation, so only rent touches the arrears
    # subledger. `_update_arrears` CREATES the period's row when none exists and
    # infers a full month's charge from `tenant.monthly_rent`, so a deposit
    # landing in a month billing never raised would conjure that month's rent
    # out of nothing — Ignite Access's 180,000 August deposit raising a 69,600
    # August rent obligation they were never billed for. A deposit contributes
    # nothing to `rent_payments_for` either, so for any other type this call was
    # already a no-op but for that side effect.
    if payment_type in SETTLES_RENT:
        _update_arrears(tenant, period_month, period_year)
    return payment


@transaction.atomic
def allocate_payment_fifo(
    *,
    tenant,
    amount: Decimal,
    payment_date,
    source: str = "cash",
    reference: str = "",
    notes: str = "",
    idempotency_key: str = "",
    payment_type: str = PaymentType.RENT,
    created_by=None,
    deposit_amount: Decimal = ZERO,
) -> list[Payment]:
    """
    Apply an incoming credit to the tenant's outstanding balances oldest-first.

    Arrears-first rule: the money clears the oldest unpaid period before newer
    ones. One Payment (+Transaction) is created per period the money touches —
    so each period's arrears clear correctly — and any remainder after all known
    arrears is booked to the current period (an overpayment / credit).

    `payment_date` is the date the money was received (the bank's posting date)
    and is the same on every chunk; only the period each chunk *clears* differs.

    Returns the Payment records created, oldest period first. If the tenant has
    no outstanding arrears, this behaves exactly like a single process_payment
    against the current period.

    NB: chunks are sized against Arrears.balance (snapshotted when the queryset
    is read), and per-chunk tax handling is whatever process_payment applies.

    Idempotency
    -----------
    Pass ``idempotency_key`` (the bank's transaction id) to make replaying the
    same credit a no-op. One credit becomes several Payment rows, so the key
    can't be used verbatim; each chunk gets ``<key>#<n>``, guarded by the
    partial unique constraint on Payment.idempotency_key. Before allocating we
    look for any chunk already carrying this prefix and, if found, return the
    existing rows untouched rather than re-splitting the money.

    The chunk ordinal — not the period — is the discriminator on purpose: FIFO
    legitimately books two chunks to the SAME period when a partial arrear is
    cleared and the remainder spills into the current month, and a period-keyed
    scheme would silently swallow the second one.

    Callers that leave the key blank keep the previous behaviour (no
    de-duplication), so manual back-office entry of a genuine second payment
    with the same reference is still possible.

    Payment type
    ------------
    Only rent settles a rent obligation, so only rent is allocated against
    arrears. Any other type is booked whole to the period it was received in
    and skips FIFO entirely. Splitting a deposit across rent periods discharges
    debt the money was never meant to clear and books it to the rental-income
    accounts — Ignite Access (MCG07) paid a 180,000 security deposit that landed
    as commercial rent, declaring 24,827.59 of VAT on a refundable liability,
    and had to be cancelled out by hand with an offsetting 180,000 charge.

    Deposit + rent in one credit
    ----------------------------
    A new tenant usually pays the deposit and the first month's rent in one
    transfer. ``deposit_amount`` books that much of a RENT credit as a DEPOSIT
    first (chunk ``#0``), and only the rest is allocated as rent. Booked whole
    as rent, the deposit became an overpayment and the deposit on the books
    stayed at zero (MR203, MR308, DON2A).
    """
    remaining = Decimal(str(amount))
    deposit_amount = Decimal(str(deposit_amount or 0))
    if deposit_amount < 0 or deposit_amount > remaining:
        raise ValueError(
            f"The deposit part (KES {deposit_amount:,.2f}) must be between 0 and "
            f"the amount received (KES {remaining:,.2f})."
        )
    created: list[Payment] = []

    # Cap so `<key>#<n>` always fits Payment.idempotency_key (max_length=100).
    base_key = (idempotency_key or "").strip()[:90]
    if base_key:
        already = list(
            Payment.objects.filter(
                tenant=tenant, idempotency_key__startswith=f"{base_key}#"
            ).order_by("id")
        )
        if already:
            return already

    if payment_type != PaymentType.RENT:
        # `#0` keeps the chunk-prefix scheme intact, so the replay guard above
        # still recognises this credit if the same key arrives twice.
        return [
            process_payment(
                tenant=tenant, amount=remaining, payment_date=payment_date,
                period_month=payment_date.month, period_year=payment_date.year,
                source=source, reference=reference, notes=notes,
                payment_type=payment_type,
                idempotency_key=f"{base_key}#0" if base_key else "",
                created_by=created_by,
            )
        ]

    if deposit_amount > 0:
        created.append(
            process_payment(
                tenant=tenant, amount=deposit_amount, payment_date=payment_date,
                period_month=payment_date.month, period_year=payment_date.year,
                source=source, reference=reference, notes=notes,
                payment_type=PaymentType.DEPOSIT,
                idempotency_key=f"{base_key}#0" if base_key else "",
                created_by=created_by,
            )
        )
        remaining -= deposit_amount
        if remaining <= 0:
            return created

    # select_for_update locks the outstanding arrears rows for the life of this
    # atomic block, so two credits arriving for the same tenant concurrently are
    # serialised: the second waits, then re-reads the balances the first left
    # behind instead of allocating against stale (already-cleared) rows.
    from . import books

    # Rows from before a restarted tenant's books are history: new money never
    # settles them (see ``books``).
    outstanding = list(
        Arrears.objects.select_for_update(of=("self",))
        .filter(books.arrears_q(), tenant=tenant, balance__gt=0)
        .order_by("period_year", "period_month")
    )
    for ar in outstanding:
        if remaining <= 0:
            break
        chunk = min(remaining, ar.balance)
        created.append(
            process_payment(
                tenant=tenant, amount=chunk, payment_date=payment_date,
                period_month=ar.period_month, period_year=ar.period_year,
                source=source, reference=reference, notes=notes,
                idempotency_key=f"{base_key}#{len(created)}" if base_key else "",
                created_by=created_by,
            )
        )
        remaining -= chunk

    if remaining > 0:
        # Leftover beyond known arrears applies to the period the payment is for,
        # i.e. the posting-date month (NOT the server clock — see review C2) —
        # unless that is before the tenant's first rent month. A new tenant who
        # pays on 15 October for a tenancy that starts paying in November is
        # paying November: booking it to October conjured an October rent
        # obligation out of nothing (MR203, DON2A).
        year, month = max(
            (payment_date.year, payment_date.month),
            tenant.first_rent_period or (payment_date.year, payment_date.month),
        )
        created.append(
            process_payment(
                tenant=tenant, amount=remaining, payment_date=payment_date,
                period_month=month, period_year=year,
                source=source, reference=reference, notes=notes,
                idempotency_key=f"{base_key}#{len(created)}" if base_key else "",
                created_by=created_by,
            )
        )
    return created


@transaction.atomic
def _update_arrears(tenant, period_month: int, period_year: int) -> Arrears:
    """
    Create or update the arrears record for this tenant+period,
    then recalculate the unit status.

    The obligation is ``expected_rent + expected_vat``. For a commercial unit
    `Tenant.monthly_rent` is the VAT-EXCLUSIVE base while cash received is
    VAT-inclusive, so measuring gross cash against base rent cleared the period
    16% early and left the VAT looking like an overpayment.

    Only non-void RENT payments settle it — a security deposit is a refundable
    liability and a late fee is separate income; neither discharges rent.

    The obligation itself is set when the period is RAISED — by
    ``generate_monthly_arrears`` for an ordinary month, or by the opening-balance
    import for the cutover period — and is never rewritten here. Recomputing it
    from ``tenant.monthly_rent`` on every payment silently restated the debt: an
    opening-balance row carries the brought-forward balance, not a month's rent,
    so the first payment a tenant made against it inflated a KES 1,000 opening
    arrear to a full month's KES 7,000 (and, the other way, collapsed a KES
    74,700 one). See ``repair_opening_arrears`` for the cleanup.
    """
    total_paid = rent_payments_for(tenant, period_month, period_year).aggregate(
        total=models.Sum("amount")
    )["total"] or ZERO

    # Preserve any prior waiver and carried-forward credit: both permanently
    # offset the obligation, so they must survive a recompute. Without this, a
    # payment recorded after a waiver would recompute balance from cash alone
    # and silently reverse the waiver.
    # select_for_update, and inside our own atomic block so the lock is legal
    # however this is called (the API path is already atomic; the reconciliation
    # management commands are not).
    #
    # Without the lock this whole function is a read-modify-write race: two
    # payments landing for the same tenant and period both aggregate, both
    # write, and the later write can carry the EARLIER aggregate — silently
    # understating `amount_paid` and leaving the tenant billed for money they
    # had already paid. `unique_arrears_per_period` does not prevent that; it
    # only stops a duplicate row. The FIFO allocator already locks these rows,
    # so this closes the manual-entry and void paths, which did not.
    existing = (
        Arrears.objects.select_for_update()
        .filter(
            tenant=tenant,
            period_month=period_month,
            period_year=period_year,
        )
        .values("waived_amount", "waive_notes", "credit_applied",
                "expected_rent", "expected_vat")
        .first()
    )
    if existing is None:
        # No row yet: money arrived for a period no billing run ever raised
        # (back-dated capture, or a tenant paying ahead). The tenant's current
        # rent is the only obligation we can infer — but never for a month
        # before the letting started paying rent, which nothing could have
        # charged. The allocator already moves early money forward; this stops
        # a hand-entered period doing what the allocator no longer does.
        first = tenant.first_rent_period
        if first and (period_year, period_month) < first:
            raise RentBeforeFirstMonth(tenant, (period_year, period_month))
        expected_rent = tenant.monthly_rent
        expected_vat = expected_vat_for(tenant, expected_rent)
        existing = {}
    else:
        expected_rent = existing["expected_rent"]
        expected_vat = existing["expected_vat"] or ZERO

    obligation = expected_rent + expected_vat
    waived_amount = existing.get("waived_amount") or ZERO
    waive_notes = existing.get("waive_notes") or ""
    credit_applied = existing.get("credit_applied") or ZERO

    covered = total_paid + waived_amount + credit_applied
    balance = max(obligation - covered, ZERO)
    is_cleared = covered >= obligation

    arrears, _ = Arrears.objects.update_or_create(
        tenant=tenant,
        period_month=period_month,
        period_year=period_year,
        defaults={
            "expected_rent": expected_rent,
            "expected_vat": expected_vat,
            "amount_paid": total_paid,
            "balance": balance,
            "is_cleared": is_cleared,
            "waived_amount": waived_amount,
            "waive_notes": waive_notes,
            "credit_applied": credit_applied,
        },
    )

    # Recalculate unit status based on current period payment.
    #
    # The period is compared against the LOCAL date, not `timezone.now()`.
    # Nairobi is three hours ahead of UTC, so between midnight and 03:00 EAT
    # the UTC month still names the previous one: a payment for the current
    # period failed this check and the unit's status was never recalculated,
    # leaving the board reading Unpaid on money that had just been received.
    # The rest of the status path (`has_unsettled_earlier_months`) already
    # reads `localdate()`, so this was also comparing against two clocks.
    today = timezone.localdate()
    if period_month == today.month and period_year == today.year:
        recalculate_unit_status(tenant.unit, covered, obligation=obligation)

    return arrears


def available_credit(tenant) -> Decimal:
    """Overpayment a tenant has banked but not yet had applied to a period.

    Credit = everything paid/waived beyond each period's obligation, less the
    credit already carried into other periods, less overpaid rent that has been
    refunded (or set aside for a refund still to be sent). Previously this
    figure had nowhere to live: `balance` was floored at zero, so a tenant who
    prepaid three months was billed in full — and dunned — the following month.

    `credit_applied` also carries what the tenant's numbered credits
    (``TenantCredit``) have settled. That is not overpaid rent being drawn down,
    so it is taken back out before counting what has been consumed.
    """
    from . import books
    from .models import REFUND_ACTIVE_STATUSES, CreditApplication, RefundLine

    if books.opening_for(tenant) is not None:
        return books.unapplied_credit(tenant)

    surplus = ZERO
    consumed = ZERO
    for row in Arrears.objects.filter(tenant=tenant).only(
        "expected_rent", "expected_vat", "amount_paid", "waived_amount", "credit_applied"
    ):
        surplus += max(row.covered - row.expected_total, ZERO)
        consumed += row.credit_applied or ZERO
    from_credits = CreditApplication.objects.filter(
        credit__tenant=tenant, reversed_at__isnull=True
    ).aggregate(t=models.Sum("amount"))["t"] or ZERO
    refunded = RefundLine.objects.filter(
        refund__tenant=tenant, credit__isnull=True, refund__status__in=REFUND_ACTIVE_STATUSES
    ).aggregate(t=models.Sum("amount"))["t"] or ZERO
    return max(surplus - (consumed - from_credits) - refunded, ZERO)


def apply_available_credit(arrears: Arrears) -> Arrears:
    """Draw down any banked credit against an open arrears row.

    Called when a new period is raised so a prepayment actually pays for the
    month it was meant for.
    """
    if arrears.balance <= 0:
        return arrears
    credit = min(available_credit(arrears.tenant), arrears.balance)
    if credit <= 0:
        return arrears

    arrears.credit_applied = (arrears.credit_applied or ZERO) + credit
    arrears.balance = max(arrears.expected_total - arrears.covered, ZERO)
    arrears.is_cleared = arrears.covered >= arrears.expected_total
    arrears.save(update_fields=["credit_applied", "balance", "is_cleared", "updated_at"])
    return arrears


class CreditAlreadyResolved(Exception):
    """The IPN credit is no longer awaiting reconciliation."""


class CreditNotRequeueable(Exception):
    """Voiding this payment cannot send its money back to the reconciliation queue."""


def credit_idempotency_key(event) -> str:
    """The idempotency key a booking of this bank credit carries.

    The first booking uses the bank's transaction id. A credit voided back into
    the queue keeps its void rows — and their `<txn>#<n>` keys — for good, and
    the allocator's replay guard hands back any rows already carrying the key's
    prefix. Re-booking to the SAME tenant under the bare transaction id would
    therefore return the void rows and record nothing, so each requeue gets its
    own generation: `<txn>~r1`, `<txn>~r2`, …
    """
    if not event.void_requeue_count:
        return event.transaction_id
    return f"{event.transaction_id[:80]}~r{event.void_requeue_count}"


def live_credit_rows(payment: Payment):
    """The live rows one bank credit became.

    Grouped on tenant + reference because that is what a single credit shares
    after FIFO allocation splits it. A blank reference groups nothing — manual
    cash entries have no shared key, so each stands alone.

    A payment split across tenancies (``record_split_payment``) is grouped on
    its ``split_group`` instead, across every tenancy it paid: one cheque is
    one payment, and unwinding half of it would leave the rest booked.
    """
    if payment.split_group:
        return Payment.objects.filter(
            split_group=payment.split_group, voided_at__isnull=True,
        ).order_by("split_index", "pk")
    if not payment.reference:
        return Payment.objects.filter(pk=payment.pk, voided_at__isnull=True)
    return Payment.objects.filter(
        tenant_id=payment.tenant_id,
        reference=payment.reference,
        voided_at__isnull=True,
    ).order_by("pk")


def requeueable_credit(payment: Payment, *, lock: bool = False):
    """The bank credit behind `payment`, if voiding it can return the money to the queue.

    Returns (event, rows): the RECORDED Co-op event and every live payment row
    it became. Raises CreditNotRequeueable, with a reason fit to show the user,
    when the money cannot go back whole — the queue entry carries the full bank
    amount, so it must be exactly what is being unwound.
    """
    from .models import CoopIpnEvent, CoopIpnStatus

    not_bank = CreditNotRequeueable(
        "Only payments that came in through the bank feed can be sent to "
        "Reconciliation. Void it and record it against the right tenant instead."
    )
    if not payment.reference:
        raise not_bank
    events = CoopIpnEvent.objects.filter(transaction_id=payment.reference)
    rows = live_credit_rows(payment)
    if lock:
        events = events.select_for_update()
        rows = rows.select_for_update()
    event = events.first()
    if event is None:
        raise not_bank
    if event.status != CoopIpnStatus.RECORDED:
        raise CreditNotRequeueable(
            f"Bank credit {event.transaction_id} is "
            f"{event.get_status_display().lower()}, not recorded."
        )

    rows = list(rows)
    # The event links one representative row; it must be one of these, or this
    # payment only shares a reference with the credit rather than coming from it.
    if event.payment_id not in {p.pk for p in rows}:
        raise not_bank
    booked = sum((p.amount for p in rows), ZERO)
    if booked != event.amount:
        raise CreditNotRequeueable(
            f"Only KES {booked:,.2f} of the KES {event.amount:,.2f} bank credit is "
            "still booked — part of it was already voided, so it can't go back "
            "to Reconciliation whole."
        )
    return event, rows


@transaction.atomic
def void_and_requeue_credit(payment: Payment, *, actor=None, reason: str = ""):
    """Void every row of a bank credit and send the money back to the queue.

    For a credit booked against the wrong tenant or unit. A plain void makes
    the money disappear until someone remembers to re-record it; this keeps it
    on the reconciliation queue until it is assigned again. Both happen in one
    transaction, so the money is never off the books and off the queue at once.

    Returns (event, voided rows). Raises CreditNotRequeueable.
    """
    from apps.accounts import audit

    from .models import CoopIpnStatus

    event, rows = requeueable_credit(payment, lock=True)
    tenant = payment.tenant
    for row in rows:
        void_payment(row, actor=actor, reason=reason)

    event.status = CoopIpnStatus.UNMATCHED
    event.payment = None
    event.void_requeue_count += 1
    event.detail = f"Voided from {tenant} by {actor or 'system'}: {reason}"[:255]
    event.save(update_fields=["status", "payment", "void_requeue_count", "detail"])

    audit.record(
        actor=actor,
        action="credit.requeue",
        object_type="coop_ipn_event",
        object_id=event.pk,
        summary=(
            f"Returned KES {event.amount} ({event.transaction_id}) from {tenant} "
            f"to Reconciliation — {reason or 'no reason given'}"
        ),
        old_values={"status": CoopIpnStatus.RECORDED, "tenant_id": tenant.pk},
        new_values={"status": CoopIpnStatus.UNMATCHED},
    )
    return event, rows


@transaction.atomic
def assign_unmatched_credit(*, event_id: int, tenant, actor=None, deposit_amount=None):
    """Book an UNMATCHED bank credit against a chosen tenant.

    Single implementation shared by the API viewset, the admin action and any
    management command. It used to exist twice with *different* safety
    properties — the admin copy neither locked the row nor re-checked status, so
    two admins reconciling the same credit could book it twice, and neither copy
    passed an idempotency key to the allocator.

    ``deposit_amount`` is how much of the credit is the tenant's deposit; the
    rest is rent. Left as None it is the default — deposit first for a new
    letting, nothing for anyone else (``default_deposit_part``). Whoever
    assigns can set it to split the money another way.

    Returns (event, payments). Raises CreditAlreadyResolved if another operator
    got there first.
    """
    from apps.accounts import audit
    from apps.tenants.deposits import default_deposit_part, raise_card_to_books

    from .coop_ipn import _parse_narration, _posting_date
    from .models import CoopIpnEvent, CoopIpnStatus

    # Lock + re-check under the lock so two clicks can't double-book.
    event = CoopIpnEvent.objects.select_for_update().get(pk=event_id)
    if event.status != CoopIpnStatus.UNMATCHED:
        raise CreditAlreadyResolved(
            f"Event is not unmatched (status: {event.get_status_display()})."
        )

    pay_date = _posting_date(event.raw_payload or {})
    channel = _parse_narration(event.narration).get("channel", event.channel or "bank")
    if deposit_amount is None:
        deposit_amount = default_deposit_part(tenant, event.amount)
    deposit_amount = Decimal(str(deposit_amount))
    payments = allocate_payment_fifo(
        tenant=tenant,
        amount=event.amount,
        payment_date=pay_date,
        source=channel,
        reference=event.transaction_id,
        notes=f"Manually assigned by {actor or 'system'}; IPN event #{event.pk}",
        # The bank's transaction id makes a re-assignment (or a racing
        # reprocess) a no-op instead of a second booking. A credit that came
        # back from a void needs a fresh generation — see credit_idempotency_key.
        idempotency_key=credit_idempotency_key(event),
        created_by=actor if getattr(actor, "is_authenticated", False) else None,
        deposit_amount=deposit_amount,
    )
    if any(p.voided_at for p in payments):
        # The replay guard matched rows a void already unwound. Marking the
        # credit RECORDED against them would drop the money silently.
        raise CreditAlreadyResolved(
            f"Bank credit {event.transaction_id} matched voided payments; nothing was booked."
        )
    if deposit_amount > 0:
        raise_card_to_books(tenant)
    event.status = CoopIpnStatus.RECORDED
    event.detail = f"Manually assigned to {tenant} by {actor or 'system'}"
    event.payment = payments[0]
    event.save(update_fields=["status", "detail", "payment"])

    split = (
        f" — deposit KES {deposit_amount:,.2f}, rent KES {event.amount - deposit_amount:,.2f}"
        if deposit_amount > 0 else ""
    )
    audit.record(
        actor=actor,
        action="credit.assign",
        object_type="coop_ipn_event",
        object_id=event.pk,
        summary=f"Assigned KES {event.amount} ({event.transaction_id}) to {tenant}{split}",
        old_values={"status": CoopIpnStatus.UNMATCHED},
        new_values={
            "status": CoopIpnStatus.RECORDED, "tenant_id": tenant.pk,
            "deposit_amount": str(deposit_amount),
        },
    )
    return event, payments


@transaction.atomic
def assign_unmatched_credit_split(*, event_id: int, parts: list[dict], actor=None):
    """Book one UNMATCHED bank credit across several tenancies, all or nothing.

    For a cheque or transfer that pays more than one letting, such as one
    company renting two spaces. Before this, the queue could only assign to one
    tenant, so the office booked the money with Split payment and the bank's
    copy stayed in Reconciliation for good (see ``link_credit_to_payments``).

    ``parts`` is ``[{tenant, amount}]``. It needs two or more different
    tenancies, every amount above zero, and a total equal to the credit exactly.
    Each part is booked like a single assign: oldest arrears first under the
    bank's transaction id, so a replay books nothing twice. Every part is rent:
    a deposit, or money for one tenancy, goes through the single assign instead.

    Every row shares one ``split_group``, with ``split_index`` numbering the
    tenancy, so the payments list shows the parts together and a void with
    requeue unwinds the whole credit and returns it to the queue whole.

    Returns (event, payments). Raises CreditAlreadyResolved, or ValueError when
    the parts don't describe the credit.
    """
    import uuid

    from apps.accounts import audit

    from .coop_ipn import _parse_narration, _posting_date
    from .models import CoopIpnEvent, CoopIpnStatus

    event = CoopIpnEvent.objects.select_for_update().get(pk=event_id)
    if event.status != CoopIpnStatus.UNMATCHED:
        raise CreditAlreadyResolved(
            f"Event is not unmatched (status: {event.get_status_display()})."
        )

    if len(parts) < 2:
        raise ValueError("A split needs at least two tenancies.")
    tenant_ids = [p["tenant"].pk for p in parts]
    if len(set(tenant_ids)) != len(tenant_ids):
        raise ValueError("Each tenancy can appear only once in a split.")
    amounts = [Decimal(str(p["amount"])).quantize(Decimal("0.01")) for p in parts]
    if any(a <= ZERO for a in amounts):
        raise ValueError("Every part must be greater than 0.")
    allocated = sum(amounts, ZERO)
    if allocated != event.amount:
        gap = event.amount - allocated
        raise ValueError(
            f"The parts add up to KES {allocated:,.2f} but the bank credit is "
            f"KES {event.amount:,.2f} ({'short by' if gap > 0 else 'over by'} "
            f"KES {abs(gap):,.2f})."
        )

    pay_date = _posting_date(event.raw_payload or {})
    channel = _parse_narration(event.narration).get("channel", event.channel or "bank")
    # Unique per tenant on its own (the constraint and the replay guard are both
    # scoped to the tenant), so every part can carry the credit's own key.
    key = credit_idempotency_key(event)
    group = uuid.uuid4().hex
    count = len(parts)
    booked: list[Payment] = []
    for index, (part, amount) in enumerate(zip(parts, amounts, strict=True), start=1):
        rows = allocate_payment_fifo(
            tenant=part["tenant"],
            amount=amount,
            payment_date=pay_date,
            source=channel,
            reference=event.transaction_id,
            notes=(
                f"Part {index} of {count} of KES {event.amount:,.2f}; split by "
                f"{actor or 'system'}; IPN event #{event.pk}"
            ),
            idempotency_key=key,
            created_by=actor if getattr(actor, "is_authenticated", False) else None,
        )
        if any(p.voided_at for p in rows) or sum((p.amount for p in rows), ZERO) != amount:
            # The replay guard handed back rows from an earlier booking.
            raise CreditAlreadyResolved(
                f"Bank credit {event.transaction_id} is already booked to "
                f"{part['tenant']}; nothing was booked."
            )
        for row in rows:
            row.split_group = group
            row.split_index = index
            row.split_count = count
            row.split_total = event.amount
            row.save(update_fields=["split_group", "split_index", "split_count", "split_total"])
        booked.extend(rows)

    event.status = CoopIpnStatus.RECORDED
    event.detail = (
        f"Split across {count} tenancies by {actor or 'system'}"
    )[:255]
    event.payment = booked[0]
    event.save(update_fields=["status", "detail", "payment"])

    audit.record(
        actor=actor,
        action="credit.assign_split",
        object_type="coop_ipn_event",
        object_id=event.pk,
        summary=(
            f"Split KES {event.amount} ({event.transaction_id}) across "
            + ", ".join(f"{p['tenant']} KES {a:,.2f}" for p, a in zip(parts, amounts, strict=True))
        ),
        old_values={"status": CoopIpnStatus.UNMATCHED},
        new_values={
            "status": CoopIpnStatus.RECORDED,
            "parts": [
                {"tenant_id": p["tenant"].pk, "amount": str(a)}
                for p, a in zip(parts, amounts, strict=True)
            ],
            "split_group": group,
        },
    )
    return event, booked


class CreditLinkError(Exception):
    """The payments named can't stand for this bank credit."""


@transaction.atomic
def link_credit_to_payments(*, event_id: int, payment_ids, actor=None, reason: str = ""):
    """Mark an UNMATCHED bank credit as recorded by payments already on the books.

    For a credit whose money was entered by hand instead of assigned from the
    queue. The usual case is a cheque that pays several tenancies: the queue can
    only assign to one tenant, so the office records it with Split payment. The
    bank's copy then sits in Reconciliation forever. Assigning it from there
    would book the money a second time, and nothing else clears it.

    Nothing is booked, voided or re-posted. The payments' amounts, periods and
    ledger entries stay as they are. Only two things change:
      * a payment with no reference takes the bank's transaction id;
      * payments spread over several tenancies that aren't already one split
        are grouped into one, as ``record_split_payment`` would have done.
    This lets a later void see the credit whole and send it back to the queue.

    The payments must be live, must add up to the credit exactly, and must be
    every live row of the credit (``live_credit_rows``). That last check runs
    after the changes; if it fails, the whole transaction rolls back.

    Returns (event, payments). Raises CreditAlreadyResolved or CreditLinkError.
    """
    import uuid

    from apps.accounts import audit

    from .models import CoopIpnEvent, CoopIpnStatus

    event = CoopIpnEvent.objects.select_for_update().get(pk=event_id)
    if event.status != CoopIpnStatus.UNMATCHED:
        raise CreditAlreadyResolved(
            f"Event is not unmatched (status: {event.get_status_display()})."
        )
    txn = event.transaction_id

    ids = list(dict.fromkeys(int(i) for i in payment_ids))
    if not ids:
        raise CreditLinkError("Name at least one payment.")
    rows = list(
        Payment.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    )
    missing = set(ids) - {p.pk for p in rows}
    if missing:
        raise CreditLinkError(f"No payment with id {', '.join(map(str, sorted(missing)))}.")
    voided = [p.pk for p in rows if p.voided_at]
    if voided:
        raise CreditLinkError(f"Payment(s) {voided} are voided.")
    foreign = [p.pk for p in rows if p.reference and p.reference != txn]
    if foreign:
        raise CreditLinkError(
            f"Payment(s) {foreign} carry another reference, so they record different money."
        )
    claimed = CoopIpnEvent.objects.filter(payment_id__in=ids).exclude(pk=event.pk)
    if claimed.exists():
        raise CreditLinkError(
            f"Payment(s) already stand for bank credit {claimed.first().transaction_id}."
        )
    total = sum((p.amount for p in rows), ZERO)
    if total != event.amount:
        raise CreditLinkError(
            f"The payments add up to KES {total:,.2f}, but the bank credit is "
            f"KES {event.amount:,.2f}."
        )

    groups = {p.split_group for p in rows}
    regroup = len({p.tenant_id for p in rows}) > 1 and (len(groups) > 1 or "" in groups)
    if regroup and groups - {""}:
        raise CreditLinkError(
            "Some of these payments already belong to another split; they can't be regrouped."
        )
    group = uuid.uuid4().hex if regroup else ""
    for index, payment in enumerate(rows, start=1):
        fields = []
        if not payment.reference:
            payment.reference = txn
            fields.append("reference")
        if regroup:
            payment.split_group = group
            payment.split_index = index
            payment.split_count = len(rows)
            payment.split_total = total
            fields += ["split_group", "split_index", "split_count", "split_total"]
        if fields:
            payment.save(update_fields=fields)

    primary = min(rows, key=lambda p: (p.split_index or 0, p.pk))
    if {p.pk for p in live_credit_rows(primary)} != set(ids):
        raise CreditLinkError(
            "These payments aren't the whole of one credit: other live payments share "
            "their reference or split. Name all of them."
        )

    labels = ", ".join(f"#{p.pk}" for p in rows)
    event.status = CoopIpnStatus.RECORDED
    event.payment = primary
    event.detail = f"Already recorded as payment(s) {labels}; linked by {actor or 'system'}"[:255]
    event.save(update_fields=["status", "payment", "detail"])

    audit.record(
        actor=actor,
        action="credit.link",
        object_type="coop_ipn_event",
        object_id=event.pk,
        summary=(
            f"Linked KES {event.amount} ({txn}) to payment(s) already recorded "
            f"{labels} — {reason or 'no reason given'}"
        ),
        old_values={"status": CoopIpnStatus.UNMATCHED},
        new_values={
            "status": CoopIpnStatus.RECORDED,
            "payment_ids": [p.pk for p in rows],
            "split_group": group or None,
        },
    )
    return event, rows


@transaction.atomic
def void_payment(payment: Payment, *, actor=None, reason: str = "") -> Payment:
    """Unwind a payment without mutating or deleting it.

    Payments are immutable financial records, so a void marks the row rather
    than editing it, posts a mirror-image REVERSAL journal entry, and
    re-derives the affected period's arrears. The original NORMAL entry is left
    intact for audit.

    This replaces the previous approach of inserting an equal-and-opposite
    Payment with a NEGATIVE amount, which:
      * never reached the ledger for commercial tenants at all — posting routes
        through `split_tax_inclusive`, which rejects a non-positive amount, so
        the reversal died as a PostingFailure and the GL kept showing income;
      * dropped `payment_type`, so voiding a deposit posted against rental
        income (4110) instead of the deposit accounts (1030/2100).

    Idempotent: voiding an already-void payment is a no-op.
    """
    from apps.accounts import audit

    # Re-read under a row lock. The unlocked check let two concurrent voids of
    # the same payment both pass, writing two `payment.void` audit rows for one
    # event. The ledger survived it (the reversal entry is keyed uniquely on
    # source), but an audit trail that double-counts an action is not a trail.
    locked = Payment.objects.select_for_update().filter(pk=payment.pk).first()
    if locked is None:
        return payment
    if locked.voided_at:
        payment.refresh_from_db()
        return payment
    payment = locked

    payment.voided_at = timezone.now()
    payment.voided_by = actor if getattr(actor, "is_authenticated", False) else None
    payment.void_reason = (reason or "")[:255]
    payment.save(update_fields=["voided_at", "voided_by", "void_reason"])

    # Post the mirror-image entry. The post_save signal deliberately skips
    # voided rows so the original entry is preserved, so we post it here.
    from apps.ledger.signals import _safe_post

    def _post_reversal():
        from apps.ledger.posting import reverse_payment
        reverse_payment(payment)

    _safe_post(
        source_type="payment", source_id=payment.pk, kind="reversal",
        operation="reverse", fn=_post_reversal,
    )

    # Same guard as the write path: voiding a deposit must not raise the rent
    # obligation its recording deliberately avoided.
    if payment.payment_type in SETTLES_RENT:
        _update_arrears(payment.tenant, payment.period_month, payment.period_year)

    audit.record(
        actor=actor,
        action="payment.void",
        object_type="payment",
        object_id=payment.pk,
        summary=f"Voided KES {payment.amount} for {payment.tenant} — {reason or 'no reason given'}",
        old_values={"voided_at": None, "amount": payment.amount},
        new_values={"voided_at": payment.voided_at, "void_reason": payment.void_reason},
    )
    return payment


def get_collection_progress(period_month: int, period_year: int) -> dict:
    """
    Return collection progress for a given month:
    {expected, collected, percentage}

    Both sides are measured on the same basis: expected is the full obligation
    (rent plus VAT where it applies) and collected counts only non-void rent.
    Previously `expected` was base rent while `collected` swept in deposits and
    late fees, so the percentage reconciled with neither the P&L nor arrears.
    """
    from apps.tenants.models import CURRENT_STATUSES, Tenant

    active_tenants = Tenant.objects.filter(status__in=CURRENT_STATUSES).select_related("unit")
    expected = sum(
        (t.monthly_rent + expected_vat_for(t, t.monthly_rent) for t in active_tenants),
        ZERO,
    )

    collected = Payment.objects.filter(
        period_month=period_month,
        period_year=period_year,
        payment_type__in=SETTLES_RENT,
        voided_at__isnull=True,
    ).aggregate(total=models.Sum("amount"))["total"] or ZERO

    percentage = (collected / expected * 100) if expected else ZERO

    return {
        "expected": expected,
        "collected": collected,
        "percentage": round(percentage, 1),
        "period_month": period_month,
        "period_year": period_year,
    }


# -- One payment, several tenancies -------------------------------------------

class SplitPaymentError(ValueError):
    """The parts of a split payment don't describe the money received."""


@transaction.atomic
def record_split_payment(
    *,
    amount: Decimal,
    payment_date,
    parts: list[dict],
    source: str = "cash",
    reference: str = "",
    notes: str = "",
    created_by=None,
) -> list[Payment]:
    """Book one cheque or transfer across several tenancies, all or nothing.

    ``parts`` is ``[{tenant, amount, period_month, period_year[, payment_type]}]``
    and must add up to ``amount`` exactly. Each part is an ordinary payment on
    its tenancy - VAT, the Transaction, arrears and the ledger all run through
    ``process_payment`` as before - and the parts share a ``split_group`` so the
    payments list shows them together and a void takes them all.

    A referenced split is de-duplicated part by part on ``<reference>#<i>/<n>``,
    so a double-submitted form books nothing twice.
    """
    import uuid

    total = Decimal(str(amount)).quantize(Decimal("0.01"))
    if total <= ZERO:
        raise SplitPaymentError("The amount received must be greater than 0.")
    if len(parts) < 2:
        raise SplitPaymentError("A split needs at least two parts.")
    amounts = [Decimal(str(p["amount"])).quantize(Decimal("0.01")) for p in parts]
    if any(a <= ZERO for a in amounts):
        raise SplitPaymentError("Every part must be greater than 0.")
    allocated = sum(amounts, ZERO)
    if allocated != total:
        raise SplitPaymentError(
            f"The parts add up to KES {allocated:,.2f} but KES {total:,.2f} was received "
            f"({'short by' if allocated < total else 'over by'} KES {abs(total - allocated):,.2f})."
        )

    group = uuid.uuid4().hex
    count = len(parts)
    label = f"{reference} " if reference else ""
    payments = []
    for index, (part, part_amount) in enumerate(zip(parts, amounts, strict=True), start=1):
        part_note = f"Part {index} of {count} of {label}KES {total:,.2f} received {payment_date:%d %b %Y}."
        payments.append(process_payment(
            tenant=part["tenant"],
            amount=part_amount,
            payment_date=payment_date,
            period_month=part["period_month"],
            period_year=part["period_year"],
            source=source,
            payment_type=part.get("payment_type") or PaymentType.RENT,
            reference=reference,
            notes=f"{part_note} {notes}".strip(),
            idempotency_key=f"{reference[:88]}#{index}/{count}" if reference else "",
            created_by=created_by,
            split={
                "split_group": group,
                "split_index": index,
                "split_count": count,
                "split_total": total,
            },
        ))
    return payments
