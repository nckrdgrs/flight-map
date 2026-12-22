"use strict";
/* global getJSON, fmtNum, el, note, section, tiles, table, barList,
   fmtCount, fmtWhen, fmtDay, aircraftLink, photoCard, columnChart */

(() => {
/* ---------- Daily and Live reports ----------
   Both draw /api/report/<day|live>; Live adds the pace line and the
   event ticker and is redrawn by the router's schedule. */
const HOURS = [...Array(24).keys()].map(h => String(h).padStart(2, "0") + ":00");
const YOUNG_LEDGER_S = 14 * 86400;

const pad = n => String(n).padStart(2, "0");
function shiftDay(text, n) {
  const d = new Date(text + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
function yesterday() {
  const now = new Date();
  return shiftDay(now.getFullYear() + "-" + pad(now.getMonth() + 1) + "-" +
                  pad(now.getDate()), -1);
}
function isDay(text) {
  const d = new Date(text + "T00:00:00Z");
  return !isNaN(d) && d.toISOString().slice(0, 10) === text;
}

/* ---- header ---- */
function dayNav(day, {first, last}) {
  const step = (label, target, ok) => ok
    ? el("a", {href: "/report/" + target, text: label})
    : el("button", {type: "button", disabled: "", text: label});
  // A day outside the recorded range steps back into it.
  const prev = last && day > last ? last : shiftDay(day, -1);
  const next = first && day < first ? first : shiftDay(day, 1);
  return el("div", {class: "day-nav"},
    step("← Previous", prev, first && prev >= first),
    el("input", {type: "date", value: day, min: first, max: last,
                 "aria-label": "Choose a day",
                 on: {change: ev => {
                   // Typing a year passes through years like 0002.
                   if (ev.target.value && ev.target.validity.valid)
                     location.assign("/report/" + ev.target.value);
                 }}}),
    step("Next →", next, last && next <= last));
}
function paceText(pace) {
  if (!pace) return "Pace appears after a few recorded days.";
  const usual = "a usual " + pace.basis + " by " + HOURS[pace.until_hour];
  if (Math.abs(pace.pct) <= 3) return "About as busy as " + usual;
  return Math.abs(pace.pct) + "% " + (pace.pct > 0 ? "busier" : "quieter") +
    " than " + usual;
}

/* ---- tiles ---- */
function change(value, base, label) {
  if (value == null || !base) return null;
  const pct = Math.round(100 * (value - base) / base);
  return (pct > 0 ? "+" : "") + pct + "% vs " + label;
}
function compared(report, key) {
  // Part of a day against whole days would always look quiet.
  if (!report.complete) return "";
  const avg = report.average, value = report.totals[key];
  return [report.previous && change(value, report.previous[key], "day before"),
          // The average of one day is the day before again.
          avg && avg.days > 1 && change(value, avg.totals[key], avg.days + "-day avg")]
    .filter(Boolean).join(" · ");
}
function reportTiles(report) {
  const total = (label, key) => ({label, value: fmtCount(report.totals[key]),
                                  sub: compared(report, key)});
  const far = report.max_range, up = report.uptime;
  const fences = total("Geofence events", "geofence_events");
  if (report.totals.geofence_events == null) fences.value = "off";
  const uptime = up.sources.local ?? up.recorder_pct;
  return tiles([
    total("Aircraft", "aircraft"), total("Military", "military"),
    total("Special", "special"), total("First-ever aircraft", "new_aircraft"),
    total("First-ever types", "new_types"), total("Emergencies", "emergencies"),
    fences,
    {label: "Busiest hour", value: HOURS[report.busiest_hour],
     sub: fmtCount(report.hours[report.busiest_hour]) + " aircraft"},
    {label: "Max range", value: far ? fmtNum(far.value, 1) + " nm" : "—",
     sub: far ? far.flight || far.r || far.hex : "nothing heard by your receiver"},
    {label: "Feed uptime", value: uptime == null ? "—" : fmtNum(uptime, 1) + "%"},
  ]);
}

/* ---- sections ---- */
const typeAndReg = row => [row.t, row.r].filter(Boolean).join(" · ");
const COL_AIRCRAFT = {title: "Aircraft",
                      cell: row => row.hex ? aircraftLink(row) : "—"};
const COL_TYPE = {title: "Type", cell: row => row.t || "—"};
const COL_REG = {title: "Registration", cell: row => row.r || "—"};

function aircraftOfDay(report, live) {
  const pick = report.aircraft_of_day;
  return section("Aircraft of the day" + (live ? " (so far)" : ""),
    pick ? el("div", {class: "feature"},
      photoCard(pick, [typeAndReg(pick), pick.country].filter(Boolean).join(" · ")),
      el("ul", null, pick.reasons.map(text => el("li", {text}))))
      : note("Nothing out of the ordinary."));
}
function eventTime(ts) {
  const d = new Date(ts * 1000);
  return (d.toDateString() === new Date().toDateString() ? ""
    : d.toLocaleDateString([], {weekday: "short"}) + " ") + fmtWhen(ts);
}
function eventTicker(events) {
  return section("Events of the last 24 hours", events.length ? table([
    {title: "Time", cell: ev => eventTime(ev.ts)}, COL_AIRCRAFT,
    {title: "Event", cell: ev => ev.text},
  ], events) : note("Nothing in the last 24 hours."));
}
function firstEver(report) {
  const more = report.totals.new_aircraft - report.new_aircraft.length;
  return section("First-ever aircraft and types",
    report.ledger_since != null && report.start - report.ledger_since < YOUNG_LEDGER_S
      ? note("History started on " + new Date(report.ledger_since * 1000)
          .toLocaleDateString() + ", so most aircraft still count as first-ever.") : null,
    report.new_types.length ? [el("h3", {text: "Types"}),
      el("div", {class: "photo-grid"}, report.new_types.map(row =>
        photoCard(row, "First " + row.t + ", " + fmtWhen(row.ts))))] : null,
    report.new_aircraft.length ? [el("h3", {text: "Aircraft"}),
      el("div", {class: "photo-grid"}, report.new_aircraft.map(row =>
        photoCard(row, typeAndReg(row))))] : null,
    more > 0 ? note("and " + fmtCount(more) + " more") : null,
    report.new_types.length || report.new_aircraft.length ? null
      : note("No aircraft or type was seen for the first time."));
}
function specialAircraft(report) {
  const groups = new Map();
  for (const row of report.special) {
    if (!groups.has(row.category)) groups.set(row.category, []);
    groups.get(row.category).push(row);
  }
  const more = report.totals.special - report.special.length;
  return section("Military and Plane-Alert",
    [...groups].map(([category, rows]) => [
      el("h3", {text: category + " (" +
        fmtCount(report.special_categories[category] ?? rows.length) + ")"}),
      el("ul", {class: "chips"}, rows.map(row =>
        el("li", null, aircraftLink(row), row.t ? " " + row.t : ""))),
    ]).flat(),
    more > 0 ? note("and " + fmtCount(more) + " more") : null,
    groups.size ? null : note("No military or listed aircraft."));
}
function emergencies(report) {
  return section("Emergencies", report.emergencies.length ? table([
    {title: "Time", cell: ev => fmtWhen(ev.start_ts)}, COL_AIRCRAFT, COL_TYPE,
    COL_REG, {title: "Squawk", cell: ev => ev.squawk},
    {title: "Heard by my receiver", cell: ev => ev.heard ? "yes" : "no"},
  ], report.emergencies) : note("No emergency codes."));
}
function geofences(report) {
  const g = report.geofences;
  if (!g) return section("Geofence events",
    note("Not available: Postgres is off or did not answer."));
  return section("Geofence events", g.events.length ? [
    note(fmtCount(g.entries) + " entries, " + fmtCount(g.exits) + " exits" +
         (g.events.length < g.entries + g.exits
           ? "; the latest " + g.events.length + " are listed" : "")),
    table([
      {title: "Time", cell: ev => fmtWhen(ev.ts)}, COL_AIRCRAFT,
      {title: "Event", cell: ev => (ev.kind === "geofence_entry" ? "entered " : "left ") +
        (ev.name || "a geofence")},
    ], g.events)] : note("No geofence was entered or left."));
}
function topLists(report) {
  const list = (title, total, items) => el("div", null,
    el("h3", {text: title + " (" + fmtCount(total) + ")"}),
    items.length ? barList(items.map(i => ({
      label: i.name ? i.name + " (" + i.key + ")" : i.key, n: i.n})))
      : note("None identified."));
  return section("Top types, operators and countries", el("div", {class: "columns"},
    list("Types", report.distinct.types, report.types),
    list("Operators", report.distinct.operators, report.operators),
    list("Countries", report.distinct.countries, report.countries)));
}
function records(report) {
  const list = (title, unit, digits, rows) => el("div", null,
    el("h3", {text: title}),
    rows.length ? table([COL_AIRCRAFT, COL_TYPE,
      {title: unit, cell: row => digits ? fmtNum(row.value, digits) : fmtCount(row.value)},
    ], rows) : note("Nothing recorded."));
  return section("Records of the day", el("div", {class: "columns"},
    list("Furthest heard by your receiver", "nm", 1, report.records.furthest),
    list("Highest", "ft", 0, report.records.highest),
    list("Fastest", "kt", 0, report.records.fastest)));
}
function uptime(report) {
  const rows = [["Recorder", report.uptime.recorder_pct],
                ...Object.entries(report.uptime.sources)];
  return section("Uptime by source", table([
    {title: "Source", cell: row => row[0]},
    {title: "Working", cell: row => row[1] == null ? "—" : fmtNum(row[1], 1) + "%"},
  ], rows));
}

/* ---- pages ---- */
function reportBody(report, live, events) {
  return [
    reportTiles(report),
    aircraftOfDay(report, live),
    live ? eventTicker(events) : null,
    section("Aircraft on the map by hour",
      columnChart(report.hours, {labels: HOURS, unit: "aircraft", every: 6})),
    firstEver(report), specialAircraft(report), emergencies(report),
    geofences(report), topLists(report), records(report), uptime(report),
  ].filter(Boolean);
}
async function renderLive() {
  const [report, live] = await Promise.all([
    getJSON("/api/report/live"), getJSON("/api/live-events")]);
  return [el("h1", {text: "Today so far, updated " + fmtWhen(report.generated_ts)}),
          note(paceText(report.pace)), ...reportBody(report, true, live.events)];
}
async function renderDaily(day) {
  const range = await getJSON("/api/report-days");
  if (!day) {
    const latest = yesterday();
    location.replace("/report/" + (range.last && range.last < latest
      ? range.last : latest));
    return [];
  }
  if (!isDay(day)) throw new Error("There is no day " + day + ".");
  const head = [el("h1", {text: fmtDay(day)}), dayNav(day, range)];
  // Without data the reader still needs the way to other days.
  let report;
  try { report = await getJSON("/api/report/" + day); }
  catch (e) { return [...head, note(e.message)]; }
  return [...head, report.complete ? null : note("This day is not over yet."),
          ...reportBody(report, false)].filter(Boolean);
}
function renderReport(day) { return day === "live" ? renderLive() : renderDaily(day); }

Object.assign(globalThis, {
  renderReport,
});
})();
