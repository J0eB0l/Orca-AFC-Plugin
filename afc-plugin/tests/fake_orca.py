"""A stand-in for OrcaSlicer's embedded `orca` module, so the plugin imports
and runs outside OrcaSlicer. Import this before anything from orca_afc."""

import json
import sys
import threading
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class PythonPluginBase:
    def __init__(self):
        self._config = "{}"

    def get_config(self):
        return self._config

    def save_config(self, config):
        json.loads(config)
        self._config = config
        return True


def build(test, version: str) -> None:
    """Runs the rest of `test` in the OrcaSlicer build of `version`, with no
    messages or notifications yet."""
    from orca_afc import settings
    orca.version, settings._afc_build = version, None
    orca.messages.clear()
    orca.notifications.clear()

    def back():
        orca.version, settings._afc_build = "2.5.0", None
        orca.messages.clear()
        orca.notifications.clear()

    test.addCleanup(back)


def afc_settings(test, **values):
    """Holds the AFC plugin's switches (settings.py) as the AFC tab's config
    does, for the rest of `test`."""
    from orca_afc import settings
    capability = PythonPluginBase()
    capability.save_config(json.dumps(values))
    settings.attach(capability)
    test.addCleanup(settings.attach, None)
    return capability


class PagesPluginCapabilityBase(PythonPluginBase):
    def __init__(self):
        super().__init__()
        self.posted = []
        self.posted_event = threading.Event()

    def post_message(self, data):
        self.posted.append(data)
        self.posted_event.set()

    def wait_posted(self, count=1, timeout=10.0):
        """The posted messages once there are `count` of them."""
        while len(self.posted) < count:
            self.posted_event.clear()
            if len(self.posted) >= count:
                break
            if not self.posted_event.wait(timeout):
                raise AssertionError("the page got %d messages, expected %d" % (len(self.posted), count))
        return self.posted


class SlicingPipelineCapabilityBase(PythonPluginBase):
    pass


class Step:
    posSlice = "posSlice"
    psGCodePostProcess = "psGCodePostProcess"


class PluginResult:
    Success = "Success"
    Skipped = "Skipped"
    RecoverableError = "RecoverableError"
    FatalError = "FatalError"


class ExecutionResult:
    def __init__(self, status, message="", data=""):
        self.status, self.message, self.data = status, message, data

    @staticmethod
    def success(message="", data=""):
        return ExecutionResult(PluginResult.Success, message, data)

    @staticmethod
    def skipped(message=""):
        return ExecutionResult(PluginResult.Skipped, message)

    @staticmethod
    def failure(status, message, data=""):
        return ExecutionResult(status, message, data)


class SlicingContext:
    """What OrcaSlicer hands the post-process step: a G-code file and the slice's settings."""
    def __init__(self, gcode_path="", step=Step.psGCodePostProcess, config=None, host="File"):
        self.step, self.gcode_path, self.host, self.output_name = step, gcode_path, host, gcode_path
        self.config = config or {}
        self.print = None
        self.object = None

    def config_value(self, key):
        return self.config.get(key)


class base:
    def __init__(self):
        pass

    def register_capabilities(self):
        pass


class Preset:
    def __init__(self, values, name="", file="", is_system=False, is_visible=True, is_compatible=True,
                 is_default=False):
        self.values = values
        self.name, self.file = name, file
        self.is_system, self.is_visible, self.is_compatible, self.is_default = (
            is_system, is_visible, is_compatible, is_default)

    def config_value(self, key):
        return self.values.get(key)  # None for a key the preset lacks, as OrcaSlicer answers


class PresetCollection:
    def __init__(self, presets=()):
        self.presets = list(presets)

    def size(self):
        return len(self.presets)

    def preset(self, index):
        return self.presets[index]

    def find_preset(self, name):
        return next((p for p in self.presets if p.name == name), None)


class PresetBundle:
    """`printer` is the selected printer preset (a Preset, or a dict of its settings)."""
    def __init__(self, printer=None, filaments=(), printers=()):
        self.printer = printer
        self.filaments = PresetCollection(filaments)
        self.printers = PresetCollection(printers)

    def current_printer_preset(self):
        if self.printer is None or isinstance(self.printer, Preset):
            return self.printer
        return Preset(self.printer)

    process = None  # the process preset being edited (a Preset), None until a test sets one

    def current_process_preset(self):
        return self.process


class PresetTransaction:
    """orca.host.preset.<category>.begin_update(): sets are kept in orca.commits on commit()."""
    def __init__(self, category, target_name):
        self.category, self.target_name, self.staged = category, target_name, {}

    def set(self, key, value):
        self.staged[key] = value

    def commit(self):
        orca.commits.append((self.category, self.target_name, dict(self.staged)))


