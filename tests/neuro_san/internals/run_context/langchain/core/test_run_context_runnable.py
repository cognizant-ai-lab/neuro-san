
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

from functools import partial

from typing import Any
from typing import AsyncIterator
from typing import Awaitable
from typing import Dict
from typing import List
from typing import Tuple

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import httpx

from langchain_core.messages.ai import AIMessage
from langchain_core.messages.ai import AIMessageChunk
from langchain_core.messages.base import BaseMessage
from langchain_core.messages.human import HumanMessage
from langchain_core.messages.tool import ToolMessage
from langchain_core.outputs import LLMResult
from langchain_core.outputs.chat_generation import ChatGeneration
from langchain_core.utils.utils import LC_AUTO_PREFIX
from langchain_google_genai.chat_models import GoogleRateLimitError
from openai import RateLimitError

from neuro_san.internals.run_context.langchain.journaling.journaling_callback_handler import JournalingCallbackHandler

from neuro_san.internals.run_context.langchain.core.retry_backoff import RetryBackoff
from neuro_san.internals.run_context.langchain.core.run_context_runnable import RunContextRunnable
from neuro_san.message.types.agent_framework_message import AgentFrameworkMessage
from neuro_san.message.utils.content_utils import ContentUtils
from neuro_san.internals.run_context.langchain.token_counting.langchain_token_counter import LangChainTokenCounter

from tests.neuro_san.message.content_fixtures import ContentFixtures
from tests.neuro_san.internals.run_context.langchain.core.run_context_runnable_test_helpers import \
    RunContextRunnableTestHelpers


