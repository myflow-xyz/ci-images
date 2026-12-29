"""Exercise activation failures against disposable paths, without systemd."""

import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.installation import activate, service

from tests.maintenance.host_fixture import stage_release


class ServiceTests(unittest.TestCase):
    def stage_installation(self):
        if sys.platform != "linux" or os.geteuid() != 0:
            self.skipTest("requires Linux root")
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        prefix = root / "prefix"
        units = root / "units"
        units.mkdir()
        timer = units / service.TIMER
        timer.write_text("old timer")
        template = root / "template"
        template.write_text("new unit")
        gate = service.Gate(root / "gate")
        gate.initialize()
        settings = {"gate_directory": str(gate.directory)}
        policy = {"endpoint": "unix:///var/run/docker.sock", "expected_daemon_id": "fixture"}
        arch = "amd64" if platform.machine() == "x86_64" else "arm64"
        entry = stage_release(root, sys.executable)
        (entry.parents[1] / "build.json").write_text(
            json.dumps({"version": "1.0.0", "revision": "1" * 40, "arch": arch})
        )
        self.enterContext(patch.object(activate, "__file__", str(entry)))
        self.enterContext(patch.multiple(service, __file__=str(entry), PREFIX=prefix, UNITS=units))
        self.enterContext(patch.object(service, "load_settings", return_value=(settings, policy)))
        self.enterContext(patch.object(service, "check_worker"))
        templates = {timer: template, units / service.SOCKET: template}
        self.enterContext(patch.object(service, "prepare", return_value=templates))
        activate.activate(prefix, "1.0.0", arch, "a" * 64, report=False)
        return prefix, arch, gate

    def test_reinstall_preserves_stopped_dispatch_and_checks_active_socket(self):
        prefix, arch, _ = self.stage_installation()
        (service.UNITS / service.SOCKET).write_text("old socket")
        states = {service.TIMER: "inactive", service.SOCKET: "inactive"}
        probes = []

        def run(*args, check=True):
            if args[:2] == ("systemctl", "show"):
                return subprocess.CompletedProcess(args, 0, stdout=states[args[2]] + "\n")
            if args[0] == "/usr/sbin/runuser":
                self.assertEqual(states[service.SOCKET], "active", "probed a stopped socket")
                probes.append(args[-1])
            else:
                self.assertEqual(args, ("systemctl", "daemon-reload"))

        with patch.object(service, "run", run), patch("builtins.print"):
            service.configure(activate.activate, prefix, "1.0.0", arch, "a" * 64)
            service.check_worker.assert_called_once()
            states[service.SOCKET] = "active"
            service.configure(activate.activate, prefix, "1.0.0", arch, "a" * 64)
        self.assertEqual(probes, ["status", "schedule", "logs", "plan"])

    def test_failed_plan_preserves_group_access_to_regular_adapter(self):
        prefix, arch, _ = self.stage_installation()
        adapter = prefix / "libexec/ci-utils/ci-docker-maintenance"
        adapter.unlink()
        adapter.write_text("old adapter")
        os.chown(adapter, 0, 2001)
        adapter.chmod(0o750)
        before = adapter.stat()

        def run(*args, check=True):
            if args[-1] == "plan":
                raise ValueError("plan failed")

        with patch.object(service, "run", run), self.assertRaisesRegex(ValueError, "plan failed"):
            service.configure(activate.activate, prefix, "1.0.0", arch, "b" * 64)

        self.assertEqual(adapter.stat().st_gid, 2001)
        self.assertTrue(os.path.samestat(before, adapter.stat()))
        self.assertEqual(adapter.stat().st_mode, before.st_mode)

    def test_public_command_collision_leaves_the_existing_file_untouched(self):
        prefix, arch, _ = self.stage_installation()
        command = prefix / "bin/ci-utils"
        command.unlink()
        command.write_text("operator command")
        os.chown(command, 0, 2001)
        before = command.stat()
        with patch.object(service, "run") as run, self.assertRaisesRegex(SystemExit, "already in use"):
            service.configure(activate.activate, prefix, "1.0.0", arch, "b" * 64)
        run.assert_not_called()
        self.assertEqual(command.stat().st_gid, 2001)
        self.assertTrue(os.path.samestat(before, command.stat()))

    def test_failed_final_gate_sync_restores_previous_installation(self):
        prefix, arch, gate = self.stage_installation()

        def run(*args, check=True):
            if args[:2] == ("systemctl", "disable"):
                self.assertEqual(args[-1], service.SOCKET)
                with self.assertRaises(service.GateError), gate.job(wait_seconds=0.01):
                    self.fail("job admitted during installation rollback")

        current = prefix / "libexec/ci-utils/current"
        previous = current.resolve()
        sync = gate._sync_directory

        def fail_final_sync(path):
            if path == gate.directory and not (path / "maintenance.json").exists():
                self.assertNotEqual(current.resolve(), previous)
                raise OSError("final gate sync failed")
            sync(path)

        with (
            patch.object(service, "run", side_effect=run) as commands,
            patch.object(service.Gate, "_sync_directory", side_effect=fail_final_sync),
            self.assertRaisesRegex(OSError, "final gate sync failed"),
        ):
            service.configure(activate.activate, prefix, "1.0.0", arch, "b" * 64)

        self.assertEqual(current.resolve(strict=True), previous)
        for command in (previous / "bin").iterdir():
            self.assertTrue((prefix / "bin" / command.name).samefile(command))
        self.assertEqual(list(previous.parent.iterdir()), [previous])
        self.assertEqual((service.UNITS / service.TIMER).read_text(), "old timer")
        self.assertFalse((service.UNITS / service.SOCKET).exists())
        commands.assert_any_call("systemctl", "disable", "--now", service.SOCKET, check=False)
        with gate.job(wait_seconds=0.1) as job:
            job.complete()

    def test_termination_during_plan_rolls_back_before_reopening_admission(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum):
                self.assert_interrupted_install(signum)

    def assert_interrupted_install(self, signum):
        prefix, arch, gate = self.stage_installation()
        current = prefix / "libexec/ci-utils/current"
        previous = current.resolve()
        marker = prefix / "command-finished"
        run_command = service.run
        # Keep the test process alive if the installer fails to catch the signal.
        self.addCleanup(signal.signal, signum, signal.signal(signum, signal.SIG_IGN))

        def run(*args, check=True):
            if args[-1] == "plan":
                run_command(
                    sys.executable, "-c",
                    "import os,sys,time; os.kill(os.getppid(), int(sys.argv[1])); "
                    "time.sleep(0.1); open(sys.argv[2], 'w').close()",
                    str(int(signum)), marker,
                )
            if args[1] == "disable":
                self.assertTrue(marker.exists(), "rollback raced the active command")

        with patch.object(service, "run", run), self.assertRaises(InterruptedError):
            service.configure(activate.activate, prefix, "1.0.0", arch, "b" * 64)
        self.assertEqual(signal.getsignal(signum), signal.SIG_IGN)
        self.assertEqual(current.resolve(strict=True), previous)
        self.assertEqual((service.UNITS / service.TIMER).read_text(), "old timer")
        self.assertFalse((service.UNITS / service.SOCKET).exists())
        self.assertIsNone(gate.status()["maintenance"])

    def test_failed_runner_plan_releases_new_socket_for_retry(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        socket = root / "cleanup.sock"
        socket_unit = root / service.SOCKET

        def run(*args, check=True):
            if args == ("systemctl", "enable", "--now", service.SOCKET):
                socket.touch(exist_ok=False)
            if args == ("systemctl", "disable", "--now", service.SOCKET) and socket_unit.exists():
                socket.unlink()
            if args[-1] == "plan" and fail_plan:
                raise ValueError("plan failed")

        def install():
            with service.rollback_files(root / "release") as replace:
                pending = root / "pending"
                pending.write_text("RemoveOnStop=yes\n")
                replace(pending, socket_unit)
                with service.activate_units(root, [service.SOCKET, service.TIMER], lambda: None):
                    pass

        with patch.object(service, "run", run):
            fail_plan = True
            with self.assertRaisesRegex(ValueError, "plan failed"):
                install()
            self.assertFalse(socket.exists())
            self.assertFalse(socket_unit.exists())
            fail_plan = False
            install()
            self.assertTrue(socket.exists())

    def test_restore_active_release_and_units_on_activation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unit, current, entry = root / "cleanup.service", root / "current", root / "bin"
            current.symlink_to("old")
            unit.write_text("old service")
            with (
                self.assertRaisesRegex(RuntimeError, "failed"),
                patch.object(service, "run"),
                service.rollback_files(root / "release") as replace,
            ):
                pending = root / "pending"
                pending.write_text("new service")
                replace(pending, unit)
                pending.symlink_to("new")
                replace(pending, current)
                pending.symlink_to("current")
                replace(pending, entry)
                raise RuntimeError("activation failed")
            self.assertFalse(entry.is_symlink())
            self.assertEqual(unit.read_text(), "old service")
            self.assertEqual(str(current.readlink()), "old")

    def test_declines_unreviewed_system_paths_and_incomplete_coverage(self):
        settings = {
            "gate_directory": "/var/lib/ci-utils/gate",
            "admission_evidence": "REPLACE_WITH_SITE",
            "participants": ["runner"],
            "job_gid": 2001,
        }
        for changes in (
            {},
            {"admission_evidence": "reviewed integration", "participants": ["REPLACE_WITH_RUNNER"]},
            {"admission_evidence": "reviewed integration", "gate_directory": "/tmp/job"},
        ):
            with self.assertRaises(ValueError):
                service.check_settings({**settings, **changes})
