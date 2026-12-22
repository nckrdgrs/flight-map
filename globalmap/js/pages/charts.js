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

Object.assign(globalThis, {
  HOURS, columnChart,
});
})();
