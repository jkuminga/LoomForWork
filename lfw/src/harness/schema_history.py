"""Replay the state DB's frozen baseline and ordered, versioned migrations.

This module uses only the standard library and never opens the project's DB.
schema.sql is a generated snapshot, not an input to database initialization.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "schema"
MANIFEST = json.loads((DIRECTORY / "manifest.json").read_text(encoding="utf-8"))
BASELINE = DIRECTORY / MANIFEST["baseline"]["file"]
LATEST_VERSION = MANIFEST["migrations"][-1]["to"] if MANIFEST["migrations"] else MANIFEST["baseline"]["version"]
SCHEMA_QUERY = """
SELECT type,name,tbl_name,sql FROM sqlite_schema
WHERE substr(name,1,7) <> 'sqlite_' AND type IN ('table','index','view','trigger')
ORDER BY type COLLATE BINARY,name COLLATE BINARY,tbl_name COLLATE BINARY
"""


def fingerprint(database: sqlite3.Connection) -> dict:
    """Hash the same SQLite definitions and JSON format used by the installer."""
    rows = [tuple(row) for row in database.execute(SCHEMA_QUERY)]
    payload = json.dumps([1, rows], ensure_ascii=False, separators=(",", ":")).encode()
    return {"user_version": database.execute("PRAGMA user_version").fetchone()[0],
            "sha256": hashlib.sha256(payload).hexdigest()}


def _history() -> list[dict]:
    if MANIFEST["format_version"] != 1:
        raise ValueError("Unsupported schema history format")
    version = MANIFEST["baseline"]["version"]
    for migration in MANIFEST["migrations"]:
        if migration["from"] != version or migration["to"] != version + 1:
            raise ValueError("Schema migrations must form a contiguous version history")
        version = migration["to"]
    return [MANIFEST["baseline"], *MANIFEST["migrations"]]


def _verify(database: sqlite3.Connection, step: dict) -> None:
    expected = {"user_version": step.get("version", step.get("to")), "sha256": step["sha256"]}
    if fingerprint(database) != expected:
        raise ValueError(f"State DB schema fingerprint differs from official version {expected['user_version']}")


def initialize(database: sqlite3.Connection) -> None:
    """Initialize an empty DB or upgrade an official schema; never repair drift."""
    history = _history()
    database.execute("PRAGMA foreign_keys = ON")
    version = database.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        if database.execute("SELECT 1 FROM sqlite_schema WHERE type='table' LIMIT 1").fetchone():
            raise ValueError("Unversioned nonempty DB requires explicit legacy recovery")
        database.executescript(BASELINE.read_text(encoding="utf-8"))
        version = MANIFEST["baseline"]["version"]
    current = next((step for step in history if step.get("version", step.get("to")) == version), None)
    if current is None:
        raise ValueError(f"Unsupported state DB schema version {version}")
    _verify(database, current)
    for migration in MANIFEST["migrations"]:
        if migration["from"] < version:
            continue
        database.executescript((DIRECTORY / migration["file"]).read_text(encoding="utf-8"))
        _verify(database, migration)
        version = migration["to"]


def render_snapshot() -> str:
    """Generate a deterministic SQL snapshot from a disposable in-memory DB."""
    with sqlite3.connect(":memory:") as database:
        initialize(database)
        expected = json.loads((ROOT / "schema-fingerprints.json").read_text())["databases"]["state.db"]
        if fingerprint(database) != expected:
            raise ValueError("SQL history differs from schema-fingerprints.json")
        rows = database.execute("""
            SELECT sql FROM sqlite_schema
            WHERE substr(name,1,7) <> 'sqlite_' AND type IN ('table','index','view','trigger')
            ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'view' THEN 2 ELSE 3 END,
                     name COLLATE BINARY
        """).fetchall()
        definitions = [re.sub(r"^CREATE (TABLE|INDEX|UNIQUE INDEX|VIEW|TRIGGER) ",
                              r"CREATE \1 IF NOT EXISTS ", row[0], count=1) + ";" for row in rows]
    header = ["-- GENERATED FILE. Do not edit directly.",
              "-- Source: lfw/schema/manifest.json, baseline and versioned migrations.",
              "-- Regenerate: npm run schema:generate",
              "PRAGMA foreign_keys = ON;", "BEGIN;"]
    return "\n\n".join([*header, *definitions, f"PRAGMA user_version = {LATEST_VERSION};", "COMMIT;"]) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed snapshot is stale")
    parser.add_argument("--output", type=Path, default=ROOT / "schema.sql")
    args = parser.parse_args()
    try:
        content = render_snapshot()
        if args.check:
            if not args.output.is_file() or args.output.read_text(encoding="utf-8") != content:
                raise ValueError("schema.sql is stale; run npm run schema:generate")
            print("State schema history, official fingerprint and generated snapshot match.")
        else:
            args.output.write_text(content, encoding="utf-8")
            print(f"Generated {args.output}")
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Schema check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
