"""Queue auto-run sessions and supervise the worker process launched by the console."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from .. import auto_run, auto_run_publish, shared_paths, state_store
from . import codex_models


class SessionItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    work_item_id: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$")
    reasoning_effort: str | None = Field(default=None, max_length=40, pattern=r"^[a-z][a-z0-9_-]*$")


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    items: list[SessionItemRequest] = Field(min_length=1)
    name: str | None = Field(default=None, max_length=100)


def _record_launch_failure(
    database: Path, session_id: str, reason: str, worker_pid: int | None = None,
) -> None:
    with state_store._transaction(database) as db:
        owned = db.execute(
            """
            SELECT status, pause_reason FROM auto_run_sessions WHERE id = ?
              AND (status = 'queued' OR (status IN ('running', 'pause_requested') AND worker_pid = ?))
            """,
            (session_id, worker_pid),
        ).fetchone()
        if owned:
            if owned["status"] == "queued":
                pending = auto_run._open_request(db, session_id)
                if pending is not None and pending["status"] == "pending" and pending["codex_pid"] is None:
                    auto_run._cancel_request(db, pending, reason)
            auto_run._pause_session(db, session_id, owned["pause_reason"] or reason)


def _watch_worker(worker: subprocess.Popen, database: Path, session_id: str) -> None:
    exit_code = worker.wait()
    _record_launch_failure(database, session_id, f"오토런 워커 종료 (종료 코드 {exit_code}).", worker.pid)


def _launch_worker(database: Path, session_id: str, memory_database: Path) -> None:
    log_path = database.parent / "auto-run" / "logs" / f"{session_id}.log"
    env = os.environ.copy()
    env.pop("HARNESS_STATE_DATABASE", None)
    env.pop(auto_run.REQUEST_ENV, None)
    env["HARNESS_STATE_DB"] = str(database)
    env["HARNESS_MEMORY_DB_PATH"] = str(memory_database.resolve())
    if database != shared_paths.STATE_DATABASE.resolve():
        env.setdefault("HARNESS_BINDINGS_DIRECTORY", str(database.parent / "auto-run" / "bindings"))
    command = [sys.executable, "-m", "src.harness.auto_run", "--start-session", session_id]
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            print(f"Launching auto-run worker for session {session_id}", file=log, flush=True)
            worker = subprocess.Popen(
                command,
                cwd=shared_paths.HARNESS_ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
    except OSError as error:
        _record_launch_failure(database, session_id, f"오토런 워커 시작 실패 ({error}).")
        return
    Thread(target=_watch_worker, args=(worker, database, session_id), daemon=True).start()


def _pause_message(reason: str | None, last_request: sqlite3.Row | None) -> str | None:
    if not reason:
        return None
    if reason.startswith("Stopped after current Run"):
        return "중지 요청에 따라 현재 작업을 마감하고 일시정지했습니다."
    if reason.startswith("Cannot end:"):
        return "이전 실행의 종료를 확인할 수 없어 세션 종료를 보류했습니다."
    if reason.startswith("Draft refinement paused:"):
        return "Draft 구체화 중 확인이 필요합니다. " + reason.removeprefix("Draft refinement paused: ")
    if reason.startswith("Pre-Run recovery paused:"):
        return "과거 Run의 기록 복구에 확인이 필요합니다. " + reason.removeprefix("Pre-Run recovery paused: ")
    if reason.startswith("No progress in two consecutive Runs"):
        return "두 Run 연속으로 실질적인 진전이 없어 일시정지했습니다."
    if reason.startswith("Draft refinement did not start a Run"):
        return "Draft 구체화를 완료하거나 첫 Run을 시작하지 못했습니다. 상세 오류를 확인해 주세요."
    if reason.startswith("UPS did not claim auto-run request"):
        return "오토런 요청이 Codex 턴에 연결되지 않았습니다. 프로젝트 신뢰 상태와 Codex /hooks의 하네스 훅 승인을 확인해 주세요."
    if reason.startswith("오토런 워커 시작 실패"):
        return "오토런 워커를 시작하지 못했습니다. 상세 오류를 확인해 주세요."
    if reason.startswith("Codex start failed"):
        return "Codex를 시작하지 못했습니다. 실행 환경과 상세 오류를 확인해 주세요."
    if reason.startswith("Cannot resume: previous"):
        if "process is unknown" in reason:
            return "이전 작업의 종료 여부를 확인할 수 없습니다."
        if "process is alive" in reason or "process is running" in reason:
            return "이전 작업이 실행 중입니다. 종료 후 재개해 주세요."
    if reason.startswith("Cannot confirm that the previous final check process exited"):
        return "이전 최종 검토 프로세스의 종료 여부를 확인할 수 없습니다."
    if reason.startswith("Use --resume-final-check"):
        return "최종 검토가 중단되었습니다. 최종 검토를 재개해 주세요."
    if reason.startswith(("git ", "Git ", "Worktree contents", "Staged Git", "WI commit", "Next WorkItem requires")):
        return "Git 작업에 실패했습니다. 상세 원인을 확인해 주세요."
    if last_request is not None and (
        reason == last_request["termination_reason"]
        or reason.startswith("Codex did not complete its auto-run")
    ):
        if last_request["run_status"] == "interrupted":
            if last_request["kind"] == "final_check":
                return "최종 검토가 중단되었습니다. 최종 검토를 재개해 주세요."
            return "작업이 중단되었습니다. 세션을 재개할 수 있습니다."
        if last_request["kind"] == "final_check" and last_request["run_status"] == "failed":
            return "최종 검토를 통과하지 못했습니다. 실패 내용을 확인해 주세요."
    return "오토런 세션이 일시정지되었습니다. 상세 원인을 확인해 주세요."


def _live_activity(log: Path, request_id: str) -> list[dict]:
    """Read a bounded log tail and expose only recognized tool activity."""
    try:
        with log.open("rb") as stream:
            start = max(0, stream.seek(0, os.SEEK_END) - 512 * 1024)
            stream.seek(start)
            data = stream.read(512 * 1024)
    except OSError:
        return []
    lines = data.split(b"\n")
    activity = {}
    matched = False
    tool_labels = {
        "command_execution": "명령 실행", "mcp_tool_call": "MCP 도구 호출",
        "tool_call": "도구 호출", "web_search": "웹 검색", "file_change": "파일 변경",
    }
    for line in lines[bool(start):-1]:
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "harness.auto_run.turn_started":
            matched = event.get("request_id") == request_id
            activity.clear()
        if not matched or event_type not in ("item.started", "item.updated", "item.completed"):
            continue
        item = event.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        label = tool_labels.get(item.get("type"))
        if not label:
            continue
        if item["type"] == "file_change":
            changes = item.get("changes")
            if isinstance(changes, list) and len(changes) == 1 and isinstance(changes[0], dict):
                path = changes[0].get("path")
                if isinstance(path, str) and path:
                    action = {"add": "생성", "delete": "삭제", "update": "수정"}.get(str(changes[0].get("kind")), "변경")
                    label = f"{Path(path).name[:80]} {action}"
        status = "running"
        if event_type == "item.completed":
            status = "failed" if item.get("status") == "failed" or item.get("exit_code") not in (None, 0) else "completed"
        activity[item["id"]] = {"label": label, "status": status}
    return list(activity.values())[-20:]


def _session_detail(db: sqlite3.Connection, session_id: str) -> dict:
    session = state_store._require_row(
        db,
        "SELECT id, name, status, branch_name, pause_reason, publish_status, pr_url, publish_error, created_at, updated_at, worker_pid, worker_process_started_at FROM auto_run_sessions WHERE id = ?",
        (session_id,), "auto-run session",
    )
    items = [
        dict(row) for row in db.execute(
            """
            SELECT i.work_item_id, i.sort_order, i.model, i.reasoning_effort, i.status, i.commit_id, i.codex_thread_id,
                   w.title, w.goal, w.is_draft, w.status AS wi_status, r.id AS last_run_id, r.status AS last_run_status,
                   r.summary AS last_run_summary, i.final_check_run_id, f.status AS final_check_status
            FROM auto_run_session_items i JOIN work_items w ON w.id = i.work_item_id
            LEFT JOIN runs r ON r.id = i.last_run_id
            LEFT JOIN runs f ON f.id = i.final_check_run_id
            WHERE i.session_id = ? ORDER BY i.sort_order
            """,
            (session_id,),
        )
    ]
    current = next((item for item in items if item["status"] != "completed"), None)
    last_request = db.execute(
        """
        SELECT q.id, q.kind, q.run_id, q.status, r.status AS run_status, r.termination_reason
        FROM auto_run_execution_requests q LEFT JOIN runs r ON r.id = q.run_id
        WHERE q.session_id = ? AND q.work_item_id = ?
        ORDER BY q.created_at DESC, q.rowid DESC LIMIT 1
        """,
        (session_id, current["work_item_id"] if current else None),
    ).fetchone()
    resume_kind = None
    if session["status"] == "paused" and current:
        if current["final_check_status"] == "interrupted":
            resume_kind = "final_check"
        elif current["final_check_status"] not in ("failed", "cancelled"):
            resume_kind = "work"
    open_request = auto_run._open_request(db, session_id) if session["status"] == "paused" else None
    process_problem = None
    worker_pid = session.pop("worker_pid")
    worker_started_at = session.pop("worker_process_started_at")
    if session["status"] == "paused" and worker_pid is not None:
        worker_status = auto_run._process_status(worker_pid, worker_started_at)
        if worker_status != "exited":
            process_problem = "이전 워커가 실행 중입니다." if worker_status == "alive" else "이전 워커의 종료 여부를 확인할 수 없습니다."
    if open_request is not None and not process_problem:
        process_status = auto_run._process_status(open_request["codex_pid"], open_request["codex_process_started_at"])
        if process_status != "exited":
            process_problem = "이전 Codex가 실행 중입니다." if process_status == "alive" else "이전 Codex의 종료 여부를 확인할 수 없습니다."
    if resume_kind == "final_check" and not process_problem:
        previous = db.execute(
            "SELECT codex_pid, codex_process_started_at FROM auto_run_execution_requests WHERE run_id = ?",
            (current["final_check_run_id"],),
        ).fetchone()
        if previous is None or auto_run._process_status(previous["codex_pid"], previous["codex_process_started_at"]) != "exited":
            process_problem = "이전 최종 검토 프로세스의 종료 여부를 확인할 수 없습니다."
    by_id = {item["work_item_id"]: item for item in items}
    for item in items:
        item["runs"] = []
        item["criteria"] = []
    for row in db.execute(
        """SELECT q.work_item_id, q.kind, r.id, r.status, r.started_at, r.ended_at, r.summary
           FROM auto_run_execution_requests q JOIN runs r ON r.id = q.run_id
           WHERE q.session_id = ? ORDER BY r.started_at, q.rowid""", (session_id,),
    ):
        by_id[row["work_item_id"]]["runs"].append(dict(row))
    for row in db.execute(
        """SELECT a.work_item_id, a.description, a.status FROM acceptance_criteria a
           JOIN auto_run_session_items i ON a.work_item_id = i.work_item_id
           WHERE i.session_id = ? ORDER BY a.sort_order""", (session_id,),
    ):
        by_id[row["work_item_id"]]["criteria"].append(dict(row))
    return {
        **session, "items": items,
        "current_request": dict(last_request) if last_request else None,
        "current_work_item_id": current["work_item_id"] if current else None,
        "pause_message": _pause_message(session["pause_reason"], last_request),
        "resume_kind": resume_kind,
        "resume_final_run_id": current["final_check_run_id"] if resume_kind == "final_check" else None,
        "process_problem": process_problem,
    }


def create_router() -> APIRouter:
    router = APIRouter(prefix="/api/auto-run")

    @router.get("/models")
    def models(request: Request) -> dict:
        try:
            return codex_models.list_models(request.app.state.project_root)
        except (OSError, RuntimeError, TimeoutError, ValueError, KeyError) as error:
            raise HTTPException(status_code=503, detail=f"Codex 모델 조회 실패: {error}") from error

    @router.get("")
    def overview(request: Request) -> dict:
        database = request.app.state.database_path
        auto_run.reconcile_worker_exit(database)
        db = state_store.open_database(database)
        try:
            db.execute("BEGIN")
            assignments = {
                row["work_item_id"]: row["session_id"]
                for row in db.execute(
                    """
                    SELECT i.work_item_id, i.session_id FROM auto_run_session_items i
                    JOIN auto_run_sessions s ON s.id = i.session_id
                    WHERE s.status IN ('queued', 'running', 'pause_requested', 'paused')
                    """
                )
            }
            items = [
                {**dict(row), "assigned_session_id": assignments.get(row["id"])}
                for row in db.execute(
                    """
                    SELECT id, title, goal, feature_id, status, is_draft FROM work_items
                    WHERE (is_draft = 0 AND status IN ('ready', 'in_progress')) OR (is_draft = 1 AND status = 'backlog') ORDER BY created_at, id
                    """
                )
                if row["is_draft"] or row["status"] == "ready" or row["id"] in assignments
            ]
            features = [dict(row) for row in db.execute("SELECT id, title FROM features ORDER BY created_at, id")]
            sessions = [dict(row) for row in db.execute(
                """
                SELECT s.id, s.name, s.status, s.created_at, s.updated_at,
                       s.pause_reason, s.publish_status, s.pr_url, s.publish_error,
                       COUNT(i.work_item_id) AS total_wi_count,
                       COUNT(CASE WHEN i.status = 'completed' THEN 1 END) AS completed_wi_count,
                       CASE WHEN s.status = 'completed' THEN COALESCE(MAX(i.updated_at), s.updated_at)
                            WHEN s.status IN ('paused', 'cancelled') THEN s.updated_at END AS elapsed_until
                FROM auto_run_sessions s LEFT JOIN auto_run_session_items i ON i.session_id = s.id
                GROUP BY s.id ORDER BY s.created_at DESC, s.rowid DESC
                """
            )]
            timelines = {session["id"]: [] for session in sessions}
            for row in db.execute(
                """
                WITH upcoming AS (
                    SELECT i.*, ROW_NUMBER() OVER (PARTITION BY i.session_id ORDER BY
                        CASE WHEN s.status = 'completed' THEN -i.sort_order ELSE i.sort_order END) AS position,
                        s.status AS session_status
                    FROM auto_run_session_items i JOIN auto_run_sessions s ON s.id = i.session_id
                    WHERE i.status <> 'completed' OR s.status = 'completed'
                )
                SELECT u.session_id, u.work_item_id, u.status, u.model, u.reasoning_effort, w.title, w.goal, w.is_draft,
                       (SELECT q.kind FROM auto_run_execution_requests q
                        WHERE q.session_id = u.session_id AND q.work_item_id = u.work_item_id
                        ORDER BY q.created_at DESC, q.rowid DESC LIMIT 1) AS request_kind
                FROM upcoming u JOIN work_items w ON w.id = u.work_item_id
                WHERE u.position <= CASE WHEN u.session_status = 'completed' THEN 1 ELSE 3 END
                ORDER BY u.session_id, u.position
                """
            ):
                item = dict(row)
                timelines[item.pop("session_id")].append(item)
            for session in sessions:
                session["timeline_items"] = timelines[session["id"]]
        finally:
            db.close()
        return {"work_items": items, "features": features, "sessions": sessions}

    @router.get("/sessions/{session_id}")
    def detail(session_id: str, request: Request) -> dict:
        auto_run.reconcile_worker_exit(request.app.state.database_path, session_id)
        db = state_store.open_database(request.app.state.database_path)
        try:
            db.execute("BEGIN")
            session = _session_detail(db, session_id)
            latest = session["current_request"]
            session["activity"] = _live_activity(
                request.app.state.database_path.parent / "auto-run" / "logs" / f"{session['id']}.log",
                latest["id"],
            ) if latest and session["status"] in ("running", "pause_requested", "paused") else []
            if latest and not session["activity"] and latest["run_id"]:
                session["activity"] = [dict(row) for row in db.execute(
                    """SELECT tool_family AS label, status FROM (
                           SELECT tool_family, status, run_seq FROM run_tool_events
                           WHERE run_id = ? ORDER BY run_seq DESC LIMIT 20
                       ) ORDER BY run_seq""", (latest["run_id"],),
                )]
            if session["status"] == "paused":
                for row in session["activity"]:
                    if row["status"] == "running":
                        row["status"] = "interrupted"
            return session
        finally:
            db.close()

    def check_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is not None and origin.rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(status_code=403, detail="Cross-origin auto-run requests are unsupported")

    @router.post("/sessions", status_code=status.HTTP_201_CREATED)
    def start(payload: SessionRequest, request: Request) -> dict:
        check_origin(request)
        database = request.app.state.database_path.resolve()
        session_id = auto_run.queue_session(
            database, [(item.work_item_id, item.model) for item in payload.items],
            request.app.state.project_root, name=payload.name,
            reasoning_efforts={item.work_item_id: item.reasoning_effort for item in payload.items},
        )
        _launch_worker(database, session_id, request.app.state.memory_database_path)
        return detail(session_id, request)

    @router.post("/sessions/{session_id}/stop")
    def stop(session_id: str, request: Request) -> dict:
        check_origin(request)
        auto_run.request_stop(request.app.state.database_path, session_id)
        return detail(session_id, request)

    @router.post("/sessions/{session_id}/resume")
    def resume(session_id: str, request: Request) -> dict:
        check_origin(request)
        database = request.app.state.database_path.resolve()
        auto_run.queue_resume(database, session_id)
        _launch_worker(database, session_id, request.app.state.memory_database_path)
        return detail(session_id, request)

    @router.post("/sessions/{session_id}/resume-final-check/{run_id}")
    def resume_final_check(session_id: str, run_id: str, request: Request) -> dict:
        check_origin(request)
        database = request.app.state.database_path.resolve()
        auto_run.queue_resume(database, session_id, final_run_id=run_id)
        _launch_worker(database, session_id, request.app.state.memory_database_path)
        return detail(session_id, request)

    @router.post("/sessions/{session_id}/end")
    def end(session_id: str, request: Request) -> dict:
        check_origin(request)
        auto_run.end_session(request.app.state.database_path, session_id)
        return detail(session_id, request)

    @router.post("/sessions/{session_id}/publish")
    def publish(session_id: str, request: Request) -> dict:
        check_origin(request)
        auto_run_publish.publish_session(request.app.state.database_path, session_id)
        return detail(session_id, request)

    return router
