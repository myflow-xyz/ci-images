#!/usr/bin/env bash

set -euo pipefail

if [[ $# -ne 3 && $# -ne 4 ]]; then
	printf 'usage: %s <image> <output-json> <parent-reference> [go-builder-reference]\n' "$0" >&2
	exit 64
fi

name=$1
output_file=$2
parent_reference=$3
go_reference=${4:-}

case "$name" in
base | go | node | playwright | postgres | vite | utils | net) ;;
*)
	printf 'unsupported image: %s\n' "$name" >&2
	exit 64
	;;
esac

repository_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
manifest="${repository_root}/manifests/versions.json"

json() {
	jq -r "$1" "$manifest"
}

image_reference() {
	local image=$1
	jq -r \
		--arg image "$image" \
		'.upstream_images[$image] | "\(.reference)@\(.digest)"' \
		"$manifest"
}

sha256_file() {
	if command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$1" | awk '{print $1}'
	else
		shasum -a 256 "$1" | awk '{print $1}'
	fi
}

expected_parent=
case "$name" in
go | node | utils | net) expected_parent=base ;;
vite) expected_parent=node ;;
playwright) expected_parent=vite ;;
esac

if [[ -n $expected_parent ]]; then
	expected_parent_image=$(json ".images.${expected_parent}.name")
	parent_digest=${parent_reference##*@}
	if [[ ! $parent_digest =~ ^sha256:[0-9a-f]{64}$ ||
		$parent_reference != "${expected_parent_image}@${parent_digest}" ]]; then
		printf 'invalid parent reference for %s: %s\n' \
			"$name" \
			"$parent_reference" \
			>&2
		exit 1
	fi
elif [[ -n $parent_reference ]]; then
	printf 'image %s does not accept a parent reference\n' "$name" >&2
	exit 1
fi

if [[ $name == utils ]]; then
	expected_go_image=$(json '.images.go.name')
	go_digest=${go_reference##*@}
	if [[ ! $go_digest =~ ^sha256:[0-9a-f]{64}$ ||
		$go_reference != "${expected_go_image}@${go_digest}" ]]; then
		printf 'utils requires a verified digest-pinned ci-go build image\n' >&2
		exit 1
	fi
elif [[ -n $go_reference ]]; then
	printf 'image %s does not accept a Go build image\n' "$name" >&2
	exit 1
fi

revision=${GITHUB_SHA:?GITHUB_SHA is not set}
run_attempt=${GITHUB_RUN_ATTEMPT:?GITHUB_RUN_ATTEMPT is not set}
run_id=${GITHUB_RUN_ID:?GITHUB_RUN_ID is not set}
sbom_generator=${CI_IMAGES_SBOM_GENERATOR:?CI_IMAGES_SBOM_GENERATOR is not set}
platform=${CI_IMAGES_PLATFORM:?CI_IMAGES_PLATFORM is not set}

case "$platform" in
linux/amd64 | linux/arm64) ;;
*)
	printf 'unsupported publication platform: %s\n' "$platform" >&2
	exit 1
	;;
