"""The plugin's own switches, kept in the AFC tab's config and shown in its
Settings sheet:

- suggest_settings: offer "Use AFC's settings", preheating and Klipper's
  limits for an AFC printer's presets (offers.py). On by default.
- filament_ids: "Match and save filament IDs": work out a filament id for each
  Spoolman filament from its vendor and name and save it to Spoolman and AFC
  (presets.py). Off by default.

They apply to every AFC printer. A switch never saved starts from the AFC
build's printer settings of the same name (afc_settings_check,
afc_filament_ids) in the user's printer presets, so a printer set up there
keeps its choice.
"""

from __future__ import annotations

import json
import threading

from . import permissions

DEFAULTS = {"suggest_settings": True, "filament_ids": False}
PRINTER_SETTING = {"suggest_settings": "afc_settings_check", "filament_ids": "afc_filament_ids"}

_lock = threading.Lock()
_capability = None   # the AFC tab's capability, which keeps the config
_started = {}        # a switch never saved -> what the printer presets start it at


def attach(capability) -> None:
    global _capability
    with _lock:
        _capability = capability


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
                _started[key] = from_printers(key)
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
