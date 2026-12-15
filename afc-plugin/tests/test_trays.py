"""AFC's lanes as OrcaSlicer's AMS trays, and the print dialog's tray choice."""

import json
import unittest

import fake_orca  # noqa: F401
from orca_afc import trays
from orca_afc.protocol import Dryer, Lane, Snapshot, Switch, SwitchInlet, SwitchOutlet, Unit


def loaded(name, tool, **values):
    return Lane(name=name, maps=["T%d" % tool], prep=True, load=True, **values)


class AmsTest(unittest.TestCase):
    def test_units_of_four(self):
        snap = Snapshot(present=True, lanes=[
            loaded("lane1", 0, material="PLA", color="#FF8800", weight=250, initial_weight=1000),
            Lane(name="lane2", maps=["T1"]),
            loaded("lane9", 6, material="PETG", multi_colors=["#FF0000", "#0000FF"], color="#FF0000"),
        ])
        ams = trays.ams_json(snap, {0: "GFL99", 6: "GFG99"})
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"]), ("3", "41"))
        first, second = ams["ams"]
        self.assertEqual((first["id"], first["info"], len(first["tray"]), len(second["tray"])), ("0", "0001", 4, 3))
        t0 = first["tray"][0]
        self.assertEqual((t0["tray_info_idx"], t0["tray_color"], t0["remain"]), ("GFL99", "FF8800FF", 25))
        self.assertEqual(t0["remain_g"], 250)
        self.assertTrue(ams["calibrate_remain_flag"])  # OrcaSlicer draws spool fill only with it
        self.assertEqual(first["tray"][1]["tray_slot_placeholder"], "1")  # lane2 holds nothing
        t6 = second["tray"][2]
        self.assertEqual((t6["id"], t6["tray_type"], t6["cols"]), ("2", "PETG", ["FF0000FF", "0000FFFF"]))
        self.assertNotIn("remain", t6)  # no weight from AFC
        self.assertNotIn("remain_g", t6)

    def test_loaded_tray_reading_and_spool(self):
        snap = Snapshot(present=True, current_lane="lane5", lanes=[
            loaded("lane1", 0, material="PLA", flow_k=0.035),
            loaded("lane5", 5, material="PETG", tool_loaded=True),
        ])
        extra = {0: {"spool": trays.spool_json(snap.lanes[0], ["Polymaker PolyLite PLA"], "Generic PLA"),
                     "filament_preset": "Mine"}}
        ams = trays.ams_json(snap, {0: "GFL99", 5: "GFG99"}, extra, reading={0, 99})
        self.assertEqual((ams["tray_now"], ams["tray_tar"], ams["tray_reading_bits"]), ("5", "5", "1"))
        t0 = ams["ams"][0]["tray"][0]
        self.assertEqual((t0["k"], t0["filament_preset"], t0["spool"]["names"], t0["spool"]["base"]),
                         (0.035, "Mine", ["Polymaker PolyLite PLA"], "Generic PLA"))
        self.assertEqual(t0["spool"]["pressure_advance"], 0.035)
        self.assertEqual(ams["ams"][1]["tray"][1]["k"], 0.0)  # no K saved on that spool

    def test_toolhead_of_each_tray(self):
        snap = Snapshot(present=True, lanes=[loaded("lane1", 0, extruder_index=2), loaded("lane2", 1)])
        first = trays.ams_json(snap, {0: "GFL99", 1: "GFL99"})["ams"][0]["tray"]
        self.assertEqual(first[0]["toolhead"], 2)
        self.assertNotIn("toolhead", first[1])  # AFC names no extruder for it

    def test_toolhead_of_each_t_number(self):
        snap = Snapshot(present=True, lanes=[loaded("lane1", 0, extruder_index=0), loaded("lane2", 1, extruder_index=0),
                                             loaded("lane3", 2, extruder_index=1), loaded("lane5", 4)])
        # T3 has no lane and lane5 names no extruder.
        self.assertEqual(trays.slot_extruder_indices(snap), [0, 0, 1, -1, -1])
        self.assertEqual(trays.slot_extruder_indices(Snapshot(present=True)), [])
        self.assertEqual(trays.slot_extruder_choices(snap), [[0], [0], [1], [], []])
        self.assertEqual(trays.slot_extruder_choices(Snapshot(present=True)), [])

    def test_a_lane_in_its_toolhead_shows_loaded(self):
        snap = Snapshot(present=True, current_lane="lane1", lanes=[
            loaded("lane1", 0, tool_loaded=True), loaded("lane2", 1, tool_loaded=True), loaded("lane3", 2)])
        first = trays.ams_json(snap, {})["ams"][0]["tray"]
        self.assertEqual([t.get("in_tool") for t in first[:3]], [True, True, None])  # lane2 in a docked tool

    def test_nothing_loaded_is_tray_255(self):
        snap = Snapshot(present=True, lanes=[loaded("lane1", 0)])
        self.assertEqual(trays.ams_json(snap, {})["tray_now"], "255")

    def test_no_lanes(self):
        self.assertEqual(trays.ams_json(Snapshot(present=True), {}),
                         {"ams": [], "ams_exist_bits": "0", "tray_exist_bits": "0"})

    def test_first_lane_per_t_number(self):
        a, b = loaded("a", 2), loaded("b", 2)
        self.assertIs(trays.lanes_by_tray(Snapshot(lanes=[a, b, loaded("far", 40)]))[2], a)
        self.assertIn(63, trays.lanes_by_tray(Snapshot(lanes=[loaded("far", 63)])))
        self.assertNotIn(64, trays.lanes_by_tray(Snapshot(lanes=[loaded("far", 64)])))
        # By T number OrcaSlicer reads T0-T30.
        self.assertEqual(trays.layout(Snapshot(lanes=[loaded("a", 2), loaded("far", 40)])).boxes,
                         [trays.Box(0, [0, 1, 2])])


