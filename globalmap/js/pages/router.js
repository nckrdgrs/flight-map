"use strict";
/* global $, schedule, setupScheduler, el, note, renderReport,
   renderStats, renderPatterns, renderCollection, renderAircraft,
   renderReceiver, renderMilitary, renderOverhead,
   renderEmergencies, renderAirports, renderYear, renderVehicles,
   renderCountries, renderCountry */

(() => {
/* ---------- which page is this? ----------
   pages.html is served for every page URL; the first route whose
   path matches draws it. render(match) resolves to the page's nodes.
   every: redraw this often (ms), 0 for never. A route with a nav
   entry is listed in the header, in this order. */
const ROUTES = [
  {path: /^\/report(?:\/(\d{4}-\d{2}-\d{2}))?$/, title: "Daily report",
   nav: {href: "/report", label: "Daily"},
   render: m => renderReport(m[1]), every: 0},
  {path: /^\/report\/live$/, title: "Live report",
   nav: {href: "/report/live", label: "Live"},
   render: () => renderReport("live"), every: 30000},
  {path: /^\/stats$/, title: "Stats", nav: {href: "/stats", label: "Stats"},
   render: () => renderStats(), every: 0},
  {path: /^\/patterns$/, title: "Patterns",
   nav: {href: "/patterns", label: "Patterns"},
   render: () => renderPatterns(), every: 300000},
  {path: /^\/collection$/, title: "Collection",
   nav: {href: "/collection", label: "Collection"},
   render: () => renderCollection(), every: 0},
  {path: /^\/country(?:\/([a-zA-Z]{2}))?$/, title: "Countries",
   nav: {href: "/country", label: "Countries"},
   render: m => m[1] ? renderCountry(m[1]) : renderCountries(), every: 0},
  {path: /^\/aircraft\/(~?[0-9a-zA-Z-]{1,16})$/, title: "Aircraft profile",
   nav: null, render: m => renderAircraft(m[1]), every: 0},
  {path: /^\/receiver$/, title: "Receiver",
   nav: {href: "/receiver", label: "Receiver"},
   render: () => renderReceiver(), every: 0},
  {path: /^\/military$/, title: "Military and special aircraft",
   nav: {href: "/military", label: "Military"},
   render: () => renderMilitary(), every: 0},
  {path: /^\/overhead$/, title: "Overhead log",
   nav: {href: "/overhead", label: "Overhead"},
   render: () => renderOverhead(), every: 0},
  {path: /^\/emergencies$/, title: "Emergencies",
   nav: {href: "/emergencies", label: "Emergencies"},
   render: () => renderEmergencies(), every: 0},
  {path: /^\/airports$/, title: "Airports",
   nav: {href: "/airports", label: "Airports"},
   render: () => renderAirports(), every: 0},
  {path: /^\/year(?:\/(\d{4}))?$/, title: "Year in review",
   nav: {href: "/year", label: "Year"},
   render: m => renderYear(m[1]), every: 0},
  {path: /^\/vehicles$/, title: "Ground vehicles",
   nav: {href: "/vehicles", label: "Vehicles"},
   render: () => renderVehicles(), every: 60000},
];

function errorText(e) {
  return e.message === "history disabled"
    ? "History is off. Set HISTORY_ENABLE=true in .env." : e.message;
}
function fillNav(current) {
  $("pageNav").replaceChildren(...ROUTES.filter(r => r.nav).map(r =>
    el("a", {href: r.nav.href, text: r.nav.label,
             "aria-current": r === current ? "page" : null})));
}
function startPage() {
  const main = $("pageMain");
  const path = location.pathname.replace(/\/+$/, "");
  const route = ROUTES.find(r => r.path.test(path));
  fillNav(route);
  if (!route) { main.replaceChildren(note("Page not found")); return; }
  document.title = route.title + " – Flight reports";
  main.replaceChildren(note("Loading…"));

  let drawn = false, failed = null;
  const run = async () => {
    try {
      const nodes = await route.render(route.path.exec(path));
      main.replaceChildren(...nodes);
      drawn = true; failed = null;
    } catch (e) {
      // A failed refresh keeps the page and says so above it.
      const message = note((drawn ? "Could not refresh: " : "") + errorText(e));
      if (!drawn) main.replaceChildren(message);
      else if (failed) failed.replaceWith(message);
      else main.prepend(message);
      failed = message;
    }
  };
  run();
  if (route.every) {
    setupScheduler();
    schedule(route.title, run, route.every);
  }
}
startPage();
})();
