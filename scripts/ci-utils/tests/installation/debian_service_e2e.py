"""Opt-in checks on a disposable Debian VM with the packaged timer installed."""

import json
import os
import subprocess
import time
import unittest
from pathlib import Path

from lib.maintenance.ci_docker_gate import Gate
from lib.maintenance.operations import TIMER

RUNNER = ["runuser", "-u", "ci-runner", "--", "ci-ops", "cleanup"]


def command(*args, expected=0):
    result = subprocess.run(
        args, text=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=45, check=False
    )
    if result.returncode != expected:
        raise AssertionError((args, result.returncode, result.stderr, result.stdout[-500:]))
    return result.stdout


def inventory():
    return [
        sorted(command("docker", "--host", "unix:///var/run/docker.sock", *args).splitlines())
        for args in [
            ["ps", "-aq"],
            [
                "image",
                "ls",
                "--digests",
                "--no-trunc",
                "--format",
                "{{.ID}} {{.Repository}}:{{.Tag}} {{.Digest}}",
            ],
            ["network", "ls", "-q"],
            ["volume", "ls", "-q"],
        ]
    ]


class DebianService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() or os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
            raise RuntimeError("run as root on an isolated test host with the default socket")
        info = json.loads(
            command(
                "docker", "--host", "unix:///var/run/docker.sock", "info", "--format", "{{json .}}"
            )
        )
        if "ci-utils-test=isolated-debian" not in info["Labels"] or info["ID"] != os.environ.get(
            "CI_UTILS_TEST_DAEMON"
        ):
            raise RuntimeError("requires an explicit, labelled disposable daemon")
        if not Path("/etc/systemd/system", TIMER).read_text().startswith("# Installed by ci-utils"):
            raise RuntimeError("requires the packaged service")

    def test_access_preview_and_manual_run(self):
        primary = command("id", "-gn", "ci-runner").strip()
        command("runuser", "-u", "nobody", "-g", primary, "--", "ci-ops", "cleanup", "status", expected=1)
        command("runuser", "-u", "nobody", "--", "ci-ops", "cleanup", "run", expected=1)
        command(*RUNNER, "run", "--config", "/tmp/different", expected=2)
        before = inventory()
        self.assertIn("idle", command(*RUNNER, "status"))
        self.assertIn("enabled", command(*RUNNER, "schedule"))
        self.assertIn("protected", command(*RUNNER, "plan"))
        self.assertEqual(before, inventory())
        self.assertIn("success", command(*RUNNER, "run"))
        self.assertEqual(before, inventory())
        self.assertEqual(len(command(*RUNNER, "logs", "--lines", "1").splitlines()), 1)
        with Gate("/var/lib/ci-utils/gate").job() as job:
            try:
                self.assertIn("jobs 1", command(*RUNNER, "status"))
                command(*RUNNER, "run", expected=4)
            finally:
                job.complete()
        self.assertEqual(before, inventory())

    def test_scheduled_and_missed_triggers(self):
        # Shorten the test calendar only. Restore the packaged schedule on every exit.
        before = inventory()
        override = Path("/run/systemd/system", TIMER + ".d", "test.conf")
        override.parent.mkdir(exist_ok=True)
        self.addCleanup(command, "systemctl", "start", TIMER)
        self.addCleanup(command, "systemctl", "daemon-reload")
        self.last = self.result()
        now = time.time()
        with override.open("x") as stream:
            self.addCleanup(override.unlink, missing_ok=True)
            stream.write("[Timer]\nOnCalendar=\nRandomizedDelaySec=0\nAccuracySec=50ms\n")
            for seconds in (5, 12, 86400):
                stream.write(
                    time.strftime("OnCalendar=%Y-%m-%d %H:%M:%S UTC\n", time.gmtime(now + seconds))
                )
        command("systemctl", "daemon-reload")
        command("systemctl", "restart", TIMER)
        self.wait_for_success()
        command("systemctl", "stop", TIMER)
        self.assertLess(time.time(), now + 12)
        time.sleep(max(0, now + 13 - time.time()))
        self.assertEqual(self.last, self.result())
        command("systemctl", "start", TIMER)
        self.wait_for_success()
        self.assertEqual(before, inventory())

    @staticmethod
    def result():
        service = TIMER.removesuffix(".timer") + ".service"
        lines = command(
            "journalctl", "--no-pager", "-q", "-u", service, "-o", "cat", "-n", "50"
        ).splitlines()
        return next((line for line in reversed(lines) if '"status": "success"' in line), "")

    def wait_for_success(self):
        for _ in range(60):
            record = self.result()
            if record and record != self.last:
                self.last = record
                return
            time.sleep(0.25)
        self.fail("no successful timer invocation")
