'use strict';
// Todo el texto que viene de dispositivos/usuarios se inserta con textContent (nunca innerHTML) para evitar XSS.
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
let me = null, ws = null, info = {}, devices = new Map(), rules = [], summary = [];
const cards = new Map();

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k.includes('-')) el.setAttribute(k, v);
    else el[k] = v;
  }
  for (const c of kids.flat(Infinity)) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

async function api(path, { method = 'GET', body } = {}) {
  const r = await fetch('/api' + path, {
    method, headers: { 'X-HomeKit': '1', 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = (r.headers.get('content-type') || '').includes('json') ? await r.json() : null;
  if (r.status === 401 && path !== '/auth/login') { showLogin(); throw new Error('Sesión caducada'); }
  if (!r.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map(e => e.msg).join('; ') : r.statusText);
  }
  return data;
}

function toast(msg, error = false) {
  const t = $('#toast');
  t.textContent = msg; t.className = error ? 'show error' : 'show';
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.className = ''), 3500);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const isAdmin = () => me && me.role === 'admin';
const fmt = (v, unit) => v == null ? '—' : typeof v === 'boolean' ? (v ? 'Sí' : 'No')
  : `${typeof v === 'number' ? v.toLocaleString('es-ES', { maximumFractionDigits: 2 }) : v}${unit ? ' ' + unit : ''}`;
const PROPS = { state: 'Encendido', brightness: 'Brillo', color_temp: 'Tono', temperature: 'Temperatura', humidity: 'Humedad',
  occupancy: 'Movimiento', presence: 'Presencia', contact: 'Cerrado', battery: 'Batería', power: 'Consumo', energy: 'Energía total',
  voltage: 'Tensión', current: 'Corriente', illuminance: 'Luz ambiente', linkquality: 'Señal', water_leak: 'Fuga de agua', smoke: 'Humo' };
const labelOf = f => PROPS[f.property] || f.label || f.name || f.property;
const devTitle = d => d.label || d.name;

// ---------- Pestañas ----------
function showTab(tab) {
  $$('nav.tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  $$('[data-panel]').forEach(p => (p.hidden = p.dataset.panel !== tab));
  if (tab === 'energy') loadEnergy();
  if (tab === 'account') loadSessions();
  if (tab === 'admin') { loadUsers(); loadAudit(); loadNotifySettings(); loadBackups(); }
}
$$('nav.tabs button').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));

// ---------- Sesión ----------
function showLogin() {
  me = null; if (ws) ws.close();
  $('#login').hidden = false; $('#app').hidden = true;
}

async function showApp() {
  $('#login').hidden = true; $('#app').hidden = false;
  $('#who').textContent = me.username;
  $$('.admin-only').forEach(el => (el.hidden = !isAdmin()));
  [info, summary] = await Promise.all([api('/info'), api('/automations')]);
  devices = new Map((await api('/devices')).map(d => [d.name, d]));
  if (isAdmin()) rules = await api('/automations/rules');
  renderInfo(); renderDevices(); renderAutomations(); renderAccount(); renderPush(); loadInbox();
  if (!$('#bell svg')) $('#bell').prepend(icon('bell'));
  showTab('home');
  connectWs();
}

$('#login-form').addEventListener('submit', async e => {
  e.preventDefault();
  const f = new FormData(e.target), codeInput = $('#login-code');
  const body = { username: f.get('username'), password: f.get('password') };
  if (!codeInput.hidden) body.code = f.get('code');
  try {
    me = await api('/auth/login', { method: 'POST', body });
    e.target.reset(); codeInput.hidden = true; codeInput.required = false;
    $('#login-error').textContent = '';
    showApp();
  } catch (err) {
    if (err.message === 'totp_required') {
      codeInput.hidden = false; codeInput.required = true; codeInput.focus();
      $('#login-error').textContent = 'Introduce el código de tu app de autenticación';
    } else $('#login-error').textContent = err.message;
  }
});
$('#logout').addEventListener('click', guard(async () => { await api('/auth/logout', { method: 'POST' }); showLogin(); }));

// ---------- Cabecera: modo, sol, presencia ----------
function renderInfo() {
  $('#mode').replaceChildren(...Object.entries(info.modes).map(([k, v]) => h('option', { value: k, selected: k === info.mode }, v)));
  $('#presence').hidden = !info.presence;
  $('#ro').hidden = !info.read_only;
  $('#ha').hidden = info.ha == null;
  if (info.ha != null) {
    $('#ha').textContent = info.ha ? 'Home Assistant conectado' : 'Home Assistant desconectado';
    $('#ha').className = 'chip ' + (info.ha ? 'ok' : 'bad');
  }
  $('#price').textContent = info.energy_price.toLocaleString('es-ES');
  renderSun();
}

// Arco solar: dónde está el sol ahora entre el amanecer y el atardecer de hoy
const minutes = hm => { const [a, b] = hm.split(':').map(Number); return a * 60 + b; };
function renderSun() {
  const box = $('#sun');
  if (!info.sunrise) { box.replaceChildren(); $('#sky').classList.remove('night'); return; }
  const now = new Date(), cur = now.getHours() * 60 + now.getMinutes();
  const rise = minutes(info.sunrise), set = minutes(info.sunset);
  const day = cur >= rise && cur < set, f = Math.min(1, Math.max(0, (cur - rise) / (set - rise)));
  $('#sky').classList.toggle('night', !day);
  const W = 220, H = 92, cx = W / 2, r = 86, base = 80;
  const pt = t => [cx - r * Math.cos(Math.PI * t), base - r * 0.8 * Math.sin(Math.PI * t)];
  const arc = (a, b) => { let d = ''; for (let i = 0; i <= 40; i++) { const [x, y] = pt(a + (b - a) * i / 40); d += `${i ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`; } return d; };
  const [ox, oy] = pt(f);
  const parts = [s('line', { class: 'horizon', x1: 0, x2: W, y1: base, y2: base }), s('path', { class: 'arc', d: arc(0, 1) })];
  if (day) parts.push(s('path', { class: 'arc-done', d: arc(0, f) }), s('circle', { class: 'orb', cx: ox, cy: oy, r: 9 }));
  else parts.push(s('circle', { class: 'moon', cx: W - 22, cy: 22, r: 8 }));
  parts.push(s('text', { x: 0, y: H + 12 }, `Amanecer ${info.sunrise}`),
    s('text', { x: W, y: H + 12, 'text-anchor': 'end' }, `Atardecer ${info.sunset}`));
  box.replaceChildren(s('svg', { viewBox: `0 0 ${W} ${H + 14}`, role: 'img',
    'aria-label': day ? `Es de día. Amanecer a las ${info.sunrise}, atardecer a las ${info.sunset}` : `Es de noche. Amanecerá a las ${info.sunrise}` },
  ...parts));
}
setInterval(() => { if (me) renderSun(); }, 60000);

