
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
from __future__ import annotations

from typing import Any
from typing import Dict
from typing import Optional
from typing import Type

from logging import getLogger
from logging import Logger
from traceback import format_exc

from pydantic_core import ValidationError
from langchain_core.messages.base import BaseMessage
from langchain_core.tools import BaseTool

from leaf_common.logging.sensitive_logger import SensitiveLogger

from neuro_san.internals.run_context.interfaces.run import Run
from neuro_san.internals.run_context.interfaces.tool_caller import ToolCaller
from neuro_san.internals.run_context.langchain.core.langchain_run import LangChainRun
from neuro_san.internals.run_context.langchain.core.base_model_dictionary_converter import BaseModelDictionaryConverter
from neuro_san.internals.run_context.langchain.core.pydantic_argument_dictionary_converter \
    import PydanticArgumentDictionaryConverter
from neuro_san.internals.run_context.langchain.core.tool_spec_error import ToolSpecError
from neuro_san.internals.utils.external_agent_parsing import ExternalAgentParsing
from neuro_san.message.utils.content_utils import ContentUtils


class LangChainOpenAIFunctionTool(BaseTool):
    """
    Class which represents an OpenAI Function as a langchain BaseTool.
    This is intended to partly be the reverse of format_tool_to_openai_function()

    This might seem antithetical as this just gets converted back
    to OpenAI function JSON in the langchain internals, but the idea
    is to have something at a higher level that plays well with
    the langchain Agent infrastructure.

    When this Tool's _arun() gets called, this allows the
    CallingTool (as ToolCaller) to set up other instances
    of LLM/Agent/AgentExecutor/RunContext to handle the tool call
    within that new context, but still within the async method chain.
    """

    # Declarations of member variables here satisfy Pydantic style,
    # which is a type validator that langchain is based on which
    # is able to use JSON schema definitions to validate fields.
    #
    # Also note that the function_json has to satisfy the non-optional
    # schema spec of this object. That is it needs "name" and "description"
    # as keys. "parameters" is optional.

    # This group of member variables are required in OpenAI function definitions
    name: str
    description: str

    # All the other "member" variables assigned below are typed as
    # "Optional" so that we can have this class function as we like.

    parameters: Optional[Dict[str, Any]] = None

    # This guy is required to satisfy langchain internals.
    # See comment near assignment in from_function_json() below.
    args_schema: Optional[Type[BaseTool]] = None

    # The actual schema we want to report
    function_json: Optional[Dict[str, Any]] = None

    tool_caller: Optional[ToolCaller] = None

    invocation: Optional[str] = None

    @staticmethod
    def verify_function_json(function_json: Dict[str, Any]):
        """
        Checks that a function json can be turned into a tool.

        :param function_json: The function json description of the tool.
            Must have at least:
                * A name
                * A description
            A parameters dictionary is optional. A non-empty one needs a type
            and a properties dictionary, which may be empty for a zero-argument tool.
        :raises ToolSpecError: When the name or the description is missing,
            or the parameters are malformed
        """
        message: str = ""
        name: str = function_json.get("name")
        if name is None:
            message = "function dictionary has no 'name' defined."
            raise ToolSpecError(message)

        if function_json.get("description") is None:
            message = f"Function for {name} has no description.\n"

        parameters: Dict[str, Any] = function_json.get("parameters")
        if parameters is not None and not isinstance(parameters, Dict):
            # Validate the container itself before reading its keys below, so a
            # malformed spec follows the same invalid-spec error path as the
            # other problems here instead of raising a raw AttributeError.
            message = f"Function for {name} needs its parameters to be a dictionary, " \
                      f"got {type(parameters).__name__}.\n"
        elif parameters:
            if parameters.get("type") is None:
                message = f"Function for {name} needs to have a parameters.type set to 'object'.\n"
            properties: Dict[str, Any] = parameters.get("properties")
            if properties is None or not isinstance(properties, Dict):
                message = f"Function for {name} needs to have a properties dictionary as part of its parameters.\n"
            elif len(properties.keys()) == 0 and not {"type", "properties", "required"}.issuperset(parameters.keys()):
                # Genuine zero-argument tools declare only type/properties/(optional required)
                # with an empty properties dict. A parameters block carrying other schema keys
                # (e.g. additionalProperties, anyOf, $ref) alongside empty properties is a
                # declared contract in an unsupported dialect and must still be rejected.
                message = f"Function for {name} needs to have at least one argument dictionary in its properties.\n"

        if len(message) > 0:
            message += """
This most often happens when calling an /external agent for the first time
and the front man in the hocon file for the agent network has no usable description,
either top-level or in its function definition, or has malformed function parameters.
"""
            raise ToolSpecError(message)

    @staticmethod
    def from_function_json(function_json: Dict[str, Any],
                           tool_caller: ToolCaller) \
            -> LangChainOpenAIFunctionTool:
        """
        Creates an instance of this tool from prepared OpenAI Function JSON.
        """
        # This first call populates the name, description and parameters
        # members of this BaseTool implementation so that it satisfies
        # the actual description of the function_json that we expect to
        # be passed in which we expect to conform to an OpenAI function.
        # definition.
        LangChainOpenAIFunctionTool.verify_function_json(function_json)
        tool: LangChainOpenAIFunctionTool = None
        try:
            tool = LangChainOpenAIFunctionTool(**function_json)
        except ValidationError as exception:
            message: str = f"""
Could not create tool to call extenal agent {function_json.get("name")}.
It's function_json is described thusly:
{function_json}
"""
            raise ToolSpecError(message) from exception

        # Check for external tools.
        name: str = function_json.get("name")
        if ExternalAgentParsing.is_external_agent(name):
            tool.name = ExternalAgentParsing.get_safe_agent_name(name)

        # These next post-assignments satisfy the requirements of
        # convert_pydantic_to_openai_function() in that it wants to call
        # our schema() method to find out the function_json.
        use_function_json: Dict[str, Any] = function_json.get("parameters", function_json)
        tool.function_json = use_function_json

        # Langchain tools really prefer statically defined functions.
        # They are able to use some pretty fancy annotations and pydantic in order
        # to glean the function arguments and their types. We need more dynamism, though.
        #
        # The langchain_core BaseTool code for get_input_schema() expects there
        # to be an args_schema member which should be a pydantic BaseModel
        # for the objects that are passed as arguments.
        #
        # Always build an explicit args_schema from the OpenAI function spec.
        # When no "parameters" block is declared, feed an empty dict to the
        # converter so it produces an empty pydantic BaseModel. Without this,
        # langchain's BaseTool auto-derives a schema from _arun(*args, **kwargs)
        # which emits a property named "args" of type "array" with no "items"
        # field — Gemini rejects that with INVALID_ARGUMENT. It's kind of a
        # shame because this is just going to get converted back to an OpenAI
        # function again later on in langchain agent-land.
        converter = BaseModelDictionaryConverter("parameters")
        schema_source: Dict[str, Any] = use_function_json if use_function_json != function_json else {}
        if schema_source is None:
            # An explicit "parameters": null (expressible in the JSON specs
            # external agents send over the network) must still produce an
            # explicit empty args_schema: from_dict(None) honors the
            # DictionaryConverter None -> None contract, and a None
            # args_schema would re-enable the langchain schema inference
            # this block exists to avoid.
            schema_source = {}
        tool.args_schema = converter.from_dict(schema_source)

        tool.tool_caller = tool_caller

        return tool

    def _run(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def _arun(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Comment from lanchain's BaseTool:
        Use the tool.

        Add run_manager: Optional[AsyncCallbackManagerForToolRun] = None
        to child implementations to enable tracing,

        Commentary:

        This method actually does the work when the tool is called
        via the AgentExecutor framework.
        It uses the tool_caller member as a basis to call the
        make_tool_function_calls() method. That guy
        is going to go through all the impending calls to Tools
        and do them all in a separate AgentExecutor context.
        Since this method is a langchain "a" method, all of these
        calls to another llm/agent instance happen asynchronously.
        ("a" is for asynchronous).

        :return: The text of the BaseMessage that tells us the "answer"
                 from the tool. Block content is projected to text
                 (data blocks become a short reference) so the calling LLM's
                 tool result never carries reasoning or data blocks.
                 Can be None if the tool produced no message.
                 On failure, returns the string form of the exception so the
                 calling LLM can verbally recognize the problem.
        """
        run: Run = None
        try:
            # Use the CallingTool/tool_caller to invoke
            # its other tools within the context of other llm/agent/tool
            # instances.

            # When passing along the arguments, convert any pydantic-created objects
            # into dictionaries before passing them along, no matter how deep in an
            # object/dictionary hierarchy they may be.
            converter = PydanticArgumentDictionaryConverter()
            kwargs = converter.to_dict(kwargs)

            initial_run = LangChainRun("tool_base", [""], self.name, kwargs, invocation=self.invocation)
            run = await self.tool_caller.make_tool_function_calls(initial_run)

        # pylint: disable=broad-exception-caught
        except Exception as exception:
            # Report the exception, but return exception as value from function.
            # This actually allows LLMs to recognize that something is wrong
            # and verbally report on that.
            logger: Logger = getLogger(self.__class__.__name__)
            sensitive_logger = SensitiveLogger(logger)

            # CheckMarx false-positive for Information Exposure Through an Error Message
            # We specifically use the SensitiveLogger instance to log the message.
            # This allows for a hardened server to turn off logging of this information
            # by setting the env var LEAF_LOG_SENSITIVE to "false", while still allowing
            # developers to see the error message.
            sensitive_logger.error("Tool._arun() got Exception: %s", str(exception))
            sensitive_logger.error(format_exc())
            run = None
            return str(exception)

        # Assume the answer is latest tool message in the Run.
        the_answer: BaseMessage = run.get_tool_message()
        if the_answer is None:
            return None

        # Return the message's text rather than the message object itself.
        # Langchain passes str (and content-block list) tool returns through
        # to the calling LLM's ToolMessage as-is, but falls back to str() for
        # any other object - which for a BaseMessage is its pydantic repr
        # ("content='...' additional_kwargs={} ..."), not the answer.
        # The answer comes out of the sub-agent's chat history, whose copies
        # are already text-projected (see OriginatingJournal.write_message),
        # so this projection is an identity today. It stays as the guard for
        # this boundary: a reasoning or data block inside a tool result is
        # rejected by providers, and the blocks are already preserved in the
        # sub-agent's own journal.
        return ContentUtils.history_safe_text(the_answer)
