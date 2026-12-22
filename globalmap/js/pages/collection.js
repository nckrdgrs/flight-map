"use strict";
/* global getJSON, el, note, section, fmtCount, fmtDate */

(() => {
/* ---------- Collection: which aircraft types were caught ---------- */
const CATEGORIES = {
  widebody: "Widebodies", narrowbody: "Narrowbodies", regional: "Regional jets",
  turboprop: "Turboprops", bizjet: "Business jets", ga: "Light aircraft",
  helicopter: "Helicopters", military: "Military", glider: "Gliders",
};
const SHOW = {All: () => true, Caught: n => n > 0, Missing: n => n === 0};

function typeCell(entry) {
  const icon = el("span", {class: "type-icon", "aria-hidden": "true"});
  // Icon names are limited to [a-z0-9_-] by the server.
  icon.style.setProperty("--type-icon", 'url("/icons/' + entry.icon + '.svg")');
  return el("li", {class: "type-cell" + (entry.aircraft ? "" : " missing"),
                   title: entry.aircraft ? "First caught " + fmtDate(entry.first_ts)
                     : "Not caught yet"},
    icon, el("b", {text: entry.t}),
    el("span", {class: "muted", text: fmtCount(entry.aircraft)}));
}
async function renderCollection() {
  const data = await getJSON("/api/collection");
  const groups = data.groups.map(g => ({types: g.types,
    title: (CATEGORIES[g.category] || g.category) +
      " (" + g.caught + " of " + g.total + ")"}));
  if (data.extra.length) groups.push({types: data.extra,
    title: "Also caught, outside the list (" + data.extra.length + ")"});
  for (const g of groups) {
    g.cells = g.types.map(typeCell);
    g.node = section(g.title, el("ul", {class: "type-grid"}, g.cells));
  }

  const none = note("No type matches.");
  const search = el("input", {type: "search", placeholder: "Type, e.g. B738",
                              "aria-label": "Search a type", on: {input: apply}});
  let show = "All";
  const buttons = Object.keys(SHOW).map(name => el("button",
    {type: "button", text: name, on: {click: () => { show = name; apply(); }}}));
  function apply() {
    const text = search.value.trim().toUpperCase();
    let any = false;
    for (const g of groups) {
      let shown = false;
      g.types.forEach((entry, i) => {
        const ok = SHOW[show](entry.aircraft) && entry.t.includes(text);
        g.cells[i].hidden = !ok;
        shown = shown || ok;
      });
      g.node.hidden = !shown;
      any = any || shown;
    }
    none.hidden = any;
    for (const b of buttons)
      b.setAttribute("aria-pressed", String(b.textContent === show));
  }
  apply();
  return [el("h1", {text: "Caught " + data.caught + " of " + data.total + " types"}),
          data.caught || data.extra.length ? null : note("No aircraft recorded yet."),
          el("div", {class: "type-filter"}, buttons, search),
          none, ...groups.map(g => g.node)].filter(Boolean);
}

Object.assign(globalThis, {
  renderCollection,
});
})();
