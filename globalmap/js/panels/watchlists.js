"use strict";
/* global $, api, applyFilters, detailHex, entries, getJSON,
   historyOffNote, listItem, mutedNote, paintStar, refreshIcons,
   savedWatchlistFilter:writable */
/* exported watchState, watchlistSeq */

/* ----- named watchlists: data, API and the Watchlists section ----- */
/* watchState: {lists: [{id,name,enabled,entries:Set}], defaultId,
   env: Set, mine: Set(enabled union)} from /api/watchlists.
   The env list is read-only and always enabled. The star toggles
   the default list; the checkboxes under it add/remove the
   airframe (by hex; removal clears hex/reg/callsign matches)
   in specific lists. */
let watchState = null;
let watchlistSeq = 0;

(() => {
function watchKeys(ac) {
  const keys = [ac.hex, ac.r, String(ac.flight || "").trim()]
    .filter(v => typeof v === "string" && v.trim())
    .map(v => v.trim().toUpperCase());
  /* Mirror the server's short-hex zero-fill alias (entry ABC12
     matches hex 0ABC12 in alerts/passes/cold): without it the
     ring/filter/star disagreed with the server for the same
     aircraft. Both directions, hex key only. */
  const hex = typeof ac.hex === "string"
    ? ac.hex.trim().toUpperCase() : "";
  const m = hex.match(/^(~?)([0-9A-F]{1,6})$/);
  if (m) {
    if (m[2].length < 6) keys.push(m[1] + m[2].padStart(6, "0"));
    const stripped = m[2].replace(/^0+(?=[0-9A-F])/, "");
    if (stripped !== m[2]) keys.push(m[1] + stripped);
  }
  return keys;
}
function parseWatchData(data) {
  const env = new Set((Array.isArray(data && data.env_list &&
      data.env_list.entries) ? data.env_list.entries : [])
    .map(x => String(x).toUpperCase()));
  let lists = [];
  if (data && Array.isArray(data.lists)) {
    lists = data.lists.filter(l => l && typeof l.id === "string")
      .map(l => ({id: l.id, name: String(l.name || l.id),
                  enabled: l.enabled !== false,
                  entries: new Set((Array.isArray(l.entries)
                    ? l.entries : [])
                    .map(x => String(x).toUpperCase()))}));
  }
  if (!lists.length)
    lists = [{id: "default", name: "Watchlist", enabled: true,
              entries: new Set()}];
  let defaultId = data && data.default_list_id;
  if (!lists.some(l => l.id === defaultId)) defaultId = lists[0].id;
  const mine = new Set();
  for (const l of lists) if (l.enabled)
    for (const e of l.entries) mine.add(e);
  return {lists: lists, defaultId: defaultId, env: env, mine: mine};
}
function defaultWatchlist() {
  if (!watchState) return null;
  return watchState.lists.find(l => l.id === watchState.defaultId)
    || watchState.lists[0] || null;
}
async function watchApi(method, url, body) {
  /* Claim the seq at issue time, not on response: two quick
     mutations whose responses arrive out of order used to apply
     the stale one last, leaving ring/filter/star wrong until
     reload. A stale response now triggers a refetch so the UI
     converges on server truth either way. */
  const seq = ++watchlistSeq;
  const data = await api(method, url, body);
  if (data) {
    if (seq === watchlistSeq) {
      watchState = parseWatchData(data);
      renderWatchlistList();
    } else {
      refreshWatchlist();
    }
  }
  return data;
}
function renderWatchlistFilterOptions() {
  const sel = $("fWatchlistList");
  if (!sel) return;
  const want = sel.value || savedWatchlistFilter || "";
  sel.innerHTML = "";
  const add = (value, text) => {
    const o = document.createElement("option");
    o.value = value; o.textContent = text; sel.appendChild(o);
  };
  add("", "All enabled lists + server env");
  if (watchState) {
    for (const l of watchState.lists)
      add(l.id, l.name + (l.enabled ? "" : " (disabled)") +
          " — " + l.entries.size);
    if (watchState.env.size)
      add("env", "Server env (read-only) — " + watchState.env.size);
  }
  sel.value = [...sel.options].some(o => o.value === want) ? want : "";
  /* Before the watchlist fetch lands the only option is "", so
     adopting sel.value here would erase a restored/saved-view
     selection before it ever had a chance to apply. Keep the
     pending value until real options exist. */
  if (watchState) savedWatchlistFilter = sel.value;
  else if (want) savedWatchlistFilter = want;
  const addSel = $("watchListSelect");
  if (addSel && watchState) {
    const wantAdd = addSel.value || watchState.defaultId;
    addSel.innerHTML = "";
    for (const l of watchState.lists) {
      const o = document.createElement("option");
      o.value = l.id;
      o.textContent = l.name +
        (l.id === watchState.defaultId ? " (default)" : "") +
        (l.enabled ? "" : " (disabled)");
      addSel.appendChild(o);
    }
    addSel.value = [...addSel.options]
      .some(o => o.value === wantAdd) ? wantAdd : watchState.defaultId;
  }
}
/* Shared by refreshWatchlist and ensureWatchState: whichever
   fetch wins watchlistSeq renders, so opening a detail before
   the init refresh lands cannot leave the list stuck on
   "loading…" when its seq bump makes the init response stale. */
function renderWatchlistList() {
  const box = $("watchlistList");
  if (detailHex && entries.get(detailHex))
    paintStar(entries.get(detailHex).ac);
  refreshIcons(); applyFilters();
  renderWatchlistFilterOptions();
  if (!box) return;
  box.innerHTML = "";
  if (!watchState) {
    box.appendChild(listItem("watchlists unavailable", null, "muted"));
    return;
  }
  for (const lst of watchState.lists) box.appendChild(watchListBlock(lst));
  if (watchState.env.size) box.appendChild(envListBlock());
}
/* One list's entries; listId null for the read-only env list (no
   remove buttons). */
function watchEntryList(items, listId) {
  const ul = document.createElement("ul");
  ul.className = "list scroll-box watch-entries";
  if (!items.length)
    ul.appendChild(listItem("empty — add a hex, registration or callsign",
                            null, "muted"));
  for (const entry of items) {
    const li = document.createElement("li");
    li.className = "watch-row";
    const span = document.createElement("span");
    span.textContent = String(entry);
    li.appendChild(span);
    if (listId) li.appendChild(removeEntryButton(listId, entry));
    ul.appendChild(li);
  }
  return ul;
}
function removeEntryButton(listId, entry) {
  const btn = document.createElement("button");
  btn.type = "button"; btn.textContent = "✕";
  btn.title = "Remove " + entry;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await watchApi("DELETE", "/api/watchlists/" +
        encodeURIComponent(listId) + "/entries?entry=" +
        encodeURIComponent(entry));
    } catch (e) {
      btn.disabled = false;
      $("watchMsg").textContent = "delete failed: " + e.message;
    }
  });
  return btn;
}
/* A named list: enabled box, name, size, actions, then its entries. */
function watchListBlock(lst) {
  const block = document.createElement("div");
  block.className = "watch-list-block";
  const head = document.createElement("div");
  head.className = "watch-list-head";
  const lab = document.createElement("label");
  lab.className = "inline";
  const cb = document.createElement("input");
  cb.type = "checkbox"; cb.checked = lst.enabled;
  cb.title = "Enabled lists drive rings, filter and alerts";
  cb.addEventListener("change", async () => {
    cb.disabled = true;
    try {
      await watchApi("POST", "/api/watchlists/" +
        encodeURIComponent(lst.id), {enabled: cb.checked});
    } catch (e) {
      cb.disabled = false; cb.checked = lst.enabled;
      $("watchMsg").textContent = "update failed: " + e.message;
    }
  });
  lab.appendChild(cb);
  const name = document.createElement("b");
  name.textContent = " " + lst.name;
  lab.appendChild(name);
  head.appendChild(lab);
  const meta = document.createElement("span");
  meta.className = "muted";
  meta.textContent = lst.entries.size + " entries" +
    (lst.id === watchState.defaultId ? " · default" : "") +
    (lst.enabled ? "" : " · disabled");
  head.appendChild(meta);
  head.appendChild(watchListActions(lst));
  block.appendChild(head);
  block.appendChild(watchEntryList([...lst.entries].sort(), lst.id));
  return block;
}
/* Default (when it is not already), Rename and Delete. */
function watchListActions(lst) {
  const actions = document.createElement("span");
  actions.className = "watch-list-actions";
  const mkBtn = (text, title, fn) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = text; b.title = title;
    b.addEventListener("click", fn);
    actions.appendChild(b);
    return b;
  };
  if (lst.id !== watchState.defaultId)
    mkBtn("Default", "Make " + lst.name +
          " the default list (star button target)", async () => {
      try {
        await watchApi("POST", "/api/watchlists/" +
          encodeURIComponent(lst.id), {default: true});
      } catch (e) {
        $("watchMsg").textContent = "update failed: " + e.message;
      }
    });
  mkBtn("Rename", "Rename " + lst.name, async () => {
    const name2 = window.prompt("Rename watchlist", lst.name);
    if (name2 === null || !name2.trim() || name2.trim() === lst.name)
      return;
    try {
      await watchApi("POST", "/api/watchlists/" +
        encodeURIComponent(lst.id), {name: name2.trim()});
      $("watchMsg").textContent = "";
    } catch (e) {
      $("watchMsg").textContent = "rename failed: " + e.message;
    }
  });
  mkBtn("Delete", "Delete " + lst.name, async () => {
    if (!window.confirm("Delete watchlist " + lst.name + " (" +
        lst.entries.size + " entries)?")) return;
    try {
      await watchApi("DELETE", "/api/watchlists/" +
        encodeURIComponent(lst.id));
      $("watchMsg").textContent = "";
    } catch (e) {
      $("watchMsg").textContent = "delete failed: " + e.message;
    }
  });
  return actions;
}
/* The server's ALERT_WATCHLIST: read-only. */
function envListBlock() {
  const block = document.createElement("div");
  block.className = "watch-list-block";
  const head = document.createElement("div");
  head.className = "watch-list-head";
  const b = document.createElement("b");
  b.textContent = "Server env";
  head.appendChild(b);
  const meta = document.createElement("span");
  meta.className = "muted";
  meta.textContent = watchState.env.size +
    " entries · read-only (ALERT_WATCHLIST)";
  head.appendChild(meta);
  block.appendChild(head);
  block.appendChild(watchEntryList([...watchState.env].sort(), null));
  return block;
}

