"""Tenant serializers — updated with deposit refund, notice, and edit fields."""
from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.utils import timezone
from rest_framework import serializers

from apps.payments.models import PaymentSource

from .models import DocumentType, Tenant, TenantDocument


class OptionalDateField(serializers.DateField):
    """A date that may be left empty.

    DRF only treats ``null`` or an absent key as "not given"; an empty string
    is parsed as a date and rejected with "Date has wrong format". The
    dashboard's date box sends ``""`` when it is blank, so an optional date
    such as the deposit's "Date received" blocked the whole registration.
    """

    def to_internal_value(self, value):
        if isinstance(value, str) and not value.strip():
            return None
        return super().to_internal_value(value)


def _money(value) -> str:
    """Quantize a monetary value to 2 dp and return it as an exact string."""
    return str(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def outstanding_balance(tenant):
    """Sum of the tenant's uncleared arrears balances."""
    from django.db.models import Sum

    from apps.payments import books

    return (
        tenant.arrears.filter(books.arrears_q(), is_cleared=False)
        .aggregate(total=Sum("balance"))["total"] or 0
    )


def current_rent_roll_balance(tenant):
    """Return the current month's net balance from the canonical rent roll.

    ``Arrears.balance`` is deliberately non-negative and only represents rent
    obligations. The balance the product shows must also carry utility charges
    and overpayments, so it comes from the same roll-forward the tenant detail
    page draws. This keeps a credit visible as a negative balance.
    """
    from apps.payments.monthly_ledger import current_balance

    return current_balance(tenant, today=timezone.localdate())


def rent_roll_balances(tenants):
    """``{tenant_id: balance}`` for a page of tenants, in three queries.

    A list view that called :func:`current_rent_roll_balance` per row issued
    three queries per tenant. Views pass this through the serializer context
    instead.
    """
    from apps.payments.monthly_ledger import current_balances

    return current_balances(tenants, today=timezone.localdate())


def live_payments(tenant):
    """Payments that still count — a voided payment is money that never was.

    ``Payment`` rows are immutable, so a mistake is unwound by stamping
    ``voided_at`` and posting a mirror journal entry. Every balance, arrears and
    income figure excludes them; ``total_paid`` did not, so a voided receipt kept
    inflating the tenant's paid-to-date long after it had been reversed.

    A tenant whose books were restarted (``payments.books``) counts from the
    restart: money from before it is inside the opening balance already.
    """
    from apps.payments import books

    return tenant.payments.filter(books.payments_q(), voided_at__isnull=True)


# The database refuses these (CheckConstraints since #309); saying so here
# turns what was a 500 from the constraint into a 400 naming the field.
MONEY_AND_DAY_LIMITS = {
    "monthly_rent": {"min_value": 0},
    "deposit_paid": {"min_value": 0},
    "due_day": {"min_value": 1, "max_value": 31},
}

#: How far past the move-in month the first rent month may be set. A month is
#: the real case (keys on the 31st, rent from the 1st); two covers a fit-out
#: period. Anything further is a typo or a rent-free deal that belongs in a
#: waiver the landlord can see, not a silently skipped month.
FIRST_RENT_MAX_MONTHS_AFTER_MOVE_IN = 2


def clean_first_rent_month(value, move_in):
    """The first rent month as the 1st of its month, checked against move-in.

    Blank stays blank — the move-in month. Raises ValidationError naming the
    field when it is before the move-in month or too far after it.
    """
    if not value:
        return None
    value = value.replace(day=1)
    if not move_in:
        return value
    start = (move_in.year, move_in.month)
    period = (value.year, value.month)
    if period < start:
        raise serializers.ValidationError({
            "first_rent_month": "The first rent month cannot be before the move-in month.",
        })
    if (period[0] - start[0]) * 12 + period[1] - start[1] > FIRST_RENT_MAX_MONTHS_AFTER_MOVE_IN:
        raise serializers.ValidationError({
            "first_rent_month": (
                f"The first rent month can be at most {FIRST_RENT_MAX_MONTHS_AFTER_MOVE_IN} "
                "months after the move-in month. Record a longer rent-free period as a waiver."
            ),
        })
    return value


class TenantDocumentSerializer(serializers.ModelSerializer):
    """A KYC document's details. Never a file URL: the bytes are only served by
    the authenticated ``documents/<id>/download/`` action."""

    doc_type_display = serializers.CharField(source="get_doc_type_display", read_only=True)
    # False when a pre-database upload was wiped from disk by a deploy; the
    # page then asks for the document again.
    available = serializers.SerializerMethodField()

    class Meta:
        model = TenantDocument
        fields = [
            "id", "tenant", "doc_type", "doc_type_display", "original_name",
            "content_type", "size", "available", "uploaded_at",
        ]
        read_only_fields = fields

    def get_available(self, obj) -> bool:
        if obj.stored_in_db:
            return True
        return bool(obj.file) and obj.file.storage.exists(obj.file.name)


#: What a tenant owes, has paid and holds on deposit. The property side
#: (who lives where, rent, contacts, KYC) is for anyone who sees properties;
#: this is for those who may see the books - not a caretaker.
MONEY_FIELDS = (
    "balance", "payment_status", "deposit_paid", "deposit_months", "expected_deposit",
    "deposit_shortfall", "agreed_deposit", "deposit_is_agreed", "deposit_refund_percentage",
    "deposit_refund_amount", "total_paid", "total_arrears",
)


def sees_money(context) -> bool:
    """Whether the request behind this serializer may see the books.

    No request (a management command, an export built in code) means a trusted
    caller, so nothing is hidden.
    """
    from apps.accounts import access

    request = context.get("request")
    if request is None or not getattr(request, "user", None):
        return True
    return access.has_capability(request.user, access.Cap.VIEW_FINANCE)


class HidesMoneyMixin:
    """Leaves the money fields off - not merely blanked, and never computed -
    for someone without the books. The API's access policy already keeps them
    off the payment pages; this closes the same door on the tenant record."""

    def get_fields(self):
        fields = super().get_fields()
        if not sees_money(self.context):
            for name in MONEY_FIELDS:
                fields.pop(name, None)
        return fields


class TenantListSerializer(HidesMoneyMixin, serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)
    unit_label = serializers.CharField(source="unit.label", read_only=True)
    building_name = serializers.CharField(source="unit.building.name", read_only=True)
    building_id = serializers.IntegerField(source="unit.building.id", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    kyc_status_display = serializers.CharField(source="get_kyc_status_display", read_only=True)
    balance = serializers.SerializerMethodField()
    payment_status = serializers.SerializerMethodField()

    class Meta:
        model = Tenant
        fields = [
            "id", "full_name", "first_name", "last_name", "phone", "email",
            "unit", "unit_label", "building_name", "building_id",
            "monthly_rent", "deposit_paid", "due_day", "is_billable",
            "status", "status_display",
            "kyc_status", "kyc_status_display", "balance", "payment_status",
            "move_in_date", "move_out_date", "notice_date", "intended_move_out_date",

        ]

    def _outstanding(self, obj):
        """Uncleared arrears balance — prefers the queryset annotation,
        falls back to a query if the object was fetched without it."""
        balance = getattr(obj, "outstanding_balance", None)
        if balance is None:
            balance = outstanding_balance(obj)
        return balance or 0

    def get_balance(self, obj):
        return _money(self._rent_roll(obj))

    def _rent_roll(self, obj):
        """The rent-roll balance, from the view's batch when it supplied one."""
        batch = self.context.get("rent_roll_balances")
        if batch is not None and obj.pk in batch:
            return batch[obj.pk]
        return current_rent_roll_balance(obj)

    def get_payment_status(self, obj):
        return "in_arrears" if self._outstanding(obj) > 0 else "paid"


class TenantDetailSerializer(HidesMoneyMixin, serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)
    unit_label = serializers.CharField(source="unit.label", read_only=True)
    building_name = serializers.CharField(source="unit.building.name", read_only=True)
    building_id = serializers.IntegerField(source="unit.building.id", read_only=True)
    # Commercial and residential lettings differ on the page: commercial is
    # VAT-rated and takes a three-month deposit against the residential one, so
    # the detail view needs to know which it is rather than inferring it from
    # whatever figures happen to be loaded.
    unit_classification = serializers.CharField(source="unit.classification", read_only=True)
    # What the deposit SHOULD be, so the card has something to hold `deposit_paid`
    # against. Derived, never stored: the rule is policy and `deposit_paid` is
    # cash received, and conflating them is how an unquestioned figure survives.
    deposit_months = serializers.SerializerMethodField()
    expected_deposit = serializers.SerializerMethodField()
    deposit_shortfall = serializers.SerializerMethodField()
    # Set when the landlord agreed a figure the rule does not produce, in which
    # case `expected_deposit` IS that figure and describing it as months of rent
    # would be a lie.
    deposit_is_agreed = serializers.SerializerMethodField()
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    documents = serializers.SerializerMethodField()
    # Payment analytics
    total_paid = serializers.SerializerMethodField()
    total_arrears = serializers.SerializerMethodField()
    # Mirrors TenantListSerializer. The detail page drives its arrears styling
    # and the "Remind" button off this field; omitting it left every tenant
    # reading as `undefined` — arrears rendered in the green "all paid" colour
    # and the reminder button was unreachable no matter how much was owed.
    payment_status = serializers.SerializerMethodField()
    # KYC
    kyc_status_display = serializers.CharField(source="get_kyc_status_display", read_only=True)
    kyc_complete = serializers.BooleanField(read_only=True)
    kyc_missing_items = serializers.ListField(child=serializers.CharField(), read_only=True)
    kyc_verified_by_name = serializers.CharField(source="kyc_verified_by.get_full_name", read_only=True, default=None)
    # Every tenancy this person has held, this one included, so a returning
    # tenant's page links to where they were before and where they went next.
    tenancies = serializers.SerializerMethodField()
    # The units this tenancy occupies: just its own, or every unit in the
    # combined commercial space it heads (apps.buildings.spaces).
    space_units = serializers.SerializerMethodField()
    space_label = serializers.CharField(source="unit.space_label", read_only=True)

    class Meta:
        model = Tenant
        fields = [
            "id", "full_name", "first_name", "last_name", "id_number", "kra_pin",
            "phone", "email", "emergency_contact", "emergency_phone", "care_of",
            "unit", "unit_label", "building_name", "building_id", "unit_classification",
            "space_units", "space_label",
            "monthly_rent", "deposit_paid", "due_day", "is_billable", "billing_frequency",
            "vat_exempt", "first_rent_month",
            "deposit_months", "expected_deposit", "deposit_shortfall",
            "agreed_deposit", "deposit_is_agreed",

            "deposit_refund_percentage", "deposit_refund_amount",
            "move_in_date", "move_out_date",
            "notice_date", "intended_move_out_date",
            "status", "status_display", "move_out_notes", "notes",
            "kyc_status", "kyc_status_display", "kyc_complete", "kyc_missing_items",
            "kyc_verified_at", "kyc_verified_by", "kyc_verified_by_name", "kyc_notes",
            "documents", "total_paid", "total_arrears", "payment_status",
            "tenancies",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "status", "move_out_date", "move_out_notes", "created_at", "updated_at",
            "kyc_status", "kyc_verified_at", "kyc_verified_by", "kyc_notes",
        ]

    def get_space_units(self, obj):
        return [
            {"id": u.id, "label": u.label, "monthly_rent": u.monthly_rent}
            for u in obj.unit.space_units
        ]

    def get_tenancies(self, obj):
        rows = (
            Tenant.objects.filter(id_number=obj.id_number)
            .select_related("unit", "unit__building")
            .order_by("move_in_date", "pk")
        )
        return [
            {
                "id": t.pk,
                "unit_label": t.unit.label,
                "building_name": t.unit.building.name,
                "move_in_date": t.move_in_date,
                "move_out_date": t.move_out_date,
                "status": t.status,
                "status_display": t.get_status_display(),
            }
            for t in rows
        ]

    def get_deposit_months(self, obj):
        from apps.tenants.deposits import deposit_months
        return deposit_months(obj)

    def get_expected_deposit(self, obj):
        from apps.tenants.deposits import expected_deposit
        return _money(expected_deposit(obj))

    def get_deposit_shortfall(self, obj):
        from apps.tenants.deposits import deposit_shortfall
        return _money(deposit_shortfall(obj))

    def get_deposit_is_agreed(self, obj):
        from apps.tenants.deposits import has_agreed_deposit
        return has_agreed_deposit(obj)

    def get_documents(self, obj):
        # Defer the bytes: a tenant page lists documents, it never needs them.
        return TenantDocumentSerializer(obj.documents.defer("data"), many=True).data

    def get_total_paid(self, obj):
        from django.db.models import Sum
        result = live_payments(obj).aggregate(total=Sum("amount"))["total"]
        return _money(result)

    def get_total_arrears(self, obj):
        """The rent-roll balance, so the detail page agrees with the list.

        This was the uncleared ``Arrears.balance`` sum, which knows nothing of
        utility charges and cannot go below zero — the same two blind spots
        that made the list disagree with the roll printed underneath it.
        """
        return _money(current_rent_roll_balance(obj))

    def get_payment_status(self, obj):
        return "in_arrears" if outstanding_balance(obj) > 0 else "paid"


class TenantCreateSerializer(serializers.ModelSerializer):
    """Register a new letting.

    ``deposit_paid`` is not just a note here: a non-zero figure is booked as a
    DEPOSIT payment by the view (see ``services.record_initial_deposit``), so
    the three fields below describe the money actually received — how it came
    in, when, and under what reference — exactly as the payments screen would
    ask for a deposit keyed in later. They are write-only: nothing stores them
    on the Tenant, they are carried through to the Payment.
    """

    deposit_source = serializers.ChoiceField(
        choices=PaymentSource.choices, required=False, default=PaymentSource.CASH,
        write_only=True,
        help_text="How the deposit was received. Ignored when the deposit is 0.",
    )
    deposit_date = OptionalDateField(
        required=False, allow_null=True, write_only=True,
        help_text="When the deposit was received. Defaults to the move-in date.",
    )
    deposit_reference = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=100, write_only=True,
        help_text="M-Pesa code, bank reference or receipt number for the deposit.",
    )
    first_rent_month = OptionalDateField(
        required=False, allow_null=True,
        help_text="First month charged rent. Blank = the move-in month.",
    )
    # Bank and M-Pesa money reaches the books through the Co-op feed. Booking it
    # here as well made a second deposit that staff then voided as a "double",
    # and the credit itself went on as rent.
    deposit_via_reconciliation = serializers.BooleanField(
        required=False, default=False, write_only=True,
        help_text="The deposit is coming by bank or M-Pesa: record it as agreed, "
                  "book nothing now, and split it off the credit in Reconciliation.",
    )

    class Meta:
        model = Tenant
        fields = [
            "id", "first_name", "last_name", "id_number", "kra_pin", "phone", "email",
            "emergency_contact", "emergency_phone", "unit",
            "monthly_rent", "deposit_paid", "due_day", "move_in_date", "first_rent_month",
            "notes", "is_billable", "billing_frequency",
            "deposit_source", "deposit_date", "deposit_reference",
            "deposit_via_reconciliation",
        ]
        extra_kwargs = MONEY_AND_DAY_LIMITS

    def validate(self, attrs):
        """A deposit is usually paid before the keys are handed over, so it may
        predate the move-in — but not be after today. Rent cannot start before move-in."""
        deposit_date = attrs.get("deposit_date")
        move_in = attrs.get("move_in_date")
        if deposit_date and deposit_date > timezone.localdate():
            raise serializers.ValidationError({
                "deposit_date": "The deposit cannot be dated in the future.",
            })
        attrs["first_rent_month"] = clean_first_rent_month(attrs.get("first_rent_month"), move_in)
        if attrs.get("deposit_via_reconciliation"):
            # Nothing received yet: the figure is what was agreed, and the card
            # shows nothing held, so the view books no deposit. The split on the
            # incoming credit reads the agreed figure (deposit_still_to_receive).
            agreed = attrs.get("deposit_paid") or Decimal("0")
            if agreed <= 0:
                raise serializers.ValidationError({
                    "deposit_paid": "Enter the deposit agreed, so Reconciliation knows how much of the payment is deposit.",
                })
            attrs["agreed_deposit"] = agreed
            attrs["deposit_paid"] = Decimal("0")
        return attrs

    def create(self, validated_data):
        # Pulled off before the model is built — they belong to the Payment the
        # view posts afterwards, not to the Tenant row.
        for key in ("deposit_source", "deposit_date", "deposit_reference", "deposit_via_reconciliation"):
            validated_data.pop(key, None)
        return super().create(validated_data)

    def validate_unit(self, unit):
        from apps.buildings.models import UnitStatus
        if unit.combined_into_id:
            raise serializers.ValidationError(
                f"{unit.label} is part of the combined space {unit.space_label}. "
                f"Let {unit.combined_into.label}, or take {unit.label} out of the space first."
            )
        if unit.status not in (UnitStatus.VACANT,):
            raise serializers.ValidationError("This unit is not vacant.")
        if Tenant.objects.filter(unit=unit, status__in=["active", "notice_given"]).exists():
            raise serializers.ValidationError("This unit already has an active tenant.")
        return unit


class TenantEditSerializer(serializers.ModelSerializer):
    """For admin editing of tenant details — rent, deposit, status.

    ``id_number`` is editable here on purpose. A tenancy can be recorded before
    the occupant's papers are to hand — the caretakers seeded by
    ``seed_caretaker_units`` carry a placeholder 'PENDING-<unit>' because the
    column is unique and required — and without this field the only way to
    replace one was a shell on the production box. Uniqueness is still enforced:
    ModelSerializer derives a UniqueValidator from the model, and it excludes
    the row being edited, so re-saving a tenant with their own ID is fine while
    taking somebody else's is rejected.
    """

    # An empty box means "back to the rule", not "agreed at zero" — a blank
    # arrives from the form as "" and would otherwise be rejected outright.
    agreed_deposit = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=0,
        required=False, allow_null=True,
    )
    first_rent_month = OptionalDateField(required=False, allow_null=True)

    class Meta:
        model = Tenant
        fields = [
            "first_name", "last_name", "id_number", "kra_pin", "phone", "email",
            "emergency_contact", "emergency_phone", "care_of",
            "monthly_rent", "deposit_paid", "agreed_deposit", "due_day",
            "is_billable", "billing_frequency", "vat_exempt", "first_rent_month",
            "deposit_refund_percentage",
            "notes",

        ]
        extra_kwargs = MONEY_AND_DAY_LIMITS

    def validate_first_rent_month(self, value):
        """Checked against move-in, and never moved past a month already charged.

        Moving it later than a month that is already on the books would leave
        that charge standing while the run treats the month as never owed.
        Clearing a wrongly raised month is a correction to the ledger, done by
        ``repair_first_rent_month``, not a side effect of editing the card.
        """
        from apps.payments.models import Arrears

        tenant = self.instance
        value = clean_first_rent_month(value, tenant.move_in_date if tenant else None)
        # The form sends this on every save; only moving it later can strand
        # a charge. Moving it earlier just lets the next run raise the months.
        if tenant is None or not value or (value.year, value.month) <= tenant.first_rent_period:
            return value
        stranded = (
            Arrears.objects.filter(tenant=tenant)
            .filter(
                models.Q(period_year__lt=value.year)
                | models.Q(period_year=value.year, period_month__lt=value.month)
            )
            .order_by("period_year", "period_month")
            .first()
        )
        if stranded:
            raise serializers.ValidationError(
                f"Rent for {stranded.period_month}/{stranded.period_year} is already "
                "charged. Ask the administrator to correct that month first."
            )
        return value

    def validate_id_number(self, value):
        """Trimmed, and never blanked — it is the tenant's identity on file."""
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("An ID number is required.")
        return value

    def to_internal_value(self, data):
        if data.get("agreed_deposit") in ("", " "):
            data = data.copy()
            data["agreed_deposit"] = None
        return super().to_internal_value(data)


class MoveOutNoticeSerializer(serializers.Serializer):
    """Record that a tenant has given move-out notice."""
    notice_date = serializers.DateField()
    intended_move_out_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")


class MoveOutSerializer(serializers.Serializer):
    """Finalise move-out.

    The refund percentage is bounded 0..100. `max_digits=5` alone accepted
    999.99, and the view multiplies `deposit_paid` by it — a typo could have
    authorised a refund of nine times the deposit held.
    """
    move_out_date = serializers.DateField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    deposit_refund_percentage = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, default=100,
        min_value=Decimal("0"), max_value=Decimal("100"),
    )


# What a returning tenant's new letting is made of. Everything else — who they
# are — is carried over from the tenancy they moved out of.
MOVE_IN_AGAIN_FIELDS = (
    "unit", "monthly_rent", "deposit_paid", "due_day", "move_in_date", "first_rent_month",
    "notes", "is_billable", "deposit_source", "deposit_date", "deposit_reference",
)


class DocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    doc_type = serializers.ChoiceField(choices=DocumentType.choices, default=DocumentType.OTHER)


class KycRejectSerializer(serializers.Serializer):
    """Reason is required when rejecting a tenant's KYC."""
    reason = serializers.CharField()
