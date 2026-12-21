# Leaflet 1.9.4 (vendored)

Unmodified copy of `dist/leaflet.js`, `dist/leaflet.css` and
`dist/images/` from the npm package `leaflet@1.9.4`
(https://registry.npmjs.org/leaflet/-/leaflet-1.9.4.tgz), plus its
BSD-2-Clause `LICENSE`. Served at `/leaflet/`, so the map loads with
no internet access.

`index.html` keeps the SRI hashes; `tests/test_frontend_split.py`
checks that these files still match them.

To upgrade: replace the files from the new package, update the
`integrity` attributes in `index.html`, and run the tests.
