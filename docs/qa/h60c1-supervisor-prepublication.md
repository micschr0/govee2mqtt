# H60C1 palette candidate: isolated Supervisor verification

Run this harness on a disposable amd64 Linux VM with Docker and no route to a
production LAN, Home Assistant or MQTT broker. It starts a privileged
development container with its own Docker daemon and anonymous volumes. It
binds no host files or ports. Allow normal TLS access for public HA images,
the official MQTT app repository and package build dependencies. Use only the
synthetic lamp and options in this checkout; no host or account credentials
are needed. The harness stops and removes only its own lab and volumes.

The [historical pilot job](https://github.com/micschr0/govee2mqtt/actions/runs/46322149390/job/141532485064)
ran at harness SHA `033971e86d3073900ef62090412b4471244c47f7` against
`2026.11.25` → `2026.11.26`. That is control evidence only. The palette run
starts from the published `2026.11.26` package tree at
`791f4df9cd8af6e998be9f193fcb59d67c57efa0`. Public `main` at
`037d82fbef9fc30b0e87662e9322e47c737d1967` contained that same add-on tree when
checked. Recheck the public version before promotion; if it advanced, use the
then-installed baseline and retest.

## Run on GitHub's disposable amd64 runner

Use the separate harness checkout. After product review, push the exact
candidate to `refs/heads/stable/h60c1-palettes` for the package and repository
checks. Fill the committed sidecar pin only after the candidate SHA and
version are final. The sidecar checks both SHAs against the QA branch name and,
for upgrade mode, the head fetched directly from `stable/h60c1-palettes`.
It refuses an unset pin or a different commit. It never checks out or uses
the candidate as the source of the workflow.

Run the launch commands below with an authenticated maintainer Git
connection allowed to create branches containing workflow changes and a
`gh` login with Actions read access. For HTTPS token pushes this requires
Contents and Workflows write on a fine-grained token (or `repo` and
`workflow` on a classic token). Use an operator credential, not an Actions
`GITHUB_TOKEN` push, which would suppress the new push-triggered workflow.
GitHub Actions and the `ubuntu-24.04` hosted runner must be enabled. The job
itself needs only `contents: read` and uses no repository secrets.

```bash
set -euo pipefail
umask 077
export GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0
: "${CANDIDATE_SHA:?exact reviewed commit}"
: "${CANDIDATE_VERSION:?distinct version from config.yaml}"
repo=micschr0/govee2mqtt
store=https://github.com/$repo
pin=.github/ci/h60c1-supervisor-candidate.json
candidate_ref=refs/heads/stable/h60c1-palettes

test -z "$(git status --porcelain)"
if ! jq -e --arg sha "$CANDIDATE_SHA" --arg version "$CANDIDATE_VERSION" \
  '.sha == $sha and .version == $version' "$pin" >/dev/null; then
  jq -n --arg sha "$CANDIDATE_SHA" --arg version "$CANDIDATE_VERSION" \
    '{sha:$sha,version:$version}' > "$pin"
  git add -- "$pin"
  git commit -m 'test: pin the reviewed H60C1 candidate'
fi
HARNESS_SHA=$(git rev-parse HEAD)
report=$(mktemp -d)

launch_sidecar() {
  local mode=$1 branch ref expected existing confirmed run_id attempt metadata log watch_status=0
  branch="stable/qa-h60c1-supervisor/$mode-$CANDIDATE_SHA-$HARNESS_SHA"
  ref="refs/heads/$branch"
  bash .github/ci/h60c1-supervisor-input.sh "$branch" "$pin" "$HARNESS_SHA" || return
  if [[ $mode == upgrade ]]; then
    test "$(git ls-remote --exit-code "$store" "$candidate_ref")" = \
      "$CANDIDATE_SHA"$'\t'"$candidate_ref" || return
  fi
  expected="$HARNESS_SHA"$'\t'"$ref"
  existing=$(git ls-remote --heads "$store" "$ref") || return
  if [[ -z $existing ]]; then
    git -c push.followTags=false push "$store" "$HARNESS_SHA:$ref" || return
  elif [[ $existing != "$expected" ]]; then
    echo "QA ref exists at a different SHA: $existing" >&2
    return 1
  fi
  confirmed=$(git ls-remote --exit-code --heads "$store" "$ref") || return
  if [[ $confirmed != "$expected" ]]; then
    echo "QA ref did not resolve to $HARNESS_SHA: $confirmed" >&2
    return 1
  fi
  for attempt in {1..30}; do
    run_id=$(gh api --method GET "repos/$repo/actions/runs" \
      -f event=push -f branch="$branch" -f head_sha="$HARNESS_SHA" \
      --jq '[.workflow_runs[] | select(.path == ".github/workflows/supervisor-boot-pilot.yml")][0].id // empty')
    [[ -z $run_id ]] || break
    sleep 5
  done
  if [[ -z $run_id ]]; then
    echo "No Sidecar run found for $branch at $HARNESS_SHA." >&2
    return 1
  fi
  timeout 50m gh run watch --repo "$repo" "$run_id" --interval 10 --exit-status || watch_status=$?
  metadata=$(gh run view --repo "$repo" "$run_id" --json headSha,headBranch,conclusion,url,jobs)
  jq -e --arg sha "$HARNESS_SHA" --arg branch "$branch" \
    'select(.headSha == $sha and .headBranch == $branch)' <<< "$metadata"
  log="$report/supervisor-$mode-$run_id.log"
  gh run view --repo "$repo" "$run_id" --log > "$log"
  printf 'Full run log: %s\n' "$log"
  grep -F "Supervisor harness SHA: $HARNESS_SHA" "$log"
  grep -Fi "candidate SHA/version: $CANDIDATE_SHA $CANDIDATE_VERSION" "$log"
  if (( watch_status != 0 )); then return "$watch_status"; fi
  if [[ $mode == upgrade ]]; then
    grep -F 'PASS: regular store app ID, real update' "$log"
    grep -E '(^|[[:space:]])PASS: H60C1 scene lifecycle in real Core and Mosquitto\.$' "$log"
    grep -F 'PASS: regular store full restore' "$log"
  else
    grep -F "PASS: public Store $store discovered 5f8616cb_govee2mqtt_security_local at $CANDIDATE_SHA ($CANDIDATE_VERSION); no app installed." \
      "$log"
  fi
}

launch_sidecar upgrade
```

Keep the run and job links and the log. Require the `PASS` lines for the real
update, the H60C1 Core/Broker lifecycle and the full restore. The run's
`headSha` identifies the harness. The candidate's four workflows run on
`stable/h60c1-palettes`; their proof is independent of the sidecar. An exact matching QA ref is reused
without another push. For a new ref, the absence check and standard push are
separate operations, so avoid concurrent pushes to the same QA ref. If you
need another execution of the same sidecar, use `gh run rerun` on its exact
run ID. Re-review the pinned diff before pushing it.

## Run locally when a disposable native VM is available

Set `SOURCE_REPO` to an absolute path to a **local** Git repository containing
both commits (an imported bundle or a clone with the exact objects is enough).
Set `CANDIDATE_SHA` to the final, reviewed 40-character commit, and
`CANDIDATE_VERSION` to its unused `YYYY.MM.DD` version from `config.yaml`.
Review the candidate Dockerfile for the verification profile before running it.
Use Bash, Git, Python 3, jq and GNU coreutils.

```bash
set -euo pipefail
umask 077
baseline=791f4df9cd8af6e998be9f193fcb59d67c57efa0
: "${SOURCE_REPO:?absolute path to the local repository}"
: "${CANDIDATE_SHA:?exact reviewed commit}"
: "${CANDIDATE_VERSION:?distinct version from config.yaml}"
report=$(mktemp -d)
args=("$SOURCE_REPO" "$baseline" 2026.11.26 "$CANDIDATE_SHA" "$CANDIDATE_VERSION")

# Offline preflight; skip this separate command if running the full harness.
bash .github/ci/prepare-store-mirror.sh "$report/preflight" "${args[@]}"

# Native disposable VM only; verification-profile package builds, no publication.
QA_REQUIRE_H60C1_CORE_PROBE=1 \
  timeout --kill-after=90s 45m bash .github/ci/run-store-supervisor.sh "${args[@]}" \
  2>&1 | tee "$report/supervisor.log"
```

The preflight fetches from the local repository only. It rejects ref names,
non-descendants, version reuse/mismatch and stale package metadata. It
archives both unchanged commit trees and creates a fresh bare mirror with
`HEAD` pointing to its own `main` and both source commits retained. The full
run repeats preflight and logs the **separate** harness and source SHAs,
versions, package content IDs and installed Docker image IDs. It uses
Supervisor 2026.11.0 from the pilot's pinned digest. Core/Mosquitto defaults are
2026.11.3/7.1.3. HA's upstream stable feeds can move; if versions drift, first
confirm compatible stable versions on the disposable VM, then set the exact
`QA_CORE_VERSION` and `QA_MOSQUITTO_VERSION` for a new run. Record their
versions and image IDs from that run.

For a historical replay with an earlier candidate that predates
`h60c1_palettes`, run the local harness with `QA_REQUIRE_H60C1_CORE_PROBE=0`.
That replay gives update and restore evidence for those commits only.
The pinned GitHub H60C1 upgrade workflow always requires the probe.

A pass requires these observations in order:

1. Supervisor registers exactly `https://github.com/micschr0/govee2mqtt` and
   discovers app `5f8616cb_govee2mqtt_security_local`. Only its Git process
   rewrites the URL to the private mirror. The API, cached origin URL, cached
   commit and advertised private `main` agree at every transition.
2. The baseline installs and connects to real Mosquitto with synthetic
   credentials; real Core discovers the loopback lamp and bridge IDs. The
   harness records typed settings, a saved `manual` override to the default
   `auto`, and distinct `/data` and `/app/config` markers, then takes a full
   Supervisor backup.
3. Only private `main` moves. The store offers a distinct update under the
   same ID. Supervisor performs **Update** without uninstall. The running
   image's label, CLI version, source metadata, package input checksums and
   startup log match the candidate. MQTT reconnects, and the original settings,
   boot override, marker bytes and Core entity/unique IDs are preserved.
4. The test changes both markers, a setting and the boot override, returns
   private `main` to baseline, and invokes **full backup restore**. The baseline
   image metadata, original options, markers, boot override, ID, MQTT and HA
   entity identities must return. A manual start after restore, if needed to
   check runtime, is never counted as autostart.

This container run proves preservation of the boot setting. The
[stable release gates](../RELEASE.md#stable-release-gates) require the linked
[same-ID operator procedure](stable-supervisor-upgrade.md#update-and-restore-under-the-same-id),
whose step 3 calls for a full host reboot with the candidate installed.
That is a pending pre-publication operator check, independent of GitHub branch
protection. A GitHub-hosted job cannot reboot its host and resume checking the
same installation. For this check, use a disposable Supervisor host with a
persistent private URL rewrite and isolated fixtures. On the exact candidate,
record `ha apps info 5f8616cb_govee2mqtt_security_local --raw-json` with the
saved override; set Start on boot on, issue `ha host reboot`, and record that
the app starts and reconnects to MQTT before any manual start. Restore the
saved switch afterwards. A container or Supervisor restart is not a host boot.

### Optional candidate-specific palette smoke

After review of the final schema, provide `PALETTE_OPTIONS_FIXTURE` as an
absolute path to JSON with `option` (the exact `h60c1_…` option key),
`activate` (one valid synthetic configured value) and `withdraw` (the actual
disabled/empty value). The smoke preserves the other synthetic settings,
saves each value, restarts the running candidate and compares Supervisor
readback and `/data/options.json`. If omitted, the log says `SKIP`. If it
fails, the harness still tries the full backup restore, then returns failure.

### Required H60C1 Core/Broker lifecycle

The pinned H60C1 upgrade sidecar runs `.github/ci/h60c1_core_probe.py` after it
verifies the candidate image and before it restores the baseline. It uses
the installed candidate's `h60c1_palettes` schema and a second loopback lamp,
an H60C1 at `127.0.0.2`.
The original H6072 fixture remains the baseline continuity check. The probe
reuses the installed Core image as a temporary test client and observer in
the lab's private network namespace. The outer host needs only Python 3;
the Core image supplies the WebSocket and MQTT clients.

Require `PASS: H60C1 scene lifecycle in real Core and Mosquitto.` from the
same upgrade run as the update and restore PASS lines. The harness requires
both a zero exit status and that exact probe line. A failure still goes
through the full baseline backup restore, then returns failure. The probe
checks:

- Core discovers an MQTT scene attached to the H60C1. A separately logged-in
  non-admin calls `scene.turn_on`; Mosquitto receives `APPLY` and the H60C1
  receives exactly one expected single-segment UDP batch.
- Renaming preserves the Core registry entry. Restarting Mosquitto
  reconnects the app and Core to that scene.
- A colorless row withdraws the scene while Core is online. An empty list
  clears discovery while Core is stopped. On cold start Core has only the
  stale registry entry; an administrator removes it through the registry API.
  At each boundary the old scene call and an explicit old MQTT command
  produce no control UDP at the synthetic H60C1.
- With the bridge started first and a retained `APPLY` seeded in Mosquitto,
  bridge startup, Core birth and re-add produce no control UDP. After
  clearing the retained test message, explicit activation works again. An
  online empty reset then removes the scene before backup restore.

For an offline check of the probe's event handling, run
`python3 .github/ci/test-h60c1-core-probe.py`. Only the full sidecar run proves
the Core/Broker path. The admin registry API is the backend for manual
deletion; it does not prove that a person can find the control in the UI.
The form usability test and physical lamp observations are separate.

## Exact-candidate evidence and regular Store promotion

- On the same clean candidate run `mise run verify`, `mise run runtime` in
  isolation, and retain the warning-as-error Rustdoc result. Follow
  [Release and rollback](../RELEASE.md) for private reporting and manual
  acceptance. Record attributable owner observations pending if they require
  the installed public Store version; synthetic tests do not establish device
  behavior.
- A verification push to `refs/heads/stable/h60c1-palettes` pointing
  **directly** at `CANDIDATE_SHA`
  triggers Rust, Store integrity, Security, and Package verification. The
  Supervisor sidecar is independent of that push. Package verification must
  show two successful native jobs for the exact SHA: `Package / amd64` on
  `ubuntu-24.04` and `Package / aarch64` on `ubuntu-24.04-arm`. Each builds and
  smoke-tests both the ordinary Docker image and the source-built Supervisor
  app image, checks architecture and embedded version, and publishes nothing.
  Record job links and the four workflow run links. Security covers
  Actionlint, ShellCheck, Cargo Audit and Gitleaks. Check any active repo
  rules, branch protection, and required status checks.
- After promotion approval, the publishing mutation is the public
  `refs/heads/main` moving to the checked `CANDIDATE_SHA`. If allowed, use an
  ordinary non-force fast-forward of that SHA. Freshly resolve `main` and
  check `git merge-base --is-ancestor "$PUBLIC_MAIN_SHA" "$CANDIDATE_SHA"`
  before promoting. Do not fast-forward a diverged tree or bypass repo
  rules. If the required merge path yields a different commit, pin that
  final tree in advance and rerun affected exact-SHA gates before publishing.
  A `stage: stable` flag, a `stable/*` push, a tag or a GitHub Release does
  not update the regular Store. No tag, Release, or release build is needed.
- After the authorized ref change, verify from an environment without the
  private URL rewrite that public `HEAD` still follows `main`, `main` equals
  the approved candidate, and the raw pinned regular store manifest and
  package metadata match. Confirm that there is one discoverable slug, the
  version/`SOURCE_TAG`/`SOURCE.json` agree, and the archive passes source
  integrity. A fresh disposable regular Store refresh must discover that
  version for the same full ID; public ref and package checks alone do not
  prove Supervisor discovery.

**Real public discovery after promotion:** with the same pinned `HARNESS_SHA`
and `launch_sidecar` function, run `launch_sidecar discovery` after
`git ls-remote --symref "$store" HEAD refs/heads/main` shows the exact candidate
as the default `main`. This creates a separate QA branch. The operation reads
the public repository from a fresh Supervisor without any URL rewrite. Store
registration affects only that disposable lab. The job requires the expected
public SHA, exact origin URL, cached commit, app ID and offered version and
prints `PASS: public Store …`; it does not install or build the app. A native
disposable VM can run the same operation without an Actions push:

```bash
bash .github/ci/run-store-supervisor.sh --public-discovery \
  "$CANDIDATE_SHA" "$CANDIDATE_VERSION"
```

Read-only checks, run outside the rewrite environment:

```bash
store=https://github.com/micschr0/govee2mqtt
api=https://api.github.com/repos/micschr0/govee2mqtt
git ls-remote --symref "$store" HEAD refs/heads/main
curl -fsS "$api/branches/main" | jq '{sha:.commit.sha,protected,protection}'
curl -fsS "$api/rules/branches/main" | jq .
curl -fsS "$api/private-vulnerability-reporting" | jq -e '.enabled == true'

for workflow in rust store-integrity security package-verify; do
  curl -fsS "$api/actions/workflows/$workflow.yml/runs?head_sha=$CANDIDATE_SHA&event=push" |
    jq -r '.workflow_runs[] | [.head_sha,.head_branch,.conclusion,.html_url] | @tsv'
done
curl -fsS "$api/actions/runs/$PACKAGE_RUN_ID/jobs" |
  jq -r '.jobs[] | [.head_sha,.name,.conclusion,.html_url] | @tsv'

raw="https://raw.githubusercontent.com/micschr0/govee2mqtt/$PUBLIC_MAIN_SHA"
curl -fsS "$raw/repository.yaml"
curl -fsS "$raw/govee2mqtt_security_local/config.yaml"
curl -fsS "$raw/govee2mqtt_security_local/SOURCE_TAG"
curl -fsS "$raw/govee2mqtt_security_local/SOURCE.json" | jq '{version,content_id}'
git -C "$SOURCE_REPO" ls-tree -r --name-only "$PUBLIC_MAIN_SHA" |
  grep -E '^repository\.yaml$|/config\.(ya?ml|json)$'
```

Inspect the manifest paths printed by the last command for duplicate app
slugs; `ls-tree` alone only lists paths. A signed-in maintainer should also
confirm that **Security → Report a vulnerability** opens, without submitting
a test report.
