"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, fmtCount, fmtDayTime,
   fmtFeet, pageFilters, aircraftLink, HOURS */

(() => {
/* ---------- Overhead: what flew over the antenna ---------- */
const FILTERS = [
  {name: "days", label: "Period",
   options: [["7", "7 days"], ["1", "24 hours"], ["30", "30 days"]]},
  {name: "max_alt", label: "Height",
   options: [["", "Any"], ["10000", "Below 10,000 ft"], ["3000", "Below 3,000 ft"]]},
  {name: "order", label: "Order",
   options: [["newest", "Newest"], ["lowest", "Lowest"], ["closest", "Closest"]]},
];
/* A pass of unknown height goes last. */
const ORDERS = {
  newest: (a, b) => b.min_ts - a.min_ts,
  lowest: (a, b) => (a.min_alt ?? Infinity) - (b.min_alt ?? Infinity) || b.min_ts - a.min_ts,
  closest: (a, b) => a.min_nm - b.min_nm,
};

function passTiles(rows, truncated) {
  const heights = rows.map(row => row.min_alt).filter(alt => alt != null);
  const hours = HOURS.map(() => 0);
  for (const row of rows) hours[new Date(row.min_ts * 1000).getHours()]++;
  const most = Math.max(...hours);
  return tiles([
    {label: "Passes", value: fmtCount(rows.length) + (truncated ? "+" : "")},
    {label: "Lowest", value: fmtFeet(heights.length ? Math.min(...heights) : null)},
    {label: "Busiest hour", value: HOURS[hours.indexOf(most)],
     sub: fmtCount(most) + (most === 1 ? " pass" : " passes")},
  ]);
}
async function renderOverhead() {
  const {values, bar} = pageFilters(FILTERS);
  const data = await getJSON("/api/overhead?" + new URLSearchParams(
    {days: values.days, max_alt: values.max_alt}));
  const head = [el("h1", {text: "Overhead log"}),
                note("Passes within " + data.radius_nm + " nm of your antenna.")];
  if (!data.receiver_set)
    return [...head, note("Set READSB_LAT and READSB_LON in .env.")];
  const rows = data.items.sort(ORDERS[values.order]);
  return [...head, bar, ...(rows.length ? [
    passTiles(rows, data.truncated),
    data.truncated ? note("Only the latest " + fmtCount(rows.length) +
                          " passes are counted and listed.") : null,
    section("Passes", table([
      {title: "Time", cell: row => fmtDayTime(row.min_ts)},
      {title: "Aircraft", cell: aircraftLink},
      {title: "Type", cell: row => row.t || "—"},
      {title: "Distance (nm)", cell: row => fmtNum(row.min_nm, 1)},
      {title: "Height", cell: row => fmtFeet(row.min_alt)},
    ], rows)),
  ].filter(Boolean) : [note("No such pass in this period.")]),
  note("Height is barometric altitude above sea level at the closest point, " +
       "not height above your house.")];
}

Object.assign(globalThis, {
  renderOverhead,
});
})();
