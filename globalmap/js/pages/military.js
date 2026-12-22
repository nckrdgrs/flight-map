"use strict";
/* global getJSON, el, note, section, table, barList, fmtCount, fmtDayTime,
   pageFilters, aircraftLink */

(() => {
/* ---------- Military / special: listed and military aircraft ---------- */
const FILTERS = [{name: "days", label: "Period",
                  options: [["7", "7 days"], ["1", "Today"], ["30", "30 days"]]}];

function categories(data, chosen, href) {
  return section("Categories",
    barList(data.categories.map(c => ({label: c.key, n: c.n, current: c.key === chosen,
      href: href({category: c.key === chosen ? null : c.key})}))),
    chosen ? el("p", null, el("a", {href: href({category: null}),
                                    text: "Show all categories"})) : null);
}
function aircraft(data, chosen) {
  const more = data.total - data.items.length;
  const listed = row => [row.operator, ...row.tags].filter(Boolean).join(" · ");
  return section((chosen || "All categories") + " (" + fmtCount(data.total) + ")",
    data.items.length ? table([
      {title: "Aircraft", cell: aircraftLink},
      {title: "Type", cell: row => row.t || "—"},
      {title: "Registration", cell: row => row.r || "—"},
      {title: "Category", cell: row => row.category},
      {title: "Operator and tags", cell: row => listed(row) || "—"},
      {title: "Country", cell: row => row.country || "—"},
      {title: "Days", cell: row => fmtCount(row.days)},
      {title: "Last seen", cell: row => fmtDayTime(row.last_ts)},
    ], data.items) : note("No aircraft of this category in this period."),
    more > 0 ? note("and " + fmtCount(more) + " more") : null);
}
async function renderMilitary() {
  const {values, bar, href} = pageFilters(FILTERS);
  const chosen = new URLSearchParams(location.search).get("category");
  const data = await getJSON("/api/special?" + new URLSearchParams(
    {days: values.days, category: chosen || ""}));
  return [el("h1", {text: "Military and special aircraft"}), bar,
    data.plane_alert_enabled ? null
      : note("Plane-Alert is off (PLANE_ALERT_ENABLE); only military flags are shown."),
    ...(data.categories.length || chosen
      ? [categories(data, chosen, href), aircraft(data, chosen)]
      : [note("No military or listed aircraft in this period.")]),
    note("Plane-Alert data: SDR-Enthusiasts plane-alert-db (ODbL 1.0)"),
  ].filter(Boolean);
}

Object.assign(globalThis, {
  renderMilitary,
});
})();
