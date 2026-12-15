/* Safe Learners — Admin Control dashboard.
   Reads live data from /api/safe-learners/dashboard. Nothing on this page is
   invented: without a school admin sign-in you get the sign-in screen, and an
   empty school shows empty states. */

'use strict';

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

const TOKEN_KEY = 'sia_admin_token';
const API = '/api';

const DAYS = [
  ['mon', 'Monday'], ['tue', 'Tuesday'], ['wed', 'Wednesday'], ['thu', 'Thursday'],
  ['fri', 'Friday'], ['sat', 'Saturday'], ['sun', 'Sunday'],
];

function token() {
  try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
}

function naira(value) {
  const n = Number(value || 0);
  return '₦' + n.toLocaleString('en-NG');
}

function timeAgo(iso) {
  if (!iso) return 'never';
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return 'never';
  const secs = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (secs < 60) return 'just now';
  if (secs < 3600) return Math.floor(secs / 60) + ' min ago';
  if (secs < 86400) return Math.floor(secs / 3600) + ' h ago';
  return Math.floor(secs / 86400) + ' d ago';
}

function clock(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('en-NG', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function fmtTimer(seconds) {
  const m = String(Math.floor(seconds / 60)).padStart(2, '0');
  const s = String(seconds % 60).padStart(2, '0');
  return m + ':' + s;
}

function safe(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/* ─────────────────────────────── state ─────────────────────────────── */

const DEFAULT_GUARD = {
  offline_grace_hours: 72,
  tamper_screenshot_sensitivity: 'medium',
  master_pin_policy: 'school_admin',
  unlock_ticket_minutes: 30,
  screenshot_retention_days: 30,
};

const state = {
  devices: [],
  students: [],
  studentDevices: [],
  alerts: [],
  pricing: [],
  subscriptions: [],
  payments: [],
  rules: {},
  guard: { ...DEFAULT_GUARD },
  codes: [],
  logs: [],
  monitor: {},
  activeDevice: null,
  page: 'overview',
};

/* ────────────────────────────── api helpers ────────────────────────────── */

async function api(path, options) {
  const opts = Object.assign({ headers: {} }, options || {});
  opts.headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers);
  if (token()) opts.headers.Authorization = 'Bearer ' + token();
  const response = await fetch(API + path, opts);
  let body = null;
  try { body = await response.json(); } catch (e) { body = null; }
  if (!response.ok) {
    const detail = (body && (body.detail || body.message)) || ('Request failed (' + response.status + ')');
    throw new Error(detail);
  }
  return body;
}

async function loadLive() {
  if (!token()) { showGate(); return; }
  try {
    const data = await api('/safe-learners/dashboard');
    state.devices = (data.devices || []).map((d) => ({
      ...d,
      student_email: d.student_email || '',
      last_sync: d.last_sync,
    }));
    state.alerts = data.alerts || [];
    state.pricing = data.pricing || [];
    state.kpi = data.kpi || null;
    state.logs = (data.devices || []).length ? state.logs : [];
    hideGate();

    // Optional side data; a failure here must not empty the main screen.
    api('/safe-learners/subscriptions').then((subs) => {
      state.subscriptions = subs.subscriptions || [];
      state.payments = subs.payments || [];
      renderSubscriptions();
      renderPayments();
    }).catch(() => {});
    api('/safe-learners/rules').then((rules) => {
      if (rules && rules.browser) { state.rules = rules; renderRules(); }
    }).catch(() => {});
    api('/safe-learners/guard-settings').then((g) => {
      state.guard = Object.assign({}, DEFAULT_GUARD, g || {});
      renderGuardSettings();
    }).catch(() => {});
    api('/safe-learners/pairing-codes').then((r) => {
      state.codes = r.codes || [];
      renderCodes();
    }).catch(() => {});
    api('/safe-learners/students').then((r) => {
      state.students = r.students || [];
      state.studentDevices = r.devices || [];
      renderStudents();
    }).catch(() => {});

    checkActivationPin();
  } catch (e) {
    if (String(e.message || '').indexOf('401') >= 0 || /not authenticated|credentials/i.test(e.message || '')) {
      clearSession();
      showGate('Your session ended. Sign in again.');
      return;
    }
    showGate(e.message || 'The server did not answer. Try again.');
  }
}

/* ──────────────────────────────── render ──────────────────────────────── */

function renderAll() {
  renderKPIs();
  renderFeed();
  renderHealth();
  renderDevices();
  renderStudents();
  renderRules();
  renderMonitors();
  renderLogs();
  renderPlans();
  renderSubscriptions();
  renderPayments();
  renderCodes();
  renderGuardSettings();
  $('#nav-device-count').textContent = state.devices.length;
  $('#admin-name').textContent = localStorage.getItem('sia_admin_name') || 'School admin';
  $('#admin-email').textContent = localStorage.getItem('sia_admin_email') || '—';
}

function renderKPIs() {
  const online = state.devices.filter((d) => d.guard_status === 'Protected').length;
  const blocked = state.alerts.filter((a) => {
    const t = new Date(a.occurred_at || 0).getTime();
    return Date.now() - t < 24 * 3600 * 1000;
  }).length;
  const monthly = (state.pricing.find((p) => p.id === 'monthly') || state.pricing[0] || {}).price || 0;
  const activeSubs = state.subscriptions.filter((s) => s.status === 'Active').length;
  const kpi = state.kpi || {};

  $('#kpi-students').textContent = kpi.students != null ? kpi.students : state.devices.length;
  $('#kpi-online').textContent = kpi.online_devices != null ? kpi.online_devices : online;
  $('#kpi-online-note').textContent = 'of ' + (kpi.total_devices != null ? kpi.total_devices : state.devices.length) + ' computers';
  $('#kpi-blocked').textContent = kpi.blocked_today != null ? kpi.blocked_today : blocked;
  $('#kpi-revenue').textContent = naira(kpi.monthly_revenue != null ? kpi.monthly_revenue : monthly * activeSubs);
  $('#kpi-revenue-note').textContent = 'from ' + (kpi.active_subscriptions != null ? kpi.active_subscriptions : activeSubs) + ' active plans';
  $('#online-count').textContent = online;
  $('#overview-sync').textContent = 'Updated ' + new Date().toLocaleTimeString('en-NG', { hour: '2-digit', minute: '2-digit' });
  $('#bell-badge').textContent = String(state.alerts.filter((a) => (a.severity || '') !== 'LOW').length);
}

function severityClass(sev) {
  const s = String(sev || '').toUpperCase();
  if (s === 'CRITICAL' || s === 'HIGH') return 'high';
  if (s === 'MEDIUM') return 'medium';
  return 'low';
}

function feedIcon(kind) {
  const k = String(kind || '');
  if (k.indexOf('usb') >= 0 || k.indexOf('physical') >= 0) return '🔌';
  if (k.indexOf('site') >= 0 || k.indexOf('browser') >= 0 || k.indexOf('download') >= 0) return '🌐';
  if (k.indexOf('appcontrol') >= 0 || k.indexOf('kiosk') >= 0) return '🖥';
  return '🛡';
}

function renderFeed() {
  const feed = $('#security-feed');
  if (!state.alerts.length) {
    feed.innerHTML = '<p class="empty">No alerts yet. The guard reports here in real time.</p>';
    return;
  }
  feed.innerHTML = state.alerts.slice(0, 20).map((a) => `
    <div class="feed-item">
      <span class="feed-ico ${severityClass(a.severity)}">${feedIcon(a.kind)}</span>
      <div class="feed-body">
        <strong>${safe(a.student_name || a.device_name || 'Device')}</strong>
        <p>${safe(a.description || a.kind)}</p>
      </div>
      <div class="feed-meta">
        <span class="badge ${String(a.severity || '').toLowerCase()}">${safe(a.severity || 'LOW')}</span>
        <span>${timeAgo(a.occurred_at)}</span>
      </div>
    </div>`).join('');

  $('#bell-list').innerHTML = state.alerts.slice(0, 8).map((a) => `
    <div class="dd-item">
      <strong>${safe(a.student_name || a.device_name || 'Device')}</strong>
      <span>${safe(a.description || a.kind)} · ${timeAgo(a.occurred_at)}</span>
    </div>`).join('') || '<p class="dd-item muted">No new alerts.</p>';
}

function renderHealth() {
  const total = Math.max(state.devices.length, 1);
  const counts = { Protected: 0, Offline: 0, 'Service Missing': 0 };
  state.devices.forEach((d) => { counts[d.guard_status] = (counts[d.guard_status] || 0) + 1; });
  $('#health-protected').style.width = (counts.Protected / total) * 100 + '%';
  $('#health-offline').style.width = (counts.Offline / total) * 100 + '%';
  $('#health-missing').style.width = (counts['Service Missing'] / total) * 100 + '%';
  $('#health-protected-n').textContent = counts.Protected;
  $('#health-offline-n').textContent = counts.Offline;
  $('#health-missing-n').textContent = counts['Service Missing'];
  const watched = state.devices.filter((d) => d.active_monitoring).length;
  $('#monitor-count').textContent = watched + ' screen' + (watched === 1 ? '' : 's') + ' watched';
}

function statusClass(status) {
  const s = String(status || '').toLowerCase();
  if (s === 'protected') return 'protected';
  if (s === 'offline') return 'offline';
  if (s === 'service missing') return 'missing';
  return 'offline';
}

function subClass(status) {
  const s = String(status || '').toLowerCase();
  if (s === 'active') return 'active';
  if (s === 'expired') return 'expired';
  if (s === 'inactive') return 'inactive';
  return 'unassigned';
}

function initials(name) {
  return String(name || '?').split(/\s+/).slice(0, 2).map((p) => p[0] || '').join('').toUpperCase();
}

function renderDevices() {
  const tbody = $('#device-table tbody');
  const query = ($('#device-filter').value || '').trim().toLowerCase();
  const rows = state.devices.filter((d) => {
    if (!query) return true;
    return [d.student_name, d.student_email, d.display_name, d.hardware_uuid, d.device_code]
      .filter(Boolean).join(' ').toLowerCase().includes(query);
  });
  $('#device-empty').hidden = rows.length > 0;
  tbody.innerHTML = rows.map((d) => `
    <tr data-device="${safe(d.id)}">
      <td>
        <div class="stu">
          <span class="avatar">${initials(d.student_name)}</span>
          <div><strong>${safe(d.student_name || 'Unassigned')}</strong><span>${safe(d.student_email || d.class_name || 'No student linked')}</span></div>
        </div>
      </td>
      <td><span class="mono">${safe(d.hardware_uuid || d.display_name)}</span><br><span class="tiny muted">${safe(d.device_code || '')}</span></td>
      <td><span class="status ${statusClass(d.guard_status)}">${safe(d.guard_status)}</span></td>
      <td><span class="status ${subClass(d.subscription_status)}">${safe(d.subscription_status)}</span></td>
      <td class="muted">${timeAgo(d.last_sync)}</td>
      <td class="right"><div class="row-actions">
        <button class="btn ghost small" data-act="drawer" data-id="${safe(d.id)}">Controls</button>
      </div></td>
    </tr>`).join('');
}

function renderStudents() {
  const tbody = $('#student-table tbody');
  if (!tbody) return;
  const rows = state.students || [];
  const empty = $('#student-empty');
  if (empty) empty.hidden = rows.length > 0;
  tbody.innerHTML = rows.map((s) => `
    <tr data-student="${safe(s.id)}">
      <td>
        <div class="stu">
          <span class="avatar">${initials(s.full_name)}</span>
          <div><strong>${safe(s.full_name)}</strong><span>${s.login_email ? safe(s.login_email) : 'ID ' + safe(s.student_code || '')}${s.has_login ? '' : ' · no login yet'}${s.admission_no ? ' · ' + safe(s.admission_no) : ''}</span></div>
        </div>
      </td>
      <td class="muted">${safe(s.class_name || '—')}</td>
      <td>${s.device_id
        ? '<span class="mono">' + safe(s.device_code || s.device_name || '') + '</span><br><span class="tiny muted">' + safe(s.device_name || '') + '</span>'
          + (s.activation_status === 'AWAITING_ADMIN_APPROVAL' ? '<br><span class="status inactive">Awaiting approval</span>' : '')
          + (s.activation_status === 'ACTIVE' ? '<br><span class="status active">Active</span>' : '')
          + (s.active_monitoring ? ' <span class="status expired">Monitored</span>' : '')
        : '<span class="tiny muted">Not on a computer</span>'}</td>
      <td>${s.device_id ? '<span class="status ' + statusClass(s.guard_status) + '">' + safe(s.guard_status || '') + '</span>' : '<span class="status inactive">—</span>'}</td>
      <td class="right"><div class="row-actions">
        ${s.device_id && s.activation_status === 'AWAITING_ADMIN_APPROVAL' ? '<button class="btn primary small" data-act="approve-device" data-id="' + safe(s.device_id) + '">Approve / Activate</button>' : ''}
        ${s.device_id && s.activation_status === 'ACTIVE' ? '<button class="btn ghost small" data-act="deactivate-device" data-id="' + safe(s.device_id) + '">Deactivate computer</button>' : ''}
        <button class="btn ${s.activation_allowed ? 'ghost' : 'primary'} small" data-act="allow" data-id="${safe(s.id)}" data-allowed="${s.activation_allowed ? '1' : '0'}">${s.activation_allowed ? 'Activation on' : 'Activate'}</button>
        <button class="btn ghost small" data-act="code" data-id="${safe(s.id)}">Code</button>
        <button class="btn ghost small" data-act="password" data-id="${safe(s.id)}">${s.has_login ? 'New password' : 'Set password'}</button>
        <button class="btn ghost small" data-act="remove-student" data-id="${safe(s.id)}">Remove</button>
      </div></td>
    </tr>`).join('');
}

async function addStudent(event) {
  event.preventDefault();
  const note = $('#student-msg');
  note.textContent = 'Saving…';
  try {
    await api('/safe-learners/students', {
      method: 'POST',
      body: JSON.stringify({
        full_name: $('#student-name').value.trim(),
        class_name: $('#student-class').value.trim(),
        admission_no: $('#student-admission').value.trim(),
        email: $('#student-email').value.trim(),
        password: $('#student-password').value.trim(),
      }),
    });
    $('#student-modal').hidden = true;
    $('#student-form').reset();
    note.textContent = '';
    await loadStudents();
    const added = (state.students || []).slice(-1)[0];
    toast(added
      ? 'Student added. Login: ' + (added.login_email || added.student_code) + ' and the password you typed.'
      : 'Student added.', 'ok');
  } catch (e) {
    note.textContent = e.message;
  }
}

async function loadStudents() {
  try {
    const r = await api('/safe-learners/students');
    state.students = r.students || [];
    state.studentDevices = r.devices || [];
    renderStudents();
  } catch (e) { toast(e.message, 'error'); }
}

async function approveDevice(deviceId) {
  try {
    await api('/safe-learners/devices/' + deviceId + '/approve', { method: 'POST', body: '{}' });
    await loadStudents();
    toast('Device approved. Lockdown is active on that computer.', 'ok');
  } catch (e) { toast(e.message, 'error'); }
}

async function deactivateDevice(deviceId) {
  if (!confirm('Deactivate this computer? It will be unlocked and the student can sign out.')) return;
  try {
    await api('/safe-learners/devices/' + deviceId + '/deactivate', { method: 'POST', body: '{}' });
    await loadStudents();
    toast('Computer deactivated and unlocked.', 'ok');
  } catch (e) { toast(e.message, 'error'); }
}

async function toggleStudentActivation(studentId, currentlyAllowed) {
  try {
    await api('/safe-learners/students/' + studentId + '/allow', {
      method: 'POST',
      body: JSON.stringify({ allowed: !currentlyAllowed }),
    });
    await loadStudents();
    toast(currentlyAllowed
      ? 'Activation turned off for this student.'
      : 'Activation is on. Sign in on that student\'s computer, or keep the app open: the computer joins in about 20 seconds.', 'ok');
  } catch (e) { toast(e.message, 'error'); }
}

async function showStudentCode(studentId) {
  const student = (state.students || []).find((s) => String(s.id) === String(studentId));
  if (!student) return;
  try {
    let code = student.activation_code;
    let expires = '';
    if (!code) {
      const r = await api('/safe-learners/students/' + student.id + '/activation-code', { method: 'POST' });
      code = r.activation_code;
      expires = r.expires_at || '';
      student.activation_code = code;
      renderStudents();
    }
    $('#code-student').textContent = student.full_name;
    $('#code-value').textContent = code;
    $('#code-expiry').textContent = expires ? 'expires ' + clock(expires) : 'expires in 24 hours';
    $('#code-modal').hidden = false;
  } catch (e) { toast(e.message, 'error'); }
}

function openPasswordModal(studentId) {
  const student = (state.students || []).find((s) => String(s.id) === String(studentId));
  if (!student) return;
  $('#password-student').textContent = student.full_name;
  $('#password-login-id').textContent = 'Student ID: ' + student.student_code + '. The student types this ID (or their email) and the password below in the Safe Learners app.';
  $('#password-email').value = student.login_email || '';
  $('#password-value').value = '';
  $('#password-msg').textContent = '';
  $('#password-modal').dataset.student = student.id;
  $('#password-modal').hidden = false;
  $('#password-value').focus();
}

async function saveStudentPassword(event) {
  event.preventDefault();
  const modal = $('#password-modal');
  const note = $('#password-msg');
  note.textContent = 'Saving…';
  try {
    const r = await api('/safe-learners/students/' + modal.dataset.student + '/password', {
      method: 'POST',
      body: JSON.stringify({
        password: $('#password-value').value.trim(),
        email: $('#password-email').value.trim(),
      }),
    });
    modal.hidden = true;
    $('#password-value').value = '';
    note.textContent = '';
    await loadStudents();
    toast('Login ready. Student ID ' + r.login_id + ' and the new password.', 'ok');
  } catch (e) { note.textContent = e.message; }
}

async function removeStudent(studentId) {
  if (!confirm('Remove this student from the register? Their computer stays activated.')) return;
  try {
    await api('/safe-learners/students/' + studentId, { method: 'DELETE' });
    await loadStudents();
    toast('Student removed.', 'ok');
  } catch (e) { toast(e.message, 'error'); }
}

async function assignStudentToDevice(studentId) {
  const device = state.activeDevice;
  if (!device) return;
  try {
    if (studentId) {
      await api('/safe-learners/devices/' + device.id + '/assign', {
        method: 'POST', body: JSON.stringify({ student_id: studentId }),
      });
    } else {
      await api('/safe-learners/devices/' + device.id + '/unassign', { method: 'POST' });
    }
    toast(studentId ? 'Student saved on this computer.' : 'Student taken off this computer.', 'ok');
    await loadLive();
    renderAll();
  } catch (e) { toast(e.message, 'error'); }
}

function renderRules() {
  const browser = state.rules.browser || {};
  $('#domain-chips').innerHTML = (browser.whitelist || []).map((d) => `
    <span class="chip">${safe(d)}<button data-remove-domain="${safe(d)}" title="Remove">✕</button></span>`).join('')
    || '<span class="tiny muted">No domains yet. Add the first one below.</span>';

  $$('#strict-toggles input[data-rule]').forEach((input) => {
    input.checked = !!browser[input.dataset.rule];
  });

  const appNames = (path) => String(path).split('/').pop().replace(/\.exe$/i, '');
  $('#app-list').innerHTML = (state.rules.allowed_apps || []).map((p) => `
    <div class="app-row">
      <span class="app-ico">🗔</span>
      <div><strong>${safe(appNames(p))}</strong><code>${safe(p)}</code></div>
      <button data-remove-app="${safe(p)}">Remove</button>
    </div>`).join('') || '<p class="tiny muted">No extra programs allowed.</p>';

  const homeInput = $('#home-url');
  if (homeInput) homeInput.value = browser.home_url || '';

  renderTimetable();
  const hw = (state.rules.schedule || {}).evening_homework || ['19:00', '21:00'];
  $('#hw-start').value = hw[0];
  $('#hw-end').value = hw[1];
  $('#tz').value = (state.rules.schedule || {}).timezone || 'Africa/Lagos';
}

function renderTimetable() {
  const days = (state.rules.schedule || {}).days || {};
  $('#timetable').innerHTML = DAYS.map(([key, label]) => {
    const slot = (days[key] || [])[0] || null;
    return `<div class="day-col ${slot ? '' : 'day-off'}">
      <h4>${label.slice(0, 3)}</h4>
      <label>Lock from</label>
      <input type="time" data-day="${key}" data-slot="start" value="${slot ? slot[0] : '08:00'}" />
      <label>Unlock at</label>
      <input type="time" data-day="${key}" data-slot="end" value="${slot ? slot[1] : '16:00'}" />
      <label class="tiny" style="margin-top:8px"><input type="checkbox" data-day="${key}" data-slot="on" ${slot ? 'checked' : ''} /> Lock this day</label>
    </div>`;
  }).join('');
  updateScheduleSummary();
}

function readTimetable() {
  const days = {};
  DAYS.forEach(([key]) => { days[key] = []; });
  $$('#timetable .day-col').forEach((col) => {
    const start = col.querySelector('[data-slot="start"]');
    const end = col.querySelector('[data-slot="end"]');
    const on = col.querySelector('[data-slot="on"]');
    if (on && on.checked && start.value && end.value) days[col.querySelector('[data-slot="start"]').dataset.day] = [[start.value, end.value]];
  });
  return days;
}

function updateScheduleSummary() {
  const days = readTimetable();
  const active = DAYS.filter(([key]) => (days[key] || []).length);
  if (!active.length) { $('#schedule-summary').textContent = 'No lock hours set'; return; }
  const first = days[active[0][0]][0];
  $('#schedule-summary').textContent = active.map(([, label]) => label.slice(0, 3)).join(', ') + ' · ' + first[0] + '–' + first[1];
}

function renderMonitors() {
  const grid = $('#monitor-grid');
  const online = state.devices;
  if (!online.length) {
    grid.innerHTML = '<p class="empty">No computers yet. Activate a student computer to watch its screen.</p>';
    return;
  }
  grid.innerHTML = online.map((d) => {
    const watched = !!state.monitor[d.id] || !!d.active_monitoring;
    const hasFrame = !!state.monitorLast[d.id];
    const liveLabel = hasFrame ? '● LIVE' : '○ CONNECTING';
    return `<article class="monitor-card">
      <div class="monitor-preview" data-watch="${safe(d.id)}">
        <canvas width="320" height="180" data-canvas="${safe(d.id)}"></canvas>
        ${watched ? '<span class="live-tag" data-live="' + safe(d.id) + '">' + liveLabel + '</span><span class="timer" data-timer="' + safe(d.id) + '">00:00</span>' : '<div class="offline-tag">Monitoring is OFF<br><small>Click to start watching</small></div>'}
      </div>
      <div class="monitor-body">
        <strong>${safe(d.student_name || 'Unassigned')}</strong>
        <span>${safe(d.display_name)} · ${safe(d.guard_status)}</span>
      </div>
    </article>`;
  }).join('');
  online.forEach((d) => {
    const watched = !!state.monitor[d.id] || !!d.active_monitoring;
    if (!watched) return;
    const canvas = $('#monitor-grid [data-canvas="' + d.id + '"]');
    if (!canvas) return;
    if (state.monitorLast[d.id]) drawImageUrl(canvas, state.monitorLast[d.id]);
    else drawWaiting(canvas, 'Waiting for the computer...');
  });
}

function drawWaiting(canvas, text) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  ctx.fillStyle = '#0d2b1a';
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = '#9FD2B4';
  ctx.font = Math.max(11, Math.round(w / 34)) + 'px system-ui, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text || 'Waiting for the computer...', w / 2, h / 2);
  ctx.textAlign = 'start';
  ctx.textBaseline = 'alphabetic';
}

function drawImageFit(canvas, img) {
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  ctx.fillStyle = '#0d2b1a';
  ctx.fillRect(0, 0, w, h);
  const scale = Math.min(w / img.width, h / img.height);
  const dw = img.width * scale, dh = img.height * scale;
  ctx.drawImage(img, (w - dw) / 2, (h - dh) / 2, dw, dh);
}

function drawImageUrl(canvas, url) {
  const img = new Image();
  img.onload = () => drawImageFit(canvas, img);
  img.src = url;
}

function renderLogs() {
  const filter = $('#log-filter').value;
  const rows = state.logs.filter((l) => filter === 'all' || l.category === filter);
  $('#log-table tbody').innerHTML = rows.map((l) => `
    <tr>
      <td class="muted">${clock(l.time)}</td>
      <td><strong>${safe(l.student)}</strong></td>
      <td class="mono">${safe(l.device)}</td>
      <td>${safe(l.event)}</td>
      <td><span class="status ${l.result === 'Blocked' ? 'expired' : 'active'}">${safe(l.result)}</span></td>
      <td>${l.minutes ? l.minutes + ' min' : '—'}</td>
    </tr>`).join('') || '<tr><td colspan="6" class="empty">No events for this filter.</td></tr>';
}

function renderPlans() {
  $('#plan-grid').innerHTML = state.pricing.map((p, index) => `
    <article class="plan-card ${p.is_active === false ? 'hidden-plan' : ''}" data-plan="${index}">
      <h3>${safe(p.name)}</h3>
      <p class="desc">${safe(p.description || '')}</p>
      <label class="plan-price"><span>₦</span><input type="number" min="0" step="50" value="${Number(p.price || 0)}" data-price="${index}" /></label>
      <div class="plan-meta">
        <span>Days: <input type="number" min="1" max="400" value="${Number(p.duration_days || 30)}" data-days="${index}" /></span>
        <label class="tiny"><input type="checkbox" data-active="${index}" ${p.is_active === false ? '' : 'checked'} /> Show</label>
      </div>
    </article>`).join('');
}

function renderSubscriptions() {
  const query = ($('#sub-search').value || '').trim().toLowerCase();
  const rows = state.subscriptions.filter((s) => !query || (s.name + ' ' + s.email).toLowerCase().includes(query));
  $('#sub-table tbody').innerHTML = rows.map((s) => `
    <tr>
      <td><div class="stu"><span class="avatar">${initials(s.name)}</span><div><strong>${safe(s.name)}</strong><span>${safe(s.email)}</span></div></div></td>
      <td>${safe(s.plan || '—')}</td>
      <td><span class="status ${subClass(s.status)}">${safe(s.status)}</span></td>
      <td class="muted">${s.expires_at ? new Date(s.expires_at).toLocaleDateString('en-NG', { day: '2-digit', month: 'short', year: 'numeric' }) : '—'}</td>
      <td class="right"><button class="btn ghost small" data-extend="${safe(s.user_id)}">Extend 30 d</button></td>
    </tr>`).join('') || '<tr><td colspan="5" class="empty">No student subscriptions yet.</td></tr>';
}

function renderPayments() {
  $('#pay-table tbody').innerHTML = state.payments.map((p) => `
    <tr>
      <td class="mono">${safe(p.reference || p.id)}<br><span class="tiny muted">${safe(p.provider || '')}</span></td>
      <td><strong>${naira(p.amount)}</strong></td>
      <td><span class="status ${p.status === 'success' ? 'active' : p.status === 'failed' ? 'expired' : 'inactive'}">${safe(p.status)}</span></td>
      <td class="muted">${clock(p.created_at)}</td>
    </tr>`).join('') || '<tr><td colspan="4" class="empty">No payments yet.</td></tr>';
}

function renderCodes() {
  $('#codes-table tbody').innerHTML = state.codes.map((c) => `
    <tr>
      <td class="mono" style="font-size:14px;color:#06401b"><strong>${safe(c.code)}</strong></td>
      <td class="muted">${clock(c.created_at)}</td>
      <td class="muted">${clock(c.expires_at)}</td>
      <td><span class="status ${c.used_at ? 'active' : 'inactive'}">${c.used_at ? 'Used' : 'Open'}</span></td>
    </tr>`).join('') || '<tr><td colspan="4" class="empty">No pairing codes yet.</td></tr>';
}

function renderGuardSettings() {
  $('#set-grace').value = state.guard.offline_grace_hours;
  $('#set-sensitivity').value = state.guard.tamper_screenshot_sensitivity;
  $('#set-pin').value = state.guard.master_pin_policy;
  $('#set-ticket-min').value = state.guard.unlock_ticket_minutes;
  $('#set-retention').value = state.guard.screenshot_retention_days;
}

/* ─────────────────────────────── actions ─────────────────────────────── */

function toast(message, kind) {
  const el = document.createElement('div');
  el.className = 'toast ' + (kind || 'ok');
  el.textContent = message;
  $('#toasts').appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; setTimeout(() => el.remove(), 300); }, 3400);
}

