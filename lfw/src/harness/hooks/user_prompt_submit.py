"""Select an explicit WorkItem through the Control Center for ``w/`` prompts."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from contextlib import closing
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from .. import auto_run, review_plans, runtime_binding, shared_paths, state_store, work_item_picker
from . import ups_recovery


SELECTION_TIMEOUT_SECONDS = 300
SELECTIONS_DIRECTORY_NAME = "selections"
WORK_PREFIX = "w/"
CONTROL_CENTER_MARKER = shared_paths.DATA_DIRECTORY / "runtime" / "control-center.json"


class HookInputError(ValueError):
    """Raised when a requested selection omits a required Hook identifier."""


def _required_string(payload: Mapping[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise HookInputError(f"{field} must be a non-empty string")
    return value.strip()


def strip_work_prefix(prompt: str) -> str | None:
    """Remove a case-insensitive ``w/`` prefix, leaving the user's request."""

    if not prompt[: len(WORK_PREFIX)].lower() == WORK_PREFIX:
        return None
    return prompt[len(WORK_PREFIX) :].lstrip()


def _selection_directory(database_path: str | Path) -> Path:
    """Locate transient selection files in this worktree."""

    return state_store.HARNESS_ROOT / "runtime" / SELECTIONS_DIRECTORY_NAME


def _selection_packet(status: str, **fields: Any) -> dict[str, Any]:
    """Build the compact context Codex receives after a selection attempt."""

    return {"selection_status": status, **fields}


def _additional_context(packet: Mapping[str, Any]) -> str:
    return "<work-selection-context>\n" + json.dumps(
        packet, ensure_ascii=False, separators=(",", ":")
    ) + "\n</work-selection-context>"


def _hook_output(packet: Mapping[str, Any] | None = None) -> dict[str, Any]:
    output: dict[str, Any] = {"continue": True}
    if packet is not None:
        output["hookSpecificOutput"] = {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": _additional_context(packet),
        }
    return output


