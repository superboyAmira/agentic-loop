"""Exercise private policy selection without inspecting a real home directory."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = spec_from_file_location("wb_policy", Path(__file__).resolve().parents[1] / "claude/bin/wb-permissions.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)


class Policy(unittest.TestCase):
    def test_only_three_fields_and_portable_paths(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(module, "crypt", lambda data, encrypt: data):
            root = Path(folder)
            settings, archive = root / "settings", root / "archive"
            settings.write_text(json.dumps({"autoMode": {"environment": [str(root / "work")]},
                                            "permissions": {"allow": ["Agent"], "deny": [], "ask": ["other"]},
                                            "env": {"private": "local"}}))
            with patch.object(Path, "home", return_value=root):
                module.run("save", settings, archive)
                module.run("check", settings, archive)
            saved = json.loads(archive.read_bytes())
            self.assertEqual(set(saved), {"autoMode", "permissions"})
            self.assertEqual(saved["permissions"], {"allow": ["Agent"], "deny": []})
            settings.write_text('{"theme":"custom","permissions":{"ask":["local"]}}')
            with patch.object(Path, "home", return_value=root / "other"):
                module.run("restore", settings, archive)
                module.run("restore", settings, archive)
            result = json.loads(settings.read_text())
            self.assertEqual(result["theme"], "custom")
            self.assertEqual(result["permissions"], {"ask": ["local"], "allow": ["Agent"], "deny": []})
            self.assertEqual(result["autoMode"]["environment"], [str(root / "other/work")])

    def test_invalid_policy_keeps_original(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(module, "crypt", lambda data, encrypt: data):
            settings, archive = Path(folder) / "settings", Path(folder) / "archive"
            settings.write_text('{"keep": true}')
            archive.write_text('{"autoMode":{},"permissions":{"allow":"bad","deny":[]}}')
            with self.assertRaises(ValueError):
                module.run("restore", settings, archive)
            self.assertEqual(settings.read_text(), '{"keep": true}')
