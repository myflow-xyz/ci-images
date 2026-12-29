"""Exercise activation failures against disposable paths, without systemd."""

import tempfile
import unittest
from pathlib import Path

from lib.installation import service


class ServiceTests(unittest.TestCase):
    def test_restore_active_release_and_units_on_activation_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unit, current, entry = root / "cleanup.service", root / "current", root / "bin"
            current.symlink_to("old")
            unit.write_text("old service")
            rollback = service.rollback_files([unit, current, entry])
            with self.assertRaisesRegex(RuntimeError, "failed"), rollback:
                unit.write_text("new service")
                current.unlink()
                current.symlink_to("new")
                entry.symlink_to("current")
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
