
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

import json
import os

from pathlib import Path

from unittest.mock import MagicMock
from unittest.mock import Mock
from unittest.mock import patch

import tornado.web

from tornado.httpclient import HTTPResponse
from tornado.testing import AsyncHTTPTestCase
from typing_extensions import override

from neuro_san.service.mcp.handlers.mcp_root_handler import McpRootHandler


class TestMcpRootHandler(AsyncHTTPTestCase):
    """
    What the MCP endpoint answers a browser page.

    MCP ends a session with DELETE, which no other endpoint of this service
    takes, so it advertises a method list of its own.
    """

    CONSOLE: str = "https://console.example.com"

    OTHER: str = "https://elsewhere.example.com"

    ORIGINS_VARIABLE: str = "AGENT_ALLOW_CORS_ORIGINS"

    LEGACY_VARIABLE: str = "AGENT_ALLOW_CORS_HEADERS"

    ALLOW_ORIGIN: str = "Access-Control-Allow-Origin"

    ALLOW_METHODS: str = "Access-Control-Allow-Methods"

    @override
    def setUp(self) -> None:
        """
        Silence the service logger and admit the console alone.

        :return: Nothing.
        """
        logger_patch: Any = patch("neuro_san.service.http.handlers.base_request_handler.HttpLogger")
        logger_patch.start()
        self.addCleanup(logger_patch.stop)

        environment_patch: Any = patch.dict(os.environ)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        os.environ.pop(TestMcpRootHandler.LEGACY_VARIABLE, None)
        os.environ[TestMcpRootHandler.ORIGINS_VARIABLE] = TestMcpRootHandler.CONSOLE

        super().setUp()

    @staticmethod
    def spec_path() -> Path:
        """
        Find the OpenAPI spec the server loads, whatever the working directory.

        :return: The path to the spec file.
        """
        here: Path = Path(__file__).resolve()
        root: Path = here.parents[5]
        return root / "neuro_san" / "api" / "grpc" / "agent_service.json"

    @override
    def get_app(self) -> tornado.web.Application:
        """
        Build an application with the MCP endpoint on it.

        :return: The application under test.
        """
        # The real spec, which is what the validator the handler builds needs.
        spec: Dict[str, Any] = json.loads(TestMcpRootHandler.spec_path().read_text(encoding="utf-8"))
        initialize_data: Dict[str, Any] = {
            "forwarded_request_metadata": ["request_id", "user_id"],
            "agent_policy": MagicMock(),
            "server_context": MagicMock(),
            "openapi_service_spec": spec,
            "logging_config": {},
        }
        application: tornado.web.Application = tornado.web.Application([
            (r"/mcp", McpRootHandler, initialize_data)
        ])
        application.is_serving = Mock(return_value=True)
        return application

    def preflight(self, origin: str) -> HTTPResponse:
        """
        Ask the question a browser asks before a cross-origin MCP call.

        :param origin: The origin to ask as.
        :return: The response.
        """
        headers: Dict[str, str] = {
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
        }
        return self.fetch("/mcp", method="OPTIONS", headers=headers, raise_error=False)

    def test_the_session_delete_stays_advertised(self) -> None:
        """A browser MCP client cannot end its session unless DELETE is offered."""
        response: HTTPResponse = self.preflight(self.CONSOLE)
        self.assertEqual(204, response.code)
        self.assertEqual("GET, POST, DELETE, OPTIONS", response.headers.get(self.ALLOW_METHODS))

    def test_the_endpoint_answers_from_the_policy(self) -> None:
        """MCP set the wildcard by hand, out of reach of any setting."""
        admitted: HTTPResponse = self.preflight(self.CONSOLE)
        refused: HTTPResponse = self.preflight(self.OTHER)
        self.assertEqual(self.CONSOLE, admitted.headers.get(self.ALLOW_ORIGIN))
        self.assertIsNone(refused.headers.get(self.ALLOW_ORIGIN))
