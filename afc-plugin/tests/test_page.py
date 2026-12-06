"""The AFC tab as OrcaSlicer drives it: the page HTML, the printer address
and the page's messages through the worker thread."""

import json
import unittest
from unittest import mock

import fake_orca
from fake_moonraker import FakeMoonraker
from orca_afc import page as afc_page
from orca_afc.page import AFCPage, page_html, printer_connection
from orca_afc.postprocess import AFCGcode
from test_protocol import webhook_fixture

orca = fake_orca.orca


class PageHtmlTest(unittest.TestCase):
    def test_assets_inline(self):
        html = page_html("panel")
        self.assertNotIn('href="afc.css"', html)
        self.assertNotIn('src="afc-mock.js"', html)
        self.assertNotIn('src="afc.js"', html)
        self.assertNotIn('src="afc-icons.js"', html)
        self.assertLess(html.index("window.AFC_ICONS"), html.index("orca.onMessage"))
        self.assertIn("<style>", html)
        self.assertIn('window.AFC_VIEW = "panel"; window.AFC_MODE = "";', html)
        self.assertIn("orca.onMessage", html)
        self.assertLess(html.index("window.AFC_VIEW"), html.index("orca.onMessage"))

    def test_popup_mode(self):
        self.assertIn('window.AFC_VIEW = "print"; window.AFC_MODE = "upload";', page_html("print", "upload"))


class PrinterConnectionTest(unittest.TestCase):
    def connection(self, printer, config=None):
        return printer_connection(config or {}, fake_orca.PresetBundle(printer))

    def test_preset(self):
        self.assertEqual(self.connection({"host_type": "moonraker", "print_host": "192.168.1.20:7125",
                                          "printhost_apikey": "k"}), ("http://192.168.1.20:7125", "k", ""))
        # The U1 profile connects as OctoPrint; Moonraker answers it.
        self.assertEqual(self.connection({"host_type": "octoprint", "print_host": "http://u1.local"})[0],
                         "http://u1.local")

    def test_config_wins(self):
        self.assertEqual(self.connection(None, {"printer_url": "10.0.0.5", "api_key": "x"}),
                         ("http://10.0.0.5", "x", ""))

    def test_hints(self):
        self.assertEqual(self.connection(None), ("", "", "OrcaSlicer has no printer selected."))
        url, _, hint = self.connection({"host_type": "prusalink", "print_host": "1.2.3.4"})
        self.assertEqual(url, "")
        self.assertIn("connects as prusalink", hint)
        url, _, hint = self.connection({"host_type": "moonraker", "print_host": ""})
        self.assertEqual(url, "")
        self.assertIn("printer_url", hint)


class AFCPageTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMoonraker()
        self.addCleanup(self.fake.close)
        self.fake.webhook = webhook_fixture()
        self.fake.objects = {"AFC": {}, "print_stats": {"state": "standby"}}
        orca.bundle = fake_orca.PresetBundle({"host_type": "moonraker", "print_host": self.fake.url})
        self.page = AFCPage()
        self.addCleanup(self.page.on_unload)

    def ask(self, cmd, params=None, afc_id=1):
        before = len(self.page.posted)
        message = {"afc_id": afc_id, "cmd": cmd}
        if params is not None:
            message["params"] = params
        self.page.on_message(message)
        answer = self.page.wait_posted(before + 1)[before]
        self.assertEqual(answer["afc_id"], afc_id)
        return answer

    def test_tab(self):
        self.assertEqual(self.page.get_name(), "AFC")
        self.assertTrue(self.page.get_icon().endswith("afc.svg"))
        self.assertTrue(self.page.get_icon_only())
        self.assertIn("<style>", self.page.get_ui())
        self.assertEqual(self.page.get_default_config(),
                         {"printer_url": "", "api_key": "", "suggest_settings": True, "filament_ids": False,
                          "print_checks": True})

    def test_get_state(self):
        answer = self.ask("get_state", afc_id=7)
        self.assertTrue(answer["ok"])
        self.assertTrue(answer["data"]["connected"])
        self.assertEqual(len(answer["data"]["afc"]["lanes"]), 4)

    def test_filament_id_plan_lists_spoolman_filaments(self):
        self.fake.filaments = [{"id": 5, "name": "Mystery PLA", "material": "PLA", "vendor": None, "extra": {}}]
        answer = self.ask("filament_id_plan")
        self.assertTrue(answer["ok"])
        self.assertEqual([(r["filament"], r["state"]) for r in answer["data"]["rows"]], [(5, "none")])
        self.assertFalse(answer["data"]["saving"])  # "Match and save filament IDs" is off by default

    def test_filament_id_plan_says_ids_are_saved_with_the_switch_on(self):
        self.assertEqual(self.ask("set_settings", {"filament_ids": True})["data"],
                         {"suggest_settings": True, "filament_ids": True, "print_checks": True, "afc_build": False})
        self.fake.filaments = []
        self.assertTrue(self.ask("filament_id_plan")["data"]["saving"])

    def test_settings_live_in_the_tab_config(self):
        on = {"suggest_settings": True, "filament_ids": False, "print_checks": True}
        self.assertEqual(self.ask("get_settings")["data"], dict(on, afc_build=False))
        self.ask("set_settings", {"suggest_settings": False, "other": 1})
        self.assertEqual(json.loads(self.page.get_config()), dict(on, suggest_settings=False))
        self.assertEqual(self.ask("get_settings")["data"], dict(on, suggest_settings=False, afc_build=False))

    def test_settings_say_the_afc_build(self):
        fake_orca.build(self, "2.5.3+afc1")
        self.assertTrue(self.ask("get_settings")["data"]["afc_build"])

    def test_lane_action(self):
        self.ask("get_state")
        answer = self.ask("lane_action", {"lane": "lane1", "action": "load"}, afc_id=2)
        self.assertTrue(answer["ok"])
        self.assertNotIn("error", answer["data"])
        self.assertTrue(self.page.manager.wait_lane_move(5))
        self.assertEqual(self.fake.scripts, ["CHANGE_TOOL LANE=lane1"])

    def test_command_error_comes_back_with_the_state(self):
        self.ask("get_state")
        self.fake.objects["print_stats"]["state"] = "printing"
        answer = self.ask("lane_action", {"lane": "lane1", "action": "load"})
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["data"]["error"], "The printer is printing; lane moves wait until it is idle")
        self.assertTrue(answer["data"]["afc"]["present"])

    def test_refused(self):
        self.ask("get_state")
        answer = self.ask("edit_lane", {"lane": "lane2", "changes": {"material": "PLA\nM112"}})
        self.assertFalse(answer["ok"])
        self.assertIn("material", answer["message"])
        self.assertEqual(self.ask("reboot")["message"], "unknown command reboot")
        self.assertEqual(self.fake.scripts, [])

    def test_no_printer(self):
        orca.bundle = fake_orca.PresetBundle(None)
        answer = self.ask("get_state")
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["data"], {"connected": False, "afc": answer["data"]["afc"],
                                          "hint": "OrcaSlicer has no printer selected.", "afc_build": False})
        self.assertFalse(answer["data"]["afc"]["present"])
        answer = self.ask("edit_lane", {"lane": "lane2", "changes": {"weight": 1}})
        self.assertEqual((answer["ok"], answer["message"]), (False, "OrcaSlicer has no printer selected."))

    def test_orca_closing(self):
        orca.bundle = RuntimeError("OrcaSlicer is closing")
        answer = self.ask("get_state")
        self.assertEqual((answer["data"]["connected"], answer["data"]["hint"]), (False, "OrcaSlicer is closing"))

    def test_config_address(self):
        orca.bundle = fake_orca.PresetBundle(None)
        self.page.save_config(json.dumps({"printer_url": self.fake.url}))
        self.assertTrue(self.ask("get_state")["data"]["afc"]["present"])

    def test_open_spoolman(self):
        self.ask("get_state")
        with mock.patch.object(afc_page.webbrowser, "open") as browser:
            self.assertTrue(self.ask("open_spoolman", {"spool_id": 12})["ok"])
            self.assertTrue(self.ask("open_spoolman", {"spool_id": "12;x"})["ok"])
        self.assertEqual([c.args[0] for c in browser.call_args_list],
                         ["http://spoolman:7912/spool/show/12", "http://spoolman:7912/spool"])

    def test_spoolman_on_the_printer(self):
        # AFC reports Spoolman as the printer sees it; from this computer that is the printer's address.
        self.fake.webhook["status:"]["AFC"]["system"]["spoolman"] = "http://localhost:7912"
        self.ask("get_state")
        with mock.patch.object(afc_page.webbrowser, "open") as browser:
            self.assertTrue(self.ask("open_spoolman", {"spool_id": 12})["ok"])
        self.assertEqual(browser.call_args.args[0], "http://127.0.0.1:7912/spool/show/12")

    def test_the_state_says_the_afc_build(self):
        # Official OrcaSlicer gets the Files, Log and Updates sheets; the AFC build has them on its Device tab.
        self.assertFalse(self.ask("get_state")["data"]["afc_build"])
        fake_orca.build(self, "2.5.3+afc1")
        self.assertTrue(self.ask("get_state")["data"]["afc_build"])

    def test_log_and_updates_without_the_agent(self):
        self.assertEqual(self.ask("get_pages")["data"], {"agent": False, "hint": afc_page.NO_AGENT})
        answer = self.ask("clear_log")
        self.assertEqual((answer["ok"], answer["message"]), (False, afc_page.NO_AGENT))

    def test_log_and_updates_from_the_agent(self):
        class Agent:
            code = 0
            jobs = []

            def page_view(self, url):
                return {"agent_log": {"lines": []}, "window": {}, "url": url}

            def page_command(self, url, job):
                self.jobs.append((url, job))
                return self.code

        agent = Agent()
        afc_page.board.attach(agent)
        self.addCleanup(afc_page.board.detach, agent)
        self.assertEqual(self.ask("get_pages")["data"],
                         {"agent_log": {"lines": []}, "window": {}, "url": self.fake.url, "agent": True})
        self.assertTrue(self.ask("clear_log")["ok"])
        self.assertTrue(self.ask("device_update", {"device": "bridge1"})["ok"])
        self.assertTrue(self.ask("installer", {"action": "start", "mode": "update"})["ok"])
        self.assertEqual(agent.jobs, [
            (self.fake.url, {"command": "clear_agent_log"}),
            (self.fake.url, {"device": "bridge1", "command": "afc_device_update"}),
            (self.fake.url, {"action": "start", "mode": "update", "command": "afc_installer"})])
        agent.code = 2
        answer = self.ask("device_update", {"device": "bridge1", "command": "gcode_line"})
        self.assertEqual((answer["ok"], answer["message"]), (False, "The printer can't do that now"))
        self.assertEqual(agent.jobs[-1][1]["command"], "afc_device_update")

    def test_files(self):
        self.fake.listed["gcodes"] = [{"path": "benchy.gcode", "modified": 2.0, "size": 10}]
        rows = self.ask("list_files", {"root": "gcodes"})["data"]["rows"]
        self.assertEqual([(r["path"], r["key"]) for r in rows], [("benchy.gcode", "benchy.gcode@2")])
        self.assertEqual(self.ask("file_thumbs", {"keys": ["benchy.gcode@2"]})["data"], {"thumbs": {"benchy.gcode@2": ""}})
        self.assertTrue(self.ask("print_file", {"path": "benchy.gcode"})["ok"])
        self.assertEqual(self.fake.started, ["benchy.gcode"])
        self.assertTrue(self.ask("delete_file", {"root": "gcodes", "path": "benchy.gcode"})["ok"])
        self.assertEqual(self.fake.listed["gcodes"], [])

    def test_download(self):
        with mock.patch.object(afc_page.webbrowser, "open") as browser:
            self.assertTrue(self.ask("open_file", {"root": "gcodes", "path": "parts/benchy.gcode"})["ok"])
            self.assertTrue(self.ask("open_file", {"root": "logs", "path": "logs/klippylogs/AFC.log"})["ok"])
            for params in ({"root": "logs", "path": "logs/../printer.cfg.log"}, {"root": "logs", "path": "AFC.log"},
                           {"root": "config", "path": "printer.cfg"}, {"root": "gcodes", "path": "../x.gcode"}):
                answer = self.ask("open_file", params)
                self.assertEqual((answer["ok"], answer["message"]), (False, "No such file"), params)
        self.assertEqual([c.args[0] for c in browser.call_args_list],
                         [self.fake.url + "/server/files/gcodes/parts/benchy.gcode",
                          self.fake.url + "/server/files/logs/klippylogs/AFC.log"])

    def test_files_without_a_printer(self):
        orca.bundle = fake_orca.PresetBundle(None)
        answer = self.ask("list_files", {"root": "gcodes"})
        self.assertEqual((answer["ok"], answer["message"]), (False, "OrcaSlicer has no printer selected."))

    def test_answers_in_order(self):
        for i in range(5):
            self.page.on_message({"afc_id": i, "cmd": "get_state", "params": {"refresh": i == 0}})
        self.assertEqual([m["afc_id"] for m in self.page.wait_posted(5)], [0, 1, 2, 3, 4])
        self.assertEqual(self.fake.paths().count("/printer/afc/status"), 1)

    def test_ignores_other_messages(self):
        self.page.on_message("hello")
        self.page.on_message({"afc_id": 1})
        self.assertEqual(self.page.posted, [])

    def test_unload_stops_the_worker(self):
        self.ask("get_state")
        thread = self.page.worker._thread
        self.page.on_unload()
        thread.join(5)
        self.assertFalse(thread.is_alive())


class PluginEntryTest(unittest.TestCase):
    def test_registers_the_tab_the_gcode_step_and_the_agent(self):
        import orca_afc
        from orca_afc.agent import AFCAgent
        self.assertIn(orca_afc.AFCPlugin, orca.plugins)
        orca.capabilities.clear()
        orca_afc.AFCPlugin().register_capabilities()
        self.assertEqual(orca.capabilities, [AFCPage, AFCGcode, AFCAgent])


if __name__ == "__main__":
    unittest.main()
