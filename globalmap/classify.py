"""Aircraft classification (passenger, cargo, military, UAV, ...)
from type, callsign, emitter category and plane-alert data."""
import values
import planealert
import icons


# ---------------------------------------------------------------- classes
# Filter classes: one primary class per aircraft (snapshot field "cls")
# plus frontend flag filters (military / emergency / plane-alert).
# Heuristic by design: type designator first, then emitter category,
# cargo callsign/operator hints. The same airframe can fly passenger
# and cargo work, so cargo detection is best-effort, not ground truth.
CARGO_TYPECODES = set(
    "A124 A22 AN12 AN22 AN26 AN72 IL76 L100 A3ST B74F B744F B748F "
    "B762F B763F B772F B77F B77LF MD11F DC10F A306F A310F A332F "
    "A321F A320F B734F B738F B739F AT72F AT75F SF34F CRJ2F E190F "
    "B77L".split())
# B77L note: 777F shares the 777-200LR designator in most databases;
# passenger 777-200LRs are rare vs the freighter fleet, so it is
# classed cargo unless the callsign says otherwise below.
CARGO_CALLSIGN_PREFIXES = set(
    "FDX UPS GTI PAC CLX BOX DHK EAT ABX ATN CKS WGN NCR KYE CSB "
    "AJT NAC LYC VTS BFL CJT KFA MAL KFS SRR MPH".split())
PASSENGER_CALLSIGN_PREFIXES = set(
    "UAL AAL DAL SWA JBU ASA FFT NKS AAY BAW DLH AFR KLM SAS FIN "
    "IBE VLG EZY RYR WZZ THY UAE QTR ETD ANA JAL CPA SIA QFA ANZ "
    "ACA WJA AMX VOI AZU GLO TAM AVA CMP".split())
UAV_TYPECODES = set(
    "Q4 MQ9 MQ1 MQ4 RQ4 RQ7 RQ11 RQ20 GHWK HERON TB2 AKINCI CH4 "
    "CH5 GJ2 WINGLOONG PUMA RAVN SCAN UAV DRON VANT".split())
SEAPLANE_TYPECODES = set("DHC2 DHC3 CL2P LA25 BE10 G21 HU16".split())
CIVILIAN_TURBOPROPS = set("BE20 B350 BE9L PC12 C208".split())
EMITTER_CLASS = {"B1": "glider", "B2": "balloon", "B3": "parachutist",
                 "B4": "ultralight", "B6": "uav", "B7": "space",
                 "A7": "helicopter"}


# Types the aircraft databases give to vehicles and masts.
GROUND_TYPECODES = ("EMER", "GND", "GRND", "SERV", "TWR")
MAX_VEHICLE_KT = 150


def ground_vehicle(rec):
    """True for a ground vehicle or obstacle, False for an aircraft,
    None when the record does not say (many sources send neither a
    category nor a type). Stricter than class "ground" below: what
    moves at flying speed is an aircraft with a wrong category."""
    gs = rec.get("gs")
    if values.finite_number(gs) and gs > MAX_VEHICLE_KT:
        return False
    category = str(rec.get("category") or "").strip().upper()
    if category.startswith("C") or rec.get("t") in GROUND_TYPECODES:
        return True
    # A0 and B0 mean "no information".
    if category[:1] in ("A", "B") and category[1:] != "0":
        return False
    return None


_PA_UNSET = object()  # classify_aircraft: look the entry up itself


def classify_aircraft(rec, pa=_PA_UNSET):
    """Primary filter class for a merged aircraft record. `pa` may
    carry a pre-fetched plane-alert entry (snapshot already has
    it) to avoid a second lookup per aircraft per poll."""
    t = str(rec.get("t") or "").strip().upper()
    emitter = str(rec.get("category") or "").strip().upper()
    flight = str(rec.get("flight") or "").strip().upper()
    prefix = flight[:3] if flight[:3].isalpha() else ""
    military = bool(values.finite_number(rec.get("dbFlags"))
                    and int(rec["dbFlags"]) & 1)
    icon_cat = icons.category_for_type(t) if t else "fallback"
    # Special airframes first: a military helicopter is still a
    # helicopter (the military flag filter catches it separately).
    if emitter.startswith("C"):
        return "ground"
    if emitter in EMITTER_CLASS:
        return EMITTER_CLASS[emitter]
    if t in UAV_TYPECODES or t.startswith(("MQ", "RQ")):
        return "uav"
    if icon_cat == "helicopter" or t == "V22":
        return "helicopter"
    if icon_cat == "glider":
        return "glider"
    if t in SEAPLANE_TYPECODES:
        return "seaplane"
    if t in ("GYRO", "ULAC"):
        return "ultralight"
    if t in ("BALL", "SHIP"):
        return "balloon"
    if military or icon_cat == "military":
        return "military"
    if pa is _PA_UNSET:
        pa = planealert.plane_alert_lookup(rec.get("hex") or "") \
            if rec.get("hex") else None
    operator = str((pa or {}).get("operator") or "").lower()
    # An explicit freighter designator is cargo whoever flies it:
    # Emirates/Qatar/Turkish/KLM cargo use the passenger callsign
    # prefix (UAE/QTR/THY/KLM) on B77F/A332F/B744F. The passenger-
    # prefix override exists only for the ambiguous B77L (777F
    # shares the 777-200LR designator; see CARGO_TYPECODES note).
    if t in CARGO_TYPECODES and t != "B77L":
        return "cargo"
    if (t == "B77L" or prefix in CARGO_CALLSIGN_PREFIXES
            or any(w in operator for w in
                   ("cargo", "freight", "fedex", "dhl", "atlas air",
                    "kalitta", "cargolux"))):
        if prefix not in PASSENGER_CALLSIGN_PREFIXES:
            return "cargo"
    if icon_cat in ("widebody", "narrowbody", "regional"):
        return "passenger"
    if icon_cat == "turboprop":
        return "civilian" if t in CIVILIAN_TURBOPROPS else "passenger"
    if icon_cat == "bizjet":
        return "bizjet"
    if icon_cat == "ga":
        return "civilian"
    # No usable type: fall back to emitter category size classes.
    if emitter in ("A3", "A4", "A5"):
        return "passenger"
    if emitter in ("A1", "A2"):
        return "civilian"
    return "unknown"
