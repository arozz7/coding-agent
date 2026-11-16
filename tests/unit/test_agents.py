"""Unit tests for agent roles."""
import pytest
from unittest.mock import Mock, AsyncMock, patch


class TestAgentRole:
    def test_architect_role_initialization(self):
        from agent.agents.architect_agent import ArchitectRole
        
        role = ArchitectRole()
        assert role.name == "architect"
        assert role.description is not None
    
    def test_developer_role_initialization(self):
        from agent.agents.developer_agent import DeveloperRole
        
        role = DeveloperRole()
        assert role.name == "developer"
        assert role.description is not None
    
    def test_reviewer_role_initialization(self):
        from agent.agents.reviewer_agent import ReviewerRole
        
        role = ReviewerRole()
        assert role.name == "reviewer"
        assert role.description is not None
    
    def test_tester_role_initialization(self):
        from agent.agents.tester_agent import TesterRole
        
        role = TesterRole()
        assert role.name == "tester"
        assert role.description is not None


class TestArchitectRole:
    @pytest.mark.asyncio
    async def test_architect_execute(self):
        from agent.agents.architect_agent import ArchitectRole
        
        role = ArchitectRole()
        
        mock_router = Mock()
        mock_model = Mock()
        mock_router.get_model.return_value = mock_model
        mock_router.generate = AsyncMock(return_value="Architecture design")
        
        context = {
            "task": "Build a web app",
            "model_router": mock_router,
        }
        
        result = await role.execute(context)
        
        assert result["success"] == True
        assert result["role"] == "architect"
        mock_router.generate.assert_called_once()

    def test_extract_file_writes_ignores_prose_mention_of_file(self):
        # Regression: an unbounded DOTALL path group used to swallow the real
        # FILE: line when the model's own prose mentioned "FILE:" first.
        from agent.agents.architect_agent import ArchitectRole

        role = ArchitectRole()
        response = (
            "I'll write this as a FILE: rather than editing in place.\n\n"
            "FILE: docs/ARCHITECTURE.md\n"
            "```markdown\n# Architecture\n```\n"
        )
        matches = role._extract_file_writes(response)
        assert matches == [("docs/ARCHITECTURE.md", "# Architecture")]


class TestDeveloperRole:
    # DeveloperRole.execute() now delegates entirely to
    # agent/agents/tool_calling_loop.py's multi-turn tool-calling loop (see
    # docs/plans/tool-calling-migration-plan.md) rather than parsing
    # FILE:/APPEND:/EDIT:/REPLACE:/```shell markup out of one giant
    # completion — the old _run_shell_blocks/markup-parsing tests moved to
    # tests/unit/test_tool_calling_loop.py, which exercises the loop
    # directly. The tests here only cover DeveloperRole.execute()'s own
    # wiring (context handling, error cases) — see also
    # tests/unit/test_developer_agent_fix_loop.py for the full agentic-flow
    # characterization tests.

    @pytest.mark.asyncio
    async def test_developer_execute_without_tool_executor_fails_clearly(self):
        from agent.agents.developer_agent import DeveloperRole

        role = DeveloperRole()
        mock_router = Mock()
        mock_router.get_model.return_value = Mock()

        context = {
            "task": "Implement login",
            "model_router": mock_router,
        }

        result = await role.execute(context)

        assert result["success"] == False
        assert "tool_executor" in result["error"]

    @pytest.mark.asyncio
    async def test_developer_execute_without_model_router_fails_clearly(self):
        from agent.agents.developer_agent import DeveloperRole

        role = DeveloperRole()
        result = await role.execute({"task": "Implement login"})

        assert result["success"] == False
        assert "model_router" in result["error"]

    @pytest.mark.asyncio
    async def test_developer_with_architecture_context_reaches_the_loop(self):
        from agent.agents.developer_agent import DeveloperRole

        role = DeveloperRole()

        mock_router = Mock()
        mock_router.get_model.return_value = Mock()
        mock_router.generate = AsyncMock(
            return_value="## DONE\nFiles created: none\nSummary: reviewed architecture"
        )

        tool_executor = Mock()
        tool_executor.execute = AsyncMock(return_value="ok")

        context = {
            "task": "Implement login",
            "architecture": "Use MVC pattern",
            "model_router": mock_router,
            "tool_executor": tool_executor,
        }

        result = await role.execute(context)

        assert result["success"] == True
        # The architecture text reached the model as part of the first turn.
        first_call_kwargs = mock_router.generate.call_args_list[0].kwargs
        first_user_msg = first_call_kwargs["messages"][1]["content"]
        assert "MVC pattern" in first_user_msg


class TestReviewerRole:
    @pytest.mark.asyncio
    async def test_reviewer_execute(self):
        from agent.agents.reviewer_agent import ReviewerRole
        
        role = ReviewerRole()
        
        mock_router = Mock()
        mock_model = Mock()
        mock_router.get_model.return_value = mock_model
        mock_router.generate = AsyncMock(return_value="Code review findings")
        
        context = {
            "task": "Review login code",
            "code": "def login(): pass",
            "model_router": mock_router,
        }
        
        result = await role.execute(context)
        
        assert result["success"] == True
        assert result["role"] == "reviewer"


