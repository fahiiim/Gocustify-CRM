"""Regressions for language drift and Telnyx's Bangladesh sender rejection."""
import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
import telnyx
from telnyx.resources.messages import MessagesResource

from app.core.config import settings, Settings
from app.core.exceptions import AppException
from app.services import realtime_receptionist as realtime
from app.services import call_language_policy as policy
from app.services.call_service import CallService
from app.services.gocustify_ai_service import GoCustifyAIService
from app.services.smartflow.ai_call_settings_service import AICallSettingsService
from app.services.smartflow_service import SmartFlowService
from app.tests.test_realtime_receptionist import FakeOpenAI

# Capture before the autouse fixture replaces SDK sends with its default stub.
# These tests use the real serializer against an explicitly offline transport.
_REAL_SMS_SEND = MessagesResource.send


def agent(db):
    voice = realtime.RealtimeReceptionist('language-regression', GoCustifyAIService(), SmartFlowService(db))
    voice.user_id = 'guest'
    voice.call_settings = AICallSettingsService.merge_settings({'language_menu_enabled': False})
    voice.openai = FakeOpenAI()
    return voice


@pytest.mark.parametrize('language,text', [('en', 'I need to change my appointment'), ('es', 'Necesito cambiar mi cita para mañana')])
def test_first_clear_language_is_locked_and_later_foreign_words_do_not_switch_it(mock_db, monkeypatch, language, text):
    voice = agent(mock_db)
    detect = AsyncMock(return_value={'language': language, 'requested_language': None})
    monkeypatch.setattr(realtime, 'classify_caller_language', detect)
    async def run():
        await voice._respond_to_caller(text)
        await voice._on_response_done({'status': 'completed'})
        await voice._respond_to_caller('The clinic name is Bonjour Dental, thank you')
    asyncio.run(run())
    assert voice.language == language and voice.language_locked
    detect.assert_awaited_once_with(text)
    responses = voice.openai.of_type('response.create')
    assert responses and all(policy.LANGUAGE_NAMES[language] in r['response']['instructions'] for r in responses)


def test_ambiguous_or_failed_language_detection_stays_english(mock_db, monkeypatch):
    voice = agent(mock_db)
    monkeypatch.setattr(realtime, 'classify_caller_language', AsyncMock(return_value={'language': None, 'requested_language': None}))
    asyncio.run(voice._respond_to_caller('Please help me with this'))
    assert voice.language == 'en' and voice.language_locked
    assert 'Speak only English' in voice.openai.of_type('response.create')[-1]['response']['instructions']


def test_response_retains_business_policy_without_reloading_it_from_the_database(mock_db, monkeypatch):
    voice = agent(mock_db)
    asyncio.run(voice.session_config(voice.call_settings))
    rebuild = AsyncMock(side_effect=AssertionError('A response must reuse the configured session instructions'))
    monkeypatch.setattr(voice, 'build_instructions', rebuild)
    asyncio.run(voice._request_response({'type': 'response.create', 'response': {'instructions': 'Ask the caller to repeat.'}}))
    instructions = voice.openai.of_type('response.create')[-1]['response']['instructions']
    assert 'virtual receptionist' in instructions and 'Speak only English' in instructions
    assert instructions.endswith('Ask the caller to repeat.')
    rebuild.assert_not_awaited()


def test_short_greeting_does_not_guess_spanish_and_vad_cannot_reply_before_detection(mock_db, monkeypatch):
    voice = agent(mock_db)
    detect = AsyncMock()
    monkeypatch.setattr(realtime, 'classify_caller_language', detect)
    asyncio.run(voice._respond_to_caller('Hello'))
    assert voice.language == 'en' and not voice.language_locked
    detect.assert_not_awaited()
    assert realtime.audio_session_config('alloy')['input']['turn_detection']['create_response'] is False


