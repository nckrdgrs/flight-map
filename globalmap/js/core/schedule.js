"use strict";

(() => {
/* ---------- background schedules ----------
   schedule(name, fn, everyMs, when): run fn every everyMs ms. The
   page's schedules are all listed in setupSchedules() (main.js).
   - While the tab is hidden a tick is skipped; a schedule that
     skipped at least one tick runs once when the tab is shown
     again, so the page is current without a burst of every timer.
   - While fn's previous run (a promise) is still going, the tick
     is skipped, so a slow server never stacks requests.
   - when() (optional): a tick runs fn only while it returns true
     (section open, layer on, playback playing).
   The aircraft poll is chained instead; see data/poll.js. */
const schedules = [];
function schedule(name, fn, everyMs, when) {
  const s = {name, fn, everyMs, when: when || null,
             running: false, missed: false};
  schedules.push(s);
  setInterval(() => runSchedule(s, true), everyMs);
  return s;
}
function runSchedule(s, fromTick) {
  if (s.when && !s.when()) return;
  if (document.hidden) { if (fromTick) s.missed = true; return; }
  if (s.running) return;
  s.missed = false;
  const out = s.fn();
  if (out && typeof out.then === "function") {
    s.running = true;
    out.then(() => {}, () => {}).then(() => { s.running = false; });
  }
}
function setupScheduler() {
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    for (const s of schedules) if (s.missed) runSchedule(s, false);
  });
}

Object.assign(globalThis, {
  schedule, setupScheduler,
});
})();
