"""Configure the Debian timer and ci-runner socket from the installed system release."""

import configparser
import contextlib
import fcntl
import grp
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from lib.installation.activate import verify_release
from lib.maintenance.ci_docker_gate import Gate, GateError
from lib.maintenance.ci_docker_maintenance import load_settings, trusted_path
from lib.maintenance.operations import TIMER

PREFIX = Path("/usr/local")
UNITS = Path("/etc/systemd/system")
SOCKET = "ci-ops-cleanup.socket"
SETTINGS = "/etc/ci-utils/host.json"
MARKER = "# Installed by ci-utils --daily-cleanup\n"
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C"}


def check_settings(settings):
    if settings["gate_directory"] != "/var/lib/ci-utils/gate":
        raise ValueError("the packaged service requires /var/lib/ci-utils/gate")
    if any(
        "REPLACE_WITH" in value
        for value in [settings["admission_evidence"], *settings["participants"]]
    ):
        raise ValueError("review all daemon participants and job lifecycle evidence")


def run(*args, check=True):
    result = subprocess.run(args, env=ENV, text=True, capture_output=True, timeout=180, check=False)
    if check and result.returncode:
        raise ValueError(f"{args[0]} failed: {(result.stderr or result.stdout).strip()[-600:]}")
    return result


@contextlib.contextmanager
def rollback_files():
    with contextlib.ExitStack() as staging:
        changed = []

        def replace(source, path):
            backup = None
            if os.path.lexists(path):
                # Retain the original inode, including ownership and access controls.
                directory = staging.enter_context(tempfile.TemporaryDirectory(dir=path.parent))
                backup = Path(directory) / "original"
                os.link(path, backup, follow_symlinks=False)
            os.replace(source, path)
            changed.append((path, backup))

        try:
            yield replace
        except BaseException:
            for path, backup in reversed(changed):
                if backup is not None:
                    os.replace(backup, path)
                else:
                    path.unlink(missing_ok=True)
            if changed:
                run("systemctl", "daemon-reload", check=False)
            raise


def prepare(bundle, settings, gate, staging):
    check_settings(settings)
    if not {"ID=debian", 'ID="debian"'}.intersection(
        Path("/etc/os-release").read_text().splitlines()
    ):
        raise ValueError("daily cleanup requires Debian")
    account = pwd.getpwnam("ci-runner")
    group = settings["job_gid"]
    if (
        account.pw_uid == 0
        or group == 0
        or grp.getgrnam("ci-runner").gr_gid != account.pw_gid
        or group not in os.getgrouplist("ci-runner", account.pw_gid)
    ):
        raise ValueError("ci-runner needs its private group and the reviewed job group")
    for path in (
        "/usr/bin/python3",
        "/usr/bin/journalctl",
        "/usr/bin/systemd-run",
        "/usr/bin/systemd-analyze",
        "/usr/bin/systemctl",
        "/usr/sbin/runuser",
    ):
        if not os.access(path, os.X_OK):
            raise ValueError(f"missing service prerequisite: {path}")
    if run("systemctl", "is-active", "--quiet", "docker.service", check=False).returncode:
        raise ValueError("Docker must already be active")
    if not Path("/var/run/docker.sock").is_socket():
        raise ValueError("Docker socket is missing")
    if gate.directory.exists():
        state = gate.status()
        if state["jobs"] or state["maintenance"]:
            raise ValueError("drain jobs and reconcile maintenance before installation")
        if gate.directory.stat().st_gid != group:
            raise ValueError("gate group does not match job_gid")

    return render_units(bundle, group, staging)


def render_units(bundle, group, staging):
    rendered = staging / "units"
    rendered.mkdir()
    units = {}
    for name in (SOCKET, "ci-ops-cleanup@.service", TIMER, "ci-docker-maintenance-daily.service"):
        path = UNITS / name
        if os.path.lexists(path):
            trusted_path(path)
            if not path.read_text().startswith(MARKER):
                raise ValueError(f"refusing to replace unmanaged {name}")
        template = rendered / name
        source = trusted_path(bundle / "systemd" / name).read_text()
        source = source.replace("REPLACE_WITH_JOB_GID", str(group))
        template.write_text(MARKER + source.replace("REPLACE_WITH_RELEASE", str(bundle)))
        if not path.exists() and name in (SOCKET, TIMER):
            existing = run(
                "systemctl", "show", name, "--property=LoadState", "--value", check=False
            )
            if existing.stdout.strip() != "not-found":
                raise ValueError(f"unmanaged unit already loaded: {name}")
        units[path] = template
    verify = run("systemd-analyze", "verify", *units.values())
    if "ignoring" in verify.stderr.lower() or "unknown" in verify.stderr.lower():
        raise ValueError(verify.stderr)
    return units


