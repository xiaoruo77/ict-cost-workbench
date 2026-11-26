from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from time import sleep
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from cost_workbench_v2.analysis import AnalysisService
from v2_mcp import build_app

SOURCE = Path(__file__).resolve().parents[1]


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("COST_V2_MCP_COMPACT", None)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.keys = {}
        records = {}
        for tenant, scopes in {
            "main": ["read", "write", "export"],
            "other": ["read", "write", "export"], "readonly": ["read"]
        }.items():
            bearer = secrets.token_urlsafe(32)
            self.keys[tenant] = bearer
            records[sha256(bearer.encode()).hexdigest()] = {"tenant": tenant, "scopes": scopes}
        self.token_file = self.root / "tokens.json"
        self.token_file.write_text(json.dumps(records), encoding="utf-8")

    def client(self, **kwargs):
        return self.enterContext(TestClient(
            build_app(data_root=self.root / "data", plugin_root=self.root / "plugins",
                      token_file=self.token_file, hosts=["127.0.0.1"], **kwargs),
            base_url="http://127.0.0.1",
        ))

    def headers(self, tenant):
        result = {"Accept": "application/json, text/event-stream"}
        if tenant:
            result["Authorization"] = "Bearer " + self.keys[tenant]
        return result

    def rpc(self, client, method, params=None, tenant="main", **kwargs):
        message = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        headers = self.headers(tenant)
        headers.update(kwargs)
        return client.post("/mcp", json=message, headers=headers)

    def tool(self, client, name, arguments=None, tenant="main"):
        response = self.rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, tenant)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers.get("x-request-id"))
        return response.json()["result"]

    def good(self, client, name, arguments=None, tenant="main"):
        result = self.tool(client, name, arguments, tenant)
        self.assertFalse(result.get("isError", False), result)
        return result["structuredContent"]

    def inputs(self):
        fixture = SOURCE / "fixtures" / "industry_triad" / "restaurant"
        return {"plugin_id": "restaurant", "period": "2026-11", "scenario": "actual",
                "files": {path.stem: path.read_bytes().decode("utf-8")
                          for path in fixture.glob("*.csv")}}

    def test_full_protocol_with_calculation_export_and_tenant_isolation(self):
        client = self.client()
        self.assertEqual(self.rpc(client, "tools/list", tenant=None).status_code, 401)
        self.assertEqual(client.get("/api/health").json()["version"], "2.0.0")
        init = self.rpc(client, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                              "clientInfo": {"name": "acceptance", "version": "1"}})
        self.assertEqual(init.status_code, 200, init.text)
        self.assertIn("tools", init.json()["result"]["capabilities"])
        for _ in range(2):
            tools = {t["name"]: t for t in self.rpc(client, "tools/list").json()["result"]["tools"]}
            self.assertEqual(len(tools), 12)
            self.assertIn("plugin_id", tools["import_dataset"]["inputSchema"]["required"])
            self.assertIn("outputSchema", tools["run_cost_analysis"])
        plugins = {p["id"]: p for p in self.good(client, "list_plugins")["items"]}
        self.assertIn("mapping", plugins["restaurant"])
        self.assertTrue(self.good(client, "validate_input", self.inputs())["ledger_reconciled"])
        denied = self.tool(client, "import_dataset", self.inputs(), "readonly")
        self.assertTrue(denied["isError"])
        self.assertIn("forbidden", str(denied))
        invalid = {**self.inputs(), "period": "2026-38"}
        self.assertTrue(self.tool(client, "validate_input", invalid)["isError"])
        dataset = self.good(client, "import_dataset", {**self.inputs(), "idempotency_key": "restaurant-demo"})
        repeated = self.good(client, "import_dataset", {**self.inputs(), "idempotency_key": "restaurant-demo"})
        self.assertEqual(dataset["dataset_id"], repeated["dataset_id"])
        run = self.good(client, "run_cost_analysis", {"dataset_id": dataset["dataset_id"]})
        from decimal import Decimal
        self.assertEqual(Decimal(run["totals"]["total_cost"]), Decimal("760.50"))
        arguments = {"analysis_id": run["analysis_id"], "revision": run["revision"]}
        self.assertTrue(self.good(client, "get_analysis_result", arguments)["ledger_reconciled"])
        self.assertTrue(self.good(client, "analyze_variance", arguments))
        self.assertTrue(self.good(client, "detect_anomalies", arguments))
        self.assertTrue(self.good(client, "trace_evidence", arguments))
        artifact = self.good(client, "export_report", {**arguments, "format": "json"})
        download = client.get(artifact["download_path"], headers=self.headers("main"))
        self.assertEqual(download.status_code, 200)
        self.assertEqual(sha256(download.content).hexdigest(), artifact["sha256"])
        self.assertEqual(client.get(artifact["download_path"], headers=self.headers("other")).status_code, 404)
        self.assertEqual(client.get(artifact["download_path"], headers=self.headers("readonly")).status_code, 403)
        self.assertTrue(self.tool(client, "get_analysis_result", arguments, "other")["isError"])
        self.assertEqual(self.good(client, "get_datasets", tenant="other")["datasets"], [])

    def test_compact_profile_uses_text_and_retains_explicit_schema(self):
        with patch.dict(os.environ, {"COST_V2_MCP_COMPACT": "1"}):
            client = self.client()
            structured_client = self.client(compact=False)
        self.assertEqual(self.rpc(client, "tools/list", tenant=None).status_code, 401)
        init = self.rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                              "clientInfo": {"name": "compact-acceptance", "version": "1"}})
        self.assertEqual(init.status_code, 200, init.text)
        self.assertEqual(init.json()["result"]["protocolVersion"], "2025-06-18")
        tools = self.rpc(client, "tools/list").json()["result"]["tools"]
        self.assertEqual(len(tools), 12)
        self.assertTrue(all("inputSchema" in tool and "outputSchema" not in tool for tool in tools))

        def compact_result(name, arguments=None):
            result = self.tool(client, name, arguments)
            self.assertFalse(result.get("isError"))
            self.assertNotIn("structuredContent", result)
            self.assertEqual([item["type"] for item in result["content"]], ["text"])
            return json.loads(result["content"][0]["text"])

        plugins = compact_result("list_plugins")["items"]
        full = {item["id"]: item for item in self.good(structured_client, "list_plugins")["items"]}
        fields = {"id", "version", "name", "description", "domains", "schema_version", "engine_api"}
        self.assertEqual({item["id"] for item in plugins}, set(full))
        for item in plugins:
            self.assertEqual(item, {field: full[item["id"]][field] for field in fields})

        schema = compact_result("get_plugin_schema", {"plugin_id": "restaurant"})
        self.assertEqual(schema, full["restaurant"])
        self.assertTrue(compact_result("validate_input", self.inputs())["ledger_reconciled"])
        self.assertTrue(self.tool(client, "import_dataset", self.inputs(), "readonly")["isError"])

    def test_timeout_origin_validation_and_rate_limit(self):
        class Slow(AnalysisService):
            def list_plugins(self):
                sleep(0.2)
                return []

        client = self.client(timeout=0.02, rate_limit=3, service_class=Slow)
        wrong_origin = self.rpc(client, "tools/list", Origin="https://unapproved.invalid")
        self.assertIn(wrong_origin.status_code, (400, 403))
        denied = self.tool(client, "list_plugins")
        self.assertTrue(denied["isError"])
        self.assertIn("timeout", str(denied))
        self.assertEqual(self.rpc(client, "tools/list").status_code, 200)
        self.assertEqual(self.rpc(client, "tools/list").status_code, 429)
