# SPDX-License-Identifier: MIT
import struct
import unittest

import vader3_steam as v

# A report captured from a Vader 3 Pro in D-Input mode, lying still on a desk.
AT_REST = bytes.fromhex(
    "04fe6600000000000000" "00ecfff8ff08107e0081" "0087840000000000" "00fdff00"
)


def patched(**offsets: int) -> bytes:
    data = bytearray(AT_REST)
    for key, value in offsets.items():
        data[int(key[1:])] = value
    return bytes(data)


def deck_bit(report: bytes, target) -> bool:
    byte, mask = target
    return bool(report[byte] & mask)


class ParseVader(unittest.TestCase):
    def test_at_rest(self):
        s = v.parse_vader(AT_REST)
        self.assertEqual([n for n in v.BUTTON_MAP if getattr(s, n)], [])
        self.assertEqual((s.gyro_pitch, s.gyro_yaw, s.gyro_roll), (0, 0, -3))
        self.assertEqual(s.accel_15, 4104)  # about 1 g lying flat
        self.assertEqual((s.lt, s.rt), (0, 0))

    def test_rejects_other_reports(self):
        self.assertIsNone(v.parse_vader(patched(b0=0x05)))
        self.assertIsNone(v.parse_vader(patched(b1=0x00)))
        self.assertIsNone(v.parse_vader(AT_REST[:30]))
        self.assertIsNone(v.parse_vader(bytes.fromhex("7e8187840f00000000")))

    def test_buttons(self):
        cases = {
            (9, 0x10): "a", (9, 0x20): "b", (9, 0x80): "x", (10, 0x01): "y",
            (10, 0x04): "lb", (10, 0x08): "rb", (10, 0x40): "l3", (10, 0x80): "r3",
            (9, 0x40): "select", (10, 0x02): "start", (8, 0x08): "home",
            (9, 0x01): "up", (9, 0x02): "right", (9, 0x04): "down", (9, 0x08): "left",
            (7, 0x01): "c", (7, 0x02): "z",
            (7, 0x04): "m1", (7, 0x08): "m2", (7, 0x10): "m3", (7, 0x20): "m4",
        }
        for (byte, mask), name in cases.items():
            s = v.parse_vader(patched(**{f"b{byte}": mask}))
            pressed = [n for n in v.BUTTON_MAP if getattr(s, n)]
            self.assertEqual(pressed, [name], f"byte {byte} mask {mask:#x}")

    def test_sticks(self):
        self.assertEqual(v._stick(0x7F), 0)
        self.assertEqual(v._stick(0x00), -32768)
        self.assertEqual(v._stick(0xFF), 32767)
        s = v.parse_vader(patched(b17=0xFF, b19=0x00, b21=0x00, b22=0xFF))
        self.assertEqual((s.lx, s.ly, s.rx, s.ry), (32767, -32768, -32768, 32767))

    def test_motion_offsets(self):
        s = v.parse_vader(patched(b18=0x34, b19=0x7F, b20=0x01, b26=0x9C, b27=0xFF, b29=0x10, b30=0x27))
        self.assertEqual(s.gyro_yaw, 0x0134)
        self.assertEqual(s.gyro_pitch, -100)
        self.assertEqual(s.gyro_roll, 10000)
        self.assertEqual(s.ly, 0)  # byte 19 sits between the yaw bytes


