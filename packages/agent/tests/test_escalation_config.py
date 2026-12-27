"""Escalation config parsing must never break a chat turn.

``get_escalation_config`` runs inside the ``escalation_check`` graph node on every web
chat turn, after the reply has streamed. Its input is the human_handoff skill's JSON
config, so a value the classifier can't use is ignored instead of raising.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import app_settings
from app.modules.agents.graph import escalation
from app.modules.agents.graph.escalation import (
    escalation_check_node,
    get_escalation_config,
)
from common.tools.providers.human_handoff.models import (
    EscalationCategory,
    EscalationResult,
)


def _configurable(cfg: object, *, handoff: bool = True) -> dict:
    return {"human_handoff_enabled": handoff, "escalation": cfg, "agent_id": "agent-1"}


class TestValidConfig:
    def test_camel_case_keys(self) -> None:
        cfg = get_escalation_config(
            _configurable(
                {
                    "autoEscalate": True,
                    "threshold": 0.85,
                    "model": "openai/gpt-4o-mini",
                    "categoriesToSkip": ["frustration", "out_of_scope"],
                }
            )
        )
        assert cfg.enabled is True
        assert cfg.threshold == 0.85
        assert cfg.model == "openai/gpt-4o-mini"
        assert cfg.categories_to_skip == [
            EscalationCategory.FRUSTRATION,
            EscalationCategory.OUT_OF_SCOPE,
        ]

    def test_snake_case_keys(self) -> None:
        cfg = get_escalation_config(
            _configurable(
                {"auto_escalate": True, "categories_to_skip": ["sensitive_topic"]}
            )
        )
        assert cfg.enabled is True
        assert cfg.categories_to_skip == [EscalationCategory.SENSITIVE_TOPIC]

    def test_missing_keys_use_defaults(self) -> None:
        cfg = get_escalation_config(_configurable({}))
        assert cfg.enabled is False
        assert cfg.threshold == app_settings.ESCALATION_DEFAULT_THRESHOLD
        assert cfg.model == app_settings.DEFAULT_AGENT_MODEL
        assert cfg.categories_to_skip == []

    def test_non_dict_escalation_config_uses_defaults(self) -> None:
        cfg = get_escalation_config(_configurable("not-a-dict"))
        assert cfg.enabled is False
        assert cfg.categories_to_skip == []

    @pytest.mark.parametrize(("raw", "expected"), [("0.85", 0.85), (0, 0.0), (1, 1.0)])
    def test_threshold_numbers_and_numeric_text(self, raw: object, expected: float) -> None:
        assert get_escalation_config(_configurable({"threshold": raw})).threshold == expected

    def test_empty_model_is_kept(self) -> None:
        # An explicit "" keeps its existing meaning (the classifier's own fallback model).
        assert get_escalation_config(_configurable({"model": ""})).model == ""


class TestInvalidValuesAreIgnored:
    @pytest.mark.parametrize(
        "raw", [None, 80, -0.1, 1.5, "high", True, float("nan"), [], {}]
    )
    def test_bad_threshold_falls_back_to_default(self, raw: object) -> None:
        cfg = get_escalation_config(_configurable({"autoEscalate": True, "threshold": raw}))
        assert cfg.threshold == app_settings.ESCALATION_DEFAULT_THRESHOLD

    @pytest.mark.parametrize("raw", [None, 5, ["openai/gpt-4o"]])
    def test_non_text_model_falls_back_to_default(self, raw: object) -> None:
        cfg = get_escalation_config(_configurable({"model": raw}))
        assert cfg.model == app_settings.DEFAULT_AGENT_MODEL

    def test_categories_match_loosely_and_drop_unknowns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        raw = [
            "Frustration",
            " explicit-request ",
            "Sensitive Topic",
            "billing",
            3,
            None,
            "frustration",
        ]
        with caplog.at_level(logging.WARNING, logger=escalation.__name__):
            cfg = get_escalation_config(_configurable({"categoriesToSkip": raw}))
        assert cfg.categories_to_skip == [
            EscalationCategory.FRUSTRATION,
            EscalationCategory.EXPLICIT_REQUEST,
            EscalationCategory.SENSITIVE_TOPIC,
        ]
        assert "'billing'" in caplog.text
        assert "agent-1" in caplog.text

    def test_single_category_string_is_one_category(self) -> None:
        cfg = get_escalation_config(_configurable({"categoriesToSkip": "frustration"}))
        assert cfg.categories_to_skip == [EscalationCategory.FRUSTRATION]

    def test_non_list_categories_are_ignored(self) -> None:
        cfg = get_escalation_config(_configurable({"categoriesToSkip": {"a": 1}}))
        assert cfg.categories_to_skip == []


class TestEscalationNode:
    async def test_bad_config_with_auto_escalate_off_does_not_raise(self) -> None:
        state = {"messages": []}
        bad = {"autoEscalate": False, "threshold": None, "model": None,
               "categoriesToSkip": ["Billing"]}
        out = await escalation_check_node(state, {"configurable": _configurable(bad)})
        assert out is state

    async def test_skip_category_written_with_capitals_is_honoured(self) -> None:
        result = EscalationResult(
            should_escalate=True,
            confidence=0.95,
            reason="Customer is upset",
            category=EscalationCategory.FRUSTRATION,
        )
        handoff = AsyncMock(return_value=True)
        cfg = {"autoEscalate": True, "threshold": 0.5, "categoriesToSkip": ["Frustration"]}
        with (
            patch.object(escalation._classifier, "classify", AsyncMock(return_value=result)),
            patch.object(escalation, "trigger_escalation_handoff_api", handoff),
        ):
            state = {"messages": []}
            out = await escalation_check_node(state, {"configurable": _configurable(cfg)})
        assert out is state
        handoff.assert_not_awaited()

    async def test_handoff_still_fires_when_other_values_are_bad(self) -> None:
        result = EscalationResult(
            should_escalate=True,
            confidence=0.95,
            reason="Asked for a person",
            category=EscalationCategory.EXPLICIT_REQUEST,
        )
        handoff = AsyncMock(return_value=True)
        interrupt = AsyncMock()
        writer_events: list[dict] = []
        cfg = {
            "autoEscalate": True,
            "threshold": 80,  # out of range -> app default threshold
            "model": None,
            "categoriesToSkip": ["Frustration", "billing"],
        }
        configurable = {**_configurable(cfg), "chat_id": "chat-1", "session_id": "s-1"}
        with (
            patch.object(escalation._classifier, "classify", AsyncMock(return_value=result)),
            patch.object(escalation, "trigger_escalation_handoff_api", handoff),
            patch.object(escalation, "create_interrupt", interrupt),
            patch.object(escalation, "get_stream_writer", return_value=writer_events.append),
        ):
            await escalation_check_node({"messages": []}, {"configurable": configurable})
        handoff.assert_awaited_once()
        interrupt.assert_awaited_once()
        assert writer_events and writer_events[0]["event"] == "escalation_detected"
