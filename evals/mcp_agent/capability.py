"""Run with `uv run evalkit run --capability mcp_agent` and configured LLM_API_URL and LLM_API_KEY."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
from collections.abc import Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn
from redis.exceptions import ConnectionError as RedisConnectionError

from epguides_api.main import app
from epguides_api.services import llm_service, show_service
from evalkit import Case

SHOWS: dict[str, dict[str, Any]] = json.loads((Path(__file__).parent / "shows.json").read_text("utf-8"))
JUDGED_METRICS: frozenset[str] = frozenset()
CONCURRENCY = 1
MIN_BAND = 0.05
MAX_MODEL_TURNS = 6
MAX_REQUEST_ATTEMPTS = 4
REQUEST_TIMEOUT_SECONDS = 60.0
AGENT_MODEL = "fast"
AGENT_CLIENT = "evals/mcp_agent tool loop"
AGENT_BACKEND = "own service"
UPCOMING_PREMIERE = "next-year"
UPCOMING_AIR_DATE = "upcoming-air-date:QuietOrbit"

SYSTEM_PROMPT = (
    "Answer the question about a TV show using only the tools. When you know the answer, reply with only a JSON "
    'object {"answer": <string>}. Give dates as YYYY-MM-DD, numbers as digits and titles exactly as the tools '
    "return them. When the tools show there is no such show or no such episode, the answer is null, not a sentence "
    'saying so: {"answer": null}.'
)


class AgentEvalError(RuntimeError):
    """The model could not be asked; the message never carries the service address."""


class McpServerStopped(AgentEvalError):
    def __init__(self) -> None:
        super().__init__("MCP server stopped before starting; check the server logs")


class NoCacheInEval(RedisConnectionError):
    def __init__(self) -> None:
        super().__init__("the eval runs without a cache")


class ModelNotConfigured(AgentEvalError):
    def __init__(self) -> None:
        super().__init__("no model service configured; set LLM_API_URL and LLM_API_KEY")


class ModelRequestFailed(AgentEvalError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"the model request failed ({reason}); check LLM_API_URL, LLM_API_KEY and the service")


def _premiere_date(premiere: str) -> date:
    """A premiere of `next-year` stays unreleased whenever the eval runs."""
    if premiere == UPCOMING_PREMIERE:
        return date(datetime.now(UTC).year + 1, 3, 5)
    return date.fromisoformat(premiere)


def upcoming_air_date() -> str:
    today = datetime.now(UTC).date().isoformat()
    return next(episode["release_date"] for episode in _episodes("QuietOrbit") if episode["release_date"] > today)


def _episodes(key: str) -> list[dict[str, Any]]:
    episodes = []
    for season, (premiere, titles) in enumerate(SHOWS[key]["seasons"], start=1):
        for number, title in enumerate(titles, start=1):
            aired = _premiere_date(premiere) + timedelta(weeks=number - 1)
            episodes.append({"season": season, "number": number, "title": title, "release_date": aired.isoformat()})
    return episodes


def _key_for(show_id: str) -> str | None:
    wanted = show_service.normalize_show_id(show_id)
    return next((key for key in SHOWS if show_service.normalize_show_id(key) == wanted), None)


async def _catalogue() -> list[dict[str, str]]:
    return [
        {
            "title": show["title"],
            "directory": key,
            "network": show["network"],
            "run time": "45 min",
            "start date": _episodes(key)[0]["release_date"],
            "end date": "" if key == "QuietOrbit" else _episodes(key)[-1]["release_date"],
            "number of episodes": str(len(_episodes(key))),
        }
        for key, show in SHOWS.items()
    ]


async def _episode_rows(show_id: str) -> list[dict[str, Any]]:
    key = _key_for(show_id)
    return _episodes(key) if key else []


async def _nothing(*_args: object) -> None:
    return None


async def _no_redis() -> None:
    raise NoCacheInEval


@contextmanager
def fixture_shows() -> Iterator[None]:
    """Serve the invented shows in place of the upstream site, without a cache."""
    upstream = "epguides_api.services.epguides"
    with (
        patch(f"{upstream}.get_all_shows_metadata", _catalogue),
        patch(f"{upstream}.get_episodes_data", _episode_rows),
        patch(f"{upstream}.get_show_metadata", _nothing),
        patch(f"{upstream}.get_maze_id_for_show", _nothing),
        patch("epguides_api.core.cache.get_redis", _no_redis),
        patch("epguides_api.services.show_service.get_redis", _no_redis),
        patch("epguides_api.services.show_service._search_catalogue", None),
    ):
        yield


async def _rpc(client: httpx.AsyncClient, method: str, params: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    return response.json()


async def _ask_model(
    client: httpx.AsyncClient, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> tuple[dict[str, Any], str | None]:
    base_url = llm_service._get_llm_base_url()
    if base_url is None:
        raise ModelNotConfigured
    body = {"model": AGENT_MODEL, "messages": messages, "tools": tools, "temperature": 0, "seed": 7}
    reason = "no attempt made"
    for attempt in range(1, MAX_REQUEST_ATTEMPTS + 1):
        try:
            response = await client.post(
                f"{base_url}/chat/completions", headers=llm_service._build_headers(), json=body
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            reason = type(exc).__name__
        else:
            if response.status_code == 200:
                payload = response.json()
                return payload["choices"][0]["message"], payload.get("model")
            reason = f"HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                break
        if attempt < MAX_REQUEST_ATTEMPTS:
            await asyncio.sleep(2**attempt)
    raise ModelRequestFailed(reason) from None


def fingerprint(model_name: object) -> str | None:
    """Tell models apart in public results without naming them."""
    return hashlib.sha256(str(model_name).encode()).hexdigest()[:8] if model_name else None


@asynccontextmanager
async def running_mcp() -> Any:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                await task
                raise McpServerStopped
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        sock.close()


async def solve(question: str, model: httpx.AsyncClient) -> dict[str, Any]:
    """Let the model work through the MCP tools until it answers or uses up its turns."""
    calls: list[str] = []
    marks: set[str] = set()
    models: set[str] = set()
    async with running_mcp() as address, httpx.AsyncClient(base_url=address) as mcp:
        listed = (await _rpc(mcp, "tools/list", {}))["result"]["tools"]
        tools = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["inputSchema"],
                },
            }
            for tool in listed
        ]
        offered = {tool["name"] for tool in listed}
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        for turn in range(1, MAX_MODEL_TURNS + 1):
            message, mark = await _ask_model(model, messages, tools)
            if mark:
                models.add(mark)
                marks.add(fingerprint(mark))
            requested = message.get("tool_calls") or []
            if not requested:
                reply = message.get("content") or ""
                return {
                    "reply": reply,
                    "calls": calls,
                    "turns": turn,
                    "finished": True,
                    "marks": sorted(marks),
                    "models": sorted(models),
                }
            messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": requested})
            for call in requested:
                name = call["function"]["name"]
                calls.append(name if name in offered else "unknown-tool")
                try:
                    arguments = json.loads(call["function"]["arguments"] or "{}")
                except json.JSONDecodeError as exc:
                    content = f"The arguments are not valid JSON: {exc.msg}"
                else:
                    reply = await _rpc(mcp, "tools/call", {"name": name, "arguments": arguments})
                    content = json.dumps(reply.get("result", reply.get("error")))
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    return {
        "reply": "",
        "calls": calls,
        "turns": MAX_MODEL_TURNS,
        "finished": False,
        "marks": sorted(marks),
        "models": sorted(models),
    }


async def run(case: Case) -> dict[str, Any]:
    with fixture_shows():
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as model:
            return await solve(case.input["question"], model)


def _normalized(value: object) -> str | None:
    if value is None:
        return None
    return re.sub(r"[^a-z0-9-]+", " ", str(value).lower()).strip()


def final_answer(reply: str) -> tuple[bool, str | None]:
    """Return whether the reply held the requested JSON object, and its normalized answer."""
    found = re.search(r"\{.*\}", reply, re.DOTALL)
    if found is None:
        return False, None
    try:
        parsed = json.loads(found.group(0))
    except json.JSONDecodeError:
        return False, None
    if not isinstance(parsed, dict) or "answer" not in parsed:
        return False, None
    return True, _normalized(parsed["answer"])


def score(case: Case, output: dict[str, Any]) -> dict[str, float]:
    given, answer = final_answer(output["reply"])
    expected = case.expected["answer"]
    if expected == UPCOMING_AIR_DATE:
        expected = upcoming_air_date()
    return {
        "answer": float(given and answer == _normalized(expected)),
        "needed_tool": float(bool(set(case.expected["tools"]) & set(output["calls"]))),
        **({"multi_step": float(len(output["calls"]) >= 2)} if case.id == "discover-earlier-episode" else {}),
        "within_limit": float(output["finished"]),
    }


def trace(output: dict[str, Any]) -> dict[str, Any]:
    return {
        "calls": output["calls"],
        "turns": output["turns"],
        "tier": AGENT_MODEL,
        "client": AGENT_CLIENT,
        "backend": AGENT_BACKEND,
        "model_fingerprints": output["marks"],
        "resolved_models": output["models"],
    }


def tasks(today: date) -> Iterable[Case]:
    """Every task, with its answer worked out from the fixture shows."""
    harbor, lantern = (_episodes(key) for key in ("HarborLights", "PaperLantern"))

    def season(episodes: list[dict[str, Any]], number: int) -> list[dict[str, Any]]:
        return [episode for episode in episodes if episode["season"] == number]

    listing = ["get_episodes", "get_seasons", "get_show"]
    longer = max((1, 2, 3), key=lambda number: len(season(harbor, number)))
    earlier = "Harbor Lights" if harbor[0]["release_date"] < lantern[0]["release_date"] else "Paper Lantern"
    for name, question, answer, tools in (
        ("next-air-date", "When does the next episode of Quiet Orbit air?", UPCOMING_AIR_DATE, ["get_next_episode", "get_episodes"]),
        ("latest-title", "What is the title of the most recent episode of Harbor Lights?", harbor[-1]["title"], ["get_latest_episode", "get_episodes"]),
        ("season-size", "How many episodes are in season 2 of Harbor Lights?", len(season(harbor, 2)), listing),
        ("longest-season", "Which season number of Harbor Lights has the most episodes?", longer, listing),
        ("episode-title", "What is episode 3 of season 2 of Harbor Lights called?", season(harbor, 2)[2]["title"], ["get_episodes"]),
        ("premiere-date", "On what date did season 2 of Paper Lantern premiere?", season(lantern, 2)[0]["release_date"], ["get_episodes", "get_seasons"]),
        ("finale-title", "What is the title of the season 1 finale of Paper Lantern?", season(lantern, 1)[-1]["title"], ["get_episodes"]),
        ("discover-earlier-episode", "Of Harbor Lights and Paper Lantern, which started earlier? What is the title of that show’s second season’s third episode?", season(lantern if earlier == "Paper Lantern" else harbor, 2)[2]["title"], ["get_episodes"]),
        ("started-first", "Which started first, Paper Lantern or Harbor Lights?", earlier, ["search_shows", "get_show", "get_episodes"]),
        ("unknown-show", "How many seasons does the show The Glass Meridian have?", None, ["search_shows"]),
        ("overall-ninth", "Counting all seasons from the first episode, what is the title of the 9th episode of Harbor Lights?", harbor[8]["title"], ["get_episodes"]),
        ("season-of-title", "In which season of Paper Lantern is the episode called The Procession?", season(lantern, 2)[1]["season"], ["get_episodes"]),
        ("finished-show-next", "When does the next episode of Paper Lantern air?", None, ["get_next_episode", "get_latest_episode", "get_episodes"]),
    ):  # fmt: skip
        yield Case(
            id=name,
            input={"question": question},
            expected={"answer": None if answer is None else str(answer), "tools": tools},
            source="harvest:fixtures",
            recorded=today,
            pinned=True,
        )


def harvest(since: date) -> Iterable[Case]:
    """Rebuild the tasks from the fixtures; no network."""
    return list(tasks(datetime.now(UTC).date()))
