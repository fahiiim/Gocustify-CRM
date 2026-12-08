"""Regressions for silent calls and customer follow-up delivery."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.api.v1.endpoints import calls
from app.core.config import settings
from app.core.exceptions import AppException
from app.schemas.call import TelnyxWebhookPayload
from app.services.ai_phone_agent import AIPhoneAgent
from app.services.call_service import CallService
from app.services.email_service import EmailService
from app.services.media_storage_service import MediaStorageService
from app.services import realtime_receptionist as realtime
from app.services.smartflow_service import SmartFlowService
from app.tests.test_realtime_receptionist import FakeCallControl, FakeOpenAI, _ready
from app.tests.test_call_summary_notifications import _fake_email, _fake_sms, _make_agent, _prepare_call
from app.utils.helpers import utc_now


def _voice(db):
    socket, control = FakeOpenAI(), FakeCallControl()
    agent = realtime.RealtimeReceptionist(
        "voice-failure", calls.ai_service, SmartFlowService(db),
        open_socket=lambda: _ready(socket), call_control=control,
    )
    agent.user_id = "guest"
    return agent, socket, control


def test_failed_openai_response_is_saved_and_the_call_is_ended(mock_db):
    agent, socket, control = _voice(mock_db)

    async def run():
        await mock_db.call_logs.insert_one({"twilio_call_sid": agent.call_id})
        await agent.connect()
        await agent.start(AsyncMock())
        await socket.emit({"type": "response.done", "response": {
            "status": "failed", "status_details": {"error": {"code": "insufficient_quota"}},
        }})
        assert control.hung_up == [agent.call_id]
        saved = await mock_db.call_logs.find_one({"twilio_call_sid": agent.call_id})
        assert "insufficient_quota" in saved["ai_audio_error"]
        await agent.close()
    asyncio.run(run())


def test_closed_openai_socket_cannot_leave_a_connected_silent_call(mock_db):
    agent, socket, control = _voice(mock_db)

    async def run():
        await agent.connect()
        await agent.start(AsyncMock())
        await socket.emit(None)
        await asyncio.wait_for(agent.reader_task, 1)
        assert control.hung_up == [agent.call_id]
        await agent.close()
    asyncio.run(run())


def test_first_audio_deadline_applies_even_while_a_greeting_is_pending(mock_db, monkeypatch):
    agent, _, control = _voice(mock_db)
    monkeypatch.setattr(realtime, "FIRST_AUDIO_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(realtime, "WATCH_INTERVAL_SECONDS", 0.005)

    async def run():
        await agent.connect()
        await agent.start(AsyncMock())
        await asyncio.wait_for(agent.watch_task, 1)
        assert control.hung_up == [agent.call_id]
        assert "greeting deadline" in agent.audio_failure_reason
        await agent.close()
    asyncio.run(run())


def test_failed_audio_write_is_not_counted_as_successful_first_audio(mock_db):
    agent, socket, control = _voice(mock_db)

    async def run():
        await agent.connect()
        await agent.start(AsyncMock(side_effect=RuntimeError("media socket closed")))
        await socket.emit({"type": "response.output_audio.delta", "delta": "//79/A=="})
        assert agent.media_to_first_audio_ms is None
        assert control.hung_up == [agent.call_id]
        await agent.close()
    asyncio.run(run())


def test_normal_response_cancellation_does_not_disconnect_the_customer(mock_db):
    agent, socket, control = _voice(mock_db)

    async def run():
        await agent.connect()
        await agent.start(AsyncMock())
        await socket.emit({"type": "response.done", "response": {"status": "cancelled"}})
        assert control.hung_up == []
        await agent.close()
    asyncio.run(run())


def test_carrier_stream_failure_webhook_ends_the_ai_call(client, mock_db, monkeypatch):
    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)
    hangup = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, "hangup_call", hangup)
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": "carrier-failure", "ai_ready": True}))
    response = client.post("/api/v1/calls/webhook", json={"data": {
        "event_type": "streaming.failed", "payload": {
            "call_control_id": "carrier-failure", "failure_reason": "connection_failed",
        },
    }})
    assert response.status_code == 200
    hangup.assert_awaited_once_with("carrier-failure")
    saved = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "carrier-failure"}))
    assert "connection_failed" in saved["ai_audio_error"]


def test_stream_failure_does_not_disconnect_a_call_already_transferred_to_a_person(client, mock_db, monkeypatch):
    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)
    hangup = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, "hangup_call", hangup)
    asyncio.run(mock_db.call_logs.insert_one({
        "twilio_call_sid": "transferred", "ai_ready": True, "disposition": "transferred",
    }))
    assert client.post("/api/v1/calls/webhook", json={"data": {
        "event_type": "streaming.failed", "payload": {"call_control_id": "transferred", "failure_reason": "disconnected"},
    }}).status_code == 200
    hangup.assert_not_awaited()


def test_rejected_stream_start_does_not_leave_the_outbound_call_running(mock_db, monkeypatch):
    service = SmartFlowService(mock_db)
    monkeypatch.setattr(service, "update_call_log_from_provider_callback", AsyncMock())
    monkeypatch.setattr(calls, "_prewarm_ai_session", AsyncMock())
    monkeypatch.setattr(CallService, "start_streaming", AsyncMock(return_value=False))
    hangup = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, "hangup_call", hangup)
    asyncio.run(mock_db.call_logs.insert_one({
        "twilio_call_sid": "stream-rejected", "user_id": "guest", "call_type": "outbound", "ai_ready": True,
    }))
    asyncio.run(calls._handle_call_status(
        service, "stream-rejected", "call.answered", TelnyxWebhookPayload(call_control_id="stream-rejected"),
    ))
    hangup.assert_awaited_once_with("stream-rejected")


def _summary_call(db, **fields):
    user = {"email": "summary-owner@example.com", "role": "owner", "business_name": "Test Biz"}
    uid = asyncio.run(db.users.insert_one(user)).inserted_id
    call = _prepare_call(db, uid, {
        "call_type": "outbound", "ai_ready": True, "from_number": "+15550001111",
        "phone_number": "+15559998888", "answered_at": utc_now(), **fields,
    })
    agent = _make_agent(db, uid)
    agent.is_outbound = True
    return agent, call


def test_email_failure_does_not_prevent_the_customer_summary_sms(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db)
    monkeypatch.setattr(EmailService, "send", AsyncMock(side_effect=RuntimeError("email unavailable")))
    sent = _fake_sms(monkeypatch)
    asyncio.run(agent._notify_summary({"purpose": "We discussed a cleaning.", "status": "generated"}, call))
    assert len(sent) == 1 and sent[0]["to_number"] == call["phone_number"]


def test_customer_sms_is_sent_before_waiting_for_owner_email(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db)
    sent = _fake_sms(monkeypatch)

    async def email(self, **kwargs):
        assert len(sent) == 1, "Owner email must not delay the customer's SMS"

    monkeypatch.setattr(EmailService, "send", email)
    asyncio.run(agent._notify_summary({"purpose": "We discussed a cleaning.", "status": "generated"}, call))
    assert asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))["summary_email_sent"] is True


def test_simultaneous_summary_callbacks_send_one_customer_sms(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db)
    _fake_email(monkeypatch)
    sent = _fake_sms(monkeypatch)

    async def run():
        summary = {"purpose": "We discussed a cleaning.", "status": "generated"}
        await asyncio.gather(agent._notify_summary(summary, call), agent._notify_summary(summary, call))
    asyncio.run(run())
    assert len(sent) == 1
    message = asyncio.run(mock_db.messages.find_one({"platform": "sms"}))
    assert message["status"] == "sent"
    saved = asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))
    assert saved["summary_sms_message_id"] == str(message["_id"])


def test_sms_failure_is_not_marked_sent_and_can_be_retried(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db)
    _fake_email(monkeypatch)
    monkeypatch.setattr(CallService, "send_sms", AsyncMock(side_effect=AppException(
        status_code=502, code="TELNYX_SMS_SEND_FAILED", message="Carrier rejected the SMS.",
    )))
    summary = {"purpose": "We discussed a cleaning.", "status": "generated"}
    asyncio.run(agent._notify_summary(summary, call))
    failed = asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))
    assert failed["summary_sms_status"] == "failed" and not failed.get("followup_sms_sent")
    assert "Carrier rejected" in failed["summary_sms_error"]
    sent = _fake_sms(monkeypatch)
    asyncio.run(agent._notify_summary(summary, call))
    assert len(sent) == 1
    assert asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))["summary_sms_status"] == "sent"


@pytest.mark.parametrize("disabled", ["toggle", "permission"])
def test_summary_sms_respects_the_business_sms_controls(mock_db, monkeypatch, disabled):
    agent, call = _summary_call(mock_db)
    _fake_email(monkeypatch)
    sent = _fake_sms(monkeypatch)
    field = "ai_call_settings.sms_confirmations_enabled" if disabled == "toggle" else "ai_call_settings.ai_capabilities.send_sms"
    asyncio.run(mock_db.organizations.update_one({"organization_id": agent.user_id}, {"$set": {field: False if disabled == "toggle" else "disabled"}}))
    asyncio.run(agent._notify_summary({"purpose": "A cleaning.", "status": "generated"}, call))
    assert sent == []
    assert asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))["summary_sms_status"] == "blocked"


def test_silent_call_sends_an_honest_failure_followup_without_inventing_a_summary(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db, ai_audio_error="No audio received.")
    agent.transcript_log = [{"speaker": "ai", "text": "Your appointment is confirmed."}]
    monkeypatch.setattr(agent.ai_service, "summarize_call", Mock(side_effect=AssertionError("No customer conversation")))
    _fake_email(monkeypatch)
    sent = _fake_sms(monkeypatch)
    asyncio.run(agent.finalize_session())
    assert len(sent) == 1
    assert "couldn't complete" in sent[0]["message"]
    assert "appointment is confirmed" not in sent[0]["message"]


def test_hangup_waits_for_an_active_agent_but_covers_a_missing_media_session(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db, ai_audio_error="Media never connected.")
    _fake_email(monkeypatch)
    sent = _fake_sms(monkeypatch)
    calls.active_sessions[agent.call_id] = agent
    try:
        asyncio.run(calls._send_outbound_followup_sms(SmartFlowService(mock_db), call))
        assert sent == []
    finally:
        calls.active_sessions.pop(agent.call_id, None)
    asyncio.run(calls._send_outbound_followup_sms(SmartFlowService(mock_db), call))
    asyncio.run(calls._send_outbound_followup_sms(SmartFlowService(mock_db), call))
    assert len(sent) == 1 and "couldn't complete" in sent[0]["message"]


def test_recording_summary_runs_off_the_audio_event_loop(mock_db, monkeypatch):
    import httpx

    loop_thread = threading.get_ident()
    summary = {"purpose": "Customer asked about a cleaning.", "status": "generated"}

    def summarize(_):
        assert threading.get_ident() != loop_thread
        return summary

    class RecordingClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url): return SimpleNamespace(status_code=200, content=b"recorded-audio")

    monkeypatch.setattr(httpx, "AsyncClient", RecordingClient)
    monkeypatch.setattr(MediaStorageService, "store_file", lambda *args, **kwargs: SimpleNamespace(url="/test-recording.mp3"))
    monkeypatch.setattr(calls.ai_service, "_transcribe_audio_with_openai", lambda **kwargs: ("Customer asked about a cleaning.", None))
    monkeypatch.setattr(calls.ai_service, "summarize_call", summarize)
    monkeypatch.setattr(calls, "_post_lead_call_summary", AsyncMock())
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": "recording-thread", "user_id": "guest"}))
    asyncio.run(calls._process_recording(mock_db, "recording-thread", "guest", "https://recording.example/test"))
    saved = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "recording-thread"}))
    assert saved["ai_summary"] == summary


@pytest.mark.parametrize("receiver", ["calls", "integrations"])
def test_summary_tracks_carrier_failure_and_delivery_receipts(client, mock_db, monkeypatch, receiver):
    from app.services.smartflow.integration_service import IntegrationService

    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)
    agent, call = _summary_call(mock_db)
    _fake_email(monkeypatch)
    sent = _fake_sms(monkeypatch)
    summary = {"purpose": "We discussed a cleaning.", "status": "generated"}
    asyncio.run(agent._notify_summary(summary, call))

    def receipt(status):
        event = {"data": {"event_type": "message.finalized", "payload": {
            "id": "summary-test-sms", "to": [{"status": status}],
        }}}
        if receiver == "calls":
            assert client.post("/api/v1/calls/sms-webhook", json=event).status_code == 200
        else:
            assert asyncio.run(IntegrationService(mock_db).handle_telnyx_sms_event(event))["status"] in {"processed", "ignored"}

    receipt("delivery_failed")
    failed = asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))
    assert failed["summary_sms_status"] == "failed" and failed["followup_sms_sent"] is False
    receipt("delivered")
    receipt("delivery_failed")  # an older receipt must not regress delivered state
    delivered = asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))
    assert delivered["summary_sms_status"] == "delivered"
    message = asyncio.run(mock_db.messages.find_one({"provider_message_id": "summary-test-sms"}))
    assert message["status"] == "delivered" and not message.get("delivery_error")
    asyncio.run(agent._notify_summary(summary, call))
    assert len(sent) == 1


def test_classic_greeting_with_no_audio_is_ended_at_the_deadline(client, mock_db, monkeypatch):
    ended = threading.Event()
    monkeypatch.setattr(calls, "choose_voice_engine", AsyncMock(return_value="classic"))
    monkeypatch.setattr(calls, "FIRST_AUDIO_TIMEOUT_SECONDS", 0.01)

    async def no_audio(agent, send):
        await asyncio.Event().wait()

    async def hangup(control, call_id):
        ended.set()
        return True

    monkeypatch.setattr(AIPhoneAgent, "greet", no_audio)
    monkeypatch.setattr(CallService, "hangup_call", hangup)
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": "classic-no-audio", "user_id": "guest", "status": "answered"}))
    with client.websocket_connect("/api/v1/calls/stream/classic-no-audio") as websocket:
        websocket.send_json({"event": "start", "stream_id": "classic-test"})
        assert ended.wait(2), "A stalled greeting must not leave the phone call running"
        websocket.send_json({"event": "stop"})
    saved = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "classic-no-audio"}))
    assert "greeting deadline" in saved["ai_audio_error"]


def test_a_long_audible_classic_greeting_is_not_cut_off(client, mock_db, monkeypatch):
    monkeypatch.setattr(calls, "choose_voice_engine", AsyncMock(return_value="classic"))
    monkeypatch.setattr(calls, "FIRST_AUDIO_TIMEOUT_SECONDS", 0.01)
    hangup = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, "hangup_call", hangup)

    async def audible(agent, send):
        agent.speaking_started_at = time.monotonic()
        await send({"event": "media", "media": {"payload": "first-audio"}})
        await asyncio.sleep(0.03)
        await send({"event": "media", "media": {"payload": "last-audio"}})

    monkeypatch.setattr(AIPhoneAgent, "greet", audible)
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": "classic-audible", "user_id": "guest", "status": "answered"}))
    with client.websocket_connect("/api/v1/calls/stream/classic-audible") as websocket:
        websocket.send_json({"event": "start", "stream_id": "classic-test"})
        assert websocket.receive_json()["media"]["payload"] == "first-audio"
        assert websocket.receive_json()["media"]["payload"] == "last-audio"
        websocket.send_json({"event": "stop"})
    hangup.assert_not_awaited()
