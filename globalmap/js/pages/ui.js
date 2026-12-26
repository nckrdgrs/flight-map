"use strict";
/* global getJSON, safeUrl */

(() => {
/* ---------- building blocks of the report pages ----------
   Everything is built with el(), which only ever sets textContent:
   callsigns, names and notes come from outside sources. */
function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "href") node.href = safeUrl(value);
    else if (key === "on")
      for (const [ev, fn] of Object.entries(value)) node.addEventListener(ev, fn);
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter(c => c != null));
  return node;
}
function note(text) { return el("p", {class: "page-note", text}); }
function section(title, ...children) {
  return el("section", null, el("h2", {text: title}), ...children);
}
/* items: [{label, value, sub}] */
function tiles(items) {
  return el("div", {class: "tiles"}, items.map(t =>
    el("div", {class: "tile"},
      el("span", {class: "muted", text: t.label}),
      el("span", {class: "tile-value", text: t.value}),
      t.sub ? el("span", {class: "muted", text: t.sub}) : null)));
}
/* columns: [{title, cell(row) -> text or node}] */
function table(columns, rows) {
  return el("table", null,
    el("thead", null, el("tr", null,
      columns.map(c => el("th", {scope: "col", text: c.title})))),
    el("tbody", null, rows.map(row => el("tr", null,
      columns.map(c => el("td", null, c.cell(row)))))));
}
/* items: [{label, n, href, current}], largest first or not; bars
   share one scale; href and current (the chosen one) are optional. */
function barList(items) {
  const max = Math.max(1, ...items.map(i => i.n));
  return el("ul", {class: "bars"}, items.map(i => {
    const bar = el("span");
    bar.style.width = 100 * i.n / max + "%";
    return el("li", null, i.href ? el("a", {href: i.href, text: i.label,
                                              "aria-current": i.current ? "true" : null})
      : el("span", {text: i.label}),
      el("span", {class: "bar-track", "aria-hidden": "true"}, bar),
      el("span", {text: fmtCount(i.n)}));
  }));
}
/* items: [{key, n, name, code}] as the API sends top lists; only
   countries have a code. */
function keyBars(items) {
  return items.length ? barList(items.map(i => ({
    label: i.name ? i.name + " (" + i.key + ")" : i.key, n: i.n,
    href: i.code ? countryUrl(i.code) : null})))
    : note("None identified.");
}
function fmtCount(n) { return n == null ? "—" : n.toLocaleString(); }
function fmtWhen(ts) {
  return new Date(ts * 1000).toLocaleTimeString([],
    {hour: "2-digit", minute: "2-digit"});
}
/* "2026-12-22" -> "Tuesday, December 22, 2026" in the reader's
   language. Read as UTC, so no time zone can move the date. */
function fmtDay(text) {
  return new Date(text + "T00:00:00Z").toLocaleDateString([], {timeZone: "UTC",
    weekday: "long", day: "numeric", month: "long", year: "numeric"});
}
/* A time -> "Dec 22, 2026" in the reader's language and zone. */
function fmtDate(ts) {
  return new Date(ts * 1000).toLocaleDateString([],
    {day: "numeric", month: "short", year: "numeric"});
}
const fmtDayTime = ts => fmtDate(ts) + ", " + fmtWhen(ts);
const fmtFeet = alt => alt == null ? "—" : fmtCount(Math.round(alt)) + " ft";
/* options: [[value, text]]; onChange gets the new value. */
function choice(label, options, value, onChange) {
  return el("label", {class: "choice"}, label + " ",
    el("select", {autocomplete: "off", on: {change: ev => onChange(ev.target.value, ev.target)}},
      options.map(([v, text]) =>
        el("option", {value: v, text, selected: v === value ? "" : null}))));
}
/* Filters kept in the address, so a filtered page can be linked.
   filters: [{name, label, options}], the first option the default.
   Any change leads back to the first page of a list.
   Returns {values: {name: value}, bar, href(changes)}. */
function pageFilters(filters) {
  const query = new URLSearchParams(location.search);
  const href = changes => {
    const next = new URLSearchParams(query);
    next.delete("page");
    for (const [name, value] of Object.entries(changes))
      if (value) next.set(name, value); else next.delete(name);
    return location.pathname + (next.size ? "?" + next : "");
  };
  const values = {};
  const bar = el("div", {class: "page-filters"}, filters.map(({name, label, options}) => {
    const asked = query.get(name);
    const value = options.some(([v]) => v === asked) ? asked : options[0][0];
    values[name] = value;
    return choice(label, options, value, (chosen, select) => {
      select.value = value;     // what "back" shows again
      location.assign(href({[name]: chosen}));
    });
  }));
  return {values, bar, href};
}
function aircraftName(row) { return row.flight || row.r || row.hex; }
function aircraftUrl(row) { return "/aircraft/" + encodeURIComponent(row.hex); }
function countryUrl(code) { return "/country/" + code; }
function aircraftLink(row) {
  return el("a", {href: aircraftUrl(row),
                  class: row.military ? "mil-text" : null,
                  text: aircraftName(row)});
}

/* ---------- photos ----------
   At most PHOTO_JOBS lookups run at once. Each hex is asked for once
   per page load, so a page that refreshes itself reuses the answer
   (null: no photo, or the lookup failed). */
const PHOTO_JOBS = 2;
const photos = new Map();        // hex -> photo or null, once known
const photoWaiting = new Map();  // hex -> [callback]
const photoQueue = [];
let photoRunning = 0;
function withPhoto(hex, done) {
  if (photos.has(hex)) { done(photos.get(hex)); return; }
  if (photoWaiting.has(hex)) { photoWaiting.get(hex).push(done); return; }
  photoWaiting.set(hex, [done]);
  photoQueue.push(hex);
  nextPhoto();
}
async function nextPhoto() {
  if (photoRunning >= PHOTO_JOBS || !photoQueue.length) return;
  const hex = photoQueue.shift();
  photoRunning++;
  let photo = null;
  try { photo = ((await getJSON("/api/photo/" + hex)).photos || [])[0] || null; }
  catch (e) { /* a card without a photo */ }
  photoRunning--;
  photos.set(hex, photo);
  for (const done of photoWaiting.get(hex)) done(photo);
  photoWaiting.delete(hex);
  nextPhoto();
}
/* A card for one aircraft. Planespotters' terms: always credit the
   photographer and link to the photo's page. */
function photoCard(row, caption) {
  const card = el("figure", {class: "photo-card"},
    el("figcaption", null,
      row.hex ? aircraftLink(row) : el("b", {text: row.t}),
      caption ? el("span", {class: "muted", text: caption}) : null));
  if (!/^[0-9a-f]{6}$/i.test(row.hex || "")) return card;
  withPhoto(row.hex, photo => {
    const src = photo && safeUrl(photo.thumbnail);
    if (!src || !safeUrl(photo.link)) return;
    const credit = "Photo: " + (photo.photographer || "unknown") + " / Planespotters.net";
    const link = el("a", {href: photo.link, target: "_blank", rel: "noopener"});
    const img = el("img", {src, alt: "Photo of " + aircraftName(row),
                           on: {error: () => link.remove()}});
    link.append(img);
    card.prepend(link);
    card.lastChild.append(el("a", {class: "muted", href: photo.link,
      target: "_blank", rel: "noopener", text: credit}));
  });
  return card;
}

Object.assign(globalThis, {
  el, note, section, tiles, table, barList, keyBars, fmtCount, fmtWhen, fmtDay,
  fmtDate, fmtDayTime, fmtFeet, choice, pageFilters, aircraftUrl, countryUrl,
  aircraftLink, photoCard,
});
})();