def test_duplicate_transcription_only_triggers_one_response_after_language_selection(mock_db, monkeypatch):
    voice = agent(mock_db)
    monkeypatch.setattr(realtime, 'classify_caller_language', AsyncMock(return_value={'language': 'en', 'requested_language': None}))
    event = {'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'turn-1', 'transcript': 'I want to book an appointment'}
    async def run():
        await voice._handle_event(event)
        await voice._handle_event(event)
        await asyncio.gather(*list(voice._tasks))
    asyncio.run(run())
    assert len(voice.openai.of_type('response.create')) == 1
    assert voice.language == 'en'


def test_model_cannot_claim_the_caller_requested_spanish_without_transcript_evidence(mock_db, monkeypatch):
    voice = agent(mock_db)
    voice.language_locked = True
    voice.transcript_log.append({'speaker': 'customer', 'text': 'I have a Spanish surname but speak English'})
    detect = AsyncMock(return_value={'language': 'en', 'requested_language': None})
    monkeypatch.setattr(realtime, 'classify_caller_language', detect)
    result = asyncio.run(voice._tool_set_call_language('es', True))
    assert 'error' in result and voice.language == 'en'
    voice.transcript_log.append({'speaker': 'customer', 'text': 'Please speak Spanish'})
    detect.return_value = {'language': 'en', 'requested_language': 'es'}
    result = asyncio.run(voice._tool_set_call_language('es', True))
    assert result['language'] == 'es' and voice.language_locked


def test_keypad_choice_during_detection_wins_over_the_pending_result(mock_db, monkeypatch):
    voice = agent(mock_db)
    voice.call_settings = AICallSettingsService.merge_settings({
        'language_menu_enabled': True, 'language_menu': [{'digit': '2', 'language': 'es'}]})
    async def detect(text):
        assert voice.set_language_from_digit('2')
        return {'language': 'en', 'requested_language': None}
    monkeypatch.setattr(realtime, 'classify_caller_language', detect)
    asyncio.run(voice._respond_to_caller('I need an appointment'))
    assert voice.language == 'es' and voice.language_locked
    assert 'Speak only Spanish' in voice.openai.of_type('response.create')[-1]['response']['instructions']


def test_a_normal_reply_cannot_overtake_an_emergency_during_language_detection(mock_db, monkeypatch):
    voice = agent(mock_db)
    async def detect(text):
        voice.emergency_escalated = True
        return {'language': 'en', 'requested_language': None}
    monkeypatch.setattr(realtime, 'classify_caller_language', detect)
    asyncio.run(voice._respond_to_caller('I need help with an appointment'))
    assert voice.openai.of_type('response.create') == []


@pytest.mark.parametrize('event', [
    {'type': 'conversation.item.input_audio_transcription.completed', 'transcript': '', 'item_id': 'empty'},
    {'type': 'conversation.item.input_audio_transcription.failed', 'item_id': 'failed'},
])
def test_missing_transcript_asks_to_repeat_in_english_instead_of_staying_silent(mock_db, event):
    voice = agent(mock_db)
    asyncio.run(voice._handle_event(event))
    instructions = voice.openai.of_type('response.create')[-1]['response']['instructions']
    assert 'Speak only English' in instructions and 'ask the caller to repeat' in instructions
    assert voice.language == 'en' and not voice.language_locked


@pytest.mark.parametrize('body,expected', [
    ({'language': 'es', 'requested_language': None, 'confidence': .99}, 'es'),
    ({'language': 'es', 'confidence': .4}, None),
    ({'language': 'es', 'confidence': 3}, None),
    ({'language': 'made-up', 'confidence': 1}, None),
])
def test_language_classifier_uses_bounded_structured_provider_results(monkeypatch, body, expected):
    from openai import AsyncOpenAI
    from app.services import gocustify_ai_service
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', 'offline-key')
    calls = []
    def provider(request):
        calls.append(request)
        assert json.loads(request.content)['response_format'] == {'type': 'json_object'}
        return httpx.Response(200, json={'id': 'classification', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': json.dumps(body)}, 'finish_reason': 'stop'}]})
    async def run():
        async with AsyncOpenAI(api_key='offline-key', http_client=httpx.AsyncClient(transport=httpx.MockTransport(provider))) as client:
            monkeypatch.setattr(gocustify_ai_service, '_get_async_openai_client', lambda: client)
            return await policy.classify_caller_language('Necesito cambiar una cita')
    assert asyncio.run(run())['language'] == expected
    assert len(calls) == 1


def sms_client(monkeypatch, provider):
    monkeypatch.setattr(MessagesResource, 'send', _REAL_SMS_SEND)
    monkeypatch.setattr(settings, 'TELNYX_API_KEY', 'offline-key')
    monkeypatch.setattr(settings, 'TELNYX_PHONE_NUMBER', '+12025550111')
    monkeypatch.setattr(settings, 'TELNYX_MESSAGING_PROFILE_ID', 'profile-1')
    sdk = telnyx.Client(api_key='offline-key', max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(provider)))
    service = CallService()
    monkeypatch.setattr(service, '_client', lambda: sdk)
    return service, sdk


@pytest.mark.parametrize('to_number,expected', [('+8801700000000', 'ApprovedID'), ('+12025550112', '+12025550111')])
def test_approved_sender_is_used_for_bangladesh_but_us_keeps_the_business_number(monkeypatch, to_number, expected):
    monkeypatch.setattr(settings, 'TELNYX_ALPHANUMERIC_SENDER_ID', 'ApprovedID')
    sent = []
    def provider(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'data': {'id': 'sms-1'}})
    service, sdk = sms_client(monkeypatch, provider)
    try:
        asyncio.run(service.send_sms(to_number=to_number, message='Your call summary'))
        assert sent[0]['from'] == expected and sent[0]['messaging_profile_id'] == 'profile-1'
    finally:
        sdk.close()


def test_sender_configuration_is_validated_and_40306_is_actionable_without_raw_diagnostics(monkeypatch):
    with pytest.raises(ValueError):
        Settings(_env_file=None, TELNYX_ALPHANUMERIC_SENDER_ID='123456')
    monkeypatch.setattr(settings, 'TELNYX_ALPHANUMERIC_SENDER_ID', None)
    def provider(request):
        return httpx.Response(409, json={'errors': [{'code': '40306', 'title': 'Alpha sender not configured', 'detail': 'private-provider-detail'}]})
    service, sdk = sms_client(monkeypatch, provider)
    try:
        with pytest.raises(AppException) as error:
            asyncio.run(service.send_sms(to_number='+8801700000000', message='Call summary'))
        assert error.value.code == 'TELNYX_SMS_SENDER_NOT_CONFIGURED'
        assert 'Bangladesh' in error.value.message and 'registered' in error.value.message
        assert 'private-provider-detail' not in str(error.value.details)
    finally:
        sdk.close()


def test_business_number_does_not_require_a_duplicate_platform_sender_setting(monkeypatch):
    sent = []
    def provider(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'data': {'id': 'business-sms'}})
    service, sdk = sms_client(monkeypatch, provider)
    monkeypatch.setattr(settings, 'TELNYX_PHONE_NUMBER', None)
    try:
        asyncio.run(service.send_sms(to_number='+12025550112', from_number='+12025550199', message='Call summary'))
        assert sent[0]['from'] == '+12025550199'
    finally:
        sdk.close()


