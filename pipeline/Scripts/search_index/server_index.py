#!/usr/bin/env python3
"""Step 3b: the files of the search server, everything in the three countries and whatever anybody anywhere has scanned.

Usage:  python3 -I Scripts/search_index/server_index.py <staged.sqlite> <out-dir> --version <yyyymmddnn> --date <export date>
                                                        --repository <owner/name>

Writes <out-dir>/products-<nn>.tsv (UTF-8, tab separated, "\\N" for unknown, the columns below in this order), <out-dir>/SOURCE.md
and <out-dir>/search-index.json, which names the parts with their checksums. The server looks for that file once a night and
loads the parts itself (Server/search-index/schema.sql, `refresh`). The parts are also the open copy of the database that the
ODbL asks for, published in <owner/name>. The same staging gives the same files.

The order of the rows is the order of popularity: used in Germany, Austria or Switzerland first, then sold there, then
everything else, each by scans. The server keeps it, so "the most used that match" needs no sorting.
"""
import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "off_index")]
import offindex  # noqa: E402

COLUMNS = ("code", "scans", "kcal", "protein", "carbs", "fat", "fiber", "serving_amount", "region", "unit", "german_name", "name",
           "brand", "quantity", "serving_name", "more")
ROWS = 40_000             # about 4 MB: one request, one transaction
FEWEST = 1_000_000        # the server refuses less as well
MOST = 1_400_000          # two of them fit into the free 500 MB while they are exchanged; the least used stay out
CHOSEN = "region > 0 OR scans > 0"
ORDER = "coalesce(rank_dach, 9999999), region = 0, scans DESC, german_name DESC, code"


def field(value):
    if value is None:
        return "\\N"
    return repr(value).removesuffix(".0") if isinstance(value, float) else str(value)


def more(alt, brand):
    """Folded search words besides name and brand: other names, and a brand of several words written together."""
    first = offindex.first_brand(brand).split()
    return " ".join(p for p in (alt, "".join(first) if len(first) > 1 else "") if p)


def rows(db):
    names = [c for c in COLUMNS if c != "more"]
    for *row, alt in db.execute(f"SELECT {', '.join(names)}, alt FROM product WHERE {CHOSEN} ORDER BY {ORDER} LIMIT {MOST}"):
        yield "\t".join(field(v) for v in (*row, more(alt, row[names.index("brand")])))


def source_notes(pointer, repository):
    return f"""# CalCircle search index {pointer['version']}

{pointer['products']:,} products of [Open Food Facts](https://openfoodfacts.org) with a barcode, a name, complete values per 100 g or
100 ml and a clear unit: everything listed or scanned in Germany, Austria and Switzerland, and whatever has been scanned anywhere.

- Open Food Facts export: `openfoodfacts-products.jsonl.gz` of {pointer['source_date']}
- Files: `products-01.tsv` to `products-{len(pointer['parts']):02}.tsv`, UTF-8, tab separated, no header, `\\N` for unknown. Checksums: `search-index.json`
- Columns: {', '.join(f'`{c}`' for c in COLUMNS)}
- `region` is a sum: 1 listed for Germany, 2 Austria, 4 Switzerland, 8 scanned there, 16 a barcode from there, 32 sold online
- `unit`: 0 values per 100 g, 1 per 100 ml. `more`: further search words, folded

## Licence

This database is made available under the Open Database License (ODbL) 1.0: https://opendatacommons.org/licenses/odbl/1.0/
Any rights in individual contents are licensed under the Database Contents License (DbCL) 1.0:
https://opendatacommons.org/licenses/dbcl/1.0/

Contains data from Open Food Facts, available under the Open Database License.

## How it was made

With the scripts in the folder `pipeline` of https://github.com/{repository}, from the export named above:

    curl -sSf https://static.openfoodfacts.org/data/openfoodfacts-products.jsonl.gz | python3 -I Scripts/search_index/extract_world.py - world
    python3 -I Scripts/search_index/stage.py world
    python3 -I Scripts/search_index/server_index.py world/staged.sqlite out --version {pointer['version']} --date {pointer['source_date']} --repository {repository}

`Scripts/off_index/offindex.py` decides which records are included and in which unit their values are stated; checked label
photos (`Data/units/*.tsv`) decide where the record alone does not.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("staged", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--repository", required=True)
    options = parser.parse_args()
    options.out.mkdir(parents=True, exist_ok=True)
    for old in options.out.glob("products-*.tsv"):
        old.unlink()
    db = sqlite3.connect(f"{options.staged.resolve().as_uri()}?mode=ro", uri=True)
    parts, lines = [], []

    def write():
        name, body = f"products-{len(parts) + 1:02}.tsv", ("\n".join(lines) + "\n").encode()
        (options.out / name).write_bytes(body)
        parts.append({"name": name, "rows": len(lines), "sha256": hashlib.sha256(body).hexdigest()})
        lines.clear()
    for line in rows(db):
        lines.append(line)
        if len(lines) == ROWS:
            write()
    if lines:
        write()
    pointer = {"format": 1, "version": options.version, "source_date": options.date, "products": sum(p["rows"] for p in parts), "parts": parts}
    if pointer["products"] < FEWEST:
        sys.exit(f"only {pointer['products']} products: something went wrong before this step")
    (options.out / "search-index.json").write_text(json.dumps(pointer, indent=1) + "\n")
    (options.out / "SOURCE.md").write_text(source_notes(pointer, options.repository), encoding="utf-8")
    # Keep the local review beside the export. Only the original data files belong in it.
    review = options.out.with_name(options.out.name + "-nutrition")
    subprocess.run([sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "catalog/nutrition_audit.py"),
                    "--server-only", str(options.out), "--out", str(review)], check=True, stdout=sys.stderr)
    print(json.dumps({"products": pointer["products"], "parts": len(parts), "bytes": sum((options.out / p["name"]).stat().st_size for p in parts)}))


if __name__ == "__main__":
    main()
