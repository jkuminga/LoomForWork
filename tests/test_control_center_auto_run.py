import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from src.harness import auto_run, state_store
from src.harness.control_center.app import create_app
from src.harness.control_center.auto_run_api import _live_activity, _notify_interruption


class ControlCenterAutoRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "state.db"
        self.client = self.enterContext(TestClient(create_app(self.database, project_root=self.root)))
        self.wi = state_store.create_ready_work_item(
            title="Console fixture", kind="verification", goal="Verify the console",
            next_action="Start in console", acceptance_criteria=["Started"],
            actor="test", database_path=self.database,
        )["id"]
        self.payload = {"items": [{"work_item_id": self.wi, "model": "test-model"}]}

    def test_concurrent_start_saves_and_launches_one_session(self):
        barrier = Barrier(2)
        self.payload["name"] = "  인증 기능 개선  "

        def start(_):
            barrier.wait()
            return self.client.post("/api/auto-run/sessions", json=self.payload)

        with patch("src.harness.control_center.auto_run_api._launch_worker") as launch:
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = sorted(pool.map(start, range(2)), key=lambda response: response.status_code)
        success, conflict = responses
        self.assertEqual([success.status_code, conflict.status_code], [201, 409])
        session = success.json()
        self.assertEqual(session["status"], "queued")
        self.assertEqual(session["name"], "인증 기능 개선")
        self.assertIn(self.wi, conflict.json()["error"]["message"])
        launch.assert_called_once_with(self.database.resolve(), session["id"], self.root / "memorygraph.db")
        overview = self.client.get("/api/auto-run").json()
        self.assertEqual(len(overview["sessions"]), 1)
        self.assertEqual(overview["sessions"][0]["name"], "인증 기능 개선")
        self.assertEqual(overview["sessions"][0]["total_wi_count"], 1)
        self.assertEqual(overview["sessions"][0]["completed_wi_count"], 0)
        self.assertEqual([item["work_item_id"] for item in overview["sessions"][0]["timeline_items"]], [self.wi])
        self.assertEqual(self.client.get(f"/api/auto-run/sessions/{session['id']}").json()["name"], "인증 기능 개선")
        self.assertEqual(overview["work_items"][0]["assigned_session_id"], session["id"])
        with self.assertRaisesRegex(state_store.ConflictError, "require --start-session"):
            auto_run.resume_session(self.database, session["id"])
        self.assertEqual(auto_run._claim_queued_session(self.database, session["id"]), self.wi)
        with self.assertRaises(state_store.ConflictError):
            auto_run._claim_queued_session(self.database, session["id"])

    def test_overview_card_preview_counts_completed_and_limits_ordered_wis(self):
        wis = [self.wi] + [state_store.create_ready_work_item(
            title=f"Work {number}", kind="verification", goal=f"Goal {number}",
            next_action="Verify", acceptance_criteria=["Verified"], actor="test", database_path=self.database,
        )["id"] for number in range(1, 5)]
        session = auto_run.create_ordered_session(self.database, [(wi, "test-model") for wi in wis], self.root)
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE auto_run_session_items SET status = 'completed' WHERE session_id = ? AND sort_order = 1", (session,))
            db.execute("UPDATE auto_run_session_items SET status = 'running' WHERE session_id = ? AND sort_order = 2", (session,))
            item = auto_run._owned_ready_item(db, session, wis[1])
            auto_run._register_request(db, item, "final_check")
        card = self.client.get("/api/auto-run").json()["sessions"][0]
        self.assertEqual((card["completed_wi_count"], card["total_wi_count"]), (1, 5))
        self.assertEqual([item["work_item_id"] for item in card["timeline_items"]], wis[1:4])
        self.assertEqual(card["timeline_items"][0]["request_kind"], "final_check")
        self.assertEqual(card["timeline_items"][0]["goal"], "Goal 1")
        self.assertIsNone(card["elapsed_until"])

    def test_ready_and_draft_can_be_queued_in_one_ordered_session(self):
        draft = state_store.create_draft_work_item(
            title="Draft fixture", kind="verification", goal="Verify draft availability",
            actor="test", database_path=self.database,
        )["id"]
        overview = self.client.get("/api/auto-run").json()
        available = {item["id"]: item for item in overview["work_items"]}
        self.assertTrue(available[draft]["is_draft"])
        self.assertFalse(available[self.wi]["is_draft"])
        payload = {"items": [
            {"work_item_id": draft, "model": "test-model"},
            {"work_item_id": self.wi, "model": "test-model"},
        ]}
        with patch("src.harness.control_center.auto_run_api._launch_worker") as launch:
            response = self.client.post("/api/auto-run/sessions", json=payload)
            duplicate = self.client.post("/api/auto-run/sessions", json={"items": payload["items"][:1]})
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["name"])
        self.assertEqual(duplicate.status_code, 409)
        launch.assert_called_once()
        self.assertEqual([i["work_item_id"] for i in response.json()["items"]], [draft, self.wi])
        self.assertEqual(state_store.get_work_item_context(draft, database_path=self.database)["work_item"]["status"], "backlog")

    def test_spawn_failure_is_persisted_and_worker_receives_only_session_id(self):
        with patch("src.harness.control_center.auto_run_api.subprocess.Popen", side_effect=FileNotFoundError("worker missing")) as spawn:
            response = self.client.post("/api/auto-run/sessions", json=self.payload)
        self.assertEqual(response.status_code, 201)
        session = response.json()
        self.assertEqual(session["status"], "paused")
        self.assertIn("worker missing", session["pause_reason"])
        self.assertIn("워커를 시작하지 못했습니다", session["pause_message"])
        args, kwargs = spawn.call_args
        self.assertEqual(args[0][1:], ["-m", "src.harness.auto_run", "--start-session", session["id"]])
        self.assertEqual(kwargs["env"]["HARNESS_STATE_DB"], str(self.database.resolve()))
        self.assertEqual(self.client.get(f"/api/auto-run/sessions/{session['id']}").json(), session)

    def test_unclaimed_codex_turn_shows_hook_guidance_and_preserves_request_id(self):
        session_id = auto_run.create_session(self.database, self.wi, "test-model", self.root)
        child = MagicMock()
        child.__enter__.return_value = child
        child.pid = 1234
        child.stdout = iter(['{"type":"thread.started","thread_id":"test-thread"}\n'])
        child.wait.return_value = 0
        child.poll.return_value = 0
        with (
            patch.object(auto_run, "_check_branch"),
            patch.object(auto_run, "_clean_base", return_value=None),
            patch.object(auto_run, "_process_start", return_value=("S", "test-start")),
            patch.object(auto_run.subprocess, "Popen", return_value=child),
            self.assertRaisesRegex(state_store.ConflictError, "UPS did not claim"),
        ):
            auto_run.run_turn(self.database, session_id, self.wi)
        session = self.client.get(f"/api/auto-run/sessions/{session_id}").json()
        self.assertEqual(session["status"], "paused")
        self.assertIn("/hooks", session["pause_message"])
        with state_store._transaction(self.database) as db:
            request = db.execute("SELECT * FROM auto_run_execution_requests").fetchone()
            self.assertEqual(request["status"], "cancelled")
            self.assertIsNone(request["claimed_at"])
            self.assertIsNone(request["run_id"])
            self.assertEqual(request["codex_pid"], 1234)
            self.assertIn(request["id"], session["pause_reason"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_pause_guidance_distinguishes_process_and_git_errors(self):
        session_id = auto_run.create_session(self.database, self.wi, "test-model", self.root)
        for reason, message in (
            ("Cannot resume: previous Codex process is alive (request req)", "이전 작업이 실행 중"),
            ("Cannot resume: previous Codex process is unknown (request req)", "종료 여부를 확인할 수 없습니다"),
            ("Worktree contents changed during or after the final check", "Git 작업에 실패했습니다"),
            ("Codex start failed (missing executable, request req)", "Codex를 시작하지 못했습니다"),
        ):
            with self.subTest(reason=reason):
                with state_store._transaction(self.database) as db:
                    auto_run._pause_session(db, session_id, reason)
                session = self.client.get(f"/api/auto-run/sessions/{session_id}").json()
                self.assertEqual(session["pause_reason"], reason)
                self.assertIn(message, session["pause_message"])

    def test_interruption_alert_deduplicates_tabs_and_rearms_after_resume(self):
        session_id = auto_run.create_session(self.database, self.wi, "test-model", self.root)
        path = f"/api/auto-run/sessions/{session_id}"

        def snapshot():
            session = self.client.get(path).json()
            return {key: session[key] for key in ("status", "updated_at")}

        with state_store._transaction(self.database) as db:
            auto_run._pause_session(db, session_id, "Stopped after current Run")
        first = snapshot()
        with patch("src.harness.control_center.auto_run_api._notify_interruption", return_value=True) as notify:
            # Polling GETs have no notification side effects.
            self.client.get("/api/auto-run")
            self.client.get(path)
            notify.assert_not_called()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: self.client.post(path + "/interruption-notification", json=first).json(), range(2)))
            self.assertEqual(sum(result["notified"] for result in results), 1)
            notify.assert_called_once()
            with patch("src.harness.control_center.auto_run_api._launch_worker"):
                self.assertEqual(self.client.post(path + "/resume").status_code, 200)
            self.assertFalse(self.client.post(path + "/interruption-notification", json=first).json()["notified"])
            with state_store._transaction(self.database) as db:
                auto_run._pause_session(db, session_id, "Codex start failed")
            self.assertTrue(self.client.post(path + "/interruption-notification", json=snapshot()).json()["notified"])
            self.assertEqual(notify.call_count, 2)
            self.assertEqual(self.client.post(path + "/end").status_code, 200)
            self.assertTrue(self.client.post(path + "/interruption-notification", json=snapshot()).json()["notified"])
            self.assertEqual(notify.call_count, 3)

    def test_interruption_alert_rejects_stale_foreign_and_missing_sessions(self):
        session_id = auto_run.create_session(self.database, self.wi, "test-model", self.root)
        path = f"/api/auto-run/sessions/{session_id}/interruption-notification"
        payload = {"status": "paused", "updated_at": "outdated"}
        with patch("src.harness.control_center.auto_run_api._notify_interruption") as notify:
            self.assertFalse(self.client.post(path, json=payload).json()["notified"])
            self.assertEqual(self.client.post(path, json=payload, headers={"Origin": "https://other.example"}).status_code, 403)
            self.assertEqual(self.client.post("/api/auto-run/sessions/missing/interruption-notification", json=payload).status_code, 404)
            notify.assert_not_called()

    def test_interruption_alert_failure_preserves_session_and_does_not_retry_on_poll(self):
        session_id = auto_run.create_session(self.database, self.wi, "test-model", self.root)
        with state_store._transaction(self.database) as db:
            auto_run._pause_session(db, session_id, "Codex start failed")
        path = f"/api/auto-run/sessions/{session_id}"
        session = self.client.get(path).json()
        payload = {key: session[key] for key in ("status", "updated_at")}
        with patch("src.harness.control_center.auto_run_api._notify_interruption", return_value=False) as notify:
            for _ in range(2):
                response = self.client.post(path + "/interruption-notification", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["notified"])
            notify.assert_called_once()
        self.assertEqual(self.client.get(path).json()["pause_reason"], "Codex start failed")


