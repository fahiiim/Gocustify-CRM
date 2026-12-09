import asyncio
from celery import shared_task


@shared_task(name="calls.dispatch_campaigns")
def dispatch_campaigns():
    async def run():
        from app.core.database import get_database
        from app.services.call_campaign_service import CallCampaignService
        db = await get_database()
        service = CallCampaignService(db)
        async for campaign in db.call_campaigns.find({"status": {"$in": ["queued", "running"]}}):
            await service.dispatch(campaign)
    asyncio.run(run())
