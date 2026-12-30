import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from src.harness import state_store
from src.harness.mcp_server import create_server


class StateStoreMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "state.db"
        state_store.initialize_database(self.database_path)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    async def test_domain_and_system_failures_are_distinct_mcp_errors(self):
        from unittest.mock import patch
        async with Client(create_server(self.database_path)) as client:
            missing = await client.call_tool("get_work_context", {"work_item_id": "WI-missing"})
            self.assertTrue(missing.is_error)
            self.assertIn("[not_found]", missing.content[0].text)
            self.assertIn("WI-missing", missing.content[0].text)
            self.assertIn("before retrying", missing.content[0].text)
            with patch.object(state_store, "get_preflight_context", side_effect=OSError("disk unavailable")):
                failure = await client.call_tool("get_work_context", {"work_item_id": "WI-missing"})
            self.assertTrue(failure.is_error)
            self.assertIn("[system_error]", failure.content[0].text)
            self.assertIn("disk unavailable", failure.content[0].text)
            with patch.object(state_store, "get_preflight_context", side_effect=state_store.ConflictError("invalid state")):
                conflict = await client.call_tool("get_work_context", {"work_item_id": "WI-missing"})
            self.assertTrue(conflict.is_error)
            self.assertIn("[state_error] invalid state", conflict.content[0].text)

    async def test_tool_event_list_keeps_summaries_without_repeated_metadata(self) -> None:
        item = state_store.create_ready_work_item(
            title="EVT list", kind="verification", goal="Inspect compact EVT response",
            next_action="Inspect", acceptance_criteria=["Summaries retained"],
            actor="test", database_path=self.database_path,
        )
        async with Client(create_server(self.database_path)) as client:
            async def call(name, arguments):
                result = await client.call_tool(name, arguments)
                self.assertFalse(result.is_error, result.content)
                return result.structured_content

            run = await call("start_work", {"work_item_id": item["id"], "intent": "Inspect", "recall_query": "event list"})
            first = state_store.record_run_tool_event(
                run["id"], tool_use_id="first", tool_name="Bash", tool_family="bash",
                status="succeeded", exit_code=0, input_summary="x" * 200,
                result_summary="y" * 300, database_path=self.database_path,
            )
            full = await call("list_run_tool_events", {"run_id": run["id"]})
            self.assertEqual(set(full["events"][0]), {
                "id", "run_seq", "tool_name", "tool_family", "status", "exit_code",
                "input_summary", "result_summary",
            })
            self.assertEqual(full["events"][0]["input_summary"], "x" * 200)
            self.assertEqual(full["events"][0]["result_summary"], "y" * 300)
            self.assertEqual(full["events"][0]["id"], first["id"])
            self.assertEqual(full["snapshot_max_seq"], 1)
            self.assertEqual(full["total_count"], 1)

    async def test_review_plan_closeout_and_historical_recovery_through_mcp(self) -> None:
        item = state_store.create_ready_work_item(
            title="Review", kind="verification", goal="Verify recovery", next_action="Review",
            acceptance_criteria=["Tests prove the result"], actor="test", database_path=self.database_path,
        )
        ac = state_store.get_preflight_context(item["id"], database_path=self.database_path)["acceptance_criteria"][0]["id"]
        async with Client(create_server(self.database_path)) as client:
            async def call(name, arguments):
                result = await client.call_tool(name, arguments)
                self.assertFalse(result.is_error, result.content)
                return result.structured_content
            run = await call("start_work", {"work_item_id": item["id"], "intent": "Review", "recall_query": "review recovery"})
            event = state_store.record_run_tool_event(run["id"], tool_use_id="test", tool_name="bash", tool_family="bash",
                status="succeeded", exit_code=0, input_summary="pytest", result_summary="42 passed", database_path=self.database_path)
            snapshot = await call("list_run_tool_events", {"run_id": run["id"]})
            plan = {"schema_version": 1, "work_item_id": item["id"], "run_id": run["id"], "snapshot_max_seq": snapshot["snapshot_max_seq"],
                "events": [{"event_id": event["id"], "decision": "artifact_evidence", "reason": "test result",
                    "artifact": {"kind": "test_run", "verification_status": "passed", "summary": "42 passed", "uri": None},
                    "evidence": [{"criterion_id": ac, "result": "passed", "note": "tests", "reason": "verified"}]}]}
            artifact_input = plan["events"][0]["artifact"]
            artifact_input["kind"] = "test"
            invalid_kind = await client.call_tool("save_review_plan", {"run_id": run["id"], "plan": plan})
            self.assertTrue(invalid_kind.is_error)
            self.assertIn("invalid planned Artifact kind", invalid_kind.content[0].text)
            self.assertIn("test_run", invalid_kind.content[0].text)
            self.assertIn(event["id"], invalid_kind.content[0].text)
            artifact_input["kind"] = "test_run"
            artifact_input["uri"] = "result.txt"
            invalid_uri = await client.call_tool("save_review_plan", {"run_id": run["id"], "plan": plan})
            self.assertTrue(invalid_uri.is_error)
            self.assertIn("invalid planned Artifact uri", invalid_uri.content[0].text)
            self.assertIn("command:<command-family>:<YYYYMMDDTHHMMSSZ>", invalid_uri.content[0].text)
            artifact_input["uri"] = "command:pytest:20261223T015000Z"
            await call("save_review_plan", {"run_id": run["id"], "plan": plan})
            await call("get_review_plan", {"run_id": run["id"]})
            artifact = state_store.create_artifact(
                run["id"], source_event_id=event["id"], actor="test",
                database_path=self.database_path, **plan["events"][0]["artifact"],
            )
            # Simulate interruption after Artifact insertion, before Evidence/ack.
            await call("finish_work", {"run_id": run["id"], "outcome": "interrupted", "summary": "partial", "reason": "test",
                                       "termination_reason": "simulated interruption", "next_action": "Recover"})
            historical = await call("list_runs_with_unreviewed_tool_events", {"work_item_id": item["id"]})
            self.assertEqual(historical["runs"][0]["id"], run["id"])
            await call("get_run_review_context", {"run_id": run["id"]})
            recovered = await call("recover_review_plan", {"work_item_id": item["id"], "run_id": run["id"]})
            self.assertTrue(recovered["ae_complete"])
            self.assertTrue(recovered["deleted"])
            status = await call("get_run_review_status", {"run_id": run["id"]})
            self.assertEqual(status["unreviewed_event_ids"], [])
            self.assertEqual(state_store.get_run_artifacts(run["id"], database_path=self.database_path)[0]["id"], artifact["id"])
            # A new Run uses the normal finalize -> finish -> delete sequence.
            next_run = await call("start_work", {"work_item_id": item["id"], "intent": "Next", "recall_query": "next review"})
            empty_plan = {"schema_version": 2, "work_item_id": item["id"], "run_id": next_run["id"],
                          "snapshot_max_seq": 0, "decisions": [], "excluded_event_ids": []}
            await call("save_review_plan", {"run_id": next_run["id"], "plan": empty_plan})
            finalized = await call("finalize_review_plan", {"run_id": next_run["id"]})
            self.assertTrue(finalized["ae_complete"])
            self.assertEqual(finalized["reviewed_count"], 0)
            self.assertNotIn("reviewed_event_ids", finalized)
            await call("finish_work", {"run_id": next_run["id"], "outcome": "progressed", "summary": "done", "reason": "test", "completion_recommended": True})
            self.assertTrue((await call("delete_review_plan", {"run_id": next_run["id"]}))["deleted"])

    async def test_apply_review_plan_event_uses_saved_artifact_and_evidence(self) -> None:
        item = state_store.create_ready_work_item(
            title="Saved decision", kind="verification", goal="Apply saved decision",
            next_action="Review", acceptance_criteria=["Result verified"],
            actor="test", database_path=self.database_path,
        )
        ac = state_store.get_preflight_context(item["id"], database_path=self.database_path)["acceptance_criteria"][0]["id"]
        async with Client(create_server(self.database_path)) as client:
            async def call(name, arguments):
                result = await client.call_tool(name, arguments)
                self.assertFalse(result.is_error, result.content)
                return result.structured_content

            run = await call("start_work", {"work_item_id": item["id"], "intent": "Review", "recall_query": "saved decision"})
            event = state_store.record_run_tool_event(
                run["id"], tool_use_id="saved", tool_name="Bash", tool_family="bash",
                status="succeeded", exit_code=0, input_summary="run", result_summary="passed",
                database_path=self.database_path,
            )
            plan = {
                "schema_version": 2, "run_id": run["id"], "work_item_id": item["id"],
                "snapshot_max_seq": 1, "excluded_event_ids": [],
                "decisions": [{
                    "event_id": event["id"], "decision": "artifact_evidence", "reason": "result",
                    "artifact": {"kind": "test_run", "verification_status": "passed", "summary": "plan summary", "uri": None},
                    "evidence": [{"criterion_id": ac, "result": "passed", "note": "plan note", "reason": "verified"}],
                }],
            }
            await call("save_review_plan", {"run_id": run["id"], "plan": plan})
            result = await call("apply_review_plan_event", {"run_id": run["id"], "event_id": event["id"]})
            self.assertEqual(result["artifact"]["summary"], "plan summary")
            self.assertEqual(result["evidence"][0]["evidence"]["note"], "plan note")
            self.assertTrue((await call("finalize_review_plan", {"run_id": run["id"]}))["ae_complete"])

    async def test_codex_can_read_project_status_through_mcp(self) -> None:
        async with Client(create_server(self.database_path)) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "get_project_status", {"next_limit": 5, "activity_limit": 5}
            )

        self.assertIn("get_project_status", {tool.name for tool in tools.tools})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["progress"]["total_work_items"], 0)
        self.assertEqual(result.structured_content["next_work_items"], [])
        self.assertEqual(result.structured_content["recent_activity"], [])

    async def test_codex_can_list_existing_features_through_mcp(self) -> None:
        feature = state_store.create_feature(
            title="Planning",
            goal="Group project capabilities",
            actor="test",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            result = await client.call_tool("list_features", {})

        self.assertFalse(result.is_error, result.content)
        features = result.structured_content["features"]
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0]["id"], feature["id"])
        self.assertIn("progress", features[0])

    async def test_codex_can_search_open_work_items_through_mcp(self) -> None:
        work_item = state_store.create_work_item(
            title="Recall 검색 도구",
            kind="implementation",
            goal="Memory recall 관련 WorkItem을 검색한다.",
            actor="planner",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "search_work_items",
                {"terms": ["recall", "memory"], "limit": 5},
            )

        self.assertIn("search_work_items", {tool.name for tool in tools.tools})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["work_items"][0]["id"], work_item["id"])
        self.assertGreater(result.structured_content["work_items"][0]["match_score"], 0)

    async def test_codex_can_plan_and_prepare_work_through_mcp(self) -> None:
        async with Client(create_server(self.database_path)) as client:
            feature_result = await client.call_tool(
                "create_feature",
                {
                    "title": "MCP 상태 도구",
                    "goal": "Codex가 상태 저장소를 안전하게 사용한다.",
                    "priority": "high",
                },
            )
            feature = feature_result.structured_content
            work_result = await client.call_tool(
                "create_work_item",
                {
                    "feature_id": feature["id"],
                    "title": "MCP 서버 구현",
                    "kind": "implementation",
                    "goal": "상태 저장 도구를 공개한다.",
                    "description": "  PRD 출처: FR-1  ",
                    "next_action": "MCP 서버를 구현한다.",
                    "acceptance_criteria": ["MCP Client 통합 테스트가 통과한다."],
                },
            )
            work_item = work_result.structured_content
            ready_result = await client.call_tool(
                "change_work_item_state",
                {
                    "work_item_id": work_item["id"],
                    "status": "ready",
                    "reason": "구현 준비 완료",
                    "next_action": "MCP 서버를 구현한다.",
                },
            )
            context_result = await client.call_tool(
                "get_work_context", {"work_item_id": work_item["id"]}
            )

        self.assertFalse(feature_result.is_error)
        self.assertFalse(work_result.is_error)
        self.assertEqual(work_item["description"], "PRD 출처: FR-1")
        self.assertEqual(ready_result.structured_content["status"], "ready")
        self.assertEqual(
            context_result.structured_content["work_item"]["id"], work_item["id"]
        )
        self.assertEqual(
            context_result.structured_content["acceptance_criteria"][0]["status"],
            "pending",
        )

    async def test_codex_can_create_a_complete_ready_work_item_through_mcp(self) -> None:
        async with Client(create_server(self.database_path)) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "create_ready_work_item",
                {
                    "title": "대화에서 완성 WI 생성",
                    "kind": "decision",
                    "goal": "대화에서 합의한 결정을 실행 가능한 작업으로 등록한다.",
                    "next_action": "등록된 결정의 후속 구현을 검토한다.",
                    "acceptance_criteria": ["WorkItem이 ready 상태다."],
                    "priority": "normal",
                },
            )

        self.assertIn("create_ready_work_item", {tool.name for tool in tools.tools})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["status"], "ready")
        self.assertEqual(result.structured_content["is_draft"], 0)

    async def test_codex_can_create_and_refine_a_draft_through_mcp(self) -> None:
        async with Client(create_server(self.database_path)) as client:
            draft_result = await client.call_tool(
                "create_draft_work_item",
                {
                    "title": "Draft 작업",
                    "kind": "research",
                    "goal": "초안을 실행 가능한 조사로 다듬는다.",
                    "description": "웹 콘솔에서 생성되는 메모다.",
                    "priority": "high",
                },
            )
            draft = draft_result.structured_content
            refine_result = await client.call_tool(
                "refine_draft_work_item",
                {
                    "work_item_id": draft["id"],
                    "next_action": "조사 범위를 정리한다.",
                    "acceptance_criteria": ["조사 결과를 문서로 남긴다."],
                },
            )

        self.assertFalse(draft_result.is_error)
        self.assertEqual(draft["is_draft"], 1)
        self.assertEqual(draft["priority"], "high")
        self.assertFalse(refine_result.is_error)
        self.assertEqual(refine_result.structured_content["status"], "ready")
        self.assertEqual(refine_result.structured_content["is_draft"], 0)
        self.assertEqual(refine_result.structured_content["priority"], "high")

    async def test_draft_priority_defaults_and_validation_through_mcp(self) -> None:
        async with Client(create_server(self.database_path)) as client:
            fields = {"title": "Priority", "kind": "research", "goal": "Validate priority"}
            default = await client.call_tool("create_draft_work_item", fields)
            self.assertFalse(default.is_error)
            self.assertEqual(default.structured_content["priority"], "normal")
            for priority in ("urgent", "high", "normal", "low"):
                with self.subTest(priority=priority):
                    result = await client.call_tool("create_draft_work_item", fields | {"priority": priority})
                    self.assertFalse(result.is_error)
                    self.assertEqual(result.structured_content["priority"], priority)
            invalid = await client.call_tool("create_draft_work_item", fields | {"priority": "critical"})
            self.assertTrue(invalid.is_error)

    async def test_codex_can_execute_verify_and_finish_work_through_mcp(self) -> None:
        work_item = state_store.create_work_item(
            title="MCP 실행 흐름",
            kind="implementation",
            goal="실행과 검증을 MCP 도구로 마친다.",
            next_action="구현을 시작한다.",
            acceptance_criteria=["MCP 실행 테스트가 통과한다."],
            actor="planner",
            database_path=self.database_path,
        )
        state_store.change_work_item_status(
            work_item["id"],
            "ready",
            next_action="구현을 시작한다.",
            actor="planner",
            reason="실행 준비 완료",
            database_path=self.database_path,
        )
        criterion_id = state_store.get_work_item_context(
            work_item["id"], database_path=self.database_path
        )["acceptance_criteria"][0]["id"]

        async with Client(create_server(self.database_path)) as client:
            run_result = await client.call_tool(
                "start_work",
                {
                    "work_item_id": work_item["id"],
                    "intent": "MCP 실행 흐름을 구현하고 검증한다.",
                    "recall_query": "MCP 실행 검증",
                    "trace_ref": "trace://mcp/run-1",
                },
            )
            run = run_result.structured_content
            self.assertEqual(run["intent"], "MCP 실행 흐름을 구현하고 검증한다.")
            self.assertEqual(run["recall_query"], "MCP 실행 검증")
            event = state_store.record_run_tool_event(
                run["id"], tool_use_id="mcp-test", tool_name="Bash", tool_family="bash",
                status="succeeded", exit_code=0, input_summary="run tests",
                result_summary="passed", database_path=self.database_path,
            )
            plan = {
                "schema_version": 2, "run_id": run["id"], "work_item_id": work_item["id"],
                "snapshot_max_seq": 1, "excluded_event_ids": [],
                "decisions": [{
                    "event_id": event["id"], "decision": "artifact_evidence", "reason": "test result",
                    "artifact": {"kind": "test_run", "verification_status": "passed",
                                 "summary": "MCP 실행 테스트 통과", "uri": "command:mcp-tests:20260827T082000Z"},
                    "evidence": [{"criterion_id": criterion_id, "result": "passed",
                                  "note": "MCP Client 통합 테스트", "reason": "verified"}],
                }],
            }
            await client.call_tool("save_review_plan", {"run_id": run["id"], "plan": plan})
            artifact_result = await client.call_tool(
                "apply_review_plan_event", {"run_id": run["id"], "event_id": event["id"]},
            )
            artifact = artifact_result.structured_content["artifact"]
            verify_result = artifact_result.structured_content["evidence"][0]
            await client.call_tool("finalize_review_plan", {"run_id": run["id"]})
            postflight_result = await client.call_tool(
                "get_postflight_status", {"work_item_id": work_item["id"]}
            )
            final_postflight_result = await client.call_tool(
                "get_postflight_status", {"work_item_id": work_item["id"], "view": "final"}
            )
            self.assertFalse(final_postflight_result.is_error)
            self.assertEqual(final_postflight_result.structured_content["running_run"],
                             {"id": run["id"], "status": "running"})
            self.assertEqual(final_postflight_result.structured_content["verification"],
                             postflight_result.structured_content["verification"])
            self.assertEqual(final_postflight_result.structured_content["pending_memory_candidate_ids"], [])
            self.assertNotIn("artifacts", final_postflight_result.structured_content)
            legacy_finish_result = await client.call_tool(
                "finish_work",
                {
                    "run_id": run["id"],
                    "outcome": "completed",
                    "summary": "이전 자동 완료 호출",
                    "reason": "거부되어야 한다.",
                },
            )
            conflicting_finish_result = await client.call_tool(
                "finish_work",
                {
                    "run_id": run["id"],
                    "outcome": "progressed",
                    "summary": "충돌하는 입력",
                    "reason": "거부되어야 한다.",
                    "completion_recommended": True,
                    "next_action": "직접 입력한 문구",
                },
            )
            finish_result = await client.call_tool(
                "finish_work",
                {
                    "run_id": run["id"],
                    "outcome": "progressed",
                    "summary": "MCP 실행과 검증을 완료했다.",
                    "reason": "모든 완료 조건 충족",
                    "completion_recommended": True,
                },
            )
            close_result = await client.call_tool(
                "close_work_item",
                {
                    "work_item_id": work_item["id"],
                    "reason": "사용자가 결과 확인 후 완료를 요청함",
                },
            )

        self.assertFalse(run_result.is_error)
        self.assertFalse(artifact_result.is_error)
        self.assertEqual(verify_result["criterion"]["status"], "passed")
        self.assertTrue(
            postflight_result.structured_content["verification"]["can_complete"]
        )
        self.assertTrue(legacy_finish_result.is_error)
        self.assertTrue(conflicting_finish_result.is_error)
        self.assertEqual(finish_result.structured_content["run"]["status"], "succeeded")
        self.assertEqual(finish_result.structured_content["work_item"]["status"], "ready")
        self.assertEqual(
            finish_result.structured_content["work_item"]["next_action"],
            state_store.COMPLETION_RECOMMENDED_NEXT_ACTION,
        )
        self.assertEqual(close_result.structured_content["status"], "done")

    async def test_codex_can_revise_planning_entities_through_mcp(self) -> None:
        feature = state_store.create_feature(
            title="초기 기능",
            goal="초기 목표",
            actor="planner",
            database_path=self.database_path,
        )
        work_item = state_store.create_work_item(
            feature_id=feature["id"],
            title="초기 작업",
            kind="implementation",
            goal="초기 작업 목표",
            actor="planner",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            feature_result = await client.call_tool(
                "update_feature",
                {
                    "feature_id": feature["id"],
                    "title": "MCP 기능",
                    "priority": "urgent",
                    "status": "active",
                    "reason": "구현 시작",
                },
            )
            work_result = await client.call_tool(
                "revise_work_item",
                {
                    "work_item_id": work_item["id"],
                    "title": "MCP 도구 구현",
                    "priority": "high",
                    "next_action": "MCP 도구를 구현한다.",
                },
            )
            added_result = await client.call_tool(
                "manage_criterion",
                {
                    "action": "add",
                    "work_item_id": work_item["id"],
                    "description": "MCP 통합 테스트가 통과한다.",
                },
            )
            criterion_id = added_result.structured_content["id"]
            revised_result = await client.call_tool(
                "manage_criterion",
                {
                    "action": "revise",
                    "criterion_id": criterion_id,
                    "description": "전체 MCP 통합 테스트가 통과한다.",
                },
            )
            waived_result = await client.call_tool(
                "manage_criterion",
                {
                    "action": "waive",
                    "criterion_id": criterion_id,
                    "reason": "초기 프로토타입에서는 제외",
                },
            )

        self.assertEqual(feature_result.structured_content["status"], "active")
        self.assertEqual(feature_result.structured_content["priority"], "urgent")
        self.assertEqual(work_result.structured_content["title"], "MCP 도구 구현")
        self.assertEqual(
            revised_result.structured_content["description"],
            "전체 MCP 통합 테스트가 통과한다.",
        )
        self.assertEqual(waived_result.structured_content["status"], "waived")

    async def test_codex_can_progress_work_without_completing_it_through_mcp(self) -> None:
        work_item = state_store.create_work_item(
            title="설계 세션 이어가기",
            kind="decision",
            goal="여러 세션에서 정책을 확정한다.",
            next_action="첫 정책을 검토한다.",
            actor="planner",
            database_path=self.database_path,
        )
        state_store.change_work_item_status(
            work_item["id"],
            "ready",
            next_action="첫 정책을 검토한다.",
            actor="planner",
            reason="설계 준비 완료",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            run_result = await client.call_tool(
                "start_work",
                {
                    "work_item_id": work_item["id"],
                    "intent": "미완료 작업을 한 단계 진행한다.",
                    "recall_query": "작업 진행 상태",
                },
            )
            finish_result = await client.call_tool(
                "finish_work",
                {
                    "run_id": run_result.structured_content["id"],
                    "outcome": "progressed",
                    "summary": "첫 정책을 확정했다.",
                    "reason": "이번 세션 목표 달성",
                    "next_action": "다음 정책을 검토한다.",
                },
            )

        self.assertFalse(finish_result.is_error)
        self.assertEqual(finish_result.structured_content["run"]["status"], "succeeded")
        self.assertEqual(finish_result.structured_content["work_item"]["status"], "ready")
        self.assertEqual(
            finish_result.structured_content["work_item"]["next_action"],
            "다음 정책을 검토한다.",
        )

    async def test_codex_can_finish_each_non_success_outcome_through_mcp(
        self,
    ) -> None:
        cases = (
            ("retry_needed", "failed", "ready", "다음 Run에서 다시 검증한다.", None),
            (
                "blocked",
                "interrupted",
                "blocked",
                "권한 승인 후 재개한다.",
                "권한 승인 대기",
            ),
            ("interrupted", "interrupted", "ready", "중단 지점부터 재개한다.", None),
            ("cancelled", "cancelled", "cancelled", None, None),
        )

        async with Client(create_server(self.database_path)) as client:
            for index, (
                outcome,
                expected_run_status,
                expected_work_item_status,
                next_action,
                block_reason,
            ) in enumerate(cases, start=1):
                with self.subTest(outcome=outcome):
                    work_item = state_store.create_work_item(
                        title=f"종료 결과 {outcome}",
                        kind="implementation",
                        goal=f"{outcome} 종료 결과를 검증한다.",
                        next_action="종료 결과를 검증한다.",
                        actor="planner",
                        database_path=self.database_path,
                    )
                    state_store.change_work_item_status(
                        work_item["id"],
                        "ready",
                        next_action="종료 결과를 검증한다.",
                        actor="planner",
                        reason="종료 검증 준비 완료",
                        database_path=self.database_path,
                    )
                    run_result = await client.call_tool(
                        "start_work",
                        {
                            "work_item_id": work_item["id"],
                            "intent": f"{outcome} 종료 흐름을 검증한다.",
                            "recall_query": f"종료 결과 {index}",
                        },
                    )
                    finish_result = await client.call_tool(
                        "finish_work",
                        {
                            "run_id": run_result.structured_content["id"],
                            "outcome": outcome,
                            "summary": f"{outcome} 상태로 종료했다.",
                            "reason": f"{outcome} 조건을 확인했다.",
                            "termination_reason": f"{outcome} 종료 사유",
                            "next_action": next_action,
                            "block_reason": block_reason,
                        },
                    )

                    self.assertFalse(finish_result.is_error)
                    self.assertEqual(
                        finish_result.structured_content["run"]["status"],
                        expected_run_status,
                    )
                    self.assertEqual(
                        finish_result.structured_content["run"]["termination_reason"],
                        f"{outcome} 종료 사유",
                    )
                    self.assertEqual(
                        finish_result.structured_content["work_item"]["status"],
                        expected_work_item_status,
                    )
                    self.assertEqual(
                        finish_result.structured_content["work_item"]["next_action"],
                        next_action,
                    )
                    self.assertEqual(
                        finish_result.structured_content["work_item"]["block_reason"],
                        block_reason,
                    )

    async def test_codex_can_recover_user_confirmed_abandoned_work_through_mcp(self) -> None:
        work_item = state_store.create_work_item(
            title="중단 작업 복구",
            kind="maintenance",
            goal="사용자 확인 후 잠긴 작업을 복구한다.",
            next_action="복구 흐름을 구현한다.",
            actor="planner",
            database_path=self.database_path,
        )
        state_store.change_work_item_status(
            work_item["id"],
            "ready",
            next_action="복구 흐름을 구현한다.",
            actor="planner",
            reason="구현 준비 완료",
            database_path=self.database_path,
        )
        run = state_store.start_run(
            work_item["id"],
            intent="중단된 MCP 작업을 시작한다.",
            recall_query="MCP 중단 복구",
            actor="codex",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "recover_abandoned_work",
                {
                    "work_item_id": work_item["id"],
                    "expected_run_id": run["id"],
                    "user_confirmation": "confirmed",
                },
            )

        self.assertIn("recover_abandoned_work", {tool.name for tool in tools.tools})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["run"]["status"], "interrupted")
        self.assertEqual(result.structured_content["work_item"]["status"], "ready")

    async def test_codex_can_capture_and_list_memory_candidates_through_mcp(self) -> None:
        work_item = state_store.create_work_item(
            title="기억 후보 MCP",
            kind="research",
            goal="장기 기억 후보를 도구로 관리한다.",
            next_action="후보를 수집한다.",
            actor="planner",
            database_path=self.database_path,
        )
        state_store.change_work_item_status(
            work_item["id"],
            "ready",
            next_action="후보를 수집한다.",
            actor="planner",
            reason="수집 준비 완료",
            database_path=self.database_path,
        )
        run = state_store.start_run(
            work_item["id"],
            intent="장기 기억 후보를 기록한다.",
            recall_query="장기 기억 후보",
            actor="codex",
            database_path=self.database_path,
        )

        async with Client(create_server(self.database_path)) as client:
            first_source = await client.call_tool(
                "create_memory_candidate",
                {
                    "run_id": run["id"],
                    "proposed_type": "command",
                    "title": "전체 테스트 명령",
                    "content": "uv run python -m unittest discover -s tests -v",
                    "keywords": ["MCP", "test", "mcp"],
                },
            )
            second_source = await client.call_tool(
                "create_memory_candidate",
                {
                    "run_id": run["id"],
                    "proposed_type": "general",
                    "title": "일회성 내용",
                    "content": "이번 실행에서만 필요하다.",
                    "keywords": ["temporary"],
                },
            )
            pending_result = await client.call_tool(
                "list_memory_candidates", {"run_id": run["id"]}
            )

        self.assertEqual(len(pending_result.structured_content["candidates"]), 2)
        self.assertEqual(first_source.structured_content["keywords"], ["mcp", "test"])
        self.assertEqual(first_source.structured_content["status"], "pending")
        self.assertEqual(second_source.structured_content["status"], "pending")

    async def test_stdio_server_exposes_the_agreed_tool_interface(self) -> None:
        state_store.create_work_item(
            title="stdio 확인 작업",
            kind="verification",
            goal="Codex와 같은 전송 방식으로 서버를 확인한다.",
            actor="test",
            database_path=self.database_path,
        )
        environment = dict(os.environ)
        environment["HARNESS_STATE_DB"] = str(self.database_path)
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "src.harness.mcp_server"],
            cwd=Path(__file__).resolve().parents[1],
            env=environment,
        )

        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                missing = await session.call_tool("get_work_context", {"work_item_id": "WI-missing"})
                self.assertTrue(missing.is_error)
                self.assertIn("[not_found]", missing.content[0].text)
                self.assertIn("WI-missing", missing.content[0].text)
                status = await session.call_tool(
                    "get_project_status",
                    {"next_limit": 5, "activity_limit": 5},
                )

        expected_tools = {
            "list_run_tool_events", "save_review_plan", "get_review_plan", "apply_review_plan_event",
            "finalize_review_plan", "get_run_review_status", "delete_review_plan",
            "list_runs_with_unreviewed_tool_events", "get_run_review_context",
            "recover_review_plan", "apply_unplanned_review_recovery",
            "get_project_status",
            "search_work_items",
            "get_work_context",
            "create_work_item_memo",
            "get_postflight_status",
            "list_features",
            "create_feature",
            "update_feature",
            "create_work_item",
            "create_ready_work_item",
            "create_draft_work_item",
            "refine_draft_work_item",
            "pause_auto_run_before_work",
            "revise_work_item",
            "change_work_item_state",
            "close_work_item",
            "manage_criterion",
            "start_work",
            "resolve_artifact",
            "verify_criterion",
            "finish_work",
            "recover_abandoned_work",
            "create_memory_candidate",
            "list_memory_candidates",
        }
        self.assertEqual({tool.name for tool in tools.tools}, expected_tools)
        self.assertEqual(status.structured_content["progress"]["total_work_items"], 1)


if __name__ == "__main__":
    unittest.main()
