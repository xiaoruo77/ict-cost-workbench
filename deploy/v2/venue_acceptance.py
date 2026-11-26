"""Check a running V2 server against the published synthetic venue oracle."""

import argparse
import asyncio
from decimal import Decimal
import hashlib
import json
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from verify_endpoint import checked_url


async def call(session, name, arguments):
    response = await session.call_tool(name, arguments)
    if response.isError or not isinstance(response.structuredContent, dict):
        details = [item.text for item in response.content if getattr(item, "type", None) == "text"]
        raise RuntimeError(f"tool {name} returned an error: {' '.join(details)[:300]}")
    return response.structuredContent


def expect(actual, expected, description):
    if actual != expected:
        raise RuntimeError(f"{description}: expected {expected}, received {actual}")


async def check_download(client, base, artifact):
    path = artifact["download_path"]
    if path != "/api/v2/artifacts/" + artifact["artifact_id"] or "/" in artifact["artifact_id"]:
        raise RuntimeError("invalid artifact path")
    response = await client.get(base + path)
    response.raise_for_status()
    expect(len(response.content), artifact["bytes"], "download length")
    expect(hashlib.sha256(response.content).hexdigest(), artifact["sha256"], "download digest")
    return response.content


async def run_case(session, client, base, fixture, formats):
    oracle = json.loads((fixture / "oracle.json").read_text(encoding="utf-8"))
    plugin = json.loads((fixture / "manifest.json").read_text(encoding="utf-8"))
    schema = await call(session, "get_plugin_schema", {"plugin_id": plugin["id"]})
    expect(schema["version"], plugin["version"], "enabled plugin version")
    arguments = {"plugin_id": plugin["id"], "period": oracle["period"], "scenario": oracle["scenario"],
                 "files": {"ledger": (fixture / "ledger.csv").read_bytes().decode("utf-8")}}
    validation = await call(session, "validate_input", arguments)
    expect(validation["valid"], True, "validated input")
    expect(validation["ledger_reconciled"], True, "validated ledger")
    expect(validation["allocations_reconciled"], True, "validated allocation")
    arguments["idempotency_key"] = "sample-venue-operations-v2"
    dataset = await call(session, "import_dataset", arguments)
    repeated = await call(session, "import_dataset", arguments)
    expect(repeated["dataset_id"], dataset["dataset_id"], "repeat import identity")
    snapshot = await call(session, "run_cost_analysis", {"dataset_id": dataset["dataset_id"]})
    keys = {key: snapshot[key] for key in ("analysis_id", "revision")}
    expect(Decimal(snapshot["totals"]["total_cost"]), Decimal(oracle["total"]), "cost oracle total")
    expect(snapshot["currency"], oracle["currency"], "currency")
    expect(snapshot["ledger_reconciled"], True, "ledger balance")
    expect(snapshot["platform_contract"]["allocations_reconciled"], True, "allocation balance")
    details = await call(session, "get_analysis_result", {**keys, "include_details": True})
    result = details["result"]
    for field, expected in (("total_fixed_cost", "total_fixed"), ("total_variable_cost", "total_variable"),
                            ("unallocated_cost", "unallocated")):
        expect(Decimal(result["totals"][field]), Decimal(oracle[expected]), field)
    for kind in ("direct", "indirect"):
        expect(Decimal(result["platform_contract"]["cost_classification"][kind + "_cost"]),
               Decimal(oracle[kind]), kind + " cost")
    expect({row["stage"] for row in result["allocations"]}, {1, 2}, "allocation stages")
    objects = {row["object_id"]: row for row in result["objects"]}
    for object_id, expected in oracle["objects"].items():
        expect(Decimal(objects[object_id]["total_cost"]), Decimal(expected["total"]), object_id + " total")
        if "unit" in expected:
            expect(Decimal(objects[object_id]["unit_cost"]), Decimal(expected["unit"]), object_id + " unit cost")
    variance = await call(session, "analyze_variance", keys)
    expect(variance["status"], "available", "variance status")
    object_costs = oracle["objects"]
    expected_objects = {object_id for object_id, expected in object_costs.items() if "budget_variance" in expected}
    expect({row["object_id"] for row in variance["comparisons"]}, expected_objects, "budget coverage")
    expect({row["object_id"] for row in variance["standard_variances"]}, expected_objects, "standard coverage")
    for row in variance["comparisons"]:
        expect(Decimal(row["variance"]), Decimal(object_costs[row["object_id"]]["budget_variance"]),
               row["object_id"] + " budget variance")
    for row in variance["standard_variances"]:
        expect(Decimal(row["total_variance"]), Decimal(object_costs[row["object_id"]]["standard_variance"]),
               row["object_id"] + " standard variance")
    anomalies = await call(session, "detect_anomalies", keys)
    for code, object_ids in oracle["anomalies"].items():
        actual = sorted({row["object_id"] for row in anomalies["issues"] if row.get("code") == code})
        expect(actual, object_ids, "anomaly " + code)
    evidence = await call(session, "trace_evidence", keys)
    if not evidence["evidence"]:
        raise RuntimeError("review has no original evidence")
    first = evidence["evidence"][0]
    source = await call(session, "trace_evidence", {**keys, "evidence_id": first["evidence_id"]})
    if not source.get("current_source_matches"):
        raise RuntimeError("verified source no longer matches its imported original")
    artifacts = {}
    for fmt in formats:
        artifact = await call(session, "export_report", {**keys, "format": fmt})
        content = await check_download(client, base, artifact)
        if fmt == "json":
            report = json.loads(content)
            expect(report["analysis_id"], keys["analysis_id"], "JSON report identity")
            expect(report["revision"], keys["revision"], "JSON report revision")
        elif fmt == "pdf" and not content.startswith(b"%PDF-"):
            raise RuntimeError("invalid PDF signature")
        elif fmt in {"xlsx", "docx"} and not content.startswith(b"PK"):
            raise RuntimeError("invalid Office file signature")
        artifacts[fmt] = artifact
    return {**keys, "dataset_id": dataset["dataset_id"], "plugin_version": schema["version"],
            "total": snapshot["totals"]["total_cost"], "currency": snapshot["currency"],
            "ledger_reconciled": True, "allocations_reconciled": True, "variance_status": variance["status"],
            "issue_codes": sorted({row["code"] for row in anomalies["issues"]}),
            "evidence_count": len(evidence["evidence"]), "artifacts": artifacts}


