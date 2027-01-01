"""Verify automatic runner service setup against temporary unit files."""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.installation import service


@unittest.skipUnless(os.geteuid() == 0 and os.uname().sysname == "Linux", "requires Linux root")
class RunnerSetupTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.directory = self.root / "workspace/mfxyz"
        self.directory.mkdir(parents=True)
        self.name = "actions.runner.myflow.host-1.service"
        (self.directory / ".service").write_text(self.name + "\n")
        self.hooks = self.root / "libexec/ci-utils"
        self.hooks.mkdir(parents=True)
        self.bundle = self.root / "release"
        library = self.bundle / "lib/maintenance"
        library.mkdir(parents=True)
        shutil.copyfile(service.ci_docker_hooks.__file__, library / "ci_docker_hooks.py")
        (self.root / "units").mkdir()
        (self.root / "state").mkdir()
        self.dropin = self.root / "units" / (self.name + ".d") / "ci-utils.conf"
        self.start = self.hooks / "runner-start.sh"
        self.done = self.hooks / "runner-complete.sh"
        self.enterContext(
            patch.multiple(
                service, PREFIX=self.root, STATE=self.root / "state", UNITS=self.root / "units"
            )
        )
        self.variables = ""
        self.extra = ""
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch("subprocess.run", side_effect=self.show))

    def show(self, command, **kwargs):
        output = (
            f"Id={self.name}\nUser=ci-runner\nWorkingDirectory={self.directory}\n"
            f"ActiveState=active\nEnvironment={self.variables}\nEnvironmentFiles=\n"
            f"InvocationID={'1' * 32}\n"
        )
        return subprocess.CompletedProcess(command, 0, stdout=output + self.extra)

    def install(self, fail=False):
        with service.rollback_files() as replace:
            service.install_runner_hooks(self.bundle, 2001, replace, self.directory.parent)
            if fail:
                raise RuntimeError("failed reload")

    def test_automatic_install_repeat_and_rollback(self):
        with self.assertRaisesRegex(RuntimeError, "failed reload"):
            self.install(fail=True)
        for path in self.start, self.done, self.dropin:
            self.assertFalse(path.exists())
        self.install()
        before = self.dropin.read_text()
        self.assertIn(f"ACTIONS_RUNNER_HOOK_JOB_STARTED={self.start}", before)
        self.assertIn(f"ACTIONS_RUNNER_HOOK_JOB_COMPLETED={self.done}", before)
        self.assertTrue(os.access(self.start, os.X_OK) and os.access(self.done, os.X_OK))
        self.install()
        self.assertEqual(before, self.dropin.read_text())

    def test_existing_hooks_are_never_replaced(self):
        self.variables = "ACTIONS_RUNNER_HOOK_JOB_STARTED=/custom/start"
        self.install()
        self.assertFalse(self.dropin.exists())

    def test_runner_env_completion_hook_prevents_partial_install(self):
        env = self.directory / ".env"
        original = "LANG=C\nACTIONS_RUNNER_HOOK_JOB_COMPLETED=/custom/complete\n"
        env.write_text(original)
        self.install()
        self.assertFalse(self.dropin.exists())
        self.assertFalse(self.start.exists())
        self.assertEqual(env.read_text(), original)

    def test_runner_env_can_override_managed_systemd_hooks(self):
        self.variables = f"ACTIONS_RUNNER_HOOK_JOB_STARTED={self.start} ACTIONS_RUNNER_HOOK_JOB_COMPLETED={self.done}"
        env = self.directory / ".env"
        env.write_text(f"LANG=C\nACTIONS_RUNNER_HOOK_JOB_STARTED={self.start}\n")
        self.assertEqual(service.ci_docker_hooks.services(self.directory.parent, self.hooks),
                         {self.name: "1" * 32})
        for override in ("ACTIONS_RUNNER_HOOK_JOB_STARTED=", "ACTIONS_RUNNER_HOOK_JOB_COMPLETED=/custom/done"):
            with self.subTest(override=override):
                env.write_text(override + "\n")
                self.assertFalse(service.ci_docker_hooks.services(self.directory.parent, self.hooks))

    def test_only_active_services_with_both_managed_hooks_qualify(self):
        def discover():
            return service.ci_docker_hooks.services(self.directory.parent, self.hooks)

        self.assertFalse(discover())
        self.variables = f"ACTIONS_RUNNER_HOOK_JOB_STARTED={self.start}"
        self.assertFalse(discover())
        self.variables += f" ACTIONS_RUNNER_HOOK_JOB_COMPLETED={self.done}"
        self.assertEqual(discover(), {self.name: "1" * 32})
        self.extra = "\nId=actions.runner.unmanaged.service\n"
        self.assertFalse(discover())

    def test_empty_systemd_properties_can_be_omitted(self):
        self.variables = f"ACTIONS_RUNNER_HOOK_JOB_STARTED={self.start} ACTIONS_RUNNER_HOOK_JOB_COMPLETED={self.done}"
        unit = self.show([])
        unit.stdout = unit.stdout.replace("EnvironmentFiles=\n", "")
        with patch("subprocess.run", return_value=unit):
            result = service.ci_docker_hooks.services(self.directory.parent, self.hooks)
        self.assertEqual(result, {self.name: "1" * 32})

    def test_untrusted_service_name_and_unmanaged_override(self):
        (self.directory / ".service").write_text("../bad.service")
        self.install()
        self.assertFalse(self.start.exists())
        (self.directory / ".service").write_text(self.name)
        self.dropin.parent.mkdir(exist_ok=True)
        self.dropin.write_text("[Service]\n# manual\n")
        self.install()
        self.assertIn("# manual", self.dropin.read_text())
