"""How the AFC tab reaches the printer agent for its Log and Updates sheets.

Official OrcaSlicer's Device tab has no Assistant or Update page for a
plugin's printer, so the AFC tab shows them in official OrcaSlicer: AFC.log
with its errors and warnings, AFC's version beside the newest on GitHub, the
BridgeBox and BoxTurtle firmware rows, and AFC's installer window. The agent
already works all of that out for the AFC build's pages, at each push, and
takes their commands; it keeps what it pushed for the printer it serves and
hands it to the tab here, and the tab's buttons send the same commands the
AFC build's pages do."""

from __future__ import annotations

import threading

_lock = threading.Lock()
_agent = None


def attach(agent) -> None:
    """The agent the tab asks; the last one loaded."""
    global _agent
    with _lock:
        _agent = agent


def detach(agent) -> None:
    global _agent
    with _lock:
        if _agent is agent:
            _agent = None


def agent():
    """The loaded agent, None when OrcaSlicer runs none from this plugin."""
    with _lock:
        return _agent
