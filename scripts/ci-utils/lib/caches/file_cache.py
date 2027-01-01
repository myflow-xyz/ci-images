"""Offline cache resets and selective expiry during guarded runner maintenance."""

import argparse
import contextlib
import fcntl
import json
import os
import pathlib
import re
import signal
import stat
import sys
import uuid

from lib.maintenance.ci_docker_hooks import cache_window
from lib.maintenance.cleanup import Parser, Report
from lib.maintenance.engine import Failure
from lib.maintenance.policy import InvalidPolicy, duration
from lib.maintenance.storage import under_pressure

MODULE_LIMIT = 10_000_000_000

SUFFIXES = {
    "go-build": ("go", "build"),
    "go-mod": ("go", "mod"),
    "pnpm-store": ("pnpm", "store"),
}
DEFAULT_PATHS = {
    kind: "/opt/actions-runner/shared/cache/" + "/".join(suffix)
    for kind, suffix in SUFFIXES.items()
}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def cache_path(value, kind):
    path = pathlib.Path(value)
    if (
        not path.is_absolute()
        or value != os.path.normpath(value)
        or value.startswith("//")
        or path.parts[-2:] != SUFFIXES[kind]
    ):
        raise InvalidPolicy(
            f"{kind} requires an absolute path ending in {'/'.join(SUFFIXES[kind])} "
            "without dot components or a trailing slash"
        )
    return path


def open_directory(path):
    """Resolve every component through directory descriptors without symlinks."""
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def identity(info):
    return info.st_dev, info.st_ino


def check_root(path, info):
    current = open_directory(path)
    try:
        if identity(os.fstat(current)) != identity(info):
            raise InvalidPolicy(f"cache root changed: {path}")
    finally:
        os.close(current)


def reject_nested_mounts(path):
    # st_dev alone does not detect a bind mount of the same filesystem.
    if sys.platform == "linux":
        for line in pathlib.Path("/proc/self/mountinfo").read_text().splitlines():
            fields = line.split()
            if len(fields) < 7 or "-" not in fields:
                raise InvalidPolicy("cannot read the mount inventory")
            mount = re.sub(
                r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4]
            )
            if mount.startswith(str(path) + "/"):
                raise InvalidPolicy(f"nested mount inside cache: {mount}")


def walk_cache(fd, path, device, *, remove=False, entries=None):
    """Count or remove entries relative to open directories; keep the root."""
    counts = {"files": 0, "directories": 0, "symlinks": 0, "logical_bytes": 0}
    if entries is None:
        entries = os.listdir(fd)
    for name in entries:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        child_path = path / name
        if info.st_dev != device:
            raise InvalidPolicy(f"filesystem boundary inside cache: {child_path}")
        if stat.S_ISDIR(info.st_mode):
            if os.path.ismount(child_path):
                raise InvalidPolicy(f"nested mount inside cache: {child_path}")
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
            with contextlib.ExitStack() as stack:
                stack.callback(os.close, child)
                if identity(os.fstat(child)) != identity(info):
                    raise InvalidPolicy(f"cache directory changed: {child_path}")
                mode = stat.S_IMODE(info.st_mode)
                changed_mode = False
                try:
                    # Go's unpacked module directories are normally read-only.
                    # Do not change the cache root or another owner's permissions.
                    if (
                        remove
                        and info.st_uid == os.geteuid()
                        and not mode & stat.S_IWUSR
                    ):
                        os.fchmod(child, mode | stat.S_IWUSR)
                        changed_mode = True
                    nested = walk_cache(child, child_path, device, remove=remove)
                    if remove:
                        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if identity(current) != identity(info):
                            raise InvalidPolicy(
                                f"cache directory changed: {child_path}"
                            )
                        os.rmdir(name, dir_fd=fd)
                except BaseException:
                    if changed_mode:
                        os.fchmod(child, mode)
                    raise
            for key, value in nested.items():
                counts[key] += value
            counts["directories"] += 1
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            if remove:
                os.unlink(name, dir_fd=fd)
            if stat.S_ISREG(info.st_mode):
                counts["files"] += 1
                counts["logical_bytes"] += info.st_size
            else:
                counts["symlinks"] += 1
        else:
            raise InvalidPolicy(f"unsupported special file inside cache: {child_path}")
    return counts


@contextlib.contextmanager
def _directory(path):
    fd = open_directory(path)
    try:
        yield fd
    finally:
        os.close(fd)


