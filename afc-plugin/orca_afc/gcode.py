"""AFC's changes to a sliced G-code file, on its way to a printer that runs AFC.

The file OrcaSlicer writes changes filament with `T<n>`, where n is the
project's filament number. After a filament sync that is also AFC's T number,
since the sync puts each lane in the slot of its T number. This module
rewrites the file for what AFC does with it:

- **T numbers.** When the print dialog maps filament n to another lane, every
  `T<n>` becomes that lane's T number, and so do the tool numbers AFC reads in
  the start G-code: the `T` of `M104` / `M109` (not one with an `A` parameter,
  a Snapmaker extruder number) and `TOOL=`, `INITIAL_TOOL=` and `T<n>_TEMP=`
  of `PRINT_START` / `START_PRINT`. A renumbered file says which T number
  prints each filament in a `; AFC filament tools = 4,0` line before its
  settings block, so a file already on the printer can be renumbered again
  for other lanes. A T number two filaments shared stays the first one's.
- **Lane-change purge.** With "single extruder multi-material" off, a change
  between two lanes that feed one toolhead gets `PURGE_LENGTH=<mm>` on its `T`
  line for AFC's poop: the flushing volume from the filament that toolhead
  held, out of the file's flush volume table times its flush multiplier, over
  the filament's cross-section. The first lane a toolhead loads, and a switch
  to a toolhead that already holds its filament, get none, so AFC purges its
  own default length if it loads a lane there. With "Purge in prime tower" on and a
  "Toolhead each lane feeds" list, the AFC build of OrcaSlicer flushes the
  lane changes of the prime tower's tool changes on the tower, from the
  toolheads it sliced each lane on (`filament_toolhead`); such a
  change gets no PURGE_LENGTH when it is still the same lane change after the
  print dialog's mapping. Every other lane change still goes to the poop. A
  filament switch inlet holds one lane at a time, so a lane another one took
  out of its toolhead loads again when it next prints: back in a toolhead
  that last printed it, it gets the file's prime volume as its PURGE_LENGTH,
  on the prime tower as well, so AFC purges its least and not its default
  length. A Snapmaker U1 forms a tip on the filament it unloads instead of
  cutting it, so its lane changes purge a fifth of the flushing volume (the
  table is made for a printer that cuts); the AFC build's prime tower flushes
  a fifth there too.
- **Toolchange retraction.** The AFC build of OrcaSlicer notes before each `T`
  line how far the file retracted the filament it leaves and how far it will
  unretract the one it changes to (`; AFC retraction: RETRACT=<mm>
  UNRETRACT=<mm>`). An AFC that reports `toolchange_retraction` evens out a
  change it makes another way than the file plans it: a lane it loads to the
  nozzle tip where the file unretracts one that waited in its toolhead, or the
  reverse. For such an AFC the `T` line gets both lengths. For any other the
  `T` lines stay as any slicer writes them, and lose the lengths an earlier
  pass put there. The notes stay in the file either way.
- **Spool pressure advance.** A lane whose Spoolman spool has a saved flow K
  (`flow_k`, written by AFC autocal) prints with it: a
  `SET_PRESSURE_ADVANCE ADVANCE=<k>` follows its `T` line, and the file's own
  PA lines while it prints take that K. Filaments with adaptive pressure
  advance keep theirs.
- **Snapmaker U1 top cover.** With "Support air filtration" on in the printer
  settings and the U1 reporting its top cover on (`purifier.power_detected`),
  a U1 file sets the top cover's filter and exhaust fan right after
  `PRINT_START`, the way Snapmaker's OrcaSlicer does from its U1 start G-code:
  strong cooling when a filament the plate prints softens at 50 °C or below,
  light cooling at 70 °C or below, else keep warm. Keep warm aims for 45 °C, or
  with "Support controlling chamber temperature" on, for the highest chamber
  temperature those filaments ask for. A plate with ABS, ASA or a nylon (PA,
  PPA) always runs the filter: keep warm runs it anyway, and with a cooling
  mode (PLA or PETG on the same plate) its fan (`circulation_fan`) is turned on
  beside it, while the purifier keeps running the exhaust. A plate of only PLA
  and PETG runs no filter. A file that already sets the mode is left as it is.
- **No M141 or M191 on a U1.** The U1 answers both with "Unknown command", so a
  U1 file loses the chamber lines OrcaSlicer writes from the filaments'
  chamber temperature, with the cavity fan blip around M191. The U1 holds its
  chamber with the top cover's mode above and waits for it with its own
  `WAIT_CHAMBER_TEMP`, which Snapmaker's U1 start G-code runs once the bed is hot.
- **Lanes that move between toolheads.** With "Move lanes between tools by
  layer", the AFC build of OrcaSlicer writes `; AFC_SWITCH_MOVE T<n>
  TOOLHEAD=<toolhead>` before the T line of a filament that prints on another
  toolhead than where it last printed. The line stays, with the T number its T
  line prints, and from there on the purges of a lane behind a filament switch
  that feeds that toolhead are worked out for it there: back in a toolhead
  that last printed it, it gets the prime volume, as a lane its inlet took out
  does.

Only Klipper files are changed. Apart from that rewrite, the agent adds
moonraker-timelapse's frames to a file when the print dialog's Timelapse switch
is on (add_timelapse_frames()), names the file's toolheads on its PRINT_START
when its Resonance Check switch is on (set_resonance_check()), and on a printer with a filament switch the
lines that put each lane behind it on the toolhead its filament was sliced for
and move it where the file moves it (add_switch_lines()). Nothing here talks to
the network or to OrcaSlicer, so all of it is unit-tested.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .protocol import Snapshot, extruder_index_from_name, is_safe_lane_name, switch_assign_gcode

CONFIG_START = "; CONFIG_BLOCK_START"
CONFIG_END = "; CONFIG_BLOCK_END"
TOWER_CHANGE_START = "; CP TOOLCHANGE START"
TOWER_CHANGE_END = "; CP TOOLCHANGE END"

_T_LINE = re.compile(r"^([ \t]*)T(\d{1,3})(?=[ \t;\r\n]|$)(.*)$", re.S)
_PURGE = re.compile(r"[ \t]*PURGE_LENGTH=[^ \t;\r\n]*", re.I)
# The line the AFC build of OrcaSlicer writes before a T line: how far the file retracted the filament it
# leaves and how far it will unretract the one it changes to.
_RETRACTION_NOTE = re.compile(r"^; AFC retraction: RETRACT=(\d+(?:\.\d+)?) UNRETRACT=(\d+(?:\.\d+)?)[ \t]*\r?\n?$")
_RETRACTS = re.compile(r"[ \t]+(?:UN)?RETRACT=[^ \t;\r\n]*", re.I)
_TEMP_LINE = re.compile(r"^[ \t]*M10[49](?=[ \t;\r\n]|$)", re.I)
_TEMP_TOOL = re.compile(r"(?<=[ \t])T(\d+)", re.I)
_A_PARAM = re.compile(r"[ \t]A\d", re.I)
# Snapmaker's stock U1 tool change G-code: INDEX is a T number, and the printer runs
# T<INDEX> when the toolhead its extruder_map_table gives for it is not the active one.
_PREEXTRUDE_LINE = re.compile(r"^[ \t]*SM_PRINT_PREEXTRUDE_FILAMENT(?=[ \t;\r\n]|$)", re.I)
_PREEXTRUDE_INDEX = re.compile(r"(?<=[ \t])INDEX=(\d+)", re.I)
_START_LINE = re.compile(r"^[ \t]*(PRINT_START|START_PRINT)(?=[ \t;\r\n]|$)", re.I)
_START_LINES = re.compile(r"^[ \t]*(PRINT_START|START_PRINT)(?=[ \t;\r\n]|$)", re.I | re.M)
_START_TOOL = re.compile(r"(?<=[ \t])(TOOL|INITIAL_TOOL)=(\d+)", re.I)
_START_TEMP = re.compile(r"(?<=[ \t])T(\d+)_TEMP=", re.I)
RESONANCE_CHECK = "RESONANCE_CHECK"
_RESONANCE_PARAM = re.compile(r"[ \t]+RESONANCE_CHECK=[^ \t;\r\n]*", re.I)
_PA_LINE = re.compile(r"^[ \t]*SET_PRESSURE_ADVANCE(?=[ \t;\r\n]|$)", re.I)
_PA_VALUE = re.compile(r"(?<=[ \t])ADVANCE=[^ \t;\r\n]*", re.I)
PA_NOTE = "; AFC spool flow K"
TOOLS_NOTE = "; AFC filament tools = "
_TOOLS_LINE = re.compile(r"^; AFC filament tools = ([0-9, ]*)\r?$", re.M)
TIMELAPSE_FRAME = "TIMELAPSE_TAKE_FRAME"
_TAKES_FRAMES = re.compile(r"^[ \t]*TIMELAPSE_TAKE_FRAME(?=[ \t;\r\n]|$)", re.I | re.M)
_LAYER_CHANGE = re.compile(r"^;LAYER_CHANGE(\r?\n)", re.M)
_PURIFIER_LINE = re.compile(r"^[ \t]*SET_PURIFIER_MODE(?=[ \t;\r\n]|$)", re.I | re.M)
_FILAMENT_USED = re.compile(r"^; filament used \[mm\] = (.*)$", re.M)
_FILAMENT_GRAMS = re.compile(r"^; filament used \[g\] = (.*)$", re.M)
_ANY_T_LINE = re.compile(r"^[ \t]*T(\d{1,3})(?=[ \t;\r\n]|$)", re.M)
# A line add_switch_lines() wrote, as protocol.switch_assign_gcode() words it for a T number.
_SWITCH_LINE = re.compile(r"^AFC_BRIDGEBOX_SWITCH_ASSIGN TOOL=T\d+ EXTRUDER=[A-Za-z0-9_\-]+ UNLOAD=1[ \t]*(\r?\n|\Z)", re.M)
# The line the AFC build of OrcaSlicer writes before the T line of a filament that prints on another toolhead than
# where it last printed: that T number and the toolhead, numbered as filament_toolhead numbers them.
SWITCH_MOVE_NOTE = "; AFC_SWITCH_MOVE "
_SWITCH_MOVE = re.compile(r"^; AFC_SWITCH_MOVE T(\d{1,3}) TOOLHEAD=(\d{1,3})[ \t]*(\r?\n)", re.M)
_CHAMBER_LINE = re.compile(r"^[ \t]*M1([49])1(?=[ \t;\r\n]|$)", re.I)
# The cavity fan OrcaSlicer runs around M191 when the printer has an auxiliary fan.
_AUX_FAN_ON = re.compile(r"^[ \t]*M106 P2 S255[ \t]*\r?\n$")
_AUX_FAN_OFF = re.compile(r"^[ \t]*M106 P2 S0[ \t]*\r?\n?$")
TOP_COVER_NOTE = "; U1 top cover"
KEEP_WARM_TEMP = 45
# Fumes the top cover's filter should take: ABS, ASA and nylons, their blends and fills.
_FILTER_TYPES = re.compile(r"^(ABS|ASA|PC-ABS|PA|PPA)", re.I)
# The purifier's inner fan in the U1's config; cooling modes leave it off.
FILTER_FAN_LINE = "SET_FAN_SPEED FAN=circulation_fan SPEED=0.6"
# The modes of Snapmaker's U1 start G-code, by the name its comments give them.
TOP_COVER_MODES = {
    "keep warm": "SET_PURIFIER_MODE MODE=3 DESIRE_TEMP={temp} FAN_SPEED=0.6 DELAY_OFF=600",
    "light cooling": "SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=45 ALARM_TEMP=51 FAN_SPEED=0.6 DELAY_OFF=0",
    "strong cooling": "SET_PURIFIER_MODE MODE=1 DESIRE_TEMP=42 ALARM_TEMP=48 FAN_SPEED=0.6 DELAY_OFF=0",
}


# ------------------------------------------------------------------ the file's settings


def read_config_block(text: str) -> dict:
    """The `; key = value` lines of the file's CONFIG_BLOCK, as strings."""
    end = text.rfind(CONFIG_END)
    start = text.rfind(CONFIG_START, 0, end if end >= 0 else len(text))
    if start < 0:
        return {}
    block = text[start + len(CONFIG_START):end if end > start else len(text)]
    out = {}
    for line in block.splitlines():
        if not line.startswith("; ") or " = " not in line:
            continue
        key, _, value = line[2:].partition(" = ")
        out[key.strip()] = value.strip()
    return out


