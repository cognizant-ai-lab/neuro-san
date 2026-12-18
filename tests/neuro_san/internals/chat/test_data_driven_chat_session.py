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
from typing import Callable
from typing import Dict
from typing import List

from functools import partial
from json import dumps
from unittest import TestCase
from unittest.mock import patch

from langchain_core.messages.base import BaseMessage
from leaf_common.asyncio.asyncio_executor_pool import AsyncioExecutorPool
from leaf_common.time.timeout import Timeout
from leaf_common.time.timeout_reached_exception import TimeoutReachedException

from neuro_san.internals.chat.data_driven_chat_session import DataDrivenChatSession
from neuro_san.internals.graph.persistence.agent_network_restorer import AgentNetworkRestorer
from neuro_san.internals.graph.registry.agent_network import AgentNetwork
from neuro_san.internals.interfaces.context_type_llm_factory import ContextTypeLlmFactory
from neuro_san.internals.interfaces.context_type_toolbox_factory import ContextTypeToolboxFactory
from neuro_san.internals.journals.intercepting_journal import InterceptingJournal
from neuro_san.internals.run_context.factory.master_llm_factory import MasterLlmFactory
from neuro_san.internals.run_context.factory.master_toolbox_factory import MasterToolboxFactory
from neuro_san.internals.run_context.factory.master_tracing_context_factory import MasterTracingContextFactory
from neuro_san.message.types.chat_message_type import ChatMessageType
from neuro_san.session.direct_agent_session import DirectAgentSession
from neuro_san.session.external_agent_session_factory import ExternalAgentSessionFactory
from neuro_san.session.session_invocation_context import SessionInvocationContext


