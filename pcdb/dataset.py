"""Read and validate the scraped files. Nothing here touches the database."""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .categories import CATEGORIES
from .database import PROJECT_DIR
from .fields import COMMON
from .options import build_options, derived_properties, fill_gpu_power
from .parsers import items, text, translate

DEFAULT_DATA_DIR = PROJECT_DIR / "data" / "xkom-scraped"
CHIP_SCORES_FILE = PROJECT_DIR / "data" / "benchmarks" / "blender_scores.json"
ESTIMATED_SCORES_FILE = PROJECT_DIR / "data" / "benchmarks" / "estimated_scores.json"
GAMING_SCORES_FILE = PROJECT_DIR / "data" / "benchmarks" / "gaming_scores.json"
ESTIMATED_GAMING_FILE = PROJECT_DIR / "data" / "benchmarks" / "estimated_gaming_scores.json"
PRODUCT_URL = re.compile(r"https://www\.x-kom\.pl/p/(\d+)-[^?#\s]*")


@dataclass
class Dataset:
    # label -> list of {"id", "properties", "links": {(relationship, target): [names]}}
    components: dict = field(default_factory=dict)
    # chip name -> properties of its Chip node
    chip_scores: dict = field(default_factory=dict)
    # label -> products allowed in a build, with their costs (see options.py)
    options: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def convert(record, category, warn):
    """Turn one scraped record into English, typed properties."""
    url = PRODUCT_URL.match(record["url"])
    properties = {}
    truncated = set()  # lists that the old scraper cut to their first entry
    # Both sections describe the same product. "info" keeps the original letter case,
    # so it is read last and wins. A specification is a list of values; files from
    # the old scraper have text there instead.
    for section in ("specifications", "info"):
        for raw_name, value in record[section].items():
            source_name = raw_name.rstrip(":").strip()
            values = [str(v).strip() for v in (value if isinstance(value, list) else [value])
                      if v is not None and str(v).strip()]
            if not values:
                continue
            joined = ", ".join(values)
            rule = category.fields.get(source_name) or COMMON.get(source_name)
            if rule:
                name, parse = rule
            else:
                name, parse = re.sub(r"\W+", "_", source_name).strip("_"), None
                warn(f"unknown field '{source_name}' (imported as '{name}')")
            if parse is items:
                old_format = section == "specifications" and not isinstance(value, list)
                (truncated.add if old_format and ", " not in joined else truncated.discard)(name)
            try:
                if parse is items:
                    properties.update(items(name, values if len(values) > 1 else joined))
                elif parse is text or parse is None:
                    properties[name] = ", ".join(map(translate, values)) if parse else joined
                else:
                    properties.update(parse(name, values[0]))
                    if len(values) > 1:  # a number with extra notes, keep those as well
                        properties[f"{name}_text"] = joined
            except ValueError:
                properties[f"{name}_text"] = joined
                warn(f"unexpected value in '{source_name}' (kept as text in '{name}_text')")
    if truncated:
        warn("some lists may have only their first entry (old scraper format, scrape again)")
    # split() also removes the non-breaking spaces that x-kom has in some names.
    properties.update(id=url[1], name=" ".join(record["title"].split()), url=url[0],
                      price_pln=float(record["price"]))
    rating = record.get("rating") or {}
    if rating.get("count"):
        properties.update(user_rating=float(rating["score"]), review_count=int(rating["count"]))
    return properties


def find_problem(record):
    if not isinstance(record, dict):
        return "record is not an object"
    if not isinstance(record.get("title"), str) or not record["title"].strip():
        return "missing title"
    price = record.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not price > 0:
        return f"invalid price: {price!r}"
    if not all(isinstance(record.get(name), dict) for name in ("info", "specifications")):
        return "missing info or specifications"
    url = PRODUCT_URL.match(str(record.get("url")))
    if not url:
        return f"url has no x-kom product id: {record.get('url')!r}"
    rating = record.get("rating") or {}
    if rating.get("count") and not 1 <= (rating.get("score") or 0) <= 5:
        return f"invalid rating: {rating!r}"
    code = record["specifications"].get("kod x-kom", url[1])
    if code not in (url[1], [url[1]]):
        return "product id in url differs from 'kod x-kom'"
    return None


def chip_names(dataset):
    return {name for components in dataset.components.values() for component in components
            for (_, target), names in component["links"].items() if target == "Chip"
            for name in names}