# One test module per class is the repo convention, and RunContextRunnable
# has many independent branches to pin, so the test count exceeds pylint's
# default of 20 public methods.
class TestRunContextRunnable(IsolatedAsyncioTestCase):  # pylint: disable=too-many-public-methods
    """
    Tests for RunContextRunnable: the capture-side projection of list-form
    (block) content in parse_chain_result, and the surfacing of
    recoverable-error retries on the journal.

    The old inline flatten in parse_chain_result took only the first
    type=="text" block and skipped plain strings entirely, so multi-text
    responses lost everything past the first text block and list-of-str
    content became "".

    find_ai_message is the single place that locates the provider-native
    AIMessage inside a chain result (dict or bare AIMessage);
    parse_chain_result keeps its exact behavior on top of it.

    invoke_agent_chain journals the provider-native answer (normalized to
    standard blocks) when it carries block content, and keeps the plain
    text-only AIMessage shape for everything else.

    invoke_agent_chain also puts each turn's tool rounds in the chat history
    as the chain streams, before the answer is journaled. ToolExchangeRecorder's
    own tests cover how the rounds are found and paired.
    """

    def setUp(self) -> None:
        """
        Isolate tests from real backoff sleep delays.
        """
        sleep_patcher = patch.object(RetryBackoff, "do_sleep", new_callable=AsyncMock)
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    @staticmethod
    def _record(written: List[BaseMessage], message: BaseMessage, *_args: Any, **_kwargs: Any) -> None:
        """
        Append the given message to the written list, standing in for Journal.write_message
        so tests can inspect everything the runnable journaled.

        :param written: The list that collects every journaled message, in order
        :param message: The message being journaled
        :param _args: Further positional arguments write_message accepts (its origin); ignored
        :param _kwargs: Further keyword arguments write_message accepts; ignored
        """
        written.append(message)

    @staticmethod
    def _logged_traceback(sensitive_logger: MagicMock) -> bool:
        """
        Tell whether any error() call on the given logger mock carried a traceback.

        :param sensitive_logger: The mocked sensitive logger whose error() calls are inspected
        :return: True if the arguments of any error() call mention "Traceback", False otherwise
        """
        for call in sensitive_logger.error.call_args_list:
            if "Traceback" in str(call):
                return True
        return False

    def test_parse_chain_result_thinking_first_returns_answer(self):
        """
        An Anthropic thinking-first AIMessage projects to its answer text.
        """
        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        output = runnable.parse_chain_result(ContentFixtures.anthropic_thinking_first(), exception=None)
        self.assertEqual(output, "the answer")

    def test_parse_chain_result_concatenates_text_blocks(self):
        """
        Text blocks after the first must not be dropped: the old flatten
        stopped at the first type=="text" block and returned "part one, ".
        """
        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        message = ContentFixtures.multi_text_blocks()
        self.assertEqual(runnable.parse_chain_result(message, exception=None), "part one, part two")

    def test_parse_chain_result_list_of_str_returns_full_text(self):
        """
        List-of-strings content is legal per the pydantic annotation; the old
        flatten skipped non-dict items and returned "".
        """
        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        output = runnable.parse_chain_result(ContentFixtures.list_of_str(), exception=None)
        self.assertEqual(output, "part one, part two")

    def test_parse_chain_result_dict_messages_path_flattens_last_ai_message(self):
        """
        The normal chain result is a dict whose "messages" hold chat history;
        the last AIMessage found there gets the same full-text projection.
        """
        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        chain_result = {"messages": [
            HumanMessage(content="question"),
            ContentFixtures.anthropic_thinking_first(),
        ]}
        self.assertEqual(runnable.parse_chain_result(chain_result, exception=None), "the answer")

    def test_find_ai_message_returns_last_ai_message_in_dict(self) -> None:
        """
        The normal chain result is a dict whose "messages" hold chat history;
        the LAST AIMessage there is the answer, even when non-AI messages
        follow it.
        """
        first: AIMessage = AIMessage(content="first")
        last: AIMessage = AIMessage(content="last")
        chain_result: Dict[str, Any] = {
            "messages": [HumanMessage(content="q"), first, last, HumanMessage(content="x")],
        }
        self.assertIs(RunContextRunnable.find_ai_message(chain_result), last)

    def test_find_ai_message_passes_through_ai_message(self) -> None:
        """
        A bare AIMessage result is the answer itself.
        """
        message: AIMessage = AIMessage(content="the answer")
        self.assertIs(RunContextRunnable.find_ai_message(message), message)

    def test_find_ai_message_returns_none_without_ai_message(self) -> None:
        """
        A dict with no AIMessage (the API-key and output-parse error paths
        return {"output": ...}), a None result, and a messages list without
        an AIMessage all yield None.
        """
        self.assertIsNone(RunContextRunnable.find_ai_message({"output": "Please set OPENAI_API_KEY"}))
        self.assertIsNone(RunContextRunnable.find_ai_message({"messages": [HumanMessage(content="q")]}))
        self.assertIsNone(RunContextRunnable.find_ai_message(None))

    def test_parse_chain_result_bare_output_dict_returns_output(self) -> None:
        """
        A chain result with no AIMessage but an "output" key parses to that
        text, exactly as before the lookup moved into find_ai_message.
        """
        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        output: str = runnable.parse_chain_result({"output": "Please set OPENAI_API_KEY"}, exception=None)
        self.assertEqual(output, "Please set OPENAI_API_KEY")

    async def test_parse_chain_result_matches_on_llm_end_projection(self):
        """
        The dupe-leak regression: parse_chain_result and
        JournalingCallbackHandler.on_llm_end must project the same block
        content to the same text, because OriginatingJournal suppresses the
        held AGENT message only when the next AI message carries the same
        content. The projections agree up to leading/trailing whitespace,
        which the journal's dupe comparison ignores (covered in
        test_originating_journal.py).
        """
        message = ContentFixtures.multi_text_blocks()

        runnable: RunContextRunnable = RunContextRunnableTestHelpers.make_runnable()
        parsed: str = runnable.parse_chain_result(message, exception=None)
        self.assertEqual(parsed, "part one, part two")

        calling_agent_journal = MagicMock()
        calling_agent_journal.write_message_if_next_not_dupe = AsyncMock()
        handler = JournalingCallbackHandler(
            calling_agent_journal=calling_agent_journal,
            base_journal=MagicMock(),
            parent_origin=[],
            origination=MagicMock(),
        )
        await handler.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]))
        journaled = calling_agent_journal.write_message_if_next_not_dupe.call_args.args[0]
        self.assertEqual(journaled.content, parsed)

    async def test_journal_retry_reason_writes_agent_framework_message(self):
        """
        journal_retry_reason should write a single AgentFrameworkMessage carrying the
        client-facing reason plus the error class name. AgentFrameworkMessage is the
        right type because it is excluded from chat history (no token bloat) and is
        written through this agent's journal (so it carries an origin and is never
        mistaken for the final answer).
        """
        written: List[BaseMessage] = []
        mock_journal = MagicMock()
        mock_journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        sensitive_logger = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)

        runnable = RunContextRunnable.model_construct(
            journal=mock_journal,
            sensitive_logger=sensitive_logger
        )

        await runnable.journal_retry_reason(ValueError("bad json"), "the model's output could not be parsed")

        self.assertEqual(len(written), 1)
        message = written[0]
        self.assertIsInstance(message, AgentFrameworkMessage)
        self.assertEqual(message.content, "Retrying: the model's output could not be parsed (ValueError) - bad json")

    async def test_invoke_agent_chain_surfaces_retry_reason_before_final_message(self):
        """
        When a recoverable error is retried until attempts are exhausted, each retry
        should emit an AgentFrameworkMessage diagnostic, and the final AIMessage must
        still come last so the journal stream order is preserved.
        """
        written: List[BaseMessage] = []
        mock_journal = MagicMock()
        mock_journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        sensitive_logger = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)

        # A non-parse ValueError exercises the retry branch on every attempt.
        agent_chain = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of,
                                                            ValueError("not a parsing error")))

        # error_detector.handle_error is a pass-through for this test.
        error_detector = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)

        runnable = RunContextRunnable.model_construct(
            journal=mock_journal,
            sensitive_logger=sensitive_logger,
            agent_chain=agent_chain,
            error_detector=error_detector,
            logger=MagicMock(),
            chat_history=None,
        )

        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=2)

        # Two retries -> two diagnostics, then the final AIMessage.
        self.assertEqual(len(written), 3)
        for msg in written[:2]:
            self.assertIsInstance(msg, AgentFrameworkMessage)
            self.assertEqual(msg.content,
                             "Retrying: the model's output could not be parsed (ValueError) - not a parsing error")
        self.assertIsInstance(written[-1], AIMessage)

    async def test_invoke_agent_chain_keeps_backtrace_out_of_client_output(self):
        """
        When the agent chain dies with an unhandled exception (e.g. an MCP tool
        transport error), the client-facing message must carry only the exception
        message: the full backtrace goes to the server log, not to the
        ErrorDetector as client-facing details.
        See https://github.com/cognizant-ai-lab/neuro-san/issues/1097
        """
        written: List[BaseMessage] = []
        mock_journal = MagicMock()
        mock_journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        sensitive_logger = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)

        # A RuntimeError exercises the non-retryable broad-exception branch.
        agent_chain = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of,
                                                            RuntimeError("Server error '504 Gateway Time-out'")))

        # error_detector.handle_error is a pass-through for this test.
        error_detector = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)

        runnable = RunContextRunnable.model_construct(
            journal=mock_journal,
            sensitive_logger=sensitive_logger,
            agent_chain=agent_chain,
            error_detector=error_detector,
            logger=MagicMock(),
            chat_history=None,
        )

        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=3)

        # Unhandled exceptions are not retried: a single final AIMessage.
        self.assertEqual(len(written), 1)
        final = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertEqual(final.content, "Agent stopped due to exception Server error '504 Gateway Time-out'")
        # The ErrorDetector must not receive the backtrace as client-facing details.
        error_detector.handle_error.assert_called_once_with(
            "Agent stopped due to exception Server error '504 Gateway Time-out'")
        # The backtrace is logged server-side instead.
        self.assertTrue(self._logged_traceback(sensitive_logger))

    async def test_invoke_agent_chain_does_not_log_stale_backtrace(self):
        """
        A backtrace captured on an earlier attempt must not be logged when a
        later attempt fails via a branch that captures no backtrace: any logged
        traceback must correspond to the exception that ended the retry loop.
        Here attempt 1 fails with a KeyError (captures a backtrace) and
        attempt 2 fails with a rate-limit error (captures none), so no
        traceback should be logged at all.
        """
        written: List[BaseMessage] = []
        mock_journal = MagicMock()
        mock_journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        sensitive_logger = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)

        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        response = httpx.Response(429, request=request)
        rate_limit_error = RateLimitError("rate limited", response=response, body=None)

        agent_chain = MagicMock()
        failing: AsyncIterator[Any] = RunContextRunnableTestHelpers.state_stream(KeyError("missing field"))
        rate_limited: AsyncIterator[Any] = RunContextRunnableTestHelpers.state_stream(rate_limit_error)
        agent_chain.astream = MagicMock(side_effect=[failing, rate_limited])

        # error_detector.handle_error is a pass-through for this test.
        error_detector = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)

        runnable = RunContextRunnable.model_construct(
            journal=mock_journal,
            sensitive_logger=sensitive_logger,
            agent_chain=agent_chain,
            error_detector=error_detector,
            logger=MagicMock(),
            chat_history=None,
        )

        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=2)

        # The final message reflects the rate-limit failure from the last attempt...
        final = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertIn("rate limited", final.content)
        # ...so the stale KeyError traceback from attempt 1 must not be logged.
        self.assertFalse(self._logged_traceback(sensitive_logger))

    async def test_invoke_agent_chain_stops_on_openai_insufficient_quota(self):
        """
        An OpenAI 429 with insufficient_quota reaches the API key check from the
        rate-limit branch: the loop stops after one attempt with OPENAI_API_KEY guidance.
        """
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        response = httpx.Response(429, request=request)
        quota_error = RateLimitError("Error code: 429 - {'error': {'message': 'You exceeded your current quota', "
                                     "'type': 'insufficient_quota', 'code': 'insufficient_quota'}}",
                                     response=response, body=None)

        written, astream = await self._invoke_with_errors(quota_error, quota_error)

        self.assertEqual(astream.call_count, 1)
        self.assertIn("OPENAI_API_KEY", written[-1].content)
        self.assertEqual(self._retry_messages(written), [])

    async def test_invoke_agent_chain_stops_on_gemini_prepayment_depleted(self):
        """
        A Gemini GoogleRateLimitError for depleted prepayment credits goes to the rate-limit
        branch, which still runs the API key check and stops with GOOGLE_API_KEY guidance.
        """
        depleted = GoogleRateLimitError("429 Your prepayment credits are depleted. Please top up your balance.")

        written, astream = await self._invoke_with_errors(depleted, depleted)

        self.assertEqual(astream.call_count, 1)
        self.assertIn("GOOGLE_API_KEY", written[-1].content)
        self.assertEqual(self._retry_messages(written), [])

    async def test_invoke_agent_chain_retries_gemini_rate_limit_as_rate_limit(self):
        """
        A transient Gemini GoogleRateLimitError is retried and journaled with the
        rate-limit reason, not the generic API-error reason.
        """
        transient = GoogleRateLimitError("429 RESOURCE_EXHAUSTED. You exceeded your current quota. "
                                         "Please retry in 14s.")

        written, astream = await self._invoke_with_errors(transient, transient)

        self.assertEqual(astream.call_count, 2)
        retry_texts: List[str] = self._retry_messages(written)
        self.assertEqual(len(retry_texts), 2)
        text: str = None
        # Every retry notice carries the rate-limit reason.
        for text in retry_texts:
            self.assertIn("the LLM provider rate-limited the request", text)

    @staticmethod
    async def _invoke_with_errors(*errors: Exception) -> Tuple[List[BaseMessage], MagicMock]:
        """
        Run invoke_agent_chain with one attempt per given error, each attempt's stream raising it.

        :param errors: The exceptions the successive attempts raise
        :return: The messages the journal received and the agent_chain.astream mock
        """
        written: List[BaseMessage] = []
        mock_journal = MagicMock()
        mock_journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        sensitive_logger = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)

        streams: List[AsyncIterator[Any]] = []
        error: Exception = None
        # Give each attempt its own stream that raises the matching error.
        for error in errors:
            streams.append(RunContextRunnableTestHelpers.state_stream(error))
        agent_chain = MagicMock()
        agent_chain.astream = MagicMock(side_effect=streams)

        error_detector = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)

        runnable = RunContextRunnable.model_construct(
            journal=mock_journal,
            sensitive_logger=sensitive_logger,
            agent_chain=agent_chain,
            error_detector=error_detector,
            logger=MagicMock(),
            chat_history=None,
        )

        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=len(errors))
        return written, agent_chain.astream

    @staticmethod
    def _retry_messages(written: List[BaseMessage]) -> List[str]:
        """
        Collect the retry notices among the journaled messages.

        :param written: The messages the journal received
        :return: The content of every AgentFrameworkMessage retry notice, in order
        """
        retry_texts: List[str] = []
        message: BaseMessage = None
        # Keep only the retry notices journal_retry_reason() writes.
        for message in written:
            # Retry notices are AgentFrameworkMessages whose text starts with "Retrying:".
            if isinstance(message, AgentFrameworkMessage) and str(message.content).startswith("Retrying:"):
                retry_texts.append(str(message.content))
        return retry_texts

    @staticmethod
    def _make_invoking_runnable(chain_result: Any,
                                error_detector: MagicMock = None) -> Tuple[RunContextRunnable, List[BaseMessage]]:
        """
        Build a runnable whose agent chain returns the given result and whose
        journal records every written message.

        :param chain_result: The one state agent_chain.astream should yield
        :param error_detector: Optional error detector; defaults to a pass-through
        :return: The runnable and the list its journal appends written messages to
        """
        written: List[BaseMessage] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(TestRunContextRunnable._record, written))
        agent_chain: MagicMock = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of, chain_result))
        if error_detector is None:
            error_detector = MagicMock()
            error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        sensitive_logger: MagicMock = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal,
            sensitive_logger=sensitive_logger,
            agent_chain=agent_chain,
            error_detector=error_detector,
            logger=MagicMock(),
            chat_history=None,
        )
        return runnable, written

    @staticmethod
    def _block_types(message: BaseMessage) -> List[str]:
        """
        :param message: A message whose content is a list of block dictionaries
        :return: The "type" of each block, in order
        """
        block_types: List[str] = []
        for block in message.content:
            block_types.append(block["type"])
        return block_types

    def _assert_fresh_id(self, message: BaseMessage) -> None:
        """
        Asserts that a message has the id of a newly made message, not an id from a provider.
        Before langchain-core 1.9.0 a new message has no id. From 1.9.0 on it gets an id
        that starts with LC_AUTO_PREFIX.

        :param message: The message to check
        """
        if message.id is not None:
            self.assertTrue(message.id.startswith(LC_AUTO_PREFIX), f"Not an id made by langchain-core: {message.id}")

    async def test_invoke_agent_chain_preserves_block_content_answer(self) -> None:
        """
        A thinking-first native answer is journaled as the native message with
        its content normalized to standard blocks, not as a fresh text-only
        AIMessage: the reasoning and the usage metadata survive into the
        journal while the text it projects to is unchanged.
        """
        usage: Dict[str, int] = {"input_tokens": 5, "output_tokens": 7, "total_tokens": 12}
        native: AIMessage = ContentFixtures.anthropic_thinking_first().model_copy(update={"usage_metadata": usage})
        runnable, written = self._make_invoking_runnable({"messages": [HumanMessage(content="q"), native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertIsInstance(final.content, list)
        self.assertEqual(self._block_types(final), ["reasoning", "text"])
        self.assertEqual(ContentUtils.flatten_to_text(final), "the answer")
        self.assertEqual(final.response_metadata["output_version"], "v1")
        self.assertEqual(final.response_metadata["model_provider"], "anthropic")
        self.assertEqual(final.usage_metadata, usage)

    async def test_invoke_agent_chain_keeps_text_only_answer_shape(self) -> None:
        """
        A plain-string native answer keeps the shape it has always had: a fresh
        AIMessage carrying only the text, without the native message's provider
        bookkeeping (id, metadata) that it never carried before.
        """
        native: AIMessage = AIMessage(content="the answer", id="msg_1",
                                      response_metadata={"model_provider": "openai"},
                                      usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
        runnable, written = self._make_invoking_runnable({"messages": [native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertEqual(final.content, "the answer")
        self._assert_fresh_id(final)
        self.assertEqual(final.response_metadata, {})
        self.assertIsNone(final.usage_metadata)

    async def test_invoke_agent_chain_error_rewrite_wins_over_native_blocks(self) -> None:
        """
        When the ErrorDetector rewrites the answer text, the journaled message
        carries the formatted error as plain text even though the native
        message had block content: the client-visible answer is the error.
        """
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(return_value="formatted error")
        runnable, written = self._make_invoking_runnable(ContentFixtures.anthropic_thinking_first(), error_detector)
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertEqual(final.content, "formatted error")

    async def test_invoke_agent_chain_preserved_answer_excludes_tool_call_blocks(self) -> None:
        """
        A preserved block-content answer that still carries a tool call (the
        loop was cut short) keeps its reasoning and text blocks but no
        tool_use block: tool calls are not message content.
        """
        native: AIMessage = AIMessage(
            content=[
                {"type": "thinking", "thinking": "hmm", "signature": "sig"},
                {"type": "text", "text": "the answer"},
                {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"q": "x"}},
            ],
            tool_calls=[{"name": "lookup", "args": {"q": "x"}, "id": "toolu_1", "type": "tool_call"}],
            response_metadata={"model_provider": "anthropic"},
        )
        runnable, written = self._make_invoking_runnable(native)
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertEqual(self._block_types(final), ["reasoning", "text"])
        self.assertEqual(ContentUtils.flatten_to_text(final), "the answer")

    async def test_invoke_agent_chain_tool_use_turn_collapses_to_text(self) -> None:
        """
        A text + tool_use native answer (every Anthropic tool-calling turn
        without reasoning) is text-only once tool calls are set aside, so it
        keeps the fresh AIMessage shape: no provider id, no metadata, no tool calls.
        """
        native: AIMessage = ContentFixtures.anthropic_tool_use().model_copy(update={"id": "msg_1"})
        runnable, written = self._make_invoking_runnable({"messages": [native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertEqual(final.content, "Let me look that up.")
        self._assert_fresh_id(final)
        self.assertEqual(final.response_metadata, {})
        self.assertEqual(final.tool_calls, [])

    async def test_invoke_agent_chain_list_of_str_answer_collapses_to_text(self) -> None:
        """
        List-of-strings native content carries no block structure, so it is
        journaled as the joined plain text.
        """
        native: AIMessage = ContentFixtures.list_of_str().model_copy(update={"id": "msg_1"})
        runnable, written = self._make_invoking_runnable({"messages": [native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertEqual(final.content, "part one, part two")
        self._assert_fresh_id(final)

    async def test_invoke_agent_chain_bare_output_dict_stays_text(self) -> None:
        """
        A chain result with no AIMessage, only an "output" key (the API-key
        and output-parse error paths), is journaled as that text.
        """
        runnable, written = self._make_invoking_runnable({"output": "Please set OPENAI_API_KEY"})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertEqual(final.content, "Please set OPENAI_API_KEY")
        self._assert_fresh_id(final)

    async def test_invoke_agent_chain_mixed_content_falls_back_to_text(self) -> None:
        """
        When normalizing would lose text (langchain's provider translators skip
        a bare string inside a block list), the answer is journaled as the
        full parsed text rather than as lossy blocks.
        """
        native: AIMessage = AIMessage(
            content=[
                "hello ",
                {"type": "thinking", "thinking": "hmm", "signature": "sig"},
                {"type": "text", "text": "world"},
            ],
            response_metadata={"model_provider": "anthropic"},
        )
        runnable, written = self._make_invoking_runnable({"messages": [native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertEqual(final.content, "hello world")

    async def test_invoke_agent_chain_chunk_answer_is_journaled_as_message(self) -> None:
        """
        An AIMessageChunk answer (only a custom middleware could produce one)
        is journaled as a complete AIMessage with its blocks preserved, so the
        journaled answer keeps the AI wire type.
        """
        native: AIMessageChunk = AIMessageChunk(
            content=[
                {"type": "thinking", "thinking": "hmm", "signature": "sig"},
                {"type": "text", "text": "the answer"},
            ],
            response_metadata={"model_provider": "anthropic"},
        )
        runnable, written = self._make_invoking_runnable({"messages": [native]})
        await runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=1)

        final: BaseMessage = written[-1]
        self.assertIs(type(final), AIMessage)
        self.assertEqual(self._block_types(final), ["reasoning", "text"])
        self.assertEqual(ContentUtils.flatten_to_text(final), "the answer")

    async def test_run_it_defaults_max_attempts_to_three(self) -> None:
        """
        Without max_attempts in the agent spec, a retryable error is tried 3 times in total.
        """
        attempts: int = await self._count_run_it_attempts({})
        self.assertEqual(attempts, 3)

    async def test_run_it_clamps_max_attempts_to_one(self) -> None:
        """
        A max_attempts of 0 or less still makes 1 attempt, with no retries.
        """
        max_attempts: int = 0
        agent_spec: Dict[str, Any] = {}
        attempts: int = 0
        for max_attempts in [0, -2]:
            with self.subTest(max_attempts=max_attempts):
                agent_spec = {"max_attempts": max_attempts}
                attempts = await self._count_run_it_attempts(agent_spec)
                self.assertEqual(attempts, 1)

    async def test_run_it_uses_configured_max_attempts(self) -> None:
        """
        A configured max_attempts is the total number of attempts:
        1 first attempt plus max_attempts - 1 retries.
        """
        max_attempts: int = 0
        agent_spec: Dict[str, Any] = {}
        attempts: int = 0
        for max_attempts in [1, 2, 5]:
            with self.subTest(max_attempts=max_attempts):
                agent_spec = {"max_attempts": max_attempts}
                attempts = await self._count_run_it_attempts(agent_spec)
                self.assertEqual(attempts, max_attempts)

    async def test_invoke_agent_chain_stops_retrying_after_success(self) -> None:
        """
        A success before the attempt limit ends the retries: the remaining attempts are not used.
        """
        runnable_and_written: Tuple[RunContextRunnable, List[BaseMessage]] = self._make_invoking_runnable(None)
        runnable: RunContextRunnable = runnable_and_written[0]
        written: List[BaseMessage] = runnable_and_written[1]

        # Attempt 1 is rate limited, attempt 2 succeeds.
        agent_chain: MagicMock = MagicMock()
        rate_limited: AsyncIterator[Any] = RunContextRunnableTestHelpers.state_stream(self._rate_limit_error())
        answered: AsyncIterator[Any] = RunContextRunnableTestHelpers.state_stream({"output": "the answer"})
        agent_chain.astream = MagicMock(side_effect=[rate_limited, answered])
        copy_update: Dict[str, Any] = {"agent_chain": agent_chain}
        retrying_runnable: RunContextRunnable = runnable.model_copy(update=copy_update)
        await retrying_runnable.invoke_agent_chain(inputs={}, runnable_config={}, max_attempts=3)

        self.assertEqual(agent_chain.astream.call_count, 2)
        final: BaseMessage = written[-1]
        self.assertIsInstance(final, AIMessage)
        self.assertEqual(final.content, "the answer")

    async def _count_run_it_attempts(self, agent_spec: Dict[str, Any]) -> int:
        """
        Runs run_it() with the given agent spec against an agent chain that is always rate limited.

        :param agent_spec: The agent spec that the tool caller gives to run_it()
        :return: How many times the agent chain was invoked
        """
        runnable_and_written: Tuple[RunContextRunnable, List[BaseMessage]] = self._make_invoking_runnable(None)
        runnable: RunContextRunnable = runnable_and_written[0]

        rate_limit_error: RateLimitError = self._rate_limit_error()
        agent_chain: MagicMock = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of, rate_limit_error))
        tool_caller: MagicMock = MagicMock()
        tool_caller.get_agent_tool_spec = MagicMock(return_value=agent_spec)
        invocation_context: MagicMock = MagicMock()
        invocation_context.get_metadata = MagicMock(return_value={})
        primary_llm: MagicMock = MagicMock()
        # run_it() also reads the tool caller, invocation context, LLM and origin.
        copy_update: Dict[str, Any] = {
            "agent_chain": agent_chain,
            "tool_caller": tool_caller,
            "invocation_context": invocation_context,
            "primary_llm": primary_llm,
            "origin": [],
        }
        run_it_runnable: RunContextRunnable = runnable.model_copy(update=copy_update)

        # Real token counting needs an LLM factory and an executor,
        # so for this test count_tokens() only awaits the agent chain.
        count_tokens: AsyncMock = AsyncMock(side_effect=TestRunContextRunnable._await_awaitable)
        with patch.object(LangChainTokenCounter, "count_tokens", new=count_tokens):
            await run_it_runnable.run_it({})

        return agent_chain.astream.call_count

    @staticmethod
    async def _await_awaitable(awaitable: Awaitable, max_execution_seconds: float = None) -> Any:
        """
        Stand-in for LangChainTokenCounter.count_tokens() that runs the agent chain without token counting.

        :param awaitable: The agent chain invocation to run
        :param max_execution_seconds: Not used; there is no time limit in these tests
        :return: Whatever the awaitable returns
        """
        _ = max_execution_seconds
        return await awaitable

    @staticmethod
    def _rate_limit_error() -> RateLimitError:
        """
        Builds the retryable error that the max_attempts tests raise from the agent chain.

        :return: An OpenAI rate-limit error, which invoke_agent_chain() retries
        """
        # The SDK error only reads request, status_code and headers from its response.
        response: MagicMock = MagicMock(status_code=429)
        return RateLimitError("rate limited", response=response, body=None)

    @staticmethod
    def _record_history_length(lengths: List[int], chat_history: List[BaseMessage],
                               message: BaseMessage, *_args: Any, **_kwargs: Any) -> None:
        """
        Note how many messages the chat history holds when the journal is written to,
        standing in for Journal.write_message.

        :param lengths: The list that collects the chat history length at each write
        :param chat_history: The chat history being watched
        :param message: The message being journaled (ignored)
        :param _args: Further positional arguments write_message accepts; ignored
        :param _kwargs: Further keyword arguments write_message accepts; ignored
        """
        _ = message
        lengths.append(len(chat_history))

    async def test_invoke_agent_chain_appends_tool_exchange_before_answer(self) -> None:
        """
        The tool call and its result are appended to the chat history before the
        answer is journaled, so the history reads call, result, answer.
        """
        human: HumanMessage = HumanMessage(content="question", id="h1")
        chat_history: List[BaseMessage] = []
        lengths: List[int] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(self._record_history_length, lengths, chat_history))
        agent_chain: MagicMock = MagicMock()
        tool_turn: Dict[str, Any] = RunContextRunnableTestHelpers.tool_turn_state(human)
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of, tool_turn))
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal, chat_history=chat_history, agent_chain=agent_chain,
            error_detector=error_detector, logger=MagicMock(), sensitive_logger=MagicMock())

        await runnable.invoke_agent_chain({"messages": [human]}, {}, 1)

        self.assertEqual(lengths, [2])
        self.assertIsInstance(chat_history[0], AIMessage)
        self.assertEqual(chat_history[0].tool_calls, [RunContextRunnableTestHelpers.tool_call("toolu_1")])
        self.assertIsInstance(chat_history[1], ToolMessage)

    async def test_invoke_agent_chain_records_tool_exchange_when_a_later_step_fails(self) -> None:
        """
        A tool round that completed before a later step failed is in the history when
        the error answer is journaled: it was recorded from the state the chain reached.
        """
        human: HumanMessage = HumanMessage(content="question", id="h1")
        state: Dict[str, Any] = RunContextRunnableTestHelpers.tool_turn_state(human)
        reached: Dict[str, Any] = {"messages": state.get("messages")[:-1]}  # the round is done, no answer yet
        chat_history: List[BaseMessage] = []
        lengths: List[int] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(self._record_history_length, lengths, chat_history))
        agent_chain: MagicMock = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of, reached,
                                                            RuntimeError("Server error '504 Gateway Time-out'")))
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        sensitive_logger: MagicMock = MagicMock()
        sensitive_logger.should_log = MagicMock(return_value=True)
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal, chat_history=chat_history, agent_chain=agent_chain,
            error_detector=error_detector, logger=MagicMock(), sensitive_logger=sensitive_logger)

        await runnable.invoke_agent_chain({"messages": [human]}, {}, 1)

        self.assertEqual(lengths, [2])
        self.assertEqual(chat_history[0].tool_calls, [RunContextRunnableTestHelpers.tool_call("toolu_1")])
        self.assertIsInstance(chat_history[1], ToolMessage)
        self.assertEqual(chat_history[1].tool_call_id, "toolu_1")

    async def test_invoke_agent_chain_records_a_round_compacted_out_of_the_state(self) -> None:
        """
        A tool round recorded from an earlier state stays in the history when a later
        state no longer holds it, as after a summarization; the next round is recorded once.
        """
        human: HumanMessage = HumanMessage(content="question", id="h1")
        first_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("toolu_1")])
        first_result: ToolMessage = ToolMessage(content="{'running_cost': 3.0}", tool_call_id="toolu_1")
        second_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("toolu_2")])
        second_result: ToolMessage = ToolMessage(content="{'running_cost': 6.0}", tool_call_id="toolu_2")
        summary: HumanMessage = HumanMessage(content="Here is a summary of the conversation to date.", id="s1")
        before: Dict[str, Any] = {"messages": [human, first_call, first_result]}
        after: Dict[str, Any] = {"messages": [summary, second_call, second_result, AIMessage(content="the answer")]}
        chat_history: List[BaseMessage] = []
        lengths: List[int] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(self._record_history_length, lengths, chat_history))
        agent_chain: MagicMock = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of, before, after))
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal, chat_history=chat_history, agent_chain=agent_chain,
            error_detector=error_detector, logger=MagicMock(), sensitive_logger=MagicMock())

        await runnable.invoke_agent_chain({"messages": [human]}, {}, 1)

        self.assertEqual(lengths, [4])
        self.assertEqual(chat_history[0].tool_calls, [RunContextRunnableTestHelpers.tool_call("toolu_1")])
        self.assertEqual(chat_history[1].tool_call_id, "toolu_1")
        self.assertEqual(chat_history[2].tool_calls, [RunContextRunnableTestHelpers.tool_call("toolu_2")])
        self.assertEqual(chat_history[3].tool_call_id, "toolu_2")

    async def test_invoke_agent_chain_keeps_two_streamed_rounds_that_share_a_call_id(self) -> None:
        """
        Two rounds of one turn that reuse a call id are both recorded as the chain
        streams, each once: rounds are told apart by message id, as LangGraph gives
        every message in the state an id.
        """
        human: HumanMessage = HumanMessage(content="question", id="h1")
        first_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("call_1")],
                                          id="ai_1")
        first_result: ToolMessage = ToolMessage(content="{'running_cost': 3.0}", tool_call_id="call_1", id="t_1")
        second_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("call_1")],
                                           id="ai_2")
        second_result: ToolMessage = ToolMessage(content="{'running_cost': 6.0}", tool_call_id="call_1", id="t_2")
        first_round: Dict[str, Any] = {"messages": [human, first_call, first_result]}
        second_round: Dict[str, Any] = {"messages": [human, first_call, first_result, second_call, second_result]}
        answered: Dict[str, Any] = {"messages": second_round.get("messages") + [AIMessage(content="the answer",
                                                                                          id="ai_3")]}
        chat_history: List[BaseMessage] = []
        lengths: List[int] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(self._record_history_length, lengths, chat_history))
        agent_chain: MagicMock = MagicMock()
        agent_chain.astream = MagicMock(side_effect=partial(RunContextRunnableTestHelpers.stream_of,
                                                            first_round, second_round, answered))
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal, chat_history=chat_history, agent_chain=agent_chain,
            error_detector=error_detector, logger=MagicMock(), sensitive_logger=MagicMock())

        await runnable.invoke_agent_chain({"messages": [human]}, {}, 1)

        self.assertEqual(lengths, [4])
        self.assertEqual(chat_history[1].content, "{'running_cost': 3.0}")
        self.assertEqual(chat_history[2].tool_calls, [RunContextRunnableTestHelpers.tool_call("call_1")])
        self.assertEqual(chat_history[3].content, "{'running_cost': 6.0}")

    async def test_invoke_agent_chain_keeps_a_retry_round_that_reuses_a_call_id(self) -> None:
        """
        A retry whose round reuses a call id of the failed attempt keeps both rounds:
        the retry's AIMessage has its own message id, so its round is recorded too.
        """
        human: HumanMessage = HumanMessage(content="question", id="h1")
        first_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("call_1")],
                                          id="ai_1")
        first_result: ToolMessage = ToolMessage(content="{'running_cost': 3.0}", tool_call_id="call_1", id="t_1")
        retry_call: AIMessage = AIMessage(content="", tool_calls=[RunContextRunnableTestHelpers.tool_call("call_1")],
                                          id="ai_2")
        retry_result: ToolMessage = ToolMessage(content="{'running_cost': 6.0}", tool_call_id="call_1", id="t_2")
        failed_round: Dict[str, Any] = {"messages": [human, first_call, first_result]}
        retry_round: Dict[str, Any] = {"messages": [human, retry_call, retry_result]}
        answered: Dict[str, Any] = {"messages": retry_round.get("messages") + [AIMessage(content="the answer",
                                                                                         id="ai_3")]}
        chat_history: List[BaseMessage] = []
        lengths: List[int] = []
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock(side_effect=partial(self._record_history_length, lengths, chat_history))
        agent_chain: MagicMock = MagicMock()
        # The first attempt fails after its round. The retry starts again from the same inputs.
        agent_chain.astream = MagicMock(side_effect=[
            RunContextRunnableTestHelpers.state_stream(failed_round, KeyError("missing")),
            RunContextRunnableTestHelpers.state_stream(retry_round, answered),
        ])
        error_detector: MagicMock = MagicMock()
        error_detector.handle_error = MagicMock(side_effect=RunContextRunnableTestHelpers.passthrough)
        # should_log() is True, so the retry notice is journaled too.
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal, chat_history=chat_history, agent_chain=agent_chain,
            error_detector=error_detector, logger=MagicMock(),
            sensitive_logger=MagicMock(should_log=MagicMock(return_value=True)))

        await runnable.invoke_agent_chain({"messages": [human]}, {}, 2)

        # The retry notice is journaled after the failed attempt's round, the answer after both rounds.
        self.assertEqual(lengths, [2, 4])
        self.assertEqual(chat_history[1].content, "{'running_cost': 3.0}")
        self.assertEqual(chat_history[2].tool_calls, [RunContextRunnableTestHelpers.tool_call("call_1")])
        self.assertEqual(chat_history[3].content, "{'running_cost': 6.0}")
