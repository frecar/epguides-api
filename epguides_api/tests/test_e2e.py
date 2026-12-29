"""
Comprehensive end-to-end tests for Epguides API.

Tests the full stack from HTTP requests to service responses.
"""

from datetime import date
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from epguides_api.core.config import settings
from epguides_api.main import app
from epguides_api.models.schemas import EpisodeSchema, create_show_schema
from epguides_api.services import llm_service


@pytest.fixture
async def async_client():
    """Async HTTP client for testing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_health_check(async_client: AsyncClient):
    """Test health check endpoint."""
    response = await async_client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "version" in data


@pytest.mark.asyncio
async def test_root_index(async_client: AsyncClient):
    """Test root URL returns a terminal API index."""
    response = await async_client.get("/", follow_redirects=False)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "epguides-api"
    assert data["docs_url"] == "/docs"

    head_response = await async_client.head("/", follow_redirects=False)
    assert head_response.status_code == 200


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_shows_page")
async def test_list_shows_end_to_end(mock_get_shows_page, async_client: AsyncClient):
    """Test listing shows with pagination."""
    mock_shows = [
        create_show_schema(
            epguides_key="test1",
            title="Test Show 1",
            network="Network 1",
            imdb_id="tt1234567",
            run_time_min=60,
            start_date=date(2000, 1, 1),
            end_date=date(2001, 1, 1),
            country="USA",
            total_episodes=10,
        ),
    ]
    mock_get_shows_page.return_value = (mock_shows, 2)

    response = await async_client.get("/shows/?page=1&limit=1")
    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert len(data["items"]) == 1
    assert data["items"][0]["title"] == "Test Show 1"
    assert data["total"] == 2
    assert data["has_next"] is True


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.search_shows_fast")
async def test_search_shows_end_to_end(mock_search_shows_fast, async_client: AsyncClient):
    """Test searching shows."""
    mock_shows = [
        create_show_schema(
            epguides_key="breakingbad",
            title="Breaking Bad",
            imdb_id=None,
            network=None,
            run_time_min=None,
            start_date=None,
            end_date=None,
            country=None,
            total_episodes=None,
        )
    ]
    mock_search_shows_fast.return_value = mock_shows

    response = await async_client.get("/shows/search?query=breaking")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Breaking Bad"


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
async def test_get_show_metadata_end_to_end(mock_get_show, async_client: AsyncClient):
    """Test getting show metadata."""
    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
        imdb_id="tt0903747",
        network="AMC",
        run_time_min=None,
        start_date=None,
        end_date=None,
        country=None,
        total_episodes=None,
    )
    mock_get_show.return_value = mock_show

    response = await async_client.get("/shows/breakingbad")
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Breaking Bad"
    assert data["imdb_id"] == "tt0903747"
    assert data["network"] == "AMC"


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
async def test_get_show_not_found(mock_get_show, async_client: AsyncClient):
    """Test 404 when show doesn't exist."""
    mock_get_show.return_value = None

    response = await async_client.get("/shows/nonexistent")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
