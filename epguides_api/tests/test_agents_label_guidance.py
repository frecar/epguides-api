"""The generated guidance in AGENTS.md must not demand more issue labels than the filing tooling enforces."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

AGENTS_MD = Path(__file__).resolve().parents[2] / "AGENTS.md"
REQUIRED_LABEL_AXES = ("type:", "priority:")
OPTIONAL_LABEL_AXES = ("severity:", "status:", "effort:")
OVER_REQUIRING_PATTERN = re.compile(r"five axes|exactly one each|all of them", re.IGNORECASE)


def overrequired_label_phrases(guidance: str) -> list[str]:
    return OVER_REQUIRING_PATTERN.findall(guidance)


def test_agents_md_requires_only_type_and_priority_labels() -> None:
    guidance = AGENTS_MD.read_text(encoding="utf-8")

    assert overrequired_label_phrases(guidance) == []
    label_line = next(line for line in guidance.splitlines() if "at file time" in line)
    for axis in REQUIRED_LABEL_AXES:
        assert axis in label_line
    assert "optional" in label_line


@pytest.mark.parametrize("axis", OPTIONAL_LABEL_AXES)
def test_optional_axes_are_not_stated_as_required(axis: str) -> None:
    guidance = AGENTS_MD.read_text(encoding="utf-8")
    label_line = next(line for line in guidance.splitlines() if "at file time" in line)

    assert f"`{axis}` (" not in label_line.split("optional")[0]


def test_old_five_axis_text_is_rejected() -> None:
    old_text = "Apply **exactly one each** of `type:`, `severity:`, `status:`, `priority:` and `effort:` — **five axes, all of them**."

    assert overrequired_label_phrases(old_text) == ["exactly one each", "five axes", "all of them"]
