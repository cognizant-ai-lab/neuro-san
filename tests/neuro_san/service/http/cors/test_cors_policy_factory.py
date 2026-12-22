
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

from typing import Optional

import os
import unittest
from unittest import mock

from leaf_common.logging.log_once import LogOnce

from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig
from neuro_san.service.http.cors.content_type_policy import ContentTypePolicy
from neuro_san.service.http.cors.cors_policy import CorsPolicy
from neuro_san.service.http.cors.cors_policy_factory import CorsPolicyFactory


class TestCorsPolicyFactory(unittest.TestCase):
    """
    Which policy the operator's settings produce.
    """

    CONSOLE: str = "https://console.example.com"

    def setUp(self) -> None:
        """
        Give each test its own record of what LogOnce has already emitted.

        LogOnce keeps the message signatures it has logged in a dictionary that
        every instance in the process shares, so without this the second test to
        ask for the deprecation warning would find it already spent.
        """
        patch: mock._patch_dict = mock.patch.dict(LogOnce.SEEN_LOGGING_SIGNATURES, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def settings(self, origins: Optional[str], legacy: bool) -> mock._patch:
        """
        Answer both settings without touching the process environment.

        :param origins: The value of AGENT_ALLOW_CORS_ORIGINS.
        :param legacy: Whether AGENT_ALLOW_CORS_HEADERS is set to anything.
        :return: The patch to use as a context manager.
        """
        return mock.patch.multiple(NeuroSanConfig,
                                   get_non_empty=mock.MagicMock(return_value=origins),
                                   get_bool=mock.MagicMock(return_value=legacy))

    def test_a_service_with_neither_setting_admits_nothing(self) -> None:
        """The default, and the right one for a service with no caller
        authentication: a browser page gets no permission."""
        with self.settings(None, False):
            policy: CorsPolicy = CorsPolicyFactory.create_cors_policy()
        self.assertFalse(policy.is_enabled())

    def test_named_origins_become_the_policy(self) -> None:
        """The setting to use, and the only one that admits a page without
        admitting every page."""
        with self.settings(f"{self.CONSOLE},https://other.example.com", False):
            policy: CorsPolicy = CorsPolicyFactory.create_cors_policy()
        self.assertTrue(policy.is_origin_allowed(self.CONSOLE))
        self.assertTrue(policy.is_origin_allowed("https://other.example.com"))
        self.assertFalse(policy.is_origin_allowed("https://elsewhere.example.com"))

    def test_the_old_flag_still_admits_every_origin(self) -> None:
        """An existing deployment keeps working across the upgrade."""
        with self.settings(None, True):
            with self.assertLogs(CorsPolicyFactory.__name__, level="WARNING"):
                policy: CorsPolicy = CorsPolicyFactory.create_cors_policy()
        self.assertTrue(policy.is_origin_allowed("https://anywhere.example.com"))

    def test_the_old_flag_is_reported_as_deprecated(self) -> None:
        """It admits every page a browser visits, which an operator should be
        told rather than left to discover."""
        with self.settings(None, True):
            with self.assertLogs(CorsPolicyFactory.__name__, level="WARNING") as caught:
                CorsPolicyFactory.create_cors_policy()
        self.assertIn("AGENT_ALLOW_CORS_ORIGINS", "".join(caught.output))

    def test_named_origins_win_over_the_old_flag(self) -> None:
        """An operator who has named origins has already made the choice, and
        must not be widened back to every origin by a flag left behind."""
        with self.settings(self.CONSOLE, True):
            policy: CorsPolicy = CorsPolicyFactory.create_cors_policy()
        self.assertTrue(policy.is_origin_allowed(self.CONSOLE))
        self.assertFalse(policy.is_origin_allowed("https://elsewhere.example.com"))

    def test_the_settings_are_read_by_their_documented_names(self) -> None:
        """A key that does not match the config declaration reads as unset, and
        the service would be closed or open for the wrong reason."""
        self.assertEqual("service.http.AGENT_ALLOW_CORS_ORIGINS", CorsPolicyFactory.ORIGINS_KEY)
        self.assertEqual("service.http.AGENT_ALLOW_CORS_HEADERS", CorsPolicyFactory.LEGACY_WILDCARD_KEY)
        self.assertEqual("service.http.AGENT_REQUIRE_JSON_CONTENT_TYPE", CorsPolicyFactory.REQUIRE_JSON_KEY)

    def test_the_content_type_rule_is_enforced_out_of_the_box(self) -> None:
        """Its declared default is "true", so a service nobody configured still
        refuses the cross-origin post that needs no preflight."""
        with mock.patch.dict(os.environ):
            os.environ.pop("AGENT_REQUIRE_JSON_CONTENT_TYPE", None)
            policy: ContentTypePolicy = CorsPolicyFactory.create_content_type_policy(None)
        self.assertTrue(policy.is_enforced())

    def test_an_operator_can_turn_the_content_type_rule_off(self) -> None:
        """The way out for a deployment whose own pages have not moved to JSON."""
        with mock.patch.object(NeuroSanConfig, "get_bool", mock.MagicMock(return_value=False)):
            policy: ContentTypePolicy = CorsPolicyFactory.create_content_type_policy(None)
        self.assertFalse(policy.is_enforced())


if __name__ == "__main__":
    unittest.main()
