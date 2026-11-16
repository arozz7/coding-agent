"""Parsing helpers for the `<tool_call>{...}</tool_call>` text convention
TurboQuantLoader (and other Hermes/Qwen-template backends) inject via prompt
engineering when a `tools` request field is present — see
docs/plans/tool-calling-migration-plan.md §1b/§3.

This is a text convention, not a structured API field, on that backend: the
model's raw completion embeds the tag directly in `content`. Hosted providers
(OpenRouter/Anthropic/OpenAI) return a genuine structured `tool_calls` array
instead — see llm/cloud_api_client.py's `tool_calls_out` parameter — so this
module is only consulted as the fallback when no structured tool call was
returned.
"""
from __future__ import annotations

import json
import re
from typing import Optional

_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(?P<body>\{.*?\})\s*</tool_call>",
    re.DOTALL,
)

_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>", re.IGNORECASE)


def extract_tool_call(response: str) -> Optional[dict]:
    """Return the first well-formed tool call in *response*, or None.

    Only the first `<tool_call>...</tool_call>` block is used — the loop
    treats one tool call as one turn's worth of action, matching the
    single-action-per-turn pattern observed in Pi Coding Agent's own traffic
    against the same backend/model (see the plan's §1a evidence).
    """
    match = _TOOL_CALL_RE.search(response)
    if not match:
        return None
    try:
        data = json.loads(match.group("body"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "name" not in data:
        return None
    return {"name": data["name"], "arguments": data.get("arguments") or {}}


def looks_like_malformed_tool_call(response: str) -> bool:
    """True when the model attempted a tool call but the JSON didn't parse.

    Distinguishes "tried and got the JSON wrong" (worth a corrective nudge)
    from "didn't call a tool this turn" (treat as a final answer).
    """
    if not _TOOL_CALL_TAG_RE.search(response):
        return False
    return extract_tool_call(response) is None


def build_tool_result_message(tool_call: dict, result: str) -> dict:
    """Build the `tool`-role message to append after executing *tool_call*.

    TurboQuantLoader's `prepare_messages()` passes `role: "tool"` straight
    through to the underlying chat template untouched (confirmed by reading
    routes/openai.rs) — no `tool_call_id` round-tripping is required for this
    backend, and the loop's own message-list ordering disambiguates which
    result belongs to which call.
    """
    return {"role": "tool", "content": result}
