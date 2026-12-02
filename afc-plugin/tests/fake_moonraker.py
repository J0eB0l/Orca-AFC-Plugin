"""A Moonraker stand-in on localhost that answers the calls the AFC tab makes."""

import json
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeMoonraker:
    """Serves AFC's webhook, Klipper objects, the lane_data namespace, G-code
    and the Spoolman proxy from plain dicts the test sets up.

    webhook   the /printer/afc/status result, or None for a 404 (no webhook)
    objects   Klipper objects by name, for /printer/objects/query and /list
    lane_data the lane_data namespace's value, or None for a 404
    afc_stats the afc_stats namespace's value, or None for a 404
    database  other namespaces' items: {namespace: {key: value}}, which POSTs set
    logs      files in Moonraker's logs folder by name (text or bytes), served with Range: bytes=-N and bytes=N-
    spools    Spoolman spools by id, for the proxy and /api/v1/spool/<id>
    spool_fields  Spoolman's extra spool fields (/v1/field/spool)
    filament_fields  Spoolman's extra filament fields (/v1/field/filament)
    webcams   the /server/webcams/list webcams
    gcode_error  a message G-code calls fail with, as Klipper's errors come back
    effects   G-code script -> function the fake runs when that script is sent
    gcode_delay  seconds a G-code call takes before Moonraker answers, as a lane load does
    gcode_gateway_timeout  True to answer G-code calls 504, as nginx in front of Moonraker does past 60 s
    info      the /printer/info result
    uploads   files uploaded to the gcodes root, by path ("folder/name" with an upload's path field)
    metadata  /server/files/metadata results by file name (404 for any other)
    files     paths under the gcodes root that a GET serves (thumbnails)
    stored    G-code files in the gcodes root by path, served as their bytes
    started   files /printer/print/start was asked to print
    timelapse moonraker-timelapse's settings, or None for a 404 (no component)
    listed    the gcodes and timelapse roots' file lists ({"path", "modified", "size"}) by root, which
              DELETE /server/files/<root>/<path> takes from; a root not here can't be listed
    served    timelapse root files by ("timelapse", path), served as their bytes (a video's preview)
    oneshot   the /access/oneshot_token token, "" for a 404 (an old Moonraker)
    offline   True to answer everything 503, as Moonraker does while Klipper restarts
    gcode_store  /server/gcode_store entries ({"message", "time", "type"}), oldest first
    passwords the passwords POSTed to AFC_installer's endpoint, which answers
              password_error when set, and 404 when password_endpoint is False
    """

    def __init__(self):
        self.webhook = None
        self.objects = {}
        self.lane_data = None
        self.afc_stats = None
        self.database = {}
        self.effects = {}
        self.logs = {}       # Moonraker's logs root: path -> text
        self.unlistable_logs = False  # True to answer the logs root's file list 404, as an old Moonraker does
        self.ignore_ranges = False    # True to send a log whole when asked from a byte on
        self.spools = {}
        self.spool_fields = []
        self.filament_fields = []
        self.filaments = []  # Spoolman filaments no spool here is of
        self.webcams = []
        self.proxy = True
        self.gcode_error = ""
        self.gcode_delay = 0.0
        self.gcode_gateway_timeout = False
        self.api_key = ""
        self.info = {"state": "ready", "hostname": "voron", "software_version": "v0.12.0-500"}
        self.uploads = {}
        self.upload_roots = {}  # the root each upload went to, by path
        self.metadata = {}
        self.files = set()
        self.stored = {}
        self.started = []
        self.timelapse = None
        self.listed = {}
        self.served = {}
        self.oneshot = ""
        self.offline = False
        self.gcode_store = []
        self.passwords = []
        self.password_error = ""
        self.password_endpoint = True
        self.gcode_help = {}  # /printer/gcode/help: command -> description
        self.requests = []   # (method, path, body)
        self.scripts = []    # G-code scripts run
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def close(self):
        self._server.shutdown()
        self._server.server_close()

    def paths(self):
        return [path for _, path, _ in self.requests]

    # -- answers

    def answer(self, method, path, query, body, headers):
        if self.offline:
            return 503, {"error": {"code": 503, "message": "Klippy Disconnected"}}
        if self.api_key and headers.get("X-Api-Key") != self.api_key:
            return 401, {"error": {"code": 401, "message": "Unauthorized"}}
        if method == "GET" and path == "/printer/afc/status":
            return (404, {"error": {"code": 404, "message": "Not Found"}}) if self.webhook is None else (
                200, {"result": self.webhook})
        if method == "GET" and path == "/printer/gcode/help":
            return 200, {"result": dict(self.gcode_help)}
        if method == "GET" and path == "/printer/objects/list":
            return 200, {"result": {"objects": list(self.objects)}}
        if method == "POST" and path == "/printer/objects/query":
            status = {}
            for name, fields in (body.get("objects") or {}).items():
                obj = self.objects.get(name)
                if obj is None:
                    # Klipper answers an object it lacks with null fields.
                    status[name] = {f: None for f in fields} if fields else {}
                else:
                    status[name] = {f: obj.get(f) for f in fields} if fields else dict(obj)
            return 200, {"result": {"eventtime": 1.0, "status": status}}
        if method == "GET" and path == "/server/database/item" and query.get("namespace") in self.database:
            items = self.database[query["namespace"]]
            if "key" not in query:
                return 200, {"result": {"namespace": query["namespace"], "key": None, "value": dict(items)}}
            if query.get("key") not in items:
                return 404, {"error": {"code": 404, "message": "Key '%s' not found" % query.get("key")}}
            return 200, {"result": {"namespace": query["namespace"], "key": query["key"],
                                    "value": items[query["key"]]}}
        if method == "POST" and path == "/server/database/item":
            self.database.setdefault(body["namespace"], {})[body["key"]] = body["value"]
            return 200, {"result": {"namespace": body["namespace"], "key": body["key"], "value": body["value"]}}
        if method == "GET" and path == "/server/database/item":
            value = {"lane_data": self.lane_data, "afc_stats": self.afc_stats}.get(query.get("namespace"))
            if value is None:
                return 404, {"error": {"code": 404, "message": "Namespace '%s' not found" % query.get("namespace")}}
            return 200, {"result": {"namespace": query["namespace"], "key": None, "value": value}}
        if method == "GET" and path == "/server/files/list" and query.get("root") == "logs":
            if self.unlistable_logs:
                return 404, {"error": {"code": 404, "message": "Not Found"}}
            return 200, {"result": [{"path": name, "size": len(text), "modified": 1.0, "permissions": "r"}
                                    for name, text in self.logs.items()]}
        if method == "GET" and path == "/server/files/list" and query.get("root", "gcodes") != "logs":
            root = query.get("root", "gcodes")
            if root not in self.listed:
                return 400, {"error": {"code": 400, "message": "Failed to build file list, invalid path: %s: None" % root}}
            return 200, {"result": list(self.listed[root])}
        if method == "DELETE" and path.startswith("/server/files/"):
            root, _, name = path[len("/server/files/"):].partition("/")
            name = urllib.parse.unquote(name)
            items = self.listed.get(root, [])
            if not any(item["path"] == name for item in items):
                return 400, {"error": {"code": 400, "message": "Invalid file path: %s/%s" % (root, name)}}
            self.listed[root] = [item for item in items if item["path"] != name]
            return 200, {"result": {"item": {"path": name, "root": root}, "action": "delete_file"}}
        if method == "GET" and path == "/access/oneshot_token":
            return (200, {"result": self.oneshot}) if self.oneshot else (404, {"error": {"code": 404, "message": "Not Found"}})
        if method == "GET" and path.startswith("/server/files/timelapse/"):
            raw = self.served.get(("timelapse", urllib.parse.unquote(path[len("/server/files/timelapse/"):])))
            return (200, raw) if raw is not None else (404, {"error": {"code": 404, "message": "No file"}})
        if method == "GET" and path.startswith("/server/files/logs/"):
            text = self.logs.get(urllib.parse.unquote(path[len("/server/files/logs/"):]))
            if text is None:
                return 404, {"error": {"code": 404, "message": "No file"}}
            raw = text.encode("utf-8") if isinstance(text, str) else text
            tail = re.fullmatch(r"bytes=-(\d+)", headers.get("Range") or "")
            if tail:
                return 206, raw[-int(tail.group(1)):]
            start = re.fullmatch(r"bytes=(\d+)-", headers.get("Range") or "")
            if start and not self.ignore_ranges:
                at = int(start.group(1))
                return (206, raw[at:]) if at < len(raw) else (416, {"error": {"code": 416, "message": "Range"}})
            return 200, raw
        if method == "POST" and path == "/printer/gcode/script":
            self.scripts.append(body.get("script"))
            if body.get("script") in self.effects:
                self.effects[body["script"]]()
            if self.gcode_delay:
                time.sleep(self.gcode_delay)
            if self.gcode_gateway_timeout:
                return 504, {}
            if self.gcode_error:
                return 400, {"error": {"code": 400, "message": self.gcode_error}}
            return 200, {"result": "ok"}
        if method == "POST" and path == "/printer/afc/installer_password" and self.password_endpoint:
            self.passwords.append(body.get("password"))
            if self.password_error:
                return 400, {"error": {"code": 400, "message": self.password_error}}
            return 200, {"result": {"sent": True}}
        if method == "GET" and path == "/server/gcode_store":
            count = int(query.get("count") or 100)
            return 200, {"result": {"gcode_store": self.gcode_store[-count:]}}
        if method == "GET" and path == "/printer/info":
            return 200, {"result": self.info}
        if method == "POST" and path == "/server/files/upload":
            name = body["path"] + "/" + body["filename"] if body.get("path") else body["filename"]
            self.uploads[name] = body["data"]
            self.upload_roots[name] = body.get("root")
            return 201, {"result": {"item": {"path": name, "root": body.get("root")},
                                    "action": "create_file"}}
        if method == "GET" and path == "/server/files/metadata":
            meta = self.metadata.get(query.get("filename"))
            return (404, {"error": {"code": 404, "message": "Metadata not available"}}) if meta is None else (
                200, {"result": meta})
        if method == "GET" and path.startswith("/server/files/gcodes/"):
            name = urllib.parse.unquote(path[len("/server/files/gcodes/"):])
            if name in self.stored:
                return 200, self.stored[name]
            return (200, {"path": name}) if name in self.files else (404, {"error": {"code": 404, "message": "No file"}})
        if path == "/machine/timelapse/settings":
            if self.timelapse is None:
                return 404, {"error": {"code": 404, "message": "Not Found"}}
            if method == "POST":
                self.timelapse.update(body)
            return 200, {"result": self.timelapse}
        if method == "POST" and path == "/printer/print/start":
            self.started.append(body.get("filename"))
            return 200, {"result": "ok"}
        if method == "POST" and path in ("/printer/print/pause", "/printer/print/resume", "/printer/print/cancel"):
            return 200, {"result": "ok"}
        if method == "POST" and path == "/server/spoolman/proxy":
            if not self.proxy:
                return 404, {"error": {"code": 404, "message": "Spoolman not configured"}}
            return 200, {"result": self.spoolman(body.get("request_method"), body["path"], body.get("body"))}
        if method == "GET" and path == "/server/webcams/list":
            return 200, {"result": {"webcams": self.webcams}}
        if method == "GET" and path.startswith("/api/v1/spool/"):
            spool = self.spools.get(int(path.rsplit("/", 1)[1]))
            return (404, {"message": "No spool"}) if spool is None else (200, spool)
        return 404, {"error": {"code": 404, "message": "Not Found"}}


    def all_filaments(self):
        """Every Spoolman filament: the spools' own and the others."""
        found = {}
        for filament in [spool.get("filament") for spool in self.spools.values()] + self.filaments:
            if isinstance(filament, dict) and filament.get("id") not in found:
                found[filament.get("id")] = filament
        return list(found.values())

    def spoolman(self, method, path, body):
        """Spoolman's answer to a proxied call, as use_v2_response wraps it."""
        if method == "GET" and path == "/v1/field/spool":
            return {"response": self.spool_fields, "error": None}
        if method == "POST" and path.startswith("/v1/field/spool/"):
            self.spool_fields.append(dict(body, key=path.rsplit("/", 1)[1]))
            return {"response": self.spool_fields, "error": None}
        if method == "GET" and path == "/v1/field/filament":
            return {"response": self.filament_fields, "error": None}
        if method == "POST" and path.startswith("/v1/field/filament/"):
            self.filament_fields.append(dict(body, key=path.rsplit("/", 1)[1]))
            return {"response": self.filament_fields, "error": None}
        if method == "GET" and path == "/v1/filament":
            return {"response": self.all_filaments(), "error": None}
        if method == "PATCH" and path.startswith("/v1/filament/"):
            # A spool's filament, edited in place: every spool of it sees the change.
            number = int(path.rsplit("/", 1)[1])
            for filament in self.all_filaments():
                if filament.get("id") == number:
                    filament.setdefault("extra", {}).update(body.get("extra") or {})
                    return {"response": filament, "error": None}
            return {"response": None, "error": {"status_code": 404, "message": "No filament"}}
        spool = self.spools.get(int(path.rsplit("/", 1)[1])) if path.startswith("/v1/spool/") else None
        if spool is None:
            return {"response": None, "error": {"status_code": 404, "message": "No spool"}}
        if method == "PATCH":
            spool.setdefault("extra", {}).update(body.get("extra") or {})
        return {"response": spool, "error": None}


