"""Documented nutrition bases and servings for the offline index (see Data/units/README.md).

Nutrition basis, package size and serving are kept apart:
- basis: whether the per-100 values are per 100 g or per 100 ml. Open Food Facts stores them in fields named "_100g"
  either way, so the field name proves nothing;
- package: the `quantity` of the record; when missing a unit or misrecorded, the net content a checked label
  states (Data/units/package-evidence.tsv, `documented_package`);
- serving: an amount in the product's own unit, offered as a portion ("1 Riegel = 55 g"), only from a nutrition table
  entered per serving whose energy matches (`serving_portion`).

A basis counts as documented when
1. the label values were entered only per serving, with the serving amount in ml, and the stored per-100 values are
   exactly those values scaled to 100 (so they are per 100 ml by construction), and nothing independent contradicts
   that unit (`serving_basis`). A serving "in g" does not count: g is what the Open Food Facts form offers first, and
   on 249 products checked against their label photos 23 such servings were wrong (the label said per 100 ml); or
2. Data/units/unit-evidence.tsv holds a checked statement for the barcode - a nutrition photo or a manufacturer page -
   and the record still has the energy that was checked (`documented_unit`). If the values change, the statement no
   longer applies and the product is decided again.
Guesses from names, categories or package shapes are never documented evidence (units.py decides those separately).
"""
import csv
import re
from pathlib import Path

import units

EVIDENCE_FILE = Path(__file__).resolve().parents[2] / "Data" / "units" / "unit-evidence.tsv"
PREPARED_FILE = EVIDENCE_FILE.with_name("prepared-evidence.tsv")
PACKAGE_FILE = Path(__file__).resolve().parents[2] / "Data" / "units" / "package-evidence.tsv"
SERVING_FILE = Path(__file__).resolve().parents[2] / "Data" / "units" / "serving-evidence.tsv"
VALUE_FILE = Path(__file__).resolve().parents[2] / "Data" / "units" / "value-evidence.tsv"
WITHHELD_FILE = Path(__file__).resolve().parents[2] / "Data" / "units" / "withheld.tsv"
_LABEL_SOURCES = ("packaging", "manufacturer", "producer")


def _number(value):
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _label_sets(product):
    """The as-sold nutrition tables entered from the package: [per, unit, quantity, kcal, kJ]."""
    sets = []
    for entry in product.get("declared_bases") or ():
        entry = list(entry) + [None] * (7 - len(entry))
        per, unit, quantity, preparation, source, kcal, kj = entry[:7]
        if source in _LABEL_SOURCES and (preparation or "as_sold") == "as_sold":
            sets.append((str(per or "").replace(" ", "").lower(), str(unit or "").lower(), _number(quantity),
                         _number(kcal), _number(kj)))
    return sets


def _close(value, kcal):
    return abs(value - kcal) <= max(1.0, 0.02 * kcal)


def serving_basis(product, kcal, package, kind):
    """("ml", reference) or (None, reason) - rule 1 above.

    Serving "in ml" checked on 961 products whose unit the index confirms independently: 0 wrong. A serving "in ml"
    on something sold by weight or solid is a typing slip, not evidence."""
    sets = _label_sets(product)
    if not sets or {s[0] for s in sets} != {"serving"}:
        return None, "not_serving_only"
    serving_units = {s[1] for s in sets}
    if len(serving_units) != 1 or not serving_units <= {"g", "ml"}:
        return None, "serving_unit_unclear"
    unit = serving_units.pop()
    checks, first = [], None
    for _, _, quantity, set_kcal, set_kj in sets:
        if not quantity or quantity <= 0:
            continue
        first = first or quantity
        if set_kcal is not None:
            checks.append(_close(set_kcal * 100 / quantity, kcal))
        elif set_kj is not None:
            checks.append(_close(set_kj / 4.184 * 100 / quantity, kcal))
    if not checks:
        return None, "no_energy_in_serving_set"
    if not all(checks):
        return None, "values_do_not_scale"
    if unit == "g":
        return None, "serving_in_g_not_documented"
    if package == "mass" or kind in ("solid", "powder"):
        return None, "serving_ml_contradicted"
    return unit, f"Portion {first:g} {unit}"


_EVIDENCE = None


def load_evidence(path=EVIDENCE_FILE):
    """{code: (unit, evidence, kcal)} from the evidence file; comment lines start with '#'."""
    table = {}
    path = Path(path)
    if not path.exists():
        return table
    with path.open(encoding="utf-8") as handle:
        # Tab-separated without quoting: the label texts may contain quote marks.
        rows = csv.reader((line for line in handle if line.strip() and not line.startswith("#")), delimiter="\t",
                          quoting=csv.QUOTE_NONE)
        header = next(rows, None)
        for row in rows:
            record = dict(zip(header, row))
            kcal = _number(record.get("kcal"))
            if record.get("unit") in ("g", "ml") and kcal is not None:
                table[str(int(record["code"]))] = (record["unit"], record["evidence"], kcal)
    return table


