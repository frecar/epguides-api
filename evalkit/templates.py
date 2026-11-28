"""Workflow template a consumer copies into ``.github/workflows/`` (``evalkit ci-template``).

A path-filtered advisory PR job that scores against the ``eval-state`` branch and posts one sticky
score table. The scheduled drift run is ``evalkit nightly``.
"""

from __future__ import annotations

from importlib.resources import files


def _template(name: str) -> str:
    return files("evalkit").joinpath("workflows", name).read_text(encoding="utf-8")


def pr_workflow(paths: list[str]) -> str:
    return _template("eval-pr.yml").replace('      - "__PATHS__"', "\n".join(f'      - "{path}"' for path in paths))