async function toggleMonitoring(device, next) {
  if (!device) return;
  state.monitor[device.id] = next;
  device.active_monitoring = next;
  if (next) {
    if (!state.monitor[device.id + ':start']) state.monitor[device.id + ':start'] = Date.now();
  } else {
    delete state.monitor[device.id];
    delete state.monitorLast[device.id];
    delete state.monitorFrames[device.id];
    delete state.monitorLastAt[device.id];
    disconnectMonitor(device.id);
  }
  renderMonitors();
  renderHealth();
  if (!state.demo) {
    try {
      await api('/safe-learners/devices/' + device.id + '/monitor', {
        method: 'POST', body: JSON.stringify({ active: next }),
      });
    } catch (e) { toast(e.message, 'error'); return; }
  }
  toast(next ? 'Active monitoring ON for ' + (device.student_name || device.display_name) : 'Active monitoring OFF', 'ok');
}

function openDrawer(device) {
  state.activeDevice = device;
  $('#drawer-name').textContent = device.display_name || 'Computer';
  $('#drawer-id').textContent = device.hardware_uuid || device.device_code || device.id;
  const sub = state.subscriptions.find((s) => s.email && device.student_email && s.email === device.student_email);
  $('#drawer-student').innerHTML = `
    <span class="avatar">${initials(device.student_name)}</span>
    <div><strong>${safe(device.student_name || 'No student linked')}</strong>
    <span>${safe(device.student_email || device.class_name || 'Unassigned computer')} · ${safe(device.device_code || '')}</span></div>`;
  $('#drawer-policy').textContent = 'v' + (device.policy_version || 1);
  $('#drawer-state').textContent = device.state === 'LOCKED' ? 'Locked' : 'Unlocked';
  $('#drawer-sync').textContent = timeAgo(device.last_sync);
  $('#ticket-box').hidden = true;
  $('#drawer-monitor').checked = !!(state.monitor[device.id] || device.active_monitoring);
  $$('#drawer-lock-seg button').forEach((b) => b.classList.toggle('active', b.dataset.cmd === (device.state === 'LOCKED' ? 'LOCK_NOW' : 'UNLOCK_NOW')));
  const select = $('#drawer-student-select');
  if (select) {
    const current = (state.students || []).find((s) => String(s.device_id || '') === String(device.id));
    select.innerHTML = '<option value="">No student</option>' + (state.students || []).map((s) =>
      '<option value="' + safe(s.id) + '">' + safe(s.full_name) + (s.class_name ? ' · ' + safe(s.class_name) : '') + '</option>'
    ).join('');
    select.value = current ? current.id : '';
  }
  $('#drawer-overlay').hidden = false;
  $('#device-drawer').hidden = false;
  void sub;
}