def _floats(value: str) -> list:
    out = []
    for item in (value or "").split(","):
        try:
            out.append(float(item))
        except ValueError:
            out.append(0.0)
    return out if value else []


def _bools(value: str) -> list:
    return [item.strip() in ("1", "true") for item in value.split(",")] if value else []


def _ints(value: str) -> list:
    out = []
    for item in (value or "").split(","):
        try:
            out.append(int(item))
        except ValueError:
            out.append(-1)
    return out if value else []


# A Snapmaker U1 forms a tip instead of cutting, so a lane change flushes this share of the table's volume.
TIP_FORMING_FLUSH_FACTOR = 0.2


def _on(config: dict, key: str) -> bool:
    return config.get(key, "0") in ("1", "true")


@dataclass
class FileSettings:
    """What the transform needs from the file's own settings."""
    klipper: bool = False
    single_extruder_mm: bool = False   # "single extruder multi-material": the tower flushes
    diameters: list = field(default_factory=list)  # filament diameter per filament, mm
    flush: list = field(default_factory=list)      # flush_volumes_matrix, mm³
    multipliers: list = field(default_factory=list)  # flush_multiplier per nozzle
    filaments: int = 0
    nozzles: int = 1
    adaptive_pa: list = field(default_factory=list)  # adaptive pressure advance per filament
    tower_flushes: bool = False  # the prime tower flushes the lane changes it plans ("Purge in prime tower")
    sliced_toolheads: list = field(default_factory=list)  # filament_toolhead as sliced, -1 = not known
    u1: bool = False  # a Snapmaker U1
    top_cover: bool = False  # a Snapmaker U1 with "Support air filtration" on
    softening: list = field(default_factory=list)  # temperature_vitrification per filament, °C
    types: list = field(default_factory=list)  # filament_type per filament
    colors: list = field(default_factory=list)  # filament_colour per filament, "#RRGGBB"
    chamber_control: bool = False  # "Support controlling chamber temperature"
    chamber_on: list = field(default_factory=list)  # activate_chamber_temp_control per filament
    chamber_temps: list = field(default_factory=list)  # chamber_temperature per filament, °C
    afc: bool | None = None  # the printer's AFC box (afc_enabled); None when the file does not say
    prime_volume: float = 0.0  # prime_volume, mm³: what a toolhead primes that holds its filament's color

    @classmethod
    def from_config(cls, config: dict) -> "FileSettings":
        diameters = _floats(config.get("filament_diameter", ""))
        colors = [c for c in config.get("filament_colour", "").split(";") if c] if config.get("filament_colour") else []
        single_extruder_mm = _on(config, "single_extruder_multi_material")
        u1 = config.get("printer_model", "").startswith("Snapmaker U1")
        return cls(
            klipper=config.get("gcode_flavor", "") == "klipper",
            single_extruder_mm=single_extruder_mm,
            diameters=diameters,
            flush=_floats(config.get("flush_volumes_matrix", "")),
            multipliers=_floats(config.get("flush_multiplier", "")),
            filaments=max(len(diameters), len(colors)),
            nozzles=max(1, len(_floats(config.get("nozzle_diameter", "")))),
            adaptive_pa=_bools(config.get("adaptive_pressure_advance", "")),
            # As Print::_make_wipe_tower plans it: a Type 2 tower, SEMM off, a "Toolhead each lane feeds" list.
            tower_flushes=(_on(config, "enable_prime_tower") and _on(config, "purge_in_prime_tower")
                           and bool(config.get("lane_feeds", "").strip().strip('"')) and not single_extruder_mm
                           and config.get("wipe_tower_type", "type2") != "type1"),
            sliced_toolheads=_ints(config.get("filament_toolhead", "")),
            u1=u1,
            top_cover=u1 and _on(config, "support_air_filtration"),
            softening=_floats(config.get("temperature_vitrification", "")),
            types=[t.strip().strip('"') for t in config.get("filament_type", "").split(";")],
            colors=[c.strip().strip('"') for c in config.get("filament_colour", "").split(";")],
            chamber_control=_on(config, "support_chamber_temp_control"),
            chamber_on=_bools(config.get("activate_chamber_temp_control", "")),
            chamber_temps=_ints(config.get("chamber_temperature", "")),
            afc=_on(config, "afc_enabled") if "afc_enabled" in config else None,
            prime_volume=max((_floats(config.get("prime_volume", "")) or [0.0])[0], 0.0),
        )

    @property
    def purges(self) -> bool:
        """Lane changes are AFC's to purge: Klipper, with the tower not flushing."""
        return self.klipper and not self.single_extruder_mm

    def flush_volume(self, toolhead: int, before: int, after: int) -> float:
        """mm³ to flush going from filament `before` to `after` on a toolhead,
        times that toolhead's flush multiplier, and a fifth of that on a U1,
        which forms tips. The table holds one n×n block per nozzle; a toolhead
        past the last block uses the last one."""
        n = self.filaments
        if n <= 0 or before >= n or after >= n or not self.flush:
            return 0.0
        blocks = len(self.flush) // (n * n)
        if blocks <= 0:
            return 0.0
        block = min(max(toolhead, 0), blocks - 1)
        head = min(max(toolhead, 0), self.nozzles - 1)
        multiplier = self.multipliers[head] if head < len(self.multipliers) else (
            self.multipliers[0] if self.multipliers else 1.0)
        volume = self.flush[block * n * n + before * n + after] * multiplier
        if self.u1:
            volume *= TIP_FORMING_FLUSH_FACTOR
        return volume if math.isfinite(volume) and volume > 0 else 0.0

    def sliced_toolhead(self, filament: int) -> int:
        return self.sliced_toolheads[filament] if 0 <= filament < len(self.sliced_toolheads) else -1

    def area(self, filament: int) -> float:
        d = self.diameters[filament] if filament < len(self.diameters) else (self.diameters[-1] if self.diameters else 1.75)
        return math.pi / 4 * d * d

    def adaptive(self, filament: int) -> bool:
        return filament < len(self.adaptive_pa) and self.adaptive_pa[filament]


