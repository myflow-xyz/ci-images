"""Runner CLI and fixed requests served on a systemd Accept=yes Unix socket."""

import argparse
import json
import os
import pwd
import re
import selectors
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

SOCKET = "/run/ci-ops-cleanup.sock"
ADAPTER = str(Path(__file__).resolve().parents[2] / "bin/ci-docker-maintenance")
TIMER = "ci-docker-maintenance-daily.timer"
JOURNAL = [
    "/usr/bin/journalctl",
    "--quiet",
    "--no-pager",
    "--output=cat",
    "_UID=0",
    "SYSLOG_IDENTIFIER=ci-utils-cleanup",
]
ACTIONS = {
    "status": "Show current activity and the last result",
    "schedule": "Show the daily timer and next trigger",
    "logs": "Read cleanup logs",
    "plan": "Preview without deleting",
    "run": "Run the guarded daily cleanup once",
}


def parse_request(request):
    if request in ("status", "schedule", "plan", "run"):
        return [request]
    if re.fullmatch(r"logs (?:[1-9][0-9]{0,3}|10000)(?: follow)?", request):
        return request.split()
    raise ValueError("invalid cleanup request")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ci-ops")
    cleanup = parser.add_subparsers(dest="resource").add_parser(
        "cleanup", help="Daily Docker maintenance"
    )
    actions = cleanup.add_subparsers(dest="action")
    setup = actions.add_parser(
        "install",
        help="Configure the local Debian service as root",
        description="Use the installed system-wide ci-utils release to configure daily cleanup as root.",
        allow_abbrev=False,
    )
    setup.add_argument("--require-version", metavar="X.Y.Z", help="Require this installed release")
    for name, description in ACTIONS.items():
        command = actions.add_parser(
            name, help=description, description=description, allow_abbrev=False
        )
        if name == "logs":
            command.add_argument("--lines", type=int, default=50, help="1 to 10000 entries")
            command.add_argument("--follow", action="store_true", help="Stream new entries")
    args = parser.parse_args(argv)
    if not getattr(args, "action", None):
        (cleanup if args.resource else parser).print_help()
        return 0
    if args.action == "install":
        # Installation is local. The socket accepts only the five runner operations.
        from lib.installation.service import install

        install(args.require_version)
        return 0
    request = args.action
    if request == "logs":
        if not 1 <= args.lines <= 10000:
            parser.error("--lines must be between 1 and 10000")
        request += f" {args.lines}" + (" follow" if args.follow else "")
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(SOCKET)
            client.sendall((request + "\n").encode())
            client.settimeout(None if getattr(args, "follow", False) else 2400)
            with client.makefile("rb") as reply:
                for line in reply:
                    if line.startswith(b"exit "):
                        return int(line[5:])
                    if not line.startswith(b">"):
                        raise ValueError("invalid service response")
                    print(line[1:].decode().rstrip("\n"), flush=True)
            raise OSError("service disconnected before completion")
    except KeyboardInterrupt:
        if args.action == "run":
            print("Request interrupted. Check cleanup status before retrying.", file=sys.stderr)
        return 130
    except FileNotFoundError:
        print("ci-ops: cleanup service is not installed or its socket is inactive", file=sys.stderr)
    except PermissionError:
        print("ci-ops: cleanup access denied for this account", file=sys.stderr)
    except (ValueError, OSError) as error:
        print(f"ci-ops: {error}. Check cleanup status before retrying.", file=sys.stderr)
    return 1


def maintenance(action):
    operation = {"run": "apply", "plan": "plan"}[action]
    result = subprocess.run(
        [ADAPTER, operation, "--profile", "runner", "--wait", "1s"],
        stdout=subprocess.PIPE,
        text=True,
        timeout=2100,
        check=False,
    )
    # Keep host configuration and the private job records out of runner output.
    lines = []
    for line in result.stdout.splitlines():
        record = json.loads(line)
        if record["event"] in (
            "decision",
            "cache",
            "cache_plan",
            "cache_stage",
            "cache_budget",
            "skip",
            "removed",
            "signaled",
            "result",
            "host_error",
            "error",
        ):
            fields = (
                "timestamp",
                "event",
                "run_id",
                "kind",
                "id",
                "outcome",
                "reason",
                "signal",
                "overdue",
                "builder",
                "mode",
                "age_candidates",
                "indeterminate_last_use",
                "budget_target_bytes",
                "budget_may_remove_recent_records",
                "exact_native_candidates",
                "stage",
                "submitted_candidates",
                "target_met",
                "remaining_bytes",
                "target_bytes",
                "message",
                "status",
                "counts",
                "detail_limit_per_kind",
                "details_omitted",
                "exit_code",
            )
            lines.append(json.dumps({key: record[key] for key in fields if key in record}))
    if not lines:
        return 6, ['{"event": "host_error", "message": "No cleanup result. Check admission."}']
    return result.returncode, lines


