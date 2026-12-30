"""Minimal read-only website: browse the database and find the best builds.

Run from the project folder: python -m web.app
"""

import re

from flask import Flask, abort, render_template, request

from pcdb.categories import CATEGORIES
from pcdb.database import connect
from pcdb.optimizer import (MAXIMIZE, NoBuild, Request, find_builds, has_gaming_scores,
                            make_parts)
from pcdb.options import DEFAULT_USE, STEP_OF_LABEL, STEPS, TIERS, USES
from pcdb.queries import find_compatible, get_chip, get_component, list_components, load_parts

PAGE_SIZE = 50

app = Flask(__name__)
driver = connect()
titles = {category.label: category.title for category in CATEGORIES}


@app.context_processor
def shared_values():
    return {"titles": titles}


@app.get("/")
def index():
    label = request.args.get("category") or None
    if label and label not in titles:
        abort(404)
    search = request.args.get("search", "").strip()
    page = max(request.args.get("page", 1, type=int), 1)
    components, total = list_components(driver, label, search, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    return render_template("index.html", components=components, total=total, label=label,
                           search=search, page=page, has_next=page * PAGE_SIZE < total)


@app.get("/component/<component_id>")
def component(component_id):
    found = get_component(driver, component_id)
    if not found:
        abort(404)
    label, properties = found
    return render_template("component.html", label=label, component=properties,
                           chip=get_chip(driver, component_id), step=STEP_OF_LABEL[label],
                           compatible=find_compatible(driver, component_id, label))


def read_build_form(parts, use):
    """Turn the form into a Request. Raises NoBuild with a message if a value is wrong."""
    def number(name, title, default=""):
        try:
            value = float(request.args.get(name, default).replace(",", "."))
        except ValueError:
            value = -1
        if not 0 <= value <= 1_000_000:
            raise NoBuild(f"{title} must be a number from 0 to 1,000,000.")
        return value

    owned = {}
    for step in STEPS:
        text = request.args.get(f"own_{step}", "").strip()
        if text:  # "AMD Ryzen 5 7600 [1234567]" or only the number
            found = re.search(r"(\d+)\]?$", text)
            if not found or found[1] not in parts or parts[found[1]].step != step:
                raise NoBuild(f"{step}: choose the product you have from the list ('{text}').")
            owned[step] = found[1]
    tiers = {step: request.args.get(f"tier_{step}", "") for step in STEPS}
    if any(tier and tier not in TIERS for tier in tiers.values()):
        abort(400)
    return Request(
        budget=number("budget", "Budget"), min_ram_gb=number("min_ram", "Memory", "16"),
        min_storage_gb=number("min_storage", "Storage", "500"), owned=owned,
        over_budget_percent=min(number("over", "Over budget", "5"), 50),
        tiers=tiers, use=use,
        max_prices={step: number(f"max_{step}", f"{step}: highest price") for step in STEPS
                    if request.args.get(f"max_{step}", "").strip()},
        manufacturers={step: request.args.get(f"brand_{step}", "") for step in STEPS},
        maximize=frozenset(step for step in MAXIMIZE if request.args.get(f"maximize_{step}")),
        gpu_chip_manufacturer=request.args.get("gpu_chip", ""))


@app.get("/build")
def build():
    use = request.args.get("use", DEFAULT_USE)
    if use not in USES:
        abort(400)
    rows = load_parts(driver)
    parts = make_parts(rows, use)
    choices = {step: [part for part in parts.values() if part.step == step] for step in STEPS}

    def manufacturers(relationship, step):
        return sorted({name for part in choices[step] if part.costs
                       for name in part.links.get(relationship, ())}, key=str.lower)

    builds, error = [], None
    if not any(part.costs for part in parts.values()):
        error = "The database has no build data yet. Run: python manage.py update"
    elif not has_gaming_scores(rows):
        error = "The database has no gaming scores yet. Run: python manage.py update"
    elif request.args.get("budget"):
        try:
            builds = find_builds(parts, read_build_form(parts, use))
        except NoBuild as problem:
            error = str(problem)
    # A link from a product page has only the id: show its name in the form.
    owned = {step: next((f"{part.name} [{part.id}]" for part in choices[step]
                         if part.id == request.args.get(f"own_{step}")),
                        request.args.get(f"own_{step}", "")) for step in STEPS}
    return render_template(
        "build.html", choices=choices, owned=owned, builds=builds, error=error,
        use=use, tiers=TIERS, can_maximize=MAXIMIZE,
        brands={step: manufacturers("MADE_BY", step) for step in STEPS},
        gpu_chips=manufacturers("HAS_CHIP_MADE_BY", "GPU"))


if __name__ == "__main__":
    # Restart by itself when the code changes, so the website never runs an old version.
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.run(host="127.0.0.1", port=5000, use_reloader=True)
