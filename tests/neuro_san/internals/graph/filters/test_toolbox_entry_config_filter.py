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

from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock
from unittest.mock import patch

from typing_extensions import override

from neuro_san.internals.graph.filters.toolbox_entry_config_filter import ToolboxEntryConfigFilter
from neuro_san.internals.run_context.factory.master_toolbox_factory import MasterToolboxFactory
from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig


class TestToolboxEntryConfigFilter(TestCase):
    """
    Unit tests for ToolboxEntryConfigFilter.
    """

    # A tool in the default toolbox info file
    TOOLBOX_TOOL: str = "get_current_date_time"

    @override
    def setUp(self) -> None:
        """
        Reloads NeuroSanConfig after each test, once the environment the test changed is restored.
        """
        self.addCleanup(NeuroSanConfig.reset_for_testing)

    @staticmethod
    def make_config(searcher_tools: List[Any]) -> Dict[str, Any]:
        """
        Makes an agent network with a front man and one sub-agent.

        :param searcher_tools: The "tools" list of the sub-agent
        :return: The agent network config dictionary
        """
        config: Dict[str, Any] = {
            "tools": [
                {
                    "name": "front_man",
                    "instructions": "Answer the user.",
                    "tools": ["searcher"],
                },
                {
                    "name": "searcher",
                    "description": "Searches.",
                    "instructions": "Search.",
                    "tools": searcher_tools,
                },
            ],
        }
        return config

    @staticmethod
    def filter_config(config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Filters the config with AGENT_TOOLBOX_INFO_FILE unset, so only the default toolbox
        and the config's own "toolbox_info_file" count.

        :param config: The agent network config dictionary
        :return: The filtered config dictionary
        """
        with patch.dict(os.environ):
            os.environ.pop("AGENT_TOOLBOX_INFO_FILE", None)
            NeuroSanConfig.reset_for_testing()
            return ToolboxEntryConfigFilter().filter_config(config)

    def assert_unchanged(self, config: Dict[str, Any]) -> None:
        """
        Asserts that the filter hands back the very config it was given, unchanged.

        :param config: The agent network config dictionary
        """
        expected: Dict[str, Any] = deepcopy(config)
        result: Dict[str, Any] = self.filter_config(config)
        self.assertIs(result, config)
        self.assertEqual(result, expected)

    def test_toolbox_tool_gets_an_entry(self) -> None:
        """
        A toolbox tool that an agent lists by name gets an entry at the end of the
        "tools" list, and the given config is not modified.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])
        basis: Dict[str, Any] = deepcopy(config)

        result: Dict[str, Any] = self.filter_config(config)

        expected_entry: Dict[str, Any] = {
            "name": TestToolboxEntryConfigFilter.TOOLBOX_TOOL,
            "toolbox": TestToolboxEntryConfigFilter.TOOLBOX_TOOL,
        }
        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 3)
        self.assertEqual(tools[0].get("name"), "front_man")
        self.assertEqual(tools[2], expected_entry)
        self.assertEqual(config, basis)

    def test_entry_of_the_network_wins(self) -> None:
        """
        An entry of the network with the name of a toolbox tool keeps its "args",
        and no second entry is added.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])
        entry: Dict[str, Any] = {
            "name": TestToolboxEntryConfigFilter.TOOLBOX_TOOL,
            "toolbox": TestToolboxEntryConfigFilter.TOOLBOX_TOOL,
            "args": {
                "iana_timezone": "Europe/Berlin",
            },
        }
        config.get("tools").append(entry)

        self.assert_unchanged(config)

    def test_entry_renamed_by_name_correction_wins(self) -> None:
        """
        An entry whose name NameCorrectionConfigFilter turns into the listed name
        counts as an entry of the network, so no second entry is added.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])
        entry: Dict[str, Any] = {
            "name": "get/current_date_time",
            "toolbox": TestToolboxEntryConfigFilter.TOOLBOX_TOOL,
        }
        config.get("tools").append(entry)

        self.assert_unchanged(config)

    def test_name_listed_twice_gets_one_entry(self) -> None:
        """
        A toolbox tool that two agents list gets a single entry.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])
        config.get("tools")[0].get("tools").append(TestToolboxEntryConfigFilter.TOOLBOX_TOOL)

        result: Dict[str, Any] = self.filter_config(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 3)
        self.assertEqual(tools[2].get("toolbox"), TestToolboxEntryConfigFilter.TOOLBOX_TOOL)

    def test_unknown_name_is_left_for_the_validators(self) -> None:
        """
        A name that is neither an entry of the network nor a toolbox tool gets no entry.
        """
        config: Dict[str, Any] = self.make_config(["not_a_tool"])

        self.assert_unchanged(config)

    def test_tool_from_the_toolbox_info_file(self) -> None:
        """
        A tool from the network's own "toolbox_info_file" gets an entry too.
        """
        with TemporaryDirectory() as temp_dir:
            toolbox_info_file: str = os.path.join(temp_dir, "toolbox_info.hocon")
            with open(toolbox_info_file, "w", encoding="utf-8") as toolbox_info:
                toolbox_info.write('{ "my_search": { "class": "my_package.my_module.MySearch" } }')
            config: Dict[str, Any] = self.make_config(["my_search"])
            config["toolbox_info_file"] = toolbox_info_file

            result: Dict[str, Any] = self.filter_config(config)

        tools: List[Dict[str, Any]] = result.get("tools")
        self.assertEqual(len(tools), 3)
        self.assertEqual(tools[2].get("toolbox"), "my_search")

    def test_missing_toolbox_info_file_raises(self) -> None:
        """
        A "toolbox_info_file" that does not exist is reported when a listed name
        has to be looked up in the toolbox.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])
        config["toolbox_info_file"] = "/no/such/toolbox_info.hocon"

        with self.assertRaises(FileNotFoundError):
            self.filter_config(config)

    def test_references_do_not_load_the_toolbox(self) -> None:
        """
        External agent and MCP server references get no entry, and the toolbox is not loaded for them.
        """
        mcp_server: Dict[str, Any] = {
            "url": "https://mcp.example.com/mcp",
            "tools": ["search"],
        }
        config: Dict[str, Any] = self.make_config([
            "/math_guy",
            "http://localhost:8080/math_guy",
            "https://mcp.example.com/mcp",
            mcp_server,
        ])

        with patch.object(MasterToolboxFactory, "create_toolbox_factory") as create_toolbox_factory:
            self.assert_unchanged(config)
        create_toolbox_factory.assert_not_called()

    def test_context_type_without_a_toolbox(self) -> None:
        """
        A network whose context type has no toolbox factory gets no entry.
        """
        config: Dict[str, Any] = self.make_config([TestToolboxEntryConfigFilter.TOOLBOX_TOOL])

        with patch.object(MasterToolboxFactory, "create_toolbox_factory", return_value=None):
            self.assert_unchanged(config)

    def test_malformed_tools_are_skipped(self) -> None:
        """
        A "tools" that is not a list and entries that are not dictionaries are left
        for the validators, and get no entry.
        """
        config: Dict[str, Any] = self.make_config(TestToolboxEntryConfigFilter.TOOLBOX_TOOL)
        config.get("tools").append("not_an_entry")
        toolbox_factory: MagicMock = MagicMock()

        with patch.object(MasterToolboxFactory, "create_toolbox_factory", return_value=toolbox_factory):
            self.assert_unchanged(config)
        toolbox_factory.load.assert_not_called()

    def test_config_without_tools(self) -> None:
        """
        A missing config and a config without tools are handed back as they are.
        """
        self.assertIsNone(self.filter_config(None))
        self.assert_unchanged({"tools": []})
        self.assert_unchanged({"llm_config": {}})
