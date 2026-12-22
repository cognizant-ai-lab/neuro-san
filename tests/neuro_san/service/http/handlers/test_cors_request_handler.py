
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

import os

from unittest.mock import Mock
from unittest.mock import patch

import tornado.web

from tornado.httpclient import HTTPResponse
from tornado.testing import AsyncHTTPTestCase
from typing_extensions import override

from tests.neuro_san.service.http.handlers.probe_request_handler import ProbeRequestHandler


class TestCorsRequestHandler(AsyncHTTPTestCase):
    """
    What a neuro-san endpoint answers a browser page, over real HTTP.

    The endpoint under test extends BaseRequestHandler, which is how every
    agent API route reaches the shared cross-origin base, so these are the
    answers a page gets from the service itself rather than from the policy
    in isolation.
    """

    CONSOLE: str = "https://console.example.com"

    OTHER: str = "https://elsewhere.example.com"

    ORIGINS_VARIABLE: str = "AGENT_ALLOW_CORS_ORIGINS"

    LEGACY_VARIABLE: str = "AGENT_ALLOW_CORS_HEADERS"

    ALLOW_ORIGIN: str = "Access-Control-Allow-Origin"

    ALLOW_METHODS: str = "Access-Control-Allow-Methods"

    ALLOW_HEADERS: str = "Access-Control-Allow-Headers"

    MAX_AGE: str = "Access-Control-Max-Age"

    VARY: str = "Vary"

    METADATA_KEYS: str = "request_id, user_id"

    @override
    def setUp(self) -> None:
        """
        Silence the service logger and start from a service that names no
        origin, so each test states the setting it is about.

        :return: Nothing.
        """
        logger_patch: Any = patch("neuro_san.service.http.handlers.base_request_handler.HttpLogger")
        logger_patch.start()
        self.addCleanup(logger_patch.stop)

        environment_patch: Any = patch.dict(os.environ)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        os.environ.pop(TestCorsRequestHandler.ORIGINS_VARIABLE, None)
        os.environ.pop(TestCorsRequestHandler.LEGACY_VARIABLE, None)

        super().setUp()

    @override
    def get_app(self) -> tornado.web.Application:
        """
        Build an application with the one probe endpoint.

        :return: The application under test.
        """
        application: tornado.web.Application = tornado.web.Application([
            (r"/probe/(.*)", ProbeRequestHandler, {
                "forwarded_request_metadata": ["request_id", "user_id"],
                "logging_config": {},
            })
        ])
        application.is_serving = Mock(return_value=True)
        return application

    def admit(self, origins: str) -> None:
        """
        Name the origins the service admits for the rest of the test.

        :param origins: The value of the setting, as an operator writes it.
        :return: Nothing.
        """
        os.environ[TestCorsRequestHandler.ORIGINS_VARIABLE] = origins

    def get_probe(self, origin: Optional[str], mode: str = "ok") -> HTTPResponse:
        """
        Call the probe endpoint the way a page or a process does.

        :param origin: The origin to call as, or None to send no Origin
                       header, which is what a process does.
        :param mode: The last part of the path, "fail" to make it raise.
        :return: The response.
        """
        headers: Dict[str, str] = {}
        if origin is not None:
            headers["Origin"] = origin
        return self.fetch(f"/probe/{mode}", method="GET", headers=headers,
                          raise_error=False)

    def preflight(self, origin: str) -> HTTPResponse:
        """
        Ask the question a browser asks before a cross-origin POST.

        :param origin: The origin to ask as.
        :return: The response.
        """
        headers: Dict[str, str] = {
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        }
        return self.fetch("/probe/ok", method="OPTIONS", headers=headers,
                          raise_error=False)

    def test_nothing_is_admitted_until_an_origin_is_named(self) -> None:
        """A service out of the box leaves the browser's same-origin rule in place."""
        response: HTTPResponse = self.get_probe(self.CONSOLE)
        self.assertEqual(200, response.code)
        self.assertIsNone(response.headers.get(self.ALLOW_ORIGIN))
        self.assertIsNone(response.headers.get(self.VARY))

    def test_a_named_origin_may_read_the_answer(self) -> None:
        """The page an operator named is the one the browser hands the answer to."""
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.get_probe(self.CONSOLE)
        self.assertEqual(200, response.code)
        self.assertEqual(self.CONSOLE, response.headers.get(self.ALLOW_ORIGIN))
        self.assertEqual("Origin", response.headers.get(self.VARY))

    def test_every_other_origin_is_refused(self) -> None:
        """Refusal is the absence of permission, so the answer names no origin."""
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.get_probe(self.OTHER)
        self.assertEqual(200, response.code)
        self.assertIsNone(response.headers.get(self.ALLOW_ORIGIN))
        # A cache must not hand this answer to the page that is admitted.
        self.assertEqual("Origin", response.headers.get(self.VARY))

    def test_a_caller_with_no_origin_is_untouched(self) -> None:
        """A process, a client library or a script reads no CORS header at all."""
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.get_probe(None)
        self.assertEqual(200, response.code)
        self.assertIsNone(response.headers.get(self.ALLOW_ORIGIN))

    def test_the_legacy_setting_still_admits_every_origin(self) -> None:
        """A deployment that set the old flag keeps the answer it had."""
        os.environ[self.LEGACY_VARIABLE] = "true"
        response: HTTPResponse = self.get_probe(self.OTHER)
        self.assertEqual(200, response.code)
        self.assertEqual("*", response.headers.get(self.ALLOW_ORIGIN))

    def test_a_preflight_names_the_methods_and_the_forwarded_metadata(self) -> None:
        """The agent API takes POST, and its metadata keys arrive as headers."""
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.preflight(self.CONSOLE)
        self.assertEqual(204, response.code)
        self.assertEqual(self.CONSOLE, response.headers.get(self.ALLOW_ORIGIN))
        self.assertEqual("GET, POST, OPTIONS", response.headers.get(self.ALLOW_METHODS))
        allowed: str = response.headers.get(self.ALLOW_HEADERS)
        self.assertEqual(f"Content-Type, Transfer-Encoding, {self.METADATA_KEYS}", allowed)
        self.assertEqual("600", response.headers.get(self.MAX_AGE))

    def test_a_refused_preflight_grants_nothing(self) -> None:
        """The browser stops the real call, having been granted no method."""
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.preflight(self.OTHER)
        self.assertEqual(204, response.code)
        self.assertIsNone(response.headers.get(self.ALLOW_ORIGIN))
        self.assertIsNone(response.headers.get(self.ALLOW_METHODS))

    def test_an_error_answer_carries_the_headers_too(self) -> None:
        """
        Without this the page sees a network failure in place of the error,
        because a browser hides an answer it was given no permission to read.
        """
        self.admit(self.CONSOLE)
        response: HTTPResponse = self.get_probe(self.CONSOLE, mode=ProbeRequestHandler.FAIL_MODE)
        self.assertEqual(500, response.code)
        self.assertEqual(self.CONSOLE, response.headers.get(self.ALLOW_ORIGIN))

    def test_more_than_one_origin_may_be_named(self) -> None:
        """An operator names the console and the preview site in one setting."""
        self.admit(f"{self.CONSOLE}, {self.OTHER}")
        first: HTTPResponse = self.get_probe(self.CONSOLE)
        second: HTTPResponse = self.get_probe(self.OTHER)
        self.assertEqual(self.CONSOLE, first.headers.get(self.ALLOW_ORIGIN))
        self.assertEqual(self.OTHER, second.headers.get(self.ALLOW_ORIGIN))
