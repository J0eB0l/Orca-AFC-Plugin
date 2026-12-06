"""The AFC tab: OrcaSlicer's side of the AFC page."""

from __future__ import annotations

import json
import traceback
import webbrowser
from pathlib import Path

import orca

from . import board, presets, protocol, settings, storage, upstream, worker
from . import manager as afc_manager
from .connection import printer_connection
from .moonraker import Moonraker
from .protocol import AFCError

WEB = Path(__file__).resolve().parent / "web"
# The page's commands that match Spoolman filaments to OrcaSlicer's presets, read on the UI thread.
FILAMENT_ID_COMMANDS = ("filament_id_plan",)
# The Log and Updates sheets' commands (official OrcaSlicer), as the printer agent takes them from
# the AFC build's Assistant and Update pages (board.py).
AGENT_COMMANDS = {"clear_log": "clear_agent_log", "device_update": "afc_device_update", "installer": "afc_installer"}
NO_AGENT = ("AFC's log and updates show here while OrcaSlicer is connected to this printer through the AFC agent: "
            "pick AFC (Klipper) as its printer agent and open it on the Device tab.")


def page_html(view: str = "panel", mode: str = "") -> str:
    """index.html with afc.css, afc-icons.js and afc.js put inline, since
    OrcaSlicer loads a plugin page from a string and the page cannot fetch
    files next to it."""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    css = (WEB / "afc.css").read_text(encoding="utf-8")
    icons = (WEB / "afc-icons.js").read_text(encoding="utf-8")
    js = (WEB / "afc.js").read_text(encoding="utf-8")
    setup = "window.AFC_VIEW = %s; window.AFC_MODE = %s;" % (json.dumps(view), json.dumps(mode))
    html = html.replace('<link rel="stylesheet" href="afc.css">', "<style>\n" + css + "</style>")
    html = html.replace('<script src="afc-icons.js"></script>', "<script>\n" + icons + "</script>")
    html = html.replace('<script src="afc-mock.js"></script>\n', "")
    return html.replace('<script src="afc.js"></script>', "<script>" + setup + "</script>\n<script>\n" + js + "</script>")


