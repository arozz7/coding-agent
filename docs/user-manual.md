# User Manual: Local Coding Agent

A comprehensive guide to using the Local Coding Agent.

## Table of Contents

1. [Getting Started](#getting-started)
2. [Configuration](#configuration)
3. [Starting the Agent](#starting-the-agent)
4. [Discord Commands Reference](#discord-commands-reference)
5. [Task Types & Routing](#task-types--routing)
6. [Agent Chains](#agent-chains)
7. [Deep Research Mode](#deep-research-mode)
8. [Verifier / Critic Agent](#verifier--critic-agent)
9. [Goal-Driven Planning & Criterion-Driven Fix Loop](#goal-driven-planning--criterion-driven-fix-loop)
10. [Workspace & Project Scoping](#workspace--project-scoping)
    - [!wiki commands](#wiki-commands)
    - [Project Lifecycle Management](#project-lifecycle-management)
11. [Model Management](#model-management)
12. [Context Bridge](#context-bridge)
13. [Agent Wiki Memory](#agent-wiki-memory)
14. [Memory Architecture](#memory-architecture)
15. [Interactive Testing Tools](#interactive-testing-tools)
16. [REST API Reference](#rest-api-reference)
17. [Advanced File Operations](#advanced-file-operations)
18. [Security](#security)
19. [Troubleshooting](#troubleshooting)

---

## Getting Started

### System Requirements

- Python 3.11 or higher
- Windows 10/11, macOS, or Linux
- [LM Studio](https://lmstudio.ai) or Ollama (local inference), or an [OpenRouter](https://openrouter.ai) API key
- A Discord bot token (for remote control)

### Installation

```powershell
cd J:\Projects\coding-agent
python -m pip install -e .
```

### First-time Setup

1. **Copy `.env.example` to `.env`** and fill in your values (see [Configuration](#configuration)).
2. **Edit `config/models.yaml`** to list the models you have available.
3. **Start with the supervisor:**
   ```powershell
   python supervisor.py
   ```
4. **Verify** by sending `!ask say hello` in your Discord channel.

---

## Configuration

### Environment Variables (`.env`)

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DISCORD_BOT_TOKEN` | Yes | — | Your Discord bot token |
| `AGENT_API_URL` | No | `http://127.0.0.1:5005` | URL the bot uses to reach the API. Use `127.0.0.1` not `localhost` on Windows 11 (IPv6 resolution issue) |
| `LM_STUDIO_URL` | No | `http://127.0.0.1:1234` | LM Studio or Ollama endpoint |
| `WORKSPACE_PATH` | No | `./workspace` | Root directory for all agent file operations |
| `PROJECT_DIR` | No | _(none)_ | Active project subdirectory within `WORKSPACE_PATH`. When set, agents write to `WORKSPACE_PATH/PROJECT_DIR` and see it in context |
| `OPENROUTER_API_KEY` | No | — | Enables cloud model access via OpenRouter |
| `BRAVE_SEARCH_API_KEY` | No | — | Primary web search (2 000 free queries/month) |
| `EXTRA_PATH` | No | — | Comma-separated additional directories to add to the shell tool's PATH |
| `BOT_PYTHON` | No | `sys.executable` | Python interpreter for the bot subprocess (set when bot uses a different venv than the API) |
| `API_STARTUP_TIMEOUT` | No | `120` | Seconds supervisor waits for `/health` on startup |
| `RESTART_DELAY_SECS` | No | `3` | Seconds between stop and start during a supervisor restart |
| `MAX_FIX_ITERATIONS` | No | `50` | Maximum fix-loop iterations the developer agent will attempt before giving up on a build error |
| `BOT_STATUS_CHANNEL_ID` | No | — | Discord channel ID for model-switch alerts (e.g. when the agent falls back from local to remote). Leave unset to disable |
| `STALE_JOB_THRESHOLD_SECS` | No | `2700` | Seconds before the watchdog kills a stuck job (45 min default). The timer automatically resets on task progress updates. |
| `MAX_FIND_RESULTS` | No | `200` | Maximum results returned by `find_files` or `grep_code`. |
| `SKIP_PATH_PREFIXES` | No | `dist/,build/,node_modules/,.cache/` | Comma-separated path prefixes excluded from fix-loop file context reads. Add project-specific compiled output dirs here. |
| `AGENT_API_KEY` | No | _(none)_ | When set, callers must send `X-API-Key: <value>` on mutating endpoints (`POST /task`, `/task/start`, `/task/stream`, `/workspace/project`). Leave unset to disable auth (safe for local-only use). |
| `FIX_BUDGET` | No | `20` | Maximum criterion-fix tasks the orchestrator will inject for a single job before declaring it complete. Each failing criterion can consume at most 3 attempts before being abandoned. Raise this for very large codebases; lower it to fail fast. |

### Model Configuration (`config/models.yaml`)

```yaml
models:
  # Local model via LM Studio
  - name: qwen3.5-35b-a3b
    type: local
    provider: lmstudio             # lmstudio | ollama | llama_cpp
    endpoint: ${LM_STUDIO_URL:-http://127.0.0.1:1234}  # supports ${VAR:-default}
    context_window: 262144
    is_coding_optimized: true
    recommended_for: [coding, code_review, planning, research]
    rate_limit_rpm: 120

  # Remote model via OpenRouter
  - name: google/gemma-4-31b-it:free
    type: remote
    endpoint: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY   # reads key from .env
    context_window: 262144
    is_coding_optimized: true
    rate_limit_rpm: 60

defaults:
  coding_model: qwen3.5-35b-a3b      # used for all develop/plan/test tasks
  planning_model: google_gemma-4-31b-it
  fallback_model: openai/gpt-oss-120b:free

  # Local model runtime behaviour
  local_runtime:
    single_model_only: true          # unload other local models before loading a new one
    load_timeout_secs: 300           # how long to wait for a model to become loaded
    load_poll_interval_secs: 10      # polling cadence while waiting
    max_load_attempts: 2             # attempts before switching to remote fallback
```

**Key fields:**

| Field | Description |
|-------|-------------|
| `name` | Must exactly match the model ID in LM Studio / OpenRouter |
| `type` | `local` (LM Studio/Ollama) or `remote` (OpenRouter/OpenAI-compatible) |
| `provider` | Backend for local models: `lmstudio` (default), `ollama`, or `llama_cpp`. Controls whether the programmatic load/unload API is available |
| `endpoint` | API base URL; supports `${ENV_VAR:-default}` syntax |
| `context_window` | Token limit — used by the context bridge to decide when to hand over |
| `is_coding_optimized` | Marks model as preferred for coding tasks |
| `api_key_env` | Env var name that holds the API key (not the key itself) |
| `rate_limit_rpm` | Max requests per minute for this model |
| `enable_thinking` | Optional. Set to `false` to disable thinking mode globally for a model (e.g., for non-Qwen3 models that don't support it) |

---

## Starting the Agent

### Recommended: Supervisor

```powershell
python supervisor.py
```

The supervisor starts the API and bot in order, then watches them continuously:

| Condition | Action | Latency |
|-----------|--------|---------|
| API or bot process exits/crashes | Kill both, restart in order | ~2s |
| API alive but `/health` unresponsive (3 consecutive failures) | Kill and restart | ~90s |
| Bot crash loop (5 fast failures < 10s each) | Stop auto-restart, wait for `!restart` | immediate |
| Running job stuck for > 45 min | Force restart | ~5 min check |

Logs from both processes are saved to `logs/api-YYYYMMDD-HHMMSS.log` and `logs/bot-*.log`. Each restart opens a new file.

### Manual Start (development only)

```powershell
# Terminal 1 — API server
python -m uvicorn api.main:app --host 0.0.0.0 --port 5005 --log-level info

# Terminal 2 — Discord bot
python -m api.discord_bot
```

---

## Discord Commands Reference

All commands use the `!` prefix. The bot responds in the channel where the command was sent and remembers the last active channel across restarts.

### Task Submission

#### `!ask <task>`
Submit a task. The agent auto-classifies the type (develop, research, plan, etc.) and runs in the background. The bot posts live phase updates as the task progresses.

```
!ask implement a dark mode toggle for the settings page
!ask explain how the auth middleware works
!ask write unit tests for the user model
```

#### `!dev <task>`
Force the **develop** path — bypasses the LLM classifier entirely. Use this when the classifier misroutes an obvious coding/run/fix task.

```
!dev run npm install and fix any errors
!dev fix the TypeScript errors in src/index.ts
```

#### `!research <task>`
Force the **research** path — bypasses the LLM classifier. Runs the full iterative research flow (decompose → parallel search → gap analysis → synthesize). Use when the classifier routes a research task to chat or develop.

```
!research how does the context bridge work in orchestrator.py
!research compare Playwright vs Puppeteer for automated browser testing
!research latest breaking changes in Next.js 15
```

The Done message shows a one-line summary. Use `!result` to read the full report.

#### `!continue [job_id] [note]`
Resume the current active debugging session. Optionally attach a note to guide the next iteration. If the bot restarted, you can pass your `job_id` explicitly to recover state.

```
!continue
!continue the build is still failing on the test step
```

#### `!chains`
List all available agent chains (built-in + any defined in `agent-chain.yaml`).

```
!chains
```

Output example:
```
Available chains (!chain <name> <task>):
  plan-build-review — Plan, implement, and review — the standard development cycle
  full-review       — End-to-end pipeline — scout, plan, build, review
  scout-flow        — Triple-scout deep recon — explore, validate, verify
  plan-review-plan  — Iterative planning — plan, critique, then refine
  secure-build      — Plan, build, then run a security audit
  plan-build        — Plan then build — fast two-step without review
```

#### `!chain <name> <task>`
Run a named agent chain — sequences multiple agents, passing each step's output to the next.

```
!chain plan-build-review add OAuth2 login to the API
!chain full-review audit the entire Shadows-of-Eldoria codebase
!chain secure-build implement the user registration endpoint
```

---

### Job Monitoring

#### `!status [job_id]`
Shows the current job's phase, elapsed time, and job ID. If the bot restarted, passing `job_id` recovers the state.

#### `!tasks [job_id]`
Shows the full task plan with status for each subtask:

```
Task plan (3/4 done)
✅ 1. [develop] Read package.json
✅ 2. [develop] Run npm start to capture error
✅ 3. [develop] Fix TypeError in game.js
🔄 4. [develop] Verify fix with npm start
```

#### `!result [job_id]`
Returns the full response text from the most recent completed job.

#### `!files [job_id]`
Lists all files created or modified by the last task.

#### `!jobs [n]`
Lists the last N jobs (default 10) with status, type, and elapsed time.

#### `!cancel [job_id]`
Cancels the currently running job.

---

### File Access

#### `!show <path>`
Displays the contents of a workspace file. Short files are shown inline; longer files are sent as attachments.

```
!show src/game.js
!show package.json
```

---

### Session Management

#### `!session`
Shows the current session ID.

#### `!sessions`
Lists all saved sessions with message count and last-active date.

#### `!history`
Shows recent conversation history for the current session.

#### `!clear`
Clears the current session's conversation history.

---

### Workspace

#### `!workspace`
Shows the current workspace root path and active project directory.

#### `!project [name]`
Get or set the active project:

```
!project                         # show current project
!project Shadows-of-Eldoria      # set active project
!project clear                   # clear active project (return to workspace root)
```

Setting a project scopes all agent file operations to `WORKSPACE_PATH/<name>`. Agents see `Active project: <name>` in their context and write files there. The wiki is also scoped: all entries compiled during this project are tagged `project:<name>` and will not contaminate other projects' queries.

> **Always set a project before starting work.** Running tasks from the workspace root writes to the root wiki, which is shared across all projects. Use `!project clear` only when you intend to work at the workspace level.

---

### Model Management

#### `!models`
Lists all configured models with:
- Live LM Studio load state: 🟢 **loaded** (in VRAM) / ⚪ **not-loaded**
- Which model is currently active
- A **discovery section** showing models downloaded in LM Studio but not yet in `models.yaml`

```
Configured Models · active: qwen3.5-35b-a3b

**[active]** `qwen3.5-35b-a3b` — local · 262k ctx 🟢
       `google/gemma-4-31b-it:free` — remote · 262k ctx

Available in LM Studio (not configured)
  `llama-3.3-70b-instruct` ⚪
  `deepseek-r1-distill-qwen-14b` 🟢
```

#### `!model <name>`
Switch to a different model for all subsequent tasks in this session.

```
!model google/gemma-4-31b-it:free
```

#### `!model reset`
Revert to the default model from `config/models.yaml`.

---

### Operations

#### `!git <args>`
Run any git command in the workspace directory.

```
!git status
!git log --oneline -10
!git diff HEAD
```

#### `!skills [list]`
Lists all available agent skills (wiki-query, wiki-compile, handover, etc.).

#### `!restart` / `!reboot`
Signals the supervisor to restart both the API and the bot. The bot posts a "back online" message in the same channel after restart. If the supervisor is not running, you'll see a warning.

#### `!helpme`
Displays a command reference cheat sheet directly in Discord.

---

## Task Types & Routing

The agent auto-classifies every `!ask` task into one of these types:

| Type | When it fires | What happens |
|------|--------------|--------------|
| `develop` | Write, fix, run, build, debug, compile, npm, execute | `DeveloperAgent` — writes files, runs shell, anchor-and-patch fix loop |
| `research` | Investigate, find, explain, search for, how does | `ResearchAgent` — iterative: decomposes → parallel web search → gap analysis → synthesis |
| `mapper` | Map the project, generate architecture docs | `MapperAgent` — produces `ARCHITECTURE.md` + `STACK.md`; auto-runs as first step in develop/sdlc tasks |
| `plan` | Plan first, show me a plan, roadmap | `PlanAgent` — creates implementation plan without writing code |
| `sdlc` | Build me a complete app, end-to-end | Full SDLC pipeline: map → plan → build → test → debug → run → verify |
| `test` | Write tests, pytest, unit tests | `TesterAgent` — writes and runs test suites |
| `review` | Code review, quality check | `ReviewerAgent` — audits for bugs, style, correctness |
| `security` | Security audit, red-team, find vulnerabilities | `RedTeamAgent` — OWASP checklist, secrets scan, injection/auth review; severity-rated report |
| `documenter` | Write README, docs, changelog | `DocumenterAgent` — writes and updates project documentation |
| `architect` | System design, write an ADR | `ArchitectAgent` — high-level design decisions |
| `chat` | Everything else | `ChatAgent` — conversational Q&A (no file tools) |

**Plan-review-plan loop:** For `develop` and `sdlc` tasks with ≥ 3 steps, a `PlanReviewerAgent` automatically critiques the generated plan before execution — checking for wrong agent types, missing steps (e.g. no build step), and bad task ordering. The improved plan is used transparently.

**Pre-LLM keyword fast-path:** Common develop patterns (fix, run, npm, build, compile, debug) are classified immediately without an LLM call. Use `!dev` to force the develop path, or `!research` to force the research path, if auto-classification is wrong.

---

## Agent Chains

Agent chains sequence multiple agents into a named pipeline. Each step receives the previous step's output as `$INPUT` and the original user request as `$ORIGINAL`.

### Built-in chains

| Chain | Steps | Best for |
|-------|-------|----------|
| `plan-build-review` | planner → developer → reviewer | Standard feature implementation |
| `plan-build` | planner → developer | Quick implementation without review |
| `full-review` | scout → planner → developer → reviewer | First-time work on an unfamiliar codebase |
| `scout-flow` | scout × 3 | Deep codebase investigation with cross-checking |
| `plan-review-plan` | planner → plan-reviewer → planner | High-stakes planning — critique before building |
| `secure-build` | planner → developer → security | Any feature that touches auth, SQL, or external input |

### Running a chain

```
!chain plan-build-review add rate limiting to the API
!chain secure-build implement user password reset
!chain full-review why is the game crashing on startup
```

The Done message shows the output of the final step. `!result` returns the full multi-step trace.

### Custom chains

Add an `agent-chain.yaml` file to your workspace root:

```yaml
my-pipeline:
  description: "My custom pipeline"
  steps:
    - agent: research
      prompt: "Investigate the codebase for: $INPUT"
    - agent: develop
      prompt: "Based on this analysis, implement:\n\n$INPUT\n\nOriginal: $ORIGINAL"
    - agent: security
      prompt: "Security audit the implementation:\n\n$INPUT"
```

Then run it with `!chain my-pipeline <task>`. Use `!chains` to see all available chains including your custom ones.

---

## Deep Research Mode

The research agent uses a multi-round deep-research approach for web-facing tasks. Use `!research <task>` to force this path, or let the classifier route automatically.

### Flow

```
1. Decompose      LLM breaks the task into up to 8 focused sub-questions
                   (thinking disabled — structured output only)

2. Search         asyncio.gather runs web search + top-page deep-fetch
                   for each sub-question in parallel
                   (one failed search does not block the others)

3. Gap analysis   LLM reviews gathered content and identifies missing topics;
   × 4 rounds     up to 4 follow-up gap-fill passes, each running parallel searches

4. Coverage       3 coverage-check rounds verify all requested topics are present;
   checks         each failed check triggers a targeted follow-up search

5. Synthesize     Single LLM call over all gathered content produces a structured
                   report (Summary / Sources / Key Findings / Recommendations)

6. Verify         VerifierAgent scores coverage, depth, format, and actionability
                   (0–10). Score < 7 triggers a targeted fix round (max 2).
```

### Fast path

If the task references local files and contains no web-trigger keywords (`latest`, `news`, `released`, `search for`…), the agent skips decomposition and runs a single-pass synthesis directly.

Examples:
- **Deep research path:** `!research best practices for async Python error handling` → decomposes + up to 8 parallel web searches
- **Fast path:** `!research how does orchestrator.py handle the context bridge` → reads the file, single synthesis

### Capturing output to files

When the task includes phrases like "capture to file", "save to markdown", or "write a report", the research agent splits its synthesis into individual `.md` section files under `research-output/` inside the active project directory. Each section becomes a separate file (e.g. `research-output/01-overview.md`, `02-findings.md`, etc.).

```
!research compare FastAPI vs Django REST Framework for a new project, save to markdown
```

Files are listed in `!files` after the job completes and can be viewed with `!show research-output/01-overview.md`.

### Limits

| Parameter | Value |
|-----------|-------|
| Max sub-questions | 8 |
| Max follow-up gap passes | 4 |
| Coverage-check rounds | 3 |
| Total web content budget | 28 000 chars |
| Per search-result snippet | 1 200 chars |
| Per deep-fetched page | 1 500 chars |

### Viewing the full report

The Done message shows a one-line summary. The full structured report is always available via:
```
!result
```

---

## Verifier / Critic Agent

After every develop or research task (including each subtask in a multi-step job), a dedicated `VerifierAgent` reviews the output and scores it 0–10 against the original objective.

### Scoring rubrics

**Research rubric** — checks four dimensions:

| Dimension | What is checked |
|-----------|----------------|
| Coverage | Every topic named in the objective has a corresponding section or answer |
| Depth | Findings go beyond surface-level mentions; actionable detail is present |
| Format compliance | Required sections (Summary, Findings, Recommendations, etc.) are present |
| Actionability | A reader can act on the report without needing further research |

**Code rubric** — checks four dimensions:

| Dimension | What is checked |
|-----------|----------------|
| Requirement fulfilment | All features described in the task are implemented |
| Completeness | No obvious gaps, TODO stubs, or placeholder logic |
| Correctness | Code structure and logic appear sound |
| Test results | When pytest is available, it is run and results are checked |

### Pass / fail threshold

| Score | Action |
|-------|--------|
| ≥ 7 | Task passes; output is accepted and wiki-compile runs |
| < 7 | A targeted **fix round** is injected (max 2 rounds per task) |
| Stagnating | If scores are not improving across rounds, the loop exits early |

### Fix round behaviour

- **Code task**: a new developer task is injected listing the specific gaps identified.
- **Research task with output files**: targeted gap-fill research sub-tasks are injected, followed by a documenter task that extends the existing files (existing content is never truncated).
- **Research task without files**: a single combined research fix task covers all gaps.

The fix rounds are transparent — Discord shows them as additional task steps, and the final result reflects all rounds. You can always see what gaps triggered a fix in the job transcript (`!result`).

---

## Goal-Driven Planning & Criterion-Driven Fix Loop

For `develop` and `sdlc` task types the orchestrator uses a two-stage planning flow that replaces holistic score oscillation with measurable per-criterion progress.

### Pre-planning context enrichment

Before the planner generates tasks, the orchestrator builds a compact (~2 000 char) planning context and injects it into the planner prompt:

- **Tech-stack fingerprint** — scans the workspace root for `package.json`, `Cargo.toml`, `requirements.txt`, `pyproject.toml`, `go.mod`, `pom.xml`, `build.gradle`, `composer.json`, `Gemfile` and reports detected stacks
- **Workspace snapshot** — top-level directory names (ignoring `node_modules`, `.git`, etc.)
- **Top-2 episodic memories** — best-matching past tasks (score ≥ 7) from SQLite episodic memory
- **Known pitfalls** — relevant entries from the agent wiki

This gives the planner project-specific awareness on the first pass, resulting in more concrete task sequences without requiring an explicit recon step.

### Completion criteria

After generating the task list, the planner makes a second LLM call to produce 3–5 testable *completion criteria* for the job. Criteria prefer auto-checkable formats:

| Criterion format | How it is evaluated |
|-----------------|-------------------|
| `"command exits 0: npm test"` | Shell command run; checks exit code |
| `"file exists: src/app.js"` | `stat` check against workspace |
| `"file contains: README.md:# Usage"` | Substring search in file |
| Plain English (e.g. `"The score counter appears on screen"`) | LLM pass/fail call using task output |

Server-like commands (`npm start`, `flask run`, `uvicorn`, etc.) are detected and skipped automatically — they would block the loop indefinitely.

### Fix loop behaviour

Each round after the main task list completes:

1. All criteria are evaluated
2. If **all pass** → final verifier runs once for episodic memory recording → job complete
3. If the **fix budget** is exhausted (default 20, set `FIX_BUDGET` env var) → final verifier → job complete
4. If **all failing criteria have been attempted 3 times** and keep failing → final verifier → job complete
5. Otherwise → a single targeted fix task is injected for the **first unabandoned failing criterion**, with its exact failure detail included in the task description

This means each fix task has a clear, specific target rather than a vague "fix all issues" instruction.

### Backward compatibility

When criteria generation returns an empty list (research tasks, tasks where criteria generation fails gracefully, or when `task_type` is not `develop`/`sdlc`) the orchestrator falls back to the previous score-based verifier loop unchanged.

---

## Workspace & Project Scoping

### Workspace Root

All agent file operations happen inside `WORKSPACE_PATH`. The agent cannot read or write outside this boundary.

### Active Project

Set `PROJECT_DIR` in `.env` or use `!project <name>` to focus the agent on a subdirectory:

```
WORKSPACE_PATH=J:\Projects\agent-workspace
PROJECT_DIR=Shadows-of-Eldoria
```

Effect on agents:
- All file writes go to `WORKSPACE_PATH/Shadows-of-Eldoria/` — no `Shadows-of-Eldoria/Shadows-of-Eldoria/` nesting
- Every task prompt includes `Active project: Shadows-of-Eldoria`
- `!workspace` and `!project` reflect the current state

---

## Model Management

### Thinking Models (Qwen3, DeepSeek-R1)

Thinking models generate a `<think>...</think>` reasoning trace before responding. This is valuable for complex coding tasks but wasteful for classification (one-word answers).

The agent handles this automatically:
- **Classifier calls** always pass `enable_thinking=False` — no 10-30 min thinking trace for a one-word answer
- **All coding, planning, and review calls** use the model's default thinking setting (enabled)
- **Wiki synthesis** passes `enable_thinking=False` — structured output doesn't benefit from deep reasoning
- **Research decompose & gap-analysis calls** pass `enable_thinking=False` — both produce structured lists (numbered queries), not prose reasoning

You should not set `enable_thinking: false` in `models.yaml` — that would disable thinking globally for all tasks.

### Model Fallback

When a local model is `not-loaded` (pre-flight check via LM Studio `/api/v0/models`):

**LM Studio provider** (`provider: lmstudio`):
1. The agent calls `POST /api/v1/models/unload` for any other loaded local models (when `single_model_only: true`) to free VRAM
2. Calls `POST /api/v1/models/load` to trigger the load
3. Polls `check_model_state()` every `load_poll_interval_secs` until `"loaded"` or `load_timeout_secs` expires
4. If loaded: retries the original request immediately
5. After `max_load_attempts` failures: walks the **full fallback chain** (other local models first, then remote models in config order — only remotes with a valid API key are used)

**Other backends** (`provider: ollama` / `llama_cpp`):
- Falls back to blind 120s wait + retry (programmatic load API not available)

**Fallback chain ordering:** `[other locals...] → [remotes with API keys in config order]`

**Discord notification:** When the router switches to a fallback model:
- The Discord status message shows `⚠️ Model switch: <from> → <to>` inline during a running task
- A separate channel message is posted in the active job channel
- If `BOT_STATUS_CHANNEL_ID` is set, out-of-job switches are also posted to that channel

Timeout errors fail immediately without retry (repeating a 600s timed-out request is wasteful).

### Switching Models at Runtime

```
!model qwen3.5-35b-a3b       # switch to a specific model
!model reset                  # revert to models.yaml default
```

Or via the API:
```
POST /models/active   {"model": "qwen3.5-35b-a3b"}
```

---

## Context Bridge

The agent monitors its token budget before every task. When the conversation history approaches the model's `context_window`:

| Budget level | Action |
|-------------|--------|
| < 75% | Continue normally |
| 75–82% | Post a heads-up warning in Discord: "Context is getting full" |
| ≥ 82% | **Context Bridge**: generate a structured handover document, create a new session pre-seeded with it, continue the task transparently |

The bridge is silent — the task continues in the new session without interruption. Discord shows a one-line notice: `↩ Context limit reached — continuing in new session`.

You can always resume the previous session with `!session` and `!sessions`.

---

## Agent Wiki Memory

The agent maintains a persistent knowledge base in `.agent-wiki/` that accumulates learnings across tasks and sessions. **Each project subdirectory owns its own wiki** — entries are tagged with the active project so queries never surface stale context from other projects.

### Wiki layout

```
workspace/
├── .agent-wiki/               ← workspace-level wiki (cross-project knowledge)
│   ├── index.md               ← entry catalog (one row per entry)
│   ├── log.md                 ← compilation history
│   ├── tech-patterns/
│   ├── bugs/
│   ├── decisions/
│   ├── api-usage/
│   └── synthesis/
└── my-project/
    └── .agent-wiki/           ← project-scoped wiki (tagged project:my-project)
        └── ...
```

### How it works

1. **Pre-task (wiki-query):** Before each task the agent searches the wiki for relevant entries and injects them as context. Only entries scoped to the active project (or untagged workspace-level entries) are returned — entries from other projects are filtered out automatically.
2. **Post-task (wiki-compile):** After each subtask the LLM synthesises a concise wiki entry from the task + result. Task 2 in a multi-step job can see what Task 1 learned.
3. **Project tagging:** Every compiled entry is tagged `project:<name>` when a project is active, or left untagged for workspace-level knowledge (e.g. `scope="workspace"`).
4. **Deduplication:** The index is upserted — recompiling the same entry updates the existing row rather than appending a duplicate.

### Scope rules

| Situation | What the query returns |
|-----------|----------------------|
| Active project `my-project` | Entries tagged `project:my-project` + untagged entries |
| At workspace root (no project) | Untagged entries only |
| Entry has `project:other` tag | Never returned to a different project |

### `!wiki` commands

#### `!wiki` / `!wiki status`
Shows a summary of the active wiki: total entries, breakdown by category, breakdown by project, and the last compiled entry.

```
!wiki
```

Output example:
```
Wiki Status — workspace/my-project/.agent-wiki
Active project: my-project
Total entries: 14

By category:
  bugs         — 3
  decisions    — 4
  synthesis    — 7

By project:
  my-project   — 14 entries

Last compiled: compiled: [JWT Auth Pattern](…) (tech-patterns) — 2026-04-19T18:00:00Z
```

#### `!wiki query <terms>`
Searches the active wiki for entries matching any of the given terms. Respects the active project scope — results only include entries visible to the current project.

```
!wiki query auth jwt
!wiki query database migration
```

#### `!wiki clean`
Removes index rows that are out of scope for the current project. Entry *files* are preserved on disk — only the catalog row is stripped so nothing is permanently lost.

- **At workspace root:** removes all entries with any `project:` tag
- **In a project:** removes entries tagged for a different project

```
!wiki clean
```

Output:
```
Wiki clean complete — removed 7 out-of-scope entries, kept 3.
```

#### `!wiki migrate <project>`
Moves all entries tagged `project:<name>` from the **current wiki** (typically the workspace root wiki) into the named project's own `.agent-wiki/`. Useful for cleaning up the root wiki after work was accidentally done without setting a project first.

```
!wiki migrate Shadows-of-Eldoria
```

Output:
```
Migration complete — moved 12 entries to Shadows-of-Eldoria/.agent-wiki.
```

### Recommended first-time cleanup

If entries from an old project have accumulated in the workspace root wiki:

```
!wiki migrate <old-project-name>   ← move tagged entries to their project
!wiki clean                        ← remove any remaining stale tagged rows
!wiki status                       ← confirm the root wiki is clean
```

---

### Project Lifecycle Management

Projects accumulate Chroma vectors, SQLite sessions, job records, tasks, and wiki entries over time. The project delete commands let you purge all of this cleanly.

#### Dry-run preview

Before deleting, see exactly how much data would be removed:

```
!project delete Shadows-of-Eldoria
```

Output:
```
Preview — artifacts that would be removed for 'Shadows-of-Eldoria':
  Chroma chunks   : 142
  SQLite sessions : 7
  SQLite jobs     : 38
  Wiki entries    : 29
Run `!project delete Shadows-of-Eldoria confirm` to permanently remove all data.
```

#### Permanent delete

```
!project delete Shadows-of-Eldoria confirm
```

This removes:
- All ChromaDB vectors for the project (`project_id` filter)
- All SQLite sessions, their messages, and their tasks
- All SQLite jobs and job tasks for the project
- The entire `.agent-wiki/` directory under the project

> **Note:** The workspace files themselves (source code, assets) are **not** deleted — only agent-managed metadata is removed. The workspace directory remains intact.

#### API equivalent

```
GET  /projects/{name}/delete-preview   # dry-run artifact counts
DELETE /projects/{name}                # permanent delete (auth required if AGENT_API_KEY set)
```

---

## Memory Architecture

The agent uses three complementary memory layers that work together to inject relevant context before every task and persist learnings for future sessions.

### Agent Wiki Memory (persistent knowledge base)

Covered in detail in the [Agent Wiki Memory](#agent-wiki-memory) section. The wiki stores synthesised task learnings per project and is queried before every task (`wiki-query` pre-skill).

### Code-Graph Context (MemoryWiki)

For `developer`, `reviewer`, and `tester` tasks, the orchestrator builds a live dependency graph from the workspace Python files using Python's `ast` module. Before each task, the graph is queried with keywords extracted from the task description and matching nodes are injected as context.

**What is indexed:** every function definition, class definition, and import statement in `.py` files under the workspace.

**What the agent sees:**

```
## Code graph — 3 match(es) for ['session', 'memory', 'store']
- `agent/memory/session_memory.py:store_episodic` function  agent/memory/session_memory.py:361
- `agent/memory/session_memory.py:get_similar_tasks` function  agent/memory/session_memory.py:381
- `agent/memory/session_memory.py:SessionMemory` class  agent/memory/session_memory.py:12
```

This context is injected automatically — no configuration required. The graph is refreshed after each developer task that creates new files.

### Episodic Memory (cross-session task reuse)

When a task passes verification (verifier score ≥ 7), the result is stored in an `episodic_memory` SQLite table alongside its task description, score, and task type. Before each subsequent task, the orchestrator retrieves the top 3 most similar past results (keyword matching, score ≥ 7) and injects them as context.

**What the agent sees:**

```
## Episodic memory — similar past work (score ≥ 7)
- [develop, score 8/10] **Add rate limiting middleware to FastAPI app**
  Added SlowAPI middleware in api/main.py; registered limiter on /task/start and /task endpoints;
  tested with concurrent curl calls — all requests beyond limit returned 429.
```

This enables the agent to reuse proven patterns across sessions without re-discovering them.

### Write-path Quality Gate

Wiki-compile (the post-task knowledge extraction step) only runs when the task passes the verifier threshold (score ≥ 7). Tasks that fail verification are retried via fix rounds, and only the final passing result is compiled into the wiki. This prevents low-quality or incomplete outputs from polluting the knowledge base.

The gate is transparent — you will see `wiki_compile_skipped_low_quality` in the API log when a below-threshold output is filtered, and the fix-round result that replaces it will be compiled if it passes.

### Dynamic Content Budgets

All context injections (wiki context, RAG results, code-graph, episodic memory) are size-limited relative to the active model's `context_window`. The limits scale automatically:

- For a 32k-context model, each component gets a smaller slice
- For a 200k-context model, each component gets proportionally more space
- Hard caps (e.g. 20 000 chars for code-graph) prevent any single component from dominating

If you switch to a model with a different context window, the budgets adjust at the next task — no configuration change needed.

---

## Interactive Testing Tools

In addition to running shell commands non-interactively, the agent has two tools for
testing apps that require real interaction — CLI prompts and browser clicks.

### `interactive_shell` — Drive CLI apps via stdin/stdout

Use this when the app is a readline-based program (REPL, text adventure, setup wizard,
interactive installer) that blocks waiting for keyboard input.

**How it works:** The tool spawns the process with piped stdin/stdout, then follows a
script of `expect`/`send`/`wait` steps. Each `expect` waits (regex match, case-insensitive)
for a pattern in stdout before proceeding. After the script, stdin is closed and remaining
output is drained.

**Script step fields** (all optional, combine freely):

| Field | Type | Description |
|-------|------|-------------|
| `expect` | string | Regex to wait for in stdout before continuing |
| `send` | string | Text to write to stdin (newline appended automatically) |
| `wait` | float | Sleep N seconds — useful after a `send` that triggers async work |

**Example — test a Node.js text adventure:**

```python
result = await executor.execute("interactive_shell", {
    "command": "npm start",
    "script": [
        {"expect": "name",   "send": "Alice"},
        {"expect": "option", "send": "1"},
        {"expect": "option", "send": "3"},
    ],
    "timeout": 15,
})
# result["transcript"] shows interleaved stdout + [sent] markers
# result["returncode"] is the process exit code
```

**Return value:**

```json
{
  "success": true,
  "transcript": "Welcome! What is your name?\n[sent] 'Alice'\nHello Alice!\n...",
  "returncode": 0
}
```

**Platform notes:** Works on Windows, macOS, and Linux. Apps that require a real TTY
(ncurses, raw-terminal mode) won't behave correctly — use `browser_interact` for those
or wrap them in a web interface first.

---

### `browser_interact` — Drive web apps with Playwright

Use this to test or operate any web app by navigating, clicking, filling forms, reading
text, and taking screenshots — the same actions a human would perform in a browser.

**Requires:** `playwright` Python package and Chromium installed.
If not present: `pip install playwright && playwright install chromium`

**Action types:**

| Type | Required fields | Optional | Description |
|------|----------------|----------|-------------|
| `navigate` | `url` | — | Go to a URL |
| `click` | `selector` | — | Click a CSS selector |
| `fill` | `selector`, `value` | — | Type into an input |
| `press` | `key` | `selector` | Press a key (globally or on an element) |
| `screenshot` | — | `path` | Save a screenshot (auto-named if no path) |
| `text` | `selector` | — | Read and log the element's text content |
| `wait_for` | `selector` | `state` (`visible`) | Wait for an element to appear |
| `wait` | `ms` | — | Sleep N milliseconds |

**Example — log in and check the dashboard:**

```python
result = await executor.execute("browser_interact", {
    "url": "http://localhost:3000",
    "actions": [
        {"type": "fill",     "selector": "#username", "value": "admin"},
        {"type": "fill",     "selector": "#password", "value": "secret"},
        {"type": "click",    "selector": "button[type=submit]"},
        {"type": "wait_for", "selector": ".dashboard-header"},
        {"type": "text",     "selector": "h1"},
        {"type": "screenshot"},
    ],
    "timeout": 30,
})
# result["transcript"] is a human-readable log of every step
# result["screenshots"] lists saved screenshot paths
```

**Return value:**

```json
{
  "success": true,
  "transcript": "[navigate] http://localhost:3000\n[fill] #username = 'admin'\n...\n[screenshot] saved to screenshot_1713270000_5.png",
  "screenshots": ["screenshot_1713270000_5.png"]
}
```

**Platform notes:** Playwright's Chromium driver is fully cross-platform. The same
action scripts run unchanged on Windows, macOS, and Linux.

---

## REST API Reference

The API runs on port 5005 by default. All endpoints accept/return JSON.

### Core Task Endpoints

```
POST /task/start
  Body: {"task": "...", "session_id": "...", "force_task_type": "develop"}
  Returns: {"job_id": "...", "session_id": "..."}

GET /task/{job_id}
  Returns: {"job_id", "status", "phase", "summary", "created_at", ...}

GET /task/{job_id}/result
  Returns: {"response": "full agent output..."}

GET /task/{job_id}/tasks
  Returns: {"tasks": [{"sequence", "description", "status", "result"}...]}

DELETE /task/{job_id}
  Cancels the job.

GET /jobs?limit=50&offset=0
  Returns: {"jobs": [...]}
```

### Model Endpoints

```
GET /models
  Returns: {
    "active_model": "qwen3.5-35b-a3b",
    "models": [{"name", "type", "context_window", "state", "is_active"}, ...],
    "lm_studio_available": [{"id", "state"}, ...]   # downloaded but unconfigured
  }

POST /models/active
  Body: {"model": "model-name"}

GET /events/model-switches
  Returns and clears pending model-switch events (out-of-job switches).
  {"events": [{"from_model", "to_model", "reason", "timestamp"}, ...]}
  The Discord bot polls this every 30s to surface switches to BOT_STATUS_CHANNEL_ID.

GET /llm/health
  Returns detailed health: circuit breaker states, rate limiter, cost summary
```

### Workspace Endpoints

```
GET /workspace
  Returns: {"workspace_path": "...", "project_dir": "..."}

GET /workspace/file?path=relative/path
  Returns file contents as text.

POST /workspace/project
  Body: {"project": "project-name"}
  Sets PROJECT_DIR for the running process.
```

### Wiki Endpoints

```
GET /wiki/status
  Returns: {
    "total": 14,
    "by_category": {"synthesis": 7, "decisions": 4, "bugs": 3},
    "by_project": {"my-project": 14},
    "current_project": "my-project",
    "wiki_root": "/path/to/workspace/my-project/.agent-wiki",
    "last_entry": "compiled: [JWT Auth Pattern](…)"
  }

GET /wiki/query?terms=word1,word2
  Returns relevant wiki entries matching any term (project-scoped).
  {"result": "**From Agent Wiki:**\n\n### .agent-wiki/…"}

POST /wiki/clean   (auth required if AGENT_API_KEY set)
  Removes out-of-scope index rows from the active wiki.
  Returns: {"success": true, "removed": 7, "kept": 3}

POST /wiki/migrate   (auth required if AGENT_API_KEY set)
  Body: {"project": "Shadows-of-Eldoria"}
  Moves entries tagged for the named project to that project's own wiki.
  Returns: {"success": true, "project": "Shadows-of-Eldoria", "moved": 12}
```

### Health & Operations

```
GET /health
  Returns: {"status": "healthy", "agent_ready": bool, "active_jobs": int,
            "uptime_seconds": int, "timestamp": float}

GET /ready
  Returns 200 only when the orchestrator is fully initialised.

POST /restart
  Signals supervisor to restart both services.
  Returns: {"status": "restart_requested", "supervisor_running": bool}
```

---

## Advanced File Operations

### Surgical Edits (`EDIT:` format)

Instead of rewriting an entire file, the agent can make specific, surgical edits using the `EDIT:` block. This is the preferred method for bug fixes and small refactors.

**Format:**

```
EDIT: path/to/file.ext
<<<OLD
exact text to replace
===
new replacement text
>>>
```

**Features:**
- **Multi-hunk support**: Single response can contain multiple `EDIT:` blocks for different files or different parts of the same file.
- **Overlap Protection**: All edits are matched against the original file content simultaneously. If two edits would overlap or conflict, the entire operation is rejected to prevent file corruption.
- **Unified Diff**: The agent returns a standard unified diff of the changes, which is displayed in the job transcript for easy review.
- **Atomic Writes**: Each file is locked during the edit to prevent concurrent write races.

### Native Search Tools

The agent includes Python-native replacements for `find` and `grep` that work consistently across Windows, macOS, and Linux without requiring external shell utilities.

#### `find_files`

Uses `pathlib` globs to find files. Automatically skips noisy directories like `node_modules`, `.git`, and `dist`.

```json
// Tool execution example
{
  "pattern": "**/*.py",
  "path": "src"
}
```

#### `grep_code`

Performs a regex search across file contents. Skips binary files (images, PDFs, executables) and ignored directories.

```json
// Tool execution example
{
  "pattern": "def session_id",
  "case_sensitive": false
}
```

### Line Ending & BOM Preservation

The agent automatically detects the line endings (`CRLF` on Windows, `LF` on Unix) and the presence of a Byte Order Mark (`BOM`) in existing files. When writing updates (via `FILE:` or `EDIT:`), it restores the original format, ensuring compatibility with your existing VCS and IDE settings.

---

## Security

### API Authentication

When `AGENT_API_KEY` is set in `.env`, the four mutating REST endpoints require the key in the `X-API-Key` header:

```
POST /task
POST /task/start
POST /task/stream
POST /workspace/project
```

Example:
```
curl -X POST http://127.0.0.1:5005/task/start \
  -H "X-API-Key: your-secret-key" \
  -H "Content-Type: application/json" \
  -d '{"task": "run the tests"}'
```

Read-only endpoints (`GET /health`, `/models`, `/task/{id}`, etc.) are always unauthenticated. Leave `AGENT_API_KEY` unset (or empty) for local-only development.

### Prompt Injection Protection

All task input (from the API, Discord, or any client) passes through a sanitizer before reaching any LLM prompt:

1. **Control character stripping** — removes `\x00–\x1f` and Unicode private-use characters, caps input at 32 000 characters
2. **Injection pattern detection** — 12 regex patterns detect known jailbreak phrases ("ignore previous instructions", "you are now a different AI", `<system>` tags, `[INST] ignore`, etc.)

If a match is detected, the task is rejected immediately with an error message — no LLM call is made and no shell commands run.

### Workspace Path Containment

Shell commands run by the agent are checked against the workspace boundary. Any file-targeting command (`rm`, `del`, `copy`, `move`, `Remove-Item`, etc.) that references an **absolute path outside the workspace** is blocked:

```
# Blocked — targets a path outside the workspace
del C:\Users\<user>\Documents\important.txt

# Allowed — relative path, resolves inside workspace
del src/old-file.js
```

Output redirections (`echo foo > /outside/path`) are checked the same way. Recursive destructive operations (`rm -rf /`, `rd /s`, `Remove-Item -Recurse`) are blocked unconditionally regardless of path.

---

## Troubleshooting

### Windows Process-Tree termination

If a background process (like `npm start` or a local build server) times out, the shell tool and supervisor now use `taskkill /F /T` on Windows. This ensures that the entire child process tree is purged. If you find orphaned processes still running, check that `taskkill` is available in your system PATH.

### Bot says "supervisor.py is not running — restart not possible"

The `!restart` command writes a flag file that `supervisor.py` watches. If the supervisor is not running, the flag is ignored. Start the supervisor:
```powershell
python supervisor.py
```

### API returns 503 on `/task`

The orchestrator is still initialising (connecting to the LLM, indexing the workspace). Wait for the log line `agent_initialized` or check `GET /ready`. The supervisor's health probe will show `agent_ready=False` until then.

### Job stuck at "preparing" for a long time

The task classifier is waiting for the LLM. Possible causes:
- **Thinking model slow on a one-word answer** — should be fixed in phase-18 (`enable_thinking=False` on classifier calls). If still happening, check that your `ollama_client.py` is up to date.
- **Model not loaded in LM Studio** — open LM Studio and load the model. The supervisor will retry automatically.
- **asyncio event loop blocked** — the 30s health probe will detect this and restart the API automatically within 90s.

### "Model not ready" / HTTP 503 from LM Studio

The model was evicted from VRAM (TTL expiry or LM Studio restart). The agent now handles this automatically:

1. **Pre-flight check** detects `state='not-loaded'` before sending the request
2. Any other loaded models are unloaded (if `single_model_only: true`) to free VRAM
3. `POST /api/v1/models/load` is called to trigger the load
4. The agent polls every 10s until the model is loaded (up to 300s)
5. If the model loads: request proceeds immediately
6. If it times out after `max_load_attempts`: falls back to remote models and **posts a Discord alert**

You'll see `model_not_ready_loading` in the logs during the load attempt and `model_switch_fallback` if it falls through to remote.

To prevent eviction: increase LM Studio's model TTL (Settings → Runtime → Model TTL) or set it to 0.

### npm / node / git not found in shell commands

The shell tool auto-discovers tools at startup. Check the API log for:
```
tool_path_discovery  npm=C:\...\npm.CMD  node=...  git=...
```
If a tool shows `NOT FOUND`, add its directory to `EXTRA_PATH` in `.env`:
```dotenv
EXTRA_PATH=C:\custom\tools\bin,C:\another\dir
```

### localhost connection refused (Windows 11)

Windows 11 resolves `localhost` to `::1` (IPv6), but uvicorn binds to `0.0.0.0` (IPv4). Set:
```dotenv
AGENT_API_URL=http://127.0.0.1:5005
```

### UnicodeDecodeError on npm output

Fixed in phase-18 — `shell_tool.py` now uses `encoding='utf-8', errors='replace'`. Update your branch.

### Context Bridge fires too frequently

The bridge triggers at 82% of `context_window`. If it fires too often, increase the `context_window` value in `models.yaml` to match your actual model's limit, or use a model with a larger context window.

### Rate limit exceeded (cloud models)

The agent automatically falls back to your local model when a cloud provider returns 429. Logged as `using_local_fallback`. To reduce rate limiting, lower `rate_limit_rpm` in `models.yaml` or add more fallback models.

### npm dependencies missing ("Cannot find module …")

The developer agent now detects this automatically and runs `npm install` once before
retrying. If you see it recurring across multiple jobs, the workspace may not have a
`package.json` or the registry may be unreachable. Check with:

```
!dev npm install
```

### Interactive shell times out without matching the expected pattern

The `expect` field is a Python regex matched against **accumulated** stdout, case-insensitively. Common causes:
- The prompt uses a special regex character (e.g. `?`, `(`) — escape it or use a simpler pattern
- The app buffers output and never flushes — increase `timeout` or add a `{"wait": 1}` step before the expect
- The app exits before the pattern appears — check `result["transcript"]` for what was actually printed

### Web search returns no results

The search chain tries: **Brave → DuckDuckGo → Playwright Google → Google CSE**.

- **Brave key invalid or quota exhausted** — falls back to DuckDuckGo automatically.
- **DuckDuckGo blocked** — falls back to Playwright Google.
- **Google CSE 403** — Google deprecated full-web Programmable Search as of Jan 2026. Use Brave Search API instead.

### Viewing process logs

Supervisor writes child process output to `logs/`:
```powershell
Get-Content logs\api-20260415-120000.log -Wait   # tail the latest API log
Get-Content logs\bot-20260415-120005.log -Wait   # tail the latest bot log
```

---

*Last updated: 2026-05-09 — Phase 28: goal-driven planning architecture — planner generates testable completion criteria (auto-checkable file/command/substring checks + LLM fallback for behavioral criteria); criterion-driven fix loop targets one failing criterion per fix task with 3-strike per-criterion abandon and `FIX_BUDGET` cap; pre-planning context enrichment injects tech-stack fingerprint and top-2 episodic memories before task generation; score-based verifier loop retained as backward-compatible fallback when criteria are empty. Earlier: Phases 26–27: deep research mode, verifier/critic agent, project lifecycle management, memory architecture, orchestration package split.*
