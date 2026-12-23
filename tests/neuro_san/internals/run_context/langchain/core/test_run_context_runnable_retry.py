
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
from typing import Tuple
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import call
from unittest.mock import patch

from openai import RateLimitError

from neuro_san.internals.run_context.langchain.core.retry_backoff import RetryBackoff
from neuro_san.internals.run_context.langchain.core.run_context_runnable import RunContextRunnable
from tests.neuro_san.internals.run_context.langchain.core.run_context_runnable_test_helpers import \
    RunContextRunnableTestHelpers


class TestRunContextRunnableRetry(IsolatedAsyncioTestCase):
    """
    Tests for RunContextRunnable retry backoff integration and rate-limit billing error handling.
    """

    @staticmethod
    def _make_runnable(llm_config: Dict[str, Any] = None) -> Tuple[RunContextRunnable, MagicMock]:
        """
        Build a minimal RunContextRunnable wired to a mocked journal for retry tests.

        :param llm_config: Optional llm_config to attach to the runnable
        :return: Tuple of (runnable, mocked_journal)
        """
        journal: MagicMock = MagicMock()
        journal.write_message = AsyncMock()
        runnable: RunContextRunnable = RunContextRunnable.model_construct(
            journal=journal,
            logger=MagicMock(),
            sensitive_logger=MagicMock(),
            error_detector=MagicMock(handle_error=RunContextRunnableTestHelpers.passthrough),
            chat_history=None,
            llm_config=llm_config,
        )
        return runnable, journal

    async def test_invoke_agent_chain_progresses_attempt_index_and_skips_sleep_after_final_failure(self) -> None:
        """
        invoke_agent_chain sleeps with incrementing zero-based attempt indices between retries
        and does not sleep after the final failed attempt.
        """
        runnable, _journal = self._make_runnable()
        err1: RateLimitError = RateLimitError(
            message="Please retry in 1.0s",
            response=MagicMock(status_code=429, headers={}),
            body=None,
        )
        err2: RateLimitError = RateLimitError(
            message="Please retry in 2.0s",
            response=MagicMock(status_code=429, headers={}),
            body=None,
        )
        err3: RateLimitError = RateLimitError(
            message="Please retry in 3.0s",
            response=MagicMock(status_code=429, headers={}),
            body=None,
        )
        run_chain_mock: AsyncMock = AsyncMock(side_effect=[err1, err2, err3])

        with patch.object(RunContextRunnable, "run_chain", new=run_chain_mock):
            with patch.object(RetryBackoff, "sleep_before_retry", new_callable=AsyncMock) as mock_sleep:
                await runnable.invoke_agent_chain(inputs={"input": "test"}, runnable_config={}, max_attempts=3)
                self.assertEqual(mock_sleep.await_args_list, [call(0, err1), call(1, err2)])

        self.assertEqual(run_chain_mock.await_count, 3)

    async def test_invoke_agent_chain_does_not_sleep_on_non_retryable_exception(self) -> None:
        """
        Non-retryable exceptions abort immediately without calling RetryBackoff.sleep_before_retry.
        """
        runnable, _journal = self._make_runnable()
        run_chain_mock: AsyncMock = AsyncMock(side_effect=RuntimeError("unexpected middleware crash"))

        with patch.object(RunContextRunnable, "run_chain", new=run_chain_mock):
            with patch.object(RetryBackoff, "sleep_before_retry", new_callable=AsyncMock) as mock_sleep:
                await runnable.invoke_agent_chain(inputs={"input": "test"}, runnable_config={}, max_attempts=3)
                mock_sleep.assert_not_awaited()

        run_chain_mock.assert_awaited_once()

    async def test_invoke_agent_chain_forwards_llm_config_and_budget_to_retry_backoff(self) -> None:
        """
        invoke_agent_chain forwards its llm_config and max_execution_seconds into
        RetryBackoff.from_runnable_context.
        """
        llm_config: Dict[str, Any] = {"retry_base_delay_seconds": 0.25}
        runnable, _journal = self._make_runnable(llm_config=llm_config)
        run_chain_mock: AsyncMock = AsyncMock(return_value={"output": "ok"})

        with patch.object(RunContextRunnable, "run_chain", new=run_chain_mock):
            with patch.object(RetryBackoff, "from_runnable_context",
                              wraps=RetryBackoff.from_runnable_context) as mock_factory:
                await runnable.invoke_agent_chain(
                    inputs={"input": "test"},
                    runnable_config={},
                    max_attempts=2,
                    max_execution_seconds=45.0,
                )
                mock_factory.assert_called_once()
                kwargs: Dict[str, Any] = mock_factory.call_args.kwargs
                self.assertEqual(kwargs.get("llm_config"), llm_config)
                self.assertEqual(kwargs.get("max_execution_seconds"), 45.0)

    async def test_rate_limit_error_with_api_key_message_stops_retrying(self) -> None:
        """
        A rate-limit-typed error whose message is an API-key/billing problem (e.g. Gemini's
        "prepayment credits are depleted" or OpenAI's "insufficient_quota") stops retrying
        immediately and journals the friendly API key guidance.
        """
        cases: List[Tuple[str, str]] = [
            ("400 Your prepayment credits are depleted. Please top up your balance.", "GOOGLE_API_KEY"),
            (
                "Error code: 429 - {'error': {'message': 'You exceeded your current quota, please check "
                "your plan and billing details.', 'type': 'insufficient_quota', 'code': 'insufficient_quota'}}",
                "OPENAI_API_KEY",
            ),
        ]
        # Verify each provider's billing/quota 429 fails fast without retrying.
        error_message: str = ""
        expected_key: str = ""
        for error_message, expected_key in cases:
            with self.subTest(expected_key=expected_key):
                runnable, journal = self._make_runnable()
                billing_error: RateLimitError = RateLimitError(
                    message=error_message,
                    response=MagicMock(status_code=429, headers={}),
                    body=None,
                )
                run_chain_mock: AsyncMock = AsyncMock(side_effect=billing_error)

                with patch.object(RunContextRunnable, "run_chain", new=run_chain_mock):
                    with patch.object(RetryBackoff, "sleep_before_retry", new_callable=AsyncMock) as mock_sleep:
                        await runnable.invoke_agent_chain(inputs={"input": "test"}, runnable_config={}, max_attempts=3)
                        mock_sleep.assert_not_awaited()

                run_chain_mock.assert_awaited_once()
                written_message: Any = journal.write_message.await_args.args[0]
                self.assertIn(expected_key, written_message.content)

    async def test_gemini_transient_quota_rate_limit_is_retried_with_backoff(self) -> None:
        """
        A transient Gemini 429 RESOURCE_EXHAUSTED error containing "You exceeded your current quota"
        must be retried with backoff rather than aborted with OPENAI_API_KEY guidance.
        """
        runnable, journal = self._make_runnable()
        gemini_rate_limit: RateLimitError = RateLimitError(
            message=(
                "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota, "
                "please check your plan and billing details. Please retry in 14s.', 'status': 'RESOURCE_EXHAUSTED'}}"
            ),
            response=MagicMock(status_code=429, headers={}),
            body=None,
        )
        run_chain_mock: AsyncMock = AsyncMock(side_effect=[gemini_rate_limit, {"output": "Recovered"}])

        with patch.object(RunContextRunnable, "run_chain", new=run_chain_mock):
            with patch.object(RetryBackoff, "sleep_before_retry", new_callable=AsyncMock) as mock_sleep:
                await runnable.invoke_agent_chain(inputs={"input": "test"}, runnable_config={}, max_attempts=2)
                mock_sleep.assert_awaited_once_with(0, gemini_rate_limit)

        self.assertEqual(run_chain_mock.await_count, 2)
        written_message: Any = journal.write_message.await_args.args[0]
        self.assertEqual(written_message.content, "Recovered")
