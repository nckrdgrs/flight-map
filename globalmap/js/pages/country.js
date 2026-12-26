"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, barList, keyBars,
   fmtCount, fmtDate, fmtDayTime, pageFilters, aircraftUrl, countryUrl,
   aircraftLink, columnChart */

(() => {
/* ---------- Countries of registration, and the aircraft of one ---------- */
const FILTERS = [{name: "order", label: "Order", options: [
  ["last", "Last seen"], ["visits", "Most visits"], ["first", "Newest"]]}];
const COL_TYPE = {title: "Type", cell: row => row.t || "—"};

async function renderCountries() {
  const data = await getJSON("/api/countries");
  return [el("h1", {text: "Countries"}),
    note("Where the aircraft seen are registered, by ICAO address."),
    data.items.length ? section(fmtCount(data.items.length) + " countries", table([
      {title: "Country", cell: row => el("a", {href: countryUrl(row.code), text: row.name})},
      {title: "Code", cell: row => row.code},
      {title: "Aircraft", cell: row => fmtCount(row.aircraft)},
      {title: "Military", cell: row => fmtCount(row.military)},
      {title: "Visits", cell: row => fmtCount(row.visits)},
      {title: "Last seen", cell: row => fmtDayTime(row.last_ts)},
    ], data.items)) : note("No aircraft recorded yet."),
    data.unknown ? note(fmtCount(data.unknown) +
      " more aircraft have an address of no country.") : null,
  ].filter(Boolean);
}

function countryTiles(data) {
  return tiles([
    {label: "Aircraft seen", value: fmtCount(data.total),
     sub: "since " + fmtDate(data.first_ts)},
    {label: "Seen today", value: fmtCount(data.per_day[data.per_day.length - 1].n)},
    {label: "Visits", value: fmtCount(data.visits)},
    {label: "Military", value: fmtCount(data.military)},
    {label: "Types", value: fmtCount(data.distinct.types)},
    {label: "Operators", value: fmtCount(data.distinct.operators)},
  ]);
}
function topLists(data) {
  const list = (title, bars) => el("div", null, el("h3", {text: title}), bars);
  return section("Most common", el("div", {class: "columns"},
    list("Airframes, by visits", barList(data.top_airframes.map(row => ({
      label: [row.r || row.flight || row.hex, row.t].filter(Boolean).join(" · "),
      n: row.visits, href: aircraftUrl(row)})))),
    list("Types, by aircraft", keyBars(data.top_types)),
    list("Operators, by aircraft", keyBars(data.top_operators))));
}
function records(data) {
  const list = (title, unit, digits, rows) => el("div", null,
    el("h3", {text: title}),
    rows.length ? table([{title: "Aircraft", cell: aircraftLink}, COL_TYPE,
      {title: unit, cell: row => digits ? fmtNum(row.value, digits) : fmtCount(row.value)},
      {title: "Date", cell: row => fmtDate(row.ts)},
    ], rows) : note("Nothing recorded."));
  return section("Records of the last " + data.per_day.length + " days",
    el("div", {class: "columns pairs"},
      list("Furthest heard by your receiver", "nm", 1, data.records.furthest),
      list("Highest", "ft", 0, data.records.highest),
      list("Fastest", "kt", 0, data.records.fastest)));
}
function pager(data, href) {
  const pages = Math.ceil(data.total / data.page_rows);
  if (pages < 2 && data.page === 1) return null;
  const step = (label, target, ok) => ok
    ? el("a", {href: href({page: target}), text: label})
    : el("button", {type: "button", disabled: "", text: label});
  return el("div", {class: "day-nav"},
    // A page past the end steps back into the list.
    step("← Previous", Math.min(data.page - 1, pages), data.page > 1),
    el("span", {text: "Page " + fmtCount(data.page) + " of " + fmtCount(pages)}),
    step("Next →", data.page + 1, data.page < pages));
}
function aircraft(data, bar, href) {
  return section("Aircraft (" + fmtCount(data.total) + ")", bar,
    data.items.length ? table([
      {title: "Aircraft", cell: aircraftLink},
      {title: "Registration", cell: row => row.r || "—"},
      COL_TYPE,
      {title: "Visits", cell: row => fmtCount(row.visits)},
      {title: "First seen", cell: row => fmtDate(row.first_ts)},
      {title: "Last seen", cell: row => fmtDayTime(row.last_ts)},
    ], data.items) : note("No aircraft on this page."),
    pager(data, href));
}
async function renderCountry(code) {
  const {values, bar, href} = pageFilters(FILTERS);
  const page = new URLSearchParams(location.search).get("page") || "1";
  let data;
  try {
    data = await getJSON("/api/country/" + code + "?" +
      new URLSearchParams({order: values.order, page}));
  } catch (e) {
    throw e.message === "unknown country code"
      ? new Error("There is no country with the code " + code.toUpperCase() + ".") : e;
  }
  const head = [el("h1", {text: data.name + " (" + data.code + ")"}),
                el("p", null, el("a", {href: "/country", text: "All countries"}))];
  if (!data.total) return [...head, note("No aircraft of this country recorded yet.")];
  return [...head, countryTiles(data), topLists(data),
    section("Aircraft per day", columnChart(data.per_day.map(row => row.n), {
      labels: data.per_day.map(row => row.day.slice(5)), unit: "aircraft", every: 6})),
    records(data), aircraft(data, bar, href)];
}

Object.assign(globalThis, {
  renderCountries, renderCountry,
});
})();
