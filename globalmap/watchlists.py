"""Named watchlists: validation, JSON persistence, CRUD and
the lookup alerts use (watchlist_all)."""
import json
import logging
import os
import re
import threading

import config

logger = logging.getLogger(__name__)


# Multiple named watchlists (2026-12-18). On-disk format v2:
# {"version": 2, "default_list_id": "default",
#  "lists": [{"id", "name", "enabled", "entries": [...]}]}
# The pre-existing format was a bare JSON list of entries; it
# migrates in memory to one enabled default list named
# "Watchlist" and is rewritten as v2 on the next save (the old
# file is never rewritten just by being read). ALERT_WATCHLIST
# from the environment stays a separate read-only built-in list,
# always enabled, never persisted into the file. Matching
# (alerts, passes, cold full-rate, map rings/filter) uses the
# union of the env list and every *enabled* user list.
_watchlists = None  # lazily loaded state dict (see _load_watchlists)
_watchlist_lock = threading.RLock()
WATCHLIST_MAX = 1000          # entries per list
WATCHLISTS_MAX = 50           # named lists
WATCHLIST_NAME_MAX = 60
# Optional leading ~ : non-ICAO hexes from the feeds carry it
# (e.g. ~a1b2c3) and alert matching compares the full hex. An
# entry must contain at least one letter/digit: bare "-" / "---"
# used to be accepted and could never match anything.
WATCHLIST_RE = re.compile(
    r"~?[A-Za-z0-9](?:[A-Za-z0-9-]{0,14}[A-Za-z0-9])?\Z")
_WATCHLIST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
# "env" is the built-in server-env list's id in the payload and
# the filter selector; a user list with that id could never be
# selected (the selector resolves "env" to the built-in first).
WATCHLIST_RESERVED_IDS = {"env"}


def _clean_watch_entries(raw):
    out = set()
    if isinstance(raw, (list, tuple, set)):
        for x in raw:
            if not isinstance(x, str):
                continue  # True/None/123456 are not entries
            e = x.strip().upper()
            if e and WATCHLIST_RE.match(e):
                out.add(e)
                if len(out) >= WATCHLIST_MAX:
                    break
    return out


def _default_watchlist_state(entries=()):
    return {"default_list_id": "default",
            "lists": [{"id": "default", "name": "Watchlist",
                       "enabled": True,
                       "entries": _clean_watch_entries(entries)}]}


def _parse_watchlist_state(data):
    """Validate/migrate parsed JSON -> state, or None if unusable.
    A bare list is the legacy single-watchlist format."""
    if isinstance(data, list):
        return _default_watchlist_state(data)
    if not isinstance(data, dict) \
            or not isinstance(data.get("lists"), list):
        return None
    lists, seen_ids, seen_names = [], set(), set()
    # Validate first, cap after: slicing the raw array first let
    # 50 junk rows push a valid list past the cap, and the next
    # save then destroyed it in the file.
    for raw in data["lists"]:
        if len(lists) >= WATCHLISTS_MAX:
            break
        if not isinstance(raw, dict):
            continue
        lid = raw.get("id").strip() \
            if isinstance(raw.get("id"), str) else ""
        name = raw.get("name").strip()[:WATCHLIST_NAME_MAX] \
            if isinstance(raw.get("name"), str) else ""
        if not _WATCHLIST_ID_RE.match(lid) or not name \
                or lid in seen_ids or lid in WATCHLIST_RESERVED_IDS \
                or name.lower() in seen_names:
            continue
        seen_ids.add(lid)
        seen_names.add(name.lower())
        # A hand-edited "enabled": "false" / 0 means disabled;
        # only a real boolean True (or a missing key) enables.
        enabled = raw.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() \
                not in ("false", "0", "no", "off", "")
        lists.append({"id": lid, "name": name,
                      "enabled": enabled is not False
                      and enabled != 0,
                      "entries": _clean_watch_entries(
                          raw.get("entries"))})
    if not lists:
        return _default_watchlist_state()
    default_id = str(data.get("default_list_id") or "")
    if default_id not in seen_ids:
        default_id = lists[0]["id"]
    return {"default_list_id": default_id, "lists": lists}


_watchlist_load_failed = False  # file existed but did not parse


