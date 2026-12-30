"""Slack is an optional observer of committed session state, never an owner."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from src.harness import auto_run, auto_run_notifications as notifications, auto_run_publish, state_store
from src.harness.control_center.auto_run_api import _record_launch_failure

REAL_SEND = notifications._send

class AutoRunNotificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "state.db"
        state_store.initialize_database(self.database)
        self.url = "https://hooks.slack.com/services/TEST/CHANNEL/secret"
        self.enterContext(patch.dict(os.environ, {notifications.WEBHOOK_ENV: self.url}))
        self.send = self.enterContext(patch.object(notifications, "_send"))
        wi = state_store.create_ready_work_item(
            title="Notify", kind="verification", goal="Verify alerts", next_action="Check",
            acceptance_criteria=["Verified"], actor="test", database_path=self.database,
        )
        self.session = auto_run.queue_session(
            self.database, [(wi["id"], "test-model")], self.root / "project",
            name="Session <@U123> <!channel>",
        )
        self.send.assert_not_called()

    def session_row(self):
        with state_store._transaction(self.database) as db:
            return dict(db.execute("SELECT * FROM auto_run_sessions WHERE id = ?", (self.session,)).fetchone())

    def transition(self, status, reason=None):
        with notifications.session_transaction(self.database) as db:
            db.execute("UPDATE auto_run_sessions SET status = ?, pause_reason = ? WHERE id = ?",
                       (status, reason, self.session))

    def test_pause_commits_before_send_and_repeated_pause_does_not_notify(self):
        def committed(*args):
            self.assertEqual(self.session_row()["status"], "paused")
        self.send.side_effect = committed
        self.transition("running")
        auto_run.request_stop(self.database, self.session)
        self.send.assert_not_called()
        self.transition("paused", "Stopped after current Run at user request")
        self.send.assert_called_once()
        self.assertIn("일시정지", self.send.call_args.args[1]["text"])
        self.transition("paused", "Reason refreshed")
        self.send.assert_called_once()
        self.transition("running")
        self.transition("paused", "사용량 보호: details")
        self.assertEqual(self.send.call_count, 2)

    def test_worker_launch_failure_notifies_without_leaking_raw_reason_or_mentions(self):
        _record_launch_failure(self.database, self.session, f"error with {self.url} /private/project/file")
        self.send.assert_called_once()
        payload = self.send.call_args.args[1]
        self.assertIn("이상 중단", payload["text"])
        self.assertIn("project / Session", payload["text"])
        self.assertNotIn("secret", json.dumps(payload))
        self.assertNotIn("/private", json.dumps(payload))
        self.assertNotIn("<@", payload["text"])
        self.assertEqual(payload["blocks"][0]["text"]["type"], "plain_text")

    def test_recovery_and_watcher_do_not_duplicate_pause(self):
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE auto_run_sessions SET status='running', worker_pid=123, worker_process_started_at='old' WHERE id=?", (self.session,))
        with patch.object(auto_run, "_process_status", return_value="exited"):
            auto_run.reconcile_worker_exit(self.database, self.session)
            auto_run.reconcile_worker_exit(self.database, self.session)
        _record_launch_failure(self.database, self.session, "Exited", worker_pid=123)
        self.send.assert_called_once()

    def test_user_end_is_silent(self):
        self.transition("paused")
        self.send.reset_mock()
        auto_run.end_session(self.database, self.session)
        self.assertEqual(self.session_row()["status"], "cancelled")
        self.send.assert_not_called()

    def test_completion_waits_for_publication_and_includes_pr_link(self):
        self.transition("completed")
        self.send.assert_not_called()
        auto_run_publish._result(self.database, self.session, "publishing")
        self.send.assert_not_called()
        url = "https://github.com/example/project/pull/42"
        auto_run_publish._result(self.database, self.session, "published", pr_url=url)
        self.send.assert_called_once()
        payload = self.send.call_args.args[1]
        self.assertIn(url, payload["text"])
        self.assertEqual(payload["blocks"][1]["text"]["text"], f"<{url}|PR 열기>")
        auto_run_publish._result(self.database, self.session, "published", pr_url=url)
        self.send.assert_called_once()

    def test_publication_failure_and_no_changes_are_explicit(self):
        self.transition("completed")
        auto_run_publish._result(self.database, self.session, "failed", error=self.url)
        payload = self.send.call_args.args[1]
        self.assertIn("PR 게시 실패", payload["text"])
        self.assertNotIn(self.url, json.dumps(payload))
        self.send.reset_mock()
        auto_run_publish._result(self.database, self.session, "skipped")
        self.assertIn("PR을 생성하지 않았습니다", self.send.call_args.args[1]["text"])

    def test_rollback_does_not_send(self):
        with self.assertRaises(state_store.ConflictError):
            with notifications.session_transaction(self.database) as db:
                auto_run._pause_session(db, self.session, "Failure")
                raise state_store.ConflictError("rollback")
        self.send.assert_not_called()
        self.assertEqual(self.session_row()["status"], "queued")

    def test_concurrent_pause_transitions_send_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.transition("paused", "Failure"), range(2)))
        self.send.assert_called_once()

    def test_unconfigured_and_invalid_configuration_do_not_affect_state(self):
        for value in ("", "http://127.0.0.1/services/a/b/c", "https://hooks.slack.com.evil.test/services/a/b/c"):
            with self.subTest(value=value), patch.dict(os.environ, {notifications.WEBHOOK_ENV: value}):
                self.transition("running")
                self.transition("paused")
        self.send.assert_not_called()
        self.assertEqual(self.session_row()["status"], "paused")

    def test_local_configuration_is_used_when_environment_is_empty(self):
        (self.root / notifications.WEBHOOK_FILENAME).write_text(self.url)
        with patch.dict(os.environ, {notifications.WEBHOOK_ENV: ""}):
            self.transition("paused")
        self.assertEqual(self.send.call_args.args[0], self.url)

    def test_network_failure_does_not_undo_pause(self):
        self.send.side_effect = REAL_SEND
        opener = Mock()
        opener.open.side_effect = TimeoutError(self.url)
        with patch.object(notifications.urllib.request, "build_opener", return_value=opener):
            with self.assertLogs(notifications.logger, level="WARNING"):
                self.transition("paused", "Failure")
        self.assertEqual(self.session_row()["status"], "paused")


class SlackTransportTests(unittest.TestCase):
    def test_transport_success_timeout_and_429_are_bounded_and_secret_free(self):
        url = "https://hooks.slack.com/services/TEST/CHANNEL/secret"
        for error in (None, TimeoutError(url), urllib.error.HTTPError(url, 429, url, {}, io.BytesIO())):
            opener = Mock()
            if error:
                opener.open.side_effect = error
            else:
                opener.open.return_value.__enter__ = Mock(return_value=Mock(read=Mock(return_value=b"ok")))
                opener.open.return_value.__exit__ = Mock(return_value=False)
            with patch.object(notifications.urllib.request, "build_opener", return_value=opener):
                if error:
                    with self.assertLogs(notifications.logger, level="WARNING") as logs:
                        notifications._send(url, {"text": "Status changed"})
                    self.assertNotIn("secret", " ".join(logs.output))
                else:
                    notifications._send(url, {"text": "Status changed"})
            self.assertEqual(opener.open.call_count, 1)
            self.assertEqual(opener.open.call_args.kwargs["timeout"], 3)
            self.assertIsNone(notifications._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test"))
