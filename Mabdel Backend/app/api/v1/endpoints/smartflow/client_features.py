from string import Formatter
from uuid import UUID

from fastapi import Depends, File, UploadFile
from fastapi.responses import FileResponse
from app.core.config import settings
from app.services.voice_note_service import VoiceNoteService
from app.services.media_storage_service import MediaStorageService
from pydantic import BaseModel, Field, field_validator
from app.dependencies import get_mongo_database, require_permission, get_current_user, require_role, require_subscription, require_plan_feature
from app.core.exceptions import AppException
from app.services.birthday_service import DEFAULTS
from app.services.smartflow._base import SmartFlowBase
from app.services.social_comments_service import SocialCommentsService
from app.utils.responses import success_response
from ._router import router


class BirthdaySettings(BaseModel):
    enabled: bool = True
    email_enabled: bool = True
    sms_enabled: bool = True
    message: str = Field(default=DEFAULTS["message"], min_length=1, max_length=800)

    @field_validator("message")
    @classmethod
    def valid_template(cls, value):
        try:
            if any(name not in {None, "name", "business"} or spec or conversion
                   for _, name, spec, conversion in Formatter().parse(value)):
                raise ValueError("Only {name} and {business} placeholders are supported.")
        except ValueError as exc:
            raise ValueError("Use plain text with {name} and {business} placeholders.") from exc
        return value


@router.get("/settings/birthdays")
async def get_birthdays(user=Depends(get_current_user), db=Depends(get_mongo_database)):
    org_id = await SmartFlowBase(db)._resolve_organization_id(str(user["_id"]))
    org = (await db.organizations.find_one({"organization_id": org_id}) or {}) if org_id else {}
    return success_response(data={**DEFAULTS, **(org.get("birthday_settings") or {})})


@router.patch("/settings/birthdays")
async def update_birthdays(payload: BirthdaySettings, user=Depends(require_role(["owner", "manager", "super_admin"])), db=Depends(get_mongo_database)):
    org_id = await SmartFlowBase(db)._resolve_organization_id(str(user["_id"]))
    if not org_id:
        raise AppException(409, "ORGANIZATION_REQUIRED", "Create your business before setting birthday messages.")
    updated = await db.organizations.update_one({"organization_id": org_id}, {"$set": {"birthday_settings": payload.model_dump()}})
    if not updated.matched_count:
        raise AppException(409, "ORGANIZATION_REQUIRED", "Save your business profile before setting birthday messages.")
    return success_response(data=payload.model_dump())


