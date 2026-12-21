"use strict";
/* global $, defaultWatchlist, detailHex, getJSON, historyOffNote,
   mutedNote, parseWatchData, renderWatchlistList, watchApi, watchKeys,
   watchState:writable, watchlistSeq:writable */

(() => {
/* ----- detail-panel star: the default watchlist toggle and the
   per-list checkboxes under it (data in panels/watchlists.js) ----- */
function starStateFor(ac) {
  if (!watchState)
    return {on: false, envOnly: false, mine: [], env: [],
            inDefault: false, lists: []};
  const keys = watchKeys(ac);
  const env = keys.filter(k => watchState.env.has(k));
  const inLists = watchState.lists
    .filter(l => keys.some(k => l.entries.has(k)));
  const enabledLists = inLists.filter(l => l.enabled);
  const mine = keys.filter(k => watchState.mine.has(k));
  const def = defaultWatchlist();
  return {on: enabledLists.length > 0 || env.length > 0,
          envOnly: enabledLists.length === 0 && env.length > 0,
          mine: mine, env: env, lists: inLists,
          inDefault: !!def && inLists.includes(def)};
}
function paintStar(ac) {
  const btn = $("detailStar");
  if (!btn || !ac || detailHex !== ac.hex) return;
  const st = starStateFor(ac);
  const def = defaultWatchlist();
  btn.dataset.hex = ac.hex;
  btn.classList.toggle("on", st.on);
  btn.setAttribute("aria-pressed", st.on ? "true" : "false");
  const label = !watchState
    ? "Add this airframe to the watchlist"
    : st.inDefault
      ? "Remove this airframe from the default watchlist (" +
        (def ? def.name : "") + ")"
      : "Add this airframe to the default watchlist (" +
        (def ? def.name : "") + ")" +
        (st.on ? " — already on: " +
          st.lists.filter(l => l.enabled).map(l => l.name)
            .concat(st.env.length ? ["server env"] : []).join(", ")
               : "");
  btn.title = label;
  btn.setAttribute("aria-label", label);
  renderStarLists(ac);
}
function renderStarLists(ac) {
  const box = $("starLists");
  if (!box) return;
  box.innerHTML = "";
  if (!watchState || !ac || detailHex !== ac.hex) return;
  const keys = watchKeys(ac);
  const head = document.createElement("span");
  head.className = "muted";
  head.textContent = "Watchlists:";
  box.appendChild(head);
  for (const lst of watchState.lists) {
    const lab = document.createElement("label");
    lab.className = "inline star-list";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = keys.some(k => lst.entries.has(k));
    cb.title = (cb.checked ? "Remove from " : "Add to ") + lst.name +
      (lst.enabled ? "" : " (list disabled)");
    cb.addEventListener("change", () =>
      setWatchlistMembership(ac, lst, cb.checked, cb));
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(
      " " + lst.name +
      (lst.id === watchState.defaultId ? " (default)" : "") +
      (lst.enabled ? "" : " (off)")));
    box.appendChild(lab);
  }
  if (keys.some(k => watchState.env.has(k))) {
    const note = document.createElement("span");
    note.className = "muted";
    note.textContent = "also on server-env list (read-only)";
    box.appendChild(note);
  }
}
async function ensureWatchState(ac) {
  if (watchState) { paintStar(ac); return; }
  const seq = ++watchlistSeq;
  try {
    const data = await getJSON("/api/watchlists");
    if (seq !== watchlistSeq) return;
    watchState = parseWatchData(data);
    renderWatchlistList();
  } catch (e) {
    /* Star stays outline; toggle will surface errors. The list
       still needs an answer, not a stuck "loading…". */
    if (seq === watchlistSeq)
      mutedNote($("watchlistList"), historyOffNote(e));
  }
  paintStar(ac);   // no-ops if user already switched aircraft
}
async function setWatchlistMembership(ac, lst, add, control) {
  const msg = $("starMsg");
  if (control) control.disabled = true;
  try {
    if (add) {
      await watchApi("POST", "/api/watchlists/" +
        encodeURIComponent(lst.id) + "/entries",
        {entry: String(ac.hex).toUpperCase()});
    } else {
      for (const entry of watchKeys(ac).filter(k => lst.entries.has(k)))
        await watchApi("DELETE", "/api/watchlists/" +
          encodeURIComponent(lst.id) + "/entries?entry=" +
          encodeURIComponent(entry));
    }
    if (detailHex === ac.hex) msg.textContent = "";
  } catch (e) {
    if (detailHex === ac.hex)
      msg.textContent = "watchlist update failed: " + e.message;
    renderWatchlistList();  // restore checkbox truth
  } finally {
    if (control) control.disabled = false;
    paintStar(ac);
  }
}
async function toggleStar(ac) {
  const btn = $("detailStar"), msg = $("starMsg");
  if (!ac || detailHex !== ac.hex || btn.disabled) return;
  msg.textContent = "";
  btn.disabled = true;
  try {
    if (!watchState) await ensureWatchState(ac);
    if (!watchState) {
      // Toggling blind could add a duplicate hex for an airframe
      // already watchlisted by registration/callsign, or fight an
      // env entry we cannot see. Refuse and let the user retry.
      msg.textContent = "couldn't load the watchlists — try again";
      return;
    }
    const def = defaultWatchlist();
    const st = starStateFor(ac);
    await setWatchlistMembership(ac, def, !st.inDefault, null);
    const after = starStateFor(ac);
    if (detailHex === ac.hex && after.on && !after.inDefault)
      msg.textContent = "still watchlisted via " +
        after.lists.filter(l => l.enabled).map(l => l.name)
          .concat(after.env.length ? ["server env"] : []).join(", ");
  } finally {
    btn.disabled = false;
    paintStar(ac);   // guarded: won't paint over another aircraft
  }
}

Object.assign(globalThis, {
  starStateFor, paintStar, ensureWatchState, toggleStar,
});
})();
