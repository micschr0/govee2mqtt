# CI and dependencies

| Workflow | Checks |
| --- | --- |
| `rust.yml` | Formatting, Clippy, Rustdoc, tests, build, fixture runtime checks and coverage |
| `security.yml` | Actionlint, ShellCheck for the launcher and scripts, Cargo Audit and Gitleaks |
| `store-integrity.yml` | Package checksums and consistency of `SOURCE.json` / `SOURCE_TAG` |
| `package-verify.yml` | Ordinary Docker and add-on verification builds on native amd64 and arm64 runners; offline CLI smoke checks, no registry push |
| `renovate.yml` | Scheduled or manual Renovate runs; requires `RENOVATE_APP_ID` and `RENOVATE_PRIVATE_KEY` |

Rust CI runs on application and add-on packaging changes, root Dockerfile and
ignore rules, `mise.toml`, scripts, tests and its workflow. Integrity CI checks the
same package and exercises stale-input/version and persistence regressions.
Cargo Audit also runs weekly. Pushes to `stable/*` run the release candidate
checks on the pushed SHA without a pull request, tag or publishing workflow.
Renovate is maintenance automation, not a candidate gate; do not dispatch it
just to verify a candidate.

When using Super Board, configure its merge gate to run the current
[repository verification task](DEVELOPMENT.md) from the repository root. Use
the gate with the reviewed PR head SHA (`--expect-head`) to verify against
the current base before merging. A local gate pass does not replace the
[candidate CI evidence](RELEASE.md#stable-release-gates).

## Update rules

- Rust toolchain and store builder are aligned on 1.100.0.
- Rust CI pins mise separately. The project uses mise only to run tasks, so it
  does not declare tool versions in `mise.toml` or need a `mise.lock`.
- Actions are pinned to commit SHAs.
- Both container recipes use Debian 13 (Trixie). Its main, updates and security
  snapshots are pinned; APT verifies signatures and fails if any index is missing.
- The primary `Cargo.lock` pins the application's complete dependency graph,
  including the local SQLite patch. Its standalone upstream benches and
  development-only dependencies are not built by the application.
- `chrono` 0.4.45 and `chrono-tz` 0.10.4 are at their latest stable releases.
  Cargo Audit reports them as unmaintained (RUSTSEC-2026-0543 and
  RUSTSEC-2026-0555); there is no fixed version. Replacing the date/time APIs
  with a different library and testing persisted data compatibility is separate
  from a dependency update. The audit warnings remain visible.
- Renovate owns Cargo and GitHub Actions version updates; automerge is disabled.
- Update Docker base images and the pinned Rust toolchain manually.
- After reviewing a Cargo update, regenerate add-on metadata before rerunning CI.

Store updates must keep sources, manifests, versions and checksums consistent.
All checks and build contexts use the same authoritative application sources.
Local commands and provenance: [development](DEVELOPMENT.md).
