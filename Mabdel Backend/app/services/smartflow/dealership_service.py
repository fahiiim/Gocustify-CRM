"""Dealership vehicle inventory lookup and test-drive booking service.

Handles:
1. Live vehicle inventory queries (make, model, year, trim, price, photo).
2. Dealership website inventory lookup / scraping fallback.
3. Test-drive scheduling with automated MMS confirmation (vehicle picture + price).
4. GoCustify CRM customer activity log.
"""

from __future__ import annotations

import re
import logging
from typing import Any
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.utils.helpers import utc_now, resolve_team_user_ids

logger = logging.getLogger(__name__)

# Preview examples only. Never returned by a live inventory lookup.
DEFAULT_DEALERSHIP_INVENTORY = [
    {
        "year": 2010,
        "make": "Toyota",
        "model": "Corolla",
        "trim": "LE Sedan",
        "price": 8990,
        "mileage": "112,400 mi",
        "vin": "4T1BU4EE4AZ109283",
        "status": "Available on Lot",
        "color": "Silver Metallic",
        "transmission": "Automatic",
        "image_url": "https://images.unsplash.com/photo-1621007947382-bb3c3994e3fb?w=800&auto=format&fit=crop&q=80",
        "details_url": "/inventory/2010-toyota-corolla-le",
    },
    {
        "year": 2024,
        "make": "Honda",
        "model": "CR-V",
        "trim": "EX-L AWD",
        "price": 35850,
        "mileage": "12 mi",
        "vin": "7FARW2H82RE018492",
        "status": "In Stock (Showroom)",
        "color": "Platinum White Pearl",
        "transmission": "CVT",
        "image_url": "https://images.unsplash.com/photo-1568844293986-8d0400bd4745?w=800&auto=format&fit=crop&q=80",
        "details_url": "/inventory/2024-honda-crv-exl",
    },
    {
        "year": 2021,
        "make": "Ford",
        "model": "F-150",
        "trim": "SuperCrew XLT 4x4",
        "price": 38490,
        "mileage": "34,200 mi",
        "vin": "1FTFW1E84MFB91024",
        "status": "Available on Lot",
        "color": "Agate Black",
        "transmission": "10-Speed Automatic",
        "image_url": "https://images.unsplash.com/photo-1559416523-140ddc3d238c?w=800&auto=format&fit=crop&q=80",
        "details_url": "/inventory/2021-ford-f150-xlt",
    },
    {
        "year": 2023,
        "make": "Tesla",
        "model": "Model 3",
        "trim": "Long Range AWD",
        "price": 36990,
        "mileage": "18,900 mi",
        "vin": "5YJ3E1EB5PF819302",
        "status": "Available on Lot",
        "color": "Midnight Silver",
        "transmission": "Electric Drive",
        "image_url": "https://images.unsplash.com/photo-1560958089-b8a1929cea89?w=800&auto=format&fit=crop&q=80",
        "details_url": "/inventory/2023-tesla-model3-lr",
    },
    {
        "year": 2019,
        "make": "Toyota",
        "model": "Camry",
        "trim": "SE Sedan",
        "price": 19450,
        "mileage": "48,300 mi",
        "vin": "4T1B11HK5KU892019",
        "status": "Available on Lot",
        "color": "Midnight Black",
        "transmission": "8-Speed Automatic",
        "image_url": "https://images.unsplash.com/photo-1621007947382-bb3c3994e3fb?w=800&auto=format&fit=crop&q=80",
        "details_url": "/inventory/2019-toyota-camry-se",
    },
]


