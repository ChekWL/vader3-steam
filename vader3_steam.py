#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""vader3-steam: present a Flydigi Vader 3 / Vader 3 Pro in D-Input mode to Steam as a
Steam Deck controller, with its gyro, back paddles and C/Z buttons.

The pad (USB 04b4:2412) sends everything - buttons, sticks, triggers and motion - in a
32-byte vendor report (0x04 0xFE ...) on its HID interface 2. This service reads that
report through hidraw and feeds a virtual HID device made with /dev/uhid, which Steam
adopts as a Steam Deck controller, so all of Steam Input works with it: gyro aim,
trackpad bindings, four back buttons, per-game configs.

Mapping:
    A B X Y, LB RB, LT RT, sticks, L3 R3, d-pad   ->  the same on the Deck
    Select / Start / Home                         ->  View / Menu / Steam
    C / Z                                         ->  left / right trackpad click
    M1 / M2 / M3 / M4 (back paddles)              ->  R4 / L4 / R5 / L5
    gyro, accelerometer                           ->  Deck IMU (units converted)
    Steam rumble                                  ->  pad rumble

Sources:
  * Vader report layout and scales: SDL's SDL_hidapi_flydigi.c
    (HIDAPI_DriverFlydigi_HandleStatePacketV1, SendRumbleV1) and the Vader 3 motion fix
    in hifihedgehog/SDL#63 (accelerometer at 4096 per g).
  * Deck report layout: SDL's controller_structs.h (SteamDeckStatePacket_t) and
    SDL_hidapi_steamdeck.c (button masks, sensor and axis conventions).
  * The uhid identity Steam adopts (28de:12f0, 38-byte descriptor, handshake replies,
    a live 250 Hz stream): hyprpad's research and proven probe (MIT OR Apache-2.0,
    Copyright (c) 2026 Andrew Gaspar), which follow InputPlumber's deck-uhid target.

Run as root (/dev/uhid is root-only). `--monitor` prints the decoded pad state instead.
"""

import argparse
import glob
import os
import select
import signal
import struct
import sys
import time
from dataclasses import dataclass
from typing import Optional

# --------------------------------------------------------------------------------------
# The Flydigi pad
# --------------------------------------------------------------------------------------

FLYDIGI_VENDOR = 0x04B4
FLYDIGI_V1_PRODUCT = 0x2412
VENDOR_USAGE_PAGE = bytes([0x06, 0xA0, 0xFF])  # Usage Page (Vendor 0xFFA0)

V1_REPORT_ID = 0x04
V1_REPORT_MARKER = 0xFE
V1_REPORT_MIN_LEN = 31

V1_CMD_REPORT_ID = 0x05
V1_HAPTIC_COMMAND = 0x0F  # the only command this program ever sends to the pad

# Gyro full scale in deg/s at int16 max, per axis, from SDL's Vader 3 Pro context.
VADER_GYRO_PITCH_YAW_DPS = 72000.0
VADER_GYRO_ROLL_DPS = 1200.0
VADER_ACCEL_PER_G = 4096.0


def _i16(low: int, high: int) -> int:
    value = low | (high << 8)
    return value - 0x10000 if value & 0x8000 else value


def _stick(byte: int) -> int:
    """SDL's READ_STICK_AXIS: 0x7f is centre, the rest maps onto int16."""
    if byte == 0x7F:
        return 0
    value = byte - 0x7F  # -127 .. 128
    if value < 0:
        return round(value * 32768 / 127)
    return round(value * 32767 / 128)


