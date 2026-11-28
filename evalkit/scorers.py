"""Exact scorers. Each returns metric values in [0, 1] that a capability's ``score`` can return as-is."""

from __future__ import annotations

from collections.abc import Collection, Hashable, Iterable, Mapping
from typing import Any


def label_match(expected: Hashable, actual: Hashable) -> dict[str, float]:
    """Classification: 1.0 when the label is exactly the expected one."""
    return {"label_match": float(expected == actual)}


def field_match(
    expected: Mapping[str, Any], actual: Mapping[str, Any] | None, fields: Iterable[str] | None = None
) -> dict[str, float]:
    """Extraction: the share of expected fields the output reproduced exactly, and whether all of them matched."""
    names = list(fields if fields is not None else expected)
    if not names:
        return {"field_match": 1.0, "all_fields_match": 1.0}
    got = actual or {}
    hits = sum(1 for name in names if name in got and got[name] == expected.get(name))
    return {"field_match": hits / len(names), "all_fields_match": float(hits == len(names))}


def set_overlap(expected: Collection[Hashable], actual: Collection[Hashable]) -> dict[str, float]:
    """Search and finding sets: precision, recall and F1 of the returned set against the expected set."""
    want, got = set(expected), set(actual)
    if not want and not got:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    hits = len(want & got)
    precision = hits / len(got) if got else 0.0
    recall = hits / len(want) if want else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}
