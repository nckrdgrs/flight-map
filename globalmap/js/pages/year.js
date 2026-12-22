"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, keyBars,
   fmtCount, fmtDay, fmtDate, aircraftLink, photoCard, columnChart */

(() => {
/* ---------- Year in review: the stored day reports of a year ---------- */
/* The month names in the reader's language: "Jan", ... */
const MONTHS = [...Array(12).keys()].map(m =>
  new Date(Date.UTC(2026, m, 1)).toLocaleDateString([], {timeZone: "UTC", month: "short"}));

/* firstYear: the oldest one with data, null when that is unknown. */
function yearNav(year, firstYear) {
  const step = (label, target, ok) => ok
    ? el("a", {href: "/year/" + String(target).padStart(4, "0"), text: label})
    : el("button", {type: "button", disabled: "", text: label});
  const latest = new Date().getFullYear();
  return el("div", {class: "day-nav"},
    step("← Previous", Math.min(year - 1, latest),
         year > (firstYear ?? 1)),
    step("Next →", year + 1, year < latest));
}
function yearTiles(data) {
  const day = (label, found) => ({label, value: fmtCount(found.aircraft),
                                  sub: "aircraft on " + fmtDay(found.day)});
  const total = (label, key) => ({label, value: fmtCount(data.totals[key])});
  return tiles([
    // Unknown once the first days of the year are pruned.
    ...(data.aircraft == null ? []
      : [{label: "Different aircraft", value: fmtCount(data.aircraft)}]),
    day("Busiest day", data.busiest), day("Quietest day", data.quietest),
    total("First-ever aircraft", "new_aircraft"),
    total("First-ever types", "new_types"), total("Emergencies", "emergencies"),
  ]);
}
function yearLists(data) {
  const list = (title, items) => el("div", null, el("h3", {text: title}), keyBars(items));
  return section("Most common",
    note("Each aircraft counts once for every day it was seen."),
    el("div", {class: "columns"},
      list("Types", data.types), list("Operators", data.operators),
      list("Countries", data.countries)));
}
function yearRecords(records) {
  const list = (title, unit, digits, rows) => el("div", null,
    el("h3", {text: title}),
    rows.length ? table([
      {title: "Aircraft", cell: aircraftLink},
      {title: "Type", cell: row => row.t || "—"},
      {title: unit, cell: row => digits ? fmtNum(row.value, digits) : fmtCount(row.value)},
      {title: "Date", cell: row => fmtDate(row.ts)},
    ], rows) : note("Nothing recorded."));
  return section("Records of the year", el("div", {class: "columns pairs"},
    list("Furthest heard by your receiver", "nm", 1, records.furthest),
    list("Highest", "ft", 0, records.highest),
    list("Fastest", "kt", 0, records.fastest)));
}
function yearPicks(picks) {
  return section("Aircraft of the year", picks.length
    ? el("div", {class: "photo-grid"}, picks.map(pick => {
      const card = photoCard(pick, [pick.t, pick.r].filter(Boolean).join(" · "));
      card.querySelector("figcaption").append(
        el("a", {href: "/report/" + pick.day, text: fmtDay(pick.day)}),
        el("span", {class: "muted", text: pick.reasons.join(", ")}));
      return card;
    })) : note("Nothing out of the ordinary."));
}
async function renderYear(asked) {
  const year = Number(asked || new Date().getFullYear());
  const text = String(year).padStart(4, "0");
  const head = el("h1", {text: text + " in review"});
  let data;
  try { data = await getJSON("/api/year/" + text); }
  catch (e) {
    if (e.message === "history disabled") throw e;
    // Without data the reader still needs the way to other years.
    return [head, yearNav(year, null), note(e.message)];
  }
  const young = new Date(data.ledger_since * 1000).getFullYear() === year;
  return [head, yearNav(year, data.first_year),
          note("Based on " + fmtCount(data.days_recorded) + " recorded day" +
               (data.days_recorded === 1 ? "" : "s") + "."),
          young ? note("Recording started on " + fmtDate(data.ledger_since) +
                       ", so most aircraft of the first days count as first-ever.") : null,
          yearTiles(data),
          section("Aircraft per day, by month", columnChart(data.months, {
            labels: MONTHS, unit: "aircraft a day"})),
          yearLists(data), yearRecords(data.records), yearPicks(data.picks)]
    .filter(Boolean);
}

Object.assign(globalThis, {
  renderYear,
});
})();
