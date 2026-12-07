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
from typing import Set

from copy import deepcopy

from typing_extensions import override

from leaf_common.config.config_filter import ConfigFilter

from neuro_san.internals.graph.filters.name_correction_config_filter import NameCorrectionConfigFilter
from neuro_san.internals.interfaces.context_type_toolbox_factory import ContextTypeToolboxFactory
from neuro_san.internals.run_context.factory.master_toolbox_factory import MasterToolboxFactory
from neuro_san.internals.validation.network.abstract_network_validator import AbstractNetworkValidator


class ToolboxEntryConfigFilter(ConfigFilter):
    """
    ConfigFilter implementation that lets an agent list a toolbox tool by name in its "tools".
    For each such name that no entry of the network has, it adds the entry
    { "name": <name>, "toolbox": <name> } at the end of the network's "tools" list.

    An entry of the network wins over a toolbox tool of the same name, so an entry that
    sets "args" keeps them. External agent and MCP server references are left alone.
    A name that is neither an entry nor a toolbox tool is left for the validators to report.

    The toolbox is the one the agent network uses at run time: the network's
    "toolbox_info_file", or else the AGENT_TOOLBOX_INFO_FILE environment variable, on top of
    the default toolbox. It is loaded only when some listed name has no entry.
    """

    @override
    def filter_config(self, basis_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Adds a toolbox entry for each toolbox tool that an agent lists by name and that no entry of the network has.

        :param basis_config: The agent network config dictionary. It is never modified.
        :return: basis_config itself when no entry is added, otherwise a copy of it with
                the new entries at the end of its "tools" list
        :raises FileNotFoundError: When the toolbox info file cannot be found
        :raises TypeError: When "toolbox_info_file" is not a string
        """
        if basis_config is None:
            return basis_config

        tools: Any = basis_config.get("tools")
        if not isinstance(tools, list):
            # Nothing to do. Exit early.
            return basis_config

        unlisted_names: List[str] = self.find_unlisted_names(tools)
        if len(unlisted_names) == 0:
            # Every listed name has an entry, or there are no tools,
            # so there is no need to load the toolbox.
            return basis_config

        toolbox_factory: ContextTypeToolboxFactory = MasterToolboxFactory.create_toolbox_factory(basis_config)
        if toolbox_factory is None:
            # This context type has no toolbox.
            return basis_config
        toolbox_factory.load()

        # Make an entry for each name that is a tool in the toolbox.
        new_entries: List[Dict[str, Any]] = []
        name: str = None
        for name in unlisted_names:
            tool_info: Dict[str, Any] = toolbox_factory.get_tool_info(name)
            if tool_info is None:
                continue
            new_entry: Dict[str, Any] = {
                "name": name,
                "toolbox": name,
            }
            new_entries.append(new_entry)

        if len(new_entries) == 0:
            return basis_config

        # The new entries go at the end, so the front man stays first.
        result_config: Dict[str, Any] = deepcopy(basis_config)
        result_tools: List[Any] = result_config.get("tools")
        result_tools.extend(new_entries)
        return result_config

    @staticmethod
    def find_unlisted_names(tools: List[Any]) -> List[str]:
        """
        Finds the plain names that agents list in their "tools" but that no entry of the network has.

        :param tools: The "tools" list of the agent network
        :return: The names, each once, in the order they are first listed. External agent and
                MCP server references are not included, nor are names that an entry gets from
                NameCorrectionConfigFilter.
        """
        name_correction: NameCorrectionConfigFilter = NameCorrectionConfigFilter()

        # Collect the names of the network's own entries.
        entry_names: Set[str] = set()
        tool: Any = None
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            entry_name: Any = tool.get("name")
            if isinstance(entry_name, str):
                entry_names.add(entry_name)
                # NameCorrectionConfigFilter runs later and renames "a/b" to "a_b",
                # so an agent that lists "a_b" already has this entry.
                corrected_name: str = name_correction.validate_name(entry_name)
                entry_names.add(corrected_name)

        # Collect the names each agent lists that are not among them.
        unlisted_names: List[str] = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            agent_tools: Any = tool.get("tools")
            if not isinstance(agent_tools, list):
                # ToolsShapeValidator reports a "tools" that is not a list.
                continue

            # Keep each plain name this agent lists that has no entry yet.
            agent_tool: Any = None
            for agent_tool in agent_tools:
                if not isinstance(agent_tool, str):
                    # A dictionary is an MCP server reference.
                    continue
                is_reference: bool = AbstractNetworkValidator.is_url_or_path(agent_tool)
                if is_reference:
                    # An external agent or MCP server reference.
                    continue
                if agent_tool in entry_names:
                    continue
                if agent_tool in unlisted_names:
                    # Each name is kept once.
                    continue
                unlisted_names.append(agent_tool)

        return unlisted_names
