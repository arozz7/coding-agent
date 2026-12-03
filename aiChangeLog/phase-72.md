# Phase 72: guardrails from a failed Quake run review

Source: review of one run (8 tasks, 4 failed at the 40-turn limit, verifier score 1, about 73 minutes).

## Root causes (from the run log)

1. A test the agent wrote re-ran the project's own entry point (`run_tests.bat` -> `pytest tests` -> that test -> `run_tests.bat`), so every full pytest call hit the 60 s shell limit (5 `shell_streaming_timeout` events).
2. The test script piped pytest through Unix `tail`, which does not exist on Windows. The agent spent about 20 turns on `tail.cmd` / `tail.ps1` shims.
3. The agent changed the host's persistent user PATH. It wrote `fix_path.py` using `winreg.SetValueEx` and ran it twice. The shell filter only saw `python fix_path.py`, and only `setx PATH` was blocked.
4. Fix rounds 1 to 3 repeated "fix the failing tests" although the real problem was a hang.

## Changes

| File | Change |
|------|--------|
| `agent/tools/environment_guard.py` (new) | `find_environment_modification()` detects registry writes, `setx`, `reg add/delete/import`, `SetEnvironmentVariable(..., User/Machine)`, and `Set/New/Remove-ItemProperty` on HKCU/HKLM. `is_script_path()` selects files the agent could later run. |
| `agent/tools/shell_tool.py` | `_validate_command` also rejects those commands. Timeout errors for pytest commands now carry `_timeout_hint()` (look for recursion, run one test with `--timeout=30`, do not repeat the full suite). |
| `agent/tools/tool_executor.py` | `file_write` refuses `.py/.ps1/.bat/.cmd/.vbs` content that modifies the host environment. Docs and other file types are unaffected. |
| `agent/orchestration/context_builder.py` | Windows environment block: no Unix pipe tools, never change PATH or registry, never write a test that re-runs the suite entry point. |
| `agent/orchestration/verifier_coordinator.py` | New fix phase `test-hang` when test output contains "timed out after": the fix task says to diagnose the hang instead of re-running the suite. |

## Tests

`tests/unit/test_environment_guard.py` and `tests/unit/test_agent_guardrail_prompts.py` (written first). Full suite: 758 passed.

## Not changed

Existing PATH edits already made by the agent are not undone by code. Review the user PATH by hand.