esac
architecture=${platform#linux/}

if [[ ! $revision =~ ^[0-9a-f]{40}$ ]]; then
	printf 'invalid source revision: %s\n' "$revision" >&2
	exit 1
fi
if [[ ! $run_id =~ ^[1-9][0-9]*$ ||
	! $run_attempt =~ ^[1-9][0-9]*$ ]]; then
	printf 'invalid workflow run identity: %s/%s\n' \
		"$run_id" "$run_attempt" >&2
	exit 1
fi
if [[ ! $sbom_generator =~ ^docker\.io/docker/buildkit-syft-scanner@sha256:[0-9a-f]{64}$ ]]; then
	printf 'SBOM generator is not pinned to the expected image: %s\n' \
		"$sbom_generator" >&2
	exit 1
fi

assert_published_index() {
	local reference=$1
	local raw_index
	local actual_platforms
	local attestation_count

	raw_index=$(docker buildx imagetools inspect "$reference" --raw)
	actual_platforms=$(
		jq -r '
			[
				.manifests[] |
					select(.platform.os == "linux") |
					"\(.platform.os)/\(.platform.architecture)"
			] |
			unique |
			sort |
			join(",")
		' <<<"$raw_index"
	)
	if [[ $actual_platforms != "$platform" ]]; then
		printf \
			'published index has unexpected platforms: %s (%s)\n' \
			"$reference" \
			"$actual_platforms" \
			>&2
		exit 1
	fi

	attestation_count=$(
		jq '
			[
				.manifests[] |
					select(
						.platform.os == "unknown" and
						.platform.architecture == "unknown" and
						.annotations["vnd.docker.reference.type"] ==
							"attestation-manifest"
					)
			] |
			length
		' <<<"$raw_index"
	)
	if ((attestation_count < 1)); then
		printf 'published index has no per-platform attestations: %s\n' \
			"$reference" >&2
		exit 1
	fi
}

temporary_directory=$(mktemp -d)
trap 'rm -rf "$temporary_directory"' EXIT

build_created=$(git -C "$repository_root" show -s --format=%cI "$revision")
manifest_sha=$(sha256_file "$manifest")
candidate_image=$(json ".images.${name}.name")
expected_image="ghcr.io/myflow-xyz/ci-${name}"

if [[ $candidate_image != "$expected_image" ]]; then
	printf 'invalid image name for %s: %s\n' "$name" "$candidate_image" >&2
	exit 1
fi

candidate_tag="${candidate_image}:candidate-${run_id}-${run_attempt}-${architecture}"
metadata_file="${temporary_directory}/${name}-metadata.json"
common_build_args=(
	--build-arg "BUILD_CREATED=${build_created}"
	--build-arg "BUILD_REVISION=${revision}"
	--build-arg "MANIFEST_SHA=${manifest_sha}"
)

publish_image() {
	docker buildx build \
		--pull \
		--platform "$platform" \
		--file "${repository_root}/images/${name}/Dockerfile" \
		--tag "$candidate_tag" \
		--push \
		--metadata-file "$metadata_file" \
		--cache-from "type=gha,scope=${name}-${architecture}" \
		--cache-to "type=gha,mode=max,scope=${name}-${architecture}" \
		--provenance mode=max,version=v1 \
		--attest "type=sbom,generator=${sbom_generator}" \
		"${common_build_args[@]}" \
		"$@" \
		"$repository_root"
}

case "$name" in
utils)
	publish_image \
		--build-arg "BASE_IMAGE=${parent_reference}" \
		--build-arg "GO_IMAGE=${go_reference}" \
		--build-arg "GO_VERSION=$(json '.tools.go.runtime')"
	;;
