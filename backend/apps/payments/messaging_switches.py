"""Whether a message may leave the system: the one place that decides.

Two keys, and a channel sends only when both are on:

* the **server** key - ``SMS_ENABLED`` / ``TENANT_EMAIL_ENABLED`` in the
  environment. The superadmin's outer lock. It is what keeps a developer's
  copy of the live database silent: the copy carries the director's "on", but
  the laptop's environment does not.
* the **director's** switch - a ``MessagingSwitch`` row, turned on and off in
  Settings. No row means off: messaging starts because someone chose it.

Read from the database on every call, never cached, so switching off halfway
through a statement run stops the messages that have not gone yet.
"""
from __future__ import annotations

from django.conf import settings

SMS = "sms"
EMAIL = "email"

SERVER_SETTING = {SMS: "SMS_ENABLED", EMAIL: "TENANT_EMAIL_ENABLED"}
CHANNEL_NAME = {SMS: "SMS", EMAIL: "Tenant email"}


def server_allows(channel: str) -> bool:
    return bool(getattr(settings, SERVER_SETTING[channel], False))


def switched_on(channel: str) -> bool:
    from .models import MessagingSwitch

    return MessagingSwitch.objects.filter(channel=channel, is_on=True).exists()


def blocked_reason(channel: str) -> str | None:
    """Why ``channel`` may not send, or None when it may."""
    if not server_allows(channel):
        return f"{SERVER_SETTING[channel]} is off on the server"
    if not switched_on(channel):
        return f"{CHANNEL_NAME[channel]} is switched off in Settings"
    return None


def can_send(channel: str) -> bool:
    return blocked_reason(channel) is None


def status() -> dict:
    """Both channels as Settings and Notifications show them."""
    from .models import MessagingSwitch

    rows = {r.channel: r for r in MessagingSwitch.objects.select_related("changed_by")}
    channels = {}
    for channel in (SMS, EMAIL):
        row = rows.get(channel)
        on = bool(row and row.is_on)
        allowed = server_allows(channel)
        by = row.changed_by if row else None
        channels[channel] = {
            "on": on,
            "server_allows": allowed,
            "server_setting": SERVER_SETTING[channel],
            "sending": on and allowed,
            "changed_at": row.changed_at if row else None,
            "changed_by": (by.get_full_name() or by.email) if by else None,
        }
    return {
        "channels": channels,
        # The server can also hold back only what the system sends by itself
        # (receipts, reminders, statements). Someone looking at two green
        # switches needs to be told when that is the case.
        "automatic_paused": not getattr(settings, "TENANT_NOTIFICATIONS_ENABLED", True),
    }


def set_switch(channel: str, on: bool, *, user) -> None:
    """Turn a channel on or off, and record who did it."""
    from django.db import transaction

    from apps.accounts import audit

    from .models import MessagingSwitch

    with transaction.atomic():
        row, _ = MessagingSwitch.objects.select_for_update().get_or_create(channel=channel)
        if row.is_on == on:
            return
        row.is_on = on
        row.changed_by = user
        row.save()
    audit.record(
        action="messaging.switch",
        object_type="messaging_switch",
        object_id=row.pk,
        object_label=CHANNEL_NAME[channel],
        summary=f"Turned {CHANNEL_NAME[channel]} {'on' if on else 'off'}",
        actor=user,
        old_values={"is_on": not on},
        new_values={"is_on": on},
    )
