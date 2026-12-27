"""The score table posted on a PR, and the Prometheus text the nightly drift run publishes."""

from __future__ import annotations

from collections.abc import Sequence

from evalkit.baseline import Comparison, Status
from evalkit.runner import RunResult

COMMENT_MARKER = "<!-- evalkit -->"
TIME_BUDGET_SECONDS = 600

_STATUS_LABEL = {
    Status.OK: "ok",
    Status.IMPROVED: "improved",
    Status.REGRESSED: "**regressed**",
    Status.NEW: "new",
    Status.MISSING: "missing",
    Status.INCONCLUSIVE: "inconclusive",
}


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def _signed(value: float | None) -> str:
    return "-" if value is None else f"{value:+.3f}"


def markdown(pairs: Sequence[tuple[RunResult, Comparison]], *, advisory: bool, source: str | None = None) -> str:
    lines = [
        COMMENT_MARKER,
        "### LLM eval scores",
        "",
        "| Capability | Metric | Baseline | Band | Current | Delta | Status |",
        "|---|---|---|---|---|---|---|",
    ]
    for run, comparison in pairs:
        for metric in comparison.metrics:
            name = f"{metric.metric} (LLM judge)" if metric.judged else metric.metric
            base = metric.baseline
            lines.append(
                f"| {run.capability} | {name} | {_number(base.mean if base else None)} | "
                f"{_number(base.band if base else None)} | {_number(metric.current)} | {_signed(metric.delta)} | "
                f"{_STATUS_LABEL[metric.status]} |"
            )
    lines.append("")
    total = sum(run.seconds for run, _ in pairs)
    for run, comparison in pairs:
        note = f"- `{run.capability}`: {run.cases} cases x {len(run.reps)} rep(s) in {run.seconds:.0f}s"
        if run.error_share:
            note += f", {run.error_share:.0%} of calls failed"
        if comparison.other_model:
            note += " (different model than the baseline or within the run: the comparison is not valid)"
        elif comparison.inconclusive:
            note += " (too many failures to judge a regression)"
        lines.append(note)
        if run.model_fingerprints:
            marks = ", ".join(run.model_fingerprints)
            lines.append(f"- `{run.capability}`: model fingerprint {marks} (SHA-256 prefix, not a name)")
    over = " (over the 10-minute budget)" if total > TIME_BUDGET_SECONDS else ""
    lines.append(f"- total {total:.0f}s{over}")
    lines.append(f"- corpus and baseline: {source or 'committed evals/<capability>/ files'}")
    regressed = any(comparison.regressed for _, comparison in pairs)
    if regressed:
        verdict = "Regression below the baseline noise band." + (" Advisory: not blocking." if advisory else "")
    else:
        verdict = "No metric dropped below its baseline noise band."
    lines.extend(["", verdict, ""])
    return "\n".join(lines)


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def prometheus(repo: str, pairs: Sequence[tuple[RunResult, Comparison]], *, timestamp: float) -> str:
    out = [
        "# HELP llm_eval_score Mean metric value of the latest eval run.",
        "# TYPE llm_eval_score gauge",
    ]
    floors: list[str] = []
    regressed: list[str] = []
    seconds: list[str] = []
    for run, comparison in pairs:
        cap = f'repo="{_label(repo)}",capability="{_label(run.capability)}"'
        for metric in comparison.metrics:
            labels = f'{cap},metric="{_label(metric.metric)}"'
            if metric.current is not None:
                out.append(f"llm_eval_score{{{labels}}} {metric.current:.6f}")
            if metric.baseline is not None:
                floors.append(f"llm_eval_baseline_mean{{{labels}}} {metric.baseline.mean:.6f}")
                floors.append(f"llm_eval_baseline_band{{{labels}}} {metric.baseline.band:.6f}")
        regressed.append(f"llm_eval_regressed{{{cap}}} {int(comparison.regressed)}")
        seconds.append(f"llm_eval_run_seconds{{{cap}}} {run.seconds:.2f}")
        seconds.append(f"llm_eval_last_run_timestamp_seconds{{{cap}}} {timestamp:.0f}")
    out += ["# HELP llm_eval_baseline_mean Baseline metric mean.", "# TYPE llm_eval_baseline_mean gauge"]
    out += [line for line in floors if line.startswith("llm_eval_baseline_mean")]
    out += ["# HELP llm_eval_baseline_band Baseline noise band.", "# TYPE llm_eval_baseline_band gauge"]
    out += [line for line in floors if line.startswith("llm_eval_baseline_band")]
    out += [
        "# HELP llm_eval_regressed 1 when a metric fell below its baseline noise band.",
        "# TYPE llm_eval_regressed gauge",
    ]
    out += regressed
    out += ["# HELP llm_eval_run_seconds Wall time of the latest eval run.", "# TYPE llm_eval_run_seconds gauge"]
    out += [line for line in seconds if line.startswith("llm_eval_run_seconds")]
    out += [
        "# HELP llm_eval_last_run_timestamp_seconds Unix time of the latest eval run.",
        "# TYPE llm_eval_last_run_timestamp_seconds gauge",
    ]
    out += [line for line in seconds if line.startswith("llm_eval_last_run_timestamp_seconds")]
    return "\n".join(out) + "\n"
