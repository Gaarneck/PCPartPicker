"""What the build picker needs from the data. Runs during import, without the database.

1. derived_properties: values that x-kom gives only as text, such as the number of M.2 slots.
2. build_options: which products may be used in a build, and the costs stored on the
   relationship (:BuildStep)-[:OPTION {price_pln, performance_cost, rating_cost, level}]->(product).

A shortest path looks for the smallest sum, so the costs are "distance from the best":
0 is the best product of the step and 1 the worst. The level is the opposite: 0 is the most basic
product of the step and 1 the most advanced. Its thirds are the tiers budget, midrange, high-end.

Processors and graphics cards have two scores, so they have costs for every use of the computer:
performance_cost and level are for "both", and e.g. performance_cost_gaming is for gaming.
"""

import math
import re
from bisect import bisect_left, bisect_right

# The path visits the steps in this order and takes one product from each.
STEPS = {
    "CPU": ("CPU",),
    "GPU": ("GPU",),
    "Motherboard": ("Motherboard",),
    "RAM": ("RAM",),
    "Storage": ("SSD", "HDD"),
    "PSU": ("PSU",),
    "Cooler": ("AirCooler", "WaterCooler"),
    "Case": ("Case",),
}
STEP_OF_LABEL = {label: step for step, labels in STEPS.items() for label in labels}

# A product without these values cannot be checked, so it is never suggested.
REQUIRED = {
    "CPU": ("socket", "tdp_w"),
    "GPU": ("length_mm", "min_psu_w", "memory_gb"),
    "Motherboard": ("memory_slots", "max_memory_gb", "m2_slot_count", "sata_port_count"),
    "RAM": ("capacity_gb", "module_count"),
    "SSD": ("capacity_gb", "connector", "read_speed_mbps"),
    "HDD": ("capacity_gb", "connector"),
    "PSU": ("power_w", "efficiency_rating"),
    "Case": ("max_gpu_length_mm", "max_cooler_height_mm", "fits_2_5_drive", "fits_3_5_drive"),
    "AirCooler": ("height_mm", "cooling_capacity_w"),
    "WaterCooler": ("radiator_mm", "cooling_capacity_w"),
}

MIN_GPU_MEMORY_GB = 4  # leaves out office cards, such as the GT 710
WORKSTATION_SOCKETS = ("Socket sTR5", "Socket sWRX8")  # need server memory and special coolers
DESKTOP_MEMORY = ("DDR4", "DDR5")
# Fits the AM4 socket, but AMD does not support it on the B550 and A520 boards sold today.
UNSUPPORTED_CHIPS = ("AMD Ryzen 3 3200G",)

# A rating counts as if the product also had this many reviews that are average for its
# manufacturer, so that one 5-star review does not beat 1,000 reviews with an average of 4.9.
AVERAGE_REVIEWS = 20
# What the computer is for -> scores of the chip that count. Their weights are equal.
USES = {"both": ("gaming_score", "blender_score"), "gaming": ("gaming_score",),
        "work": ("blender_score",)}
DEFAULT_USE = "both"
TIERS = ("budget", "midrange", "high-end")
BRAND_SHARE = 0.3  # how much the manufacturer's rating counts in the level, the rest is price
HDD_SPEED_MBPS = 200  # x-kom does not give the speed of hard drives


def _count(entries, pattern):
    """['m.2 pcie - 2 szt.', 'm.2 - 1 szt.'] -> 3, or None if nothing matches."""
    numbers = [re.search(r"- (\d+) szt", entry) for entry in entries if re.match(pattern, entry)]
    return sum(int(number[1]) for number in numbers if number) or None


def _estimated_capacity(label, properties):
    """Careful guess of the heat (W) a cooler can handle, for the many that do not state it."""
    size = properties.get("height_mm" if label == "AirCooler" else "radiator_mm")
    if size is None:
        return None
    limits = {"AirCooler": ((140, 180), (100, 130), (60, 95), (25, 65)),
              "WaterCooler": ((420, 400), (360, 350), (280, 280), (240, 250), (120, 150))}
    return next((watts for smallest, watts in limits[label] if size >= smallest), None)


