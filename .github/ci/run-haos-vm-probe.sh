#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."

prepared=false
provision=false
if [[ ${1:-} == --provision ]]; then
  provision=true
  shift
  test "$#" -eq 7 || {
    echo "Usage: $0 --provision OVA_XZ kvm CANDIDATE_SHA VERSION ARCHIVED_APP BUNDLE SUPERVISOR_BACKUP" >&2
    exit 2
  }
elif [[ ${1:-} == --prepared ]]; then
  prepared=true
  shift
  test "$#" -eq 5 || {
    echo "Usage: $0 --prepared HAOS_QCOW2 kvm|tcg CANDIDATE_SHA VERSION ARCHIVED_APP" >&2
    exit 2
  }
fi
disk=${1:?HAOS 18.4 OVA archive or prepared qcow2 required}
accel=${2:-kvm}
ovmf=${QA_OVMF_DIR:-/usr/share/OVMF}
case "$accel" in
  kvm) cpu=host; boot_timeout=180 ;;
  tcg) cpu=max; boot_timeout=300 ;;
  *) echo 'Expected kvm or tcg.' >&2; exit 2 ;;
esac
qemu=(qemu-system-x86_64)
if [[ $accel == kvm && ( ! -r /dev/kvm || ! -w /dev/kvm ) ]]; then
  # Use only the device's existing group in this process; leave its mode unchanged.
  group=$(stat -c '%g' /dev/kvm)
  qemu=(sudo -n setpriv --reuid "$(id -u)" --regid "$(id -g)" --groups "$group" "${qemu[@]}")
fi

scratch=$(mktemp -d)
pid=
unit=
cleanup() {
  local status=$?
  if [[ -n $unit ]]; then
    timeout 15 sudo -n systemctl stop "$unit" 2>/dev/null || true
  fi
  if [[ -n $pid ]]; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  if (( status != 0 )) && [[ -f $scratch/console.log ]]; then
    tail -n 40 "$scratch/console.log"
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if $prepared; then
  if ! qemu-img info --output=json -f qcow2 "$disk" |
    jq -e '(.format == "qcow2") and (has("backing-filename") | not) and
      (.["format-specific"].data | has("data-file") | not)' >/dev/null; then
    echo 'Expected a standalone prepared qcow2 without a backing or external data file.' >&2
    exit 2
  fi
  cp --reflink=auto --sparse=always -- "$disk" "$scratch/haos.qcow2"
else
  printf '%s  %s\n' 756ec485b1b153099ca53e88a5eebd63a801d56b791afe5c6d63ef94a35dc02d "$disk" |
    sha256sum --strict -c
  xz -dc -- "$disk" > "$scratch/haos.qcow2"
fi
cp -- "$ovmf/OVMF_VARS_4M.fd" "$scratch/vars.fd"
"${qemu[@]}" --version | head -n 1
vm=(-machine q35 -accel "$accel" -cpu "$cpu" -smp 2 -m 4096
  -nodefaults -display none -serial "file:$scratch/console.log"
  -drive "if=pflash,format=raw,readonly=on,file=$ovmf/OVMF_CODE_4M.fd"
  -drive "if=pflash,format=raw,file=$scratch/vars.fd"
  -drive "if=virtio,format=qcow2,file=$scratch/haos.qcow2"
  -device virtio-serial-pci
  -chardev "socket,id=ga,path=$scratch/ga.sock,server=on,wait=off"
  -device "virtserialport,chardev=ga,name=org.qemu.guest_agent.0")

image_check=()
if $provision; then
  test "$accel" = kvm
  image_id=$(<"$7.image-id")
  test "$(( $(stat -c '%s' "$7") % 512 ))" -eq 0
  backup_sha=$(sha256sum "$7" | cut -d ' ' -f1)
  printf 'Read-only Supervisor backup SHA-256: %s\n' "$backup_sha"
  image_check=(--image-id "$image_id")
  public_ips=$(curl -fsS --max-time 20 https://api.github.com/meta |
    python3 .github/ci/haos-public-ips.py .github/ci/haos-public-dependencies.txt)
  printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\noptions timeout:2 attempts:2\n' > "$scratch/resolv.conf"
  unit="govee-qa-haos-$$"
  echo 'Provisioning on QEMU user-mode networking with a dependency IP allowlist, no inbound forwards.'
  python3 -c 'import errno,socket; s=socket.socket(); s.settimeout(2); assert s.connect_ex(("127.0.0.1", 9)) == errno.ECONNREFUSED'
  sudo -n systemd-run --unit "$unit" --wait --pipe --collect --quiet \
    --uid "$(id -u)" --gid "$(id -g)" -p "SupplementaryGroups=$(stat -c '%g' /dev/kvm)" \
    -p IPAddressDeny=any -p "IPAddressAllow=1.1.1.1 8.8.8.8 $public_ips" \
    -p "BindReadOnlyPaths=$scratch/resolv.conf:$(readlink -f /etc/resolv.conf)" \
    -p NoNewPrivileges=yes -p Type=exec \
    /bin/bash -ec '
      python3 -c "import errno,socket; s=socket.socket(); s.settimeout(2); assert s.connect_ex((\"127.0.0.1\", 9)) in (errno.EPERM, errno.EACCES, errno.EAGAIN, errno.ETIMEDOUT), \"egress filter not enforced\""
      echo "Egress guard denies host loopback."
      exec qemu-system-x86_64 "$@"
    ' bash "${vm[@]}" -netdev user,id=qa-egress,ipv6=off \
      -drive "if=none,id=qa-backup,format=raw,readonly=on,file=$7" \
      -device "virtio-blk-pci,drive=qa-backup,serial=govee-qa-backup" \
      -device virtio-net-pci,netdev=qa-egress,romfile= &
  pid=$!
  timeout --kill-after=20s 37m python3 .github/ci/provision-haos-qa.py \
    "$scratch/ga.sock" "$6" "$3" "$4" "$backup_sha" "$image_id"
  timeout 480 bash -c 'while kill -0 "$1" 2>/dev/null; do sleep 2; done' bash "$pid"
  wait "$pid"
  pid=
  unit=
  rm -f -- "$scratch/ga.sock"
fi

echo "Starting the HAOS guest with $accel, no NIC and no forwarded ports."
"${qemu[@]}" "${vm[@]}" -nic none &
pid=$!
if $prepared || $provision; then
  timeout 15m python3 .github/ci/check-haos-app-reboot.py \
    "$scratch/ga.sock" "$3" "$4" "$5" "${image_check[@]}"
else
  timeout "$((boot_timeout * 2 + 60))" \
    python3 .github/ci/probe_haos_reboot.py "$scratch/ga.sock" "$boot_timeout"
fi
