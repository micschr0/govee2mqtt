#!/usr/bin/env bash
set -euo pipefail

# Load the actual helpers without starting Docker or fetching anything.
# shellcheck disable=SC1090,SC1091
source <(sed '/^for tool in /,$d' "$(dirname "$0")/run.sh") --approved-disposable
copy_view="$scratch/copy"
live_view="$scratch/live"
trace="$scratch/trace"
input="$scratch/launcher"
printf 'exit 0\n' >"$input"

export copy_view live_view trace
mkdir "$scratch/bin"
export PATH="$scratch/bin:$PATH"
cat >"$scratch/bin/docker" <<'STUB'
#!/usr/bin/env bash
set -eu
case "$*" in
  '--context default cp '*) cp "$4" "$copy_view" ;;
  '--context default exec -i synthetic tee /tmp/qa_supervisor_run') tee "$live_view" ;;
  '--context default exec synthetic test -s /tmp/qa_supervisor_run') echo nonempty >>"$trace"; test -s "$live_view" ;;
  '--context default exec synthetic bash -n /tmp/qa_supervisor_run') echo syntax >>"$trace"; bash -n "$live_view" ;;
  *) exit 99 ;;
esac
STUB
chmod u+x "$scratch/bin/docker"
lab=synthetic

# The old host syntax check and copy could both succeed with no live file.
bash -n "$input"
d cp "$input" "$lab:/tmp/qa_supervisor_run"
test -s "$copy_view"
test ! -e "$live_view"

stage_launcher "$input"
cmp "$input" "$live_view"
test "$(cat "$trace")" = $'nonempty\nsyntax'
: >"$input"
if stage_launcher "$input"; then exit 1; fi
printf 'if\n' >"$input"
if stage_launcher "$input" 2>/dev/null; then exit 1; fi
echo 'PASS: launcher must exist and parse in the live tmpfs view'

# Keep the outer EXIT trap confined to scratch.
lab=

check_cleanup() (
  local primary=$1 stub_removal=$2
  # Override only the external commands; run the original cleanup exit trap.
  # shellcheck disable=SC2329
  timeout() { printf 'synthetic-private-docker-error\n' >&2; return "$stub_removal"; }
  scratch=$(mktemp -d "$scratch/cleanup.XXXXXX")
  lab=synthetic
  trap cleanup EXIT
  exit "$primary"
)

result=0
output=$(check_cleanup 4 124 2>&1) || result=$?
test "$result" = 4
test "$output" = 'cleanup=timeout operation=remove-owned-lab'
result=0
output=$(check_cleanup 0 42 2>&1) || result=$?
test "$result" = 42
test "$output" = 'cleanup=failed operation=remove-owned-lab exit=42'
echo 'PASS: cleanup distinguishes timeout and failure without replacing a primary failure'

(
  network_id=$(printf '%064d' 0)
  # These functions are called by the sourced diagnostics.
  # shellcheck disable=SC2329
  lab_exec() {
    case $2 in
      bash) printf 'exited:127' ;;
      curl)
        test "${*: -1}" = http://172.30.32.2/supervisor/ping || return 1
        printf '200'
        ;;
      *) return 99 ;;
    esac
  }
  # shellcheck disable=SC2329
  inner() {
    case "$3" in
      inspect)
        case "${*: -1}" in
          hassio_cli) printf 'synthetic-private-inspect-error' ;;
          hassio_supervisor)
            if [[ $5 == *NetworkID* ]]; then
              printf '%s %s' "$network_id" "$test_ip"
            else
              printf 'running true 0'
            fi ;;
          hassio) printf '%s' "$network_id" ;;
          *) return 99 ;;
        esac ;;
      *) return 99 ;;
    esac
  }
  test_ip=172.30.32.2
  output=$(boot_diagnostics 2>&1)
  test "$output" = $'boot_launcher=exited:127\nboot_container=hassio_supervisor state=running true 0\nboot_container=hassio_cli state=unavailable\nboot_api_ping_http=200'
  test_ip=192.0.2.1
  output=$(boot_diagnostics 2>&1)
  test "${output##*$'\n'}" = boot_api_ping_http=unavailable
)
echo 'PASS: boot diagnostics emit only fixed states, exit codes and a scoped HTTP status'

# The broker pins are declared by the sourced run.sh.
# shellcheck disable=SC2154
(
  index=sha256:f126117ec9499f6b872f746255d68a7b44398ac1181dae47cc5ef39d2ffefcc1
  # shellcheck disable=SC2329
  inner() {
    case "$*" in
      "8 image inspect --format {{.Id}} $broker") printf '%s\n' "$index" ;;
      "8 image inspect --format {{.Id}} $broker@$broker_digest") printf '%s\n' "$broker_digest" ;;
      "8 image inspect --platform linux/amd64 --format {{json .Os}} {{json .Architecture}} {{json .Descriptor}} $broker")
        printf '%s\n' "$installed" ;;
      "8 container inspect --format {{json .State.Running}} {{json .ImageManifestDescriptor}} $broker_app")
        printf '%s\n' "$running" ;;
      *) return 99 ;;
    esac
  }
  # The old ID comparison rejected the same image when the tag resolved to the index.
  pinned_id=$(inner 8 image inspect --format '{{.Id}}' "$broker@$broker_digest")
  test "$pinned_id" = "$broker_digest"
  test "$(inner 8 image inspect --format '{{.Id}}' "$broker")" != "$pinned_id"
  installed="\"linux\" \"amd64\" {\"digest\":\"$broker_digest\"}"
  test "$(broker_installed_manifest)" = "broker_installed_manifest=$broker_digest platform=linux/amd64"
  for installed in "\"linux\" \"amd64\" {\"digest\":\"$index\"}" '"linux" "amd64" null' \
    "\"linux\" \"arm64\" {\"digest\":\"$broker_digest\"}"; do
    result=0
    output=$(broker_installed_manifest 2>&1) || result=$?
    test "$result" = 1
    test "$output" = 'FAIL stage=broker-installed-manifest'
  done

  descriptor="{\"digest\":\"$broker_digest\",\"platform\":{\"os\":\"linux\",\"architecture\":\"amd64\"}}"
  running="true $descriptor"
  test "$(broker_running_manifest)" = "broker_running_manifest=$broker_digest platform=linux/amd64"
  for running in "true ${descriptor/"$broker_digest"/"$index"}" 'true null' \
    "true ${descriptor/amd64/arm64}" "true ${descriptor/linux/windows}" "false $descriptor"; do
    result=0
    output=$(broker_running_manifest 2>&1) || result=$?
    test "$result" = 1
    test "$output" = 'FAIL stage=broker-running-manifest'
  done
)
echo 'PASS: broker checks the selected manifest, platform and running state'

# The store pin is declared by the sourced run.sh.
# shellcheck disable=SC2154
(
  # shellcheck disable=SC2329
  inner() {
    test "$*" = '10 exec hassio_supervisor git -C /data/apps/core rev-parse HEAD' || return 99
    printf '%s\n' "$apps_sha"
    printf 'synthetic-private-git-error\n' >&2
    return "$git_status"
  }
  git_status=42
  result=0
  output=$(check_store_revision 2>&1) || result=$?
  test "$result" = 1
  test "$output" = 'FAIL stage=store-revision'
  git_status=0
  output=$(check_store_revision 2>&1)
  test -z "$output"
)
echo 'PASS: store revision requires both command success and the pinned SHA'
