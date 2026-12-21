"""Convert asyncpg rows to dicts, decoding their jsonb columns."""

import json
from collections.abc import Iterable, Mapping
from typing import Any


def decode_json(value: Any) -> Any:
    """Decode a jsonb column holding an object or array, which asyncpg returns as JSON text.

    Values that are already decoded pass through. Decoding repeats while the result is
    still JSON text, because retried runs used to have their input stored encoded twice.
    """
    while isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    return value


def row_to_dict(row: Mapping[str, Any], json_columns: Iterable[str]) -> dict[str, Any]:
    """Return ``row`` as a dict with ``json_columns`` decoded."""
    result = dict(row)
    for column in json_columns:
        if column in result:
            result[column] = decode_json(result[column])
    return result