def units_snapshot():
    """A Box Turtle, a toolchanger's two tools, a Bambu AMS HT and an ACE, drying."""
    lanes = [loaded("lane%d" % i, i - 1, unit="Turtle_1") for i in range(1, 5)]
    lanes += [loaded("extruder1", 4, unit="Tools"), loaded("extruder2", 5, unit="Tools", tool_loaded=True)]
    lanes += [loaded("lane12", 12, unit="Bambu_AMS_1")]
    lanes += [loaded("ace%d" % i, 6 + i, unit="Ace_1") for i in range(4)]
    ht = Dryer(kind="bambu", model="ht", max_temp=85, temperature=26.04, humidity=35.4)
    ace = Dryer(kind="ace", model="ACE", max_temp=55, drying=True, target=55, remaining_s=3599, duration_s=4 * 3600)
    units = [Unit("Turtle_1", "Box_Turtle", ["lane1", "lane2", "lane3", "lane4"]),
             Unit("Tools", "Toolchanger", ["extruder1", "extruder2"]),
             Unit("Bambu_AMS_1", "BambuAMS", ["lane12"], ht),
             Unit("Ace_1", "ACE", ["ace0", "ace1", "ace2", "ace3"], ace)]
    return Snapshot(present=True, current_lane="extruder2", lanes=lanes, units=units)


