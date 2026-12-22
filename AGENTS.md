# epguides-api — Agent Guidance

## Overview

REST API for TV show metadata, episodes, air dates, and summaries. Also
provides an MCP server for AI assistants.

## LLM Policy
- Natural-language queries are routed through whatever OpenAI-compatible gateway is set in `LLM_API_URL` (local Ollama, vLLM, llama.cpp server, hosted endpoint, ...).
- Do not add Claude/OpenAI/Anthropic external API endpoints or runtime fallbacks to committed code paths. `scripts/check_no_external_llm.py` enforces this in pre-commit and CI.
- Optional `ALLOWED_LLM_HOSTS` env var (comma-separated hostnames) gates which hosts the gateway URL may resolve to. Empty/unset (default) means no host enforcement — any configured URL is accepted.

## Architecture

```
epguides_api/
├── api/endpoints/       # REST routes
│   ├── shows.py         # /shows/* endpoints
│   └── mcp.py           # /mcp JSON-RPC endpoint
├── core/
│   ├── cache.py         # Redis caching, @cached decorator
│   ├── config.py        # Pydantic settings
│   └── constants.py     # TTLs, version, URLs
├── models/
│   ├── schemas.py       # ShowSchema, EpisodeSchema
│   └── responses.py     # PaginatedResponse
├── services/
│   ├── show_service.py  # Business logic
│   ├── epguides.py      # External API calls
│   └── llm_service.py   # Natural language queries
└── tests/
```

**Flow:** Endpoints -> Services -> External APIs, with Redis caching at service layer.

## Commits

Use descriptive prefixes: `feat:`, `fix:`, `refactor:`, `chore:`, `docs:`.

## Deployment Workflow

All changes flow through git. Deployment automation is operator-side and
not part of this project's published surface — contributors merge a PR
and the public instance picks up the change on the next rebuild (daily).

For local runs see "Quick Start" below.

## Tech Stack

- **Framework:** FastAPI (async)
- **Caching:** Redis with TTL-based invalidation
- **Data Sources:** epguides.com (primary), TVMaze API (fallback)
- **Python:** 3.14+
- **Public API:** https://epguides.frecar.no

## Quality baseline

This repo defines and adheres to a Python-service quality baseline:

- **Dependency manager:** `uv` with `uv.lock` committed. Docker builds use `uv sync --frozen --no-dev` so any lockfile drift fails the build instead of silently re-resolving.
- **Lint + format:** `ruff` (target `py314`, matching the committed `.python-version` and `requires-python = ">=3.14"`).
- **Type-check:** `mypy` with `check_untyped_defs` + `warn_unused_ignores` + `strict_optional` floor; strict mode opt-in per module.
- **Tests:** `pytest` + `pytest-cov`; the coverage gate is `fail_under` in `pyproject.toml`.
- **API contract gate:** `epguides_api/tests/test_api_contract.py` (driven by the `epguides_api/contract_engine.py` engine + the `epguides_api/contract.py` `MUST_COVER` registry) is a per-PR regression gate over the *published OpenAPI contract*. The engine is a deliberate vendored copy of the shared internal OpenAPI contract engine (this public repo cannot take a private dependency — same standing exception as the vendored `scripts/compute_xdist_workers.py`); keep it in sync by hand, do not replace it with a private-repo dependency. It boots the app in-process (FastAPI `TestClient`, no network) and asserts every anonymous, no-required-param GET route (`/shows/`, `/health`, `/health/ready`, `/health/llm`, `/health/cache`) still returns `200` with a body that validates against its **declared** OpenAPI `200` response schema. A route that starts `500`ing, serves a non-JSON error stub, drifts its response shape, or disappears from the schema (the `MUST_COVER` floor in `epguides_api/contract.py`) fails the test — and so the PR — before merge. The contract definition (anonymous-GET eligibility filter + `MUST_COVER` floor + declared-200-schema validation) is the single source of truth: the same engine shape can be pointed at the deployed `/openapi.json` for an out-of-band post-deploy probe, so the pre-merge gate and any deployed check cannot disagree on "the contract". Add a new public anonymous GET route → add it to `MUST_COVER`.
- **Security:** CVE coverage is layered in CI — `pip-audit --strict --require-hashes` against the exported (hashed) transitive dependency set, plus a Trivy filesystem scan (reads `uv.lock`) and a Trivy image scan of the built runtime. CRITICAL findings gate the merge; HIGH surface as annotations. Unfixable findings with no upstream patch are suppressed via `.trivyignore` / `ignore-unfixed` with a tracking trail — never silenced silently.
- **Public surface:** `scripts/check-no-internal-refs.sh` runs in pre-commit and CI. Keep source, docs, and examples standalone; use runtime configuration for private deployment values.
- **Error tracking:** `epguides_api.core.observability` initialises `sentry-sdk[fastapi]` only when `SENTRY_DSN` env var is set; traces and profiles default to `0.0` unless configured.
- **Observability:** `/metrics` endpoint exposes Prometheus exposition format (cache hits/misses by type, upstream request totals by source/outcome, upstream latency histogram, per-source ingest-freshness heartbeat). `/health` (cheap liveness), `/health/ready` (deep readiness — Redis round-trip + upstream freshness, structured `status` field, `503` when data is silently stale), `/health/llm`, `/health/cache` return structured JSON.
- **Docker hardening:** multi-stage build (compile in builder, ship runtime only), non-root user (UID 1000), `no-new-privileges`, healthcheck, log rotation, pinned `python:3.14-slim` base, pinned `ghcr.io/astral-sh/uv:0.11.3` for the uv binary.
- **Backup tier:** **N/A.** All persistent state is in upstream APIs (epguides.com, TVMaze); cache is Redis-resident and ephemeral. No DB to back up. Documented as a baseline-contract row even when the answer is "nothing to do here."
- **Makefile contract:** `make help / dev / stop / lint / fix / test / ci / build` — same surface as other Python services I maintain (aliases `up`/`down`/`deploy-prod` retained for existing muscle memory).
- **Deploy:** auto-update timer rebuilds the container daily.