def _handler(fake):
    class Handler(BaseHTTPRequestHandler):
        def _serve(self, method):
            parts = urllib.parse.urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            kind = self.headers.get("Content-Type") or ""
            if kind.startswith("multipart/form-data"):
                body = _form(raw, kind.split("boundary=", 1)[1])
            else:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            query = dict(urllib.parse.parse_qsl(parts.query))
            fake.requests.append((method, parts.path, body))
            code, answer = fake.answer(method, parts.path, query, body, self.headers)
            raw = answer if isinstance(answer, bytes) else json.dumps(answer).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "text/plain" if isinstance(answer, bytes) else "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client gave up waiting, as a timed-out call does

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

        def do_DELETE(self):
            self._serve("DELETE")

        def log_message(self, *args):
            pass

    return Handler


def _form(raw: bytes, boundary: str) -> dict:
    """A multipart upload's fields; the file's bytes go in "data", its name in "filename"."""
    out = {}
    for part in raw.split(b"--" + boundary.encode())[1:]:
        if part.startswith(b"--"):
            break
        head, _, value = part[2:].partition(b"\r\n\r\n")
        value = value[:-2] if value.endswith(b"\r\n") else value
        disposition = head.decode("utf-8").split("\r\n")[0]
        name = disposition.split('name="', 1)[1].split('"', 1)[0]
        if 'filename="' in disposition:
            out["filename"] = disposition.split('filename="', 1)[1].split('"', 1)[0]
            out["data"] = value
        else:
            out[name] = value.decode("utf-8")
    return out


def closed_port_url():
    """An address nothing listens on."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    url = "http://127.0.0.1:%d" % server.server_address[1]
    server.server_close()
    return url
