"""Problem reports: the director writes them, the superadmin works through them.

    GET    /api/problem-reports/        newest first, filtered
    POST   /api/problem-reports/        {title, description, area, severity}
    PATCH  /api/problem-reports/{id}/   superadmin only: {status?, reply?}

Who may use this at all is ``Cap.REPORT_PROBLEMS`` (accounts.access). Within
that, the superadmin sees every report and anyone else sees their own.

Filters (all optional, combinable):
    status       new | in_progress | fixed | declined, or "open" for the first two
    severity, area
    reporter     user id
    date_from    YYYY-MM-DD, inclusive, Nairobi time
    date_to      YYYY-MM-DD, inclusive, Nairobi time
    q            text in the title, the description or the reply
    before       the previous page's ``next_before``
"""
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import mixins, serializers, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts.services import get_user_agent

from .models import OPEN_STATUSES, Area, ProblemReport, Severity, Status

PAGE_SIZE = 50


def _name(user) -> str:
    return user.get_full_name() or user.email


class ProblemReportSerializer(serializers.ModelSerializer):
    area_display = serializers.CharField(source="get_area_display", read_only=True)
    severity_display = serializers.CharField(source="get_severity_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    reported_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProblemReport
        fields = (
            "id", "title", "description", "area", "area_display", "severity", "severity_display",
            "status", "status_display", "reply", "reported_by", "reported_by_name", "user_agent",
            "created_at", "updated_at", "closed_at",
        )
        read_only_fields = ("status", "reply", "reported_by", "user_agent", "closed_at")

    def get_reported_by_name(self, obj) -> str:
        return _name(obj.reported_by)


class TriageSerializer(serializers.ModelSerializer):
    """The two things the superadmin changes. The report itself stays as written."""

    class Meta:
        model = ProblemReport
        fields = ("status", "reply")


def _choice(params, name: str, valid) -> str:
    value = params.get(name) or ""
    if value and value not in valid:
        raise ValidationError({name: "Not one of the choices."})
    return value


def _date(params, name: str):
    raw = params.get(name)
    if not raw:
        return None
    try:
        value = parse_date(raw)
    except ValueError:
        value = None
    if value is None:
        raise ValidationError({name: "Use YYYY-MM-DD."})
    return value


def _int(params, name: str) -> int | None:
    raw = params.get(name)
    if not raw:
        return None
    if not raw.isdecimal():
        raise ValidationError({name: "Must be a whole number."})
    return int(raw)


class ProblemReportViewSet(
    mixins.CreateModelMixin, mixins.UpdateModelMixin, mixins.ListModelMixin, viewsets.GenericViewSet
):
    serializer_class = ProblemReportSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = ProblemReport.objects.select_related("reported_by")
        if not self.request.user.is_superuser:
            qs = qs.filter(reported_by=self.request.user)
        return qs

    def list(self, request, *args, **kwargs):
        p = request.query_params
        mine = self.get_queryset()

        qs = mine
        if value := _choice(p, "status", {*Status.values, "open"}):
            qs = qs.filter(status__in=OPEN_STATUSES if value == "open" else [value])
        if value := _choice(p, "severity", Severity.values):
            qs = qs.filter(severity=value)
        if value := _choice(p, "area", Area.values):
            qs = qs.filter(area=value)
        if reporter := _int(p, "reporter"):
            qs = qs.filter(reported_by_id=reporter)
        if day := _date(p, "date_from"):
            qs = qs.filter(created_at__date__gte=day)
        if day := _date(p, "date_to"):
            qs = qs.filter(created_at__date__lte=day)
        if q := (p.get("q") or "").strip():
            qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q) | Q(reply__icontains=q))
        if before := _int(p, "before"):
            qs = qs.filter(id__lt=before)

        rows = list(qs.order_by("-id")[: PAGE_SIZE + 1])
        more = len(rows) > PAGE_SIZE
        rows = rows[:PAGE_SIZE]

        by_status = dict(mine.order_by().values_list("status").annotate(n=Count("id")))
        people = mine.order_by().values_list(
            "reported_by_id", "reported_by__first_name", "reported_by__last_name", "reported_by__email",
        ).distinct()
        reporters = sorted(
            ({"value": str(pk), "label": f"{first} {last}".strip() or email} for pk, first, last, email in people),
            key=lambda r: r["label"].lower(),
        )
        return Response({
            "results": self.get_serializer(rows, many=True).data,
            "next_before": rows[-1].id if more else None,
            # Of everything this person can see, whatever the filters.
            "counts": {s: by_status.get(s, 0) for s in Status.values},
            "options": {
                "area": [{"value": v, "label": label} for v, label in Area.choices],
                "severity": [{"value": v, "label": label} for v, label in Severity.choices],
                "status": [{"value": v, "label": label} for v, label in Status.choices],
                "reporter": reporters,
            },
        })

    def perform_create(self, serializer):
        serializer.save(
            reported_by=self.request.user, user_agent=get_user_agent(self.request)[:255],
        )

    def partial_update(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied("Only the superadmin can update a report.")
        report = self.get_object()
        serializer = TriageSerializer(report, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data.get("status", report.status)
        if new_status in OPEN_STATUSES:
            closed_at = None
        elif new_status != report.status:
            closed_at = timezone.now()
        else:
            closed_at = report.closed_at
        serializer.save(closed_at=closed_at)
        return Response(self.get_serializer(report).data)
