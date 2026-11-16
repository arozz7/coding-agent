from typing import Dict, Any
import re

from agent.agents.base_agent import AgentRole
from agent.agents.tool_calling_loop import run_agentic_task
from agent.agents.tool_schemas import DEVELOPER_TOOLS

# Screenshot is triggered only when the task explicitly requests a browser capture.
_SCREENSHOT_RE = re.compile(
    r'\b(take\s+a?\s*screenshot|capture\s+(?:a\s+)?screenshot|screenshot\s+of)\b',
    re.IGNORECASE,
)


class DeveloperRole(AgentRole):
    def __init__(self, file_system_tool=None, shell_tool=None, browser_tool=None):
        super().__init__(
            name="developer",
            description="Implements code based on specifications and requirements",
        )
        self.file_system_tool = file_system_tool
        self.shell_tool = shell_tool
        self.browser_tool = browser_tool

    def get_system_prompt(self) -> str:
        return """You are an expert coding assistant working inside an autonomous
agent harness. You accomplish coding tasks by calling tools one at a time —
reading files, running shell commands, editing code, and writing new files.
You will see the real result of each tool call before deciding what to do
next, so investigate before acting and never guess at a file's contents.

Guidelines:
- Call exactly ONE tool per turn. Wait for its result before calling another.
- Use file_read (or grep_code/find_files) to see a file's real, current
  content before editing it — never rewrite from memory.
- Prefer file_edit (surgical old_text/new_text replacement) over file_write
  for existing files. Use file_write only for new files or a near-total
  rewrite.
- When a shell command fails, read the error carefully, fix the source with
  file_edit, then re-run the same command to confirm — don't move on until
  it passes or you've made a genuine, different attempt.
- Do not repeat an identical tool call with identical arguments — if a
  read-only command already told you something, use that answer instead of
  re-running it.
- Be concise — no need to narrate what a tool call already makes visible.

When the task is fully done, respond with a plain text message (no tool
call) in exactly this format:
## DONE
Files created: <comma-separated list, or "none">
Summary: <one sentence>

Code quality rules (apply to all code you write):
- Function names: verb-noun pattern (fetch_user, calculate_total, is_valid_email)
- Early returns: guard at the top, never nest more than 2 levels deep
- Named constants: UPPER_CASE for magic numbers/strings (MAX_RETRIES = 3, not if count > 3)
- One responsibility per function; keep functions under 50 lines
- No comments that restate the code — only comment the WHY when non-obvious"""

    async def execute(self, context: Dict[str, Any]) -> Dict[str, Any]:
        task = context.get("task", "")
        architecture = context.get("architecture", "")
        model_router = context.get("model_router")
        tool_executor = context.get("tool_executor")
        on_phase = context.get("on_phase")

        if not model_router:
            return {"success": False, "error": "model_router not available"}

        enriched_context = context.get("enriched_context", "")
        # Order: architecture → enriched context (env, skills, history) → task
        # (dynamic) — lets any caching layer reuse the static prefix across calls.
        full_task = f"""{architecture if architecture else ''}{enriched_context}

## Current Task
{task}"""

        model = model_router.get_model("coding")
        if not model:
            return {"success": False, "error": "No coding model configured"}

        if not tool_executor:
            return {"success": False, "error": "tool_executor not available"}

        loop_result = await run_agentic_task(
            task=full_task,
            system_prompt=self.get_system_prompt(),
            model_router=model_router,
            model=model,
            tool_executor=tool_executor,
            tools_schema=DEVELOPER_TOOLS,
            on_phase=on_phase,
            logger=self.logger,
        )

        response = loop_result["transcript"]
        files_created = loop_result["files_touched"]
        shell_outputs = loop_result["shell_outputs"]
        final_message = loop_result["final_message"]

        if shell_outputs:
            combined = "\n\n".join(shell_outputs)
            response += f"\n\n**Shell Output:**\n```\n{combined}\n```"

        screenshot_path = None
        if tool_executor and _SCREENSHOT_RE.search(task):
            try:
                screenshot_path = await tool_executor.execute("screenshot", {})
                response += f"\n\nScreenshot captured: {screenshot_path}"
            except Exception as e:
                self.logger.error("screenshot_failed", error=str(e))

        # Extract structured DONE block from the model's final (non-tool-call)
        # message — provides a clean one-line summary for Discord / job store.
        completion_summary = ""
        done_match = re.search(
            r"##\s*DONE\s*\n(?:Files created:\s*(.+?)\n)?Summary:\s*(.+)",
            final_message,
            re.IGNORECASE | re.DOTALL,
        )
        if done_match:
            done_files_line = (done_match.group(1) or "").strip()
            completion_summary = (done_match.group(2) or "").strip().splitlines()[0]
            if done_files_line and done_files_line.lower() not in ("none", ""):
                for f in re.split(r",\s*", done_files_line):
                    f = f.strip()
                    if f and f not in files_created:
                        files_created.append(f)

        return {
            "success": loop_result["success"],
            "role": self.name,
            "response": response,
            "task": task,
            "files_created": files_created,
            "shell_output": shell_outputs,
            "screenshot": screenshot_path,
            "completion_summary": completion_summary,
            "turns_used": loop_result["turns_used"],
        }


class DeveloperAgent:
    def __init__(self, model_router, tools=None, file_system_tool=None, shell_tool=None, browser_tool=None):
        from agent.agents.base_agent import BaseAgent
        role = DeveloperRole(file_system_tool, shell_tool, browser_tool)
        self.base = BaseAgent(role, model_router, tools)

    async def run(self, task: str, context: Dict[str, Any] = None):
        if context is None:
            context = {}
        return await self.base.run(task, context)
