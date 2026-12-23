import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from api.services.compliance.calling_controls import (
    detect_nanp_jurisdiction,
    is_phone_suppressed,
    is_within_crtc_hours,
    is_within_jurisdictional_hours,
    validate_outbound_call_compliance,
)


def test_jurisdictional_hours_within_window():
    """Verify that calling at 2:00 PM local time is permitted."""
    dt = datetime.datetime(2026, 11, 10, 14, 0, 0, tzinfo=ZoneInfo("America/New_York"))
    assert is_within_jurisdictional_hours(recipient_timezone_str="America/New_York", reference_dt=dt) is True


def test_jurisdictional_hours_outside_window():
    """Verify that calling at 10:30 PM (22:30) or 5:00 AM local time is blocked under TCPA."""
    late_night = datetime.datetime(2026, 11, 10, 22, 30, 0, tzinfo=ZoneInfo("America/New_York"))
    assert is_within_jurisdictional_hours(recipient_timezone_str="America/New_York", reference_dt=late_night) is False

    early_morning = datetime.datetime(2026, 11, 10, 5, 0, 0, tzinfo=ZoneInfo("America/New_York"))
    assert is_within_jurisdictional_hours(recipient_timezone_str="America/New_York", reference_dt=early_morning) is False


@pytest.mark.asyncio
async def test_is_phone_suppressed_returns_true_for_dnc(monkeypatch):
    """Verify that numbers with 'dnc' or 'suppressed' tags are blocked."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[{"id": "1", "status": "closed", "tags": ["dnc"]}]),
    )

    is_suppressed = await is_phone_suppressed(organization_id=1, phone_number="+15551234567")
    assert is_suppressed is True


@pytest.mark.asyncio
async def test_is_phone_suppressed_returns_false_for_clean_number(monkeypatch):
    """Verify that clean prospect numbers pass suppression check."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    is_suppressed = await is_phone_suppressed(organization_id=1, phone_number="+15559876543")
    assert is_suppressed is False


