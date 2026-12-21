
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
from typing import Optional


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

    def __init__(self, content_type: Optional[str], enforced: bool = True) -> None:
        """
        Constructor
        :param content_type: The Content-Type header of the request.
        :param enforced: False lets every content type through, for an operator
                         whose own pages have not moved to JSON bodies yet.
        """
        self.enforced: bool = enforced
        text: str = str(content_type or "")
        parts: List[str] = text.split(";")
        first: str = parts[0]
        self.content_type: str = first.strip().lower()

    def is_enforced(self) -> bool:
        """
        Report whether the rule refuses anything.

        :return: True when a browser's POST must carry a JSON body type.
        """
        return self.enforced

    def is_json(self) -> bool:
        """
        Report whether a Content-Type names a JSON body.

        :return: True for application/json, and for a media type built on JSON
                 with the +json suffix, as in application/vnd.example+json.
        """
        if self.content_type == ContentTypePolicy.JSON_MEDIA_TYPE:
            return True
        return self.content_type.endswith(ContentTypePolicy.JSON_SUFFIX)

    def allows_content_type(self, method: str, origin: str) -> bool:
        """
        Report whether a request may be acted on.

        :param method: The request's HTTP method.
        :param origin: The value of the request's Origin header, which is ""
                       when the caller is not a browser.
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
        return self.is_json()
