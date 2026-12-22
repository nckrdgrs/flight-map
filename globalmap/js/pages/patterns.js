"use strict";
/* global getJSON, el, note, section, table, fmtCount, fmtWhen, fmtDayTime,
   pageFilters, aircraftLink, HOURS, heatmapChart */

(() => {
/* ---------- Patterns: what is usual, and what was not ---------- */
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const STATUS = {missing: "Did not show up", due: "Expected later",
                seen: "Came today", not_today: "Other regulars"};
const KINDS = {orbit: "Orbit", "off-corridor": "Off corridor",
               "gps-degraded": "GPS degraded"};
const FILTERS = [{name: "kind", label: "Kind",
                  options: [["", "All"], ...Object.entries(KINDS)]}];

function traffic(heatmap) {
  const title = "Average aircraft per hour, last 8 weeks, whole map";
  if (!heatmap.n.flat().some(Boolean))
    return section(title, note("The first full hour is not over yet."));
  return section(title, heatmapChart(
    WEEKDAYS.map((label, i) => ({label, values: heatmap.mean[i]})),
    {labels: HOURS, unit: "aircraft", every: 6}));
}
function volume(rows) {
  return section("Unusual volume", rows.length ? table([
    {title: "Hour", cell: row => fmtDayTime(row.ts)},
    {title: "Aircraft", cell: row => fmtCount(row.count)},
    {title: "Usual", cell: row => fmtCount(row.expected)},
    {title: "Difference", cell: row => (row.pct > 0 ? "+" : "") + row.pct + "%"},
  ], rows) : note("No hour of the last 7 days was far from its usual traffic."),
  note("Whole map, against the same hour on the same weekday. A source that is " +
       "off or new shows up here too."));
}
function clock(minute) {
  return HOURS[Math.floor(minute / 60)].slice(0, 3) + String(minute % 60).padStart(2, "0");
}
function regulars(data) {
  const more = data.regulars_total - data.regulars.length;
  const groups = Object.entries(STATUS).map(([status, title]) => {
    const rows = data.regulars.filter(row => row.status === status);
    return rows.length ? [el("h3", {text: title + " (" + rows.length + ")"}), table([
      {title: "Flight", cell: aircraftLink},
      {title: "Type", cell: row => row.t || "—"},
      {title: "Usual time", cell: row => clock(row.usual_minute)},
      {title: "Days in 4 weeks", cell: row => fmtCount(row.days)},
      status === "seen" ? {title: "Today", cell: row => fmtWhen(row.today_ts)} : null,
    ].filter(Boolean), rows)] : [];
  });
  return section("Regulars",
    note("Flights that pass within " + data.nearby_radius_nm +
         " nm of your receiver at about the same time on several days."),
    data.regulars.length ? groups.flat()
      : note("Regulars appear after about a week of recording."),
    more > 0 ? note("and " + fmtCount(more) + " more") : null,
    data.regulars.some(row => row.status === "missing")
      ? note("A flight is also missing here when no source heard it, or when " +
             "globalmap was not running.") : null);
}
function anomalies(data) {
  const {values, bar} = pageFilters(FILTERS);
  const rows = data.anomalies.filter(row => !values.kind || row.kind === values.kind);
  return section("Unusual flying",
    note("Last 7 days, within " + data.nearby_radius_nm + " nm of your receiver."), bar,
    data.anomalies_truncated
      ? note("Only the latest of each kind are listed.") : null,
    rows.length ? table([
      {title: "Time", cell: row => fmtDayTime(row.ts)},
      {title: "Aircraft", cell: aircraftLink},
      {title: "Type", cell: row => row.t || "—"},
      {title: "Kind", cell: row => KINDS[row.kind]},
      {title: "Details", cell: row => row.detail},
    ], rows) : note("Nothing unusual logged."));
}
async function renderPatterns() {
  const data = await getJSON("/api/patterns"), gps = data.gps_alert;
  return [el("h1", {text: "Patterns"}),
    gps ? el("p", {class: "page-alert", text: gps.aircraft +
      " aircraft lost GPS accuracy around " + fmtDayTime(gps.ts) +
      ": possible jamming"}) : null,
    traffic(data.heatmap),
    ...(data.receiver_set ? [regulars(data), anomalies(data)]
      : [note("Set READSB_LAT and READSB_LON in .env to see regular and unusual " +
              "flights near you.")]),
    volume(data.volume)].filter(Boolean);
}

Object.assign(globalThis, {
  renderPatterns,
});
})();
