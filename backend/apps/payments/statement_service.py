"""
Statement service — builds the full "Customer Rent Statement" payload.

This produces the data behind the rent statement PDF a tenant receives after
every payment (and that the admin can download from the tenant page). The
layout it feeds mirrors the official Wilkem rent statement:

  * branded header (entity name, address, contacts)
  * customer block (name, optional c/o, KRA PIN / ID / phone, unit descriptor)
  * statement summary box (Arrears/Others, Current Month, 16% VAT, Total Due)
  * payment options (M-Pesa Paybill + bank account)
  * a running-balance ledger of every rent charge, VAT line,
    utility (water/electricity) charge, and payment

Ledger rows are derived from stored records only:
  * Arrears        -> "Month Rent - <Mon>-<Year>"  (+ "16% VAT on Rent" for BUSINESS)
  * UtilityCharge  -> "<Label> <Mon. 'YY>" (+ multi-line readings if recorded)
  * Payment        -> "Payment Received"
  * TenantCredit   -> "Credit Note CN-… - <explanation>" / "Credit CR-… - …"
  * Refund         -> "Refund Paid RF-… - <method> <reference>"

Public API
----------
build_statement(tenant, *, statement_date=None, as_of=None, period=None, months=None) -> dict
"""
from __future__ import annotations

import datetime as _dt
from decimal import Decimal

from django.db.models import Sum

from apps.buildings.models import UnitClassification
from apps.expenses.coa import (
    DEPOSITS_HELD,
    RENT_COMMERCIAL,
    RENT_RECEIVABLE,
    RENT_RESIDENTIAL,
    SERVICE_CHARGE_UTILITIES,
)

from .meter_service import invoiced_with
from .monthly_ledger import OPENING_MARKER

ZERO = Decimal("0.00")

#: How many billing months an EMAILED statement itemises unless someone asks for
#: more. The month the statement is about counts as one of them. Statements the
#: office downloads are not limited.
EMAIL_STATEMENT_MONTHS = 3

# Project-wide fallbacks used when a Building has no per-building override.
# The legal entity, not a property name: statements are issued by the company,
# and a building whose legal_name is unset must not fall back to the name of a
# different property. Buildings seeded with their own legal_name already carry
# this exact string.
DEFAULT_ENTITY_NAME = "Wilkem Ventures Company Limited"
DEFAULT_POSTAL_ADDRESS = "PO Box 66741 - 00800, Nairobi, Kenya"
DEFAULT_CONTACT_PHONE = "+254 722 527234 / +254 732 527234"
DEFAULT_CONTACT_EMAIL = "wilkem.ventures@gmail.com"

# Payment-option fallbacks (Wilkem Ventures production details). Used so the
# statement always shows real payment instructions instead of the
# "contact the management office" placeholder when a Building hasn't had its
# bank/paybill fields filled in yet.
DEFAULT_BANK_NAME = "Cooperative Bank"
DEFAULT_BANK_BRANCH = "Karen Branch"
DEFAULT_BANK_ACCOUNT = "01136069098300"
DEFAULT_BANK_ACCOUNT_NAME = "Wilkem Ventures Company Ltd"
DEFAULT_PAYBILL_NUMBER = "400222"
# The account a tenant must quote against the default paybill. Ships with the
# paybill number rather than separately: a paybill with no account number sends
# the payment into the unmatched queue, which is the single largest source of
# manual reconciliation work.
DEFAULT_PAYBILL_ACCOUNT_FORMAT = "90290#{unit}"




def paybill_details(unit) -> tuple[str, str]:
    """The paybill ``(number, account)`` the tenant of ``unit`` pays into.

    Number and account travel together. A building that configures its own
    paybill owns its account format too: blank there is a deliberate "this
    paybill takes no account". But a building that has configured neither used
    to fall back to the Wilkem paybill while leaving the account blank,
    printing a paybill the tenant cannot pay into correctly.
    """
    building = unit.building
    if building.paybill_number:
        return building.paybill_number, building.paybill_account_for(unit.label)
    return (
        DEFAULT_PAYBILL_NUMBER,
        DEFAULT_PAYBILL_ACCOUNT_FORMAT.replace("{unit}", unit.label or ""),
    )


def _money(value) -> Decimal:
    return (Decimal(value) if value is not None else ZERO).quantize(Decimal("0.01"))


#: September is the one month the landlord's statement shortens — "Sept-2026",
#: "1 Sept 2026" — because spelled in full it is half again as long as any
#: other. ``%b`` is not used: it gives "Sep", which is not what the sheet this
#: document replaces has ever said.
#:
#: It is the *document's* convention, not the system's, so it reaches the date
#: column and the ledger's own row labels and stops there. The month named in a
#: statement email, an SMS or the rent roll stays spelled in full.
_SEPTEMBER_SHORT = "Sept"


