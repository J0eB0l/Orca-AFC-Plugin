# Printer agents

Printer agents isolate printer-specific communication from the rest of OrcaSlicer. The GUI and
`DeviceManager` operate on a shared set of printer operations and device state; a selected printer
agent implements those operations for a particular printer ecosystem. The agent boundary allows
Bambu, Moonraker-based printers, built-in integrations, and Python-provided integrations to use the
same application workflow without making the GUI understand every printer protocol.

The current boundary is an adapter boundary around the existing application contract. In particular,
some request fields and message payloads still use the Bambu-shaped representation that existing
`MachineObject` and `DeviceManager` code consumes. The printer agent is responsible for translating
that representation into the protocol spoken by its printer. This is an intentional compatibility
constraint of the current design; the interface is not yet a neutral printer protocol.

The v1 dialect migration path is deliberately narrow. `DeviceManager` currently speaks the Bambu JSON
dialect because that is the payload shape already used throughout the command and state workflow. The
v1 `OrcaPrinterAgent` also accepts that Bambu dialect. Its transport path places the small translation
needed for the target printer at `deliver_to_sink`, keeping the compatibility code at the edge rather
than spreading it through `DeviceManager` or the agent interface.

The eventual direction is for `DeviceManager` to produce an Orca JSON dialect. The Bambu agent will then
own the translation from Orca JSON to Bambu's protocol, while `OrcaPrinterAgent` can forward the Orca
payload directly to its sink. The v1 translation at `deliver_to_sink` can then be removed without
changing `DeviceManager`, the command callers, or the rest of the agent workflow.

## Components

The system has four relevant layers:

```text
GUI / DeviceManager / MachineObject
              |
        NetworkAgent
          /       \
 IPrinterAgent   ICloudServiceAgent
      |                 |
 printer protocol   authentication and cloud services
```

### `DeviceManager` and `MachineObject`

`DeviceManager` owns the application-facing printer workflow. It maintains `MachineObject` instances,
updates their state, filters devices for the active printer agent, and initiates operations such as
homing, temperature changes, printing, subscriptions, and camera playback.

`MachineObject` remains the shared state model used by the GUI. It does not contain the implementation
of a printer protocol. When a device is discovered or returned by a cloud query, the device is tagged
with the active `printer_agent_id`. Device lists and selected-machine operations use that tag to avoid
sending an operation through an agent that does not own the device.

### `NetworkAgent`

`NetworkAgent` is the façade used by the GUI and `DeviceManager`. It owns:

- the currently selected `IPrinterAgent`;
- the registered cloud-service instances, indexed by provider;
- callbacks shared by the active printer agent and the application;
- the forwarding methods for printer commands and cloud operations.

There is one active printer agent for the currently selected printer preset. Switching the preset
increments the machine-list generation, disconnects the old printer agent, removes its callbacks, and
installs the newly selected agent. The façade then forwards printer operations to that agent.

Cloud operations are selected separately using a provider key. `NetworkAgent` forwards a cloud request
to the matching `ICloudServiceAgent`, and forwards cloud camera operations with a device ID. The
printer agent receives a cloud-agent pointer through `set_cloud_agent()` when it is created, allowing
printer communication to obtain cloud tokens without depending on a concrete cloud implementation.

### `IPrinterAgent`

`IPrinterAgent` is the printer-facing contract. It covers:

- cloud-relay and direct-LAN message delivery;
- LAN connection, discovery, binding, and certificates;
- printer subscriptions and callbacks;
- print operations;
- filament synchronization;
- camera capability and local camera URL reporting, the camera list and selection, and camera
  orientation;
- optional device-scoped web interface URL reporting;
- printer command methods.

Concrete built-in implementations include the Bambu wrapper, the native Orca/Moonraker path, and
other printer-agent implementations registered by the application. A printer agent may use either
the cloud agent, a direct LAN connection, or both.

#### Cameras

