# Photos and plane icons

The photo cache and custom per-type plane icons. Back to the [README](../README.md).

## Photo cache

With `PHOTO_CACHE_ENABLE=true` (the default), the first time you
open an aircraft detail panel globalmap downloads the Planespotters
thumbnail once and stores it under `data/globalmap/photos/`
(mounted at `/data/photos`), with a small JSON sidecar holding the
photographer, photo-page link, and fetch time. Later views serve
the local copy (`/api/photo/<hex>/image`, browser-cacheable with
ETag) instead of pulling from Planespotters every time. This is a
personal-use cache: the photographer credit and link stay in the
detail panel, metadata is revalidated after `PHOTO_CACHE_TTL_H` hours
(default 24, the Planespotters caching allowance) and the image is
re-downloaded only if the photo changed, and "no photo" answers are
cached for the same TTL so the API is not hammered. The cache is
capped at `PHOTO_CACHE_MAX_MB` (default 512) with oldest-first
eviction; count/size show in the Stats panel and `/api/stats`. If
the download or the cache directory fails, the detail panel falls back to
the remote Planespotters thumbnail as before. Same ownership rule
as history: the directory must be writable by uid/gid 65534
(`sudo chown -R 65534:65534 data/globalmap`). Clear it any time
with `rm data/globalmap/photos/*`; set `PHOTO_CACHE_ENABLE=false`
to always hot-link.

## Custom plane icons

One icon per aircraft type. An aircraft with ICAO type designator
`B738` uses `b738.svg` from your icons folder if present, else
the bundled pack in `globalmap/assets/iconpack/`
(541 files), else `fallback.svg` (bundled; drop your own
`fallback.svg` in the icons folder to override it). User icons
always win over bundled ones: an exact user file first, then a
user family file (below), then the bundled exact icon. An
`icons.json` in the icons folder (`{"B738": "myfile"}`) overrides
the mapping for a typecode when `myfile.svg` exists. All 276 typecodes known to the map
now have an exact bundled icon: the 36 that previously resolved
only to a family/make file (`a342`–`a346`, `av8b`, `b350`,
`b762`–`b764`, `b788`/`b789`/`b78x`, `be33`/`be35`/`be36`/
`be55`/`be58`/`be9l`, `c150`/`c152`/`c162`/`c172`/`c175`/`c177`/
`c180`/`c182`/`c185`/`c206`/`c207`/`c210`, `c5`, `dh8b`/`dh8c`/
`dh8d`, `dhc6`, `gr4`) were generated parametrically from each
type's real length/span and approximate wing geometry by
`scripts/generate-family-icons.py` — representative top-down
silhouettes (nose up, `viewBox="0 0 512 512"`,
`fill="currentColor"`, `stroke="none"`), not traces of any
existing artwork. Family/make files (`cessna.svg`, `b787.svg`,
...) still cover variant typecodes for user packs, and files
for codes outside the known list work too. Remaining fallback
count among known types: 0 (family-only: 0). Icon size still varies by aircraft
class (widebodies larger, GA/helicopters smaller), and altitude
colour, the local-receiver ring, military magenta, and emergency
pulse still apply on top. Category files (`widebody.svg` etc.)
are not selected — icons are per typecode/family only.

The icons folder is `data/globalmap/icons/` by default (create it
if needed, no restart required — reload the map page). It is its
own read-only mount in compose (`/data/icons`), so it can live
anywhere: set `ICONS_DIR` in `.env` to relocate it. Default is
`$FLIGHT_MAP_STORE/data/globalmap/icons`.

The **Legend** section in the right Info panel lists every known
typecode grouped by class, showing its icon marked (custom) or
(bundled) (or "(fallback)" if you remove files), coverage
counts over the 276 known typecodes, and the
altitude/military/emergency colour key. It has a filter box —
type `B73` to see the 737 family, for example.

Convention: `viewBox="0 0 24 24"`, nose pointing up (the map
rotates by track), and `fill="currentColor"` on the silhouette —
the map sets CSS `color` on the marker to the altitude/military/
emergency colour. A literal `{{color}}` token in the SVG is also
substituted with that colour if you prefer. Only use SVGs you
trust: they are inlined into the page (scripts, event handlers,
`<style>` and external references are stripped by the sanitizer,
and direct `/icons/...` serving sends a sandbox CSP).
The typecode/icon mapping is served at `/api/icons`; individual
files at `/icons/<name>.svg`. Custom icons are git-ignored along
with the rest of `data/globalmap/`.

Third-party packs named by family or make — e.g. the free
[ADS-B Radar](https://www.adsb-radar.com/help/icons.html) set
(`a320.svg`, `b737.svg`, `cessna.svg`, ...) — are matched to
their variant typecodes automatically when dropped in the icons
folder (`cessna.svg` covers C172 etc. and, as a user file, wins
over the bundled exact `c172.svg`), but pack SVGs usually
use a fixed black fill instead of `currentColor`, so altitude
colouring would not apply. Install a pack with the helper
instead of copying it by hand:

```sh
sh scripts/install-icon-pack.sh <pack-dir>
```

It copies the pack into the icons folder (honouring `ICONS_DIR`,
else `FLIGHT_MAP_STORE`; an explicit destination can be given as a
second argument), expands each known family file into per-typecode
files (`b737.svg` → `b731.svg` … `b738.svg`, `b38m.svg`, …;
`a320.svg` → `a318.svg` … `a21n.svg`; `cessna.svg` → `c150.svg` …
`c210.svg`; 25 families, 126 typecodes in all), and converts black
fills/strokes (`#000000`, `#000`, `black`, `rgb(0,0,0)`, attribute
or `style=` form) to `currentColor`. Other colours are kept as-is
and reported. An exact typecode file in the pack always beats a
family expansion, and existing files in the icons folder are never
overwritten unless you pass `--force` (use that after updating the
pack itself). The ADS-B Radar pack is free for personal/commercial
use with a backlink; when pack files are present the map adds that
credit to its attribution line automatically.