function renderSummary() {
  const list = [...devices.values()];
  const lights = list.filter(d => d.kind === 'light'), on = lights.filter(isOn).length;
  const offline = list.filter(d => d.available === false).length;
  const parts = [lights.length ? (on ? `${on} de ${lights.length} luces encendidas` : 'Todas las luces apagadas') : 'Sin luces todavía'];
  const temp = list.map(d => d.state?.temperature).find(v => typeof v === 'number');
  if (temp != null) parts.push(`${temp.toLocaleString()} °C dentro`);
  if (offline) parts.push(`${offline} sin conexión`);
  $('#summary').textContent = parts.join(', ') + '.';
}
$('#mode').addEventListener('change', guard(async e => {
  const r = await api('/mode', { method: 'PUT', body: { mode: e.target.value } });
  info.mode = r.mode; info.presence = r.presence; renderInfo();
  toast(`Modo: ${info.modes[r.mode]}${r.presence ? ', con simulación de presencia' : ''}`);
}));

// ---------- Dispositivos (agrupados por habitación) ----------
const send = guard((name, payload) => api(`/devices/${encodeURIComponent(name)}/set`, { method: 'POST', body: payload }));

// Iconos de trazo (SVG en línea: nada externo)
const ICONS = {
  power: 'M12 3v8M6.3 6.8a8 8 0 1 0 11.4 0',
  chart: 'M4 19h16M6 15l4-5 3 3 5-7',
  edit: 'M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4',
  sensor: 'M12 4a2 2 0 0 0-2 2v8.3a4 4 0 1 0 4 0V6a2 2 0 0 0-2-2z',
  bell: 'M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0',
};
const icon = name => s('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2,
  'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' }, s('path', { d: ICONS[name] }));
const stateFeat = d => d.features.find(f => f.property === 'state' && f.type === 'binary' && (f.access & 2));
const isOn = d => { const f = stateFeat(d); return !!f && d.state?.[f.property] === f.value_on; };

function control(d, f, v) {
  const label = labelOf(f), writable = (f.access & 2) !== 0;
  if (writable && f.type === 'binary') {
    const on = v === f.value_on;
    return h('div', { class: 'switch-row' }, h('span', {}, label),
      h('button', { class: 'toggle small', 'aria-pressed': String(on), 'aria-label': label,
        onclick: () => send(d.name, { [f.property]: on ? f.value_off : f.value_on }) }, on ? 'Encendido' : 'Apagado'));
  }
  if (writable && f.type === 'numeric' && f.value_min != null && f.value_max != null) {
    const ratio = x => (x - f.value_min) / (f.value_max - f.value_min);
    const show = x => f.property === 'brightness' ? `${Math.round(ratio(x) * 100)} %`
      : f.property === 'color_temp' ? (ratio(x) > 0.66 ? 'Cálido' : ratio(x) < 0.33 ? 'Frío' : 'Neutro') : fmt(x, f.unit);
    const val = v ?? f.value_min, out = h('output', {}, show(val));
    const input = h('input', { type: 'range', min: f.value_min, max: f.value_max, value: val, 'aria-label': label, 'aria-valuetext': show(val),
      oninput: e => { const x = Number(e.target.value); out.textContent = show(x); e.target.setAttribute('aria-valuetext', show(x));
        e.target.style.setProperty('--fill', `${ratio(x) * 100}%`); },
      onchange: e => send(d.name, { [f.property]: Number(e.target.value) }) });
    input.style.setProperty('--fill', `${ratio(val) * 100}%`);
    return h('label', { class: 'slider' }, h('span', {}, label), input, out);
  }
  if (writable && f.type === 'enum') {
    return h('label', { class: 'switch-row' }, h('span', {}, label),
      h('select', { onchange: e => send(d.name, { [f.property]: e.target.value }) },
        (f.values || []).map(o => h('option', { value: o, selected: o === v }, o))));
  }
  return h('div', { class: 'reading' }, h('span', {}, label), h('strong', {}, fmt(v, f.unit)));
}

function card(d) {
  const st = d.state || {}, power = stateFeat(d), on = isOn(d);
  // El encendido es el botón grande; en sensores, la primera lectura numérica va destacada
  const rest = d.features.filter(f => f !== power);
  const hero = !power && rest.find(f => f.type === 'numeric' && !(f.access & 2) && f.property !== 'battery');
  const sub = [d.vendor, d.model].filter(Boolean).join(' ') + (d.label ? ` (${d.name})` : '');
  return h('article', { class: 'tile' + (on ? ' is-on' : '') + (d.available === false ? ' is-offline' : '') },
    h('div', { class: 'tile-head' },
      power ? h('button', { class: 'power', 'aria-pressed': String(on), 'aria-label': `${on ? 'Apagar' : 'Encender'} ${devTitle(d)}`,
        onclick: () => send(d.name, { state: on ? power.value_off : power.value_on }) }, icon('power'))
        : h('span', { class: 'badge' }, icon('sensor')),
      h('div', { class: 'tile-title' }, h('h3', { title: d.name }, devTitle(d)), h('p', {}, sub || d.name)),
      h('span', { class: 'tile-actions' },
        d.features.some(chartable) ? h('button', { class: 'icon', title: 'Histórico', 'aria-label': `Histórico de ${devTitle(d)}`, onclick: () => openHistory(d) }, icon('chart')) : null,
        isAdmin() ? h('button', { class: 'icon', title: 'Editar', 'aria-label': `Editar ${devTitle(d)}`, onclick: () => openDevice(d) }, icon('edit')) : null)),
    hero ? h('div', { class: 'reading big' }, h('span', {}, labelOf(hero)), h('strong', {}, fmt(st[hero.property], hero.unit))) : null,
    rest.filter(f => f !== hero).map(f => control(d, f, st[f.property])));
}

