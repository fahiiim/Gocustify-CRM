"""Client-reported call, billing, language and dealership regressions; no live APIs."""
from __future__ import annotations

import asyncio
import json
import socket
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.api.v1.endpoints import calls
from app.core.config import settings
from app.core.exceptions import AppException
from app.services.call_service import CallService
from app.services.gocustify_ai_service import GoCustifyAIService
from app.services.smartflow.appointment_notifications import AppointmentNotifier
from app.services.smartflow.appointment_service import AppointmentService
from app.services.smartflow.calendar_service import CalendarService
from app.services.smartflow.dealership_service import DealershipService
from app.services.smartflow import vehicle_inventory
from app.services.smartflow_service import SmartFlowService
from app.services.telnyx_provisioning_service import TelnyxProvisioningService
from app.tests.test_payment_link import _invoice_document
from app.tests.test_realtime_receptionist import FakeOpenAI, _receptionist


def owner(db, **overrides):
    async def seed():
        uid = str((await db.users.insert_one({"role": "owner"})).inserted_id)
        await db.users.update_one({"_id": ObjectId(uid)}, {"$set": {"organization_id": uid}})
        await db.organizations.insert_one({"organization_id": uid, "business_name": "Client Test Business",
            "telnyx_phone_number": "+12025550111", "ai_call_settings": overrides,
            "business_hours": {"timezone": "America/Chicago", "days": [0, 1, 2, 3, 4], "start_hour": 9, "end_hour": 17, "slot_minutes": 60}})
        await db.call_logs.insert_one({"user_id": uid, "twilio_call_sid": "call-rt"})
        return uid
    return asyncio.run(seed())


def test_slow_carrier_answer_does_not_block_other_call_processing(monkeypatch):
    events = []
    def answer(*args, **kwargs):
        time.sleep(0.05)
        events.append("carrier-returned")
    svc = CallService()
    monkeypatch.setattr(svc, "_client", lambda: SimpleNamespace(calls=SimpleNamespace(actions=SimpleNamespace(answer=answer))))
    async def run():
        async def other_call():
            await asyncio.sleep(0.005)
            events.append("other-call-processed")
        await asyncio.gather(svc.answer_call("test-call", record_calls=False), other_call())
    asyncio.run(run())
    assert events == ["other-call-processed", "carrier-returned"]


def test_ai_connection_is_prewarmed_before_carrier_answer(mock_db, monkeypatch):
    uid = owner(mock_db)
    events = []
    async def warm(*args, **kwargs):
        events.append("warm")
    async def answer(*args, **kwargs):
        events.append("answer")
        return True
    monkeypatch.setattr(calls, "_prewarm_ai_session", warm)
    # Patch the class so teardown does not leave a bound method shadowing later
    # tests' provider substitutes on the shared endpoint service instance.
    monkeypatch.setattr(CallService, "answer_call", answer)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "isolated-test-key")
    asyncio.run(calls._answer_with_ai_permission("call-rt", SmartFlowService(mock_db)))
    assert events == ["warm", "answer"]


def test_concurrent_provisioning_orders_only_one_number(mock_db, monkeypatch):
    import app.services.telnyx_provisioning_service as provisioning
    orders = []
    def order(org, country):
        orders.append(org)
        time.sleep(0.03)
        return {"phone_number": "+12025550190", "phone_number_id": "pn-audit", "number_order_id": "order-audit"}
    monkeypatch.setattr(provisioning, "_provision_sync", order)
    async def run():
        results = await asyncio.gather(*[TelnyxProvisioningService(mock_db).provision_organization("concurrent-org", "") for _ in range(2)], return_exceptions=True)
        assert any(isinstance(item, dict) and item["telnyx_phone_number"] == "+12025550190" for item in results)
    asyncio.run(run())
    assert orders == ["concurrent-org"]


def test_suspended_number_is_reused_without_buying_another(mock_db, monkeypatch):
    uid = owner(mock_db)
    asyncio.run(mock_db.organizations.update_one({"organization_id": uid}, {"$set": {"telnyx_setup_status": "suspended"}}))
    import app.services.telnyx_provisioning_service as provisioning
    def forbidden(*args):
        pytest.fail("An existing number must never be re-ordered")
    monkeypatch.setattr(provisioning, "_provision_sync", forbidden)
    result = asyncio.run(TelnyxProvisioningService(mock_db).provision_organization(uid, uid))
    assert result["telnyx_phone_number"] == "+12025550111"


