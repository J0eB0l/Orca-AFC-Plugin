/*
 * AFC lanes page of the OrcaSlicer AFC plugin.
 *
 *   view "panel"  the AFC tab: units, lanes, dryers
 *   view "print"  lane mapping step before a print
 *
 * The plugin sets window.AFC_VIEW (and window.AFC_MODE = "upload" for an
 * upload without a print) before this script runs; a browser preview reads
 * ?view= and ?mode= instead. Talks to the plugin over window.orca.postMessage;
 * every printer change is built in Python from the fields sent here.
 */
(function () {
  'use strict';

  const params = new URLSearchParams(location.search);
  const VIEW = (window.AFC_VIEW || params.get('view')) === 'print' ? 'print' : 'panel';
  // Upload without a print: a print running now keeps its lanes, and the U1
  // switches go into the file instead of to the printer.
  const UPLOAD_ONLY = (window.AFC_MODE || params.get('mode')) === 'upload';
  // OrcaSlicer stamps its theme on the page; a browser preview follows the system.
  if (!document.documentElement.hasAttribute('data-orca-theme') && window.matchMedia &&
      matchMedia('(prefers-color-scheme: dark)').matches) {
    document.documentElement.classList.add('dark');
  }

  // ------------------------------------------------------------------ bridge
  let seq = 0;
  const pending = new Map();

  // A request is {afc_id, cmd, params}; the plugin answers {afc_id, ok, data | message}.
  function call(cmd, args) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { resolve, reject });
      try {
        window.orca.postMessage({ afc_id: id, cmd: cmd, params: args || {} });
      } catch (e) {
        pending.delete(id);
        reject(new Error('The AFC plugin is not available'));
        return;
      }
      // A lane load can keep Klipper busy for a minute before it answers.
      setTimeout(() => {
        if (pending.has(id)) {
          pending.delete(id);
          reject(new Error('The AFC plugin did not answer'));
        }
      }, 90000);
    });
  }

  function onAnswer(data) {
    const id = data && data.afc_id;
    if (!id || !pending.has(id)) return;
    const p = pending.get(id);
    pending.delete(id);
    if (data.ok) p.resolve(data.data);
    else p.reject(new Error(data.message || 'failed'));
  }

  // ------------------------------------------------------------------ helpers
  const $app = document.getElementById('app');
  const $toast = document.getElementById('toast');

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  const ICONS = window.AFC_ICONS || {};
  function icon(name, cls) {
    const d = ICONS[name];
    return d ? '<svg class="ic' + (cls ? ' ' + cls : '') + '" viewBox="0 0 24 24" aria-hidden="true"><path d="' + d + '"/></svg>' : '';
  }

  let toastTimer = null;
  function toast(text, bad) {
    $toast.textContent = text;
    $toast.className = 'toast show' + (bad ? ' bad' : '');
    clearTimeout(toastTimer);
    // An error stays long enough to read, and a click puts it away.
    toastTimer = setTimeout(() => { $toast.className = 'toast'; }, bad ? 12000 : 2600);
  }
  $toast.addEventListener('click', () => { clearTimeout(toastTimer); $toast.className = 'toast'; });

  function hexOk(c) { return /^#[0-9A-Fa-f]{6}$/.test(c || ''); }

  function spoolStyle(lane) {
    const colors = (lane && lane.multi_colors && lane.multi_colors.length > 1) ? lane.multi_colors.filter(hexOk) : [];
    if (colors.length > 1) {
      const step = 360 / colors.length;
      return 'background: conic-gradient(' + colors.map((c, i) => c + ' ' + (i * step) + 'deg ' + ((i + 1) * step) + 'deg').join(', ') + ')';
    }
    const c = lane && hexOk(lane.color) ? lane.color : null;
    return c ? 'background:' + c : '';
  }

  function spool(lane, size) {
    const has = lane && lane.has_filament && (hexOk(lane.color) || (lane.multi_colors || []).length);
    const cls = size === true ? ' sm' : size ? ' ' + size : '';
    return '<span class="spool' + cls + (has ? '' : ' none') + '" style="' + (has ? spoolStyle(lane) : '') + '"></span>';
  }

  // Share of the spool left, 0-100, or -1 when AFC has no weight for it.
  function remaining(lane) {
    if (!lane || !lane.has_filament || !(lane.weight > 0)) return -1;
    const initial = lane.initial_weight > 0 ? lane.initial_weight : 1000;
    return Math.max(0, Math.min(100, (lane.weight / initial) * 100));
  }

  // A lane's spool, seen from the front and a little to the side, wound with what is left on it (all of it when AFC
  // has no weight). The filament keeps its share of the spool's volume, so half the weight is not half the depth.
  let reelSeq = 0;
  function reel(lane) {
    const K = 0.46, CY = 28, R = 24, XF = 16, XB = 34, T = 2.2, CORE = 11.5, FULL = 22.5, HOLE = 6;
    const id = 'reel' + (++reelSeq);
    const n = (v) => +v.toFixed(2);
    const ell = (x, ry, attrs) => '<ellipse cx="' + x + '" cy="' + CY + '" rx="' + n(ry * K) + '" ry="' + n(ry) + '" ' + attrs + '/>';
    const barrel = (ry, attrs) => '<path d="M' + XF + ' ' + n(CY - ry) + 'H' + XB + 'A' + n(ry * K) + ' ' + n(ry) + ' 0 0 1 ' + XB + ' ' +
      n(CY + ry) + 'H' + XF + 'Z" ' + attrs + '/>';
    const loaded = !!(lane && lane.has_filament);
    const pct = remaining(lane);
    const ry = loaded ? Math.sqrt(CORE * CORE + (pct < 0 ? 1 : pct / 100) * (FULL * FULL - CORE * CORE)) : 0;
    const colors = loaded ? ((lane.multi_colors || []).length > 1 ? lane.multi_colors.filter(hexOk) : [lane.color].filter(hexOk)) : [];
    let defs = '<linearGradient id="' + id + 's" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0" stop-color="#fff" stop-opacity=".34"/><stop offset=".32" stop-color="#fff" stop-opacity=".04"/>' +
      '<stop offset=".62" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".38"/></linearGradient>' +
      '<linearGradient id="' + id + 'g" x1="0" y1="0" x2="1" y2="1">' +
      '<stop offset="0" stop-color="#fff" stop-opacity=".30"/><stop offset=".55" stop-color="#fff" stop-opacity="0"/></linearGradient>' +
      '<pattern id="' + id + 'w" width="1.7" height="4" patternUnits="userSpaceOnUse"><rect width=".5" height="4" fill="#000" fill-opacity=".13"/></pattern>';
    // Without a color AFC knows, the filament is hatched rather than painted a gray that could be real.
    let fill = colors[0] || 'url(#' + id + 'u)';
    if (!colors.length) {
      defs += '<pattern id="' + id + 'u" width="2.6" height="2.6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">' +
        '<rect width="2.6" height="2.6" class="sp-unknown"/><rect width="1.3" height="2.6" fill="#fff" fill-opacity=".3"/></pattern>';
    } else if (colors.length > 1) {
      const band = 100 / colors.length;
      defs += '<linearGradient id="' + id + 'm" x1="' + XF + '" x2="' + (XF + 2.4 * colors.length) + '" gradientUnits="userSpaceOnUse" spreadMethod="repeat">' +
        colors.map((c, i) => '<stop offset="' + n(i * band) + '%" stop-color="' + c + '"/><stop offset="' + n((i + 1) * band) + '%" stop-color="' + c + '"/>').join('') +
        '</linearGradient>';
      fill = 'url(#' + id + 'm)';
    }
    const paint = 'fill="' + fill + '"';
    let svg = ell(XB + T, R, 'class="sp-rim"') + ell(XB, R, 'class="sp-back"') + barrel(CORE, 'class="sp-core"') +
      barrel(CORE, 'fill="url(#' + id + 's)"');
    if (loaded) svg += barrel(ry, paint) + barrel(ry, 'fill="url(#' + id + 'w)"') + barrel(ry, 'fill="url(#' + id + 's)"');
    svg += ell(XF + T, R, 'class="sp-rim"') + ell(XF, R, 'class="sp-face"');
    if (loaded) {
      svg += ell(XF, ry, paint) + ell(XF, ry, 'fill="#000" fill-opacity=".14"');
      for (let r = CORE + 2.2; r < ry - 0.8; r += 2.2) svg += ell(XF, r, 'class="sp-ring"');
    }
    svg += ell(XF, CORE, 'class="sp-hub"') + ell(XF, HOLE, 'class="sp-hole"') + ell(XF, R, 'fill="url(#' + id + 'g)" class="sp-edge"');
    const what = !loaded ? 'Empty' : (colors.length ? '' : 'No color in AFC · ') + (pct < 0 ? 'no weight' : Math.round(pct) + '% left');
    return '<svg class="reel' + (loaded ? '' : ' none') + '" viewBox="0 0 56 56" role="img" aria-label="' + esc(what) + '"><title>' + esc(what) +
      '</title><defs>' + defs + '</defs>' + svg + '</svg>';
  }

  // The filament's color, to tint its lane card faintly.
  function tint(lane) {
    const c = lane && lane.has_filament ? rgb(lane.color) : null;
    return c ? '--fil: ' + c.join(',') : '';
  }

  function swatch(color, small) {
    return '<span class="spool' + (small ? ' sm' : '') + (hexOk(color) ? '' : ' none') + '" style="' + (hexOk(color) ? 'background:' + color : '') + '"></span>';
  }

  // Toolhead index of an AFC extruder name, as the slicer reads it: extruder -> 0, extruder2 -> 2, e1 -> 1.
  function extruderIndex(name) {
    const m = /^(?:extruder(\d*)|e(\d+))$/.exec(name || '');
    return m ? +(m[1] || m[2] || 0) : -1;
  }

  // A toolhead goes by its AFC extruder name (e0, extruder1), as in AFC's own config.
  function headName(idx) {
    const afc = state && state.afc;
    const lane = afc && afc.lanes.find((l) => l.extruder_index === idx && l.extruder);
    if (lane) return lane.extruder;
    const name = afc && (afc.extruders || []).find((e) => extruderIndex(e) === idx);
    return name || (idx >= 0 ? 'extruder' + (idx || '') : 'toolhead');
  }

  // The unit's icon, picked the way Fluidd picks it: by AFC unit type, and for a
  // Bambu unit by the model its dryer reports. Other units show the AFC logo.
  function unitIconName(unit) {
    const type = String(unit.type || '').toLowerCase().replace(/[_\s-]/g, '');
    const model = String((unit.dryer && unit.dryer.model) || '').toLowerCase();
    // OpenAMS before the Bambu rule: its type contains "ams" too.
    if (/openams|oams/.test(type)) return 'openams';
    if (/bambu|^ams/.test(type)) {
      if (model === 'ht' || (!model && /(?:^|_)ht(?:_|$)/i.test(unit.name || ''))) return 'amsht';
      return model === 'ams2' ? 'ams2' : 'ams';
    }
    if (/^ace/.test(type)) return /2/.test(type + model) ? 'ace2' : 'ace';
    if (/boxturtle/.test(type)) return 'boxturtle';
    if (/nightowl/.test(type)) return 'nightowl';
    if (/htlf/.test(type)) return 'htlf';
    if (/quattro/.test(type)) return 'quattrobox';
    return 'afc';
  }
  function unitIcon(unit) { return '<span class="unit-icon" title="' + esc(prettyType(unit.type)) + '">' + icon(unitIconName(unit)) + '</span>'; }
  function prettyType(type) { return (type || 'Unit').replace(/_/g, ' '); }

  function materialKey(m) {
    return String(m || '').toUpperCase().split(/[ \-_]/)[0].replace(/\+$/, '');
  }

  function rgb(c) {
    if (!hexOk(c)) return null;
    return [parseInt(c.substr(1, 2), 16), parseInt(c.substr(3, 2), 16), parseInt(c.substr(5, 2), 16)];
  }
  function colorDistance(a, b) {
    const x = rgb(a), y = rgb(b);
    if (!x || !y) return 0;
    return Math.sqrt((x[0] - y[0]) ** 2 + (x[1] - y[1]) ** 2 + (x[2] - y[2]) ** 2);
  }

  function laneSubtitle(lane) {
    if (!lane.has_filament) return 'Empty';
    const parts = [lane.material || 'Unknown material'];
    if (lane.vendor) parts.push(lane.vendor);
    return parts.join(' · ');
  }

  function grams(v) { return Math.round(v) + ' g'; }

  // Flow K (pressure advance) saved on the lane's Spoolman spool by AFC autocal.
  function flowK(lane) { return lane && typeof lane.flow_k === 'number' ? 'K ' + +lane.flow_k.toFixed(4) : ''; }

  // ------------------------------------------------------------------ state
  let state = null;          // last answer from get_state
  let selected = null;       // lane name open in the editor (panel)
  let editorDirty = false;
  let busy = false;
  let mapping = null;        // print view: filament id -> lane name
  let openMenu = null;       // print view: filament id with its picker open
  let u1Print = null;        // print view: the U1's print switches as picked here
  let u1SetFailed = false;   // print view: the printer refused them once; the next try prints without
  let dryUnit = null;        // panel: unit name with the dry popup open
  let dryForm = null;        // panel: what the dry popup holds {material, temp, hours, rotate}
  let dryStarting = null;    // panel: {unit, temp, until} from a start until the unit reports drying

  function lanes() { return (state && state.afc && state.afc.lanes) || []; }
  // Units with lanes; AFC also lists a toolchanger entry and unclaimed BridgeBox spares.
  function laneUnits() { return ((state && state.afc && state.afc.units) || []).filter((u) => (u.lanes || []).length); }
  function unitByName(name) { return ((state && state.afc && state.afc.units) || []).find((u) => u.name === name); }
  function laneByName(name) { return lanes().find((l) => l.name === name); }

  // ------------------------------------------------------------------ runout
  // AFC's infinite spool: a lane may name a runout lane, which AFC loads in its
  // place when it runs out mid-print (SET_RUNOUT). Lanes link up into chains.
  function runoutLane(l) { return l && l.runout_lane ? laneByName(l.runout_lane) : null; }
  // The plugin's rule (runout.same_filament): same material, colors closer than 60.
  function sameFilament(a, b) {
    return a.has_filament && b.has_filament && !!materialKey(a.material) && materialKey(a.material) === materialKey(b.material) &&
      hexOk(a.color) && hexOk(b.color) && colorDistance(a.color, b.color) <= 60;
  }
  // Whether `from` running out onto `to` would come back round to `from`.
  function loopsBack(from, to) {
    const seen = new Set();
    for (let x = laneByName(to); x && !seen.has(x.name); x = runoutLane(x)) {
      if (x.name === from) return true;
      seen.add(x.name);
    }
    return false;
  }
  function chains() {
    const into = new Set(lanes().map((l) => l.runout_lane).filter(Boolean));
    const out = [];
    for (const l of lanes()) {
      if (!l.runout_lane || into.has(l.name)) continue;
      const chain = [l];
      for (let x = runoutLane(l); x && !chain.includes(x); x = runoutLane(x)) chain.push(x);
      out.push(chain);
    }
    return out;
  }
  // As the AFC build's Device tab warns: only lanes whose materials are both known are compared.
  function runoutWarning(l, to) {
    if (!to) return '';
    if (!to.has_filament) return to.name + ' is empty';
    const a = materialKey(l.material), b = materialKey(to.material);
    if (!l.has_filament || !a || !b || sameFilament(l, to)) return '';
    if (a !== b) return to.name + ' holds ' + to.material;
    return hexOk(l.color) && hexOk(to.color) ? to.name + ' is another color' : '';
  }
  function runoutOptions(l) {
    const others = lanes().filter((x) => x.name !== l.name);
    const option = (x) => '<option value="' + esc(x.name) + '"' + (x.name === l.runout_lane ? ' selected' : '') + (loopsBack(l.name, x.name) ? ' disabled' : '') + '>' +
      esc([x.name, x.has_filament ? [x.material, x.vendor].filter(Boolean).join(' ') : 'empty', x.has_filament && x.weight > 0 ? grams(x.weight) : '',
        x.extruder_index !== l.extruder_index && x.extruder_index >= 0 ? headName(x.extruder_index) : ''].filter(Boolean).join(' · ')) + '</option>';
    const same = others.filter((x) => sameFilament(l, x));
    const rest = others.filter((x) => !sameFilament(l, x));
    return '<option value="">Pause the print</option>' +
      (same.length ? '<optgroup label="Same filament">' + same.map(option).join('') + '</optgroup>' : '') +
      '<optgroup label="' + (same.length ? 'Other lanes' : 'Lanes') + '">' + rest.map(option).join('') + '</optgroup>';
  }

  let runoutOpen = false;    // panel: the infinite spool sheet is open
  let fidOpen = false;       // panel: the filament ids sheet is open
  let fidSaving = false;     // "Match and save filament IDs" is on
  let setOpen = false;       // panel: the settings sheet is open
  let prefs = null;          // the plugin's switches (get_settings), null while they are read
  let fidRows = null;        // its Spoolman filaments, null while they are read
  let stateJson = '';         // `state` as last drawn, to skip redrawing an unchanged poll

  async function load(refresh) {
    try {
      const data = await call('get_state', { refresh: refresh !== false, project: VIEW === 'print' });
      const json = JSON.stringify(data);
      const unchanged = state !== null && json === stateJson;
      state = data;
      stateJson = json;
      if (data && data.error) toast(data.error, true);
      if (VIEW === 'print' && mapping === null) resetMapping();
      if (VIEW === 'print' && u1Print === null && data && data.afc && data.afc.u1_print) u1Print = Object.assign({}, data.afc.u1_print);
      if (!unchanged) render();
    } catch (e) {
      if (!state) renderError(e.message);
      else toast(e.message, true);
    }
  }

  // A redraw replaces the scrolling boxes, which would send them back to the top
  // every time the panel polls, so each one keeps its place.
  function render() {
    const focused = document.activeElement && document.activeElement.id === 'win-text';
    const scrolled = [];
    for (const el of $app.querySelectorAll('[id]'))
      if (el.scrollTop || el.scrollLeft) scrolled.push([el.id, el.scrollTop, el.scrollLeft]);
    if (VIEW === 'print') renderPrint();
    else renderPanel();
    for (const [id, top, left] of scrolled) {
      const el = document.getElementById(id);
      if (el) { el.scrollTop = top; el.scrollLeft = left; }
    }
    const answer = focused && document.getElementById('win-text');
    if (answer) { answer.focus(); answer.setSelectionRange(answer.value.length, answer.value.length); }
  }

  function renderError(message) {
    $app.innerHTML = '<div class="empty-state"><div class="logo">' + icon('afc') + '</div><div class="big">Could not read AFC</div>' + esc(message) +
      '<div style="margin-top:14px"><button class="btn" id="retry">Try again</button></div></div>';
    document.getElementById('retry').onclick = () => load(true);
  }

  // ================================================================== panel
  function renderPanel() {
    const afc = state && state.afc;
    if (!state || !state.connected) {
      $app.innerHTML = bar('', '') + '<div class="empty-state"><div class="logo">' + icon('afc') + '</div><div class="big">No printer address</div>' +
        esc((state && state.hint) || 'Set the printer\'s address in its connection settings to see its AFC units.') + '</div>';
      bindBar();
      return;
    }
    if (!afc || !afc.present || !afc.lanes.length) {
      $app.innerHTML = bar('', '') + '<div class="empty-state"><div class="logo">' + icon('afc') + '</div><div class="big">No AFC on this printer</div>When AFC is installed, its units and lanes show up here.</div>';
      bindBar();
      return;
    }

    const loadedCount = afc.lanes.filter((l) => l.has_filament).length;
    const units = laneUnits();
    const stats = '<div class="stats"><span class="stat"><b>' + units.length + '</b>unit' + (units.length === 1 ? '' : 's') + '</span>' +
      '<span class="stat"><b>' + loadedCount + '</b>of ' + afc.lanes.length + ' lanes loaded</span></div>';

    const linked = chains().length;
    const runoutBtn = '<button class="btn' + (runoutOpen ? ' on' : '') + '" id="runout" title="Runout lanes: what AFC loads when a lane runs out">' + icon('infinite') +
      'Infinite spool' + (linked ? '<span class="count">' + linked + '</span>' : '') + '</button>';
    const fidBtn = afc.spoolman ? '<button class="btn' + (fidOpen ? ' on' : '') + '" id="fid" title="The OrcaSlicer filament ID each Spoolman filament has, or would get">' +
      'Filament IDs</button>' : '';
    const setBtn = '<button class="btn' + (setOpen ? ' on' : '') + '" id="settings" title="The AFC plugin\'s switches, for every AFC printer">Settings</button>';
    let html = bar('AFC ' + esc(afc.version || '') + (afc.spoolman ? ' · Spoolman' : ''), stats + pageButtons() + fidBtn + runoutBtn + setBtn);
    html += '<div class="main"><div class="scroll" id="scroll">' + headsStrip(afc);
    for (const unit of units) html += unitCard(unit);
    html += '</div>';
    if (runoutOpen) html += runoutSheet();
    else if (fidOpen) html += fidSheet();
    else if (setOpen) html += settingsSheet();
    else if (page && sheets()) html += pageSheet();
    else if (selected && laneByName(selected)) html += editor(laneByName(selected));
    html += '</div>';
    if (windowOpen && page === 'updates' && sheets()) html += installerWindow();
    const dryOpen = dryUnit && unitByName(dryUnit) && unitByName(dryUnit).dryer;
    if (dryOpen) html += dryPopup(unitByName(dryUnit));
    $app.innerHTML = html;
    bindBar();
    for (const el of document.querySelectorAll('[data-dry]')) {
      el.onclick = (e) => { e.stopPropagation(); openDry(el.dataset.dry); };
    }
    if (dryOpen) bindDry(unitByName(dryUnit));
    for (const el of document.querySelectorAll('.lane[data-lane]')) {
      el.onclick = () => { selected = el.dataset.lane === selected ? null : el.dataset.lane; editorDirty = false; dryUnit = null; runoutOpen = false; fidOpen = false; setOpen = false; closePage(); render(); };
    }
    const ro = document.getElementById('runout');
    if (ro) ro.onclick = () => { runoutOpen = !runoutOpen; fidOpen = false; setOpen = false; selected = null; dryUnit = null; closePage(); render(); };
    const fid = document.getElementById('fid');
    if (fid) fid.onclick = () => { fidOpen = !fidOpen; runoutOpen = false; setOpen = false; selected = null; dryUnit = null; closePage(); if (fidOpen) readFilamentIds(); render(); };
    const set = document.getElementById('settings');
    if (set) set.onclick = () => { setOpen = !setOpen; runoutOpen = false; fidOpen = false; selected = null; dryUnit = null; closePage(); if (setOpen) readSettings(); render(); };
    for (const el of document.querySelectorAll('[data-page]')) el.onclick = () => openPage(el.dataset.page);
    if (runoutOpen) bindRunout();
    else if (fidOpen) bindFid();
    else if (setOpen) bindSettings();
    else if (page && sheets()) bindPage();
    else if (selected) bindEditor(laneByName(selected));
  }

  function runoutSheet() {
    let html = '<div class="drawer wide" id="drawer"><div class="sheet-head"><span class="logo">' + icon('infinite') + '</span>' +
      '<div class="grow"><h2>Infinite spool</h2><span class="hint">When a lane runs out mid-print, AFC loads its runout lane and keeps printing.</span></div>' +
      '<button class="btn icon ghost" id="close" title="Close">' + icon('close') + '</button></div><div class="sheet-body">';
    const all = chains();
    const backup = !state.afc || state.afc.filament_backup !== false;
    html += '<div class="backup"><label class="switch"><input type="checkbox" id="ro-backup"' + (backup ? ' checked' : '') + '> Back up each print with matching spools</label>' +
      '<span class="hint">When OrcaSlicer sends a print, each lane it uses runs out onto the loaded spools with the same material and color. Runout lanes picked by hand stay.</span></div>';
    html += '<div class="section-label">Chains</div>';
    if (!all.length) html += '<div class="hint chain-none">No lane has a runout lane. A lane that runs out pauses the print.</div>';
    for (const chain of all) {
      const total = chain.reduce((a, x) => a + (x.has_filament ? x.weight || 0 : 0), 0);
      const warns = chain.slice(0, -1).map((x, i) => runoutWarning(x, chain[i + 1])).filter(Boolean);
      const heads = new Set(chain.map((x) => x.extruder_index));
      html += '<div class="chain"><div class="chain-lanes">' + chain.map((x, i) => (i ? '<span class="chain-arrow">' + icon('arrow') + '</span>' : '') +
        '<span class="chain-lane" data-lane="' + esc(x.name) + '">' + spool(x, true) + '<span><b>' + esc(x.name) + '</b><span class="hint">' +
        esc(x.has_filament ? [x.material, grams(x.weight || 0)].join(' · ') : 'empty') + '</span></span></span>').join('') + '</div>' +
        '<div class="chain-foot"><b>' + grams(total) + '</b><span class="hint">in all</span>' +
        (heads.size > 1 ? '<span class="pill" title="AFC changes toolhead when it moves on">' + heads.size + ' toolheads</span>' : '') +
        warns.map((w) => '<span class="pill warn">' + esc(w) + '</span>').join('') + '</div></div>';
    }
    html += '<div class="section-label">Lanes</div><div class="runout-list">';
    for (const l of lanes().filter((x) => x.has_filament || x.runout_lane)) {
      const warn = runoutWarning(l, runoutLane(l));
      html += '<div class="runout-row">' + spool(l) + '<div class="who"><b>' + esc(l.name) + '</b><span class="hint">' + esc(laneSubtitle(l)) +
        (l.weight > 0 ? ' · ' + grams(l.weight) : '') + '</span>' + (warn ? '<span class="pill warn">' + esc(warn) + '</span>' : '') + '</div>' +
        '<div class="then">' + icon('arrow') + '<select data-runout="' + esc(l.name) + '">' + runoutOptions(l) + '</select></div></div>';
    }
    html += '</div></div><div class="sheet-foot"><button class="btn" id="ro-clear"' + (all.length ? '' : ' disabled') + '>Clear all</button>' +
      '<button class="btn primary" id="ro-match" title="Chain loaded lanes with the same material and color">' + icon('infinite') + 'Link matching spools</button></div></div>';
    return html;
  }

  async function readFilamentIds() {
    fidRows = null;
    try {
      const plan = await call('filament_id_plan');
      fidRows = plan.rows;
      fidSaving = !!plan.saving;
    } catch (e) {
      fidRows = [];
      toast(e.message, true);
    }
    if (fidOpen) render();
  }

  function fidSheet() {
    const rows = fidRows || [];
    let html = '<div class="drawer wide" id="drawer"><div class="sheet-head"><span class="logo">' + icon('afc') + '</span>' +
      '<div class="grow"><h2>Filament IDs</h2><span class="hint">OrcaSlicer picks a spool\'s preset by the filament ID in the orca_filament_id field of its Spoolman filament, which AFC hands on with the lane. ' +
      (fidSaving ? 'Each filament sync gives every filament with no ID the ID of its vendor\'s system preset for the product its name holds; a name that is only a color gets the vendor\'s plain preset, and a filament no system preset is gets the ID of its own preset. IDs already there stay.'
        : 'Nothing is written while "Match and save filament IDs" is off in Settings: an ID already there is used, and this list shows the ID each other filament would get with it on.') + '</span></div>' +
      '<button class="btn icon ghost" id="close" title="Close">' + icon('close') + '</button></div><div class="sheet-body">';
    if (fidRows === null) html += '<div class="hint">Reading Spoolman…</div>';
    else if (!rows.length) html += '<div class="hint">Spoolman has no filaments.</div>';
    const label = { fill: fidSaving ? 'Gets an ID at the next sync' : 'Would get an ID', none: 'No preset names it', has: 'Has an ID' };
    let last = '';
    for (const r of rows) {
      if (r.state !== last) { html += '<div class="section-label">' + label[r.state] + '</div>'; last = r.state; }
      html += '<div class="fid-row"><div class="who"><b>' + esc(r.name) + '</b><span class="hint">' + esc(r.material || '') + '</span></div>' +
        '<div class="then">' + (r.filament_id ? esc(r.preset || 'no preset of this printer') + ' <span class="pill' + (r.state === 'fill' ? ' accent' : '') + '">' +
        esc(r.filament_id) + '</span>' : '<span class="hint">' + esc(r.why || '') + '</span>') + '</div></div>';
    }
    html += '</div></div>';
    return html;
  }

  async function readSettings() {
    prefs = null;
    try {
      prefs = await call('get_settings');
    } catch (e) {
      toast(e.message, true);
    }
    if (setOpen) render();
  }

  function settingsSheet() {
    const row = (key, label, hint) => '<div class="backup"><label class="switch"><input type="checkbox" data-pref="' + key + '"' +
      (prefs && prefs[key] ? ' checked' : '') + (prefs ? '' : ' disabled') + '> ' + label + '</label><span class="hint">' + hint + '</span></div>';
    return '<div class="drawer wide" id="drawer"><div class="sheet-head"><span class="logo">' + icon('afc') + '</span>' +
      '<div class="grow"><h2>Settings</h2><span class="hint">For every AFC printer.</span></div>' +
      '<button class="btn icon ghost" id="close" title="Close">' + icon('close') + '</button></div><div class="sheet-body">' +
      row('suggest_settings', 'Suggest AFC\'s settings', 'Once a session, a notification offers the settings AFC needs, preheating on a toolchanger, and Klipper\'s motion limits, where a printer\'s presets differ. Nothing changes until you click it.') +
      row('filament_ids', 'Match and save filament IDs', 'Each filament sync gives every Spoolman filament with no filament ID the ID of the preset its vendor and name match, and saves it to Spoolman and AFC, so OrcaSlicer picks each spool\'s preset by that ID. Needs Spoolman.') +
      // The AFC build's print dialog checks the print itself.
      (prefs && !prefs.afc_build ? row('print_checks', 'Check spools and toolheads before printing', 'When a print may run out of filament, has a wet spool, prints a spool outside its temperatures, needs a toolhead or nozzle the printer lacks, or was sliced with another printer preset, Print asks whether to print anyway.') : '') +
      '</div></div>';
  }

  function bindSettings() {
    document.getElementById('close').onclick = () => { setOpen = false; render(); };
    for (const el of document.querySelectorAll('input[data-pref]')) {
      el.onchange = async () => {
        try {
          prefs = await call('set_settings', { [el.dataset.pref]: el.checked });
        } catch (e) {
          toast(e.message, true);
        }
        render();
      };
    }
  }

  function bindFid() {
    document.getElementById('close').onclick = () => { fidOpen = false; render(); };
  }

  // ------------------------------------------------------------------ files, log and updates
  // Official OrcaSlicer's Device tab has no Storage, Assistant or Update page for a plugin's
  // printer, so the AFC tab shows them there as sheets; the AFC build has them on the Device tab.
  let page = '';             // panel: the open one of those sheets: 'files', 'log' or 'updates'
  let pages = null;          // get_pages: what the printer agent has for the log and updates
  let pagesJson = '';
  let filesRoot = 'gcodes';  // the Files sheet's folder: 'gcodes' or 'timelapse'
  let files = null;          // its files, newest first; null while they are read
  const thumbs = {};         // a G-code file's thumbnail by its key, '' for none
  let logDebug = false;      // the Log sheet shows AFC's DEBUG lines too
  let logScrolled = false;   // its lines were scrolled to their end since it opened
  let armed = '';            // the button that asks for a second click, by its data-arm
  let armedTimer = null;
  let windowOpen = false;    // the installer's window is open over the Updates sheet
  let windowKey = '';        // what its answer row was drawn for
  let windowText = '';       // what is typed in its answer box
  let watchedAt = 0;         // when the window last renewed the agent's watch

  function sheets() { return !!state && state.afc_build === false; }

  function pageButtons() {
    if (!sheets()) return '';
    const log = pages && pages.agent_log;
    const problems = log && log.problems ? log.problems.length : 0;
    const newer = pages && ((pages.afc_version && pages.afc_version.newer) || (pages.afc_devices || []).some((d) => d.newer));
    const b = (id, label, title, badge) => '<button class="btn' + (page === id ? ' on' : '') + '" data-page="' + id + '" title="' + title + '">' +
      label + (badge ? '<span class="count">' + badge + '</span>' : '') + '</button>';
    return b('files', 'Files', 'The G-code files and timelapses on the printer', '') +
      b('log', 'Log', 'AFC\'s errors and warnings, and AFC.log', problems || '') +
      b('updates', 'Updates', 'AFC\'s version, and its BridgeBox and BoxTurtle firmware', newer ? '1' : '');
  }

  function closePage() {
    if (windowOpen) closeWindow();
    page = '';
    armed = '';
  }

  function openPage(id) {
    page = page === id ? '' : id;
    runoutOpen = false; fidOpen = false; setOpen = false; selected = null; dryUnit = null; armed = '';
    if (windowOpen && page !== 'updates') closeWindow();
    if (page === 'files') readFiles();
    if (page === 'log') logScrolled = false;
    if (page === 'log' || page === 'updates') readPages();
    render();
  }

  async function readPages() {
    let data;
    try {
      data = await call('get_pages');
    } catch (e) {
      data = { agent: false, hint: e.message };
    }
    const json = JSON.stringify(data);
    if (json === pagesJson) return;
    const before = pages;
    pages = data;
    pagesJson = json;
    if (!page) return;
    // While only the window's screen changed, it alone is drawn again, which keeps what is typed in it.
    const rest = (p) => JSON.stringify(Object.assign({}, p, { window: null }));
    if (windowOpen && before && rest(before) === rest(data) && document.getElementById('win-live') && answerKey() === windowKey) drawWindow();
    else render();
  }

  async function readFiles() {
    const root = filesRoot;
    try {
      const data = await call('list_files', { root: root });
      if (root !== filesRoot) return;
      files = data.rows || [];
    } catch (e) {
      if (root !== filesRoot) return;
      files = [];
      toast(e.message, true);
    }
    if (page !== 'files') return;
    render();
    const wanted = files.filter((f) => f.thumb && !(f.key in thumbs)).map((f) => f.key);
    if (wanted.length) {
      try {
        Object.assign(thumbs, (await call('file_thumbs', { keys: wanted })).thumbs || {});
      } catch (e) { /* the rows keep their icon */ }
    }
    // The metadata of the files past the first ones comes with the next read.
    if (page === 'files' && root === filesRoot && (wanted.length || files.some((f) => f.known === false))) {
      if (files.some((f) => f.known === false)) setTimeout(() => { if (page === 'files' && root === filesRoot) readFiles(); }, 300);
      else render();
    }
  }

  // A button that acts on its second click within a few seconds: Print, Delete, Update, Run.
  function armBtn(key, label, sure, kind, disabled, title) {
    return '<button class="btn sm' + (kind ? ' ' + kind : '') + '" data-arm="' + esc(key) + '"' + (disabled ? ' disabled' : '') +
      (title ? ' title="' + esc(title) + '"' : '') + '>' + (armed === key ? sure : label) + '</button>';
  }

  function arm(key, act) {
    if (armed !== key) {
      armed = key;
      clearTimeout(armedTimer);
      armedTimer = setTimeout(() => { armed = ''; render(); }, 4000);
      render();
      return;
    }
    armed = '';
    clearTimeout(armedTimer);
    act();
  }

  function sheetHead(title, hint) {
    return '<div class="drawer wide" id="drawer"><div class="sheet-head"><span class="logo">' + icon('afc') + '</span>' +
      '<div class="grow"><h2>' + title + '</h2><span class="hint">' + hint + '</span></div>' +
      '<button class="btn icon ghost" id="close" title="Close">' + icon('close') + '</button></div>';
  }

  function pageSheet() {
    if (page === 'files') return sheetHead('Files', 'On the printer, newest first. Print starts a file on the lanes its T numbers name now.') + filesBody() + '</div>';
    if (page === 'log') return sheetHead('Log', 'AFC.log on the printer: AFC\'s errors and warnings since the last Clear, and its last lines.') + logBody() + '</div>';
    return sheetHead('Updates', 'AFC on the printer beside the newest on GitHub, and the firmware of its BridgeBoxes, AMS units, displays and BoxTurtles.') +
      updatesBody() + '</div>';
  }

  function noAgent() {
    return '<div class="sheet-body"><div class="hint">' + esc(pages ? pages.hint : 'Reading…') + '</div></div>';
  }

  function size(bytes) {
    return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(bytes / 1024)) + ' KB';
  }

  function when(seconds) {
    const d = new Date(seconds * 1000);
    return isNaN(d) ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ' +
      d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }

  function filesBody() {
    const tab = (id, label) => '<button class="btn sm' + (filesRoot === id ? ' on' : '') + '" data-root="' + id + '">' + label + '</button>';
    let html = '<div class="sheet-body"><div class="actions tabs">' + tab('gcodes', 'G-code') + tab('timelapse', 'Timelapse') + '</div>';
    if (files === null) html += '<div class="hint">Reading the printer\'s files…</div>';
    else if (!files.length) html += '<div class="hint">' + (filesRoot === 'gcodes' ? 'No G-code files on the printer.' : 'No timelapses on the printer.') + '</div>';
    const gcode = filesRoot === 'gcodes';
    for (const f of files || []) {
      const t = thumbs[f.key];
      const facts = [when(f.modified), size(f.size), f.time ? duration(f.time) : '', f.weight ? grams(f.weight) : ''].filter(Boolean)
        .map((x) => '<span class="nw">' + esc(x) + '</span>').join(' · ');
      html += '<div class="file-row"><div class="thumb">' + (t ? '<img src="' + esc(t) + '" alt="">' : icon(gcode ? 'nozzle' : 'open')) + '</div>' +
        '<div class="who"><b title="' + esc(f.path) + '">' + esc(f.name) + '</b><span class="hint">' + facts + '</span></div><div class="then">' +
        (gcode ? armBtn('print:' + f.path, 'Print', 'Start it?', 'primary') : '') +
        '<button class="btn sm" data-open="' + esc(f.path) + '">Download</button>' + armBtn('delete:' + f.path, 'Delete', 'Delete it?', 'danger') + '</div></div>';
    }
    return html + '</div>';
  }

  function logBody() {
    if (!pages || !pages.agent) return noAgent();
    const log = pages.agent_log || {};
    if (!log.lines) return '<div class="sheet-body"><div class="hint">Reading AFC.log…</div></div>';
    const problems = log.problems || [];
    let html = '<div class="sheet-body"><div class="section-label">Errors and warnings</div>';
    if (!problems.length) html += '<div class="hint">None since the last Clear.</div>';
    for (const p of problems) {
      const bad = p.type === 'error';
      html += '<div class="problem"><span class="pill ' + (bad ? 'bad' : 'warn') + '">' + (bad ? 'Error' : 'Warning') + '</span>' +
        '<span class="text">' + esc(p.text) + (p.count > 1 ? ' <b>×' + p.count + '</b>' : '') + '</span><span class="hint">' + esc(p.time) + '</span></div>';
    }
    const shown = log.lines.filter((l) => logDebug || l[0] !== 'd');
    html += '<div class="section-label log-label">Last lines<label class="switch"><input type="checkbox" id="log-debug"' + (logDebug ? ' checked' : '') +
      '> Debug lines</label></div><div class="log" id="log-lines">' + shown.map((l) => '<div class="lv-' + esc(l[0]) + '">' + esc(l[1]) + '</div>').join('') +
      '</div></div><div class="sheet-foot"><button class="btn" id="log-clear" title="Empty AFC\'s message queue and list only what AFC logs from now on">Clear</button>' +
      '<button class="btn" id="log-download" title="Open AFC.log from the printer in the browser">Download</button></div>';
    return html;
  }

  function devIcon(name) {
    return { ams: 'ams', ams_ht: 'amsht', ams_lite: 'ams', bmcu: 'ams', boxturtle: 'boxturtle' }[name] || 'afc';
  }

  function updatesBody() {
    if (!pages || !pages.agent) return noAgent();
    const v = pages.afc_version || {};
    const inst = pages.afc_installer || {};
    const latest = v.latest || {};
    const branches = Object.keys(latest).map((b) => b + ' ' + latest[b]).join(' · ');
    const counts = [v.units ? v.units + (v.units === 1 ? ' unit' : ' units') : '', v.lanes ? v.lanes + (v.lanes === 1 ? ' lane' : ' lanes') : ''].filter(Boolean).join(' · ');
    let html = '<div class="sheet-body"><div class="section-label">AFC</div><div class="dev-row"><span class="unit-icon">' + icon('afc') + '</span>' +
      '<div class="who"><b>AFC Klipper Add-On</b><span class="hint">' + esc(counts) + '</span></div><div class="then"><span>' + esc(v.installed || 'Not reported') + '</span>' +
      (v.newer ? '<span class="pill accent">Newer on GitHub</span>' : '') + '</div></div>';
    if (branches) html += '<div class="hint">Newest on GitHub: ' + esc(branches) + '</div>';
    html += '<div class="actions">';
    if (inst.running) html += '<button class="btn" id="win-show">Show the ' + (inst.mode === 'install' ? 'installer' : 'updater') + '</button>';
    else if (inst.available) {
      const hint = 'Runs on the printer in a window here. Klipper restarts when it changes AFC\'s files.';
      if (inst.update !== false) html += armBtn('start:update', 'Run updater', 'Run it?', '', false, hint);
      html += armBtn('start:install', 'Run installer', 'Run it?', '', false, hint);
    } else if (inst.why) html += '<span class="hint">' + esc(inst.why) + '</span>';
    if (v.url) html += '<button class="btn ghost" id="afc-github">GitHub</button>';
    html += '</div>';
    const rows = pages.afc_devices || [];
    if (rows.length) html += '<div class="section-label">Firmware</div>';
    for (const d of rows) {
      const facts = [d.model, d.link, d.units, d.address].filter(Boolean).join(' · ');
      const ver = d.version ? d.version + (d.latest && d.newer ? ' → ' + d.latest : '') : d.latest ? 'Newest ' + d.latest : '';
      const tone = d.state === 'failed' ? ' bad' : d.state === 'done' ? ' ok' : '';
      html += '<div class="dev-row"><span class="unit-icon">' + icon(devIcon(d.icon)) + '</span><div class="who"><b>' + esc(d.title) + '</b>' +
        '<span class="hint">' + esc(facts) + '</span>' + (d.message ? '<span class="dev-msg' + tone + '">' + esc(d.message) + '</span>' : '') +
        (d.state === 'running' && d.progress >= 0 ? '<div class="progress"><i style="width:' + Math.min(100, d.progress) + '%"></i></div>' : '') + '</div>' +
        '<div class="then"><span>' + esc(ver) + '</span>' +
        (d.updatable && (d.newer || d.resume) ? armBtn('update:' + d.id, d.resume ? 'Finish' : 'Update', 'Update it?', 'primary', !d.ready,
          d.ready ? '' : 'Not while the printer prints or another update runs') : '') + '</div></div>';
    }
    return html + '</div>';
  }

  // ---- the installer's window: AFC's updater or installer running on the printer
  function answerKey() {
    const w = (pages && pages.window) || {};
    return [!!w.running && !w.away, !!w.password].join();
  }

  function windowLive() {
    const w = (pages && pages.window) || {};
    const term = (w.lines || []).map((runs) => '<div>' + (runs.length ? runs.map((r) => '<span style="color:' + esc(r[0] || 'inherit') +
      (r[2] ? ';background:' + esc(r[2]) : '') + '">' + esc(r[1]) + '</span>').join('') : '&nbsp;') + '</div>').join('');
    const status = w.starting ? 'Starting…' : w.away ? 'Klipper is not answering' : w.running ? 'Running' :
      w.ended === 'restarted' ? 'Klipper restarted, which ended it' : w.result ? w.result + (w.exit_code != null ? ' (exit code ' + w.exit_code + ')' : '') : '';
    const hint = w.hint === 'password' ? (w.password ? 'It asks for a password: type it below. It goes to AFC, not into Klipper\'s log.' :
      'It asks for a password, which can\'t be typed from here.') : w.hint === 'sudo' ? 'sudo asked for a password, which can\'t be typed from here.' : '';
    return '<div class="term" id="win-term">' + term + '</div><div class="win-status"><span>' + esc(status) + '</span>' +
      (w.error ? '<span class="dev-msg bad">' + esc(w.error) + '</span>' : '') + (hint ? '<span class="hint">' + esc(hint) + '</span>' : '') + '</div>' +
      '<div class="actions">' + (w.choices || []).map((c) => '<button class="btn sm" data-answer="' + esc(c[0]) + '">' + esc(c[1]) + '</button>').join('') + '</div>';
  }

  function installerWindow() {
    const w = (pages && pages.window) || {};
    windowKey = answerKey();
    const live = w.running && !w.away;
    const name = w.mode === 'install' ? 'AFC installer' : 'AFC updater';
    return '<div class="modal-back"><div class="modal term-modal"><h2>' + icon('afc') + name + '</h2><div id="win-live">' + windowLive() + '</div>' +
      (live ? '<div class="win-answer"><input id="win-text" type="' + (w.password ? 'password' : 'text') + '" autocomplete="off" placeholder="' +
        (w.password ? 'Password' : 'Answer') + '" value="' + esc(windowText) + '"><button class="btn sm" id="win-send">Send</button></div>' : '') +
      '<div class="actions"><div class="grow"></div>' + (live ? armBtn('stop', 'Stop', 'Stop it?', 'danger') : '') +
      '<button class="btn sm" id="win-close">Close</button></div></div></div>';
  }

  function drawWindow() {
    const term = document.getElementById('win-term');
    const atEnd = !term || term.scrollTop + term.clientHeight >= term.scrollHeight - 4;
    document.getElementById('win-live').innerHTML = windowLive();
    bindWindowLive(atEnd);
  }

  function bindWindowLive(atEnd) {
    const term = document.getElementById('win-term');
    if (term && atEnd) term.scrollTop = term.scrollHeight;
    for (const el of document.querySelectorAll('[data-answer]')) el.onclick = () => installer({ action: 'answer', text: el.dataset.answer });
  }

  async function installer(job) {
    try {
      await call('installer', job);
    } catch (e) {
      toast(e.message, true);
    }
    readPages();
  }

  function openWindow() {
    windowOpen = true;
    watchedAt = Date.now();
    installer({ action: 'watch', on: true });
    render();
  }

  function closeWindow() {
    windowOpen = false;
    windowText = '';
    installer({ action: 'watch', on: false });
  }

  function bindWindow() {
    bindWindowLive(true);
    const text = document.getElementById('win-text');
    const send = () => {
      const w = (pages && pages.window) || {};
      installer({ action: w.password ? 'password' : 'answer', text: windowText });
      windowText = '';
      if (text) text.value = '';
    };
    if (text) {
      text.oninput = () => { windowText = text.value; };
      text.onkeydown = (e) => { if (e.key === 'Enter') send(); };
    }
    const sendBtn = document.getElementById('win-send');
    if (sendBtn) sendBtn.onclick = send;
    document.getElementById('win-close').onclick = () => { closeWindow(); render(); };
  }

  function bindPage() {
    document.getElementById('close').onclick = () => { if (windowOpen) closeWindow(); page = ''; render(); };
    for (const el of document.querySelectorAll('[data-root]')) {
      el.onclick = () => { if (filesRoot !== el.dataset.root) { filesRoot = el.dataset.root; files = null; armed = ''; readFiles(); render(); } };
    }
    for (const el of document.querySelectorAll('[data-open]')) {
      el.onclick = () => call('open_file', { root: filesRoot, path: el.dataset.open }).catch((e) => toast(e.message, true));
    }
    for (const el of document.querySelectorAll('[data-arm]')) {
      const key = el.dataset.arm;
      const [what, rest] = [key.split(':')[0], key.slice(key.indexOf(':') + 1)];
      el.onclick = () => arm(key, () => {
        if (what === 'print') run(() => call('print_file', { path: rest }), 'Printing ' + rest);
        else if (what === 'delete') run(() => call('delete_file', { root: filesRoot, path: rest }), 'Deleted ' + rest).then(readFiles);
        else if (what === 'update') run(() => call('device_update', { device: rest }), 'Update started').then(readPages);
        else if (what === 'start') { openWindow(); installer({ action: 'start', mode: rest }); }
        else if (what === 'stop') installer({ action: 'stop' });
      });
    }
    const debug = document.getElementById('log-debug');
    if (debug) debug.onchange = () => { logDebug = debug.checked; logScrolled = false; render(); };
    const lines = document.getElementById('log-lines');
    if (lines && !logScrolled) { lines.scrollTop = lines.scrollHeight; logScrolled = true; }
    const clear = document.getElementById('log-clear');
    if (clear) clear.onclick = () => run(() => call('clear_log'), 'Cleared').then(() => setTimeout(readPages, 1500));
    const download = document.getElementById('log-download');
    if (download) download.onclick = () => call('open_file', { root: 'logs', path: pages.agent_log.file }).catch((e) => toast(e.message, true));
    const github = document.getElementById('afc-github');
    if (github) github.onclick = () => call('open_github').catch((e) => toast(e.message, true));
    const show = document.getElementById('win-show');
    if (show) show.onclick = openWindow;
    if (windowOpen) bindWindow();
  }

  function bindRunout() {
    const $ = (id) => document.getElementById(id);
    const save = (params, text) => run(() => call('set_runout', params), text);
    $('close').onclick = () => { runoutOpen = false; render(); };
    for (const el of document.querySelectorAll('select[data-runout]')) {
      el.onchange = () => save({ links: [{ lane: el.dataset.runout, runout: el.value }] },
        el.value ? el.dataset.runout + ' runs out onto ' + el.value : el.dataset.runout + ' pauses when it runs out');
    }
    $('ro-backup').onchange = (e) => run(() => call('set_backup', { on: e.target.checked }),
      e.target.checked ? 'Each print gets matching spools as runout lanes' : 'Prints keep the runout lanes picked by hand');
    $('ro-clear').onclick = () => save({ clear: true }, 'Runout lanes cleared');
    $('ro-match').onclick = () => {
      const loaded = lanes().filter((l) => l.has_filament);
      if (!loaded.some((l, i) => loaded.slice(i + 1).some((x) => sameFilament(l, x)))) return toast('No two loaded lanes have the same material and color');
      save({ match: true }, 'Matching spools linked');
    };
    for (const el of document.querySelectorAll('.chain-lane[data-lane]')) {
      el.onclick = () => { runoutOpen = false; selected = el.dataset.lane; render(); };
    }
  }

  function bar(sub, extra) {
    return '<div class="bar"><span class="logo">' + icon('afc') + '</span><div><h1>AFC lanes</h1>' + (sub ? '<div class="sub">' + sub + '</div>' : '') + '</div>' +
      '<div class="grow"></div>' + extra + refreshButton() + '</div>';
  }

  function refreshButton() {
    return '<button class="btn icon ghost" id="refresh" title="Read AFC again">' + icon('refresh') + '</button>';
  }

  function bindBar() {
    const r = document.getElementById('refresh');
    if (r) r.onclick = () => load(true);
  }

  function headsStrip(afc) {
    const heads = new Map();
    for (const name of afc.extruders || []) {
      const idx = extruderIndex(name);
      heads.set(idx >= 0 ? idx : heads.size, null);
    }
    for (const l of afc.lanes) {
      if (l.extruder_index >= 0 && !heads.has(l.extruder_index)) heads.set(l.extruder_index, null);
      if (l.tool_loaded && l.extruder_index >= 0) heads.set(l.extruder_index, l);
    }
    if (heads.size < 2 && !afc.lanes.some((l) => l.tool_loaded)) return '';
    let html = '<div class="section-label">Toolheads</div><div class="heads">';
    for (const [idx, lane] of [...heads.entries()].sort((a, b) => a[0] - b[0])) {
      const active = lane && lane.name === afc.current_lane;
      // The unit the loaded lane comes from, when it has one.
      const unit = lane && lane.unit ? unitByName(lane.unit) : null;
      html += '<div class="head' + (lane ? ' loaded' : '') + (active ? ' active' : '') + '"><span class="head-ic">' + icon('nozzle') + (lane ? spool(lane) : '') + '</span>' +
        '<div style="min-width:0"><div class="label">' + esc(headName(idx)) + (active ? '<span class="pill accent">Active</span>' : '') + '</div>' +
        '<div class="what">' + (lane ? esc([lane.name, lane.material].filter(Boolean).join(' · ')) : '<span class="hint">Empty</span>') + '</div>' +
        (unit ? '<div class="from" title="' + esc(prettyType(unit.type)) + '">' + icon(unitIconName(unit)) + '<span>' + esc(unit.name.replace(/_/g, ' ')) + '</span></div>' : '') +
        '</div></div>';
    }
    return html + '</div>';
  }

  function unitCard(unit) {
    const here = unit.lanes.map(laneByName).filter(Boolean);
    const loaded = here.filter((l) => l.has_filament).length;
    const model = unit.dryer && unit.dryer.model && !/^ace/i.test(unit.dryer.model) ? ' · ' + esc(bambuModel(unit.dryer.model)) : '';
    let html = '<div class="unit"><div class="unit-head">' + unitIcon(unit) +
      '<div><div class="name">' + esc(unit.name.replace(/_/g, ' ')) + '</div><div class="type">' + esc(prettyType(unit.type)) + model +
      ' · ' + loaded + ' of ' + here.length + ' loaded</div></div>' +
      '<div class="grow"></div>' + dryChip(unit) + '</div><div class="lanes">';
    for (const l of here) html += laneTile(l);
    return html + '</div></div>';
  }

  function laneTile(l) {
    const maps = (l.maps || []).length ? l.maps.map((m) => '<span class="tchip">' + esc(m) + '</span>').join('') : '<span class="tchip none">no T</span>';
    let status = '';
    if (l.tool_loaded) status = '<span class="pill ok"><span class="dot"></span>In ' + esc(headName(l.extruder_index)) + '</span>';
    if (l.spool_id) status += '<span class="pill accent" title="Spoolman spool">#' + esc(l.spool_id) + '</span>';
    if (flowK(l)) status += '<span class="pill" title="Flow K (pressure advance) saved on the spool">' + esc(flowK(l)) + '</span>';
    if (l.runout_lane) status += '<span class="pill' + (runoutWarning(l, runoutLane(l)) ? ' warn' : ' runout') + '" title="When ' + esc(l.name) + ' runs out, AFC goes on with ' +
      esc(l.runout_lane) + (runoutWarning(l, runoutLane(l)) ? ' (' + esc(runoutWarning(l, runoutLane(l))) + ')' : '') + '">' + icon('infinite') + esc(l.runout_lane) + '</span>';
    const pct = remaining(l);
    const where = l.extruder_index >= 0 ? '<span class="where" title="Feeds ' + esc(headName(l.extruder_index)) + '">' + icon('nozzle') + esc(headName(l.extruder_index)) + '</span>' : '';
    return '<div class="lane' + (l.has_filament ? '' : ' empty') + (l.tool_loaded ? ' in-tool' : '') + (l.name === selected ? ' selected' : '') +
      '" data-lane="' + esc(l.name) + '" style="' + tint(l) + '">' +
      '<div class="lane-top">' + reel(l) + '<div class="lane-id"><div class="lane-name"><span>' + esc(l.name) + '</span>' + maps + '</div>' +
      '<div class="lane-sub" title="' + esc(l.filament_name || '') + '">' + esc(laneSubtitle(l)) + '</div></div></div>' +
      '<div class="lane-foot"><span>' + (pct >= 0 ? '<b>' + grams(l.weight) + '</b> · <span class="' + (pct < 5 ? 'out' : pct < 15 ? 'low' : '') + '">' + Math.round(pct) + '%</span>' : l.has_filament ? 'No weight' : '') + '</span>' + where + '</div>' +
      (status ? '<div class="lane-meta">' + status + '</div>' : '') +
      '</div>';
  }

  // ------------------------------------------------------------------ dryer
  // Drying spools inside a closed unit, after Bambu Lab's drying table for the AMS HT (PLA and PETG match its
  // AMS 2 Pro column too). A unit with a lower ceiling (ACE 55 °C, AMS 2 Pro 65 °C) dries at its ceiling instead.
  const DRY_PRESETS = [
    { m: 'PLA', t: 45, h: 12 }, { m: 'PETG', t: 65, h: 12 }, { m: 'TPU', t: 75, h: 18 }, { m: 'ABS', t: 80, h: 8 },
    { m: 'ASA', t: 80, h: 8 }, { m: 'PC', t: 80, h: 8 }, { m: 'PA', t: 85, h: 12 }, { m: 'PVA', t: 85, h: 18 },
  ];
  const DRY_ALIASES = { PA6: 'PA', PA11: 'PA', PA12: 'PA', PAHT: 'PA', NYLON: 'PA', PCTG: 'PETG' };

  function bambuModel(m) { return ({ ams2: 'AMS 2 Pro', ht: 'AMS HT', ams1: 'AMS', boxed: 'AMS', lite: 'AMS lite' })[m] || m; }

  function duration(sec) {
    sec = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
    return h ? h + ' h' + (m ? ' ' + m + ' min' : '') : m + ' min';
  }

  function climate(d) {
    const parts = [];
    if (d.temperature >= 0) parts.push(Math.round(d.temperature) + ' °C');
    if (d.humidity >= 0) parts.push(Math.round(d.humidity) + '% RH');
    return parts.join(' · ');
  }

  // The unit's temperature and humidity with their icons, or '' with no reading.
  function climateIcons(d, cls) {
    let html = '';
    if (d.temperature >= 0) html += '<span title="Temperature in the unit">' + icon('temp') + Math.round(d.temperature) + ' °C</span>';
    if (d.humidity >= 0) html += '<span title="Relative humidity in the unit">' + icon('humidity') + Math.round(d.humidity) + '%</span>';
    return html ? '<span class="' + cls + '">' + html + '</span>' : '';
  }

  // An ACE reports a start on its next status poll, a few seconds after the start
  // command, so for a while after one the unit shows as starting.
  function dryStartingFor(unit) {
    if (!dryStarting || dryStarting.unit !== unit.name) return false;
    if (unit.dryer && unit.dryer.drying) {
      dryStarting = null;
      return false;
    }
    if (Date.now() > dryStarting.until) {
      dryStarting = null;
      toast(unit.name.replace(/_/g, ' ') + ' has not reported drying. Check the unit and try again.', true);
      return false;
    }
    return true;
  }

  function dryChip(unit) {
    const d = unit.dryer;
    if (!d) return '';
    if (!d.drying && dryStartingFor(unit)) {
      return '<button class="dry-chip on" data-dry="' + esc(unit.name) + '" title="Starting: open the dryer">' +
        icon('dry') + 'Starting at ' + Math.round(dryStarting.temp) + ' °C</button>';
    }
    if (d.drying) {
      return climateIcons(d, 'climate') + '<button class="dry-chip on" data-dry="' + esc(unit.name) + '" title="Drying: open the dryer">' +
        icon('dry') + Math.round(d.target) + ' °C · ' + duration(d.remaining_s) + ' left</button>';
    }
    return climateIcons(d, 'climate') +
      '<button class="btn sm" data-dry="' + esc(unit.name) + '"' + (d.online ? '' : ' disabled title="The unit is offline"') + '>' + icon('dry') + 'Dry</button>';
  }

  function dryKey(material) {
    const key = materialKey(material);
    return DRY_ALIASES[key] || key;
  }

  function presetFor(material, max) {
    const key = dryKey(material);
    const p = DRY_PRESETS.find((x) => x.m === key) || DRY_PRESETS[0];
    return { material: p.m, temp: Math.min(p.t, max), hours: p.h, ideal: p.t };
  }

  function openDry(name) {
    const unit = unitByName(name);
    if (!unit || !unit.dryer) return;
    const counts = {};
    for (const ln of unit.lanes) {
      const l = laneByName(ln);
      const k = l && l.has_filament ? dryKey(l.material) : '';
      if (k) counts[k] = (counts[k] || 0) + 1;
    }
    const common = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0] || 'PLA';
    dryForm = Object.assign(presetFor(common, unit.dryer.max_temp || 85), { rotate: false });
    dryUnit = name;
    selected = null;
    editorDirty = false;
    render();
  }

  function dryPopup(unit) {
    const d = unit.dryer;
    const max = Math.round(d.max_temp || 85);
    const f = dryForm || presetFor('PLA', max);
    const model = d.model ? (/^ace/i.test(d.model) ? d.model : bambuModel(d.model)) : prettyType(unit.type);
    const lanesHere = unit.lanes.map(laneByName).filter(Boolean);
    const inUse = lanesHere.filter((l) => l.tool_loaded).length;
    const mats = new Set(lanesHere.filter((l) => l.has_filament).map((l) => dryKey(l.material)).filter(Boolean));
    let body;
    if (d.drying) {
      const total = d.duration_s > 0 ? d.duration_s : 0;
      const pct = total ? Math.max(0, Math.min(100, 100 * (1 - d.remaining_s / total))) : 0;
      body = '<div class="dry-live"><div class="dry-big">' + icon('dry') + Math.round(d.target) + ' °C</div>' +
        '<div><div>' + duration(d.remaining_s) + ' left' + (total ? ' of ' + duration(total) : '') + '</div>' +
        '<div class="hint">' + esc(climate(d) || 'No reading yet') + (d.rotate ? ' · spools turning' : '') + '</div></div></div>' +
        (total ? '<div class="meter"><i style="width:' + pct.toFixed(0) + '%"></i></div>' : '') +
        (d.note ? '<div class="pill warn" style="margin-top:10px">' + esc(d.note) + '</div>' : '') +
        '<div class="actions"><div class="grow"></div><button class="btn ghost" id="dry-close">Close</button>' +
        '<button class="btn danger" id="dry-stop">Stop drying</button></div>';
    } else if (dryStartingFor(unit)) {
      body = '<div class="dry-live"><div class="dry-big">' + icon('dry') + Math.round(dryStarting.temp) + ' °C</div>' +
        '<div><div>Starting the dryer…</div><div class="hint">' + esc(climate(d) || 'Waiting for the unit') + '</div></div></div>' +
        '<div class="actions"><div class="grow"></div><button class="btn ghost" id="dry-close">Close</button></div>';
    } else {
      body = (climateIcons(d, 'dry-climate') || '<div class="dry-climate">No temperature or humidity reading</div>') +
        '<div class="presets">' + DRY_PRESETS.map((p) => '<button class="preset' + (f.material === p.m ? ' cur' : '') + (mats.has(p.m) ? ' here' : '') +
          '" data-preset="' + p.m + '"' + (p.t > max ? ' title="' + p.m + ' usually dries at ' + p.t + ' °C"' : '') + '><b>' + p.m + '</b>' +
          '<span' + (p.t > max ? ' class="capped"' : '') + '>' + Math.min(p.t, max) + ' °C · ' + p.h + ' h</span></button>').join('') + '</div>' +
        (f.material && f.ideal > max ? '<div class="hint dry-cap">The ' + esc(model) + ' dries at ' + max + ' °C at most. ' + esc(f.material) +
          ' usually dries at ' + f.ideal + ' °C, so it may not dry fully.</div>' : '') +
        '<div class="form">' +
        '<div class="field"><label>Temperature (°C, up to ' + max + ')</label><input id="dry-temp" type="number" min="35" max="' + max + '" step="1" value="' + esc(f.temp) + '"></div>' +
        '<div class="field"><label>Time (hours)</label><input id="dry-hours" type="number" min="0.5" max="48" step="0.5" value="' + esc(f.hours) + '"></div>' +
        '<label class="field wide check"><input type="checkbox" id="dry-rotate"' + (f.rotate ? ' checked' : '') + '> Turn the spools while drying' +
        '<span class="hint">AFC skips turning while a lane is loaded to the hub or a toolhead' + (inUse ? ' (' + inUse + ' in a toolhead now)' : '') + '.</span></label>' +
        '</div>' +
        (d.note ? '<div class="pill warn" style="margin-top:10px">' + esc(d.note) + '</div>' : '') +
        '<div class="hint dry-foot">Presets are for drying spools inside the unit; check the spool\'s label.</div>' +
        '<div class="actions"><div class="grow"></div>' +
        '<button class="btn ghost" id="dry-close">Cancel</button><button class="btn primary" id="dry-start">Start drying</button></div>';
    }
    return '<div class="modal-back" id="dry-back"><div class="modal" id="dry-modal" role="dialog">' +
      '<h2>' + unitIcon(unit) + 'Dry ' + esc(unit.name.replace(/_/g, ' ')) +
      '<span class="hint">' + esc(model) + '</span></h2>' + body + '</div></div>';
  }

  function bindDry(unit) {
    const $ = (id) => document.getElementById(id);
    const close = () => { dryUnit = null; dryForm = null; render(); };
    $('dry-close').onclick = close;
    $('dry-back').onclick = (e) => { if (e.target.id === 'dry-back') close(); };
    const max = Math.round(unit.dryer.max_temp || 85);
    if (unit.dryer.drying) {
      $('dry-stop').onclick = async () => {
        await run(() => call('dry', { unit: unit.name, action: 'stop' }).then((data) => {
          // The unit may report the stop a few seconds later; the card catches up on the next read.
          if (data && !data.error) {
            dryUnit = null;
            dryForm = null;
            setTimeout(() => load(true), 1500);
          }
          return data;
        }), 'Dryer stopped');
      };
      return;
    }
    if (!$('dry-start')) return;  // starting: only Close
    for (const el of document.querySelectorAll('[data-preset]')) {
      el.onclick = () => { dryForm = Object.assign(presetFor(el.dataset.preset, max), { rotate: $('dry-rotate').checked }); render(); };
    }
    const keep = () => {
      dryForm = { material: '', temp: parseFloat($('dry-temp').value), hours: parseFloat($('dry-hours').value), rotate: $('dry-rotate').checked };
    };
    for (const id of ['dry-temp', 'dry-hours', 'dry-rotate']) $(id).addEventListener('change', keep);
    $('dry-start').onclick = async () => {
      keep();
      const temp = Math.round(dryForm.temp), minutes = Math.round(dryForm.hours * 60);
      if (!(temp >= 35 && temp <= max)) return toast('Temperature must be 35-' + max + ' °C', true);
      if (!(minutes >= 1 && minutes <= 2880)) return toast('Time must be up to 48 hours', true);
      await run(() => call('dry', { unit: unit.name, action: 'start', temp: temp, minutes: minutes, rotate: dryForm.rotate }).then((data) => {
        if (data && !data.error) {
          dryStarting = { unit: unit.name, temp: temp, until: Date.now() + 30000 };
          setTimeout(() => load(true), 1500);
        }
        return data;
      }), 'Drying ' + unit.name.replace(/_/g, ' ') + ' at ' + temp + ' °C');
    };
  }

  const MATERIALS = ['PLA', 'PLA+', 'PLA-CF', 'PETG', 'PETG-CF', 'ABS', 'ASA', 'TPU', 'PA', 'PA-CF', 'PC', 'PVA', 'HIPS', 'PET', 'PPS'];

  function editor(l) {
    const maxTool = Math.max(state.afc.max_tool, (l.maps || []).reduce((a, m) => Math.max(a, +m.slice(1) || 0), 0));
    let tOptions = '';
    for (let t = 0; t <= maxTool; t++) {
      const owner = state.afc.lanes.find((x) => (x.maps || []).includes('T' + t));
      tOptions += '<option value="T' + t + '"' + ((l.maps || [])[0] === 'T' + t ? ' selected' : '') + '>T' + t + (owner && owner.name !== l.name ? ' (now ' + esc(owner.name) + ')' : '') + '</option>';
    }
    const color = hexOk(l.color) ? l.color : '#FFFFFF';
    return '<div class="drawer" id="drawer"><div class="sheet-head">' + spool(l) +
      '<div class="grow"><h2>' + esc(l.name) + '</h2><span class="hint">' + esc(l.unit.replace(/_/g, ' ')) + (l.extruder_index >= 0 ? ' · feeds ' + esc(headName(l.extruder_index)) : '') + '</span></div>' +
      '<button class="btn icon ghost" id="close" title="Close">' + icon('close') + '</button></div>' +
      '<div class="sheet-body"><div class="form">' +
      '<div class="field"><label>Color</label><div class="color-row"><input type="color" id="f-colorpick" value="' + esc(color) + '"><input id="f-color" value="' + esc(color) + '" maxlength="7"></div></div>' +
      '<div class="field"><label>Material</label><input id="f-material" list="materials" value="' + esc(l.material || '') + '"><datalist id="materials">' + MATERIALS.map((m) => '<option value="' + m + '">').join('') + '</datalist></div>' +
      '<div class="field"><label>Remaining (g)</label><input id="f-weight" type="number" min="0" step="1" value="' + esc(Math.round(l.weight || 0)) + '"></div>' +
      '<div class="field"><label>Tool (T number)</label><select id="f-map">' + (l.maps && l.maps.length ? '' : '<option value="">none</option>') + tOptions + '</select></div>' +
      '<div class="field wide"><label>When it runs out</label><select id="f-runout">' + runoutOptions(l) + '</select>' +
      '<span class="hint" id="f-runout-hint">' + esc(runoutHint(l, runoutLane(l))) + '</span></div>' +
      '<div class="field"><label>Nozzle °C</label><input id="f-nozzle" type="number" min="0" max="500" value="' + esc(l.nozzle_temp || '') + '"></div>' +
      '<div class="field"><label>Bed °C</label><input id="f-bed" type="number" min="0" max="200" value="' + esc(l.bed_temp || '') + '"></div>' +
      '<div class="field wide"><label>Spoolman spool ID' + (state.afc.spoolman ? '' : ' (Spoolman is not set up in AFC)') + '</label>' +
      '<div class="color-row"><input id="f-spool" type="number" min="0" step="1" value="' + esc(l.spool_id || '') + '" placeholder="none">' +
      (state.afc.spoolman_url ? '<button class="btn" id="open-spool"' + (l.spool_id ? '' : ' disabled') + ' title="Open this spool in Spoolman">' + icon('open') + 'Open in Spoolman</button>' : '') + '</div>' +
      '<span class="hint">Setting a spool ID makes AFC fill color, material and weight from Spoolman.' +
      (flowK(l) ? ' The spool\'s saved flow K (pressure advance) is ' + esc(flowK(l).slice(2)) + '.' : '') + '</span></div>' +
      '</div>' +
      '<div class="lane-actions">' +
      '<button class="btn" id="act-load"' + (l.has_filament && !l.tool_loaded ? '' : ' disabled') + ' title="CHANGE_TOOL: swap this lane into its toolhead">' + icon('load') + 'Load</button>' +
      '<button class="btn" id="act-unload"' + (l.tool_loaded ? '' : ' disabled') + ' title="TOOL_UNLOAD: pull it out of the toolhead">' + icon('unload') + 'Unload</button>' +
      '<button class="btn danger" id="act-eject"' + (l.has_filament && !l.tool_loaded ? '' : ' disabled') + ' title="LANE_UNLOAD: retract it out of the unit">' + icon('eject') + 'Eject</button></div></div>' +
      '<div class="sheet-foot"><button class="btn primary" id="save" disabled>Save</button></div></div>';
  }

  function runoutHint(l, to) {
    if (!to) return 'AFC pauses the print.';
    const warn = runoutWarning(l, to);
    return 'AFC loads ' + to.name + (to.extruder_index !== l.extruder_index && to.extruder_index >= 0 ? ' into ' + headName(to.extruder_index) : '') +
      ' and keeps printing.' + (warn ? ' Careful: ' + warn + '.' : '');
  }

  function bindEditor(l) {
    const $ = (id) => document.getElementById(id);
    const save = $('save');
    const dirty = () => { editorDirty = true; save.disabled = false; };
    $('f-runout').addEventListener('change', () => { $('f-runout-hint').textContent = runoutHint(l, laneByName($('f-runout').value)); });
    for (const id of ['f-color', 'f-material', 'f-weight', 'f-map', 'f-runout', 'f-nozzle', 'f-bed', 'f-spool']) {
      $(id).addEventListener('input', dirty);
      $(id).addEventListener('change', dirty);
    }
    $('f-colorpick').addEventListener('input', () => { $('f-color').value = $('f-colorpick').value.toUpperCase(); dirty(); });
    $('f-color').addEventListener('input', () => { if (hexOk($('f-color').value)) $('f-colorpick').value = $('f-color').value; });
    $('close').onclick = () => { selected = null; editorDirty = false; render(); };
    const open = $('open-spool');
    if (open) open.onclick = () => call('open_spoolman', { spool_id: l.spool_id }).catch((e) => toast(e.message, true));

    save.onclick = async () => {
      const changes = {};
      const spoolVal = $('f-spool').value.trim();
      const spoolId = spoolVal === '' ? 0 : parseInt(spoolVal, 10);
      if (spoolId !== (l.spool_id || 0)) {
        // Spoolman owns the rest once a spool is linked; send the ID alone.
        changes.spool_id = spoolId;
      } else {
        const color = $('f-color').value.trim().toUpperCase();
        if (!hexOk(color)) return toast('Color must look like #RRGGBB', true);
        if (color !== (l.color || '').toUpperCase()) changes.color = color;
        const material = $('f-material').value.trim();
        if (material && material !== l.material) changes.material = material;
        const weight = parseFloat($('f-weight').value);
        if (!isNaN(weight) && Math.round(weight) !== Math.round(l.weight || 0)) changes.weight = weight;
        const map = $('f-map').value;
        if (map && map !== (l.maps || [])[0]) changes.map = map;
        const runout = $('f-runout').value;
        if (runout !== (l.runout_lane || '')) changes.runout = runout;
        const nozzle = parseInt($('f-nozzle').value, 10);
        if (!isNaN(nozzle) && nozzle !== l.nozzle_temp) changes.nozzle_temp = nozzle;
        const bed = parseInt($('f-bed').value, 10);
        if (!isNaN(bed) && bed !== l.bed_temp) changes.bed_temp = bed;
      }
      if (!Object.keys(changes).length) { editorDirty = false; save.disabled = true; return; }
      await run(() => call('edit_lane', { lane: l.name, changes: changes }), changes.spool_id !== undefined ? 'Spool linked; AFC is pulling it from Spoolman' : 'Saved to AFC');
      editorDirty = false;
    };

    const action = (name) => async () => {
      // AFC runs the move on its own; the cards follow it on the next reads.
      await run(() => call('lane_action', { lane: l.name, action: name }), { load: 'Loading ', unload: 'Unloading ', eject: 'Ejecting ' }[name] + l.name);
    };
    $('act-load').onclick = action('load');
    $('act-unload').onclick = action('unload');
    $('act-eject').onclick = action('eject');
  }

  async function run(fn, okText) {
    if (busy) return;
    busy = true;
    $app.classList.add('busy');
    try {
      const data = await fn();
      if (data && data.afc) state = data.project ? data : Object.assign({}, state, { afc: data.afc, connected: data.connected });
      if (data && data.error) toast(data.error, true);
      else if (okText) toast(okText);
    } catch (e) {
      toast(e.message, true);
    } finally {
      busy = false;
      $app.classList.remove('busy');
      render();
    }
  }

  // ================================================================== print
  function filaments() { return (state && state.project && state.project.filaments) || []; }

  function resetMapping() {
    mapping = {};
    const sug = (state && state.project && state.project.suggestion) || [];
    filaments().forEach((f, i) => { if (f.used) mapping[f.id] = sug[i] || ''; });
  }

  function rowWarnings(f) {
    const out = [];
    const laneName = mapping[f.id];
    if (!laneName) return [['bad', 'Pick a lane']];
    const l = laneByName(laneName);
    if (!l) return [['bad', 'Lane is gone']];
    if (!l.has_filament) out.push(['bad', laneName + ' is empty']);
    const dup = filaments().filter((o) => o.used && o.id !== f.id && mapping[o.id] === laneName);
    if (dup.length && !state.afc.multiple_mapping) out.push(['bad', 'Also picked for ' + dup.map((o) => 'T' + o.id).join(', ') + '; AFC multiple tool mapping is off']);
    if (l.material && f.type && materialKey(l.material) !== materialKey(f.type)) out.push(['warn', 'Lane has ' + l.material + ', the plate uses ' + f.type]);
    if (f.grams > 0 && l.weight > 0 && l.weight < f.grams) out.push(['warn', 'Needs ' + grams(f.grams) + ', about ' + grams(l.weight) + ' left']);
    if (l.has_filament && colorDistance(l.color, f.color) > 120) out.push(['', 'Different color']);
    // The slot was sliced with the pressure advance of the spool it was synced from.
    if (l.has_filament && f.spool_pa >= 0 && typeof l.flow_k === 'number' && Math.abs(f.spool_pa - l.flow_k) > 1e-6)
      out.push(['', 'Sliced with K ' + +f.spool_pa.toFixed(4) + ', this spool has ' + flowK(l)]);
    return out;
  }

  function renderPrint() {
    const afc = state && state.afc;
    if (!afc || !afc.present || !afc.lanes.length) {
      $app.innerHTML = '<div class="empty-state"><div class="big">AFC is not answering</div>Continue to print with the lanes AFC has mapped now.</div>' +
        '<div class="footer"><div class="grow"></div><button class="btn" id="cancel">Cancel</button><button class="btn primary" id="skip">Continue</button></div>';
      document.getElementById('cancel').onclick = () => finish('cancel');
      document.getElementById('skip').onclick = () => finish('continue');
      return;
    }
    const fils = filaments();
    const used = fils.filter((f) => f.used);
    let blocking = false;
    let rows = '';
    for (const f of [...used, ...fils.filter((x) => !x.used)]) {
      const warns = f.used ? rowWarnings(f) : [];
      if (warns.some((w) => w[0] === 'bad')) blocking = true;
      const l = laneByName(mapping[f.id]);
      rows += '<div class="map-row' + (f.used ? '' : ' unused') + '">' +
        '<div class="fil">' + swatch(f.color) + '<div style="min-width:0"><div class="t">T' + f.id + ' · ' + esc(f.type || '?') + '</div>' +
        '<div class="s" title="' + esc(f.preset) + '">' + (f.used ? (f.grams > 0 ? grams(f.grams) + ' · ' : '') + esc(f.preset || '') : 'Not used on this plate') + '</div></div></div>' +
        '<div class="arrow">' + icon('arrow') + '</div>' +
        (f.used ? picker(f, l) : '<div class="hint">—</div>') +
        '<div class="warns">' + warns.map((w) => '<span class="pill ' + w[0] + '">' + esc(w[1]) + '</span>').join('') + '</div></div>';
    }

    $app.innerHTML =
      '<div class="bar"><span class="logo">' + icon('afc') + '</span><div><h1>Match filaments to AFC lanes</h1><div class="sub">' + used.length + ' filament' + (used.length === 1 ? '' : 's') + ' on this plate · ' +
      afc.lanes.filter((x) => x.has_filament).length + ' loaded lanes in ' + laneUnits().length + ' unit' + (laneUnits().length === 1 ? '' : 's') + '</div></div>' +
      '<div class="grow"></div><button class="btn" id="auto" title="Match by material, then color">Auto match</button>' +
      refreshButton() + '</div>' +
      '<div class="scroll" id="scroll">' + summary(used) +
      (state.project.sliced ? '' : '<div class="summary"><span class="pill warn">Slice the plate to see grams and which filaments it uses</span></div>') +
      '<div class="map-head"><div>Plate filament</div><div></div><div>AFC lane</div></div>' + rows + '</div>' +
      printOptions() +
      '<div class="footer"><span class="hint">' + (UPLOAD_ONLY ? 'Applying sets each T number to its lane with SET_MAP now; AFC keeps it until a print ends.' :
        'Applying sets each T number to its lane with SET_MAP.') + '</span><div class="grow"></div>' +
      '<button class="btn" id="cancel">Cancel</button>' +
      (UPLOAD_ONLY ? '<button class="btn" id="skip" title="Upload and leave AFC\'s T map as it is">Upload without lanes</button>' :
        '<button class="btn" id="skip" title="Print with the T map AFC has now">Keep current map</button>') +
      '<button class="btn primary" id="apply"' + (blocking ? ' disabled' : '') + '>' +
        (UPLOAD_ONLY ? 'Apply and upload' : 'Apply and continue') + '</button></div>';

    document.getElementById('auto').onclick = () => { resetMapping(); render(); };
    document.getElementById('refresh').onclick = () => load(true);
    document.getElementById('cancel').onclick = () => finish('cancel');
    document.getElementById('skip').onclick = () => proceed(false);
    document.getElementById('apply').onclick = () => proceed(true);
    for (const el of document.querySelectorAll('.print-opts input[data-opt]')) {
      el.onchange = () => { u1Print[el.dataset.opt] = el.checked; };
    }
    for (const el of document.querySelectorAll('.pick-btn')) {
      el.onclick = (e) => { e.stopPropagation(); const id = +el.dataset.fil; openMenu = openMenu === id ? null : id; render(); };
    }
    for (const el of document.querySelectorAll('.opt[data-lane]')) {
      el.onclick = (e) => {
        e.stopPropagation();
        if (el.classList.contains('disabled')) return;
        mapping[+el.dataset.fil] = el.dataset.lane;
        openMenu = null;
        render();
      };
    }
  }

  function picker(f, l) {
    let html = '<div class="pick"><button class="pick-btn" data-fil="' + f.id + '">' + spool(l) +
      '<div class="txt"><div class="l1">' + (l ? esc(l.name) + ' · ' + esc(l.material || '?') : 'Pick a lane') + '</div>' +
      '<div class="l2">' + (l ? esc(l.unit.replace(/_/g, ' ')) + (l.weight > 0 ? ' · ' + grams(l.weight) + ' left' : '') + (l.extruder_index >= 0 ? ' · ' + esc(headName(l.extruder_index)) : '') + (flowK(l) ? ' · ' + esc(flowK(l)) : '') : '') + '</div></div>' +
      '<span class="caret">▾</span></button>';
    if (openMenu === f.id) {
      html += '<div class="menu">';
      for (const unit of laneUnits()) {
        html += '<div class="grp">' + icon(unitIconName(unit)) + esc(unit.name.replace(/_/g, ' ')) + ' · ' + esc(prettyType(unit.type)) + '</div>';
        for (const name of unit.lanes) {
          const x = laneByName(name);
          if (!x) continue;
          const takenBy = filaments().filter((o) => o.used && o.id !== f.id && mapping[o.id] === name).map((o) => 'T' + o.id);
          html += '<div class="opt' + (x.has_filament ? '' : ' disabled') + (mapping[f.id] === name ? ' cur' : '') + '" data-fil="' + f.id + '" data-lane="' + esc(name) + '">' +
            spool(x, true) + '<div class="txt"><div class="l1">' + esc(name) + ' · ' + esc(x.has_filament ? (x.material || '?') : 'empty') +
            '</div><div class="l2">' + esc([x.vendor, x.weight > 0 && x.has_filament ? grams(x.weight) : '',
              x.extruder_index >= 0 ? headName(x.extruder_index) : '', x.has_filament ? flowK(x) : '',
              takenBy.length ? 'used by ' + takenBy.join(', ') : ''].filter(Boolean).join(' · ')) + '</div></div>' +
            (x.maps || []).map((m) => '<span class="tchip">' + esc(m) + '</span>').join('') + '</div>';
        }
      }
      html += '</div>';
    }
    return html + '</div>';
  }

  // Toolheads that will swap filament mid-print: more than one picked lane feeds them.
  function summary(used) {
    const perHead = new Map();
    for (const f of used) {
      const l = laneByName(mapping[f.id]);
      if (!l || l.extruder_index < 0) continue;
      if (!perHead.has(l.extruder_index)) perHead.set(l.extruder_index, new Set());
      perHead.get(l.extruder_index).add(l.name);
    }
    const units = new Set(used.map((f) => (laneByName(mapping[f.id]) || {}).unit).filter(Boolean));
    let chips = '<span class="pill accent">' + units.size + ' unit' + (units.size === 1 ? '' : 's') + ' in use</span>';
    for (const [idx, set] of [...perHead.entries()].sort((a, b) => a[0] - b[0])) {
      if (set.size > 1) chips += '<span class="pill warn" title="AFC swaps filament in this toolhead during the print">' + esc(headName(idx)) + ' swaps between ' + esc([...set].join(', ')) + '</span>';
      else chips += '<span class="pill ok">' + esc(headName(idx)) + ': ' + esc([...set][0]) + '</span>';
    }
    return '<div class="summary">' + chips + '</div>';
  }

  // The U1's own print popup offers these three; they ride along with the lane map.
  const U1_OPTIONS = [
    ['flow_calibrate', 'Extrusion flow calibration', 'Calibrates flow compensation before the print'],
    ['time_lapse_camera', 'Time-lapse camera', 'Records a time-lapse of the print'],
    ['bed_level', 'Auto leveling', 'Levels the bed before the print'],
  ];

  function printOptions() {
    if (!u1Print) return '';
    return '<div class="print-opts"><span class="lbl"' + (UPLOAD_ONLY ? ' title="Written into the file, so they hold however it is started">U1 print options, saved in the file' : '>U1 print options') + '</span>' +
      U1_OPTIONS.map(([key, label, tip]) => '<label class="switch" title="' + esc(tip) + '"><input type="checkbox" data-opt="' + key + '"' +
        (u1Print[key] ? ' checked' : '') + '><span>' + esc(label) + '</span></label>').join('') + '</div>';
  }

  // An upload writes the switches into the file. Otherwise the printer gets them
  // now, as its own popup would set them.
  async function setPrintOptions() {
    if (!u1Print || UPLOAD_ONLY || u1SetFailed) return true;
    const now = (state && state.afc && state.afc.u1_print) || {};
    if (U1_OPTIONS.every(([key]) => !!now[key] === !!u1Print[key])) return true;
    let error = '';
    try {
      const data = await call('set_print_options', u1Print);
      error = (data && data.error) || '';
    } catch (e) {
      error = e.message;
    }
    if (!error) return true;
    u1SetFailed = true;
    toast('The printer did not take the U1 print options: ' + error + '. Continue again to print without them.', true);
    return false;
  }

  async function proceed(applyMap) {
    if (busy) return;
    busy = true;
    $app.classList.add('busy');
    try {
      if (applyMap) {
        const pairs = filaments().filter((f) => f.used).map((f) => ({ tool: f.id, lane: mapping[f.id] }));
        const data = await call('apply_mapping', { mapping: pairs, idle_only: UPLOAD_ONLY });
        if (data && data.error) {
          toast(data.error, true);
          return;
        }
      }
      if (!(await setPrintOptions())) return;
      await finish('continue');
    } catch (e) {
      toast(e.message, true);
    } finally {
      busy = false;
      $app.classList.remove('busy');
    }
  }

  function finish(action) {
    return call('finish_print_mapping', { action: action, u1_print: action === 'continue' ? u1Print : null })
      .catch((e) => toast(e.message, true));
  }

  document.addEventListener('click', () => {
    if (openMenu !== null) { openMenu = null; render(); }
  });

  // ------------------------------------------------------------------ start
  (function start(tries) {
    if (window.orca || tries <= 0) {
      if (window.orca) window.orca.onMessage(onAnswer);
      return load(true);
    }
    setTimeout(() => start(tries - 1), 100);
  })(30);
  if (VIEW === 'panel') {
    setInterval(() => {
      // A wait that ran out shows the form again even when the poll brings nothing new.
      if (dryStarting && Date.now() > dryStarting.until) render();
      const dryEditing = dryUnit && !((unitByName(dryUnit) || {}).dryer || {}).drying && !(dryStarting && dryStarting.unit === dryUnit);
      if (document.hidden || busy || editorDirty || dryEditing || pending.size) return;
      load(true).then(() => { if (page === 'log' || (page === 'updates' && !windowOpen)) readPages(); });
    }, 5000);
    setInterval(() => {
      if (!windowOpen || document.hidden || pending.size) return;
      // The agent reads the installer's log while a window renews its watch.
      if (Date.now() - watchedAt > 5000) {
        watchedAt = Date.now();
        installer({ action: 'watch', on: true });
      } else readPages();
    }, 1000);
  }
})();
