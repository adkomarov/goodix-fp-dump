# Experimental Goodix 27c6:5125 driver

This directory contains the reproducible source patch, build and installation
helpers, and an English GTK interface for the experimental Goodix `27c6:5125`
libfprint driver.

The driver was developed and attended-tested on Ubuntu 22.04 x86_64 with
factory firmware `GF_ST411SEC_APP_12508`. It is not a completed security audit
and is not enabled for PAM, sudo, or display-manager login by these scripts.

## Important provisioning warning

The factory sensor uses a device-specific TLS key that Linux normally does not
know. During the explicitly enabled live-test phase, the driver may replace it
with a randomly generated Linux-managed key and save that key at
`/var/lib/libfprint/goodix5125-psk.hex` with mode `0600`.

Replacing the key can make fingerprint authentication stop working in Windows.
Do not continue on a dual-boot system unless you accept that consequence. Never
publish or copy the generated PSK, files from `/var/lib/fprint`, or raw
fingerprint captures.

The installer initially forces both provisioning and fingerprint matching off.
They are enabled only by `enable_live_test.sh`, which installs a runtime-only
systemd override that disappears after reboot.

## 1. Confirm the USB ID

```bash
lsusb -d 27c6:5125
```

Stop if the command does not show `27c6:5125`. This code must not be used for a
different Goodix model.

## 2. Install build and GUI dependencies

Ubuntu 22.04:

```bash
sudo apt update
sudo apt install \
  build-essential git meson ninja-build pkg-config \
  libglib2.0-dev libgusb-dev libusb-1.0-0-dev libnss3-dev \
  libgudev-1.0-dev libopencv-dev libssl-dev \
  fprintd python3-gi gir1.2-gtk-3.0
```

## 3. Build the patched libfprint

From this directory:

```bash
./build_driver.sh
```

The script clones the exact tested `rootd/libfprint` base commit, applies
`patches/libfprint-goodix5125.patch`, and builds only the `goodix5125` driver.

## 4. Install in fail-closed mode

```bash
./install_driver.sh
```

The script backs up an existing `/usr/local` libfprint library under
`/var/backups/goodix5125-self-driver`, installs the new build, and starts
fprintd with matching and automatic PSK provisioning disabled.

## 5. Enable an attended test

Read the provisioning warning above before running:

```bash
./enable_live_test.sh
./fingerprint_device_gui.py
```

This attended-test configuration deliberately lowers the match threshold from
20 to 10 and sets `GOODIX5125_ALLOW_LOW_THRESHOLD=1`. A score that previously
needed stronger or repeated evidence may therefore match immediately. Treat
this as an accuracy experiment, not as a safe authentication default.

Run the GUI as the desktop user, never with `sudo`. Enrollment shows each blue
placement instruction for three seconds. Keep the sensor clear while it is
yellow, remove the finger when prompted, and wait for the next blue instruction.

Before trusting a genuine match, run all of these controls in the same session:

1. Start verification with no finger and confirm that it never succeeds.
2. Try a different finger and confirm that verification fails.
3. Try a different side of a neighboring finger and confirm that it fails.
4. Verify the enrolled finger several times from its enrolled positions.

Disable the matcher immediately if any negative control succeeds:

```bash
./disable_live_test.sh
```

The live-test override is also removed by rebooting. The installed library then
remains fail-closed: it can communicate with the sensor, but will not report an
experimental fingerprint match.

## Non-destructive protocol probe

The repository-level `run_5125.py` is a separate read-only capability probe. It
does not erase or update firmware, write a PSK, or capture a fingerprint:

```bash
sudo systemctl stop fprintd
sudo ../run_5125.py
sudo systemctl start fprintd
```

Do not adapt the 5117 firmware-flashing path for this sensor. Similar chip IDs
do not make the factory firmware or secure-storage layout interchangeable.