function closeDrawer() {
  $('#drawer-overlay').hidden = true;
  $('#device-drawer').hidden = true;
  state.activeDevice = null;
}

async function sendCommand(command) {
  const device = state.activeDevice;
  if (!device) return;
  if (!state.demo) {
    try {
      await api('/safe-learners/devices/' + device.id + '/command', {
        method: 'POST', body: JSON.stringify({ command }),
      });
    } catch (e) { toast(e.message, 'error'); return; }
  }
  if (command === 'LOCK_NOW') device.state = 'LOCKED';
  if (command === 'UNLOCK_NOW') device.state = 'UNLOCKED';
  $('#drawer-state').textContent = device.state === 'LOCKED' ? 'Locked' : 'Unlocked';
  $$('#drawer-lock-seg button').forEach((b) => b.classList.toggle('active', b.dataset.cmd === command));
  if (command === 'SYNC_POLICY') device.policy_version = (device.policy_version || 1) + 1;
  $('#drawer-policy').textContent = 'v' + device.policy_version;
  renderDevices();
  toast(command === 'LOCK_NOW' ? 'Lock command sent to the guard.' : command === 'UNLOCK_NOW' ? 'Unlock command sent to the guard.' : 'Policy refresh pushed.', 'ok');
}

async function generateTicket() {
  const device = state.activeDevice;
  if (!device) return;
  let ticket = 'SL-' + Math.random().toString(36).slice(2, 10).toUpperCase() + '-' + Date.now().toString(36).toUpperCase();
  let expires = new Date(Date.now() + 30 * 60 * 1000).toISOString();
  if (!state.demo) {
    try {
      const data = await api('/devices/' + device.id + '/unlock-ticket', {
        method: 'POST', body: JSON.stringify({ minutes: 30, reason: 'Parent request from admin dashboard' }),
      });
      ticket = data.ticket;
      expires = data.expires_at;
    } catch (e) { toast(e.message, 'error'); return; }
  }
  $('#ticket-value').textContent = ticket;
  $('#ticket-expiry').textContent = 'Valid for 30 minutes · ends ' + clock(expires);
  $('#ticket-box').hidden = false;
  toast('Unlock ticket created. It unlocks one computer only.', 'ok');
}