def _codex_session_name(session_id: str) -> str | None:
    """Read the session name once without waiting for a SQLite lock."""
    root = Path(os.environ.get("CODEX_SQLITE_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        database_uri = (root / "state_5.sqlite").absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(database_uri, uri=True, timeout=0)) as database:
            row = database.execute("SELECT name FROM threads WHERE id = ?", (session_id,)).fetchone()
    except (OSError, sqlite3.Error):
        return None
    return row[0] if row and isinstance(row[0], str) else None


def write_selection_request(
    *, request_id: str, session_id: str, turn_id: str,
    work_items: list[Mapping[str, Any]], selections_directory: Path,
    timeout_seconds: int = SELECTION_TIMEOUT_SECONDS,
    session_label: str | None = None,
) -> Path:
    """Atomically create one picker request with all selectable WorkItems."""

    created_at = work_item_picker.utc_now()
    request_path = selections_directory / f"selection-{request_id}.request.json"
    payload = {
        "schema_version": work_item_picker.SCHEMA_VERSION,
        "request_id": request_id,
        "session_id": session_id,
        "session_label": session_label,
        "turn_id": turn_id,
        "created_at": work_item_picker.format_timestamp(created_at),
        "expires_at": work_item_picker.format_timestamp(
            created_at + timedelta(seconds=timeout_seconds)
        ),
        "work_items": [
            {
                "id": item["id"],
                "title": item["title"],
                "goal": item["goal"],
                "kind": item["kind"],
                "priority": item["priority"],
                "status": item["status"],
                "is_draft": bool(item["is_draft"]),
                "next_action": item["next_action"],
            }
            for item in work_items
        ],
    }
    work_item_picker.atomic_write_json(request_path, payload)
    return request_path


def _control_center_url() -> str:
    """Read the shared server address without an extra health request."""

    try:
        marker = work_item_picker.read_json_object(CONTROL_CENTER_MARKER)
        url = marker["base_url"]
        parsed = urllib.parse.urlsplit(url)
        if marker.get("schema_version") != 1 or parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.path or parsed.query or parsed.fragment:
            raise ValueError("invalid server address")
        return url
    except (OSError, KeyError, ValueError, work_item_picker.SelectionFileError) as error:
        raise HookInputError("웹 콘솔을 실행한 뒤 같은 w/ 요청을 다시 보내세요.") from error


def _selection_http(base_url: str, method: str, path: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        base_url + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            result = json.load(response)
        if not isinstance(result, dict):
            raise ValueError("invalid server response")
        return result
    except (OSError, ValueError, urllib.error.HTTPError) as error:
        raise HookInputError("웹 콘솔 선택 요청에 실패했습니다. 웹 콘솔을 확인한 뒤 같은 w/ 요청을 다시 보내세요.") from error


def notify_selection_required() -> None:
    """Best-effort macOS alert: one fixed system sound, no click navigation."""

    if sys.platform != "darwin":
        return
    try:
        subprocess.run(
            ["/usr/bin/osascript", "-e",
             'display notification "웹 콘솔에서 작업 항목을 선택해주세요." '
             'with title "Harness · 작업 선택 필요" sound name "Glass"'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        # Notification permissions or OS failures must not interrupt selection.
        pass


def wait_for_web_selection(request_path: Path, *, database_path: str | Path) -> dict[str, Any] | None:
    """Register one snapshot and poll for its selected or cancelled result."""

    base_url = _control_center_url()
    selection = work_item_picker.read_json_object(request_path)
    request_id = selection["request_id"]
    database_identity = str(Path(database_path).resolve())
    registered = _selection_http(base_url, "POST", "/api/selections", {
        "state_database": database_identity,
        "selection": selection,
    })
    if registered.get("request_id") != request_id or registered.get("state_database") != database_identity:
        raise HookInputError("웹 콘솔의 상태 DB가 일치하지 않습니다. 웹 콘솔을 확인한 뒤 w/ 요청을 다시 보내세요.")
    path = "/api/selections/" + urllib.parse.quote(request_id, safe="")
    expires_at = work_item_picker.parse_timestamp(selection["expires_at"], "expires_at")
    deadline = time.monotonic() + max(0, (expires_at - work_item_picker.utc_now()).total_seconds())
    try:
        if time.monotonic() < deadline:
            notify_selection_required()
        while time.monotonic() < deadline:
            response = _selection_http(base_url, "GET", path + "/result")
            if response.get("result") is not None:
                return response["result"]
            time.sleep(0.25)
        return None
    finally:
        try:
            _selection_http(base_url, "DELETE", path)
        except HookInputError:
            pass


def validate_selection_result(
    request_path: Path, result: Mapping[str, Any], *, request_text: str,
) -> dict[str, Any]:
    """Accept only a timely result tied to this exact request and listed WI."""

    request = work_item_picker.read_json_object(request_path)
    if result.get("schema_version") != work_item_picker.SCHEMA_VERSION:
        raise HookInputError("selection result schema_version is invalid")
    for field in ("request_id", "session_id", "turn_id"):
        if result.get(field) != request.get(field):
            raise HookInputError(f"selection result {field} does not match request")
    if work_item_picker.parse_timestamp(result.get("created_at"), "created_at") >= work_item_picker.parse_timestamp(request.get("expires_at"), "expires_at"):
        raise HookInputError("selection result was written after expiry")
    status = result.get("status")
    if status == "cancelled":
        if "work_item_id" in result:
            raise HookInputError("cancelled selection result must not contain work_item_id")
        return _selection_packet("cancelled", request=request_text)
    if status != "selected" or not isinstance(result.get("work_item_id"), str):
        raise HookInputError("selection result status is invalid")
    work_items = request.get("work_items")
    if not isinstance(work_items, list):
        raise HookInputError("selection request work_items is invalid")
    selected = next((item for item in work_items if item.get("id") == result["work_item_id"]), None)
    if selected is None:
        raise HookInputError("selected WorkItem was not in the request")
    return _selection_packet(
        "selected",
        work_item_id=selected["id"],
        title=selected["title"],
        is_draft=bool(selected.get("is_draft", False)),
        request=request_text,
    )


def cleanup_expired_selection_files(selections_directory: Path) -> None:
    """Remove only expired orphaned files left by an abnormal earlier process."""

    if not selections_directory.exists():
        return
    now = work_item_picker.utc_now()
    for request_path in selections_directory.glob("selection-*.request.json"):
        try:
            request = work_item_picker.read_json_object(request_path)
            if now >= work_item_picker.parse_timestamp(request.get("expires_at"), "expires_at"):
                # Older installations may have left terminal picker sidecars.
                stem = request_path.name.removesuffix(".request.json")
                for suffix in (".result.json", ".tty", ".ready", ".terminal.pid", ".shell.pid", ".picker.command"):
                    request_path.with_name(stem + suffix).unlink(missing_ok=True)
                request_path.unlink(missing_ok=True)
        except work_item_picker.SelectionFileError:
            continue


def dispatch_user_prompt_submit(
    event: Mapping[str, Any], *, database_path: str | Path = state_store.DEFAULT_DATABASE_PATH,
) -> dict[str, Any]:
    """Run external WI selection only when the prompt begins with ``w/``."""

    prompt = event.get("prompt")
    if not isinstance(prompt, str):
        return _hook_output()
    if prompt[:2].lower() == "a/":
        try:
            request_id = os.environ.get(auto_run.REQUEST_ENV)
            work_item_id = prompt[2:].strip()
            if not request_id or not work_item_id:
                raise HookInputError("a/ requires a worker-assigned request and WI ID")
            request = auto_run.claim_request(
                database_path, request_id, work_item_id,
                _required_string(event, "session_id"), _required_string(event, "turn_id"),
                _required_string(event, "cwd"),
            )
        except (HookInputError, state_store.StateStoreError, sqlite3.Error) as error:
            return {"decision": "block", "reason": f"Auto-run rejected: {error}"}
        packet = _selection_packet("auto_run", auto_run_request=request)
        output = _hook_output(packet)
        output["hookSpecificOutput"]["additionalContext"] += (
            "\nFollow the auto-run branch of $work-start, then the shared $work-finish."
        )
        if request["is_resume"]:
            output["hookSpecificOutput"]["additionalContext"] += (
                "\n중단된 오토런을 재개하는 첫 실행입니다. 사용자가 같은 Codex 대화에서 수동 작업했을 수 있지만 "
                "그랬다고 단정하지 마세요. 중단 이후 대화, 현재 파일·Git 상태, 기존 Run과 검증 기록을 확인하고 "
                "남은 작업을 판단하세요. 수동 수정은 자동 검증 근거가 아니므로 필요한 검증을 다시 수행하세요. "
                "최종 검토 요청이면 구현이나 AC 변경 없이 검토만 한다는 기존 규칙을 유지하세요."
            )
        return output
    request_text = strip_work_prefix(prompt)
    if request_text is None:
        return _hook_output()
    recovery: ups_recovery.RecoveryReport | None = None
    try:
        session_id = _required_string(event, "session_id")
        turn_id = _required_string(event, "turn_id")
        bindings_directory = os.environ.get("HARNESS_BINDINGS_DIRECTORY") or runtime_binding.DEFAULT_BINDINGS_DIRECTORY
        recovery = ups_recovery.reconcile_current_session(
            session_id=session_id,
            current_turn_id=turn_id,
            database_path=database_path,
            bindings_directory=bindings_directory,
        )
        if not recovery.can_continue:
            return _hook_output(
                _selection_packet(
                    "error",
                    reason=(recovery.warnings[0] if recovery.warnings else "recovery_failed"),
                    recovery=recovery.as_packet(),
                    request=request_text,
                )
            )
        cleanup = review_plans.cleanup_orphan_review_plans(database_path=database_path)
        recovery.warnings.extend(cleanup["warnings"])
        selections_directory = _selection_directory(database_path)
        cleanup_expired_selection_files(selections_directory)
        request_path = write_selection_request(
            request_id=str(uuid4()), session_id=session_id, turn_id=turn_id,
            session_label=_codex_session_name(session_id),
            work_items=state_store.list_selectable_work_items(database_path=database_path),
            selections_directory=selections_directory,
        )
    except Exception as error:
        return _hook_output(
            _selection_packet(
                "error",
                reason=type(error).__name__,
                recovery=recovery.as_packet() if recovery else None,
                request=request_text,
            )
        )
    try:
        result = wait_for_web_selection(request_path, database_path=database_path)
        if result is None:
            return _hook_output(
                _selection_packet(
                    "timed_out",
                    message="웹 콘솔 탭을 열고 같은 w/ 요청을 다시 보내세요.",
                    recovery=recovery.as_packet() if recovery else None,
                    request=request_text,
                )
            )
        packet = validate_selection_result(
            request_path, result, request_text=request_text
        )
        if recovery is not None:
            packet["recovery"] = recovery.as_packet()
        return _hook_output(packet)
    except Exception as error:
        return _hook_output(
            _selection_packet(
                "error",
                reason=type(error).__name__,
                message=str(error) if isinstance(error, HookInputError) else "WI 선택에 실패했습니다. 웹 콘솔을 확인한 뒤 같은 w/ 요청을 다시 보내세요.",
                recovery=recovery.as_packet() if recovery else None,
                request=request_text,
            )
        )
    finally:
        request_path.unlink(missing_ok=True)


def main() -> int:
    """Read Hook JSON from stdin and emit Codex Hook JSON to stdout."""

    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    result = dispatch_user_prompt_submit(
        payload,
        database_path=shared_paths.state_database_from_environment(),
    )
    json.dump(result, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
