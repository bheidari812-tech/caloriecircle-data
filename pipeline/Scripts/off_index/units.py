"""Which unit a product's "per 100" values refer to: grams or millilitres. Shared rules of CalCircle.

Open Food Facts stores values "per 100 g, or per 100 ml for liquids" in the same fields. Its declaration field, and
the "per" of a nutrition table entered from the package, default to 100 g whether or not a contributor looked: Fanta
1.5 l and UHT milk are listed "per 100 g". So "100 ml" is a statement, "100 g" is not. The unit is decided from
evidence, strongest first, and never by converting between g and ml:

1. stated ml   the record or the entered table says 100 ml, and the package is not sold by weight.
2. package     sold by weight (g, kg): per 100 g. Sold by volume (ml, l): per 100 ml when the product is a drink;
               foods often labelled per 100 g although sold by volume (ice cream, sauces, oils, cream, soups) and
               solids in a volume package stay open.
3. kind        no usable package size ("4pcs", "55unknown" or nothing): what the product is decides, by the head of
               its name ("Milchschokolade" is chocolate, "Schokomilch" is milk, "Saft-Goldbären" are gummy bears),
               else by its categories. Solids and powders: g. Drinks: ml, unless more than 200 kcal per 100 make
               them the powder or the chocolate ("Shake", "Kakao Drink", "Milk Chocolate"), then g. Drinks often
               labelled per 100 g or also sold as powder or pads (kefir, buttermilk, coffee drinks, shakes) stay open.

A unit the record itself already confirmed (offindex.reference_unit) is never changed. Anything else stays open; the
app then offers g or ml in the amount view, without converting.

The word lists live in App/Resources/UnitRules.json (bundled with iOS, copied to Android): the same data drives
FoodUnitRules.swift and UnitRules.kt. Shared cases: Tests/UnitRuleCases.tsv, checked by all three.
"""
import json
import re
import unicodedata
from pathlib import Path

GRAM, MILLILITER = "g", "ml"
RULES_FILE = Path(__file__).resolve().parents[2] / "App" / "Resources" / "UnitRules.json"
_RULES = json.loads(RULES_FILE.read_text(encoding="utf-8"))
DENSE_DRINK_KCAL = _RULES["denseDrinkKcal"]
CATEGORIES = {kind: set(tags) for kind, tags in _RULES["categories"].items()}
NOT_HEADS = {head: tuple(words) for head, words in _RULES["notHeads"].items()}
_ALCOHOL_PARTS = tuple(_RULES["alcoholParts"])
_ALCOHOL_WORDS = set(_RULES["alcoholWords"])
_CONNECTORS = set(_RULES["connectorWords"])


