"""Exercise the real OpenAI SDK against offline provider responses."""
import asyncio
import base64
import json
from importlib import import_module
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIStatusError, AsyncOpenAI, OpenAI

from app.core.config import settings
from app.core.exceptions import AppException
from app.services import gocustify_ai_service as speech
from app.services.call_service import CallService
from app.services.gocustify_ai_service import GoCustifyAIService
from app.services.openai_errors import openai_error
from app.tests.test_ai_call_reliability import _make_agent
from app.tests.test_call_summary_notifications import _fake_email
from app.tests.test_team_direct_messaging import _signup
from app.tests.test_voice_failure_and_summary_sms import _summary_call
from app.services.smartflow_service import SmartFlowService
from app.workflows import utils


def _credits_exhausted(request):
    return httpx.Response(429, json={"error": {
        "code": "credit_balance_exhausted", "type": "insufficient_quota",
        "message": "No credits remaining. Private diagnostic: sk-do-not-expose.",
    }})


@pytest.mark.parametrize("status,code,error_type,expected", [
    (429, "credit_balance_exhausted", "insufficient_quota", "AI_CREDITS_EXHAUSTED"),
    (429, "insufficient_quota", "insufficient_quota", "AI_QUOTA_EXCEEDED"),
    (429, "project_spend_limit_exceeded", None, "AI_QUOTA_EXCEEDED"),
    (429, "rate_limit_exceeded", None, "AI_RATE_LIMITED"),
    (401, "invalid_api_key", None, "AI_ACCESS_DENIED"),
    (500, "server_error", None, "AI_PROVIDER_UNAVAILABLE"),
])
def test_provider_errors_are_actionable_without_exposing_raw_diagnostics(status, code, error_type, expected):
    request = httpx.Request("POST", "https://api.openai.com/v1/audio/speech")
    body = {"error": {"code": code, "type": error_type, "message": "sk-do-not-expose"}}
    exc = APIStatusError("sk-do-not-expose", response=httpx.Response(status, request=request), body=body)
    failure = openai_error(exc)
    assert failure.status_code == 503 and failure.code == expected
    assert failure.details["provider_code"] == code
    assert "sk-do-not-expose" not in str(failure) + str(failure.details)


@pytest.mark.parametrize("text", ["Hello there.", "Hello there. How can I help you today?"])
def test_speech_quota_failure_ends_the_call_and_retains_the_real_reason(mock_db, monkeypatch, text):
    requests = []

    def reject(request):
        requests.append(request)
        return _credits_exhausted(request)

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")

    async def run():
        async with AsyncOpenAI(api_key="offline-test-key", max_retries=2,
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject))) as sdk:
            monkeypatch.setattr(speech, "_get_async_openai_client", lambda: sdk)
            agent = _make_agent(SmartFlowService(mock_db))
            agent.stream_sid = "offline-stream"
            agent.call_settings = {"voice_id": "female_warm"}
            agent.call_control = type("Control", (), {"hangup_call": AsyncMock(return_value=True)})()
            await mock_db.call_logs.insert_one({"twilio_call_sid": agent.call_id})
            send = AsyncMock()
            assert await agent._speak_unlocked(text, send) is False
            assert agent.should_hangup is True
            agent.call_control.hangup_call.assert_awaited_once_with(agent.call_id)
            send.assert_not_awaited()
            saved = await mock_db.call_logs.find_one({"twilio_call_sid": agent.call_id})
            assert "AI_CREDITS_EXHAUSTED" in saved["ai_audio_error"]
            assert "sk-do-not-expose" not in saved["ai_audio_error"]

    asyncio.run(run())
    # One request per sentence; neither the SDK nor phone agent retries billing failures.
    assert 1 <= len(requests) <= 2
    assert len({request.content for request in requests}) == len(requests)


def test_successful_provider_pcm_still_reaches_the_carrier(mock_db, monkeypatch):
    pcm = b"\x00\x20" * 480  # 20 ms of non-silent 24 kHz PCM.
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")

    async def run():
        async with AsyncOpenAI(api_key="offline-test-key", http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=pcm)),
        )) as sdk:
            monkeypatch.setattr(speech, "_get_async_openai_client", lambda: sdk)
            agent = _make_agent(SmartFlowService(mock_db))
            agent.stream_sid = "offline-stream"
            agent.call_settings = {"voice_id": "female_warm"}
            send = AsyncMock()
            assert await agent._speak_unlocked("Hello there.", send) is True
            payload = base64.b64decode(send.await_args.args[0]["media"]["payload"])
            assert len(payload) == 160 and payload != b"\xff" * 160
            assert agent.audio_failure_reason is None and not agent.should_hangup

    asyncio.run(run())


