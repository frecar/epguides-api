"""The vendored eval harness and the nl_query capability: corpus rules, noise bands, exit codes and answer keys."""

import asyncio
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from evalkit import cli
from evalkit.baseline import Status, baseline_from_run, compare
from evalkit.capability import load
from evalkit.case import Case, load_cases, merge_cases
from evalkit.errors import CapabilityNotFound, CorpusFormatError, EmptyCorpus, MissingPathFilter
from evalkit.runner import run_capability
from evalkit.scorers import set_overlap

REPO = Path(__file__).resolve().parents[2]
TODAY = date(2026, 11, 28)


def _case(case_id: str, *, age: int = 0, pinned: bool = False, expected: str = "a") -> Case:
    return Case(case_id, {"q": case_id}, {"v": expected}, "seed:test", TODAY - timedelta(days=age), pinned)


def _write_capability(root: Path, body: str, cases: list[Case]) -> None:
    folder = root / "demo"
    folder.mkdir(parents=True)
    (folder / "capability.py").write_text(body, encoding="utf-8")
    (folder / "cases.jsonl").write_text("".join(case.to_json() + "\n" for case in cases), encoding="utf-8")


ECHO = """
def run(case):
    return case.input["q"]

def score(case, output):
    return {"hit": float(output == case.expected["v"])}
"""


def test_merge_ages_out_old_cases_but_keeps_pinned_ones():
    merged, summary = merge_cases(
        [_case("old", age=200), _case("seed", age=200, pinned=True)], [_case("new")], today=TODAY
    )

    assert {case.id for case in merged} == {"seed", "new"}
    assert (summary.added, summary.aged_out) == (1, 1)


def test_merge_cap_keeps_both_outcomes():
    many = [_case(f"a{i}", expected="a") for i in range(10)] + [_case("b", expected="b", age=5)]

    merged, summary = merge_cases([], many, today=TODAY, cap=4)

    assert len(merged) == 4
    assert "b" in {case.id for case in merged}
    assert summary.capped == 7


def test_corpus_error_names_file_line_and_fix(tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text('{"id": "x"}\n', encoding="utf-8")

    with pytest.raises(CorpusFormatError) as excinfo:
        load_cases(path)

    assert f"{path}:1: missing input, expected, source, recorded" in str(excinfo.value)


def test_set_overlap_scores_partial_and_empty_answers():
    assert set_overlap(["a", "b"], ["a"]) == {"precision": 1.0, "recall": 0.5, "f1": pytest.approx(2 / 3)}
    assert set_overlap([], [])["f1"] == 1.0
    assert set_overlap([], ["a"])["precision"] == 0.0


def test_run_compares_with_baseline_noise_band(tmp_path):
    _write_capability(tmp_path, ECHO, [_case("a"), _case("b", expected="zz")])
    capability = load("demo", tmp_path)
    cases = load_cases(capability.cases_path)
    recorded = baseline_from_run(run_capability(capability, cases, reps=3), today=TODAY, min_band=capability.min_band)
    assert recorded.metrics["hit"].mean == 0.5

    better = compare(run_capability(capability, [cases[0]]), recorded)
    worse = compare(run_capability(capability, [_case("c", expected="zzz")]), recorded)

    assert [metric.status for metric in better.metrics] == [Status.IMPROVED]
    assert worse.regressed


def test_failed_calls_make_the_run_inconclusive(tmp_path):
    _write_capability(
        tmp_path, ECHO.replace("return case", "raise RuntimeError('endpoint down')\n    return case"), [_case("a")]
    )
    capability = load("demo", tmp_path)

    result = run_capability(capability, load_cases(capability.cases_path))

    assert result.inconclusive
    assert "endpoint down" in result.rows[0].error


def test_cli_run_exits_1_on_regression_and_0_when_advisory(tmp_path, capsys):
    _write_capability(tmp_path, ECHO, [_case("a")])
    args = ["--root", str(tmp_path), "--capability", "demo"]
    assert cli.main(["baseline", *args, "--reps", "3"]) == 0
    (tmp_path / "demo" / "cases.jsonl").write_text(_case("a", expected="zzz").to_json() + "\n", encoding="utf-8")

    assert cli.main(["run", *args]) == 1
    assert cli.main(["run", *args, "--advisory"]) == 0
    assert "**regressed**" in capsys.readouterr().out


def test_cli_errors_name_the_fix(tmp_path, capsys):
    assert cli.main(["run", "--root", str(tmp_path), "--capability", "missing"]) == 2
    assert "create evals/missing/capability.py" in capsys.readouterr().err
    with pytest.raises(CapabilityNotFound):
        load("missing", tmp_path)

    _write_capability(tmp_path, ECHO, [])
    with pytest.raises(EmptyCorpus):
        cli._cases(load("demo", tmp_path), None)


def test_ci_template_needs_paths_and_filters_by_them(capsys):
    assert cli.main(["ci-template", "--path", "epguides_api/x.py"]) == 0
    assert '      - "epguides_api/x.py"' in capsys.readouterr().out
    with pytest.raises(MissingPathFilter):
        cli._template(cli.build_parser().parse_args(["ci-template"]))


@pytest.fixture
def nl_query():
    spec = importlib.util.spec_from_file_location("nl_query_capability", REPO / "evals/nl_query/capability.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_nl_query_answer_key_is_deterministic_and_correct(nl_query):
    first = {case.id: case for case in nl_query.harvest(TODAY)}
    second = {case.id: case for case in nl_query.harvest(TODAY)}

    assert first == second
    assert first["breaking-bad:season-2-finale"].expected == {"episodes": ["S2E13"]}
    assert first["the-office-us:season-1-premiere"].expected == {"episodes": ["S1E1"]}
    assert first["breaking-bad:episodes-about-space-travel"].expected == {"episodes": []}


def test_nl_query_run_maps_service_answer_to_episode_ids(nl_query, monkeypatch):
    async def answer(query, episodes):
        return episodes[:2]

    monkeypatch.setattr(nl_query.llm_service, "parse_natural_language_query", answer)
    case = Case("x", {"show": "breaking-bad", "query": "q"}, {"episodes": ["S1E1"]}, "seed:test", TODAY)

    output = asyncio.run(nl_query.run(case))

    assert output == ["S1E1", "S1E2"]
    assert nl_query.score(case, output)["recall"] == 1.0
    assert nl_query.score(case, output)["precision"] == 0.5


def test_nl_query_run_without_answer_fails_the_case(nl_query, monkeypatch):
    async def nothing(query, episodes):
        return None

    monkeypatch.setattr(nl_query.llm_service, "parse_natural_language_query", nothing)
    case = Case("x", {"show": "breaking-bad", "query": "q"}, {"episodes": []}, "seed:test", TODAY)

    with pytest.raises(RuntimeError, match="returned no answer"):
        asyncio.run(nl_query.run(case))


def test_committed_corpus_is_valid_and_pinned_seeds_survive_harvest(nl_query):
    cases = load_cases(REPO / "evals/nl_query/cases.jsonl")
    baseline = json.loads((REPO / "evals/nl_query/baseline.json").read_text("utf-8"))

    assert 0 < len(cases) <= 50
    assert {case.id for case in cases if case.pinned} >= {"seed-bb-none", "seed-bb-s2-end"}
    assert baseline["reps"] == 3
    assert set(baseline["metrics"]) == {"f1", "precision", "recall"}
