#!/bin/bash
# ./install.sh            install and start vader3-steam, hide the real pad from Steam
# ./install.sh uninstall  remove all of it
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
lib=/usr/local/lib/vader3-steam
unit=/etc/systemd/system/vader3-steam.service
rule=/etc/udev/rules.d/72-vader3-steam-hide.rules

reload_udev() {
  sudo udevadm control --reload
  sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=input --action=change
}

case ${1:-install} in
  install)
    python3 -I -m unittest discover -s "$here" -p 'test_*.py' -q
    sudo install -d -m 755 "$lib"
    sudo install -m 644 "$here/vader3_steam.py" "$here/README.md" "$here/LICENSE" "$lib/"
    sudo install -m 644 "$here/vader3-steam.service" "$unit"
    sudo install -m 644 "$here/72-vader3-steam-hide.rules" "$rule"
    reload_udev
    sudo systemctl daemon-reload
    sudo systemctl enable vader3-steam.service
    sudo systemctl restart vader3-steam.service
    sleep 2
    systemctl is-active vader3-steam.service
    journalctl -u vader3-steam -b --since "-20s" --no-pager -o cat | tail -5
    echo "Unplug and replug the Vader once so the new permissions apply, then restart Steam."
    ;;
  uninstall)
    sudo systemctl disable --now vader3-steam.service 2>/dev/null || true
    sudo rm -f "$unit" "$rule"
    sudo rm -rf "$lib"
    sudo systemctl daemon-reload
    reload_udev
    echo "Removed. Replug the Vader to give Steam the real pad back."
    ;;
  *)
    echo "usage: $0 [install|uninstall]" >&2
    exit 2
    ;;
esac
