#!/usr/bin/env python3
"""Command line tool for the component database. Run with --help for usage."""

import argparse
import sys

from neo4j.exceptions import DriverError, Neo4jError

from pcdb.backup import create_backup, read_backup, restore_backup
from pcdb.categories import BY_LABEL
from pcdb.database import connect
from pcdb.dataset import DEFAULT_DATA_DIR, load_dataset
from pcdb.loader import apply_update, count_components, count_legacy_nodes, make_plan
from pcdb.queries import list_components


def load_checked_dataset(data_dir):
    """Load the files, print every problem found and stop if any is an error."""
    dataset = load_dataset(data_dir)
    for warning in dataset.warnings:
        print(f"WARNING  {warning}")
    for error in dataset.errors:
        print(f"ERROR    {error}")
    if dataset.errors:
        raise SystemExit(f"\n{len(dataset.errors)} error(s) in the dataset. Database not touched.")
    return dataset


def confirm(question, skip):
    if not skip and input(f"{question} [y/N] ").strip().lower() not in ("y", "yes"):
        raise SystemExit("Cancelled, nothing was changed.")


def back_up(driver):
    path = create_backup(driver)
    print(f"Backup: {path}" if path else "Backup: skipped, the database is empty")


def print_status(driver):
    print(f"{'category':<13}{'available':>11}{'unavailable':>13}")
    for label, (available, unavailable) in count_components(driver).items():
        print(f"{label:<13}{available:>11}{unavailable:>13}")


def command_check(args):
    dataset = load_checked_dataset(args.data)
    print()
    for label, components in dataset.components.items():
        print(f"{label:<13}{len(components):>6} products")
    print("\nThe dataset can be imported.")


def command_update(args):
    dataset = load_checked_dataset(args.data)
    with connect() as driver:
        plans = make_plan(driver, dataset)
        print(f"\n{'category':<13}{'new':>6}{'existing':>10}{'new price':>11}{'missing':>9}")
        for plan in plans:
            print(f"{plan.label:<13}{plan.new:>6}{plan.existing:>10}"
                  f"{plan.price_changes:>11}{plan.missing:>9}")
        print("Missing products will be", "DELETED." if args.prune else "marked as unavailable.")
        legacy = count_legacy_nodes(driver)
        if legacy:
            print(f"{legacy} nodes from the old import script will be replaced.")

        suspicious = [plan.label for plan in plans if plan.suspicious]
        if suspicious and not args.force:
            raise SystemExit(
                f"\nStopped: more than half of the products are missing in: {', '.join(suspicious)}."
                "\nThe scraped file is probably incomplete. Use --force if this is intended.")
        if args.dry_run:
            print("\nDry run, nothing was changed.")
            return
        confirm("\nApply this update?", args.yes)
        back_up(driver)
        apply_update(driver, dataset, prune=args.prune)
        print("Update finished.\n")
        print_status(driver)


def command_backup(args):
    with connect() as driver:
        back_up(driver)


def command_restore(args):
    backup = read_backup(args.file)
    print(f"{len(backup['nodes'])} nodes, {len(backup['relationships'])} relationships in backup")
    with connect() as driver:
        confirm("Replace the WHOLE database with this backup?", args.yes)
        back_up(driver)
        restore_backup(driver, backup)
        print("Restore finished.\n")
        print_status(driver)


def command_status(args):
    with connect() as driver:
        print_status(driver)


def command_search(args):
    with connect() as driver:
        rows, total = list_components(driver, args.category, " ".join(args.words), limit=20)
    for row in rows:
        print(f"{row['id']:>8}  {row['price_pln']:>10.2f} PLN  {row['label']:<12} {row['name']}")
    print(f"{len(rows)} of {total} shown")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, function, help_text):
        command = commands.add_parser(name, help=help_text)
        command.set_defaults(function=function)
        return command

    check = add("check", command_check, "validate the scraped files without using the database")
    update = add("update", command_update, "back up the database, then import the scraped files")
    for command in (check, update):
        command.add_argument("--data", default=DEFAULT_DATA_DIR, help="folder with *_result.json")
    update.add_argument("--dry-run", action="store_true", help="only show what would change")
    update.add_argument("--prune", action="store_true",
                        help="delete products missing from the files instead of hiding them")
    update.add_argument("--force", action="store_true",
                        help="allow more than half of a category to disappear")

    add("backup", command_backup, "save the whole database to backups/")
    restore = add("restore", command_restore, "replace the whole database with a backup")
    restore.add_argument("file")
    for command in (update, restore):
        command.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    add("status", command_status, "show how many products are in the database")
    search = add("search", command_search, "find products by name")
    search.add_argument("words", nargs="+")
    search.add_argument("--category", choices=BY_LABEL)

    args = parser.parse_args()
    try:
        args.function(args)
    except (Neo4jError, DriverError) as error:
        sys.exit(f"Database error: {error}")


if __name__ == "__main__":
    main()
