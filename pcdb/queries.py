"""Read-only queries used by the website and the command line."""

from .categories import BY_LABEL

SAME_SOCKET = "(c)-[:HAS_SOCKET|SUPPORTS_SOCKET]->(:Socket)<-[:HAS_SOCKET|SUPPORTS_SOCKET]-(o:{})"
SAME_MEMORY = ("(c)-[:HAS_MEMORY_TYPE|SUPPORTS_MEMORY_TYPE]->(:MemoryType)"
               "<-[:HAS_MEMORY_TYPE|SUPPORTS_MEMORY_TYPE]-(o:{})")
SAME_FORM_FACTOR = ("(c)-[:HAS_FORM_FACTOR|SUPPORTS_FORM_FACTOR]->(:FormFactor)"
                    "<-[:HAS_FORM_FACTOR|SUPPORTS_FORM_FACTOR]-(o:{})")
SAME_PSU_FORM_FACTOR = ("(c)-[:HAS_PSU_FORM_FACTOR|SUPPORTS_PSU_FORM_FACTOR]->(:PSUFormFactor)"
                        "<-[:HAS_PSU_FORM_FACTOR|SUPPORTS_PSU_FORM_FACTOR]-(o:{})")

# label of the opened component -> [(label of the matching component, reason, Cypher pattern)]
# If a needed value is unknown, the comparison is not true and the pair is not listed.
COMPATIBILITY = {
    "CPU": [
        ("Motherboard", "same socket", SAME_SOCKET),
        ("AirCooler", "supports the socket", SAME_SOCKET),
        ("WaterCooler", "supports the socket", SAME_SOCKET),
    ],
    "Motherboard": [
        ("CPU", "same socket", SAME_SOCKET),
        ("RAM", "same memory type", SAME_MEMORY),
        ("Case", "supports the form factor", SAME_FORM_FACTOR),
    ],
    "RAM": [("Motherboard", "same memory type", SAME_MEMORY)],
    "GPU": [
        ("Case", "card length fits", "(o:{}) WHERE o.max_gpu_length_mm >= c.length_mm"),
        ("PSU", "recommended power", "(o:{}) WHERE o.power_w >= c.min_psu_w"),
    ],
    "PSU": [
        ("Case", "supports the PSU form factor", SAME_PSU_FORM_FACTOR),
        ("GPU", "recommended power", "(o:{}) WHERE c.power_w >= o.min_psu_w"),
    ],
    "Case": [
        ("Motherboard", "supports the form factor", SAME_FORM_FACTOR),
        ("GPU", "card length fits", "(o:{}) WHERE c.max_gpu_length_mm >= o.length_mm"),
        ("PSU", "supports the PSU form factor", SAME_PSU_FORM_FACTOR),
        ("AirCooler", "cooler height fits", "(o:{}) WHERE c.max_cooler_height_mm >= o.height_mm"),
        ("WaterCooler", "radiator fits", "(o:{}) WHERE o.radiator_mm IN c.radiator_sizes_mm"),
    ],
    "AirCooler": [
        ("CPU", "supports the socket", SAME_SOCKET),
        ("Case", "cooler height fits", "(o:{}) WHERE o.max_cooler_height_mm >= c.height_mm"),
    ],
    "WaterCooler": [
        ("CPU", "supports the socket", SAME_SOCKET),
        ("Case", "radiator fits", "(o:{}) WHERE c.radiator_mm IN o.radiator_sizes_mm"),
    ],
}


def _read(driver, query, **parameters):
    records, _, _ = driver.execute_query(query, parameters, routing_="r")
    return [record.data() for record in records]


def list_components(driver, label=None, search="", limit=50, offset=0):
    """Return (components on this page, total number found), cheapest first."""
    if label is not None and label not in BY_LABEL:
        raise ValueError(f"unknown category: {label}")
    match = f"""
        MATCH (c:Component{':' + label if label else ''})
        WHERE c.available
          AND all(word IN split(toLower($search), ' ') WHERE toLower(c.name) CONTAINS word)
    """
    total = _read(driver, match + "RETURN count(c) AS total", search=search)[0]["total"]
    rows = _read(driver, match + """
        RETURN c.id AS id, c.name AS name, c.price_pln AS price_pln,
               c.user_rating AS user_rating, c.review_count AS review_count,
               [l IN labels(c) WHERE l <> 'Component'][0] AS label
        ORDER BY price_pln, name, id SKIP $offset LIMIT $limit
    """, search=search, offset=offset, limit=limit)
    return rows, total


def get_component(driver, component_id):
    """Return (label, properties), or None if the id does not exist."""
    rows = _read(driver, """
        MATCH (c:Component {id: $id})
        RETURN [l IN labels(c) WHERE l <> 'Component'][0] AS label, properties(c) AS properties
    """, id=component_id)
    return (rows[0]["label"], rows[0]["properties"]) if rows else None


def get_chip(driver, component_id):
    """Return the properties of the CPU or GPU chip, or None for other components."""
    rows = _read(driver, """
        MATCH (:Component {id: $id})-[:HAS_CHIP]->(chip:Chip)
        RETURN properties(chip) AS properties
    """, id=component_id)
    return rows[0]["properties"] if rows else None


def find_compatible(driver, component_id, label, limit=10):
    """Return a list of {label, reason, total, components}, cheapest first."""
    groups = []
    for other, reason, pattern in COMPATIBILITY.get(label, []):
        condition = "AND" if " WHERE " in pattern else "WHERE"
        rows = _read(driver, f"""
            MATCH (c:Component {{id: $id}})
            MATCH {pattern.format(other)} {condition} o.available
            WITH DISTINCT o ORDER BY o.price_pln, o.name
            RETURN count(o) AS total,
                   collect(o {{.id, .name, .price_pln}})[..$limit] AS components
        """, id=component_id, limit=limit)
        groups.append({"label": other, "reason": reason, **rows[0]})
    return groups


def load_parts(driver):
    """Every product with its shared nodes and, if it may be suggested, its OPTION costs."""
    return _read(driver, """
        MATCH (c:Component)
        OPTIONAL MATCH (:BuildStep)-[option:OPTION]->(c)
        RETURN [l IN labels(c) WHERE l <> 'Component'][0] AS label,
               c {.id, .name, .price_pln, .url, .available, .user_rating, .review_count,
                  .tdp_w, .max_turbo_power_w, .cooler_included, .length_mm, .min_psu_w,
                  .max_power_w, .memory_slots, .max_memory_gb, .m2_slot_count, .sata_port_count,
                  .capacity_gb, .module_count, .connector, .power_w, .max_gpu_length_mm,
                  .max_cooler_height_mm, .fits_2_5_drive, .fits_3_5_drive, .radiator_sizes_mm,
                  .height_mm, .radiator_mm, .cooling_capacity_w} AS properties,
               properties(option) AS costs,
               COLLECT { MATCH (c)-[r]->(hub:!BuildStep&!Tier) RETURN [type(r), hub.name] } AS links,
               COLLECT { MATCH (c)-[:HAS_CHIP]->(chip) RETURN chip {.gaming_score, .blender_score} }[0] AS scores
        ORDER BY c.name, c.id
    """)
