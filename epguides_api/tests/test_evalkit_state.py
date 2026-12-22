"""Publishing the generated eval-state branch must not depend on the caller's git hooks."""

import os
import subprocess
from pathlib import Path

import pytest

from evalkit import state


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


@pytest.fixture
def clone_with_refusing_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for inherited in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(inherited)
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "t")
        monkeypatch.setenv(f"{name}_EMAIL", "t@example.invalid")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin, clone, hooks = tmp_path / "origin.git", tmp_path / "clone", tmp_path / "hooks"
    _git(tmp_path, "init", "--quiet", "--bare", str(origin))
    _git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    _git(clone, "commit", "--quiet", "--allow-empty", "-m", "start")
    hooks.mkdir()
    (hooks / "pre-push").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "pre-push").chmod(0o755)
    _git(clone, "config", "core.hooksPath", str(hooks))
    monkeypatch.chdir(clone)
    return clone


def test_publish_pushes_the_state_branch_past_a_refusing_hook(clone_with_refusing_hook: Path, tmp_path: Path):
    snapshot = tmp_path / "state"
    snapshot.mkdir()

    commit = state.publish(snapshot)

    assert _git(clone_with_refusing_hook, "ls-remote", "origin", state.DEFAULT_BRANCH).stdout.startswith(commit)


def test_other_pushes_keep_the_hook_after_publishing(clone_with_refusing_hook: Path, tmp_path: Path):
    snapshot = tmp_path / "state"
    snapshot.mkdir()
    state.publish(snapshot)

    pushed = _git(clone_with_refusing_hook, "push", "origin", "HEAD:refs/heads/other")

    assert pushed.returncode != 0
    assert _git(clone_with_refusing_hook, "ls-remote", "origin", "other").stdout == ""