def _load_watchlists():
    global _watchlists, _watchlist_load_failed
    if _watchlists is None:
        state = None
        try:
            # Bounded read: 50 lists x 1000 entries is well under
            # this; a multi-MB file is corrupt/hostile, not a
            # watchlist, and must not be loaded whole.
            with open(config.WATCHLIST_FILE, "rb") as fh:
                raw = fh.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("watchlist file too large")
            state = _parse_watchlist_state(
                json.loads(raw.decode("utf-8")))
            if state is None:
                raise ValueError("unusable watchlist file")
        except FileNotFoundError:
            state = None
        except Exception as exc:
            # Remember: the next save would otherwise overwrite
            # the only copy of whatever was in the file.
            _watchlist_load_failed = True
            state = None
            logger.warning("watchlist file %s unreadable, defaults "
                           "loaded; saves blocked until the file is "
                           "fixed or removed: %s: %s",
                           config.WATCHLIST_FILE, type(exc).__name__, exc)
        _watchlists = state or _default_watchlist_state()
        if state is not None:
            logger.info("watchlists: %d lists, %d entries from %s",
                        len(state["lists"]),
                        sum(len(lst["entries"]) for lst in state["lists"]),
                        config.WATCHLIST_FILE)
        elif not _watchlist_load_failed:
            logger.info("watchlists: no file, defaults")
    return _watchlists


def _watchlist_by_id(state, list_id):
    for lst in state["lists"]:
        if lst["id"] == list_id:
            return lst
    return None


def watchlist_enabled_entries():
    with _watchlist_lock:
        out = set()
        for lst in _load_watchlists()["lists"]:
            if lst["enabled"]:
                out |= lst["entries"]
        return out


def _hex_alias(entry):
    """Zero-filled alias for a short all-hex entry (ABC12 ->
    0ABC12, matching the feed/plane-alert form), else None.
    Kept as an ADDITIONAL alias so a callsign/reg that happens
    to be all-hex still matches in its original form."""
    e = str(entry or "").strip().upper()
    if re.fullmatch(r"[0-9A-F]{1,5}", e):
        return e.zfill(6)
    if re.fullmatch(r"~[0-9A-F]{1,5}", e):
        return "~" + e[1:].zfill(6)
    return None


def watchlist_all():
    entries = config.ALERT_WATCHLIST | watchlist_enabled_entries()
    return entries | {a for a in (_hex_alias(e) for e in entries)
                      if a}


def watchlist_payload():
    with _watchlist_lock:
        state = _load_watchlists()
        lists = [{"id": l["id"], "name": l["name"],
                  "enabled": l["enabled"], "builtin": False,
                  "default": l["id"] == state["default_list_id"],
                  "entries": sorted(l["entries"])}
                 for l in state["lists"]]
        return {
            "lists": lists,
            "default_list_id": state["default_list_id"],
            "env_list": {"id": "env", "name": "Server env",
                         "enabled": True, "builtin": True,
                         "default": False,
                         "entries": sorted(config.ALERT_WATCHLIST)},
        }


def watchlist_save():
    """Persist named watchlists (format v2) atomically. Caller
    holds _watchlist_lock (or is single-threaded)."""
    with _watchlist_lock:
        state = _load_watchlists()
        data = {"version": 2,
                "default_list_id": state["default_list_id"],
                "lists": [{"id": l["id"], "name": l["name"],
                           "enabled": l["enabled"],
                           "entries": sorted(l["entries"])}
                          for l in state["lists"]]}
        parent = os.path.dirname(os.path.abspath(config.WATCHLIST_FILE))
        os.makedirs(parent, exist_ok=True)
        global _watchlist_load_failed
        if _watchlist_load_failed:
            # Preserve the unparseable original beside the new
            # file instead of silently destroying it on save.
            try:
                if os.path.exists(config.WATCHLIST_FILE):
                    os.replace(config.WATCHLIST_FILE,
                               config.WATCHLIST_FILE + ".bak")
            except OSError:
                pass
            _watchlist_load_failed = False
        tmp = "%s.tmp-%d" % (config.WATCHLIST_FILE, threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, config.WATCHLIST_FILE)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


