# vader3-steam

Makes a **Flydigi Vader 3 / Vader 3 Pro in D-Input mode** (USB `04b4:2412`) show up in
Steam as a **Steam Deck controller**, with working **gyro**, **four back buttons** and
**both trackpad clicks**, so all of Steam Input works with it.

| Vader 3 Pro | Steam sees |
|---|---|
| A B X Y, LB RB, LT RT, sticks, L3 R3, d-pad | the same |
| Select / Start / Home | View / Menu / Steam |
| **C / Z** | **left / right trackpad click** |
| **M1 / M2 / M3 / M4** (back paddles) | **R4 / L4 / R5 / L5** |
| gyro + accelerometer | Deck gyro + accelerometer |
| — | rumble from Steam goes to the pad |

In D-Input mode the pad sends everything, motion included, in a 32-byte vendor report
on its HID interface 2. `vader3_steam.py` reads it and feeds a virtual HID device
(`/dev/uhid`) that Steam adopts as a Deck controller (`28de:12f0`, the identity
SteamOS's InputPlumber and hyprpad use).

## Install

    ./install.sh            # asks for sudo; runs the tests first
    ./install.sh uninstall

Then unplug and replug the pad, and restart Steam.

- The service runs as root, because `/dev/uhid` is root-only.
- `72-vader3-steam-hide.rules` hides the real pad from your session, so Steam does
  not show it twice. Games started **outside** Steam then see no controller: add them
  to Steam as non-Steam games to get Steam Input. Delete
  `/etc/udev/rules.d/72-vader3-steam-hide.rules` and replug to undo just this part.

## Check

    python3 vader3_steam.py --monitor       # decoded buttons, sticks, gyro
    journalctl -u vader3-steam -f
    grep -i '12f0' ~/.local/share/Steam/logs/controller.txt

The only command ever sent to the pad is SDL's rumble packet (`05 0F ...`). Other
Flydigi commands in the same family can put the pad into firmware-update mode.
