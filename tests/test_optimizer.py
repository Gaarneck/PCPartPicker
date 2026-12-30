"""Tests of the build picker. They use the real scraped data, but no database."""

import functools
import random

import pytest

from pcdb.dataset import load_dataset
from pcdb.optimizer import (BALANCED, INCLUDED_COOLER, MAXIMIZE, TRADE_OFFS,
                            NoBuild, Request, Search, _identity, _length, _shortest_path, check,
                            find_builds, has_gaming_scores, make_parts, target_level)
from pcdb.options import STEPS, TIERS, USES, _ranks, derived_properties, tier


@pytest.fixture(scope="module")
def rows():
    dataset = load_dataset()
    rows = []
    for label, components in dataset.components.items():
        costs = {option["id"]: option for option in dataset.options[label]}
        for component in components:
            links = [[relationship, name] for (relationship, _), names in component["links"].items()
                     for name in names]
            chips = [name for relationship, name in links if relationship == "HAS_CHIP"]
            scores = dataset.chip_scores.get(chips[0]) if chips else None
            rows.append({"label": label, "properties": component["properties"], "links": links,
                         "costs": costs.get(component["id"]), "scores": scores})
    return rows


@pytest.fixture(scope="module")
def parts(rows):
    return make_parts(rows)


@pytest.fixture(scope="module")
def builds_for(parts):
    """The builds of a budget. Calculated once and shared by the tests."""
    return functools.cache(lambda budget, *maximize: find_builds(
        parts, Request(budget, maximize=frozenset(maximize))))


def find(parts, text):
    return next(part for part in parts.values() if text in part.name)


def by_step(build):
    return {part.step: part for part in build["parts"]}


@pytest.mark.parametrize("maximize", [(), ("GPU",), ("CPU",), ("RAM", "Storage"), tuple(MAXIMIZE)])
@pytest.mark.parametrize("budget", [2950, 4400, 8000, 15000, 60000])
def test_builds_are_complete_compatible_and_within_budget(builds_for, budget, maximize):
    builds = builds_for(budget, *maximize)
    assert (3 if budget > 3000 else 1) <= len(builds) <= 5
    assert builds[0]["title"] == "Best match"
    assert len({build["title"] for build in builds[:3]}) == min(len(builds), 3) or budget < 5000
    for build in builds:
        assert [part.step for part in build["parts"]] == list(STEPS)
        assert build["price"] <= budget * 1.05
        assert build["over_budget"] == pytest.approx(max(build["price"] - budget, 0))
        assert all(result is True for _, _, result in check(by_step(build)))
        assert by_step(build)["RAM"].get("capacity_gb") >= 16


@pytest.mark.parametrize("seed", range(40))
def test_search_finds_the_same_best_build_as_trying_everything(rows, seed):
    """Few random products per step, so that every combination can be tried."""
    pick = random.Random(seed)
    use = pick.choice(list(USES))
    parts = make_parts(rows, use)
    sample = {}
    for step in STEPS:
        options = [part for part in parts.values() if part.step == step and part.costs
                   and (step not in ("CPU", "GPU") or part.costs["performance_cost"] is not None)
                   and (step != "RAM" or part.get("capacity_gb") >= 16)
                   and (step != "Storage" or part.get("capacity_gb") >= 475)]
        if step in ("CPU", "Motherboard"):  # one socket, otherwise almost nothing fits
            options = [part for part in options if "AM5" in part.links["HAS_SOCKET"]]
        sample[step] = pick.sample(options, 4)
    cheapest = sum(min(part.price for part in options) for options in sample.values())
    budget = cheapest * pick.uniform(1.1, 2)
    sample["Cooler"].append(INCLUDED_COOLER)
    limit = budget * 1.05
    maximize = frozenset(step for step in MAXIMIZE if pick.random() < 0.3)
    valid = [{}]  # every combination, but one that already breaks a rule is not continued
    for step, options in sample.items():
        valid = [{**build, step: part} for build in valid for part in options
                 if all(result is True for _, _, result in check({**build, step: part}, step))]
    valid = [build for build in valid if sum(part.price for part in build.values()) <= limit]
    tiers = {step: pick.choice(TIERS) for step in STEPS if pick.random() < 0.5}
    search = Search(BALANCED, budget, limit, pick.random(), maximize, tiers, use)
    for _ in range(4):  # the parts of every build become "used", as on the website
        found = _shortest_path(sample, search)
        if not valid:
            assert found is None
            return
        assert _length(found, search) == pytest.approx(min(_length(b, search) for b in valid))
        search.remember(found)


