from __future__ import annotations

from app.tests.test_team_direct_messaging import _signup, _same_org


def test_event_serialization_protects_participants_and_online_link(client, mock_db):
    headers, user_id = _signup(client, mock_db, "event-host@example.com", "Host Person")
    stranger_headers, stranger_id = _signup(client, mock_db, "event-stranger@example.com", "Stranger Person")
    _same_org(mock_db, user_id, stranger_id)

    create_res = client.post(
        "/api/v1/events",
        headers=headers,
        json={
            "title": "Secret Strategy Meeting",
            "onlineLink": "https://meet.google.com/xyz-abc",
            "date": "2026-12-01",
            "time": "14:00",
            "endTime": "15:00",
            "category": "Strategy",
        },
    )
    assert create_res.status_code == 201
    event_id = create_res.json()["data"]["id"]

    # Stranger lists events: participants array must be omitted and onlineLink must be None
    stranger_list = client.get("/api/v1/events", headers=stranger_headers)
    assert stranger_list.status_code == 200
    events = stranger_list.json()["data"]
    target = next(e for e in events if e["id"] == event_id)
    assert "participants" not in target
    assert target["onlineLink"] is None
    assert target["joined"] is False

    # Host lists events: onlineLink must be available to the creator
    host_list = client.get("/api/v1/events", headers=headers)
    assert host_list.status_code == 200
    host_target = next(e for e in host_list.json()["data"] if e["id"] == event_id)
    assert host_target["onlineLink"] == "https://meet.google.com/xyz-abc"


def test_event_list_pagination_support(client, mock_db):
    headers, user_id = _signup(client, mock_db, "event-page@example.com", "Page Host")

    for i in range(3):
        client.post(
            "/api/v1/events",
            headers=headers,
            json={
                "title": f"Paged Event {i}",
                "date": f"2026-12-0{i+1}",
                "time": "10:00",
            },
        )

    # Without pagination params -> returns list
    flat_res = client.get("/api/v1/events", headers=headers)
    assert flat_res.status_code == 200
    assert isinstance(flat_res.json()["data"], list)

    # With pagination params -> returns dict with items, total, page, pages
    paged_res = client.get("/api/v1/events", headers=headers, params={"page": 1, "limit": 2})
    assert paged_res.status_code == 200
    data = paged_res.json()["data"]
    assert isinstance(data, dict)
    assert "items" in data
    assert len(data["items"]) == 2
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["pages"] == 2


def test_notification_settings_rejects_unknown_fields(client, mock_db):
    headers, _ = _signup(client, mock_db, "notify-user@example.com", "Notify User")

    # Valid supported fields
    valid_res = client.patch(
        "/api/v1/smartflow/settings/notifications",
        headers=headers,
        json={"sound": False, "vibrate": True},
    )
    assert valid_res.status_code == 200

    # Unknown field must return 422 Unprocessable Entity
    invalid_res = client.patch(
        "/api/v1/smartflow/settings/notifications",
        headers=headers,
        json={"sound": False, "unknown_unsupported_key": True},
    )
    assert invalid_res.status_code == 422


def test_support_message_with_explicit_session_id(client, mock_db):
    headers, _ = _signup(client, mock_db, "support-user@example.com", "Support User")

    session_res = client.post(
        "/api/v1/smartflow/support/session",
        headers=headers,
        json={"topic": "billing"},
    )
    assert session_res.status_code == 200
    session_id = session_res.json()["data"]["id"]

    msg_res = client.post(
        "/api/v1/smartflow/support/messages",
        headers=headers,
        json={"session_id": session_id, "content": "Need help with billing invoice"},
    )
    assert msg_res.status_code == 201
    assert msg_res.json()["data"]["session_id"] == session_id


def test_outbound_call_notes_unification(client, mock_db, monkeypatch):
    headers, _ = _signup(client, mock_db, "outbound-notes@example.com", "Outbound User")
    from app.services.call_service import CallService
    from app.core.config import settings

    monkeypatch.setattr(settings, "TELNYX_PHONE_NUMBER", "+15550000000")
    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)

    captured_call_log_id = []

    async def fake_initiate(self, *, to_number: str, from_number: str | None, user_id: str, call_log_id: str) -> dict:
        captured_call_log_id.append(call_log_id)
        return {"sid": "v2:test-notes-sid", "status": "queued", "to": to_number, "from": from_number}

    monkeypatch.setattr(CallService, "initiate_outbound_call", fake_initiate)

    # Client submits 'notes' instead of 'script_notes'
    res = client.post(
        "/api/v1/smartflow/calls/outbound",
        headers=headers,
        json={
            "phone_number": "+15551234567",
            "notes": "Patient needs appointment follow-up notes",
        },
    )
    assert res.status_code == 201
    call_log = res.json()["data"]["call_log"]
    assert call_log["script_notes"] == "Patient needs appointment follow-up notes"
    assert call_log["notes"] == "Patient needs appointment follow-up notes"