def _load_chip_scores(dataset, kind, measured_file, estimated_file):
    """Add <kind>_score to the chips and warn about those without one.

    A score from the source beats our estimate.
    """
    found = {}
    for path, estimated in ((estimated_file, True), (measured_file, False)):
        if not path.exists():
            continue
        try:
            for row in json.loads(path.read_text(encoding="utf-8")):
                score = float(row["score"])
                if not score > 0:
                    raise ValueError(f"score of {row['chip']} is not above 0")
                found[row["chip"]] = {
                    f"{kind}_score": score,
                    f"{kind}_score_estimated": estimated,
                    f"{kind}_estimate_reason": row["reason"] if estimated else None}
                if kind == "blender":
                    found[row["chip"]]["blender_benchmark_count"] = (
                        0 if estimated else int(row["benchmarks"]))
        except (ValueError, KeyError, TypeError) as error:
            dataset.errors.append(f"{path.name}: invalid file ({error!r})")
            return
    for chip, properties in found.items():
        dataset.chip_scores.setdefault(chip, {}).update(properties)
    chips = chip_names(dataset)
    missing = sorted(chips - found.keys())
    if missing:
        dataset.warnings.append(
            f"{measured_file.name}: no score for {len(missing)} of {len(chips)} chips: "
            + ", ".join(missing[:5]) + (", ..." if len(missing) > 5 else ""))


def load_dataset(data_dir=DEFAULT_DATA_DIR, chip_scores_file=CHIP_SCORES_FILE,
                 estimated_scores_file=ESTIMATED_SCORES_FILE,
                 gaming_scores_file=GAMING_SCORES_FILE,
                 estimated_gaming_file=ESTIMATED_GAMING_FILE):
    data_dir = Path(data_dir)
    dataset = Dataset()
    if not data_dir.is_dir():
        dataset.errors.append(f"{data_dir} is not a directory")
        return dataset

    known_files = {category.file for category in CATEGORIES}
    for path in sorted(data_dir.glob("*.json")):
        if path.name not in known_files:
            dataset.warnings.append(f"{path.name}: unknown file, not imported")

    owner = {}  # product id -> file it was first seen in
    for category in CATEGORIES:
        path = data_dir / category.file
        if not path.exists():
            dataset.warnings.append(f"{path.name}: missing, this category will not be changed")
            continue
        try:
            records = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            dataset.errors.append(f"{path.name}: invalid JSON ({error})")
            continue
        if not isinstance(records, list) or not records:
            dataset.errors.append(f"{path.name}: expected a non-empty list of records")
            continue
        _load_category(dataset, category, records, owner)
    if not dataset.components and not dataset.errors:
        dataset.errors.append(f"no known data files in {data_dir}")
    _load_chip_scores(dataset, "blender", Path(chip_scores_file), Path(estimated_scores_file))
    _load_chip_scores(dataset, "gaming", Path(gaming_scores_file), Path(estimated_gaming_file))
    fill_gpu_power(dataset.components.get("GPU", []))
    dataset.options = build_options(dataset.components, dataset.chip_scores)
    return dataset


def _load_category(dataset, category, records, owner):
    notes = Counter()
    components = {}
    duplicates = 0
    for position, record in enumerate(records, start=1):
        problem = find_problem(record)
        if problem:
            dataset.errors.append(f"{category.file}: record {position}: {problem}")
            continue
        record_notes = []
        properties = convert(record, category, record_notes.append)
        properties.update(derived_properties(category.label, properties))
        product_id = properties["id"]

        if owner.setdefault(product_id, category.file) != category.file:
            dataset.errors.append(
                f"{category.file}: product {product_id} is also in {owner[product_id]}")
            continue
        if product_id in components:
            if components[product_id]["properties"] == properties:
                duplicates += 1
            else:
                dataset.errors.append(
                    f"{category.file}: record {position}: product {product_id} "
                    f"('{properties['name']}') appears twice with different data")
            continue

        links = {}
        for link in category.links:
            names = link.find_names(properties)
            links[link.relationship, link.target] = names
            if not names:
                record_notes.append(f"no {link.target}, so no {link.relationship} connection")
        components[product_id] = {"id": product_id, "properties": properties, "links": links}
        notes.update(set(record_notes))

    dataset.components[category.label] = list(components.values())
    if duplicates:
        dataset.warnings.append(
            f"{category.file}: skipped {duplicates} duplicate records "
            f"({len(records)} records, {len(components)} unique products)")
    dataset.warnings += [f"{category.file}: {note} - {count}x" for note, count in notes.items()]