def _buckets(kind, path, root):
    if kind == "go-build":
        bases = [path]
    else:
        # Only pnpm's content-addressed files. Never traverse indexes or projects.
        bases = [path / v / "files" for v in os.listdir(root) if v in ("v3", "v10", "v11")]
    for base in bases:
        with _directory(base) as fd:
            for name in os.listdir(fd):
                if re.fullmatch("[0-9a-f]{2}", name):
                    yield base / name


def _require_writable(fd):
    # The service runs without permission overrides. Never chmod a cache to remove an entry.
    if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True):
        raise PermissionError("cache directory is not writable")


def _expired_entry(fd, name, info, cutoff, engine):
    if info.st_mtime_ns >= cutoff:
        return False
    child = None
    try:
        if stat.S_ISDIR(info.st_mode) and name.endswith("-d"):
            # Go touches the directory on use. Its executable can have a different mtime.
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
            names = os.listdir(child)
            if engine is not None and names:
                _require_writable(child)
            for part in names:
                item = os.stat(part, dir_fd=child, follow_symlinks=False)
                if not stat.S_ISREG(item.st_mode) or item.st_dev != info.st_dev or item.st_nlink != 1:
                    return False
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (identity(os.fstat(child)) != identity(info) or identity(current) != identity(info)
                    or current.st_mtime_ns != info.st_mtime_ns):
                return False
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        if engine is not None:
            engine.mutation_started = True
            try:
                if child is None:
                    os.unlink(name, dir_fd=fd)
                else:
                    for part in names:
                        os.unlink(part, dir_fd=child)
                    os.rmdir(name, dir_fd=fd)
            except OSError as error:
                raise Failure(5, "shared cache eviction incomplete") from error
        return True
    finally:
        if child is not None:
            os.close(child)


def prune_runner(inventory, guard, admission):
    """Caller holds the exclusive job gate throughout apply. Cache locks also exclude manual resets."""
    if inventory.policy["cache"]["mode"] != "scheduled":
        return
    if admission == "auto":
        window = cache_window(preview=guard is None)
    else:
        window = contextlib.nullcontext("uncoordinated-jobs")
    with window as reason:
        # A job may have started since the initial inventory. Admission is now closed.
        if guard is not None and reason is None and inventory.engine.get("/containers/json") != []:
            reason = "container-activity"
        if guard is not None and reason:
            inventory.report.action("skip", "file-cache", "shared", reason=reason)
            return
        _prune_caches(inventory, guard, reason)


