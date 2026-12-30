"""Synchronise the database with a dataset."""

from dataclasses import dataclass
from datetime import datetime, timezone

from .categories import BY_LABEL, CATEGORIES, LINK_TARGETS
from .options import STEP_OF_LABEL, STEPS, TIERS, tier

# An update that would remove more than this share of a category is refused,
# because it usually means the scraper failed and not that products disappeared.
MAX_MISSING_SHARE = 0.5


@dataclass
class CategoryPlan:
    label: str
    new: int
    existing: int
    price_changes: int
    missing: int
    suspicious: bool


def create_constraints(driver):
    """The database itself refuses duplicates, whoever writes to it."""
    keys = [("Component", "id"), *((target, "name") for target in (*LINK_TARGETS, "BuildStep", "Tier"))]
    for label, key in keys:
        driver.execute_query(
            f"CREATE CONSTRAINT {label.lower()}_{key}_unique IF NOT EXISTS "
            f"FOR (n:{label}) REQUIRE n.{key} IS UNIQUE")


def count_legacy_nodes(driver):
    """Nodes made by the first version of the project, before :Component existed."""
    labels = "|".join(BY_LABEL)
    records, _, _ = driver.execute_query(
        f"MATCH (n:{labels}) WHERE NOT n:Component RETURN count(n) AS total", routing_="r")
    return records[0]["total"]


def make_plan(driver, dataset):
    plans = []
    for label, components in dataset.components.items():
        records, _, _ = driver.execute_query(
            f"MATCH (c:Component:{label}) RETURN c.id AS id, c.price_pln AS price, "
            "c.available AS available", routing_="r")
        stored = {record["id"]: record["price"] for record in records}
        available = {record["id"] for record in records if record["available"]}
        incoming = {c["id"]: c["properties"]["price_pln"] for c in components}
        missing = len(available - incoming.keys())
        existing = stored.keys() & incoming.keys()
        plans.append(CategoryPlan(
            label=label,
            new=len(incoming.keys() - stored.keys()),
            existing=len(existing),
            price_changes=sum(stored[i] != incoming[i] for i in existing),
            missing=missing,
            suspicious=missing > MAX_MISSING_SHARE * len(available),
        ))
    return plans


def apply_update(driver, dataset, prune=False):
    """Write everything in one transaction: it either all succeeds or nothing changes."""
    create_constraints(driver)
    with driver.session() as session:
        session.execute_write(_write_dataset, dataset, prune,
                              datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _write_dataset(tx, dataset, prune, now):
    all_labels = ":".join(BY_LABEL)
    tx.run(f"MATCH (n:{'|'.join(BY_LABEL)}) WHERE NOT n:Component DETACH DELETE n").consume()

    for label, components in dataset.components.items():
        ids = [component["id"] for component in components]
        tx.run(f"""
            UNWIND $rows AS row
            MERGE (c:Component {{id: row.id}})
            REMOVE c:{all_labels}
            SET c:{label}
            SET c = row.properties
            SET c.available = true, c.last_seen_at = $now
        """, rows=[{"id": c["id"], "properties": c["properties"]} for c in components],
            now=now).consume()

        action = "DETACH DELETE c" if prune else "SET c.available = false"
        tx.run(f"MATCH (c:Component:{label}) WHERE NOT c.id IN $ids {action}", ids=ids).consume()

        for link in BY_LABEL[label].links:
            pairs = [{"id": component["id"], "name": name}
                     for component in components
                     for name in component["links"][link.relationship, link.target]]
            # Rebuilt each time, so a corrected socket does not leave the old one behind.
            tx.run(f"""
                MATCH (c:Component:{label})-[r:{link.relationship}]->()
                WHERE c.id IN $ids DELETE r
            """, ids=ids).consume()
            tx.run(f"""
                UNWIND $pairs AS pair
                MATCH (c:Component {{id: pair.id}})
                MERGE (target:{link.target} {{name: pair.name}})
                MERGE (c)-[:{link.relationship}]->(target)
            """, pairs=pairs).consume()

        stored = tx.run(f"MATCH (c:Component:{label} {{available: true}}) RETURN count(c) AS total")
        total = stored.single()["total"]
        if total != len(components):
            raise RuntimeError(f"{label}: expected {len(components)} products, found {total}")

    tx.run("""
        UNWIND $rows AS row
        MATCH (chip:Chip {name: row.name})
        SET chip += row.properties
    """, rows=[{"name": name, "properties": properties}
               for name, properties in dataset.chip_scores.items()]).consume()

    _write_build_steps(tx, dataset)
    tx.run(f"MATCH (n:{'|'.join(LINK_TARGETS)}) WHERE NOT (n)--() DELETE n").consume()


def _write_build_steps(tx, dataset):
    """(step)-[:OPTION {costs}]->(product)-[:NEXT]->(next step): the paths of the build picker.
    (product)-[:IN_TIER]->(tier): budget, midrange or high-end, compared to the same step."""
    names = list(STEPS)
    tx.run("""
        UNWIND range(0, size($names) - 1) AS i
        MERGE (step:BuildStep {name: $names[i]}) SET step.position = i + 1
    """, names=names).consume()
    tx.run("UNWIND $tiers AS name MERGE (:Tier {name: name})", tiers=TIERS).consume()
    for label, options in dataset.options.items():
        step = STEP_OF_LABEL[label]
        following = names[names.index(step) + 1:][:1]
        tx.run(f"MATCH (c:Component:{label})<-[o:OPTION]-() DELETE o").consume()
        tx.run(f"MATCH (c:Component:{label})-[n:NEXT|IN_TIER]->() DELETE n").consume()
        tx.run("""
            MATCH (step:BuildStep {name: $step})
            OPTIONAL MATCH (following:BuildStep) WHERE following.name IN $following
            UNWIND $options AS option
            MATCH (c:Component {id: option.id})
            CREATE (step)-[o:OPTION]->(c)
            SET o = option, o.id = null, o.tier = null
            WITH following, option, c
            MATCH (tier:Tier {name: option.tier})
            CREATE (c)-[:IN_TIER]->(tier)
            FOREACH (f IN CASE WHEN following IS NULL THEN [] ELSE [following] END |
                CREATE (c)-[:NEXT]->(f))
        """, step=step, following=following,
            options=[{**option, "tier": tier(option["level"])} for option in options]).consume()


def count_components(driver):
    """label -> (available, unavailable)"""
    counts = {}
    for category in CATEGORIES:
        records, _, _ = driver.execute_query(
            f"MATCH (c:Component:{category.label}) "
            "RETURN count(CASE WHEN c.available THEN 1 END) AS available, count(c) AS total",
            routing_="r")
        available, total = records[0].values()
        counts[category.label] = (available, total - available)
    return counts
