import logging
from typing import Any

logger = logging.getLogger(__name__)


def _filter_text(value: Any) -> str:
    """Normalise a filter or event value to stripped text; None becomes ""."""
    if value is None:
        return ""
    return str(value).strip()


class TriggerFilterEvaluator:
    """Evaluates whether an event matches a trigger's filter criteria.

    A filter left empty (missing, None or blank) matches every event, as the
    "Message Received" node tells users ("Leave empty to match all").
    """

    def evaluate(self, filter_json: dict[str, Any] | None, event: dict[str, Any]) -> bool:
        if not filter_json:
            return True

        # agentId filter (exact match; ids may arrive as numbers or strings)
        agent_filter = _filter_text(filter_json.get("agentId"))
        if agent_filter and agent_filter != _filter_text(event.get("agentId")):
            logger.debug(
                "Filter miss: agentId %s != %s",
                agent_filter,
                event.get("agentId"),
            )
            return False

        # channel filter (case-insensitive)
        channel_filter = _filter_text(filter_json.get("channel"))
        if channel_filter and channel_filter.upper() != _filter_text(event.get("channel")).upper():
            logger.debug(
                "Filter miss: channel %s != %s",
                channel_filter,
                event.get("channel"),
            )
            return False

        return True
