# AFC plugin for OrcaSlicer 2.5

Adds an **AFC** tab to OrcaSlicer's top bar showing what
[AFC](https://github.com/ArmoredTurtle/AFC-Klipper-Add-On) reports from the
printer: every unit and lane, their spools, and the unit dryers. From the tab
you can:

- edit a lane's color, material, weight, temperatures, T number and Spoolman spool;
- pick each lane's runout lane (AFC's infinite spool) on the **Infinite spool**
  sheet, which shows the chains they make and warns about a runout lane that is
  empty or holds another material or color;
- load, unload and eject a lane (only while the printer is idle);
- start and stop drying on an ACE, ACE 2 Pro, AMS 2 Pro or AMS HT;
- see each spool's flow K, which AFC autocal saves in Spoolman;
- turn the plugin's own switches on and off on the **Settings** sheet, for every
  AFC printer: **Suggest AFC's settings** (on by default), the notifications
  that offer the settings AFC needs, preheating on a toolchanger and Klipper's
  motion limits, and **Match and save filament IDs** (off by default, see
  [Printer agent](#printer-agent)). Each starts from the AFC build's printer
  setting of the same name in your printer presets, where you had one. In
  official OrcaSlicer the sheet also has **Check spools and toolheads before
  printing** (on by default, see [Printer agent](#printer-agent)).
- in official OrcaSlicer, whose Device tab has no Storage, Assistant or Update
  page for a plugin's printer, use the **Files**, **Log** and **Updates**
  sheets instead. **Files** lists the printer's G-code files, newest first with
  the slicer's time, the filament's weight and a thumbnail, and its timelapses
  with their previews, to print, download or delete. Print starts a file as
  Fluidd and Mainsail do, on the lanes its T numbers name now. **Log** shows
  AFC's errors and warnings since the last Clear and AFC.log's last lines, with
  Clear and Download. **Updates** shows AFC's version beside the newest on
  GitHub, runs AFC's updater or installer in a window, and lists the firmware
  of its BridgeBoxes, AMS units, displays and BoxTurtles with Update. Log and
  Updates come from the printer agent, so they show while OrcaSlicer is
  connected to the printer through it.

It talks to Moonraker over HTTP. A lane move that outlasts a web proxy's wait
(nginx in front of Moonraker gives up after 60 s) keeps running on the printer
and is not reported as an error.

The plugin also has an **AFC G-code** step that fits each exported or uploaded
Klipper file to AFC:

- a change between two lanes that feed one toolhead gets `PURGE_LENGTH=<mm>` on
  its `T` line, so AFC's poop purges the flushing volume from the project's
  flush volume table (the prime tower only primes when "single extruder
  multi-material" is off). The first lane a toolhead loads and a switch to a
  toolhead that already holds its filament get none. In the AFC build of
  OrcaSlicer, with "Purge in prime tower" on and a "Toolhead each lane feeds" list,
  the prime tower flushes the lane changes of its own tool changes instead,
  from the toolhead each tray reported at filament sync, and those get no
  `PURGE_LENGTH` unless the print dialog's mapping changed them. A Snapmaker U1
  forms a tip on the filament it unloads instead of cutting it, so on a U1
  both purge a fifth of the table's volume, which is made for a printer that cuts;
- the AFC build of OrcaSlicer notes before each `T` line how far the file
  retracted the filament it leaves and how far it will unretract the one it
  changes to. For an AFC that evens that out (it reports
  `toolchange_retraction`), the `T` line gets both as
  `RETRACT=<mm> UNRETRACT=<mm>`: a lane AFC loads to the nozzle tip is pulled
  back by what the file is about to unretract, and a lane that waited in its
  toolhead is pushed out by what the file will not. For any other AFC the `T`
  lines stay as any slicer writes them;
- a lane whose Spoolman spool has a saved flow K prints with it:
  `SET_PRESSURE_ADVANCE ADVANCE=<k>` after its `T` line, and the file's own PA
  lines for it take that K (filaments with adaptive pressure advance keep theirs);
- on a Snapmaker U1 with **Support air filtration** on in the printer settings
  and its top cover on (the U1 reports it), the top cover's filter and exhaust
  fan start with the print: a
  `SET_PURIFIER_MODE` line after `PRINT_START`, picked the way Snapmaker's
  OrcaSlicer picks it. A plate with a filament that softens at 50 °C or below
  (PLA) gets strong cooling, one at 70 °C or below (PETG) light cooling, and
  anything else (ABS, ASA, PC) keep warm. The softening temperature is the
  filament's **Softening temperature** setting. Keep warm aims for 45 °C; with
  **Support controlling chamber temperature** on, it aims for the highest
  chamber temperature those filaments ask for instead. A plate with ABS, ASA or
  a nylon (PA, PPA, their blends and fills) always runs the filter: keep warm
  runs it anyway, and beside a cooling mode the plugin turns the filter fan on
  too, while the purifier keeps handling the exhaust. A plate of only PLA and
  PETG runs no filter. A start G-code that already sets the mode keeps its own,
  and a U1 that does not answer or reports no cover gets none;
- a Snapmaker U1 file loses the `M191` and `M141` lines OrcaSlicer writes for a
  filament's chamber temperature, since the U1 answers them with "Unknown
  command". The U1 holds the chamber with the top cover's mode and waits for it
  with `WAIT_CHAMBER_TEMP` in Snapmaker's U1 start G-code.

It reads AFC from the printer for which toolhead each T number feeds and its
spool's K. A printer without AFC, or one that does not answer, gets its file as
it was sliced: nothing above is added or dropped. Other G-code flavors are left
as they are. In the AFC build of OrcaSlicer, the printer settings' **AFC** box
decides instead: a ticked printer gets AFC's purges even while it is off, and an
unticked one is left alone without being asked.

## Install

1. Get `orca_afc.whl` from the **AFC plugin** workflow's artifacts, or build it
   yourself with `python3 afc-plugin/build_wheel.py` (it lands in `afc-plugin/dist/`).
2. In OrcaSlicer, open **File > Plugins** and choose **Install plugin**, then pick
   `orca_afc.whl`.
3. Turn the AFC plugin on if it is not on already. OrcaSlicer asks once whether it may
   start a thread, reach GitHub and each AFC printer, and read the project file
   a print sends; allow it, since the tab reads the printer from that thread and
   the print dialog sends prints through the plugin. A printer set up for AFC
   after OrcaSlicer started is asked about at its first use, and at the next start
   with the others.

Installing a newer `orca_afc.whl` replaces the old one. Keep the file name as it
is: OrcaSlicer names the plugin after the file.

The AFC build of OrcaSlicer ships the plugin and installs it at its first start,
and again when a newer build ships a newer plugin. A newer `orca_afc.whl`
installed by hand stays until the build ships one newer still.

To turn on the G-code step, switch OrcaSlicer to Advanced mode, open the process
settings, **Others**, and pick **AFC G-code** under **Slicing Pipeline Plugin**.
It runs on **Export G-code** and on uploads to the printer (not on the preview).
In the AFC build of OrcaSlicer it runs for every printer with the **AFC** box
ticked (printer settings, **Basic information**, **Advanced**), without picking
it. OrcaSlicer ticks the box itself when a Klipper printer answers with AFC, once
per printer preset; untick it if AFC is removed from the printer.

## Printer agent

The plugin is also a printer agent, **AFC (Klipper)**, for OrcaSlicer's Device
tab, filament sync and print dialog. To use it:

1. In **Preferences**, **Developer**, turn on **Use printer agents instead of
   print hosts**.
2. In the printer settings (Advanced mode), **Basic information**, **Advanced**,
   set **Printer Agent** to **AFC (Klipper)**. The printer's connection settings
   still give its address and API key. The Device tab and the print dialog name
   the printer after this printer preset (Moonraker's host name when no preset
   prints to it).
3. If the printer was used before with another agent (Snapmaker, Moonraker) and
   the Device tab shows no printer after the switch, restart OrcaSlicer once:
   the printer moves to the AFC agent then. One that was on the Moonraker agent
   without an API key needs a step before the switch: with the Moonraker agent
   still selected, open the Device tab's printer list (click the printer's name
   at the top), hover over the printer and click the unlink icon at the end of
   its row. Then switch the agent and restart OrcaSlicer: until the restart, no
   agent can use the printer.

In the AFC build of OrcaSlicer, a printer with the **AFC** box ticked uses this
agent without either step, unless another agent is picked for it.

Then:

- The **Device** tab shows the printer, with AFC's lanes as its AMS trays: one
  tray per T number, four to a unit (the first unit holds T0 to T3). The AFC
  build of OrcaSlicer shows each AFC unit as its own AMS instead, four lanes to
  one, and a unit of one lane (a Bambu AMS HT) or each tool of a toolchanger as
  an AMS HT. Each unit is labeled with its AFC name (a unit of more
  than four lanes is numbered, Turtle_1-1 and Turtle_1-2), and a toolchanger's tool
  with its extruder's name, in the print dialog's tray list and the drying popup. A lane that also holds a print's T number (AFC maps a print's
  filaments onto lanes that way) is still one tray, under its own T number. A Bambu AMS Lite
  (`ams_model: lite`) of four lanes is drawn as an AMS Lite. A unit with a dryer (ACE, Bambu AMS 2 Pro or AMS HT) shows its
  humidity and temperature; clicking the humidity opens OrcaSlicer's drying
  popup, which starts and stops the unit's dryer (AFC_ACE_DRY or
  AFC_BAMBU_HEATER_START). The popup allows the AMS 2 Pro's 65 °C; a unit that
  dries cooler (an ACE's 55 °C) dries at its most. A unit that is not
  connected cannot start; in the AFC build the popup says so. AFC units that would need
  more than sixteen AMS, or more than 64 lanes in all, are shown by T number. Other
  builds of OrcaSlicer read Bambu's 32-bit tray masks: they show T0 to T30, and
  by T number AFC units that would need more than seven AMS, more than five
  beside AMS HT units, more than four AMS HT beside five AMS, or more than eight
  AMS HT.
  The AFC build also shows the chamber's temperature when Klipper has a
  heater_generic, temperature_sensor or temperature_fan named with chamber,
  cavity, enclosure or cabinet.
  Each tray shows how full its spool is from AFC's weight (the share of the
  spool's starting weight, 1000 g when Spoolman has none); the AFC build draws
  it on any spool, official OrcaSlicer only in the print dialog's tray list.
  A lane and its runout lanes (AFC's `runout_lane`) are one of OrcaSlicer's
  auto refill groups: **Auto Refill** on the Device tab and the print dialog's
  tip list them. In the AFC build, a tray's popup has **When it runs out** to
  pick its lane's runout lane, a tray with one is marked, and **Auto Refill**
  opens AFC's runout lanes instead: each chain with what it holds, a warning
  for a runout lane that is empty or holds another material or color, and a
  runout lane choice for every lane. Changes there go to the printer at once.
  In the AFC build, AFC's oldest error or warning shows under the print's
  progress until **Clear** (AFC_CLEAR_MESSAGE) or AFC drops it. In official
  OrcaSlicer it shows as a notification, once for each message, whose
  **Clear** link clears it in AFC.
- The sync button next to **Filament** in the Prepare sidebar puts each loaded
  lane in the slot of its T number (slot 1 is T0) with its spool's own preset,
  named like the spool ("Polymaker PolyLite PLA"; "AFC PLA 210C bed 60C" for a
  lane with no Spoolman spool). When there is none, sync makes it as
  "<name> @<printer>", copied from the preset that fits the spool best, with the
  spool's temperatures, density, diameter and pressure advance. A preset sync
  made takes the spool's values again on each sync until you delete the first
  line of its notes. Each slot also keeps its spool's flow K (Spoolman
  `flow_k`), which the slice uses over the preset's. This needs the AFC build of
  OrcaSlicer; official OrcaSlicer 2.5 picks the best fitting existing preset, or
  the generic one of the material.
  A lane AFC holds an OrcaSlicer filament ID for (the `orca_filament_id` field of
  its spool's Spoolman filament, or `SET_FILAMENT_INFO LANE=<lane>
  FILAMENT_ID=<id>`) takes the preset with that ID. With **Match and save
  filament IDs** on in the AFC tab's **Settings** (off by default),
  sync also works the ID out for a spool that has none, from its vendor and
  name, and saves it: on every Spoolman filament that lacks one, as its
  `orca_filament_id`, and the preset picked in a tray's edit popup goes to AFC
  as the lane's ID. An ID an earlier plugin version saved in a Spoolman
  `filament_id` field is copied to `orca_filament_id` as it is.
  In the AFC build, sync also puts the lane load, lane unload and tool swap
  times AFC measured into the printer's load, unload and tool change times, so
  the time estimate counts the printer's own changes. They are the median of
  the last 25 changes AFC.log and Moonraker's `afc_stats` name, sent once three
  of a kind are known; **Change times from AFC** in the printer settings' AFC
  group turns this off.
- On the Device tab, a tray's edit popup lists the printer's presets and sets
  the lane's color and material, which the tray shows at once; the preset picked there is what sync uses
  until the lane gets another spool. Where AFC has `SET_FILAMENT_INFO`, a lane
  without a Spoolman spool also takes the preset's vendor and filament name
  ("Polymaker", "PolyLite PLA"), so AFC's other screens show the spool by name
  and AFC keeps it through a restart. In the AFC build of OrcaSlicer the popup
  also has the spool's Factor K, saved as its Spoolman `flow_k`. A lane
  without a Spoolman spool keeps its K in the plugin until OrcaSlicer closes,
  and sync and prints use it as they would a spool's. A tray's refresh button reads the spool's
  tag again with AFC_RFID_SCAN, which runs the scan of the reader that covers
  the lane, whatever its unit; a lane with no reader says so. A Bambu AMS pulls
  the spool in, reads its tag and measures it, as on an insert. A read that
  pulls the spool past its reader doesn't run on the lane in a toolhead. The lane in the active
  toolhead shows its filament path to the extruder, as a Bambu printer's loaded
  tray does; in the AFC build, a lane in a docked tool shows its road out of
  the unit in its color. Official OrcaSlicer 2.5 then refuses the refresh buttons while a
  lane is loaded, as on a Bambu printer; the AFC build does not. **Load** and
  **Unload** run AFC's CHANGE_TOOL and TOOL_UNLOAD. In the AFC build, the unit
  on screen shows its own toolhead: loaded, with the lane's path to it, when
  one of its lanes is in it, whichever toolhead is on the shuttle. **Unload**
  is available then and unloads that lane; AFC switches to its toolhead first
  when it is docked. **Load** loads the slot picked in the unit on screen. The lamp switches the printer's lights:
  Klipper `led`, `neopixel`, `dotstar`, `pca9533`, `pca9632` and `output_pin`
  objects named with main, chamber, cavity, case, cabinet, enclosure, light or
  lamp (`[led main_led]`, `[output_pin caselight]`, the Snapmaker U1's
  `[led cavity_led]`), full white on or off.
- A filament switch (`[AFC_BridgeBox_switch <name>]`: units plumbed into its
  two inlets, an AFC extruder behind each of its two outlets) is read with
  AFC's lanes. The AFC build of OrcaSlicer shows it on the Device tab with the
  units of each inlet, the outlet an inlet exits at, the lane loaded through it
  and the toolhead behind each outlet. **Load** loads a lane behind the switch
  into the toolhead chosen for it: when the lane is on the switch's other
  extruder, `AFC_BRIDGEBOX_SWITCH_ASSIGN LANE=<lane> EXTRUDER=<extruder> UNLOAD=1`
  runs before CHANGE_TOOL. A print file carries the toolhead of each lane
  behind a switch: one `AFC_BRIDGEBOX_SWITCH_ASSIGN TOOL=T<n> EXTRUDER=<extruder> UNLOAD=1`
  line per T number before its first command, for the toolhead that filament
  was sliced for. With "Move lanes between tools by layer", a file can move a
  lane to the switch's other toolhead and back during the print: the
  `; AFC_SWITCH_MOVE T<n> TOOLHEAD=<toolhead>` line the AFC build writes before
  such a `T` line gets the same `AFC_BRIDGEBOX_SWITCH_ASSIGN` line after it,
  for that toolhead, which unloads the lane from the one it leaves, and the
  `T` line then loads it in the new one. AFC puts a lane such a line moved
  back on its unit's own extruder once the print is over and the lane is out
  of its toolhead. An
  inlet holds one lane at a time, so a lane another one
  took out of its toolhead loads again when it next prints: back in a toolhead
  that last printed it, its `T` line gets the file's prime volume as
  `PURGE_LENGTH`, on the prime tower too, so AFC purges its least and not its
  default length. The suggested spool layout of the
  AFC build reads each lane's switch, inlet and reachable toolheads, and
  prints two filaments of one unit through a nozzle each when the flushes
  that skips take longer than the tool changes it adds.
- The Device tab's fan popup shows every Klipper fan by its name in the AFC
  build: the part fan (`[fan]`, as Parts) and each `[fan_generic]`, which the
  popup sets (M106 and SET_FAN_SPEED), and the `[heater_fan]`,
  `[controller_fan]` and `[temperature_fan]` fans Klipper runs itself, shown as
  Auto with their speed. The speed popup's Silent, Standard, Sport and
  Ludicrous set Klipper's speed factor to 50, 100, 124 and 166% (M220), and
  the speed button shows the factor.
- The Device tab's camera plays the first enabled webcam Moonraker lists (from
  `moonraker.conf` or Fluidd's and Mainsail's settings): an MJPEG stream
  (`mjpegstreamer`, `mjpegstreamer-adaptive`), else the webcam's snapshot,
  refreshed several times a second (WebRTC cameras such as camera-streamer).
  A relative webcam address is opened on the printer's web server, its address
  without Moonraker's port 7125. A webcam named for the nozzle or tool alignment
  (nozzle, tool, align, calib, ktamv or offset in its name) plays only when no
  other is set up.
- In the AFC build, the Device tab's **Storage** page lists the printer's G-code
  files under **Model**, with their thumbnails, print time and weight, and the
  moonraker-timelapse videos under **Timelapse**. Files download and delete there.
  **Print** on a G-code file OrcaSlicer sliced opens the print dialog with the
  file's filaments, so they can go to other trays: the agent renumbers the file
  for the trays picked, writes it back over the stored file when that changes it
  (never while the printer is printing) and starts it. The file keeps a
  `; AFC filament tools = 4,0` line saying which T number prints each filament,
  so it can be renumbered again. Any other G-code file starts as it is, after
  asking.
- In the AFC build, the Device tab's **Assistant** page shows `AFC.log`: the
  errors and warnings AFC logged since the last **Clear**, newest first, with a
  count for one that repeats, and the log's last lines, colored by level (debug
  lines behind a switch). **Clear** empties AFC's message queue and hides the
  errors and warnings logged so far; the mark is kept in Moonraker's database
  (namespace `orca_afc`), so it holds on every computer. **Download AFC.log**
  saves the whole log from the printer. The log is read where the printer's
  Moonraker keeps it (beside `klippy.log`, or in `klippylogs/` on a Snapmaker
  U1). A new error or warning tags the page.
- In the AFC build, the Device tab's **Update** page shows the printer preset's
  picture (and its name, for a printer of no known model), the AFC version
  installed, the newest on Armored Turtle's `main` and `DEV` branches on GitHub
  (read every 6 hours, and again each time the page opens, at most once a
  minute), with the new version dot when one is newer, how many
  units and lanes AFC runs, and a **View on GitHub** button. AFC's units get no
  empty AMS rows there.
- On a printer with Bambu AMS units, the **Update** page also lists each
  BridgeBox (which units are on it, and WiFi or USB when their status says),
  the AMS units under it, and each BridgeBox display that left its address with
  the printer. Each row shows the firmware installed and the newest out: a BridgeBox's and a
  display's from AFC-Klipper-Add-On's `BridgeBox` branch on GitHub (read every 6
  hours and as the page opens), an AMS unit's from AFC's AMS updater. **Update** asks first, then
  writes the newest. A BridgeBox gets the image for the chip it reports,
  `signed_s3.bin` for an ESP32-S3 or `signed_c3.bin` for an ESP32-C3; the image
  and its manifest are checked against each other, copied to `bridgebox/` in
  the printer's config folder and sent to
  the bridge with `AFC_BAMBU_FLASH`; an AMS unit runs `AFC_BAMBU_FIRMWARE` with
  `CONFIRM=1`, or finishes an update that stopped; a display gets its image
  straight from OrcaSlicer at its address, after OrcaSlicer asks once whether it
  may reach it. The row says the part is restarting on the new version, then
  that it runs it once the printer reports it. Nothing updates while the
  printer prints or while another update runs. A display keeps its address and version in Moonraker's database
  (namespace `bridgebox_display`) and rewrites them every 10 minutes; one that
  stops for half an hour leaves the page. A BridgeBox that does not report its
  chip gets no newest version or **Update**.
- On a printer with a USB BoxTurtle (`AFC_BoxTurtleUSB`), the **Update** page
  lists each one with the firmware its board runs and the newest on
  AFC-Klipper-Add-On's `BridgeBox-turtle` branch, read from the image's
  manifest every 6 hours and as the page opens. **Update** asks first, checks the image against its
  manifest, copies both to `boxturtle/` in the printer's config folder and runs
  `AFC_TURTLE_FLASH`, which restarts the board into its USB bootloader, writes
  the image with Katapult's `flashtool.py` and waits for the board to report the
  new version; the row shows AFC's progress while it runs. A board left in its
  bootloader shows **Update** to finish it. The row has no **Update** when the
  BoxTurtle is reached through a BridgeHub, when Katapult's flashtool is not on
  the printer, or when the newest image speaks another protocol than the
  printer's AFC, which then needs updating first.
- When AFC can run its own installer for a panel (its `AFC_installer` object,
  on a printer whose Klipper does not run as root), the **Update** page's AFC
  row also has **Run updater** and **Run installer**. Each opens a window on
  AFC's `update-afc.sh` or `install-afc.sh`, which runs on the printer on the
  branch AFC's checkout is on: the script's screen as a terminal shows it,
  read from `AFC_installer.log` beside `AFC.log` every half second, its menu's
  choices and its yes or no questions as buttons, and a box for any other
  answer. The answers go to `AFC_INSTALLER_ANSWER`, as hex, since G-code drops
  what follows a `;` or `#`. The script has no terminal it could ask a password
  on, so a step that needs `sudo` with a password fails, and the window says
  so. A password prompt that reads the script's input, as `su` does on a
  Snapmaker U1 to restart Klipper, shows on the screen, and the window offers a
  password box while AFC says the script's terminal is not echoing (its
  `asks_password`). The password goes in a POST to AFC's
  `afc/installer_password` endpoint, never as G-code, which Moonraker keeps in
  its console history, and AFC types it into the script only while the terminal
  is not echoing, so it shows neither on the screen nor in `AFC_installer.log`.
  An AFC without the endpoint gets no box, and the window says to finish that
  step over SSH. When the script restarts Klipper to apply its changes, the window keeps
  its last screen and says Klipper restarted. A window closed while the script
  runs leaves it running, and the row's **Show updater** or **Show installer**
  opens it again; **Stop** interrupts it as Ctrl+C does. Neither starts while
  the printer prints. **Choose branch** asks for a branch and starts either
  script on it (`AFC_INSTALLER ... BRANCH=`, the scripts' `-b`), which switches
  AFC's checkout to that branch first; the box starts on the branch the checkout
  is on. Where AFC's folder is a copy without git, as on a Snapmaker U1, the
  script runs on the files the copy holds and only shows the branch, `main`
  unless one is chosen. On a Snapmaker U1, AFC runs only the installer, which
  changes AFC's configs and leaves Klipper's modules alone, so the row has no
  **Run updater** there (`AFC_installer`'s `update` is false).
- **Print** opens OrcaSlicer's print dialog, where each filament gets a tray, so a
  lane. The agent renumbers the file's tool changes to those T numbers, adds the
  lane-change purges, spool flow K and U1 top cover mode the AFC G-code step adds
  (and drops a U1's chamber lines), uploads the file to Moonraker and starts it.
  On a Snapmaker U1, the dialog's bed leveling, flow calibration and timelapse
  switches go into the file, and the print starts the way Snapmaker's own app
  starts it (`SDCARD_PRINT_FILE_WITH_PARAMETERS` with each T number's toolhead
  and grams), so the U1 knows which toolheads print and its flow calibration
  runs on them. A lane behind a filament switch is listed on the toolhead the
  file's switch lines start it on. A U1 firmware without that command gets the plain start. On a printer running moonraker-timelapse (its
  Moonraker component and its `TIMELAPSE_TAKE_FRAME` macro), the dialog's
  **Timelapse** switch turns moonraker-timelapse on or off for the print, and a
  file whose printer preset has no Time lapse G-code takes a frame before each
  `;LAYER_CHANGE`. **Upload** leaves moonraker-timelapse as it is.
  In the AFC build, a printer whose `PRINT_START` macro has a `variable_resonance_check`
  gets a **Resonance Check** switch too: with it on, the agent adds
  `RESONANCE_CHECK=<toolheads>` (such as `RESONANCE_CHECK=0,4`, the toolheads the file
  prints with) to the file's `PRINT_START`, which measures them. In the AFC
  build the dialog warns when a spool (with its runout lanes) has less filament left than the print uses, when the
  file prints with more toolheads than Klipper's config has, and when a
  toolhead's `nozzle_diameter` differs from the preset's; **Check spools before
  printing** and **Check toolheads before printing** turn these off. Official
  OrcaSlicer's dialog has none of these checks, so there the agent makes them
  when it gets the print, together with a wet spool in a unit more humid than
  its material prints well at, a spool printed more than 15 °C off its own
  temperature (and outside its preset's range), a carbon or glass filled
  filament on a nozzle Printer Parts calls brass or stainless, and a plate
  sliced with another printer preset than the printer's own. When any of them
  warns it asks **Print anyway?**; **No** cancels the print before anything is
  uploaded. **Check spools and toolheads before printing** on the AFC tab's
  **Settings** turns this off. In the AFC build of OrcaSlicer the dialog also has
  **Upload**, which does the same without starting the print. **Send** in the menu
  next to **Print plate** uploads the file as sliced, with no tray choice.
- With **AMS filament backup** on (the Device tab's AMS settings, or **Back up
  each print with matching spools** on the AFC tab's **Infinite spool** sheet;
  on by default and kept in Moonraker's database), **Print** and **Upload** give
  each lane the print uses a runout lane: the loaded lanes with the same
  material and color (closer than 60 in RGB) are chained, the print's own
  lanes first, then the emptiest spare. A runout lane picked by hand stays, and
  one the agent picked comes off at the next print once the spools no longer
  match. A print started from Fluidd or Mainsail has only the runout lanes
  picked by hand. In the AFC build, the print dialog's spool check counts those
  spares too.

Without the agent, OrcaSlicer's own Moonraker agent also syncs AFC's lanes by T
number, with generic presets only.

## Printer address

The tab and the G-code step use the selected printer's connection settings: **host type** Octo/Klipper
(or Moonraker), the **hostname or IP** and the **API key** if Moonraker needs one.
That is the same address OrcaSlicer uploads to, so a printer that already uploads
works as it is.

To point them somewhere else, set the config of the AFC tab or of AFC G-code in the
Plugins dialog (each has its own):

```json
{ "printer_url": "http://192.168.1.20:7125", "api_key": "" }
```

`printer_url` wins over the printer's connection settings when it is set.

## Development

```sh
python3 -m unittest discover -s afc-plugin/tests   # standard library only
python3 afc-plugin/build_wheel.py
```

The tests run the plugin against a stand-in for OrcaSlicer's `orca` module and a
fake Moonraker on localhost. To look at the page in a browser without OrcaSlicer,
open `orca_afc/web/index.html?mock=1`; `afc-mock.js` answers with made-up lanes.

| File | What it does |
| --- | --- |
| `orca_afc/protocol.py` | Reads AFC's answers and builds every G-code line the tab sends |
| `orca_afc/moonraker.py` | The Moonraker HTTP client |
| `orca_afc/manager.py` | Reads AFC (webhook first, Klipper objects as fallback) and runs the tab's commands |
| `orca_afc/page.py` | The tab itself: the page HTML and its messages |
| `orca_afc/gcode.py` | The G-code rewrite: T numbers, lane-change purges, spool PA, U1 top cover |
| `orca_afc/postprocess.py` | The AFC G-code step OrcaSlicer runs on exported files |
| `orca_afc/agent.py` | The AFC printer agent: connecting, status pushes, requests and prints |
| `orca_afc/trays.py` | AFC's lanes as OrcaSlicer's AMS trays, and the print dialog's tray choice |
| `orca_afc/presets.py` | Which filament preset fits each lane's spool |
| `orca_afc/printcheck.py` | Official OrcaSlicer's checks of a print before it starts |
| `orca_afc/storage.py` | The Files sheet (official OrcaSlicer): the printer's G-code files and timelapses |
| `orca_afc/board.py` | How the Log and Updates sheets (official OrcaSlicer) reach the printer agent |
| `orca_afc/settings.py` | The plugin's own switches, and which OrcaSlicer build runs it |
| `orca_afc/opc.py` | Reads the filament ids out of OrcaSlicer's packed vendor profiles (`system/<vendor>.opc`) |
| `orca_afc/connection.py` | Which Moonraker to talk to: the printer's settings or the plugin config |
| `orca_afc/worker.py` | The plugin's own threads, where all printer traffic runs |
| `orca_afc/web/` | The page (shared with the Snapmaker build's AFC page) |
| `orca_afc/web/afc-icons.js` | Unit icons from Fluidd's AFC cards (GPL-3.0) and Material Design Icons (Apache-2.0) |
