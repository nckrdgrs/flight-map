"use strict";
/* global el, fmtCount */

(() => {
/* ---------- SVG charts of the report pages ----------
   The drawing stretches to the section's width; labels are HTML
   below it, so text keeps its size on a phone. */
const SVG_NS = "http://www.w3.org/2000/svg";
const PLOT_H = 100;
/* The labels of a chart by clock hour. */
const HOURS = [...Array(24).keys()].map(h => String(h).padStart(2, "0") + ":00");
function svg(tag, attrs, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}
/* One column per value. labels: one text each; every `every`-th is
   printed, all appear in the hover text. unit: what is counted. */
function columnChart(values, {labels, unit, every = 1}) {
  const max = Math.max(1, ...values);
  const peak = values.indexOf(Math.max(...values));
  const columns = values.map((v, i) => {
    const h = PLOT_H * v / max;
    const title = svg("title", {});
    title.textContent = labels[i] + ": " + fmtCount(v) + " " + unit;
    return svg("g", {}, title,
      svg("rect", {class: "hit", x: i, y: 0, width: 1, height: PLOT_H}),
      svg("rect", {class: "mark", x: i + 0.06, y: PLOT_H - h, width: 0.88, height: h}));
  });
  return el("figure", {class: "page-chart"},
    el("figcaption", {class: "muted", text: "Highest: " + fmtCount(values[peak]) +
                      " " + unit + " (" + labels[peak] + ")"}),
    svg("svg", {viewBox: "0 0 " + values.length + " " + PLOT_H,
                preserveAspectRatio: "none", role: "img",
                "aria-label": "Column chart of " + values.length + " values, " + unit +
                  ". Highest " + fmtCount(values[peak]) + " at " + labels[peak] + "."},
      ...columns),
    el("div", {class: "chart-labels", "aria-hidden": "true"},
      labels.map((text, i) => el("span", {text: i % every ? "" : text}))));
}
/* A line from zero over values, of which null ones leave a gap.
   labels, unit and every as in columnChart; digits: decimals. */
function lineChart(values, {labels, unit, digits = 0, every = 1}) {
  const text = v => v.toLocaleString([], {maximumFractionDigits: digits});
  const known = values.filter(v => v != null);
  const peak = Math.max(...known), top = Math.max(1, peak);
  let path = "";
  values.forEach((v, i) => {
    if (v == null) return;
    const y = PLOT_H * (1 - 0.95 * v / top);
    // "h0" makes a day between two gaps a dot.
    path += (values[i - 1] == null ? "M" : "L") + (i + 0.5) + " " + y + "h0";
  });
  const days = values.map((v, i) => {
    const title = svg("title", {});
    title.textContent = labels[i] + ": " + (v == null ? "no data" : text(v) + " " + unit);
    return svg("g", {}, title,
      svg("rect", {class: "hit", x: i, y: 0, width: 1, height: PLOT_H}),
      svg("path", {class: "crosshair", d: "M" + (i + 0.5) + " 0V" + PLOT_H}));
  });
  const highest = text(peak) + " " + unit + " (" + labels[values.indexOf(peak)] + ")";
  return el("figure", {class: "page-chart"},
    el("figcaption", {class: "muted", text: "Highest: " + highest}),
    svg("svg", {viewBox: "0 0 " + values.length + " " + PLOT_H,
                preserveAspectRatio: "none", role: "img",
                "aria-label": "Line chart of " + values.length + " values. Highest " +
                  highest + "."},
      svg("path", {class: "line", d: path}), ...days),
    el("div", {class: "chart-labels", "aria-hidden": "true"},
      labels.map((label, i) => el("span", {text: i % every ? "" : label}))));
}

/* One cell per value, stronger for more. rows: [{label, values}];
   null values leave a gap. labels (one per column), unit and every as
   in columnChart. */
function heatmapChart(rows, {labels, unit, every = 1}) {
  const cells = rows.flatMap((row, y) => row.values.map((v, x) =>
    ({v, x, y, name: row.label + " " + labels[x]}))).filter(c => c.v != null);
  const low = cells.reduce((a, b) => b.v < a.v ? b : a);
  const high = cells.reduce((a, b) => b.v > a.v ? b : a);
  const count = c => fmtCount(Math.round(c.v)) + " " + unit;
  const marks = cells.map(c => {
    const title = svg("title", {});
    title.textContent = c.name + ": " + count(c);
    const share = high.v > low.v ? (c.v - low.v) / (high.v - low.v) : 1;
    return svg("rect", {class: "mark", x: c.x + 0.04, y: c.y + 0.04, width: 0.92,
                        height: 0.92, "fill-opacity": (0.12 + 0.88 * share).toFixed(2)},
               title);
  });
  const highest = count(high) + " (" + high.name + ")";
  return el("figure", {class: "page-chart heatmap"},
    el("figcaption", {class: "muted", text: "Highest: " + highest}),
    el("div", {class: "heatmap-rows", "aria-hidden": "true"},
      rows.map(row => el("span", {text: row.label}))),
    svg("svg", {viewBox: "0 0 " + labels.length + " " + rows.length,
                preserveAspectRatio: "none", role: "img",
                "aria-label": "Heatmap. Highest: " + highest + "."}, ...marks),
    el("div", {class: "chart-labels", "aria-hidden": "true"},
      labels.map((text, i) => el("span", {text: i % every ? "" : text}))),
    el("div", {class: "heatmap-scale muted"}, fmtCount(Math.round(low.v)),
      el("span", {"aria-hidden": "true"}), count(high)));
}

/* ---------- range by bearing ----------
   sectors, previous: [{bearing_deg, max_nm}] around the compass;
   previous may be null. dead: /api/coverage's dead_sectors. */
const POLAR_R = 100;
function polarChart(sectors, previous, dead) {
  const half = 180 / sectors.length;
  const usual = d => d.prev_max_nm || d.neighbour_median_nm || 0;
  const top = Math.max(1, ...sectors.concat(previous || []).map(s => s.max_nm),
                       ...dead.map(usual));
  const at = (deg, nm) => {
    const a = deg * Math.PI / 180, r = POLAR_R * nm / top;
    return (r * Math.sin(a)).toFixed(2) + " " + (-r * Math.cos(a)).toFixed(2);
  };
  // The outer edge of one sector, from its left to its right side.
  const edge = (deg, nm) => {
    const r = (POLAR_R * nm / top).toFixed(2);
    return at(deg - half, nm) + "A" + r + " " + r + " 0 0 1 " + at(deg + half, nm);
  };
  const wedge = (deg, nm) => "M0 0L" + edge(deg, nm) + "Z";
  const step = top > 300 ? 100 : top > 150 ? 50 : 25;
  const rings = [];
  for (let nm = step; nm <= top; nm += step) {
    const label = svg("text", {class: "ring-label", x: 2, y: 8 - POLAR_R * nm / top});
    label.textContent = nm;
    rings.push(svg("circle", {class: "ring", r: POLAR_R * nm / top}), label);
  }
  const compass = [["N", 0, -104], ["E", 107, 3], ["S", 0, 111], ["W", -107, 3]]
    .map(([name, x, y]) => {
      const label = svg("text", {class: "compass", x, y});
      label.textContent = name;
      return label;
    });
  const hits = sectors.map((s, i) => {
    const title = svg("title", {}), before = previous && previous[i];
    title.textContent = s.bearing_deg + "°: " + fmtCount(s.max_nm) + " nm" +
      (before ? ", before " + fmtCount(before.max_nm) + " nm" : "");
    return svg("path", {class: "hit", d: wedge(s.bearing_deg, top)}, title);
  });
  return svg("svg", {class: "polar", viewBox: "-115 -115 230 230", role: "img",
                     "aria-label": "Range by bearing, up to " +
                       fmtCount(Math.max(...sectors.map(s => s.max_nm))) + " nm."},
    ...sectors.map(s => svg("path", {class: "mark", d: wedge(s.bearing_deg, s.max_nm)})),
    ...rings, ...compass,
    ...(previous ? [svg("path", {class: "previous", d: "M" + previous.map(s =>
      edge(s.bearing_deg, s.max_nm)).join("L") + "Z"})] : []),
    ...dead.map(d => svg("path", {class: "dead", d: wedge(d.bearing_deg, usual(d))})),
    ...hits);
}

Object.assign(globalThis, {
  HOURS, columnChart, lineChart, heatmapChart, polarChart,
});
})();