def documented_unit(code, kcal):
    """("g" | "ml", evidence) when the evidence file documents the basis for these values, else None - rule 2.
    A checked label statement also corrects a unit the record states itself: Open Food Facts' "100ml"/"100g" choice
    was wrong on 30 of 507 products whose label photo was read (Validation/search-2.0/units/BERICHT.md)."""
    global _EVIDENCE
    if _EVIDENCE is None:
        _EVIDENCE = load_evidence()
    found = _EVIDENCE.get(str(code))
    if found is None or not _close(kcal, found[2]):
        return None
    return found[0], found[1]


def _rows(path):
    path = Path(path)
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        rows = csv.reader((line for line in handle if line.strip() and not line.startswith("#")), delimiter="\t",
                          quoting=csv.QUOTE_NONE)
        header = next(rows, None)
        for row in rows:
            yield dict(zip(header, row))


def _recorded(text):
    return " ".join(str(text or "").split()).lower()


_PACKAGES = None


def load_packages(path=PACKAGE_FILE):
    """{code: (recorded quantity, package)} from the package evidence file."""
    return {str(int(r["code"])): (_recorded(r["recorded"]), r["package"].strip())
            for r in _rows(path) if r.get("package", "").strip()}


def documented_package(code, quantity):
    """The net content a checked label states ("750 g", "12 x 55 g") for a missing or incorrect
    package size, else None. Only while the record still holds the text that was checked: a later
    correction in Open Food Facts wins. The package never decides the nutrition basis (that is the unit)."""
    global _PACKAGES
    if _PACKAGES is None:
        _PACKAGES = load_packages()
    found = _PACKAGES.get(str(code))
    if found is None or found[0] != _recorded(quantity):
        return None
    return found[1]


_PREPARED = None


def prepared_serving(code, quantity, unit, kcal, amount):
    """Only for a checked label: the nutrition and serving describe prepared food, the pack dry mix."""
    if amount is None:
        return False
    global _PREPARED
    if _PREPARED is None:
        _PREPARED = {(int(r["code"]), _recorded(r["recorded"]), r["unit"], float(r["kcal"]), float(r["amount"]))
                     for r in _rows(PREPARED_FILE)}
    return (code, _recorded(quantity), unit, round(kcal, 2), amount) in _PREPARED


# ---------------------------------------------------------------- values

_VALUES = None
_WITHHELD = None


def load_values(path=VALUE_FILE):
    """{code: (unit, previous kcal, (kcal, protein, carbs, fat, fibre or None), evidence, prior macros)}."""
    table = {}
    for r in _rows(path):
        numbers = [_number(r.get(k)) for k in ("kcal", "protein", "carbs", "fat", "previous_kcal")]
        if r.get("unit") in ("g", "ml") and None not in numbers:
            kcal, protein, carbs, fat, previous = numbers
            table[str(int(r["code"]))] = (r["unit"], previous, (kcal, protein, carbs, fat, _number(r.get("fiber"))),
                                          r["evidence"], tuple(map(float, r.get("previous_macros", "").split())))
    return table


def load_withheld(path=WITHHELD_FILE):
    """{code: previous kcal} from the withheld file."""
    return {str(int(r["code"])): _number(r["previous_kcal"]) for r in _rows(path)
            if _number(r.get("previous_kcal")) is not None}


def documented_values(code, unit, kcal, macros=()):
    """(kcal, protein, carbs, fat, fibre or None) from the product's own label declaration, when the record's values
    were recognised as wrong and it still has the energy that was checked (`previous_kcal`) and the unit the label
    states; else None. The record's own values decide unit and serving before (in offindex.evaluate)."""
    global _VALUES
    if _VALUES is None:
        _VALUES = load_values()
    found = _VALUES.get(str(code))
    if found is None or found[0] != unit or not _close(kcal, found[1]):
        return None
    # An upstream fix can leave kcal unchanged, e.g. correcting only carbohydrate and fibre.
    if found[4] and found[4] != tuple(None if v is None else round(v, 2) for v in macros):
        return None
    return found[2]


def withheld(code, kcal):
    """True for a product left out because its values are known to be wrong and nothing documents the right ones,
    while the record still has the energy that was checked."""
    global _WITHHELD
    if _WITHHELD is None:
        _WITHHELD = load_withheld()
    previous = _WITHHELD.get(str(code))
    return previous is not None and _close(kcal, previous)


# ---------------------------------------------------------------- serving