class UnitLayoutTest(unittest.TestCase):
    def test_afc_units_as_ams_and_ams_ht(self):
        snap = units_snapshot()
        ams = trays.ams_json(snap, {}, reading={12}, by_unit=True, dry_filaments={"Ace_1": "PETG"})
        self.assertEqual([(u["id"], u["info"]) for u in ams["ams"]],
                         [("0", "0001"), ("1", "400023"), ("128", "0004"), ("129", "0004"), ("130", "0004")])
        turtle, ace, tool1, tool2, ht = ams["ams"]
        self.assertEqual((turtle["humidity"], "dryer" in turtle), ("0", False))  # an AMS, no humidity shown
        # Units show their AFC unit's name, a toolchanger's tools their extruder's.
        self.assertEqual([u.get("unit_name") for u in ams["ams"]],
                         ["Turtle_1", "Ace_1", "extruder1", "extruder2", "Bambu_AMS_1"])
        self.assertEqual([t["tool"] for t in turtle["tray"]] + [t["tool"] for t in ace["tray"]], [0, 1, 2, 3, 6, 7, 8, 9])
        self.assertEqual((tool1["tray"][0]["tool"], tool1["dryer"], tool2["tray"][0]["tool"], ht["tray"][0]["tool"]),
                         (4, False, 5, 12))
        self.assertEqual((ht["humidity_raw"], ht["humidity"], ht["temp"], ht["dry_time"]), ("35", "4", "26.0", 0))
        self.assertNotIn("dryer", ht)
        self.assertEqual((ace["dry_time"], ace["dry_setting"]),
                         (60, {"dry_filament": "PETG", "dry_temperature": 55, "dry_duration": 4}))
        # Unit bits 0-1 and 4-6, tray bits 0-7 and 16-18, the HT spinning on bit 18.
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"], ams["tray_reading_bits"]), ("73", "700FF", "40000"))
        self.assertEqual(ams["tray_now"], "129")  # extruder2, T5

    def test_ids_back_to_t_numbers(self):
        shown = trays.layout(units_snapshot(), by_unit=True)
        self.assertEqual((shown.tool(1, 2), shown.tool(129, 0), shown.tool(129, 1), shown.tool(2, 0)), (8, 5, -1, -1))
        self.assertEqual((shown.tool_of_tray(6), shown.tool_of_tray(130), shown.tool_of_tray(-1)), (8, 12, -1))
        self.assertEqual((shown.tray(8), shown.tray(12), shown.tray(30)), (6, 130, trays.NO_TRAY))
        self.assertEqual(trays.mapping_from_print("[130, -1]", json.dumps([{}, {"ams_id": 1, "slot_id": 0}]), 2, shown),
                         {0: 12, 1: 6})

    def test_a_lane_holding_two_t_numbers_is_one_tray(self):
        # A print mapped T0 onto ace0 beside its own T6, as AFC's SET_MAP does.
        # As two trays the Ace would split in two, one unit more than fits.
        snap = units_snapshot()
        for n, first in ((2, 13), (3, 17)):
            names = ["t%d_%d" % (n, i) for i in range(4)]
            snap.lanes += [loaded(name, first + i, unit="Turtle_%d" % n) for i, name in enumerate(names)]
            snap.units.append(Unit("Turtle_%d" % n, "Box_Turtle", names))
        snap.find_lane("lane1").maps, snap.find_lane("ace0").maps = [], ["T6", "T0"]
        shown = trays.layout(snap, by_unit=True)
        self.assertTrue(shown.by_unit)
        self.assertEqual([box.tools for box in shown.boxes if not box.single],
                         [[1, 2, 3], [6, 7, 8, 9], [13, 14, 15, 16], [17, 18, 19, 20]])
        self.assertEqual((shown.tray(0), shown.tray(6), shown.tool(1, 0)), (4, 4, 6))

    def test_a_unit_of_more_than_four_lanes_is_numbered(self):
        snap = units_snapshot()
        snap.lanes += [loaded("lane5", 13, unit="Turtle_1")]
        snap.find_unit("Turtle_1").lanes.append("lane5")
        ams = trays.ams_json(snap, {}, by_unit=True)
        self.assertEqual([u.get("unit_name") for u in ams["ams"] if int(u["id"]) < trays.HT_ID],
                         ["Turtle_1-1", "Turtle_1-2", "Ace_1"])
        self.assertNotIn("unit_name", trays.ams_json(snap, {})["ams"][0])  # by T number

    def test_an_ams_lite_of_four_lanes_is_drawn_as_one(self):
        snap = units_snapshot()
        names = ["lite%d" % i for i in range(1, 5)]
        snap.lanes += [loaded(name, 12 + i, unit="Lite") for i, name in enumerate(names, 1)]
        snap.units.append(Unit("Lite", "BambuAMS", names, model="lite"))
        lite = trays.ams_json(snap, {}, by_unit=True)["ams"][2]
        self.assertEqual((lite["info"], lite["unit_name"], [t["tool"] for t in lite["tray"]]),
                         ("0002", "Lite", [13, 14, 15, 16]))
        self.assertEqual(trays.ams_json(snap, {})["ams"][3]["info"], "0001")  # by T number: no unit

    def test_an_ams_lite_of_fewer_lanes_is_an_ams(self):
        # OrcaSlicer draws no trays for an AMS Lite that does not have four.
        snap = units_snapshot()
        snap.lanes += [loaded("lite%d" % i, 12 + i, unit="Lite") for i in range(1, 4)]
        snap.units.append(Unit("Lite", "BambuAMS", ["lite1", "lite2", "lite3"], model="lite"))
        self.assertEqual(trays.ams_json(snap, {}, by_unit=True)["ams"][2]["info"], "0001")

    def test_five_units_of_four_beside_ams_ht_units(self):
        # The HT ids start at 132, past the fifth unit's tray bits 16-19.
        snap = units_snapshot()
        for n, first in ((2, 13), (3, 17), (4, 21)):
            names = ["t%d_%d" % (n, i) for i in range(4)]
            snap.lanes += [loaded(name, first + i, unit="Turtle_%d" % n) for i, name in enumerate(names)]
            snap.units.append(Unit("Turtle_%d" % n, "Box_Turtle", names))
        ams = trays.ams_json(snap, {}, reading={12}, by_unit=True)
        self.assertEqual([u["id"] for u in ams["ams"]], ["0", "1", "2", "3", "4", "132", "133", "134"])
        # Unit bits 0-4 and 8-10, tray bits 0-19 and 20-22, the lane12 HT spinning on bit 22.
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"], ams["tray_reading_bits"]),
                         ("71F", "7FFFFF", "400000"))
        # OrcaSlicer would number them AMS HT-5 on; each keeps its own name.
        self.assertEqual([u.get("unit_name") for u in ams["ams"][5:]], ["extruder1", "extruder2", "Bambu_AMS_1"])
        shown = trays.layout(snap, by_unit=True)
        self.assertEqual((shown.tray(12), shown.tool_of_tray(134), shown.tray(24), shown.tool(4, 3)), (134, 12, 19, 24))
        self.assertEqual(ams["tray_now"], "133")  # extruder2, T5
        self.assertNotIn("ht_tray_bit", ams)  # Bambu's AMS HT bits

    def test_more_units_on_the_afc_build(self):
        # Twelve units of four and sixteen one-lane units, T0-T63: the AFC build
        # reads 64-bit masks with the AMS HT bits the agent names.
        lanes, units = [], []
        for n in range(12):
            names = ["u%d_%d" % (n, i) for i in range(4)]
            lanes += [loaded(name, n * 4 + i, unit="Unit_%d" % n) for i, name in enumerate(names)]
            units.append(Unit("Unit_%d" % n, "Box_Turtle", names))
        for n in range(16):
            lanes.append(loaded("one%d" % n, 48 + n, unit="One_%d" % n))
            units.append(Unit("One_%d" % n, "Box_Turtle", ["one%d" % n]))
        snap = Snapshot(present=True, current_lane="one15", lanes=lanes, units=units)
        ams = trays.ams_json(snap, {}, reading={63}, by_unit=True, wide=True)
        self.assertEqual([u["id"] for u in ams["ams"]], [str(n) for n in range(12)] + [str(128 + n) for n in range(16)])
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"], ams["tray_reading_bits"]),
                         ("FFFF00000FFF", "F" * 16, "8000000000000000"))
        self.assertEqual((ams["ht_ams_bit"], ams["ht_tray_bit"], ams["tray_now"]), (32, 48, "143"))
        self.assertEqual([u.get("unit_name") for u in ams["ams"]][11:13], ["Unit_11", "One_0"])
        shown = trays.layout(snap, by_unit=True, wide=True)
        self.assertEqual((shown.tool_of_tray(143), shown.tool(11, 3), shown.tray(63)), (63, 47, 143))
        # The same printer on another OrcaSlicer build falls back to T0-T30 by T number.
        narrow = trays.layout(snap, by_unit=True)
        self.assertEqual((narrow.by_unit, narrow.boxes[-1].tools), (False, [28, 29, 30]))
        self.assertNotIn("ht_tray_bit", trays.ams_json(snap, {}, by_unit=True))

    def _many(self, boxes, singles):
        lanes, units, tool = [], [], 0
        for n in range(boxes):
            names = ["u%d_%d" % (n, i) for i in range(4)]
            lanes += [loaded(name, tool + i, unit="Unit_%d" % n) for i, name in enumerate(names)]
            units.append(Unit("Unit_%d" % n, "Box_Turtle", names))
            tool += 4
        for n in range(singles):
            lanes.append(loaded("one%d" % n, tool, unit="One_%d" % n))
            units.append(Unit("One_%d" % n, "Box_Turtle", ["one%d" % n]))
            tool += 1
        return Snapshot(present=True, lanes=lanes, units=units)

    def test_sixteen_units_of_four_on_the_afc_build(self):
        # 64 lanes in units of four: the units past the twelfth take tray bits 48-63.
        snap = self._many(16, 0)
        ams = trays.ams_json(snap, {}, by_unit=True, wide=True)
        self.assertEqual([u["id"] for u in ams["ams"]], [str(n) for n in range(16)])
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"], ams["ht_tray_bit"]), ("FFFF", "F" * 16, 64))
        shown = trays.layout(snap, by_unit=True, wide=True)
        self.assertEqual((shown.by_unit, shown.tool(15, 3), shown.tool_of_tray(63)), (True, 63, 63))

    def test_more_one_lane_units_on_the_afc_build(self):
        # Ten units of four and 24 one-lane units: the AMS HT bits start right after the units of four.
        snap = self._many(10, 24)
        ams = trays.ams_json(snap, {}, by_unit=True, wide=True)
        self.assertEqual([u["id"] for u in ams["ams"]][10:], [str(128 + n) for n in range(24)])
        self.assertEqual((ams["ht_ams_bit"], ams["ht_tray_bit"]), (16, 40))
        self.assertEqual((ams["ams_exist_bits"], ams["tray_exist_bits"]), ("FFFFFF03FF", "F" * 16))
        shown = trays.layout(snap, by_unit=True, wide=True)
        self.assertEqual((shown.tray(63), shown.tool_of_tray(151), shown.tray(39)), (151, 63, 39))
        # A lane past T63 does not show.
        past = trays.layout(self._many(16, 1), by_unit=True, wide=True)
        self.assertEqual((len(past.boxes), past.tray(64)), (16, trays.NO_TRAY))

    def test_t_numbers_when_the_units_do_not_fit(self):
        snap = units_snapshot()
        for n in range(2, 6):  # six units of several lanes beside the HTs, one more than fits
            names = ["t%d_%d" % (n, i) for i in range(2)]
            snap.lanes += [loaded(name, 13 + 2 * (n - 2) + i, unit="Turtle_%d" % n) for i, name in enumerate(names)]
            snap.units.append(Unit("Turtle_%d" % n, "Box_Turtle", names))
        shown = trays.layout(snap, by_unit=True)
        self.assertFalse(shown.by_unit)
        self.assertEqual((shown.tool(3, 0), shown.tray(12)), (12, 12))


