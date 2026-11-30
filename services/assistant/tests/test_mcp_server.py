"""The MCP server, tested through a real MCP client connected in-process.

Client(server) speaks the actual protocol (list tools, call tool), with no
subprocess, no Docker and no network. The API is FakeApi, search is FakeMatcher.
"""

import json

import anyio
from mcp import Client

from app.mcp_server import build_server
from app.tools import make_tools
from tests.fake_api import FakeApi, product
from tests.fake_matcher import FakeMatcher, clear

LOW_STOCK = {"items": [product("RICE-5", "Rice 5kg", 2, 5)], "total": 1, "limit": 50, "offset": 0}


def server_for(api: FakeApi, matcher: FakeMatcher | None = None):
    return build_server(make_tools(api.client(), matcher or FakeMatcher()))


def list_tools(server):
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    return anyio.run(go)


def call_tool(server, name: str, args: dict):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args)

    return anyio.run(go)


def test_only_read_tools_are_exposed():
    tools = make_tools(FakeApi().client(), FakeMatcher())

    names = {t.name for t in list_tools(build_server(tools))}

    assert names == {t.name for t in tools.read}
    assert names.isdisjoint(tools.write_names)  # resolve_review_item never reaches MCP


def test_every_tool_is_marked_read_only():
    for t in list_tools(server_for(FakeApi())):
        assert t.annotations.read_only_hint is True
        assert t.annotations.destructive_hint is False


def test_schemas_and_descriptions_come_from_the_langchain_tools():
    tools = {t.name: t for t in list_tools(server_for(FakeApi()))}

    assert tools["get_product"].input_schema["required"] == ["sku"]
    assert tools["get_invoice"].input_schema["properties"]["invoice_id"]["type"] == "integer"
    assert tools["list_low_stock"].input_schema.get("required", []) == []
    assert "low-stock threshold" in tools["list_low_stock"].description


def test_list_low_stock_returns_the_same_compact_json_as_the_agent_tool():
    api = FakeApi({("GET", "/products"): (200, LOW_STOCK)})

    result = call_tool(server_for(api), "list_low_stock", {})

    assert result.is_error is False
    assert json.loads(result.content[0].text) == {
        "items": [{"sku": "RICE-5", "name": "Rice 5kg", "qty": 2, "threshold": 5}],
        "total": 1,
        "shown": 1,
    }
    assert api.methods() == ["GET"]


def test_search_products_goes_through_the_matcher():
    matcher = FakeMatcher(clear("RICE-5", "Rice 5kg"))

    result = call_tool(server_for(FakeApi(), matcher), "search_products", {"text": "rice"})

    assert json.loads(result.content[0].text)["clear_match"] == "RICE-5"
    assert matcher.calls == ["rice"]


def test_an_api_error_is_an_mcp_error_result_with_the_same_json():
    api = FakeApi({("GET", "/products/NOPE-1"): (404, {"detail": "Product not found"})})

    result = call_tool(server_for(api), "get_product", {"sku": "NOPE-1"})

    assert result.is_error is True
    text = result.content[0].text
    assert '"error": "not_found"' in text
    assert "Product not found" in text


def test_a_bad_sku_is_refused_before_any_request():
    api = FakeApi()

    result = call_tool(server_for(api), "get_product", {"sku": "../invoices"})

    assert result.is_error is True
    assert api.requests == []


def test_a_write_tool_cannot_be_called_even_by_name():
    api = FakeApi()
    args = {"invoice_id": 1, "line_no": 1, "sku": "RICE-5"}

    result = call_tool(server_for(api), "resolve_review_item", args)

    assert result.is_error is True
    assert api.requests == []  # nothing reached the API


def test_wrong_argument_types_are_rejected_by_the_schema():
    api = FakeApi()

    result = call_tool(server_for(api), "get_invoice", {"invoice_id": "twelve"})

    assert result.is_error is True
    assert api.requests == []
