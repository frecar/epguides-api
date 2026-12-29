"""
Pydantic schemas for TV show and episode data.

These schemas define the structure of API responses and ensure
proper validation and serialization of data.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from epguides_api.core.config import settings
from epguides_api.core.constants import EPGUIDES_BASE_URL


class EpisodeSchema(BaseModel):
    """
    Single episode data.

    Contains all metadata for one episode of a TV show.
    """

    number: int = Field(..., ge=1, description="Episode number within the season")
    season: int = Field(..., ge=0, description="Season number (0 for specials)")
    title: str = Field(..., min_length=1, description="Episode title")
    release_date: date = Field(..., description="Original air date")
    is_released: bool = Field(..., description="Whether the episode has aired")
    run_time_min: int | None = Field(default=None, ge=1, description="Runtime in minutes")
    episode_number: int | None = Field(default=None, ge=1, description="Absolute episode number (1-indexed)")
    summary: str | None = Field(default=None, description="Episode summary/description")
    poster_url: str | None = Field(default=None, description="Episode still image URL from TVMaze")


class SeasonSchema(BaseModel):
    """
    Season data with poster and summary.

    Contains metadata for a single season of a TV show.
    """

    number: int = Field(..., ge=0, description="Season number (0 for specials)")
    episode_count: int = Field(..., ge=0, description="Number of episodes in this season")
    premiere_date: date | None = Field(None, description="First episode air date")
    end_date: date | None = Field(None, description="Last episode air date")
    poster_url: str | None = Field(None, description="Season poster image URL from TVMaze")
    summary: str | None = Field(None, description="Season summary/description")
    api_episodes_url: str = Field(..., description="API endpoint for episodes in this season")

    model_config = ConfigDict(populate_by_name=True)


class ShowListSchema(BaseModel):
    """
    Simplified show schema for list/search endpoints.

    Contains only essential fields for browsing. Use the individual
    show endpoint for complete metadata including IMDB ID and runtime.
    """

    epguides_key: str = Field(..., description="Unique epguides identifier")
    title: str = Field(..., description="Show title")

    network: str | None = Field(None, description="TV network or streaming service")
    country: str | None = Field(None, description="Country of origin")
    start_date: date | None = Field(None, description="First episode air date")
    end_date: date | None = Field(None, description="Last episode air date (if ended)")

    @computed_field
    def external_epguides_url(self) -> str:
        """URL to the show's page on epguides.com."""
        return f"{EPGUIDES_BASE_URL}/{self.epguides_key}"

    @computed_field
    def api_self_url(self) -> str:
        """API endpoint URL for full show details."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}"

    model_config = ConfigDict(populate_by_name=True)


class ShowSchema(BaseModel):
    """
    Complete show metadata.

    Returned by individual show endpoints with full details.
    """

    epguides_key: str = Field(..., description="Unique epguides identifier")
    title: str = Field(..., description="Show title")

    imdb_id: str | None = Field(None, description="IMDB ID (format: tt1234567)")
    network: str | None = Field(None, description="TV network or streaming service")
    run_time_min: int | None = Field(None, ge=1, description="Average episode runtime in minutes")
    start_date: date | None = Field(None, description="First episode air date")
    end_date: date | None = Field(None, description="Last episode air date (if ended)")
    country: str | None = Field(None, description="Country of origin")
    total_episodes: int | None = Field(None, ge=0, description="Total episode count")
    poster_url: str | None = Field(None, description="Show poster image URL from TVMaze")

    @computed_field
    def external_epguides_url(self) -> str:
        """URL to the show's page on epguides.com."""
        return f"{EPGUIDES_BASE_URL}/{self.epguides_key}"

    @computed_field
    def external_imdb_url(self) -> str | None:
        """URL to the show's IMDB page (if IMDB ID available)."""
        if self.imdb_id:
            return f"https://www.imdb.com/title/{self.imdb_id}"
        return None

    @computed_field
    def api_self_url(self) -> str:
        """API endpoint URL for this show."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}"

    @computed_field
    def api_seasons_url(self) -> str:
        """API endpoint URL for this show's seasons."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}/seasons"

    @computed_field
    def api_episodes_url(self) -> str:
        """API endpoint URL for all episodes (unfiltered)."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}/episodes"

    @computed_field
    def api_next_episode_url(self) -> str:
        """API endpoint URL for the next unreleased episode."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}/episodes/next"

    @computed_field
    def api_latest_episode_url(self) -> str:
        """API endpoint URL for the latest released episode."""
        base_url = settings.API_BASE_URL.rstrip("/")
        return f"{base_url}/shows/{self.epguides_key}/episodes/latest"

    model_config = ConfigDict(populate_by_name=True)


class ShowDetailsSchema(ShowSchema):
    """
    Show with embedded episode list.

    Returned when ?include=episodes is requested.
    """

    episodes: list[EpisodeSchema] = Field(..., description="All episodes for the show")


class CacheItemCounts(BaseModel):
    """Counts of cached items by resource type; null when broad key discovery is unavailable."""

    shows: int | None = None
    episodes: int | None = None
    seasons: int | None = None
    searches: int | None = None


class CacheMemoryStats(BaseModel):
    """Redis memory usage strings; null when server memory inspection is unavailable."""

    used: str | None = None
    peak: str | None = None


class CacheHealthConnectedResponse(BaseModel):
    """Cache statistics when Redis is reachable."""

    status: Literal["connected"]
    diagnostics: Literal["full", "restricted"] = "full"
    total_keys: int | None = None
    cached_items: CacheItemCounts = Field(default_factory=CacheItemCounts)
    master_caches: dict[str, bool] = Field(default_factory=dict)
    ttl_seconds: dict[str, int | str] = Field(default_factory=dict)
    ttl_config: dict[str, str] = Field(default_factory=dict)
    memory: CacheMemoryStats = Field(default_factory=CacheMemoryStats)


class CacheHealthErrorResponse(BaseModel):
    """Cache statistics when Redis is unreachable or fails."""

    status: Literal["error"]
    error: str


type CacheHealthResponse = CacheHealthConnectedResponse | CacheHealthErrorResponse


def create_show_schema(
    epguides_key: str,
    title: str,
    *,
    imdb_id: str | None = None,
    network: str | None = None,
    run_time_min: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    country: str | None = None,
    total_episodes: int | None = None,
    poster_url: str | None = None,
) -> ShowSchema:
    """
    Create a ShowSchema with explicit optional fields.

    This factory function ensures type safety and makes it clear
    which fields are optional.

    Args:
        epguides_key: Unique show identifier.
        title: Show title.
        imdb_id: IMDB ID (optional).
        network: Network name (optional).
        run_time_min: Episode runtime in minutes (optional).
        start_date: First air date (optional).
        end_date: Last air date (optional).
        country: Country of origin (optional).
        total_episodes: Episode count (optional).
        poster_url: Show poster image URL (optional).

    Returns:
        Configured ShowSchema instance.
    """
    return ShowSchema(
        epguides_key=epguides_key,
        title=title,
        imdb_id=imdb_id,
        network=network,
        run_time_min=run_time_min,
        start_date=start_date,
        end_date=end_date,
        country=country,
        total_episodes=total_episodes,
        poster_url=poster_url,
    )