@pytest.mark.parametrize("budget", [5000, 8000, 15000, 25000])
def test_every_part_differs(builds_for, budget):
    builds = builds_for(budget)
    assert len(builds) >= 4
    for step in STEPS:
        chosen = [_identity(by_step(build)[step]) for build in builds]
        repeated = [build for build in builds if step in build["repeated"]]
        bought = [identity for identity in chosen if identity]  # None: the included cooler
        assert len(set(bought)) == len(bought) - len(repeated)
        assert len(repeated) <= 1, step
    assert sum(len(build["repeated"]) for build in builds) <= 2


@pytest.mark.parametrize("budget", [5000, 8000, 15000])
@pytest.mark.parametrize("maximize", [(), ("GPU",)])
def test_trade_offs_are_better_somewhere_and_reasonable_elsewhere(builds_for, budget, maximize):
    best, *others = builds_for(budget, *maximize)
    steps = {title: step for step, title in TRADE_OFFS.items()}
    assert len(others) >= 2
    for build in others:
        better = steps.get(build["title"])
        if build["title"] == "Cheaper":
            assert build["price"] <= 0.85 * best["price"]
        for step in ("RAM", "Storage"):
            share = by_step(build)[step].get("capacity_gb") / by_step(best)[step].get("capacity_gb")
            assert share >= (1.5 if step == better else 0.5)
        for step in ("CPU", "GPU"):
            loss = (by_step(build)[step].costs["performance_cost"]
                    - by_step(best)[step].costs["performance_cost"])
            assert loss <= (-0.03 if step == better else 0.14 if step in maximize else 0.2)
        assert build["differences"]


def test_weaker_card_or_processor_for_more_memory(builds_for):
    build = next(b for b in builds_for(8000) if b["title"] == "More memory")
    assert "memory 32 GB instead of 16 GB" in build["differences"]
    assert any("slower" in difference for difference in build["differences"])


def test_maximizing_moves_the_money(builds_for):
    def cost(build, step):
        return by_step(build)[step].costs["performance_cost"]
    plain = builds_for(8000)[0]
    for step in ("CPU", "GPU", "RAM"):
        assert cost(builds_for(8000, step)[0], step) <= cost(plain, step), step
    assert cost(builds_for(8000, "GPU")[0], "GPU") < cost(plain, "GPU") - 0.1
    for step in ("RAM", "Storage"):
        assert (by_step(builds_for(8000, step)[0])[step].get("capacity_gb")
                > by_step(plain)[step].get("capacity_gb"))


def test_use_decides_which_score_counts(rows):
    best = {use: by_step(find_builds(make_parts(rows, use), Request(15000, use=use))[0])
            for use in USES}
    assert "X3D" in best["gaming"]["CPU"].name
    for score, winner, other in (("gaming_score", "gaming", "work"),
                                 ("blender_score", "work", "gaming")):
        assert best[winner]["CPU"].scores[score] >= best[other]["CPU"].scores[score]
    assert best["gaming"]["GPU"].scores["gaming_score"] > best["work"]["GPU"].scores["gaming_score"]


def test_costs_of_each_use(rows):
    def cost(use, name):
        part = find(make_parts(rows, use), name)
        return part.costs["performance_cost"]
    assert cost("work", "GeForce RTX 5070 Twin") < cost("work", "Radeon RX 9070 XT")
    assert cost("gaming", "GeForce RTX 5070 Twin") > cost("gaming", "Radeon RX 9070 XT")
    for name in ("GeForce RTX 5070 Twin", "Ryzen 7 9800X3D"):
        assert cost("both", name) == pytest.approx((cost("work", name) + cost("gaming", name)) / 2)
    # Workstation cards have no gaming score, so they are only suggested for work.
    for use in USES:
        costs = [part.costs["performance_cost"] for part in make_parts(rows, use).values()
                 if part.costs and "RTX PRO 4500" in part.name]
        assert costs and all((cost is None) == (use != "work") for cost in costs)


@pytest.mark.parametrize("use, expected", [
    ("both", "points in games and"), ("gaming", "points in games"), ("work", "in work")])
def test_differences_show_the_scores_of_the_use(rows, use, expected):
    found = find_builds(make_parts(rows, use), Request(8000, use=use))
    text = " ".join(" ".join(build["differences"]) for build in found)
    assert expected in text
    assert ("in work" in text) == (use != "gaming") and ("games" in text) == (use != "work")


def test_old_database_without_gaming_scores_is_recognised(rows):
    old = [{**row, "costs": row["costs"] and {
        name: value for name, value in row["costs"].items() if "gaming" not in name}}
           for row in rows]
    assert has_gaming_scores(rows) and not has_gaming_scores(old)


