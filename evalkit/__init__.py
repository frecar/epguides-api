"""LLM product evals: small self-refreshing corpora scored exactly against a noise-banded baseline.

The consumer API is ``evalkit`` plus the types a capability module imports.
"""

from __future__ import annotations

from evalkit.case import Case
from evalkit.scorers import field_match, label_match, set_overlap

__all__ = ["Case", "field_match", "label_match", "set_overlap"]
