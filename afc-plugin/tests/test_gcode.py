"""The AFC rewrite of a sliced file: T numbers, lane-change purges, spool PA."""

import math
import unittest

import fake_orca  # noqa: F401  (puts afc-plugin/ on sys.path)
from orca_afc import gcode as g
from orca_afc.protocol import Lane, Snapshot, Switch, SwitchInlet, SwitchOutlet

# Three filaments; the flush table holds one 3x3 block (one nozzle) or two (two nozzles).
FLUSH_ONE = [0, 100, 200,
             110, 0, 210,
             120, 130, 0]


def config_block(flavor="klipper", semm="0", flush=FLUSH_ONE, nozzles="0.4", adaptive="0,0,0",
                 diameters="1.75,1.75,2.85", extra=""):
    return ("; CONFIG_BLOCK_START\n"
            "; adaptive_pressure_advance = %s\n"
            "; filament_colour = #FF0000;#00FF00;#0000FF\n"
            "; filament_diameter = %s\n"
            "; flush_volumes_matrix = %s\n"
            "; gcode_flavor = %s\n"
            "; nozzle_diameter = %s\n"
            "; single_extruder_multi_material = %s\n"
            "%s"
            "; CONFIG_BLOCK_END\n") % (adaptive, diameters, ",".join(str(v) for v in flush), flavor, nozzles, semm, extra)


# "Purge in prime tower" with a "Toolhead each lane feeds" list, sliced with filaments 0 and 1 on toolhead 0.
TOWER = ("; enable_prime_tower = 1\n; purge_in_prime_tower = 1\n; lane_feeds = 1,1\n"
         "; wipe_tower_type = type2\n; filament_toolhead = 0,0,1\n")


def tower_change(tool):
    return "; CP TOOLCHANGE START\nG1 X10\nT%d\nG1 X20\n; CP TOOLCHANGE END\n" % tool


def area(d):
    return math.pi / 4 * d * d


def purge(text, line_no):
    line = text.splitlines()[line_no]
    if "PURGE_LENGTH=" not in line:
        return None
    return float(line.split("PURGE_LENGTH=")[1].split()[0])


class ConfigTest(unittest.TestCase):
    def test_reads_the_block(self):
        settings = g.FileSettings.from_config(g.read_config_block("G28\n" + config_block()))
        self.assertTrue(settings.klipper)
        self.assertFalse(settings.single_extruder_mm)
        self.assertTrue(settings.purges)
        self.assertEqual(settings.filaments, 3)
        self.assertEqual(settings.diameters, [1.75, 1.75, 2.85])
        self.assertEqual(settings.flush_volume(0, 0, 1), 100)
        self.assertEqual(settings.flush_volume(0, 2, 1), 130)
        self.assertEqual(settings.flush_volume(0, 1, 5), 0)
        self.assertFalse(settings.tower_flushes)

    def test_flush_multiplier_per_nozzle(self):
        settings = g.FileSettings.from_config(g.read_config_block(
            config_block(nozzles="0.4,0.4", extra="; flush_multiplier = 1.5,0.5\n")))
        self.assertEqual(settings.flush_volume(0, 0, 1), 150)
        self.assertEqual(settings.flush_volume(1, 0, 1), 50)

    def test_tower_flushes(self):
        settings = g.FileSettings.from_config(g.read_config_block(config_block(extra=TOWER)))
        self.assertTrue(settings.tower_flushes)
        self.assertEqual(settings.sliced_toolheads, [0, 0, 1])
        for off in ("; purge_in_prime_tower = 0\n", "; lane_feeds = \n",
                    "; enable_prime_tower = 0\n", "; wipe_tower_type = type1\n"):
            # A later key in the block wins, as it would on reading the block.
            settings = g.FileSettings.from_config(g.read_config_block(config_block(extra=TOWER + off)))
            self.assertFalse(settings.tower_flushes, off)

    def test_one_block_per_nozzle(self):
        settings = g.FileSettings.from_config(g.read_config_block(
            config_block(flush=FLUSH_ONE + [v * 2 for v in FLUSH_ONE], nozzles="0.4,0.4")))
        self.assertEqual(settings.nozzles, 2)
        self.assertEqual(settings.flush_volume(0, 0, 1), 100)
        self.assertEqual(settings.flush_volume(1, 0, 1), 200)
        # A toolhead past the table's blocks uses the last one.
        self.assertEqual(settings.flush_volume(3, 0, 1), 200)

    def test_no_block(self):
        self.assertEqual(g.read_config_block("G28\nT0\n"), {})
        self.assertFalse(g.FileSettings.from_config({}).klipper)

    def test_prime_volume(self):
        def read(extra):
            return g.FileSettings.from_config(g.read_config_block(config_block(extra=extra))).prime_volume

        self.assertEqual(read("; prime_volume = 45\n"), 45)
        self.assertEqual(read(""), 0)
        self.assertEqual(read("; prime_volume = -3\n"), 0)
        self.assertEqual(read("; prime_volume = x\n"), 0)


