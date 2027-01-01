#!/usr/bin/env bash

set -euo pipefail

expected_uid=${EXPECTED_CI_UID:?EXPECTED_CI_UID is not set}
expected_gid=${EXPECTED_CI_GID:?EXPECTED_CI_GID is not set}
expected_go=${EXPECTED_TOOLCHAIN_GO_VERSION:?EXPECTED_TOOLCHAIN_GO_VERSION is not set}
expected_gh_go=${EXPECTED_GH_GO_VERSION:?EXPECTED_GH_GO_VERSION is not set}
expected_python=${EXPECTED_PYTHON_VERSION:?EXPECTED_PYTHON_VERSION is not set}
expected_bash=${EXPECTED_BASH_VERSION:?EXPECTED_BASH_VERSION is not set}
: "${EXPECTED_ACTIONLINT_VERSION:?EXPECTED_ACTIONLINT_VERSION is not set}"
: "${EXPECTED_BUILDX_CONTAINERD_VERSION:?EXPECTED_BUILDX_CONTAINERD_VERSION is not set}"
: "${EXPECTED_BUILDX_GO_ARCHIVE_VERSION:?EXPECTED_BUILDX_GO_ARCHIVE_VERSION is not set}"
: "${EXPECTED_BUILDX_X_NET_VERSION:?EXPECTED_BUILDX_X_NET_VERSION is not set}"
: "${EXPECTED_COMPOSE_CONTAINERD_VERSION:?EXPECTED_COMPOSE_CONTAINERD_VERSION is not set}"
: "${EXPECTED_COMPOSE_OTEL_SDK_VERSION:?EXPECTED_COMPOSE_OTEL_SDK_VERSION is not set}"
: "${EXPECTED_COMPOSE_X_NET_VERSION:?EXPECTED_COMPOSE_X_NET_VERSION is not set}"
: "${EXPECTED_GH_X_CRYPTO_VERSION:?EXPECTED_GH_X_CRYPTO_VERSION is not set}"
: "${EXPECTED_GH_X_NET_VERSION:?EXPECTED_GH_X_NET_VERSION is not set}"
: "${EXPECTED_GIT_LFS_X_NET_VERSION:?EXPECTED_GIT_LFS_X_NET_VERSION is not set}"
: "${EXPECTED_OSV_SCANNER_OTEL_TRACE_VERSION:?EXPECTED_OSV_SCANNER_OTEL_TRACE_VERSION is not set}"
: "${EXPECTED_OSV_SCANNER_X_NET_VERSION:?EXPECTED_OSV_SCANNER_X_NET_VERSION is not set}"
: "${EXPECTED_OTEL_EXPORTERS_VERSION:?EXPECTED_OTEL_EXPORTERS_VERSION is not set}"
: "${EXPECTED_TRIVY_OTEL_SDK_VERSION:?EXPECTED_TRIVY_OTEL_SDK_VERSION is not set}"
: "${EXPECTED_TRIVY_X_NET_VERSION:?EXPECTED_TRIVY_X_NET_VERSION is not set}"
: "${EXPECTED_GITLEAKS_COMPRESS_VERSION:?EXPECTED_GITLEAKS_COMPRESS_VERSION is not set}"
: "${EXPECTED_YQ_X_NET_VERSION:?EXPECTED_YQ_X_NET_VERSION is not set}"
: "${EXPECTED_ACTIONLINT_X_SYS_VERSION:?EXPECTED_ACTIONLINT_X_SYS_VERSION is not set}"
: "${EXPECTED_GH_VERSION:?EXPECTED_GH_VERSION is not set}"
: "${EXPECTED_GIT_VERSION:?EXPECTED_GIT_VERSION is not set}"
: "${EXPECTED_GIT_LFS_VERSION:?EXPECTED_GIT_LFS_VERSION is not set}"
: "${EXPECTED_GIT_LFS_X_CRYPTO_VERSION:?EXPECTED_GIT_LFS_X_CRYPTO_VERSION is not set}"
: "${EXPECTED_GITLEAKS_X_CRYPTO_VERSION:?EXPECTED_GITLEAKS_X_CRYPTO_VERSION is not set}"
: "${EXPECTED_GITLEAKS_XZ_VERSION:?EXPECTED_GITLEAKS_XZ_VERSION is not set}"
: "${EXPECTED_GITLEAKS_RARDECODE_VERSION:?EXPECTED_GITLEAKS_RARDECODE_VERSION is not set}"
: "${EXPECTED_GITLEAKS_VERSION:?EXPECTED_GITLEAKS_VERSION is not set}"
: "${EXPECTED_JQ_VERSION:?EXPECTED_JQ_VERSION is not set}"
: "${EXPECTED_OSV_SCANNER_VERSION:?EXPECTED_OSV_SCANNER_VERSION is not set}"
: "${EXPECTED_RIPGREP_VERSION:?EXPECTED_RIPGREP_VERSION is not set}"
: "${EXPECTED_SHELLCHECK_VERSION:?EXPECTED_SHELLCHECK_VERSION is not set}"
: "${EXPECTED_SHFMT_VERSION:?EXPECTED_SHFMT_VERSION is not set}"
: "${EXPECTED_TRIVY_VERSION:?EXPECTED_TRIVY_VERSION is not set}"
: "${EXPECTED_TRIVY_CONTAINERD_VERSION:?EXPECTED_TRIVY_CONTAINERD_VERSION is not set}"
: "${EXPECTED_TRIVY_MOBY_USER_VERSION:?EXPECTED_TRIVY_MOBY_USER_VERSION is not set}"
: "${EXPECTED_DOCKER_MOBY_USER_VERSION:?EXPECTED_DOCKER_MOBY_USER_VERSION is not set}"
: "${EXPECTED_TRIVY_GRPC_VERSION:?EXPECTED_TRIVY_GRPC_VERSION is not set}"
: "${EXPECTED_YQ_VERSION:?EXPECTED_YQ_VERSION is not set}"
: "${EXPECTED_YQ_X_TEXT_VERSION:?EXPECTED_YQ_X_TEXT_VERSION is not set}"