def derived_properties(label, properties):
    result = {}
    if label == "Motherboard":
        ports = properties.get("internal_ports", [])
        result["m2_slot_count"] = _count(ports, r"m\.2(?! \(wi-fi)")
        result["sata_port_count"] = _count(ports, "sata")
    elif label == "SSD":
        # M.2 SATA drives work only in some M.2 slots, so they get no connector.
        if "NVMe" in properties.get("interface", ""):
            result["connector"] = "M.2"
        elif properties.get("form_factor", "").startswith("2.5"):
            result["connector"] = "SATA"
    elif label == "HDD":
        result["connector"] = "SATA"
    elif label == "Case":
        bays = " ".join(properties.get("internal_drive_bays", []))
        if bays:
            result["fits_2_5_drive"] = '2,5"' in bays
            result["fits_3_5_drive"] = bool(re.search(r'x 3,5"', bays))
        mounts = [re.match(r"\d+ x ([\d/]+) mm", mount)
                  for mount in properties.get("radiator_mounts", []) if "chlodnica" in mount]
        sizes = {int(size) for mount in mounts if mount for size in mount[1].split("/")}
        if sizes:
            result["radiator_sizes_mm"] = sorted(sizes)
    elif label in ("AirCooler", "WaterCooler"):
        if label == "WaterCooler":
            fans = re.match(r"(\d)x (120|140) mm", properties.get("fans", ""))
            if fans:
                result["radiator_mm"] = int(fans[1]) * int(fans[2])
        if properties.get("cooling_type") != "passive":
            stated = properties.get("tdp_w")
            result["cooling_capacity_w"] = stated or _estimated_capacity(
                label, {**properties, **result})
            result["cooling_capacity_estimated"] = not stated
    return {name: value for name, value in result.items() if value is not None}


def fill_gpu_power(cards):
    """Add min_psu_w and max_power_w. If a card does not state them, use the highest value of
    other cards with the same chip, so that a too weak power supply is never suggested."""
    by_chip = {}
    for card in cards:
        by_chip.setdefault(tuple(card["links"]["HAS_CHIP", "Chip"]), []).append(card["properties"])
    for chip, group in by_chip.items():
        for target, source in (("min_psu_w", "recommended_psu_w"), ("max_power_w", "power_draw_w")):
            known = [p[source] for p in group if source in p] if chip else []
            for properties in group:
                value = properties.get(source) or max(known, default=None)
                if value:
                    properties[target] = value


def performance(label, component):
    """Bigger is better. None means that the step has no measure of performance here."""
    properties = component["properties"]
    if label == "RAM":
        speed = properties.get("transfer_rate_mts") or properties.get("speed_mhz") or 2400
        # Up to 64 GB and 6000 MT/s, more rarely helps. Capacity matters more than speed.
        return min(properties["capacity_gb"], 64) * min(speed, 6000) ** 0.5
    if label == "SSD":
        return min(properties["read_speed_mbps"], 7000)
    return HDD_SPEED_MBPS if label == "HDD" else None


def is_option(label, component):
    properties = component["properties"]
    if any(properties.get(name) is None for name in REQUIRED[label]):
        return False
    if any(not names for names in component["links"].values()):
        return False
    if label == "CPU":
        return (properties["socket"] not in WORKSTATION_SOCKETS
                and component["links"]["HAS_CHIP", "Chip"][0] not in UNSUPPORTED_CHIPS)
    if label == "GPU":
        # "water" is a bare water block for a custom loop, "passive" needs a server case.
        return (properties["memory_gb"] >= MIN_GPU_MEMORY_GB
                and properties.get("cooling_type") not in ("water", "passive"))
    if label == "Motherboard":
        return properties["socket"] not in WORKSTATION_SOCKETS
    if label == "RAM":
        return component["links"]["HAS_MEMORY_TYPE", "MemoryType"][0] in DESKTOP_MEMORY
    return True


def _distance_from_best(values, scale=lambda value: value):
    """[best ... worst] -> [0 ... 1]. None stays None."""
    known = [scale(value) for value in values if value is not None]
    if not known:
        return [None] * len(values)
    best, spread = max(known), (max(known) - min(known)) or 1
    return [None if value is None else round((best - scale(value)) / spread, 6)
            for value in values]


def _ranks(values):
    """Position among the others: 0 is the lowest value, 0.5 the middle one, 1 the highest."""
    ordered = sorted(values)
    last = max(len(ordered) - 1, 1)
    return [(bisect_left(ordered, value) + bisect_right(ordered, value) - 1) / 2 / last
            for value in values]


