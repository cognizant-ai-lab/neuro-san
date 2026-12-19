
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

    def test_a_page_posting_the_fetch_default_is_refused(self):
        """
        The finding this rule exists for: fetch() with a string body picks
        text/plain, which needs no preflight, so the agent would run for a page
        on any origin.
        """
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertFalse(policy.allows_content_type("POST", self.PAGE, self.FETCH_DEFAULT))

    def test_every_safelisted_content_type_is_refused(self):
        """These three are what a browser may send without asking first, and a
        form post uses two of them."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertFalse(policy.allows_content_type("POST", self.PAGE, "text/plain"))
        self.assertFalse(policy.allows_content_type("POST", self.PAGE, self.FORM))
        self.assertFalse(policy.allows_content_type("POST", self.PAGE, "multipart/form-data; boundary=x"))

    def test_a_page_posting_json_is_allowed(self):
        """The browser asks before sending this, and the CORS policy answers,
        which is the gate the rule hands the request back to."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("POST", self.PAGE, self.JSON))

    def test_a_charset_parameter_does_not_change_the_answer(self):
        """The media type names the format; what follows the semicolon does not."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("POST", self.PAGE, "application/json; charset=utf-8"))

    def test_the_media_type_is_read_without_regard_to_case(self):
        """A header value is not case sensitive, and a client may send any spelling."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("POST", self.PAGE, "Application/JSON"))
        self.assertFalse(policy.allows_content_type("POST", self.PAGE, "TEXT/PLAIN"))

    def test_a_media_type_built_on_json_is_allowed(self):
        """The +json suffix names a format carried as JSON, and a browser cannot
        send one without asking either."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("POST", self.PAGE, "application/vnd.example+json"))

    def test_a_caller_that_sent_no_origin_is_left_alone(self):
        """A process, a client library or a script is no browser, so nothing
        here applies to it and an existing deployment keeps working."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("POST", "", self.FORM))
        self.assertTrue(policy.allows_content_type("POST", None, "text/plain"))

    def test_a_get_is_left_alone(self):
        """A browser sends no body with a GET, and an admitted page makes a
        plain one that carries no content type at all."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("GET", self.PAGE, ""))

    def test_a_method_the_browser_must_ask_about_is_left_alone(self):
        """DELETE is unsafelisted in itself, so the preflight the CORS policy
        answers has already decided whether it may be sent."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.allows_content_type("DELETE", self.PAGE, "text/plain"))

    def test_a_lower_case_method_is_still_a_post(self):
        """The method reaches the rule as the caller wrote it, and a rule that
        missed "post" would let the whole attack back in."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertFalse(policy.allows_content_type("post", self.PAGE, self.FETCH_DEFAULT))

    def test_an_operator_can_turn_the_rule_off(self):
        """A deployment whose own pages post a form body needs a way through
        while they are moved over."""
        policy: ContentTypePolicy = ContentTypePolicy(False)
        self.assertFalse(policy.is_enforced())
        self.assertTrue(policy.allows_content_type("POST", self.PAGE, self.FETCH_DEFAULT))

    def test_the_rule_is_enforced_unless_it_is_turned_off(self):
        """Built with nothing said, it refuses, because a rule that defaulted
        to off would leave every service open until an operator found it."""
        policy: ContentTypePolicy = ContentTypePolicy()
        self.assertTrue(policy.is_enforced())


if __name__ == "__main__":
    unittest.main()