class PurgeTest(unittest.TestCase):
    def run_file(self, body, plan, **config):
        text = body + config_block(**config)
        return g.transform(text, plan).text

    def test_lane_change_on_one_toolhead(self):
        plan = g.Plan(toolheads={0: 0, 1: 0, 2: 1})
        out = self.run_file("T0\nG1 X1\nT1\nG1 X2\nT2\nG1 X3\nT0\n", plan)
        self.assertIsNone(purge(out, 0))           # the first lane toolhead 0 loads
        self.assertAlmostEqual(purge(out, 2), round(100 / area(1.75), 1))
        self.assertIsNone(purge(out, 4))           # the first lane toolhead 1 loads
        self.assertAlmostEqual(purge(out, 6), round(110 / area(1.75), 1))  # back from T1 on toolhead 0

    def test_toolhead_switch_holding_its_filament(self):
        plan = g.Plan(toolheads={0: 0, 2: 1})
        out = self.run_file("T0\nT2\nT0\nT2\n", plan)
        self.assertNotIn("PURGE_LENGTH", out)

    def test_u1_purges_a_fifth(self):
        # A U1 forms tips instead of cutting, so a lane change purges a fifth of the table's 100 mm³.
        out = self.run_file("T0\nT1\n", g.Plan(toolheads={0: 0, 1: 0}), extra="; printer_model = Snapmaker U1\n")
        self.assertAlmostEqual(purge(out, 1), round(20 / area(1.75), 1))

    def test_uses_the_new_filaments_diameter(self):
        out = self.run_file("T0\nT2\n", g.Plan(toolheads={0: 0, 2: 0}))
        self.assertAlmostEqual(purge(out, 1), round(200 / area(2.85), 1))

    def test_replaces_a_purge_the_file_had(self):
        out = self.run_file("T0\nT1 PURGE_LENGTH=99 ; change\n", g.Plan(toolheads={0: 0, 1: 0}))
        self.assertEqual(out.splitlines()[1], "T1 PURGE_LENGTH=%s ; change" % g._format(100 / area(1.75), 1))

    def test_unknown_toolhead_keeps_the_line(self):
        out = self.run_file("T0\nT1 PURGE_LENGTH=99\n", g.Plan(toolheads={0: 0}))
        self.assertEqual(out.splitlines()[1], "T1 PURGE_LENGTH=99")

    def test_tower_flushed_lane_change(self):
        out = self.run_file("T0\n" + tower_change(1) + tower_change(2) + tower_change(0), g.Plan(toolheads={0: 0, 1: 0, 2: 1}),
                            extra=TOWER)
        self.assertNotIn("PURGE_LENGTH", out)  # 0 -> 1 on toolhead 0 was flushed on the tower, as was 1 -> 0

    def test_tower_lane_change_the_mapping_moved(self):
        # Sliced with filament 2 on toolhead 1, the print dialog put it on toolhead 0's lanes.
        out = self.run_file("T0\n" + tower_change(2), g.Plan(toolheads={0: 0, 2: 0}), extra=TOWER)
        self.assertAlmostEqual(purge(out, 3), round(200 / area(2.85), 1))

    def test_tower_switch_the_mapping_made_a_lane_change(self):
        # Sliced on two toolheads, the tower only primed; the mapping put both on toolhead 0.
        out = self.run_file("T0\n" + tower_change(1), g.Plan(toolheads={0: 0, 1: 0}),
                            extra=TOWER.replace("filament_toolhead = 0,0,1", "filament_toolhead = 0,1,1"))
        self.assertAlmostEqual(purge(out, 3), round(100 / area(1.75), 1))

    def test_lane_change_off_the_tower_still_purges(self):
        out = self.run_file("T0\nT1\n", g.Plan(toolheads={0: 0, 1: 0}), extra=TOWER)
        self.assertAlmostEqual(purge(out, 1), round(100 / area(1.75), 1))

    PRIME = "; prime_volume = 45\n"
    INLET = (0, "A")

    def test_a_lane_its_inlet_took_out_primes_when_it_comes_back(self):
        # Both lanes behind one switch inlet, a toolhead each: each load takes the other lane out.
        plan = g.Plan(toolheads={0: 4, 1: 5}, inlets={0: self.INLET, 1: self.INLET})
        out = self.run_file("T0\nT1\nT0\nT1\n", plan, extra=self.PRIME)
        self.assertIsNone(purge(out, 0))  # the first lane each toolhead loads
        self.assertIsNone(purge(out, 1))
        self.assertAlmostEqual(purge(out, 2), round(45 / area(1.75), 1))
        self.assertAlmostEqual(purge(out, 3), round(45 / area(1.75), 1))
        # A file that names no prime volume leaves the length to AFC.
        self.assertNotIn("PURGE_LENGTH", self.run_file("T0\nT1\nT0\nT1\n", plan))

    def test_lanes_behind_an_inlet_each_stay_loaded(self):
        plan = g.Plan(toolheads={0: 4, 1: 5}, inlets={0: (0, "A"), 1: (0, "B")})
        self.assertNotIn("PURGE_LENGTH", self.run_file("T0\nT1\nT0\nT1\n", plan, extra=self.PRIME))
        # As do lanes on no switch.
        self.assertNotIn("PURGE_LENGTH", self.run_file("T0\nT1\nT0\nT1\n", g.Plan(toolheads={0: 4, 1: 5}), extra=self.PRIME))

    def test_lanes_of_one_inlet_on_one_toolhead_flush(self):
        plan = g.Plan(toolheads={0: 4, 1: 4}, inlets={0: self.INLET, 1: self.INLET})
        out = self.run_file("T0\nT1\nT0\n", plan, extra=self.PRIME)
        self.assertAlmostEqual(purge(out, 1), round(100 / area(1.75), 1))
        self.assertAlmostEqual(purge(out, 2), round(110 / area(1.75), 1))

    def test_a_lane_taken_out_flushes_what_its_toolhead_printed_since(self):
        # Filament 2, on no switch, prints on filament 0's toolhead while 0 is out.
        plan = g.Plan(toolheads={0: 4, 1: 5, 2: 4}, inlets={0: self.INLET, 1: self.INLET})
        out = self.run_file("T0\nT1\nT2\nT0\nT1\nT0\n", plan, extra=self.PRIME)
        self.assertAlmostEqual(purge(out, 2), round(200 / area(2.85), 1))  # 0 -> 2
        self.assertAlmostEqual(purge(out, 3), round(120 / area(1.75), 1))  # 2 -> 0, which takes 1 out
        self.assertAlmostEqual(purge(out, 4), round(45 / area(1.75), 1))   # 1 back in its own nozzle
        self.assertAlmostEqual(purge(out, 5), round(45 / area(1.75), 1))

    def test_a_lane_replaced_in_its_toolhead_frees_its_inlet(self):
        # Filament 2 replaces 0 in toolhead 4, so 1 loads through the inlet without taking anything out.
        plan = g.Plan(toolheads={0: 4, 1: 5, 2: 4}, inlets={0: self.INLET, 1: self.INLET})
        out = self.run_file("T1\nT0\nT2\nT1\nT2\n", plan, extra=self.PRIME)
        self.assertIsNone(purge(out, 1))                                   # toolhead 4's first lane; 1 is out
        self.assertAlmostEqual(purge(out, 2), round(200 / area(2.85), 1))  # 0 -> 2
        self.assertAlmostEqual(purge(out, 3), round(45 / area(1.75), 1))   # 1 back
        self.assertIsNone(purge(out, 4))                                   # 2 was never taken out

    def test_a_lane_that_comes_back_on_the_tower_primes_too(self):
        # AFC loads it there as anywhere, and a T line with no length gets AFC's default purge.
        plan = g.Plan(toolheads={0: 0, 2: 1}, inlets={0: self.INLET, 2: self.INLET})
        out = self.run_file("T0\n" + tower_change(2) + tower_change(0) + tower_change(2), plan, extra=TOWER + self.PRIME)
        self.assertIsNone(purge(out, 0))  # the first lane each toolhead loads
        self.assertIsNone(purge(out, 3))
        self.assertAlmostEqual(purge(out, 8), round(45 / area(1.75), 1))
        self.assertAlmostEqual(purge(out, 13), round(45 / area(2.85), 1))
        # The same with the tower only priming ("Purge in prime tower" off).
        tower = TOWER.replace("purge_in_prime_tower = 1", "purge_in_prime_tower = 0")
        out = self.run_file("T0\n" + tower_change(2) + tower_change(0) + tower_change(2), plan, extra=tower + self.PRIME)
        self.assertEqual([purge(out, n) for n in (0, 3, 8, 13)],
                         [None, None, round(45 / area(1.75), 1), round(45 / area(2.85), 1)])
        # And off the tower.
        out = self.run_file("T0\n" + tower_change(2) + "T0\n", plan, extra=TOWER + self.PRIME)
        self.assertAlmostEqual(purge(out, 6), round(45 / area(1.75), 1))

    def test_tower_flushes_with_single_extruder_mm(self):
        out = self.run_file("T0\nT1\n", g.Plan(toolheads={0: 0, 1: 0}), semm="1")
        self.assertNotIn("PURGE_LENGTH", out)

    def test_other_flavors_unchanged(self):
        text = "T0\nT1\n" + config_block(flavor="marlin2")
        self.assertEqual(g.transform(text, g.Plan(tools={0: 3}, toolheads={0: 0, 1: 0})).text, text)

    def test_other_lines_unchanged(self):
        body = "TIMELAPSE_TAKE_FRAME\nT0\n; T1 in a comment\nT12345\nTURN_OFF_HEATERS\n"
        out = self.run_file(body, g.Plan(toolheads={0: 0, 1: 0}))
        self.assertTrue(out.startswith(body))

    def test_keeps_windows_line_ends(self):
        out = g.transform("T0\r\nT1\r\n" + config_block(), g.Plan(toolheads={0: 0, 1: 0})).text
        self.assertTrue(out.startswith("T0\r\nT1 PURGE_LENGTH="))
        self.assertTrue(out.splitlines(keepends=True)[1].endswith("\r\n"))


NOTE = "; AFC retraction: RETRACT=5.000 UNRETRACT=0.000\n"


