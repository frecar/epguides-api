from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from evalkit.errors import CorpusFormatError

CASES_FILE = "cases.jsonl"
DEFAULT_CAP = 50
DEFAULT_MAX_AGE_DAYS = 90


@dataclass(frozen=True)
class Case:
    """One eval case: the input the product sees and the outcome production recorded for it.

    ``source`` names where the case came from (``harvest:<ref>`` or ``seed:<ref>``); a pinned
    case is never aged out or capped away, so hand-made seed cases survive every harvest.
    """

    id: str
    input: Mapping[str, Any]
    expected: Mapping[str, Any]
    source: str
    recorded: date
    pinned: bool = False
    tags: tuple[str, ...] = field(default_factory=tuple)

    def to_json(self) -> str:
        data = asdict(self)
        data["recorded"] = self.recorded.isoformat()
        data["tags"] = list(self.tags)
        return json.dumps(data, sort_keys=True, ensure_ascii=False)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, path: Path, line: int) -> Case:
        missing = [key for key in ("id", "input", "expected", "source", "recorded") if key not in data]
        if missing:
            raise CorpusFormatError(path, line, f"missing {', '.join(missing)}")
        if not isinstance(data["input"], Mapping) or not isinstance(data["expected"], Mapping):
            raise CorpusFormatError(path, line, "input and expected must be JSON objects")
        try:
            recorded = date.fromisoformat(str(data["recorded"]))
        except ValueError as exc:
            raise CorpusFormatError(path, line, f"recorded {data['recorded']!r} is not a date") from exc
        return cls(
            id=str(data["id"]),
            input=data["input"],
            expected=data["expected"],
            source=str(data["source"]),
            recorded=recorded,
            pinned=bool(data.get("pinned", False)),
            tags=tuple(str(tag) for tag in data.get("tags", ())),
        )


def load_cases(path: Path) -> list[Case]:
    if not path.exists():
        return []
    cases: list[Case] = []
    seen: set[str] = set()
    for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not text.strip():
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CorpusFormatError(path, number, f"invalid JSON ({exc.msg})") from exc
        if not isinstance(data, Mapping):
            raise CorpusFormatError(path, number, "not a JSON object")
        case = Case.from_mapping(data, path=path, line=number)
        if case.id in seen:
            raise CorpusFormatError(path, number, f"duplicate case id {case.id!r}")
        seen.add(case.id)
        cases.append(case)
    return cases


def write_cases(path: Path, cases: Iterable[Case]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(cases, key=lambda case: case.id)
    path.write_text("".join(case.to_json() + "\n" for case in ordered), encoding="utf-8")


@dataclass(frozen=True)
class MergeSummary:
    added: int
    replaced: int
    aged_out: int
    capped: int
    total: int


def balanced_by_outcome(newest_first: Sequence[Case]) -> list[Case]:
    """Interleave cases across distinct ``expected`` values, newest first in each, so a cap keeps rare outcomes."""
    groups: dict[str, list[Case]] = {}
    for case in newest_first:
        groups.setdefault(json.dumps(case.expected, sort_keys=True), []).append(case)
    columns = list(groups.values())
    return [column[i] for i in range(max(map(len, columns), default=0)) for column in columns if i < len(column)]


def merge_cases(
    existing: Iterable[Case],
    harvested: Iterable[Case],
    *,
    today: date,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    cap: int = DEFAULT_CAP,
) -> tuple[list[Case], MergeSummary]:
    """Fold harvested cases into a corpus: newest wins per id, old cases age out, the cap keeps outcomes balanced."""
    by_id = {case.id: case for case in existing}
    added = replaced = 0
    for case in harvested:
        if case.id in by_id:
            replaced += 1
        else:
            added += 1
        by_id[case.id] = case
    oldest = today - timedelta(days=max_age_days)
    kept = [case for case in by_id.values() if case.pinned or case.recorded >= oldest]
    aged_out = len(by_id) - len(kept)
    pinned = [case for case in kept if case.pinned]
    rolling = sorted(
        (case for case in kept if not case.pinned), key=lambda case: (case.recorded, case.id), reverse=True
    )
    room = max(cap - len(pinned), 0)
    final = pinned + balanced_by_outcome(rolling)[:room]
    summary = MergeSummary(added, replaced, aged_out, len(rolling) - min(room, len(rolling)), len(final))
    return final, summary
