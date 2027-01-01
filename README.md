# MyFlow CI Images

`ci-images` defines the reusable Linux job and service images used by MyFlow GitHub Actions workflows. The images centralize stable runtimes and CI tooling without making them authoritative for application dependencies.

## Image hierarchy

```text
debian:trixie-slim@<digest>
└── ci-base
    ├── ci-go
    ├── ci-net
    └── ci-node
        └── ci-vite
            └── ci-playwright

pgvector/pgvector:0.8.7-pg19-trixie@<digest>
└── ci-postgres
```

`ci-base` builds CPython 3.15.2 from its checksum-pinned official source release with the reviewed Debian snapshot. `ci-node` installs Node 26.14.0 from checksum-pinned official Linux binary archives.

- `ghcr.io/myflow-xyz/ci-base`: operating-system utilities, Python 3.15.2 standard-library scripting, Docker CLI with Compose and Buildx, and shared policy tools including OSV-Scanner and Trivy.
- `ghcr.io/myflow-xyz/ci-go`: Go toolchain, native race-test prerequisites, and reusable Go CI executables.
- `ghcr.io/myflow-xyz/ci-net`: network diagnostics and isolated network tests, with explicit namespace and capability constraints in its [image contract](docs/images/net.md).
- `ghcr.io/myflow-xyz/ci-node`: generic Node.js, Markdown, and OpenAPI jobs that do not require a frontend toolchain.
- `ghcr.io/myflow-xyz/ci-vite`: TypeScript, Vite, Vitest, Oxlint, and Oxfmt quality and build jobs.
- `ghcr.io/myflow-xyz/ci-playwright`: Vite jobs that also require a version-matched Chromium browser.
- `ghcr.io/myflow-xyz/ci-postgres`: PostgreSQL 19 service jobs requiring pgvector and PostgreSQL contrib extensions.

The six job images support GitHub Actions `jobs.<job_id>.container`. `ci-postgres` is an independent service-image lineage and never inherits from a job image.

Repository-owned Bash scripts require Bash 5.0 or newer. `ci-base` and its job image descendants provide Bash 5.3.20.

## Repository structure

```text
.
├── docs/
│   ├── images/       # image contracts and included tools
│   ├── index.md      # documentation map
│   ├── release.md    # versioning, promotion, and verification
│   ├── versions.md   # version inventory by image
│   └── usage.md      # authentication and consumer workflow guidance
├── images/           # Dockerfiles and immutable installation inputs
├── manifests/        # reviewed versions, digests, source pins, and checksums
├── scripts/          # self-hosted runner administration helpers
├── tests/            # static contracts and image smoke tests
└── .github/
    └── workflows/    # verification and GHCR publication
```

Browse [the documentation index](docs/index.md) for detailed image contracts. Use [the usage guide](docs/usage.md) to select and pin an image, and follow [the release guide](docs/release.md) when publishing a stable suite version.

## Upgrade runner images

For manual use, install or update the native tools under your runner account. If this host will run scheduled cleanup, use the [system-wide installation](#daily-docker-cleanup-on-debian) below. In a trusted checkout, run `sh scripts/ci-utils/install.sh`. On a fresh runner, download the installer in a private directory and run it there.

```bash
curl -fsSL --proto '=https' --proto-redir '=https' \
  https://raw.githubusercontent.com/myflow-xyz/ci-images/main/scripts/ci-utils/install.sh \
  -o ci-utils-install.sh && sh ci-utils-install.sh
```

Omit the version for the latest stable release or pass `X.Y.Z` to pin one. [Installation and prerequisites](scripts/ci-utils/docs/installation/install.md)

For a per-user install, add `~/.local/bin` to your `PATH` if needed. Before pruning, pause new jobs and wait for all running jobs on the selected Docker daemon to finish.

```bash
ci-upgrade-images --prune-old-versions
```

This refreshes cached MyFlow images and removes eligible older tags after verifying the refresh. Omit `--prune-old-versions` to keep older tags. Use `--endpoint` if the daemon has a different Unix socket. [Refresh options](scripts/ci-utils/docs/images/ci-upgrade-images.md) · [Command catalog](scripts/ci-utils/README.md)

## Daily Docker cleanup on Debian

Use an administrator account for both installation steps. Omit `sudo` if you are already root. The separate `ci-runner` account can use `mfci` or `ci-runner` as its primary group and needs no sudo access.

**1. Install the commands.** Run this once in an empty, private directory outside CI workspaces. This installs all manual tools, including `ci-ops`, under `/usr/local`. It leaves systemd unchanged.

```bash
curl -fsSL --proto '=https' --proto-redir '=https' \
  https://raw.githubusercontent.com/myflow-xyz/ci-images/main/scripts/ci-utils/install.sh \
  -o ci-utils-install.sh && sudo sh ci-utils-install.sh
```

**2. Install the optional service.** On a [dedicated Debian CI runner](docs/maintenance.md#debian-runner-setup), run this as a separate administrator job. The service can force-stop recognized disposable CI containers running longer than 24 hours.

```bash
sudo /usr/local/bin/ci-ops cleanup install
```

The command checks prerequisites and creates missing settings in `/etc/ci-utils` from the installed release. A standard runner needs no manual configuration or job wrapper. Existing settings are preserved. If a prerequisite is missing, fix it and rerun the command.

On standard GitHub Actions runners the installer also configures [shared cache cleanup](docs/maintenance.md#shared-runner-caches). Restart each runner service after draining its jobs to activate new hooks. Go modules can be cleared under disk pressure or above 10 GB, including recent downloads.

After installation succeeds, run these checks as `ci-runner` without `sudo`. They leave Docker resources unchanged.

```bash
ci-ops cleanup status
ci-ops cleanup schedule
ci-ops cleanup logs --lines 20
ci-ops cleanup plan
```

To apply the same policy once, run `ci-ops cleanup run`. The timer checks daily at 03:00 US Pacific time with up to ten minutes of jitter. The [runner policy](docs/maintenance.md#runner-policy) requires more than 24 hours of age for disposable containers, unused networks, unused images and build cache. It retains `ci-*`, `pki-e2e` and `pki-ci-e2e` images and all volumes. [Operations and logs](scripts/ci-utils/docs/maintenance/ci-ops.md) · [Disable and recover](docs/maintenance.md#rollout-and-rollback)

## Local image verification

After building a target with `tests/build-local-image.sh <target>`, use `tests/scan-local-image.sh <target>` to scan its local `ci-<target>:test` image before pushing. The helper requires Trivy in the developer environment, restricts the image source to the local Docker daemon, and applies the publish policy: fixed HIGH or CRITICAL operating-system and library vulnerabilities fail the scan. Use `all` to scan all seven local images. Local verification covers the host platform; CI remains responsible for both published architectures.

## Design boundaries

- Application lockfiles and Go modules remain authoritative.
- Published images and upstream base images are consumed by immutable digest.
- Direct downloads are checksum-verified. Direct Debian packages and npm dependency graphs use committed lockfiles, and Go executables are built from exact module versions or source commits with reviewed security overrides.
- Images contain no application source, credentials, generated output, or mutable service data.
- Job images run as the non-root `ci` user with UID `1001` for GitHub-hosted job-container compatibility and primary GID `2001`. Self-hosted bind mounts delegate write access through the dedicated host group `mfci` with GID `2001`, rather than matching the runner UID or using root.
- Job images do not imply Docker daemon access.
- Writable caches are mounted explicitly and partitioned by trust domain, runtime, architecture, and dependency lock hash.

## License

This repository is licensed under the [GNU Affero General Public License v3.0](LICENSE).
