"""The plugin's own switches (settings.py)."""

import json
import tempfile
import unittest
from pathlib import Path

import fake_orca
from orca_afc import settings


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        settings._started.clear()
        self.addCleanup(settings._started.clear)

    def preset(self, name, **values):
        path = self.data / "user" / "1234" / "machine" / (name + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(values, name=name)), encoding="utf-8")

    def test_defaults_without_afc_printers(self):
        self.assertTrue(settings.from_printers("suggest_settings", self.data))
        self.assertFalse(settings.from_printers("filament_ids", self.data))

    def test_start_from_the_afc_builds_printer_settings(self):
        self.preset("U1", printer_agent="afc", afc_filament_ids="1", afc_settings_check="0")
        self.preset("U1 0.6", inherits="U1")
        self.preset("SV08", printer_agent="afc")
        self.preset("Other", printer_agent="moonraker", afc_filament_ids="1")
        # ids on where any AFC printer has them on; the offers stay on unless every AFC printer turned them off
        self.assertTrue(settings.from_printers("filament_ids", self.data))
        self.assertTrue(settings.from_printers("suggest_settings", self.data))
        self.preset("SV08", printer_agent="afc", afc_settings_check="0")
        self.assertFalse(settings.from_printers("suggest_settings", self.data))

    def test_saved_switches_win(self):
        capability = fake_orca.afc_settings(self, filament_ids=True)
        self.assertEqual(settings.current(), {"suggest_settings": True, "filament_ids": True, "print_checks": True})
        self.assertEqual(settings.save({"suggest_settings": False, "print_checks": False, "unknown": True}),
                         {"suggest_settings": False, "filament_ids": True, "print_checks": False})
        self.assertEqual(json.loads(capability.get_config()),
                         {"suggest_settings": False, "filament_ids": True, "print_checks": False})

    def test_save_keeps_the_tabs_other_config(self):
        capability = fake_orca.afc_settings(self, printer_url="http://x")
        settings.save({"filament_ids": True})
        self.assertEqual(json.loads(capability.get_config()),
                         {"printer_url": "http://x", "suggest_settings": True, "filament_ids": True, "print_checks": True})

    def test_afc_build(self):
        fake_orca.build(self, "2.5.3+afc1")
        self.assertTrue(settings.afc_build())
        fake_orca.build(self, "2.5.3")
        self.assertFalse(settings.afc_build())
        fake_orca.orca.version = "2.5.3+afc1"  # read once, then kept
        self.assertFalse(settings.afc_build())

    def test_save_without_the_tab(self):
        settings.attach(None)
        with self.assertRaises(RuntimeError):
            settings.save({"filament_ids": True})


if __name__ == "__main__":
    unittest.main()