@dataclass
class PadState:
    # buttons
    a: bool = False
    b: bool = False
    x: bool = False
    y: bool = False
    lb: bool = False
    rb: bool = False
    l3: bool = False
    r3: bool = False
    select: bool = False
    start: bool = False
    home: bool = False
    up: bool = False
    down: bool = False
    left: bool = False
    right: bool = False
    c: bool = False
    z: bool = False
    m1: bool = False
    m2: bool = False
    m3: bool = False
    m4: bool = False
    # axes in SDL's convention: int16, +x right, +y down
    lx: int = 0
    ly: int = 0
    rx: int = 0
    ry: int = 0
    # triggers 0..255
    lt: int = 0
    rt: int = 0
    # raw motion
    gyro_pitch: int = 0
    gyro_yaw: int = 0
    gyro_roll: int = 0
    accel_11: int = 0
    accel_13: int = 0
    accel_15: int = 0


def parse_vader(report: bytes) -> Optional[PadState]:
    """Decode a first-generation Flydigi D-Input report, as SDL does."""
    d = report
    if len(d) < V1_REPORT_MIN_LEN or d[0] != V1_REPORT_ID or d[1] != V1_REPORT_MARKER:
        return None
    return PadState(
        up=bool(d[9] & 0x01),
        right=bool(d[9] & 0x02),
        down=bool(d[9] & 0x04),
        left=bool(d[9] & 0x08),
        a=bool(d[9] & 0x10),
        b=bool(d[9] & 0x20),
        select=bool(d[9] & 0x40),
        x=bool(d[9] & 0x80),
        y=bool(d[10] & 0x01),
        start=bool(d[10] & 0x02),
        lb=bool(d[10] & 0x04),
        rb=bool(d[10] & 0x08),
        l3=bool(d[10] & 0x40),
        r3=bool(d[10] & 0x80),
        c=bool(d[7] & 0x01),
        z=bool(d[7] & 0x02),
        m1=bool(d[7] & 0x04),
        m2=bool(d[7] & 0x08),
        m3=bool(d[7] & 0x10),
        m4=bool(d[7] & 0x20),
        home=bool(d[8] & 0x08),
        lx=_stick(d[17]),
        ly=_stick(d[19]),
        rx=_stick(d[21]),
        ry=_stick(d[22]),
        lt=d[23],
        rt=d[24],
        gyro_yaw=_i16(d[18], d[20]),
        gyro_pitch=_i16(d[26], d[27]),
        gyro_roll=_i16(d[29], d[30]),
        accel_11=_i16(d[11], d[12]),
        accel_13=_i16(d[13], d[14]),
        accel_15=_i16(d[15], d[16]),
    )


def find_vader_hidraw() -> Optional[str]:
    """/dev/hidrawN of the pad's vendor interface, the one carrying 0x04 0xFE reports."""
    for sysfs in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(os.path.join(sysfs, "device", "uevent")) as file:
                hid_id = next(
                    (l.strip().split("=", 1)[1] for l in file if l.startswith("HID_ID=")),
                    "",
                )
            _, vendor, product = hid_id.split(":")
            if (int(vendor, 16), int(product, 16)) != (FLYDIGI_VENDOR, FLYDIGI_V1_PRODUCT):
                continue
            with open(os.path.join(sysfs, "device", "report_descriptor"), "rb") as f:
                if VENDOR_USAGE_PAGE in f.read():
                    return "/dev/" + os.path.basename(sysfs)
        except (OSError, ValueError):
            continue
    return None


def vader_rumble(strong: int, weak: int) -> bytes:
    """SDL's HIDAPI_DriverFlydigi_SendRumbleV1 packet; strong/weak are 0..65535."""
    return bytes([V1_CMD_REPORT_ID, V1_HAPTIC_COMMAND, strong >> 8, weak >> 8, 0, 0])


# --------------------------------------------------------------------------------------
# The Steam Deck controller Steam sees
# --------------------------------------------------------------------------------------

DECK_VENDOR = 0x28DE
DECK_PRODUCT = 0x12F0  # Steam knows it as a Deck controller; no kernel driver claims it
DECK_VERSION = 0x1000
DECK_NAME = b"Steam Controller"
DECK_REPORT_LEN = 64
BUS_USB = 0x03

