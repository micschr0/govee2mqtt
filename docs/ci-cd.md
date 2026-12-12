# CI and dependencies

| Workflow | Checks |
| --- | --- |
| `rust.yml` | Formatting, Clippy, Rustdoc, tests, build and coverage; a separate runtime job runs the bounded fixture entry point and uploads redacted evidence with the source SHA on failure |
| `security.yml` | Actionlint, ShellCheck for the launcher and scripts, Cargo Audit and Gitleaks |
| `store-integrity.yml` | Package checksums and consistency of `SOURCE.json` / `SOURCE_TAG` |
| `package-verify.yml` | Ordinary Docker and add-on verification builds on native amd64 and arm64 runners; offline CLI smoke checks, no registry push |
| `renovate.yml` | Scheduled or manual Renovate runs; requires `RENOVATE_APP_ID` and `RENOVATE_PRIVATE_KEY` |

Rust CI runs on application and add-on packaging changes, root Dockerfile and
ignore rules, `mise.toml`, scripts, launcher sources, test fixtures and its
workflow, so runtime changes rerun both the ordinary gates and the runtime job.
Integrity CI checks the same package and exercises stale-input/version and
persistence regressions.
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

- Rust toolchain and both container builders are aligned on 1.100.1.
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

Store updates must keep sources, manifests, versions and checksums consistent.
All checks and build contexts use the same authoritative application sources.
Local commands and provenance: [development](DEVELOPMENT.md).

## Dependency update ownership

| Ecosystem | Owner | Scope |
| --- | --- | --- |
| Cargo | Renovate | Application `govee2mqtt_security_local/local-source/Cargo.toml` and `Cargo.lock` only. Excludes the vendored SQLite manifest and exact `=` version pinning. |
| GitHub Actions | Renovate | Action and reusable workflow references pinned to full commit SHAs. Excludes the Rust setup action and versioned inputs such as the mise binary. |
| Docker images | Maintainers | Manual only: Dockerfiles, Compose, the dev container and workflow image pins, including Renovate's own image. |
| Rust toolchain | Maintainers | Manual only: keep the Rust setup action, CI toolchain and Docker builder aligned. |

Renovate is the only scheduled dependency updater in this repository. All
updates, including lockfile maintenance and vulnerability fixes, require manual
review and merge. For Cargo updates, regenerate add-on metadata before rerunning
CI.

The workflow's `GITHUB_TOKEN` has `contents: read` for checkout. The Renovate
GitHub App must be installed for this repository and grant write access to
Contents (branches), Pull requests, Issues (Dependency Dashboard and labels),
Workflows (Actions updates), and Commit statuses. The workflow scopes the
installation token to `micschr0/govee2mqtt` and skips Renovate if either App
secret is missing.

To check the policy locally, use the Renovate version pinned in
[`renovate.yml`](../.github/workflows/renovate.yml) and run at the root of a
credential-free copy of the repository:

```shell
renovate-config-validator --strict --no-global renovate.json
renovate-config-validator --strict renovate.json
LOG_LEVEL=debug renovate --platform=local --dry-run=extract
```

The workflow also loads `renovate.json` as global configuration, which the
second validator command checks. Expect one Cargo manifest with its sibling
lockfile and the GitHub Actions workflows. Extraction also reports workflow
images and tool version inputs; the policy disables updates to those entries.
