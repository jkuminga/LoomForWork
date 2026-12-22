import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from src.harness import auto_run, runtime_binding, state_store, work_item_picker
from src.harness.hooks import user_prompt_submit


class UserPromptSubmitHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.database_path = self.root / "state.db"
        state_store.initialize_database(self.database_path)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def event(self, prompt: str = "w/ 로그인 구현") -> dict[str, str]:
        return {"hook_event_name": "UserPromptSubmit", "session_id": "session-current", "turn_id": "turn-new", "prompt": prompt}

    def create_ready_work_item(self, title: str = "로그인 구현") -> dict[str, object]:
        work_item = state_store.create_work_item(
            title=title, kind="implementation", goal="로그인을 적용한다.", next_action="로그인 화면을 구현한다.",
            acceptance_criteria=["로그인할 수 있다."], actor="test", database_path=self.database_path,
        )
        return state_store.change_work_item_status(
            work_item["id"], "ready", next_action="로그인 화면을 구현한다.", actor="test", reason="테스트 준비", database_path=self.database_path,
        )

    def test_non_work_prompt_does_not_query_the_database_or_add_context(self) -> None:
        with patch.object(state_store, "list_ready_work_items") as list_ready:
            output = user_prompt_submit.dispatch_user_prompt_submit(self.event("일반 질문"), database_path=self.database_path)
        self.assertEqual(output, {"continue": True})
        list_ready.assert_not_called()

    def test_auto_run_claim_is_scoped_and_run_link_rolls_back_together(self) -> None:
        item = self.create_ready_work_item()
        session_id = auto_run.create_session(self.database_path, item["id"], "test-model", self.root)
        with state_store._transaction(self.database_path) as db:
            db.execute(
                """
                INSERT INTO auto_run_execution_requests
                  (id, session_id, work_item_id, kind, status, created_at)
                VALUES ('assigned-request', ?, ?, 'work', 'pending', ?)
                """,
                (session_id, item["id"], state_store._utc_now()),
            )
        event = self.event(f"a/ {item['id']}") | {"cwd": str(self.root)}

        with patch.dict("os.environ", {auto_run.REQUEST_ENV: ""}):
            result = user_prompt_submit.dispatch_user_prompt_submit(event, database_path=self.database_path)
            self.assertEqual(result["decision"], "block")

        with patch.dict("os.environ", {auto_run.REQUEST_ENV: "assigned-request"}):
            def submit(**updates):
                return user_prompt_submit.dispatch_user_prompt_submit(
                    event | updates, database_path=self.database_path,
                )

            self.assertEqual(submit(prompt="a/ WI-other")["decision"], "block")
            self.assertEqual(submit(cwd=str(self.root / "other"))["decision"], "block")
            claimed = submit()
            self.assertIn("assigned-request", claimed["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(submit(), claimed)
            self.assertEqual(submit(turn_id="other-turn")["decision"], "block")

        def start():
            return state_store.start_run(
                item["id"], intent="Verify auto-run linking", recall_query="auto run",
                actor="test", auto_run_request_id="assigned-request", database_path=self.database_path,
            )

        with state_store._transaction(self.database_path) as db:
            db.execute(
                """
                CREATE TRIGGER reject_run_link BEFORE UPDATE OF run_id ON auto_run_execution_requests
                BEGIN SELECT RAISE(ABORT, 'test link failure'); END
                """
            )
        with self.assertRaisesRegex(state_store.StateStoreError, "test link failure"):
            start()
        with state_store._transaction(self.database_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT status FROM work_items").fetchone()[0], "ready")
            db.execute("DROP TRIGGER reject_run_link")

        run = start()
        with state_store._transaction(self.database_path) as db:
            self.assertEqual(db.execute("SELECT run_id FROM auto_run_execution_requests").fetchone()[0], run["id"])
            self.assertEqual(db.execute("SELECT last_run_id FROM auto_run_session_items").fetchone()[0], run["id"])
        with self.assertRaises(state_store.ConflictError):
            start()

    def test_work_prefix_is_case_insensitive(self) -> None:
        self.assertEqual(user_prompt_submit.strip_work_prefix("w/ 로그인 구현"), "로그인 구현")
        self.assertEqual(user_prompt_submit.strip_work_prefix("W/ 로그인 구현"), "로그인 구현")
        self.assertIsNone(user_prompt_submit.strip_work_prefix("work/ 로그인 구현"))

    def test_missing_control_center_marker_reports_retry(self) -> None:
        self.create_ready_work_item()
        with patch.object(user_prompt_submit, "CONTROL_CENTER_MARKER", self.root / "missing.json"):
            output = user_prompt_submit.dispatch_user_prompt_submit(self.event(), database_path=self.database_path)
        packet = json.loads(output["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1].rsplit("\n", 1)[0])
        self.assertEqual(packet["selection_status"], "error")
        self.assertIn("웹 콘솔", packet["message"])

    def test_work_prompt_passes_the_selected_work_item_only(self) -> None:
        work_item = self.create_ready_work_item()
        second_work_item = self.create_ready_work_item("비밀번호 재설정")

        def web_selected_result(request_path: Path, **_) -> dict:
            request = work_item_picker.read_json_object(request_path)
            self.assertEqual(
                {item["id"] for item in request["work_items"]},
                {work_item["id"], second_work_item["id"]},
            )
            selected = next(
                item for item in request["work_items"] if item["id"] == work_item["id"]
            )
            self.assertEqual(selected["next_action"], "로그인 화면을 구현한다.")
            return {
                "schema_version": 1, "request_id": request["request_id"], "session_id": request["session_id"],
                "turn_id": request["turn_id"], "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": "selected", "work_item_id": work_item["id"],
            }

        with patch.object(user_prompt_submit, "wait_for_web_selection", side_effect=web_selected_result):
            output = user_prompt_submit.dispatch_user_prompt_submit(self.event(), database_path=self.database_path)

        context = output["hookSpecificOutput"]["additionalContext"]
        packet = json.loads(context.split("\n", 1)[1].rsplit("\n", 1)[0])
        self.assertEqual(
            packet,
            {
                "selection_status": "selected",
                "work_item_id": work_item["id"],
                "title": work_item["title"],
                "is_draft": False,
                "request": "로그인 구현",
                "recovery": {
                    "status": "none",
                    "run_id": None,
                    "binding_deleted": False,
                    "database_ok": True,
                    "active_work_items": [],
                    "warnings": [],
                },
            },
        )
        selections_directory = self.root / "selections"
        self.assertFalse(selections_directory.exists() and list(selections_directory.iterdir()))

    def test_work_prompt_recovers_previous_turn_before_building_picker_context(self) -> None:
        work_item = self.create_ready_work_item()
        run = state_store.start_run(
            work_item["id"],
            intent="이전 Turn에서 중단된 작업",
            recall_query="UPS 복구",
            actor="test",
            database_path=self.database_path,
        )
        bindings_directory = self.root / "bindings"
        runtime_binding.save_binding(
            session_id="session-current",
            turn_id="turn-previous",
            work_item_id=work_item["id"],
            run_id=run["id"],
            bindings_directory=bindings_directory,
        )

        def web_selected_result(request_path: Path, **_) -> dict:
            request = work_item_picker.read_json_object(request_path)
            self.assertIn(
                work_item["id"], {item["id"] for item in request["work_items"]}
            )
            return {
                "schema_version": 1,
                "request_id": request["request_id"],
                "session_id": request["session_id"],
                "turn_id": request["turn_id"],
                "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": "selected",
                "work_item_id": work_item["id"],
            }

        with (
            patch.object(user_prompt_submit, "wait_for_web_selection", side_effect=web_selected_result),
            patch.dict("os.environ", {"HARNESS_BINDINGS_DIRECTORY": str(bindings_directory)}),
        ):
            output = user_prompt_submit.dispatch_user_prompt_submit(
                self.event(), database_path=self.database_path
            )

        context = output["hookSpecificOutput"]["additionalContext"]
        packet = json.loads(context.split("\n", 1)[1].rsplit("\n", 1)[0])
        self.assertEqual(packet["recovery"]["status"], "recovered")
        self.assertEqual(packet["recovery"]["run_id"], run["id"])
        self.assertTrue(packet["recovery"]["binding_deleted"])
        self.assertEqual(
            state_store.get_run(run["id"], database_path=self.database_path)["status"],
            "interrupted",
        )

    def test_work_prompt_reports_other_session_without_taking_it_over(self) -> None:
        work_item = self.create_ready_work_item()
        run = state_store.start_run(
            work_item["id"],
            intent="다른 세션의 작업",
            recall_query="세션 충돌",
            actor="test",
            database_path=self.database_path,
        )
        bindings_directory = self.root / "bindings"
        runtime_binding.save_binding(
            session_id="session-other",
            turn_id="turn-other",
            work_item_id=work_item["id"],
            run_id=run["id"],
            bindings_directory=bindings_directory,
        )

        def web_cancelled_result(request_path: Path, **_) -> dict:
            request = work_item_picker.read_json_object(request_path)
            return {
                "schema_version": 1,
                "request_id": request["request_id"],
                "session_id": request["session_id"],
                "turn_id": request["turn_id"],
                "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": "cancelled",
            }

        with (
            patch.object(user_prompt_submit, "wait_for_web_selection", side_effect=web_cancelled_result),
            patch.dict("os.environ", {"HARNESS_BINDINGS_DIRECTORY": str(bindings_directory)}),
        ):
            output = user_prompt_submit.dispatch_user_prompt_submit(
                self.event(), database_path=self.database_path
            )

        context = output["hookSpecificOutput"]["additionalContext"]
        packet = json.loads(context.split("\n", 1)[1].rsplit("\n", 1)[0])
        self.assertEqual(packet["selection_status"], "cancelled")
        self.assertEqual(packet["recovery"]["status"], "warning")
        self.assertEqual(
            packet["recovery"]["active_work_items"][0]["ownership"],
            "other_session",
        )
        self.assertEqual(
            state_store.get_run(run["id"], database_path=self.database_path)["status"],
            "running",
        )

    def test_selected_web_result_is_validated_by_the_hook(self) -> None:
        work_item = self.create_ready_work_item()

        def selected_result(request_path: Path) -> dict[str, object]:
            request = work_item_picker.read_json_object(request_path)
            return {
                "schema_version": 1,
                "request_id": request["request_id"],
                "session_id": request["session_id"],
                "turn_id": request["turn_id"],
                "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": "selected",
                "work_item_id": work_item["id"],
            }

        with patch.object(user_prompt_submit, "wait_for_web_selection", side_effect=lambda path, **_: selected_result(path)):
            output = user_prompt_submit.dispatch_user_prompt_submit(
                self.event(), database_path=self.database_path
            )
        self.assertIn('"selection_status":"selected"', output["hookSpecificOutput"]["additionalContext"])

    def test_work_prompt_includes_a_draft_and_marks_it_in_the_context_packet(self) -> None:
        draft = state_store.create_draft_work_item(
            title="초안 선택",
            kind="research",
            goal="선택기에서 Draft 표시를 확인한다.",
            actor="test",
            database_path=self.database_path,
        )

        def web_selected_result(request_path: Path, **_) -> dict:
            request = work_item_picker.read_json_object(request_path)
            item = next(item for item in request["work_items"] if item["id"] == draft["id"])
            self.assertTrue(item["is_draft"])
            self.assertEqual(item["kind"], "research")
            return {
                "schema_version": 1, "request_id": request["request_id"], "session_id": request["session_id"],
                "turn_id": request["turn_id"], "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": "selected", "work_item_id": draft["id"],
            }

        with patch.object(user_prompt_submit, "wait_for_web_selection", side_effect=web_selected_result):
            output = user_prompt_submit.dispatch_user_prompt_submit(self.event(), database_path=self.database_path)

        context = output["hookSpecificOutput"]["additionalContext"]
        packet = json.loads(context.split("\n", 1)[1].rsplit("\n", 1)[0])
        self.assertTrue(packet["is_draft"])
        self.assertEqual(packet["work_item_id"], draft["id"])

    def test_rejects_result_for_an_unlisted_work_item(self) -> None:
        request_path = user_prompt_submit.write_selection_request(
            request_id="request", session_id="session", turn_id="turn", work_items=[], selections_directory=self.root / "selections",
        )
        request = work_item_picker.read_json_object(request_path)
        result = {"schema_version": 1, "request_id": request["request_id"], "session_id": request["session_id"],
                  "turn_id": request["turn_id"], "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                  "status": "selected", "work_item_id": "WI-other"}
        with self.assertRaises(user_prompt_submit.HookInputError):
            user_prompt_submit.validate_selection_result(request_path, result, request_text="구현")

    def test_expired_orphaned_selection_files_are_removed(self) -> None:
        directory = self.root / "selections"
        request_path = user_prompt_submit.write_selection_request(
            request_id="expired", session_id="session", turn_id="turn", work_items=[], selections_directory=directory, timeout_seconds=-1,
        )
        legacy_result = directory / "selection-expired.result.json"
        legacy_result.write_text("{}")
        active_request = user_prompt_submit.write_selection_request(
            request_id="active", session_id="session", turn_id="turn", work_items=[], selections_directory=directory,
        )
        unrelated_file = directory / "unrelated.picker.command"
        unrelated_file.touch()
        user_prompt_submit.cleanup_expired_selection_files(directory)
        self.assertFalse(request_path.exists())
        self.assertFalse(legacy_result.exists())
        self.assertTrue(active_request.exists())
        self.assertTrue(unrelated_file.exists())

    def test_selection_request_includes_ordinary_backlog(self) -> None:
        backlog = state_store.create_work_item(
            title="문서 연결", kind="implementation", goal="문서 내용을 읽는다.",
            actor="test", database_path=self.database_path,
        )
        request_path = user_prompt_submit.write_selection_request(
            request_id="backlog", session_id="session", turn_id="turn",
            work_items=state_store.list_selectable_work_items(database_path=self.database_path),
            selections_directory=self.root / "selections",
        )

        request = work_item_picker.read_json_object(request_path)
        item = next(item for item in request["work_items"] if item["id"] == backlog["id"])
        self.assertEqual(item["status"], "backlog")
        self.assertFalse(item["is_draft"])

    def test_web_timeout_reports_retry_and_cleans_up(self) -> None:
        self.create_ready_work_item()
        with patch.object(user_prompt_submit, "wait_for_web_selection", return_value=None) as wait:
            output = user_prompt_submit.dispatch_user_prompt_submit(
                self.event(), database_path=self.database_path
            )

        packet = json.loads(
            output["hookSpecificOutput"]["additionalContext"].split("\n", 1)[1].rsplit("\n", 1)[0]
        )
        self.assertEqual(packet["selection_status"], "timed_out")
        self.assertIn("웹 콘솔", packet["message"])
        request_path = wait.call_args.args[0]
        self.assertFalse(request_path.exists())

if __name__ == "__main__":
    unittest.main()
