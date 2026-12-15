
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
from typing import AsyncGenerator
from typing import Tuple

import contextlib
import json
import uuid

from janus import Queue

from leaf_common.asyncio.asyncio_executor import AsyncioExecutor
from leaf_common.asyncio.asyncio_executor_pool import AsyncioExecutorPool
from leaf_common.parsers.dictionary_extractor import DictionaryExtractor
from leaf_common.utils.atomic_counter import AtomicCounter

from neuro_san.interfaces.reservationist import Reservationist
from neuro_san.internals.chat.async_collating_queue import AsyncCollatingQueue
from neuro_san.internals.graph.registry.agent_network import AgentNetwork
from neuro_san.internals.graph.utils.allow_util import AllowUtil
from neuro_san.internals.graph.utils.invocation_util import InvocationUtil
from neuro_san.internals.interfaces.agent_network_provider import AgentNetworkProvider
from neuro_san.internals.interfaces.context_type_toolbox_factory import ContextTypeToolboxFactory
from neuro_san.internals.interfaces.context_type_llm_factory import ContextTypeLlmFactory
from neuro_san.internals.run_context.factory.master_toolbox_factory import MasterToolboxFactory
from neuro_san.internals.run_context.factory.master_llm_factory import MasterLlmFactory
from neuro_san.service.generic.service_agent_reservationist import ServiceAgentReservationist
from neuro_san.service.generic.agent_server_logging import AgentServerLogging
from neuro_san.service.generic.chat_message_converter import ChatMessageConverter
from neuro_san.service.interfaces.event_loop_logger import EventLoopLogger
from neuro_san.service.interfaces.server_context_lite import ServerContextLite
from neuro_san.session.async_direct_agent_session import AsyncDirectAgentSession
from neuro_san.session.external_agent_session_factory import ExternalAgentSessionFactory
from neuro_san.session.session_invocation_context import SessionInvocationContext

# A list of methods to not log requests for
# Some of these can be way too chatty
DO_NOT_LOG_REQUESTS = [
]


