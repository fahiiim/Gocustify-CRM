import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId

from app.core.config import settings
from app.core.crypto import encrypt_value
from app.core.exceptions import AppException
from app.services.birthday_service import send_due_birthdays
from app.services.email_service import EmailService
from app.services.call_service import CallService
from app.services.social_posts_service import SocialPostsService
from app.services.social_comments_service import SocialCommentsService
from app.services.voice_note_service import VoiceNoteService, encode_mp3
from app.tests.test_ai_call_settings import _owner_with_org
from app.utils.helpers import utc_now


def owner(db, email="completion@example.test"):
    return str(asyncio.run(db.users.insert_one({"email": email, "role": "owner", "organization_id": email})).inserted_id)


def test_normal_facebook_connection_is_usable_for_publishing(mock_db, monkeypatch):
    uid = owner(mock_db)
    asyncio.run(mock_db.social_integrations.insert_one({"user_id": uid, "platform": "facebook_messenger", "status": "connected", "access_token_encrypted": encrypt_value("offline-token")}))
    service = SocialPostsService(mock_db)
    publish = AsyncMock(return_value="post-123")
    monkeypatch.setattr(service, "_post_to_facebook", publish)
    result = asyncio.run(service.create_post(uid, {"content": "Hello", "platforms": ["facebook"]}))
    assert result["results"][0]["status"] == "published"
    publish.assert_awaited_once()


