import logging
import httpx
from fastapi import HTTPException, UploadFile
from app.core.config import app_settings

logger = logging.getLogger(__name__)

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"

# Sarvam statuses that describe a problem with the caller's audio or request rate,
# so the caller can act on them. Any other failure (a bad or expired API key, a
# wrong URL, a Sarvam outage) is this server's problem and becomes 502, so a Sarvam
# 401/403 is never mistaken for the caller's own session failing.
_PASS_THROUGH_STATUSES = frozenset({400, 413, 415, 422, 429})


class VoiceService:
    def __init__(self):
        self.api_key = app_settings.SARVAM_API_KEY
        self.client = httpx.AsyncClient(timeout=60.0)

    async def transcribe_audio(self, audio_file: UploadFile) -> str:
        """Transcribe audio using Sarvam Saaras v3."""
        if not self.api_key:
            raise HTTPException(status_code=500, detail="SARVAM_API_KEY not configured")

        try:
            response = await self.client.post(
                SARVAM_STT_URL,
                headers={"api-subscription-key": self.api_key},
                data={"model": "saaras:v3", "mode": "transcribe"},
                files={
                    "file": (
                        audio_file.filename or "audio.webm",
                        audio_file.file,
                        audio_file.content_type or "audio/webm",
                    )
                },
            )
        except httpx.HTTPError as e:
            logger.error("Sarvam request failed: %s", e, exc_info=True)
            raise HTTPException(status_code=502, detail="Transcription service unreachable")

        if response.status_code != 200:
            logger.error("Sarvam returned %s: %s", response.status_code, response.text)
            status = (
                response.status_code
                if response.status_code in _PASS_THROUGH_STATUSES
                else 502
            )
            raise HTTPException(status_code=status, detail="Transcription failed")

        try:
            payload = response.json()
        except ValueError:
            logger.error("Sarvam returned a body that is not JSON: %s", response.text[:500])
            raise HTTPException(status_code=502, detail="Transcription failed")

        transcript = payload.get("transcript") if isinstance(payload, dict) else None
        return transcript if isinstance(transcript, str) else ""


voice_service = VoiceService()
