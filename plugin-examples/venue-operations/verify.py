"""Install and run the opt-in venue plugin in a fresh sandbox with saved evidence."""
import argparse
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

from cost_workbench_v2.analysis import AnalysisService
from cost_workbench_v2.registry import PluginRegistry


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def source_hashes(root):
    return {
        file.name: sha256(file.read_bytes()).hexdigest()
        for file in sorted((root / "scripts" / "cost_core").glob("*.py"))
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    core_before = source_hashes(ROOT)
    if not core_before:
        raise RuntimeError("no core sources found")
    registry_root = output / "registry"
    sandbox = AnalysisService(PluginRegistry(registry_root), output / "workspace")
    if any(item["id"] == "venue-operations" for item in sandbox.list_plugins()):
        raise RuntimeError("venue plugin must be external to the initial registry")
    operations = [
        ("discover", str(SAMPLE.parent)),
        ("install", str(SAMPLE / "manifest.json")),
        ("enable", "venue-operations", "1.0.0"),
        ("history",),
    ]
    cli = []
    for operation in operations:
        execution = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "cost_workbench_v2", "--root",
             str(registry_root), *operation], cwd=ROOT / "scripts",
            encoding="utf-8", capture_output=True,
        )
        execution.check_returncode()
        cli.append({"operation": operation[0], "result": json.loads(execution.stdout)})
    write_json(output / "registration.json", cli)
    for name in ("manifest.json", "ledger.csv", "oracle.json"):
        shutil.copyfile(SAMPLE / name, output / name)
    oracle = json.loads((SAMPLE / "oracle.json").read_text(encoding="utf-8"))
    files = {"ledger": (SAMPLE / "ledger.csv").read_bytes()}
    scope = ("venue-operations", oracle["period"], oracle["scenario"], files)
    validation = sandbox.validate_input(*scope)
    dataset = sandbox.import_dataset(*scope, idempotency_key="venue-acceptance-1")
    snapshot = sandbox.run_cost_analysis(dataset["dataset_id"])
    analysis_id, revision = snapshot["analysis_id"], snapshot["revision"]
    anomaly = sandbox.detect_anomalies(analysis_id, revision)
    variance = sandbox.analyze_variance(analysis_id, revision)
    trace = sandbox.trace_evidence(analysis_id, revision=revision)
    for name, item in (("validation", validation), ("dataset", dataset), ("costing", snapshot),
                       ("anomalies", anomaly), ("variance", variance), ("evidence", trace)):
        write_json(output / (name + ".json"), item)
    for fmt in ("xlsx", "docx", "pdf"):
        path = sandbox.export_report(analysis_id, fmt, revision)
        shutil.copyfile(path, output / ("venue-cost-report." + fmt))
    with (output / "expected-vs-actual.csv").open("w", encoding="utf-8", newline="") as stream:
        rows = csv.writer(stream)
        rows.writerow(["measure", "expected", "actual"])
        totals = snapshot["result"]["totals"]
        costs = snapshot["result"]["platform_contract"]["cost_classification"]
        checks = [
            ("total", oracle["total"], totals["total_cost"]),
            ("direct", oracle["direct"], costs["direct_cost"]),
            ("indirect", oracle["indirect"], costs["indirect_cost"]),
            ("unallocated", oracle["unallocated"], totals["unallocated_cost"]),
        ]
        for obj in snapshot["result"]["objects"]:
            obj_id = obj["object_id"]
            checks.append((obj_id + ":total", oracle["objects"][obj_id]["total"], obj["total_cost"]))
        for item in variance["comparisons"]:
            obj_id = item["object_id"]
            checks.append((obj_id + ":budget", oracle["objects"][obj_id]["budget_variance"], item["variance"]))
        for item in variance["standard_variances"]:
            obj_id = item["object_id"]
            checks.append((obj_id + ":standard", oracle["objects"][obj_id]["standard_variance"], item["total_variance"]))
        rows.writerows(checks)
    for measure, expected, actual in checks:
        if Decimal(expected) != Decimal(actual):
            raise RuntimeError(f"{measure} disagrees with oracle")
    if not anomaly["ledger_reconciled"] or not anomaly["allocations_reconciled"]:
        raise RuntimeError("ledger or allocation did not reconcile")
    for code, objects in oracle["anomalies"].items():
        if [row["object_id"] for row in anomaly["issues"] if row["code"] == code] != objects:
            raise RuntimeError(f"{code} disagrees with oracle")
    core_after = source_hashes(ROOT)
    baseline_equal = (core_before == source_hashes(args.baseline)) if args.baseline else None
    if core_before != core_after or baseline_equal is False:
        raise RuntimeError("core sources changed for the example")
    write_json(output / "core-immutability.json", {
        "checked_file_count": len(core_before), "equal_before_and_after": True,
        "v1_core_equal": baseline_equal, "sha256": core_before,
    })
    print(f"PASS {analysis_id} {revision}")
    print(f"Compared {len(checks)} monetary results with the independent oracle")
    print(f"Verified {len(core_before)} unchanged core files")


if __name__ == "__main__":
    main()
