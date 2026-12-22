import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.harness import auto_run, state_store
from src.harness.control_center.app import create_app


class AutoRunControlTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "state.db"
        self.client = self.enterContext(TestClient(create_app(self.database, project_root=self.root)))
        self.wi = state_store.create_ready_work_item(
            title="Control fixture", kind="verification", goal="Verify session control",
            next_action="Run verification", acceptance_criteria=["Verified"],
            actor="test", database_path=self.database,
        )["id"]
        self.session = auto_run.create_session(self.database, self.wi, "model", self.root)

    def url(self, action):
        return f"/api/auto-run/sessions/{self.session}/{action}"

    def reserve(self, kind="work"):
        with state_store._transaction(self.database) as db:
            item = auto_run._owned_ready_item(db, self.session, self.wi)
            request = auto_run._register_request(db, item, kind)
        auto_run.claim_request(self.database, request, self.wi, "thread", request, str(self.root))
        return request

    def open_run(self, request):
        return state_store.start_run(
            self.wi, intent="Verify control", recall_query="verify control",
            actor="test", auto_run_request_id=request, database_path=self.database,
        )

    def test_stop_blocks_next_turn_and_preserves_the_current_claimed_request(self):
        request = self.reserve()
        response = self.client.post(self.url("stop"))
        self.assertEqual(response.json()["status"], "pause_requested")
        run = self.open_run(request)
        state_store.finish_run(
            run["id"], run_status="succeeded", work_item_status="ready",
            summary="Finished current Run", reason="Verified", actor="test",
            next_action="Continue", database_path=self.database,
        )
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE auto_run_execution_requests SET status = 'closed' WHERE id = ?", (request,))
        with self.assertRaises(auto_run._StopRequested):
            auto_run._reserve_final_check(self.database, self.session, self.wi)
        with self.assertRaisesRegex(state_store.ConflictError, self.wi):
            auto_run.create_session(self.database, self.wi, "model", self.root)
        with state_store._transaction(self.database) as db:
            auto_run._pause_session(db, self.session, "Stopped after current Run at user request")
        with patch("src.harness.control_center.auto_run_api._launch_worker") as launch:
            self.assertEqual(self.client.post(self.url("resume")).status_code, 200)
            self.assertEqual(self.client.post(self.url("resume")).status_code, 409)
        launch.assert_called_once()

    def test_simultaneous_final_resume_reserves_only_one_request(self):
        request = self.reserve("final_check")
        run = self.open_run(request)
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE auto_run_execution_requests SET codex_pid = 123, codex_process_started_at = 'old'")
            stored = db.execute("SELECT * FROM auto_run_execution_requests").fetchone()
            auto_run._cancel_request(db, stored, "Verified process exit")
            auto_run._pause_session(db, self.session, "Interrupted")
        with patch.object(auto_run, "_process_status", return_value="exited"):
            detail = self.client.get(f"/api/auto-run/sessions/{self.session}").json()
            self.assertEqual(detail["resume_kind"], "final_check")
            with patch("src.harness.control_center.auto_run_api._launch_worker") as launch:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda _: self.client.post(self.url("resume-final-check/" + run["id"])), range(2)))
                self.assertEqual(sorted(r.status_code for r in results), [200, 409])
                launch.assert_called_once()
        with state_store._transaction(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM auto_run_execution_requests").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 1)

    def test_end_refuses_unknown_process_then_releases_assignment_after_exit(self):
        request = self.reserve()
        with state_store._transaction(self.database) as db:
            auto_run._pause_session(db, self.session, "interrupted")
        response = self.client.post(self.url("end"))
        self.assertEqual(response.status_code, 409)
        detail = self.client.get(f"/api/auto-run/sessions/{self.session}").json()
        self.assertEqual(detail["status"], "paused")
        self.assertIn("unknown", detail["pause_reason"])
        with patch.object(auto_run, "_process_status", return_value="exited"):
            self.assertEqual(self.client.post(self.url("end")).json()["status"], "cancelled")
        overview = self.client.get("/api/auto-run").json()
        self.assertIsNone(overview["work_items"][0]["assigned_session_id"])
        with state_store._transaction(self.database) as db:
            self.assertEqual(db.execute("SELECT status FROM auto_run_execution_requests WHERE id = ?", (request,)).fetchone()[0], "cancelled")

    def test_dead_worker_can_be_recovered_after_console_restart(self):
        request = self.reserve()
        with patch.object(auto_run, "_process_status", return_value="exited"):
            auto_run.reconcile_worker_exit(self.database, self.session)
        with state_store._transaction(self.database) as db:
            status = db.execute("SELECT status FROM auto_run_sessions WHERE id = ?", (self.session,)).fetchone()[0]
            previous = db.execute("SELECT status FROM auto_run_execution_requests WHERE id = ?", (request,)).fetchone()[0]
        self.assertEqual(status, "paused")
        self.assertEqual(previous, "claimed")
        with patch.object(auto_run, "_process_status", return_value="exited"):
            with patch("src.harness.control_center.auto_run_api._launch_worker"):
                self.assertEqual(self.client.post(self.url("resume")).status_code, 200)
        with state_store._transaction(self.database) as db:
            self.assertEqual(db.execute("SELECT status FROM auto_run_execution_requests WHERE id = ?", (request,)).fetchone()[0], "cancelled")
