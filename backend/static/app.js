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
      h('h3', {}, d.name)),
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
