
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

from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig
from neuro_san.service.http.cors.cors_policy import CorsPolicy


class CorsConfig:
    """
    Reads the operator's cross-origin settings and builds the policy from them.

    Two settings, and the newer one wins:

    * AGENT_ALLOW_CORS_ORIGINS names the origins to admit, separated by commas.
      This is the setting to use. Naming one origin admits one browser page and
      leaves every other page refused, which is what the same-origin rule does
      for a service that names nothing.
    * AGENT_ALLOW_CORS_HEADERS is the older flag. Any value admitted every page
      on the internet, and it still does, so an existing deployment keeps
      working. It is reported as deprecated, because a service reachable from a
      browser with no caller authentication has no business admitting everyone.

    Reading the settings is kept apart from applying them so that the policy
    stays a plain object a test can build, and so that a server reads the
    operator's choice once at start rather than on every request.
    """

    ORIGINS_KEY: str = "service.http.AGENT_ALLOW_CORS_ORIGINS"

    LEGACY_WILDCARD_KEY: str = "service.http.AGENT_ALLOW_CORS_HEADERS"

    DEPRECATION_MESSAGE: str = (
        "AGENT_ALLOW_CORS_HEADERS admits every origin, which lets any page a "
        "browser visits call this service and read the answers. Name the origins "
        "to admit in AGENT_ALLOW_CORS_ORIGINS instead."
    )

    @staticmethod
    def policy() -> CorsPolicy:
        """
        Build the policy this service runs with.

        :return: The policy, which admits nothing when neither setting is set.
        """
        named: Optional[str] = NeuroSanConfig.get_non_empty(CorsConfig.ORIGINS_KEY)
        if named:
            return CorsPolicy.from_text(named)
        if NeuroSanConfig.get_bool(CorsConfig.LEGACY_WILDCARD_KEY):
            logger: Logger = getLogger(CorsConfig.__name__)
            logger.warning(CorsConfig.DEPRECATION_MESSAGE)
            return CorsPolicy([CorsPolicy.WILDCARD])
        return CorsPolicy()
