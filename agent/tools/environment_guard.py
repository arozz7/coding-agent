"""Detect commands and scripts that change the host's persistent environment.

Agents work inside a project workspace. Editing the user PATH, the Windows
registry, or machine-wide environment variables affects every program on the
machine and outlives the task, so it is refused everywhere an agent can reach
it: shell commands, and files written for the agent to run later.
"""
from __future__ import annotations

import re
from pathlib import PurePath
from typing import Optional

_SCRIPT_SUFFIXES = frozenset({".py", ".ps1", ".bat", ".cmd", ".vbs"})

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        (r"\bwinreg\.(SetValue|SetValueEx|CreateKey|CreateKeyEx|DeleteKey|DeleteKeyEx|DeleteValue)\b",
         "writes to the Windows registry"),
        (r"\bKEY_(WRITE|SET_VALUE|ALL_ACCESS)\b", "opens a registry key for writing"),
        (r"\bsetx\b", "runs setx (persistent environment variable)"),
        (r"\breg(?:\.exe)?\s+(add|delete|import)\b", "runs reg add/delete/import"),
        (r"SetEnvironmentVariable\s*\([^)]*['\"](User|Machine)['\"]",
         "sets a User/Machine environment variable"),
        (r"\b(Set|New|Remove)-ItemProperty\b[^\n]*\bHK(CU|LM|EY_CURRENT_USER|EY_LOCAL_MACHINE)\b",
         "edits a registry value"),
    )
)


def find_environment_modification(text: str) -> Optional[str]:
    """Return why *text* changes the persistent environment, or None if it does not."""
    for pattern, reason in _PATTERNS:
        if pattern.search(text):
            return reason
    return None


def is_script_path(path: str) -> bool:
    """True for files the agent could later execute (checked when it writes them)."""
    return PurePath(path).suffix.lower() in _SCRIPT_SUFFIXES
