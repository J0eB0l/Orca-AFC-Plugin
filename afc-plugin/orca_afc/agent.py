"""The AFC printer agent: OrcaSlicer's Device tab, filament sync and print
dialog for a Klipper printer that runs AFC.

OrcaSlicer talks to the printer through this agent as it talks to a Bambu
printer on the LAN, in Bambu's JSON messages:

- AFC's lanes are the printer's AMS trays, one tray per T number, in AMS
  units by T number or, for the AFC build of OrcaSlicer, by AFC unit (trays.py).
  Each loaded tray describes its spool, so filament sync picks (or makes) the
  spool's own preset, and names the filament id of the preset that fits it
  best, which an OrcaSlicer without spool presets picks instead (presets.py).
- The Device tab's controls run AFC's own commands (controls.py).
- A print from the print dialog prints each filament from the tray the dialog
  picked for it: the file's tool changes are renumbered to those T numbers,
  with AFC's lane-change purges and spool flow K written in (gcode.py), and the
  file goes to Moonraker and starts.

OrcaSlicer calls the agent on its UI thread (connecting, messages) and on its
print job threads (prints). It checks the network, file and thread work a
plugin does in those calls and refuses it off the UI thread, so the work runs
on the agent's own threads, started while connecting, and what OrcaSlicer must
hear on its UI thread goes through its queue_on_main.
"""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import threading
import time
import traceback
import urllib.parse
import zipfile
from dataclasses import dataclass, field, replace

import orca

from . import (afclog, bambu_ids, board, controls, devices, gcode, installer, keepouts, layout, offers, presets, printcheck,
               prompt, protocol, runout, stage, swaptimes, trays, units, upstream)
from . import settings as prefs  # prepare() and others name a FileSettings `settings`
from .manager import LANE_MOVE_TIMEOUT, AFCManager
from .moonraker import GatewayTimeout, Moonraker, MoonrakerError, PrinterUnreachable, base_url, opens_without_key
from .protocol import AFCError
from .worker import Worker

AGENT_ID = "afc"
POLL = 5.0            # seconds between status pushes
PRESETS_EVERY = 60.0  # seconds between reads of OrcaSlicer's filament presets
LOST_AFTER = 3        # failed reads in a row before OrcaSlicer hears the printer is gone
WATCH_RETRY = 30.0    # seconds between tries of a watched printer that is off (Multi-device)
JOB_RETRY = 30.0      # seconds before a print file's metadata is asked for again while Moonraker has none
CAMERA_EVERY = 60.0   # seconds between reads of Moonraker's webcam list
RESONANCE_MACRO = "gcode_macro PRINT_START"  # takes RESONANCE_CHECK= when it has this variable
RESONANCE_VARIABLE = "resonance_check"
TIMELAPSE_MACRO = "gcode_macro " + gcode.TIMELAPSE_FRAME  # moonraker-timelapse's macro in Klipper
LOG_EVERY = 10.0     # seconds between reads of AFC.log for the Assistant page
SHELF_EVERY = 60.0   # seconds between reads of Spoolman's filaments for their own presets
CLEAR_MAX = 50       # AFC_CLEAR_MESSAGE sent at most per Clear
DB_NAMESPACE = protocol.DB_NAMESPACE  # the agent's own items in Moonraker's database
# What a push gives the AFC build's Assistant and Update pages, which the AFC tab shows in official OrcaSlicer (board.py).
PAGE_FIELDS = ("agent_log", "afc_version", "afc_devices", "afc_installer")
PAGE_COMMANDS = ("clear_agent_log", "afc_device_update", "afc_installer")  # ... and their commands
STATS_EVERY = 30.0    # seconds between reads of AFC's change times (swaptimes.py)
NOZZLES_EVERY = 600.0  # seconds between reads of the toolheads' nozzle sizes in Klipper's config
NOZZLES_KEY = "nozzles"  # the nozzles set in Printer Parts, in the agent's database items
# Printer Parts' nozzle types, OrcaSlicer's names for them (NozzleType).
NOZZLE_TYPES = ("hardened_steel", "stainless_steel", "tungsten_carbide", "brass")
NOZZLE_FLOWS = ("Standard", "High Flow")  # OrcaSlicer's nozzle_volume_type names
TRAY_RELEASE_S = 12.0  # seconds a tray that left the toolhead is still named, its switch off
PROBE_LINES = 40       # newest G-code store lines read for bed probing each push while printing

# What OrcaSlicer sends as the access code when the printer's API key is empty.
NO_ACCESS_CODE = "88888888"

# OrcaSlicer's result codes and print stages (bambu_networking.hpp).
SUCCESS = 0
FAILED = -1
ERR_FILE_NOT_EXIST = -14
ERR_CANCELED = -18
ERR_INVALID_RESULT = -19
ERR_UPLOAD_FAILED = -4020
ERR_START_FAILED = -4030
# The printer has no hardware for a Device tab control (IPrinterAgent.hpp).
ERR_CAP_NOT_AVAILABLE = -7020
CONNECT_OK, CONNECT_LOST = 0, 2
# The print job shows these; its "finished" stage counts down to the Device tab
# itself once the agent returns, so the agent never sends that one.
STAGE_CREATE, STAGE_UPLOAD, STAGE_SENDING = 0, 1, 3

# home_flag bits: the storage OrcaSlicer prints from (bits 8-9, 1 = normal), and
# the print dialog's flow and pressure advance calibration switches.
SD_CARD_NORMAL = 1 << 8
# AMS filament backup is on: a print sent from OrcaSlicer links matching spools (runout.auto_links()).
AUTO_REFILL = 1 << 10
FLOW_CALIBRATION = 1 << 15
PA_CALIBRATION = 1 << 16
# flag3 bit: the printer takes up to 32 filaments. Without it the print dialog
# refuses a file with more than 16, the limit of Bambu's older firmware.
FILAMENTS_32 = 1 << 17
# flag3 bit: a tray's filament may be set while printing (AFC takes a lane edit any time).
FILAMENT_EDIT_PRINTING = 1 << 3

_STATES = {"printing": "RUNNING", "paused": "PAUSE", "complete": "FINISH", "error": "FAILED", "cancelled": "FAILED"}
_STAGES = {"printing": 1, "paused": 2, "complete": 3, "error": 4}
_PRINT_ENDPOINTS = {"pause": "/printer/print/pause", "resume": "/printer/print/resume", "stop": "/printer/print/cancel"}


def _first(value) -> str:
    return presets._first(value)


# ------------------------------------------------------------------ the printer's model


def printer_model(bundle, preset=None) -> tuple:
    """(printer_model, the file of a system printer preset: the one the
    printer preset (the selected one unless given) comes from, else any,
    which shows where the vendors' profiles are), read on OrcaSlicer's UI
    thread."""
    if preset is None:
        preset = bundle.current_printer_preset() if bundle is not None else None
    if preset is None:
        return "", ""
    model = _first(preset.config_value("printer_model"))
    seen = set()
    while preset is not None and not preset.is_system and preset.name not in seen:
        seen.add(preset.name)
        parent = _first(preset.config_value("inherits"))
        preset = bundle.printers.find_preset(parent) if parent else None
    if preset is not None and preset.file:
        return model, str(preset.file)
    printers = bundle.printers
    for index in range(printers.size()):
        other = printers.preset(index)
        if other is not None and other.is_system and other.file:
            return model, str(other.file)
    return model, ""


def preset_name(bundle, dev_id: str) -> str:
    """The name of the printer preset that prints to the printer at `dev_id`
    (the selected preset first), "" for none; the device list shows it, as
    printers often share a host name. UI thread."""
    if bundle is None:
        return ""
    printers = bundle.printers
    for preset in [bundle.current_printer_preset()] + [printers.preset(i) for i in range(printers.size())]:
        host = _first(preset.config_value("print_host")) if preset is not None else ""
        if host and dev_id_from_address(host, _first(preset.config_value("printhost_port"))) == dev_id:
            return str(preset.name or "")
    return ""


@dataclass
class Watched:
    """A printer preset's printer the agent watches for the Multi-device tab."""
    dev_id: str
    url: str
    access_code: str
    name: str
    model: str
    model_file: str


def printer_url(host: str, port: str, https: bool = False) -> str:
    """Moonraker's address from a print host and port, as OrcaSlicer gives them."""
    if "://" not in host:
        host = ("https://" if https else "http://") + host
    return base_url(host + (":" + port if port and not re.search(r":\d+$", host) else ""))


def same_address(a: str, b: str) -> bool:
    """Whether two Moonraker addresses name the same Moonraker: the AFC tab's,
    from the printer preset, and the one the agent connected to, which
    OrcaSlicer gives as a host and a port (http://u1.local, http://u1.local:80)."""
    def parts(url):
        split = urllib.parse.urlsplit(url or "")
        try:
            port = split.port or {"http": 80, "https": 443}.get(split.scheme)
        except ValueError:
            port = None
        return split.scheme, (split.hostname or "").lower(), port, split.path.rstrip("/")

    return bool(a and b) and parts(a) == parts(b)


def is_afc_preset(preset) -> bool:
    """Whether a printer preset prints through this agent: picked as its
    printer agent, or AFC ticked with no agent picked (OrcaSlicer's
    GUI_App::resolve_printer_agent_id())."""
    agent = _first(preset.config_value("printer_agent"))
    return agent == AGENT_ID if agent else _first(preset.config_value("afc_enabled")).lower() in ("true", "1")


def filament_id_printers(bundle) -> set:
    """The dev ids of the printers that work out filament ids: every printer
    with a preset while "Match and save filament IDs" is on in the AFC tab's
    settings (presets.works_out_ids()). UI thread."""
    out, seen = set(), set()
    printers = bundle.printers if bundle is not None else None
    listed = [printers.preset(i) for i in range(printers.size())] if printers is not None else []
    for preset in [bundle.current_printer_preset() if bundle is not None else None] + listed:
        host = _first(preset.config_value("print_host")) if preset is not None else ""
        if not host:
            continue
        dev_id = dev_id_from_address(host, _first(preset.config_value("printhost_port")))
        if dev_id in seen:
            continue
        seen.add(dev_id)
        if presets.works_out_ids(preset):
            out.add(dev_id)
    return out


def printer_presets(bundle) -> list:
    """Watched() of each printer preset OrcaSlicer puts in this agent's
    device list for the Multi-device tab (GUI_App::add_afc_preset_printers()):
    a visible AFC preset with a print host, one per printer, the first
    preset of a printer naming it. UI thread."""
    out, seen = [], set()
    printers = bundle.printers if bundle is not None else None
    for index in range(printers.size() if printers is not None else 0):
        preset = printers.preset(index)
        if preset is None or preset.is_default or not preset.is_visible or not is_afc_preset(preset):
            continue
        host = _first(preset.config_value("print_host"))
        if not host:
            continue
        port = _first(preset.config_value("printhost_port"))
        dev_id = dev_id_from_address(host, port)
        if dev_id in seen:
            continue
        seen.add(dev_id)
        model, model_file = printer_model(bundle, preset)
        out.append(Watched(dev_id, printer_url(host, port, host.lower().startswith("https://")),
                           _first(preset.config_value("printhost_apikey")) or NO_ACCESS_CODE,
                           str(preset.name or ""), model, model_file))
    return out


def presets_for(bundle, dev_id: str) -> list:
    """The names of the visible printer presets whose print host is the
    printer `dev_id`, as OrcaSlicer orders them. UI thread."""
    out = []
    printers = bundle.printers if bundle is not None else None
    for index in range(printers.size() if printers is not None else 0):
        preset = printers.preset(index)
        if preset is None or preset.is_default or not preset.is_visible:
            continue
        host = _first(preset.config_value("print_host"))
        if host and dev_id_from_address(host, _first(preset.config_value("printhost_port"))) == dev_id:
            out.append(str(preset.name or ""))
    return out


def multi_device() -> bool:
    """Whether Preferences' Multi-device management is on. UI thread."""
    try:
        return bool(orca.host.app_info().get("multi_device"))
    except Exception:  # an OrcaSlicer without it, or starting up or closing
        return False


def _https(bundle) -> bool:
    """The printer preset's address is https (OrcaSlicer hands the agent the host without it)."""
    try:
        preset = bundle.current_printer_preset() if bundle is not None else None
        return preset is not None and _first(preset.config_value("print_host")).lower().startswith("https://")
    except Exception:
        return False


def model_id(model: str, preset_file: str) -> str:
    """The printer model's model_id, which OrcaSlicer matches printers and
    their presets by. Like OrcaSlicer, it looks the model up by name among
    every vendor's models (machine_model_list, the preset's own vendor
    first); the model's own file holds the id. preset_file is a system
    printer preset's file, which shows where the vendors' profiles are."""
    if not model or not preset_file:
        return ""
    machine_dir = os.path.dirname(preset_file)
    vendor_dir = os.path.dirname(machine_dir)
    own = vendor_dir + ".json"
    root = os.path.dirname(vendor_dir)
    try:
        others = sorted(os.path.join(root, name) for name in os.listdir(root) if name.endswith(".json"))
    except OSError:
        others = []
    for vendor_file in [own] + [f for f in others if f != own]:
        vendor = presets._load(vendor_file)
        entries = (vendor.get("machine_model_list") or []) if isinstance(vendor, dict) else []
        files = [os.path.join(vendor_file[:-len(".json")], str(e["sub_path"])) for e in entries
                 if isinstance(e, dict) and e.get("name") == model and e.get("sub_path")]
        if vendor_file == own:
            files.append(os.path.join(machine_dir, model + ".json"))
        for path in files:
            data = presets._load(path)
            if isinstance(data, dict) and data.get("model_id"):
                return str(data["model_id"])
    return ""


def dev_id_from_address(host: str, port: str) -> str:
    """The id OrcaSlicer gives the printer at a print host, as
    MachineObject::dev_id_from_address makes it: "http://10.0.0.5/" with
    port 7125 is "10.0.0.5:7125"."""
    for scheme in ("http://", "https://"):
        if host.startswith(scheme):
            host = host[len(scheme):]
            break
    host = host.split("/", 1)[0]
    if port:
        host = host.split(":", 1)[0] + ":" + port
    return host


def announcement(dev_id: str, name: str, dev_type: str) -> str:
    """The discovery message that puts a printer in OrcaSlicer's device list."""
    return json.dumps({
        "dev_name": name, "dev_id": dev_id, "dev_ip": dev_id, "dev_type": dev_type, "dev_signal": "0",
        "connect_type": "lan", "bind_state": "free", "sec_link": "secure", "ssdp_version": "v1"})


# ------------------------------------------------------------------ messages


def status_query(extruders: list, lights=(), chamber: str = "", fans=()) -> dict:
    # display_status holds the slicer's M73 progress, print_stats.info the layers SET_PRINT_STATS_INFO sets.
    query = {"print_stats": ["state", "filename", "print_duration", "info"], "toolhead": ["homed_axes", "extruder"],
             "heater_bed": ["temperature", "target"], "fan": ["speed"], "virtual_sdcard": ["progress"],
             "display_status": ["progress", "message"], "gcode_move": ["gcode_position", "speed_factor"],
             # What AFC is doing, for the Device tab's stage line (stage.describe()), and whether
             # its installer can run in the Update page's window (installer.summary()).
             "AFC": stage.AFC_FIELDS, installer.OBJECT: installer.SUMMARY}
    # AFC names a U1's toolheads e0..e3; their heaters are Klipper's extruder..extruder3.
    for name in extruders or ["extruder"]:
        query[protocol.klipper_extruder(name)] = ["temperature", "target"]
    if chamber:
        query[chamber] = ["temperature", "target"]
    query.update(controls.light_query(list(lights)))
    query.update(controls.fan_query(list(fans)))
    query.update(controls.reader_query())
    return query


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def toolhead_nozzles(settings) -> list:
    """Each toolhead's nozzle_diameter from Klipper's configfile settings, by
    extruder number (extruder, extruder1, ...), 0 for a number it lacks."""
    sizes = {}
    for name, section in (settings.items() if isinstance(settings, dict) else ()):
        number = re.fullmatch(r"extruder(\d*)", name)
        size = _number(section.get("nozzle_diameter")) if number and isinstance(section, dict) else None
        if size:
            sizes[int(number.group(1) or 0)] = float(size)
    return [sizes.get(i, 0.0) for i in range(max(sizes) + 1)] if sizes else []


