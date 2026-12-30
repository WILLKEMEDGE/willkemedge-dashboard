"""Tenant API views — updated with move-out notice, deposit refund, and edit."""
from decimal import ROUND_HALF_UP, Decimal

from django.db import models, transaction
from django.db.models.functions import Coalesce
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts import access
from apps.buildings.unit_order import unit_sort_key
from apps.payments import books

from .models import Tenant, TenantDocument, TenantStatus
from .serializers import (
    MOVE_IN_AGAIN_FIELDS,
    DocumentUploadSerializer,
    KycRejectSerializer,
    MoveOutNoticeSerializer,
    MoveOutSerializer,
    TenantCreateSerializer,
    TenantDetailSerializer,
    TenantDocumentSerializer,
    TenantEditSerializer,
    TenantListSerializer,
    live_payments,
    rent_roll_balances,
    sees_money,
)
from .services import (
    IDENTITY_FIELDS,
    DepositAdjustmentError,
    FileValidationError,
    adjust_deposit_held,
    carry_over_identity,
    move_in_tenant,
    move_out_tenant,
    record_initial_deposit,
    sniff_content_type,
    validate_upload,
)


def _money(value) -> str:
    """Quantize a monetary value to 2 dp and return it as a string.

    Money is kept in Decimal end-to-end to avoid binary float drift; we
    serialize as a string so the JSON value is exact (e.g. "10000.00").
    """
    return str(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def render_to_pdf(template_src, context_dict=None):
    if context_dict is None:
        context_dict = {}
    from apps.payments.pdf_service import render_to_pdf as r2p
    return r2p(template_src, context_dict)




#: Terms on the tenant record that set what the tenant is billed or what the
#: books hold for them. Managing a tenancy (contacts, notice, KYC) is a property
#: job; changing these is recording money, so it needs both.
MONEY_TERMS = (
    "monthly_rent", "deposit_paid", "agreed_deposit", "is_billable",
    "billing_frequency", "vat_exempt", "first_rent_month",
)


def _changed_money_terms(serializer) -> list[str]:
    """The money terms this edit actually changes - the form resends them all."""
    instance, data = serializer.instance, serializer.validated_data
    return [f for f in MONEY_TERMS if f in data and data[f] != getattr(instance, f)]


def _require_money(user, fields) -> None:
    from rest_framework.exceptions import PermissionDenied

    if fields and not access.has_capability(user, access.Cap.RECORD_MONEY):
        raise PermissionDenied(
            "Changing what a tenant is billed or holds on deposit needs permission to record money "
            f"({', '.join(fields)})."
        )


class TenantViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # Active/notice tenants first, then moved-out, then by move-in date.
        # `outstanding_balance` = sum of uncleared arrears (positive = owed);
        # drives the paid/in-arrears filter and the balance column/CSV.
        qs = (
            Tenant.objects.select_related("unit", "unit__building")
            .annotate(
                outstanding_balance=Coalesce(
                    models.Sum(
                        "arrears__balance",
                        filter=models.Q(arrears__is_cleared=False) & books.arrears_q("arrears__"),
                    ),
                    models.Value(Decimal("0.00")),
                    output_field=models.DecimalField(max_digits=12, decimal_places=2),
                )
            )
            .order_by(
                models.Case(
                    models.When(status="active", then=0),
                    models.When(status="notice_given", then=1),
                    models.When(status="moved_out", then=2),
                    default=3,
                    output_field=models.IntegerField(),
                ),
                "-move_in_date",
            )
        )

        tenant_status = self.request.query_params.get("status")
        if tenant_status:
            qs = qs.filter(status=tenant_status)

        building_id = self.request.query_params.get("building")
        if building_id:
            qs = qs.filter(unit__building_id=building_id)

        unit_id = self.request.query_params.get("unit")
        if unit_id:
            qs = qs.filter(unit_id=unit_id)

        kyc = self.request.query_params.get("kyc_status")
        if kyc:
            qs = qs.filter(kyc_status=kyc)

        # Filtering by who owes says who owes, balance or not - so it's for
        # those who may see the books; anyone else gets the list unfiltered.
        payment_status = (
            self.request.query_params.get("payment_status")
            if access.has_capability(self.request.user, access.Cap.VIEW_FINANCE)
            else None
        )
        if payment_status == "in_arrears":
            qs = qs.filter(outstanding_balance__gt=0)
        elif payment_status == "paid":
            qs = qs.filter(outstanding_balance__lte=0)

        search = self.request.query_params.get("search")
        if search:
            qs = qs.filter(
                models.Q(first_name__icontains=search)
                | models.Q(last_name__icontains=search)
                | models.Q(id_number__icontains=search)
                | models.Q(phone__icontains=search)
            )

        # A caretaker sees the tenants in the buildings they look after.
        return access.scope(qs, self.request.user, "unit__building")

    def get_serializer_context(self):
        """Price the whole page's balances in one go.

        ``TenantListSerializer`` falls back to a per-row lookup when this is
        absent, which is correct but issues three queries a tenant. Batching
        here keeps the list at three queries however long it gets.
        """
        context = super().get_serializer_context()
        # Nobody without the books is shown a balance, so don't price one.
        if self.action == "list" and sees_money(context):
            page = getattr(self, "_page_for_balances", None)
            if page is not None:
                context["rent_roll_balances"] = rent_roll_balances(page)
        return context

    def paginate_queryset(self, queryset):
        page = super().paginate_queryset(queryset)
        self._page_for_balances = page if page is not None else list(queryset)
        return page

    def _walk_order(self, rows):
        """Order one property's roster the way the block is walked.

        Only applies when the page is filtered to a single building — across
        the whole portfolio a unit-label order would interleave properties and
        say nothing useful. Status stays the outer grouping so current tenants
        still come before moved-out ones; within each group the units run
        ground floor upwards. See apps.buildings.unit_order.
        """
        rows = list(rows)
        if not self.request.query_params.get("building"):
            return rows
        status_rank = {"active": 0, "notice_given": 1, "moved_out": 2}
        return sorted(
            rows,
            key=lambda t: (
                status_rank.get(t.status, 3),
                unit_sort_key(t.unit.label, t.unit.building.code),
            ),
        )

    def list(self, request, *args, **kwargs):
        rows = self._walk_order(self.filter_queryset(self.get_queryset()))
        page = self.paginate_queryset(rows)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        # An unpaginated list never reaches paginate_queryset with a page, so
        # make sure the batch is primed either way.
        self._page_for_balances = rows
        return Response(self.get_serializer(rows, many=True).data)

    def get_serializer_class(self):
        if self.action == "retrieve":
            return TenantDetailSerializer
        if self.action == "create":
            return TenantCreateSerializer
        if self.action in ("partial_update", "update"):
            return TenantEditSerializer
        return TenantListSerializer

    def perform_create(self, serializer):
        """Register the letting, occupy the unit, and book the deposit.

        All three in one transaction: a tenant recorded as holding a deposit
        whose money never reached the ledger is precisely the state this is
        here to prevent, so a failure to post it must take the registration
        down with it rather than leave the two disagreeing.
        """
        with transaction.atomic():
            self._register(serializer)

    def _register(self, serializer):
        data = serializer.validated_data
        # A non-zero deposit is booked to the ledger as it is registered.
        if Decimal(str(data.get("deposit_paid") or 0)) != 0:
            _require_money(self.request.user, ["deposit_paid"])
        tenant = serializer.save()
        move_in_tenant(tenant)
        record_initial_deposit(
            tenant,
            received_on=data.get("deposit_date") or tenant.move_in_date,
            source=data.get("deposit_source") or "cash",
            reference=data.get("deposit_reference", ""),
            created_by=self.request.user,
        )
        return tenant

    def perform_update(self, serializer):
        """Save the edit, and book any change the director made to the deposit.

        Only a figure the director actually changed is booked. The form sends
        ``deposit_paid`` on every save, and a tenant whose card and books
        already disagree must not have a deposit booked because someone fixed
        their phone number — ``sync_deposit_bookings`` is for those.
        """
        from rest_framework.exceptions import ValidationError

        _require_money(self.request.user, _changed_money_terms(serializer))
        before = serializer.instance.deposit_paid
        after = serializer.validated_data.get("deposit_paid", before)
        with transaction.atomic():
            tenant = serializer.save()
            if Decimal(str(after)) != Decimal(str(before)):
                try:
                    adjust_deposit_held(tenant, after, actor=self.request.user)
                except DepositAdjustmentError as exc:
                    raise ValidationError({"deposit_paid": [str(exc)]}) from exc

    @action(detail=False, methods=["get"], url_path="export")
    def export_csv(self, request):
        """GET /api/tenants/export/ — CSV of the (filtered) tenant list.

        Honors the same query params as the list endpoint (status, building,
        unit, kyc_status, search, payment_status) and the same row order, so
        the export always mirrors what the manager currently sees on screen.
        """
        import csv

        from django.http import HttpResponse

        from apps.common.csv_safety import csv_safe_row

        qs = self._walk_order(self.get_queryset())
        balances = rent_roll_balances(qs)
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="tenants.csv"'
        writer = csv.writer(response)
        writer.writerow(["Tenant", "Building", "Unit", "Balance", "Payment Status", "Status"])
        for t in qs:
            balance = balances.get(t.pk, Decimal("0.00"))
            arrears_balance = getattr(t, "outstanding_balance", None) or 0
            payment_status = "In Arrears" if arrears_balance > 0 else "Paid"
            # Name, building and unit are typed in by staff, so a spreadsheet
            # could execute them. The balance is a string from _money and must
            # stay out of csv_safe, or a credit (-500.00) would become text.
            name, building, unit = csv_safe_row([t.full_name, t.unit.building.name, t.unit.label])
            writer.writerow([
                name,
                building,
                unit,
                _money(balance),
                payment_status,
                t.get_status_display(),
            ])
        return response

    @action(detail=True, methods=["post"], url_path="move-out-notice")
    def move_out_notice(self, request, pk=None):
        """POST /api/tenants/<id>/move-out-notice/ — record notice of intention to move out."""
        tenant = self.get_object()
        if not tenant.is_active:
            return Response({"detail": "Tenant is not active."}, status=status.HTTP_400_BAD_REQUEST)
        ser = MoveOutNoticeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tenant.notice_date = ser.validated_data["notice_date"]
        tenant.intended_move_out_date = ser.validated_data["intended_move_out_date"]
        tenant.status = TenantStatus.NOTICE_GIVEN
        if ser.validated_data.get("notes"):
            tenant.move_out_notes = ser.validated_data["notes"]
        tenant.save(update_fields=["status", "notice_date", "intended_move_out_date", "move_out_notes"])
        return Response(TenantDetailSerializer(tenant).data)

    @action(detail=True, methods=["post"], url_path="move-out")
    def move_out(self, request, pk=None):
        """POST /api/tenants/<id>/move-out/ — finalise move-out.

        The deposit is settled afterwards, on its own (``/api/deposit-settlements/``),
        which books it and sets the refund figures below. A refund percentage
        sent here is still recorded as a note of intent, but books nothing.
        """
        tenant = self.get_object()
        if not tenant.is_active:
            return Response({"detail": "Tenant is not active."}, status=status.HTTP_400_BAD_REQUEST)
        ser = MoveOutSerializer(data=request.data)
        ser.is_valid(raise_exception=True)

        if "deposit_refund_percentage" in request.data:
            refund_pct = ser.validated_data["deposit_refund_percentage"]
            tenant.deposit_refund_percentage = refund_pct
            tenant.deposit_refund_amount = tenant.deposit_paid * (Decimal(refund_pct) / Decimal(100))
            tenant.save(update_fields=["deposit_refund_percentage", "deposit_refund_amount"])

        with transaction.atomic():
            move_out_tenant(
                tenant,
                move_out_date=ser.validated_data.get("move_out_date"),
                notes=ser.validated_data.get("notes", ""),
            )
        return Response(TenantDetailSerializer(tenant).data)

    @action(detail=True, methods=["post"], url_path="move-in")
    def move_in_again(self, request, pk=None):
        """POST /api/tenants/<id>/move-in/ — a moved-out tenant takes a unit again.

        Any vacant unit: the one they left, another in the same building, or one
        in another property. The move-out is left exactly as it was and a new
        tenancy is registered through the same path as a new tenant — the unit
        must be vacant, it is occupied, and any deposit is booked — with the
        person's identity and KYC carried over from this tenancy.

        Returns the NEW tenancy (201). Body: ``unit``, ``monthly_rent``,
        ``move_in_date`` and optionally the deposit / due day / notes fields.
        """
        previous = self.get_object()
        if previous.is_active:
            return Response(
                {"detail": "This tenant has not moved out. Move them out first."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        current = (
            Tenant.objects.filter(
                id_number=previous.id_number,
                status__in=[TenantStatus.ACTIVE, TenantStatus.NOTICE_GIVEN],
            )
            .select_related("unit")
            .first()
        )
        if current:
            return Response(
                {"detail": f"{current.full_name} already has a current tenancy in unit {current.unit.label}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = {field: getattr(previous, field) for field in IDENTITY_FIELDS}
        data.update({k: request.data[k] for k in MOVE_IN_AGAIN_FIELDS if k in request.data})
        ser = TenantCreateSerializer(data=data)
        ser.is_valid(raise_exception=True)
        move_in_date = ser.validated_data["move_in_date"]
        if previous.move_out_date and move_in_date < previous.move_out_date:
            return Response(
                {"move_in_date": [
                    f"Cannot be before this tenant moved out on {previous.move_out_date:%d/%m/%Y}."
                ]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            tenant = self._register(ser)
            carry_over_identity(previous, tenant)
        return Response(TenantDetailSerializer(tenant).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="documents", parser_classes=[MultiPartParser, FormParser])
    def upload_document(self, request, pk=None):
        tenant = self.get_object()
        ser = DocumentUploadSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        uploaded_file = ser.validated_data["file"]
        try:
            safe_name = validate_upload(uploaded_file)
        except FileValidationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        # Kept in the database, not on disk: Render's disk is wiped on every
        # deploy. Only the sanitized name is stored, never the raw client value.
        content = uploaded_file.read()
        doc = TenantDocument.objects.create(
            tenant=tenant,
            doc_type=ser.validated_data["doc_type"],
            data=content,
            content_type=sniff_content_type(content[:16]) or "application/octet-stream",
            size=len(content),
            original_name=safe_name,
        )
        # Auto-advance KYC to "pending review" once the minimum identity data is on file.
        tenant.submit_kyc()
        return Response(TenantDocumentSerializer(doc).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="verify-kyc")
    def verify_kyc(self, request, pk=None):
        """POST /api/tenants/<id>/verify-kyc/ — admin confirms identity is verified."""
        tenant = self.get_object()
        missing = tenant.kyc_missing_items
        if missing:
            return Response(
                {"detail": "Cannot verify — still missing: " + ", ".join(missing)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        tenant.mark_kyc_verified(request.user)
        return Response(TenantDetailSerializer(tenant).data)

    @action(detail=True, methods=["post"], url_path="reject-kyc")
    def reject_kyc(self, request, pk=None):
        """POST /api/tenants/<id>/reject-kyc/ — admin rejects with a reason."""
        tenant = self.get_object()
        ser = KycRejectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        tenant.reject_kyc(request.user, ser.validated_data["reason"])
        return Response(TenantDetailSerializer(tenant).data)

    @action(detail=True, methods=["get"], url_path="documents/list")
    def list_documents(self, request, pk=None):
        tenant = self.get_object()
        docs = tenant.documents.defer("data")
        return Response(TenantDocumentSerializer(docs, many=True).data)

    @action(detail=True, methods=["get"], url_path=r"documents/(?P<doc_id>[0-9]+)/download")
    def download_document(self, request, pk=None, doc_id=None):
        """GET /api/tenants/<id>/documents/<doc_id>/download/ — stream a KYC document.

        Authenticated-only (IsAuthenticated on the viewset). The bytes come
        from the database (or a legacy file on disk), never from static/media
        serving, so a document is never reachable via a guessable URL.
        """
        from django.http import Http404, HttpResponse

        tenant = self.get_object()
        try:
            doc = tenant.documents.get(pk=doc_id)
        except TenantDocument.DoesNotExist as exc:
            raise Http404("Document not found.") from exc
        content = doc.read_bytes()
        if content is None:
            return Response(
                {"detail": "This document's file was lost in a server update. Upload it again."},
                status=status.HTTP_410_GONE,
            )
        # original_name is already sanitized on upload.
        response = HttpResponse(content, content_type=doc.content_type or "application/octet-stream")
        response["Content-Disposition"] = f'attachment; filename="{doc.original_name or "document"}"'
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @action(detail=True, methods=["get"], url_path="payment-history")
    def payment_history(self, request, pk=None):
        """GET /api/tenants/<id>/payment-history/ — payment analytics for tenant detail page."""
        from django.db.models import Sum

        from apps.payments.models import Arrears, Payment
        from apps.payments.monthly_ledger import build_monthly_ledger
        from apps.tenants.deposits import deposit_held_on_books
        tenant = self.get_object()
        # Voided payments stay in the list, flagged, so a void (e.g. money
        # re-pointed to the right unit) is visible on the tenant it came off.
        # They are still excluded from every total below.
        # Every payment, not the latest 24: the tenant page filters this list
        # by month, and "All months" has to mean all of them.
        payments = (
            Payment.objects.filter(tenant=tenant)
            .order_by("-payment_date", "-id")
        )
        arrears = Arrears.objects.filter(books.arrears_q(), tenant=tenant, is_cleared=False)
        # Voided payments are excluded from every other balance in the system;
        # counting them here made paid-to-date disagree with the arrears table.
        total_paid = (
            live_payments(tenant).aggregate(total=Sum("amount"))["total"] or Decimal("0")
        )
        total_arrears = arrears.aggregate(total=Sum("balance"))["total"] or Decimal("0")
        return Response({
            "total_paid": _money(total_paid),
            "total_arrears": _money(total_arrears),
            # Deposit held — the "Rent Security Deposit" column of the rent roll.
            # Read off the books, as the statement does, so the two cannot differ.
            "security_deposit": _money(deposit_held_on_books(tenant)),
            # Month-by-month rent roll; extends itself as billing posts periods.
            "monthly_ledger": build_monthly_ledger(tenant),
            "payments": [
                {
                    "id": p.id,
                    "amount": _money(p.amount),
                    "payment_date": p.payment_date.isoformat(),
                    "period_month": p.period_month,
                    "period_year": p.period_year,
                    "source": p.source,
                    "reference": p.reference,
                    "is_void": p.voided_at is not None,
                    "voided_at": p.voided_at.isoformat() if p.voided_at else None,
                    "void_reason": p.void_reason,
                }
                for p in payments
            ],
            "arrears": [
                {
                    "period": f"{a.period_month}/{a.period_year}",
                    # The full obligation, rent + VAT. A commercial tenant pays
                    # the VAT-inclusive figure and `balance` is measured against
                    # it, so showing base rent alone made the row contradict
                    # itself on screen: expected 15,000 less paid 6,990 was
                    # displayed beside a balance of 10,410.
                    "expected": _money(a.expected_total),
                    "expected_rent": _money(a.expected_rent),
                    "expected_vat": _money(a.expected_vat),
                    "paid": _money(a.amount_paid),
                    "balance": _money(a.balance),
                }
                for a in arrears
            ],
        })
    @action(detail=True, methods=["get"], url_path="statement-pdf")
    def statement_pdf(self, request, pk=None):
        """GET /api/tenants/<id>/statement-pdf/ — official Wilkem rent statement."""
        from django.http import HttpResponse

        from apps.payments.billing_calendar import tenant_billing_period
        from apps.payments.statement_service import build_statement

        tenant = self.get_object()
        # The month THIS tenant's invoice day has reached, so the copy the
        # office downloads is the same statement they were sent — from the
        # 28th for a house, the 25th for the arcade — rather than last month's.
        data = build_statement(tenant, period=tenant_billing_period(tenant))

        pdf = render_to_pdf("payments/statement_pdf.html", data)
        if pdf:
            filename = f"Rent_Statement_{tenant.full_name.replace(' ', '_')}.pdf"
            response = HttpResponse(pdf, content_type="application/pdf")
            response["Content-Disposition"] = f'attachment; filename="{filename}"'
            return response
        return Response({"detail": "PDF generation failed."}, status=500)


    # ── Emailing the statement ───────────────────────────────────────────────
    # The scheduled monthly run lives in payments.tasks.send_monthly_statements.
    # These two are the manual path: the office picks who gets one and when.
    # Both send with automatic=False, so a deliberate send from the dashboard is
    # not silenced by TENANT_NOTIFICATIONS_ENABLED, and neither passes a
    # dedupe_key — re-sending a statement on request is a normal thing to do.

    @staticmethod
    def _statement_months(request) -> int | None:
        """How many months of history the office asked for.

        Left out it is the standard three; "all" is the full history (None).
        """
        from rest_framework.exceptions import ValidationError

        from apps.payments.statement_service import EMAIL_STATEMENT_MONTHS

        raw = request.data.get("months")
        if raw is None:
            return EMAIL_STATEMENT_MONTHS
        if raw == "all":
            return None
        try:
            months = int(str(raw))
        except ValueError:
            months = 0
        if not 1 <= months <= 120:
            raise ValidationError({"months": 'Give a number of months from 1 to 120, or "all".'})
        return months

    @action(detail=True, methods=["post"], url_path="email-statement")
    def email_statement(self, request, pk=None):
        """POST /api/tenants/<id>/email-statement/ — email this tenant their statement.

        Body (optional): {"months": 6} or {"months": "all"}; three by default.
        """
        from apps.payments.notification_views import TenantNotificationSerializer
        from apps.payments.statement_delivery import send_tenant_statement

        tenant = self.get_object()
        notification = send_tenant_statement(
            tenant,
            automatic=False,
            created_by=request.user if request.user.is_authenticated else None,
            months=self._statement_months(request),
        )
        sent = notification.status == "sent"
        return Response(
            {
                "sent": 1 if sent else 0,
                "failed": 0 if sent else 1,
                "total": 1,
                "notifications": [TenantNotificationSerializer(notification).data],
            },
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=["post"], url_path="email-statements")
    def email_statements(self, request):
        """POST /api/tenants/email-statements/ — email a chosen set of tenants.

        Body: {"tenant_ids": [1, 2, 3]}, plus an optional "months" — a number
        or "all" — applied to every statement in the send; three by default.

        Every id is reported on, including ones that could not be sent, so the
        UI can name the tenants who need an email address rather than just
        showing a count that does not add up.
        """
        from apps.payments.notification_views import TenantNotificationSerializer
        from apps.payments.statement_delivery import (
            open_mail_connection,
            send_tenant_statement,
        )

        raw_ids = request.data.get("tenant_ids") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            return Response(
                {"detail": "Provide tenant_ids as a non-empty list."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            tenant_ids = [int(i) for i in raw_ids]
        except (TypeError, ValueError):
            return Response(
                {"detail": "tenant_ids must be integers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        months = self._statement_months(request)

        # Cap the batch: each statement renders a PDF, and the request is
        # synchronous. The whole roster is ~80, so this only ever trips on a
        # malformed or malicious payload.
        if len(tenant_ids) > 200:
            return Response(
                {"detail": "Too many tenants in one send — select 200 or fewer."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        tenants = Tenant.objects.filter(id__in=tenant_ids).select_related(
            "unit", "unit__building"
        )
        if not tenants:
            return Response(
                {"detail": "No tenants matched."}, status=status.HTTP_400_BAD_REQUEST
            )

        from apps.payments.models import NotificationChannel
        from apps.payments.repeat_guard import recently_sent, skipped_entry

        # A retry of a send that timed out in the browser (or a double click)
        # must not email the same statement twice.
        already = recently_sent(
            [t.id for t in tenants], channel=NotificationChannel.EMAIL, template_key="rent_statement",
        )
        skipped = [skipped_entry(t) for t in tenants if t.id in already]
        to_send = [t for t in tenants if t.id not in already]

        user = request.user if request.user.is_authenticated else None
        results = []
        if to_send:
            # One SMTP connection for the whole batch. The handshake, not the
            # PDF, is what makes a property-wide send slow, and this request is
            # synchronous — the office is watching a spinner while it runs.
            with open_mail_connection() as mail:
                results = [
                    send_tenant_statement(
                        tenant, automatic=False, created_by=user, connection=mail,
                        months=months,
                    )
                    for tenant in to_send
                ]
        sent = sum(1 for n in results if n.status == "sent")

        return Response(
            {
                "sent": sent,
                "failed": len(results) - sent,
                "skipped": len(skipped),
                "total": len(results) + len(skipped),
                "notifications": TenantNotificationSerializer(results, many=True).data,
                "skipped_tenants": skipped,
            },
            status=status.HTTP_201_CREATED,
        )