def test_facebook_photo_is_a_published_photo_with_its_caption(mock_db, monkeypatch):
    import json
    original = httpx.AsyncClient
    def provider(request):
        assert request.url.path.endswith('/PAGE1/photos')
        assert request.headers['authorization'] == 'Bearer offline-token'
        assert json.loads(request.content) == {'caption': 'Our latest photo', 'url': 'https://example.com/photo.jpg', 'published': True}
        return httpx.Response(200, json={'id': 'photo1', 'post_id': 'post1'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    result = asyncio.run(SocialPostsService(mock_db)._post_to_facebook({'external_account_id': 'PAGE1'}, 'offline-token', 'Our latest photo', 'https://example.com/photo.jpg'))
    assert result == 'post1'


def test_instagram_publishing_uses_the_instagram_login_host(mock_db, monkeypatch):
    import json
    requests = []
    original = httpx.AsyncClient
    def provider(request):
        requests.append(request)
        assert request.url.host == "graph.instagram.com"
        if request.url.path.endswith("/media"):
            assert json.loads(request.content)["image_url"] == "https://example.com/photo.jpg"
            return httpx.Response(200, json={"id": "container"})
        return httpx.Response(200, json={"id": "published"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    result = asyncio.run(SocialPostsService(mock_db)._post_to_instagram({"external_account_id": "IG1"}, "offline-token", "Hello", "https://example.com/photo.jpg"))
    assert result == "published" and len(requests) == 2
    with pytest.raises(AppException, match="Add an image"):
        asyncio.run(SocialPostsService(mock_db)._post_to_instagram({"external_account_id": "IG1"}, "offline-token", "Hello", None))


def test_profile_birthdays_send_both_channels_once_even_if_runs_overlap(mock_db, monkeypatch):
    birthday = utc_now().date().replace(year=1990).isoformat()
    asyncio.run(mock_db.users.insert_one({"email": "birthday@example.test", "phone": "+15551234567", "role": "owner", "date_of_birth": birthday}))
    email, sms = AsyncMock(), AsyncMock(return_value={"id": "sms-1"})
    monkeypatch.setattr(EmailService, "send", email)
    monkeypatch.setattr(CallService, "send_sms", sms)
    async def run():
        await asyncio.gather(send_due_birthdays(mock_db), send_due_birthdays(mock_db))
        assert await send_due_birthdays(mock_db) == 0
    asyncio.run(run())
    email.assert_awaited_once(); sms.assert_awaited_once()


def test_birthday_email_failure_does_not_lose_sms_or_resend_it_on_retry(mock_db, monkeypatch):
    asyncio.run(mock_db.users.insert_one({"email": "retry@example.test", "phone": "+15551234567", "role": "owner", "date_of_birth": utc_now().date().replace(year=1990).isoformat()}))
    email, sms = AsyncMock(side_effect=RuntimeError("offline email rejection")), AsyncMock(return_value={"id": "sms"})
    monkeypatch.setattr(EmailService, "send", email); monkeypatch.setattr(CallService, "send_sms", sms)
    asyncio.run(send_due_birthdays(mock_db))
    email.side_effect = None
    asyncio.run(send_due_birthdays(mock_db))
    assert email.await_count == 2 and sms.await_count == 1


def test_birthday_settings_validate_templates_and_scope_to_the_business(client, mock_db):
    headers, org = _owner_with_org(client, mock_db, "birthday-settings@example.com")
    asyncio.run(mock_db.organizations.insert_one({"organization_id": org, "business_name": "Birthday test business"}))
    response = client.patch("/api/v1/smartflow/settings/birthdays", headers=headers,
        json={"sms_enabled": False, "message": "Hi {name}, happy birthday from {business}!"})
    assert response.status_code == 200
    assert response.json()["data"]["sms_enabled"] is False
    assert client.patch("/api/v1/smartflow/settings/birthdays", headers=headers, json={"message": "{business.__class__}"}).status_code == 422


def test_customer_birthday_uses_business_sender_and_independent_sms_receipt(mock_db, monkeypatch):
    from app.services.birthday_service import deliver_birthday
    from app.services.email_domain import EmailDomainService
    from app.services.smartflow.appointment_notifications import AppointmentNotifier
    uid = owner(mock_db)
    business_owner = asyncio.run(mock_db.users.find_one({"_id": ObjectId(uid)}))
    contact = {"user_id": uid, "name": "Nadia", "email": "customer@example.test", "phone": "+15551111111",
               "date_of_birth": utc_now().date().replace(year=1990).isoformat()}
    asyncio.run(mock_db.contacts.insert_one(contact))
    email, sms = AsyncMock(), AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(EmailDomainService, "resolve_sender", AsyncMock(return_value={"email": "hello@business.example", "name": "Bright Dental"}))
    monkeypatch.setattr(EmailService, "send_business_email", email)
    monkeypatch.setattr(AppointmentNotifier, "_sms_allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(AppointmentNotifier, "_sms_thread", AsyncMock(return_value=("thread1", str(contact['_id']))))
    monkeypatch.setattr(AppointmentNotifier, "create_message", sms)
    async def run():
        args = (mock_db, mock_db.contacts, contact, business_owner, {"business_name": "Bright Dental"})
        await deliver_birthday(*args)
        await deliver_birthday(*args)
    asyncio.run(run())
    email.assert_awaited_once()
    assert email.call_args.kwargs['from_email'] == 'hello@business.example'
    assert 'Bright Dental' in email.call_args.kwargs['text']
    sms.assert_awaited_once()
    assert sms.call_args.args[1]['_await_delivery'] is True


def test_missing_credentials_report_setup_state_and_refuse_oauth(client, mock_db, monkeypatch):
    headers, _ = _owner_with_org(client, mock_db, "provider-readiness@example.com")
    for key in ['OPENAI_API_KEY', 'META_CLIENT_ID', 'META_CLIENT_SECRET', 'INSTAGRAM_APP_ID', 'INSTAGRAM_APP_SECRET', 'THREADS_APP_ID', 'THREADS_APP_SECRET']:
        monkeypatch.setattr(settings, key, None)
    response = client.get('/api/v1/smartflow/integrations/readiness', headers=headers)
    assert response.status_code == 200
    rows = {row['provider']: row for row in response.json()['data']['providers']}
    assert all(rows[key]['credentials_present'] is False for key in ['openai', 'facebook', 'instagram', 'threads'])
    for platform in ['facebook_messenger', 'instagram', 'threads']:
        response = client.get(f'/api/v1/smartflow/integrations/{platform}/oauth/start', headers=headers)
        assert response.status_code == 503 and response.json()['error']['code'] == 'INTEGRATION_NOT_CONFIGURED'


def test_instagram_webhooks_use_the_instagram_app_secret_not_the_facebook_secret(client, monkeypatch):
    import hashlib, hmac
    monkeypatch.setattr(settings, 'ENVIRONMENT', 'production')
    monkeypatch.setattr(settings, 'META_CLIENT_SECRET', 'facebook-test-secret')
    monkeypatch.setattr(settings, 'INSTAGRAM_APP_SECRET', 'instagram-test-secret')
    body = b'{"object":"instagram","entry":[]}'
    def send(secret):
        signature = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return client.post('/api/v1/smartflow/integrations/instagram/webhook', content=body,
                           headers={'content-type': 'application/json', 'X-Hub-Signature-256': signature})
    assert send('instagram-test-secret').status_code == 200
    assert send('facebook-test-secret').status_code == 401
    monkeypatch.setattr(settings, 'INSTAGRAM_APP_SECRET', None)
    assert send('facebook-test-secret').status_code == 401


def test_comment_publishing_requires_review_and_retries_do_not_duplicate(mock_db, monkeypatch):
    uid = owner(mock_db)
    cid = asyncio.run(mock_db.social_comments.insert_one({"user_id": uid, "platform": "instagram", "account_id": "IG1", "external_comment_id": "COMMENT1", "content": "Hello", "status": "draft"})).inserted_id
    asyncio.run(mock_db.social_integrations.insert_one({"user_id": uid, "platform": "instagram", "external_account_id": "IG1", "status": "connected", "access_token_encrypted": encrypt_value("offline-token")}))
    service = SocialCommentsService(mock_db)
    with pytest.raises(AppException, match="Review"):
        asyncio.run(service.publish(uid, str(cid), "Thank you", False))
    requests = []
    original = httpx.AsyncClient
    def provider(request):
        requests.append(request)
        assert request.url.path.endswith("/COMMENT1/replies")
        return httpx.Response(200, json={"id": "reply-1"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    asyncio.run(service.publish(uid, str(cid), "Thank you", True))
    asyncio.run(service.publish(uid, str(cid), "Thank you", True))
    assert len(requests) == 1
    stranger = owner(mock_db, "stranger@example.test")
    with pytest.raises(AppException):
        asyncio.run(service.publish(stranger, str(cid), "Not allowed", True))


def test_comment_routes_are_reachable_and_enforce_setup_review_and_subscription(client, mock_db, monkeypatch):
    headers, uid = _owner_with_org(client, mock_db, 'comment-api@example.com')
    cid = asyncio.run(mock_db.social_comments.insert_one({'user_id': uid, 'platform': 'instagram',
        'account_id': 'IG1', 'external_comment_id': 'COMMENT1', 'content': 'Hello', 'status': 'pending'})).inserted_id
    listed = client.get('/api/v1/smartflow/social-comments', headers=headers)
    assert listed.status_code == 200 and listed.json()['data'][0]['id'] == str(cid)
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', None)
    draft = client.post(f'/api/v1/smartflow/social-comments/{cid}/draft', headers=headers)
    assert draft.status_code == 503 and draft.json()['error']['code'] == 'AI_NOT_CONFIGURED'
    publish = client.post(f'/api/v1/smartflow/social-comments/{cid}/publish', headers=headers, json={'content': 'Thanks'})
    assert publish.status_code == 422 and publish.json()['error']['code'] == 'REVIEW_REQUIRED'
    asyncio.run(mock_db.users.update_one({'_id': ObjectId(uid)}, {'$set': {'subscription_status': 'expired'}}))
    blocked = client.post(f'/api/v1/smartflow/social-comments/{cid}/publish', headers=headers, json={'content': 'Thanks', 'confirmed': True})
    assert blocked.status_code == 402


def test_public_comment_webhook_enters_review_queue_without_an_automatic_dm(mock_db, monkeypatch):
    from unittest.mock import Mock
    from app.services.smartflow.integration_service import IntegrationService
    from app.services.gocustify_ai_service import GoCustifyAIService
    uid = owner(mock_db)
    asyncio.run(mock_db.social_integrations.insert_one({"user_id": uid, "platform": 'instagram', 'external_account_id': 'IG1', 'status': 'connected'}))
    summary = Mock()
    monkeypatch.setattr(GoCustifyAIService, 'summarize_social_message', summary)
    payload = {'object': 'instagram', 'entry': [{'id': 'IG1', 'changes': [{'field': 'comments',
        'value': {'id': 'COMMENT1', 'text': 'What are your hours?', 'from': {'id': 'CUSTOMER1', 'username': 'customer'}}}]}]}
    service = IntegrationService(mock_db)
    asyncio.run(service.handle_meta_webhook('instagram', payload))
    asyncio.run(service.handle_meta_webhook('instagram', payload))
    assert asyncio.run(mock_db.social_comments.count_documents({})) == 1
    assert asyncio.run(mock_db.social_comments.find_one({}))['status'] == 'pending'
    assert asyncio.run(mock_db.messages.count_documents({'direction': 'outbound'})) == 0
    summary.assert_not_called()


def test_snapchat_profile_selection_validates_provider_access_and_business_scope(mock_db, monkeypatch):
    from app.services.snapchat_publishing_service import select_profile
    uid = owner(mock_db)
    other = owner(mock_db, 'snapchat-other@example.test')
    profile_id = '11111111-2222-3333-4444-555555555555'
    asyncio.run(mock_db.social_integrations.insert_one({'user_id': uid, 'platform': 'snapchat', 'status': 'connected',
        'access_token_encrypted': encrypt_value('offline-token'), 'provider_metadata': {}}))
    original = httpx.AsyncClient
    requests = []
    def provider(request):
        requests.append(request)
        assert request.url.path == f'/v1/public_profiles/{profile_id}'
        return httpx.Response(200, json={'request_status': 'SUCCESS', 'public_profiles': [
            {'sub_request_status': 'SUCCESS', 'public_profile': {'id': profile_id, 'display_name': 'Our business'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    with pytest.raises(AppException):
        asyncio.run(select_profile(mock_db, other, profile_id))
    assert not requests
    result = asyncio.run(select_profile(mock_db, uid, profile_id))
    assert result == {'profile_id': profile_id, 'name': 'Our business'}
    row = asyncio.run(mock_db.social_integrations.find_one({'user_id': uid}))
    assert row['provider_metadata']['snapchat_profile_id'] == profile_id


def test_voice_media_link_is_expiring_and_cannot_sign_another_business_upload(mock_db, monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "offline-test-signing-key-with-32-characters")
    uid = owner(mock_db)
    row = {"user_id": uid, "private_url": "https://example.com/private/voice.mp3", "filename": "voice.mp3"}
    asyncio.run(mock_db.voice_note_uploads.insert_one(row))
    service = VoiceNoteService(mock_db)
    url = asyncio.run(service.provider_url(uid, row["private_url"]))
    from jose import jwt
    payload = jwt.decode(url.rsplit("/", 1)[-1], settings.SECRET_KEY, algorithms=[settings.ALGORITHM], audience="voice-media")
    assert payload["exp"] < (utc_now() + timedelta(minutes=11)).timestamp()
    stranger = owner(mock_db, "voice-stranger@example.test")
    with pytest.raises(AppException):
        asyncio.run(service.provider_url(stranger, row["private_url"]))
    with pytest.raises(AppException):
        asyncio.run(service.resolve_token("forged"))


def test_voice_upload_rejects_non_audio_content():
    with pytest.raises(AppException):
        encode_mp3(b"<html>not audio</html>", "audio/webm")


def test_campaign_concurrency_and_organization_isolation(mock_db, monkeypatch):
    from app.services.call_campaign_service import CallCampaignService
    uid = owner(mock_db)
    service = CallCampaignService(mock_db)
    monkeypatch.setattr(service, "resolve_capability", AsyncMock(return_value="ai_allowed"))
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr(settings, "TELNYX_API_KEY", "offline-key")
    campaign = asyncio.run(service.create(uid, {"phones": ["+15551111111", "+15552222222", "+15553333333"], "purpose": "follow_up", "max_concurrent": 2}))
    calls = []
    other = owner(mock_db, "campaign-stranger@example.test")
    async def dial(user_id, payload):
        calls.append(payload)
        await mock_db.call_logs.insert_one({"campaign_item_id": payload["campaign_item_id"], "status": "in_progress"})
        return {"twilio_call_sid": "offline-call"}
    monkeypatch.setattr(service, "create_outbound_call", dial)
    async def run():
        row = await mock_db.call_campaigns.find_one({"_id": ObjectId(campaign["id"])})
        await asyncio.gather(service.dispatch(row), service.dispatch(row))
        assert len(calls) == 2
        await service.dispatch(row)
        assert len(calls) == 2
        await mock_db.call_logs.update_many({}, {"$set": {"status": "completed"}})
        await service.dispatch(row)
        assert len(calls) == 3
        with pytest.raises(AppException):
            await service.cancel(other, campaign["id"])
    asyncio.run(run())


def test_cancelled_campaign_never_starts_another_call(mock_db, monkeypatch):
    from app.services.call_campaign_service import CallCampaignService
    uid = owner(mock_db)
    service = CallCampaignService(mock_db)
    monkeypatch.setattr(service, "resolve_capability", AsyncMock(return_value="ai_allowed"))
    campaign = asyncio.run(service.create(uid, {"phones": ["+15551111111"], "purpose": "follow_up", "max_concurrent": 2}))
    asyncio.run(service.cancel(uid, campaign["id"]))
    assert asyncio.run(mock_db.call_campaign_items.find_one({}))["status"] == "cancelled"


@pytest.mark.parametrize("account_change", [{"status": "blocked"}, {"subscription_status": "expired"}])
def test_campaign_rechecks_account_access_before_dialing(mock_db, monkeypatch, account_change):
    from app.services.call_campaign_service import CallCampaignService
    uid = owner(mock_db)
    service = CallCampaignService(mock_db)
    monkeypatch.setattr(service, "resolve_capability", AsyncMock(return_value="ai_allowed"))
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-key")
    monkeypatch.setattr(settings, "TELNYX_API_KEY", "offline-key")
    dial = AsyncMock()
    monkeypatch.setattr(service, "create_outbound_call", dial)
    campaign = asyncio.run(service.create(uid, {"phones": ["+15551111111"], "purpose": "follow_up", "max_concurrent": 2}))
    asyncio.run(mock_db.users.update_one({"_id": ObjectId(uid)}, {"$set": account_change}))
    row = asyncio.run(mock_db.call_campaigns.find_one({"_id": ObjectId(campaign["id"])}))
    asyncio.run(service.dispatch(row))
    dial.assert_not_awaited()
    assert asyncio.run(mock_db.call_campaign_items.find_one({}))["status"] == "failed"


def test_comment_timeout_requires_review_and_does_not_publish_twice(mock_db, monkeypatch):
    uid = owner(mock_db)
    cid = asyncio.run(mock_db.social_comments.insert_one({"user_id": uid, "platform": "instagram", "account_id": "IG1", "external_comment_id": "COMMENT1", "status": "draft"})).inserted_id
    asyncio.run(mock_db.social_integrations.insert_one({"user_id": uid, "platform": "instagram", "external_account_id": "IG1", "status": "connected", "access_token_encrypted": encrypt_value("offline-token")}))
    calls = []
    original = httpx.AsyncClient
    def provider(request):
        calls.append(request)
        raise httpx.ReadTimeout("Delivery uncertain", request=request)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    service = SocialCommentsService(mock_db)
    for _ in range(2):
        with pytest.raises(AppException):
            asyncio.run(service.publish(uid, str(cid), "Thanks", True))
    assert len(calls) == 1
    assert asyncio.run(mock_db.social_comments.find_one({"_id": cid}))["status"] == "unknown"


def test_scheduled_social_post_is_published_once_without_duplicate_library_entry(mock_db, monkeypatch):
    from app.workers.tasks.social_publish_tasks import publish_due_posts
    uid = owner(mock_db)
    asyncio.run(mock_db.social_integrations.insert_one({"user_id": uid, "platform": "facebook_messenger", "status": "connected", "access_token_encrypted": encrypt_value("offline-token")}))
    publisher = AsyncMock(return_value="published-1")
    monkeypatch.setattr(SocialPostsService, "_post_to_facebook", publisher)
    async def run():
        await SocialPostsService(mock_db).create_post(uid, {"content": "Scheduled", "platforms": ["facebook"], "scheduled_at": utc_now() + timedelta(hours=1)})
        assert publisher.await_count == 0
        await mock_db.social_posts.update_many({}, {"$set": {"scheduled_at": utc_now() - timedelta(minutes=1)}})
        await asyncio.gather(publish_due_posts(mock_db), publish_due_posts(mock_db))
        assert await mock_db.social_posts.count_documents({}) == 1
        assert (await mock_db.social_posts.find_one({}))["results"][0]["status"] == "published"
    asyncio.run(run())
    publisher.assert_awaited_once()


def test_classic_calls_use_the_same_live_tools_as_realtime(mock_db, monkeypatch):
    from app.services.ai_phone_agent import AIPhoneAgent
    from app.services.gocustify_ai_service import GoCustifyAIService
    from app.services.smartflow_service import SmartFlowService
    from app.services.realtime_receptionist import RealtimeReceptionist
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "offline-key")
    turn = AsyncMock(return_value="The hygienist is not available on Tuesday.")
    monkeypatch.setattr(RealtimeReceptionist, "text_turn", turn)
    agent = AIPhoneAgent("classic-tools", GoCustifyAIService(), SmartFlowService(mock_db))
    agent.user_id = owner(mock_db)
    result = asyncio.run(agent._advance_conversation("Book the hygienist on Tuesday"))
    assert "not available" in result
    turn.assert_awaited_once_with("Book the hygienist on Tuesday")
    assert agent._classic_tool_session.captured_requests is agent.captured_requests
    assert agent._classic_tool_session.transcript_log is agent.transcript_log


def test_classic_text_transport_preserves_tool_call_idempotency(mock_db, monkeypatch):
    from app.services.realtime_receptionist import RealtimeReceptionist
    from app.services.smartflow_service import SmartFlowService
    from app.services.gocustify_ai_service import GoCustifyAIService
    agent = RealtimeReceptionist('classic-idempotent', GoCustifyAIService(), SmartFlowService(mock_db))
    agent.user_id = owner(mock_db)
    agent.is_classic_transport = True
    monkeypatch.setattr(agent, 'build_instructions', AsyncMock(return_value='Business instructions'))
    monkeypatch.setattr(agent, '_compose_greeting_text', AsyncMock(return_value='Hello'))
    tool = {'id': 'same-tool-call', 'type': 'function', 'function': {'name': 'take_message', 'arguments': '{"message":"Please call me"}'}}
    replies = iter([{'tool_calls': [tool]}, {'content': 'Saved'}, {'tool_calls': [tool]}, {'content': 'Already saved'}])
    async def chat(*args):
        return next(replies)
    monkeypatch.setattr(agent, '_chat', chat)
    action = AsyncMock(return_value={'saved': True})
    monkeypatch.setattr(agent, '_run_tool_once', action)
    async def run():
        await agent.text_turn('Please call me')
        await agent.text_turn('Did you save it?')
    asyncio.run(run())
    action.assert_awaited_once()


def test_read_only_load_runner_reports_failures_without_printing_tokens():
    import runpy
    measure = runpy.run_path("scripts/load_test.py")["measure"]
    count = 0
    def server(request):
        nonlocal count
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer offline-private-token"
        count += 1
        return httpx.Response(200 if count % 2 else 503)
    result = asyncio.run(measure("https://staging.example.test", ["/health"], 20, 4,
                                ["offline-private-token"], httpx.MockTransport(server)))
    assert result["status_counts"] == {"200": 10, "503": 10}
    assert result["requests"] == 20 and "offline-private-token" not in str(result)


def test_snapchat_story_upload_encrypts_media_and_uses_the_provider_upload_routes(mock_db, monkeypatch, tmp_path):
    import base64
    import json
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding
    from app.services.snapchat_publishing_service import publish_story
    uid = owner(mock_db)
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path))
    folder = tmp_path / "social_posts" / uid
    folder.mkdir(parents=True)
    image = b"\xff\xd8\xffoffline-jpeg"
    (folder / "photo.jpg").write_bytes(image)
    asyncio.run(mock_db.social_media.insert_one({"user_id": uid, "url": "https://example.com/photo.jpg", "filename": "photo.jpg"}))
    calls, credentials = [], {}
    def provider(request):
        calls.append(request)
        if request.url.path.endswith('/media'):
            credentials.update(json.loads(request.content))
            return httpx.Response(200, json={"request_status": "SUCCESS", "media_id": "media1", "add_path": "/us/v1/public_profiles/profile/media/media1/multipart-upload", "finalize_path": "/us/v1/public_profiles/profile/media/media1/multipart-upload"})
        return httpx.Response(200, json={"request_status": "SUCCESS"})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    result = asyncio.run(publish_story(mock_db, {"user_id": uid, "external_account_id": "profile"}, "offline-token", "https://example.com/photo.jpg", "Hello"))
    assert result == 'media1' and len(calls) == 4
    assert json.loads(calls[-1].content)["captions"] == [{"text": "Hello"}]
    assert image not in calls[1].content
    from email.parser import BytesParser
    from email.policy import default
    multipart = BytesParser(policy=default).parsebytes(b"Content-Type: " + calls[1].headers['content-type'].encode() + b"\r\n\r\n" + calls[1].content)
    encrypted = next(part for part in multipart.iter_parts() if part.get_param('name', header='content-disposition') == 'file').get_payload(decode=True)
    decoder = Cipher(algorithms.AES(base64.b64decode(credentials['key'])), modes.CBC(base64.b64decode(credentials['iv']))).decryptor()
    clear = decoder.update(encrypted) + decoder.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    assert unpadder.update(clear) + unpadder.finalize() == image
    assert len(base64.b64decode(credentials['key'])) == 32
    assert len(base64.b64decode(credentials['iv'])) == 16


def test_missing_ai_key_does_not_generate_or_publish_a_comment(mock_db, monkeypatch):
    uid = owner(mock_db)
    cid = asyncio.run(mock_db.social_comments.insert_one({"user_id": uid, "platform": "instagram", "content": "Hello", "status": "pending"})).inserted_id
    monkeypatch.setattr(settings, 'OPENAI_API_KEY', None)
    with pytest.raises(AppException) as error:
        asyncio.run(SocialCommentsService(mock_db).draft(uid, str(cid)))
    assert error.value.code == 'AI_NOT_CONFIGURED'
    assert asyncio.run(mock_db.social_comments.find_one({"_id": cid}))["status"] == 'pending'


def test_threads_oauth_resolves_real_profile_and_stores_long_lived_token(mock_db, monkeypatch):
    from app.services.smartflow.integration_service import IntegrationService
    from app.core.crypto import decrypt_value
    uid = owner(mock_db)
    monkeypatch.setattr(settings, "THREADS_APP_ID", "offline-app")
    monkeypatch.setattr(settings, "THREADS_APP_SECRET", "offline-secret")
    requests = []
    original = httpx.AsyncClient
    def provider(request):
        requests.append(request)
        assert request.url.host == 'graph.threads.com'
        if request.url.path == '/oauth/access_token':
            return httpx.Response(200, json={"access_token": "short-token", "user_id": "PROFILE1"})
        if request.url.path == '/access_token':
            assert request.url.params['grant_type'] == 'th_exchange_token'
            return httpx.Response(200, json={"access_token": "long-token", "expires_in": 5184000})
        assert request.headers['authorization'] == 'Bearer long-token'
        return httpx.Response(200, json={"id": "PROFILE1", "username": "business-profile"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    async def run():
        service = IntegrationService(mock_db)
        start = await service.start_integration_oauth(uid, 'threads')
        assert 'threads_content_publish' in start['auth_url']
        await service.complete_integration_oauth('threads', 'offline-code', start['state'])
        row = await mock_db.social_integrations.find_one({"user_id": uid, "platform": 'threads'})
        assert row['external_account_id'] == 'PROFILE1'
        assert decrypt_value(row['access_token_encrypted']) == 'long-token'
        assert row['token_expires_in'] == 5184000
    asyncio.run(run())
    assert len(requests) == 3


def test_threads_publisher_refreshes_unexpired_token_before_publishing(mock_db, monkeypatch):
    uid = owner(mock_db)
    integration = {"user_id": uid, "platform": 'threads', "external_account_id": 'PROFILE1', "status": 'connected',
                   "access_token_encrypted": encrypt_value('old-token'), "access_token_expires_at": utc_now() + timedelta(days=2)}
    asyncio.run(mock_db.social_integrations.insert_one(integration))
    original = httpx.AsyncClient
    paths = []
    def provider(request):
        paths.append(request.url.path)
        if request.url.path == '/refresh_access_token':
            return httpx.Response(200, json={"access_token": 'new-token', "expires_in": 5184000})
        assert request.url.params['access_token'] == 'new-token'
        return httpx.Response(200, json={"id": 'container1' if request.url.path.endswith('/threads') else 'post1'})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(provider), **kwargs))
    result = asyncio.run(SocialPostsService(mock_db).create_post(uid, {"content": 'Hello', "platforms": ['threads']}))
    assert result['results'][0]['post_id'] == 'post1'
    assert paths == ['/refresh_access_token', '/v1.0/PROFILE1/threads', '/v1.0/PROFILE1/threads_publish']


def test_sms_opt_out_blocks_birthday_and_manual_delivery(mock_db, monkeypatch):
    from app.services.smartflow.conversation_service import ConversationService
    uid = owner(mock_db)
    contact = asyncio.run(mock_db.contacts.insert_one({"user_id": uid, "phone": "+15551111111", "sms_opt_out": True})).inserted_id
    errors = []
    send = AsyncMock()
    monkeypatch.setattr(CallService, "send_sms", send)
    result = asyncio.run(ConversationService(mock_db)._deliver_sms(uid, str(contact), "Hello", errors, {}))
    assert result is False and 'opted out' in errors[0]
    send.assert_not_awaited()
