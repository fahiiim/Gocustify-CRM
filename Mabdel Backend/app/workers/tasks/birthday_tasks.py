from __future__ import annotations

import logging
from datetime import date, datetime

from celery import shared_task

logger = logging.getLogger(__name__)


def _parse_dob(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


async def _send_due_birthday_messages(db) -> int:
    from app.services.birthday_service import send_due_birthdays
    return await send_due_birthdays(db)


@shared_task(bind=True, name="birthday.send_messages", max_retries=1)
def send_birthday_messages_task(self) -> int:
    try:
        import asyncio

        from app.core.database import get_database

        async def _run() -> int:
            db = await get_database()
            return await _send_due_birthday_messages(db)

        return asyncio.run(_run())
    except Exception as exc:
        logger.exception("send_birthday_messages_task failed: %s", exc)
        raise self.retry(exc=exc)