function renderDevices() {
  const box = $('#rooms');
  cards.clear();
  renderSummary();
  if (!devices.size) return box.replaceChildren(h('div', { class: 'empty-state' }, h('h3', {}, 'Todavía no hay dispositivos'),
    h('p', { class: 'muted' }, isAdmin() ? 'Ve a Admin, pulsa «Permitir emparejar» y pon el dispositivo en modo emparejamiento.' : 'Pide a un administrador que empareje el primero.')));
  const groups = new Map();
  for (const d of devices.values()) {
    const room = d.room || 'Sin habitación';
    if (!groups.has(room)) groups.set(room, []);
    groups.get(room).push(d);
  }
  const names = [...groups.keys()].sort((a, b) => (a === 'Sin habitación') - (b === 'Sin habitación') || a.localeCompare(b));
  box.replaceChildren(...names.map(room => {
    const list = groups.get(room), on = list.filter(isOn).length;
    return h('section', { class: 'room' },
      h('div', { class: 'room-head' }, h('h2', {}, room), on ? h('p', {}, `${on} encendido${on > 1 ? 's' : ''}`) : null),
      h('div', { class: 'grid' }, list.sort((a, b) => devTitle(a).localeCompare(devTitle(b)))
        .map(d => { const c = card(d); cards.set(d.name, c); return c; })));
  }));
  $('#room-list').replaceChildren(...names.filter(n => n !== 'Sin habitación').map(n => h('option', { value: n })));
}

function updateCard(name) {
  const d = devices.get(name), old = cards.get(name);
  if (!d || !old) return;
  const wasOn = old.classList.contains('is-on');
  const c = card(d); old.replaceWith(c); cards.set(name, c);
  if (wasOn !== isOn(d)) renderDevices(); else renderSummary();  // recalcula contadores de la habitación
}

// Diálogo de dispositivo (admin): nombre visible, habitación, quitar de la red
let devEditing = null;
function openDevice(d) {
  devEditing = d;
  $('#dev-title').textContent = d.name;
  $('#dev-form').label.value = d.label || '';
  $('#dev-form').room.value = d.room || '';
  $('#dev-dialog').showModal();
}
$('#dev-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  await api(`/devices/${encodeURIComponent(devEditing.name)}/meta`, { method: 'PUT', body: f });
  $('#dev-dialog').close(); toast('Dispositivo actualizado');
}));
$('#dev-cancel').addEventListener('click', () => $('#dev-dialog').close());
$('#dev-remove').addEventListener('click', guard(async () => {
  if (!confirm(`¿Quitar ${devEditing.name} de la red Zigbee? Tendrás que volver a emparejarlo.`)) return;
  await api(`/devices/${encodeURIComponent(devEditing.name)}/remove`, { method: 'POST' });
  $('#dev-dialog').close(); toast('Solicitud enviada a Zigbee2MQTT');
}));

$('#permit').addEventListener('click', guard(async () => {
  await api('/bridge/permit_join', { method: 'POST', body: { seconds: 120 } });
  toast('Emparejamiento abierto durante 2 minutos');
}));

// ---------- Histórico ----------
const chartable = f => f.type === 'numeric' || f.type === 'binary';
const SVG = 'http://www.w3.org/2000/svg';
function s(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of kids) el.append(c);
  return el;
}
let chartDev = null;

function openHistory(d) {
  chartDev = d;
  const feats = d.features.filter(chartable).sort((a, b) => (a.access & 2) - (b.access & 2));  // sensores primero
  $('#chart-title').textContent = devTitle(d);
  $('#chart-prop').replaceChildren(...feats.map(f => h('option', { value: f.property }, labelOf(f))));
  $('#chart-dialog').showModal();
  loadChart();
}

const loadChart = guard(async () => {
  const f = chartDev.features.find(x => x.property === $('#chart-prop').value);
  const hours = Number($('#chart-range').value);
  const pts = await api(`/history/${encodeURIComponent(chartDev.name)}?property=${encodeURIComponent(f.property)}&hours=${hours}`);
  drawChart(pts, f, hours);
});
$('#chart-prop').addEventListener('change', loadChart);
$('#chart-range').addEventListener('change', loadChart);
$('#chart-close').addEventListener('click', () => $('#chart-dialog').close());