class InterruptionNotificationTests(unittest.TestCase):
    def test_macos_uses_applescript_notification_and_fixed_sound(self):
        with patch("src.harness.control_center.auto_run_api.sys.platform", "darwin"), patch(
            "src.harness.control_center.auto_run_api.subprocess.run", return_value=MagicMock(returncode=0),
        ) as run:
            for status in ("paused", "cancelled"):
                self.assertTrue(_notify_interruption({"status": status}))
                command = run.call_args.args[0]
                self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
                self.assertIn('sound name "Glass"', command[2])
                self.assertIn("display notification", command[2])
                self.assertEqual(run.call_args.kwargs["timeout"], 2)

    def test_unsupported_platform_and_applescript_failures_are_safe(self):
        with patch("src.harness.control_center.auto_run_api.sys.platform", "linux"), patch(
            "src.harness.control_center.auto_run_api.subprocess.run",
        ) as run:
            self.assertFalse(_notify_interruption({"status": "paused"}))
            run.assert_not_called()
        with patch("src.harness.control_center.auto_run_api.sys.platform", "darwin"):
            for error in (FileNotFoundError(), subprocess.TimeoutExpired("osascript", 2)):
                with self.subTest(error=error), patch("src.harness.control_center.auto_run_api.subprocess.run", side_effect=error):
                    self.assertFalse(_notify_interruption({"status": "paused"}))
            with patch("src.harness.control_center.auto_run_api.subprocess.run", return_value=MagicMock(returncode=1)):
                self.assertFalse(_notify_interruption({"status": "paused"}))


