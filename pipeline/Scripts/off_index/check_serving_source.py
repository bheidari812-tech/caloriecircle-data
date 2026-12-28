#!/usr/bin/env python3
"""Compare the OFF extract's serving declarations to its per-100 values for indexed products.

python3 -I Scripts/off_index/check_serving_source.py OFFProducts.sqlite review.jsonl world/world-*.jsonl.gz

Accepts a phone index or the DACH staging database before export. With --server DIR or
--phone DB, compare only the exported barcodes, using the revisions selected in staging.
No product is changed.
"""
import argparse
import collections
import gzip
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evidence
import offindex


def server_codes(folder):
    manifest = json.loads((folder / "search-index.json").read_text(encoding="utf-8"))
    codes = set()
    for part in manifest["parts"]:
        data = (folder / part["name"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != part["sha256"]:
            raise ValueError(f"Checksum mismatch: {part['name']}")
        codes.update(int(line.partition(b"\t")[0]) for line in data.splitlines())
    if len(codes) != manifest["products"]:
        raise ValueError("Incomplete or duplicate server barcodes")
    return codes


def serving_check(product, unit, kcal):
    """First conflicting as-sold serving, True for consistent sets, None when incomparable."""
    result = None
    for per, basis, amount, calories, kj in evidence._label_sets(product):
        if per != "serving" or basis != unit or not amount or amount <= 0:
            continue
        if calories is None:
            if kj is None:
                continue
            calories = kj / 4.184
        expected = kcal * amount / 100
        if abs(calories - expected) > max(1.0, 0.03 * expected):
            return dict(unit=unit, amount=amount, kcal_per_100=kcal,
                        stated_kcal=calories, expected_kcal=round(expected, 2))
        result = True
    return result


def audit(database, extracts, report, server=None, phone=None):
    selected = server_codes(server) if server else None
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if phone:
            db.execute("ATTACH ? AS phone", (phone.resolve().as_uri() + "?mode=ro",))
            selected = {code for code, in db.execute("SELECT code FROM phone.product")}
        # The staging table records which revision won when a barcode appeared twice.
        revision = "modified" if any(r[1] == "modified" for r in db.execute("PRAGMA table_info(product)")) else "NULL"
        rows = {code: (unit, serving, modified, scans) for code, unit, serving, modified, scans in
                db.execute(f"SELECT code, unit, serving_amount, {revision}, scans FROM product")
                if selected is None or code in selected}
    finally:
        db.close()
    if selected is not None and len(selected) != len(rows):
        raise ValueError("Exported barcodes missing from staging")
    stats = collections.Counter(indexed=len(rows), comparable=0, review=0, with_indexed_serving=0)
    findings = []
    for path in extracts:
        with gzip.open(path, "rb") as lines:
            for line in lines:
                stats["raw"] += 1
                product = json.loads(line)
                if not isinstance(product.get("code"), str):
                    continue  # stage.py also ignores malformed barcodes
                code = offindex.canonical_barcode(product["code"])
                if code not in rows:
                    continue
                unit, serving, modified, scans = rows[code]
                if modified is not None:
                    try:
                        raw = product.get("unique_scans_n")
                        if (int(raw) if isinstance(raw, (int, float)) else 0) != scans or int(product.get("last_modified_t") or 0) != modified:
                            continue
                    except (ValueError, TypeError, OverflowError):
                        continue  # this revision could not have been selected by stage.py
                del rows[code]
                core = offindex.core_values(product)
                if isinstance(core, str):
                    stats["unreadable_values"] += 1
                    continue
                # Check source against source. Corrections in value-evidence.tsv may replace
                # the index's energy without changing the amount printed on the package.
                check = serving_check(product, "ml" if unit else "g", core[0])
                if check is None:
                    continue
                stats["comparable"] += 1
                if isinstance(check, dict):
                    stats["review"] += 1
                    stats["with_indexed_serving"] += int(serving is not None)
                    findings.append(dict(code=code, scans=scans, indexed_serving=serving, **check))
    # A conflict with an offered portion can affect quick add. Within each group, start with popular
    # products, then the largest difference per portion. No finding is dropped.
    findings.sort(key=lambda f: (f["indexed_serving"] is None, -f["scans"],
                                 -abs(f["stated_kcal"] - f["expected_kcal"]), f["code"]))
    for finding in findings:
        print(json.dumps(finding), file=report)
    return dict(stats, missing_from_extract=len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("extracts", nargs="+", type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--server", type=Path)
    selection.add_argument("--phone", type=Path)
    args = parser.parse_args()
    with args.report.open("x", encoding="utf-8") as output:
        print(json.dumps(audit(args.database, args.extracts, output, args.server, args.phone), indent=2))
