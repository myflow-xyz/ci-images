#!/usr/bin/env bash

set -euo pipefail

repository_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
next_version="${repository_root}/.github/scripts/next-version.sh"
promote_images="${repository_root}/.github/scripts/promote-images.sh"
release_images="${repository_root}/.github/scripts/release-images.sh"
promote_latest="${repository_root}/.github/scripts/promote-latest.sh"

fail() {
	printf 'release verification failed: %s\n' "$*" >&2
	exit 1
}

assert_equal() {
	local expected=$1
	local actual=$2
	local label=$3

	[[ $actual == "$expected" ]] ||
		fail "${label}: expected ${expected}, got ${actual}"
}

temporary_directory=$(mktemp -d)
trap 'rm -rf "$temporary_directory"' EXIT

version_repository="${temporary_directory}/versions"
mkdir -p "$version_repository"
git -C "$version_repository" init --quiet
git -C "$version_repository" \
	-c user.name=ci-images-test \
	-c user.email=ci-images-test@example.invalid \
	commit --allow-empty --quiet -m initial

calculate_version() {
	local bump=$1

	(
		cd "$version_repository"
		"$next_version" "$bump"
	)
}

assert_equal v0.0.1 "$(calculate_version patch)" 'initial patch'
assert_equal v0.1.0 "$(calculate_version minor)" 'initial minor'
assert_equal v1.0.0 "$(calculate_version major)" 'initial major'

git -C "$version_repository" tag v1.2.3
git -C "$version_repository" tag v1.10.0
git -C "$version_repository" tag v9.0.0-rc.1
git -C "$version_repository" tag v01.0.0

assert_equal v1.10.1 "$(calculate_version patch)" 'stable patch'
assert_equal v1.11.0 "$(calculate_version minor)" 'stable minor'
assert_equal v2.0.0 "$(calculate_version major)" 'stable major'

if calculate_version unsupported >/dev/null 2>&1; then
	fail 'unsupported version bump was accepted'
else
	version_status=$?
fi
assert_equal 64 "$version_status" 'unsupported bump status'

fake_bin="${temporary_directory}/bin"
fake_state="${temporary_directory}/registry-state"
fake_log="${temporary_directory}/docker-log"
mkdir -p "$fake_bin"
: >"$fake_state"
: >"$fake_log"

cat >"${fake_bin}/docker" <<'EOF'
#!/usr/bin/env bash

set -euo pipefail

state=${FAKE_DOCKER_STATE:?}
log=${FAKE_DOCKER_LOG:?}

digest_for_name() {
	local name=$1
	local suffix

	case "$name" in
	base) suffix=1 ;;
	go) suffix=2 ;;
	node) suffix=3 ;;
	playwright) suffix=4 ;;
	postgres) suffix=5 ;;
	net) suffix=7 ;;
	vite) suffix=6 ;;
	*) exit 1 ;;
	esac
	printf 'sha256:%064d\n' "$suffix"
}