function drawChart(pts, f, hours) {
  const box = $('#chart'), binary = f.type === 'binary';
  const fmtV = v => binary ? (v >= 0.5 ? 'ON' : 'OFF') : `${+v.toFixed(2)}${f.unit ? ' ' + f.unit : ''}`;
  const fmtT = t => new Date(t * 1000).toLocaleString([], hours > 48
    ? { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' } : { hour: '2-digit', minute: '2-digit' });

  $('#chart-table').replaceChildren(h('tr', {}, h('th', {}, 'Fecha'), h('th', {}, 'Valor')),
    ...pts.slice().reverse().map(([t, v]) => h('tr', {}, h('td', {}, fmtT(t)), h('td', {}, fmtV(v)))));
  if (!pts.length) return box.replaceChildren(h('p', { class: 'empty' }, 'Todavía no hay datos en este periodo.'));

  const W = 720, H = 280, m = { l: 48, r: 14, t: 14, b: 28 };
  const t1 = Date.now() / 1000, t0 = t1 - hours * 3600;
  let lo = binary ? 0 : Math.min(...pts.map(p => p[1])), hi = binary ? 1 : Math.max(...pts.map(p => p[1]));
  if (!binary) { const pad = (hi - lo) * 0.1 || Math.abs(hi) * 0.05 || 1; lo -= pad; hi += pad; }
  const x = t => m.l + (t - t0) / (t1 - t0) * (W - m.l - m.r);
  const y = v => H - m.b - (v - lo) / (hi - lo) * (H - m.t - m.b);

  const axis = s('g', { class: 'axis' });
  for (const v of binary ? [0, 1] : [0, 1, 2, 3, 4].map(i => lo + (hi - lo) * i / 4)) {
    axis.append(s('line', { class: 'grid', x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
    axis.append(s('text', { x: m.l - 6, y: y(v) + 4, 'text-anchor': 'end' }, binary ? (v ? 'ON' : 'OFF') : +v.toFixed(1)));
  }
  for (let i = 0; i <= 4; i++) {
    const t = t0 + (t1 - t0) * i / 4;
    axis.append(s('text', { x: x(t), y: H - 8, 'text-anchor': i === 0 ? 'start' : i === 4 ? 'end' : 'middle' }, fmtT(t)));
  }
  // Binario: escalones (el valor se mantiene hasta el siguiente cambio). Numérico: línea.
  let d = `M${x(pts[0][0])},${y(pts[0][1])}`;
  for (let i = 1; i < pts.length; i++) d += binary ? `H${x(pts[i][0])}V${y(pts[i][1])}` : `L${x(pts[i][0])},${y(pts[i][1])}`;
  if (binary) d += `H${x(t1)}`;

  const cross = s('line', { class: 'cross', y1: m.t, y2: H - m.b, visibility: 'hidden' });
  const dot = s('circle', { class: 'dot', r: 5, visibility: 'hidden' });
  const hit = s('rect', { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: 'transparent' });
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `Histórico de ${labelOf(f)}` },
    axis, s('path', { class: 'series', d }), cross, dot, hit);
  const tip = h('div', { class: 'tip', hidden: true });
  hit.addEventListener('pointermove', e => {
    const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
    const t = t0 + (px - m.l) / (W - m.l - m.r) * (t1 - t0);
    let a = 0, b = pts.length - 1;  // búsqueda binaria del punto más cercano
    while (a < b) { const mid = (a + b) >> 1; pts[mid][0] < t ? a = mid + 1 : b = mid; }
    if (a > 0 && t - pts[a - 1][0] < pts[a][0] - t) a--;
    const [pt, pv] = pts[a], cx = x(pt), cy = y(pv);
    cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); dot.setAttribute('cx', cx); dot.setAttribute('cy', cy);
    cross.setAttribute('visibility', 'visible'); dot.setAttribute('visibility', 'visible');
    tip.hidden = false; tip.textContent = `${fmtT(pt)}: ${fmtV(pv)}`;
    tip.style.left = `${cx / W * r.width}px`; tip.style.top = `${cy / H * r.height}px`;
  });
  hit.addEventListener('pointerleave', () => {
    tip.hidden = true; cross.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden');
  });
  box.replaceChildren(svg, tip);
}

// ---------- Escenas y automatizaciones ----------
const SUN = { sunrise: 'amanecer', sunset: 'atardecer' };
function describe(t) {
  if (!t) return 'manual';
  if (t.time) return `cada día a las ${t.time}`;
  if (t.sun) return `al ${SUN[t.sun]}${t.offset ? ` ${t.offset > 0 ? '+' : ''}${t.offset} min` : ''}`;
  if (t.mode) return `al pasar a modo ${info.modes?.[t.mode] || t.mode}`;
  let s = `${t.device}.${t.property}`;
  if ('to' in t) s += ` → ${fmt(t.to)}`;
  if ('above' in t) s += ` > ${t.above}`;
  if ('below' in t) s += ` < ${t.below}`;
  if (t.for) s += ` durante ${t.for}s`;
  return s;
}
const runRule = guard(async a => {
  await api(`/automations/${encodeURIComponent(a.id)}/run`, { method: 'POST' });
  toast(`Ejecutada: ${a.name}`);
});

function renderAutomations() {
  const scenes = summary.filter(a => !a.trigger), autos = summary.filter(a => a.trigger);
  const editBtn = a => isAdmin() ? h('button', { class: 'icon', title: 'Editar', 'aria-label': `Editar ${a.name}`, onclick: () => openEditor(a.id) }, icon('edit')) : null;
  $('#scenes').replaceChildren(...(scenes.length ? scenes.map(a => h('span', { class: 'scene' },
    h('button', { onclick: () => runRule(a), title: 'Activar escena' }, a.name), editBtn(a)))
    : [h('p', { class: 'muted' }, 'Las escenas aparecen aquí. Crea una rutina sin disparador en Rutinas.')]));
  $('#automations').replaceChildren(...(autos.length ? autos.map(a => h('li', { class: a.enabled ? '' : 'off' },
    h('span', {}, h('strong', {}, a.name), h('span', { class: 'sub' }, describe(a.trigger) + (a.enabled ? '' : ' (desactivada)'))),
    h('span', { class: 'actions' }, h('button', { class: 'small ghost', onclick: () => runRule(a) }, 'Ejecutar ahora'), editBtn(a))))
    : [h('li', { class: 'muted' }, 'Todavía no hay rutinas.')]));
}

async function refreshAutomations() {
  summary = await api('/automations');
  if (isAdmin()) rules = await api('/automations/rules');
  renderAutomations();
}

$('#reload').addEventListener('click', guard(async () => {
  await api('/automations/reload', { method: 'POST' }); await refreshAutomations(); toast('Rutinas recargadas desde el archivo');
}));
$('#new-rule').addEventListener('click', () => openEditor(null));

// ---------- Editor visual de automatizaciones (admin) ----------
const DAYS = [['mon', 'L'], ['tue', 'M'], ['wed', 'X'], ['thu', 'J'], ['fri', 'V'], ['sat', 'S'], ['sun', 'D']];
const clone = o => JSON.parse(JSON.stringify(o));
const readable = f => (f.access & 1) !== 0;
const writable = f => (f.access & 2) !== 0;
const featsOf = (name, pred = () => true) => (devices.get(name)?.features || []).filter(pred);
let ed = null, edId = null;

// <select> que normaliza el modelo si el valor actual no está entre las opciones
function sel(options, value, set, rerender = false) {
  if (options.length && !options.some(o => o[0] === value)) set(options[0][0]);
  const cur = options.some(o => o[0] === value) ? value : options[0]?.[0];
  return h('select', { onchange: e => { set(options[e.target.selectedIndex][0]); if (rerender) renderEditor(); } },
    options.map(([v, l]) => h('option', { selected: v === cur }, l)));
}

function valueInput(f, value, set) {
  if (f && f.type === 'binary') return sel([[f.value_on, fmt(f.value_on)], [f.value_off, fmt(f.value_off)]], value, set);
  if (f && f.type === 'enum') return sel((f.values || []).map(v => [v, v]), value, set);
  if (f && f.type === 'numeric') {
    if (typeof value !== 'number') { value = f.value_min ?? 0; set(value); }
    return h('input', { type: 'number', step: 'any', class: 'num', min: f.value_min, max: f.value_max, value,
      oninput: e => set(Number(e.target.value)) });
  }
  return h('input', { value: value ?? '', placeholder: 'valor', oninput: e => set(e.target.value) });
}

function devProp(obj, pred) {
  const devs = [...devices.values()].filter(d => d.features.some(pred));
  if (!devs.length) return [h('em', { class: 'muted' }, 'No hay dispositivos compatibles')];
  return [
    sel(devs.map(d => [d.name, devTitle(d)]), obj.device, v => { obj.device = v; delete obj.property; }, true),
    sel(featsOf(obj.device, pred).map(f => [f.property, labelOf(f)]), obj.property, v => (obj.property = v), true),
  ];
}

const delBtn = fn => h('button', { type: 'button', class: 'icon', title: 'Quitar', 'aria-label': 'Quitar', onclick: () => { fn(); renderEditor(); } }, '✕');
const opOf = (o, keys) => keys.find(k => k in o) || null;

function triggerRow(r) {
  const t = r.trigger;
  const type = !t ? 'manual' : 'time' in t ? 'time' : 'sun' in t ? 'sun' : 'mode' in t ? 'mode' : 'device';
  const row = [sel([['manual', 'Manual (escena)'], ['time', 'A una hora'], ['sun', 'Amanecer / atardecer'],
    ['mode', 'Al cambiar de modo'], ['device', 'Cuando cambie un dispositivo']], type,
  v => { r.trigger = { manual: null, time: { time: '08:00' }, sun: { sun: 'sunset', offset: 0 }, mode: { mode: 'fuera' }, device: {} }[v]; }, true)];
  if (type === 'time') row.push(h('input', { type: 'time', value: t.time, required: true, oninput: e => (t.time = e.target.value) }));
  if (type === 'sun') row.push(sel([['sunrise', 'Amanecer'], ['sunset', 'Atardecer']], t.sun, v => (t.sun = v)),
    h('label', { class: 'inline-label' }, 'desfase', h('input', { type: 'number', class: 'num', value: t.offset || 0,
      oninput: e => (t.offset = Number(e.target.value)) }), 'min'));
  if (type === 'mode') row.push(sel(Object.entries(info.modes), t.mode, v => (t.mode = v)));
  if (type === 'device') {
    row.push(...devProp(t, readable));
    const f = featsOf(t.device).find(x => x.property === t.property);
    const op = opOf(t, ['to', 'above', 'below']) || 'change';
    row.push(sel([['change', 'cambia'], ['to', 'pasa a'], ...(f?.type === 'numeric' ? [['above', 'supera'], ['below', 'baja de']] : [])], op,
      v => { delete t.to; delete t.above; delete t.below; if (v !== 'change') t[v] = null; }, true));
    if (op !== 'change') row.push(valueInput(f, t[op], v => (t[op] = v)));
    row.push(h('label', { class: 'inline-label' }, 'durante', h('input', { type: 'number', min: 0, class: 'num', value: t.for ?? '',
      placeholder: '0', oninput: e => { const n = Number(e.target.value); if (n > 0) t.for = n; else delete t.for; } }), 's'));
  }
  return h('div', { class: 'ed-row' }, row);
}

function conditionRow(conds, i) {
  const c = conds[i];
  const type = 'weekdays' in c ? 'weekdays' : 'mode' in c ? 'mode' : 'sun' in c ? 'sun' : 'device' in c ? 'device' : 'time';
  const row = [sel([['time', 'Franja horaria'], ['weekdays', 'Días'], ['mode', 'Modo de casa'], ['sun', 'Día / noche'], ['device', 'Estado de dispositivo']], type,
    v => { conds[i] = { time: { time_after: '20:00', time_before: '08:00' }, weekdays: { weekdays: ['mon', 'tue', 'wed', 'thu', 'fri'] },
      mode: { mode: ['casa'] }, sun: { sun: 'night' }, device: { device: null } }[v]; }, true)];
  if (type === 'time') {
    c.time_after ||= '00:00'; c.time_before ||= '23:59';
    row.push('de', h('input', { type: 'time', value: c.time_after, oninput: e => (c.time_after = e.target.value) }),
      'a', h('input', { type: 'time', value: c.time_before, oninput: e => (c.time_before = e.target.value) }));
  }
  if (type === 'weekdays') row.push(...DAYS.map(([d, l]) => h('label', { class: 'chip-check' }, h('input', { type: 'checkbox', checked: c.weekdays.includes(d),
    onchange: e => { c.weekdays = DAYS.map(x => x[0]).filter(x => (x === d ? e.target.checked : c.weekdays.includes(x))); } }), l)));
  if (type === 'mode') {
    c.mode = Array.isArray(c.mode) ? c.mode : [c.mode];
    row.push(...Object.entries(info.modes).map(([k, l]) => h('label', { class: 'chip-check' }, h('input', { type: 'checkbox', checked: c.mode.includes(k),
      onchange: e => { c.mode = Object.keys(info.modes).filter(x => (x === k ? e.target.checked : c.mode.includes(x))); } }), l)));
  }
  if (type === 'sun') row.push(sel([['night', 'Es de noche'], ['day', 'Es de día']], c.sun, v => (c.sun = v)));
  if (type === 'device') {
    row.push(...devProp(c, readable));
    const f = featsOf(c.device).find(x => x.property === c.property);
    const op = opOf(c, ['is', 'above', 'below']) || 'is';
    row.push(sel([['is', 'es'], ...(f?.type === 'numeric' ? [['above', 'mayor que'], ['below', 'menor que']] : [])], op,
      v => { delete c.is; delete c.above; delete c.below; c[v] = null; }, true), valueInput(f, c[op], v => (c[op] = v)));
  }
  row.push(delBtn(() => conds.splice(i, 1)));
  return h('div', { class: 'ed-row' }, row);
}

function actionRow(acts, i) {
  const a = acts[i], type = 'delay' in a ? 'delay' : 'notify' in a ? 'notify' : 'device';
  const row = [sel([['device', 'Controlar dispositivo'], ['delay', 'Esperar'], ['notify', 'Enviar aviso']], type,
    v => { acts[i] = { delay: { delay: 5 }, notify: { notify: '', level: 'info' }, device: { device: null, set: {} } }[v]; }, true)];
  if (type === 'delay') row.push(h('input', { type: 'number', min: 0, step: 'any', class: 'num', value: a.delay,
    oninput: e => (a.delay = Number(e.target.value)) }), 'segundos');
  else if (type === 'notify') row.push(
    h('input', { value: a.notify, placeholder: 'Texto del aviso', maxLength: 300, required: true, class: 'grow', 'aria-label': 'Texto del aviso',
      oninput: e => (a.notify = e.target.value) }),
    sel([['info', 'Normal'], ['warning', 'Importante'], ['alert', 'Urgente']], a.level || 'info', v => (a.level = v)));
  else {
    const devs = [...devices.values()].filter(d => d.features.some(writable));
    row.push(sel(devs.map(d => [d.name, devTitle(d)]), a.device, v => { a.device = v; a.set = {}; }, true));
    a.set ||= {};
    row.push(h('div', { class: 'props' }, featsOf(a.device, writable).map(f => h('label', { class: 'prop' },
      h('input', { type: 'checkbox', checked: f.property in a.set,
        onchange: e => { if (e.target.checked) a.set[f.property] = null; else delete a.set[f.property]; renderEditor(); } }),
      labelOf(f), f.property in a.set ? valueInput(f, a.set[f.property], v => (a.set[f.property] = v)) : null))));
  }
  row.push(h('span', { class: 'actions' },
    i > 0 ? h('button', { type: 'button', class: 'small ghost', 'aria-label': 'Subir', onclick: () => { [acts[i - 1], acts[i]] = [acts[i], acts[i - 1]]; renderEditor(); } }, '↑') : null,
    delBtn(() => acts.splice(i, 1))));
  return h('div', { class: 'ed-row' }, row);
}

function renderEditor() {
  const r = ed;
  r.conditions ||= []; r.actions ||= [];
  $('#ed-body').replaceChildren(
    h('div', { class: 'ed-grid' },
      h('label', { class: 'field' }, 'Identificador', h('input', { value: r.id || '', required: true, pattern: '[a-zA-Z0-9_\\-]{1,64}',
        disabled: edId !== null, title: 'Letras, números, _ o -', oninput: e => (r.id = e.target.value) })),
      h('label', { class: 'field' }, 'Nombre', h('input', { value: r.name || '', maxLength: 80, oninput: e => (r.name = e.target.value) })),
      h('label', { class: 'chip-check' }, h('input', { type: 'checkbox', checked: r.enabled !== false,
        onchange: e => { if (e.target.checked) delete r.enabled; else r.enabled = false; } }), 'Activada')),
    h('h4', {}, 'Cuándo'), triggerRow(r),
    h('h4', {}, 'Solo si… (opcional)'), ...r.conditions.map((_, i) => conditionRow(r.conditions, i)),
    h('button', { type: 'button', class: 'small ghost', onclick: () => { r.conditions.push({ time_after: '20:00', time_before: '08:00' }); renderEditor(); } }, 'Añadir condición'),
    h('h4', {}, 'Qué hacer'), ...r.actions.map((_, i) => actionRow(r.actions, i)),
    h('button', { type: 'button', class: 'small ghost', onclick: () => { r.actions.push({ device: null, set: {} }); renderEditor(); } }, 'Añadir acción'));
}

function openEditor(id) {
  edId = id;
  const rule = rules.find(x => x.id === id);
  ed = rule ? clone(rule) : { id: '', name: '', trigger: null, actions: [{ device: null, set: {} }] };
  if (!('trigger' in ed)) ed.trigger = null;
  $('#ed-title').textContent = rule ? `Editar ${rule.name || rule.id}` : 'Nueva rutina';
  $('#ed-delete').hidden = !rule;
  renderEditor();
  $('#ed-dialog').showModal();
}

async function saveRules(next) {
  rules = await api('/automations/rules', { method: 'PUT', body: next });
  summary = await api('/automations');
  renderAutomations();
}

$('#ed-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  const r = clone(ed);
  if (!r.conditions.length) delete r.conditions;
  if (!r.trigger) delete r.trigger;
  if (!r.name) delete r.name;
  const next = edId === null ? [...rules, r] : rules.map(x => (x.id === edId ? r : x));
  await saveRules(next);
  $('#ed-dialog').close(); toast('Rutina guardada');
}));
$('#ed-cancel').addEventListener('click', () => $('#ed-dialog').close());
$('#ed-delete').addEventListener('click', guard(async () => {
  if (!confirm('¿Eliminar esta rutina?')) return;
  await saveRules(rules.filter(x => x.id !== edId));
  $('#ed-dialog').close(); toast('Rutina eliminada');
}));

