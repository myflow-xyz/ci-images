# Image version inventory

This page provides one view of the explicitly pinned runtimes and first-order tools owned by each image. Child-image sections do not repeat inherited tools. Direct Debian packages are listed; transitive packages resolved from the reviewed snapshots are intentionally omitted. The [version manifest](../manifests/versions.json) and its referenced lockfiles remain authoritative for source revisions, dependency overrides, package revisions, checksums, and upstream image digests.

## `ci-base`

| Component | Version |
| --- | --- |
| `Bash` | `5.3.20` |
| `Git` | `2.98.0` |
| `Git LFS` | `3.8.1` |
| `GitHub CLI` | `2.108.0` |
| `CPython` | `3.15.3` |
| `Docker CLI` | `29.10.2` |
| `Docker Compose` | `5.8.1` |
| `Docker Buildx` | `0.39.1` |
| `actionlint` | `1.7.12` |
| `gitleaks` | `8.30.1` |
| `jq` | `1.8.2` |
| `osv-scanner` | `2.8.1` |
| `ripgrep` | `16.0.0` |
| `ShellCheck` | `0.12.0` |
| `shellspec` | `0.28.1` |
| `shfmt` | `3.15.0` |
| `Trivy` | `0.77.0` |
| `yq` | `4.55.1` |

### Direct Debian packages

These packages are installed at exact revisions from the pinned Debian snapshots. Selected updates use pinned Sid snapshots with APT priority 1. Expat uses a checksum-pinned binary package from the additional Sid snapshot. Transitive packages remain snapshot-controlled and are covered by the image vulnerability scan. The Debian `git` package supplies system integration files. The Debian `bash` package remains installed for package management, with its binary diverted. The image exposes the Git and Bash executables listed above.

| Package | Version |
| --- | --- |
| `bash` | `5.2.37-2+b10` |
| `bsdutils` | `1:2.42.4-1` |
| `ca-certificates` | `20250419+deb13u1` |
| `coreutils` | `9.7-3` |
| `curl` | `8.24.0-1` |
| `dash` | `0.5.12-12` |
| `diffutils` | `1:3.10-4` |
| `findutils` | `4.10.0-3` |
| `gawk` | `1:5.3.2-1 (amd64) / 1:5.3.2-1+b1 (arm64)` |
| `git` | `1:2.47.3-0+deb13u1` |
| `grep` | `3.11-4 (amd64) / 3.11-4+b1 (arm64)` |
| `gzip` | `1.13-1+deb13u1` |
| `libacl1` | `2.4.0-2` |
| `libblkid1` | `2.42.4-1` |
| `libc-bin` | `2.44-7` |
| `libc-gconv-modules-extra` | `2.44-7` |
| `libc-l10n` | `2.44-7` |
| `libc6` | `2.44-7` |
| `libcurl3t64-gnutls` | `8.24.0-1` |
| `libcurl4-gnutls` | `8.24.0-1` |
| `libcurl4t64` | `8.24.0-1` |
| `liberror-perl` | `0.17032-1` |
| `libexpat1` | `2.11.0-2` |
| `libgnutls30t64` | `3.8.14-2` |
| `libgssapi-krb5-2` | `1.22.3-1` |
| `libk5crypto3` | `1.22.3-1` |
| `libkrb5-3` | `1.22.3-1` |
| `libkrb5support0` | `1.22.3-1` |
| `liblastlog2-2` | `2.42.4-1` |
| `liblzma5` | `5.8.5-2` |
| `libmount1` | `2.42.4-1` |
| `libncursesw6` | `6.6+20260608-2` |
| `libnghttp3-9` | `1.17.0-1` |
| `libngtcp2-16` | `1.24.0-1` |
| `libngtcp2-crypto-gnutls8` | `1.24.0-1` |
| `libngtcp2-crypto-ossl0` | `1.24.0-1` |
| `libp11-kit0` | `0.26.6-2` |
| `libperl5.44` | `5.44.0-4` |
| `libseccomp2` | `2.6.2-2` |
| `libsmartcols1` | `2.42.4-1` |
| `libsqlite3-0` | `3.55.0-1` |
| `libsystemd0` | `263-1` |
| `libtinfo6` | `6.6+20260608-2` |
| `libudev1` | `263-1` |
| `libuuid1` | `2.42.4-1` |
| `libx11-6` | `2:1.8.14-1` |
| `libx11-data` | `2:1.8.14-1` |
| `libxrender1` | `1:0.9.13-1` |
| `locales` | `2.44-7` |
| `login` | `1:4.16.0-2+really2.42.4-1` |
| `make` | `4.4.1-2` |
| `media-types` | `13.0.0` |
| `mount` | `2.42.4-1` |
| `ncurses-base` | `6.6+20260608-2` |
| `ncurses-bin` | `6.6+20260608-2` |
| `netbase` | `6.5` |
| `netcat-openbsd` | `1.229-1` |
| `openssl` | `3.5.10-1~deb13u1` |
| `perl` | `5.44.0-4` |
| `perl-base` | `5.44.0-4` |
| `perl-modules-5.44` | `5.44.0-4` |
| `procps` | `2:4.0.4-9` |
| `sed` | `4.9-2+deb13u1` |
| `tar` | `1.35+dfsg-3.1` |
| `tini` | `0.19.0-3+b8` |
| `tzdata` | `2026f-0+deb13u1` |
| `unzip` | `6.0-32` |
| `util-linux` | `2.42.4-1` |
| `wget` | `1.25.0-3` |
| `xz-utils` | `5.8.5-2` |
| `zip` | `3.0-15+deb13u1` |