def filaments_used(text: str) -> list:
    """The filaments a file prints: those with a length in its `filament used
    [mm]` line, else those it changes to."""
    match = _FILAMENT_USED.search(text)
    if match:
        return [i for i, mm in enumerate(_floats(match.group(1))) if mm > 0]
    return sorted({int(m.group(1)) for m in _ANY_T_LINE.finditer(text)})


def printed_tools(text: str) -> dict:
    """Filament -> the T number a file prints it as, from the line a
    renumbering left in it. Empty for a file that prints each filament as its
    own number."""
    match = _TOOLS_LINE.search(text)
    tools = [item.strip() for item in match.group(1).split(",")] if match else []
    return {filament: int(tool) for filament, tool in enumerate(tools) if tool.isdigit()}


def tool_filaments(text: str) -> dict:
    """T number -> the filaments a file prints with it: its filaments at their
    (renumbered) tools, else the tools it changes to with the filaments a
    renumbering put there."""
    tools = printed_tools(text)
    out = {}
    if _FILAMENT_USED.search(text):
        for filament in filaments_used(text):
            out.setdefault(tools.get(filament, filament), []).append(filament)
    else:
        for tool in filaments_used(text):
            out[tool] = [filament for filament, number in tools.items() if number == tool] or [tool]
    return out


