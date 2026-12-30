"""Problem reports: written by the director, worked through by the superadmin."""
import datetime as dt

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.access import Cap
from apps.accounts.models import Role
from apps.support.models import ProblemReport

pytestmark = pytest.mark.django_db
User = get_user_model()
URL = "/api/problem-reports/"


def _person(name, role=Role.OWNER, superuser=False, **extra):
    make = User.objects.create_superuser if superuser else User.objects.create_user
    email = f"{name}@example.com"
    return make(username=email, email=email, password="Rent-roll-2026!", role=role, first_name=name.title(), **extra)


def _client(user):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}", HTTP_USER_AGENT="Phone")
    return c


@pytest.fixture
def owner():
    return _person("owner")


@pytest.fixture
def admin():
    return _person("admin", superuser=True)


def _report(user, title="Total is wrong", **over):
    fields = {"description": "It shows double.", "area": "reports", "severity": "normal", **over}
    return ProblemReport.objects.create(title=title, reported_by=user, **fields)


def _titles(client, **params):
    resp = client.get(URL, params)
    assert resp.status_code == 200, resp.data
    return [r["title"] for r in resp.data["results"]]


def test_the_owners_report_reaches_the_superadmin(owner, admin):
    body = {"title": "Total is wrong", "description": "It shows double.", "area": "reports", "severity": "urgent",
            "status": "fixed", "reply": "done"}  # the last two are not theirs to set
    resp = _client(owner).post(URL, body, format="json")
    assert resp.status_code == 201, resp.data

    [row] = _client(admin).get(URL).data["results"]
    assert (row["title"], row["severity"], row["status"], row["reply"]) == ("Total is wrong", "urgent", "new", "")
    assert (row["reported_by_name"], row["user_agent"]) == ("Owner", "Phone")


def test_blank_reports_are_refused(owner):
    resp = _client(owner).post(URL, {"title": " ", "description": "", "area": "reports"}, format="json")
    assert resp.status_code == 400 and {"title", "description"} <= set(resp.data)


def test_only_the_superadmin_triages_and_the_reporter_sees_the_reply(owner, admin):
    report = _report(owner)
    url = f"{URL}{report.pk}/"
    assert _client(owner).patch(url, {"status": "fixed"}, format="json").status_code == 403

    resp = _client(admin).patch(url, {"status": "fixed", "reply": "Corrected.", "title": "x"}, format="json")
    assert resp.status_code == 200 and resp.data["closed_at"]
    [row] = _client(owner).get(URL).data["results"]
    assert (row["status"], row["reply"], row["title"]) == ("fixed", "Corrected.", "Total is wrong")

    reopened = _client(admin).patch(url, {"status": "in_progress"}, format="json")
    assert reopened.data["closed_at"] is None


def test_people_see_only_their_own(owner, admin):
    clerk = _person("clerk", Role.ACCOUNTANT, extra_capabilities=[Cap.REPORT_PROBLEMS])
    _report(owner, "Owner's")
    _report(clerk, "Clerk's")
    assert _titles(_client(clerk)) == ["Clerk's"]
    resp = _client(clerk).get(URL)
    assert resp.data["counts"]["new"] == 1 and len(resp.data["options"]["reporter"]) == 1
    assert _titles(_client(admin)) == ["Clerk's", "Owner's"]
    assert _titles(_client(admin), reporter=owner.pk) == ["Owner's"]


def test_a_role_without_the_permission_is_refused():
    c = _client(_person("clerk", Role.ACCOUNTANT))
    assert c.get(URL).status_code == 403
    assert c.post(URL, {}, format="json").status_code == 403


def test_filters(owner, admin):
    _report(owner, "Old water", area="water", status="fixed", reply="meter corrected")
    ProblemReport.objects.update(created_at=timezone.now() - dt.timedelta(days=40))
    _report(owner, "Urgent sms", area="messages", severity="urgent", status="in_progress")
    _report(owner, "New report")
    c = _client(admin)
    today = timezone.localdate()

    assert _titles(c) == ["New report", "Urgent sms", "Old water"]
    assert _titles(c, status="open") == ["New report", "Urgent sms"]
    assert _titles(c, status="fixed") == ["Old water"]
    assert _titles(c, severity="urgent") == ["Urgent sms"]
    assert _titles(c, area="water") == ["Old water"]
    assert _titles(c, q="METER") == ["Old water"]
    assert _titles(c, date_from=today.isoformat()) == ["New report", "Urgent sms"]
    assert _titles(c, date_to=(today - dt.timedelta(days=1)).isoformat()) == ["Old water"]
    assert _titles(c, status="open", area="water") == []
    # Counts describe everything, not the filtered view.
    assert c.get(URL, {"area": "water"}).data["counts"] == {
        "new": 1, "in_progress": 1, "fixed": 1, "declined": 0,
    }


@pytest.mark.parametrize("bad", [
    {"status": "nope"}, {"severity": "x"}, {"area": "x"}, {"reporter": "x"}, {"before": "x"},
    {"date_from": "yesterday"}, {"date_to": "2026-02-31"},
])
def test_a_bad_filter_is_refused_not_ignored(admin, bad):
    assert _client(admin).get(URL, bad).status_code == 400


def test_older_pages(owner, admin, monkeypatch):
    monkeypatch.setattr("apps.support.views.PAGE_SIZE", 2)
    for n in range(3):
        _report(owner, f"R{n}")
    c = _client(admin)
    first = c.get(URL).data
    assert [r["title"] for r in first["results"]] == ["R2", "R1"]
    assert _titles(c, before=first["next_before"]) == ["R0"]
