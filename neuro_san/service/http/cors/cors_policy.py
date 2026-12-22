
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

from __future__ import annotations

from typing import Dict
from typing import List
from typing import Optional
from typing import Tuple


class CorsPolicy:
    """
    The cross-origin rules the neuro-san HTTP service answers with.

    A browser page that calls this service is on an origin of its own, so the
    browser asks permission before the call and checks the answer after it.
    Nothing of that concerns a neuro-san process, a client library or a script,
    none of which read these headers at all, which is why the policy admits
    nothing until an operator names the origins to admit.

    An origin is either an exact match, such as "https://console.example.com",
    or the wildcard "*", which admits every page on the internet. A browser
    leaves the default port of the scheme out of the Origin header, so
    "https://alpha.example:443" and "https://alpha.example" are one origin here,
    and so are "http://beta.example:80" and "http://beta.example".

    This class decides *who* is admitted and nothing else. Which methods and
    request headers an endpoint supports differ between the agent API and the
    health probes, so a caller states them when it asks for preflight headers.

    Credentials are never allowed. The service holds no cookie or session, and a
    caller's key travels in a header, which CORS treats as an ordinary header.
    Allowing credentials would also make the wildcard unusable, because browsers
    refuse that combination outright.
    """

    WILDCARD: str = "*"

    DEFAULT_PORTS: List[Tuple[str, str]] = [("http://", ":80"), ("https://", ":443")]

    PREFLIGHT_MAX_AGE_SECONDS: int = 600

    def __init__(self, origins: Optional[List[str]] = None) -> None:
        """
        Constructor

        :param origins: The origins to admit, or None to admit none. The single
                        entry "*" admits every origin.
        """
        self.origins: List[str] = []
        self.allow_any: bool = False
        given: List[str] = origins or []
        origin: str = ""
        # Hold the origins in the form the Origin header arrives in.
        for origin in given:
            normal: str = CorsPolicy.normalize(origin)
            if not normal:
                continue
            if normal == CorsPolicy.WILDCARD:
                self.allow_any = True
                continue
            if normal not in self.origins:
                self.origins.append(normal)

    @staticmethod
    def from_text(text: Optional[str]) -> CorsPolicy:
        """
        Build a policy from one configured value listing the origins.

        :param text: The configured origins, separated by commas, or None.
        :return: The policy the value describes.
        """
        origins: List[str] = []
        given: str = str(text or "")
        parts: List[str] = given.split(",")
        part: str = ""
        # One origin per comma separated entry; blank entries are ignored.
        for part in parts:
            stripped: str = part.strip()
            if stripped:
                origins.append(stripped)
        return CorsPolicy(origins)

    @staticmethod
    def normalize(origin: str) -> str:
        """
        Put an origin in the form an Origin header carries it.

        :param origin: The origin as an operator or a browser wrote it.
        :return: The origin in lower case, with no trailing slash and no
                 default port, or "" when there is nothing to compare.
        """
        text: str = str(origin or "")
        trimmed: str = text.strip()
        without_slash: str = trimmed.rstrip("/")
        lowered: str = without_slash.lower()
        return CorsPolicy.drop_default_port(lowered)

    @staticmethod
    def drop_default_port(origin: str) -> str:
        """
        Remove the port of an origin when the scheme makes it the default one.

        A browser writes "https://alpha.example" for a page on port 443, so an
        operator who names the port must still get a match.

        :param origin: The origin in lower case, with no trailing slash.
        :return: The origin as a browser serializes it.
        """
        scheme: str = ""
        port: str = ""
        # Each scheme has one default port, which a browser never sends.
        for scheme, port in CorsPolicy.DEFAULT_PORTS:
            on_scheme: bool = origin.startswith(scheme)
            on_port: bool = origin.endswith(port)
            if on_scheme and on_port:
                keep: int = len(origin) - len(port)
                return origin[:keep]
        return origin

    def is_enabled(self) -> bool:
        """
        Report whether the policy admits anything at all.

        :return: True when at least one origin is admitted.
        """
        has_named: bool = bool(self.origins)
        return self.allow_any or has_named

    def is_origin_allowed(self, origin: str) -> bool:
        """
        Report whether a page on one origin may read this service's answers.

        A caller that sent no Origin is no page, so no origin is admitted for
        it, even under the wildcard. That answer still carries the wildcard,
        which grants nothing to anyone in particular and says the same thing to
        every caller.

        :param origin: The value of the request's Origin header.
        :return: True when the origin is admitted.
        """
        enabled: bool = self.is_enabled()
        if not enabled:
            return False
        normal: str = CorsPolicy.normalize(origin)
        if not normal:
            return False
        is_named: bool = normal in self.origins
        return self.allow_any or is_named

    def response_headers(self, origin: str) -> Dict[str, str]:
        """
        Build the headers that let the calling page read an ordinary answer.

        An origin that is not admitted gets no permission header. Refusal in CORS
        is the absence of permission, never a header that says no.

        A policy that names origins answers one caller differently from another,
        so every answer it produces says it varies by Origin, refusals included.
        Leaving that off a refusal lets a shared cache keep the refusal and hand
        it to the admitted page later, where the call would then fail.

        The wildcard answers every caller the same, whether a browser sent an
        Origin or a process sent none, so its answer does not vary by origin and
        needs no Vary. The header means nothing to a caller that is not a
        browser, and an answer that carried it only sometimes would leave a
        cache holding one that a browser cannot use.

        :param origin: The value of the request's Origin header.
        :return: The headers to set, empty when the policy admits nothing.
        """
        headers: Dict[str, str] = {}
        if not self.is_enabled():
            return headers
        if self.allow_any:
            headers["Access-Control-Allow-Origin"] = CorsPolicy.WILDCARD
            return headers
        # The answer differs by origin, so caches must key on the header.
        headers["Vary"] = "Origin"
        admitted: bool = self.is_origin_allowed(origin)
        if not admitted:
            return headers
        normal: str = CorsPolicy.normalize(origin)
        headers["Access-Control-Allow-Origin"] = normal
        return headers

    def preflight_headers(self, origin: str, methods: List[str],
                          allowed_headers: str) -> Dict[str, str]:
        """
        Build the headers that answer a browser's preflight question.

        :param origin: The value of the request's Origin header.
        :param methods: The methods the endpoint being asked about supports.
        :param allowed_headers: The request headers the endpoint accepts, as one
                                comma separated string.
        :return: The headers to set, which grant nothing when the origin is not
                 admitted.
        """
        headers: Dict[str, str] = self.response_headers(origin)
        admitted: bool = self.is_origin_allowed(origin)
        if not admitted:
            return headers
        headers["Access-Control-Allow-Methods"] = ", ".join(methods)
        headers["Access-Control-Allow-Headers"] = allowed_headers
        headers["Access-Control-Max-Age"] = str(CorsPolicy.PREFLIGHT_MAX_AGE_SECONDS)
        return headers
