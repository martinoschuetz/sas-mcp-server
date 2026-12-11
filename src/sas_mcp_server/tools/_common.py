# Copyright © 2025, SAS Institute Inc., Cary, NC, USA.  All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared per-request session helpers for the tiered tool modules.

Every tier reuses the same two context managers to open an authenticated Viya
client. They depend on the server's ``get_token`` callable, so
:func:`make_session_helpers` binds it once and returns the pair; each tier's
``register(mcp, get_token)`` unpacks them at the top of its body, leaving the
individual tool bodies calling ``viya_session(...)`` /
``compute_tool_session(...)`` exactly as they did in the monolithic module. This
is the single shared dependency of the tiers — no tier imports another, so any
subset of tiers can be registered on its own.
"""

import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastmcp import Context
from pydantic import AliasChoices, Field

from .. import config
from ..env import env_bool
from ..viya_client import logger, make_client
from ..viya_utils import get_cached_session

# --- tolerant input coercion -------------------------------------------------
# Some MCP clients (observed live: Claude Cowork) serialize optional list/dict
# parameters as JSON-ENCODED STRINGS ('[{"addData": ...}]' instead of the
# array), and the model cannot fix that from its side — pydantic rejects the
# call before the tool body runs. These BeforeValidator coercions absorb the
# whole failure class server-side without changing the published JSON schema
# (BeforeValidator does not alter the annotated type's schema).


# The SAS code parameter of execute_sas_code and submit_batch_job. Agents
# called both with ``code=`` and lost a round trip to the validation error, so
# ``code`` is accepted too. The published schema still names only
# ``sas_code``; passing both is refused as ambiguous.
SasCode = Annotated[str, Field(validation_alias=AliasChoices("sas_code", "code"))]


def coerce_json_list(value: Any) -> Any:
    """Parse a JSON-encoded string into the list it encodes."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(
                "expected a JSON array (got an unparseable string). Pass the value as a "
                "real array, not a quoted JSON string."
            ) from exc
        if not isinstance(parsed, list):
            # ValueError, not TypeError: pydantic only converts ValueError into
            # a clean validation error inside a BeforeValidator.
            raise ValueError("expected a JSON array; the string decodes to a non-array value.")  # noqa: TRY004
        return parsed
    return value


def coerce_str_or_json_list(value: Any) -> Any:
    """Like :func:`coerce_json_list`, but a bare string becomes a 1-element list.

    ``report_objects='["Overview"]'`` and ``report_objects='Overview'`` were both
    observed live; each has exactly one sensible reading. A string that merely
    LOOKS like JSON but isn't (a label such as ``'[Draft] Overview'``) is a
    label, and a double-encoded scalar (``'"Overview"'``) unwraps once.
    """
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                return [value]  # a label that happens to start with '['
            if isinstance(parsed, list):
                return parsed
            return [value]
        if text.startswith('"'):
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                return [value]
            if isinstance(parsed, str):
                return [parsed]
        return [value]
    return value


def coerce_json_dict(value: Any) -> Any:
    """Parse a JSON-encoded string into the object it encodes."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(
                "expected a JSON object (got an unparseable string). Pass the value as a "
                "real object, not a quoted JSON string."
            ) from exc
        if not isinstance(parsed, dict):
            # ValueError, not TypeError: see coerce_json_list.
            raise ValueError("expected a JSON object; the string decodes to a non-object value.")  # noqa: TRY004
        return parsed
    return value


def is_localhost_url(url: str | None) -> bool:
    """True when *url* targets loopback/localhost (or is unset)."""
    if not url:
        return True
    host = (urlsplit(url).hostname or "").strip().lower()
    return host in ("", "localhost", "127.0.0.1", "::1")


def check_local_file_access(
    raw_path: str,
    *,
    allow_dir: bool = False,
) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate whether reading *raw_path* from the server's local filesystem is permitted.

    Enforces two controls:
    1. ``ALLOW_LOCAL_FILE_UPLOAD`` — when explicitly set, that boolean governs.
       When unset, localhost/stdio deployments default to ``True`` while remote
       HTTP deployments (non-localhost ``MCP_BASE_URL``) fail safe to ``False``.
    2. ``LOCAL_UPLOAD_ROOT`` — when configured, the resolved path must remain
       inside that root directory (prevents reading arbitrary host/container files).
    """
    if "ALLOW_LOCAL_FILE_UPLOAD" in os.environ:
        allowed = env_bool("ALLOW_LOCAL_FILE_UPLOAD", True)
    else:
        base_url = os.getenv("MCP_BASE_URL") or config.MCP_BASE_URL
        allowed = is_localhost_url(base_url)

    if not allowed:
        return None, {
            "status": "file_upload_disabled",
            "message": (
                "Server-side file reads are disabled "
                "(ALLOW_LOCAL_FILE_UPLOAD=false). Use url or the upload_inline_data tool."
            ),
        }

    path = Path(raw_path).expanduser()
    resolved = path.resolve()

    root_raw = os.getenv("LOCAL_UPLOAD_ROOT", "").strip()
    if root_raw:
        root_resolved = Path(root_raw).expanduser().resolve()
        if not resolved.is_relative_to(root_resolved):
            return None, {
                "status": "file_path_not_allowed",
                "file_path": raw_path,
                "message": (
                    f"Path '{raw_path}' is outside the configured LOCAL_UPLOAD_ROOT directory."
                ),
            }

    if allow_dir:
        if not resolved.exists():
            return None, {"status": "error", "message": f"Path not found: {raw_path}"}
    elif not resolved.is_file():
        return None, {
            "status": "file_not_found",
            "file_path": raw_path,
            "message": (
                f"No readable file at '{raw_path}' on the server host. In "
                "stdio mode that host is your local machine; pass an absolute path."
            ),
        }

    return resolved, None


def make_session_helpers(get_token: Callable[[Context], Awaitable[str]]):
    """Build the ``(viya_session, compute_tool_session)`` context managers.

    Both close over *get_token* — the ``async def get_token(ctx) -> str`` the
    server passes to ``register_tools`` — so tool bodies need no token plumbing.
    """

    @asynccontextmanager
    async def viya_session(name: str, ctx: Context) -> AsyncIterator[httpx.AsyncClient]:
        """Log tool usage, resolve a Viya token, and yield an authed client.

        Collapses the per-tool preamble (log line + token fetch + client
        construction) into one context manager shared by every tool.
        """
        logger.info("--- TOOL USED: %s ---", name)
        token = await get_token(ctx)
        async with make_client(token) as client:
            yield client

    @asynccontextmanager
    async def compute_tool_session(
        name: str, ctx: Context, context_name: str
    ) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
        """Like :func:`viya_session` but also resolves the cached compute session.

        Yields ``(client, session_id)`` where *session_id* is the reusable
        per-user compute session for *context_name* — created on first use and
        reused (not torn down) on later calls. Use ``reset_compute_session`` to
        discard it.
        """
        logger.info("--- TOOL USED: %s ---", name)
        token = await get_token(ctx)
        async with make_client(token) as client:
            session_id = await get_cached_session(client, context_name, token)
            yield client, session_id

    return viya_session, compute_tool_session