`get_camera_stream_mode()`, `get_camera_url()` and `get_camera_orientation()` describe the camera the
Device tab plays. An agent for a printer with several cameras also lists them with `get_cameras()`, a
vector of `CameraInfo`:

- `name` is shown in the camera picker; when it is empty the Device tab labels the camera with the
  translated "Camera N";
- `uid` is stable across connections and never shown; the Device tab saves it per printer to restore
  the user's choice on the next connection, falling back to `name` when it is empty;
- `mode`, `url` and `orientation` are the same values the single-camera getters return for it.

`get_selected_camera_index()` is the index in `get_cameras()` that the single-camera getters describe,
and `select_camera(index)` changes it, returning whether the selection changed. The Device tab shows the
camera picker only when the list has more than one camera, and restarts playback on the newly selected
camera when one was playing. The defaults list no cameras, so agents with one camera need not implement
them.

`CameraOrientation` describes how a camera is mounted: its picture is turned clockwise by `rotation`
degrees (0, 90, 180 or 270), then mirrored by `flip_horizontal` and `flip_vertical`, matching
Moonraker's webcam settings and the web frontends. `wxMediaCtrl3` applies it to every decoded frame of
a stream it plays and reports the turned video size, while `WebMediaController` applies the same order
with CSS. The default is the identity orientation. The minimum stream width check in `MediaPlayCtrl`
uses the width the camera sends, before rotation, so a camera turned a quarter is not rejected.

The Device sidebar shows a web interface only when the selected printer's agent returns a URL.
Moonraker returns the connected host and scheme, including the connection port when present.

### `ICloudServiceAgent`

`ICloudServiceAgent` owns authentication and services provided by a cloud backend. It covers login
state, tokens, user and printer lists, settings synchronization, model services, cloud messages, and
cloud camera operations.

Cloud camera operations are device-scoped:

- `get_camera_url(dev_id, callback)` obtains a stream URL for one device;
- `create_camera_signaling_channel(dev_id)` creates signaling for one device where the provider
  supports it.

This is separate from the local camera URL exposed by `IPrinterAgent`, which is currently scoped to
the active printer agent because a normal LAN agent represents one physical printer connection.

## Agent registration and selection

`NetworkAgentFactory` maintains the printer-agent registry. Each registry entry contains an agent ID,
a display name, and a factory function. Built-in agents register during application initialization.
Python printer-agent capabilities register dynamically and contribute an agent ID and factory entry.

The selected printer preset contains the printer-agent choice. If no explicit choice is stored, the
application preserves the existing default behavior: Bambu presets select the Bambu agent and other
presets select the native Orca agent. When a preset is changed, `GUI_App` resolves the effective agent
ID, obtains the corresponding cloud agent, creates the printer agent through the registry, and installs
it in `NetworkAgent`.

A printer preset with its AFC box ticked (`afc_enabled`) defaults to the AFC plugin's agent (`afc`)
while that plugin is registered, and uses the printer-agent flow even with the "Use printer agents
instead of print hosts" preference off (`GUI_App::use_printer_agents()`). Every other printer keeps
the print-host flow while the preference is off, because the native Orca agent has no print path of
its own. `GUI_App::detect_afc_on_printer()` asks a Klipper preset's print host once per session
whether AFC is loaded and ticks the box when it is. A tick saved into a user preset is recorded in the
app config, so the printer is not asked again and a box the user unticks stays off.

The AFC plugin ships in `resources/plugins`. At startup, before the enabled plugins load, the build
installs it when no copy is installed or the installed one is older, keeping the user's enabled
state, capability switches and permissions. Each shipped version is installed once, so a newer
plugin installed by hand keeps working and a removed one stays removed until a newer build ships.

A printer agent's `push_status` can carry fields a Bambu printer never sends. `MachineObject` reads
them when present, and an AFC printer preset puts them to use, each use with its own switch in the
printer settings' AFC group (Multimaterial page, shown with the AFC box ticked):