def test_uncertain_order_cannot_be_retried_as_a_new_purchase(mock_db, monkeypatch):
    import app.services.telnyx_provisioning_service as provisioning
    attempts = []
    def uncertain(*args):
        attempts.append(True)
        raise RuntimeError("Simulated timeout after order submission")
    monkeypatch.setattr(provisioning, "_provision_sync", uncertain)
    service = TelnyxProvisioningService(mock_db)
    with pytest.raises(AppException):
        asyncio.run(service.provision_organization("uncertain-org", ""))
    with pytest.raises(AppException) as error:
        asyncio.run(service.provision_organization("uncertain-org", ""))
    assert error.value.code == "PROVISIONING_IN_PROGRESS" and len(attempts) == 1


def test_english_arabic_menu_includes_both_choices_and_does_not_autoswitch(mock_db):
    uid = owner(mock_db, language="en", language_menu_enabled=True, language_menu=[{"digit": "1", "language": "en"}, {"digit": "2", "language": "ar"}])
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    async def run():
        greeting = await agent._compose_greeting_text()
        assert "For English, press 1" in greeting and "2" in greeting
        assert agent._adopt_language("ar") == "en"
        assert agent.set_language_from_digit("2")
        assert agent.language == "ar"
        assert agent._adopt_language("en") == "ar"
    asyncio.run(run())


def test_early_keypad_choice_is_buffered_until_persona_is_loaded(mock_db):
    from app.services.smartflow.ivr_engine import ivr_engine
    agent = _receptionist(mock_db, "guest", FakeOpenAI())
    calls.active_sessions["early-client-call"] = agent
    try:
        calls._handle_keypad_digit("early-client-call", "2")
        assert ivr_engine.get_buffered_digits("early-client-call") == ["2"]
    finally:
        calls.active_sessions.pop("early-client-call", None)


@pytest.mark.parametrize("industry", ["Dental Clinic", "Medical Clinic", "Law Firm", "Home Services (Plumbing, Electrical, HVAC)"])
def test_business_and_male_arabic_persona_are_grounded(mock_db, industry):
    uid = owner(mock_db, assistant_name="Adam", voice_id="male_warm", business_type=industry, language="ar")
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    agent.language = "ar"  # The caller selected Arabic, independently of the profile locale.
    agent.language_locked = True
    instructions = asyncio.run(agent.build_instructions())
    assert "Client Test Business" in instructions and industry in instructions
    assert "Adam" in instructions and "أنا المساعد الافتراضي" in instructions
    assert "never invent or translate it" in instructions


def test_formatted_phone_and_manual_contact_booking_can_be_found_and_rescheduled(mock_db, monkeypatch):
    uid = owner(mock_db)
    monkeypatch.setattr(CallService, "send_sms", AsyncMock(return_value={"id": "manual-booking-confirmation"}))
    monkeypatch.setattr(CalendarService, "_now", staticmethod(lambda tz: datetime(2026, 8, 17, 7, tzinfo=tz)))
    async def run():
        contact = (await mock_db.contacts.insert_one({"user_id": uid, "name": "Nadia Rahman", "phone": "(555) 123-0000"})).inserted_id
        event = (await mock_db.calendar_events.insert_one({"user_id": uid, "title": "Office visit", "starts_at": datetime(2026, 8, 18, 15),
            "ends_at": datetime(2026, 8, 18, 16), "contact_ids": [str(contact)], "meeting_mode": "offline", "status": "scheduled"})).inserted_id
        service = AppointmentService(mock_db)
        found = await service.find_upcoming(uid, "+15551230000")
        assert found["appointments"][0]["appointment_id"] == str(event)
        refused = await service.cancel(uid, appointment_id=str(event), phone="+15551230000")
        assert refused["outcome"] == "not_possible"
        moved = await service.reschedule(uid, appointment_id=str(event), phone="+15551230000", caller_name="Nadia Rahman", day="2026-08-18", time="14:00")
        assert moved["outcome"] == "rescheduled"
        assert (await mock_db.calendar_events.find_one({"_id": event}))["starts_at"].hour == 19
    asyncio.run(run())


