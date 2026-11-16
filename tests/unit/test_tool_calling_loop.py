from unittest.mock import Mock

import pytest

from agent.agents.tool_calling_loop import run_agentic_task


class _FakeModelRouter:
    """Returns queued responses in order; records every messages list it saw."""

    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.messages_seen: list[list[dict]] = []

    async def generate(self, prompt, model, messages=None, tools=None, tool_calls_out=None, max_tokens=None, **kwargs):
        self.messages_seen.append([dict(m) for m in (messages or [])])
        if not self._responses:
            raise AssertionError("_FakeModelRouter ran out of queued responses")
        return self._responses.pop(0)


class _FakeToolExecutor:
    def __init__(self, shell_fn=None, file_read_map: dict[str, str] | None = None):
        self._shell_fn = shell_fn or (lambda cmd: "ok")
        self._file_read_map = dict(file_read_map or {})
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, name, input, on_phase=None):
        self.calls.append((name, dict(input)))
        if name == "shell":
            return self._shell_fn(input["command"])
        if name == "file_read":
            return self._file_read_map.get(input["path"], "Error: file not found")
        if name == "file_write":
            return f"Successfully wrote {len(input.get('content', ''))} bytes to {input['path']}"
        if name == "file_edit":
            return "Successfully applied 1 edit(s)"
        return ""


def _tool_call_text(name: str, arguments: dict) -> str:
    import json
    return f'<tool_call>\n{json.dumps({"name": name, "arguments": arguments})}\n</tool_call>'


@pytest.mark.asyncio
async def test_final_answer_with_no_tool_call_ends_loop_successfully():
    router = _FakeModelRouter(["## DONE\nFiles created: none\nSummary: nothing to do"])
    executor = _FakeToolExecutor()

    result = await run_agentic_task(
        task="Just say hello", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    assert result["success"] is True
    assert result["turns_used"] == 1
    assert result["files_touched"] == []


@pytest.mark.asyncio
async def test_tool_call_then_final_answer():
    router = _FakeModelRouter([
        _tool_call_text("shell", {"command": "npm test"}),
        "## DONE\nFiles created: none\nSummary: tests pass",
    ])
    executor = _FakeToolExecutor(shell_fn=lambda cmd: "PASS 3 tests")

    result = await run_agentic_task(
        task="Run the tests", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    assert result["success"] is True
    assert result["turns_used"] == 2
    assert result["shell_outputs"] == ["$ npm test\nPASS 3 tests"]
    # Second call's message history includes the tool result from the first.
    assert router.messages_seen[1][-1] == {"role": "tool", "content": "PASS 3 tests"}


@pytest.mark.asyncio
async def test_file_write_tracked_in_files_touched():
    router = _FakeModelRouter([
        _tool_call_text("file_write", {"path": "src/app.py", "content": "print(1)"}),
        "## DONE\nFiles created: src/app.py\nSummary: wrote file",
    ])
    executor = _FakeToolExecutor()

    result = await run_agentic_task(
        task="Write a file", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    assert result["files_touched"] == ["src/app.py"]


@pytest.mark.asyncio
async def test_malformed_tool_call_gets_corrective_nudge_and_retries():
    router = _FakeModelRouter([
        '<tool_call>\n{"name": "shell", arguments: {}}\n</tool_call>',  # malformed
        _tool_call_text("shell", {"command": "npm test"}),
        "## DONE\nFiles created: none\nSummary: done",
    ])
    executor = _FakeToolExecutor(shell_fn=lambda cmd: "PASS")

    result = await run_agentic_task(
        task="Fix the bug", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    assert result["success"] is True
    assert result["turns_used"] == 3
    # A corrective user message was inserted after the malformed turn.
    corrective = [m for m in router.messages_seen[1] if m["role"] == "user"][-1]
    assert "valid JSON" in corrective["content"]


@pytest.mark.asyncio
async def test_cycling_detection_aborts_on_repeated_identical_call():
    router = _FakeModelRouter([_tool_call_text("shell", {"command": "npm test"})] * 5)
    executor = _FakeToolExecutor(shell_fn=lambda cmd: "FAILED again")

    result = await run_agentic_task(
        task="Fix the bug", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    assert result["success"] is False
    assert "cycling" in result["transcript"].lower()
    # Aborted well before exhausting all 5 queued responses.
    assert result["turns_used"] < 5


@pytest.mark.asyncio
async def test_turn_budget_exceeded():
    router = _FakeModelRouter([_tool_call_text("file_read", {"path": f"f{i}.py"}) for i in range(10)])
    executor = _FakeToolExecutor(file_read_map={f"f{i}.py": "content" for i in range(10)})

    result = await run_agentic_task(
        task="Explore forever", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(), max_turns=3,
    )

    assert result["success"] is False
    assert result["turns_used"] == 3


@pytest.mark.asyncio
async def test_seed_context_reads_files_referenced_in_task():
    router = _FakeModelRouter(["## DONE\nFiles created: none\nSummary: done"])
    executor = _FakeToolExecutor(file_read_map={"src/app.js": "console.log('v1');"})

    await run_agentic_task(
        task="Fix TypeError in src/app.js:5", system_prompt="sys", model_router=router,
        model=Mock(), tool_executor=executor, logger=Mock(),
    )

    seed_reads = [c for c in executor.calls if c[0] == "file_read"]
    assert seed_reads and seed_reads[0][1]["path"] == "src/app.js"
    first_user_msg = router.messages_seen[0][1]["content"]
    assert "src/app.js" in first_user_msg
    assert "console.log" in first_user_msg