def fold(text):
    """Lower case, ß→ss, no accents, ae/oe/ue→a/o/u; "- " joins a compound; a few two-word names become one."""
    text = unicodedata.normalize("NFKD", (text or "").lower().replace("ß", "ss"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    for long, short in (("ae", "a"), ("oe", "o"), ("ue", "u")):
        text = text.replace(long, short)
    text = re.sub(r"-\s+", "-", text)
    return text.replace("ice cream", "icecream").replace("iced coffee", "icedcoffee").replace("cold brew", "coldbrew")


def _table(groups):
    # Longer heads first: "milchreis" (solid) before "reis", "buttermilch" (drink) before "butter".
    return sorted(((head, kind) for kind, heads in groups.items() for head in heads), key=lambda item: (-len(item[0]), item[0]))


_STRONG, _WEAK = _table(_RULES["strongHeads"]), _table(_RULES["weakHeads"])
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _kind(word, table):
    for head, kind in table:
        if word == head or (len(head) >= 3 and word.endswith(head) and len(word) - len(head) >= 2):
            if any(word.endswith(other) for other in NOT_HEADS.get(head, ())):
                continue
            return kind
    return None


def word_kind(word):
    """(strong kind, weak kind) of one folded word or hyphenated compound, by the head of its last part."""
    last = word.rsplit("-", 1)[-1]
    return _kind(last, _STRONG), _kind(last, _WEAK)


def _signals(words):
    strong, weak = set(), set()
    for word in words:
        if len(word) < 2:
            continue
        s, w = word_kind(word)
        if s:
            strong.add(s)
        elif w:
            weak.add(w)
    return strong, weak


def name_signals(name):
    """(kinds of strong heads, kinds of weak heads) in a name.

    A name is read up to its first connector ("Linsencurry mit Kokosmilch", "Thunfisch in Olivenöl"): what follows is
    an ingredient or a flavour. When that part names nothing ("Ananas in Saft"), the name says nothing."""
    words = _WORD.findall(fold(name))
    for i, word in enumerate(words):
        if i and word in _CONNECTORS:
            return _signals(words[:i])
    return _signals(words)


def name_kinds(name):
    """Kinds named by the strong heads of a name, or by its weak heads when it has no strong one."""
    strong, weak = name_signals(name)
    return strong or weak


def category_kinds(categories):
    tags = set(categories or ())
    return {kind for kind in ("powder", "drink", "label", "solid") if tags & CATEGORIES[kind]}


def _decide(kinds):
    if "powder" in kinds:
        return "powder"
    if kinds == {"drink", "weighed"}:
        return "weighed"
    if kinds in ({"solid"}, {"drink"}, {"weighed"}, {"label"}):
        return next(iter(kinds))
    if kinds == {"solid", "label"}:
        return "label"
    return None


def product_kind(name, categories=()):
    """"solid", "powder", "drink", "weighed" (a drink often labelled per 100 g), "label" (only a label decides) or None
    (unknown or contradictory).

    The name decides first, because contributors fill it in more carefully than categories; categories decide when
    the name says nothing. Powder wins over drink (a protein shake powder is measured in grams)."""
    kinds = name_kinds(name)
    if kinds:
        return _decide(kinds)
    kinds = category_kinds(categories)
    return _decide(kinds) if kinds else None


def has_alcohol(name):
    words = _WORD.findall(fold(name))
    return any(part in word for word in words for part in _ALCOHOL_PARTS) or any(w in _ALCOHOL_WORDS for w in words)


# ---------------------------------------------------------------- package size

_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gr|gramm|gram|grams|mg|ml|cl|dl|l|liter|litre|ltr)\b")
_MASS_UNITS = {"kg", "g", "gr", "gramm", "gram", "grams", "mg"}
_PIECES = re.compile(r"^\s*\d*\s*(?:x\s*\d+\s*)?(?:pcs|pc|pieces|piece|stuck|stk|st|portionen|riegel|beutel|kapseln|"
                     r"tabletten|dragees|eier)\.?\s*$")
_VOLUME_IN_NAME = re.compile(r"(?<![a-z0-9])\d+(?:[.,]\d+)?\s*(?:ml|cl|l|liter)\b")


def package_basis(quantity, quantity_unit=""):
    """"mass", "volume", "pieces", "missing" or "unknown" from the structured unit or the quantity text."""
    unit = (quantity_unit or "").strip().lower()
    if unit in ("g", "kg", "mg"):
        return "mass"
    if unit in ("ml", "cl", "dl", "l"):
        return "volume"
    text = fold(quantity or "").strip()
    if not text:
        return "unknown" if unit else "missing"
    units = {m.group(2) for m in _AMOUNT.finditer(text)}
    mass, volume = units & _MASS_UNITS, units - _MASS_UNITS
    if mass and not volume:
        return "mass"
    if volume and not mass:
        return "volume"
    if mass and volume:
        return "unknown"
    return "pieces" if _PIECES.match(text) else "unknown"


# ---------------------------------------------------------------- decision

def label_says_ml(declared_bases):
    """A nutrition table entered from the package that states 100 ml (and no entry that states 100 g)."""
    pers = {str((entry or [None])[0] or "").replace(" ", "").lower() for entry in declared_bases or ()}
    return "100ml" in pers and "100g" not in pers


def resolve(name="", categories=(), quantity="", quantity_unit="", declared="", declared_bases=(), kcal=None):
    """(unit, rule) with unit "g", "ml" or None (open: the user picks in the amount view).

    `declared`: OFF's nutrition_data_per (or the per of the new nutrition layout). `kcal`: energy per 100."""
    declared = (declared or "").replace(" ", "").lower()
    stated_ml = declared == "100ml" or label_says_ml(declared_bases)
    package = package_basis(quantity, quantity_unit)
    kind = product_kind(name, categories)
    solid = kind in ("solid", "powder")
    if stated_ml:
        if package == "mass":       # often the values of the prepared soup or drink: nothing to decide on
            return None, "stated_ml_sold_by_weight"
        if solid:
            return None, "stated_ml_but_solid_name"
        return MILLILITER, "stated_ml"
    if package == "mass":
        if _VOLUME_IN_NAME.search(fold(name)) and not solid:
            return None, "mass_but_volume_in_name"
        return GRAM, "package_mass"
    if package == "volume":
        if kind in ("drink", "weighed"):
            return MILLILITER, "package_volume_drink"
        if solid:
            return None, "volume_but_solid"
        return None, "volume_label_only" if kind == "label" else "volume_unknown_kind"
    # No usable size: pieces, nothing, or unreadable.
    if solid:
        return GRAM, "kind_solid"
    dense = kcal is not None and kcal > DENSE_DRINK_KCAL and not has_alcohol(name)
    if kind in ("drink", "weighed"):
        # Nothing drinkable without alcohol has more than 200 kcal per 100 ml: a "Shake", "Kakao Drink" or
        # "Milk Chocolate" that dense is the powder or the chocolate, labelled per 100 g as sold.
        if dense:
            return GRAM, "kind_drink_name_but_dense"
        # Kefir, buttermilk, coffee drinks and shakes are often labelled per 100 g, or are the powder or the pads.
        return (None, "kind_drink_often_weighed") if kind == "weighed" else (MILLILITER, "kind_drink")
    if kind is None and dense:
        strong, weak = name_signals(name)
        named = strong | weak
        if named and "label" not in named and "solid" in named | category_kinds(categories):
            return GRAM, "kind_mixed_but_dense"
    return None, "kind_label_only" if kind == "label" else "kind_unknown"
