"""
Tool Executor - Formal interface for tool execution.

Implements the pattern from Anthropic's Managed Agents:
execute(name, input) → string

This decouples the brain from the hands, making tools replaceable
and enabling crash recovery.

Use `await executor.execute(name, input)` from async contexts.
The method is a coroutine and handles both sync and async tools.

EventEmittingExecutor wraps ToolExecutor to persist tool_call/tool_result
events to SessionMemory for observability and crash recovery.
"""
import asyncio
import inspect
import re
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse
import structlog

from agent.tools.environment_guard import find_environment_modification, is_script_path

logger = structlog.get_logger()

_SHELL_MAX_LINES = 500
_SHELL_MAX_BYTES = 20_000

# Matches a leading "cd <name> && " or "cd <name>; " in a shell command.
_CD_PREFIX_RE = re.compile(r'^cd\s+(\S+)\s*(?:&&|;)\s*', re.IGNORECASE)


def _strip_redundant_cd(command: str, workspace_name: str) -> str:
    """Strip 'cd <workspace_name> &&' prefix when the workspace is already that directory.

    The agent often emits 'cd my-project && npm run build' even when the shell
    tool's cwd is already set to 'my-project/'. Stripping the redundant cd
    prevents the command from navigating one level too deep into a double-nested
    directory.  Only strips when the cd target literally equals the workspace
    root's last component so legitimate cd-into-subdirectory commands are preserved.
    """
    m = _CD_PREFIX_RE.match(command)
    if m and m.group(1).strip('/\\') == workspace_name:
        return command[m.end():].strip()
    return command


def _cap_shell_output(text: str) -> str:
    """Truncate shell output to _SHELL_MAX_LINES / _SHELL_MAX_BYTES, whichever is hit first."""
    if not text:
        return text
    lines = text.splitlines()
    if len(lines) > _SHELL_MAX_LINES:
        kept = "\n".join(lines[:_SHELL_MAX_LINES])
        return kept + f"\n… ({len(lines) - _SHELL_MAX_LINES} more lines truncated)"
    if len(text.encode()) > _SHELL_MAX_BYTES:
        truncated = text.encode()[:_SHELL_MAX_BYTES].decode(errors="replace")
        return truncated + f"\n… (output truncated at {_SHELL_MAX_BYTES} bytes)"
    return text


