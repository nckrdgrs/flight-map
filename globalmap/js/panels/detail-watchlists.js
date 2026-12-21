"use strict";

/* ----- named watchlists + star (detail panel) ----- */
/* watchState: {lists: [{id,name,enabled,entries:Set}], defaultId,
   env: Set, mine: Set(enabled union)} from /api/watchlists.
   The env list is read-only and always enabled. The star toggles
   the default list; the checkboxes under it add/remove the
   airframe (by hex; removal clears hex/reg/callsign matches)
   in specific lists. */
let watchState = null;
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
let watchlistSeq = 0;
async function watchApi(method, url, body) {
  /* Claim the seq at issue time, not on response: two quick
     mutations whose responses arrive out of order used to apply
     the stale one last, leaving ring/filter/star wrong until
     reload. A stale response now triggers a refetch so the UI
     converges on server truth either way. */
  const seq = ++watchlistSeq;
  const r = await fetch(url, {method: method,
    headers: body ? {"Content-Type": "application/json"} : undefined,
    body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => null);
  if (!r.ok)
    throw new Error((data && data.error) || ("HTTP " + r.status));
  if (data) {
    if (seq === watchlistSeq) {
      watchState = parseWatchData(data);
      renderWatchlistList();
    } else if (typeof refreshWatchlist === "function") {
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
  const renderEntries = (entries, listId) => {
    const ul = document.createElement("ul");
    ul.className = "list scroll-box watch-entries";
    if (!entries.length)
      ul.appendChild(listItem("empty — add a hex, registration or callsign",
                              null, "muted"));
    for (const entry of entries) {
      const li = document.createElement("li");
      li.className = "watch-row";
      const span = document.createElement("span");
      span.textContent = String(entry);
      li.appendChild(span);
      if (listId) {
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
        li.appendChild(btn);
      }
      ul.appendChild(li);
    }
    return ul;
  };
  for (const lst of watchState.lists) {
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
    head.appendChild(actions);
    block.appendChild(head);
    block.appendChild(renderEntries([...lst.entries].sort(), lst.id));
    box.appendChild(block);
  }
  if (watchState.env.size) {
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
    block.appendChild(renderEntries([...watchState.env].sort(), null));
    box.appendChild(block);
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
let detailRoute = null;   // {hex, route, ac, sect} for progress/ETA
function renderRouteProgress() {
  const dr = detailRoute;
  if (!dr || !dr.sect || !dr.sect.isConnected ||
      detailHex !== dr.hex) return;
  const rt = dr.route;
  const place = p => p ? esc([p.iata || p.icao || "",
    p.name || p.municipality || ""].filter(Boolean).join(" ")) : "?";
  let h = "<b>" + place(rt.origin) + " → " +
          place(rt.destination) + "</b>";
  const live = entries.get(dr.hex);
  const ac = live ? live.ac : dr.ac;
  const trail = (selectedHex === dr.hex) ? selectedTrailPoints : [];
  const prog = routeProgress(rt, ac, trail, Date.now() / 1000);
  if (prog) {
    const bits = [];
    if (prog.flownNm !== null)
      bits.push(Math.round(prog.flownNm).toLocaleString() +
                " nm flown (trail)");
    bits.push(Math.round(prog.remainingNm).toLocaleString() +
              " nm to destination");
    if (prog.progressPct !== null)
      bits.push(Math.round(prog.progressPct) + "% of the way");
    if (prog.etaS !== null)
      bits.push("ETA ~" + fmtTime(prog.etaTs) + " (" +
                formatAge(prog.etaS) + " at current ground speed)");
    if (prog.progressPct !== null)
      h += '<div class="route-progress"><div style="width:' +
           prog.progressPct.toFixed(1) + '%"></div></div>';
    h += "<br>" + esc(bits.join(" · "));
  }
  h += '<br><span class="muted">route best-effort (adsbdb), may ' +
       "be stale" + (prog ? "; progress/ETA from trail + current " +
       "ground speed, straight-line" :
       "; progress/ETA unavailable (no destination coordinates)") +
       "</span>";
  dr.sect.innerHTML = h;
}
function openAircraftDetail(ac) {
  if (!ac || !ac.hex) return;
  if (!searchGoto) searchSeq++;  // manual pick beats pending search
  detailHex = ac.hex;
  detailRoute = null;
  detailProfile = null;
  showSelectedTrail(ac.hex);   // selected trail while open, Trails toggle or not
  const root = openDetailPanel(labelFor(ac), detailHtml(ac));
  const pred = root.querySelector('[data-sect="prediction"]');
  if (pred) {
    const txt = predictionText(ac);
    if (txt) pred.innerHTML = txt; else pred.remove();
  }
  const btn = root.querySelector("[data-follow]");
  if (btn) btn.addEventListener("click", () =>
    setFollow(followHex === ac.hex ? null : ac.hex));
  syncFollowUI();
  $("starMsg").textContent = "";
  paintStar(ac);
  ensureWatchState(ac);
  $("detailStar").onclick = () => toggleStar(ac);
  fillDetail(ac, root);
  fillProfile(ac, root);
}
function closeAircraftDetail() {
  /* Manual dismiss (✕, Esc, opening another mobile sheet): a
     pending search must not reopen the detail when it lands.
     Before the early return, so Esc with no detail open still
     dismisses the pending search. Search's own goto is exempt. */
  if (!searchGoto) searchSeq++;
  pendingSelectedHex = null;
  if (!detailHex && !$("detailPanel").classList.contains("open")) return;
  const hex = detailHex;
  detailHex = null;
  detailRoute = null;
  detailProfile = null;
  $("detailPanel").classList.remove("open");
  $("detailPanel").setAttribute("aria-hidden", "true");
  syncRightDock();
  if (hex) clearSelectedTrail(hex);
}
function refreshDetailLive() {
  if (!detailHex) return;
  const e = entries.get(detailHex);
  const el = $("detailBody").querySelector('[data-live="pos"]');
  if (!el) return;
  if (!e) {
    el.textContent = "no longer in view — last shown position may be stale";
    return;
  }
  const ac = e.ac;
  const alt = ac.alt_baro === "ground" ? "ground"
    : (typeof ac.alt_baro === "number"
       ? ac.alt_baro.toLocaleString() + " ft" : "—");
  el.textContent = "alt " + alt + " · gs " + fmtNum(ac.gs) +
    " kt · track " + fmtNum(ac.track) + "°";
  const ageEl = $("detailBody").querySelector('[data-live="age"]');
  if (ageEl) ageEl.textContent = ageText(liveAgeS(e));
  const pred = $("detailBody")
    .querySelector('[data-sect="prediction"]');
  if (pred) {
    const txt = predictionText(ac);
    if (txt) pred.innerHTML = txt;
  }
  renderRouteProgress();
}
/* No timer of its own: refreshAircraft calls this after every poll. */
let selectedHex = null;   // aircraft whose trail is shown on click
let selectedTrailSeq = 0;
let selectedTrailPoints = [];  // normalised {ts,lat,lon,alt,gs,src}
let trailScrubMarker = null, trailScrubTooltip = null;
/* Trail scrub state + hook for item 9 (detail profile/trail
   sync): window.flightMapTrailScrub is the live state object
   {hex, index, point}; every change also fires a
   "flightmap:trail-scrub" CustomEvent on document with the same
   detail. Item 9 can drive the map marker from the profile by
   calling window.flightMapSetTrailScrub(index) (index into
   selectedTrailPoints order, i.e. time order; -1 clears), and
   listen for the event to move its profile cursor. */
const trailScrubState = {hex: null, index: -1, point: null};
window.flightMapTrailScrub = trailScrubState;
function trailScrubText(p) {
  const when = (typeof p.ts === "number" && isFinite(p.ts))
    ? fmtTime(p.ts) : "time —";
  const alt = (typeof p.alt === "number" && isFinite(p.alt))
    ? Math.round(p.alt).toLocaleString() + " ft" : "alt —";
  const gs = (typeof p.gs === "number" && isFinite(p.gs))
    ? Math.round(p.gs) + " kt" : "gs —";
  return when + " · " + alt + " · " + gs + " · " +
    (p.src === "adsblol" ? "adsb.lol backfill" : "own history");
}
function setTrailScrub(index, source) {
  const p = (index >= 0 && index < selectedTrailPoints.length)
    ? selectedTrailPoints[index] : null;
  trailScrubState.hex = p ? selectedHex : null;
  trailScrubState.index = p ? index : -1;
  trailScrubState.point = p;
  if (trailScrubMarker) {
    if (p) {
      trailScrubMarker.setLatLng([p.lat, p.drawLon]);
      if (!selectedTrailLayer.hasLayer(trailScrubMarker))
        trailScrubMarker.addTo(selectedTrailLayer);
    } else if (selectedTrailLayer.hasLayer(trailScrubMarker)) {
      selectedTrailLayer.removeLayer(trailScrubMarker);
    }
  }
  if (trailScrubTooltip) {
    if (p && source === "map") {
      trailScrubTooltip.setLatLng([p.lat, p.drawLon])
        .setContent(esc(trailScrubText(p)));
      if (!map.hasLayer(trailScrubTooltip))
        trailScrubTooltip.openOn(map);
    } else if (map.hasLayer(trailScrubTooltip)) {
      map.closeTooltip(trailScrubTooltip);
    }
  }
  try {
    document.dispatchEvent(new CustomEvent("flightmap:trail-scrub", {
      detail: {hex: trailScrubState.hex, index: trailScrubState.index,
               point: p, source: source || "map"}}));
  } catch (e) { /* CustomEvent unsupported: state object still live */ }
}
window.flightMapSetTrailScrub = index => setTrailScrub(index, "profile");
function drawSelectedTrail(points) {
  /* Segments coloured by altitude (green low -> red high, see
     altitudeColor) when the Layers toggle is on; own vs adsb.lol
     backfill stays readable via solid vs dashed + opacity in
     both modes. Consecutive segments with the same source and
     2,000 ft altitude bucket merge into one polyline. A wide
     invisible polyline on top takes hover for scrubbing, so the
     visible segments stay non-interactive and aircraft markers
     remain clickable. */
  const prevScrubTs = (trailScrubState.index >= 0 &&
      selectedTrailPoints[trailScrubState.index])
    ? selectedTrailPoints[trailScrubState.index].ts : null;
  selectedTrailPoints = points;
  selectedTrailLayer.clearLayers();
  trailScrubMarker = null;
  if (trailScrubTooltip && map.hasLayer(trailScrubTooltip))
    map.closeTooltip(trailScrubTooltip);
  const altColorOn = !$("lTrailAltColor") || $("lTrailAltColor").checked;
  let prevLon = null;
  for (const p of points) {
    /* Unwrap longitude across the antimeridian so a Pacific
       crossing draws the short way, not across the whole map. */
    let lon = p.lon;
    if (prevLon !== null) {
      while (lon - prevLon > 180) lon -= 360;
      while (lon - prevLon < -180) lon += 360;
    }
    prevLon = lon;
    p.drawLon = lon;
  }
  let seg = [], segStyle = null;
  const flush = () => {
    if (seg.length >= 2 && segStyle)
      L.polyline(seg, {color: segStyle.color, weight: 3,
        opacity: segStyle.opacity, dashArray: segStyle.dashArray,
        interactive: false, renderer: selectedTrailRenderer})
        .addTo(selectedTrailLayer);
    seg = []; segStyle = null;
  };
  for (let i = 1; i < points.length; i++) {
    const style = trailSegmentStyle(points[i - 1], points[i], altColorOn);
    const key = style.src + "|" + style.altBucket + "|" + style.color;
    if (segStyle && segStyle.key !== key) flush();
    if (!seg.length)
      seg.push([points[i - 1].lat, points[i - 1].drawLon]);
    seg.push([points[i].lat, points[i].drawLon]);
    segStyle = Object.assign({key: key}, style);
  }
  flush();
  if (points.length >= 2) {
    /* The invisible hover line stays SVG (one path): SVG stacks
       above the canvases, so it gets mouse events directly. */
    const hit = L.polyline(
      points.map(p => [p.lat, p.drawLon]),
      {color: "#000", weight: 16, opacity: 0, interactive: true})
      .addTo(selectedTrailLayer);
    trailScrubMarker = L.circleMarker([points[0].lat, points[0].drawLon], {
      radius: 6, color: "#fff", weight: 2, fillColor: "#111",
      fillOpacity: 0.9, interactive: false,
      renderer: selectedTrailRenderer});
    if (!trailScrubTooltip)
      trailScrubTooltip = L.tooltip({direction: "top", offset: [0, -10],
        className: "trail-scrub-tip", opacity: 1});
    const scrubTo = latlng => {
      const pt = map.latLngToContainerPoint(latlng);
      const items = selectedTrailPoints.map(p =>
        map.latLngToContainerPoint([p.lat, p.drawLon]));
      setTrailScrub(nearestTrailIndex(items, pt.x, pt.y, 28), "map");
    };
    hit.on("mouseover mousemove click", ev => scrubTo(ev.latlng));
    hit.on("mouseout", () => setTrailScrub(-1, "map"));
  }
  if (prevScrubTs !== null && points.length)
    setTrailScrub(nearestIndexByTs(points, prevScrubTs), "refresh");
  if (followFramePending && followHex &&
      selectedHex === followHex && points.length >= 2)
    frameFollowTrail();
}
async function refreshSelectedTrail() {
  if (!selectedHex) return;
  const hex = selectedHex, seq = ++selectedTrailSeq;
  try {
    const data = await getJSON("/api/trail/" +
                               encodeURIComponent(hex));
    if (seq !== selectedTrailSeq || selectedHex !== hex) return;
    const pts = (data.points || [])
      .filter(p => typeof p.lat === "number" &&
                   typeof p.lon === "number" &&
                   isFinite(p.lat) && isFinite(p.lon))
      .map(p => ({lat: p.lat, lon: p.lon,
                  ts: (typeof p.ts === "number" && isFinite(p.ts))
                    ? p.ts : null,
                  alt: (typeof p.alt === "number" && isFinite(p.alt))
                    ? p.alt : null,
                  gs: (typeof p.gs === "number" && isFinite(p.gs))
                    ? p.gs : null,
                  src: p.src === "adsblol" ? "adsblol" : "own"}));
    const e = entries.get(hex);
    if (e && typeof e.ac.lat === "number" &&
        typeof e.ac.lon === "number" &&
        isFinite(e.ac.lat) && isFinite(e.ac.lon))
      pts.push({lat: e.ac.lat, lon: e.ac.lon, ts: Date.now() / 1000,
                alt: altOf(e.ac),
                gs: (typeof e.ac.gs === "number") ? e.ac.gs : null,
                src: "own"});
    drawSelectedTrail(pts);
    if (detailHex === hex) {
      updateDetailProfileFromTrail(pts);
      renderRouteProgress();
    }
    const sect = $("detailBody") &&
      $("detailBody").querySelector('[data-sect="trail"]');
    if (sect && detailHex === hex) {
      const c = data.counts || {};
      const span = data.span_s >= 3600
        ? (data.span_s / 3600).toFixed(1) + " h"
        : Math.round((data.span_s || 0) / 60) + " min";
      sect.textContent = pts.length >= 2
        ? "Trail " + span + " · " + (c.own || 0) + " own + " +
          (c.adsblol || 0) + " adsb.lol backfill (dashed)" +
          ((!$("lTrailAltColor") || $("lTrailAltColor").checked)
            ? " · colour = altitude (green low, red high)"
            : "") +
          " · hover trail to scrub" +
          (data.upstream_error ? " · " + data.upstream_error : "")
        : (data.upstream_error || "");
    }
  } catch (err) { /* keep old selected trail on error */ }
}
function showSelectedTrail(hex) {
  /* Switching aircraft: drop the previous trail immediately, so
     a slow/failed fetch cannot leave aircraft A's trail drawn
     as if it were aircraft B's. Same-hex refresh keeps it. */
  if (selectedHex !== hex) {
    selectedTrailLayer.clearLayers();
    selectedTrailPoints = [];
    setTrailScrub(-1, "map");
  }
  selectedHex = hex;
  scheduleMarkerLayout(true);
  refreshSelectedTrail();
  drawPrediction();
  scheduleUrlUpdate();
}
function clearSelectedTrail(hex) {
  if (hex && selectedHex !== hex) return;
  selectedHex = null;
  selectedTrailSeq++;   // invalidate any in-flight trail fetch
  selectedTrailPoints = [];
  setTrailScrub(-1, "map");
  selectedTrailLayer.clearLayers();
  scheduleMarkerLayout(true);
  drawPrediction();
  scheduleUrlUpdate();
}
pollEvery(refreshSelectedTrail, 15000);
$("lTrailAltColor").addEventListener("change", () => {
  if (selectedTrailPoints.length) drawSelectedTrail(selectedTrailPoints);
});