class AFCPage(orca.pages.PagesPluginCapabilityBase):
    def __init__(self):
        super().__init__()
        self.manager = afc_manager.shared()
        self.worker = worker.shared()
        self.ids = presets.FilamentIds()  # the filament ids of OrcaSlicer's presets, read once each
        self.files = storage.Files()      # the Files sheet's reads
        settings.attach(self)  # the plugin's own switches live in this tab's config

    def get_name(self):
        return "AFC"

    def get_icon(self):
        return str(WEB / "afc.svg")

    def get_icon_only(self):
        # The AFC logo already reads "AFC", so the tab shows it alone (its name is the tooltip).
        # OrcaSlicer builds without this hook show the logo and the name.
        return True

    def get_ui(self):
        return page_html("panel")

    def get_default_config(self):
        return dict({"printer_url": "", "api_key": ""}, **settings.DEFAULTS)

    def on_unload(self):
        settings.attach(None)
        self.worker.stop()

    # Called on the UI thread. Presets are read here; the work goes to the worker.
    def on_message(self, message):
        if not isinstance(message, dict) or "cmd" not in message:
            return
        try:
            config = json.loads(self.get_config() or "{}")
        except ValueError:
            config = {}
        try:
            url, api_key, hint = printer_connection(config if isinstance(config, dict) else {},
                                                    orca.host.preset_bundle())
        except RuntimeError as error:  # OrcaSlicer is starting up or closing
            url, api_key, hint = "", "", str(error)
        client = Moonraker(url, api_key) if url else None
        settings.afc_build()  # read here, on the UI thread, for the worker
        candidates, saving = [], False
        if message.get("cmd") in FILAMENT_ID_COMMANDS:
            try:
                bundle = orca.host.preset_bundle()
                candidates = presets.collect(bundle)
                saving = presets.works_out_ids(bundle.current_printer_preset())
            except Exception:  # starting up or closing: nothing matches
                pass
        self.worker.submit(lambda: self._answer(message, client, hint, candidates, saving))

    def _answer(self, message: dict, client, hint: str, candidates: list, saving: bool = False) -> None:
        afc_id = message.get("afc_id")
        try:
            data = self._handle(str(message.get("cmd")), message.get("params") or {}, client, hint, candidates, saving)
            self.post_message({"afc_id": afc_id, "ok": True, "data": data})
        except AFCError as error:
            self.post_message({"afc_id": afc_id, "ok": False, "message": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.post_message({"afc_id": afc_id, "ok": False, "message": "AFC plugin error: %s" % error})

    def _handle(self, cmd: str, params: dict, client, hint: str, candidates: list = (), saving: bool = False):
        manager = self.manager
        printer = client.url if client else ""
        if cmd in FILAMENT_ID_COMMANDS:
            if client is None:
                raise AFCError(hint or "The printer is not connected")
            spoolman = protocol.spoolman_for_printer(manager.snapshot.spoolman_url, printer)
            rows, error = manager.filament_id_plan(client, list(candidates), self.ids, spoolman)
            if error:
                raise AFCError(error)
            # `saving`: "Match and save filament IDs" is on, so a sync writes the missing ids.
            return {"rows": rows, "saving": saving}
        if cmd == "get_settings":
            # afc_build: the Settings sheet shows the switches that apply in this build.
            return dict(settings.current(), afc_build=settings.afc_build())
        if cmd == "set_settings":
            try:
                return dict(settings.save(params), afc_build=settings.afc_build())
            except RuntimeError as error:
                raise AFCError(str(error))
        if cmd == "get_state":
            error = manager.refresh(client) if client and params.get("refresh", True) else ""
            # afc_build: official OrcaSlicer gets the Files, Log and Updates sheets.
            return dict(manager.state(printer, hint, error), afc_build=settings.afc_build())
        if cmd == "get_pages":
            agent = board.agent()
            view = agent.page_view(printer) if agent is not None and printer else None
            return dict(view, agent=True) if view is not None else {"agent": False, "hint": hint or NO_AGENT}
        if cmd in AGENT_COMMANDS:
            agent = board.agent()
            job = dict(params, command=AGENT_COMMANDS[cmd])
            code = agent.page_command(printer, job) if agent is not None and printer else -1
            if code == -1:
                raise AFCError(hint or NO_AGENT)
            if code != 0:
                raise AFCError("The printer can't do that now")
            return {}
        if cmd == "open_github":
            webbrowser.open(upstream.REPO)
            return {}
        if cmd in ("list_files", "file_thumbs", "print_file", "delete_file", "open_file"):
            if client is None:
                raise AFCError(hint or "The printer is not connected")
            return self._files(cmd, params, client)
        if cmd == "open_spoolman":
            url = protocol.spoolman_for_printer(manager.snapshot.spoolman_url, printer)
            if not url:
                raise AFCError("AFC did not report a Spoolman address")
            spool = params.get("spool_id")
            webbrowser.open(protocol.spoolman_page(url, spool if protocol._is_integer(spool) else 0))
            return {}
        commands = {
            "edit_lane": manager.edit_lane,
            "set_runout": manager.set_runout,
            "set_backup": manager.set_backup,
            "lane_action": manager.lane_action,
            "dry": manager.dry,
            "apply_mapping": manager.apply_mapping,
            "set_print_options": manager.set_print_options,
        }
        if cmd not in commands:
            raise AFCError("unknown command " + cmd)
        if client is None:
            raise AFCError(hint or "The printer is not connected")
        error = commands[cmd](client, params)
        # What the printer has now, with the error (if any) for the page to show.
        refresh_error = manager.refresh(client)
        return manager.state(printer, hint, error or refresh_error)

    def _files(self, cmd: str, params: dict, client):
        """The Files sheet's commands (storage.py), and Download on the Log sheet."""
        root, path = params.get("root"), params.get("path")
        if cmd == "list_files":
            return {"rows": self.files.list(client, root)}
        if cmd == "file_thumbs":
            return {"thumbs": self.files.thumbs(client, params.get("keys"))}
        if cmd == "print_file":
            storage.start(client, path)
            return {}
        if cmd == "delete_file":
            storage.delete(client, root, path)
            return {}
        # open_file: AFC.log comes as the log sheet names it, "logs/<its path there>".
        if root == "logs" and isinstance(path, str) and path.startswith("logs/") and storage.valid_log(path[5:]):
            webbrowser.open(storage.file_url(client, "logs", path[5:]))
        elif storage.valid(root, path):
            webbrowser.open(storage.file_url(client, root, path))
        else:
            raise AFCError("No such file")
        return {}