class TestDataDrivenChatSession(TestCase):
    """
    Tests that DataDrivenChatSession ends the response stream of every request,
    including requests that fail inside the session itself.
    """

    # Upper bound for one request. The mock LLM answers in well under a second,
    # so a stream still open after this long would otherwise never end.
    STREAM_TIMEOUT_SECONDS: float = 30.0

    # A sly_data value that must never reach the client.
    SECRET: str = "do-not-return-this-value"

    def create_session(self, timeout: Timeout) -> DirectAgentSession:
        """
        Builds a DirectAgentSession for a one-agent network that uses the echoing mock LLM.

        :param timeout: The umbrella timeout that bounds the wait for the response stream.
        :return: A started DirectAgentSession for the network.
        """
        config: Dict[str, Any] = {
            "llm_config": {
                "class": "neuro_san.test.llms.chat_mock_llm.ChatMockLlm",
                "model_name": "echo",
            },
            "tools": [
                {
                    "name": "echoer",
                    "function": {
                        "description": "Echoes the input."
                    },
                    "instructions": "Echo the input.",
                },
            ],
        }
        filtered_config: Dict[str, Any] = AgentNetworkRestorer().filter_config(config)
        agent_network = AgentNetwork(filtered_config, "test_data_driven_chat_session")

        llm_factory: ContextTypeLlmFactory = MasterLlmFactory.create_llm_factory(filtered_config)
        toolbox_factory: ContextTypeToolboxFactory = MasterToolboxFactory.create_toolbox_factory(filtered_config)
        # Keep the test hermetic: no llm or toolbox info file from the environment takes part.
        if hasattr(llm_factory, "llm_info_file"):
            llm_factory.llm_info_file = None
        if hasattr(toolbox_factory, "toolbox_info_file"):
            toolbox_factory.toolbox_info_file = None
        llm_factory.load()
        toolbox_factory.load()

        external_factory = ExternalAgentSessionFactory(use_direct=True, network_storage_dict=None)
        # reuse_mode=False leaves no executor threads behind for the rest of the suite.
        invocation_context = SessionInvocationContext("test_data_driven_chat_session",
                                                      external_factory,
                                                      AsyncioExecutorPool(reuse_mode=False),
                                                      llm_factory,
                                                      toolbox_factory)
        invocation_context.start()
        return DirectAgentSession(agent_network=agent_network, invocation_context=invocation_context,
                                  umbrella_timeout=timeout)

    def run_request(self) -> List[Dict[str, Any]]:
        """
        Sends one request with a secret in its sly_data and collects the response stream.
        Fails the test when the stream does not end within STREAM_TIMEOUT_SECONDS.

        :return: The response dictionaries the client receives, keep-alive results excluded.
        """
        timeout = Timeout()
        session: DirectAgentSession = self.create_session(timeout)
        request: Dict[str, Any] = {
            "user_message": {
                "text": "hello"
            },
            "sly_data": {
                "running_cost": self.SECRET
            },
        }
        responses: List[Dict[str, Any]] = []
        # The limit starts counting here, after the slow factory setup.
        timeout.set_limit_in_seconds(self.STREAM_TIMEOUT_SECONDS)
        try:
            # Collect every real response; empty dictionaries are keep-alive results.
            response: Dict[str, Any] = None
            for response in session.streaming_chat(request):
                if response:
                    responses.append(response)
        except TimeoutReachedException:
            self.fail(f"The response stream did not end within {self.STREAM_TIMEOUT_SECONDS} seconds")
        finally:
            session.close()
        return responses

    def get_final_message(self, responses: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Checks that the stream ends with an AGENT_FRAMEWORK message and returns that message.

        :param responses: The response dictionaries of one request
        :return: The chat message of the last response, which ends the stream.
        """
        self.assertTrue(responses, "The response stream ended without any response")
        final_message: Dict[str, Any] = responses[-1].get("response", {})
        self.assertEqual(ChatMessageType.AGENT_FRAMEWORK, final_message.get("type"))
        return final_message

    def assert_failure_reported(self, responses: List[Dict[str, Any]], log_output: List[str]) -> None:
        """
        Checks that a failed request ended with the error message, logged the failure
        and did not return the sly_data value.

        :param responses: The response dictionaries of the failed request
        :param log_output: The log lines captured from DataDrivenChatSession
        """
        final_message: Dict[str, Any] = self.get_final_message(responses)
        self.assertEqual(DataDrivenChatSession.REQUEST_FAILED_TEXT, final_message.get("text"))
        self.assertIsNone(final_message.get("sly_data"))
        self.assertNotIn(self.SECRET, dumps(responses))
        self.assertIn("RuntimeError", "\n".join(log_output))

    def test_answer_without_failure(self) -> None:
        """
        Tests that a request that does not fail gets its answer and logs no error.
        """
        with self.assertNoLogs("DataDrivenChatSession", level="ERROR"):
            responses: List[Dict[str, Any]] = self.run_request()

        final_message: Dict[str, Any] = self.get_final_message(responses)
        self.assertEqual("hello", final_message.get("text"))

    def test_failure_after_agents_ran_ends_stream(self) -> None:
        """
        Tests that a failure after the agents have answered, while the final message
        is being prepared, ends the stream with an error message and logs the failure.
        """
        failure = RuntimeError("Failure injected after the agents ran")
        with patch.object(DataDrivenChatSession, "prepare_chat_context", side_effect=failure):
            with self.assertLogs("DataDrivenChatSession", level="ERROR") as logs:
                responses: List[Dict[str, Any]] = self.run_request()

        self.assert_failure_reported(responses, logs.output)

    def test_failure_before_agents_ran_ends_stream(self) -> None:
        """
        Tests that a failure while setting up tracing, before any agent runs,
        ends the stream with an error message and logs the failure.
        """
        failure = RuntimeError("Failure injected before the agents ran")
        with patch.object(MasterTracingContextFactory, "create_tracing_context_factory", side_effect=failure):
            with self.assertLogs("DataDrivenChatSession", level="ERROR") as logs:
                responses: List[Dict[str, Any]] = self.run_request()

        self.assert_failure_reported(responses, logs.output)

    @staticmethod
    def fail_session_write(original: Callable, journal: InterceptingJournal, message: BaseMessage,
                           origin: List[Dict[str, Any]]) -> None:
        """
        Stands in for InterceptingJournal.write_unwrapped_message(). It fails for the session's
        own journal, whose origin is None, and passes the agents' calls through to the original.

        :param original: The original InterceptingJournal.write_unwrapped_message()
        :param journal: The InterceptingJournal the method is called on
        :param message: The message being written
        :param origin: The origin of the message, None for the session's own journal
        :raises RuntimeError: When origin is None
        """
        if origin is None:
            raise RuntimeError("Failure injected while writing the final message")
        original(journal, message, origin)

    def test_failure_writing_final_message_ends_stream(self) -> None:
        """
        Tests that a failure while the final message is written, after it reached the client,
        still ends the stream and logs the failure.
        """
        side_effect: Callable = partial(self.fail_session_write, InterceptingJournal.write_unwrapped_message)
        with patch.object(InterceptingJournal, "write_unwrapped_message", autospec=True, side_effect=side_effect):
            with self.assertLogs("DataDrivenChatSession", level="ERROR") as logs:
                responses: List[Dict[str, Any]] = self.run_request()

        # The failure comes after delivery, so the client still has the answer.
        final_message: Dict[str, Any] = self.get_final_message(responses)
        self.assertEqual("hello", final_message.get("text"))
        self.assertNotIn(self.SECRET, dumps(responses))
        self.assertIn("RuntimeError", "\n".join(logs.output))
