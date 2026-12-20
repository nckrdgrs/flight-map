"use strict";

/* ----- watchlists ----- */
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
