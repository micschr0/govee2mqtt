# Release and rollback

The Home Assistant package version comes from `govee2mqtt_security_local/config.yaml`.
`SOURCE_TAG`, `SOURCE.json`, `.dockerignore` and `SHA256SUMS` are generated from
the package inputs. The embedded build version comes from `SOURCE_TAG` in both
Docker builds. The authoritative changelog is in the add-on directory.
In `SOURCE.json`, `content_id` identifies the package inputs; `baseline` records
the historical fork origin. See [integrity and provenance](SOURCE-LAYOUT.md#integrity-and-provenance)
for how these differ from the reviewed Git commit.

Obtain explicit maintainer approval before running a release build or release
script, creating a release tag, or publishing. Ordinary verification builds
require no release approval.

## Stable release gates

1. Run `mise run verify` and `mise run runtime` in a disposable test environment
   against the same clean candidate commit. Both honor `CARGO_TARGET_DIR`; the
   runtime checks use local fixtures, not real devices or cloud services.
2. Record GitHub Rust, Store integrity, Security and Package verification run
   links for the exact candidate SHA. Require both `Package / amd64` and
   `Package / aarch64` (arm64) to pass. Each native job builds and smoke-tests
   both image formats, checks architecture and embedded CalVer, and pushes no images.
   The operator then runs the [same-ID Supervisor upgrade and restoration](qa/stable-supervisor-upgrade.md).
3. Record [manual acceptance](qa/manual-acceptance.md) for an actual supported
   device, including an offline restart with cloud disabled. If shipping
   cloud opt-in, record LAN continuity with the opted-in cloud unreachable.
4. The operator enables and verifies the private reporting route in
   [SECURITY.md](../SECURITY.md).

When a verification push is authorized, push the candidate to `stable/*` early
and follow CI through completion. A candidate branch can carry `stage: stable`
without changing the regular store. The stage flag is metadata, not approval.
Keep the candidate version distinct from the regular store's current version.
Changes to the tested candidate invalidate affected evidence; record the new
revision and repeat the affected checks before approving it.

If an owner check requires the installed regular-store build, list it as
pending in the release approval request. Keep it open until the owner runs the
check, then record the result against the installed version and source SHA.

## After explicit maintainer approval

### Regular Home Assistant store update

The regular store repository URL follows `main`, not Git tags or GitHub
Releases. Use an unused `YYYY.MM.DD` version and publish only the approved tree.
Keep the URL and app slug unchanged. Record the published commit and package
version, then reload the store and update the existing app without uninstalling.

### Optional Git tag

Use a clean checkout, an unused version and `git-cliff`. With `TAG_NAME` set to
the approved version, `scripts/tag-release.sh` generates the changelog, updates
the add-on version and checksums, commits that metadata, and only then creates
the local tag. It does not push or publish. Check that the tag resolves to that
commit and that `config.yaml`, `SOURCE_TAG` and `SOURCE.json` in the tagged tree
all carry the same version. Preserve the reviewed revision and image digest.

## Rollback

Before upgrading, back up options and the persistent `/data` and `/app/config`
mounts (Docker uses `/data` only). Keep the previous verified image or package and
its identity. If an upgrade fails, stop the new bridge and restore the matching
old version and data together on a disposable instance first. Keep the same
add-on slug; do not uninstall to downgrade. An image rollback alone does not
roll back stored data, and arbitrary downgrades are not supported.

## Historical evidence: 2026.12.01

The published package for `5f8616cb_govee2mqtt_security_local` came from Git commit
`83dd57c069d8527fc399e8124235f7a6a4ef36e6`. Its `SOURCE.json` recorded `content_id`
`719332aa83def9a19c87c0989521e496616d3244eb3dececd6cb6df0a09ea119`.
The evidence below applies to this release only.

- [Public Store discovery](https://github.com/micschr0/govee2mqtt/actions/runs/46557854734)
  found this app ID, version, and commit in the regular Store without installing it.
- [Package verification](https://github.com/micschr0/govee2mqtt/actions/runs/46534407009)
  built and smoke-tested both the standalone Docker and add-on images from that
  exact commit on native `amd64` and `aarch64` runners.
- [Isolated Supervisor upgrade and restore](https://github.com/micschr0/govee2mqtt/actions/runs/46534733209)
  used Supervisor `2026.11.0` on `amd64` and kept the regular app ID through a
  private mirror of the unchanged Store URL. It updated from `2026.11.26`
  (`791f4df9cd8af6e998be9f193fcb59d67c57efa0`) to `2026.12.01`, verifying the
  installed package metadata and image ID
  `sha256:b6d6b46978fcc60f52775352d7b59da51510478f73f619c5eb50020b40fe479f`.
  Options, markers in `/data` and `/app/config`, and the saved boot override
  survived the update. The full backup restore recovered the baseline build,
  options, markers, and boot override. MQTT worked and Home Assistant entity
  IDs stayed the same after both operations. This run did not
  test installation from the public Store or a downgrade without restoring data.
- [Isolated HAOS guest reboot](https://github.com/micschr0/govee2mqtt/actions/runs/46555922715)
  confirmed that the app built from the release commit started automatically
  and reconnected to MQTT after the guest reboot.

Discovery and upgrade used workflow commit `b951b881c37850f529b8fb61c77f854aa24319c2`;
the reboot used `7c7a22679e16d3f0cf2c50dba873c5f362d292c7`. These identify the test
harnesses, separate from the release commit.
