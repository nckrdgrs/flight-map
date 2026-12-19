#!/bin/sh
# Install a third-party aircraft SVG icon pack (e.g. the free ADS-B
# Radar set: a320.svg, b737.svg, cessna.svg, a3.svg, ...) into the
# custom icons folder.
#
# The map only uses per-typecode icons (<typecode>.svg, else
# fallback.svg), so this script does the two conversions a family
# pack needs:
#   1. Family files are expanded to every typecode they cover:
#      b737.svg -> b731.svg, b732.svg, ..., b738.svg, b38m.svg, ...
#      (same mapping as ICON_PACK_ALIASES in globalmap/app.py).
#      An exact typecode file in the pack always wins over a family
#      expansion, and the original family files are kept too (the
#      map uses their presence for the pack's attribution credit).
#   2. Black fills/strokes become fill="currentColor" so the
#      altitude/military/emergency colouring applies. Other colours
#      are left untouched.
#
# Existing files in the destination are never overwritten unless
# --force is given, so hand-made per-typecode icons survive a
# re-run; re-run with --force after updating the pack itself.
#
# Usage: sh scripts/install-icon-pack.sh [--force] <pack-dir> [dest-dir]
# Dest defaults to ICONS_DIR from ./.env if set, else
# ${FLIGHT_MAP_STORE:-.}/data/globalmap/icons.
set -eu

force=0
while [ $# -gt 0 ]; do
  case "$1" in
    --force) force=1; shift ;;
    -h|--help)
      echo "usage: install-icon-pack.sh [--force] <pack-dir> [dest-dir]"
      exit 0 ;;
    --) shift; break ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
src=${1:?usage: install-icon-pack.sh [--force] <pack-dir> [dest-dir]}
if [ ! -d "$src" ]; then
  echo "pack dir not found: $src" >&2
  exit 1
fi

if [ -z "${2:-}" ] && [ -f .env ]; then
  FLIGHT_MAP_STORE=$(grep -E '^FLIGHT_MAP_STORE=' .env | tail -1 | cut -d= -f2- || true)
  ICONS_DIR=$(grep -E '^ICONS_DIR=' .env | tail -1 | cut -d= -f2- || true)
  # strip one layer of surrounding quotes / trailing CR from .env values
  FLIGHT_MAP_STORE=$(printf '%s' "$FLIGHT_MAP_STORE" | sed -e 's/\r$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")
  ICONS_DIR=$(printf '%s' "$ICONS_DIR" | sed -e 's/\r$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")
fi
dest=${2:-${ICONS_DIR:-${FLIGHT_MAP_STORE:-.}/data/globalmap/icons}}

# Typecodes each known family file covers (lowercase file stem ->
# uppercase designators). Keep in sync with ICON_PACK_ALIASES in
# globalmap/app.py; tests/test_app.py checks the two agree.
family_types() {
  case "$1" in
    a320) echo "A318 A319 A320 A321 A19N A20N A21N" ;;
    a330) echo "A332 A333 A338 A339" ;;
    a340) echo "A342 A343 A345 A346" ;;
    a380) echo "A388" ;;
    b737) echo "B731 B732 B733 B734 B735 B736 B737 B738 B739 B37M B38M B39M B3XM" ;;
    b747) echo "B741 B742 B743 B744 B748" ;;
    b767) echo "B762 B763 B764" ;;
    b777) echo "B772 B773 B77L B77W" ;;
    b787) echo "B788 B789 B78X" ;;
    md11) echo "MD11" ;;
    c130) echo "C130 C30J" ;;
    dh8a) echo "DH8A DH8B DH8C DH8D" ;;
    e195) echo "E190 E195" ;;
    erj) echo "E135 E145" ;;
    crjx) echo "CRJ1 CRJ2 CRJ7 CRJ9 CRJX" ;;
    f100) echo "F70 F100" ;;
    glf5) echo "GLF2 GLF3 GLF4 GLF5 GLF6 GLEX GL7T" ;;
    fa7x) echo "FA7X FA8X F900 FA50" ;;
    learjet) echo "LJ35 LJ45 LJ60 LJ75" ;;
    cessna) echo "C150 C152 C162 C172 C175 C177 C180 C182 C185 C206 C207 C210" ;;
    beechcraft) echo "BE33 BE35 BE36 BE55 BE58 BE20 B350 BE9L BE40" ;;
    fighter) echo "F14 F15 F16 F18 F22 F35 F4 F5 A10 A4 AV8B EUFI RFAL GR4 TOR" ;;
    heavyfreighter) echo "C5 C17 A400 AN12 AN22 AN24 AN26 AN72 AN124" ;;
    amphibian) echo "DHC2 DHC3 DHC6" ;;
    tiltrotorcraft) echo "V22" ;;
    *) echo "" ;;
  esac
}

