# Sources and enrichment

Position sources beyond the local receiver, what feeding unlocks, and lookup credits. Back to the [README](../README.md).

## Extra sources

All extra sources are off by default; enable them in `.env` and
restart globalmap (`docker compose up -d globalmap`).

- **ADSBHub** (`ADSBHUB_ENABLE=true`): the reciprocal aggregated
  SBS stream from `data.adsbhub.org:5002`. This only works after
  you have an ADSBHub account, are sharing at least one station
  (the `adsbhub` compose profile below feeds your data *to*
  ADSBHub), and your public IP is whitelisted on your account.
  The profile and this toggle are separate halves: the profile
  shares, the toggle receives.
- **adsb.lol** (`ADSB_LOL_ENABLE=true`): viewport queries against
  the adsb.lol API. Without a key the anonymous limit is
  500 requests/day, so polling is deliberately slow; set
  `ADSB_LOL_API_KEY` (feeder key) for a higher limit and faster
  polling. ODbL terms apply (attribution + share-alike).
- **airplanes.live** (`AIRPLANES_LIVE_ENABLE=true`): viewport
  queries against the airplanes.live API. It may return 403 until
  your feeder access is approved; the source then shows as errored
  in `/api/health`, harmlessly. Non-commercial terms apply.

## What feeding unlocks (checked 2026-12-14)

| Source | What feeding unlocks | Refresh | Terms |
|---|---|---|---|
| adsb.fi `/v2/snapshot` | Every aircraft in their network, one JSON response | 2x/minute, 1 req/30 s | Personal, non-commercial, attribution. Access is by feeder IP. |
| ADSBHub aggregated feed | Continuous SBS (30003-format) TCP stream of all members' data | Real time | Their terms allow publishing/commercial use. Access is IP-whitelisted; you must share at least one station. |
| adsb.lol API | Feeder key: 7,200 req/day (vs 500 anonymous); feeder re-api has an "all" query (experimental) | Per request | ODbL 1.0: attribution + share-alike for derived databases. |
| airplanes.live API | Feeder-only API access (point/radius queries) | Per request | Non-commercial; key by approval. |
| FlyItalyADSB API | Feeders get Pro limits free: up to 1000 km radius per request, 300 req/min, 10M/month, 90-day tracks | Per request, ~0.8 s freshness | CC BY-SA 4.0, commercial use allowed with attribution + share-alike. ~3,200 direct receivers, but merges ADSBHub/OGN and exchanges data with adsb.lol. |
| Airframes API | Feeder Pro free if a station feeds 20+ days in a rolling 30: 50,000 req/day, 90-day history, WebSocket 2 connections at 20 msg/s (filtered; full firehose is Enterprise). Own stations stream free on any plan. | REST + stream | Datalink only (ACARS/VDL2/HFDL/SATCOM/AIS, 876 active stations). Does **not** ingest ADS-B/UAT — that goes to partner networks. Needs a separate VHF/HF receiver; one RTL-SDR cannot do 1090 MHz and VHF at once. Bulk redistribution/commercial use needs a plan that allows it. |

### Which network has the most coverage?

Raw network size (Nov–Dec 2026 figures): Flightradar24 ~58,000
receivers plus satellite/FLARM/FAA data; FlightAware ~45,800 sites
in 200 countries plus government/radar sources; ADS-B Exchange
25,000+ receivers; adsb.lol 12,802 connections (connections, not
necessarily unique receivers); OpenSky 7,000+ registered receivers
(2025); adsb.fi 6,700+ feeders; FlyItalyADSB ~3,200 direct
receivers; airplanes.live publishes no count; Airframes 876
datalink stations (not comparable — different signals).

But feeder access is the real question. FR24 and FlightAware feeders
get a premium *viewing* account, not data for your own map: FR24's
Contributor plan explicitly excludes API access, and FlightAware
feeders get only a $10/month AeroAPI usage credit (per-query flight
status, not a global position feed). ADS-B Exchange feeders get an
ad-free map; its API is paid ($10/month Community tier, enterprise
streaming above that). Scraping FR24 is also out: its terms ban
automated scraping and its API bans redistribution/backfill.

So the most coverage you can actually pull into your own map for
free is the **union of the community networks** — feed all of them
from the one decoder and merge, which is what this package does.

### Notes that matter

- **"Global" is not complete.** Coverage follows receiver density:
  strong over North America/Europe, thin over oceans, poles, and
  remote regions. No community feed includes satellite ADS-B. MLAT
  positions only exist where several receivers hear the same aircraft.
- **Licensing follows the source.** This is a personal map. If it
  ever goes public or commercial, adsb.fi/airplanes.live data cannot
  be the base layer; FlyItalyADSB (CC BY-SA), adsb.lol (ODbL), and
  ADSBHub terms are the permissive ones. Keep the attribution line.
- **Snapshot staleness:** adsb.fi data can be up to ~30 s old
  (~4 nm at jet speed). Local aircraft are near-real-time and drawn
  red on the global map; the rest update every 5 s in the browser.
- **Enrichment:** registration/type come with the v2 payloads when
  the source has them. Origin/destination/schedules are not in
  ADS-B; that layer is licensed data or stale callsign-route tables.

## Enrichment credits/licensing

- **Photos:** aircraft photos come from Planespotters and are
  cached locally for personal use (see [Photo cache](icons-and-photos.md#photo-cache)); keep
  the photographer/Planespotters credit and photo-page link shown
  with each photo and respect their terms.
- **Routes:** origin/destination lookup (adsbdb) is best-effort and
  can be stale or wrong; treat it as a hint, not ground truth.
- **Airline names:** the report pages ask adsbdb.com once per airline
  code and keep the answer in `history.db`; a code without a name is
  tried again after 30 days. Only the 3-letter code (such as `EZY`) is
  sent. `OPERATOR_LOOKUP_ENABLE=false` turns it off and shows codes.
- **METAR:** weather data from aviationweather.gov (NOAA), gated by
  `METAR_ENABLE`.
- **Airports:** OurAirports data, released to the public domain
  with no accuracy/fitness guarantee; fetched at runtime and
  cached locally in per-type files under
  `data/globalmap/airports/`, not committed
  to this repo. Attribution is shown on the map.
- **Plane-Alert:** interesting-aircraft list from
  SDR-Enthusiasts plane-alert-db, © its contributors, made
  available under the Open Database License (ODbL 1.0), contents
  under the Database Contents License. Fetched at runtime and
  cached locally, not redistributed with this repo; keep the
  attribution line. Image links are experimental upstream and
  credit belongs to the image hosts/photographers.
- **Airframes:** `AIRFRAMES_API_KEY` is optional and defensive —
  enrichment only, never a position source, and the map works
  without it.
