"""Short-lived browser selection requests for the UPS hook."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import work_item_picker


class Registration(BaseModel):
    state_database: str
    selection: dict[str, Any]


class Choice(BaseModel):
    request_id: str
    status: str
    work_item_id: str | None = None


class SelectionStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: dict[str, dict[str, Any]] = {}
        self.results: dict[str, dict[str, Any]] = {}

    def prune(self) -> None:
        now = datetime.now(timezone.utc)
        for request_id, selection in list(self.requests.items()):
            try:
                expiry = work_item_picker.parse_timestamp(selection["expires_at"], "expires_at")
                expired = now >= expiry + (timedelta(seconds=30) if request_id in self.results else timedelta())
            except (KeyError, work_item_picker.SelectionFileError):
                expired = True
            if expired:
                self.requests.pop(request_id, None)
                self.results.pop(request_id, None)


def _check_browser_origin(request: Request) -> None:
    host = request.headers.get("host", "")
    if host.split(":", 1)[0] not in {"127.0.0.1", "localhost"}:
        raise HTTPException(403, "local host required")
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != f"http://{host}":
        raise HTTPException(403, "same origin required")


def _session_label(selection: dict[str, Any]) -> str:
    label = selection.get("session_label")
    if isinstance(label, str) and (label := " ".join(label.split())):
        return label[:120]
    session_id = selection["session_id"]
    suffix = session_id[-8:] if len(session_id) > 8 else selection["request_id"][:8]
    return f"세션 {suffix}"


def create_router(store: SelectionStore) -> APIRouter:
    router = APIRouter(prefix="/api/selections")

    @router.post("")
    def register(payload: Registration, request: Request) -> dict[str, str]:
        _check_browser_origin(request)
        database = Path(request.app.state.database_path).resolve()
        if Path(payload.state_database).resolve() != database:
            raise HTTPException(409, "state database mismatch")
        selection = payload.selection
        try:
            request_id = selection["request_id"]
            expires = work_item_picker.parse_timestamp(selection["expires_at"], "expires_at")
            if not isinstance(request_id, str) or not request_id or not isinstance(selection["work_items"], list):
                raise ValueError("invalid selection")
            if not all(isinstance(selection.get(key), str) and selection[key] for key in ("session_id", "turn_id")):
                raise ValueError("invalid selection")
        except (KeyError, ValueError, work_item_picker.SelectionFileError):
            raise HTTPException(422, "invalid selection request") from None
        if datetime.now(timezone.utc) >= expires:
            raise HTTPException(410, "selection expired")
        with store.lock:
            store.prune()
            if request_id in store.requests:
                raise HTTPException(409, "request already registered")
            store.requests[request_id] = selection
        return {"request_id": request_id, "state_database": str(database)}

    @router.get("")
    def pending(request: Request) -> dict[str, Any]:
        _check_browser_origin(request)
        with store.lock:
            store.prune()
            return {"requests": [
                {"request_id": key, "expires_at": value["expires_at"], "work_items": value["work_items"],
                 "session_label": _session_label(value)}
                for key, value in store.requests.items() if key not in store.results
            ]}

    @router.post("/choice")
    def choose(choice: Choice, request: Request) -> dict[str, Any]:
        _check_browser_origin(request)
        with store.lock:
            store.prune()
            selection = store.requests.get(choice.request_id)
            if selection is None:
                raise HTTPException(404, "selection not found")
            if choice.request_id in store.results:
                return store.results[choice.request_id]
            if choice.status not in {"selected", "cancelled"}:
                raise HTTPException(422, "invalid choice status")
            if choice.status == "selected" and choice.work_item_id not in {item.get("id") for item in selection["work_items"] if isinstance(item, dict)}:
                raise HTTPException(422, "unknown work item")
            if choice.status == "cancelled" and choice.work_item_id is not None:
                raise HTTPException(422, "cancelled choice has work item")
            result: dict[str, Any] = {
                "schema_version": selection["schema_version"],
                "request_id": choice.request_id,
                "session_id": selection["session_id"],
                "turn_id": selection["turn_id"],
                "created_at": work_item_picker.format_timestamp(work_item_picker.utc_now()),
                "status": choice.status,
            }
            if choice.status == "selected":
                result["work_item_id"] = choice.work_item_id
            store.results[choice.request_id] = result
            return result

    @router.get("/{request_id}/result")
    def result(request_id: str, request: Request) -> dict[str, Any]:
        _check_browser_origin(request)
        with store.lock:
            store.prune()
            if request_id not in store.requests:
                raise HTTPException(404, "selection not found")
            return {"result": store.results.get(request_id)}

    @router.delete("/{request_id}")
    def finish(request_id: str, request: Request) -> dict[str, bool]:
        _check_browser_origin(request)
        with store.lock:
            store.requests.pop(request_id, None)
            store.results.pop(request_id, None)
        return {"removed": True}

    return router
