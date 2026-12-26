#!/usr/bin/env python3
"""Step 3a: the product database on the phone, for Germany, Austria and Switzerland.

Usage:  python3 -I Scripts/search_index/phone_package.py <staged.sqlite> <OFFProducts.sqlite> --version <yyyymmddnn> --date <export date>
                                                         --date <export date, e.g. 2026-12-26T05:00:00Z>

Everything listed or scanned in one of the three countries, plus the sports brands sold online (`stage.region`). The rest of
the world is the search server's (server_index.py). Written by Scripts/off_index/build.py; the file is the same byte for byte
for the same staging. Publish it with Scripts/off_index/publish.py.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "off_index")]
import build  # noqa: E402
import stage  # noqa: E402

ON_THE_PHONE = stage.GERMANY | stage.AUSTRIA | stage.SWITZERLAND | stage.SCANNED | stage.ONLINE
FIELDS = ("code", "region", "name", "brand", "alt", "unit", "kcal", "protein", "carbs", "fat", "fiber", "quantity",
          "serving_name", "serving_amount", "scans", "german_name")


class Rows:
    """The chosen products in the order of their barcodes, as often as they are asked for."""

    def __init__(self, staged):
        self.db = sqlite3.connect(f"{staged.resolve().as_uri()}?mode=ro", uri=True)

    def __iter__(self):
        for row in self.db.execute(f"SELECT {', '.join(FIELDS)} FROM product WHERE region & {ON_THE_PHONE} ORDER BY code"):
            yield dict(zip(FIELDS, row), unit_confirmed=1)

    def __len__(self):
        return self.db.execute(f"SELECT count(*) FROM product WHERE region & {ON_THE_PHONE}").fetchone()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("staged", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--date", required=True)
    options = parser.parse_args()
    rows = Rows(options.staged)
    build.write_rows(options.target, rows, len(rows), {
        "source": "Open Food Facts (https://openfoodfacts.org), products of Germany, Austria and Switzerland",
        "source_last_modified": options.date}, version=options.version, regions=True)
    print(json.dumps({"products": len(rows), "bytes": options.target.stat().st_size, "version": options.version}))


if __name__ == "__main__":
    main()
