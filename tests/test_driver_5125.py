import unittest
from unittest import mock

import driver_5125


class FakeDevice:

    def __init__(self, product, transport):
        self.product = product
        self.transport = transport
        self.protocol = object()
        self.calls = []

    def nop(self):
        self.calls.append("nop")

    def enable_chip(self, enabled):
        self.calls.append(("enable_chip", enabled))

    def firmware_version(self):
        self.calls.append("firmware_version")
        return driver_5125.KNOWN_FACTORY_FIRMWARE

    def read_sensor_register(self, address, length):
        self.calls.append(("read_sensor_register", address, length))
        return driver_5125.EXPECTED_CHIP_ID

    def read_otp(self):
        self.calls.append("read_otp")
        return bytes(64)

    def preset_psk_read(self, flags):
        self.calls.append(("preset_psk_read", flags))
        return True, flags, bytes(32)


class ProbeTests(unittest.TestCase):

    def test_probe_has_only_non_persistent_operations(self):
        created = []

        def factory(product, transport):
            device = FakeDevice(product, transport)
            created.append(device)
            return device

        with mock.patch.object(driver_5125.goodix, "Device", side_effect=factory):
            report = driver_5125.probe()

        self.assertEqual(report["usb_id"], "27c6:5125")
        self.assertEqual(report["warnings"], [])
        self.assertNotIn("psk_metadata_fingerprint_sha256", report)
        self.assertEqual(
            created[0].calls,
            [
                "nop",
                ("enable_chip", True),
                "nop",
                "firmware_version",
                ("read_sensor_register", 0, 4),
                "read_otp",
                ("preset_psk_read", driver_5125.PSK_READ_FLAGS),
            ],
        )


if __name__ == "__main__":
    unittest.main()
