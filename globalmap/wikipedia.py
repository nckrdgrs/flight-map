"""Wikipedia image fallback for aircraft types without a photo:
page/category checks and the on-disk cache."""
import hashlib
import json
import os
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import values
import config
import net

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- wikipedia image fallback
_WIKI_LOCK = threading.Lock()
_WIKI_API = "https://en.wikipedia.org/w/api.php"
# Bump when validation rules change: old cache files (which may hold
# images from non-aircraft pages accepted under looser rules) are
# keyed differently and simply orphaned, never served again.
_WIKI_CACHE_VERSION = 2

# A search hit is only used if the page is actually about an aircraft
# (type or specific airframe). Default-deny: a positive aircraft
# signal is required, from categories, the short description, or the
# intro's first sentence. This keeps airline/airport/person/company
# pages -- which search happily returns for operator/type queries --
# from supplying a wrong "type/operator" image.
_WIKI_AIRCRAFT_CAT_RE = re.compile(
    r"\b(aircraft|airliners?|aeroplanes?|airplanes?|helicopters?|"
    r"rotorcraft|gliders?|seaplanes?|flying boats?|biplanes?|"
    r"monoplanes?|triplanes?|autogyros?|gyroplanes?|tiltrotors?|"
    r"unmanned aerial vehicles?|unmanned aircraft|military drones?|"
    r"airships?|hot air balloons?|balloons \(aircraft\)|"
    r"individual aircraft|twinjets?|trijets?|quadjets?)\b", re.I)
# Categories that contain an aircraft word but are about something
# else (the operator, maker, engine, accident, ship, museum...).
# Checked per-category: a type page in "Boeing aircraft" still
# passes even if another of its categories matches here.
_WIKI_NON_AIRCRAFT_CAT_RE = re.compile(
    r"\b(airlines?|airports?|manufacturers?|operators?|engines?|"
    r"accidents?|incidents?|components?|instruments?|designers?|"
    r"museums?|carriers?|leasing|registration|maintenance|"
    r"spotting|fiction|films?|art|models?|toys?|paper|weather|"
    r"companies|fleets?|weapons?|armament|propellers?|avionics)\b",
    re.I)
_WIKI_AIRCRAFT_NOUN = (
    r"(?:aircraft|airliner|helicopter|rotorcraft|glider|seaplane|"
    r"flying boat|biplane|monoplane|triplane|autogyro|gyrocopter|"
    r"tiltrotor|unmanned aerial vehicle|unmanned aircraft|drone|"
    r"airship|hot[- ]air balloon|aeroplane|airplane)")
