'use strict';
// Todo el texto de dispositivos se inserta con textContent (nunca innerHTML) para evitar XSS.
const $ = s => document.querySelector(s);
let me = null, ws = null, devices = new Map();
const cards = new Map();

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k.includes('-')) el.setAttribute(k, v);
    else el[k] = v;
  }
  for (const c of kids.flat()) if (c != null) el.append(c instanceof Node ? c : String(c));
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
    throw new Error(typeof d === 'string' ? d : d ? JSON.stringify(d) : r.statusText);
  }
  return data;
}

function toast(msg, error = false) {
  const t = $('#toast');
  t.textContent = msg; t.className = error ? 'show error' : 'show';
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.className = ''), 3500);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

// ---------- Sesión ----------
function showLogin() {
  me = null; if (ws) ws.close();
  $('#login').hidden = false; $('#app').hidden = true;
}

async function showApp() {
  $('#login').hidden = true; $('#app').hidden = false;
  $('#who').textContent = `${me.username} (${me.role})`;
  const admin = me.role === 'admin';
  $('#admin').hidden = !admin; $('#reload').hidden = !admin;
  devices = new Map((await api('/devices')).map(d => [d.name, d]));
  renderDevices(); loadAutomations(); renderAccount();
  if (admin) { loadUsers(); loadAudit(); }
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

// ---------- Mi cuenta ----------
function renderAccount() {
  const on = !!me.totp_enabled;
  $('#totp-status').textContent = on ? '✅ Activada' : '⚠️ Desactivada. Es muy recomendable activarla.';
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

$('#logout').addEventListener('click', guard(async () => { await api('/auth/logout', { method: 'POST' }); showLogin(); }));

// ---------- Dispositivos ----------
const fmt = (v, unit) => v == null ? '—' : typeof v === 'boolean' ? (v ? 'Sí' : 'No') : `${v}${unit ? ' ' + unit : ''}`;
const send = guard((name, payload) => api(`/devices/${encodeURIComponent(name)}/set`, { method: 'POST', body: payload }));

function control(d, f, v) {
  const label = f.label || f.name || f.property;
  const writable = (f.access & 2) !== 0;
  if (writable && f.type === 'binary') {
    const on = v === f.value_on;
    return h('button', { class: 'toggle' + (on ? ' on' : ''), onclick: () => send(d.name, { [f.property]: on ? f.value_off : f.value_on }) },
      `${label}: ${on ? 'ON' : 'OFF'}`);
  }
  if (writable && f.type === 'numeric' && f.value_min != null && f.value_max != null) {
    return h('label', { class: 'row' }, h('span', {}, label),
      h('input', { type: 'range', min: f.value_min, max: f.value_max, value: v ?? f.value_min,
        onchange: e => send(d.name, { [f.property]: Number(e.target.value) }) }));
  }
  if (writable && f.type === 'enum') {
    return h('label', { class: 'row' }, h('span', {}, label),
      h('select', { onchange: e => send(d.name, { [f.property]: e.target.value }) },
        (f.values || []).map(o => h('option', { value: o, selected: o === v }, o))));
  }
  return h('div', { class: 'row' }, h('span', {}, label), h('strong', {}, fmt(v, f.unit)));
}

function card(d) {
  const st = d.state || {};
  const dot = d.available === false ? 'off' : d.available ? 'on' : '';
  return h('article', { class: 'card' },
    h('div', { class: 'card-head' }, h('span', { class: 'dot ' + dot, title: d.available === false ? 'Sin conexión' : 'Conectado' }),
      h('h3', {}, d.name),
      d.features.some(chartable) ? h('button', { class: 'small', title: 'Histórico', 'aria-label': 'Ver histórico', onclick: () => openHistory(d) }, '📈') : null),
    h('small', {}, [d.vendor, d.model].filter(Boolean).join(' · ')),
    d.features.map(f => control(d, f, st[f.property])));
}

function renderDevices() {
  const grid = $('#devices');
  cards.clear();
  if (!devices.size) return grid.replaceChildren(h('p', { class: 'muted' }, 'No hay dispositivos todavía.'));
  grid.replaceChildren(...[...devices.values()].map(d => { const c = card(d); cards.set(d.name, c); return c; }));
}

function updateCard(name) {
  const d = devices.get(name), old = cards.get(name);
  if (!d || !old) return;
  const c = card(d); old.replaceWith(c); cards.set(name, c);
}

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
  const feats = d.features.filter(chartable);
  // Prioriza sensores (solo lectura) sobre controles
  feats.sort((a, b) => ((a.access & 2) - (b.access & 2)));
  $('#chart-title').textContent = d.name;
  $('#chart-prop').replaceChildren(...feats.map(f => h('option', { value: f.property }, f.label || f.name || f.property)));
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
  const yTicks = binary ? [0, 1] : [0, 1, 2, 3, 4].map(i => lo + (hi - lo) * i / 4);
  for (const v of yTicks) {
    axis.append(s('line', { class: 'grid', x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }));
    axis.append(s('text', { x: m.l - 6, y: y(v) + 4, 'text-anchor': 'end' }, binary ? (v ? 'ON' : 'OFF') : +v.toFixed(1)));
  }
  for (let i = 0; i <= 4; i++) {
    const t = t0 + (t1 - t0) * i / 4;
    axis.append(s('text', { x: x(t), y: H - 8, 'text-anchor': i === 0 ? 'start' : i === 4 ? 'end' : 'middle' }, fmtT(t)));
  }

  // Binario: escalones (el valor se mantiene hasta el siguiente cambio). Numérico: línea.
  let d = `M${x(pts[0][0])},${y(pts[0][1])}`;
  for (let i = 1; i < pts.length; i++) {
    const [t, v] = pts[i];
    d += binary ? `H${x(t)}V${y(v)}` : `L${x(t)},${y(v)}`;
  }
  if (binary) d += `H${x(t1)}`;

  const cross = s('line', { class: 'cross', y1: m.t, y2: H - m.b, visibility: 'hidden' });
  const dot = s('circle', { class: 'dot', r: 5, visibility: 'hidden' });
  const hit = s('rect', { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: 'transparent' });
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `Histórico de ${f.property}` },
    axis, s('path', { class: 'series', d }), cross, dot, hit);
  const tip = h('div', { class: 'tip', hidden: true });

  hit.addEventListener('pointermove', e => {
    const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
    const t = t0 + (px - m.l) / (W - m.l - m.r) * (t1 - t0);
    let lo2 = 0, hi2 = pts.length - 1;  // búsqueda binaria del punto más cercano
    while (lo2 < hi2) { const mid = (lo2 + hi2) >> 1; pts[mid][0] < t ? lo2 = mid + 1 : hi2 = mid; }
    if (lo2 > 0 && t - pts[lo2 - 1][0] < pts[lo2][0] - t) lo2--;
    const [pt, pv] = pts[lo2], cx = x(pt), cy = y(pv);
    cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); dot.setAttribute('cx', cx); dot.setAttribute('cy', cy);
    cross.setAttribute('visibility', 'visible'); dot.setAttribute('visibility', 'visible');
    tip.hidden = false; tip.textContent = `${fmtT(pt)} · ${fmtV(pv)}`;
    tip.style.left = `${cx / W * r.width}px`; tip.style.top = `${cy / H * r.height}px`;
  });
  hit.addEventListener('pointerleave', () => {
    tip.hidden = true; cross.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden');
  });
  box.replaceChildren(svg, tip);
}

