"""Stored baselines and the noise-band comparison a candidate run is judged by."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any

from evalkit.errors import BaselineFormatError, BaselineMissing, RunFormatError
from evalkit.runner import RUN_SCHEMA, CaseResult, RepResult, RunResult

BASELINE_SCHEMA = "evalkit-baseline:1"
BASELINE_REPS = 3


@dataclass(frozen=True)
class MetricBaseline:
    mean: float
    band: float


@dataclass(frozen=True)
class Baseline:
    capability: str
    recorded: date
    reps: int
    cases: int
    metrics: dict[str, MetricBaseline]
    lower_is_better: frozenset[str]
    corpus_sha256: str = ""
    model_fingerprints: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": BASELINE_SCHEMA,
            **({"model_fingerprints": list(self.model_fingerprints)} if self.model_fingerprints else {}),
            "capability": self.capability,
            "recorded": self.recorded.isoformat(),
            "reps": self.reps,
            "cases": self.cases,
            "corpus_sha256": self.corpus_sha256,
            "lower_is_better": sorted(self.lower_is_better),
            "metrics": {
                name: {"mean": round(metric.mean, 4), "band": round(metric.band, 4)}
                for name, metric in sorted(self.metrics.items())
            },
        }


def corpus_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def baseline_from_run(run: RunResult, *, today: date, min_band: float, corpus_sha256: str = "") -> Baseline:
    spread = run.spread
    return Baseline(
        capability=run.capability,
        recorded=today,
        reps=len(run.reps),
        cases=run.cases,
        metrics={name: MetricBaseline(mean, max(spread[name], min_band)) for name, mean in run.metrics.items()},
        lower_is_better=frozenset(run.lower_is_better),
        corpus_sha256=corpus_sha256,
        model_fingerprints=tuple(run.model_fingerprints),
    )


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path, error: type[BaselineFormatError] | type[RunFormatError]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise error(path, f"invalid JSON ({exc.msg})") from exc
    if not isinstance(data, dict):
        raise error(path, "not a JSON object")
    return data


def load_baseline(path: Path, capability: str) -> Baseline:
    if not path.is_file():
        raise BaselineMissing(capability, path)
    data = _read_json(path, BaselineFormatError)
    if data.get("schema") != BASELINE_SCHEMA:
        raise BaselineFormatError(path, f"schema {data.get('schema')!r}, expected {BASELINE_SCHEMA!r}")
    try:
        return Baseline(
            capability=str(data["capability"]),
            recorded=date.fromisoformat(str(data["recorded"])),
            reps=int(data["reps"]),
            cases=int(data["cases"]),
            metrics={
                name: MetricBaseline(float(value["mean"]), float(value["band"]))
                for name, value in data["metrics"].items()
            },
            lower_is_better=frozenset(data.get("lower_is_better", ())),
            corpus_sha256=str(data.get("corpus_sha256", "")),
            model_fingerprints=tuple(str(mark) for mark in data.get("model_fingerprints", ())),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise BaselineFormatError(path, f"malformed field ({exc})") from exc


def load_run(path: Path) -> RunResult:
    data = _read_json(path, RunFormatError)
    if data.get("schema") != RUN_SCHEMA:
        raise RunFormatError(path, f"schema {data.get('schema')!r}, expected {RUN_SCHEMA!r}")
    try:
        return RunResult(
            capability=str(data["capability"]),
            cases=int(data["cases"]),
            seconds=float(data["seconds"]),
            reps=[RepResult(int(r["rep"]), dict(r["metrics"]), int(r["errors"])) for r in data["reps"]],
            rows=[CaseResult(**row) for row in data["rows"]],
            judged_metrics=list(data.get("judged_metrics", ())),
            lower_is_better=list(data.get("lower_is_better", ())),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RunFormatError(path, f"malformed field ({exc})") from exc


class Status(StrEnum):
    OK = "ok"
    IMPROVED = "improved"
    REGRESSED = "regressed"
    NEW = "new"
    MISSING = "missing"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class MetricComparison:
    metric: str
    baseline: MetricBaseline | None
    current: float | None
    status: Status
    judged: bool

    @property
    def delta(self) -> float | None:
        if self.baseline is None or self.current is None:
            return None
        return self.current - self.baseline.mean


@dataclass(frozen=True)
class Comparison:
    capability: str
    metrics: list[MetricComparison]
    inconclusive: bool
    other_model: bool = False

    @property
    def regressed(self) -> bool:
        return any(metric.status is Status.REGRESSED for metric in self.metrics)


def _status(current: float, baseline: MetricBaseline, lower_is_better: bool) -> Status:
    change = baseline.mean - current if lower_is_better else current - baseline.mean
    if change < -baseline.band:
        return Status.REGRESSED
    if change > baseline.band:
        return Status.IMPROVED
    return Status.OK


def compare(run: RunResult, baseline: Baseline | None) -> Comparison:
    current = run.metrics
    known = baseline.metrics if baseline else {}
    lower = set(run.lower_is_better) | set(baseline.lower_is_better if baseline else ())
    judged = set(run.judged_metrics)
    answered_by = set(run.model_fingerprints)
    recorded_with = set(baseline.model_fingerprints if baseline else ())
    other_model = len(answered_by) > 1 or bool(answered_by and recorded_with and answered_by != recorded_with)
    rows: list[MetricComparison] = []
    for name in sorted(set(current) | set(known)):
        base = known.get(name)
        value = current.get(name)
        if value is None:
            status = Status.MISSING
        elif base is None:
            status = Status.NEW
        elif run.inconclusive or other_model:
            status = Status.INCONCLUSIVE
        else:
            status = _status(value, base, name in lower)
        rows.append(MetricComparison(name, base, value, status, name in judged))
    return Comparison(run.capability, rows, run.inconclusive or other_model, other_model)
