#!/usr/bin/env python3
"""Stdio MCP helper for isolated Phase 3 canaries. Does not touch production."""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


class McpCanaryError(AssertionError):
    """Canary MCP invocation failed."""


def _rpc(method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


def parse_tool_result(msg: dict[str, Any]) -> dict[str, Any]:
    if "error" in msg:
        raise McpCanaryError(f"jsonrpc error: {msg['error']}")
    result = msg.get("result") or {}
    content = result.get("content") or []
    texts = [c.get("text") for c in content if c.get("type") == "text" and c.get("text")]
    parsed: dict[str, Any] | None = None
    if texts:
        parsed = json.loads(texts[0])
    elif isinstance(result, dict) and "status" in result:
        parsed = result
    if result.get("isError"):
        return parsed or {"isError": True, "raw": result}
    if parsed is None:
        raise McpCanaryError(f"empty tool content: {msg}")
    return parsed


class IsolatedMcpClient:
    def __init__(self, *, profile: str, service: str, extra_env: dict[str, str] | None = None):
        self.profile = profile
        self.service = service
        self.extra_env = extra_env or {}

    def _compose_cmd(self) -> list[str]:
        cmd = [
            "docker",
            "compose",
            "-f",
            str(ROOT / "docker-compose.mcp-canary.yml"),
            "--profile",
            self.profile,
            "run",
            "--rm",
            "-T",
        ]
        for key, value in self.extra_env.items():
            cmd.extend(["-e", f"{key}={value}"])
        cmd.append(self.service)
        return cmd

    def session(self, calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            _rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "phase3-canary", "version": "0"},
                },
                1,
            ),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        next_id = 2
        ids: list[int] = []
        for name, payload in calls:
            if name == "tools/list":
                messages.append(_rpc("tools/list", {}, next_id))
            elif name == "__raw__":
                messages.append(payload)
                payload = {**payload, "id": next_id}
                messages[-1] = payload
            else:
                messages.append(
                    _rpc(
                        "tools/call",
                        {"name": name, "arguments": {"payload": payload}},
                        next_id,
                    )
                )
            ids.append(next_id)
            next_id += 1
        blob = "\n".join(json.dumps(m) for m in messages) + "\n"
        proc = subprocess.run(
            self._compose_cmd(),
            input=blob.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT),
            check=False,
        )
        if proc.returncode != 0:
            raise McpCanaryError(
                f"{self.service} failed rc={proc.returncode}: {proc.stderr.decode()}"
            )
        lines = [json.loads(line) for line in proc.stdout.decode().splitlines() if line.strip()]
        by_id = {item["id"]: item for item in lines if "id" in item}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise McpCanaryError(f"missing MCP responses {missing}: {proc.stdout.decode()[:2000]}")
        return [by_id[i] for i in ids]

    def tools_list(self) -> list[dict[str, Any]]:
        msg = self.session([("tools/list", {})])[0]
        if "error" in msg:
            raise McpCanaryError(msg["error"])
        return list(msg["result"]["tools"])

    def call(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return parse_tool_result(self.session([(name, payload)])[0])

    def call_raw(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.session([(name, payload)])[0]


def envelope(**fields: Any) -> dict[str, Any]:
    body = {
        "request_id": str(uuid.uuid4()),
        "idempotency_key": str(uuid.uuid4()),
    }
    body.update(fields)
    return body
