import re
from datetime import date

HBA1C = "4548-4"
DIABETES = "44054006"
MIN_COUNT = 10

_DATE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|([+-])(\d{2}):?(\d{2}))?)?$"
)

CANONICAL_UNIT = {HBA1C: "%", "6768-6": "U/L", "1920-8": "U/L", "1742-6": "U/L"}
CONVERSIONS = {(HBA1C, "mmol/mol"): lambda v: round(0.09148 * v + 2.152, 2), ("6768-6", "[iu]/l"): lambda v: v, ("1920-8", "[iu]/l"): lambda v: v, ("1742-6", "[iu]/l"): lambda v: v}
PLAUSIBLE_RANGE = {HBA1C: (3.0, 20.0)}

BRANDS = {
    "glucophage": "metformin",
    "fortamet": "metformin",
    "glumetza": "metformin",
    "riomet": "metformin",
    "janumet": "sitagliptin / metformin",
    "glucovance": "glyburide / metformin",
}
SALTS = {
    "hydrochloride",
    "hcl",
    "hydrobromide",
    "sulfate",
    "sodium",
    "potassium",
    "calcium",
    "succinate",
    "tartrate",
    "bitartrate",
    "maleate",
    "fumarate",
    "besylate",
    "mesylate",
    "citrate",
    "acetate",
    "phosphate",
    "carbonate",
    "gluconate",
    "lactate",
    "chloride",
}
RELEASE_WORDS = {"er", "xr", "xl", "sr", "dr", "cr", "ir", "mr", "la", "sa", "pr", "tr", "ec", "odt"}
RELEASE_PHRASES = (
    "extended-release",
    "extended release",
    "sustained-release",
    "sustained release",
    "delayed-release",
    "delayed release",
    "controlled-release",
    "controlled release",
    "modified-release",
    "modified release",
    "immediate-release",
    "immediate release",
    "prolonged-release",
    "prolonged release",
    "timed-release",
    "timed release",
    "long-acting",
    "long acting",
    "film-coated tablet",
    "coated tablet",
    "chewable tablet",
    "oral tablet",
    "oral capsule",
    "oral solution",
    "oral suspension",
    "tablets",
    "tablet",
    "capsules",
    "capsule",
)

_DOSAGE_UNIT = r"(?:mg|mcg|ug|g|kg|ml|l|meq|mmol|unt|units?|iu|actuat|hr|hrs?|%)"
_UNIT_SLASH = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:mg|mcg|ug|g|kg|ml|l|meq|mmol|unt|units?|iu|actuat|hr)"
    r"\s*/\s*(?:\d+(?:\.\d+)?\s*)?"
    r"(?:ml|l|mg|mcg|ug|g|kg|unt|units?|iu|actuat|hr|day|dose|vial|spray|drop"
    r"|inhal|patch|ea)\b",
    re.IGNORECASE,
)
_LEADING_QTY = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:hr|hrs?|day|ml|l|mg|mcg|ug|g|unt|units?|iu|actuat)\b\s*",
    re.IGNORECASE,
)
_NUM_RATIO = re.compile(r"\b(\d+(?:\.\d+)?)\s*/\s*\d+(?:\.\d+)?\b")
_DOSE_SPLIT = re.compile(
    rf"(?:^|\s)\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?{_DOSAGE_UNIT}?(?=\s|$|[;,()])",
    re.IGNORECASE,
)
_HYPHEN_RELEASE = re.compile(
    r"(?<=[a-z])-(er|xr|xl|sr|dr|cr|ir|mr|la|sa|pr|tr|ec|odt)(?=\s|$|[;,()])",
    re.IGNORECASE,
)
_PART_SPLIT = re.compile(r"\s*/\s*|\s*\}\s*|\s*,\s*|\s+\+\s+")


def parse_date(text):
    match = _DATE.match((text or "").strip())
    if not match:
        return None
    day, hour, minute, second, _sign, tz_h, tz_m = match.groups()
    if hour is not None:
        if int(hour) > 23 or int(minute) > 59 or int(second or 0) > 59:
            return None
    if tz_h is not None and (int(tz_h) > 23 or int(tz_m) > 59):
        return None
    try:
        return date.fromisoformat(day)
    except ValueError:
        return None


def find_conversion(code, unit):
    return CONVERSIONS.get((code, (unit or "").strip().lower()))


def adult_from(birth):
    try:
        return birth.replace(year=birth.year + 18)
    except ValueError:
        return date(birth.year + 18, 3, 1)


def _strip_qualifiers(name):
    name = " ".join(_HYPHEN_RELEASE.sub(r" \1", name).split()).strip(" .,:;()-")
    changed = True
    while changed and name:
        changed = False
        for phrase in RELEASE_PHRASES:
            suffix = " " + phrase
            if name.endswith(suffix):
                name = name[: -len(suffix)].rstrip(" .,:;()-")
                changed = True
                break
        if changed:
            continue
        words = name.split()
        if len(words) > 1 and words[-1] in RELEASE_WORDS:
            words.pop()
            name = " ".join(words).rstrip(" .,:;()-")
            changed = True
        elif len(words) > 1 and words[-1] in SALTS and words[0] not in SALTS:
            words.pop()
            name = " ".join(words).rstrip(" .,:;()-")
            changed = True
    return name


def ingredients(description):
    text = (description or "").lower()
    text = re.sub(r"\[.*?\]", " ", text)
    text = _UNIT_SLASH.sub(r" \1 ", text)
    text = _NUM_RATIO.sub(r" \1 ", text)
    text = text.replace("{", " ")
    found = []
    for part in _PART_SPLIT.split(text):
        cleaned = _LEADING_QTY.sub("", part.strip()).lstrip(" ()")
        cleaned = re.sub(r"^\d+(?:\.\d+)?\s+", "", cleaned)
        name = _DOSE_SPLIT.split(cleaned)[0]
        name = _strip_qualifiers(name)
        for generic in BRANDS.get(name, name).split(" / "):
            if generic and generic not in found:
                found.append(generic)
    return found