class RetractionTest(unittest.TestCase):
    """The file's toolchange retraction goes on a T line only for an AFC that evens it out."""

    EVENS = g.Plan(retraction=True)

    def run_file(self, body, plan):
        text = body + config_block()
        result = g.transform(text, plan)
        self.assertTrue(result.text.endswith(config_block()))
        return result.text[:-len(config_block())], result

    def test_an_afc_that_evens_it_out_gets_both_lengths(self):
        out, result = self.run_file("T0\nG1 X1\n" + NOTE + "T1\nG1 X2\n", self.EVENS)
        self.assertEqual(out, "T0\nG1 X1\n" + NOTE + "T1 RETRACT=5.000 UNRETRACT=0.000\nG1 X2\n")
        self.assertEqual(result.retractions, 1)
        self.assertEqual(result.summary(), "2 tool changes, 0 lane-change purges, 0 spool PA settings, "
                                           "1 changes with the file's retraction")

    def test_any_other_afc_gets_the_t_line_as_sliced(self):
        body = "T0\nG1 X1\n" + NOTE + "T1\nG1 X2\n"
        out, result = self.run_file(body, g.Plan())
        self.assertEqual(out, body)
        self.assertEqual(result.retractions, 0)
        self.assertEqual(result.summary(), "2 tool changes, 0 lane-change purges, 0 spool PA settings")

    def test_an_earlier_pass_is_replaced_or_taken_off(self):
        body = NOTE + "T1 RETRACT=1 UNRETRACT=2 ; change\n"
        self.assertEqual(self.run_file(body, self.EVENS)[0], NOTE + "T1 RETRACT=5.000 UNRETRACT=0.000 ; change\n")
        self.assertEqual(self.run_file(body, g.Plan())[0], NOTE + "T1 ; change\n")

    def test_a_line_without_a_note_keeps_what_it_has(self):
        body = "T1 RETRACT=1 UNRETRACT=2\n"
        self.assertEqual(self.run_file(body, self.EVENS)[0], body)
        self.assertEqual(self.run_file(body, g.Plan())[0], body)

    def test_a_note_is_for_the_line_right_after_it(self):
        for between in ("G1 X1\n", "\n", "; another comment\n"):
            body = NOTE + between + "T1\n"
            out, result = self.run_file(body, self.EVENS)
            self.assertEqual(out, body, between)
            self.assertEqual(result.retractions, 0, between)

    def test_only_a_note_with_two_lengths_counts(self):
        for note in ("; AFC retraction: RETRACT=x UNRETRACT=0.000\n", "; AFC retraction: RETRACT=5.000\n",
                     "; AFC retraction: RETRACT=-5 UNRETRACT=0\n", ";AFC retraction: RETRACT=5 UNRETRACT=0\n"):
            body = note + "T1 RETRACT=1 UNRETRACT=2\n"
            self.assertEqual(self.run_file(body, self.EVENS)[0], body, note)

    def test_a_comment_on_the_line_is_left_alone(self):
        body = NOTE + "T1 ; RETRACT=9 as sliced\n"
        self.assertEqual(self.run_file(body, g.Plan())[0], body)
        self.assertEqual(self.run_file(body, self.EVENS)[0],
                         NOTE + "T1 RETRACT=5.000 UNRETRACT=0.000 ; RETRACT=9 as sliced\n")

    def test_beside_a_purge_and_a_renumbered_tool(self):
        plan = g.Plan(tools={1: 3}, toolheads={0: 0, 1: 0}, retraction=True)
        out, result = self.run_file("T0\n" + NOTE + "T1\n", plan)
        length = g._format(100 / area(1.75), 1)
        self.assertEqual(out.splitlines()[2], "T3 PURGE_LENGTH=%s RETRACT=5.000 UNRETRACT=0.000" % length)
        self.assertEqual((result.purges, result.retractions), (1, 1))

    def test_a_file_with_windows_line_ends(self):
        text = ("T0\r\n" + NOTE.replace("\n", "\r\n") + "T1\r\n" + config_block().replace("\n", "\r\n"))
        out = g.transform(text, self.EVENS).text
        self.assertIn("\r\nT1 RETRACT=5.000 UNRETRACT=0.000\r\n", out)

    def test_a_second_pass_changes_nothing_more(self):
        once = g.transform("T0\n" + NOTE + "T1\n" + config_block(), self.EVENS).text
        self.assertEqual(g.transform(once, self.EVENS).text, once)

    def test_a_note_among_the_files_settings_is_not_one(self):
        text = "T0\n" + config_block(extra=NOTE) + "T1 RETRACT=1 UNRETRACT=2\n"
        self.assertEqual(g.transform(text, self.EVENS).text, text)


class ResonanceCheckTest(unittest.TestCase):
    def test_names_the_toolheads_on_the_start_line(self):
        text = "G28\nPRINT_START TOOL=4 BED_TEMP=60 ; start\nT4\n"
        self.assertEqual(g.set_resonance_check(text, {4, 0}),
                         "G28\nPRINT_START RESONANCE_CHECK=0,4 TOOL=4 BED_TEMP=60 ; start\nT4\n")

    def test_takes_the_place_of_an_earlier_prints(self):
        text = "PRINT_START RESONANCE_CHECK=0,4 TOOL=4\r\nT4\r\n"
        self.assertEqual(g.set_resonance_check(text, {2}), "PRINT_START RESONANCE_CHECK=2 TOOL=4\r\nT4\r\n")
        self.assertEqual(g.set_resonance_check(text, ()), "PRINT_START TOOL=4\r\nT4\r\n")

    def test_a_file_without_a_start_line_is_as_it_was(self):
        self.assertEqual(g.set_resonance_check("G28\nT0\n", {0}), "G28\nT0\n")


class TimelapseTest(unittest.TestCase):
    def test_a_frame_before_each_layer_change(self):
        text = "PRINT_START\n;LAYER_CHANGE\n;Z:0.2\nG1 X1\n;LAYER_CHANGE\n;Z:0.4\nG1 X2\n"
        self.assertEqual(g.add_timelapse_frames(text),
                         "PRINT_START\nTIMELAPSE_TAKE_FRAME\n;LAYER_CHANGE\n;Z:0.2\nG1 X1\n"
                         "TIMELAPSE_TAKE_FRAME\n;LAYER_CHANGE\n;Z:0.4\nG1 X2\n")

    def test_a_file_that_takes_its_own_frames(self):
        text = ";LAYER_CHANGE\n;Z:0.2\ntimelapse_take_frame\nG1 X1\n"
        self.assertEqual(g.add_timelapse_frames(text), text)

    def test_keeps_windows_line_ends(self):
        self.assertEqual(g.add_timelapse_frames("G1 X1\r\n;LAYER_CHANGE\r\n"),
                         "G1 X1\r\nTIMELAPSE_TAKE_FRAME\r\n;LAYER_CHANGE\r\n")


