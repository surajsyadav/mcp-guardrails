"""End-to-end tests through a real MCP client: in-process (stdio-style key) and over HTTP."""

import json
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from mcp_guardrails import Store, build_server

pytestmark = pytest.mark.anyio


def text_of(result: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def data_of(result: Any) -> dict[str, Any]:
    return result.structured_content or json.loads(text_of(result))


async def tool_names(client: Client) -> set[str]:
    return {t.name for t in (await client.list_tools()).tools}


async def test_tools_list_shows_only_the_keys_tools() -> None:
    store = Store()
    _, key = store.create_key("analyst", ["sales", "verify"])
    async with Client(build_server(store, stdio_key=key)) as client:
        assert await tool_names(client) == {"whoami", "monthly_sales", "verify_answer"}
        me = data_of(await client.call_tool("whoami", {}))
    assert me["name"] == "analyst"
    assert me["groups"] == ["sales", "verify"]


async def test_no_key_sees_no_tools_and_every_call_is_denied() -> None:
    store = Store()
    async with Client(build_server(store)) as client:
        assert await tool_names(client) == set()
        result = await client.call_tool("monthly_sales", {"month": "2026-03"})
    assert result.is_error
    assert "Access denied" in text_of(result)
    [row] = store.audit_tail()
    assert row["outcome"] == "denied" and row["key_id"] is None and row["tool"] == "monthly_sales"


async def test_call_outside_the_keys_groups_is_denied_and_audited() -> None:
    store = Store()
    _, key = store.create_key("docs-only", ["docs"])
    async with Client(build_server(store, stdio_key=key)) as client:
        denied = await client.call_tool("monthly_sales", {"month": "2026-03"})
        allowed = await client.call_tool("search_docs", {"query": "warranty for grinders"})
    assert denied.is_error and "can't call 'monthly_sales'" in text_of(denied)
    assert not allowed.is_error
    assert data_of(allowed)["results"][0]["source_id"] == "doc:warranty"
    outcomes = [(row["tool"], row["outcome"], row["key_name"]) for row in store.audit_tail()]
    assert outcomes == [("search_docs", "ok", "docs-only"), ("monthly_sales", "denied", "docs-only")]


async def test_revoked_key_is_denied() -> None:
    store = Store()
    key_id, key = store.create_key("leaver", ["sales"])
    store.revoke(key_id)
    async with Client(build_server(store, stdio_key=key)) as client:
        assert await tool_names(client) == set()
        result = await client.call_tool("whoami", {})
    assert result.is_error


async def test_a_tool_missing_from_tool_groups_is_denied_by_default() -> None:
    store = Store()
    _, key = store.create_key("admin", ["catalog", "sales", "docs", "verify"])
    server = build_server(store, stdio_key=key)

    @server.tool()
    async def debug_dump() -> dict[str, Any]:
        """A tool someone added without registering a group."""
        return {"secret": 1}

    async with Client(server) as client:
        assert "debug_dump" not in await tool_names(client)
        result = await client.call_tool("debug_dump", {})
    assert result.is_error


async def test_tool_errors_are_audited() -> None:
    store = Store()
    _, key = store.create_key("analyst", ["sales"])
    async with Client(build_server(store, stdio_key=key)) as client:
        result = await client.call_tool("monthly_sales", {"month": "2030-01"})
    assert result.is_error and "Available months" in text_of(result)
    [row] = store.audit_tail()
    assert row["outcome"] == "error"


async def test_verify_answer_flags_made_up_numbers_and_citations() -> None:
    store = Store()
    _, key = store.create_key("analyst", ["sales", "verify"])
    async with Client(build_server(store, stdio_key=key)) as client:
        sales = data_of(await client.call_tool("monthly_sales", {"month": "2026-03"}))
        total = sales["total_revenue"]

        good = data_of(await client.call_tool(
            "verify_answer", {"answer": f"March revenue was ${total:,.2f} [source:sales:2026-03]."}
        ))
        bad = data_of(await client.call_tool(
            "verify_answer", {"answer": "March revenue was $99,999 [source:sales:2026-09]."}
        ))

    assert good["ok"] and good["checked_against_results"] == 1
    assert not bad["ok"]
    assert bad["unsupported"] == ["99,999"]
    assert bad["unknown_citations"] == ["sales:2026-09"]


async def test_verify_answer_only_trusts_the_callers_own_results() -> None:
    store = Store()
    _, key_a = store.create_key("a", ["sales", "verify"])
    _, key_b = store.create_key("b", ["sales", "verify"])
    async with Client(build_server(store, stdio_key=key_a)) as client_a:
        total = data_of(await client_a.call_tool("monthly_sales", {"month": "2026-03"}))["total_revenue"]
    async with Client(build_server(store, stdio_key=key_b)) as client_b:
        report = data_of(await client_b.call_tool("verify_answer", {"answer": f"Revenue was ${total:,.2f}."}))
    assert not report["ok"] and report["checked_against_results"] == 0


@pytest.fixture
def http_server() -> Iterator[tuple[str, Store, str]]:
    store = Store()
    _, key = store.create_key("http-client", ["catalog"])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # The stdio key is set on purpose: over HTTP it must never be used as a fallback.
    app = build_server(store, stdio_key=key).streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", store, key
    server.should_exit = True
    thread.join(5)


async def test_http_needs_a_bearer_key(http_server: tuple[str, Store, str]) -> None:
    url, store, key = http_server

    async with Client(url) as anonymous:
        assert await tool_names(anonymous) == set()
        assert (await anonymous.call_tool("list_products", {})).is_error

    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            assert await tool_names(client) == {"whoami", "list_products"}
            products = data_of(await client.call_tool("list_products", {"category": "espresso"}))
    assert {p["id"] for p in products["products"]} == {"P3", "P4"}
    assert [row["outcome"] for row in store.audit_tail()] == ["ok", "denied"]