def test_summary_sms_rejection_stays_failed_then_retries_with_the_approved_sender(mock_db, monkeypatch):
    from app.tests.test_voice_failure_and_summary_sms import _summary_call
    from app.tests.test_call_summary_notifications import _fake_email
    voice, call = _summary_call(mock_db, phone_number='+8801700000000')
    _fake_email(monkeypatch)
    monkeypatch.setattr(settings, 'TELNYX_ALPHANUMERIC_SENDER_ID', None)
    sent = []
    def provider(request):
        payload = json.loads(request.content)
        sent.append(payload)
        if payload['from'] != 'ApprovedID':
            return httpx.Response(409, json={'errors': [{'code': '40306', 'detail': 'private-diagnostics'}]})
        return httpx.Response(200, json={'data': {'id': 'accepted-summary'}})
    _, sdk = sms_client(monkeypatch, provider)
    monkeypatch.setattr(CallService, '_client', lambda self: sdk)
    summary = {'purpose': 'Discussed rescheduling an appointment.', 'status': 'generated'}
    try:
        asyncio.run(voice._notify_summary(summary, call))
        failed = asyncio.run(mock_db.call_logs.find_one({'_id': call['_id']}))
        assert failed['summary_sms_status'] == 'failed' and not failed.get('followup_sms_sent')
        assert 'registered' in failed['summary_sms_error'] and 'private-diagnostics' not in failed['summary_sms_error']
        monkeypatch.setattr(settings, 'TELNYX_ALPHANUMERIC_SENDER_ID', 'ApprovedID')
        asyncio.run(voice._notify_summary(summary, call))
        retried = asyncio.run(mock_db.call_logs.find_one({'_id': call['_id']}))
        assert retried['summary_sms_status'] == 'sent' and len(sent) == 2
        assert sent[-1]['from'] == 'ApprovedID' and 'rescheduling' in sent[-1]['text']
    finally:
        sdk.close()
