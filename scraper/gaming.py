#!/usr/bin/env python3
"""Download one gaming score (0-100) per CPU and GPU chip from BottleneckPC.

    python -m scraper.gaming

The dataset is published as one JSON file under CC BY 4.0: https://bottleneckpc.com/data
It may be used freely, but the source must be credited. The build page and README.md do that.
Only this file is used: the terms of the website do not allow scraping its other pages.
"""

import sys

import requests

from pcdb.dataset import GAMING_SCORES_FILE, chip_names, load_dataset

from .blender import simplify
from .http import Blocked, download
from .xkom import save_json

DATASET = "https://bottleneckpc.com/data.json"
LICENSE = "CC BY 4.0"

# Chips that x-kom and BottleneckPC name differently.
ALIASES = {
    "GeForce RTX 3050": "NVIDIA RTX 3050 6GB",  # x-kom has both, mostly the slower 6 GB one
    "GeForce RTX 3060": "NVIDIA RTX 3060 12GB",
    "Intel Pentium G7400": "Intel Pentium Gold G7400",
}


def key(name):
    """'GeForce RTX 5070' and 'NVIDIA RTX 5070' -> 'rtx 5070'"""
    return " ".join(word for word in simplify(name).split() if word not in ("geforce", "radeon"))


def match_scores(chips, rows):
    """Return (list of scores, list of chips without a score)."""
    known = {key(row["name"]): row for row in rows}
    scores, missing = [], []
    for chip in sorted(chips):
        found = known.get(key(ALIASES.get(chip, chip)))
        if found:
            scores.append({"chip": chip, "device": found["name"], "score": found["gaming_score"]})
        else:
            missing.append(chip)
    return scores, missing


def main():
    dataset = load_dataset()
    if dataset.errors:
        sys.exit("The dataset has errors, run: python manage.py check")
    chips = chip_names(dataset)
    try:
        answer = download(DATASET).json()
    except (Blocked, requests.RequestException) as error:
        sys.exit(f"Stopped: {error}")
    if LICENSE not in answer.get("license", ""):
        sys.exit(f"Stopped: the license is no longer {LICENSE}. Read https://bottleneckpc.com/data")
    scores, missing = match_scores(chips, answer["cpus"] + answer["gpus"])
    if len(scores) < len(chips) / 2:
        sys.exit("Stopped: less than half of the chips were found, the file probably changed.")
    save_json(GAMING_SCORES_FILE, scores)
    print(f"Saved scores of {len(scores)} chips to {GAMING_SCORES_FILE}")
    if missing:
        print("No score for:", ", ".join(missing))
    print("Next: python manage.py update")


if __name__ == "__main__":
    main()
