# Plan: API network exposure and authentication (proposed phase 71)

Status: **proposed, awaiting approval. No code written.**

## Problem

1. The API listens on all interfaces: `supervisor.py` (`--host 0.0.0.0`) and
   `api/main.py` (`uvicorn.run(host="0.0.0.0")`). Other devices on the network can reach it.
2. `AGENT_API_KEY` is optional and unset by default, so there is no authentication.
3. Even with the key set, only 8 routes check it (`/task`, `/task/start`, `/task/stream`,
   `/workspace`, `/workspace/project`, `/wiki/clean`, `/wiki/migrate`). Routes that change
   state without a check: `POST /models/active`, `/wake/{id}`, `/subagent/spawn`,
   `/subagent/spawn-batch`, `/restart`, `/environment/reprobe`, `/skills/fetch`,
   `/mcp/tools/{tool_name}`, `/screenshot`, `/index`, and `DELETE /sessions/{id}`,
   `/task/{job_id}`, `/projects/{name}`. The user manual says project deletion is protected; it is not.
4. The Discord bot client (`api/discord/client.py`) never sends `X-API-Key`, so turning the key
   on today would make every bot call to a protected route fail with 401.
5. `require_api_key` compares keys with `!=` (not constant-time) and has no tests.
6. Read-only `GET` routes are always open and can expose task output and configuration.

## Goal

Safe by default on one machine; deliberate, authenticated opt-in when run from another machine.

## Design (small, one decision each)

- **Host:** new env var `AGENT_API_HOST`, default `127.0.0.1`. Used by `supervisor.py` and
  `api/main.py`. One helper in `api/deps.py` returns the host; both callers use it.
- **Safety rule:** if the host is not a loopback address and `AGENT_API_KEY` is empty, the API
  refuses to start with a clear error. No silent exposure.
- **Auth:** apply `require_api_key` once, as a router-level dependency, to every router, with an
  explicit allowlist of public routes (`GET /health`, `/ready`). New routes are protected by default.
- **Reads:** when a key is set, `GET` routes that return task output or configuration also require it.
- **Comparison:** `secrets.compare_digest`.
- **Bot:** `api/discord/client.py` sends `X-API-Key` from `AGENT_API_KEY` when set.
- **Docs:** `.env.example`, README and user manual describe the host setting, the startup rule, and
  how to run from another machine.

## Phases and tasks (tests first)

### Phase A: tests that describe the behavior
- Default host is `127.0.0.1`; `AGENT_API_HOST=0.0.0.0` without a key raises at startup.
- With a key set: every non-public route returns 401 without it and succeeds with it
  (parametrize over `app.routes` so new routes are covered automatically).
- With no key and loopback host: routes work unauthenticated (current local behavior).
- Constant-time comparison is used; the Discord client attaches the header when the key is set.

### Phase B: implementation
1. Host helper and startup guard in `api/deps.py`; use it in `supervisor.py` and `api/main.py`.
2. Router-level dependency plus public-route allowlist.
3. `secrets.compare_digest` in `require_api_key`.
4. Bot client sends the key.

### Phase C: docs and log
- Update `.env.example`, `README.md`, `docs/user-manual.md`.
- `aiChangeLog/phase-71.md`; `/log-capability` entry.

## Verification
- `python -m pytest -m "not external"` and `ruff check` on changed files.
- Manual: start with defaults and confirm `netstat` shows `127.0.0.1:5005` only; start with
  `AGENT_API_HOST=0.0.0.0` and no key and confirm refusal; with a key, confirm 401 vs 200 and that
  the bot still works.

## Risks and open questions
- Existing scripts that call the API without a key will break when a key is set (intended).
- `/mcp/tools/{tool_name}` can invoke tools directly; confirm with the user whether it should stay
  exposed at all once remote access is enabled.
- Which GET routes count as public (proposal: `/health`, `/ready` only).
- Multi-file change: needs approval before any code is written.
