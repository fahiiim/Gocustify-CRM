"""Private voice recordings; providers get narrowly scoped, expiring fetch URLs."""
import asyncio
from datetime import timedelta
from pathlib import Path
import shutil
import subprocess
import tempfile

from bson import ObjectId
from bson.errors import InvalidId
from jose import jwt, JWTError
from app.core.config import settings
from app.core.exceptions import AppException
from app.services.media_storage_service import MediaStorageService, private_media_root
from app.services.smartflow._base import SmartFlowBase
from app.utils.helpers import utc_now


def encode_mp3(data, mime):
    mime = (mime or "").split(";")[0]
    if mime in {"audio/mpeg", "audio/mp3"} and (data.startswith(b"ID3") or (len(data) > 1 and data[0] == 255 and data[1] & 224 == 224)):
        return data
    signatures = {"audio/webm": b"\x1aE\xdf\xa3", "audio/ogg": b"OggS", "audio/wav": b"RIFF", "audio/x-wav": b"RIFF"}
    valid = (mime in signatures and data.startswith(signatures[mime])) or (mime in {"audio/mp4", "audio/m4a"} and data[4:8] == b"ftyp")
    if not valid:
        raise AppException(415, "INVALID_VOICE_RECORDING", "Upload a valid audio recording.")
    binary = shutil.which("ffmpeg")
    if not binary:
        raise AppException(503, "VOICE_ENCODER_NOT_CONFIGURED", "The server needs FFmpeg to send recordings. Install the production image's dependencies.")
    with tempfile.TemporaryDirectory(prefix="gocustify-voice-") as folder:
        source, target = Path(folder) / "input", Path(folder) / "voice.mp3"
        source.write_bytes(data)
        try:
            subprocess.run([binary, "-nostdin", "-v", "error", "-i", str(source), "-vn", "-t", "120", "-codec:a", "libmp3lame", "-b:a", "64k", str(target)],
                           check=True, timeout=30, capture_output=True)
        except (subprocess.SubprocessError, OSError) as exc:
            raise AppException(422, "VOICE_ENCODING_FAILED", "The recording could not be converted. Record it again.") from exc
        return target.read_bytes()


class VoiceNoteService(SmartFlowBase):
    async def send(self, user_id, conversation_id, data, mime):
        conversation = await self._get_accessible_conversation(user_id, conversation_id, "CONVERSATION_NOT_FOUND")
        if conversation.get("platform") not in {"facebook_messenger", "instagram"}:
            raise AppException(422, "VOICE_CHANNEL_UNSUPPORTED", "Select a Facebook or Instagram conversation for this recording.")
        if not data or len(data) > settings.MEDIA_MAX_UPLOAD_BYTES:
            raise AppException(413, "VOICE_RECORDING_SIZE", "The recording is empty or exceeds the upload limit.")
        audio = await asyncio.to_thread(encode_mp3, data, mime)
        stored = await asyncio.to_thread(MediaStorageService().store_file, owner_id=user_id, folder="message_attachments",
            file_bytes=audio, content_type="audio/mpeg", filename="voice.mp3", label="Voice recording")
        await self.db.voice_note_uploads.insert_one({"user_id": user_id, "private_url": stored.url,
            "filename": stored.filename, "created_at": utc_now()})
        from app.services.smartflow.conversation_service import ConversationService
        result = await ConversationService(self.db).create_message(user_id, {"conversation_id": conversation_id,
            "platform": conversation["platform"], "direction": "outbound", "content": "[Voice message]",
            "attachments": [{"type": "audio", "url": stored.url, "content_type": "audio/mpeg"}], "_await_delivery": True})
        if result.get("status") == "failed":
            raise AppException(502, "VOICE_DELIVERY_FAILED", result.get("delivery_error") or "The voice message was rejected.")
        return result

    async def provider_url(self, user_id, url):
        if settings.SECRET_KEY == "change-this-in-production":
            raise AppException(503, "SIGNING_KEY_NOT_CONFIGURED", "Configure a private server signing key before sending voice recordings.")
        team = await self._resolve_team_user_ids(user_id)
        row = await self.db.voice_note_uploads.find_one({"user_id": {"$in": team}, "private_url": url})
        if not row:
            raise AppException(403, "VOICE_UPLOAD_NOT_ACCESSIBLE", "Use a recording uploaded by your business.")
        token = jwt.encode({"aud": "voice-media", "file_id": str(row["_id"]), "exp": utc_now() + timedelta(minutes=10)},
                           settings.SECRET_KEY, algorithm=settings.ALGORITHM)
        return f"{settings.PUBLIC_BACKEND_URL.rstrip('/')}{settings.API_V1_PREFIX}/smartflow/voice-media/{token}"

    async def resolve_token(self, token):
        if settings.SECRET_KEY == "change-this-in-production":
            raise AppException(503, "SIGNING_KEY_NOT_CONFIGURED", "Configure a private server signing key before accessing voice recordings.")
        try:
            payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM], audience="voice-media")
            file_id = ObjectId(payload["file_id"])
        except (JWTError, KeyError, ValueError, TypeError, InvalidId) as exc:
            raise AppException(403, "VOICE_MEDIA_EXPIRED", "This media link is invalid or expired.") from exc
        row = await self.db.voice_note_uploads.find_one({"_id": file_id})
        if not row:
            raise AppException(404, "VOICE_MEDIA_NOT_FOUND", "The recording was not found.")
        owner = MediaStorageService._safe_path_part(row["user_id"], "owner")
        name = MediaStorageService._safe_path_part(row["filename"], "filename")
        path = private_media_root() / "message_attachments" / owner / name
        if not path.is_file():
            raise AppException(404, "VOICE_MEDIA_NOT_FOUND", "The recording was not found.")
        return path