// ---------- Energía ----------
const loadEnergy = guard(async () => {
  const rows = await api('/energy');
  if (!rows.length) return $('#energy').replaceChildren(h('p', { class: 'muted' }, 'No hay enchufes con medición de consumo.'));
  const tot = k => rows.reduce((acc, r) => acc + r[k], 0);
  const n2 = x => x.toLocaleString('es-ES', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const stat = (label, value, main) => h('div', { class: 'stat' + (main ? ' main' : '') }, h('span', {}, label), h('strong', {}, value));
  $('#energy').replaceChildren(
    h('div', { class: 'tiles' }, stat('Hoy', `${n2(tot('today'))} kWh`, true), stat('Últimos 7 días', `${n2(tot('week'))} kWh`),
      stat('Últimos 30 días', `${n2(tot('month'))} kWh`), stat('Coste estimado en 30 días', `${n2(tot('cost_month'))} €`)),
    h('table', {}, h('tr', {}, ['Dispositivo', 'Ahora', 'Hoy', '7 días', '30 días', 'Coste 30 d'].map(t => h('th', {}, t))),
      rows.map(r => h('tr', {}, h('td', {}, r.label || r.device), h('td', {}, fmt(r.power, 'W')), h('td', {}, `${n2(r.today)} kWh`),
        h('td', {}, `${n2(r.week)} kWh`), h('td', {}, `${n2(r.month)} kWh`), h('td', {}, `${n2(r.cost_month)} €`)))));
});

// ---------- Avisos ----------
let unread = 0;
function setBadge(n) { unread = n; $('#bell-count').hidden = !n; $('#bell-count').textContent = n > 99 ? '99+' : n; }
const inboxItem = n => h('li', { class: `${n.level}${n.read ? '' : ' unread'}` },
  h('span', {}, h('strong', {}, n.title), h('span', { class: 'sub' }, n.body)), h('time', {}, when(n.ts)));
const loadInbox = guard(async () => {
  const r = await api('/notifications?limit=50');
  setBadge(r.unread);
  $('#inbox').replaceChildren(...(r.items.length ? r.items.map(inboxItem) : [h('li', { class: 'muted' }, 'No hay avisos.')]));
});
$('#bell').addEventListener('click', () => { loadInbox(); $('#inbox-dialog').showModal(); });
$('#inbox-close').addEventListener('click', () => $('#inbox-dialog').close());
$('#inbox-read').addEventListener('click', guard(async () => { await api('/notifications/read-all', { method: 'POST' }); loadInbox(); }));

function onNotification(m) {
  setBadge(unread + 1);
  if ($('#inbox-dialog').open) loadInbox();
  toast(m.title, m.level === 'alert');
  if ('Notification' in window && Notification.permission === 'granted' && document.hidden) {
    const opts = { body: m.body, icon: '/icon.svg', tag: `homekit-${m.id}` };
    navigator.serviceWorker?.getRegistration().then(r => (r ? r.showNotification(m.title, opts) : new Notification(m.title, opts)))
      .catch(() => {});
  }
}

function renderPush() {
  const st = $('#push-status'), btn = $('#push-enable');
  btn.hidden = true;
  if (!('Notification' in window)) st.textContent = 'Este navegador no admite avisos.';
  else if (!window.isSecureContext) st.textContent = 'Los avisos del navegador necesitan HTTPS. Para el móvil, usa la app ntfy (lo configura un administrador).';
  else if (Notification.permission === 'granted') st.textContent = 'Activados: verás los avisos aunque el panel esté en segundo plano.';
  else if (Notification.permission === 'denied') st.textContent = 'Bloqueados en este navegador. Permítelos desde los ajustes del sitio.';
  else { st.textContent = 'Recibe un aviso del sistema cuando ocurra algo, aunque el panel esté en segundo plano.'; btn.hidden = false; }
}
$('#push-enable').addEventListener('click', async () => { await Notification.requestPermission(); renderPush(); });

const loadNotifySettings = guard(async () => {
  const cfg = await api('/notify/settings'), f = $('#notify-form');
  $('#notify-events').replaceChildren(...cfg.events.map(e => h('label', { class: 'chip-check' },
    h('input', { type: 'checkbox', name: `ev_${e.id}`, checked: e.enabled }), e.label)));
  f.url.value = cfg.ntfy.url; f.topic.value = cfg.ntfy.topic; f.token.value = '';
  f.token.placeholder = cfg.ntfy.token_set ? 'Guardado (déjalo vacío para conservarlo)' : 'Sin token';
});
$('#notify-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  const f = e.target, events = {};
  $$('#notify-events input').forEach(i => (events[i.name.slice(3)] = i.checked));
  const body = { events, url: f.url.value, topic: f.topic.value };
  if (f.token.value) body.token = f.token.value;
  await api('/notify/settings', { method: 'PUT', body });
  toast('Ajustes de avisos guardados'); loadNotifySettings();
}));
$('#notify-test').addEventListener('click', guard(async () => {
  const r = await api('/notify/test', { method: 'POST' });
  toast(r.ntfy === 'ok' ? 'Aviso de prueba enviado al móvil' : r.ntfy === 'sin configurar' ? 'Aviso creado en el panel (ntfy sin configurar)'
    : `El aviso está en el panel, pero ntfy falló: ${r.ntfy}`, r.ntfy.startsWith('error'));
}));

