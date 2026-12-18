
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

from typing_extensions import override

from tornado.httputil import HTTPHeaders
from tornado.web import RequestHandler

from neuro_san.service.http.cors.cors_config import CorsConfig
from neuro_san.service.http.cors.cors_policy import CorsPolicy


class CorsRequestHandler(RequestHandler):
    """
    The base of every neuro-san HTTP endpoint a browser page may call.

    The permission headers go on in set_default_headers, which Tornado calls
    for the first answer and again after every clear(). send_error() clears,
    so an error answer carries the headers as well. Without them a browser
    hides the answer from the page that asked, whatever the status code says,
    and the page is left reporting a network failure in place of the message
    the service wrote.

    Which origins are admitted comes from the configuration, read per request
    as the setting this replaces was. Which methods and request headers an
    endpoint supports differ between the agent API and the health probes, so a
    subclass states its own by overriding cors_methods() and
    cors_allowed_headers().

    Tornado builds the handler before it calls initialize(), so nothing here
    may read what initialize() injects. The preflight answer is the exception:
    options() runs per request, well after initialize().
    """

    ORIGIN_HEADER: str = "Origin"

    VARY_HEADER: str = "Vary"

    DEFAULT_METHODS: List[str] = ["GET", "OPTIONS"]

    DEFAULT_ALLOWED_HEADERS: str = "Content-Type, Transfer-Encoding"

    def cors_policy(self) -> CorsPolicy:
        """
        Read the policy this service runs with.

        :return: The policy, which admits nothing until an operator names an
                 origin.
        """
        return CorsConfig.policy()

    def cors_methods(self) -> List[str]:
        """
        State the methods this endpoint answers, for the preflight question.

        :return: The methods to advertise.
        """
        return list(CorsRequestHandler.DEFAULT_METHODS)

    def cors_allowed_headers(self) -> str:
        """
        State the request headers this endpoint accepts, for the preflight
        question.

        :return: The header names, as one comma separated string.
        """
        return CorsRequestHandler.DEFAULT_ALLOWED_HEADERS

    def request_origin(self) -> str:
        """
        Read the origin of the page that made the request.

        :return: The Origin header, or "" when the caller sent none, which is
                 what a neuro-san process, a client library or a script does.
        """
        headers: HTTPHeaders = self.request.headers
        return headers.get(CorsRequestHandler.ORIGIN_HEADER, "")

    @override
    def set_default_headers(self) -> None:
        """
        Put the permission headers on every answer this handler writes.

        :return: Nothing.
        """
        policy: CorsPolicy = self.cors_policy()
        origin: str = self.request_origin()
        headers: Dict[str, str] = policy.response_headers(origin)
        if policy.is_enabled():
            # A refused answer has to name Origin as well, or a shared cache
            # could hand that answer to the page the policy does admit.
            headers[CorsRequestHandler.VARY_HEADER] = CorsRequestHandler.ORIGIN_HEADER
        name: str = ""
        value: str = ""
        # Tornado has already cleared the headers, so set each one again.
        for name, value in headers.items():
            self.set_header(name, value)

    def set_preflight_headers(self) -> None:
        """
        Add the headers that answer a browser's preflight question, which an
        endpoint's options() calls before it finishes the request.

        An origin the policy does not admit gets no header at all, which is
        how a browser is told no.

        :return: Nothing.
        """
        policy: CorsPolicy = self.cors_policy()
        origin: str = self.request_origin()
        methods: List[str] = self.cors_methods()
        allowed_headers: str = self.cors_allowed_headers()
        headers: Dict[str, str] = policy.preflight_headers(origin, methods, allowed_headers)
        name: str = ""
        value: str = ""
        # The preflight answer needs the methods and headers on top of what
        # set_default_headers has already put on.
        for name, value in headers.items():
            self.set_header(name, value)

    @override
    def data_received(self, chunk: bytes) -> None:
        """
        Fulfill the abstract method of RequestHandler.

        :param chunk: The bytes that arrived, which no endpoint streams in.
        :return: Nothing.
        """
        return
