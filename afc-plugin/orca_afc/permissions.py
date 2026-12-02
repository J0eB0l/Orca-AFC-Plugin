"""What the plugin asks OrcaSlicer for while it loads (orca.request_permissions),
so one prompt at startup covers its threads, GitHub (the Update page's AFC
versions), the Moonraker of each printer preset that uses the AFC agent and
reading the project file a print sends, instead of a prompt the first time
each is used. OrcaSlicer refuses a use it has not been asked for while that
prompt is open, which a first print or sync would hit. Without an AFC printer
preset nothing is asked at startup: the AFC build installs the plugin for
everyone, and a prompt before any AFC printer exists would only be in the way.

The printer presets come from their files in OrcaSlicer's user folder:
OrcaSlicer loads plugins on a worker while it loads its presets, so its preset
bundle is not there to read yet. A printer added later is asked for when it
is first reached, and kept from then on."""

from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path

GITHUB = "https://raw.githubusercontent.com"  # upstream.py
AGENT_ID = "afc"  # agent.AGENT_ID, which a printer preset names in printer_agent
_INHERITS_MAX = 10


def data_dir(module_file: str = __file__):
    """OrcaSlicer's data folder, the one that holds orca_plugins/ where the
    plugin is extracted; None when the plugin runs from elsewhere."""
    for parent in Path(module_file).resolve().parents:
        if parent.name == "orca_plugins":
            return parent.parent
    return None


def _host(print_host: str) -> str:
    """"192.168.4.36", "printer.local:7125", "https://x/" -> scheme://host, the
    form OrcaSlicer grants a whole host by; "" when it names none."""
    text = (print_host or "").strip()
    if not text:
        return ""
    url = urllib.parse.urlsplit(text if "://" in text else "http://" + text)
    if url.scheme not in ("http", "https") or not url.hostname:
        return ""
    host = url.hostname if ":" not in url.hostname else "[%s]" % url.hostname
    return "%s://%s" % (url.scheme, host)


def afc_printers(folder) -> list:
    """A lookup per user printer preset in `folder` (OrcaSlicer's data folder)
    that prints through the AFC agent: AFC picked as its printer agent, or the
    AFC box ticked with no agent picked, as agent.uses_agent() decides. Each
    lookup gives a setting's value, following inherits between user presets,
    None when no user preset in the chain sets it."""
    presets = {}
    for path in sorted(Path(folder, "user").glob("*/machine/*.json")) if folder else ():
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(values, dict):
            presets.setdefault(str(values.get("name") or path.stem), values)

    def lookup(values):
        def value(key):
            chain = values
            for _ in range(_INHERITS_MAX):
                if key in chain:
                    found = chain[key]
                    return found[0] if isinstance(found, list) and found else found
                chain = presets.get(str(chain.get("inherits") or ""))
                if chain is None:
                    return None
            return None
        return value

    out = []
    for values in presets.values():
        value = lookup(values)
        agent = str(value("printer_agent") or "")
        if agent == AGENT_ID if agent else str(value("afc_enabled") or "").lower() in ("1", "true"):
            out.append(value)
    return out


def printer_hosts(folder) -> list:
    """scheme://host of each AFC printer preset in `folder` (afc_printers())."""
    hosts = []
    for value in afc_printers(folder):
        host = _host(str(value("print_host") or ""))
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def model_folder(environ=os.environ, windows: bool = os.name == "nt", uid=None) -> str:
    """The folder OrcaSlicer writes the project a print sends to, which the
    AFC agent reads to send it on: orcaslicer_model in OrcaSlicer's temporary
    folder. That is wxWidgets' temporary folder (TMPDIR, TMP or TEMP, else the
    system's), in a folder per user outside Windows (OrcaSlicer.cpp,
    per_user_temp_dir()). Worked out by hand, as tempfile.gettempdir() writes a
    test file, which OrcaSlicer would ask about."""
    base = environ.get("TMPDIR") or environ.get("TMP") or environ.get("TEMP")
    if not base:
        base = os.path.join(environ.get("USERPROFILE") or "C:\\", "AppData", "Local", "Temp") if windows else "/tmp"
    base = base.rstrip("/\\") or base
    if not windows:
        base = os.path.join(base, "orcaslicer_%d" % (os.getuid() if uid is None else uid))
    return os.path.join(base, "orcaslicer_model")


def declare(request, folder=None) -> None:
    """Asks for the plugin's permissions through `request` (orca.request_permissions),
    which an OrcaSlicer without it lacks, when a printer preset uses the AFC
    agent; otherwise the plugin asks as it goes."""
    if request is None:
        return
    folder = data_dir() if folder is None else folder
    if not afc_printers(folder):
        return
    request(threading=True, network=[GITHUB] + printer_hosts(folder), fs_read=[os.path.join(model_folder(), "*")])
