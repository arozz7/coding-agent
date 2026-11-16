# Tool-Calling Migration Plan — Replace Single-Shot Markup Parsing with a Real Multi-Turn Agentic Loop

**Date:** 2026-08-24
**Status:** Phases 1A/1B implemented and verified live against the real local
model 2026-08-24 (see §7 below). Phase 2's `max_tokens_per_turn` tuning
partially done (see §7 — one real risk from §6 was confirmed in practice).
Approved scope: structural fix only ("a proper fix is the only solution here
no bandaids" — the prompt-tweak + response-dedup mitigation that was also on
the table is explicitly rejected, not implemented as a partial/interim step).
**Scope:** `agent/agents/developer_agent.py`, `agent/agents/fix_loop.py` (both
replaced by a new shared loop), new `agent/agents/tool_calling_loop.py`, new
`agent/agents/tool_schemas.py`, `llm/model_router.py`, `llm/ollama_client.py`,
`llm/cloud_api_client.py`, `config/models.yaml` (per-role `max_tokens` for
single-action turns).
**Trigger:** `logs/api-20260823-225523.log` — a MODIFICATION-type continuation
run where the model entered visible, self-aware repetition loops during
single-shot generation (three ~24K–75K character degenerate "I'm repeating
myself" responses in one run, confirmed via
`TurboQuantLoader/logs/conversations.2026-08-24.jsonl`). This is a distinct
failure mode from the phase-69 planner/app_probe fix — it hits MODIFICATION
tasks too, not just CREATION, and phase-69 does not touch it.

---

## 1. Findings

### 1a. What actually differs between this agent and Pi Coding Agent (same model, same backend)

The user pushed back on an initial "it's the model" conclusion by pointing out
they use Pi Coding Agent against the *same local model* without this problem.
That claim was verified directly rather than assumed away, using
`TurboQuantLoader/logs/conversations.*.jsonl` — every request TQL serves is
logged with its full message array, so Pi's real traffic is visible
side-by-side with this agent's.

**Pi's requests** (e.g. `conversations.2026-08-20.jsonl`, `ts` 11:53:35Z
onward):
- Set a real OpenAI-style `tools` array — actual JSON-Schema function
  signatures for `read`, `bash`, `edit`, `write`, etc.
- Are genuinely multi-turn: message count grows by exactly 2 per call
  (23 → 25 → 27 → 29 → …) — one new `assistant` message (the model's single
  tool call) and one new `tool` message (the executed result) appended each
  round, then the *whole growing history* is resent.
- Each individual assistant turn is short: one `<tool_call>{"name":...,
  "arguments":...}</tool_call>` block, or a few sentences of prose when the
  model is done. Never a multi-thousand-character single completion.

