"""Checks of a print sent from official OrcaSlicer to an AFC printer, whose
print dialog has none of the AFC build's: spools that may run out (their
runout lanes included), wet spools, spools printed outside their
temperatures, toolheads the file needs that the printer lacks or has another
nozzle on, filaments that wear a toolhead's nozzle, and a plate sliced with
another printer preset than the one set up for the printer. The agent asks
"Print anyway?" when any of them warns (agent.py, settings.py's
print_checks).

Each function takes the file as the printer gets it (agent.prepare()): its
filaments renumbered to AFC's T numbers.
"""

from __future__ import annotations

import math

from . import gcode, runout

ONE_TEMP_MARGIN = 15  # C either side of a spool that names one temperature (AFC's, from Spoolman or a tag)
HARD_NOZZLES = ("hardened_steel", "tungsten_carbide")  # Printer Parts' types a filled filament does not wear
NOZZLE_NAMES = {"hardened_steel": "Hardened Steel", "stainless_steel": "Stainless Steel",
                "tungsten_carbide": "Tungsten Carbide", "brass": "Brass"}


def wet_limit(kind: str) -> int:
    """The unit humidity (percent) above which a filament that takes up water
    prints best dried first; 0 for one that does not. Nylons and the support
    materials go bad soonest."""
    kind = (kind or "").upper()
    if kind.startswith(("PA", "PPA", "PVA", "BVOH", "PPS")):
        return 30
    if kind.startswith(("TPU", "TPE", "PET", "PCTG", "PC")):
        return 45
    return 0


def filled(kind: str) -> bool:
    """A carbon or glass filled filament, which wears a brass or stainless nozzle."""
    kind = (kind or "").upper()
    return "CF" in kind or "GF" in kind


def _tool_name(lane) -> str:
    return lane.maps[0] if lane is not None and lane.maps else "?"


def _filament_tools(text: str) -> dict:
    """File filament -> the T number it prints as."""
    tools = gcode.printed_tools(text)
    return {filament: tools.get(filament, filament) for filament in gcode.filaments_used(text)}


def spools(text: str, snapshot, links=()) -> list:
    """A warning for each spool, with the runout lanes it goes on to (as
    they are, with `links` set on top: runout.auto_links()' pairs), that has
    less filament left than the print takes from it. A spool with filament
    the printer has no weight for is not checked."""
    runouts = {lane.name: lane.runout_lane for lane in snapshot.lanes}
    runouts.update(dict(links))
    needed = {}
    for tool, (grams, _) in gcode.tool_usage(text).items():
        lane = snapshot.lane_for_tool(tool)
        if lane is None or grams <= 0:
            continue
        chain, name = [], lane.name
        while name and name not in chain:
            chain.append(name)
            name = runouts.get(name, "")
        key = tuple(chain)
        needed[key] = needed.get(key, 0.0) + grams
    out = []
    for chain, grams in needed.items():
        lanes = [snapshot.find_lane(name) for name in chain]
        if any(lane is None or (lane.has_filament and lane.weight <= 0) for lane in lanes):
            continue
        left = sum(int(round(lane.weight)) for lane in lanes if lane.has_filament)
        if grams <= left:
            continue
        used = int(math.ceil(grams))
        if len(lanes) > 1:
            out.append("The spools in %s may run out during this print, their runout lanes included: about %d g of "
                       "filament is left and the print uses about %d g." % (
                           ", ".join(_tool_name(lane) for lane in lanes), left, used))
        else:
            out.append("The spool in %s may run out during this print: about %d g of filament is left and the print "
                       "uses about %d g." % (_tool_name(lanes[0]), left, used))
    return out


def wet(text: str, snapshot) -> list:
    """A warning for each spool the print uses that takes up water and sits
    in a unit more humid than it prints well at. Only a unit that reports
    its humidity (one with a dryer) is checked."""
    out, seen = [], set()
    for tool in sorted(set(_filament_tools(text).values())):
        lane = snapshot.lane_for_tool(tool)
        if lane is None or lane.name in seen or not lane.has_filament:
            continue
        seen.add(lane.name)
        unit = snapshot.find_unit(lane.unit)
        humidity = unit.dryer.humidity if unit is not None and unit.dryer is not None else -1
        limit = wet_limit(lane.material)
        if humidity >= 0 and limit and humidity > limit:
            out.append("%s holds %s in a unit at %d%% humidity. Dry it before printing for the best results."
                       % (_tool_name(lane), lane.material, int(round(humidity))))
    return out


