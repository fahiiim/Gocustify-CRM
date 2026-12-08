from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.services.call_service import CallService
from app.tests.test_ai_call_scheduling import _owner_with_org
from app.tests.test_calls_api import _noop_answer, _webhook_envelope

CUSTOMER_PHONE = "+15557778888"


@pytest.fixture
def sms_provider(monkeypatch):
    # Successful delivery must not depend on a developer's local credentials.
    monkeypatch.setattr(settings, "TELNYX_API_KEY", None)
    monkeypatch.setattr(settings, "TELNYX_PHONE_NUMBER", None)
    provider = AsyncMock(return_value={"data": {"id": "mock-outbound-summary-sms"}})
    monkeypatch.setattr(CallService, "send_sms", provider)
    return provider


def _outbound_call_log(owner_id: str, *, purpose: str, sid: str = "v2:outbound-followup") -> dict:
    return {
        "user_id": owner_id,
        "twilio_call_sid": sid,
        "call_type": "outbound",
        "ai_ready": True,
        "purpose": purpose,
        "phone_number": CUSTOMER_PHONE,
        "contact_name": "Nadia",
        "status": "in-progress",
    }


def _hangup(client, monkeypatch, sid: str) -> None:
    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)
    monkeypatch.setattr(CallService, "answer_call", _noop_answer)
    body = _webhook_envelope(
        "call.hangup",
        {"call_control_id": sid, "hangup_cause": "normal_clearing", "call_duration_secs": 30, "from": "+15550009999", "to": CUSTOMER_PHONE},
    )
    response = client.post("/api/v1/calls/webhook", content=body)
    assert response.status_code == 200, response.text


def _texts(mock_db):
    return asyncio.run(mock_db.messages.find({"platform": "sms", "automated": True}).sort("timestamp", 1).to_list(None))


def test_a_configured_follow_up_is_included_with_the_call_summary(client, mock_db, monkeypatch, sms_provider):
    headers, owner_id = _owner_with_org(client, mock_db, "followup-sms@example.com")
    asyncio.run(
        mock_db.organizations.insert_one(
            {
                "organization_id": owner_id,
                "business_name": "Bright Dental",
                "telnyx_phone_number": "+15550009999",
                "ai_call_settings": {
                    "outbound_call_purposes": [
                        {"id": "lead_follow_up", "name": "Lead Follow-Up", "active": True, "follow_up_sms": "{business}: thanks for your time today!"}
                    ]
                },
            }
        )
    )
    asyncio.run(mock_db.call_logs.insert_one({
        **_outbound_call_log(owner_id, purpose="lead_follow_up"),
        "ai_summary": {"purpose": "Nadia asked about a cleaning.", "status": "generated"},
    }))

    _hangup(client, monkeypatch, "v2:outbound-followup")

    [text] = _texts(mock_db)
    assert text["content"] == (
        "Bright Dental: Call summary: Nadia asked about a cleaning.\n"
        "Bright Dental: thanks for your time today!"
    )
    assert text["status"] == "sent"
    assert text["provider_message_id"] == "mock-outbound-summary-sms"
    sms_provider.assert_awaited_once_with(
        to_number=CUSTOMER_PHONE, from_number="+15550009999", message=text["content"],
    )
    saved = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "v2:outbound-followup"}))
    assert saved["summary_sms_provider_id"] == text["provider_message_id"]


def test_a_call_summary_is_sent_without_a_configured_follow_up(client, mock_db, monkeypatch, sms_provider):
    headers, owner_id = _owner_with_org(client, mock_db, "followup-sms-none@example.com")
    asyncio.run(
        mock_db.organizations.insert_one(
            {
                "organization_id": owner_id,
                "business_name": "Bright Dental",
                "telnyx_phone_number": "+15550009999",
                "ai_call_settings": {"outbound_call_purposes": [{"id": "missed_call_callback", "name": "Missed-Call Callback", "active": True}]},
            }
        )
    )
    asyncio.run(mock_db.call_logs.insert_one({
        **_outbound_call_log(owner_id, purpose="missed_call_callback", sid="v2:outbound-none"),
        "ai_summary": {"purpose": "Nadia requested a callback tomorrow.", "status": "generated"},
    }))

    _hangup(client, monkeypatch, "v2:outbound-none")

    [text] = _texts(mock_db)
    assert text["content"] == "Bright Dental: Call summary: Nadia requested a callback tomorrow."
    sms_provider.assert_awaited_once()


def test_an_inbound_calls_hangup_never_triggers_a_follow_up_sms(client, mock_db, monkeypatch, sms_provider):
    headers, owner_id = _owner_with_org(client, mock_db, "followup-sms-inbound@example.com")
    asyncio.run(
        mock_db.organizations.insert_one(
            {
                "organization_id": owner_id,
                "business_name": "Bright Dental",
                "telnyx_phone_number": "+15550009999",
                "ai_call_settings": {
                    "outbound_call_purposes": [{"id": "lead_follow_up", "name": "Lead Follow-Up", "active": True, "follow_up_sms": "should never send"}]
                },
            }
        )
    )
    asyncio.run(
        mock_db.call_logs.insert_one(
            {
                "user_id": owner_id,
                "twilio_call_sid": "v2:inbound-call",
                "call_type": "incoming",
                "ai_ready": True,
                "purpose": "lead_follow_up",  # should be ignored - this field only means something on an outbound call
                "from_number": CUSTOMER_PHONE,
                "status": "in-progress",
            }
        )
    )

    _hangup(client, monkeypatch, "v2:inbound-call")

    assert _texts(mock_db) == []
    sms_provider.assert_not_awaited()


def test_the_hangup_webhook_firing_twice_only_sends_the_text_once(client, mock_db, monkeypatch, sms_provider):
    headers, owner_id = _owner_with_org(client, mock_db, "followup-sms-dedupe@example.com")
    asyncio.run(
        mock_db.organizations.insert_one(
            {
                "organization_id": owner_id,
                "business_name": "Bright Dental",
                "telnyx_phone_number": "+15550009999",
                "ai_call_settings": {
                    "outbound_call_purposes": [{"id": "lead_follow_up", "name": "Lead Follow-Up", "active": True, "follow_up_sms": "{business}: thanks!"}]
                },
            }
        )
    )
    asyncio.run(mock_db.call_logs.insert_one(_outbound_call_log(owner_id, purpose="lead_follow_up", sid="v2:outbound-dupe")))

    _hangup(client, monkeypatch, "v2:outbound-dupe")
    _hangup(client, monkeypatch, "v2:outbound-dupe")

    [text] = _texts(mock_db)
    assert "couldn't complete our phone conversation" in text["content"]
    assert "thanks!" not in text["content"]
    sms_provider.assert_awaited_once()
