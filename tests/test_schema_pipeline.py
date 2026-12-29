"""Fresh installs and upgrades must replay the same frozen SQL history."""

import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.harness import schema_history, state_store


class SchemaPipelineTests(unittest.TestCase):
    def test_released_v1_and_v2_fingerprints_remain_frozen(self):
        with sqlite3.connect(":memory:") as database:
            database.executescript(schema_history.BASELINE.read_text())
            self.assertEqual(schema_history.fingerprint(database), {
                "user_version": 1, "sha256": "d4bd3380d79ec15ce4eafae36445f5c94b18faf020d8e315a835d7d8f26092a0"})
            database.executescript((schema_history.DIRECTORY / "migrations/001-to-002.sql").read_text())
            self.assertEqual(schema_history.fingerprint(database), {
                "user_version": 2, "sha256": "2b22da5d5fe932661dc3e69a6bac88253accfd04fce503a996d3d784a534a05b"})

    def test_fresh_and_v1_upgrade_match_latest_and_preserve_data(self):
        with sqlite3.connect(":memory:") as fresh, sqlite3.connect(":memory:") as old:
            schema_history.initialize(fresh)
            old.executescript(schema_history.BASELINE.read_text())
            old.execute("INSERT INTO features(id,title,goal,created_at,updated_at) VALUES('F-test','기존 기능','기존 목표','now','now')")
            old.execute("INSERT INTO work_items(id,feature_id,title,kind,goal,status,next_action,created_at,updated_at) VALUES('WI-test','F-test','기존 WI','verification','보존','ready','검사','now','now')")
            old.execute("INSERT INTO runs(id,work_item_id,started_at) VALUES('RUN-test','WI-test','now')")
            old.execute("INSERT INTO memory_candidates(id,run_id,proposed_type,title,content,created_at) VALUES('MEMC-test','RUN-test','project','기억','내용','now')")
            old.execute("INSERT INTO acceptance_criteria(id,work_item_id,description,sort_order) VALUES('AC-test','WI-test','완료 조건',1)")
            old.execute("INSERT INTO run_tool_events(id,tool_use_id,run_id,run_seq,tool_name,tool_family,status,input_summary,result_summary,created_at) VALUES('EVT-test','tool-test','RUN-test',1,'exec','bash','succeeded','검사','통과','now')")
            old.execute("INSERT INTO artifacts(id,run_id,source_event_id,kind,summary,created_at) VALUES('ART-test','RUN-test','EVT-test','report','검증 근거','now')")
            old.execute("INSERT INTO criterion_evidence(criterion_id,artifact_id,note,created_at) VALUES('AC-test','ART-test','연결','now')")
            old.execute("INSERT INTO state_events(entity_type,entity_id,event_type,actor,created_at) VALUES('work_item','WI-test','created','test','now')")
            old.execute("INSERT INTO work_item_memos(id,work_item_id,title,content,kind,sort_order,created_at,updated_at) VALUES('MEMO-test','WI-test','메모','보존','general',0,'now','now')")
            old.commit()
            tables = [row[0] for row in old.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            before = {name: old.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}
            schema_history.initialize(old)
            self.assertEqual(schema_history.fingerprint(old), schema_history.fingerprint(fresh))
            official = json.loads((schema_history.ROOT / "schema-fingerprints.json").read_text())["databases"]["state.db"]
            self.assertEqual(schema_history.fingerprint(old), official)
            for name, rows in before.items():
                self.assertEqual(old.execute(f'SELECT * FROM "{name}"').fetchall(), rows)
            self.assertEqual(old.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(old.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_snapshot_replays_exact_structure_and_is_deterministic(self):
        sql = schema_history.render_snapshot()
        self.assertEqual(sql, schema_history.render_snapshot())
        self.assertEqual(sql, state_store.SCHEMA_PATH.read_text())
        with sqlite3.connect(":memory:") as replay, sqlite3.connect(":memory:") as fresh:
            replay.executescript(sql)
            schema_history.initialize(fresh)
            self.assertEqual(schema_history.fingerprint(replay), schema_history.fingerprint(fresh))

    def test_runtime_initialization_does_not_read_generated_snapshot(self):
        from unittest.mock import patch
        original = Path.read_text

        def guarded(path, *args, **kwargs):
            if path.resolve() == state_store.SCHEMA_PATH.resolve():
                raise AssertionError("Runtime must not read generated schema.sql")
            return original(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "read_text", guarded):
            path = Path(directory) / "state.db"
            state_store.initialize_database(path)
            with sqlite3.connect(path) as database:
                before = schema_history.fingerprint(database)
            state_store.initialize_database(path)
            with sqlite3.connect(path) as database:
                self.assertEqual(schema_history.fingerprint(database), before)

    def test_check_rejects_stale_snapshot_without_changing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schema.sql"
            path.write_text("-- stale\n")
            command = ["python3", str(schema_history.ROOT / "bin/harness-schema"), "--check", "--output", str(path)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("schema:generate", result.stderr)
            self.assertEqual(path.read_text(), "-- stale\n")

    def test_unknown_or_modified_database_is_rejected(self):
        with sqlite3.connect(":memory:") as database:
            database.executescript(schema_history.BASELINE.read_text())
            database.execute("ALTER TABLE features ADD COLUMN unexpected TEXT")
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                schema_history.initialize(database)
            self.assertEqual(database.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_missing_migration_step_is_rejected(self):
        from unittest.mock import patch
        altered = json.loads(json.dumps(schema_history.MANIFEST))
        altered["migrations"][0]["to"] = 3
        with patch.object(schema_history, "MANIFEST", altered), sqlite3.connect(":memory:") as database:
            with self.assertRaisesRegex(ValueError, "contiguous"):
                schema_history.initialize(database)

    def test_future_version_replays_multiple_steps_for_fresh_and_old_databases(self):
        from unittest.mock import patch
        import shutil

        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "schema"
            shutil.copytree(schema_history.DIRECTORY, history)
            next_version = schema_history.LATEST_VERSION + 1
            next_file = f"migrations/{next_version-1:03d}-to-{next_version:03d}.sql"
            next_sql = f"BEGIN; ALTER TABLE features ADD COLUMN future_value TEXT DEFAULT 'kept'; PRAGMA user_version={next_version}; COMMIT;"
            (history / next_file).write_text(next_sql)
            with sqlite3.connect(":memory:") as scratch:
                schema_history.initialize(scratch)
                scratch.executescript(next_sql)
                digest = schema_history.fingerprint(scratch)["sha256"]
            manifest = json.loads(json.dumps(schema_history.MANIFEST))
            manifest["migrations"].append({"from": next_version - 1, "to": next_version, "file": next_file, "sha256": digest})
            with patch.object(schema_history, "MANIFEST", manifest), patch.object(schema_history, "DIRECTORY", history), \
                    patch.object(schema_history, "BASELINE", history / "baseline-v1.sql"), \
                    sqlite3.connect(":memory:") as fresh, sqlite3.connect(":memory:") as old:
                old.executescript(schema_history.BASELINE.read_text())
                old.execute("INSERT INTO features(id,title,goal,created_at,updated_at) VALUES('F-future','title','goal','now','now')")
                old.commit()
                schema_history.initialize(fresh)
                schema_history.initialize(old)
                self.assertEqual(schema_history.fingerprint(old), schema_history.fingerprint(fresh))
                self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], next_version)
                self.assertEqual(old.execute("SELECT title,future_value FROM features").fetchone(), ("title", "kept"))


if __name__ == "__main__":
    unittest.main()