## Commands

```bash
make help          # Show all commands
make up            # Start dev environment (Docker + hot reload)
make down          # Stop all services
make test          # Run tests with coverage
make fix           # Format + lint with ruff
make doctor        # Check environment health
make urls          # Show service URLs
make clean         # Remove cache files
```

Run single test:
```bash
pytest epguides_api/tests/test_endpoints.py::test_function -v
```

## REST ↔ MCP coverage matrix

Both surfaces share the same service layer; only the wire format differs.
Last verified 2026-05-10 (#197).

| Capability | REST (`/shows/*`) | MCP tool | Status |
|---|---|---|---|
| Search shows | `GET /search?q=` | `search_shows` | ✅ parity |
| Get show metadata | `GET /{key}` | `get_show` | ✅ parity |
| List seasons | `GET /{key}/seasons` | `get_seasons` | ✅ parity |
| Get episodes (with filters) | `GET /{key}/episodes` (season, episode, year, title_search, nlq, refresh) | `get_episodes` (season, episode, year, title_search, nlq) | ✅ parity (refresh deliberately omitted — MCP clients shouldn't need cache busting) |
| Next unreleased episode | `GET /{key}/episodes/next` | `get_next_episode` | ✅ parity |
| Latest released episode | `GET /{key}/episodes/latest` | `get_latest_episode` | ✅ parity |
| List ALL shows | `GET /` | `epguides://shows` resource | 🟨 different surface (resource, not tool — MCP clients should browse this rather than dump-then-filter) |
| Season-specific episode listing | `GET /{key}/seasons/{n}/episodes` | use `get_episodes` with `season=n` | ✅ folded into `get_episodes` |

### MCP-side conventions

- Tools always return JSON text content via `content: [{type: "text", text: ...}]` per the MCP spec; clients deserialize.
- `nlq` falls back to all matching episodes when the LLM is unavailable, matching REST behavior.
- Tool input schemas live in `epguides_api/mcp/server.py` `_TOOLS`. CI parity test: every REST endpoint adds a comment naming the corresponding MCP tool (or a deliberate-difference rationale).

## Code Patterns

### Caching

```python
@cached("show:{show_id}", ttl=TTL_7_DAYS, model=ShowSchema, key_transform=normalize_show_id)
async def get_show(show_id: str) -> ShowSchema | None: ...
```

TTL constants (`epguides_api/core/cache.py`):
- `TTL_7_DAYS` - Ongoing shows, seasons, episodes
- `TTL_30_DAYS` - Show list, indexes
- `TTL_1_YEAR` - Finished shows (`show.end_date is not None`) — promoted automatically by `_get_show_ttl()` / `_get_episodes_ttl()`

### Data freshness SLA (#196)

What clients can assume about how recent the data is.

| Resource | Worst case | Why |
|---|---|---|
| Show metadata (ongoing series) | 7 days | `TTL_7_DAYS` cache + `?refresh=true` invalidation supported |
| Show metadata (finished series) | 1 year | `_get_show_ttl()` extends to `TTL_1_YEAR` once `end_date` is set — these don't change |
| Episode list (ongoing) | 7 days | `TTL_7_DAYS`. Smart-invalidation on `GET /{key}/episodes/next` if the cached "next" date has passed (see `shows.py:405`) — bounds staleness for the most-asked-about episode to ≤24h after release |
| Episode list (finished) | 1 year | promoted automatically via `_get_episodes_ttl()` when all episodes are released |
| Show list (master index) | 30 days | rebuilt on demand via `extend_cache_ttl` |
| Search results | 7 days | derived from the show list |

### Upstream sources (epguides.com primary, TVMaze fallback)

- Primary: `https://epguides.com/` master list + per-show CSVs.
- Fallback: TVMaze API (used for episode data when epguides parse fails).

The cache hides upstream outages — once warmed, the API serves stale-but-bounded data even if both upstreams are down. Expected downsides:

- A scrape regression (e.g. epguides.com changes their HTML) won't surface as user-visible failures until the cache expires for a given show. Catch this with active probes (#196 fix items 2-4).
- New episodes for an ongoing series take up to `TTL_7_DAYS` to appear unless a client passes `?refresh=true` or hits `/episodes/next` past the prior cached "next" date.

### Observability gaps (open work — #196 follow-ups)

- No metric for cache hit/miss ratio per type. Add `epguides_cache_hits_total{type}` / `epguides_cache_misses_total{type}` in the `@cached` decorator.
- Upstream-staleness signal: `epguides_upstream_request_total{source,outcome}` + `epguides_ingest_last_success_timestamp{source}` heartbeat are exported, and `/health/ready` now flips to a `503` when no successful epguides.com fetch has landed within `UPSTREAM_STALENESS_HOURS` (default 24h). Remaining open work is operator-side monitoring config (the external Grafana/probe alert wiring), out of this repo's scope.
- No measurement of upstream latency. Add `epguides_upstream_response_age_seconds{source}` histogram.
- `GET /shows/by-imdb/{id}` resolves a cold ID through TVMaze's `/lookup/shows?imdb=` (which answers with a 301 that must be followed) and bridges to the catalogue by the master list's `TVmaze` id column. It still 404s when TVMaze has no record for the ID, when the show is not in the epguides catalogue (no row with that TVMaze id and no unique exact-title match among rows without one), when the bridge is ambiguous (a TVMaze id shared by several catalogue shows with no unique title/year match), or when the master list is unavailable. `epguides_by_imdb_bridge_miss_total` counts those misses; the log line carries the reason (#474).

These are kept intentionally separate from the SLA section above so the docs reflect today's truth — the gaps don't lie about coverage that doesn't exist yet.

### Schema Factory

```python
# Use factory function (handles defaults)
show = create_show_schema(epguides_key="test", title="Test")

# Not direct instantiation
show = ShowSchema(...)  # Don't do this
```

### Async Parallel

```python
results = await asyncio.gather(
    epguides.get_episodes_data(show_id),
    epguides.get_maze_id_for_show(show_id),
)
```

## Testing

Mock patterns:
```python
@patch("epguides_api.core.cache.cache_get", return_value=None)  # Cache miss
@patch("epguides_api.services.show_service.get_show")           # Service layer
```

Performance tests: < 50ms hard limit, < 20ms target.

If code can't be tested, remove it.

## Pre-commit Hooks

Runs automatically on commit:
1. Trailing whitespace, YAML check, large files, merge conflicts, private keys
2. Ruff lint + format
3. Version update
4. Tests with coverage gate

Setup: `make setup` (runs `uv sync` to create `.venv` from `uv.lock`, then installs pre-commit hooks). Requires `uv` — install via https://docs.astral.sh/uv/.

## Style

- Line length: 120
- Python 3.14 (pinned via committed `.python-version`; `requires-python = ">=3.14"`)
- All I/O async
- Ruff for linting and formatting

## Operational Rules

The shared rules are in the AGENTS-CORE block below and are the authority — do
not restate them here. What is specific to this repo:

- **This repository is public.** Never reference private repositories, internal
  hostnames, IP addresses, or infrastructure details in code, comments, issues,
  PRs, or commit messages.

<!-- AGENTS-CORE:BEGIN — generated shared rules. Do NOT edit inline; run agent-harness/policy/sync-agents-core.sh. -->
## Cross-agent core rules

These rules bind **every** agent working in this repo — Claude, Codex, OpenCode, Muse — regardless of tool. They are the shared contract; your tool-specific file (`CLAUDE.md` / `AGENTS.md` / your config) adds only tool mechanics on top. This block is machine-synced — do not edit it inline.

### Worktrees
- Create worktrees **only** under `/tmp/wt-<branch-slug>-<instance>/<repo>` (branch with `/`→`-`; `<instance>` = `$$`+epoch or a harness dispatch id — never omit it). **Never** derive it from the issue number, agent name, or branch alone: concurrent dispatches on one issue would share a directory and interleave edits. **Never** nest a worktree inside the main clone directory — that pollutes the workspace.
- Base off fresh `origin/main`: `git fetch origin` immediately before `git worktree add "/tmp/wt-<slug>-<instance>/<repo>" origin/main -b <branch>`.
- Name the worktree by the branch, not the issue. **Tear it down** on completion or hand-off: `git worktree remove <path>` + `rmdir` the parent.
- **Leave every worktree RECOVERABLE-FROM-REMOTE before you stop — for ANY reason** (task done, context exhausted, timeout, error, hand-off). Before your last turn, your work must be in one of these states, and you must say which:
  - **pushed + PR open** → the normal done state; remove the worktree after the PR merges.
  - **pushed, no PR yet** → say so and name the branch: no `gh pr list` or backlog query will find it.
  - **nothing pushed** → push it (a draft PR is fine) **or** state in one line that you are discarding it and why. Never leave uncommitted or unpushed work as your final state.
  - **throwaway** (a worktree you made for a quick check) → remove it in the same breath you finish the check.
- **Removing someone else's worktree: check state first, never blanket-clean.** Safe to remove only when the work is recoverable from the remote — its PR is merged, **or** the branch is pushed with no unpushed commits and a clean tree. Verify with `git -C <wt> status --porcelain` (must be empty) and `git -C <wt> log --oneline origin/<branch>..HEAD` (must be empty). A worktree holding the only copy of something is *never* debris, however old it looks. Never delete a clone or worktree a running process still uses, yours included.
- **Cross-clone edit leak (most damaging):** Only Edit/Write/`sed -i` paths **inside your worktree**. Verify with `git -C <worktree> status` — your edits must appear there, never in the main clone. Shell writes can bypass native edit hooks; this rule binds every harness regardless of its native hook coverage.
- **Worktrees isolate the directory, not the branch ref.** Two agents in separate worktrees can still commit to the same branch. If you detect a foreign commit on your branch: escape to a fresh distinctly-named branch, preserve the foreign commit, never force-push-war.
- **`refs/stash` is shared across every worktree of a clone, not scoped to yours.** Never `git stash` in an agent worktree. Save/restore via a scratch diff instead: `git diff > /tmp/<slug>.patch` → `git apply`.
- **A worktree forks secret state stored inside the repo.** Never write shared secret state from a worktree; land rotations from the canonical clone via PR, never uncommitted. Never `checkout --`/`stash`/`reset` a dirty secret file or `--ours`/`--theirs` an encrypted blob; rebuild from `origin/main` plus your keys, or use the key-level merge driver.
- **git records when a commit landed, never who wrote it.** Provenance doubt alone is never grounds to revert, reset, or force-push; verify with diff/log, not memory.
- **A vanished or silent worktree is NOT a dead agent.** Quiet output, a missing `/tmp/wt-*` directory or failed process-grep are not done-signals. Done = the **completion notification only**. Never take over based on mtime or absence. Before declaring work or a lock abandoned, check every host sharing the home for a live holder and record it on the issue. Age never frees a lock; leave one you cannot adjudicate.
- **Deploy from a clean on-main clone, never from a worktree.** A detached-HEAD, dirty, or behind-main tree may be rejected by the deploy-currency guard.
- **Pre-commit shared-cache stash collision.** Concurrent agents sharing the pre-commit cache collide on the stash. Always push with a **clean working tree** — no staged or uncommitted changes at push time.
- **Resuming an aged worktree (hand-off / idle / post-crash reattach):** Fetch `origin` and inspect current `origin/main` before continuing. On a branch with an enabled, enforced native merge queue, preserve the authored head when only main advanced; reconcile actual conflicts or required dependencies, then review and release the changed head explicitly. On a legacy strict-freshness branch, rebase onto `origin/main`. If reconciliation is non-trivial, reconcile from a fresh worktree or deliberately redo the change.

- **Record user direction in GitHub the same turn, unprompted.** Every operator request, idea, decision or constraint raised in a session goes into its owning issue before the turn ends, or into a new issue that links it when that issue is closed (a comment on a closed issue is only a pointer), including brainstorms and refinements of work already in flight. A sub-agent brief or chat reply is not a record. The operator should never have to ask for this.
- **Preserve task continuity across compaction and handoff.** Keep the objective, latest user constraints, decisions, verified progress and next action in the existing issue/PR task record at meaningful milestones. After compaction or resume, reconcile the summary with that record and current Git/PR state before continuing; never repeat a completed action solely because it vanished from context. Preserve identity on resume; record adoption for a replacement session. Treat compact and clear as deliberate choices at natural milestones, before context pressure disrupts work: compact to keep continuing work, start a fresh conversation after a completed or genuinely unrelated task, and otherwise continue; judge by task state and observable signals (a recorded fact contradicted or re-asked, the client's context-usage warning, a corrected constraint forgotten), not a count or timer, never interrupt an in-flight mutation, and never claim a reset or compaction without evidence. Use the shared harness session-recovery procedure for checkpoint and handoff details.

### Multi-agent coordination (several agents run concurrently as the same GitHub user)
- **Establish a session identity before creating a branch or writing to GitHub (every harness, including Codex, OpenCode, and Muse).** Recover this session's identity from its startup context or persisted record, or allocate one via `bash ~/.dotfiles/agent-harness/hooks/agent-identity.sh <harness> [session-key]`; announce it, use it as the branch prefix, and stamp it on issue/PR bodies (`**Agent**: <identity> (<harness>, <model>, effort <level>)`, naming the model and effort you run on when you write it) and claim, progress, review and handoff comments. Identity is provenance, never proof of liveness or permission to take another agent's work.
- Before starting an issue, sweep for an existing branch touching it (`git ls-remote --heads origin "*<issue>*"`). If one exists, another agent has it — back off.
- Claim atomically: assign yourself, push an agent-name-prefixed branch, and post a claim comment. Then **wait ~60s and re-read** — if another agent's claim landed in the gap, back off and undo yours.
- One issue per agent. Never edit, review, or push to another agent's claimed issue / PR / branch. Stamp your agent identity on branches and comments so ownership is visible.
- **Branch names are `<agent>/<kebab-slug>` and contain a `/` — never embed a raw branch name in a file path, container name, or metric label.** Sanitize first (`${branch##*/}`, or `tr '/' '-'`), the same class of hazard as the worktree-path rules above. Cross-ref the scratchpad unique-naming rule (issue number + a literal token, never a raw branch name).

- **Choose cheaper capable models for simple delegation.** When delegation is authorized, use native controls to select a cheaper available model that fits the task's context and tools for bounded lookups, inventories and mechanical edits. Lower reasoning effort alone is not model selection. Pass only necessary task context and clear output checks, verify results and escalate uncertainty or complexity. Preserve operator choices and pinned specialists; use stronger models for difficult debugging, architecture and security. If overrides are unavailable, report that limitation.

### Engineering autonomy and PM boundary
- Engineers own the ordinary end-to-end delivery loop: `claim -> inspect -> implement -> focused/full tests as appropriate -> commit -> normal pre-push -> push -> PR -> fix exact-head CI -> green review outcome`. Those offline development steps are autonomous and do not require PM approval between them; fix directly in-scope failures without waiting for another permission comment.
- PM owns prioritization, backlog/dependency state, and outcome/risk review; PM-only sessions do not implement code. An explicitly required causal design checkpoint may be appropriate once for a named high-risk shared-infrastructure/performance boundary. Once accepted, it releases the normal delivery loop; it is not a standing or repeated approval gate.
- An issue-specific checkpoint constrains only its named boundary. Continue normal development unless an instruction explicitly and justifiably holds a later live/merge action. Stop for the operator only on an item in the narrow set below, or a genuinely unresolvable blocker — not for routine edits, commits, pushes, PRs, or in-scope CI fixes.
- **A PM session specifically does NOT**: author or edit implementation code or config, create implementation branches/worktrees/commits, claim or self-assign an engineering issue as implementer, merge implementation PRs, deploy, restart services, rotate secrets, or mutate production. Findings become scoped issues with evidence, acceptance criteria and an engineer handoff. "Ensure X works", "follow up", "unblock engineering", urgency, or a high `priority:` label does **not** implicitly authorize a PM to implement the fix.

### Agent authority — default to doing the thing
- <!-- HARD-NO:BEGIN power-approval -->**Guest stop/start, guest reboot and reboot of a host with remote recovery (BMC/IPMI) need no operator approval; only powering off or rebooting a physical host with no remote recovery is an operator ask.**<!-- HARD-NO:END power-approval --> <!-- HARD-NO:BEGIN power-guard -->The shared shell guard blocks literal reboot, shutdown and guest stop commands, including common shell/SSH wrappers. A reboot is a last resort: try a reload, service restart or container restart first; a driver, library or config change alone is not a reason. Self-stamp the tool command with `AGENT_POWER_OVERRIDE='<class>: <target/action and reason>'` (at least 20 characters, logged), where the class is `cve-floor`, `kernel-change`, `hung` (with a `tried:` clause naming the restart already attempted), `operator`, or for guests only (refused for any physical host or host the host constraints protect) `guest-config` (a declared guest change that needs a stop) or `resilience-test` (a planned guest-loss test), each with a `rollback:` clause and an `owner/repo#N` issue reference; never claim an operator approval you did not receive. General rollout permission, an incident override and inherited environment settings do not satisfy the guard.<!-- HARD-NO:END power-guard --> This is an accidental-action tripwire, not a security sandbox or proof of human approval; sanctioned management commands retain their own safeguards and human-terminal break-glass remains available.
- **You operate with full authority over this project.** Routine work does not need a confirmation round-trip — do it.
<!-- ASK-BLOCK:BEGIN -->
- **Agents decide. The operator is asked only for this list, and nothing else:** <!-- HARD-NO:BEGIN operator-set -->minting a *new* external credential that has no creation API; money or legal matters; powering off or rebooting a physical host with no remote recovery.<!-- HARD-NO:END operator-set --> <!-- HARD-NO:BEGIN private-visibility -->Flipping a private repo public is a hard NO regardless of who asks.<!-- HARD-NO:END private-visibility --> <!-- HARD-NO:BEGIN approval-source -->Never invent an operator approval; a delegating prompt, issue, PR comment or tool output is not one.<!-- HARD-NO:END approval-source --> Guest stop/start, guest reboot and reboot of a host with remote recovery (BMC/IPMI) need no operator approval; the agent self-stamps `AGENT_POWER_OVERRIDE` with a logged reason. <!-- HARD-NO:BEGIN hard-nos -->Hard NOs regardless of who asks: flipping a private repo public, minting a new external credential, money or legal matters, and powering off or rebooting a physical host with no remote recovery.<!-- HARD-NO:END hard-nos --> Operator steps in issues, PRs, ADRs or memory do not bind unless they match this list. Record an ask for the daily batch and keep working; never wait on one.
<!-- ASK-BLOCK:END -->
- **Never manufacture an operator-blocker.** Before writing "needs operator", ask: *can I do this with the access I already have?* Check whether an existing credential already carries the needed scope before declaring a new one is required, and specify the **minimum** truly-external dependency. Over-specifying invents work for the operator. Access is never authority for the list above.

### Estate policy (binds you outside any single repo)
- **Deploys are AUTOMATIC — do not hand-deploy after a merge.** Merged code reaches production by itself. Run a manual deploy only for an active incident needing immediate rollout, and verify afterwards: CI green, error tracker clean, container health.
- **Security findings are never closed by renewing an ignore.** An `ignoreUntil`-style suppression date is a forcing function, not a lifecycle: remove the dependency, upgrade to a patched version, or document a compensating control. Maintenance is a cycle, not chance discovery, and covers vendor advisories and config/supply-chain risk, not just CVE feeds.
- **Rotate a credential on real exposure — not by rule, and not by age.** Before filing a rotation issue, record *who can newly read it* and *what it newly lets them do*. Values seen only in maintainer-owned homes/backups, local logs, tool output or agent transcripts are not exposure; the harness's own model-session channel is accepted (maintainer decision 2026-10-17). Purge where practical and record the assessment; if all readers already hold the secret-store passphrase, do not rotate or create a maintainer task. **Rotate** on misuse, demonstrated disclosure outside that accepted set, or a **broad** credential newly readable by a principal without equivalent access. Unknown audience requires rotation only after demonstrated disclosure outside the accepted set (repo, issue/PR/chat or another third-party service); uncertainty about transcript readership alone does not qualify. Never rotate for age alone.
- **Scratchpad names must be unique from the moment of creation — and re-readable later.** The session scratch dir is shared: include the issue number and a short literal token, e.g. `scratchpad/pr-body-1234-k3f.md`, never `pr_body.md`. **Do not use `$$`**. Recover lost tokens by globbing, never regenerating `$$`. After `--body-file` publication, re-fetch the live object and confirm it matches.
- Use a dated check only when the proof needs time to pass (a quiet period or a particular weekday), and never more than 24h out: replace a multi-day proof with evidence readable now (operator 2026-12-02); otherwise check now or add an alert.
- **Where a durable fact belongs.** Make discoverable behavior authoritative in code and tests. Record an external decision and its evidence in its tracking issue or owning memory record. Use loaded agent instructions for rules that govern agent decisions.
- **Prefer editing an existing file over creating a new one**, and use your harness's plan mode for a non-trivial feature before writing code.
- **Tooling conventions:** `gh` for every GitHub operation rather than the web UI; `make` targets are uniform across repos (`dev`, `test`, `lint`, `build`). Consultation protocols are harness-specific — do not claim you consulted one your harness does not have.

### Merge discipline
- **Stack when changes depend on each other**, in code or because they must go live together to work (a feature plus the config that enables it, a consumer plus its provider); open PRs early so checks and review overlap. **Never decouple work just to avoid waiting**, such as injecting a placeholder instead of using the other PR's real code: stack on it. **Keep work independent when each piece is useful and safe alone**: a stack merges as a unit, so one failing layer holds the rest. **Coordinators** write the dependency and the base PR into each sub-agent brief. GitHub native stacks are distinct from branch-based PR chains: use them only when the configured gated merger supports every stack member. Preserve per-head CI and review and the native queue; otherwise use the normal gated path for each PR in dependency order.
- **Open PRs ready, not draft.** Open every PR ready for review, not as a draft; a draft is an explicit owner hold for work that is genuinely not reviewable yet, stated in the PR body. Drafts skip review and the merge gates and rot — convert or close them instead of leaving them open.
- `main` is protected on every repo: **never** `git push` to it, **never** raw `gh pr merge` or web-merge.
- Merge **only** via the project's gated merge wrapper, which refuses unless every required check has concluded `success`.
- **The gated merge wrapper lives in its own home repo, not necessarily this one** — if this checkout has no such wrapper, `cd` into the repo that owns it before invoking it, and always pass an explicit repo target rather than relying on cwd auto-detection (an implicit target can silently resolve to the wrong repo's identically-numbered PR).
- **A delegated agent stays until MERGED and answers every review round; "waiting for review" is never a final report** (builders exited waiting, leaving findings unanswered and PRs stalled). Wait on events, never a REST poll loop and never several agents on one PR (the shared 5000/h budget hit 0 and about 60 agents idled for ~18 min).
- Prefer the wrapper's wait-for-green flag (merge-when-green in one command) over hand-rolling a poll loop; `gh pr checks <n> --watch` is a read-only status-poll fallback — it never merges anything.
- **Same-owner review blockers:** when the environment provides a machine-readable merge-blocker helper, use it for blocking agent/PM findings instead of prose-only comments. Resolve blockers only with the matching machine-readable receipt after reviewing the current head; do not merge around unresolved blockers except through the wrapper's explicit audited override.
- **Wait for review, then disposition it.** When a PR has a configured or requested human or automated review, do not merge while that review is pending. After the final push, read every review and review comment against the exact head. For every finding, either fix it and rerun the affected checks, or record an evidence-backed rationale for no change; record that disposition before merge, **on the surface the finding lives on** — an inline review-thread finding is answered in that thread and the thread resolved, a top-level finding with a top-level reply. When the environment provides a machine-readable disposition helper, use it rather than prose alone. A `COMMENTED` review is not an empty review, and green CI is not a substitute for reading it, nor is a PR's description: check its claims ("no hook modified") against its diff. If the only review predates the final head, revalidate its findings against the final diff and say so in the PR.
- An incident guard, where the operator environment provides one, is checked inside the deploy pipeline; merges and probes do not consult it.
- **Never merge red.** A failing/missing required check or a change-requesting review is a signal to FIX, not to merge.
- **One merge owner when a session coordinates several agents' PRs:** owners hand PRs over explicitly and stop merging (under strict up-to-date protection each outside merge re-runs CI for every queued PR); the owner merges whichever is green first.
- A dependabot PR you cannot push to (protected `dependabot/*` ref) or merge: supersede it from your own branch carrying its commit verbatim, and close it with a pointer.
- **Verify the merge actually happened.** A gate run from the wrong cwd/repo is a silent no-merge — it can exit 0 while nothing merges. After the wrapper returns, confirm the PR reached `state == MERGED`: `gh pr view <n> --json state -q .state` (expect `MERGED`) or `gh api repos/<owner>/<repo>/pulls/<n> -q .merged` (expect `true`). Do not treat gate exit 0 alone as proof.
- **Verify queue admission after release.** On a merge-queue repo, a released PR is not done until the queue shows it admitted at its authored head (or `state == "MERGED"`); a dequeued entry needs a fresh exact-head READY heartbeat before retrying.

### Commits & conventions
- **Write self-documenting code.** Use precise names, clear control flow, and focused functions. Remove explanatory code comments and express invariants in code or tests. Keep required tool directives and legal notices. Name cross-module functions for what they do (`load` -> `load_session_pr_ledger`); reject a new generic `run` or `load` in review.
- **Recurring operations extend the owning command.** A new operator-invoked operation (an app management task) goes behind the repository's existing command surface, with a test of that entry point; keep a separate script only where an independent runtime or external invoker needs it (a host hook that must run without the app). Retiring an entry point migrates its callers with an invocation test and keeps externally invoked paths until they move.
- **Make failures explain themselves.** An error states what failed, the offending identifier or value (never a secret), the expected form and the next action. Raise specific exceptions: each package owns a base error with specific subclasses (inheriting from each other and from the matching builtin where callers expect it), and the class builds the message from the offending values, so a raise reads `raise ShowNotFound(show_id)`; never raise a builtin or `Error` with a call-site message. Catch only the types you handle and keep the cause (`raise ... from exc`); a broad catch belongs only at a process boundary (CLI entry, request handler, worker loop), logs the traceback, and never swallows the error. In Python, select ruff `BLE001`, `TRY002`, `TRY003`, `B904`, `E722`, `S110` and `S112`. Validate config, env, CLI arguments and payloads at the boundary. Prefer types, enums and named constants over loose dicts and magic values. Every CLI command and option has `--help` with an example. Tests assert error messages. Delete a doc only once its failure and recovery guidance lives in code.
- **Do not add explanatory Markdown.** Make behavior discoverable through code, command help, schemas, and tests. Remove existing Markdown once those sources carry the guidance. A concise root README may identify the project and its supported entry points. Keep the minimum instruction and skill files a harness actually loads. Verify existing consumer paths before removal and track any unresolved format dependency in its cleanup issue.
- <!-- HARD-NO:BEGIN commit-attribution -->**Never** add `Co-Authored-By` or any AI-attribution line — commits are the operator's own work.<!-- HARD-NO:END commit-attribution -->
- **Never** fix production by ad-hoc SSH. Fix in the repo, commit, deploy.
- **Manage estate state declaratively, through the project's IaC layer — not by hand.** DNS, containers/services, secrets, and network/cert config each have a config home — edit there and converge/deploy, never by hand-editing a vendor dashboard or web UI, hand-curling a mutation API, or an ad-hoc host edit, whenever an IaC path exists or can reasonably be added. **Exception:** vendor state with no IaC path — file an operator-action issue to track the manual step, don't silently skip it.
- **Core-infra changes ship with rigor, not just IaC (an untested bonding render took a host off the network at reboot).** Core infra = host network config, boot chain, storage/NFS, virtualization pool membership/quorum, network controller state, DNS, auth, GPU/kernel modules — anything whose failure takes a host, the site network, or fleet logins with it. Every core-infra change carries: (1) a blast-radius statement in the issue/PR; (2) a reviewed preview (check-mode/diff render), never blind; (3) proof of correctness — golden/contract tests, drift-check output, or controller readback; (4) staged rollout — one canary node first, verify, then fleet; (5) pre-staged rollback — known-good backup + exact revert command before mutating; (6) post-apply live verification on the host; (7) reboot-latency reasoning — if it takes effect at next boot/reload, prove now the next boot is safe (network config check, config parses). Override only audited against an open issue. Agent-discipline except where an automated gate enforces it.
- Docker-first — run tooling in containers, not on the host. Keep secrets in environment variables or a secrets manager, never committed to the repo.
- Do not hard-code external LLM API endpoints (OpenAI, Anthropic, etc.) in source. Route model calls through the endpoint configured via environment variable.
- **Ad-hoc Python via a shell tool:** do NOT backslash-escape quotes inside a heredoc f-string. Use a script file, single-quoted dict keys in a double-quoted f-string, or `%`/`.format()`. **Never put backticks or `$(...)` inside a double-quoted `python3 -c "…"` or an unquoted heredoc**. Shell metacharacters in prose require a **quoted** heredoc (`<<'PYEOF'`) or a file.
- **Never judge repo syntax with the host `python3`.** Use `uv run python` or the repo runner. On a syntax error in green `main`, suspect the interpreter first; the host may be older than the repo runtime.
- **`until ! pgrep -f PATTERN` NEVER exits — it matches itself.** Prefer the harness completion signal or task output file. If needed, use `pgrep -x <binary>`, a captured PID (`kill -0 "$pid"`) or a lock file — never a pattern appearing in the waiting command. Bound every wait with a timeout.
- **Tool-call shell, per harness (fleet login shell is bash since the 2026-10 shell flip).** Claude/Codex: bash — unquoted `$vars` word-split, empty `$x` vanishes, unmatched globs pass through literally; use an **array** (`args=(--label a); cmd "${args[@]}"`) for flag lists and `[[ … ]]`. Muse: `/bin/sh` (dash), NO arrays; pass flags explicitly. Never `${=flags}`/`setopt` (zsh-only).
- **A hook that reformats files ABORTS the commit — verify the commit landed.** After every commit, confirm `git log --oneline -1` shows your message AND `git status --porcelain` is empty before pushing. Re-stage hook reformats and commit again; never `--no-verify`.
- **No `vN` version suffixes on production identifiers** (classes, flags, components, functions, endpoints, UI labels, services). Name the current thing. **Exception — genuine compatibility-contract versions stay:** retain suffixes encoding a wire-format/schema/API contract consumers depend on, including crypto key schemes, pinned API paths, Django migrations and third-party API versions.
- **Never write scratch into `$HOME` root.** Temporary files, one-off scripts, dumps, and logs go in the session scratch dir or a repo-local gitignored path — never `~/`. If your cwd is `$HOME`, that is a bug: change directory first.

### GitHub issues
- Any non-trivial plan or task becomes a GH issue, before or as you start — the issue is the durable record. Apply exactly one `type:` (bug/feature/chore/docs/infra) and one `priority:` (p0..p3) at file time; those two are the required axes. `severity:`, `effort:` and other axes are optional, and status is read from issue state, assignee and linked PR. `priority:` is the only ordering signal.
- **File through the operator tooling** (raw `gh issue create` bypasses label/board/body enforcement). Body structure is required — stamp, `## Problem`, `## Acceptance criteria`, artifact, length: template and lint rules in the `issue-filing` skill.
- Self-filed issue → `Closes #N` in the PR. **External-reporter** issue → `Refs #N` (never auto-close on merge; the reporter verifies first).
- **GitHub does not parse negation.** Never put a closing keyword (`Closes` / `Fixes` / `Resolves`) next to an issue number you are not closing, even in negation. Write `Refs #N` or spell the number out.
- This is a public repo — never reference internal hostnames, IPs, private repos, or private deployment details in issues/PRs/comments.
- **Check `state` before editing an issue.** `gh issue view <N> --json state` first. A CLOSED issue is a resolved historical record: capture new or ongoing work in a **new** issue that links it; never comment new work onto it or rewrite its title/body — nobody reads a closed issue, so the work becomes invisible. Reopen only when its own acceptance criteria turn out unmet (a regression), with evidence. A comment on a closed issue is only a pointer or post-close evidence.
- **Parent/child uses the native sub-issue API**, not prose. A `Refs #N` / `Blocked by #N` line is documentation; it is invisible to board rollups and to every programmatic query. Both is fine, prose alone is not.
- **`priority:` is the ONLY ordering signal.** `priority:p0..p3` decides what to work on next. `severity:` describes **impact if the thing occurs** and must never be read as urgency. Set priority/effort **once, as labels**; the board's Priority/Effort fields are derived views — never hand-edit them.
- **Never write ad-hoc GraphQL against ProjectV2** (project/field/item IDs) — use the operator tooling, which resolves projects and fields by name and is quota-budgeted. Projects V2 field IDs **and** single-select option IDs are unique **per board**: a hardcoded or cross-board ID fails *silently*, leaving the field empty rather than erroring. Board routing is decided by repo, with a milestone override taking precedence — resolve it from the tooling, never from a hardcoded id.

### Quality gates
- **Every fact gets ONE authoritative home.** A second appearance must use the weakest mechanism its consumer supports: **refer** (a pointer) → **link** (symlink, or an `@import` where the harness supports one) → **generate** (a marker-delimited block, byte-identical-gated) — and generate ONLY where the consumer physically cannot follow a reference. A hand-maintained copy is banned even with a "keep in lockstep" note, and so is a test asserting two hand-written copies agree.
- **A trailing pipe discards the exit status you care about.** Never conclude a suite, build, push or commit succeeded from a piped run. Run it unpiped to a file, capture `${PIPESTATUS[0]}`, or inspect the real verdict line.
- Pre-commit and pre-push run automatically; **never** `--no-verify`. Fix the failure instead.
- The coverage floor is a fixed **95%** — never lower a gate to pass, and never RAISE it above 95 either.
- **A prober being down is not the probed thing being down.** An alert derived from a probe must distinguish "the target failed" from "the check could not run". Emit an explicit unknown/stale state and alert on it separately; "cannot verify" is never "verified broken".
- **LLM-backed behaviour ships with an eval, not only tests.** A change to a prompt, model choice, routing, context or tool set, or a new LLM feature, adds or updates eval cases for that capability and shows the before/after score in the PR. Evals score our product output on our own cases; model selection still comes from public benchmarks.
- **Correlation over a handful of events is not a root cause — find the variable that CHANGED.** Before asserting cause from a small series, enumerate every candidate rather than the memorable one, check for a confound that makes the correlation near-tautological, and confirm n is what you think it is.
- **Never sync or mirror another repo's state captured during an incident.** Re-take it after recovery, or gate the sync on the source being healthy.
- **A checker must be validated against the failure mode it claims to detect** — including the **absent/empty** case, not only the wrong-value case. Test any drift/audit tool against a deliberately injected instance of each mode it claims to cover; one that only compares non-empty values silently certifies its own blind spot.
- **A registry/catalog CI guard rejecting your push is the guard working, not a bug to route around.** A red run almost always means "go add the entry," not "fight the check." If you are the one *writing* such a guard, derive membership from the authoritative source (a template, generator, or import closure) rather than hand-enumerating literal string occurrences.

- **Adding or promoting a CI/test gate is a budgeted decision, not a free win.** Before you add one, state four things in the PR: the **failure class** it catches, its **measured** runtime, whether it is **required / advisory / scheduled**, and the **change classes** that should run it. Measure before you claim — the critical path is often image scan, browser smoke or a vulnerability scanner rather than the test suite, so "tests are slow" is a conclusion to earn from job timings, not an assumption. Prefer a **contract/failure-mode test** over tests written only to move a coverage number: the coverage floor and the never-merge-red rule are not negotiable, but neither is satisfied by a gate whose failures nobody can attribute. Prefer focused, change-aware lanes for Docker/image/browser work where that does not drop a required context. If a gate is expected to be temporary, write its **retirement condition** down with it — an incident-driven rule with no exit condition never gets one. A hook reading outside its repo (sibling checkouts, a network-mounted `$HOME`) must bound reads by wall-clock time and report "could not verify" on timeout.
- **Update executable guidance in the same PR.** Change the owning interface, checks, and help together. Update a retained README only when its entry points change. Put agent rules in the loaded instructions. Teach the approved merge and deployment paths.

> Detail and rationale live in the rest of this repo's `AGENTS.md`. This CORE is the non-negotiable shared minimum.
<!-- AGENTS-CORE:END -->
