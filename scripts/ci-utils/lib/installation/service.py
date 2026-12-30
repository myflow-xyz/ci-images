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
from lib.maintenance.ci_docker_maintenance import (
    load_settings,
    trusted_json,
    trusted_path,
)
from lib.maintenance.ci_docker_storage import uses_containerd
from lib.maintenance.engine import Engine, Failure
from lib.maintenance.operations import TIMER

PREFIX = Path("/usr/local")
OS_RELEASE = Path("/etc/os-release")
UNITS = Path("/etc/systemd/system")
SOCKET = "ci-ops-cleanup.socket"
SETTINGS = "/etc/ci-utils/host.json"
STATE = Path("/var/lib/ci-utils")
DOCKER_SOCKET = Path("/var/run/docker.sock")
MARKER = "# Installed by ci-utils --daily-cleanup\n"
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C"}


def check_settings(settings):
    if settings.get("gate_directory") != str(STATE / "gate"):
        raise ValueError(f"the packaged service requires {STATE / 'gate'}")
    participants = settings.get("participants")
    if not isinstance(participants, list) or not participants or any(
        not isinstance(value, str) or "REPLACE_WITH" in value
        for value in [settings.get("admission_evidence"), *participants]
    ):
        raise ValueError(
            f"{SETTINGS}: verify job_gid and storage, list all participants and set "
            "admission_evidence after testing full job lifecycles including teardown"
        )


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


def write_settings(path, values):
    # Publish a complete document without replacing a file created concurrently.
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        pending = Path(staging) / path.name
        pending.write_text(json.dumps(values, indent=2) + "\n")
        os.link(pending, path)
    print(f"Created {path} for review.", flush=True)


def runner_groups(issues):
    groups = []
    try:
        account = pwd.getpwnam("ci-runner")
        if account.pw_uid != 0 and grp.getgrnam("ci-runner").gr_gid == account.pw_gid:
            groups = os.getgrouplist("ci-runner", account.pw_gid)
    except KeyError:
        pass
    if not groups:
        issues.append("provision the ci-runner account with its private group")
    return groups


def check_service_tools(issues):
    for path in (
        "/usr/bin/python3",
        "/usr/bin/journalctl",
        "/usr/bin/systemd-run",
        "/usr/bin/systemd-analyze",
        "/usr/bin/systemctl",
        "/usr/sbin/runuser",
    ):
        if not os.access(path, os.X_OK):
            issues.append(f"missing service prerequisite: {path}")


def docker_info(issues):
    if not os.access("/usr/bin/systemctl", os.X_OK) or run(
        "systemctl", "is-active", "--quiet", "docker.service", check=False
    ).returncode:
        issues.append("start the local Docker service (docker.service)")
    elif not DOCKER_SOCKET.is_socket() or DOCKER_SOCKET.stat().st_uid != 0:
        issues.append(f"provide a root-owned Docker socket at {DOCKER_SOCKET}")
    else:
        try:
            return Engine(f"unix://{DOCKER_SOCKET}").preflight()
        except Failure as error:
            issues.append(str(error))
    return None


def detect_host(settings, groups, info, issues):
    with contextlib.suppress(KeyError):
        group = grp.getgrnam("mfci").gr_gid
        if group and group in groups:
            settings["job_gid"] = group
    binary = shutil.which("docker", path=ENV["PATH"])
    if binary:
        settings["docker_cli"] = str(trusted_path(Path(binary).resolve(strict=True)))
    if info:
        storage = settings["storage"]
        root = info.get("DockerRootDir")
        if isinstance(root, str) and Path(root).is_absolute():
            storage["docker"] = root
        else:
            issues.append("Docker must report an absolute DockerRootDir")
        try:
            if not uses_containerd(info):
                storage["containerd"] = None
        except GateError as error:
            issues.append(str(error))


def ensure_settings(bundle, groups, info, issues):
    host = Path(SETTINGS)
    examples = bundle / "examples/maintenance"
    if not os.path.lexists(host):
        settings = trusted_json(examples / host.name)
        detect_host(settings, groups, info, issues)
        write_settings(host, settings)
    settings = trusted_json(host)
    if not isinstance(settings, dict) or not isinstance(settings.get("policy_path"), str):
        raise GateError(2, f"{host} must specify policy_path")
    policy_path = Path(settings["policy_path"])
    if policy_path == host.with_name("cleanup.json") and not os.path.lexists(policy_path):
        policy = trusted_json(examples / policy_path.name)
        if info:
            policy["expected_daemon_id"] = info["ID"]
        write_settings(policy_path, policy)
    policy = trusted_json(policy_path)
    if not isinstance(policy, dict):
        raise GateError(2, f"{policy_path} must be a JSON object")
    return settings, policy


def service_settings(bundle):
    if not {"ID=debian", 'ID="debian"'}.intersection(OS_RELEASE.read_text().splitlines()):
        raise ValueError("daily cleanup requires Debian")
    for directory in (Path(SETTINGS).parent, STATE):
        trusted_path(directory.parent, directory=True)
        directory.mkdir(exist_ok=True)
        trusted_path(directory, directory=True)

    issues = []
    check_service_tools(issues)
    groups = runner_groups(issues)
    info = docker_info(issues)
    settings, policy = ensure_settings(bundle, groups, info, issues)

    binary = settings.get("docker_cli")
    if not isinstance(binary, str) or not os.access(binary, os.X_OK):
        issues.append(f"{SETTINGS}: set docker_cli to the trusted Docker executable's absolute path")
    group = settings.get("job_gid")
    if type(group) is not int or group == 0 or group not in groups:
        issues.append(f"{SETTINGS}: set job_gid to a reviewed group that includes ci-runner")
    try:
        check_settings(settings)
    except ValueError as error:
        issues.append(str(error))
    policy_path = settings["policy_path"]
    identity = policy.get("expected_daemon_id")
    if not identity or identity == "REPLACE_WITH_DAEMON_ID":
        issues.append(f"{policy_path}: set expected_daemon_id to the local Docker daemon ID")
    elif info and identity != info["ID"]:
        issues.append(f"{policy_path}: expected_daemon_id does not match the local Docker daemon")
    pressure = policy.get("pressure", {})
    if isinstance(pressure, dict) and pressure.get("reserve_bytes") is None:
        issues.append(f"{policy_path}: set pressure.reserve_bytes for peak concurrent jobs plus a margin")
    if issues:
        raise ValueError(
            "prerequisites need attention\n- " + "\n- ".join(issues)
            + "\nResolve these items and rerun sudo /usr/local/bin/ci-ops cleanup install."
        )
    return load_settings(SETTINGS)


def prepare(bundle, settings, gate, staging):
    group = settings["job_gid"]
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
        settings, policy = service_settings(bundle)
        trusted_path(UNITS, directory=True)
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
