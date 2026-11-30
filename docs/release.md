# Releasing the CI images

A release assigns one semantic numeric version to the verified seven-image suite. Git tags and GitHub Releases use `vX.Y.Z`; stable OCI image tags use `X.Y.Z`. The workflow promotes existing OCI index digests; it does not rebuild or rescan images.

## Preconditions

To prepare a release, manually start **Release / Build and Qualify CI Image Candidates [PR + Manual]** on the current `main` commit with `gh workflow run images.yml --ref main`. Pull requests targeting `main` run the repository contract checks. Building the seven images, testing both architectures, scanning the candidates and promoting their `sha-<full-commit>` tags happen on manual dispatch.

Wait for the build to succeed before starting **Release**. Release first verifies that a successful manual `images.yml` run exists on `main` for the exact release commit. It then qualifies Linux amd64, Linux arm64 and macOS arm64 and checks that the commit is still the tip of `main`. If `main` advances, build the new commit before releasing it.

The immutable revision tags are the release inputs. The mutable `latest` tag identifies the most recent published stable release and is not a release precondition. A verified `main` build does not move `latest`.

## Version selection

Run **Release** on `main` and select a version bump. For a patch release, use `gh workflow run release.yml --ref main -f bump=patch`.

| Selection | Previous Git tag | Next Git tag |
| --- | --- | --- |
| `patch` | `v1.2.3` | `v1.2.4` |
| `minor` | `v1.2.3` | `v1.3.0` |
| `major` | `v1.2.3` | `v2.0.0` |

`patch` is the default. If the repository has no stable version tag, the baseline is `v0.0.0`; select `minor` for an initial `v0.1.0` release or `major` for `v1.0.0`.

The workflow derives the stable image tag by removing the Git tag's single leading `v`. This split starts with Git tag `v0.0.9` and image tag `0.0.9`. Earlier `v`-prefixed image tags remain immutable and do not receive unprefixed aliases.

One version always covers `ci-base`, `ci-go`, `ci-node`, `ci-vite`, `ci-playwright`, `ci-postgres`, and `ci-net`. Individual image versions do not advance independently.

## Release transaction

1. Verify the successful manual build for the dispatched `main` commit, qualify it on all three native runners, and verify it is still the current `main` commit.
2. Calculate the next `vX.Y.Z` Git tag from stable Git tags.
3. Resolve the seven immutable revision tags. Reject any existing `X.Y.Z` tag that identifies a different digest.
4. Build both Linux probes with the verified ci-go digest. Package the Linux and macOS archives and verify their checksums.
5. Assign and verify the seven stable image tags.
6. Create the `vX.Y.Z` Git tag and GitHub Release with the three archives, their SHA-256 file and the seven index digests.
7. Confirm this is the current published stable release and update all seven `latest` tags to its recorded digests.

The Git tag is created only after registry promotion succeeds. A stable image tag that already identifies the expected digest is accepted so a partially completed registry promotion can be retried safely.

## Tag policy

| Tag | Created by | Contract |
| --- | --- | --- |
| `candidate-<run>-<attempt>` | image publication | Internal only. |
| `candidate-<run>-<attempt>-<arch>` | native platform build | Internal only. |
| `sha-<full-commit>` | verified publication | Immutable source revision. |
| `edge` | optional `develop` push | Integration pointer; off by default. |
| `latest` | stable release | Most recent published suite. |
| `run-<run>` | manual image publication | Ad hoc verification pointer. |
| `X.Y.Z` | manual release | Immutable suite release. |

Consumers can use `latest` to follow stable releases automatically. For reproducible builds, use the shared `X.Y.Z` image tag, verify it against the matching `vX.Y.Z` GitHub Release, and pin its OCI index digest in workflow configuration. The container runtime selects the compatible platform manifest; architecture-specific suffix tags are not part of the release contract. Neither `edge` nor `latest` is a reproducible consumer pin.

## Verification

A release is successful only when:

- the **Release** workflow completed successfully;
- the GitHub Release and Git tag point to the intended `main` commit;
- all seven unprefixed release tags exist in GHCR;
- each release tag resolves to the digest recorded in the GitHub Release;
- that digest also matches the commit's immutable revision tag;
- for the most recent release, each `latest` tag resolves to the same digest as its versioned image tag.

The source image workflow already verified that every index contains `linux/amd64` and `linux/arm64` manifests, per-platform attestations, smoke tests, standard GitHub-hosted job-container write compatibility, and vulnerability policy before creating the immutable revision tags. The release workflow verifies and retags those exact indexes rather than repeating the build.

Image publication builds AMD64 and ARM64 on separate native runners with architecture-specific caches and a 60-minute job limit. A separate job combines the immutable platform digests and verifies both architectures and their attestations before exposing the candidate index to descendants and scans.

See [the usage guide](usage.md#pulling-and-pinning) for registry authentication, digest inspection, and pull examples.

## Failure and rollback

If native qualification or packaging fails, that attempt writes no stable tags. Retry the same bump after correcting the failure.

If registry promotion stops after assigning only some stable image tags, rerun the same bump. The absent Git tag causes the same version to be calculated, and matching existing registry tags are preserved.

If an existing stable image tag has a different digest, the workflow fails before promotion. Investigate the registry state; do not overwrite or delete the stable tag to force a release.

If only **Promote released images to latest** fails, rerun failed jobs in the same workflow run. This retries the aliases without creating another version. The job validates all seven versioned image tags before moving any alias and rejects an old run if a newer stable release has been published. GHCR updates each image tag separately, so a partial failure can temporarily leave `latest` tags on different suite versions until the retry succeeds.

Published versions are never moved. Roll back a consumer by restoring a previous recorded digest. Publish a new version for any corrected image suite.

## References

- [GitHub Actions manual workflow inputs][workflow-inputs]
- [GitHub CLI release creation][release-create]

[release-create]: https://cli.github.com/manual/gh_release_create
[workflow-inputs]: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onworkflow_dispatchinputs