def _month_name(month: int, year: int) -> str:
    """'September-2026' — the period as everything but the ledger names it."""
    try:
        return f"{_dt.date(year, month, 1).strftime('%B')}-{year}"
    except ValueError:
        return f"{month}/{year}"


def _ledger_period(month: int, year: int) -> str:
    """'August-2026', but 'Sept-2026' — the label the ledger rows carry."""
    if month == 9:
        return f"{_SEPTEMBER_SHORT}-{year}"
    return _month_name(month, year)


def _fmt_date(d) -> str:
    """'10 Aug 2026' — the date column exactly as the landlord's sheet writes it.

    Month abbreviated (and September as 'Sept', per ``_month_word``), no
    leading zero on the day. ``%d`` is avoided because it zero-pads, and
    ``%-d`` is not portable to Windows.
    """
    if not hasattr(d, "strftime"):
        return str(d)
    month = _SEPTEMBER_SHORT if d.month == 9 else d.strftime("%b")
    return f"{d.day} {month} {d.year}"


def _fmt_money(value) -> str:
    """'23,350.00' — thousands-separated, 2 dp."""
    return f"{_money(value):,.2f}"


def _fmt_money_whole(value) -> str:
    """'102,960' when integer-valued, else '102,960.50'. Matches the sample TOTAL BALANCE DUE."""
    amt = _money(value)
    if amt == amt.to_integral_value():
        return f"{int(amt):,}"
    return f"{amt:,.2f}"


def _fmt_balance(value) -> str:
    """'(46,000)' for a credit balance, '29,000' for a debit.

    Accountants' notation, and what the landlord's statement prints: a running
    balance the tenant is in credit on shows in brackets, not with a minus sign
    that reads as a typo beside five other unsigned figures. The template pairs
    it with `balance_negative` to colour the same rows red.
    """
    amt = _money(value)
    if amt < 0:
        return f"({_fmt_money_whole(-amt)})"
    return _fmt_money_whole(amt)


#: Deposits are quoted in months of rent, not figures, in every lease and on
#: the landlord's own statement ("Two Months Rent Deposit"). Beyond six months
#: the wording stops being how anyone describes it, so the plain label is used.
_MONTH_WORDS = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six"}


def _deposit_label(tenant, amount) -> str:
    """Name a deposit the way the lease does — 'Two Months Rent Deposit'.

    Only when the figure is whole months of the current rent. An odd amount, or
    a rent that has moved since the deposit was taken, gets the plain label
    rather than a month count that would not be true.

    A deposit the landlord agreed by hand is not months of anything, even when
    the figure happens to divide evenly, so it is named as agreed.
    """
    from apps.tenants.deposits import has_agreed_deposit

    if has_agreed_deposit(tenant):
        return "Rent Security Deposit (Agreed)"
    rent = _money(tenant.monthly_rent)
    if rent > 0:
        months = _money(amount) / rent
        if months == months.to_integral_value() and int(months) in _MONTH_WORDS:
            count = int(months)
            return f"{_MONTH_WORDS[count]} Month{'s' if count > 1 else ''} Rent Deposit"
    return "Rent Security Deposit"


#: Order of the rows that share a posting date, as the landlord's statement
#: sequences them: the money that came in, the deposit it is holding, then the
#: month's charges. A receipt printed after the charge it settles reads like the
#: tenant paid late.
_ORDER_OPENING = 0
_ORDER_PAYMENT = 1
_ORDER_DEPOSIT = 2
_ORDER_RENT = 3
_ORDER_VAT = 4
_ORDER_UTILITY = 5
_ORDER_WAIVER = 6
_ORDER_CREDIT = 7
_ORDER_CREDIT_VAT = 8
_ORDER_REFUND = 9


def _raised_on(tenant, year: int, month: int) -> _dt.date:
    """The date the statement shows a month's rent as having been raised.

    The books hold a charge against a *period*, not a day, so the statement has
    to decide what date to print beside it. It prints the day the invoice for
    that month went out:

      * rent is invoiced a month ahead, on the tenant's run day — October's on
        28 September for a house and on 25 September for a shop;
      * neither is ever shown as raised before the tenant moved in. Fortcom's
        August rent is dated 10 August, the day their lease began, not 25 July.

    The period a charge belongs to is untouched by this — only the date printed
    beside it. Arrears, the summary box and the roll-forward all still key off
    the period, which is why an October charge shown on 28 September does not
    fall into September's brought-forward figure.
    """
    from .billing_calendar import billed_from, invoice_date

    try:
        # A quarterly letting's later months ride on the quarter's invoice.
        raised = invoice_date(tenant, billed_from(tenant, (year, month)))
    except ValueError:
        return _dt.date(year, max(1, min(12, month)), 1)
    move_in = getattr(tenant, "move_in_date", None)
    if isinstance(move_in, _dt.datetime):
        move_in = move_in.date()
    elif isinstance(move_in, str):
        # A Tenant built in memory keeps whatever was assigned until it is read
        # back from the database, and that is a plain string.
        try:
            move_in = _dt.date.fromisoformat(move_in)
        except ValueError:
            move_in = None
    if move_in and move_in > raised:
        # A tenant cannot be billed before they hold the unit. Capped at the
        # period itself so a lease starting mid-month still sorts inside it.
        raised = move_in
    return raised


