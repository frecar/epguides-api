"""Auto-merge stays off for a Dependabot branch that carries anyone else's work."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/dependabot-auto-merge.yml"
FAKE_GH = """#!/usr/bin/env bash
set -eu
case "$1 $2" in
  "pr merge") echo "$*" >> "$STATE/merge-calls" ;;
  "api repos/frecar/epguides-api/pulls/1/commits?per_page=100") cat "$STATE/commits.json" ;;
  "api repos/frecar/epguides-api/commits/"*) echo "uv.lock" ;;
  "api repos/frecar/epguides-api/compare/main..."*) cat "$STATE/relation" ;;
  "api repos/frecar/epguides-api/compare/"*) cat "$STATE/merge-files" ;;
  *) echo "Unexpected GitHub CLI call: $*" >&2; exit 97 ;;
esac
"""


def commit(sha: str, author: str | None, *parents: str, verified: bool = True) -> dict:
    return {
        "sha": sha,
        "author": {"login": author, "id": {"example-updater[bot]": 42}.get(author, 7)} if author else None,
        "parents": [{"sha": parent} for parent in parents],
        "commit": {"verification": {"verified": verified}},
    }


BUMP = commit("bump", "dependabot[bot]", "base")
UPDATE = commit("merge", "example-updater[bot]", "bump", "main2")


def check(
    tmp_path: Path,
    commits: list[dict],
    relation: str = "behind",
    merge_files: str = "uv.lock",
    updater: str = "42",
) -> tuple:
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o700)
    (tmp_path / "commits.json").write_text(json.dumps(commits))
    (tmp_path / "relation").write_text(relation)
    (tmp_path / "merge-files").write_text(merge_files)
    step = yaml.safe_load(WORKFLOW.read_text())["jobs"]["authors"]["steps"][0]
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "STATE": str(tmp_path),
        "GITHUB_REPOSITORY": "frecar/epguides-api",
        "PR_URL": "https://github.com/frecar/epguides-api/pull/1",
        "PR_NUMBER": "1",
        "UPDATER_ID": updater,
    }
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
    calls = tmp_path / "merge-calls"
    return result, calls.read_text() if calls.exists() else ""


@pytest.mark.parametrize("commits", [[BUMP], [BUMP, UPDATE]], ids=["dependabot", "updated-from-main"])
def test_dependabot_work_is_accepted(tmp_path: Path, commits: list[dict]) -> None:
    result, merge_calls = check(tmp_path, commits)

    assert result.returncode == 0, result.stdout + result.stderr
    assert merge_calls == ""


@pytest.mark.parametrize(
    ("commits", "relation", "merge_files", "message"),
    [
        ([BUMP, commit("extra", "someone", "bump")], "behind", "uv.lock", "extra by someone"),
        ([BUMP, commit("extra", None, "bump")], "behind", "uv.lock", "an unknown author"),
        ([commit("bump", "dependabot[bot]", "base", verified=False)], "behind", "uv.lock", "Unexpected commit"),
        ([BUMP, commit("merge", "someone", "bump", "main2")], "behind", "uv.lock", "merge by someone"),
        ([BUMP, UPDATE], "diverged", "uv.lock", "not on main"),
        ([BUMP, UPDATE], "behind", "uv.lock\nepguides_api/main.py", "epguides_api/main.py"),
    ],
)
def test_anything_else_switches_auto_merge_off(
    tmp_path: Path, commits: list[dict], relation: str, merge_files: str, message: str
) -> None:
    result, merge_calls = check(tmp_path, commits, relation, merge_files)

    assert result.returncode == 1
    assert message in result.stdout
    assert merge_calls == "pr merge --disable-auto https://github.com/frecar/epguides-api/pull/1\n"


@pytest.mark.parametrize("updater", ["", "anyone"])
def test_an_unset_updater_variable_refuses_every_pull_request(tmp_path: Path, updater: str) -> None:
    result, merge_calls = check(tmp_path, [BUMP], updater=updater)

    assert result.returncode == 1
    assert "DEPENDENCY_UPDATER_ID is empty or not a number" in result.stdout
    assert merge_calls == "pr merge --disable-auto https://github.com/frecar/epguides-api/pull/1\n"


def test_a_pull_request_from_a_fork_runs_neither_job() -> None:
    for job in ("authors", "auto-merge"):
        condition = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["if"]
        assert "github.event.pull_request.head.repo.full_name == github.repository" in condition
        assert "||" not in condition


def test_the_privileged_workflow_never_checks_out_or_interpolates_pull_request_content() -> None:
    document = yaml.safe_load(WORKFLOW.read_text())
    steps = [step for job in document["jobs"].values() for step in job["steps"]]

    assert [step["uses"].split("@")[0] for step in steps if "uses" in step] == ["dependabot/fetch-metadata"]
    for step in steps:
        script = step.get("run", "")
        assert "${{" not in script, f"{step['name']}: pass values through env, never in the script text"
        assert "git checkout" not in script and "git fetch" not in script and "pr checkout" not in script
    assert document["jobs"]["authors"]["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert document["jobs"]["auto-merge"]["needs"] == "authors"
    assert document["permissions"] == {}


@pytest.mark.parametrize(("count", "status"), [(99, 0), (100, 1)])
def test_a_hundred_commits_are_refused_because_the_list_may_be_cut(tmp_path: Path, count: int, status: int) -> None:
    commits = [commit(f"bump{n}", "dependabot[bot]", "base") for n in range(count)]

    result, merge_calls = check(tmp_path, commits)

    assert result.returncode == status, result.stdout + result.stderr
    assert ("Too many commits" in result.stdout) is bool(status)
    assert bool(merge_calls) is bool(status)