def switch_snapshot():
    """A Bambu AMS on inlet A of a filament switch, a Box Turtle and a Bambu
    AMS HT on inlet B, extruder4 and extruder5 behind its outlets, and an ACE
    on no switch."""
    lanes = [loaded("lane4", 4, unit="AMS_1", extruder="extruder4", extruder_index=4),
             Lane(name="lane5", maps=["T5"], unit="AMS_1", extruder="extruder4", extruder_index=4),
             loaded("lane8", 8, unit="Turtle_1", extruder="extruder5", extruder_index=5),
             loaded("lane9", 9, unit="Turtle_1", extruder="extruder5", extruder_index=5, color="#FF8800",
                    tool_loaded=True),
             loaded("lane12", 12, unit="Bambu_AMS_1", extruder="extruder5", extruder_index=5),
             loaded("ace0", 0, unit="Ace_1"), loaded("ace1", 1, unit="Ace_1")]
    units = [Unit("AMS_1", "BambuAMS", ["lane4", "lane5"]), Unit("Turtle_1", "Box_Turtle", ["lane8", "lane9"]),
             Unit("Bambu_AMS_1", "BambuAMS", ["lane12"]), Unit("Ace_1", "ACE", ["ace0", "ace1"])]
    switch = Switch("Switch_1", True, True,
                    [SwitchInlet("A", "A", False, "", ["AMS_1"]),
                     SwitchInlet("B", "B", True, "lane9", ["Turtle_1", "Bambu_AMS_1"])],
                    [SwitchOutlet("A", "extruder4"), SwitchOutlet("B", "extruder5")],
                    {"lane4": "extruder4", "lane5": "extruder4", "lane8": "extruder5", "lane9": "extruder5",
                     "lane12": "extruder5"})
    return Snapshot(present=True, current_lane="lane9", lanes=lanes, units=units, switches=[switch])


