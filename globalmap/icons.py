"""Aircraft icon tables (type -> category/icon), custom icon
resolution and the /api/icons manifest."""
import json
import os
import re
from pathlib import Path

import config


ICON_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


# ---------------------------------------------------------------- icons
ICON_CATEGORIES = ["widebody", "narrowbody", "regional", "turboprop",
                   "bizjet", "ga", "helicopter", "military", "glider",
                   "default", "fallback"]
ICON_SIZES = {"widebody": 36, "narrowbody": 30, "regional": 28,
              "turboprop": 28, "bizjet": 28, "ga": 24, "helicopter": 24,
              "military": 30, "glider": 28, "default": 28, "fallback": 24}
BUILTIN_ICONS_DIR = str(Path(__file__).parent / "assets" / "iconpack")

_TYPE_CATEGORY_GROUPS = {
    "widebody": "B741 B742 B743 B744 B748 B762 B763 B764 B772 B773 B77L "
                "B77W B788 B789 B78X A306 A310 A332 A333 A338 A339 A342 "
                "A343 A345 A346 A359 A35K A388 MD11 L101 IL96",
    "narrowbody": "A19N A20N A21N A318 A319 A320 A321 A220 BCS1 BCS3 "
                  "B731 B732 B733 B734 B735 B736 B737 B738 B739 B37M "
                  "B38M B39M B3XM B712 MD81 MD82 MD83 MD88 MD90",
    "regional": "E135 E145 E170 E175 E190 E195 E75L E75S CRJ1 CRJ2 "
                "CRJ7 CRJ9 CRJX RJ85 RJ1H F70 F100",
    "turboprop": "AT43 AT45 AT72 AT73 AT75 AT76 DH8A DH8B DH8C DH8D "
                 "SF34 B190 BE20 B350 BE9L PC12 C208 L410 SW4 DHC6",
    "bizjet": "GLF2 GLF3 GLF4 GLF5 GLF6 GLEX GL7T FA10 FA20 FA50 FA7X "
              "FA8X F900 CL30 CL35 CL60 C25A C25B C25C C500 C510 C525 "
              "C550 C560 C56X C650 C680 C68A C750 C700 E50P E55P LJ35 "
              "LJ45 LJ60 LJ75 H25B BE40 GALX",
    "ga": "C150 C152 C162 C172 C175 C177 C180 C182 C185 C206 C207 C210 "
          "PA18 PA22 PA24 PA28 PA30 PA32 PA34 PA44 PA46 SR20 SR22 DA20 "
          "DA40 DA42 DA62 DR40 P28A P28B BE33 BE35 BE36 BE55 BE58 "
          "M20P M20T RV7 RV8 RV10 AA5 DV20",
    "helicopter": "EC20 EC25 EC30 EC35 EC45 EC55 EC75 H125 H130 H135 "
                  "H145 H155 H160 H175 H215 H225 H500 H60 UH1 UH60 "
                  "B06 B407 B412 B429 R22 R44 R66 AW09 AW109 AW119 "
                  "AW139 AW169 AW189 S61 S64 S76 S92 MD52 MD60 AS50 "
                  "AS55 AS65 BK17",
    "military": "F14 F15 F16 F18 F22 F35 F4 F5 A10 A4 B1 B2 B52 C17 "
                "C5 C130 C30J K35R KC10 KC46 E2 E3 E6 P3 P8 U2 T38 "
                "T6 AV8B EUFI RFAL GR4 TOR C295 C27J A400",
    "glider": "GLID ASW20 ASW24 ASW27 ASW28 ASG29 ASK13 ASK21 DG40 "
              "DG80 LS4 LS6 LS8 SZD9 SZD50 VENT DISC NIMB ARC",
}
TYPE_CATEGORY = {t: cat for cat, types in _TYPE_CATEGORY_GROUPS.items()
                 for t in types.split()}
