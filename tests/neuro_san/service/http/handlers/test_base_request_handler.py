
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

import json
import os

from unittest.mock import Mock
from unittest.mock import patch

import tornado.web

from tornado.httpclient import HTTPResponse
from tornado.testing import AsyncHTTPTestCase
from typing_extensions import override

from tests.neuro_san.service.http.handlers.probe_request_handler import ProbeRequestHandler


class TestBaseRequestHandler(AsyncHTTPTestCase):
    """
    Which requests the shared base of the agent API routes hands on, over real
    HTTP.

    The endpoint under test extends BaseRequestHandler, which is how every
    agent API route reaches that base, so these are the answers a caller gets
    from the service itself rather than from the rule in isolation.
    """

    PAGE: str = "https://evil.example.com"

    REQUIRE_JSON_VARIABLE: str = "AGENT_REQUIRE_JSON_CONTENT_TYPE"

    JSON: str = "application/json"

    FETCH_DEFAULT: str = "text/plain;charset=UTF-8"

    FORM: str = "application/x-www-form-urlencoded"

    BODY: str = '{"user_message": {"text": "hello"}}'

    @override
    def setUp(self) -> None:
        """
        Silence the service logger and start from a service the operator has
        not configured, so each test states the setting it is about.

        :return: Nothing.
        """
        logger_patch: Any = patch("neuro_san.service.http.handlers.base_request_handler.HttpLogger")
        logger_patch.start()
        self.addCleanup(logger_patch.stop)

        environment_patch: Any = patch.dict(os.environ)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        os.environ.pop(TestBaseRequestHandler.REQUIRE_JSON_VARIABLE, None)

        super().setUp()

    @override
    def get_app(self) -> tornado.web.Application:
        """
        Build an application with the one probe endpoint.

        :return: The application under test.
        """
        application: tornado.web.Application = tornado.web.Application([
            (r"/probe/(.*)", ProbeRequestHandler, {
                "forwarded_request_metadata": ["request_id"],
                "logging_config": {},
            })
        ])
        application.is_serving = Mock(return_value=True)
        return application

    def post_probe(self, origin: Optional[str], content_type: Optional[str]) -> HTTPResponse:
        """
        Post to the probe endpoint the way a page or a process does.

        :param origin: The origin to call as, or None to send no Origin header,
                       which is what a process does.
        :param content_type: The content type to send, or None to send none.
        :return: The response.
        """
        headers: Dict[str, str] = {}
        if origin is not None:
            headers["Origin"] = origin
        if content_type is not None:
            headers["Content-Type"] = content_type
        return self.fetch("/probe/ok", method="POST", body=TestBaseRequestHandler.BODY,
                          headers=headers, raise_error=False)

    def reached_endpoint(self, response: HTTPResponse) -> bool:
        """
        Report whether the endpoint itself answered, rather than the base.

        :param response: The response to read.
        :return: True when the probe wrote its own answer.
        """
        answer: Dict[str, Any] = json.loads(response.body)
        return answer.get("status", "") == ProbeRequestHandler.REACHED

    def test_a_page_posting_the_fetch_default_never_reaches_the_endpoint(self) -> None:
        """
        The finding this rule exists for: fetch() with a string body picks
        text/plain, which needs no preflight, so a page on any origin would
        otherwise start an agent and leave the operator paying for the run.
        """
        response: HTTPResponse = self.post_probe(self.PAGE, self.FETCH_DEFAULT)
        self.assertEqual(415, response.code)
        self.assertFalse(self.reached_endpoint(response))

    def test_a_refused_page_is_told_why(self) -> None:
        """An operator reading a browser console needs the reason, since the
        request is well formed and the body parses."""
        response: HTTPResponse = self.post_probe(self.PAGE, self.FETCH_DEFAULT)
        answer: Dict[str, Any] = json.loads(response.body)
        self.assertIn("Content-Type", answer.get("error", ""))

    def test_a_page_posting_a_form_body_never_reaches_the_endpoint(self) -> None:
        """The other way to post cross-origin without asking: a plain HTML
        form, which needs no script at all."""
        response: HTTPResponse = self.post_probe(self.PAGE, self.FORM)
        self.assertEqual(415, response.code)

    def test_a_page_posting_json_reaches_the_endpoint(self) -> None:
        """The browser asks before sending this, so the CORS policy has already
        decided whether the call may happen."""
        response: HTTPResponse = self.post_probe(self.PAGE, self.JSON)
        self.assertEqual(200, response.code)
        self.assertTrue(self.reached_endpoint(response))

    def test_a_caller_with_no_origin_reaches_the_endpoint(self) -> None:
        """A process, a client library or a curl command is no browser, so an
        existing deployment keeps working whatever it sends."""
        response: HTTPResponse = self.post_probe(None, self.FORM)
        self.assertEqual(200, response.code)
        self.assertTrue(self.reached_endpoint(response))

    def test_a_page_making_a_plain_get_reaches_the_endpoint(self) -> None:
        """A GET carries no body and no content type, and the read endpoints of
        the agent API are GETs."""
        response: HTTPResponse = self.fetch("/probe/ok", method="GET",
                                            headers={"Origin": self.PAGE},
                                            raise_error=False)
        self.assertEqual(200, response.code)
        self.assertTrue(self.reached_endpoint(response))

    def test_an_operator_can_turn_the_rule_off(self) -> None:
        """The way out for a deployment whose own pages have not moved to JSON,
        which must keep working while they do."""
        os.environ[TestBaseRequestHandler.REQUIRE_JSON_VARIABLE] = "false"
        response: HTTPResponse = self.post_probe(self.PAGE, self.FETCH_DEFAULT)
        self.assertEqual(200, response.code)
        self.assertTrue(self.reached_endpoint(response))