class SwitchTest(unittest.TestCase):
    def test_lanes_a_switch_moves_have_no_fixed_toolhead(self):
        indices = trays.slot_extruder_indices(switch_snapshot())
        self.assertEqual(len(indices), 13)
        self.assertEqual({indices[t] for t in (4, 5, 8, 9, 12)}, {-1})

    def test_a_lane_a_switch_moves_lists_both_toolheads_its_own_first(self):
        choices = trays.slot_extruder_choices(switch_snapshot())
        self.assertEqual(len(choices), 13)
        self.assertEqual((choices[4], choices[5]), ([4, 5], [4, 5]))  # inlet A rests on outlet A
        self.assertEqual((choices[8], choices[9], choices[12]), ([5, 4], [5, 4], [5, 4]))  # inlet B on outlet B
        self.assertEqual((choices[0], choices[2]), ([], []))  # the ACE names no extruder; no lane on T2

    def trays_by_tool(self, snap, by_unit=True):
        return {t["tool"]: t for u in trays.ams_json(snap, {}, by_unit=by_unit)["ams"] for t in u["tray"]}

    def test_switches(self):
        self.assertEqual(json.loads(json.dumps(trays.switches_json(switch_snapshot()))), [{
            "name": "Switch_1", "answering": True, "calibrated": True,
            "inlets": [{"letter": "A", "outlet": "A", "filament": False, "lane": "", "color": "", "units": ["AMS_1"]},
                       {"letter": "B", "outlet": "B", "filament": True, "lane": "lane9", "color": "FF8800FF",
                        "units": ["Turtle_1", "Bambu_AMS_1"]}],
            "outlets": [{"letter": "A", "extruder": "extruder4", "toolhead": 4},
                        {"letter": "B", "extruder": "extruder5", "toolhead": 5}],
            "text": "Switch_1\n"
                    "Inlet A (AMS_1): outlet A, extruder4, empty\n"
                    "Inlet B (Turtle_1, Bambu_AMS_1): outlet B, extruder5, lane9 loaded"}])
        self.assertEqual(trays.switches_json(Snapshot(present=True)), [])

    def test_a_switch_that_does_not_answer(self):
        snap = switch_snapshot()
        switch = snap.switches[0]
        switch.answering = False
        for inlet in switch.inlets:
            inlet.outlet, inlet.filament = "", False
        entry, = trays.switches_json(snap)
        self.assertFalse(entry["answering"])
        self.assertEqual([(i["outlet"], i["filament"], i["lane"], i["color"]) for i in entry["inlets"]],
                         [("", False, "", ""), ("", False, "lane9", "FF8800FF")])
        self.assertEqual(entry["text"], "Switch_1\n"
                                        "Inlet A (AMS_1): moving, empty\n"
                                        "Inlet B (Turtle_1, Bambu_AMS_1): moving, lane9 loaded\n"
                                        "The switch is not answering")
        switch.calibrated = False
        self.assertEqual(trays.switch_text(switch).splitlines()[-2:],
                         ["The switch is not answering", "Tube lengths not set: run AFC Calibration"])

    def test_an_outlet_not_in_use(self):
        snap = switch_snapshot()
        switch = snap.switches[0]
        switch.outlets[1].extruder = ""
        switch.inlets[0].filament, switch.inlets[1].lane, switch.inlets[1].units = True, "", []
        entry, = trays.switches_json(snap)
        self.assertEqual(entry["outlets"], [{"letter": "A", "extruder": "extruder4", "toolhead": 4},
                                            {"letter": "B", "extruder": "", "toolhead": -1}])
        self.assertEqual(entry["inlets"][1], {"letter": "B", "outlet": "B", "filament": True, "lane": "",
                                              "color": "", "units": []})
        self.assertEqual(entry["text"], "Switch_1\n"
                                        "Inlet A (AMS_1): outlet A, extruder4, holds filament\n"
                                        "Inlet B (no unit): outlet B, no extruder, holds filament")

    def test_text_of_a_switch_not_calibrated(self):
        switch = switch_snapshot().switches[0]
        switch.calibrated = False
        switch.inlets[0].outlet, switch.inlets[1].outlet = "B", "A"  # crossed
        self.assertEqual(trays.switch_text(switch), "Switch_1\n"
                                                    "Inlet A (AMS_1): outlet B, extruder5, empty\n"
                                                    "Inlet B (Turtle_1, Bambu_AMS_1): outlet A, extruder4, lane9 loaded\n"
                                                    "Tube lengths not set: run AFC Calibration")

    def test_color_of_the_lane_loaded_through_an_inlet(self):
        snap = switch_snapshot()
        inlet = snap.switches[0].inlets[1]
        for lane, color in (("lane9", "FF8800FF"), ("lane8", ""), ("lane77", ""), ("", "")):
            inlet.lane = lane  # lane8 has no color; lane77 is no lane of AFC's
            with self.subTest(lane=lane):
                self.assertEqual(trays.switches_json(snap)[0]["inlets"][1]["color"], color)
        self.assertEqual(self.trays_by_tool(snap)[8]["tray_color"], "00000000")

    def test_units_say_their_switch_inlet(self):
        snap = switch_snapshot()
        ams = trays.ams_json(snap, {}, by_unit=True)["ams"]
        self.assertEqual([(u["unit_name"], u.get("switch"), u.get("switch_inlet")) for u in ams],
                         [("AMS_1", 0, "A"), ("Turtle_1", 0, "B"), ("Ace_1", None, None), ("Bambu_AMS_1", 0, "B")])
        self.assertGreaterEqual(int(ams[3]["id"]), trays.HT_ID)  # the unit of one lane, an AMS HT
        self.assertNotIn("switch", ams[2])
        self.assertNotIn("switch_inlet", ams[2])
        # By T number a unit on screen is no AFC unit.
        for unit in trays.ams_json(snap, {})["ams"]:
            self.assertNotIn("switch", unit)
            self.assertNotIn("switch_inlet", unit)

    def test_each_part_of_a_split_unit_and_a_second_switch(self):
        snap = switch_snapshot()
        names = ["lane%d" % n for n in (13, 14, 15)]
        snap.lanes += [loaded(name, 13 + i, unit="Turtle_1") for i, name in enumerate(names)]
        snap.find_unit("Turtle_1").lanes += names
        snap.switches.append(Switch("Switch_2", True, True, [SwitchInlet("A", "A"), SwitchInlet("B", "B", units=["Ace_1"])],
                                    [SwitchOutlet("A", "extruder"), SwitchOutlet("B", "extruder1")]))
        ams = trays.ams_json(snap, {}, by_unit=True)["ams"]
        self.assertEqual([(u["unit_name"], u.get("switch"), u.get("switch_inlet")) for u in ams],
                         [("AMS_1", 0, "A"), ("Turtle_1-1", 0, "B"), ("Turtle_1-2", 0, "B"), ("Ace_1", 1, "B"),
                          ("Bambu_AMS_1", 0, "B")])
        self.assertEqual([entry["name"] for entry in trays.switches_json(snap)], ["Switch_1", "Switch_2"])

    def test_trays_say_the_toolheads_of_their_switch(self):
        snap = switch_snapshot()
        for by_unit in (True, False):
            by_tool = self.trays_by_tool(snap, by_unit)
            with self.subTest(by_unit=by_unit):
                self.assertEqual({tool: tray.get("switch_toolheads") for tool, tray in by_tool.items()
                                  if "switch_toolheads" in tray},
                                 {4: [4, 5], 5: [4, 5], 8: [4, 5], 9: [4, 5], 12: [4, 5]})  # lane5's empty tray too
                self.assertNotIn("switch_toolheads", by_tool[0])  # the ACE is on no switch
        snap.switches[0].outlets = [SwitchOutlet("A", "extruder5"), SwitchOutlet("B", "extruder4")]
        self.assertEqual(self.trays_by_tool(snap)[9]["switch_toolheads"], [5, 4])  # outlet A's toolhead first

    def test_lanes_say_their_switch_and_the_toolheads_it_reaches(self):
        def lanes(snap):
            return {lane["name"]: [lane.get("switch"), lane.get("switch_inlet"), lane.get("switch_toolheads")]
                    for lane in trays.lanes_json(snap, trays.Layout([]))}

        snap = switch_snapshot()
        self.assertEqual(lanes(snap), {"lane4": [0, "A", [4, 5]], "lane5": [0, "A", [4, 5]], "lane8": [0, "B", [4, 5]],
                                       "lane9": [0, "B", [4, 5]], "lane12": [0, "B", [4, 5]],
                                       "ace0": [None, None, None], "ace1": [None, None, None]})
        # A switch that cannot move its lanes still holds one of an inlet's lanes at a time.
        snap.switches[0].calibrated = False
        self.assertEqual(lanes(snap)["lane4"], [0, "A", None])
        self.assertEqual(lanes(snap)["lane12"], [0, "B", None])

    def test_no_toolheads_from_a_switch_that_cannot_move_the_lane(self):
        def changed(**values):
            snap = switch_snapshot()
            for key, value in values.items():
                setattr(snap.switches[0], key, value)
            return snap

        for name, snap in (("not answering", changed(answering=False)), ("not calibrated", changed(calibrated=False)),
                           ("an outlet not in use", changed(outlets=[SwitchOutlet("A", "extruder4"), SwitchOutlet("B")])),
                           ("an outlet's extruder is no toolhead",
                            changed(outlets=[SwitchOutlet("A", "extruder4"), SwitchOutlet("B", "spare")])),
                           ("lanes on no switch", changed(lanes={})), ("no outlets", changed(outlets=[]))):
            with self.subTest(name):
                self.assertFalse([t for t in self.trays_by_tool(snap).values() if "switch_toolheads" in t])
        plain = switch_snapshot()
        plain.switches = []
        with_switch, without = trays.ams_json(switch_snapshot(), {}, by_unit=True), trays.ams_json(plain, {}, by_unit=True)
        for unit in with_switch["ams"]:
            unit.pop("switch", None), unit.pop("switch_inlet", None)
            for tray in unit["tray"]:
                tray.pop("switch_toolheads", None)
        self.assertEqual(with_switch, without)  # nothing else changes with a switch


