"""Project-wide pytest fixtures."""
import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "director_switches: use the real MessagingSwitch rows, which start off."
    )


@pytest.fixture(autouse=True)
def _messaging_switches_on(request, settings, monkeypatch):
    """Both halves of the messaging gate default to off in every environment.

    Tests exercise the send paths, so they start with both channels on; the
    server lock's tests turn the settings off explicitly, and the tests of the
    director's switch are marked ``director_switches``.
    """
    settings.SMS_ENABLED = True
    # Never reach the live Africa's Talking account from a test run, even when a
    # developer's .env carries a real key. Tests that need a key set their own.
    settings.AT_API_KEY = ""
    settings.TENANT_EMAIL_ENABLED = True
    if not request.node.get_closest_marker("director_switches"):
        monkeypatch.setattr("apps.payments.messaging_switches.switched_on", lambda channel: True)
