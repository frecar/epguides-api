"""Docker builds fetch Debian packages over HTTPS only.

CI runners allow TCP 443 egress only, so each `RUN` that calls `apt-get` rewrites the deb822 source
list to HTTPS before apt contacts a mirror.
"""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"
HTTPS_SOURCES_REWRITE = "sed -i 's|^URIs: http://|URIs: https://|' /etc/apt/sources.list.d/debian.sources"


def _apt_runs() -> list[str]:
    logical_text = DOCKERFILE.read_text().replace("\\\n", " ")
    return [line for line in logical_text.splitlines() if line.startswith("RUN ") and "apt-get" in line]


def test_every_apt_run_rewrites_debian_sources_to_https_before_apt_get() -> None:
    runs = _apt_runs()

    assert runs, "the Dockerfile installs packages with apt-get"
    for run in runs:
        assert 0 <= run.find(HTTPS_SOURCES_REWRITE) < run.index("apt-get"), run[:140]


def test_no_plain_http_debian_mirror_is_named() -> None:
    assert not re.search(r"http://(deb|security)\.debian\.org", DOCKERFILE.read_text())