## `ci-net`

The runtime inherits `ci-base` and adds these snapshot-pinned packages on both architectures. WireGuard kernel support is a Docker host prerequisite; no kernel image or `wireguard` metapackage is installed.

| Package | Version |
| --- | --- |
| `iproute2` | `6.15.0-1` |
| `iputils-ping` | `3:20250605-1 (amd64) / 3:20250605-1+b1 (arm64)` |
| `libpcap0.8t64` | `1.11.1-1` |
| `nftables` | `1.1.3-1` |
| `tcpdump` | `4.99.5-2` |
| `wireguard-tools` | `1.0.20210914-3` |

## `ci-go`

| Component | Version |
| --- | --- |
| `Go` | `1.27.5` |
| `libxml2` | `2.12.7+dfsg+really2.9.14-2.4` |
| `linux-libc-dev` | `7.3.11-1` |
| `Hurl` | `8.1.0` |
| `sqlc` | `1.32.0` |
| `goose` | `3.30.2` |
| `golangci-lint` | `2.16.0` |
| `goimports` | `0.54.0` |
| `govulncheck` | `1.11.0` |

## `ci-node`

| Component | Version |
| --- | --- |
| `Node.js` | `26.15.1` |
| `npm` | `12.2.3` |
| `pnpm` | `12.31.0` |
| `markdownlint-cli2` | `0.25.0` |
| `@redocly/cli` | `2.99.0` |

## `ci-vite`

| Component | Version |
| --- | --- |
| `@typescript/native` | `7.1.2` |
| `TypeScript compatibility package` | `6.0.2` |
| `TypeScript legacy compiler` | `6.0.3` |
| `vite` | `8.4.6` |
| `vitest` | `5.1.2` |
| `@vitest/coverage-v8` | `5.1.2` |
| `oxlint` | `1.100.0` |
| `oxlint-tsgolint` | `7.1.2000` |
| `oxfmt` | `0.85.0` |

## `ci-playwright`

| Component | Version |
| --- | --- |
| `@playwright/test` | `1.66.1` |

