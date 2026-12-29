"""
MCP server tests.

Tests the Model Context Protocol server implementation.
"""

import json
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from epguides_api.core.config import settings
from epguides_api.mcp.server import MCPServer
from epguides_api.models.schemas import EpisodeSchema, create_show_schema


@pytest.fixture
def mcp_server():
    """Create MCP server instance."""
    return MCPServer()


@pytest.mark.asyncio
async def test_initialize(mcp_server):
    """Test initialize request."""
    request = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "initialize",
        "params": {},
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert response["id"] == "1"
    assert "result" in response
    assert response["result"]["protocolVersion"] == "2025-06-18"
    assert response["result"]["serverInfo"]["name"] == "epguides-api"


@pytest.mark.asyncio
async def test_resources_list(mcp_server):
    """Test resources list."""
    request = {
        "jsonrpc": "2.0",
        "id": "2",
        "method": "resources/list",
        "params": {},
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "result" in response
    assert "resources" in response["result"]
    assert len(response["result"]["resources"]) > 0


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_all_shows")
async def test_resource_read(mock_get_all_shows, mcp_server):
    """Test resource read."""

    mock_shows = [
        create_show_schema(
            epguides_key="test",
            title="Test Show",
        )
    ]
    mock_get_all_shows.return_value = mock_shows

    request = {
        "jsonrpc": "2.0",
        "id": "3",
        "method": "resources/read",
        "params": {"uri": "epguides://shows"},
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "result" in response
    assert "contents" in response["result"]


@pytest.mark.asyncio
async def test_tools_list(mcp_server):
    """Test tools list."""
    request = {
        "jsonrpc": "2.0",
        "id": "4",
        "method": "tools/list",
        "params": {},
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "result" in response
    assert "tools" in response["result"]
    assert len(response["result"]["tools"]) == 7


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.search_shows")
async def test_tool_search_shows(mock_search_shows, mcp_server):
    """Test search_shows tool."""

    mock_shows = [
        create_show_schema(
            epguides_key="breakingbad",
            title="Breaking Bad",
        )
    ]
    mock_search_shows.return_value = mock_shows

    request = {
        "jsonrpc": "2.0",
        "id": "5",
        "method": "tools/call",
        "params": {
            "name": "search_shows",
            "arguments": {"query": "breaking"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "result" in response
    assert "content" in response["result"]


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_show")
async def test_tool_get_show(mock_get_show, mcp_server):
    """Test get_show tool."""

    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
    )
    mock_get_show.return_value = mock_show

    request = {
        "jsonrpc": "2.0",
        "id": "6",
        "method": "tools/call",
        "params": {
            "name": "get_show",
            "arguments": {"epguides_key": "breakingbad"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "result" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_show")
async def test_tool_get_show_not_found(mock_get_show, mcp_server):
    """Test get_show tool with non-existent show."""
    mock_get_show.return_value = None

    request = {
        "jsonrpc": "2.0",
        "id": "7",
        "method": "tools/call",
        "params": {
            "name": "get_show",
            "arguments": {"epguides_key": "nonexistent"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "error" in response
    assert response["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_unknown_method(mcp_server):
    """Test unknown method handling."""
    request = {
        "jsonrpc": "2.0",
        "id": "8",
        "method": "unknown/method",
        "params": {},
    }
    response = await mcp_server.handle_request(request)
    assert response["jsonrpc"] == "2.0"
    assert "error" in response
    assert response["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_unknown_tool(mcp_server):
    """Test unknown tool handling."""
    request = {
        "jsonrpc": "2.0",
        "id": "9",
        "method": "tools/call",
        "params": {
            "name": "unknown_tool",
            "arguments": {},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response
    assert response["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_resource_read_unknown_uri(mcp_server):
    """Test resource read with unknown URI."""
    request = {
        "jsonrpc": "2.0",
        "id": "10",
        "method": "resources/read",
        "params": {"uri": "epguides://unknown"},
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes(mock_get_episodes, mcp_server):
    """Test get_episodes tool."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Pilot", release_date=date(2020, 1, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "11",
        "method": "tools/call",
        "params": {
            "name": "get_episodes",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "result" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes_filters(mock_get_episodes, mcp_server):
    """Filters mirror the REST handler: structured filters first, NLQ last."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Pilot", release_date=date(2020, 1, 1), is_released=True),
        EpisodeSchema(season=1, number=2, title="Aftermath", release_date=date(2020, 1, 8), is_released=True),
        EpisodeSchema(season=2, number=1, title="Pilot Returns", release_date=date(2021, 1, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "f1",
        "method": "tools/call",
        "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "season": 1}},
    }
    response = await mcp_server.handle_request(request)
    assert "result" in response
    text = response["result"]["content"][0]["text"]
    import json as _json

    parsed = _json.loads(text)
    assert all(ep["season"] == 1 for ep in parsed)

    mock_get_episodes.return_value = mock_episodes
    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "f2",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "season": 1, "episode": 2}},
        }
    )
    parsed = _json.loads(response["result"]["content"][0]["text"])
    assert len(parsed) == 1
    assert parsed[0]["title"] == "Aftermath"

    mock_get_episodes.return_value = mock_episodes
    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "f3",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "year": 2021}},
        }
    )
    parsed = _json.loads(response["result"]["content"][0]["text"])
    assert len(parsed) == 1
    assert parsed[0]["season"] == 2

    mock_get_episodes.return_value = mock_episodes
    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "f4",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "title_search": "pilot"}},
        }
    )
    parsed = _json.loads(response["result"]["content"][0]["text"])
    assert len(parsed) == 2


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.filter_episodes_by_natural_language")
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes_nlq(mock_get_episodes, mock_nlq, mcp_server):
    """NLQ delegates to filter_episodes_by_natural_language; matches return in result."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema
    from epguides_api.services.llm_service import NaturalLanguageFilterResult, NaturalLanguageFilterStatus

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Pilot", release_date=date(2020, 1, 1), is_released=True),
        EpisodeSchema(season=1, number=10, title="Finale", release_date=date(2020, 4, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes
    mock_nlq.return_value = NaturalLanguageFilterResult(
        episodes=[mock_episodes[1].model_dump()],
        status=NaturalLanguageFilterStatus.OK,
        source="structured",
    )

    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "n1",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "nlq": "finale"}},
        }
    )
    import json as _json

    parsed = _json.loads(response["result"]["content"][0]["text"])
    assert len(parsed) == 1
    assert parsed[0]["title"] == "Finale"
    mock_nlq.assert_called_once()


@pytest.mark.asyncio
@patch("epguides_api.services.llm_service.filter_episodes_by_natural_language")
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes_nlq_llm_unavailable(mock_get_episodes, mock_nlq, mcp_server):
    """When inference is unavailable, MCP returns an explicit nlq_unavailable error instead of all episodes."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema
    from epguides_api.services.llm_service import NaturalLanguageFilterResult, NaturalLanguageFilterStatus

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Pilot", release_date=date(2020, 1, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes
    mock_nlq.return_value = NaturalLanguageFilterResult(
        episodes=[],
        status=NaturalLanguageFilterStatus.UNAVAILABLE,
        source="llm",
        reason="LLM inference is disabled",
    )

    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "n2",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "test", "nlq": "anything"}},
        }
    )
    assert "result" not in response
    assert response["error"]["code"] == -32603
    assert response["error"]["data"]["code"] == "nlq_unavailable"


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes_nlq_long_show_and_candidate_limit(mock_get_episodes, mcp_server):
    """MCP resolves late episodes on >100-episode shows and reports candidate limits explicitly."""
    import json as _json
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema
    from epguides_api.services.llm_service import MAX_LLM_CANDIDATES

    long_episodes = [
        EpisodeSchema(
            season=(i // 20) + 1,
            number=(i % 20) + 1,
            title="Lighthouse Storm" if i == 134 else f"Episode {i + 1}",
            release_date=date(2010 + (i // 20), 1, (i % 28) + 1),
            is_released=True,
            episode_number=i + 1,
        )
        for i in range(140)
    ]
    mock_get_episodes.return_value = long_episodes

    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "n3",
            "method": "tools/call",
            "params": {"name": "get_episodes", "arguments": {"epguides_key": "longshow", "nlq": "season 7 episode 15"}},
        }
    )
    parsed = _json.loads(response["result"]["content"][0]["text"])
    assert [ep["title"] for ep in parsed] == ["Lighthouse Storm"]

    huge_episodes = [
        EpisodeSchema(
            season=(i // 20) + 1,
            number=(i % 20) + 1,
            title=f"Episode {i + 1}",
            release_date=date(2000 + (i // 30), 1, (i % 28) + 1),
            is_released=True,
            episode_number=i + 1,
        )
        for i in range(MAX_LLM_CANDIDATES + 5)
    ]
    mock_get_episodes.return_value = huge_episodes
    limit_resp = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": "n4",
            "method": "tools/call",
            "params": {
                "name": "get_episodes",
                "arguments": {"epguides_key": "longshow", "nlq": "dramatic plot twists"},
            },
        }
    )
    assert "result" not in limit_resp
    assert limit_resp["error"]["code"] == -32602
    assert limit_resp["error"]["data"]["code"] == "nlq_candidate_limit_exceeded"


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_episodes_not_found(mock_get_episodes, mcp_server):
    """Test get_episodes tool with no episodes."""
    mock_get_episodes.return_value = []

    request = {
        "jsonrpc": "2.0",
        "id": "12",
        "method": "tools/call",
        "params": {
            "name": "get_episodes",
            "arguments": {"epguides_key": "nonexistent"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_next_episode(mock_get_episodes, mcp_server):
    """Test get_next_episode tool."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Released", release_date=date(2020, 1, 1), is_released=True),
        EpisodeSchema(season=1, number=2, title="Upcoming", release_date=date(2030, 1, 1), is_released=False),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "13",
        "method": "tools/call",
        "params": {
            "name": "get_next_episode",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "result" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_next_episode_no_unreleased(mock_get_episodes, mcp_server):
    """Test get_next_episode tool with no unreleased episodes."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Released", release_date=date(2020, 1, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "14",
        "method": "tools/call",
        "params": {
            "name": "get_next_episode",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_latest_episode(mock_get_episodes, mcp_server):
    """Test get_latest_episode tool."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="First", release_date=date(2020, 1, 1), is_released=True),
        EpisodeSchema(season=1, number=2, title="Latest", release_date=date(2020, 2, 1), is_released=True),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "15",
        "method": "tools/call",
        "params": {
            "name": "get_latest_episode",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "result" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_latest_episode_no_released(mock_get_episodes, mcp_server):
    """Test get_latest_episode tool with no released episodes."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    mock_episodes = [
        EpisodeSchema(season=1, number=1, title="Upcoming", release_date=date(2030, 1, 1), is_released=False),
    ]
    mock_get_episodes.return_value = mock_episodes

    request = {
        "jsonrpc": "2.0",
        "id": "16",
        "method": "tools/call",
        "params": {
            "name": "get_latest_episode",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_seasons")
async def test_tool_get_seasons(mock_get_seasons, mcp_server):
    """Test get_seasons tool."""
    from datetime import date

    from epguides_api.models.schemas import SeasonSchema

    mock_seasons = [
        SeasonSchema(
            number=1,
            episode_count=10,
            premiere_date=date(2020, 1, 1),
            end_date=date(2020, 3, 1),
            api_episodes_url="http://example.com/episodes",
        ),
    ]
    mock_get_seasons.return_value = mock_seasons

    request = {
        "jsonrpc": "2.0",
        "id": "17",
        "method": "tools/call",
        "params": {
            "name": "get_seasons",
            "arguments": {"epguides_key": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "result" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_seasons")
async def test_tool_get_seasons_not_found(mock_get_seasons, mcp_server):
    """Test get_seasons tool with no seasons."""
    mock_get_seasons.return_value = []

    request = {
        "jsonrpc": "2.0",
        "id": "18",
        "method": "tools/call",
        "params": {
            "name": "get_seasons",
            "arguments": {"epguides_key": "nonexistent"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_next_episode_no_episodes(mock_get_episodes, mcp_server):
    """Test get_next_episode tool with no episodes at all."""
    mock_get_episodes.return_value = []

    request = {
        "jsonrpc": "2.0",
        "id": "19",
        "method": "tools/call",
        "params": {
            "name": "get_next_episode",
            "arguments": {"epguides_key": "nonexistent"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_tool_get_latest_episode_no_episodes(mock_get_episodes, mcp_server):
    """Test get_latest_episode tool with no episodes at all."""
    mock_get_episodes.return_value = []

    request = {
        "jsonrpc": "2.0",
        "id": "20",
        "method": "tools/call",
        "params": {
            "name": "get_latest_episode",
            "arguments": {"epguides_key": "nonexistent"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.search_shows")
async def test_tool_call_execution_error(mock_search, mcp_server):
    """Test tools/call handles exceptions during tool execution."""
    mock_search.side_effect = Exception("Database error")

    request = {
        "jsonrpc": "2.0",
        "id": "21",
        "method": "tools/call",
        "params": {
            "name": "search_shows",
            "arguments": {"query": "test"},
        },
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response
    assert response["error"]["code"] == -32603


@pytest.mark.asyncio
@patch("epguides_api.mcp.server.show_service.get_all_shows")
async def test_resources_read_execution_error(mock_get_all, mcp_server):
    """Test resources/read handles exceptions during execution."""
    mock_get_all.side_effect = Exception("Service error")

    request = {
        "jsonrpc": "2.0",
        "id": "22",
        "method": "resources/read",
        "params": {"uri": "epguides://shows"},
    }
    response = await mcp_server.handle_request(request)
    assert "error" in response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "season", "released", "suffix"),
    [
        ("get_episodes", 2, True, "?season=2&episode=3"),
        ("get_latest_episode", 2, True, "?season=2&episode=3"),
        ("get_next_episode", 2, False, "?season=2&episode=3"),
        ("get_episodes", 0, True, ""),
    ],
)
@patch("epguides_api.mcp.server.show_service.get_episodes")
async def test_episode_results_carry_a_citable_url(mock_get_episodes, mcp_server, tool, season, released, suffix):
    mock_get_episodes.return_value = [
        EpisodeSchema(season=season, number=3, title="Third", release_date=date(2020, 1, 1), is_released=released)
    ]
    response = await mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": {"epguides_key": "The Office"}},
        }
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    episode = payload[0] if isinstance(payload, list) else payload
    assert episode["api_self_url"] == f"{settings.API_BASE_URL.rstrip('/')}/shows/office/episodes{suffix}"


@pytest.mark.parametrize(("catalogue_available", "notes"), [(True, 1), (False, 0)])
async def test_search_without_a_match_says_so_only_when_the_catalogue_was_searched(
    mcp_server, show_catalogue_available, catalogue_available, notes
):
    show_catalogue_available.return_value = catalogue_available
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "search_shows", "arguments": {"query": "no such show"}},
    }

    with patch("epguides_api.mcp.server.show_service.search_shows", new=AsyncMock(return_value=[])):
        content = (await mcp_server.handle_request(request))["result"]["content"]

    assert content[0]["text"] == "[]"
    assert [item["text"].startswith("No show title contains 'no such show'.") for item in content[1:]] == [True] * notes
