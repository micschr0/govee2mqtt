# Development

The sole application tree is `govee2mqtt_security_local/local-source/`: Rust
sources, assets, test data, vendored patches, manifest and lockfile. The enclosing
directory is the complete Home Assistant build context. There is no root source
copy or `addon/` template. See [layout and comparison](SOURCE-LAYOUT.md).

Install [mise](https://mise.jdx.dev/installing-mise.html) (CI uses 2026.12.2),
Rust 1.100.1, Python 3, C/C++ build tools, CMake, pkg-config and the OpenSSL
prerequisites. mise runs tasks with the existing tools on `PATH`. If mise asks
you to trust the project, review `mise.toml` and run `mise trust` from the root.

From the repository root, run `mise run verify` for formatting, Clippy, Rust tests,
an ordinary build, package integrity and Python fixture tests, in that order.
Run `mise tasks ls` to see all tasks. For individual steps, run
`mise run check`, `mise run fmt`, `mise run clippy`, `mise run test`,
`mise run build` or `mise run integrity`. Set `CARGO=/path/to/cargo` to override
the Cargo executable.

For direct Cargo and CLI use:

```sh
cd govee2mqtt_security_local/local-source
cargo check --locked
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --locked
cargo run --locked -- --help
```

Run CLI commands from that directory so the relative `assets/` path resolves.
HTTP remains disabled without explicit configuration; running `--help` starts no
services. Historical issue links and third-party attribution remain unchanged.

From the same directory, run `cargo test --locked cache::sqlite_compatibility_tests`
to check cache behavior with synthetic data and temporary files. When the cloud
cache file is corrupt, the application leaves it intact and uses an in-memory
cache: it fetches on a miss and reuses the result under the usual expiration rules.

Run `mise run runtime` on a disposable Linux runner with Python 3, OpenSSL and
free UDP ports 4001–4003. The shared entry point
`scripts/run-runtime-checks.py` applies per-check deadlines and a 40-minute total
budget to four checks:

- `launcher`: the real `run.sh` against a stubbed bashio/Supervisor contract and
  a recording `exec`; no services.
- `cloud-recovery`: the Rust cloud-refresh worker test over synthetic
  failure/recovery data; no network or credentials.
- `bridge`: `scripts/verify-runtime.py` with a loopback MQTT broker, UDP lamp,
  HTTPS proxy and HTTP bind probes; no devices or cloud credentials. It covers
  HTTP opt-in/bind errors, MQTT discovery across restarts, LAN commands and
  cloud-outage recovery.
- `http-negative-control`: a scratch copy with injected HTTP startup defects; it
  proves the bridge assertions fail instead of silently passing.

`python3 scripts/run-runtime-checks.py --list` prints the exact commands, fixture
scope and deadlines. Each check starts only its own loopback fixtures; the
wrapper kills the whole child process group on timeout, and the suites remove
their temporary files and sockets. Evidence is written to
`target/runtime-logs/<source-sha>/summary.txt` plus one log per check; set
`GOVEE_RUNTIME_LOG_DIR` to choose another root. Logs are redacted and the source
SHA is retained. The HTTP negative control refuses a dirty working tree, so
commit before running the full entry point.

`mise run runtime-self-test` deliberately exercises an assertion failure and a
timeout through the same wrapper and fails unless both are recorded with
redacted logs and the source SHA. CI runs it before the real checks; when a
runtime check fails, the runtime job uploads the evidence directory as an
artifact. It compares MQTT payloads, not the Supervisor entity registry.

With `CARGO_TARGET_DIR` set, the process checks use its `debug/govee` binary.
Relative target paths resolve from the application source directory. For network
isolation, fetch the locked dependencies first:

```sh
unshare -Urn sh -c 'ip link set lo up && CARGO_NET_OFFLINE=true exec mise run runtime'
```

For an already built binary, `python3 scripts/verify-runtime.py <binary>` runs
only the process checks. The proxy observes requests it receives, not all egress.

### MQTT discovery restart evidence

For [#4](https://github.com/micschr0/govee2mqtt/issues/4), the process runner
checks the initial start and three sequential restarts using one disposable
Bridge data directory and one loopback broker listener. The simulated H6072
starts each run with the same scan response and LAN state. The Bridge runs
`serve --no-multicast --scan 127.0.0.1` with cloud disabled. The last restart
also checks explicit loopback HTTP and a blank cloud key; the discovery inputs
stay the same. The broker speaks MQTT 3.1.1 and does not store sessions or
retained messages. Each start must publish the five pinned local topic/unique
ID/device identifier tuples under `homeassistant`. The runner compares the
full payload bytes from registration through LAN readback, with no fields
normalized. Identical republishes of one topic are allowed; extra or missing
topics, duplicate unique IDs and changed payloads fail the check. The separate
H60C1 palette test checks empty retained QoS 1 cleanup publishes and their
acknowledgment; normal discovery configs are non-retained QoS 0 publishes.

From a clean test checkout with locked dependencies cached, embed its full SHA
in the Bridge build and keep the output of the successful isolated run:

```sh
set -e
export GOVEE_CI_TAG="$(git rev-parse --verify HEAD)"
unshare -Urn sh -c 'ip link set lo up && CARGO_NET_OFFLINE=true exec mise run runtime' \
  > mqtt-runtime.log 2>&1
sed -n 's/^MQTT_DISCOVERY_EVIDENCE //p' mqtt-runtime.log |
  python3 -m json.tool > mqtt-discovery-restarts.json
```

The JSON records the build version from MQTT, exact synthetic LAN fixture,
discovery prefix, expected and observed identity sets, and unmodified payloads.
The four full payload sets matched byte for byte, so the record stores their
common content once. The historical [H6022 results](security/TEST-MATRIX.md)
use a different input, and their referenced baseline and patch JSON files are
absent from this checkout. The pinned upstream commit
`6f5a8449ca63da8bdc7cc696288a993681ff2a69` could not resolve its locked `arc-swap`
dependency offline. Same-input upstream comparison and
[Home Assistant registry acceptance](qa/manual-acceptance.md#mqtt-discovery-registry-gate)
remain open for #4.

`mise run http-negative-control` runs only the HTTP negative control. It builds a
scratch copy of the application tree, injects an unintended default HTTP
listener, then a server that ignores the configured bind address, and requires
the unchanged `verify-runtime.py` checks to reject each mutation. It rebuilds
the pristine binary and refuses to finish on a dirty tree; the scratch copy is
removed. Prerequisites match `mise run runtime` except for the cloud and palette
fixtures; expect a few minutes after the first build.

After changing package inputs, from the repository root:

```sh
python3 scripts/check-store-source.py --write
mise run integrity
(cd govee2mqtt_security_local && sha256sum --strict -c SHA256SUMS)
```

Review and commit the regenerated metadata with the change. Only metadata is
generated, never a second source tree. Keep the package version unchanged except
when preparing a distinct candidate or an approved update. No exporter or fixed-HEAD export pin
is needed; Git revisions plus content hashes record provenance.

Run `mise run docker` to check integrity and build the ordinary image.
[Docker](DOCKER.md) and [add-on verification](ADDON-VERIFICATION.md) use the
non-release `verification` profile (dev, debug info off, incremental off).
See [release and rollback](RELEASE.md) for approval and candidate evidence.
Image and fixture checks do not replace an isolated Supervisor upgrade or device
acceptance; see the [security matrix](security/TEST-MATRIX.md).

## Contribution checks

For a bug fix, report the smallest failing input or command and the expected
and observed behavior. When practical, add a regression test at the layer
that failed and show it fails before the fix and passes after it.

Choose checks based on what could break and the consequences of failure. For
example, run `cargo test --locked <test-name>` from the application tree for
one Rust regression, or
`timeout 30s python3 -m unittest discover -s tests -p test_launcher.py -v`
from the root for launcher behavior. Broaden to `mise run verify` for changes
that affect multiple layers. Add `mise run runtime` when the change could affect
startup, MQTT, LAN or cloud recovery. Cover representative success, failure and
recovery cases where relevant. Use the Rust CI coverage summary to find risky
untested paths; there is no percentage target. For trivial, reversible docs-only
changes, check the text, links and any changed commands; no regression test is needed.

`tests/test_launcher.py` runs the real `govee2mqtt_security_local/run.sh` with a
stubbed bashio/Supervisor contract and a recording `exec` target that mirrors the
app's fail-closed environment parsing. It covers option mapping, MQTT precedence,
startup failures and log hygiene. Supervisor schema
validation, a real broker and Supervisor autostart remain real-HA acceptance; see
[add-on verification](ADDON-VERIFICATION.md).

Use synthetic accounts, fixtures and disposable storage for automated tests.
Keep real devices and live cloud credentials out of those tests. If automation
is impractical, explain why and record the manual setup and inputs, expected
and observed results, and what the evidence still leaves uncertain.
Report a prepared check as pending until it runs. For real device observations,
use the separate [manual acceptance handoff](qa/manual-acceptance.md) and record
the owner's confirmation separately from automated results.

## Writing and review

Write commits and PRs in English. Describe the problem and outcome. For Super
Board contributions, follow the installed writing standard
at `.claude/skills/super-board/references/writing-standard.md`.

- **Finished-work handoffs:** For each proof, state the exact commit SHA, what
  was checked (including exact commands), the result, and any gate still open.
  Note material limitations. Report branch CI, PR merge-tree checks, and tests
  of the app installed under a real Supervisor as separate proofs.
- **Delegated sessions:** Make each task brief self-contained: give the exact
  commit SHA, the authority granted and its limits, the evidence already
  established, and the gates still open.
- **Behavior findings:** Put the examined commit SHA next to each claim about
  current behavior. For explicitly historical tasks, keep the stated pin.

After review and applicable checks pass, use the [documented merge gate](ci-cd.md)
with the reviewed PR head. Release approval remains separate.