async function refreshWatchlist() {
  const seq = ++watchlistSeq;
  try {
    const data = await getJSON("/api/watchlists");
    if (seq !== watchlistSeq) return;
    watchState = parseWatchData(data);
    renderWatchlistList();
  } catch (e) { if (seq === watchlistSeq)
    mutedNote($("watchlistList"), historyOffNote(e)); }
}
async function addWatchlist() {
  const input = $("watchInput"), entry = input.value.trim().toUpperCase();
  if (!entry) return;
  if (!/^~?[A-Z0-9](?:[A-Z0-9-]{0,14}[A-Z0-9])?$/.test(entry)) {
    $("watchMsg").textContent =
      "entry must be 1-16 letters, digits or hyphens (hex, registration or callsign; ~hex for non-ICAO)";
    return;
  }
  const listId = ($("watchListSelect") &&
    $("watchListSelect").value) ||
    (watchState && watchState.defaultId) || "default";
  try {
    await watchApi("POST", "/api/watchlists/" +
                   encodeURIComponent(listId) + "/entries",
                   {entry: entry});
    input.value = ""; $("watchMsg").textContent = "";
  } catch (e) { $("watchMsg").textContent = "add failed: " + e.message; }
}
async function createWatchlist() {
  const input = $("watchNewName"), name = input.value.trim();
  if (!name) return;
  try {
    await watchApi("POST", "/api/watchlists", {name: name});
    input.value = ""; $("watchMsg").textContent = "";
  } catch (e) {
    $("watchMsg").textContent = "create failed: " + e.message;
  }
}

Object.assign(globalThis, {
  watchKeys, parseWatchData, defaultWatchlist, watchApi,
  renderWatchlistFilterOptions, renderWatchlistList, refreshWatchlist,
  addWatchlist, createWatchlist,
});
})();
