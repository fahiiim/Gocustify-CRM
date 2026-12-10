"""Verify that the configured voice engine can produce audio before dialing."""
import asyncio
import json
from contextlib import suppress

from app.core.config import settings
from app.core.exceptions import AppException
from app.services.gocustify_ai_service import GoCustifyAIService
from app.services.openai_errors import openai_error
from app.services.smartflow.ai_call_settings_service import AICallSettingsService


async def assert_ai_voice_available(db, user_id: str) -> None:
    """One bounded, short provider check; never place a phone call on a failed check.

    Probe the selected engine itself. A valid key/model listing does not establish
    that billing allows audio generation. No caller data is sent in this check.
    """
    if not settings.OPENAI_API_KEY:
        raise AppException(503, "AI_NOT_CONFIGURED", "OpenAI is not configured on this server.")
    service = AICallSettingsService(db)
    organization_id = await service._resolve_organization_id(user_id)
    config = await service.get_settings_for_organization(organization_id)
    ai = GoCustifyAIService()
    socket = None
    stream = None
    try:
        async with asyncio.timeout(8):
            if config.get("voice_engine") == "classic":
                stream = ai.synthesize_speech_stream("Hello.", config.get("voice_id"))
                async for chunk in stream:
                    if chunk:
                        return
            else:
                from app.services.realtime_receptionist import open_openai_socket, audio_session_config, RealtimeReceptionist

                preset = ai._resolve_voice_preset(config.get("voice_id"))
                socket = await open_openai_socket()
                await socket.send(json.dumps({"type": "session.update", "session": {
                    "type": "realtime", "model": settings.OPENAI_REALTIME_MODEL,
                    "instructions": "Say Hello in English.", "output_modalities": ["audio"],
                    "audio": audio_session_config(preset["provider_voice"]),
                }}))
                await RealtimeReceptionist._await_session_ready(socket)
                await socket.send(json.dumps({"type": "response.create"}))
                while True:
                    event = json.loads(await socket.recv())
                    if event.get("type") == "response.output_audio.delta" and event.get("delta"):
                        return
                    if event.get("type") == "error":
                        raise openai_error(error=event.get("error") or {})
                    if event.get("type") == "response.done":
                        response = event.get("response") or {}
                        if response.get("status") == "failed":
                            raise openai_error(error=(response.get("status_details") or {}).get("error") or {})
                        break
        raise AppException(503, "AI_VOICE_UNAVAILABLE", "AI voice could not produce audio. No phone call was placed. Please contact the account owner.")
    except AppException:
        raise
    except Exception as exc:
        raise openai_error(exc) from exc
    finally:
        with suppress(Exception):
            async with asyncio.timeout(1):
                if stream is not None:
                    await stream.aclose()
                if socket is not None:
                    await socket.close()