| Field | Use | Switch |
| --- | --- | --- |
| `swap_times` (`load`, `unload`, `tool_change`, seconds) | Filament sync writes them into the printer's load, unload and tool change times, so the time estimate counts the printer's own lane and tool changes. A user preset with no other edits is saved with them. | `afc_swap_times` |
| `ams.spools` (a tray `spool` object per filament the printer knows, loaded or not) | Filament sync makes each one's own filament preset for the printer as it does for a loaded tray's spool, so a filament can be picked before a spool of it is loaded. A preset a loaded tray used keeps that spool's values. | `afc_sync_shelf` |
| `toolhead_nozzles` (mm, by extruder) | The print dialog warns when a plate uses a toolhead the printer lacks, and asks to confirm a nozzle size that differs from the preset's. | `afc_toolhead_check` |
| `filam_bak`, `support_filament_backup` | Bambu's auto refill groups (an AFC lane and its runout lanes), 64-bit masks. With `ams.ht_tray_bit` moved, a group's bits follow the tray bits' layout instead of Bambu's. The print dialog's spool check counts a group's spools together, and with AMS filament backup on also the matching spools the agent links to a lane at send. | `afc_spool_check` |
| `support_runout_lane`, `afc_lanes` (each lane's `name`, `unit`, `color`, `type`, `family`, `remain_g`, `extruder`, `loaded`, `runout`, `same`, `ams_id`, `slot_id`), a tray's `runout` | The printer takes a runout lane per lane (AFC's infinite spool) in place of Bambu's refill groups. The tray popup's "When it runs out" row and the Auto Refill dialog (`RunoutLanesDialog`, from the Device tab's and the print dialog's Auto Refill) set it at once with `afc_runout`, show each chain of runout lanes with what it holds, warn when a runout lane is empty or holds another material (`family`) or color than the lanes in `same`, and grey out a choice that would loop back. A tray with a runout lane has a mark. AMS filament backup (`auto_switch_filament`) asks the agent to link each print's lanes to their matching spools as it sends the print. | none |
| `afc_units` (each unit's `name`, `type`, `seconds`, `measured`), `afc_lanes` `tools`, `spool_id`, `nozzle_temp`, `bed_temp`, `online` | The suggested spool layout of a printer with several toolheads (`AFCLayoutDialog`, [afc-spool-layout.md](afc-spool-layout.md)) leaves out the lanes of a unit that is not connected (`online` false: a BridgeBox or ACE unit set up but unplugged), ranks the units by the seconds a lane change takes on each, after the printer's Preferred units, and Sync layout to AFC sends `afc_layout` with the lanes the spools went to. | `afc_unit_order` (order only) |
| `stg_text` | The printer's own words for the stage in `stg_cur` (what AFC loads into which toolhead, the temperature a heater waits for), shown under the print's progress bar in place of the stage's Bambu name; empty shows that name. | none |
| `agent_message` (`text`, `type`) | The Device tab shows it in the task panel's error line while no device error does. Clear sends `clear_agent_message`. | none |
| `ipcam.file` with `local` `moonraker` and `url` | The Device tab's Storage page lists the printer's files from Moonraker at `url`: G-code files as models, with their thumbnails, print time and weight, and moonraker-timelapse videos as timelapses. Print opens a G-code file OrcaSlicer sliced in the print dialog, where its filaments can go to other trays, and starts any other file as it is. | none |
| `agent_log` (`name`, `file`, `lines`, `problems`) | The Device tab's Assistant page shows the agent's log: the errors and warnings since the last Clear, newest first with a repeat count, and the log's last lines, colored by level. Clear sends `clear_agent_log`. Download saves the whole log from the printer's Moonraker files at `file`, with the access code as its API key. | none |
| `afc_version` (`installed`, `latest` by branch, `newer`, `url`, `units`, `lanes`) | The Device tab's Update page shows the AFC version installed beside the newest on each branch of AFC's repository, the new version dot when one is newer, how many units and lanes AFC runs, and a button to the repository's page at `url`. A printer agent's units report no Bambu AMS firmware, so the AMS rows there come from `afc_devices`. | none |
| `afc_devices` (each device's `id`, `kind`, `icon`, `title`, `model`, `link`, `units`, `address`, `version`, `latest`, `newer`, `updatable`, `ready`, `resume`, `state`, `message`, `progress`) | The Device tab's Update page lists what the agent updates besides itself under the AFC row, one row each with its picture: for AFC each BridgeBox, the AMS units on it indented under it, each BridgeBox display, and each USB BoxTurtle. A row shows the firmware installed beside the newest out, the new version dot when that is newer, and the agent's words on an update with its percent while it runs. Update asks first, then sends `afc_device_update` with the device's `id`; it is grayed out unless the agent can update the device now (`ready`) and the printer is connected. | none |
| `afc_installer` (`available`, `why`, `update`, `git`, `branch`, `running`, `mode`) | The Update page's AFC row shows Run updater and Run installer when the agent can run AFC's update and install scripts on the printer, grayed out while the printer prints or is not connected, and with `why` as the tip when the agent cannot run them there. Where `update` is false, as on a Snapmaker U1, whose AFC runs only its installer and that only for AFC's configs, neither the row nor Choose branch offers the updater. Run asks first, then opens `AgentInstallerDialog` and sends `afc_installer` with `action` `start` and the `mode`; the button of the script that runs reads Show and opens the window again. Choose branch, shown when the push carries `git`, asks for a branch, starting from `branch`, and which of the two scripts runs on it, then starts that script the same way with the `branch`, the scripts' `-b`. Where `git` is true the script switches AFC's checkout to that branch first. Where it is false, AFC's folder is a copy that keeps no branch of its own, so the script runs on the files the copy holds and only shows the branch in its menu; AFC passes `main`, the scripts' own default, unless the window names another, and `branch` says the same. A branch name holds only letters, digits, `.`, `_`, `-` and `/`, which the dialog, the agent and AFC each check, so it can neither read as an option of the scripts nor end the G-code line that carries it. While the window is open it renews `action` `watch`, and the agent sends `afc_installer` messages with `installer` while a watch lasts: the script's terminal screen as runs of text with a color and, where the script set one, a background, which the window draws as a terminal grid in the code font; the answers its prompt takes (`choices`); the session's state (`running`, `result`, `exit_code`, `ended`, `away`, `error`); and a `hint`, `password` while the prompt reads a password and `sudo` once a step needed sudo's. A choice or a typed answer sends `answer` with `text`, which reaches the script followed by Enter, except at a password prompt: answers travel as G-code, which Moonraker keeps in its console history, so neither the window nor the agent sends one there. The screen's `password` is true while the agent takes a password instead, as AFC says the script's terminal waits on input it does not echo; the window then opens a box that hides what is typed, once for each prompt and again from Enter password, and sends `password` with `text`, which the agent posts to AFC's `afc/installer_password` endpoint rather than as G-code, and which `publish_json` would log, so `command_agent_installer_password` logs the command with the password blanked. Without `password`, the hint says to run that step over SSH. Stop sends `stop`. Closing the window leaves the script running. | none |
| `device.airduct` with `agent_fans`, a part's `name` and `auto` | The new protocol's air duct, read from an old-protocol push too. With `agent_fans` the parts are the printer's fans with no modes: the fan popup lists each under its `name` (the Bambu name for its id when empty) with its speed from `state`, and a fan with `auto` shows as Auto with that speed and no controls. A speed change sends `M106 P<id> S<0-255>` as G-code, which the agent turns into the printer's command for that fan. | none |
| `ams.ht_ams_bit`, `ams.ht_tray_bit` | Where an AMS HT's bit sits in `ams_exist_bits` and in the tray bits, Bambu's 4 and 16 when absent. The tray bits are read as 64 bits, so an agent can report more units and trays than Bambu's 32-bit layout holds and move the AMS HT bits past them. A printer agent's `pushall` request carries `tray_tool` and `tray_bits64`, so the agent knows the build reads its trays this way. | none |

The spool check compares each filament's weight in the sliced plate with what its tray's spool, and its
refill group, has left. The `afc_*` options are written into the G-code config block only when
`afc_enabled` is ticked.

A lane's filament id reaches OrcaSlicer from AFC as the tray's `tray_info_idx`, and picks the preset that
carries it. AFC reads it from the Spoolman filament's `orca_filament_id` field, or keeps the one
`SET_FILAMENT_INFO FILAMENT_ID=` set. With Match and save filament IDs on in the AFC plugin's settings
(off by default) the plugin also works out an id for a spool without one from its vendor and filament
name, saves it in that Spoolman field, and sends the preset picked in the tray popup to AFC as the lane's
id. Off, an id AFC already holds still picks its preset, and the plugin saves nothing.

Bambu's filament limits are its firmware's, so a printer agent's printer is not held to them: the print
dialog sends a project with as many filaments as it holds (64), where a Bambu printer takes 16, 20 or 32,
and a filament sync that merges into the project's filaments adds up to 64 instead of 16.
The send dialogs take a name of the form `folder/name` for such a printer, and the agent stores the file in
that folder of its storage.

The Storage page keeps one implementation for both kinds of printer: `PrinterFileSystem` speaks a Bambu
printer's file protocol, and for a Moonraker printer `MoonrakerFileTunnel` answers that protocol from
Moonraker's HTTP file API in place of the Bambu library's tunnel. The printer's access code is the API
key it sends. For Print, the tunnel reads the filaments a G-code file prints from the settings block and
filament use OrcaSlicer writes at the end of a Klipper file, and the print dialog shows them as one plate
on one nozzle, the way it shows a Bambu printer's stored 3MF. The dialog's tray mapping reaches the agent
in `start_sdcard_print`, with `dst_file` naming the stored file.

The registry rejects conflicting agent IDs. This matters for Python plugins because an agent ID is the
stable identity used by presets and device ownership; two enabled plugin capabilities must not claim
the same ID.

## Message and command flow

There are two low-level message paths:

- `send_message()` publishes a command through the printer's cloud relay;
- `send_message_to_printer()` sends a command directly to the printer over the LAN path.

Both paths accept a JSON string, quality-of-service and flag values, and return the existing network
status code domain. The agent owns the conversion from that JSON contract to its native transport.

The typed `command_*` methods are the application-facing convenience layer. The five generic defaults
currently implemented by `IPrinterAgent` construct the existing JSON dialect and route through the
same message path:

| Method | Default operation |
| --- | --- |
| `command_xyz_abs()` | Send `G90` for absolute positioning |
| `command_auto_leveling()` | Send `G29` for bed leveling |
| `command_go_home()` | Use the supported homing operation or send `G28` |
| `command_set_bed()` | Use the supported bed control or send `M140` |
| `command_set_nozzle()` | Send `M104` for nozzle temperature |

These are compatibility defaults for common printer workflows, not a guarantee that every firmware
implements every command identically. An agent can override a method when its protocol needs another
operation. For example, a Klipper configuration may use `BED_MESH_CALIBRATE` instead of `G29`.

The remaining common command methods default to `ORCA_NETWORK_ERR_CMD_NOT_SUPPORTED` because their
existing behavior is vendor-specific or has no portable implementation:

- AMS RFID refresh;
- AMS calibration;
- AMS tray selection;
- camera start;
- axis control.

The methods remain on the common interface so an agent that supports them can override them explicitly.
`sequence_id` remains part of the command contract because `DeviceManager` creates and tracks it as
the command ID.

## Device ownership and stale responses

Printer-agent ownership is represented by `printer_agent_id` on device records and `MachineObject`
instances. The active agent ID is attached when a device is discovered, returned by a cloud list, or
reused after a preset switch. Local-machine configuration also persists the agent ID so a saved LAN
device is not silently reused by an unrelated agent.

Cloud printer-list responses carry three pieces of request context added by `NetworkAgent`:

```text
provider   cloud provider used for the request
agent_id   active printer agent when the request was made
generation machine-list generation when the request was made
```

`DeviceManager` accepts the response only when those values still match the current provider, active
agent, and generation. This prevents a slow response from the previous preset or provider from
repopulating the current device list.

The provider mapping is currently selected by `GUI_App`: the Bambu agent maps to the Bambu cloud
provider and other agents map to the Orca cloud provider. The generation check protects that existing
selection from races; it does not make cloud-provider ownership intrinsic to an agent. Cloud-printer
ownership and the broader Orca cloud services are therefore still separate architectural concerns.

## Multi-device with a printer agent

The Multi-device tab lists cloud printers and, when the live agent is not Bambu's, that agent's LAN
printers (`DeviceManager::get_multi_device_machine_list()`). An agent connects to one printer through
`connect_printer()`, so the others must reach `DeviceManager` some other way: the AFC agent watches
every AFC printer preset's printer while Multi-device management is on (the plugin reads it from
`app_info()["multi_device"]`), and `GUI_App::add_afc_preset_printers()` gives each one a LAN device
record with the preset's access code so its messages are accepted. The agent announces each watched
printer, reports it connected or lost with `local_connect`, and pushes its state under its own
`dev_id`. A lost report for a printer other than the selected one marks it offline without ending
the selection.

A Multi-device send picks one set of trays for every printer, which means nothing on a printer whose
trays are its own lanes. A non-Bambu agent's job therefore carries no tray mapping and
`extra_options` `{"lanes":"auto"}`, and the AFC agent matches each filament to that printer's lanes
by material and color.

## Python printer agents

`PrinterAgentPluginCapability` implements `IPrinterAgent` directly. The live capability object is
registered with `NetworkAgentFactory` and handed out as the printer agent when its agent ID is selected.
The plugin receives the selected `ICloudServiceAgent` through `set_cloud_agent()` just like a built-in
printer agent.

Python plugins must implement the core communication and lifecycle methods required by the interface,
including agent metadata, printer connection, discovery callbacks, and the two message-send methods.
Methods that are meaningful only to a particular printer are optional overrides where the C++ base
class provides a default.

All ten `command_*` methods are available in the Python binding and in the trampoline. Their override
status is intentionally optional:

- the five generic commands use the C++ default when Python does not override them;
- the five vendor-specific commands return `NOT_SUPPORTED` unless Python supplies an implementation;
- a Python implementation can replace either behavior for its own protocol.

The Python camera binding exposes HTTP, HTTPS, RTSP, and HTTP-snapshot modes. WebRTC remains a
built-in C++ camera mode, but is not exposed as a Python mode because the current Python capability
does not provide the corresponding cloud signaling-channel contract.

### Device panel capabilities

Agents can advertise `print.support_chamber_temp_display` alongside the numeric `print.chamber_temper`
to display the measured chamber temperature, independently of target-temperature control. The Device
panel also accepts the optional boolean `print.support_external_spool`. A value of false omits the
external spool from the AMS panel; it defaults to true for compatibility with existing agents.
As with other device capabilities, partial status updates retain the last reported value. Real AMS
slots remain available in either case.

An agent whose printer has a chamber heater can make the chamber temperature editable: while it reports the
boolean `print.support_chamber_temp_edit`, the range `print.support_chamber_temp_edit_range`
(`[min, max]`) and the target `print.ctt`, the Device tab sends
`{ "print": { "command": "set_ctt", "ctt_val": <target> } }`, where 0 turns the heater off even when `min`
is higher. The agent reports the boolean as false once the printer no longer has the heater.
`MoonrakerPrinterAgent` reads `min` from the heater's section of Klipper's configuration on connecting,
since Klipper refuses a lower target.

An agent for a printer with heated filament boxes whose target temperature is set directly, such as the
Qidi Box, can report them in the optional `print.filament_box_heaters` array of
`{ "id", "temp", "target", "max" }` objects, one per box, with integer values. The Device tab shows a
temperature control for the first one below the chamber's while it is reported, and sends
`{ "print": { "command": "set_filament_box_temp", "id": <id>, "temp": <target> } }`, where 0 turns the
heater off. `QidiPrinterAgent` reports only the first Qidi Box.

An agent for a printer with several toolheads that are not a Bambu `DevExtderSystem`, such as a Klipper
toolchanger, can report them in the optional `print.toolheads` object, which `DevAgentToolheads` parses
separately from the Bambu extruder system:

- `list` is an array of `{ "id", "temp", "target" }` objects, one per toolhead, with integer values; at
  most `DevAgentToolheads::MAX_TOOLHEADS` are shown;
- `active` is the id of the active toolhead, defaulting to the first listed;
- `switch_state` is a `DevExtderSwitchState` value: 0 idle, 1 busy, 2 switching, 3 the last switch failed.

When toolheads are reported, the Device tab shows a toolhead selector and sends
`{ "print": { "command": "select_extruder", "extruder_index": <id> } }` when the user picks one. The
agent reports `switch_state` as switching while the change runs, then the new `active` toolhead, or
the failed state when the printer refuses the change. The Device tab treats the switch as ended when
`active` changes, switching stops, or the switch fails.

## Camera playback boundary

The camera stream mode describes how a stream is obtained; it does not by itself define ownership of
the wxWidgets view that renders it. `MediaPlayCtrl` selects and tears down the active backend, while
the wx parent owns the child window or renderer. This is important because a web view, native media
control, and frame-based/WebRTC renderer have different wx window-lifetime requirements.

Cloud URL and signaling requests are routed through `NetworkAgent` to the cloud provider selected for
the device. Local URL requests are routed to the active printer agent. The distinction keeps cloud
account services device-scoped while preserving the current one-LAN-agent/one-printer model.

## Compatibility constraints

The printer-agent boundary intentionally preserves several existing application contracts:

- Bambu-shaped JSON is still the shared command representation;
- existing network status codes are reused, with Orca-specific unsupported/capability errors added
  in the Orca-reserved range;
- `MachineObject` remains the shared device-state model;
- preset and local-machine data retain compatibility with the existing agent-selection behavior;
- Python plugins use the existing capability and pybind11 registration system.

The agent abstraction is therefore responsible for containing vendor differences, not for pretending
that all vendor protocols are identical. The planned Orca JSON dialect is the protocol-neutral command
model for the `DeviceManager`/agent boundary. Once it is introduced, Bambu-specific translation remains
inside the Bambu agent and the Orca agent's v1 sink adapter can be removed as a self-contained cleanup.

## Main implementation locations

- [`IPrinterAgent`](../../src/slic3r/Utils/IPrinterAgent.hpp) — printer-agent contract and generic command defaults
- [`ICloudServiceAgent`](../../src/slic3r/Utils/ICloudServiceAgent.hpp) — cloud service and per-device
  cloud camera contract
- [`NetworkAgent`](../../src/slic3r/Utils/NetworkAgent.hpp) — façade and dispatch between active agents
- [`NetworkAgentFactory`](../../src/slic3r/Utils/NetworkAgentFactory.hpp) — built-in and Python agent registry
- [`DeviceManager`](../../src/slic3r/GUI/DeviceCore/DevManager.cpp) — device ownership, filtering, and
  stale-response checks
- [`PrinterAgentPluginCapability`](../../src/slic3r/plugin/pluginTypes/printerAgent/PrinterAgentPluginCapability.cpp)
  — Python bindings
- [`MediaPlayCtrl`](../../src/slic3r/GUI/MediaPlayCtrl.cpp) — camera backend selection and playback lifecycle