class RenumberTest(unittest.TestCase):
    def test_snapmaker_preextrude_follows_the_t_line(self):
        # The printer runs T<INDEX> for it; left at the file's number, that is another lane.
        body = "T0\nT2\nSM_PRINT_PREEXTRUDE_FILAMENT INDEX=2 ; first use\nT1\nSM_PRINT_PREEXTRUDE_FILAMENT INDEX=1\n"
        plan = g.Plan(tools={0: 0, 1: 1, 2: 5}, toolheads={0: 1, 1: 2, 2: 0})
        lines = g.transform(body + config_block(), plan).text.splitlines()
        self.assertEqual(lines[2], "SM_PRINT_PREEXTRUDE_FILAMENT INDEX=5 ; first use")
        self.assertEqual(lines[4], "SM_PRINT_PREEXTRUDE_FILAMENT INDEX=1")

    def test_tool_numbers_follow_the_mapping(self):
        body = ("M104 T0 S210\nM109 S220 T1 ; wait\nM104 A1 T1 S200\n"
                "PRINT_START TOOL=0 INITIAL_TOOL=0 T0_TEMP=210 T1_TEMP=220 BED=60\n"
                "T0\nT1\nT0\n")
        plan = g.Plan(tools={0: 4, 1: 2}, toolheads={0: 0, 1: 0})
        lines = g.transform(body + config_block(), plan).text.splitlines()
        self.assertEqual(lines[0], "M104 T4 S210")
        self.assertEqual(lines[1], "M109 S220 T2 ; wait")
        self.assertEqual(lines[2], "M104 A1 T1 S200")  # a Snapmaker extruder number stays
        self.assertEqual(lines[3], "PRINT_START TOOL=4 INITIAL_TOOL=4 T4_TEMP=210 T2_TEMP=220 BED=60")
        self.assertEqual(lines[4], "T4")
        # The purge is the file's filament 0 -> 1, whatever T numbers they print as.
        self.assertEqual(lines[5], "T2 PURGE_LENGTH=%s" % g._format(100 / area(1.75), 1))
        self.assertTrue(lines[6].startswith("T4 PURGE_LENGTH="))

    def test_unmapped_filaments_keep_their_number(self):
        lines = g.transform("T0\nT2\n" + config_block(), g.Plan(tools={1: 5})).text.splitlines()
        self.assertEqual(lines[:2], ["T0", "T2"])

    def test_a_renumbered_file_says_which_tool_prints_each_filament(self):
        text = g.transform("T0\nT1\n" + config_block(), g.Plan(tools={0: 4, 1: 2})).text
        self.assertIn("\n; AFC filament tools = 4,2,2\n; CONFIG_BLOCK_START\n", text)
        self.assertEqual(g.printed_tools(text), {0: 4, 1: 2, 2: 2})

    def test_the_tools_a_file_prints_with(self):
        text = g.transform("T0\nT1\n; filament used [mm] = 0.00, 120.50, 3.20\n" + config_block(),
                           g.Plan(tools={0: 4, 1: 2, 2: 6})).text
        self.assertEqual(g.tools_printed(text), [2, 6])  # filament 0 has no length
        self.assertEqual(g.tools_printed("T3\nT1\nT3\n"), [1, 3])

    def test_what_each_tool_prints(self):
        # Two filaments on one T number add up.
        text = g.transform("T0\nT1\n; filament used [mm] = 0.00, 120.50, 3.20\n"
                           "; filament used [g] = 0.00, 2.40, 0.10\n" + config_block(),
                           g.Plan(tools={0: 4, 1: 2, 2: 2})).text
        self.assertEqual(g.tool_usage(text), {2: [2.5, 123.7]})
        self.assertEqual(g.tool_usage("T0\n"), {})

    def test_renumbered_again_for_other_tools(self):
        # A file already on the printer, printing filaments 0 and 1 as T4 and T2, goes to T0 and T4.
        body = "PRINT_START TOOL=4\nT4\nG1 X1 E1\nT2\nG1 X2 E1\n"
        stored = body + "; AFC filament tools = 4,2,2\n" + config_block()
        plan = g.Plan(tools={1: 4}, toolheads={0: 0, 1: 0})
        text = g.transform(stored, plan).text
        lines = text.splitlines()
        self.assertEqual(lines[:2], ["PRINT_START TOOL=0", "T0"])
        # Still the file's filament 0 -> 1 purge.
        self.assertEqual(lines[3], "T4 PURGE_LENGTH=%s" % g._format(100 / area(1.75), 1))
        self.assertEqual(g.printed_tools(text), {0: 0, 1: 4, 2: 2})
        self.assertEqual(text.count("; AFC filament tools"), 1)

    def test_renumbered_again_a_shared_number_follows_the_printed_filament(self):
        # Filament 2 was sent as T1, which unused filament 1 also held; now filament 2 goes to T4.
        stored = ("PRINT_START TOOL=1\nT1\nG1 X1 E1\n; filament used [mm] = 0.00, 0.00, 50.00\n"
                  "; AFC filament tools = 0,1,1\n" + config_block())
        text = g.transform(stored, g.Plan(tools={2: 4}, toolheads={2: 0})).text
        self.assertEqual(text.splitlines()[:2], ["PRINT_START TOOL=4", "T4"])
        self.assertEqual(g.printed_tools(text), {0: 0, 1: 1, 2: 4})

    def test_remapped_onto_two_toolheads_the_old_purge_goes(self):
        # Printed before with both filaments on toolhead 0's lanes, now on two toolheads: a tool change.
        stored = "T4\nT2 PURGE_LENGTH=41.6\nT4 PURGE_LENGTH=45.7\n; AFC filament tools = 4,2,2\n" + config_block()
        text = g.transform(stored, g.Plan(tools={0: 4, 1: 6}, toolheads={0: 0, 1: 1})).text
        self.assertEqual(text.splitlines()[:3], ["T4", "T6", "T4"])

    def test_back_on_its_own_numbers_the_file_drops_the_line(self):
        stored = "T4\n; AFC filament tools = 4,1,2\n" + config_block()
        text = g.transform(stored, g.Plan()).text
        self.assertEqual(text.splitlines()[0], "T0")
        self.assertNotIn("AFC filament tools", text)


class PressureAdvanceTest(unittest.TestCase):
    def test_spool_k_after_its_tool_change(self):
        body = ("SET_PRESSURE_ADVANCE ADVANCE=0.05\nT0\nSET_PRESSURE_ADVANCE ADVANCE=0.04; Override pressure advance value\n"
                "T1\nSET_PRESSURE_ADVANCE ADVANCE=0.04; Override pressure advance value\n"
                "SET_PRESSURE_ADVANCE ADVANCE=0.03 EXTRUDER=extruder1\n")
        result = g.transform(body + config_block(), g.Plan(flow_k={1: 0.0223}))
        lines = result.text.splitlines()
        self.assertEqual(lines[0], "SET_PRESSURE_ADVANCE ADVANCE=0.05")       # before any tool change
        self.assertEqual(lines[2], "SET_PRESSURE_ADVANCE ADVANCE=0.04; Override pressure advance value")  # T0 has no K
        self.assertEqual(lines[3], "T1")
        self.assertEqual(lines[4], "SET_PRESSURE_ADVANCE ADVANCE=0.0223 ; AFC spool flow K")
        self.assertEqual(lines[5], "SET_PRESSURE_ADVANCE ADVANCE=0.0223; Override pressure advance value")
        self.assertEqual(lines[6], "SET_PRESSURE_ADVANCE ADVANCE=0.03 EXTRUDER=extruder1")  # another extruder's
        self.assertEqual(result.pressure_advance, 1)

    def test_a_second_pass_keeps_one_spool_k(self):
        # The agent rewrites files the AFC G-code step may already have rewritten.
        text = "T1\nG1 X1 E1\n" + config_block()
        once = g.transform(text, g.Plan(flow_k={1: 0.0223})).text
        twice = g.transform(once, g.Plan(flow_k={1: 0.025})).text
        self.assertEqual(twice.splitlines()[:3], ["T1", "SET_PRESSURE_ADVANCE ADVANCE=0.025 ; AFC spool flow K",
                                                  "G1 X1 E1"])

    def test_adaptive_pressure_advance_stays(self):
        body = "T1\nSET_PRESSURE_ADVANCE ADVANCE=0.04\n"
        out = g.transform(body + config_block(adaptive="0,1,0"), g.Plan(flow_k={1: 0.02})).text
        self.assertTrue(out.startswith(body))


