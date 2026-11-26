"""Operator-managed registry for data-only costing plugins."""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3

IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
LOGICAL_FILE = re.compile(r"[A-Za-z0-9_-]{1,40}")
ISSUE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}")
MAX_MANIFEST_BYTES = 256 * 1024
REQUIRED = {"id", "version", "name", "description", "domains", "schema_version",
            "engine_api", "dependencies", "mapping"}


def _valid_id(value):
    return isinstance(value, str) and len(value) <= 64 and IDENTIFIER.fullmatch(value)


def _valid_version(value):
    return isinstance(value, str) and len(value) <= 32 and VERSION.fullmatch(value)


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit


def _encoded(manifest):
    try:
        encoded = json.dumps(manifest, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError("Manifest is too large")
        return encoded
    except (TypeError, UnicodeError, RecursionError) as exc:
        raise ValueError("Manifest must contain JSON data") from exc


def validate_manifest(manifest, *, validate_rules=True):
    if not isinstance(manifest, dict) or not REQUIRED <= manifest.keys():
        raise ValueError("Manifest is missing required fields")
    if set(manifest) - REQUIRED - {"contract"}:
        raise ValueError("Unknown manifest field")
    if not _valid_id(manifest["id"]) or not _valid_version(manifest["version"]):
        raise ValueError("Invalid plugin ID or version")
    if not _text(manifest["name"], 120) or not _text(manifest["description"], 2000):
        raise ValueError("Invalid plugin name or description")
    for field in ("schema_version", "engine_api"):
        if type(manifest[field]) is not int or manifest[field] != 1:
            raise ValueError(f"Unsupported {field}")
    domains = manifest["domains"]
    if not isinstance(domains, list) or not domains or not all(_text(d, 128) for d in domains):
        raise ValueError("At least one business domain is required")
    dependencies = manifest["dependencies"]
    if not isinstance(dependencies, dict) or any(
        not _valid_id(key) or key == manifest["id"] or not _valid_version(version)
        for key, version in dependencies.items()
    ):
        raise ValueError("Dependencies must name other plugins at an exact version")
    mapping = manifest["mapping"]
    if (not isinstance(mapping, dict) or
            set(mapping) - {"adapter", "schema", "required_headers", "input_file", "allow_user_schema"} or
            mapping.get("adapter") not in ("mapped_csv", "source_bundle") or
            not isinstance(mapping.get("schema"), dict)):
        raise ValueError("Unsupported declarative data mapping")
    if "allow_user_schema" in mapping and type(mapping["allow_user_schema"]) is not bool:
        raise ValueError("allow_user_schema must be boolean")
    headers = mapping.get("required_headers", {})
    if not isinstance(headers, dict) or any(
        not isinstance(name, str) or not LOGICAL_FILE.fullmatch(name) or not isinstance(columns, list) or
        not all(_text(col, 200) for col in columns) or len(set(columns)) != len(columns)
        for name, columns in headers.items()
    ):
        raise ValueError("Invalid file header contract")
    if mapping["adapter"] == "mapped_csv":
        source = mapping.get("input_file")
        if not isinstance(source, str) or not LOGICAL_FILE.fullmatch(source) or set(headers) - {source}:
            raise ValueError("Mapped CSV plugins require one logical input_file")
    else:
        composite = mapping["schema"].get("raw_composite", {})
        if (not isinstance(composite, dict) or composite.get("version") != 4) and not mapping.get("allow_user_schema"):
            raise ValueError("Source bundle plugins require a raw_composite v4 schema")
    parsed = json.loads(_encoded(manifest))
    _validate_contract(parsed.get("contract", {}))
    if validate_rules:
        from cost_core.csv_adapter import CsvCostingAdapter
        try:
            CsvCostingAdapter.validate_schema(parsed["mapping"]["schema"])
        except (ArithmeticError, KeyError, TypeError) as exc:
            raise ValueError("Invalid costing rules") from exc
    return parsed


def _validate_contract(contract):
    if not isinstance(contract, dict):
        raise ValueError("Plugin contract must be an object")
    for key in ("assumptions", "limitations"):
        entries = contract.get(key, [])
        if not isinstance(entries, list) or not all(_text(entry, 2000) for entry in entries):
            raise ValueError(f"Invalid contract {key}")
    rules = contract.get("anomalies", [])
    if not isinstance(rules, list) or len(rules) > 100:
        raise ValueError("Invalid anomaly rule list")
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"code", "metric", "op", "threshold", "message"}:
            raise ValueError("Invalid anomaly rule")
        code = rule["code"]
        if (not isinstance(code, str) or not ISSUE_CODE.fullmatch(code) or code in seen or
                rule["metric"] not in ("unit_cost", "total_cost", "unallocated_cost") or
                rule["op"] not in ("gt", "lt") or not _text(rule["message"], 2000)):
            raise ValueError("Invalid anomaly rule")
        threshold = rule["threshold"]
        if not _text(threshold, 80):
            raise ValueError("Anomaly threshold must be a decimal string")
        try:
            value = Decimal(threshold)
        except InvalidOperation as exc:
            raise ValueError("Invalid anomaly threshold") from exc
        if not value.is_finite():
            raise ValueError("Anomaly threshold must be finite")
        seen.add(code)


