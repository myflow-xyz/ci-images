"""Only the five reviewed requests may reach the system service."""

import json
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import patch

from lib.maintenance import operations


class OperationsTests(unittest.TestCase):
    def test_only_fixed_requests_and_bounded_logs(self):
        for command in ("status", "schedule", "plan", "run", "logs 50", "logs 4 follow"):
            self.assertEqual(operations.parse_request(command), command.split())
        for command in (
            "",
            "install",
            "run --force",
            "start arbitrary",
            "plan --config /tmp/x",
            "logs 1 --unit=other",
            "logs -1",
            "logs 0",
            "logs 10001",
            "logs 1\nrun",
        ):
            with self.assertRaises(ValueError, msg=command):
                operations.parse_request(command)

    def test_install_is_local_and_never_a_socket_request(self):
        with patch("lib.installation.service.install") as setup, patch.object(socket, "socket") as sock:
            self.assertEqual(operations.main(["cleanup", "install"]), 0)
            setup.assert_called_once_with(None)
            sock.assert_not_called()

    def test_client_distinguishes_missing_service_and_denied_access(self):
        for error, message in [(PermissionError(), "denied"), (FileNotFoundError(), "installed")]:
            with (
                patch.object(socket.socket, "connect", side_effect=error),
                patch("sys.stderr.write") as output,
            ):
                self.assertNotEqual(operations.main(["cleanup", "status"]), 0)
                self.assertIn(message, str(output.call_args_list))

    def test_manual_execution_cannot_change_schedule(self):
        with patch.object(subprocess, "run") as command:
            command.return_value = subprocess.CompletedProcess(
                [], 4, stdout='{"event":"host_error","message":"busy"}\n'
            )
            code, lines = operations.maintenance("run")
        self.assertEqual(code, 4)
        self.assertIn("busy", "".join(lines))
        self.assertEqual(command.call_count, 1)
        adapter = Path(operations.__file__).resolve().parents[2] / "bin/ci-docker-maintenance"
        self.assertEqual(command.call_args.args[0][0], str(adapter))
        self.assertEqual(
            command.call_args.args[0][1:], ["apply", "--profile", "runner", "--wait", "1s"]
        )

    def test_unavailable_docker_records_a_failure_visible_in_status(self):
        for service_code, message in ((3, "Docker service inactive"), (0, "Docker socket is missing")):
            with (
                self.subTest(message=message),
                patch.object(operations, "read") as read,
                patch("pathlib.Path.is_socket", return_value=False),
                patch.object(operations, "maintenance", return_value=(0, [])) as maintenance,
                patch("builtins.print") as journal,
            ):
                read.return_value = subprocess.CompletedProcess([], service_code)
                code, lines = operations.run_cleanup("run")
                maintenance.assert_not_called()
                self.assertEqual(code, 3)
                journal.assert_called_once_with(lines[0], flush=True)
                event = json.loads(lines[0])
                self.assertEqual(event["event"], "host_error")
                self.assertEqual(event["message"], message)
                self.assertTrue(event["timestamp"])
                read.side_effect = [
                    subprocess.CompletedProcess([], 0, stdout='{"jobs":[],"maintenance":null}'),
                    subprocess.CompletedProcess([], 0, stdout=lines[0]),
                ]
                self.assertIn(message, operations.status()[1][-1])

    def test_schedule_never_infers_a_trigger_from_the_persistence_stamp(self):
        for state, last, expected in (
            ("active", "", "never"),
            ("inactive", "", "unavailable"),
            ("inactive", "Wed 2025-01-01 03:04:00 UTC", "Wed 2025-01-01 03:04:00 UTC"),
        ):
            with (
                self.subTest(state=state, last=last),
                patch.object(operations, "read") as read,
                patch("os.path.getmtime", return_value=1735689600),
            ):
                read.return_value = subprocess.CompletedProcess(
                    [], 0, stdout=f"UnitFileState=enabled\nActiveState={state}\n"
                    f"RandomizedDelayUSec=10min\nLastTriggerUSec={last}\n",
                )
                code, lines = operations.schedule()
                self.assertEqual(code, 0)
                self.assertIn("Last trigger: " + expected, lines)

    def test_missing_and_disabled_timer(self):
        with patch.object(operations, "read") as read:
            read.return_value = subprocess.CompletedProcess([], 1, stdout="LoadState=not-found\n")
            self.assertEqual(operations.schedule()[0], 1)
            read.return_value = subprocess.CompletedProcess(
                [],
                0,
                stdout="LoadState=loaded\nUnitFileState=disabled\nActiveState=inactive\n"
                "TimersCalendar={ OnCalendar=*-*-* 03:00:00 America/Los_Angeles ; next_elapse=never }\n"
                "RandomizedDelayUSec=10min\nLastTriggerUSec=\nNextElapseUSecRealtime=\n",
            )
            code, lines = operations.schedule()
        self.assertEqual(code, 0)
        self.assertIn("Timer: disabled, inactive", lines)
        self.assertIn("Last trigger: unavailable", lines)
        self.assertIn("Next trigger: none", lines)
        self.assertIn("03:00:00 America/Los_Angeles", lines[1])

    def test_preview_includes_cache_policy_without_host_settings(self):
        sample = '{"event":"cache_plan","age_candidates":3,"budget_may_remove_recent_records":true,"policy":"private"}\n'
        with patch.object(subprocess, "run") as command:
            command.return_value = subprocess.CompletedProcess([], 0, stdout=sample)
            code, lines = operations.maintenance("plan")
        self.assertEqual(code, 0)
        self.assertIn('"age_candidates": 3', lines[0])
        self.assertIn('"budget_may_remove_recent_records": true', lines[0])
        self.assertNotIn("private", lines[0])

    def test_runner_result_exposes_omitted_details(self):
        result = {"event": "result", "detail_limit_per_kind": 200, "details_omitted": {"containers": 3}}
        with patch.object(subprocess, "run") as command:
            command.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(result))
            _, lines = operations.maintenance("plan")
        self.assertEqual(json.loads(lines[-1]), result)

    def test_preview_uses_same_policy_and_reports_reasons(self):
        sample = '{"event":"decision","kind":"containers","reason":"protected"}\n'
        with patch.object(subprocess, "run") as command:
            command.return_value = subprocess.CompletedProcess([], 0, stdout=sample)
            code, lines = operations.maintenance("plan")
        self.assertEqual(code, 0)
        self.assertIn("protected", "".join(lines))
        self.assertEqual(
            command.call_args.args[0][1:], ["plan", "--profile", "runner", "--wait", "1s"]
        )
