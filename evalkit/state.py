"""The eval state (harvested corpora and baselines) lives on one orphan branch, ``eval-state``.

The nightly run publishes ``<capability>/cases.jsonl`` and ``<capability>/baseline.json`` as a single
force-pushed commit; PR runs fetch it with git so they score against the same fresh corpus and
baseline without anyone committing them by hand. Only git over the repository's own remote is used,
never the GitHub REST API.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from evalkit.errors import EvalError

DEFAULT_BRANCH = "eval-state"
DEFAULT_REMOTE = "origin"
SOURCE_FILE = "state-source.json"
GIT_TIMEOUT_SECONDS = 120


class StateUnavailable(EvalError, LookupError):
    def __init__(self, remote: str, branch: str, detail: str) -> None:
        super().__init__(
            f"no eval state on {remote}/{branch}: {detail}; the run falls back to the committed "
            "evals/<capability>/ files until a nightly run publishes the branch"
        )


class UnsafeStatePath(EvalError, ValueError):
    def __init__(self, name: str) -> None:
        super().__init__(f"eval-state entry {name!r} escapes the destination; re-publish the state branch")


class StatePublishFailed(EvalError, RuntimeError):
    def __init__(self, step: str, detail: str) -> None:
        super().__init__(f"publishing the eval state failed at `git {step}`: {detail}; check push access to the remote")


def _git(
    args: list[str], *, env: dict[str, str] | None = None, data: bytes | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], capture_output=True, input=data, timeout=GIT_TIMEOUT_SECONDS, check=False, env=env
    )


def extract(archive: bytes, dest: Path) -> list[Path]:
    written: list[Path] = []
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        for member in bundle.getmembers():
            relative = PurePosixPath(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise UnsafeStatePath(member.name)
            source = bundle.extractfile(member) if member.isfile() else None
            if source is None:
                continue
            target = dest / Path(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read())
            written.append(target)
    return written


def fetch(dest: Path, *, branch: str = DEFAULT_BRANCH, remote: str = DEFAULT_REMOTE) -> list[Path]:
    fetched = _git(["fetch", "--quiet", "--depth", "1", remote, f"refs/heads/{branch}"])
    if fetched.returncode != 0:
        raise StateUnavailable(remote, branch, fetched.stderr.decode(errors="replace").strip() or "git fetch failed")
    archived = _git(["archive", "--format=tar", "FETCH_HEAD"])
    if archived.returncode != 0:
        raise StateUnavailable(remote, branch, archived.stderr.decode(errors="replace").strip())
    dest.mkdir(parents=True, exist_ok=True)
    return extract(archived.stdout, dest)


def publish(state: Path, *, branch: str = DEFAULT_BRANCH, remote: str = DEFAULT_REMOTE, push: bool = True) -> str:
    """Commit ``state`` as the single commit of ``branch`` and force-push it without hooks; returns the commit."""
    head = _git(["rev-parse", "HEAD"]).stdout.decode().strip()
    source = {"main_sha": head, "recorded_at": datetime.now(UTC).isoformat(timespec="seconds")}
    (state / SOURCE_FILE).write_text(json.dumps(source, sort_keys=True) + "\n", encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        steps = [
            ("add", ["--work-tree", str(state), "add", "--all", "."]),
            ("write-tree", ["--work-tree", str(state), "write-tree"]),
        ]
        out = b""
        for step, args in steps:
            done = _git(args, env=env)
            if done.returncode != 0:
                raise StatePublishFailed(step, done.stderr.decode(errors="replace").strip())
            out = done.stdout
        tree = out.decode().strip()
        message = f"eval state from main@{head[:12]}".encode()
        committed = _git(["commit-tree", tree], env=env, data=message)
        if committed.returncode != 0:
            raise StatePublishFailed("commit-tree", committed.stderr.decode(errors="replace").strip())
    commit = committed.stdout.decode().strip()
    if push:
        no_hooks = ["-c", "core.hooksPath=/dev/null"]
        pushed = _git([*no_hooks, "push", "--quiet", "--force", remote, f"{commit}:refs/heads/{branch}"])
        if pushed.returncode != 0:
            raise StatePublishFailed("push", pushed.stderr.decode(errors="replace").strip())
    return commit


def describe_source(state: Path | None) -> str | None:
    """Where a fetched state came from, for the score table; None when no state was fetched."""
    if state is None or not (state / SOURCE_FILE).is_file():
        return None
    data = json.loads((state / SOURCE_FILE).read_text(encoding="utf-8"))
    return f"eval-state from main@{str(data.get('main_sha', ''))[:12]} ({data.get('recorded_at')})"
