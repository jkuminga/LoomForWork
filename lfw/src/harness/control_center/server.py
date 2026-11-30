"""Start the local Control Center on its requested port or a free port."""

from __future__ import annotations

import argparse
import errno
import os
import socket
import json
from pathlib import Path

import uvicorn

from .app import create_app
from .. import shared_paths


HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def reserve_port(requested_port: int) -> tuple[socket.socket, bool]:
    """Bind once and keep the socket open through Uvicorn startup."""

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind((HOST, requested_port))
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            listener.close()
            raise
        listener.bind((HOST, 0))
        return listener, True
    return listener, False


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Harness Control Center")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARNESS_CONTROL_CENTER_PORT", DEFAULT_PORT)))
    parser.add_argument(
        "--project-root",
        type=Path,
        help="project directory whose name appears in the browser tab and console",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")

    listener, fallback = reserve_port(args.port)
    actual_port = listener.getsockname()[1]
    if fallback:
        print(f"Port {args.port} is in use; using port {actual_port}.", flush=True)
    try:
        app = create_app(project_root=args.project_root)
        marker = shared_paths.DATA_DIRECTORY / "runtime" / "control-center.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker_payload = {
            "schema_version": 1,
            "base_url": f"http://{HOST}:{actual_port}",
            "pid": os.getpid(),
            "state_database": str(app.state.database_path.resolve()),
        }
        temporary = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(marker_payload) + "\n", encoding="utf-8")
        os.replace(temporary, marker)
        print(f"Harness Control Center: http://{HOST}:{actual_port}", flush=True)
        config = uvicorn.Config(app, host=HOST, port=actual_port)
        uvicorn.Server(config).run(sockets=[listener])
    finally:
        if "marker" in locals():
            try:
                if json.loads(marker.read_text(encoding="utf-8")).get("pid") == os.getpid():
                    marker.unlink()
            except (OSError, ValueError):
                pass
        listener.close()


if __name__ == "__main__":
    main()
