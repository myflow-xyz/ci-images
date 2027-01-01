"""Exercise activation failures against disposable paths, without systemd."""

import configparser
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lib.installation import activate, service
from lib.maintenance.engine import Engine, Failure

from tests.maintenance.host_fixture import stage_release


class ServiceSettingsTests(unittest.TestCase):
    def setUp(self):
        if sys.platform != "linux" or os.geteuid() != 0:
            self.skipTest("requires Linux root")
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.host = root / "etc/ci-utils/host.json"
        self.policy = self.host.with_name("cleanup.json")
        self.state = root / "state"
        self.host.parent.parent.mkdir()
        self.os_release = root / "etc/os-release"
        self.os_release.write_text("ID=debian\n")
        bundle = root / "libexec/ci-utils/releases/current"
        examples = bundle / "examples/maintenance"
        shutil.copytree(Path(__file__).resolve().parents[2] / "examples/maintenance", examples)
        template = examples / "host.json"
        settings = json.loads(template.read_text())
        settings.update(policy_path=str(self.policy), gate_directory=str(self.state / "gate"))
        template.write_text(json.dumps(settings))
        self.enterContext(
            patch.multiple(
                service, PREFIX=root, UNITS=root, SETTINGS=str(self.host),
                STATE=self.state, OS_RELEASE=self.os_release,
            )
        )
        release = (bundle, "1.0.0", "arm64", "a" * 64)
        self.enterContext(patch.object(service, "installed_release", return_value=release))
        self.install_units = self.enterContext(patch.object(service, "install_units", wraps=service.install_units))
        self.run = self.enterContext(patch.object(service, "run"))
        self.run.return_value.returncode = 1
        self.enterContext(patch("builtins.print"))

    def ready_host(self, *, uid=1001, gid=1001):
        self.run.return_value.returncode = 0
        self.enterContext(patch.object(os, "access", return_value=True))
        self.binary = self.state.parent / "docker"
        self.binary.touch(mode=0o755)
        self.enterContext(patch.dict(service.ENV, PATH=str(self.binary.parent)))
        account = SimpleNamespace(pw_uid=uid, pw_gid=gid)
        self.enterContext(patch.object(service.pwd, "getpwnam", return_value=account))
        self.enterContext(patch.object(os, "getgrouplist", return_value=[gid, 2001, 999]))
        names = {2001: "mfci", 999: "docker"}
        if gid == 1001:
            names[gid] = "ci-runner"
        self.enterContext(patch.object(
            service.grp, "getgrgid", side_effect=lambda number: SimpleNamespace(gr_name=names[number])
        ))
        path = self.state.parent / "docker.sock"
        self.enterContext(socket.socket(socket.AF_UNIX)).bind(str(path))
        self.enterContext(patch.object(service, "DOCKER_SOCKET", path))
        info = {
            "ID": "fixture-id",
            "DockerRootDir": str(self.state),
            "Driver": "overlay2",
            "DriverStatus": [],
        }
        return self.enterContext(patch.object(Engine, "preflight", return_value=info))

    def test_unsupported_host_is_rejected_before_writing(self):
        self.os_release.write_text("ID=other\nID_LIKE=debian\n")
        with self.assertRaisesRegex(SystemExit, "requires Debian"):
            service.install(None)
        self.assertFalse(self.host.parent.exists())
        self.assertFalse(self.state.exists())
        self.run.assert_not_called()

    def snapshot(self, path):
        metadata = path.stat()
        return metadata.st_ino, metadata.st_mode, metadata.st_mtime_ns, path.read_bytes()

    def test_first_install_needs_no_wrapper_configuration_and_is_repeatable(self):
        self.ready_host()
        with patch.object(service, "render_units"), patch.object(service, "check_worker") as worker:
            service.install(None)
            worker.assert_called_once()
            self.install_units.assert_called_once()
            before = [self.snapshot(path) for path in (self.host, self.policy)]
            service.install(None)
        self.assertEqual(before, [self.snapshot(path) for path in (self.host, self.policy)])
        settings, policy = service.load_settings(self.host)
        self.assertNotIn("participants", settings)
        self.assertNotIn("admission_evidence", settings)
        self.assertEqual(settings["job_gid"], 1001)
        self.assertEqual(settings["docker_cli"], str(self.binary))
        self.assertEqual(settings["storage"]["docker"], str(self.state))
        self.assertIsNone(settings["storage"]["containerd"])
        self.assertIsNone(policy["pressure"]["reserve_bytes"])
        self.assertEqual(policy["expected_daemon_id"], "fixture-id")
        self.assertEqual(policy["image_scope"]["mode"], "runner")
        self.assertEqual(policy["tagged_image_trigger"], "scheduled")
        self.assertEqual(policy["tagged_image_min_age"], "24h")
        self.assertEqual(policy["dangling_image_min_age"], "24h")
        for path in (self.host, self.policy):
            self.assertNotIn("REPLACE_WITH", path.read_text())

    def test_admin_installs_for_runner_with_shared_primary_group_and_no_private_group(self):
        self.ready_host(gid=2001)
        with (
            patch.dict(os.environ, SUDO_USER="runner-host"),
            patch.object(service, "render_units"),
            patch.object(service, "check_worker"),
        ):
            service.install(None)
            before = self.snapshot(self.host)
            service.install(None)
        self.assertEqual(before, self.snapshot(self.host))
        self.assertEqual(json.loads(self.host.read_text())["job_gid"], 2001)
        self.assertEqual((self.state / "gate").stat().st_mode & 0o777, 0o700)
        probes = [c.args for c in self.run.call_args_list if c.args[0] == "/usr/sbin/runuser"]
        self.assertEqual([p[-1] for p in probes], ["status", "schedule", "logs", "plan"] * 2)
        self.assertTrue(all(p[1:4] == ("-u", "ci-runner", "--") for p in probes))

    def test_invalid_runner_identity_is_rejected_before_publication(self):
        self.ready_host(gid=2001)
        for uid, gid in ((0, 2001), (1001, 0), (1001, 999), (1001, 2002)):
            with self.subTest(uid=uid, gid=gid):
                service.pwd.getpwnam.return_value = SimpleNamespace(pw_uid=uid, pw_gid=gid)
                with self.assertRaisesRegex(SystemExit, "non-root ci-runner"):
                    service.install(None)
                self.install_units.assert_not_called()
                self.assertFalse(self.host.exists())

    def test_retry_after_docker_start_never_requires_editing_drafts(self):
        self.ready_host()
        self.run.return_value.returncode = 1
        with self.assertRaisesRegex(SystemExit, "Docker"):
            service.install(None)
        self.assertFalse(self.policy.exists())
        self.assertFalse((self.state / "gate").exists())
        self.install_units.assert_not_called()
        self.run.return_value.returncode = 0
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
        self.install_units.assert_called_once()

    def test_each_missing_file_is_created_without_touching_its_peer(self):
        self.ready_host()
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
            for missing, existing in ((self.policy, self.host), (self.host, self.policy)):
                existing.chmod(0o600)
                before = self.snapshot(existing)
                missing.unlink()
                service.install(None)
                self.assertTrue(missing.is_file())
                self.assertEqual(self.snapshot(existing), before)

    def test_missing_host_reuses_the_retained_gate_group(self):
        self.ready_host()
        self.state.mkdir()
        gate = service.Gate(self.state / "gate")
        gate.initialize(2001)
        audit = gate.directory / "reconciliations" / "previous.json"
        audit.write_text("{}\n")
        before = self.snapshot(audit)
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
            service.install(None)
        self.assertEqual(json.loads(self.host.read_text())["job_gid"], 2001)
        self.assertEqual(gate.directory.stat().st_gid, 2001)
        self.assertEqual(gate.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.snapshot(audit), before)

    def test_policy_repair_checks_the_retained_gate_before_publication(self):
        self.ready_host()
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
        self.policy.unlink()
        settings = json.loads(self.host.read_text())
        self.host.write_text(json.dumps(dict(settings, job_gid=2001)))
        before = self.snapshot(self.host)
        with self.assertRaisesRegex(SystemExit, "gate group"):
            service.install(None)
        self.assertFalse(self.policy.exists())
        self.assertEqual(self.snapshot(self.host), before)

    def test_failed_activation_rolls_back_generated_settings(self):
        self.ready_host()
        gate = service.Gate(self.state / "gate")

        def fail_plan(*args, **kwargs):
            if args[-1] == "plan":
                self.assertIsNotNone(gate.status()["maintenance"])
                service.load_settings(self.host)
                raise ValueError("plan failed")
            return subprocess.CompletedProcess(args, 0)

        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            self.run.side_effect = fail_plan
            with self.assertRaisesRegex(SystemExit, "plan failed"):
                service.install(None)
            self.assertFalse(self.host.exists())
            self.assertFalse(self.policy.exists())
            self.run.side_effect = None
            service.install(None)
        service.load_settings(self.host)

    def test_incompatible_gate_group_blocks_both_defaults_before_publication(self):
        self.ready_host()
        self.state.mkdir()
        gate = service.Gate(self.state / "gate")
        gate.initialize(2002)
        with self.assertRaisesRegex(SystemExit, "job_gid"):
            service.install(None)
        self.assertFalse(self.host.exists())
        self.assertFalse(self.policy.exists())
        self.assertEqual(gate.directory.stat().st_gid, 2002)
        self.install_units.assert_not_called()

    def test_preserves_a_custom_policy_path_and_never_creates_it(self):
        self.ready_host()
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
            self.assertEqual((self.state / "gate").stat().st_mode & 0o777, 0o700)
            custom = self.host.parent / "custom.json"
            settings = json.loads(self.host.read_text())
            settings.update(policy_path=str(custom), participants=["slot1"],
                            admission_evidence="reviewed complete job and teardown")
            self.host.write_text(json.dumps(settings))
            self.policy.rename(custom)
            before = [self.snapshot(path) for path in (self.host, custom)]
            service.install(None)
            self.assertEqual((self.state / "gate").stat().st_mode & 0o777, 0o750)
        self.assertEqual(before, [self.snapshot(path) for path in (self.host, custom)])
        self.assertFalse(self.policy.exists())
        custom.unlink()
        with self.assertRaisesRegex(SystemExit, "custom.json"):
            service.install(None)
        self.assertFalse(custom.exists())

    def test_untrusted_or_broken_settings_cannot_be_replaced(self):
        self.ready_host()
        self.host.parent.mkdir()
        target = self.host.parent / "missing"
        self.host.symlink_to(target)
        with self.assertRaisesRegex(SystemExit, "symlinks"):
            service.install(None)
        self.assertFalse(target.exists())
        self.assertTrue(self.host.is_symlink())
        self.host.unlink()
        self.host.write_text("{")
        with self.assertRaisesRegex(SystemExit, "JSON"):
            service.install(None)
        self.assertEqual(self.host.read_text(), "{")
        self.host.unlink()
        self.host.parent.chmod(0o777)
        with self.assertRaisesRegex(SystemExit, "writable"):
            service.install(None)
        self.assertFalse(self.host.exists())
        self.install_units.assert_not_called()

    def test_unqualified_docker_keeps_daemon_identity_unset(self):
        self.ready_host().side_effect = Failure(2, "unsupported Docker API")
        with self.assertRaisesRegex(SystemExit, "unsupported Docker API"):
            service.install(None)
        self.assertFalse(self.policy.exists())
        self.install_units.assert_not_called()

    def test_containerd_is_detected_and_changed_daemon_cannot_rebind_policy(self):
        info = self.ready_host().return_value
        info.update(Driver="overlayfs", DriverStatus=[["driver-type", "io.containerd.snapshotter.v1"]])
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
        self.assertEqual(json.loads(self.host.read_text())["storage"]["containerd"], "/var/lib/containerd")
        self.install_units.reset_mock()
        info["ID"] = "other-daemon"
        with self.assertRaisesRegex(SystemExit, "expected_daemon_id"):
            service.install(None)
        self.assertEqual(json.loads(self.policy.read_text())["expected_daemon_id"], "fixture-id")
        self.install_units.assert_not_called()

    def test_reports_missing_runner_tools_and_docker_cli_on_retry(self):
        with (
            patch.object(service.pwd, "getpwnam", side_effect=KeyError),
            patch.object(os, "access", return_value=False),
            patch.dict(service.ENV, PATH=str(self.state)),
        ):
            for _ in range(2):
                with self.assertRaises(SystemExit) as failed:
                    service.install(None)
                for item in ("ci-runner", "/usr/bin/systemctl", "Docker CLI"):
                    self.assertIn(item, str(failed.exception))
        self.run.assert_not_called()
        self.install_units.assert_not_called()

    def test_invalid_settings_cannot_enable_the_timer(self):
        self.ready_host()
        with patch.object(service, "render_units"), patch.object(service, "check_worker"):
            service.install(None)
        self.install_units.reset_mock()
        self.host.unlink()
        policy = json.loads(self.policy.read_text())
        for changes, error in (({"pressure": {"reserve_bytes": -1}}, "reserve"),
                               ({"cache": {"max_unused_age": "1h"}}, "24h")):
            self.policy.write_text(json.dumps({**policy, **changes}))
            with self.assertRaisesRegex(SystemExit, error):
                service.install(None)
            self.assertFalse(self.host.exists())
        self.install_units.assert_not_called()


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
        self.enterContext(patch.object(service, "service_settings", return_value=(settings, policy, {})))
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

    def test_active_socket_and_gate_permissions_roll_back_when_upgrade_fails(self):
        _, _, gate = self.stage_installation()
        unit = service.UNITS / service.SOCKET
        unit.write_text("old socket")
        bound = []

        def run(*args, check=True):
            if args[:2] == ("systemctl", "show"):
                return subprocess.CompletedProcess(args, 0, stdout="active\n")
            if args == ("systemctl", "restart", service.SOCKET):
                bound.append(unit.read_text())
            if args[-1] == "plan":
                self.assertEqual(gate.directory.stat().st_mode & 0o777, 0o700)
                raise ValueError("plan failed")

        with patch.object(service, "run", run), self.assertRaisesRegex(ValueError, "plan failed"):
            service.configure()
        self.assertEqual(bound, ["new unit", "old socket"])
        self.assertEqual(gate.directory.stat().st_mode & 0o777, 0o750)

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
        socket_unit = configparser.ConfigParser()
        socket_unit.read(service.UNITS / service.SOCKET)
        access = socket_unit["Socket"]
        self.assertEqual(access["SocketUser"], "ci-runner")
        self.assertEqual(int(access["SocketMode"], 8), 0o600)
        self.assertNotEqual(access.get("SocketGroup"), "ci-runner")
        workers = ("ci-ops-cleanup@.service", "ci-docker-maintenance-daily.service")
        for name in workers:
            unit = (service.UNITS / name).read_text()
            self.assertIn(str(self.release / "lib/maintenance/operations.py"), unit)
            self.assertIn("SupplementaryGroups=2001", unit)
            worker = configparser.ConfigParser(interpolation=None)
            worker.read_string(unit)
            self.assertEqual(worker["Service"]["CapabilityBoundingSet"], "CAP_DAC_OVERRIDE")
            self.assertEqual(worker["Service"]["ProtectSystem"], "strict")
            self.assertEqual(worker["Service"]["ReadWritePaths"].split(), [
                "/var/lib/ci-utils",
                "-/opt/actions-runner/shared/cache/go/build",
                "-/opt/actions-runner/shared/cache/go/mod",
                "-/opt/actions-runner/shared/cache/pnpm/store",
            ])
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
