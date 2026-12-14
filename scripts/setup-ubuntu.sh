#!/bin/sh
# One-time Ubuntu host prep for the RTL-SDR. Idempotent; safe to re-run.
# Does NOT install Docker and does NOT start the stack.
#   sh scripts/setup-ubuntu.sh           # report only, changes nothing
#   sh scripts/setup-ubuntu.sh --apply   # write blacklist + udev rule (sudo)
set -eu

apply=0
[ "${1:-}" = "--apply" ] && apply=1

echo "== OS =="
grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release 2>/dev/null || uname -a
echo "== docker =="
docker --version 2>/dev/null || echo "docker NOT found (install Docker Engine + compose plugin first)"
docker compose version 2>/dev/null || echo "docker compose v2 NOT found"
id -nG | tr ' ' '\n' | grep -qx docker \
  && echo "user is in docker group" \
  || echo "user NOT in docker group: sudo usermod -aG docker \$USER, then log back in"
echo "== dongle =="
lsusb 2>/dev/null | grep -iE 'rtl|realtek|0bda' || echo "no RTL-SDR seen by lsusb"
if lsmod 2>/dev/null | grep -qE 'dvb_usb_rtl28xxu|rtl2832'; then
  echo "DVB kernel module loaded: it will claim the dongle; blacklist + reboot needed"
else
  echo "DVB kernel module not loaded (good)"
fi

if [ "$apply" -eq 0 ]; then
  echo
  echo "Report only. Re-run with --apply to write:"
  echo "  /etc/modprobe.d/blacklist-rtl.conf   (stop DVB driver claiming the dongle)"
  echo "  /etc/udev/rules.d/20-rtlsdr.rules    (plugdev access + no USB autosuspend)"
  exit 0
fi

echo "blacklist dvb_usb_rtl28xxu" | sudo tee /etc/modprobe.d/blacklist-rtl.conf >/dev/null
# RTL2832U dongles: 0bda:2832 / 0bda:2838. GROUP plugdev for rtl_test on
# the host; power/control=on stops USB autosuspend dropping the stream.
sudo tee /etc/udev/rules.d/20-rtlsdr.rules >/dev/null <<'EOF'
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", MODE="0660", GROUP="plugdev", ATTR{power/control}="on"
SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", MODE="0660", GROUP="plugdev", ATTR{power/control}="on"
EOF
sudo udevadm control --reload-rules
sudo udevadm trigger
echo "Written. If the DVB module was loaded, reboot once, then:"
echo "  cp .env.example .env   # fill it in"
echo "  docker compose up -d --build"
