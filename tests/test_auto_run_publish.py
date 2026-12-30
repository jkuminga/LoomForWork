import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from src.harness import auto_run, auto_run_notifications, auto_run_publish, state_store


class AutoRunPublishTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = self.root / "state.db"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        self.git("init", "-qb", "master")
        self.git("config", "user.name", "Publication fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "base.txt").write_text("base")
        self.git("add", "-A")
        self.git("commit", "-qm", "Base")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "origin", "master")
        self.git("checkout", "-qb", "auto-run/test")
        state_store.initialize_database(self.database)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], text=True, stderr=subprocess.PIPE,
        ).strip()

    def complete(self, changes=True):
        items = []
        for index in range(2):
            wi = state_store.create_ready_work_item(
                title=f"WI {index}", kind="verification", goal="Verify",
                next_action="Verify", acceptance_criteria=["Verified"],
                actor="test", database_path=self.database,
            )["id"]
            items.append((wi, "model"))
        session = auto_run.create_ordered_session(self.database, items, self.repo)
        for index, (wi, _) in enumerate(items):
            base = self.git("rev-parse", "HEAD")
            with state_store._transaction(self.database) as db:
                db.execute("UPDATE auto_run_session_items SET base_head = ? WHERE session_id = ? AND work_item_id = ?", (base, session, wi))
                item = auto_run._owned_ready_item(db, session, wi)
                request_id = auto_run._register_request(db, item, "work")
                db.execute("UPDATE auto_run_execution_requests SET status = 'claimed' WHERE id = ?", (request_id,))
            run = state_store.start_run(wi, intent="Verify", recall_query="verify test", actor="test",
                                        auto_run_request_id=request_id, database_path=self.database)
            if changes:
                (self.repo / f"file-{index}.txt").write_text("verified")
            state_store.finish_run(run["id"], run_status="succeeded", work_item_status="ready",
                                   summary="Verified work", reason="Verified", actor="test",
                                   next_action="Review", database_path=self.database)
            with state_store._transaction(self.database) as db:
                db.execute("UPDATE auto_run_execution_requests SET status = 'closed' WHERE id = ?", (request_id,))
                criterion = db.execute("SELECT id FROM acceptance_criteria WHERE work_item_id = ?", (wi,)).fetchone()[0]
            state_store.waive_criterion(criterion, actor="test", reason="Fixture", database_path=self.database)
            final_id = auto_run._reserve_final_check(self.database, session, wi)
            tree = auto_run._worktree_snapshot(str(self.repo))
            with state_store._transaction(self.database) as db:
                db.execute("UPDATE auto_run_execution_requests SET status = 'claimed', review_tree = ? WHERE id = ?", (tree, final_id))
            run = state_store.start_run(wi, intent="Review", recall_query="review test", actor="test",
                                        auto_run_request_id=final_id, database_path=self.database)
            state_store.finish_run(run["id"], run_status="succeeded", work_item_status="ready",
                                   summary="Approved", reason="Verified", actor="test", next_action="Close",
                                   final_check_approved=True, database_path=self.database)
            with state_store._transaction(self.database) as db:
                db.execute("UPDATE auto_run_execution_requests SET status = 'closed' WHERE id = ?", (final_id,))
            auto_run._complete_item(self.database, session, wi)
        return session

    def status(self, session):
        with state_store._transaction(self.database) as db:
            return dict(db.execute("SELECT * FROM auto_run_sessions WHERE id = ?", (session,)).fetchone())

    def test_no_changes_skips_publication(self):
        session = self.complete(changes=False)
        with patch.object(auto_run_publish, "_command") as command:
            self.assertEqual(auto_run_publish.publish_session(self.database, session)["publish_status"], "skipped")
        command.assert_not_called()

    def test_slack_notification_follows_actual_publication_and_reuses_pr_link(self):
        webhook = "https://hooks.slack.com/services/TEST/CHANNEL/secret"
        url = "https://github.example.test/example/test/pull/42"
        with (
            patch.dict(os.environ, {auto_run_notifications.WEBHOOK_ENV: webhook}),
            patch.object(auto_run_notifications, "_send") as send,
        ):
            session = self.complete()
            send.assert_not_called()
            original = auto_run_publish._command

            def command(cwd, *args):
                if args[:3] == ("gh", "pr", "list"):
                    return json.dumps([{"url": url, "headRefName": "auto-run/test", "baseRefName": "master", "isCrossRepository": False}])
                return original(cwd, *args)

            with patch.object(auto_run_publish, "_command", side_effect=command):
                auto_run_publish.publish_session(self.database, session)
                auto_run_publish.publish_session(self.database, session)
            send.assert_called_once()
            self.assertIn(url, send.call_args.args[1]["text"])
            self.assertIn("2/2 완료", send.call_args.args[1]["text"])

    def test_git_completion_allows_concurrent_database_writes(self):
        original = auto_run._commit_reviewed_changes

        def commit(worktree, item, request):
            with sqlite3.connect(self.database, timeout=0) as database:
                database.execute("BEGIN IMMEDIATE")
                database.execute("UPDATE auto_run_sessions SET updated_at = updated_at")
            return original(worktree, item, request)

        with patch.object(auto_run, "_commit_reviewed_changes", side_effect=commit) as git_commit:
            session = self.complete()
        self.assertEqual(git_commit.call_count, 2)
        self.assertEqual(self.status(session)["status"], "completed")

    def test_progress_snapshot_tracks_real_worktree_and_next_action(self):
        wi = state_store.create_ready_work_item(
            title="Progress", kind="verification", goal="Verify",
            next_action="First", acceptance_criteria=["Verified"],
            actor="test", database_path=self.database,
        )["id"]
        session = auto_run.create_session(self.database, wi, "model", self.repo)
        before = auto_run._progress_snapshot(self.database, session, wi)
        self.assertEqual(before, auto_run._progress_snapshot(self.database, session, wi))
        (self.repo / "progress.txt").write_text("progress")
        after = auto_run._progress_snapshot(self.database, session, wi)
        self.assertNotEqual(before, after)
        with state_store._transaction(self.database) as db:
            db.execute("UPDATE work_items SET next_action = 'Second' WHERE id = ?", (wi,))
        self.assertNotEqual(after, auto_run._progress_snapshot(self.database, session, wi))

    def test_push_failure_preserves_completed_state_and_commits(self):
        session = self.complete()
        head = self.git("rev-parse", "HEAD")
        self.git("remote", "set-url", "origin", str(self.root / "missing.git"))
        original = auto_run_publish._command

        def command(cwd, *args):
            if args[0] == "gh":
                return "[]"
            return original(cwd, *args)

        with patch.object(auto_run_publish, "_command", side_effect=command):
            result = auto_run_publish.publish_session(self.database, session)
        self.assertEqual(result["publish_status"], "failed")
        self.assertIn("git push", result["publish_error"])
        self.assertEqual(self.status(session)["status"], "completed")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        with state_store._transaction(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work_items WHERE status = 'done'").fetchone()[0], 2)

    def test_existing_pr_is_reused_and_concurrent_retry_is_serialized(self):
        session = self.complete()
        calls = []
        original = auto_run_publish._command
        url = "https://github.example.test/example/test/pull/1"

        def command(cwd, *args):
            calls.append(args)
            if args[:3] == ("gh", "pr", "list"):
                return json.dumps([{"url": url, "headRefName": "auto-run/test", "baseRefName": "master", "isCrossRepository": False}])
            return original(cwd, *args)

        with patch.object(auto_run_publish, "_command", side_effect=command):
            with ThreadPoolExecutor(max_workers=2) as pool:
                def retry(_):
                    try:
                        return auto_run_publish.publish_session(self.database, session)
                    except state_store.ConflictError:
                        return None
                results = list(pool.map(retry, range(2)))
        self.assertTrue(any(r and r["pr_url"] == url for r in results))
        self.assertEqual(self.status(session)["pr_url"], url)
        self.assertEqual(sum(a[:3] == ("gh", "pr", "list") for a in calls), 1)
        self.assertFalse(any(a[:3] == ("gh", "pr", "create") for a in calls))

    def test_concurrent_retry_creates_one_pr_after_real_push(self):
        session = self.complete()
        auto_run_publish._result(self.database, session, "failed", error="Previous failure")
        original = auto_run_publish._command
        entered_create = threading.Event()
        allow_create = threading.Event()
        creations = []
        url = "https://github.example.test/example/test/pull/2"

        def command(cwd, *args):
            if args[:3] == ("gh", "pr", "list"):
                return "[]"
            if args[:3] == ("gh", "pr", "create"):
                creations.append(args)
                body = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
                self.assertEqual(body.count("- 작업 목표: Verify\n"), 2)
                entered_create.set()
                self.assertTrue(allow_create.wait(5))
                return url
            return original(cwd, *args)

        with patch.object(auto_run_publish, "_command", side_effect=command):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(auto_run_publish.publish_session, self.database, session)
                self.assertTrue(entered_create.wait(5))
                try:
                    with self.assertRaisesRegex(state_store.ConflictError, "이미 진행 중"):
                        auto_run_publish.publish_session(self.database, session)
                finally:
                    allow_create.set()
                self.assertEqual(first.result()["pr_url"], url)
        self.assertEqual(len(creations), 1)
        remote_head = subprocess.check_output(["git", "-C", str(self.remote), "rev-parse", "auto-run/test"], text=True).strip()
        self.assertEqual(remote_head, self.git("rev-parse", "HEAD"))

    def test_missing_gh_and_auth_failure_have_guidance(self):
        with patch.object(auto_run_publish.subprocess, "run", side_effect=FileNotFoundError("missing")):
            with self.assertRaisesRegex(state_store.ConflictError, "GitHub CLI"):
                auto_run_publish._command(str(self.repo), "gh", "pr", "list")
        result = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="authentication required")
        with patch.object(auto_run_publish.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(state_store.ConflictError, "gh auth status"):
                auto_run_publish._command(str(self.repo), "gh", "pr", "list")

    def test_paused_or_cancelled_sessions_cannot_publish(self):
        wi = state_store.create_ready_work_item(
            title="Pending", kind="verification", goal="Verify", next_action="Verify",
            acceptance_criteria=["Verified"], actor="test", database_path=self.database,
        )["id"]
        session = auto_run.create_session(self.database, wi, "model", self.repo)
        with state_store._transaction(self.database) as db:
            auto_run._pause_session(db, session, "Stopped")
        with patch.object(auto_run_publish, "_command") as command:
            with self.assertRaises(state_store.ConflictError):
                auto_run_publish.publish_session(self.database, session)
            auto_run.end_session(self.database, session)
            with self.assertRaises(state_store.ConflictError):
                auto_run_publish.publish_session(self.database, session)
        command.assert_not_called()
