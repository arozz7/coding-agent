"""OpenAI-style tool/function schemas for the tool-calling agentic loop.

Maps 1:1 onto agent.tools.tool_executor.ToolExecutor's existing tool names —
no new tool abstraction, just JSON-Schema descriptions of tools that already
exist so the model can be told about them via the `tools` request field
instead of via free-text FILE:/APPEND:/EDIT:/REPLACE:/```shell markup.

See docs/plans/tool-calling-migration-plan.md Phase 1A.
"""
from __future__ import annotations

_SHELL = {
    "type": "function",
    "function": {
        "name": "shell",
        "description": (
            "Execute a shell command in the workspace root. Returns stdout/stderr, "
            "with the exit code noted on failure."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command to run."},
            },
            "required": ["command"],
        },
    },
}

_FILE_READ = {
    "type": "function",
    "function": {
        "name": "file_read",
        "description": "Read the full contents of a file, relative to the workspace root.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative file path."},
            },
            "required": ["path"],
        },
    },
}

_FILE_WRITE = {
    "type": "function",
    "function": {
        "name": "file_write",
        "description": (
            "Create a new file or completely overwrite an existing one. Use only for "
            "new files or when rewriting most of a file's content — prefer file_edit "
            "for small, targeted changes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative file path."},
                "content": {"type": "string", "description": "The full file content to write."},
            },
            "required": ["path", "content"],
        },
    },
}

_FILE_EDIT = {
    "type": "function",
    "function": {
        "name": "file_edit",
        "description": (
            "Apply one or more surgical find-and-replace edits to an existing file. "
            "Each edit's old_text must match the file's current content exactly and "
            "should be as small as possible while still being unique in the file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace-relative file path."},
                "edits": {
                    "type": "array",
                    "description": "List of edits to apply, in any order.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old_text": {"type": "string", "description": "Exact text to replace."},
                            "new_text": {"type": "string", "description": "Replacement text."},
                        },
                        "required": ["old_text", "new_text"],
                    },
                },
            },
            "required": ["path", "edits"],
        },
    },
}

_FIND_FILES = {
    "type": "function",
    "function": {
        "name": "find_files",
        "description": "Find files in the workspace matching a glob pattern (e.g. '**/*.ts').",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern."},
                "path": {"type": "string", "description": "Subdirectory to search in (default: workspace root)."},
            },
            "required": ["pattern"],
        },
    },
}

_GREP_CODE = {
    "type": "function",
    "function": {
        "name": "grep_code",
        "description": "Search file contents in the workspace for a regex pattern.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern."},
                "path": {"type": "string", "description": "Subdirectory to search in (default: workspace root)."},
                "case_sensitive": {"type": "boolean", "description": "Default true."},
            },
            "required": ["pattern"],
        },
    },
}

_TEST = {
    "type": "function",
    "function": {
        "name": "test",
        "description": (
            "Run the test suite (pytest) against a specific test file or directory "
            "and return pass/fail counts plus output. Prefer this over shelling out "
            "to pytest directly — it parses the summary for you."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Test file or directory to run (default: tests/)."},
            },
        },
    },
}

# The subset of ToolExecutor tools relevant to iterative development/fix
# tasks (agent/agents/developer_agent.py). Not every ToolExecutor tool is
# exposed here — screenshot/web/document tools stay on their existing
# trigger paths (see developer_agent.py's _SCREENSHOT_RE) rather than being
# offered to the model every turn.
DEVELOPER_TOOLS: list[dict] = [
    _SHELL,
    _FILE_READ,
    _FILE_WRITE,
    _FILE_EDIT,
    _FIND_FILES,
    _GREP_CODE,
]

# Same base set plus the structured `test` tool, for tasks whose primary job
# is writing and running tests (agent/agents/tester_agent.py).
TESTER_TOOLS: list[dict] = DEVELOPER_TOOLS + [_TEST]
