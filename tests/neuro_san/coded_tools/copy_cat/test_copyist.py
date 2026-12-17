
# Copyright © 2026 Cognizant Technology Solutions Corp, www.cognizant.com.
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
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

from neuro_san import REGISTRIES_DIR
from neuro_san.coded_tools.copy_cat.copyist import Copyist
from neuro_san.internals.graph.persistence.agent_network_restorer import AgentNetworkRestorer
from neuro_san.internals.reservations.reservation_util import ReservationUtil


class TestCopyist(IsolatedAsyncioTestCase):
    """
    Tests that Copyist rejects agent names that point outside of the registries directory.
    """

    async def test_rejected_agent_name_returns_message(self) -> None:
        """
        A ValueError from get_file_in_basis() gives a message,
        and no file is read and no reservation is made.
        The ValueError is simulated, so this test does not depend on the leaf-common version.
        """
        restore: MagicMock = MagicMock()
        wait_for_one: AsyncMock = AsyncMock()
        with (
            patch.object(REGISTRIES_DIR, "get_file_in_basis", side_effect=ValueError("not under basis")),
            patch.object(AgentNetworkRestorer, "restore", new=restore),
            patch.object(ReservationUtil, "wait_for_one", new=wait_for_one),
            self.assertLogs("Copyist", level="ERROR") as logs,
        ):
            result: str = await Copyist().async_invoke({"agent_name": "../outside"}, {})

        self.assertEqual(result, "Agent ../outside.hocon is not in the registries directory.")
        self.assertEqual(restore.call_count, 0)
        # The log names the class and the bad file, but gives no reason or exception text.
        log_text: str = "\n".join(logs.output)
        self.assertIn("Copyist", log_text)
        self.assertIn("../outside.hocon", log_text)
        self.assertNotIn("not under basis", log_text)
        self.assertNotIn("registries directory", log_text)
        self.assertEqual(wait_for_one.await_count, 0)

    async def test_agent_name_outside_registries_is_rejected(self) -> None:
        """
        An agent name that points outside of the registries directory gives a message,
        and no file is read and no reservation is made.
        """
        bad_names: List[str] = ["../../etc/passwd", "/tmp/evil", "basic/../../outside"]

        # Each bad name must be rejected before a restore or a reservation.
        bad_name: str
        for bad_name in bad_names:
            with self.subTest(bad_name=bad_name):
                restore: MagicMock = MagicMock()
                wait_for_one: AsyncMock = AsyncMock()
                with (
                    patch.object(AgentNetworkRestorer, "restore", new=restore),
                    patch.object(ReservationUtil, "wait_for_one", new=wait_for_one),
                    self.assertLogs("Copyist", level="ERROR"),
                ):
                    result: str = await Copyist().async_invoke({"agent_name": bad_name}, {})

                self.assertIn("is not in the registries directory", result)
                self.assertEqual(restore.call_count, 0)
                self.assertEqual(wait_for_one.await_count, 0)
