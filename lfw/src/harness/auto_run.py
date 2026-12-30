"""Worker and UPS handoff for ordinary auto-run turns."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from . import auto_run_notifications, auto_run_publish, codex_usage, runtime_binding, shared_paths, state_store

REQUEST_ENV = "HARNESS_AUTO_RUN_REQUEST_ID"


def claim_request(
    database_path: str | Path,
    request_id: str,
    work_item_id: str,
    session_id: str,
    turn_id: str,
    cwd: str,
) -> dict[str, str | bool]:
    """Bind one pending worker request to the Codex thread and turn."""
    with state_store._transaction(database_path) as db:
        request = db.execute(
            """
            SELECT r.*, i.codex_thread_id FROM auto_run_execution_requests r
            JOIN auto_run_sessions s ON s.id = r.session_id
            JOIN auto_run_session_items i USING (session_id, work_item_id)
            WHERE r.id = ? AND r.work_item_id = ? AND s.status IN ('running', 'pause_requested')
              AND s.worktree_path = ? AND r.status IN ('pending', 'claimed')
              AND i.sort_order = (
                  SELECT MIN(sort_order) FROM auto_run_session_items
                  WHERE session_id = i.session_id AND status <> 'completed'
              )
            """,
            (request_id, work_item_id, str(Path(cwd).resolve())),
        ).fetchone()
        if request is None or request["codex_thread_id"] not in (None, session_id):
            raise state_store.ConflictError("No matching auto-run assignment")
        if request["status"] == "claimed":
            if (request["codex_session_id"], request["codex_turn_id"]) != (session_id, turn_id):
                raise state_store.ConflictError("Auto-run request is already bound to another turn")
        else:
            db.execute(
                """
                UPDATE auto_run_execution_requests
                SET status = 'claimed', codex_session_id = ?, codex_turn_id = ?, claimed_at = ?
                WHERE id = ?
                """,
                (session_id, turn_id, state_store._utc_now(), request_id),
            )
        return {**{field: request[field] for field in ("id", "session_id", "work_item_id", "kind")},
                "is_resume": bool(request["is_resume"])}


def _process_start(pid: int) -> tuple[str, str] | None:
    """Read process state and OS start time via the local ps utility."""
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "state=", "-o", "lstart="],
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    fields = result.stdout.strip().split(maxsplit=1)
    if result.returncode == 0 and len(fields) == 2:
        return fields[0], fields[1]
    return None


def _process_status(pid: int | None, started_at: str | None) -> str:
    if not pid or not started_at:
        return "unknown"
    observed = _process_start(pid)
    if observed is not None:
        state, observed_start = observed
        return "exited" if state.startswith("Z") or observed_start != started_at else "alive"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "exited"
    except OSError:
        pass
    return "unknown"


def _worker_identity() -> tuple[int, str]:
    pid = os.getpid()
    identity = _process_start(pid)
    if identity is None:
        raise state_store.ConflictError("Cannot determine current worker process start time")
    return pid, identity[1]


def _pause_session(db: sqlite3.Connection, session_id: str, reason: str | None) -> None:
    db.execute(
        """
        UPDATE auto_run_sessions
        SET status = 'paused', worker_pid = NULL, worker_process_started_at = NULL,
            pause_reason = ?, updated_at = ?
        WHERE id = ?
        """,
        (reason, state_store._utc_now(), session_id),
    )


def _cancel_request(
    db: sqlite3.Connection, request: Mapping[str, str | None], reason: str,
) -> None:
    """Settle this request and interrupt the exact Run it opened if still active."""
    # A request cancelled before UPS delivery must not lose the pending context.
    if request["is_resume"] and request["claimed_at"] is None:
        db.execute("UPDATE auto_run_sessions SET resume_context_pending = 1 WHERE id = ?",
                   (request["session_id"],))
    run_id = request["run_id"]
    if run_id is not None:
        run = state_store._require_row(
            db, "SELECT work_item_id, status FROM runs WHERE id = ?", (run_id,), "Run",
        )
        if run["work_item_id"] != request["work_item_id"]:
            raise state_store.ConflictError("Execution request references a Run for another WorkItem")
        if run["status"] == "running":
            state_store._interrupt_active_run(
                db, request["work_item_id"], expected_run_id=run_id, actor="auto_run_worker",
                summary="Codex exited before closing its auto-run.", reason=reason,
            )
    db.execute(
        "UPDATE auto_run_execution_requests SET status = 'cancelled', ended_at = ? WHERE id = ?",
        (state_store._utc_now(), request["id"]),
    )


class _StopRequested(state_store.ConflictError):
    """The worker has reached a boundary after a requested graceful stop."""


def request_stop(database_path: str | Path, session_id: str) -> None:
    """Prevent registration of subsequent turns without interrupting the current one."""
    with state_store._transaction(database_path) as db:
        result = db.execute(
            """
            UPDATE auto_run_sessions SET status = 'pause_requested', updated_at = ?
            WHERE id = ? AND status = 'running'
            """,
            (state_store._utc_now(), session_id),
        )
        if result.rowcount != 1:
            raise state_store.ConflictError("Only a running session can request a stop")


def reconcile_worker_exit(database_path: str | Path, session_id: str | None = None) -> None:
    """Expose a recoverable paused session when a previous worker is provably gone."""
    db = state_store.open_database(database_path)
    try:
        sessions = db.execute(
            """
            SELECT id, worker_pid, worker_process_started_at FROM auto_run_sessions
            WHERE status IN ('running', 'pause_requested') AND (? IS NULL OR id = ?)
            """, (session_id, session_id),
        ).fetchall()
    finally:
        db.close()
    for session in sessions:
        if _process_status(session["worker_pid"], session["worker_process_started_at"]) != "exited":
            continue
        with auto_run_notifications.session_transaction(database_path) as db:
            db.execute(
                """
                UPDATE auto_run_sessions SET status = 'paused', worker_pid = NULL,
                  worker_process_started_at = NULL,
                  pause_reason = COALESCE(pause_reason, 'Previous worker process exited before session closeout'),
                  updated_at = ?
                WHERE id = ? AND status IN ('running', 'pause_requested')
                  AND worker_pid = ? AND worker_process_started_at = ?
                """,
                (state_store._utc_now(), session["id"], session["worker_pid"], session["worker_process_started_at"]),
            )


def _open_request(db: sqlite3.Connection, session_id: str):
    return db.execute(
        """
        SELECT * FROM auto_run_execution_requests
        WHERE session_id = ? AND status IN ('pending', 'claimed')
        """, (session_id,),
    ).fetchone()


def _recover_open_request(db, request, item) -> str | None:
    if request is None:
        return None
    if not item or request["work_item_id"] != item["work_item_id"]:
        raise state_store.ConflictError("Open execution request belongs to a different WorkItem")
    codex_status = _process_status(request["codex_pid"], request["codex_process_started_at"])
    if codex_status != "exited":
        return f"Cannot resume: previous Codex process is {codex_status} (request {request['id']})"
    _cancel_request(db, request, "Previous Codex process exited before worker closeout")
    if item["codex_thread_id"] is None and request["codex_session_id"] is not None:
        db.execute(
            """
            UPDATE auto_run_session_items SET codex_thread_id = ?, updated_at = ?
            WHERE session_id = ? AND work_item_id = ?
            """,
            (request["codex_session_id"], state_store._utc_now(), request["session_id"], item["work_item_id"]),
        )
    return None


def end_session(database_path: str | Path, session_id: str) -> None:
    """Release the assignment only after confirming that execution has stopped."""
    reason = None
    with state_store._transaction(database_path) as db:
        session = state_store._require_row(
            db, "SELECT * FROM auto_run_sessions WHERE id = ?", (session_id,), "auto-run session",
        )
        if session["status"] != "paused":
            raise state_store.ConflictError("Only a paused session can be ended")
        if session["worker_pid"] is not None:
            worker_status = _process_status(session["worker_pid"], session["worker_process_started_at"])
            if worker_status != "exited":
                reason = f"Cannot end: previous worker process is {worker_status}"
        if reason is None:
            problem = _recover_open_request(db, _open_request(db, session_id), _current_item(db, session_id))
            if problem:
                reason = problem.replace("Cannot resume:", "Cannot end:", 1)
        if reason is None and db.execute(
            """
            SELECT 1 FROM runs r JOIN auto_run_session_items i ON i.work_item_id = r.work_item_id
            WHERE i.session_id = ? AND r.status = 'running'
            """, (session_id,),
        ).fetchone():
            reason = "Cannot end: a WorkItem still has an active Run"
        if reason is None:
            db.execute(
                """
                UPDATE auto_run_sessions SET status = 'cancelled', worker_pid = NULL,
                  worker_process_started_at = NULL, pause_reason = NULL, updated_at = ? WHERE id = ?
                """, (state_store._utc_now(), session_id),
            )
        else:
            db.execute("UPDATE auto_run_sessions SET pause_reason = ?, updated_at = ? WHERE id = ?",
                       (reason, state_store._utc_now(), session_id))
    if reason:
        raise state_store.ConflictError(reason)


def _resume(
    database_path: str | Path, session_id: str, *, final_run_id: str | None = None, queue: bool = False,
) -> tuple[str, str | None, bool]:
    """Confirm prior process exit and atomically grant this worker the session."""
    pid, started_at = (None, None) if queue else _worker_identity()
    reason = None
    reserved = None
    approved = False
    with auto_run_notifications.session_transaction(database_path) as db:
        session = state_store._require_row(
            db, "SELECT * FROM auto_run_sessions WHERE id = ?", (session_id,), "auto-run session",
        )
        if queue and session["status"] != "paused":
            raise state_store.ConflictError("Only a paused session can be resumed")
        if final_run_id is not None and session["status"] != "paused":
            raise state_store.ConflictError("Final check resume requires a paused session")
        if session["status"] == "queued":
            raise state_store.ConflictError("Queued auto-run sessions require --start-session")
        if session["status"] in ("completed", "cancelled"):
            raise state_store.ConflictError("Auto-run session has already ended")
        if session["status"] in ("running", "pause_requested") or session["worker_pid"] is not None:
            worker_status = _process_status(session["worker_pid"], session["worker_process_started_at"])
            if worker_status != "exited":
                raise state_store.ConflictError(f"Cannot resume: previous worker process is {worker_status}")
        item = _current_item(db, session_id)
        if item is None:
            raise state_store.ConflictError("Auto-run session has no unfinished WorkItem")
        request = _open_request(db, session_id)
        if request is not None and request["work_item_id"] != item["work_item_id"]:
            raise state_store.ConflictError("Open execution request belongs to a different WorkItem")
        if final_run_id is not None:
            if item["final_check_run_id"] != final_run_id or (request is not None and request["run_id"] != final_run_id):
                raise state_store.ConflictError("Expected the current interrupted final check and no open request")
            previous = state_store._require_row(
                db, """
                SELECT q.*, r.status AS run_status FROM auto_run_execution_requests q
                JOIN runs r ON r.id = q.run_id
                WHERE q.session_id = ? AND q.work_item_id = ? AND q.kind = 'final_check'
                  AND q.run_id = ? AND r.work_item_id = q.work_item_id
                """,
                (session_id, item["work_item_id"], final_run_id), "final check request",
            )
            if previous["run_status"] != "interrupted":
                raise state_store.ConflictError("Only an interrupted final check can be resumed")
            if _process_status(previous["codex_pid"], previous["codex_process_started_at"]) != "exited":
                raise state_store.ConflictError("Cannot confirm that the previous final check process exited")
            state_store._require_no_running_run(db, item["work_item_id"])
        reason = _recover_open_request(db, request, item)
        if reason is None:
            ready = db.execute(
                "SELECT 1 FROM work_items WHERE id = ? AND ((status = 'ready' AND is_draft = 0) OR (status = 'backlog' AND is_draft = 1))",
                (item["work_item_id"],),
            ).fetchone()
            if ready is None:
                reason = "Cannot resume: assigned WorkItem is not ready or an eligible Draft"
        if reason is None and item["final_check_run_id"] and final_run_id is None:
            current = state_store._require_row(
                db, "SELECT status, termination_reason FROM runs WHERE id = ?",
                (item["final_check_run_id"],), "current final check",
            )
            approved = current["status"] == "succeeded"
            if current["status"] == "interrupted":
                reason = f"Use --resume-final-check {session_id} {item['final_check_run_id']}"
            elif not approved:
                reason = current["termination_reason"] or "Final check did not approve completion"
        if reason is None:
            db.execute(
                """
                UPDATE auto_run_sessions SET status = ?, worker_pid = ?,
                  worker_process_started_at = ?, pause_reason = NULL, resume_context_pending = 1, updated_at = ?
                WHERE id = ?
                """,
                ("queued" if queue else "running", pid, started_at, state_store._utc_now(), session_id),
            )
            if final_run_id is not None:
                reserved = _register_request(db, item, "final_check")
        else:
            _pause_session(db, session_id, reason)
    if reason is not None:
        raise state_store.ConflictError(reason)
    return item["work_item_id"], reserved, approved


def resume_session(database_path: str | Path, session_id: str) -> str:
    work_item_id, _, _ = _resume(database_path, session_id)
    return work_item_id


def queue_resume(database_path: str | Path, session_id: str, *, final_run_id: str | None = None) -> None:
    _resume(database_path, session_id, final_run_id=final_run_id, queue=True)


def _git(worktree: str | Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(worktree), *args], env=env,
        capture_output=True, text=True, check=False, timeout=20,
    )
    if result.returncode != 0:
        raise state_store.ConflictError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _clean_base(worktree: str | Path) -> str | None:
    try:
        if not _git(worktree, "status", "--porcelain", "--untracked-files=all"):
            return _git(worktree, "rev-parse", "HEAD")
    except state_store.ConflictError:
        pass
    return None


def _worktree_snapshot(worktree: str) -> str:
    """Hash the Git contents the review will inspect without staging user files."""
    with TemporaryDirectory(prefix="harness-review-index-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        _git(worktree, "read-tree", "HEAD", env=env)
        _git(worktree, "add", "-A", env=env)
        return _git(worktree, "write-tree", env=env)


def _register_request(db, item, kind: str) -> str:
    request_id = str(uuid4())
    pending = db.execute("SELECT resume_context_pending FROM auto_run_sessions WHERE id = ?",
                         (item["session_id"],)).fetchone()[0]
    db.execute(
        """
        INSERT INTO auto_run_execution_requests
          (id, session_id, work_item_id, kind, status, created_at, is_resume)
        VALUES (?, ?, ?, ?, 'pending', ?, ?)
        """,
        (request_id, item["session_id"], item["work_item_id"], kind, state_store._utc_now(), pending),
    )
    db.execute("UPDATE auto_run_sessions SET resume_context_pending = 0 WHERE id = ?", (item["session_id"],))
    return request_id


def _reserve_final_check(database_path: Path, session_id: str, work_item_id: str) -> str | None:
    with state_store._transaction(database_path) as db:
        item = _owned_ready_item(db, session_id, work_item_id, allow_draft=True)
        if item["is_draft"]:
            return None
        # A cancelled launch with no Run can be replaced by ordinary resume.
        existing = db.execute(
            """
            SELECT 1 FROM auto_run_execution_requests
            WHERE session_id = ? AND work_item_id = ? AND kind = 'final_check'
              AND (run_id IS NOT NULL OR status <> 'cancelled')
            """,
            (session_id, work_item_id),
        ).fetchone()
        successful_work = db.execute(
            """
            SELECT 1 FROM auto_run_execution_requests q JOIN runs r ON r.id = q.run_id
            WHERE q.session_id = ? AND q.work_item_id = ? AND q.kind = 'work'
              AND r.status = 'succeeded' AND r.id = ?
            """,
            (session_id, work_item_id, item["last_run_id"]),
        ).fetchone()
        _, issues = state_store._completion_issues(db, work_item_id)
        if existing or not successful_work or issues:
            return None
        return _register_request(db, item, "final_check")


def _commit_reviewed_changes(worktree: str, item, request) -> str | None:
    base = item["base_head"]
    if base is None:
        raise state_store.ConflictError("WI commit requires a clean Git worktree when the WorkItem starts")
    tree = request["review_tree"]
    if not tree or _worktree_snapshot(worktree) != tree:
        raise state_store.ConflictError("Worktree contents changed during or after the final check")
    head = _git(worktree, "rev-parse", "HEAD")
    marker = f"Harness-final-check: {request['id']}"
    if head != base:
        # Recognize a commit created before a failed DB closeout.
        if (
            _git(worktree, "rev-parse", "HEAD^") == base
            and _git(worktree, "rev-parse", "HEAD^{tree}") == tree
            and marker in _git(worktree, "log", "-1", "--format=%B").splitlines()
        ):
            return head
        raise state_store.ConflictError("Git HEAD changed since the WorkItem started")
    if _git(worktree, "rev-parse", "HEAD^{tree}") == tree:
        return None
    # Stage only after verifying the reviewed tree and the original clean baseline.
    _git(worktree, "add", "-A")
    if _git(worktree, "write-tree") != tree:
        raise state_store.ConflictError("Staged Git contents differ from the final check snapshot")
    _git(worktree, "commit", "-m", f"Complete {item['work_item_id']}", "-m", marker)
    if _git(worktree, "rev-parse", "HEAD^{tree}") != tree:
        raise state_store.ConflictError("WI commit differs from the final check snapshot")
    return _git(worktree, "rev-parse", "HEAD")


def _current_item(db: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    return db.execute(
        """
        SELECT * FROM auto_run_session_items
        WHERE session_id = ? AND status <> 'completed' ORDER BY sort_order LIMIT 1
        """,
        (session_id,),
    ).fetchone()


def _check_branch(item) -> None:
    branch = item["branch_name"]
    if branch and _git(item["worktree_path"], "rev-parse", "--abbrev-ref", "HEAD") != branch:
        raise state_store.ConflictError("Git worktree is no longer on the auto-run session branch")


def _completion_context(db, session_id: str, work_item_id: str) -> tuple[dict, dict]:
    item = _owned_ready_item(db, session_id, work_item_id)
    request = state_store._require_row(
        db, """
        SELECT q.* FROM auto_run_execution_requests q JOIN runs r ON r.id = q.run_id
        WHERE q.session_id = ? AND q.work_item_id = ? AND q.kind = 'final_check'
          AND q.run_id = ? AND r.work_item_id = q.work_item_id AND r.status = 'succeeded'
          AND q.status IN ('closed', 'cancelled')
        """,
        (session_id, work_item_id, item["final_check_run_id"]), "approved final check",
    )
    state_store._require_no_running_run(db, work_item_id)
    state_store._validate_work_item_completion(db, work_item_id)
    return item, request


def _complete_item(database_path: Path, session_id: str, work_item_id: str) -> str | None:
    db = state_store.open_database(database_path)
    try:
        db.execute("BEGIN")
        item, request = _completion_context(db, session_id, work_item_id)
    finally:
        db.close()

    _check_branch(item)
    commit_id = _commit_reviewed_changes(item["worktree_path"], item, request)

    with state_store._transaction(database_path) as db:
        current_item, current_request = _completion_context(db, session_id, work_item_id)
        if any(current_item[key] != item[key] for key in (
            "final_check_run_id", "base_head", "worktree_path", "branch_name",
        )) or current_request != request:
            raise state_store.ConflictError("WI completion context changed during Git operations")
        state_store._close_work_item(
            db, work_item_id, actor="auto_run_worker", reason=f"Approved by {request['run_id']}",
        )
        now = state_store._utc_now()
        db.execute("UPDATE auto_run_sessions SET resume_context_pending = 0 WHERE id = ?", (session_id,))
        db.execute(
            """
            UPDATE auto_run_session_items SET status = 'completed', commit_id = ?, updated_at = ?
            WHERE session_id = ? AND work_item_id = ?
            """,
            (commit_id, now, session_id, work_item_id),
        )
        next_item = _current_item(db, session_id)
        if next_item is not None:
            return next_item["work_item_id"]
        db.execute(
            """
            UPDATE auto_run_sessions SET status = 'completed', updated_at = ?,
              worker_pid = NULL, worker_process_started_at = NULL, pause_reason = NULL WHERE id = ?
            """,
            (now, session_id),
        )
        return None


def _progress_snapshot(database_path: Path, session_id: str, work_item_id: str) -> tuple:
    """Compare durable WI progress without counting new Run or Artifact IDs."""
    db = state_store.open_database(database_path)
    try:
        db.execute("BEGIN")
        item = _owned_ready_item(db, session_id, work_item_id, allow_draft=True)
        wi = state_store._require_row(
            db, "SELECT is_draft, goal, next_action FROM work_items WHERE id = ?", (work_item_id,), "WorkItem",
        )
        criteria = tuple(tuple(row) for row in db.execute(
            "SELECT id, description, status FROM acceptance_criteria WHERE work_item_id = ? ORDER BY sort_order",
            (work_item_id,),
        ))
        evidence = tuple(tuple(row) for row in db.execute(
            """
            SELECT DISTINCT e.criterion_id, a.kind, a.verification_status
            FROM criterion_evidence e JOIN artifacts a ON a.id = e.artifact_id
            JOIN acceptance_criteria c ON c.id = e.criterion_id
            WHERE c.work_item_id = ?
            ORDER BY e.criterion_id, a.kind, a.verification_status
            """, (work_item_id,),
        ))
    finally:
        db.close()
    return tuple(wi.values()), criteria, evidence, _worktree_snapshot(item["worktree_path"])


def _run_until_final_check(
    database_path: Path, session_id: str, work_item_id: str,
    *, codex_args: Sequence[str], reserved: str | None, turn_limit: int | None,
) -> str | None:
    no_progress = 0
    turns = 0
    while reserved is None:
        before = _progress_snapshot(database_path, session_id, work_item_id)
        result = run_turn(database_path, session_id, work_item_id, codex_args=codex_args)
        print(json.dumps({"type": "harness.auto_run.finished", "session_id": session_id, **result}), flush=True)
        reserved = _reserve_final_check(database_path, session_id, work_item_id)
        if reserved is not None:
            break
        after = _progress_snapshot(database_path, session_id, work_item_id)
        no_progress = no_progress + 1 if before == after else 0
        if no_progress >= 2:
            raise state_store.ConflictError(f"No progress in two consecutive Runs ({work_item_id})")
        turns += 1
        if turn_limit is not None and turns >= turn_limit:
            return None
    return reserved


def _owned_ready_item(db, session_id: str, work_item_id: str, *, allow_draft: bool = False) -> dict:
    stopped = db.execute(
        "SELECT 1 FROM auto_run_sessions WHERE id = ? AND status = 'pause_requested' AND worker_pid = ?",
        (session_id, os.getpid()),
    ).fetchone()
    if stopped:
        raise _StopRequested("Stopped after current Run at user request")
    return state_store._require_row(
        db, """
        SELECT i.*, s.worktree_path, s.branch_name, w.is_draft FROM auto_run_session_items i
        JOIN auto_run_sessions s ON s.id = i.session_id
        JOIN work_items w ON w.id = i.work_item_id
        WHERE i.session_id = ? AND i.work_item_id = ? AND s.status = 'running'
          AND (w.status = 'ready' OR (? AND w.status = 'backlog' AND w.is_draft = 1)) AND s.worker_pid = ?
          AND i.sort_order = (
              SELECT MIN(sort_order) FROM auto_run_session_items
              WHERE session_id = i.session_id AND status <> 'completed'
          )
        """, (session_id, work_item_id, allow_draft, os.getpid()), "ready auto-run assignment",
    )


def create_session(
    database_path: str | Path, work_item_id: str, model: str, worktree: str | Path,
) -> str:
    """Assign one ready or Draft WorkItem to a new worker session."""
    return create_ordered_session(database_path, [(work_item_id, model)], worktree)


def create_ordered_session(
    database_path: str | Path, items: Sequence[tuple[str, str]], worktree: str | Path,
) -> str:
    """Assign ready or Draft WorkItems to this CLI worker."""
    try:
        branch_name = _git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    except state_store.ConflictError:
        branch_name = None
    return _save_session(database_path, items, str(uuid4()), worktree, branch_name, _worker_identity())


def queue_session(
    database_path: str | Path, items: Sequence[tuple[str, str]], project_root: Path, *, name: str | None = None,
    reasoning_efforts: dict[str, str | None] | None = None,
    usage_guard_enabled: bool = False, five_hour_min_remaining: int = 10, weekly_min_remaining: int = 10,
) -> str:
    """Reserve the WI list and the session's future Git worktree before spawning."""
    session_id = str(uuid4())
    worktree = Path(database_path).resolve().parent / "auto-run" / "worktrees" / session_id
    return _save_session(
        database_path, items, session_id, worktree, f"auto-run/{session_id}",
        source_path=project_root, name=name, reasoning_efforts=reasoning_efforts,
        usage_guard_enabled=usage_guard_enabled, five_hour_min_remaining=five_hour_min_remaining, weekly_min_remaining=weekly_min_remaining,
    )