async function generatePairingCode() {
  let code = String(Math.floor(100000 + Math.random() * 900000));
  let expires = new Date(Date.now() + 10 * 60 * 1000).toISOString();
  if (!state.demo) {
    try {
      const data = await api('/safe-learners/pairing-codes', { method: 'POST' });
      code = data.pairing_code;
      expires = data.expires_at;
    } catch (e) { toast(e.message, 'error'); return; }
  }
  state.codes.unshift({ code, created_at: new Date().toISOString(), expires_at: expires, used_at: null });
  $('#pair-code-box').hidden = false;
  $('#pair-code-value').textContent = code;
  $('#pair-code-expiry').textContent = 'Valid for 10 minutes · ends ' + clock(expires);
  renderCodes();
  toast('Pairing code ' + code + ' is ready for This PC → Activation.', 'ok');
  return code;
}

async function saveRules() {
  const browser = {
    whitelist: (state.rules.browser.whitelist || []).slice(),
    home_url: ($('#home-url') ? $('#home-url').value.trim() : ''),
    block_external_links: $('#strict-toggles input[data-rule="block_external_links"]').checked,
    block_downloads: $('#strict-toggles input[data-rule="block_downloads"]').checked,
    disable_devtools: $('#strict-toggles input[data-rule="disable_devtools"]').checked,
    youtube_embed_only: $('#strict-toggles input[data-rule="youtube_embed_only"]').checked,
  };
  state.rules.browser = browser;
  state.rules.allowed_apps = state.rules.allowed_apps || [];
  state.rules.schedule = {
    timezone: $('#tz').value || 'Africa/Lagos',
    days: readTimetable(),
    evening_homework: [$('#hw-start').value || '19:00', $('#hw-end').value || '21:00'],
  };
  try {
    const result = await api('/safe-learners/rules', { method: 'PUT', body: JSON.stringify(state.rules) });
    if (result.study) state.rules.browser.home_url = result.study.home_url || '';
    const count = (result.study && result.study.allowed_domains || []).length;
    toast('Rules saved (' + count + ' allowed website' + (count === 1 ? '' : 's') + '). Active computers get them within 20 seconds.', 'ok');
  } catch (e) { toast(e.message, 'error'); return; }
  updateScheduleSummary();
}

