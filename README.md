# vader3-steam

**Gyro, back paddles and C/Z buttons for the Flydigi Vader 3 / Vader 3 Pro on Linux, in Steam — in D-Input mode.**

> **Status: experimental.** The pad decoding and the virtual controller are covered by
> unit tests built from real reports of a Vader 3 Pro, and the virtual-controller
> identity is the one Steam is known to adopt. A full run on real hardware with Steam
> is still to be confirmed. Reports, good or bad, are very welcome in the issues.

## The problem

On Linux, a Vader 3 Pro in **D-Input mode** (USB `04b4:2412`) gives you buttons and sticks, but:

- **no gyro** — the kernel's generic HID driver doesn't expose the motion data, so Steam
  and games never see it;
- **the four back paddles (M1–M4) and the C / Z buttons** are missing or unmappable in Steam;
- Flydigi's own software, which can remap all of this, only exists for Windows.

On Windows, the fix is to read the pad's raw HID report directly (that's what
[PadForge issue #620](https://github.com/hifihedgehog/PadForge/issues/620) and the SDL patch
behind it do). This project does the same thing on Linux.

## What it does

A small service reads the pad's raw report and creates a **virtual Steam Deck controller**
that Steam adopts as a first-class Valve controller. That gives you the whole of
**Steam Input** for the Vader: gyro aiming, trackpad-style bindings, four back buttons,
per-game configurations and community layouts.

| On the Vader 3 Pro | Steam sees |
|---|---|
| A B X Y, LB RB, LT RT, both sticks, L3 R3, d-pad | the same |
| Select / Start / Home | View / Menu / Steam button |
| **C / Z** (the two extra front buttons) | **left / right trackpad click** |
| **M1 / M2 / M3 / M4** (back paddles) | **R4 / L4 / R5 / L5** (Deck back buttons) |
| **gyro + accelerometer** | **Deck gyro + accelerometer** |
| — | rumble from Steam is sent to the pad |

The paddle order follows SDL, which reports M1–M4 as right 1, left 1, right 2, left 2.
If yours come out swapped, run `--monitor` (below) and open an issue.

### Why a Steam Deck controller and not a DualSense or the new Steam Controller?

- A **DualSense / DualSense Edge** has no place for C and Z or for four back buttons.
- The **Steam Deck** layout has everything: two trackpads with click, four back buttons
  (L4 L5 R4 R5), gyro, two sticks. Presenting a virtual Deck controller over `/dev/uhid`
  is what SteamOS's InputPlumber does and is known to be adopted by Steam.
- A virtual **2026 Steam Controller** (`28de:1302`) is not yet known to work, and
  the kernel's `hid-steam` driver would grab it. It may be added later as an option.

## How it works

```
Vader 3 Pro ──USB──► /dev/hidrawN (HID interface 2, vendor page 0xFFA0)
                      │  32-byte report 04 FE …, ~1000 Hz: buttons, sticks,
                      │  triggers, gyro, accelerometer
                      ▼
              vader3_steam.py  (root systemd service)
                      │  decode → map buttons → convert gyro/accel units
                      ▼
              /dev/uhid ──► virtual "Steam Controller" 28de:12f0, 64-byte Deck
                            reports at 250 Hz, answers Steam's handshake
                      ▼
                    Steam Input ──► your games
```

- **Reading the pad.** In D-Input mode the Vader sends a 32-byte vendor report on HID
  interface 2. Buttons are in bytes 7–10, sticks in 17/19/21/22, triggers in 23/24,
  gyro yaw/pitch/roll in 18+20, 26+27 and 29+30, accelerometer in 11–16. The layout
  and scales come from SDL's Flydigi driver (`SDL_hidapi_flydigi.c`).
- **Becoming a Deck controller.** The service creates a HID device through `/dev/uhid`
  with Valve's vendor id, a Deck-controller product id (`12f0`, which no kernel driver
  claims), the Deck's 38-byte report descriptor, and canned answers to the feature
  reports Steam asks for (attributes, serial, chip id). It then streams Deck input
  reports at 250 Hz, as a real Deck does.
