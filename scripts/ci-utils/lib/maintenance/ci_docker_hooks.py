"""Native GitHub runner hooks and admission for the shared cache directories."""

import contextlib
import fcntl
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path("/opt/actions-runner/workspace")
PROC = Path("/proc")
PRIVATE = Path("/usr/local/libexec/ci-utils")
JOBS = Path("/var/lib/ci-utils/runner-jobs")
HOOKS = {
    "ACTIONS_RUNNER_HOOK_JOB_STARTED": "runner-start.sh",
    "ACTIONS_RUNNER_HOOK_JOB_COMPLETED": "runner-complete.sh",
}


def services(workspace, private, *, installing=False):
    """Require a one-to-one match between installed runners and systemd services."""
    expected = {}
    for runner in workspace.iterdir():
        if not runner.is_dir():
            continue
        if runner.is_symlink():
            return {}
        descriptor = os.open(runner / ".service", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            name = source.read(512).decode("ascii").strip()
        if not re.fullmatch(r"actions\.runner\.[a-zA-Z0-9_.-]+\.service", name) or name in expected:
            return {}
        expected[name] = runner
        # Runner.Listener applies these literal assignments after inheriting systemd's environment.
        try:
            descriptor = os.open(runner / ".env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(descriptor, "rb") as source:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return {}
            data = source.read(65537)
        if len(data) > 65536:
            return {}
        for line in data.decode("utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            if separator and key in HOOKS and value != str(private / HOOKS[key]):
                return {}
    if not expected:
        return {}
    properties = "Id,User,WorkingDirectory,ActiveState,InvocationID,Environment,EnvironmentFiles"
    result = subprocess.run(
        [
            "/usr/bin/systemctl",
            "show",
            "--all",
            "--property=" + properties,
            "actions.runner.*.service",
            *expected,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    units = {}
    for block in result.stdout.strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines())
        name = fields["Id"]
        if (
            name not in expected
            or fields["WorkingDirectory"] != str(expected[name])
            or fields["User"] != "ci-runner"
            or fields.get("EnvironmentFiles")
        ):
            return {}
        variables = dict(pair.split("=", 1) for pair in shlex.split(fields.get("Environment", "")))
        for key, filename in HOOKS.items():
            if (not installing or key in variables) and variables.get(key) != str(private / filename):
                return {}
        invocation = fields.get("InvocationID", "")
        if not installing and (
            fields["ActiveState"] != "active" or not re.fullmatch("[0-9a-f]{32}", invocation)
        ):
            return {}
        units[name] = invocation
    return units if units.keys() == expected.keys() else {}


def notify(action):
    """GitHub runs each hook in a fresh shell under the same per-job Runner.Worker."""
    invocation = os.getenv("INVOCATION_ID", "")
    pid = os.getppid()
    fd = os.open(JOBS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Publish before the start hook returns, or wait for an ongoing eviction.
        fcntl.flock(fd, fcntl.LOCK_SH)
        marker = JOBS / f"{invocation}.{pid}.active"
        if (
            not re.fullmatch("[0-9a-f]{32}", invocation)
            or (PROC / str(pid) / "comm").read_text().strip() != "Runner.Worker"
        ):
            (JOBS / "unverified.active").touch(exist_ok=True)
        elif any(os.getenv(key) != str(PRIVATE / filename) for key, filename in HOOKS.items()):
            # A single managed hook cannot attest to a complete job lifecycle.
            # Revoke only this invocation's readiness. Keep any active jobs.
            (JOBS / f"{invocation}.ready").unlink(missing_ok=True)
        elif action == "start":
            marker.touch(exist_ok=False)
        elif action == "complete":
            try:
                marker.replace(JOBS / f"{invocation}.ready")
            except FileNotFoundError:
                (JOBS / "unverified.active").touch(exist_ok=True)
    finally:
        os.close(fd)


def _blocked(fd):
    units = services(WORKSPACE, PRIVATE)
    if not units:
        return "uncoordinated-jobs"
    records = set(os.listdir(fd))
    if any(name.endswith(".active") for name in records):
        return "runner-busy"
    if any(f"{invocation}.ready" not in records for invocation in units.values()):
        return "hooks-pending"
    # Completion hooks run before the job process exits. Include the teardown
    # interval and reject listeners outside the set of known services.
    listeners = 0
    for process in PROC.iterdir():
        if process.name.isdecimal():
            try:
                name = (process / "comm").read_text().strip()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if name == "Runner.Worker":
                return "runner-busy"
            if name == "Runner.Listener":
                listeners += 1
    return None if listeners == len(units) else "uncoordinated-jobs"


@contextlib.contextmanager
def cache_window(*, preview=False):
    """Nested inside the maintenance lease. Only file eviction delays new jobs."""
    fd = None
    try:
        try:
            fd = os.open(JOBS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fcntl.flock(fd, (fcntl.LOCK_SH if preview else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            reason = _blocked(fd)
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            reason = "uncoordinated-jobs"
        yield reason
    finally:
        if fd is not None:
            os.close(fd)


if __name__ == "__main__":
    notify(sys.argv[1])
