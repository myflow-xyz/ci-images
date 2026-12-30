"""Exercise activation failures against disposable paths, without systemd."""

import json
import os
import platform
import shutil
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
    def stage_installation(self, *, fresh=False):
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
        if not fresh:
            gate.initialize()
            self.enterContext(patch.object(service, "check_worker"))
        settings = {"gate_directory": str(gate.directory), "job_gid": 0}
        policy = {"endpoint": "unix:///var/run/docker.sock", "expected_daemon_id": "fixture"}
        arch = "amd64" if platform.machine() == "x86_64" else "arm64"
        entry = stage_release(root, sys.executable)
        (entry.parents[1] / "build.json").write_text(
            json.dumps({"version": "1.0.0", "revision": "1" * 40, "arch": arch})
        )
        self.enterContext(patch.object(activate, "__file__", str(entry)))
        self.enterContext(patch.multiple(service, PREFIX=prefix, UNITS=units))
        self.enterContext(patch.object(service, "load_settings", return_value=(settings, policy)))
        templates = {timer: template, units / service.SOCKET: template}
        self.enterContext(patch.object(service, "prepare", return_value=templates))
        with patch("builtins.print"):
            activate.activate(prefix, "1.0.0", arch, "a" * 64)
        self.release = (prefix / "libexec/ci-utils/current").resolve()
        self.enterContext(patch.object(service, "__file__", str(self.release / "lib/installation/service.py")))
        return prefix, arch, gate

    def test_reinstall_preserves_stopped_dispatch_and_checks_active_socket(self):
        self.stage_installation()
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
            service.configure()
            service.check_worker.assert_called_once()
            states[service.SOCKET] = "active"
            service.configure()
        self.assertEqual(probes, ["status", "schedule", "logs", "plan"])

    def test_service_only_reuses_the_existing_installation(self):
        prefix, _, _ = self.stage_installation()

        def snapshot():
            return {
                path: (path.lstat().st_ino, path.lstat().st_mtime_ns)
                for path in prefix.rglob("*")
            }

        before = snapshot()
        with patch.object(service, "run"), patch("builtins.print"):
            service.configure("1.0.0")
        self.assertEqual(snapshot(), before)
        self.assertEqual((service.UNITS / service.TIMER).read_text(), "new unit")
        self.assertTrue((service.UNITS / service.SOCKET).exists())

    def test_fresh_install_uses_trusted_settings_and_restores_umask_on_worker_failure(self):
        self.stage_installation(fresh=True)

        def prepare(bundle, settings, gate, staging):
            shutil.copytree(Path(__file__).resolve().parents[2] / "systemd", staging / "units")

        def run(*args):
            service.trusted_path(args[args.index("--config") + 1])
            raise ValueError("worker check failed")

        service.prepare.side_effect = prepare
        self.addCleanup(os.umask, os.umask(0o002))
        with patch.object(service, "run", run), self.assertRaisesRegex(ValueError, "worker check failed"):
            service.configure()
        self.assertEqual(os.umask(0o002), 0o002)

    def test_manual_upgrade_does_not_change_the_scheduled_release(self):
        prefix, arch, _ = self.stage_installation()
        source = Path(__file__).resolve().parents[2]
        units = Path(activate.__file__).parents[2] / "systemd"
        shutil.copytree(source / "systemd", units)
        shutil.copyfile(source / "examples/maintenance" / service.TIMER, units / service.TIMER)
        shutil.copytree(units, self.release / "systemd")
        (service.UNITS / service.TIMER).unlink()

        def command(*args, check=True):
            return subprocess.CompletedProcess(args, 0, stdout="not-found", stderr="")

        def render(bundle, settings, gate, staging):
            return service.render_units(bundle, 2001, staging)

        service.prepare.side_effect = render
        with patch.object(service, "run", command), patch("builtins.print"):
            previous = os.umask(0o002)
            try:
                service.configure()
            finally:
                restored = os.umask(previous)
            self.assertEqual(restored, 0o002)
            # Only the CLI selection changes when a different archive becomes current.
            activate.activate(prefix, "1.0.0", arch, "b" * 64)
        upgraded = (prefix / "libexec/ci-utils/current").resolve()
        self.assertNotEqual(upgraded, self.release)
        workers = ("ci-ops-cleanup@.service", "ci-docker-maintenance-daily.service")
        for name in workers:
            unit = (service.UNITS / name).read_text()
            self.assertIn(str(self.release / "lib/maintenance/operations.py"), unit)
            self.assertIn("SupplementaryGroups=2001", unit)
            self.assertNotIn("REPLACE_WITH", unit)
        with self.assertRaisesRegex(ValueError, "install"):
            service.configure()
        # A separate invocation from the newly installed CLI moves both workers.
        with (
            patch.object(service, "__file__", str(upgraded / "lib/installation/service.py")),
            patch.object(service, "run", command),
            patch("builtins.print"),
        ):
            service.configure()
        for name in workers:
            self.assertIn(str(upgraded / "lib/maintenance/operations.py"), (service.UNITS / name).read_text())

    def test_runner_cannot_install_services(self):
        with patch.object(os, "geteuid", return_value=1001), patch.object(service, "run") as run:
            with self.assertRaisesRegex(ValueError, "administrator"):
                service.configure()
            run.assert_not_called()

    def test_rejects_missing_mismatched_or_incomplete_installation_before_setup(self):
        prefix, _, _ = self.stage_installation()
        current = prefix / "libexec/ci-utils/current"
        command = prefix / "bin/ci-utils"
        with patch.object(service, "run") as run:
            with self.assertRaisesRegex(ValueError, "version"):
                service.configure("2.0.0")
            target = current.readlink()
            current.unlink()
            with self.assertRaisesRegex(ValueError, "install"):
                service.configure()
            current.symlink_to(target)
            command.unlink()
            command.write_text("operator command")
            with self.assertRaisesRegex(ValueError, "ci-utils"):
                service.configure()
            self.assertEqual(command.read_text(), "operator command")
            service.prepare.assert_not_called()
            run.assert_not_called()

    def test_rejects_mismatched_release_digest_before_setup(self):
        self.stage_installation()
        (self.release / "lib/archive.sha256").write_text("b" * 64)
        with self.assertRaisesRegex(ValueError, "digest"):
            service.configure()
        service.prepare.assert_not_called()

    def test_failed_final_gate_sync_restores_previous_installation(self):
        prefix, _, gate = self.stage_installation()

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
                self.assertEqual(current.resolve(), previous)
                raise OSError("final gate sync failed")
            sync(path)

        with (
            patch.object(service, "run", side_effect=run) as commands,
            patch.object(service.Gate, "_sync_directory", side_effect=fail_final_sync),
            self.assertRaisesRegex(OSError, "final gate sync failed"),
        ):
            service.configure()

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
        prefix, _, gate = self.stage_installation()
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
            service.configure()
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
            with service.rollback_files() as replace:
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

    def test_restore_units_on_activation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unit, entry = root / "cleanup.service", root / "cleanup.timer"
            unit.write_text("old service")
            with (
                self.assertRaisesRegex(RuntimeError, "failed"),
                patch.object(service, "run"),
                service.rollback_files() as replace,
            ):
                pending = root / "pending"
                pending.write_text("new service")
                replace(pending, unit)
                pending.symlink_to("new")
                replace(pending, entry)
                raise RuntimeError("activation failed")
            self.assertFalse(entry.is_symlink())
            self.assertEqual(unit.read_text(), "old service")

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
