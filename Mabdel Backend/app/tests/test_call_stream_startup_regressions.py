"""Exercise the actual ASGI media route, including real-world encoded call IDs."""
import asyncio
from urllib.parse import urlsplit

import pytest
from starlette.websockets import WebSocketDisconnect

from app.api.v1.endpoints import calls
from app.services.ai_phone_agent import AIPhoneAgent
from app.services.smartflow_service import SmartFlowService


@pytest.mark.parametrize("call_id", ["v2:plain-call", "v2:caller/a+b==", "v3:caller/more/segments=="])
def test_encoded_call_id_reaches_the_media_route_and_receives_a_greeting(client, mock_db, monkeypatch, call_id):
    async def classic(*args):
        return "classic"
    async def greet(agent, send):
        await send({"event": "media", "media": {"payload": "test-greeting"}})
    monkeypatch.setattr(calls, "choose_voice_engine", classic)
    monkeypatch.setattr(AIPhoneAgent, "greet", greet)
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": call_id, "user_id": "guest", "status": "answered", "direction": "inbound"}))
    path = urlsplit(calls.call_service.build_media_stream_url(call_id)).path
    with client.websocket_connect(path) as websocket:
        websocket.send_json({"event": "start", "stream_id": "stream-routing-test"})
        assert websocket.receive_json() == {"event": "media", "media": {"payload": "test-greeting"}}
        websocket.send_json({"event": "stop"})


def test_encoded_unknown_call_id_is_still_refused(client):
    path = urlsplit(calls.call_service.build_media_stream_url("v2:unknown/call==")).path
    with client.websocket_connect(path) as websocket:
        with pytest.raises(WebSocketDisconnect) as error:
            websocket.receive_json()
        assert error.value.code == 1008


@pytest.mark.parametrize("attach_during_selection", [False, True])
def test_late_prewarm_does_not_replace_the_agent_serving_a_live_stream(mock_db, monkeypatch, attach_during_selection):
    async def classic(*args):
        if attach_during_selection:
            calls.active_sessions[call_id] = live_agent
        return "classic"

    async def prewarm(agent):
        pass

    monkeypatch.setattr(calls, "choose_voice_engine", classic)
    monkeypatch.setattr(AIPhoneAgent, "prewarm_greeting", prewarm)
    call_id = "late-warm"
    live_agent = AIPhoneAgent(call_id, calls.ai_service, SmartFlowService(mock_db))
    if not attach_during_selection:
        calls.active_sessions[call_id] = live_agent
    try:
        asyncio.run(calls._prewarm_ai_session(call_id, {"user_id": "guest"}, SmartFlowService(mock_db), is_outbound=True))
        assert calls.active_sessions[call_id] is live_agent
    finally:
        calls.active_sessions.pop(call_id, None)


def test_a_stalled_session_configuration_times_out_and_closes_the_provider_socket(mock_db, monkeypatch):
    from unittest.mock import AsyncMock
    from app.services import realtime_receptionist as realtime

    socket = AsyncMock()
    agent = realtime.RealtimeReceptionist("startup-timeout", calls.ai_service, SmartFlowService(mock_db))
    agent.user_id = "guest"
    monkeypatch.setattr(agent, "_open_socket", AsyncMock(return_value=socket))
    monkeypatch.setattr(realtime, "SESSION_STARTUP_SECONDS", 0.01)

    async def stalled():
        await asyncio.Event().wait()

    monkeypatch.setattr(agent, "_get_call_settings", stalled)
    async def connect_twice():
        return await asyncio.gather(agent.connect(), agent.connect())

    assert asyncio.run(connect_twice()) == [False, False]
    agent._open_socket.assert_awaited_once()
    socket.close.assert_awaited_once()
    assert agent.openai is None


def test_encoded_call_actions_and_transcript_remain_scoped_to_the_call_organization(client, mock_db, monkeypatch):
    from urllib.parse import quote
    from app.services.call_service import CallService
    from app.tests.test_ai_call_scheduling import _owner_with_org

    headers, owner_id = _owner_with_org(client, mock_db, "encoded-owner@example.com")
    other_headers, _ = _owner_with_org(client, mock_db, "encoded-other@example.com")
    call_id = "v3:owner/call+=="
    path_id = quote(call_id, safe="")
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": call_id, "user_id": owner_id, "speaker_segments": [{"speaker": "ai", "text": "Hello"}]}))
    hangups = []

    async def hangup(self, sid):
        hangups.append(sid)
        return True

    monkeypatch.setattr(CallService, "hangup_call", hangup)
    result = client.post(f"/api/v1/calls/{path_id}/action", headers=headers, json={"action": "cancel"})
    assert result.status_code == 200, result.text
    assert hangups == [call_id]
    transcript = client.get(f"/api/v1/calls/{path_id}/transcript", headers=headers)
    assert transcript.status_code == 200 and transcript.json()["data"]["transcript_available"] is True
    assert client.post(f"/api/v1/calls/{path_id}/action", headers=other_headers, json={"action": "cancel"}).status_code == 403
    assert client.get(f"/api/v1/calls/{path_id}/transcript", headers=other_headers).status_code == 403
    assert client.post("/api/v1/calls/v3:unknown%2Fcall/action", headers=headers, json={"action": "cancel"}).status_code == 404
    assert hangups == [call_id]
    asyncio.run(mock_db.call_logs.insert_one({"twilio_call_sid": "v3:unassigned/call", "user_id": "guest"}))
    assert client.get("/api/v1/calls/v3:unassigned%2Fcall/transcript", headers=headers).status_code == 403
