"use strict";
/* global $, api, fmtDateTime, getJSON, listItem */

(() => {
/* ---------- alert tuning (item 10) ----------
   Server-persisted (see app.py): this UI edits the whole tuning
   document; blank numeric fields mean "env default". */
const ALERT_RULE_LABELS = [
  ["emergency", "Emergency squawk"], ["military", "Military nearby"],
  ["watchlist", "Watchlist nearby"], ["plane-alert", "Plane-Alert nearby"],
  ["interesting", "Interesting detector"],
  ["coverage", "Coverage dead sector"],
  ["overhead-pass", "Overhead pass"], ["geofence", "Geofence entry/exit"],
  ["visitor", "First-seen / rare visitor"]];
let alertTuningState = null;   // last /api/alert-tuning payload
let alertTuningSeq = 0;
/* Every tuning read/write runs through this queue, and each
   write collects its document inside the queued task: two
   concurrent mutes used to collect from the same mutes list and
   PUT whole documents, so the second overwrote the first
   (lost update). Serialized, the second collect sees the first
   mute in alertTuningState. Refresh is queued too, so a GET
   cannot land between a PUT and its render and regress state. */
let alertTuningQueue = Promise.resolve();
function queueAlertTuning(task) {
  const run = () => task();
  const result = alertTuningQueue.then(run, run);
  alertTuningQueue = result.catch(() => {});
  return result;
}
/* Snapshot of the editable fields as last rendered from the
   server; a render that finds the fields differ (unsaved edits,
   or edits typed while a write was in flight) restores them
   after rendering instead of clobbering them. Reset forces. */
let alertTuningRenderedEdits = null;
const AT_FIELD_IDS = ["atRadius", "atCooldown",
                      "atPassRadius", "atPassEta"];
function captureAlertTuningEdits() {
  const values = {}, rules = {};
  for (const id of AT_FIELD_IDS) values[id] = $(id).value;
  for (const [id] of ALERT_RULE_LABELS) {
    const box = document.querySelector(
      '.at-rule-enabled[data-rule="' + id + '"]');
    const cd = document.querySelector(
      '.at-rule-cooldown[data-rule="' + id + '"]');
    rules[id] = {enabled: box ? box.checked : true,
                 cooldown: cd ? cd.value : ""};
  }
  return {values: values, rules: rules};
}
function alertTuningEditsKey(edits) {
  const norm = v => {
    const t = String(v).trim();
    return t === "" ? "" : (isFinite(Number(t)) ? String(Number(t)) : t);
  };
  const values = {}, rules = {};
  for (const id of AT_FIELD_IDS) values[id] = norm(edits.values[id]);
  for (const [id] of ALERT_RULE_LABELS)
    rules[id] = {enabled: edits.rules[id].enabled,
                 cooldown: norm(edits.rules[id].cooldown)};
  return JSON.stringify({values: values, rules: rules});
}
function restoreAlertTuningEdits(edits) {
  for (const id of AT_FIELD_IDS) $(id).value = edits.values[id];
  for (const [id] of ALERT_RULE_LABELS) {
    const box = document.querySelector(
      '.at-rule-enabled[data-rule="' + id + '"]');
    const cd = document.querySelector(
      '.at-rule-cooldown[data-rule="' + id + '"]');
    if (box) box.checked = edits.rules[id].enabled;
    if (cd) cd.value = edits.rules[id].cooldown;
  }
}
function atNumOrNull(id, scale) {
  const v = $(id).value.trim();
  if (v === "") return null;
  const n = Number(v);
  if (!isFinite(n) || n < 0) throw new Error(id + " must be 0 or more");
  return n * (scale || 1);
}
function collectAlertTuning() {
  const rules = {};
  for (const [id] of ALERT_RULE_LABELS) {
    const box = document.querySelector(
      '.at-rule-enabled[data-rule="' + id + '"]');
    const cd = document.querySelector(
      '.at-rule-cooldown[data-rule="' + id + '"]');
    let cooldown = null;
    if (cd && cd.value.trim() !== "") {
      const mins = Number(cd.value);
      if (!isFinite(mins) || mins < 0)
        throw new Error(id + " cooldown must be 0 or more minutes");
      cooldown = mins * 60;
    }
    rules[id] = {enabled: box ? box.checked : true,
                 cooldown_s: cooldown};
  }
  return {
    radius_nm: atNumOrNull("atRadius"),
    cooldown_s: atNumOrNull("atCooldown", 60),
    pass_radius_nm: atNumOrNull("atPassRadius"),
    pass_eta_min: atNumOrNull("atPassEta"),
    rules: rules,
    mutes: alertTuningState
      ? (alertTuningState.tuning.mutes || []).slice() : []
  };
}
function renderAlertTuning(data, opts) {
  const edits = captureAlertTuningEdits();
  const dirty = !(opts && opts.force) &&
    alertTuningRenderedEdits !== null &&
    alertTuningEditsKey(edits) !==
      alertTuningEditsKey(alertTuningRenderedEdits);
  alertTuningState = data;
  const t = data.tuning || {};
  renderAlertTuningFields(data);
  renderAlertRules(t.rules || {});
  renderAlertMutes(t.mutes || []);
  alertTuningRenderedEdits = captureAlertTuningEdits();
  if (dirty) restoreAlertTuningEdits(edits);
}
/* The four global numbers, their env-default placeholders and the
   "In force" line. */
function renderAlertTuningFields(data) {
  const t = data.tuning || {}, eff = data.effective || {};
  const env = data.env_defaults || {};
  const setNum = (id, v, scale) => {
    $(id).value = (v === null || v === undefined)
      ? "" : String(v / (scale || 1));
  };
  setNum("atRadius", t.radius_nm);
  setNum("atCooldown", t.cooldown_s, 60);
  setNum("atPassRadius", t.pass_radius_nm);
  setNum("atPassEta", t.pass_eta_min);
  $("atRadius").placeholder = "env: " + env.radius_nm;
  $("atCooldown").placeholder = "env: " + (env.cooldown_s / 60);
  $("atPassRadius").placeholder = "env: " + env.pass_radius_nm;
  $("atPassEta").placeholder = "env: " + env.pass_eta_min;
  $("atStatus").textContent =
    "In force: radius " + eff.radius_nm + " nm · cooldown " +
    Math.round(eff.cooldown_s / 60) + " min · pass " +
    eff.pass_radius_nm + " nm / " + eff.pass_eta_min + " min · " +
    (data.webhook_configured
      ? "webhook configured" : "no webhook configured (alerts " +
        "are recorded in Recent alerts only)") +
    (data.error ? " · " + data.error : "");
}
/* One row per rule (enabled box + cooldown), and the mute form's
   rule choices, filled once. */
function renderAlertRules(rules) {
  const wrap = $("atRules");
  wrap.innerHTML = "";
  for (const [id, label] of ALERT_RULE_LABELS) {
    const cfg = rules[id] || {enabled: true};
    const row = document.createElement("div");
    row.className = "alert-rule-row";
    const lab = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox"; box.className = "at-rule-enabled";
    box.dataset.rule = id; box.checked = cfg.enabled !== false;
    lab.appendChild(box);
    lab.appendChild(document.createTextNode(" " + label));
    const cd = document.createElement("input");
    cd.type = "number"; cd.min = "0"; cd.max = "10080"; cd.step = "1";
    cd.className = "at-rule-cooldown"; cd.dataset.rule = id;
    cd.placeholder = "global";
    cd.title = label + " cooldown in minutes (blank = global)";
    cd.setAttribute("aria-label", cd.title);
    if (cfg.cooldown_s !== null && cfg.cooldown_s !== undefined)
      cd.value = String(cfg.cooldown_s / 60);
    row.appendChild(lab); row.appendChild(cd);
    wrap.appendChild(row);
  }
  const ruleSel = $("atMuteRule");
  if (ruleSel.options.length <= 1)
    for (const [id, label] of ALERT_RULE_LABELS) {
      const opt = document.createElement("option");
      opt.value = id; opt.textContent = label;
      ruleSel.appendChild(opt);
    }
}
function renderAlertMutes(mutes) {
  const ul = $("atMutes");
  ul.innerHTML = "";
  if (!mutes.length)
    ul.appendChild(listItem("no mutes", null, "muted"));
  for (const m of mutes) ul.appendChild(muteRow(m));
}
function muteRow(m) {
  const li = document.createElement("li");
  li.className = "mute-row";
  const span = document.createElement("span");
  span.textContent =
    (m.hex ? String(m.hex).toUpperCase() : "any hex") + " · " +
    (m.rule || "any rule") + " · " +
    (m.expires_at ? "until " + fmtDateTime(m.expires_at)
                  : "no expiry");
  const btn = document.createElement("button");
  btn.type = "button"; btn.textContent = "✕";
  btn.title = "Remove mute";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await queueAlertTuning(async () => {
        const doc = collectAlertTuning();
        /* Match by value at execution time, not the render-time
           index: a queued mute add/remove ahead of this one
           shifts indices. Already gone = nothing to write. */
        const idx = doc.mutes.findIndex(x =>
          x.hex === m.hex && x.rule === m.rule &&
          x.expires_at === m.expires_at);
        if (idx < 0) return;
        doc.mutes.splice(idx, 1);
        await putAlertTuning(doc);
      });
      $("atMsg").textContent = "mute removed";
    } catch (e) {
      btn.disabled = false;
      $("atMsg").textContent = "failed: " + e.message;
    }
  });
  li.appendChild(span); li.appendChild(btn);
  return li;
}
async function refreshAlertTuningNow() {
  const seq = ++alertTuningSeq;
  try {
    const data = await getJSON("/api/alert-tuning");
    if (seq === alertTuningSeq) renderAlertTuning(data);
  } catch (e) {
    if (seq === alertTuningSeq) $("atStatus").textContent =
      "alert tuning unavailable — " + e.message;
  }
}
function refreshAlertTuning() {
  return queueAlertTuning(refreshAlertTuningNow);
}
async function putAlertTuning(doc) {
  const seq = ++alertTuningSeq;  // a write beats any in-flight GET
  const data = await api("PUT", "/api/alert-tuning", doc);
  if (seq === alertTuningSeq) renderAlertTuning(data);
  return data;
}
async function saveAlertTuningFromUI() {
  try {
    await queueAlertTuning(async () => {
      await putAlertTuning(collectAlertTuning());
    });
    $("atMsg").textContent =
      "saved — the webhook engine uses these values now";
  } catch (e) { $("atMsg").textContent = "save failed: " + e.message; }
}
async function muteAlertHex(hex, seconds) {
  try {
    await queueAlertTuning(async () => {
      if (!alertTuningState) await refreshAlertTuningNow();
      if (!alertTuningState)
        throw new Error("couldn't load alert tuning — try again");
      const doc = collectAlertTuning();
      doc.mutes.push({hex: String(hex).toLowerCase(), rule: null,
                      expires_at: Math.floor(Date.now() / 1000) + seconds});
      await putAlertTuning(doc);
    });
    $("atMsg").textContent = "muted " + String(hex).toUpperCase() +
      " for " + Math.round(seconds / 3600) + " h";
  } catch (e) { $("atMsg").textContent = "mute failed: " + e.message; }
}
function wireAlertTuning() {
  $("atSave").addEventListener("click", saveAlertTuningFromUI);
  $("atRefresh").addEventListener("click", refreshAlertTuning);
  $("atReset").addEventListener("click", async () => {
    if (!window.confirm("Reset alert tuning to the .env defaults " +
          "(clears rule toggles, cooldowns and mutes)?")) return;
    try {
      await queueAlertTuning(async () => {
        const seq = ++alertTuningSeq;
        const data = await api(
          "POST", "/api/alert-tuning/reset", {});
        if (seq === alertTuningSeq)
          renderAlertTuning(data, {force: true});
      });
      $("atMsg").textContent = "reset to env defaults";
    } catch (e) { $("atMsg").textContent = "reset failed: " + e.message; }
  });
  $("atMuteAdd").addEventListener("click", async () => {
    const hex = $("atMuteHex").value.trim().toLowerCase();
    const rule = $("atMuteRule").value || null;
    if (!hex && !rule) {
      $("atMsg").textContent = "give a hex, a rule, or both";
      return;
    }
    if (hex && !/^~?[0-9a-z-]{1,16}$/.test(hex)) {
      $("atMsg").textContent = "bad hex";
      return;
    }
    const expiry = $("atMuteExpiry").value;
    try {
      await queueAlertTuning(async () => {
        if (!alertTuningState) await refreshAlertTuningNow();
        if (!alertTuningState)
          throw new Error("couldn't load alert tuning — try again");
        const doc = collectAlertTuning();
        doc.mutes.push({hex: hex || null, rule: rule,
          expires_at: expiry
            ? Math.floor(Date.now() / 1000) + parseInt(expiry, 10)
            : null});
        await putAlertTuning(doc);
      });
      if ($("atMuteHex").value.trim().toLowerCase() === hex)
        $("atMuteHex").value = "";
      $("atMsg").textContent = "mute added";
    } catch (e) { $("atMsg").textContent = "mute failed: " + e.message; }
  });
  $("alertTuningSection").addEventListener("toggle", () => {
    if ($("alertTuningSection").open) refreshAlertTuning();
  });
}

Object.assign(globalThis, {
  refreshAlertTuning, muteAlertHex, wireAlertTuning,
});
})();
