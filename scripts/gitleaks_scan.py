"""Scan candidate commits using policy from an approved base.

The standalone workflow entry point invokes the checksum-pinned native binary.
The estate helper invokes the same range and policy logic with a pinned image.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

IMAGE = "ghcr.io/gitleaks/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"  # v8.30.1
ZERO = "0" * 40
BUILTIN_POLICY = "[extend]\nuseDefault = true\n"


class GitleaksError(ValueError):
    template = "gitleaks scan failed"

    def __init__(self, **context: str) -> None:
        self.values = context
        super().__init__(self.template.format(**context))


class RangeCommitNotFetchable(GitleaksError):
    template = "range commit {sha} is not fetchable; refusing to scan less than the range"


class MergeGroupRangeInvalid(GitleaksError):
    template = "missing or mismatched merge-group range"


class DispatchedRefMismatch(GitleaksError):
    template = "dispatched ref must equal the requested PR head and differ from its base"


class BaseNotAncestor(GitleaksError):
    template = "requested PR base is not an ancestor of its head"


class ApprovedPolicyBaseUnavailable(GitleaksError):
    template = "no verified common ancestor with the default branch {branch!r} for policy selection"


class SecretsFound(GitleaksError):
    template = "gitleaks found secrets or failed; see the log above"


def _git(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], check=False, capture_output=True, text=True)


def _commit_exists(sha: str) -> bool:
    return _git("cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def _ensure_commit(sha: str) -> None:
    """Fetch a range commit missing from a shallow checkout; fail if it stays missing."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RangeCommitNotFetchable(sha=sha)
    if not _commit_exists(sha):
        _git("fetch", "--no-tags", "--quiet", "origin", sha)
    if not _commit_exists(sha):
        raise RangeCommitNotFetchable(sha=sha)


def _is_ancestor(base: str, head: str) -> bool:
    return _git("merge-base", "--is-ancestor", base, head).returncode == 0


def scan_range(event_name: str, event: dict, head: str) -> tuple[str, str] | None:
    """(base, head) of the commits to scan for this event, or None to scan the working tree.

    A dispatch carries `"inputs": null` when it passes none; it then names no range, so the
    checked-out commit tree (GITHUB_SHA) is scanned.
    """
    if event_name == "pull_request":
        pr = event["pull_request"]
        return pr["base"]["sha"], pr["head"]["sha"]
    if event_name == "merge_group":
        group = event["merge_group"]
        if group["head_sha"] != head or group["base_sha"] == ZERO:
            raise MergeGroupRangeInvalid()
        return group["base_sha"], group["head_sha"]
    inputs = event.get("inputs") or {}
    if event_name == "workflow_dispatch" and inputs.get("pr_head_sha"):
        base, pr_head = (inputs.get("pr_base_sha", ""), inputs["pr_head_sha"])
        if pr_head != head or not base or base == pr_head:
            raise DispatchedRefMismatch()
        _ensure_commit(base)
        _ensure_commit(pr_head)
        if not _is_ancestor(base, pr_head):
            raise BaseNotAncestor()
        return base, pr_head
    before = event.get("before") or ""
    if event_name == "push" and before and before != ZERO:
        _ensure_commit(before)
        return before, head
    return None


def _approved_base(event: dict, base: str) -> str:
    default_branch = (event.get("repository") or {}).get("default_branch")
    if not default_branch:
        return base
    branch_ref = f"refs/heads/{default_branch}"
    if _git("check-ref-format", branch_ref).returncode != 0:
        raise ApprovedPolicyBaseUnavailable(branch=default_branch)
    anchor_ref = f"refs/remotes/origin/{default_branch}"
    if not _commit_exists(anchor_ref):
        _git("fetch", "--no-tags", "--quiet", "origin", f"{branch_ref}:{anchor_ref}")
    result = _git("merge-base", base, anchor_ref)
    if result.returncode != 0:
        raise ApprovedPolicyBaseUnavailable(branch=default_branch)
    return result.stdout.strip()


def _policy_file(base: str | None, path: str, fallback: str, target: Path) -> None:
    if base:
        entries = _git("ls-tree", base, "--", path)
        entries.check_returncode()
        if entries.stdout:
            contents = _git("show", f"{base}:{path}")
            contents.check_returncode()
            fallback = contents.stdout
    target.write_text(fallback, encoding="utf-8")


def _scan_tree(head: str, directory: Path) -> Path:
    """Scan a tracked snapshot while treating its ignore file as ordinary data."""
    index = directory / "index"
    tree = directory / "tree"
    tree.mkdir()
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    subprocess.run(["git", "read-tree", head], env=env, check=True)
    subprocess.run(["git", "checkout-index", "--all", f"--prefix={tree}/"], env=env, check=True)
    # The scanner implicitly loads root exclusions even with an explicit approved file.
    root_ignore = tree / ".gitleaksignore"
    if root_ignore.exists() or root_ignore.is_symlink():
        entry_directory = Path(tempfile.mkdtemp(dir=tree))
        root_ignore.rename(entry_directory / root_ignore.name)
    return tree


def run(args: argparse.Namespace) -> None:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    event = json.loads(Path(event_path).read_text()) if event_path else {}
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    head = os.environ.get("GITHUB_SHA", "") or _git("rev-parse", "HEAD").stdout.strip()
    scan = scan_range(event_name, event, head)
    with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as tmp:
        directory = Path(tmp)
        native = getattr(args, "native", False)
        if scan:
            base, candidate = scan
            _ensure_commit(base)
            _ensure_commit(candidate)
            if event_name == "merge_group" and not _is_ancestor(base, candidate):
                raise MergeGroupRangeInvalid()
            approved = _approved_base(event, base)
            git_dir = _git("rev-parse", "--path-format=absolute", "--git-common-dir")
            git_dir.check_returncode()
            source = Path(git_dir.stdout.strip())
            scan_args = ["git", f"--log-opts={base}..{candidate}"]
        else:
            _ensure_commit(head)
            approved = (
                _approved_base(event, head)
                if event_name == "workflow_dispatch" and (event.get("repository") or {}).get("default_branch")
                else None
            )
            source = _scan_tree(head, directory)
            scan_args = ["dir"]

        _policy_file(approved, args.config, BUILTIN_POLICY, directory / "gitleaks.toml")
        _policy_file(approved, ".gitleaksignore", "", directory / ".gitleaksignore")
        if native:
            command = ["gitleaks"]
            config_root = directory
            scan_source = source
        else:
            user = f"{os.getuid()}:{os.getgid()}"
            command = [
                "docker",
                "run",
                "--rm",
                "--user",
                user,
                "-v",
                f"{source}:/scan:ro",
                "-v",
                f"{directory}:/cfg:ro",
                "-w",
                "/cfg",
                IMAGE,
            ]
            config_root = Path("/cfg")
            scan_source = Path("/scan")
        common = [
            "--redact",
            "--no-banner",
            "--verbose",
            "--config",
            str(config_root / "gitleaks.toml"),
            "--gitleaks-ignore-path",
            str(config_root / ".gitleaksignore"),
        ]
        if subprocess.run([*command, *scan_args, *common, str(scan_source)], cwd=directory, check=False).returncode:
            raise SecretsFound()


def native_main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, epilog="Example: python3 scripts/gitleaks_scan.py")
    parser.add_argument("--config", default=".gitleaks.toml", help="Repository-relative approved policy file")
    try:
        run(argparse.Namespace(**vars(parser.parse_args()), native=True))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"gitleaks: {exc}\n")


if __name__ == "__main__":
    native_main()