| Package | Version |
| --- | --- |
| `fontconfig` | `2.17.1-5` |
| `fontconfig-config` | `2.17.1-5` |
| `libasound2-data` | `1.2.16.1-3` |
| `libasound2t64` | `1.2.16.1-3` |
| `libavahi-client3` | `0.8-22` |
| `libavahi-common3` | `0.8-22` |
| `libavahi-common-data` | `0.8-22` |
| `libcups2t64` | `2.4.21-2` |
| `libfontconfig1` | `2.17.1-5` |
| `libfontenc1` | `1:1.1.10-1` |
| `libglib2.0-0t64` | `2.90.3-1` |
| `libharfbuzz0b` | `14.4.0+ds-1` |
| `libnspr4` | `2:4.41-1` |
| `libnss3` | `2:3.134-1` |
| `libpango-1.0-0` | `1.58.3-1` |
| `libpcre2-8-0` | `10.49-1` |
| `libx11-xcb1` | `2:1.8.14-1` |
| `libxfont2` | `1:2.0.10-1` |
| `libxi6` | `2:1.8.4-1` |
| `libxml2` | `2.12.7+dfsg+really2.9.14-2.4` |
| `libxpm4` | `1:3.5.20-1` |
| `xserver-common` | `2:21.1.26-1` |
| `xvfb` | `2:21.1.26-1` |

## `ci-postgres`

The pinned pgvector image supplies PostgreSQL `19.0` at PGDG package revision `19.0-2.pgdg13+1`.

| Component | Version |
| --- | --- |
| `PostgreSQL` | `19` |
| `pgvector` | `1.0.0` |
| `gosu` | `1.20` |

| Package | Version |
| --- | --- |
| `bsdutils` | `1:2.42.4-1` |
| `dirmngr` | `2.4.9-10` |
| `gnupg` | `2.4.9-10` |
| `gnupg-l10n` | `2.4.9-10` |
| `gpg` | `2.4.9-10` |
| `gpg-agent` | `2.4.9-10` |
| `gpgconf` | `2.4.9-10` |
| `gpgsm` | `2.4.9-10` |
| `libacl1` | `2.4.0-2` |
| `libblkid1` | `2.42.4-1` |
| `libc-bin` | `2.44-7` |
| `libc-gconv-modules-extra` | `2.44-7` |
| `libc-l10n` | `2.44-7` |
| `libc6` | `2.44-7` |
| `libgcrypt20` | `1.12.5-2` |
| `libgnutls30t64` | `3.8.14-2` |
| `libgpg-error0` | `1.62-2` |
| `libgssapi-krb5-2` | `1.22.3-1` |
| `libk5crypto3` | `1.22.3-1` |
| `libkrb5-3` | `1.22.3-1` |
| `libkrb5support0` | `1.22.3-1` |
| `libksba8` | `1.9.2-2` |
| `liblastlog2-2` | `2.42.4-1` |
| `liblzma5` | `5.8.5-2` |
| `libmount1` | `2.42.4-1` |
| `libncursesw6` | `6.6+20260608-2` |
| `libp11-kit0` | `0.26.6-2` |
| `libperl5.44` | `5.44.0-4` |
| `libseccomp2` | `2.6.2-2` |
| `libsmartcols1` | `2.42.4-1` |
| `libsqlite3-0` | `3.55.0-1` |
| `libsystemd0` | `263-1` |
| `libtext-charwidth-perl` | `0.04-12+b2` |
| `libtinfo6` | `6.6+20260608-2` |
| `libudev1` | `263-1` |
| `libuuid1` | `2.42.4-1` |
| `libxml2` | `2.12.7+dfsg+really2.9.14-2.4` |
| `locales` | `2.44-7` |
| `login` | `1:4.16.0-2+really2.42.4-1` |
| `mount` | `2.42.4-1` |
| `ncurses-base` | `6.6+20260608-2` |
| `ncurses-bin` | `6.6+20260608-2` |
| `perl` | `5.44.0-4` |
| `perl-base` | `5.44.0-4` |
| `perl-modules-5.44` | `5.44.0-4` |
| `util-linux` | `2.42.4-1` |
| `xz-utils` | `5.8.5-2` |
