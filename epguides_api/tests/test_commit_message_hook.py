"""Run the configured strip-co-author hook with a sed that has no in-place editing."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CONFIG = Path(__file__).resolve().parents[2] / ".pre-commit-config.yaml"
MESSAGE = "feat: subject\n\nBody stays.\n\nCo-Authored-By: Someone <someone@example.com>\nSigned-off-by: Keep <keep@example.com>\n"
KEPT = "feat: subject\n\nBody stays.\n\nSigned-off-by: Keep <keep@example.com>\n"


def _entry() -> str:
    hooks = [hook for repo in yaml.safe_load(CONFIG.read_text())["repos"] for hook in repo["hooks"]]
    return next(hook["entry"] for hook in hooks if hook["id"] == "strip-co-author")


@pytest.mark.parametrize("in_place_supported", [True, False])
def test_only_the_trailer_is_removed(in_place_supported, tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sed = bin_dir / "sed"
    guard = "" if in_place_supported else 'case "$1" in -i*) exit 2 ;; esac\n'
    sed.write_text(f'#!/bin/sh\n{guard}exec {shutil.which("sed")} "$@"\n')
    sed.chmod(0o755)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(MESSAGE)
    subprocess.run(
        ["bash", "-c", f'{_entry()} "$0"', str(message)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=True,
    )
    assert message.read_text() == KEPT
    assert sorted(path.name for path in tmp_path.iterdir()) == ["COMMIT_EDITMSG", "bin"]
