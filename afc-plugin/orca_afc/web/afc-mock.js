/*
 * Stand-in for the AFC plugin when the page is opened in a plain browser
 * with ?mock=1 and no window.orca. Laid out like a big AFC toolchanger: six
 * toolheads, an ACE 2 Pro, an OpenAMS, a Box Turtle and, through BridgeBox, a
 * Bambu AMS 2 Pro and an AMS HT. Used to work on the page and to screenshot
 * it; inert inside the slicer.
 */
(function () {
  'use strict';
  if (window.orca || !/[?&]mock=1/.test(location.search)) return;

  function lane(name, unit, index, tool, head, color, material, vendor, weight, extra) {
    return Object.assign({
      name: name, unit: unit, unit_type: '', index: index, maps: ['T' + tool], extruder: head ? 'extruder' + head : 'extruder',
      extruder_index: head, color: color, multi_colors: [], material: material, sub_type: '', vendor: vendor,
      filament_name: vendor ? vendor + ' ' + material : '', spool_id: 0, weight: weight, initial_weight: 1000,
      density: 1.24, nozzle_temp: material === 'PETG' ? 240 : material === 'ABS' ? 260 : 215, bed_temp: material === 'PETG' ? 70 : material === 'ABS' ? 90 : 60,
      prep: !!material, load: !!material, runout_lane: '', tool_loaded: false, has_filament: !!material, status: material ? 'Loaded' : 'None', td: '', flow_k: null,
    }, extra || {});
  }

  const afc = {
    present: true, version: '1.2.7', spoolman: true, spoolman_url: 'http://spoolman.local:7912', multiple_mapping: false,
    // A U1 (print_task_config) reports its own print switches; add &u1=1 to see them.
    u1_print: /[?&]u1=1/.test(location.search) ? { bed_level: false, flow_calibrate: true, time_lapse_camera: false } : null,
    current_lane: 'lane1', extruders: ['extruder', 'extruder1', 'extruder2', 'extruder3', 'extruder4', 'extruder5'],
    units: [
      { name: 'Ace2_1', type: 'ACE2', lanes: ['lane0', 'lane1', 'lane2', 'lane3'],
        dryer: { kind: 'ace', model: 'ACE2', online: true, drying: false, rotate: false, max_temp: 70, target: 0, temperature: 24, humidity: 38, remaining_s: 0, duration_s: 0, state: 'stop', note: '' } },
      { name: 'AMS_1', type: 'OpenAMS', lanes: ['lane4', 'lane5', 'lane6', 'lane7'], dryer: null },
      { name: 'Turtle_1', type: 'Box_Turtle', lanes: ['lane8', 'lane9', 'lane10', 'lane11'], dryer: null },
      { name: 'Bambu_AMS_1', type: 'BambuAMS', lanes: ['lane12', 'lane13', 'lane14', 'lane15'],
        dryer: { kind: 'bambu', model: 'ams2', online: true, drying: true, rotate: false, max_temp: 65, target: 65, temperature: 61, humidity: 12, remaining_s: 11520, duration_s: 28800, state: '2', note: '' } },
      { name: 'Bambu_AMS_HT_1', type: 'BambuAMS', lanes: ['lane20'],
        dryer: { kind: 'bambu', model: 'ht', online: true, drying: false, rotate: false, max_temp: 85, target: 0, temperature: 26, humidity: 29, remaining_s: 0, duration_s: 0, state: '0', note: '' } },
      { name: 'Bambu_AMS_2', type: 'BambuAMS', lanes: [], dryer: null },
      { name: 'Tools', type: 'Toolchanger', lanes: [], dryer: null },
    ],
    lanes: [
      lane('lane0', 'Ace2_1', 1, 0, 0, '#F2F2F2', 'PLA', 'Polymaker', 640, { spool_id: 41, flow_k: 0.032, runout_lane: 'lane14' }),
      lane('lane1', 'Ace2_1', 2, 1, 1, '#1D1D1F', 'PLA', 'Elegoo', 996, { tool_loaded: true, status: 'Tooled' }),
      lane('lane2', 'Ace2_1', 3, 2, 2, '#E94B3C', 'PLA', 'Generic', 978, { tool_loaded: true, status: 'Tooled', spool_id: 133 }),
      lane('lane3', 'Ace2_1', 4, 3, 3, '', '', '', 0),
      lane('lane4', 'AMS_1', 1, 4, 4, '#2ECC71', 'PETG', 'Sunlu', 410, { tool_loaded: true, status: 'Tooled' }),
      lane('lane5', 'AMS_1', 2, 5, 4, '#F4D03F', 'PETG', 'Sunlu', 88),
      lane('lane6', 'AMS_1', 3, 6, 4, '#1D1D1F', 'PLA', 'Elegoo', 1000),
      lane('lane7', 'AMS_1', 4, 7, 4, '', '', '', 0),
      lane('lane8', 'Turtle_1', 1, 8, 5, '', '', '', 0),
      lane('lane9', 'Turtle_1', 2, 9, 5, '#D69090', 'PLA', 'Generic', 768, { tool_loaded: true, status: 'Tooled', spool_id: 40, flow_k: 0.028, runout_lane: 'lane10' }),
      lane('lane10', 'Turtle_1', 3, 10, 5, '#8E44AD', 'PLA', 'Overture', 530, { multi_colors: ['#8E44AD', '#2E86DE', '#16A085'] }),
      lane('lane11', 'Turtle_1', 4, 11, 5, '', '', '', 0),
      lane('lane12', 'Bambu_AMS_1', 1, 12, 0, '#0A2989', 'PLA', 'Bambu Lab', 60, { spool_id: 165, runout_lane: 'lane15' }),
      lane('lane13', 'Bambu_AMS_1', 2, 13, 0, '#FF6A13', 'ABS', 'Bambu Lab', 964, { spool_id: 163, flow_k: 0.0215 }),
      lane('lane14', 'Bambu_AMS_1', 3, 14, 0, '#FFFFFF', 'PLA', 'Bambu Lab', 1000),
      lane('lane15', 'Bambu_AMS_1', 4, 15, 0, '#0086D6', 'PLA', 'Bambu Lab', 483, { spool_id: 136 }),
      lane('lane20', 'Bambu_AMS_HT_1', 1, 20, 0, '#5B5B5B', 'PA', 'Bambu Lab', 750, { sub_type: 'CF' }),
    ],
    max_tool: 20,
    filament_backup: true,
  };
  const types = {};
  afc.units.forEach((u) => { types[u.name] = u.type; });
  afc.lanes.forEach((l) => { l.unit_type = types[l.unit]; });

  const project = {
    sliced: true,
    filaments: [
      { id: 0, color: '#F2F2F2', type: 'PLA', grams: 38.2, used: true, preset: 'Polymaker PolyLite PLA', spool_pa: 0.03 },
      { id: 1, color: '#2B4BA8', type: 'PLA', grams: 72.9, used: true, preset: 'Bambu PLA Basic', spool_pa: -1 },
      { id: 2, color: '#C8102E', type: 'PLA', grams: 104.5, used: true, preset: 'Generic PLA', spool_pa: -1 },
      { id: 3, color: '#FF7A1A', type: 'ABS', grams: 16.1, used: true, preset: 'Bambu ABS', spool_pa: -1 },
      { id: 4, color: '#2ECC71', type: 'PETG', grams: 22.0, used: true, preset: 'Generic PETG', spool_pa: -1 },
      { id: 5, color: '#FFFFFF', type: 'PLA', grams: 0, used: false, preset: 'Generic PLA', spool_pa: -1 },
    ],
    suggestion: ['lane0', 'lane12', 'lane2', 'lane13', 'lane4', ''],
  };

  function state(includeProject) {
    const s = { connected: true, afc: JSON.parse(JSON.stringify(afc)), afc_build: prefs.afc_build };
    if (includeProject) s.project = JSON.parse(JSON.stringify(project));
    return s;
  }

  const handlers = [];

  // The plugin's switches (settings.py).
  const prefs = { suggest_settings: true, filament_ids: true, print_checks: true, afc_build: false };

  // Spoolman filaments and the OrcaSlicer ids they have or would get.
  const fidRows = [
    { filament: 3, name: 'Polymaker PolyLite PLA', material: 'PLA', filament_id: 'OF5CgdDq', preset: 'Polymaker PolyLite PLA @System', state: 'fill' },
    { filament: 7, name: 'Bambu Lab Bambu PLA Basic', material: 'PLA', filament_id: 'OFoiVqVM', preset: 'Bambu PLA Basic @System', state: 'fill' },
    { filament: 9, name: 'Sunlu PETG', material: 'PETG', filament_id: '', preset: '', state: 'none' },
    { filament: 1, name: 'Elegoo PLA+', material: 'PLA', filament_id: 'OFk2lX0a', preset: 'Elegoo PLA+ @System', state: 'has' },
  ];

  // The Files, Log and Updates sheets (official OrcaSlicer).
  const now = Date.now() / 1000;
  const files = {
    gcodes: [
      { path: 'benchy_PLA_1h12m.gcode', name: 'benchy_PLA_1h12m.gcode', modified: now - 600, size: 4718592, time: 4320, weight: 14.2, thumb: '', key: 'benchy@1', known: true },
      { path: 'parts/bracket_PETG.gcode', name: 'bracket_PETG.gcode', modified: now - 86400, size: 1258291, time: 2700, weight: 31.5, thumb: '', key: 'bracket@1', known: true },
      { path: 'four_color_cube.gcode', name: 'four_color_cube.gcode', modified: now - 3 * 86400, size: 9437184, time: 11520, weight: 58.0, thumb: '', key: 'cube@1', known: true },
    ],
    timelapse: [
      { path: 'timelapse_benchy_PLA_1h12m.mp4', name: 'timelapse_benchy_PLA_1h12m.mp4', modified: now - 300, size: 18874368 },
    ],
  };
  const pages = {
    agent: true,
    agent_log: {
      name: 'AFC.log', file: 'logs/AFC.log',
      problems: [
        { type: 'warning', time: '10:42:07', text: 'lane3 spool is below 50 g', count: 2 },
        { type: 'error', time: '10:44:51', text: 'lane12 failed to load: the toolhead sensor did not trigger', count: 1 },
      ],
      lines: [
        ['i', '10:42:01 Loading lane2'], ['d', '10:42:01 lane2 speed 120 mm/s'], ['i', '10:42:05 lane2 loaded to the toolhead'],
        ['w', '10:42:07 lane3 spool is below 50 g'], ['i', '10:44:40 Loading lane12'], ['e', '10:44:51 lane12 failed to load: the toolhead sensor did not trigger'],
      ],
    },
    afc_version: { installed: '1.0.31', latest: { main: '1.0.32', DEV: '1.0.33' }, newer: true, url: 'https://github.com/ArmoredTurtle/AFC-Klipper-Add-On', units: 3, lanes: 14 },
    afc_installer: { available: true, running: false, mode: '', update: true },
    afc_devices: [
      { id: 'bridge1', icon: 'bridgebox', title: 'BridgeBox 1', model: 'S3', link: 'USB', units: '2 AMS 2 Pro', address: '', version: '2.4.0', latest: '2.5.1', newer: true, updatable: true, ready: true, state: '', message: '', progress: -1 },
      { id: 'ams1', icon: 'ams', title: 'AMS 2 Pro 1', model: 'AMS 2 Pro', link: 'BridgeBox 1', version: '00.00.06.40', latest: '00.00.06.40', newer: false, updatable: true, ready: true, state: '', message: '', progress: -1 },
      { id: 'turtle1', icon: 'boxturtle', title: 'Turtle_1', model: 'BoxTurtle', link: 'USB', version: '0.3.2', latest: '', newer: false, updatable: false, ready: true, state: '', message: '', progress: -1 },
    ],
    window: {},
  };

  function reply(id, ok, message, data) {
    setTimeout(() => handlers.forEach((h) => h({ afc_id: id, ok: ok, message: message, data: data })), 120);
  }

  window.orca = {
    onMessage: function (handler) { handlers.push(handler); },
    postMessage: function (msg) {
      const cmd = msg.cmd;
      const p = msg.params || {};
      const l = p.lane && afc.lanes.find((x) => x.name === p.lane);
      switch (cmd) {
        case 'get_state':
          return reply(msg.afc_id, true, '', state(p.project));
        case 'edit_lane':
          if (!l) return reply(msg.afc_id, false, 'unknown lane');
          Object.keys(p.changes).forEach((k) => {
            if (k === 'map') {
              const other = afc.lanes.find((x) => x.maps.includes(p.changes.map));
              if (other) other.maps = l.maps;
              l.maps = [p.changes.map];
            } else if (k === 'runout') {
              l.runout_lane = p.changes.runout;
            } else if (k === 'nozzle_temp' || k === 'bed_temp' || k === 'color' || k === 'material' || k === 'weight' || k === 'spool_id') {
              l[k] = p.changes[k];
              if (k === 'spool_id') l.flow_k = null;
            }
          });
          return reply(msg.afc_id, true, '', state(false));
        case 'apply_mapping':
          p.mapping.forEach((m) => {
            const key = 'T' + m.tool;
            const target = afc.lanes.find((x) => x.name === m.lane);
            const holder = afc.lanes.find((x) => x.maps.includes(key));
            if (holder && target && holder !== target) { holder.maps = target.maps; target.maps = [key]; }
          });
          return reply(msg.afc_id, true, '', state(true));
        case 'set_print_options':
          if (!afc.u1_print) return reply(msg.afc_id, false, 'This printer has no U1 print options');
          afc.u1_print = { bed_level: !!p.bed_level, flow_calibrate: !!p.flow_calibrate, time_lapse_camera: !!p.time_lapse_camera };
          return reply(msg.afc_id, true, '', state(true));
        case 'set_runout': {
          // A rough stand-in for the plugin's runout.matching_links().
          const same = (a, b) => a.material && a.material === b.material && a.color.toUpperCase() === b.color.toUpperCase();
          let links = p.links || [];
          if (p.clear) links = afc.lanes.map((x) => ({ lane: x.name, runout: '' }));
          if (p.match) {
            links = [];
            const loaded = afc.lanes.filter((x) => x.has_filament);
            for (const l of loaded) {
              const group = loaded.filter((x) => same(l, x)).sort((a, b) => (b.tool_loaded - a.tool_loaded) || (a.weight - b.weight));
              const i = group.indexOf(l);
              if (group.length > 1 && i < group.length - 1) links.push({ lane: l.name, runout: group[i + 1].name });
            }
          }
          links.forEach((k) => { const x = afc.lanes.find((y) => y.name === k.lane); if (x) x.runout_lane = k.runout || ''; });
          return reply(msg.afc_id, true, '', state(false));
        }
        case 'set_backup':
          afc.filament_backup = !!p.on;
          return reply(msg.afc_id, true, '', state(false));
        case 'lane_action':
          return reply(msg.afc_id, true, '', Object.assign(state(false), { error: 'Demo page: nothing moved' }));
        case 'dry': {
          const u = afc.units.find((x) => x.name === p.unit);
          if (!u || !u.dryer) return reply(msg.afc_id, false, p.unit + ' has no dryer');
          if (p.action === 'stop') Object.assign(u.dryer, { drying: false, target: 0, remaining_s: 0, duration_s: 0 });
          else {
            const on = () => Object.assign(u.dryer, { drying: true, target: p.temp, remaining_s: p.minutes * 60, duration_s: p.minutes * 60, rotate: !!p.rotate });
            // An ACE reports the start on its next status poll.
            if (u.dryer.kind === 'ace') setTimeout(on, 3000);
            else on();
          }
          return reply(msg.afc_id, true, '', state(false));
        }
        case 'filament_id_plan':
          return reply(msg.afc_id, true, '', { rows: fidRows, saving: prefs.filament_ids });
        case 'get_settings':
          return reply(msg.afc_id, true, '', Object.assign({}, prefs));
        case 'set_settings':
          Object.assign(prefs, msg.params || {});
          return reply(msg.afc_id, true, '', Object.assign({}, prefs));
        case 'get_pages':
          return reply(msg.afc_id, true, '', JSON.parse(JSON.stringify(pages)));
        case 'list_files':
          return reply(msg.afc_id, true, '', { rows: JSON.parse(JSON.stringify(files[p.root] || [])) });
        case 'file_thumbs':
          return reply(msg.afc_id, true, '', { thumbs: {} });
        case 'print_file':
          return reply(msg.afc_id, false, 'Demo page: nothing printed');
        case 'delete_file':
          files[p.root] = (files[p.root] || []).filter((f) => f.path !== p.path);
          return reply(msg.afc_id, true, '', {});
        case 'clear_log':
          pages.agent_log.problems = [];
          return reply(msg.afc_id, true, '', {});
        case 'device_update': {
          const d = pages.afc_devices.find((x) => x.id === p.device);
          if (d) Object.assign(d, { state: 'running', message: 'Updating…', progress: 30, ready: false });
          return reply(msg.afc_id, true, '', {});
        }
        case 'installer':
          if (p.action === 'start') {
            pages.afc_installer.running = true;
            pages.afc_installer.mode = p.mode;
            pages.window = { running: true, mode: p.mode, lines: [[['#7fd7ff', p.mode === 'install' ? 'AFC installer' : 'AFC updater']], [['', 'Demo page: nothing runs here']]], choices: [['y', 'Yes'], ['n', 'No']] };
          } else if (p.action === 'stop') {
            pages.afc_installer.running = false;
            pages.window = Object.assign({}, pages.window, { running: false, result: 'Stopped', choices: [] });
          }
          return reply(msg.afc_id, true, '', {});
        default:
          return reply(msg.afc_id, true, '', {});
      }
    },
  };
})();
