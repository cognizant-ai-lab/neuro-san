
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

import unittest

from neuro_san.service.http.cors.content_type_policy import ContentTypePolicy


class TestContentTypePolicy(unittest.TestCase):
    """
    Which requests the content type rule lets through.
    """

    PAGE: str = "https://console.example.com"

    JSON: str = "application/json"

    FETCH_DEFAULT: str = "text/plain;charset=UTF-8"

    FORM: str = "application/x-www-form-urlencoded"

    def test_a_page_posting_the_fetch_default_is_refused(self) -> None:
        """
        The finding this rule exists for: fetch() with a string body picks
        text/plain, which needs no preflight, so the agent would run for a page
        on any origin.
        """
        policy: ContentTypePolicy = ContentTypePolicy(self.FETCH_DEFAULT)
        self.assertFalse(policy.allows_content_type("POST", self.PAGE))

    def test_every_safelisted_content_type_is_refused(self) -> None:
        """These three are what a browser may send without asking first, and a
        form post uses two of them."""
        text: ContentTypePolicy = ContentTypePolicy("text/plain")
        form: ContentTypePolicy = ContentTypePolicy(self.FORM)
        multipart: ContentTypePolicy = ContentTypePolicy("multipart/form-data; boundary=x")
        self.assertFalse(text.allows_content_type("POST", self.PAGE))
        self.assertFalse(form.allows_content_type("POST", self.PAGE))
        self.assertFalse(multipart.allows_content_type("POST", self.PAGE))

    def test_a_page_posting_json_is_allowed(self) -> None:
        """The browser asks before sending this, and the CORS policy answers,
        which is the gate the rule hands the request back to."""
        policy: ContentTypePolicy = ContentTypePolicy(self.JSON)
        self.assertTrue(policy.allows_content_type("POST", self.PAGE))

    def test_a_charset_parameter_does_not_change_the_answer(self) -> None:
        """The media type names the format; what follows the semicolon does not."""
        policy: ContentTypePolicy = ContentTypePolicy("application/json; charset=utf-8")
        self.assertTrue(policy.allows_content_type("POST", self.PAGE))

    def test_the_media_type_is_read_without_regard_to_case(self) -> None:
        """A header value is not case sensitive, and a client may send any spelling."""
        upper_json: ContentTypePolicy = ContentTypePolicy("Application/JSON")
        upper_text: ContentTypePolicy = ContentTypePolicy("TEXT/PLAIN")
        self.assertTrue(upper_json.allows_content_type("POST", self.PAGE))
        self.assertFalse(upper_text.allows_content_type("POST", self.PAGE))

    def test_a_media_type_built_on_json_is_allowed(self) -> None:
        """The +json suffix names a format carried as JSON, and a browser cannot
        send one without asking either."""
        policy: ContentTypePolicy = ContentTypePolicy("application/vnd.example+json")
        self.assertTrue(policy.allows_content_type("POST", self.PAGE))

    def test_a_caller_that_sent_no_origin_is_left_alone(self) -> None:
        """A process, a client library or a script is no browser, so nothing
        here applies to it and an existing deployment keeps working."""
        form: ContentTypePolicy = ContentTypePolicy(self.FORM)
        text: ContentTypePolicy = ContentTypePolicy("text/plain")
        self.assertTrue(form.allows_content_type("POST", ""))
        self.assertTrue(text.allows_content_type("POST", None))

    def test_a_request_with_no_content_type_at_all_is_refused(self) -> None:
        """A page that posts without naming a type is no safer than one that
        names a safelisted type, and the header is absent either way."""
        policy: ContentTypePolicy = ContentTypePolicy(None)
        self.assertFalse(policy.allows_content_type("POST", self.PAGE))

    def test_a_get_is_left_alone(self) -> None:
        """A browser sends no body with a GET, and an admitted page makes a
        plain one that carries no content type at all."""
        policy: ContentTypePolicy = ContentTypePolicy("")
        self.assertTrue(policy.allows_content_type("GET", self.PAGE))

    def test_a_method_the_browser_must_ask_about_is_left_alone(self) -> None:
        """DELETE is unsafelisted in itself, so the preflight the CORS policy
        answers has already decided whether it may be sent."""
        policy: ContentTypePolicy = ContentTypePolicy("text/plain")
        self.assertTrue(policy.allows_content_type("DELETE", self.PAGE))

    def test_a_lower_case_method_is_still_a_post(self) -> None:
        """The method reaches the rule as the caller wrote it, and a rule that
        missed "post" would let the whole attack back in."""
        policy: ContentTypePolicy = ContentTypePolicy(self.FETCH_DEFAULT)
        self.assertFalse(policy.allows_content_type("post", self.PAGE))

    def test_an_operator_can_turn_the_rule_off(self) -> None:
        """A deployment whose own pages post a form body needs a way through
        while they are moved over."""
        policy: ContentTypePolicy = ContentTypePolicy(self.FETCH_DEFAULT, enforced=False)
        self.assertFalse(policy.is_enforced())
        self.assertTrue(policy.allows_content_type("POST", self.PAGE))

    def test_the_rule_is_enforced_unless_it_is_turned_off(self) -> None:
        """Built with nothing said about enforcement, it refuses, because a rule
        that defaulted to off would leave every service open until an operator
        found it."""
        policy: ContentTypePolicy = ContentTypePolicy(self.FETCH_DEFAULT)
        self.assertTrue(policy.is_enforced())
        self.assertFalse(policy.allows_content_type("POST", self.PAGE))


if __name__ == "__main__":
    unittest.main()
