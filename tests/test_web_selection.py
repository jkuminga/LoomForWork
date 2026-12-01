"""The browser and hook share one short-lived selection contract."""

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
