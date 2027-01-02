"""Image scans run only against a vulnerability database that is current."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from scripts import scan_images

IMAGES = ["sha256:" + "a" * 64, "sha256:" + "b" * 64]


def _write_database(cache, *, updated=-1.0, expires=23.0, downloaded=-0.5) -> None:
    now = datetime.now(UTC)
    database = cache / "db"
    database.mkdir(parents=True, exist_ok=True)
    (database / "trivy.db").write_bytes(b"database")
    stamps = {"UpdatedAt": updated, "NextUpdate": expires, "DownloadedAt": downloaded}
    metadata = {
        key: (now + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.%f789Z") for key, hours in stamps.items()
    }
    (database / "metadata.json").write_text(json.dumps(metadata))


class _Trivy:
    def __init__(self, cache, *, download=None, returncode=0):
        self.cache = cache
        self.download = download
        self.returncode = returncode
        self.downloads = []
        self.scans = []

    def __call__(self, command, *, env, **_):
        if "--download-db-only" in command:
            self.downloads.append(env)
            if isinstance(self.download, BaseException):
                raise self.download
            if self.download is not None:
                _write_database(self.cache, **self.download)
            return subprocess.CompletedProcess(command, self.returncode)
        assert "--skip-db-update" in command
        self.scans.append(command[-1])
        return subprocess.CompletedProcess(command, 0)


def _scan(tmp_path, trivy) -> int:
    ignore = tmp_path / "ignore"
    ignore.write_text("")
    env = {"TRIVY_CACHE_DIR": str(tmp_path / "cache"), "TRIVY_SKIP_DB_UPDATE": "true"}
    with patch.object(scan_images.subprocess, "run", side_effect=trivy):
        return scan_images.scan(IMAGES, "CRITICAL", ignore, env=env)


def _corrupt(cache) -> None:
    _write_database(cache)
    (cache / "db" / "metadata.json").write_text("{not json")


def _empty_content(cache) -> None:
    _write_database(cache)
    (cache / "db" / "trivy.db").write_bytes(b"")


UNUSABLE = {
    "missing": lambda cache: None,
    "corrupt": _corrupt,
    "empty": _empty_content,
    "expired": lambda cache: _write_database(cache, updated=-30, expires=-6),
    "future": lambda cache: _write_database(cache, updated=2, expires=26),
    "future download": lambda cache: _write_database(cache, downloaded=2),
}


def test_a_current_database_is_reused(tmp_path) -> None:
    _write_database(tmp_path / "cache")
    trivy = _Trivy(tmp_path / "cache")
    assert _scan(tmp_path, trivy) == 0
    assert trivy.downloads == [] and trivy.scans == IMAGES


@pytest.mark.parametrize("state", UNUSABLE)
def test_an_unusable_database_is_replaced_once_and_the_replacement_reused(state, tmp_path) -> None:
    UNUSABLE[state](tmp_path / "cache")
    trivy = _Trivy(tmp_path / "cache", download={})
    assert _scan(tmp_path, trivy) == 0
    assert len(trivy.downloads) == 1 and trivy.scans == IMAGES
    assert "TRIVY_SKIP_DB_UPDATE" not in trivy.downloads[0]


@pytest.mark.parametrize(
    ("download", "returncode", "reason"),
    [
        (None, 1, "the download exited with code 1"),
        (None, 0, "trivy.db is missing or empty"),
        ({"updated": -200, "expires": -176}, 0, "has passed"),
        ({"updated": 2, "expires": 26}, 0, "dated in the future"),
        (OSError("no trivy"), 0, "failed or timed out"),
        (subprocess.TimeoutExpired("trivy", 600), 0, "failed or timed out"),
    ],
)
def test_no_image_is_scanned_without_a_current_database(download, returncode, reason, tmp_path) -> None:
    UNUSABLE["expired"](tmp_path / "cache")
    trivy = _Trivy(tmp_path / "cache", download=download, returncode=returncode)
    with pytest.raises(scan_images.NoCurrentTrivyDatabase, match=reason):
        _scan(tmp_path, trivy)
    assert trivy.scans == []


def test_the_newest_published_database_is_scanned_with_its_age_while_the_publisher_is_silent(tmp_path, capsys) -> None:
    trivy = _Trivy(tmp_path / "cache", download={"updated": -144, "expires": -120})
    assert _scan(tmp_path, trivy) == 0
    assert len(trivy.downloads) == 1 and trivy.scans == IMAGES
    assert "::warning title=Old Trivy database::" in capsys.readouterr().out


def test_findings_still_fail_the_scan_on_an_old_database(tmp_path) -> None:
    trivy = _Trivy(tmp_path / "cache", download={"updated": -144, "expires": -120})

    def with_finding(command, **kwargs):
        result = trivy(command, **kwargs)
        if "--download-db-only" in command:
            return result
        return subprocess.CompletedProcess(command, 1)

    assert _scan(tmp_path, with_finding) == 1