class RefillGroupTest(unittest.TestCase):
    def test_runout_chains_by_t_number(self):
        snap = Snapshot(present=True, lanes=[loaded("lane1", 0, runout_lane="lane2"), loaded("lane2", 1, runout_lane="lane3"),
                                             loaded("lane3", 5), loaded("lane4", 2), loaded("lane5", 20, runout_lane="lane4"),
                                             loaded("lane6", 3, runout_lane="nowhere")])
        # lane1 -> lane2 -> lane3 is one group; lane5's tray 20 is past Bambu's masks, which leaves lane4 alone.
        self.assertEqual(trays.refill_groups(snap, trays.layout(snap)), [0b100011])

    def test_by_unit_groups_reach_ams_ht_units(self):
        snap = units_snapshot()
        snap.find_lane("lane1").runout_lane = "lane12"
        snap.find_lane("ace3").runout_lane = "extruder1"
        shown = trays.layout(snap, by_unit=True)
        # lane1 is tray 0 and lane12 the HT at 130 (bit 18); ace3 is tray 7 and extruder1 the HT at 128 (bit 16).
        self.assertEqual(sorted(trays.refill_groups(snap, shown)), [(1 << 16) | (1 << 7), (1 << 18) | 1])

    def test_wide_groups_reach_every_unit(self):
        # The AFC build's masks: a tray of the sixth unit and an AMS HT past Bambu's eight.
        lanes, units = [], []
        for n in range(6):
            names = ["u%d_%d" % (n, i) for i in range(4)]
            lanes += [loaded(name, n * 4 + i, unit="Unit_%d" % n) for i, name in enumerate(names)]
            units.append(Unit("Unit_%d" % n, "Box_Turtle", names))
        for n in range(10):
            lanes.append(loaded("one%d" % n, 24 + n, unit="One_%d" % n))
            units.append(Unit("One_%d" % n, "Box_Turtle", ["one%d" % n]))
        snap = Snapshot(present=True, lanes=lanes, units=units)
        snap.find_lane("u5_3").runout_lane = "one9"
        shown = trays.layout(snap, by_unit=True, wide=True)
        self.assertEqual(shown.tray(33), 137)
        self.assertEqual(trays.refill_groups(snap, shown), [(1 << 23) | (1 << 57)])

    def test_no_runout_lanes(self):
        self.assertEqual(trays.refill_groups(units_snapshot(), trays.layout(units_snapshot())), [])