def tools_printed(text: str) -> list:
    """The T numbers a file prints with: its filaments' (renumbered) tools,
    else the tools it changes to."""
    return sorted(tool_filaments(text))


def tool_usage(text: str) -> dict:
    """T number -> [grams, mm] a file prints with it, from its `filament used`
    lines, its filaments counted at their (renumbered) tools."""
    mm_match, g_match = _FILAMENT_USED.search(text), _FILAMENT_GRAMS.search(text)
    lengths = _floats(mm_match.group(1)) if mm_match else []
    grams = _floats(g_match.group(1)) if g_match else []
    tools = printed_tools(text)
    usage = {}
    for filament in range(max(len(lengths), len(grams))):
        g = grams[filament] if filament < len(grams) else 0.0
        mm = lengths[filament] if filament < len(lengths) else 0.0
        if g > 0 or mm > 0:
            total = usage.setdefault(tools.get(filament, filament), [0.0, 0.0])
            total[0] += g
            total[1] += mm
    return usage


def top_cover_mode(settings: FileSettings, used: list) -> str:
    """The U1 top cover mode for a plate printing the filaments `used`, as
    Snapmaker's OrcaSlicer picks it from their softening temperature."""
    softest = min((settings.softening[f] for f in used
                   if f < len(settings.softening) and settings.softening[f] > 0), default=None)
    if softest is not None and softest <= 50:
        return "strong cooling"
    if softest is not None and softest <= 70:
        return "light cooling"
    return "keep warm"


