from typing import Dict, Any

from agent.agents.base_agent import AgentRole
from agent.agents.tool_calling_loop import run_agentic_task
from agent.agents.tool_schemas import TESTER_TOOLS

_FRAMEWORK_HINT = {
    "python": "pytest",
    "javascript": "jest",
    "typescript": "jest",
    "java": "junit",
    "go": "testing",
    "rust": "#[test]",
}


class TesterRole(AgentRole):
    def __init__(self, file_system_tool=None, pytest_tool=None):
        super().__init__(
            name="tester",
            description="Generates comprehensive tests for code functionality",
        )
        self.file_system_tool = file_system_tool
        self.pytest_tool = pytest_tool

    def get_system_prompt(self) -> str:
        return """You are an expert test engineer working inside an autonomous
agent harness. You accomplish testing tasks by calling tools one at a time —
reading code, writing test files, and running the test suite. You will see
the real result of each tool call before deciding what to do next.

Guidelines:
- Call exactly ONE tool per turn. Wait for its result before calling another.
- Cover edge cases and boundary conditions, not just the happy path.
- Use proper assertions, fixtures, and mocks where needed.
- After writing a test file, run it with the `test` tool to confirm it
  actually passes before considering the task done.
- Be concise — no need to narrate what a tool call already makes visible.

When the task is fully done, respond with a plain text message (no tool
call) in exactly this format:
## DONE
Files created: <comma-separated list, or "none">
Summary: <one sentence>"""

    async def execute(self, context: Dict[str, Any]) -> Dict[str, Any]:
        task = context.get("task", "")
        code = context.get("code", "")
        language = context.get("language", "python")
        tool_executor = context.get("tool_executor")
        on_phase = context.get("on_phase")
        model_router = context.get("model_router")

        if not model_router:
            return {"success": False, "error": "model_router not available"}
        if not tool_executor:
            return {"success": False, "error": "tool_executor not available"}

        framework_hint = _FRAMEWORK_HINT.get(language, "pytest")
        enriched_context = context.get("enriched_context", "")
        full_task = f"""{enriched_context}

## Current Task
{task}

Code to test:
```{language}
{code}
```

Write comprehensive tests using {framework_hint}: unit tests for all
functions/methods, edge case coverage, proper assertions, and fixtures/mocks
where needed. Then run the tests to confirm they pass."""

        model = model_router.get_model("coding")
        if not model:
            return {"success": False, "error": "No coding model configured"}

        loop_result = await run_agentic_task(
            task=full_task,
            system_prompt=self.get_system_prompt(),
            model_router=model_router,
            model=model,
            tool_executor=tool_executor,
            tools_schema=TESTER_TOOLS,
            on_phase=on_phase,
            logger=self.logger,
        )

        test_output = None
        for tr in reversed(loop_result["tool_results"]):
            if tr["name"] == "test":
                test_output = tr["result"]
                break

        return {
            "success": loop_result["success"],
            "role": self.name,
            "response": loop_result["transcript"],
            "task": task,
            "language": language,
            "tests_generated": bool(loop_result["files_touched"]),
            "files_created": loop_result["files_touched"],
            "test_output": test_output,
            "turns_used": loop_result["turns_used"],
        }


class TesterAgent:
    def __init__(self, model_router, tools=None, file_system_tool=None, pytest_tool=None):
        from agent.agents.base_agent import BaseAgent
        role = TesterRole(file_system_tool, pytest_tool)
        self.base = BaseAgent(role, model_router, tools)

    async def run(self, task: str, context: Dict[str, Any] = None):
        if context is None:
            context = {}
        return await self.base.run(task, context)