// ---------- Copias de seguridad ----------
const sizeOf = b => b > 1048576 ? `${(b / 1048576).toLocaleString('es-ES', { maximumFractionDigits: 1 })} MB` : `${Math.ceil(b / 1024)} KB`;
const loadBackups = guard(async () => {
  const list = await api('/backups');
  $('#backups').replaceChildren(...(list.length ? list.map(b => h('li', {}, h('span', {}, h('strong', {}, when(b.created)),
    h('span', { class: 'sub' }, `${b.name}, ${sizeOf(b.size)}`))))
    : [h('li', { class: 'muted' }, 'Todavía no hay copias automáticas. La primera se crea al arrancar el servidor.')]));
});
$('#backup-download').addEventListener('click', guard(async () => {
  const data = await api('/backup');
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  const a = h('a', { href: url, download: `homekit-config-${new Date().toISOString().slice(0, 10)}.json` });
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast('Configuración descargada');
}));
$('#backup-file').addEventListener('change', guard(async e => {
  const file = e.target.files[0];
  e.target.value = '';
  if (!file) return;
  let data;
  try { data = JSON.parse(await file.text()); } catch { throw new Error('El archivo no es un JSON válido'); }
  const when_ = data.created ? when(data.created) : 'fecha desconocida';
  if (!confirm(`¿Restaurar la configuración del ${when_}? Se sustituirán las rutinas, habitaciones, modo y ajustes de avisos.`)) return;
  const r = await api('/backup/restore', { method: 'POST', body: data });
  const pl = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  toast(`Restaurada: ${pl(r.automations, 'rutina', 'rutinas')} y ${pl(r.devices, 'dispositivo', 'dispositivos')}`);
  await refreshAutomations(); info = await api('/info'); renderInfo(); loadAudit();
}));
$('#backup-now').addEventListener('click', guard(async () => {
  await api('/backups', { method: 'POST' }); await loadBackups(); loadAudit(); toast('Copia creada');
}));

