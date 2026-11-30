#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."

prepared=false
if [[ ${1:-} == --prepared ]]; then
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
cleanup() {
  local status=$?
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
echo "Starting the HAOS guest with $accel, no NIC and no forwarded ports."
"${qemu[@]}" -machine q35 -accel "$accel" -cpu "$cpu" -smp 2 -m 3072 \
  -nodefaults -display none -nic none -serial "file:$scratch/console.log" \
  -drive "if=pflash,format=raw,readonly=on,file=$ovmf/OVMF_CODE_4M.fd" \
  -drive "if=pflash,format=raw,file=$scratch/vars.fd" \
  -drive "if=virtio,format=qcow2,file=$scratch/haos.qcow2" \
  -device virtio-serial-pci \
  -chardev "socket,id=ga,path=$scratch/ga.sock,server=on,wait=off" \
  -device virtserialport,chardev=ga,name=org.qemu.guest_agent.0 &
pid=$!
if $prepared; then
  timeout 15m python3 .github/ci/check-haos-app-reboot.py "$scratch/ga.sock" "$3" "$4" "$5"
else
  timeout "$((boot_timeout * 2 + 60))" \
    python3 .github/ci/probe_haos_reboot.py "$scratch/ga.sock" "$boot_timeout"
fi
