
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

from typing import Any
from typing import Dict
from typing import List
from typing import Optional

from http import HTTPStatus

import json
import asyncio

import tornado

from typing_extensions import override

from leaf_common.utils.async_atomic_counter import AsyncAtomicCounter
from neuro_san.internals.interfaces.agent_storage_source import AgentStorageSource
from neuro_san.internals.interfaces.storage_class import StorageClass
from neuro_san.internals.reservations.agent_reservation import AgentReservation
from neuro_san.internals.network_providers.expiring_agent_network_storage import ExpiringAgentNetworkStorage
from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig
from neuro_san.service.generic.async_agent_service import AsyncAgentService
from neuro_san.service.generic.async_agent_service_provider import AsyncAgentServiceProvider
from neuro_san.service.interfaces.agent_authorizer import AgentAuthorizer
from neuro_san.service.utils.request_util import RequestUtil
from neuro_san.service.utils.server_context import ServerContext
from neuro_san.service.http.cors.content_type_policy import ContentTypePolicy
from neuro_san.service.http.cors.cors_policy_factory import CorsPolicyFactory
from neuro_san.service.http.handlers.cors_request_handler import CorsRequestHandler
from neuro_san.service.http.logging.http_logger import HttpLogger


# One attribute per injected service setting, plus the request and worker ids.
class BaseRequestHandler(CorsRequestHandler):
    """
    Abstract handler class for neuro-san API calls.
    Provides logic to inject neuro-san service specific data
    into local handler context.
    The base class answers the browser's cross-origin questions.
    """
    request_id_counter: AsyncAtomicCounter = AsyncAtomicCounter()

    CONTENT_TYPE_HEADER: str = "Content-Type"

    UNSUPPORTED_CONTENT_TYPE_MESSAGE: str = (
        "A request sent from a browser page must carry a JSON Content-Type."
    )

    # pylint: disable=attribute-defined-outside-init
    def initialize(self, **kwargs):
        """
        This method is called by Tornado framework to allow
        injecting service-specific data into local handler context.
        :param kwargs: dictionary of named parameters, including:
            "agent_policy" - abstract policy for agent requests;
            "forwarded_request_metadata" - list of request metadata keys to forward;
            "openapi_service_spec" - OpenAPI service spec dictionary;
            "server_context" - ServerContext instance for this server.
            "logging_config" - logging configuration dictionary
        """
        # Set up local members from kwargs dictionary passed in:
        self.agent_policy: AgentAuthorizer = kwargs.pop("agent_policy", None)
        self.forwarded_request_metadata: List[str] = kwargs.pop("forwarded_request_metadata", [])
        self.openapi_service_spec: Dict[str, Any] = kwargs.pop("openapi_service_spec", None)
        self.server_context: ServerContext = kwargs.pop("server_context", None)
        logging_config: Dict[str, Any] = kwargs.pop("logging_config", None)

        self.logger = HttpLogger(self.forwarded_request_metadata, logging_config)
        self.show_absent: bool = NeuroSanConfig.get_bool("service.diagnostics.AGENT_SHOW_ABSENT_METADATA")
        self.request_id: int = 0
        self.worker_id: int = -1
        if self.server_context is not None:
            self.worker_id = self.server_context.get_worker_id()

    @override
    def cors_methods(self) -> List[str]:
        """
        State the methods the agent API answers.

        :return: The methods to advertise to a browser.
        """
        return ["GET", "POST", "OPTIONS"]

    @override
    def cors_allowed_headers(self) -> str:
        """
        State the request headers the agent API accepts, which include
        the metadata keys this service forwards.

        :return: The header names, as one comma separated string.
        """
        headers: str = CorsRequestHandler.DEFAULT_ALLOWED_HEADERS
        metadata_headers: str = ", ".join(self.forwarded_request_metadata)
        if len(metadata_headers) > 0:
            headers += f", {metadata_headers}"
        return headers

    def get_metadata(self) -> Dict[str, Any]:
        """
        Extract user metadata defined by self.forwarded_request_metadata list
        from incoming request.
        :return: dictionary of user request metadata; possibly empty
        """
        metadata_dict: Dict[str, Any] =\
            BaseRequestHandler.get_request_metadata(
                self.request,
                self.forwarded_request_metadata,
                self.worker_id,
                self.show_absent,
                self.logger)
        # Put in our own unique id so we have some way to track this request:
        user_request_id: str = metadata_dict.get("request_id", "None")
        if user_request_id == "None":
            metadata_dict["request_id"] = f"request-{self.request_id}"
        return metadata_dict

    @classmethod
    def get_request_metadata(cls, request,
                             forwarded_request_metadata: List[str],
                             worker_id: int = -1,
                             show_absent: bool = False,
                             logger: HttpLogger = None
                             ) -> Dict[str, Any]:
        """
        Extract user metadata defined by forwarded_request_metadata list
        from incoming request.
        :param request: incoming http request
        :param forwarded_request_metadata: list of metadata keys
        :param worker_id: worker id to use for logging; default is -1 (no worker id)
        :param show_absent: if True, will provide debug printout
               for all request metadata keys absent from incoming request headers;
               if False does nothing.
        :param logger: logger to use
        :return: dictionary of user request metadata; possibly empty
        """
        headers: Dict[str, Any] = request.headers
        result: Dict[str, Any] = {}
        for item_name in forwarded_request_metadata:
            if item_name in headers.keys():
                result[item_name] = headers[item_name]
            else:
                if show_absent and logger:
                    logger.warning({}, "[%d] MISSING METADATA VALUE: %s request %s",
                                   worker_id, item_name, request.uri)
                result[item_name] = "None"
        return result

    async def get_service(self, agent_name: str, metadata: Dict[str, Any]) -> AsyncAgentService:
        """
        Get agent's AsyncAgentService for request execution
        :param agent_name: agent name
        :param metadata: metadata to be used for logging if necessary.
        :return: instance of AsyncAgentService if it is defined for this agent
                 None otherwise
        """
        is_authorized: bool = False
        service_provider: AsyncAgentServiceProvider = None
        is_authorized, service_provider = await self.agent_policy.allow_agent(agent_name, metadata)

        if not is_authorized:
            # Forbidden
            self.set_status(403)
            self.do_finish()
            return None

        if service_provider is not None:
            return service_provider.get_service()

        # Now, this could be a temporary network created outside of our service:
        # Does it look like a temporary network name?
        if AgentReservation.is_reservation_name(agent_name):
            # Get temporary network storage:
            storage_source_dict: Dict[str, AgentStorageSource] = self.server_context.get_network_storage_dict()
            temp_storage: AgentStorageSource = storage_source_dict.get(StorageClass.TEMP, None)
            if temp_storage is None or not isinstance(temp_storage, ExpiringAgentNetworkStorage):
                self.set_status(500)
                self.logger.error(metadata, "[%d] error: Temporary network storage is not properly configured.",
                                  self.worker_id)
                self.do_finish()
                return None
            # This call will trigger temp network lookup in external storage
            # and if found, it will be registered in our service
            # and become available for future requests until it expires.
            # Note that "network_provider" result is not used directly here,
            # but the call is necessary to trigger the "side effect" of lookup and registration of temp network.
            # We delegate call execution to a thread to avoid blocking server event loop
            # with potentially slow external storage access.
            network_provider = await asyncio.to_thread(temp_storage.get_agent_network_provider, agent_name)
            if network_provider is not None:
                # Now that our service is aware of this temp network,
                # we can query our policy again,
                # and we already know that this agent has been authorized:
                _, service_provider = await self.agent_policy.allow_agent(agent_name, metadata)
                # If service provider is still None,
                # that means something went very wrong - bail out:
                if service_provider is not None:
                    return service_provider.get_service()

        # Nothing worked - so we report resource not found
        self.set_status(404)
        self.logger.error(metadata, "[%d] error: Invalid request path %s",
                          self.worker_id, self.request.path)
        self.do_finish()
        return None

    def process_exception(self, exc: Exception):
        """
        Process exception raised during request handling
        """
        if exc is None:
            return
        if isinstance(exc, json.JSONDecodeError):
            # Handle invalid JSON input
            self.set_status(HTTPStatus.BAD_REQUEST)
            self.write({"error": "Invalid JSON format"})
            self.logger.error(self.get_metadata(), "[%d] error: Invalid JSON format", self.worker_id)
            return

        # General exception case:
        self.set_status(HTTPStatus.INTERNAL_SERVER_ERROR)
        self.write({"error": "Internal server error"})
        self.logger.error(self.get_metadata(), "[%d] Internal server error: %s",
                          self.worker_id, str(exc))

    def data_received(self, chunk):
        """
        Method overrides abstract method of RequestHandler
        with no-op implementation.
        """
        return

    # Tornado can handle both syns and async versions of "prepare" method
    # pylint: disable=invalid-overridden-method
    async def prepare(self):
        if not self.application.is_serving():
            self.set_status(HTTPStatus.SERVICE_UNAVAILABLE)
            self.write({"error": "Server is shutting down"})
            self.logger.error(self.get_metadata(), "[%d] Server is shutting down", self.worker_id)
            self.do_finish()
            return

        # Get unique request id in case we will need it:
        self.request_id = await self.request_id_counter.increment()

        self.logger.debug(self.get_metadata(), "[%d] [REQUEST RECEIVED] %s %s",
                          self.worker_id, self.request.method, self.request.uri)

        if not self.is_content_type_allowed():
            self.logger.warning(self.get_metadata(),
                                "[%d] Refused %s %s: a browser page sent the content type %s",
                                self.worker_id, self.request.method, self.request.uri,
                                self.request.headers.get(BaseRequestHandler.CONTENT_TYPE_HEADER, ""))
            self.do_finish(HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                           BaseRequestHandler.UNSUPPORTED_CONTENT_TYPE_MESSAGE)
            return

    def is_content_type_allowed(self) -> bool:
        """
        Report whether this request's content type lets it reach the endpoint.

        The rule is read per request, as the cross-origin settings beside it
        are, so an operator who turns it off does not restart the service.

        :return: True when the request may go through.
        """
        origin: str = self.request_origin()
        content_type: str = self.request.headers.get(BaseRequestHandler.CONTENT_TYPE_HEADER, "")
        policy: ContentTypePolicy = CorsPolicyFactory.create_content_type_policy(content_type)
        return policy.allows_content_type(self.request.method, origin)

    def do_finish(self, status_code: HTTPStatus = HTTPStatus.OK, err_message: Optional[str] = None):
        """
        Wrapper for finish() call,
        with check for result status code and error message to write out if necessary,
        Also check for closed client connection.
        :param status_code: HTTP status code to set for response; default is 200 OK
        :param err_message: error message to write out in response body in case of error;
            default is None, which means no error message will be written out.
        """
        if status_code != HTTPStatus.OK:
            self.set_status(status_code)
            if err_message:
                # HTML-escape the error message defensively, since some err_message
                # values may originate from user-controlled input.
                self.write({"error": RequestUtil.safe_message(err_message)})
        try:
            self.finish()
        except tornado.iostream.StreamClosedError:
            self.logger.warning(self.get_metadata(), "[%d] Finish: client closed connection unexpectedly.",
                                self.worker_id)

    async def do_flush(self) -> bool:
        """
        Wrapper for flush() call
        with check for closed client connection.
        """
        try:
            await self.flush()
            return True
        except tornado.iostream.StreamClosedError:
            self.logger.warning(self.get_metadata(), "[%d] Flush: client closed connection unexpectedly.",
                                self.worker_id)
            return False

    async def options(self, *_args, **_kwargs):
        """
        Handles OPTIONS requests for CORS support
        """
        # No body needed. Tornado will return a 204 No Content by default
        self.set_preflight_headers()
        self.set_status(HTTPStatus.NO_CONTENT)
        self.do_finish()
