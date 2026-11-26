"""Authenticated Web entry points over the same cost service used by MCP."""
import base64
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from server import v2_web  # noqa: E402
from server.app import app  # noqa: E402
from cost_workbench_v2.registry import PluginRegistry  # noqa: E402


VENUE = SOURCE / "plugin-examples" / "venue-operations"
BASE = v2_web.API_PREFIX


class PluginWebTests(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.TemporaryDirectory(prefix="ict_v2_web_")
        self.addCleanup(self.data.cleanup)
        self.addCleanup(v2_web._registry.cache_clear)
        root = Path(self.data.name)
        env = patch.dict(os.environ, {"LLM_WIKI_DATA": str(root), "COST_V2_PLUGIN_ROOT": str(root / "registry")})
        env.start()
        self.addCleanup(env.stop)
        rate = patch.object(v2_web, "_rate", {})
        rate.start()
        self.addCleanup(rate.stop)

        self.manifest = json.loads((VENUE / "manifest.json").read_text(encoding="utf-8"))
        self.oracle = json.loads((VENUE / "oracle.json").read_text(encoding="utf-8"))
        raw = (VENUE / "ledger.csv").read_bytes()
        self.original_csv = raw
        self.raw_digest = hashlib.sha256(raw).hexdigest()
        self.payload = {"plugin_id": self.manifest["id"], "period": self.oracle["period"],
                        "scenario": self.oracle["scenario"],
                        "files_base64": {"ledger": base64.b64encode(raw).decode("ascii")},
                        "label": "合成场馆成本", "idempotency_key": "plugin-web-import"}
        registry = PluginRegistry(root / "registry")
        registry.install(self.manifest)
        registry.enable(self.manifest["id"], self.manifest["version"])
        self.owner = self.make_client("v2_web_owner")
        self.other = self.make_client("v2_web_other")
        self.anon = self.make_client()

    def make_client(self, account=None):
        client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(client.close)
        if account:
            credentials = {"username": account, "password": "Local Synthetic Passphrase"}
            self.expect(client.post("/api/auth/register", json=credentials))
            client.cookies.clear()
            self.expect(client.post("/api/auth/login", json=credentials))
            client.headers["X-CSRF-Token"] = client.cookies["lw_csrf"]
        return client

    def expect(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text[:800])
        return response.json()

    def test_cookie_authenticated_external_plugin_flow_from_original_bytes_to_reports(self):
        plugins = self.expect(self.owner.get(BASE + "/plugins"))["plugins"]
        self.assertIn(self.manifest["id"], {item["id"] for item in plugins})
        schema_response = self.owner.get(BASE + "/plugins/" + self.manifest["id"])
        self.assertEqual(self.expect(schema_response), self.manifest)
        self.assertIn("no-store", schema_response.headers["cache-control"])
        self.assertRegex(schema_response.headers["x-request-id"], r"^[a-f0-9]{32}$")

        validation = self.expect(self.owner.post(BASE + "/datasets/validate", json=self.payload))
        self.assertTrue(validation["valid"])
        self.assertEqual(validation["sources"]["ledger"]["sha256"], self.raw_digest)
        self.assertEqual(self.expect(self.owner.get(BASE + "/datasets"))["datasets"], [])
        imported = self.expect(self.owner.post(BASE + "/datasets", json=self.payload), 201)
        repeated = self.expect(self.owner.post(BASE + "/datasets", json=self.payload), 201)
        self.assertEqual(repeated["dataset_id"], imported["dataset_id"])
        self.assertEqual(self.expect(self.other.get(BASE + "/datasets"))["datasets"], [])
        self.expect(self.other.post(BASE + "/analyses", json={"dataset_id": imported["dataset_id"]}), 404)

        snapshot = self.expect(self.owner.post(BASE + "/analyses", json={"dataset_id": imported["dataset_id"]}))
        result = snapshot["result"]
        self.assertEqual(Decimal(result["totals"]["total_cost"]), Decimal(self.oracle["total"]))
        self.assertTrue(result["ledger_reconciled"])
        self.assertTrue(result["platform_contract"]["allocations_reconciled"])
        for row in result["objects"]:
            self.assertEqual(Decimal(row["total_cost"]), Decimal(self.oracle["objects"][row["object_id"]]["total"]))
        endpoint = BASE + "/analyses/" + snapshot["analysis_id"]
        pin = {"revision": snapshot["revision"]}
        self.assertEqual(self.expect(self.owner.get(endpoint, params=pin)), snapshot)
        self.expect(self.owner.get(endpoint, params={"revision": "0" * 64}), 409)

        variance = self.expect(self.owner.get(endpoint + "/variance", params=pin))
        self.assertEqual(variance["status"], "available")
        self.assertEqual({row["object_id"]: Decimal(row["variance"]) for row in variance["comparisons"]}, {
            object_id: Decimal(self.oracle["objects"][object_id]["budget_variance"])
            for object_id in ("concert", "theatre")
        })
        anomalies = self.expect(self.owner.get(endpoint + "/anomalies", params=pin))
        self.assertIn("venue_unit_cost_above_target", {item["code"] for item in anomalies["issues"]})

        evidence = next(row for row in snapshot["evidence"] if row.get("sha256") == self.raw_digest)
        traced = self.expect(self.owner.get(endpoint + "/evidence", params={**pin, "evidence_id": evidence["evidence_id"]}))
        self.assertEqual(traced["sha256"], self.raw_digest)
        self.assertTrue(traced["current_source_matches"])
        self.assertEqual(self.expect(self.owner.get(endpoint + "/report", params={**pin, "format": "json"})), snapshot)
        for kind, member in {"xlsx": "xl/workbook.xml", "docx": "word/document.xml"}.items():
            report = self.owner.get(endpoint + "/report", params={**pin, "format": kind})
            self.assertEqual(report.status_code, 200, report.text[:400] if report.status_code != 200 else "")
            self.assertIn("." + kind, report.headers["content-disposition"])
            with zipfile.ZipFile(io.BytesIO(report.content)) as archive:
                self.assertIn(member, archive.namelist())
        for suffix in ("", "/variance", "/evidence", "/anomalies", "/report"):
            self.expect(self.other.get(endpoint + suffix, params=pin), 404)

    def test_period_comparison_uses_aligned_owned_snapshots(self):
        next_period = "2026-12"
        next_csv = self.original_csv.replace(b"2026-11", next_period.encode()).replace(b",90.00,rights,", b",100.00,rights,")
        next_payload = {**self.payload, "period": next_period, "idempotency_key": "december-test",
                        "files_base64": {"ledger": base64.b64encode(next_csv).decode()}}
        snapshots = []
        for payload in (self.payload, next_payload):
            entry = self.expect(self.owner.post(BASE + "/datasets", json=payload), 201)
            result = self.expect(self.owner.post(BASE + "/analyses", json={"dataset_id": entry["dataset_id"]}))
            snapshots.append(result["analysis_id"])
        endpoint = BASE + "/analyses/compare-periods"
        view = self.expect(self.owner.post(endpoint, json={"analysis_ids": snapshots[::-1]}))
        self.assertEqual([row["period"] for row in view["rows"]], [self.oracle["period"], next_period])
        self.assertEqual([row["total_cost"] for row in view["rows"]], ["4041.01", "4051.01"])
        self.assertEqual(view["rows"][1]["change_from_prior_month"], "10.00")
        self.expect(self.other.post(endpoint, json={"analysis_ids": snapshots}), 404)
        self.expect(self.owner.post(endpoint, json={"analysis_ids": [snapshots[0], snapshots[0]]}), 422)

    def test_denied_requests_csrf_media_limits_and_path_validation(self):
        self.expect(self.anon.get("/api/platform/costing-workspace"), 401)
        self.expect(self.anon.get(BASE + "/plugins"), 401)
        self.expect(self.anon.post(BASE + "/datasets", json=self.payload), 401)

        csrf = self.owner.headers.pop("X-CSRF-Token")
        try:
            self.expect(self.owner.post(BASE + "/datasets", json=self.payload), 403)
        finally:
            self.owner.headers["X-CSRF-Token"] = csrf
        self.expect(self.owner.post(BASE + "/datasets", json=self.payload, headers={"Origin": "https://elsewhere.invalid"}), 403)
        self.expect(self.owner.post(BASE + "/datasets", content="text", headers={"Content-Type": "text/plain"}), 415)
        duplicate = self.owner.post(BASE + "/datasets", content='{"plugin_id":"one","plugin_id":"two"}',
                                    headers={"Content-Type": "application/json"})
        self.expect(duplicate, 422)
        self.assertNotIn('"two"', duplicate.text)
        for files in ({"ledger": "not-valid-base64!"}, {"../ledger": self.payload["files_base64"]["ledger"]}):
            self.expect(self.owner.post(BASE + "/datasets", json={**self.payload, "files_base64": files}), 422)

        with patch.object(v2_web, "MAX_REQUEST_BYTES", 128):
            self.expect(self.owner.post(BASE + "/datasets", json=self.payload), 413)
        self.assertEqual(self.expect(self.owner.get(BASE + "/datasets"))["datasets"], [])

    def test_rate_limit_and_private_accounts(self):
        with patch.object(v2_web, "RATE_LIMIT", 1):
            self.expect(self.owner.get(BASE + "/plugins"))
            refused = self.owner.get(BASE + "/plugins")
            self.expect(refused, 429)
            self.assertEqual(refused.headers["retry-after"], "60")
            self.expect(self.other.get(BASE + "/plugins"))

    def test_frontend_assets_and_api_schema_belong_to_normal_entry_point(self):
        html = self.anon.get("/")
        self.assertEqual(html.status_code, 200)
        self.assertIn("/static/plugins-workspace.js", html.text)
        script = self.anon.get("/static/plugins-workspace.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn(BASE, script.text)
        api_schema = self.expect(self.anon.get("/openapi.json"))
        request_schema = api_schema["paths"][BASE + "/datasets"]["post"]["requestBody"]
        self.assertTrue(request_schema["required"])
        self.assertIn("files_base64", request_schema["content"]["application/json"]["schema"]["properties"])


if __name__ == "__main__":
    unittest.main()
