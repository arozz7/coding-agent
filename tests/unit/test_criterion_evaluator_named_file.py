"""File-based criteria must find the file they name, even inside a project subfolder.

Regression: with files under `<ws>/project/`, `file contains: test_x.py:...` fell back to
the first `*.py` file found (often a different file) and failed forever, which kept the
criterion-fix loop injecting fix tasks for a file that was already correct.
"""
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent.orchestration.criterion_evaluator import CriterionEvaluator


async def _never_called(_command: str):
    raise AssertionError("auto-checks must not run shell commands")


async def _check(criterion: str, ws: Path):
    evaluator = CriterionEvaluator(Mock())
    return await evaluator._eval_one(criterion, ws, _never_called, "")


@pytest.fixture
def project_ws(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "greet.py").write_text("def greet(name):\n    return name\n", encoding="utf-8")
    (project / "test_greet.py").write_text("from greet import greet\n", encoding="utf-8")
    return tmp_path


class TestFileContains:
    @pytest.mark.asyncio
    async def test_named_file_in_subfolder_is_the_one_checked(self, project_ws):
        result = await _check("file contains: test_greet.py:from greet import greet", project_ws)

        assert result.passed, result.detail
        assert "test_greet.py" in result.detail

    @pytest.mark.asyncio
    async def test_named_file_present_but_substring_missing_fails(self, project_ws):
        result = await _check("file contains: test_greet.py:not in the file", project_ws)

        assert not result.passed

    @pytest.mark.asyncio
    async def test_exact_root_path_still_works(self, tmp_path):
        (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

        assert (await _check("file contains: app.py:print", tmp_path)).passed

    @pytest.mark.asyncio
    async def test_shallowest_same_name_wins(self, tmp_path):
        (tmp_path / "a" / "b").mkdir(parents=True)
        (tmp_path / "a" / "x.py").write_text("shallow", encoding="utf-8")
        (tmp_path / "a" / "b" / "x.py").write_text("deep", encoding="utf-8")

        assert (await _check("file contains: x.py:shallow", tmp_path)).passed

    @pytest.mark.asyncio
    async def test_different_name_still_falls_back_by_extension(self, tmp_path):
        """Previous behaviour: the agent used another name for the file."""
        (tmp_path / "main.py").write_text("needle", encoding="utf-8")

        assert (await _check("file contains: app.py:needle", tmp_path)).passed

    @pytest.mark.asyncio
    async def test_missing_file_without_fallback_fails(self, tmp_path):
        assert not (await _check("file contains: app.py:needle", tmp_path)).passed


class TestFileExists:
    @pytest.mark.asyncio
    async def test_named_file_in_subfolder_is_found_by_name(self, project_ws):
        result = await _check("file exists: test_greet.py", project_ws)

        assert result.passed
        assert "test_greet.py" in result.detail
        assert "not " not in result.detail  # found by name, not by the extension fallback

    @pytest.mark.asyncio
    async def test_different_name_still_falls_back_by_extension(self, tmp_path):
        (tmp_path / "main.py").write_text("x", encoding="utf-8")

        assert (await _check("file exists: app.py", tmp_path)).passed

    @pytest.mark.asyncio
    async def test_missing_file_fails(self, tmp_path):
        assert not (await _check("file exists: app.py", tmp_path)).passed