# Ordered prefix fallbacks (specific before generic). Exact designators
# above always win, so e.g. C172 (ga) beats any C17-ish prefix.
TYPE_PREFIXES = [
    ("B77", "widebody"), ("B78", "widebody"), ("B74", "widebody"),
    ("B76", "widebody"), ("A35", "widebody"), ("A33", "widebody"),
    ("A34", "widebody"), ("A38", "widebody"), ("A30", "widebody"),
    ("A20N", "narrowbody"), ("A21N", "narrowbody"),
    ("A31", "narrowbody"), ("A32", "narrowbody"),
    ("B73", "narrowbody"), ("B38", "narrowbody"), ("B39", "narrowbody"),
    ("BCS", "narrowbody"),
    ("E17", "regional"), ("E19", "regional"), ("E14", "regional"),
    ("CRJ", "regional"),
    ("AT7", "turboprop"), ("AT4", "turboprop"), ("DH8", "turboprop"),
    ("GLF", "bizjet"), ("FA7", "bizjet"), ("FA8", "bizjet"),
    ("CL6", "bizjet"), ("C56", "bizjet"), ("C68", "bizjet"),
    ("C25", "bizjet"), ("LJ", "bizjet"),
    ("EC", "helicopter"), ("H14", "helicopter"), ("H13", "helicopter"),
    ("AW1", "helicopter"), ("UH", "helicopter"), ("R44", "helicopter"),
    ("ASW", "glider"), ("ASG", "glider"), ("ASK", "glider"),
    ("SZD", "glider"), ("GLID", "glider"),
    ("C13", "military"), ("F15", "military"), ("F16", "military"),
    ("F18", "military"), ("F22", "military"), ("F35", "military"),
    ("SR2", "ga"), ("DA4", "ga"), ("PA28", "ga"), ("PA32", "ga"),
    ("C15", "ga"), ("C18", "ga"), ("C20", "ga"),
]

# Icon-pack aliases: third-party packs (e.g. the free ADS-B Radar set)
# name files by family/make (a320.svg, b737.svg, cessna.svg, ...) or by
# ADS-B emitter category (a3.svg, b1.svg, ...). If such a file is in the
# custom icons dir it is mapped to these type designators automatically;
# icons.json and exact type files (b738.svg) still win. Category files
# are matched in the frontend against ac.category.
ICON_PACK_ALIASES = {
    "a320": "A318 A319 A320 A321 A19N A20N A21N",
    "a330": "A332 A333 A338 A339",
    "a340": "A342 A343 A345 A346",
    "a380": "A388",
    "b737": "B731 B732 B733 B734 B735 B736 B737 B738 B739 B37M B38M "
            "B39M B3XM",
    "b747": "B741 B742 B743 B744 B748",
    "b767": "B762 B763 B764",
    "b777": "B772 B773 B77L B77W",
    "b787": "B788 B789 B78X",
    "md11": "MD11",
    "c130": "C130 C30J",
    "dh8a": "DH8A DH8B DH8C DH8D",
    "e195": "E190 E195",
    "erj": "E135 E145",
    "crjx": "CRJ1 CRJ2 CRJ7 CRJ9 CRJX",
    "f100": "F70 F100",
    "glf5": "GLF2 GLF3 GLF4 GLF5 GLF6 GLEX GL7T",
    "fa7x": "FA7X FA8X F900 FA50",
    "learjet": "LJ35 LJ45 LJ60 LJ75",
    "cessna": "C150 C152 C162 C172 C175 C177 C180 C182 C185 C206 C207 "
              "C210",
    "beechcraft": "BE33 BE35 BE36 BE55 BE58 BE20 B350 BE9L BE40",
    "fighter": "F14 F15 F16 F18 F22 F35 F4 F5 A10 A4 AV8B EUFI RFAL "
               "GR4 TOR",
    "heavyfreighter": "C5 C17 A400 AN12 AN22 AN24 AN26 AN72 AN124",
    "amphibian": "DHC2 DHC3 DHC6",
    "tiltrotorcraft": "V22",
}


def category_for_type(type_code, dbflags=None):
    """Icon category for an ICAO type designator (ac.t)."""
    t = str(type_code or "").strip().upper()
    if t in TYPE_CATEGORY:
        return TYPE_CATEGORY[t]
    if t:
        for prefix, cat in TYPE_PREFIXES:
            if t.startswith(prefix):
                return cat
    if isinstance(dbflags, int) and dbflags & 1:
        return "military"
    return "fallback"


def custom_icons_dir():
    if os.path.isdir(config.CUSTOM_ICONS_DIR):
        return config.CUSTOM_ICONS_DIR
    fallback = os.path.join(os.path.dirname(os.path.abspath(config.HISTORY_DB)),
                            "icons")
    return fallback if os.path.isdir(fallback) else config.CUSTOM_ICONS_DIR


def _sanitize_icon_name(name):
    name = str(name or "").strip().lower()
    return name if ICON_NAME_RE.match(name) else None