base)
	debian_image=$(image_reference debian)
	publish_image \
		--build-arg "BASE_IMAGE=${debian_image}" \
		--build-arg "CI_GID=$(json '.ci_user.gid')" \
		--build-arg "CI_UID=$(json '.ci_user.uid')" \
		--build-arg "DEBIAN_SNAPSHOT=$(json '.debian_snapshot')" \
		--build-arg \
		"DEBIAN_UPDATES_SNAPSHOT=$(json '.debian_updates_snapshot')" \
		--build-arg \
		"DEBIAN_ADDITIONAL_UPDATES_SNAPSHOT=$(json '.debian_additional_updates_snapshot')" \
		--build-arg "EXPAT_ASSET_URL_AMD64=$(json '.tools.base.libexpat.assets.amd64.url')" \
		--build-arg "EXPAT_ASSET_URL_ARM64=$(json '.tools.base.libexpat.assets.arm64.url')" \
		--build-arg "EXPAT_SHA256_AMD64=$(json '.tools.base.libexpat.assets.amd64.sha256')" \
		--build-arg "EXPAT_SHA256_ARM64=$(json '.tools.base.libexpat.assets.arm64.sha256')" \
		--build-arg \
		"ACTIONLINT_VERSION=$(json '.tools.base.actionlint.version')" \
		--build-arg \
		"ACTIONLINT_X_SYS_VERSION=$(json '.tools.base.actionlint.dependency_overrides["golang.org/x/sys"]')" \
		--build-arg \
		"ACTIONLINT_X_NET_VERSION=$(json '.tools.base.actionlint.dependency_overrides["golang.org/x/net"]')" \
		--build-arg "BASH_RELEASE=$(json '.tools.base.bash.release')" \
		--build-arg \
		"BASH_PATCHLEVEL=$(json '.tools.base.bash.patchlevel')" \
		--build-arg \
		"BASH_SHA256=$(json '.tools.base.bash.asset.sha256')" \
		--build-arg "DOCKER_VERSION=$(json '.tools.base.docker.version')" \
		--build-arg "DOCKER_COMMIT=$(json '.tools.base.docker.commit')" \
		--build-arg \
		"DOCKER_X_NET_VERSION=$(json '.tools.base.docker.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"DOCKER_GO_JOSE_VERSION=$(json '.tools.base.docker.dependency_overrides["github.com/go-jose/go-jose/v4"]')" \
		--build-arg "BUILDX_VERSION=$(json '.tools.base.buildx.version')" \
		--build-arg "BUILDX_MODULE_SUM=$(json '.tools.base.buildx.module_sum')" \
		--build-arg "BUILDX_COMMIT=$(json '.tools.base.buildx.commit')" \
		--build-arg "BUILDX_GO_ARCHIVE_VERSION=$(json '.tools.base.buildx.dependency_overrides["github.com/moby/go-archive"]')" \
		--build-arg "BUILDX_X_NET_VERSION=$(json '.tools.base.buildx.dependency_overrides["golang.org/x/net"]')" \
		--build-arg "COMPOSE_VERSION=$(json '.tools.base.compose.version')" \
		--build-arg \
		"COMPOSE_COMPRESS_VERSION=$(json '.tools.base.compose.dependency_overrides["github.com/klauspost/compress"]')" \
		--build-arg \
		"COMPOSE_OTEL_SDK_VERSION=$(json '.tools.base.compose.dependency_overrides["go.opentelemetry.io/otel/sdk"]')" \
		--build-arg \
		"COMPOSE_X_NET_VERSION=$(json '.tools.base.compose.dependency_overrides["golang.org/x/net"]')" \
		--build-arg "GH_VERSION=$(json '.tools.base.gh.version')" \
		--build-arg "GH_ASSET_URL_AMD64=$(json '.tools.base.gh.assets.amd64.url')" \
		--build-arg "GH_ASSET_URL_ARM64=$(json '.tools.base.gh.assets.arm64.url')" \
		--build-arg "GH_SHA256_AMD64=$(json '.tools.base.gh.assets.amd64.sha256')" \
		--build-arg "GH_SHA256_ARM64=$(json '.tools.base.gh.assets.arm64.sha256')" \
		--build-arg \
		"GIT_VERSION=$(json '.tools.base.git.version')" \
		--build-arg \
		"GIT_SHA256=$(json '.tools.base.git.asset.sha256')" \
		--build-arg \
		"GIT_LFS_VERSION=$(json '.tools.base.git_lfs.version')" \
		--build-arg \
		"GIT_LFS_COMPRESS_VERSION=$(json '.tools.base.git_lfs.dependency_overrides["github.com/klauspost/compress"]')" \
		--build-arg \
		"GIT_LFS_X_NET_VERSION=$(json '.tools.base.git_lfs.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"GIT_LFS_X_CRYPTO_VERSION=$(json '.tools.base.git_lfs.dependency_overrides["golang.org/x/crypto"]')" \
		--build-arg \
		"GITLEAKS_VERSION=$(json '.tools.base.gitleaks.version')" \
		--build-arg \
		"GITLEAKS_COMPRESS_VERSION=$(json '.tools.base.gitleaks.dependency_overrides["github.com/klauspost/compress"]')" \
		--build-arg \
		"GITLEAKS_BROTLI_VERSION=$(json '.tools.base.gitleaks.dependency_overrides["github.com/andybalholm/brotli"]')" \
		--build-arg \
		"GITLEAKS_RARDECODE_VERSION=$(json '.tools.base.gitleaks.dependency_overrides["github.com/nwaples/rardecode/v2"]')" \
		--build-arg \
		"GITLEAKS_X_CRYPTO_VERSION=$(json '.tools.base.gitleaks.dependency_overrides["golang.org/x/crypto"]')" \
		--build-arg \
		"GITLEAKS_XZ_VERSION=$(json '.tools.base.gitleaks.dependency_overrides["github.com/ulikunitz/xz"]')" \
		--build-arg "JQ_VERSION=$(json '.tools.base.jq.version')" \
		--build-arg \
		"JQ_ASSET_URL_AMD64=$(json '.tools.base.jq.assets.amd64.url')" \
		--build-arg \
		"JQ_ASSET_URL_ARM64=$(json '.tools.base.jq.assets.arm64.url')" \
		--build-arg \
		"JQ_SHA256_AMD64=$(json '.tools.base.jq.assets.amd64.sha256')" \
		--build-arg \
		"JQ_SHA256_ARM64=$(json '.tools.base.jq.assets.arm64.sha256')" \
		--build-arg \
		"OSV_SCANNER_VERSION=$(json '.tools.base.osv_scanner.version')" \
		--build-arg \
		"OSV_SCANNER_X_NET_VERSION=$(json '.tools.base.osv_scanner.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"OSV_SCANNER_MODERNC_LIBC_VERSION=$(json '.tools.base.osv_scanner.dependency_overrides["modernc.org/libc"]')" \
		--build-arg \
		"OSV_SCANNER_MODERNC_SQLITE_VERSION=$(json '.tools.base.osv_scanner.dependency_overrides["modernc.org/sqlite"]')" \
		--build-arg \
		"OSV_SCANNER_OTEL_TRACE_VERSION=$(json '.tools.base.osv_scanner.dependency_overrides["go.opentelemetry.io/otel/trace"]')" \
		--build-arg \
		"PYTHON_VERSION=$(json '.tools.base.python.version')" \
		--build-arg \
		"PYTHON_ASSET_URL=$(json '.tools.base.python.asset.url')" \
		--build-arg \
		"PYTHON_SHA256=$(json '.tools.base.python.asset.sha256')" \
		--build-arg \
		"GO_VERSION=$(json '.tools.go.runtime')" \
		--build-arg \
		"GO_SHA256_AMD64=$(json '.tools.go.assets.amd64.sha256')" \
		--build-arg \
		"GO_SHA256_ARM64=$(json '.tools.go.assets.arm64.sha256')" \
		--build-arg \
		"SHELLSPEC_VERSION=$(json '.tools.base.shellspec.version')" \
		--build-arg \
		"SHELLSPEC_SHA256=$(json '.tools.base.shellspec.asset.sha256')" \
		--build-arg \
		"RIPGREP_VERSION=$(json '.tools.base.ripgrep.version')" \
		--build-arg \
		"RIPGREP_ASSET_URL_AMD64=$(json '.tools.base.ripgrep.assets.amd64.url')" \
		--build-arg \
		"RIPGREP_ASSET_URL_ARM64=$(json '.tools.base.ripgrep.assets.arm64.url')" \
		--build-arg \
		"RIPGREP_SHA256_AMD64=$(json '.tools.base.ripgrep.assets.amd64.sha256')" \
		--build-arg \
		"RIPGREP_SHA256_ARM64=$(json '.tools.base.ripgrep.assets.arm64.sha256')" \
		--build-arg \
		"SHELLCHECK_VERSION=$(json '.tools.base.shellcheck.version')" \
		--build-arg \
		"SHELLCHECK_ASSET_URL_AMD64=$(json '.tools.base.shellcheck.assets.amd64.url')" \
		--build-arg \
		"SHELLCHECK_ASSET_URL_ARM64=$(json '.tools.base.shellcheck.assets.arm64.url')" \
		--build-arg \
		"SHELLCHECK_SHA256_AMD64=$(json '.tools.base.shellcheck.assets.amd64.sha256')" \
		--build-arg \
		"SHELLCHECK_SHA256_ARM64=$(json '.tools.base.shellcheck.assets.arm64.sha256')" \
		--build-arg "SHFMT_VERSION=$(json '.tools.base.shfmt.version')" \
		--build-arg "TRIVY_VERSION=$(json '.tools.base.trivy.version')" \
		--build-arg \
		"TRIVY_MOBY_USER_VERSION=$(json '.tools.base.trivy.dependency_overrides["github.com/moby/sys/user"]')" \
		--build-arg \
		"TRIVY_COMPRESS_VERSION=$(json '.tools.base.trivy.dependency_overrides["github.com/klauspost/compress"]')" \
		--build-arg \
		"TRIVY_X_NET_VERSION=$(json '.tools.base.trivy.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"TRIVY_MODERNC_LIBC_VERSION=$(json '.tools.base.trivy.dependency_overrides["modernc.org/libc"]')" \
		--build-arg \
		"TRIVY_MODERNC_SQLITE_VERSION=$(json '.tools.base.trivy.dependency_overrides["modernc.org/sqlite"]')" \
		--build-arg \
		"TRIVY_GO_JOSE_VERSION=$(json '.tools.base.trivy.dependency_overrides["github.com/go-jose/go-jose/v4"]')" \
		--build-arg \
		"TRIVY_GRPC_VERSION=$(json '.tools.base.trivy.dependency_overrides["google.golang.org/grpc"]')" \
		--build-arg \
		"TRIVY_OTEL_SDK_VERSION=$(json '.tools.base.trivy.dependency_overrides["go.opentelemetry.io/otel/sdk"]')" \
		--build-arg "YQ_VERSION=$(json '.tools.base.yq.version')" \
		--build-arg \
		"YQ_X_NET_VERSION=$(json '.tools.base.yq.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"YQ_X_TEXT_VERSION=$(json '.tools.base.yq.dependency_overrides["golang.org/x/text"]')"
	;;
go)
	publish_image \
		--build-arg "BASE_IMAGE=${parent_reference}" \
		--build-arg "GO_VERSION=$(json '.tools.go.runtime')" \
		--build-arg \
		"GO_SHA256_AMD64=$(json '.tools.go.assets.amd64.sha256')" \
		--build-arg \
		"GO_SHA256_ARM64=$(json '.tools.go.assets.arm64.sha256')" \
		--build-arg "HURL_VERSION=$(json '.tools.go.hurl.version')" \
		--build-arg "LINUX_LIBC_DEV_ASSET_URL=$(json '.tools.go.linux_libc_dev.asset.url')" \
		--build-arg "LINUX_LIBC_DEV_SHA256=$(json '.tools.go.linux_libc_dev.asset.sha256')" \
		--build-arg "LINUX_LIBC_DEV_VERSION=$(json '.tools.go.linux_libc_dev.version')" \
		--build-arg "LIBXML2_VERSION=$(json '.tools.go.libxml2.version')" \
		--build-arg "BUILDER_IMAGE=$(json '.upstream_images.debian | "\(.reference)@\(.digest)"')" \
		--build-arg "DEBIAN_SNAPSHOT=$(json '.debian_snapshot')" \
		--build-arg "HURL_SOURCE_URL=$(json '.tools.go.hurl.source_archive.url')" \
		--build-arg "HURL_SOURCE_SHA256=$(json '.tools.go.hurl.source_archive.sha256')" \
		--build-arg "RUST_VERSION=$(json '.build_dependencies.rust.version')" \
		--build-arg "BROTLI_ASSET_URL=$(json '.build_dependencies.brotli.asset.url')" \
		--build-arg "BROTLI_SHA256=$(json '.build_dependencies.brotli.asset.sha256')" \
		--build-arg "CURL_ASSET_URL=$(json '.build_dependencies.curl.asset.url')" \
		--build-arg "CURL_SHA256=$(json '.build_dependencies.curl.asset.sha256')" \
		--build-arg "OPENSSL_ASSET_URL=$(json '.build_dependencies.openssl.asset.url')" \
		--build-arg "OPENSSL_SHA256=$(json '.build_dependencies.openssl.asset.sha256')" \
		--build-arg "NGHTTP3_ASSET_URL=$(json '.build_dependencies.nghttp3.asset.url')" \
		--build-arg "NGHTTP3_SHA256=$(json '.build_dependencies.nghttp3.asset.sha256')" \
		--build-arg "NGTCP2_ASSET_URL=$(json '.build_dependencies.ngtcp2.asset.url')" \
		--build-arg "NGTCP2_SHA256=$(json '.build_dependencies.ngtcp2.asset.sha256')" \
		--build-arg "RUST_ASSET_URL_AMD64=$(json '.build_dependencies.rust.assets.amd64.url')" \
		--build-arg "RUST_SHA256_AMD64=$(json '.build_dependencies.rust.assets.amd64.sha256')" \
		--build-arg "RUST_ASSET_URL_ARM64=$(json '.build_dependencies.rust.assets.arm64.url')" \
		--build-arg "RUST_SHA256_ARM64=$(json '.build_dependencies.rust.assets.arm64.sha256')" \
		--build-arg "SQLC_VERSION=$(json '.tools.go.sqlc.version')" \
		--build-arg \
		"SQLC_CEL_GO_VERSION=$(json '.tools.go.sqlc.dependency_overrides["github.com/google/cel-go"]')" \
		--build-arg \
		"SQLC_X_NET_VERSION=$(json '.tools.go.sqlc.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"SQLC_GRPC_VERSION=$(json '.tools.go.sqlc.dependency_overrides["google.golang.org/grpc"]')" \
		--build-arg "GOOSE_VERSION=$(json '.tools.go.goose.version')" \
		--build-arg \
		"GOOSE_COMPRESS_VERSION=$(json '.tools.go.goose.dependency_overrides["github.com/klauspost/compress"]')" \
		--build-arg \
		"GOOSE_X_CRYPTO_VERSION=$(json '.tools.go.goose.dependency_overrides["golang.org/x/crypto"]')" \
		--build-arg \
		"GOOSE_X_NET_VERSION=$(json '.tools.go.goose.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"GOOSE_BROTLI_VERSION=$(json '.tools.go.goose.dependency_overrides["github.com/andybalholm/brotli"]')" \
		--build-arg \
		"GOOSE_GRPC_VERSION=$(json '.tools.go.goose.dependency_overrides["google.golang.org/grpc"]')" \
		--build-arg \
		"GOOSE_MODERNC_LIBC_VERSION=$(json '.tools.go.goose.dependency_overrides["modernc.org/libc"]')" \
		--build-arg \
		"GOOSE_MODERNC_SQLITE_VERSION=$(json '.tools.go.goose.dependency_overrides["modernc.org/sqlite"]')" \
		--build-arg \
		"GOLANGCI_LINT_VERSION=$(json '.tools.go.golangci_lint.version')" \
		--build-arg \
		"GOLANGCI_LINT_X_TEXT_VERSION=$(json '.tools.go.golangci_lint.dependency_overrides["golang.org/x/text"]')" \
		--build-arg \
		"GOIMPORTS_VERSION=$(json '.tools.go.goimports.version')" \
		--build-arg \
		"GOIMPORTS_X_NET_VERSION=$(json '.tools.go.goimports.dependency_overrides["golang.org/x/net"]')" \
		--build-arg \
		"GOVULNCHECK_VERSION=$(json '.tools.go.govulncheck.version')"
	;;
net)
	publish_image --build-arg "BASE_IMAGE=${parent_reference}"
	;;
node)
	publish_image \
		--build-arg "BASE_IMAGE=${parent_reference}" \
		--build-arg "NODE_ASSET_URL_AMD64=$(json '.tools.node.assets.amd64.url')" \
		--build-arg "NODE_ASSET_URL_ARM64=$(json '.tools.node.assets.arm64.url')" \
		--build-arg "NODE_SHA256_AMD64=$(json '.tools.node.assets.amd64.sha256')" \
		--build-arg "NODE_SHA256_ARM64=$(json '.tools.node.assets.arm64.sha256')" \
		--build-arg \
		"MARKDOWNLINT_CLI2_VERSION=$(json '.tools.node.markdownlint_cli2.version')" \
		--build-arg \
		"MARKDOWNLINT_SMOL_TOML_VERSION=$(json '.tools.node.markdownlint_cli2.dependency_overrides["smol-toml"]')" \
		--build-arg \
		"MARKDOWNLINT_KATEX_VERSION=$(json '.tools.node.markdownlint_cli2.dependency_overrides.katex')" \
		--build-arg \
		"NODE_TOOLS_BUNDLE_VERSION=$(json '.tools.node.bundle_version')" \
		--build-arg "NODE_VERSION=$(json '.tools.node.runtime')" \
		--build-arg \
		"NPM_VERSION=$(json '.tools.node.npm.version')" \
		--build-arg \
		"NPM_ASSET_URL=$(json '.tools.node.npm.asset.url')" \
		--build-arg \
		"NPM_BRACE_EXPANSION_VERSION=$(json '.tools.node.npm.dependency_replacements["brace-expansion"]')" \
		--build-arg \
		"NPM_IP_ADDRESS_VERSION=$(json '.tools.node.npm.dependency_replacements["ip-address"]')" \
		--build-arg \
		"NPM_HTTP_CACHE_SEMANTICS_VERSION=$(json '.tools.node.npm.dependency_replacements["http-cache-semantics"]')" \
		--build-arg \
		"NPM_POSTCSS_SELECTOR_PARSER_VERSION=$(json '.tools.node.npm.dependency_replacements["postcss-selector-parser"]')" \
		--build-arg \
		"NPM_SHA256=$(json '.tools.node.npm.asset.sha256')" \
		--build-arg \
		"NPM_TAR_VERSION=$(json '.tools.node.npm.dependency_replacements.tar')" \
		--build-arg \
		"NPM_UNDICI_VERSION=$(json '.tools.node.npm.dependency_replacements.undici')" \
		--build-arg "PNPM_ASSET_URL_AMD64=$(json '.tools.node.pnpm.assets.amd64.url')" \
		--build-arg "PNPM_ASSET_URL_ARM64=$(json '.tools.node.pnpm.assets.arm64.url')" \
		--build-arg "PNPM_SHA256_AMD64=$(json '.tools.node.pnpm.assets.amd64.sha256')" \
		--build-arg "PNPM_SHA256_ARM64=$(json '.tools.node.pnpm.assets.arm64.sha256')" \
		--build-arg "PNPM_VERSION=$(json '.tools.node.pnpm.version')" \
		--build-arg "REDOCLY_VERSION=$(json '.tools.node.redocly')"
	;;
