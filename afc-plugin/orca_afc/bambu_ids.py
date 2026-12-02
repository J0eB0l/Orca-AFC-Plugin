"""Bambu's filament ids (GFA00 for Bambu PLA Basic) in OrcaSlicer's own.

A Bambu spool's tag names its filament by Bambu's catalog id, which AFC's RFID
reading saves as the Spoolman filament's article number. OrcaSlicer's presets
carry their own ids instead (docs/HLSD/filament_id.md), and OrcaSlicer ships the
map between the two as resources/printers/bambu_filament_ids.json. The plugin
reads OrcaSlicer's copy where OrcaSlicer says where its resources are, and its
own copy of the file (data/) otherwise.
"""

from __future__ import annotations

import json
import os
import re

BAMBU_ID = re.compile(r"GF[A-Z0-9]{2,6}")

FILE = "bambu_filament_ids.json"
OWN_COPY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", FILE)

_map = {}   # Bambu id -> OrcaSlicer id


def load(resources_dir: str = "", own_copy: str = OWN_COPY) -> int:
    """Reads the map from OrcaSlicer's resources folder, or from the plugin's
    own copy when that folder is not given or lacks the file. Returns the
    number of ids it holds, 0 when neither file can be read."""
    data = None
    for path in ([os.path.join(resources_dir, "printers", FILE)] if resources_dir else []) + [own_copy]:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            break
        except (OSError, ValueError, TypeError):
            continue
    if data is None:
        return 0
    rows = data.get("filaments") if isinstance(data, dict) else None
    set_map({ours: row.get("bambu_id") for ours, row in rows.items() if isinstance(row, dict)}
            if isinstance(rows, dict) else {})
    return len(_map)


def set_map(ours_to_bambu: dict) -> None:
    """The map as the file has it: OrcaSlicer id -> Bambu id."""
    global _map
    _map = {bambu: ours for ours, bambu in ours_to_bambu.items()
            if isinstance(ours, str) and isinstance(bambu, str) and bambu}


def to_orca(bambu_id: str) -> str:
    """OrcaSlicer's id for a Bambu filament id, "" for one it has no row for."""
    return _map.get(bambu_id, "") if isinstance(bambu_id, str) else ""


def is_bambu(article: str) -> bool:
    return isinstance(article, str) and BAMBU_ID.fullmatch(article) is not None
