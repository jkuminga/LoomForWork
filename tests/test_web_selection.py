"""The browser and hook share one short-lived selection contract."""

import tempfile
import subprocess
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.harness import work_item_picker
from src.harness.control_center.app import create_app
from src.harness.hooks import user_prompt_submit


class WebSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "state.db"
        self.client_context = TestClient(create_app(self.database), base_url="http://127.0.0.1:8765")
        self.client = self.client_context.__enter__()
        self.request_path = user_prompt_submit.write_selection_request(
            request_id="request-one", session_id="session-one", turn_id="turn-one",
            work_items=[{"id": "WI-one", "title": "One", "goal": "Goal", "kind": "bug", "priority": "normal", "status": "ready", "is_draft": False, "next_action": "Act"}],
            selections_directory=Path(self.temp.name) / "selections",
        )
        self.selection = work_item_picker.read_json_object(self.request_path)

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        self.temp.cleanup()

    def register(self, database=None):
        return self.client.post("/api/selections", json={"state_database": str(database or self.database), "selection": self.selection})

    def test_selection_and_cancel_are_request_scoped_and_first_result_wins(self):
        self.assertEqual(self.register().status_code, 200)
        pending = self.client.get("/api/selections").json()["requests"]
        self.assertEqual(pending[0]["request_id"], "request-one")
        self.assertNotIn("session_id", pending[0])
        self.assertEqual(self.client.post("/api/selections/choice", json={"request_id": "request-one", "status": "selected", "work_item_id": "WI-other"}).status_code, 422)
        chosen = self.client.post("/api/selections/choice", json={"request_id": "request-one", "status": "cancelled"}).json()
        self.assertEqual(chosen["status"], "cancelled")
        again = self.client.post("/api/selections/choice", json={"request_id": "request-one", "status": "selected", "work_item_id": "WI-one"}).json()
        self.assertEqual(again, chosen)
        self.assertEqual(self.client.get("/api/selections/request-one/result").json()["result"], chosen)
        self.assertEqual(self.client.delete("/api/selections/request-one").status_code, 200)
        self.assertEqual(self.client.get("/api/selections/request-one/result").status_code, 404)

    def test_pending_requests_keep_their_session_labels_and_results(self):
        self.selection["session_label"] = " WI 선택기  개선 "
        self.assertEqual(self.register().status_code, 200)
        self.selection.update(request_id="request-two", session_id="session-12345678", turn_id="turn-two", session_label=" ")
        self.assertEqual(self.register().status_code, 200)

        pending = self.client.get("/api/selections").json()["requests"]
        self.assertEqual([item["session_label"] for item in pending], ["WI 선택기 개선", "세션 12345678"])
        self.assertTrue(all("session_id" not in item for item in pending))
        selected = self.client.post("/api/selections/choice", json={
            "request_id": "request-one", "status": "selected", "work_item_id": "WI-one",
        }).json()
        self.assertEqual((selected["session_id"], selected["turn_id"]), ("session-one", "turn-one"))
        self.assertIsNone(self.client.get("/api/selections/request-two/result").json()["result"])
        self.assertEqual(self.client.get("/api/selections").json()["requests"], pending[1:])
        cancelled = self.client.post("/api/selections/choice", json={
            "request_id": "request-two", "status": "cancelled",
        }).json()
        self.assertEqual((cancelled["session_id"], cancelled["turn_id"]), ("session-12345678", "turn-two"))

    def test_wrong_database_is_rejected_before_registration(self):
        self.assertEqual(self.register(Path(self.temp.name) / "other.db").status_code, 409)
        self.assertEqual(self.client.get("/api/selections").json()["requests"], [])

    def test_cross_origin_browser_cannot_submit_choice(self):
        self.assertEqual(self.register().status_code, 200)
        response = self.client.post(
            "/api/selections/choice",
            json={"request_id": "request-one", "status": "cancelled"},
            headers={"Origin": "https://unrelated.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.client.get("/api/selections/request-one/result").json()["result"])

    def test_expired_request_is_rejected(self):
        self.selection["expires_at"] = work_item_picker.format_timestamp(work_item_picker.utc_now() - timedelta(seconds=1))
        self.assertEqual(self.register().status_code, 410)

    def wait_with_notification(self, platform="darwin", notification_error=None):
        """Drive the hook through the real selection API; stub only OS/transport."""
        polls = 0

        def transport(base_url, method, path, payload=None):
            nonlocal polls
            if method == "GET" and path.endswith("/result"):
                polls += 1
                if polls == 3:
                    self.client.post("/api/selections/choice", json={
                        "request_id": "request-one", "status": "cancelled",
                    })
            response = self.client.request(method, path, json=payload)
            if not response.is_success:
                raise user_prompt_submit.HookInputError("registration failed")
            return response.json()

        def notify(*args, **kwargs):
            # The alert must follow successful registration, before result polling.
            self.assertEqual(polls, 0)
            self.assertEqual(self.client.get("/api/selections").json()["requests"][0]["request_id"], "request-one")
            if notification_error:
                raise notification_error
            return subprocess.CompletedProcess(args[0], 1)  # OS denial is harmless.

        with (
            patch.object(user_prompt_submit, "_control_center_url", return_value="http://127.0.0.1:8765"),
            patch.object(user_prompt_submit, "_selection_http", side_effect=transport),
            patch.object(user_prompt_submit.sys, "platform", platform),
            patch.object(user_prompt_submit.time, "sleep"),
            patch.object(user_prompt_submit.subprocess, "run", side_effect=notify) as run,
        ):
            result = user_prompt_submit.wait_for_web_selection(self.request_path, database_path=self.database)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(polls, 3)
        self.assertEqual(self.client.get("/api/selections").json()["requests"], [])
        return run

    def test_registered_selection_alerts_once_despite_repeated_result_polls(self):
        run = self.wait_with_notification()
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
        self.assertIn('sound name "Glass"', command[2])
        self.assertIn("웹 콘솔에서 작업 항목을 선택해주세요.", command[2])
        self.assertNotIn("http", command[2])
        self.assertEqual(run.call_args.kwargs["timeout"], 2)
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)

    def test_notification_launch_failure_and_timeout_preserve_selection_and_cleanup(self):
        for error in (OSError("missing osascript"), subprocess.TimeoutExpired("osascript", 2)):
            with self.subTest(error=type(error).__name__):
                self.wait_with_notification(notification_error=error).assert_called_once()

    def test_non_macos_selection_skips_notification(self):
        self.wait_with_notification(platform="linux").assert_not_called()

    def test_registration_failure_or_identity_mismatch_does_not_alert(self):
        for registration in (
            user_prompt_submit.HookInputError("registration failed"),
            {"request_id": "request-one", "state_database": "wrong-db"},
            {"request_id": "wrong-request", "state_database": str(self.database.resolve())},
        ):
            with (
                self.subTest(registration=str(registration)),
                patch.object(user_prompt_submit, "_control_center_url", return_value="http://127.0.0.1:8765"),
                patch.object(user_prompt_submit, "_selection_http", side_effect=[registration]),
                patch.object(user_prompt_submit.subprocess, "run") as run,
            ):
                with self.assertRaises(user_prompt_submit.HookInputError):
                    user_prompt_submit.wait_for_web_selection(self.request_path, database_path=self.database)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
