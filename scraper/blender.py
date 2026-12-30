#!/usr/bin/env python3
"""Download one performance score per CPU and GPU chip from Blender Open Data.

    python -m scraper.blender

https://opendata.blender.org publishes community benchmark results as open data.
The score is the median number of samples rendered per minute, more is better.
It measures 3D rendering, NOT gaming. For gaming see scraper/gaming.py.
"""

import re
import sys

import requests

from pcdb.dataset import CHIP_SCORES_FILE, chip_names, load_dataset

from .http import Blocked, download
from .xkom import save_json

QUERY = "https://opendata.blender.org/benchmarks/query/"

# Chips that x-kom and Blender name differently.
ALIASES = {
    "Quadro RTX A2000": "NVIDIA RTX A2000",
    "RTX PRO 4500": "NVIDIA RTX PRO 4500 Blackwell",
    "RTX PRO 6000": "NVIDIA RTX PRO 6000 Blackwell Workstation Edition",
}


def simplify(name):
    """'AMD Ryzen 7 9800X3D 8-Core Processor' and 'Ryzen 7 9800X3D' -> 'ryzen 7 9800x3d'

    Names must then be equal, so a laptop or Ti version is never taken by mistake.
    """
    name = re.sub(r"\((tm|r)\)|[™®]", " ", name.lower())
    name = re.sub(r"\b\d+th gen\b|\s@.*|\b\d+-cores?\b|\b(processor|cpu|amd|intel|nvidia)\b", " ", name)
    name = re.sub(r"\bwith radeon.*|\bgraphics\s*$", " ", name)
    return " ".join(name.replace("-", " ").split())


def match_scores(chips, rows):
    """Return (list of scores, list of chips without a score)."""
    best = {}
    for device, score, benchmarks in rows:
        key = simplify(device)
        # The same chip can be reported under two spellings: keep the one with more results.
        if key not in best or benchmarks > best[key]["benchmarks"]:
            best[key] = {"device": device.strip(), "score": round(score, 1),
                         "benchmarks": benchmarks}
    scores, missing = [], []
    for chip in sorted(chips):
        found = best.get(simplify(ALIASES.get(chip, chip)))
        if found:
            scores.append({"chip": chip, **found})
        else:
            missing.append(chip)
    return scores, missing


def main():
    dataset = load_dataset()
    if dataset.errors:
        sys.exit("The dataset has errors, run: python manage.py check")
    chips = chip_names(dataset)
    try:
        answer = download(QUERY, {"group_by": "device_name", "response_type": "datatables"}).json()
    except (Blocked, requests.RequestException) as error:
        sys.exit(f"Stopped: {error}")
    scores, missing = match_scores(chips, answer["rows"])
    if len(scores) < len(chips) / 2:
        sys.exit("Stopped: less than half of the chips were found, the page probably changed.")
    save_json(CHIP_SCORES_FILE, scores)
    print(f"Saved scores of {len(scores)} chips to {CHIP_SCORES_FILE}")
    if missing:
        print("No score for:", ", ".join(missing))
    print("Next: python manage.py update")


if __name__ == "__main__":
    main()
