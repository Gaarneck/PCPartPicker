#!/usr/bin/env python3
"""Download products, specifications and customer ratings from x-kom.pl.

    python -m scraper.xkom                  all categories
    python -m scraper.xkom cpu gpu          only these categories
    python -m scraper.xkom --quick          only refresh prices and ratings

x-kom pages contain their data as JSON (window.__INITIAL_STATE__), so this does
not depend on the look of the page.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import requests
from unidecode import unidecode

from .http import PAUSE_SECONDS, Blocked, download

PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_DIR / "data" / "xkom-scraped"
CACHE_DIR = Path(__file__).resolve().parent / "cache"
SITE = "https://www.x-kom.pl"

# name -> category page. The output file is <name>_result.json.
CATEGORIES = {
    "cpu": "11-procesory",
    "mobo": "14-plyty-glowne",
    "gpu": "345-karty-graficzne",
    "ram": "28-pamieci-ram",
    "ssd": "1779-dyski-ssd",
    "hdd": "1580-dyski-hdd",
    "psu": "158-zasilacze-do-komputera",
    "case": "389-obudowy-do-komputera",
    "air_cooler": "105-chlodzenia-procesorow",
    "water_cooler": "2650-chlodzenia-wodne",
}


class PageChanged(Exception):
    """x-kom changed its pages and this file has to be updated."""


def read_state(html):
    match = re.search(r"window\.__INITIAL_STATE__\['app'\]\s*=\s*", html)
    if not match:
        raise PageChanged("window.__INITIAL_STATE__ not found")
    return json.JSONDecoder().raw_decode(html, match.end())[0]


def field_name(text):
    return unidecode(text).strip().lower()


def read_listing(state):
    """Return (available products on this page, number of pages, products in the category)."""
    try:
        listing = state["listing"]
        ids = [item["id"] for item in state["productsLists"]["listingContainer"]]
        # state["products"] also holds recommended products from other categories.
        products = [state["products"][product_id] for product_id in ids]
        pages = listing["paginationState"]["totalPages"]
        return ([product for product in products if product["availabilityStatus"] == "Available"],
                pages, int(listing["totalProductsCount"]), len(ids))
    except (KeyError, TypeError) as error:
        raise PageChanged(f"unexpected listing data: {error!r}") from error


def basic_record(product):
    """Everything the listing page knows about a product."""
    count = product.get("ratingCount") or 0
    return {
        "price": float(product["price"]),
        "url": SITE + product["webUrl"].split("?")[0],
        "title": " ".join(product["fullName"].split()),
        "rating": {"score": product["ratingFivePoints"] if count else None, "count": count},
        "info": {
            field_name(feature["shortName"]): ", ".join(
                value["shortName"] for value in feature["valueGroups"])
            for feature in product.get("featureSummaryStructured") or []
        },
    }


def read_specifications(state, product_id):
    """Every value of a field is kept, as a list."""
    try:
        product = state["products"][product_id]
        specifications = {
            field_name(feature["key"]): [
                unidecode(value["name"]).strip().lower() for value in feature["values"]]
            for feature in product["features"]
        }
    except (KeyError, TypeError) as error:
        raise PageChanged(f"unexpected data of product {product_id}: {error!r}") from error
    if product.get("producerCode"):
        specifications.setdefault("kod producenta", [product["producerCode"].lower()])
    specifications["kod x-kom"] = [product_id]
    return specifications


def load_specifications(product_id, url, refresh):
    """Read from the cache or download. The cache lets an interrupted run continue."""
    cached = CACHE_DIR / f"{product_id}.json"
    if cached.exists() and not refresh:
        return json.loads(cached.read_text(encoding="utf-8"))
    specifications = read_specifications(read_state(download(url).text), product_id)
    save_json(cached, specifications)
    return specifications


def save_json(path, data):
    """Replace the file only once the new content is complete."""
    path.parent.mkdir(parents=True, exist_ok=True)
    unfinished = path.with_suffix(".tmp")
    unfinished.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    unfinished.replace(path)


def list_products(category):
    """id -> listing data of every available product in the category."""
    products = {}
    seen = 0
    page = pages = 1
    while page <= pages:
        # The default 30 products per page. With 90, x-kom sometimes cuts the last page short.
        response = download(f"{SITE}/g-5/c/{CATEGORIES[category]}.html",
                            {"page": page, "sort_by": "price_asc"})
        found, pages, total, listed = read_listing(read_state(response.text))
        products.update((product["id"], product) for product in found)
        seen += listed
        print(f"  page {page}/{pages}: {len(products)} available products")
        page += 1
    if seen < 0.95 * total:
        raise PageChanged(f"x-kom reports {total} products, but the pages list only {seen}")
    if not products:
        raise PageChanged("no available products found")
    return products


def scrape(category, output_dir, quick, refresh):
    print(f"{category}:")
    path = output_dir / f"{category}_result.json"
    old = {}
    if quick:
        if not path.exists():
            raise SystemExit(f"--quick needs an existing {path}. Run without --quick first.")
        for record in json.loads(path.read_text(encoding="utf-8-sig")):
            old[re.search(r"/p/(\d+)-", record["url"])[1]] = record

    products = list_products(category)
    records = []
    new = 0
    for number, (product_id, product) in enumerate(products.items(), start=1):
        record = basic_record(product)
        if quick:
            if product_id not in old:
                new += 1
                continue
            record["info"] = old[product_id]["info"]
            record["specifications"] = old[product_id]["specifications"]
        else:
            record["specifications"] = load_specifications(product_id, record["url"], refresh)
            if number % 25 == 0 or number == len(products):
                print(f"  specifications {number}/{len(products)}")
        records.append(record)
    if not records:
        raise SystemExit("None of the saved products is still available. Run without --quick.")
    save_json(path, records)
    print(f"  saved {len(records)} products to {path}")
    if new:
        print(f"  {new} new products skipped, run without --quick to add them")


def main():
    parser = argparse.ArgumentParser(description="Download product data from x-kom.pl")
    parser.add_argument("categories", nargs="*", metavar="category",
                        help=f"default: all ({', '.join(CATEGORIES)})")
    parser.add_argument("--quick", action="store_true",
                        help="only refresh prices and ratings of the products already saved")
    parser.add_argument("--refresh", action="store_true",
                        help="download all specifications again, ignoring the cache")
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR, help="output folder")
    args = parser.parse_args()
    if unknown := set(args.categories) - CATEGORIES.keys():
        parser.error(f"unknown category: {', '.join(sorted(unknown))}. "
                     f"Choose from: {', '.join(CATEGORIES)}")
    if args.quick and args.refresh:
        parser.error("--quick and --refresh cannot be used together")

    print(f"One request every {PAUSE_SECONDS:g} s. Ctrl+C stops, the next run continues.\n")
    try:
        for category in args.categories or CATEGORIES:
            scrape(category, args.output, args.quick, args.refresh)
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run the same command again to continue.")
    except Blocked as error:
        sys.exit(f"\nStopped: {error}\nWait a few hours, then run the same command to continue.")
    except PageChanged as error:
        sys.exit(f"\nStopped: x-kom changed its pages, scraper/xkom.py needs an update.\n{error}")
    except requests.RequestException as error:
        sys.exit(f"\nStopped: {error}")
    print("\nDone. Next: python manage.py update")


if __name__ == "__main__":
    main()
