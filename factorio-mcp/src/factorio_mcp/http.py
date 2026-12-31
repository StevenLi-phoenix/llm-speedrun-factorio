"""Team mode (multi.py) as a plain MCP endpoint: POST http://127.0.0.1:<port>/mcp.

One JSON-RPC message (or batch) in, plain JSON out: no SSE stream and no session, so a client may
open a new connection per call. It listens on the loopback only and checks no credentials: whatever
publishes it (an authenticating gateway, a tailnet proxy) decides who may call.

Config (JSON file, `http` section next to the team config of multi.py):
  {"http": {"port": 8105}, "log_file": "...", "servers": {...}}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .multi import MultiConfig, MultiServer

log = logging.getLogger("factorio_mcp.http")

HOST = "127.0.0.1"
DEFAULT_PORT = 8105
MAX_BODY_BYTES = 1_000_000


def _refuse(status: int, message: str, code: int = -32600) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}, status)


async def _read_body(request: Request) -> bytes | None:
    """The body, or None once it passes MAX_BODY_BYTES."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BODY_BYTES:
            return None
    return bytes(data)


def build_http_app(multi: MultiServer) -> Starlette:
    async def mcp(request: Request) -> Response:
        if request.method != "POST":
            return _refuse(405, "method not allowed: POST only, no SSE stream")
        # A web page open on a device that reaches this port could post here: pages send Origin, and cannot send
        # JSON without a preflight.
        if request.headers.get("origin"):
            return _refuse(403, "browser requests are not accepted")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return _refuse(415, "content-type must be application/json")
        body = await _read_body(request)
        if body is None:
            return _refuse(413, "request body too large")
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            return _refuse(400, "Parse error", -32700)
        messages: list[Any] = payload if isinstance(payload, list) else [payload]
        if not messages or not all(isinstance(m, dict) for m in messages):
            return _refuse(400, "Invalid Request")
        t0 = time.monotonic()
        replies = [r for r in await asyncio.gather(*(multi.handle(m) for m in messages)) if r is not None]
        log.info(json.dumps({
            # who the gateway says is calling; it only labels the log
            "evt": "rpc", "caller": request.headers.get("x-mcp-caller", "direct")[:80],
            "methods": ",".join(str(m.get("method", "response"))[:80] for m in messages),
            "ms": int((time.monotonic() - t0) * 1000), "errors": sum("error" in r for r in replies) or None}))
        if not replies:
            return Response(status_code=202)
        return JSONResponse(replies if isinstance(payload, list) else replies[0], headers={"cache-control": "no-store"})

    return Starlette(routes=[Route("/mcp", mcp, methods=["GET", "POST", "DELETE", "PUT", "PATCH"])])


async def run_http(cfg: MultiConfig, raw: dict[str, Any]) -> None:
    port = int((raw.get("http") or {}).get("port", DEFAULT_PORT))
    multi = MultiServer(cfg)
    multi.start()
    # a stop must finish within the service manager's timeout, even while a job_wait (up to max_wait_s) is open
    server = uvicorn.Server(uvicorn.Config(build_http_app(multi), host=HOST, port=port, log_config=None,
                                           access_log=False, timeout_graceful_shutdown=5))
    log.info(json.dumps({"evt": "http.listen", "host": HOST, "port": port}))
    try:
        await server.serve()
    finally:
        await multi.close()
