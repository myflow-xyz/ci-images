"""Installed adapter -> Unix Engine HTTP API -> admission state after a lost reply."""

import datetime as dt
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest

from tests.maintenance.test_apply_cli import DANGLING, StatefulAPI
from tests.maintenance.test_policy import CID


class NativeAdmission(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.api = StatefulAPI()
        self.api.__enter__()
        self.addCleanup(self.api.__exit__, None, None, None)
        self.api.routes[("GET", "/v1.48/info")][1].update(
            Driver="overlay2", DriverStatus=[], DockerRootDir=str(self.root)
        )
        self.policy = self.root / "cleanup.json"
        self.policy.write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    endpoint=self.api.endpoint,
                    expected_daemon_id="fixture-daemon",
                    cache={"mode": "off"},
                )
            )
        )
        host = self.root / "host.json"
        host.write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    policy_path=str(self.policy),
                    gate_directory=str(self.root / "gate"),
                    job_gid=0,
                    participants=["test"],
                    admission_evidence="disposable lifecycle fixture",
                    docker_cli=str(Path(shutil.which("docker")).resolve()),
                    storage=dict(docker=str(self.root), containerd=None, other=[]),
                )
            )
        )
        self.host = ["ci-docker-maintenance", "--config", str(host)]
        self.invoke("init")

    def invoke(self, *args, status=0, env=None):
        result = subprocess.run(
            [*self.host, *args], capture_output=True, timeout=15, text=True, env=env
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_denial_and_terminal_apply(self):
        before = list(self.api.objects["containers"])
        denied = subprocess.run(
            ["ci-docker-cleanup", "apply", "--config", self.policy],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(denied.returncode, 4, denied.stdout)
        self.assertFalse(any(m == "DELETE" for m, _ in self.api.requests))
        self.assertEqual(list(self.api.objects["containers"]), before)
        events = self.invoke("apply")
        self.assertTrue(
            any(e["event"] == "result" and e["completion_known"] for e in events)
        )
        self.assertIn("archive_digest", events[-1])
        self.assertNotIn(CID, self.api.objects["containers"])
        self.assertIsNone(self.invoke("status")[0]["maintenance"])
        self.assertFalse(list((self.root / "gate").glob("worker-*.jsonl")))

    def test_short_run_defers_signal_and_reopens_admission(self):
        from tests.maintenance.test_runner import running

        policy = json.loads(self.policy.read_text())
        policy.update(pressure={"reserve_bytes": 1}, timeouts={"operation": "2s", "run": "4s"})
        self.policy.write_text(json.dumps(policy))
        self.api.objects["containers"][CID].update(running())
        self.api.routes[("POST", f"/v1.48/containers/{CID}/kill?signal=SIGTERM")] = (204, b"")
        events = self.invoke("apply", "--profile", "runner", status=5)
        self.assertTrue(any(e.get("reason") == "insufficient-run-time" for e in events))
        self.assertTrue(all(method == "GET" for method, _ in self.api.requests))
        self.assertTrue(events[-1]["completion_known"])
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

    def test_runner_cannot_apply_a_policy_rolled_back_before_the_lease(self):
        route = ("GET", "/v1.48/info")
        info = self.api.routes[route]
        policy = json.loads(self.policy.read_text())
        policy.update(image_scope={"mode": "runner"}, tagged_image_trigger="scheduled")
        self.policy.write_text(json.dumps(policy))

        def rollback():
            self.api.routes[route] = info
            self.policy.unlink()
            return info

        self.api.routes[route] = rollback
        self.invoke("apply", "--profile", "runner", status=2)
        self.assertFalse(self.policy.exists())
        self.assertTrue(all(method == "GET" for method, _ in self.api.requests))
        self.policy.write_text(json.dumps(policy))
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

    def test_runner_rechecks_admission_and_confirms_exit_before_removing(self):
        from tests.maintenance.test_runner import running

        policy = json.loads(self.policy.read_text())
        policy["pressure"] = {"reserve_bytes": 1}
        policy["image_scope"] = {"mode": "daemon-wide", "daemon_wide_approved": True}
        policy["tagged_image_trigger"] = "scheduled"
        self.policy.write_text(json.dumps(policy))
        self.api.objects["images"][DANGLING]["RepoTags"] = ["ghcr.io/myflow-xyz/ci-go:latest"]
        obj = self.api.objects["containers"][CID]
        obj.update(running())
        obj["Mounts"] = [
            {"Type": "bind", "Source": "/job", "Destination": "/work"},
            {"Type": "tmpfs", "Destination": "/tmp"},
        ]
        base = f"/v1.48/containers/{CID}"
        terminate = ("POST", base + "/kill?signal=SIGTERM")

        def reorder_mounts(kind, identifier):
            if kind == "containers" and identifier == CID:
                obj["Mounts"].reverse()

        self.api.before_inspect = reorder_mounts

        def exit_container(_):
            obj["State"].update(Status="exited", Running=False)
            return 204, b""

        self.api.routes[terminate] = exit_container
        preview = self.invoke("plan", "--profile", "runner")
        self.assertTrue(any(e.get("reason") == "stop-overdue" for e in preview))
        self.assertTrue(all(method == "GET" for method, _ in self.api.requests))
        self.invoke("apply", "--profile", "runner")
        mutations = [r for r in self.api.requests if r[0] != "GET"]
        self.assertEqual(mutations[:2], [terminate, ("DELETE", base + "?force=false&v=false")])
        self.assertNotIn(CID, self.api.objects["containers"])
        self.assertEqual(set(self.api.objects["images"]), {DANGLING})
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

    def test_runner_defers_removal_when_the_mount_tag_already_moved(self):
        policy = json.loads(self.policy.read_text())
        policy.update(image_scope={"mode": "runner"}, tagged_image_trigger="scheduled")
        self.policy.write_text(json.dumps(policy))
        holder = self.api.objects["containers"][CID]
        holder["Config"]["Labels"] = {}
        holder["State"] = {"Status": "running", "Running": True}
        source = "fixtures/data:stable"
        image = self.api.objects["images"][DANGLING]
        image["RepoTags"] = ["fixtures/data:v1"]
        replacement = self.api.objects["images"][holder["Image"]]
        replacement["RepoTags"] = [source]
        self.api.routes[("GET", "/v1.48/images/fixtures%2Fdata%3Astable/json")] = (200, replacement)
        holder["HostConfig"]["Mounts"] = [{"Type": "image", "Source": source, "Target": "/data"}]
        holder["Mounts"] = [{"Type": "image", "Name": source, "Source": "/merged"}]
        plan = self.invoke("plan", "--profile", "runner")
        applied = self.invoke("apply", "--profile", "runner")
        self.assertIn(DANGLING, self.api.objects["images"])
        for events in (plan, applied):
            self.assertTrue(any(
                e.get("id") == DANGLING and e.get("reason") == "indeterminate-image-mount"
                for e in events
            ))
        self.assertTrue(all(method == "GET" for method, _ in self.api.requests))
        del holder["HostConfig"]["Mounts"]
        del holder["Mounts"]
        self.invoke("apply", "--profile", "runner")
        self.assertNotIn(DANGLING, self.api.objects["images"])
        self.assertIn(CID, self.api.objects["containers"])

    def test_runner_defers_a_pull_between_first_image_list_and_inspect(self):
        policy = json.loads(self.policy.read_text())
        policy.update(image_scope={"mode": "runner"}, tagged_image_trigger="scheduled")
        self.policy.write_text(json.dumps(policy))
        image = self.api.objects["images"][DANGLING]
        image["Metadata"] = {"LastTagTime": "0001-01-01T00:00:00Z"}

        def pull(kind, identifier):
            if kind == "images" and identifier == DANGLING and not image["RepoTags"]:
                image["RepoTags"] = ["postgres:17"]

        self.api.before_inspect = pull
        self.invoke("apply", "--profile", "runner")
        self.assertIn(DANGLING, self.api.objects["images"])
        self.assertEqual(image["RepoTags"], ["postgres:17"])
        self.assertFalse(any(method == "DELETE" and "/images/" in path for method, path in self.api.requests))
        self.invoke("apply", "--profile", "runner")
        self.assertNotIn(DANGLING, self.api.objects["images"])

    def test_runner_keeps_an_image_tagged_during_container_removal(self):
        from tests.maintenance.test_runner import running

        policy = json.loads(self.policy.read_text())
        policy.update(image_scope={"mode": "runner"}, tagged_image_trigger="scheduled")
        self.policy.write_text(json.dumps(policy))
        obj = self.api.objects["containers"][CID]
        obj.update(running())
        obj["State"].update(Status="exited", Running=False)
        del obj["Config"]["Labels"]["xyz.myflow.ci.job"]
        image = self.api.objects["images"][DANGLING]
        image["Metadata"] = {"LastTagTime": "0001-01-01T00:00:00Z"}

        def pull(kind, identifier):
            if kind == "containers":
                image["RepoTags"] = ["postgres:17"]

        self.api.after_remove = pull
        events = self.invoke("apply", "--profile", "runner")
        self.assertNotIn(CID, self.api.objects["containers"])
        self.assertEqual(set(self.api.objects["images"]), {DANGLING})
        self.assertEqual(image["RepoTags"], ["postgres:17"])
        self.assertTrue(any(e.get("id") == DANGLING and e.get("reason") == "image-changed" for e in events))

    def test_setup_refusal_releases_admission_without_worker_requests(self):
        interpreter = self.root / "python3"
        shutil.copy2(sys.executable, interpreter)
        interpreter.chmod(0o775)
        env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}"}
        refusal = self.invoke("apply", status=2, env=env)
        self.assertIn("must not be writable", refusal[-1]["message"])
        self.assertFalse(any(method != "GET" for method, _ in self.api.requests))
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

        interpreter.chmod(0o755)
        self.assert_admits_job_and_apply(env)

    def test_unwrapped_runner_escalates_only_after_grace_and_preserves_its_ci_image(self):
        from tests.maintenance.test_runner import running

        host = self.root / "host.json"
        settings = json.loads(host.read_text())
        del settings["participants"], settings["admission_evidence"]
        host.write_text(json.dumps(settings))
        policy = json.loads(self.policy.read_text())
        policy.update(image_scope={"mode": "runner"}, tagged_image_trigger="scheduled")
        self.policy.write_text(json.dumps(policy))
        item = self.api.objects["containers"][CID]
        item.update(running())
        del item["Config"]["Labels"]["xyz.myflow.ci.job"]
        self.api.objects["images"][item["Image"]]["RepoTags"] = ["mirror/ci-base:stable"]
        base = f"/v1.48/containers/{CID}"

        def finish(_):
            item["State"].update(Status="exited", Running=False)
            return 204, b""

        self.api.routes[("POST", base + "/kill?signal=SIGTERM")] = (204, b"")
        self.api.routes[("POST", base + "/kill?signal=SIGKILL")] = finish
        events = self.invoke("apply", "--profile", "runner")
        signals = [event for event in events if event["event"] == "signaled"]
        self.assertEqual([event["signal"] for event in signals], ["SIGTERM", "SIGKILL"])
        self.assertNotIn(CID, self.api.objects["containers"])
        self.assertEqual(set(self.api.objects["images"]), {item["Image"]})

    def test_worker_launch_refusal_releases_admission(self):
        dispatch = Path(shutil.which("ci-docker-maintenance")).resolve().parents[1] / "lib/installation/run.py"
        refused_devnull = """
import resource, runpy, subprocess, sys
popen = subprocess.Popen
def refuse_launch(*args, **kwargs):
    previous = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (0, previous[1]))
    try:
        return popen(*args, **kwargs)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, previous)
subprocess.Popen = refuse_launch
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        result = subprocess.run(
            [sys.executable, "-IB", "-c", refused_devnull, dispatch, *self.host, "apply"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(os.devnull, json.loads(result.stdout.splitlines()[-1])["message"])
        self.assertTrue(all(method == "GET" for method, _ in self.api.requests))
        self.assertIsNone(self.invoke("status")[0]["maintenance"])
        self.assert_admits_job_and_apply()

    def assert_admits_job_and_apply(self, env=None):
        policy = json.loads(self.policy.read_text())
        policy["pressure"] = {"reserve_bytes": 1}
        self.policy.write_text(json.dumps(policy))
        self.invoke(
            "job",
            "--participant",
            "test",
            "--wait",
            "1s",
            "--",
            "ci-docker-maintenance",
            "job-complete",
            env=env,
        )
        self.invoke("apply", "--wait", "1s", env=env)

    def test_interruption_during_worker_creation_keeps_admission_blocked(self):
        worker_pid = self.root / "worker.pid"
        adapter = Path(shutil.which("ci-docker-maintenance")).resolve()
        dispatch = adapter.parents[1] / "lib/installation/run.py"
        result = subprocess.run(
            [sys.executable, "-IB", Path(__file__).with_name("interrupt_job_launch.py"),
             worker_pid, dispatch, *self.host, "apply"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertGreater(int(worker_pid.read_text()), 0)
        self.assertEqual(self.invoke("status")[0]["maintenance"]["phase"], "uncertain")
        self.invoke("apply", "--wait", "1s", status=4)

    def test_interrupted_delete_requires_reconciliation(self):
        deleted, resume = threading.Event(), threading.Event()

        def hold_response(kind, identifier):
            if kind == "containers" and identifier == CID:
                deleted.set()
                resume.wait(10)

        self.api.after_remove = hold_response
        with subprocess.Popen(
            [*self.host, "apply"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as proc:
            try:
                self.assertTrue(
                    deleted.wait(8), "apply did not reach the Engine DELETE"
                )
                proc.send_signal(signal.SIGTERM)
            finally:
                resume.set()
            output, errors = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 6, (output, errors))
        record = self.invoke("status")[0]["maintenance"]
        self.assertIsNotNone(record)
        self.invoke("apply", "--wait", "1s", status=4)
        self.assertEqual(sum(m == "DELETE" for m, _ in self.api.requests), 1)
        self.reconcile(record, "worker exited and fixture completed the only DELETE")
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

    def test_uncertain_apply_retains_completed_actions_until_reconciliation(self):
        policy = json.loads(self.policy.read_text())
        policy["image_scope"] = {"ids": [DANGLING]}
        self.policy.write_text(json.dumps(policy))
        self.api.errors["images", DANGLING] = lambda: (200, {"unknown": True})
        self.invoke("apply", "--profile", "weekly", status=6)
        record = self.invoke("status")[0]["maintenance"]
        self.assertEqual(record["phase"], "uncertain")
        report = self.root / "gate" / f"worker-{record['id']}.jsonl"
        metadata = report.stat()
        self.assertEqual((metadata.st_uid, metadata.st_mode & 0o777), (0, 0o600))
        events = [json.loads(line) for line in report.read_text().splitlines()]
        self.assertTrue(all(e["run_id"] == record["id"] for e in events))
        self.assertTrue(any(e["event"] == "removed" and e["id"] == CID for e in events))
        self.assertNotIn(CID, self.api.objects["containers"])
        self.assertFalse(events[-1]["completion_known"])
        self.reconcile(record, "worker and daemon fixture drained", drained=False, status=2)
        self.assertTrue(report.is_file())
        self.invoke("apply", "--wait", "1s", status=4)
        self.reconcile(record, "worker and daemon fixture drained")
        self.assertFalse(report.exists())
        self.assertIsNone(self.invoke("status")[0]["maintenance"])

    def reconcile(self, record, observation, drained=True, status=0):
        evidence = self.root / "proof.json"
        evidence.write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    record_id=record["id"],
                    daemon_id="fixture-daemon",
                    observed_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    observer="fixture",
                    evidence=observation,
                    participants_drained=drained,
                    daemon_operations_complete=True,
                )
            )
        )
        self.invoke(
            "reconcile", "--record-id", record["id"], "--evidence", str(evidence), status=status
        )


if __name__ == "__main__":
    unittest.main()
