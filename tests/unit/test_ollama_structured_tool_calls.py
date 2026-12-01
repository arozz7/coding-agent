"""OllamaClient must accept structured `message.tool_calls` from the local server.

Inferix (and llama-server in general) answers a request that carries `tools` with
`finish_reason="tool_calls"`, an empty `content`, and a structured `tool_calls`
array. The agent loop parses `<tool_call>{...}</tool_call>` text, so the client
renders structured calls into that same text form instead of rejecting the reply.
"""
import json
from unittest.mock import Mock, patch

import pytest

from agent.agents.tool_call_parsing import extract_tool_call
from llm.ollama_client import OllamaClient

TOOLS = [{"type": "function", "function": {"name": "shell", "parameters": {"type": "object"}}}]


def _structured_call(name: str, arguments, call_id: str = "call_1") -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def _response(message: dict, finish_reason: str = "tool_calls") -> dict:
    return {"choices": [{"message": message, "finish_reason": finish_reason}]}


async def _generate(payload: dict) -> str:
    http_client = Mock()
    http_client.post.return_value = Mock(
        raise_for_status=Mock(), json=Mock(return_value=payload)
    )
    context = Mock(__enter__=Mock(return_value=http_client), __exit__=Mock(return_value=False))
    with patch("llm.ollama_client.httpx.Client", return_value=context):
        client = OllamaClient()
        client.check_model_state = _no_state
        return await client.generate("", "m", messages=[{"role": "user", "content": "x"}], tools=TOOLS)


async def _no_state(_model: str):
    return None


class TestStructuredToolCalls:
    @pytest.mark.asyncio
    async def test_empty_content_with_tool_call_is_rendered_as_tag_text(self):
        message = {
            "content": "",
            "reasoning_content": "Let's run it.",
            "tool_calls": [_structured_call("shell", '{"command": "pytest"}')],
        }

        text = await _generate(_response(message))

        assert extract_tool_call(text) == {"name": "shell", "arguments": {"command": "pytest"}}

    @pytest.mark.asyncio
    async def test_dict_arguments_are_accepted(self):
        message = {"content": "", "tool_calls": [_structured_call("file_read", {"path": "a.py"})]}

        text = await _generate(_response(message))

        assert extract_tool_call(text) == {"name": "file_read", "arguments": {"path": "a.py"}}

    @pytest.mark.asyncio
    async def test_existing_content_is_kept_before_the_tag(self):
        message = {"content": "Running tests now.", "tool_calls": [_structured_call("shell", "{}")]}

        text = await _generate(_response(message))

        assert text.startswith("Running tests now.")
        assert extract_tool_call(text)["name"] == "shell"

    @pytest.mark.asyncio
    async def test_first_of_several_calls_is_the_one_the_loop_sees(self):
        message = {
            "content": "",
            "tool_calls": [
                _structured_call("file_read", '{"path": "a.py"}', "c1"),
                _structured_call("shell", '{"command": "ls"}', "c2"),
            ],
        }

        text = await _generate(_response(message))

        assert text.count("<tool_call>") == 2
        assert extract_tool_call(text)["name"] == "file_read"

    @pytest.mark.asyncio
    async def test_unparseable_arguments_become_empty_dict(self):
        message = {"content": "", "tool_calls": [_structured_call("shell", "{not json")]}

        text = await _generate(_response(message))

        assert extract_tool_call(text) == {"name": "shell", "arguments": {}}

    @pytest.mark.asyncio
    async def test_rendered_body_is_valid_json(self):
        message = {"content": "", "tool_calls": [_structured_call("shell", '{"command": "echo \\"hi\\""}')]}

        text = await _generate(_response(message))

        body = text.split("<tool_call>")[1].split("</tool_call>")[0]
        assert json.loads(body)["arguments"]["command"] == 'echo "hi"'


class TestPreviousBehaviourIsUnchanged:
    @pytest.mark.asyncio
    async def test_plain_text_tool_call_in_content_passes_through(self):
        tagged = '<tool_call>{"name": "shell", "arguments": {"command": "ls"}}</tool_call>'

        text = await _generate(_response({"content": tagged}, "stop"))

        assert text == tagged

    @pytest.mark.asyncio
    async def test_plain_answer_passes_through(self):
        assert await _generate(_response({"content": "All done."}, "stop")) == "All done."

    @pytest.mark.asyncio
    async def test_reasoning_only_reply_without_tool_calls_still_raises(self):
        message = {"content": "", "reasoning_content": "thinking..."}

        with pytest.raises(RuntimeError, match="empty content"):
            await _generate(_response(message, "length"))

    @pytest.mark.asyncio
    async def test_empty_reply_without_reasoning_or_calls_still_raises(self):
        with pytest.raises(RuntimeError):
            await _generate(_response({"content": ""}, "stop"))
