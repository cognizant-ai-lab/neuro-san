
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

from typing import Dict
from typing import List

import unittest

from neuro_san.service.http.cors.cors_policy import CorsPolicy


class TestCorsPolicy(unittest.TestCase):
    """
    Which origins the policy admits, and the headers it builds for them.
    """

    CONSOLE: str = "https://console.example.com"

    OTHER: str = "https://elsewhere.example.com"

    METHODS: List[str] = ["GET", "POST", "OPTIONS"]

    HEADERS: str = "Content-Type, Transfer-Encoding"

    def test_a_policy_with_no_origins_admits_nothing(self) -> None:
        """A service that names no origin is left as the same-origin rule has it."""
        policy: CorsPolicy = CorsPolicy()
        self.assertFalse(policy.is_enabled())
        self.assertFalse(policy.is_origin_allowed(self.CONSOLE))
        self.assertEqual({}, policy.response_headers(self.CONSOLE))
        self.assertEqual({}, policy.preflight_headers(self.CONSOLE, self.METHODS, self.HEADERS))

    def test_only_a_named_origin_is_admitted(self) -> None:
        """Every page but the named one stays refused, which is the point."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        self.assertTrue(policy.is_origin_allowed(self.CONSOLE))
        self.assertFalse(policy.is_origin_allowed(self.OTHER))
        headers: Dict[str, str] = policy.response_headers(self.OTHER)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_a_refusal_says_it_varies_by_origin_as_well(self) -> None:
        """A shared cache that kept a refusal without this would hand it to the
        admitted page later, and the call would fail there."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        refused: Dict[str, str] = policy.response_headers(self.OTHER)
        absent: Dict[str, str] = policy.response_headers("")
        self.assertEqual("Origin", refused.get("Vary"))
        self.assertEqual("Origin", absent.get("Vary"))

    def test_a_named_origin_is_echoed_with_vary(self) -> None:
        """An answer that differs by origin has to tell caches so."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        headers: Dict[str, str] = policy.response_headers(self.CONSOLE)
        self.assertEqual(self.CONSOLE, headers.get("Access-Control-Allow-Origin"))
        self.assertEqual("Origin", headers.get("Vary"))

    def test_the_wildcard_admits_every_origin_without_vary(self) -> None:
        """One answer suits every origin, so there is nothing to vary on."""
        policy: CorsPolicy = CorsPolicy([CorsPolicy.WILDCARD])
        headers: Dict[str, str] = policy.response_headers(self.OTHER)
        self.assertEqual(CorsPolicy.WILDCARD, headers.get("Access-Control-Allow-Origin"))
        self.assertIsNone(headers.get("Vary"))

    def test_a_caller_with_no_origin_header_is_not_admitted(self) -> None:
        """A neuro-san process, a client library and a script send no Origin, so
        a named list has nothing to match and grants nothing."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        self.assertFalse(policy.is_origin_allowed(""))
        named: Dict[str, str] = policy.response_headers("")
        self.assertIsNone(named.get("Access-Control-Allow-Origin"))
        wildcard: CorsPolicy = CorsPolicy([CorsPolicy.WILDCARD])
        self.assertFalse(wildcard.is_origin_allowed(""))

    def test_the_wildcard_answers_every_caller_the_same(self) -> None:
        """An answer that carried the wildcard only when an Origin arrived would
        vary by origin after all, and a cache could keep the one a browser cannot
        use. The header means nothing to a caller that is not a browser."""
        wildcard: CorsPolicy = CorsPolicy([CorsPolicy.WILDCARD])
        from_page: Dict[str, str] = wildcard.response_headers(self.OTHER)
        from_process: Dict[str, str] = wildcard.response_headers("")
        self.assertEqual(from_page, from_process)
        self.assertEqual(CorsPolicy.WILDCARD, from_process.get("Access-Control-Allow-Origin"))
        self.assertIsNone(from_process.get("Vary"))

    def test_an_origin_is_matched_whatever_its_case_or_trailing_slash(self) -> None:
        """An operator writes an origin by hand; a browser does not."""
        policy: CorsPolicy = CorsPolicy(["HTTPS://Console.Example.com/"])
        self.assertTrue(policy.is_origin_allowed(self.CONSOLE))

    def test_the_default_port_names_the_same_origin(self) -> None:
        """A browser leaves the scheme's default port out of the Origin header."""
        https_policy: CorsPolicy = CorsPolicy(["https://alpha.example:443"])
        self.assertTrue(https_policy.is_origin_allowed("https://alpha.example"))
        http_policy: CorsPolicy = CorsPolicy(["http://beta.example:80"])
        self.assertTrue(http_policy.is_origin_allowed("http://beta.example"))

    def test_a_port_that_is_not_the_default_is_part_of_the_origin(self) -> None:
        """Two services on one host are two origins."""
        policy: CorsPolicy = CorsPolicy(["http://localhost:8080"])
        self.assertTrue(policy.is_origin_allowed("http://localhost:8080"))
        self.assertFalse(policy.is_origin_allowed("http://localhost:8081"))

    def test_origins_are_read_from_one_comma_separated_value(self) -> None:
        """One setting carries the whole list, with blank entries ignored."""
        policy: CorsPolicy = CorsPolicy.from_text(f" {self.CONSOLE} , ,{self.OTHER} ")
        self.assertTrue(policy.is_origin_allowed(self.CONSOLE))
        self.assertTrue(policy.is_origin_allowed(self.OTHER))

    def test_an_empty_setting_admits_nothing(self) -> None:
        """An unset or blank value leaves the service closed to browsers."""
        self.assertFalse(CorsPolicy.from_text(None).is_enabled())
        self.assertFalse(CorsPolicy.from_text("").is_enabled())
        self.assertFalse(CorsPolicy.from_text("  ,  ").is_enabled())

    def test_a_preflight_states_the_methods_and_headers_it_was_given(self) -> None:
        """The agent API and the health probes support different ones, so the
        endpoint states what it takes rather than the policy assuming."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        headers: Dict[str, str] = policy.preflight_headers(self.CONSOLE, ["GET", "OPTIONS"], "Content-Type")
        self.assertEqual("GET, OPTIONS", headers.get("Access-Control-Allow-Methods"))
        self.assertEqual("Content-Type", headers.get("Access-Control-Allow-Headers"))

    def test_a_preflight_is_cacheable_so_a_browser_does_not_ask_every_time(self) -> None:
        """Without this a browser pays for a round trip before every call."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        headers: Dict[str, str] = policy.preflight_headers(self.CONSOLE, self.METHODS, self.HEADERS)
        self.assertEqual(str(CorsPolicy.PREFLIGHT_MAX_AGE_SECONDS), headers.get("Access-Control-Max-Age"))

    def test_a_refused_origin_gets_no_preflight_permission(self) -> None:
        """The browser then never sends the real request, because the agent API
        takes JSON and so is always preflighted."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        headers: Dict[str, str] = policy.preflight_headers(self.OTHER, self.METHODS, self.HEADERS)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertIsNone(headers.get("Access-Control-Allow-Methods"))
        self.assertIsNone(headers.get("Access-Control-Allow-Headers"))
        self.assertIsNone(headers.get("Access-Control-Max-Age"))

    def test_credentials_are_never_allowed(self) -> None:
        """The service holds no cookie or session, and the wildcard would be
        refused by every browser if they were."""
        policy: CorsPolicy = CorsPolicy([self.CONSOLE])
        ordinary: Dict[str, str] = policy.response_headers(self.CONSOLE)
        preflight: Dict[str, str] = policy.preflight_headers(self.CONSOLE, self.METHODS, self.HEADERS)
        self.assertIsNone(ordinary.get("Access-Control-Allow-Credentials"))
        self.assertIsNone(preflight.get("Access-Control-Allow-Credentials"))


if __name__ == "__main__":
    unittest.main()