async def verify_restore(session, client, base, receipt):
    keys = {key: receipt[key] for key in ("analysis_id", "revision")}
    snapshot = await call(session, "get_analysis_result", keys)
    expect(snapshot["revision"], keys["revision"], "persisted revision")
    expect(snapshot["totals"]["total_cost"], receipt["total"], "persisted total")
    evidence = await call(session, "trace_evidence", keys)
    expect(len(evidence["evidence"]), receipt["evidence_count"], "persisted evidence count")
    for artifact in receipt["artifacts"].values():
        await check_download(client, base, artifact)
    return {**keys, "persisted": True, "documents_verified": sorted(receipt["artifacts"])}


async def acceptance(args):
    base = checked_url(args.base_url.rstrip("/"))
    bearer = args.bearer_file.read_text(encoding="ascii").strip()
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + bearer},
                                 timeout=35, follow_redirects=False, trust_env=False) as client:
        async with streamable_http_client(base + "/mcp", http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                if args.receipt_in:
                    receipt = json.loads(args.receipt_in.read_text(encoding="utf-8"))
                    return await verify_restore(session, client, base, receipt)
                return await run_case(session, client, base, args.fixture, args.formats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url")
    parser.add_argument("--bearer-file", required=True, type=Path)
    parser.add_argument("--fixture", type=Path, default=Path(__file__).resolve().parents[2] /
                        "plugin-examples" / "venue-operations")
    parser.add_argument("--receipt-in", type=Path)
    parser.add_argument("--receipt-out", type=Path)
    parser.add_argument("--formats", choices=("json", "xlsx", "docx", "pdf"), nargs="+",
                        default=["json", "xlsx", "docx", "pdf"])
    parsed = parser.parse_args()
    result = json.dumps(asyncio.run(acceptance(parsed)), ensure_ascii=False, indent=2)
    if parsed.receipt_out:
        with parsed.receipt_out.open("x", encoding="utf-8") as stream:
            stream.write(result + "\n")
    print(result)
