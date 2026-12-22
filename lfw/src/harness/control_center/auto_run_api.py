"""Queue auto-run sessions and supervise the worker process launched by the console."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from .. import auto_run, auto_run_publish, shared_paths, state_store


class SessionItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    work_item_id: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$")


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SessionItemRequest] = Field(min_length=1)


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


def _session_detail(db: sqlite3.Connection, session_id: str) -> dict:
    session = state_store._require_row(
        db,
        "SELECT id, status, branch_name, pause_reason, publish_status, pr_url, publish_error, created_at, updated_at, worker_pid, worker_process_started_at FROM auto_run_sessions WHERE id = ?",
        (session_id,), "auto-run session",
    )
    items = [
        dict(row) for row in db.execute(
            """
            SELECT i.work_item_id, i.sort_order, i.model, i.status, i.commit_id, i.codex_thread_id,
                   w.title, w.status AS wi_status, r.id AS last_run_id, r.status AS last_run_status,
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
        SELECT q.kind, r.status AS run_status, r.termination_reason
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
    return {
        **session, "items": items,
        "current_work_item_id": current["work_item_id"] if current else None,
        "pause_message": _pause_message(session["pause_reason"], last_request),
        "resume_kind": resume_kind,
        "resume_final_run_id": current["final_check_run_id"] if resume_kind == "final_check" else None,
        "process_problem": process_problem,
    }


def create_router() -> APIRouter:
    router = APIRouter(prefix="/api/auto-run")

    @router.get("")
    def overview(request: Request) -> dict:
        database = request.app.state.database_path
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
                    SELECT id, title, status, is_draft FROM work_items
                    WHERE (is_draft = 0 AND status IN ('ready', 'in_progress')) OR (is_draft = 1 AND status = 'backlog') ORDER BY created_at, id
                    """
                )
                if row["is_draft"] or row["status"] == "ready" or row["id"] in assignments
            ]
            sessions = [dict(row) for row in db.execute(
                "SELECT id, status, created_at FROM auto_run_sessions ORDER BY created_at DESC, rowid DESC"
            )]
        finally:
            db.close()
        return {"work_items": items, "sessions": sessions}

    @router.get("/sessions/{session_id}")
    def detail(session_id: str, request: Request) -> dict:
        auto_run.reconcile_worker_exit(request.app.state.database_path, session_id)
        db = state_store.open_database(request.app.state.database_path)
        try:
            db.execute("BEGIN")
            return _session_detail(db, session_id)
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
            request.app.state.project_root,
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