@pytest.mark.asyncio
async def test_is_phone_suppressed_fails_closed_on_database_error(monkeypatch):
    """Verify that suppression check fails closed (blocks call) when DB throws an error."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(side_effect=RuntimeError("Neon database unreachable")),
    )

    is_suppressed = await is_phone_suppressed(organization_id=1, phone_number="+15551234567")
    assert is_suppressed is True, "Must fail closed on DB error to prevent calling suppressed numbers"


@pytest.mark.asyncio
async def test_initiate_call_blocks_suppressed_phone(monkeypatch):
    """Verify that initiate_call raises 403 phone_suppressed_or_dnc when phone is suppressed."""
    from fastapi import HTTPException

    from api.routes.telephony import InitiateCallRequest, initiate_call

    monkeypatch.setattr(
        "api.services.organization_preferences.get_organization_preferences",
        AsyncMock(return_value=AsyncMock(test_phone_number=None, timezone="America/New_York")),
    )
    monkeypatch.setattr(
        "api.routes.telephony.resolve_outbound_configuration_id",
        AsyncMock(return_value=1),
    )
    mock_provider = AsyncMock(validate_config=lambda: True, PROVIDER_NAME="twilio")
    monkeypatch.setattr(
        "api.routes.telephony.get_telephony_provider_by_id",
        AsyncMock(return_value=mock_provider),
    )
    monkeypatch.setattr(
        "api.services.compliance.calling_controls.is_phone_suppressed",
        AsyncMock(return_value=True),
    )

    fake_user = AsyncMock(selected_organization_id=1, is_superuser=False)
    req = InitiateCallRequest(workflow_id=1, phone_number="+15551234567")

    with pytest.raises(HTTPException) as exc_info:
        await initiate_call(req, user=fake_user)
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "phone_suppressed_or_dnc"


@pytest.mark.asyncio
async def test_initiate_call_blocks_outside_jurisdictional_hours(monkeypatch):
    """Verify that initiate_call raises 403 outside_jurisdictional_hours when outside legal hours."""
    from fastapi import HTTPException

    from api.routes.telephony import InitiateCallRequest, initiate_call

    monkeypatch.setattr(
        "api.services.organization_preferences.get_organization_preferences",
        AsyncMock(return_value=AsyncMock(test_phone_number=None, timezone="America/New_York")),
    )
    monkeypatch.setattr(
        "api.routes.telephony.resolve_outbound_configuration_id",
        AsyncMock(return_value=1),
    )
    mock_provider = AsyncMock(validate_config=lambda: True, PROVIDER_NAME="twilio")
    monkeypatch.setattr(
        "api.routes.telephony.get_telephony_provider_by_id",
        AsyncMock(return_value=mock_provider),
    )
    monkeypatch.setattr(
        "api.services.compliance.calling_controls.is_phone_suppressed",
        AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        "api.services.compliance.calling_controls.is_within_jurisdictional_hours",
        lambda *args, **kwargs: False,
    )

    fake_user = AsyncMock(selected_organization_id=1, is_superuser=False)
    # Use valid Manhattan NPA (212) so timezone resolver resolves Eastern time
    req = InitiateCallRequest(workflow_id=1, phone_number="+12129876543")

    with pytest.raises(HTTPException) as exc_info:
        await initiate_call(req, user=fake_user)
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "outside_jurisdictional_hours"


def test_detect_nanp_jurisdiction():
    """Verify NANP area code extraction correctly isolates Canadian vs US numbers."""
    # Canadian area codes
    assert detect_nanp_jurisdiction("+14165551234") == "CA"  # Toronto
    assert detect_nanp_jurisdiction("16045551234") == "CA"   # Vancouver
    assert detect_nanp_jurisdiction("+15145551234") == "CA"  # Montreal
    assert detect_nanp_jurisdiction("+14035551234") == "CA"  # Calgary
    assert detect_nanp_jurisdiction("+19025551234") == "CA"  # Halifax

    # US area codes
    assert detect_nanp_jurisdiction("+12125551234") == "US"  # Manhattan
    assert detect_nanp_jurisdiction("+14155551234") == "US"  # San Francisco
    assert detect_nanp_jurisdiction("+13125551234") == "US"  # Chicago
    assert detect_nanp_jurisdiction("+12065551234") == "US"  # Seattle


def test_crtc_calling_hours_boundaries():
    """CRTC calling rules: Weekdays 9:00 AM - 9:30 PM, Weekends 10:00 AM - 6:00 PM.
    
    Must NOT be confused with US TCPA rules (8:00 AM - 9:00 PM all days).
    """
    toronto_tz = "America/Toronto"

    # Weekday (Monday Nov 9, 2026)
    # 8:30 AM: Legal under TCPA (US), but ILLEGAL under CRTC (Canada)
    mon_early = datetime.datetime(2026, 11, 9, 8, 30, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=mon_early) is False

    # 9:15 AM: Legal under CRTC
    mon_start = datetime.datetime(2026, 11, 9, 9, 15, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=mon_start) is True

    # 9:20 PM (21:20): Legal under CRTC (allows until 9:30 PM on weekdays)
    mon_evening = datetime.datetime(2026, 11, 9, 21, 20, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=mon_evening) is True

    # 9:45 PM (21:45): Illegal under CRTC
    mon_late = datetime.datetime(2026, 11, 9, 21, 45, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=mon_late) is False

    # Weekend (Sunday Nov 15, 2026)
    # 9:30 AM: Legal under TCPA (US 8am), but ILLEGAL under CRTC (starts 10:00 AM)
    sun_early = datetime.datetime(2026, 11, 15, 9, 30, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=sun_early) is False

    # 11:00 AM: Legal under CRTC
    sun_mid = datetime.datetime(2026, 11, 15, 11, 0, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=sun_mid) is True

    # 6:15 PM (18:15): Legal under TCPA (US until 9pm), but ILLEGAL under CRTC (ends 6:00 PM)
    sun_evening = datetime.datetime(2026, 11, 15, 18, 15, tzinfo=ZoneInfo(toronto_tz))
    assert is_within_crtc_hours(recipient_timezone_str=toronto_tz, reference_dt=sun_evening) is False


@pytest.mark.asyncio
async def test_canadian_outbound_marketing_strictly_disabled(monkeypatch):
    """AI-voice telemarketing to Canadian numbers needs prior express consent, which is not yet recorded."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    # Canadian number with marketing call_type must be rejected
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="marketing",
        recipient_timezone="America/Toronto",
    )
    assert allowed is False
    assert code == "canadian_outbound_marketing_disabled"

    # Transactional call within legal hours is permitted
    noon_dt = datetime.datetime(2026, 11, 9, 12, 0, tzinfo=ZoneInfo("America/Toronto"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="transactional",
        recipient_timezone="America/Toronto",
        reference_dt=noon_dt,
    )
    assert allowed is True


@pytest.mark.asyncio
async def test_ported_or_voip_number_denied_without_verified_timezone(monkeypatch):
    """Ported numbers and VoIP numbers cannot rely on area code; must be denied if timezone unverified."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+16045551234",  # Vancouver NPA
        call_type="transactional",
        recipient_timezone=None,
        is_ported_or_voip=True,
    )
    assert allowed is False
    assert code == "unverified_recipient_timezone"
    assert "ported or VoIP" in reason


@pytest.mark.asyncio
async def test_ported_number_allowed_with_verified_timezone(monkeypatch):
    """When a ported number has a verified contact profile timezone, calling within legal hours is permitted."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    noon_pacific = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=ZoneInfo("America/Vancouver"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",  # Toronto NPA, but recipient moved to Vancouver
        call_type="transactional",
        verified_contact_timezone="America/Vancouver",
        is_ported_or_voip=True,
        reference_dt=noon_pacific,
    )
    assert allowed is True