[[ $(id -u) == "$expected_uid" ]]
[[ $(id -g) == "$expected_gid" ]]
[[ $HOME == /home/ci ]]
[[ $LANG == en_US.utf8 ]]
[[ $LC_ALL == en_US.utf8 ]]
[[ $TMPDIR == /var/tmp ]]
[[ -z ${NODE_VERSION+x} ]]
[[ -z ${NPM_CONFIG_CACHE+x} ]]
[[ -z ${PNPM_CONFIG_STORE_DIR+x} ]]
[[ -z ${XDG_CACHE_HOME+x} ]]
[[ -z ${XDG_CONFIG_HOME+x} ]]
[[ -z ${XDG_DATA_HOME+x} ]]
[[ -z ${XDG_STATE_HOME+x} ]]
[[ $(locale charmap) == UTF-8 ]]
locale -a | grep --line-regexp en_US.utf8 >/dev/null

for bash_path in "$(command -v bash)" /bin/bash /usr/bin/bash; do
	"$bash_path" --version |
		grep --fixed-strings \
			"GNU bash, version ${expected_bash}(" \
			>/dev/null
done
[[ $(getent passwd ci | cut -d: -f7) == /bin/bash ]]
[[ $(dpkg-divert --list /usr/bin/bash) == *'/usr/bin/bash.debian'* ]]

for command in \
	actionlint \
	bash \
	gh \
	git \
	git-lfs \
	gitleaks \
	jq \
	make \
	nc \
	osv-scanner \
	python3 \
	rg \
	shellcheck \
	shellspec \
	shfmt \
	trivy \
	yq; do
	command -v "$command" >/dev/null
done

for package in \
	ca-certificates \
	coreutils \
	curl \
	git \
	grep \
	netcat-openbsd \
	openssl \
	sed \
	tar \
	unzip; do
	[[ $(dpkg-query --show --showformat='${db:Status-Status}' "$package") == installed ]]
done

for package in gh git-lfs jq ripgrep shellcheck; do
	if [[ $(dpkg-query --show --showformat='${db:Status-Status}' "$package" \
		2>/dev/null || true) == installed ]]; then
		printf 'upstream-managed tool installed from Debian: %s\n' "$package" >&2
		exit 1
	fi
done

