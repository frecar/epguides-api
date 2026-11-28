"""Load one consumer capability from ``evals/<name>/capability.py`` under the consumer's repository root.

A capability module defines:

* ``run(case) -> output`` (sync or async): one call through the product's own production code path;
* ``score(case, output) -> dict[str, float | None]``: exact metric values in [0, 1], None to skip;

and may define ``harvest(since) -> Iterable[Case]``, ``aggregate(scores) -> dict[str, float]``,
``trace(output) -> dict`` (for example the served model), ``JUDGED_METRICS`` (metrics an LLM judge
scored; labelled in every table), ``LOWER_IS_BETTER``, ``CONCURRENCY`` and ``MIN_BAND``.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

from evalkit.case import CASES_FILE, Case
from evalkit.errors import CapabilityInterfaceError, CapabilityNotFound

MODULE_FILE = "capability.py"
BASELINE_FILE = "baseline.json"
DEFAULT_CONCURRENCY = 4
DEFAULT_MIN_BAND = 0.02

Scores = Mapping[str, float | None]


@dataclass(frozen=True)
class Capability:
    name: str
    directory: Path
    run: Callable[[Case], Any]
    score: Callable[[Case, Any], Scores]
    harvest: Callable[[date], Iterable[Case]] | None
    aggregate: Callable[[list[Scores]], Mapping[str, float]] | None
    trace: Callable[[Any], Mapping[str, Any]] | None
    judged_metrics: frozenset[str]
    lower_is_better: frozenset[str]
    concurrency: int
    min_band: float

    @property
    def cases_path(self) -> Path:
        return self.directory / CASES_FILE

    @property
    def baseline_path(self) -> Path:
        return self.directory / BASELINE_FILE


def discover(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(path.parent.name for path in root.glob(f"*/{MODULE_FILE}"))


def _import(name: str, path: Path) -> ModuleType:
    module_name = f"evalkit_capability_{name}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise CapabilityNotFound(name, path)
    module = importlib.util.module_from_spec(spec)
    repo_root = str(Path.cwd())
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def load(name: str, root: Path) -> Capability:
    directory = root / name
    path = directory / MODULE_FILE
    if not path.is_file():
        raise CapabilityNotFound(name, path)
    module = _import(name, path)
    for required in ("run", "score"):
        if not callable(getattr(module, required, None)):
            raise CapabilityInterfaceError(name, f"{required}()")
    return Capability(
        name=name,
        directory=directory,
        run=module.run,
        score=module.score,
        harvest=getattr(module, "harvest", None),
        aggregate=getattr(module, "aggregate", None),
        trace=getattr(module, "trace", None),
        judged_metrics=frozenset(getattr(module, "JUDGED_METRICS", ())),
        lower_is_better=frozenset(getattr(module, "LOWER_IS_BETTER", ())),
        concurrency=int(getattr(module, "CONCURRENCY", DEFAULT_CONCURRENCY)),
        min_band=float(getattr(module, "MIN_BAND", DEFAULT_MIN_BAND)),
    )