@pytest.mark.asyncio
async def test_multi_timezone_area_code_safe_harbor_intersection(monkeypatch):
    """Area code 208 spans Mountain (Denver) and Pacific (Los Angeles).
    Safe harbor intersection requires the time to be legal in BOTH candidate timezones.
    """
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    # 8:30 AM Denver = 7:30 AM Los Angeles.
    # US TCPA starts at 8:00 AM. In Denver it's 8:30 AM (legal), but in Pacific it's 7:30 AM (ILLEGAL).
    # Safe Harbor intersection must reject to protect Pacific recipients!
    morning_denver = datetime.datetime(2026, 11, 10, 8, 30, tzinfo=ZoneInfo("America/Denver"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+12085551234",  # Idaho NPA
        call_type="transactional",
        recipient_timezone=None,  # Rely on area code hint
        reference_dt=morning_denver,
    )
    assert allowed is False
    assert code == "outside_jurisdictional_hours"
    assert "America/Los_Angeles" in reason

    # At 10:30 AM Denver = 9:30 AM Los Angeles. Legal in BOTH.
    safe_dt = datetime.datetime(2026, 11, 10, 10, 30, tzinfo=ZoneInfo("America/Denver"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+12085551234",
        call_type="transactional",
        recipient_timezone=None,
        reference_dt=safe_dt,
    )
    assert allowed is True


@pytest.mark.asyncio
async def test_invalid_iana_timezone_rejected(monkeypatch):
    """Non-IANA timezone strings (e.g. 'EST', 'GMT+5', 'Invalid/TZ') must be rejected with invalid_timezone."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+12125551234",
        call_type="transactional",
        recipient_timezone="EST",  # Invalid IANA name
    )
    assert allowed is False
    assert code == "invalid_timezone"


@pytest.mark.asyncio
async def test_unrecognized_area_code_denied(monkeypatch):
    """Unrecognized or non-NANP area codes cannot establish a safe harbor and are denied."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+10001234567",
        call_type="transactional",
        recipient_timezone=None,
    )
    assert allowed is False
    assert code == "unverified_recipient_timezone"


@pytest.mark.asyncio
async def test_canadian_crtc_weekend_calling_window_strict_boundaries(monkeypatch):
    """CRTC weekend hours are strictly 10:00 AM - 6:00 PM local time.
    9:15 AM Saturday must be denied; 11:00 AM Saturday must be allowed; 6:30 PM Saturday must be denied.
    """
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )

    # Saturday Nov 14, 2026 at 9:15 AM Eastern (Toronto) - Before 10:00 AM weekend start
    sat_morning = datetime.datetime(2026, 11, 14, 9, 15, tzinfo=ZoneInfo("America/Toronto"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="transactional",
        reference_dt=sat_morning,
    )
    assert allowed is False
    assert code == "outside_jurisdictional_hours"

    # Saturday Nov 14, 2026 at 11:00 AM Eastern (Toronto) - Within 10:00 AM - 6:00 PM window
    sat_midday = datetime.datetime(2026, 11, 14, 11, 0, tzinfo=ZoneInfo("America/Toronto"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="transactional",
        reference_dt=sat_midday,
    )
    assert allowed is True

    # Saturday Nov 14, 2026 at 6:30 PM Eastern (Toronto) - After 6:00 PM weekend end
    sat_evening = datetime.datetime(2026, 11, 14, 18, 30, tzinfo=ZoneInfo("America/Toronto"))
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="transactional",
        reference_dt=sat_evening,
    )
    assert allowed is False
    assert code == "outside_jurisdictional_hours"


@pytest.mark.asyncio
async def test_canadian_opt_out_internal_suppression_enforced(monkeypatch):
    """Numbers with 'opt_out' tag in database are strictly suppressed fail-closed."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[{"id": "1", "status": "active", "tags": ["opt_out"]}]),
    )

    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+14165551234",
        call_type="transactional",
    )
    assert allowed is False
    assert code == "phone_suppressed_or_dnc"


@pytest.mark.asyncio
async def test_canadian_marketing_block_does_not_point_to_dncl_as_the_way_out(
    monkeypatch,
):
    """A DNCL subscription is not consent, so the reason must not suggest it unlocks calls."""
    from api.services.compliance import calling_controls

    monkeypatch.setattr(
        calling_controls.db_client,
        "execute_raw_query",
        AsyncMock(return_value=[]),
    )
    allowed, code, reason = await validate_outbound_call_compliance(
        organization_id=1,
        phone_number="+19055551234",
        call_type="marketing",
        recipient_timezone="America/Toronto",
    )
    assert allowed is False
    assert code == "canadian_outbound_marketing_disabled"
    assert "express consent" in reason
    assert "business numbers" in reason
    assert "pending" not in reason


@pytest.mark.parametrize(
    "written",
    ["+19055551234", "19055551234", "905-555-1234", "(905) 555-1234", "905.555.1234"],
)
def test_phone_match_key_ignores_formatting(written):
    from api.services.compliance.calling_controls import _phone_match_key

    assert _phone_match_key(written) == "9055551234"


def test_phone_match_key_keeps_other_countries_distinct():
    from api.services.compliance.calling_controls import _phone_match_key

    assert _phone_match_key("+919876543210") == "919876543210"
    assert _phone_match_key("sip:front-desk") == ""


@pytest.mark.asyncio
async def test_suppression_lookup_compares_digits(monkeypatch):
    from api.services.compliance import calling_controls

    query = AsyncMock(return_value=[{"id": "1", "status": "new", "tags": ["dnc"]}])
    monkeypatch.setattr(calling_controls.db_client, "execute_raw_query", query)

    assert await calling_controls.is_phone_suppressed(7, "+19055551234") is True
    sql, params = query.await_args.args
    assert params == {
        "org_id": 7,
        "phone": "+19055551234",
        "phone_key": "9055551234",
    }
    assert "regexp_replace" in sql