**This agent's requests** (`developer_agent.py::execute()`,
`fix_loop.py::run_fix_loop()`): one `model_router.generate(prompt, model,
system_prompt=...)` call per step, with no `tools`, no growing `messages`
history — just a single user-role prompt describing the *entire* task, asking
the model to emit every file write, every shell command, and a `## DONE`
marker all in one completion (`max_tokens` up to 24576 for some roles). The
model is being asked to simulate an entire multi-step interaction inside one
uninterrupted generation, with no mechanism to actually stop, see a result,
and continue — which is consistent with the observed failure: the model's own
transcript shows it explicitly narrating awareness of this ("I realize I've
been stuck in a loop... I'm going to force-terminate this internal loop right
now") and being unable to actually stop, because nothing about the request
structure gives it a natural turn boundary.

### 1b. `tools` is not a structural stop mechanism on this backend — confirmed, not assumed

Before concluding "adopt `tools`" would fix this by itself, the actual
TurboQuantLoader source was read to check for a structural guarantee (e.g.
grammar-constrained decoding, an early-return the moment a tool call is
detected). Confirmed absent:

- `ChatCompletionRequest` (`src/server/types/openai.rs`) has no `stop`/
  `stop_sequence` field at all — ruled out as a backstop.
- `routes/openai.rs::prepare_messages()` — when `req.tools` is present, it
  injects a `<tools>...</tools>` system-prompt block plus format instructions
  for `<tool_call>{"name":...,"arguments":...}</tool_call>`. This is a
  **prompt-engineering convention** (the Hermes/Qwen tool-call format), not a
  grammar constraint on the sampler.
- The **streaming** path's `StreamParser` does watch the token stream for a
  completed `<tool_call>` and sets a `tool_called` flag / `finish_reason:
  "tool_calls"` — but the generation loop (`streaming_response()`) keeps
  consuming tokens through to the backend's own `GenerateEvent::Done`
  regardless; it never cancels generation early on `ToolCallReady`. The
  backend runs to its natural stop (EOS, `max_tokens`, or the model's own
  choice to end the turn) either way.
- The **non-streaming** path (`non_streaming_response()`) has no `<tool_call>`
  extraction into a structured field at all — it returns whatever raw text
  the model produced, `<tool_call>` tags and all, exactly like the streaming
  path's underlying text.

So `tools` support in TQL is functionally the same *category* of mechanism as
this agent's own FILE:/APPEND:/```shell markup — a text convention the model
is asked to follow, parsed after the fact. It buys a standardized,
better-trained-into-the-model format (Qwen/Hermes models see huge amounts of
`<tool_call>` training data specifically tied to "emit one, then stop and wait"
behavior — which is presumably *why* Pi's turns come back short) and a
schema-driven way to describe available actions, but **it does not by itself
bound how long a single generation can run.** The actual fix is structural on
*our* side: give the model one real turn per action, executed and answered
before the next generation starts — matching Pi's request shape — with `tools`
adopted as the wire format because it's the standardized, well-trained
convention, and a low per-turn `max_tokens` as the hard backstop against any
turn that still tries to ramble.

### 1c. Existing plumbing this plan can reuse

- `llm/ollama_client.py::generate()`/`_do_generate()` **already accept** a
  `messages: Optional[list[dict]]` parameter (added for a prior feature) and
  thread it straight into the request payload in place of building
  `[system, user]` from `prompt`/`system_prompt`. `llm/model_router.py`
  already passes `messages` through at every call site. **Nothing currently
  calls it with a non-`None` value** — this plan is the first real consumer.
- `agent/tools/tool_executor.py::ToolExecutor.execute(name: str, input: dict)
  -> str` already matches the exact shape a tool-calling loop needs — it's
  already the same "one action in, one string result out" interface Pi's own
  harness uses (`file_read`/`file_write`/`file_edit`/`shell`/`find_files`/
  `grep_code`/`screenshot` map directly onto Pi's `read`/`write`/`edit`/
  `bash` equivalents). No new tool abstraction is needed — only JSON-Schema
  descriptions of the existing tools, and a loop to drive them.
- `routes/openai.rs::prepare_messages()` passes `role: "tool"` straight
  through to the underlying chat template untouched (confirmed by reading the
  role-mapping match arm) — sending `{"role": "tool", "content": "<result
  text>"}` in the `messages` array is honored with no special handling
  required on our side beyond building the message correctly.
- **TQL has an active KV-cache prefix-reuse mechanism** (`src/kv_cache/
  prefix_cache.rs`, wired into the generation path at `src/model/
  llama_cpp.rs:236` — confirmed actively called via `grep`, not dead code)
  that computes the longest common prefix between the previous request's
  prompt tokens and the new one and skips re-decoding it. This matters
  because Phase 1B's loop resends the entire growing message history every
  turn (§4) — without this, a 40-turn loop would mean up to 40x the prefill
  cost of one big completion, likely turning "occasional runaway" into
  "consistently slower on every task," undercutting the original complaint.
  With it, each turn only prefills the new suffix (the previous turn's
  response plus the tool result just appended), so per-turn prefill cost
  stays roughly constant regardless of how long the conversation has grown.
  Caveat: this is a single in-process cache tied to one model context, and
  this deployment's own `config.toml` notes real usage is single-stream
  (`--parallel 1`, "only one slot is ever actually busy") — **concurrent
  tool-calling loops running against the same TQL instance for different
  sessions will evict each other's cached prefix**, degrading back to full
  reprocessing for whichever loop runs second. This agent runs sub-agents
  concurrently (`subagent_manager.py`). See §6 for the follow-up check this
  implies for Phase 2.

---

## 2. Design decisions

1. **Scope is `developer_agent.py` + `fix_loop.py` only, not every agent.**
   These are the two places doing "one giant completion, then regex out every
   block" for genuinely iterative, multi-step work (explore → write → run →
   fix). Single-shot utility agents (`planner_agent.py`, `plan_reviewer_agent`,
   `verifier_agent`, criteria writers) each produce one bounded text artifact
   from one call and were never implicated in the repetition-loop evidence —
   converting them to a tool-calling loop would be scope creep with no
   observed problem to fix. `tester_agent.py` has the same single-shot shape
   as `developer_agent.py` and is a plausible future candidate, but no log
   evidence in hand shows it hitting this failure mode — noted, not designed,
   per "don't design for hypothetical future requirements."

2. **Replace the control flow, don't wrap it.** `developer_agent.py::execute()`
   today makes up to 4 sequential single-shot calls (main → optional
   write-phase → optional force-run → fix_loop's own multi-round calls), each
   parsed independently. All of that collapses into **one** multi-turn
   tool-calling loop per task: explore, write, run, and fix all happen as
   tool calls within the same growing conversation, because the model can now
   actually see a shell command's output before deciding what to do next
   instead of guessing blind inside one completion. This is the biggest
   single piece of surgery in this plan — call this out explicitly to the
   user before starting Phase 1B.

3. **Language/framework-agnostic constraint still applies.** The tool set
   (`shell`, `file_read`, `file_write`, `file_edit`, `find_files`, `grep_code`)
   is already generic — no per-language special-casing needed here, unlike
   phase-69's planner work. This plan doesn't touch task decomposition at all.

4. **Backend-agnostic wire format.** `tools`/`<tool_call>` text-tag parsing is
   TQL's (and Ollama-served local models') convention. The hosted providers in
   `cloud_api_client.py` (OpenRouter, Anthropic, OpenAI-compatible) have
   *genuine* structured `tool_calls` in their responses — real API contracts,
   not prompt conventions. The loop must handle both: try structured
   `message.tool_calls` first (hosted providers), fall back to regex-extracting
   `<tool_call>{...}</tool_call>` from `content` (TQL/Ollama). One loop
   implementation, two response-parsing branches — not two loops.

5. **Small `max_tokens` per turn is not optional — it's the real backstop.**
   Even with a real multi-turn structure, nothing stops a given turn's
   generation from rambling if the model drifts (no grammar constraint, see
   §1b). Each turn in the new loop is defined as *one action* — reading a
   file, writing a file, running one command, or a short final summary — so
   `max_tokens` per turn should be small (proposed: 1024, configurable per
   role in `config/models.yaml`), not the 8192–24576 used for today's
   everything-in-one-completion calls. A turn that hits the cap without
   producing a parseable tool call or a `## DONE` gets treated as a failed
   turn (see §3, turn-budget handling) rather than silently accepted.

6. **Turn budget as a second, independent backstop.** Cap total turns per task
   (proposed: 40, configurable) so a model stuck in a "call the same read-only
   tool forever" pattern terminates the task with a clear
   `tool_loop_turn_budget_exceeded` log event instead of running for hours —
   this directly targets the other symptom already seen in the reviewed logs
   (130x/99x/80x repeated `type`/`dir` on the same files under the old
   architecture).

7. **The old FILE:/APPEND:/EDIT:/REPLACE:/```shell markup is not deleted.**
   `output_blocks.py`'s parsers become the implementation detail behind two of
   the new tool schemas (`file_write` already exists as a tool; a turn that
   emits a REPLACE:-style edit maps onto the existing `file_edit`/`file_write`
   tools' arguments) rather than a parallel, competing output convention.
   Nothing about this plan asks the model to use both formats at once —
   `get_system_prompt()` is rewritten to teach only the new tool-calling
   convention.

---

## 3. Phase 1A — Tool schemas, message-building, and response parsing (foundations)

**Goal:** the pieces the loop needs, independently testable, no behavior
change yet (nothing calls them from `developer_agent.py` until Phase 1B).

1. **New `agent/agents/tool_schemas.py`** — hand-written OpenAI-style JSON
   schemas for the subset of `ToolExecutor` tools relevant to development
   tasks: `shell`, `file_read`, `file_write`, `file_edit`, `find_files`,
   `grep_code`. Each schema: `{"type": "function", "function": {"name":...,
   "description":...,"parameters": {...JSON Schema...}}}` — mirror the shape
   already seen in Pi's own logged `tools` array (same field names:
   `read`→`file_read`, `bash`→`shell`, etc., renamed to match this repo's
   existing `ToolExecutor` tool names so no `ToolExecutor` changes are
   needed). `file_edit`'s schema takes the existing `edits: [{old_text,
   new_text}]` shape verbatim — no new edit format invented.

2. **`llm/ollama_client.py`** — `_do_generate()` payload gains `if tools:
   payload["tools"] = tools` (new optional param, default `None`, so every
   existing non-tool-calling caller is unaffected). No change to response
   parsing here — `<tool_call>` extraction from `content` happens one layer up
   (see item 4), because `_do_generate()` today returns a bare `str` and ~28
   call sites depend on that; changing its return shape is unnecessary since
   the tag is already embedded in the text it returns.

3. **`llm/cloud_api_client.py`** — `_openai_generate()` (and the
   `generate()`/`stream_generate()` dispatchers) gain the same `tools`
   pass-through, plus **do** extract `message.get("tool_calls")` when present
   (hosted providers return it structured) into a `tool_calls_out:
   Optional[list] = None` output parameter — same `usage_out` pattern already
   established in phase-67, for the same reason (no return-type change, ~2
   call sites, concurrency-safe).

4. **New `agent/agents/tool_call_parsing.py`** —
   `extract_tool_call(response: str) -> Optional[dict]`: regex for the first
   well-formed `<tool_call>{...}</tool_call>` block, JSON-parses the interior,
   returns `{"name": str, "arguments": dict}` or `None` if absent/malformed.
   `build_tool_result_message(tool_call: dict, result: str) -> dict`: returns
   `{"role": "tool", "content": result}` — confirmed sufficient by reading
   TQL's `prepare_messages()` role-passthrough (§1c); no `tool_call_id`
   round-tripping needed since TQL doesn't require it for its role-passthrough
   to work, and the loop-local turn history disambiguates ordering by
   position. Also `looks_like_malformed_tool_call(response: str) -> bool` (a
   response containing `<tool_call>` but failing to JSON-parse — distinguish
   "the model tried and got the JSON wrong" from "the model didn't call a
   tool this turn", since these need different recovery: a corrective nudge
   vs. treating the turn as a final answer).

**Tests to add:** `extract_tool_call()` on well-formed / malformed / absent
`<tool_call>` blocks (including the multi-tool-call-in-one-response case —
take the first, ignore the rest, matching Pi's own one-action-per-turn
convention); `_do_generate()`/`_openai_generate()` payload includes `tools`
only when passed; `tool_calls_out` populated from a mocked hosted-provider
response.

---

## 4. Phase 1B — The agentic loop itself

**Goal:** `agent/agents/tool_calling_loop.py` — a single reusable
`async def run_agentic_task(task, system_prompt, model_router, model,
tool_executor, tools_schema, on_phase=None, max_turns=40, max_tokens_per_turn=1024) -> dict`
returning `{"success", "transcript", "files_touched", "shell_outputs",
"turns_used", "final_message"}`.

Loop body, each iteration:

1. Call `model_router.generate(prompt="", model=model, messages=messages,
   tools=tools_schema, max_tokens=max_tokens_per_turn)` (system prompt already
   embedded as `messages[0]`, built once before the loop starts).
2. Append the raw response as `{"role": "assistant", "content": response}` to
   `messages`.
3. Try structured extraction first (`tool_calls_out`, hosted providers), else
   `extract_tool_call(response)` (TQL/Ollama text-tag path).
4. **No tool call found, response looks like a final answer** (contains
   `## DONE` or has no `<tool_call>` marker at all and isn't flagged
   malformed): loop ends successfully.