// ---------- Mi cuenta ----------
function renderAccount() {
  const on = !!me.totp_enabled;
  $('#totp-status').textContent = on ? 'Activada. Al entrar se te pedirá un código de tu app.' : 'Desactivada. Actívala para que nadie pueda entrar solo con tu contraseña.';
  $('#totp-start').hidden = on; $('#totp-disable').hidden = !on; $('#totp-setup').hidden = true;
}
$('#totp-start').addEventListener('click', guard(async () => {
  const r = await api('/me/totp/setup', { method: 'POST' });
  $('#totp-qr').src = r.qr; $('#totp-secret').textContent = r.secret;
  $('#totp-setup').hidden = false; $('#totp-start').hidden = true;
}));
$('#totp-enable').addEventListener('submit', guard(async e => {
  e.preventDefault();
  await api('/me/totp/enable', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) });
  e.target.reset(); me.totp_enabled = 1; renderAccount(); toast('2FA activada');
}));
$('#totp-disable').addEventListener('submit', guard(async e => {
  e.preventDefault();
  await api('/me/totp/disable', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) });
  e.target.reset(); me.totp_enabled = 0; renderAccount(); toast('2FA desactivada');
}));
$('#pw-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  await api('/me/password', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) });
  e.target.reset(); toast('Contraseña cambiada. Vuelve a iniciar sesión.'); showLogin();
}));