def read_manifest(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Manifest must be an ordinary JSON file")
    with path.open("rb") as stream:
        data = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("Manifest is too large")
    return validate_manifest(json.loads(data.decode("utf-8-sig")))


class PluginRegistry:
    """Keep installed manifests immutable and activation changes transactional."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "registry.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Plugin registry must be an ordinary file")
        with self._connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS manifests (
                id TEXT NOT NULL, version TEXT NOT NULL, manifest TEXT NOT NULL,
                PRIMARY KEY (id, version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS active (
                id TEXT PRIMARY KEY, version TEXT NOT NULL,
                FOREIGN KEY (id, version) REFERENCES manifests(id, version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, id TEXT NOT NULL, action TEXT NOT NULL,
                version TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)""")

    @contextmanager
    def _connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _installed(db, plugin_id, version):
        row = db.execute("SELECT manifest FROM manifests WHERE id=? AND version=?",
                         (plugin_id, version)).fetchone()
        if row is None:
            raise KeyError("Plugin version does not exist")
        return validate_manifest(json.loads(row[0]), validate_rules=False)

    @staticmethod
    def _active(db):
        return dict(db.execute("SELECT id, version FROM active"))

    def _verify_dependencies(self, db, active):
        for plugin_id, version in active.items():
            manifest = self._installed(db, plugin_id, version)
            for dependency, required in manifest["dependencies"].items():
                if active.get(dependency) != required:
                    raise ValueError(f"{plugin_id} requires enabled {dependency} {required}")
        remaining = set(active)
        while remaining:
            ready = {p for p in remaining if not (
                self._installed(db, p, active[p])["dependencies"].keys() & remaining
            )}
            if not ready:
                raise ValueError("Plugin dependencies contain a cycle")
            remaining -= ready

    @staticmethod
    def _event(db, plugin_id, action, version):
        db.execute("INSERT INTO events (id, action, version) VALUES (?, ?, ?)",
                   (plugin_id, action, version))

    def install(self, manifest):
        manifest = validate_manifest(manifest)
        plugin_id, version = manifest["id"], manifest["version"]
        encoded = _encoded(manifest)
        with self._connection(write=True) as db:
            existing = db.execute("SELECT manifest FROM manifests WHERE id=? AND version=?",
                                  (plugin_id, version)).fetchone()
            if existing is not None:
                if existing[0] != encoded:
                    raise ValueError("Installed manifest is immutable, use a new version")
                return manifest
            db.execute("INSERT INTO manifests VALUES (?, ?, ?)", (plugin_id, version, encoded))
            self._event(db, plugin_id, "install", version)
        return manifest

    def enable(self, plugin_id, version):
        with self._connection(write=True) as db:
            return self._activate(db, plugin_id, version, "enable")

    def _activate(self, db, plugin_id, version, action):
        manifest = self._installed(db, plugin_id, version)
        active = self._active(db)
        if active.get(plugin_id) == version:
            return manifest
        active[plugin_id] = version
        self._verify_dependencies(db, active)
        db.execute("INSERT INTO active VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET version=excluded.version",
                   (plugin_id, version))
        self._event(db, plugin_id, action, version)
        return manifest

    def disable(self, plugin_id):
        with self._connection(write=True) as db:
            active = self._active(db)
            if plugin_id not in active:
                raise KeyError("Plugin is unavailable")
            version = active.pop(plugin_id)
            self._verify_dependencies(db, active)
            db.execute("DELETE FROM active WHERE id=?", (plugin_id,))
            self._event(db, plugin_id, "disable", version)

    def upgrade(self, plugin_id, version):
        with self._connection(write=True) as db:
            current = self._active(db).get(plugin_id)
            if not current:
                raise KeyError("Plugin is unavailable")
            self._installed(db, plugin_id, version)
            if tuple(map(int, version.split("."))) <= tuple(map(int, current.split("."))):
                raise ValueError("Upgrade must select a newer installed version")
            return self._activate(db, plugin_id, version, "upgrade")

    def rollback(self, plugin_id):
        with self._connection(write=True) as db:
            current = self._active(db).get(plugin_id)
            if not current:
                raise KeyError("Plugin is unavailable")
            row = db.execute("""SELECT version FROM events
                WHERE id=? AND action IN ('enable','upgrade','rollback') AND version<>?
                ORDER BY seq DESC LIMIT 1""", (plugin_id, current)).fetchone()
            if row is None:
                raise ValueError("There is no previously active plugin version")
            return self._activate(db, plugin_id, row[0], "rollback")

    def get_plugin(self, plugin_id, version=None):
        with self._connection() as db:
            active = self._active(db)
            if plugin_id not in active:
                raise KeyError("Plugin is unavailable")
            manifest = self._installed(db, plugin_id, version or active[plugin_id])
            if any(active.get(dep) != pin for dep, pin in manifest["dependencies"].items()):
                raise KeyError("Plugin version dependencies are unavailable")
            return manifest

    def list_plugins(self):
        with self._connection() as db:
            return [self._installed(db, plugin_id, version)
                    for plugin_id, version in sorted(self._active(db).items())]

    def history(self):
        with self._connection() as db:
            return [{"id": p, "action": a, "version": v, "at_utc": at}
                    for p, a, v, at in db.execute(
                        "SELECT id, action, version, at FROM events ORDER BY seq"
                    )]

    def discover(self, directory):
        """Discover and stage declarative manifests, independently of activation."""
        root = Path(directory)
        found = []
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Discovery directory must be an ordinary directory")
        for candidate in sorted(root.iterdir()):
            path = candidate / "manifest.json"
            if candidate.is_symlink() or not path.is_file():
                continue
            try:
                item = self.install(read_manifest(path))
            except (OSError, ValueError) as exc:
                found.append({"entry": candidate.name, "status": "rejected", "message": str(exc)})
            else:
                found.append({"id": item["id"], "version": item["version"], "status": "installed"})
        return found

    def bootstrap(self, directory):
        """Register bundled manifests on first use; respect operator deactivation."""
        for path in sorted(Path(directory).glob("*/manifest.json")):
            if path.parent.is_symlink():
                continue
            item = read_manifest(path)
            plugin_id, version = item["id"], item["version"]
            with self._connection(write=True) as db:
                existing = db.execute("SELECT 1 FROM manifests WHERE id=? LIMIT 1", (plugin_id,)).fetchone()
                if existing:
                    continue
                db.execute("INSERT INTO manifests VALUES (?, ?, ?)",
                           (plugin_id, version, _encoded(item)))
                self._event(db, plugin_id, "install", version)
                self._activate(db, plugin_id, version, "enable")