async function savePricing() {
  const plans = state.pricing.map((p, index) => ({
    id: p.id,
    name: p.name,
    description: p.description,
    price: Number($('[data-price="' + index + '"]').value || 0),
    duration_days: Number($('[data-days="' + index + '"]').value || 30),
    is_active: $('[data-active="' + index + '"]').checked,
  }));
  state.pricing = plans;
  if (!state.demo) {
    try {
      await api('/config/pricing', { method: 'PUT', body: JSON.stringify({ plans }) });
    } catch (e) { toast(e.message, 'error'); return; }
  }
  renderPlans();
  renderKPIs();
  toast('Prices saved. Desktop Subscription screens will fetch the new amount.', 'ok');
}

async function extendSubscription(userId) {
  const row = state.subscriptions.find((s) => s.user_id === userId);
  if (!row) return;
  if (!state.demo) {
    try {
      const data = await api('/safe-learners/subscriptions/' + userId + '/extend', {
        method: 'POST', body: JSON.stringify({ days: 30 }),
      });
      row.expires_at = data.expires_at;
    } catch (e) { toast(e.message, 'error'); return; }
  } else {
    row.expires_at = new Date(Date.now() + 30 * 86400 * 1000).toISOString();
  }
  row.status = 'Active';
  renderSubscriptions();
  renderKPIs();
  toast(row.name + ' is active for another 30 days.', 'ok');
}

async function saveGuardSettings() {
  state.guard = {
    offline_grace_hours: Number($('#set-grace').value || 72),
    tamper_screenshot_sensitivity: $('#set-sensitivity').value,
    master_pin_policy: $('#set-pin').value,
    unlock_ticket_minutes: Number($('#set-ticket-min').value || 30),
    screenshot_retention_days: Number($('#set-retention').value || 30),
  };
  if (!state.demo) {
    try {
      await api('/safe-learners/guard-settings', { method: 'PUT', body: JSON.stringify(state.guard) });
    } catch (e) { toast(e.message, 'error'); return; }
  }
  $('#settings-note').textContent = 'Saved ' + new Date().toLocaleTimeString();
  toast('Guard settings saved.', 'ok');
}

async function emergencyLock() {
  try {
    const result = await api('/safe-learners/emergency-lock', { method: 'POST' });
    toast('Emergency lock sent to ' + (result.devices || 0) + ' devices.', 'ok');
  } catch (e) { toast(e.message, 'error'); return; }
  state.devices.forEach((d) => { d.state = 'LOCKED'; });
  renderDevices();
}

