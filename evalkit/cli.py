"""evalkit: LLM product evals, scored exactly against a noise-banded baseline.

A consumer keeps one directory per capability, ``evals/<capability>/``, holding ``capability.py``
(``run``, ``score`` and optionally ``harvest``), seed ``cases.jsonl`` and a seed ``baseline.json``.
Scores are exact first; a metric scored by an LLM judge is declared in ``JUDGED_METRICS`` and
labelled in every table. Exit status: 0 clean or advisory, 1 regression below the noise band,
2 a configuration or input error (the message names the file and the fix).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from evalkit import capability as capabilities
from evalkit import state as state_store
from evalkit.baseline import (
    BASELINE_REPS,
    Baseline,
    Comparison,
    baseline_from_run,
    compare,
    corpus_digest,
    load_baseline,
    write_json,
)
from evalkit.capability import BASELINE_FILE, Capability
from evalkit.case import CASES_FILE, DEFAULT_CAP, DEFAULT_MAX_AGE_DAYS, load_cases, write_cases
from evalkit.errors import (
    EmptyCorpus,
    EvalError,
    InconclusiveBaseline,
    MissingPathFilter,
    PromNeedsRepo,
    TooFewBaselineReps,
)
from evalkit.harvest import DEFAULT_WINDOW_DAYS, harvest
from evalkit.report import markdown, prometheus
from evalkit.runner import RunResult, run_capability
from evalkit.templates import pr_workflow

DEFAULT_ROOT = "evals"


def _today() -> datetime:
    return datetime.now(UTC)


def _add_selection(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root", type=Path, default=Path(DEFAULT_ROOT), help=f"capability directory root (default: {DEFAULT_ROOT})"
    )
    parser.add_argument(
        "--capability", action="append", help="capability to use; repeatable (default: every one under --root)"
    )
    parser.add_argument(
        "--state", type=Path, help="eval-state directory whose <capability>/ files override the committed ones"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evalkit",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="examples:\n"
        + "\n".join(
            f"  {example}"
            for example in (
                "evalkit list",
                "evalkit run --capability review --markdown /tmp/eval.md --advisory",
                "evalkit baseline --capability review",
                "evalkit harvest --capability review --window-days 28",
                "evalkit ci-template --path 'epguides_api/services/llm_service.py' --path 'evals/**'",
                "evalkit nightly --repo owner/name --prom /tmp/llm_eval.prom --publish",
            )
        ),
    )
    sub = parser.add_subparsers(dest="action", required=True, help="eval action")

    listing = sub.add_parser("list", help="list capabilities and their corpus sizes")
    _add_selection(listing)

    run = sub.add_parser("run", help="score capabilities and compare with their baselines")
    _add_selection(run)
    run.add_argument("--reps", type=int, default=1, help="repeat runs per case (default: 1)")
    run.add_argument("--concurrency", type=int, help="parallel cases (default: the capability's CONCURRENCY)")
    run.add_argument("--out", type=Path, help="directory for one <capability>.json run result each")
    run.add_argument("--markdown", type=Path, help="write the PR score table here")
    run.add_argument("--prom", type=Path, help="write Prometheus text metrics here (needs --repo)")
    run.add_argument("--repo", help="owner/name label for --prom metrics")
    run.add_argument("--advisory", action="store_true", help="exit 0 even when a metric regressed")

    record = sub.add_parser("baseline", help=f"record a baseline from {BASELINE_REPS} repeat runs")
    _add_selection(record)
    record.add_argument("--reps", type=int, default=BASELINE_REPS, help=f"repeat runs (default: {BASELINE_REPS})")
    record.add_argument("--concurrency", type=int, help="parallel cases (default: the capability's CONCURRENCY)")
    record.add_argument("--write-state", type=Path, help="write <capability>/baseline.json here instead of --root")
    record.add_argument(
        "--previous", type=Path, help="state whose baseline is kept when the corpus is unchanged (default: the target)"
    )
    record.add_argument("--force", action="store_true", help="re-measure even when the corpus is unchanged")

    refresh = sub.add_parser("harvest", help="refresh corpora from production outcomes")
    _add_selection(refresh)
    refresh.add_argument(
        "--window-days", type=int, default=DEFAULT_WINDOW_DAYS, help=f"outcome window (default: {DEFAULT_WINDOW_DAYS})"
    )
    refresh.add_argument(
        "--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS, help=f"age-out (default: {DEFAULT_MAX_AGE_DAYS})"
    )
    refresh.add_argument("--cap", type=int, default=DEFAULT_CAP, help=f"cases kept per corpus (default: {DEFAULT_CAP})")
    refresh.add_argument("--write-state", type=Path, help="write <capability>/cases.jsonl here instead of --root")

    fetch = sub.add_parser("state-fetch", help=f"fetch the {state_store.DEFAULT_BRANCH} branch into a directory (git)")
    fetch.add_argument("--dest", type=Path, required=True, help="directory to extract the state into")
    fetch.add_argument(
        "--branch", default=state_store.DEFAULT_BRANCH, help=f"state branch (default: {state_store.DEFAULT_BRANCH})"
    )
    fetch.add_argument("--allow-missing", action="store_true", help="exit 0 with a notice when no state exists yet")

    nightly = sub.add_parser("nightly", help="drift run on main, then harvest, re-baseline and publish the state")
    _add_selection(nightly)
    nightly.add_argument("--repo", required=True, help="owner/name label for the drift metrics")
    nightly.add_argument("--prom", type=Path, required=True, help="write the drift Prometheus text metrics here")
    nightly.add_argument("--workdir", type=Path, help="scratch directory for prev/next state (default: a temp dir)")
    nightly.add_argument(
        "--branch", default=state_store.DEFAULT_BRANCH, help=f"state branch (default: {state_store.DEFAULT_BRANCH})"
    )
    nightly.add_argument("--publish", action="store_true", help="force-push the new state to the state branch")
    nightly.add_argument("--rebaseline", action="store_true", help="harvest and re-baseline even after a regression")

    template = sub.add_parser("ci-template", help="print the path-filtered advisory PR workflow")
    template.add_argument("--path", action="append", help="LLM-affecting path filter for the PR job; repeatable")
    return parser


def _selected(args: argparse.Namespace) -> list[Capability]:
    names = args.capability or capabilities.discover(args.root)
    return [capabilities.load(name, args.root) for name in names]


def _cases_path(cap: Capability, state: Path | None) -> Path:
    if state is not None and (state / cap.name / CASES_FILE).is_file():
        return state / cap.name / CASES_FILE
    return cap.cases_path


def _baseline_path(cap: Capability, state: Path | None) -> Path:
    if state is not None and (state / cap.name / BASELINE_FILE).is_file():
        return state / cap.name / BASELINE_FILE
    return cap.baseline_path


def _cases(cap: Capability, state: Path | None) -> list:
    path = _cases_path(cap, state)
    cases = load_cases(path)
    if not cases:
        raise EmptyCorpus(cap.name, path)
    return cases


def _list(args: argparse.Namespace) -> int:
    for cap in _selected(args):
        path = _cases_path(cap, args.state)
        print(f"{cap.name}\t{len(load_cases(path))} cases\t{path}")
    return 0


def _run(args: argparse.Namespace) -> int:
    pairs = _scored(args)
    regressed = any(comparison.regressed for _, comparison in pairs)
    return 1 if regressed and not args.advisory else 0


def _scored(args: argparse.Namespace) -> list[tuple[RunResult, Comparison]]:
    if args.prom and not args.repo:
        raise PromNeedsRepo
    pairs: list[tuple[RunResult, Comparison]] = []
    for cap in _selected(args):
        result = run_capability(cap, _cases(cap, args.state), reps=args.reps, concurrency=args.concurrency)
        path = _baseline_path(cap, args.state)
        baseline: Baseline | None = load_baseline(path, cap.name) if path.is_file() else None
        pairs.append((result, compare(result, baseline)))
        if args.out:
            write_json(args.out / f"{cap.name}.json", result.to_dict())
    table = markdown(pairs, advisory=args.advisory, source=state_store.describe_source(args.state))
    print(table)
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(table, encoding="utf-8")
    if args.prom:
        args.prom.parent.mkdir(parents=True, exist_ok=True)
        args.prom.write_text(prometheus(args.repo, pairs, timestamp=time.time()), encoding="utf-8")
    return pairs


def _baseline(args: argparse.Namespace) -> int:
    for cap in _selected(args):
        if args.reps < 2:
            raise TooFewBaselineReps(args.reps)
        target = (args.write_state / cap.name / BASELINE_FILE) if args.write_state else cap.baseline_path
        digest = corpus_digest(_cases_path(cap, args.state))
        previous = _baseline_path(cap, args.previous) if args.previous else target
        if not args.force and previous.is_file():
            kept = load_baseline(previous, cap.name)
            if kept.corpus_sha256 == digest:
                write_json(target, kept.to_dict())
                print(f"{cap.name}: corpus unchanged, kept the {kept.recorded} baseline -> {target}")
                continue
        result = run_capability(cap, _cases(cap, args.state), reps=args.reps, concurrency=args.concurrency)
        if result.inconclusive:
            raise InconclusiveBaseline(cap.name, result.error_share)
        recorded = baseline_from_run(result, today=_today().date(), min_band=cap.min_band, corpus_sha256=digest)
        write_json(target, recorded.to_dict())
        print(f"{cap.name}: baseline from {result.cases} cases x {args.reps} reps in {result.seconds:.0f}s -> {target}")
        print(json.dumps(recorded.to_dict()["metrics"], indent=1, sort_keys=True))
    return 0


def _harvest(args: argparse.Namespace) -> int:
    for cap in _selected(args):
        source = _cases_path(cap, args.state)
        target = (args.write_state / cap.name / CASES_FILE) if args.write_state else source
        if target != source and source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        summary = harvest(
            cap,
            today=_today().date(),
            cases_path=target,
            window_days=args.window_days,
            max_age_days=args.max_age_days,
            cap=args.cap,
        )
        print(
            f"{cap.name}: +{summary.added} new, {summary.replaced} refreshed, {summary.aged_out} aged out, "
            f"{summary.capped} over the cap; {summary.total} cases in {target}"
        )
    return 0


def _state_fetch(args: argparse.Namespace) -> int:
    try:
        written = state_store.fetch(args.dest, branch=args.branch)
    except state_store.StateUnavailable as exc:
        if not args.allow_missing:
            raise
        args.dest.mkdir(parents=True, exist_ok=True)
        print(f"::notice::{exc}")
        return 0
    print(f"{len(written)} state files -> {args.dest}")
    return 0


def _carry_corpus(cap: Capability, source_state: Path, target_state: Path) -> None:
    """Carry the previous state's corpus forward with main's committed cases merged in (main wins per id)."""
    by_id = {case.id: case for case in load_cases(_cases_path(cap, source_state))}
    by_id.update({case.id: case for case in load_cases(cap.cases_path)})
    write_cases(target_state / cap.name / CASES_FILE, list(by_id.values()))


def _nightly(args: argparse.Namespace) -> int:
    work = args.workdir or Path(tempfile.mkdtemp(prefix="evalkit-nightly-"))
    prev, nxt = work / "prev", work / "next"
    for directory in (prev, nxt):
        shutil.rmtree(directory, ignore_errors=True)
    _state_fetch(argparse.Namespace(dest=prev, branch=args.branch, allow_missing=True))
    selection = ["--root", str(args.root), *[f"--capability={name}" for name in args.capability or ()]]
    drift_args = ["--state", str(prev), "--prom", str(args.prom), "--repo", args.repo]
    drift = build_parser().parse_args(["run", *selection, *drift_args, "--markdown", str(work / "drift.md")])
    pairs = _scored(drift)
    inconclusive = any(result.inconclusive for result, _ in pairs)
    regressed = any(comparison.regressed for _, comparison in pairs)
    caps = _selected(args)
    held = inconclusive or (regressed and not args.rebaseline)
    if held:
        reason = "could not judge (too many failed calls)" if inconclusive else "regressed"
        print(f"drift run {reason}: holding the previous corpus and baseline")
        for cap in caps:
            _carry_corpus(cap, prev, nxt)
            base = _baseline_path(cap, prev)
            if base.is_file():
                shutil.copyfile(base, nxt / cap.name / BASELINE_FILE)
    else:
        for cap in caps:
            _carry_corpus(cap, prev, nxt)
            if cap.harvest is None:
                continue
            summary = harvest(cap, today=_today().date(), cases_path=nxt / cap.name / CASES_FILE)
            print(f"{cap.name}: +{summary.added} new, {summary.aged_out} aged out; {summary.total} cases")
        record = build_parser().parse_args(
            ["baseline", *selection, "--state", str(nxt), "--previous", str(prev), "--write-state", str(nxt)]
        )
        _baseline(record)
    if args.publish:
        commit = state_store.publish(nxt, branch=args.branch)
        print(f"published eval state {commit[:12]} to {args.branch}")
    return 1 if held else 0


def _template(args: argparse.Namespace) -> int:
    if not args.path:
        raise MissingPathFilter
    print(pr_workflow(args.path), end="")
    return 0


_ACTIONS = {
    "list": _list,
    "run": _run,
    "baseline": _baseline,
    "harvest": _harvest,
    "state-fetch": _state_fetch,
    "nightly": _nightly,
    "ci-template": _template,
}


def main(argv: Sequence[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _ACTIONS[args.action](args)
    except EvalError as exc:
        print(f"evalkit {args.action}: {exc}", file=sys.stderr)
        return 2


def cli() -> None:
    """Console-script entry point (`uv run evalkit ...`)."""
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
