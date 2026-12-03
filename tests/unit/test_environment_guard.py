"""Agents must not change the host's persistent environment (PATH, registry).

Regression: in one run the developer agent wrote `.agent-tmp/fix_path.py` using
winreg.SetValueEx and ran it, prepending the workspace to the real user PATH.
The shell filter only saw `python .agent-tmp/fix_path.py`, so it passed.
"""
import subprocess

import pytest

from agent.tools.environment_guard import find_environment_modification, is_script_path
from agent.tools.shell_tool import ShellTool, _timeout_hint, _validate_command

REGISTRY_WRITE = (
    "import winreg\n"
    "k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment', 0, winreg.KEY_READ | winreg.KEY_WRITE)\n"
    "winreg.SetValueEx(k, 'Path', 0, winreg.REG_SZ, 'x')\n"
)


class TestFindEnvironmentModification:
    @pytest.mark.parametrize("text", [
        REGISTRY_WRITE,
        "winreg.SetValueEx(key, 'Path', 0, winreg.REG_SZ, v)",
        "winreg.DeleteValue(key, 'Path')",
        "setx FOO bar",
        "setx PATH \"%PATH%;C:\\x\"",
        "reg add HKCU\\Environment /v Path /d x",
        "reg.exe delete HKLM\\Software\\Foo /f",
        "[Environment]::SetEnvironmentVariable('Path', $p, 'User')",
        "[System.Environment]::SetEnvironmentVariable(\"X\", \"1\", \"Machine\")",
        "Set-ItemProperty -Path HKCU:\\Environment -Name Path -Value x",
    ])
    def test_flags_persistent_changes(self, text):
        assert find_environment_modification(text)

    @pytest.mark.parametrize("text", [
        "import winreg\nwinreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment'), 'Path')",
        "os.environ['PATH'] = '/x'",
        "set FOO=bar",
        "$env:FOO = 'bar'",
        "[Environment]::GetEnvironmentVariable('Path', 'User')",
        "[Environment]::SetEnvironmentVariable('X', '1', 'Process')",
        "python -m pytest -q",
        "reg query HKCU\\Environment",
    ])
    def test_allows_reads_and_process_local_changes(self, text):
        assert find_environment_modification(text) is None


class TestIsScriptPath:
    @pytest.mark.parametrize("path", ["a.py", "x/b.ps1", "c.BAT", "d.cmd", "e.vbs"])
    def test_scripts(self, path):
        assert is_script_path(path)

    @pytest.mark.parametrize("path", ["README.md", "notes.txt", "index.html", "data.json"])
    def test_non_scripts(self, path):
        assert not is_script_path(path)


class TestShellBlocksEnvironmentChanges:
    @pytest.mark.parametrize("command", [
        "setx FOO bar",
        "reg add HKCU\\Environment /v Path /d x",
        "powershell -c \"[Environment]::SetEnvironmentVariable('Path','x','User')\"",
    ])
    def test_validate_command_rejects(self, command):
        with pytest.raises(ValueError):
            _validate_command(command)

    def test_validate_command_allows_normal_commands(self):
        _validate_command("python -m pytest -q")


class TestTimeoutHint:
    def test_pytest_gets_a_hang_hint(self):
        hint = _timeout_hint("python -m pytest tests -v")
        assert "--timeout" in hint
        assert "recurs" in hint.lower()

    def test_other_commands_get_no_hint(self):
        assert _timeout_hint("npm start") == ""

    def test_run_reports_hint_on_timeout(self, tmp_path, monkeypatch):
        class _Hung:
            pid = 0

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(cmd="pytest", timeout=timeout)

        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Hung())
        monkeypatch.setattr("agent.tools.shell_tool._kill_process_tree", lambda pid: None)
        tool = ShellTool(str(tmp_path))
        result = tool.run("python -m pytest tests -v", timeout=1)

        assert not result["success"]
        assert "timed out after 1s" in result["error"]
        assert "--timeout" in result["error"]
