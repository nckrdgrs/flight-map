"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, barList, keyBars,
   fmtCount, fmtDate, aircraftUrl, aircraftLink, columnChart */

(() => {
/* ---------- Stats: everything since recording began ---------- */
const MOST_SEEN = 5;
const COL_AIRCRAFT = {title: "Aircraft", cell: aircraftLink};
const COL_REG = {title: "Registration", cell: row => row.r || "—"};
const COL_TYPE = {title: "Type", cell: row => row.t || "—"};

function statTiles(data) {
  const latest = data.new_per_day[data.new_per_day.length - 1];
  return tiles([
    {label: "Aircraft seen", value: fmtCount(data.total),
     sub: "since " + fmtDate(data.since)},
    {label: "New today", value: fmtCount(latest.n)},
    {label: "Types", value: fmtCount(data.distinct.types)},
    {label: "Operators", value: fmtCount(data.distinct.operators)},
    {label: "Countries", value: fmtCount(data.distinct.countries)},
  ]);
}
function topLists(data) {
  const list = (title, bars) => el("div", null, el("h3", {text: title}), bars);
  return section("Most common", el("div", {class: "columns pairs"},
    list("Airframes, by visits", barList(data.top_airframes.map(row => ({
      label: [row.r || row.flight || row.hex, row.t].filter(Boolean).join(" · "),
      n: row.visits, href: aircraftUrl(row)})))),
    list("Types, by aircraft", keyBars(data.top_types.map(e =>
      ({key: e.t, n: e.aircraft})))),
    list("Operators, by aircraft", keyBars(data.top_operators)),
    list("Countries, by aircraft", keyBars(data.top_countries))));
}
function records(data) {
  const list = (title, rows, ...columns) => el("div", null,
    el("h3", {text: title}),
    rows.length ? table([COL_AIRCRAFT, ...columns], rows)
      : note("Nothing recorded yet."));
  const value = (title, digits) => ({title, cell: row =>
    digits ? fmtNum(row.value, digits) : fmtCount(row.value)});
  const date = {title: "Date", cell: row => fmtDate(row.ts)};
  return section("Records", el("div", {class: "columns pairs"},
    list("Furthest heard by your receiver", data.records.furthest,
         COL_TYPE, value("nm", 1), date),
    list("Highest", data.records.highest, COL_TYPE, value("ft"), date),
    list("Fastest", data.records.fastest, COL_TYPE, value("kt"), date),
    list("Most seen", data.top_airframes.slice(0, MOST_SEEN), COL_REG, COL_TYPE,
         {title: "Visits", cell: row => fmtCount(row.visits)})));
}
function longestGaps(rows) {
  return section("Longest absences", rows.length ? table([
    COL_AIRCRAFT, COL_REG, COL_TYPE,
    {title: "Absence", cell: row => "absent " + Math.floor(row.gap_s / 86400) + " days"},
    {title: "Returned", cell: row => fmtDate(row.returned_ts)},
  ], rows) : note("No aircraft has returned after a week away yet."));
}
function rarestTypes(rows) {
  return section("Rarest types", rows.length ? table([
    {title: "Type", cell: row => row.t},
    {title: "Aircraft", cell: row => fmtCount(row.aircraft)},
    {title: "Visits", cell: row => fmtCount(row.visits)},
  ], rows) : note("No type identified yet."));
}
function newPerDay(data) {
  const rows = data.new_per_day;
  const young = data.since * 1000 > Date.parse(rows[0].day);
  return section("New aircraft per day",
    young ? note("Recording started on " + fmtDate(data.since) +
                 ", so most aircraft of the first days count as new.") : null,
    // Month and day only: "12-22".
    columnChart(rows.map(row => row.n), {labels: rows.map(row => row.day.slice(5)),
                                         unit: "new aircraft", every: 6}));
}
async function renderStats() {
  const data = await getJSON("/api/page-stats");
  const head = el("h1", {text: "Stats"});
  if (!data.total) return [head, note("No aircraft recorded yet.")];
  return [head, statTiles(data), topLists(data), records(data),
          longestGaps(data.longest_gaps), rarestTypes(data.rarest_types),
          newPerDay(data)];
}

Object.assign(globalThis, {
  renderStats,
});
})();
