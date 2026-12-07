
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

import contextlib
import io
import os
import tempfile
import unittest

from typing import List
from typing import Tuple
from unittest.mock import patch

from neuro_san.client.hocon_validator_cli import HoconValidatorCli
from neuro_san.internals.utils.neuro_san_config import NeuroSanConfig


# pylint: disable=too-many-public-methods
class TestHoconValidatorCli(unittest.TestCase):
    """
    Unit tests for the HoconValidatorCli class.
    """

    # Reused by the two strict/non-strict lint tests
    UNUSED_COMMONDEF_HOCON: str = """
    {
        commondefs: {
            replacement_strings: {
                unused_key: "never referenced"
            }
        }
        tools: [
            {
                name: "test_agent"
                instructions: "Test instructions"
                tools: []
            }
        ]
    }
    """

    def setUp(self):
        """
        Resolve paths relative to this test file so the registry directory
        can be passed to the CLI without depending on the caller's cwd.
        """
        # Reloads NeuroSanConfig after each test, once the environment the test changed is restored.
        self.addCleanup(NeuroSanConfig.reset_for_testing)
        self.test_dir = os.path.dirname(os.path.abspath(__file__))
        # tests/neuro_san/client -> tests/neuro_san -> tests -> project_root
        self.project_root = os.path.dirname(os.path.dirname(os.path.dirname(self.test_dir)))
        self.neuro_san_dir = os.path.join(self.project_root, "neuro_san")
        self.registries_dir = os.path.join(self.neuro_san_dir, "registries")

    def _run_cli(self, args: List[str]) -> Tuple[int, str]:
        """
        Run the CLI with the given args and capture stdout.

        :param args: Argv tail (everything after the program name)
        :return: (exit_code, captured_stdout)
        """
        stdout: io.StringIO = io.StringIO()
        with patch("sys.argv", ["hocon_validator_cli"] + args):
            with contextlib.redirect_stdout(stdout):
                cli: HoconValidatorCli = HoconValidatorCli()
                exit_code: int = cli.main()
        return exit_code, stdout.getvalue()

    def _run_cli_on_hocon(
        self, hocon_content: str, extra_args: List[str] = None, registry_dir: str = None
    ) -> Tuple[int, str]:
        """
        Write hocon_content to a temp file, run the CLI against it with
        --registry-dir set plus any extra args, and clean up the temp file afterwards.

        :param hocon_content: Raw HOCON source to validate
        :param extra_args: Additional CLI args appended after --registry-dir
        :param registry_dir: Value for --registry-dir; None uses the project root
        :return: (exit_code, captured_stdout)
        """
        if registry_dir is None:
            registry_dir = self.project_root
        with tempfile.NamedTemporaryFile(mode="w", suffix=".hocon", delete=False) as hocon_handle:
            hocon_handle.write(hocon_content)
            temp_path: str = hocon_handle.name
        try:
            args: List[str] = [temp_path, "--registry-dir", registry_dir]
            if extra_args:
                args.extend(extra_args)
            return self._run_cli(args)
        finally:
            os.unlink(temp_path)

    def test_valid_hocon_returns_zero(self):
        """A valid HOCON file returns exit code 0."""
        hocon_file: str = os.path.join(self.registries_dir, "hello_world.hocon")
        exit_code, _ = self._run_cli([hocon_file])
        self.assertEqual(exit_code, 0)

    def test_file_not_found_returns_two(self):
        """A non-existent file returns exit code 2."""
        exit_code, _ = self._run_cli(["/nonexistent/file.hocon"])
        self.assertEqual(exit_code, 2)

    def test_missing_agent_returns_one(self):
        """A HOCON with a missing agent reference returns exit code 1."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["nonexistent_tool"]
                }
            ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 1)

    def test_toolbox_tool_listed_by_name_returns_zero(self) -> None:
        """A HOCON whose agent lists a toolbox tool by name, with no entry for it, returns exit code 0."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["get_current_date_time"]
                }
            ]
        }
        """
        # Only the default toolbox, which has get_current_date_time, counts here.
        with patch.dict(os.environ):
            os.environ.pop("AGENT_TOOLBOX_INFO_FILE", None)
            NeuroSanConfig.reset_for_testing()
            exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 0)

    def test_missing_toolbox_info_file_returns_two(self) -> None:
        """A HOCON that lists a toolbox tool by name and names a toolbox info file that does not exist returns 2."""
        hocon_content: str = """
        {
            toolbox_info_file: "/no/such/toolbox_info.hocon"
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["get_current_date_time"]
                }
            ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 2)

    def test_toolbox_info_file_that_is_a_directory_returns_two(self) -> None:
        """A HOCON that lists a toolbox tool by name and names a directory as its toolbox info file returns 2."""
        hocon_content: str = """
        {
            toolbox_info_file: "TOOLBOX_DIR"
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["get_current_date_time"]
                }
            ]
        }
        """
        with tempfile.TemporaryDirectory() as toolbox_dir:
            exit_code, _ = self._run_cli_on_hocon(hocon_content.replace("TOOLBOX_DIR", toolbox_dir))
        self.assertEqual(exit_code, 2)

    def test_non_string_toolbox_info_file_returns_two(self) -> None:
        """A HOCON that lists a toolbox tool by name and gives a toolbox_info_file that is not a string returns 2."""
        hocon_content: str = """
        {
            toolbox_info_file: 123
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["get_current_date_time"]
                }
            ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 2)

    def test_unreachable_agent_returns_one(self):
        """A HOCON with an unreachable agent returns exit code 1."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "main_agent"
                    instructions: "Main agent"
                    tools: []
                },
                {
                    name: "orphan_agent"
                    instructions: "This agent is never referenced"
                    tools: []
                }
            ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 1)

    def test_duplicate_agent_name_returns_two(self):
        """A HOCON with two agents sharing a name is a structural failure (exit 2)."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "helper"
                    instructions: "First helper"
                    tools: []
                },
                {
                    name: "helper"
                    instructions: "Second helper"
                    tools: []
                }
            ]
        }
        """
        # Duplicate names go to stderr; collect it alongside stdout
        stderr: io.StringIO = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 2)
        self.assertIn("duplicate entry", stderr.getvalue())

    def test_missing_registry_dir_returns_two(self):
        """A --registry-dir that does not exist is reported on stderr with exit code 2."""
        hocon_file: str = os.path.join(self.registries_dir, "hello_world.hocon")
        with tempfile.TemporaryDirectory() as parent_dir:
            missing_dir: str = os.path.join(parent_dir, "no_such_dir")
            stderr: io.StringIO = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                exit_code, _ = self._run_cli([hocon_file, "--registry-dir", missing_dir])
        self.assertEqual(exit_code, 2)
        self.assertIn("Registry directory does not exist", stderr.getvalue())

    def test_include_resolves_against_registry_dir(self):
        """An include statement resolves relative to --registry-dir, not the HOCON file's location."""
        hocon_content: str = """
        {
            include "registries/shared_commondefs.hocon"
            tools: [
                {
                    name: "front_man"
                    instructions: "You are a {role}."
                    tools: []
                }
            ]
        }
        """
        shared_content: str = """
        commondefs { replacement_strings { role: "assistant" } }
        """
        with tempfile.TemporaryDirectory() as registry_dir:
            os.makedirs(os.path.join(registry_dir, "registries"))
            shared_path: str = os.path.join(registry_dir, "registries", "shared_commondefs.hocon")
            with open(shared_path, "w", encoding="utf-8") as shared_handle:
                shared_handle.write(shared_content)
            exit_code, output = self._run_cli_on_hocon(hocon_content, registry_dir=registry_dir)

        # With the include resolved, {role} is substituted and nothing is flagged
        self.assertEqual(exit_code, 0)
        self.assertNotIn("lint warning", output)

        # Control: a registry dir without the included file leaves {role} unresolved
        with tempfile.TemporaryDirectory() as empty_dir:
            _, output_without_include = self._run_cli_on_hocon(hocon_content, registry_dir=empty_dir)
        self.assertIn("{role}", output_without_include)

    def test_external_agents_flag(self):
        """--external-agents allows references to external agents."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: ["/external_agent"]
                }
            ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content, ["--external-agents", "/external_agent"])
        self.assertEqual(exit_code, 0)

    def test_verbose_flag(self):
        """--verbose prints a network summary without errors."""
        hocon_file: str = os.path.join(self.registries_dir, "hello_world.hocon")
        exit_code, output = self._run_cli([hocon_file, "--verbose"])
        self.assertEqual(exit_code, 0)
        self.assertIn("Agent Network Summary", output)

    def test_lint_warning_does_not_fail_by_default(self):
        """An unused commondef is reported but does not fail without --strict."""
        exit_code, output = self._run_cli_on_hocon(self.UNUSED_COMMONDEF_HOCON)
        self.assertEqual(exit_code, 0)
        self.assertIn("lint warning", output)
        self.assertIn("unused_key", output)
        self.assertIn("use --strict", output)

    def test_lint_warning_fails_with_strict_flag(self):
        """An unused commondef fails validation with --strict."""
        exit_code, output = self._run_cli_on_hocon(self.UNUSED_COMMONDEF_HOCON, ["--strict"])
        self.assertEqual(exit_code, 1)
        self.assertIn("unused_key", output)

    def test_unresolved_placeholder_is_advisory_only(self):
        """A {word} placeholder is reported but never fails, even with --strict, and never suggests --strict."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "test_agent"
                    instructions: "Perform the {operation} operation."
                    tools: []
                }
            ]
        }
        """
        exit_code, output = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 0)
        self.assertIn("{operation}", output)
        self.assertNotIn("use --strict", output)

        exit_code_strict, output_strict = self._run_cli_on_hocon(hocon_content, ["--strict"])
        self.assertEqual(exit_code_strict, 0)
        self.assertIn("{operation}", output_strict)
        self.assertNotIn("use --strict", output_strict)

    def test_clean_hocon_has_no_lint_warnings(self):
        """A self-contained network with commondefs fully used produces zero warnings."""
        hocon_content: str = """
        {
            commondefs: {
                replacement_strings: {
                    role: "assistant"
                }
            }
            tools: [
                {
                    name: "front_man"
                    instructions: "You are a {role}."
                    tools: ["worker"]
                },
                {
                    name: "worker"
                    instructions: "Supporting {role} for front_man."
                }
            ]
        }
        """
        exit_code, output = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 0)
        self.assertNotIn("lint warning", output)

    def test_string_tool_refs_pass_validation(self):
        """A network with string tool references in replacement_values validates cleanly."""
        hocon_content: str = """
        {
            commondefs: {
                replacement_values: {
                    front_def: {
                        name: "front_man"
                        instructions: "Hi."
                        tools: []
                    }
                }
            }
            tools: [ "front_def" ]
        }
        """
        exit_code, _ = self._run_cli_on_hocon(hocon_content)
        self.assertEqual(exit_code, 0)

    def test_default_registry_dir_uses_first_manifest_entry(self):
        """The default registry dir comes from the first entry of an os.pathsep-separated manifest list."""
        first_manifest: str = os.path.join(os.sep, "base", "registries", "manifest.hocon")
        second_manifest: str = os.path.join(os.sep, "other", "registries", "overlay.hocon")
        manifest_list: str = os.pathsep.join([first_manifest, second_manifest])
        with patch.dict(os.environ, {"AGENT_MANIFEST_FILE": manifest_list}):
            registry_dir: str = HoconValidatorCli.get_default_registry_dir()
        self.assertEqual(registry_dir, os.path.abspath(os.path.join(os.sep, "base")))

    def test_default_registry_dir_skips_empty_entries(self):
        """Empty entries in the manifest list are skipped when choosing the default registry dir."""
        manifest: str = os.path.join(os.sep, "base", "registries", "manifest.hocon")
        manifest_list: str = os.pathsep + manifest
        with patch.dict(os.environ, {"AGENT_MANIFEST_FILE": manifest_list}):
            registry_dir: str = HoconValidatorCli.get_default_registry_dir()
        self.assertEqual(registry_dir, os.path.abspath(os.path.join(os.sep, "base")))

    def test_default_registry_dir_without_manifest_is_cwd(self):
        """The default registry dir is the current directory when AGENT_MANIFEST_FILE is unset or empty."""
        with patch.dict(os.environ, {"AGENT_MANIFEST_FILE": ""}):
            self.assertEqual(HoconValidatorCli.get_default_registry_dir(), os.getcwd())
        with patch.dict(os.environ):
            os.environ.pop("AGENT_MANIFEST_FILE", None)
            NeuroSanConfig.reset_for_testing()
            self.assertEqual(HoconValidatorCli.get_default_registry_dir(), os.getcwd())

    def test_manifest_list_in_env_validates_without_registry_dir(self):
        """A multi-entry AGENT_MANIFEST_FILE lets the CLI run with no explicit --registry-dir."""
        hocon_content: str = """
        {
            tools: [
                {
                    name: "test_agent"
                    instructions: "Test instructions"
                    tools: []
                }
            ]
        }
        """
        with tempfile.TemporaryDirectory() as base_dir:
            registries_dir: str = os.path.join(base_dir, "registries")
            os.makedirs(registries_dir)
            manifest_files: List[str] = []
            manifest_name: str = None
            # Create two manifest files that the env variable lists together
            for manifest_name in ("manifest.hocon", "overlay.hocon"):
                manifest_path: str = os.path.join(registries_dir, manifest_name)
                with open(manifest_path, "w", encoding="utf-8") as manifest_file:
                    manifest_file.write("{}")
                manifest_files.append(manifest_path)
            hocon_path: str = os.path.join(registries_dir, "test_agent.hocon")
            with open(hocon_path, "w", encoding="utf-8") as hocon_file:
                hocon_file.write(hocon_content)

            manifest_list: str = os.pathsep.join(manifest_files)
            with patch.dict(os.environ, {"AGENT_MANIFEST_FILE": manifest_list}):
                exit_code, output = self._run_cli([hocon_path])
        self.assertEqual(exit_code, 0)
        self.assertIn("Validation passed", output)


if __name__ == "__main__":
    unittest.main()
