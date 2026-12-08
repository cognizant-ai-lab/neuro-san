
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
from typing import Optional
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import httpx

from neuro_san.internals.run_context.langchain.core.retry_backoff import RetryBackoff


class TestRetryBackoff(IsolatedAsyncioTestCase):  # pylint: disable=too-many-public-methods
    """
    Tests for RetryBackoff: duration parsing, server retry hint extraction,
    llm_config/default_config precedence, jittered exponential backoff calculation,
    and execution budget capping.
    """

    def setUp(self) -> None:
        """
        Isolate tests from real asyncio.sleep delays while preserving the original method.
        """
        self.original_do_sleep = RetryBackoff.do_sleep
        self.mock_do_sleep = AsyncMock()
        sleep_patcher = patch.object(RetryBackoff, "do_sleep", self.mock_do_sleep)
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_parse_duration_seconds(self) -> None:
        """
        parse_duration_seconds handles floats, ints, strings with/without 's', and rejects invalid types.
        """
        self.assertEqual(4.15, RetryBackoff.parse_duration_seconds(4.15))
        self.assertEqual(5.0, RetryBackoff.parse_duration_seconds(5))
        self.assertEqual(0.0, RetryBackoff.parse_duration_seconds(0))
        self.assertEqual(12.34, RetryBackoff.parse_duration_seconds("12.34s"))
        self.assertEqual(7.5, RetryBackoff.parse_duration_seconds(" 7.5s "))
        self.assertEqual(10.0, RetryBackoff.parse_duration_seconds("10"))
        self.assertIsNone(RetryBackoff.parse_duration_seconds(True))
        self.assertIsNone(RetryBackoff.parse_duration_seconds(False))
        self.assertIsNone(RetryBackoff.parse_duration_seconds("not-a-number"))
        self.assertIsNone(RetryBackoff.parse_duration_seconds(None))
        self.assertIsNone(RetryBackoff.parse_duration_seconds({}))

    def test_parse_duration_seconds_rejects_negative_values(self) -> None:
        """
        parse_duration_seconds rejects negative durations so a bad header or value
        cannot yield a negative delay.
        """
        self.assertIsNone(RetryBackoff.parse_duration_seconds(-1))
        self.assertIsNone(RetryBackoff.parse_duration_seconds(-2.5))
        self.assertIsNone(RetryBackoff.parse_duration_seconds("-5s"))
        self.assertIsNone(RetryBackoff.parse_duration_seconds("-0.1"))

    def test_extract_server_retry_delay_from_structured_details(self) -> None:
        """
        extract_server_retry_delay extracts retryDelay from Google RPC structured details.
        """
        error: Exception = Exception("429 Resource Exhausted")
        error.details = {
            "error": {
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "4.25s"}
                ]
            }
        }
        delay: Optional[float] = RetryBackoff.extract_server_retry_delay(error)
        self.assertEqual(4.25, delay)

    def test_extract_server_retry_delay_from_response_headers(self) -> None:
        """
        extract_server_retry_delay extracts retry delay from HTTP Retry-After headers.
        """
        error: Exception = Exception("Too Many Requests")
        mock_response: MagicMock = MagicMock()
        mock_response.headers = {"Retry-After": "15"}
        error.response = mock_response

        delay: Optional[float] = RetryBackoff.extract_server_retry_delay(error)
        self.assertEqual(15.0, delay)

    def test_extract_server_retry_delay_from_lowercase_retry_after_header(self) -> None:
        """
        extract_server_retry_delay extracts retry delay from lowercase retry-after response headers.
        """
        error: Exception = Exception("Too Many Requests")
        mock_response: MagicMock = MagicMock()
        mock_response.headers = {"retry-after": "18.5"}
        error.response = mock_response

        delay: Optional[float] = RetryBackoff.extract_server_retry_delay(error)
        self.assertEqual(18.5, delay)

    def test_extract_server_retry_delay_from_mapping_headers(self) -> None:
        """
        Real OpenAI and Anthropic SDK errors expose httpx.Headers, which is a
        collections.abc.Mapping rather than a plain dict.
        """
        error: Exception = Exception("Too Many Requests")
        mock_response: MagicMock = MagicMock()
        mock_response.headers = httpx.Headers({"Retry-After": "12"})
        error.response = mock_response

        delay: Optional[float] = RetryBackoff.extract_server_retry_delay(error)
        self.assertEqual(12.0, delay)

    def test_extract_server_retry_delay_from_regex_text(self) -> None:
        """
        extract_server_retry_delay extracts retry delay from error message text via regex.
        """
        error1: Exception = Exception("Rate limit exceeded. Please retry in 17.5s.")
        self.assertEqual(17.5, RetryBackoff.extract_server_retry_delay(error1))

        error2: Exception = Exception("Quota hit; wait for 8 seconds before retrying.")
        self.assertEqual(8.0, RetryBackoff.extract_server_retry_delay(error2))

        error3: Exception = Exception("Backoff after 3.2 sec.")
        self.assertEqual(3.2, RetryBackoff.extract_server_retry_delay(error3))

        error_none: Exception = Exception("Generic transient network failure.")
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_none))
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(None))

    def test_extract_server_retry_delay_matches_openai_try_again_wording(self) -> None:
        """
        extract_server_retry_delay matches OpenAI's standard rate-limit error phrasing.
        """
        error: Exception = Exception(
            "Rate limit reached for gpt-4o in organization org-x on tokens per min: "
            "Limit 30000, Used 30000. Please try again in 20s."
        )
        self.assertEqual(20.0, RetryBackoff.extract_server_retry_delay(error))

    def test_extract_server_retry_delay_with_malformed_structures(self) -> None:
        """
        extract_server_retry_delay safely handles malformed details and response headers.
        """
        error_non_dict_error: Exception = Exception("Failed")
        error_non_dict_error.details = {"error": "not-a-dict"}
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_non_dict_error))

        error_non_list_details: Exception = Exception("Failed")
        error_non_list_details.details = {"error": {"details": "not-a-list"}}
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_non_list_details))

        error_missing_retry_delay: Exception = Exception("Failed")
        error_missing_retry_delay.details = {"error": {"details": [{"code": 429}]}}
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_missing_retry_delay))

        error_non_dict_headers: Exception = Exception("Failed")
        mock_response_bad_headers: MagicMock = MagicMock()
        mock_response_bad_headers.headers = "not-a-dict"
        error_non_dict_headers.response = mock_response_bad_headers
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_non_dict_headers))

        error_unrelated_headers: Exception = Exception("Failed")
        mock_response_other: MagicMock = MagicMock()
        mock_response_other.headers = {"content-type": "application/json"}
        error_unrelated_headers.response = mock_response_other
        self.assertIsNone(RetryBackoff.extract_server_retry_delay(error_unrelated_headers))

    def test_config_precedence_llm_config_over_default_config(self) -> None:
        """
        Per-agent llm_config values override default_llm_config values, which override built-in defaults.
        """
        default_llm_config: Dict[str, Any] = {
            "retry_base_delay_seconds": 2.0,
            "retry_max_delay_seconds": 30.0,
            "retry_quota_cap_seconds": 45.0,
        }
        llm_config: Dict[str, Any] = {
            "retry_base_delay_seconds": 0.5,
        }
        backoff: RetryBackoff = RetryBackoff(
            llm_config=llm_config,
            default_llm_config=default_llm_config,
        )
        self.assertEqual(0.5, backoff.base_delay_seconds)
        self.assertEqual(30.0, backoff.max_delay_seconds)
        self.assertEqual(45.0, backoff.quota_cap_seconds)

    def test_config_invalid_values_fall_back_to_defaults(self) -> None:
        """
        Invalid or negative llm_config retry settings fall back to default_llm_config or built-in defaults.
        """
        backoff: RetryBackoff = RetryBackoff(
            llm_config={
                "retry_base_delay_seconds": -3.0,
                "retry_max_delay_seconds": "not-a-float",
                "retry_quota_cap_seconds": True,
            },
            default_llm_config={
                "retry_base_delay_seconds": 2.5,
            },
        )
        self.assertEqual(2.5, backoff.base_delay_seconds)
        self.assertEqual(RetryBackoff.DEFAULT_MAX_DELAY_SECONDS, backoff.max_delay_seconds)
        self.assertEqual(RetryBackoff.DEFAULT_QUOTA_CAP_SECONDS, backoff.quota_cap_seconds)

    def test_from_runnable_context_reads_agent_spec_and_factory_defaults(self) -> None:
        """
        from_runnable_context resolves default_config from invocation_context's llm_factory
        and falls back to tool_caller's agent_spec llm_config when explicit llm_config is None.
        """
        llm_factory: MagicMock = MagicMock()
        llm_factory.get_llm_infos.return_value = {
            "default_config": {
                "retry_base_delay_seconds": 3.0,
                "retry_max_delay_seconds": 40.0,
                "retry_quota_cap_seconds": 50.0,
            }
        }
        invocation_context: MagicMock = MagicMock()
        invocation_context.get_llm_factory.return_value = llm_factory

        tool_caller: MagicMock = MagicMock()
        tool_caller.get_agent_tool_spec.return_value = {
            "llm_config": {
                "retry_max_delay_seconds": 15.0,
            }
        }

        backoff: RetryBackoff = RetryBackoff.from_runnable_context(
            invocation_context=invocation_context,
            tool_caller=tool_caller,
            max_execution_seconds=120.0,
        )
        self.assertEqual(3.0, backoff.base_delay_seconds)
        self.assertEqual(15.0, backoff.max_delay_seconds)
        self.assertEqual(50.0, backoff.quota_cap_seconds)
        self.assertEqual(120.0, backoff.max_execution_seconds)

    def test_calculate_backoff_delay_exponential_with_jitter(self) -> None:
        """
        calculate_backoff_delay produces full jitter exponential backoff bounded by retry_max_delay_seconds.
        """
        backoff: RetryBackoff = RetryBackoff(
            llm_config={
                "retry_base_delay_seconds": 2.0,
                "retry_max_delay_seconds": 10.0,
            }
        )
        delay_attempt_0: float = backoff.calculate_backoff_delay(0, None)
        self.assertGreaterEqual(delay_attempt_0, 0.0)
        self.assertLessEqual(delay_attempt_0, 2.0)

        delay_attempt_1: float = backoff.calculate_backoff_delay(1, None)
        self.assertGreaterEqual(delay_attempt_1, 0.0)
        self.assertLessEqual(delay_attempt_1, 4.0)

        delay_attempt_5: float = backoff.calculate_backoff_delay(5, None)
        self.assertGreaterEqual(delay_attempt_5, 0.0)
        self.assertLessEqual(delay_attempt_5, 10.0)

    def test_calculate_backoff_delay_with_server_hint(self) -> None:
        """
        calculate_backoff_delay honors server retry hint plus jitter margin, capped by retry_quota_cap_seconds.
        """
        backoff: RetryBackoff = RetryBackoff(
            llm_config={
                "retry_quota_cap_seconds": 20.0,
            }
        )
        error: Exception = Exception("Please retry in 10.0s")
        delay: float = backoff.calculate_backoff_delay(0, error)
        self.assertGreaterEqual(delay, 10.5)
        self.assertLessEqual(delay, 12.0)

        large_error: Exception = Exception("Please retry in 100.0s")
        capped_delay: float = backoff.calculate_backoff_delay(0, large_error)
        self.assertEqual(20.0, capped_delay)

    async def test_sleep_before_retry_calls_do_sleep(self) -> None:
        """
        sleep_before_retry calculates delay and awaits do_sleep.
        """
        backoff: RetryBackoff = RetryBackoff()
        error: Exception = Exception("Please retry in 5.0s")

        await backoff.sleep_before_retry(0, error)

        self.mock_do_sleep.assert_awaited_once()
        awaited_delay: float = self.mock_do_sleep.call_args[0][0]
        self.assertGreaterEqual(awaited_delay, 5.5)
        self.assertLessEqual(awaited_delay, 7.0)

    async def test_sleep_before_retry_caps_delay_to_remaining_budget(self) -> None:
        """
        sleep_before_retry caps the sleep to the caller's remaining max_execution_seconds
        budget so backoff alone cannot push a call past its overall timeout.
        """
        backoff: RetryBackoff = RetryBackoff(max_execution_seconds=5.0)
        with patch.object(RetryBackoff, "calculate_backoff_delay", return_value=50.0):
            with patch.object(RetryBackoff, "get_remaining_seconds", return_value=5.0):
                await backoff.sleep_before_retry(0, None)
                self.mock_do_sleep.assert_awaited_once_with(5.0)

    async def test_sleep_before_retry_skips_when_delay_is_zero(self) -> None:
        """
        sleep_before_retry does not call do_sleep if delay is zero.
        """
        backoff: RetryBackoff = RetryBackoff()
        with patch.object(RetryBackoff, "calculate_backoff_delay", return_value=0.0):
            await backoff.sleep_before_retry(0, None)
            self.mock_do_sleep.assert_not_awaited()

    async def test_sleep_before_retry_logs_with_sensitive_logger(self) -> None:
        """
        sleep_before_retry logs an info message when sensitive_logger is provided.
        """
        sensitive_logger: MagicMock = MagicMock()
        backoff: RetryBackoff = RetryBackoff(sensitive_logger=sensitive_logger)
        with patch.object(RetryBackoff, "calculate_backoff_delay", return_value=1.5):
            await backoff.sleep_before_retry(2, None)
            self.mock_do_sleep.assert_awaited_once_with(1.5)
            sensitive_logger.info.assert_called_once()
            call_args: Any = sensitive_logger.info.call_args[0]
            self.assertIn("Backing off for", call_args[0])
            self.assertEqual(1.5, call_args[1])
            self.assertEqual(3, call_args[2])

    async def test_do_sleep_awaits_asyncio_sleep(self) -> None:
        """
        do_sleep delegates to asyncio.sleep with the provided delay.
        """
        backoff: RetryBackoff = RetryBackoff()
        with patch("asyncio.sleep", new_callable=AsyncMock) as mock_asyncio_sleep:
            await self.original_do_sleep(backoff, 2.5)
            mock_asyncio_sleep.assert_awaited_once_with(2.5)
