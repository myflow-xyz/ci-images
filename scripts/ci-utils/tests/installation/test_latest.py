"""Exercise the unversioned installer without access to a registry."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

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
