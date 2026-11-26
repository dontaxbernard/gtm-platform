#!/usr/bin/env python3
"""PostToolUse capture of campaign reports from the sending tool (D24).

After a tool the workspace declares as a metrics read (client.json `connectors.sending.metrics_tools`,
each also in `read_tools`) returns, this hook saves the response verbatim to
``~/.config/gtm/pulls/<company>/<sha256>.json``, where ``<sha256>`` is the hash of the file's bytes.
The folder is outside every workspace and repository, so Claude's tools can't write there (the
guard denies paths outside the workspace and any shell command naming the folder).
`scripts/sending_import.py` reads numbers only from these captures, so a snapshot's numbers trace
back to what the tool returned, not to something typed in conversation.

Only campaign reports are captured, never contact lists or replies. The importer deletes the
captures it reads; anything left is deleted after a day (on the next capture or session start) and
when the company is offboarded. Client mode only. Fails open: an error captures nothing, and the
import then has nothing to read.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Mapping
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common

MAX_BYTES = 5 * 1024 * 1024
MAX_AGE_SECONDS = 24 * 3600
CAPTURE_VERSION = 1


def response_payload(response: Any) -> Any:
    """The tool's structured output from a PostToolUse `tool_response`, or None if it isn't JSON."""
    if isinstance(response, Mapping):
        if isinstance(response.get("structuredContent"), (Mapping, list)):
            return response["structuredContent"]
        if "content" in response:
            return response_payload(response["content"])
        return dict(response)
    if isinstance(response, list):
        if response and all(isinstance(b, Mapping) and "type" in b for b in response):  # MCP content blocks
            if all(b.get("type") == "text" for b in response):
                return response_payload("".join(str(b.get("text", "")) for b in response))
            return None
        return response
    if isinstance(response, str):
        try:
            return json.loads(response)
        except ValueError:
            return None
    return None


def capture_bytes(tool: str, captured_at: str, payload: Any) -> bytes:
    doc = {"schema_version": CAPTURE_VERSION, "tool": tool, "captured_at": captured_at, "response": payload}
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def prune(folder: str, now: float) -> None:
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        path = os.path.join(folder, name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) > MAX_AGE_SECONDS:
                os.unlink(path)
        except OSError:
            continue


def process(payload: Mapping[str, Any], root: str) -> str | None:
    """Capture one call; return a note for Claude naming the capture, or None."""
    tool_name = str(payload.get("tool_name") or "")
    if not tool_name.startswith(common.SENDING_PREFIX):
        return None
    tool = tool_name[len(common.SENDING_PREFIX) :]
    client = common.load_client(root)
    if client is None or tool not in common.sending_metrics_tools(client):
        return None
    folder = common.capture_root(str(client["id"]))
    prune(folder, time.time())
    response = payload.get("tool_response")
    if isinstance(response, Mapping) and response.get("isError") is True:
        return f"The {tool} call returned an error, so nothing was captured; read the report again."
    data = response_payload(response)
    if not isinstance(data, (Mapping, list)):
        return None
    when = common.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    blob = capture_bytes(tool, when, data)
    if len(blob) > MAX_BYTES:
        return f"The {tool} response is larger than {MAX_BYTES // (1024 * 1024)} MB and was not captured for import."
    digest = hashlib.sha256(blob).hexdigest()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, f"{digest}.json")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, path)
    common.audit(
        mode=common.MODE_CLIENT,
        client_id=str(client["id"]),
        tool=tool_name,
        decision="capture",
        rule_id="CAPTURE",
        extra={"capture": digest[:12]},
    )
    return (
        f"Captured this {tool} response for import as pull {digest[:12]}. To store its numbers, run "
        f"scripts/sending_import.py metrics --pull {digest[:12]} (repeat --pull for each page)."
    )


def main() -> int:
    try:
        payload = common.read_payload()
        root = common.project_dir(payload)
        if common.detect_mode(root) != common.MODE_CLIENT:
            return 0
        message = process(payload, root)
        if message:
            common.emit(common.additional_context("PostToolUse", message))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