def snapshot():
    def lane(name, tool, extruder, k=-1.0):
        return Lane(name=name, maps=["T%d" % tool], extruder_index=extruder, flow_k=k)
    return Snapshot(present=True, lanes=[lane("lane1", 0, 0, 0.03), lane("lane2", 1, 0), lane("lane5", 4, 1, 0.05)])


class PlanTest(unittest.TestCase):
    def test_from_afc(self):
        plan = g.plan_for(snapshot(), 3)
        self.assertEqual(plan.tools, {})
        self.assertEqual(plan.toolheads, {0: 0, 1: 0})  # nothing on T2
        self.assertEqual(plan.flow_k, {0: 0.03})

    def test_mapped_in_the_print_dialog(self):
        plan = g.plan_for(snapshot(), 3, {0: 4, 1: 1, 2: 0})
        self.assertEqual(plan.tools, {0: 4, 2: 0})
        self.assertEqual(plan.toolheads, {0: 1, 1: 0, 2: 0})
        self.assertEqual(plan.flow_k, {0: 0.05, 2: 0.03})

    def test_an_afc_that_evens_out_toolchange_retraction(self):
        self.assertFalse(g.plan_for(snapshot(), 3).retraction)
        evens = snapshot()
        evens.toolchange_retraction = True
        self.assertTrue(g.plan_for(evens, 3).retraction)
        # A printer that did not answer evens out nothing, whatever an earlier read said.
        evens.present = False
        self.assertFalse(g.plan_for(evens, 3).retraction)
        self.assertFalse(g.plan_for(None, 3).retraction)

    def test_without_afc(self):
        one_nozzle = g.FileSettings(nozzles=1)
        self.assertEqual(g.plan_for(None, 2, None, one_nozzle).toolheads, {0: 0, 1: 0})
        self.assertEqual(g.plan_for(None, 2, None, g.FileSettings(nozzles=2)).toolheads, {})
        self.assertEqual(g.plan_for(Snapshot(), 2, None, one_nozzle).toolheads, {0: 0, 1: 0})



class HeaderTest(unittest.TestCase):
    def test_after_the_header_and_thumbnails(self):
        text = "; HEADER_BLOCK_START\n; x\n; HEADER_BLOCK_END\n\n; THUMBNAIL_BLOCK_START\n; THUMBNAIL_BLOCK_END\nG28\n"
        out = g.insert_after_header(text, "M117 hi")
        self.assertEqual(out.splitlines()[6:8], ["M117 hi", "G28"])

    def test_windows_newlines_and_comment_only_files(self):
        self.assertEqual(g.insert_after_header("; a\r\nG28\r\n", "M1"), "; a\r\nM1\r\nG28\r\n")
        self.assertEqual(g.insert_after_header("; only", "M1"), "; only\nM1\n")


def switch_snapshot():
    """T0, T1 and T7 on lanes behind a filament switch that feeds extruder4 and
    extruder5, T2 on a lane of toolhead 0."""
    def lane(name, tool, extruder, unit):
        return Lane(name=name, maps=["T%d" % tool], extruder=extruder, extruder_index=int(extruder[8:] or 0), unit=unit)
    switch = Switch("Switch_1", True, True, [SwitchInlet("A", "A", units=["AMS_1"]), SwitchInlet("B", "B", units=["Turtle_1"])],
                    [SwitchOutlet("A", "extruder4"), SwitchOutlet("B", "extruder5")],
                    {"lane4": "extruder4", "lane8": "extruder5", "lane9": "extruder5"})
    return Snapshot(present=True, switches=[switch], lanes=[
        lane("lane4", 0, "extruder4", "AMS_1"), lane("lane8", 1, "extruder5", "Turtle_1"), lane("lane1", 2, "extruder", "Ace_1"),
        lane("lane9", 7, "extruder5", "Turtle_1")])


def assign(tool, extruder):
    return "AFC_BRIDGEBOX_SWITCH_ASSIGN TOOL=T%d EXTRUDER=%s UNLOAD=1\n" % (tool, extruder)


def started(head, lines, rest):
    """head and rest with lines right after rest's PRINT_START line."""
    at = rest.index("PRINT_START")
    end = rest.index("\n", at) + 1
    return head + rest[:end] + lines + rest[end:]