DECK_DESCRIPTOR = bytes([
    0x06, 0xFF, 0xFF,  # Usage Page (Vendor 0xFFFF)
    0x09, 0x01,  # Usage (0x01)
    0xA1, 0x01,  # Collection (Application)
    0x09, 0x02, 0x09, 0x03,  # Usage 0x02, Usage 0x03
    0x15, 0x00,  # Logical Minimum (0)
    0x26, 0xFF, 0x00,  # Logical Maximum (255)
    0x75, 0x08,  # Report Size (8)
    0x95, 0x40,  # Report Count (64)
    0x81, 0x02,  # Input (Data,Var,Abs)
    0x09, 0x06, 0x09, 0x07,  # Usage 0x06, Usage 0x07
    0x15, 0x00,  # Logical Minimum (0)
    0x26, 0xFF, 0x00,  # Logical Maximum (255)
    0x75, 0x08,  # Report Size (8)
    0x95, 0x40,  # Report Count (64)
    0xB1, 0x02,  # Feature (Data,Var,Abs)
    0xC0,  # End Collection
])

# Feature commands (SDL's enum FeatureReportMessageIDs)
CMD_INPUT_DATA = 0x09
CMD_GET_ATTRIBUTES_VALUES = 0x83
CMD_GET_STRING_ATTRIBUTE = 0xAE
CMD_GET_CHIP_ID = 0xBA
CMD_TRIGGER_RUMBLE = 0xEB

# GetAttributesValues answer captured from a real Deck (InputPlumber, via hyprpad).
DECK_ATTRIBUTES = bytes([
    0x00, 0x83, 0x2D, 0x01, 0x05, 0x12, 0x00, 0x00, 0x02, 0x00,
    0x00, 0x00, 0x00, 0x0A, 0x2B, 0x12, 0xA9, 0x62, 0x04, 0xAD,
    0xF1, 0xE4, 0x65, 0x09, 0x2E, 0x00, 0x00, 0x00, 0x0B, 0xA0,
    0x0F, 0x00, 0x00, 0x0D, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x00,
    0x00, 0x00, 0x00, 0x0E,
]).ljust(64, b"\0")
DECK_SERIAL = b"1NPU7PLUMB3R"
DECK_CHIP_ID = bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 1, 2, 3, 4])


def feature_reply(selector: int) -> bytes:
    """What a GET_REPORT returns after Steam selected `selector` with a SET_REPORT."""
    if selector == CMD_GET_ATTRIBUTES_VALUES:
        return DECK_ATTRIBUTES
    if selector == CMD_GET_STRING_ATTRIBUTE:
        return (bytes([0x00, CMD_GET_STRING_ATTRIBUTE, 0x14, 0x01]) + DECK_SERIAL).ljust(64, b"\0")
    if selector == CMD_GET_CHIP_ID:
        return (bytes([0x00, CMD_GET_CHIP_ID, 0x11, 0x00]) + DECK_CHIP_ID).ljust(64, b"\0")
    return b""


# (byte, mask) of each Deck button: SDL's STEAMDECK_LBUTTON_* in ulButtonsL (bytes 8-11)
# and STEAMDECK_HBUTTON_* in ulButtonsH (bytes 12-15), little endian.
DECK_R2 = (8, 0x01)
DECK_L2 = (8, 0x02)
DECK_R = (8, 0x04)
DECK_L = (8, 0x08)
DECK_Y = (8, 0x10)
DECK_B = (8, 0x20)
DECK_X = (8, 0x40)
DECK_A = (8, 0x80)
DECK_UP = (9, 0x01)
DECK_RIGHT = (9, 0x02)
DECK_LEFT = (9, 0x04)
DECK_DOWN = (9, 0x08)
DECK_VIEW = (9, 0x10)
DECK_STEAM = (9, 0x20)
DECK_MENU = (9, 0x40)
DECK_L5 = (9, 0x80)
DECK_R5 = (10, 0x01)
DECK_LEFT_PAD_CLICK = (10, 0x02)
DECK_RIGHT_PAD_CLICK = (10, 0x04)
DECK_LEFT_PAD_TOUCH = (10, 0x08)
DECK_RIGHT_PAD_TOUCH = (10, 0x10)
DECK_L3 = (10, 0x40)
DECK_R3 = (11, 0x04)
DECK_L4 = (13, 0x02)
DECK_R4 = (13, 0x04)

