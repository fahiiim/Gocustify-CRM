"""Billing and voice failures must be detected before a paid phone call is placed."""
import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncOpenAI
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from app.core.config import settings
from app.core.exceptions import AppException
from app.services import gocustify_ai_service, realtime_receptionist, voice_readiness
from app.services.call_service import CallService
from app.services.smartflow.ai_call_settings_service import AICallSettingsService
from app.services.smartflow_service import SmartFlowService
from app.tests.test_ai_call_scheduling import _owner_with_org
from app.services.voice_readiness import assert_ai_voice_available as real_probe


class ProbeSocket:
    def __init__(self, events=(), failure=None):
        self.events = iter(events)
        self.failure = failure
        self.closed = False
        self.sent = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))
        if self.failure:
            raise self.failure

    async def recv(self):
        return json.dumps(next(self.events))

    async def close(self):
        self.closed = True


def configure(monkeypatch, engine='realtime'):
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', 'offline-key')
    monkeypatch.setattr(AICallSettingsService, '_resolve_organization_id', AsyncMock(return_value='probe-org'))
    monkeypatch.setattr(AICallSettingsService, 'get_settings_for_organization', AsyncMock(return_value={
        'voice_engine': engine, 'voice_id': 'female_warm'}))


def test_missing_key_is_rejected_without_opening_a_provider_connection(mock_db, monkeypatch):
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', None)
    connect = AsyncMock()
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', connect)
    with pytest.raises(AppException) as error:
        asyncio.run(real_probe(mock_db, 'probe-user'))
    assert error.value.code == 'AI_NOT_CONFIGURED'
    connect.assert_not_awaited()


def test_unresponsive_realtime_handshake_is_bounded_and_its_socket_is_closed(mock_db, monkeypatch):
    configure(monkeypatch)
    socket = ProbeSocket()
    async def stalled():
        await asyncio.Future()
    socket.recv = stalled
    monkeypatch.setattr(realtime_receptionist, 'SESSION_HANDSHAKE_SECONDS', .01)
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', AsyncMock(return_value=socket))
    with pytest.raises(AppException) as error:
        asyncio.run(real_probe(mock_db, 'probe-user'))
    assert error.value.code == 'AI_PROVIDER_UNAVAILABLE' and socket.closed


def test_realtime_credit_exhaustion_from_the_production_close_reason_is_actionable(mock_db, monkeypatch):
    configure(monkeypatch)
    close = Close(1013, 'insufficient_quota.credit_balance_exhausted')
    socket = ProbeSocket(failure=ConnectionClosedError(close, close, True))
    connect = AsyncMock(return_value=socket)
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', connect)
    with pytest.raises(AppException) as error:
        asyncio.run(real_probe(mock_db, 'probe-user'))
    assert error.value.code == 'AI_CREDITS_EXHAUSTED'
    assert 'add API credits' in error.value.message and socket.closed
    connect.assert_awaited_once()


@pytest.mark.parametrize('failure,code', [
    ({'code': 'credit_balance_exhausted', 'type': 'insufficient_quota'}, 'AI_CREDITS_EXHAUSTED'),
    ({'code': 'invalid_api_key'}, 'AI_ACCESS_DENIED'),
])
def test_realtime_handshake_error_blocks_voice_without_retrying(mock_db, monkeypatch, failure, code):
    configure(monkeypatch)
    socket = ProbeSocket([{'type': 'error', 'error': failure}])
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', AsyncMock(return_value=socket))
    with pytest.raises(AppException) as error:
        asyncio.run(real_probe(mock_db, 'probe-user'))
    assert error.value.code == code and socket.closed


@pytest.mark.parametrize('last_event,code', [
    ({'type': 'response.done', 'response': {'status': 'failed', 'status_details': {
        'error': {'code': 'insufficient_quota'}}}}, 'AI_QUOTA_EXCEEDED'),
    ({'type': 'response.done', 'response': {'status': 'completed'}}, 'AI_VOICE_UNAVAILABLE'),
])
def test_open_connection_is_not_enough_without_successful_voice_generation(mock_db, monkeypatch, last_event, code):
    configure(monkeypatch)
    socket = ProbeSocket([{'type': 'session.updated'}, last_event])
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', AsyncMock(return_value=socket))
    with pytest.raises(AppException) as error:
        asyncio.run(real_probe(mock_db, 'probe-user'))
    assert error.value.code == code and socket.closed


