#!/usr/bin/env python3
"""Read-only review of the phone catalogues, optional public search export and manufacturer inputs.

python3 -IB Scripts/catalog/nutrition_audit.py --out /tmp/food-review [--server path/to/server03]
No value is changed or rejected. Source line numbers and product IDs let reviewers find the evidence.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
SCALE = {"kg": 1000, "g": 1, "mg": .001, "ml": 1, "cl": 10, "dl": 100, "l": 1000}
SIZE = re.compile(r"(?:(\d+)\s*[x×*]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|mg|g|ml|cl|dl|l)\b", re.I)
COUNT = re.compile(r"\b(\d{1,3})\s*(?:stk\.?|stück|pieces?|pcs|er[- ]?(?:box|pack)?)\b|"
                   r"^(\d{1,3})\s+(?:[x×]\s*)?(?=[^\W\d_])|"
                   r"\b(?:stück|pieces?|pcs)\s*\(?(\d{1,3})\)?\b", re.I)
NUTRIENTS = ("kcal", "protein", "carbs", "fat", "fiber")


def size(match):
    count, value, unit = match.groups()
    unit = unit.lower()
    return int(count or 1) * float(value.replace(",", ".")) * SCALE[unit], "g" if unit.endswith("g") else "ml"


def energy_issue(values, name="", polyols=None, erythritol=None):
    """EU 1169/2011 XIV. Polyols are part of carbs. Unknown amounts are not evidence of a wrong label."""
    kcal, protein, carbs, fat, fiber = values
    if None in (kcal, protein, carbs, fat):
        return None
    estimate = 4 * (protein + carbs) + 9 * fat + 2 * (fiber or 0)
    if erythritol is not None and polyols is None:
        polyols = erythritol
    if polyols is not None:
        if not 0 <= (erythritol or 0) <= polyols <= carbs:
            return ["invalid polyol declaration", carbs, polyols, erythritol]
        estimate -= 1.6 * polyols + 2.4 * (erythritol or 0)
    # When no separate figure was recorded, allow the full range from 2.4 to 4 kcal/g.
    low = estimate - (1.6 * carbs if polyols is None else 0)
    if "erythrit" in name.lower() and erythritol is None:
        low -= 2.4 * (carbs if polyols is None else polyols)
    tolerance = max(12, .12 * max(estimate, kcal))
    if kcal < low - tolerance or kcal > estimate + tolerance:
        return [round(low, 2), round(estimate, 2)]


def source_issues(row):
    """Independent declarations, never a comparison against values derived from that same serving."""
    if row.get("link_to"):
        return  # barcode link, no independent nutrition statement
    per, part, one = (row.get(k) or {} for k in ("per100", "portion", "per_portion"))
    unit, amount = part.get("unit"), part.get("amount")
    if per.get("kcal") is None and one.get("kcal") is None:
        yield "basis_missing", "no reference energy"
    if per.get("kcal") is not None and per.get("basis") not in ("g", "ml"):
        yield "basis_missing", per.get("basis")
    for values in (per, one):
        if values.get("polyols") is not None or values.get("erythritol") is not None:
            issue = energy_issue([values.get(k) for k in NUTRIENTS], row.get("name", ""),
                                 values.get("polyols"), values.get("erythritol"))
            if issue:
                yield "source_polyol_energy", [values.get("kcal"), issue]
    if amount is None and unit is None and one.get("kcal") is not None:
        return  # e.g. one Grande, no conversion to grams or ml
    if part and (unit not in ("g", "ml") or not amount or not 0 < amount <= 5000):
        yield "portion_invalid", part
        return
    if amount and per.get("basis") and unit != per["basis"]:
        yield "portion_unit", [per["basis"], unit]
        return
    if not amount or not one or not per:
        return
    for key in NUTRIENTS:
        a, b = per.get(key), one.get(key)
        if a is None or b is None:
            continue
        expected = a * amount / 100
        # Both declarations and the serving size may each have been rounded to whole units.
        tolerance = .5 + (.5 * amount + .5 * a + .25) / 100
        if abs(b - expected) > tolerance:
            yield "source_energy" if key == "kcal" else "source_macro", [key, round(expected, 3), b]


class Audit:
    def __init__(self, stream):
        self.stream = stream
        self.totals = Counter()
        self.findings = Counter()
        self.marked = set()
        self.groups = defaultdict(list)
        self.scans = {}

    def ranked(self, report):
        """Keep all findings. Within each severity, show frequently scanned products first."""
        urgent = {"basis_missing", "basis_invalid", "values_invalid", "invalid_source_row", "portion_invalid",
                  "portion_unit", "per100_mass", "source_energy", "source_unavailable", "offline_online"}
        weak = {"pack_without_unit", "pack_size", "pack_unit", "unconfirmed_unit"}

        def priority(line):
            key, _, reason, _ = json.loads(line)
            return (0 if reason in urgent else 2 if reason in weak else 1, -self.scans.get(key, 0))

        return "".join(sorted(report.splitlines(keepends=True), key=priority))

    def flag(self, key, name, reason, detail):
        self.findings[reason] += 1
        self.marked.add(key)
        print(json.dumps([key, name, reason, detail], ensure_ascii=False), file=self.stream)

    def product(self, source, code, name, brand, unit, values, portions=(), quantity="", scans=0):
        self.totals[source] += 1
        key = f"{source}:{code}"
        kcal = values[0]
        if unit not in ("g", "ml", "serving"):
            self.flag(key, name, "basis_invalid", unit)
        if kcal is None or any(v is not None and (v < 0 or not math.isfinite(v)) for v in values):
            self.flag(key, name, "values_invalid", values)
            return
        if unit == "g" and (kcal > 900 or sum(v or 0 for v in values[1:4]) > 102):
            self.flag(key, name, "per100_mass", values)
        issue = energy_issue(values, name)
        if issue:
            self.flag(key, name, "energy_range", [kcal, issue])
        pack = SIZE.fullmatch(quantity.strip()) if quantity else None
        total = None
        if pack:
            total, basis = size(pack)
            if basis != unit:
                self.flag(key, name, "pack_unit", [quantity, unit])
                total = None
            elif not .1 <= total <= 5000:
                self.flag(key, name, "pack_size", quantity)
        elif quantity and re.fullmatch(r"\d+(?:[.,]\d+)?(?:unknown)?", quantity.strip()):
            self.flag(key, name, "pack_without_unit", quantity)
        for label, amount in portions:
            if not (label or "").strip() or amount is None or not 0 < amount <= 5000 or unit == "serving":
                self.flag(key, name, "portion_invalid", [label, amount, unit])
            elif total is not None and amount > total + .5:
                self.flag(key, name, "portion_over_pack", [amount, quantity])
            elif amount < .1 or amount > 1500 or kcal * amount / 100 > 2500:
                self.flag(key, name, "portion_size", [label, amount, unit, kcal])
        # Only totals can collide. Two pack sizes with identical values *per 100* are normal.
        amount = 1 if unit == "serving" else (portions[0][1] if portions else total)
        if not amount or amount <= 0 or kcal <= 0:
            return
        title = name.casefold().strip()
        measure = SIZE.search(title)
        if measure:
            title = title[:measure.start()] + " " + title[measure.end():]
        match = COUNT.search(title.strip())
        number = None
        if match:
            number = int(next(n for n in match.groups() if n))
            title = COUNT.sub(" ", title.strip(), count=1)
        elif measure:
            number = int(measure[1]) if measure[1] else size(measure)
        elif pack and pack[1]:
            number = int(pack[1])
        base = " ".join(re.findall(r"\w+", title))
        if not base:
            return
        energy = kcal if unit == "serving" else kcal * amount / 100
        # A pack total is not the energy of a portion. Keep the two comparisons separate.
        basis = "pack" if not portions and unit != "serving" else "portion"
        group = (source, brand.casefold(), base, unit, basis)
        self.groups[group].append((key, name, number, amount, energy, scans))

    def variants(self):
        for group in self.groups.values():
            if len(group) < 2:
                continue
            sizes = {(r[2], r[3]) for r in group}
            if len(sizes) > 1:
                self.totals["variant_groups"] += 1
            by_energy = defaultdict(list)
            for item in group:
                by_energy[math.floor(item[4] + .5)].append(item)
            for kcal, same in by_energy.items():
                if len(same) < 2:
                    continue
                different = len({r[3] for r in same}) > 1
                counts = {r[2] for r in same if isinstance(r[2], int)}
                if not different and len(counts) <= 1:
                    continue
                for key, name, _, _, _, scans in same:
                    if scans:
                        self.scans[key] = scans
                    self.flag(key, name, "equal_count_kcal" if len(counts) > 1 else "equal_size_kcal",
                              [kcal, [r[0] for r in same if r[0] != key]])

    def manufacturers(self, data, folders):
        for i in data["items"]:
            self.product("manufacturer", i["id"], i["n"], i["b"], i["u"],
                         [i.get(k) for k in ("e", "p", "c", "f", "fi")], [(p["n"], p["a"]) for p in i.get("po", [])])
        for source in data["sources"]:
            slug = source["slug"]
            path = next((f / (slug + ".jsonl") for f in folders if (f / (slug + ".jsonl")).exists()), None)
            if path is None:
                self.flag("raw:" + slug, slug, "source_unavailable", None)
                continue
            for line, text in enumerate(path.read_text().splitlines(), 1):
                if not text.strip():
                    continue
                self.totals["raw_rows"] += 1
                key = f"raw:{slug}:{line}"
                try:
                    row = json.loads(text)
                    for problem, detail in source_issues(row):
                        self.flag(key, row.get("name"), problem, detail)
                except (ValueError, TypeError, AttributeError):
                    self.flag(key, slug, "invalid_source_row", line)

    def staples(self, app):
        swiss = (app / "Models/SwissFoodCatalogData.swift").read_text().split('"""')[1]
        bls = (app / "Resources/Assets.xcassets/BLS4.dataset/foods.tsv").read_text()
        for source, data in [("bls", bls), ("swiss", swiss)]:
            for line in data.strip().splitlines():
                fields = line.split("\t")
                self.product(source, fields[0], fields[1], "", "g", [float(v) if v not in ("", "NA") else None for v in fields[-5:]])

    def off(self, path, server=None):
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        local = {}
        for code, name, brand, unit, e, p, c, f, fi, q, label, amount, confirmed, scans in db.execute(
                "SELECT code,name,brand,unit,kcal,protein,carbs,fat,fiber,quantity,serving_name,serving_amount,unit_confirmed,scans FROM product"):
            if not confirmed:
                self.flag(f"off:{code}", name, "unconfirmed_unit", unit)
            row = (name, brand, unit, e, p, c, f, fi, q, label, amount)
            self.off_row(code, row, scans)
            if server:
                local[code] = row
        db.close()
        self.totals["offline"] = self.totals["off"]
        if server:
            for code, row, scans in server_rows(server):
                self.totals["online"] += 1
                if code in local:
                    self.totals["overlap"] += 1
                    if row != local[code]:
                        self.flag(f"off:{code}", row[0], "offline_online", [local[code], row])
                        self.off_row(code, row, scans, "online_diff")
                else:
                    self.off_row(code, row, scans)

    def off_row(self, code, row, scans, source="off"):
        name, brand, unit, e, p, c, f, fi, q, label, amount = row
        self.product(source, code, name, brand, {0: "g", 1: "ml"}.get(unit), [e, p, c, f, fi],
                     [(label, amount)] if label or amount is not None else [], q, scans)
        key = f"{source}:{code}"
        if scans and key in self.marked:
            self.scans[key] = scans