function exportLogs() {
  const header = ['Time', 'Student', 'Device', 'Event', 'Result', 'Study minutes'];
  const lines = state.logs.map((l) => [l.time, l.student, l.device, l.event, l.result, l.minutes || 0]);
  const csv = [header].concat(lines)
    .map((row) => row.map((cell) => '"' + String(cell == null ? '' : cell).replace(/"/g, '""') + '"').join(','))
    .join('\r\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = 'safe-learners-activity-' + new Date().toISOString().slice(0, 10) + '.csv';
  document.body.appendChild(link);
  link.click();
  link.remove();
  toast('Activity log exported as CSV.', 'ok');
}

/* ─────────────────────────────── navigation ─────────────────────────────── */

function showPage(page) {
  state.page = page;
  $$('.page').forEach((el) => el.classList.toggle('active', el.id === 'page-' + page));
  $$('.nav-item').forEach((el) => el.classList.toggle('active', el.dataset.page === page));
  $('#sidebar').classList.remove('open');
  window.scrollTo({ top: 0, behavior: 'smooth' });
  if (page === 'monitoring') renderMonitors();
}

/* ─────────────────────────────── monitors ─────────────────────────────── */

let monitorTimer = null;

state.monitorSockets = {};
state.monitorLast = {};
state.monitorFrames = {};
state.monitorLastAt = {};
state.monitorNextTry = {};
state.monitorStartedByModal = {};

function monitorSocketUrl(deviceId) {
  const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
  return scheme + location.host + '/api/ws/monitoring?device_id=' + encodeURIComponent(deviceId)
    + '&token=' + encodeURIComponent(token());
}

function connectMonitor(deviceId) {
  if (state.monitorSockets[deviceId]) return;
  let ws;
  try { ws = new WebSocket(monitorSocketUrl(deviceId)); } catch (e) { return; }
  state.monitorSockets[deviceId] = ws;
  ws.onopen = () => updateMonitorLabels(deviceId);
  ws.onmessage = (event) => {
    let msg = null;
    try { msg = JSON.parse(event.data); } catch (e) { return; }
    if (msg && msg.type === 'frame' && msg.image) showFrame(deviceId, msg.image);
  };
  ws.onclose = () => {
    if (state.monitorSockets[deviceId] === ws) delete state.monitorSockets[deviceId];
    state.monitorNextTry[deviceId] = Date.now() + 3000;
    updateMonitorLabels(deviceId);
  };
  ws.onerror = () => { try { ws.close(); } catch (e) {} };
}

function disconnectMonitor(deviceId) {
  const ws = state.monitorSockets[deviceId];
  if (!ws) return;
  delete state.monitorSockets[deviceId];
  try { ws.close(); } catch (e) {}
}

function showFrame(deviceId, dataUrl) {
  state.monitorFrames[deviceId] = (state.monitorFrames[deviceId] || 0) + 1;
  state.monitorLast[deviceId] = dataUrl;
  state.monitorLastAt[deviceId] = Date.now();
  const img = new Image();
  img.onload = () => {
    const card = $('#monitor-grid [data-canvas="' + deviceId + '"]');
    if (card) drawImageFit(card, img);
    const modal = $('#monitor-modal');
    if (!modal.hidden && modal.dataset.device === deviceId) drawImageFit($('#mm-canvas'), img);
    updateMonitorLabels(deviceId);
  };
  img.src = dataUrl;
}

function updateMonitorLabels(deviceId) {
  const tag = $('#monitor-grid [data-live="' + deviceId + '"]');
  if (tag) {
    const count = state.monitorFrames[deviceId] || 0;
    tag.textContent = count > 0 ? '● LIVE' : '○ CONNECTING';
  }
}

function tickMonitors() {
  const watched = state.devices.filter((d) => state.monitor[d.id] || d.active_monitoring);
  watched.forEach((d) => {
    const id = d.id;
    if (!state.monitorSockets[id]) {
      const due = state.monitorNextTry[id] || 0;
      if (Date.now() >= due) {
        state.monitorNextTry[id] = Date.now() + 3000;
        connectMonitor(id);
      }
    }
    const started = state.monitor[id + ':start'] || (state.monitor[id + ':start'] = Date.now());
    const text = fmtTimer(Math.floor((Date.now() - started) / 1000));
    const timer = $('#monitor-grid [data-timer="' + id + '"]');
    if (timer) timer.textContent = text;
  });

  const modal = $('#monitor-modal');
  if (!modal.hidden) {
    const id = modal.dataset.device;
    const started = state.monitor[id + ':start'] || Date.now();
    $('#mm-timer').textContent = fmtTimer(Math.floor((Date.now() - started) / 1000));
    const note = $('#mm-note');
    const connected = !!state.monitorSockets[id];
    const lastAt = state.monitorLastAt[id] || 0;
    const frames = state.monitorFrames[id] || 0;
    if (frames > 0 && Date.now() - lastAt < 5000) {
      note.textContent = 'Live screen from the student computer. Last picture ' + Math.max(0, Math.round((Date.now() - lastAt) / 1000)) + 's ago.';
    } else if (frames > 0) {
      note.textContent = 'Live is on, but the last picture is old. Waiting for the computer. Check that the student app is open and online.';
    } else if (connected) {
      note.textContent = 'Connected. Waiting for the computer to send its first picture. It starts when monitoring is ON in the student app.';
    } else {
      note.textContent = 'Connecting to the computer...';
    }
  }
}

async function openMonitorModal(device) {
  const alreadyOn = !!device.active_monitoring;
  if (!state.monitor[device.id]) state.monitor[device.id + ':start'] = Date.now();
  state.monitor[device.id] = true;
  renderMonitors();
  renderHealth();
  if (!alreadyOn) {
    state.monitorStartedByModal[device.id] = true;
    device.active_monitoring = true;
    try {
      await api('/safe-learners/devices/' + device.id + '/monitor', {
        method: 'POST', body: JSON.stringify({ active: true }),
      });
    } catch (e) { toast(e.message, 'error'); }
  }
  $('#mm-name').textContent = (device.student_name || 'Computer') + ' · ' + device.display_name;
  $('#mm-note').textContent = 'Starting live view...';
  $('#monitor-modal').dataset.device = device.id;
  $('#monitor-modal').hidden = false;
  drawWaiting($('#mm-canvas'), 'Waiting for the computer...');
  connectMonitor(device.id);
  tickMonitors();
}

async function closeMonitorModal() {
  const modal = $('#monitor-modal');
  if (modal.hidden) return;
  const id = modal.dataset.device;
  modal.hidden = true;
  if (!id) return;
  if (state.monitorStartedByModal[id]) {
    delete state.monitorStartedByModal[id];
    const device = state.devices.find((d) => String(d.id) === String(id));
    if (device) await toggleMonitoring(device, false);
  } else {
    disconnectMonitor(id);
  }
}

/* ─────────────────────────────── wiring ─────────────────────────────── */

function bind() {
  $$('.nav-item').forEach((btn) => btn.addEventListener('click', () => showPage(btn.dataset.page)));
  $$('.link[data-page], .profile-dd [data-page]').forEach((el) => el.addEventListener('click', (event) => {
    event.preventDefault();
    showPage(el.dataset.page);
    $('#profile-dd').classList.remove('open');
  }));

  $('#btn-menu').addEventListener('click', () => $('#sidebar').classList.toggle('open'));

  // Dropdowns
  $('#btn-bell').addEventListener('click', (event) => {
    event.stopPropagation();
    $('#bell-dd').classList.toggle('open');
    $('#profile-dd').classList.remove('open');
  });
  $('#btn-profile').addEventListener('click', (event) => {
    event.stopPropagation();
    $('#profile-dd').classList.toggle('open');
    $('#bell-dd').classList.remove('open');
  });
  document.addEventListener('click', () => {
    $('#bell-dd').classList.remove('open');
    $('#profile-dd').classList.remove('open');
  });

  $('#btn-logout').addEventListener('click', signOut);
  $('#dd-logout').addEventListener('click', signOut);
  function signOut() {
    clearSession();
    window.location.reload();
  }

  $('#global-search').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    const q = $('#global-search').value.trim();
    $('#device-filter').value = q;
    showPage('devices');
    renderDevices();
  });
  $('#global-search').addEventListener('input', () => {
    $('#device-filter').value = $('#global-search').value;
    renderDevices();
  });
  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      $('#global-search').focus();
    }
    if (event.key === 'Escape') {
      closeDrawer();
      closeMonitorModal();
    }
  });

  $('#device-filter').addEventListener('input', renderDevices);
  $('#sub-search').addEventListener('input', renderSubscriptions);
  $('#log-filter').addEventListener('change', renderLogs);
  $('#btn-refresh').addEventListener('click', async () => { await loadLive(); renderAll(); toast('Dashboard refreshed.', 'ok'); });
  $('#btn-export-logs').addEventListener('click', exportLogs);
  $('#btn-new-pairing').addEventListener('click', generatePairingCode);

  // Students
  $('#btn-add-student').addEventListener('click', () => {
    $('#student-msg').textContent = '';
    $('#student-modal').hidden = false;
    $('#student-name').focus();
  });
  $('#student-cancel').addEventListener('click', () => { $('#student-modal').hidden = true; });
  $('#student-form').addEventListener('submit', addStudent);
  $('#student-table').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-act]');
    if (!btn) return;
    if (btn.dataset.act === 'allow') toggleStudentActivation(btn.dataset.id, btn.dataset.allowed === '1');
    if (btn.dataset.act === 'approve-device') approveDevice(btn.dataset.id);
    if (btn.dataset.act === 'deactivate-device') deactivateDevice(btn.dataset.id);
    if (btn.dataset.act === 'code') showStudentCode(btn.dataset.id);
    if (btn.dataset.act === 'password') openPasswordModal(btn.dataset.id);
    if (btn.dataset.act === 'remove-student') removeStudent(btn.dataset.id);
  });
  $('#password-cancel').addEventListener('click', () => { $('#password-modal').hidden = true; });
  $('#password-form').addEventListener('submit', saveStudentPassword);
  $('#code-close').addEventListener('click', () => { $('#code-modal').hidden = true; });
  $('#code-modal').addEventListener('click', (event) => {
    if (event.target.id === 'code-modal') $('#code-modal').hidden = true;
  });
  $('#btn-copy-student-code').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('#code-value').textContent);
      toast('Activation code copied.', 'ok');
    } catch (e) { toast('Could not copy. Select the code by hand.', 'error'); }
  });
  $('#btn-assign-student').addEventListener('click', () => {
    assignStudentToDevice($('#drawer-student-select').value);
  });

  // Device table -> drawer
  $('#device-table').addEventListener('click', (event) => {
    const btn = event.target.closest('[data-act="drawer"]');
    const row = event.target.closest('tr[data-device]');
    const id = btn ? btn.dataset.id : row ? row.dataset.device : null;
    if (!id) return;
    const device = state.devices.find((d) => String(d.id) === String(id));
    if (device) openDrawer(device);
  });

  $('#drawer-close').addEventListener('click', closeDrawer);
  $('#drawer-overlay').addEventListener('click', closeDrawer);
  $('#drawer-lock-seg').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-cmd]');
    if (btn) sendCommand(btn.dataset.cmd);
  });
  $('#btn-ticket').addEventListener('click', generateTicket);
  $('#btn-push-policy').addEventListener('click', () => sendCommand('SYNC_POLICY'));
  $('#drawer-monitor').addEventListener('change', (event) => {
    if (state.activeDevice) toggleMonitoring(state.activeDevice, event.target.checked);
  });

  // Rules
  $('#domain-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const value = $('#domain-input').value.trim().toLowerCase().replace(/^https?:\/\//, '').replace(/\/.*$/, '');
    if (!value) return;
    state.rules.browser = state.rules.browser || {};
    state.rules.browser.whitelist = state.rules.browser.whitelist || [];
    if (state.rules.browser.whitelist.includes(value)) { toast('That domain is already approved.', 'error'); return; }
    state.rules.browser.whitelist.push(value);
    $('#domain-input').value = '';
    renderRules();
  });
  $('#domain-chips').addEventListener('click', (event) => {
    const btn = event.target.closest('[data-remove-domain]');
    if (!btn) return;
    state.rules.browser.whitelist = state.rules.browser.whitelist.filter((d) => d !== btn.dataset.removeDomain);
    renderRules();
  });
  $('#app-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const value = $('#app-input').value.trim();
    if (!value) return;
    state.rules.allowed_apps = state.rules.allowed_apps || [];
    state.rules.allowed_apps.push(value);
    $('#app-input').value = '';
    renderRules();
  });
  $('#app-list').addEventListener('click', (event) => {
    const btn = event.target.closest('[data-remove-app]');
    if (!btn) return;
    state.rules.allowed_apps = state.rules.allowed_apps.filter((p) => p !== btn.dataset.removeApp);
    renderRules();
  });
  $('#timetable').addEventListener('change', updateScheduleSummary);
  $('#btn-rules-save').addEventListener('click', saveRules);
  $('#btn-schedule-save').addEventListener('click', saveRules);
  $('#btn-rules-reset').addEventListener('click', async () => {
    try {
      const fresh = await api('/safe-learners/rules');
      if (fresh && fresh.browser) state.rules = fresh;
      renderRules();
      toast('Rules reloaded from the server. Press Save to push them to every PC.', 'ok');
    } catch (e) { toast(e.message, 'error'); }
  });

  // Monitors
  $('#monitor-grid').addEventListener('click', (event) => {
    const box = event.target.closest('[data-watch]');
    if (!box) return;
    const device = state.devices.find((d) => String(d.id) === String(box.dataset.watch));
    if (device) openMonitorModal(device);
  });
  $('#mm-close').addEventListener('click', closeMonitorModal);
  $('#monitor-modal').addEventListener('click', (event) => {
    if (event.target.id === 'monitor-modal') closeMonitorModal();
  });

  // Pricing
  $('#btn-pricing-save').addEventListener('click', savePricing);
  $('#btn-pricing-reload').addEventListener('click', async () => { await loadLive(); renderPlans(); renderKPIs(); toast('Prices reloaded.', 'ok'); });
  $('#plan-grid').addEventListener('change', () => { /* keep typed values until save */ });
  $('#sub-table').addEventListener('click', (event) => {
    const btn = event.target.closest('[data-extend]');
    if (btn) extendSubscription(btn.dataset.extend);
  });

  // Settings
  $('#btn-pair-generate').addEventListener('click', generatePairingCode);
  $('#btn-settings-save').addEventListener('click', saveGuardSettings);
  $('#btn-copy-code').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('#pair-code-value').textContent);
      toast('Pairing code copied.', 'ok');
    } catch (e) { toast('Could not copy. Select the code by hand.', 'error'); }
  });

  // Overview quick actions
  $('#qa-pair').addEventListener('click', async () => {
    showPage('settings');
    await generatePairingCode();
  });
  $('#qa-broadcast').addEventListener('click', async () => {
    showPage('rules');
    await saveRules();
  });
  $('#qa-lockall').addEventListener('click', () => {
    if (confirm('Lock every computer in the school now?')) emergencyLock();
  });
}

