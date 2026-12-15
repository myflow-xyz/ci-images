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

Install or update ci-utils from the latest stable GitHub release on a Linux amd64, Linux arm64, or Apple Silicon macOS runner. The bootstrap and archives come from the same release tag. [Installation prerequisites](scripts/ci-utils/docs/installation/install.md#dependencies)

```bash
(
  set -euo pipefail
  tag=$(
    curl -fsSL --proto '=https' --proto-redir '=https' \
      https://api.github.com/repos/myflow-xyz/ci-images/releases/latest |
      python3 -Ic 'import json, sys; print(json.load(sys.stdin)["tag_name"])'
  )
  if [[ ! $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    printf '%s\n' 'GitHub did not return a stable ci-images release tag.' >&2
    exit 1
  fi
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  curl -fsSL --proto '=https' --proto-redir '=https' \
    "https://raw.githubusercontent.com/myflow-xyz/ci-images/$tag/scripts/ci-utils/install.sh" \
    -o "$installer"
  sh "$installer" "${tag#v}"
)
```

For a per-user install, add `~/.local/bin` to your `PATH` if needed. Before pruning, pause new jobs and wait for all running jobs on the selected Docker daemon to finish.

```bash
ci-upgrade-images --prune-old-versions
```

This refreshes cached MyFlow images and removes eligible older tags after verifying the refresh. Omit `--prune-old-versions` to keep older tags. Use `--endpoint` if the daemon has a different Unix socket. [Refresh options](scripts/ci-utils/docs/images/ci-upgrade-images.md) · [Command catalog](scripts/ci-utils/README.md)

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
