#!/usr/bin/env bash

set -euo pipefail

expected_node=${EXPECTED_NODE_VERSION:?EXPECTED_NODE_VERSION is not set}
expected_pnpm=${EXPECTED_PNPM_VERSION:?EXPECTED_PNPM_VERSION is not set}
: "${EXPECTED_PNPM_STORE_VERSION:?EXPECTED_PNPM_STORE_VERSION is not set}"
: "${EXPECTED_MARKDOWNLINT_VERSION:?EXPECTED_MARKDOWNLINT_VERSION is not set}"
: "${EXPECTED_MARKDOWNLINT_SMOL_TOML_VERSION:?EXPECTED_MARKDOWNLINT_SMOL_TOML_VERSION is not set}"
: "${EXPECTED_MARKDOWNLINT_KATEX_VERSION:?EXPECTED_MARKDOWNLINT_KATEX_VERSION is not set}"
: "${EXPECTED_NODE_BUNDLE_VERSION:?EXPECTED_NODE_BUNDLE_VERSION is not set}"
: "${EXPECTED_NPM_BRACE_EXPANSION_VERSION:?EXPECTED_NPM_BRACE_EXPANSION_VERSION is not set}"
: "${EXPECTED_NPM_HTTP_CACHE_SEMANTICS_VERSION:?EXPECTED_NPM_HTTP_CACHE_SEMANTICS_VERSION is not set}"
: "${EXPECTED_NPM_IP_ADDRESS_VERSION:?EXPECTED_NPM_IP_ADDRESS_VERSION is not set}"
: "${EXPECTED_NPM_POSTCSS_SELECTOR_PARSER_VERSION:?EXPECTED_NPM_POSTCSS_SELECTOR_PARSER_VERSION is not set}"
: "${EXPECTED_NPM_TAR_VERSION:?EXPECTED_NPM_TAR_VERSION is not set}"
: "${EXPECTED_NPM_UNDICI_VERSION:?EXPECTED_NPM_UNDICI_VERSION is not set}"
: "${EXPECTED_NPM_VERSION:?EXPECTED_NPM_VERSION is not set}"
: "${EXPECTED_REDOCLY_VERSION:?EXPECTED_REDOCLY_VERSION is not set}"
expected_bundle=$EXPECTED_NODE_BUNDLE_VERSION
expected_markdownlint=$EXPECTED_MARKDOWNLINT_VERSION
node "$(dirname "${BASH_SOURCE[0]}")/braces-security.cjs" \
	"/opt/ci-tools/markdownlint-cli2/${expected_markdownlint}"
expected_redocly=$EXPECTED_REDOCLY_VERSION
bundle_root="/opt/ci-tools/node/${expected_bundle}/node_modules"
npm_root="/opt/ci-tools/npm/${EXPECTED_NPM_VERSION}/node_modules"
expected_store="/var/cache/pnpm/store/v${EXPECTED_PNPM_STORE_VERSION}"

[[ $(id -u) != 0 ]]
writable_runtime_path=$(
	find /usr/local/LICENSE /usr/local/bin/node /usr/local/include/node \
		/usr/local/share/doc/node /usr/local/share/man/man1/node.1 \
		-writable -print -quit
)
if [[ -n $writable_runtime_path ]]; then
	printf 'Node runtime is writable by the job user: %s\n' \
		"$writable_runtime_path" >&2
	exit 1
fi

[[ $(node --version) == "v${expected_node}" ]]
[[ $(node --print 'typeof Temporal') == object ]]
[[ $(node --print 'process.config.variables.icu_small') == false ]]
[[ $NODE_VERSION == "$expected_node" ]]
[[ $(npm --version) == "$EXPECTED_NPM_VERSION" ]]
[[ $(node --print \
	"require('${npm_root}/brace-expansion/package.json').version") == "$EXPECTED_NPM_BRACE_EXPANSION_VERSION" ]]
[[ $(node --print \
	"require('${npm_root}/http-cache-semantics/package.json').version") == "$EXPECTED_NPM_HTTP_CACHE_SEMANTICS_VERSION" ]]
node - "${npm_root}/http-cache-semantics" <<'JS'
const assert = require('node:assert/strict');
const CachePolicy = require(process.argv[2]);
const request = {
  url: 'https://registry.example/package', method: 'GET',
  headers: { accept: 'application/json' }
};
const response = {
  status: 200, headers: { 'cache-control': 'public, max-age=600', vary: 'accept' }
};
assert.equal(new CachePolicy(request, response).satisfiesWithoutRevalidation(request), true);
response.headers.vary = 'accept, *';
assert.equal(new CachePolicy(request, response).satisfiesWithoutRevalidation(request), false);
JS
[[ $(node --print \
	"require('${npm_root}/ip-address/package.json').version") == "$EXPECTED_NPM_IP_ADDRESS_VERSION" ]]
[[ $(node --print \
	"require('${npm_root}/postcss-selector-parser/package.json').version") == "$EXPECTED_NPM_POSTCSS_SELECTOR_PARSER_VERSION" ]]
[[ $(node --print \
	"require('${npm_root}/tar/package.json').version") == "$EXPECTED_NPM_TAR_VERSION" ]]
bash "$(dirname "${BASH_SOURCE[0]}")/npm-tar.sh"
[[ $(node --print \
	"require('${npm_root}/undici/package.json').version") == "$EXPECTED_NPM_UNDICI_VERSION" ]]

