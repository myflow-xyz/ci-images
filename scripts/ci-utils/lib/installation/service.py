"""Install the Debian timer and the fixed ci-runner socket with a verified release."""

import configparser
import contextlib
import grp
import json
import os
import pwd
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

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
def rollback_files(paths, release):
    new_release = not release.exists()
    with tempfile.TemporaryDirectory() as tmp:
        backups = {}
        for path in paths:
            backup = Path(tmp) / str(len(backups))
            if os.path.lexists(path):
                shutil.copy2(path, backup, follow_symlinks=False)
            backups[path] = backup
        try:
            yield
        except BaseException:
            for path, backup in reversed(list(backups.items())):
                if os.path.lexists(backup):
                    with tempfile.TemporaryDirectory(dir=path.parent) as root:
                        target = Path(root) / "restore"
                        shutil.copy2(backup, target, follow_symlinks=False)
                        os.replace(target, path)
                else:
                    path.unlink(missing_ok=True)
            # Never delete a release if restoring the previous selection failed.
            if new_release:
                shutil.rmtree(release, ignore_errors=True)
            run("systemctl", "daemon-reload", check=False)
            raise


def prepare(bundle, settings, gate):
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

    rendered = bundle.parent / "units"
    rendered.mkdir()
    units = {}
    for name in (SOCKET, "ci-ops-cleanup@.service", TIMER, "ci-docker-maintenance-daily.service"):
        path = UNITS / name
        if os.path.lexists(path):
            trusted_path(path)
            if not path.read_text().startswith(MARKER):
                raise ValueError(f"refusing to replace unmanaged {name}")
        template = rendered / name
        source = (bundle / "systemd" / name).read_text()
        template.write_text(MARKER + source.replace("REPLACE_WITH_JOB_GID", str(group)))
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


def check_worker(bundle, settings, gate, install_dir):
    # Use the packaged restrictions on the staged worker, before switching current.
    unit = configparser.ConfigParser(interpolation=None)
    unit.read(bundle.parent / "units/ci-docker-maintenance-daily.service")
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
        staging = bundle.parent
        temporary = Gate(staging / "gate")
        temporary.initialize(settings["job_gid"])
        path = staging / "host.json"
        path.write_text(json.dumps(dict(settings, gate_directory=str(temporary.directory))))
        properties.append(f"--property=ReadWritePaths={staging}")
    # Debian can mount /run noexec. Keep the probe with its worker on the install filesystem.
    with tempfile.TemporaryDirectory(dir=trusted_path(install_dir, directory=True)) as temp:
        library = shutil.copytree(bundle / "lib", Path(temp) / "lib")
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
            library / "installation/run.py",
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


def configure(activate, prefix, version, arch, digest):
    bundle = Path(__file__).resolve().parents[2]
    private = prefix / "libexec/ci-utils"
    release = private / "releases" / f"{version}-{digest}"
    if prefix != PREFIX or os.geteuid() != 0:
        raise ValueError("daily service requires administrator installation in /usr/local")
    for path in (
        prefix,
        prefix / "bin",
        prefix / "libexec",
        private,
        private / "releases",
        release,
        UNITS,
    ):
        if os.path.lexists(path):
            trusted_path(path, directory=True)
            if not os.access(path, os.W_OK):
                raise ValueError(f"cannot write {path}")
    settings, policy = load_settings(SETTINGS)
    if policy["endpoint"] != "unix:///var/run/docker.sock":
        raise ValueError("the packaged service requires unix:///var/run/docker.sock")
    gate = Gate(settings["gate_directory"])
    units = prepare(bundle, settings, gate)
    (bundle / "lib/archive.sha256").write_text(digest + "\n")
    install_dir = next(path for path in release.parents if path.is_dir())
    check_worker(bundle, settings, gate, install_dir)
    links = [
        private / "current",
        private / "ci-docker-maintenance",
        *(prefix / "bin" / item.name for item in (bundle / "bin").iterdir()),
    ]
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
            staged.initialize(settings["job_gid"])
            staged.directory.rename(gate.directory)
    try:
        # Commit files and units only after the gate has finalized the lease.
        with termination_checks() as check_cancelled, contextlib.ExitStack() as installation:
            with gate.maintenance(policy["expected_daemon_id"], digest, 1) as lease:
                try:
                    check_cancelled()
                    # Retain the activity lock through rollback even if the final sync fails.
                    installation.callback(os.close, os.dup(lease.descriptor))
                    installation.enter_context(rollback_files([*links, *units], release))
                    activate(prefix, version, arch, digest, report=False)
                    for path, template in units.items():
                        with tempfile.TemporaryDirectory(dir=UNITS) as staging:
                            target = Path(staging) / path.name
                            shutil.copyfile(template, target)
                            os.replace(target, path)
                    check_cancelled()
                    run("systemctl", "daemon-reload")
                    if not preserve_stopped_socket:
                        installation.enter_context(activate_units(prefix, new, check_cancelled))
                finally:
                    lease.complete()
            check_cancelled()
    except BaseException:
        if new_gate:
            remove_unused_gate(gate)
        raise
    print(f"Installed ci-utils {version} (linux/{arch}) with daily cleanup for ci-runner.")
    if preserve_stopped_socket:
        print("The cleanup socket remains stopped. Skipped live ci-runner access checks.")
    else:
        print("Check the timer with ci-ops cleanup schedule.")


def install(*args):
    try:
        configure(*args)
    except (OSError, KeyError, ValueError, GateError, subprocess.SubprocessError) as error:
        raise SystemExit(f"ci-utils: daily service setup failed: {error}") from error