vite)
	publish_image \
		--build-arg "BASE_IMAGE=${parent_reference}" \
		--build-arg "GO_VERSION=$(json '.tools.go.runtime')" \
		--build-arg \
		"GO_SHA256_AMD64=$(json '.tools.go.assets.amd64.sha256')" \
		--build-arg \
		"GO_SHA256_ARM64=$(json '.tools.go.assets.arm64.sha256')" \
		--build-arg \
		"VITE_TOOLS_BUNDLE_VERSION=$(json '.tools.vite.bundle_version')" \
		--build-arg \
		"TYPESCRIPT_VERSION=$(json '.tools.vite.typescript')" \
		--build-arg \
		"TYPESCRIPT_GO_SOURCE=$(json '.tools.vite.typescript_source.repository')" \
		--build-arg \
		"TYPESCRIPT_GO_COMMIT=$(json '.tools.vite.typescript_source.commit')" \
		--build-arg \
		"TYPESCRIPT_X_TEXT_VERSION=$(json '.tools.vite.typescript_source.dependency_overrides["golang.org/x/text"]')" \
		--build-arg \
		"TYPESCRIPT_LEGACY_COMPAT_PACKAGE_VERSION=$(json '.tools.vite.typescript_legacy.compat_package')" \
		--build-arg \
		"TYPESCRIPT_LEGACY_COMPILER_VERSION=$(json '.tools.vite.typescript_legacy.compiler')" \
		--build-arg "VITE_VERSION=$(json '.tools.vite.vite')" \
		--build-arg "VITEST_VERSION=$(json '.tools.vite.vitest')" \
		--build-arg "OXLINT_VERSION=$(json '.tools.vite.oxlint')" \
		--build-arg \
		"OXLINT_TSGOLINT_VERSION=$(json '.tools.vite.oxlint_tsgolint')" \
		--build-arg \
		"OXLINT_TSGOLINT_SOURCE=$(json '.tools.vite.oxlint_tsgolint_source.repository')" \
		--build-arg \
		"OXLINT_TSGOLINT_COMMIT=$(json '.tools.vite.oxlint_tsgolint_source.commit')" \
		--build-arg \
		"OXLINT_TSGOLINT_X_TEXT_VERSION=$(json '.tools.vite.oxlint_tsgolint_source.dependency_overrides["golang.org/x/text"]')" \
		--build-arg "OXFMT_VERSION=$(json '.tools.vite.oxfmt')"
	;;