class SwitchLinesTest(unittest.TestCase):
    HEAD = "; HEADER_BLOCK_START\n; x\n; HEADER_BLOCK_END\n"
    BODY = "PRINT_START TOOL=1\nT1\nG1 X1 E1\nT0\nG1 X2 E1\nT2\nG1 X3 E1\n"

    def sliced(self, toolheads, head=HEAD, body=BODY):
        """The file with its filaments sliced for those toolheads."""
        return head + body + config_block(extra="; filament_toolhead = %s\n" % toolheads if toolheads else "")

    def added(self, text, snap=None):
        return g.add_switch_lines(text, snap or switch_snapshot(), g.FileSettings.from_config(g.read_config_block(text)))

    def planned(self, toolheads):
        """The toolhead each filament's purges are worked out for."""
        text = self.sliced(toolheads)
        settings = g.FileSettings.from_config(g.read_config_block(text))
        plan = g.plan_for(switch_snapshot(), 3, None, settings)
        self.assertEqual(plan.toolheads, {0: 4, 1: 5, 2: 0})  # where the lanes are now
        g.plan_switches(plan, text, switch_snapshot(), settings)
        return plan.toolheads

    def test_purges_are_planned_for_the_toolhead_a_line_sends_its_lane_to(self):
        self.assertEqual(self.planned("5,4,0"), {0: 5, 1: 4, 2: 0})
        self.assertEqual(self.planned("5,5,0"), {0: 5, 1: 5, 2: 0})

    def test_each_filament_behind_a_switch_names_its_inlet(self):
        for toolheads in ("5,4,0", ""):  # whether or not a line moves its lane
            text = self.sliced(toolheads)
            settings = g.FileSettings.from_config(g.read_config_block(text))
            plan = g.plan_for(switch_snapshot(), 3, None, settings)
            self.assertEqual(plan.inlets, {})
            g.plan_switches(plan, text, switch_snapshot(), settings)
            with self.subTest(toolheads=toolheads):
                self.assertEqual(plan.inlets, {0: (0, "A"), 1: (0, "B")})  # filament 2's lane is on no switch
        # A filament the print dialog sent to another T number takes that lane's inlet.
        text = self.sliced("5,4,0")
        settings = g.FileSettings.from_config(g.read_config_block(text))
        plan = g.plan_for(switch_snapshot(), 3, {2: 7}, settings)
        g.plan_switches(plan, text, switch_snapshot(), settings)
        self.assertEqual(plan.inlets, {0: (0, "A"), 1: (0, "B"), 2: (0, "B")})

    def test_purges_stay_where_a_lane_is_when_no_line_moves_it(self):
        self.assertEqual(self.planned(""), {0: 4, 1: 5, 2: 0})       # sliced for no toolhead the file names
        self.assertEqual(self.planned("0,4,5"), {0: 4, 1: 4, 2: 0})  # toolhead 0 is no outlet; T2 is on no switch

    def test_a_line_for_each_t_number_behind_a_switch(self):
        # In the order of the T numbers, right after PRINT_START; T2's lane is on no switch.
        self.assertEqual(self.added(self.sliced("5,4,0")),
                         started(self.HEAD, assign(0, "extruder5") + assign(1, "extruder4"), self.sliced("5,4,0", head="")))
        # Also for the extruder a lane is on now: it may not be when the file prints.
        self.assertEqual(self.added(self.sliced("4,5,0")),
                         started(self.HEAD, assign(0, "extruder4") + assign(1, "extruder5"), self.sliced("4,5,0", head="")))

    def test_a_switch_that_is_not_calibrated_or_not_answering(self):
        snap = switch_snapshot()
        snap.switches[0].calibrated = snap.switches[0].answering = False
        self.assertEqual(self.added(self.sliced("5,4,0"), snap).splitlines()[4:6],
                         [assign(0, "extruder5").strip(), assign(1, "extruder4").strip()])

    def test_no_line_for_a_toolhead_that_is_not_known(self):
        for toolheads in ("", "-1,-1,0", "x,,0"):
            text = self.sliced(toolheads)
            with self.subTest(toolheads=toolheads):
                self.assertEqual(self.added(text), text)
        # Only filament 0's is known.
        self.assertEqual(self.added(self.sliced("5")), started(self.HEAD, assign(0, "extruder5"), self.sliced("5", head="")))

    def test_no_line_for_a_toolhead_the_switch_does_not_feed(self):
        text = self.sliced("0,1,0")
        self.assertEqual(self.added(text), text)
        text = self.sliced("0,4,5")  # T2 sliced for an outlet's toolhead, its lane on no switch
        self.assertEqual(self.added(text), started(self.HEAD, assign(1, "extruder4"), self.sliced("0,4,5", head="")))

    def test_no_line_for_an_outlet_not_in_use(self):
        snap = switch_snapshot()
        snap.switches[0].outlets[0].extruder = ""
        text = self.sliced("5,4,0")
        self.assertEqual(self.added(text, snap), started(self.HEAD, assign(0, "extruder5"), self.sliced("5,4,0", head="")))
        snap.switches[0].outlets[1].extruder = "extruder5;M112"
        self.assertEqual(self.added(text, snap), text)

    def test_a_file_without_a_lane_behind_a_switch_is_unchanged(self):
        for body in ("PRINT_START\nT2\nG1 X1 E1\n", "PRINT_START\nG1 X1 E1\n", "T2\nT5\n",
                     "T0\nT1\nT2\n; filament used [mm] = 0.00, 0.00, 3.20\n"):
            text = self.sliced("5,4,5", body=body)
            with self.subTest(body=body):
                self.assertEqual(self.added(text), text)
        text = self.sliced("5,4,0")
        plain = switch_snapshot()
        plain.switches[0].lanes = {}
        self.assertEqual(self.added(text, plain), text)

    def test_the_t_numbers_of_a_renumbered_file(self):
        # Filament 0 goes to T7 and filament 2 to T0: each line names the T number the file prints.
        text = self.sliced("5,4,4", body=self.BODY + "; filament used [mm] = 10.00, 0.00, 3.20\n")
        text = g.transform(text, g.Plan(tools={0: 7, 2: 0})).text
        self.assertEqual(g.tool_filaments(text), {7: [0], 0: [2]})
        out = self.added(text)
        self.assertEqual(out, started(self.HEAD, assign(0, "extruder4") + assign(7, "extruder5"), text[len(self.HEAD):]))
        self.assertEqual([line for line in out.splitlines() if line[:1] == "T"], ["T1", "T7", "T0"])

    def test_filaments_of_one_t_number(self):
        record = "; AFC filament tools = 7,7,2\n"
        text = self.HEAD + "T7\nG1 X1 E1\n" + record + config_block(extra="; filament_toolhead = 5,5,0\n")
        self.assertEqual(g.tool_filaments(text), {7: [0, 1]})
        self.assertEqual(self.added(text), self.HEAD + assign(7, "extruder5") + text[len(self.HEAD):])
        # Sliced for both toolheads of the switch, the lane can be on only one.
        text = text.replace("filament_toolhead = 5,5,0", "filament_toolhead = 5,4,0")
        self.assertEqual(self.added(text), text)
        text += "; filament used [mm] = 0.00, 12.00, 0.00\n"  # only filament 1 is printed
        self.assertEqual(self.added(text), self.HEAD + assign(7, "extruder4") + text[len(self.HEAD):])

    def test_a_file_printed_before_gets_this_prints_lines(self):
        first = self.added(self.sliced("5,4,0"))
        self.assertEqual(self.added(first), first)
        # Now T0's lane is on no switch and T1's switch feeds other toolheads.
        snap = switch_snapshot()
        del snap.switches[0].lanes["lane4"]
        self.assertEqual(self.added(first, snap), started(self.HEAD, assign(1, "extruder4"), self.sliced("5,4,0", head="")))
        snap.switches[0].outlets = [SwitchOutlet("A", "extruder2"), SwitchOutlet("B", "extruder3")]
        self.assertEqual(self.added(first, snap), self.sliced("5,4,0"))
        # A line of the same command written another way is the file's own.
        own = self.sliced("5,4,0", body="AFC_BRIDGEBOX_SWITCH_ASSIGN LANE=lane4 EXTRUDER=extruder5 UNLOAD=1\n"
                                        "AFC_BRIDGEBOX_SWITCH_ASSIGN TOOL=T0 EXTRUDER=extruder5\n" + self.BODY)
        self.assertEqual(self.added(own, snap), own)
        self.assertEqual(self.added(own), started(self.HEAD, assign(0, "extruder5") + assign(1, "extruder4"), own[len(self.HEAD):]))

    def test_keeps_windows_line_ends(self):
        text = self.sliced("5,4,0").replace("\n", "\r\n")
        out = self.added(text)
        self.assertEqual(out, started(self.HEAD, assign(0, "extruder5") + assign(1, "extruder4"),
                                      self.sliced("5,4,0", head="")).replace("\n", "\r\n"))
        self.assertEqual(self.added(out), out)


def switch_move(tool, toolhead):
    return "; AFC_SWITCH_MOVE T%d TOOLHEAD=%d\n" % (tool, toolhead)