def _save_session(
    database_path, items, session_id, worktree, branch_name, worker=None, *, source_path=None, name=None, reasoning_efforts=None,
    usage_guard_enabled=False, five_hour_min_remaining=10, weekly_min_remaining=10,
) -> str:
    """Claim every eligible WorkItem and store its order in one transaction."""
    if not items or any(not wi.strip() or not model.strip() for wi, model in items):
        raise state_store.ConflictError("Every auto-run item requires a WorkItem ID and model")
    if len({wi for wi, _ in items}) != len(items):
        raise state_store.ConflictError("Duplicate WorkItem in auto-run session")
    if name is not None:
        name = name.strip() or None
        if name is not None and len(name) > 100:
            raise state_store.ConflictError("Auto-run session name must be at most 100 characters")
    if type(usage_guard_enabled) is not bool or any(type(value) is not int or not 1 <= value <= 99 for value in (five_hour_min_remaining, weekly_min_remaining)):
        raise state_store.ConflictError("Usage guard requires a boolean switch and integer thresholds from 1 to 99")
    pid, started_at = worker or (None, None)
    session_status = "running" if worker else "queued"
    now = state_store._utc_now()
    with state_store._transaction(database_path) as db:
        for wi, _ in items:
            ready = db.execute(
                "SELECT 1 FROM work_items WHERE id = ? AND ((status = 'ready' AND is_draft = 0) OR (status = 'backlog' AND is_draft = 1))",
                (wi,),
            ).fetchone()
            assigned = db.execute(
                """
                SELECT 1 FROM auto_run_session_items i JOIN auto_run_sessions s ON s.id = i.session_id
                WHERE i.work_item_id = ? AND s.status IN ('queued', 'running', 'pause_requested', 'paused')
                """,
                (wi,),
            ).fetchone()
            if assigned:
                raise state_store.ConflictError(f"이미 활성 오토런 세션에 배정된 WI입니다 ({wi}).")
            if not ready:
                raise state_store.ConflictError(f"Auto-run requires an unassigned ready WorkItem or backlog Draft: {wi}")
        db.execute(
            """
            INSERT INTO auto_run_sessions
              (id, status, worktree_path, branch_name, source_path, worker_pid, worker_process_started_at, created_at, updated_at, name, usage_guard_enabled, five_hour_min_remaining, weekly_min_remaining)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, session_status, str(Path(worktree).resolve()), branch_name, source_path and str(source_path),
             pid, started_at, now, now, name, int(usage_guard_enabled), five_hour_min_remaining, weekly_min_remaining),
        )
        db.executemany(
            """
            INSERT INTO auto_run_session_items (session_id, work_item_id, sort_order, model, updated_at, reasoning_effort)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [(session_id, wi, order, model, now, (reasoning_efforts or {}).get(wi))
             for order, (wi, model) in enumerate(items, start=1)],
        )
    return session_id


