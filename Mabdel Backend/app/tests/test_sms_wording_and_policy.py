from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.core.config import settings
from app.services.call_service import CallService
from app.services.smartflow.appointment_notifications import AppointmentNotifier
from app.tests.test_ai_call_scheduling import _owner_with_org
from app.tests.test_realtime_receptionist import FakeCallControl, FakeOpenAI, _business, _receptionist
from app.utils.helpers import utc_now


@pytest.fixture
def sms_provider(monkeypatch):
    # Match a credential-free CI environment. Successful wording tests supply
    # their own business sender and provider response, independent of .env.
    monkeypatch.setattr(settings, "TELNYX_PHONE_NUMBER", None)
    monkeypatch.setattr(settings, "TELNYX_API_KEY", None)
    provider = AsyncMock(return_value={"id": "mock-wording-sms"})
    monkeypatch.setattr(CallService, "send_sms", provider)
    return provider


def _owner_with_sms(client, mock_db, email):
    headers, owner_id = _owner_with_org(client, mock_db, email)
    asyncio.run(mock_db.organizations.update_one(
        {"organization_id": owner_id},
        {"$set": {"telnyx_phone_number": "+12025550111"}},
        upsert=True,
    ))
    return headers, owner_id


def test_custom_wording_replaces_the_built_in_text_for_that_kind_only(client, mock_db, sms_provider):
    headers, owner_id = _owner_with_sms(client, mock_db, "wording-custom@example.com")
    response = client.patch(
        "/api/v1/smartflow/ai-call-settings",
        headers=headers,
        json={"sms_wording": {"booked": "Bright Dental: see you {when}!"}},
    )
    assert response.status_code == 200, response.text
    starts_at = utc_now() + timedelta(days=1)
    booked_id = asyncio.run(
        AppointmentNotifier(mock_db).notify(owner_id, kind="booked", phone="+8801711111111", name="Karim", starts_at=starts_at)
    )
    cancelled_id = asyncio.run(
        AppointmentNotifier(mock_db).notify(owner_id, kind="cancelled", phone="+8801711111111", name="Karim", starts_at=starts_at)
    )
    assert booked_id is not None and cancelled_id is not None
    booked = asyncio.run(mock_db.messages.find_one({"_id": ObjectId(booked_id)}))
    cancelled = asyncio.run(mock_db.messages.find_one({"_id": ObjectId(cancelled_id)}))
    assert booked["content"].startswith("Bright Dental: see you ") and "confirmed" not in booked["content"]
    assert "cancelled" in cancelled["content"].lower()  # untouched kind still uses the built-in text
    assert sms_provider.await_count == 2
    assert [call.kwargs["message"] for call in sms_provider.await_args_list] == [booked["content"], cancelled["content"]]
    assert all(call.kwargs["from_number"] == "+12025550111" for call in sms_provider.await_args_list)


def test_a_broken_placeholder_falls_back_to_the_built_in_text_instead_of_failing(client, mock_db, sms_provider):
    headers, owner_id = _owner_with_sms(client, mock_db, "wording-broken@example.com")
    response = client.patch(
        "/api/v1/smartflow/ai-call-settings",
        headers=headers,
        json={"sms_wording": {"booked": "See you {when}, ask about {discount}!"}},
    )
    assert response.status_code == 200, response.text
    message_id = asyncio.run(
        AppointmentNotifier(mock_db).notify(
            owner_id, kind="booked", phone="+8801722222222", name="Nadia", starts_at=utc_now() + timedelta(days=1)
        )
    )
    assert message_id is not None
    message = asyncio.run(mock_db.messages.find_one({"_id": ObjectId(message_id)}))
    assert "confirmed" in message["content"]  # the built-in text, not a crash or a literal "{discount}"
    assert "{discount}" not in message["content"]
    sms_provider.assert_awaited_once()
    assert sms_provider.await_args.kwargs["message"] == message["content"]


def test_wording_does_not_report_success_without_a_business_sender(client, mock_db, sms_provider):
    headers, owner_id = _owner_with_org(client, mock_db, "wording-no-sender@example.com")
    response = client.patch(
        "/api/v1/smartflow/ai-call-settings", headers=headers,
        json={"sms_wording": {"booked": "See you {when}!"}},
    )
    assert response.status_code == 200, response.text
    message_id = asyncio.run(AppointmentNotifier(mock_db).notify(
        owner_id, kind="booked", phone="+8801711111111", name="Karim", starts_at=utc_now() + timedelta(days=1),
    ))
    assert message_id is None
    message = asyncio.run(mock_db.messages.find_one({"platform": "sms"}))
    assert message["status"] == "failed" and "no SMS number" in message["delivery_error"]
    sms_provider.assert_not_awaited()


def test_wording_is_control_char_cleaned_and_length_capped(client, mock_db):
    headers, _ = _owner_with_org(client, mock_db, "wording-clean@example.com")
    response = client.patch(
        "/api/v1/smartflow/ai-call-settings",
        headers=headers,
        json={"sms_wording": {"reminder": "  hi\x07 there  "}},
    )
    assert response.status_code == 200
    assert response.json()["data"]["sms_wording"]["reminder"] == "hi there"


def test_cancellation_policy_reaches_the_receptionists_instructions(client, mock_db, monkeypatch):
    owner_id = _business(
        client, mock_db, monkeypatch, "policy-reaches@example.com",
        cancellation_policy="Cancellations need 24 hours' notice or a $25 fee applies.",
    )
    agent = _receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl())
    instructions = asyncio.run(agent.build_instructions())
    assert "Cancellations need 24 hours' notice or a $25 fee applies." in instructions
    assert "CANCELLATION POLICY" in instructions


def test_no_policy_set_adds_nothing_to_the_instructions(client, mock_db, monkeypatch):
    owner_id = _business(client, mock_db, monkeypatch, "policy-empty@example.com")
    agent = _receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl())
    instructions = asyncio.run(agent.build_instructions())
    assert "CANCELLATION POLICY" not in instructions


def test_cancellation_policy_is_control_char_cleaned_and_length_capped(client, mock_db):
    headers, _ = _owner_with_org(client, mock_db, "policy-clean@example.com")
    response = client.patch(
        "/api/v1/smartflow/ai-call-settings",
        headers=headers,
        json={"cancellation_policy": "  No refunds after 24h\x07  "},
    )
    assert response.status_code == 200
    assert response.json()["data"]["cancellation_policy"] == "No refunds after 24h"