LIMIT_KEYS = ("max_velocity", "max_accel", "max_z_velocity", "max_z_accel", "square_corner_velocity")


def klipper_limits(settings) -> dict:
    """The motion limits in Klipper's [printer] section, from its configfile
    settings, for the printer preset's machine limits."""
    section = settings.get("printer") if isinstance(settings, dict) else None
    section = section if isinstance(section, dict) else {}
    return {key: float(section[key]) for key in LIMIT_KEYS if (_number(section.get(key)) or 0) > 0}


def toolhead_parts(sizes: list, saved: dict, extruders=()) -> list:
    """Each toolhead's nozzle for Printer Parts, by extruder number: its AFC
    name, the size, type and flow set there (`saved`, {"<number>": {diameter,
    type, flow}}) or else Klipper's nozzle_diameter (`sizes`, toolhead_nozzles()),
    0 and "" when not known. The toolheads are those Klipper's config or AFC names."""
    names = {}
    for name in extruders or ():
        index = protocol.extruder_index_from_name(name)
        if index >= 0:
            names.setdefault(index, name)
    count = max([len(sizes)] + [i + 1 for i in names])
    parts = []
    for i in range(count):
        mine = saved.get(str(i)) if isinstance(saved, dict) else None
        mine = mine if isinstance(mine, dict) else {}
        size = _number(mine.get("diameter"))
        kind = mine.get("type")
        parts.append({"name": names.get(i, "extruder%s" % (i or "")),
                      "diameter": float(size) if size and size > 0 else (sizes[i] if i < len(sizes) else 0.0),
                      "type": kind if kind in NOZZLE_TYPES else "",
                      "flow": mine.get("flow") if mine.get("flow") in NOZZLE_FLOWS else ""})
    return parts


def job_info(metadata, filename: str, url: str) -> dict:
    """What the Device tab shows of a print besides Klipper's status, from
    Moonraker's metadata for its file: the slicer's time estimate, the layer
    count and heights, and the URL of the largest thumbnail."""
    meta = metadata if isinstance(metadata, dict) else {}
    info = {}
    for key in ("estimated_time", "layer_count", "first_layer_height", "layer_height"):
        value = _number(meta.get(key))
        if value is not None and value > 0:
            info[key] = value
    thumbs = [t for t in meta.get("thumbnails") or [] if isinstance(t, dict) and isinstance(t.get("relative_path"), str)]
    if thumbs and url:
        best = max(thumbs, key=lambda t: _number(t.get("width")) or 0)
        path = posixpath.join(posixpath.dirname(filename), best["relative_path"])
        info["thumbnail_url"] = "%s/server/files/gcodes/%s" % (url, urllib.parse.quote(path))
    return info


def _layers(state: str, stats: dict, position, job: dict):
    """(current layer, total layers) of the print, None when not known. Klipper's
    own count when the file sets it (SET_PRINT_STATS_INFO), else the file's
    layer count with the current layer from the nozzle's height, once the print
    has extruded."""
    info = stats.get("info") if isinstance(stats.get("info"), dict) else {}
    total = _number(info.get("total_layer")) or job.get("layer_count")
    if not total:
        return None
    current = _number(info.get("current_layer"))
    if state == "complete":
        current = total
    elif current is None:
        z = _number(position[2]) if isinstance(position, list) and len(position) > 2 else None
        first, height = job.get("first_layer_height"), job.get("layer_height")
        current = 0
        if z is not None and first and height and (_number(stats.get("print_duration")) or 0) > 0:
            current = math.ceil((z - first) / height + 1 - 1e-6)
    return max(0, min(int(current), int(total))), int(total)


def _prompt_status(prompt_json: dict, objects, snapshot, toolheads: int, probing: bool) -> dict:
    """The Calibration window's prompt, with what the printer is doing while
    OrcaSlicer's G-code runs: the Device tab's stage words (homing, heating,
    AFC loading a lane), "" when they have none."""
    if prompt_json.get("running") and not prompt_json.get("open"):
        status = stage.describe(objects, snapshot, toolheads, probing, active=True)[1]
        return dict(prompt_json, status=status)
    return prompt_json

def push_status(objects: dict, snapshot, filament_ids: dict, extras=None, reading=(), lights=(), job=None,
                by_unit: bool = False, dry_filaments=None, chamber: str = "", swap_times=None,
                nozzles=(), files_url: str = "", timelapse: bool = False, afc_log=None,
                latest=None, wide: bool = False, toolheads: int = 1, probing: bool = False,
                lane_times=None, prompt_json=None, fans=(), flow_calibration: bool = False,
                bed_keepouts=None, shelf=None, device_rows=(), resonance_check: bool = False) -> dict:
    """A push_status message from Klipper's objects (status_query()) and the
    AFC snapshot, None when AFC did not answer (OrcaSlicer keeps the trays it
    has). `extras`, `reading`, `by_unit` and `dry_filaments` go to the trays
    (trays.ams_json()), `lights` are the printer's lights, which the lamp
    shows, `job` the print file's job_info(), `chamber` the Klipper object
    that reads the chamber's temperature (controls.find_chamber()),
    `swap_times` AFC's measured change times (swaptimes.Tracker.times()),
    `nozzles` each toolhead's nozzle (toolhead_parts()), `files_url`
    the printer's Moonraker, whose files the Device tab's Storage page lists,
    `timelapse` whether the printer runs moonraker-timelapse, `afc_log`
    AFC.log for the Assistant page (afclog.view()), `latest` AFC's newest
    versions on GitHub (upstream.read()), `toolheads` how many the printer has
    and `probing` whether it probed its bed since the last push
    (stage.ProbeWatch), for the stage line, `lane_times` each lane's
    changes in AFC.log (swaptimes.lane_samples()) and `prompt_json` the
    console's open prompt (prompt.Watch.json()), for the Calibration window,
    `fans` the printer's fans (controls.find_fans()), for the fan popup, and
    `flow_calibration` whether AFC autocal can measure a lane's K here
    (FLOW_K_CALIBRATION), `bed_keepouts` AFC's spots on the bed
    (keepouts.bed_keepouts()), None until read, `device_rows` the
    BridgeBox and BoxTurtle rows of the Update page (devices.rows()) and
    `resonance_check` whether its PRINT_START measures resonances on request
    (RESONANCE_VARIABLE)."""
    job = job or {}
    def obj(name):
        value = objects.get(name) if isinstance(objects, dict) else None
        return value if isinstance(value, dict) else {}

    stats, toolhead = obj("print_stats"), obj("toolhead")
    state = str(stats.get("state") or "").lower()
    u1 = snapshot is not None and snapshot.u1_print.present
    homed = str(toolhead.get("homed_axes") or "").lower()
    home_flag = SD_CARD_NORMAL  # Moonraker's gcodes folder is always there to print from
    for axis, bit in (("x", 1), ("y", 2), ("z", 4)):
        if axis in homed:
            home_flag |= bit
    if u1:
        home_flag |= FLOW_CALIBRATION | PA_CALIBRATION
    out = {
        "command": "push_status", "msg": 0, "support_mqtt_alive": True,
        "gcode_state": _STATES.get(state, "IDLE"), "mc_print_stage": _STAGES.get(state, 0),
        # OrcaSlicer reads these as HMS codes; anything but 0 opens its error dialog.
        "mc_print_error_code": 0, "print_error": 0,
        "home_flag": home_flag, "flag3": FILAMENTS_32 | FILAMENT_EDIT_PRINTING, "sdcard": True,
        "support_send_to_sd": True,
        # The AFC build of OrcaSlicer then adds Upload to the print dialog: stored with the dialog's trays, not started.
        "support_upload_only": True,
        # ... and shows the tray popup's Factor K, saved as the spool's flow K.
        "support_tray_k": True,
        # ... and shows the unit on screen with its own toolhead, whose lane Unload takes (controls.py).
        "support_unit_toolhead": True,
        # ... and takes the drying popup on the units with a dryer (trays.ams_json()).
        "support_remote_dry": True,
        # AFC's runout lanes, as Bambu's auto refill groups below, which the AFC build of OrcaSlicer
        # also sets from the tray popup and its Auto Refill dialog (afc_lanes, afc_runout), and
        # AMS Settings' filament backup (home_flag AUTO_REFILL, print_option auto_switch_filament).
        "support_filament_backup": True, "support_runout_lane": True,
        # The print dialog's switches: a U1 takes them all (its print_task_config), and
        # moonraker-timelapse takes Timelapse.
        "support_bed_leveling": 1 if u1 else 0, "support_flow_calibration": u1, "support_timelapse": u1 or timelapse,
        # ... and the AFC build of OrcaSlicer adds Resonance Check for a PRINT_START that takes it.
        "support_resonance_check": resonance_check,
        "nozzle_temp_range": [100, 370], "bed_temp_range": [0, 120],
        # The AFC build of OrcaSlicer shows the chamber's temperature on the Device tab.
        "support_chamber": bool(chamber),
        # ... runs AFC's calibration from the Device tab's Calibration and shows its prompts.
        "agent_calibration": "AFC_CALIBRATION", "agent_prompt": _prompt_status(prompt_json or prompt.Watch().json(),
                                                                                objects, snapshot, toolheads, probing),
        # ... and on a U1 with AFC autocal, offers U1 Flow Calibration as a Flow Dynamics method
        # (agent_flow_calibration command).
        "agent_flow_calibration": u1 and flow_calibration,
    }
    if swap_times:
        # The AFC build of OrcaSlicer puts these in the printer's load, unload and tool change times on a sync.
        out["swap_times"] = dict(swap_times)
    if nozzles:
        # ... and Printer Parts shows and sets each toolhead's nozzle,
        out["toolhead_parts"] = [dict(part) for part in nozzles]
        if any(part["diameter"] > 0 for part in nozzles):
            # ... which its print dialog checks the file's toolheads and nozzle sizes against.
            out["toolhead_nozzles"] = [part["diameter"] for part in nozzles]
    if bed_keepouts is not None:
        # ... and filament sync keeps them in the printer preset, which keeps parts off them when
        # "Keep parts off AFC's spots" is ticked.
        out["afc_keepouts"] = bed_keepouts
    if files_url:
        # ... and its Storage page lists the G-code files and moonraker-timelapse videos there,
        # with the printer's access code as the API key.
        out["ipcam"] = {"file": {"local": "moonraker", "url": files_url, "model_download": "enabled"}}
    if state in ("printing", "paused"):
        # The line under the progress bar: Bambu's stage number, which OrcaSlicer words itself, and
        # the AFC build of OrcaSlicer shows stg_text instead when there is one.
        code, text = stage.describe(objects, snapshot, toolheads, probing)
        out.update({"stg": [{"stage": code}], "stg_cur": code, "stg_text": text})
    else:
        out.update({"stg": [], "stg_cur": 0, "stg_text": ""})
    nozzle = obj(str(toolhead.get("extruder") or "extruder"))
    bed = obj("heater_bed")
    for key, source, name in (("nozzle_temper", nozzle, "temperature"), ("nozzle_target_temper", nozzle, "target"),
                              ("bed_temper", bed, "temperature"), ("bed_target_temper", bed, "target")):
        value = _number(source.get(name))
        if value is not None:
            out[key] = value
    # A chamber heater's target too (a temperature_fan's is the fan's, not a heat target).
    for key, name in (("chamber_temper", "temperature"), ("ctt", "target")):
        value = _number(obj(chamber).get(name)) if chamber else None
        if value is not None and (key != "ctt" or chamber.startswith("heater_generic ")):
            out[key] = value
    speed = _number(obj("fan").get("speed"))
    if speed is not None:
        out["fan_gear"] = max(0, min(255, int(round(speed * 255))))
    if fans:
        # The AFC build of OrcaSlicer's fan popup shows every fan, by its name.
        out["device"] = {"airduct": controls.airduct(objects, list(fans))}
    # The speed popup's level and the speed in percent beside it.
    out.update(controls.speed_report(obj("gcode_move").get("speed_factor")))
    if isinstance(stats.get("filename"), str):
        out["subtask_name"] = task_name(stats["filename"])
        out["gcode_file"] = stats["filename"]
    out["thumbnail_url"] = job.get("thumbnail_url", "")
    # The slicer's M73 progress, which runs by print time; Klipper falls back to the file position without it.
    progress = _number(obj("display_status").get("progress"))
    if progress is None:
        progress = _number(obj("virtual_sdcard").get("progress"))
    if progress is not None and progress >= 0:
        progress = min(progress, 1.0)
        out["mc_percent"] = int(round(progress * 100))
        elapsed = _number(stats.get("print_duration"))
        if state in ("printing", "paused"):
            if job.get("estimated_time"):
                out["mc_remaining_time"] = int(job["estimated_time"] * (1 - progress) / 60)
            elif elapsed and progress > 0:
                out["mc_remaining_time"] = int((elapsed / progress - elapsed) / 60)
    layers = None
    if state in ("printing", "paused", "complete"):
        layers = _layers(state, stats, obj("gcode_move").get("gcode_position"), job)
    if layers is not None:
        out["layer_num"], out["total_layer_num"] = layers
    lit = controls.lights_on(objects, list(lights)) if isinstance(objects, dict) else None
    if lit is not None:
        out["lights_report"] = [{"node": "chamber_light", "mode": "on" if lit else "off"}]
    if snapshot is not None:
        out["ams"] = trays.ams_json(snapshot, filament_ids, extras, reading, by_unit, dry_filaments, wide)
        if shelf is not None:
            # Every Spoolman filament's own preset, which the filament sync makes too (AFCManager.shelf_spools()).
            out["ams"]["spools"] = shelf
        # A Bambu printer's filament switch at the extruder: set, the Device tab draws the tray_now tray's
        # path to the extruder. Never with no tray (255), which OrcaSlicer reads as the external spool.
        now = out["ams"].get("tray_now")
        out["hw_switch_state"] = 1 if now not in (None, "%d" % trays.NO_TRAY) else 0
        shown = trays.layout(snapshot, by_unit, wide)
        groups = trays.refill_groups(snapshot, shown)
        # Always sent, so a runout lane taken off leaves OrcaSlicer's groups too.
        out["filam_bak"] = groups
        out["afc_lanes"] = trays.lanes_json(snapshot, shown)
        if snapshot.switches:
            # The printer's filament switches, which the AFC build of OrcaSlicer draws between the units
            # of their inlets and the toolheads of their outlets. A printer without one sends no key.
            out["afc_switches"] = trays.switches_json(snapshot)
        # Each unit's lane change time, by which the AFC build of OrcaSlicer's suggested spool layout
        # ranks the units after the printer's Preferred units, and which it applies with afc_layout.
        out["afc_units"] = units.unit_times(snapshot, lane_times or {})
        if snapshot.filament_backup:
            out["home_flag"] |= AUTO_REFILL
        # The AFC build of OrcaSlicer shows AFC's oldest error or warning on the Device tab, where Clear
        # sends clear_agent_message. Always sent, so a cleared message leaves the Device tab too.
        out["agent_message"] = {"text": snapshot.message, "type": snapshot.message_type} if snapshot.message else {}
        # Its Assistant page shows AFC.log's last lines and errors, where Clear sends clear_agent_log,
        # and its Update page AFC's version beside the newest on GitHub, with AFC's units and lanes.
        out["agent_log"] = afc_log or {}
        latest = dict(latest or {})
        out["afc_version"] = {"installed": snapshot.version, "latest": latest,
                              "newer": upstream.newer(snapshot.version, latest), "url": upstream.REPO,
                              "units": sum(1 for unit in snapshot.units if unit.lanes), "lanes": len(snapshot.lanes)}
        # ... and under it each BridgeBox, the AMS units on it and its displays, with an Update
        # that sends afc_device_update. Always sent, so a row that is gone leaves the page too.
        out["afc_devices"] = devices.public(device_rows)
        # AFC's own row runs AFC's updater or installer in a window (afc_installer), when AFC can.
        out["afc_installer"] = installer.summary(obj(installer.OBJECT))
    return {"print": out, "t_utc": int(time.time() * 1000)}


