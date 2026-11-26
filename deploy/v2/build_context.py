"""Build a reviewable, synthetic-only standalone deployment context."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[2]
EXACT = (
    "server/v2_mcp.py",
    "scripts/chart_render.py",
    "scripts/console_io.py",
    "scripts/costing_outputs.py",
    "scripts/export_doc.py",
    "deploy/v2/Dockerfile",
    "deploy/v2/container_start.py",
    "deploy/v2/logging.json",
    "deploy/v2/requirements.lock",
    "deploy/v2/README.md",
    "deploy/v2/agentarts.blueprint.json",
    "deploy/v2/cost-v2.service",
    "deploy/v2/Caddyfile.example",
    "deploy/v2/runtime.env.example",
    "deploy/v2/state_backup.py",
    "deploy/v2/run_isolated_linux.sh",
    "deploy/v2/bootstrap_token.py",
    "deploy/v2/verify_endpoint.py",
    "deploy/v2/venue_acceptance.py",
    "DATA_NOTICE.md",
    "THIRD_PARTY_NOTICES.md",
)
EXAMPLE = (
    "plugin-builtin/restaurant/manifest.json",
    "plugin-builtin/pharma/manifest.json",
    "plugin-builtin/medical-devices/manifest.json",
    "plugin-builtin/generic-csv/manifest.json",
    "plugin-builtin/logistics/manifest.json",
    "plugin-examples/venue-operations/manifest.json",
    "plugin-examples/venue-operations/ledger.csv",
    "plugin-examples/venue-operations/oracle.json",
)


def checked_path(relative: str) -> Path:
    candidate = SOURCE / relative
    if not candidate.is_file() or candidate.resolve() != candidate:
        raise ValueError(f"missing, linked, or unexpected deployment source: {relative}")
    return candidate


def build(output: Path) -> dict[str, str]:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"destination already exists: {output}")
    packages = [SOURCE / "scripts" / name for name in ("cost_core", "cost_workbench_v2")]
    modules = sorted(
        x.relative_to(SOURCE).as_posix() for package in packages for x in package.rglob("*.py")
        if "__pycache__" not in x.parts
    )
    if not modules:
        raise ValueError("standalone V2 package is missing")
    selected = set(EXACT + EXAMPLE)
    selected.update(modules)
    sources = [(name, checked_path(name)) for name in sorted(selected)]
    output.mkdir(parents=True)
    manifest = {}
    for name, original in sources:
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)
        manifest[name] = hashlib.sha256(destination.read_bytes()).hexdigest()
    (output / "CONTEXT_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="a new directory for the reduced build context")
    parsed = parser.parse_args()
    print(f"{len(build(parsed.output))} files entered the deployment context")
