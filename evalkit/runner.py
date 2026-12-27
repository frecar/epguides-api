from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
import traceback
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from evalkit.capability import Capability, Scores
from evalkit.case import Case
from evalkit.errors import InvalidMetricValue

RUN_SCHEMA = "evalkit-run:1"
ERROR_SHARE_INCONCLUSIVE = 0.2

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CaseResult:
    case: str
    rep: int
    seconds: float
    scores: dict[str, float | None]
    trace: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class RepResult:
    rep: int
    metrics: dict[str, float]
    errors: int


@dataclass(frozen=True)
class RunResult:
    capability: str
    cases: int
    seconds: float
    reps: list[RepResult]
    rows: list[CaseResult]
    judged_metrics: list[str]
    lower_is_better: list[str]

    @property
    def model_fingerprints(self) -> list[str]:
        """Which models answered, as the capability recorded them in each row's trace."""
        return sorted({mark for row in self.rows for mark in row.trace.get("model_fingerprints", ())})

    @property
    def metrics(self) -> dict[str, float]:
        names = sorted({name for rep in self.reps for name in rep.metrics})
        return {
            name: sum(values) / len(values)
            for name in names
            if (values := [rep.metrics[name] for rep in self.reps if name in rep.metrics])
        }

    @property
    def spread(self) -> dict[str, float]:
        spread: dict[str, float] = {}
        for name in self.metrics:
            values = [rep.metrics[name] for rep in self.reps if name in rep.metrics]
            spread[name] = max(values) - min(values)
        return spread

    @property
    def error_share(self) -> float:
        return sum(1 for row in self.rows if row.error) / len(self.rows) if self.rows else 0.0

    @property
    def inconclusive(self) -> bool:
        return self.error_share > ERROR_SHARE_INCONCLUSIVE

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(schema=RUN_SCHEMA, metrics=self.metrics, spread=self.spread, error_share=self.error_share)
        return data


def _call(capability: Capability, case: Case) -> Any:
    result = capability.run(case)
    if inspect.isawaitable(result):
        return asyncio.run(_await(result))
    return result


async def _await(awaitable: Any) -> Any:
    return await awaitable


def _validated(capability: Capability, case: Case, scores: Scores) -> dict[str, float | None]:
    clean: dict[str, float | None] = {}
    for name, value in scores.items():
        if value is None:
            clean[name] = None
            continue
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= float(value) <= 1.0:
            raise InvalidMetricValue(capability.name, case.id, name, value)
        clean[name] = float(value)
    return clean


def _without_service_address(text: str) -> str:
    """Run results are uploaded from public repositories, where log masking does not reach."""
    address = os.environ.get("LLM_API_URL", "").rstrip("/")
    for private in (address, urlsplit(address).hostname):
        if private:
            text = text.replace(private, "<model-service>")
    return text


def run_case(capability: Capability, case: Case, rep: int) -> CaseResult:
    started = time.monotonic()
    try:
        output = _call(capability, case)
        seconds = round(time.monotonic() - started, 3)
        scores = _validated(capability, case, capability.score(case, output))
        trace = dict(capability.trace(output)) if capability.trace else {}
    except InvalidMetricValue:
        raise
    except Exception:
        logger.exception("eval %s case %s rep %d failed", capability.name, case.id, rep)
        return CaseResult(
            case.id,
            rep,
            round(time.monotonic() - started, 3),
            {},
            error=_without_service_address(traceback.format_exc(limit=5)),
        )
    return CaseResult(case.id, rep, seconds, scores, trace)


def _mean_scores(rows: Sequence[Mapping[str, float | None]]) -> dict[str, float]:
    names = sorted({name for row in rows for name in row})
    means: dict[str, float] = {}
    for name in names:
        values = [value for row in rows if (value := row.get(name)) is not None]
        if values:
            means[name] = sum(values) / len(values)
    return means


def aggregate(capability: Capability, rows: Sequence[CaseResult]) -> dict[str, float]:
    scored = [row.scores for row in rows if row.error is None]
    if capability.aggregate is not None:
        return {name: float(value) for name, value in capability.aggregate(list(scored)).items()}
    return _mean_scores(scored)


def run_capability(
    capability: Capability, cases: Sequence[Case], *, reps: int = 1, concurrency: int | None = None
) -> RunResult:
    workers = max(1, concurrency or capability.concurrency)
    started = time.monotonic()
    jobs = [(case, rep) for rep in range(1, reps + 1) for case in cases]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(lambda job: run_case(capability, job[0], job[1]), jobs))
    rep_results = [
        RepResult(
            rep=rep,
            metrics=aggregate(capability, [row for row in rows if row.rep == rep]),
            errors=sum(1 for row in rows if row.rep == rep and row.error),
        )
        for rep in range(1, reps + 1)
    ]
    return RunResult(
        capability=capability.name,
        cases=len(cases),
        seconds=round(time.monotonic() - started, 2),
        reps=rep_results,
        rows=rows,
        judged_metrics=sorted(capability.judged_metrics),
        lower_is_better=sorted(capability.lower_is_better),
    )
