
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

from neuro_san.service.http.handlers.base_request_handler import BaseRequestHandler


class ProbeRequestHandler(BaseRequestHandler):
    """
    The smallest endpoint that answers like a real agent API route, for tests
    of what the shared base does to a request before the route sees it.

    Answering "reached" rather than nothing is what makes it useful: a test can
    tell a request the base let through from one it turned away, without
    reading the base's own state. The answer says no more than that, and in
    particular repeats nothing the caller sent. It also fails on demand, so a
    test can see what a browser is told when the endpoint raises.
    """

    REACHED: str = "reached"

    FAIL_MODE: str = "fail"

    async def get(self, mode: str) -> None:
        """
        Answer a GET, or fail when the path asks for a failure.

        :param mode: The last part of the path, "fail" to raise.
        :raises RuntimeError: When the path asks for a failure.
        """
        if mode == ProbeRequestHandler.FAIL_MODE:
            raise RuntimeError("the endpoint failed")
        self.write({"status": ProbeRequestHandler.REACHED})
        self.do_finish()

    async def post(self, _mode: str) -> None:
        """
        Answer a POST, saying the endpoint itself ran.

        :param _mode: The last part of the path, which the route matches on and
                      this endpoint has no use for.
        """
        self.write({"status": ProbeRequestHandler.REACHED})
        self.do_finish()
