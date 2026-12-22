import tempfile
import unittest
from pathlib import Path

from src.harness import auto_run, state_store


class FinalCheckTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = root / "state.db"
        state_store.initialize_database(self.database)
        item = state_store.create_ready_work_item(
            title="Verify", kind="verification", goal="Check the stored proof",
            next_action="Review the proof", acceptance_criteria=["Proof matches"],
            actor="test", database_path=self.database,
        )
        self.wi = item["id"]
        self.session = auto_run.create_session(self.database, self.wi, "test-model", root)
        with state_store._transaction(self.database) as db:
            entry = auto_run._owned_ready_item(db, self.session, self.wi)
            work_request = auto_run._register_request(db, entry, "work")
            db.execute("UPDATE auto_run_execution_requests SET status = 'claimed' WHERE id = ?", (work_request,))
        work_run = self.start(work_request)
        self.finish(work_run["id"])
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE auto_run_execution_requests SET status = 'closed' WHERE id = ?", (work_request,))
            criterion_id = db.execute(
                "SELECT id FROM acceptance_criteria WHERE work_item_id = ?", (self.wi,),
            ).fetchone()[0]
        state_store.waive_criterion(
            criterion_id, actor="test", reason="No artifact required for this fixture",
            database_path=self.database,
        )

    def start(self, request_id):
        return state_store.start_run(
            self.wi, intent="Run verification", recall_query="verification proof",
            actor="test", auto_run_request_id=request_id, database_path=self.database,
        )

    def finish(self, run_id, **kwargs):
        return state_store.finish_run(
            run_id, run_status="succeeded", work_item_status="ready",
            summary="Verified", reason="Proof matches", actor="test", next_action="Review the proof",
            database_path=self.database, **kwargs,
        )

    def test_review_reservation_and_approval(self):
        request_id = auto_run._reserve_final_check(self.database, self.session, self.wi)
        self.assertIsNotNone(request_id)
        self.assertIsNone(auto_run._reserve_final_check(self.database, self.session, self.wi))
        with state_store._transaction(self.database) as db:
            row = db.execute(
                "SELECT kind, status, run_id FROM auto_run_execution_requests WHERE id = ?",
                (request_id,),
            ).fetchone()
            self.assertEqual(tuple(row), ("final_check", "pending", None))
            db.execute("UPDATE auto_run_execution_requests SET status = 'claimed' WHERE id = ?", (request_id,))
        review = self.start(request_id)
        with state_store._transaction(self.database) as db:
            latest = db.execute("SELECT final_check_run_id FROM auto_run_session_items").fetchone()
            linked = db.execute("SELECT run_id FROM auto_run_execution_requests WHERE id = ?", (request_id,)).fetchone()
            self.assertEqual(latest[0], linked[0])
            self.assertEqual(linked[0], review["id"])
        with self.assertRaisesRegex(state_store.ConflictError, "explicit approval"):
            self.finish(review["id"])
        self.finish(review["id"], final_check_approved=True)

    def test_cancelled_review_without_run_is_replaceable(self):
        request_id = auto_run._reserve_final_check(self.database, self.session, self.wi)
        with state_store._transaction(self.database) as db:
            request = db.execute("SELECT * FROM auto_run_execution_requests WHERE id = ?", (request_id,)).fetchone()
            auto_run._cancel_request(db, request, "Verified process exit")
            auto_run._pause_session(db, self.session, "Verified process exit")
        self.assertEqual(auto_run.resume_session(self.database, self.session), self.wi)
        replacement = auto_run._reserve_final_check(self.database, self.session, self.wi)
        self.assertIsNotNone(replacement)
        self.assertNotEqual(request_id, replacement)
        self.assertIsNone(auto_run._reserve_final_check(self.database, self.session, self.wi))
