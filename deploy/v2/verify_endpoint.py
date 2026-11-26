"""Probe HTTPS or a local V2 endpoint using a real MCP client and scoped bearer."""

import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


TOOLS = {
    "list_plugins", "get_plugin_schema", "validate_input", "import_dataset",
    "get_datasets", "run_cost_analysis", "get_analysis_result", "analyze_variance",
    "detect_anomalies", "trace_evidence", "compare_periods", "export_report",
}


def checked_url(base):
    url = urlsplit(base)
    if (not url.hostname or url.username is not None or url.query or url.fragment or url.path
            or (url.scheme != "https" and (url.scheme != "http"
                or url.hostname not in {"127.0.0.1", "::1", "localhost"}))):
        raise ValueError("use the HTTPS endpoint, or HTTP on a loopback address")
    return base


async def verify(base, bearer_file, *, compact=False):
    base = checked_url(base)
    token = bearer_file.read_text(encoding="ascii").strip()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False) as client:
        health = await client.get(base + "/api/health")
        health.raise_for_status()
        if health.json() != {"ok": True, "version": "2.0.0"}:
            raise RuntimeError("V2 health endpoint returned an unexpected result")
        denied = await client.post(base + "/mcp", headers={
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        if denied.status_code != 401:
            raise RuntimeError("anonymous MCP tools/list was not denied")
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
                                 timeout=20, follow_redirects=False, trust_env=False) as client:
        async with streamable_http_client(base + "/mcp", http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                init = await session.initialize()
                tool_list = await session.list_tools()
                schemas = {tool.name: tool.inputSchema for tool in tool_list.tools}
                if set(schemas) != TOOLS or not all(s.get("type") == "object" for s in schemas.values()):
                    raise RuntimeError("unexpected tool list or input schemas")
                plugins = await session.call_tool("list_plugins")
                if plugins.isError:
                    raise RuntimeError("list_plugins failed")
                plugin_result = plugins.structuredContent
                if compact:
                    if plugin_result is not None or len(plugins.content) != 1 or plugins.content[0].type != "text":
                        raise RuntimeError("list_plugins did not return a compact text payload")
                    plugin_result = json.loads(plugins.content[0].text)
                if not isinstance(plugin_result, dict) or not isinstance(plugin_result.get("items"), list):
                    raise RuntimeError("list_plugins did not return a plugin list")
                invalid = await session.call_tool("get_plugin_schema", {})
                if not invalid.isError:
                    raise RuntimeError("schema allowed a missing required plugin ID")
    return {"health": 200, "anonymous_mcp": 401, "mcp_version": init.protocolVersion,
            "tools": sorted(schemas), "invalid_input_is_error": invalid.isError,
            "enabled_plugins": len(plugin_result["items"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    parser.add_argument("--bearer-file", required=True, type=Path)
    parser.add_argument("--compact", action="store_true", help="expect MCP text JSON instead of structured content")
    args = parser.parse_args()
    result = asyncio.run(verify(args.base_url.rstrip("/"), args.bearer_file, compact=args.compact))
    print(json.dumps(result, indent=2))
