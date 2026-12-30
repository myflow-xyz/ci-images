"""Exercise the unversioned installer without access to a registry."""

import hashlib
import os
import platform
import signal
import subprocess
import tarfile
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
            ["sh", INSTALL, *args],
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
        for args in ((), ("--daily-cleanup",), ("--prefix", "/tmp/example")):
            self.calls.unlink(missing_ok=True)
            result = self.install(*args)
            if "--daily-cleanup" in args and (
                os.geteuid() != 0 or not Path("/etc/debian_version").exists()
            ):
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.calls.exists(), "denied setup must not fetch an installer")
                continue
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

    @unittest.skipUnless(
        os.geteuid() == 0 and Path("/etc/debian_version").exists(), "requires Debian root"
    )
    def test_cancelling_public_installer_waits_for_daily_rollback(self):
        arch = "amd64" if platform.machine() == "x86_64" else "arm64"
        base = f"ci-utils_1.2.3_linux_{arch}"
        entry = stage_release(self.root)
        # Use the real unit activation and rollback paths with a controlled runner probe.
        entry.with_name("activate.py").write_text("""
import os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from lib.installation import service

root = Path(os.environ["ASSETS"])
def run(*args, check=True):
    if args[-1] == "plan":
        (root / "ready").touch()
        deadline = time.monotonic() + 5
        while not (root / "finish-plan").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    if args[1] == "disable" and args[-1] == service.SOCKET:
        (root / "rolled-back").write_text(str(Path(__file__).resolve(strict=True)))

service.run = run
try:
    with service.termination_checks() as check:
        with service.activate_units(root, [service.SOCKET, service.TIMER], check):
            (root / "committed").touch()
except InterruptedError:
    sys.exit(2)
""")
        archive = self.root / (base + ".tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(entry.parents[2], arcname=base)
        (self.root / "ci-utils_1.2.3_SHA256SUMS").write_text(
            f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n"
        )
        (self.root / "install.sh").symlink_to(INSTALL)
        (self.root / "curl").write_text("""#!/bin/sh
while [ "$1" != --output ]; do shift || exit 21; done
case "$3" in
  */latest) echo '{"tag_name":"v1.2.3"}' >"$2" ;;
  *) cp "$ASSETS/${3##*/}" "$2" ;;
esac
""")
        env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "ASSETS": str(self.root)}
        ready = self.root / "ready"
        finish = self.root / "finish-plan"
        rollback = self.root / "rolled-back"
        pinned = ("1.2.3", "--from-dir", self.root)
        for options, signum in (
            (pinned, signal.SIGTERM),
            ((), signal.SIGTERM),
            ((), signal.SIGHUP),
            ((), signal.SIGINT),
        ):
            with self.subTest(options=options, signum=signum):
                ready.unlink(missing_ok=True)
                finish.unlink(missing_ok=True)
                rollback.unlink(missing_ok=True)
                with subprocess.Popen(["sh", INSTALL, *options, "--daily-cleanup"], env=env) as child:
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
                self.assertTrue(rollback.exists(), "installer exited before rollback")
                self.assertFalse(Path(rollback.read_text()).exists(), "staging leaked")
                self.assertFalse((self.root / "committed").exists())
