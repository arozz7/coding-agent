# Local Coding Agent — Project Instructions

Repo-specific only. General standards (planning, SOLID/DRY/KISS, layering, logging,
file-size limits, changelog per phase, CI and push policy) live in `~/.claude/CLAUDE.md`.

## Overview

Autonomous coding agent (Python 3.11+, package `local-coding-agent`): multi-agent
orchestration, SDLC pipeline, MCP tools, RAG/wiki/episodic memory, Discord remote control.
Local models (LM Studio, TurboQuantLoader, Ollama) with OpenRouter as cloud fallback.
Details: `README.md`, `docs/capabilities.md`, `docs/agent-evolution.md`.

## Layout

| Path | Purpose |
|------|---------|
| `agent/` | Agents, orchestration, memory, subagents, security, tools |
| `api/` | FastAPI server (`api.main:app`) and Discord bot (`api.discord_bot`) |
| `llm/` | Model clients and `ModelRouter` (local → remote fallback chain) |
| `mcp/` | MCP tools and transports |
| `observability/` | Logging, metrics, cost tracking |
| `supervisor.py` | Starts and monitors API + bot |
| `config/` | `models.yaml`, `task_classifier.yaml`, `environment.yaml` |
| `aiChangeLog/` | One `phase-NN.md` per phase |

## Commands

```powershell
python -m pip install -e ".[dev]"
python -m pytest -m "not external"    # external = real network/LLM calls
python -m ruff check <changed .py files>
python supervisor.py                  # run API + bot
```

Black is configured (line length 100) but not enforced; don't mass-reformat unrelated files.

## Repo-specific rules

- `AGENTS.md` is injected into the product's own sub-agents for projects *they* build.
  It is not instructions for working on this repo; don't copy its rules here.
- `.env` is git-ignored: never commit, open or print it. `.env.example` is placeholders only.
- After adding a skill, agent, hook, or significant orchestration/model-routing change,
  run `/log-capability` (appends to `docs/agent-evolution.md`).
- `llm/model_router.py` exceeds the 600-line soft limit; split it via the refactoring protocol.
- `.github/workflows` run only on `main` and PRs; no workflow runs on feature-branch pushes.
