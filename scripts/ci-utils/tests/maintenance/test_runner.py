"""The daily runner profile needs ownership, elapsed runtime and exclusive access."""

import copy
import datetime as dt
import unittest
from unittest.mock import Mock, patch

from lib.maintenance import cleanup
from lib.maintenance.engine import Engine, Failure
from lib.maintenance.policy import container_decision

from tests.maintenance.test_policy import CID, NOW, OLD, configured, container, image


def running():
    item = container()
    item["Config"]["Labels"]["xyz.myflow.ci.job"] = "b" * 32
    item["State"] = {
        "Status": "running",
        "StartedAt": OLD,
        "Running": True,
        "Paused": False,
        "Restarting": False,
    }
    item["Mounts"] = []
    item["HostConfig"].update(AutoRemove=False, RestartPolicy={"Name": "no"})
    return item


class RunnerTests(unittest.TestCase):
    def eligible(self, item):
        return container_decision(item, configured(), NOW, runner=True).eligible

    def test_strict_runtime_and_exclusions(self):
        self.assertFalse(container_decision(running(), configured(), NOW).eligible)
        for seconds in [0, 1, 86400, 86401]:
            obj = running()
            obj["State"]["StartedAt"] = (NOW - dt.timedelta(seconds=seconds)).isoformat()
            self.assertEqual(self.eligible(obj), seconds > 86400)
        for changes in [
            {"State": {"Status": "paused"}},
            {"State": {"StartedAt": "unknown"}},
            {"State": {"Restarting": True}},
            {"Config": {"Labels": {}}},
            {"Config": {"Labels": {"xyz.myflow.ci.ephemeral": "true"}}},
            {"HostConfig": {"RestartPolicy": {"Name": "always"}}},
            {
                "Config": {
                    "Labels": {
                        **running()["Config"]["Labels"],
                        "xyz.myflow.cleanup.protect": "true",
                    }
                }
            },
        ]:
            obj = running()
            for field, updated in changes.items():
                obj[field].update(updated)
            self.assertFalse(self.eligible(obj), changes)
        obj = running()
        obj["Name"] = "/buildx_buildkit_shared0"
        self.assertFalse(self.eligible(obj))
        obj = running()
        obj["HostConfig"]["AutoRemove"] = True
        obj["Mounts"] = [{"Type": "volume"}]
        self.assertFalse(self.eligible(obj))

    def test_overdue_exclusions_keep_the_reason(self):
        item = running()
        item["Config"]["Labels"] = {}
        report = cleanup.Report()
        report.cutoff = NOW
        report.context = {"profile": "runner"}
        report.emit = Mock()
        report.decision(
            "containers", item, container_decision(item, configured(), NOW, runner=True)
        )
        self.assertEqual(report.counts["containers.overdue-excluded"], 1)
        report.finish(0)
        decision = report.emit.call_args_list[0].kwargs
        self.assertTrue(decision["overdue"])
        self.assertEqual(decision["reason"], "unconfirmed-runner-owner")

    def test_known_producers_require_consistent_expired_labels(self):
        obj = running()
        obj["Name"] = "/pki-ci-111-222-1-history"
        labels = obj["Config"]["Labels"] = {
            "xyz.myflow.pki.ci.owner": obj["Name"][1:],
            "xyz.myflow.pki.ci.repository": "111",
            "xyz.myflow.pki.ci.expires-at": str(int(NOW.timestamp()) - 1),
        }
        self.assertTrue(self.eligible(obj))
        labels["xyz.myflow.pki.ci.repository"] = "112"
        self.assertFalse(self.eligible(obj))
        mfnet = {
            "org.myflow.mfnet.ci.owner": "myflow-xyz/network-infra/12/2/quality/single",
            "org.myflow.mfnet.ci.ttl-seconds": "3600",
        }
        labels.update(mfnet)
        self.assertFalse(self.eligible(obj))
        obj["Config"]["Labels"] = mfnet
        self.assertTrue(self.eligible(obj))
        mfnet["org.myflow.mfnet.ci.owner"] = "unknown"
        self.assertFalse(self.eligible(obj))

    def test_no_image_changes_even_with_otherwise_permissive_scope(self):
        for tags in ([], ["ghcr.io/myflow-xyz/ci-go:1"], ["ghcr.io/myflow-xyz/pki-ci-e2e:2026q4"]):
            obj = dict(image(), RepoTags=tags, RepoDigests=["mirror/other@sha256:" + "a" * 64])
            choice = cleanup.image_profile(obj, configured(), "runner", {"pressured": True})
            self.assertFalse(choice.eligible)

    def execute(self, items, guard=None, *, initial=None, **policy):
        inv = Mock()
        inv.policy = configured(expected_daemon_id="example", **policy)
        inv.objects = {"containers": [initial or running()], "networks": [], "images": []}
        inv.inspect.side_effect = items
        inv.engine = self.engine
        report = cleanup.Report()
        report.emit = Mock()
        cleanup.apply(inv, Mock(), guard or Mock(), NOW, "runner", report)

    def setUp(self):
        self.engine = Engine("unix:///unused")
        self.engine.verified = True
        self.engine.preflight = Mock()
        self.engine._request = Mock(return_value=None)

    def test_signal_also_requires_configured_creation_age(self):
        item = running()
        item["HostConfig"]["AutoRemove"] = True
        item["State"]["StartedAt"] = (NOW - dt.timedelta(hours=25)).isoformat()
        for hours in (25, 72):
            item["Created"] = (NOW - dt.timedelta(hours=hours)).isoformat()
            self.execute([item, None], initial=item, container_min_age="72h")
            self.engine._request.assert_not_called()

        item["Created"] = (NOW - dt.timedelta(hours=72, seconds=1)).isoformat()
        self.execute([item, None], initial=item, container_min_age="72h")
        self.engine._request.assert_called_once()
        self.assertIn("signal=SIGTERM", self.engine._request.call_args.args[1])

    def test_signal_then_confirm_exit_and_remove_without_volumes(self):
        stopped = running()
        stopped["State"].update(Status="exited", Running=False)
        self.execute([running(), stopped])
        self.assertEqual(
            [call.args[:2] for call in self.engine._request.call_args_list],
            [
                ("POST", f"/v1.48/containers/{CID}/kill?signal=SIGTERM"),
                ("DELETE", f"/v1.48/containers/{CID}?force=false&v=false"),
            ],
        )

    def test_exclusions_do_not_hide_runner_targets_or_mutations(self):
        excluded = [dict(container(), Id=f"{i:064x}") for i in range(200)]
        item, stopped = running(), running()
        stopped["State"].update(Status="exited", Running=False)
        inv = Mock(engine=self.engine, policy=configured(expected_daemon_id="example"))
        inv.objects = {"containers": [*excluded, item], "networks": [], "images": []}
        inv.references.return_value = (set(), set())
        inv.inspect.side_effect = [item, stopped]
        for mode in ("plan", "apply"):
            with self.subTest(mode=mode):
                report = cleanup.Report()
                report.context = {"profile": "runner", "mode": mode}
                report.emit = Mock()
                if mode == "plan":
                    cleanup.plan(inv, NOW, "runner", report)
                else:
                    cleanup.apply(inv, Mock(), Mock(), NOW, "runner", report)
                report.finish(0)
                calls = report.emit.call_args_list
                details = [c for c in calls if c.kwargs.get("kind") == "containers"]
                expected = ["decision"] if mode == "plan" else ["decision", "signaled", "removed"]
                self.assertEqual([c.args[0] for c in details if c.kwargs["id"] == CID], expected)
                self.assertEqual(len(details), 200)
                self.assertEqual(calls[-1].kwargs["details_omitted"]["containers"], len(expected))

    def test_runner_defers_a_stop_if_its_outcome_would_not_fit(self):
        inv = Mock(engine=self.engine, policy=configured(expected_daemon_id="example"))
        first, second = running(), dict(running(), Id="a" * 64)
        stopped = running()
        stopped["State"].update(Status="exited", Running=False)
        inv.objects = {"containers": [first, second], "networks": [], "images": []}
        inv.inspect.side_effect = [first, stopped, second, None]
        report = cleanup.Report()
        report.context = {"profile": "runner", "mode": "apply"}
        report.emit = Mock()
        with patch.object(cleanup, "DETAIL_LIMIT", 5), self.assertRaises(Failure) as failed:
            cleanup.apply(inv, Mock(), Mock(), NOW, "runner", report)
        self.assertEqual(failed.exception.code, 5)
        self.assertEqual(self.engine._request.call_count, 2)
        self.assertTrue(all(CID in c.args[1] for c in self.engine._request.call_args_list))
        self.assertEqual(report.counts["reasons.detail-limit"], 1)

    def test_changed_identity_or_lost_admission_prevents_mutation(self):
        for key in ["StartedAt", "owner", "mount"]:
            changed = copy.deepcopy(running())
            if key == "owner":
                changed["Config"]["Labels"]["xyz.myflow.ci.job"] = "c" * 32
            elif key == "mount":
                changed["Mounts"] = [{"Type": "bind"}]
            else:
                changed["State"][key] = "2026-08-02T01:00:00Z"
            self.execute([changed])
            self.engine._request.assert_not_called()
        guard = Mock()
        guard.check.side_effect = [None, None, Failure(4, "job present")]
        with self.assertRaises(Failure):
            self.execute([running()], guard)
        self.engine._request.assert_not_called()

    def test_changed_mount_source_after_signal_prevents_removal(self):
        item = running()
        item["Mounts"] = [{"Type": "bind", "Source": "/job", "Destination": "/work"}]
        stopped = copy.deepcopy(item)
        stopped["State"].update(Status="exited", Running=False)
        stopped["Mounts"][0]["Source"] = "/other"
        self.execute([item, stopped], initial=item)
        self.engine._request.assert_called_once()
        self.assertIn("signal=SIGTERM", self.engine._request.call_args.args[1])

    def test_survivor_is_reported_without_force_when_mounts_reorder(self):
        item = running()
        item["Mounts"] = [
            {"Type": "bind", "Source": "/job", "Destination": "/work"},
            {"Type": "tmpfs", "Destination": "/tmp"},
        ]
        reordered = dict(item, Mounts=item["Mounts"][::-1])
        with patch("lib.maintenance.cleanup.GRACE_SECONDS", 0, create=True):
            with self.assertRaisesRegex(Failure, "still running") as failed:
                self.execute([item, reordered], initial=item)
            self.assertEqual(failed.exception.code, 5)
        self.assertEqual(self.engine._request.call_count, 1)
        self.assertIn("signal=SIGTERM", self.engine._request.call_args.args[1])
