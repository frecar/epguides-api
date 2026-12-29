"""
Natural-language episode filtering: deterministic metadata rules with gateway LLM fallback.

Common structured phrases (pilots, season premieres/finales, specific seasons or
episodes, release years, literal title queries) resolve directly over the full
episode list without calling an LLM. Free-text semantic queries are evaluated
through the configured OpenAI-compatible gateway in bounded chunks.
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from epguides_api.core.config import settings

logger = logging.getLogger(__name__)

_THINK_TAG_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)

_LLM_TIMEOUT_SECONDS = 30.0
_MAX_EPISODES_FOR_CONTEXT = 100
_MAX_LLM_CHUNKS = 5
MAX_LLM_CANDIDATES = _MAX_EPISODES_FOR_CONTEXT * _MAX_LLM_CHUNKS
_LLM_CHUNK_CONCURRENCY = 3

_LLM_MAX_ATTEMPTS = 2
_LLM_RETRY_BACKOFF_SECONDS = 0.5


class NaturalLanguageFilterStatus(StrEnum):
    OK = "ok"
    UNAVAILABLE = "unavailable"
    CANDIDATE_LIMIT_EXCEEDED = "candidate_limit_exceeded"


@dataclass(frozen=True)
class NaturalLanguageFilterResult:
    episodes: list[dict[str, Any]]
    status: NaturalLanguageFilterStatus = NaturalLanguageFilterStatus.OK
    source: Literal["structured", "llm", "empty"] = "empty"
    model_calls: int = 0
    reason: str | None = None


_WORD_NUMBERS: dict[str, int] = {
    "first": 1,
    "one": 1,
    "second": 2,
    "two": 2,
    "third": 3,
    "three": 3,
    "fourth": 4,
    "four": 4,
    "fifth": 5,
    "five": 5,
    "sixth": 6,
    "six": 6,
    "seventh": 7,
    "seven": 7,
    "eighth": 8,
    "eight": 8,
    "ninth": 9,
    "nine": 9,
    "tenth": 10,
    "ten": 10,
    "eleventh": 11,
    "eleven": 11,
    "twelfth": 12,
    "twelve": 12,
    "thirteenth": 13,
    "thirteen": 13,
    "fourteenth": 14,
    "fourteen": 14,
    "fifteenth": 15,
    "fifteen": 15,
    "sixteenth": 16,
    "sixteen": 16,
    "seventeenth": 17,
    "seventeen": 17,
    "eighteenth": 18,
    "eighteen": 18,
    "nineteenth": 19,
    "nineteen": 19,
    "twentieth": 20,
    "twenty": 20,
}

_ORDINAL_DIGITS_RE = re.compile(r"^(\d+)(?:st|nd|rd|th)?$")
_PILOT_RE = re.compile(
    r"^(?:the\s+)?(?:(?:very\s+)?first\s+episode(?:\s+ever|\s+of\s+the\s+(?:show|series))?"
    r"|pilot(?:\s+episode)?|series\s+premiere|opening\s+episode(?:\s+of\s+the\s+(?:show|series))?)$"
)
_SERIES_FINALE_RE = re.compile(
    r"^(?:the\s+)?(?:(?:very\s+)?(?:last|final)\s+episode(?:\s+ever|\s+of\s+the\s+(?:show|series))?|series\s+finale)$"
)
_ALL_PREMIERES_RE = re.compile(
    r"^(?:all\s+)?(?:the\s+)?(?:season\s+premieres?|premiere\s+episodes?|opening\s+episodes?)$"
)
_ALL_FINALES_RE = re.compile(r"^(?:all\s+)?(?:the\s+)?(?:season\s+finales?|finale\s+episodes?|finales?)$")
_SHORT_SE_RE = re.compile(r"^(?:s0*(\d+)\s*e0*(\d+)|0*(\d+)x0*(\d+))$")
_SEASON_EPISODE_RE = re.compile(
    r"^(?:the\s+)?(?:season\s+(\S+)\s+episode\s+(\S+)"
    r"|episode\s+(\S+)\s+(?:of|in)\s+(?:the\s+)?season\s+(\S+)"
    r"|episode\s+(\S+)\s+(?:of|in)\s+(?:the\s+)?(\S+)\s+season"
    r"|(\S+)\s+episode\s+(?:of|in)\s+(?:the\s+)?season\s+(\S+)"
    r"|(\S+)\s+episode\s+(?:of|in)\s+(?:the\s+)?(\S+)\s+season)$"
)
_SEASON_PREMIERE_RE = re.compile(
    r"^(?:the\s+)?(?:season\s+(\S+)\s+(?:premiere|opener|opening\s+episode|first\s+episode)"
    r"|(\S+)\s+season\s+(?:premiere|opener|opening\s+episode|first\s+episode)"
    r"|(?:premiere|opener|opening\s+episode|first\s+episode)\s+(?:of|in)\s+(?:the\s+)?(?:season\s+(\S+)|(\S+)\s+season))$"
)
_SEASON_FINALE_RE = re.compile(
    r"^(?:the\s+)?(?:season\s+(\S+)\s+(?:finale|final\s+episode|last\s+episode)"
    r"|(\S+)\s+season\s+(?:finale|final\s+episode|last\s+episode)"
    r"|(?:finale|final\s+episode|last\s+episode)\s+(?:of|in)\s+(?:the\s+)?(?:season\s+(\S+)|(\S+)\s+season))$"
)
_WHOLE_SEASON_RE = re.compile(
    r"^(?:(?:all(?:\s+episodes)?|every\s+episode|episodes?)\s+(?:of|in|from)\s+)?"
    r"(?:the\s+)?(?:season\s+(\S+)|(\S+)\s+season)$"
)
_OVERALL_EPISODE_RE = re.compile(
    r"^(?:the\s+)?(?:(?:overall\s+)?episode\s+#?(\d+)|(\d+)(?:st|nd|rd|th)\s+(?:overall\s+)?episode)$"
)
_YEAR_RE = re.compile(
    r"^(?:(?:episodes?\s+)?(?:(?:aired|released)(?:\s+in)?|from|in)\s+((?:19|20)\d{2})|((?:19|20)\d{2})\s+episodes?)$"
)
_TITLE_CONTAINS_RE = re.compile(
    r"^(?:title\s+contains\s+(.+)|episodes?\s+titled\s+(.+)|episodes?\s+with\s+(.+?)\s+in\s+(?:the\s+)?title)$",
    re.IGNORECASE,
)


def _parse_allowed_hosts(value: str) -> frozenset[str]:
    """Parse comma-separated host allow-list into a frozenset of lowercase hostnames."""
    return frozenset(h.strip().lower() for h in value.split(",") if h.strip())


_ALLOWED_LLM_HOSTS = _parse_allowed_hosts(os.environ.get("ALLOWED_LLM_HOSTS", ""))


def _parse_number_token(token: str) -> int | None:
    cleaned = token.strip().lower()
    if cleaned in _WORD_NUMBERS:
        return _WORD_NUMBERS[cleaned]
    match = _ORDINAL_DIGITS_RE.fullmatch(cleaned)
    if match:
        value = int(match.group(1))
        return value if value >= 1 else None
    return None


def _episodes_by_season(episodes: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for ep in episodes:
        season = ep.get("season")
        if isinstance(season, int):
            grouped.setdefault(season, []).append(ep)
    return grouped


def _resolve_season_token(token: str, by_season: dict[int, list[dict[str, Any]]]) -> int | None:
    cleaned = token.strip().lower()
    if cleaned in {"last", "final", "latest"}:
        return max(by_season) if by_season else None
    return _parse_number_token(cleaned)


def _episode_release_year(episode: dict[str, Any]) -> int | None:
    raw = episode.get("release_date")
    if isinstance(raw, datetime | date):
        return raw.year
    if isinstance(raw, str) and len(raw) >= 4 and raw[:4].isdigit():
        return int(raw[:4])
    return None


def _first_match_group(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group is not None)


def _episode_identity(episode: dict[str, Any]) -> tuple[object, object, object]:
    return (episode.get("season"), episode.get("number"), episode.get("title"))


def _intersect_candidates(
    matched: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    allowed = {_episode_identity(ep) for ep in candidates}
    return [ep for ep in matched if _episode_identity(ep) in allowed]


def resolve_structured_natural_language_query(
    query: str,
    episodes: list[dict[str, Any]],
    *,
    all_episodes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """Resolve common structured episode queries deterministically across any show length.

    Show-global phrases (pilot, series finale, season premieres/finales, overall episode N)
    are resolved against ``all_episodes`` when provided and then intersected with the
    filtered ``episodes`` candidates so combining structured filters with ``nlq`` never
    redefines what "pilot" or "finale" means.

    Returns the matching episode list (which may be empty if the requested season/episode
    does not exist) when the query is handled deterministically, or ``None`` if the query
    requires semantic LLM evaluation.
    """
    stripped = re.sub(r"\s+", " ", query.strip()).rstrip("?.!").strip()
    if not stripped:
        return None

    reference = all_episodes if all_episodes is not None else episodes

    title_match = _TITLE_CONTAINS_RE.fullmatch(stripped)
    if title_match:
        term = _first_match_group(title_match).strip().strip("\"'").strip()
        if not term:
            return None
        needle = term.lower()
        return [ep for ep in episodes if needle in str(ep.get("title", "")).lower()]

    normalized = stripped.lower()
    by_season = _episodes_by_season(reference)

    if _PILOT_RE.fullmatch(normalized):
        matched = [reference[0]] if reference else []
        return _intersect_candidates(matched, episodes)

    if _SERIES_FINALE_RE.fullmatch(normalized):
        matched = [reference[-1]] if reference else []
        return _intersect_candidates(matched, episodes)

    if _ALL_PREMIERES_RE.fullmatch(normalized):
        matched = [season_eps[0] for _, season_eps in sorted(by_season.items()) if season_eps]
        return _intersect_candidates(matched, episodes)

    if _ALL_FINALES_RE.fullmatch(normalized):
        matched = [season_eps[-1] for _, season_eps in sorted(by_season.items()) if season_eps]
        return _intersect_candidates(matched, episodes)

    if short_se := _SHORT_SE_RE.fullmatch(normalized):
        s_raw, e_raw = (
            (short_se.group(1), short_se.group(2)) if short_se.group(1) else (short_se.group(3), short_se.group(4))
        )
        short_season, short_ep = int(s_raw), int(e_raw)
        return [ep for ep in episodes if ep.get("season") == short_season and ep.get("number") == short_ep]

    if se_match := _SEASON_EPISODE_RE.fullmatch(normalized):
        groups = se_match.groups()
        if groups[0] is not None:
            season_tok, ep_tok = groups[0], groups[1]
        elif groups[2] is not None:
            ep_tok, season_tok = groups[2], groups[3]
        elif groups[4] is not None:
            ep_tok, season_tok = groups[4], groups[5]
        elif groups[6] is not None:
            ep_tok, season_tok = groups[6], groups[7]
        else:
            ep_tok, season_tok = groups[8], groups[9]
        season_num = _resolve_season_token(season_tok, by_season)
        ep_num = _parse_number_token(ep_tok)
        if season_num is not None and ep_num is not None:
            return [ep for ep in episodes if ep.get("season") == season_num and ep.get("number") == ep_num]

    if prem_match := _SEASON_PREMIERE_RE.fullmatch(normalized):
        season_num = _resolve_season_token(_first_match_group(prem_match), by_season)
        if season_num is not None:
            season_eps = by_season.get(season_num, [])
            return _intersect_candidates([season_eps[0]] if season_eps else [], episodes)

    if fin_match := _SEASON_FINALE_RE.fullmatch(normalized):
        season_num = _resolve_season_token(_first_match_group(fin_match), by_season)
        if season_num is not None:
            season_eps = by_season.get(season_num, [])
            return _intersect_candidates([season_eps[-1]] if season_eps else [], episodes)

    if whole_match := _WHOLE_SEASON_RE.fullmatch(normalized):
        season_num = _resolve_season_token(_first_match_group(whole_match), by_season)
        if season_num is not None:
            return _intersect_candidates(list(by_season.get(season_num, [])), episodes)

    if overall_match := _OVERALL_EPISODE_RE.fullmatch(normalized):
        target = int(_first_match_group(overall_match))
        if target < 1:
            return []
        candidate_seasons = {ep.get("season") for ep in episodes if isinstance(ep.get("season"), int)}
        if all_episodes is not None and "overall" not in normalized and len(candidate_seasons) == 1:
            return [ep for ep in episodes if ep.get("number") == target]
        by_num = [ep for ep in reference if ep.get("episode_number") == target]
        if by_num:
            return _intersect_candidates(by_num, episodes)
        if any(ep.get("episode_number") is not None for ep in reference):
            return []
        matched = [reference[target - 1]] if target <= len(reference) else []
        return _intersect_candidates(matched, episodes)

    if year_match := _YEAR_RE.fullmatch(normalized):
        target_year = int(_first_match_group(year_match))
        return [ep for ep in episodes if _episode_release_year(ep) == target_year]

    return None


async def filter_episodes_by_natural_language(
    query: str,
    episodes: list[dict[str, Any]],
    *,
    all_episodes: list[dict[str, Any]] | None = None,
) -> NaturalLanguageFilterResult:
    """Apply a natural-language filter with deterministic structured resolution and chunked LLM fallback."""
    if not episodes:
        return NaturalLanguageFilterResult(episodes=[], status=NaturalLanguageFilterStatus.OK, source="empty")

    structured = resolve_structured_natural_language_query(query, episodes, all_episodes=all_episodes)
    if structured is not None:
        return NaturalLanguageFilterResult(
            episodes=structured,
            status=NaturalLanguageFilterStatus.OK,
            source="structured",
            model_calls=0,
        )

    if len(episodes) > MAX_LLM_CANDIDATES:
        return NaturalLanguageFilterResult(
            episodes=[],
            status=NaturalLanguageFilterStatus.CANDIDATE_LIMIT_EXCEEDED,
            source="llm",
            model_calls=0,
            reason=f"candidate count {len(episodes)} exceeds limit {MAX_LLM_CANDIDATES}",
        )

    if not settings.LLM_ENABLED:
        logger.debug("LLM not enabled, skipping natural language parsing")
        return NaturalLanguageFilterResult(
            episodes=[],
            status=NaturalLanguageFilterStatus.UNAVAILABLE,
            source="llm",
            model_calls=0,
            reason="LLM inference is disabled",
        )

    base_url = _get_llm_base_url()
    if base_url is None:
        return NaturalLanguageFilterResult(
            episodes=[],
            status=NaturalLanguageFilterStatus.UNAVAILABLE,
            source="llm",
            model_calls=0,
            reason="LLM gateway URL is not configured or not permitted",
        )

    chunks = [
        episodes[offset : offset + _MAX_EPISODES_FOR_CONTEXT]
        for offset in range(0, len(episodes), _MAX_EPISODES_FOR_CONTEXT)
    ]
    semaphore = asyncio.Semaphore(_LLM_CHUNK_CONCURRENCY)

    async def _run_chunk(chunk: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        async with semaphore:
            try:
                return await _query_llm(query, chunk, base_url=base_url)
            except (httpx.RequestError, httpx.InvalidURL, json.JSONDecodeError) as e:
                logger.error("Error using LLM for query parsing: %s", e, exc_info=True)
                return None

    chunk_results = await asyncio.gather(*(_run_chunk(chunk) for chunk in chunks))
    if any(chunk_result is None for chunk_result in chunk_results):
        return NaturalLanguageFilterResult(
            episodes=[],
            status=NaturalLanguageFilterStatus.UNAVAILABLE,
            source="llm",
            model_calls=len(chunks),
            reason="LLM gateway request failed or returned an invalid response",
        )

    merged: list[dict[str, Any]] = []
    for chunk_result in chunk_results:
        assert chunk_result is not None
        merged.extend(chunk_result)

    return NaturalLanguageFilterResult(
        episodes=merged,
        status=NaturalLanguageFilterStatus.OK,
        source="llm",
        model_calls=len(chunks),
    )


async def parse_natural_language_query(
    query: str,
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """
    Filter episodes by natural language query.

    Resolves common structured phrases deterministically and uses the configured LLM
    gateway for free-text queries; `evals/nl_query/cases.jsonl` is the spec.

    Returns:
        Filtered episodes matching the query, or None if free-text inference is
        unavailable or exceeds the candidate limit.
    """
    result = await filter_episodes_by_natural_language(query, episodes)
    if result.status != NaturalLanguageFilterStatus.OK:
        return None
    return result.episodes


def _get_llm_base_url() -> str | None:
    """Return the configured LLM base URL if it satisfies endpoint policy.

    When `ALLOWED_LLM_HOSTS` is empty (default), any configured URL is accepted.
    When set, only listed hosts pass — unless `LLM_ALLOW_EXTERNAL=true` is set
    for deliberate experiments with a non-listed endpoint.
    """
    base_url = _normalize_base_url(settings.LLM_API_URL)
    if base_url is None:
        logger.debug("LLM API URL not configured, skipping natural language parsing")
        return None

    if not _ALLOWED_LLM_HOSTS:
        return base_url

    if settings.LLM_ALLOW_EXTERNAL:
        return base_url

    host = (urlsplit(base_url).hostname or "").lower()
    if host in _ALLOWED_LLM_HOSTS:
        return base_url

    logger.warning(
        "Ignoring LLM API URL %s; not in ALLOWED_LLM_HOSTS (set LLM_ALLOW_EXTERNAL=true to override)", base_url
    )
    return None


def _normalize_base_url(url: str | None) -> str | None:
    """Normalize an LLM gateway base URL without accepting empty values."""
    if url is None:
        return None
    stripped = url.strip().rstrip("/")
    if not stripped:
        return None
    parsed = urlsplit(stripped)
    if not parsed.scheme or not parsed.netloc:
        return None
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


async def _query_llm(
    query: str,
    episodes: list[dict[str, Any]],
    *,
    base_url: str | None = None,
) -> list[dict[str, Any]] | None:
    """
    Make actual LLM API call to filter one bounded episode chunk.

    Args:
        query: Search query.
        episodes: Episodes to filter.

    Returns:
        Filtered episodes or None on error.
    """
    episode_context: list[dict[str, Any]] = []
    for ep in episodes[:_MAX_EPISODES_FOR_CONTEXT]:
        ep_data: dict[str, Any] = {
            "idx": len(episode_context),
            "s": ep.get("season"),
            "e": ep.get("number"),
            "title": ep.get("title"),
            "date": str(ep.get("release_date")),
        }
        summary = ep.get("summary")
        if summary:
            ep_data["plot"] = summary[:150] + "..." if len(summary) > 150 else summary
        episode_context.append(ep_data)
    episode_summaries = episode_context

    prompt = _build_prompt(query, episode_summaries)

    llm_base_url = base_url or _get_llm_base_url()
    if llm_base_url is None:
        return None

    async with httpx.AsyncClient(timeout=_LLM_TIMEOUT_SECONDS) as client:
        for attempt in range(1, _LLM_MAX_ATTEMPTS + 1):
            try:
                response = await client.post(
                    f"{llm_base_url}/chat/completions",
                    headers=_build_headers(),
                    json={
                        "model": settings.LLM_MODEL_NAME,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                        "max_tokens": 100,
                        "response_format": {"type": "json_object"},
                    },
                )
            except httpx.RequestError as exc:
                if attempt >= _LLM_MAX_ATTEMPTS:
                    logger.warning("LLM request failed after %d attempt(s): %s", attempt, exc)
                    return None
                await asyncio.sleep(_LLM_RETRY_BACKOFF_SECONDS)
                continue

            status = response.status_code
            if status == 200:
                return _parse_llm_response(response.json(), episodes, query)

            if (status == 429 or 500 <= status < 600) and attempt < _LLM_MAX_ATTEMPTS:
                logger.warning(
                    "LLM API returned status %d (attempt %d/%d), retrying", status, attempt, _LLM_MAX_ATTEMPTS
                )
                await asyncio.sleep(_retry_delay(response))
                continue

            logger.warning("LLM API returned status %d", status)
            return None

    return None  # pragma: no cover - unreachable (loop always returns for _LLM_MAX_ATTEMPTS >= 1)


def _retry_delay(response: httpx.Response) -> float:
    """Seconds to wait before the next retry, honoring a numeric `Retry-After` header."""
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except TypeError, ValueError:
            pass
    return _LLM_RETRY_BACKOFF_SECONDS


def _build_prompt(query: str, episode_summaries: list[dict[str, Any]]) -> str:
    """Build the LLM prompt for episode filtering."""
    seasons: dict[int, list[int]] = {}
    for ep in episode_summaries:
        s = ep.get("s", 0)
        if s not in seasons:
            seasons[s] = []
        seasons[s].append(ep.get("idx", 0))

    season_info = ", ".join([f"S{s}: eps {min(eps)}-{max(eps)}" for s, eps in sorted(seasons.items())])

    return f"""Find episodes matching the query. Return their idx values as a JSON object.

