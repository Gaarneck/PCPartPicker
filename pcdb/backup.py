"""Full database backup to a compressed JSON file, and restore from it.

Neo4j's own dump tool cannot be used against a hosted Aura database, so the
backup is made through the normal connection and works with any Neo4j.
"""

import gzip
import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .database import PROJECT_DIR

BACKUP_DIR = PROJECT_DIR / "backups"
FORMAT = "pcdb-backup-1"


def _read_everything(tx):
    nodes = tx.run("MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, "
                   "properties(n) AS properties").data()
    relationships = tx.run(
        "MATCH (a)-[r]->(b) RETURN elementId(a) AS start, elementId(b) AS end, "
        "type(r) AS type, properties(r) AS properties").data()
    return nodes, relationships


def create_backup(driver, backup_dir=BACKUP_DIR):
    """Return the path of the new backup, or None if the database is empty."""
    with driver.session() as session:
        nodes, relationships = session.execute_read(_read_everything)
    if not nodes:
        return None
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"{datetime.now():%Y-%m-%d_%H-%M-%S-%f}.json.gz"
    # json.dumps fails on a type it does not know, so a backup is never silently partial.
    content = json.dumps({"format": FORMAT, "nodes": nodes, "relationships": relationships},
                         ensure_ascii=False)
    unfinished = path.with_suffix(".tmp")
    unfinished.write_bytes(gzip.compress(content.encode()))
    unfinished.rename(path)
    return path


def read_backup(path):
    try:
        backup = json.loads(gzip.decompress(Path(path).read_bytes()))
    except (OSError, EOFError, ValueError) as error:
        raise SystemExit(f"Cannot read backup {path}: {error}")
    if not isinstance(backup, dict) or backup.get("format") != FORMAT:
        raise SystemExit(f"{path} is not a backup made by this project")
    return backup


def restore_backup(driver, backup):
    """Replace the whole database with the backup, in one transaction."""
    with driver.session() as session:
        session.execute_write(_write_everything, backup)


def _quote(name):
    if not re.fullmatch(r"\w+", name):
        raise ValueError(f"unexpected label or relationship type: {name!r}")
    return f"`{name}`"


def _write_everything(tx, backup):
    tx.run("MATCH (n) DETACH DELETE n").consume()

    nodes_by_labels = defaultdict(list)
    for node in backup["nodes"]:
        nodes_by_labels[tuple(node["labels"])].append(node)
    new_ids = {}
    for labels, nodes in nodes_by_labels.items():
        label_text = "".join(f":{_quote(label)}" for label in labels)
        result = tx.run(f"UNWIND $nodes AS node CREATE (n{label_text}) SET n = node.properties "
                        "RETURN node.id AS old, elementId(n) AS new", nodes=nodes)
        new_ids.update((record["old"], record["new"]) for record in result)

    by_type = defaultdict(list)
    for item in backup["relationships"]:
        by_type[item["type"]].append({"start": new_ids[item["start"]], "end": new_ids[item["end"]],
                                      "properties": item["properties"]})
    created = 0
    for type_, items in by_type.items():
        created += tx.run(f"""
            UNWIND $items AS item
            MATCH (a) WHERE elementId(a) = item.start
            MATCH (b) WHERE elementId(b) = item.end
            CREATE (a)-[r:{_quote(type_)}]->(b) SET r = item.properties
            RETURN count(r) AS total
        """, items=items).single()["total"]
    if len(new_ids) != len(backup["nodes"]) or created != len(backup["relationships"]):
        raise RuntimeError("restored data does not match the backup, nothing was changed")
