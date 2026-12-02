"""The AFC tab's Files sheet in official OrcaSlicer, whose Device tab has no
Storage page for a plugin's printer: the G-code files in Moonraker's gcodes
root and moonraker-timelapse's videos, newest first, with Print, Download and
Delete.

- A G-code file shows the slicer's time estimate, its filament's weight and a
  thumbnail, from Moonraker's metadata of it, and a video its preview (the
  .jpg beside it). Hidden folders (.thumbs) are left out, as Fluidd and
  Mainsail leave them out.
- Print starts the file as Fluidd and Mainsail start it, on the lanes its T
  numbers name now: the print dialog, which picks trays, cannot open on a
  file that is already on the printer.
- Download opens the file in the browser, through a one-time token Moonraker
  gives when it asks for an API key, so the key never goes in an address.
- Delete takes a video's preview (the .jpg beside it) with it."""

from __future__ import annotations

import base64
import posixpath
import urllib.parse

from .moonraker import MoonrakerError
from .protocol import AFCError

GCODES, TIMELAPSE = "gcodes", "timelapse"
ROOTS = {GCODES: (".gcode", ".g", ".gco", ".ufp", ".nc"), TIMELAPSE: (".mp4", ".mkv", ".avi", ".webm", ".mov")}
LISTED = 300      # files a list shows, newest first
DETAILS = 40      # files whose metadata one list reads; the rest come with the next lists
THUMBS = 20       # thumbnails one call reads
THUMB_MIN = 48    # px: the narrowest thumbnail a row takes when the file has a wider one
THUMB_MAX = 400 * 1024  # bytes: a bigger thumbnail is left out


def valid(root: str, path: str) -> bool:
    """Whether `path` names a file the sheet lists in `root`: relative, with
    no "..", in no hidden folder, and of the root's kind."""
    if root not in ROOTS or not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return False
    parts = path.split("/")
    return (all(part and part not in (".", "..") and not part.startswith(".") for part in parts)
            and path.lower().endswith(ROOTS[root]))


def valid_log(path: str) -> bool:
    """Whether `path` names a log file in Moonraker's logs root (AFC.log as
    the agent found it there)."""
    return (isinstance(path, str) and path.endswith(".log") and not path.startswith("/") and "\\" not in path
            and all(part and part not in (".", "..") for part in path.split("/")))


def listing(files, root: str) -> list:
    """Moonraker's file list of `root` as the sheet's rows, newest first."""
    rows = []
    for item in files if isinstance(files, list) else ():
        path = item.get("path") if isinstance(item, dict) else None
        if not valid(root, path):
            continue
        rows.append({"path": path, "name": posixpath.basename(path),
                     "modified": float(item.get("modified") or 0), "size": int(item.get("size") or 0)})
    rows.sort(key=lambda row: (-row["modified"], row["path"]))
    return rows[:LISTED]


def thumb_of(meta, path: str) -> str:
    """The thumbnail a row shows of the file at `path`, by its path in the
    gcodes root: the narrowest at least THUMB_MIN wide, else the widest. ""
    for none."""
    thumbs = [t for t in (meta.get("thumbnails") if isinstance(meta, dict) else None) or ()
              if isinstance(t, dict) and isinstance(t.get("relative_path"), str) and t["relative_path"]]
    if not thumbs:
        return ""
    wide = [t for t in thumbs if int(t.get("width") or 0) >= THUMB_MIN]
    pick = min(wide, key=lambda t: int(t.get("width") or 0)) if wide else max(thumbs, key=lambda t: int(t.get("width") or 0))
    folder = posixpath.dirname(path)
    return posixpath.normpath(posixpath.join(folder, pick["relative_path"]))


def details(meta, path: str) -> dict:
    """What a G-code row shows from Moonraker's metadata of the file."""
    meta = meta if isinstance(meta, dict) else {}

    def number(key):
        value = meta.get(key)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0.0

    return {"time": int(number("estimated_time")), "weight": round(number("filament_weight_total"), 1),
            "thumb": thumb_of(meta, path)}