class ToolExecutor:
    """Formal tool execution interface.

    Usage:
        executor = ToolExecutor(workspace_path, code_analyzer, pytest_tool)

        # Execute a tool by name
        result = await executor.execute("shell", {"command": "npm run build"})
        result = await executor.execute("file_read", {"path": "src/main.py"})
        result = await executor.execute("analyze", {"path": "src/main.py"})
        result = await executor.execute("test", {"path": "tests/"})
    """

    def __init__(self, workspace_path: str, code_analyzer=None, pytest_tool=None):
        self.workspace_path = workspace_path
        self.tools: Dict[str, Callable] = {}
        self.logger = logger.bind(component="tool_executor")
        self._register_builtin_tools(code_analyzer, pytest_tool)

    def _register_builtin_tools(self, code_analyzer=None, pytest_tool=None) -> None:
        """Register built-in tools."""
        from agent.tools.shell_tool import ShellTool
        from agent.tools.file_system_tool import FileSystemTool
        from agent.tools.edit_tool import EditTool
        from agent.tools.search_tool import SearchTool
        from agent.tools.browser_tool import BrowserTool
        from agent.tools.web_tool import WebTool
        from agent.tools.document_tool import DocumentTool
        from agent.tools.interactive_shell_tool import InteractiveShellTool

        self.shell_tool = ShellTool(self.workspace_path)
        self.fs_tool = FileSystemTool(self.workspace_path)
        self.edit_tool = EditTool(self.workspace_path)
        self.search_tool = SearchTool(self.workspace_path)
        self.browser_tool = BrowserTool(self.workspace_path)
        self.web_tool = WebTool()
        self.document_tool = DocumentTool()
        self.interactive_shell_tool = InteractiveShellTool(self.workspace_path)
        self.code_analyzer = code_analyzer
        self.pytest_tool = pytest_tool

        # File system
        self.tools["shell"] = self._run_shell
        self.tools["file_read"] = self._read_file
        self.tools["file_write"] = self._write_file
        self.tools["file_edit"] = self._apply_file_edit     # multi-hunk surgical edit
        self.tools["file_list"] = self._list_files
        self.tools["search"] = self._search_files           # legacy glob search
        self.tools["find_files"] = self._find_files         # native rglob find
        self.tools["grep_code"] = self._grep_code           # native regex grep

        # Screenshots (dev-server) — kept for backward compat
        self.tools["screenshot"] = self._take_screenshot

        # Web tools
        self.tools["web_fetch"] = self._web_fetch          # fetch any URL
        self.tools["web_search"] = self._web_search        # DuckDuckGo search
        self.tools["screenshot_url"] = self._screenshot_url  # screenshot any URL

        # Document tools
        self.tools["read_document"] = self._read_document  # PDF/DOCX/XLSX/CSV
        self.tools["pdf_fetch"] = self._pdf_fetch          # download & parse PDF from URL

        # Interactive testing tools
        self.tools["interactive_shell"] = self._run_interactive_shell   # CLI apps via stdin/stdout
        self.tools["browser_interact"] = self._browser_interact         # browser click/fill/etc.

        if code_analyzer is not None:
            self.tools["analyze"] = self._analyze_code
        if pytest_tool is not None:
            self.tools["test"] = self._run_tests
    
    async def _run_shell(self, input: Dict[str, Any]) -> str:
        """Execute a shell command and return stdout + stderr with exit code on failure.

        When ``_on_phase`` is injected (by :meth:`execute`) the command is run
        via :meth:`~agent.tools.shell_tool.ShellTool.run_streaming` so that
        each output chunk fires an ``on_phase("shell:running")`` heartbeat,
        keeping the supervisor watchdog timer alive during long commands.
        """
        command = input.get("command", "")
        on_phase: Optional[Callable] = input.get("_on_phase")
        # Strip "cd <project> &&" when workspace is already scoped to that project.
        workspace_name = Path(self.workspace_path).name
        command = _strip_redundant_cd(command, workspace_name)

        if on_phase:
            # Streaming path: emit heartbeats while the command runs.
            def _heartbeat(_chunk: str) -> None:
                try:
                    on_phase("shell:running")
                except Exception:
                    pass

            result = await self.shell_tool.run_streaming(command, on_data=_heartbeat)
        else:
            result = await asyncio.to_thread(self.shell_tool.run, command)

        stdout = (result.get("stdout") or "").strip()
        stderr = (result.get("stderr") or "").strip()
        rc = result.get("returncode")

        if result.get("success"):
            return _cap_shell_output(stdout or "(command completed, no output)")

        error_msg = result.get("error", "unknown error")
        parts = []
        if stdout:
            parts.append(f"stdout:\n{stdout}")
        if stderr:
            parts.append(f"stderr:\n{stderr}")
        body = "\n".join(parts) if parts else error_msg
        if "timed out" in error_msg.lower():
            body = (
                f"{error_msg}"
                + (f"\nProcess output before hang:\n{stdout}" if stdout else "")
                + "\nLikely cause: the process blocked waiting for interactive stdin input "
                "(e.g. readline-sync, input(), raw_input). "
                "Fix: replace blocking stdin reads with async alternatives or mock stdin in tests."
            )
        rc_str = f" (exit {rc})" if rc is not None else ""
        return _cap_shell_output(f"Command failed{rc_str}:\n{body}")
    
    def _read_file(self, input: Dict[str, Any]) -> str:
        """Read a file."""
        path = input.get("path", "")
        try:
            content = self.fs_tool.read_file(path)
            return content
        except Exception as e:
            return f"Error reading file: {str(e)}"
    
    def _write_file(self, input: Dict[str, Any]) -> str:
        """Write a file."""
        path = input.get("path", "")
        content = input.get("content", "")
        if is_script_path(path):
            reason = find_environment_modification(content)
            if reason:
                return (
                    f"Error writing file: refused, the script {reason}. Agents must not "
                    f"change the host PATH, registry or system environment; keep changes "
                    f"inside the project workspace."
                )
        try:
            self.fs_tool.write_file(path, content)
            return f"Successfully wrote {len(content)} bytes to {path}"
        except Exception as e:
            return f"Error writing file: {str(e)}"
    
    def _list_files(self, input: Dict[str, Any]) -> str:
        """List files in workspace."""
        path = input.get("path", "")
        try:
            items = []
            base = Path(self.workspace_path)
            full_path = base / path if path else base
            for item in sorted(full_path.iterdir()):
                items.append(f"{'📁' if item.is_dir() else '📄'} {item.name}")
            return "\n".join(items) if items else "No files found"
        except Exception as e:
            return f"Error listing files: {str(e)}"
    
    async def _take_screenshot(self, input: Dict[str, Any]) -> str:
        """Take a screenshot."""
        url = input.get("url", "http://localhost:8080")
        try:
            port = urlparse(url).port or 8080
        except ValueError:
            port = 8080
        try:
            result = await self.browser_tool.run_and_screenshot(port=port)
            if result.get("success"):
                return f"Screenshot saved to: {result.get('path')}"
            return f"Screenshot failed: {result.get('error')}"
        except Exception as e:
            return f"Error taking screenshot: {str(e)}"
    
    def _search_files(self, input: Dict[str, Any]) -> str:
        """Legacy glob search (kept for backward compat). Prefer find_files."""
        pattern = input.get("pattern", "")
        path = input.get("path", "")
        try:
            search_path = Path(self.workspace_path) / path if path else Path(self.workspace_path)
            results = []
            for p in search_path.rglob(pattern):
                results.append(str(p.relative_to(search_path)))
            return "\n".join(results) if results else "No matches found"
        except Exception as e:
            return f"Error searching: {str(e)}"

    async def _apply_file_edit(self, input: Dict[str, Any]) -> str:
        """Apply multi-hunk surgical edits to a file and return a unified diff.

        Input keys
        ----------
        ``path``  (str)  — file path (relative or absolute within workspace)
        ``edits`` (list) — list of dicts with ``old_text`` and ``new_text`` keys
        """
        from agent.tools.edit_tool import EditHunk
        path = input.get("path", "")
        raw_edits = input.get("edits", [])
        if not path:
            return "Error: 'path' is required"
        if not isinstance(raw_edits, list) or not raw_edits:
            return "Error: 'edits' must be a non-empty list of {old_text, new_text} objects"

        hunks = []
        for i, e in enumerate(raw_edits):
            if not isinstance(e, dict) or "old_text" not in e or "new_text" not in e:
                return f"Error: edits[{i}] must have 'old_text' and 'new_text' keys"
            hunks.append(EditHunk(old_text=e["old_text"], new_text=e["new_text"]))

        result = await self.edit_tool.apply_edits(path, hunks)
        if result.success:
            diff_section = f"\n\nDiff:\n```diff\n{result.diff}\n```" if result.diff else ""
            return f"Successfully applied {len(hunks)} edit(s) to {path}.{diff_section}"
        return f"Edit failed: {result.error}"

    def _find_files(self, input: Dict[str, Any]) -> str:
        """Find files matching a glob pattern inside the workspace.

        Input keys
        ----------
        ``pattern`` (str) — glob pattern, e.g. ``*.py``, ``**/*.ts``
        ``path``    (str) — sub-directory to search in (default: workspace root)
        """
        pattern = input.get("pattern", "")
        path = input.get("path", ".")
        if not pattern:
            return "Error: 'pattern' is required"
        return self.search_tool.find_files(pattern, path)

    def _grep_code(self, input: Dict[str, Any]) -> str:
        """Search file contents for a regex pattern inside the workspace.

        Input keys
        ----------
        ``pattern``        (str)  — Python regex pattern
        ``path``           (str)  — sub-directory to search in (default: workspace root)
        ``case_sensitive`` (bool) — default True
        """
        pattern = input.get("pattern", "")
        path = input.get("path", ".")
        case_sensitive = bool(input.get("case_sensitive", True))
        if not pattern:
            return "Error: 'pattern' is required"
        return self.search_tool.grep_code(pattern, path, case_sensitive=case_sensitive)

    async def _web_fetch(self, input: Dict[str, Any]) -> str:
        """Fetch a URL and return its rendered text content."""
        url = input.get("url", "")
        if not url:
            return "Error: 'url' is required"
        try:
            result = await self.web_tool.fetch_url(url)
            if not result.get("success"):
                return f"Fetch failed: {result.get('error')}"
            title = result.get("title", "")
            text = result.get("text", "")
            truncated = " [truncated]" if result.get("truncated") else ""
            return f"Title: {title}\nURL: {url}{truncated}\n\n{text}"
        except Exception as e:
            return f"Error fetching {url}: {e}"

    async def _web_search(self, input: Dict[str, Any]) -> str:
        """Search the web via DuckDuckGo and return top results."""
        query = input.get("query", "")
        if not query:
            return "Error: 'query' is required"
        max_results = int(input.get("max_results", 5))
        try:
            results = await self.web_tool.search(query, max_results=max_results)
            if not results:
                return "No results found."
            if "error" in results[0]:
                return f"Search error: {results[0]['error']}"
            lines = [f"Search results for: {query}\n"]
            for i, r in enumerate(results, 1):
                lines.append(f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet']}")
            return "\n\n".join(lines)
        except Exception as e:
            return f"Error searching: {e}"

    async def _screenshot_url(self, input: Dict[str, Any]) -> str:
        """Take a screenshot of any URL (not just localhost)."""
        url = input.get("url", "")
        if not url:
            return "Error: 'url' is required"
        output_path = input.get("path")
        try:
            result = await self.web_tool.screenshot_url(url, output_path)
            if result.get("success"):
                return f"Screenshot saved to: {result['path']}"
            return f"Screenshot failed: {result.get('error')}"
        except Exception as e:
            return f"Error taking screenshot of {url}: {e}"

    def _read_document(self, input: Dict[str, Any]) -> str:
        """Read a PDF, DOCX, XLSX, or CSV file and return its content."""
        path = input.get("path", "")
        if not path:
            return "Error: 'path' is required"
        try:
            result = self.document_tool.read(path)
            if not result.get("success"):
                return f"Document read failed: {result.get('error')}"
            doc_type = result.get("type", "")
            truncated = " [truncated — file is larger]" if result.get("truncated") else ""

            if doc_type in ("pdf", "docx"):
                return f"[{doc_type.upper()}: {path}{truncated}]\n\n{result.get('text', '')}"
            elif doc_type in ("xlsx", "xls"):
                sheets = result.get("data", {})
                parts = []
                for sheet, rows in sheets.items():
                    rows_txt = "\n".join("\t".join(row) for row in rows[:20])
                    parts.append(f"Sheet: {sheet}\n{rows_txt}")
                return f"[XLSX: {path}{truncated}]\n\n" + "\n\n".join(parts)
            elif doc_type == "csv":
                rows = result.get("data", [])
                rows_txt = "\n".join(",".join(row) for row in rows[:30])
                return f"[CSV: {path}{truncated}]\n\n{rows_txt}"
            else:
                return str(result)
        except Exception as e:
            return f"Error reading document {path}: {e}"

    def _pdf_fetch(self, input: Dict[str, Any]) -> str:
        """Download a PDF from a URL and return its extracted text."""
        url = input.get("url", "")
        if not url:
            return "Error: 'url' is required"
        try:
            result = self.document_tool.read_pdf_url(url)
            if not result.get("success"):
                return f"PDF fetch failed: {result.get('error')}"
            truncated = " [truncated]" if result.get("truncated") else ""
            pages = result.get("total_pages", "?")
            return f"[PDF: {url[:80]} — {pages} pages{truncated}]\n\n{result.get('text', '')}"
        except Exception as e:
            return f"Error fetching PDF {url}: {e}"

    async def _run_interactive_shell(self, input: Dict[str, Any]) -> str:
        """Spawn a process and follow an expect/send script via stdin/stdout pipes.

        Input keys
        ----------
        ``command`` (str)  — the process to launch (e.g. ``"node src/index.js"``)
        ``script``  (list) — list of step dicts with optional ``expect``, ``send``,
                             and ``wait`` keys (see InteractiveShellTool for details)
        ``timeout`` (int)  — per-step and overall timeout in seconds (default 30)
        """
        command = input.get("command", "")
        script = input.get("script", [])
        timeout = int(input.get("timeout", 30))
        if not command:
            return "Error: 'command' is required"
        result = await self.interactive_shell_tool.run(command, script, timeout=timeout)
        if result.get("success"):
            rc = result.get("returncode", 0)
            transcript = result.get("transcript", "")
            return f"Exit code: {rc}\n\n{transcript}"
        return f"interactive_shell failed: {result.get('error', 'unknown')}\n\n{result.get('transcript', '')}"

    async def _browser_interact(self, input: Dict[str, Any]) -> str:
        """Drive a browser page through a sequence of actions.

        Input keys
        ----------
        ``url``     (str)  — starting URL to open
        ``actions`` (list) — action dicts; each has a ``type`` key plus type-specific
                             fields (navigate/click/fill/press/screenshot/text/wait_for/wait)
        ``timeout`` (int)  — per-action Playwright timeout in seconds (default 30)
        ``width``   (int)  — viewport width  (default 1280)
        ``height``  (int)  — viewport height (default 720)
        """
        url = input.get("url", "")
        actions = input.get("actions", [])
        timeout = int(input.get("timeout", 30))
        width = int(input.get("width", 1280))
        height = int(input.get("height", 720))
        if not url:
            return "Error: 'url' is required"
        result = await self.browser_tool.interact(
            url, actions, timeout=timeout, width=width, height=height
        )
        if result.get("success"):
            shots = result.get("screenshots", [])
            transcript = result.get("transcript", "")
            shots_line = f"\nScreenshots: {shots}" if shots else ""
            return f"{transcript}{shots_line}"
        return f"browser_interact failed: {result.get('error', 'unknown')}\n\n{result.get('transcript', '')}"

    def _analyze_code(self, input: Dict[str, Any]) -> str:
        """Analyze a source file for structure and dependencies."""
        if self.code_analyzer is None:
            return "Error: code_analyzer not available"
        path = input.get("path", "")
        try:
            result = self.code_analyzer.analyze_file(path)
            if not result.get("success"):
                return f"Analysis failed: {result.get('error', 'unknown error')}"
            lines = [
                f"Functions: {len(result.get('functions', []))}",
                f"Classes: {len(result.get('classes', []))}",
                f"Imports: {result.get('imports', [])}",
                f"Total lines: {result.get('total_lines', 0)}",
            ]
            return "\n".join(lines)
        except Exception as e:
            return f"Error analyzing {path}: {str(e)}"

    def _run_tests(self, input: Dict[str, Any]) -> str:
        """Run pytest on a path."""
        if self.pytest_tool is None:
            return "Error: pytest_tool not available"
        path = input.get("path", "")
        try:
            result = self.pytest_tool.run(path=path)
            output = result.get("stdout", "") + result.get("stderr", "")
            status = "passed" if result.get("success") else f"failed (exit {result.get('returncode')})"
            return f"Tests {status}:\n{output}"
        except Exception as e:
            return f"Error running tests: {str(e)}"

    async def execute(
        self,
        tool_name: str,
        input: Dict[str, Any],
        *,
        on_phase: Optional[Callable] = None,
    ) -> str:
        """Execute a tool by name with input dict.

        This is a coroutine — call it with ``await executor.execute(name, input)``.
        Both sync and async tool functions are supported; coroutine functions are
        awaited, regular functions are called directly.

        Args:
            tool_name:  Name of the tool to execute.
            input:      Dict of arguments for the tool.
            on_phase:   Optional callback forwarded to the ``shell`` tool so it
                        can emit watchdog heartbeats during long-running commands.

        Returns:
            String result from the tool.
        """
        if tool_name not in self.tools:
            return f"Error: Unknown tool '{tool_name}'. Available: {list(self.tools.keys())}"

        self.logger.info("executing_tool", tool=tool_name, input=input)

        tool_func = self.tools[tool_name]

        # Inject on_phase into shell input so the streaming runner can emit
        # heartbeats without changing the tool's public interface.
        effective_input = input
        if tool_name == "shell" and on_phase is not None:
            effective_input = {**input, "_on_phase": on_phase}

        try:
            if inspect.iscoroutinefunction(tool_func):
                result = await tool_func(effective_input)
            else:
                result = await asyncio.to_thread(tool_func, effective_input)
            return result
        except Exception as e:
            self.logger.error("tool_execution_failed", tool=tool_name, error=str(e))
            return f"Error executing {tool_name}: {str(e)}"
    
    def register_tool(self, name: str, func: Callable) -> None:
        """Register a custom tool."""
        self.tools[name] = func
        self.logger.info("tool_registered", name=name)
    
    def list_tools(self) -> list:
        """List available tool names."""
        return list(self.tools.keys())


class EventEmittingExecutor:
    """Thin wrapper around ToolExecutor that emits tool_call/tool_result events.

    Keeps ToolExecutor session-agnostic while adding per-session observability
    for the Anthropic Managed Agents emitEvent pattern.

    Usage:
        executor = EventEmittingExecutor(tool_executor, session_memory, session_id)
        result = await executor.execute("shell", {"command": "pytest"})
    """

    def __init__(self, executor: "ToolExecutor", session_memory, session_id: str):
        self.executor = executor
        self.session_memory = session_memory
        self.session_id = session_id
        self.logger = logger.bind(component="event_emitting_executor", session_id=session_id)

    async def execute(
        self,
        tool_name: str,
        input: Dict[str, Any],
        *,
        on_phase: Optional[Callable] = None,
    ) -> str:
        self.session_memory.emit_event(
            self.session_id,
            "tool_call",
            {"tool": tool_name, "input": input},
        )
        result = await self.executor.execute(tool_name, input, on_phase=on_phase)
        self.session_memory.emit_event(
            self.session_id,
            "tool_result",
            {"tool": tool_name, "output": str(result)[:1000]},
        )
        return result

    def list_tools(self) -> list:
        return self.executor.list_tools()

    def register_tool(self, name: str, func) -> None:
        self.executor.register_tool(name, func)


__all__ = ["ToolExecutor", "EventEmittingExecutor"]