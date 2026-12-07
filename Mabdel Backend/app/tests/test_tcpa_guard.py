from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock
import pytest
from app.core.exceptions import AppException
from app.services.smartflow.tcpa_guard import (
    resolve_recipient_timezone,
    is_tcpa_quiet_hours,
    assert_tcpa_compliant,
)


def test_tcpa_area_code_timezone_resolution():
    assert resolve_recipient_timezone("+12125550123") == "America/New_York"
    assert resolve_recipient_timezone("3125554321") == "America/Chicago"
    assert resolve_recipient_timezone("+13035557890") == "America/Denver"
    assert resolve_recipient_timezone("+12135559999") == "America/Los_Angeles"
    assert resolve_recipient_timezone("+18085551111") == "Pacific/Honolulu"
    # Fallback default
    assert resolve_recipient_timezone("+19995551111") == "America/New_York"


def test_tcpa_quiet_hours_detection():
    # 212 is Eastern time (UTC-5 in standard, UTC-4 in daylight)
    # Set check_time: 07:00 UTC = 02:00 AM or 03:00 AM local time -> Quiet Hours
    night_time = datetime(2026, 11, 18, 7, 0, 0, tzinfo=timezone.utc)
    is_quiet, reason = is_tcpa_quiet_hours("+12125550123", check_time=night_time)
    assert is_quiet is True
    assert "TCPA quiet hours active" in reason

    # 18:00 UTC = 13:00 or 14:00 local time -> Compliant (Business hours)
    day_time = datetime(2026, 11, 18, 18, 0, 0, tzinfo=timezone.utc)
    is_quiet, reason = is_tcpa_quiet_hours("+12125550123", check_time=day_time)
    assert is_quiet is False
    assert reason == "Compliant"

    # Late night 22:00 local time (03:00 UTC next day) -> Quiet Hours
    late_time = datetime(2026, 11, 19, 3, 30, 0, tzinfo=timezone.utc)
    is_quiet, reason = is_tcpa_quiet_hours("+12125550123", check_time=late_time)
    assert is_quiet is True


def test_assert_tcpa_compliant_raises_on_violation():
    night_time = datetime(2026, 11, 18, 7, 0, 0, tzinfo=timezone.utc)

    with pytest.raises(AppException) as exc_info:
        assert_tcpa_compliant("+12125550123", check_time=night_time)
    assert exc_info.value.code == "TCPA_QUIET_HOURS_VIOLATION"

    # Bypass allows it through
    assert_tcpa_compliant("+12125550123", check_time=night_time, bypass_quiet_hours=True)


@pytest.mark.parametrize("phone", ["+8801700000001", "+880 1700-000001", "008801700000001", "8801700000001"])
def test_bangladesh_country_code_resolves_to_dhaka(phone):
    assert resolve_recipient_timezone(phone) == "Asia/Dhaka"


def test_north_american_local_number_is_not_mistaken_for_bangladesh():
    assert resolve_recipient_timezone("8805550123") == "America/New_York"


def test_bangladesh_daytime_does_not_use_new_york_quiet_hours():
    # Same instant as the reported alert: 04:50 New York, 15:50 Dhaka.
    instant = datetime(2026, 12, 7, 9, 50, tzinfo=timezone.utc)
    assert is_tcpa_quiet_hours("+8801700000001", instant) == (False, "Compliant")
    assert is_tcpa_quiet_hours("+12125550123", instant)[0] is True


@pytest.mark.parametrize(("hour", "minute", "quiet"), [(1, 59, True), (2, 0, False), (14, 59, False), (15, 0, True)])
def test_bangladesh_recipient_local_quiet_hour_boundaries(hour, minute, quiet):
    instant = datetime(2026, 12, 7, hour, minute, tzinfo=timezone.utc)
    actual, reason = is_tcpa_quiet_hours("+8801700000001", instant)
    assert actual is quiet
    if quiet:
        assert "Asia/Dhaka" in reason


def test_invalid_explicit_timezone_falls_back_to_the_recipient_timezone():
    quiet, reason = is_tcpa_quiet_hours(
        "+8801700000001", datetime(2026, 12, 7, 15, tzinfo=timezone.utc), "Invalid/Zone"
    )
    assert quiet is True
    assert "09:00 PM (Asia/Dhaka)" in reason


def test_current_clock_is_used_even_when_pytest_environment_is_present(monkeypatch):
    from app.services.smartflow import tcpa_guard

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_unrelated_outbound_call (call)")
    monkeypatch.setattr(tcpa_guard, "utc_now", lambda: datetime(2026, 12, 7, 9, 50, tzinfo=timezone.utc))
    assert is_tcpa_quiet_hours("+8801700000001") == (False, "Compliant")
    assert is_tcpa_quiet_hours("+12125550123")[0] is True


@pytest.mark.parametrize(("phone", "hour", "minute", "allowed"), [
    ("+8801700000001", 9, 50, True),
    ("+12125550123", 9, 50, False),
    ("+8801700000001", 15, 0, False),
])
def test_outbound_api_checks_recipient_time_even_for_a_24_hour_business(client, mock_db, monkeypatch, phone, hour, minute, allowed):
    from app.services.call_service import CallService
    from app.services.smartflow import tcpa_guard
    from app.tests.test_ai_call_scheduling import _owner_with_org

    headers, _ = _owner_with_org(client, mock_db, "quiet-hours@example.com")
    saved = client.put(
        "/api/v1/smartflow/calendar/business-hours", headers=headers,
        json={"start_hour": 0, "end_hour": 24, "days": list(range(7)), "timezone": "Asia/Dhaka"},
    )
    assert saved.status_code == 200, saved.text
    monkeypatch.setattr(tcpa_guard, "utc_now", lambda: datetime(2026, 12, 7, hour, minute, tzinfo=timezone.utc))
    provider = AsyncMock(return_value={"sid": "v2:quiet-hours", "status": "queued", "to": phone, "from": "+12125550100"})
    monkeypatch.setattr(CallService, "initiate_outbound_call", provider)
    response = client.post(
        "/api/v1/smartflow/calls/outbound", headers=headers,
        json={"phone_number": phone, "from_number": "+12125550100"},
    )
    if allowed:
        assert response.status_code == 201, response.text
        provider.assert_awaited_once()
    else:
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "TCPA_QUIET_HOURS_VIOLATION"
        provider.assert_not_awaited()