def release_tray(out: dict, printer, clock: float) -> None:
    """OrcaSlicer clears a tray's path to the extruder only on a push that names
    the tray with the filament switch off, as a Bambu printer reports an unload
    before its tray_now goes to 255; a push with 255 leaves the path drawn. So
    the tray that left the toolhead is still named, switched off, for
    TRAY_RELEASE_S before `out` (push_status()'s "print") says what is there
    now. `printer` keeps the tray drawn and when its release ends."""
    ams = out.get("ams")
    if not isinstance(ams, dict) or "tray_now" not in ams:
        return
    left = printer.drawn_tray
    if left and ams["tray_now"] != left:
        if printer.release_until is None:
            printer.release_until = clock + TRAY_RELEASE_S
        if clock < printer.release_until:
            ams["tray_now"] = ams["tray_tar"] = left
            out["hw_switch_state"] = 0
            return
    printer.release_until = None
    printer.drawn_tray = ams["tray_now"] if out.get("hw_switch_state") == 1 else ""


# ------------------------------------------------------------------ the print file


def plate_gcode(path: str, plate: int):
    """The sliced G-code of a print job: plate `plate`'s file inside the
    project OrcaSlicer exported for it, else the G-code file beside it. None
    when there is none."""
    if path and os.path.isfile(path):
        if not zipfile.is_zipfile(path):
            with open(path, "rb") as f:
                return f.read()
        with zipfile.ZipFile(path) as project:
            names = project.namelist()
            plates = [n for n in names if re.fullmatch(r"Metadata/plate_\d+\.gcode", n)]
            name = "Metadata/plate_%d.gcode" % plate
            if name in names:
                return project.read(name)
            if len(plates) == 1:
                return project.read(plates[0])
    sibling = os.path.splitext(path)[0] + ".gcode" if path else ""
    if sibling and sibling != path and os.path.isfile(sibling):
        with open(sibling, "rb") as f:
            return f.read()
    return None


_CALIBRATION_FILE = re.compile(r"(?:.*/)?(\w+_calib_mode)_plate_\d+\.gcode")


def task_name(filename: str) -> str:
    """The job name the Device and Calibration tabs show for a print file:
    a Calibration tab test (upload_name() of its mode name, such as
    "pa_line_calib_mode_plate_1.gcode") by its mode name, which the
    Calibration tab looks for to follow the test and offer its next step;
    any other file by its name."""
    match = _CALIBRATION_FILE.fullmatch(filename or "")
    return match.group(1) if match else filename


def upload_name(project: str, plate: int) -> str:
    """The file name a print gets on the printer: "<project>_plate_<n>.gcode",
    with nothing in it a G-code parameter or a path would trip on. A project
    named "<folder>/<name>" (the AFC build's send dialogs take one) goes in
    that folder of the gcodes root; no part may climb out of it."""
    # The send dialog names the project "<name>.gcode.3mf", the file it sends
    project = re.sub(r"(?:\.gcode)?\.3mf$|\.gcode$", "", project or "", flags=re.I)
    parts = [re.sub(r"[^\w.-]+", "_", part).strip("._") for part in project.replace("\\", "/").split("/")]
    parts = [part for part in parts if part]
    base = parts.pop() if parts else "print"
    return "/".join(parts + ["%s_plate_%d.gcode" % (base, max(plate, 1))])


@dataclass
class PrintJob:
    """What a print needs from OrcaSlicer's PrintParams, copied on its thread."""
    filename: str = ""
    plate: int = 1
    project: str = ""
    ams_mapping: str = ""
    ams_mapping2: str = ""
    bed_level: bool = False
    flow_calibrate: bool = False
    time_lapse: bool = False
    resonance_check: bool = False
    start: bool = True
    stored: str = ""  # a file already on the printer (start_sdcard_print), by its path in the gcodes root
    dev_id: str = ""  # the printer to print on, "" for the selected one
    auto_lanes: bool = False  # the printer picks its lanes (trays.auto_mapping()): a Multi-device send

    @classmethod
    def from_params(cls, params, start: bool = True) -> "PrintJob":
        return cls(filename=str(params.filename or ""), plate=int(params.plate_index or 0),
                   project=str(params.project_name or params.task_name or ""),
                   ams_mapping=str(params.ams_mapping or ""), ams_mapping2=str(params.ams_mapping2 or ""),
                   bed_level=bool(params.task_bed_leveling), flow_calibrate=bool(params.task_flow_cali),
                   time_lapse=bool(params.task_record_timelapse),
                   resonance_check=bool(getattr(params, "task_vibration_cali", False)), start=start,
                   dev_id=str(getattr(params, "dev_id", "") or ""),
                   auto_lanes=auto_lanes(str(getattr(params, "extra_options", "") or "")))


def auto_lanes(extra_options: str) -> bool:
    """Whether a print's extra options ask the printer to pick its own lanes:
    the AFC build's Multi-device tab sends {"lanes": "auto"}, its trays being
    one set for every printer."""
    try:
        options = json.loads(extra_options) if extra_options else {}
    except ValueError:
        return False
    return isinstance(options, dict) and options.get("lanes") == "auto"


_U1_OPTIONS_LINE = re.compile(r"^SET_PRINT_PREFERENCES [^\r\n]*FORCE=1(?=\r?$)", re.M)


# AFC keeps a lane's vendor and filament name without Spoolman, and its OrcaSlicer filament id
SET_FILAMENT_INFO = "SET_FILAMENT_INFO"
FLOW_K_CALIBRATION = "AFC_CALIBRATE_LANE_FLOW_K"  # AFC autocal: measure the current lane's K and save it
FLOW_K_NOTE = "AFC_autocal: "                     # how autocal answers it in the console
_FLOW_K_STORED = re.compile(r"AFC_autocal: stored K=([0-9.]+) for (\S+)")


def stored_flow_k(entries, lane: str):
    """The K autocal's answer in G-code store `entries` says it stored for
    `lane` last, None when there is none."""
    found = None
    for entry in entries or ():
        message = entry.get("message") if isinstance(entry, dict) else None
        for line in (message.splitlines() if isinstance(message, str) else ()):
            match = _FLOW_K_STORED.search(line)
            if match and match.group(2) == lane:
                try:
                    found = float(match.group(1))
                except ValueError:
                    pass
    return found


def flow_calibration_gcode(lane, current_lane: str) -> str:
    """U1 Flow Calibration of `lane`: loaded into its toolhead first unless it
    is the lane there now (`current_lane`), as autocal measures the current lane."""
    load = "" if lane.name == current_lane and lane.tool_loaded else "CHANGE_TOOL LANE=%s\n" % lane.name
    return load + FLOW_K_CALIBRATION


def is_pa_calibration(project: str) -> bool:
    """Whether a print is one of the Calibration tab's Flow Dynamics tests,
    which OrcaSlicer names after its mode ("pa_line_calib_mode",
    "pa_pattern_calib_mode", "auto_pa_line_calib_mode")."""
    return project.endswith("pa_line_calib_mode") or project.endswith("pa_pattern_calib_mode")


def prepare(text: str, job: PrintJob, snapshot, by_unit: bool = False, timelapse: bool = False,
            wide: bool = False, resonance_check: bool = False) -> str:
    """The file as the printer gets it: the print dialog's trays for its
    filaments (laid out by AFC unit when `by_unit`; picked by the printer for a
    Multi-device send, trays.auto_mapping()), AFC's purges and spool
    flow K, on a U1 its print switches, with the Timelapse switch on and
    moonraker-timelapse running (`timelapse`) the frames it takes, on a
    printer whose PRINT_START measures resonances (`resonance_check`) the
    toolheads to measure with the Resonance Check switch on, and for each
    lane behind a filament switch the toolhead its filament was sliced for. A
    printer without AFC gets the file as it was sliced, apart from those
    switches."""
    settings = gcode.FileSettings.from_config(gcode.read_config_block(text))
    afc = settings.klipper and snapshot is not None and snapshot.present
    if afc:
        if job.auto_lanes:
            mapping = trays.auto_mapping(snapshot, gcode.filaments_used(text), settings.types, settings.colors,
                                         settings.sliced_toolheads)
        else:
            shown = trays.layout(snapshot, by_unit, wide)
            mapping = trays.mapping_from_print(job.ams_mapping, job.ams_mapping2, settings.filaments, shown)
        plan = gcode.plan_for(snapshot, settings.filaments, mapping, settings)
        if snapshot.switches:
            gcode.plan_switches(plan, text, snapshot, settings)
        if is_pa_calibration(job.project):
            plan.flow_k.clear()  # a Flow Dynamics test prints its own K on every line
        text = gcode.transform(text, plan, settings).text
    if snapshot is not None and snapshot.u1_print.present:
        options = protocol.U1PrintOptions(True, job.bed_level, job.flow_calibrate, job.time_lapse)
        line = protocol.u1_file_print_options_gcode(options)
        # A file printed before already has the line: it takes this print's switches.
        text, found = _U1_OPTIONS_LINE.subn(line, text, count=1)
        if not found:
            text = gcode.insert_after_header(text, line)
    elif timelapse and job.time_lapse:
        text = gcode.add_timelapse_frames(text)
    if afc and snapshot.switches:
        # A lane behind a filament switch goes to the toolhead its filament was sliced for.
        text = gcode.add_switch_lines(text, snapshot, settings)
    if resonance_check:
        heads = set(print_toolheads(text, snapshot).values()) if afc and job.resonance_check else ()
        text = gcode.set_resonance_check(text, heads)
    return text


def print_toolheads(text: str, snapshot) -> dict:
    """T number -> the toolhead that starts printing it, for each T number the
    file `text` prints. A lane behind a filament switch is where the file's
    switch lines put it, not where it is now."""
    toolheads = {}
    for tool in gcode.tools_printed(text):
        lane = snapshot.lane_for_tool(tool)
        if lane is not None and lane.extruder_index >= 0:
            toolheads[tool] = lane.extruder_index
    settings = gcode.FileSettings.from_config(gcode.read_config_block(text))
    for tool, extruder in gcode.switch_extruders(gcode.tool_filaments(text), snapshot, settings).items():
        toolheads[tool] = protocol.extruder_index_from_name(extruder)
    return toolheads


def u1_start(name: str, text: str, job: PrintJob, snapshot) -> str:
    """On a U1 with AFC, the command that starts `name` (whose content is
    `text`) with the print dialog's switches and each printed T number's
    toolhead, as Snapmaker's own app starts it. Empty for a plain start."""
    if snapshot is None or not snapshot.present or not snapshot.u1_print.present:
        return ""
    # AFC takes a toolhead in this table that differs from its own for a remap made on the printer.
    toolheads = print_toolheads(text, snapshot)
    options = protocol.U1PrintOptions(True, job.bed_level, job.flow_calibrate, job.time_lapse)
    return protocol.u1_start_print_gcode(name, options, toolheads, gcode.tool_usage(text))


class _Progress:
    """The latest print stage, set on the worker and shown from the job's thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._value = None

    def set(self, stage: int, code: int, message: str) -> None:
        with self._lock:
            self._value = (stage, code, message)

    def get(self):
        with self._lock:
            return self._value


# ------------------------------------------------------------------ the agent


@dataclass
class _Printer:
    """The printer OrcaSlicer connected the agent to, or one it watches for the
    Multi-device tab (printer_presets())."""
    dev_id: str
    client: Moonraker
    access_code: str
    model: str = ""
    model_file: str = ""
    model_id: str = ""
    name: str = ""
    version: str = ""
    connected: bool = False
    announced: bool = False
    failures: int = 0
    extruders: list = field(default_factory=lambda: ["extruder"])
    lights: list = field(default_factory=list)        # Klipper objects the lamp switches
    fans: list = field(default_factory=list)          # Klipper fans, for the fan popup (controls.find_fans())
    flow_calibration: bool = False                    # AFC autocal's FLOW_K_CALIBRATION command is there
    filament_info: bool = False                       # AFC's SET_FILAMENT_INFO is there (keeps a lane's vendor and name)
    chamber: str = ""                                 # the Klipper object that reads the chamber's temperature
    snapshot: object = None                           # the last AFC snapshot, for the Device tab's controls
    offered: bool = False                             # AFC's settings were checked (offers.Offers.check()) with it
    readers: dict = field(default_factory=dict)       # lane -> its tag can be read now
    reading: set = field(default_factory=set)         # T numbers whose tag is being read
    by_unit: bool = False                             # OrcaSlicer syncs trays by the T number each reports: lay them out by AFC unit
    wide: bool = False                                # ... and reads the tray masks as 64 bits (trays.WIDE)
    dry_filaments: dict = field(default_factory=dict) # unit -> the filament the drying popup started it for
    lane_presets: dict = field(default_factory=dict)  # lane -> (preset picked in the tray popup, its spool_key()s)
    lane_k: dict = field(default_factory=dict)        # lane with no Spoolman spool -> (K set in the tray popup, spool_key(), autocal's K then)
    job: tuple = None                                 # (file, job_info(), when to ask again) of the print file
    camera: tuple = ("", "")                          # controls.camera(): the Device tab's camera mode and URL
    camera_due: float = 0.0                           # when to read the webcam list again
    drawn_tray: str = ""                              # the tray the Device tab draws in the toolhead
    release_until: float = None                       # when release_tray() stops naming a tray that left
    swap: object = field(default_factory=swaptimes.Tracker)  # AFC's measured change times
    stats_due: float = 0.0                            # when to read them again
    nozzles: list = field(default_factory=list)       # toolhead_nozzles() of Klipper's config
    saved_nozzles: dict = field(default_factory=dict) # the nozzles set in Printer Parts (toolhead_parts())
    nozzles_due: float = 0.0                          # when to read them again
    bed_keepouts: str = None                          # keepouts.bed_keepouts(), read with them; None until read
    limits: dict = field(default_factory=dict)        # klipper_limits(), read with them
    timelapse: bool = False                           # moonraker-timelapse runs here (_timelapse())
    resonance_check: bool = False                     # its PRINT_START takes RESONANCE_CHECK= (_resonance_check())
    resonance_due: float = 0.0                        # when to look again
    timelapse_due: float = 0.0                        # when to look again
    afc_log: dict = None                              # afclog.view() of AFC.log
    log_entries: list = field(default_factory=list)   # afclog.merge() of its reads
    log_due: float = 0.0                              # when to read it again
    shelf: list = None                                # AFCManager.shelf_spools(); None until read
    shelf_due: float = 0.0                            # when to read them again
    log_cleared: str = None                           # its clear mark, None until read from Moonraker
    log_path: str = None                              # its path in Moonraker's logs root, None until looked for
    probes: object = field(default_factory=lambda: stage.ProbeWatch())  # bed probing, for the stage line
    prompt: object = field(default_factory=lambda: prompt.Watch())  # the console's open prompt
    prompt_until: float = 0.0                         # when to stop reading it (prompt.WATCH)
    manager: AFCManager = field(default_factory=AFCManager)  # its AFC reads, flow K and lane moves
    retry_at: float = 0.0                             # when to try a watched printer that is off again
    devices: list = field(default_factory=list)       # devices.rows(): the Update page's BridgeBox and BoxTurtle rows
    device_status: dict = field(default_factory=dict) # the last read of devices.query()
    device_items: object = None                       # the displays' items in Moonraker's database, last read
    displays_seen: dict = field(default_factory=dict) # devices.displays()' record of each display
    devices_due: float = 0.0                          # when to read them again
    message_shown: tuple = ("", "")                   # AFC's message (text, type) _message() last showed
    device_jobs: dict = field(default_factory=dict)   # row id -> the update the agent runs on it, under the lock
    installer: object = field(default_factory=installer.Watch)  # the installer window's session (installer.py)
    pages: dict = field(default_factory=dict)         # the PAGE_FIELDS of its last push, for the AFC tab
    window: dict = field(default_factory=dict)        # the installer window's last message, for the AFC tab


def spool_key(lane) -> tuple:
    """What tells one spool from the next in a lane: a preset picked for the
    lane holds until the lane gets another spool."""
    return lane.spool_id, (lane.vendor or "").lower(), (lane.filament_name or "").lower()


def filament_setting_reply(request: dict, lane) -> dict:
    """The tray popup's request echoed back, as a Bambu printer reports an
    ams_filament_setting it took. OrcaSlicer reads every field, the temperatures
    as numbers; the lane's own stand in for ones the request lacks."""
    def temp(key):
        value = request.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else max(lane.nozzle_temp, 0)

    ams_id, slot_id = request.get("ams_id"), request.get("slot_id")
    tray_id = request.get("tray_id")
    reply = {"command": "ams_filament_setting", "result": "success",
             "ams_id": ams_id, "slot_id": slot_id, "tray_id": tray_id if isinstance(tray_id, int) else slot_id,
             "tray_info_idx": str(request.get("tray_info_idx") or ""), "tray_type": str(request.get("tray_type") or ""),
             "tray_color": str(request.get("tray_color") or ""),
             "nozzle_temp_min": temp("nozzle_temp_min"), "nozzle_temp_max": temp("nozzle_temp_max")}
    if isinstance(request.get("sequence_id"), str):
        reply["sequence_id"] = request["sequence_id"]
    return reply


