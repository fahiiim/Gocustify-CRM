from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from app.core.config import settings
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument

from app.core.crypto import decrypt_value, encrypt_value
from app.core.exceptions import AppException
from app.utils.helpers import resolve_team_user_ids, serialize_mongo_document, utc_now

META_GRAPH_VERSION = settings.META_GRAPH_VERSION
META_GRAPH_BASE = f"https://graph.facebook.com/{META_GRAPH_VERSION}"
THREADS_API_BASE = "https://graph.threads.com/v1.0"
LINKEDIN_API_BASE = "https://api.linkedin.com/v2"


class SocialPostsService:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def create_post(self, user_id: str, payload: dict) -> dict:
        platforms: list[str] = payload.get("platforms") or ["draft"]
        content: str = payload["content"]
        media_url: str | None = payload.get("media_url")
        scheduled_at: datetime | None = payload.get("scheduled_at")
        is_draft: bool = bool(payload.get("is_draft") or platforms == ["draft"])
        title: str | None = payload.get("title")

        results: list[dict] = []
        team_ids = await resolve_team_user_ids(self.db, user_id)

        if is_draft or platforms == ["draft"]:
            results.append({"platform": "draft", "status": "draft", "post_id": None, "error": None})
        else:
            for platform in platforms:
                if platform == "draft":
                    results.append({"platform": "draft", "status": "draft", "post_id": None, "error": None})
                    continue
                if scheduled_at and scheduled_at > utc_now():
                    results.append({"platform": platform, "status": "scheduled", "post_id": None, "error": None})
                    continue

                connection_platform = {"facebook": "facebook_messenger", "x": "twitter_x"}.get(platform, platform)
                integration = await self.db.social_integrations.find_one(
                    {"user_id": user_id, "platform": connection_platform, "status": "connected"}
                ) or await self.db.social_integrations.find_one(
                    {"user_id": {"$in": team_ids}, "platform": connection_platform, "status": "connected"}
                )
                if not integration:
                    results.append({"platform": platform, "status": "not_connected", "post_id": None, "error": f"No connected {platform} account."})
                    continue

                access_token = self._decrypt_token(integration)
                if not access_token:
                    results.append({"platform": platform, "status": "failed", "post_id": None, "error": "Access token unavailable."})
                    continue

                try:
                    if platform == "facebook":
                        post_id = await self._post_to_facebook(integration, access_token, content, media_url)
                    elif platform == "instagram":
                        post_id = await self._post_to_instagram(integration, access_token, content, media_url)
                    elif platform == "linkedin":
                        post_id = await self._post_to_linkedin(integration, access_token, content, media_url)
                    elif platform == "x":
                        post_id = await self._post_to_x(integration, access_token, content, media_url)
                    elif platform == "threads":
                        post_id = await self._post_to_threads(integration, access_token, content, media_url)
                    elif platform == "snapchat":
                        from app.services.snapchat_publishing_service import publish_story
                        post_id = await publish_story(self.db, integration, access_token, media_url, content)
                    else:
                        results.append({"platform": platform, "status": "failed", "post_id": None, "error": "Unsupported platform."})
                        continue
                    results.append({"platform": platform, "status": "published", "post_id": post_id, "error": None})
                except AppException as exc:
                    results.append({"platform": platform, "status": "failed", "post_id": None, "error": exc.message})
                except Exception:
                    results.append({"platform": platform, "status": "failed", "post_id": None,
                                    "error": "Publishing could not be confirmed. Check the account's posts before retrying."})

        now = utc_now()
        doc = {
            "user_id": user_id,
            "title": title,
            "content": content,
            "platforms": platforms,
            "media_url": media_url,
            "scheduled_at": scheduled_at,
            "results": results,
            "is_draft": is_draft,
            "created_at": now,
            "updated_at": now,
        }
        if payload.get("_existing_id"):
            await self.db.social_posts.update_one({"_id": payload["_existing_id"], "user_id": user_id}, {"$set": doc})
            doc["_id"] = payload["_existing_id"]
        else:
            result = await self.db.social_posts.insert_one(doc)
            doc["_id"] = result.inserted_id
        return serialize_mongo_document(doc)

    async def update_post(self, user_id: str, post_id: str, updates: dict) -> dict:
        try:
            oid = ObjectId(post_id)
        except Exception:
            raise AppException(status_code=400, code="INVALID_POST_ID", message="Invalid post ID.")
        team_ids = await resolve_team_user_ids(self.db, user_id)
        existing = await self.db.social_posts.find_one({"_id": oid, "user_id": {"$in": team_ids}})
        if not existing:
            raise AppException(status_code=404, code="POST_NOT_FOUND", message="Social post not found.")

        clean_updates = {k: v for k, v in updates.items() if v is not None}
        clean_updates["updated_at"] = utc_now()
        updated = await self.db.social_posts.find_one_and_update(
            {"_id": oid},
            {"$set": clean_updates},
            return_document=ReturnDocument.AFTER,
        )
        return serialize_mongo_document(updated)

    async def delete_post(self, user_id: str, post_id: str) -> bool:
        try:
            oid = ObjectId(post_id)
        except Exception:
            raise AppException(status_code=400, code="INVALID_POST_ID", message="Invalid post ID.")
        team_ids = await resolve_team_user_ids(self.db, user_id)
        result = await self.db.social_posts.delete_one({"_id": oid, "user_id": {"$in": team_ids}})
        if result.deleted_count == 0:
            raise AppException(status_code=404, code="POST_NOT_FOUND", message="Social post not found.")
        return True

    async def list_posts(self, user_id: str, page: int = 1, page_size: int = 20) -> dict:
        team_ids = await resolve_team_user_ids(self.db, user_id)
        skip = (page - 1) * page_size
        total = await self.db.social_posts.count_documents({"user_id": {"$in": team_ids}})
        docs = await self.db.social_posts.find({"user_id": {"$in": team_ids}}).sort("created_at", -1).skip(skip).limit(page_size).to_list(length=page_size)
        return {
            "items": [serialize_mongo_document(d) for d in docs],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def get_post(self, user_id: str, post_id: str) -> dict:
        try:
            oid = ObjectId(post_id)
        except Exception:
            raise AppException(status_code=400, code="INVALID_POST_ID", message="Invalid post ID.")
        team_ids = await resolve_team_user_ids(self.db, user_id)
        doc = await self.db.social_posts.find_one({"_id": oid, "user_id": {"$in": team_ids}})
        if not doc:
            raise AppException(status_code=404, code="POST_NOT_FOUND", message="Social post not found.")
        return serialize_mongo_document(doc)

    # ------------------------------------------------------------------
    # Platform publishers
    # ------------------------------------------------------------------

    async def _post_to_facebook(self, integration: dict, access_token: str, content: str, media_url: str | None) -> str:
        page_id = (
            integration.get("external_account_id")
            or (integration.get("provider_metadata") or {}).get("page_id")
        )
        if not page_id:
            raise AppException(status_code=409, code="FB_PAGE_ID_MISSING", message="Facebook Page ID not found. Reconnect your Facebook account.")

        params: dict[str, Any] = ({"caption": content, "url": media_url, "published": True}
                                 if media_url else {"message": content})
        edge = "photos" if media_url else "feed"

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(f"{META_GRAPH_BASE}/{page_id}/{edge}", json=params,
                                         headers={"Authorization": f"Bearer {access_token}"})

        data = response.json()
        if response.status_code >= 400 or "error" in data or not (data.get("post_id") or data.get("id")):
            error_msg = (data.get("error") or {}).get("message", "Facebook post failed.")
            raise AppException(status_code=502, code="FB_POST_FAILED", message=error_msg)

        return str(data.get("post_id") or data["id"])

    async def _post_to_instagram(self, integration: dict, access_token: str, content: str, media_url: str | None) -> str:
        meta = integration.get("provider_metadata") or {}
        ig_user_id = meta.get("ig_user_id") or integration.get("external_account_id")
        if not ig_user_id:
            raise AppException(status_code=409, code="IG_USER_ID_MISSING", message="Instagram Business Account ID not found. Reconnect your Instagram account.")

        from app.services.smartflow.conversation.delivery import ConversationDeliveryMixin
        access_token = await ConversationDeliveryMixin._fresh_instagram_token(self, integration, access_token)

        if not media_url:
            raise AppException(422, "INSTAGRAM_MEDIA_REQUIRED", "Add an image before publishing to Instagram.")

        async with httpx.AsyncClient(timeout=30.0) as client:
            # Step 1 – create media container
            container_params: dict[str, Any] = {"caption": content, "access_token": access_token}
            container_params["image_url"] = media_url

            container_resp = await client.post(f"https://graph.instagram.com/{settings.META_GRAPH_VERSION}/{ig_user_id}/media", json=container_params)
            container_data = container_resp.json()
            if container_resp.status_code >= 400 or "error" in container_data:
                error_msg = (container_data.get("error") or {}).get("message", "Instagram media container creation failed.")
                raise AppException(status_code=502, code="IG_CONTAINER_FAILED", message=error_msg)

            creation_id = container_data.get("id")
            if not creation_id:
                raise AppException(status_code=502, code="IG_CONTAINER_FAILED", message="Instagram did not return a creation ID.")

            # Step 2 – publish
            publish_resp = await client.post(
                f"https://graph.instagram.com/{settings.META_GRAPH_VERSION}/{ig_user_id}/media_publish",
                json={"creation_id": creation_id, "access_token": access_token},
            )
            publish_data = publish_resp.json()
            if publish_resp.status_code >= 400 or "error" in publish_data:
                error_msg = (publish_data.get("error") or {}).get("message", "Instagram publish failed.")
                raise AppException(status_code=502, code="IG_PUBLISH_FAILED", message=error_msg)

        return publish_data.get("id", "")

    async def _post_to_linkedin(self, integration: dict, access_token: str, content: str, media_url: str | None) -> str:
        meta = integration.get("provider_metadata") or {}
        person_urn = meta.get("linkedin_person_urn") or integration.get("external_account_id")
        if not person_urn:
            raise AppException(status_code=409, code="LI_URN_MISSING", message="LinkedIn Person URN not found. Reconnect your LinkedIn account.")

        author = person_urn if person_urn.startswith("urn:") else f"urn:li:person:{person_urn}"
        body: dict[str, Any] = {
            "author": author,
            "lifecycleState": "PUBLISHED",
            "specificContent": {
                "com.linkedin.ugc.ShareContent": {
                    "shareCommentary": {"text": content},
                    "shareMediaCategory": "NONE" if not media_url else "ARTICLE",
                    **({"media": [{"status": "READY", "originalUrl": media_url}]} if media_url else {}),
                }
            },
            "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC"},
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{LINKEDIN_API_BASE}/ugcPosts",
                json=body,
                headers={"Authorization": f"Bearer {access_token}", "X-Restli-Protocol-Version": "2.0.0"},
            )

        if response.status_code >= 400:
            raise AppException(status_code=502, code="LI_POST_FAILED", message=f"LinkedIn post failed: {response.text[:300]}")

        post_id = response.headers.get("x-restli-id") or response.json().get("id", "")
        return str(post_id)

    async def _post_to_x(self, integration: dict, access_token: str, content: str, media_url: str | None) -> str:
        # X (Twitter) v2 API requires OAuth 2.0 PKCE token
        body: dict[str, Any] = {"text": content[:280]}

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                "https://api.twitter.com/2/tweets",
                json=body,
                headers={"Authorization": f"Bearer {access_token}"},
            )

        data = response.json()
        if response.status_code >= 400:
            detail = data.get("detail") or data.get("title") or "X post failed."
            raise AppException(status_code=502, code="X_POST_FAILED", message=detail)

        return data.get("data", {}).get("id", "")

    async def _post_to_threads(self, integration: dict, access_token: str, content: str, media_url: str | None) -> str:
        meta = integration.get("provider_metadata") or {}
        threads_user_id = meta.get("threads_user_id") or integration.get("external_account_id")
        if not threads_user_id:
            raise AppException(status_code=409, code="THREADS_USER_ID_MISSING", message="Threads User ID not found. Reconnect your Threads account.")

        expires = integration.get("access_token_expires_at")
        if expires:
            expires = expires.replace(tzinfo=timezone.utc) if expires.tzinfo is None else expires
            if expires <= utc_now():
                raise AppException(409, "THREADS_RECONNECT_REQUIRED", "Threads access expired. Reconnect the account in Integrations.")
            if expires < utc_now() + timedelta(days=7):
                from app.services.social_provider_adapters import get_social_provider_adapter
                refreshed = await get_social_provider_adapter("threads").refresh_token(access_token)
                access_token = refreshed["access_token"]
                await self.db.social_integrations.update_one({"_id": integration["_id"]}, {"$set": {
                    "access_token_encrypted": encrypt_value(access_token),
                    "access_token_expires_at": utc_now() + timedelta(seconds=int(refreshed.get("expires_in") or 5184000))}})

        async with httpx.AsyncClient(timeout=30.0) as client:
            # Step 1 — create media container
            container_params: dict[str, Any] = {
                "text": content,
                "access_token": access_token,
            }
            if media_url:
                container_params["media_type"] = "IMAGE"
                container_params["image_url"] = media_url
            else:
                container_params["media_type"] = "TEXT"

            container_resp = await client.post(f"{THREADS_API_BASE}/{threads_user_id}/threads", params=container_params)
            container_data = container_resp.json()
            if container_resp.status_code >= 400 or "error" in container_data:
                error_msg = (container_data.get("error") or {}).get("message", "Threads container creation failed.")
                raise AppException(status_code=502, code="THREADS_CONTAINER_FAILED", message=error_msg)

            creation_id = container_data.get("id")
            if not creation_id:
                raise AppException(status_code=502, code="THREADS_CONTAINER_FAILED", message="Threads did not return a creation ID.")

            # Step 2 — publish
            publish_resp = await client.post(
                f"{THREADS_API_BASE}/{threads_user_id}/threads_publish",
                params={"creation_id": creation_id, "access_token": access_token},
            )
            publish_data = publish_resp.json()
            if publish_resp.status_code >= 400 or "error" in publish_data:
                error_msg = (publish_data.get("error") or {}).get("message", "Threads publish failed.")
                raise AppException(status_code=502, code="THREADS_PUBLISH_FAILED", message=error_msg)

        return publish_data.get("id", "")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _decrypt_token(integration: dict) -> str | None:
        encrypted = integration.get("access_token_encrypted")
        return decrypt_value(encrypted) if encrypted else None
