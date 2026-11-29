#!/bin/sh
set -eu

printf '%s\n' \
  'Synthetic device: Hall lamp (H60C1), ID 00:00:00:00:00:00:00:01' \
  'Synthetic device: Desk lamp (H60C1), ID 00:00:00:00:00:00:00:02' \
  'Test fixture only. No network or light control.'

sleep 86400 &
trap 'kill "$!" 2>/dev/null || true; exit 0' TERM INT
wait "$!"
