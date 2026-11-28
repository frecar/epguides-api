from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from evalkit.capability import Capability
from evalkit.case import (
    DEFAULT_CAP,
    DEFAULT_MAX_AGE_DAYS,
    MergeSummary,
    load_cases,
    merge_cases,
    write_cases,
)
from evalkit.errors import CapabilityInterfaceError

DEFAULT_WINDOW_DAYS = 28


def harvest(
    capability: Capability,
    *,
    today: date,
    cases_path: Path | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    cap: int = DEFAULT_CAP,
) -> MergeSummary:
    """Refresh one corpus from production outcomes in the last ``window_days``, then age out and cap it."""
    if capability.harvest is None:
        raise CapabilityInterfaceError(capability.name, "harvest(since)")
    path = cases_path or capability.cases_path
    fresh = list(capability.harvest(today - timedelta(days=window_days)))
    merged, summary = merge_cases(load_cases(path), fresh, today=today, max_age_days=max_age_days, cap=cap)
    write_cases(path, merged)
    return summary
