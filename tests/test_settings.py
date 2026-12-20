import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from moments.settings import DEFAULTS, load_settings, normalize_settings, save_settings


class TestSettings(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            self.assertEqual(load_settings(folder), DEFAULTS)
            saved = save_settings(folder, {
                "theme": "charcoal",
                "decode": "software",
                "default_inspector": False,
                "volume": 80,
                "live_preload": False,
            })
            self.assertEqual(load_settings(folder), saved)
            self.assertEqual(saved["theme"], "charcoal")
            self.assertEqual(saved["decode"], "software")
            self.assertFalse(saved["default_inspector"])
            self.assertEqual(saved["volume"], 80)
            self.assertFalse(saved["live_preload"])

    def test_invalid_values_and_corrupt_file(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "settings.json").write_text("{not valid json", encoding="utf8")
            self.assertEqual(load_settings(folder), DEFAULTS)
            cleaned = normalize_settings({
                "theme": "nonexistent",
                "decode": "vulkan",
                "default_inspector": "yes",
                "volume": 999,
                "live_preload": 1,
            })
            self.assertEqual(cleaned["theme"], "sky")
            self.assertEqual(cleaned["decode"], "auto")
            self.assertTrue(cleaned["default_inspector"])
            self.assertEqual(cleaned["volume"], 100)
            self.assertTrue(cleaned["live_preload"])
            self.assertEqual(normalize_settings({"volume": -20})["volume"], 0)
            self.assertEqual(normalize_settings({"volume": True})["volume"], 55)
            (folder / "settings.json").write_text(json.dumps({"theme": "midnight"}), encoding="utf8")
            self.assertEqual(load_settings(folder)["theme"], "midnight")
