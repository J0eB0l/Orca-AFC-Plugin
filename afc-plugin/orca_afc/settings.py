"""The plugin's own switches, kept in the AFC tab's config and shown in its
Settings sheet:

- suggest_settings: offer "Use AFC's settings", preheating and Klipper's
  limits for an AFC printer's presets (offers.py). On by default.
- filament_ids: "Match and save filament IDs": work out a filament id for each
  Spoolman filament from its vendor and name and save it to Spoolman and AFC
  (presets.py). Off by default.
- print_checks: "Check spools and toolheads before printing": in official
  OrcaSlicer, ask "Print anyway?" when a print sent to an AFC printer may run
  out of filament or not suit its spools or toolheads (printcheck.py). On by
  default. The AFC build's print dialog has its own checks.

They apply to every AFC printer. The first two, never saved, start from the
AFC build's printer settings of the same name (afc_settings_check,
afc_filament_ids) in the user's printer presets, so a printer set up there
keeps its choice.

afc_build() says which build of OrcaSlicer runs the plugin.
"""

from __future__ import annotations

import json
import threading

import orca

from . import permissions

DEFAULTS = {"suggest_settings": True, "filament_ids": False, "print_checks": True}
PRINTER_SETTING = {"suggest_settings": "afc_settings_check", "filament_ids": "afc_filament_ids"}

_lock = threading.Lock()
_capability = None   # the AFC tab's capability, which keeps the config
_started = {}        # a switch never saved -> what the printer presets start it at
_afc_build = None   # afc_build(), once read


def attach(capability) -> None:
    global _capability
    with _lock:
        _capability = capability


def afc_build() -> bool:
    """Whether the plugin runs in the AFC build of OrcaSlicer (its version
    "2.5.3+afc1"), whose own code shows AFC's message on the Device tab,
    checks a print's spools and toolheads in the print dialog, and has the
    Storage, Assistant and Update pages: the plugin adds its own only in
    official OrcaSlicer. Read on the UI thread the first time, then kept;
    True until it could be read."""
    global _afc_build
    with _lock:
        if _afc_build is not None:
            return _afc_build
    try:
        found = "+afc" in str(orca.host.app_info().get("version") or "")
    except Exception:  # off the UI thread, starting up or closing: asked again next time
        return True
    with _lock:
        _afc_build = found
    return found


def _on(value) -> bool:
    return str(value).lower() in ("1", "true")


def from_printers(key: str, folder=None) -> bool:
    """What the AFC printer presets in OrcaSlicer's data folder say for a
    switch: filament ids on when any AFC printer has them on, the offers off
    only when every AFC printer has them off."""
    values = [value(PRINTER_SETTING[key]) for value in permissions.afc_printers(
        permissions.data_dir() if folder is None else folder)]
    if key == "filament_ids":
        return any(_on(v) for v in values)
    return not values or any(v is None or _on(v) for v in values)  # unset is the build's default, on


def _stored() -> dict:
    with _lock:
        capability = _capability
    try:
        config = json.loads(capability.get_config() or "{}") if capability is not None else {}
    except Exception:  # starting up or closing
        config = {}
    return config if isinstance(config, dict) else {}


def get(key: str) -> bool:
    config = _stored()
    if key in config:
        return bool(config[key])
    with _lock:
        if key not in _started:
            try:
                _started[key] = from_printers(key) if key in PRINTER_SETTING else DEFAULTS[key]
            except Exception:
                _started[key] = DEFAULTS[key]
        value, capability = _started[key], _capability
    # Kept from then on, as a printer preset saved by a build without the setting loses it.
    try:
        if capability is not None:
            capability.save_config(json.dumps(dict(config, **{key: value})))
    except Exception:  # starting up or closing: worked out again next time
        pass
    return value


def current() -> dict:
    return {key: get(key) for key in DEFAULTS}


def save(changes: dict) -> dict:
    """Stores the switches given (others keep their value) and returns them all."""
    config = _stored()
    config.update({key: get(key) for key in DEFAULTS})
    config.update({key: bool(value) for key, value in changes.items() if key in DEFAULTS})
    with _lock:
        capability = _capability
    if capability is None or not capability.save_config(json.dumps(config)):
        raise RuntimeError("OrcaSlicer did not save the AFC settings")
    return {key: config[key] for key in DEFAULTS}
