import unittest

import goodix
import tool


class MessageParserTests(unittest.TestCase):

    def test_message_pack_round_trip(self):
        encoded = goodix.encode_message_pack(b"payload")
        self.assertEqual(goodix.decode_message_pack(encoded)[0], b"payload")

    def test_message_pack_rejects_truncated_header(self):
        with self.assertRaisesRegex(ValueError, "Truncated message-pack header"):
            goodix.decode_message_pack(b"\xa0\x02")

    def test_message_pack_rejects_truncated_payload(self):
        with self.assertRaisesRegex(ValueError, "Truncated message-pack payload"):
            goodix.decode_message_pack(b"\xa0\x04\x00\xa4x")

    def test_message_protocol_round_trip(self):
        encoded = goodix.encode_message_protocol(b"payload", 0xa8)
        self.assertEqual(goodix.decode_message_protocol(encoded)[0], b"payload")

    def test_message_protocol_rejects_truncated_payload(self):
        with self.assertRaisesRegex(ValueError, "Truncated message-protocol"):
            goodix.decode_message_protocol(b"\xa8\x04\x00x")

    def test_ack_rejects_short_input(self):
        with self.assertRaisesRegex(ValueError, "Truncated acknowledgement"):
            goodix.decode_ack(b"\xa8")

    def test_mcu_state_uses_two_byte_counter(self):
        state = bytearray(14)
        state[10:12] = b"\x34\x12"
        self.assertEqual(goodix.decode_mcu_state(bytes(state))[6], 0x1234)


class ImageParserTests(unittest.TestCase):

    def test_packed_group_decodes_to_four_pixels(self):
        self.assertEqual(len(tool.decode_image(bytes(6))), 4)

    def test_truncated_group_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Truncated packed image"):
            tool.decode_image(bytes(5))


if __name__ == "__main__":
    unittest.main()
