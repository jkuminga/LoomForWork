import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.harness import auto_run, state_store


class AutoRunOrderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "state.db"
        state_store.initialize_database(self.db)
        self.a, self.b = [
            state_store.create_ready_work_item(
                title=title, kind="verification", goal="Verify order",
                next_action="Run verification", acceptance_criteria=["Verified"],
                actor="test", database_path=self.db,
            )["id"]
            for title in ("first", "second")
        ]

    def create(self, items):
        return auto_run.create_ordered_session(self.db, items, self.root)

    def test_console_trust_uses_flag_for_worktree_inside_git_directory(self):
        database = self.root / ".git" / "harness-data" / "state.db"
        state_store.initialize_database(database)
        wi = state_store.create_ready_work_item(
            title="Trust", kind="verification", goal="Verify trust",
            next_action="Verify", acceptance_criteria=["Verified"],
            actor="test", database_path=database,
        )["id"]
        session = auto_run.queue_session(database, [(wi, "model")], self.root)
        worktree = database.parent / "auto-run" / "worktrees" / session
        hook = worktree / "lfw/src/harness/hooks/user_prompt_submit.py"
        hook.parent.mkdir(parents=True)
        hook.write_text("auto_run.claim_request(")
        with patch.dict("os.environ", {"HARNESS_AUTO_RUN_CODEX_ARGS": "[]"}):
            args = auto_run._console_codex_args(database, session)
        self.assertEqual(args.count("--trust"), 1)
        self.assertFalse(any(arg.startswith("projects.") for arg in args))
        with patch.dict("os.environ", {"HARNESS_AUTO_RUN_CODEX_ARGS": '["--trust"]'}):
            self.assertEqual(auto_run._console_codex_args(database, session).count("--trust"), 1)

    def test_saved_reasoning_effort_is_passed_to_codex(self):
        session = auto_run.queue_session(
            self.db, [(self.a, "gpt-6.2-sol")], self.root,
            reasoning_efforts={self.a: "high"},
        )
        auto_run._claim_queued_session(self.db, session)
        with (
            patch.object(auto_run, "_check_branch"),
            patch.object(auto_run, "_clean_base", return_value="base"),
            patch.object(auto_run.subprocess, "Popen", side_effect=OSError("mock launch")) as launch,
        ):
            with self.assertRaisesRegex(OSError, "mock launch"):
                auto_run.run_turn(self.db, session, self.a)
        command = launch.call_args.args[0]
        self.assertIn('model_reasoning_effort="high"', command)
        self.assertEqual(command[-1], f"a/ {self.a}")
        with state_store._transaction(self.db) as db:
            self.assertEqual(db.execute(
                "SELECT reasoning_effort FROM auto_run_session_items WHERE session_id = ?", (session,),
            ).fetchone()[0], "high")

    def test_registration_is_ordered_and_rejects_overlapping_active_assignments(self):
        with self.assertRaisesRegex(state_store.ConflictError, "Duplicate WorkItem"):
            self.create([(self.a, "model-a"), (self.a, "model-b")])
        with self.assertRaisesRegex(state_store.ConflictError, "unassigned ready WorkItem"):
            self.create([(self.a, "model-a"), ("missing", "model-b")])
        session = self.create([(self.b, "model-b"), (self.a, "model-a")])
        with state_store._transaction(self.db) as db:
            auto_run._pause_session(db, session, "waiting")
        with self.assertRaisesRegex(state_store.ConflictError, self.a):
            self.create([(self.a, "model-a")])
        with state_store._transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM auto_run_sessions").fetchone()[0], 1)
            rows = db.execute(
                "SELECT sort_order, work_item_id, model, status, base_head FROM auto_run_session_items ORDER BY sort_order",
            )
            self.assertEqual(
                [tuple(row) for row in rows],
                [(1, self.b, "model-b", "pending", None), (2, self.a, "model-a", "pending", None)],
            )

    def test_only_the_first_unfinished_item_is_eligible_for_requests_and_resume(self):
        session = self.create([(self.a, "model-a"), (self.b, "model-b")])
        with state_store._transaction(self.db) as db:
            self.assertEqual(auto_run._owned_ready_item(db, session, self.a)["work_item_id"], self.a)
            with self.assertRaises(state_store.NotFoundError):
                auto_run._owned_ready_item(db, session, self.b)
            db.execute(
                "UPDATE auto_run_session_items SET status = 'completed' WHERE session_id = ? AND work_item_id = ?",
                (session, self.a),
            )
            auto_run._pause_session(db, session, "stopped between items")
        self.assertEqual(auto_run.resume_session(self.db, session), self.b)
        with state_store._transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM auto_run_execution_requests").fetchone()[0], 0)

    def test_manual_picker_and_start_reject_assigned_items_until_session_ends(self):
        session = self.create([(self.a, "model-a")])
        self.assertEqual([item["id"] for item in state_store.list_selectable_work_items(database_path=self.db)], [self.b])
        with self.assertRaisesRegex(state_store.ConflictError, "assigned to an active auto-run session"):
            state_store.start_run(self.a, intent="Manual", recall_query="manual", actor="test", database_path=self.db)
        with state_store._transaction(self.db) as db:
            auto_run._pause_session(db, session, None)
        auto_run.end_session(self.db, session)
        self.assertIn(self.a, [item["id"] for item in state_store.list_selectable_work_items(database_path=self.db)])
        run = state_store.start_run(self.a, intent="Manual", recall_query="manual", actor="test", database_path=self.db)
        self.assertEqual(run["status"], "running")

    def test_ordinary_runs_continue_until_completion_and_reset_no_progress_on_change(self):
        with (
            patch.object(auto_run, "_progress_snapshot", side_effect=["a", "a", "a", "b", "b", "b", "b"]),
            patch.object(auto_run, "run_turn", return_value={"run_id": "run"}) as run,
            patch.object(auto_run, "_reserve_final_check", side_effect=[None, None, None, "review"]),
        ):
            result = auto_run._run_until_final_check(
                self.db, "session", self.a, codex_args=(), reserved=None, turn_limit=None,
            )
        self.assertEqual(result, "review")
        self.assertEqual(run.call_count, 4)

    def test_two_unchanged_runs_stop_without_opening_a_third(self):
        with (
            patch.object(auto_run, "_progress_snapshot", return_value="same"),
            patch.object(auto_run, "run_turn", return_value={"run_id": "run"}) as run,
            patch.object(auto_run, "_reserve_final_check", return_value=None),
            self.assertRaisesRegex(state_store.ConflictError, "No progress in two consecutive Runs"),
        ):
            auto_run._run_until_final_check(
                self.db, "session", self.a, codex_args=(), reserved=None, turn_limit=None,
            )
        self.assertEqual(run.call_count, 2)

    def test_auto_run_cannot_start_until_prior_tool_records_are_reviewed(self):
        previous = state_store.start_run(
            self.a, intent="Previous", recall_query="test recovery", actor="test", database_path=self.db,
        )
        state_store.record_run_tool_event(
            previous["id"], tool_use_id="prior-tool", tool_name="bash", tool_family="bash",
            status="succeeded", exit_code=0, input_summary="check", result_summary="passed",
            database_path=self.db,
        )
        state_store.finish_run(
            previous["id"], run_status="interrupted", work_item_status="ready",
            summary="Interrupted", termination_reason="Stopped", reason="Stopped",
            actor="test", next_action="Recover prior records", database_path=self.db,
        )
        session = self.create([(self.a, "model-a")])
        with state_store._transaction(self.db) as db:
            item = auto_run._owned_ready_item(db, session, self.a)
            request = auto_run._register_request(db, item, "work")
        auto_run.claim_request(self.db, request, self.a, "thread", "turn", str(self.root))
        with self.assertRaisesRegex(state_store.ConflictError, "Recover unreviewed tool events"):
            state_store.start_run(
                self.a, intent="Continue", recall_query="test recovery", actor="test",
                auto_run_request_id=request, database_path=self.db,
            )
        state_store.pause_auto_run_before_work(self.a, request, "Prior event needs review", database_path=self.db)
        with state_store._transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
            self.assertIn("Prior event needs review", db.execute(
                "SELECT pause_reason FROM auto_run_sessions WHERE id = ?", (session,),
            ).fetchone()[0])
