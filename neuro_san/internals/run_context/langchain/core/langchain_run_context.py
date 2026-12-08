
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
from typing import List
from typing import Optional
from typing import Union

from json import loads
from json.decoder import JSONDecodeError
from uuid import uuid4

from copy import copy
from logging import Logger
from logging import getLogger

from pydantic_core import ValidationError

from leaf_common.logging.sensitive_logger import SensitiveLogger

from langchain.agents.factory import create_agent
from langchain_core.messages.base import BaseMessage
from langchain_core.messages.human import HumanMessage
from langchain_core.messages.system import SystemMessage
from langchain_core.runnables.base import Runnable
from langchain_core.runnables.base import RunnableSerializable
from langchain_core.runnables.passthrough import RunnablePassthrough
from langchain_core.tools.base import BaseTool

from neuro_san.internals.errors.error_detector import ErrorDetector
from neuro_san.internals.interfaces.agent_tool_factory import AgentToolFactory
from neuro_san.internals.interfaces.context_type_llm_factory import ContextTypeLlmFactory
from neuro_san.internals.interfaces.invocation_context import InvocationContext
from neuro_san.internals.interfaces.lingering_resource import LingeringResource
from neuro_san.internals.interfaces.tracing_context import TracingContext
from neuro_san.internals.journals.journal import Journal
from neuro_san.internals.journals.intercepting_journal import InterceptingJournal
from neuro_san.internals.journals.originating_journal import OriginatingJournal
from neuro_san.internals.journals.origination import Origination
from neuro_san.internals.run_context.interfaces.agent_network_inspector import AgentNetworkInspector
from neuro_san.internals.run_context.interfaces.run import Run
from neuro_san.internals.run_context.interfaces.run_context import RunContext
from neuro_san.internals.run_context.interfaces.tool_caller import ToolCaller
from neuro_san.internals.run_context.langchain.core.base_tool_factory import BaseToolFactory
from neuro_san.internals.run_context.langchain.core.langchain_run import LangChainRun
from neuro_san.internals.run_context.langchain.core.run_context_runnable import RunContextRunnable
from neuro_san.internals.run_context.langchain.core.tool_pairing import ToolPairing
from neuro_san.internals.run_context.langchain.llms.langchain_llm_resources import LangChainLlmResources
from neuro_san.internals.run_context.langchain.middleware.middleware_factory import MiddlewareFactory
from neuro_san.internals.run_context.utils.agent_activation_capsule import AgentActivationCapsule
from neuro_san.internals.run_context.utils.agent_inspector_util import AgentInspectorUtil
from neuro_san.internals.run_context.utils.sly_data_llm_config_util import SlyDataLlmConfigUtil
from neuro_san.message.types.agent_tool_result_message import AgentToolResultMessage
from neuro_san.message.types.base_message_dictionary_converter import BaseMessageDictionaryConverter