def filter_filament(settings: FileSettings, used: list) -> str:
    """The type of the first filament `used` whose fumes want the filter, or ""."""
    return next((settings.types[f] for f in used
                 if f < len(settings.types) and _FILTER_TYPES.match(settings.types[f])), "")


def top_cover_gcode(settings: FileSettings, used: list) -> list:
    """The U1 top cover lines for a plate printing the filaments `used`."""
    mode = top_cover_mode(settings, used)
    target = 0
    if settings.chamber_control:
        target = max((settings.chamber_temps[f] for f in used
                      if f < len(settings.chamber_on) and settings.chamber_on[f]
                      and f < len(settings.chamber_temps)), default=0)
    line = TOP_COVER_MODES[mode].format(temp=target if target > 0 else KEEP_WARM_TEMP)
    lines = ["%s %s: %s" % (line, TOP_COVER_NOTE, mode)]
    fumes = filter_filament(settings, used)
    if fumes and mode != "keep warm":
        lines.append("%s %s: filter for %s" % (FILTER_FAN_LINE, TOP_COVER_NOTE, fumes))
    return lines


# ------------------------------------------------------------------ what to print


@dataclass
class Plan:
    """Per file filament (its T number in the file): the T number to print,
    the toolhead it feeds and the spool's flow K. A filament missing from
    `tools` keeps its number; one missing from `toolheads` gets no purge.
    `inlets` names the filament switch inlet of a filament whose lane is
    behind one (Snapshot.switch_inlet()), and `switch_toolheads` the
    toolheads that switch can move its lane to (switch_outlets())."""
    tools: dict = field(default_factory=dict)
    toolheads: dict = field(default_factory=dict)
    inlets: dict = field(default_factory=dict)
    switch_toolheads: dict = field(default_factory=dict)
    flow_k: dict = field(default_factory=dict)
    top_cover: bool = False  # the printer reports a U1 top cover on
    retraction: bool = False  # AFC evens out the file's toolchange retraction (Snapshot.toolchange_retraction)


def plan_for(snapshot: Snapshot | None, filaments: int, mapping: dict | None = None,
             settings: FileSettings | None = None) -> Plan:
    """The plan for a file with `filaments` filaments printed on the AFC in
    `snapshot`. `mapping` is the print dialog's filament -> AFC T number;
    without it each filament prints as its own T number. Without AFC data, a
    file sliced for one nozzle still knows every lane feeds toolhead 0."""
    plan = Plan(top_cover=snapshot is not None and snapshot.top_cover,
                retraction=snapshot is not None and snapshot.present and snapshot.toolchange_retraction)
    for filament in range(filaments):
        tool = mapping.get(filament, filament) if mapping else filament
        if tool != filament:
            plan.tools[filament] = tool
        lane = snapshot.lane_for_tool(tool) if snapshot is not None and snapshot.present else None
        if lane is not None and lane.extruder_index >= 0:
            plan.toolheads[filament] = lane.extruder_index
        elif (snapshot is None or not snapshot.present) and settings is not None and settings.nozzles == 1:
            plan.toolheads[filament] = 0
        if lane is not None and lane.flow_k >= 0:
            plan.flow_k[filament] = lane.flow_k
    return plan


# ------------------------------------------------------------------ the rewrite


@dataclass
class Result:
    text: str = ""
    tool_changes: int = 0
    purges: int = 0
    pressure_advance: int = 0
    top_cover: str = ""  # the U1 top cover mode this rewrite set
    chamber_lines: int = 0  # M141 and M191 lines dropped from a U1 file
    retractions: int = 0  # T lines that got the file's retraction for AFC

    def summary(self) -> str:
        text = "%d tool changes, %d lane-change purges, %d spool PA settings" % (
            self.tool_changes, self.purges, self.pressure_advance)
        if self.retractions:
            text += ", %d changes with the file's retraction" % self.retractions
        if self.top_cover:
            text += ", U1 top cover: " + self.top_cover
        if self.chamber_lines:
            text += ", %d M141/M191 dropped (the U1 has neither)" % self.chamber_lines
        return text


def _format(value: float, digits: int) -> str:
    text = ("%." + str(digits) + "f") % value
    return text.rstrip("0").rstrip(".") if "." in text else text