class SwitchMoveTest(unittest.TestCase):
    """A file sliced with "Move lanes between tools by layer": T0 for extruder5 and T1 for extruder4, then T0 moves
    to extruder4 and back."""
    HEAD = SwitchLinesTest.HEAD
    START = "PRINT_START TOOL=0\nT0\nG1 X1 E1\nT1\nG1 X2 E1\n"
    BODY = START + switch_move(0, 4) + "T0\nG1 X3 E1\n" + switch_move(0, 5) + "T0\nG1 X4 E1\n"
    CONFIG = config_block(extra="; filament_toolhead = 5,4,0\n; prime_volume = 45\n")

    def prepared(self, text, mapping=None, snap=None):
        """The file as the G-code step and the print dialog write it."""
        snap = snap or switch_snapshot()
        settings = g.FileSettings.from_config(g.read_config_block(text))
        plan = g.plan_for(snap, 3, mapping, settings)
        g.plan_switches(plan, text, snap, settings)
        return g.add_switch_lines(g.transform(text, plan, settings).text, snap, settings)

    def test_a_move_gets_the_line_that_puts_its_lane_on_that_toolhead(self):
        text = self.HEAD + self.BODY + self.CONFIG
        out = g.add_switch_lines(text, switch_snapshot(), g.FileSettings.from_config(g.read_config_block(text)))
        self.assertEqual(out, started(self.HEAD, assign(0, "extruder5") + assign(1, "extruder4"), self.START)
                         + switch_move(0, 4) + assign(0, "extruder4") + "T0\nG1 X3 E1\n"
                         + switch_move(0, 5) + assign(0, "extruder5") + "T0\nG1 X4 E1\n" + self.CONFIG)

    def test_purges_follow_the_lane_to_its_new_toolhead(self):
        lines = self.prepared(self.HEAD + self.BODY + self.CONFIG).splitlines()
        # On extruder4 it changes from T1; back on extruder5, which last printed it, it primes.
        self.assertEqual([line for line in lines if line[:1] == "T"],
                         ["T0", "T1", "T0 PURGE_LENGTH=" + g._format(110 / area(1.75), 1),
                          "T0 PURGE_LENGTH=" + g._format(45 / area(1.75), 1)])

    def test_a_move_the_switch_cannot_make_stays_but_changes_nothing(self):
        def unmoved(body, snap):
            moves = [line + "\n" for line in body.splitlines() if line.startswith("; AFC_SWITCH_MOVE")]
            out = self.prepared(self.HEAD + body + self.CONFIG, snap=snap)
            self.assertEqual([line + "\n" for line in out.splitlines() if line.startswith("; AFC_SWITCH_MOVE")], moves)
            for move in moves:
                out, body = out.replace(move, ""), body.replace(move, "")
            self.assertEqual(out, self.prepared(self.HEAD + body + self.CONFIG, snap=snap))

        snap = switch_snapshot()
        del snap.switches[0].lanes["lane4"]
        unmoved(self.BODY, snap)  # T0's lane is on no switch
        # The switch does not feed toolhead 0, where T2's lane is: T0 stays on extruder5, which holds it.
        unmoved(self.START + "T2\nG1 X3 E1\n" + switch_move(0, 0) + "T0\nG1 X4 E1\n", switch_snapshot())

    def test_a_file_printed_again_gets_its_lines_once(self):
        once = self.prepared(self.HEAD + self.BODY + self.CONFIG)
        self.assertEqual(self.prepared(once), once)
        windows = self.prepared((self.HEAD + self.BODY + self.CONFIG).replace("\n", "\r\n"))
        self.assertEqual(windows, once.replace("\n", "\r\n"))
        self.assertEqual(self.prepared(windows), windows)

    def test_a_renumbered_file_moves_the_lane_of_its_t_number(self):
        text = self.HEAD + self.BODY + self.CONFIG
        out = self.prepared(text, {0: 7})
        lines = out.splitlines()
        self.assertEqual([line for line in lines if "T7" in line and line[:1] != "T"],
                         [assign(7, "extruder5").strip(), switch_move(7, 4).strip(), assign(7, "extruder4").strip(),
                          switch_move(7, 5).strip(), assign(7, "extruder5").strip()])
        self.assertNotIn("T0", out)
        # Printed again with each filament on its own T number, it is the file as sliced was.
        self.assertEqual(self.prepared(out), self.prepared(text))

    def test_the_retraction_note_reaches_the_t_line_below_the_move(self):
        snap = switch_snapshot()
        snap.toolchange_retraction = True
        body = self.START + NOTE + switch_move(0, 4) + "T0\nG1 X3 E1\n"
        out = self.prepared(self.HEAD + body + self.CONFIG, snap=snap)
        self.assertIn(NOTE + switch_move(0, 4) + assign(0, "extruder4") + "T0 PURGE_LENGTH=%s RETRACT=5.000 "
                      "UNRETRACT=0.000\n" % g._format(110 / area(1.75), 1), out)
        self.assertEqual(self.prepared(out, snap=snap), out)
        # Printed again for an AFC that does not even it out, the T line loses the lengths.
        self.assertEqual(self.prepared(out), self.prepared(self.HEAD + body + self.CONFIG))

    def test_the_prime_tower_flushes_a_move_as_sliced(self):
        # Filament 2, sliced for toolhead 1, moves to toolhead 0 after filament 0: the tower flushes that change.
        plan = g.Plan(toolheads={0: 0, 1: 0, 2: 1}, switch_toolheads={2: {0, 1}})
        body = tower_change(0) + tower_change(2) + switch_move(2, 0) + tower_change(2)
        lines = g.transform(body + config_block(extra=TOWER), plan).text.splitlines()
        self.assertEqual([line for line in lines if line[:1] == "T"], ["T0", "T2", "T2"])
        # Off the tower, the change is AFC's to purge.
        lines = g.transform("T0\nT2\n" + switch_move(2, 0) + "T2\n" + config_block(extra=TOWER), plan).text.splitlines()
        self.assertEqual(lines[3], "T2 PURGE_LENGTH=" + g._format(200 / area(2.85), 1))


# A U1 with "Support air filtration" on; filaments 0-2 soften at 45, 70 and 110 °C.
U1 = ("; printer_model = Snapmaker U1\n; support_air_filtration = 1\n"
      "; temperature_vitrification = 45,70,110\n")
STRONG = "SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=42 ALARM_TEMP=48 FAN_SPEED=0.6 DELAY_OFF=0"
LIGHT = "SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=45 ALARM_TEMP=51 FAN_SPEED=0.6 DELAY_OFF=0"
WARM = "SET_PURIFIER_MODE MODE=3 DESIRE_TEMP=45 FAN_SPEED=0.6 DELAY_OFF=600"
FILTER = "SET_FAN_SPEED FAN=circulation_fan SPEED=0.6"
TYPES = "; filament_type = PLA;PETG;ASA\n"


def u1_file(used, extra=U1, start="PRINT_START TOOL=0\n"):
    lengths = ", ".join("%.2f" % (100.0 if i in used else 0.0) for i in range(3))
    return (start + "G28 X Y\nT%d\nG1 X10 E1\n" % used[0]
            + "; filament used [mm] = %s\n" % lengths + config_block(extra=extra))


