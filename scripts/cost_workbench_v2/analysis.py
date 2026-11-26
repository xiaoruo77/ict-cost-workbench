"""Tenant-scoped orchestration around the existing deterministic cost ledger."""
from __future__ import annotations

from copy import deepcopy
import csv
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

import costing_outputs
from cost_core.costing import CostingEngine
from cost_core.csv_adapter import CsvCostingAdapter

from .model import DATASET_VERSION, MODEL_VERSION, RULE_VERSION, Period, Scenario, cost_totals, input_records, rule_issues

_FILE = re.compile(r"[A-Za-z0-9_-]{1,40}")
_DATASET = re.compile(r"csv-[0-9a-f]{16}")
_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_UPLOAD_BYTES = 32 * 1024 * 1024
_MAX_SCHEMA_BYTES = 512 * 1024
_MAPPED_SCHEMA_FIELDS = {
    "columns", "row_identity", "period", "scenario", "currency", "allocation_rules",
    "currency_rates", "unit_conversions", "standard_costs", "benchmarks", "forecast",
    "pool_options", "completeness", "raw_recognition", "raw_inventory", "raw_meter",
    "raw_composite", "industry", "label", "plugin_version", "plugin_id", "dataset_id",
}
_ALLOCATION_FLAGS = {
    "unallocated_cost_pool", "partial_driver_coverage", "zero_driver_total",
    "allocation_precision_residual", "unabsorbed_incoming_cost",
}


class RevisionConflict(ValueError):
    """A caller supplied a revision or idempotency key bound to another payload."""


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(value):
    return sha256(value if isinstance(value, bytes) else _json_bytes(value)).hexdigest()


