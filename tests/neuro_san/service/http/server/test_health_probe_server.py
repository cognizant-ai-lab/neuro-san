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

from unittest import TestCase
from unittest.mock import MagicMock
from unittest.mock import patch

from neuro_san.service.http.handlers.health_check_handler import HealthCheckHandler
from neuro_san.service.http.server.health_probe_server import HealthProbeServer


class TestHealthProbeServer(TestCase):
    """
    Unit tests for HealthProbeServer.
    """

    PROBE_PORT: int = 18081

    def run_probe(self, num_workers: int) -> MagicMock:
        """
        Runs the probe server's thread entry point in the current thread, with a mock HTTPServer
        whose bind() fails, so that _run() returns instead of starting its IOLoop.
        Checks that the bind failure is logged with the reuse_port value.

        :param num_workers: The number of workers that the ServerContext reports
        :return: The mock HTTPServer instance
        """
        server_context: MagicMock = MagicMock()
        server_context.get_num_workers.return_value = num_workers
        probe: HealthProbeServer = HealthProbeServer(port=self.PROBE_PORT, server_context=server_context,
                                                     forwarded_request_metadata=[], logging_config={})
        http_server: MagicMock = MagicMock()
        http_server.bind.side_effect = OSError("bind refused by test")
        logs: Any = None
        with patch("tornado.httpserver.HTTPServer", return_value=http_server), \
                self.assertLogs("HealthProbeServer", level="ERROR") as logs:
            # pylint: disable-next=protected-access
            probe._run()

        reuse_port: bool = num_workers > 1
        self.assertIn(f"failed to bind port {self.PROBE_PORT} (reuse_port={reuse_port})", logs.output[0])
        http_server.start.assert_not_called()
        return http_server

    def test_single_instance_binds_without_reuse_port(self) -> None:
        """
        A single instance binds the probe port without SO_REUSEPORT, which Windows does not support.
        """
        http_server: MagicMock = self.run_probe(num_workers=1)
        http_server.bind.assert_called_once_with(self.PROBE_PORT, reuse_port=False)

    def test_multi_instance_binds_with_reuse_port(self) -> None:
        """
        In multi-instance mode, every worker binds the probe port with SO_REUSEPORT to share it.
        """
        http_server: MagicMock = self.run_probe(num_workers=4)
        http_server.bind.assert_called_once_with(self.PROBE_PORT, reuse_port=True)

    def test_make_probe_app_registers_api_v1_healthz(self) -> None:
        """
        Verifies make_probe_app registers /api/v1/healthz with HealthCheckHandler alongside the root health routes.
        """
        server_context: MagicMock = MagicMock()
        server_context.get_server_status.return_value.get_versions.return_value = {}
        probe: HealthProbeServer = HealthProbeServer(port=self.PROBE_PORT, server_context=server_context,
                                                     forwarded_request_metadata=[], logging_config={})

        with patch("tornado.web.Application") as app_mock:
            probe.make_probe_app()

        handlers: Any = app_mock.call_args.args[0]
        registered: Dict[str, Any] = {}
        # Index each registered handler tuple by its route path for lookup.
        handler_spec: Any
        for handler_spec in handlers:
            registered[handler_spec[0]] = handler_spec

        # Verify all ready health-check paths bind to HealthCheckHandler with op="ready".
        path: str
        for path in ("/", "/healthz", "/readyz", "/api/v1/healthz"):
            self.assertIn(path, registered)
            self.assertIs(HealthCheckHandler, registered.get(path)[1])
            self.assertEqual("ready", registered.get(path)[2].get("op"))

        self.assertIn("/livez", registered)
        self.assertIs(HealthCheckHandler, registered.get("/livez")[1])
        self.assertEqual("live", registered.get("/livez")[2].get("op"))