class PresetEditor:
    def __init__(self, category):
        self.category = category

    def begin_update(self, preset_name=""):
        bundle = _preset_bundle()
        preset = bundle.current_printer_preset() if self.category == "printer" else bundle.current_process_preset()
        return PresetTransaction(self.category, preset.name if preset is not None else "")


# -- orca.printer_agent

class FilamentSyncMode:
    None_ = "None_"
    Subscription = "Subscription"
    Pull = "Pull"


class CameraStreamMode:
    None_ = "None_"
    HTTP = "HTTP"
    HTTPS = "HTTPS"
    HTTP_SNAPSHOT = "HTTP_SNAPSHOT"
    RTSP = "RTSP"


class AgentInfo:
    def __init__(self, id="", name="", version="", description=""):
        self.id, self.name, self.version, self.description = id, name, version, description


class DetectResult:
    def __init__(self):
        self.result_msg = self.command = self.dev_id = self.model_id = self.dev_name = ""
        self.version = self.bind_state = self.connect_type = ""


class PrinterConnectionParams:
    def __init__(self, dev_id="", host="", port="", username="", password="", use_ssl=False, ca_file=""):
        self.dev_id, self.host, self.port, self.username = dev_id, host, port, username
        self.password, self.use_ssl, self.ca_file = password, use_ssl, ca_file


class PrintParams:
    def __init__(self, **values):
        self.dev_id = self.task_name = self.project_name = self.preset_name = self.filename = ""
        self.config_filename = self.ams_mapping = self.ams_mapping2 = self.dst_file = ""
        self.plate_index = 0
        self.task_bed_leveling = self.task_flow_cali = self.task_record_timelapse = False
        self.task_vibration_cali = False
        for key, value in values.items():
            setattr(self, key, value)


class PrinterAgentBase(PythonPluginBase):
    pass


orca = types.ModuleType("orca")
orca.PythonPluginBase = PythonPluginBase
orca.base = base
orca.pages = types.SimpleNamespace(PagesPluginCapabilityBase=PagesPluginCapabilityBase)
orca.slicing = types.SimpleNamespace(SlicingPipelineCapabilityBase=SlicingPipelineCapabilityBase, Step=Step)
orca.printer_agent = types.SimpleNamespace(
    PrinterAgentBase=PrinterAgentBase, AgentInfo=AgentInfo, FilamentSyncMode=FilamentSyncMode,
    CameraStreamMode=CameraStreamMode,
    DetectResult=DetectResult, PrinterConnectionParams=PrinterConnectionParams, PrintParams=PrintParams)
orca.ExecutionResult = ExecutionResult
orca.PluginResult = PluginResult
orca.plugins = []         # classes decorated with @orca.plugin
orca.capabilities = []    # classes passed to orca.register_capability()
orca.bundle = PresetBundle()


def _preset_bundle():
    # OrcaSlicer raises while it starts up or closes; a test sets bundle to the error.
    if isinstance(orca.bundle, Exception):
        raise orca.bundle
    return orca.bundle


orca.selected = None  # what host.selected_printer() answers: None, or the selected printer's dict


orca.multi_device = False  # Preferences' Multi-device management, as host.app_info() answers it


orca.notifications = []  # (level, text, hyper_text, on_click) host.ui.push_notification() got
orca.version = "2.5.0"   # the version host.app_info() gives: official OrcaSlicer, "2.5.3+afc1" for the AFC build
orca.messages = []       # (text, title, buttons, icon) host.ui.message() got
orca.answer = "yes"      # what host.ui.message() answers
orca.commits = []        # (category, preset name, {key: value}) of committed preset transactions

orca.host = types.SimpleNamespace(
    preset_bundle=_preset_bundle, selected_printer=lambda: orca.selected,
    app_info=lambda: {"version": orca.version, "multi_device": orca.multi_device},
    ui=types.SimpleNamespace(
        NotificationLevel=types.SimpleNamespace(ImportantNotificationLevel="important", WarningNotificationLevel="warning",
                                                ErrorNotificationLevel="error"),
        push_notification=lambda level, text, hyper_text="", on_click=None:
            orca.notifications.append((level, text, hyper_text, on_click)),
        message=lambda text, title="OrcaSlicer", buttons="ok", icon="info":
            orca.messages.append((text, title, buttons, icon)) or orca.answer),
    preset=types.SimpleNamespace(printer=PresetEditor("printer"), process=PresetEditor("process")))


def _plugin(cls):
    orca.plugins.append(cls)
    return cls


orca.plugin = _plugin
orca.register_capability = orca.capabilities.append
orca.Preset = Preset
orca.PresetBundle = PresetBundle

sys.modules["orca"] = orca
