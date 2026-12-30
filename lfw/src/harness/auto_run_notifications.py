"""Best-effort Slack alerts after committed auto-run state transitions."""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import state_store


logger = logging.getLogger(__name__)
WEBHOOK_ENV = "HARNESS_SLACK_WEBHOOK_URL"
WEBHOOK_FILENAME = "slack-webhook.url"
SETTLED_PUBLICATIONS = {"published", "failed", "skipped"}


def _webhook(database_path: str | Path) -> str | None:
    """Read the secret locally; never return it through a console API."""
    value = os.environ.get(WEBHOOK_ENV, "").strip()
    if not value:
        path = Path(database_path).resolve().parent / WEBHOOK_FILENAME
        try:
            value = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError):
            logger.warning("Slack notification configuration could not be read")
            return None
    try:
        url = urlsplit(value)
        valid = (
            url.scheme == "https" and url.netloc in {"hooks.slack.com", "hooks.slack-gov.com"}
            and not url.query and not url.fragment
            and re.fullmatch(r"/services/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", url.path)
        )
    except ValueError:
        valid = False
    if not valid:
        logger.warning("Slack notification configuration is invalid")
        return None
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _send(webhook: str, payload: dict) -> None:
    """One bounded attempt, no retry or secret-bearing exception output."""
    request = urllib.request.Request(
        webhook, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=3) as response:
            if response.read(64).strip() != b"ok":
                logger.warning("Slack notification was not acknowledged")
    except urllib.error.HTTPError as error:
        # Includes 429: no immediate retries, and never log the response or URL.
        logger.warning("Slack notification failed (HTTP %s)", error.code)
    except (OSError, ValueError):
        logger.warning("Slack notification failed (network error)")


def _snapshot(db: sqlite3.Connection) -> dict[str, dict]:
    return {row["id"]: dict(row) for row in db.execute(
        """SELECT id, name, status, pause_reason, worktree_path, source_path, publish_status, pr_url, updated_at
           FROM auto_run_sessions""",
    )}


def _pause_label(reason: str | None) -> tuple[str, str]:
    # Send a safe category rather than raw exceptions, paths, prompts, or tokens.
    if reason and "user request" in reason:
        return "일시정지", "사용자의 정지 요청이 반영되었습니다."
    if reason and reason.startswith("사용량 보호:"):
        return "일시정지", "Codex 사용량 보호로 다음 실행을 보류했습니다."
    if not reason:
        return "일시정지", "다음 실행을 보류했습니다. 콘솔에서 확인해주세요."
    return "이상 중단 · 확인 필요", "실행 또는 워커 상태를 확인해주세요. 상세 사유는 콘솔에 있습니다."


def _pr_link(value: str | None) -> str | None:
    if not value:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and not url.username and not url.password
                and not url.query and not url.fragment and re.search(r"/pull/[0-9]+$", url.path)
                and not any(c.isspace() or c in "<>|" for c in value)):
            return value
    except ValueError:
        pass
    return None


def _payload(db: sqlite3.Connection, session: dict, completed: bool) -> dict:
    project = Path(session["source_path"] or session["worktree_path"]).name
    name = " ".join((session["name"] or session["id"][:8]).split())[:100]
    counts = db.execute(
        """SELECT COUNT(*), COALESCE(SUM(status = 'completed'), 0)
           FROM auto_run_session_items WHERE session_id = ?""", (session["id"],),
    ).fetchone()
    label, reason = ("정상 완료", "배정한 작업이 모두 완료되었습니다.") if completed else _pause_label(session["pause_reason"])
    if completed:
        if session["publish_status"] == "failed":
            reason += " PR 게시 실패: 콘솔에서 확인하고 재시도해주세요."
        elif session["publish_status"] == "skipped":
            reason += " 변경 사항이 없어 PR을 생성하지 않았습니다."
    text = f"{project} / {name} — {label}\n{counts[1]}/{counts[0]} 완료 · {reason}\n{session['updated_at']}"
    blocks = [{"type": "section", "text": {"type": "plain_text", "text": text, "emoji": False}}]
    link = _pr_link(session["pr_url"]) if completed and session["publish_status"] == "published" else None
    if link:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<{link}|PR 열기>"}})
    # Escape fallback text too: user-controlled names must not generate mentions.
    fallback = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {"text": fallback + (f"\n{link}" if link else ""), "blocks": blocks,
            "parse": "none", "link_names": False, "unfurl_links": False, "unfurl_media": False}


@contextmanager
def session_transaction(database_path: str | Path):
    """Track actual state changes under the write lock, send only after commit.

    No schema changes/outbox: this deliberately does not guarantee delivery if
    the process dies after commit or Slack loses the response.
    """
    webhook = _webhook(database_path)
    payloads = []
    with state_store._transaction(database_path) as db:
        before = {}
        if webhook:
            try:
                before = _snapshot(db)
            except sqlite3.Error:
                logger.warning("Slack notification observation failed")
        yield db
        if webhook:
            try:
                for identifier, session in _snapshot(db).items():
                    previous = before.get(identifier)
                    if previous is None:
                        continue
                    paused = session["status"] == "paused" and previous["status"] != "paused"
                    completed = (
                        session["status"] == "completed" and session["publish_status"] in SETTLED_PUBLICATIONS
                        and (previous["status"] != "completed" or previous["publish_status"] != session["publish_status"])
                    )
                    if paused or completed:
                        payloads.append(_payload(db, session, completed))
            except (sqlite3.Error, ValueError, TypeError):
                logger.warning("Slack notification preparation failed")
    for payload in payloads:
        _send(webhook, payload)
