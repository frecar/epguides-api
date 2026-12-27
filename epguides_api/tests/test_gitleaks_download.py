"""Exercise the actual checksum-pinned installer without network or executables."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CI = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
PINS = {
    "x64": "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
    "arm64": "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
}
MACHINES = {"x64": "x86_64", "arm64": "aarch64"}
PAYLOAD = "verified archive fixture"


def _step() -> dict:
    return next(
        step
        for step in yaml.safe_load(CI.read_text())["jobs"]["gitleaks"]["steps"]
        if step.get("name") == "Install pinned gitleaks"
    )


def _release(arch: str = "x64") -> dict:
    return {
        "tag_name": "v8.30.1",
        "assets": [{"id": 123, "name": f"gitleaks_8.30.1_linux_{arch}.tar.gz", "state": "uploaded"}],
    }


def _run(
    tmp_path: Path,
    *,
    direct: int = 22,
    metadata: dict | None = None,
    arch: str = "x64",
    machine: str | None = None,
    **transport: str,
):
    step = _step()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    stubs = {
        "curl": (
            f'printf "curl %s\\n" "$*" >> {log}\n'
            'while [ $# -gt 1 ]; do [ "$1" = -o ] && printf "%s" "$PAYLOAD" > "$2"; shift; done\n'
            'exit "$DIRECT_RC"\n'
        ),
        "gh": (
            f'printf "gh %s\\n" "$*" >> {log}\n'
            'case "$2" in\n'
            "  */tags/*)\n"
            '    [ "${METADATA_RC:-0}" = 0 ] || exit "$METADATA_RC"\n'
            '    while [ "$1" != --jq ]; do shift; done\n'
            f'    printf "%s" "$METADATA" | {shutil.which("jq")} -er "$2" ;;\n'
            '  */assets/*) printf "%s" "$PAYLOAD"; exit "${ASSET_RC:-0}" ;;\n'
            "  *) exit 99 ;;\n"
            "esac\n"
        ),
        "tar": f'printf "tar %s\\n" "$*" >> {log}\n',
        "install": f'printf "install %s\\n" "$*" >> {log}\n',
        "uname": f"echo {machine or MACHINES[arch]}\n",
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text("#!/bin/bash\n" + body)
        path.chmod(0o755)
    for name in ("mktemp", "rm", "sha256sum"):
        (bin_dir / name).symlink_to(shutil.which(name))
    env = {
        **{key: str(value) for key, value in step["env"].items()},
        "PATH": str(bin_dir),
        "TMPDIR": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_PATH": str(tmp_path / "github_path"),
        f"GITLEAKS_SHA256_{arch.upper()}": hashlib.sha256(PAYLOAD.encode()).hexdigest(),
        "DIRECT_RC": str(direct),
        "METADATA": json.dumps(_release(arch) if metadata is None else metadata),
        "PAYLOAD": PAYLOAD,
        **transport,
    }
    result = subprocess.run(
        [shutil.which("bash"), "-c", step["run"]], env=env, capture_output=True, text=True, check=False
    )
    assert not list(tmp_path.glob("tmp.*")), "temporary downloads must be removed on every exit"
    return result, log.read_text() if log.exists() else ""


def test_source_pin_and_job_token_remain_explicit() -> None:
    assert _step()["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "GITLEAKS_VERSION": "8.30.1",
        "GITLEAKS_SHA256_X64": PINS["x64"],
        "GITLEAKS_SHA256_ARM64": PINS["arm64"],
    }


def test_approved_policy_scan_uses_the_pinned_native_install() -> None:
    steps = yaml.safe_load(CI.read_text())["jobs"]["gitleaks"]["steps"]
    install = next(index for index, step in enumerate(steps) if step.get("name") == "Install pinned gitleaks")
    scan = next(index for index, step in enumerate(steps) if step.get("name") == "Scan PR diff for secrets")
    assert install < scan
    assert steps[scan]["run"] == "python3 scripts/gitleaks_scan.py"
    assert (CI.parents[2] / "scripts/gitleaks_scan.py").is_file()


@pytest.mark.parametrize("arch", ["x64", "arm64"])
@pytest.mark.parametrize("direct", [0, 22])
def test_success_checks_bytes_before_install_and_uses_only_one_alternate_path(direct, arch, tmp_path) -> None:
    result, calls = _run(tmp_path, direct=direct, arch=arch)
    assert result.returncode == 0, result.stderr
    lines = calls.splitlines()
    assert lines[0].startswith("curl -fsSL --connect-timeout 10 --max-time 60 ")
    assert f"gitleaks_8.30.1_linux_{arch}.tar.gz" in lines[0]
    assert "--retry" not in calls
    assert sum(line.startswith("curl ") for line in lines) == 1
    assert sum(line.startswith("gh ") for line in lines) == (2 if direct else 0)
    if direct:
        assert lines[2] == "gh api repos/gitleaks/gitleaks/releases/assets/123 -H Accept: application/octet-stream"
    assert lines[-2].startswith("tar ") and lines[-1].startswith("install ")
    assert "${{ github.token }}" not in calls + result.stdout + result.stderr


@pytest.mark.parametrize(
    "failure",
    ["metadata", "download", "missing", "empty", "duplicate", "foreign", "unuploaded", "tag", "id", "checksum"],
)
def test_unsafe_or_failed_fallback_never_extracts_or_installs(failure, tmp_path) -> None:
    release = _release()
    transport = {}
    if failure == "metadata":
        transport["METADATA_RC"] = "1"
    elif failure == "download":
        transport["ASSET_RC"] = "1"
    elif failure == "missing":
        del release["assets"]
    elif failure == "empty":
        release["assets"] = []
    elif failure == "duplicate":
        release["assets"] *= 2
    elif failure == "foreign":
        release["assets"][0]["name"] = "foreign.tar.gz"
    elif failure == "unuploaded":
        release["assets"][0]["state"] = "open"
    elif failure == "tag":
        release["tag_name"] = "v999.0.0"
    elif failure == "id":
        release["assets"][0]["id"] = "123/foreign"
    elif failure == "checksum":
        transport["PAYLOAD"] = "corrupt bytes"
    result, calls = _run(tmp_path, metadata=release, **transport)
    assert result.returncode != 0
    assert "tar " not in calls and "install " not in calls
    assert sum(line.startswith("gh ") for line in calls.splitlines()) <= 2
    assert not (tmp_path / "github_path").exists()


def test_arm64_rejects_bytes_that_do_not_match_its_pin(tmp_path) -> None:
    result, calls = _run(tmp_path, direct=0, arch="arm64", PAYLOAD="corrupt bytes")
    assert result.returncode != 0
    assert "tar " not in calls and "install " not in calls


def test_unknown_machine_is_refused_before_any_download(tmp_path) -> None:
    result, calls = _run(tmp_path, machine="riscv64")
    assert result.returncode != 0
    assert "No pinned gitleaks archive for riscv64" in result.stderr
    assert calls == ""
