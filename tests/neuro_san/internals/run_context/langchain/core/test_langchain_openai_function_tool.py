
# Copyright © 2023-2026 Cognizant Technology Solutions Corp, www.cognizant.com.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# END COPYRIGHT

from typing import Any
from typing import Dict
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

from pydantic import BaseModel

from neuro_san.internals.run_context.langchain.core.langchain_openai_function_tool \
    import LangChainOpenAIFunctionTool
from neuro_san.internals.run_context.langchain.core.langchain_run import LangChainRun
from neuro_san.internals.run_context.langchain.core.tool_spec_error import ToolSpecError
from neuro_san.message.types.agent_tool_result_message import AgentToolResultMessage


class TestLangChainOpenAIFunctionTool(IsolatedAsyncioTestCase):
    """
    Test cases for what _arun() hands back to langchain as the tool output.

    Whatever _arun() returns becomes the ToolMessage content the calling LLM
    sees: langchain passes str and content-block list returns through as-is,
    but falls back to str() for any other object.  Returning a BaseMessage
    would therefore expose its pydantic repr ("content='...'
    additional_kwargs={} ...") to the calling LLM instead of the answer.
    """

    @staticmethod
    def make_tool(run_to_return: LangChainRun = None,
                  exception: Exception = None) -> LangChainOpenAIFunctionTool:
        """
        :param run_to_return: The Run for the mock ToolCaller to hand back
        :param exception: Optional exception for the mock ToolCaller to raise instead
        :return: A minimal LangChainOpenAIFunctionTool wired to the mock ToolCaller
        """
        tool_caller = MagicMock()
        if exception is not None:
            tool_caller.make_tool_function_calls = AsyncMock(side_effect=exception)
        else:
            tool_caller.make_tool_function_calls = AsyncMock(return_value=run_to_return)

        return LangChainOpenAIFunctionTool.model_construct(
            name="test_tool",
            description="a test tool",
            tool_caller=tool_caller)

    async def test_arun_returns_message_content_not_message_object(self):
        """
        The sub-agent's answer must come back as the message content,
        not as the AgentToolResultMessage object itself.
        """
        the_message = AgentToolResultMessage(content="the answer",
                                             tool_result_origin=[{"tool": "test_tool",
                                                                  "instantiation_index": 0}])
        run = LangChainRun("tool_base", [], tool_message=the_message)
        tool = self.make_tool(run_to_return=run)

        result = await tool._arun()   # pylint: disable=protected-access

        self.assertEqual(result, "the answer")
        self.assertIsInstance(result, str)

    async def test_arun_returns_none_when_run_has_no_tool_message(self):
        """
        A Run can legitimately carry no tool message (see submit_tool_outputs()
        when there are no parseable tool outputs). _arun() must not blow up
        dereferencing content on None.
        """
        run = LangChainRun("tool_base", [], tool_message=None)
        tool = self.make_tool(run_to_return=run)

        result = await tool._arun()   # pylint: disable=protected-access

        self.assertIsNone(result)

    async def test_arun_returns_exception_string_on_failure(self):
        """
        Exceptions from the tool call are reported back to the calling LLM
        as their string form so it can verbally recognize the problem.
        """
        tool = self.make_tool(exception=ValueError("something broke"))

        result = await tool._arun()   # pylint: disable=protected-access

        self.assertEqual(result, "something broke")

    def test_from_function_json_without_parameters_builds_empty_args_schema(self):
        """
        An internal tool with no "parameters" block must still get an explicit,
        empty args_schema. Leaving args_schema unset lets langchain auto-derive
        a schema from _arun(*args, **kwargs), which produces an "args" array
        property with no "items" field - Gemini rejects that with
        INVALID_ARGUMENT (see commit 2836c3cf).
        """
        function_json = {
            "name": "date_time",
            "description": "Returns the current date and time."
        }
        tool = LangChainOpenAIFunctionTool.from_function_json(function_json, MagicMock())

        self.assertIsNotNone(tool.args_schema)
        self.assertEqual(len(tool.args_schema.model_fields), 0)

    def test_explicit_null_parameters_builds_explicit_empty_args_schema(self):
        """
        An explicit "parameters": null - expressible in the JSON specs
        external agents send over the network - is normalized to the same
        explicit empty args_schema as a missing parameters block, now that
        the converter honors the DictionaryConverter None -> None contract.
        (External agents get parameters synthesized by
        ensure_external_parameters() before reaching this code; this covers
        every other caller.)
        """
        function_json = {"name": "ext_agent", "description": "d", "parameters": None}
        tool = LangChainOpenAIFunctionTool.from_function_json(function_json, MagicMock())
        self.assertIsNotNone(tool.args_schema)
        self.assertTrue(issubclass(tool.args_schema, BaseModel))

    def test_empty_properties_builds_explicit_empty_args_schema(self) -> None:
        """
        An explicit "parameters": {"type": "object", "properties": {}} block
        representing a zero-argument tool must build an explicit, empty args_schema
        rather than raising a ToolSpecError.
        """
        function_json: Dict[str, Any] = {
            "name": "zero_arg_tool",
            "description": "A tool that takes no arguments.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        }
        tool: LangChainOpenAIFunctionTool = LangChainOpenAIFunctionTool.from_function_json(
            function_json, MagicMock()
        )
        self.assertIsNotNone(tool.args_schema)
        self.assertEqual(len(tool.args_schema.model_fields), 0)

    def test_empty_properties_with_empty_required_builds_explicit_empty_args_schema(self) -> None:
        """
        An explicit parameters block with empty properties and empty required list
        builds an empty args_schema that can be instantiated with no arguments.
        """
        function_json: Dict[str, Any] = {
            "name": "zero_arg_tool_with_required",
            "description": "Zero argument tool with empty required list.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        }
        tool: LangChainOpenAIFunctionTool = LangChainOpenAIFunctionTool.from_function_json(
            function_json, MagicMock()
        )
        self.assertIsNotNone(tool.args_schema)
        self.assertEqual(len(tool.args_schema.model_fields), 0)
        # Verify schema can be instantiated with no arguments
        instance: BaseModel = tool.args_schema()
        self.assertIsNotNone(instance)

    def test_empty_properties_with_unsupported_dialect_key_raises_tool_spec_error(self) -> None:
        """
        A parameters block with empty properties plus an unsupported JSON Schema dialect key
        (e.g. additionalProperties) is rejected as invalid rather than accepted as zero-arg.
        """
        function_json: Dict[str, Any] = {
            "name": "unsupported_dialect_tool",
            "description": "Tool declaring an unsupported schema dialect.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": {"type": "string"},
            },
        }
        with self.assertRaisesRegex(ToolSpecError, "at least one argument dictionary"):
            LangChainOpenAIFunctionTool.from_function_json(function_json, MagicMock())

    def test_non_dict_properties_raises_tool_spec_error(self) -> None:
        """
        A parameters block whose properties field is not a dictionary raises ToolSpecError.
        """
        function_json: Dict[str, Any] = {
            "name": "bad_properties_tool",
            "description": "Tool with non-dict properties.",
            "parameters": {
                "type": "object",
                "properties": ["not", "a", "dict"],
            },
        }
        with self.assertRaisesRegex(ToolSpecError, "needs to have a properties dictionary"):
            LangChainOpenAIFunctionTool.from_function_json(function_json, MagicMock())

    def test_non_dict_parameters_raises_tool_spec_error(self):
        """
        A non-dict "parameters" value follows the invalid-spec error path
        instead of raising a raw AttributeError from parameters.get().
        """
        function_json = {"name": "ext_agent", "description": "d", "parameters": "not-a-dict"}
        with self.assertRaisesRegex(ToolSpecError, "parameters to be a dictionary"):
            LangChainOpenAIFunctionTool.from_function_json(function_json, MagicMock())

    async def test_arun_projects_block_content_answer_to_text(self) -> None:
        """
        A sub-agent answer carrying reasoning + text blocks comes back as its
        text: providers reject reasoning blocks inside a tool result, and the
        reasoning is already preserved in the sub-agent's own journal.
        """
        the_message = AgentToolResultMessage(
            content=[{"type": "reasoning", "reasoning": "hidden"}, {"type": "text", "text": "the answer"}],
            tool_result_origin=[{"tool": "test_tool", "instantiation_index": 0}])
        run = LangChainRun("tool_base", [], tool_message=the_message)
        tool = self.make_tool(run_to_return=run)

        result = await tool._arun()   # pylint: disable=protected-access

        self.assertEqual(result, "the answer")

    async def test_arun_references_data_blocks_in_text(self) -> None:
        """
        A data block in the answer becomes a short reference in the tool result
        rather than vanishing, so an image-only answer is not an empty string.
        """
        the_message = AgentToolResultMessage(
            content=[{"type": "text", "text": "Here is the chart."},
                     {"type": "image", "base64": "AAAA", "mime_type": "image/png"}],
            tool_result_origin=[{"tool": "test_tool", "instantiation_index": 0}])
        run = LangChainRun("tool_base", [], tool_message=the_message)
        tool = self.make_tool(run_to_return=run)

        result = await tool._arun()   # pylint: disable=protected-access

        self.assertEqual(result, "Here is the chart.[image attachment: image/png]")
