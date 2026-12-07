from __future__ import annotations

import asyncio
import pytest

from app.tests.test_realtime_receptionist import FakeCallControl, FakeOpenAI, _business, _receptionist


def _add_provider(mock_db, owner_id, name, role_title=None):
    asyncio.run(mock_db.providers.insert_one({"user_id": owner_id, "name": name, "role_title": role_title, "linked_user_id": None, "active": True}))


def _add_type(mock_db, owner_id, name, minutes):
    asyncio.run(mock_db.appointment_types.insert_one({"user_id": owner_id, "name": name, "duration_minutes": minutes, "active": True}))


def test_providers_and_types_appear_in_the_instructions_when_set_up(client, mock_db, monkeypatch):
    owner_id = _business(client, mock_db, monkeypatch, "recept-providers@example.com")
    _add_provider(mock_db, owner_id, "Dr. Smith", "Dentist")
    _add_type(mock_db, owner_id, "Cleaning", 45)
    agent = _receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl())
    instructions = asyncio.run(agent.build_instructions())
    assert "PROVIDERS: Dr. Smith (Dentist)" in instructions
    assert "APPOINTMENT TYPES: Cleaning (45 min)" in instructions
    assert "Ask which one the caller wants" in instructions


def test_no_providers_configured_adds_nothing_to_the_instructions(client, mock_db, monkeypatch):
    owner_id = _business(client, mock_db, monkeypatch, "recept-no-providers@example.com")
    agent = _receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl())
    instructions = asyncio.run(agent.build_instructions())
    assert "PROVIDERS" not in instructions
    assert "APPOINTMENT TYPES" not in instructions
    assert "Ask which one the caller wants" not in instructions


@pytest.mark.parametrize("permission,visible", [("ai_allowed", True), ("disabled", False), ("human_approval_required", False)])
def test_service_prices_are_saved_and_only_shared_when_pricing_is_allowed(client, mock_db, monkeypatch, permission, visible):
    from app.schemas.smartflow.receptionist import AppointmentTypeCreateRequest
    from app.services.smartflow.provider_service import ProviderService

    owner_id = _business(client, mock_db, monkeypatch, f"service-price-{permission}@example.com", ai_capabilities={"provide_pricing": permission})
    async def create():
        service = ProviderService(mock_db)
        saved = await service.create_appointment_type(owner_id, AppointmentTypeCreateRequest(name="Consultation", duration_minutes=45, price="$75").model_dump())
        assert saved["price"] == "$75" and saved["duration_minutes"] == 45
        return saved
    saved = asyncio.run(create())
    instructions = asyncio.run(_receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl()).build_instructions())
    assert ("configured price: $75" in instructions) is visible
    updated = asyncio.run(ProviderService(mock_db).update_appointment_type(owner_id, saved["id"], {"price": None, "active": False}))
    assert updated["price"] is None and updated["active"] is False


def test_the_book_appointment_tool_passes_the_provider_and_type_through(client, mock_db, monkeypatch):
    owner_id = _business(client, mock_db, monkeypatch, "recept-book-provider@example.com")
    _add_provider(mock_db, owner_id, "Dr. Smith")
    _add_type(mock_db, owner_id, "Cleaning", 45)
    agent = _receptionist(mock_db, owner_id, FakeOpenAI(), FakeCallControl())
    agent.caller_name = "Karim"

    result = asyncio.run(
        agent._tool_book_appointment(caller_confirmed=True, date="2026-08-18", time="10:00", first_name="Karim", provider="dr. smith", appointment_type="cleaning")
    )
    assert result["outcome"] == "booked", result
    event = asyncio.run(mock_db.calendar_events.find_one({}))
    assert event["provider_id"] is not None
    assert (event["ends_at"] - event["starts_at"]).total_seconds() == 45 * 60
    assert "Cleaning" in event["title"] and "Dr. Smith" in event["title"]
