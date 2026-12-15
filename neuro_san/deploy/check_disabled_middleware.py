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

import logging
import sys
import tempfile
from importlib.util import find_spec
from typing import Any

from langchain.agents.middleware import FilesystemFileSearchMiddleware
from langchain.agents.middleware import PIIMiddleware
from langchain.agents.middleware import ShellToolMiddleware


class CheckDisabledMiddleware:
    """
    Build-time check, run by the Dockerfiles, that the disabled LangChain middleware refuses construction.

    The imports also check that the middleware packages still load, along with middleware that is still
    allowed. langchain_anthropic is optional in neuro-san, so its middleware is checked only when it is
    installed. See neuro_san/deploy/disabled_shell_tool.py, neuro_san/deploy/disabled_file_search.py and
    neuro_san/deploy/disabled_anthropic_filesystem_tools.py.
    """

    @staticmethod
    def main() -> None:
        """
        Exits non-zero, failing the image build, when any disabled middleware can still be constructed.

        Only the stubs' RuntimeError counts as refused. Any other error, such as a TypeError because LangChain
        changed a constructor's arguments, propagates and also fails the build.
        """
        logging.basicConfig(level=logging.INFO)
        logger: logging.Logger = logging.getLogger(CheckDisabledMiddleware.__name__)

        # A real, empty directory, so that a stub that did not take effect has nothing to harm.
        root_path: str = tempfile.mkdtemp(prefix="check_disabled_middleware.")
        constructor_args: dict[type, dict[str, Any]] = {
            ShellToolMiddleware: {"workspace_root": root_path},
            FilesystemFileSearchMiddleware: {"root_path": root_path},
        }
        if find_spec("langchain_anthropic") is not None:
            constructor_args.update(CheckDisabledMiddleware.anthropic_constructor_args(root_path))
        else:
            logger.info("langchain_anthropic is not installed, so its middleware needs no check")

        still_enabled: list[str] = []
        for middleware_class, kwargs in constructor_args.items():
            try:
                middleware_class(**kwargs)
                still_enabled.append(middleware_class.__name__)
            except RuntimeError:
                logger.info("%s refuses construction", middleware_class.__name__)

        if still_enabled:
            logger.error("Middleware that should be disabled can still be constructed: %s", still_enabled)
            sys.exit(1)

        # Construct middleware that must stay available, which also keeps its import in use.
        PIIMiddleware("email")
        logger.info("%s remains available", PIIMiddleware.__name__)

    @staticmethod
    def anthropic_constructor_args(root_path: str) -> dict[type, dict[str, Any]]:
        """
        Checks that the still-allowed langchain_anthropic middleware is available and returns the disabled
        langchain_anthropic middleware classes, each with the arguments to try constructing it with.

        :param root_path: An empty directory to hand to the middleware as its root
        :return: A dictionary of disabled middleware class to constructor keyword arguments
        """
        # Imported here rather than at the top because langchain_anthropic is an optional dependency
        # that the neuro-san image does not install by default.
        # pylint: disable=import-outside-toplevel
        from langchain_anthropic.middleware import ClaudeBashToolMiddleware
        from langchain_anthropic.middleware import FilesystemClaudeMemoryMiddleware
        from langchain_anthropic.middleware import FilesystemClaudeTextEditorMiddleware
        from langchain_anthropic.middleware import StateClaudeTextEditorMiddleware

        StateClaudeTextEditorMiddleware()
        logging.getLogger(CheckDisabledMiddleware.__name__).info(
            "%s remains available", StateClaudeTextEditorMiddleware.__name__
        )
        return {
            ClaudeBashToolMiddleware: {"workspace_root": root_path},
            FilesystemClaudeTextEditorMiddleware: {"root_path": root_path},
            FilesystemClaudeMemoryMiddleware: {"root_path": root_path},
        }


if __name__ == "__main__":
    CheckDisabledMiddleware.main()
