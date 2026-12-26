#!/usr/bin/env python3
"""Step 1: reduce the whole official Open Food Facts export once, with several processes.

Usage:  python3 -I Scripts/search_index/extract_world.py <openfoodfacts-products.jsonl.gz | -> <out-dir> [<workers>] [<max GB unpacked>]

With "-" the export comes from standard input, so nothing has to store its 14 GB (89 GB unpacked):
  curl -sSf https://static.openfoodfacts.org/data/openfoodfacts-products.jsonl.gz | python3 -I …/extract_world.py - <out-dir>

The fields of Scripts/off_index/extract.py (`reduce`) for every country, plus the names in the other Swiss languages and
where in Germany, Austria and Switzerland a product is scanned. Writes <out-dir>/world-<n>.jsonl.gz and
<out-dir>/world-stats.json. No quality filter here (stage.py), standard library only.
"""
import gzip
import json
import os
import re
import struct
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "off_index"))
import extract  # noqa: E402

BLOCK = 1 << 24
MOST_UNREADABLE = 0.001     # of all records; above it the export has changed and somebody has to look
MORE_NAMES = ("product_name_fr", "product_name_it", "product_name_en")
SCANNED = re.compile(r"^top-(\d+|country)-(de|at|ch)-scans-(\d{4})$")


def scanned_in(tags):
    """{"de": [2026, 5000]}: the latest year with scans there and the best rank step ("among the 5,000 most scanned")."""
    found = {}
    for tag in tags or ():
        match = SCANNED.match(tag)
        if not match:
            continue
        step, country, year = match[1], match[2], int(match[3])
        entry = found.get(country)
        if entry is None or year > entry[0]:
            entry = found[country] = [year, 0]
        if year == entry[0] and step != "country" and (not entry[1] or int(step) < entry[1]):
            entry[1] = int(step)
    return found


def reduce(product):
    out = extract.reduce(product)
    out.update({k: product[k] for k in MORE_NAMES if product.get(k)})
    scanned = scanned_in(product.get("popularity_tags"))
    if scanned:
        out["scanned"] = scanned
    return out


def worker(target):
    stats, source = Counter(), sys.stdin.buffer
    with gzip.open(target, "wb", compresslevel=3) as out:
        while header := source.read(8):
            for line in source.read(struct.unpack("<Q", header)[0]).split(b"\n"):
                if not line:
                    continue
                stats["lines"] += 1
                stats["unpacked_bytes"] += len(line) + 1
                try:
                    reduced = json.dumps(reduce(json.loads(line)), ensure_ascii=False, separators=(",", ":")).encode()
                except Exception:       # no JSON, another shape, half a character: one record, not the index of the week
                    stats["unreadable"] += 1
                    continue
                out.write(reduced + b"\n")
    print(json.dumps(stats))


def main():
    if sys.argv[1] == "--worker":
        return worker(sys.argv[2])
    source, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    count = int(sys.argv[3]) if len(sys.argv) > 3 else min(8, os.cpu_count() or 4)
    ceiling = float(sys.argv[4]) * 1e9 if len(sys.argv) > 4 else None
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    workers = [subprocess.Popen([sys.executable, "-I", __file__, "--worker", str(out_dir / f"world-{n}.jsonl.gz")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE) for n in range(count)]
    streamed = str(source) == "-"
    unzip = subprocess.Popen(["gzip", "-dc"] + ([] if streamed else [str(source)]), stdin=sys.stdin.buffer if streamed else None,
                             stdout=subprocess.PIPE, bufsize=0)
    turn, total = 0, 0

    def hand_over(block):
        nonlocal turn, total
        # A worker takes the whole block into memory before it starts, so the next worker is served at once.
        pipe = workers[turn % count].stdin
        pipe.write(struct.pack("<Q", len(block)))
        pipe.write(block)
        pipe.flush()
        turn, total = turn + 1, total + len(block)
    pieces, size, complete = [], 0, True
    while piece := unzip.stdout.read(1 << 20):
        pieces.append(piece)
        size += len(piece)
        if size >= BLOCK:
            block = b"".join(pieces)
            cut = block.rfind(b"\n") + 1
            pieces, size = [block[cut:]], len(block) - cut
            if cut:
                hand_over(block[:cut])
            if ceiling and total >= ceiling:
                complete = False
                break
    if complete:
        rest = b"".join(pieces)
        if rest:
            hand_over(rest)
        if unzip.wait() != 0:
            sys.exit("gzip failed: the export is incomplete or damaged")
    else:
        unzip.kill()
    stats = Counter()
    for process in workers:
        process.stdin.close()
        stats.update(json.loads(process.stdout.read()))
        if process.wait() != 0:
            sys.exit("a worker failed")
    if stats["unreadable"] > MOST_UNREADABLE * stats["lines"]:
        sys.exit(f"{stats['unreadable']} of {stats['lines']} records cannot be read: the export has changed")
    stats = dict(stats, complete=complete, workers=count, seconds=round(time.monotonic() - started, 1),
                 extract_bytes=sum((out_dir / f"world-{n}.jsonl.gz").stat().st_size for n in range(count)))
    (out_dir / "world-stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
