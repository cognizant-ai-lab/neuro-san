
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

from typing import List


class ContentTypePolicy:
    """
    The rule that decides whether a request a browser sent is acted on at all.

    CorsPolicy decides who may read an answer. It does not decide who may send
    a request, and the two are not the same question. A browser sends a POST
    without asking permission first whenever the body's type is one of the
    three CORS safelisted ones: text/plain, application/x-www-form-urlencoded
    and multipart/form-data. A fetch() given a string body picks text/plain by
    default, so a page on any origin can start an agent and leave the operator
    paying for the run, even though the browser then refuses to show that page
    the answer. Here the request is the damage, not the answer.

    application/json is not safelisted. A browser cannot send it without a
    preflight, and the preflight is the question CorsPolicy answers. Requiring
    it of a POST that carries an Origin therefore puts the browser back behind
    the policy, whether the policy names an origin or admits nothing at all.

    Only POST is asked about. A browser sends no body with GET or HEAD, and
    every other method is unsafelisted in itself, which means the browser asks
    before sending one and CorsPolicy has already answered.

    A caller that is not a browser sends no Origin and is left alone. Nothing
    here would protect it: a process that can reach the service calls it
    directly and has no use for a page to act on its behalf. That is also why
    the rule costs an existing deployment nothing, since its clients are
    processes and scripts.
    """

    JSON_MEDIA_TYPE: str = "application/json"

    JSON_SUFFIX: str = "+json"

    # The one method that carries a body and that a browser may send without
    # asking the service first.
    CHECKED_METHODS: List[str] = ["POST"]

    def __init__(self, enforced: bool = True):
        """
        Constructor

        :param enforced: False lets every content type through, for an operator
                         whose own pages have not moved to JSON bodies yet.
        """
        self.enforced: bool = enforced

    def is_enforced(self) -> bool:
        """
        Report whether the rule refuses anything.

        :return: True when a browser's POST must carry a JSON body type.
        """
        return self.enforced

    @staticmethod
    def media_type(content_type: str) -> str:
        """
        Take the media type out of a Content-Type header.

        The header carries parameters after a semicolon, as in
        "text/plain;charset=UTF-8", and only the part before it names a format.

        :param content_type: The value of the request's Content-Type header.
        :return: The media type in lower case, or "" when there is none.
        """
        text: str = str(content_type or "")
        parts: List[str] = text.split(";")
        first: str = parts[0]
        return first.strip().lower()

    @staticmethod
    def is_json(content_type: str) -> bool:
        """
        Report whether a Content-Type names a JSON body.

        :param content_type: The value of the request's Content-Type header.
        :return: True for application/json, and for a media type built on JSON
                 with the +json suffix, as in application/vnd.example+json.
        """
        media: str = ContentTypePolicy.media_type(content_type)
        if media == ContentTypePolicy.JSON_MEDIA_TYPE:
            return True
        return media.endswith(ContentTypePolicy.JSON_SUFFIX)

    def allows(self, method: str, origin: str, content_type: str) -> bool:
        """
        Report whether a request may be acted on.

        :param method: The request's HTTP method.
        :param origin: The value of the request's Origin header, which is ""
                       when the caller is not a browser.
        :param content_type: The value of the request's Content-Type header.
        :return: True when the request may go through to the endpoint.
        """
        if not self.enforced:
            return True
        upper: str = str(method or "").upper()
        if upper not in ContentTypePolicy.CHECKED_METHODS:
            return True
        sender: str = str(origin or "").strip()
        if not sender:
            return True
        return ContentTypePolicy.is_json(content_type)
