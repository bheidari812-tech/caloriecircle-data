#!/usr/bin/env python3
"""Step 2: judge every product with the app's rules. The phone package and the search server are both built from the result.

Usage:  python3 -I Scripts/search_index/stage.py <dir with world-<n>.jsonl.gz> [<workers>]

`offindex.evaluate` decides alone (values, units, reported errors, checked label photos). Writes <dir>/staged.sqlite, table
`product`, one usable product per barcode, and <dir>/staged-stats.json with the verdicts. The same extract gives the same rows.

region, a sum: 1 listed for Germany, 2 for Austria, 4 for Switzerland; 8 scanned in one of the three since 2024 without being
listed; 16 a barcode prefix of the three (GS1) without either; 32 of a brand sold online everywhere.
"""
import gzip
import json
import multiprocessing
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "off_index")]
import offindex  # noqa: E402
from extract_world import MOST_UNREADABLE  # noqa: E402

GERMANY, AUSTRIA, SWITZERLAND, SCANNED, PREFIX, ONLINE = 1, 2, 4, 8, 16, 32
LISTED = {"en:germany": GERMANY, "en:austria": AUSTRIA, "en:switzerland": SWITZERLAND}
SINCE = 2024
# Sports nutrition and meal replacements sold in the three countries mainly online. Their German pages are often missing at
# Open Food Facts while the same product is listed for another market ("Myprotein Impact Whey Protein + Collagen": only UK,
# FR, NL, ES). Folded, letters and digits only, chosen by hand; "more" alone is ambiguous and left out.
ONLINE_BRANDS = {
    "myprotein", "prozis", "biotechusa", "foodspring", "bulk", "bulkpowders", "weider", "optimumnutrition",
    "nu3", "scitecnutrition", "scitec", "barebells", "huel", "powerbar", "quest", "questnutrition",
    "appliednutrition", "esn", "grenade", "bodyattack", "olimp", "olimpsportnutrition", "yfood", "multipower",
    "goldnutrition", "holy", "morenutrition", "peeroton", "rockanutrition", "saturo", "gymqueen", "zecplus",
    "snickershiprotein", "mynutrition", "allstars", "rawbite", "nutriful",
}
COLUMNS = ("code", "region", "name", "brand", "alt", "unit", "kcal", "protein", "carbs", "fat", "fiber", "quantity",
           "serving_name", "serving_amount", "scans", "rank_dach", "german_name", "modified")
CONTROL = re.compile(r"[\x00-\x1f\x7f]+")      # a name with a zero byte in it exists


def brand_keys(brand):
    return {re.sub(r"[^a-z0-9]+", "", part.lower()) for part in brand.split(",")}


def region(product, code, brand=""):
    online = ONLINE if brand_keys(brand) & ONLINE_BRANDS else 0
    mask = sum({LISTED[c] for c in product.get("countries_tags") or [] if c in LISTED})
    if mask:
        return mask + online
    if any(seen[0] >= SINCE for seen in (product.get("scanned") or {}).values()):
        return SCANNED + online
    prefix = int(str(code).zfill(13)[:3]) if len(str(code)) >= 12 else 0
    return online + (PREFIX if 400 <= prefix <= 440 or 900 <= prefix <= 919 or 760 <= prefix <= 769 else 0)


def judge(product):
    """(row, "usable"), or (None, the first rule it fails)."""
    row = offindex.evaluate(product)
    if isinstance(row, str) or not row["unit_confirmed"]:
        return None, row if isinstance(row, str) else "unit_assumed"
    others = {offindex.fold(product.get(k)) for k in ("product_name_fr", "product_name_it", "product_name_en") if product.get(k)}
    others -= {offindex.fold(row["name"]), ""}
    row = {k: " ".join(CONTROL.sub(" ", v).split()) if isinstance(v, str) else v for k, v in row.items()}
    return dict({k: row[k] for k in COLUMNS if k in row}, region=region(product, row["code"], row["brand"]),
                alt=" ".join([row["alt"], *sorted(others)]).strip(),
                rank_dach=min((seen[1] or 1_000_000 for seen in (product.get("scanned") or {}).values() if seen[0] >= SINCE),
                              default=None)), "usable"


def part(path):
    rows, stats = [], Counter()
    with gzip.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            product = json.loads(line)
            try:
                row, verdict = judge(product)
                listed = any(country in LISTED for country in product.get("countries_tags") or [])
            except Exception:       # a field of another shape: one product less
                row, verdict, listed = None, "unreadable", False
            stats["world:" + verdict] += 1
            if listed:
                stats["dach:" + verdict] += 1
            if row:
                rows.append(tuple(row[c] for c in COLUMNS))
    return rows, stats


def main():
    folder = Path(sys.argv[1])
    started, stats = time.monotonic(), Counter()
    target = folder / "staged.sqlite"
    target.unlink(missing_ok=True)
    db = sqlite3.connect(target)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-200000;")
    db.execute(f"CREATE TABLE product ({', '.join(c + (' INTEGER PRIMARY KEY' if c == 'code' else '') for c in COLUMNS)})")
    # The same barcode with and without leading zeros: the better-known, then the newer, then the smaller record.
    compared = "scans, {0}modified, {0}region, {0}name, {0}brand, {0}kcal"
    insert = (f"INSERT INTO product VALUES ({', '.join('?' * len(COLUMNS))}) ON CONFLICT(code) DO UPDATE SET "
              + ", ".join(f"{c}=excluded.{c}" for c in COLUMNS[1:])
              + f" WHERE (excluded.{compared.format('excluded.')}) > (product.{compared.format('product.')})")
    files = sorted(folder.glob("world-*.jsonl.gz"))
    with multiprocessing.get_context("spawn").Pool(int(sys.argv[2]) if len(sys.argv) > 2 else min(6, os.cpu_count() or 4)) as pool:
        for rows, counted in pool.imap_unordered(part, files):
            stats.update(counted)
            db.executemany(insert, rows)
    db.commit()
    if stats["world:unreadable"] > MOST_UNREADABLE * sum(n for verdict, n in stats.items() if verdict.startswith("world:")):
        target.unlink()
        sys.exit(f"{stats['world:unreadable']} products cannot be judged: the export has changed")
    result = {"products": db.execute("SELECT count(*) FROM product").fetchone()[0], "verdicts": dict(sorted(stats.items())),
              "seconds": round(time.monotonic() - started, 1)}
    (folder / "staged-stats.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
