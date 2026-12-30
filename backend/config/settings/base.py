"""
Base Django settings for willkemedge-dashboard.
Shared across all environments. Environment-specific overrides live in
development.py and production.py.
"""
from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------
SECRET_KEY = config(
    "DJANGO_SECRET_KEY",
    default="insecure-dev-key-change-me-at-least-32-bytes-long-aaaaaaaa",
)
DEBUG = config("DJANGO_DEBUG", default=False, cast=bool)
ALLOWED_HOSTS = config("DJANGO_ALLOWED_HOSTS", default="localhost,127.0.0.1", cast=Csv())

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_celery_beat",
]

LOCAL_APPS = [
    "apps.accounts",
    "apps.buildings",
    "apps.tenants",
    "apps.payments",
    "apps.dashboard",
    "apps.expenses",
    "apps.ledger",
    "apps.support",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.accounts.middleware.SecurityHeadersMiddleware",
    "apps.accounts.middleware.AuditContextMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ---------------------------------------------------------------------------
# Database (overridden per environment)
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# DRF + JWT
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # JWT sign-in plus the role access policy (apps/accounts/access.py).
        "apps.accounts.authentication.AccessPolicyAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "20/minute",
        "user": "120/minute",
        "coop_ipn": "120/minute",
    },
    "DEFAULT_RENDERER_CLASSES": (
        "rest_framework.renderers.JSONRenderer",
    ),
    # Every date this product takes is typed by someone in Nairobi, and in
    # Kenya a date is written day-first. DRF ships ISO-8601 alone, so
    # "01-10-2026" for 1 October came back as "Date has wrong format. Use one
    # of these formats instead: YYYY-MM-DD." — which is what the landlord saw
    # when he tried to register a tenant, and it stops the registration dead.
    #
    # ISO stays first so the frontend's <input type="date"> (which always
    # submits YYYY-MM-DD) is unaffected. The two added formats are both errors
    # today, so nothing that currently succeeds changes meaning — this only
    # widens what is accepted. Day-first is the only reading either can have
    # here; an American "10-01-2026" for 1 October is not a shape any caller
    # of this system produces.
    "DATE_INPUT_FORMATS": ["iso-8601", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"],
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# ---------------------------------------------------------------------------
# I18n / TZ
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_TZ = True

# Django's own forms — the admin, in practice — read their date formats from
# the active locale, and "en" is month-first. That did something worse than
# reject a Kenyan date: it accepted "01/10/2026" and silently stored 10
# January. `config.formats` overrides the locale so day-first is what the
# admin both parses and prints. See config/formats/en/formats.py.
FORMAT_MODULE_PATH = "config.formats"

# ---------------------------------------------------------------------------
# Static / Media
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# CORS (overridden per environment)
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS: list[str] = []
CORS_ALLOW_CREDENTIALS = True

# ---------------------------------------------------------------------------
# Client IP (login lockout + audit). See apps.accounts.services.get_client_ip.
# CLIENT_IP_HEADER: a META key set by a proxy that overwrites it, e.g.
#   HTTP_CF_CONNECTING_IP. TRUSTED_PROXY_HOPS: proxies that append to
#   X-Forwarded-For. Both unset = the old (spoofable) leftmost entry.
# ---------------------------------------------------------------------------
CLIENT_IP_HEADER = config("CLIENT_IP_HEADER", default="")
TRUSTED_PROXY_HOPS = config("TRUSTED_PROXY_HOPS", default=None, cast=lambda v: None if v in (None, "") else int(v))

# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------
CELERY_BROKER_URL = config("REDIS_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = config("REDIS_URL", default="redis://localhost:6379/0")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Africa/Nairobi"
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"

# ---------------------------------------------------------------------------
# Payment reference parsing
# ---------------------------------------------------------------------------
# Paybill account-number prefix: tenants pay "<prefix>#<house number>"
# (e.g. "90290#A12"). The IPN narration parser strips this prefix to recover the
# bare house number, which must equal a Unit.label. Override via env if it changes.
MPESA_ACCOUNT_PREFIX = config("MPESA_ACCOUNT_PREFIX", default="90290")

# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------
# Hard kill switch for ALL outbound SMS (tenant, admin, manual, test command).
# Off unless explicitly set to true: when false, send_sms() returns before any
# call to Africa's Talking, whatever AT_API_KEY holds. True only unlocks it: the
# director's own switch in Settings must be on too (payments.messaging_switches).
SMS_ENABLED = config("SMS_ENABLED", default=False, cast=bool)
# Hard kill switch for ALL email to tenants (receipts, statements, notices,
# manual sends). Off unless explicitly set to true. Admin alerts and password
# resets are not tenant email and are unaffected. Also needs the director's switch.
TENANT_EMAIL_ENABLED = config("TENANT_EMAIL_ENABLED", default=False, cast=bool)
AT_API_KEY = config("AT_API_KEY", default="")
AT_USERNAME = config("AT_USERNAME", default="sandbox")
AT_SENDER_ID = config("AT_SENDER_ID", default="")

# SMS wallet visibility. The director tops the Africa's Talking account up by
# M-Pesa; the dashboard only READS the balance and shows him where to pay, so
# these are display/estimate values with no credentials attached.
#   AT_SMS_UNIT_COST        cost of one SMS page, used to turn a KES balance
#                           into "roughly N messages left". KES 1.60 is the
#                           rate actually observed on this account (a KES 106.8
#                           wallet bought ~66 messages), not AT's headline
#                           KES 0.80. Erring high is deliberate: an estimate
#                           that flatters the balance is how the reminders stop
#                           on a day the dashboard said there was credit.
#   AT_BALANCE_LOW_THRESHOLD  below this the dashboard shows a top-up warning.
#   AT_TOPUP_PAYBILL/ACCOUNT  the M-Pesa details Africa's Talking prints on
#                           Billing → Top Up. The account number is NOT derived
#                           from AT_USERNAME: they happen to match today, but a
#                           guessed account number sends the director's airtime
#                           money to somebody else's AT wallet.
AT_SMS_UNIT_COST = config("AT_SMS_UNIT_COST", default="1.60")
AT_BALANCE_LOW_THRESHOLD = config("AT_BALANCE_LOW_THRESHOLD", default="500")
AT_TOPUP_PAYBILL = config("AT_TOPUP_PAYBILL", default="525900")
AT_TOPUP_ACCOUNT = config("AT_TOPUP_ACCOUNT", default="wilkemedge")

# Rent reminders: how many days before a tenant's due day the reminder SMS
# fires. The daily job sends once per tenant per period as soon as the due
# date is within this many days.
RENT_REMINDER_LEAD_DAYS = config("RENT_REMINDER_LEAD_DAYS", default=3, cast=int)

# Days of the month the invoice for the FOLLOWING month is generated and sent.
# Commercial lettings on STATEMENT_RUN_DAY (the 25th), residential on
# RESIDENTIAL_RUN_DAY (the 28th): 25 and 28 September invoice October's rent
# with September's water, due 5 October. See apps/payments/billing_calendar.py.
# Both are clamped to 1..28 so they fall in every month.
#
# The external scheduler must fire monthly-arrears and monthly-statements on
# the same days (.github/workflows/scheduled-jobs.yml); changing a setting alone
# only moves what the jobs compute, not when they run.
STATEMENT_RUN_DAY = config("STATEMENT_RUN_DAY", default=25, cast=int)
RESIDENTIAL_RUN_DAY = config("RESIDENTIAL_RUN_DAY", default=28, cast=int)

# Email — SMTP (Gmail by default; swap host/port for any other SMTP provider)
EMAIL_BACKEND = config(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = config("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="Wilkem Ventures <wilkem.ventures@gmail.com>")

FRONTEND_URL = config("FRONTEND_URL", default="http://localhost:5173")

# ---------------------------------------------------------------------------
# Content-Security-Policy
# ---------------------------------------------------------------------------
# Extra origins (beyond 'self') allowed for connect-src (XHR/fetch/WebSocket).
# In dev we include the local API; in production set CSP_CONNECT_SRC to the
# real API origin(s) — do NOT leave localhost in here.
CSP_CONNECT_SRC = config(
    "CSP_CONNECT_SRC",
    default="" if not DEBUG else "http://localhost:8000",
    cast=Csv(),
)

# ---------------------------------------------------------------------------
# Bank webhook
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Co-operative Bank IPN (Instant Payment Notification)
# ---------------------------------------------------------------------------
# Bearer token Co-op presents on each IPN POST (Authorization: Bearer <token>).
# Generate a strong random value and share it with the bank; keep it secret.
COOP_IPN_TOKEN = config("COOP_IPN_TOKEN", default="")
# The institution account (behind Paybill 400222) credits are expected on.
# Credits to any other AcctNo are ignored, not booked as rent.
COOP_ACCOUNT_NUMBER = config("COOP_ACCOUNT_NUMBER", default="")
# Defence-in-depth: comma-separated source IPs/CIDRs Co-op posts from. A request
# from outside this list is rejected with 403. Empty = allow all (until Co-op
# shares their range). Accepts single IPs (196.201.214.200) or CIDR (…/24).
COOP_IPN_ALLOWED_IPS = config("COOP_IPN_ALLOWED_IPS", default="", cast=Csv())
# Trusted proxies in front of the IPN endpoint, used to pick the real client IP
# out of X-Forwarded-For for the allowlist (Render runs one edge proxy = 1).
# Set 0 only when the app is exposed with no proxy (then REMOTE_ADDR is used).
COOP_IPN_TRUSTED_PROXY_COUNT = config("COOP_IPN_TRUSTED_PROXY_COUNT", default=1, cast=int)
# Dev-only escape hatch: skip bearer auth when DEBUG and this is explicitly set.
ALLOW_INSECURE_COOP_IPN = config("ALLOW_INSECURE_COOP_IPN", default=False, cast=bool)
# Master switch for AUTOMATIC tenant messaging: receipts, rent reminders and
# arrears reminders — everything the system sends on its own. Set false to run
# against live data without messaging tenants (verification, handover, dry
# runs). Deliberately NOT gated: the admin broadcast form (a person chose to
# send it) and internal admin/director alerts (they are how you check the data
# is right while tenants stay silent).
TENANT_NOTIFICATIONS_ENABLED = config("TENANT_NOTIFICATIONS_ENABLED", default=True, cast=bool)
# The monthly statement run texts each tenant their statement summary as well as
# emailing the PDF. Turn this off to stop only the SMS — e.g. while the Africa's
# Talking wallet is empty — without stopping the statement emails. Manual sends
# from the dashboard are email-only and unaffected.
STATEMENT_SMS_ENABLED = config("STATEMENT_SMS_ENABLED", default=True, cast=bool)
# Master switch for INTERNAL staff alerts: unmatched credits, the daily
# reconciliation summary, and reversal authorisation requests. Set false for a
# quiet testing window. Note this silences the reversal request too — the
# reversal is still never auto-applied, but nobody is told one is waiting, so
# turn this back on before the system is relied upon unattended.
ADMIN_ALERTS_ENABLED = config("ADMIN_ALERTS_ENABLED", default=True, cast=bool)
# Admin alerted (SMS + email) when an IPN credit can't be auto-matched/errors.
ADMIN_ALERT_PHONE = config("ADMIN_ALERT_PHONE", default="")
ADMIN_ALERT_EMAIL = config("ADMIN_ALERT_EMAIL", default="")
# Authorising director (Dr. Osoro) — alerted to authorize bank reversals.
# Falls back to ADMIN_ALERT_* if unset.
DIRECTOR_ALERT_PHONE = config("DIRECTOR_ALERT_PHONE", default="")
DIRECTOR_ALERT_EMAIL = config("DIRECTOR_ALERT_EMAIL", default="")
# Login email of the director — only this user may click "Authorize reversal"
# in admin. Falls back to superuser-only when blank.
DIRECTOR_EMAIL = config("DIRECTOR_EMAIL", default="")
# Shared secret authorising HTTP-triggered runs of the scheduled jobs.
#
# There is no Celery beat process in production: a free external scheduler
# (cron-job.org, GitHub Actions) calls /api/payments/cron/<job>/ instead, so no
# paid Render worker/beat/Redis is needed. See apps/payments/cron_views.py.
#
# RECONCILIATION_TRIGGER_TOKEN is the older, reconciliation-only name and is
# still accepted so an already-configured scheduler keeps working.
CRON_TRIGGER_TOKEN = config("CRON_TRIGGER_TOKEN", default="")
RECONCILIATION_TRIGGER_TOKEN = config("RECONCILIATION_TRIGGER_TOKEN", default="")
