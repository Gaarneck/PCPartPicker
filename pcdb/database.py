"""Neo4j connection. Credentials come from .env or environment variables."""

import os
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase

PROJECT_DIR = Path(__file__).resolve().parent.parent


def connect():
    load_dotenv(PROJECT_DIR / ".env")
    names = ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise SystemExit(
            f"Missing settings: {', '.join(missing)}. They should be in the .env file."
        )
    uri, user, password = (os.environ[name] for name in names)
    # On an empty database every query would print "label does not exist" notices.
    return GraphDatabase.driver(uri, auth=(user, password),
                                notifications_disabled_classifications=["UNRECOGNIZED"])
