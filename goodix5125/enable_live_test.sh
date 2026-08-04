#!/usr/bin/env bash
set -euo pipefail

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
source_file="$project_dir/systemd/goodix5125-live-test.conf"
runtime_directory=/run/systemd/system/fprintd.service.d
# Use a distinct name that sorts after the persistent safety drop-in.  /etc has
# precedence over /run for equal basenames, so shadowing zz-goodix5125-safety
# would leave the matcher disabled.
runtime_file="$runtime_directory/zzz-goodix5125-live-test.conf"
legacy_runtime_file="$runtime_directory/zz-goodix5125-safety.conf"
installed_library=/usr/local/lib/x86_64-linux-gnu/libfprint-2.so.2.0.0

if [[ ! -f "$source_file" ]]; then
  echo "The live-test configuration was not found: $source_file" >&2
  exit 1
fi
if [[ ! -f "$installed_library" ]] ||
   ! grep -aFq "GOODIX5125_EXPERIMENTAL_MATCH" "$installed_library"; then
  echo "Install the current fail-closed build first." >&2
  exit 1
fi

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  exec sudo -- "$0" "$@"
fi

if [[ ${1:-} != "--accept-device-key-replacement" ]]; then
  echo "WARNING: this mode may replace the sensor TLS key with a Linux-managed key." >&2
  echo "That can disable fingerprint authentication in Windows on the same machine." >&2
  read -r -p "Type REPLACE to continue: " confirmation
  if [[ $confirmation != REPLACE ]]; then
    echo "Live test cancelled; fail-closed mode remains active." >&2
    exit 1
  fi
fi

install -d -m 0755 "$runtime_directory"
if [[ -f "$legacy_runtime_file" ]]; then
  rm -- "$legacy_runtime_file"
fi
install -m 0644 "$source_file" "$runtime_file"
systemctl daemon-reload
systemctl restart fprintd

effective_environment=$(systemctl show fprintd -p Environment --value)
if [[ " $effective_environment " != *" GOODIX5125_EXPERIMENTAL_MATCH=1 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_AUTO_PROVISION=1 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_MATCH_THRESHOLD=10 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_ALLOW_LOW_THRESHOLD=1 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_ENROLL_PAUSE_MS=3000 "* ]] ||
   [[ " $effective_environment " != *" GOODIX5125_VERIFY_ATTEMPTS=3 "* ]] ||
   [[ " $effective_environment " != *" SIGFM_INVERT=0 "* ]]; then
  echo "systemd did not enable the live matcher; restoring fail-closed mode." >&2
  rm -- "$runtime_file"
  systemctl daemon-reload
  systemctl restart fprintd
  exit 1
fi

echo "The attended matcher test is enabled until reboot or manual disable."
echo "Verified: GOODIX5125_EXPERIMENTAL_MATCH=1"
echo "Verified: GOODIX5125_AUTO_PROVISION=1 (device-key changes are allowed during this attended test)"
echo "WARNING: unsafe attended-test threshold=10 is enabled."
echo "Verified: GOODIX5125_ALLOW_LOW_THRESHOLD=1 and ChicagoHS polarity is not inverted."
echo "Enrollment waits 3 seconds between placement prompts."
echo "Verification may capture up to 3 frames without lowering the per-frame threshold."
echo "Do not enable PAM or login integration before completing all negative controls."
echo "Disable with: ./disable_live_test.sh"