def _renumber_start_line(line: str, tools: dict) -> str:
    line = _START_TOOL.sub(lambda m: "%s=%d" % (m.group(1), tools.get(int(m.group(2)), int(m.group(2)))), line)
    return _START_TEMP.sub(lambda m: "T%d_TEMP=" % tools.get(int(m.group(1)), int(m.group(1))), line)


def _renumber_temp_line(line: str, tools: dict) -> str:
    body = line.split(";", 1)[0]
    if _A_PARAM.search(body):
        return line  # a Snapmaker extruder number, not an AFC tool
    head, sep, comment = line.partition(";")
    return _TEMP_TOOL.sub(lambda m: "T%d" % tools.get(int(m.group(1)), int(m.group(1))), head) + sep + comment


def transform(text: str, plan: Plan, settings: FileSettings | None = None) -> Result:
    """The file with the plan applied. Files that are not Klipper's come back
    unchanged."""
    settings = settings or FileSettings.from_config(read_config_block(text))
    result = Result(text=text)
    if not settings.klipper:
        return result

    cover = []
    if settings.top_cover and not plan.top_cover:
        result.top_cover = "none, the printer does not report it on"
    elif settings.top_cover and not _PURIFIER_LINE.search(text):
        used = filaments_used(text)
        cover = top_cover_gcode(settings, used)
        result.top_cover = top_cover_mode(settings, used) + (" with the filter on" if len(cover) > 1 else "")

    # The file's T numbers may be an earlier renumbering's: each names a filament.
    # One that also named a filament the file does not print stays the printed one's.
    used = set(filaments_used(text)) if _FILAMENT_USED.search(text) else set()
    filament_of = {}
    for filament, tool in sorted(printed_tools(text).items(), key=lambda item: item[0] not in used):
        filament_of.setdefault(tool, filament)
    numbers = set(filament_of) | set(range(settings.filaments)) | set(plan.tools)
    renumber = {}         # the file's T number -> the one to print
    for number in numbers:
        filament = filament_of.get(number, number)
        if plan.tools.get(filament, filament) != number:
            renumber[number] = plan.tools.get(filament, filament)
    tools = [plan.tools.get(f, f) for f in range(settings.filaments)]
    record = TOOLS_NOTE + ",".join(str(t) for t in tools) if any(t != f for f, t in enumerate(tools)) else ""

    lines = text.splitlines(keepends=True)
    toolheads = dict(plan.toolheads)  # as the file's switch moves change them
    moved = {}            # filament -> the toolhead the file's last switch move slices it for
    loaded = {}           # toolhead -> filament it holds, or held last
    through = {}          # filament switch inlet -> the filament loaded through it
    taken_out = set()     # filaments their inlet took out of their toolhead for another one
    sliced = {}           # the same, by the toolheads the file was sliced with
    active = -1           # filament printing now
    in_config = False
    in_tower_change = False
    fan_off_next = False  # the cavity fan line after a dropped M191 goes too
    noted = None          # the retraction note of the line before, for the T line it is written for
    out = []
    for line in lines:
        first = line.lstrip(" \t")[:1]
        note, noted = noted, None
        if fan_off_next:
            fan_off_next = False
            if _AUX_FAN_OFF.match(line):
                continue
        if first == ";":
            if line.startswith(TOOLS_NOTE):
                continue  # an earlier renumbering's; this one writes its own
            if line.startswith(CONFIG_START):
                in_config = True
                if record:
                    out.append(record + ("\r\n" if line.endswith("\r\n") else "\n"))
                    record = ""
            elif line.startswith(CONFIG_END):
                in_config = False
            elif line.startswith(TOWER_CHANGE_START):
                in_tower_change = True
            elif line.startswith(TOWER_CHANGE_END):
                in_tower_change = False
            elif not in_config:
                move = _SWITCH_MOVE.match(line) if line.startswith(SWITCH_MOVE_NOTE) else None
                if move:
                    # The lane of the T line below leaves its toolhead; the note above is that T line's.
                    noted = note
                    number, head = int(move.group(1)), int(move.group(2))
                    filament = filament_of.get(number, number)
                    moved[filament] = head
                    if head in plan.switch_toolheads.get(filament, ()):
                        toolheads[filament] = head
                        taken_out.add(filament)
                    line = line[:move.start(1)] + str(renumber.get(number, number)) + line[move.end(1):]
                else:
                    match = _RETRACTION_NOTE.match(line)
                    noted = match.groups() if match else None
            out.append(line)
            continue
        if in_config or not first:
            out.append(line)
            continue
        if first == "A" and _SWITCH_LINE.match(line):
            noted = note  # add_switch_lines() wrote it after a switch move, before the T line the note is for
            out.append(line)
            continue

        if first in "Tt":
            match = _T_LINE.match(line)
            if match:
                indent, number, rest = match.group(1), int(match.group(2)), match.group(3)
                filament = filament_of.get(number, number)
                result.tool_changes += 1
                active = filament
                purge = 0.0
                sliced_before = -1
                sliced_head = moved.get(filament, settings.sliced_toolhead(filament))
                if settings.tower_flushes and sliced_head >= 0:
                    sliced_before = sliced.get(sliced_head, -1)
                    sliced[sliced_head] = filament
                if settings.purges and filament in toolheads:
                    head = toolheads[filament]
                    before = loaded.get(head, -1)
                    loaded[head] = filament
                    # An inlet holds one lane: the one it held leaves its toolhead, and so its inlet.
                    inlet = plan.inlets.get(filament)
                    held = through.get(inlet, filament)
                    if held != filament and toolheads.get(held) != head:
                        taken_out.add(held)
                    if before != filament and through.get(plan.inlets.get(before)) == before:
                        del through[plan.inlets[before]]
                    if inlet is not None:
                        through[inlet] = filament
                    back = filament in taken_out
                    taken_out.discard(filament)
                    # The tower flushed this lane change as sliced, and the mapping kept it.
                    flushed = in_tower_change and before == sliced_before
                    area = settings.area(filament)
                    if before >= 0 and before != filament and not flushed:
                        volume = settings.flush_volume(head, before, filament)
                        purge = volume / area if area > 0 else 0.0
                    elif back and before == filament:
                        purge = settings.prime_volume / area if area > 0 else 0.0
                    # What the file had there is replaced, so the line carries only this purge.
                    rest = _PURGE.sub("", rest)
                newline = "\n" if line.endswith("\n") else ""
                rest = rest[:-1] if newline and rest.endswith("\n") else rest
                purge_text = ""
                if purge >= 0.05:
                    purge_text = " PURGE_LENGTH=" + _format(purge, 1)
                    result.purges += 1
                retract_text = ""
                if note:
                    # What an earlier pass put on the line goes; an AFC that evens it out gets the note's.
                    params, sep, comment = rest.partition(";")
                    rest = _RETRACTS.sub("", params) + sep + comment
                    if plan.retraction:
                        retract_text = " RETRACT=%s UNRETRACT=%s" % note
                        result.retractions += 1
                line = "%sT%d%s%s%s%s" % (indent, renumber.get(number, number), purge_text, retract_text, rest, newline)
                out.append(line)
                if filament in plan.flow_k and not settings.adaptive(filament):
                    out.append("SET_PRESSURE_ADVANCE ADVANCE=%s %s\n" % (_format(plan.flow_k[filament], 4), PA_NOTE))
                    result.pressure_advance += 1
                continue

        if settings.u1 and first in "Mm":
            match = _CHAMBER_LINE.match(line)
            if match:
                result.chamber_lines += 1
                if match.group(1) == "9":
                    if out and _AUX_FAN_ON.match(out[-1]):
                        out.pop()
                    fan_off_next = True
                continue
        if renumber and (first in "Mm") and _TEMP_LINE.match(line):
            out.append(_renumber_temp_line(line, renumber))
            continue
        if renumber and first in "Ss" and _PREEXTRUDE_LINE.match(line):
            head, sep, comment = line.partition(";")
            out.append(_PREEXTRUDE_INDEX.sub(lambda m: "INDEX=%d" % renumber.get(int(m.group(1)), int(m.group(1))), head) + sep + comment)
            continue
        if first in "PpSs" and _START_LINE.match(line):
            out.append(_renumber_start_line(line, renumber) if renumber else line)
            if cover:
                newline = "\r\n" if line.endswith("\r\n") else "\n"
                out.append(("" if line.endswith("\n") else newline) + newline.join(cover) + newline)
                cover = []
            continue
        if first in "Ss" and PA_NOTE in line and _PA_LINE.match(line):
            continue  # one this step wrote on an earlier pass; the T line above gets a new one
        if first in "Ss" and active in plan.flow_k and not settings.adaptive(active) and _PA_LINE.match(line):
            body = line.split(";", 1)[0]
            if "EXTRUDER=" not in body.upper():
                line = _PA_VALUE.sub("ADVANCE=" + _format(plan.flow_k[active], 4), line, count=1)
        out.append(line)

    result.text = "".join(out)
    if cover:  # no PRINT_START: before the file's first command
        result.text = insert_after_header(result.text, ("\r\n" if "\r\n" in text else "\n").join(cover))
    return result