class TopCoverTest(unittest.TestCase):
    def run_on(self, text, cover=True):
        return g.transform(text, g.Plan(top_cover=cover), g.FileSettings.from_config(g.read_config_block(text)))

    def test_by_the_softest_filament_printed(self):
        for used, line, mode in (([0], STRONG, "strong cooling"), ([1], LIGHT, "light cooling"),
                                 ([2], WARM, "keep warm"), ([2, 0], STRONG, "strong cooling")):
            result = self.run_on(u1_file(used))
            self.assertEqual(result.text.splitlines()[:2],
                             ["PRINT_START TOOL=0", line + " ; U1 top cover: " + mode], used)
            self.assertEqual(result.top_cover, mode)

    def test_filaments_the_plate_does_not_print_do_not_count(self):
        # Plate 3 on printer 3: one ASA and six unused PLA slots.
        self.assertEqual(self.run_on(u1_file([2])).top_cover, "keep warm")

    def test_tool_changes_without_a_length_line(self):
        text = u1_file([1]).replace("; filament used [mm] = 0.00, 100.00, 0.00\n", "")
        self.assertEqual(self.run_on(text).top_cover, "light cooling")

    def test_off_when_the_printer_does_not_report_the_cover(self):
        text = u1_file([0])
        result = self.run_on(text, cover=False)
        self.assertEqual(result.text, text)
        self.assertTrue(result.summary().endswith(", U1 top cover: none, the printer does not report it on"))

    def test_plan_takes_the_cover_from_the_printer(self):
        self.assertFalse(g.plan_for(None, 1).top_cover)
        self.assertFalse(g.plan_for(Snapshot(present=True), 1).top_cover)
        self.assertTrue(g.plan_for(Snapshot(present=True, top_cover=True), 1).top_cover)

    def test_off_without_air_filtration(self):
        text = u1_file([0], extra=U1.replace("support_air_filtration = 1", "support_air_filtration = 0"))
        result = self.run_on(text)
        self.assertEqual(result.text, text)
        self.assertEqual(result.top_cover, "")

    def test_only_on_a_u1(self):
        text = u1_file([0], extra=U1.replace("Snapmaker U1", "Voron 2.4 300"))
        self.assertEqual(self.run_on(text).text, text)

    def test_start_gcode_that_sets_it_wins(self):
        text = u1_file([0], start="PRINT_START TOOL=0\nSET_PURIFIER_MODE MODE=3 DESIRE_TEMP=50\n")
        result = self.run_on(text)
        self.assertEqual(result.text, text)
        self.assertNotIn("top cover", result.summary())

    def test_a_second_pass_keeps_one_line(self):
        once = self.run_on(u1_file([0])).text
        self.assertEqual(self.run_on(once).text, once)

    def test_without_print_start_before_the_first_command(self):
        text = "; HEADER_BLOCK_START\n; HEADER_BLOCK_END\n" + u1_file([0], start="")
        self.assertEqual(self.run_on(text).text.splitlines()[2:4],
                         [STRONG + " ; U1 top cover: strong cooling", "G28 X Y"])

    def test_keeps_windows_line_ends(self):
        text = u1_file([0]).replace("\n", "\r\n")
        self.assertIn("PRINT_START TOOL=0\r\n" + STRONG + " ; U1 top cover: strong cooling\r\nG28",
                      self.run_on(text).text)

    def test_summary(self):
        self.assertTrue(self.run_on(u1_file([0])).summary().endswith(", U1 top cover: strong cooling"))

    def test_keep_warm_aims_for_the_chamber_temperature(self):
        chamber = ("; support_chamber_temp_control = 1\n; activate_chamber_temp_control = 0,1,1\n"
                   "; chamber_temperature = 0,40,55\n")
        cover = self.run_on(u1_file([2], extra=U1 + chamber)).text.splitlines()[1]
        self.assertEqual(cover, WARM.replace("DESIRE_TEMP=45", "DESIRE_TEMP=55") + " ; U1 top cover: keep warm")

    def test_chamber_temperature_needs_the_printer_setting(self):
        chamber = "; activate_chamber_temp_control = 0,0,1\n; chamber_temperature = 0,0,55\n"
        cover = self.run_on(u1_file([2], extra=U1 + chamber)).text.splitlines()[1]
        self.assertEqual(cover, WARM + " ; U1 top cover: keep warm")

    def test_chamber_temperature_of_a_filament_not_printed(self):
        chamber = ("; support_chamber_temp_control = 1\n; activate_chamber_temp_control = 1,1,0\n"
                   "; chamber_temperature = 60,60,0\n")
        cover = self.run_on(u1_file([2], extra=U1 + chamber)).text.splitlines()[1]
        self.assertEqual(cover, WARM + " ; U1 top cover: keep warm")

    def test_cooling_runs_the_filter_for_fumes(self):
        # PLA beside ASA: strong cooling for the PLA, the filter for the ASA.
        result = self.run_on(u1_file([0, 2], extra=U1 + TYPES))
        self.assertEqual(result.text.splitlines()[1:4],
                         [STRONG + " ; U1 top cover: strong cooling",
                          FILTER + " ; U1 top cover: filter for ASA", "G28 X Y"])
        self.assertTrue(result.summary().endswith(", U1 top cover: strong cooling with the filter on"))

    def test_keep_warm_runs_the_filter_by_itself(self):
        lines = self.run_on(u1_file([2], extra=U1 + TYPES)).text.splitlines()
        self.assertEqual(lines[1:3], [WARM + " ; U1 top cover: keep warm", "G28 X Y"])

    def test_no_filter_without_fumes(self):
        self.assertNotIn(FILTER, self.run_on(u1_file([0, 1], extra=U1 + TYPES)).text)

    def test_filament_types_that_want_the_filter(self):
        for kind, wants in (("ABS", True), ("ABS-GF", True), ("asa", True), ("ASA-AERO", True),
                            ("PA", True), ("PA-CF", True), ("PA12-GF", True), ("PAHT-CF", True),
                            ("PPA-CF", True), ("PC-ABS", True), ("PLA", False), ("PETG", False),
                            ("PC", False), ("PP", False), ("PET-CF", False), ("", False)):
            settings = g.FileSettings(types=["PLA", kind])
            self.assertEqual(g.filter_filament(settings, [0, 1]), kind if wants else "", kind)

    def test_filter_line_once_with_windows_line_ends(self):
        once = self.run_on(u1_file([0, 2], extra=U1 + TYPES).replace("\n", "\r\n")).text
        self.assertIn(STRONG + " ; U1 top cover: strong cooling\r\n" + FILTER, once)
        self.assertEqual(self.run_on(once).text, once)
        self.assertEqual(once.count(FILTER), 1)


# What OrcaSlicer 2.5 writes for a filament with chamber temperature control on
# a printer with an auxiliary fan: M191 before the start G-code, M141 at the end.
CHAMBER_START = ("M106 P2 S255 \nM191 S55 ;set chamber_temperature and wait for it to be reached\n"
                 "M106 P2 S0 \n")
CHAMBER_END = "PRINT_END\nM141 S0;set chamber_temperature\n"


class ChamberLinesTest(unittest.TestCase):
    def run_on(self, text, cover=True):
        return g.transform(text, g.Plan(top_cover=cover), g.FileSettings.from_config(g.read_config_block(text)))

    def chamber_file(self, extra=U1):
        return u1_file([2], extra=extra, start=CHAMBER_START + "PRINT_START TOOL=0\n") + CHAMBER_END

    def test_dropped_on_a_u1_with_the_cavity_fan_blip(self):
        result = self.run_on(self.chamber_file())
        self.assertEqual(result.text.splitlines()[:3],
                         ["PRINT_START TOOL=0", WARM + " ; U1 top cover: keep warm", "G28 X Y"])
        self.assertNotIn("M141", result.text)
        self.assertTrue(result.text.endswith("PRINT_END\n"))
        self.assertEqual(result.chamber_lines, 2)
        self.assertIn(", 2 M141/M191 dropped", result.summary())

    def test_dropped_without_air_filtration(self):
        text = self.chamber_file(extra=U1.replace("support_air_filtration = 1", "support_air_filtration = 0"))
        out = self.run_on(text).text
        self.assertEqual(out, text.replace(CHAMBER_START, "").replace("M141 S0;set chamber_temperature\n", ""))

    def test_other_cavity_fan_lines_stay(self):
        text = u1_file([2], start="M191 S50\nPRINT_START TOOL=0\nM106 P2 S0\n")
        out = self.run_on(text).text
        self.assertNotIn("M191", out)
        self.assertIn(WARM + " ; U1 top cover: keep warm\nM106 P2 S0\nG28", out)

    def test_windows_line_ends(self):
        text = self.chamber_file().replace("\n", "\r\n")
        out = self.run_on(text).text
        self.assertTrue(out.startswith("PRINT_START TOOL=0\r\n" + WARM), out[:200])
        self.assertNotIn("M141", out)

    def test_dropped_without_the_cover(self):
        out = self.run_on(self.chamber_file(), cover=False).text
        self.assertNotIn("M191", out)
        self.assertNotIn("SET_PURIFIER_MODE", out)

    def test_kept_on_other_printers(self):
        text = self.chamber_file(extra=U1.replace("Snapmaker U1", "Voron 2.4 300"))
        self.assertEqual(self.run_on(text).text, text)

    def test_a_second_pass_changes_nothing(self):
        once = self.run_on(self.chamber_file()).text
        again = self.run_on(once)
        self.assertEqual(again.text, once)
        self.assertEqual(again.chamber_lines, 0)


if __name__ == "__main__":
    unittest.main()