def check_worker(bundle, settings, gate, staging):
    # Check the installed worker with the same restrictions as the daily service.
    unit = configparser.ConfigParser(interpolation=None)
    unit.read(staging / "units/ci-docker-maintenance-daily.service")
    properties = []
    for key in (
        "SupplementaryGroups",
        "NoNewPrivileges",
        "CapabilityBoundingSet",
        "ProtectSystem",
        "ProtectHome",
        "PrivateTmp",
        "RestrictAddressFamilies",
        "UMask",
        "MemoryMax",
        "TasksMax",
        "ReadWritePaths",
    ):
        properties.append(f"--property={key}={unit['Service'][key]}")
    path = SETTINGS
    if not gate.directory.exists():
        temporary = Gate(staging / "gate")
        temporary.initialize(settings["job_gid"])
        path = staging / "host.json"
        path.write_text(json.dumps(dict(settings, gate_directory=str(temporary.directory))))
        properties.append(f"--property=ReadWritePaths={staging}")
    run(
        "systemd-run",
        "--quiet",
        "--collect",
        "--wait",
        "--pipe",
        *properties,
        "--property=RuntimeMaxSec=150",
        "/usr/bin/python3",
        "-IB",
        bundle / "lib/installation/run.py",
        "ci-docker-maintenance",
        "--config",
        path,
        "check",
        "--profile",
        "runner",
    )


def remove_unused_gate(gate):
    # Preserve jobs or recovery evidence if a participant entered during setup.
    state = gate.status()
    if not (
        state["jobs"] or state["maintenance"] or any((gate.directory / "reconciliations").iterdir())
    ):
        shutil.rmtree(gate.directory)


@contextlib.contextmanager
def termination_checks():
    # Let the current bounded command finish before unwinding its changes.
    pending = None

    def request_stop(signum, frame):
        nonlocal pending
        pending = signal.Signals(signum).name

    def check():
        if pending:
            raise InterruptedError(f"installation interrupted by {pending}")

    with contextlib.ExitStack() as handlers:
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            previous = signal.signal(signum, request_stop)
            handlers.callback(signal.signal, signum, previous)
        yield check


@contextlib.contextmanager
def activate_units(prefix, new, check_cancelled):
    # Stop new units while systemd can still read the socket's RemoveOnStop setting.
    with contextlib.ExitStack() as rollback:
        def enable(name):
            if name in new:
                rollback.callback(run, "systemctl", "disable", "--now", name, check=False)
                run("systemctl", "enable", "--now", name)

        check_cancelled()
        enable(SOCKET)
        # Exercise peer credentials and restricted access, never apply.
        for action in ("status", "schedule", "logs", "plan"):
            check_cancelled()
            run(
                "/usr/sbin/runuser",
                "-u",
                "ci-runner",
                "--",
                prefix / "bin/ci-ops",
                "cleanup",
                action,
            )
        check_cancelled()
        enable(TIMER)
        yield
        rollback.pop_all()


def installed_release(private, required_version):
    bundle = Path(__file__).resolve().parents[2]
    current = private / "current"
    if not current.is_symlink() or current.resolve() != bundle or bundle.parent != private / "releases":
        raise ValueError("install ci-utils system-wide in /usr/local first")
    digest = trusted_path(bundle / "lib/archive.sha256").read_text().strip()
    version, _, suffix = bundle.name.partition("-")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not (
        re.fullmatch(r"[a-f0-9]{64}", digest) and suffix == digest
    ):
        raise ValueError("installed release version or digest does not match its directory")
    if required_version is not None and version != required_version:
        raise ValueError(f"installed ci-utils version is {version}, expected {required_version}")
    arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}[os.uname().machine]
    for path in (
        "lib/build.json",
        "lib/installation/run.py",
        "lib/maintenance/operations.py",
        "lib/maintenance/ci-buildkit-probe",
    ):
        trusted_path(bundle / path)
    verify_release(bundle, version, arch)
    public = trusted_path(PREFIX / "bin", directory=True)
    for name in ("ci-utils", "ci-ops", "ci-docker-maintenance"):
        entry = trusted_path(bundle / "bin" / name)
        if (public / name).resolve() != entry or not os.access(entry, os.X_OK):
            raise ValueError(f"reinstall system-wide ci-utils to restore {public / name}")
    return bundle, version, arch, digest


