"""Problems people report from the dashboard, for the superadmin to fix."""
from django.conf import settings
from django.db import models


class Area(models.TextChoices):
    """Where in the dashboard it happened. Named as the menu names them."""

    DASHBOARD = "dashboard", "Dashboard"
    PROPERTIES = "properties", "Properties & units"
    TENANTS = "tenants", "Tenants"
    WATER = "water", "Water"
    PAYMENTS = "payments", "Payments"
    RECONCILIATION = "reconciliation", "Reconciliation"
    INCOME_EXPENSES = "income_expenses", "Other income & expenses"
    ACCOUNTING = "accounting", "Accounting"
    REPORTS = "reports", "Reports & statements"
    MESSAGES = "messages", "SMS & email"
    ACCOUNT = "account", "Sign-in & users"
    OTHER = "other", "Something else"


class Severity(models.TextChoices):
    URGENT = "urgent", "Urgent"
    NORMAL = "normal", "Normal"
    MINOR = "minor", "Minor"


class Status(models.TextChoices):
    NEW = "new", "New"
    IN_PROGRESS = "in_progress", "Being fixed"
    FIXED = "fixed", "Fixed"
    DECLINED = "declined", "Won't change"


#: Still waiting on the superadmin.
OPEN_STATUSES = (Status.NEW, Status.IN_PROGRESS)


class ProblemReport(models.Model):
    title = models.CharField(max_length=150)
    description = models.TextField(max_length=5000)
    area = models.CharField(max_length=20, choices=Area.choices)
    severity = models.CharField(max_length=10, choices=Severity.choices, default=Severity.NORMAL)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.NEW, db_index=True)
    #: What the superadmin tells the reporter: what was done, or why not.
    reply = models.TextField(max_length=5000, blank=True)
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="problem_reports",
    )
    #: The browser it was reported from: half of "it looks wrong on my phone".
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: When it was last marked fixed or declined; empty while it is open.
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "support_problem_report"
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"#{self.pk} {self.title}"