/* ──────────────────────────── sign-in and PIN ─────────────────────────── */

function clearSession() {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem('sia_admin_name');
    localStorage.removeItem('sia_admin_email');
  } catch (e) { /* private mode */ }
}

function showGate(message) {
  const gate = $('#auth-gate');
  if (!gate) return;
  gate.hidden = false;
  const box = $('#auth-gate-msg');
  if (box) box.textContent = message || '';
}

function hideGate() {
  const gate = $('#auth-gate');
  if (gate) gate.hidden = true;
}

function storeSession(body, fallbackEmail) {
  const role = String((body.user && body.user.role) || body.role || '').toLowerCase();
  if (['admin', 'school_admin', 'teacher', 'super_admin'].indexOf(role) < 0) {
    throw new Error('This account is not an admin account.');
  }
  try {
    localStorage.setItem(TOKEN_KEY, body.access_token || '');
    localStorage.setItem('sia_admin_name', (body.user && body.user.full_name) || fallbackEmail);
    localStorage.setItem('sia_admin_email', (body.user && body.user.email) || fallbackEmail);
  } catch (e) { /* private mode */ }
}

async function signIn(email, password) {
  const response = await fetch('/api/v1/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: email, password: password }),
  });
  let body = null;
  try { body = await response.json(); } catch (e) { body = null; }
  if (!response.ok) {
    throw new Error((body && body.detail) || 'The email or password is not correct.');
  }
  storeSession(body, email);
}

