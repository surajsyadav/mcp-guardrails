"""The MCP server: tools over sample data, behind API keys, tool groups and an audit log.

Every request passes through :class:`Guardrails`, a server middleware that:

* finds the caller's API key (the ``Authorization: Bearer`` header over HTTP, or the key the
  server was started with over stdio) and checks it isn't unknown, expired or revoked;
* hides tools the key may not use from ``tools/list``;
* refuses ``tools/call`` for tools outside the key's groups, and for any tool that isn't
  registered in ``TOOL_GROUPS`` (deny by default);
* writes every tool call, allowed or not, to the audit log, with the result of allowed calls.

``verify_answer`` then compares an answer with the results this key actually received.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from . import data
from .grounding import check_answer
from .store import Principal, Store

# Tool name -> the group a key needs to call it. ``None`` means any valid key.
# A tool that isn't listed here can't be called by anyone.
TOOL_GROUPS: dict[str, str | None] = {
    "whoami": None,
    "list_products": "catalog",
    "monthly_sales": "sales",
    "search_docs": "docs",
    "verify_answer": "verify",
}

VERIFY_WINDOW_SECONDS = 3_600
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

INSTRUCTIONS = """\
Tools over a fictional coffee-equipment shop's sample data. Cite sources as [source:<source_id>]
using the source_id values the tools return, and call verify_answer on your final answer: it
flags any number or citation that didn't come from a tool result."""


def bearer_token(headers: Mapping[str, str] | None) -> str | None:
    if not headers:
        return None
    value = headers.get("authorization") or headers.get("Authorization") or ""
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


class Guardrails:
    """Server middleware for API keys, tool groups and the audit log."""

    def __init__(self, store: Store, stdio_key: str | None = None) -> None:
        self.store = store
        self.stdio_key = stdio_key

    def principal(self, headers: Mapping[str, str] | None) -> Principal | None:
        """The caller. Over HTTP only the request's header counts; the stdio key is never a fallback."""
        token = bearer_token(headers) if headers is not None else self.stdio_key
        return self.store.verify(token)

    @staticmethod
    def allowed(principal: Principal | None, tool: str) -> bool:
        if principal is None or tool not in TOOL_GROUPS:
            return False
        group = TOOL_GROUPS[tool]
        return group is None or group in principal.groups

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        if ctx.method == "tools/list":
            result = await call_next(ctx)
            return self._filter_tools(result, self.principal(_request_headers(ctx)))
        if ctx.method == "tools/call":
            return await self._guard_call(ctx, call_next)
        return await call_next(ctx)

    def _filter_tools(self, result: Any, principal: Principal | None) -> Any:
        if isinstance(result, dict) and isinstance(result.get("tools"), list):
            return {**result, "tools": [t for t in result["tools"] if self.allowed(principal, _tool_name(t))]}
        if hasattr(result, "tools"):
            return result.model_copy(update={"tools": [t for t in result.tools if self.allowed(principal, t.name)]})
        return result

    async def _guard_call(self, ctx: Any, call_next: Any) -> Any:
        params = ctx.params or {}
        tool = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        principal = self.principal(_request_headers(ctx))

        if principal is None:
            self.store.record(
                principal=None, tool=tool, arguments=arguments, outcome="denied",
                detail="missing, unknown, expired or revoked API key",
            )
            return _error_result("Access denied: send a valid API key.")
        if not self.allowed(principal, tool):
            self.store.record(
                principal=principal, tool=tool, arguments=arguments, outcome="denied",
                detail=f"key groups: {', '.join(sorted(principal.groups)) or 'none'}",
            )
            return _error_result(f"Access denied: this key can't call '{tool}'.")

        start = time.perf_counter()
        try:
            result = await call_next(ctx)
        except Exception as exc:
            self.store.record(
                principal=principal, tool=tool, arguments=arguments, outcome="error",
                detail=f"{type(exc).__name__}: {exc}", duration_ms=_ms(start),
            )
            raise
        payload = result.model_dump(by_alias=True, exclude_none=True) if hasattr(result, "model_dump") else result
        is_error = bool(isinstance(payload, dict) and payload.get("isError"))
        self.store.record(
            principal=principal, tool=tool, arguments=arguments, outcome="error" if is_error else "ok",
            detail=_text(payload) if is_error else None,
            result=None if is_error else _data(payload), duration_ms=_ms(start),
        )
        return result


def _request_headers(ctx: Any) -> Mapping[str, str] | None:
    request = getattr(ctx, "request", None)
    return getattr(request, "headers", None) if request is not None else None


def _tool_name(tool: Any) -> str:
    return tool.get("name", "") if isinstance(tool, dict) else getattr(tool, "name", "")


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def _text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return str(payload)
    parts = [c.get("text", "") for c in payload.get("content", []) if isinstance(c, dict)]
    return " ".join(p for p in parts if p)


def _data(payload: Any) -> Any:
    """What the tool returned: structured content if there is any, otherwise its text."""
    if isinstance(payload, dict):
        structured = payload.get("structuredContent")
        if structured is not None:
            return structured
        text = _text(payload)
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
    return payload


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


def build_server(store: Store, *, stdio_key: str | None = None) -> MCPServer:
    """Create the server. ``stdio_key`` is the API key used when there are no HTTP headers."""
    guard = Guardrails(store, stdio_key)
    server = MCPServer("mcp-guardrails", instructions=INSTRUCTIONS, middleware=[guard])

    def caller(ctx: Context) -> Principal:
        principal = guard.principal(ctx.headers)
        if principal is None:  # The middleware already checked this; this is a second line of defence.
            raise ToolError("Access denied: send a valid API key.")
        return principal

    @server.tool(annotations=READ_ONLY)
    async def whoami(ctx: Context) -> dict[str, Any]:
        """Show which key is calling and which tool groups it may use."""
        principal = caller(ctx)
        tools = sorted(t for t in TOOL_GROUPS if guard.allowed(principal, t))
        return {"key_id": principal.key_id, "name": principal.name, "groups": sorted(principal.groups), "tools": tools}

    @server.tool(annotations=READ_ONLY)
    async def list_products(category: str | None = None) -> dict[str, Any]:
        """List the shop's products, optionally for one category (brewing, grinding or espresso)."""
        return {"source_id": "catalog", "products": data.list_products(category)}

    @server.tool(annotations=READ_ONLY)
    async def monthly_sales(month: str) -> dict[str, Any]:
        """Units and revenue per product for one month, written as YYYY-MM."""
        sales = data.monthly_sales(month)
        if sales is None:
            raise ToolError(f"No sales data for '{month}'. Available months: {', '.join(data.MONTHS)}.")
        return {"source_id": f"sales:{month}", **sales}

    @server.tool(annotations=READ_ONLY)
    async def search_docs(query: str, limit: int = 3) -> dict[str, Any]:
        """Search the shop's policy documents (returns, shipping, warranty)."""
        return {"results": data.search_docs(query, max(1, min(limit, 10)))}

    @server.tool(annotations=READ_ONLY)
    async def verify_answer(answer: str, ctx: Context) -> dict[str, Any]:
        """Check an answer before giving it: every number and [source:...] citation must come from a
        tool result this key received in the last hour. Returns what is supported and what isn't."""
        principal = caller(ctx)
        results = store.recent_results(
            principal.key_id, since=time.time() - VERIFY_WINDOW_SECONDS, exclude_tools={"verify_answer", "whoami"}
        )
        return {"checked_against_results": len(results), **check_answer(answer, results).as_dict()}

    return server