def _prune_caches(inventory, guard, reason):
    report = inventory.report
    cache = inventory.policy["cache"]
    apply = guard is not None
    # A live or indeterminate container is evidence that the gate may not cover every user.
    for container in inventory.objects["containers"]:
        state = container.get("State")
        if (not isinstance(state, dict) or state.get("Status") not in ("exited", "dead")
                or state.get("Running") is not False):
            report.action("skip", "file-cache", "shared", reason="container-activity")
            return
    cutoff = ((int(report.cutoff.timestamp()) - duration(cache["max_unused_age"])) * 10**9
              + report.cutoff.microsecond * 1000)
    for kind in ("go-build", "pnpm-store", "go-mod"):
        path = cache_path(DEFAULT_PATHS[kind], kind)
        count = 0
        try:
            with _directory(path) as root:
                fcntl.flock(root, (fcntl.LOCK_EX if apply else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                reject_nested_mounts(path)
                root_info = os.fstat(root)
                if kind == "go-mod":
                    _modules(inventory, guard, path, root, root_info, reason)
                    continue
                for bucket in _buckets(kind, path, root):
                    inventory.engine.remaining()
                    pattern = (bucket.name + "[0-9a-f]{62}-[ad]" if kind == "go-build"
                               else "[0-9a-f]{126}(?:-exec)?")
                    with _directory(bucket) as fd:
                        if os.fstat(fd).st_dev != root_info.st_dev:
                            raise InvalidPolicy("unexpected cache filesystem")
                        names = os.listdir(fd)
                        if apply and names:
                            guard.check()
                            check_root(path, root_info)
                            check_root(bucket, os.fstat(fd))
                            _require_writable(fd)
                        for name in names:
                            if not re.fullmatch(pattern, name):
                                continue
                            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            if info.st_dev != root_info.st_dev:
                                raise InvalidPolicy("unexpected cache filesystem")
                            if _expired_entry(fd, name, info, cutoff, inventory.engine if apply else None):
                                count += 1
                                if apply:
                                    report.counts[kind + ".removed"] += 1
        except PermissionError:
            report.action("skip", kind, "shared", reason="cache-access", counts={"removed": count})
            continue
        except (OSError, InvalidPolicy, RecursionError) as error:
            if apply and count:
                raise Failure(5, f"{kind} changed during eviction") from error
            problem = "cache-busy" if isinstance(error, BlockingIOError) else "cache-unavailable"
            report.action("skip", kind, "shared", reason=problem)
            continue
        if apply:
            report.emit("cache_stage", kind=kind, stage="expiry", counts={"removed": count})
        else:
            report.emit("cache_plan", kind=kind, age_candidates=count,
                        reason=reason or "preview")


def _modules(inventory, guard, path, fd, info, blocked):
    """Reset all downloaded versions together. Module file mtimes do not indicate use."""
    report = inventory.report
    counts = walk_cache(fd, path, info.st_dev)
    fs = os.fstatvfs(fd)
    if (counts["symlinks"] or fs.f_frsize <= 0
            or not 0 <= fs.f_bavail <= fs.f_bfree <= fs.f_blocks or not fs.f_blocks):
        raise InvalidPolicy("unsafe module cache or unknown filesystem pressure")
    pressure = under_pressure(
        inventory.policy["pressure"], fs.f_blocks * fs.f_frsize,
        (fs.f_blocks - fs.f_bfree) * fs.f_frsize, fs.f_bavail * fs.f_frsize,
    )
    trigger = "disk-pressure" if pressure else None
    if counts["logical_bytes"] > MODULE_LIMIT:
        trigger = "module-size"
    report.emit("cache_plan", kind="go-mod", counts=counts, target_bytes=MODULE_LIMIT,
                stage="reset" if trigger else "retain", reason=blocked or trigger or "below-threshold")
    if guard is None or not trigger or not (counts["files"] or counts["directories"]):
        return
    guard.check()
    check_root(path, info)
    reject_nested_mounts(path)
    _require_writable(fd)
    inventory.engine.mutation_started = True
    try:
        # Detach whole entries before unlinking files. A later reset also picks
        # up any private directory left by an interrupted cleanup.
        entries = os.listdir(fd)
        staging = ".ci-utils-reset-" + uuid.uuid4().hex
        os.mkdir(staging, 0o700, dir_fd=fd)
        staged = os.open(staging, DIRECTORY_FLAGS, dir_fd=fd)
        try:
            for name in entries:
                os.rename(name, name, src_dir_fd=fd, dst_dir_fd=staged)
            # Use exactly the names moved, even if the open directory still lists its old contents.
            removed = walk_cache(staged, path / staging, info.st_dev, remove=True, entries=entries)
        finally:
            os.close(staged)
        os.rmdir(staging, dir_fd=fd)
        check_root(path, info)
        if os.listdir(fd):
            raise InvalidPolicy("module cache changed during reset")
    except (OSError, InvalidPolicy, RecursionError) as error:
        raise Failure(5, "Go module cache reset incomplete") from error
    report.counts["go-mod.reset"] += 1
    report.emit("cache_stage", kind="go-mod", counts=removed, stage="reset", reason=trigger)


def arguments(tool, argv):
    examples = (
        "Examples:\n"
        "  ci-go-cleanup                         # Preview both mfci Go caches\n"
        "  ci-go-cleanup --build-cache           # Preview only the default build cache\n"
        "  ci-go-cleanup --mod-cache             # Preview only the default module cache\n"
        "  ci-go-cleanup --build-cache /var/cache/go/build\n"
        "  ci-go-cleanup --build-cache /var/cache/go/build --mod-cache /var/cache/go/mod\n"
        "  ci-go-cleanup --apply                 # Reset both defaults after consumers stop"
        if tool == "go"
        else "Examples:\n"
        "  ci-pnpm-cleanup                       # Preview the mfci pnpm store\n"
        "  ci-pnpm-cleanup --store-dir            # Preview the same default store\n"
        "  ci-pnpm-cleanup --store-dir /var/cache/pnpm/store\n"
        "  ci-pnpm-cleanup --apply               # Reset the default after consumers stop"
    )
    parser = Parser(
        prog=f"ci-{tool}-cleanup",
        description=(
            "Reset selected caches completely, preserving their root directories. "
            "Default: preview only. Stop all cache consumers before --apply."
        ),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=examples,
    )
    if tool == "go":
        parser.add_argument(
            "--build-cache",
            nargs="?",
            const=DEFAULT_PATHS["go-build"],
            metavar="PATH",
            help=f"select the build cache; omitted PATH:\n{DEFAULT_PATHS['go-build']}",
        )
        parser.add_argument(
            "--mod-cache",
            nargs="?",
            const=DEFAULT_PATHS["go-mod"],
            metavar="PATH",
            help=f"select the module cache; omitted PATH:\n{DEFAULT_PATHS['go-mod']}",
        )
    else:
        parser.add_argument(
            "--store-dir",
            nargs="?",
            default=DEFAULT_PATHS["pnpm-store"],
            const=DEFAULT_PATHS["pnpm-store"],
            metavar="PATH",
            help=f"store path; default:\n{DEFAULT_PATHS['pnpm-store']}",
        )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="reset caches after all consumers have stopped",
    )
    args = parser.parse_args(argv)
    selected = (
        [("go-build", args.build_cache), ("go-mod", args.mod_cache)]
        if tool == "go"
        else [("pnpm-store", args.store_dir)]
    )
    selected = [(kind, value) for kind, value in selected if value is not None]
    if not selected:
        selected = [(kind, DEFAULT_PATHS[kind]) for kind in ("go-build", "go-mod")]
    selected = [(kind, cache_path(value, kind)) for kind, value in selected]
    for _, path in selected:
        if any(path != other and path.is_relative_to(other) for _, other in selected):
            parser.error("selected caches must not overlap")
    return args, selected


def interrupted(signum, frame):
    raise Failure(5, "cache reset interrupted; inspect the caches before resuming jobs")


def main(tool, argv=None):
    report = Report()
    code = 0
    mutation_started = False
    old_signals = {}
    try:
        args, selected = arguments(tool, argv)
        report.context = {"mode": "apply" if args.apply else "plan", "tool": tool}
        for signum in (signal.SIGINT, signal.SIGTERM):
            old_signals[signum] = signal.signal(signum, interrupted)
        with contextlib.ExitStack() as stack:
            caches = []
            identities = set()
            # Validate, lock, and inspect every selection before the first mutation.
            for kind, path in selected:
                try:
                    fd = open_directory(path)
                except OSError as error:
                    raise InvalidPolicy(
                        f"cannot open {kind} cache at {path}: {error}"
                    ) from error
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                if identity(info) in identities:
                    raise InvalidPolicy("selected caches refer to the same directory")
                identities.add(identity(info))
                try:
                    fcntl.flock(
                        fd,
                        (fcntl.LOCK_EX if args.apply else fcntl.LOCK_SH)
                        | fcntl.LOCK_NB,
                    )
                except BlockingIOError as error:
                    raise Failure(
                        4, f"another cleanup holds the cache lock: {path}"
                    ) from error
                reject_nested_mounts(path)
                counts = walk_cache(fd, path, info.st_dev)
                caches.append((kind, path, fd, info))
                report.emit(
                    "cache_plan",
                    kind=kind,
                    path=str(path),
                    action="reset",
                    requires_idle_consumers=True,
                    **counts,
                    physical_reclaimed_bytes=None,
                )
            if args.apply:
                for kind, path, fd, info in caches:
                    check_root(path, info)
                    reject_nested_mounts(path)
                    mutation_started = True
                    counts = walk_cache(fd, path, info.st_dev, remove=True)
                    if os.listdir(fd):
                        raise Failure(5, f"cache changed during reset: {path}")
                    check_root(path, info)
                    report.emit(
                        "cache_reset",
                        kind=kind,
                        path=str(path),
                        **counts,
                        physical_reclaimed_bytes=None,
                    )
    except (InvalidPolicy, OSError, RecursionError, Failure) as error:
        code = (
            error.code if isinstance(error, Failure) else 5 if mutation_started else 2
        )
        report.emit("error", message=str(error), exit_code=code)
        print(json.dumps(str(error)), file=sys.stderr)
    finally:
        for signum, handler in old_signals.items():
            signal.signal(signum, handler)
    report.finish(code, mutation_started)
    return code