_WIKI_DESC_RE = re.compile(r"\b" + _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_DESC_NEG_RE = re.compile(
    # NB: bare "engine" is not negative -- "single-engine
    # high-wing aircraft" is a classic aircraft description.
    r"\b(airline|airport|manufacturer|company|corporation|"
    r"aircraft carrier|aviator|pilot|museum|list|disambiguation|"
    r"(?:aircraft|jet|piston) engine)\b",
    re.I)
_WIKI_INTRO_RE = re.compile(
    r"\b(?:is|was)\s+(?:a|an|the)\b([^.]{0,120}?)\b" +
    _WIKI_AIRCRAFT_NOUN + r"\b", re.I)
_WIKI_IMAGE_BAD_RE = re.compile(
    r"(logo|map|flag|coat[_ ]of[_ ]arms|icon|diagram|locator|"
    r"location|route|network|emblem|seal|signature)", re.I)


def _wiki_categories(page):
    cats = page.get("categories") or []
    out = []
    if isinstance(cats, list):
        for c in cats:
            if isinstance(c, dict) and isinstance(c.get("title"), str):
                title = c["title"]
                out.append(title[len("Category:"):]
                           if title.startswith("Category:") else title)
    return out


def wikipedia_page_is_aircraft(page):
    """True only with positive evidence the page is about an
    aircraft type or a specific airframe.

    Signals, any one sufficient: an aircraft category (e.g.
    "Boeing aircraft", "Jet airliners", "Helicopters",
    "Unmanned aerial vehicles", "Individual aircraft"), a short
    description naming an aircraft ("American narrow-body
    airliner"), or an intro first sentence of the form "X is a
    ... helicopter". Disambiguation/list pages never pass, and
    pages with no aircraft signal (airlines, airports, people,
    companies, places) are rejected by default."""
    if not isinstance(page, dict):
        return False
    props = page.get("pageprops") or {}
    if isinstance(props, dict) and "disambiguation" in props:
        return False
    title = page.get("title") or ""
    if re.match(r"(?i)(list|index|outline) of\b", str(title)):
        return False
    for cat in _wiki_categories(page):
        if _WIKI_AIRCRAFT_CAT_RE.search(cat) and \
                not _WIKI_NON_AIRCRAFT_CAT_RE.search(cat):
            return True
    desc = page.get("description")
    if isinstance(desc, str) and _WIKI_DESC_RE.search(desc) and \
            not _WIKI_DESC_NEG_RE.search(desc):
        return True
    extract = page.get("extract")
    if isinstance(extract, str) and extract:
        first = extract.split(". ")[0][:400]
        m = _WIKI_INTRO_RE.search(first)
        # The words between "is a" and the aircraft noun must not
        # name something else first ("is an airline that operates
        # ... aircraft" is an airline page, not an aircraft page).
        if m and not _WIKI_DESC_NEG_RE.search(m.group(1)):
            # "...is an aircraft carrier/engine/manufacturer" --
            # the noun is a modifier, not the subject.
            following = first[m.end():m.end() + 24].lower()
            if not re.match(r"\s+(carrier|engine|manufacturer|"
                            r"operator|airline|airport|museum|"
                            r"designer|mechanic|pilot)\b", following):
                return True
    return False


def _wiki_image_name_ok(page):
    """Loose image sanity: aircraft photos are jpg/png; reject
    .svg (logos/maps/diagrams) and obviously non-photo filenames."""
    name = page.get("pageimage")
    if isinstance(name, str) and name:
        if name.lower().endswith(".svg"):
            return False
        if _WIKI_IMAGE_BAD_RE.search(name):
            return False
    return True


def _wiki_clean(value, limit=80):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    value = re.sub(r"[^A-Za-z0-9 .,'&()/-]", "", value)
    return value[:limit].strip()


def wikipedia_queries(registration="", type_name="", type_code="",
                      operator=""):
    """Search queries, most specific first. Registration articles are
    rare; type/operator lead images are the realistic fallback."""
    reg = _wiki_clean(registration, 16)
    tname = _wiki_clean(type_name)
    tcode = _wiki_clean(type_code, 8).upper()
    oper = _wiki_clean(operator)
    queries = []
    if reg:
        queries.append('"%s" aircraft' % reg)
    if tname:
        queries.append(tname + " aircraft")
    if oper and tcode:
        queries.append("%s %s aircraft" % (oper, tcode))
    if oper and tname and oper.lower() not in tname.lower():
        queries.append("%s %s" % (oper, tname))
    if tcode:
        queries.append(tcode + " aircraft type")
    if oper:
        queries.append(oper + " airline aircraft")
    out = []
    for q in queries:
        if q and q.lower() not in [x.lower() for x in out]:
            out.append(q)
    return out[:4]


def parse_wikipedia_image(payload, query=""):
    """First search result that is validated as an aircraft page
    with a lead thumbnail, defensively. Candidates are tried in
    search order (bounded by gsrlimit); a hit that fails aircraft
    validation falls through to the next candidate.

    Only Wikimedia-hosted thumbnails and en.wikipedia article URLs
    are accepted; anything else in a (possibly hostile/mocked)
    payload is ignored."""
    pages = (((payload or {}).get("query") or {}).get("pages") or {})
    if isinstance(pages, dict):
        rows = list(pages.values())
    elif isinstance(pages, list):
        rows = pages
    else:
        rows = []
    rows = [r for r in rows if isinstance(r, dict)]
    rows.sort(key=lambda r: r.get("index", 9999)
              if values.finite_number(r.get("index")) else 9999)
    for page in rows:
        thumb = page.get("thumbnail") or {}
        src = thumb.get("source") if isinstance(thumb, dict) else None
        title = page.get("title")
        if not isinstance(src, str) or not isinstance(title, str):
            continue
        parsed = urllib.parse.urlparse(src)
        if parsed.scheme != "https" or parsed.hostname not in ("upload.wikimedia.org", "thumb.wikimedia.org"):
            continue
        if not wikipedia_page_is_aircraft(page):
            continue
        if not _wiki_image_name_ok(page):
            continue
        article = page.get("fullurl")
        parsed_article = (urllib.parse.urlparse(article)
                          if isinstance(article, str) else None)
        if parsed_article is None \
                or parsed_article.scheme != "https" \
                or parsed_article.hostname != "en.wikipedia.org":
            article = "https://en.wikipedia.org/wiki/" + \
                urllib.parse.quote(title.replace(" ", "_"), safe="")
        image_name = page.get("pageimage")
        file_url = None
        if isinstance(image_name, str) and image_name:
            file_url = "https://en.wikipedia.org/wiki/File:" + \
                urllib.parse.quote(image_name.replace(" ", "_"), safe="")
        return {"image": src, "title": title[:200], "article": article,
                "file": file_url, "query": query,
                "credit": "Wikipedia / Wikimedia Commons"}
    return None


def _fetch_wikipedia_query(query):
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": query, "gsrnamespace": "0",
        "gsrlimit": "5",
        # Validation signals ride in the same batched query:
        # categories + short description + intro + disambiguation
        # flag, so checking up to 5 candidates costs one request.
        "prop": "pageimages|info|categories|description|extracts"
                "|pageprops",
        "piprop": "thumbnail|name", "pithumbsize": "640",
        "inprop": "url",
        "cllimit": "50", "clshow": "!hidden",
        "exintro": "1", "explaintext": "1", "exlimit": "max",
        "ppprop": "disambiguation",
    }
    url = _WIKI_API + "?" + urllib.parse.urlencode(params)
    return parse_wikipedia_image(
        net.fetch_json(url, timeout=10, max_bytes=4 * 1024 * 1024), query)


