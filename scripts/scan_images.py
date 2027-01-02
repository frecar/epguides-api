#!/usr/bin/env python3
"""Scan isolated local Docker images by immutable ID with Trivy."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_IMAGE_ID_RE = re.compile(r"sha256:[a-f0-9]{64}\Z")
_SEVERITIES = {"CRITICAL": "1", "HIGH": "0"}
_SCAN_TIMEOUT_SECONDS = 600
_CLOCK_SKEW = timedelta(minutes=5)
_PUBLISHER_GRACE = timedelta(days=7)
_LATE_MARKER = "publisher-late"
_DEADLINE_PASSED = "the publisher deadline"


class TrivyScanError(ValueError):
    pass


class InvalidScanImages(TrivyScanError):
    def __init__(self, value: object, *, index: int | None = None) -> None:
        self.index = index
        self.value_type = type(value)
        if index is None:
            detail = "image IDs must be a non-empty JSON list"
        else:
            detail = f"image ID at index {index} must be sha256 followed by 64 lowercase hex digits"
        super().__init__(f"{detail} (received {self.value_type.__name__}). Pass the JSON from capture.")


class InvalidScanSeverity(TrivyScanError):
    def __init__(self, severity: str) -> None:
        self.severity = severity
        choices = " or ".join(sorted(_SEVERITIES))
        super().__init__(f"Invalid scan severity {severity!r}. Set --severity to {choices}.")


class InvalidTrivyIgnorefile(TrivyScanError):
    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Trivy ignorefile {path} is missing or is not a file. Set --ignorefile to a readable file.")


class MissingTrivyCache(TrivyScanError):
    def __init__(self) -> None:
        super().__init__("TRIVY_CACHE_DIR is required. Set it to the path of the Trivy database directory.")


class NoCurrentTrivyDatabase(TrivyScanError):
    def __init__(self, database: Path, reason: str) -> None:
        self.database = database
        self.reason = reason
        super().__init__(
            f"No current vulnerability database in {database}: {reason}. "
            "Check access to the database registry and the host clock, then run the scan again."
        )


def _accepted_late(database: Path, updated: datetime, now: datetime) -> bool:
    marker = database / _LATE_MARKER
    return marker.is_file() and now - updated < _PUBLISHER_GRACE


def _accept_if_publisher_is_silent(database: Path, now: datetime) -> bool:
    """Accept a just-downloaded database past its deadline: nothing newer is published."""
    try:
        metadata = json.loads((database / "metadata.json").read_text(encoding="utf-8"))
        updated = datetime.fromisoformat(metadata["UpdatedAt"])
        age = now - updated
        if not timedelta(0) <= age + _CLOCK_SKEW or age >= _PUBLISHER_GRACE:
            return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    (database / _LATE_MARKER).touch()
    sys.stdout.write(
        "::warning title=Old Trivy database::the registry offers no current database; findings count as usual "
        f"against the newest one, built {updated.isoformat()}, age {age.total_seconds() / 3600:.1f}h, "
        f"accepted until {_PUBLISHER_GRACE.days} days after its build\n"
    )
    sys.stdout.flush()
    return True


def _database_fault(database: Path, now: datetime) -> str | None:
    """Return why the database may not be used for a current-data scan, or ``None``."""
    content = database / "trivy.db"
    if not content.is_file() or content.stat().st_size == 0:
        return "trivy.db is missing or empty"
    try:
        metadata = json.loads((database / "metadata.json").read_text(encoding="utf-8"))
        updated, expires, downloaded = (
            datetime.fromisoformat(metadata[key]) for key in ("UpdatedAt", "NextUpdate", "DownloadedAt")
        )
        if updated > now + _CLOCK_SKEW or downloaded > now + _CLOCK_SKEW:
            return "metadata.json is dated in the future"
        if expires <= now and not _accepted_late(database, updated, now):
            return f"{_DEADLINE_PASSED} {expires.isoformat()} has passed"
    except (OSError, ValueError, KeyError, TypeError):
        return "metadata.json is missing or unreadable"
    return None


def _ensure_current_database(cache_dir: str, env: dict[str, str]) -> None:
    """Keep a current database, or replace it; raise when no current one can be had."""
    database = Path(cache_dir) / "db"
    if _database_fault(database, datetime.now(UTC)) is None:
        return
    if database.exists():
        shutil.rmtree(database)
    download_env = {key: value for key, value in env.items() if key != "TRIVY_SKIP_DB_UPDATE"}
    command = ["trivy", "image", "--download-db-only", "--cache-dir", cache_dir, "--timeout", "10m"]
    try:
        result = subprocess.run(command, check=False, env=download_env, timeout=_SCAN_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NoCurrentTrivyDatabase(database, "the download failed or timed out") from exc
    if result.returncode != 0:
        raise NoCurrentTrivyDatabase(database, f"the download exited with code {result.returncode}")
    now = datetime.now(UTC)
    fault = _database_fault(database, now)
    if fault is not None and fault.startswith(_DEADLINE_PASSED) and _accept_if_publisher_is_silent(database, now):
        return
    if fault is not None:
        raise NoCurrentTrivyDatabase(database, f"after a fresh download {fault}")


def _validated_image_ids(value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise InvalidScanImages(value)
    unique: list[str] = []
    for index, image_id in enumerate(value):
        if not isinstance(image_id, str) or not _IMAGE_ID_RE.fullmatch(image_id):
            raise InvalidScanImages(image_id, index=index)
        if image_id not in unique:
            unique.append(image_id)
    return unique


def scan(image_ids: object, severity: str, ignorefile: Path, *, env: dict[str, str] | None = None) -> int:
    """Run one local-Docker Trivy scan per distinct immutable image ID."""
    ids = _validated_image_ids(image_ids)
    if severity not in _SEVERITIES:
        raise InvalidScanSeverity(severity)
    ignorefile = Path(ignorefile)
    if not ignorefile.is_file():
        raise InvalidTrivyIgnorefile(ignorefile)

    scan_env = dict(os.environ if env is None else env)
    cache_dir = scan_env.get("TRIVY_CACHE_DIR")
    if not cache_dir:
        raise MissingTrivyCache()

    exit_code = _SEVERITIES[severity]
    failed = False
    for image_id in ids:
        _ensure_current_database(cache_dir, scan_env)
        command = [
            "trivy",
            "image",
            "--image-src",
            "docker",
            "--ignore-unfixed",
            "--format",
            "table",
            "--scanners",
            "vuln,secret",
            "--severity",
            severity,
            "--exit-code",
            exit_code,
            "--ignorefile",
            str(ignorefile),
            "--cache-dir",
            cache_dir,
            "--skip-db-update",
            "--timeout",
            "10m",
            image_id,
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                env=scan_env,
                timeout=_SCAN_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            sys.stderr.write(f"Trivy failed or timed out scanning immutable image {image_id}\n")
            failed = True
            continue
        if result.returncode != 0:
            failed = True
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example:\n  uv run python scripts/scan_images.py --image-ids image-ids.json --severity HIGH --ignorefile .trivyignore",
    )
    parser.add_argument("--image-ids", type=Path, required=True, help="JSON file containing immutable image IDs")
    parser.add_argument("--severity", choices=sorted(_SEVERITIES), required=True)
    parser.add_argument("--ignorefile", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        image_ids = json.loads(args.image_ids.read_text(encoding="utf-8"))
        return scan(image_ids, args.severity, args.ignorefile)
    except (OSError, json.JSONDecodeError, TrivyScanError) as exc:
        sys.stderr.write(f"Trivy image scan: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