def _claim_queued_session(database_path: Path, session_id: str) -> str:
    pid, started_at = _worker_identity()
    with state_store._transaction(database_path) as db:
        updated = db.execute(
            """
            UPDATE auto_run_sessions SET status = 'running', worker_pid = ?,
              worker_process_started_at = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (pid, started_at, state_store._utc_now(), session_id),
        )
        if updated.rowcount != 1:
            raise state_store.ConflictError("Auto-run session is no longer queued")
        item = _current_item(db, session_id)
        if item is None:
            raise state_store.ConflictError("Auto-run session has no pending WorkItem")
        return item["work_item_id"]


def _queued_continuation(database_path: Path, session_id: str) -> tuple[str | None, bool]:
    with state_store._transaction(database_path) as db:
        item = _current_item(db, session_id)
        request = _open_request(db, session_id)
        if request is not None:
            if request["kind"] != "final_check" or request["status"] != "pending" or request["codex_pid"] is not None:
                raise state_store.ConflictError("Unexpected open request in queued session")
            return request["id"], False
        if item["final_check_run_id"]:
            run = state_store._require_row(
                db, "SELECT status FROM runs WHERE id = ?", (item["final_check_run_id"],), "final check Run",
            )
            if run["status"] == "succeeded":
                return None, True
        return None, False


def _recheck_resumed_approval(database_path: Path, session_id: str, work_item_id: str) -> tuple[str | None, bool]:
    """Reuse an unchanged approval; reserve a fresh review for changed files."""
    db = state_store.open_database(database_path)
    try:
        item, previous = _completion_context(db, session_id, work_item_id)
    finally:
        db.close()
    _check_branch(item)
    tree = _worktree_snapshot(item["worktree_path"])
    if tree == previous["review_tree"]:
        return None, True
    if _git(item["worktree_path"], "rev-parse", "HEAD") != item["base_head"]:
        raise state_store.ConflictError("수동 커밋으로 Git 기준점이 변경되었습니다. 오토런은 수동 커밋·브랜치 변경을 지원하지 않습니다.")
    with state_store._transaction(database_path) as db:
        current, request = _completion_context(db, session_id, work_item_id)
        if current != item or request != previous:
            raise state_store.ConflictError("Review context changed while checking resumed files")
        return _register_request(db, current, "final_check"), False


def _console_codex_args(database_path: Path, session_id: str) -> list[str]:
    """Prepare the reserved worktree once and use its harness tools for each turn."""
    db = state_store.open_database(database_path)
    try:
        session = state_store._require_row(
            db, "SELECT * FROM auto_run_sessions WHERE id = ?", (session_id,), "auto-run session",
        )
    finally:
        db.close()
    if session["source_path"] is None:
        return []
    worktree = Path(session["worktree_path"])
    if not worktree.exists():
        worktree.parent.mkdir(parents=True, exist_ok=True)
        _git(session["source_path"], "worktree", "add", "-b", session["branch_name"],
             str(worktree), "refs/heads/master")
    hook = worktree / "lfw/src/harness/hooks/user_prompt_submit.py"
    if not hook.is_file() or "auto_run.claim_request(" not in hook.read_text(encoding="utf-8"):
        raise state_store.ConflictError("master의 하네스에 오토런 UPS가 없어 워커를 시작할 수 없습니다.")
    try:
        configured = json.loads(os.environ.get("HARNESS_AUTO_RUN_CODEX_ARGS", "[]"))
    except json.JSONDecodeError as error:
        raise state_store.ConflictError("HARNESS_AUTO_RUN_CODEX_ARGS must be a JSON array") from error
    if not isinstance(configured, list) or any(not isinstance(arg, str) for arg in configured):
        raise state_store.ConflictError("HARNESS_AUTO_RUN_CODEX_ARGS must be a JSON array of strings")
    if "--trust" not in configured:
        configured.append("--trust")
    return [
        *configured,
        "-c", "mcp_servers.harness-state.command='uv'",
        "-c", 'mcp_servers.harness-state.args=["run","python","-m","src.harness.mcp_server"]',
        "-c", 'mcp_servers.harness-state.env_vars=["HARNESS_STATE_DB","HARNESS_AUTO_RUN_REQUEST_ID"]',
        "-c", f"mcp_servers.harness-state.cwd={json.dumps(str(worktree / 'lfw'))}",
        "-c", "mcp_servers.harness-state.required=true",
        "-c", "mcp_servers.harness-state.default_tools_approval_mode='approve'",
        "-c", "mcp_servers.harness-memory.command='uv'",
        "-c", 'mcp_servers.harness-memory.args=["run","python","-m","src.harness.memory_mcp_server"]',
        "-c", 'mcp_servers.harness-memory.env_vars=["HARNESS_STATE_DB","HARNESS_MEMORY_DB_PATH"]',
        "-c", f"mcp_servers.harness-memory.cwd={json.dumps(str(worktree / 'lfw'))}",
    ]


def _check_usage_guard(database_path: Path, session_id: str, work_item_id: str, *, final_check: bool) -> None:
    # Validate ownership, then release SQLite before the network-backed read.
    with state_store._transaction(database_path) as db:
        item = _owned_ready_item(db, session_id, work_item_id, allow_draft=not final_check)
        session = state_store._require_row(db, "SELECT * FROM auto_run_sessions WHERE id = ?", (session_id,), "auto-run session")
    if not session["usage_guard_enabled"]:
        return
    try:
        snapshot = codex_usage.read_account_limits(item["worktree_path"])
        reason = codex_usage.pause_reason(snapshot, session["five_hour_min_remaining"], session["weekly_min_remaining"])
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        reason = f"사용량 보호: Codex 사용량을 조회하지 못해 다음 실행을 보류했습니다. {error}"
    if reason:
        raise _StopRequested(reason)


def run_turn(
    database_path: str | Path,
    session_id: str,
    work_item_id: str,
    *,
    codex_args: Sequence[str] = (),
    request_id: str | None = None,
) -> dict[str, str]:
    """Register a turn, stream CLI events, and require a successfully finished Run."""
    is_final_check = request_id is not None
    _check_usage_guard(Path(database_path), session_id, work_item_id, final_check=is_final_check)
    with state_store._transaction(database_path) as db:
        item = _owned_ready_item(db, session_id, work_item_id, allow_draft=not is_final_check)
        _check_branch(item)
        if item["status"] == "pending":
            base = _clean_base(item["worktree_path"])
            if item["sort_order"] > 1:
                previous = state_store._require_row(
                    db, """
                    SELECT COALESCE(commit_id, base_head) AS expected_head FROM auto_run_session_items
                    WHERE session_id = ? AND sort_order = ? AND status = 'completed'
                    """,
                    (session_id, item["sort_order"] - 1), "previous completed WorkItem",
                )
                if base is None or base != previous["expected_head"]:
                    raise state_store.ConflictError("Next WorkItem requires the clean HEAD of the previous completed WorkItem")
            db.execute(
                """
                UPDATE auto_run_session_items SET status = 'running', base_head = ?, updated_at = ?
                WHERE session_id = ? AND work_item_id = ?
                """,
                (base, state_store._utc_now(), session_id, work_item_id),
            )
        if item["codex_thread_id"] and item["last_run_id"]:
            bindings_directory = (
                os.environ.get("HARNESS_BINDINGS_DIRECTORY") or runtime_binding.DEFAULT_BINDINGS_DIRECTORY
            )
            runtime_binding.delete_binding(
                item["codex_thread_id"], expected_run_id=item["last_run_id"],
                bindings_directory=bindings_directory,
            )
        if request_id is None:
            request_id = _register_request(db, item, "work")
        else:
            state_store._require_row(
                db, """
                SELECT id FROM auto_run_execution_requests
                WHERE id = ? AND session_id = ? AND work_item_id = ?
                  AND kind = 'final_check' AND status = 'pending'
                """,
                (request_id, session_id, work_item_id), "reserved final check request",
            )

    thread_id = item["codex_thread_id"]
    command = ["codex", "exec", "--json", "--model", item["model"], *codex_args]
    if item["reasoning_effort"]:
        command += ["-c", f'model_reasoning_effort="{item["reasoning_effort"]}"']
    if thread_id:
        command += ["resume", thread_id]
    command.append(f"a/ {work_item_id}")
    env = os.environ.copy()
    env.pop("HARNESS_STATE_DATABASE", None)
    env.pop(auto_run_notifications.WEBHOOK_ENV, None)
    env.update(HARNESS_STATE_DB=str(Path(database_path).resolve()))
    env[REQUEST_ENV] = request_id
    env["HARNESS_PROJECT_ROOT"] = item["worktree_path"]

    observed_thread = None
    returncode = None
    child = None
    launch_error = None
    try:
        if is_final_check:
            tree = _worktree_snapshot(item["worktree_path"])
            with state_store._transaction(database_path) as db:
                db.execute(
                    "UPDATE auto_run_execution_requests SET review_tree = ? WHERE id = ?",
                    (tree, request_id),
                )
        with ExitStack() as stack:
            with state_store._transaction(database_path) as db:
                _owned_ready_item(db, session_id, work_item_id, allow_draft=not is_final_check)
                print(json.dumps({"type": "harness.auto_run.turn_started", "request_id": request_id}), flush=True)
                child = stack.enter_context(subprocess.Popen(
                    command, cwd=item["worktree_path"], env=env, text=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                ))
                identity = _process_start(child.pid)
                db.execute(
                    """
                    UPDATE auto_run_execution_requests
                    SET codex_pid = ?, codex_process_started_at = ? WHERE id = ?
                    """,
                    (child.pid, identity[1] if identity else None, request_id),
                )
            turn_path = Path(database_path).resolve().parent / "auto-run" / "logs" / session_id / f"{request_id}.jsonl"
            turn_path.parent.mkdir(parents=True, exist_ok=True)
            turn_log = stack.enter_context(turn_path.open("a", encoding="utf-8"))
            assert child.stdout is not None
            for line in child.stdout:
                turn_log.write(line)
                turn_log.flush()
                print(line, end="", flush=True)
                event = json.loads(line)
                if event.get("type") != "thread.started":
                    continue
                observed_thread = event["thread_id"]
                if thread_id and thread_id != observed_thread:
                    raise state_store.ConflictError("Codex resumed a different thread")
                with state_store._transaction(database_path) as db:
                    db.execute(
                        """
                        UPDATE auto_run_session_items SET codex_thread_id = ?, updated_at = ?
                        WHERE session_id = ? AND work_item_id = ?
                        """,
                        (observed_thread, state_store._utc_now(), session_id, work_item_id),
                    )
            returncode = child.wait()
    except OSError as error:
        if child is None:
            launch_error = str(error)
        raise
    finally:
        with auto_run_notifications.session_transaction(database_path) as db:
            result = state_store._require_row(
                db, """
                SELECT q.*, r.status AS run_status, r.ended_at AS run_ended_at, r.termination_reason
                FROM auto_run_execution_requests q LEFT JOIN runs r ON r.id = q.run_id
                WHERE q.id = ?
                """,
                (request_id,), "execution request",
            )
            succeeded = (
                returncode == 0 and observed_thread is not None
                and result["codex_session_id"] == observed_thread
                and result["run_status"] == "succeeded" and result["run_ended_at"] is not None
            )
            if succeeded or (returncode == 0 and result["run_status"] == "failed"):
                db.execute(
                    "UPDATE auto_run_execution_requests SET status = 'closed', ended_at = ? WHERE id = ?",
                    (state_store._utc_now(), request_id),
                )
            else:
                exit_code = child.poll() if child is not None else None
                if child is None or exit_code is not None:
                    _cancel_request(
                        db, result, f"Codex exited before worker closeout (exit={exit_code}, request {request_id})",
                    )
            if not succeeded:
                requested_pause = db.execute(
                    "SELECT pause_reason FROM auto_run_sessions WHERE id = ?", (session_id,),
                ).fetchone()[0]
                reason = requested_pause or result["termination_reason"] or (
                    f"Codex did not complete its auto-run (exit={returncode}, request {request_id})"
                )
                if (
                    returncode == 0 and observed_thread is not None
                    and result["claimed_at"] is None and result["run_id"] is None
                ):
                    reason = f"UPS did not claim auto-run request (exit={returncode}, request {request_id})"
                elif launch_error is not None:
                    reason = f"Codex start failed ({launch_error}, request {request_id})"
                elif item["is_draft"] and result["run_id"] is None and not requested_pause:
                    reason = f"Draft refinement did not start a Run (exit={returncode}, request {request_id})"
                _pause_session(db, session_id, reason)
    if not succeeded:
        raise state_store.ConflictError(reason)
    return {"request_id": request_id, "run_id": result["run_id"], "codex_thread_id": observed_thread}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ordered ready and Draft WorkItems in Codex CLI")
    parser.add_argument("work_items", nargs="*", metavar="WI_ID[=MODEL]")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--start-session", metavar="SESSION_ID")
    target.add_argument("--resume", metavar="SESSION_ID")
    target.add_argument("--resume-final-check", nargs=2, metavar=("SESSION_ID", "RUN_ID"))
    parser.add_argument("--worktree", type=Path, default=shared_paths.PROJECT_ROOT)
    parser.add_argument("--model")
    parser.add_argument("--turns", type=int, choices=(1, 2), help="optional ordinary Run limit for CLI verification")
    parser.add_argument("--codex-arg", action="append", default=[])
    args = parser.parse_args()
    database_path = shared_paths.state_database_from_environment()
    using_id = any((args.start_session, args.resume, args.resume_final_check))
    if bool(args.work_items) == using_id:
        parser.error("specify ordered WorkItems or one session option")
    items = []
    for spec in args.work_items:
        wi, separator, model = spec.partition("=")
        chosen_model = model if separator else args.model
        if not wi or not chosen_model:
            parser.error("each WorkItem needs WI_ID=MODEL or a default --model")
        items.append((wi, chosen_model))
    try:
        reserved = None
        approved = False
        if args.start_session is not None:
            session_id = args.start_session
            work_item_id = _claim_queued_session(database_path, session_id)
        elif args.resume_final_check is not None:
            session_id, previous_run_id = args.resume_final_check
            work_item_id, reserved, _ = _resume(database_path, session_id, final_run_id=previous_run_id)
        elif args.resume is not None:
            session_id = args.resume
            work_item_id, _, approved = _resume(database_path, session_id)
        else:
            session_id = create_ordered_session(database_path, items, args.worktree)
            work_item_id = items[0][0]
        try:
            if args.start_session is not None:
                reserved, approved = _queued_continuation(database_path, session_id)
            codex_args = _console_codex_args(database_path, session_id) + args.codex_arg
            if approved:
                reserved, approved = _recheck_resumed_approval(database_path, session_id, work_item_id)
            if (args.resume is not None or args.start_session is not None) and not approved and reserved is None:
                reserved = _reserve_final_check(database_path, session_id, work_item_id)
            while work_item_id is not None:
                if not approved:
                    reserved = _run_until_final_check(
                        database_path, session_id, work_item_id, codex_args=codex_args,
                        reserved=reserved, turn_limit=args.turns,
                    )
                    if reserved is None:
                        return
                    result = run_turn(
                        database_path, session_id, work_item_id,
                        codex_args=codex_args, request_id=reserved,
                    )
                    print(json.dumps({"type": "harness.auto_run.finished", "session_id": session_id, **result}), flush=True)
                completed_id = work_item_id
                work_item_id = _complete_item(database_path, session_id, completed_id)
                print(json.dumps({
                    "type": "harness.auto_run.item_completed", "session_id": session_id, "work_item_id": completed_id,
                }), flush=True)
                reserved = None
                approved = False
            print(json.dumps({
                "type": "harness.auto_run.completed", "session_id": session_id, "work_item_id": completed_id,
            }), flush=True)
            try:
                publication = auto_run_publish.publish_session(database_path, session_id)
                print(json.dumps({"type": "harness.auto_run.publication", "session_id": session_id, **publication}), flush=True)
            except (state_store.StateStoreError, OSError) as error:
                # WI and session completion have already committed.
                print(f"PR 게시 처리 오류: {error}", file=sys.stderr, flush=True)
        except _StopRequested as error:
            with auto_run_notifications.session_transaction(database_path) as db:
                pending = _open_request(db, session_id)
                if pending is not None and pending["status"] == "pending" and pending["codex_pid"] is None:
                    _cancel_request(db, pending, str(error))
                _pause_session(db, session_id, str(error))
        finally:
            failure = sys.exc_info()[1]
            with auto_run_notifications.session_transaction(database_path) as db:
                owned = db.execute(
                    "SELECT 1 FROM auto_run_sessions WHERE id = ? AND worker_pid = ?",
                    (session_id, os.getpid()),
                ).fetchone()
                if owned is not None:
                    _pause_session(db, session_id, str(failure) if failure is not None else None)
    except (state_store.StateStoreError, runtime_binding.RuntimeBindingError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
