"""Run synthetic acceptance through the official MCP client over real loopback HTTP."""
import argparse
import asyncio
from decimal import Decimal
from hashlib import sha256
import json
import logging
from pathlib import Path
import secrets
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "server"))

from cost_workbench_v2.registry import PluginRegistry, read_manifest
from v2_mcp import build_app


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_cases():
    fixtures = SOURCE / "fixtures"
    for plugin_id, leaf in (
        ("restaurant", "industry_triad/restaurant"),
        ("pharma", "industry_triad/pharma"),
        ("medical-devices", "industry_triad/medical_devices"),
        ("logistics", "logistics_integrated"),
    ):
        fixture = fixtures / leaf
        expected = json.loads((fixture / "expected.json").read_text(encoding="utf-8"))
        yield plugin_id, {path.stem: path.read_bytes().decode("utf-8") for path in fixture.glob("*.csv")}, None, expected["total_cost"]
    venue = SOURCE / "plugin-examples" / "venue-operations"
    oracle = json.loads((venue / "oracle.json").read_text(encoding="utf-8"))
    yield "venue-operations", {"ledger": (venue / "ledger.csv").read_bytes().decode("utf-8")}, None, oracle["total"]
    custom = "服务,产出,金额,费用项目,币种,凭证\n家庭维护,5,81.29,维修人工,CNY,DEMO-01\n"
    schema = {"currency": "CNY", "row_identity": ["凭证"], "columns": {
        "object_id": "服务", "quantity": "产出", "amount": "金额",
        "cost_element": "费用项目", "currency": "币种",
    }}
    yield "generic-csv", {"ledger": custom}, schema, "81.29"


async def run(base, bearer, directory):
    headers = {"Authorization": "Bearer " + bearer}
    calls = []
    summaries = []
    async with httpx.AsyncClient(headers=headers, timeout=45, trust_env=False) as transport:
        async with streamable_http_client(base + "/mcp", http_client=transport) as streams:
            async with ClientSession(*streams[:2]) as session:
                init = (await session.initialize()).model_dump(mode="json", by_alias=True)
                listed = (await session.list_tools()).model_dump(mode="json", by_alias=True)
                dump(directory / "initialize.json", init)
                dump(directory / "tool-schemas.json", listed)
                assert len(listed["tools"]) == 12

                async def tool(name, args=None, case=None):
                    response = await session.call_tool(name, args)
                    if response.isError:
                        raise AssertionError(f"{case or 'common'} {name} failed: {response.content}")
                    result = response.structuredContent
                    assert isinstance(result, dict), name
                    digest = sha256(json.dumps(result, sort_keys=True).encode("utf-8")).hexdigest()
                    calls.append({"case": case, "tool": name, "ok": True, "structured_sha256": digest})
                    return result

                available = await tool("list_plugins")
                enabled = {item["id"] for item in available["items"]}
                for plugin_id, files, schema, expected in test_cases():
                    assert plugin_id in enabled
                    case_dir = directory / plugin_id
                    case_dir.mkdir()
                    manifest = await tool("get_plugin_schema", {"plugin_id": plugin_id}, plugin_id)
                    args = {"plugin_id": plugin_id, "period": "2026-11", "scenario": "actual", "files": files}
                    if schema is not None:
                        args["schema"] = schema
                        dump(case_dir / "user-mapping.json", schema)
                        for name, text in files.items():
                            (case_dir / f"{name}.csv").write_bytes(text.encode("utf-8"))
                    validation = await tool("validate_input", args, plugin_id)
                    assert validation["valid"] and validation["ledger_reconciled"]
                    dataset = await tool("import_dataset", {**args, "idempotency_key": "live-" + plugin_id}, plugin_id)
                    calculated = await tool("run_cost_analysis", {"dataset_id": dataset["dataset_id"]}, plugin_id)
                    identity = {"analysis_id": calculated["analysis_id"], "revision": calculated["revision"]}
                    fetched = await tool("get_analysis_result", {**identity, "include_details": True}, plugin_id)
                    assert calculated["ledger_reconciled"]
                    assert calculated["platform_contract"]["allocations_reconciled"]
                    assert fetched["revision"] == identity["revision"]
                    actual = calculated["totals"]["total_cost"]
                    assert Decimal(actual) == Decimal(expected), (plugin_id, expected, actual)
                    variance = await tool("analyze_variance", identity, plugin_id)
                    anomalies = await tool("detect_anomalies", identity, plugin_id)
                    trace = await tool("trace_evidence", identity, plugin_id)
                    assert calculated["evidence_count"] > 0
                    assert fetched["evidence"][0]["evidence_id"]
                    one = await tool("trace_evidence", {
                        **identity, "evidence_id": fetched["evidence"][0]["evidence_id"]
                    }, plugin_id)
                    dump(case_dir / "support.json", {"manifest": manifest["id"], "validation": validation,
                                                    "variance": variance, "anomalies": anomalies,
                                                    "trace": trace, "one_evidence": one})
                    formats = ("json", "xlsx", "docx", "pdf") if plugin_id == "venue-operations" else ("json",)
                    artifacts = {}
                    for fmt in formats:
                        artifact = await tool("export_report", {**identity, "format": fmt}, plugin_id)
                        result = await transport.get(base + artifact["download_path"])
                        result.raise_for_status()
                        assert sha256(result.content).hexdigest() == artifact["sha256"]
                        (case_dir / f"report.{fmt}").write_bytes(result.content)
                        artifacts[fmt] = {"sha256": artifact["sha256"], "bytes": len(result.content)}
                    summaries.append({"plugin_id": plugin_id, "plugin_version": manifest["version"],
                                      **identity, "expected_cny": expected, "actual_cny": actual,
                                      "allocations": calculated["allocation_count"],
                                      "ledger_reconciled": calculated["ledger_reconciled"],
                                      "allocations_reconciled": calculated["platform_contract"]["allocations_reconciled"],
                                      "evidence": calculated["evidence_count"], "artifacts": artifacts})
    dump(directory / "calls.json", calls)
    dump(directory / "summary.json", {"python": sys.version, "transport": "MCP SDK, loopback HTTP",
                                      "calls": len(calls), "cases": summaries})
    print(json.dumps({"successful_calls": len(calls), "cases": len(summaries)}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=False)
    logging.getLogger("v2_mcp").setLevel(logging.INFO)
    with TemporaryDirectory() as temp, socket.socket() as listener:
        root = Path(temp)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        registry = PluginRegistry(root / "plugins")
        venue = SOURCE / "plugin-examples" / "venue-operations" / "manifest.json"
        registry.install(read_manifest(venue))
        registry.enable("venue-operations", "1.0.0")
        bearer = secrets.token_urlsafe(32)
        tokens = root / "tokens.json"
        dump(tokens, {sha256(bearer.encode()).hexdigest(): {
            "tenant": "local-synthetic", "scopes": ["read", "write", "export"]
        }})
        app = build_app(data_root=root / "data", plugin_root=registry.root, token_file=tokens,
                        hosts=[f"127.0.0.1:{port}"], rate_limit=180)
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            stop = monotonic() + 12
            while not server.started and worker.is_alive() and monotonic() < stop:
                sleep(.05)
            if not server.started:
                raise RuntimeError("loopback service failed to start")
            asyncio.run(run(base, bearer, args.evidence))
            dump(args.evidence / "plugin-registration.json", registry.history())
        finally:
            server.should_exit = True
            worker.join(12)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