node - "${npm_root}/undici" <<'JS'
const assert = require('node:assert/strict');
const { createServer } = require('node:http');
const { fetch } = require(process.argv[2]);

const server = createServer((request, response) => {
  response.writeHead(200, { 'content-type': 'application/json' });
  response.end('{"ok":true}');
});

server.listen(0, '127.0.0.1', async () => {
  try {
    const response = await fetch(`http://127.0.0.1:${server.address().port}/`);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true });
  } catch (error) {
    console.error(error);
    process.exitCode = 1;
  } finally {
    server.close();
  }
});
JS

node "$(dirname "${BASH_SOURCE[0]}")/undici-security.cjs" \
	"${npm_root}/undici"

[[ $(pnpm --version) == "$expected_pnpm" ]]
pnpm_executable=$(readlink -f "$(command -v pnpm)")
[[ $pnpm_executable == "/opt/ci-tools/pnpm/${expected_pnpm}/pnpm" ]]
[[ $(PATH=/usr/bin:/bin "$pnpm_executable" --version) == "$expected_pnpm" ]]
[[ $(od -An -tx1 -N4 "$pnpm_executable" | tr -d '[:space:]') == 7f454c46 ]]
"$(dirname "$pnpm_executable")/dist/node-gyp-bin/node-gyp" --version
[[ $(node --print \
	"require('/opt/ci-tools/pnpm/${expected_pnpm}/dist/node_modules/tar/package.json').version") == "$EXPECTED_NPM_TAR_VERSION" ]]
[[ $(pnpx --version) == "$expected_pnpm" ]]
dpkg-query --status libatomic1 |
	grep --line-regexp 'Status: install ok installed' >/dev/null
markdownlint-cli2 --version 2>&1 |
	grep --fixed-strings "markdownlint-cli2 v${expected_markdownlint}" >/dev/null
[[ $(node --print \
	"require('/opt/ci-tools/markdownlint-cli2/${expected_markdownlint}/node_modules/smol-toml/package.json').version") == "$EXPECTED_MARKDOWNLINT_SMOL_TOML_VERSION" ]]
[[ $(node --print \
	"require('/opt/ci-tools/markdownlint-cli2/${expected_markdownlint}/node_modules/katex/package.json').version") == "$EXPECTED_MARKDOWNLINT_KATEX_VERSION" ]]
node - "/opt/ci-tools/markdownlint-cli2/${expected_markdownlint}" <<'JS'
const assert = require('node:assert/strict');
const options = { paths: [process.argv[2]] };
Promise.all([
  import(require.resolve('micromark', options)),
  import(require.resolve('micromark-extension-math', options))
]).then(([{ micromark }, { math, mathHtml }]) => {
  const html = micromark('$$\nE = mc^2\n$$', {
    extensions: [math()], htmlExtensions: [mathHtml()]
  });
  assert.match(html, /class="katex"/);
}).catch(error => { console.error(error); process.exitCode = 1; });
JS
[[ $(node --print \
	"require('${bundle_root}/@redocly/cli/package.json').version") == "$expected_redocly" ]]
[[ ! -e ${bundle_root}/pnpm ]]
[[ $NPM_CONFIG_CACHE == /var/cache/npm ]]
[[ $PNPM_CONFIG_STORE_DIR == /var/cache/pnpm/store ]]
[[ -z ${PNPM_HOME+x} ]]
[[ -z ${PNPM_STORE_DIR+x} ]]
[[ ! -e $HOME/.config/pnpm ]]
[[ $(pnpm store path) == "$expected_store" ]]

[[ $(command -v node) == /usr/local/bin/node ]]
for command in markdownlint-cli2 npm npx pnpm pnpx redocly; do
	[[ $(command -v "$command") == "/opt/ci-tools/bin/${command}" ]]
done

for command in yarn yarnpkg; do
	if command -v "$command" >/dev/null 2>&1; then
		printf 'unsupported command is present: %s\n' "$command" >&2
		exit 1
	fi
done

if command -v vite >/dev/null 2>&1; then
	printf 'ci-node must not expose the Vite toolchain\n' >&2
	exit 1
fi

touch /var/cache/npm/.write-probe /var/cache/pnpm/store/.write-probe
rm -f /var/cache/npm/.write-probe /var/cache/pnpm/store/.write-probe

smoke_directory=$(mktemp -d /var/tmp/node-shadow-smoke.XXXXXX)
trap 'rm -rf "$smoke_directory"' EXIT
mkdir -p "${smoke_directory}/node_modules/.bin"

cat >"${smoke_directory}/package.json" <<'EOF'
{
  "name": "node-shadow-smoke",
  "private": true,
  "scripts": {
    "check": "redocly"
  }
}
EOF

cat >"${smoke_directory}/node_modules/.bin/redocly" <<'EOF'
#!/usr/bin/env sh
printf 'repository-local-redocly\n'
EOF
chmod 0755 "${smoke_directory}/node_modules/.bin/redocly"

actual=$(
	cd "$smoke_directory"
	pnpm run --silent check
)
[[ $actual == repository-local-redocly ]]

(
	cd "$smoke_directory"
	npm query ':root' |
		jq --exit-status 'length == 1 and .[0].name == "node-shadow-smoke"' >/dev/null
)
