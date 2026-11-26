"""Independent V2 industry integration and immutable output acceptance."""
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from cost_workbench_v2.analysis import AnalysisService, RevisionConflict
from cost_workbench_v2.registry import PluginRegistry, read_manifest


SAMPLE = Path(__file__).resolve().parents[1] / "plugin-examples" / "venue-operations"
PLUGIN_ID = "venue-operations"
PERIOD = "2026-11"


class VenueAnalysis(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(root)
        self.registry = PluginRegistry(self.home / "registry")
        self.manifest = read_manifest(SAMPLE / "manifest.json")
        self.registry.install(self.manifest)
        self.registry.enable(PLUGIN_ID, "1.0.0")
        self.app = AnalysisService(self.registry, self.home / "user-a")
        self.files = {"ledger": (SAMPLE / "ledger.csv").read_bytes()}
        self.oracle = json.loads((SAMPLE / "oracle.json").read_text(encoding="utf-8"))

    def import_and_run(self, **kwargs):
        dataset = self.app.import_dataset(PLUGIN_ID, PERIOD, "actual", self.files, **kwargs)
        return dataset, self.app.run_cost_analysis(dataset["dataset_id"])

    def assert_amount(self, actual, expected):
        self.assertEqual(Decimal(actual), Decimal(expected))

    def test_new_industry_via_data_only_plugin(self):
        validation = self.app.validate_input(PLUGIN_ID, PERIOD, "actual", self.files)
        self.assertTrue(validation["valid"])
        self.assertTrue(validation["allocations_reconciled"])
        dataset, snapshot = self.import_and_run()
        result = snapshot["result"]
        model = result["platform_contract"]
        self.assertEqual(result["plugin_id"], PLUGIN_ID)
        self.assertEqual(dataset["plugin_version"], model["plugin_version"])
        self.assertTrue(result["ledger_reconciled"])
        self.assertTrue(model["allocations_reconciled"])
        for actual, oracle in (("total_cost", "total"), ("total_fixed_cost", "total_fixed"),
                               ("total_variable_cost", "total_variable"), ("unallocated_cost", "unallocated")):
            self.assert_amount(result["totals"][actual], self.oracle[oracle])
        for key in ("direct", "indirect"):
            self.assert_amount(model["cost_classification"][key + "_cost"], self.oracle[key])
        self.assertEqual({e["stage"] for e in result["allocations"]}, {1, 2})
        lighting = {event["to_object"]: Decimal(event["amount"]) for event in result["allocations"]
                    if event["pool_id"] == "equipment"}
        self.assertEqual(lighting, {"concert": Decimal("317.00"), "theatre": Decimal("634.01")})
        self.assertEqual(model["input_model"]["cost_events"][0]["resource"]["unit"], "hour")
        self.assertEqual(model["input_model"]["period"]["value"], PERIOD)
        for row in result["objects"]:
            expected = self.oracle["objects"][row["object_id"]]
            self.assert_amount(row["total_cost"], expected["total"])
            if "unit" in expected:
                self.assert_amount(row["unit_cost"], expected["unit"])
        self.assertIsNone(result["totals"]["total_revenue"])
        variance = self.app.analyze_variance(snapshot["analysis_id"], snapshot["revision"])
        for row in variance["comparisons"]:
            self.assert_amount(row["variance"], self.oracle["objects"][row["object_id"]]["budget_variance"])
        for row in variance["standard_variances"]:
            self.assert_amount(row["total_variance"], self.oracle["objects"][row["object_id"]]["standard_variance"])
        issues = self.app.detect_anomalies(snapshot["analysis_id"])["issues"]
        for code, objects in self.oracle["anomalies"].items():
            self.assertEqual([row["object_id"] for row in issues if row["code"] == code], objects)
        references = self.app.trace_evidence(snapshot["analysis_id"])["evidence"]
        matching = next(row for row in references if row["field"] == "金额" and row["rows"][0]["values"]["凭证号"] == "V0001")
        evidence = self.app.trace_evidence(snapshot["analysis_id"], matching["evidence_id"], snapshot["revision"])
        self.assertTrue(evidence["current_source_matches"])
        self.assertEqual(evidence["sha256"], validation["sources"]["ledger"]["sha256"])
        self.assertEqual(evidence["rows"][0]["record"], 2)
        self.assertEqual(evidence["rows"][0]["value"], "1200.00")

    def test_bad_or_unapproved_input_does_not_publish_a_dataset(self):
        remove_header = self.files["ledger"].replace("凭证号".encode(), "原始号".encode(), 1)
        duplicate_id = self.files["ledger"].replace(b"V0002", b"V0001")
        nonfinite = self.files["ledger"].replace(b"1200.00", b"NaN")
        wrong_period = self.files["ledger"].replace(b"2026-11", b"2026-10", 1)
        for source in (remove_header, duplicate_id, nonfinite, wrong_period):
            with self.subTest(source=source[:10]), self.assertRaises(ValueError):
                self.app.import_dataset(PLUGIN_ID, PERIOD, "actual", {"ledger": source})
        with self.assertRaises(ValueError):
            self.app.import_dataset(PLUGIN_ID, PERIOD, "actual", self.files, schema={"currency": "USD"})
        self.assertEqual(self.app.get_datasets()["datasets"], [])

    def test_idempotent_import_and_owned_immutable_snapshots(self):
        dataset, snapshot = self.import_and_run(idempotency_key="same-import")
        retry = self.app.import_dataset(PLUGIN_ID, PERIOD, "actual", self.files, idempotency_key="same-import")
        self.assertEqual(retry, dataset)
        with self.assertRaises(RevisionConflict):
            self.app.import_dataset(PLUGIN_ID, PERIOD, "actual", self.files, label="changed", idempotency_key="same-import")
        other_user = AnalysisService(self.registry, self.home / "user-b")
        with self.assertRaises(LookupError):
            other_user.run_cost_analysis(dataset["dataset_id"])
        with self.assertRaises(LookupError):
            other_user.get_analysis_result(snapshot["analysis_id"])
        with self.assertRaises(RevisionConflict):
            self.app.get_analysis_result(snapshot["analysis_id"], "deadbeef")
        with self.assertRaises(LookupError):
            self.app.run_cost_analysis("../user-b")
        stored = self.app.workspace / "costing_datasets" / dataset["dataset_id"] / "sources" / "ledger.csv"
        stored.write_bytes(self.files["ledger"].replace(b"1200.00", b"1201.00"))
        with self.assertRaisesRegex(ValueError, "source integrity"):
            self.app.run_cost_analysis(dataset["dataset_id"])
        self.assertEqual(self.app.get_analysis_result(snapshot["analysis_id"]), snapshot)
        ev = next(ev for ev in snapshot["evidence"] if ev.get("rows"))
        trace = self.app.trace_evidence(snapshot["analysis_id"], ev["evidence_id"])
        self.assertFalse(trace["current_source_matches"])
        self.assertEqual(trace["rows"], ev["rows"])

    def test_pinned_plugin_upgrade_and_disable(self):
        dataset, snapshot = self.import_and_run()
        revision = deepcopy(self.manifest)
        revision["version"] = "1.1.0"
        revision["mapping"]["schema"]["benchmarks"][0]["total_cost"] = "10"
        self.registry.install(revision)
        self.registry.upgrade(PLUGIN_ID, "1.1.0")
        rerun = self.app.run_cost_analysis(dataset["dataset_id"])
        self.assertEqual(rerun["result"], snapshot["result"])
        self.registry.disable(PLUGIN_ID)
        with self.assertRaises(LookupError):
            self.app.run_cost_analysis(dataset["dataset_id"])
        self.assertEqual(self.app.get_analysis_result(snapshot["analysis_id"]), snapshot)

    def test_budget_scenario_and_missing_periods(self):
        _, november = self.import_and_run()
        march_files = {"ledger": self.files["ledger"].replace(b"2026-11", b"2026-03")}
        march_dataset = self.app.import_dataset(PLUGIN_ID, "2026-03", "actual", march_files)
        march = self.app.run_cost_analysis(march_dataset["dataset_id"])
        december_files = {"ledger": self.files["ledger"].replace(b"2026-11", b"2026-12")
                          .replace(b"1200.00", b"1320.00").replace(b"12,hour,100.00", b"12,hour,110.00")}
        december_dataset = self.app.import_dataset(PLUGIN_ID, "2026-12", "actual", december_files)
        december = self.app.run_cost_analysis(december_dataset["dataset_id"])
        trend = self.app.compare_periods([december["analysis_id"], march["analysis_id"], november["analysis_id"]])
        self.assertEqual([row["period"] for row in trend["rows"]], ["2026-03", PERIOD, "2026-12"])
        self.assertIsNone(trend["rows"][1]["change_from_prior_month"])
        self.assert_amount(trend["rows"][2]["change_from_prior_month"], "120.00")
        plan = self.app.import_dataset(PLUGIN_ID, PERIOD, "budget", self.files)
        with self.assertRaisesRegex(ValueError, "different period or scenario"):
            self.app.run_cost_analysis(plan["dataset_id"], scenario="actual")
        budget = self.app.run_cost_analysis(plan["dataset_id"])
        self.assertEqual(self.app.analyze_variance(budget["analysis_id"])["status"], "no_comparable_inputs")
        with self.assertRaisesRegex(ValueError, "incomparable"):
            self.app.compare_periods([budget["analysis_id"], december["analysis_id"]])

    def test_export_file_content_and_formula_safety(self):
        from docx import Document
        from openpyxl import load_workbook
        _, snapshot = self.import_and_run(label="=1+1")
        outputs = {fmt: self.app.export_report(snapshot["analysis_id"], fmt, snapshot["revision"])
                   for fmt in ("json", "xlsx", "docx", "pdf")}
        self.assertEqual(json.loads(outputs["json"].read_text(encoding="utf-8")), snapshot)
        with outputs["xlsx"].open("rb") as stream:
            workbook = load_workbook(stream, read_only=True)
            tab = workbook["汇总"]
            values = {key.value: value for key, value in tab.iter_rows()}
            self.assertEqual(values["数据集"].value, "=1+1")
            self.assertEqual(values["数据集"].data_type, "s")
            self.assertEqual(values["结果修订"].value, snapshot["revision"])
            self.assertEqual(values["total_cost"].value, "4041.01")
            self.assertGreater(len(list(workbook["原始凭证"].iter_rows())), 5)
            workbook.close()
        doc = Document(outputs["docx"])
        self.assertGreaterEqual(len(doc.inline_shapes), 2)
        self.assertTrue(any(snapshot["analysis_id"] in p.text for p in doc.paragraphs))
        cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
        self.assertIn("4,041.01", cells)
        self.assertIn("250.00", cells)
        self.assertTrue(outputs["pdf"].read_bytes().startswith(b"%PDF"))
        self.assertGreater(outputs["pdf"].stat().st_size, 10000)


class NamedBundleAccounting(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = PluginRegistry(root / "registry")
        self.app = AnalysisService(self.registry, root / "workspace")
        fixture = SAMPLE.parents[1] / "fixtures" / "industry_triad" / "restaurant"
        self.schema = json.loads((fixture / "rules.json").read_text(encoding="utf-8"))
        self.expected = json.loads((fixture / "expected.json").read_text(encoding="utf-8"))
        self.files = {source.stem: source.read_bytes() for source in fixture.glob("*.csv")}

        base = {
            "id": "custom-bundle-test", "version": "1.0.0", "name": "测试多源账簿",
            "description": "使用声明的 v4 计算配置", "domains": ["回归验证"],
            "schema_version": 1, "engine_api": 1, "dependencies": {},
        }
        self.registry.install({**base, "mapping": {
            "adapter": "source_bundle", "schema": {}, "allow_user_schema": True,
        }})
        self.registry.enable("custom-bundle-test", "1.0.0")
        self.registry.install({**base, "id": "fixed-restaurant-test", "mapping": {
            "adapter": "source_bundle", "schema": self.schema,
        }})
        self.registry.enable("fixed-restaurant-test", "1.0.0")

    def test_fixed_v4_source_bundle_separates_cash_and_cost(self):
        dataset = self.app.import_dataset("fixed-restaurant-test", PERIOD, "actual", self.files)
        snapshot = self.app.run_cost_analysis(dataset["dataset_id"])
        result = snapshot["result"]
        view = result["business_views"]
        self.assertEqual(result["platform_contract"]["accounting_basis"], "declared_source_bundle")
        for key in ("asset_total", "pnl_cost", "period_expense", "service_cost"):
            self.assertEqual(Decimal(view[key]), Decimal(self.expected[key]))
        self.assertEqual(Decimal(view["asset_total"]) + Decimal(view["pnl_cost"]),
                         Decimal(self.expected["total_cost"]))
        self.assertEqual(Decimal(result["totals"]["total_cost"]), Decimal(self.expected["total_cost"]))
        for key, value in self.expected["settlement"]["totals"].items():
            self.assertEqual(Decimal(view["settlement"]["totals"][key]), Decimal(value))
        source = result["recognition"]["source_bundle"]
        self.assertEqual(source["plugin_version"], "1.0.0")
        self.assertEqual(set(self.files), {entry["name"] for entry in source["sources"]})
        self.assertIn("upload://sources/settlements.csv", {ev["source_uri"] for ev in snapshot["evidence"]})
        self.assertEqual(self.app.analyze_variance(snapshot["analysis_id"])["status"], "available")
        with self.assertRaisesRegex(ValueError, "installed configuration"):
            self.app.validate_input("fixed-restaurant-test", PERIOD, "actual", self.files, self.schema)

    def test_custom_v4_source_bundle_requires_schema_and_exact_names(self):
        with self.assertRaisesRegex(ValueError, "version 4 schema"):
            self.app.validate_input("custom-bundle-test", PERIOD, "actual", self.files, {})
        with self.assertRaisesRegex(ValueError, "named file mismatch"):
            self.app.validate_input("custom-bundle-test", PERIOD, "actual",
                                    {**self.files, "undeclared": b"id\nextra\n"}, self.schema)
        with self.assertRaisesRegex(ValueError, "differs from"):
            self.app.validate_input("custom-bundle-test", "2026-10", "actual", self.files, self.schema)
        data = self.app.import_dataset("custom-bundle-test", PERIOD, "actual", self.files, self.schema)
        snapshot = self.app.run_cost_analysis(data["dataset_id"])
        self.assertEqual(snapshot["result"]["plugin_id"], "custom-bundle-test")
        self.assertEqual(Decimal(snapshot["result"]["totals"]["total_cost"]), Decimal(self.expected["total_cost"]))