class DealershipService:
    def __init__(self, db: AsyncIOMotorDatabase | None = None, *, simulation: bool = False) -> None:
        self.db = db
        self.simulation = simulation

    async def search_inventory(
        self,
        query: str,
        organization_id: str | None = None,
        website_url: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search dealership inventory by make, model, year, or keywords."""
        query_clean = (query or "").strip().lower()
        tokens = re.findall(r"[^\W_]+", query_clean)
        tokens = [word for word in tokens if word not in {"a", "an", "the", "car", "cars", "vehicle", "vehicles", "find", "looking", "for"}]
        if self.simulation:
            return [row for row in DEFAULT_DEALERSHIP_INVENTORY if self._matches(row, tokens)][:5]

        # 1. Check custom inventory in MongoDB if present
        if self.db is not None and organization_id:
            try:
                escaped_tokens = [re.escape(t.strip()) for t in tokens if t and t.strip()]
                regex_pattern = "|".join(escaped_tokens) or ".*"
                cursor = self.db.dealership_inventory.find(
                    {
                        "organization_id": organization_id,
                        "$or": [
                            {"name": {"$regex": regex_pattern, "$options": "i"}},
                            {"year": {"$regex": regex_pattern, "$options": "i"}},
                            {"vin": {"$regex": regex_pattern, "$options": "i"}},
                            {"make": {"$regex": regex_pattern, "$options": "i"}},
                            {"model": {"$regex": regex_pattern, "$options": "i"}},
                            {"trim": {"$regex": regex_pattern, "$options": "i"}},
                        ],
                    }
                ).limit(100)
                custom_items = await cursor.to_list(length=100)
                if custom_items:
                    matches = [item for item in custom_items if self._matches(item, tokens) and str(item.get("status", "")).lower() not in {"sold", "unavailable", "inactive"}]
                    for item in matches:
                        item["id"] = str(item.pop("_id", ""))
                        item["source"] = "organization_inventory"
                    if matches:
                        return matches[:5]
            except Exception:
                logger.warning("Error querying db.dealership_inventory", exc_info=True)

        # Only use the business's actual published structured listings.
        if website_url:
            scraped = await self._scrape_dealership_website(website_url, tokens)
            if scraped:
                return scraped
        return []

    @staticmethod
    def _matches(car: dict, tokens: list[str]) -> bool:
        text = " ".join(str(car.get(key) or "") for key in ("name", "year", "make", "model", "trim", "vin")).casefold()
        return all(token in text for token in tokens)

    async def _scrape_dealership_website(self, url: str, tokens: list[str]) -> list[dict[str, Any]] | None:
        from .vehicle_inventory import read_website_inventory
        rows = await read_website_inventory(url)
        return [row for row in rows if self._matches(row, tokens)][:5]

    async def confirm_test_drive(
        self,
        *,
        user_id: str,
        customer_name: str,
        customer_phone: str,
        date_str: str,
        time_str: str,
        vehicle: dict[str, Any],
        business_name: str = "Dealership",
        dealership_phone: str | None = None,
    ) -> dict[str, Any]:
        """Dispatches automated MMS confirmation with car picture & price and logs note in CRM."""
        car_title = vehicle.get("name") or " ".join(str(vehicle.get(key) or "") for key in ("year", "make", "model", "trim")).strip()
        price_str = f"{vehicle.get('currency') or 'USD'} {vehicle['price']}" if vehicle.get("price") is not None else "Price to be confirmed by the sales team"
        image_url = vehicle.get("image_url")

        confirmation_sms = (
            f"Hi {customer_name}! Your test drive for the {car_title} ({price_str}) "
            f"at {business_name} is confirmed for {date_str} at {time_str}. "
            + (f"Vehicle details: {vehicle['details_url']}. " if vehicle.get("details_url") else "")
            + (f"Vehicle photo: {image_url}. " if image_url else "")
            + "Please remember to bring your valid driver's license and proof of insurance."
        )

        sent = False
        message_id = None
        error = None
        try:
            from .appointment_notifications import AppointmentNotifier
            notifier = AppointmentNotifier(self.db)
            org_id = await notifier._resolve_organization_id(user_id)
            if await notifier._sms_allowed(user_id, org_id, customer_phone, customer_name, confirmation_sms):
                if image_url:
                    from .vehicle_inventory import assert_public_destination
                    import asyncio
                    await asyncio.to_thread(assert_public_destination, image_url)
                thread, contact_id = await notifier._sms_thread(user_id, org_id, customer_phone, customer_name)
                message = await notifier.create_message(user_id, {
                    "conversation_id": thread, "contact_id": contact_id, "platform": "sms", "direction": "outbound",
                    "content": confirmation_sms, "automated": True, "_await_delivery": True,
                    "attachments": [{"type": "image", "url": image_url}] if image_url else [],
                })
                sent = message.get("status") != "failed"
                message_id = message.get("id")
                error = message.get("delivery_error")
            else:
                error = "Vehicle confirmation requires approval or SMS is disabled."
        except Exception as exc:
            logger.warning("Could not dispatch live test drive MMS: %s", exc)
            error = "Vehicle confirmation could not be sent. The booking is still saved."

        # Record activity in GoCustify CRM
        if self.db is not None and user_id:
            try:
                team_ids = await resolve_team_user_ids(self.db, user_id)
                now = utc_now()
                # Update or create contact record
                await self.db.contacts.update_one(
                    {"phone": customer_phone, "user_id": {"$in": team_ids}},
                    {
                        "$setOnInsert": {
                            "name": customer_name,
                            "phone": customer_phone,
                            "user_id": user_id,
                            "tags": ["Dealership Lead", "Test Drive"],
                            "created_at": now,
                        },
                        "$push": {
                            "activities": {
                                "type": "test_drive_booked",
                                "vehicle": car_title,
                                "price": price_str,
                                "scheduled_at": f"{date_str} {time_str}",
                                "timestamp": now,
                                "note": f"Test drive scheduled for {car_title} ({price_str}) at {date_str} {time_str}. Vehicle confirmation {'accepted by provider' if sent else 'not sent'}.",
                            }
                        },
                        "$set": {"updated_at": now},
                    },
                    upsert=True,
                )
            except Exception:
                logger.exception("Failed to log test drive lead in CRM")

        return {
            "status": "confirmed",
            "vehicle": car_title,
            "price": price_str,
            "scheduled_time": f"{date_str} {time_str}",
            "customer_phone": customer_phone,
            "mms_dispatched": sent,
            "message_id": message_id,
            "delivery_error": error,
            "image_url": image_url,
            "sms_summary": confirmation_sms,
        }