class MappingTest(unittest.TestCase):
    def test_tray_ids(self):
        self.assertEqual(trays.mapping_from_print("[4, 0, -1]", "", 3), {0: 4, 1: 0})

    def test_unit_and_slot(self):
        second = json.dumps([{"ams_id": 1, "slot_id": 2}, {"ams_id": 255, "slot_id": 255}])
        self.assertEqual(trays.mapping_from_print("[-1, -1]", second, 2), {0: 6})

    def test_nothing_usable(self):
        self.assertEqual(trays.mapping_from_print("not json", "{}", 2), {})
        self.assertEqual(trays.mapping_from_print("", "", 0), {})


if __name__ == "__main__":
    unittest.main()


def lane(name, tool, material, color, head=0, filament=True):
    return Lane(name=name, maps=["T%d" % tool], material=material, color=color, extruder_index=head,
                prep=filament, load=filament)


class AutoMappingTest(unittest.TestCase):
    """A Multi-device send: each printer picks its own lanes."""

    def mapping(self, lanes, types, colors, heads=(), used=None):
        snapshot = Snapshot(present=True, lanes=lanes)
        return trays.auto_mapping(snapshot, used if used is not None else list(range(len(types))),
                                  list(types), list(colors), list(heads))

    def test_material_and_color(self):
        lanes = [lane("lane1", 0, "PLA", "#FFFFFF"), lane("lane2", 1, "PLA", "#FF0000"),
                 lane("lane3", 2, "PETG", "#FF0000")]
        # Red PETG and red PLA: each to the lane of its material, though the file numbers them otherwise.
        self.assertEqual(self.mapping(lanes, ["PETG", "PLA"], ["#FF0000", "#FF0000"]), {0: 2, 1: 1})

    def test_closest_color_when_none_is_the_same(self):
        lanes = [lane("lane1", 0, "PLA", "#000000"), lane("lane2", 1, "PLA", "#C00000")]
        self.assertEqual(self.mapping(lanes, ["PLA"], ["#FF0000"]), {0: 1})

    def test_same_color_before_the_sliced_toolhead(self):
        lanes = [lane("lane1", 0, "PLA", "#FFFFFF", head=0), lane("lane2", 1, "PLA", "#FF0000", head=1)]
        self.assertEqual(self.mapping(lanes, ["PLA"], ["#FF0000"], heads=[0]), {0: 1})

    def test_sliced_toolhead_between_two_of_the_same_color(self):
        lanes = [lane("lane1", 0, "PLA", "#FF0000", head=0), lane("lane2", 1, "PLA", "#FF0000", head=1)]
        self.assertEqual(self.mapping(lanes, ["PLA"], ["#FF0000"], heads=[1]), {0: 1})

    def test_own_number_between_equals(self):
        lanes = [lane("lane1", 0, "PLA", "#FF0000"), lane("lane2", 1, "PLA", "#FF0000")]
        self.assertEqual(self.mapping(lanes, ["PLA", "PLA"], ["#FF0000", "#FF0000"]), {0: 0, 1: 1})

    def test_a_lane_once_while_others_are_free(self):
        lanes = [lane("lane1", 0, "PLA", "#FF0000"), lane("lane2", 1, "PLA", "#FFFFFF")]
        self.assertEqual(self.mapping(lanes, ["PLA", "PLA"], ["#FF0000", "#FF1010"]), {0: 0, 1: 1})
        # With one lane of the material, both filaments print from it.
        self.assertEqual(self.mapping(lanes[:1], ["PLA", "PLA"], ["#FF0000", "#FF1010"]), {0: 0, 1: 0})

    def test_material_family(self):
        lanes = [lane("lane1", 3, "PLA+", "#FF0000"), lane("lane2", 4, "PETG", "#FF0000")]
        self.assertEqual(self.mapping(lanes, ["PLA-CF"], ["#FF0000"]), {0: 3})

    def test_no_match_keeps_its_number(self):
        lanes = [lane("lane1", 0, "PLA", "#FF0000"), lane("lane2", 1, "ABS", "#FF0000", filament=False)]
        self.assertEqual(self.mapping(lanes, ["PLA", "ABS"], ["#FF0000", "#FF0000"]), {0: 0})

    def test_only_the_filaments_printed(self):
        lanes = [lane("lane1", 0, "PLA", "#FF0000"), lane("lane2", 1, "PLA", "#00FF00")]
        self.assertEqual(self.mapping(lanes, ["PLA", "PLA"], ["#FF0000", "#00FF00"], used=[1]), {1: 1})