def test_best_match_uses_the_budget(builds_for):
    for budget in (3500, 5000, 8000, 15000):
        assert builds_for(budget)[0]["price"] > 0.9 * budget


def test_level_of_the_parts_follows_the_budget(builds_for):
    def level(budget, step):
        return by_step(builds_for(budget)[0])[step].costs["level"]
    for step in ("Case", "PSU", "Motherboard"):
        assert level(3500, step) < level(8000, step) and level(15000, step) > 2 / 3, step
    assert target_level(2900, 2900) == 0
    curve = [target_level(budget, 2900) for budget in range(2900, 60000, 100)]
    assert curve == sorted(curve) and curve[-1] < 1
    assert max(b - a for a, b in zip(curve[1:], curve[2:])) < 0.06  # no sudden jump


def test_classes_are_kept_when_the_budget_allows(parts):
    request = Request(10000, tiers={"GPU": "high-end", "Case": "budget", "PSU": "midrange"},
                      max_prices={"GPU": 4500, "Case": 300}, maximize=frozenset(["GPU"]))
    builds = find_builds(parts, request)
    assert len(builds) >= 3
    for build in builds:
        chosen = by_step(build)
        assert [chosen[step].tier for step in ("GPU", "Case", "PSU")] == [
            "high-end", "budget", "midrange"]
        assert chosen["GPU"].price <= 4500 and chosen["Case"].price <= 300
        assert not build["other_class"]


@pytest.mark.parametrize("budget", [3000, 4000, 5000, 7000, 9000, 11000])
def test_too_low_budget_lowers_the_class_instead_of_failing(parts, budget):
    builds = find_builds(parts, Request(budget, tiers=dict.fromkeys(STEPS, "high-end")))
    assert builds and all(build["price"] <= budget * 1.05 for build in builds)
    for build in builds:
        lowered = [part.step for part in build["parts"] if part.tier != "high-end"]
        assert [text.split(" is ")[0] for text in build["other_class"]] == lowered
    assert bool(builds[0]["other_class"]) == (budget < 10000)


def test_least_important_parts_lose_their_class_first(parts):
    request = Request(9000, tiers=dict.fromkeys(STEPS, "high-end"))
    lowered = {text.split(" is ")[0] for text in find_builds(parts, request)[0]["other_class"]}
    assert lowered and not lowered & {"CPU", "GPU"}


def test_high_end_with_owned_parts_reported_by_the_user(parts):
    """4,000 PLN was "too low" for a high-end processor, motherboard and memory."""
    build = find_builds(parts, Request(9000, manufacturers={"CPU": "AMD"}))[0]
    few = {"CPU", "Motherboard", "RAM"}
    owned = {part.step: part.id for part in build["parts"] if part.id and part.step not in few}
    builds = find_builds(parts, Request(4000, owned=owned, tiers=dict.fromkeys(few, "high-end")))
    assert builds and all(build["price"] <= 4200 for build in builds)


def test_message_names_the_limit_to_blame(parts):
    with pytest.raises(NoBuild, match="limits for GPU matter the most"):
        find_builds(parts, Request(2950, gpu_chip_manufacturer="AMD"))
    with pytest.raises(NoBuild, match=r"No GPU.*cheapest one that matches the rest costs \d+ PLN"):
        find_builds(parts, Request(8000, max_prices={"GPU": 300}))
    with pytest.raises(NoBuild, match="do not work together"):  # Intel boards only, AMD processor
        few = {i: p for i, p in parts.items() if p.step != "Motherboard"
               or any("LGA" in name or "1700" in name for name in p.links["HAS_SOCKET"])}
        find_builds(few, Request(8000, manufacturers={"CPU": "AMD"}))


def test_one_choice_for_processor_and_card_still_gives_several_builds(parts):
    cpu, gpu = find(parts, "Ryzen 5 5500"), find(parts, "GeForce RTX 5070 Ti")
    few = {i: p for i, p in parts.items() if p.step not in ("CPU", "GPU") or p in (cpu, gpu)}
    builds = find_builds(few, Request(15000))
    assert len(builds) >= 3
    assert all({"CPU", "GPU"} <= set(build["repeated"]) for build in builds[1:])


def test_levels_and_tiers(parts):
    assert _ranks([5, 1, 3]) == [1, 0, 0.5] and _ranks([7]) == [0] and _ranks([2, 2]) == [0.5, 0.5]
    assert [tier(level) for level in (0, 0.32, 0.5, 0.9, 1)] == [
        TIERS[0], TIERS[0], TIERS[1], TIERS[2], TIERS[2]]

    def average(brand):
        levels = [part.costs["level"] for part in parts.values() if part.step == "Case"
                  and part.costs and brand in part.links["MADE_BY"]]
        return sum(levels) / len(levels)
    assert average("DarkFlash") < 1 / 3 < 0.6 < average("be quiet!")