def _average_rating(products, prior, weight):
    """Average of all reviews, pulled towards `prior` as if there were `weight` more reviews."""
    count = sum(p.get("review_count", 0) for p in products)
    total = sum(p.get("user_rating", 0) * p.get("review_count", 0) for p in products)
    return (total + prior * weight) / (count + weight)


def _levels(step, chosen, speeds, brand_ratings):
    """0 = the most basic product of the step, 0.5 = the middle of the market, 1 = the best."""
    properties = [component["properties"] for _, component in chosen]
    if step == "RAM":
        return _ranks(speeds)
    if step == "Storage":  # both size and speed make a better drive
        return _ranks([p["capacity_gb"] * speed for p, speed in zip(properties, speeds)])
    # There is no measure of quality for the rest. The best available signs are the price, and what
    # customers think of the manufacturer. For power supplies it is the price of one watt, because
    # a big one is not a better one.
    prices = _ranks([p["price_pln"] / (p["power_w"] if step == "PSU" else 1) for p in properties])
    brands = _ranks(brand_ratings)
    return _ranks([(1 - BRAND_SHARE) * price + BRAND_SHARE * brand
                   for price, brand in zip(prices, brands)])


def _chip_ranks(costs):
    """Levels of processors or graphics cards. Many cards with one chip count once."""
    known = sorted({cost for cost in costs if cost is not None}, reverse=True)
    rank = dict(zip(known, _ranks([-cost for cost in known])))
    return [round(rank.get(cost, 0.0), 4) for cost in costs]


def _chip_costs(chosen, chip_scores):
    """[{performance_cost, level, performance_cost_gaming, level_gaming, ...}] for CPU or GPU."""
    chips = [component["links"]["HAS_CHIP", "Chip"][0] for _, component in chosen]
    distances = {
        # Logarithm: from 100 to 200 points is worth as much as from 200 to 400.
        "blender_score": _distance_from_best(
            [chip_scores.get(chip, {}).get("blender_score") for chip in chips], math.log),
        # Already a scale from 0 to 100 on which the steps are similar.
        "gaming_score": _distance_from_best(
            [chip_scores.get(chip, {}).get("gaming_score") for chip in chips])}
    result = [{} for _ in chosen]
    for use, names in USES.items():
        suffix = "" if use == DEFAULT_USE else f"_{use}"
        costs = [None if None in values else round(sum(values) / len(values), 6)
                 for values in zip(*(distances[name] for name in names))]
        for row, cost, level in zip(result, costs, _chip_ranks(costs)):
            row[f"performance_cost{suffix}"] = cost
            row[f"level{suffix}"] = level
    return result


def tier(level):
    return TIERS[min(int(level * len(TIERS)), len(TIERS) - 1)]


def build_options(components, chip_scores):
    """Return {label: [{id, price_pln, performance_cost, rating_cost, level, ...}]}."""
    result = {}
    for step, labels in STEPS.items():
        chosen = [(label, component) for label in labels if label in components
                  for component in components[label] if is_option(label, component)]
        for label in labels:
            if label in components:
                result[label] = []
        if not chosen:
            continue
        average = _average_rating([c["properties"] for _, c in chosen], 0, 1e-9)
        by_brand = {}
        for _, component in chosen:
            brand = component["links"]["MADE_BY", "Manufacturer"][0]
            by_brand.setdefault(brand, []).append(component["properties"])
        brand_rating = {brand: _average_rating(products, average, AVERAGE_REVIEWS)
                        for brand, products in by_brand.items()}
        brands = [brand_rating[c["links"]["MADE_BY", "Manufacturer"][0]] for _, c in chosen]
        ratings = [_average_rating([component["properties"]], brand, AVERAGE_REVIEWS)
                   for (_, component), brand in zip(chosen, brands)]
        if step in ("CPU", "GPU"):
            speed_and_level = _chip_costs(chosen, chip_scores)
        else:
            speeds = [performance(label, component) for label, component in chosen]
            speed_and_level = [
                {"performance_cost": cost, "level": round(level, 4)} for cost, level in zip(
                    _distance_from_best(speeds, math.log), _levels(step, chosen, speeds, brands))]
        for (label, component), rating, costs in zip(chosen, _distance_from_best(ratings),
                                                     speed_and_level):
            result[label].append({"id": component["id"],
                                  "price_pln": component["properties"]["price_pln"],
                                  "rating_cost": rating, **costs})
    return result
