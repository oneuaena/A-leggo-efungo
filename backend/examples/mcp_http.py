"""Minimal interoperable single-request MCP Streamable HTTP endpoint."""

import ipaddress
import json
from collections.abc import Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from jsonschema import validate
from jsonschema.exceptions import ValidationError

_MAX_REQUEST_BYTES = 256 * 1024
_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def serve(name: str, tools: list[dict], functions: dict[str, Callable]) -> FastAPI:
    app = FastAPI(title=name, docs_url=None, redoc_url=None, openapi_url=None)
    catalog = {tool["name"]: tool for tool in tools}

    @app.post("/mcp")
    async def rpc(request: Request):
        try:
            peer = request.client.host if request.client else ""
            host = urlsplit("//" + request.headers.get("host", "")).hostname
            permitted = ipaddress.ip_address(peer).is_loopback and host in {"127.0.0.1", "::1", "localhost"}
        except ValueError:
            permitted = False
        if not permitted or request.headers.get("origin"):
            raise HTTPException(403, "Local MCP client required")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > _MAX_REQUEST_BYTES:
                raise HTTPException(413, "MCP request exceeds the size limit")
        try:
            message = json.loads(body)
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})

        def error(code: int, detail: str):
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": code, "message": detail}}

        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error(-32600, "Invalid MCP request")
        method = message.get("method")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Required object params")
        if "id" not in message and isinstance(method, str) and method.startswith("notifications/"):
            return Response(status_code=202)
        if method == "initialize":
            version = params.get("protocolVersion")
            result = {"protocolVersion": version if isinstance(version, str) and version in _PROTOCOLS else "2025-03-26",
                      "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": name, "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or tool_name not in catalog:
                return error(-32602, "Unknown tool")
            arguments = params.get("arguments", {})
            try:
                validate(arguments, catalog[tool_name]["inputSchema"])
            except ValidationError:
                return error(-32602, "Arguments failed tool schema validation")
            from starlette.concurrency import run_in_threadpool

            try:
                value = await run_in_threadpool(functions[tool_name], arguments)
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
            except (ValueError, OSError):
                result = {"isError": True, "content": [{"type": "text", "text": "Source or input unavailable. No result generated."}]}
        else:
            return error(-32601, "Method not found")
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}

    return app
