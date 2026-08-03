#!/usr/bin/env bash
set -euo pipefail

runtime_file=/run/systemd/system/fprintd.service.d/zzz-goodix5125-live-test.conf
legacy_runtime_file=/run/systemd/system/fprintd.service.d/zz-goodix5125-safety.conf

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  exec sudo -- "$0" "$@"
fi

if [[ -f "$runtime_file" ]]; then
  rm -- "$runtime_file"
fi
if [[ -f "$legacy_runtime_file" ]]; then
  rm -- "$legacy_runtime_file"
fi
systemctl daemon-reload
systemctl restart fprintd

echo "The attended matcher test is disabled; fail-closed mode is restored."
