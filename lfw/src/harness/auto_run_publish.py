"""Publish completed auto-run branches once, retaining recoverable Git state."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from . import auto_run_notifications, state_store


def _command(cwd: str, *args: str) -> str:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                text=True, capture_output=True, timeout=90, check=False)
    except FileNotFoundError as error:
        if args[0] == "gh":
            raise state_store.ConflictError("GitHub CLI(gh)가 설치되어 있지 않습니다. 설치 후 다시 시도해 주세요.") from error
        raise state_store.ConflictError(f"{args[0]} 실행 실패: {error}") from error
    except subprocess.TimeoutExpired as error:
        raise state_store.ConflictError(f"{args[0]} {args[1]} 실행 시간 초과") from error
    if result.returncode:
        # Avoid rendering credentials embedded in remote URLs.
        detail = re.sub(r"(https?://)[^/\s@]+@", r"\1[redacted]@", result.stderr.strip())
        guidance = ""
        if args[0] == "gh" and re.search(r"auth(?:entication|enticate| login)|not logged|bad credentials|401", detail, re.IGNORECASE):
            guidance = " gh auth status로 인증 상태를 확인하고, 필요한 경우 gh auth login을 실행하세요."
        raise state_store.ConflictError(f"{args[0]} {args[1]} 실패 (exit={result.returncode}): {detail}{guidance}")
    return result.stdout.strip()


def _repository(remote: str) -> str:
    if "://" in remote:
        parsed = urlsplit(remote)
        host, path = parsed.hostname, parsed.path
    else:
        match = re.fullmatch(r"(?:[^@/:]+@)?([^/:]+):(.+)", remote)
        if not match:
            # Local remotes are useful with a mocked gh in integration tests.
            return remote
        host, path = match.groups()
    if not host:
        raise state_store.ConflictError("origin의 GitHub 저장소를 확인할 수 없습니다.")
    return f"{host}/{path.strip('/').removesuffix('.git')}"


def _result(database_path: Path, session_id: str, status: str, *,
            pr_url: str | None = None, error: str | None = None) -> dict:
    with auto_run_notifications.session_transaction(database_path) as db:
        db.execute(
            """
            UPDATE auto_run_sessions SET publish_status = ?, pr_url = ?, publish_error = ?, updated_at = ?
            WHERE id = ? AND status = 'completed'
            """, (status, pr_url, error, state_store._utc_now(), session_id),
        )
    return {"publish_status": status, "pr_url": pr_url, "publish_error": error}


def _publication_context(db, session_id: str) -> tuple[dict, list[dict]]:
    session = state_store._require_row(
        db, "SELECT * FROM auto_run_sessions WHERE id = ?", (session_id,), "auto-run session",
    )
    if session["status"] != "completed":
        raise state_store.ConflictError("완료된 세션만 PR을 게시할 수 있습니다.")
    items = [dict(row) for row in db.execute(
        """
        SELECT i.*, w.title, w.goal, w.status AS wi_status FROM auto_run_session_items i
        JOIN work_items w ON w.id = i.work_item_id
        WHERE i.session_id = ? ORDER BY i.sort_order
        """, (session_id,),
    )]
    if not items or any(i["status"] != "completed" or i["wi_status"] != "done" for i in items):
        raise state_store.ConflictError("모든 WI가 완료되어야 PR을 게시할 수 있습니다.")
    for item in items:
        item["runs"] = [dict(r) for r in db.execute(
            """
            SELECT r.id, r.status, r.summary, q.kind FROM auto_run_execution_requests q
            JOIN runs r ON r.id = q.run_id
            WHERE q.session_id = ? AND q.work_item_id = ? ORDER BY q.rowid
            """, (session_id, item["work_item_id"]),
        )]
        item["criteria"] = [dict(r) for r in db.execute(
            "SELECT description, status FROM acceptance_criteria WHERE work_item_id = ? ORDER BY sort_order",
            (item["work_item_id"],),
        )]
        item["verification"] = [dict(r) for r in db.execute(
            """
            SELECT a.kind, a.summary, a.verification_status FROM auto_run_execution_requests q
            JOIN artifacts a ON a.run_id = q.run_id
            WHERE q.session_id = ? AND q.work_item_id = ? AND a.kind IN ('test_run', 'lint_run', 'build_run')
            ORDER BY q.rowid, a.created_at
            """, (session_id, item["work_item_id"]),
        )]
    return session, items


def _body(session: dict, items: list[dict]) -> str:
    lines = ["## 오토런 세션", "", f"- 세션 ID: `{session['id']}`",
             f"- 작업 브랜치: `{session['branch_name']}`", "- 대상 브랜치: `master`", "",
             "## WI별 작업 결과"]
    for item in items:
        lines += ["", f"### {item['sort_order']}. {item['title']} (`{item['work_item_id']}`)",
                  f"- 작업 목표: {' '.join(item['goal'].split())}",
                  f"- 완료 상태: {item['wi_status']}",
                  f"- 커밋: `{item['commit_id']}`" if item["commit_id"] else "- 커밋: 변경 없음"]
        for run in item["runs"]:
            lines.append(f"- {run['kind']} `{run['id']}` ({run['status']}): {run['summary'] or ''}")
        lines += [f"- AC ({c['status']}): {c['description']}" for c in item["criteria"]]
        lines += [f"- 검증 ({v['verification_status']}): {v['summary']}" for v in item["verification"]]
    return "\n".join(lines) + "\n"


def _pr_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username:
        raise state_store.ConflictError("GitHub CLI가 유효한 PR URL을 반환하지 않았습니다.")
    return value


def _publish(session: dict, items: list[dict], commits: list[str]) -> str:
    worktree, branch = session["worktree_path"], session["branch_name"]
    if not branch or branch in ("master", "HEAD"):
        raise state_store.ConflictError("master와 분리된 오토런 작업 브랜치가 필요합니다.")
    if _command(worktree, "git", "rev-parse", f"refs/heads/{branch}") != commits[-1]:
        raise state_store.ConflictError("작업 브랜치 HEAD가 마지막 WI 커밋과 일치하지 않습니다.")
    first_base = items[0]["base_head"]
    if not first_base or _command(worktree, "git", "rev-list", "--reverse", f"{first_base}..{commits[-1]}").splitlines() != commits:
        raise state_store.ConflictError("작업 브랜치에 등록된 WI 커밋 외의 변경이 있습니다.")
    remote = _command(worktree, "git", "remote", "get-url", "--push", "origin")
    repo = _repository(remote)
    raw = _command(worktree, "gh", "pr", "list", "--repo", repo, "--head", branch,
                   "--base", "master", "--state", "all", "--json", "url,headRefName,baseRefName,isCrossRepository",
                   "--limit", "100")
    prs = json.loads(raw)
    matches = [
        pr for pr in prs if pr["headRefName"] == branch and pr["baseRefName"] == "master"
        and not pr["isCrossRepository"]
    ]
    if len(matches) > 1:
        raise state_store.ConflictError("같은 작업 브랜치에 PR이 여러 개 있습니다. 기존 PR을 확인해 주세요.")
    if matches:
        return _pr_url(matches[0]["url"])

    # Push the exact reviewed commit, without force, even if HEAD changes concurrently.
    _command(worktree, "git", "push", "origin", f"{commits[-1]}:refs/heads/{branch}")
    title = f"[Auto-run] {items[0]['title']}"
    if len(items) > 1:
        title += f" 외 {len(items) - 1}개 WI"
    title = f"{title[:200]} ({session['id'][:8]})"
    with TemporaryDirectory(prefix="harness-pr-") as directory:
        body = Path(directory) / "body.md"
        body.write_text(_body(session, items), encoding="utf-8")
        result = _command(worktree, "gh", "pr", "create", "--repo", repo, "--base", "master",
                          "--head", branch, "--title", title, "--body-file", str(body))
    return _pr_url(result)


def publish_session(database_path: str | Path, session_id: str) -> dict:
    """Serialize publication per session across the worker and console processes.

    The OS releases this lock even if publication crashes. A retry always
    checks for an existing PR before performing any external mutation.
    """
    database_path = Path(database_path).resolve()
    # Resolve and validate the identifier from the database before using it as a filename.
    with state_store._transaction(database_path) as db:
        session, items = _publication_context(db, session_id)
    if session["publish_status"] in ("published", "skipped"):
        return {key: session[key] for key in ("publish_status", "pr_url", "publish_error")}
    if not any(item["commit_id"] for item in items):
        return _result(database_path, session_id, "skipped")
    lock_dir = database_path.parent / "auto-run" / "publish"
    lock_path = lock_dir / (re.sub(r"[^a-zA-Z0-9_-]", "_", session["id"]) + ".lock")
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock = lock_path.open("a")
    except OSError as error:
        return _result(database_path, session_id, "failed", error=f"PR 게시 잠금 파일을 열 수 없습니다: {error}")
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise state_store.ConflictError("이 세션의 PR 게시가 이미 진행 중입니다.") from error
        with state_store._transaction(database_path) as db:
            session, items = _publication_context(db, session_id)
        if session["publish_status"] in ("published", "skipped"):
            return {key: session[key] for key in ("publish_status", "pr_url", "publish_error")}
        commits = [item["commit_id"] for item in items if item["commit_id"]]
        if not commits:
            return _result(database_path, session_id, "skipped")
        _result(database_path, session_id, "publishing")
        try:
            url = _publish(session, items, commits)
        except (state_store.StateStoreError, OSError, ValueError, KeyError, TypeError) as error:
            return _result(database_path, session_id, "failed", error=str(error))
        return _result(database_path, session_id, "published", pr_url=url)
