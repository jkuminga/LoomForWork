import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.harness import auto_run, state_store


class AutoRunRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "state.db"
        state_store.initialize_database(self.db)
        item = state_store.create_ready_work_item(
            title="Recovery", kind="verification", goal="Verify recovery",
            next_action="Resume the Run", acceptance_criteria=["Run recovered"],
            actor="test", database_path=self.db,
        )
        self.wi = item["id"]
        self.session = auto_run.create_session(self.db, self.wi, "test-model", self.root)
        with state_store._transaction(self.db) as db:
            db.execute(
                """
                INSERT INTO auto_run_execution_requests
                  (id, session_id, work_item_id, kind, status, created_at)
                VALUES ('previous-request', ?, ?, 'work', 'pending', ?)
                """,
                (self.session, self.wi, state_store._utc_now()),
            )
            auto_run._pause_session(db, self.session, None)

    def test_pending_request_without_process_identity_prevents_resume(self):
        with self.assertRaisesRegex(state_store.ConflictError, "Codex process is unknown"):
            auto_run.resume_session(self.db, self.session)
        with state_store._transaction(self.db) as db:
            session = db.execute("SELECT status, pause_reason FROM auto_run_sessions").fetchone()
            request = db.execute("SELECT status, run_id FROM auto_run_execution_requests").fetchone()
            self.assertEqual(session["status"], "paused")
            self.assertIn("Codex process is unknown", session["pause_reason"])
            self.assertEqual(tuple(request), ("pending", None))

    def test_reused_pid_cancels_request_without_interrupting_unrelated_run(self):
        # Simulate a historical assignment conflict from before manual starts were guarded.
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_sessions SET status = 'cancelled' WHERE id = ?", (self.session,))
        unrelated_run = state_store.start_run(
            self.wi, intent="Manual work", recall_query="manual work",
            actor="test", database_path=self.db,
        )
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_sessions SET status = 'paused' WHERE id = ?", (self.session,))
            db.execute(
                "UPDATE auto_run_execution_requests SET codex_pid = ?, codex_process_started_at = ?",
                (999, "old-start"),
            )
        with (
            patch.object(auto_run, "_worker_identity", return_value=(100, "worker-start")),
            patch.object(auto_run, "_process_start", return_value=("S", "reused-pid-start")),
            self.assertRaisesRegex(state_store.ConflictError, "WorkItem is not ready"),
        ):
            auto_run.resume_session(self.db, self.session)
        with state_store._transaction(self.db) as db:
            self.assertEqual(
                tuple(db.execute("SELECT id, status FROM runs").fetchone()),
                (unrelated_run["id"], "running"),
            )
            self.assertEqual(
                db.execute("SELECT status FROM auto_run_execution_requests").fetchone()[0],
                "cancelled",
            )

    def test_exited_codex_keeps_the_run_result_already_saved_by_work_finish(self):
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_sessions SET status = 'running'")
            db.execute(
                """
                UPDATE auto_run_execution_requests SET status = 'claimed',
                  codex_pid = 999, codex_process_started_at = 'old-start'
                """
            )
        run = state_store.start_run(
            self.wi, intent="Complete a Run", recall_query="finish demo",
            actor="test", auto_run_request_id="previous-request", database_path=self.db,
        )
        finished = state_store.finish_run(
            run["id"], run_status="succeeded", work_item_status="ready",
            summary="Completed before worker closeout", actor="test", reason="Completed",
            next_action="Resume the Run", database_path=self.db,
        )
        with state_store._transaction(self.db) as db:
            auto_run._pause_session(db, self.session, None)
        with patch.object(auto_run, "_process_status", return_value="exited"):
            self.assertEqual(auto_run.resume_session(self.db, self.session), self.wi)
        with state_store._transaction(self.db) as db:
            self.assertEqual(dict(db.execute("SELECT * FROM runs").fetchone()), finished["run"])
            self.assertEqual(
                db.execute("SELECT status FROM auto_run_execution_requests").fetchone()[0],
                "cancelled",
            )
