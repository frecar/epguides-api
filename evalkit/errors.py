from __future__ import annotations

from pathlib import Path


class EvalError(Exception):
    """Base exception for `evalkit`."""


class CapabilityNotFound(EvalError, FileNotFoundError):
    def __init__(self, capability: str, path: Path) -> None:
        super().__init__(
            f"eval capability {capability!r} has no module at {path}; create evals/{capability}/capability.py "
            "defining run(case) and score(case, output), or pass an existing --capability"
        )


class CapabilityInterfaceError(EvalError, TypeError):
    def __init__(self, capability: str, missing: str) -> None:
        super().__init__(
            f"eval capability {capability!r} does not define {missing}; capability.py must define "
            "run(case) -> output and score(case, output) -> dict[str, float]"
        )


class CorpusFormatError(EvalError, ValueError):
    def __init__(self, path: Path, line: int, detail: str) -> None:
        super().__init__(
            f"{path}:{line}: {detail}; each line must be a JSON object with id, input, expected, source and "
            "recorded (YYYY-MM-DD)"
        )


class EmptyCorpus(EvalError, ValueError):
    def __init__(self, capability: str, path: Path) -> None:
        super().__init__(
            f"eval capability {capability!r} has no cases in {path}; run `evalkit harvest "
            f"--capability {capability}` or add seed cases"
        )


class InvalidMetricValue(EvalError, ValueError):
    def __init__(self, capability: str, case_id: str, metric: str, value: object) -> None:
        super().__init__(
            f"eval capability {capability!r} scored case {case_id!r} metric {metric!r} as {value!r}; "
            "a metric must be a number in [0, 1] or None to skip the case for that metric"
        )


class BaselineMissing(EvalError, FileNotFoundError):
    def __init__(self, capability: str, path: Path) -> None:
        super().__init__(
            f"eval capability {capability!r} has no baseline at {path}; record one with "
            f"`evalkit baseline --capability {capability}`"
        )


class BaselineFormatError(EvalError, ValueError):
    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(f"{path} is not a evalkit baseline: {detail}; re-record it with `evalkit baseline`")


class RunFormatError(EvalError, ValueError):
    def __init__(self, path: Path, detail: str) -> None:
        super().__init__(f"{path} is not a evalkit run result: {detail}; produce it with `evalkit run --out`")


class InconclusiveBaseline(EvalError, RuntimeError):
    def __init__(self, capability: str, error_share: float) -> None:
        super().__init__(
            f"eval capability {capability!r} failed {error_share:.0%} of its calls, so no baseline was recorded; "
            "check the model endpoint and its key (LLM_API_KEY), then re-run `evalkit baseline`"
        )


class InvalidEvalArguments(EvalError, ValueError):
    """A command-line combination the eval command cannot run."""


class PromNeedsRepo(InvalidEvalArguments):
    def __init__(self) -> None:
        super().__init__("--prom needs --repo owner/name for the metric labels, e.g. --repo owner/repo")


class TooFewBaselineReps(InvalidEvalArguments):
    def __init__(self, reps: int) -> None:
        super().__init__(f"--reps {reps} cannot measure a noise band; pass --reps 3 (the default)")


class MissingPathFilter(InvalidEvalArguments):
    def __init__(self) -> None:
        super().__init__("the PR template needs its LLM-affecting paths; pass --path app/llm.py (repeatable)")