if [[ ${1-} == run ]]; then
	compiler=${@: -3:1}
	source_digest=$(docker buildx imagetools inspect "ghcr.io/myflow-xyz/ci-go:sha-${GITHUB_SHA}" --format '{{.Manifest.Digest}}')
	[[ $compiler == "ghcr.io/myflow-xyz/ci-go@${source_digest}" &&
		${@: -2:1} == .github/scripts/build-ci-utils-probes.sh && ${!#} == /out ]]
	for argument in "$@"; do
		if [[ $argument == *:/out ]]; then
			output=${argument%:/out}
		fi
	done
	python3 - "${output:?missing probe output mount}" <<'PY'
import os
from pathlib import Path
import sys

for arch, machine in (("amd64", 62), ("arm64", 183)):
    if os.environ.get("FAKE_INVALID_PROBE") and arch == "arm64":
        machine = 62
    probe = Path(sys.argv[1]) / f"probe-{arch}"
    probe.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little"))
PY
	exit 0
fi

if [[ ${1-} == buildx && ${2-} == imagetools &&
	${3-} == inspect ]]; then
	reference=${4:?}
	if [[ ${FAKE_INSPECT_ERROR_REF:-} == "$reference" ]]; then
		printf 'unauthorized\n' >&2
		exit 1
	fi
	if [[ ${FAKE_INSPECT_MISMATCH_REF:-} == "$reference" ]]; then
		printf 'sha256:%064d\n' 9
		exit 0
	fi
	state_digest=$(
		awk -F '\t' -v reference="$reference" '
			$1 == reference { digest = $2 }
			END { print digest }
		' "$state"
	)
	if [[ -n $state_digest ]]; then
		printf '%s\n' "$state_digest"
		exit 0
	fi

	image=${reference%:*}
	name=${image##*/}
	name=${name#ci-}
	tag=${reference##*:}
	digest=$(digest_for_name "$name")

	if [[ $tag == candidate-* ]]; then
		printf 'manifest unknown\n' >&2
		exit 1
	fi

	if [[ $tag == sha-* || $tag == latest ]]; then
		if [[ $tag == latest &&
			${FAKE_LATEST_MISMATCH_IMAGE:-} == "$name" ]]; then
			printf 'sha256:%064d\n' 9
		else
			printf '%s\n' "$digest"
		fi
		exit 0
	fi

	if [[ $tag =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
		if [[ ${FAKE_VERSION_ERROR_IMAGE:-} == "$name" ]]; then
			printf 'unauthorized\n' >&2
			exit 1
		fi
		if [[ ${FAKE_VERSION_NETWORK_IMAGE:-} == "$name" ]]; then
			printf 'lookup ghcr.io: host not found\n' >&2
			exit 1
		fi
		if [[ ${FAKE_VERSION_CONFLICT_IMAGE:-} == "$name" ]]; then
			printf 'sha256:%064d\n' 9
			exit 0
		fi
		if [[ ${FAKE_EXISTING_VERSION_IMAGE:-} == "$name" ]]; then
			printf '%s\n' "$digest"
			exit 0
		fi
		printf 'manifest unknown\n' >&2
		exit 1
	fi
fi

if [[ ${1-} == buildx && ${2-} == imagetools &&
	${3-} == create && ${4-} == --tag ]]; then
	shift 3
	declare -a targets
	source=
	while (($# > 0)); do
		case "$1" in
		--tag)
			targets+=("${2:?}")
			shift 2
			;;
		*)
			source=$1
			shift
			;;
		esac
	done
	[[ -n $source && ${#targets[@]} -gt 0 ]]
	digest=${source##*@}
	for target in "${targets[@]}"; do
		if [[ ${FAKE_CREATE_ERROR_REF:-} == "$target" ]]; then
			printf 'registry unavailable\n' >&2
			exit 1
		fi
		printf '%s\t%s\n' "$target" "$digest" >>"$state"
		printf '%s\n' "$target" >>"$log"
	done
	exit 0
fi

printf 'unsupported fake docker invocation\n' >&2
exit 1
EOF
chmod 0755 "${fake_bin}/docker"

cat >"${fake_bin}/gh" <<'EOF'
#!/usr/bin/env bash

set -euo pipefail

[[ $# == 2 && $1 == api &&
	$2 == repos/myflow-xyz/ci-images/releases/latest ]]
if [[ ${FAKE_GH_ERROR:-} == true ]]; then
	printf 'HTTP 404: Not Found\n' >&2
	exit 1
fi
jq --null-input \
	--arg git_tag "${FAKE_LATEST_RELEASE:-v0.1.0}" \
	--argjson draft "${FAKE_RELEASE_DRAFT:-false}" \
	--argjson prerelease "${FAKE_RELEASE_PRERELEASE:-false}" \
	'{tag_name: $git_tag, draft: $draft, prerelease: $prerelease}'
EOF
chmod 0755 "${fake_bin}/gh"

export PATH="${fake_bin}:${PATH}"
export FAKE_DOCKER_LOG="$fake_log"
export FAKE_DOCKER_STATE="$fake_state"
export GITHUB_SHA=1111111111111111111111111111111111111111
export GITHUB_REPOSITORY=myflow-xyz/ci-images

output_file="${temporary_directory}/released-images.json"
failure_output="${temporary_directory}/failure-output"

reset_registry() {
	: >"$fake_state"
	: >"$fake_log"
	rm -f "$output_file" "$failure_output"
}

create_count() {
	wc -l <"$fake_log" | tr -d ' '
}

assert_release_output() {
	jq --exit-status \
		--arg revision "$GITHUB_SHA" \
		--arg git_tag v0.1.0 \
		--arg image_tag 0.1.0 \
		'
			length == 7 and
			([.[].name] | sort) == [
				"base",
				"go",
				"net",
				"node",
				"playwright",
				"postgres",
				"vite"
			] and
			([
				.[] |
				.git_tag == $git_tag and
				.image_tag == $image_tag and
				(.digest | test("^sha256:[0-9a-f]{64}$")) and
				.revision_ref ==
					(.image + ":sha-" + $revision) and
				.release_ref == (.image + ":" + $image_tag) and
				(has("version") | not) and
				(has("needs_promotion") | not)
			] | all)
		' \
		"$output_file" >/dev/null ||
		fail 'release output contract'
}

reset_registry
if "$release_images" 0.1.0 "$output_file" \
	>"$failure_output" 2>&1; then
	fail 'unprefixed Git tag input was accepted'
else
	release_status=$?
fi
assert_equal 64 "$release_status" 'unprefixed Git tag status'
grep -q 'stable Git tag is not supported' "$failure_output" ||
	fail 'unprefixed Git tag diagnostic'
assert_equal 0 "$(create_count)" 'unprefixed Git tag promotions'

reset_registry
rejected_revision=2222222222222222222222222222222222222222
if GITHUB_SHA=$rejected_revision FAKE_INVALID_PROBE=1 \
	FAKE_INSPECT_MISMATCH_REF="ghcr.io/myflow-xyz/ci-go:sha-${rejected_revision}" \
	"$release_images" v0.1.0 "$output_file" >"$failure_output" 2>&1; then
	fail 'release accepted a wrong-architecture native probe'
fi
assert_equal 0 "$(create_count)" 'stable tags after native packaging failed'
grep -q 'expected a Linux arm64 probe' "$failure_output" || fail 'invalid probe diagnostic'
[[ ! -e $output_file ]] || fail 'release recorded before its assets were ready'
# The corrected revision can use the same stable version without changing registry state.
"$release_images" v0.1.0 "$output_file"
assert_equal 7 "$(create_count)" 'new release promotions'
assert_release_output
(cd "${temporary_directory}/native" && sha256sum --check ci-utils_0.1.0_SHA256SUMS)
assert_equal 3 "$(wc -l <"${temporary_directory}/native/ci-utils_0.1.0_SHA256SUMS" | tr -d ' ')" 'native asset count'

: >"$fake_log"
"$release_images" v0.1.0 "$output_file"
assert_equal 0 "$(create_count)" 'idempotent release promotions'
assert_release_output

reset_registry
FAKE_LATEST_MISMATCH_IMAGE=go \
	"$release_images" v0.1.0 "$output_file"
assert_equal 7 "$(create_count)" 'stale latest promotions'
assert_release_output

reset_registry
if FAKE_VERSION_CONFLICT_IMAGE=base \
	"$release_images" v0.1.0 "$output_file" \
	>"$failure_output" 2>&1; then
	fail 'conflicting stable image tag was accepted'
fi
grep -q 'stable image tag already identifies another digest' \
	"$failure_output" ||
	fail 'stable image tag conflict diagnostic'
assert_equal 0 "$(create_count)" 'stable image tag conflict promotions'

reset_registry
if FAKE_VERSION_ERROR_IMAGE=base \
	"$release_images" v0.1.0 "$output_file" \
	>"$failure_output" 2>&1; then
	fail 'registry inspection error was treated as a missing tag'
fi
grep -q 'unable to determine whether release tag exists' "$failure_output" ||
	fail 'registry inspection diagnostic'
assert_equal 0 "$(create_count)" 'registry inspection error promotions'

reset_registry
if FAKE_VERSION_NETWORK_IMAGE=base \
	"$release_images" v0.1.0 "$output_file" \
	>"$failure_output" 2>&1; then
	fail 'network failure was treated as a missing tag'
fi
grep -q 'unable to determine whether release tag exists' "$failure_output" ||
	fail 'network failure diagnostic'
assert_equal 0 "$(create_count)" 'network failure promotions'

reset_registry
base_digest=$(docker buildx imagetools inspect \
	ghcr.io/myflow-xyz/ci-base:latest \
	--format '{{.Manifest.Digest}}')
printf '%s\t%s\n' \
	ghcr.io/myflow-xyz/ci-base:0.1.0 \
	"$base_digest" \
	>"$fake_state"
"$release_images" v0.1.0 "$output_file"
assert_equal 6 "$(create_count)" 'partial release retry promotions'
assert_release_output

released_images="${temporary_directory}/released-images-template.json"
cp "$output_file" "$released_images"

published_images_template="${temporary_directory}/published-images-template.json"
published_images="${temporary_directory}/published-images.json"
jq '
	[
		.[] |
		{
			name,
			image,
			digest,
			ref: (.image + "@" + .digest)
		}
	]
' "$output_file" >"$published_images_template"

create_published_images() {
	local run_id=$1
	local attempts=${2:-uniform}

	jq \
		--arg run_id "$run_id" \
		--arg attempts "$attempts" \
		'
			[
				.[] |
				. + {
					candidate: (
						.image + ":candidate-" + $run_id + "-" +
						if (
							$attempts == "mixed" and
							(.name == "vite" or .name == "playwright")
						) then "2"
						else "1"
						end
					)
				}
			]
		' \
		"$published_images_template" >"$published_images"
}

seed_candidates() {
	jq -r '.[] | [.candidate, .digest] | @tsv' \
		"$published_images" >>"$fake_state"
}

reset_registry
create_published_images 123 mixed
seed_candidates
GITHUB_EVENT_NAME=workflow_dispatch \
	GITHUB_REF_NAME=main \
	GITHUB_REF_TYPE=branch \
	GITHUB_RUN_ATTEMPT=2 \
	GITHUB_RUN_ID=123 \
	"$promote_images" "$published_images"
assert_equal 7 \
	"$(grep -c ":sha-${GITHUB_SHA}$" "$fake_log")" \
	'manual publication revision tags for release'
assert_equal 7 \
	"$(grep -c ':run-123$' "$fake_log")" \
	'mixed-attempt manual publication aliases'
if grep -Eq ':(edge|latest|[0-9]+\.[0-9]+\.[0-9]+)$' "$fake_log"; then
	fail 'manual publication created a moving or stable alias'
fi

reset_registry
create_published_images 124
seed_candidates
GITHUB_EVENT_NAME=push \
	GITHUB_REF_NAME=main \
	GITHUB_REF_TYPE=branch \
	GITHUB_RUN_ATTEMPT=1 \
	GITHUB_RUN_ID=124 \
	"$promote_images" "$published_images"
assert_equal 7 \
	"$(grep -c ":sha-${GITHUB_SHA}$" "$fake_log")" \
	'main publication revision tags'
if grep -Eq ':(edge|latest|[0-9]+\.[0-9]+\.[0-9]+)$' "$fake_log"; then
	fail 'main publication created a moving or stable alias'
fi

reset_registry
create_published_images 128
seed_candidates
GITHUB_EVENT_NAME=push \
	GITHUB_REF_NAME=develop \
	GITHUB_REF_TYPE=branch \
	GITHUB_RUN_ID=128 \
	"$promote_images" "$published_images"
assert_equal 7 "$(grep -c ':edge$' "$fake_log")" 'develop publication aliases'

reset_registry
create_published_images 999
seed_candidates
if GITHUB_EVENT_NAME=push \
	GITHUB_REF_NAME=main \
	GITHUB_REF_TYPE=branch \
	GITHUB_RUN_ATTEMPT=2 \
	GITHUB_RUN_ID=125 \
	"$promote_images" "$published_images" \
	>"$failure_output" 2>&1; then
	fail 'candidate from another run was accepted'
fi
grep -q 'promotion contract' "$failure_output" ||
	fail 'candidate run diagnostic'
assert_equal 0 "$(create_count)" 'foreign-run candidate promotions'

reset_registry
create_published_images 126 mixed
seed_candidates
base_candidate=$(
	jq -r '.[] | select(.name == "base") | .candidate' "$published_images"
)
printf '%s\tsha256:%064d\n' "$base_candidate" 9 >>"$fake_state"
if GITHUB_EVENT_NAME=push \
	GITHUB_REF_NAME=main \
	GITHUB_REF_TYPE=branch \
	GITHUB_RUN_ATTEMPT=2 \
	GITHUB_RUN_ID=126 \
	"$promote_images" "$published_images" \
	>"$failure_output" 2>&1; then
	fail 'changed candidate digest was accepted'
fi
grep -q 'candidate tag changed before promotion' "$failure_output" ||
	fail 'changed candidate diagnostic'
assert_equal 0 "$(create_count)" 'changed candidate promotions'

reset_registry
create_published_images 127
seed_candidates
if GITHUB_EVENT_NAME=push \
	GITHUB_REF_NAME=v0.1.0 \
	GITHUB_REF_TYPE=tag \
	GITHUB_RUN_ATTEMPT=1 \
	GITHUB_RUN_ID=127 \
	"$promote_images" "$published_images" \
	>"$failure_output" 2>&1; then
	fail 'tag publication was accepted'
fi
grep -q 'no promotion policy' "$failure_output" ||
	fail 'tag publication diagnostic'
assert_equal 0 "$(create_count)" 'tag publication promotions'

seed_release() {
	jq -r '.[] | [.release_ref, .digest] | @tsv' \
		"$released_images" >>"$fake_state"
}

assert_latest_matches_release() {
	local image digest latest_digest

	while IFS=$'\t' read -r image digest; do
		latest_digest=$(docker buildx imagetools inspect \
			"${image}:latest" --format '{{.Manifest.Digest}}')
		assert_equal "$digest" "$latest_digest" "${image}:latest"
	done < <(jq -r '.[] | [.image, .digest] | @tsv' "$released_images")
	if grep -Ev ':latest$' "$fake_log"; then
		fail 'latest promotion moved another tag'
	fi
}

reset_registry
seed_release
jq -r '.[] | [.image + ":latest", "sha256:" + ("9" * 64)] | @tsv' \
	"$released_images" >>"$fake_state"
"$promote_latest" "$released_images"
assert_equal 7 "$(create_count)" 'latest release promotions'
assert_latest_matches_release

: >"$fake_log"
"$promote_latest" "$released_images"
assert_equal 7 "$(create_count)" 'latest release retry promotions'
assert_latest_matches_release

for fault in older unpublished draft prerelease; do
	reset_registry
	seed_release
	case "$fault" in
	older) fault_env=FAKE_LATEST_RELEASE=v0.2.0 ;;
	unpublished) fault_env=FAKE_GH_ERROR=true ;;
	draft) fault_env=FAKE_RELEASE_DRAFT=true ;;
	prerelease) fault_env=FAKE_RELEASE_PRERELEASE=true ;;
	esac
	if env "$fault_env" "$promote_latest" "$released_images" \
		>"$failure_output" 2>&1; then
		fail "invalid release accepted for latest: ${fault}"
	fi
	if [[ $fault == unpublished ]]; then
		grep -q 'HTTP 404: Not Found' "$failure_output" ||
			fail 'unpublished release diagnostic'
	else
		grep -q 'current published stable release' "$failure_output" ||
			fail "invalid release diagnostic: ${fault}"
	fi
	assert_equal 0 "$(create_count)" "${fault} release latest promotions"
done

for fault in missing duplicate wrong-image mixed-version wrong-digest wrong-revision wrong-tag; do
	reset_registry
	case "$fault" in
	missing) filter='.[0:-1]' ;;
	duplicate) filter='.[5] = .[0]' ;;
	wrong-image) filter='.[0].image = "ghcr.io/other/ci-base"' ;;
	mixed-version) filter='.[0].git_tag = "v0.2.0"' ;;
	wrong-digest) filter='.[0].digest = "sha256:invalid"' ;;
	wrong-revision) filter='.[0].revision_ref = (.[0].image + ":sha-wrong")' ;;
	wrong-tag) filter='.[0].release_ref = (.[0].image + ":latest")' ;;
	esac
	jq "$filter" "$released_images" >"${temporary_directory}/invalid-release.json"
	if "$promote_latest" "${temporary_directory}/invalid-release.json" \
		>"$failure_output" 2>&1; then
		fail "invalid latest input accepted: ${fault}"
	fi
	grep -q 'latest promotion contract' "$failure_output" ||
		fail "invalid latest input diagnostic: ${fault}"
	assert_equal 0 "$(create_count)" "${fault} latest promotions"
done

for fault in error mismatch; do
	reset_registry
	seed_release
	case "$fault" in
	error) fault_env=FAKE_INSPECT_ERROR_REF=ghcr.io/myflow-xyz/ci-vite:0.1.0 ;;
	mismatch) fault_env=FAKE_INSPECT_MISMATCH_REF=ghcr.io/myflow-xyz/ci-vite:0.1.0 ;;
	esac
	if env "$fault_env" "$promote_latest" "$released_images" \
		>"$failure_output" 2>&1; then
		fail "invalid stable image accepted for latest: ${fault}"
	fi
	case "$fault" in
	error) diagnostic=unauthorized ;;
	mismatch) diagnostic='release tag has unexpected digest: ghcr.io/myflow-xyz/ci-vite:0.1.0' ;;
	esac
	grep -q "$diagnostic" "$failure_output" ||
		fail "stable image preflight diagnostic: ${fault}"
	assert_equal 0 "$(create_count)" "${fault} stable image latest promotions"
done

reset_registry
seed_release
if FAKE_CREATE_ERROR_REF=ghcr.io/myflow-xyz/ci-vite:latest \
	"$promote_latest" "$released_images" >"$failure_output" 2>&1; then
	fail 'partial latest promotion failure was ignored'
fi
grep -q 'registry unavailable' "$failure_output" ||
	fail 'partial latest promotion diagnostic'
assert_equal 6 "$(create_count)" 'partial latest promotions'
: >"$fake_log"
"$promote_latest" "$released_images"
assert_latest_matches_release

reset_registry
seed_release
if FAKE_INSPECT_MISMATCH_REF=ghcr.io/myflow-xyz/ci-go:latest \
	"$promote_latest" "$released_images" >"$failure_output" 2>&1; then
	fail 'incorrect latest digest was accepted'
fi
grep -q 'latest tag has unexpected digest: ghcr.io/myflow-xyz/ci-go:latest' \
	"$failure_output" || fail 'incorrect latest digest diagnostic'

printf 'release verification passed\n'