playwright)
	publish_image \
		--build-arg "BASE_IMAGE=${parent_reference}" \
		--build-arg \
		"PLAYWRIGHT_VERSION=$(json '.tools.playwright.version')"
	;;
postgres)
	pgvector_image=$(image_reference pgvector)
	publish_image \
		--build-arg "PGVECTOR_IMAGE=${pgvector_image}" \
		--build-arg "DEBIAN_SNAPSHOT=$(json '.debian_snapshot')" \
		--build-arg \
		"DEBIAN_UPDATES_SNAPSHOT=$(json '.debian_updates_snapshot')" \
		--build-arg \
		"DEBIAN_ADDITIONAL_UPDATES_SNAPSHOT=$(json '.debian_additional_updates_snapshot')" \
		--build-arg "GO_VERSION=$(json '.tools.go.runtime')" \
		--build-arg \
		"GO_SHA256_AMD64=$(json '.tools.go.assets.amd64.sha256')" \
		--build-arg \
		"GO_SHA256_ARM64=$(json '.tools.go.assets.arm64.sha256')" \
		--build-arg \
		"GOSU_VERSION=$(json '.tools.postgres.gosu.version')" \
		--build-arg \
		"GOSU_COMMIT=$(json '.tools.postgres.gosu.commit')" \
		--build-arg \
		"GOSU_MOBY_USER_VERSION=$(json '.tools.postgres.gosu.dependency_overrides["github.com/moby/sys/user"]')" \
		--build-arg \
		"GOSU_X_SYS_VERSION=$(json '.tools.postgres.gosu.dependency_overrides["golang.org/x/sys"]')" \
		--build-arg \
		"PGVECTOR_VERSION=$(json '.tools.postgres.pgvector')" \
		--build-arg \
		"POSTGRES_VERSION=$(json '.tools.postgres.postgres')"
	;;
esac

digest=$(jq -r '."containerimage.digest"' "$metadata_file")
if [[ ! $digest =~ ^sha256:[0-9a-f]{64}$ ]]; then
	printf 'invalid published digest for %s: %s\n' "$name" "$digest" >&2
	exit 1
fi

reference="${candidate_image}@${digest}"
assert_published_index "$reference"

jq -n \
	--arg name "$name" \
	--arg image "$candidate_image" \
	--arg digest "$digest" \
	--arg ref "$reference" \
	--arg candidate "$candidate_tag" \
	--arg platform "$platform" \
	'{
		name: $name,
		image: $image,
		digest: $digest,
		ref: $ref,
		candidate: $candidate,
		platform: $platform
	}' \
	>"$output_file"
