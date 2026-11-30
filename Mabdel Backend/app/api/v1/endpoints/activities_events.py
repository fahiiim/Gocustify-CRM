from __future__ import annotations

from datetime import datetime
from typing import Any
from bson import ObjectId
from fastapi import APIRouter, Depends, status
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, model_validator

from app.dependencies import get_current_user, get_mongo_database
from app.utils.helpers import utc_now
from app.utils.responses import success_response
from app.core.exceptions import AppException
from app.core.security_filters import safe_regex

router = APIRouter(tags=["Activities & Events"])

def _serialize_doc(doc: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in doc.items():
        if key == "_id":
            data["id"] = str(value)
            data["_id"] = str(value)
        elif isinstance(value, ObjectId):
            data[key] = str(value)
        else:
            data[key] = value
    return data

def _object_id_or_raw(value: str) -> ObjectId | str:
    return ObjectId(value) if ObjectId.is_valid(value) else value

# Pydantic Schemas
class ActivityCreate(BaseModel):
    name: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    description: str = ""
    location: str = "Online"
    date: str = "TBD"
    time: str = "TBD"
    price: float = 0.0
    maxParticipants: int = 10

class EventCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    category: str = "General"
    location: str = "Online"
    onlineLink: str | None = None
    date: str = "TBD"
    time: str = "TBD"
    endTime: str | None = None
    timezone: str = "UTC"
    price: float = 0.0
    participantLimit: int = Field(default=100, ge=1)

    @model_validator(mode="after")
    def validate_time_window(self) -> "EventCreate":
        if self.time and self.endTime and self.time != "TBD" and self.endTime != "TBD":
            start_time = _parse_clock_value(self.time)
            end_time = _parse_clock_value(self.endTime)
            if start_time and end_time and end_time <= start_time:
                raise ValueError("Event end time must be after start time.")
        self.category = (self.category or "General").strip() or "General"
        tz = (self.timezone or "UTC").strip()
        try:
            import zoneinfo
            if tz not in zoneinfo.available_timezones() and tz != "UTC":
                tz = "UTC"
        except Exception:
            tz = "UTC"
        self.timezone = tz
        return self


def _parse_clock_value(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%H:%M", "%I:%M %p"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


def _serialize_event(doc: dict[str, Any], current_user_id: str | None = None) -> dict[str, Any]:
    safe = _serialize_doc(doc)
    participants = [str(item) for item in safe.get("participants", [])]
    attendee_count = int(safe.get("joinedCount") or len(participants))
    capacity = int(safe.get("participantLimit") or 0)
    is_joined = bool(current_user_id and str(current_user_id) in participants)
    is_creator = bool(current_user_id and str(safe.get("creatorId")) == str(current_user_id))

    # Redact email-like host names (CB-2 / CB-N02)
    host_name = safe.get("hostName") or safe.get("organizer") or "Host"
    if "@" in host_name:
        host_name = host_name.split("@")[0] or "Host"

    safe["category"] = safe.get("category") or "General"
    safe["organizer"] = host_name
    safe["hostName"] = host_name
    safe["attendee_count"] = attendee_count
    safe["capacity"] = capacity
    safe["joined"] = is_joined
    safe["timezone"] = safe.get("timezone") or "UTC"

    # CB-N02: Only reveal online join link to creator or joined attendee
    if is_creator or is_joined:
        safe["onlineLink"] = safe.get("onlineLink")
    else:
        safe["onlineLink"] = None

    # CB-N02: Exclude raw participants list to protect user IDs
    safe.pop("participants", None)
    return safe

@router.get("/activities")
async def list_activities(
    type: str | None = None,
    search: str | None = None,
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    query: dict[str, Any] = {}
    if type and type.lower() != "all":
        query["category"] = safe_regex(type)
    if search:
        pattern = safe_regex(search)
        query["$or"] = [
            {"name": pattern},
            {"description": pattern},
            {"location": pattern},
        ]
    
    items = await db.activities.find(query).sort("created_at", -1).to_list(length=100)
    return success_response(
        data=[_serialize_doc(item) for item in items],
        message="Activities listed successfully."
    )

@router.post("/activities", status_code=status.HTTP_201_CREATED)
async def create_activity(
    payload: ActivityCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    user_name = current_user.get("full_name") or "Host"
    
    doc = {
        "name": payload.name,
        "category": payload.category,
        "description": payload.description,
        "location": payload.location,
        "date": payload.date,
        "time": payload.time,
        "price": payload.price,
        "maxParticipants": payload.maxParticipants,
        "joinedCount": 1,
        "participants": [user_id],
        "creatorId": user_id,
        "hostName": user_name,
        "imageUrl": "https://images.unsplash.com/photo-1517838277536-f5f99be501cd?w=600&h=400&fit=crop",
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    result = await db.activities.insert_one(doc)
    doc["id"] = str(result.inserted_id)
    doc["_id"] = str(result.inserted_id)
    return success_response(data=_serialize_doc(doc), message="Activity created successfully.")

@router.post("/activities/{activity_id}/join")
async def join_activity(
    activity_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    activity = await db.activities.find_one({"_id": _object_id_or_raw(activity_id)})
    if not activity:
        raise AppException(status_code=404, code="NOT_FOUND", message="Activity not found.")
        
    participants = activity.get("participants", [])
    if user_id in participants:
        return success_response(data=_serialize_doc(activity), message="You have already joined this activity.")
        
    if len(participants) >= activity.get("maxParticipants", 10):
        raise AppException(status_code=400, code="FULL", message="Activity participant limit reached.")
        
    await db.activities.update_one(
        {"_id": _object_id_or_raw(activity_id)},
        {
            "$push": {"participants": user_id},
            "$inc": {"joinedCount": 1},
            "$set": {"updated_at": utc_now()}
        }
    )
    updated_activity = await db.activities.find_one({"_id": _object_id_or_raw(activity_id)})
    return success_response(data=_serialize_doc(updated_activity), message="Activity joined successfully.")

@router.get("/events")
async def list_events(
    search: str | None = None,
    category: str | None = None,
    page: int | None = None,
    limit: int | None = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    query: dict[str, Any] = {}
    and_clauses: list[dict[str, Any]] = []

    # CB-2: Scope events to the user's organization
    org_id = current_user.get("organization_id")
    if org_id:
        and_clauses.append({"$or": [{"organization_id": org_id}, {"organization_id": user_id}]})
    else:
        and_clauses.append({"organization_id": user_id})

    if category and category.lower() != "all":
        query["category"] = safe_regex(category, exact=True)
    if search:
        pattern = safe_regex(search)
        and_clauses.append({
            "$or": [
                {"title": pattern},
                {"description": pattern},
                {"hostName": pattern},
                {"location": pattern},
            ]
        })
    if and_clauses:
        query["$and"] = and_clauses

    # CB-N03: If client passes pagination parameters, return structured page response
    if page is not None or limit is not None:
        p = max(1, page or 1)
        lim = max(1, min(100, limit or 20))
        total = await db.events.count_documents(query)
        items = await db.events.find(query).sort("created_at", -1).skip((p - 1) * lim).limit(lim).to_list(length=lim)
        import math
        return success_response(
            data={
                "items": [_serialize_event(item, user_id) for item in items],
                "total": total,
                "page": p,
                "limit": lim,
                "pages": math.ceil(total / lim) if lim else 1,
            },
            message="Events listed successfully."
        )

    items = await db.events.find(query).sort("created_at", -1).to_list(length=100)
    return success_response(
        data=[_serialize_event(item, user_id) for item in items],
        message="Events listed successfully."
    )

@router.post("/events", status_code=status.HTTP_201_CREATED)
async def create_event(
    payload: EventCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    # CB-2: Never fall back to host email as public host name
    user_name = current_user.get("full_name") or "Host"
    
    doc = {
        "title": payload.title,
        "name": payload.title,
        "description": payload.description,
        "category": payload.category,
        "location": payload.location,
        "onlineLink": payload.onlineLink,
        "date": payload.date,
        "time": payload.time,
        "endTime": payload.endTime,
        "timezone": payload.timezone,
        "price": payload.price,
        "participantLimit": payload.participantLimit,
        "joinedCount": 1,
        "participants": [user_id],
        "creatorId": user_id,
        "hostName": user_name,
        "organization_id": current_user.get("organization_id") or user_id,
        "imageUrl": "https://images.unsplash.com/photo-1540575467063-178a50c2df87?w=600&h=400&fit=crop",
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    result = await db.events.insert_one(doc)
    doc["id"] = str(result.inserted_id)
    doc["_id"] = str(result.inserted_id)
    return success_response(data=_serialize_event(doc, user_id), message="Event created successfully.")


@router.post("/events/{event_id}/join")
async def join_event(
    event_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    # CB-4: Atomic capacity check and participant push
    res = await db.events.update_one(
        {
            "_id": _object_id_or_raw(event_id),
            "participants": {"$ne": user_id},
            "$expr": {"$lt": [{"$size": {"$ifNull": ["$participants", []]}}, "$participantLimit"]},
        },
        {
            "$push": {"participants": user_id},
            "$inc": {"joinedCount": 1},
            "$set": {"updated_at": utc_now()},
        },
    )
    if res.modified_count == 0:
        event = await db.events.find_one({"_id": _object_id_or_raw(event_id)})
        if not event:
            raise AppException(status_code=404, code="NOT_FOUND", message="Event not found.")
        participants = [str(item) for item in event.get("participants", [])]
        if user_id in participants:
            return success_response(data=_serialize_event(event, user_id), message="You have already joined this event.")
        raise AppException(status_code=400, code="FULL", message="Event participant limit reached.")

    updated_event = await db.events.find_one({"_id": _object_id_or_raw(event_id)})
    return success_response(data=_serialize_event(updated_event, user_id), message="Event joined successfully.")


@router.post("/events/{event_id}/leave")
async def leave_event(
    event_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_mongo_database),
):
    user_id = str(current_user.get("_id") or current_user.get("id"))
    event = await db.events.find_one({"_id": _object_id_or_raw(event_id)})
    if not event:
        raise AppException(status_code=404, code="NOT_FOUND", message="Event not found.")

    participants = [str(item) for item in event.get("participants", [])]
    if user_id not in participants:
        raise AppException(status_code=400, code="NOT_JOINED", message="You have not joined this event.")

    await db.events.update_one(
        {"_id": _object_id_or_raw(event_id)},
        {
            "$pull": {"participants": user_id},
            "$inc": {"joinedCount": -1},
            "$set": {"updated_at": utc_now()},
        },
    )
    updated_event = await db.events.find_one({"_id": _object_id_or_raw(event_id)})
    if updated_event and updated_event.get("joinedCount", 0) < 0:
        await db.events.update_one(
            {"_id": _object_id_or_raw(event_id)},
            {"$set": {"joinedCount": 0}},
        )
        updated_event["joinedCount"] = 0
    return success_response(data=_serialize_event(updated_event, user_id), message="Event left successfully.")
