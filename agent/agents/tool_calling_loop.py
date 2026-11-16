"""Multi-turn tool-calling agentic loop.

Replaces the old single-shot "one giant completion, then regex out every
FILE:/APPEND:/EDIT:/REPLACE:/```shell block" flow that developer_agent.py and
fix_loop.py used to run. Each turn asks the model for exactly ONE action,
executes it, and feeds the real result back before asking for the next turn
— matching how Pi Coding Agent drives the same model/backend (confirmed via
TurboQuantLoader/logs/conversations.*.jsonl, see the plan doc). This gives
the model a genuine turn boundary instead of asking it to simulate an entire
multi-step task inside one uninterrupted generation, which is what the
observed repetition-loop failure mode traces back to.

See docs/plans/tool-calling-migration-plan.md for the full design.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Optional

import structlog

from agent.agents.tool_call_parsing import (
    build_tool_result_message,
    extract_tool_call,
    looks_like_malformed_tool_call,
)
from agent.agents.tool_schemas import DEVELOPER_TOOLS

MAX_TURNS = int(os.getenv("AGENTIC_LOOP_MAX_TURNS", "40"))
# 1536 (the original default) was too small in practice: TurboQuantLoader
# currently runs this model with reasoning_effort=xhigh (server-level
# --chat-template-kwargs, not something a per-request `enable_thinking=False`
# can override — confirmed absent from TQL's ChatCompletionRequest schema),
# which produces a <think> trace alone regularly in the 5664-6866 char
# (~1400-1700 token) range on ordinary turns (reading/analyzing an existing
# file). At 1536, every one of those turns — and therefore every retry,
# since the failure is deterministic given the same reasoning length, not
# transient — hit empty_content_with_reasoning and the task failed outright
# (see logs/api-20260824-224426.log: 5 of 7 tasks failed this way, 0 files
# created). Raised to give real headroom over the observed max plus room for
# the actual tool call after reasoning, while still far below the old
# 24576-token single-shot budget this replaced.
MAX_TOKENS_PER_TURN = int(os.getenv("AGENTIC_LOOP_MAX_TOKENS_PER_TURN", "8192"))

# Same-tool-same-arguments repetition guard — generalized from fix_loop.py's
# file-set cycling detection to cover any tool, not just shell-after-a-failure.
_CYCLE_ABORT_STREAK = int(os.getenv("AGENTIC_LOOP_CYCLE_ABORT_STREAK", "3"))

# Ported from fix_loop.py's proactive file-context heuristic: a MODIFICATION/
# fix task's description commonly embeds compiler/runtime error output
# referencing specific source files. Reading those up front saves the model
# several turns of find_files/grep_code discovery it would otherwise need —
# see docs/plans/tool-calling-migration-plan.md §4 ("file-context seeding is
# preserved, not dropped").
_ERROR_FILE_RE = re.compile(
    r'(?:^|[\s(\'"])(?:\.[\\/])?(?P<path>(?:src|lib|app|dist)[/\\][\w./\\-]+\.(?:ts|tsx|js|jsx|py|java|go|rs))',
    re.MULTILINE | re.IGNORECASE,
)
_SKIP_PATH_PREFIXES: tuple[str, ...] = tuple(
    p.strip() for p in os.getenv(
        "SKIP_PATH_PREFIXES", "dist/,build/,node_modules/,.cache/"
    ).split(",") if p.strip()
)
_MAX_SEED_FILE_CONTEXT = 4000
_MAX_SEED_FILE_PER_FILE = 3000
_MAX_SEED_FILES = 8


def _seed_relevant_paths(task: str) -> list[str]:
    paths: list[str] = []
    for m in _ERROR_FILE_RE.finditer(task):
        fp = m.group("path").replace("\\", "/")
        if not any(fp.startswith(p) for p in _SKIP_PATH_PREFIXES) and fp not in paths:
            paths.append(fp)
    return paths


async def _build_seed_context(task: str, tool_executor) -> str:
    """Read files referenced in *task*'s own text (e.g. pasted error output)
    and return a formatted block to prepend to the first turn, or "" if
    nothing was found / no tool_executor is available."""
    if not tool_executor:
        return ""
    paths = _seed_relevant_paths(task)
    if not paths:
        return ""
    from agent.agents.output_blocks import format_file_with_lines

    parts: list[str] = []
    total_chars = 0
    for fp in paths[:_MAX_SEED_FILES]:
        if total_chars >= _MAX_SEED_FILE_CONTEXT:
            break
        content = await tool_executor.execute("file_read", {"path": fp})
        if content.startswith("Error"):
            continue
        snippet = format_file_with_lines(content, fp, _MAX_SEED_FILE_PER_FILE)
        parts.append(snippet)
        total_chars += len(snippet)
    if not parts:
        return ""
    return "Files referenced in the task description (read automatically):\n\n" + "\n\n".join(parts)


def _tool_signature(tool_call: dict) -> str:
    return f"{tool_call.get('name')}:{tool_call.get('arguments')}"


async def run_agentic_task(
    *,
    task: str,
    system_prompt: str,
    model_router,
    model,
    tool_executor,
    tools_schema: Optional[list[dict]] = None,
    on_phase: Optional[Callable[[str], None]] = None,
    logger=None,
    max_turns: int = MAX_TURNS,
    max_tokens_per_turn: int = MAX_TOKENS_PER_TURN,
) -> dict[str, Any]:
    """Run *task* to completion via a real multi-turn tool-calling loop.

    Returns a dict: ``success``, ``transcript`` (all assistant turns joined),
    ``files_touched``, ``shell_outputs``, ``tool_results`` (every tool call
    made, as ``{"name", "arguments", "result"}`` dicts, in order — for tools
    beyond file_write/file_edit/shell that a caller needs to inspect, e.g.
    tester_agent.py's ``test`` tool), ``turns_used``, ``final_message``.
    """
    if tools_schema is None:
        tools_schema = DEVELOPER_TOOLS
    if logger is None:
        logger = structlog.get_logger().bind(component="tool_calling_loop")

    seed_context = await _build_seed_context(task, tool_executor)
    user_content = task if not seed_context else f"{task}\n\n{seed_context}"

    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    files_touched: list[str] = []
    shell_outputs: list[str] = []
    tool_results: list[dict] = []
    transcript_parts: list[str] = []

    prev_signature: Optional[str] = None
    repeat_streak = 0

    for turn in range(1, max_turns + 1):
        if on_phase:
            try:
                on_phase(f"agentic:turn:{turn}")
            except Exception:
                pass

        tool_calls_out: list = []
        response = await model_router.generate(
            "",
            model,
            messages=messages,
            tools=tools_schema,
            tool_calls_out=tool_calls_out,
            max_tokens=max_tokens_per_turn,
        )
        messages.append({"role": "assistant", "content": response})
        transcript_parts.append(response)

        tool_call = None
        if tool_calls_out:
            first = tool_calls_out[0]
            fn = first.get("function", first)
            name = fn.get("name")
            raw_args = fn.get("arguments")
            import json as _json
            if isinstance(raw_args, str):
                try:
                    raw_args = _json.loads(raw_args)
                except _json.JSONDecodeError:
                    raw_args = {}
            if name:
                tool_call = {"name": name, "arguments": raw_args or {}}
        if tool_call is None:
            tool_call = extract_tool_call(response)

        if tool_call is None:
            if looks_like_malformed_tool_call(response):
                messages.append({
                    "role": "user",
                    "content": (
                        "That tool call wasn't valid JSON — try again with exactly "
                        "one <tool_call>{...}</tool_call> block."
                    ),
                })
                continue
            # No tool call, not malformed — the model is done.
            logger.info("agentic_loop_complete", turns_used=turn)
            return {
                "success": True,
                "transcript": "\n\n".join(transcript_parts),
                "files_touched": files_touched,
                "shell_outputs": shell_outputs,
                "tool_results": tool_results,
                "turns_used": turn,
                "final_message": response,
            }

        signature = _tool_signature(tool_call)
        repeat_streak = repeat_streak + 1 if signature == prev_signature else 0
        prev_signature = signature

        if repeat_streak >= _CYCLE_ABORT_STREAK:
            logger.info(
                "agentic_loop_cycling_detected",
                turn=turn,
                tool=tool_call.get("name"),
                streak=repeat_streak,
            )
            transcript_parts.append(
                f"*(Loop aborted: repeated the identical {tool_call.get('name')} call "
                f"{repeat_streak + 1} times in a row — model is cycling)*"
            )
            return {
                "success": False,
                "transcript": "\n\n".join(transcript_parts),
                "files_touched": files_touched,
                "shell_outputs": shell_outputs,
                "tool_results": tool_results,
                "turns_used": turn,
                "final_message": response,
            }

        name = tool_call.get("name", "")
        arguments = tool_call.get("arguments") or {}
        if not isinstance(arguments, dict):
            arguments = {}

        try:
            result = await tool_executor.execute(name, arguments, on_phase=on_phase)
        except Exception as e:
            result = f"Error executing {name}: {e}"
        result = str(result)

        if name in ("file_write", "file_edit") and not result.startswith(("Error", "Edit failed")):
            path = arguments.get("path")
            if path and path not in files_touched:
                files_touched.append(path)
        if name == "shell":
            shell_outputs.append(f"$ {arguments.get('command', '')}\n{result}")
        tool_results.append({"name": name, "arguments": arguments, "result": result})

        logger.info("agentic_loop_tool_call", turn=turn, tool=name)
        messages.append(build_tool_result_message(tool_call, result))

    logger.info("agentic_loop_turn_budget_exceeded", max_turns=max_turns)
    return {
        "success": False,
        "transcript": "\n\n".join(transcript_parts),
        "files_touched": files_touched,
        "shell_outputs": shell_outputs,
        "tool_results": tool_results,
        "turns_used": max_turns,
        "final_message": transcript_parts[-1] if transcript_parts else "",
    }
