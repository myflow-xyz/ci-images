# ci-ops cleanup

The [system-wide CLI installation](../installation/install.md#debian-service-installation) provides this command. After [Debian runner setup](../../../../docs/maintenance.md#debian-runner-setup), an administrator installs or updates the service in a separate job.

```bash
sudo /usr/local/bin/ci-ops cleanup install
```

Installation runs locally and requires root. It generates missing `/etc/ci-utils/host.json` and `/etc/ci-utils/cleanup.json` from the installed templates. It preserves existing files. A dedicated runner needs no manual configuration or job wrapper. Resolve missing prerequisites and rerun the same command. The timer stays unchanged until checks pass.

The [runner policy](../../../../docs/maintenance.md#runner-policy) requires a strict age over 24 hours, including cache last use. An overdue disposable CI container can receive SIGKILL ten seconds after SIGTERM. Unwrapped jobs can overlap cleanup. Unused images are eligible except for protected images, including `ci-*`, `pki-e2e` and `pki-ci-e2e`. Volumes are preserved.

For [shared runner caches](../../../../docs/maintenance.md#shared-runner-caches), `plan` previews Go build and pnpm expiry and the separate Go module reset decision. Standard runner services use automatic job hooks. Restart drained runners after first installation and let each complete a job. Check for `hooks-pending`, `runner-busy` or `uncoordinated-jobs` if files are skipped.

The socket accepts only the operations below. Run them as `ci-runner` without elevation after the service is installed. Use `ci-ops cleanup --help` offline.

| Command | Result |
| --- | --- |
| `ci-ops cleanup status` | Current activity, job count, unresolved work and last recorded cleanup result. |
| `ci-ops cleanup schedule` | Timer state, daily calendar and systemd trigger times with timezone. An active timer with no recorded trigger shows `never`. An inactive timer with no history shows `unavailable`. |
| `ci-ops cleanup logs` | Last 50 cleanup entries. Use `--lines 20` to change the count or `--follow` to stream. |
| `ci-ops cleanup plan` | Read-only inventory with candidates and exclusions. Active jobs and resources can change after preview. |
| `ci-ops cleanup run` | One guarded cleanup. Wait for the result. The timer schedule stays unchanged. |

Only `run` changes Docker resources. It uses the same runner profile as the timer. A busy gate defers cleanup. Check status before retrying. If completion is uncertain, follow [recovery](../../../../docs/maintenance.md#reconcile-uncertain-completion). Missing service access, failed requests and incomplete cleanup return nonzero. A successful run may have no eligible resources.

Reports show up to 200 detail records per resource kind. Candidates, signals and removals take priority over exclusions and skips. The result lists omitted counts in `details_omitted`. If the next action and its target ID cannot fit, cleanup stops before that action with exit 5. Preview the remaining work before retrying.

The installer checks the runner account through a local systemd socket. The service checks the connecting UID and accepts only these operations. It reads the cleanup journal without granting access to the rest of the system journal. Status, schedule and logs remain available if Docker stops.

Run `(cd scripts && shellspec ci-utils/tests/maintenance/ci-ops_spec.sh)` from the repository root.