class Files:
    """The sheet's reads of one printer's files, with the metadata and
    thumbnails already read kept by the file's path and change time."""

    def __init__(self):
        self._details = {}  # (printer, path, modified) -> details()
        self._thumbs = {}   # (printer, path, modified) -> data URI, "" when it has none
        self._keys = {}     # (printer, a row's key) -> its (printer, path, modified)

    def list(self, client, root: str) -> list:
        if root not in ROOTS:
            raise AFCError("No such folder")
        try:
            files = client.get("/server/files/list", {"root": root})
        except MoonrakerError as error:
            text = str(error).lower()
            if root == TIMELAPSE and ("invalid path" in text or "root" in text):
                return []  # Moonraker runs no moonraker-timelapse, so it has no timelapse root
            raise AFCError(str(error))
        rows = listing(files, root)
        if root == TIMELAPSE:
            return self._previews(client, rows, files)
        read = 0
        for row in rows:
            key = (client.url, row["path"], row["modified"])
            if key not in self._details and read < DETAILS:
                read += 1
                try:
                    self._details[key] = details(client.file_metadata(row["path"]), row["path"])
                except MoonrakerError:
                    self._details[key] = details({}, row["path"])
            found = self._details.get(key)
            row.update(found if found else {"time": 0, "weight": 0.0, "thumb": ""}, key=_key(row), known=found is not None)
            self._keys[(client.url, row["key"])] = key
        return rows

    def _previews(self, client, rows: list, files) -> list:
        """The timelapse rows, each with the preview moonraker-timelapse saved
        beside its video, when there is one."""
        jpgs = {item.get("path") for item in files if isinstance(item, dict)} if isinstance(files, list) else set()
        for row in rows:
            key = (client.url, row["path"], row["modified"])
            preview = posixpath.splitext(row["path"])[0] + ".jpg"
            self._details[key] = {"time": 0, "weight": 0.0, "thumb": preview if preview in jpgs else ""}
            row.update(self._details[key], key=_key(row), known=True)
            self._keys[(client.url, row["key"])] = key
        return rows

    def thumbs(self, client, wanted) -> dict:
        """{key: data URI} for the rows `wanted` names by their key, up to
        THUMBS read here; "" for one without a thumbnail."""
        out, read = {}, 0
        for key in wanted if isinstance(wanted, list) else ():
            cache_key = self._keys.get((client.url, key)) if isinstance(key, str) else None
            if cache_key not in self._details:
                continue
            if cache_key not in self._thumbs:
                if read >= THUMBS:
                    break
                read += 1
                root = TIMELAPSE if valid(TIMELAPSE, cache_key[1]) else GCODES
                self._thumbs[cache_key] = _thumb(client, root, self._details[cache_key]["thumb"])
            out[key] = self._thumbs[cache_key]
        return out


def _key(row: dict) -> str:
    return "%s@%.0f" % (row["path"], row["modified"])


def _thumb(client, root: str, path: str) -> str:
    if not path or path.startswith("../"):
        return ""
    try:
        raw = client.file_bytes(root, path, timeout=10.0)
    except MoonrakerError:
        return ""
    if not raw or len(raw) > THUMB_MAX:
        return ""
    kind = "image/jpeg" if raw[:2] == b"\xff\xd8" else "image/png"
    return "data:%s;base64,%s" % (kind, base64.b64encode(raw).decode("ascii"))


def file_url(client, root: str, path: str) -> str:
    """The address that downloads a file, with a one-time token when
    Moonraker gives one."""
    url = "%s/server/files/%s/%s" % (client.url, root, urllib.parse.quote(path))
    try:
        token = client.get("/access/oneshot_token")
    except MoonrakerError:
        token = None
    return url + "?token=" + urllib.parse.quote(token, safe="") if isinstance(token, str) and token else url


def start(client, path: str) -> None:
    """Print a file in the gcodes root, unless the printer is printing."""
    if not valid(GCODES, path):
        raise AFCError("No such file")
    try:
        if client.print_state() in ("printing", "paused"):
            raise AFCError("The printer is printing; it can start another file once this print ends")
        client.post("/printer/print/start", {"filename": path}, timeout=30.0)
    except MoonrakerError as error:
        raise AFCError(str(error))


def delete(client, root: str, path: str) -> None:
    """Delete a file, and a video's preview with it."""
    if not valid(root, path):
        raise AFCError("No such file")
    try:
        client.delete_file(root, path)
    except MoonrakerError as error:
        raise AFCError(str(error))
    if root == TIMELAPSE:
        try:
            client.delete_file(root, posixpath.splitext(path)[0] + ".jpg")
        except MoonrakerError:
            pass  # a video without a preview
