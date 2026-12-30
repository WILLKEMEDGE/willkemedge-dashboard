from django.contrib import admin

from .models import ProblemReport


@admin.register(ProblemReport)
class ProblemReportAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "area", "severity", "status", "reported_by", "created_at")
    list_filter = ("status", "severity", "area", "created_at")
    search_fields = ("title", "description", "reply", "reported_by__email")
    readonly_fields = ("reported_by", "user_agent", "created_at", "updated_at", "closed_at")
