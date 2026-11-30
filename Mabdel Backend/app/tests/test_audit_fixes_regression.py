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