def configure(required_version=None):
    if os.geteuid() != 0:
        raise ValueError("daily service setup requires a Debian administrator")
    private = trusted_path(PREFIX / "libexec/ci-utils", directory=True)
    lock = os.open(private, os.O_RDONLY | os.O_DIRECTORY)
    # Direct ci-ops installs must create trusted files even without install.sh.
    previous_umask = os.umask(0o022)
    try:
        # Use the same lock as CLI activation. Never switch the installed tools here.
        fcntl.flock(lock, fcntl.LOCK_EX)
        bundle, version, arch, digest = installed_release(private, required_version)
        trusted_path(UNITS, directory=True)
        settings, policy = load_settings(SETTINGS)
        if policy["endpoint"] != "unix:///var/run/docker.sock":
            raise ValueError("the packaged service requires unix:///var/run/docker.sock")
        gate = Gate(settings["gate_directory"])
        with tempfile.TemporaryDirectory(dir="/run") as work:
            staging = Path(work)
            units = prepare(bundle, settings, gate, staging)
            check_worker(bundle, settings, gate, staging)
            install_units(units, gate, settings["job_gid"], policy["expected_daemon_id"], digest)
    finally:
        os.umask(previous_umask)
        os.close(lock)
    print(f"Configured daily cleanup for ci-runner using installed ci-utils {version} (linux/{arch}).")


def install_units(units, gate, group, daemon, digest):
    new = [name for name in (SOCKET, TIMER) if not (UNITS / name).exists()]
    if not (UNITS / SOCKET).exists() and os.path.lexists("/run/ci-ops-cleanup.sock"):
        raise ValueError("refusing to replace an existing cleanup socket")
    # Only a repeat install can preserve a stopped socket without live runner checks.
    preserve_stopped_socket = not new and run(
        "systemctl", "show", SOCKET, "--property=ActiveState", "--value"
    ).stdout.strip() == "inactive"
    new_gate = not gate.directory.exists()
    if new_gate:
        # Publish a fully initialized gate, never a half-built set of locks.
        with tempfile.TemporaryDirectory(dir=gate.directory.parent) as temp:
            staged = Gate(Path(temp) / "gate")
            staged.initialize(group)
            staged.directory.rename(gate.directory)
    try:
        # Commit files and units only after the gate has finalized the lease.
        with termination_checks() as check_cancelled, contextlib.ExitStack() as installation:
            with gate.maintenance(daemon, digest, 1) as lease:
                try:
                    check_cancelled()
                    # Retain the activity lock through rollback even if the final sync fails.
                    installation.callback(os.close, os.dup(lease.descriptor))
                    replace = installation.enter_context(rollback_files())
                    for path, template in units.items():
                        with tempfile.TemporaryDirectory(dir=UNITS) as staging:
                            target = Path(staging) / path.name
                            shutil.copyfile(template, target)
                            replace(target, path)
                    check_cancelled()
                    run("systemctl", "daemon-reload")
                    if not preserve_stopped_socket:
                        installation.enter_context(activate_units(PREFIX, new, check_cancelled))
                finally:
                    lease.complete()
            check_cancelled()
    except BaseException:
        if new_gate:
            remove_unused_gate(gate)
        raise
    if preserve_stopped_socket:
        print("The cleanup socket remains stopped. Skipped live ci-runner access checks.")
    else:
        print("Check the timer with ci-ops cleanup schedule.")


def install(required_version):
    try:
        configure(required_version)
    except (OSError, KeyError, ValueError, GateError, subprocess.SubprocessError) as error:
        raise SystemExit(f"ci-utils: daily service setup failed: {error}") from error
