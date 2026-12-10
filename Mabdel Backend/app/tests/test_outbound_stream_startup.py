"""Connected-event races must not disconnect an otherwise healthy AI call."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from app.api.v1.endpoints import calls
from app.schemas.call import TelnyxWebhookPayload
from app.services.call_service import CallService
from app.services.smartflow_service import SmartFlowService
from app.utils.helpers import utc_now


def test_answer_timestamp_includes_time_spent_initializing_the_audio_stream(mock_db, monkeypatch):
    service = SmartFlowService(mock_db)
    monkeypatch.setattr(service, 'update_call_log_from_provider_callback', AsyncMock())
    monkeypatch.setattr(calls, '_prewarm_ai_session', AsyncMock())
    answered_at = utc_now()
    clock = [answered_at]
    monkeypatch.setattr(calls, 'utc_now', lambda: clock[0])
    async def start(*args, **kwargs):
        clock[0] += timedelta(seconds=4)
        return True
    monkeypatch.setattr(CallService, 'start_streaming', AsyncMock(side_effect=start))
    async def run():
        await mock_db.call_logs.insert_one({'twilio_call_sid': 'answer-clock', 'user_id': 'guest', 'call_type': 'outbound', 'ai_ready': True})
        await calls._handle_call_status(service, 'answer-clock', 'call.answered', TelnyxWebhookPayload(call_control_id='answer-clock'))
        saved = await mock_db.call_logs.find_one({'twilio_call_sid': 'answer-clock'})
        assert saved['answered_at'].replace(tzinfo=None) == answered_at.replace(tzinfo=None, microsecond=(answered_at.microsecond // 1000) * 1000)
    asyncio.run(run())


def test_overlapping_answered_and_bridged_events_start_one_stream_and_do_not_hang_up(mock_db, monkeypatch):
    service = SmartFlowService(mock_db)
    monkeypatch.setattr(service, 'update_call_log_from_provider_callback', AsyncMock())
    monkeypatch.setattr(calls, '_prewarm_ai_session', AsyncMock())
    hangup = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, 'hangup_call', hangup)

    async def run():
        await mock_db.call_logs.insert_one({'twilio_call_sid': 'concurrent-stream', 'user_id': 'guest', 'call_type': 'outbound', 'ai_ready': True})
        started, release = asyncio.Event(), asyncio.Event()
        attempts = []
        async def start(call_id, **kwargs):
            attempts.append(call_id)
            if len(attempts) == 1:
                started.set()
                await release.wait()
                return True
            return False  # The provider rejects a duplicate streaming_start.
        monkeypatch.setattr(CallService, 'start_streaming', AsyncMock(side_effect=start))
        payload = TelnyxWebhookPayload(call_control_id='concurrent-stream')
        answered = asyncio.create_task(calls._handle_call_status(service, 'concurrent-stream', 'call.answered', payload))
        await asyncio.wait_for(started.wait(), 1)
        bridged = asyncio.create_task(calls._handle_call_status(service, 'concurrent-stream', 'call.bridged', payload))
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        await asyncio.gather(answered, bridged)
        assert attempts == ['concurrent-stream']
        hangup.assert_not_awaited()
        saved = await mock_db.call_logs.find_one({'twilio_call_sid': 'concurrent-stream'})
        assert saved['ai_stream_started'] is True and not saved.get('ai_audio_error')
    asyncio.run(run())


def test_duplicate_answered_event_after_success_does_not_start_another_stream(mock_db, monkeypatch):
    service = SmartFlowService(mock_db)
    monkeypatch.setattr(service, 'update_call_log_from_provider_callback', AsyncMock())
    monkeypatch.setattr(calls, '_prewarm_ai_session', AsyncMock())
    stream = AsyncMock(return_value=True)
    monkeypatch.setattr(CallService, 'start_streaming', stream)
    async def run():
        await mock_db.call_logs.insert_one({'twilio_call_sid': 'retried-answer', 'user_id': 'guest', 'call_type': 'outbound', 'ai_ready': True})
        payload = TelnyxWebhookPayload(call_control_id='retried-answer')
        for _ in range(2):
            await calls._handle_call_status(service, 'retried-answer', 'call.answered', payload)
    asyncio.run(run())
    stream.assert_awaited_once()


def test_noise_suppression_exception_does_not_turn_a_successful_stream_into_a_failed_call(monkeypatch):
    service = CallService()
    sdk_start = Mock(return_value={})
    monkeypatch.setattr(service, '_client', lambda: SimpleNamespace(calls=SimpleNamespace(actions=SimpleNamespace(start_streaming=sdk_start))))
    monkeypatch.setattr(service, 'start_recording', AsyncMock(return_value=True))
    monkeypatch.setattr(service, 'start_noise_suppression', AsyncMock(side_effect=RuntimeError('optional audio enhancement unavailable')))
    assert asyncio.run(service.start_streaming('optional-noise', websocket_url='wss://voice.example.test/stream')) is True
    sdk_start.assert_called_once()


def test_recording_exception_does_not_turn_a_successful_stream_into_a_failed_call(monkeypatch):
    service = CallService()
    sdk_start = Mock(return_value={})
    monkeypatch.setattr(service, '_client', lambda: SimpleNamespace(calls=SimpleNamespace(actions=SimpleNamespace(start_streaming=sdk_start))))
    monkeypatch.setattr(service, 'start_recording', AsyncMock(side_effect=RuntimeError('optional recording unavailable')))
    monkeypatch.setattr(service, 'start_noise_suppression', AsyncMock(return_value=True))
    assert asyncio.run(service.start_streaming('optional-recording', websocket_url='wss://voice.example.test/stream')) is True
    sdk_start.assert_called_once()