def resolve_icon(name, custom_dir=None, builtin_dir=None):
    """Path for an icon name: user override first, then builtin."""
    name = _sanitize_icon_name(name)
    if not name:
        return None
    for directory in (custom_dir if custom_dir is not None
                      else custom_icons_dir(),
                      builtin_dir if builtin_dir is not None
                      else BUILTIN_ICONS_DIR):
        path = os.path.join(directory, name + ".svg")
        # Belt and braces: resolved path must stay inside the directory.
        if os.path.isfile(path) and os.path.abspath(path).startswith(
                os.path.abspath(directory) + os.sep):
            return path
    return None


def _custom_icon_names(custom_dir):
    try:
        return sorted(f[:-4] for f in os.listdir(custom_dir)
                      if f.endswith(".svg")
                      and _sanitize_icon_name(f[:-4]))
    except OSError:
        return []


def _custom_type_map(custom_dir):
    """icons.json flat mapping {"B738": "myfile"} (or {"types": {...}})."""
    try:
        with open(os.path.join(custom_dir, "icons.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("types"), dict):
        data = data["types"]
    if not isinstance(data, dict):
        return {}
    out = {}
    for key, value in data.items():
        name = _sanitize_icon_name(value)
        if name and isinstance(key, str) and key.strip():
            out[key.strip().upper()] = name
    return out


def icons_manifest(custom_dir=None):
    """Per-typecode icon manifest.

    Icon rule (README "user icons always win"): an icons.json
    mapping to a USER file wins, then exact user
    <typecode>.svg, then a user family/make alias file
    (cessna.svg etc.), then an icons.json mapping to a bundled
    file, then bundled assets/iconpack/<typecode>.svg, then a
    bundled family alias, else fallback.svg (user fallback
    overrides bundled). `typecodes`
    lists every known designator (for the legend); files for
    unlisted codes work too and are added.
    """
    custom_dir = custom_icons_dir() if custom_dir is None else custom_dir
    custom = _custom_icon_names(custom_dir)
    custom_set = set(custom)
    bundled = _custom_icon_names(BUILTIN_ICONS_DIR)
    bundled_set = set(bundled)
    type_map = _custom_type_map(custom_dir)
    # icons.json keys are designators too: a mapping for an
    # unlisted type (QQQQ -> myplane) otherwise never entered
    # `types`, so the map and coverage both showed fallback
    # despite the user's explicit mapping.
    typecodes = sorted(set(TYPE_CATEGORY) | set(type_map) |
                       {n.upper() for n in custom + bundled
                        if n not in ICON_CATEGORIES})
    # Resolution per the docstring above: every user source
    # (icons.json->user file, exact user, user family) beats
    # every bundled source (icons.json->bundled, exact bundled,
    # bundled family), else fallback.
    alias_for = {}
    for family, codes in ICON_PACK_ALIASES.items():
        for code in codes.split():
            alias_for.setdefault(code, family)
    types = {}
    for t in typecodes:
        low = t.lower()
        family = alias_for.get(t)
        mapped = type_map.get(t)
        if mapped and mapped in custom_set:
            types[t] = mapped          # icons.json -> user file
        elif low in custom_set:
            # Exact user file beats an icons.json mapping to a
            # BUNDLED file and the bundled exact icon alike:
            # "user icons always win" (README).
            types[t] = low
        elif family and family in custom_set:
            # User family file (cessna.svg) beats bundled
            # sources for the same reason.
            types[t] = family
        elif mapped and mapped in bundled_set:
            types[t] = mapped          # icons.json -> bundled
        elif low in bundled_set:
            types[t] = low             # exact bundled (incl. generated)
        elif family and family in bundled_set:
            types[t] = family
        else:
            types[t] = "fallback"
    sizes = {"fallback": ICON_SIZES["fallback"]}
    for t in typecodes:
        cat = TYPE_CATEGORY.get(t)
        if cat:
            sizes[t.lower()] = ICON_SIZES.get(cat, 28)
    return {"categories": ICON_CATEGORIES, "sizes": sizes,
            "typecodes": typecodes, "types": types,
            # Types an icons.json mapping deliberately covers
            # (icon coverage counts these exact, not family).
            "mapped_types": sorted(
                t for t in typecodes
                if type_map.get(t) and type_map[t] == types[t]
                and types[t] != "fallback"),
            "classes": dict(TYPE_CATEGORY),
            "custom": custom,
            "bundled": bundled,
            # Bundled ADS-B Radar pack licence: free with a backlink;
            # attribution always applies now the pack ships.
            "attribution": "Icons: ADS-B Radar (adsb-radar.com)"}
