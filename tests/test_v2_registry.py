import copy
import json
import tempfile
from pathlib import Path
import unittest

from cost_workbench_v2.registry import PluginRegistry, validate_manifest


def manifest(plugin_id="base", version="1.0.0", dependencies=None):
    return {"id": plugin_id, "version": version, "engine_api": 1, "schema_version": 1,
            "name": "test", "description": "operator-reviewed test plugin",
            "domains": ["services"], "dependencies": dependencies or {},
            "mapping": {"adapter": "mapped_csv", "input_file": "ledger",
                        "schema": {}, "allow_user_schema": True}}


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.registry = PluginRegistry(self.root / "state")

    def test_lifecycle_is_persistent_and_protects_immutable_versions(self):
        for version in ("1.0.0", "1.1.0"):
            self.registry.install(manifest(version=version))
        self.assertEqual(self.registry.list_plugins(), [])
        self.registry.enable("base", "1.0.0")
        self.registry.upgrade("base", "1.1.0")
        with self.assertRaises(ValueError):
            self.registry.upgrade("base", "1.0.0")
        old = self.registry.get_plugin("base", "1.0.0")
        with self.assertRaises(ValueError):
            self.registry.install({**old, "name": "changed"})
        self.registry.rollback("base")
        reopened = PluginRegistry(self.root / "state")
        self.assertEqual(reopened.get_plugin("base"), old)
        reopened.disable("base")
        with self.assertRaises(KeyError):
            reopened.get_plugin("base", "1.0.0")
        self.assertEqual([row["action"] for row in reopened.history()],
                         ["install", "install", "enable", "upgrade", "rollback", "disable"])

    def test_activation_dependencies_are_checked_as_one_transaction(self):
        self.registry.install(manifest())
        self.registry.install(manifest("base", "2.0.0"))
        self.registry.install(manifest("dependent", dependencies={"base": "1.0.0"}))
        with self.assertRaises(ValueError):
            self.registry.enable("dependent", "1.0.0")
        self.registry.enable("base", "1.0.0")
        self.registry.enable("dependent", "1.0.0")
        with self.assertRaises(ValueError):
            self.registry.disable("base")
        with self.assertRaises(ValueError):
            self.registry.upgrade("base", "2.0.0")
        self.assertEqual(self.registry.get_plugin("base")["version"], "1.0.0")
        self.registry.disable("dependent")
        self.registry.upgrade("base", "2.0.0")
        self.assertEqual(self.registry.get_plugin("base")["version"], "2.0.0")

    def test_discovery_rejects_one_plugin_and_stages_remaining(self):
        for name, item in (("good", manifest()), ("bad", {**manifest(), "engine_api": 2})):
            folder = self.root / "inbox" / name
            folder.mkdir(parents=True)
            (folder / "manifest.json").write_text(json.dumps(item), encoding="utf-8")
            (folder / "entry.py").write_text("raise RuntimeError('never import')", encoding="utf-8")
        candidates = self.registry.discover(self.root / "inbox")
        self.assertEqual({row["status"] for row in candidates}, {"rejected", "installed"})
        self.assertEqual(self.registry.list_plugins(), [])
        self.registry.enable("base", "1.0.0")

    def test_bootstrap_does_not_override_explicit_deactivation(self):
        folder = self.root / "bundled" / "base"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(manifest()), encoding="utf-8")
        self.registry.bootstrap(folder.parent)
        self.registry.disable("base")
        self.registry.bootstrap(folder.parent)
        self.assertEqual(self.registry.list_plugins(), [])

    def test_manifest_rejects_wrong_object_types_and_execution(self):
        for update in ({"schema_version": True}, {"id": "../path"}, {"version": "v2"},
                       {"entrypoint": "payload.py"},
                       {"mapping": {"adapter": "python", "schema": {}}}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_manifest({**copy.deepcopy(manifest()), **update})
