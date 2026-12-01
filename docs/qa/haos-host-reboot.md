# Verify a real HAOS host reboot

The [Same-ID sidecar](h60c1-supervisor-prepublication.md) proves upgrade,
restore and preservation of the boot setting. Run it and the exact-candidate
repository checks independently of this host reboot test.

## Run the exact-candidate job

Pin the reviewed candidate in `.github/ci/h60c1-supervisor-candidate.json`.
From the resulting harness commit use the launch commands below with
`branch="stable/qa-h60c1-supervisor/reboot-$CANDIDATE_SHA-$sha"`. The
workflow checks both SHAs, reads the candidate from `stable/h60c1-palettes`,
and transfers the verified Git bundle to HAOS through its private guest agent.
Supervisor builds and verifies the source app on the disposable runner under
the regular Store ID, then exports an app-only backup with that image.
The HAOS guest reads the backup from a read-only virtual disk, checks its
SHA-256 and restores the app through Supervisor. The installed image ID must
match the verified runner image. The guest uses no forwarded ports or LAN
bridge. Its temporary user-mode network permits only the reviewed public
dependency addresses, the published GitHub Packages and Git IPv4 endpoints,
and public DNS. The runner checks that QEMU cannot connect to host loopback.
After provisioning, the guest powers off cleanly and the same disk boots
without a virtual NIC. The verifier then requests and observes a second
kernel boot. It compares the app options, both markers and source identity
and checks the Supervisor's autostart, MQTT reconnect and fresh Core state.
The runner discards the synthetic data with the disposable disk.

## Prove the hosted platform first

