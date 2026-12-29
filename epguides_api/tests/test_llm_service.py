"""
Tests for LLM service functionality.

Tests natural language query parsing with proper mocking and environment handling.
Uses actual settings from .env file where appropriate.
"""

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from epguides_api.core.config import settings
from epguides_api.services import llm_service

_TEST_LLM_URL = "https://llm.example.com/v1"
_ALT_LLM_URL = "https://llm.alt.example.com/v1"


@pytest.fixture
def allow_listed_hosts(monkeypatch):
    """Configure the module's host allow-list to `llm.example.com` for one test."""
    monkeypatch.setattr(
        llm_service,
        "_ALLOWED_LLM_HOSTS",
        llm_service._parse_allowed_hosts("llm.example.com"),
    )


@pytest.fixture
def no_host_enforcement(monkeypatch):
    """Default state: empty allow-list -> no host enforcement."""
    monkeypatch.setattr(llm_service, "_ALLOWED_LLM_HOSTS", frozenset())


def _configure_settings(mock_settings):
    """Apply the common enabled-LLM settings used by the HTTP-level tests."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = "test-key"
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"


def _make_response(status_code, *, content=None, headers=None):
    """Build a mock httpx response with a synchronous `.json()` and real `.headers`."""
    response = AsyncMock()
    response.status_code = status_code
    response.headers = headers or {}
    if content is not None:
        response.json = lambda: {"choices": [{"message": {"content": content}}]}
    return response


def _make_client(mock_client_class, *, post):
    """Wire a mock async-context-manager httpx client whose `.post` is `post`."""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = post
    mock_client_class.return_value = mock_client
    return mock_client


def _content_response(content):
    """Wrap raw model `content` in the OpenAI-style chat-completion envelope."""
    return {"choices": [{"message": {"content": content}}]}


_PARSE_EPISODES = [
    {"season": 1, "number": 1, "title": "Pilot"},
    {"season": 1, "number": 2, "title": "Cat"},
    {"season": 2, "number": 1, "title": "Seven"},
]


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_llm_disabled_returns_none(mock_settings, no_host_enforcement):
    """Test that LLM returns None when disabled."""
    mock_settings.LLM_ENABLED = False
    mock_settings.LLM_API_URL = settings.LLM_API_URL
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])
    assert result is None


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_llm_no_api_url_returns_none(mock_settings, no_host_enforcement):
    """Test that LLM returns None when API URL is not configured."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = None
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])
    assert result is None


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service._query_llm", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
async def test_llm_url_outside_allow_list_is_blocked(mock_settings, mock_query_llm, allow_listed_hosts):
    """When ALLOWED_LLM_HOSTS is set, non-listed hosts are ignored by default."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _ALT_LLM_URL
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])

    assert result is None
    mock_query_llm.assert_not_called()


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service._query_llm", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
async def test_llm_allow_external_overrides_allow_list(mock_settings, mock_query_llm, allow_listed_hosts):
    """LLM_ALLOW_EXTERNAL=true bypasses the host allow-list for deliberate experiments."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _ALT_LLM_URL + "/"
    mock_settings.LLM_ALLOW_EXTERNAL = True
    mock_settings.LLM_MODEL_NAME = "auto"
    mock_query_llm.return_value = [{"title": "Test"}]

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])

    assert result == [{"title": "Test"}]
    mock_query_llm.assert_awaited_once_with(
        "test query",
        [{"title": "Test"}],
        base_url=_ALT_LLM_URL,
    )


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service._query_llm", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
async def test_llm_no_allow_list_accepts_any_host(mock_settings, mock_query_llm, no_host_enforcement):
    """Default behavior: empty allow-list -> any configured URL is accepted."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _ALT_LLM_URL + "/"
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"
    mock_query_llm.return_value = [{"title": "Test"}]

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])

    assert result == [{"title": "Test"}]
    mock_query_llm.assert_awaited_once_with(
        "test query",
        [{"title": "Test"}],
        base_url=_ALT_LLM_URL,
    )


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service._query_llm", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
async def test_llm_gateway_url_normalized(mock_settings, mock_query_llm, allow_listed_hosts):
    """Allow-listed gateway URLs are normalized before requests are built."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = f" {_TEST_LLM_URL}/ "
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"
    mock_query_llm.return_value = [{"title": "Test"}]

    result = await llm_service.parse_natural_language_query("test query", [{"title": "Test"}])

    assert result == [{"title": "Test"}]
    mock_query_llm.assert_awaited_once_with(
        "test query",
        [{"title": "Test"}],
        base_url=_TEST_LLM_URL,
    )


