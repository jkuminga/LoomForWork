import tempfile
import unittest
from pathlib import Path

from src.harness import auto_run, state_store


class AutoRunDraftTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = root / "state.db"
        self.root = root
        state_store.initialize_database(self.database)
        self.wi = self.create_draft("Draft A")
        self.other = self.create_draft("Draft B")

    def create_draft(self, title):
        return state_store.create_draft_work_item(
            title=title, kind="verification", goal="Verify a test file",
            actor="test", database_path=self.database,
        )["id"]

    def assign(self, wi):
        session = auto_run.create_session(self.database, wi, "test-model", self.root)
        with state_store._transaction(self.database) as db:
            item = auto_run._owned_ready_item(db, session, wi, allow_draft=True)
            request = auto_run._register_request(db, item, "work")
        auto_run.claim_request(self.database, request, wi, "thread-" + wi, "turn", str(self.root))
        return session, request

    def refine(self, wi, request=None):
        return state_store.refine_draft_work_item(
            wi, priority="normal", next_action="Create test file",
            acceptance_criteria=["File exists"], actor="test",
            auto_run_request_id=request, database_path=self.database,
        )

    def test_refinement_requires_the_current_assignment_and_keeps_same_request_for_run(self):
        session, request = self.assign(self.wi)
        _, other_request = self.assign(self.other)
        with self.assertRaises(state_store.ConflictError):
            self.refine(self.wi, other_request)
        with self.assertRaises(state_store.ConflictError):
            self.refine(self.wi)
        with self.assertRaisesRegex(state_store.ConflictError, self.wi):
            auto_run.create_session(self.database, self.wi, "another-model", self.root)
        self.assertEqual(self.refine(self.wi, request)["status"], "ready")
        run = state_store.start_run(
            self.wi, intent="Create file", recall_query="test file", actor="test",
            auto_run_request_id=request, database_path=self.database,
        )
        with state_store._transaction(self.database) as db:
            linked = db.execute("SELECT run_id FROM auto_run_execution_requests WHERE id = ?", (request,)).fetchone()[0]
            self.assertEqual(linked, run["id"])

    def test_pre_run_pause_keeps_draft_and_prevents_refinement_or_start(self):
        session, request = self.assign(self.wi)
        state_store.pause_auto_run_before_work(
            self.wi, request, "User must choose the color", database_path=self.database,
        )
        with self.assertRaises(state_store.ConflictError):
            self.refine(self.wi, request)
        with state_store._transaction(self.database) as db:
            self.assertIn("User must choose", db.execute(
                "SELECT pause_reason FROM auto_run_sessions WHERE id = ?", (session,),
            ).fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(self.refine(self.other)["status"], "ready")