def add_timelapse_frames(text: str) -> str:
    """moonraker-timelapse's TIMELAPSE_TAKE_FRAME before each `;LAYER_CHANGE`,
    for a file that takes no frames itself (the printer preset's Time lapse
    G-code). A file that does is left as it is."""
    if _TAKES_FRAMES.search(text):
        return text
    return _LAYER_CHANGE.sub(lambda m: TIMELAPSE_FRAME + m.group(1) + m.group(0), text)


def set_resonance_check(text: str, toolheads) -> str:
    """The file with RESONANCE_CHECK=<toolheads> on its PRINT_START line, e.g.
    RESONANCE_CHECK=0,4, for the printer's PRINT_START to measure the
    resonances of those toolheads before the print, or without the one an
    earlier print left when there are none. A file with no PRINT_START comes
    back as it was."""
    start = _START_LINES.search(text)
    if start is None:
        return text
    end = text.find("\n", start.end())
    end = len(text) if end < 0 else end
    params, sep, comment = text[start.end():end].partition(";")
    params = _RESONANCE_PARAM.sub("", params)
    if toolheads:
        params = " %s=%s" % (RESONANCE_CHECK, ",".join(str(head) for head in sorted(toolheads))) + params
    return text[:start.end()] + params + sep + comment + text[end:]


