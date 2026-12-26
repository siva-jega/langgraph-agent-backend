"""Unit tests for WaitStepExecutor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from workflow_service.engine.nodes.wait import (
    WaitStepExecutor,
    PAUSE_THRESHOLD_SECONDS,
    PauseRequired,
)


async def test_duration_ms_sleeps_correct_seconds(no_sleep) -> None:
    await WaitStepExecutor().execute({"durationMs": 5000}, {})
    assert no_sleep == [5.0]


async def test_duration_ms_over_pause_threshold_raises_pause_required(no_sleep) -> None:
    over_threshold = (PAUSE_THRESHOLD_SECONDS + 60) * 1000  # 4 minutes in ms
    with pytest.raises(PauseRequired) as exc_info:
        await WaitStepExecutor().execute({"durationMs": over_threshold}, {})
    assert exc_info.value.resume_at is not None
    assert no_sleep == []  # no sleep occurred


async def test_output_contains_waited_true_and_duration_ms(no_sleep) -> None:
    result = await WaitStepExecutor().execute({"durationMs": 3000}, {})
    assert result["waited"] is True
    assert result["durationMs"] == 3000


async def test_resume_at_past_does_not_sleep(no_sleep) -> None:
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    await WaitStepExecutor().execute({"resumeAt": past}, {})
    assert no_sleep == [0]


async def test_resume_at_future_time(monkeypatch, no_sleep) -> None:
    future = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    await WaitStepExecutor().execute({"resumeAt": future}, {})
    # Allow ±2s tolerance around expected 5s
    assert len(no_sleep) == 1
    assert 3.0 <= no_sleep[0] <= 7.0


async def test_resume_at_with_z_suffix_parsed(no_sleep) -> None:
    future = (datetime.now(timezone.utc) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    await WaitStepExecutor().execute({"resumeAt": future}, {})
    assert len(no_sleep) == 1
    assert 3.0 <= no_sleep[0] <= 7.0


async def test_no_config_sleeps_zero(no_sleep) -> None:
    await WaitStepExecutor().execute({}, {})
    assert no_sleep == [0]


async def test_resume_at_far_future_time(no_sleep) -> None:
    far_future = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    with pytest.raises(PauseRequired) as exc_info:
        await WaitStepExecutor().execute({"resumeAt": far_future}, {})
    assert exc_info.value.resume_at is not None
    assert no_sleep == []  # no sleep occurred


async def test_duration_ms_resume_at_reflects_full_duration_not_cap(no_sleep) -> None:
    forty_five_min_ms = 45 * 60 * 1000
    now = datetime.now(timezone.utc)
    with pytest.raises(PauseRequired) as exc_info:
        await WaitStepExecutor().execute({"durationMs": forty_five_min_ms}, {})
    resume_at = exc_info.value.resume_at
    delta = (resume_at - now).total_seconds()
    assert 44 * 60 <= delta <= 46 * 60  # ~45 min, not capped to 30


# ── Inputs as the editor and {{ }} expressions deliver them ─────────────────


async def test_resume_at_without_offset_is_read_as_utc(no_sleep) -> None:
    # e.g. an HTML datetime-local value, or trigger data with no timezone
    future = (datetime.now(timezone.utc) + timedelta(seconds=5)).replace(tzinfo=None)
    await WaitStepExecutor().execute({"resumeAt": future.isoformat()}, {})
    assert len(no_sleep) == 1
    assert 3.0 <= no_sleep[0] <= 7.0


async def test_resume_at_without_offset_pauses_until_utc_time(no_sleep) -> None:
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(tzinfo=None, microsecond=0)
    with pytest.raises(PauseRequired) as exc_info:
        await WaitStepExecutor().execute({"resumeAt": future.strftime("%Y-%m-%dT%H:%M:%S")}, {})
    assert exc_info.value.resume_at == future.replace(tzinfo=timezone.utc)


async def test_resume_at_with_other_offset_is_converted_to_utc(no_sleep) -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    future = (datetime.now(ist) + timedelta(hours=1)).replace(microsecond=0)
    with pytest.raises(PauseRequired) as exc_info:
        await WaitStepExecutor().execute({"resumeAt": future.isoformat()}, {})
    assert exc_info.value.resume_at == future
    assert exc_info.value.resume_at.utcoffset() == timedelta(0)


async def test_duration_ms_as_numeric_text(no_sleep) -> None:
    result = await WaitStepExecutor().execute({"durationMs": " 2500 "}, {})
    assert no_sleep == [2.5]
    assert result["durationMs"] == 2500


async def test_duration_ms_as_numeric_text_over_threshold_pauses(no_sleep) -> None:
    with pytest.raises(PauseRequired):
        await WaitStepExecutor().execute({"durationMs": "600000"}, {})
    assert no_sleep == []


async def test_negative_duration_ms_does_not_wait(no_sleep) -> None:
    result = await WaitStepExecutor().execute({"durationMs": -5000}, {})
    assert no_sleep == [0]
    assert result["durationMs"] == 0


async def test_blank_duration_ms_falls_back_to_resume_at(no_sleep) -> None:
    future = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    await WaitStepExecutor().execute({"durationMs": "", "resumeAt": future}, {})
    assert len(no_sleep) == 1
    assert 3.0 <= no_sleep[0] <= 7.0


async def test_blank_parameters_do_not_wait(no_sleep) -> None:
    result = await WaitStepExecutor().execute({"durationMs": "  ", "resumeAt": ""}, {})
    assert no_sleep == [0]
    assert result == {"waited": True, "durationMs": 0}


@pytest.mark.parametrize("value", ["five seconds", True, [5000], "nan", "inf", 1e20])
async def test_invalid_duration_ms_raises_clear_error(no_sleep, value) -> None:
    with pytest.raises(ValueError, match="durationMs"):
        await WaitStepExecutor().execute({"durationMs": value}, {})
    assert no_sleep == []


@pytest.mark.parametrize("value", ["tomorrow at noon", 1767225600, {"at": "x"}])
async def test_invalid_resume_at_raises_clear_error(no_sleep, value) -> None:
    with pytest.raises(ValueError, match="resumeAt"):
        await WaitStepExecutor().execute({"resumeAt": value}, {})
    assert no_sleep == []
