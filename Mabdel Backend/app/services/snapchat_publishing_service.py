"""Public Profile Story publishing using Snap's encrypted multipart media API."""
import base64
import os
from datetime import timedelta, timezone
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from app.core.config import settings
from app.core.exceptions import AppException
from app.core.crypto import encrypt_value, decrypt_value
from app.utils.helpers import resolve_team_user_ids, utc_now


async def fresh_token(db, integration, token):
    expires = integration.get("access_token_expires_at")
    if not expires:
        return token
    expires = expires.replace(tzinfo=timezone.utc) if expires.tzinfo is None else expires
    if expires > utc_now() + timedelta(minutes=5):
        return token
    refresh = integration.get("refresh_token_encrypted")
    if not refresh or not settings.SNAPCHAT_CLIENT_ID or not settings.SNAPCHAT_CLIENT_SECRET:
        raise AppException(409, "SNAPCHAT_RECONNECT_REQUIRED", "Reconnect Snapchat before publishing.")
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.post("https://accounts.snapchat.com/login/oauth2/access_token", data={
            "grant_type": "refresh_token", "refresh_token": decrypt_value(refresh),
            "client_id": settings.SNAPCHAT_CLIENT_ID, "client_secret": settings.SNAPCHAT_CLIENT_SECRET})
    body = response.json()
    if response.status_code >= 400 or not body.get("access_token"):
        raise AppException(409, "SNAPCHAT_RECONNECT_REQUIRED", "Snapchat access expired or was revoked. Reconnect the account.")
    updates = {"access_token_encrypted": encrypt_value(body["access_token"]),
               "access_token_expires_at": utc_now() + timedelta(seconds=int(body.get("expires_in") or 3600))}
    if body.get("refresh_token"):
        updates["refresh_token_encrypted"] = encrypt_value(body["refresh_token"])
    await db.social_integrations.update_one({"_id": integration["_id"]}, {"$set": updates})
    return body["access_token"]


async def select_profile(db, user_id, profile_id):
    team = await resolve_team_user_ids(db, user_id)
    integration = await db.social_integrations.find_one({"user_id": user_id, "platform": "snapchat", "status": "connected"})
    if not integration:
        integration = await db.social_integrations.find_one({"user_id": {"$in": team}, "platform": "snapchat", "status": "connected"})
    if not integration or not integration.get("access_token_encrypted"):
        raise AppException(409, "SNAPCHAT_NOT_CONNECTED", "Connect Snapchat in Integrations before selecting a Public Profile.")
    token = await fresh_token(db, integration, decrypt_value(integration["access_token_encrypted"]))
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(f"https://businessapi.snapchat.com/v1/public_profiles/{profile_id}",
                                    headers={"Authorization": f"Bearer {token}"})
    body = response.json()
    profiles = body.get("public_profiles") or []
    profile = next((p.get("public_profile") for p in profiles if p.get("sub_request_status") == "SUCCESS" and
                    str((p.get("public_profile") or {}).get("id")) == profile_id), None)
    if response.status_code >= 400 or body.get("request_status") != "SUCCESS" or not profile:
        raise AppException(409, "SNAPCHAT_PROFILE_ACCESS_REQUIRED", "Snapchat did not grant access to this Public Profile. Check the profile ID and account permissions.")
    name = profile.get("display_name") or profile.get("snap_user_name") or profile_id
    await db.social_integrations.update_one({"_id": integration["_id"]}, {"$set": {
        "external_account_id": profile_id, "external_account_name": name, "provider_metadata.snapchat_profile_id": profile_id}})
    return {"profile_id": profile_id, "name": name}


async def publish_story(db, integration, token, media_url, caption):
    if caption and (len(caption) > 250 or "\n" in caption or "\r" in caption):
        raise AppException(422, "SNAPCHAT_CAPTION_INVALID", "Use a single-line Story caption of up to 250 characters.")
    token = await fresh_token(db, integration, token)
    team = await resolve_team_user_ids(db, integration["user_id"])
    media = await db.social_media.find_one({"url": media_url, "user_id": {"$in": team}})
    if not media:
        raise AppException(422, "SNAPCHAT_MEDIA_REQUIRED", "Upload a JPEG photo to publish a Snapchat Story.")
    path = Path(settings.MEDIA_ROOT) / "social_posts" / media["user_id"] / media["filename"]
    data = path.read_bytes()
    key, iv = os.urandom(32), os.urandom(16)
    padder = padding.PKCS7(128).padder()
    data = padder.update(data) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    encrypted = encryptor.update(data) + encryptor.finalize()
    profile = (integration.get("provider_metadata") or {}).get("snapchat_profile_id") or integration.get("external_account_id")
    if not profile:
        raise AppException(409, "SNAPCHAT_PROFILE_REQUIRED", "Connect an authorized Snapchat Public Profile.")
    base = f"https://businessapi.snapchat.com/v1/public_profiles/{profile}"
    async with httpx.AsyncClient(timeout=30.0, headers={"Authorization": f"Bearer {token}"}) as client:
        async def post(url, **kwargs):
            response = await client.post(url, **kwargs)
            body = response.json()
            if response.status_code >= 400 or body.get("request_status") != "SUCCESS":
                raise AppException(502, "SNAPCHAT_PUBLISH_REJECTED", "Snapchat rejected the Story. Check Public Profile access, media and account permissions.")
            return body
        container = await post(base + "/media", json={"type": "IMAGE", "name": "GoCustify Story",
            "key": base64.b64encode(key).decode(), "iv": base64.b64encode(iv).decode()})
        media_id = container.get("media_id")
        if not media_id:
            raise AppException(502, "SNAPCHAT_MEDIA_FAILED", "Snapchat did not create the upload container.")
        paths = [container.get("add_path"), container.get("finalize_path")]
        if any(not isinstance(p, str) or not p.startswith("/") or ".." in p or "?" in p for p in paths):
            raise AppException(502, "SNAPCHAT_UPLOAD_PATH_INVALID", "Snapchat returned an invalid upload route.")
        await post("https://businessapi.snapchat.com" + paths[0], data={"action": "ADD", "part_number": "1"},
                   files={"file": ("photo.enc", encrypted, "application/octet-stream")})
        await post("https://businessapi.snapchat.com" + paths[1], data={"action": "FINALIZE"})
        # Captions have provider character restrictions; keep the image authoritative.
        payload = {"media_id": media_id}
        if caption:
            payload["captions"] = [{"text": caption}]
        await post(base + "/stories", json=payload)
        return str(media_id)