def test_custom_greeting_placeholders_are_resolved(mock_db):
    import asyncio
    from bson import ObjectId
    from app.services.ai_phone_agent import AIPhoneAgent
    from app.services.gocustify_ai_service import GoCustifyAIService
    from app.services.smartflow_service import SmartFlowService

    async def _run():
        flow_service = SmartFlowService(mock_db)
        owner_oid = ObjectId()
        owner_id = str(owner_oid)
        await mock_db.business_profiles.insert_one({"user_id": owner_id, "business_name": "Neurogebra"})
        await mock_db.users.insert_one({"_id": owner_oid, "organization_id": "org-greet"})
        await mock_db.organizations.insert_one(
            {
                "organization_id": "org-greet",
                "ai_call_settings": {
                    "greeting_inbound": "Thank you for calling {business}. How can I help?",
                    "greeting_outbound": "Hi {first_name}, this is {business} reminding you about your appointment on {date} at {time}.",
                },
            }
        )

        # Inbound without caller name
        inbound_agent = AIPhoneAgent("call-in-1", GoCustifyAIService(), flow_service)
        inbound_agent.user_id = owner_id
        inbound_text = await inbound_agent._compose_greeting_text()
        assert "{business}" not in inbound_text
        assert "Thank you for calling Neurogebra." in inbound_text

        # Outbound without contact or appointment -> falls back naturally without curly braces
        outbound_agent = AIPhoneAgent("call-out-1", GoCustifyAIService(), flow_service)
        outbound_agent.user_id = owner_id
        outbound_agent.is_outbound = True
        outbound_text = await outbound_agent._compose_greeting_text()
        assert "{" not in outbound_text and "}" not in outbound_text
        assert "Hi there, this is Neurogebra" in outbound_text

    asyncio.run(_run())


def test_early_hangup_prevents_stuck_ringing_call_log(client, mock_db, monkeypatch):
    import asyncio, json
    from app.api.v1.endpoints import calls as calls_endpoint
    from app.core.config import settings
    from app.services.call_service import CallService

    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)

    answered_calls: list[str] = []

    async def fake_answer(self, call_control_id: str, **kwargs):
        answered_calls.append(call_control_id)
        return True

    monkeypatch.setattr(CallService, "answer_call", fake_answer)
    calls_endpoint._recently_ended_calls.clear()

    hangup_payload = json.dumps(
        {
            "data": {
                "event_type": "call.hangup",
                "payload": {
                    "call_control_id": "v3:early-hangup-1",
                    "direction": "incoming",
                    "hangup_cause": "originator_cancel",
                },
            }
        }
    )
    assert client.post("/api/v1/calls/webhook", content=hangup_payload).status_code == 200

    init_payload = json.dumps(
        {
            "data": {
                "event_type": "call.initiated",
                "payload": {
                    "call_control_id": "v3:early-hangup-1",
                    "direction": "incoming",
                    "from": "+17865550101",
                    "to": "+19995550199",
                },
            }
        }
    )
    assert client.post("/api/v1/calls/webhook", content=init_payload).status_code == 200

    assert answered_calls == []
    log = asyncio.run(mock_db.call_logs.find_one({"twilio_call_sid": "v3:early-hangup-1"}))
    assert log is not None
    assert log["status"] != "ringing"


def test_outbound_bypass_quiet_hours_schema():
    from app.schemas.smartflow.calls import OutboundCallRequest

    req = OutboundCallRequest(phone_number="+12125550123", bypass_quiet_hours=True)
    assert req.bypass_quiet_hours is True
    default_req = OutboundCallRequest(phone_number="+12125550123")
    assert default_req.bypass_quiet_hours is False


