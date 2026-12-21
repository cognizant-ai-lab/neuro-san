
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

import os

from unittest.mock import MagicMock
from unittest.mock import patch

import tornado.web

from tornado.httpclient import HTTPResponse
from tornado.testing import AsyncHTTPTestCase
from typing_extensions import override

from neuro_san.service.http.handlers.health_check_handler import HealthCheckHandler


class TestHealthCheckHandler(AsyncHTTPTestCase):
    """
    What the health probes answer a browser page.

    The probes answer GET alone, so they advertise less than the agent API
    does while reading the same setting for which origins are admitted.
    """

    CONSOLE: str = "https://console.example.com"

    OTHER: str = "https://elsewhere.example.com"

    ORIGINS_VARIABLE: str = "AGENT_ALLOW_CORS_ORIGINS"

    LEGACY_VARIABLE: str = "AGENT_ALLOW_CORS_HEADERS"

    ALLOW_ORIGIN: str = "Access-Control-Allow-Origin"

    ALLOW_METHODS: str = "Access-Control-Allow-Methods"

    ALLOW_HEADERS: str = "Access-Control-Allow-Headers"

    @override
    def setUp(self) -> None:
        """
        Silence the service logger and admit the console, which is the
        setting every test here is about.

        :return: Nothing.
        """
        logger_patch: Any = patch("neuro_san.service.http.handlers.health_check_handler.HttpLogger")
        logger_patch.start()
        self.addCleanup(logger_patch.stop)

        environment_patch: Any = patch.dict(os.environ)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        os.environ.pop(TestHealthCheckHandler.LEGACY_VARIABLE, None)
        os.environ[TestHealthCheckHandler.ORIGINS_VARIABLE] = TestHealthCheckHandler.CONSOLE

        super().setUp()

    @override
    def get_app(self) -> tornado.web.Application:
        """
        Build an application with the readiness probe on it, initialized the
        way both servers initialize it.

        :return: The application under test.
        """
        server_status: MagicMock = MagicMock()
        server_status.is_server_ready.return_value = True
        server_status.get_server_name.return_value = "test server"
        initialize_data: Dict[str, Any] = {
            "forwarded_request_metadata": ["request_id", "user_id"],
            "server_status": server_status,
            "op": "ready",
            "logging_config": {},
            "versions": {},
        }
        return tornado.web.Application([("/readyz", HealthCheckHandler, initialize_data)])

    def probe(self, origin: str) -> HTTPResponse:
        """
        Read the probe as a page on one origin does.

        :param origin: The origin to call as.
        :return: The response.
        """
        headers: Dict[str, str] = {"Origin": origin}
        return self.fetch("/readyz", method="GET", headers=headers, raise_error=False)

    def test_a_named_origin_may_read_the_probe(self) -> None:
        """A status page on the admitted origin reads the probe's answer."""
        response: HTTPResponse = self.probe(self.CONSOLE)
        self.assertEqual(200, response.code)
        self.assertEqual(self.CONSOLE, response.headers.get(self.ALLOW_ORIGIN))

    def test_every_other_origin_is_refused(self) -> None:
        """The probe is as closed to an unnamed page as the agent API is."""
        response: HTTPResponse = self.probe(self.OTHER)
        self.assertEqual(200, response.code)
        self.assertIsNone(response.headers.get(self.ALLOW_ORIGIN))

    def test_a_preflight_advertises_only_what_the_probe_answers(self) -> None:
        """The probe takes no POST, and forwards no metadata, so it offers neither."""
        headers: Dict[str, str] = {
            "Origin": self.CONSOLE,
            "Access-Control-Request-Method": "GET",
        }
        response: HTTPResponse = self.fetch("/readyz", method="OPTIONS", headers=headers,
                                            raise_error=False)
        self.assertEqual(204, response.code)
        self.assertEqual("GET, OPTIONS", response.headers.get(self.ALLOW_METHODS))
        self.assertEqual("Content-Type, Transfer-Encoding", response.headers.get(self.ALLOW_HEADERS))