class CommentReply(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    confirmed: bool = False


@router.get("/social-comments")
async def list_comments(user=Depends(require_permission("social_media", "view")), db=Depends(get_mongo_database)):
    return success_response(data=await SocialCommentsService(db).list_comments(str(user["_id"])))


@router.post("/social-comments/{comment_id}/draft")
async def draft_comment(comment_id: str, user=Depends(require_permission("social_media", "post")),
                        _=Depends(require_plan_feature("growth")), db=Depends(get_mongo_database)):
    return success_response(data=await SocialCommentsService(db).draft(str(user["_id"]), comment_id))


@router.post("/social-comments/{comment_id}/publish")
async def publish_comment(comment_id: str, payload: CommentReply, user=Depends(require_permission("social_media", "post")),
                          _=Depends(require_plan_feature("growth")), db=Depends(get_mongo_database)):
    return success_response(data=await SocialCommentsService(db).publish(str(user["_id"]), comment_id, payload.content, payload.confirmed))


@router.post("/conversations/{conversation_id}/voice-notes")
async def send_voice_note(conversation_id: str, file: UploadFile = File(...), user=Depends(require_permission("messages", "send")), db=Depends(get_mongo_database)):
    data = await file.read(settings.MEDIA_MAX_UPLOAD_BYTES + 1)
    return success_response(data=await VoiceNoteService(db).send(str(user["_id"]), conversation_id, data, file.content_type))


@router.get("/voice-media/{token}")
async def get_voice_media(token: str, db=Depends(get_mongo_database)):
    path = await VoiceNoteService(db).resolve_token(token)
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/social-posts/media")
async def upload_social_media(file: UploadFile = File(...), user=Depends(require_permission("social_media", "post")), db=Depends(get_mongo_database)):
    if file.content_type != "image/jpeg":
        raise AppException(415, "SOCIAL_JPEG_REQUIRED", "Choose a JPEG photo for publishing across your social accounts.")
    data = await file.read(settings.MEDIA_MAX_UPLOAD_BYTES + 1)
    stored = MediaStorageService().store_image(owner_id=str(user["_id"]), folder="social_posts", file_bytes=data,
        content_type=file.content_type, filename=file.filename)
    await db.social_media.insert_one({"user_id": str(user["_id"]), "url": stored.url, "filename": stored.filename})
    return success_response(data={"url": stored.url})


class SnapchatProfileRequest(BaseModel):
    profile_id: UUID


@router.post("/integrations/snapchat/profile")
async def select_snapchat_profile(payload: SnapchatProfileRequest, user=Depends(require_permission("integrations", "manage")),
                                  _=Depends(require_plan_feature("growth")), db=Depends(get_mongo_database)):
    from app.services.snapchat_publishing_service import select_profile
    return success_response(data=await select_profile(db, str(user["_id"]), str(payload.profile_id)))


class CallCampaignRequest(BaseModel):
    phones: list[str] = Field(min_length=1, max_length=500)
    purpose: str = Field(default="follow_up", max_length=80)
    notes: str = Field(default="", max_length=1000)
    max_concurrent: int = Field(default=5, ge=1, le=500)
    recipient_consent_confirmed: bool = False

    @field_validator("phones")
    @classmethod
    def valid_phones(cls, phones):
        if any(not p.startswith("+") or not p[1:].isdigit() or not 8 <= len(p[1:]) <= 15 for p in phones):
            raise ValueError("Use full international phone numbers, for example +15551234567.")
        return phones


@router.post("/call-campaigns")
async def create_call_campaign(payload: CallCampaignRequest, user=Depends(require_permission("calls", "manage")), _=Depends(require_subscription), db=Depends(get_mongo_database)):
    from app.services.call_campaign_service import CallCampaignService
    if not payload.recipient_consent_confirmed:
        raise AppException(422, "RECIPIENT_CONSENT_REQUIRED", "Confirm that these recipients consented to these calls.")
    return success_response(data=await CallCampaignService(db).create(str(user["_id"]), payload.model_dump()))


@router.get("/call-campaigns")
async def list_call_campaigns(user=Depends(require_permission("calls", "view")), db=Depends(get_mongo_database)):
    from app.services.call_campaign_service import CallCampaignService
    return success_response(data=await CallCampaignService(db).list_campaigns(str(user["_id"])))


@router.post("/call-campaigns/{campaign_id}/cancel")
async def cancel_call_campaign(campaign_id: str, user=Depends(require_permission("calls", "manage")), db=Depends(get_mongo_database)):
    from app.services.call_campaign_service import CallCampaignService
    return success_response(data=await CallCampaignService(db).cancel(str(user["_id"]), campaign_id))


@router.get("/integrations/readiness")
async def integration_readiness(user=Depends(get_current_user)):
    providers = {
        "openai": bool(settings.OPENAI_API_KEY),
        "facebook": bool(settings.META_CLIENT_ID and settings.META_CLIENT_SECRET),
        "instagram": bool(settings.INSTAGRAM_APP_ID and settings.INSTAGRAM_APP_SECRET),
        "threads": bool(settings.THREADS_APP_ID and settings.THREADS_APP_SECRET),
        "snapchat": bool(settings.SNAPCHAT_CLIENT_ID and settings.SNAPCHAT_CLIENT_SECRET),
        "telnyx": bool(settings.TELNYX_API_KEY and settings.TELNYX_VOICE_APPLICATION_ID),
    }
    return success_response(data={"providers": [{"provider": key, "credentials_present": present,
        "connection_tested": False} for key, present in providers.items()]})