def test_successful_realtime_voice_probe_closes_its_socket_and_sends_no_caller_data(mock_db, monkeypatch):
    configure(monkeypatch)
    socket = ProbeSocket([{'type': 'session.updated'}, {'type': 'response.output_audio.delta', 'delta': 'AA=='}])
    monkeypatch.setattr(realtime_receptionist, 'open_openai_socket', AsyncMock(return_value=socket))
    asyncio.run(real_probe(mock_db, 'probe-user'))
    assert socket.closed
    assert socket.sent[-1]['type'] == 'response.create'
    assert socket.sent[0]['session']['instructions'] == 'Say Hello in English.'


@pytest.mark.parametrize('status,expected', [(200, None), (429, 'AI_CREDITS_EXHAUSTED')])
def test_classic_probe_uses_the_real_speech_sdk_and_does_not_retry_billing_failures(mock_db, monkeypatch, status, expected):
    configure(monkeypatch, 'classic')
    requests = []
    def provider(request):
        requests.append(request)
        if status == 429:
            return httpx.Response(429, json={'error': {'type': 'insufficient_quota', 'code': 'credit_balance_exhausted'}})
        return httpx.Response(200, content=b'\0\0' * 256, headers={'Content-Type': 'audio/pcm'})
    async def run():
        async with AsyncOpenAI(api_key='offline-key', http_client=httpx.AsyncClient(transport=httpx.MockTransport(provider))) as sdk:
            monkeypatch.setattr(gocustify_ai_service, '_get_async_openai_client', lambda: sdk)
            await real_probe(mock_db, 'probe-user')
    if expected:
        with pytest.raises(AppException) as error:
            asyncio.run(run())
        assert error.value.code == expected
    else:
        asyncio.run(run())
    assert len(requests) == 1 and json.loads(requests[0].content)['input'] == 'Hello.'


def test_outbound_api_rejects_exhausted_credits_before_dialing_or_creating_a_call_log(client, mock_db, monkeypatch):
    headers, owner = _owner_with_org(client, mock_db, 'no-call-on-quota@example.com')
    probe = AsyncMock(side_effect=AppException(503, 'AI_CREDITS_EXHAUSTED', 'OpenAI API credits are exhausted. Add API credits.'))
    monkeypatch.setattr(voice_readiness, 'assert_ai_voice_available', probe)
    dial = AsyncMock()
    monkeypatch.setattr(CallService, 'initiate_outbound_call', dial)
    response = client.post('/api/v1/smartflow/calls/outbound', headers=headers,
        json={'phone_number': '+12025550123', 'ai_ready': True})
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'AI_CREDITS_EXHAUSTED'
    dial.assert_not_awaited()
    assert asyncio.run(mock_db.call_logs.count_documents({'user_id': owner})) == 0


def test_human_only_outbound_call_does_not_require_openai_voice(client, mock_db, monkeypatch):
    headers, _ = _owner_with_org(client, mock_db, 'human-call-without-ai@example.com')
    probe = AsyncMock(side_effect=AssertionError('A human-only call must not probe OpenAI'))
    monkeypatch.setattr(voice_readiness, 'assert_ai_voice_available', probe)
    dial = AsyncMock(return_value={'sid': 'human-only-call', 'status': 'queued', 'to': '+12025550123', 'from': '+12025550199'})
    monkeypatch.setattr(CallService, 'initiate_outbound_call', dial)
    response = client.post('/api/v1/smartflow/calls/outbound', headers=headers,
        json={'phone_number': '+12025550123', 'ai_ready': False})
    assert response.status_code == 201
    probe.assert_not_awaited()
    dial.assert_awaited_once()


def test_call_history_labels_ai_failure_even_when_the_carrier_call_completed(client, mock_db):
    headers, owner = _owner_with_org(client, mock_db, 'visible-voice-error@example.com')
    service = SmartFlowService(mock_db)
    created = asyncio.run(service.create_call_log(owner, {'phone_number': '+12025550123', 'call_type': 'outbound', 'ai_ready': True}))
    from bson import ObjectId
    asyncio.run(mock_db.call_logs.update_one({'_id': ObjectId(created['id'])}, {'$set': {
        'status': 'completed', 'duration': 5, 'ai_audio_error': 'AI_CREDITS_EXHAUSTED: OpenAI API credits are exhausted.'}}))
    response = client.get('/api/v1/smartflow/calls/'+created['id'], headers=headers)
    call = response.json()['data']
    assert call['status_label'] == 'AI audio failed' and call['status_tone'] == 'danger'
    assert 'AI_CREDITS_EXHAUSTED' in call['ai_audio_error']