def test_realtime_duplicate_booking_in_same_call_returns_existing_booking(mock_db, monkeypatch):
    import asyncio
    from app.services.realtime_receptionist import RealtimeReceptionist
    from app.services.gocustify_ai_service import GoCustifyAIService
    from app.services.smartflow_service import SmartFlowService

    async def _run():
        flow_service = SmartFlowService(mock_db)
        receptionist = RealtimeReceptionist("call-dup-1", GoCustifyAIService(), flow_service)
        receptionist.user_id = "guest"
        receptionist.caller_phone = "+12813849905"

        calls = 0

        class FakeAppointments:
            async def book(self, *args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return {
                        "outcome": "booked",
                        "when": "Wed Dec 2 at 2:00 PM",
                        "appointment_id": "appt-1",
                        "reason": None,
                    }
                return {"outcome": "unavailable", "reason": "That time is not available."}

        monkeypatch.setattr(receptionist, "_appointments", lambda: FakeAppointments())

        first = await receptionist._tool_book_appointment(
            date="2026-12-02",
            time="14:00",
            first_name="Mahmoud",
            last_name="Abdelkader",
            caller_confirmed=True,
        )
        second = await receptionist._tool_book_appointment(
            date="2026-12-02",
            time="14:00",
            first_name="Mahmoud",
            last_name="Abdelkader",
            caller_confirmed=True,
        )
        assert first["outcome"] == "booked"
        assert second["outcome"] == "booked"
        assert second["appointment_id"] == "appt-1"
        assert second.get("already_booked_on_this_call") is True
        assert calls == 1

    asyncio.run(_run())


def test_realtime_instructions_require_caller_name_readback(mock_db):
    import asyncio
    from app.services.realtime_receptionist import RealtimeReceptionist, TOOLS
    from app.services.gocustify_ai_service import GoCustifyAIService
    from app.services.smartflow_service import SmartFlowService

    async def _run():
        flow_service = SmartFlowService(mock_db)
        receptionist = RealtimeReceptionist("call-name-readback", GoCustifyAIService(), flow_service)
        instructions = await receptionist.build_instructions()
        assert "caller's full name" in instructions

    asyncio.run(_run())
    book_tool = next(t for t in TOOLS if t["name"] == "book_appointment")
    assert "caller's full name" in book_tool["parameters"]["properties"]["caller_confirmed"]["description"]


def test_appointment_notifier_uses_business_profile_name(mock_db):
    import asyncio
    from bson import ObjectId
    from app.services.smartflow.appointment_notifications import AppointmentNotifier

    async def _run():
        owner_oid = ObjectId()
        owner_id = str(owner_oid)
        await mock_db.users.insert_one({"_id": owner_oid, "full_name": "Mabdel Co.", "organization_id": "org-notif"})
        await mock_db.organizations.insert_one({"organization_id": "org-notif"})
        await mock_db.business_profiles.insert_one({"user_id": owner_id, "business_name": "Neurogebra"})

        notifier = AppointmentNotifier(mock_db)
        owner = await mock_db.users.find_one({"_id": owner_oid})
        org = await mock_db.organizations.find_one({"organization_id": "org-notif"})
        name = await notifier._resolve_business_name(owner_id, owner, org, fallback="Your appointment")
        assert name == "Neurogebra"

    asyncio.run(_run())


def test_telnyx_sms_webhook_marks_carrier_rejected_message_failed(client, mock_db, monkeypatch):
    import asyncio, json
    from app.core.config import settings

    monkeypatch.setattr(settings, "TELNYX_VALIDATE_SIGNATURE", False)

    async def _seed():
        await mock_db.messages.insert_one(
            {
                "user_id": "u1",
                "platform": "sms",
                "direction": "outbound",
                "content": "Confirmed",
                "status": "sent",
                "provider_message_id": "msg-telnyx-40010",
            }
        )

    asyncio.run(_seed())

    webhook_payload = json.dumps(
        {
            "data": {
                "event_type": "message.finalized",
                "payload": {
                    "id": "msg-telnyx-40010",
                    "errors": [{"code": "40010", "title": "Not 10DLC registered"}],
                    "to": [{"phone_number": "+12813849905", "status": "delivery_failed"}],
                },
            }
        }
    )
    res = client.post("/webhooks/telnyx/sms", content=webhook_payload)
    assert res.status_code == 200

    msg = asyncio.run(mock_db.messages.find_one({"provider_message_id": "msg-telnyx-40010"}))
    assert msg["status"] == "failed"
    assert "40010" in msg["delivery_error"]
