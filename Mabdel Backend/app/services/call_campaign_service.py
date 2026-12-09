"""Bounded parallel call queues. Ambiguous starts are never automatically redialed."""
import asyncio
from datetime import timedelta, timezone
from uuid import uuid4

from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from app.core.config import settings
from app.core.exceptions import AppException
from app.services.smartflow.call_history_service import CallHistoryService
from app.utils.helpers import utc_now, serialize_mongo_document

TERMINAL = {"completed", "failed", "busy", "no-answer", "canceled"}


class CallCampaignService(CallHistoryService):
    async def create(self, user_id, payload):
        org_id = await self._resolve_organization_id(user_id)
        if not org_id:
            raise AppException(409, "ORGANIZATION_REQUIRED", "Create a business before scheduling calls.")
        if await self.resolve_capability(org_id, "outbound_calls") != "ai_allowed":
            raise AppException(403, "CAMPAIGN_PERMISSION_REQUIRED", "The business owner must enable outbound AI calling before starting a campaign.")
        now = utc_now()
        doc = {"user_id": user_id, "organization_id": org_id, "purpose": payload["purpose"],
               "notes": payload.get("notes", ""), "status": "queued", "created_at": now,
               "max_concurrent": min(payload["max_concurrent"], settings.CALL_CAMPAIGN_MAX_CONCURRENCY)}
        doc["_id"] = (await self.db.call_campaigns.insert_one(doc)).inserted_id
        phones = list(dict.fromkeys(payload["phones"]))
        await self.db.call_campaign_items.insert_many([{"campaign_id": str(doc["_id"]), "organization_id": org_id,
            "user_id": user_id, "phone": phone, "status": "queued", "created_at": now} for phone in phones])
        return {**serialize_mongo_document(doc), "id": str(doc["_id"]), "recipient_count": len(phones)}

    async def list_campaigns(self, user_id):
        team = await self._resolve_team_user_ids(user_id)
        rows = await self.db.call_campaigns.find({"user_id": {"$in": team}}).sort("created_at", -1).limit(50).to_list(50)
        for row in rows:
            items = await self.db.call_campaign_items.find({"campaign_id": str(row["_id"])}).to_list(500)
            row["counts"] = {state: sum(i["status"] == state for i in items) for state in {i["status"] for i in items}}
            row["id"] = str(row["_id"])
        return [serialize_mongo_document(row) for row in rows]

    async def cancel(self, user_id, campaign_id):
        row = await self._get_team_document(self.db.call_campaigns, user_id, campaign_id, "CAMPAIGN_NOT_FOUND")
        await self.db.call_campaigns.update_one({"_id": row["_id"]}, {"$set": {"status": "cancelled"}})
        await self.db.call_campaign_items.update_many({"campaign_id": campaign_id, "status": {"$in": ["queued", "deferred"]}}, {"$set": {"status": "cancelled"}})
        return {"status": "cancelled"}

    async def dispatch(self, campaign):
        if not settings.OPENAI_API_KEY or not settings.TELNYX_API_KEY:
            await self.db.call_campaigns.update_one({"_id": campaign["_id"]}, {"$set": {"error": "Configure OpenAI and Telnyx before dispatching calls."}})
            return
        org_id = campaign["organization_id"]
        token = uuid4().hex
        try:
            await self.db.call_campaign_locks.insert_one({"_id": org_id, "token": token, "expires_at": utc_now() + timedelta(minutes=5)})
        except DuplicateKeyError:
            claim = await self.db.call_campaign_locks.update_one({"_id": org_id, "expires_at": {"$lt": utc_now()}},
                {"$set": {"token": token, "expires_at": utc_now() + timedelta(minutes=5)}})
            if not claim.modified_count:
                return
        async def renew():
            while True:
                await asyncio.sleep(30)
                await self.db.call_campaign_locks.update_one({"_id": org_id, "token": token}, {"$set": {"expires_at": utc_now() + timedelta(minutes=5)}})
        lease = asyncio.create_task(renew())
        try:
            # Reconcile terminal calls using webhooks' persisted call history.
            active = await self.db.call_campaign_items.find({"organization_id": org_id, "status": {"$in": ["initiated", "dialing", "unknown"]}}).to_list(1000)
            for item in active:
                started = item.get("started_at") or utc_now()
                started = started.replace(tzinfo=timezone.utc) if started.tzinfo is None else started
                log = await self.db.call_logs.find_one({"campaign_item_id": str(item["_id"])})
                if log and log.get("status") in TERMINAL:
                    await self.db.call_campaign_items.update_one({"_id": item["_id"]}, {"$set": {"status": "completed", "call_status": log["status"]}})
                elif item["status"] == "dialing" and started < utc_now() - timedelta(minutes=5):
                    await self.db.call_campaign_items.update_one({"_id": item["_id"]}, {"$set": {"status": "unknown", "error": "Check call history before retrying this recipient."}})
            count = await self.db.call_campaign_items.count_documents({"organization_id": org_id, "status": {"$in": ["initiated", "dialing", "unknown"]}})
            slots = max(0, min(campaign["max_concurrent"], settings.CALL_CAMPAIGN_MAX_CONCURRENCY) - count)
            items = await self.db.call_campaign_items.find({"campaign_id": str(campaign["_id"]), "status": {"$in": ["queued", "deferred"]},
                "$or": [{"next_attempt_at": {"$exists": False}}, {"next_attempt_at": {"$lte": utc_now()}}]}).limit(slots or 1).to_list(slots or 1)
            if slots:
                await asyncio.gather(*(self._dial(campaign, item) for item in items))
            remaining = await self.db.call_campaign_items.count_documents({"campaign_id": str(campaign["_id"]), "status": {"$nin": ["completed", "failed", "cancelled"]}})
            await self.db.call_campaigns.update_one({"_id": campaign["_id"], "status": {"$ne": "cancelled"}}, {"$set": {"status": "running" if remaining else "completed", "error": None}})
        finally:
            lease.cancel()
            await asyncio.gather(lease, return_exceptions=True)
            await self.db.call_campaign_locks.delete_one({"_id": org_id, "token": token})

    async def _dial(self, campaign, item):
        current = await self.db.call_campaigns.find_one({"_id": campaign["_id"]})
        if not current or current["status"] == "cancelled":
            return
        claim = await self.db.call_campaign_items.update_one({"_id": item["_id"], "status": {"$in": ["queued", "deferred"]}}, {"$set": {"status": "dialing", "started_at": utc_now()}})
        if not claim.modified_count:
            return
        try:
            from app.dependencies import require_subscription
            user = await self.db.users.find_one({"_id": ObjectId(campaign["user_id"])})
            if not user or user.get("status") == "blocked":
                raise AppException(403, "ACCOUNT_UNAVAILABLE", "The account is no longer allowed to place calls.")
            await require_subscription(current_user=user, db=self.db)
            if await self.resolve_capability(campaign["organization_id"], "outbound_calls") != "ai_allowed":
                raise AppException(403, "OUTBOUND_DISABLED", "The business owner disabled outbound calling.")
            result = await self.create_outbound_call(campaign["user_id"], {"phone_number": item["phone"], "purpose": campaign["purpose"],
                "notes": campaign.get("notes"), "ai_ready": True, "campaign_item_id": str(item["_id"])})
            update = ({"status": "needs_review", "error": "An owner must approve this call."}
                      if result.get("approval_required") else {"status": "initiated"})
        except AppException as exc:
            if "QUIET" in exc.code or "TCPA" in exc.code:
                update = {"status": "deferred", "next_attempt_at": utc_now() + timedelta(minutes=15), "error": exc.message}
            else:
                update = {"status": "unknown" if exc.status_code >= 500 else "failed", "error": exc.message}
        except Exception:
            update = {"status": "unknown", "error": "Call start uncertain. Review call history before retrying."}
        await self.db.call_campaign_items.update_one({"_id": item["_id"]}, {"$set": update})
