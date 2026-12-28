"""Exercise the agent over a real local HTTP connection."""

import json
from pathlib import Path

from evalkit.capability import load
from evalkit.case import load_cases

ROOT = Path(__file__).parents[2]
MODULE = __import__(load("mcp_agent", ROOT / "evals").run.__module__)


async def test_agent_discovers_show_and_episodes_over_http(monkeypatch):
    messages = iter(
        [
            {
                "tool_calls": [
                    {
                        "id": "search",
                        "type": "function",
                        "function": {"name": "search_shows", "arguments": json.dumps({"query": "Paper Lantern"})},
                    }
                ]
            },
            {
                "tool_calls": [
                    {
                        "id": "episodes",
                        "type": "function",
                        "function": {
                            "name": "get_episodes",
                            "arguments": json.dumps({"epguides_key": "PaperLantern", "season": 2, "episode": 3}),
                        },
                    }
                ]
            },
            {"content": '{"answer": "Ash"}'},
        ]
    )

    seen = []

    async def ask(client, conversation, tools):
        seen.append(list(conversation))
        return next(messages), "test-model"

    monkeypatch.setattr(MODULE, "_ask_model", ask)
    case = next(
        case for case in load_cases(ROOT / "evals/mcp_agent/cases.jsonl") if case.id == "discover-earlier-episode"
    )
    output = await MODULE.run(case)
    assert "Paper Lantern" in seen[1][-1]["content"]
    assert "Ash" in seen[2][-1]["content"]
    assert output["calls"] == ["search_shows", "get_episodes"]
    assert MODULE.score(case, output) == {"answer": 1.0, "needed_tool": 1.0, "multi_step": 1.0, "within_limit": 1.0}