# pylint: disable=too-many-instance-attributes
class AsyncAgentService:
    """
    A base implementation of the Neuro-San Async Agent Service,
    independent of target transport protocol.
    """

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __init__(self,
                 request_logger: EventLoopLogger,
                 security_cfg: Dict[str, Any],
                 agent_name: str,
                 agent_network_provider: AgentNetworkProvider,
                 server_logging: AgentServerLogging,
                 server_context: ServerContextLite):
        """
        :param request_logger: The instance of the EventLoopLogger that helps
                        log information from running event loop
        :param security_cfg: A dictionary of parameters used to
                        secure the TLS and the authentication of the gRPC
                        connection.  Supplying this implies use of a secure
                        GRPC Channel.  If None, uses insecure channel.
        :param agent_name: The agent name for the service
        :param agent_network_provider: The AgentNetworkProvider to use for the session.
        :param server_logging: An AgentServerLogging instance initialized so that
                        spawned asynchronous threads can also properly initialize
                        their logging.
        :param server_context: The ServerContext holding global-ish state
        """
        self.request_logger = request_logger
        self.security_cfg = security_cfg
        self.server_logging: AgentServerLogging = server_logging

        # Stuff needed for ServiceAgentReservationist
        self.queues: Queue[AsyncCollatingQueue] = server_context.get_queues()

        self.agent_network_provider: AgentNetworkProvider = agent_network_provider
        self.agent_name: str = agent_name
        self.request_counter = AtomicCounter()
        self.port: int = server_context.get_server_port()

        self.async_executor_pool: AsyncioExecutorPool = server_context.get_executor_pool()
        self.event_work_queue: AsyncCollatingQueue = server_context.get_event_work_queue()
        self.network_storage_dict: Dict[str, Any] = server_context.get_network_storage_dict()

        self.reload_factories()

    def reload_factories(self):
        """
        Reloads the LLM and Toolbox factories from the agent network config.
        This method is called in the constructor,
        and also whenever our underlying agent network and its configuration can change.
        """
        agent_network: AgentNetwork = self.agent_network_provider.get_agent_network()
        config: Dict[str, Any] = agent_network.get_config()
        llm_factory: ContextTypeLlmFactory = MasterLlmFactory.create_llm_factory(config)
        toolbox_factory: ContextTypeToolboxFactory = MasterToolboxFactory.create_toolbox_factory(config)

        # Load once, before publishing to the fields that request paths read,
        # so no request can ever see an unloaded factory.
        llm_factory.load()
        toolbox_factory.load()

        self.llm_factory: ContextTypeLlmFactory = llm_factory
        self.toolbox_factory: ContextTypeToolboxFactory = toolbox_factory

    def get_agent_network(self) -> AgentNetwork:
        """
        :return: The agent network for this service
        """
        return self.agent_network_provider.get_agent_network()

    def get_request_count(self) -> int:
        """
        :return: The number of currently active requests
        """
        return self.request_counter.get_count()

    def get_request_timeout_seconds(self) -> float:
        """
        :return: The request timeout in seconds for this service;
        """
        return self.agent_network_provider.get_agent_network().get_request_timeout_seconds()

    def is_mcp_tool(self) -> bool:
        """
        :return: True if the agent served by this service is an MCP tool
        """
        return self.agent_network_provider.get_agent_network().is_mcp_tool()

    async def function(self, request_dict: Dict[str, Any],
                       request_metadata: Dict[str, Any]) \
            -> Dict[str, Any]:
        """
        Allows a client to get the outward-facing function for the agent
        served by this service.

        :param request_dict: a FunctionRequest dictionary
        :param request_metadata: request metadata
        :return: a FunctionResponse dictionary
        """
        self.request_counter.increment()
        do_log: bool = "Function" not in DO_NOT_LOG_REQUESTS
        log_marker: str = "function request"
        metadata: Dict[str, str] = {
            "request_id": f"server-{uuid.uuid4()}"
        }
        metadata.update(request_metadata)
        if do_log:
            self.request_logger.info(
                metadata,
                "Received a %s request for %s",
                f"{self.agent_name}.Function", log_marker)

        # Delegate to Direct*Session
        agent_network: AgentNetwork = self.agent_network_provider.get_agent_network()
        session: AsyncDirectAgentSession =\
            AsyncDirectAgentSession(
                agent_network=agent_network,
                invocation_context=None,
                metadata=metadata,
                security_cfg=self.security_cfg)
        response_dict = await session.function(request_dict)

        if do_log:
            self.request_logger.info(
                metadata,
                "Done with %s request for %s",
                f"{self.agent_name}.Function", log_marker)

        self.request_counter.decrement()
        return response_dict

    async def connectivity(self, request_dict: Dict[str, Any],
                           request_metadata: Dict[str, Any]) \
            -> Dict[str, Any]:
        """
        Allows a client to get connectivity information for the agent
        served by this service.

        :param request_dict: a ChatRequest dictionary
        :param request_metadata: request metadata
        :return: a ConnectivityResponse dictionary
        """
        self.request_counter.increment()
        do_log: bool = "Connectivity" not in DO_NOT_LOG_REQUESTS
        log_marker: str = "connectivity request"
        metadata: Dict[str, str] = {
            "request_id": f"server-{uuid.uuid4()}"
        }
        metadata.update(request_metadata)

        if do_log:
            self.request_logger.info(
                metadata,
                "Received a %s request for %s",
                f"{self.agent_name}.Connectivity", log_marker)

        # Delegate to Direct*Session
        agent_network: AgentNetwork = self.agent_network_provider.get_agent_network()
        # Pass the toolbox factory that was created and loaded once at service
        # construction, so connectivity reporting does not re-read toolbox
        # info files on every request.
        session: AsyncDirectAgentSession =\
            AsyncDirectAgentSession(
                agent_network=agent_network,
                invocation_context=None,
                metadata=metadata,
                security_cfg=self.security_cfg,
                toolbox_factory=self.toolbox_factory)
        response_dict = await session.connectivity(request_dict)

        if do_log:
            self.request_logger.info(
                metadata,
                "Done with %s request for %s",
                f"{self.agent_name}.Connectivity", log_marker)

        self.request_counter.decrement()
        return response_dict

    async def streaming_chat(self, request_dict: Dict[str, Any],
                             request_metadata: Dict[str, Any],
                             asyncio_executor: AsyncioExecutor = None) \
            -> AsyncGenerator[Dict[str, Any], None]:
        """
        Initiates or continues the agent chat with the session_id
        context in the request.

        This is a thin composition of prepare_streaming_chat() (synchronous setup)
        and consume_streaming_chat() (the async streaming loop), driven back-to-back
        on the caller's event loop. Callers that want to run the streaming loop on a
        different event loop from the setup (e.g. the HTTP handler, which keeps setup
        on the Tornado loop but drives consumption on the executor loop) should call
        those two methods directly instead of this convenience wrapper.

        :param request_dict: a ChatRequest dictionary
        :param request_metadata: request metadata
        :param asyncio_executor: An optional AsyncioExecutor to run this request's work on.
                        When None (the default), one is obtained from the pool and returned
                        to it when done - this preserves the behavior for all existing callers.
                        When provided, it is injected into the SessionInvocationContext and
                        the caller owns its lifecycle.
        :return: an iterator for (eventually) returned responses dictionaries
        """
        invocation_context, response_dict_generator, metadata, do_log, log_marker = \
            self.prepare_streaming_chat(request_dict, request_metadata, asyncio_executor)
        async for response_dict in self.consume_streaming_chat(
                request_dict, invocation_context, response_dict_generator, metadata, do_log, log_marker):
            yield response_dict

    # pylint: disable=too-many-locals
    def prepare_streaming_chat(self, request_dict: Dict[str, Any],
                               request_metadata: Dict[str, Any],
                               asyncio_executor: AsyncioExecutor = None) \
            -> Tuple[SessionInvocationContext, AsyncGenerator[Dict[str, Any], None], Dict[str, str], bool, str]:
        """
        Synchronous setup for a streaming chat request: increments the request counter,
        builds the SessionInvocationContext and the underlying session, and returns the
        raw response generator plus the logging state the consume step needs.

        This method contains no awaits and must be called from a thread that is NOT the
        injected executor's own loop thread, because SessionInvocationContext.start()
        performs a blocking initialize() wait against that loop.

        :param request_dict: a ChatRequest dictionary
        :param request_metadata: request metadata
        :param asyncio_executor: An optional AsyncioExecutor to inject (see streaming_chat()).
        :return: A tuple of
                 (invocation_context, response_dict_generator, metadata, do_log, log_marker)
        """
        self.request_counter.increment()
        user_text: str = request_dict.get("user_message", {}).get("text", "")
        do_log: bool = "StreamingChat" not in DO_NOT_LOG_REQUESTS

        log_marker: str = self.server_logging.redact_per_env_var(
            user_text, "service.logging.AGENT_REQUEST_LOGGING_INPUT_SLICE")
        metadata: Dict[str, str] = {
            "request_id": f"server-{uuid.uuid4()}"
        }
        metadata.update(request_metadata)

        if do_log:
            self.request_logger.info(
                metadata,
                "Received a %s request for %s",
                f"{self.agent_name}.StreamingChat", log_marker)

        # Determine the effective invocation
        agent_network: AgentNetwork = self.agent_network_provider.get_agent_network()
        effective_invocation: str = InvocationUtil.get_effective_invocation(agent_network, request_dict)

        # Create a reservationist for the occasion
        reservationist: Reservationist = None
        if self.queues is not None and AllowUtil.is_allowed(agent_network, "reservations", ["middleware"]):
            reservationist = ServiceAgentReservationist()
            self.queues.sync_q.put(reservationist.get_queue())

        # Prepare
        factory = ExternalAgentSessionFactory(use_direct=True, network_storage_dict=self.network_storage_dict)
        invocation_context = SessionInvocationContext(
            self.agent_name,
            factory,
            self.async_executor_pool,
            self.llm_factory,
            self.toolbox_factory,
            metadata,
            reservationist,
            self.port,
            effective_invocation=effective_invocation,
            event_work_queue=self.event_work_queue,
            asyncio_executor=asyncio_executor)
        invocation_context.start()

        # Set up logging inside async thread
        # Prefer any request_id from the client over what we generated on the server.
        executor: AsyncioExecutor = invocation_context.get_asyncio_executor()
        _ = executor.submit(None, self.server_logging.setup_logging, metadata, metadata.get("request_id"))

        # Delegate to Direct*Session
        session: AsyncDirectAgentSession =\
            AsyncDirectAgentSession(
                agent_network=agent_network,
                invocation_context=invocation_context,
                metadata=metadata,
                security_cfg=self.security_cfg)
        # Get our args in order to pass to transport-agnostic session level
        response_dict_generator: AsyncGenerator[Dict[str, Any], None] = session.streaming_chat(request_dict)

        return invocation_context, response_dict_generator, metadata, do_log, log_marker

    async def consume_streaming_chat(self, request_dict: Dict[str, Any],
                                     invocation_context: SessionInvocationContext,
                                     response_dict_generator: AsyncGenerator[Dict[str, Any], None],
                                     metadata: Dict[str, str],
                                     do_log: bool,
                                     log_marker: str) \
            -> AsyncGenerator[Dict[str, Any], None]:
        """
        The streaming loop for a streaming chat request: consumes the raw response
        generator produced by prepare_streaming_chat(), converts each message for
        output, and finalizes the request. This is where the per-message CPU work
        (ChatMessageConverter/serialization callers) and teardown happen, so it is
        the part the HTTP handler drives on the executor loop.

        :param request_dict: a ChatRequest dictionary
        :param invocation_context: The SessionInvocationContext from prepare_streaming_chat()
        :param response_dict_generator: The raw response generator from prepare_streaming_chat()
        :param metadata: The request metadata from prepare_streaming_chat()
        :param do_log: Whether to log this request, from prepare_streaming_chat()
        :param log_marker: The redacted log marker from prepare_streaming_chat()
        :return: an iterator for (eventually) returned responses dictionaries
        """
        # See if we want to put the request dict in the response
        extractor = DictionaryExtractor(request_dict)
        chat_filter_type: str = extractor.get("chat_filter.chat_filter_type", "MINIMAL")

        try:
            async for response_dict in response_dict_generator:
                # Prepare chat message for output:
                response_dict = ChatMessageConverter().to_dict(response_dict)
                # Do not return the request when the filter is MINIMAL
                if chat_filter_type != "MINIMAL":
                    response_dict["request"] = request_dict
                yield response_dict
        finally:
            # Put async generator cleanup logic in "finally" part of try-except block;
            # this way we guarantee that underlying response_dict_generator will be closed
            # whether we finish consuming its data stream normally
            # OR we are interrupted downstream
            # and have special "GeneratorExit" exception delivered to us.
            request_reporting: Dict[str, Any] = invocation_context.get_request_reporting()
            # Properly close our async generator:
            if response_dict_generator is not None:
                with contextlib.suppress(Exception):
                    await response_dict_generator.aclose()
            # Ensure that our SessionInvocationContext is always closed,
            # even if generator is interrupted.
            invocation_context.finish_request()
            invocation_context = None

        # Iterator has finally signaled that there are no more responses to be had.
        # Log that we are done.
        if do_log:
            reporting: str = None
            if request_reporting is not None:
                reporting = json.dumps(request_reporting, indent=4, sort_keys=False)
            self.request_logger.info(metadata, "Request reporting: %s", reporting)
            self.request_logger.info(
                metadata,
                "Done with %s request for %s",
                f"{self.agent_name}.StreamingChat", log_marker)

        self.request_counter.decrement()

    def should_process_as_event(self, request_dict: Dict[str, Any]) -> bool:
        """
        :return: True if the request should be processed as an event. False otherwise
        """
        agent_network: AgentNetwork = self.agent_network_provider.get_agent_network()
        process_as_event: bool = InvocationUtil.get_effective_invocation(agent_network, request_dict) == "event"
        return process_as_event