class DeckReport(unittest.TestCase):
    def report(self, **fields) -> bytes:
        return v.build_deck_report(v.PadState(**fields), seq=7)

    def test_header(self):
        r = self.report()
        self.assertEqual(len(r), 64)
        self.assertEqual(r[:4], bytes([0x01, 0x00, 0x09, 0x40]))
        self.assertEqual(struct.unpack_from("<I", r, 4)[0], 7)

    def test_requested_mapping(self):
        self.assertTrue(deck_bit(self.report(c=True), v.DECK_LEFT_PAD_CLICK))
        self.assertTrue(deck_bit(self.report(c=True), v.DECK_LEFT_PAD_TOUCH))
        self.assertTrue(deck_bit(self.report(z=True), v.DECK_RIGHT_PAD_CLICK))
        self.assertTrue(deck_bit(self.report(z=True), v.DECK_RIGHT_PAD_TOUCH))
        self.assertTrue(deck_bit(self.report(m1=True), v.DECK_R4))
        self.assertTrue(deck_bit(self.report(m2=True), v.DECK_L4))
        self.assertTrue(deck_bit(self.report(m3=True), v.DECK_R5))
        self.assertTrue(deck_bit(self.report(m4=True), v.DECK_L5))
        self.assertTrue(deck_bit(self.report(home=True), v.DECK_STEAM))

    def test_deck_masks_match_sdl(self):
        # SDL's STEAMDECK_LBUTTON_* / HBUTTON_* values, as little-endian u32s.
        sdl = {
            "A": (0, 0x00000080), "L5": (0, 0x00008000), "R5": (0, 0x00010000),
            "LEFT_PAD": (0, 0x00020000), "RIGHT_PAD": (0, 0x00040000),
            "L3": (0, 0x00400000), "R3": (0, 0x04000000),
            "L4": (1, 0x00000200), "R4": (1, 0x00000400),
        }
        ours = {
            "A": v.DECK_A, "L5": v.DECK_L5, "R5": v.DECK_R5,
            "LEFT_PAD": v.DECK_LEFT_PAD_CLICK, "RIGHT_PAD": v.DECK_RIGHT_PAD_CLICK,
            "L3": v.DECK_L3, "R3": v.DECK_R3, "L4": v.DECK_L4, "R4": v.DECK_R4,
        }
        for name, (word, mask) in sdl.items():
            byte, bit = ours[name]
            r = bytearray(64)
            r[byte] |= bit
            self.assertEqual(struct.unpack_from("<I", r, 8 + 4 * word)[0], mask, name)

    def test_only_mapped_bits(self):
        r = self.report()
        self.assertEqual(r[8:16], bytes(8))

    def test_triggers(self):
        r = self.report(lt=255, rt=0x80)
        self.assertEqual(struct.unpack_from("<HH", r, 44), (32767, 0x80 * 32767 // 255))
        self.assertTrue(deck_bit(r, v.DECK_L2))
        self.assertFalse(deck_bit(r, v.DECK_R2))

    def test_stick_y_is_flipped(self):
        r = self.report(lx=1000, ly=2000, rx=-3000, ry=-4000)
        self.assertEqual(struct.unpack_from("<hhhh", r, 48), (1000, -2000, -3000, 4000))
        r = self.report(ly=-32768)
        self.assertEqual(struct.unpack_from("<h", r, 50)[0], 32767)

    def test_motion_units(self):
        # 100 raw pitch = 100 * 72000/32767 deg/s; the Deck's 2000 deg/s = 32768.
        r = self.report(gyro_pitch=100, gyro_yaw=-50, gyro_roll=1000, accel_15=4096)
        ax, ay, az, gx, gy, gz = struct.unpack_from("<hhhhhh", r, 24)
        self.assertEqual(gx, round(-100 * 72000 / 32767 * 32768 / 2000))
        self.assertEqual(gz, round(50 * 72000 / 32767 * 32768 / 2000))
        self.assertEqual(gy, round(1000 * 1200 / 32767 * 32768 / 2000))
        self.assertEqual((ax, ay, az), (0, 0, 16384))  # 1 g on the Deck's Z

    def test_gyro_saturates(self):
        r = self.report(gyro_pitch=-5000)
        self.assertEqual(struct.unpack_from("<h", r, 30)[0], 32767)

    def test_at_rest_end_to_end(self):
        r = v.build_deck_report(v.parse_vader(AT_REST), seq=0)
        self.assertEqual(r[8:16], bytes(8))
        self.assertEqual(struct.unpack_from("<h", r, 28)[0], 4104 * 4)


class Handshake(unittest.TestCase):
    def test_replies(self):
        self.assertEqual(v.feature_reply(0x83), v.DECK_ATTRIBUTES)
        self.assertEqual(len(v.DECK_ATTRIBUTES), 64)
        serial = v.feature_reply(0xAE)
        self.assertEqual(serial[:4], bytes([0x00, 0xAE, 0x14, 0x01]))
        self.assertEqual(serial[4:16], b"1NPU7PLUMB3R")
        self.assertEqual(len(serial), 64)
        chip = v.feature_reply(0xBA)
        self.assertEqual(chip[:4], bytes([0x00, 0xBA, 0x11, 0x00]))
        self.assertEqual(v.feature_reply(0x87), b"")

    def test_rumble(self):
        cmd = bytes([0x00, 0xEB, 0x09, 0x00, 0x00, 0x00]) + struct.pack("<HH", 0xFF00, 0x1200)
        self.assertEqual(v.rumble_from_feature(cmd), (0xFF00, 0x1200))
        self.assertIsNone(v.rumble_from_feature(bytes([0x00, 0x87]) + bytes(10)))
        self.assertEqual(v.vader_rumble(0xFF00, 0x1200), bytes([0x05, 0x0F, 0xFF, 0x12, 0, 0]))

    def test_uhid_event_layout(self):
        create = v.ev_create2()
        self.assertEqual(struct.unpack_from("<I", create)[0], v.UHID_CREATE2)
        self.assertEqual(struct.unpack_from("<HH", create, 260), (38, v.BUS_USB))
        self.assertEqual(struct.unpack_from("<II", create, 264), (0x28DE, 0x12F0))
        self.assertEqual(create[280:280 + 38], v.DECK_DESCRIPTOR)
        self.assertEqual(len(create), 280 + 4096)
        reply = v.ev_get_report_reply(5, b"\x01\x02")
        self.assertEqual(struct.unpack_from("<IIHH", reply), (10, 5, 0, 2))
        self.assertEqual(reply[12:], b"\x01\x02")
        self.assertEqual(struct.unpack("<IIH", v.ev_set_report_reply(9)), (14, 9, 0))


if __name__ == "__main__":
    unittest.main()