const when = ts => new Date(ts * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
const browserOf = ua => !ua ? 'Navegador desconocido' : /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome'
  : /Firefox\//.test(ua) ? 'Firefox' : /Safari\//.test(ua) ? 'Safari' : ua.split(/[ /]/)[0];
const loadSessions = guard(async () => {
  const list = await api('/me/sessions');
  $('#sessions').replaceChildren(...list.map(sn => h('li', {},
    h('span', {}, h('strong', {}, sn.current ? 'Este dispositivo' : (sn.ip || 'IP desconocida')),
      h('span', { class: 'sub' }, `${browserOf(sn.ua)}, desde ${sn.created ? when(sn.created) : 'antes de la actualización'}`)),
    sn.current ? null : h('button', { class: 'small danger', onclick: guard(async () => { await api(`/me/sessions/${sn.id}`, { method: 'DELETE' }); loadSessions(); }) }, 'Cerrar'))));
});
$('#revoke-others').addEventListener('click', guard(async () => {
  await api('/me/sessions/revoke-others', { method: 'POST' }); loadSessions(); toast('Otras sesiones cerradas');
}));

// ---------- Administración ----------
const loadUsers = guard(async () => {
  const users = await api('/users');
  $('#users').replaceChildren(...users.map(u => h('li', {}, h('span', {}, h('strong', {}, u.username),
    h('span', { class: 'sub' }, `${u.role === 'admin' ? 'Administrador' : 'Usuario'}${u.totp_enabled ? ', con 2FA' : ''}`)),
    u.id === me.id ? h('span', { class: 'muted' }, 'Tú') : h('span', { class: 'actions' },
      h('button', { class: 'small ghost', onclick: guard(async () => {
        await api(`/users/${u.id}`, { method: 'PATCH', body: { role: u.role === 'admin' ? 'user' : 'admin' } }); loadUsers(); loadAudit();
      }) }, u.role === 'admin' ? 'Hacer usuario' : 'Hacer admin'),
      u.totp_enabled ? h('button', { class: 'small ghost', onclick: guard(async () => {
        if (!confirm(`¿Quitar la 2FA de ${u.username}?`)) return;
        await api(`/users/${u.id}/reset-2fa`, { method: 'POST' }); loadUsers(); loadAudit();
      }) }, 'Quitar 2FA') : null,
      h('button', { class: 'small danger', onclick: guard(async () => {
        if (!confirm(`¿Borrar a ${u.username}?`)) return;
        await api(`/users/${u.id}`, { method: 'DELETE' }); loadUsers(); loadAudit();
      }) }, 'Borrar')))));
});
$('#user-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  await api('/users', { method: 'POST', body: Object.fromEntries(new FormData(e.target)) });
  e.target.reset(); toast('Usuario creado'); loadUsers(); loadAudit();
}));
const loadAudit = guard(async () => {
  const rows = await api('/audit?limit=200');
  $('#audit').replaceChildren(...rows.map(r => h('li', {}, h('span', {}, when(r.ts)), h('strong', {}, r.username ?? 'sistema'),
    h('span', {}, `${r.action} ${r.detail ?? ''}`))));
});

// ---------- Tiempo real ----------
function connectWs() {
  if (ws) ws.close();
  const sock = ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws`);
  sock.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === 'devices') {
      devices = new Map(m.devices.map(d => [d.name, d])); renderDevices();
      if (info.ha === false) api('/info').then(i => { info = i; renderInfo(); }).catch(() => {});  // HA acaba de conectar
    }
    else if (m.type === 'state' || m.type === 'availability') {
      const d = devices.get(m.device);
      if (!d) return;
      if (m.state) d.state = m.state;
      if ('available' in m) {
        if (d.available !== false && m.available === false) toast(`${devTitle(d)} se ha desconectado`, true);
        d.available = m.available;
      }
      updateCard(m.device);
    } else if (m.type === 'bridge') {
      $('#bridge').hidden = false;
      $('#bridge').textContent = m.online ? 'Zigbee conectado' : 'Zigbee desconectado';
      $('#bridge').className = 'chip ' + (m.online ? 'ok' : 'bad');
    } else if (m.type === 'notification') {
      onNotification(m);
    } else if (m.type === 'mode') {
      info.mode = m.mode; api('/info').then(i => { info = i; renderInfo(); }).catch(() => {});
    } else if (m.type === 'bridge_event' && m.data && m.data.type === 'device_joined') {
      toast(`Nuevo dispositivo: ${m.data.data?.friendly_name ?? ''}`);
    }
  };
  sock.onclose = () => { if (me && ws === sock) setTimeout(connectWs, 3000); };
}

if ('serviceWorker' in navigator && location.protocol === 'https:') navigator.serviceWorker.register('/sw.js').catch(() => {});

(async () => {
  try { me = await api('/me'); await showApp(); } catch { showLogin(); }
})();