_Base = getattr(getattr(orca, "printer_agent", None), "PrinterAgentBase", None)

if _Base is None:  # an OrcaSlicer without printer agents in plugins
    AFCAgent = None
else:
    class AFCAgent(_Base):
        def __init__(self, poll: float = POLL):
            super().__init__()
            self._lock = threading.Lock()
            self._fns = {}            # OrcaSlicer's callbacks by name
            self._printer = None      # _Printer, while connected
            self._selected = ""
            self._candidates = []     # presets.Candidate, read on the UI thread
            self._presets_due = 0.0
            # (material, sub type, vendor, product, filament id, Bambu id, ids worked out) -> (filament id, base, product id)
            self._match = {}
            self._id_printers = set() # dev ids that work out filament ids (filament_id_printers())
            self._bambu_map = False   # bambu_ids has OrcaSlicer's map of Bambu's filament ids
            self._ids = presets.FilamentIds()
            self._spoolman = Worker("AFC printer agent Spoolman")  # saves filament ids, off the poll thread
            self._id_saves = set()    # (printer, spool) whose filament id was saved or tried
            self._watched = {}        # dev_id -> _Printer of the other AFC printer presets (Multi-device)
            self._worker = Worker("AFC printer agent", tick=self._poll, every=poll)
            # The watched printers' own thread, so one that is off never holds up the selected printer's pushes.
            self._watcher = Worker("AFC printer agent watch", tick=self._poll_watched, every=poll)
            self._gcode = Worker("AFC printer agent G-code")  # long commands, so pushes keep coming
            self._web = Worker("AFC printer agent GitHub")  # so a slow GitHub never holds up pushes
            # Preset edits the settings offers make: OrcaSlicer's preset API blocks its caller.
            self._edits = Worker("AFC printer agent presets")
            self._offers = offers.Offers(self._edits.submit)
            self._latest = {}         # upstream.read(): AFC's newest versions on GitHub
            self._latest_due = 0.0
            self._newest = {}         # devices.read_newest(): the newest BridgeBox and BoxTurtle firmware on GitHub
            self._newest_due = 0.0
            self._asked_due = 0.0     # when the Update page opening may have GitHub read again
            # The installer window's reads and answers, every installer.EVERY s, from the first window on.
            self._installer = Worker("AFC printer agent installer", tick=self._installer_tick, every=installer.EVERY)
            board.attach(self)

        def get_name(self):
            # The agent id: a printer preset stores it in printer_agent, and OrcaSlicer 2.6 finds the
            # plugin for a saved preset by capability name, so any other name warns on every save.
            return AGENT_ID

        def get_default_config(self):
            return {}

        def get_agent_info(self):
            from . import __version__
            return orca.printer_agent.AgentInfo(
                AGENT_ID, "AFC (Klipper)", __version__,
                "Klipper with AFC through Moonraker: AFC's lanes as trays, and prints on the lanes the print dialog picks")

        def on_unload(self):
            board.detach(self)
            with self._lock:
                self._printer, self._watched = None, {}
            self._worker.stop()
            self._watcher.stop()
            self._gcode.stop()
            self._web.stop()
            self._spoolman.stop()
            self._edits.stop()
            self._installer.stop()

        # -------------------------------------------------------- OrcaSlicer's callbacks

        def _set(self, name, fn):
            with self._lock:
                self._fns[name] = fn
            return SUCCESS

        def set_server_callback(self, fn):
            return self._set("server", fn)

        def set_on_ssdp_msg_fn(self, fn):
            return self._set("ssdp", fn)

        def set_on_printer_connected_fn(self, fn):
            return self._set("printer_connected", fn)

        def set_on_subscribe_failure_fn(self, fn):
            return self._set("subscribe_failure", fn)

        def set_on_message_fn(self, fn):
            return self._set("message", fn)

        def set_on_user_message_fn(self, fn):
            return self._set("user_message", fn)

        def set_on_local_connect_fn(self, fn):
            return self._set("local_connect", fn)

        def set_on_local_message_fn(self, fn):
            return self._set("local_message", fn)

        def set_queue_on_main_fn(self, fn):
            return self._set("queue_on_main", fn)

        def _fn(self, name):
            with self._lock:
                return self._fns.get(name)

        def _on_main(self, job) -> None:
            """Run job on OrcaSlicer's UI thread. It must not raise there."""
            queue = self._fn("queue_on_main")
            if queue is None:
                return

            def safe():
                try:
                    job()
                except Exception:
                    traceback.print_exc()

            queue(safe)

        def _from_main(self, job, default=None, timeout: float = 5.0):
            """job() run on OrcaSlicer's UI thread and waited for here, off it;
            `default` when the UI thread does not run it in time."""
            done, out = threading.Event(), {}

            def run():
                try:
                    out["value"] = job()
                finally:
                    done.set()

            self._on_main(run)
            return out.get("value", default) if done.wait(timeout) else default

        def _send(self, printer: _Printer, payload: dict) -> None:
            fn = self._fn("local_message") or self._fn("message")
            if fn is not None and self._live(printer):
                fn(printer.dev_id, json.dumps(payload))

        def _current(self):
            with self._lock:
                return self._printer

        def _live(self, printer: _Printer) -> bool:
            """Whether `printer` is still the selected one or a watched one."""
            with self._lock:
                return printer is self._printer or self._watched.get(printer.dev_id) is printer

        def _find(self, dev_id: str):
            """The printer OrcaSlicer names: the selected one for "", else the
            selected or a watched one with that dev_id; None for none."""
            with self._lock:
                if self._printer is not None and dev_id in ("", self._printer.dev_id):
                    return self._printer
                return self._watched.get(dev_id) if dev_id else None

        def _printers(self) -> list:
            with self._lock:
                return ([self._printer] if self._printer is not None else []) + list(self._watched.values())

        # -------------------------------------------------------- connecting (UI thread)

        def connect_printer(self, params):
            try:
                bundle = orca.host.preset_bundle()
                model, model_file = printer_model(bundle)
                name = preset_name(bundle, str(params.dev_id or ""))
            except Exception:  # OrcaSlicer is starting up or closing
                bundle, model, model_file, name = None, "", "", ""
            url = printer_url(str(params.host or ""), str(params.port or ""), bool(params.use_ssl) or _https(bundle))
            access_code = str(params.password or "") or NO_ACCESS_CODE
            key = "" if access_code == NO_ACCESS_CODE else access_code
            printer = _Printer(str(params.dev_id or ""), Moonraker(url, key), access_code, model, model_file, name=name)
            with self._lock:
                self._printer = printer
                self._watched.pop(printer.dev_id, None)
            if bundle is not None:
                self._read_presets(bundle)
            prefs.afc_build()  # read here, on the UI thread, for the workers
            if not self._bambu_map:
                try:
                    resources = str(orca.host.app_info().get("resources_dir") or "")
                except Exception:  # an OrcaSlicer that does not say: the plugin's own copy
                    resources = ""
                self._bambu_map = bambu_ids.load(resources) > 0
            with self._lock:
                # Read again on the first poll: OrcaSlicer may connect before it has
                # marked which presets fit a printer it is switching to.
                self._presets_due = 0.0
            # OrcaSlicer lets a plugin start threads on its UI thread only, so they all start here.
            self._gcode.submit(lambda: None)
            self._web.submit(lambda: None)
            self._edits.submit(lambda: None)
            self._watcher.submit(lambda: None)
            self._worker.submit(lambda: self._connect(printer))
            return SUCCESS

        def disconnect_printer(self):
            with self._lock:
                self._printer = None
            return SUCCESS

        def _read_presets(self, bundle=None) -> None:
            """OrcaSlicer's filament presets for this printer, and the printers
            to watch for the Multi-device tab. UI thread."""
            try:
                bundle = bundle if bundle is not None else orca.host.preset_bundle()
                candidates = presets.collect(bundle)
                watched = printer_presets(bundle) if multi_device() else []
                id_printers = filament_id_printers(bundle)
            except Exception:  # starting up or closing
                return
            with self._lock:
                self._candidates, self._match, self._id_printers = candidates, {}, id_printers
                self._presets_due = time.monotonic() + PRESETS_EVERY
                self._watch(watched)

        def _watch(self, watched: list) -> None:
            """Watch these printers besides the selected one; a printer whose
            address or key changed starts over. Holds the lock."""
            selected = self._printer.dev_id if self._printer is not None else None
            kept = {}
            for spec in watched:
                if spec.dev_id == selected:
                    continue
                old = self._watched.get(spec.dev_id)
                if old is not None and old.client.url == spec.url and old.access_code == spec.access_code:
                    kept[spec.dev_id] = old
                else:
                    key = "" if spec.access_code == NO_ACCESS_CODE else spec.access_code
                    kept[spec.dev_id] = _Printer(spec.dev_id, Moonraker(spec.url, key), spec.access_code, spec.model,
                                                 spec.model_file, name=spec.name)
            self._watched = kept

        # -------------------------------------------------------- the worker

        def _connect(self, printer: _Printer) -> None:
            if not self._live(printer) or printer.connected:
                return
            try:
                info = printer.client.get("/printer/info")
            except MoonrakerError:
                printer.failures += 1  # tried again on the next poll
                return
            info = info if isinstance(info, dict) else {}
            printer.version = str(info.get("software_version") or "")
            printer.name = printer.name or str(info.get("hostname") or "") or printer.model or "AFC printer"
            try:
                listed = printer.client.objects_list()
                objects = listed.get("objects") if isinstance(listed, dict) else listed
                printer.lights = controls.find_lights(objects if isinstance(objects, list) else [])
                printer.chamber = controls.find_chamber(objects if isinstance(objects, list) else [])
                printer.fans = controls.find_fans(objects if isinstance(objects, list) else [])
            except MoonrakerError:
                pass
            try:
                commands = printer.client.get("/printer/gcode/help")
                printer.flow_calibration = isinstance(commands, dict) and FLOW_K_CALIBRATION in commands
                printer.filament_info = isinstance(commands, dict) and SET_FILAMENT_INFO in commands
            except MoonrakerError:
                pass
            if not printer.model_id:
                printer.model_id = model_id(printer.model, printer.model_file)
            printer.connected, printer.failures = True, 0
            announce = None
            if not printer.announced:
                printer.announced = True
                # No model_id is announced as none: OrcaSlicer then skips its check that the
                # printer is the preset's model, which a model's name would always fail.
                announce = announcement(printer.dev_id, printer.name, printer.model_id)

            def connected():
                if not self._live(printer):
                    return
                ssdp, local, done = self._fn("ssdp"), self._fn("local_connect"), self._fn("printer_connected")
                if announce and ssdp is not None:
                    ssdp(announce)
                if local is not None:
                    local(CONNECT_OK, printer.dev_id, "0")
                # A watched printer is not the one OrcaSlicer connected the agent to.
                if done is not None and self._current() is printer:
                    done(printer.dev_id)

            self._on_main(connected)

        def _work(self, printer: _Printer) -> Worker:
            """The thread that talks to `printer`: a watched printer's own, so
            the selected printer's pushes keep coming meanwhile."""
            with self._lock:
                return self._watcher if self._watched.get(printer.dev_id) is printer else self._worker

        def _poll_watched(self) -> None:
            with self._lock:
                watched = list(self._watched.values())
            now = time.monotonic()
            for printer in watched:
                if printer.connected:
                    self._push(printer)
                elif now >= printer.retry_at:
                    # One that is off is asked again every WATCH_RETRY s, so the others' pushes keep coming.
                    printer.retry_at = now + WATCH_RETRY
                    self._connect(printer)

        def _poll(self) -> None:
            printer = self._current()
            if printer is None:
                return
            if not printer.connected:
                self._connect(printer)
            else:
                self._push(printer)
            with self._lock:
                due = time.monotonic() >= self._presets_due
                if due:
                    self._presets_due = time.monotonic() + PRESETS_EVERY
            if due:
                self._on_main(self._read_presets)

        def _push(self, printer: _Printer) -> None:
            if not self._live(printer) or not printer.connected:
                return
            # AFC first: it names the toolheads, whose temperatures come next.
            snapshot = printer.manager.read(printer.client)
            if snapshot is not None and snapshot.extruders:
                printer.extruders = list(snapshot.extruders)
            try:
                objects = printer.client.objects_query(status_query(printer.extruders, printer.lights, printer.chamber, printer.fans))
            except MoonrakerError:
                printer.failures += 1
                if printer.failures >= LOST_AFTER:
                    printer.connected = False  # connected again once it answers

                    def lost():
                        local = self._fn("local_connect")
                        if local is not None and self._live(printer):
                            local(CONNECT_LOST, printer.dev_id, "lost")

                    self._on_main(lost)
                return
            printer.failures = 0
            status = (objects or {}).get("status") if isinstance(objects, dict) else None
            status = status if isinstance(status, dict) else {}
            printer.readers = controls.reader_lanes(status)
            if snapshot is not None:
                self._kept_k(printer, snapshot)
                printer.snapshot = snapshot
                if not printer.offered:
                    # AFC's settings wait for its first status: it says whether AFC evens out toolchange retraction.
                    printer.offered = True
                    retraction = snapshot.present and snapshot.toolchange_retraction
                    self._on_main(lambda: self._offer(lambda: self._offers.check(orca.host.preset_bundle(), retraction)))
            ids, extras = self._trays(printer, snapshot) if snapshot is not None else ({}, {})
            with self._lock:
                reading = set(printer.reading)
                dry_filaments = dict(printer.dry_filaments)
            job = self._job(printer, (status.get("print_stats") or {}).get("filename"))
            self._camera(printer)
            self._timelapse(printer)
            self._resonance_check(printer)
            self._swap_times(printer)
            self._nozzles(printer)
            self._prompt(printer)
            if snapshot is not None:
                self._message(printer, snapshot)
                self._afc_log(printer)
                self._upstream()
                self._shelf(printer, snapshot)
                self._devices(printer, snapshot, str((status.get("print_stats") or {}).get("state") or ""))
            message = push_status(status, snapshot, ids, extras, reading, printer.lights, job,
                                  printer.by_unit, dry_filaments, printer.chamber, printer.swap.times(),
                                  toolhead_parts(printer.nozzles, printer.saved_nozzles, printer.extruders),
                                  printer.client.url, printer.timelapse, printer.afc_log,
                                  self._latest, printer.wide, len(printer.extruders),
                                  self._probing(printer, status), printer.swap.lanes, printer.prompt.json(),
                                  printer.fans, printer.flow_calibration, printer.bed_keepouts,
                                  printer.shelf if snapshot is not None and snapshot.spoolman else None,
                                  printer.devices, printer.resonance_check)
            release_tray(message["print"], printer, time.monotonic())
            printer.pages = {key: message["print"][key] for key in PAGE_FIELDS if key in message["print"]}
            self._send(printer, message)

        def _message(self, printer: _Printer, snapshot) -> None:
            """AFC's error or warning as a notification with a Clear link that
            clears it in AFC, once for each message, in official OrcaSlicer:
            the AFC build shows it under the print progress on the Device tab
            (push_status()' agent_message)."""
            shown = (snapshot.message, snapshot.message_type) if snapshot.message else ("", "")
            if shown == printer.message_shown or prefs.afc_build():
                return
            printer.message_shown = shown
            if not snapshot.message:
                return
            text = "AFC on %s: %s" % (printer.name or printer.dev_id, snapshot.message)
            error = snapshot.message_type == "error"

            def clear():
                if self._live(printer):
                    self._run(printer, "AFC_CLEAR_MESSAGE", push=True)
                return True

            def show():
                ui = orca.host.ui
                level = ui.NotificationLevel.ErrorNotificationLevel if error else ui.NotificationLevel.WarningNotificationLevel
                ui.push_notification(level, text, "Clear", clear)

            self._on_main(show)

        def _probing(self, printer: _Printer, status: dict) -> bool:
            """Whether the printer probed its bed since the last push, from the
            G-code store's newest lines; only asked while a print or OrcaSlicer's
            G-code (a calibration) runs."""
            state = str((status.get("print_stats") or {}).get("state") or "").lower()
            if state != "printing" and not printer.prompt.busy():
                printer.probes = stage.ProbeWatch()
                return False
            try:
                answer = printer.client.get("/server/gcode_store", {"count": PROBE_LINES})
                entries = answer["gcode_store"]
            except (MoonrakerError, KeyError, TypeError):
                return False
            return printer.probes.update(entries)

        def _job(self, printer: _Printer, filename) -> dict:
            """job_info() of the file being printed, read once per file, and
            again every JOB_RETRY s while Moonraker has no estimate for it (its
            metadata comes a moment after an upload)."""
            if not isinstance(filename, str) or not filename:
                return {}
            known = printer.job
            if known is not None and known[0] == filename and ("estimated_time" in known[1] or time.monotonic() < known[2]):
                return known[1]
            try:
                metadata = printer.client.file_metadata(filename)
            except MoonrakerError:
                metadata = None
            info = job_info(metadata, filename, printer.client.url)
            # OrcaSlicer loads the thumbnail without the API key: one the printer refuses shows as a broken image.
            if "thumbnail_url" in info and not opens_without_key(info["thumbnail_url"]):
                del info["thumbnail_url"]
            printer.job = (filename, info, time.monotonic() + JOB_RETRY)
            return info

        def _camera(self, printer: _Printer) -> None:
            """The webcam the Device tab plays, read every CAMERA_EVERY s; a failed read keeps the last."""
            if time.monotonic() < printer.camera_due:
                return
            printer.camera_due = time.monotonic() + CAMERA_EVERY
            try:
                camera = controls.camera(printer.client.webcams(), printer.client.url)
            except MoonrakerError:
                return
            with self._lock:
                printer.camera = camera

        def _timelapse(self, printer: _Printer) -> None:
            """Whether moonraker-timelapse runs on the printer, its component in
            Moonraker and its macro in Klipper, read every CAMERA_EVERY s; a read
            that fails for another reason keeps the last."""
            if time.monotonic() < printer.timelapse_due:
                return
            printer.timelapse_due = time.monotonic() + CAMERA_EVERY
            try:
                printer.client.timelapse_settings()
            except PrinterUnreachable:
                return
            except MoonrakerError:  # Moonraker has no such endpoint
                printer.timelapse = False
                return
            try:
                answer = printer.client.objects_query({TIMELAPSE_MACRO: ["enable"]})
                macro = answer["status"][TIMELAPSE_MACRO]
            except MoonrakerError:
                return
            except (KeyError, TypeError):  # Klipper has no such macro
                macro = None
            printer.timelapse = isinstance(macro, dict) and macro.get("enable") is not None

        def _resonance_check(self, printer: _Printer) -> None:
            """Whether the printer's PRINT_START takes RESONANCE_CHECK=, read
            every CAMERA_EVERY s; a failed read keeps the last."""
            if time.monotonic() < printer.resonance_due:
                return
            printer.resonance_due = time.monotonic() + CAMERA_EVERY
            try:
                answer = printer.client.objects_query({RESONANCE_MACRO: [RESONANCE_VARIABLE]})
                macro = answer["status"][RESONANCE_MACRO]
            except MoonrakerError:
                return
            except (KeyError, TypeError):  # Klipper has no such macro
                macro = None
            printer.resonance_check = isinstance(macro, dict) and macro.get(RESONANCE_VARIABLE) is not None

        def _afc_log(self, printer: _Printer) -> None:
            """AFC.log for the Assistant page, read every LOG_EVERY s with its
            clear mark (once) and added to what was read before; a failed read
            keeps the last."""
            if time.monotonic() < printer.log_due:
                return
            printer.log_due = time.monotonic() + LOG_EVERY
            try:
                if printer.log_cleared is None:
                    printer.log_cleared = self._log_mark(printer)
                text = printer.client.log_tail(self._log_path(printer),
                                               afclog.TAIL if printer.log_entries else afclog.FIRST)
            except MoonrakerError:
                return
            printer.log_entries = afclog.merge(printer.log_entries, text)
            printer.afc_log = afclog.view(printer.log_entries, printer.log_cleared, printer.log_path)

        @staticmethod
        def _log_path(printer: _Printer) -> str:
            """AFC.log's path in the printer's Moonraker logs root, looked up once:
            a Snapmaker U1 keeps Klipper's logs in klippylogs/. When the root
            cannot be listed, or lists no AFC.log, the usual place is tried."""
            if printer.log_path is None:
                try:
                    printer.log_path = afclog.log_path(printer.client.log_files()) or afclog.LOG_NAME
                except MoonrakerError:
                    printer.log_path = afclog.LOG_NAME
            return printer.log_path

        @staticmethod
        def _log_mark(printer: _Printer) -> str:
            """The clear mark kept in Moonraker's database, "" for none."""
            try:
                item = printer.client.get("/server/database/item", {"namespace": DB_NAMESPACE, "key": "log_cleared"})
            except PrinterUnreachable:
                raise
            except MoonrakerError:  # no such item yet
                return ""
            value = item.get("value") if isinstance(item, dict) else None
            return value if isinstance(value, str) else ""

        def _clear_log(self, printer: _Printer) -> None:
            """The Assistant page's Clear: AFC's message queue emptied, and the
            errors and warnings AFC.log has so far left off the page, here and
            in every OrcaSlicer that shows this printer."""
            def clear():
                for _ in range(CLEAR_MAX):
                    answer = printer.client.objects_query({"AFC": ["message"]})
                    message = (((answer or {}).get("status") or {}).get("AFC") or {}).get("message")
                    if not (isinstance(message, dict) and message.get("message")):
                        break
                    printer.client.gcode("AFC_CLEAR_MESSAGE")
                mark = afclog.last_line(printer.client.log_tail(self._log_path(printer), afclog.TAIL))
                printer.client.post("/server/database/item",
                                    {"namespace": DB_NAMESPACE, "key": "log_cleared", "value": mark})

                def show():
                    printer.log_cleared = mark
                    printer.log_due = 0.0
                    self._push(printer)

                self._work(printer).submit(show)

            self._gcode.submit(lambda: self._quietly(clear))

        def _upstream(self) -> None:
            """AFC's newest versions on GitHub, read every upstream.EVERY s on a
            worker of their own; a read that finds none is tried again sooner."""
            if time.monotonic() < self._latest_due:
                return
            self._latest_due = time.monotonic() + upstream.EVERY

            def read():
                latest = upstream.read()
                if latest:
                    self._latest = latest
                else:
                    self._latest_due = time.monotonic() + upstream.RETRY

            self._web.submit(read)

        # -------------------------------------------------------- the Update page's BridgeBox and BoxTurtle rows

        def _devices(self, printer: _Printer, snapshot, print_state: str) -> None:
            """The BridgeBox and BoxTurtle rows (devices.py): the printer's AMS
            updater, Bambu units, displays and USB BoxTurtles, read every
            devices.EVERY s, and at each push
            while an update runs; a failed read keeps the last."""
            wanted = devices.query(snapshot)
            if not wanted:
                printer.devices = []
                return
            now = time.monotonic()
            with self._lock:
                jobs = {key: dict(job) for key, job in printer.device_jobs.items()}
            running = any(row["state"] == "running" for row in printer.devices) or \
                any(job.get("state") == "running" for job in jobs.values())
            if now >= printer.devices_due or running:
                printer.devices_due = now + devices.EVERY
                try:
                    answer = printer.client.objects_query(wanted)
                    status = answer.get("status") if isinstance(answer, dict) else None
                    printer.device_status = status if isinstance(status, dict) else {}
                except MoonrakerError:
                    pass
                try:
                    printer.device_items = printer.client.database_namespace(devices.DISPLAY_NAMESPACE)
                except PrinterUnreachable:
                    pass
                except MoonrakerError:  # no display left its address here
                    printer.device_items = None
            found = devices.displays(printer.device_items, printer.displays_seen, now)
            self._newest_firmware()
            printer.devices = devices.rows(printer.device_status, snapshot, found, self._newest, jobs, print_state)

        def _newest_firmware(self) -> None:
            """The newest BridgeBox and BoxTurtle firmware on GitHub, read every
            devices.NEWEST_EVERY s on the GitHub worker; a read that finds none
            is tried again sooner."""
            if time.monotonic() < self._newest_due:
                return
            self._newest_due = time.monotonic() + devices.NEWEST_EVERY

            def read():
                newest = devices.read_newest()
                if newest["bridge"] or newest["display"] or newest.get("turtle"):
                    self._newest = newest
                else:
                    self._newest_due = time.monotonic() + devices.NEWEST_RETRY

            self._web.submit(read)

        def _github_again(self) -> None:
            """OrcaSlicer asks for the versions each time the Update page opens:
            AFC's and the firmware's newest on GitHub are then read again at the
            next push, at most once each devices.NEWEST_ASKED s, instead of
            waiting out their own timers."""
            now = time.monotonic()
            if now < self._asked_due:
                return
            self._asked_due = now + devices.NEWEST_ASKED
            self._latest_due = self._newest_due = 0.0

        def _device_job(self, printer: _Printer, row_id: str, state: str = "", message: str = "",
                        progress: int = -1, push: bool = False, arrived: tuple = ()) -> None:
            """What the update the agent runs on a row is doing, shown on the
            row; no state ends it, so the printer's own report shows again.
            `arrived` is (version, message): the message the row shows instead
            once it reports that version."""
            with self._lock:
                if state:
                    printer.device_jobs[row_id] = {"state": state, "message": message, "progress": progress,
                                                   "arrived": arrived}
                else:
                    printer.device_jobs.pop(row_id, None)
            if push:
                printer.devices_due = 0.0
                self._work(printer).submit(lambda: self._push(printer))

        def _device_update(self, printer: _Printer, job: dict) -> int:
            """The Update page's Update on a BridgeBox or BoxTurtle row, which
            OrcaSlicer asked to confirm. An AMS unit's runs AFC's AMS updater, a
            BridgeBox's sends it the newest image through AFC_BAMBU_FLASH, a
            display's sends the newest display image to the display itself, and
            a BoxTurtle's writes the newest through AFC_TURTLE_FLASH."""
            row = next((r for r in printer.devices if r["id"] == job.get("device")), None)
            if row is None or not row["ready"]:
                return ERR_INVALID_RESULT
            row_id = row["id"]
            if row["kind"] == "ams":
                script = devices.ams_gcode(row)
                self._device_job(printer, row_id, "running", "Starting the update", push=True)

                def run():
                    try:
                        printer.client.gcode(script, timeout=devices.FLASH_TIMEOUT)
                        self._device_job(printer, row_id, push=True)  # the AMS updater reports it from here
                    except MoonrakerError as error:
                        self._device_job(printer, row_id, "failed", str(error), push=True)

                self._gcode.submit(run)
            elif row["kind"] == "bridge":
                self._device_job(printer, row_id, "running", "Downloading the BridgeBox firmware", 0, push=True)
                self._gcode.submit(lambda: self._flash_bridge(printer, row))
            elif row["kind"] == "turtle":
                self._device_job(printer, row_id, "running", "Downloading the BoxTurtle firmware", 0, push=True)
                self._gcode.submit(lambda: self._flash_turtle(printer, row))
            elif row["kind"] == "display":
                url = row["do"]["url"]
                try:
                    # Here, on OrcaSlicer's UI thread: the first time, OrcaSlicer asks whether the plugin
                    # may reach the display, which it cannot ask from the agent's threads.
                    devices.contact(url)
                except PermissionError:
                    self._device_job(printer, row_id, "failed",
                                     "OrcaSlicer was not allowed to reach the display at %s" % row["address"], push=True)
                    return SUCCESS
                except (OSError, ValueError) as error:
                    self._device_job(printer, row_id, "failed", "Could not reach the display at %s: %s"
                                     % (row["address"], devices.reason(error)), push=True)
                    return SUCCESS
                self._device_job(printer, row_id, "running", "Downloading the display firmware", 0, push=True)
                self._web.submit(lambda: self._update_display(printer, row))
            return SUCCESS

        def _flash_bridge(self, printer: _Printer, row: dict) -> None:
            """A BridgeBox's update: the signed image and its manifest from
            GitHub into the printer's config folder, then AFC_BAMBU_FLASH, which
            sends them to the bridge, where they are written and it restarts."""
            row_id, unit, chip = row["id"], row["do"]["unit"], row["do"]["chip"]
            name = devices.BRIDGE_IMAGES[chip].rsplit("/", 1)[1]
            try:
                image, manifest, version = devices.bridge_files(chip)
            except (OSError, ValueError) as error:
                self._device_job(printer, row_id, "failed",
                                 "Could not download the BridgeBox firmware: %s" % devices.reason(error), push=True)
                return

            def copied(sent, total):
                self._device_job(printer, row_id, "running", "Copying it to the printer", sent * 100 // max(total, 1))

            try:
                printer.client.upload(name + ".manifest.json", manifest, folder=devices.BRIDGE_FOLDER, root="config")
                printer.client.upload(name, image, copied, timeout=300.0, folder=devices.BRIDGE_FOLDER, root="config")
                self._device_job(printer, row_id, "running",
                                 "Sending it to the BridgeBox, which restarts once it is written", push=True)
                printer.client.gcode("AFC_BAMBU_FLASH UNIT=%s FILE=%s/%s" % (unit, devices.BRIDGE_FOLDER, name),
                                     timeout=devices.FLASH_TIMEOUT)
            except MoonrakerError as error:
                self._device_job(printer, row_id, "failed", str(error), push=True)
                return
            self._device_job(printer, row_id, "done", "The BridgeBox is restarting on %s" % version, push=True,
                             arrived=(version, "The BridgeBox now runs %s (was %s)" % (version, row["version"])))

        def _flash_turtle(self, printer: _Printer, row: dict) -> None:
            """A USB BoxTurtle's update: the image and its manifest from GitHub
            into the printer's config folder, then AFC_TURTLE_FLASH, which
            writes them over USB and waits for the board to come back on them."""
            row_id, unit = row["id"], row["do"]["unit"]
            name = devices.TURTLE_IMAGE.rsplit("/", 1)[1]
            try:
                image, manifest, version = devices.turtle_files()
            except (OSError, ValueError) as error:
                self._device_job(printer, row_id, "failed",
                                 "Could not download the BoxTurtle firmware: %s" % devices.reason(error), push=True)
                return

            def copied(sent, total):
                self._device_job(printer, row_id, "running", "Copying it to the printer", sent * 100 // max(total, 1))

            try:
                printer.client.upload(name + ".json", manifest, folder=devices.TURTLE_FOLDER, root="config")
                printer.client.upload(name, image, copied, timeout=120.0, folder=devices.TURTLE_FOLDER, root="config")
                self._device_job(printer, row_id, "running", "Writing it to the BoxTurtle", push=True)
                printer.client.gcode("AFC_TURTLE_FLASH UNIT=%s FILE=%s/%s" % (unit, devices.TURTLE_FOLDER, name),
                                     timeout=devices.TURTLE_TIMEOUT)
            except MoonrakerError as error:
                self._device_job(printer, row_id, "failed", str(error), push=True)
                return
            was = " (was %s)" % row["version"] if row["version"] else ""
            self._device_job(printer, row_id, "done", "The BoxTurtle now runs %s%s" % (version, was), push=True,
                             arrived=(version, "The BoxTurtle now runs %s%s" % (version, was)))

        def _update_display(self, printer: _Printer, row: dict) -> None:
            """A display's update: the display image from GitHub, sent to the
            display, which writes it and restarts."""
            row_id = row["id"]
            try:
                image, version = devices.display_image()
            except (OSError, ValueError) as error:
                self._device_job(printer, row_id, "failed",
                                 "Could not download the display firmware: %s" % devices.reason(error), push=True)
                return

            def sent(percent):
                self._device_job(printer, row_id, "running", "Sending it to the display", percent)

            try:
                devices.send_display(row["do"]["url"], image, sent)
            except (OSError, ValueError) as error:
                self._device_job(printer, row_id, "failed",
                                 "The display did not take the update: %s" % devices.reason(error), push=True)
                return
            self._device_job(printer, row_id, "done", "The display is restarting on %s" % version, push=True,
                             arrived=(version, "The display now runs %s (was %s)" % (version, row["version"])))

        def _installer_command(self, printer: _Printer, job: dict) -> int:
            """The installer window (installer.py): watch, while it is open, then
            start AFC's updater or installer, answer it, type a password into it,
            or stop it. Each runs on the installer thread, whose next read sends
            the window what came of it. A password goes to AFC's endpoint, never
            as G-code, and is kept nowhere."""
            action, watch = job.get("action"), printer.installer
            if action == "watch":
                on = job.get("on") is True

                def watched():
                    watch.watch(on, time.monotonic())
                    self._installer_now(printer)

                self._installer.submit(watched)
                return SUCCESS
            branch = job.get("branch", "")
            if action == "start" and job.get("mode") in installer.MODES and installer.branch_ok(branch):
                script = installer.start_gcode(job["mode"], branch)
            elif action == "answer" and isinstance(job.get("text"), str):
                script = installer.answer_gcode(job["text"])
            elif action == "password" and isinstance(job.get("text"), str):
                script = ""
            elif action == "stop":
                script = "AFC_INSTALLER_STOP"
            else:
                return ERR_INVALID_RESULT

            def run():
                if action == "start":
                    watch.start()
                elif action == "answer" and watch.asks_password():
                    watch.note(installer.NO_PASSWORDS)
                    self._installer_now(printer)
                    return
                elif action == "password" and not watch.takes_password():
                    watch.note(installer.NOT_ASKING)
                    self._installer_now(printer)
                    return
                try:
                    if action == "password":
                        printer.client.post(installer.PASSWORD_PATH, {"password": job["text"]},
                                            timeout=installer.GCODE_TIMEOUT)
                    else:
                        printer.client.gcode(script, timeout=installer.GCODE_TIMEOUT)
                    watch.note("")
                except MoonrakerError as error:
                    watch.note(str(error))
                self._installer_now(printer)

            self._installer.submit(run)
            return SUCCESS

        def _installer_tick(self) -> None:
            """Each printer whose installer window is open: AFC's status of the
            session and what its log gained, sent to the window when it changed."""
            now = time.monotonic()
            for printer in self._printers():
                if printer.connected and printer.installer.watching(now):
                    self._installer_read(printer, now)

        def _installer_now(self, printer: _Printer) -> None:
            """A read for the window at once, rather than at the next tick."""
            now = time.monotonic()
            if printer.connected and printer.installer.watching(now):
                self._installer_read(printer, now)

        def _installer_read(self, printer: _Printer, now: float) -> None:
            try:
                answer = printer.client.objects_query({installer.OBJECT: installer.FIELDS})
                status = answer["status"][installer.OBJECT]
            except (MoonrakerError, KeyError, TypeError):
                status = None  # Klipper restarting
            path = installer.log_path(self._log_path(printer))
            message = printer.installer.update(status, lambda offset: printer.client.log_from(path, offset), now)
            if message is not None:
                printer.window = message
                self._send(printer, {"print": {"command": "afc_installer", "installer": message}})

        def _swap_times(self, printer: _Printer) -> None:
            """AFC's change times (swaptimes.py): AFC.log once a connection, its
            stats every STATS_EVERY s."""
            if time.monotonic() < printer.stats_due:
                return
            printer.stats_due = time.monotonic() + STATS_EVERY
            if not printer.swap.seeded:
                try:
                    printer.swap.seed(printer.client.log_tail(self._log_path(printer), swaptimes.LOG_TAIL))
                except MoonrakerError:
                    printer.swap.seeded = True  # no log: only the changes seen while connected count
            try:
                printer.swap.update(printer.client.database_namespace("afc_stats"))
            except MoonrakerError:
                pass

        def _nozzles(self, printer: _Printer) -> None:
            """The toolheads' nozzle sizes, read every NOZZLES_EVERY s; a failed read keeps the last."""
            if time.monotonic() < printer.nozzles_due:
                return
            printer.nozzles_due = time.monotonic() + NOZZLES_EVERY
            try:
                item = printer.client.get("/server/database/item", {"namespace": DB_NAMESPACE, "key": NOZZLES_KEY})
                saved = item.get("value") if isinstance(item, dict) else None
                printer.saved_nozzles = saved if isinstance(saved, dict) else {}
            except PrinterUnreachable:
                return
            except MoonrakerError:  # none set yet
                printer.saved_nozzles = {}
            try:
                listed = printer.client.objects_list()
                macros = keepouts.macro_objects(listed.get("objects") if isinstance(listed, dict) else listed)
                query = {"configfile": ["settings"], "toolhead": ["axis_maximum"]}
                query.update({name: None for name in macros})
                answer = printer.client.objects_query(query)
            except MoonrakerError:
                return
            try:
                status = answer["status"]
                settings = status["configfile"]["settings"]
            except (KeyError, TypeError):
                return
            printer.nozzles = toolhead_nozzles(settings) or printer.nozzles
            printer.limits = klipper_limits(settings) or printer.limits
            axis = (status.get("toolhead") or {}).get("axis_maximum") or ()
            printer.bed_keepouts = keepouts.bed_keepouts({name: status.get(name) for name in macros},
                                                         settings.get("afc") if isinstance(settings, dict) else None,
                                                         list(axis[:2]) or None)

        def _set_nozzle(self, printer: _Printer, job: dict) -> int:
            """Printer Parts' nozzle for one toolhead, kept in Moonraker's database
            for every OrcaSlicer that shows this printer; size 0 goes back to Klipper's.
            A command without nozzle_flow keeps the flow saved before."""
            index, size, kind = job.get("extruder_index"), _number(job.get("nozzle_diameter")), job.get("nozzle_type")
            flow = job.get("nozzle_flow")
            if (not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < 64 or size is None
                    or not 0 <= size <= 3 or kind not in NOZZLE_TYPES + ("",)
                    or (flow is not None and flow not in NOZZLE_FLOWS + ("",))):
                return ERR_INVALID_RESULT

            def save():
                try:
                    item = printer.client.get("/server/database/item", {"namespace": DB_NAMESPACE, "key": NOZZLES_KEY})
                    saved = item.get("value") if isinstance(item, dict) else None
                except PrinterUnreachable:
                    return
                except MoonrakerError:  # none set yet
                    saved = None
                saved = dict(saved) if isinstance(saved, dict) else {}
                old = saved.get(str(index))
                kept = flow if flow is not None else (old.get("flow", "") if isinstance(old, dict) else "")
                if size > 0 or kind or kept:
                    saved[str(index)] = {"diameter": float(size), "type": kind, "flow": kept}
                else:
                    saved.pop(str(index), None)
                printer.client.post("/server/database/item", {"namespace": DB_NAMESPACE, "key": NOZZLES_KEY, "value": saved})
                printer.saved_nozzles = saved
                self._push(printer)

            self._work(printer).submit(lambda: self._quietly(save))
            return SUCCESS

        def _prompt(self, printer: _Printer) -> None:
            """The console's prompts, read for a while after OrcaSlicer sends G-code
            (the Calibration window's), while it runs and while a prompt is open."""
            if not printer.prompt.busy() and time.monotonic() > printer.prompt_until:
                return
            token = printer.prompt.token()
            try:
                answer = printer.client.get("/server/gcode_store", {"count": prompt.LINES})
                entries = answer["gcode_store"]
            except (MoonrakerError, KeyError, TypeError):
                return
            printer.prompt.feed(entries, token)

        def _gcode_to_end(self, printer: _Printer, script: str) -> None:
            """Runs `script` and returns when Klipper has finished it. A proxy in
            front of Moonraker (nginx gives up after 60 s) answers 504 while Klipper
            is still at it; Klipper runs G-code in order, so the first M400 sent
            after it that comes back says it ended."""
            deadline = time.monotonic() + LANE_MOVE_TIMEOUT
            try:
                printer.client.gcode(script, timeout=LANE_MOVE_TIMEOUT)
                return
            except GatewayTimeout:
                pass
            while True:
                try:
                    printer.client.gcode("M400", timeout=max(1.0, deadline - time.monotonic()))
                    return
                except GatewayTimeout:
                    if time.monotonic() > deadline:
                        raise

        def _store_time(self, printer: _Printer):
            """Time of the G-code store's newest line, None when it can't be read."""
            try:
                entries = printer.client.get("/server/gcode_store", {"count": 1})["gcode_store"]
                return entries[-1].get("time") if entries and isinstance(entries[-1], dict) else None
            except (MoonrakerError, KeyError, TypeError):
                return None

        def _kept_k(self, printer: _Printer, snapshot) -> None:
            """Gives each lane with no Spoolman spool the K set for it in the tray
            popup, which sync then puts in its filament slot and a print applies,
            until the lane gets a spool or another filament, or AFC autocal
            measures it again."""
            with self._lock:
                for name, (k, key, autocal) in list(printer.lane_k.items()):
                    lane = snapshot.find_lane(name)
                    if lane is None or not lane.has_filament or lane.spool_id > 0 or spool_key(lane) != key \
                            or snapshot.autocal_k.get(name) != autocal:
                        del printer.lane_k[name]
                    else:
                        lane.flow_k = k

        def _works_out_ids(self, printer: _Printer) -> bool:
            """Whether "Match and save filament IDs" is on for the printer: the
            plugin then works out a filament id for each spool from
            its vendor and name and saves it to Spoolman and AFC. Off, only an
            id AFC already holds for a lane picks its preset."""
            with self._lock:
                return printer.dev_id in self._id_printers

        def _trays(self, printer: _Printer, snapshot) -> tuple:
            """For each loaded tray: the filament id of the preset that fits its
            spool best, and the fields OrcaSlicer's sync makes the spool's own
            preset from, with the preset picked for the lane in the tray popup."""
            work_out = self._works_out_ids(printer)
            with self._lock:
                candidates, cache = self._candidates, self._match
                for name, (_, keys) in list(printer.lane_presets.items()):
                    lane = snapshot.find_lane(name)
                    if lane is None or not lane.has_filament or spool_key(lane) not in keys:
                        del printer.lane_presets[name]
                picked = {name: preset for name, (preset, _) in printer.lane_presets.items()}
            ids, extras = {}, {}
            for tray, lane in trays.lanes_by_tray(snapshot).items():
                if not lane.has_filament:
                    continue
                key = (lane.material, lane.sub_type, lane.vendor, lane.filament_name, lane.filament_id, lane.bambu_id,
                       work_out)
                if key not in cache:
                    product = presets.product_id(lane, candidates, self._ids) if work_out else ""
                    cache[key] = (presets.match(lane, candidates, self._ids, work_out),
                                  presets.best(lane, candidates, self._ids, work_out),
                                  (product or presets.own_id(lane, candidates, self._ids)) if work_out else "")
                ids[tray], base, product = cache[key]
                if product and lane.spool_id > 0 and not lane.filament_id:
                    self._save_filament_id(printer, snapshot, lane.spool_id, product)
                extra = {}
                names = presets.spool_preset_names(lane)
                if names:
                    extra["spool"] = trays.spool_json(lane, names, base)
                if lane.name in picked:
                    extra["filament_preset"] = picked[lane.name]
                elif not names and base:
                    # A spool with nothing to name its own preset gets the best fit, mostly
                    # "Generic <material>", as the sync's pick: matched by id instead, the sync lists
                    # it as an unknown filament falling back on a generic preset.
                    extra["filament_preset"] = base
                extras[tray] = extra
            return ids, extras

        def _fill_filament_ids(self, printer: _Printer) -> None:
            """On a sync while "Match and save filament IDs" is on,
            gives every Spoolman filament with no id the one a spool of it would
            get (AFCManager.fill_filament_ids()), shelf spools too, so a spool is
            matched exactly from its first load. Ids already there stay; after
            the first sync this is one read of Spoolman's filaments."""
            snapshot = printer.snapshot
            if snapshot is None or not snapshot.spoolman or not self._works_out_ids(printer):
                return
            spoolman = protocol.spoolman_for_printer(snapshot.spoolman_url, printer.client.url)
            with self._lock:
                candidates = list(self._candidates)

            def fill():
                written, error = printer.manager.fill_filament_ids(printer.client, candidates, self._ids,
                                                                   spoolman_url=spoolman)
                if error:
                    print("AFC: could not give Spoolman filaments their ids: %s" % error)
                elif written:
                    print("AFC: %d Spoolman filament(s) got an OrcaSlicer filament id" % written)
            self._spoolman.submit(fill)

        def _shelf(self, printer: _Printer, snapshot) -> None:
            """Reads what the filament sync makes every Spoolman filament's own
            preset from (AFCManager.shelf_spools()) once a minute, and at each
            sync for the next one, so a filament no lane holds can be picked
            for a print all the same."""
            now = time.monotonic()
            if not snapshot.spoolman or now < printer.shelf_due:
                return
            printer.shelf_due = now + SHELF_EVERY
            spoolman = protocol.spoolman_for_printer(snapshot.spoolman_url, printer.client.url)
            work_out = self._works_out_ids(printer)
            with self._lock:
                candidates = list(self._candidates)

            def read():
                found, error = printer.manager.shelf_spools(printer.client, candidates, self._ids, spoolman, work_out)
                if not error:
                    printer.shelf = found
            self._spoolman.submit(read)

        def _save_filament_id(self, printer: _Printer, snapshot, spool: int, filament_id: str) -> None:
            """Puts the id of the preset a spool matched on its Spoolman filament
            once, or for a spool no system filament is, the id of the preset the
            sync makes for it, so AFC hands it to OrcaSlicer in lane_data and the
            next match is exact, in this OrcaSlicer and in others."""
            with self._lock:
                if (printer.client.url, spool) in self._id_saves:
                    return
                self._id_saves.add((printer.client.url, spool))
            spoolman = protocol.spoolman_for_printer(snapshot.spoolman_url, printer.client.url)
            self._spoolman.submit(lambda: printer.manager.save_filament_id(printer.client, spool, filament_id, spoolman))

        # -------------------------------------------------------- requests

        def send_message(self, dev_id, json_str, qos, flag):
            return self._request(dev_id, json_str)

        def send_message_to_printer(self, dev_id, json_str, qos, flag):
            return self._request(dev_id, json_str)

        def _request(self, dev_id: str, json_str: str) -> int:
            try:
                data = json.loads(json_str)
            except ValueError:
                return ERR_INVALID_RESULT
            if not isinstance(data, dict):
                return ERR_INVALID_RESULT
            printer = self._find(str(dev_id or ""))
            if printer is None:
                return FAILED

            def part(key):
                value = data.get(key)
                return value if isinstance(value, dict) else {}

            info, system, pushing, job = part("info"), part("system"), part("pushing"), part("print")
            if info.get("command") == "get_version":
                self._github_again()
                reply = {"info": {"command": "get_version", "sequence_id": info.get("sequence_id", ""),
                                  "result": "success",
                                  "module": [{"name": "ota", "sw_ver": printer.version or "1.0.0",
                                              "product_name": "Klipper"}]}}
                self._work(printer).submit(lambda: self._send(printer, reply))
            elif system.get("command") == "ledctrl":
                return self._lamp(printer, system)
            elif system.get("command") == "get_access_code":
                reply = {"system": {"command": "get_access_code", "sequence_id": system.get("sequence_id", ""),
                                    "access_code": printer.access_code}}
                self._work(printer).submit(lambda: self._send(printer, reply))
            elif pushing.get("command") == "pushall":
                if pushing.get("tray_tool") is True:
                    printer.by_unit = True
                if pushing.get("tray_bits64") is True:
                    printer.wide = True
                self._work(printer).submit(lambda: self._push(printer))
            elif job.get("command"):
                return self._print_command(printer, job)
            return SUCCESS

        def _print_command(self, printer: _Printer, job: dict) -> int:
            command = job.get("command")
            if command == "gcode_line":
                script = job.get("param")
                if not isinstance(script, str):
                    return ERR_INVALID_RESULT
                reply = {"command": "gcode_line", "param": script}
                # The fan popup sends M106 P<its fan id>, which Klipper's M106 reads as the part fan.
                fan = controls.fan_gcode(printer.fans, script)
                if fan is not None:
                    if not fan:
                        return ERR_CAP_NOT_AVAILABLE
                    script = fan
                self._watched_gcode(printer, script, job, reply)
            elif command == "agent_flow_calibration":
                return self._flow_calibration(printer, job)
            elif command in _PRINT_ENDPOINTS:
                self._gcode.submit(lambda: self._quietly(lambda: printer.client.post(_PRINT_ENDPOINTS[command], {},
                                                                                     timeout=LANE_MOVE_TIMEOUT)))
            elif command == "set_bed_temp" and _number(job.get("temp")) is not None:
                self._run(printer, "SET_HEATER_TEMPERATURE HEATER=heater_bed TARGET=%d" % job["temp"])
            elif command == "set_nozzle_temp" and _number(job.get("target_temp")) is not None:
                index = job.get("extruder_index")
                heater = "extruder%d" % index if isinstance(index, int) and index > 0 else "extruder"
                self._run(printer, "SET_HEATER_TEMPERATURE HEATER=%s TARGET=%d" % (heater, job["target_temp"]))
            elif command == "print_speed":
                script = controls.speed_gcode(job.get("param"))
                if not script:
                    return ERR_INVALID_RESULT
                self._run(printer, script, push=True)
            elif command == "home":
                self._run(printer, "G28")
            elif command == "clear_agent_message":
                self._run(printer, "AFC_CLEAR_MESSAGE", push=True)
            elif command == "clear_agent_log":
                self._clear_log(printer)
            elif command == "afc_device_update":
                return self._device_update(printer, job)
            elif command == "afc_installer":
                return self._installer_command(printer, job)
            elif command == "afc_runout":
                return self._runout(printer, job)
            elif command == "afc_layout":
                return self._layout_moves(printer, job)
            elif command == "print_option" and isinstance(job.get("auto_switch_filament"), bool):
                self._backup(printer, job["auto_switch_filament"])
            elif command == "ams_filament_setting":
                return self._filament_setting(printer, job)
            elif command == "set_toolhead_nozzle":
                return self._set_nozzle(printer, job)
            elif command == "extrusion_cali_set":
                return self._tray_k(printer, job)
            elif command == "ams_filament_drying":
                return self._drying(printer, job)
            elif command == "ams_change_filament":
                try:
                    script = controls.change_filament_gcode(printer.snapshot, job, self._layout(printer)) if printer.snapshot else ""
                except AFCError:
                    script = ""
                if not script:
                    return FAILED
                self._run(printer, script, push=True)
            return SUCCESS

        def _watched_gcode(self, printer: _Printer, script: str, job: dict, reply: dict, note: str = "",
                           after=None) -> None:
            """Runs G-code OrcaSlicer's Calibration window waits on: the prompts
            it opens, the errors it prints and Klipper's answers starting with
            `note` go to agent_prompt, and `reply` back when it ends, after
            `after()` when it worked."""
            if isinstance(job.get("sequence_id"), str):
                reply["sequence_id"] = job["sequence_id"]
            printer.prompt_until = time.monotonic() + prompt.WATCH
            printer.prompt.start(note)

            def run():
                try:
                    printer.prompt.mark(self._store_time(printer))
                    self._gcode_to_end(printer, script)
                    reply["result"] = "success"
                    if after is not None:
                        after()
                except MoonrakerError:
                    reply["result"] = "failed"
                finally:
                    printer.prompt.finish()
                self._send(printer, {"print": reply})
                # A prompt the G-code opened shows now, not at the next push.
                self._work(printer).submit(lambda: self._push(printer))

            self._gcode.submit(run)

        def _flow_calibration(self, printer: _Printer, job: dict) -> int:
            """The Calibration tab's U1 Flow Calibration: loads the tray's lane
            and has AFC autocal measure its K with the U1's flow calibration,
            which autocal saves on the lane's Spoolman spool. The window shows
            autocal's answer (the K it stored) when it ends."""
            tray = job.get("tray_id")
            # The page names the tray unit * 4 + slot, as the tray popup does (_tray_k()).
            tool = self._layout(printer).tool(tray // 4, tray % 4) if isinstance(tray, int) and tray >= 0 else -1
            lane = controls.lane_of(printer.snapshot, tool)
            if lane is None or not printer.flow_calibration:
                return ERR_INVALID_RESULT
            script = flow_calibration_gcode(lane, printer.snapshot.current_lane)

            def measured():
                # Autocal saves K on the lane's spool; a lane with no spool keeps it in Klipper only,
                # so the agent keeps it too (_kept_k()), as for the tray popup's Factor K.
                try:
                    entries = printer.client.get("/server/gcode_store", {"count": prompt.LINES})["gcode_store"]
                except (MoonrakerError, KeyError, TypeError):
                    return
                k = stored_flow_k(entries, lane.name)
                if k is None or not 0 < k < 2:
                    return
                with self._lock:
                    if lane.spool_id > 0:
                        printer.manager.saved_flow_k(lane.spool_id, k)
                    else:
                        printer.lane_k[lane.name] = (k, spool_key(lane), printer.snapshot.autocal_k.get(lane.name))

            self._watched_gcode(printer, script, job, {"command": "agent_flow_calibration", "tray_id": tray},
                                FLOW_K_NOTE, measured)
            return SUCCESS

        def _run(self, printer: _Printer, script: str, push: bool = False) -> None:
            def run():
                self._quietly(lambda: printer.client.gcode(script, timeout=LANE_MOVE_TIMEOUT))
                if push:
                    self._work(printer).submit(lambda: self._push(printer))

            self._gcode.submit(run)

        # -------------------------------------------------------- the Device tab's controls

        def _layout_moves(self, printer: _Printer, job: dict) -> int:
            """Sync layout to AFC (layout.py): the lanes the spools went to, with
            what each spool's old lane knew. The reply says how each lane took it."""
            if printer.snapshot is None:
                return FAILED
            try:
                lines, outcome = layout.apply_gcode(printer.snapshot, job.get("moves"))
            except AFCError:
                return ERR_INVALID_RESULT
            reply = {"command": "afc_layout", "lanes": outcome}
            if isinstance(job.get("sequence_id"), str):
                reply["sequence_id"] = job["sequence_id"]

            def run():
                try:
                    if lines:
                        printer.client.gcode("\n".join(lines), timeout=LANE_MOVE_TIMEOUT)
                    reply["result"] = "success"
                except MoonrakerError:
                    reply["result"] = "failed"
                self._send(printer, {"print": reply})
                self._work(printer).submit(lambda: self._push(printer))

            self._gcode.submit(run)
            return SUCCESS

        def _runout(self, printer: _Printer, job: dict) -> int:
            """Runout lanes from the tray popup and the Auto Refill dialog: one
            lane's ("lane", and "runout", "" for none), every set of matching
            spools ("action": "match") or none ("action": "clear")."""
            snapshot = printer.snapshot
            if snapshot is None:
                return FAILED
            action = job.get("action")
            if action == "match":
                links = runout.matching_links(snapshot)
            elif action == "clear":
                links = runout.clear_links(snapshot)
            elif isinstance(job.get("lane"), str) and isinstance(job.get("runout", ""), str):
                links = [(job["lane"], job.get("runout", ""))]
            else:
                return ERR_INVALID_RESULT
            try:
                script = runout.links_gcode(snapshot, links)
            except AFCError:
                return ERR_INVALID_RESULT
            if script:
                self._run(printer, "\n".join(script), push=True)
            return SUCCESS

        def _backup(self, printer: _Printer, on: bool) -> None:
            """AMS Settings' AMS filament backup switch (manager.set_backup())."""
            def run():
                try:
                    printer.manager.set_backup(printer.client, {"on": on})
                except MoonrakerError:
                    pass
                self._push(printer)

            self._work(printer).submit(run)

        def _print_anyway(self, printer: _Printer, snapshot, text: str) -> bool:
            """In official OrcaSlicer, with "Check spools and toolheads before
            printing" on: whether to go on with a print printcheck.py warns
            about, asked of the user. The AFC build's print dialog checks the
            print itself."""
            def read():
                if prefs.afc_build() or not prefs.get("print_checks"):
                    return None
                try:
                    return presets_for(orca.host.preset_bundle(), printer.dev_id)
                except Exception:  # starting up or closing: the other checks still run
                    return []

            names = self._from_main(read)
            if names is None:
                return True
            with self._lock:
                candidates = self._candidates
            work_out = self._works_out_ids(printer)
            known = bool(printer.nozzles) or (snapshot is not None and snapshot.present)
            parts = toolhead_parts(printer.nozzles, printer.saved_nozzles, printer.extruders) if known else []
            problems = printcheck.warnings(text, snapshot, parts, names,
                                           lambda lane: presets.temp_range(lane, candidates, self._ids, work_out))
            if not problems:
                return True
            try:
                answer = orca.host.ui.message("\n\n".join(problems + ["Print anyway?"]), "AFC", "yes_no", "warning")
            except Exception:  # closing
                return False
            return answer == "yes"

        def _backups(self, printer: _Printer, snapshot, text: str, start: bool) -> None:
            """AMS filament backup for a print sent to the printer: matching
            spools linked for the lanes its file prints with. An upload while a
            print runs leaves that print's runout lanes alone."""
            if snapshot is None or not snapshot.filament_backup:
                return
            try:
                if not start and printer.client.print_state() in ("printing", "paused"):
                    return
                used = [lane.name for lane in map(snapshot.lane_for_tool, gcode.tools_printed(text)) if lane]
                if used:
                    printer.manager.link_backups(printer.client, snapshot, used)
            except MoonrakerError:
                pass  # the print goes on with the runout lanes it has

        def _filament_setting(self, printer: _Printer, job: dict) -> int:
            """The tray popup: the lane takes its color and material, and the
            preset picked for it until it gets another spool (in AFC too, as
            its vendor and filament name where AFC has SET_FILAMENT_INFO, and
            as its filament id where AFC's lanes carry one and the printer's
            "Match and save filament IDs" is on). A reset (no filament)
            drops the pick."""
            lane = controls.lane_of(printer.snapshot, self._layout(printer).tool(job.get("ams_id"), job.get("slot_id")))
            if lane is None:
                return FAILED
            reset = not job.get("tray_info_idx")
            preset = job.get("filament_preset")
            info = None
            if printer.filament_info and not reset and isinstance(preset, str) and preset:
                with self._lock:
                    candidates = self._candidates
                info = presets.picked_spool_info(preset, candidates)
            ids = printer.filament_info and printer.snapshot.filament_ids and self._works_out_ids(printer)
            try:
                script = controls.filament_setting_gcode(printer.snapshot, lane, job, ids, info) \
                    if ids or not reset else []
            except AFCError:
                return ERR_INVALID_RESULT
            with self._lock:
                if reset:
                    printer.lane_presets.pop(lane.name, None)
                elif isinstance(preset, str) and preset:
                    # The pick holds through the vendor and name it sends, which change the
                    # lane's spool_key() once AFC has them.
                    after = lane
                    if any(line.startswith(SET_FILAMENT_INFO + " ") and (" VENDOR=" in line or " NAME=" in line)
                           for line in script):
                        after = replace(lane, **{k: v for k, v in zip(("vendor", "filament_name"), info)
                                                 if protocol.is_safe_text(v)})
                    printer.lane_presets[lane.name] = (preset, (spool_key(lane), spool_key(after)))
            if not reset:
                # Echoed as a Bambu printer does: OrcaSlicer shows the tray's new filament from the
                # echo and holds it through the next three pushes, which would otherwise keep it.
                reply = filament_setting_reply(job, lane)
                self._work(printer).submit(lambda: self._send(printer, {"print": reply}))
            if script:
                self._run(printer, "\n".join(script), push=True)
            else:
                self._work(printer).submit(lambda: self._push(printer))
            return SUCCESS

        def _tray_k(self, printer: _Printer, job: dict) -> int:
            """The tray popup's Factor K: saved on the lane's Spoolman spool as
            its flow K, which filament sync puts in the slot and AFC autocal
            applies when the lane loads. A lane without a spool keeps it here
            (_kept_k()) for sync and prints, until OrcaSlicer closes."""
            tray, k = job.get("tray_id"), _number(job.get("k_value"))
            # The popup names the tray unit * 4 + slot, an AMS HT's too.
            tool = self._layout(printer).tool(tray // 4, tray % 4) if isinstance(tray, int) and tray >= 0 else -1
            lane = controls.lane_of(printer.snapshot, tool)
            if lane is None or k is None or not 0 < k < 2:
                return ERR_INVALID_RESULT
            # The popup shows K to four places: one confirmed unchanged keeps the spool's own.
            if lane.flow_k >= 0 and abs(k - lane.flow_k) < 0.00005:
                return SUCCESS
            if lane.spool_id <= 0:
                with self._lock:
                    printer.lane_k[lane.name] = (k, spool_key(lane), printer.snapshot.autocal_k.get(lane.name))
                self._work(printer).submit(lambda: self._push(printer))
                return SUCCESS
            spoolman = protocol.spoolman_for_printer(printer.snapshot.spoolman_url, printer.client.url)

            def run():
                printer.manager.save_flow_k(printer.client, lane.spool_id, k, spoolman)
                self._push(printer)

            self._work(printer).submit(run)
            return SUCCESS

        def _layout(self, printer: _Printer) -> trays.Layout:
            """The units and slots the Device tab shows AFC's T numbers in."""
            return trays.layout(printer.snapshot, printer.by_unit, printer.wide)

        def _drying(self, printer: _Printer, job: dict) -> int:
            """The drying popup of a unit with a dryer: starts it (mode 1, for
            `duration` hours) or stops it (mode 0). OrcaSlicer's popup allows an
            AMS 2 Pro's 65 C; a unit that dries cooler (an ACE's 55 C) dries at its most."""
            box = self._layout(printer).box(job.get("ams_id"))
            unit = printer.snapshot.find_unit(box.unit) if box is not None and box.unit and printer.snapshot else None
            if unit is None or unit.dryer is None:
                return ERR_CAP_NOT_AVAILABLE
            if job.get("mode") == 0:
                request = {"action": "stop"}
            elif not unit.dryer.online:
                return ERR_CAP_NOT_AVAILABLE  # AFC_ACE_DRY would only answer "ACE not connected"
            else:
                temp, hours = _number(job.get("temp")), _number(job.get("duration"))
                if temp is None or hours is None:
                    return ERR_INVALID_RESULT
                if unit.dryer.max_temp > 0:
                    temp = min(temp, unit.dryer.max_temp)
                request = {"action": "start", "temp": temp, "minutes": hours * 60, "rotate": job.get("rotate_tray") is True}
            try:
                script = protocol.build_dry_gcode(printer.snapshot, unit.name, request)
            except AFCError:
                return ERR_INVALID_RESULT
            filament = job.get("filament")
            with self._lock:
                printer.dry_filaments[unit.name] = filament if request["action"] == "start" and isinstance(filament, str) else ""
            self._run(printer, script, push=True)
            return SUCCESS

        def _lamp(self, printer: _Printer, system: dict) -> int:
            """The lamp switches every light find_lights() found. OrcaSlicer sends
            chamber_light2 alongside chamber_light; the one switch does both."""
            mode = system.get("led_mode")
            if system.get("led_node") != "chamber_light" or mode not in ("on", "off"):
                return SUCCESS
            if not printer.lights:
                return ERR_CAP_NOT_AVAILABLE
            self._run(printer, "\n".join(controls.light_gcode(printer.lights, mode == "on")), push=True)
            return SUCCESS

        def command_ams_refresh_rfid(self, dev_id, ams_id, slot_id, sequence_id, lan_mode):
            """A tray's refresh button: the lane's unit reads the spool's tag
            again (controls.rfid_scan_gcode()), the tray spinning meanwhile."""
            printer = self._find(str(dev_id or ""))
            if printer is None or not printer.connected:
                return FAILED
            # OrcaSlicer names the tray (ams_id -1) or the unit and slot.
            shown = self._layout(printer)
            tool = shown.tool_of_tray(slot_id) if isinstance(ams_id, int) and ams_id < 0 else shown.tool(ams_id, slot_id)
            lane = controls.lane_of(printer.snapshot, tool)
            script = controls.rfid_scan_gcode(lane, printer.readers) if lane is not None else ""
            if not script:
                return ERR_CAP_NOT_AVAILABLE
            with self._lock:
                printer.reading.add(tool)

            def run():
                try:
                    self._quietly(lambda: printer.client.gcode(script, timeout=LANE_MOVE_TIMEOUT))
                finally:
                    with self._lock:
                        printer.reading.discard(tool)
                    self._work(printer).submit(lambda: self._push(printer))

            self._work(printer).submit(lambda: self._push(printer))
            self._gcode.submit(run)
            return SUCCESS

        @staticmethod
        def _quietly(call) -> None:
            try:
                call()
            except MoonrakerError:
                pass  # the next push shows the printer as it is

        # -------------------------------------------------------- printing (a job thread)

        def start_send_gcode_to_sdcard(self, params, update_fn, cancel_fn, wait_fn):
            if params.project_name == "verify_job":
                # The print dialog's LAN check: the agent reaches the printer, or the dialog asks for its address.
                printer = self._find(str(params.dev_id or ""))
                return SUCCESS if printer is not None and printer.connected else FAILED
            return self._print(PrintJob.from_params(params, start=False), update_fn, cancel_fn)

        def start_local_print(self, params, update_fn, cancel_fn):
            return self._print(PrintJob.from_params(params), update_fn, cancel_fn)

        def start_local_print_with_record(self, params, update_fn, cancel_fn, wait_fn):
            return self._print(PrintJob.from_params(params), update_fn, cancel_fn)

        def start_print(self, params, update_fn, cancel_fn, wait_fn):
            return self._print(PrintJob.from_params(params), update_fn, cancel_fn)

        # -------------------------------------------------------- the AFC tab's Log and Updates (board.py)

        def _serving(self, url: str):
            """The connected printer at Moonraker address `url`, the selected one
            before a watched one; None when the agent serves none there."""
            for printer in self._printers():
                if printer.connected and same_address(printer.client.url, url):
                    return printer
            return None

        def page_view(self, url: str):
            """What the AFC build's Assistant and Update pages show of the
            printer at `url` (PAGE_FIELDS of its last push) and its installer
            window, for the AFC tab; None when the agent does not serve it."""
            printer = self._serving(url)
            if printer is None:
                return None
            return dict(printer.pages, window=printer.window)

        def page_command(self, url: str, job: dict) -> int:
            """One of those pages' commands from the AFC tab, as OrcaSlicer
            sends it: clear_agent_log, afc_device_update or afc_installer."""
            printer = self._serving(url)
            if printer is None or job.get("command") not in PAGE_COMMANDS:
                return FAILED
            return self._print_command(printer, job)

        def start_sdcard_print(self, params, update_fn, cancel_fn):
            # Print on the Device tab's Storage page: a file already on the printer, on the dialog's trays.
            job = PrintJob.from_params(params)
            job.stored = str(params.dst_file or "")
            if not job.stored:
                return ERR_FILE_NOT_EXIST
            return self._print(job, update_fn, cancel_fn)

        def _print(self, job: PrintJob, update_fn, cancel_fn) -> int:
            """Hand the print to the worker and wait here, on OrcaSlicer's job
            thread, showing its stages and passing on a cancel."""
            # The print dialog prints on the selected printer, the Multi-device tab on the one it names.
            printer = self._find(job.dev_id) if job.auto_lanes else self._current()
            if printer is None:
                return FAILED
            progress, canceled, done, result = _Progress(), threading.Event(), threading.Event(), {}

            def work():
                try:
                    result["code"] = self._send_print(printer, job, progress, canceled)
                except Exception:
                    traceback.print_exc()
                    result["code"] = FAILED
                finally:
                    done.set()

            try:
                self._work(printer).submit(work)
            except Exception:  # its thread is gone, and OrcaSlicer refuses a new one here
                traceback.print_exc()
                return FAILED
            shown = None
            while True:
                finished = done.wait(0.2)
                stage = progress.get()
                if stage is not None and stage != shown and update_fn is not None:
                    update_fn(*stage)
                    shown = stage
                if finished:
                    return result.get("code", FAILED)
                if cancel_fn is not None and not canceled.is_set() and cancel_fn():
                    canceled.set()

        def _send_print(self, printer: _Printer, job: PrintJob, progress: _Progress, canceled) -> int:
            progress.set(STAGE_CREATE, 0, "Preparing...")
            try:
                data = printer.client.download(job.stored) if job.stored else plate_gcode(job.filename, job.plate)
            except (OSError, zipfile.BadZipFile, KeyError, MoonrakerError):
                data = None
            if data is None:
                return ERR_FILE_NOT_EXIST
            # surrogateescape gives back the file byte for byte where nothing changed.
            snapshot = printer.manager.read(printer.client)
            if snapshot is not None:
                self._kept_k(printer, snapshot)
            original = data.decode("utf-8", "surrogateescape")
            text = prepare(original, job, snapshot, printer.by_unit, printer.timelapse, printer.wide,
                           printer.resonance_check)
            name = job.stored or upload_name(job.project, job.plate)
            if canceled.is_set():
                return ERR_CANCELED
            if job.start and not job.stored and not job.auto_lanes and not self._print_anyway(printer, snapshot, text):
                return ERR_CANCELED
            # A stored file is written again only when this print changes it, and never under a running print.
            if job.stored and text != original and printer.client.print_state() in ("printing", "paused"):
                return ERR_START_FAILED
            if not job.stored or text != original:
                progress.set(STAGE_UPLOAD, 0, "0%")

                def sent(done, total):
                    if canceled.is_set():
                        return False
                    percent = int(done * 100 / total) if total else 100
                    progress.set(STAGE_UPLOAD, percent, "%d%%" % percent)
                    return True

                folder, _, base = name.rpartition("/")
                try:
                    printer.client.upload(base, text.encode("utf-8", "surrogateescape"), sent, folder=folder)
                except MoonrakerError:
                    return ERR_CANCELED if canceled.is_set() else ERR_UPLOAD_FAILED
            if not job.start:
                self._backups(printer, snapshot, text, False)
                return SUCCESS
            if canceled.is_set():
                return ERR_CANCELED
            if printer.timelapse and not (snapshot is not None and snapshot.u1_print.present):
                try:
                    printer.client.set_timelapse(job.time_lapse)
                except MoonrakerError:
                    pass  # the print goes on, with moonraker-timelapse as it was
            self._backups(printer, snapshot, text, True)
            progress.set(STAGE_SENDING, 0, "Starting print...")
            start = u1_start(name, text, job, snapshot)
            try:
                if start:
                    try:
                        printer.client.gcode(start, timeout=30)
                    except MoonrakerError as error:
                        if "Unknown command" not in str(error):
                            raise
                        start = ""  # a U1 firmware without it starts the plain way
                if not start:
                    printer.client.post("/printer/print/start", {"filename": name}, timeout=30)
            except MoonrakerError:
                return ERR_START_FAILED
            self._work(printer).submit(lambda: self._push(printer))
            return SUCCESS

        # -------------------------------------------------------- the rest

        # OrcaSlicer asks for the camera on its UI thread at every Device tab update: these answer from the last read.
        def get_camera_stream_mode(self):
            printer = self._current()
            with self._lock:
                mode = printer.camera[0] if printer is not None else ""
            modes = orca.printer_agent.CameraStreamMode
            return {"http": modes.HTTP, "http_snapshot": modes.HTTP_SNAPSHOT}.get(mode, modes.None_)

        def get_camera_url(self):
            printer = self._current()
            with self._lock:
                return printer.camera[1] if printer is not None else ""

        def get_printer_web_url(self, dev_id):
            # The Device tab's "Web interface" page (Fluidd or Mainsail): the address the printer is read from.
            printer = self._find(str(dev_id or ""))
            return printer.client.url if printer is not None and printer.dev_id == dev_id else ""

        def filament_slot_extruder_choices(self):
            # OrcaSlicer asks on its UI thread as a filament sync starts, for "Toolhead each lane feeds":
            # answered from the last read, with both toolheads of a lane a filament switch can move.
            printer = self._current()
            snapshot = printer.snapshot if printer is not None else None
            return trays.slot_extruder_choices(snapshot) if snapshot is not None else []

        def get_filament_sync_mode(self):
            # A push with the trays makes OrcaSlicer read them again (DevFilaSystem), no pull needed.
            return orca.printer_agent.FilamentSyncMode.Subscription

        def fetch_filament_info(self, dev_id, sync_mode):
            printer = self._find(str(dev_id or ""))
            if printer is None:
                return False
            self._read_presets()  # filaments made visible since the last read count now
            self._work(printer).submit(lambda: self._push(printer))
            self._fill_filament_ids(printer)
            printer.shelf_due = 0.0
            limits = dict(printer.limits)
            self._offer(lambda: self._offers.check_limits(orca.host.preset_bundle(), limits))
            return True

        @staticmethod
        def _offer(check) -> None:
            """Runs one of the settings offers (offers.Offers). UI thread."""
            try:
                check()
            except Exception:  # starting up, closing, or an OrcaSlicer without notifications
                traceback.print_exc()

        def start_discovery(self, start, sending):
            if start:
                self._on_main(self._claim)
            return True

        def _claim(self) -> None:
            """Announce the printer preset's printer when OrcaSlicer selected
            none. UI thread.

            OrcaSlicer selects the preset's printer as it starts discovery, but
            a printer it met through another agent (Moonraker, Snapmaker) stays
            in that agent's device list, so the selection fails and filament
            sync does nothing. Announcing the printer moves it to this agent's
            list, where OrcaSlicer selects it then or on its next start. One
            the other agent kept without an access code (Moonraker with no API
            key) stays out of this agent's list all the same."""
            ssdp = self._fn("ssdp")
            if ssdp is None or self._current() is not None:
                return
            try:
                if orca.host.selected_printer() is not None:
                    return
                bundle = orca.host.preset_bundle()
                preset = bundle.current_printer_preset()
                host = _first(preset.config_value("print_host")) if preset is not None else ""
                port = _first(preset.config_value("printhost_port")) if host else ""
            except Exception:  # starting up or closing
                return
            if not host:
                return
            model, model_file = printer_model(bundle)
            dev_id = dev_id_from_address(host, port)
            ssdp(announcement(dev_id, str(preset.name or "") or model or dev_id, model_id(model, model_file)))

        def bind_detect(self, dev_ip, sec_link, detect):
            printer = self._current()
            known = printer is not None and dev_ip in (printer.dev_id, "")
            detect.dev_id = printer.dev_id if known else dev_ip
            detect.dev_name = (printer.name or printer.dev_id) if known else dev_ip
            detect.model_id = printer.model_id if known else ""
            detect.version = printer.version if known else ""
            detect.connect_type = "lan"
            detect.bind_state = "free"
            return SUCCESS

        def get_user_selected_machine(self):
            with self._lock:
                return self._selected

        def set_user_selected_machine(self, dev_id):
            with self._lock:
                self._selected = str(dev_id or "")
            return SUCCESS

        def check_cert(self):
            return SUCCESS

        def ping_bind(self, ping_code):
            return SUCCESS

        def bind(self, dev_ip, dev_id, dev_model, sec_link, timezone, improved, update_fn):
            return SUCCESS

        def unbind(self, dev_id):
            return SUCCESS
