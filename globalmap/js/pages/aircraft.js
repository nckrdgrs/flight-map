"use strict";
/* global getJSON, safeUrl, fmtNum, el, note, section, table, barList, fmtCount,
   fmtWhen, fmtDate, photoCard, HOURS, columnChart, createTrackMap */

(() => {
/* ---------- Aircraft profile: one airframe's whole record ---------- */
const MAX_CALLSIGNS = 20;
const fmtDateTime = ts => fmtDate(ts) + ", " + fmtWhen(ts);
const fmtFeet = alt => alt == null ? "—" : fmtCount(Math.round(alt)) + " ft";

function header(data) {
  const pa = data.pa || {};
  const facts = [
    ["Registration", data.r], ["Type", data.t], ["Hex", data.hex.toUpperCase()],
    ["Operator", data.op_name ? data.op_name + " (" + data.op + ")" : data.op],
    ["Country", data.country], ["Military", data.military ? "yes" : null],
    ["Plane-Alert", [pa.category, pa.operator, pa.type, ...(pa.tags || [])]
      .filter(Boolean).join(" · ")],
    ["First seen", fmtDateTime(data.first_ts)],
    ["Last seen", fmtDateTime(data.last_ts)],
    ["Visits", fmtCount(data.visits)],
  ].filter(([, value]) => value);
  const link = safeUrl(pa.link);
  return section("Aircraft", el("div", {class: "feature"},
    photoCard(data, data.t),
    el("div", null,
      el("table", null, el("tbody", null, facts.map(([name, value]) =>
        el("tr", null, el("th", {scope: "row", text: name}), el("td", {text: value}))))),
      data.live ? el("p", null, el("a", {text: "Show on map",
        href: "/#sel=" + encodeURIComponent(data.hex)})) : null,
      link ? el("p", null, el("a", {href: link, target: "_blank", rel: "noopener",
                                    text: "More about this aircraft"})) : null)));
}
function usualHours(data) {
  return section("Usual hours", data.days.length
    ? columnChart(data.hours, {labels: HOURS, unit: "days", every: 6})
    : note("No day recorded yet."));
}
function callsigns(rows) {
  const more = rows.length - MAX_CALLSIGNS;
  return section("Callsigns, by days used",
    rows.length ? barList(rows.slice(0, MAX_CALLSIGNS).map(row =>
      ({label: row.flight, n: row.days}))) : note("No callsign recorded."),
    more > 0 ? note("and " + fmtCount(more) + " more") : null);
}
function passes(rows) {
  return section("Nearby passes", rows.length ? table([
    {title: "Closest at", cell: row => fmtDateTime(row.min_ts)},
    {title: "Callsign", cell: row => row.flight || "—"},
    {title: "Distance (nm)", cell: row => fmtNum(row.min_nm, 1)},
    {title: "Height there", cell: row => fmtFeet(row.min_alt)},
    {title: "Lowest", cell: row => fmtFeet(row.low_alt)},
  ], rows) : note("No pass near your receiver recorded."));
}
function emergencies(rows) {
  return rows.length ? section("Emergencies", table([
    {title: "Time", cell: row => fmtDateTime(row.start_ts)},
    {title: "Callsign", cell: row => row.flight || "—"},
    {title: "Squawk", cell: row => row.squawk},
  ], rows)) : null;
}
/* The table of days; a day's track opens on one map above it. */
function everyDay(data) {
  const status = note(""), box = el("div");
  status.hidden = box.hidden = true;
  let map = null, wanted = null;
  const say = text => { status.textContent = text; status.hidden = false; };
  async function showTrack(row) {
    wanted = row;             // a later click wins over a slow answer
    box.hidden = true;
    say("Loading…");
    let points = [], problem = null;
    try {
      // Positions are stored up to a minute after they were sent.
      const answer = await getJSON("/api/history/" + encodeURIComponent(data.hex) +
        "?from=" + row.first_ts + "&to=" + (row.last_ts + 60) + "&limit=2000");
      points = answer.points;
      problem = answer.error;
    } catch (e) { problem = e.message; }
    if (wanted !== row) return;
    if (points.length) {
      box.hidden = false;
      if (!map) map = createTrackMap(box);
      map.show(points);
    }
    say(points.length ? "Track of " + row.day
      : problem ? "Could not load the track: " + problem
        : "Track no longer stored: civil positions are kept 7 days, military 90, by default.");
    status.scrollIntoView({block: "center"});
  }
  return section("Every day seen", status, box, data.days.length ? table([
    {title: "Day", cell: row => el("a", {href: "/report/" + row.day, text: row.day})},
    {title: "From – to", cell: row => fmtWhen(row.first_ts) + " – " + fmtWhen(row.last_ts)},
    {title: "Visits", cell: row => fmtCount(row.visits)},
    {title: "Callsigns", cell: row => row.flights.join(", ") || "—"},
    {title: "Track", cell: row => el("button", {type: "button", class: "link-button",
      text: "Show track", on: {click: () => showTrack(row)}})},
  ], data.days) : note("No day recorded yet."));
}
async function renderAircraft(hex) {
  let data;
  try { data = await getJSON("/api/aircraft-profile/" + encodeURIComponent(hex)); }
  catch (e) {
    throw e.message === "never seen" ? new Error(hex + " was never seen.") : e;
  }
  const title = el("h1", {text: data.r || data.flight || data.hex.toUpperCase()});
  if (data.vehicle) return [title, header(data),
    note("This is a ground vehicle or obstacle: days, callsigns and passes " +
         "are only recorded for aircraft.")];
  return [title,
          header(data), usualHours(data), callsigns(data.callsigns),
          passes(data.passes), emergencies(data.emergencies),
          everyDay(data)].filter(Boolean);
}

Object.assign(globalThis, {
  renderAircraft,
});
})();
