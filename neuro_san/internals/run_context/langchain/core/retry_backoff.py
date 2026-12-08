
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

import asyncio
from collections.abc import Mapping
from logging import Logger
from logging import getLogger
import math
import random
import re
from time import monotonic
from typing import Any
from typing import List
from typing import Optional
from typing import Pattern
from typing import Set
from typing import Tuple

from leaf_common.logging.sensitive_logger import SensitiveLogger

from neuro_san.internals.interfaces.context_type_llm_factory import ContextTypeLlmFactory
from neuro_san.internals.interfaces.invocation_context import InvocationContext
from neuro_san.internals.run_context.interfaces.tool_caller import ToolCaller


class RetryBackoff:
    """
    Computes and executes exponential backoff with full jitter between retryable
    LLM calls, honoring provider-supplied retry delay hints (Google RPC retryDelay,
    HTTP Retry-After headers, or error text) and capping sleeps to the remaining
    execution time budget.

    Retry parameters can be configured in default_llm_info.hocon's default_config,
    in an agent network's top-level llm_config, or per-agent in llm_config:
        - retry_base_delay_seconds (default: 1.0)
        - retry_max_delay_seconds (default: 60.0)
        - retry_quota_cap_seconds (default: 60.0)
    """

    DEFAULT_BASE_DELAY_SECONDS: float = 1.0
    DEFAULT_MAX_DELAY_SECONDS: float = 60.0
    DEFAULT_QUOTA_CAP_SECONDS: float = 60.0

    BASE_DELAY_KEY: str = "retry_base_delay_seconds"
    MAX_DELAY_KEY: str = "retry_max_delay_seconds"
    QUOTA_CAP_KEY: str = "retry_quota_cap_seconds"

    # Cap exponent input to avoid OverflowError on very large max_attempts values.
    MAX_EXPONENT_ATTEMPT: int = 60

    # Regex pattern to extract server retry delay hints from exception text.
    # "try again" covers OpenAI's actual rate-limit wording ("Please try again in 20s.").
    # Trailing \b avoids false matches on phrases like "wait for 2 sessions".
    RETRY_DELAY_PATTERN: Pattern[str] = re.compile(
        r"(?:retry|try again|wait|backoff)\s+(?:after|for|in)\s+([0-9]+(?:\.[0-9]+)?)\s*s(?:ec(?:ond)?s?)?\b",
        re.IGNORECASE
    )

    def __init__(self,
                 llm_config: Optional[Mapping[str, Any]] = None,
                 default_llm_config: Optional[Mapping[str, Any]] = None,
                 max_execution_seconds: Optional[float] = None,
                 sensitive_logger: Optional[SensitiveLogger] = None) -> None:
        """
        Constructor.

        :param llm_config: The effective agent/network llm_config dictionary, if any
        :param default_llm_config: The default_config dictionary from llm_info, if any
        :param max_execution_seconds: The overall time budget for the call, if any.
                    Backoff sleeps are capped to whatever remains of this budget.
        :param sensitive_logger: Optional SensitiveLogger used to record backoff sleep durations
        """
        self.logger: Logger = getLogger(self.__class__.__name__)
        self.base_delay_seconds: float = self._resolve_float_setting(
            self.BASE_DELAY_KEY, llm_config, default_llm_config, self.DEFAULT_BASE_DELAY_SECONDS
        )
        self.max_delay_seconds: float = self._resolve_float_setting(
            self.MAX_DELAY_KEY, llm_config, default_llm_config, self.DEFAULT_MAX_DELAY_SECONDS
        )
        self.quota_cap_seconds: float = self._resolve_float_setting(
            self.QUOTA_CAP_KEY, llm_config, default_llm_config, self.DEFAULT_QUOTA_CAP_SECONDS
        )
        self.max_execution_seconds: Optional[float] = max_execution_seconds
        self.start_time: float = monotonic()
        self.sensitive_logger: Optional[SensitiveLogger] = sensitive_logger

    @classmethod
    def from_runnable_context(cls,
                              invocation_context: Optional[InvocationContext] = None,
                              tool_caller: Optional[ToolCaller] = None,
                              llm_config: Optional[Mapping[str, Any]] = None,
                              max_execution_seconds: Optional[float] = None,
                              sensitive_logger: Optional[SensitiveLogger] = None) -> RetryBackoff:
        """
        Build a RetryBackoff using llm_config and llm_info default_config resolved from
        the active runnable context.

        :param invocation_context: The InvocationContext providing the llm factory, if any
        :param tool_caller: The ToolCaller providing the agent tool spec, if any
        :param llm_config: The explicit llm_config for the agent, if provided
        :param max_execution_seconds: The overall execution budget for the call, if any
        :param sensitive_logger: Optional SensitiveLogger used to record backoff sleep durations
        :return: A configured RetryBackoff instance
        """
        effective_llm_config: Optional[Mapping[str, Any]] = llm_config
        if effective_llm_config is None and tool_caller is not None:
            agent_spec: Any = tool_caller.get_agent_tool_spec()
            if isinstance(agent_spec, Mapping):
                spec_llm_config: Any = agent_spec.get("llm_config")
                if isinstance(spec_llm_config, Mapping):
                    effective_llm_config = spec_llm_config

        default_llm_config: Optional[Mapping[str, Any]] = None
        if invocation_context is not None:
            llm_factory: Optional[ContextTypeLlmFactory] = invocation_context.get_llm_factory()
            if llm_factory is not None:
                llm_infos: Any = llm_factory.get_llm_infos()
                if isinstance(llm_infos, Mapping):
                    raw_default: Any = llm_infos.get("default_config")
                    if isinstance(raw_default, Mapping):
                        default_llm_config = raw_default

        return cls(
            llm_config=effective_llm_config,
            default_llm_config=default_llm_config,
            max_execution_seconds=max_execution_seconds,
            sensitive_logger=sensitive_logger,
        )

    def _resolve_float_setting(self,
                               key: str,
                               llm_config: Optional[Mapping[str, Any]],
                               default_llm_config: Optional[Mapping[str, Any]],
                               fallback: float) -> float:
        """
        Resolve a finite, non-negative float setting from llm_config, then
        default_llm_config, then fallback.

        :param key: The configuration key name
        :param llm_config: Per-agent/network llm_config dictionary, if any
        :param default_llm_config: Default config dictionary from llm_info, if any
        :param fallback: Built-in default value if unset or invalid
        :return: Resolved finite non-negative float value
        """
        sources: Tuple[Optional[Mapping[str, Any]], ...] = (llm_config, default_llm_config)
        # Check higher-precedence config sources first.
        source: Optional[Mapping[str, Any]] = None
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            raw_value: Any = source.get(key)
            if raw_value is None:
                continue
            parsed: Optional[float] = self.parse_duration_seconds(raw_value)
            if parsed is not None:
                return parsed
            self.logger.warning(
                "Invalid float value for llm_config.%s (%r); falling back to default.",
                key,
                raw_value,
            )
        return fallback

    @staticmethod
    def parse_duration_seconds(value: Any) -> Optional[float]:
        """
        Coerce a raw number or duration string into finite, non-negative seconds as a float.

        :param value: The value to parse, e.g. 4.15, "4.15s", or "10"
        :return: Finite non-negative float seconds if successfully parsed, or None
        """
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parsed: float = float(value)
            return parsed if math.isfinite(parsed) and parsed >= 0.0 else None
        if isinstance(value, str):
            clean_str: str = value.strip()
            if clean_str.endswith("s"):
                clean_str = clean_str[:-1]
            try:
                parsed = float(clean_str)
                return parsed if math.isfinite(parsed) and parsed >= 0.0 else None
            except ValueError:
                return None
        return None

    @staticmethod
    def _iter_exception_chain(error: BaseException) -> List[BaseException]:
        """
        Return the exception and its causal/context chain without revisiting cycles.

        Providers such as langchain-google-genai wrap the underlying SDK ClientError
        via ``raise ChatGoogleGenerativeAIError(...) from client_error``, placing
        structured ``.details`` and HTTP response attributes on ``__cause__``.

        :param error: The outermost exception
        :return: Ordered list of unique exceptions from outermost to root cause
        """
        chain: List[BaseException] = []
        visited: Set[int] = set()
        current: Optional[BaseException] = error
        while current is not None and id(current) not in visited:
            visited.add(id(current))
            chain.append(current)
            next_error: Optional[BaseException] = current.__cause__
            if next_error is None:
                next_error = current.__context__
            current = next_error
        return chain

    @classmethod
    def _extract_details_retry_delay(cls, error: BaseException) -> Optional[float]:
        """
        Extract retry delay from Google RPC style error.details if present.

        :param error: The exception to inspect
        :return: Extracted delay in seconds, or None
        """
        details: Any = getattr(error, "details", None)
        if not isinstance(details, dict):
            return None
        error_dict: Any = details.get("error", {})
        if not isinstance(error_dict, dict):
            return None
        detail_items: Any = error_dict.get("details", [])
        if not isinstance(detail_items, list):
            return None
        # Inspect each detail item for a retryDelay specification.
        item: Any = None
        for item in detail_items:
            if isinstance(item, dict) and "retryDelay" in item:
                delay: Optional[float] = cls.parse_duration_seconds(item.get("retryDelay"))
                if delay is not None:
                    return delay
        return None

    @classmethod
    def _extract_headers_retry_delay(cls, error: BaseException) -> Optional[float]:
        """
        Extract retry delay from HTTP response headers on the exception if present.

        Supports SDK shapes carrying headers on ``error.headers`` (e.g. OpenRouter),
        ``error.response.headers`` (e.g. OpenAI/Anthropic httpx.Headers), or
        ``error.raw_response.headers``.

        :param error: The exception to inspect
        :return: Extracted delay in seconds, or None
        """
        response: Any = getattr(error, "response", None)
        raw_response: Any = getattr(error, "raw_response", None)
        header_candidates: Tuple[Any, ...] = (
            getattr(error, "headers", None),
            getattr(response, "headers", None) if response is not None else None,
            getattr(raw_response, "headers", None) if raw_response is not None else None,
        )
        # Check each SDK header container (real SDKs often expose httpx.Headers, a Mapping).
        headers: Any = None
        for headers in header_candidates:
            if not isinstance(headers, Mapping):
                continue
            retry_after: Any = headers.get("retry-after")
            if retry_after is None:
                retry_after = headers.get("Retry-After")
            if retry_after is not None:
                parsed: Optional[float] = cls.parse_duration_seconds(retry_after)
                if parsed is not None:
                    return parsed
        return None

    @classmethod
    def _extract_text_retry_delay(cls, error: BaseException) -> Optional[float]:
        """
        Extract retry delay from error text using regex pattern.

        :param error: The exception to inspect
        :return: Extracted delay in seconds, or None
        """
        match: Optional[re.Match[str]] = cls.RETRY_DELAY_PATTERN.search(str(error))
        if match is not None:
            return cls.parse_duration_seconds(match.group(1))
        return None

    @classmethod
    def extract_server_retry_delay(cls, error: Optional[BaseException]) -> Optional[float]:
        """
        Extract a provider-suggested retry delay in seconds from structured error details,
        HTTP headers, or exception text across the exception and its cause chain.

        :param error: The exception to inspect for retry delay hints
        :return: Suggested retry delay in seconds, or None if no hint is found
        """
        if error is None:
            return None

        chain: List[BaseException] = cls._iter_exception_chain(error)

        # Prefer structured Google RPC retryDelay hints first across the exception chain.
        candidate: BaseException = error
        for candidate in chain:
            delay: Optional[float] = cls._extract_details_retry_delay(candidate)
            if delay is not None:
                return delay

        # Next check HTTP Retry-After headers across the exception chain.
        for candidate in chain:
            delay = cls._extract_headers_retry_delay(candidate)
            if delay is not None:
                return delay

        # Finally fall back to text pattern matching across the exception chain.
        for candidate in chain:
            delay = cls._extract_text_retry_delay(candidate)
            if delay is not None:
                return delay

        return None

    def calculate_backoff_delay(self, attempt: int, error: Optional[BaseException] = None) -> float:
        """
        Calculate backoff delay before the next retry attempt using full jitter or server hints.

        :param attempt: Zero-based retry attempt index
        :param error: The exception that triggered the retry, if any
        :return: Delay in seconds to sleep before retrying
        """
        if error is not None:
            server_delay: Optional[float] = self.extract_server_retry_delay(error)
            if server_delay is not None:
                # Honor server hint with a small jitter margin, capped at quota_cap_seconds.
                return min(server_delay + random.uniform(0.5, 2.0), self.quota_cap_seconds)

        # Exponential backoff with full jitter: uniform(0, min(base * 2^attempt, max_delay)).
        safe_attempt: int = max(0, min(attempt, self.MAX_EXPONENT_ATTEMPT))
        raw_backoff: float = self.base_delay_seconds * (2.0 ** safe_attempt)
        capped_backoff: float = min(raw_backoff, self.max_delay_seconds)
        return random.uniform(0.0, capped_backoff)

    def get_remaining_seconds(self) -> Optional[float]:
        """
        Compute the remaining execution budget in seconds, if a budget was configured.

        :return: Remaining seconds (>= 0.0), or None if no max_execution_seconds was set
        """
        if self.max_execution_seconds is None:
            return None
        elapsed: float = monotonic() - self.start_time
        return max(0.0, self.max_execution_seconds - elapsed)

    async def do_sleep(self, delay: float) -> None:
        """
        Sleep for the specified delay in seconds.

        :param delay: Duration in seconds to sleep
        """
        await asyncio.sleep(delay)

    async def sleep_before_retry(self, attempt: int, error: Optional[BaseException] = None) -> None:
        """
        Compute jittered backoff delay, cap it to any remaining execution budget,
        and sleep before retrying an LLM call.

        :param attempt: Zero-based retry attempt index
        :param error: The exception that triggered the retry, if any
        """
        delay: float = self.calculate_backoff_delay(attempt, error)
        remaining_seconds: Optional[float] = self.get_remaining_seconds()
        if remaining_seconds is not None:
            delay = min(delay, remaining_seconds)
        if delay > 0.0:
            if self.sensitive_logger is not None:
                self.sensitive_logger.info(
                    "Backing off for %.2f seconds before retry attempt %d",
                    delay,
                    attempt + 1,
                )
            await self.do_sleep(delay)
