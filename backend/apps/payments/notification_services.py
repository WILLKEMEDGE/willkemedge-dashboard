"""
Service for composing and dispatching tenant notifications.

dispatch_notification() renders the body with tenant-specific placeholders,
attempts to send via the selected channel(s), and records the outcome on
the TenantNotification row. Failures are swallowed per-recipient so a
broken phone/email doesn't abort a batch send.
"""
from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from apps.tenants.models import Tenant

from . import messaging_switches
from .models import NotificationChannel, NotificationStatus, TenantNotification
from .notifications import at_delivery_error, custom_email_html, send_email, send_sms

logger = logging.getLogger(__name__)


def resolve_placeholders(text: str, tenant: Tenant) -> str:
    """Replace {placeholders} with values from the tenant's current state."""
    now = timezone.now()
    balance = _current_balance(tenant)
    amount = tenant.monthly_rent
    due_day = getattr(tenant, "due_day", 5)
    due_date = date(now.year, now.month, due_day).isoformat()

    values = {
        "tenant_name": tenant.full_name,
        "first_name": tenant.first_name,
        "unit_label": tenant.unit.label if tenant.unit_id else "",
        "building_name": tenant.unit.building.name if tenant.unit_id else "",
        "month": now.month,
        "year": now.year,
        "amount": f"{amount:,.0f}",
        "balance": f"{balance:,.0f}",
        "due_date": due_date,
        "pay_to": payment_instruction(tenant),
    }
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return text


def _at_message_id(receipt: dict) -> str:
    """Pull the messageId out of an Africa's Talking send response, if present.

    Shape: {"SMSMessageData": {"Recipients": [{"messageId": "ATXid_…", …}]}}.
    """
    try:
        recipients = receipt["SMSMessageData"]["Recipients"]
        return str(recipients[0].get("messageId", ""))[:120] if recipients else ""
    except (KeyError, IndexError, TypeError):
        return ""


def _current_balance(tenant: Tenant) -> Decimal:
    """What the tenant owes today: the rent roll's figure, water included.

    The same figure the rent roll and the tenant list show, so a reminder
    cannot quote one amount and the office another. Next month's rent, raised
    from the 25th, is not in it. A tenant in credit owes nothing.
    """
    from .monthly_ledger import current_balance

    return max(current_balance(tenant, today=timezone.localdate()), Decimal("0"))


def payment_instruction(tenant: Tenant) -> str:
    """Where to pay, as it reads inside a message: paybill and account number."""
    from .statement_service import paybill_details

    if not tenant.unit_id:
        return "M-Pesa Paybill"
    number, account = paybill_details(tenant.unit)
    return f"M-Pesa Paybill {number}" + (f", Account {account}" if account else "")


def dispatch_notification(
    notification: TenantNotification, *, automatic: bool = True
) -> TenantNotification:
    """Render placeholders, send via the chosen channel, and record outcome.

    ``automatic`` marks a send the system decided to make on its own — rent and
    arrears reminders. Those are what TENANT_NOTIFICATIONS_ENABLED silences.
    The admin broadcast form passes ``automatic=False``: a person chose to send
    it, knows they did, and sees the result immediately, so it stays available
    while automatic messaging is paused.
    """
    tenant = notification.tenant
    rendered_body = resolve_placeholders(notification.body, tenant)
    rendered_subject = resolve_placeholders(notification.subject or "Notice", tenant)
    notification.body = rendered_body
    notification.subject = rendered_subject

    # Master switch, automatic sends only. Left PENDING rather than SENT or
    # FAILED: nothing was delivered and nothing went wrong, so the row stays a
    # truthful record of a message still owed to the tenant — and can be
    # re-dispatched once notifications are switched back on.
    if automatic and not getattr(settings, "TENANT_NOTIFICATIONS_ENABLED", True):
        logger.info(
            "Notification %s suppressed for tenant %s: TENANT_NOTIFICATIONS_ENABLED=false",
            notification.id, tenant.id,
        )
        notification.status = NotificationStatus.PENDING
        notification.error = "Suppressed: tenant notifications are disabled"
        notification.save()
        return notification

    # Hard kill switches, manual sends included. A channel that is switched off
    # is skipped; when every requested channel is off the row stays PENDING so
    # it never reads as delivered.
    sms_wanted = notification.channel in (NotificationChannel.SMS, NotificationChannel.BOTH)
    email_wanted = notification.channel in (NotificationChannel.EMAIL, NotificationChannel.BOTH)
    sms_on = messaging_switches.can_send(messaging_switches.SMS)
    email_on = messaging_switches.can_send(messaging_switches.EMAIL)
    if not ((sms_wanted and sms_on) or (email_wanted and email_on)):
        logger.info(
            "Notification %s suppressed for tenant %s: channel switched off",
            notification.id, tenant.id,
        )
        notification.status = NotificationStatus.PENDING
        notification.error = "Suppressed: SMS and tenant email are disabled"
        notification.save()
        return notification

    error: str | None = None
    try:
        if sms_wanted and sms_on:
            if not tenant.phone:
                raise ValueError("Tenant has no phone number on file")
            sms_receipt = send_sms(tenant.phone, rendered_body)
            if sms_receipt is not None:
                # Persist the Africa's Talking delivery receipt (status, cost,
                # messageId) for auditing.
                notification.provider_response = str(sms_receipt)[:5000]
                notification.provider_message_id = _at_message_id(sms_receipt)
                # AT answers with HTTP 200 even when the carrier rejects the
                # recipient (e.g. UserInBlacklist), so send_sms cannot raise on
                # it. Read the per-recipient status so a blocked message is
                # recorded as FAILED, not a false 'sent'.
                error = at_delivery_error(sms_receipt)

        if email_wanted and email_on:
            if tenant.email:
                send_email(
                    tenant.email,
                    rendered_subject,
                    custom_email_html(rendered_subject, rendered_body),
                    text_content=rendered_body,
                )
            elif not (sms_wanted and sms_on):
                # Email was the only way this could have reached them: with
                # SMS switched off, an SMS + Email message is email-only too.
                raise ValueError("Tenant has no email address on file")
    except Exception as exc:
        error = str(exc)[:500]
        logger.warning("Notification %s failed: %s", notification.id, exc)

    if error:
        notification.status = NotificationStatus.FAILED
        notification.error = error
    else:
        notification.status = NotificationStatus.SENT
        notification.sent_at = timezone.now()
        logger.info("Notification %s sent to %s", notification.id, tenant)

    notification.save()
    return notification
