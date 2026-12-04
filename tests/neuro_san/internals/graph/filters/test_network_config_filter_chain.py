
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

import os

from unittest import TestCase
from unittest.mock import patch

from typing_extensions import override

from neuro_san.internals.graph.filters.network_config_filter_chain import NetworkConfigFilterChain
from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig


class TestNetworkConfigFilterChain(TestCase):
    """
    Unit tests for NetworkConfigFilterChain: the filters it applies and their order.
    """

    @override
    def setUp(self) -> None:
        """
        Reloads NeuroSanConfig after each test, once the environment the test changed is restored.
        """
        self.addCleanup(NeuroSanConfig.reset_for_testing)

    @staticmethod
    def filter_with_default_toolbox(config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Filters the config with AGENT_TOOLBOX_INFO_FILE unset, so only the default toolbox counts.

        :param config: The agent network config dictionary
        :return: The filtered config dictionary
        """
        with patch.dict(os.environ):
            os.environ.pop("AGENT_TOOLBOX_INFO_FILE", None)
            NeuroSanConfig.reset_for_testing()
            return NetworkConfigFilterChain().filter_config(config)

    def test_toolbox_entry_gets_the_defaults(self) -> None:
        """
        The entry added for a toolbox tool listed by name gets the network-wide defaults,
        like an entry written in the file, because ToolboxEntryConfigFilter runs before DefaultsConfigFilter.
        """
        config: Dict[str, Any] = {
            "max_execution_seconds": 30,
            "tools": [
                {
                    "name": "announcer",
                    "instructions": "Tell the user the time.",
                    "tools": ["get_current_date_time"],
                },
            ],
        }

        result: Dict[str, Any] = self.filter_with_default_toolbox(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 2)
        self.assertEqual(tools[1].get("toolbox"), "get_current_date_time")
        self.assertEqual(tools[1].get("max_execution_seconds"), 30)

    def test_toolbox_tool_listed_by_an_agent_from_replacement_values(self) -> None:
        """
        A toolbox tool listed by an agent spec that comes whole from replacement_values
        gets its entry, because ToolboxEntryConfigFilter runs after commondefs substitution.
        """
        config: Dict[str, Any] = {
            "commondefs": {
                "replacement_values": {
                    "announcer_spec": {
                        "name": "announcer",
                        "instructions": "Tell the user the time.",
                        "tools": ["get_current_date_time"],
                    },
                },
            },
            "tools": [
                "announcer_spec",
            ],
        }

        result: Dict[str, Any] = self.filter_with_default_toolbox(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 2)
        self.assertEqual(tools[1].get("toolbox"), "get_current_date_time")

    def test_entry_renamed_by_name_correction_is_not_doubled(self) -> None:
        """
        An agent that lists the corrected name of an entry such as "get/current_date_time"
        still gets that entry, and no second entry for the toolbox tool of the same name.
        """
        config: Dict[str, Any] = {
            "tools": [
                {
                    "name": "announcer",
                    "instructions": "Tell the user the time.",
                    "tools": ["get_current_date_time"],
                },
                {
                    "name": "get/current_date_time",
                    "toolbox": "get_current_date_time",
                },
            ],
        }

        result: Dict[str, Any] = self.filter_with_default_toolbox(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 2)
        self.assertEqual(tools[1].get("name"), "get_current_date_time")

    def test_description_gets_its_replacement_strings(self) -> None:
        """
        A sub-agent's description that uses replacement strings is filled in inside
        the function block made from it.
        """
        config: Dict[str, Any] = {
            "commondefs": {
                "replacement_strings": {
                    "genre": "fiction",
                },
            },
            "tools": [
                {
                    "name": "book_recommender",
                    "instructions": "Recommend books.",
                    "tools": ["fiction_recommender"],
                },
                {
                    "name": "fiction_recommender",
                    "description": "Recommends {genre} books.",
                    "instructions": "Recommend {genre} books.",
                },
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        function: Dict[str, Any] = tools[1].get("function")
        self.assertEqual(function.get("description"), "Recommends fiction books.")
        self.assertEqual(function.get("parameters").get("required"), ["inquiry"])
        self.assertIsNone(tools[0].get("function"))

    def test_agent_spec_from_replacement_values_gets_a_function(self) -> None:
        """
        A sub-agent spec that comes whole from replacement_values gets its function
        block, because DescriptionConfigFilter runs after commondefs substitution.
        """
        config: Dict[str, Any] = {
            "commondefs": {
                "replacement_values": {
                    "fiction_spec": {
                        "name": "fiction_recommender",
                        "description": "Recommends fiction books.",
                        "instructions": "Recommend fiction books.",
                    },
                },
            },
            "tools": [
                {
                    "name": "book_recommender",
                    "instructions": "Recommend books.",
                    "tools": ["fiction_recommender"],
                },
                "fiction_spec",
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        function: Dict[str, Any] = result.get("tools")[1].get("function")
        self.assertEqual(function.get("description"), "Recommends fiction books.")
        self.assertEqual(function.get("parameters").get("required"), ["inquiry"])

    def test_front_man_description_joins_the_global_sly_data_schema(self) -> None:
        """
        A front man that gives only a top-level description keeps the sly_data_schema
        that the network-wide defaults put into its function block, and gets the description too.
        """
        config: Dict[str, Any] = {
            "sly_data_schema": {
                "type": "object",
                "properties": {
                    "llm_config": {
                        "type": "object",
                    },
                },
                "required": ["llm_config"],
            },
            "tools": [
                {
                    "name": "book_recommender",
                    "description": "Recommends books.",
                    "instructions": "Recommend books.",
                },
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        function: Dict[str, Any] = result.get("tools")[0].get("function")
        self.assertEqual(function.get("description"), "Recommends books.")
        self.assertEqual(function.get("sly_data_schema").get("required"), ["llm_config"])
        self.assertIsNone(function.get("parameters"))

    def test_function_made_from_a_description_gets_the_default_parameters(self) -> None:
        """
        A sub-agent that gives only a top-level description gets the default parameters,
        because DefaultParametersConfigFilter runs after DescriptionConfigFilter.
        """
        config: Dict[str, Any] = {
            "tools": [
                {
                    "name": "book_recommender",
                    "instructions": "Recommend books.",
                    "tools": ["fiction_recommender"],
                },
                {
                    "name": "fiction_recommender",
                    "description": "Recommends fiction books.",
                    "instructions": "Recommend fiction books.",
                },
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        function: Dict[str, Any] = result.get("tools")[1].get("function")
        self.assertEqual(function.get("description"), "Recommends fiction books.")
        self.assertEqual(function.get("parameters").get("required"), ["inquiry"])

    def test_sub_agent_with_a_function_without_parameters_gets_the_default(self) -> None:
        """
        A sub-agent whose function block has a description and no parameters gets the
        default parameters, so its caller can send it the request.
        """
        config: Dict[str, Any] = {
            "tools": [
                {
                    "name": "book_recommender",
                    "instructions": "Recommend books.",
                    "tools": ["fiction_recommender"],
                },
                {
                    "name": "fiction_recommender",
                    "function": {
                        "description": "Recommends fiction books.",
                    },
                    "instructions": "Recommend fiction books.",
                },
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        function: Dict[str, Any] = result.get("tools")[1].get("function")
        self.assertEqual(function.get("description"), "Recommends fiction books.")
        self.assertEqual(function.get("parameters").get("required"), ["inquiry"])

    def test_coded_tool_with_description_gets_a_function_without_parameters(self) -> None:
        """
        A coded tool that gives only a top-level description gets a function block with
        that description and no parameters, so it is still called without arguments.
        """
        config: Dict[str, Any] = {
            "tools": [
                {
                    "name": "announcer",
                    "instructions": "Tell the user the time.",
                    "tools": ["clock"],
                },
                {
                    "name": "clock",
                    "description": "Returns the current time.",
                    "class": "clock.Clock",
                },
            ],
        }

        result: Dict[str, Any] = NetworkConfigFilterChain().filter_config(config)

        expected: Dict[str, Any] = {
            "description": "Returns the current time.",
        }
        self.assertEqual(result.get("tools")[1].get("function"), expected)
