"""Verify release packaging before the publication job can upload any assets."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
VERSION = "1.2.3"
REVISION = "a" * 40


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for arch, machine in (("amd64", 62), ("arm64", 183)):
            (self.root / f"probe-{arch}").write_bytes(
                b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little")
            )

    def package(self, dest, *options):
        return subprocess.run(
            [
                sys.executable,
                ROOT / ".github/scripts/package-ci-utils.py",
                VERSION,
                REVISION,
                self.root,
                dest,
                *options,
            ],
            capture_output=True,
            text=True,
        )

    def test_reproducible_archives_and_exact_checksums(self):
        first, second = self.root / "first", self.root / "second"
        for dest in (first, second):
            result = self.package(dest)
            self.assertEqual(result.returncode, 0, result.stderr)
        sums = f"ci-utils_{VERSION}_SHA256SUMS"
        self.assertEqual((first / sums).read_bytes(), (second / sums).read_bytes())
        names = set()
        for line in (first / sums).read_text().splitlines():
            digest, name = line.split()
            path = first / name
            names.add(name)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
            base = name.removesuffix(".tar.gz")
            system, arch = base.split("_")[-2:]
            with tarfile.open(path) as tar:
                self.assertEqual(
                    json.load(tar.extractfile(f"{base}/lib/build.json")),
                    dict(version=VERSION, revision=REVISION, os=system, arch=arch),
                )
                if system == "linux":
                    self.assertEqual(
                        tar.extractfile(f"{base}/lib/maintenance/ci-buildkit-probe").read(),
                        (self.root / f"probe-{arch}").read_bytes(),
                    )
                for member in tar:
                    self.assertTrue(
                        member.isfile() and member.name.startswith(base + "/")
                    )
        self.assertEqual(
            names,
            {
                f"ci-utils_{VERSION}_{target}.tar.gz"
                for target in ("linux_amd64", "linux_arm64", "darwin_arm64")
            },
        )

    def test_linux_packages_runner_service_but_darwin_does_not(self):
        dest = self.root / "runner"
        result = self.package(dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        for archive in dest.glob("*.tar.gz"):
            with tarfile.open(archive) as tar:
                names = {name.split("/", 1)[1] for name in tar.getnames()}
                for config in ("host.json", "cleanup.json"):
                    path = f"examples/maintenance/{config}"
                    self.assertEqual(path in names, "_linux_" in archive.name, path)
                    if path in names:
                        base = archive.name.removesuffix(".tar.gz")
                        self.assertEqual(
                            tar.extractfile(f"{base}/{path}").read(),
                            (ROOT / "scripts/ci-utils" / path).read_bytes(),
                        )
                for name in ("lib/installation/service.py", "bin/ci-ops",
                             "systemd/ci-ops-cleanup.socket", "systemd/ci-ops-cleanup@.service",
                             "systemd/ci-docker-maintenance-daily.timer",
                             "systemd/ci-docker-maintenance-daily.service"):
                    self.assertEqual(name in names, "_linux_" in archive.name, name)
                if "_linux_" in archive.name:
                    base = archive.name.removesuffix(".tar.gz")
                    timer = f"{base}/systemd/ci-docker-maintenance-daily.timer"
                    self.assertIn(
                        b"OnCalendar=*-*-* 03:00:00 America/Los_Angeles",
                        tar.extractfile(timer).read().splitlines(),
                    )

    def test_rejects_a_probe_built_for_the_wrong_architecture(self):
        (self.root / "probe-amd64").write_bytes(
            (self.root / "probe-arm64").read_bytes()
        )
        result = self.package(self.root / "output")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("amd64", result.stderr)

    def test_darwin_archive_ships_the_script_client(self):
        dest = self.root / "assets"
        result = self.package(dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        name = f"ci-utils_{VERSION}_darwin_arm64"
        path = dest / (name + ".tar.gz")
        self.assertTrue(path.is_file(), "release lacks the native macOS client")
        smoke = self.root / "macos-only"
        result = self.package(smoke, "--platform", "darwin/arm64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_bytes(), (smoke / path.name).read_bytes())
        self.assertIn(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}",
            (dest / f"ci-utils_{VERSION}_SHA256SUMS").read_text().splitlines(),
        )
        with tarfile.open(path) as archive:
            commands = {
                Path(entry.name).name for entry in archive if "/bin/" in entry.name
            }
            self.assertEqual(
                commands, {"ci-utils", "ci-utils-list", "ci-upgrade-images"}
            )
            self.assertNotIn(f"{name}/lib/maintenance/ci-buildkit-probe", archive.getnames())

    def test_every_release_command_has_a_spec_and_an_indexed_reference(self):
        dest = self.root / "inventory"
        result = self.package(dest)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tarfile.open(dest / f"ci-utils_{VERSION}_linux_arm64.tar.gz") as archive:
            commands = {
                Path(member.name).name for member in archive if "/bin/" in member.name
            }
        self.assertIn("ci-ops", commands)
        self.assertEqual(len(commands), 9)
        expected = commands | {"install", "ci-buildkit-probe"}
        suite = ROOT / "scripts/ci-utils"
        specs = {
            p.stem.removesuffix("_spec"): p.parent.name
            for p in (suite / "tests").glob("*/*_spec.sh")
        }
        docs = {p.stem: p.parent.name for p in (suite / "docs").glob("*/*.md")}
        self.assertEqual(set(docs), expected)
        self.assertEqual(set(docs.values()), {"installation", "catalog", "caches", "images", "maintenance"})
        self.assertEqual(docs, specs)
        index = (suite / "README.md").read_text()
        for name, domain in docs.items():
            reference = f"docs/{domain}/{name}.md"
            self.assertIn(f"({reference})", index)
            self.assertIn(
                f"shellspec ci-utils/tests/{domain}/{name}_spec.sh",
                (suite / reference).read_text(),
            )
