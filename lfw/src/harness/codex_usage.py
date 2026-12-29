"""Read Codex account quotas without starting a model turn.

This is a launch guard, not a billing cap: an already-running turn is allowed
to finish and may consume more than the configured reserve.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic


def read_account_limits(project_root: str | Path) -> dict:
    """Query the installed CLI using its existing account and project settings."""
    messages: Queue = Queue()
    deadline = monotonic() + 15
    with subprocess.Popen(
        ["codex", "app-server", "--listen", "stdio://"], cwd=project_root,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    ) as process:
        def read() -> None:
            try:
                for line in process.stdout:
                    try:
                        value = json.loads(line)
                        if isinstance(value, dict):
                            messages.put(value)
                    except ValueError:
                        continue
            finally:
                messages.put(None)

        Thread(target=read, daemon=True).start()

        def send(method: str, params=None, request_id=None):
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
                    raise TimeoutError("Codex 사용량 조회 시간 초과") from error
                if response is None:
                    raise RuntimeError("Codex 사용량 조회 연결이 종료되었습니다.")
                if response.get("id") == request_id:
                    if "error" in response:
                        raise RuntimeError("Codex가 사용량 조회를 거절했습니다. 로그인 및 CLI 버전을 확인하세요.")
                    result = response.get("result")
                    if not isinstance(result, dict):
                        raise RuntimeError("Codex 사용량 응답 형식이 올바르지 않습니다.")
                    return result
        try:
            send("initialize", {"clientInfo": {"name": "loomforwork", "version": "0.3.0"}}, 1)
            send("initialized")
            return send("account/rateLimits/read", {}, 2)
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


def pause_reason(snapshot: dict, five_hour_min_remaining: int, weekly_min_remaining: int) -> str | None:
    """Return a user-facing reason, failing closed for absent/invalid quota data."""
    allowed = snapshot.get("ordinaryUsageAllowed")
    if allowed is False:
        return "사용량 보호: Codex 기본 제공량을 사용할 수 없어 다음 실행을 보류했습니다."
    if allowed is not True:
        return "사용량 보호: 기본 제공량 사용 가능 여부를 확인할 수 없습니다. Codex 로그인 및 CLI 버전을 확인하세요."
    buckets = snapshot.get("rateLimitsByLimitId")
    bucket = buckets.get("codex") if isinstance(buckets, dict) else None
    if bucket is None:
        bucket = snapshot.get("rateLimits")
    if not isinstance(bucket, dict) or bucket.get("limitId") not in (None, "codex"):
        return "사용량 보호: Codex 기본 제공량의 한도 정보를 확인할 수 없습니다."
    remaining = {}
    for key in ("primary", "secondary"):
        window = bucket.get(key)
        if not isinstance(window, dict):
            continue
        minutes, used = window.get("windowDurationMins"), window.get("usedPercent")
        if minutes not in (300, 10080) or isinstance(minutes, bool):
            continue
        if isinstance(used, bool) or not isinstance(used, (int, float)) or not math.isfinite(used) or not 0 <= used <= 100:
            return "사용량 보호: Codex 잔여 사용량 값이 올바르지 않아 다음 실행을 보류했습니다."
        remaining[minutes] = min(remaining.get(minutes, 100), 100 - used)
    if 300 not in remaining or 10080 not in remaining:
        return "사용량 보호: 5시간·주간 한도 정보를 모두 확인할 수 없어 다음 실행을 보류했습니다."
    exhausted = [f"{label} 잔여량 {remaining[minutes]:g}% (기준 {threshold}% 이하)"
                 for minutes, label, threshold in ((300, "5시간", five_hour_min_remaining), (10080, "주간", weekly_min_remaining))
                 if remaining[minutes] <= threshold]
    if exhausted:
        return "사용량 보호: " + ", ".join(exhausted) + "이므로 다음 실행 전에 일시정지했습니다."
    return None
