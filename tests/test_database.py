"""Tests against a real, disposable Neo4j. They ERASE that database.

Skipped unless NEO4J_TEST_URI is set, and only a local address is accepted.
"""

import copy
import os
from urllib.parse import urlparse

import pytest
from neo4j import GraphDatabase
from neo4j.exceptions import ConstraintError

from pcdb import loader
from pcdb.backup import create_backup, read_backup, restore_backup
from pcdb.dataset import load_dataset
from pcdb.optimizer import Request, find_builds, make_parts
from pcdb.options import STEPS
from pcdb.queries import (COMPATIBILITY, find_compatible, get_chip, get_component, list_components,
                          load_parts)

URI = os.getenv("NEO4J_TEST_URI")
pytestmark = pytest.mark.skipif(not URI, reason="NEO4J_TEST_URI is not set")


@pytest.fixture(scope="module")
def driver():
    if urlparse(URI).hostname not in ("localhost", "127.0.0.1"):
        pytest.exit("NEO4J_TEST_URI must be a local database, because these tests erase it")
    auth = ("neo4j", os.environ["NEO4J_TEST_PASSWORD"])
    with GraphDatabase.driver(URI, auth=auth) as driver:
        yield driver


@pytest.fixture(scope="module")
def full_dataset():
    return load_dataset()


@pytest.fixture
def dataset(full_dataset):
    return copy.deepcopy(full_dataset)


@pytest.fixture(autouse=True)
def loaded(driver, dataset):
    driver.execute_query("MATCH (n) DETACH DELETE n")
    loader.apply_update(driver, dataset)


def one(driver, query, **parameters):
    return driver.execute_query(query, parameters)[0][0][0]


def snapshot(driver):
    """Everything in the database, without the internal ids."""
    nodes = driver.execute_query("MATCH (n) RETURN labels(n) AS l, properties(n) AS p")[0]
    links = driver.execute_query(
        "MATCH (a)-[r]->(b) RETURN coalesce(a.id, a.nr) AS a, type(r) AS t, b.name AS b, "
        "properties(r) AS p")[0]
    return (sorted(repr((sorted(n["l"]), sorted(n["p"].items()))) for n in nodes),
            sorted(repr(link.data()) for link in links))


def test_everything_is_loaded_and_repeating_changes_nothing(driver, dataset):
    counts = loader.count_components(driver)
    assert counts == {label: (len(items), 0) for label, items in dataset.components.items()}
    links = one(driver, "MATCH ()-[r]->() RETURN count(r)")
    loader.apply_update(driver, dataset)
    assert loader.count_components(driver) == counts
    assert one(driver, "MATCH ()-[r]->() RETURN count(r)") == links


def test_database_rejects_duplicates(driver, dataset):
    product_id = dataset.components["CPU"][0]["id"]
    with pytest.raises(ConstraintError):
        driver.execute_query("CREATE (:Component:CPU {id: $id})", id=product_id)


def test_changed_and_missing_products(driver, dataset):
    cpus = dataset.components["CPU"]
    removed = cpus.pop()
    changed = cpus[0]
    changed["properties"]["price_pln"] = 1.0
    changed["links"]["HAS_SOCKET", "Socket"] = ["AM5000"]
    plan = next(p for p in loader.make_plan(driver, dataset) if p.label == "CPU")
    assert (plan.new, plan.price_changes, plan.missing, plan.suspicious) == (0, 1, 1, False)

    loader.apply_update(driver, dataset)
    assert get_component(driver, removed["id"])[1]["available"] is False
    assert get_component(driver, changed["id"])[1]["price_pln"] == 1.0
    sockets = one(driver, "MATCH (:Component {id: $id})-[:HAS_SOCKET]->(s) RETURN collect(s.name)",
                  id=changed["id"])
    assert sockets == ["AM5000"]

    loader.apply_update(driver, dataset, prune=True)
    assert get_component(driver, removed["id"]) is None


def test_shrunken_category_is_suspicious(driver, dataset):
    dataset.components["CPU"] = dataset.components["CPU"][:10]
    assert [p.label for p in loader.make_plan(driver, dataset) if p.suspicious] == ["CPU"]


def test_category_without_a_file_is_untouched(driver, dataset):
    before = loader.count_components(driver)["GPU"]
    del dataset.components["GPU"]
    loader.apply_update(driver, dataset, prune=True)
    assert loader.count_components(driver)["GPU"] == before


def test_failed_update_changes_nothing(driver, dataset):
    before = snapshot(driver)
    dataset.components["CPU"][0]["properties"]["price_pln"] = 1.0
    # Neo4j cannot store a nested object, so the last category fails.
    dataset.components["WaterCooler"][-1]["properties"]["bad"] = {"nested": 1}
    with pytest.raises(Exception, match="Property values"):
        loader.apply_update(driver, dataset)
    assert snapshot(driver) == before


def test_legacy_nodes_are_replaced(driver, dataset):
    driver.execute_query("CREATE (:CPU {nr: 1, title: 'old'})")
    assert loader.count_legacy_nodes(driver) == 1
    loader.apply_update(driver, dataset)
    assert loader.count_legacy_nodes(driver) == 0


