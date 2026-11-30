"""Check the MCP server end to end, the way Claude Desktop uses it (Phase D).

Run INSIDE the assistant container, so the real API, database and Gemini key are used:
    docker compose exec assistant python -m app.mcp_smoke

It starts app.mcp_server as a subprocess, talks to it over stdin/stdout, lists
the tools and calls list_low_stock. Exit code 0 = the server works.
"""

import os
import sys

import anyio
from mcp import Client, StdioServerParameters

from app.mcp_server import SERVER_NAME

WRITE_TOOLS = {"resolve_review_item"}


async def check() -> int:
    server = StdioServerParameters(
        command=sys.executable,  # the same Python (and venv) this script runs in
        args=["-m", "app.mcp_server"],
        # The SDK passes only a few "safe" variables (PATH, HOME, ...) to the server.
        # Ours needs the container's settings (API key, DB password, Gemini key).
        env=dict(os.environ),
    )
    async with Client(server) as client:
        print(f"connected to: {client.server_info.name if client.server_info else SERVER_NAME}")

        names = sorted(t.name for t in (await client.list_tools()).tools)
        print(f"tools: {', '.join(names)}")
        if exposed := WRITE_TOOLS & set(names):
            print(f"FAIL: write tools exposed: {exposed}")
            return 1

        result = await client.call_tool("list_low_stock", {})
        print(f"list_low_stock -> {result.content[0].text[:300]}")
        if result.is_error:
            print("FAIL: list_low_stock returned an error")
            return 1

    print("OK")
    return 0


def main() -> None:
    sys.exit(anyio.run(check))


if __name__ == "__main__":
    main()