debian_package_lock=/usr/local/share/ci/debian-packages.lock
[[ -r $debian_package_lock ]]
while IFS='=' read -r package expected_version; do
	[[ -n $package && -n $expected_version ]]
	[[ $(dpkg-query --show --showformat='${Version}' "$package") == "$expected_version" ]]
done <"$debian_package_lock"

git lfs version >/dev/null

# Retain the reviewed libssh2 security update from the Trixie snapshot.
dpkg --compare-versions \
	"$(dpkg-query --show --showformat='${Version}' libssh2-1t64)" \
	ge '1.11.1-1+deb13u2'

[[ $(command -v python3) == /usr/local/bin/python3 ]]
[[ $(python3 --version) == "Python ${expected_python}" ]]

expat_package_version=$(dpkg-query --show --showformat='${Version}' libexpat1)
python3 - "$expected_python" "${expat_package_version%%-*}" <<'PY'
import bz2
import compression.zstd
import ctypes
import dbm.gnu
import json
import lzma
import mimetypes
import pyexpat
import readline
import socket
import sqlite3
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as element_tree
import zlib

assert json.loads("{\"ok\": true}")["ok"]
assert mimetypes.guess_type("artifact.geojson") == ("application/geo+json", None)
assert mimetypes.guess_type("artifact.ics") == ("text/calendar", None)
assert mimetypes.guess_type("artifact.zst") == ("application/zstd", None)
assert socket.gethostname()
assert sys.version.split()[0] == sys.argv[1]
assert pyexpat.EXPAT_VERSION == f"expat_{sys.argv[2]}", pyexpat.EXPAT_VERSION
assert element_tree.fromstring("<ci>ready</ci>").text == "ready"
assert urllib.parse.urlsplit("https://ci.example/path").hostname == "ci.example"

with socket.create_server(("127.0.0.1", 0)) as server:
    subprocess.run(
        ["nc", "-z", "-w", "2", "127.0.0.1", str(server.getsockname()[1])],
        check=True,
        timeout=5,
    )
PY

actionlint --version 2>&1 |
	grep --fixed-strings "$EXPECTED_ACTIONLINT_VERSION" >/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgolang.org/x/sys\t'"${EXPECTED_ACTIONLINT_X_SYS_VERSION}" \
	"$(command -v actionlint)" \
	>/dev/null
gh --version |
	grep --fixed-strings "gh version ${EXPECTED_GH_VERSION}" >/dev/null
[[ $(git version) == "git version ${EXPECTED_GIT_VERSION}" ]]
git lfs version |
	grep --fixed-strings "git-lfs/${EXPECTED_GIT_LFS_VERSION}" >/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgolang.org/x/crypto\t'"${EXPECTED_GIT_LFS_X_CRYPTO_VERSION}" \
	"$(command -v git-lfs)" \
	>/dev/null
[[ $(gitleaks version) == "$EXPECTED_GITLEAKS_VERSION" ]]
[[ $(jq --version) == "jq-${EXPECTED_JQ_VERSION}" ]]
osv-scanner --version |
	grep \
		--line-regexp \
		--fixed-strings \
		"osv-scanner version: ${EXPECTED_OSV_SCANNER_VERSION}" \
		>/dev/null
rg --version |
	head -n 1 |
	grep --fixed-strings "ripgrep ${EXPECTED_RIPGREP_VERSION}" >/dev/null
shellcheck --version |
	grep --fixed-strings "version: ${EXPECTED_SHELLCHECK_VERSION}" >/dev/null
trivy --version |
	grep \
		--line-regexp \
		--fixed-strings \
		"Version: ${EXPECTED_TRIVY_VERSION}" \
		>/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgoogle.golang.org/grpc\t'"${EXPECTED_TRIVY_GRPC_VERSION}" \
	"$(command -v trivy)" \
	>/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	"go${expected_go}" \
	"$(command -v trivy)" \
	>/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgithub.com/ulikunitz/xz\t'"${EXPECTED_GITLEAKS_XZ_VERSION}" \
	"$(command -v gitleaks)" \
	>/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgithub.com/nwaples/rardecode/v2\t'"${EXPECTED_GITLEAKS_RARDECODE_VERSION}" \
	"$(command -v gitleaks)" \
	>/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgolang.org/x/crypto\t'"${EXPECTED_GITLEAKS_X_CRYPTO_VERSION}" \
	"$(command -v gitleaks)" \
	>/dev/null