def test_backup_and_restore(driver, tmp_path):
    driver.execute_query("CREATE (:CPU {nr: 1, title: 'zażółć'})")
    before = snapshot(driver)
    path = create_backup(driver, tmp_path)
    driver.execute_query("MATCH (n:CPU) DETACH DELETE n")
    assert snapshot(driver) != before
    restore_backup(driver, read_backup(path))
    assert snapshot(driver) == before


def test_empty_database_has_no_backup(driver, tmp_path):
    driver.execute_query("MATCH (n) DETACH DELETE n")
    assert create_backup(driver, tmp_path) is None


def test_compatibility(driver, dataset):
    for label in COMPATIBILITY:
        totals = [0] * len(COMPATIBILITY[label])
        for component in dataset.components[label][::25]:
            groups = find_compatible(driver, component["id"], label)
            totals = [total + group["total"] for total, group in zip(totals, groups)]
        assert all(totals), f"a rule for {label} never matches: {totals}"

    by_id = {c["id"]: c["properties"] for items in dataset.components.values() for c in items}
    board = next(c for c in dataset.components["Motherboard"]
                 if c["properties"]["socket"] == "Socket AM5")
    groups = {g["label"]: g for g in find_compatible(driver, board["id"], "Motherboard", 1000)}
    expected = {c["id"] for c in dataset.components["CPU"]
                if c["properties"]["socket"] == "Socket AM5"}
    assert {c["id"] for c in groups["CPU"]["components"]} == expected
    assert {by_id[c["id"]]["memory_type"] for c in groups["RAM"]["components"]} <= {
        "DDR5", "DDR5 DIMM", "DDR5 CUDIMM"}


def test_list_search_and_pages(driver):
    rows, total = list_components(driver, "CPU", "RYZEN amd", limit=5)
    assert len(rows) == 5 < total
    assert all("Ryzen" in row["name"] for row in rows)
    second, _ = list_components(driver, "CPU", "RYZEN amd", limit=5, offset=5)
    assert not {r["id"] for r in rows} & {r["id"] for r in second}


def test_all_cards_with_one_chip_share_its_score(driver, dataset):
    cards = [c["id"] for c in dataset.components["GPU"]
             if c["properties"]["chipset"] == "GeForce RTX 5080"]
    assert len(cards) > 1
    assert one(driver, "MATCH (chip:Chip {name: 'GeForce RTX 5080'}) RETURN count(chip)") == 1
    chips = [get_chip(driver, card) for card in cards]
    assert chips[0]["blender_score"] > 0 and chips[0]["gaming_score"] > 0
    assert all(chip == chips[0] for chip in chips)


def test_build_steps_form_a_path(driver, dataset):
    steps = driver.execute_query("MATCH (s:BuildStep) RETURN s.name AS n ORDER BY s.position")[0]
    assert [record["n"] for record in steps] == list(STEPS)
    options = sum(map(len, dataset.options.values()))
    last = len(dataset.options["Case"])
    assert one(driver, "MATCH (:BuildStep)-[o:OPTION]->(:Component) RETURN count(o)") == options
    assert one(driver, "MATCH (:Component)-[n:NEXT]->(:BuildStep) RETURN count(n)") == options - last
    assert one(driver, "MATCH ()-[o:OPTION]->(c) WHERE o.price_pln <> c.price_pln "
                       "OR o.rating_cost IS NULL OR o.level IS NULL RETURN count(o)") == 0
    assert one(driver, "MATCH (:Component)-[r:IN_TIER]->(:Tier) RETURN count(r)") == options
    assert one(driver, "MATCH (t:Tier) RETURN count(t)") == 3


def test_removed_product_is_no_longer_an_option(driver, dataset):
    gone = dataset.options["CPU"][0]["id"]
    dataset.components["CPU"] = [c for c in dataset.components["CPU"] if c["id"] != gone]
    dataset.options["CPU"] = [o for o in dataset.options["CPU"] if o["id"] != gone]
    loader.apply_update(driver, dataset)
    part = make_parts(load_parts(driver))[gone]
    assert part.costs is None and part.get("available") is False


def test_builds_agree_with_the_compatibility_queries(driver):
    """The optimizer checks the rules in Python. Neo4j must give the same answer."""
    parts = make_parts(load_parts(driver))
    for build in find_builds(parts, Request(9000)):
        chosen = {part.label: part.id for part in build["parts"] if part.id}
        for label, product_id in chosen.items():
            for other in {rule[0] for rule in COMPATIBILITY.get(label, [])} & chosen.keys():
                for group in find_compatible(driver, product_id, label, 5000):
                    if group["label"] == other:
                        assert chosen[other] in {c["id"] for c in group["components"]}


def test_estimated_score_is_marked(driver):
    query = "MATCH (c:Chip {name: $name}) RETURN c.gaming_score_estimated"
    assert one(driver, query, name="Radeon RX 9070 GRE") is True
    assert one(driver, query, name="Radeon RX 9070 XT") is False
    query = "MATCH (c:Chip {name: $name}) RETURN c.blender_score_estimated"
    assert one(driver, query, name="AMD Ryzen 5 7400") is True
    assert one(driver, query, name="AMD Ryzen 5 7600") is False
