import asyncio
from bson import ObjectId
from celery import shared_task
from app.utils.helpers import utc_now


async def publish_due_posts(db):
    from app.services.social_posts_service import SocialPostsService
    service = SocialPostsService(db)
    async for row in db.social_posts.find({"scheduled_at": {"$lte": utc_now()}, "is_draft": False,
                                          "results.status": "scheduled", "publish_state": {"$exists": False}}):
        claim = await db.social_posts.update_one({"_id": row["_id"], "publish_state": {"$exists": False}},
                                                {"$set": {"publish_state": "publishing"}})
        if not claim.modified_count:
            continue
        # An interrupted provider request is deliberately left for manual review;
        # automatically replaying it could publish a duplicate social post.
        try:
            from app.dependencies import require_plan_feature
            from app.core.exceptions import AppException
            user = await db.users.find_one({"_id": ObjectId(row["user_id"])})
            if not user or user.get("status") == "blocked":
                raise AppException(403, "ACCOUNT_UNAVAILABLE", "The account is no longer allowed to publish posts.")
            await require_plan_feature("growth")(current_user=user, db=db)
            await service.create_post(row["user_id"], {**row, "scheduled_at": None, "_existing_id": row["_id"]})
            await db.social_posts.update_one({"_id": row["_id"]}, {"$set": {"publish_state": "processed", "scheduled_at": row["scheduled_at"], "published_at": utc_now()}})
        except Exception:
            await db.social_posts.update_one({"_id": row["_id"]}, {"$set": {"publish_state": "needs_review"}})


@shared_task(name="social.publish_scheduled")
def publish_scheduled_posts():
    async def run():
        from app.core.database import get_database
        await publish_due_posts(await get_database())
    asyncio.run(run())