// ---------- Automatizaciones ----------
function describe(t) {
  if (t.time) return `cada día a las ${t.time}`;
  let s = `${t.device}.${t.property}`;
  if ('to' in t) s += ` → ${t.to}`;
  if ('above' in t) s += ` > ${t.above}`;
  if ('below' in t) s += ` < ${t.below}`;
  if (t.for) s += ` durante ${t.for}s`;
  return s;
}

const loadAutomations = guard(async () => {
  const list = await api('/automations');
  $('#automations').replaceChildren(...list.map(a => h('li', { class: a.enabled ? '' : 'muted' },
    h('span', {}, h('strong', {}, a.name), ` — ${describe(a.trigger)}${a.enabled ? '' : ' (desactivada)'}`),
    h('button', { class: 'small', onclick: guard(async () => { await api(`/automations/${encodeURIComponent(a.id)}/run`, { method: 'POST' }); toast(`Ejecutada: ${a.name}`); }) }, 'Ejecutar'))));
});

$('#reload').addEventListener('click', guard(async () => {
  await api('/automations/reload', { method: 'POST' }); await loadAutomations(); toast('Automatizaciones recargadas');
}));

// ---------- Admin ----------
const loadUsers = guard(async () => {
  const users = await api('/users');
  $('#users').replaceChildren(...users.map(u => h('li', {}, h('span', {}, `${u.username} (${u.role})${u.totp_enabled ? ' 🔐' : ''}`),
    u.id === me.id ? null : h('button', { class: 'small danger', onclick: guard(async () => {
      if (!confirm(`¿Borrar a ${u.username}?`)) return;
      await api(`/users/${u.id}`, { method: 'DELETE' }); loadUsers(); loadAudit();
    }) }, 'Borrar'))));
});

$('#user-form').addEventListener('submit', guard(async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  await api('/users', { method: 'POST', body: f });
  e.target.reset(); toast('Usuario creado'); loadUsers(); loadAudit();
}));

const loadAudit = guard(async () => {
  const rows = await api('/audit');
  $('#audit').replaceChildren(...rows.map(r => h('li', {},
    `${new Date(r.ts * 1000).toLocaleString()}  ${r.username ?? '-'}  ${r.action}  ${r.detail ?? ''}`)));
});

// ---------- Tiempo real ----------
function connectWs() {
  if (ws) ws.close();
  const sock = ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws`);
  sock.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === 'devices') { devices = new Map(m.devices.map(d => [d.name, d])); renderDevices(); }
    else if (m.type === 'state' || m.type === 'availability') {
      const d = devices.get(m.device);
      if (!d) return;
      if (m.state) d.state = m.state;
      if ('available' in m) d.available = m.available;
      updateCard(m.device);
    }
    else if (m.type === 'bridge') {
      $('#bridge').textContent = `Zigbee: ${m.online ? 'en línea' : 'desconectado'}`;
      $('#bridge').className = 'pill ' + (m.online ? 'ok' : 'bad');
    }
    else if (m.type === 'bridge_event' && m.data && m.data.type === 'device_joined') {
      toast(`Nuevo dispositivo: ${m.data.data?.friendly_name ?? ''}`);
    }
  };
  sock.onclose = () => { if (me && ws === sock) setTimeout(connectWs, 3000); };
}

(async () => {
  try { me = await api('/me'); showApp(); } catch { showLogin(); }
})();
