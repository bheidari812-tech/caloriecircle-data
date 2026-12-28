"""Shared rules of the Open Food Facts offline index prototype: text folding, nutrient validation
(a port of OpenFoodFactsClient.evaluate), variant grouping and the search itself.

Standard library only. The SQL and the ranking are written so that they can be ported 1:1 to Swift
(SQLite with FTS5 ships with iOS); nothing here depends on Python-specific SQLite features.
"""
import html
import math
import re
import sqlite3
import unicodedata

import evidence
import units

SCHEMA_VERSION = 2
REGION_SCHEMA = 3         # the same with `product.region` (Germany, Austria, Switzerland): needs the app's country rule
CANDIDATES = 400          # best full-text matches that are ranked in code
GRAM, MILLILITER = 0, 1

# ---------------------------------------------------------------- text

_DIGRAPHS = (("ae", "a"), ("oe", "o"), ("ue", "u"))


def fold(text):
    """Lowercase, ß→ss, diacritics removed, ae/oe/ue→a/o/u, everything else to single spaces.

    Index and query use the same folding, so "Hähnchen", "Haehnchen" and "Hahnchen" meet. The digraph
    rule also shortens words like "blue"→"blu" – harmless, because both sides are folded alike.
    """
    text = unicodedata.normalize("NFKD", (text or "").lower().replace("ß", "ss"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    for long, short in _DIGRAPHS:
        text = text.replace(long, short)
    return text


def canonical_barcode(code):
    """Digits without leading zeros as an integer (the stable product id), or None."""
    code = (code or "").strip()
    if not code or not code.isascii() or not code.isdigit() or len(code) > 14:
        return None
    value = int(code)
    return value if value > 0 else None


# ---------------------------------------------------------------- what is printed on the pack

_PRICE = r"\d+[.,]\d\d ?€"


def _text(value):
    """One line without markup; some records hold it twice ("Lay&amp;#039;s")."""
    return " ".join(html.unescape(html.unescape(str(value or ""))).split())


def printed_name(text, code):
    """(the name, further words about the product). Some records hold a line of a shop instead of the name: "Bahlsen Kipferl
    4017100376108 Haselnuss-Mürbegebäck mit Vanillegeschmack", "Cantuccini 300g 1.69€ 1kg 5.63€". The name stands in front of the
    product's own barcode or the first price. Empty when there is nothing else."""
    text, own = _text(text), rf"(?<!\d)0*{code}(?!\d)"
    found = re.search(f"{own}|{_PRICE}", text)
    if not found:
        return text, ""
    front, rest = (" ".join(re.sub(f"{own}|{_PRICE}|\\b(?:GTIN|EAN)\\b", " ", t).split()).strip(" -–,:;|/(")
                   for t in (text[:found.start()], text[found.end():]))
    if sum(c.isalpha() for c in front) < 3:
        return f"{front} {rest}".strip(), ""
    return front, "" if "€" in found[0] else rest


# "GmbH & Co. KG", "S.A.", "SA/NV", "Ltd" at the end of a name.
_COMPANY = re.compile(r"[\s,]\(?(?:(?:gmbh|ag)(?: ?& ?co\.?)?(?: ?(?:kg|ohg|kgaa))?|(?:& ?)?co\.? ?(?:kg|ohg)|kgaa|kg|ohg|ag|se|s\. ?a\.|sa(?:/nv)?|nv(?:/sa)?|n\.v\."
                      r"|b\.?v\.?|s\.? ?p\.? ?a\.?|s\.?r\.?l\.?|s\.?a\.?s\.?|s\.?a\.?r\.?l\.?|s\.?a\.?u\.?|s\.?l\.?u?\.?|ltd\.?|limited(?: liability company)?"
                      r"|inc\.?|corp\.?|llc|plc|a/s|ab|oy|as|sp\.? ?z ?o\.? ?o\.?|spółka z ograniczoną odpowiedzialnością)\)?\.?$", re.I)
# What companies put behind the brand: "Danone Belux nv", "Ferrero Technical Services Srl".
_DIVISION = {"aliment", "austria", "belgie", "belgium", "belux", "co", "commerciale", "company", "danmark", "deutschland", "emea", "espana",
             "europe", "food", "foods", "france", "germany", "global", "group", "handels", "holding", "iberica", "international", "italia",
             "nederland", "netherlands", "norge", "osterreich", "polska", "portugal", "principal", "produits", "produktions", "schweiz",
             "services", "spain", "suisse", "sverige", "switzerland", "technical", "trading", "uk", "vertrieb", "vertriebs"}
_NOT_A_BRAND = re.compile(rf"{_PRICE}|\d ?(?:g|kg|ml|l|kcal)\b|^(?:gmbh|limited|ltd\.?|(?:\w\.){{2,}}\w?)$", re.I)


def printed_brand(text, name):
    """The brands as somebody would say them, separated by commas: no legal forms ("COCA-COLA SERVICES SA/NV"), no brand twice in
    capitals, the owner of a brand behind it ("Barilla G. e R. Fratelli SpA" is none any more beside "Barilla") unless the product
    is called so, and no ingredients or advertising."""
    parts = [part for part in (" ".join(p.split()) for p in _text(text).split(",")) if part]
    said = f" {fold(name)} "

    def is_said(part):
        return bool(fold(part)) and f" {fold(part)} " in said
    if len(parts) > 8:                       # a list of ingredients: what the name says as well is the brand
        parts = [part for part in parts if is_said(part)] or parts[:1]
    brands, owners = {}, {}
    for part in parts:
        if len(part) > 60:                   # "The Jordans & Ryvita Company Limited - A Division of …"
            part = re.split(r" [-–] ", part)[0]
        if len(part) > 60 or _NOT_A_BRAND.search(part):
            continue
        words = _COMPANY.sub("", part).split()               # "Spa" alone is a water
        is_owner = len(words) < len(part.split())
        while is_owner and len(words) > 1 and fold(words[-1]) in _DIVISION:
            words.pop()
        part = " ".join(words).strip(" -–&")
        if not part:
            continue
        group, key = owners if is_owner and not is_said(part) else brands, fold(part) or part
        if key not in group or group[key].isupper() and not part.isupper():
            group[key] = part
    known = [set(key.split()) for key in brands]
    return ", ".join([*brands.values(), *(part for key, part in owners.items() if not any(words <= set(key.split()) for words in known))])


# ---------------------------------------------------------------- validation (port of the Swift rules)

_VOLUME = re.compile(r"[0-9]\s*(?:ml|cl|dl|l)\b")
_MASS = re.compile(r"^[0-9]+(?:[.,][0-9]+)?\s*(?:(?:x|×)\s*[0-9]+(?:[.,][0-9]+)?\s*)?(?:g|gr|gramm|gram|kg)\.?(?:\s*(?:℮|e))?$")


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def core_values(product):
    """(kcal, protein, carbs, fat, fibre, declared) from either export layout, or a rejection reason.
    `declared` is what the record says its values refer to: "100g", "100ml" or something else.

    New layout (nutrition.aggregated_set): values that Open Food Facts estimated from ingredients are
    not label values and are never used. Old layout (nutriments): the "_100g" fields.
    """
    aggregated = product.get("aggregated")
    if aggregated and aggregated.get("nutrients"):
        if aggregated.get("preparation") not in (None, "as_sold"):
            return "prepared_only"
        per = aggregated.get("per")
        if per not in ("100g", "100ml"):
            return "not_per_100"
        nutrients = aggregated["nutrients"]

        def value(key):
            entry = nutrients.get(key) or {}
            return None if entry.get("source") == "estimate" else _number(entry.get("value"))
        kcal = value("energy-kcal")
        if kcal is None:
            kj = value("energy-kj")
            kj = value("energy") if kj is None else kj
            kcal = None if kj is None else kj / 4.184
        values = (kcal, value("proteins"), value("carbohydrates"), value("fat"), value("fiber"))
        declared = per
    else:
        old = product.get("nutriments") or {}
        kcal = _number(old.get("energy-kcal_100g"))
        if kcal is None:
            kj = _number(old.get("energy-kj_100g"))
            kj = _number(old.get("energy_100g")) if kj is None else kj
            kcal = None if kj is None else kj / 4.184
        values = (kcal, _number(old.get("proteins_100g")), _number(old.get("carbohydrates_100g")),
                  _number(old.get("fat_100g")), _number(old.get("fiber_100g")))
        declared = (product.get("nutrition_data_per") or "").lower().replace(" ", "")
    if any(v is None for v in values[:4]):
        return "incomplete_nutrients"
    return values + (declared,)


_VOLUME_IN_NAME = re.compile(r"(?<![a-z0-9])\d+(?:[.,]\d+)?\s*(?:ml|cl|l|liter)\b", re.IGNORECASE)
_DRINK_WORDS = ("drink", "getrank", "saft", "cola", "limo", "wasser", "schorle", "tee", "bier", "wein", "smoothie",
                "energy", "milch", "sirup", "kaffee", "nektar")


def reference_unit(product, declared):
    """(unit, confirmed), or "unclear_unit" / "unit_conflict". No conversion between g and ml.

    Open Food Facts stores values "per 100 g, or per 100 ml for liquids" in the same fields. Two independent
    statements exist: what the record declares ("100g" / "100ml") and how the package is sold (g or ml).
    A package size alone proves nothing: 4,576 German products are sold in ml but declare values per 100 g.

    confirmed   both statements agree, or the record explicitly declares "100ml" and has no package size
    assumed     no package size, no drink category, declared "100g" – which is also the default a contributor
                never touched, so a drink entered without size and category ends up here
    conflict    the statements contradict each other
    unclear     the package size cannot be read, or a drink without any size"""
    unit = str(product.get("product_quantity_unit") or "").strip().lower()
    if unit:
        basis = "mass" if unit in ("g", "kg") else "volume" if unit in ("ml", "cl", "dl", "l") else "unknown"
    else:
        quantity = str(product.get("quantity") or "").strip().lower()
        if not quantity:
            basis = "missing"
        elif _VOLUME.search(quantity):
            basis = "volume"
        elif _MASS.match(quantity):
            basis = "mass"
        else:
            basis = "unknown"
    if basis == "unknown":
        return "unclear_unit"
    if basis == "mass":
        return "unit_conflict" if declared == "100ml" else (GRAM, declared == "100g")
    if basis == "volume":
        return (MILLILITER, True) if declared == "100ml" else "unit_conflict"
    if declared == "100ml":
        return (MILLILITER, True)
    return "unclear_unit" if product.get("liquid") else (GRAM, False)


def drink_like(name):
    """Does the name suggest a drink? Only used to estimate how many assumed-gram products are doubtful."""
    folded = fold(name)
    return any(word in folded for word in _DRINK_WORDS)


def documented_mass(product, name):
    """Require all core label readings in grams, as sold, without contradictory size or liquid evidence."""
    if product.get("liquid") or drink_like(name) or product.get("quantity") or product.get("product_quantity_unit"):
        return False
    labels = product.get("declared_bases") or []
    if not labels or any(v[:4] != ["100g", "g", 100, "as_sold"] for v in labels):
        return False
    entries = (product.get("aggregated") or {}).get("nutrients") or {}
    energy = next((key for key in ("energy-kcal", "energy-kj", "energy")
                   if _number((entries.get(key) or {}).get("value")) is not None), None)
    for key in (energy, "proteins", "carbohydrates", "fat"):
        entry = entries.get(key) or {}
        if entry.get("source") not in ("packaging", "manufacturer", "producer") or entry.get("source_per") != "100g":
            return False
        if entry.get("unit") != ("kcal" if key == "energy-kcal" else "kJ" if key in ("energy-kj", "energy") else "g"):
            return False
    return True


def documented_basis(product, code, name, kcal):
    """("ml", "off_serving_set") when the label was entered per serving in ml (evidence.py), else None. Checked
    statements from the evidence file are applied before, in `evaluate`."""
    package = evidence.package_basis(product)
    kind = units.product_kind(name, product.get("categories") or ())
    unit, _ = evidence.serving_basis(product, kcal, package, kind)
    return (unit, "off_serving_set") if unit else None


def serving_columns(product, unit, name, kcal):
    """The documented serving in the product's unit (evidence.serving_portion), kept apart from the package size."""
    found = evidence.serving_portion(product, "g" if unit == GRAM else "ml", name, kcal)
    return {"serving_name": found[0] if found else "", "serving_amount": found[1] if found else None}


def consistent(product, kcal, carbs, fat, expected):
    """Do the values of a record hold although Open Food Facts reports an error for it?

    Most reported errors are about something the app neither stores nor shows: salt against sodium, vitamins, labels, one
    serving. So the values decide, not the report: sugar and saturated fat fit into their totals, the energy fits protein,
    carbohydrates and fat (`expected`), and it does so closely or the label's kilojoules confirm it.
    Measured on the export of 2026-12-26 against clean products of the same brand and name: what this accepts differs from
    them in 26 % of the cases, products without any report in 27 %, what it leaves out in 70 %."""
    more = product.get("more") or {}
    if (more.get("sugars") or 0) > carbs + 1 or (more.get("saturated-fat") or 0) > fat + 1:
        return False
    difference, kilojoules = abs(kcal - expected), label_kilojoules(product)
    if difference > max(15, 0.12 * expected):
        return False
    return difference <= max(5, 0.05 * expected) or (
        kilojoules is not None and abs(kilojoules / 4.184 - kcal) <= max(6, 0.05 * kcal))


def label_kilojoules(product):
    """The kilojoules per 100 g or ml when the record states them next to the kcal, else None: kcal that were derived from
    them cannot be confirmed by them."""
    nutrients = (product.get("aggregated") or {}).get("nutrients")
    if nutrients:
        kcal, kj = ((nutrients.get(key) or {}).get("value") for key in ("energy-kcal", "energy-kj"))
    else:
        old = product.get("nutriments") or {}
        kcal, kj = old.get("energy-kcal_100g"), old.get("energy-kj_100g")
    return None if _number(kcal) is None else _number(kj)


# kcal per 100 g that a dry food of this kind cannot fall below. Less means the values of one piece or serving were entered
# as if they were per 100 g ("Biscuits, 74 kcal"). Of 215 such records with a twin of the same brand and name, 198 twins
# have far more energy (export of 2026-12-26).
_LEAST_ENERGY = {"en:biscuits": 180, "en:chocolates": 220, "en:chocolate-candies": 220, "en:potato-crisps": 220,
                 "en:cereal-bars": 160, "en:bars": 150, "en:candies": 110, "en:gummi-candies": 150, "en:honeys": 150,
                 "en:breads": 100, "en:protein-powders": 150, "en:nut-butters": 220, "en:hazelnut-spreads": 220}
_NOT_DRY = {"en:beverages", "en:desserts", "en:dairies", "en:frozen-foods", "en:meals", "en:sauces", "en:soups",
            "en:sweeteners", "en:chewing-gum", "en:chestnut-spreads", "en:fries"}


def per_piece(product, kcal, fibre):
    """Are these the values of one piece rather than of 100 g? Low-sugar sweets made of fibre really have so little."""
    categories = product.get("categories") or ()
    return (fibre or 0) < 20 and any(kcal < _LEAST_ENERGY.get(c, 0) for c in categories) and _NOT_DRY.isdisjoint(categories)


# What Open Food Facts itself has marked as no food: cosmetics, pet food, tobacco, records of tests.
_NO_FOOD = {"en:non-food-products", "en:open-beauty-facts", "en:open-pet-food-facts", "en:open-products-facts"}
# Kinds of food that always have energy, and those that really have none, whatever else a record says about them.
_ALWAYS_ENERGY = {"en:alcoholic-beverages", "en:beers", "en:cereals-and-potatoes", "en:dairies", "en:eggs", "en:fats", "en:fishes",
                  "en:fruits", "en:honeys", "en:juices-and-nectars", "en:legumes", "en:meals", "en:meat-alternatives", "en:meats",
                  "en:nuts", "en:seeds", "en:vegetables", "en:wines"}
_NO_ENERGY = {"en:waters", "en:salts", "en:sweeteners"}


def nothing_entered(product):
    """All values are 0: right for water and salt, a gap in the record for beer and minced meat. Of 33,800 such records in the
    export of 2026-12-26 this finds 935; of the 3,733 sold in the three countries 76, all of them looked at."""
    categories = set(product.get("categories") or ())
    return categories.isdisjoint(_NO_ENERGY) and (not categories.isdisjoint(_ALWAYS_ENERGY) or any(
        "energy-value" in tag and "-serving-" not in tag for tag in product.get("data_quality_errors_tags") or []))


def evaluate(product):
    """A row for the index, or the name of the first rule the product fails (rules in a fixed order)."""
    code = canonical_barcode(product.get("code"))
    if code is None:
        return "invalid_barcode"
    if product.get("obsolete"):
        return "obsolete"
    if not _NO_FOOD.isdisjoint(product.get("categories") or ()):
        return "not_food"
    german = (product.get("product_name_de") or "").strip()
    name, described = printed_name(german or product.get("product_name"), code)
    if not any(c.isalnum() for c in name):
        return "missing_name"
    core = core_values(product)
    if isinstance(core, str):
        return core
    kcal, protein, carbs, fat, fibre, declared = core
    # The sum as it is stored: the app refuses a whole package for one product above it.
    if not (0 <= kcal <= 1000) or not all(0 <= v <= 100 for v in (protein, carbs, fat)) \
            or round(protein, 2) + round(carbs, 2) + round(fat, 2) > 102:
        return "implausible_nutrients"
    if not (kcal or protein or carbs or fat) and nothing_entered(product):
        return "nothing_entered"
    usable_fibre = fibre if fibre is not None and 0 <= fibre <= 100 else None
    expected = 4 * protein + 4 * carbs + 9 * fat + 2 * (usable_fibre or 0)
    if kcal > expected * 1.5 + 50 or kcal < expected * 0.5 - 50:
        return "implausible_nutrients"
    # Ingredient/category disagreements do not invalidate independently complete nutrition.
    advisory = ("en:mutually-exclusive-tags-for-categories-", "en:ingredients-single-ingredient-from-category-")
    if any(not tag.startswith(advisory) for tag in product.get("data_quality_errors_tags") or []) \
            and not consistent(product, kcal, carbs, fat, expected):
        return "quality_errors"
    if evidence.withheld(code, kcal):
        return "documented_wrong_values"  # Data/units/withheld.tsv
    reference = reference_unit(product, declared)
    rule = "record"
    checked = evidence.documented_unit(code, kcal)
    if checked:
        # A checked label photo or manufacturer page for exactly these values decides, also against the record.
        reference, rule = ((GRAM if checked[0] == "g" else MILLILITER), True), "documented_" + checked[1]
    if not isinstance(reference, str):
        unit, confirmed = reference
        if not confirmed and declared == "100g" and documented_mass(product, name):
            confirmed = True
        if unit == GRAM and _VOLUME_IN_NAME.search(name) and not checked:
            reference = "unit_conflict"      # "… 250 ml" in the name, but everything else says per 100 g
    if isinstance(reference, str) or not confirmed:
        # The record alone does not decide. First what is documented (evidence.py: a label entered per serving, a
        # checked photo or manufacturer page), then the shared unit rules, which look at label, package and what the
        # product is (units.py). A unit the record already confirmed is never changed.
        documented = documented_basis(product, code, name, kcal)
        if documented:
            unit, confirmed, rule = (GRAM if documented[0] == "g" else MILLILITER), True, "documented_" + documented[1]
        else:
            resolved, rule = units.resolve(name, product.get("categories"), product.get("quantity"),
                                           product.get("product_quantity_unit"), declared, product.get("declared_bases"), kcal)
            if resolved:
                unit, confirmed = (GRAM if resolved == units.GRAM else MILLILITER), True
            elif isinstance(reference, str):
                return reference
    brand = printed_brand(product.get("brands"), name)
    alternatives = [product.get(k) for k in ("product_name", "generic_name_de", "abbreviated_product_name_de")]
    if product.get("lc") == "de":
        alternatives.extend(product.get(k) for k in ("generic_name", "abbreviated_product_name"))
    scans = product.get("unique_scans_n")
    serving = serving_columns(product, unit, name, kcal)
    # Values recognised as wrong are replaced by the label's own declaration (Data/units/value-evidence.tsv), after
    # unit and serving were decided on the record as it is.
    basis = "g" if unit == GRAM else "ml"
    prepared = evidence.prepared_serving(code, product.get("quantity"), basis, kcal, serving["serving_amount"])
    if prepared and "zubereitet" not in name.lower():
        name += " (zubereitet)"
    corrected = evidence.documented_values(code, basis, kcal, (protein, carbs, fat, usable_fibre))
    if corrected:
        kcal, protein, carbs, fat, usable_fibre = corrected
    elif unit == GRAM and per_piece(product, kcal, usable_fibre):
        return "values_per_piece"
    return {
        "code": code, "name": name, "brand": brand,
        "alt": " ".join(sorted({fold(t) for t in (described, *(t for a in alternatives for t in printed_name(a, code)))} - {fold(name), ""})),
        # Two decimals: more only come from converting a serving, and the phone and the server must hold the same number.
        "unit": unit, "unit_confirmed": int(confirmed), "unit_rule": rule, "kcal": round(kcal, 2), "protein": round(protein, 2),
        "carbs": round(carbs, 2), "fat": round(fat, 2), "fiber": None if usable_fibre is None else round(usable_fibre, 2),
        # A dry pack must not become a second shortcut with the prepared food's values.
        "quantity": "" if prepared else evidence.documented_package(code, product.get("quantity"))
                    or " ".join(str(product.get("quantity") or "").split()),
        **serving,
        "scans": int(scans) if isinstance(scans, (int, float)) else 0,
        # Is the shown name known to be German? (explicit German name, or German main language)
        "german_name": 1 if german or product.get("lc") == "de" else 0,
        "modified": int(product.get("last_modified_t") or 0),
    }


# ---------------------------------------------------------------- variants

_SIZE = re.compile(r"^(?:\d+(?:x\d+)?|\d*(?:g|kg|ml|cl|l|er|x|stuck|pack|st|pet|dose|flasche|mehrweg|einweg|pfand|liter|gramm|stk|packung))$")


def first_brand(brand):
    return fold(brand.split(",")[0]) if brand else ""


def core_name(name, brand):
    """Folded name without brand words and without package-size words ("1,5 l", "6x330ml", "Dose")."""
    brand_words = set(first_brand(brand).split())
    sized = [w for w in fold(name).split() if not _SIZE.match(w)]
    words = [w for w in sized if w not in brand_words]
    return " ".join(words or sized) or fold(name)


_LEGAL_FORMS = {"gmbh", "co", "kg", "ag", "the", "company", "sa", "nv", "srl", "services", "technical", "und", "and"}
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?) *%")


class Variant:
    """What a product row says, to tell whether another one would only say it once more: the same product in another size, or
    entered a second time ("Kidneybohnen · Bonduelle" and "Bonduelle Kidney Bohnen"). The app's `OFFVariant`."""

    def __init__(self, name, brand, kcal):
        words = fold(name).split()
        percents = [("-" if re.search(r"(?:^| )-$", name[:m.start()]) else "") + str(float(m[1].replace(",", "."))) for m in _PERCENT.finditer(name)]
        # "72 %" may be left out on one of two packs, "-30 %" is another recipe. What is all of it ("100 % Whey") tells nothing apart.
        self.percents = [p for p in percents if p[0] != "-" and p != "100.0"]
        self.words = ([w for w in words if not _SIZE.match(w)] or words) + [p for p in percents if p[0] == "-"]
        self.brands = []
        for part in brand.split(","):
            named = [w for w in fold(part).split() if w not in _LEGAL_FORMS]
            if any(w != "bio" for w in named):                              # "Bio" alone names nobody
                self.brands.append((set(named), "".join(named)))
        self.brand_words = set().union(*(w for w, _ in self.brands))
        self.organic = any(w.startswith("bio") or w.endswith("bio") for w in (*self.words, *self.brand_words))
        self.kcal = kcal

    @property
    def keys(self):
        """Two that say the same have one of these in common: the name written together or its words in any order, each with and
        without the brand."""
        rest = [w for w in self.words if w not in self.brand_words and w != "bio"] or self.words
        together = [set(rest), {*self.words, *self.brand_words}] + [{*self.words, *w} for w, _ in self.brands]
        return ["".join(self.words), "".join(rest)] + [" ".join(sorted(words)) for words in together]

    def says(self, other):
        """Whether `other` adds nothing to this one, which is shown: the same words, a brand in common and nearly the same
        energy. The unit does not count, one of the two is mistaken then. Without a brand `other` says less, but never stands
        for one with a brand."""
        if abs(self.kcal - other.kcal) > max(3.0, 0.04 * max(self.kcal, other.kcal)):
            return False
        if self.percents and other.percents and self.percents != other.percents:
            return False
        if other.brands and (self.organic != other.organic or not any(
                x == y or a <= b or b <= a for a, x in self.brands for b, y in other.brands)):
            return False
        common = self.brand_words & other.brand_words
        written = [("".join(v.words), "".join([w for w in v.words if w not in common] or v.words)) for v in (self, other)]
        return any(a == b for a, b in zip(*written)) or (
            set(other.words) <= set(self.words) | self.brand_words and set(self.words) <= set(other.words) | other.brand_words)


# ---------------------------------------------------------------- search

def distance(a, b, limit):
    """Damerau-Levenshtein distance (adjacent transposition counts 1), or limit + 1 when above the limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous2, previous = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            cost = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            if previous2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, previous2[j - 2] + 1)
            current.append(cost)
        if min(current) > limit:
            return limit + 1
        previous2, previous = previous, current
    return previous[-1]


class Index:
    def __init__(self, path):
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.db.execute("PRAGMA query_only = 1")

    def close(self):
        self.db.close()

    def barcode(self, text):
        code = canonical_barcode(text)
        if code is None:
            return None
        return self._row(self.db.execute(_SELECT + " WHERE p.code = ?", (code,)).fetchone())

    @staticmethod
    def _row(r):
        if r is None:
            return None
        keys = ("code", "name", "brand", "unit", "kcal", "protein", "carbs", "fat", "fiber", "quantity", "scans",
                "german_name", "unit_confirmed")
        return dict(zip(keys, r))

    @staticmethod
    def match_expression(tokens, alternatives=None):
        """All words must occur; the last one may be a prefix. Adjacent words may also be written together
        ("coca cola" finds "cocacola"). `alternatives` maps a word to corrected spellings."""
        alternatives = alternatives or {}
        parts = []
        for i, token in enumerate(tokens):
            last = i == len(tokens) - 1
            options = [f'"{token}"' + ("*" if last and len(token) >= 2 else "")]
            options += [f'"{other}"' for other in alternatives.get(token, [])]
            parts.append("(" + " OR ".join(options) + ")")
        expression = " AND ".join(parts)
        if len(tokens) >= 2:
            joined = [tokens[:i] + [tokens[i] + tokens[i + 1]] + tokens[i + 2:] for i in range(len(tokens) - 1)]
            for variant in joined:
                words = [f'"{t}"' + ("*" if i == len(variant) - 1 else "") for i, t in enumerate(variant)]
                expression += " OR (" + " AND ".join(words) + ")"
        return expression

    def known(self, token, prefix):
        """Is the word in the index (for the last word: does any indexed word start with it)?"""
        if prefix:
            return self.db.execute("SELECT 1 FROM vocab WHERE term >= ? AND term < ? LIMIT 1", (token, token + "\uffff")).fetchone() is not None
        return self.db.execute("SELECT 1 FROM vocab WHERE term = ?", (token,)).fetchone() is not None

    def corrections(self, token):
        """Indexed words within edit distance 1 (2 for long words) that start with the same letter."""
        if len(token) < 4 or token.isdigit():
            return []
        limit = 1 if len(token) < 8 else 2
        rows = self.db.execute(
            "SELECT term, docs FROM vocab WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ?",
            (token[0], token[0] + "￿", len(token) - limit, len(token) + limit)).fetchall()
        scored = [(distance(token, term, limit), -docs, term) for term, docs in rows if term != token]
        return [term for d, _, term in sorted(s for s in scored if s[0] <= limit)[:3]]

    def search(self, query, offset=0, limit=10):
        """One page of results: {"total", "groups", "corrected", "results": [...]}.

        `total` counts matching products, `groups` the distinct variants among the ranked candidates.
        A purely numeric query of 8+ digits is a barcode lookup.
        """
        digits = query.strip().replace(" ", "")
        if digits.isdigit() and len(digits) >= 8:
            row = self.barcode(digits)
            return {"total": int(row is not None), "groups": int(row is not None), "corrected": {},
                    "results": [dict(row, variants=1)] if row else []}
        tokens = fold(query).split()
        if not tokens or (len(tokens) == 1 and len(tokens[0]) < 2):
            return {"total": 0, "groups": 0, "corrected": {}, "results": []}
        total, ranked = self._ranked(tokens, {})
        corrected = {}
        if len(ranked) < 3:
            # Too little: allow corrected spellings for words the index does not know well.
            corrected = {t: c for i, t in enumerate(tokens)
                         if not self.known(t, prefix=i == len(tokens) - 1) and (c := self.corrections(t))}
            if corrected:
                fixed_total, fixed = self._ranked(tokens, corrected)
                if len(fixed) > len(ranked):
                    total, ranked = fixed_total, fixed
                else:
                    corrected = {}
        return {"total": total, "groups": len(ranked), "corrected": corrected, "results": ranked[offset:offset + limit]}

    def _ranked(self, tokens, alternatives):
        expression = self.match_expression(tokens, alternatives)
        total = self.db.execute("SELECT count(*) FROM search WHERE search MATCH ?", (expression,)).fetchone()[0]
        if total == 0:
            return 0, []
        # bm25 weights: name, brand, alternative names. The popularity term keeps often-scanned products
        # among the candidates when thousands of names contain the word.
        rows = self.db.execute(
            _SELECT + " JOIN (SELECT rowid AS id, bm25(search, 10.0, 5.0, 1.0) AS score FROM search"
            " WHERE search MATCH ?) m ON m.id = p.code"
            " ORDER BY m.score - 0.6 * min(p.scans, 200) / 200.0 LIMIT ?", (expression, CANDIDATES)).fetchall()
        accepted = [set([t] + alternatives.get(t, [])) for t in tokens]
        scored = []
        for raw in rows:
            row = self._row(raw)
            name = fold(row["name"])
            brand = fold(row["brand"])
            name_words, both = name.split(), (name + " " + brand).split()
            row["core"] = core_name(row["name"], row["brand"])
            tier = self._tier(accepted, name_words, both, row["core"])
            weaker_identity = not row["quantity"] and row["unit"] == GRAM and tier != 0
            scored.append((2 if tier == 4 else int(weaker_identity), tier,
                           1 - row["german_name"], not row["brand"], 1 - row["unit_confirmed"], -row["scans"], len(name),
                           row["code"], row))
        scored.sort(key=lambda s: s[:-1])
        # One entry per variant: the best-ranked product represents the others.
        by_key, results = {}, []
        for *_, row in scored:
            variant = Variant(row["name"], row["brand"], row["kcal"])
            shown = next((r for key in variant.keys for v, r in by_key.get(key, ()) if v.says(variant)), None)
            if shown is not None:
                shown["variants"] += 1
            else:
                row["variants"] = 1
                for key in variant.keys:
                    by_key.setdefault(key, []).append((variant, row))
                results.append(row)
        return total, results

    @staticmethod
    def _tier(accepted, name_words, both, core):
        def covered(words, whole):
            joined = "".join(words)
            for i, options in enumerate(accepted):
                last = i == len(accepted) - 1
                if any(w == o for w in words for o in options):
                    continue
                if whole or not any(o in joined or (last and any(w.startswith(o) for w in words)) for o in options):
                    return False
            return True
        def exact(words):
            return len(words) == len(accepted) and all(w in options for w, options in zip(words, accepted))
        def consists(rest, accepted):       # the same words, spaced differently
            return not rest if not accepted else any(rest.startswith(o) and consists(rest[len(o):], accepted[1:]) for o in accepted[0])
        if exact(name_words) or exact(core.split()) or consists("".join(name_words), accepted):
            return 0            # exact product name
        if covered(name_words, whole=True):
            return 1            # name with additional words
        if covered(name_words, whole=False):
            return 2            # name contains the words as a prefix or written together
        if covered(both, whole=False):
            return 3            # brand + name
        return 4                # alternative names only


_SELECT = ("SELECT p.code, p.name, p.brand, p.unit, p.kcal, p.protein, p.carbs, p.fat, p.fiber, p.quantity,"
           " p.scans, p.german_name, p.unit_confirmed FROM product p")