shfmt --version |
	grep --fixed-strings "$EXPECTED_SHFMT_VERSION" >/dev/null
yq --version |
	grep --fixed-strings "$EXPECTED_YQ_VERSION" >/dev/null
grep \
	--binary-files=text \
	--fixed-strings \
	$'dep\tgolang.org/x/text\t'"${EXPECTED_YQ_X_TEXT_VERSION}" \
	"$(command -v yq)" \
	>/dev/null

(
	gitleaks_smoke_directory=$(mktemp -d /var/tmp/gitleaks-archive-smoke.XXXXXX)
	trap 'rm -rf "$gitleaks_smoke_directory"' EXIT
	mkdir "$gitleaks_smoke_directory/input"
	printf '%s\n' 'CI_SECURITY_FIXTURE_12345678' >"$gitleaks_smoke_directory/fixture.txt"
	zip -q -j "$gitleaks_smoke_directory/input/secrets.zip" "$gitleaks_smoke_directory/fixture.txt"
	cat >"$gitleaks_smoke_directory/config.toml" <<'TOML'
[[rules]]
id = "ci-security-smoke"
regex = '''CI_SECURITY_FIXTURE_[0-9]{8}'''
TOML
	if gitleaks dir "$gitleaks_smoke_directory/input" \
		--config "$gitleaks_smoke_directory/config.toml" \
		--max-archive-depth 1 --exit-code 7 --no-banner --redact \
		--report-format json --report-path "$gitleaks_smoke_directory/report.json" \
		>"$gitleaks_smoke_directory/scan.log" 2>&1; then
		printf 'gitleaks did not detect the archive fixture\n' >&2
		exit 1
	else
		[[ $? == 7 ]]
	fi
	jq --exit-status 'length == 1 and .[0].RuleID == "ci-security-smoke" and .[0].Secret == "REDACTED"' \
		"$gitleaks_smoke_directory/report.json" >/dev/null
)

assert_dependency_version() {
	local binary=$1
	local module=$2
	local version=$3
	grep --binary-files=text --fixed-strings \
		$'dep\t'"${module}"$'\t'"${version}"$'\t' "$binary" >/dev/null
}

otlp=go.opentelemetry.io/otel/exporters/otlp
for binary in "$(command -v docker)" "$(command -v trivy)" \
	/usr/local/lib/docker/cli-plugins/docker-{buildx,compose}; do
	assert_dependency_version "$binary" "$otlp/otlpmetric/otlpmetricgrpc" "$EXPECTED_OTEL_EXPORTERS_VERSION"
	assert_dependency_version "$binary" "$otlp/otlptrace" "$EXPECTED_OTEL_EXPORTERS_VERSION"
	assert_dependency_version "$binary" "$otlp/otlptrace/otlptracegrpc" "$EXPECTED_OTEL_EXPORTERS_VERSION"
done
for binary in /usr/local/lib/docker/cli-plugins/docker-{buildx,compose}; do
	assert_dependency_version "$binary" "$otlp/otlpmetric/otlpmetrichttp" "$EXPECTED_OTEL_EXPORTERS_VERSION"
	assert_dependency_version "$binary" "$otlp/otlptrace/otlptracehttp" "$EXPECTED_OTEL_EXPORTERS_VERSION"
done

assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-buildx \
	github.com/containerd/containerd/v2 \
	"$EXPECTED_BUILDX_CONTAINERD_VERSION"
assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-buildx \
	github.com/moby/go-archive \
	"$EXPECTED_BUILDX_GO_ARCHIVE_VERSION"
assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-buildx \
	golang.org/x/net \
	"$EXPECTED_BUILDX_X_NET_VERSION"
assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-compose \
	golang.org/x/net \
	"$EXPECTED_COMPOSE_X_NET_VERSION"
assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-compose \
	github.com/containerd/containerd/v2 \
	"$EXPECTED_COMPOSE_CONTAINERD_VERSION"
assert_dependency_version \
	/usr/local/lib/docker/cli-plugins/docker-compose \
	go.opentelemetry.io/otel/sdk \
	"$EXPECTED_COMPOSE_OTEL_SDK_VERSION"