class ActivityMcpErrorTests(unittest.TestCase):
    def test_mcp_error_signals_and_successful_results(self):
        cases = [
            ("failed_status", {"status": "failed"}, "failed"),
            ("error_object", {"error": {"message": "Connection failed"}}, "failed"),
            ("result_error", {"result": {"isError": True}}, "failed"),
            ("normal_result", {"result": {"isError": False}}, "completed"),
            ("missing_flag", {"result": {"content": []}}, "completed"),
            ("missing_result", {"result": None}, "completed"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "worker.log"
            events = [{"type": "harness.auto_run.turn_started", "request_id": "request"}]
            for identifier, fields, expected in cases:
                events.append({
                    "type": "item.completed",
                    "item": {"id": identifier, "type": "mcp_tool_call",
                             "status": "completed", "error": None, **fields},
                })
            events.append({
                "type": "item.completed",
                "item": {"id": "shell", "type": "command_execution",
                         "exit_code": 0, "result": {"isError": True}},
            })
            log.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            activity = _live_activity(log, "request")
            self.assertEqual([event["status"] for event in activity],
                             [expected for _, _, expected in cases] + ["completed"])

    def test_error_item_only_explicit_warning_is_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "worker.log"
            items = [
                {"severity": "warning"},
                {},
                {"severity": None},
                {"severity": "unexpected"},
                {"severity": "error"},
            ]
            events = [{"type": "harness.auto_run.turn_started", "request_id": "request"}]
            events += [{"type": "item.completed",
                        "item": {"id": str(index), "type": "error", "message": "notice", **fields}}
                       for index, fields in enumerate(items)]
            log.write_text("\n".join(json.dumps(event) for event in events) + "\n")
            activity = _live_activity(log, "request")
            self.assertEqual([item["status"] for item in activity],
                             ["warning", "failed", "failed", "failed", "failed"])
