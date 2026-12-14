#!/bin/sh
# Read-only host sanity check for the flight map. Changes nothing.
set -u
echo "== os / arch =="
grep -E '^PRETTY_NAME=' /etc/os-release 2>/dev/null || true
uname -m; uname -r
echo "== cpu / memory =="
nproc 2>/dev/null || true
free -h 2>/dev/null || true
echo "== disk (current dir) =="
df -h .
echo "== docker =="
docker --version 2>/dev/null || echo "docker NOT found"
docker compose version 2>/dev/null || echo "docker compose v2 NOT found"
id -nG | tr ' ' '\n' | grep -qx docker \
  && echo "user is in docker group" || echo "user NOT in docker group"
echo "== USB (looking for RTL2832 / Realtek) =="
lsusb 2>/dev/null | grep -iE 'rtl|realtek|0bda' || echo "no RTL-SDR seen by lsusb"
echo "== DVB kernel module (must NOT claim the dongle) =="
lsmod 2>/dev/null | grep -E 'dvb_usb_rtl28xxu|rtl2832' \
  || echo "not loaded (good)"
echo "== ports 8080/8081 free? =="
ss -ltn 2>/dev/null | grep -E ':(8080|8081) ' || echo "both free (or ss unavailable)"
