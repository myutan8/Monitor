"""Minimal stdio MCP server used only behind ANTIGRAVITY_MONITOR_LOW_MEMORY=1.

The full mcp SDK (v2) pulls in client transports, Starlette, uvicorn, auth and
OAuth helpers even though Monitor only needs stdio JSON-RPC with tools and one
UI resource.  This module implements that small, stable protocol subset so a
low-memory Monitor process does not pay for those unused components.

Protocol contract is intentionally narrow and verified against the SDK's
responses: initialize, tools/list, tools/call, resources/list, resources/read,
resources/templates/list, prompts/list and ping.  Newlines delimit JSON-RPC
messages over stdin/stdout, as required by the MCP stdio transport.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import sys
import threading
import typing

from pydantic import create_model


class TextContent:
    def __init__(self, type: str = "text", text: str = "", **extra):
        self.type = type
        self.text = text
        self.extra = extra


class CallToolResult:
    def __init__(self, content=None, structuredContent=None, isError=False, meta=None, **kwargs):
        self.content = list(content or [])
        self.structured_content = structuredContent if structuredContent is not None else kwargs.get("structured_content")
        self.is_error = bool(isError or kwargs.get("is_error", False))
        self.meta = meta

    def model_dump(self, *, by_alias: bool = True, exclude_none: bool = True, **kwargs):
        content = []
        for item in self.content:
            if isinstance(item, TextContent):
                entry = {"type": item.type, "text": item.text}
                entry.update(item.extra)
                content.append(entry)
            elif isinstance(item, dict):
                content.append(item)
            elif hasattr(item, "model_dump"):
                content.append(item.model_dump(by_alias=True, exclude_none=True))
        out = {"content": content, "isError": self.is_error}
        if self.structured_content is not None or not exclude_none:
            out["structuredContent"] = self.structured_content
        if self.meta is not None and not exclude_none:
            out["_meta"] = self.meta
        return out


class _Tool:
    __slots__ = ("name", "title", "description", "annotations", "meta", "func", "model", "schema")

    def __init__(self, name, title, description, annotations, meta, func):
        self.name = name
        self.title = title
        self.description = description
        self.annotations = annotations
        self.meta = meta
        self.func = func
        self.model = None
        self.schema = None


class _Resource:
    __slots__ = ("uri", "name", "description", "mime_type", "meta", "func")

    def __init__(self, uri, name, description, mime_type, meta, func):
        self.uri = uri
        self.name = name
        self.description = description
        self.mime_type = mime_type
        self.meta = meta
        self.func = func


def _arguments_model(tool: _Tool):
    if tool.model is not None:
        return tool.model, tool.schema
    func = tool.func
    hints = typing.get_type_hints(func, include_extras=True)
    fields = {}
    for pname, param in inspect.signature(func).parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        annotation = hints.get(pname, param.annotation if param.annotation is not inspect.Parameter.empty else typing.Any)
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[pname] = (annotation, default)
    model = create_model(tool.name + "Arguments", **fields)
    schema = model.model_json_schema()
    tool.model, tool.schema = model, schema
    return model, schema


class LiteMCPServer:
    def __init__(self, name: str, instructions: str = "", version: str = ""):
        self.name = name
        self.instructions = instructions
        self.version = version
        self._tools = {}
        self._resources = {}
        self._write_lock = threading.Lock()

    # -- registration (mirrors the two decorators server.py uses) ----------
    def tool(self, name=None, title=None, description=None, annotations=None, meta=None, **kwargs):
        def decorator(func):
            tool = _Tool(name or func.__name__, title, description or (func.__doc__ or ""), annotations, meta, func)
            self._tools[tool.name] = tool
            return func
        if callable(name):
            func = name
            name = None
            return decorator(func)
        return decorator

    def resource(self, uri, name=None, description="", mime_type="text/plain", meta=None, **kwargs):
        def decorator(func):
            resource = _Resource(uri, name or func.__name__, description or (func.__doc__ or ""), mime_type, meta, func)
            self._resources[uri] = resource
            return func
        return decorator

    # -- protocol helpers --------------------------------------------------
    def _tool_list(self):
        tools = []
        for tool in self._tools.values():
            _model, schema = _arguments_model(tool)
            entry = {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": schema,
                "annotations": tool.annotations or {},
            }
            if tool.title is not None:
                entry["title"] = tool.title
            if tool.meta is not None:
                entry["_meta"] = tool.meta
            tools.append(entry)
        return {"tools": tools}

    def _resource_list(self):
        resources = []
        for resource in self._resources.values():
            entry = {"uri": resource.uri, "name": resource.name, "description": resource.description,
                     "mimeType": resource.mime_type}
            if resource.meta is not None:
                entry["_meta"] = resource.meta
            resources.append(entry)
        return {"resources": resources}

    def _read_resource(self, uri):
        resource = self._resources.get(uri)
        if resource is None:
            raise ValueError(f"Unknown resource: {uri}")
        text = resource.func()
        entry = {"uri": uri, "mimeType": resource.mime_type, "text": text}
        if resource.meta is not None:
            entry["_meta"] = resource.meta
        return {"contents": [entry]}

    def _call_tool(self, name, arguments):
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"Unknown tool: {name}")
        model, _schema = _arguments_model(tool)
        if not isinstance(arguments, dict):
            arguments = {}
        validated = model.model_validate(arguments)
        kwargs = {field: getattr(validated, field) for field in type(validated).model_fields}
        result = tool.func(**kwargs)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        if isinstance(result, (CallToolResult,)):
            payload = result.model_dump()
        elif isinstance(result, str):
            payload = {"content": [{"type": "text", "text": result}], "isError": False}
        elif isinstance(result, dict):
            payload = {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                       "structuredContent": result, "isError": False}
        else:
            payload = {"content": [{"type": "text", "text": str(result)}], "isError": False}
        return payload

    # -- stdio loop --------------------------------------------------------
    def _send(self, message, stdout):
        data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            stdout.write(data)
            stdout.flush()

    def _error(self, req_id, code, message, data=None):
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return {"jsonrpc": "2.0", "id": req_id, "error": error}

    def _handle_tool_call(self, req_id, params, stdout):
        try:
            name = params.get("name")
            arguments = params.get("arguments") or {}
            payload = self._call_tool(name, arguments)
            message = {"jsonrpc": "2.0", "id": req_id, "result": payload}
        except Exception as exc:  # keep the server alive and report a normal tool error
            message = {"jsonrpc": "2.0", "id": req_id, "result": {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            }}
        self._send(message, stdout)

    def run(self):  # pragma: no cover - exercised through stdio integration tests
        stdin = sys.stdin.buffer
        stdout = sys.stdout.buffer
        caps = {
            "prompts": {"listChanged": False},
            "resources": {"listChanged": False, "subscribe": False},
            "tools": {"listChanged": False},
        }
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line.decode("utf-8"))
            except Exception as exc:
                self._send(self._error(None, -32700, "Parse error", str(exc)), stdout)
                continue
            if not isinstance(message, dict):
                self._send(self._error(None, -32600, "Invalid request"), stdout)
                continue
            method = message.get("method")
            req_id = message.get("id")
            params = message.get("params") or {}
            if req_id is None:
                # notifications/initialized, notifications/cancelled, logging/setLevel...
                continue
            if method == "initialize":
                requested = params.get("protocolVersion")
                known = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                version = requested if requested in known else "2025-11-25"
                result = {"capabilities": caps, "protocolVersion": version,
                          "serverInfo": {"name": self.name, "version": self.version},
                          "instructions": self.instructions}
                self._send({"jsonrpc": "2.0", "id": req_id, "result": result}, stdout)
            elif method == "ping":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {}}, stdout)
            elif method == "tools/list":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": self._tool_list()}, stdout)
            elif method == "resources/list":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": self._resource_list()}, stdout)
            elif method == "resources/templates/list":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}, stdout)
            elif method == "resources/read":
                try:
                    result = self._read_resource(params.get("uri"))
                    self._send({"jsonrpc": "2.0", "id": req_id, "result": result}, stdout)
                except Exception as exc:
                    self._send(self._error(req_id, -32602, str(exc)), stdout)
            elif method == "prompts/list":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}, stdout)
            elif method == "tools/call":
                worker = threading.Thread(target=self._handle_tool_call, args=(req_id, params, stdout), daemon=True)
                worker.start()
            else:
                self._send(self._error(req_id, -32601, f"Method not found: {method}"), stdout)
