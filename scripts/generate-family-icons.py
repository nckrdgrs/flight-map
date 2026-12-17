#!/usr/bin/env python3
"""Generate exact per-typecode SVG icons for the known designators
that previously resolved only to a family/make alias file
(cessna.svg, b787.svg, ...). Item 15 of REFINEMENT_CHECKLIST.md.

Outlines are parametric silhouettes computed from each type's
real length/span/fuselage width and approximate wing position,
sweep and chord -- representative top-down shapes, NOT traces of
any existing artwork. Style matches the bundled pack contract:
nose up, viewBox 0 0 512 512, fill=currentColor, stroke=none,
lowercase <typecode>.svg, mode 644.

Usage: python3 scripts/generate-family-icons.py [--out DIR]
Default output: globalmap/assets/iconpack/ (relative to repo root,
or beside this script's parent). Re-running is idempotent.
"""
import argparse
import math
import os
import pathlib

# code: (name, length_m, span_m, fuselage_width_m, engines,
#        wing_root_frac, sweep_deg, root_chord_frac,
#        tip_chord_frac, tail_span_frac, tail_kind, prop_diameter_m)
# engines: [(span_fraction_of_half_span, nacelle_width_m), ...]
# tail_kind: conv | ttail | vtail | floats (DHC6 floatplane gear)
SPECS = {
    # Airbus A340 family (was a340.svg)
    "a342": ("Airbus A340-200", 59.4, 60.3, 5.6,
             [(0.32, 1.9), (0.62, 1.9)], 0.42, 30, 0.16, 0.05,
             0.34, "conv", 0),
    "a343": ("Airbus A340-300", 63.7, 60.3, 5.6,
             [(0.32, 1.9), (0.62, 1.9)], 0.42, 30, 0.15, 0.05,
             0.32, "conv", 0),
    "a345": ("Airbus A340-500", 67.9, 63.5, 5.6,
             [(0.32, 2.6), (0.62, 2.6)], 0.42, 31, 0.15, 0.05,
             0.32, "conv", 0),
    "a346": ("Airbus A340-600", 75.4, 63.5, 5.6,
             [(0.32, 2.6), (0.62, 2.6)], 0.42, 31, 0.14, 0.04,
             0.30, "conv", 0),
    # Boeing 767 / 787 families (was b767.svg / b787.svg)
    "b762": ("Boeing 767-200", 48.5, 47.6, 5.0,
             [(0.38, 2.4)], 0.42, 32, 0.18, 0.06, 0.34, "conv", 0),
    "b763": ("Boeing 767-300", 54.9, 47.6, 5.0,
             [(0.38, 2.4)], 0.42, 32, 0.16, 0.05, 0.32, "conv", 0),
    "b764": ("Boeing 767-400", 61.4, 51.9, 5.0,
             [(0.38, 2.5)], 0.42, 32, 0.15, 0.05, 0.31, "conv", 0),
    "b788": ("Boeing 787-8", 56.7, 60.1, 5.8,
             [(0.36, 2.8)], 0.42, 32, 0.16, 0.04, 0.32, "conv", 0),
    "b789": ("Boeing 787-9", 62.8, 60.1, 5.8,
             [(0.36, 2.8)], 0.42, 32, 0.15, 0.04, 0.30, "conv", 0),
    "b78x": ("Boeing 787-10", 68.3, 60.1, 5.8,
             [(0.36, 2.8)], 0.42, 32, 0.14, 0.04, 0.29, "conv", 0),
    # Military (was fighter.svg / heavyfreighter.svg)
    "av8b": ("McDonnell Douglas AV-8B Harrier II", 14.1, 9.3, 1.6,
             [], 0.36, 42, 0.30, 0.10, 0.42, "conv", 0),
    "gr4": ("Panavia Tornado GR4", 16.7, 13.9, 2.2,
            [], 0.44, 45, 0.34, 0.08, 0.36, "conv", 0),
    "c5": ("Lockheed C-5 Galaxy", 75.3, 67.9, 7.3,
           [(0.30, 2.6), (0.58, 2.6)], 0.40, 25, 0.15, 0.05,
           0.34, "ttail", 0),
    # Beechcraft (was beechcraft.svg)
    "b350": ("Beechcraft King Air 350", 14.2, 17.7, 1.5,
             [(0.34, 0.9)], 0.42, 4, 0.13, 0.07, 0.30, "ttail", 2.6),
    "be9l": ("Beechcraft King Air 90", 10.8, 15.3, 1.5,
             [(0.34, 0.9)], 0.42, 4, 0.14, 0.07, 0.32, "conv", 2.3),
    "be33": ("Beechcraft Debonair/Bonanza 33", 7.7, 10.0, 1.1,
             [], 0.40, 3, 0.16, 0.09, 0.34, "conv", 2.0),
    "be35": ("Beechcraft Bonanza 35 (V-tail)", 7.7, 10.0, 1.1,
             [], 0.40, 3, 0.16, 0.09, 0.38, "vtail", 2.0),
    "be36": ("Beechcraft Bonanza 36", 8.4, 10.2, 1.1,
             [], 0.40, 3, 0.15, 0.09, 0.33, "conv", 2.0),
    "be55": ("Beechcraft Baron 55", 8.5, 11.6, 1.2,
             [(0.36, 0.8)], 0.40, 4, 0.15, 0.08, 0.32, "conv", 1.9),
    "be58": ("Beechcraft Baron 58", 9.1, 11.5, 1.2,
             [(0.36, 0.8)], 0.40, 4, 0.14, 0.08, 0.32, "conv", 1.9),
    # Cessna singles (was cessna.svg); high wing, prop at nose
    "c150": ("Cessna 150", 7.3, 10.0, 1.0,
             [], 0.36, 2, 0.17, 0.10, 0.34, "conv", 1.7),
    "c152": ("Cessna 152", 7.3, 10.0, 1.0,
             [], 0.36, 2, 0.17, 0.10, 0.34, "conv", 1.7),
    "c162": ("Cessna 162 Skycatcher", 6.9, 9.1, 1.1,
             [], 0.36, 2, 0.16, 0.09, 0.34, "conv", 1.7),
    "c172": ("Cessna 172 Skyhawk", 8.3, 11.0, 1.1,
             [], 0.36, 2, 0.16, 0.09, 0.33, "conv", 1.9),
    "c175": ("Cessna 175 Skylark", 7.9, 11.0, 1.1,
             [], 0.36, 2, 0.16, 0.09, 0.33, "conv", 1.9),
    "c177": ("Cessna 177 Cardinal", 8.2, 10.8, 1.1,
             [], 0.36, 2, 0.15, 0.09, 0.33, "conv", 1.9),
    "c180": ("Cessna 180 Skywagon", 7.6, 11.0, 1.1,
             [], 0.36, 2, 0.16, 0.09, 0.33, "conv", 2.1),
    "c182": ("Cessna 182 Skylane", 8.8, 11.0, 1.1,
             [], 0.36, 2, 0.15, 0.09, 0.33, "conv", 2.1),
    "c185": ("Cessna 185 Skywagon", 7.8, 11.0, 1.1,
             [], 0.36, 2, 0.16, 0.09, 0.33, "conv", 2.1),
    "c206": ("Cessna 206 Stationair", 8.6, 11.0, 1.2,
             [], 0.36, 2, 0.15, 0.09, 0.33, "conv", 2.1),
    "c207": ("Cessna 207 Stationair", 9.7, 11.0, 1.2,
             [], 0.36, 2, 0.14, 0.08, 0.32, "conv", 2.1),
    "c210": ("Cessna 210 Centurion", 8.6, 11.6, 1.1,
             [], 0.38, 3, 0.15, 0.08, 0.32, "conv", 2.1),
    # de Havilland Canada (was dh8a.svg / amphibian.svg)
    "dh8b": ("de Havilland Canada Dash 8-200", 22.3, 25.9, 2.7,
             [(0.34, 1.1)], 0.40, 3, 0.13, 0.07, 0.30, "ttail", 3.9),
    "dh8c": ("de Havilland Canada Dash 8-300", 25.7, 27.4, 2.7,
             [(0.34, 1.1)], 0.40, 3, 0.12, 0.06, 0.30, "ttail", 3.9),
    "dh8d": ("de Havilland Canada Dash 8-400", 32.8, 28.4, 2.7,
             [(0.34, 1.2)], 0.40, 3, 0.11, 0.06, 0.29, "ttail", 4.1),
    "dhc6": ("de Havilland Canada DHC-6 Twin Otter", 15.8, 19.8, 1.7,
             [(0.32, 0.9)], 0.36, 2, 0.13, 0.08, 0.32, "floats", 2.6),
}