def _watchlist_snapshot(state):
    return {"default_list_id": state["default_list_id"],
            "lists": [{"id": l["id"], "name": l["name"],
                       "enabled": l["enabled"],
                       "entries": set(l["entries"])}
                      for l in state["lists"]]}


def _watchlist_mutate(fn):
    """Run fn(state) under the lock, persist, roll back in memory
    if the save fails. fn raises ValueError for bad requests
    (nothing is saved then). Returns the public payload."""
    global _watchlists
    with _watchlist_lock:
        state = _load_watchlists()
        before = _watchlist_snapshot(state)
        result = fn(state)
        try:
            watchlist_save()
        except Exception:
            _watchlists = before
            raise
        return result


def _clean_watchlist_name(raw):
    name = raw.strip() if isinstance(raw, str) else ""
    if not name or len(name) > WATCHLIST_NAME_MAX:
        raise ValueError("list name must be 1-%d characters"
                         % WATCHLIST_NAME_MAX)
    return name


def _check_watchlist_name_free(state, name, except_id=None):
    for lst in state["lists"]:
        if lst["id"] != except_id \
                and lst["name"].lower() == name.lower():
            raise ValueError("a watchlist named %r already exists"
                             % name)


def watchlist_create(name):
    name = _clean_watchlist_name(name)

    def fn(state):
        if len(state["lists"]) >= WATCHLISTS_MAX:
            raise ValueError("too many watchlists (max %d)"
                             % WATCHLISTS_MAX)
        _check_watchlist_name_free(state, name)
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") \
            or "list"
        lid, n = base[:48], 2
        while _watchlist_by_id(state, lid) is not None \
                or lid in WATCHLIST_RESERVED_IDS:
            lid = "%s-%d" % (base[:44], n)
            n += 1
        state["lists"].append({"id": lid, "name": name,
                                "enabled": True, "entries": set()})
        return lid
    return _watchlist_mutate(fn)


def watchlist_update(list_id, name=None, enabled=None, default=None):
    def fn(state):
        lst = _watchlist_by_id(state, list_id)
        if lst is None:
            raise KeyError(list_id)
        if name is not None:
            clean = _clean_watchlist_name(name)
            _check_watchlist_name_free(state, clean, except_id=list_id)
            lst["name"] = clean
        if enabled is not None:
            lst["enabled"] = bool(enabled)
        if default:
            state["default_list_id"] = list_id
        return list_id
    return _watchlist_mutate(fn)


def watchlist_delete(list_id):
    def fn(state):
        lst = _watchlist_by_id(state, list_id)
        if lst is None:
            raise KeyError(list_id)
        if len(state["lists"]) <= 1:
            raise ValueError("cannot delete the only watchlist")
        state["lists"] = [l for l in state["lists"]
                          if l["id"] != list_id]
        if state["default_list_id"] == list_id:
            state["default_list_id"] = state["lists"][0]["id"]
        return list_id
    return _watchlist_mutate(fn)


def watchlist_add_entry(entry, list_id=None):
    entry = entry.strip().upper() if isinstance(entry, str) else ""
    if not WATCHLIST_RE.match(entry):
        raise ValueError("bad entry: 1-16 letters/digits/hyphens, "
                         "optional leading ~ for non-ICAO hex")

    def fn(state):
        lid = list_id or state["default_list_id"]
        lst = _watchlist_by_id(state, lid)
        if lst is None:
            raise KeyError(lid)
        if entry not in lst["entries"] \
                and len(lst["entries"]) >= WATCHLIST_MAX:
            raise ValueError("watchlist %r is full (max %d entries)"
                             % (lst["name"], WATCHLIST_MAX))
        lst["entries"].add(entry)
        return lid
    return _watchlist_mutate(fn)


def watchlist_remove_entry(entry, list_id=None):
    """Remove from one list; the default list when list_id is
    None, matching legacy POST and the README (it used to strip
    the entry from every list, which no legacy client asked
    for -- pre-named-lists there was only the one list)."""
    entry = entry.strip().upper() if isinstance(entry, str) else ""
    if not entry:
        raise ValueError("entry required")

    def fn(state):
        lid = list_id or state["default_list_id"]
        lst = _watchlist_by_id(state, lid)
        if lst is None:
            raise KeyError(lid)
        lst["entries"].discard(entry)
        return entry
    return _watchlist_mutate(fn)
