"""Non-destructive capability probe for the Goodix 27c6:5125.

This module intentionally has no firmware erase/update or PSK write path.  It
is a first integration step for factory firmware GF_ST411SEC_APP_12508, not a
copy of the superficially similar 51x7 firmware workflow.
"""

import usb

import goodix
import protocol


PRODUCT_ID = 0x5125
EXPECTED_CHIP_ID = bytes.fromhex("a2042500")
KNOWN_FACTORY_FIRMWARE = "GF_ST411SEC_APP_12508"
PSK_READ_FLAGS = 0xbb020003


def _release_usb(device: goodix.Device):
    """Release PyUSB resources without waiting for a physical disconnect."""
    transport = getattr(device, "protocol", None)
    usb_device = getattr(transport, "device", None)
    if usb_device is not None:
        usb.util.dispose_resources(usb_device)


def probe(product: int = PRODUCT_ID):
    """Read device identity and provisioning metadata; never mutate flash."""
    device = goodix.Device(product, protocol.USBProtocol)
    try:
        # These are volatile control commands used by all ST411 USB profiles.
        device.nop()
        device.enable_chip(True)
        device.nop()

        firmware = device.firmware_version()
        chip_id = device.read_sensor_register(0x0000, 4)
        otp = device.read_otp()
        psk_ok, psk_flags, psk_hash = device.preset_psk_read(PSK_READ_FLAGS)

        warnings = []
        if firmware != KNOWN_FACTORY_FIRMWARE:
            warnings.append(
                f"unrecognised firmware {firmware!r}; no compatibility assumed")
        if chip_id != EXPECTED_CHIP_ID:
            warnings.append(
                f"unrecognised chip ID {chip_id.hex()}; no compatibility assumed")
        if not psk_ok:
            warnings.append("the MCU did not return PSK metadata")
        elif psk_flags != PSK_READ_FLAGS:
            warnings.append(f"unexpected PSK flags 0x{psk_flags:08x}")

        return {
            "usb_id": f"27c6:{product:04x}",
            "firmware": firmware,
            "chip_id": chip_id.hex(),
            "otp_length": len(otp),
            "psk_metadata_present": bool(psk_ok),
            "psk_metadata_flags": psk_flags,
            "psk_metadata_length": None if psk_hash is None else len(psk_hash),
            "warnings": warnings,
        }
    finally:
        _release_usb(device)


def main(product: int = PRODUCT_ID):
    print(
        "Goodix 5125 non-destructive probe: no firmware erase/update and no "
        "PSK write commands are implemented."
    )
    report = probe(product)
    for name, value in report.items():
        if name != "warnings":
            print(f"{name}: {value}")
    for warning in report["warnings"]:
        print(f"warning: {warning}")


if __name__ == "__main__":
    main()