5. **Malformed `<tool_call>` JSON**: append a short corrective `{"role":
   "user", "content": "That tool call wasn't valid JSON — try again with
   exactly one <tool_call>{...}</tool_call> block."}` and continue (counts
   against `max_turns`, so this can't loop forever either).
6. **Valid tool call**: execute via `tool_executor.execute(name, arguments,
   on_phase=on_phase)`, append `build_tool_result_message(...)`, record the
   action (file path touched / shell command run) for the returned summary,
   continue.
7. Turn counter increments every iteration regardless of branch; hitting
   `max_turns` ends the loop with `success: False` and a clear
   `tool_loop_turn_budget_exceeded` log event (mirrors existing
   `fix_loop.py` cycling-abort logging conventions already in this codebase).

**`developer_agent.py::execute()` rewrite:** replaces the main call,
write-phase call, force-run call, and the `run_fix_loop(...)` invocation with
one `run_agentic_task(...)` call. `get_system_prompt()` is rewritten to
describe the tool-calling convention instead of FILE:/APPEND:/EDIT:/REPLACE:
markup (the tools themselves are self-describing via their JSON schemas, so
the prompt shrinks — a plus for a "smaller, pinpointed instructions" local
model per the standing language-agnostic-decomposition constraint from
phase-69). `_run_shell_blocks`, `_extract_file_writes`, etc. become dead code
in this file once the rewrite lands — removed, not deprecated-in-place, per
this repo's own "don't keep half-finished implementations" convention (the
underlying `output_blocks.py` regex helpers stay, since `tool_schemas.py`'s
`file_edit` tool still needs the `old_text`/`new_text` hunk shape they already
define — only the *markup-scanning* entry points tied to the old single-shot
flow go away).

