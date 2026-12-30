"""The director's SMS / email switches: they start off, need the server lock
lifted too, and only someone given the permission may flip them."""
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.access import Cap
from apps.accounts.models import AuditLog, Role
from apps.buildings.models import Building, Unit, UnitStatus
from apps.payments import messaging_switches as switches
from apps.payments.models import MessagingSwitch, NotificationChannel, TenantNotification
from apps.payments.notification_services import dispatch_notification
from apps.payments.notifications import send_email, send_sms
from apps.tenants.models import Tenant, TenantStatus

pytestmark = [pytest.mark.django_db, pytest.mark.director_switches]
User = get_user_model()
URL = "/api/notifications/switches/"


def _client(role, **extra):
    email = f"{role}@example.com"
    user = User.objects.create_user(username=email, email=email, password="Rent-roll-2026!", role=role, **extra)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return c


def _tenant(**over):
    building = Building.objects.create(name="Sunset Apartments", total_floors=2)
    unit = Unit.objects.create(
        building=building, label="B3", monthly_rent=Decimal("12000"), status=UnitStatus.OCCUPIED_PAID,
    )
    fields = {
        "first_name": "Test", "last_name": "Tenant", "id_number": "98765432", "phone": "+254700000001",
        "email": "tenant@example.com", "unit": unit, "monthly_rent": Decimal("12000"),
        "move_in_date": "2026-01-01", "status": TenantStatus.ACTIVE, **over,
    }
    return Tenant.objects.create(**fields)


def _on(channel):
    MessagingSwitch.objects.create(channel=channel, is_on=True)


def test_nothing_sends_until_someone_turns_it_on():
    assert switches.server_allows("sms") and switches.server_allows("email")
    assert not switches.can_send("sms")
    assert not switches.can_send("email")


@pytest.mark.parametrize("channel", ["sms", "email"])
def test_the_server_lock_beats_the_switch(settings, channel):
    _on(channel)
    assert switches.can_send(channel)
    setattr(settings, switches.SERVER_SETTING[channel], False)
    assert not switches.can_send(channel)


@patch("httpx.post")
def test_sms_reaches_the_provider_only_when_switched_on(post, settings):
    settings.AT_API_KEY = "key"
    post.return_value.json.return_value = {}
    assert send_sms("0700000001", "Hi") is None
    post.assert_not_called()
    _on("sms")
    send_sms("0700000001", "Hi")
    post.assert_called_once()


def test_tenant_email_goes_only_when_switched_on_but_staff_email_always_does(settings, mailoutbox):
    settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD = "office@example.com", "secret"
    _tenant()
    assert send_email("tenant@example.com", "Statement", "<p>hi</p>") is False
    assert send_email("director@example.com", "Alert", "<p>hi</p>") is True
    _on("email")
    assert send_email("tenant@example.com", "Statement", "<p>hi</p>") is True
    assert len(mailoutbox) == 2


def test_sms_and_email_message_is_not_called_sent_when_neither_could_reach_them():
    _on("email")  # SMS stays off, and this tenant has no email address
    note = TenantNotification.objects.create(
        tenant=_tenant(email=""), channel=NotificationChannel.BOTH, subject="Notice", body="Hello",
    )
    assert dispatch_notification(note, automatic=False).status == "failed"


def test_owner_turns_sms_on_and_it_is_logged():
    c = _client(Role.OWNER)
    assert c.get(URL).data["channels"]["sms"]["on"] is False

    resp = c.patch(URL, {"channel": "sms", "on": True}, format="json")
    assert resp.status_code == 200, resp.data
    sms = resp.data["channels"]["sms"]
    assert sms["on"] and sms["sending"] and sms["changed_by"] == "owner@example.com"
    assert resp.data["channels"]["email"]["on"] is False
    assert switches.can_send("sms")

    c.patch(URL, {"channel": "sms", "on": True}, format="json")  # no change, no second row
    log = AuditLog.objects.get(action="messaging.switch")
    assert log.summary == "Turned SMS on" and log.actor.email == "owner@example.com"


def test_a_locked_channel_cannot_be_armed_but_can_be_turned_off(settings):
    settings.SMS_ENABLED = False
    c = _client(Role.OWNER)
    assert c.patch(URL, {"channel": "sms", "on": True}, format="json").status_code == 409
    assert not MessagingSwitch.objects.filter(is_on=True).exists()

    _on("sms")
    assert c.patch(URL, {"channel": "sms", "on": False}, format="json").status_code == 200
    assert not switches.switched_on("sms")


def test_an_accountant_sees_the_switches_but_needs_the_permission_to_flip_them():
    c = _client(Role.ACCOUNTANT)
    assert c.get(URL).status_code == 200
    assert c.patch(URL, {"channel": "sms", "on": True}, format="json").status_code == 403
    User.objects.update(extra_capabilities=[Cap.MANAGE_MESSAGING])
    assert c.patch(URL, {"channel": "sms", "on": True}, format="json").status_code == 200


def test_bad_input_is_refused():
    c = _client(Role.OWNER)
    assert c.patch(URL, {"channel": "fax", "on": True}, format="json").status_code == 400
    assert c.patch(URL, {"channel": "sms"}, format="json").status_code == 400


def test_automatic_pause_is_reported(settings):
    settings.TENANT_NOTIFICATIONS_ENABLED = False
    assert _client(Role.OWNER).get(URL).data["automatic_paused"] is True