DATA FIELDS: idx (use this for output), s (season), e (episode number), title, date, plot

SEASON STRUCTURE: {season_info}

RULES:
- "season finale" = highest episode number in each season
- "season premiere" = episode 1 of each season
- "pilot" = first episode ever (idx 0)
- For plot searches, check the "plot" field
- BE STRICT: Return {{"idx": []}} if no clear match

Query: "{query}"

Episodes:
{json.dumps(episode_summaries)}

Return ONLY a JSON object with an "idx" array, e.g. {{"idx": [0,5,12]}} or {{"idx": []}}. No text."""


def _build_headers() -> dict[str, str]:
    """Build HTTP headers for LLM API request."""
    headers = {"Content-Type": "application/json"}
    if settings.LLM_API_KEY:
        headers["Authorization"] = f"Bearer {settings.LLM_API_KEY}"
    return headers


def _parse_llm_response(
    result: dict[str, Any],
    episodes: list[dict[str, Any]],
    query: str,
) -> list[dict[str, Any]] | None:
    """
    Parse LLM response and extract matching episodes.

    Args:
        result: Raw LLM API response.
        episodes: Original episode list.
        query: Original query (for logging).

    Returns:
        Filtered episodes or None on parse error.
    """
    content = result.get("choices", [{}])[0].get("message", {}).get("content", "[]")

    content = _THINK_TAG_RE.sub("", content).strip()

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        logger.warning("Failed to parse LLM response as JSON: %s", content)
        return None

    if isinstance(parsed, dict):
        indices = parsed.get("idx", parsed.get("indices"))
    elif isinstance(parsed, list):
        indices = parsed
    else:
        return None

    if not isinstance(indices, list):
        return None

    valid_indices = sorted({i for i in indices if isinstance(i, int) and 0 <= i < len(episodes)})
    filtered = [episodes[i] for i in valid_indices]

    logger.info(
        "LLM filtered %d episodes to %d for query: %s",
        len(episodes),
        len(filtered),
        query,
    )

    return filtered
