"""Discover picker-visible models from the local Codex App Server."""

from __future__ import annotations

import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic


def list_models(project_root: Path) -> dict:
    messages: Queue = Queue()
    deadline = monotonic() + 15
    with subprocess.Popen(
        ["codex", "app-server", "--listen", "stdio://"],
        cwd=project_root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    ) as process:
        def read_messages() -> None:
            for line in process.stdout:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
            messages.put(None)

        def send(method: str, params: dict | None = None, request_id: int | None = None):
            message = {"method": method}
            if params is not None:
                message["params"] = params
            if request_id is not None:
                message["id"] = request_id
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            if request_id is None:
                return None
            while True:
                try:
                    response = messages.get(timeout=max(0, deadline - monotonic()))
                except Empty as error:
                    raise TimeoutError("Codex 모델 목록 조회 시간 초과") from error
                if response is None:
                    raise RuntimeError("Codex App Server가 응답 전에 종료되었습니다.")
                if response.get("id") == request_id:
                    if "error" in response:
                        raise RuntimeError(response["error"].get("message", "Codex 요청 실패"))
                    return response["result"]

        Thread(target=read_messages, daemon=True).start()
        try:
            send("initialize", {"clientInfo": {"name": "loomforwork", "version": "1.0"}}, 1)
            send("initialized")
            models = []
            cursor = None
            seen_cursors = set()
            while True:
                params = {"limit": 100, "includeHidden": False}
                if cursor:
                    params["cursor"] = cursor
                result = send("model/list", params, 2)
                models.extend(
                    {"id": entry["model"], "display_name": entry.get("displayName") or entry["model"],
                     "is_default": bool(entry.get("isDefault")),
                     "reasoning_efforts": [effort["reasoningEffort"] for effort in entry.get("supportedReasoningEfforts", [])],
                     "default_reasoning_effort": entry.get("defaultReasoningEffort")}
                    for entry in result["data"] if not entry.get("hidden")
                )
                cursor = result.get("nextCursor")
                if not cursor:
                    break
                if cursor in seen_cursors:
                    raise RuntimeError("Codex 모델 목록의 페이지 응답이 반복되었습니다.")
                seen_cursors.add(cursor)
            default = next((model["id"] for model in models if model["is_default"]), None)
            configured_effort = None
            try:
                config = send("config/read", {"cwd": str(project_root), "includeLayers": False}, 3)
                configured = config.get("config", {}).get("model")
                if configured in {model["id"] for model in models}:
                    default = configured
                    configured_effort = config["config"].get("model_reasoning_effort")
            except RuntimeError:
                pass
            return {"models": models, "default_model": default, "default_reasoning_effort": configured_effort}
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
