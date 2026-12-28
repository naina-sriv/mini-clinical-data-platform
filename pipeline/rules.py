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

BRANDS = {"glucophage": "metformin", "janumet": "sitagliptin / metformin"}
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

_UNIT_SLASH = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*(?:mg|mcg|ug|g|kg|ml|l|meq|mmol|unt|units?|iu|actuat|hr)"
    r"\s*/\s*(?:\d+(?:\.\d+)?\s*)?"
    r"(?:ml|l|mg|mcg|ug|g|kg|unt|units?|iu|actuat|hr|day|dose|vial|spray|drop"
    r"|inhal|patch|ea)\b",
    re.IGNORECASE,
)
_LEADING_QTY = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:hr|day|ml|l|mg|mcg|ug|g|unt|units?|iu|actuat)\b\s*",
    re.IGNORECASE,
)
_NUM_RATIO = re.compile(r"\b(\d+(?:\.\d+)?)\s*/\s*\d+(?:\.\d+)?\b")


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


def ingredients(description):
    text = (description or "").lower()
    text = re.sub(r"\[.*?\]", " ", text)
    text = _UNIT_SLASH.sub(r" \1 ", text)
    text = _NUM_RATIO.sub(r" \1 ", text)
    text = text.replace("{", " ")
    found = []
    for part in re.split(r"\s*/\s*|\s*\}\s*|\s*,\s*", text):
        cleaned = _LEADING_QTY.sub("", part.strip()).lstrip(" ()")
        cleaned = re.sub(r"^\d+(?:\.\d+)?\s+", "", cleaned)
        name = re.split(r"(?:^|\s)\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?(?=\s|$)", cleaned)[0]
        words = name.split()
        while len(words) > 1 and words[-1] in SALTS and words[0] not in SALTS:
            words.pop()
        name = " ".join(words)
        for generic in BRANDS.get(name, name).split(" / "):
            if generic and generic not in found:
                found.append(generic)
    return found