@pytest.mark.parametrize("voice_id,provider_voice,model", [
    ("male_exec", "ash", "tts-1"),
    ("male_warm", "verse", "gpt-4o-mini-tts"),
    ("female_exec", "sage", "tts-1"),
    ("female_warm", "coral", "tts-1"),
    ("neutral_assistant", "alloy", "tts-1"),
])
def test_every_voice_uses_a_compatible_speech_model_in_both_paths(monkeypatch, voice_id, provider_voice, model):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")
    requests = []

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        # Simulate the provider rejecting an unsupported model/voice pairing.
        if body["voice"] == "verse" and body["model"] == "tts-1":
            return httpx.Response(400, json={"error": {"code": "invalid_voice", "message": "Unsupported voice"}})
        return httpx.Response(200, content=b"offline-audio")

    with OpenAI(api_key="offline-test-key", http_client=httpx.Client(transport=httpx.MockTransport(provider))) as sdk:
        monkeypatch.setattr(speech, "_get_sync_openai_client", lambda: sdk)
        result = GoCustifyAIService()._synthesize_speech_sync("Hello.", voice_id)
        assert result["audio_base64"]

    async def run():
        async with AsyncOpenAI(api_key="offline-test-key", http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(provider),
        )) as sdk:
            monkeypatch.setattr(speech, "_get_async_openai_client", lambda: sdk)
            chunks = [chunk async for chunk in GoCustifyAIService().synthesize_speech_stream("Hello.", voice_id)]
            assert b"".join(chunks) == b"offline-audio"

    asyncio.run(run())
    assert [(body["voice"], body["model"]) for body in requests] == [(provider_voice, model)] * 2


@pytest.mark.parametrize("success", [False, True])
def test_speech_endpoint_reports_provider_failure_instead_of_empty_success(client, mock_db, monkeypatch, success):
    headers, _ = _signup(client, mock_db, "speech-provider@example.com", "Owner")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")
    requests = []

    def provider(request):
        requests.append(request)
        return httpx.Response(200, content=b"offline-wav") if success else _credits_exhausted(request)

    with OpenAI(api_key="offline-test-key", max_retries=2,
                http_client=httpx.Client(transport=httpx.MockTransport(provider))) as sdk:
        monkeypatch.setattr(speech, "_get_sync_openai_client", lambda: sdk)
        response = client.post("/api/v1/smartflow/ai/synthesize-speech", headers=headers, json={"text": "Hello."})
    assert len(requests) == 1
    if success:
        assert response.status_code == 200
        assert base64.b64decode(response.json()["data"]["audio"]["audio_base64"]) == b"offline-wav"
    else:
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "AI_CREDITS_EXHAUSTED"
        assert "credits" in response.json()["message"].lower()
        assert "sk-do-not-expose" not in response.text


def test_workflow_provider_failure_returns_structured_error_with_cors(client, mock_db, monkeypatch):
    headers, _ = _signup(client, mock_db, "workflow-provider@example.com", "Owner")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")
    requests = []

    def reject(request):
        requests.append(request)
        return _credits_exhausted(request)

    monkeypatch.setattr(utils, "AsyncOpenAI", lambda **kwargs: AsyncOpenAI(
        **kwargs,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject)),
    ))
    response = client.post("/api/v1/smartflow/ai/workflow-prefill", headers={
        **headers, "Origin": "http://localhost:5173",
    }, json={"transcript": "Say hello in one short sentence."})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "AI_CREDITS_EXHAUSTED"
    assert response.headers["access-control-allow-origin"] in {"*", "http://localhost:5173"}
    assert "sk-do-not-expose" not in response.text
    assert len(requests) == 1


def test_workflow_data_collection_does_not_turn_provider_failure_into_completed_action(monkeypatch):
    from app.workflows.state import WorkflowState

    module = import_module("app.workflows.nodes.collect_data")
    monkeypatch.setattr(module, "call_llm", AsyncMock(side_effect=AppException(
        503, "AI_CREDITS_EXHAUSTED", "Add API credits.",
    )))
    with pytest.raises(AppException, match="Add API credits"):
        asyncio.run(module.collect_data(WorkflowState(command="Create invoice", intent="invoice")))


def test_chat_provider_failure_is_not_reported_as_a_fabricated_success(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-test-key")
    requests = []

    def reject(request):
        requests.append(request)
        return _credits_exhausted(request)

    async def run():
        async with AsyncOpenAI(api_key="offline-test-key", max_retries=2,
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject))) as sdk:
            monkeypatch.setattr(speech, "_get_async_openai_client", lambda: sdk)
            with pytest.raises(AppException) as caught:
                await GoCustifyAIService()._generate_with_openai("Hello", [])
            assert caught.value.code == "AI_CREDITS_EXHAUSTED"

    asyncio.run(run())
    assert len(requests) == 1


def test_call_summary_retains_carrier_rejection_details(mock_db, monkeypatch):
    agent, call = _summary_call(mock_db)
    _fake_email(monkeypatch)
    send = AsyncMock(side_effect=AppException(502, "TELNYX_SMS_FAILED", "Telnyx could not send the SMS.",
                                             details={"error": "40318: recipient rejected by carrier"}))
    monkeypatch.setattr(CallService, "send_sms", send)
    asyncio.run(agent._notify_summary({"purpose": "We discussed a cleaning.", "status": "generated"}, call))
    saved = asyncio.run(mock_db.call_logs.find_one({"_id": call["_id"]}))
    assert saved["summary_sms_status"] == "failed"
    assert "40318: recipient rejected by carrier" in saved["summary_sms_error"]
    assert not saved.get("followup_sms_sent")
    send.assert_awaited_once()
