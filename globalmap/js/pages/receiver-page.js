"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, fmtCount, fmtDate,
   choice, aircraftLink, lineChart, polarChart */

(() => {
/* ---------- Receiver: how far and how well the own station hears ---------- */
const PERIODS = [["7", "7 days"], ["14", "14 days"], ["30", "30 days"], ["90", "90 days"]];
const DEFAULT_PERIOD = "30";

function receiverTiles(now, history) {
  const furthest = history.records[0];
  // Older samples can hold a longer range than the daily ledger.
  const record = Math.max(0, furthest ? furthest.value : 0,
                          ...history.days.map(day => day.range_nm || 0));
  const nm = v => v ? fmtNum(v, 1) + " nm" : "—";
  return tiles([
    {label: "Messages", value: now.messages_rate == null ? "—"
      : fmtNum(now.messages_rate, 1) + "/s"},
    {label: "Aircraft now", value: fmtCount(now.local_count)},
    {label: "Range now", value: nm(now.max_range_nm)},
    {label: "Record range", value: nm(record)},
  ]);
}

/* ---- coverage ---- */
const nmText = v => fmtNum(v, 0);
function deadText(d) {
  return fmtNum(d.bearing_deg, 0) + "°: " + (d.prev_max_nm != null
    ? nmText(d.prev_max_nm) + " → " + nmText(d.max_nm) + " nm"
    : nmText(d.max_nm) + " nm, its neighbours " + nmText(d.neighbour_median_nm) + " nm");
}
function coverageNodes(data, days) {
  const settings = data.settings || {};
  if (settings.available === false) return [
    note("Coverage is not available. It needs:"),
    el("ul", null, (settings.required || []).map(text => el("li", {text})))];
  if (!data.points) return [note(data.rollup && data.rollup.backfill_pending
    ? "Older positions are still being added up. Look again in a few minutes."
    : "Your receiver recorded no position in this period.")];
  const before = data.previous && data.previous.points ? data.previous.sectors : null;
  const dead = data.dead_sectors;
  const key = (name, text) => el("li", null, el("span", {class: "key " + name,
                                                         "aria-hidden": "true"}), text);
  return [el("div", {class: "feature"},
    polarChart(data.sectors, before, dead),
    el("div", null,
      el("ul", {class: "chips"},
        key("mark", "Last " + days + " days"),
        before ? key("previous", "The " + days + " days before") : null,
        dead.length ? key("dead", "Dead sector: range to expect") : null),
      before ? null : note("Nothing is recorded for the " + days +
                           " days before, so there is no comparison."),
      el("h3", {text: "Dead sectors"}),
      dead.length ? el("ul", null, dead.map(d => el("li", {text: deadText(d)})))
        : note("None found.")))];
}
function coverage() {
  const box = el("div");
  let wanted = null;
  async function load(days) {
    wanted = days;            // a later choice wins over a slow answer
    box.replaceChildren(note("Loading…"));
    let nodes;
    try { nodes = coverageNodes(await getJSON("/api/coverage?compare=1&days=" + days), days); }
    catch (e) { nodes = [note("Could not load the coverage: " + e.message)]; }
    if (wanted === days) box.replaceChildren(...nodes);
  }
  load(DEFAULT_PERIOD);
  return section("Range by direction",
                 choice("Period", PERIODS, DEFAULT_PERIOD, load), box);
}

/* ---- history ---- */
function dailyCharts(days) {
  const chart = (title, key, unit, digits) => {
    const values = days.map(day => day[key] ?? null);
    return section(title, values.some(v => v != null)
      ? lineChart(values, {labels: days.map(day => day.day.slice(5)), unit, digits,
                           every: Math.ceil(days.length / 6)})
      : note("Nothing recorded yet."));
  };
  return [chart("Longest range per day", "range_nm", "nm", 1),
          chart("Average message rate per day", "rate", "messages/s", 1)];
}
function furthest(rows) {
  return section("Furthest aircraft", rows.length ? table([
    {title: "Aircraft", cell: aircraftLink},
    {title: "Type", cell: row => row.t || "—"},
    {title: "nm", cell: row => fmtNum(row.value, 1)},
    {title: "Date", cell: row => fmtDate(row.ts)},
  ], rows) : note("Nothing heard by your receiver yet."));
}
const STATES = {green: "working", amber: "degraded", red: "failing"};
function feedHealth(sources) {
  const all = Object.entries(sources);
  const off = all.filter(([, src]) => src.state === "grey");
  return section("Feed health, last 24 hours", table([
    {title: "Source", cell: ([name, src]) => src.label || name},
    {title: "State", cell: ([, src]) => STATES[src.state] || "unknown"},
    {title: "Aircraft", cell: ([, src]) => fmtCount(src.count)},
    {title: "Uptime", cell: ([, src]) => src.uptime_pct == null ? "—"
      : fmtNum(src.uptime_pct, 1) + "%"},
    {title: "Details", cell: ([, src]) => [src.reason,
      src.state !== "green" && src.hint].filter(Boolean).join(". ")},
  ], all.filter(entry => !off.includes(entry))),
  off.length ? note("Off: " + off.map(([name, src]) => src.label || name).join(", ")) : null);
}
async function renderReceiver() {
  const [history, now, health] = await Promise.all([
    getJSON("/api/receiver-history"), getJSON("/api/receiver-stats"),
    getJSON("/api/feed-health")]);
  return [el("h1", {text: "Receiver"}), receiverTiles(now, history), coverage(),
          ...dailyCharts(history.days), furthest(history.records),
          feedHealth(health.sources)];
}

Object.assign(globalThis, {
  renderReceiver,
});
})();
