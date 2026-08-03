#!/usr/bin/env bash
set -euo pipefail

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
built_library="$project_dir/libfprint-src/build/libfprint/libfprint-2.so.2.0.0"
installed_library=/usr/local/lib/x86_64-linux-gnu/libfprint-2.so.2.0.0
backup_directory=/var/backups/goodix5125-self-driver
safety_dropin_source="$project_dir/systemd/goodix5125-safety.conf"
safety_dropin_directory=/etc/systemd/system/fprintd.service.d
safety_dropin_target="$safety_dropin_directory/zz-goodix5125-safety.conf"
runtime_dropin_directory=/run/systemd/system/fprintd.service.d
runtime_live_test="$runtime_dropin_directory/zzz-goodix5125-live-test.conf"
legacy_runtime_live_test="$runtime_dropin_directory/zz-goodix5125-safety.conf"
psk_directory=/var/lib/libfprint
psk_target="$psk_directory/goodix5125-psk.hex"
legacy_psk=/var/lib/fprint/goodix5125-psk.hex

if [[ ! -f "$built_library" ]]; then
  echo "The built library was not found: $built_library" >&2
  echo "Run ./build_driver.sh first." >&2
  exit 1
fi
if [[ ! -f "$safety_dropin_source" ]]; then
  echo "The fail-closed systemd drop-in was not found: $safety_dropin_source" >&2
  exit 1
fi
if ! grep -aFq "GOODIX5125_EXPERIMENTAL_MATCH" "$built_library"; then
  echo "The build does not contain the fail-closed ChicagoHS matcher; installation aborted." >&2
  exit 1
fi
if ! grep -aFq "ChicagoHS no-finger calibration captured" "$built_library" ||
   ! grep -aFq "match: mutual_good=" "$built_library" ||
   ! grep -aFq "SGF2" "$built_library" ||
   ! grep -aFq "verification fresh-press gate armed" "$built_library" ||
   ! grep -aFq "corr>=0.550" "$built_library" ||
   ! grep -aFq "verify weak evidence template=" "$built_library"; then
  echo "The build does not contain the current matcher or fresh-press gate; installation aborted." >&2
  exit 1
fi

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  exec sudo -- "$0" "$@"
fi

run_id=$(date +%Y%m%d-%H%M%S)
backup_path="$backup_directory/libfprint-2.so.2.0.0.$run_id"
obsolete_print_directory="$backup_directory/obsolete-prints.$run_id"
service_was_active=0
if systemctl is-active --quiet fprintd; then
  service_was_active=1
fi

restore_service() {
  systemctl unmask --runtime fprintd >/dev/null 2>&1 || true
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl reset-failed fprintd >/dev/null 2>&1 || true
  systemctl start fprintd >/dev/null 2>&1 || true
}
trap restore_service EXIT

fprintd_is_stopped() {
  local state
  state=$(systemctl show fprintd -p ActiveState --value 2>/dev/null || true)
  [[ $state == inactive || $state == failed ]]
}

# Prevent an open GUI or another D-Bus client from activating fprintd between
# stopping it and replacing the shared library.  A development driver may be
# stuck in a worker, so bound graceful shutdown and terminate only that daemon
# if it does not exit.
systemctl mask --runtime fprintd
systemctl stop --no-block fprintd
for _ in {1..20}; do
  if fprintd_is_stopped; then
    break
  fi
  sleep 0.25
done
if ! fprintd_is_stopped; then
  echo "fprintd did not stop within 5 seconds; terminating the stuck daemon"
  systemctl kill --kill-who=all --signal=SIGKILL fprintd
  for _ in {1..20}; do
    if fprintd_is_stopped; then
      break
    fi
    sleep 0.1
  done
fi
install -d -m 0700 "$backup_directory"
# Old versions of this installer kept backups next to the live library.
# ldconfig treats lib*.so* backup names as loadable candidates, so migrate
# them before rebuilding its cache.
for stale_backup in "${installed_library}."*; do
  if [[ -e "$stale_backup" ]]; then
    mv -- "$stale_backup" "$backup_directory/"
  fi
done
if [[ -f "$installed_library" ]]; then
  install -m 0755 "$installed_library" "$backup_path"
  echo "Backup: $backup_path"
fi

# Templates made by the earlier packed-byte matcher or without flat-field
# correction are incompatible.  Move (do not delete) only files that lack the
# new GXH4 format
# marker, preserving enough of their path for diagnostics/recovery.
obsolete_prints=0
if [[ -d /var/lib/fprint ]]; then
  while IFS= read -r -d '' print_path; do
    if grep -aFq "GXH4" "$print_path"; then
      continue
    fi
    relative_path=${print_path#/var/lib/fprint/}
    print_backup="$obsolete_print_directory/$relative_path"
    install -d -m 0700 "$(dirname -- "$print_backup")"
    mv -- "$print_path" "$print_backup"
    obsolete_prints=$((obsolete_prints + 1))
  done < <(find /var/lib/fprint -type f -path '*/goodix5125/*/*' -print0)
fi

install -m 0755 "$built_library" "$installed_library"
install -d -m 0700 "$psk_directory"
if [[ -f "$legacy_psk" ]]; then
  if [[ ! -e "$psk_target" ]]; then
    mv -- "$legacy_psk" "$psk_target"
    chmod 0600 "$psk_target"
    echo "Moved the PSK into the protected state directory: $psk_target"
  else
    legacy_psk_backup="$backup_directory/legacy-goodix5125-psk.$run_id.hex"
    mv -- "$legacy_psk" "$legacy_psk_backup"
    chmod 0600 "$legacy_psk_backup"
    echo "Moved the redundant legacy PSK to: $legacy_psk_backup"
  fi
fi
install -d -m 0755 "$safety_dropin_directory"
install -m 0644 "$safety_dropin_source" "$safety_dropin_target"
# A previous live-test override must not survive installation of a different
# binary.  The freshly installed build always starts fail-closed and needs an
# explicit ./enable_live_test.sh afterwards.
rm -f -- "$runtime_live_test" "$legacy_runtime_live_test"
ldconfig
systemctl unmask --runtime fprintd
systemctl daemon-reload
systemctl reset-failed fprintd || true
systemctl start fprintd

effective_environment=$(systemctl show fprintd -p Environment --value)
if [[ " $effective_environment " != *" GOODIX5125_EXPERIMENTAL_MATCH=0 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_AUTO_PROVISION=0 "* ]]; then
  echo "A conflicting systemd override prevented fail-closed mode." >&2
  echo "Disable old Goodix 5125 overrides before continuing." >&2
  exit 1
fi
trap - EXIT

echo "The self-contained Goodix driver is installed."
echo "The PSK is stored at $psk_target (mode 0600)."
echo "The matcher remains disabled (fail-closed) until an attended live test is enabled."
if [[ $obsolete_prints -gt 0 ]]; then
  echo "Moved incompatible legacy templates to: $obsolete_print_directory ($obsolete_prints files)"
fi
echo "Run the GUI separately, without sudo: ./fingerprint_device_gui.py"
if [[ $service_was_active -eq 0 ]]; then
  echo "fprintd was previously stopped; it is running now for testing."
fi
