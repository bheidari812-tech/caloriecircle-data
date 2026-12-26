#!/usr/bin/env python3
"""Does the search server answer, are its index and the package of the phones up to date, does anything need attention? Ends with 1 if so.

Usage:  SEARCH_URL=https://<project>.supabase.co SEARCH_KEY=<the app's public key> python3 -I Scripts/search_index/watch.py <search-index.json>

Runs every day (Server/search-index/github/search-watch.yml). Says what is wrong in words, never how much the search is used.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


PACKAGE = "dach-manifest.json"


def load(name, request):
    """The JSON there, or the error: after three attempts, unless there is nothing."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                return json.load(answer), None
        except Exception as error:      # no connection, 4xx, 5xx, or not JSON
            problem = f"{name}: {type(error).__name__} {getattr(error, 'code', '')}".strip()
            if problem.endswith(" 404"):
                break
            time.sleep(20 * attempt + 5)
    return None, problem


def call(name, **arguments):
    """The answer of one of the three functions."""
    return load(name, urllib.request.Request(f"{os.environ['SEARCH_URL']}/rest/v1/rpc/{name}", json.dumps(arguments).encode(),
                                             {"apikey": os.environ["SEARCH_KEY"], "Content-Type": "application/json", "User-Agent": "search-watch"}))


def package_problem():
    """The package of the phones is built every month on a Mac (phone_job.py). Before the first one there is nothing to miss."""
    repository = os.environ["GITHUB_REPOSITORY"]
    manifest, problem = load("package", f"https://github.com/{repository}/releases/latest/download/{PACKAGE}")
    if problem and problem.endswith(" 404"):
        releases, problem = load("releases", urllib.request.Request(f"https://api.github.com/repos/{repository}/releases?per_page=100",
                                                                    headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"}))
        if any(asset["name"] == PACKAGE for release in releases or () for asset in release["assets"]):
            return f"the newest release has no {PACKAGE}, where the phones look for their package: publish it once more with both files"
    if problem or not manifest:
        return problem
    exported = datetime.fromisoformat(manifest["source_date"])
    if datetime.now(timezone.utc) - exported > timedelta(days=45):
        return f"the package of the phones is of {exported:%Y-%m-%d}: the monthly job did not publish a newer one (phone_job.py status)"


def main():
    pointer = json.loads(Path(sys.argv[1]).read_text())
    problems = []
    status, problem = call("search_status")
    if problem:
        problems.append(problem)
    else:
        problems += status["problems"]
        # The database loads a new index in the night after it was published.
        published = datetime.strptime(str(pointer["version"])[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        if status["version"] < pointer["version"] and datetime.now(timezone.utc) - published > timedelta(days=4):
            problems.append(f"index {pointer['version']} is out, the server still has {status['version']}")
    for words in ("haferflocken", "coca cola zer"):
        answer, problem = call("search_foods", query=words)
        if problem or len(answer["products"]) < 10:
            problems.append(problem or f"too little for \"{words}\"")
    answer, problem = call("food", barcode=3017620422003)
    if problem or not answer["product"]:
        problems.append(problem or "a well-known barcode is missing")
    problems += filter(None, [package_problem()])
    print("\n".join(problems) or "The search answers and nothing needs attention.")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
