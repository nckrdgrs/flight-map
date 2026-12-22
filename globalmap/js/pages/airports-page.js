"use strict";
/* global getJSON, el, note, section, table, fmtCount, fmtWhen, fmtDay,
   pageFilters, aircraftLink, HOURS, columnChart */

(() => {
/* ---------- Airports: arrivals, departures and go-arounds ---------- */
const KINDS = {arrival: "Arrival", departure: "Departure"};

function dayField(day, {first, last}, href) {
  return el("label", {class: "choice"}, "Day ",
    el("input", {type: "date", value: day, min: first, max: last,
                 on: {change: ev => {
                   // Typing a year passes through years like 0002.
                   if (ev.target.value && ev.target.validity.valid)
                     location.assign(href({day: ev.target.value}));
                 }}}));
}
function airportList(data, chosen, href) {
  return section("Airports", table([
    {title: "Airport", cell: row => el("a", {
      href: href({airport: row.ident}), text: row.name || row.ident,
      "aria-current": row.ident === chosen ? "true" : null})},
    {title: "Code", cell: row => row.ident},
    {title: "Arrivals", cell: row => fmtCount(row.arrivals)},
    {title: "Departures", cell: row => fmtCount(row.departures)},
    {title: "Go-arounds", cell: row => fmtCount(row.go_arounds)},
  ], data.airports),
  chosen ? el("p", null, el("a", {href: href({airport: ""}),
                                  text: "Show all airports"})) : null);
}
function byHour({arrivals, departures}) {
  const chart = (title, values) => el("div", null, el("h3", {text: title}),
    values.some(Boolean)
      ? columnChart(values, {labels: HOURS, unit: "aircraft", every: 6})
      : note("None."));
  return section("By hour", el("div", {class: "columns pairs"},
    chart("Arrivals", arrivals), chart("Departures", departures)));
}
function movementTable(rows, names, withKind) {
  return table([
    {title: "Time", cell: row => fmtWhen(row.ts)},
    withKind ? {title: "Movement", cell: row => KINDS[row.kind]} : null,
    {title: "Aircraft", cell: aircraftLink},
    {title: "Type", cell: row => row.t || "—"},
    {title: "Airport", cell: row => names.get(row.airport) || row.airport},
  ].filter(Boolean), rows);
}
async function renderAirports() {
  const {bar, href} = pageFilters([]);
  const chosen = new URLSearchParams(location.search).get("airport");
  const [data, range] = await Promise.all([
    getJSON("/api/airport-movements" + location.search), getJSON("/api/report-days")]);
  bar.append(dayField(data.day, range, href));
  const head = [el("h1", {text: "Airports, " + fmtDay(data.day)}),
    note("Arrivals, departures and go-arounds within " + data.nearby_radius_nm +
         " nm of your receiver."),
    data.enabled ? null : note("Airports are off (AIRPORTS_ENABLE)."),
    data.receiver_set ? null : note("Set READSB_LAT and READSB_LON in .env."),
    bar].filter(Boolean);
  const about = note("Inferred from positions and pressure altitude. Low traffic out of " +
    "reception is missed. An arrival is listed once the aircraft has left again or has " +
    "sent nothing for five minutes.");
  if (!data.airports.length) return [...head, note("No movement recorded on this day."), about];
  const names = new Map(data.airports.map(a => [a.ident, a.name]));
  const goArounds = data.items.filter(row => row.kind === "go-around");
  const log = data.items.filter(row => row.kind !== "go-around");
  return [...head, airportList(data, chosen, href), byHour(data.hours),
    section("Go-arounds", goArounds.length ? movementTable(goArounds, names)
      : note("None seen.")),
    section("Arrivals and departures",
      data.total > data.items.length
        ? note("Only the latest " + fmtCount(log.length) + " are listed.") : null,
      log.length ? movementTable(log, names, true) : note("None seen.")),
    about];
}

Object.assign(globalThis, {
  renderAirports,
});
})();
