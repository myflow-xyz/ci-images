"""Daily file eviction under the same maintenance lease as Docker cleanup."""

import datetime as dt
import fcntl
import os
import pathlib
import stat
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from lib.caches import file_cache
from lib.maintenance import ci_docker_hooks
from lib.maintenance.ci_docker_gate import Gate, GateError, LeaseServer
from lib.maintenance.cleanup import Inventory, Report
from lib.maintenance.engine import Engine, Failure
from lib.maintenance.guard import LeaseGuard
from lib.maintenance.policy import configuration

NOW = dt.datetime.fromisoformat("2026-10-01T00:00:00+00:00")
CUTOFF = int(NOW.timestamp() - 86400) * 10**9


class RunnerCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve()
        self.go = self.root / "go/build"
        self.store = self.root / "pnpm/store"
        self.mod = self.root / "go/mod"
        self.paths = {"go-build": str(self.go), "pnpm-store": str(self.store), "go-mod": str(self.mod)}
        self.shard = self.go / "11"
        self.files = self.store / "v11/files/22"
        self.shard.mkdir(parents=True)
        self.files.mkdir(parents=True)
        self.report = Report()
        self.report.cutoff = NOW
        self.report.emit = Mock()
        engine = Engine("unix:///unused.sock")
        self.inventory = Inventory(engine, configuration({"endpoint": engine.endpoint}), self.report)
        self.inventory.objects["containers"] = []
        self.inventory.engine.get = Mock(return_value=[])
        self.enterContext(patch.object(ci_docker_hooks, "JOBS", self.root))
        self.blocked = self.enterContext(patch.object(ci_docker_hooks, "_blocked", return_value=None))
        self.guard = Mock()
        usage = SimpleNamespace(f_blocks=100, f_bfree=50, f_bavail=50, f_frsize=1024)
        self.enterContext(patch.object(os, "fstatvfs", return_value=usage))

    def entry(self, path, mtime=CUTOFF - 1):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("entry")
        os.utime(path, ns=(mtime, mtime))
        return path

    def prune(self, *, apply=True, coordinated="auto"):
        with patch.dict(file_cache.DEFAULT_PATHS, self.paths):
            file_cache.prune_runner(self.inventory, self.guard if apply else None, coordinated)

    def test_plan_and_apply_use_entry_mtime_and_preserve_layout(self):
        old = self.entry(self.shard / ("1" * 64 + "-a"))
        data = self.entry(self.shard / ("1" * 64 + "-d"))
        exe = self.shard / ("11" + "2" * 62 + "-d")
        self.entry(exe / "tool", CUTOFF + 1)
        os.utime(exe, ns=(CUTOFF - 1, CUTOFF - 1))
        recent = self.shard / ("11" + "3" * 62 + "-d")
        child = self.entry(recent / "tool")
        boundary = self.entry(self.shard / ("11" + "4" * 62 + "-a"), CUTOFF)
        blob = self.entry(self.files / ("a" * 126 + "-exec"))
        kept = [
            boundary,
            child,
            self.entry(self.root / "go/mod/11" / old.name),
            self.entry(self.go / "trim.txt"),
            self.entry(self.shard / "unrelated"),
            self.entry(self.store / "v11/index.db"),
            self.entry(self.root / "other/cache"),
            self.entry(self.files / ("b" * 126), CUTOFF + 1),
        ]
        linked = self.entry(self.files / ("c" * 126))
        os.link(linked, self.root / "installed")
        kept.append(linked)

        def layout():
            return [
                (p.stat().st_ino, p.stat().st_uid, p.stat().st_gid, stat.S_IMODE(p.stat().st_mode))
                for p in (self.go, self.shard, self.files, recent, *kept)
            ]

        before = layout()
        self.prune(apply=False)
        self.assertTrue(all(p.exists() for p in (old, data, exe, blob)))
        self.assertEqual(
            {
                c.kwargs["kind"]: c.kwargs["age_candidates"]
                for c in self.report.emit.call_args_list
                if c.args[0] == "cache_plan" and "age_candidates" in c.kwargs
            },
            {"go-build": 3, "pnpm-store": 1},
        )
        self.prune()
        self.assertTrue(all(not p.exists() for p in (old, data, exe, blob)))
        self.assertEqual(layout(), before)
        self.assertEqual(self.report.counts["go-build.removed"], 3)

    def test_module_limit_is_strict_and_preview_preserves_the_whole_cache(self):
        threshold = 10_000_000_000
        data = self.entry(self.mod / "example.org/lib@v1.0.0/file.go")
        root = self.mod.stat()
        with data.open("r+b") as stream:
            stream.truncate(threshold)
            self.prune()
            self.assertTrue(data.exists())
            stream.truncate(threshold + 1)
        self.report.emit.reset_mock()
        self.prune(apply=False)
        self.assertTrue(data.exists())
        plan = next(
            c.kwargs
            for c in self.report.emit.call_args_list
            if c.args[0] == "cache_plan" and c.kwargs["kind"] == "go-mod"
        )
        self.assertEqual((plan["reason"], plan["target_bytes"]), ("module-size", threshold))
        self.prune(coordinated="none")
        self.assertTrue(data.exists())
        self.prune()
        self.assertFalse(list(self.mod.iterdir()))
        self.assertEqual(self.mod.stat().st_ino, root.st_ino)
        self.assertEqual(self.mod.stat().st_mode, root.st_mode)

    def test_module_pressure_uses_local_filesystem_and_keeps_unrelated_data(self):
        data = self.entry(self.mod / "cache/download/x", CUTOFF + 1)
        other = self.entry(self.go / "trim.txt")
        usage = SimpleNamespace(f_blocks=100, f_bfree=21, f_bavail=20, f_frsize=1024)
        with patch.object(os, "fstatvfs", return_value=usage):
            self.prune()
            self.assertTrue(data.exists())
            usage.f_bfree = 20
            self.prune(apply=False)
            self.assertTrue(data.exists())
            self.prune()
            self.assertFalse(data.exists())
            self.assertTrue(other.exists())
            self.assertEqual(self.report.counts["go-mod.reset"], 1)

    def test_interrupted_reset_never_exposes_a_partial_module(self):
        module = self.mod / "example.org/lib@v1.0.0"
        self.entry(module / "init.go")
        self.entry(module / "lib.go")
        self.inventory.policy["pressure"]["reserve_bytes"] = 1_000_000
        unlink = os.unlink

        def interrupt(*args, **kwargs):
            unlink(*args, **kwargs)
            raise OSError("interrupted after one file")

        with patch.object(os, "unlink", side_effect=interrupt), self.assertRaises(Failure) as failed:
            self.prune()
        self.assertEqual(failed.exception.code, 5)
        self.assertFalse(module.exists())
        pending, = self.mod.iterdir()
        self.assertEqual(pending.stat().st_mode & 0o077, 0)

        # A new download can use the original path before the next eligible reset.
        self.entry(module / "lib.go")
        self.prune()
        self.assertFalse(list(self.mod.iterdir()))

    def test_unsafe_module_tree_or_failed_accounting_prevents_reset(self):
        data = self.entry(self.mod / "cache/download/x")
        outside = self.entry(self.root / "other")
        self.inventory.policy["pressure"]["reserve_bytes"] = 2**62
        with patch.object(os, "fstatvfs", side_effect=OSError("unknown")):
            self.prune()
        self.assertTrue(data.exists())
        (self.mod / "link").symlink_to(outside)
        self.prune()
        self.assertTrue(data.exists() and outside.exists())

    def test_missing_coordination_container_activity_and_offline_reset_prevent_eviction(self):
        old = self.entry(self.shard / ("1" * 64 + "-d"))
        for admission in ("none", "reviewed"):
            self.prune(coordinated=admission)
            self.assertTrue(old.exists())
        for state in ({"Status": "running", "Running": True}, {"Status": "exited"}, None):
            with self.subTest(state=state):
                self.inventory.objects["containers"] = [
                    {
                        "State": state,
                        "Mounts": [{"Type": "bind", "Source": str(self.go.parent)}],
                    }
                ]
                self.prune()
                self.assertTrue(old.exists())
        self.inventory.objects["containers"] = [{"State": {"Status": "exited", "Running": False}}]
        fd = file_cache.open_directory(self.go)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            self.prune()
            self.assertTrue(old.exists())
        finally:
            os.close(fd)
        self.prune()
        self.assertFalse(old.exists())

    def test_extended_retention_disabled_cleanup_and_refresh_during_scan(self):
        entry = self.entry(self.shard / ("1" * 64 + "-a"))
        cache = self.inventory.policy["cache"]
        cache["max_unused_age"] = "48h"
        self.prune()
        self.assertTrue(entry.exists())
        cache.update(mode="off", max_unused_age="24h")
        self.prune()
        self.assertTrue(entry.exists())
        cache["mode"] = "scheduled"
        self.guard.check.side_effect = lambda: os.utime(entry, ns=(CUTOFF, CUTOFF))
        self.prune()
        self.assertTrue(entry.exists())

    def test_automatic_gate_rechecks_containers_and_holds_through_deletion(self):
        old = self.entry(self.shard / ("1" * 64 + "-a"))
        self.blocked.return_value = "hooks-pending"
        self.prune()
        self.assertTrue(old.exists())
        self.blocked.return_value = None
        self.inventory.engine.get.return_value = [{"Id": "new-container"}]
        self.prune()
        self.assertTrue(old.exists())
        self.inventory.engine.get.return_value = []
        fd = file_cache.open_directory(self.root)
        self.addCleanup(os.close, fd)

        def check():
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

        self.guard.check.side_effect = check
        self.prune()
        self.assertFalse(old.exists())
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def test_changed_executable_directory_is_retained(self):
        exe = self.shard / ("1" * 64 + "-d")
        tool = self.entry(exe / "tool")
        os.utime(exe, ns=(CUTOFF - 1, CUTOFF - 1))
        original = os.listdir

        def refresh(fd):
            names = original(fd)
            if "tool" in names:
                os.utime(exe, ns=(CUTOFF, CUTOFF))
            return names

        with patch.object(os, "listdir", side_effect=refresh):
            self.prune()
        self.assertTrue(tool.exists())

    def test_partial_directory_failure_is_reported(self):
        exe = self.shard / ("1" * 64 + "-d")
        self.entry(exe / "tool")
        os.utime(exe, ns=(CUTOFF - 1, CUTOFF - 1))
        with (
            patch.object(os, "rmdir", side_effect=OSError("incomplete")),
            self.assertRaises(Failure) as failed,
        ):
            self.prune()
        self.assertEqual(failed.exception.code, 5)
        self.assertTrue(self.inventory.engine.mutation_started)

    def test_unsafe_cache_entries_are_never_followed(self):
        other = self.entry(self.root / "go/mod/keep")
        link = self.shard / ("1" * 64 + "-a")
        link.symlink_to(other)
        entry = self.shard / ("1" * 64 + "-d")
        entry.mkdir()
        (entry / "tool").symlink_to(other)
        os.utime(entry, ns=(CUTOFF - 1, CUTOFF - 1))
        self.prune()
        self.assertTrue(link.is_symlink() and (entry / "tool").is_symlink() and other.exists())

    def test_skips_unsafe_shards_and_unknown_pnpm_layouts(self):
        outside = self.entry(self.root / "go/mod/aa" / ("a" * 64 + "-a"))
        (self.go / "aa").symlink_to(outside.parent)
        old = [self.entry(self.store / v / "files/11" / ("b" * 126)) for v in ("v3", "v10", "v11")]
        unknown = self.entry(self.store / "v99/files/11" / ("b" * 126))
        self.prune()
        self.assertTrue(outside.exists() and unknown.exists())
        self.assertFalse(any(p.exists() for p in old))

    def test_lease_loss_prevents_removal(self):
        old = self.entry(self.shard / ("1" * 64 + "-d"))
        self.guard.check.side_effect = Failure(4, "lost lease")
        with self.assertRaisesRegex(Failure, "lost lease"):
            self.prune()
        self.assertTrue(old.exists())

    @unittest.skipUnless(os.geteuid() == 0 and os.uname().sysname == "Linux", "requires Linux root")
    def test_existing_and_starting_jobs_are_excluded_through_unlink(self):
        gate = Gate(self.root / "gate")
        gate.initialize()
        old = self.entry(self.shard / ("1" * 64 + "-d"))
        with gate.job() as job:
            with self.assertRaises(GateError), gate.maintenance("daemon", "policy", 0.02):
                self.fail("entered maintenance while a job was active")
            job.complete()
        unlink = os.unlink

        def during_removal(*args, **kwargs):
            with self.assertRaises(GateError), gate.job(0.02):
                self.fail("admitted a new job during removal")
            unlink(*args, **kwargs)

        with gate.maintenance("daemon", "policy") as lease:
            with LeaseServer(gate, lease, "runner", "digest", client_pid=os.getpid()) as server:
                self.guard = LeaseGuard(
                    self.inventory.engine,
                    str(server.path),
                    lease.id,
                    "daemon",
                    "policy",
                    "runner",
                    "digest",
                )
                with patch.object(os, "unlink", side_effect=during_removal) as remove:
                    self.prune()
                    remove.assert_called_once()
            lease.complete()
        self.assertFalse(old.exists())
        with gate.job(0.1) as job:
            job.complete()