def test_arabic_names_match_and_other_organizations_are_excluded(mock_db):
    uid = owner(mock_db)
    async def run():
        service = AppointmentService(mock_db)
        assert service._names_match("أحمد علي", "أحمد علي")
        await mock_db.calendar_events.insert_one({"user_id": "another-owner", "customer": {"phone": "+15551230000"}, "starts_at": datetime.now(timezone.utc) + timedelta(days=1)})
        assert (await service.find_upcoming(uid, "+15551230000"))["appointments"] == []
    asyncio.run(run())


def test_failed_reschedule_is_never_reported_as_action_success(mock_db):
    uid = owner(mock_db)
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    result = asyncio.run(agent.run_tool("reschedule_appointment", {"appointment_id": str(ObjectId()), "date": "2026-08-18", "time": "14:00", "caller_name": "Nadia", "caller_confirmed": True}))
    assert result["outcome"] == "not_possible" and result["status"] == "ACTION_FAILED"


def test_caller_reported_metlife_ppo_and_purpose_are_persisted(mock_db):
    uid = owner(mock_db)
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    result = asyncio.run(agent.run_tool("record_caller_details", {"purpose": "Book a dental cleaning", "insurance_carrier": "MetLife", "insurance_plan_type": "PPO"}))
    call = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "call-rt"}))
    assert result["saved"] is True
    assert call["caller_details"] == {"purpose": "Book a dental cleaning", "insurance": {"carrier": "MetLife", "plan_type": "PPO", "verification_status": "caller_reported"}}


def test_caller_lookup_never_confuses_a_crm_match_with_identity_or_insurance(mock_db):
    uid = owner(mock_db)
    asyncio.run(mock_db.contacts.insert_one({"user_id": uid, "name": "Private Caller Name", "phone": "(555) 123-0000"}))
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    context = asyncio.run(agent._caller_context())
    assert "CRM contact matches" in context and "Private Caller Name" not in context


def test_no_demo_stock_or_prices_are_returned_on_live_calls(mock_db):
    assert asyncio.run(DealershipService(mock_db).search_inventory("Toyota", organization_id="empty-org")) == []
    assert asyncio.run(DealershipService(None, simulation=True).search_inventory("Toyota"))


def test_structured_website_inventory_uses_actual_vehicle_price_and_photo():
    rows = vehicle_inventory.extract_vehicles([{"@graph": [{"@type": "Car", "name": "2024 Test Sedan", "brand": {"name": "Actual Brand"},
        "model": "Test Sedan", "image": "/photos/real-car.jpg", "offers": {"price": "21345", "priceCurrency": "USD", "availability": "https://schema.org/InStock"}, "url": "/inventory/test-sedan"}]}], "https://dealer.example/inventory")
    assert rows[0]["price"] == "21345" and rows[0]["image_url"] == "https://dealer.example/photos/real-car.jpg"
    assert rows[0]["make"] == "Actual Brand" and rows[0]["source"] == "business_website"


def test_website_inventory_follows_only_bounded_public_pages(monkeypatch):
    requested = []
    async def fetch(url):
        requested.append(url)
        if url.endswith("/inventory"):
            return '<script type="application/ld+json">{"@type":"Car","name":"Actual Car","offers":{"price":"12999"}}</script>', url
        return '<a href="/inventory">Stock</a><a href="http://127.0.0.1/inventory">Forbidden</a>', url
    monkeypatch.setattr(vehicle_inventory, "_fetch_page", fetch)
    rows = asyncio.run(vehicle_inventory.read_website_inventory("https://dealer.example/"))
    assert rows[0]["price"] == "12999"
    assert requested == ["https://dealer.example/", "https://dealer.example/inventory"]


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "https://169.254.169.254/", "https://localhost/", "file:///etc/passwd", "https://user:password@example.com/", "https://example.com:8080/"])
def test_unsafe_inventory_urls_are_rejected(url):
    with pytest.raises(ValueError):
        vehicle_inventory.validate_website_url(url)


