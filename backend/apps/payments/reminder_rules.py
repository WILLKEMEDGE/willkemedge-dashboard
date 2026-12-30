"""Which tenants the two daily reminder jobs message on a given day.

Shared by the jobs (``tasks``) and their dry run (``preview_reminders``), so
the preview cannot say one thing while the job does another.
"""
from __future__ import annotations

import datetime as dt

from .billing_calendar import rent_due_date
from .models import Arrears


def _rent_row(tenant, due: dt.date) -> Arrears | None:
    return Arrears.objects.filter(
        tenant=tenant, period_month=due.month, period_year=due.year,
    ).first()


def rent_reminder_due(tenant, today: dt.date, lead_days: int) -> dt.date | None:
    """The due date to remind ``tenant`` of today, or None to leave them alone.

    From ``lead_days`` before the due day up to the day itself, unless that
    month's rent is already paid. No row raised yet is not the same as paid.
    """
    from .tasks import last_billable_period

    due = rent_due_date((today.year, today.month), tenant.due_day)
    if not 0 <= (due - today).days <= lead_days:
        return None
    # Nothing is billed after a notice tenant's move-out month, so there is no
    # rent to remind them of.
    last = last_billable_period(tenant)
    if last is not None and (due.year, due.month) > last:
        return None
    row = _rent_row(tenant, due)
    if row is not None and (row.is_cleared or row.balance <= 0):
        return None
    return due


def overdue_rent(tenant, today: dt.date) -> Arrears | None:
    """This month's unpaid rent, once its due day has fully passed.

    Rent paid on the 5th is on time, so nobody is called overdue before the 6th.
    """
    due = rent_due_date((today.year, today.month), tenant.due_day)
    if today <= due:
        return None
    row = _rent_row(tenant, due)
    if row is None or row.is_cleared or row.balance <= 0:
        return None
    return row
