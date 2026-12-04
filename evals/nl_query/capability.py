"""Natural-language episode query: the episodes llm_service returns versus a deterministic lookup over public data."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from epguides_api.services import llm_service
from evalkit import Case, set_overlap

SHOWS: dict[str, list[dict[str, Any]]] = json.loads((Path(__file__).parent / "episodes.json").read_text("utf-8"))
JUDGED_METRICS: frozenset[str] = frozenset()
CONCURRENCY = 4
MIN_BAND = 0.05
FAILED_CALL = "llm_service returned no answer"


def episode_id(episode: dict[str, Any]) -> str:
    return f"S{episode['season']}E{episode['number']}"


async def run(case: Case) -> list[str]:
    answer = await llm_service.parse_natural_language_query(case.input["query"], SHOWS[case.input["show"]])
    if answer is None:
        raise RuntimeError(FAILED_CALL)
    return [episode_id(episode) for episode in answer]


def score(case: Case, output: list[str]) -> dict[str, float]:
    return set_overlap(case.expected["episodes"], output)


def trace(output: list[str]) -> dict[str, Any]:
    return {"returned": len(output)}


def _case(show: str, query: str, expected: list[str], source: str, today: date) -> Case:
    key = f"{show}:{query}"
    return Case(
        id=key.lower().replace(" ", "-"),
        input={"show": show, "query": query},
        expected={"episodes": sorted(expected)},
        source=source,
        recorded=today,
    )


def lookups(today: date) -> Iterable[Case]:
    """Every case the public episode data answers deterministically: premieres, finales, titles and no-match."""
    for show, episodes in SHOWS.items():
        seasons = sorted({ep["season"] for ep in episodes})
        yield _case(show, "pilot", [episode_id(episodes[0])], f"harvest:{show}", today)
        for season in seasons:
            in_season = [ep for ep in episodes if ep["season"] == season]
            yield _case(show, f"season {season} premiere", [episode_id(in_season[0])], f"harvest:{show}", today)
            yield _case(show, f"season {season} finale", [episode_id(in_season[-1])], f"harvest:{show}", today)
            yield _case(show, f"all of season {season}", [episode_id(ep) for ep in in_season], f"harvest:{show}", today)
        for word in sorted({w.strip(".,'").lower() for ep in episodes for w in ep["title"].split() if len(w) > 4}):
            hits = [episode_id(ep) for ep in episodes if word in ep["title"].lower()]
            yield _case(show, f"title contains {word}", hits, f"harvest:{show}", today)
        yield _case(show, "episodes about space travel", [], f"harvest:{show}", today)


def harvest(since: date) -> Iterable[Case]:
    """Rebuild cases from the public episode data; no network and no GitHub API, so the nightly run is free."""
    return list(lookups(datetime.now(UTC).date()))