async def test_get_episodes_end_to_end(mock_get_episodes, mock_get_show, async_client: AsyncClient):
    """Test getting episodes for a show."""
    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
        imdb_id=None,
        network=None,
        run_time_min=None,
        start_date=None,
        end_date=None,
        country=None,
        total_episodes=None,
    )
    mock_get_show.return_value = mock_show

    mock_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
        EpisodeSchema(
            season=1,
            number=2,
            title="Cat's in the Bag...",
            release_date=date(2008, 1, 27),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
    ]
    mock_get_episodes.return_value = mock_episodes

    response = await async_client.get("/shows/breakingbad/episodes")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    assert data[0]["title"] == "Pilot"
    assert data[0]["season"] == 1
    assert data[0]["number"] == 1


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
async def test_get_episodes_with_filter(mock_get_episodes, mock_get_show, async_client: AsyncClient):
    """Test episode filtering."""
    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
        imdb_id=None,
        network=None,
        run_time_min=None,
        start_date=None,
        end_date=None,
        country=None,
        total_episodes=None,
    )
    mock_get_show.return_value = mock_show

    all_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
        EpisodeSchema(
            season=2,
            number=1,
            title="Seven Thirty-Seven",
            release_date=date(2009, 3, 8),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
    ]
    mock_get_episodes.return_value = all_episodes

    response = await async_client.get("/shows/breakingbad/episodes?season=2")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]["season"] == 2


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
async def test_get_show_details_end_to_end(mock_get_episodes, mock_get_show, async_client: AsyncClient):
    """Test getting full show details."""
    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
        imdb_id=None,
        network=None,
        run_time_min=None,
        start_date=None,
        end_date=None,
        country=None,
        total_episodes=None,
    )
    mock_get_show.return_value = mock_show

    mock_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        )
    ]
    mock_get_episodes.return_value = mock_episodes

    response = await async_client.get("/shows/breakingbad?include=episodes")
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Breaking Bad"
    assert "episodes" in data
    assert len(data["episodes"]) == 1


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
async def test_get_next_episode_end_to_end(mock_get_episodes, mock_get_show, async_client: AsyncClient):
    """Test getting next unreleased episode."""
    mock_show = create_show_schema(
        epguides_key="breakingbad",
        title="Breaking Bad",
        end_date=None,
    )
    mock_get_show.return_value = mock_show

    mock_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Released",
            release_date=date(2000, 1, 1),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
        EpisodeSchema(
            season=1,
            number=2,
            title="Next",
            release_date=date(2030, 1, 1),
            is_released=False,
            run_time_min=None,
            episode_number=None,
        ),
    ]
    mock_get_episodes.return_value = mock_episodes

    response = await async_client.get("/shows/breakingbad/episodes/next")
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Next"
    assert data["is_released"] is False


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_episodes")
async def test_get_latest_episode_end_to_end(mock_get_episodes, async_client: AsyncClient):
    """Test getting latest released episode."""
    mock_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="First",
            release_date=date(2000, 1, 1),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
        EpisodeSchema(
            season=1,
            number=2,
            title="Last",
            release_date=date(2000, 1, 8),
            is_released=True,
            run_time_min=None,
            episode_number=None,
        ),
        EpisodeSchema(
            season=1,
            number=3,
            title="Future",
            release_date=date(2030, 1, 1),
            is_released=False,
            run_time_min=None,
            episode_number=None,
        ),
    ]
    mock_get_episodes.return_value = mock_episodes

    response = await async_client.get("/shows/breakingbad/episodes/latest")
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Last"
    assert data["is_released"] is True