def server_rows(folder):
    manifest = json.loads((folder / "search-index.json").read_text())
    seen = set()
    for part in manifest["parts"]:
        body = (folder / part["name"]).read_bytes()
        if hashlib.sha256(body).hexdigest() != part["sha256"] or body.count(b"\n") != part["rows"]:
            raise ValueError(f"Incomplete search export: {part['name']}")
        for line in body.decode().rstrip("\n").split("\n"):
            col = line.split("\t")
            code = int(col[0])
            if code in seen:
                raise ValueError(f"Duplicate barcode {code}")
            seen.add(code)
            e, p, c, f, fi, amount = [None if v == "\\N" else float(v) for v in col[2:8]]
            yield code, (col[11], col[12], int(col[9]), e, p, c, f, fi, col[13], col[14], amount), int(col[1])
    if len(seen) != manifest["products"]:
        raise ValueError("Wrong number of products")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--server", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--manufacturers-only", type=Path, help="Review this manufacturer candidate and its sources")
    mode.add_argument("--server-only", type=Path, help="Review a server export without an installed phone catalogue")
    parser.add_argument("--offline", type=Path, help="Override the bundled OFF database for a candidate build")
    parser.add_argument("--off-only", action="store_true", help="Run without manufacturer and national tables")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    app = args.root / "App"
    with io.StringIO() as stream:
        audit = Audit(stream)
        if args.manufacturers_only:
            audit.manufacturers(json.loads(args.manufacturers_only.read_text()), [args.root / "Data/brands/raw"])
        elif args.server_only:
            for code, row, scans in server_rows(args.server_only):
                audit.off_row(code, row, scans)
            audit.totals["online"] = audit.totals["off"]
        else:
            audit.off(args.offline or app / "Resources/OFFProducts.sqlite", args.server)
        if not args.off_only and not args.server_only and not args.manufacturers_only:
            audit.manufacturers(json.loads((app / "Resources/Manufacturers.json").read_text()), [args.root / "Data/brands/raw"])
            audit.staples(app)
        audit.variants()
        (args.out / "review.jsonl").write_text(audit.ranked(stream.getvalue()))
    result = {"counts": audit.totals, "review": audit.findings, "marked": len(audit.marked)}
    text = json.dumps(result, indent=2, sort_keys=True)
    (args.out / "summary.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
