"""Java can enumerate these four event types in any order.

Keep every field and duplicate. Self-destruction also has an unordered list
of targets, which can include several units at one location.
"""

from __future__ import annotations


def _event_key(event: list) -> tuple:
    return tuple(tuple(value) if isinstance(value, list) else value for value in event)


def _self_destruct_key(event: list) -> tuple:
    source, targets, *details = event
    return tuple(source), tuple(sorted(map(tuple, targets))), *details


CANONICAL_KEYS = {
    "shield": _event_key,
    "damage": _event_key,
    "death": _event_key,
    "selfDestruct": _self_destruct_key,
}


def canonicalize_bucket(bucket_name: str, entries: list[list]) -> list[list]:
    """Return a copy in canonical order when the engine order can vary."""
    key = CANONICAL_KEYS.get(bucket_name)
    return sorted(entries, key=key) if key else list(entries)


def bucket_keys(bucket_name: str, entries: list[list]) -> list[tuple]:
    """Return sorted keys for an unordered bucket."""
    key = CANONICAL_KEYS.get(bucket_name)
    return sorted(map(key, entries)) if key else []