- **Motion.** The Vader's gyro uses ±72000 °/s (pitch/yaw) and ±1200 °/s (roll) at full
  scale and 4096 counts per g; the Deck uses ±2000 °/s and 16384 counts per g, on
  different axes. The service converts both so that Steam's gyro settings behave as on a Deck.
- **Rumble.** Steam's rumble commands to the virtual Deck are forwarded to the pad using
  SDL's Flydigi rumble packet (`05 0F strong weak 0 0`). That is the **only** command this
  program ever writes to the pad. Other Flydigi vendor commands can put the controller into
  firmware-update mode, so nothing else is sent.
- **No duplicates.** A udev rule hides the real Vader from your desktop session, so Steam
  shows one controller, not two. Root services can still read it.

## Requirements

- A Flydigi **Vader 3 or Vader 3 Pro** in **D-Input mode**, connected so that `lsusb`
  shows `04b4:2412`. Other modes (X-Input, Switch) are not handled.
- Linux with `/dev/uhid` (every mainstream kernel), systemd, Python 3.9+. No Python
  packages needed.
- Steam.

Developed on Bazzite (Fedora atomic, KDE Wayland). The install puts files only in
`/usr/local` and `/etc`, so it also works on immutable distros.

## Install

```sh
git clone https://github.com/ChekWL/vader3-steam
cd vader3-steam
python3 vader3_steam.py --monitor   # optional: check the pad is read correctly, Ctrl+C to stop
./install.sh                        # asks for sudo; runs the tests first
```

Then **unplug and replug the pad** and **restart Steam**. In *Steam → Settings → Controller*
it appears as a Steam Deck controller. Set up gyro in the controller layout as on a Deck
(e.g. *Gyro Behavior → As Mouse* or *As Joystick*).

`./install.sh` installs:

| File | What it is |
|---|---|
| `/usr/local/lib/vader3-steam/vader3_steam.py` | the service |
| `/etc/systemd/system/vader3-steam.service` | runs it as root at boot, sandboxed (no network, read-only system, no home access) |
| `/etc/udev/rules.d/72-vader3-steam-hide.rules` | hides the real pad from your session |

It needs root only because `/dev/uhid` is root-only.

### Uninstall

```sh
./install.sh uninstall
```

then replug the pad.

## Good to know

- **Games started outside Steam see no controller**, because the real pad is hidden.
  Add them to Steam as *non-Steam games* to get Steam Input, or delete
  `/etc/udev/rules.d/72-vader3-steam-hide.rules` and replug to stop hiding the pad
  (Steam will then show it twice).
- **Mode matters.** Only D-Input mode is read. If nothing happens, check the mode with `lsusb`.
- The trigger "full pull" bit (Deck L2/R2 click) is set from about 94 % travel.

## Troubleshooting

```sh
python3 vader3_steam.py --monitor               # decoded buttons, sticks, gyro (no root needed)
systemctl status vader3-steam
journalctl -u vader3-steam -b                   # should say "virtual Steam Deck controller … up"
grep -i 12f0 ~/.local/share/Steam/logs/controller.txt   # did Steam pick it up?
```

Please include the output of these in bug reports.

## Development

```sh
python3 -m unittest -v      # 17 tests: pad decoding, button masks against SDL's,
                            # motion units, handshake replies, uhid event layout
```

Everything is in one file, `vader3_steam.py`, with no dependencies.

## Credits

- [SDL](https://github.com/libsdl-org/SDL) — Flydigi and Steam Deck HID drivers: report
  layouts, button masks, sensor scales (zlib).
- [hyprpad](https://github.com/AndrewGaspar/hyprpad) by Andrew Gaspar — the research and
  probe showing which `/dev/uhid` Deck identity Steam adopts (MIT OR Apache-2.0), based on
  [InputPlumber](https://github.com/ShadowBlip/InputPlumber)'s deck-uhid target.
- [PadForge](https://github.com/hifihedgehog/PadForge) issue #620 — the Windows-side fix
  that showed the Vader's D-Input gyro is readable.

Not affiliated with Flydigi or Valve. "Steam" and "Steam Deck" are trademarks of Valve
Corporation; they are used here only to describe compatibility.

## License

MIT — see [LICENSE](LICENSE).
