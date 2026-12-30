"""Exercise the unversioned installer without access to a registry."""

import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.maintenance.host_fixture import stage_release

INSTALL = Path(__file__).resolve().parents[2] / "install.sh"


class LatestReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.calls = self.root / "calls"
        # Exercise the fixed system command without touching an actual host installation.
        self.installer = self.root / "install.sh"
        self.ops = self.root / "bin/ci-ops"
        self.installer.write_text(INSTALL.read_text().replace("/usr/local/bin/ci-ops", str(self.ops)))
        curl = self.root / "curl"
        curl.write_text("""#!/bin/sh
while [ "$1" != --output ]; do shift || exit 21; done
echo "$3" >>"$CALLS"
case "$3" in
  https://api.github.com/repos/myflow-xyz/ci-images/releases/latest)
    [ "$RELEASE" != fail ] || exit 22
    echo "$RELEASE" >"$2" ;;
  https://raw.githubusercontent.com/myflow-xyz/ci-images/v1.2.3/scripts/ci-utils/install.sh)
    echo 'echo "selected $*"' >"$2" ;;
  *) exit 23 ;;
esac
""")
        curl.chmod(0o755)
        docker = self.root / "docker"
        docker.write_text("#!/bin/sh\nexit 0\n")
        docker.chmod(0o755)

    def install(self, *args, release='{"tag_name":"v1.2.3"}'):
        return subprocess.run(
            ["sh", self.installer, *args],
            env={
                **os.environ,
                "PATH": f"{self.root}:{os.environ['PATH']}",
                "RELEASE": release,
                "CALLS": str(self.calls),
            },
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def test_resolves_one_stable_tag_and_forwards_options(self):
        for args in ((), ("--prefix", "/tmp/example")):
            self.calls.unlink(missing_ok=True)
            result = self.install(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ["selected", "1.2.3", *args])
            self.assertEqual(len(self.calls.read_text().splitlines()), 2)

    def test_refuses_bad_release_without_downloading_code(self):
        for data in (
            "{}",
            "fail",
            '{"tag_name":"v1.2.3-rc1"}',
            '{"tag_name":"v1.2.3","prerelease":true}',
            '{"tag_name":"v1.2.3","draft":true}',
            '{"tag_name":"v01.2.3"}',
        ):
            self.calls.unlink(missing_ok=True)
            self.assertNotEqual(self.install(release=data).returncode, 0)
            self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_pins_and_offline_installs_never_discover(self):
        self.assertNotEqual(self.install("1.2.3", "--from-dir", self.root).returncode, 0)
        self.assertNotEqual(self.install("--from-dir", self.root).returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertNotEqual(self.install("1.2.3").returncode, 0)
        self.assertIn("/releases/download/v1.2.3/", self.calls.read_text())
        self.assertNotIn("latest", self.calls.read_text())

    def test_service_setup_never_fetches_or_installs_missing_tools(self):
        for options in ((), ("1.2.3",), ("1.2.3", "--from-dir", self.root)):
            with self.subTest(options=options):
                self.calls.unlink(missing_ok=True)
                result = self.install(*options, "--daily-cleanup")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(self.calls.exists())
                self.assertFalse(self.ops.exists())

    @unittest.skipUnless(
        os.geteuid() == 0 and Path("/etc/debian_version").exists(), "requires Debian root"
    )
    def test_daily_job_uses_installed_client_and_preserves_cancellation(self):
        entry = stage_release(self.root)
        self.ops.parent.mkdir()
        self.ops.symlink_to(entry.parents[2] / "bin/ci-ops")
        # Run the real CLI, signal handling and rollback with isolated systemd calls.
        with entry.with_name("service.py").open("a") as service:
            service.write("""
def install(required_version):
    root = Path(os.environ["ASSETS"])
    def command(*args, check=True):
        if args[-1] == "plan":
            import time
            (root / "ready").write_text(str(required_version))
            deadline = time.monotonic() + 5
            while not (root / "finish-plan").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
        if args[1] == "disable" and args[-1] == SOCKET:
            (root / "rolled-back").touch()
    global run
    run = command
    try:
        with termination_checks() as check:
            with activate_units(root, [SOCKET, TIMER], check):
                (root / "committed").touch()
    except InterruptedError:
        raise SystemExit(2)
""")
        env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}",
               "ASSETS": str(self.root), "CALLS": str(self.calls)}
        ready = self.root / "ready"
        finish = self.root / "finish-plan"
        rollback = self.root / "rolled-back"
        for options, signum in (
            (("1.2.3",), signal.SIGTERM),
            ((), signal.SIGTERM),
            ((), signal.SIGHUP),
            ((), signal.SIGINT),
        ):
            with self.subTest(options=options, signum=signum):
                ready.unlink(missing_ok=True)
                finish.unlink(missing_ok=True)
                rollback.unlink(missing_ok=True)
                with subprocess.Popen(["sh", self.installer, *options, "--daily-cleanup"], env=env) as child:
                    try:
                        deadline = time.monotonic() + 10
                        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.01)
                        self.assertTrue(ready.exists())
                        child.send_signal(signum)
                        with self.assertRaises(subprocess.TimeoutExpired):
                            child.wait(timeout=0.1)
                    finally:
                        finish.touch()
                    self.assertNotEqual(child.wait(timeout=5), 0)
                self.assertEqual(ready.read_text(), options[0] if options else "None")
                self.assertTrue(rollback.exists(), "installer exited before rollback")
                self.assertFalse((self.root / "committed").exists())
                self.assertFalse(self.calls.exists())
