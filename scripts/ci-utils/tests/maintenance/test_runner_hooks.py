"""A runner hook and cache eviction must not pass each other."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.maintenance import ci_docker_hooks as hooks


class HookTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.jobs = self.root / "jobs"
        self.jobs.mkdir()
        self.proc = self.root / "proc"
        self.listener = self.process(10, "Runner.Listener")
        self.worker = self.process(os.getppid(), "Runner.Worker")
        self.invocation = "1" * 32
        self.enterContext(patch.dict(os.environ, INVOCATION_ID=self.invocation))
        self.enterContext(patch.multiple(hooks, JOBS=self.jobs, PROC=self.proc))
        self.services = self.enterContext(
            patch.object(hooks, "services", return_value={"unit": self.invocation})
        )

    def process(self, pid, name):
        path = self.root / "proc" / str(pid) / "comm"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
        return path

    def reason(self):
        with hooks.cache_window() as reason:
            return reason

    def test_activation_requires_both_hooks_and_complete_teardown(self):
        self.worker.unlink()
        self.assertEqual(self.reason(), "hooks-pending")
        self.worker.write_text("Runner.Worker")
        hooks.notify("start")
        self.assertEqual(self.reason(), "runner-busy")
        hooks.notify("complete")
        self.assertEqual(self.reason(), "runner-busy")
        self.worker.unlink()
        self.assertIsNone(self.reason())
        self.services.return_value = {"unit": "2" * 32}
        self.assertEqual(self.reason(), "hooks-pending")
        self.services.side_effect = OSError("systemd unavailable")
        self.assertEqual(self.reason(), "uncoordinated-jobs")

    def test_missing_completion_blocks_cleanup_even_after_worker_exit(self):
        hooks.notify("start")
        self.worker.unlink()
        self.assertEqual(self.reason(), "runner-busy")

    def test_new_start_waits_during_eviction(self):
        hooks.notify("start")
        hooks.notify("complete")
        self.worker.unlink()
        child = (
            "from pathlib import Path;import os,sys;sys.path.insert(0,sys.argv[1]);"
            "from lib.maintenance import ci_docker_hooks as h;"
            "h.JOBS=Path(sys.argv[2]);h.PROC=Path(sys.argv[3]);"
            "print('starting',flush=True);h.notify('start')"
        )
        with hooks.cache_window() as reason:
            self.assertIsNone(reason)
            self.process(os.getpid(), "Runner.Worker")
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-IBc",
                    child,
                    str(Path(hooks.__file__).parents[2]),
                    str(self.jobs),
                    str(self.proc),
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(proc.kill)
            self.addCleanup(proc.stdout.close)
            self.assertEqual(proc.stdout.readline().strip(), "starting")
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.1)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertEqual(self.reason(), "runner-busy")
