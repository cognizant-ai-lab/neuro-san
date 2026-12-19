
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

from logging import Logger
from logging import getLogger
from typing import Optional

from leaf_common.logging.log_once import LogOnce

from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig
from neuro_san.service.http.cors.content_type_policy import ContentTypePolicy
from neuro_san.service.http.cors.cors_policy import CorsPolicy


class CorsPolicyFactory:
    """
    Reads the operator's cross-origin settings and builds the policies from them.

    Two settings say who may read an answer, and the newer one wins:

    * AGENT_ALLOW_CORS_ORIGINS names the origins to admit, separated by commas.
      This is the setting to use. Naming one origin admits one browser page and
      leaves every other page refused, which is what the same-origin rule does
      for a service that names nothing.
    * AGENT_ALLOW_CORS_HEADERS is the older flag. Any value admitted every page
      on the internet, and it still does, so an existing deployment keeps
      working. It is reported as deprecated, because a service reachable from a
      browser with no caller authentication has no business admitting everyone.

    A third setting says what a browser must send to be heard at all:

    * AGENT_REQUIRE_JSON_CONTENT_TYPE makes a POST that carries an Origin state
      a JSON content type, which a browser cannot do without a preflight. It is
      on by default, because without it any page on the internet can start an
      agent no matter what the settings above say. An operator whose own pages
      still post a safelisted content type sets it to false while they move.

    Reading the settings is kept apart from applying them so that each policy
    stays a plain object a test can build. Callers decide when to read the
    operator's settings.
    """

    ORIGINS_KEY: str = "service.http.AGENT_ALLOW_CORS_ORIGINS"

    LEGACY_WILDCARD_KEY: str = "service.http.AGENT_ALLOW_CORS_HEADERS"

    REQUIRE_JSON_KEY: str = "service.http.AGENT_REQUIRE_JSON_CONTENT_TYPE"

    DEPRECATION_MESSAGE: str = (
        "AGENT_ALLOW_CORS_HEADERS admits every origin, which lets any page a "
        "browser visits call this service and read the answers. Name the origins "
        "to admit in AGENT_ALLOW_CORS_ORIGINS instead."
    )

    @staticmethod
    def create_cors_policy() -> CorsPolicy:
        """
        Build the policy this service runs with.

        :return: The policy, which admits nothing when neither setting is set.
        """
        named: Optional[str] = NeuroSanConfig.get_non_empty(CorsPolicyFactory.ORIGINS_KEY)
        if named:
            return CorsPolicy.from_text(named)
        if NeuroSanConfig.get_bool(CorsPolicyFactory.LEGACY_WILDCARD_KEY):
            logger: Logger = getLogger(CorsPolicyFactory.__name__)
            log_once: LogOnce = LogOnce(logger)
            log_once.warning(CorsPolicyFactory.DEPRECATION_MESSAGE)
            return CorsPolicy([CorsPolicy.WILDCARD])
        return CorsPolicy()

    @staticmethod
    def create_content_type_policy(content_type: Optional[str]) -> ContentTypePolicy:
        """
        Build the content type rule this service runs with.

        :param content_type: The value of the request's Content-Type header, or None when the request has no body.
        :return: The rule, which is enforced unless an operator turns it off.
        """
        enforced: bool = NeuroSanConfig.get_bool(CorsPolicyFactory.REQUIRE_JSON_KEY)
        return ContentTypePolicy(content_type, enforced)