# pylint: disable=too-many-instance-attributes,too-many-public-methods
class LangChainRunContext(RunContext):
    """
    LangChain implementation on RunContext interface supporting high-level LLM usage
    This ends up being useful:
        https://python.langchain.com/docs/modules/tools/tools_as_openai_functions/
    Note that "tools" can be just a list of OpenAI functions JSON.
    """

    # pylint: disable=too-many-arguments, too-many-positional-arguments
    def __init__(self, llm_config: Dict[str, Any],
                 parent_run_context: RunContext,
                 tool_caller: ToolCaller,
                 invocation_context: InvocationContext,
                 chat_context: Dict[str, Any],
                 middleware_config: List[Dict[str, Any]] = None,
                 tracing_context: TracingContext = None):
        """
        Constructor

        :param llm_config: The default llm_config to use as an overlay
                            for the tool-specific llm_config
        :param parent_run_context: The parent RunContext that is calling this one. Can be None.
        :param tool_caller: The tool caller to use
        :param invocation_context: The context policy container that pertains to the invocation
                    of the agent.
        :param chat_context: A ChatContext dictionary that contains all the state necessary
                to carry on a previous conversation, possibly from a different server.
        :param middleware_config: An ordered list of middleware configurations
        :param tracing_context: A TracingContext for the request
        """
        self.chat_history: List[BaseMessage] = []
        self.middleware_config: List[Dict[str, Any]] = middleware_config
        self.journal: Journal = None
        self.interceptor: InterceptingJournal = None
        self.llm_resources: LangChainLlmResources = None
        self.agent_chain: Runnable = None

        # This might get modified in create_resources() (for now)
        self.llm_config: Dict[str, Any] = llm_config
        self.run_id_base: str = str(uuid4())

        self.tools: List[BaseTool] = []
        self.error_detector: ErrorDetector = None
        self.recent_human_message: HumanMessage = None
        self.tool_caller: ToolCaller = tool_caller
        self.invocation_context: InvocationContext = invocation_context
        self.chat_context: Dict[str, Any] = chat_context
        self.origin: List[Dict[str, Any]] = []
        # Have we already created resources for this RunContext?
        self.resources_created: bool = False
        # Default logger
        self.logger: Logger = getLogger(self.__class__.__name__)

        # A Placeholder for observabilty-specific tracing objects
        self.tracing_context: TracingContext = tracing_context

        self.capsule: AgentActivationCapsule = None

        # If you add more members here, be sure to clear them out in close_of_work() below.

        # Now that we have initialized all the members, some procedural initialization
        self.create_capsule()
        self.update_from_parent_run_context(parent_run_context)
        self.update_from_chat_context(self.chat_context)

        # Set up so local logging gives origin info.
        if self.origin is not None and len(self.origin) > 0:
            full_name: str = Origination.get_full_name_from_origin(self.origin)
            self.logger = getLogger(full_name)

        if self.invocation_context is not None:
            # Sets up self.journal
            self.update_invocation_context(self.invocation_context)

    def create_capsule(self):
        """
        Create the AgentActivationCapsule
        """
        if self.tool_caller is not None:
            agent_spec: Dict[str, Any] = self.tool_caller.get_agent_tool_spec()
            factory: AgentToolFactory = self.tool_caller.get_tool_factory()
            self.capsule = AgentActivationCapsule(self, agent_spec, factory)
        else:
            # DEF: It's likely that this current arrangement might impede middleware on the front-man
            # to not be able to dynamically call out to other agents in the graph.
            # Need a good example here. Also ConnectifiyReporter would need to be enhanced
            # to look for tools specified in the middleware.
            self.capsule = AgentActivationCapsule(self)

    def update_from_parent_run_context(self, parent_run_context: RunContext):
        """
        Update from parent run context
        :param parent_run_context: The parent RunContext
        """
        if parent_run_context is None:
            return

        # Get other stuff from parent if not specified
        if self.invocation_context is None:
            self.invocation_context = parent_run_context.get_invocation_context()
        if self.chat_context is None:
            self.chat_context = parent_run_context.get_chat_context()

        self.tracing_context = parent_run_context.get_tracing_context().clone()
        parent_origin: List[Dict[str, Any]] = parent_run_context.get_origin()

        # Initialize the origin.
        agent_name: str = self.tool_caller.get_name()
        origination: Origination = self.invocation_context.get_origination()
        self.origin = origination.add_spec_name_to_origin(parent_origin, agent_name)

    def update_from_chat_context(self, chat_context: Dict[str, Any]):
        """
        :param chat_context: A ChatContext dictionary that contains all the state necessary
                to carry on a previous conversation, possibly from a different server.
        """
        self.chat_context = chat_context

        if self.chat_context is None:
            return

        # See if our origin appears in the chat histories.
        # If so, get ours from there.
        empty: List[Any] = []
        chat_histories: List[Dict[str, Any]] = self.chat_context.get("chat_histories", empty)
        our_origin_str: str = Origination.get_full_name_from_origin(self.origin)
        one_chat_history: Dict[str, Any] = None
        for one_chat_history in chat_histories:

            # See if the origin matches our own
            test_origin: List[Dict[str, Any]] = one_chat_history.get("origin", empty)
            test_origin_str: str = Origination.get_full_name_from_origin(test_origin)
            if test_origin_str != our_origin_str:
                continue

            one_messages: List[Dict[str, Any]] = one_chat_history.get("messages", empty)
            if not one_messages:
                # Empty list - Nothing to convert. Use default empty list.
                break

            converter = BaseMessageDictionaryConverter()
            restored: List[Optional[BaseMessage]] = []
            chat_message: Dict[str, Any] = None
            # An entry that cannot be restored or is dropped stays as None, so a tool round ends there.
            for chat_message in one_messages:
                base_message: Optional[BaseMessage] = converter.from_dict(chat_message)
                if isinstance(base_message, SystemMessage):
                    # The agent's instructions are its only system message, and the agent adds
                    # them itself. A system entry in a chat_context is dropped without a log,
                    # since nobody who runs the server can act on it.
                    base_message = None
                restored.append(base_message)

            # A client can send the history back with a tool call or a tool result
            # missing. Only complete pairs go to the model.
            self.chat_history = ToolPairing.complete_pairs(restored)

            # Nothing left to search for
            break

    async def create_resources(self, agent_name: str,
                               instructions: str,
                               assignments: str,
                               tool_names: List[str] = None):
        """
        Creates resources for later use within the RunContext instance.
        Results are stored as a member in this instance for future use.

        Note that even though this method is labeled as async, we don't
        really do any async method calls in here for this implementation.

        :param agent_name: String name of the agent
        :param instructions: string instructions that are used
                    to create the agent
        :param assignments: string assignments of function parameters that are used as input
        :param tool_names: The list of registered tool names to use.
                    Default is None implying no tool is to be called.
        """
        # DEF - Remove the arg if possible
        if self.resources_created:
            # Don't create RunContext resources twice -
            # we could possibly leak some run-time resources.
            return

        _ = agent_name

        full_name: str = Origination.get_full_name_from_origin(self.origin)
        agent_spec: Dict[str, Any] = self.tool_caller.get_agent_tool_spec()

        # Now that we have a name, we can create an ErrorDetector for the output.
        error_formatter_name: str = agent_spec.get("error_formatter")
        error_fragments: List[str] = agent_spec.get("error_fragments")
        self.error_detector = ErrorDetector(full_name,
                                            error_formatter_name=error_formatter_name,
                                            system_error_fragments=["Agent stopped"],
                                            agent_error_fragments=error_fragments)

        if tool_names is not None:
            factory = BaseToolFactory(self.tool_caller, self.invocation_context, self.journal)
            tool_name: str = None
            for tool_name in tool_names:
                tool: Union[BaseTool | List[BaseTool]] = await factory.create_base_tool(tool_name)
                if tool is not None:
                    if isinstance(tool, List):
                        tool_list: List[BaseTool] = tool
                        self.tools.extend(tool_list)
                    else:
                        base_tool: BaseTool = tool
                        self.tools.append(base_tool)

        if not self.chat_history:
            # Write instructions as the first message in the journal.
            # "instructions" is provided to the agent in create_agent() and is not in the chat history.
            await self.journal.write_message(SystemMessage(instructions))

        self.agent_chain = self.create_agent_with_fallbacks(instructions)
        self.resources_created = True

    # pylint: disable=too-many-locals
    def create_agent_with_fallbacks(self, instructions: str) -> Runnable:
        """
        Creates an agent with potential fallback llms to use.
        :param instructions: The instructions to use for the agent
        :return: An Agent (Runnable)
        """
        # Get the factory we will use
        llm_factory: ContextTypeLlmFactory = self.invocation_context.get_llm_factory()
        sly_data: Dict[str, Any] = self.tool_caller.get_sly_data()
        inspector: AgentNetworkInspector = self.tool_caller.get_inspector()
        llm_config_schema: Dict[str, Any] = AgentInspectorUtil.get_llm_config_sly_data_schema(inspector)

        main_llm_resources: LangChainLlmResources | Dict[str, Any] = \
            llm_factory.create_llm_with_fallbacks(self.llm_config, sly_data, llm_config_schema=llm_config_schema)

        if isinstance(main_llm_resources, dict):
            error: str = "No fully-specified LLM found in llm_config or fallbacks."
            error_dict: Dict[str, Any] = main_llm_resources

            required_sly_data: List[str] = error_dict.get("required_sly_data_errors", [])
            if len(required_sly_data) > 0:
                llm_config_util: SlyDataLlmConfigUtil = SlyDataLlmConfigUtil(llm_config_schema)
                error += "\n" + llm_config_util.describe_missing_keys(required_sly_data)

            construction_errors: List[str] = error_dict.get("construction_errors", [])
            if len(construction_errors) > 0:
                error += "\nThe following errors occurred while constructing LLMs:\n"
                error += "\n    ".join(construction_errors) + "\n"

            api_key_errors: List[str] = error_dict.get("api_key_errors", [])
            if len(api_key_errors) > 0:
                error += "\n\nLLM operation for this agent requires at least one LLM provider API key"
                error += " to be set as an environment variable."
                error += "\nThe following errors occurred while looking for LLM API keys:\n"
                error += "\n    ".join(api_key_errors)

                api_key_error: str = None
                for api_key_error in api_key_errors:
                    # Note: We are assuming the errors have already been filtered for
                    # not dispensing secrets with ApiKeyErrorCheck.get_safe_log_message()
                    sensitive_logger = SensitiveLogger(self.logger)
                    sensitive_logger.error("API KEY error detected: %s", api_key_error)

            raise ValueError(error)

        self.llm_resources = main_llm_resources
        agent: Runnable = self.create_agent(instructions, self.llm_resources.get_model())

        return agent

    def create_agent(self, instructions: str, llm: RunnableSerializable) -> Runnable:
        """
        Creates an agent.
        :param instructions: The instructions to use for the agent
        :param llm: The RunnableSerializable model to use for the agent
        :return: An Agent (Runnable)
        """

        # Create any middleware instances that were specified, in the order they were specified.
        # This will be None for most simple situations.
        middleware_factory = MiddlewareFactory(self.invocation_context, self.origin, self.chat_history, self.capsule)
        sly_data: Dict[str, Any] = self.tool_caller.get_sly_data()

        # middleware is a list of AgentMiddleware instances, perhaps empty.
        # checkpointer is an opaque object native to langchain.
        middleware, checkpointer = middleware_factory.create_agent_middleware(self.middleware_config, sly_data)
        # Copy the base tools so appending provider-native tool dictionaries below
        # does not mutate self.tools, which outlives this agent creation.
        agent_tools: List[Any] = list(self.tools)
        provider_tools: List[Any] = self.llm_config.get("provider_tools")
        if provider_tools is not None:
            agent_tools.extend(provider_tools)

        return create_agent(
            model=llm,
            tools=agent_tools,
            middleware=middleware,
            checkpointer=checkpointer,
            system_prompt=instructions,
        )

    async def submit_message(self, user_message: str) -> Run:
        """
        Submits a message to the model used by this instance.

        Note that even though this method is labeled as async, we don't
        really do any async method calls in here for this implementation.

        :param user_message: The message to submit
        :return: The run which is processing the agent's message
        """
        # Contruct a human message out of the text of the user message
        # Don't add this to the chat history yet.
        try:
            self.recent_human_message = HumanMessage(user_message)
        except ValidationError as exception:
            full_name: str = Origination.get_full_name_from_origin(self.origin)
            message: str = f"ValidationError in {full_name} with message: {user_message}"
            raise ValueError(message) from exception

        # Create a run to return
        run: Run = LangChainRun(self.run_id_base, self.chat_history)
        return run

    async def wait_on_run(self, run: Run, journal: Journal = None) -> Run:
        """
        Loops on the given run's status for model invokation.

        This truly is an asynchronous method.

        :param run: The run to wait on
        :param journal: The Journal which captures the "thinking" messages.
        :return: An potentially updated run
        """
        _ = run, journal

        # Chat history is updated in write_message() below, so to save on
        # some tokens, make a shallow copy of it here as we send it to the LLM
        previous_chat_history: List[BaseMessage] = copy(self.chat_history)

        inputs: Dict[str, Any] = {
            # All agents have a "messages" field, which is a list of messages.
            # To invoke the agent, pass a new list containing the previous chat history
            # along with the new user message.
            # https://docs.langchain.com/oss/python/langchain/agents#invocation
            "messages": previous_chat_history + [self.recent_human_message]
        }

        # Chat history is updated in write_message
        await self.journal.write_message(self.recent_human_message)

        use_run: Run = LangChainRun(self.run_id_base, self.chat_history)
        session_id: str = use_run.get_id()

        runnable = RunContextRunnable(agent_chain=self.agent_chain,
                                      primary_llm=self.llm_resources.get_model(),
                                      invocation_context=self.invocation_context,
                                      journal=self.journal,
                                      chat_history=self.chat_history,
                                      interceptor=self.interceptor,
                                      origin=self.origin,
                                      tool_caller=self.tool_caller,
                                      error_detector=self.error_detector,
                                      session_id=session_id,
                                      tracing_context=self.tracing_context,
                                      llm_config=self.llm_config)
        runnable_config: Dict[str, Any] = runnable.prepare_runnable_config(session_id=session_id,
                                                                           use_run_name=True)

        # This needs to be run as a chain otherwise LangSmith will pick up two
        # trace names for the same request.
        chain: Runnable = RunnablePassthrough() | runnable

        await chain.ainvoke(input=inputs, config=runnable_config)

        return use_run

    async def get_response(self) -> List[BaseMessage]:
        """
        :return: The list of messages from the instance's thread.
        """
        # Not sure if this is the right thing, as this will be langchain-y stuff.
        return self.chat_history

    async def submit_tool_outputs(self, run: Run, tool_outputs: List[Dict[str, Any]]) -> Run:
        """
        :param run: The Run handling the execution of the agent
        :param tool_outputs: The tool outputs to submit
                The component dictionaries can have the following keys:
                    "origin"        A List of origin dictionaries indicating the origin of the run.
                    "output"        A string representing the output of the tool call
                    "sly_data"      Optional sly_data dictionary that might have returned from an external tool.
                    "tool_call_id"  neuro-san's own string id for the tool call, not the id the model
                                    gave it. The chat history pairs calls and results by the model's id.
        :return: A potentially updated run handle
        """
        _ = run
        tool_message: BaseMessage = None
        if tool_outputs is not None and len(tool_outputs) > 0:
            tool_output: Dict[str, Any] = None
            for tool_output in tool_outputs:
                tool_message = self.parse_tool_output(tool_output)
                if tool_message is not None:
                    # Write the tool message to the journal.
                    # The chat history is not updated here. After each step of the agent graph,
                    # ToolExchangeRecorder.record_tool_exchange() adds the tool call and its result as a pair.
                    await self.journal.write_message(tool_message)

        # Create a run to return
        use_run: Run = LangChainRun(self.run_id_base, self.chat_history, tool_message=tool_message)
        return use_run

    def parse_tool_output(self, tool_output: Dict[str, Any]) -> BaseMessage:
        """
        Parse a single tool_output dictionary for its results
        :return: A message representing the output from the tool.
        """

        # Get a Message for each output and add to the chat history.
        # Assuming dictionary
        tool_chat_list_string: Any = tool_output.get("output", None)
        if tool_chat_list_string is None:
            # Dunno what to do with None tool output
            return None
        if isinstance(tool_chat_list_string, tuple):
            # Sometimes output comes back as a tuple.
            # The output we want is the first element of the tuple.
            tool_chat_list_string = tool_chat_list_string[0]

        tool_message: BaseMessage = None
        output_origin: List[Dict[str, Any]] = tool_output.get("origin")
        handled: bool = False
        if isinstance(tool_chat_list_string, str):
            # Sometimes output comes back as a list.
            # The output we want is the first element of the list.
            tool_message = self.parse_tool_chat_list_string(tool_chat_list_string, output_origin)
            handled = True

        elif isinstance(tool_chat_list_string, BaseMessage):
            tool_message = AgentToolResultMessage(content=tool_chat_list_string.content,
                                                  tool_result_origin=output_origin)
            handled = True

        elif isinstance(tool_chat_list_string, list):
            last_item: Any = tool_chat_list_string[-1]
            if isinstance(last_item, BaseMessage):
                # Always take the last element of the list as the answer to the tool output
                last_message: BaseMessage = tool_chat_list_string[-1]
                tool_message = AgentToolResultMessage(content=last_message.content,
                                                      tool_result_origin=output_origin)
                handled = True
        if not handled:
            self.logger.warning("Dunno what to do with %s tool output %s",
                                str(tool_chat_list_string.__class__.__name__),
                                str(tool_chat_list_string))
            return None

        # Integrate any sly data
        tool_sly_data: Dict[str, Any] = tool_output.get("sly_data")
        if tool_sly_data and tool_sly_data != self.tool_caller.get_sly_data():
            # We have sly data from the tool output that is not the same as our own
            # and it has data in it.  Integrate that.
            # It's possible we might need to run a SlyDataRedactor against from_download.sly_data on this.
            self.tool_caller.get_sly_data().update(tool_sly_data)

        return tool_message

    def parse_tool_chat_list_string(self, tool_chat_list_string: str, origin: List[Dict[str, Any]]) -> BaseMessage:
        """
        Parse a tool output string into a list of messages
        :param tool_chat_list_string: The string to parse
        :param origin: The origin of the tool
        :return: A list of messages representing the output from the tool.
        """

        # Remove bracketing quotes from within the string
        while (tool_chat_list_string[0] == '"' and tool_chat_list_string[-1] == '"') or \
              (tool_chat_list_string[0] == "'" and tool_chat_list_string[-1] == "'"):
            tool_chat_list_string = tool_chat_list_string[1:-1]

        # Remove escaping
        intermediate_tool_chat_list_string: str = tool_chat_list_string.replace('\\"', '"')
        # Put back some escaping of double quotes in messages that are not json.
        # We have to do this because gpt-4o seems to not like json braces in its
        # input, but now we have to deal with the consequences in the output.
        # See ArgumentAssigner.get_args_value_as_string().
        use_tool_chat_list_string: str = intermediate_tool_chat_list_string.replace('\\"', '\\\\\"')

        # Decode the JSON in that string now.
        tool_chat_list: List[Dict[str, Any]] = None
        try:
            tool_chat_list = loads(use_tool_chat_list_string)
        except JSONDecodeError as exception:
            sensitive_logger = SensitiveLogger(self.logger)
            sensitive_logger.error("Exception: %s parsing %s", str(exception), str(use_tool_chat_list_string))
            raise exception

        # The tool_output seems to contain the entire chat history of
        # the call to the tool. For now just take the last one as the answer.
        tool_result_dict: Dict[str, Any] = tool_chat_list[-1]

        # Turn that guy into a BaseMessage
        # You might expect that this should be a ToolMessage, but making that
        # kind of conversion at this point runs into problems with OpenAI models
        # that process them.  So, to make things continue to work, report the
        # content as an AI message - as if the bot came up with the answer itself.
        tool_message: BaseMessage = AgentToolResultMessage(content=tool_result_dict.get("content"),
                                                           tool_result_origin=origin)

        return tool_message

    async def close_of_request(self, parent_resource: LingeringResource = None):
        """
        Release resources owned by this context when the request is complete.
        This can happen earlier than when the work is complete.

        :param parent_resource: parent resource, if any
        """
        # Nothing to release here: everything this context owns is released in close_of_work().

    async def close_of_work(self, parent_resource: RunContext = None):
        """
        Release resources owned by this context when the work is all done.
        This can happen later than when the request is complete.

        :param parent_resource: parent resource, if any
        """
        # Release model related resources:
        if self.llm_resources:
            await self.llm_resources.close_of_work()

        if self.capsule:
            await self.capsule.close_of_work()

        # In order of appearance from the constructor

        self.chat_history = []
        self.middleware_config = None
        self.journal = None
        self.interceptor = None
        self.llm_resources = None
        self.agent_chain = None
        self.llm_config = None
        self.run_id_base = None
        self.tools = []
        self.error_detector = None
        self.recent_human_message = None
        self.tool_caller = None
        # invocation_context comes from the caller
        self.chat_context = None
        self.origin = []
        self.resources_created = False
        self.tracing_context = None
        # Don't need to clear logger
        self.capsule = None

    def get_agent_tool_spec(self) -> Dict[str, Any]:
        """
        :return: the dictionary describing the data-driven agent
        """
        if self.tool_caller is None:
            return None

        return self.tool_caller.get_agent_tool_spec()

    def get_invocation_context(self) -> InvocationContext:
        """
        :return: The InvocationContext policy container that pertains to the invocation
                    of the agent.
        """
        return self.invocation_context

    def get_chat_context(self) -> Dict[str, Any]:
        """
        :return: A ChatContext dictionary that contains all the state necessary
                to carry on a previous conversation, possibly from a different server.
                Can be None when a new conversation has been started.
        """
        return self.chat_context

    def get_origin(self) -> List[Dict[str, Any]]:
        """
        :return: A List of origin dictionaries indicating the origin of the run.
                The origin can be considered a path to the original call to the front-man.
                Origin dictionaries themselves each have the following keys:
                    "tool"                  The string name of the tool in the spec
                    "instantiation_index"   An integer indicating which incarnation
                                            of the tool is being dealt with.
        """
        return self.origin

    def update_invocation_context(self, invocation_context: InvocationContext):
        """
        Update internal state based on the InvocationContext instance passed in.
        :param invocation_context: The context policy container that pertains to the invocation
        """
        old_interceptor: InterceptingJournal = self.interceptor
        self.invocation_context = invocation_context

        # Make a nested chain where each journal is wrapped by the next
        base_journal: Journal = self.invocation_context.get_journal()
        self.interceptor = InterceptingJournal(wrapped_journal=base_journal, origin=self.origin)

        # The SystemMessage has already been written to the journal
        # need to transfer it over when this shift happens.
        if old_interceptor is not None:
            message: BaseMessage = None
            for message in old_interceptor.get_messages():
                self.interceptor.write_unwrapped_message(message, self.origin)
        self.journal = OriginatingJournal(self.interceptor, self.origin, self.chat_history)

    def get_journal(self) -> Journal:
        """
        :return: The Journal associated with the instance
        """
        return self.journal

    def get_tracing_context(self) -> TracingContext:
        """
        :return: The TracingContext associated with the instance
        """
        return self.tracing_context

    def get_activation_capsule(self) -> AgentActivationCapsule:
        """
        :return: The AgentActivationCapsule associated with the instance
        """
        return self.capsule
