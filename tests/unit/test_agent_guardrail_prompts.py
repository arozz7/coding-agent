"""Prompt/phase guardrails from the 2026-12-02 Quake run review.

Failures seen: pytest hung (a test re-ran the suite entry point), the agent piped
through Unix `tail` on Windows, and three fix rounds repeated "fix the failing
tests" while the real problem was a hang.
"""
from unittest.mock import MagicMock, patch

from agent.agents.verifier_agent import VerifierResult
from agent.orchestration.context_builder import ContextBuilder
from agent.orchestration.verifier_coordinator import VerifierCoordinator
from agent.tools.environment_guard import find_environment_modification
from agent.tools.tool_executor import ToolExecutor


def _coordinator() -> VerifierCoordinator:
    router = MagicMock()
    router.get_model.return_value = MagicMock(context_window=32_000)
    return VerifierCoordinator(verifier_agent=MagicMock(), model_router=router)


class TestWindowsEnvironmentBlock:
    def _windows(self) -> str:
        with patch("platform.system", return_value="Windows"):
            return ContextBuilder.build_environment()

    def test_says_unix_pipe_tools_are_missing(self):
        text = self._windows()
        assert "tail" in text and "grep" in text
        assert "not available" in text.lower()

    def test_forbids_changing_path_or_registry(self):
        text = self._windows().lower()
        assert "path" in text and "registry" in text
        assert "never" in text

    def test_warns_against_tests_that_rerun_the_suite(self):
        assert "re-run" in self._windows().lower() or "rerun" in self._windows().lower()


class TestHangPhase:
    def test_timeout_output_selects_hang_phase(self):
        phase, instruction = VerifierCoordinator._detect_fix_phase(
            "Command timed out after 60s: python -m pytest tests -v", "tests failed", round_num=2
        )
        assert phase == "test-hang"
        assert "recurs" in instruction.lower()
        assert "single" in instruction.lower()

    def test_plain_failures_still_test_failures(self):
        phase, _ = VerifierCoordinator._detect_fix_phase("2 failed, 3 passed", "", round_num=2)
        assert phase == "test-failures"

    def test_hang_task_names_the_cause(self):
        coord = _coordinator()
        result = VerifierResult(
            score=1, passed=False, gaps=["tests failed"], feedback="", task_type="code",
            test_output="Command timed out after 60s: python -m pytest tests -v",
        )
        spec = coord.make_fix_specs("obj", "develop", result, round_num=1)[0]
        assert "test-hang" in spec["description"]


class TestWriteGuard:
    def test_script_that_edits_registry_is_not_written(self, tmp_path):
        executor = ToolExecutor(str(tmp_path))
        result = executor._write_file({
            "path": "fix_path.py",
            "content": "import winreg\nwinreg.SetValueEx(k, 'Path', 0, winreg.REG_SZ, 'x')\n",
        })

        assert result.startswith("Error")
        assert not (tmp_path / "fix_path.py").exists()

    def test_ordinary_script_is_written(self, tmp_path):
        executor = ToolExecutor(str(tmp_path))
        result = executor._write_file({"path": "ok.py", "content": "print(1)\n"})

        assert result.startswith("Successfully")

    def test_docs_mentioning_setx_are_written(self, tmp_path):
        executor = ToolExecutor(str(tmp_path))
        content = "Run `setx FOO bar` to configure.\n"

        assert executor._write_file({"path": "README.md", "content": content}).startswith("Successfully")
        assert find_environment_modification(content)
