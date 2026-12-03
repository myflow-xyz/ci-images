#!/usr/bin/env bash

set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export NPM_CONFIG_CACHE="$work/cache" NPM_CONFIG_OFFLINE=true
export NPM_CONFIG_IGNORE_SCRIPTS=true NPM_CONFIG_AUDIT=false NPM_CONFIG_FUND=false

mkdir "$work/package" "$work/project"
cd "$work/package"
printf '%s\n' '{"name":"tar-smoke","version":"1.0.0","bin":{"tar-smoke":"cli.js"}}' >package.json
printf '%s\n' '#!/usr/bin/env node' 'console.log("first")' >cli.js
tar -czf "$work/fixture.tgz" -C "$work" package

cd "$work/project"
printf '%s\n' '{"name":"project","private":true,"dependencies":{"tar-smoke":"file:../fixture.tgz"}}' >package.json
npm install --package-lock-only
cp package-lock.json "$work/expected-lock.json"
npm ci
[[ $(node_modules/.bin/tar-smoke) == first ]]

# A second frozen install must work using only the cached archive.
rm "$work/fixture.tgz"
npm ci
[[ $(node_modules/.bin/tar-smoke) == first ]]
cmp "$work/expected-lock.json" package-lock.json

cd "$work/package"
printf '%s\n' '#!/usr/bin/env node' 'console.log("second")' >cli.js
npm pack --loglevel=error --pack-destination "$work" >/dev/null
cd "$work/project"
npm diff --diff=file:node_modules/tar-smoke --diff=file:../tar-smoke-1.0.0.tgz >"$work/diff"
grep -Fxq -- '-console.log("first")' "$work/diff"
grep -Fxq -- '+console.log("second")' "$work/diff"

# A different archive at the locked path must fail its integrity check.
cp "$work/tar-smoke-1.0.0.tgz" "$work/fixture.tgz"
if npm ci --cache "$work/fresh-cache" >"$work/integrity.log" 2>&1; then
	printf 'npm ci accepted an archive that differs from its lockfile\n' >&2
	exit 1
fi
grep -Fq EINTEGRITY "$work/integrity.log"
