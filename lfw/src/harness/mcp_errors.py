"""Register MCP tools with actionable domain errors and distinct system failures."""

from functools import wraps
from inspect import signature
import sqlite3
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from . import state_store
from .runtime_binding import RuntimeBindingError


def domain_tool(server: Any, **options: Any):
    """Preserve tool schemas while translating known boundary failures."""
    def decorate(operation):
        parameters = signature(operation)

        @wraps(operation)
        def invoke(*args, **kwargs):
            identifiers = ", ".join(
                f"{key}={value}" for key, value in parameters.bind(*args, **kwargs).arguments.items()
                if key.endswith("_id") and isinstance(value, str)
            )
            context = f" ({operation.__name__}: {identifiers})" if identifiers else f" ({operation.__name__})"
            try:
                return operation(*args, **kwargs)
            except state_store.NotFoundError as error:
                raise ToolError(f"[not_found] {error}{context} · Check the supplied entity ID with a read tool before retrying.") from error
            except state_store.StateStoreError as error:
                raise ToolError(f"[state_error] {error}{context} · Read the current WorkItem/Run context and correct the input or state before retrying.") from error
            except RuntimeBindingError as error:
                raise ToolError(f"[binding_error] {error}{context} · Check the current session Runtime Binding before retrying.") from error
            except (OSError, sqlite3.Error) as error:
                raise ToolError(f"[system_error] {type(error).__name__}: {error}{context} · Check database/file access and the server environment before retrying; do not change domain input to bypass this failure.") from error
        return server.tool(**options)(invoke)
    return decorate
