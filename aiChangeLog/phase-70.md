# Phase 70 — Multi-turn tool-calling loop, replacing single-shot markup parsing

Full design doc: `docs/plans/tool-calling-migration-plan.md`.
Trigger: `logs/api-20260823-225523.log` — a MODIFICATION-type continuation run
where the model entered visible, self-aware repetition loops during
single-shot generation (three ~24K–75K character degenerate "I'm repeating
myself" responses in one run, confirmed via
`TurboQuantLoader/logs/conversations.2026-08-24.jsonl`). Root cause verified
by comparing this agent's raw traffic against Pi Coding Agent's own traffic
in TQL's conversation log (same backend, same model): Pi runs a genuine
multi-turn tool-calling loop (message count grows by 2 every call, each turn
one short action); this agent asked the model to simulate an entire
multi-step task inside a single uninterrupted completion (up to 24576
`max_tokens`), with no mechanism to actually stop, see a result, and
continue.

## The fix

Replaced `developer_agent.py`'s "one giant completion → regex out
FILE:/APPEND:/EDIT:/REPLACE:/```shell blocks → separate fix-and-rerun loop"
flow with a real multi-turn tool-calling loop, matching Pi's own request
shape against the same backend:

- **`agent/agents/tool_schemas.py`** (new) — OpenAI-style JSON-Schema
  descriptions of the existing `ToolExecutor` tools (`shell`, `file_read`,
  `file_write`, `file_edit`, `find_files`, `grep_code`) — no new tool
  abstraction, just schemas for tools that already existed.
- **`agent/agents/tool_call_parsing.py`** (new) — `extract_tool_call()`
  parses the first `<tool_call>{...}</tool_call>` block TurboQuantLoader's
  prompt-injected convention produces; `looks_like_malformed_tool_call()`
  distinguishes "tried and got the JSON wrong" from "didn't call a tool this
  turn"; `build_tool_result_message()` builds the `role: "tool"` message
  TQL's `prepare_messages()` passes straight through to the chat template.
- **`agent/agents/tool_calling_loop.py`** (new) — `run_agentic_task()`: the
  loop itself. Each turn asks for exactly one tool call, executes it via the
  existing `ToolExecutor.execute()`, and appends the real result before the
  next turn — capped at `AGENTIC_LOOP_MAX_TURNS` (default 40) and
  `AGENTIC_LOOP_MAX_TOKENS_PER_TURN` (default 1536, down from the old
  24576-token single-shot budget) as independent backstops against a turn or
  a whole task running away. Includes a same-tool-same-arguments repetition
  guard (`AGENTIC_LOOP_CYCLE_ABORT_STREAK`, default 3), generalized from
  `fix_loop.py`'s file-set cycling detection to cover any tool. Also ports
  `fix_loop.py`'s proactive file-context-seeding heuristic (reading files
  referenced in the task's own error text before the first turn) so a weak
  local model isn't forced into pure self-directed `find_files`/`grep_code`
  discovery on fix/modification tasks — preserving the standing "smaller
  pinpointed instructions for local models" constraint from this
  conversation rather than silently dropping it.
- **`agent/agents/developer_agent.py`** — `execute()` now makes exactly one
  `run_agentic_task()` call instead of up to 4 sequential single-shot
  `generate()` calls (main/write-phase/force-run/fix-loop). System prompt
  rewritten to teach the tool-calling convention (tools are self-describing
  via their schemas) instead of FILE:/APPEND:/EDIT:/REPLACE: markup — the
  prompt is shorter as a result. `_run_shell_blocks` and the markup-scanning
  entry points are gone from this file; `output_blocks.py`'s parsers remain
  (still used by `tool_calling_loop.py`'s seed-context formatting and by
  `tester_agent.py`/`fix_loop.py`, which are unaffected by this phase).
- **`agent/agents/fix_loop.py`** — kept in the repo (not deleted, per this
  project's no-deletions convention) but no longer imported from the active
  path; module docstring updated to explain it's superseded and where each
  piece of its logic went.
- **`llm/ollama_client.py`** — `generate()`/`_do_generate()` gained a
  `tools: Optional[list[dict]] = None` param, forwarded as `payload["tools"]`
  when present. No structured response parsing added here — TurboQuantLoader
  embeds the tool call as a `<tool_call>` tag directly in `content` on this
  backend (confirmed via source read, see the plan doc §1b), so extraction
  happens one layer up via `tool_call_parsing.py`.
- **`llm/cloud_api_client.py`** — `generate()`/`_openai_generate()` gained
  `messages`, `tools`, and `tool_calls_out` params (mirrors the `usage_out`
  output-parameter pattern from phase-67) — hosted OpenAI-compatible
  providers return a genuine structured `tool_calls` array, extracted here
  when present. The empty-content guard was adjusted so a
  structured-tool-call-only response (empty `content`, populated
  `tool_calls`) isn't misread as the reasoning-budget-exhausted failure mode.
- **`llm/model_router.py`** — `generate()` gained `tools`/`tool_calls_out`
  params, threaded through both the `ollama`/`cloud` branches and the
  fallback chain.

## Verification

- `pytest tests/unit tests/integration -q` — 693 passed (was 693 pre-phase;
  net test count unchanged since obsolete markup-parsing tests were rewritten
  in place rather than added alongside dead coverage — see
  `tests/unit/test_tool_call_parsing.py`, `test_tool_calling_loop.py` (new),
  and the rewritten `test_developer_agent_fix_loop.py`/`test_agents.py`).
- **Live dry-run against the real local model** (Qwen3.8-27B-Q4_K_S via
  TurboQuantLoader): `DeveloperRole.execute()` given a real one-file Python
  bug (a swapped `-`/`+` in an `add()` function with a failing assertion).
  Converged in **5 turns** (shell → file_read → file_edit → shell → done),
  correctly fixed the bug, correct `completion_summary`, **991 total
  response characters** across all 5 turns — vs. the triggering log's three
  single-shot responses of 24,269 / 75,100 / 72,831 characters each. See
  `docs/plans/tool-calling-migration-plan.md` §7 for the full write-up,
  including a first attempt invalidated by a test-harness bug (workspace
  `ContextVar` not set) and one confirmed instance of a turn exhausting its
  `max_tokens_per_turn` budget on `<think>` reasoning alone — absorbed by
  `model_router`'s existing retry logic, not fatal, but confirms a risk the
  plan had flagged as theoretical.

## Follow-up (same day): tester_agent.py migration + PytestTool timeout

Triggered by `logs/api-20260824-122326.log` / `logs/bot-20260824-122333.log`
— a real run, reviewed right after this phase landed, that got stuck for
hours. Confirmed via the log that this had nothing to do with the
`developer_agent.py` changes above (the run never reached a `developer`-role
task) — two separate, pre-existing bugs, both now fixed:

1. **`tester_agent.py` still had the old single-shot architecture** (out of
   scope in the original plan pending log evidence — see the plan's §2
   decision #1 and §6 risk). Task 2 in that log hit the same 1500s hard
   timeout on one giant tester-role completion the developer-role fix was
   built to prevent. Migrated it the same way: `TesterRole.execute()` now
   calls `run_agentic_task()` with a new `TESTER_TOOLS` schema
   (`agent/agents/tool_schemas.py` — `DEVELOPER_TOOLS` plus a `test` tool
   wrapping `ToolExecutor`'s existing `test` entry). `tool_calling_loop.py`
   gained a generic `tool_results: list[dict]` field on its return (every
   tool call as `{"name", "arguments", "result"}`) so callers needing a
   specific tool's result (tester needs the last `test` call's output) don't
   require a new special-cased tracking list per tool, the way
   `files_touched`/`shell_outputs` are for developer's needs.
2. **`agent/tools/test_runner_tool.py::PytestTool._run_pytest()` had no
   subprocess timeout at all.** Task 3 in that log got stuck for hours: the
   model wrote a self-referential test file
   (`tests/test_existing_suite_capture.py`) whose fixture shells out to
   `run_tests.bat` → `python -m pytest tests -v` — since that generated file
   lives inside `tests/`, running it risks rediscovering and re-running
   itself. Nothing bounded that. Added `_DEFAULT_TIMEOUT_SECS = 300` passed
   to `subprocess.run(..., timeout=...)` — `subprocess.TimeoutExpired` is a
   plain `Exception`, already caught by `run()`'s existing handler, so this
   is a pure bound with no new failure path.

**Verification**: `pytest tests/unit tests/integration -q` — 696 passed (was
693; +3 new: `test_runner.py` timeout regression tests, tester agentic-flow
test in `test_developer_agent_fix_loop.py`).

## Follow-up (same day #2): AGENTIC_LOOP_MAX_TOKENS_PER_TURN was too small

Triggered by `logs/api-20260824-224426.log` — the next real run against a
multi-file project (objective: "continue from the before where it was
stuck") after the fixes above landed. Failed **5 of 7 tasks**
(`task_loop_complete`: `tasks_run: 7, files_created: 0`), all with the
identical error: `empty_content_with_reasoning` at `max_tokens=1536` — the
model's `<think>` trace alone consumed the entire per-turn budget with zero
room left for an answer or tool call, on every single one of the 3 retries
per task (deterministic given the reasoning length, not a transient fluke).
`reasoning_len` across 17 occurrences in that log ranged 5664–6866 chars
(~1400–1700 tokens), consistently over the 1536 default.

Root cause: TurboQuantLoader currently runs this model with
`reasoning_effort: xhigh` (a server-level `--chat-template-kwargs` spawn
argument — not overridable per-request via `enable_thinking=False`, since
TQL's `ChatCompletionRequest` schema has no such field). At that reasoning
effort, ordinary turns reliably produce a reasoning trace alone in the
1400–1700 token range.

**Fix**: `agent/agents/tool_calling_loop.py` — `MAX_TOKENS_PER_TURN` default
raised 1536 → 8192 (still env-configurable via
`AGENTIC_LOOP_MAX_TOKENS_PER_TURN`, still far below the old 24576-token
single-shot budget). `pytest tests/unit tests/integration -q` — 696 passed.

**Live re-verification found the fix is real but partial — the remaining
risk is on TurboQuantLoader's side, not fixable from here.** A worst-case
probe (the actual failing project's full 58KB `index.html` inlined in one
turn) still blew through 8192 (33,000 reasoning chars, still cut off), and
the two retries after that failed with `HTTP 500` — TQL's `llama-server`
backend had become unreachable, matching the `bad allocation` crash shape
reported earlier in this session. A trivial `"say ok"` probe confirmed this
model burns its entire budget on reasoning unconditionally, regardless of
task triviality, under TQL's current `reasoning_effort: xhigh` config (a
server-level spawn arg, not a per-request field this codebase controls). TQL
recovered on its own within a few minutes. No further token-budget increases
attempted — that only pushes the threshold outward and risks provoking the
backend crash more, not less. Full write-up and the resulting §6 risk entry
in `docs/plans/tool-calling-migration-plan.md`.

## Files

- `agent/agents/tool_schemas.py`, `tool_call_parsing.py`, `tool_calling_loop.py` (new)
- `agent/agents/developer_agent.py`, `tester_agent.py`
- `agent/agents/fix_loop.py` (docstring only — superseded, kept per no-deletions convention)
- `agent/tools/test_runner_tool.py`
- `llm/ollama_client.py`, `cloud_api_client.py`, `model_router.py`
- `tests/unit/test_tool_call_parsing.py`, `test_tool_calling_loop.py` (new)
- `tests/unit/test_developer_agent_fix_loop.py`, `test_agents.py`, `test_runner.py` (rewritten/extended)
- `docs/plans/tool-calling-migration-plan.md` (plan)