def make_svg(code, spec):
    (name, length, span, fw, engines, wfrac, sweep, rootc, tipc,
     tailfrac, tail, prop) = spec
    scale = 440 / max(length, span)
    L, S, cx = length * scale, span * scale, 256
    nose, tail_y, hw = 256 - L / 2, 256 + L / 2, fw * scale / 2
    wroot_y = nose + L * wfrac
    root_chord, tip_chord = L * rootc, L * tipc
    tip_x = cx + S / 2
    tip_le_y = wroot_y + math.tan(math.radians(sweep)) * (S / 2 - hw)
    tip_te_y = tip_le_y + tip_chord
    root_te_y = wroot_y + root_chord
    tspan = S * tailfrac
    t_le_y = tail_y - L * 0.13
    t_tip_le = t_le_y + math.tan(math.radians(30)) * (tspan / 2)
    if tail == "ttail":
        t_le_y = tail_y - L * 0.06
        t_tip_le = t_le_y + 6
    pts = [(cx, nose), (cx + hw * 0.55, nose + L * 0.035),
           (cx + hw, nose + L * 0.13), (cx + hw, wroot_y),
           (tip_x, tip_le_y), (tip_x, tip_te_y),
           (cx + hw, root_te_y), (cx + hw * 0.92, t_le_y),
           (cx + tspan / 2, t_tip_le),
           (cx + tspan / 2, t_tip_le + L * 0.045),
           (cx + hw * 0.45, tail_y - L * 0.02),
           (cx + hw * 0.30, tail_y), (cx, tail_y)]
    if tail == "vtail":
        # V-tail from above: two angled surfaces, notched trailing
        # edge instead of a straight tailplane.
        pts[8] = (cx + tspan / 2, t_tip_le)
        pts[9] = (cx + tspan / 2 - L * 0.03, t_tip_le + L * 0.075)
        pts[10] = (cx + hw * 0.40, tail_y - L * 0.055)
    left = [(2 * cx - x, y) for x, y in reversed(pts[:-1])]
    parts = ['<path d="M' + " L".join(
        "%.1f,%.1f" % (x, y) for x, y in pts + left) + ' Z"/>']
    for frac, size in engines:
        for sgn in (1, -1):
            ex = cx + sgn * frac * S / 2
            le_at = wroot_y + math.tan(math.radians(sweep)) * max(
                0, abs(ex - cx) - hw)
            ew, el = size * scale / 2, size * scale * 1.9
            ey = le_at - el * 0.28
            parts.append(
                '<ellipse cx="%.1f" cy="%.1f" rx="%.1f" ry="%.1f"/>'
                % (ex, ey, ew, el / 2))
            if prop:
                pw, py = prop * scale / 2, ey - el / 2
                parts.append(
                    '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f '
                    'L%.1f,%.1f Z"/>'
                    % (ex - pw, py, ex + pw, py, ex + pw, py + 7,
                       ex - pw, py + 7))
    if prop and not engines:
        pw, py = prop * scale / 2, nose - 4
        parts.append(
            '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f L%.1f,%.1f Z"/>'
            % (cx - pw, py, cx + pw, py, cx + pw, py + 7,
               cx - pw, py + 7))
    if tail == "ttail":
        parts.append(
            '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f L%.1f,%.1f Z"/>'
            % (cx - 5, tail_y - L * 0.16, cx + 5, tail_y - L * 0.16,
               cx + 5, tail_y, cx - 5, tail_y))
    if tail == "floats":
        # Twin floats on struts, the Twin Otter's usual gear.
        for sgn in (1, -1):
            fx = cx + sgn * (hw + 0.55 * scale)
            fy0, fy1 = nose + L * 0.18, nose + L * 0.72
            parts.append(
                '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f '
                'L%.1f,%.1f Z"/>'
                % (fx - 6, fy0 + 14, fx, fy0, fx + 6, fy0 + 14,
                   fx + 6, fy1))
            parts.append(
                '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f '
                'L%.1f,%.1f Z"/>'
                % (fx - 6, fy1, fx + 6, fy1, fx, fy1 + 14,
                   fx - 6, fy1))
    return ('<svg xmlns="http://www.w3.org/2000/svg" '
            'viewBox="0 0 512 512">\n'
            '  <title>%s (%s) top-down silhouette</title>\n'
            '  <!-- Parametric outline from real dimensions '
            '(length %.1f m, span %.1f m); representative shape, '
            'not a trace. Generated by '
            'scripts/generate-family-icons.py. -->\n'
            '  <g fill="currentColor" stroke="none">\n    %s\n'
            '  </g>\n</svg>\n'
            % (name, code.upper(), length, span,
               "\n    ".join(parts)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_out = (pathlib.Path(__file__).resolve().parent.parent
                   / "globalmap" / "assets" / "iconpack")
    parser.add_argument("--out", default=str(default_out))
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for code in sorted(SPECS):
        path = os.path.join(args.out, code + ".svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(make_svg(code, SPECS[code]))
        os.chmod(path, 0o644)
        print("wrote", path)
    print("%d icons" % len(SPECS))


if __name__ == "__main__":
    main()
