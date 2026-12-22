"use strict";
/* global getJSON, fmtTime, el, note, section, table, fmtCount, fmtDayTime,
   fmtFeet, choice, pageFilters, aircraftLink, createTrackMap */

(() => {
/* ---------- Emergencies: every 7500/7600/7700, with replay ---------- */
const CODES = {"7500": "unlawful interference", "7600": "radio failure",
               "7700": "general emergency"};
const FILTERS = [
  {name: "days", label: "Period",
   options: [["30", "30 days"], ["7", "7 days"], ["400", "400 days"]]},
  {name: "squawk", label: "Code", options: [["", "Any"],
    ...Object.entries(CODES).map(([code, text]) => [code, code + " " + text])]},
  {name: "heard", label: "Heard by",
   options: [["", "Any station"], ["1", "My receiver"]]},
];
const SPEEDS = [["10", "10x"], ["30", "30x"], ["60", "60x"]];
const MAX_FRAME_MS = 250;      // a tab in the background must not jump ahead
const codeText = squawk => squawk.split(" ").map(code => code + " " + CODES[code]).join(", ");
const chosenId = () => (/^#id=(\d+)$/.exec(location.hash) || [])[1];

/* The map with its controls: {node, show(track), stop()};
   track: [[ts, lat, lon, alt, gs], ...], oldest first. */
function createReplay() {
  const box = el("div"), readout = el("p", {class: "replay-now"});
  const play = el("button", {type: "button", text: "Play", on: {click: () =>
    frame ? stop() : start()}});
  const slider = el("input", {type: "range", step: 1, "aria-label": "Time",
    on: {input: () => { setTime(Number(slider.value)); }}});
  let map = null, track = [], now = 0, end = 0, speed = 10, frame = 0, last = 0;

  function setTime(ts) {
    now = Math.min(ts, end);
    const [, , , alt, gs] = track.findLast(point => point[0] <= now) || track[0];
    slider.value = now;
    map.setTime(now);
    readout.textContent = [fmtTime(now), fmtFeet(alt),
      gs == null ? "— kt" : fmtCount(Math.round(gs)) + " kt"].join(" · ");
    slider.setAttribute("aria-valuetext", readout.textContent);
  }
  function step(ms) {
    setTime(now + Math.min(MAX_FRAME_MS, ms - last) / 1000 * speed);
    last = ms;
    if (now >= end) stop(); else frame = requestAnimationFrame(step);
  }
  function start() {
    if (now >= end) setTime(track[0][0]);
    play.textContent = "Pause";
    last = performance.now();
    frame = requestAnimationFrame(step);
  }
  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
    play.textContent = "Play";
  }
  return {
    node: el("div", null, box, el("div", {class: "replay"}, play,
      choice("Speed", SPEEDS, "10", value => { speed = Number(value); }), slider), readout),
    show(points) {
      stop();
      track = points;
      end = track[track.length - 1][0];
      // Bounds first: a slider keeps its value inside them.
      slider.min = Math.floor(track[0][0]);
      slider.max = Math.ceil(end);
      if (!map) map = createTrackMap(box);
      map.show(track.map(([ts, lat, lon]) => ({ts, lat, lon})));
      setTime(track[0][0]);
    },
    stop,
  };
}

/* The section of the event named in the address: {node, open(id)}. */
function createViewer() {
  const status = note(""), facts = el("p"), replay = createReplay();
  const node = section("Replay", facts, status, replay.node);
  let wanted = null;
  async function open(id) {
    wanted = id;              // a later choice wins over a slow answer
    replay.stop();
    node.hidden = !id;
    if (!id) return;
    replay.node.hidden = true;
    facts.replaceChildren();
    status.textContent = "Loading…";
    let event = null, problem = null;
    try { event = await getJSON("/api/emergencies/" + id); }
    catch (e) {
      problem = e.message === "unknown emergency"
        ? "This emergency is not stored (any more)."
        : "Could not load the emergency: " + e.message;
    }
    if (wanted !== id) return;
    status.textContent = problem || (event.track.length ? "" : "No track was recorded.");
    if (event) {
      facts.replaceChildren(aircraftLink(event), " squawked " + codeText(event.squawk) +
        " from " + fmtDayTime(event.start_ts) +
        (event.closed ? " to " + fmtDayTime(event.end_ts) : ", still going on") + ".");
      if (event.track.length) {
        replay.node.hidden = false;
        replay.show(event.track);
      }
    }
    node.scrollIntoView({block: "start"});
  }
  return {node, open};
}

function eventTable(rows) {
  return table([
    {title: "Time", cell: row => fmtDayTime(row.start_ts)},
    {title: "Aircraft", cell: aircraftLink},
    {title: "Type", cell: row => row.t || "—"},
    {title: "Code", cell: row => codeText(row.squawk)},
    {title: "Minutes", cell: row => fmtCount(Math.ceil((row.end_ts - row.start_ts) / 60))},
    {title: "Heard by my receiver", cell: row => row.heard ? "yes" : "no"},
    {title: "Track", cell: row => el("a", {text: "Replay", "data-id": row.id,
      href: location.pathname + location.search + "#id=" + row.id})},
  ], rows);
}
async function renderEmergencies() {
  const {values, bar} = pageFilters(FILTERS);
  const data = await getJSON("/api/emergencies?" + new URLSearchParams(values));
  const viewer = createViewer();
  const list = section("Events (" + fmtCount(data.items.length) +
                       (data.truncated ? "+" : "") + ")",
    data.items.length ? eventTable(data.items) : note("No emergency in this period."),
    data.truncated ? note("Only the latest " + fmtCount(data.items.length) +
                          " are listed.") : null);
  const choose = () => {
    const id = chosenId();
    for (const link of list.querySelectorAll("[data-id]"))
      if (link.dataset.id === id) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    viewer.open(id);
  };
  window.addEventListener("hashchange", choose);
  choose();
  return [el("h1", {text: "Emergencies"}),
          note("Codes are sometimes set by mistake or in training."),
          bar, viewer.node, list];
}

Object.assign(globalThis, {
  renderEmergencies,
});
})();