function showAuthPanel(which) {
  const panels = { signin: '#auth-form', signup: '#signup-form' };
  Object.keys(panels).forEach((key) => { $(panels[key]).hidden = key !== which; });
}

function bindAuth() {
  const form = $('#auth-form');
  if (!form) return;
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const btn = $('#auth-submit');
    const note = $('#auth-gate-msg');
    const email = $('#auth-email').value.trim();
    const password = $('#auth-password').value;
    if (!email) { if (note) note.textContent = 'Type your email address.'; return; }
    if (!password) { if (note) note.textContent = 'Type your password.'; return; }
    btn.disabled = true;
    if (note) note.textContent = 'Signing in…';
    try {
      await signIn(email, password);
      hideGate();
      await loadLive();
      renderAll();
      toast('Signed in. Loading live school data.', 'ok');
    } catch (e) {
      const message = String(e.message || '');
      if (note) {
        note.textContent = message.indexOf('No account found') >= 0
          ? 'No account with this email yet. Press "Create an admin account" to make one.'
          : message;
      }
    } finally {
      btn.disabled = false;
    }
  });

  const pwForm = $('#password-form');
  if (pwForm) {
    pwForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const msg = $('#password-msg');
      const current = $('#password-current').value;
      const next = $('#password-new').value;
      if (next.length < 8) { msg.textContent = 'Use at least 8 characters for the new password.'; return; }
      try {
        const r = await api('/safe-learners/change-password', {
          method: 'POST',
          body: JSON.stringify({ current_password: current, new_password: next }),
        });
        pwForm.reset();
        msg.textContent = (r && r.message) || 'Password changed.';
        toast('Password changed.', 'ok');
      } catch (e) {
        msg.textContent = e.message;
      }
    });
  }

  $('#show-signup').addEventListener('click', () => {
    $('#signup-msg').textContent = '';
    showAuthPanel('signup');
  });
  $('#show-signin').addEventListener('click', () => {
    $('#auth-gate-msg').textContent = '';
    showAuthPanel('signin');
  });
  // Create the school admin account. The school comes with the account, and
  // no email code is needed, so the admin can start at once.
  $('#signup-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const btn = $('#signup-submit');
    const note = $('#signup-msg');
    const school = $('#signup-school').value.trim();
    const name = $('#signup-name').value.trim();
    const email = $('#signup-email').value.trim();
    const password = $('#signup-password').value;

    if (school.length < 2) { note.textContent = 'Type the name of your school.'; return; }
    if (name.length < 2) { note.textContent = 'Type your full name.'; return; }
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) { note.textContent = 'Type a correct email address, for example name@gmail.com.'; return; }
    if (password.length < 8) { note.textContent = 'Use at least 8 characters for the password. You typed ' + password.length + '.'; return; }

    btn.disabled = true;
    note.textContent = 'Creating your account…';
    try {
      const response = await fetch('/api/safe-learners/admin-signup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: email,
          full_name: name,
          password: password,
          school_name: school,
        }),
      });
      let body = null;
      try { body = await response.json(); } catch (e) { body = null; }
      if (!response.ok) {
        const detail = body && body.detail;
        throw new Error(typeof detail === 'string' ? detail : 'Could not create the account. Check the fields and try again.');
      }
      storeSession(body, $('#signup-email').value.trim().toLowerCase());
      note.textContent = '';
      hideGate();
      await loadLive();
      renderAll();
      toast('School account ready. Now create your 6-digit activation PIN.', 'ok');
    } catch (e) {
      note.textContent = e.message;
    } finally {
      btn.disabled = false;
    }
  });

  // Activation PIN setup
  $('#pin-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const pin = $('#pin-input').value.trim();
    const again = $('#pin-confirm').value.trim();
    const note = $('#pin-msg');
    if (!/^\d{6}$/.test(pin)) { note.textContent = 'Use exactly 6 digits.'; return; }
    if (pin !== again) { note.textContent = 'The two PINs are not the same.'; return; }
    note.textContent = 'Saving…';
    try {
      await api('/safe-learners/activation-pin', { method: 'POST', body: JSON.stringify({ pin: pin }) });
      $('#pin-modal').hidden = true;
      $('#pin-input').value = '';
      $('#pin-confirm').value = '';
      note.textContent = '';
      await checkActivationPin();
      toast('Activation PIN saved. Give it to the computers you want to activate.', 'ok');
    } catch (e) { note.textContent = e.message; }
  });
  $('#pin-cancel').addEventListener('click', () => { $('#pin-modal').hidden = true; });
  $('#btn-pin-change').addEventListener('click', () => {
    $('#pin-modal').hidden = false;
    $('#pin-msg').textContent = '';
    $('#pin-input').value = '';
    $('#pin-confirm').value = '';
    $('#pin-input').focus();
  });
  $('#pin-input').addEventListener('input', () => {
    $('#pin-input').value = $('#pin-input').value.replace(/\D/g, '').slice(0, 6);
  });
  $('#pin-confirm').addEventListener('input', () => {
    $('#pin-confirm').value = $('#pin-confirm').value.replace(/\D/g, '').slice(0, 6);
  });
}

async function checkActivationPin() {
  try {
    const info = await api('/safe-learners/activation-pin');
    state.pin = info;
    renderPinCard();
    if (!info.has_pin) {
      $('#pin-modal').hidden = false;
      $('#pin-msg').textContent = 'Create this PIN before you activate any computer.';
      $('#pin-input').focus();
    }
  } catch (e) { /* the card stays in its empty state */ }
}

function renderPinCard() {
  const info = state.pin || {};
  const name = info.school_name || 'this school';
  const label = $('#pin-state');
  const note = $('#pin-note');
  const count = $('#pin-devices');
  if (count) count.textContent = String(info.devices == null ? 0 : info.devices);
  if (!label) return;
  if (info.has_pin) {
    label.textContent = 'PIN set';
    label.className = 'status protected';
    if (note) note.textContent = 'Computers given this PIN join ' + name + ' and appear in Students & Devices.';
  } else {
    label.textContent = 'No PIN yet';
    label.className = 'status missing';
    if (note) note.textContent = 'Create the 6-digit PIN first. You cannot activate a computer without it.';
  }
}

/* ─────────────────────────────── start ─────────────────────────────── */

(async function start() {
  bind();
  bindAuth();
  monitorTimer = setInterval(tickMonitors, 1000);
  await loadLive();
  renderAll();
  state.devices.forEach((d) => { if (d.active_monitoring) state.monitor[d.id] = true; });
  renderMonitors();
})();