def temperatures(text: str, snapshot, preset_range=None) -> list:
    """A warning for each spool the file prints outside the temperature it
    names, 15 C either side. `preset_range(lane)` gives the range the spool's
    preset recommends, (0, 0) for none: AFC often knows one temperature for a
    spool (a Bambu tag's lowest, or Spoolman's), so a file inside that range
    is fine."""
    temps = gcode._ints(gcode.read_config_block(text).get("nozzle_temperature", ""))
    out = []
    for filament, tool in sorted(_filament_tools(text).items()):
        lane = snapshot.lane_for_tool(tool)
        temp = temps[filament] if filament < len(temps) else 0
        if lane is None or not lane.has_filament or lane.nozzle_temp <= 0 or temp <= 0:
            continue
        if abs(temp - lane.nozzle_temp) <= ONE_TEMP_MARGIN:
            continue
        low, high = preset_range(lane) if preset_range is not None else (0, 0)
        if 0 < low <= temp <= high:
            continue
        out.append("The spool in %s prints at %d °C, but the file prints it at %d °C."
                   % (_tool_name(lane), lane.nozzle_temp, temp))
    return out


def toolheads(text: str, parts: list) -> list:
    """Warnings for the toolheads the file prints with: one the printer lacks,
    one with another nozzle size than the file was sliced for, and filled
    filaments on a nozzle they wear. `parts` is each toolhead's nozzle
    (agent.toolhead_parts()), the printer's toolheads; none checks nothing."""
    if not parts:
        return []
    config = gcode.read_config_block(text)
    settings = gcode.FileSettings.from_config(config)
    sizes = gcode._floats(config.get("nozzle_diameter", ""))
    missing, sliced, worn = set(), {}, {}
    for filament in gcode.filaments_used(text):
        if filament < len(settings.sliced_toolheads) and settings.sliced_toolheads[filament] >= 0:
            index = settings.sliced_toolheads[filament]
        else:
            index = filament if settings.nozzles > 1 and not settings.single_extruder_mm else 0
        if index >= len(parts):
            missing.add(index)
            continue
        part = parts[index]
        size = sizes[index] if index < len(sizes) else 0.0
        if part["diameter"] > 0 and size > 0 and abs(part["diameter"] - size) > 0.001:
            sliced[index] = size
        kind = settings.types[filament] if filament < len(settings.types) else ""
        if part["type"] and part["type"] not in HARD_NOZZLES and filled(kind):
            worn.setdefault(index, set()).add(kind)
    out = []
    if missing:
        count = len(parts)
        out.append("The file prints with extruder %d, but the printer has only %d %s." % (
            max(missing) + 1, count, "toolhead" if count == 1 else "toolheads"))
    for index, size in sorted(sliced.items()):
        out.append("Extruder %d has a %g mm nozzle on the printer, but the file was sliced for a %g mm nozzle."
                   % (index + 1, parts[index]["diameter"], size))
    for index, kinds in sorted(worn.items()):
        out.append("%s may wear the nozzle of extruder %d, which Printer Parts says is %s." % (
            ", ".join(sorted(kinds)), index + 1, NOZZLE_NAMES.get(parts[index]["type"], parts[index]["type"])))
    return out


def other_preset(text: str, presets: list) -> list:
    """A warning when the file was sliced with a printer preset other than
    the ones set up for this printer (`presets`: the visible printer presets
    whose print host is it). Printers off the Bambu network report no model
    to compare, so a plate sliced for one printer could run its start G-code
    on another."""
    sliced = gcode.read_config_block(text).get("printer_settings_id", "").strip().strip('"')
    if not sliced or not presets or sliced in presets:
        return []
    return ['This plate was sliced with the printer preset "%s", but the printer is set up in "%s". Its start G-code '
            'and settings may not suit this printer.' % (sliced, presets[0])]


def warnings(text: str, snapshot, parts: list, presets: list, preset_range=None) -> list:
    """Every warning above, for the file as the printer gets it. Runout
    lanes the AMS filament backup would link for the print count."""
    out = other_preset(text, presets)
    if snapshot is not None and snapshot.present:
        links = []
        if snapshot.filament_backup:
            used = [lane.name for lane in map(snapshot.lane_for_tool, gcode.tools_printed(text)) if lane]
            links, _ = runout.auto_links(snapshot, used, snapshot.backup_made)
        out += spools(text, snapshot, links) + wet(text, snapshot) + temperatures(text, snapshot, preset_range)
    return out + toolheads(text, parts)