# Vader field -> Deck button(s)
BUTTON_MAP = {
    "a": [DECK_A],
    "b": [DECK_B],
    "x": [DECK_X],
    "y": [DECK_Y],
    "lb": [DECK_L],
    "rb": [DECK_R],
    "l3": [DECK_L3],
    "r3": [DECK_R3],
    "select": [DECK_VIEW],
    "start": [DECK_MENU],
    "home": [DECK_STEAM],
    "up": [DECK_UP],
    "down": [DECK_DOWN],
    "left": [DECK_LEFT],
    "right": [DECK_RIGHT],
    # A trackpad click is a touch as well, so set both.
    "c": [DECK_LEFT_PAD_CLICK, DECK_LEFT_PAD_TOUCH],
    "z": [DECK_RIGHT_PAD_CLICK, DECK_RIGHT_PAD_TOUCH],
    # SDL orders the Flydigi paddles M1..M4 as right1, left1, right2, left2.
    "m1": [DECK_R4],
    "m2": [DECK_L4],
    "m3": [DECK_R5],
    "m4": [DECK_L5],
}

TRIGGER_FULL = 0xF0  # analog value from which the Deck's L2/R2 "full pull" bit is set

# Unit conversion to the Deck's IMU: gyro 2000 deg/s and accel 2 g at int16 full scale.
_PITCH_YAW_TO_DECK = VADER_GYRO_PITCH_YAW_DPS / 32767 * 32768 / 2000  # ~36.0
_ROLL_TO_DECK = VADER_GYRO_ROLL_DPS / 32767 * 32768 / 2000  # ~0.6
_ACCEL_TO_DECK = 16384 / VADER_ACCEL_PER_G  # 4


def _clamp16(value: float) -> int:
    return max(-32768, min(32767, int(round(value))))


