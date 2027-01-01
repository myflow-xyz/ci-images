# Guarded Docker maintenance

The installed Linux adapter coordinates jobs, measures daemon storage and runs the verified maintenance worker on the runner. Docker socket access grants administrative control of the selected daemon. [Native installation and command guide](../scripts/ci-utils/README.md)

## Deployment inputs

The packaged Debian service is for dedicated CI runners. It needs no manual JSON edits or job wrapper. Use it only where a recognized CI container running longer than 24 hours can be stopped, even if its job is still working. Unwrapped jobs can overlap cleanup. A job that intends to reuse an old resource later must protect it or create a fresh resource.

The optional [job wrapper](#admit-a-complete-job-lifecycle) coordinates jobs with maintenance. Keep it for installations that need mutual exclusion from the first Docker operation through teardown. The [manual configuration examples](../scripts/ci-utils/examples/maintenance/) cover that setup.

## Debian runner setup

Use a dedicated Debian host with systemd, a local rootful Docker 28.x or 29.x service on `/var/run/docker.sock`, system-wide Buildx, Python 3.9 or later and the [installer dependencies](../scripts/ci-utils/docs/installation/install.md#dependencies).

| Account | Responsibility |
| --- | --- |
| Host administrator | Install the CLI and service with `sudo`, or omit `sudo` when running as root. The administrator can use a different login from the runner. |
| `ci-runner` | Run the five cleanup operations without `sudo`. This non-root account can use `mfci` or the [standard private group](../scripts/docs/setup-runner-user.md) as its primary group. |

The installer leaves user accounts and group memberships unchanged. The local socket belongs to `ci-runner` with mode `0600`. The worker also checks the connecting user ID. Sharing `mfci` or `docker` does not authorize cleanup requests. Docker group members still have direct administrative access to the daemon.

When migrating from a combined installation, [stop dispatch and drain active requests](#rollout-and-rollback) before updating the CLI. Older units follow the `current` link until the service job replaces them. Restore any previously active socket and timer after the service job succeeds.

1. Install the [manual tools system-wide](../README.md#daily-docker-cleanup-on-debian) in a separate job. Verify `/usr/local/bin/ci-utils --version` and `/usr/local/bin/ci-ops cleanup install --help`. A per-user installation cannot supply the privileged worker.
2. Run the service job as an administrator on the same host.

   ```bash
   sudo /usr/local/bin/ci-ops cleanup install
   ```

   The command checks system tools, the runner account, the local Docker service and the daemon identity. It creates missing `/etc/ci-utils/host.json` and `/etc/ci-utils/cleanup.json` from the installed Linux release. A fresh installation records the runner's primary group ID. When rebuilding `host.json`, the installer reuses a retained gate's group only if its GID is nonzero and `ci-runner` belongs to it. Otherwise it stops before writing defaults.

   Only root can access the maintenance gate directory unless the host explicitly configures [coordinated jobs](#admit-a-complete-job-lifecycle). Rerun the service installer after changing coordination settings. When upgrading an active socket from group access, the installer restarts the socket to apply the new permissions.

   The installer resolves the Docker CLI, detects the Docker data root and image store, and pins the daemon ID. The containerd image store uses `/var/lib/containerd` by default.

   The installer checks the gate and tests the worker with staged defaults before publishing them under the maintenance lock. It checks runner access before enabling the timer. If activation fails, rollback removes the generated defaults. Existing settings, gate records and unit states are preserved. The installer never replaces a custom policy or changes the CLI. Resolve reported prerequisites and rerun the same command after failure.

3. If the installer added [runner hooks](#shared-runner-caches), restart each runner service after its jobs have drained. The installer never interrupts a running job.
4. As `ci-runner`, check `ci-ops cleanup schedule`, `ci-ops cleanup status` and `ci-ops cleanup plan`. Use [ci-ops](../scripts/ci-utils/docs/maintenance/ci-ops.md) for logs and immediate execution. No administrator prompt is needed.

The packaged timer runs at 03:00 US Pacific time (`America/Los_Angeles`) with up to ten minutes of jitter. It follows daylight saving changes independently of the host timezone. A missed run can start when the timer next activates. Installation does not submit a cleanup. The timer leaves the weekly schedule alone.

The service and socket worker use the release selected during service installation. Keep that release directory until both units use a replacement. To adopt a CLI upgrade or rollback, drain jobs and repeat steps 2 and 3. If both units exist and the socket is stopped, the installer checks the installed worker and skips live socket checks. After restarting the socket, repeat step 3.

To cancel service activation, send SIGTERM, SIGHUP or SIGINT to the installer process. Allow the current command to finish or time out and wait for rollback to complete before retrying.

### Runner policy

The timer, `ci-ops cleanup plan` and `ci-ops cleanup run` use the same `runner` profile. The table describes a new installation. The cutoff is strictly older than 24 hours. An item exactly 24 hours old is kept. Existing policies can extend retention, narrow image scope or disable cache cleanup. A shorter configured age fails validation.

| Resource | Selection and action |
| --- | --- |
| Created or exited containers | Remove recognized disposable containers created over 24 hours ago. |
| Running containers | Require both creation and latest start over 24 hours ago. Send SIGTERM, wait up to ten seconds, recheck the same run and send SIGKILL if it still qualifies. Confirm exit before removal. |
| Networks | Remove owned local networks created over 24 hours ago only when they have no attachments or container references. |
| Images | Remove unreferenced tagged and dangling images created over 24 hours ago. Docker's zero tag time means unset. A recent or malformed tag time prevents removal. Creation time can predate a local pull. |
| Build cache | Prune only eligible unused records whose last use is known and older than 24 hours on the default builder. The service applies no space budget. Docker's own garbage collection runs independently. |
| Shared runner caches | [Expire Go build and pnpm entries](#shared-runner-caches) by modification time. Reset Go modules only under disk pressure or above 10 GB. |
| Volumes | Preserve all volumes. |

Runner image cleanup protects `ci-*`, `pki-e2e` and `pki-ci-e2e` repository names across registries. A matching tag or digest protects the entire image. The worker also keeps images with the MyFlow CI source label, multi-tag images, images referenced by any container and explicitly protected resources.

Container references include the primary image and each `type=image` mount. Use a full image ID or a repository pinned by SHA-256 digest for image mounts. A tag can move after container creation. If any mount uses only a tag or its original image cannot be identified, the worker defers all image removal. Other cleanup continues.

If the worker observes a new image ID or a change to an image's tags or digests during cleanup, it defers that image until the next run. The generated `image_scope.mode` is `runner`, which leaves other profiles outside this image scope. An existing empty allowlist still selects no images.

| Producer | Accepted container evidence |
| --- | --- |
| CI Utils | `xyz.myflow.ci.ephemeral=true`. A job ID is optional. If present, it must be a 32-character lowercase hexadecimal ID. |
| MFNet | `org.myflow.mfnet.ci.owner` must match the network-infra repository, numeric run and attempt, and a known job and partition. The declared TTL must be 3600 seconds. |
| PKI | A matching `xyz.myflow.pki.ci.owner`, repository ID and container name for a history or batch job, with an expired `xyz.myflow.pki.ci.expires-at` timestamp. |

Set `xyz.myflow.cleanup.protect=true` to keep a resource. The worker skips ambiguous, conflicting, paused, restart-managed and builder containers. It skips automatic removal with volume mounts. A changed run or lost lock prevents escalation. The worker reports survivors and incomplete runs as failures.

An exclusive maintenance lock serializes cleanup and defers to registered jobs or unresolved operations. Unwrapped jobs have no record in the lock. The worker rechecks resources immediately before acting. It cannot see a future operation that will use an idle network, image or cache record. Use the optional wrapper if jobs depend on that guarantee.

### Shared runner caches

The daily timer and `ci-ops cleanup run` share the maintenance lock. With `cache.mode` set to `scheduled`, both inspect only these directories below `/opt/actions-runner/shared/cache`. The age cutoff for build and package files is `cache.max_unused_age`, by default 24 hours. Entries at the cutoff stay in place.

| Directory | Policy |
| --- | --- |
| `go/build` | Expire Go action and data files by mtime. Use the mtime of a cached executable's `-d` directory and remove that entry as a unit. Preserve shard directories and metadata. |
| `pnpm/store` | Expire v3, v10 and v11 content files by mtime only when they have no other hard links. Preserve indexes and metadata. The timestamp may predate the most recent install. |
| `go/mod` | Reset the whole cache if logical file size exceeds 10,000,000,000 bytes or its filesystem reaches `pressure.used_percent` (default 80%) or falls below a configured free-space reserve. Keep the root directory. |

**Module resets include recent downloads.** File modification times cannot identify unused versions. Subsequent builds may need network access and credentials to download dependencies again. The size threshold applies at each guarded check. A busy runner can exceed it. The packaged root services retain `CAP_DAC_OVERRIDE` so that they can remove read-only module trees owned by build users. They keep `ProtectSystem=strict` with write access to the three cache paths and ci-utils state.

Before deleting files, the runner moves each top-level entry into a private directory under `go/mod`. If a reset stops, Go sees intact modules or cache misses. The next eligible reset removes any staged files that remain.

Use automatic cleanup only on dedicated hosts where all cache access goes through the managed GitHub Actions runners, including containerized jobs. A manual [job wrapper](#admit-a-complete-job-lifecycle) can leave host cache users outside the gate. On these hosts, the worker continues Docker cleanup and skips shared file eviction with `uncoordinated-jobs`.

Without a wrapper, the installer matches `/opt/actions-runner/workspace/*/.service` to systemd units running as `ci-runner`. It adds a `ci-utils.conf` drop-in for the [GitHub job hooks](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/run-scripts). It leaves workflow files and runner installations unchanged. Installation and cleanup check both job hooks in systemd and in each runner's `.env`. A conflict or incomplete discovery prevents automatic hook setup and file eviction.

After draining jobs, restart each affected service once. Use `systemctl list-units 'actions.runner.*.service'` to identify the units, then run `sudo systemctl restart "$RUNNER_UNIT"` for each verified unit name. Each live service must finish one job to confirm both hooks after each restart. New job starts wait during file eviction. The worker also checks for active jobs, unfinished teardown, extra listeners and containers. Manual `ci-go-cleanup` and `ci-pnpm-cleanup` remain offline full resets.

As `ci-runner`, use `ci-ops cleanup plan` for a preview and `ci-ops cleanup logs --lines 200` after the next run. Look for `cache_plan` and `cache_stage` with `expiry` or `reset`. A manual `run` also applies Docker cleanup.

- `hooks-pending` means a service still needs a job with both managed hooks. If either hook is overridden after installation, the remaining hook revokes readiness and leaves existing active markers intact. Restore the pair, restart the drained service and let one job finish.
- `uncoordinated-jobs` means runner coverage could not be established. Verify the service names, account, hook settings and active listeners. Repeat installation after adding or removing runners.
- `runner-busy` or `container-activity` defers file eviction. A missing completion leaves an active marker in `/var/lib/ci-utils/runner-jobs`. Before removing a stale marker, stop job dispatch, drain all workers, verify container teardown and confirm that the recorded job has ended. Resolve any hook errors before resuming jobs.
- `cache-busy`, `cache-unavailable` and `cache-access` identify locked, missing, unsafe or inaccessible directories.

### Verify a disposable Debian host

Use an isolated test daemon with the label `ci-utils-test=isolated-debian`, a protected container and no eligible resources. After installing the service, a test administrator can run `CI_UTILS_TEST_DAEMON=<verified-daemon-id> python3 -B -m unittest tests.installation.debian_service_e2e` from `scripts/ci-utils`. The test submits real cleanup requests, checks the inventory, and temporarily changes the timer calendar under `/run` to test scheduled and missed runs. Keep this test off shared and production hosts.

## Install the reviewed adapter

Install the pinned release system-wide as a Linux administrator. The public command at `/usr/local/bin/ci-docker-maintenance` and the absolute path used by job hooks select the current CLI release. The packaged daily service uses its own selected release. The issuer checks its Linux peer PID and release identity. [Install or upgrade ci-utils](../scripts/ci-utils/docs/installation/install.md)

For a manual installation without the Debian service, create `/etc/ci-utils` and `/var/lib/ci-utils` as root-owned directories. Install the reviewed `host.json` and `cleanup.json` into `/etc/ci-utils` as root-owned regular files, mode `0644` or stricter. The Docker CLI path must also be root-owned. The adapter rejects mutable configuration and symlinked trusted paths.

Provision the gate once and verify the manual installation with the public command.

```sh
sudo ci-docker-maintenance init
sudo ci-docker-maintenance status
sudo ci-docker-maintenance check
sudo ci-docker-maintenance plan --profile weekly
```

Existing gate state is never reset by initialization. Retain it across upgrades, service restarts, and host reboots. Gate records and reconciliation audits are under the configured gate directory. Scheduler logs need an operator-owned retention policy.

## Admit a complete job lifecycle

For optional coordinated jobs, configure `participants`, `admission_evidence`, a shared `job_gid`, storage paths and a capacity reserve using the [examples](../scripts/ci-utils/examples/maintenance/). Include every daemon client that must be excluded from cleanup. Record the reviewed lifecycle test in `admission_evidence`. The participant list alone cannot enforce job coordination.

The runner's trusted dispatcher invokes the wrapper before the first Docker operation and keeps the entire job and teardown inside the command.

```sh
/usr/local/libexec/ci-utils/ci-docker-maintenance job \
  --participant runner-slot-1 --wait 15m --timeout 12h -- \
  /path/to/reviewed-complete-job-command
```

After all daemon operations have known completion, teardown has finished, and all child clients have been joined, that command invokes:

```sh
/usr/local/libexec/ci-utils/ci-docker-maintenance job-complete
```

This writes an explicit finalization receipt. The parent also requires normal process exit and no remaining process-group members. A test can return nonzero after known teardown; its original exit code is preserved. Missing receipts, signals, timeouts, wrapper crashes, or remaining clients leave admission blocked. Receipt creation is the final lifecycle operation; it must not precede later Docker work. Processes must not escape the supervised job into detached sessions.

The wrapper exports `CI_DOCKER_JOB_ID` as a collision-resistant per-admission token and `CI_DOCKER_ENDPOINT` as the selected daemon endpoint. Use that token for Compose project names. The [job example](../scripts/ci-utils/examples/maintenance/job.sh) shows scoped teardown for a reviewed project with disposable managed volumes. Do not set fixed container names or shared explicit volume/network names. Mark shared resources external and protected. The example treats every failed Docker command as uncertain; a more specific adapter must establish completion before issuing a receipt.

A generic pre/post-job hook is not automatically a qualified integration. Verify that the actual runner includes container setup and its final teardown inside the shared lease. The provided CLI does not claim that an unmodified GitHub Actions runner has this boundary.

## Storage and pressure

The host measures the configured Docker/containerd backing directories and deduplicates them by filesystem device. Its Docker path must match the daemon's `DockerRootDir`. Containerd image-store deployments require their separate path; classic `overlay2` deployments can explicitly use `null` for it. Review any other storage roots. Inaccessible, incomplete, stale, mismatched, or unknown measurements remain unknown. No container-root `df` result is substituted.

For the optional job wrapper, set `pressure.reserve_bytes` from concurrent-job peak requirements and a margin. Wrapped jobs are refused when measurements are unavailable, the reserve is absent or insufficient, or the critical threshold is reached. Maintenance can still run while capacity prevents new jobs. At the default 80% pressure threshold, weekly tagged-image cleanup remains subject to its existing scope, age, and protection. The default critical threshold is 90%. Pressure never authorizes volume deletion or wider image scope.

Review native BuildKit garbage collection separately. The manual daily and weekly profiles can also evict recent records to meet a space target. Keep backend accounting, host free space, and any VM physical-host measurements separate. Logical reclamation is not proof that a VM disk image shrank.

The native Go and pnpm cache commands operate on the runner's filesystem. Drain all consumers of the selected directories before a reset, including jobs outside the Docker admission gate. [Go cache reset](../scripts/ci-utils/docs/caches/ci-go-cleanup.md) · [pnpm store reset](../scripts/ci-utils/docs/caches/ci-pnpm-cleanup.md)

## Schedule and run maintenance

`scripts/ci-utils/tests/installation/qualify.sh` builds the native archives and tests the installed commands on isolated Linux engines. Coverage includes both containerd and classic overlay2 stores, BuildKit cache policy, job coordination, protection of in-use resources and recovery after interruption. For coordinated jobs, qualify the complete job lifecycle on the target runner.

### Install maintenance scheduling

For manually managed scheduling, use a separate host without the packaged daily timer. After the rollout gates below pass, review and install the [systemd examples](../scripts/ci-utils/examples/maintenance/). They use the same adapter for daily and weekly profiles. Adjust the selected Docker service/socket and the writable state path to match the host settings. Check the unit files with the host's `systemd-analyze verify` before enabling timers.

Replace `REPLACE_WITH_JOB_GID` in the service's `SupplementaryGroups=` with the numeric `job_gid` from the reviewed `host.json`. The service drops all capabilities, so its root identity needs this group membership to read participant-owned `0640` gate records. Qualify interrupted-job recovery with this same group and capability profile before enabling scheduling. Retain the empty `CapabilityBoundingSet=` and the existing gate permissions.

The service uses `Requisite=` so it does not start an inactive Docker service. Its explicit start deadline bounds the one-shot process. Timers use persistent calendar scheduling to catch up missed runs. See the Debian manuals for [unit dependencies](https://manpages.debian.org/trixie/systemd/systemd.unit.5.en.html), [service deadlines](https://manpages.debian.org/trixie/systemd/systemd.service.5.en.html), and [timers](https://manpages.debian.org/trixie/systemd/systemd.timer.5.en.html).

Manual maintenance uses the same gate:

```sh
sudo ci-docker-maintenance apply --profile daily
sudo ci-docker-maintenance apply --profile weekly
```

The native launcher passes a read-only policy snapshot, storage observations and the selected Unix socket to the installed process. Apply also receives a process-bound lease. The adapter checks the worker's terminal JSON result before releasing admission. A lost result retains the gate record for reconciliation.

## Refresh cached CI images

Run `ci-upgrade-images` during the runner's maintenance window. Allow HTTPS access to the release metadata and registry. Supply Docker credentials for restricted packages. [Refresh options and output](../scripts/ci-utils/docs/images/ci-upgrade-images.md)

Keep the exact references in the JSON Lines log. Use the final result and exit status to detect failure. Investigate a failed refresh and keep existing job pins until a successful retry. Update version- or digest-pinned job references separately using the [release digests](usage.md#pulling-and-pinning).

The default keeps old versions. To retire eligible tags after refresh, add `--prune-old-versions` after pausing job admission and waiting for active jobs to finish. The host adapter coordinates job admission for lease-gated Docker cleanup and standalone version retirement.

## Remove local suite versions

Use the installed adapter and its trusted host configuration for version retirement. Preview the selection before applying it.

```sh
sudo ci-docker-maintenance remove-images
sudo ci-docker-maintenance remove-images --apply
```

The default retains each repository's local `latest` image, or its highest numeric version if `latest` is absent. To select exact versions, add the same `--versions 0.0.1,0.0.2` to both commands. For an alternate host configuration, pass `--config PATH` before `remove-images`.

The adapter launches the installed `ci-remove-images` worker. Apply waits for the exclusive maintenance lease (`--wait 15m` by default), bound to the selected daemon, policy, archive digest, process and retirement selection. It removes only eligible exact suite tags, preserves images referenced by any container or protected through any alias, and leaves unselected tags intact. Retirement selects versions independently of age and disk pressure. Unknown completion retains the admission block and requires the recovery below. [Retirement options and protections](../scripts/ci-utils/docs/images/ci-remove-images.md)

## Reconcile uncertain completion

Disable new dispatch through every participant and inspect `status` plus the retained job/maintenance record and logs. Establish that the selected daemon has finished the relevant work. Backend pruning or builds can continue after the worker exits and its locks are released. Keep admission blocked if completion is unknown.

For a native apply, read `worker-<record-id>.jsonl` in the configured gate directory as root. It contains the events the worker emitted before interruption, including confirmed removals. Save a copy if needed for your incident record. The gate removes the report after verified completion or accepted reconciliation.

When completion is established, the administrator supplies a root-owned JSON file containing current evidence for one exact record:

```json
{
  "schema_version": 1,
  "record_id": "REPLACE_WITH_UNRESOLVED_RECORD_ID",
  "daemon_id": "REPLACE_WITH_EXPECTED_DAEMON_ID",
  "observed_at": "REPLACE_WITH_CURRENT_UTC_TIMESTAMP",
  "observer": "REPLACE_WITH_OPERATOR",
  "evidence": "REPLACE_WITH_COMPLETION_OBSERVATIONS_OR_INCIDENT_REFERENCE",
  "participants_drained": true,
  "daemon_operations_complete": true
}
```

These assertions require actual operator evidence; do not generate them from process exit alone. Then run:

```sh
sudo ci-docker-maintenance reconcile \
  --record-id <record-id> --evidence /path/to/root-owned-evidence.json
```

Recovery takes exclusive access and verifies the daemon and record. If an unresolved record identifies a container, recovery verifies its state before releasing admission. After verification, recovery writes a durable audit and clears only that record. Evidence must be no older than 15 minutes. Reconcile every unresolved record before resuming dispatch. Do not delete lock/state files or blindly retry cleanup. The command does not kill processes or cancel daemon work.

## Rollout and rollback

Start with plan-only runs on a representative runner. Review ownership-label adoption, protected inventories, exact Engine/BuildKit/Buildx versions, filesystem mapping, and whether workloads can tolerate the runner retention rules. Then perform a limited apply and compare protected resources and volumes before and after. For coordinated jobs, confirm that jobs do not overlap maintenance. Test cancellation/crash recovery. Enable weekly policy only after those checks, and tune cache targets and resource limits from observed job performance and daemon I/O.

Fixtures do not qualify a production runner. Native AMD64/ARM64 build, smoke, vulnerability, SBOM/provenance, isolated real-daemon E2E, and representative-runner rollout evidence are release/deployment gates. Rootless, remapped, SELinux-specific, custom-builder, remote, and VM-host adapters remain separate qualification work.

To stop packaged scheduling, an administrator can disable and stop `ci-docker-maintenance-daily.timer`. To also disable manual requests, disable and stop `ci-ops-cleanup.socket`. Drain in-flight requests before changing the release. For manual setups, stop the timers and dispatch path. Preserve any unresolved admission block until reconciliation. Reinstall a previously verified native release after reviewing protocol and configuration compatibility. Rollback changes future behavior; it cannot restore deleted data.
