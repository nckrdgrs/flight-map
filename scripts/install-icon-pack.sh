#!/bin/sh
# Install a third-party aircraft SVG icon pack (e.g. the free ADS-B
# Radar set: a320.svg, b737.svg, cessna.svg, a3.svg, ...) into the
# custom icons volume. Family/category filenames are recognised by
# globalmap automatically -- no renaming or icons.json needed.
#
# Usage: sh scripts/install-icon-pack.sh <pack-dir> [dest-dir]
# Dest defaults to ICONS_DIR from ./.env if set, else
# ${FLIGHT_MAP_STORE:-.}/data/globalmap/icons.
set -eu
src=${1:?usage: install-icon-pack.sh <pack-dir> [dest-dir]}
if [ -z "${2:-}" ] && [ -f .env ]; then
  FLIGHT_MAP_STORE=$(grep -E '^FLIGHT_MAP_STORE=' .env | tail -1 | cut -d= -f2- || true)
  ICONS_DIR=$(grep -E '^ICONS_DIR=' .env | tail -1 | cut -d= -f2- || true)
fi
dest=${2:-${ICONS_DIR:-${FLIGHT_MAP_STORE:-.}/data/globalmap/icons}}
mkdir -p "$dest"
count=0
for f in "$src"/*.svg; do
  [ -e "$f" ] || continue
  cp "$f" "$dest/"
  count=$((count + 1))
done
chmod 644 "$dest"/*.svg 2>/dev/null || true
echo "installed $count icons -> $dest"
echo "reload the map page; no restart needed."
echo "note: ADS-B Radar pack is free with a backlink -- the map adds"
echo "the credit to its attribution line automatically."
