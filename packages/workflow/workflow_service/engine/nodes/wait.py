import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 1800  # 30 minutes cap
PAUSE_THRESHOLD_SECONDS = 10  # 10 seconds — longer waits pause the run instead of sleeping


class PauseRequired(Exception):
    """Raised when wait duration exceeds PAUSE_THRESHOLD_SECONDS.
    The DAG executor catches this, saves state, and schedules a re-enqueue."""

    def __init__(self, resume_at: datetime) -> None:
        self.resume_at = resume_at
        super().__init__(f"pause until {resume_at.isoformat()}")


def _is_unset(value: Any) -> bool:
    """A parameter left blank in the editor, or an expression that resolved to nothing."""
    return value is None or (isinstance(value, str) and not value.strip())


def _parse_duration_seconds(value: Any) -> float:
    """Read ``durationMs`` as seconds. Accepts numbers and numeric text; negatives wait 0."""
    if isinstance(value, bool):
        raise ValueError(f"durationMs must be a number of milliseconds, got {value!r}")
    if isinstance(value, (int, float)):
        duration_ms = float(value)
    elif isinstance(value, str):
        try:
            duration_ms = float(value.strip())
        except ValueError:
            raise ValueError(f"durationMs must be a number of milliseconds, got {value!r}") from None
    else:
        raise ValueError(f"durationMs must be a number of milliseconds, got {value!r}")
    if not math.isfinite(duration_ms):
        raise ValueError(f"durationMs must be a finite number of milliseconds, got {value!r}")
    return max(0.0, duration_ms / 1000)


def _parse_resume_at(value: Any) -> datetime:
    """Read ``resumeAt`` as an aware UTC datetime. A time without an offset is taken as UTC."""
    if not isinstance(value, str):
        raise ValueError(f"resumeAt must be an ISO-8601 datetime string, got {value!r}")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"resumeAt must be an ISO-8601 datetime, got {value!r}") from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class WaitStepExecutor:
    async def execute(
        self, config: dict[str, Any], context: dict[str, Any]
    ) -> dict[str, Any]:
        duration_ms = config.get("durationMs")
        resume_at = config.get("resumeAt")

        now = datetime.now(timezone.utc)

        if not _is_unset(duration_ms):
            original_seconds = _parse_duration_seconds(duration_ms)
            try:
                target = datetime.fromtimestamp(now.timestamp() + original_seconds, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                raise ValueError(f"durationMs is too large, got {duration_ms!r}") from None
            wait_seconds = min(original_seconds, MAX_WAIT_SECONDS)
        elif not _is_unset(resume_at):
            target = _parse_resume_at(resume_at)
            delta = (target - now).total_seconds()
            wait_seconds = max(0, min(delta, MAX_WAIT_SECONDS))
        else:
            wait_seconds = 0
            target = now

        if wait_seconds > PAUSE_THRESHOLD_SECONDS:
            logger.info(
                "WAIT step requires pause for %.1f seconds (resume_at=%s)",
                wait_seconds,
                target.isoformat(),
            )
            raise PauseRequired(resume_at=target)

        logger.info("WAIT step sleeping for %.1f seconds", wait_seconds)
        await asyncio.sleep(wait_seconds)

        return {"waited": True, "durationMs": int(wait_seconds * 1000)}