def build_deck_report(state: PadState, seq: int) -> bytes:
    r = bytearray(DECK_REPORT_LEN)
    r[0] = 0x01  # report version (u16 1)
    r[1] = 0x00
    r[2] = CMD_INPUT_DATA  # ID_CONTROLLER_DECK_STATE
    r[3] = DECK_REPORT_LEN
    struct.pack_into("<I", r, 4, seq & 0xFFFFFFFF)

    for field, targets in BUTTON_MAP.items():
        if getattr(state, field):
            for byte, mask in targets:
                r[byte] |= mask
    if state.lt >= TRIGGER_FULL:
        r[DECK_L2[0]] |= DECK_L2[1]
    if state.rt >= TRIGGER_FULL:
        r[DECK_R2[0]] |= DECK_R2[1]

    # SDL reads the Deck as: gyro x=GyroX, y=GyroZ, z=-GyroY; accel likewise.
    # SDL reads the Vader as: gyro (pitch, yaw, roll) * negative scales;
    # accel x=-a[11], y=a[15], z=a[13]. Solving one for the other:
    gyro_x = -state.gyro_pitch * _PITCH_YAW_TO_DECK
    gyro_z = -state.gyro_yaw * _PITCH_YAW_TO_DECK
    gyro_y = state.gyro_roll * _ROLL_TO_DECK
    accel_x = -state.accel_11 * _ACCEL_TO_DECK
    accel_z = state.accel_15 * _ACCEL_TO_DECK
    accel_y = -state.accel_13 * _ACCEL_TO_DECK
    struct.pack_into(
        "<hhhhhh", r, 24,
        _clamp16(accel_x), _clamp16(accel_y), _clamp16(accel_z),
        _clamp16(gyro_x), _clamp16(gyro_y), _clamp16(gyro_z),
    )
    # bytes 36-43: orientation quaternion, left 0 (Steam integrates the gyro itself)

    struct.pack_into("<HH", r, 44, state.lt * 32767 // 255, state.rt * 32767 // 255)
    # The Deck's stick Y is positive up; SDL's is positive down.
    struct.pack_into(
        "<hhhh", r, 48,
        state.lx, _clamp16(-state.ly), state.rx, _clamp16(-state.ry),
    )
    return bytes(r)


def rumble_from_feature(data: bytes) -> Optional[tuple]:
    """(strong, weak) from a TriggerRumbleCommand SET_REPORT, else None.

    The data keeps uhid's leading report-number byte: [0x00, 0xEB, size, unk,
    event_type, intensity, left_speed:le16, right_speed:le16, ...].
    """
    if len(data) < 10 or data[1] != CMD_TRIGGER_RUMBLE:
        return None
    strong, weak = struct.unpack_from("<HH", data, 6)
    return strong, weak


# --------------------------------------------------------------------------------------
# /dev/uhid
# --------------------------------------------------------------------------------------

UHID_DESTROY = 1
UHID_START = 2
UHID_OUTPUT = 6
UHID_GET_REPORT = 9
UHID_GET_REPORT_REPLY = 10
UHID_CREATE2 = 11
UHID_INPUT2 = 12
UHID_SET_REPORT = 13
UHID_SET_REPORT_REPLY = 14
UHID_DATA_MAX = 4096
UHID_EVENT_SIZE = 4380


def ev_create2() -> bytes:
    return (
        struct.pack("<I", UHID_CREATE2)
        + DECK_NAME.ljust(128, b"\0")
        + b"".ljust(64, b"\0")  # phys
        + b"".ljust(64, b"\0")  # uniq
        + struct.pack("<HH", len(DECK_DESCRIPTOR), BUS_USB)
        + struct.pack("<IIII", DECK_VENDOR, DECK_PRODUCT, DECK_VERSION, 0)
        + DECK_DESCRIPTOR.ljust(UHID_DATA_MAX, b"\0")
    )


def ev_input2(report: bytes) -> bytes:
    return struct.pack("<IH", UHID_INPUT2, len(report)) + report


def ev_get_report_reply(request_id: int, data: bytes) -> bytes:
    return struct.pack("<IIHH", UHID_GET_REPORT_REPLY, request_id, 0, len(data)) + data


def ev_set_report_reply(request_id: int) -> bytes:
    return struct.pack("<IIH", UHID_SET_REPORT_REPLY, request_id, 0)


class VirtualDeck:
    def __init__(self, on_rumble):
        self.fd = os.open("/dev/uhid", os.O_RDWR | os.O_CLOEXEC | os.O_NONBLOCK)
        self.selector = CMD_INPUT_DATA
        self.on_rumble = on_rumble
        os.write(self.fd, ev_create2())

    def send(self, report: bytes) -> None:
        os.write(self.fd, ev_input2(report))

    def service(self) -> None:
        """Answer whatever the kernel/Steam asked for."""
        while True:
            try:
                event = os.read(self.fd, UHID_EVENT_SIZE)
            except BlockingIOError:
                return
            if len(event) < 4:
                return
            kind = struct.unpack_from("<I", event)[0]
            if kind == UHID_GET_REPORT:
                request_id = struct.unpack_from("<I", event, 4)[0]
                os.write(self.fd, ev_get_report_reply(request_id, feature_reply(self.selector)))
            elif kind == UHID_SET_REPORT:
                request_id, _rnum, _rtype, size = struct.unpack_from("<IBBH", event, 4)
                data = event[12:12 + size]
                if len(data) >= 2:
                    self.selector = data[1]  # [report number][command][...]
                rumble = rumble_from_feature(data)
                if rumble is not None:
                    self.on_rumble(*rumble)
                os.write(self.fd, ev_set_report_reply(request_id))
            # START, STOP, OPEN, CLOSE and OUTPUT need no answer.

    def close(self) -> None:
        try:
            os.write(self.fd, struct.pack("<I", UHID_DESTROY))
        except OSError:
            pass
        os.close(self.fd)


# --------------------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------------------

REPORT_PERIOD = 0.004  # 250 Hz, what Steam expects from a Deck controller
RESCAN_SECONDS = 1.0

_running = True


def _stop(*_args) -> None:
    global _running
    _running = False


def log(message: str) -> None:
    print(message, flush=True)


def bridge(hidraw: str) -> None:
    """Run one pad until it goes away."""
    pad = os.open(hidraw, os.O_RDWR | os.O_CLOEXEC | os.O_NONBLOCK)

    def rumble(strong: int, weak: int) -> None:
        try:
            os.write(pad, vader_rumble(strong, weak))
        except OSError:
            pass

    deck = VirtualDeck(rumble)
    log(f"{hidraw}: virtual Steam Deck controller {DECK_VENDOR:04x}:{DECK_PRODUCT:04x} up")
    state = PadState()
    seq = 0
    next_tick = time.monotonic()
    try:
        while _running:
            timeout = max(0.0, next_tick - time.monotonic())
            ready, _, _ = select.select([pad, deck.fd], [], [], timeout)
            if pad in ready:
                while True:
                    try:
                        report = os.read(pad, 64)
                    except BlockingIOError:
                        break
                    except OSError:
                        log(f"{hidraw}: pad gone")
                        return
                    if not report:
                        log(f"{hidraw}: pad gone")
                        return
                    parsed = parse_vader(report)
                    if parsed is not None:
                        state = parsed
            if deck.fd in ready:
                deck.service()
            now = time.monotonic()
            if now >= next_tick:
                deck.send(build_deck_report(state, seq))
                seq += 1
                next_tick += REPORT_PERIOD
                if now - next_tick > 0.05:  # fell far behind: resync
                    next_tick = now + REPORT_PERIOD
    finally:
        rumble(0, 0)
        deck.close()
        os.close(pad)
        log(f"{hidraw}: virtual controller removed")


def run() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if not os.access("/dev/uhid", os.W_OK):
        log("/dev/uhid is not writable: run as root")
        return 1
    waiting_logged = False
    while _running:
        hidraw = find_vader_hidraw()
        if hidraw is None:
            if not waiting_logged:
                log("waiting for a Flydigi Vader 3 in D-Input mode (04b4:2412)")
                waiting_logged = True
            time.sleep(RESCAN_SECONDS)
            continue
        waiting_logged = False
        try:
            bridge(hidraw)
        except OSError as error:
            log(f"{hidraw}: {error}")
        time.sleep(RESCAN_SECONDS)
    return 0


def monitor() -> int:
    """Print the decoded pad state, to check the mapping without Steam."""
    hidraw = find_vader_hidraw()
    if hidraw is None:
        print("No Flydigi Vader 3 in D-Input mode found")
        return 1
    print(f"Reading {hidraw}; Ctrl+C to stop")
    fd = os.open(hidraw, os.O_RDONLY)
    last = None
    try:
        while True:
            state = parse_vader(os.read(fd, 64))
            if state is None:
                continue
            pressed = [name for name in BUTTON_MAP if getattr(state, name)]
            line = (
                f"buttons={','.join(pressed) or '-':28} "
                f"L=({state.lx:6},{state.ly:6}) R=({state.rx:6},{state.ry:6}) "
                f"LT={state.lt:3} RT={state.rt:3} "
                f"gyro p/y/r={state.gyro_pitch:5},{state.gyro_yaw:5},{state.gyro_roll:6}"
            )
            if line != last:
                print(line, flush=True)
                last = line
    except KeyboardInterrupt:
        return 0
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--monitor", action="store_true", help="print the decoded pad state")
    args = parser.parse_args()
    return monitor() if args.monitor else run()


if __name__ == "__main__":
    sys.exit(main())
