"""Birthday delivery uses local dates and independent, retryable channel receipts."""
from datetime import date, datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId
from app.services.email_service import EmailService
from app.services.call_service import CallService
from app.utils.helpers import utc_now

DEFAULTS = {"enabled": True, "email_enabled": True, "sms_enabled": True,
            "message": "Happy birthday, {name}! Wishing you a wonderful year from {business}."}


async def deliver_birthday(db, collection, person, owner=None, org=None):
    config = {**DEFAULTS, **((org or {}).get("birthday_settings") or {})}
    if not config["enabled"] or person.get("do_not_contact"):
        return False
    tz_name = ((org or {}).get("business_hours") or {}).get("timezone") or (owner or person).get("timezone") or "UTC"
    if owner or person.get("role") == "owner":
        from app.services.smartflow.calendar_service import CalendarService
        hours = await CalendarService(db).get_business_hours(str((owner or person)["_id"]))
        tz_name = hours.get("timezone") or tz_name
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    now = utc_now()
    today = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    value = person.get("date_of_birth") or person.get("owner_dob") or person.get("dob") or person.get("birthday")
    try:
        dob = value.date() if isinstance(value, datetime) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return False
    if (dob.month, dob.day) != (today.month, today.day):
        return False
    business = ((org or {}).get("business_name") or (owner or {}).get("business_name") or "Your business") if owner else "GoCustify"
    name = person.get("full_name") or person.get("name") or person.get("first_name") or "there"
    try:
        text = config["message"].format(name=name, business=business)
    except (KeyError, ValueError, IndexError):
        text = DEFAULTS["message"].format(name=name, business=business)
    success = False
    for channel, target in (("email", person.get("original_email") or person.get("email")),
                            ("sms", person.get("phone") or person.get("phone_no"))):
        if not config.get(f"{channel}_enabled") or not target or person.get(f"{channel}_opt_out"):
            continue
        state = f"birthday_delivery.{channel}"
        if channel == "email" and not person.get("birthday_delivery") and person.get("last_birthday_message_sent_date") == today.isoformat():
            continue
        claimed = await collection.find_one_and_update({"_id": person["_id"], "$or": [
            {f"{state}.day": {"$ne": today.isoformat()}}, {f"{state}.status": "failed"},
            {f"{state}.status": "sending", f"{state}.claimed_at": {"$lt": now - timedelta(minutes=15)}},
        ]}, {"$set": {state: {"day": today.isoformat(), "status": "sending", "claimed_at": now}}})
        if not claimed:
            continue
        try:
            if channel == "email":
                if owner:
                    from app.services.email_domain import EmailDomainService
                    sender = await EmailDomainService(db).resolve_sender(str(owner["_id"])) or {}
                    await EmailService().send_business_email(email=target, subject=f"Happy Birthday from {business}!",
                        text=text, html=f"<p>{escape(text)}</p>", from_email=sender.get("email"),
                        from_name=sender.get("name") or business, reply_to=owner.get("original_email") or owner.get("email"),
                        sender_provider=sender.get("provider"), sender_user_id=str(owner["_id"]), db=db)
                else:
                    await EmailService().send(email=target, subject="Happy Birthday from GoCustify!", text=text, html=f"<p>{escape(text)}</p>")
            elif owner:
                from app.services.smartflow.appointment_notifications import AppointmentNotifier
                notifier = AppointmentNotifier(db)
                owner_id = str(owner["_id"])
                org_id = await notifier._resolve_organization_id(owner_id)
                if not await notifier._sms_allowed(owner_id, org_id, target, name, text):
                    raise RuntimeError("SMS is disabled or awaiting approval")
                thread, contact = await notifier._sms_thread(owner_id, org_id, target, name)
                message = await notifier.create_message(owner_id, {"conversation_id": thread, "contact_id": contact,
                    "platform": "sms", "direction": "outbound", "content": text, "automated": True, "_await_delivery": True})
                if message.get("status") == "failed":
                    raise RuntimeError(message.get("delivery_error") or "SMS was rejected")
            else:
                await CallService().send_sms(to_number=target, message=text)
            await collection.update_one({"_id": person["_id"]}, {"$set": {
                f"{state}.status": "sent", f"{state}.error": None, "last_birthday_message_sent_date": today.isoformat()}})
            success = True
        except Exception as exc:
            await collection.update_one({"_id": person["_id"]}, {"$set": {
                f"{state}.status": "failed", f"{state}.error": str(exc)[:300]}})
    return success


async def send_due_birthdays(db):
    sent = 0
    async for owner in db.users.find({"role": "owner"}):
        sent += bool(await deliver_birthday(db, db.users, owner))
    async for contact in db.contacts.find({"$or": [{field: {"$exists": True, "$ne": None}}
                                                   for field in ("dob", "date_of_birth", "birthday", "owner_dob")]}):
        owner = None
        if ObjectId.is_valid(str(contact.get("user_id") or "")):
            owner = await db.users.find_one({"_id": ObjectId(contact["user_id"])})
        org = await db.organizations.find_one({"organization_id": owner.get("organization_id")}) if owner else None
        sent += bool(await deliver_birthday(db, db.contacts, contact, owner, org))
    return sent
