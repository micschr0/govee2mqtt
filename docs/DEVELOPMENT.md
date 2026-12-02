# Development

The sole application tree is `govee2mqtt_security_local/local-source/`: Rust
sources, assets, test data, vendored patches, manifest and lockfile. The enclosing
directory is the complete Home Assistant build context. There is no root source
copy or `addon/` template. See [layout and comparison](SOURCE-LAYOUT.md).

Install [mise](https://mise.jdx.dev/installing-mise.html) (CI uses 2026.11.14),
Rust 1.100.0, Python 3, C/C++ build tools, CMake, pkg-config and the OpenSSL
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

Run `mise run runtime` on a disposable Linux runner with Python 3, OpenSSL, GNU
`timeout` and free UDP ports 4001–4003. It checks launcher failures, the Rust
cloud refresh worker over three outage/recovery cycles, and the bridge process
with a simulated MQTT broker, LAN lamp and HTTPS proxy. The process check
covers MQTT reconnect, five pinned discovery identities across bridge
restarts, LAN commands/readback, HTTP bind failures and startup while cloud
is unavailable. It compares MQTT payloads, not the Supervisor entity registry.
With `CARGO_TARGET_DIR` set, the process checks use its `debug/govee` binary.
Relative target paths resolve from the application source directory.
For network isolation, fetch the locked dependencies first:

```sh
unshare -Urn sh -c 'ip link set lo up && CARGO_NET_OFFLINE=true exec mise run runtime'
```

For an already built binary, `python3 scripts/verify-runtime.py <binary>` runs
only the process checks. The proxy observes requests it receives, not all egress.

For contributions, report the smallest reproducible case, then add a regression
test at the affected layer where practical. Include the tested revision,
commands, outcomes and limits in the PR. For real devices use the separate
[manual acceptance handoff](qa/manual-acceptance.md).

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