def test_too_low_budget_tells_the_real_minimum(parts):
    with pytest.raises(NoBuild, match=r"about \d+ PLN") as error:
        find_builds(parts, Request(1000))
    minimum = int(str(error.value).split("about ")[1].split()[0])
    assert find_builds(parts, Request(minimum, over_budget_percent=0))
    with pytest.raises(NoBuild):
        find_builds(parts, Request(minimum - 2, over_budget_percent=0))


def test_owned_parts_are_used_and_cost_nothing(parts):
    cpu, gpu = find(parts, "Ryzen 7 9800X3D"), find(parts, "GeForce RTX 5070 Ti")
    builds = find_builds(parts, Request(4000, owned={"CPU": cpu.id, "GPU": gpu.id}))
    assert len({by_step(build)["Motherboard"].id for build in builds}) == len(builds) >= 3
    for build in builds:
        chosen = by_step(build)
        assert (chosen["CPU"].id, chosen["GPU"].id) == (cpu.id, gpu.id)
        assert build["price"] == pytest.approx(
            sum(part.price for part in build["parts"] if not part.owned))
        assert chosen["PSU"].get("power_w") >= 750


def test_owned_parts_that_do_not_fit_together(parts):
    owned = {"CPU": find(parts, "Ryzen 7 9800X3D").id, "Motherboard": find(parts, "H610M").id}
    with pytest.raises(NoBuild, match="do not work together.*same socket"):
        find_builds(parts, Request(9000, owned=owned))


def test_missing_data_of_an_owned_part_gives_a_warning(parts):
    card = next(p for p in parts.values() if p.step == "GPU" and not p.get("length_mm"))
    build = find_builds(parts, Request(9000, owned={"GPU": card.id}))[0]
    assert any("graphics card length" in warning for warning in build["warnings"])


def test_everything_owned_costs_nothing(parts):
    build = find_builds(parts, Request(6000))[0]
    owned = {part.step: part.id for part in build["parts"] if part.id}
    assert find_builds(parts, Request(0, owned=owned))[0]["price"] == 0


def test_manufacturers(parts):
    request = Request(9000, manufacturers={"CPU": "AMD", "Case": "Fractal Design"},
                      gpu_chip_manufacturer="AMD")
    for build in find_builds(parts, request):
        chosen = by_step(build)
        assert "Ryzen" in chosen["CPU"].name and "Radeon" in chosen["GPU"].name
        assert chosen["Case"].name.startswith("Fractal Design")
    with pytest.raises(NoBuild, match="No GPU"):
        find_builds(parts, Request(9000, gpu_chip_manufacturer="Intel"))


def test_unsuitable_products_are_not_options(parts):
    for text in ("GT 710", "Raspberry Pi", "Threadripper", "SODIMM", "Secure Frame", "Frostbite",
                 "Ryzen 3 3200G"):
        matching = [part for part in parts.values()
                    if text in part.name or text in str(part.links.get("HAS_MEMORY_TYPE"))]
        assert matching and not any(part.costs for part in matching), text


def test_every_card_has_a_safe_power_supply_value(parts):
    for card in (part for part in parts.values() if part.step == "GPU" and part.costs):
        same_chip = [p.get("recommended_psu_w") for p in parts.values()
                     if p.links.get("HAS_CHIP") == card.links["HAS_CHIP"]]
        assert card.get("min_psu_w") >= (card.get("recommended_psu_w")
                                         or max(value for value in same_chip if value))


def test_derived_properties():
    assert derived_properties("Motherboard", {"internal_ports": [
        "sata iii (6 gb/s) - 4 szt.", "m.2 pcie nvme 4.0 x4 - 2 szt.", "m.2 - 1 szt.",
        "m.2 (wi-fi) - 1 szt."]}) == {"m2_slot_count": 3, "sata_port_count": 4}
    case = derived_properties("Case", {
        "internal_drive_bays": ['2 x 2,5" (konwertowalne z 1 zatoki 3,5")'],
        "radiator_mounts": ["1 x 420/360 mm (gora) - chlodnica", "1 x 120 mm (tyl) - chlodnica"]})
    assert case == {"fits_2_5_drive": True, "fits_3_5_drive": False,
                    "radiator_sizes_mm": [120, 360, 420]}
    assert derived_properties("WaterCooler", {"fans": "3x 120 mm"}) == {
        "radiator_mm": 360, "cooling_capacity_w": 350, "cooling_capacity_estimated": True}
    assert derived_properties("SSD", {"interface": "M.2 SATA", "form_factor": "m.2"}) == {}
