"""Characterization tests for DeveloperRole.execute() driving the real
multi-turn tool-calling loop (agent/agents/tool_calling_loop.py).

Superseded content note: this file used to test a single-shot
"generate one giant completion, then regex out FILE:/APPEND:/EDIT:/REPLACE:
blocks, then run a separate fix-and-rerun loop" flow. That flow is gone —
see docs/plans/tool-calling-migration-plan.md. DeveloperRole.execute() now
delegates entirely to run_agentic_task(), which is tested directly and more
thoroughly in tests/unit/test_tool_calling_loop.py. The tests here exist to
confirm DeveloperRole.execute() wires the loop's result into its own return
shape correctly (files_created, response, completion_summary, success).
"""
from unittest.mock import AsyncMock, Mock

import pytest

from agent.agents.developer_agent import DeveloperRole


class _FakeModelRouter:
    """Returns queued responses in order."""

    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.get_model = Mock(return_value=Mock())

    async def generate(self, prompt, model, messages=None, tools=None, tool_calls_out=None, **kwargs):
        if not self._responses:
            raise AssertionError("_FakeModelRouter ran out of queued responses")
        return self._responses.pop(0)


class _FakeToolExecutor:
    def __init__(self, shell_fn=None, file_read_map: dict[str, str] | None = None):
        self._shell_fn = shell_fn or (lambda cmd: "ok")
        self._file_read_map = dict(file_read_map or {})

    async def execute(self, name, input, on_phase=None):
        if name == "shell":
            return self._shell_fn(input["command"])
        if name == "file_read":
            return self._file_read_map.get(input["path"], "Error: file not found")
        if name == "file_write":
            self._file_read_map[input["path"]] = input["content"]
            return f"Successfully wrote {len(input['content'])} bytes to {input['path']}"
        if name == "file_edit":
            return "Successfully applied 1 edit(s)"
        return ""


def _tool_call_text(name: str, arguments: dict) -> str:
    import json
    return f'<tool_call>\n{json.dumps({"name": name, "arguments": arguments})}\n</tool_call>'


def _make_context(model_router, tool_executor, task="Implement the login feature"):
    return {"task": task, "model_router": model_router, "tool_executor": tool_executor}


class TestDeveloperRoleAgenticFlow:
    @pytest.mark.asyncio
    async def test_write_then_verify_then_done(self):
        router = _FakeModelRouter([
            _tool_call_text("file_write", {"path": "src/app.js", "content": "console.log('v1');"}),
            _tool_call_text("shell", {"command": "npm test"}),
            "## DONE\nFiles created: src/app.js\nSummary: implemented login",
        ])
        tool_executor = _FakeToolExecutor(shell_fn=lambda cmd: "PASS 3 tests, 0 failures")

        role = DeveloperRole()
        result = await role.execute(_make_context(router, tool_executor))

        assert result["success"] is True
        assert result["files_created"] == ["src/app.js"]
        assert result["completion_summary"] == "implemented login"
        assert "npm test" in "\n".join(result["shell_output"])

    @pytest.mark.asyncio
    async def test_cycling_detected_marks_failure(self):
        router = _FakeModelRouter([_tool_call_text("shell", {"command": "npm test"})] * 5)
        tool_executor = _FakeToolExecutor(shell_fn=lambda cmd: "FAILED: same error every time")

        role = DeveloperRole()
        result = await role.execute(_make_context(router, tool_executor))

        assert result["success"] is False
        assert "cycling" in result["response"].lower()

    @pytest.mark.asyncio
    async def test_no_tool_executor_returns_error(self):
        router = _FakeModelRouter(["irrelevant"])
        role = DeveloperRole()
        result = await role.execute({"task": "do something", "model_router": router})
        assert result["success"] is False
        assert "tool_executor" in result["error"]


class TestTesterRoleAgenticFlow:
    @pytest.mark.asyncio
    async def test_write_then_run_test_tool_then_done(self):
        from agent.agents.tester_agent import TesterRole

        router = _FakeModelRouter([
            _tool_call_text("file_write", {"path": "tests/test_add.py", "content": "def test_add(): assert 1+1==2"}),
            _tool_call_text("test", {"path": "tests/test_add.py"}),
            "## DONE\nFiles created: tests/test_add.py\nSummary: wrote and ran a passing test",
        ])

        class _FakeTesterToolExecutor(_FakeToolExecutor):
            async def execute(self, name, input, on_phase=None):
                if name == "test":
                    return "Tests passed:\n1 passed in 0.01s"
                return await super().execute(name, input, on_phase=on_phase)

        tool_executor = _FakeTesterToolExecutor()
        role = TesterRole()
        result = await role.execute({
            "task": "Write tests for add()",
            "code": "def add(a, b): return a + b",
            "language": "python",
            "model_router": router,
            "tool_executor": tool_executor,
        })

        assert result["success"] is True
        assert result["files_created"] == ["tests/test_add.py"]
        assert "1 passed" in result["test_output"]