**`fix_loop.py`:** deleted as a standalone module. Its role (iterate until
build/test commands stop failing) becomes a property of the shared loop
itself: shell tool calls that fail are visible to the model in the very next
turn's `tool` message, so it can decide to fix and re-run within the same
`run_agentic_task()` call — no separate fix-loop entry point is needed. The
existing cycling-detection logic (`_CYCLE_NUDGE_STREAK`/`_CYCLE_ABORT_STREAK`,
file-set-based) is **kept** but ported into the shared loop as a general
same-tool-same-arguments repetition guard (not fix-loop-specific) — it's
still the right defense against "keeps calling `shell` with the identical
command," now generalized to any tool, not just shell-after-a-failure.

**File-context seeding is preserved, not dropped.** `fix_loop.py` (read at
offset 200-254 during this plan's investigation) doesn't wait for the model to
discover which files are relevant — it proactively gathers likely files
(parsed from error text, common entry points, files touched in prior
iterations) and hands them to the model with line numbers *before* asking for
a fix. Naively deleting this in favor of pure self-directed `find_files`/
`grep_code` discovery would mean a weak local model now has to spend several
extra turns rediscovering what `fix_loop.py` already knew how to hand it
directly — more autonomous exploration, not less, on exactly the
MODIFICATION/fix task type that triggered this investigation, which directly
conflicts with the standing constraint from this conversation ("local models
need smaller pinpointed instructions to move quickly and hallucinate less").
The fix: port `fix_loop.py`'s existing file-selection heuristic
(error-text-referenced files ∪ common entry points ∪ prior-touched files,
capped at 8 files / `_MAX_FIX_FILE_CONTEXT` chars, numbered-line format) into
`tool_calling_loop.py` as a **seed step** — when the loop starts (or restarts
after a shell tool call fails), it pre-populates a `tool` message containing
those files' contents *before* the model's next turn, exactly mirroring what
`fix_loop.py`'s `fix_prompt` construction already does today, just delivered
as a proactive tool result instead of buried in a hand-built prompt string.
This keeps the "hand the weak model what it needs, don't make it go find it"
property while still living inside the new multi-turn structure.

**Tests to add:** `run_agentic_task()` with a mocked `model_router.generate`
returning a scripted sequence (tool call → tool call → final answer);
malformed-JSON recovery path; `max_turns` exhaustion; cycling-guard trigger on
repeated identical tool calls; `developer_agent.py` end-to-end with a mocked
loop result.

---

## 5. Phase 2 — Per-role `max_tokens` tuning + live validation

1. **`config/models.yaml`** — add a `max_tokens_per_turn` (or reuse
   `max_tokens` scoped to the `coding` role once the loop is the only caller
   using that role for iterative work) sized for one action, not one whole
   task. Needs empirical tuning against the real model — start at 1024,
   check whether that's enough for e.g. a `file_write` call with a
   moderately sized file argument (tool-call arguments count against the same
   budget as the rest of the turn).
2. **Live dry-run against the real local model** (same validation pattern used
   for phase-69 — a scratch script driving `run_agentic_task()` directly
   against a real `ModelRouter`), on both a CREATION task and a MODIFICATION
   task resembling the reviewed `api-20260823-225523.log` run's objective
   ("continue with development... needs corrections"), to confirm:
   - the model actually emits `<tool_call>` blocks in the TQL-served format
     without further prompt tuning beyond what `tools` injection already
     provides,
   - turns stay short (spot-check response lengths — should be nowhere near
     the 24K–75K character degenerate responses from the reviewed log),
   - a MODIFICATION task that hits a real build failure recovers within a
     handful of turns via the shell-tool-call → see-error → file_edit-tool-call
     → re-run-shell-tool-call pattern, without a separate fix-loop code path.
3. **Grep `logs/*.log` for the old `run_fix_loop`/`shell_block_leaked_content`
   event names** post-migration to confirm they no longer fire (they
   shouldn't exist anymore, since the code that logs them is deleted) — a
   quick regression sanity check, not new test coverage.

---

## 6. Risks / things to verify before starting

- **`reasoning_effort: xhigh` on TQL's current model config is a
  backend-side risk this codebase cannot fully mitigate from request shape
  alone (confirmed 2026-08-25, see §7).** This model reasons before
  answering unconditionally — even a maximally trivial request burns its
  entire token budget on `reasoning_content`. Reasoning length scales with
  prompt complexity, so no `max_tokens_per_turn` value is a structural
  guarantee, and large reasoning-heavy generations appear to risk crashing
  `llama-server` itself (`bad allocation`/`GGML_ASSERT`, TQL's watchdog
  auto-restarts it) rather than just failing the request. Closing this
  properly needs a TQL-side change — lower `reasoning_effort` for this
  model, or a separate lower-effort model entry for the tool-calling loop's
  role — not a coding-agent code change. Flagging here rather than chasing
  it with ever-larger token budgets on this side.
- **Concurrent tool-calling loops sharing one TQL instance may thrash the KV
  prefix cache** (see §1c) — this deployment's `config.toml` treats real
  usage as single-stream (`--parallel 1`), but this agent runs sub-agents
  concurrently. Two `run_agentic_task()` loops interleaving requests against
  the same model would each keep evicting the other's cached prefix, so
  every turn on both sides falls back to full prefill — measure this in
  Phase 2's live dry-run (run two loops concurrently, compare per-turn
  latency against a single loop running alone) before assuming the design's
  per-turn-cost assumption holds under this agent's normal concurrent-task
  workload. If it doesn't hold, options include serializing tool-calling
  loops per TQL instance, or raising `--parallel`/context slots on the TQL
  side — decide only after measuring, not preemptively.
- **Confirm TQL's Hermes/Qwen chat template actually renders `role: "tool"`
  sensibly for this specific model.** `prepare_messages()`'s role-passthrough
  was confirmed at the Rust layer, but the *rendered prompt text* the
  underlying llama.cpp chat template produces for a `tool` role message
  wasn't inspected — if the template mishandles it (e.g. silently drops
  content, or formats it in a way the model wasn't trained to expect), the
  loop would silently degrade. Check via a raw single-turn test: send a
  3-message array (`system` w/ tools, `assistant` w/ tool_call, `tool` w/
  result) and inspect the actual response for evidence the model saw the
  tool result, before wiring up the full loop.
- **`max_tokens_per_turn` may need to be higher than 1024 for `file_write`
  calls on larger files** — a tool-call argument embedding a whole file's
  content competes with the same per-turn budget. If this cuts off
  legitimate file-write turns, the mitigation is either a higher budget
  specifically when the loop detects a `file_write` call in progress, or
  keeping `file_write`'s argument as a *reference* (e.g. write in chunks via
  repeated smaller calls) — decide only after the Phase 2 dry-run shows
  whether this is actually a problem, not preemptively.
- **This is a large, breaking rewrite of `developer_agent.py`'s core flow and
  a full deletion of `fix_loop.py`.** Given the file-size and no-silent-large-
  refactor conventions this repo already follows (this project's own
  `CLAUDE.md` file-size protocol, reused for phase-69's task sizing), Phase 1B
  should land as its own reviewable change, separate from Phase 1A's
  foundations and Phase 2's tuning — do not bundle all three into one commit.
- ~~**`tester_agent.py` shares the same single-shot shape**... worth a
  follow-up plan if the same repetition symptom is ever observed there.~~
  **RESOLVED same day (2026-08-24)**: the very next real run
  (`logs/api-20260824-122326.log`) produced exactly that evidence — a
  tester-role task hit the same 1500s hard timeout on one giant completion.
  Migrated `tester_agent.py` to `run_agentic_task()` with a new
  `TESTER_TOOLS` schema; see `aiChangeLog/phase-70.md`'s "Follow-up" section.
  The same log also surfaced an unrelated real bug — `PytestTool` had no
  subprocess timeout at all, letting a self-referential generated test file
  hang for hours — fixed alongside.
- **Full regression risk**: `fix_loop.py`'s existing cycling-detection tests
  (`tests/unit/test_developer_agent_fix_loop.py`) and `developer_agent.py`'s
  existing tests (`tests/unit/test_agents.py`) will need a substantial rewrite
  alongside Phase 1B, not just new tests bolted on — the mocking surface
  changes from "mock one `generate()` return string" to "mock a sequence of
  `generate()` returns driving the loop."

---

## 7. Implementation notes and live verification (2026-08-24)

Phases 1A and 1B landed together (tool schemas, `<tool_call>` parsing,
`tools`/`messages`/`tool_calls_out` plumbing through `ollama_client.py`/
`cloud_api_client.py`/`model_router.py`, the `run_agentic_task()` loop, and
`developer_agent.py`'s rewrite) — see `aiChangeLog/phase-70.md` for the full
file list. `fix_loop.py` was kept in the repo per the no-deletions
convention, with its docstring updated to explain it's superseded.
`pytest tests/unit tests/integration -q` — **693 passed**.

**Live dry-run against the real local model** (Qwen3.8-27B-Q4_K_S via
TurboQuantLoader): `DeveloperRole.execute()` given a one-file Python bug (a
swapped operator in `add()` causing a failing assertion).

- First attempt used a test harness that didn't set
  `agent.workspace_context.set_workspace()` before invoking the loop —
  `ShellTool`/`FileSystemTool` read the workspace from a per-task
  `ContextVar`, not their constructor argument (by design — see
  `agent/workspace_context.py`'s docstring on why: taint-safety, so an
  HTTP-supplied path can never reach these tools directly). Tools silently
  operated against the repo's default `workspace/` directory, which had
  unrelated leftover files (screenshots, an unrelated script) from a prior
  real run. The model spent all 40 turns investigating those unrelated
  files — a test-harness bug, not a loop bug, but real signal nonetheless
  (see below).
- **Second attempt, harness fixed**: converged in **5 turns** — `shell`
  (run, fails) → `file_read` (see the bug) → `file_edit` (fix it) → `shell`
  (run, passes) → final `## DONE` message. Total response across all 5 turns:
  **991 characters** (vs. the triggering log's three single-shot responses
  of 24,269 / 75,100 / 72,831 characters each). `completion_summary`
  correctly described the fix. This is the direct before/after comparison
  the plan set out to produce.
- **One §6 risk was confirmed in practice, not just theorized**: during the
  first (harness-broken) attempt, one turn hit `empty_content_with_reasoning`
  — the model spent its entire 1536-token `max_tokens_per_turn` budget on
  `<think>` reasoning with zero room left for an actual answer/tool call
  (`finish_reason=length`, `reasoning_len=6293`). `model_router`'s existing
  retry logic (unchanged, pre-existing) retried and succeeded on the next
  attempt, so this was not fatal — but it confirms §6's flagged risk
  ("`max_tokens_per_turn` may need to be higher... for file_write calls on
  larger files") is real and can also happen on a hard turn that needs more
  reasoning, not just large file-write arguments. `AGENTIC_LOOP_MAX_TOKENS_PER_TURN`
  is an env-configurable constant in `tool_calling_loop.py` (default 1536) —
  raising it is a one-line config change, not a code change, if this recurs
  in practice. Left at the default for now since the retry path absorbed the
  one occurrence observed; revisit if it recurs more than occasionally.
- Not yet done: a live MODIFICATION-task dry-run resembling the original
  triggering log's exact objective ("continue with development... needs
  corrections") against a real multi-file project, and the concurrent-loop
  KV-cache-contention measurement flagged in §6. Both are reasonable
  follow-ups once this lands, not blockers for the fix itself.

**"Revisit if it recurs" — it recurred immediately, systematically (2026-08-25).**
The next real run against a multi-file project
(`logs/api-20260824-224426.log`, objective "continue from the before where
it was stuck") failed **5 of 7 tasks**, all with the identical error:
`empty_content_with_reasoning` at `max_tokens=1536`. This was not the rare,
retry-absorbed case from the dry-run — `reasoning_len` across 17 occurrences
in that one log ranged **5664–6866 chars (~1400–1700 tokens)**, consistently
above 1536, so **every one of the 3 retries per task failed identically**
(the failure is deterministic given the reasoning length, not transient) and
the task itself failed outright. `task_loop_complete` reported
`tasks_run: 7, files_created: 0` — a complete washout of the developer/tester
work in that run.

Root cause: TurboQuantLoader is currently running this model with
`reasoning_effort: xhigh` (visible in its `--chat-template-kwargs` spawn
args), a server-level chat-template setting — not something a per-request
`enable_thinking=False` can override (confirmed: no such field exists in
TQL's `ChatCompletionRequest` schema, see §1c). At that reasoning effort,
ordinary turns (reading/analyzing an existing file before deciding on one
edit) reliably produce a `<think>` trace alone in the observed 1400–1700
token range, which the original 1536 default couldn't accommodate at all,
let alone leave room for the actual tool call after it.

**Fix**: raised `AGENTIC_LOOP_MAX_TOKENS_PER_TURN` default 1536 → **8192** —
roughly 4x headroom over the observed max reasoning length, leaving several
thousand tokens for the actual answer, while remaining well under the old
24576-token single-shot budget this replaced (still a meaningful backstop;
still far smaller than what produced the original tens-of-thousands-of-
character degenerate responses, since each turn's job is still just one
action, not simulating an entire task). `pytest tests/unit tests/integration -q`
— 696 passed (no test depended on the literal 1536 value).

**Live re-verification (2026-08-25) found the fix is real but partial, and
surfaced a more serious, separate finding.** Sent one turn's worth of prompt
containing the actual failing project's full 58KB `index.html` inlined
(deliberately worst-case — bigger than what `tool_calling_loop.py`'s own
seed-context cap, `_MAX_SEED_FILE_CONTEXT = 4000` chars, would ever inline in
practice) with `max_tokens=8192`:

- Reasoning alone reached **33,000 characters (~8,250 tokens)** — still cut
  off mid-thought, still zero room for an answer. Reasoning length scales
  with prompt complexity/size under this model's current `reasoning_effort:
  xhigh` config; it is not a fixed ~1500-token cost, so **no fixed
  `max_tokens_per_turn` value can be guaranteed sufficient** for an
  arbitrarily large/hard turn. The 8192 raise is a real improvement for the
  failure pattern actually observed in the triggering log (max 6866
  reasoning chars there) but is not a structural guarantee.
- Both retries after that first failure came back `HTTP 500: upstream
  request failed... http://127.0.0.1:7433` — TurboQuantLoader's underlying
  `llama-server` process had become unreachable. A direct trivial probe
  (`"say ok"`, `max_tokens=16`) during the outage returned `503 model
  switching in progress`; TQL recovered on its own within a few minutes
  (confirmed via a follow-up probe once `choices[0].message.content` came
  back). This is the same failure shape as the `bad allocation` /
  `GGML_ASSERT` `llama-server` crash reported earlier in this conversation
  (see the crash-log review two turns prior) — strong circumstantial
  evidence that a large enough reasoning-heavy generation can crash the
  backend process itself, not just fail the request. Confirmed separately:
  even a maximally trivial request (`"say ok"`, `max_tokens=16`) against
  this model still burns its *entire* budget on `reasoning_content` with
  empty `content` — `reasoning_effort: xhigh` makes this model reason before
  answering unconditionally, regardless of task triviality.

**This is a TurboQuantLoader/backend-configuration issue, not something
fixable from coding-agent's request shape.** `reasoning_effort` is set via
TQL's server-level `--chat-template-kwargs` at process spawn time (see
`config.toml`), not a per-request field this codebase controls. Raising
`AGENTIC_LOOP_MAX_TOKENS_PER_TURN` further would only push the failure
threshold outward, not eliminate it, and larger budgets risk provoking the
same backend crash more often, not less. Left at 8192 (real improvement,
correctly scoped to what this codebase can control) — the remaining risk is
flagged in §6 as requiring a TQL-side change (lower `reasoning_effort` for
this model, or a separate lower-effort model entry for latency/reliability-
sensitive roles like the tool-calling loop) to close fully.