assert_dependency_version \
	"$(command -v gh)" \
	golang.org/x/net \
	"$EXPECTED_GH_X_NET_VERSION"
assert_dependency_version \
	"$(command -v gh)" \
	golang.org/x/crypto \
	"$EXPECTED_GH_X_CRYPTO_VERSION"
assert_dependency_version \
	"$(command -v git-lfs)" \
	golang.org/x/net \
	"$EXPECTED_GIT_LFS_X_NET_VERSION"
assert_dependency_version \
	"$(command -v osv-scanner)" \
	golang.org/x/net \
	"$EXPECTED_OSV_SCANNER_X_NET_VERSION"
assert_dependency_version \
	"$(command -v osv-scanner)" \
	go.opentelemetry.io/otel/trace \
	"$EXPECTED_OSV_SCANNER_OTEL_TRACE_VERSION"
assert_dependency_version \
	"$(command -v trivy)" \
	golang.org/x/net \
	"$EXPECTED_TRIVY_X_NET_VERSION"
assert_dependency_version \
	"$(command -v trivy)" \
	go.opentelemetry.io/otel/sdk \
	"$EXPECTED_TRIVY_OTEL_SDK_VERSION"
assert_dependency_version \
	"$(command -v trivy)" \
	github.com/containerd/containerd/v2 \
	"$EXPECTED_TRIVY_CONTAINERD_VERSION"
assert_dependency_version \
	"$(command -v trivy)" \
	github.com/moby/sys/user \
	"$EXPECTED_TRIVY_MOBY_USER_VERSION"
assert_dependency_version \
	"$(command -v docker)" \
	github.com/moby/sys/user \
	"$EXPECTED_DOCKER_MOBY_USER_VERSION"
assert_dependency_version \
	"$(command -v gitleaks)" \
	github.com/klauspost/compress \
	"$EXPECTED_GITLEAKS_COMPRESS_VERSION"
assert_dependency_version \
	"$(command -v yq)" \
	golang.org/x/net \
	"$EXPECTED_YQ_X_NET_VERSION"

grep \
	--binary-files=text \
	--fixed-strings \
	"go${expected_gh_go}" \
	"$(command -v gh)" \
	>/dev/null

for command in actionlint docker git-lfs gitleaks osv-scanner shfmt yq; do
	grep \
		--binary-files=text \
		--fixed-strings \
		"go${expected_go}" \
		"$(command -v "$command")" \
		>/dev/null
done

grep \
	--binary-files=text \
	--fixed-strings \
	"go${expected_go}" \
	/usr/local/lib/docker/cli-plugins/docker-compose \
	>/dev/null

for command in \
	actionlint \
	gh \
	git-lfs \
	gitleaks \
	jq \
	osv-scanner \
	rg \
	shellcheck \
	shellspec \
	shfmt \
	trivy \
	yq; do
	[[ $(command -v "$command") == "/opt/ci-tools/bin/${command}" ]]
done

for command in go hurl hurlfmt markdownlint-cli2 node npm npx yarn yarnpkg; do
	if command -v "$command" >/dev/null 2>&1; then
		printf 'runtime command is present in ci-base: %s\n' "$command" >&2
		exit 1
	fi
done

for command in pip pip3; do
	if command -v "$command" >/dev/null 2>&1; then
		printf 'Python package manager is present in ci-base: %s\n' "$command" >&2
		exit 1
	fi
done

for module in ensurepip venv; do
	if python3 -c "import ${module}" >/dev/null 2>&1; then
		printf 'Excluded Python module is present in ci-base: %s\n' "$module" >&2
		exit 1
	fi
done

python_series=${expected_python%.*}
[[ ! -e /usr/local/bin/python3-config ]]
[[ ! -e /usr/local/bin/python${python_series}-config ]]
[[ ! -e /usr/local/include/python${python_series} ]]

for path in \
	/opt/ci-tools/markdownlint-cli2 \
	/opt/ci-tools/npm \
	/var/cache/npm \
	/var/cache/pnpm; do
	[[ ! -e $path ]]
done

probe=/workspace/.ci-base-write-probe
printf 'writable\n' >"$probe"
rm -f "$probe"

touch "$HOME/.write-probe" /var/tmp/.write-probe
rm -f "$HOME/.write-probe" /var/tmp/.write-probe