# German names as in the apps (OFFNames.serving on iOS, servingName on Android).
_SERVING_NAMES = (("Riegel", ("riegel", "bar")), ("Scheibe", ("scheibe", "slice")),
                  ("Stück", ("stück", "stueck", "piece", "cube", "pièce", "würfel")),
                  ("Keks", ("keks", "biscuit", "cookie")), ("Glas", ("glas", "glass")), ("Becher", ("becher", "cup", "pot")),
                  ("Dose", ("dose", "can")), ("Flasche", ("flasche", "bottle")), ("Tasse", ("tasse", "mug")), ("Ei", ("egg",)))


_AMOUNT_UNITS = {"g", "gr", "grs", "gramm", "gram", "grams", "gramm", "ml", "l", "cl", "dl", "kg", "mg", "oz", "fl", "lb"}


def serving_name(text, product_name="", quantity="", amount=None):
    lower = (text or "").lower()
    count = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*([^\W\d_]+)", lower)
    if count and count.group(2) not in _AMOUNT_UNITS and count.group(1) not in ("1", "1.0", "1,0"):
        return "Portion"            # "2 slices (50 g)": the amount is for two; "55 g" is an amount, not a count
    words = set(re.findall(r"[^\W\d_]+", lower))
    for name, keys in _SERVING_NAMES:
        if words & set(keys):
            return name
    # "55 g" alone on a bar is one bar only when the package holds exactly that amount ("55unknown", "55 g"): the
    # product name alone does not say how much one bar weighs ("Mini Schoko Riegelmix 500 g", serving 22 g).
    package = [_number(n) for n in re.findall(r"\d+(?:[.,]\d+)?", str(quantity or ""))]
    single = (len(package) == 1 and amount is not None and package[0] is not None and abs(package[0] - amount) <= 0.5
              and not re.search(r"\d\s*(x|×)", str(quantity or "").lower()))
    if single and re.search(r"riegel|\bbar\b", (product_name or "").lower()) and not re.search(r"\d\s*(x|×)", lower):
        return "Riegel"
    return "Portion"


_SERVINGS = None


def load_servings(path=SERVING_FILE):
    """{code: (unit, amount)} from the serving evidence file."""
    table = {}
    for record in _rows(path):
        amount = _number(record.get("amount"))
        if record.get("unit") in ("g", "ml") and amount:
            table[str(int(record["code"]))] = (record["unit"], amount)
    return table


def documented_serving(code, unit, amount):
    """True when a label photo states this serving ("pro Portion (30 g)", "1 Riegel = 55 g") for the product."""
    global _SERVINGS
    if _SERVINGS is None:
        _SERVINGS = load_servings()
    try:
        key = str(int(str(code).strip().lstrip("0") or "0"))
    except ValueError:
        return False
    found = _SERVINGS.get(key)
    return found is not None and found[0] == unit and abs(found[1] - amount) <= max(0.5, 0.02 * amount)


def serving_portion(product, unit, name, kcal):
    """(name, amount) of the serving the label states in the product's own unit, else None. The amount comes from a
    nutrition table entered per serving from the package, whose energy is the per-100 energy for that amount (label
    rounding allowed); a serving in the other unit is never converted. Open Food Facts computes per-serving values
    from the serving size, so matching energy does not prove the amount: it is offered only when a label photo states
    the same serving (serving-evidence.tsv). Without that, 104 of 1,511 servings were another amount than the label's
    (Validation/search-2.0/units/BERICHT.md)."""
    servings = [s for s in _label_sets(product) if s[0] == "serving" and s[1] == unit and s[2]]
    amounts = {round(s[2], 2) for s in servings}
    if len(amounts) != 1:
        return None
    amount = amounts.pop()
    if not 0 < amount <= 2000 or amount == 100:
        # A "serving" of exactly 100 g/ml copies the values per 100: in a sample of label photos (BERICHT.md) every
        # such serving whose label states one was another amount (60, 115, 150, 250 g).
        return None
    expected = kcal * amount / 100
    for _, _, _, set_kcal, set_kj in servings:
        stated = set_kcal if set_kcal is not None else (set_kj / 4.184 if set_kj is not None else None)
        if stated is None or abs(stated - expected) > max(1.0, 0.03 * expected):
            return None
    text = str(product.get("serving_size") or "")
    stated = [_number(n) for n, u in re.findall(r"(\d+(?:[.,]\d+)?)\s*(g|ml)\b", text.lower()) if u == unit]
    if stated and not any(s is not None and abs(s - amount) <= max(0.5, 0.02 * amount) for s in stated):
        return None                 # the serving text tells a different story
    if not documented_serving(product.get("code"), unit, amount):
        return None
    return serving_name(text, name, product.get("quantity"), amount), amount


def package_basis(product):
    return units.package_basis(product.get("quantity") or "", product.get("product_quantity_unit") or "")
