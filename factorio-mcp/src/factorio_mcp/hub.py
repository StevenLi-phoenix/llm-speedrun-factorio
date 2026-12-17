"""Reverse-connect a team server (multi.py) to a relay hub.

The hub is a public HTTPS MCP endpoint that cannot reach the game machine; this
process dials the hub's WebSocket instead and answers the MCP messages it
relays. Wire protocol (JSON text frames):

  agent -> hub  {"type": "register", "machine": str, "version": str}
  hub -> agent  {"type": "registered", "ok": true}
  hub -> agent  {"type": "rpc", "id": str, "session": str, "init": bool, "payload": <JSON-RPC message or batch>}
  agent -> hub  {"type": "rpc_result", "id": str, "payload": [<JSON-RPC responses>]}
             or {"type": "rpc_error", "id": str, "code": "agent_error", "message": str}
  hub -> agent  {"type": "close_session", "session": str}
  either way    {"type": "ping"} / {"type": "pong"}

Config (JSON file, `hub` section next to the team config of multi.py):
  {"hub": {"url": "wss://<hub>/mcp/factorio/ws", "token_file": "...", "token_header": "x-factorio-token"},
   "machine": "<name shown by the hub>", "log_file": "...", "servers": {...}}
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .multi import MultiConfig, MultiServer

log = logging.getLogger("factorio_mcp.hub")

AGENT_VERSION = "1.0.0"
PING_EVERY_S = 30
STALE_AFTER_S = 90
MAX_BACKOFF_S = 60


async def _answer(multi: MultiServer, frame: dict[str, Any]) -> dict[str, Any]:
    payload = frame.get("payload")
    messages = payload if isinstance(payload, list) else [payload]
    t0 = time.monotonic()
    replies = [r for r in await asyncio.gather(*(multi.handle(m) for m in messages)) if r is not None]
    methods = ",".join(str(m.get("method", "response")) if isinstance(m, dict) else "?" for m in messages)
    tools = [m.get("params", {}).get("name") for m in messages if isinstance(m, dict) and m.get("method") == "tools/call"]
    log.info(json.dumps({"evt": "rpc", "session": str(frame.get("session", ""))[:8], "methods": methods,
                         "tools": ",".join(map(str, tools)) or None, "ms": int((time.monotonic() - t0) * 1000),
                         "errors": sum(1 for r in replies if "error" in r) or None}))
    return {"type": "rpc_result", "id": frame.get("id"), "payload": replies}


async def run_hub(cfg: MultiConfig, raw: dict[str, Any]) -> None:
    hub = raw.get("hub") or {}
    url = hub.get("url")
    if not url:
        raise ValueError("config needs hub.url")
    token_file = Path(hub.get("token_file", "")).expanduser()
    header = hub.get("token_header", "x-factorio-token")
    machine = raw.get("machine") or socket.gethostname()

    multi = MultiServer(cfg)
    multi.start()
    backoff = 1.0
    try:
        while True:
            try:
                token = token_file.read_text().strip()
            except OSError as e:
                log.error(json.dumps({"evt": "token.missing", "file": str(token_file), "error": str(e)}))
                await asyncio.sleep(60)
                continue
            try:
                async with connect(url, additional_headers={header: token}, ping_interval=None,
                                   max_size=32 * 1024 * 1024, open_timeout=20) as ws:
                    backoff = 1.0
                    log.info(json.dumps({"evt": "hub.open", "url": url}))
                    await ws.send(json.dumps({"type": "register", "machine": machine, "version": AGENT_VERSION}))
                    await _session(ws, multi)
            except (OSError, ConnectionClosed, asyncio.TimeoutError) as e:
                log.warning(json.dumps({"evt": "hub.closed", "error": f"{type(e).__name__}: {e}"[:300],
                                        "retry_s": backoff}))
            except Exception as e:  # noqa: BLE001 - a handshake refusal (401) lands here too
                log.warning(json.dumps({"evt": "hub.error", "error": f"{type(e).__name__}: {e}"[:300],
                                        "retry_s": backoff}))
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
    finally:
        await multi.close()


async def _session(ws, multi: MultiServer) -> None:
    last_seen = time.monotonic()
    send_lock = asyncio.Lock()
    tasks: set[asyncio.Task] = set()

    async def send(obj: dict[str, Any]) -> None:
        async with send_lock:
            await ws.send(json.dumps(obj))

    async def pinger() -> None:
        while True:
            await asyncio.sleep(PING_EVERY_S)
            if time.monotonic() - last_seen > STALE_AFTER_S:
                log.warning(json.dumps({"evt": "hub.stale"}))
                await ws.close()
                return
            await send({"type": "ping"})

    async def handle_rpc(frame: dict[str, Any]) -> None:
        try:
            out = await _answer(multi, frame)
        except Exception as e:  # noqa: BLE001
            log.exception("rpc frame failed")
            out = {"type": "rpc_error", "id": frame.get("id"), "code": "agent_error",
                   "message": f"bridge agent error: {type(e).__name__}: {e}"}
        try:
            await send(out)
        except ConnectionClosed:
            log.warning(json.dumps({"evt": "rpc.reply_lost", "id": str(frame.get("id"))[:8]}))

    ping_task = asyncio.create_task(pinger())
    try:
        async for raw in ws:
            last_seen = time.monotonic()
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            kind = frame.get("type")
            if kind == "ping":
                await send({"type": "pong"})
            elif kind == "registered":
                log.info(json.dumps({"evt": "hub.registered"}))
            elif kind == "close_session":
                log.info(json.dumps({"evt": "session.closed", "session": str(frame.get("session"))[:8]}))
            elif kind == "rpc":
                t = asyncio.create_task(handle_rpc(frame))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
    finally:
        ping_task.cancel()