def read(command):
    return subprocess.run(command, capture_output=True, text=True, timeout=15, check=False)


def schedule():
    result = read(
        [
            "/usr/bin/systemctl",
            "show",
            TIMER,
            "--no-pager",
            (
                "--property=LoadState,UnitFileState,ActiveState,TimersCalendar,"
                "LastTriggerUSec,NextElapseUSecRealtime,RandomizedDelayUSec"
            ),
        ]
    )
    if "LoadState=not-found" in result.stdout:
        return 1, ["Daily cleanup timer is not installed"]
    if result.returncode:
        return 1, ["Cannot read the daily timer"]
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines())
    calendar = fields.get("TimersCalendar", "").split(" ;", 1)[0].removeprefix("{ OnCalendar=")
    last = fields.get("LastTriggerUSec")
    if not last:
        # A persistent timer gets a stamp on first activation, before it fires.
        last = "never" if fields["ActiveState"] == "active" else "unavailable"
    return 0, [
        f"Timer: {fields['UnitFileState']}, {fields['ActiveState']}",
        f"Schedule: {calendar} (jitter up to {fields['RandomizedDelayUSec']})",
        "Last trigger: " + last,
        "Next trigger: " + (fields.get("NextElapseUSecRealtime") or "none"),
    ]


def status():
    gate = read([ADAPTER, "status"])
    if gate.returncode:
        return gate.returncode, ["Cannot read the cleanup gate", gate.stdout.strip()]
    state = json.loads(gate.stdout)
    jobs = state["jobs"]
    pending = sum(job["phase"] == "uncertain" or not job["process_lock_held"] for job in jobs)
    activity = (state["maintenance"] or {}).get("phase", "idle")
    last = read([*JOURNAL, "--grep", '"event": "(result|host_error)"', "-n", "1"])
    summary = "unavailable" if last.stderr else "none"
    if last.stdout.strip():
        event = json.loads(last.stdout)
        summary = " ".join(
            [
                event.get("timestamp", ""),
                event.get("status", event.get("message", "")),
                json.dumps(event.get("counts", {})),
            ]
        ).strip()
    return 0, [
        f"Cleanup installed, maintenance {activity}, jobs {len(jobs)}, unresolved jobs {pending}",
        "Last result: " + summary,
    ]


def logs(client, count, follow):
    command = [*JOURNAL, "-n", count]
    if follow:
        command.append("--follow")
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(client, selectors.EVENT_READ)
                selector.register(child.stdout, selectors.EVENT_READ)
                buffer = b""
                received = False
                while True:
                    for key, _ in selector.select():
                        if key.fileobj is client:
                            return 1
                        data = os.read(child.stdout.fileno(), 65536)
                        if not data:
                            if buffer:
                                client.sendall(b">" + buffer + b"\n")
                            code = child.wait(timeout=5)
                            if not received and code == 0:
                                client.sendall(b">No cleanup entries.\n")
                            return code
                        received = True
                        *lines, buffer = (buffer + data).split(b"\n")
                        for line in lines:
                            client.sendall(b">" + line + b"\n")
        finally:
            if child.poll() is None:
                child.terminate()


def run_cleanup(action):
    # Check here so a missed run reaches the same journal as a completed one.
    error = None
    if read(["/usr/bin/systemctl", "is-active", "--quiet", "docker.service"]).returncode:
        error = "Docker service inactive"
    elif not Path("/var/run/docker.sock").is_socket():
        error = "Docker socket is missing"
    if error:
        event = {
            "event": "host_error",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "message": error,
            "exit_code": 3,
        }
        result = 3, [json.dumps(event)]
    else:
        result = maintenance(action)
    if action == "run":
        for line in result[1]:
            print(line, flush=True)
    return result


def serve(client):
    client.settimeout(10)
    _, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != pwd.getpwnam("ci-runner").pw_uid:
        raise PermissionError("cleanup access denied")
    with client.makefile("rb") as stream:
        data = stream.readline(65)
    if not data.endswith(b"\n"):
        raise ValueError("incomplete cleanup request")
    request = parse_request(data[:-1].decode("ascii"))
    action = request[0]
    if action == "logs":
        return logs(client, request[1], len(request) == 3)
    if action == "status":
        code, lines = status()
    elif action == "schedule":
        code, lines = schedule()
    else:
        code, lines = run_cleanup(action)
    for line in lines:
        client.sendall((">" + line + "\n").encode())
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["scheduled"]:
        sys.exit(run_cleanup("run")[0])
    with socket.socket(fileno=0) as connection:
        try:
            result = serve(connection)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            connection.sendall(f">Cleanup request failed: {error}\n".encode())
            result = 1
        connection.sendall(f"exit {result}\n".encode())