The [GitHub runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
documents Linux hardware acceleration for Android workloads. The
`ubuntu-24.04` job below checks actual `/dev/kvm` and `KVM_CREATE_VM` before
installing any tools. It boots the official
[HAOS 18.4 x86-64 OVA](https://github.com/home-assistant/operating-system/releases/tag/18.4)
for [KVM](https://www.home-assistant.io/installation/linux/#create-and-configure-the-virtual-machine).
The OVA is pinned to the SHA-256 published in its release asset metadata.
QEMU and OVMF are pinned to signed Ubuntu 24.04 archive packages.

The guest has **no NIC, forwarded port, host mount, or device passthrough**.
It uses the [HAOS guest agent](https://github.com/home-assistant/operating-system/blob/18.4/buildroot-external/package/qemu-guest-agent/qemu-guest.service)
over a private Unix socket. It reboots the guest OS, compares Linux boot IDs
and checks that the same machine and a marker on `/mnt/data` survive. A pass
is a platform result. The offline fresh OVA cannot bootstrap the online
Supervisor stack or build the candidate.

From the reviewed harness commit, use the same credentials as the sidecar:
permission to create a branch containing a workflow and Actions read access.
The job itself needs only repository read access.

```bash
set -euo pipefail
export GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0
repo=micschr0/govee2mqtt
store=https://github.com/$repo
sha=$(git rev-parse HEAD)
branch="stable/qa-h60c1-supervisor/kvm-$sha"
ref="refs/heads/$branch"
expected="$sha"$'\t'"$ref"
existing=$(git ls-remote --heads "$store" "$ref")
if [[ -z $existing ]]; then
  git -c push.followTags=false push "$store" "$sha:$ref"
else
  test "$existing" = "$expected"
fi
test "$(git ls-remote --exit-code --heads "$store" "$ref")" = "$expected"

for attempt in {1..30}; do
  run_id=$(gh api --method GET "repos/$repo/actions/runs" \
    -f event=push -f branch="$branch" -f head_sha="$sha" \
    --jq '[.workflow_runs[] | select(.path == ".github/workflows/supervisor-haos-reboot-probe.yml")][0].id // empty')
  [[ -z $run_id ]] || break
  sleep 5
done
test -n "$run_id"
status=0
timeout 20m gh run watch --repo "$repo" "$run_id" --interval 10 --exit-status || status=$?
gh run view --repo "$repo" "$run_id" --json headSha,headBranch,conclusion,url,jobs
gh run view --repo "$repo" "$run_id" --log
test "$status" -eq 0
```

If KVM fails, retain the stage and error from that job. Bounded TCG may be used
for this platform probe with an existing QEMU/OVMF installation and the same
verified archive:

```bash
timeout --kill-after=30s 13m \
  bash .github/ci/run-haos-vm-probe.sh /absolute/path/haos_ova-18.4.qcow2.xz tcg
```

A TCG platform pass does not establish that compiling the app or starting Core
under TCG will fit the runner budget.

## Prove exact-candidate autostart on a prepared guest

This check needs an HAOS VM with a persistent writable disk, the existing
`org.qemu.guest_agent.0` socket, and the exact candidate installed as
`5f8616cb_govee2mqtt_security_local`. Use a disposable lab network with no route
to production or devices for initial HAOS bootstrap and installation. The
[HAOS startup script](https://github.com/home-assistant/operating-system/blob/18.4/buildroot-external/rootfs-overlay/usr/sbin/haos-supervisor)
fetches the HA version catalog and Supervisor image when its local image is
absent. The source-built package also needs its Docker, Debian and Cargo
dependencies during installation. A ready guest already containing this state
is an alternative to granting those public dependency routes.

Prepare the guest using the [Same-ID private mirror procedure](stable-supervisor-upgrade.md#serve-both-exact-trees-without-changing-the-app-id).
Reuse the exact candidate archive, synthetic options, both markers and
[Core/MQTT fixture](../../.github/ci/store-core-probe.py) from the sidecar
(`setup` and `lamp` modes). The installed copy of the probe in Core must be
`/config/qa_core_probe.py`, and the synthetic user's refresh token must be a
private JSON string in `/mnt/data/govee-qa-refresh.json` on the guest. Keep
Mosquitto and Core set to boot automatically. Record the original app boot
setting, then enable **Start on boot**. The verifier starts the lamp fixture
for both observations; leave the fixture stopped when invoking it. Make or
retain a backup or VM snapshot if this guest will be reused.

Shut down the prepared VM cleanly. The launcher can start a disposable copy
of its standalone qcow2 and discard only that copy after the check. Install
`qemu-utils=1:8.2.2+ds-0ubuntu1.18` from the signed Ubuntu 24.04 archive in
addition to the platform probe's QEMU and OVMF packages for this mode.

```bash
git rev-parse HEAD
timeout --kill-after=30s 20m bash .github/ci/run-haos-vm-probe.sh \
  --prepared "$PREPARED_HAOS_DISK" kvm \
  "$CANDIDATE_SHA" "$CANDIDATE_VERSION" "$CANDIDATE_ARCHIVED_APP"
```

For an already-running prepared guest, first disconnect its network link.
Guest loopback still serves the synthetic broker and lamp. The verifier
rejects an active guest NIC or IPv4/IPv6 default route. It needs no forwarded
ports or operator credentials.

```bash
umask 077
git rev-parse HEAD
timeout --kill-after=30s 15m python3 .github/ci/check-haos-app-reboot.py \
  "$GUEST_AGENT_SOCKET" "$CANDIDATE_SHA" "$CANDIDATE_VERSION" \
  "$CANDIDATE_ARCHIVED_APP"
```

`CANDIDATE_ARCHIVED_APP` is the package from `git archive` at the candidate
SHA; `prepare-store-mirror.sh` also produces it at `after-package/`.
The verifier checks the installed source SHA, image, package metadata,
options, both markers and Core entity IDs before reboot and after reboot.
It requires Supervisor's services-phase start record and a fresh broker
connection from the new app process. Only then does it start the synthetic
lamp at 100%; Core must report the new value under the same entity IDs.
It never starts the app manually. Restore the original **Start on boot**
setting, restore the guest snapshot if needed, or discard the disposable
guest and its disk.

The offline platform probe does not supply a provisioned Supervisor,
Core, broker, or candidate. Keep the candidate reboot gate pending until
this second operation passes on that prepared guest.