def _wiki_result_ok(result):
    """Same allowlist as parse_wikipedia_image, for cached/fetched
    result dicts: https Wikimedia image, https en.wikipedia
    article/file links, bounded title."""
    if not isinstance(result, dict):
        return False
    image = urllib.parse.urlparse(str(result.get("image") or ""))
    if image.scheme != "https" or image.hostname not in (
            "upload.wikimedia.org", "thumb.wikimedia.org"):
        return False
    for field in ("article", "file"):
        value = result.get(field)
        if value:
            parsed = urllib.parse.urlparse(str(value))
            if parsed.scheme != "https" \
                    or parsed.hostname != "en.wikipedia.org":
                return False
    title = result.get("title")
    return isinstance(title, str) and len(title) <= 200


def wikipedia_image(registration="", type_name="", type_code="",
                    operator="", fetcher=None, cache_dir=None,
                    now=None):
    """Cached Wikipedia fallback image dict, or None.

    Positive results cache for WIKIPEDIA_IMAGE_TTL_DAYS, negatives
    for 7 days, in JSON files under the cache dir (like the photo
    cache). Fetch failures degrade to None and are not cached."""
    if not config.WIKIPEDIA_IMAGE_ENABLE:
        return None
    queries = wikipedia_queries(registration, type_name, type_code,
                                operator)
    if not queries:
        return None
    now = time.time() if now is None else now
    cache_dir = config.WIKIPEDIA_IMAGE_CACHE_DIR if cache_dir is None else cache_dir
    key = hashlib.sha256(
        ("v%d\n" % _WIKI_CACHE_VERSION
         + "\n".join(q.lower() for q in queries))
        .encode("utf-8")).hexdigest()[:32]
    path = os.path.join(cache_dir, key + ".json") if cache_dir else None
    if path:
        with _WIKI_LOCK:
            try:
                with open(path, encoding="utf-8") as fh:
                    meta = json.load(fh)
                if meta.get("version") != _WIKI_CACHE_VERSION:
                    raise ValueError("stale cache version")
                age = now - float(meta.get("fetched_at") or 0)
                ttl = (max(1.0, config.WIKIPEDIA_IMAGE_TTL_DAYS) * 86400
                       if meta.get("result") else 7 * 86400)
                if 0 <= age < ttl:
                    result = meta.get("result")
                    # Re-validate cached results with the same
                    # host/scheme rules as fresh ones: a poisoned
                    # or hand-edited cache file must not smuggle
                    # a javascript:/off-host URL to the panel.
                    if result and not _wiki_result_ok(result):
                        raise ValueError("cached result failed checks")
                    return dict(result, cached=True) if result else None
            except Exception as exc:
                logger.debug("wikipedia cache %s unusable: %s", path, exc)
    # Fetch outside the lock: up to 4 queries x 10 s timeout must
    # not serialise every other detail-panel open behind them.
    # Concurrent duplicate fetches are harmless (atomic replace).
    fetch = fetcher or _fetch_wikipedia_query
    result, had_error = None, False
    for query in queries:
        try:
            result = fetch(query)
        except Exception:
            had_error = True  # one query failing (429/timeout)
            continue          # must not abort the remaining ones
        if result:
            break
    if result and not _wiki_result_ok(result):
        result = None
    if had_error and not result:
        return None  # graceful, and not negative-cached
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = "%s.tmp-%d" % (path, threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": _WIKI_CACHE_VERSION,
                           "fetched_at": now, "queries": queries,
                           "result": result}, fh)
            os.replace(tmp, path)
        except Exception as exc:
            logger.debug("wikipedia cache write %s failed: %s", path, exc)
    return dict(result, cached=False) if result else None