def _ordinal(n: int) -> str:
    """5 -> '5th', 1 -> '1st'."""
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _window_opens_on(tenant, period: tuple[int, int], months: int) -> _dt.date:
    """The first posting date shown when a statement covers ``months`` months.

    That is the day the earliest month's rent was invoiced, so a September
    statement over three months opens with July's rent, dated 28 June. Move-in
    is deliberately not applied as `_raised_on` does: a deposit paid the week
    before moving in is not history to be folded away.
    """
    from .billing_calendar import billed_from, invoice_date, previous_period

    first = period
    for _ in range(months - 1):
        first = previous_period(*first)
    return invoice_date(tenant, billed_from(tenant, first))


def _build_ledger(
    tenant,
    *,
    as_of: _dt.date | None,
    period_start: _dt.date | None = None,
    show_from: _dt.date | None = None,
):
    """Return (rows, final_balance, brought_forward).

    Rows are dicts ready for the template. ``brought_forward`` is the running
    balance the moment before ``period_start`` — everything the account carries
    into the month the statement is about.

    ``show_from`` folds every row posted before it into a single opening
    balance. It changes only what is itemised: the folded rows are a prefix of
    the printed ledger, so each remaining row carries the same running balance
    it has on the full statement, and both returned figures are unaffected.
    """
    from . import books
    from .credits import issued_credits, sent_refunds
    from .models import Arrears, CreditType, Payment, PaymentType, UtilityCharge

    # Two dates, and they are not the same thing:
    #
    #   ``shown``  the date printed in the Posting Date column — when the charge
    #              fell due on the tenant, and what the rows sort by.
    #   ``period`` the month the charge belongs to — what the summary box, the
    #              brought-forward figure and the arrears roll key off.
    #
    # They diverge for rent, which is invoiced a month ahead — October's rent
    # is shown as raised on 28 September but belongs to October, and a first
    # month is shown on the move-in date — and for metered water, which is
    # invoiced with the FOLLOWING month's rent: September's water sits on the
    # October invoice, so ``period`` is October for it. Keeping them apart is
    # what lets the ledger read like the landlord's sheet without October's
    # rent falling into September's arrears, or September's water into the
    # October invoice's brought-forward figure.
    #
    # (shown, sort_order, description, invoice_amount, payment_amount, period)
    events: list[tuple[_dt.date, int, str, Decimal, Decimal, _dt.date]] = []

    # A restarted account opens on the landlord's balance the day before its
    # books begin, and nothing from before then is printed (see ``books``).
    opening = books.opening_for(tenant)
    if opening is not None and (not as_of or opening.as_of <= as_of):
        amount = _money(opening.amount)
        if amount:
            label = (
                f"Balance brought forward - "
                f"{_ledger_period(opening.as_of.month, opening.as_of.year)}"
            )
            month_start = opening.as_of.replace(day=1)
            events.append((
                opening.as_of, _ORDER_OPENING, label,
                max(amount, ZERO), max(-amount, ZERO), month_start,
            ))

    for arr in (
        Arrears.objects.filter(tenant=tenant).filter(books.arrears_q())
        .order_by("period_year", "period_month")
    ):
        try:
            period = _dt.date(arr.period_year, arr.period_month, 1)
        except ValueError:
            continue
        # ``as_of`` cuts on the period, not on the date shown: a statement drawn
        # on 1 October must carry October's rent, which is dated 28 September,
        # and one cut at 30 September must not. A quarterly letting cuts on the
        # period its invoice states, so 7 October carries all of Oct–Dec.
        from .billing_calendar import billed_from

        cut_year, cut_month = billed_from(tenant, (arr.period_year, arr.period_month))
        if as_of and _dt.date(cut_year, cut_month, 1) > as_of:
            continue
        posting = _raised_on(tenant, arr.period_year, arr.period_month)
        base = _money(arr.expected_rent)
        period_label = _ledger_period(arr.period_month, arr.period_year)

        # A carried opening balance is stored as an Arrears row because that is
        # the only way to seed the roll-forward, but it is not a month's rent —
        # printing it as "Month Rent" put 20,000 against Elimisha's July when
        # their rent is 22,500. It attracts no VAT either: whatever tax was due
        # is already inside the figure carried.
        if OPENING_MARKER in (arr.waive_notes or ""):
            # A nil opening position is not an event. Sarah & Hussein Hamisi
            # start clean on the Road Block statement, and printing
            # "Balance brought forward - July-2026" against an empty amount
            # column reads as a missing figure rather than as nothing owed.
            if base:
                # An opening position is the state of the account at the start
                # of the period, so it is dated there and sorts ahead of
                # everything else that day — not on a move-in or billing date.
                events.append((
                    period, _ORDER_OPENING,
                    f"Balance brought forward - {period_label}", base, ZERO, period,
                ))
        else:
            # VAT is read from the row, not recomputed. Not every commercial
            # letting is rated — MCG02 is billed with none — and deriving 16%
            # here charged tax on the statement that the ledger never raised.
            vat = _money(arr.expected_vat)
            # Likewise a month carrying no charge — a period the roll spans but
            # billing never raised — is left off rather than printed as a rent
            # line with nothing beside it.
            if base:
                events.append((
                    posting, _ORDER_RENT, f"Month Rent - {period_label}", base, ZERO, period,
                ))
            if vat > 0:
                events.append((posting, _ORDER_VAT, "16% VAT on Rent", vat, ZERO, period))

        # A waiver discharges the obligation just as cash does. Without this
        # credit the statement kept showing debt the business had already
        # written off — permanently, since the charge row is never removed.
        waived = _money(arr.waived_amount)
        if waived > 0:
            label = f"Waiver - {period_label}"
            if arr.waive_notes:
                label = f"{label} ({arr.waive_notes})"
            events.append((posting, _ORDER_WAIVER, label, ZERO, waived, period))

    for util in (
        UtilityCharge.objects.filter(tenant=tenant).filter(books.utilities_q())
        .order_by("posting_date", "id")
    ):
        if as_of and util.posting_date > as_of:
            continue
        invoiced = invoiced_with(util)
        amount = _money(util.amount)
        if amount < 0:
            # A negative "charge" is money the landlord is giving back — DON2B's
            # 2,096 August credit, or a reconcile correcting an over-posted
            # reading downwards. Printed in the invoice column it read as water
            # billed at a negative price. It goes in the payments column as a
            # credit instead: invoice minus payment is unchanged, so the running
            # balance, the total due and the brought-forward figure all stay put.
            events.append((
                util.posting_date, _ORDER_UTILITY, f"Credit - {util.description()}",
                ZERO, -amount, invoiced,
            ))
        else:
            events.append((
                util.posting_date, _ORDER_UTILITY, util.description(),
                amount, ZERO, invoiced,
            ))

    # Every credit the tenant sent, shown the way they sent it.
    #
    # One bank transfer is often stored as several Payment rows: FIFO splits a
    # credit across the periods it settles, and a move-in transfer is cut into a
    # deposit and a first month. Those splits are our bookkeeping, not the
    # tenant's payment, so rows are regrouped by (date, bank reference) before
    # printing. Fortcom sent 75,000 once and it belongs on the statement once —
    # as four lines it reads like four payments they did not make.
    #
    # Deposits used to be left out of the ledger entirely, on the sound
    # reasoning that a refundable liability must not reduce the rent owed. But
    # dropping them from BOTH columns meant a tenant who transferred 75,000 got
    # a statement acknowledging 25,000, with no sign of the rest. They are now
    # shown the way the landlord's own statement shows them: the money received
    # in full, and the deposit invoiced straight back out on the same date. The
    # pair nets to nothing against rent — the closing balance, the summary box
    # and the "Security Deposit" breakdown line are all unchanged — while the
    # tenant can see what they paid.
    #
    # Voided payments stay out: that money was never really received.
    payments = (
        Payment.objects.filter(tenant=tenant, voided_at__isnull=True)
        .filter(books.payments_q())
        .order_by("payment_date", "created_at")
    )
    credits: dict[tuple, list[Decimal]] = {}
    for pay in payments:
        if as_of and pay.payment_date > as_of:
            continue
        # A blank reference cannot be grouped on — falling back to the row's own
        # id keeps those payments on separate lines instead of collapsing
        # unrelated cash into one.
        key = (pay.payment_date, pay.reference or f"\x00{pay.pk}")
        slot = credits.setdefault(key, [ZERO, ZERO])
        slot[0] += _money(pay.amount)
        if pay.payment_type == PaymentType.DEPOSIT:
            slot[1] += _money(pay.amount)

    for (posting, _ref), (total, deposit) in credits.items():
        events.append((posting, _ORDER_PAYMENT, "Payment Received", ZERO, total, posting))
        if deposit > 0:
            events.append((
                posting, _ORDER_DEPOSIT, _deposit_label(tenant, deposit),
                deposit, ZERO, posting,
            ))

    # Credits on account (Add Credit) and the refunds paid out of them. A
    # credit sits in the payments column, like money received; a credit note
    # that gives VAT back shows that VAT on its own line, the way rent and its
    # VAT are shown. A refund is money going back to the tenant, so it sits in
    # the charges column and brings a credit balance back towards nil.
    # Applying a credit to a later invoice adds no row: the credit already
    # counted in full when it was issued. Voided credits and refunds stay off,
    # as voided payments do.
    for credit in issued_credits([tenant.pk]).filter(books.credits_q()).order_by("credit_date", "id"):
        if as_of and credit.credit_date > as_of:
            continue
        label = "Credit Note" if credit.credit_type == CreditType.CREDIT_NOTE else "Credit"
        events.append((
            credit.credit_date, _ORDER_CREDIT,
            f"{label} {credit.number} - {credit.description}",
            ZERO, _money(credit.net_amount), credit.credit_date,
        ))
        if credit.vat_amount:
            events.append((
                credit.credit_date, _ORDER_CREDIT_VAT, "16% VAT credited",
                ZERO, _money(credit.vat_amount), credit.credit_date,
            ))

    for refund in sent_refunds([tenant.pk]).filter(books.refunds_q()).order_by("sent_on", "id"):
        if as_of and refund.sent_on > as_of:
            continue
        how = refund.get_method_display()
        if refund.reference:
            how = f"{how} {refund.reference}"
        events.append((
            refund.sent_on, _ORDER_REFUND, f"Refund Paid {refund.number} - {how}",
            _money(refund.amount), ZERO, refund.sent_on,
        ))

    events.sort(key=lambda e: (e[0], e[1]))

    # Summed over the periods that closed, not read off the running balance at
    # some row. The rows are sequenced by the date they show, which no longer
    # tracks the period they belong to, so a prefix of the printed ledger is not
    # the same thing as "everything before this month" any more.
    brought_forward = ZERO
    if period_start:
        brought_forward = sum(
            (invoice - payment
             for _shown, _o, _d, invoice, payment, period in events
             if period < period_start),
            ZERO,
        )

    if show_from:
        folded = sum(
            (invoice - payment
             for shown, _o, _d, invoice, payment, _p in events if shown < show_from),
            ZERO,
        )
        events = [e for e in events if e[0] >= show_from]
        # Nil is left off, as it is for a nil opening position above.
        if folded:
            events.insert(0, (
                show_from, _ORDER_OPENING, "Balance brought forward",
                max(folded, ZERO), max(-folded, ZERO), show_from,
            ))

    rows = []
    balance = ZERO
    for i, (shown, _order, desc, invoice, payment, _period) in enumerate(events, start=1):
        balance = balance + invoice - payment
        rows.append({
            "index": i,
            "posting_date": _fmt_date(shown),
            "description": desc,
            "description_lines": desc.split("\n"),
            # Whole shillings across the ledger columns. The landlord's sheet
            # carries no cents in the body — every charge is a round figure —
            # and ".00" six times a row only competes with the balance.
            "invoice_amount": _fmt_money_whole(invoice) if invoice else "",
            "payment": _fmt_money_whole(payment) if payment else "",
            "balance": _fmt_balance(balance),
            "balance_negative": balance < 0,
        })
    return rows, balance, brought_forward


