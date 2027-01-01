# `ci-node`

`ghcr.io/myflow-xyz/ci-node` extends [`ci-base`](base.md) for generic Node.js CI tasks that do not require the Vite frontend toolchain.

## Included tools

The initial image contract includes:

- Node.js 26.15.1 from a checksum-pinned official Linux binary archive;
- npm and npx 12.2.3 from a hash-verified release artifact;
- pnpm 12.31.0 from a checksum-pinned official Linux binary archive;
- `markdownlint-cli2` 0.25.0;
- Redocly CLI 2.99.0 for OpenAPI validation;
- explicit npm and pnpm cache paths.

Node and pnpm use the official glibc binaries for the target architecture. Image builds verify their SHA-256 hashes and install them without compiling either tool. Node retains the upstream runtime features and bundled libraries, including full ICU and Temporal support.

The npm release artifact is hash-verified, and its reviewed bundled dependency replacements are installed from a committed lockfile. They include `undici` 6.x, `postcss-selector-parser`, `glob` 15, `path-scurry` 4 and `minimatch` 11. The `http-cache-semantics` replacement uses the current compatible 4.3.0 release. Its remaining advisory scenario is recorded in the [stable toolchain qualification][security]. The Markdown tool lockfile overrides `smol-toml`, KaTeX, and `markdown-it` with their reviewed fixed releases. Other Node tool dependency trees are installed from committed lockfiles into immutable versioned directories. Stable command links are exposed through `/opt/ci-tools/bin`.

npm 12.2.3 and the node-gyp helper bundled with pnpm 12.31.0 use the locked `tar` 8.2.4 package. The image build applies a [version-specific patch](../../images/node/npm-runtime/npm-12.2.3-tar-8.patch) to npm, pacote, libnpmdiff, and node-gyp so they can read and write archives with tar 8. The patch records the source revisions and requires no manual compilation. Remove it when a published npm release supports tar 8 and passes the archive smoke test. [Upstream migration](https://github.com/npm/cli/issues/10404)

The pnpm release archive includes its native-addon build helpers beside the executable. The image exposes pnpm and pnpx through the image-managed command links. The manifest records the upstream binary URL and checksum for each supported architecture.

The Markdown bundle also applies a source-checked local patch for [GHSA-vfj7-8cjw-p6xm](https://github.com/advisories/GHSA-vfj7-8cjw-p6xm). The parser and recursive tree walkers reject nesting deeper than 128 containers with a controlled syntax error. Regression tests cover string and AST APIs, CLI and configuration globs, and ordinary file selection and lint failures. The build rejects unexpected source hashes so a dependency update requires review of the patch. The upstream package remains identified as `braces` 3.0.3; no patched release is available, so dependency alerts may still report it. Remove the local patch only after adopting and testing an upstream fixed release.

## Runtime environment

This image adds these variables to the [`ci-base` environment](base.md#runtime-environment):

```text
NODE_VERSION=26.15.1
NPM_CONFIG_CACHE=/var/cache/npm
PNPM_CONFIG_STORE_DIR=/var/cache/pnpm/store
```

Image-managed npm, pnpm, and Markdown commands remain in `/opt/ci-tools/bin`.

The native pnpm executable uses the glibc Linux build. On this Debian-based image, `libatomic1` supplies its required `libatomic.so.1` runtime library.

## Dependency authority and caches

Repository lockfiles remain authoritative. Application-owned binaries are run through package scripts or `pnpm exec`, which must resolve the repository-local dependency before an image-global tool.

The writable cache contract is:

```text
npm cache=/var/cache/npm
pnpm store=/var/cache/pnpm/store
```

pnpm creates a store-format directory below the configured store root. pnpm 12.31.0 uses store format `v11`. The manifest records the CLI and store-format versions independently. The caches contain package content only. Do not persist `node_modules`, build output, or a repository workspace.

## Usage

Use `ci-node` for generic Node maintenance, Markdown policy, and OpenAPI jobs.

Frontend projects use [`ci-vite`](vite.md). Browser jobs use [`ci-playwright`](playwright.md).

[security]: ../security/stable-toolchain-qualification.md#cache-library-observation