# Copy $1 to $2, turning black fills/strokes into currentColor.
# Handles fill="#000000" / '#000' / "black" / rgb(0,0,0) attributes
# and style="fill:#000" / CSS fill:black forms. Other colours and
# fill="none" are untouched. Writes via a temp file so installing
# into the pack folder itself (dest == src) is safe.
convert() {
  tmp="$dest/.install-icon-pack.$$.tmp"
  sed -E \
    -e 's/((fill|stroke)[[:space:]]*=[[:space:]]*["'"'"'])(#000000ff|#000000|#000|black|rgb\(0,[[:space:]]*0,[[:space:]]*0\))(["'"'"'])/\1currentColor\4/gI' \
    -e 's/((fill|stroke)[[:space:]]*:[[:space:]]*)(#000000ff|#000000|#000|black|rgb\(0,[[:space:]]*0,[[:space:]]*0\))([[:space:]]*(;|["'"'"']|\}))/\1currentColor\4/gI' \
    "$1" > "$tmp"
  chmod 644 "$tmp"
  mv "$tmp" "$2"
}

# True if the file still contains a fixed hex fill/stroke colour.
has_fixed_colour() {
  grep -qiE '(fill|stroke)[[:space:]]*[:=][[:space:]]*["'"'"']?#[0-9a-f]{3,8}' "$1"
}

seen=0
for f in "$src"/*.svg "$src"/*.SVG; do
  [ -e "$f" ] && seen=$((seen + 1))
done
if [ "$seen" -eq 0 ]; then
  echo "no .svg files in $src" >&2
  exit 1
fi
mkdir -p "$dest"
# Installing into the pack folder itself (e.g. ICONS_DIR points
# straight at it): convert the originals in place instead of
# skipping them as "already present" and leaving them black.
if [ "$(cd "$src" && pwd -P)" = "$(cd "$dest" && pwd -P)" ] && [ "$force" -eq 0 ]; then
  force=1
  echo "note: destination is the pack folder itself; converting icons in place"
fi

copied=0; expanded=0; present=0; skipped=0; fixed=0
skipped_list=""
exact_list=" "

# Pass 1: the pack files themselves (lowercased names). Doing these
# first means an exact b738.svg in the pack beats the b737 family
# expansion in pass 2.
for f in "$src"/*.svg "$src"/*.SVG; do
  [ -e "$f" ] || continue
  stem=$(basename "$f" | tr 'A-Z' 'a-z')
  stem=${stem%.svg}
  case "$stem" in
    ''|*[!a-z0-9_-]*)
      echo "skipping unusable icon name: $(basename "$f")" >&2
      skipped=$((skipped + 1)); continue ;;
  esac
  target="$dest/$stem.svg"
  if [ -e "$target" ] && [ "$force" -eq 0 ]; then
    skipped=$((skipped + 1))
    skipped_list="$skipped_list $stem.svg"
    continue
  fi
  convert "$f" "$target"
  exact_list="$exact_list$stem "
  copied=$((copied + 1))
  if has_fixed_colour "$target"; then fixed=$((fixed + 1)); fi
done

# Pass 2: expand family files to per-typecode files.
for f in "$src"/*.svg "$src"/*.SVG; do
  [ -e "$f" ] || continue
  stem=$(basename "$f" | tr 'A-Z' 'a-z')
  stem=${stem%.svg}
  types=$(family_types "$stem")
  [ -n "$types" ] || continue
  for t in $types; do
    name=$(printf '%s' "$t" | tr 'A-Z' 'a-z')
    target="$dest/$name.svg"
    # An exact pack file for this typecode wins over the family
    # expansion even under --force.
    case "$exact_list" in
      *" $name "*) present=$((present + 1)); continue ;;
    esac
    if [ -e "$target" ] && [ "$force" -eq 0 ]; then
      present=$((present + 1))
      continue
    fi
    convert "$f" "$target"
    expanded=$((expanded + 1))
  done
done

echo "installed $copied pack icons -> $dest (black fills -> currentColor)"
if [ "$expanded" -gt 0 ] || [ "$present" -gt 0 ]; then
  echo "expanded family icons into $expanded per-typecode files ($present already present, left as-is)"
fi
if [ "$skipped" -gt 0 ]; then
  echo "skipped $skipped existing/unusable files:$skipped_list"
fi
if [ "$fixed" -gt 0 ]; then
  echo "note: $fixed installed icons still contain a fixed (non-black) fill colour, kept as-is; those parts won't follow altitude colouring"
fi
if [ "$force" -eq 0 ] && { [ "$skipped" -gt 0 ] || [ "$present" -gt 0 ]; }; then
  echo "re-run with --force to overwrite existing files"
fi
echo "reload the map page; no restart needed."
echo "note: ADS-B Radar pack is free with a backlink -- the map adds"
echo "the credit to its attribution line automatically."