def _inside(root, path, *, directory=False):
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError("invalid workspace path")
    if directory:
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _flush(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _bounded_files(files, expected):
    if not isinstance(files, dict) or not 1 <= len(files) <= 16:
        raise ValueError("files must contain one to sixteen named CSV sources")
    if any(not isinstance(name, str) or not _FILE.fullmatch(name) for name in files):
        raise ValueError("CSV source names must contain 1–40 ASCII letters, numbers, '-' or '_'")
    if len({name.casefold() for name in files}) != len(files):
        raise ValueError("CSV source names must be unique without regard to case")
    if not set(expected) <= set(files):
        raise ValueError("required CSV source names are missing")
    raw_sources, texts = {}, {}
    total = 0
    for name, value in files.items():
        if not isinstance(value, (bytes, str)):
            raise ValueError("CSV sources must be UTF-8 text")
        try:
            raw = value.encode("utf-8") if isinstance(value, str) else value
            text = raw.decode("utf-8")
        except UnicodeError:
            raise ValueError(f"source {name} must be UTF-8") from None
        total += len(raw)
        if not raw or len(raw) > _MAX_FILE_BYTES or total > _MAX_UPLOAD_BYTES or b"\x00" in raw:
            raise ValueError("CSV source is empty, non-text or exceeds the upload size limit")
        if expected.get(name):
            try:
                headers = next(csv.reader(io.StringIO(text.removeprefix("\ufeff")), strict=True))
            except (StopIteration, csv.Error):
                raise ValueError(f"source {name} is missing a valid CSV header") from None
            if not set(expected[name]) <= set(headers):
                raise ValueError(f"source {name} is missing required columns")
        raw_sources[name], texts[name] = raw, text
    return raw_sources, texts


def _scope(period, scenario):
    Period(period)
    try:
        Scenario(scenario)
    except ValueError:
        raise ValueError("scenario must be actual, budget, standard or forecast") from None


def _engine_schema(plugin, dataset_id, period, scenario, requested_schema):
    _scope(period, scenario)
    mapping = plugin["mapping"]
    configuration = deepcopy(mapping.get("schema", {}))
    if requested_schema is not None:
        if not mapping.get("allow_user_schema", False):
            raise ValueError("this plugin uses its installed configuration")
        if not isinstance(requested_schema, dict):
            raise ValueError("schema must be a JSON object")
        configuration.update(deepcopy(requested_schema))
    for key, value in (("period", period), ("scenario", scenario)):
        if configuration.get(key, value) != value:
            raise ValueError(f"input {key} differs from the selected plugin configuration")
    configuration.update(dataset_id=dataset_id, plugin_id=plugin["id"], period=period,
                         scenario=scenario, plugin_version=plugin["version"])
    if len(_json_bytes(configuration)) > _MAX_SCHEMA_BYTES:
        raise ValueError("cost schema exceeds the size limit")
    if mapping["adapter"] == "mapped_csv":
        if set(configuration) - _MAPPED_SCHEMA_FIELDS:
            raise ValueError("schema contains unsupported fields")
        column_values = list((configuration.get("columns") or {}).values()) if isinstance(configuration.get("columns"), dict) else []
        if all(isinstance(value, str) for value in column_values) and len(set(column_values)) != len(column_values):
            raise ValueError("schema maps more than one field to the same CSV column")
    if mapping["adapter"] == "source_bundle":
        composite = configuration.get("raw_composite")
        if (not isinstance(composite, dict) or type(composite.get("version")) is not int
                or composite["version"] != 4):
            raise ValueError("source_bundle requires a raw_composite version 4 schema")
    return configuration


def _compile(plugin, texts, configuration):
    mapping = plugin["mapping"]
    adapter = CsvCostingAdapter()
    if mapping["adapter"] == "source_bundle":
        return adapter.from_files(texts, configuration)
    if mapping["adapter"] != "mapped_csv":
        raise ValueError("unsupported costing adapter")
    name = mapping.get("input_file", "ledger")
    if set(texts) != {name}:
        raise ValueError(f"plugin requires the CSV source named {name}")
    return adapter.from_text(texts[name], configuration, source_uri=f"upload://sources/{name}.csv")


def _analysis(plugin, texts, configuration, cost_object=""):
    with localcontext() as context:
        # Accepted input fields may carry up to 50 significant digits. Hold sums,
        # products and comparisons above that scale before allocation rounding.
        context.prec = 120
        request = _compile(plugin, texts, configuration)
        if request.scenario != Scenario.ACTUAL:
            request = replace(request, benchmarks=(), standard_costs=())
        result = CostingEngine().analyze(request, cost_object=cost_object)
        contract = plugin.get("contract", {})
        result["quality"].extend(rule_issues(result, contract))
        result["platform_contract"] = {
            "model_version": MODEL_VERSION,
            "calculation_rule_version": RULE_VERSION,
            "plugin_version": plugin["version"],
            "plugin_sha256": _digest(plugin),
            "configuration_sha256": _digest({key: value for key, value in configuration.items() if key != "dataset_id"}),
            "accounting_basis": "declared_source_bundle" if request.business_plan else
                                "input_cost_ledger",
            "assumptions": contract.get("assumptions", []),
            "limitations": contract.get("limitations", []),
            "cost_classification": cost_totals(result["totals"]),
            "allocations_reconciled": (None if cost_object else not any(
                issue["code"] in _ALLOCATION_FLAGS for issue in result["quality"]
            )),
            "object_cost_classification": {row["object_id"]: cost_totals(row) for row in result["objects"]},
            "input_model": input_records(request, result),
        }
        return result


class AnalysisService:
    """Create one instance for the authenticated principal's dedicated workspace."""

    def __init__(self, registry, workspace_root, source_root=None):
        self.registry = registry
        root = Path(workspace_root)
        if root.is_symlink():
            raise ValueError("workspace may not be a symbolic link")
        self.workspace = root.resolve()
        self.source_root = Path(source_root).resolve() if source_root is not None else Path(__file__).resolve().parents[2]

    def list_plugins(self):
        return self.registry.list_plugins()

    def get_plugin_schema(self, plugin_id):
        return self.registry.get_plugin(plugin_id)

    def _prepare(self, plugin_id, period, scenario, files, schema, dataset_id):
        plugin = self.registry.get_plugin(plugin_id)
        configuration = _engine_schema(plugin, dataset_id, period, scenario, schema)
        originals, texts = _bounded_files(files, plugin["mapping"].get("required_headers", {}))
        return plugin, configuration, originals, _analysis(plugin, texts, configuration)

    def validate_input(self, plugin_id, period, scenario, files, schema=None):
        plugin, _, sources, result = self._prepare(plugin_id, period, scenario, files, schema, "validation")
        return {
            "valid": True,
            "plugin_id": plugin_id,
            "plugin_version": plugin["version"],
            "period": period,
            "scenario": scenario,
            "sources": {name: {"bytes": len(raw), "sha256": _digest(raw)} for name, raw in sources.items()},
            "ledger_reconciled": result["ledger_reconciled"],
            "allocations_reconciled": result["platform_contract"]["allocations_reconciled"],
            "quality": [{key: value for key, value in row.items() if key != "source_refs"} for row in result["quality"]],
        }

    def _dataset_parent(self):
        return _inside(self.workspace, self.workspace / "costing_datasets", directory=True)

    def import_dataset(self, plugin_id, period, scenario, files, schema=None, label="", idempotency_key=None):
        if not isinstance(label, str) or len(label) > 120 or any(ord(char) < 32 for char in label):
            raise ValueError("dataset label must be at most 120 printable characters")
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not
                                           re.fullmatch(r"[A-Za-z0-9_-]{8,128}", idempotency_key)):
            raise ValueError("idempotency key must be 8–128 ASCII letters, numbers, '-' or '_'")
        identifier = (secrets.token_hex(8) if idempotency_key is None else
                      _digest({"scope": str(self.workspace), "key": idempotency_key})[:16])
        dataset_id = "csv-" + identifier
        plugin, configuration, originals, _ = self._prepare(plugin_id, period, scenario, files, schema, dataset_id)
        sources = {name: {"sha256": _digest(raw), "bytes": len(raw)} for name, raw in originals.items()}
        manifest = {
            "storage_format": DATASET_VERSION,
            "dataset_id": dataset_id,
            "label": label.strip() or plugin["name"],
            "plugin_id": plugin["id"],
            "plugin_version": plugin["version"],
            "period": period,
            "scenario": scenario,
            "schema": configuration,
            "source_files": sources,
            "plugin_manifest": plugin,
        }
        manifest["content_sha256"] = _digest(manifest)
        manifest["created_at"] = datetime.now(timezone.utc).isoformat()
        parent = self._dataset_parent()
        destination = _inside(parent, parent / dataset_id)
        if destination.exists():
            return self._existing_import(dataset_id, manifest, idempotency_key)
        with tempfile.TemporaryDirectory(prefix=".dataset-", dir=parent) as temporary:
            staged = Path(temporary) / dataset_id
            source_dir = staged / "sources"
            source_dir.mkdir(parents=True)
            for name, raw in originals.items():
                _flush(source_dir / f"{name}.csv", raw)
            _flush(staged / "manifest.json", _json_bytes(manifest))
            try:
                staged.rename(destination)
            except OSError:
                if not destination.exists():
                    raise
                return self._existing_import(dataset_id, manifest, idempotency_key)
        return self._metadata(manifest)

    def _existing_import(self, dataset_id, manifest, idempotency_key):
        saved, _ = self._read_dataset(dataset_id)
        if idempotency_key is None or saved["content_sha256"] != manifest["content_sha256"]:
            raise RevisionConflict("dataset import conflicts with a different payload")
        return self._metadata(saved)

    @staticmethod
    def _metadata(manifest):
        return {key: manifest[key] for key in (
            "dataset_id", "label", "plugin_id", "plugin_version", "period", "scenario",
            "created_at", "source_files", "content_sha256",
        )}

    def _read_dataset(self, dataset_id, *, include_sources=True):
        if not isinstance(dataset_id, str) or not _DATASET.fullmatch(dataset_id):
            raise LookupError("dataset not found")
        parent = self._dataset_parent()
        root = _inside(parent, parent / dataset_id)
        try:
            manifest_path = _inside(root, root / "manifest.json")
            if manifest_path.stat().st_size > 2 * _MAX_SCHEMA_BYTES:
                raise ValueError("dataset manifest exceeds the size limit")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise LookupError("dataset not found") from None
        if (not isinstance(manifest, dict) or manifest.get("storage_format") != DATASET_VERSION
                or manifest.get("dataset_id") != dataset_id):
            raise ValueError("invalid dataset manifest")
        protected = {key: value for key, value in manifest.items() if key not in {"content_sha256", "created_at"}}
        if manifest.get("content_sha256") != _digest(protected):
            raise ValueError("dataset manifest integrity check failed")
        texts = {}
        if include_sources:
            source_dir = _inside(root, root / "sources")
            if not source_dir.is_dir():
                raise ValueError("dataset source directory is unavailable")
            for name, metadata in manifest["source_files"].items():
                if not _FILE.fullmatch(name):
                    raise ValueError("invalid stored CSV source name")
                path = _inside(source_dir, source_dir / f"{name}.csv")
                try:
                    if path.stat().st_size != metadata["bytes"] or metadata["bytes"] > _MAX_FILE_BYTES:
                        raise ValueError("dataset source size changed")
                    raw = path.read_bytes()
                except FileNotFoundError:
                    raise ValueError("dataset source is unavailable") from None
                if _digest(raw) != metadata["sha256"]:
                    raise ValueError("dataset source integrity check failed")
                texts[name] = raw.decode("utf-8")
        return manifest, texts

    def get_datasets(self):
        datasets = []
        diagnostics = []
        for directory in sorted(self._dataset_parent().iterdir()):
            if _DATASET.fullmatch(directory.name):
                try:
                    manifest, _ = self._read_dataset(directory.name, include_sources=False)
                    item = self._metadata(manifest)
                    try:
                        self.registry.get_plugin(item["plugin_id"], item["plugin_version"])
                        item["availability"] = "ready"
                    except LookupError:
                        item["availability"] = "plugin_unavailable"
                    datasets.append(item)
                except (LookupError, OSError, ValueError):
                    diagnostics.append({"dataset_id": directory.name, "status": "integrity_check_failed"})
        return {"datasets": datasets, "diagnostics": diagnostics}

    def run_cost_analysis(self, dataset_id, period=None, scenario=None, cost_object=""):
        manifest, texts = self._read_dataset(dataset_id)
        plugin = self.registry.get_plugin(manifest["plugin_id"], manifest["plugin_version"])
        if plugin != manifest["plugin_manifest"]:
            raise ValueError("installed plugin does not match the pinned dataset configuration")
        if ((period is not None and period != manifest["period"]) or
                (scenario is not None and scenario != manifest["scenario"])):
            raise ValueError("the dataset is bound to a different period or scenario")
        if not isinstance(cost_object, str) or len(cost_object) > 256:
            raise ValueError("invalid cost object")
        result = _analysis(plugin, texts, manifest["schema"], cost_object)
        context = {
            "dataset_id": dataset_id, "period": manifest["period"], "scenario": manifest["scenario"],
            "cost_object": cost_object, "dataset_label": manifest["label"], "scope": "personal",
            "dataset_version": DATASET_VERSION, "plugin_id": plugin["id"], "plugin_version": plugin["version"],
            "industry": ", ".join(plugin["domains"]),
            "configuration_sha256": result["platform_contract"]["configuration_sha256"],
        }
        checksums = {f"upload://sources/{name}.csv": meta["sha256"] for name, meta in manifest["source_files"].items()}
        return costing_outputs.create_snapshot(result, self.workspace, self.source_root, context,
                                               expected_source_hashes=checksums)

    def get_analysis_result(self, analysis_id, revision=None):
        try:
            snapshot = costing_outputs.load_snapshot(analysis_id, self.workspace)
        except FileNotFoundError:
            raise LookupError("analysis not found") from None
        if revision is not None and revision != snapshot["revision"]:
            raise RevisionConflict("analysis revision does not match")
        return snapshot

    def analyze_variance(self, analysis_id, revision=None):
        snapshot = self.get_analysis_result(analysis_id, revision)
        result = snapshot["result"]
        benchmarks = result["benchmarks"]
        return {
            "analysis_id": analysis_id,
            "revision": snapshot["revision"],
            "period": result["period"],
            "scenario": result["scenario"],
            "currency": result["currency"],
            "comparisons": benchmarks,
            "standard_variances": result["standard_variances"],
            "object_budgets": (result.get("recognition") or {}).get("object_budgets"),
            "status": "available" if benchmarks or result["standard_variances"] or
                      (result.get("recognition") or {}).get("object_budgets") else "no_comparable_inputs",
        }

    def compare_periods(self, analysis_ids):
        """Use sealed snapshots with the same plugin, rules, currency and object scope."""
        if (not isinstance(analysis_ids, (list, tuple)) or not 2 <= len(analysis_ids) <= 24 or
                any(not isinstance(analysis_id, str) for analysis_id in analysis_ids)):
            raise ValueError("compare two to twenty-four analysis ids")
        snapshots = [self.get_analysis_result(analysis_id) for analysis_id in analysis_ids]
        snapshots.sort(key=lambda snapshot: Period(snapshot["result"]["period"]).index)
        first = snapshots[0]["result"]
        signature = ("plugin_id", "scenario", "currency", "method", "scope")
        rules = first["platform_contract"]
        rows = []
        previous_period = None
        previous_total = None
        for snapshot in snapshots:
            result = snapshot["result"]
            model = result["platform_contract"]
            if (any(result.get(key) != first.get(key) for key in signature) or
                    model["plugin_sha256"] != rules["plugin_sha256"] or
                    model["calculation_rule_version"] != rules["calculation_rule_version"]):
                raise ValueError("analyses have incomparable versions, currencies or cost object scopes")
            period = Period(result["period"])
            if previous_period and period.index == previous_period.index:
                raise ValueError("one snapshot per period is required")
            consecutive = previous_period is not None and period.index == previous_period.index + 1
            current = Decimal(result["totals"]["total_cost"])
            with localcontext() as decimal_context:
                decimal_context.prec = 120
                change = str(current - previous_total) if consecutive else None
            rows.append({"period": period.value, "total_cost": str(current), "change_from_prior_month": change,
                         "analysis_id": snapshot["analysis_id"], "revision": snapshot["revision"]})
            previous_period, previous_total = period, current
        return {"currency": first["currency"], "scenario": first["scenario"], "rows": rows}

    def detect_anomalies(self, analysis_id, revision=None):
        snapshot = self.get_analysis_result(analysis_id, revision)
        result = snapshot["result"]
        return {"analysis_id": analysis_id, "revision": snapshot["revision"], "issues": result["quality"],
                "ledger_reconciled": result["ledger_reconciled"],
                "allocations_reconciled": result["platform_contract"]["allocations_reconciled"]}

    def trace_evidence(self, analysis_id, evidence_id=None, revision=None):
        snapshot = self.get_analysis_result(analysis_id, revision)
        if evidence_id is None:
            return {"analysis_id": analysis_id, "revision": snapshot["revision"], "evidence": snapshot["evidence"]}
        try:
            return costing_outputs.resolve_evidence(snapshot, evidence_id, self.source_root, self.workspace)
        except FileNotFoundError:
            raise LookupError("evidence not found") from None

    def export_report(self, analysis_id, format, revision=None):
        from .exports import export_report
        snapshot = self.get_analysis_result(analysis_id, revision)
        return export_report(snapshot, format, _inside(self.workspace, self.workspace / "exports", directory=True))