def switch_outlets(snapshot: Snapshot, tool: int) -> dict:
    """Toolhead -> the AFC extruder that feeds it from an outlet of the
    filament switch the lane of T<tool> goes through (Switch.extruder_for()).
    Empty for a lane on no switch; leaves out an outlet not in use and a name
    AFC would not take."""
    lane = snapshot.lane_for_tool(tool)
    switch = snapshot.switch_of(lane.name) if lane is not None else None
    heads = {extruder_index_from_name(outlet.extruder) for outlet in switch.outlets} if switch is not None else ()
    out = {head: switch.extruder_for(head) for head in heads if head >= 0}
    return {head: extruder for head, extruder in out.items() if is_safe_lane_name(extruder)}


def switch_extruders(tools: dict, snapshot: Snapshot, settings: FileSettings) -> dict:
    """T number -> the AFC extruder its lane behind a filament switch goes to
    for a file, in the order of the T numbers: the toolhead its filaments were
    sliced for (filament_toolhead). `tools` is the file's T number -> the
    filaments it prints with it. Leaves out a T number sliced for no toolhead
    the file names, one whose filaments were sliced for different toolheads
    and a toolhead the switch does not feed."""
    out = {}
    for tool, filaments in sorted(tools.items()):
        heads = {settings.sliced_toolhead(filament) for filament in filaments}
        extruder = switch_outlets(snapshot, tool).get(heads.pop(), "") if len(heads) == 1 else ""
        if extruder:
            out[tool] = extruder
    return out


def plan_switches(plan: Plan, text: str, snapshot: Snapshot, settings: FileSettings) -> None:
    """Put each filament a file prints whose lane is behind a filament switch
    on the toolhead the file's switch lines send that lane to
    (switch_extruders()), so its purges are worked out for that toolhead,
    name its inlet, which it shares with the other lanes plumbed into it, and
    the toolheads the file's switch moves can put it on."""
    tools = {}
    for filament in sorted(filament for filaments in tool_filaments(text).values() for filament in filaments):
        tools.setdefault(plan.tools.get(filament, filament), []).append(filament)
    for tool, extruder in switch_extruders(tools, snapshot, settings).items():
        for filament in tools[tool]:
            plan.toolheads[filament] = extruder_index_from_name(extruder)
    for tool, filaments in tools.items():
        lane = snapshot.lane_for_tool(tool)
        inlet = snapshot.switch_inlet(lane.unit) if lane is not None else None
        heads = set(switch_outlets(snapshot, tool))
        for filament in filaments:
            if inlet:
                plan.inlets[filament] = inlet
            if heads:
                plan.switch_toolheads[filament] = heads


def switch_lines(text: str, snapshot: Snapshot, settings: FileSettings) -> list:
    """An AFC_BRIDGEBOX_SWITCH_ASSIGN line for each T number a file prints
    whose lane is behind a filament switch, in the order of the T numbers: it
    puts the lane on the toolhead its filament was sliced for
    (switch_extruders()), unloading it first where it is loaded on the other."""
    return [switch_assign_gcode(extruder, tool=tool)
            for tool, extruder in switch_extruders(tool_filaments(text), snapshot, settings).items()]


def add_switch_lines(text: str, snapshot: Snapshot, settings: FileSettings) -> str:
    """The file with its switch_lines() right after its PRINT_START, where the
    printer is homed, leveled and heated for the unloads they may run (before
    its first command when it has none), and after each
    `; AFC_SWITCH_MOVE T<n> TOOLHEAD=<toolhead>` the line that puts the lane
    of T<n> on that toolhead, unloading it first, for the T line below to load
    it there. These take the place of those an earlier print left. A file that
    prints no lane behind a filament switch comes back as it was."""
    def move(match):
        tool = int(match.group(1))
        extruder = switch_outlets(snapshot, tool).get(int(match.group(2)), "")
        return match.group(0) + switch_assign_gcode(extruder, tool=tool) + match.group(3) if extruder else match.group(0)

    text = _SWITCH_MOVE.sub(move, _SWITCH_LINE.sub("", text))
    lines = switch_lines(text, snapshot, settings)
    if not lines:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    start = _START_LINES.search(text)
    if start is None:
        return insert_after_header(text, newline.join(lines))
    end = text.find("\n", start.end())
    end = len(text) if end < 0 else end + 1
    head = text[:end] if text[:end].endswith("\n") else text[:end] + newline
    return head + newline.join(lines) + newline + text[end:]


def insert_after_header(text: str, line: str) -> str:
    """`line` after the comments and blank lines a file opens with (its header
    block and thumbnails), before its first command."""
    pos = 0
    while pos < len(text):
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end + 1
        stripped = text[pos:end].strip()
        if stripped and not stripped.startswith(";"):
            break
        pos = end
    newline = "\r\n" if "\r\n" in text[:pos or len(text)] else "\n"
    head = text[:pos]
    if head and not head.endswith("\n"):
        head += newline
    return head + line + newline + text[pos:]