class TestTesterRole:
    # TesterRole.execute() now delegates to agent/agents/tool_calling_loop.py's
    # multi-turn loop, same as DeveloperRole (see
    # docs/plans/tool-calling-migration-plan.md and aiChangeLog/phase-70.md's
    # tester_agent.py follow-up) — no more FILE:-markup parsing to test here.

    @pytest.mark.asyncio
    async def test_tester_execute_does_not_override_model_router_timeout(self):
        # Regression guard, updated: base_agent:tester used to hit the
        # model_router default 600s timeout (logs/api-20260819-201238.log)
        # while developer_agent's calls (already raised to 1500s) did not.
        # The fix moved the timeout budget onto ModelConfig.timeout_secs
        # (see tests/unit/test_model_router_timeout.py), so tester_agent
        # should no longer pass its own timeout override — it must fall
        # through to the model's declared budget like every other role.
        from agent.agents.tester_agent import TesterRole

        role = TesterRole()
        mock_router = Mock()
        mock_model = Mock()
        mock_router.get_model.return_value = mock_model
        mock_router.generate = AsyncMock(
            return_value="## DONE\nFiles created: none\nSummary: wrote tests"
        )
        tool_executor = Mock()
        tool_executor.execute = AsyncMock(return_value="ok")

        context = {
            "task": "Write tests for login",
            "code": "def login(): pass",
            "language": "python",
            "model_router": mock_router,
            "tool_executor": tool_executor,
        }
        await role.execute(context)

        assert "timeout" not in mock_router.generate.call_args.kwargs

    @pytest.mark.asyncio
    async def test_tester_execute_python(self):
        from agent.agents.tester_agent import TesterRole

        role = TesterRole()

        mock_router = Mock()
        mock_model = Mock()
        mock_router.get_model.return_value = mock_model
        mock_router.generate = AsyncMock(
            return_value="## DONE\nFiles created: tests/test_login.py\nSummary: wrote tests"
        )
        tool_executor = Mock()
        tool_executor.execute = AsyncMock(return_value="ok")

        context = {
            "task": "Write tests for login",
            "code": "def login(): pass",
            "language": "python",
            "model_router": mock_router,
            "tool_executor": tool_executor,
        }

        result = await role.execute(context)

        assert result["success"] == True
        assert result["role"] == "tester"
        assert result["language"] == "python"

    @pytest.mark.asyncio
    async def test_tester_execute_without_tool_executor_fails_clearly(self):
        from agent.agents.tester_agent import TesterRole

        role = TesterRole()
        mock_router = Mock()
        mock_router.get_model.return_value = Mock()

        result = await role.execute({
            "task": "Write tests for login",
            "code": "def login(): pass",
            "model_router": mock_router,
        })

        assert result["success"] == False
        assert "tool_executor" in result["error"]


class TestBaseAgent:
    def test_base_agent_initialization(self):
        from agent.agents.base_agent import BaseAgent, AgentRole
        
        class MockRole(AgentRole):
            def get_system_prompt(self):
                return "mock prompt"
            
            async def execute(self, context):
                return {"success": True}
        
        mock_role = MockRole("test", "test role")
        mock_router = Mock()
        
        agent = BaseAgent(mock_role, mock_router)
        
        assert agent.role == mock_role
        assert agent.model_router == mock_router
        assert agent.tools == []
    
    def test_add_tool(self):
        from agent.agents.base_agent import BaseAgent, AgentRole
        
        class MockRole(AgentRole):
            def get_system_prompt(self):
                return "mock"
            
            async def execute(self, context):
                return {"success": True}
        
        mock_role = MockRole("test", "test")
        mock_router = Mock()
        
        agent = BaseAgent(mock_role, mock_router)
        
        class MockTool:
            pass
        
        tool = MockTool()
        agent.add_tool(tool)
        
        assert len(agent.tools) == 1
    
    def test_remove_tool(self):
        from agent.agents.base_agent import BaseAgent, AgentRole
        
        class MockRole(AgentRole):
            def get_system_prompt(self):
                return "mock"
            
            async def execute(self, context):
                return {"success": True}
        
        mock_role = MockRole("test", "test")
        mock_router = Mock()
        
        agent = BaseAgent(mock_role, mock_router)
        
        class MockTool:
            pass
        
        agent.add_tool(MockTool())
        assert len(agent.tools) == 1
        
        agent.remove_tool("MockTool")
        assert len(agent.tools) == 0


class TestAgentClasses:
    @pytest.mark.asyncio
    async def test_architect_agent_run(self):
        from agent.agents.architect_agent import ArchitectAgent
        
        mock_router = Mock()
        mock_router.get_model = Mock(return_value=Mock(generate=AsyncMock(return_value="Design")))
        
        agent = ArchitectAgent(mock_router)
        result = await agent.run("Design a system")
        
        assert result is not None
    
    @pytest.mark.asyncio
    async def test_developer_agent_run(self):
        from agent.agents.developer_agent import DeveloperAgent
        
        mock_router = Mock()
        mock_router.get_model = Mock(return_value=Mock(generate=AsyncMock(return_value="Code")))
        
        agent = DeveloperAgent(mock_router)
        result = await agent.run("Implement feature")
        
        assert result is not None
    
    @pytest.mark.asyncio
    async def test_reviewer_agent_run(self):
        from agent.agents.reviewer_agent import ReviewerAgent
        
        mock_router = Mock()
        mock_router.get_model = Mock(return_value=Mock(generate=AsyncMock(return_value="Review")))
        
        agent = ReviewerAgent(mock_router)
        result = await agent.run("Review code")
        
        assert result is not None
    
    @pytest.mark.asyncio
    async def test_tester_agent_run(self):
        from agent.agents.tester_agent import TesterAgent
        
        mock_router = Mock()
        mock_router.get_model = Mock(return_value=Mock(generate=AsyncMock(return_value="Tests")))
        
        agent = TesterAgent(mock_router)
        result = await agent.run("Write tests")
        
        assert result is not None