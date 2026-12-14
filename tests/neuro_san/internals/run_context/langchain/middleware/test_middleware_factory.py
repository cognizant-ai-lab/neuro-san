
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

from unittest import TestCase
from unittest.mock import MagicMock

from typing_extensions import override

from langchain.agents.middleware import PIIMiddleware
from langchain.agents.middleware.types import AgentMiddleware
from langgraph.checkpoint.memory import InMemorySaver

from neuro_san.internals.run_context.langchain.middleware.middleware_factory import MiddlewareFactory

MIDDLEWARE_CLASS: str = "langchain.agents.middleware.PIIMiddleware"


class TestMiddlewareFactory(TestCase):
    """
    Tests for MiddlewareFactory's checks on the classes an agent network names.
    """

    @override
    def setUp(self) -> None:
        """
        Gives each test a fresh MiddlewareFactory whose invocation context is a mock.
        """
        origin: List[Dict[str, Any]] = [{"tool": "test_agent", "instantiation_index": 1}]
        invocation_context: MagicMock = MagicMock()
        invocation_context.get_origination.return_value.add_spec_name_to_origin.return_value = origin
        self.factory: MiddlewareFactory = MiddlewareFactory(invocation_context, origin, [], MagicMock())

    @staticmethod
    def middleware_config(checkpointer_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Builds a middleware config for PIIMiddleware with the given checkpointer config.

        :param checkpointer_config: The value of the config's "checkpointer" key
        :return: A middleware config dictionary
        """
        return {
            "class": MIDDLEWARE_CLASS,
            "args": {"pii_type": "email"},
            "checkpointer": checkpointer_config,
        }

    def test_creates_langgraph_checkpointer(self) -> None:
        """
        Tests that a langgraph checkpointer is created along with its middleware.
        """
        config: Dict[str, Any] = self.middleware_config({"class": "langgraph.checkpoint.memory.InMemorySaver"})

        middleware: AgentMiddleware = None
        checkpointer: Any = None
        middleware, checkpointer = self.factory.create_middleware(config, {})

        self.assertIsInstance(middleware, PIIMiddleware)
        self.assertIsInstance(checkpointer, InMemorySaver)

    def test_refuses_checkpointer_that_is_not_langgraph_checkpointer(self) -> None:
        """
        Tests that a checkpointer class that is not a langgraph checkpointer is refused before it is created,
        so an agent network cannot construct an arbitrary class (e.g. subprocess.Popen) with its own args.
        """
        # A harmless stand-in for any importable class that is not a checkpointer.
        config: Dict[str, Any] = self.middleware_config({"class": "collections.OrderedDict", "args": {}})

        with self.assertRaises(ValueError) as context:
            self.factory.create_middleware(config, {})

        self.assertIn("BaseCheckpointSaver", str(context.exception))

    def test_no_checkpointer_without_config(self) -> None:
        """
        Tests that no checkpointer is created when the middleware config does not name one.
        """
        config: Dict[str, Any] = {"class": MIDDLEWARE_CLASS, "args": {"pii_type": "email"}}

        checkpointer: Any = None
        _, checkpointer = self.factory.create_middleware(config, {})

        self.assertIsNone(checkpointer)
