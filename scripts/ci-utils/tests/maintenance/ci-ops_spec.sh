# shellcheck shell=bash

Describe 'ci-ops cleanup'
ops="${CI_UTILS_BIN:-$SHELLSPEC_PROJECT_ROOT/ci-utils/bin}/ci-ops"
It 'shows the operational interface offline'
When run "$ops" cleanup --help
The status should be success
The output should include 'install'
The output should include 'schedule'
The output should include 'logs'
The output should include 'plan'
The output should include 'run'
End
It 'explains the separate service job without contacting a daemon'
When run "$ops" cleanup install --help
The status should be success
The output should include '--require-version'
End
It 'does not let callers override the protected policy'
When run "$ops" cleanup run --config /tmp/other
The status should equal 2
The error should include 'unrecognized arguments'
End
End