def _unit_descriptor(tenant) -> str:
    """Right-hand cell on the statement.

    Honors `Unit.statement_descriptor` when set; otherwise falls back to a
    sensible default ("Unit G05 — Building Name", or "Units MCG05 + MCG06 — …"
    for a combined space).
    """
    unit = tenant.unit
    explicit = getattr(unit, "statement_descriptor", "") or ""
    if explicit:
        return explicit
    space = unit.space_units
    noun = "Units" if len(space) > 1 else "Unit"
    return f"{noun} {unit.space_label} — {unit.building.name}"


def build_statement(
    tenant,
    *,
    statement_date: _dt.date | None = None,
    as_of: _dt.date | None = None,
    period: tuple[int, int] | None = None,
    months: int | None = None,
) -> dict:
    """
    Build the full rent-statement payload for ``tenant``.

    Parameters
    ----------
    tenant          : tenants.models.Tenant (ideally with unit__building prefetched)
    statement_date  : the "as at" date printed on the statement (default: today)
    as_of           : if given, only ledger rows on or before this date are included
                      (used when re-issuing a statement tied to a past payment)
    period          : the ``(year, month)`` the statement is *about* — which
                      month lands in the "Current Month" box and sets the due
                      date. Defaults to the month ``statement_date`` falls in.
                      The scheduled run passes it explicitly because the two
                      diverged when statements moved to the 25th: the statement
                      drawn on 25 August 2026 is the September one. Callers
                      that pass ``as_of`` must leave this alone — cutting the
                      ledger short of the stated month would leave the summary
                      box no longer footing to the ledger's closing balance.
    months          : itemise only this many billing months, ending with
                      ``period``; anything earlier becomes one "Balance brought
                      forward" row. None (the default) prints the full history.
                      Only the ledger rows change — every total is the same.
    """
    statement_date = statement_date or _dt.date.today()
    period = period or (statement_date.year, statement_date.month)
    period_year, period_month = period
    unit = tenant.unit
    building = unit.building
    is_business = unit.classification == UnitClassification.BUSINESS

    # Due date: the tenant's due-day within the month being billed, e.g. the
    # September statement drawn on 25 Aug 2026 is due "5th September 2026". It
    # used to be read off the month after the statement date, which said the
    # same thing while statements were issued in arrears and says the wrong
    # thing now that they are issued a month ahead.
    import calendar
    _dday = min(int(tenant.due_day), calendar.monthrange(period_year, period_month)[1])
    due_date = f"{_ordinal(_dday)} {_dt.date(period_year, period_month, _dday).strftime('%B %Y')}"

    # "Current month" = the most recent rent obligation on/before the period
    # being billed. A tenant with nothing raised for that month yet falls back
    # to the latest one that was, so the statement still states a real charge.
    from . import books
    from .models import Arrears

    current_q = Arrears.objects.filter(
        books.arrears_q(),
        tenant=tenant,
        period_year__lte=period_year,
    )
    current = (
        current_q.filter(period_year__lt=period_year)
        | current_q.filter(period_year=period_year, period_month__lte=period_month)
    ).order_by("-period_year", "-period_month").first()

    # The months the summary box states as "current": the one row above, or for
    # a quarterly letting every month of that row's quarter, which went out on
    # one invoice. Brought-forward, payments received and the credits below all
    # cut at the start of this block, so the box still foots to the ledger.
    from .billing_calendar import is_quarterly, quarter_bounds

    current_rows = [current] if current is not None else []
    if current is not None and is_quarterly(tenant):
        (fy, fm), (ly, lm) = quarter_bounds((current.period_year, current.period_month))
        current_rows = list(
            Arrears.objects.filter(
                books.arrears_q(),
                tenant=tenant, period_year=fy, period_month__gte=fm, period_month__lte=lm,
            ).order_by("period_month")
        )
    first_row, last_row = (current_rows[0], current_rows[-1]) if current_rows else (None, None)

    period_start = (
        _dt.date(first_row.period_year, first_row.period_month, 1) if first_row is not None else None
    )
    period_end = (
        _dt.date(last_row.period_year, last_row.period_month,
                 calendar.monthrange(last_row.period_year, last_row.period_month)[1])
        if last_row is not None else None
    )
    rows, balance, arrears_bf = _build_ledger(
        tenant, as_of=as_of, period_start=period_start,
        show_from=_window_opens_on(tenant, period, months) if months else None,
    )

    if current_rows:
        current_base = _money(sum((r.expected_rent for r in current_rows), ZERO))
        current_period_label = _month_name(first_row.period_month, first_row.period_year)
        if last_row is not first_row:
            current_period_label = (
                f"{_dt.date(2000, first_row.period_month, 1):%B}–"
                f"{_month_name(last_row.period_month, last_row.period_year)}"
            )
    else:
        current_base = ZERO
        current_period_label = _month_name(period_month, period_year)

    # Read the VAT actually raised rather than deriving it, for the same reason
    # the ledger rows do: a commercial unit is not necessarily VAT-rated.
    vat_on_rent = _money(sum((r.expected_vat for r in current_rows), ZERO))
    total_due = balance

    # Money received against the current period. The summary used to have no
    # payments line at all, so "Arrears / Others" — derived as
    # `total_due - rent - VAT` — silently absorbed whatever the tenant had paid
    # and swung negative the moment they settled the month. Sidai Healthcare
    # (MCF12) read "Arrears / Others -48,760" beside a current month of 50,655
    # that had in fact been paid in full; 61 of 80 active tenants showed a
    # negative figure there. Showing the payment on its own line lets the
    # arrears line go back to meaning what it says.
    from .models import Payment, PaymentType, UtilityCharge

    payments_q = Payment.objects.filter(
        books.payments_q(), tenant=tenant, voided_at__isnull=True
    ).exclude(payment_type=PaymentType.DEPOSIT)
    if current_rows:
        # The statement and monthly rent roll report cash in the month it was
        # received. ``period_*`` is retained for FIFO arrears allocation and
        # must not make an August receipt disappear into a June/July summary.
        # A quarterly letting's block is its quarter, so cash anywhere in it.
        payments_q = payments_q.filter(
            payment_date__gte=period_start, payment_date__lte=period_end,
        )
    else:
        payments_q = payments_q.none()
    if as_of:
        payments_q = payments_q.filter(payment_date__lte=as_of)
    payments_received = _money(payments_q.aggregate(t=Sum("amount"))["t"])

    # Credits added (Add Credit) and refunds paid out in the period being
    # stated. Each keeps its own summary line for the same reason payments do:
    # netted silently into "Arrears / Others", a credit would make that line
    # read as arrears the tenant never had. The cut on the date matches the one
    # the ledger makes for brought-forward, so earlier ones are already inside
    # Arrears B/F and nothing is counted twice.
    from .credits import issued_credits, sent_refunds

    credits_q = issued_credits([tenant.pk]).filter(books.credits_q())
    refunds_q = sent_refunds([tenant.pk]).filter(books.refunds_q())
    if period_start:
        credits_q = credits_q.filter(credit_date__gte=period_start)
        refunds_q = refunds_q.filter(sent_on__gte=period_start)
    if as_of:
        credits_q = credits_q.filter(credit_date__lte=as_of)
        refunds_q = refunds_q.filter(sent_on__lte=as_of)
    account_credits = _money(credits_q.aggregate(t=Sum("amount"))["t"])
    refunds_paid = _money(refunds_q.aggregate(t=Sum("amount"))["t"])

    # Derived so the column always foots to `total_due`, which is the ledger's
    # own closing balance. With payments, credits and refunds shown separately
    # this resolves to the arrears genuinely brought forward from earlier
    # periods.
    arrears_others = (
        total_due - current_base - vat_on_rent + payments_received
        + account_credits - refunds_paid
    )

    # --- Receipt breakdown (Feature 7) ---------------------------------------
    # Five named figures for the SMS/email receipt, each sourced from real
    # records. These are informational: the authoritative amount owed remains
    # `total_due` ("Unpaid Balance"). They are additive to the account rather
    # than a re-derivation of the net balance.

    #  Security deposit held = what 2100 holds for the tenant (up to as_of):
    #  deposit payments plus any deposit the cutover posted without a payment.
    #  An edit to the deposit is booked (``adjust_deposit_held``), so this is
    #  also the figure the director last set.
    from apps.tenants.deposits import deposit_held_on_books, expected_deposit, has_agreed_deposit

    security_deposit = _money(deposit_held_on_books(tenant, as_of=as_of))
    deposit_is_agreed = has_agreed_deposit(tenant)

    #  Arrears brought forward comes off the ledger above — the running balance
    #  the month before the current one closed on. It used to be a separate
    #  `Sum(Arrears.balance)` over earlier periods, which is the arrears
    #  subledger's opinion rather than the statement's own: the subledger
    #  allocates a receipt to the debt it settles and stores `amount_paid` per
    #  period, while every other figure on the statement is derived from the
    #  Payment records themselves. Where the two disagreed the statement
    #  contradicted itself — Sarah & Hussein Hamisi's Road Block statement
    #  showed "Arrears Brought Forward 8,300" for a June that had been settled
    #  in full, against an unpaid balance of nil on the same page.
    arrears_bf = _money(arrears_bf)

    #  Other charges = the water and other costs on the invoice being stated.
    #  It used to sum every utility charge the tenant ever had, but the ledger
    #  already folds earlier invoices into Arrears Brought Forward, so from a
    #  tenant's second water bill the breakdown counted last month's water
    #  twice. The cut is the one `_build_ledger` makes for brought-forward —
    #  on the invoice a charge rides on, against the current period's start —
    #  so the two figures partition the charges between them. Metered water
    #  rides on the NEXT month's invoice: the October statement's Other Charges
    #  is September's water. With no rent period on file there is nothing
    #  brought forward, and every charge belongs here.
    #
    #  Credits are split out rather than netted in: a landlord credit is not
    #  negative water, and "Other Charges -2,096" is what the tenant used to see.
    util_q = UtilityCharge.objects.filter(books.utilities_q(), tenant=tenant)
    if as_of:
        util_q = util_q.filter(posting_date__lte=as_of)
    on_this_invoice = [
        _money(u.amount) for u in util_q
        if not period_start or invoiced_with(u) >= period_start
    ]
    other_charges = _money(sum((a for a in on_this_invoice if a > 0), ZERO))
    other_credits = _money(ZERO - sum((a for a in on_this_invoice if a < 0), ZERO))

    #  Rent income code depends on the unit's tax classification.
    rent_code = RENT_COMMERCIAL if is_business else RENT_RESIDENTIAL
    rent_name = "Commercial Rental Income" if is_business else "Residential Rental Income"

    # Payment options: prefer per-building values, fall back to the Wilkem
    # Ventures defaults so the statement never shows the placeholder text.
    paybill_number, paybill_account = paybill_details(unit)
    bank_name = building.bank_name or DEFAULT_BANK_NAME
    bank_branch = building.bank_branch or DEFAULT_BANK_BRANCH
    bank_account = building.bank_account or DEFAULT_BANK_ACCOUNT
    bank_account_name = building.bank_account_name or DEFAULT_BANK_ACCOUNT_NAME

    return {
        # --- header ---
        "entity_name": building.legal_name or DEFAULT_ENTITY_NAME,
        "building_name": building.name,
        "building_address": building.address or "",
        "postal_address": building.postal_address or DEFAULT_POSTAL_ADDRESS,
        "contact_phone": building.contact_phone or DEFAULT_CONTACT_PHONE,
        "contact_email": building.contact_email or DEFAULT_CONTACT_EMAIL,
        "statement_date": _fmt_date(statement_date),
        "due_date": due_date,

        # --- customer ---
        "tenant_name": tenant.full_name,
        "care_of": getattr(tenant, "care_of", "") or "",
        "kra_pin": tenant.kra_pin or "",
        "tenant_phone": tenant.phone or "",
        "unit_label": unit.label,
        "unit_descriptor": _unit_descriptor(tenant),

        # --- summary ---
        "is_business": is_business,
        "arrears_others": _fmt_money(arrears_others),
        "current_month_rent": _fmt_money(current_base),
        # What the summary box prints on its "Current Month Rent" line: the
        # month's rent with its VAT inside it, the way the landlord's statement
        # states it. The two parts stay available separately above — the COA
        # breakdown and the SMS still need them apart.
        "current_month_charged": _fmt_money(current_base + vat_on_rent),
        "current_period_label": current_period_label,
        "vat_on_rent": _fmt_money(vat_on_rent),
        "payments_received": _fmt_money(payments_received),
        # Decimal("0.00") is falsy, so the template hides the row entirely for a
        # tenant who has not yet paid this month — the summary then reads
        # exactly as it always did.
        "payments_received_value": payments_received,
        # Credits and refunds in the period, each on its own line and hidden
        # when nil like payments are.
        "account_credits": _fmt_money(account_credits),
        "account_credits_value": account_credits,
        "refunds_paid": _fmt_money(refunds_paid),
        "refunds_paid_value": refunds_paid,
        # What a tenant-facing summary calls "Less: Credits" — landlord water
        # credits and credits on account together.
        "credits_total": _fmt_money(other_credits + account_credits),
        "credits_total_value": other_credits + account_credits,
        # A tenant in credit reads "Credit on Account", not a negative balance.
        "in_credit": total_due < 0,
        "credit_on_account": _fmt_money(-total_due) if total_due < 0 else _fmt_money(ZERO),
        "credit_on_account_whole": _fmt_money_whole(-total_due) if total_due < 0 else "0",
        "total_due": _fmt_money(total_due),
        "total_due_whole": _fmt_money_whole(total_due),
        "total_due_value": total_due,
        "due_day_ordinal": _ordinal(tenant.due_day),

        # --- receipt breakdown: the named totals ---
        "security_deposit": _fmt_money(security_deposit),
        "security_deposit_value": security_deposit,
        # The agreed figure, printed beside what is held only where the
        # director overrode the rule — the rule itself is not news to a tenant.
        "deposit_is_agreed": deposit_is_agreed,
        "agreed_deposit": _fmt_money(expected_deposit(tenant)) if deposit_is_agreed else "",
        "arrears_bf": _fmt_money(arrears_bf),
        "month_rent": _fmt_money(current_base),
        "other_charges": _fmt_money(other_charges),
        "other_charges_value": other_charges,
        "other_credits": _fmt_money(other_credits),
        "other_credits_value": other_credits,
        "rent_plus_arrears": _fmt_money(current_base + arrears_bf),
        "unpaid_balance": _fmt_money(total_due),

        # Each receipt line itemised with the GL code it posts to, so the
        # statement reconciles directly against the Chart of Accounts.
        # (label, amount, coa_code, coa_name)
        "breakdown_lines": [
            ("Security Deposit", _fmt_money(security_deposit), DEPOSITS_HELD, "Tenant Security Deposits Held"),
            ("Arrears Brought Forward", _fmt_money(arrears_bf), RENT_RECEIVABLE, "Accounts Receivable (Rent Arrears)"),
            ("Month Rent", _fmt_money(current_base), rent_code, rent_name),
            ("Other Charges", _fmt_money(other_charges), SERVICE_CHARGE_UTILITIES, "Service Charge / Utilities"),
            # Only when there is one, so a tenant with no credit sees the
            # breakdown exactly as before.
            *(
                [("Less: Credits", f"({_fmt_money(other_credits)})", SERVICE_CHARGE_UTILITIES, "Service Charge / Utilities")]
                if other_credits else []
            ),
            *(
                [("Less: Credit on Account", f"({_fmt_money(account_credits)})", RENT_RECEIVABLE, "Accounts Receivable (Rent Arrears)")]
                if account_credits else []
            ),
            *(
                [("Add: Refunds Paid", _fmt_money(refunds_paid), RENT_RECEIVABLE, "Accounts Receivable (Rent Arrears)")]
                if refunds_paid else []
            ),
            ("Rent + Arrears", _fmt_money(current_base + arrears_bf), RENT_RECEIVABLE, "Accounts Receivable (Rent Arrears)"),
            ("Unpaid Balance", _fmt_money(total_due), RENT_RECEIVABLE, "Accounts Receivable (Rent Arrears)"),
        ],

        # --- payment options ---
        "paybill_number": paybill_number,
        "paybill_account": paybill_account,
        "has_paybill": bool(paybill_number),
        "bank_name": bank_name,
        "bank_branch": bank_branch,
        "bank_account": bank_account,
        "bank_account_name": bank_account_name,
        "has_bank": bool(bank_account),

        # --- ledger ---
        "ledger_months": months,
        "rows": rows,
    }
