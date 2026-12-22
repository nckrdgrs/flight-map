"use strict";
/* global getJSON, el, note, section, tiles, table, keyBars, fmtCount, fmtWhen,
   fmtDate, aircraftLink */

(() => {
/* ---------- Vehicles: what the other pages leave out ---------- */
async function renderVehicles() {
  const data = await getJSON("/api/vehicles");
  const head = [el("h1", {text: "Ground vehicles"}),
                note("Airport vehicles and fixed obstacles that send a position. " +
                     "The other pages count aircraft only.")];
  if (!data.total) return [...head, note("No ground vehicle recorded yet.")];
  const more = data.total - data.items.length;
  return [...head,
    tiles([
      {label: "Vehicles seen", value: fmtCount(data.total)},
      {label: "On the map now", value: fmtCount(data.live)},
      {label: "Airports", value: data.airports_enabled
        ? fmtCount(data.distinct_airports) : "—"},
      ...Object.entries(data.kinds).map(([label, n]) => ({label, value: fmtCount(n)})),
    ]),
    section("Where they are", el("div", {class: "columns pairs"},
      el("div", null, el("h3", {text: "Airports"}), data.airports_enabled
        ? keyBars(data.top_airports) : note("Airports are off (AIRPORTS_ENABLE).")),
      el("div", null, el("h3", {text: "Countries"}), keyBars(data.top_countries)))),
    section("Last seen", table([
      {title: "Vehicle", cell: aircraftLink},
      {title: "Kind", cell: row => row.kind},
      {title: "Airport", cell: row => row.airport || "—"},
      {title: "Country", cell: row => row.country || "—"},
      {title: "Visits", cell: row => fmtCount(row.visits)},
      {title: "Last seen", cell: row => row.live ? "on the map now"
        : fmtDate(row.last_ts) + ", " + fmtWhen(row.last_ts)},
    ], data.items), more > 0 ? note("and " + fmtCount(more) + " more") : null),
  ];
}

Object.assign(globalThis, {
  renderVehicles,
});
})();