def test_inventory_dns_resolving_to_private_addresses_is_rejected(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(ValueError):
        vehicle_inventory.assert_public_destination("https://dealer.example/")


def test_vehicle_confirmation_does_not_claim_a_failed_mms_was_sent(mock_db, monkeypatch):
    uid = owner(mock_db)
    async def fail(*args, **kwargs):
        raise AppException(502, "CARRIER_REJECTED", "Simulated carrier rejection")
    monkeypatch.setattr(CallService, "send_sms", fail)
    result = asyncio.run(DealershipService(mock_db).confirm_test_drive(user_id=uid, customer_name="Nadia", customer_phone="+15551230000",
        date_str="2026-08-18", time_str="10:00", vehicle={"name": "Actual vehicle", "price": 12000, "currency": "USD"}))
    assert result["status"] == "confirmed" and result["mms_dispatched"] is False
    assert result["delivery_error"]
    message = asyncio.run(mock_db.messages.find_one({"platform": "sms"}))
    assert message["status"] == "failed"


def test_payment_lookup_returns_actual_balance_but_never_sends_without_consent(mock_db, monkeypatch):
    uid = owner(mock_db)
    asyncio.run(mock_db.invoices.insert_one(_invoice_document(uid, client_phone="(555) 123-0000")))
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    result = asyncio.run(agent.run_tool("find_open_invoices", {"caller_name": "Nadia Rahman"}))
    assert result["invoices"][0]["amount"] == 150 and result["invoices"][0]["currency"] == "USD"
    denied = asyncio.run(agent.run_tool("send_payment_link", {"caller_name": "Nadia Rahman", "caller_confirmed": False}))
    assert denied["sent"] is False
    assert asyncio.run(mock_db.messages.count_documents({})) == 0
    assert asyncio.run(agent.run_tool("find_open_invoices", {"caller_name": "Different Person"}))["invoices"] == []


def test_payment_link_sms_failure_is_visible_and_does_not_mark_invoice_paid(mock_db, monkeypatch):
    from app.services.invoice_service import InvoiceService
    uid = owner(mock_db)
    asyncio.run(mock_db.invoices.insert_one(_invoice_document(uid, client_phone="+15551230000")))
    monkeypatch.setattr(InvoiceService, "create_payment_link", AsyncMock(return_value=SimpleNamespace(invoice_number="INV-0001", currency="USD", total_amount=150, payment_url="https://buy.stripe.com/test")))
    monkeypatch.setattr(CallService, "send_sms", AsyncMock(side_effect=AppException(502, "CARRIER_REJECTED", "Simulated provider failure")))
    result = asyncio.run(_receptionist(mock_db, uid, FakeOpenAI()).run_tool("send_payment_link", {"caller_name": "Nadia Rahman", "caller_confirmed": True}))
    assert result["sent"] is False and result["delivery_error"]
    assert asyncio.run(mock_db.invoices.find_one({}))["status"] == "sent"
    assert asyncio.run(mock_db.messages.find_one({}))["status"] == "failed"


def test_an_appointment_sms_failure_does_not_claim_provider_acceptance(mock_db, monkeypatch):
    uid = owner(mock_db)
    monkeypatch.setattr(CallService, "send_sms", AsyncMock(side_effect=AppException(502, "REJECTED", "Simulated rejection")))
    result = asyncio.run(AppointmentNotifier(mock_db).notify(uid, kind="booked", phone="+15551230000", name="Nadia", starts_at=datetime(2026, 8, 18, 15)))
    assert result is None
    assert asyncio.run(mock_db.messages.find_one({"platform": "sms"}))["status"] == "failed"


def test_test_drive_uses_real_inventory_and_business_before_sending_mms(mock_db, monkeypatch):
    uid = owner(mock_db, business_type="Car Dealership")
    asyncio.run(mock_db.dealership_inventory.insert_one({"organization_id": uid, "name": "2024 Actual Sedan", "make": "Actual", "model": "Sedan", "price": 21345, "currency": "USD", "image_url": "https://dealer.example/actual-car.jpg"}))
    monkeypatch.setattr(vehicle_inventory, "assert_public_destination", lambda url: None)
    monkeypatch.setattr(CalendarService, "_now", staticmethod(lambda tz: datetime(2026, 8, 17, 7, tzinfo=tz)))
    texts = []
    async def send(_service, **kwargs):
        texts.append(kwargs)
        return {"id": "mock-sms-accepted"}
    monkeypatch.setattr(CallService, "send_sms", send)
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    result = asyncio.run(agent.run_tool("schedule_test_drive", {"vehicle_query": "Actual Sedan", "date": "2026-08-18", "time": "10:00", "caller_name": "Nadia Rahman", "caller_confirmed": True}))
    assert result["outcome"] == "test_drive_scheduled" and result["mms_dispatched"] is True
    assert asyncio.run(mock_db.calendar_events.count_documents({"user_id": uid})) == 1
    assert any("21345" in text["message"] and "Client Test Business" in text["message"] for text in texts)
    assert all(text["from_number"] == "+12025550111" for text in texts)
    assert any(text.get("media_urls") == ["https://dealer.example/actual-car.jpg"] for text in texts)
    from app.services.realtime_receptionist import _derive_call_disposition
    assert _derive_call_disposition(agent.ai_actions) == "booked"


def test_test_drive_requiring_approval_stays_pending_without_a_confirmed_mms(mock_db, monkeypatch):
    from app.services.realtime_receptionist import _derive_call_disposition
    uid = owner(mock_db, business_type="Car Dealership")
    asyncio.run(mock_db.organizations.update_one({"organization_id": uid}, {"$set": {"require_meeting_approval": True}}))
    asyncio.run(mock_db.dealership_inventory.insert_one({"organization_id": uid, "name": "Actual Sedan", "model": "Sedan"}))
    monkeypatch.setattr(CalendarService, "_now", staticmethod(lambda tz: datetime(2026, 8, 17, 7, tzinfo=tz)))
    confirmation = AsyncMock()
    monkeypatch.setattr(DealershipService, "confirm_test_drive", confirmation)
    monkeypatch.setattr(CallService, "send_sms", AsyncMock(return_value={"id": "pending-request-sms"}))
    agent = _receptionist(mock_db, uid, FakeOpenAI())
    result = asyncio.run(agent.run_tool("schedule_test_drive", {"vehicle_query": "Sedan", "date": "2026-08-18", "time": "10:00", "caller_name": "Nadia", "caller_confirmed": True}))
    assert result["outcome"] == "pending" and result["status"] == "REQUIRES_HUMAN"
    assert result["mms_dispatched"] is False and confirmation.await_count == 0
    assert _derive_call_disposition(agent.ai_actions) == "pending_approval"
    assert asyncio.run(mock_db.calendar_events.count_documents({})) == 0


def test_repeated_payment_links_reuse_the_same_card_checkout(mock_db, monkeypatch):
    from app.services.invoice_service import InvoiceService
    from app.tests.test_payment_link import _connect_stripe
    uid = owner(mock_db)
    _, created = _connect_stripe(mock_db, uid, monkeypatch)
    invoice_id = str(asyncio.run(mock_db.invoices.insert_one(_invoice_document(uid, client_phone="+15551230000"))).inserted_id)
    service = InvoiceService(mock_db)
    first = asyncio.run(service.create_payment_link(uid, invoice_id))
    second = asyncio.run(service.create_payment_link(uid, invoice_id))
    assert first.payment_url == second.payment_url and len(created) == 1
    assert created[0]["payment_method_types"] == ["card"]


@pytest.mark.parametrize("payment_status", ["unpaid", "no_payment_required", None])
def test_unsettled_checkout_never_marks_an_outstanding_invoice_paid(client, mock_db, monkeypatch, payment_status):
    uid = owner(mock_db)
    invoice_id = str(asyncio.run(mock_db.invoices.insert_one(_invoice_document(uid, client_phone="+15551230000"))).inserted_id)
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", None)
    response = client.post("/api/v1/dashboard/webhooks/stripe", json={"type": "checkout.session.completed", "data": {"object": {"payment_status": payment_status, "metadata": {"type": "invoice_payment", "invoice_id": invoice_id}}}})
    assert response.status_code == 200
    assert asyncio.run(mock_db.invoices.find_one({"_id": ObjectId(invoice_id)}))["status"] == "sent"
