"""Checks of a print sent from official OrcaSlicer (printcheck.py)."""

import unittest

import fake_orca  # noqa: F401  (the orca module the plugin imports)
from orca_afc import printcheck
from orca_afc.protocol import Dryer, Lane, Snapshot, Unit


def plate(grams="", config=""):
    """A file as the printer gets it: filament 1 on T0, filament 2 on T1."""
    return ("T0\nG1 X10 E1\nT1\nG1 X20 E1\n"
            + ("; filament used [g] = %s\n" % grams if grams else "")
            + "; CONFIG_BLOCK_START\n; filament_type = PLA;PETG\n; nozzle_temperature = 210,240\n"
            + "; nozzle_diameter = 0.4,0.4\n" + config + "; CONFIG_BLOCK_END\n")


def snapshot(**changes):
    lanes = [Lane("lane1", "Box", maps=["T0"], material="PLA", weight=300, nozzle_temp=210, prep=True, load=True),
             Lane("lane2", "Box", maps=["T1"], material="PETG", weight=900, nozzle_temp=240, prep=True, load=True),
             Lane("lane3", "Box", maps=["T2"], material="PLA", weight=250, prep=True, load=True)]
    for name, values in changes.items():
        lane = next(lane for lane in lanes if lane.name == name)
        for key, value in values.items():
            setattr(lane, key, value)
    return Snapshot(present=True, lanes=lanes, units=[Unit("Box", lanes=[lane.name for lane in lanes])],
                    filament_backup=False)


class SpoolTest(unittest.TestCase):
    def test_a_spool_that_may_run_out(self):
        self.assertEqual(printcheck.spools(plate("350.4, 20"), snapshot()),
                         ["The spool in T0 may run out during this print: about 300 g of filament is left and the "
                          "print uses about 351 g."])
        self.assertEqual(printcheck.spools(plate("299, 20"), snapshot()), [])

    def test_runout_lanes_count(self):
        self.assertEqual(printcheck.spools(plate("500, 20"), snapshot(lane1={"runout_lane": "lane3"})), [])
        self.assertEqual(printcheck.spools(plate("600, 20"), snapshot(lane1={"runout_lane": "lane3"})),
                         ["The spools in T0, T2 may run out during this print, their runout lanes included: about "
                          "550 g of filament is left and the print uses about 600 g."])
        # ... and those the AMS filament backup links for the print.
        self.assertEqual(printcheck.spools(plate("500, 20"), snapshot(), [("lane1", "lane3")]), [])

    def test_a_spool_with_no_weight_is_not_checked(self):
        self.assertEqual(printcheck.spools(plate("500, 20"), snapshot(lane1={"weight": 0})), [])


class WetTest(unittest.TestCase):
    def test_a_wet_spool(self):
        snap = snapshot()
        self.assertEqual(printcheck.wet(plate(), snap), [])  # a unit without a dryer says nothing
        snap.units[0].dryer = Dryer(humidity=52)
        self.assertEqual(printcheck.wet(plate(), snap),
                         ["T1 holds PETG in a unit at 52% humidity. Dry it before printing for the best results."])
        snap.units[0].dryer.humidity = 40
        self.assertEqual(printcheck.wet(plate(), snap), [])

    def test_limits(self):
        self.assertEqual((printcheck.wet_limit("PA-CF"), printcheck.wet_limit("petg"), printcheck.wet_limit("PLA")),
                         (30, 45, 0))


class TemperatureTest(unittest.TestCase):
    def test_outside_the_spools_temperature(self):
        snap = snapshot(lane1={"nozzle_temp": 195})
        self.assertEqual(printcheck.temperatures(plate(), snap), [])  # 15 C either side of one temperature
        snap = snapshot(lane1={"nozzle_temp": 180})
        self.assertEqual(printcheck.temperatures(plate(), snap),
                         ["The spool in T0 prints at 180 °C, but the file prints it at 210 °C."])
        # Inside the range its preset recommends is fine.
        self.assertEqual(printcheck.temperatures(plate(), snap, lambda lane: (190, 230)), [])


class ToolheadTest(unittest.TestCase):
    PARTS = [{"diameter": 0.4, "type": "brass"}, {"diameter": 0.6, "type": ""}]

    def test_no_toolheads_known(self):
        self.assertEqual(printcheck.toolheads(plate(), []), [])

    def test_a_missing_toolhead(self):
        self.assertEqual(printcheck.toolheads(plate(), self.PARTS[:1]),
                         ["The file prints with extruder 2, but the printer has only 1 toolhead."])

    def test_another_nozzle(self):
        self.assertEqual(printcheck.toolheads(plate(), self.PARTS),
                         ["Extruder 2 has a 0.6 mm nozzle on the printer, but the file was sliced for a 0.4 mm nozzle."])

    def test_a_filled_filament_on_a_soft_nozzle(self):
        text = plate().replace("PLA;PETG", "PLA-CF;PETG")
        self.assertIn("PLA-CF may wear the nozzle of extruder 1, which Printer Parts says is Brass.",
                      printcheck.toolheads(text, self.PARTS))

    def test_the_toolheads_the_file_was_sliced_for(self):
        text = plate(config="; filament_toolhead = 0,0\n")
        self.assertEqual(printcheck.toolheads(text, self.PARTS[:1]), [])


class PresetTest(unittest.TestCase):
    def test_another_preset(self):
        text = plate(config="; printer_settings_id = Voron 0.4\n")
        self.assertEqual(printcheck.other_preset(text, ["Voron 0.4", "Voron 0.6"]), [])
        self.assertEqual(printcheck.other_preset(text, []), [])
        self.assertEqual(printcheck.other_preset(text, ["U1"]),
                         ['This plate was sliced with the printer preset "Voron 0.4", but the printer is set up in '
                          '"U1". Its start G-code and settings may not suit this printer.'])


class WarningsTest(unittest.TestCase):
    def test_all_of_them(self):
        snap = snapshot()
        snap.units[0].dryer = Dryer(humidity=52)
        out = printcheck.warnings(plate("350, 20", "; printer_settings_id = Voron\n"), snap, [], ["U1"])
        self.assertEqual([line.split(" ")[0] for line in out], ["This", "The", "T1"])

    def test_no_afc(self):
        self.assertEqual(printcheck.warnings(plate("350, 20"), None, [], []), [])


if __name__ == "__main__":
    unittest.main()
