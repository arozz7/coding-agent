from agent.agents.tool_call_parsing import (
    build_tool_result_message,
    extract_tool_call,
    looks_like_malformed_tool_call,
)


class TestExtractToolCall:
    def test_well_formed_tool_call(self):
        response = (
            "I'll check the file first.\n"
            '<tool_call>\n{"name": "file_read", "arguments": {"path": "src/app.py"}}\n</tool_call>'
        )
        result = extract_tool_call(response)
        assert result == {"name": "file_read", "arguments": {"path": "src/app.py"}}

    def test_no_tool_call_present(self):
        assert extract_tool_call("## DONE\nFiles created: none\nSummary: nothing to do") is None

    def test_malformed_json_returns_none(self):
        response = '<tool_call>\n{"name": "shell", "arguments": {command: "npm test"}}\n</tool_call>'
        assert extract_tool_call(response) is None

    def test_missing_name_key_returns_none(self):
        response = '<tool_call>\n{"arguments": {"path": "x"}}\n</tool_call>'
        assert extract_tool_call(response) is None

    def test_takes_first_of_multiple_tool_calls(self):
        response = (
            '<tool_call>\n{"name": "shell", "arguments": {"command": "ls"}}\n</tool_call>\n'
            '<tool_call>\n{"name": "shell", "arguments": {"command": "pwd"}}\n</tool_call>'
        )
        result = extract_tool_call(response)
        assert result["arguments"]["command"] == "ls"

    def test_missing_arguments_defaults_to_empty_dict(self):
        response = '<tool_call>\n{"name": "find_files"}\n</tool_call>'
        result = extract_tool_call(response)
        assert result == {"name": "find_files", "arguments": {}}


class TestLooksLikeMalformedToolCall:
    def test_true_when_tag_present_but_unparseable(self):
        response = '<tool_call>\n{"name": "shell", arguments: {}}\n</tool_call>'
        assert looks_like_malformed_tool_call(response) is True

    def test_false_when_no_tag(self):
        assert looks_like_malformed_tool_call("Just a plain final answer.") is False

    def test_false_when_well_formed(self):
        response = '<tool_call>\n{"name": "shell", "arguments": {"command": "ls"}}\n</tool_call>'
        assert looks_like_malformed_tool_call(response) is False


class TestBuildToolResultMessage:
    def test_shape(self):
        msg = build_tool_result_message({"name": "shell", "arguments": {}}, "output text")
        assert msg == {"role": "tool", "content": "output text"}
