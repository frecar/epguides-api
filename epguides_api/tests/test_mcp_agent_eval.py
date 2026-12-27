"""The agent eval drives the real MCP route and leaks nothing about the model service."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from evalkit import cli
from evalkit.baseline import Baseline, MetricBaseline, compare
from evalkit.capability import load
from evalkit.case import load_cases
from evalkit.report import markdown
from evalkit.runner import CaseResult, RepResult, RunResult

REPO = Path(__file__).parents[2]
CAPABILITY = load("mcp_agent", REPO / "evals")
MODULE = __import__(CAPABILITY.run.__module__)
CASES = {case.id: case for case in load_cases(REPO / "evals/mcp_agent/cases.jsonl")}


def _tool_call(name: str, **arguments: object) -> dict:
    return {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def _scripted_model(monkeypatch: pytest.MonkeyPatch, *messages: dict) -> list[list[dict]]:
    seen: list[list[dict]] = []
    replies = iter(messages)

    async def ask(client: object, conversation: list[dict], tools: list[dict]) -> dict:
        seen.append(list(conversation))
        return next(replies), MODULE.fingerprint("a-model")

    monkeypatch.setattr(MODULE, "_ask_model", ask)
    return seen


async def test_agent_reads_fixture_shows_through_the_mcp_route(monkeypatch):
    seen = _scripted_model(
        monkeypatch,
        {"tool_calls": [_tool_call("get_next_episode", epguides_key="QuietOrbit")]},
        {"content": json.dumps({"answer": MODULE.upcoming_air_date()})},
    )
    case = CASES["next-air-date"]

    output = await MODULE.run(case)

    assert "Second Burn" in seen[1][-1]["content"]
    assert MODULE.score(case, output) == {"answer": 1.0, "needed_tool": 1.0, "within_limit": 1.0}


async def test_tool_error_reaches_the_agent_and_null_is_the_right_answer(monkeypatch):
    seen = _scripted_model(
        monkeypatch,
        {"tool_calls": [_tool_call("get_next_episode", epguides_key="PaperLantern")]},
        {"content": '{"answer": null}'},
    )
    case = CASES["finished-show-next"]

    output = await MODULE.run(case)

    assert "no_upcoming_episode" in seen[1][-1]["content"]
    assert MODULE.score(case, output)["answer"] == 1.0


async def test_agent_that_never_answers_is_stopped(monkeypatch):
    _scripted_model(
        monkeypatch, *[{"tool_calls": [_tool_call("search_shows", query="harbor")]}] * MODULE.MAX_MODEL_TURNS
    )

    output = await MODULE.run(CASES["season-size"])

    assert MODULE.score(CASES["season-size"], output) == {"answer": 0.0, "needed_tool": 0.0, "within_limit": 0.0}


def test_committed_tasks_match_the_fixtures():
    computed = {case.id: case.expected for case in MODULE.tasks(datetime.now(UTC).date())}

    assert {name: case.expected for name, case in CASES.items()} == computed


def test_run_results_name_no_model_service(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(REPO)
    monkeypatch.setattr("epguides_api.core.config.settings.LLM_API_URL", "http://private-gateway.invalid:4000/v1")
    monkeypatch.setenv("LLM_API_URL", "http://private-gateway.invalid:4000/v1")
    monkeypatch.setattr("evalkit.capability._import", lambda name, path: MODULE)
    monkeypatch.setattr(MODULE, "MAX_REQUEST_ATTEMPTS", 1)

    cli.main(["run", "--capability", "mcp_agent", "--out", str(tmp_path), "--markdown", str(tmp_path / "table.md")])

    uploaded = "".join(path.read_text() for path in tmp_path.iterdir()) + capsys.readouterr().out
    assert "the model request failed (ConnectError)" in uploaded
    assert "private-gateway" not in uploaded


def test_address_in_an_unexpected_error_is_replaced(monkeypatch):
    from evalkit import runner

    monkeypatch.setenv("LLM_API_URL", "http://private-gateway.invalid/v1")

    assert runner._without_service_address("GET http://private-gateway.invalid/v1 private-gateway.invalid") == (
        "GET <model-service> <model-service>"
    )


@pytest.mark.parametrize(
    ("marks", "other_model"), [(["aaaaaaaa"], False), (["bbbbbbbb"], True), (["aaaaaaaa", "bbbbbbbb"], True)]
)
def test_comparison_with_another_model_is_declared_invalid(marks, other_model):
    rows = [CaseResult("case", 1, 0.0, {"answer": 1.0}, {"model_fingerprints": marks})]
    run = RunResult("mcp_agent", 1, 0.0, [RepResult(1, {"answer": 1.0}, 0)], rows, [], [])
    baseline = Baseline(
        "mcp_agent", date(2026, 12, 27), 3, 1, {"answer": MetricBaseline(1.0, 0.05)}, frozenset(), "", ("aaaaaaaa",)
    )

    comparison = compare(run, baseline)

    assert comparison.other_model is other_model
    assert ("different model than the baseline" in markdown([(run, comparison)], advisory=True)) is other_model