def test_normalize_base_url_rejects_blank_and_relative_urls():
    """Blank and relative LLM URLs are treated as unconfigured."""
    assert llm_service._normalize_base_url("   ") is None
    assert llm_service._normalize_base_url("llm.example.com/v1") is None


def test_parse_allowed_hosts_handles_whitespace_and_case():
    """`_parse_allowed_hosts` strips whitespace, lowercases, and drops empties."""
    assert llm_service._parse_allowed_hosts("") == frozenset()
    assert llm_service._parse_allowed_hosts(" , ") == frozenset()
    assert llm_service._parse_allowed_hosts("LLM.Example.Com") == frozenset({"llm.example.com"})
    assert llm_service._parse_allowed_hosts("a.example.com, B.Example.Com ,") == frozenset(
        {"a.example.com", "b.example.com"}
    )


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_query_llm_returns_none_when_policy_rejects_url(mock_settings, allow_listed_hosts):
    """The lower-level query helper also enforces URL policy."""
    mock_settings.LLM_API_URL = "llm.example.com/v1"
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service._query_llm("test query", [{"title": "Test"}])

    assert result is None


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_llm_empty_episodes_returns_empty_list(mock_settings, no_host_enforcement):
    """Test that LLM returns empty list when no episodes provided, even if LLM is disabled."""
    mock_settings.LLM_ENABLED = False
    mock_settings.LLM_API_URL = None
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service.parse_natural_language_query("test query", [])
    assert result == []


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_successful_query(mock_client_class, mock_settings, no_host_enforcement):
    """Test successful LLM query parsing."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = settings.LLM_API_KEY or "test-key"
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [
        {"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"},
        {"season": 1, "number": 2, "title": "Cat's in the Bag", "release_date": "2008-01-27"},
        {"season": 2, "number": 1, "title": "Seven Thirty-Seven", "release_date": "2009-03-08"},
    ]

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = lambda: {"choices": [{"message": {"content": "[0, 2]"}}]}

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client_class.return_value = mock_client

    result = await llm_service.parse_natural_language_query("episodes with pilot or seven", episodes)

    assert result is not None
    assert len(result) == 2
    assert result[0]["title"] == "Pilot"
    assert result[1]["title"] == "Seven Thirty-Seven"

    mock_client.post.assert_called_once()
    call_args = mock_client.post.call_args
    expected_url = f"{mock_settings.LLM_API_URL}/chat/completions"
    assert call_args[0][0] == expected_url
    expected_auth = f"Bearer {mock_settings.LLM_API_KEY}" if mock_settings.LLM_API_KEY else ""
    assert call_args[1]["headers"]["Authorization"] == expected_auth
    assert "messages" in call_args[1]["json"]
    assert call_args[1]["json"]["model"] == "auto"
    assert call_args[1]["json"]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_no_api_key(mock_client_class, mock_settings, no_host_enforcement):
    """Test LLM query without API key - should not send Authorization header."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = None
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = lambda: {"choices": [{"message": {"content": "[0]"}}]}

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client_class.return_value = mock_client

    result = await llm_service.parse_natural_language_query("test", episodes)

    assert result is not None
    call_args = mock_client.post.call_args
    assert "Authorization" not in call_args[1]["headers"]


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.asyncio.sleep", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_api_error(mock_client_class, mock_settings, mock_sleep, no_host_enforcement):
    """A persistent 5xx is retried once, then falls back cleanly (two attempts, None)."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = settings.LLM_API_KEY
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]

    mock_response = AsyncMock()
    mock_response.status_code = 500
    mock_response.headers = {}

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client_class.return_value = mock_client

    result = await llm_service.parse_natural_language_query("test", episodes)
    assert result is None
    assert mock_client.post.call_count == 2
    mock_sleep.assert_awaited_once_with(0.5)


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_invalid_json_response(mock_client_class, mock_settings, no_host_enforcement):
    """Test LLM with invalid JSON response."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = settings.LLM_API_KEY
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = lambda: {"choices": [{"message": {"content": "not valid json"}}]}

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_response)
    mock_client_class.return_value = mock_client

    result = await llm_service.parse_natural_language_query("test", episodes)
    assert result is None


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_chunks_episodes_beyond_100(mock_client_class, mock_settings, no_host_enforcement):
    """Shows with >100 episodes are evaluated in bounded 100-episode chunks and merged in order."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = settings.LLM_API_KEY
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [
        {"season": (i // 20) + 1, "number": (i % 20) + 1, "title": f"Episode {i + 1}", "release_date": "2008-01-20"}
        for i in range(120)
    ]

    responses = [
        _make_response(200, content='{"idx": [0]}'),
        _make_response(200, content='{"idx": [15]}'),
    ]
    post = AsyncMock(side_effect=responses)
    _make_client(mock_client_class, post=post)

    result = await llm_service.filter_episodes_by_natural_language("episodes about a lighthouse", episodes)

    assert result.status == llm_service.NaturalLanguageFilterStatus.OK
    assert result.source == "llm"
    assert result.model_calls == 2
    assert [ep["title"] for ep in result.episodes] == ["Episode 1", "Episode 116"]
    assert post.await_count == 2
    chunk_sizes = [
        len(json.loads(call.kwargs["json"]["messages"][0]["content"].split("Episodes:\n")[1].split("\n\nReturn")[0]))
        for call in post.await_args_list
    ]
    assert chunk_sizes == [100, 20]


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.asyncio.sleep", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_http_exception_handling(mock_client_class, mock_settings, mock_sleep, no_host_enforcement):
    """A persistent network error is retried once, then handled gracefully (None)."""
    mock_settings.LLM_ENABLED = True
    mock_settings.LLM_API_URL = _TEST_LLM_URL
    mock_settings.LLM_API_KEY = settings.LLM_API_KEY
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]

    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(side_effect=httpx.RequestError("Connection error"))
    mock_client_class.return_value = mock_client

    result = await llm_service.parse_natural_language_query("test", episodes)
    assert result is None
    assert mock_client.post.call_count == 2
    mock_sleep.assert_awaited_once_with(0.5)


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.asyncio.sleep", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_retries_on_5xx_then_succeeds(mock_client_class, mock_settings, mock_sleep, no_host_enforcement):
    """A transient 5xx is retried once; the second (200) response is used."""
    _configure_settings(mock_settings)
    episodes = [
        {"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"},
        {"season": 1, "number": 2, "title": "Cat", "release_date": "2008-01-27"},
    ]
    post = AsyncMock(side_effect=[_make_response(503), _make_response(200, content="[0]")])
    client = _make_client(mock_client_class, post=post)

    result = await llm_service.parse_natural_language_query("test", episodes)

    assert [ep["title"] for ep in result] == ["Pilot"]
    assert client.post.call_count == 2
    mock_sleep.assert_awaited_once_with(0.5)


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.asyncio.sleep", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_retries_on_429_and_honors_retry_after(
    mock_client_class, mock_settings, mock_sleep, no_host_enforcement
):
    """A 429 is retried, waiting for the numeric `Retry-After` header before the retry."""
    _configure_settings(mock_settings)
    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]
    post = AsyncMock(
        side_effect=[
            _make_response(429, headers={"Retry-After": "1"}),
            _make_response(200, content='{"idx": [0]}'),
        ]
    )
    client = _make_client(mock_client_class, post=post)

    result = await llm_service.parse_natural_language_query("test", episodes)

    assert [ep["title"] for ep in result] == ["Pilot"]
    assert client.post.call_count == 2
    mock_sleep.assert_awaited_once_with(1.0)


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.asyncio.sleep", new_callable=AsyncMock)
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_retry_after_non_numeric_falls_back_to_backoff(
    mock_client_class, mock_settings, mock_sleep, no_host_enforcement
):
    """A non-numeric `Retry-After` is ignored and the default backoff is used."""
    _configure_settings(mock_settings)
    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]
    post = AsyncMock(
        side_effect=[
            _make_response(429, headers={"Retry-After": "soon"}),
            _make_response(200, content="[0]"),
        ]
    )
    _make_client(mock_client_class, post=post)

    result = await llm_service.parse_natural_language_query("test", episodes)

    assert [ep["title"] for ep in result] == ["Pilot"]
    mock_sleep.assert_awaited_once_with(0.5)


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_llm_no_retry_on_client_error(mock_client_class, mock_settings, no_host_enforcement):
    """A non-retryable 4xx (400) fails fast with no retry."""
    _configure_settings(mock_settings)
    episodes = [{"season": 1, "number": 1, "title": "Pilot", "release_date": "2008-01-20"}]
    post = AsyncMock(return_value=_make_response(400))
    client = _make_client(mock_client_class, post=post)

    result = await llm_service.parse_natural_language_query("test", episodes)

    assert result is None
    assert client.post.call_count == 1


@pytest.mark.parametrize(
    ("content", "expected_titles"),
    [
        ("[0, 2]", ["Pilot", "Seven"]),
        ('{"idx": [0, 2]}', ["Pilot", "Seven"]),
        ('{"indices": [1]}', ["Cat"]),
        ('<think>reasoning</think>{"idx": [0]}', ["Pilot"]),
        ("[]", []),
        ('{"idx": []}', []),
    ],
)
def test_parse_llm_response_accepts_array_and_object_shapes(content, expected_titles):
    """Both a bare array and a `{"idx": [...]}` / `{"indices": [...]}` object parse correctly."""
    result = llm_service._parse_llm_response(_content_response(content), _PARSE_EPISODES, "q")
    assert result is not None
    assert [ep["title"] for ep in result] == expected_titles


@pytest.mark.parametrize(
    "content",
    ['{"foo": 1}', '{"idx": "nope"}', '"scalar"', "5", "null", "not json at all"],
)
def test_parse_llm_response_rejects_unusable_shapes(content):
    """Missing keys, non-list values, scalars, and unparsable text all return None."""
    assert llm_service._parse_llm_response(_content_response(content), _PARSE_EPISODES, "q") is None


def _long_show_episodes(total: int = 140) -> list[dict[str, object]]:
    episodes: list[dict[str, object]] = []
    for idx in range(total):
        season = (idx // 20) + 1
        number = (idx % 20) + 1
        year = 2010 + season
        title = "Beacon Over Lighthouse" if idx == 134 else f"Chapter {season}.{number}"
        episodes.append(
            {
                "season": season,
                "number": number,
                "episode_number": idx + 1,
                "title": title,
                "release_date": f"{year}-01-{(number % 28) + 1:02d}",
            }
        )
    return episodes


@pytest.mark.parametrize(
    ("query", "expected_ids"),
    [
        ("pilot", [(1, 1)]),
        ("the very first episode", [(1, 1)]),
        ("series finale", [(7, 20)]),
        ("the final episode of the series", [(7, 20)]),
        ("season 7 finale", [(7, 20)]),
        ("the last episode of the seventh season", [(7, 20)]),
        ("final season premiere", [(7, 1)]),
        ("season 6 premiere", [(6, 1)]),
        ("season 7 episode 15", [(7, 15)]),
        ("episode 15 of season 7", [(7, 15)]),
        ("episode 15 of the seventh season", [(7, 15)]),
        ("15th episode of season 7", [(7, 15)]),
        ("15th episode of the seventh season", [(7, 15)]),
        ("S7E15", [(7, 15)]),
        ("7x15", [(7, 15)]),
        ("episode 135", [(7, 15)]),
        ("the 135th episode", [(7, 15)]),
        ("episode 999", []),
        ("all of season 7", [(7, n) for n in range(1, 21)]),
        ("episodes of season 99", []),
        ("season finales", [(s, 20) for s in range(1, 8)]),
        ("season premieres", [(s, 1) for s in range(1, 8)]),
        ("aired in 2017", [(7, n) for n in range(1, 21)]),
        ("2017 episodes", [(7, n) for n in range(1, 21)]),
        ("title contains lighthouse", [(7, 15)]),
        ("episode titled Beacon Over Lighthouse", [(7, 15)]),
        ("episodes with Lighthouse in the title", [(7, 15)]),
    ],
)
@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_structured_queries_resolve_long_shows_without_llm(mock_settings, query, expected_ids):
    """Structured phrases resolve accurately across 140 episodes with zero model calls even when LLM is off."""
    mock_settings.LLM_ENABLED = False
    mock_settings.LLM_API_URL = None
    mock_settings.LLM_ALLOW_EXTERNAL = False
    mock_settings.LLM_MODEL_NAME = "auto"

    result = await llm_service.filter_episodes_by_natural_language(query, _long_show_episodes(140))
    assert result.status == llm_service.NaturalLanguageFilterStatus.OK
    assert result.source == "structured"
    assert result.model_calls == 0
    assert [(ep["season"], ep["number"]) for ep in result.episodes] == expected_ids


@pytest.mark.parametrize(
    "query",
    [
        "",
        "   ",
        "titles that contain a number",
        "episodes about space travel",
        "most intense episodes",
        "title contains ''",
        "episode 0",
        "season foo episode bar",
        "season foo premiere",
        "season foo finale",
        "episodes of season foo",
    ],
)
def test_semantic_or_ambiguous_queries_fall_through_to_llm(query):
    episodes = _long_show_episodes(10)
    resolved = llm_service.resolve_structured_natural_language_query(query, episodes)
    if query == "episode 0":
        assert resolved == []
    else:
        assert resolved is None


def test_structured_helpers_handle_date_objects_and_missing_episode_numbers():
    from datetime import date

    episodes = [
        {"season": 1, "number": 1, "title": "First", "release_date": date(2022, 5, 1)},
        {"season": 1, "number": 2, "title": "Second", "release_date": "unknown"},
    ]
    assert llm_service.resolve_structured_natural_language_query("aired in 2022", episodes) == [episodes[0]]
    assert llm_service.resolve_structured_natural_language_query("episode 2", episodes) == [episodes[1]]
    assert llm_service.resolve_structured_natural_language_query("episode 5", episodes) == []
    assert llm_service._parse_number_token("0") is None


def test_structured_phrases_combined_with_filtered_candidates_preserve_show_global_meaning():
    all_eps = _long_show_episodes(40)  # 2 seasons x 20 episodes
    season_2 = [ep for ep in all_eps if ep["season"] == 2]

    assert llm_service.resolve_structured_natural_language_query("pilot", season_2, all_episodes=all_eps) == []
    assert llm_service.resolve_structured_natural_language_query("series finale", season_2, all_episodes=all_eps) == [
        all_eps[-1]
    ]
    assert llm_service.resolve_structured_natural_language_query("season finales", season_2, all_episodes=all_eps) == [
        season_2[-1]
    ]
    assert llm_service.resolve_structured_natural_language_query("episode 1", season_2, all_episodes=all_eps) == [
        season_2[0]
    ]
    assert (
        llm_service.resolve_structured_natural_language_query("overall episode 1", season_2, all_episodes=all_eps) == []
    )
    assert llm_service.resolve_structured_natural_language_query(
        "overall episode 21", season_2, all_episodes=all_eps
    ) == [season_2[0]]
    assert llm_service.resolve_structured_natural_language_query("episode 999", season_2, all_episodes=all_eps) == []


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
@patch("httpx.AsyncClient")
async def test_chunked_llm_failure_never_returns_partial_results(mock_client_class, mock_settings, no_host_enforcement):
    """If a later chunk fails, the whole query reports UNAVAILABLE rather than partial matches."""
    _configure_settings(mock_settings)
    episodes = _long_show_episodes(140)
    post = AsyncMock(
        side_effect=[
            _make_response(200, content='{"idx": [0]}'),
            _make_response(400),
        ]
    )
    _make_client(mock_client_class, post=post)

    result = await llm_service.filter_episodes_by_natural_language("episodes about a stowaway", episodes)
    assert result.status == llm_service.NaturalLanguageFilterStatus.UNAVAILABLE
    assert result.episodes == []


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.settings")
async def test_free_text_over_candidate_limit_returns_explicit_limit_status(mock_settings):
    """Shows exceeding MAX_LLM_CANDIDATES return CANDIDATE_LIMIT_EXCEEDED with zero model calls."""
    _configure_settings(mock_settings)
    episodes = _long_show_episodes(llm_service.MAX_LLM_CANDIDATES + 1)

    result = await llm_service.filter_episodes_by_natural_language("episodes with dramatic plot twists", episodes)
    assert result.status == llm_service.NaturalLanguageFilterStatus.CANDIDATE_LIMIT_EXCEEDED
    assert result.model_calls == 0
    assert await llm_service.parse_natural_language_query("episodes with dramatic plot twists", episodes) is None