@pytest.mark.asyncio
async def test_validation_errors(async_client: AsyncClient):
    """Test request validation."""
    response = await async_client.get("/shows/?page=0")
    assert response.status_code == 422

    response = await async_client.get("/shows/search?query=a")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_error_handling(async_client: AsyncClient):
    """Test error handling for missing resources."""
    response = await async_client.get("/shows/nonexistentshow")
    assert response.status_code == 404

    response = await async_client.get("/shows/nonexistentshow/episodes")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_llm_health_endpoint(async_client: AsyncClient):
    """Test LLM health check endpoint returns correct structure."""
    response = await async_client.get("/health/llm")
    assert response.status_code == 200
    data = response.json()
    assert "enabled" in data
    assert "configured" in data
    assert "api_url" in data
    assert "model" in data
    assert "allow_external" in data
    assert isinstance(data["enabled"], bool)


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
@patch("epguides_api.services.llm_service.filter_episodes_by_natural_language")
async def test_nlq_parameter_calls_llm_service(
    mock_nlq_filter, mock_get_episodes, mock_get_show, async_client: AsyncClient
):
    """Test that nlq parameter delegates to filter_episodes_by_natural_language."""
    mock_show = create_show_schema(epguides_key="test", title="Test Show")
    mock_get_show.return_value = mock_show

    all_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=1,
        ),
        EpisodeSchema(
            season=1,
            number=2,
            title="Second",
            release_date=date(2008, 1, 27),
            is_released=True,
            run_time_min=None,
            episode_number=2,
        ),
        EpisodeSchema(
            season=1,
            number=3,
            title="Finale",
            release_date=date(2008, 2, 3),
            is_released=True,
            run_time_min=None,
            episode_number=3,
        ),
    ]
    mock_get_episodes.return_value = all_episodes

    mock_nlq_filter.return_value = llm_service.NaturalLanguageFilterResult(
        episodes=[
            {
                "season": 1,
                "number": 3,
                "title": "Finale",
                "release_date": "2008-02-03",
                "is_released": True,
                "run_time_min": None,
                "episode_number": 3,
            }
        ],
        status=llm_service.NaturalLanguageFilterStatus.OK,
        source="structured",
    )

    response = await async_client.get("/shows/test/episodes?nlq=finale+episode")
    assert response.status_code == 200

    mock_nlq_filter.assert_called_once()
    call_args = mock_nlq_filter.call_args
    assert call_args[0][0] == "finale episode"
    assert len(call_args[0][1]) == 3

    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "Finale"


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
@patch("epguides_api.services.llm_service.filter_episodes_by_natural_language")
async def test_nlq_unavailable_returns_503_distinct_from_matches(
    mock_nlq_filter, mock_get_episodes, mock_get_show, async_client: AsyncClient
):
    """When inference is unavailable, REST returns 503 nlq_unavailable instead of unfiltered episodes."""
    mock_show = create_show_schema(epguides_key="test", title="Test Show")
    mock_get_show.return_value = mock_show

    all_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=1,
        ),
        EpisodeSchema(
            season=1,
            number=2,
            title="Second",
            release_date=date(2008, 1, 27),
            is_released=True,
            run_time_min=None,
            episode_number=2,
        ),
    ]
    mock_get_episodes.return_value = all_episodes
    mock_nlq_filter.return_value = llm_service.NaturalLanguageFilterResult(
        episodes=[],
        status=llm_service.NaturalLanguageFilterStatus.UNAVAILABLE,
        source="llm",
        reason="LLM inference is disabled",
    )

    response = await async_client.get("/shows/test/episodes?nlq=episodes+with+plot+twists")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "nlq_unavailable"
    assert body["context"]["nlq"] == "episodes with plot twists"


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
@patch("epguides_api.services.llm_service.filter_episodes_by_natural_language")
async def test_nlq_combined_with_structured_filters(
    mock_nlq_filter, mock_get_episodes, mock_get_show, async_client: AsyncClient
):
    """Test that structured filters are applied before nlq."""
    mock_show = create_show_schema(epguides_key="test", title="Test Show")
    mock_get_show.return_value = mock_show

    all_episodes = [
        EpisodeSchema(
            season=1,
            number=1,
            title="S1 Pilot",
            release_date=date(2008, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=1,
        ),
        EpisodeSchema(
            season=2,
            number=1,
            title="S2 Premiere",
            release_date=date(2009, 1, 20),
            is_released=True,
            run_time_min=None,
            episode_number=2,
        ),
        EpisodeSchema(
            season=2,
            number=2,
            title="S2 Finale",
            release_date=date(2009, 1, 27),
            is_released=True,
            run_time_min=None,
            episode_number=3,
        ),
    ]
    mock_get_episodes.return_value = all_episodes

    mock_nlq_filter.return_value = llm_service.NaturalLanguageFilterResult(
        episodes=[
            {
                "season": 2,
                "number": 2,
                "title": "S2 Finale",
                "release_date": "2009-01-27",
                "is_released": True,
                "run_time_min": None,
                "episode_number": 3,
            }
        ],
        status=llm_service.NaturalLanguageFilterStatus.OK,
        source="structured",
    )

    response = await async_client.get("/shows/test/episodes?season=2&nlq=finale")
    assert response.status_code == 200

    call_args = mock_nlq_filter.call_args
    episodes_passed_to_llm = call_args[0][1]
    assert len(episodes_passed_to_llm) == 2
    assert all(ep["season"] == 2 for ep in episodes_passed_to_llm)

    data = response.json()
    assert len(data) == 1
    assert data[0]["title"] == "S2 Finale"


@pytest.mark.asyncio
@patch("epguides_api.services.show_service.get_show")
@patch("epguides_api.services.show_service.get_episodes")
async def test_nlq_long_running_show_late_episode_and_limit_over_rest(
    mock_get_episodes, mock_get_show, async_client: AsyncClient
):
    """A >100-episode show resolves late episodes via REST and returns 422 when free-text exceeds limit."""
    mock_get_show.return_value = create_show_schema(epguides_key="longshow", title="Long Show")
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

    resp = await async_client.get("/shows/longshow/episodes?nlq=season+7+episode+15")
    assert resp.status_code == 200
    assert [ep["title"] for ep in resp.json()] == ["Lighthouse Storm"]

    pilot_in_s2 = await async_client.get("/shows/longshow/episodes?season=2&nlq=pilot")
    assert pilot_in_s2.status_code == 200
    assert pilot_in_s2.json() == []

    huge_episodes = [
        EpisodeSchema(
            season=(i // 20) + 1,
            number=(i % 20) + 1,
            title=f"Episode {i + 1}",
            release_date=date(2000 + (i // 30), 1, (i % 28) + 1),
            is_released=True,
            episode_number=i + 1,
        )
        for i in range(llm_service.MAX_LLM_CANDIDATES + 5)
    ]
    mock_get_episodes.return_value = huge_episodes
    limit_resp = await async_client.get("/shows/longshow/episodes?nlq=most+dramatic+episodes")
    assert limit_resp.status_code == 422
    assert limit_resp.json()["code"] == "nlq_candidate_limit_exceeded"


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (settings.LLM_ENABLED and settings.LLM_API_URL),
    reason="LLM not configured - set LLM_ENABLED=true and LLM_API_URL in .env to run this test",
)
async def test_llm_live_integration():
    """
    Live integration test that makes a real LLM API call.

    This test only runs when LLM is properly configured.
    It verifies the LLM endpoint is reachable and responds correctly.
    """

    from epguides_api.services import llm_service

    test_episodes = [
        {"season": 1, "number": 1, "title": "Pilot", "release_date": "2020-01-01"},
        {"season": 1, "number": 2, "title": "The Beginning", "release_date": "2020-01-08"},
        {"season": 1, "number": 10, "title": "Season Finale", "release_date": "2020-03-15"},
        {"season": 2, "number": 1, "title": "New Season", "release_date": "2021-01-01"},
        {"season": 2, "number": 10, "title": "Series Finale", "release_date": "2021-03-15"},
    ]

    result = await llm_service.parse_natural_language_query("finale episodes", test_episodes)

    assert result is not None, "LLM should return a result when properly configured"

    assert isinstance(result, list), "LLM should return a list of episodes"

    assert len(result) <= len(test_episodes), "LLM should return same or fewer episodes"

    print(f"\n  LLM filtered {len(test_episodes)} episodes to {len(result)}")
    if result:
        print(f"  Returned: {[ep.get('title') for ep in result]}")


@pytest.mark.asyncio
@pytest.mark.skipif(
    not (settings.LLM_ENABLED and settings.LLM_API_URL),
    reason="LLM not configured - set LLM_ENABLED=true and LLM_API_URL in .env to run this test",
)
async def test_llm_live_api_health():
    """
    Live test that verifies the LLM API endpoint is reachable.

    This test only runs when LLM is properly configured.
    """
    import httpx

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            response = await client.get(
                f"{settings.LLM_API_URL}/models",
                headers={"Authorization": f"Bearer {settings.LLM_API_KEY}"} if settings.LLM_API_KEY else {},
            )
            assert response.status_code in [
                200,
                401,
                403,
            ], f"LLM API should be reachable, got status {response.status_code}"
            print(f"\n  LLM API responded with status {response.status_code}")
        except httpx.ConnectError as e:
            pytest.fail(f"Could not connect to LLM API at {settings.LLM_API_URL}: {e}")
