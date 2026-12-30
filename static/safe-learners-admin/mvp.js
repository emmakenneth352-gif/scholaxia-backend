/* Safe Learners MVP Admin Control Dashboard */
(function () {
  'use strict';

  var API = '/api';
  var token = sessionStorage.getItem('sl_mvp_token') || '';
  var me = null;
  try { me = JSON.parse(sessionStorage.getItem('sl_mvp_user') || 'null'); } catch (e) { me = null; }
  var currentView = 'overview';
  var liveDeviceId = null;
  var liveTimer = null;
  var refreshTimer = null;
  var pendingReplayId = null;
  var replay = { sessionId: null, detail: null, index: 0, timer: null, playing: false, speed: 1 };

  function dur(seconds) {
    var s = Math.max(0, Math.round(Number(seconds) || 0));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return m + ':' + (r < 10 ? '0' : '') + r;
  }

  var $ = function (id) { return document.getElementById(id); };
  var ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(v) { return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) { return ESC_MAP[c]; }); }
  function money(n) { return '\u20A6' + Number(n || 0).toLocaleString('en-NG', { maximumFractionDigits: 0 }); }
  function fmt(iso) { if (!iso) return '\u2014'; var d = new Date(iso); return isNaN(d.getTime()) ? esc(iso) : d.toLocaleString(); }
  function ago(iso) {
    if (!iso) return 'never';
    var diff = (Date.now() - new Date(iso).getTime()) / 1000;
    if (diff < 90) return 'just now';
    if (diff < 3600) return Math.round(diff / 60) + ' min ago';
    if (diff < 86400) return Math.round(diff / 3600) + ' h ago';
    return Math.round(diff / 86400) + ' d ago';
  }

  var ICONS = {
    device: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    shield: '<path d="M12 3l7 3v5c0 4.4-2.9 7.6-7 9-4.1-1.4-7-4.6-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    eye: '<path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6z"/><circle cx="12" cy="12" r="2.6"/>',
    coin: '<circle cx="12" cy="12" r="9"/><path d="M14.5 9.5c-.5-1-1.5-1.5-2.7-1.5-1.6 0-2.8.8-2.8 2s1 1.7 2.8 2c1.8.3 2.8.8 2.8 2s-1.2 2-2.8 2c-1.3 0-2.3-.5-2.9-1.5M12 6.5v11"/>',
    users: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><path d="M16 5.2a3.2 3.2 0 010 5.8M17 14c2.3.5 4 2.7 4 6"/>',
    crown: '<path d="M3 8l4.5 3L12 5l4.5 6L21 8l-1.6 10H4.6L3 8z"/>',
    chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>'
  };
  function iconSvg(name) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' + (ICONS[name] || ICONS.chart) + '</svg>';
  }

  function toast(message, isError) {
    var el = $('toast');
    el.textContent = message;
    el.className = 'toast' + (isError ? ' error' : '');
    el.hidden = false;
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.hidden = true; }, 4200);
  }

  function openModal(title, html) {
    $('modalTitle').textContent = title;
    $('modalBody').innerHTML = html;
    $('modalBackdrop').hidden = false;
  }
  function closeModal() { $('modalBackdrop').hidden = true; $('modalBody').innerHTML = ''; }
  $('modalClose').onclick = closeModal;
  $('modalBackdrop').addEventListener('click', function (e) { if (e.target === $('modalBackdrop')) closeModal(); });

  function ApiError(message, status) { this.message = message; this.status = status; }
  ApiError.prototype = Object.create(Error.prototype);

  async function api(method, path, body, noAuth) {
    var headers = {};
    if (!noAuth && token) headers['Authorization'] = 'Bearer ' + token;
    if (body !== undefined && body !== null) headers['Content-Type'] = 'application/json';
    var res;
    try {
      res = await fetch(API + path, { method: method, headers: headers, body: (body !== undefined && body !== null) ? JSON.stringify(body) : undefined });
    } catch (e) {
      throw new ApiError('Network error: cannot reach the Safe Learners backend.', 0);
    }
    var data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (res.status === 401 && !noAuth) { logout(); throw new ApiError('Session expired. Sign in again.', 401); }
    if (!res.ok) {
      var detail = (data && data.detail) ? data.detail : ('Request failed (' + res.status + ')');
      if (typeof detail !== 'string') detail = JSON.stringify(detail);
      throw new ApiError(detail, res.status);
    }
    return data;
  }

  function logout() {
    token = ''; me = null;
    sessionStorage.removeItem('sl_mvp_token');
    sessionStorage.removeItem('sl_mvp_user');
    $('appShell').hidden = true;
    $('loginScreen').hidden = false;
    $('view').innerHTML = '';
    if (refreshTimer) clearInterval(refreshTimer);
    stopLive();
    stopReplay();
  }

  function badge(status) {
    var s = String(status || '').toUpperCase();
    var cls = 'gray';
    if (s === 'ACTIVE' || s === 'SUCCESS' || s === 'ACTIVE_SUBSCRIPTION') cls = 'green';
    else if (s === 'AWAITING_ADMIN_APPROVAL' || s === 'PENDING_ACTIVATION' || s === 'PRIORITY' || s === 'PENDING' || s === 'TRIAL') cls = 'amber';
    else if (s === 'DEACTIVATED' || s === 'FAILED' || s === 'EXPIRED') cls = 'red';
    return '<span class="badge ' + cls + '">' + esc(s.replace(/_/g, ' ')) + '</span>';
  }

  // ------------------------------------------------------------- auth
  var REMEMBER_KEY = 'sl_admin_email';
  try {
    var rememberedEmail = localStorage.getItem(REMEMBER_KEY);
    if (rememberedEmail) { $('loginEmail').value = rememberedEmail; $('rememberMe').checked = true; }
  } catch (e) { /* storage disabled */ }

  $('togglePassword').addEventListener('click', function () {
    var input = $('loginPassword');
    var show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    this.classList.toggle('on', show);
    this.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
    this.title = show ? 'Hide password' : 'Show password';
  });

  $('loginForm').addEventListener('submit', async function (e) {
    e.preventDefault();
    var msg = $('loginMsg');
    msg.className = 'msg'; msg.textContent = '';
    var btn = $('loginBtn'); btn.disabled = true;
    try {
      var emailValue = $('loginEmail').value.trim();
      var data = await api('POST', '/sl/auth/login', {
        email: emailValue,
        password: $('loginPassword').value
      }, true);
      if (!data.user || String(data.user.role).toLowerCase() !== 'admin') {
        throw new ApiError('This account is not an administrator account.', 403);
      }
      token = data.access_token; me = data.user;
      sessionStorage.setItem('sl_mvp_token', token);
      sessionStorage.setItem('sl_mvp_user', JSON.stringify(me));
      try {
        if ($('rememberMe').checked) localStorage.setItem(REMEMBER_KEY, emailValue);
        else localStorage.removeItem(REMEMBER_KEY);
      } catch (e2) { /* storage disabled */ }
      $('loginPassword').value = '';
      showApp();
    } catch (err) {
      msg.textContent = err.message || 'Sign in failed';
    } finally { btn.disabled = false; }
  });

  $('logoutBtn').onclick = logout;
  $('refreshBtn').onclick = function () { renderView(true); };

  function showApp() {
    $('loginScreen').hidden = true;
    $('appShell').hidden = false;
    $('adminName').textContent = me.full_name || 'Admin';
    $('adminEmail').textContent = me.email || '';
    var initial = (me.full_name || me.email || 'A').slice(0, 1).toUpperCase();
    $('adminAvatar').textContent = initial;
    $('topAvatar').textContent = initial;
    switchView('overview');
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = setInterval(function () {
      if (!token || !$('modalBackdrop').hidden) return;
      var a = document.activeElement;
      if (a && ['INPUT', 'TEXTAREA', 'SELECT'].indexOf(a.tagName) >= 0) return;
      if (currentView === 'monitoring' && liveDeviceId) return;
      if (currentView === 'recordings' && replay.sessionId) return;
      renderView(true);
    }, 6000);
  }

  // ----------------------------------------------------------- navigation
  document.querySelectorAll('.nav-item').forEach(function (btn) {
    btn.addEventListener('click', function () {
      switchView(btn.getAttribute('data-view'));
    });
  });

  var TITLES = {
    overview: ['Welcome Back, Admin! \uD83C\uDF93', 'Your Safe Learners control center is ready.'],
    devices: ['Devices & Activation', 'Approve devices, generate 6-digit activation codes and manage computers.'],
    allowlist: ['Approved Study Sites', 'Optional allowlist hints. With the background engine users browse freely and only blocked sites and apps are denied.'],
    blocked: ['Blocked Apps & Sites', 'Background VPN-style denylist: social media, video, gaming and bypass apps plus blocked websites.'],
    policy: ['Browser Policy', 'Chrome extension rules that block adult, social, ad and video sites and keep YouTube educational.'],
    subscriptions: ['Subscriptions & Plans', 'Plans, NGN pricing, Paystack/Flutterwave transactions and manual grants.'],
    monitoring: ['Monitoring & Tamper Feed', 'Live monitored frames, encrypted sessions and blocked-site/tamper events.'],
    recordings: ['Recordings & Replay', 'Archived screen frames from each monitoring session \u2014 watch activity again with timeline controls.']
  };

  function switchView(view) {
    if (!TITLES[view]) view = 'overview';
    currentView = view;
    document.querySelectorAll('.nav-item').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute('data-view') === view);
    });
    $('pageTitle').textContent = TITLES[view][0];
    $('pageSub').textContent = TITLES[view][1];
    if (view !== 'monitoring') stopLive();
    if (view !== 'recordings') stopReplay();
    renderView(false);
  }

  async function renderView(silent) {
    var view = $('view');
    if (!silent) view.innerHTML = '<div class="loading">Loading\u2026</div>';
    $('syncPill').innerHTML = '<span class="dot"></span> Syncing\u2026';
    try {
      if (currentView === 'overview') await renderOverview(view);
      else if (currentView === 'devices') await renderDevices(view);
      else if (currentView === 'allowlist') await renderAllowlist(view);
      else if (currentView === 'blocked') await renderBlocked(view);
      else if (currentView === 'policy') await renderPolicy(view);
      else if (currentView === 'subscriptions') await renderSubscriptions(view);
      else if (currentView === 'monitoring') await renderMonitoring(view);
      else if (currentView === 'recordings') await renderRecordings(view);
      $('syncPill').innerHTML = '<span class="dot"></span> Live \u00B7 ' + new Date().toLocaleTimeString();
    } catch (err) {
      if (err.status === 401) return;
      $('syncPill').innerHTML = '<span class="dot" style="background:#B93A2E"></span> Error';
      if (!silent) view.innerHTML = '<div class="card"><div class="card-body msg">' + esc(err.message || 'Could not load this page.') + '</div></div>';
      else toast(err.message || 'Refresh failed', true);
    }
  }

  // ------------------------------------------------------------- overview
  async function renderOverview(view) {
    var d = await api('GET', '/sl/admin/dashboard');
    var st = d.devices.by_status || {};
    var html = '<section class="overview-hero">' +
      '<div class="hero-copy">' +
      '<span class="hero-eyebrow">Admin Control Center</span>' +
      '<h3>Keep every learner safe and focused.</h3>' +
      '<p>Manage devices, approve study sites, tune the Chrome study policy and review monitoring activity from one place.</p>' +
      '<div class="hero-actions">' +
      '<button class="btn-hero" data-goto="devices">Activate a Device \u2192</button>' +
      '<button class="btn-hero ghost" data-goto="allowlist">Approved Study Sites</button>' +
      '<button class="btn-hero ghost" data-goto="policy">Browser Policy</button>' +
      '</div></div>' +
      '<img class="hero-student" src="assets/student.webp" alt="" />' +
      '</section>';
    html += '<div class="kpi-grid">' +
      kpi('Total devices', st.ACTIVE + (st.AWAITING_ADMIN_APPROVAL || 0) + (st.DEACTIVATED || 0) + (st.PENDING_ACTIVATION || 0), 'enrolled endpoints', 'device') +
      kpi('Active lockdown', st.ACTIVE || 0, 'ACTIVE signed devices', 'shield') +
      kpi('Awaiting approval', st.AWAITING_ADMIN_APPROVAL || 0, 'code submitted', 'clock', 'tone-gold') +
      kpi('Online now', d.devices.online || 0, 'heartbeat < 90s', 'eye', 'tone-blue') +
      kpi('Monitoring', d.devices.monitoring || 0, 'live sessions', 'chart', 'tone-violet') +
      kpi('Revenue', money(d.revenue_ngn), d.payments_count + ' successful payments', 'coin', 'tone-gold') +
      kpi('Accounts', d.users_count, 'registered users', 'users') +
      kpi('Plans', (d.plans || []).length, 'subscription plans', 'crown', 'tone-coral') +
      '</div>';
    html += '<div class="card"><div class="card-head"><h3>Recent tamper &amp; bypass events</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Time</th><th>Device</th><th>Event</th><th>Detail</th></tr></thead><tbody>';
    if (!d.recent_tamper || !d.recent_tamper.length) html += '<tr><td colspan="4" class="muted">No tamper events yet.</td></tr>';
    (d.recent_tamper || []).forEach(function (t) {
      html += '<tr><td>' + fmt(t.occurred_at) + '</td><td>' + esc(t.hostname || t.device_id.slice(0, 8)) + '</td><td>' + badge(t.kind) + '</td><td class="muted">' + esc(t.detail || '') + '</td></tr>';
    });
    html += '</tbody></table></div></div>';
    view.innerHTML = html;
  }

  function kpi(label, value, sub, icon, tone) {
    return '<div class="kpi"><span class="kpi-icon ' + (tone || '') + '">' + iconSvg(icon) + '</span>' +
      '<span>' + esc(label) + '</span><strong>' + esc(value) + '</strong><small>' + esc(sub) + '</small></div>';
  }

  // -------------------------------------------------------------- devices
  async function renderDevices(view) {
    var res = await api('GET', '/sl/admin/devices');
    var codes = await api('GET', '/sl/admin/activation-codes');
    var devices = res.devices || [];
    var html = '';

    html += '<div class="card"><div class="card-head"><h3>Generate 6-digit Activation Code</h3></div><div class="card-body">' +
      '<form id="codeForm" class="form-row">' +
      '<div class="field"><label>Label / student note</label><input name="label" placeholder="Ada laptop" maxlength="160" /></div>' +
      '<div class="field"><label>Expires (minutes)</label><input name="expires" type="number" min="5" max="10080" value="60" style="width:130px" /></div>' +
      '<label style="display:flex;align-items:center;gap:8px;font-size:12.5px;height:36px"><input type="checkbox" name="preapproved" /> Pre-approve code (activate immediately)</label>' +
      '<button type="submit" class="btn primary">Generate Code</button>' +
      '</form><p class="muted" style="font-size:12px;margin-top:9px">Normal codes move the user to AWAITING_ADMIN_APPROVAL. The device becomes ACTIVE only after you click <b>Approve / Activate</b> (dual approval) or when you use a pre-approved code.</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Device fleet</h3><span class="muted">' + devices.length + ' device(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Device</th><th>User</th><th>Windows / Chrome</th><th>Status</th><th>Subscription</th><th>Flags</th><th>Actions</th></tr></thead><tbody>';
    if (!devices.length) html += '<tr><td colspan="7" class="muted">No devices yet. Generate a code and enter it in SafeLearners.exe on the Windows PC.</td></tr>';
    devices.forEach(function (d) {
      var user = d.user ? (esc(d.user.full_name) + '<br><small class="muted">' + esc(d.user.email) + '</small>') : '<span class="muted">\u2014</span>';
      var hw = esc(d.windows_edition || 'Windows') + '<br><small class="muted">' +
        (d.chrome_installed ? 'Chrome ' + esc(d.chrome_version || 'OK') : 'Chrome missing') + '</small>';
      var flags = '<span class="badge ' + (d.online ? 'green' : 'gray') + '">' + (d.online ? 'online' : 'offline') + '</span> ';
      if (d.is_monitored) flags += '<span class="badge amber">monitored</span> ';
      flags += '<br><small class="muted">' + esc(d.hostname || d.device_uid.slice(0, 10)) + ' \u00B7 seen ' + ago(d.last_seen_at) + '</small>';
      if ((d.timer_mode || 'none') !== 'none') {
        flags += '<br><small class="muted">\u23F1 ' + esc(d.timer_mode) + ' ' + esc(d.timer_minutes) + 'm \u00B7 ' +
          (d.last_timer_phase === 'running'
            ? ((d.timer_mode === 'countdown' ? 'left ' : 'elapsed ') + dur(d.timer_mode === 'countdown' ? d.last_timer_remaining_seconds : d.last_timer_elapsed_seconds))
            : esc(d.last_timer_phase || 'idle')) + '</small>';
      }
      var sub = badge(d.subscription_status) + '<br><small class="muted">exp ' + fmt(d.subscription_expires_at || d.trial_ends_at) + '</small>';
      var acts = '<div class="actions">';
      if (d.status !== 'ACTIVE') acts += '<button class="btn success small" data-action="approve" data-id="' + d.id + '">Approve / Activate</button>';
      if (d.status === 'ACTIVE') acts += '<button class="btn danger small" data-action="deactivate" data-id="' + d.id + '">Deactivate Computer</button>';
      if (d.status === 'ACTIVE') acts += '<button class="btn secondary small" data-action="power" data-command="shutdown" data-id="' + d.id + '">Shut Down</button>';
      if (d.status === 'ACTIVE') acts += '<button class="btn secondary small" data-action="power" data-command="restart" data-id="' + d.id + '">Restart</button>';
      acts += '<button class="btn secondary small" data-action="monitor" data-id="' + d.id + '" data-active="' + (!d.is_monitored) + '">' + (d.is_monitored ? 'Stop Monitoring' : 'Start Monitoring') + '</button>';
      acts += '<button class="btn secondary small" data-action="open-url" data-id="' + d.id + '">Open URL</button>';
      acts += '<button class="btn secondary small" data-action="timer" data-id="' + d.id + '" data-mode="' + esc(d.timer_mode || 'none') + '" data-minutes="' + esc(d.timer_minutes || 0) + '">Study Timer</button>';
      acts += '<button class="btn secondary small" data-action="ticket" data-id="' + d.id + '">Offline Unlock Ticket</button>';
      acts += '<button class="btn secondary small" data-action="grant" data-id="' + d.id + '">Grant Days</button>';
      acts += '</div>';
      html += '<tr><td><strong>' + esc(d.hostname || 'Windows PC') + '</strong><br><small class="muted mono">' + esc(d.device_uid.slice(0, 16)) + '\u2026</small></td>' +
        '<td>' + user + '</td><td>' + hw + '</td><td>' + badge(d.status) + '<br><small class="muted">policy v' + d.policy_version + '</small></td>' +
        '<td>' + sub + '</td><td>' + flags + '</td><td>' + acts + '</td></tr>';
    });
    html += '</tbody></table></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Activation codes</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Hint</th><th>Label</th><th>Type</th><th>Status</th><th>Expires</th><th>Created</th><th></th></tr></thead><tbody>';
    if (!codes.codes || !codes.codes.length) html += '<tr><td colspan="7" class="muted">No activation codes generated yet.</td></tr>';
    (codes.codes || []).forEach(function (c) {
      var st = c.revoked_at ? 'REVOKED' : c.used_at ? 'USED' : (new Date(c.expires_at).getTime() < Date.now() ? 'EXPIRED' : 'ACTIVE');
      html += '<tr><td class="mono">\u2022\u2022\u2022\u2022' + esc(c.code_hint) + '</td><td>' + esc(c.label || '\u2014') + '</td>' +
        '<td>' + (c.pre_approved ? '<span class="badge green">pre-approved</span>' : '<span class="badge gray">dual approval</span>') + '</td>' +
        '<td>' + badge(st) + '</td><td>' + fmt(c.expires_at) + '</td><td>' + fmt(c.created_at) + '</td>' +
        '<td>' + (!c.used_at && !c.revoked_at ? '<button class="btn danger small" data-action="revoke-code" data-id="' + c.id + '">Revoke</button>' : '') + '</td></tr>';
    });
    html += '</tbody></table></div></div>';

    view.innerHTML = html;

    var form = $('codeForm');
    if (form) form.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(form);
      try {
        var out = await api('POST', '/sl/admin/activation-codes', {
          label: String(fd.get('label') || ''),
          expires_minutes: parseInt(fd.get('expires') || '60', 10),
          pre_approved: !!fd.get('preapproved')
        });
        openModal('Activation Code Generated', '<p class="muted">Share this 6-digit code with the user. It is shown only once.</p>' +
          '<div class="code-show">' + esc(out.code) + '</div>' +
          '<p><b>' + (out.pre_approved ? 'Pre-approved: ' : 'Dual approval: ') + '</b>' +
          (out.pre_approved ? 'The device becomes ACTIVE as soon as the user submits this code.' : 'The user submits this code, then you click Approve / Activate in the device fleet.') + '</p>' +
          '<p class="muted">Expires: ' + fmt(out.expires_at) + '</p>');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
  }

  // ------------------------------------------------------------ allowlist
  async function renderAllowlist(view) {
    var data = await api('GET', '/sl/admin/domains');
    var devicesRes = await api('GET', '/sl/admin/devices');
    var devices = devicesRes.devices || [];
    var appsRes = await api('GET', '/sl/admin/approved-apps');
    var apps = appsRes.apps || [];
    var rows = data.domains || [];
    var enabledCount = rows.filter(function (r) { return r.is_enabled; }).length;
    var html = '<div class="allow-banner">' +
      '<span class="allow-banner-icon">' + iconSvg('shield') + '</span>' +
      '<div class="allow-banner-text"><strong>' + enabledCount + ' Site' + (enabledCount === 1 ? '' : 's') + ' Allowed</strong>' +
      '<span>Managed by your administrator \u00B7 pushed to each device in about 2 seconds</span></div>' +
      '<div class="allow-banner-note"><b>Blocked sites</b> show a secure \u201CAccess Denied\u201D page. Only sites on this list open inside Chrome Study Mode.</div>' +
      '</div>';
    html += '<div class="card"><div class="card-head"><h3>Add allowed study domain</h3></div><div class="card-body">' +
      '<form id="domainForm" class="form-row">' +
      '<div class="field"><label>Domain or URL</label><input name="domain" required placeholder="khanacademy.org" style="width:260px" /></div>' +
      '<div class="field"><label>Applies to</label><select name="device_id"><option value="">All devices (global)</option>' +
      devices.map(function (d) { return '<option value="' + d.id + '">' + esc(d.hostname || d.device_uid.slice(0, 10)) + ' \u2014 ' + esc(d.status) + '</option>'; }).join('') +
      '</select></div><button type="submit" class="btn primary">Add Domain</button></form>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">The guard updates Chrome <code>URLAllowlist</code> on the next heartbeat (about 2 seconds). The local study home page is always allowed; an empty allowlist shows the \u201CWaiting for Admin Approved Sites\u201D page instead of a blocked loop.</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Allowed domains</h3><span class="muted">' + (data.domains || []).length + ' rule(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Domain</th><th>Scope</th><th>Status</th><th>Added</th><th>Actions</th></tr></thead><tbody>';
    if (!data.domains || !data.domains.length) html += '<tr><td colspan="5" class="muted">No allowed domains yet. Devices with an empty allowlist show the local Safe Learners landing page.</td></tr>';
    var devMap = {}; devices.forEach(function (d) { devMap[d.id] = d; });
    (data.domains || []).forEach(function (row) {
      var scope = row.device_id ? ('Device: ' + esc((devMap[row.device_id] && (devMap[row.device_id].hostname || devMap[row.device_id].device_uid.slice(0, 10))) || row.device_id)) : 'Global (all devices)';
      html += '<tr><td><strong>' + esc(row.domain) + '</strong></td><td>' + scope + '</td><td>' + badge(row.is_enabled ? 'ACTIVE' : 'REVOKED') + '</td><td>' + fmt(row.created_at) + '</td>' +
        '<td><div class="actions"><button class="btn secondary small" data-action="toggle-domain" data-id="' + row.id + '" data-enabled="' + (!row.is_enabled) + '">' + (row.is_enabled ? 'Disable' : 'Enable') + '</button>' +
        '<button class="btn danger small" data-action="delete-domain" data-id="' + row.id + '">Delete</button></div></td></tr>';
    });
    html += '</tbody></table></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Add approved educational desktop app</h3></div><div class="card-body">' +
      '<form id="appForm" class="form-row">' +
      '<div class="field"><label>Quick preset</label><select id="appPreset"><option value="">Choose a suite\u2026</option>' +
      '<option value="Microsoft Word|C:\\Program Files\\Microsoft Office\\root\\Office16\\WINWORD.EXE">Microsoft Word (Office 64-bit)</option>' +
      '<option value="Microsoft Excel|C:\\Program Files\\Microsoft Office\\root\\Office16\\EXCEL.EXE">Microsoft Excel (Office 64-bit)</option>' +
      '<option value="Microsoft PowerPoint|C:\\Program Files\\Microsoft Office\\root\\Office16\\POWERPNT.EXE">Microsoft PowerPoint (Office 64-bit)</option>' +
      '<option value="Microsoft Word|C:\\Program Files (x86)\\Microsoft Office\\root\\Office16\\WINWORD.EXE">Microsoft Word (Office 32-bit)</option>' +
      '<option value="Microsoft Excel|C:\\Program Files (x86)\\Microsoft Office\\root\\Office16\\EXCEL.EXE">Microsoft Excel (Office 32-bit)</option>' +
      '<option value="Microsoft PowerPoint|C:\\Program Files (x86)\\Microsoft Office\\root\\Office16\\POWERPNT.EXE">Microsoft PowerPoint (Office 32-bit)</option>' +
      '<option value="CorelDRAW|C:\\Program Files\\Corel\\CorelDRAW Graphics Suite 2024\\Programs64\\CorelDRW.exe">CorelDRAW (64-bit, 2024 path)</option>' +
      '</select></div>' +
      '<div class="field"><label>App name</label><input name="name" required placeholder="Khan Academy" style="width:190px" /></div>' +
      '<div class="field"><label>Executable path</label><input name="executable_path" required placeholder="C:\\Program Files\\Khan Academy\\Khan.exe" style="width:330px" /></div>' +
      '<div class="field"><label>Applies to</label><select name="device_id"><option value="">All devices (global)</option>' +
      devices.map(function (d) { return '<option value="' + d.id + '">' + esc(d.hostname || d.device_uid.slice(0, 10)) + ' \u2014 ' + esc(d.status) + '</option>'; }).join('') +
      '</select></div><button type="submit" class="btn primary">Add App</button></form>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">Primary enforcement: while a device is ACTIVE, the desktop stays flexible (explorer, Start menu and documents work) and only Safe Learners, the managed Chrome browser and these approved apps can run. Documents (.doc, .docx, .xls, .xlsx, .ppt, .pptx, .pdf, .txt, .rtf, .csv) open normally; video files (.mp4, .mkv, .avi, .mov, .wmv, .flv, .webm, .m4v, .3gp) are blocked with \u201CBlocked by Study Policy\u201D. Changes sync in about 2 seconds.</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Approved desktop apps</h3><span class="muted">' + apps.length + ' app(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>App</th><th>Executable</th><th>Scope</th><th>Status</th><th>Actions</th></tr></thead><tbody>';
    if (!apps.length) html += '<tr><td colspan="5" class="muted">No approved desktop apps yet. Only Safe Learners and managed Chrome run while ACTIVE.</td></tr>';
    apps.forEach(function (row) {
      var scope = row.device_id ? ('Device: ' + esc((devMap[row.device_id] && (devMap[row.device_id].hostname || devMap[row.device_id].device_uid.slice(0, 10))) || row.device_id)) : 'Global (all devices)';
      html += '<tr><td><strong>' + esc(row.name || row.executable_path) + '</strong></td><td><code>' + esc(row.executable_path) + '</code></td><td>' + scope + '</td><td>' + badge(row.is_enabled ? 'ACTIVE' : 'REVOKED') + '</td>' +
        '<td><div class="actions"><button class="btn secondary small" data-action="toggle-app" data-id="' + row.id + '" data-enabled="' + (!row.is_enabled) + '">' + (row.is_enabled ? 'Disable' : 'Enable') + '</button>' +
        '<button class="btn danger small" data-action="delete-app" data-id="' + row.id + '">Delete</button></div></td></tr>';
    });
    html += '</tbody></table></div></div>';
    view.innerHTML = html;

    var form = $('domainForm');
    if (form) form.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(form);
      try {
        await api('POST', '/sl/admin/domains', { domain: String(fd.get('domain') || ''), device_id: fd.get('device_id') || null, is_enabled: true });
        toast('Domain pushed to Chrome URLAllowlist.');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
    var appForm = $('appForm');
    var appPreset = $('appPreset');
    if (appPreset && appForm) appPreset.onchange = function () {
      if (!appPreset.value) return;
      var parts = appPreset.value.split('|');
      var nameInput = appForm.querySelector('[name=name]');
      var pathInput = appForm.querySelector('[name=executable_path]');
      if (nameInput) nameInput.value = parts[0] || '';
      if (pathInput) pathInput.value = parts[1] || '';
      appPreset.value = '';
    };
    if (appForm) appForm.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(appForm);
      try {
        await api('POST', '/sl/admin/approved-apps', { name: String(fd.get('name') || ''), executable_path: String(fd.get('executable_path') || ''), device_id: fd.get('device_id') || null, is_enabled: true });
        toast('Approved app pushed to the guard.');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
  }

  // --------------------------------------------------- blocked apps & sites
  async function renderBlocked(view) {
    var appsRes = await api('GET', '/sl/admin/blocked-apps');
    var domRes = await api('GET', '/sl/admin/blocked-domains');
    var devicesRes = await api('GET', '/sl/admin/devices');
    var devices = devicesRes.devices || [];
    var apps = appsRes.apps || [];
    var doms = domRes.domains || [];
    var devMap = {}; devices.forEach(function (d) { devMap[d.id] = d; });
    var deviceOpts = devices.map(function (d) { return '<option value="' + d.id + '">' + esc(d.hostname || d.device_uid.slice(0, 10)) + ' \u2014 ' + esc(d.status) + '</option>'; }).join('');
    var html = '<div class="allow-banner">' +
      '<span class="allow-banner-icon">' + iconSvg('shield') + '</span>' +
      '<div class="allow-banner-text"><strong>Background restrictions active</strong>' +
      '<span>Smart denylist pushed to each ACTIVE device in about 2 seconds</span></div>' +
      '<div class="allow-banner-note"><b>Built in:</b> social media apps and sites (TikTok, Instagram, Facebook, Snapchat, X, WhatsApp, Telegram, Discord, Reddit), video and streaming (YouTube, Netflix, VLC, Windows Media Player, Movies &amp; TV, Twitch, Steam, gaming launchers), bypass tools (VPNs, other browsers, Task Manager, CMD, Regedit) and video files (.mp4, .mkv, .avi, .mov, .wmv, .flv, .webm, .m4v, .3gp, .ts). Office, CorelDRAW, PDF readers, File Explorer, Notepad and documents stay open.</div>' +
      '</div>';

    html += '<div class="card"><div class="card-head"><h3>Add blocked app (name or full path)</h3></div><div class="card-body">' +
      '<form id="blockedAppForm" class="form-row">' +
      '<div class="field"><label>App name</label><input name="name" placeholder="Discord" style="width:170px" /></div>' +
      '<div class="field"><label>Executable name or full path</label><input name="executable_path" required placeholder="Discord.exe or C:\\Users\\...\\App.exe" style="width:340px" /></div>' +
      '<div class="field"><label>Applies to</label><select name="device_id"><option value="">All devices (global)</option>' + deviceOpts + '</select></div>' +
      '<button type="submit" class="btn primary">Block App</button></form>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">A name blocks every app with that file name. A full path blocks only that executable. Changes apply on the next heartbeat (about 2 seconds).</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Admin-blocked apps</h3><span class="muted">' + apps.length + ' app(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>App</th><th>Executable</th><th>Scope</th><th>Status</th><th>Actions</th></tr></thead><tbody>';
    if (!apps.length) html += '<tr><td colspan="5" class="muted">No extra blocked apps yet. The built-in denylist is always active while a device is ACTIVE.</td></tr>';
    apps.forEach(function (row) {
      var scope = row.device_id ? ('Device: ' + esc((devMap[row.device_id] && (devMap[row.device_id].hostname || devMap[row.device_id].device_uid.slice(0, 10))) || row.device_id)) : 'Global (all devices)';
      html += '<tr><td><strong>' + esc(row.name || row.executable_path) + '</strong></td><td><code>' + esc(row.executable_path) + '</code></td><td>' + scope + '</td><td>' + badge(row.is_enabled ? 'ACTIVE' : 'REVOKED') + '</td>' +
        '<td><div class="actions"><button class="btn secondary small" data-action="toggle-blocked-app" data-id="' + row.id + '" data-enabled="' + (!row.is_enabled) + '">' + (row.is_enabled ? 'Disable' : 'Enable') + '</button>' +
        '<button class="btn danger small" data-action="delete-blocked-app" data-id="' + row.id + '">Delete</button></div></td></tr>';
    });
    html += '</tbody></table></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Add blocked website</h3></div><div class="card-body">' +
      '<form id="blockedDomainForm" class="form-row">' +
      '<div class="field"><label>Domain or URL</label><input name="domain" required placeholder="example.com" style="width:260px" /></div>' +
      '<div class="field"><label>Applies to</label><select name="device_id"><option value="">All devices (global)</option>' + deviceOpts + '</select></div>' +
      '<button type="submit" class="btn primary">Block Site</button></form>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">Blocked domains go into Chrome <code>URLBlocklist</code> and the Windows hosts fallback so other browsers and apps cannot open them either. Everything else stays open for research.</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Admin-blocked websites</h3><span class="muted">' + doms.length + ' site(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Domain</th><th>Scope</th><th>Status</th><th>Added</th><th>Actions</th></tr></thead><tbody>';
    if (!doms.length) html += '<tr><td colspan="5" class="muted">No extra blocked websites yet. Built-in video, social and adult domains are always blocked while ACTIVE.</td></tr>';
    doms.forEach(function (row) {
      var scope = row.device_id ? ('Device: ' + esc((devMap[row.device_id] && (devMap[row.device_id].hostname || devMap[row.device_id].device_uid.slice(0, 10))) || row.device_id)) : 'Global (all devices)';
      html += '<tr><td><strong>' + esc(row.domain) + '</strong></td><td>' + scope + '</td><td>' + badge(row.is_enabled ? 'ACTIVE' : 'REVOKED') + '</td><td>' + fmt(row.created_at) + '</td>' +
        '<td><div class="actions"><button class="btn secondary small" data-action="toggle-blocked-domain" data-id="' + row.id + '" data-enabled="' + (!row.is_enabled) + '">' + (row.is_enabled ? 'Disable' : 'Enable') + '</button>' +
        '<button class="btn danger small" data-action="delete-blocked-domain" data-id="' + row.id + '">Delete</button></div></td></tr>';
    });
    html += '</tbody></table></div></div>';
    view.innerHTML = html;

    var baf = $('blockedAppForm');
    if (baf) baf.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(baf);
      try {
        await api('POST', '/sl/admin/blocked-apps', { name: String(fd.get('name') || ''), executable_path: String(fd.get('executable_path') || ''), device_id: fd.get('device_id') || null, is_enabled: true });
        toast('Blocked app pushed to the guard.');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
    var bdf = $('blockedDomainForm');
    if (bdf) bdf.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(bdf);
      try {
        await api('POST', '/sl/admin/blocked-domains', { domain: String(fd.get('domain') || ''), device_id: fd.get('device_id') || null, is_enabled: true });
        toast('Blocked website pushed to Chrome and hosts.');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
  }

  // -------------------------------------------------------- browser policy
  async function renderPolicy(view) {
    var res = await api('GET', '/sl/admin/browser-policy');
    var dom = await api('GET', '/sl/admin/domains');
    var enabledSites = (dom.domains || []).filter(function (r) { return r.is_enabled; }).map(function (r) { return r.domain; });
    if (!res.available) {
      view.innerHTML = '<div class="card"><div class="card-head"><h3>Browser Policy</h3></div><div class="card-body">' +
        '<p class="muted">The extension policy file could not be read on the server. Check <code>safe-learners/extension/policy/policy-data.json</code>.</p>' +
        '<div class="hero-actions"><button class="btn-hero" data-goto="allowlist">Open Approved Study Sites</button></div></div></div>';
      return;
    }

    var yt = res.youtube || {};
    var html = '<section class="policy-hero">' +
      '<div class="policy-hero-main">' +
      '<img class="policy-hero-logo" src="assets/logo.svg" alt="" />' +
      '<div><h3>' + esc(res.extension_name || 'Safe Learners Browser Guard') + '</h3>' +
      '<p>Chrome extension that enforces Safe Learners study mode on every managed browser. It blocks adult, social, ad and video categories, then filters YouTube so only study content opens. <span style="white-space:nowrap">Extension ID <code>' + esc(res.extension_id || '') + '</code></span></p></div>' +
      '</div>' +
      '<div class="policy-hero-meta">' +
      '<span class="pill">Policy v' + esc(res.policy_version || 1) + '</span>' +
      '<span class="pill">' + (res.categories || []).filter(function (c) { return c.domains_count > 0; }).length + ' Blocking Categories</span>' +
      '<span class="pill">YouTube Study Mode</span>' +
      '</div></section>';

    html += '<div class="policy-grid">';
    var catIcons = {
      adult: '<path d="M12 3l7 3v5c0 4.4-2.9 7.6-7 9-4.1-1.4-7-4.6-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/>',
      social: ICONS.users,
      ads: '<path d="M3 11v2a1 1 0 001 1h2l5 4V6L6 10H4a1 1 0 00-1 1z"/><path d="M15 9a4 4 0 010 6M18 6a8 8 0 010 12"/>',
      video: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9.5l5 2.5-5 2.5z"/>'
    };
    (res.categories || []).forEach(function (c) {
      html += '<article class="card policy-card"><div class="card-body">' +
        '<div class="policy-card-head"><span class="kpi-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' + (catIcons[c.key] || ICONS.shield) + '</svg></span>' +
        '<h3>' + esc(c.title) + '</h3><span class="badge red">BLOCKED</span></div>' +
        '<p>' + esc(c.reason) + '</p>' +
        '<div class="policy-count">' + c.domains_count + ' domain' + (c.domains_count === 1 ? '' : 's') + ' \u00B7 ' + c.regex_count + ' URL pattern' + (c.regex_count === 1 ? '' : 's') + '</div>' +
        '<div class="chips">' + (c.sample_domains || []).map(function (d) { return '<span class="policy-chip">' + esc(d) + '</span>'; }).join('') + '</div>' +
        '</div></article>';
    });
    html += '</div>';

    html += '<div class="card"><div class="card-head"><h3>YouTube Study Filter</h3><span class="badge green">STUDY MODE</span></div><div class="card-body">' +
      '<p class="muted" style="font-size:13px;margin-bottom:12px">' + esc(yt.reason || 'YouTube opens in study mode. Distracting areas are blocked and only educational content is kept.') + '</p>' +
      '<div class="policy-two-col">' +
      '<div class="policy-block warn"><h4>Always blocked on YouTube</h4><ul>' +
      (yt.blocked_path_rules || []).map(function (r) { return '<li>' + esc(r.reason || 'Blocked area') + '</li>'; }).join('') +
      '</ul><div class="chips">' + (yt.always_blocked_sample || []).map(function (t) { return '<span class="policy-chip gold">' + esc(t) + '</span>'; }).join('') + '</div>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">' + esc(yt.always_blocked_count || 0) + ' blocked search terms \u00B7 ' + esc((yt.blocked_hosts || []).length) + ' blocked hosts (Shorts, Music, Gaming, Kids)</p></div>' +
      '<div class="policy-block safe"><h4>Study-safe content allowed</h4>' +
      '<div class="chips" style="margin-bottom:9px">' + (yt.educational_terms_sample || []).map(function (t) { return '<span class="policy-chip mint">' + esc(t) + '</span>'; }).join('') + '</div>' +
      '<p class="muted" style="font-size:12px">' + esc(yt.educational_terms_count || 0) + ' educational terms \u00B7 ' + esc(yt.educational_channels_count || 0) + ' trusted study channels</p>' +
      '<div class="chips" style="margin-top:9px">' + (yt.educational_channels_sample || []).slice(0, 8).map(function (t) { return '<span class="policy-chip">' + esc(t) + '</span>'; }).join('') + '</div></div>' +
      '</div></div></div>';

    var sitesToShow = enabledSites.length ? enabledSites : (res.default_allowed_sites || []);
    html += '<div class="card"><div class="card-head"><h3>' + (enabledSites.length ? 'Approved study sites on this server' : 'Extension default study sites') + '</h3>' +
      '<button class="btn primary small" data-goto="allowlist">Manage Approved Sites \u2192</button></div><div class="card-body">' +
      (sitesToShow.length ? '<div class="chips">' + sitesToShow.map(function (d) { return '<span class="policy-chip mint">' + esc(d) + '</span>'; }).join('') + '</div>' : '<p class="muted">No approved study sites yet. Add sites in Approved Study Sites.</p>') +
      '<p class="muted" style="font-size:12px;margin-top:10px">' + (enabledSites.length ? 'These domains are pushed to Chrome URLAllowlist from this dashboard.' : 'No allowlist rows exist yet, so the extension falls back to its built-in study sites.') + ' Every other website is blocked.</p>' +
      '</div></div>';

    view.innerHTML = html;
  }

  // --------------------------------------------------------- subscriptions
  async function renderSubscriptions(view) {
    var plansRes = await api('GET', '/sl/admin/plans');
    var txRes = await api('GET', '/sl/admin/transactions');
    var plans = plansRes.plans || [];
    var txs = txRes.transactions || [];
    var html = '<div class="card"><div class="card-head"><h3>Create subscription plan (NGN)</h3></div><div class="card-body">' +
      '<form id="planForm" class="form-row">' +
      '<div class="field"><label>Plan name</label><input name="name" required placeholder="Monthly" /></div>' +
      '<div class="field"><label>Price (&#8358; NGN)</label><input name="price" type="number" min="0" step="50" required value="3500" style="width:130px" /></div>' +
      '<div class="field"><label>Duration (days)</label><input name="days" type="number" min="1" required value="30" style="width:120px" /></div>' +
      '<div class="field"><label>Trial days</label><input name="trial" type="number" min="0" value="7" style="width:100px" /></div>' +
      '<div class="field"><label>Grace days</label><input name="grace" type="number" min="0" value="3" style="width:100px" /></div>' +
      '<button type="submit" class="btn primary">Create Plan</button></form></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Subscription plans</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Name</th><th>Price</th><th>Duration</th><th>Trial</th><th>Grace</th><th>Status</th><th>Actions</th></tr></thead><tbody>';
    if (!plans.length) html += '<tr><td colspan="7" class="muted">No plans yet. Create Monthly, Termly, Yearly or a custom duration plan.</td></tr>';
    plans.forEach(function (p) {
      html += '<tr><td><strong>' + esc(p.name) + '</strong><br><small class="muted">' + esc(p.description || '') + '</small></td>' +
        '<td><strong>' + money(p.price_ngn) + '</strong></td><td>' + p.duration_days + ' days</td><td>' + p.trial_days + ' d</td><td>' + p.grace_days + ' d</td>' +
        '<td>' + badge(p.is_active ? 'ACTIVE' : 'DEACTIVATED') + '</td>' +
        '<td><div class="actions"><button class="btn secondary small" data-action="edit-plan" data-id="' + p.id + '">Edit</button>' +
        '<button class="btn ' + (p.is_active ? 'danger' : 'success') + ' small" data-action="toggle-plan" data-id="' + p.id + '" data-active="' + (!p.is_active) + '">' + (p.is_active ? 'Disable' : 'Enable') + '</button></div></td></tr>';
    });
    html += '</tbody></table></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Transactions</h3><span class="muted">' + txs.length + ' record(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Reference</th><th>User</th><th>Plan</th><th>Provider</th><th>Amount</th><th>Status</th><th>Paid</th></tr></thead><tbody>';
    if (!txs.length) html += '<tr><td colspan="7" class="muted">No payment transactions yet.</td></tr>';
    txs.forEach(function (t) {
      html += '<tr><td class="mono">' + esc(t.reference) + '</td><td>' + esc(t.user_email || '\u2014') + '</td><td>' + esc(t.plan_name || '\u2014') + '</td>' +
        '<td>' + esc(String(t.provider || '').toUpperCase()) + '</td><td><strong>' + money(t.amount_ngn) + '</strong></td><td>' + badge(t.status) + '</td><td>' + fmt(t.paid_at || t.created_at) + '</td></tr>';
    });
    html += '</tbody></table></div></div>';
    view.innerHTML = html;

    var form = $('planForm');
    if (form) form.onsubmit = async function (e) {
      e.preventDefault();
      var fd = new FormData(form);
      try {
        await api('POST', '/sl/admin/plans', {
          name: String(fd.get('name') || ''),
          description: '',
          price_ngn: parseFloat(fd.get('price') || '0'),
          duration_days: parseInt(fd.get('days') || '30', 10),
          trial_days: parseInt(fd.get('trial') || '0', 10),
          grace_days: parseInt(fd.get('grace') || '0', 10),
          is_active: true
        });
        toast('Plan created. SafeLearners.exe sees it on next refresh.');
        renderView(true);
      } catch (err) { toast(err.message, true); }
    };
  }

  // ----------------------------------------------------------- monitoring
  async function renderMonitoring(view) {
    var devRes = await api('GET', '/sl/admin/devices');
    var sessionsRes = await api('GET', '/sl/admin/monitoring/sessions');
    var tamperRes = await api('GET', '/sl/admin/tamper-logs');
    var watched = (devRes.devices || []).filter(function (d) { return d.is_monitored; });
    var html = '<div class="live-grid">';

    html += '<div class="card"><div class="card-head"><h3>Live frame viewer</h3></div><div class="card-body">' +
      '<div class="field"><label>Watched device</label><select id="watchSelect"><option value="">Select a monitored device\u2026</option>' +
      watched.map(function (d) { return '<option value="' + d.id + '"' + (d.id === liveDeviceId ? ' selected' : '') + '>' + esc(d.hostname || d.device_uid.slice(0, 10)) + ' \u2014 ' + esc(d.status) + ' \u2014 ' + esc(d.user ? d.user.full_name : 'user') + '</option>'; }).join('') +
      '</select></div>' +
      '<div class="frame-box" id="frameBox" style="margin-top:12px"><div class="frame-empty" id="frameEmpty">' +
      (watched.length ? 'Select a device to watch its live primary screen (includes the managed Chrome study view).' : 'No monitored device yet. Toggle Start Monitoring in Devices & Activation. In Safe UI Preview Mode, non-ACTIVE demo devices also record frames.') +
      '</div><img id="liveFrame" alt="Live monitored screen" hidden /></div>' +
      '<p class="muted" style="font-size:12px;margin-top:9px">Frames refresh every 2 seconds while monitoring is ON and are archived for replay in <b>Recordings &amp; Replay</b>. The student app always shows \u201CMonitored Study Session Active\u201D and the badge cannot be dismissed.</p>' +
      '</div></div>';

    html += '<div class="card"><div class="card-head"><h3>Monitored devices</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Device</th><th>User</th><th>Status</th><th>Monitoring</th><th>Action</th></tr></thead><tbody>';
    if (!devRes.devices || !devRes.devices.length) html += '<tr><td colspan="5" class="muted">No devices enrolled.</td></tr>';
    (devRes.devices || []).forEach(function (d) {
      html += '<tr><td><strong>' + esc(d.hostname || 'Windows PC') + '</strong></td><td>' + esc(d.user ? d.user.email : '\u2014') + '</td><td>' + badge(d.status) + '</td>' +
        '<td>' + (d.is_monitored ? '<span class="badge amber">ON</span>' : '<span class="badge gray">OFF</span>') + '</td>' +
        '<td><button class="btn ' + (d.is_monitored ? 'secondary' : 'success') + ' small" data-action="monitor" data-id="' + d.id + '" data-active="' + (!d.is_monitored) + '">' + (d.is_monitored ? 'Turn OFF' : 'Turn ON') + '</button>' +
        (d.is_monitored ? ' <button class="btn primary small" data-action="watch" data-id="' + d.id + '">Watch Live</button>' : '') + '</td></tr>';
    });
    html += '</tbody></table></div></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Tamper &amp; blocked-site feed</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Time</th><th>Device</th><th>Kind</th><th>Detail</th></tr></thead><tbody>';
    if (!tamperRes.logs || !tamperRes.logs.length) html += '<tr><td colspan="4" class="muted">No tamper logs recorded yet.</td></tr>';
    (tamperRes.logs || []).forEach(function (t) {
      html += '<tr><td>' + fmt(t.occurred_at) + '</td><td>' + esc(t.hostname || t.device_id.slice(0, 8)) + '</td><td>' + badge(t.kind) + '</td><td class="muted">' + esc(t.detail || '') + '</td></tr>';
    });
    html += '</tbody></table></div></div>';

    html += '<div class="card"><div class="card-head"><h3>Monitoring sessions</h3></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Device</th><th>Status</th><th>Frames</th><th>Archived</th><th>Started</th><th>Last frame</th><th></th></tr></thead><tbody>';
    if (!sessionsRes.sessions || !sessionsRes.sessions.length) html += '<tr><td colspan="7" class="muted">No monitoring sessions yet.</td></tr>';
    (sessionsRes.sessions || []).forEach(function (s) {
      html += '<tr><td><strong>' + esc(s.hostname || s.device_id.slice(0, 8)) + '</strong><br><small class="muted mono">' + esc(s.device_id.slice(0, 8)) + '</small></td>' +
        '<td>' + badge(s.is_active ? 'ACTIVE' : 'ENDED') + ' <small class="muted">' + esc(s.stream_status) + '</small></td>' +
        '<td>' + s.frames_received + '</td><td>' + (s.frames_archived || 0) + '</td><td>' + fmt(s.started_at) + '</td><td>' + fmt(s.last_frame_at) + '</td>' +
        '<td>' + ((s.frames_archived || 0) > 0 ? '<button class="btn primary small" data-action="replay" data-id="' + s.session_id + '">Replay</button>' : '<span class="muted">\u2014</span>') + '</td></tr>';
    });
    html += '</tbody></table></div></div>';

    view.innerHTML = html;

    var sel = $('watchSelect');
    if (sel) sel.onchange = function () {
      if (sel.value) startLive(sel.value); else stopLive();
    };
    if (liveDeviceId) {
      if (sel) sel.value = liveDeviceId;
      startLive(liveDeviceId);
    }
  }

  function stopLive() {
    liveDeviceId = null;
    if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
    var img = $('liveFrame'); if (img) { img.hidden = true; img.removeAttribute('src'); }
    var empty = $('frameEmpty'); if (empty) empty.hidden = false;
  }

  function startLive(deviceId) {
    if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
    liveDeviceId = deviceId;
    var img = $('liveFrame'), empty = $('frameEmpty');
    if (!img) return;
    img.hidden = false;
    if (empty) { empty.hidden = false; empty.textContent = 'Waiting for live frame from the guard (monitoring ON and device online)\u2026'; }
    var poll = async function () {
      if (liveDeviceId !== deviceId) return;
      try {
        var res = await api('GET', '/sl/admin/monitoring/' + deviceId + '/frame');
        if (res.frame) {
          img.src = 'data:image/jpeg;base64,' + res.frame;
          img.hidden = false;
          if (empty) empty.hidden = true;
        } else if (empty) {
          empty.hidden = false;
          empty.textContent = 'Waiting for live frame from the guard (status: ' + (res.status || 'OFFLINE') + ')\u2026';
        }
      } catch (e) {
        if (empty) { empty.hidden = false; empty.textContent = 'Live feed error: ' + e.message; }
      }
    };
    poll();
    liveTimer = setInterval(poll, 2000);
  }

  // ------------------------------------------- recordings archive & replay
  async function renderRecordings(view) {
    var res = await api('GET', '/sl/admin/recordings');
    var recs = res.recordings || [];
    var html = '<div class="card"><div class="card-head"><h3>Recording archive</h3><span class="muted">' + recs.length + ' session(s)</span></div><div class="card-body flush table-wrap">' +
      '<table><thead><tr><th>Device / user</th><th>Status</th><th>Frames</th><th>Duration</th><th>Size</th><th>Captured window</th><th>Actions</th></tr></thead><tbody>';
    if (!recs.length) html += '<tr><td colspan="7" class="muted">No recorded sessions yet. Turn Active Monitoring ON for a device; every 2-second frame is archived here for replay.</td></tr>';
    recs.forEach(function (r) {
      html += '<tr><td><strong>' + esc(r.hostname || (r.device_uid || '').slice(0, 10)) + '</strong><br><small class="muted">' + esc(r.user_email || r.user_name || '') + ' \u00B7 ' + esc(r.device_status) + '</small></td>' +
        '<td>' + badge(r.status) + '</td><td>' + r.frames_archived + '</td><td>' + dur(r.duration_seconds) + '</td><td>' + (r.size_kb || 0) + ' KB</td>' +
        '<td>' + fmt(r.first_frame_at) + '<br><small class="muted">\u2192 ' + fmt(r.last_frame_at) + '</small></td>' +
        '<td><div class="actions"><button class="btn primary small" data-action="open-recording" data-id="' + r.id + '">\u25B6 Replay</button>' +
        '<button class="btn danger small" data-action="delete-recording" data-id="' + r.id + '">Delete</button></div></td></tr>';
    });
    html += '</tbody></table></div></div><div id="replayArea"></div>';
    view.innerHTML = html;
    if (pendingReplayId) {
      var pid = pendingReplayId; pendingReplayId = null;
      await openReplay(pid);
    }
  }

  async function openReplay(sessionId, silent) {
    stopReplayTimer();
    try {
      var d = await api('GET', '/sl/admin/recordings/' + sessionId);
      replay.sessionId = sessionId;
      replay.detail = d;
      replay.index = 0;
      replay.playing = false;
      replay.speed = 1;
      renderReplayPlayer();
      await loadReplayFrame(0);
    } catch (e) {
      if (!silent) toast(e.message || 'Could not open recording', true);
    }
    var area = $('replayArea');
    if (area && area.scrollIntoView) area.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function renderReplayPlayer() {
    var area = $('replayArea');
    if (!area || !replay.detail) return;
    var d = replay.detail;
    var rec = d.recording;
    var total = d.total || 0;
    var body = '';
    if (total) {
      body = '<div class="replay-stage"><img id="replayFrame" alt="Recorded frame" /></div>' +
        '<div class="replay-controls">' +
          '<button class="btn primary small" id="replayPlay">\u25B6 Play</button>' +
          '<button class="btn secondary small" id="replayPrev">\u23EE Prev</button>' +
          '<button class="btn secondary small" id="replayNext">Next \u23ED</button>' +
          '<select id="replaySpeed" class="replay-select"><option value="0.5">0.5\u00D7</option><option value="1" selected>1\u00D7</option><option value="2">2\u00D7</option><option value="4">4\u00D7</option></select>' +
          '<span class="muted" id="replayMeta">Loading\u2026</span>' +
        '</div>' +
        '<input type="range" id="replayTimeline" class="replay-range" min="0" max="' + (total - 1) + '" value="0" step="1" />' +
        '<div class="replay-times"><span>' + fmt(d.frames[0].captured_at) + '</span><span>' + fmt(d.frames[total - 1].captured_at) + '</span></div>';
    } else {
      body = '<p class="muted">This session has no archived frames.</p>';
    }
    area.innerHTML = '<div class="card"><div class="card-head"><h3>\u25B6 Replay \u2014 ' + esc(rec.hostname || 'Device') + '</h3>' +
      '<span class="muted">' + esc(rec.started_at ? fmt(rec.started_at) : '') + ' \u00B7 ' + total + ' frames \u00B7 ' + dur(rec.duration_seconds) + '</span></div>' +
      '<div class="card-body">' + body +
      '<div class="actions" style="margin-top:12px"><button class="btn secondary small" id="replayClose">Close player</button></div>' +
      '</div></div>';
    if (!total) { $('replayClose').onclick = function () { stopReplay(); renderView(true); }; return; }
    $('replayPlay').onclick = toggleReplay;
    $('replayPrev').onclick = function () { pauseReplay(); loadReplayFrame(replay.index - 1); };
    $('replayNext').onclick = function () { pauseReplay(); loadReplayFrame(replay.index + 1); };
    $('replaySpeed').onchange = function () {
      replay.speed = parseFloat(this.value) || 1;
      if (replay.playing) scheduleNextReplay();
    };
    $('replayTimeline').oninput = function () {
      pauseReplay();
      loadReplayFrame(parseInt(this.value, 10));
    };
    $('replayClose').onclick = function () { stopReplay(); renderView(true); };
  }

  async function loadReplayFrame(index) {
    var d = replay.detail;
    if (!d || !d.total) return;
    index = Math.max(0, Math.min(d.total - 1, index));
    var sid = replay.sessionId;
    try {
      var res = await api('GET', '/sl/admin/recordings/' + sid + '/frames/' + index);
      if (replay.sessionId !== sid) return;
      replay.index = index;
      var img = $('replayFrame');
      if (img) img.src = 'data:image/jpeg;base64,' + res.image_base64;
      var meta = $('replayMeta');
      if (meta) meta.textContent = 'Frame ' + (index + 1) + ' / ' + d.total + ' \u00B7 ' + fmt(res.captured_at) + ' \u00B7 ' + (res.source || 'primary_screen');
      var tl = $('replayTimeline');
      if (tl) tl.value = String(index);
    } catch (e) {
      toast(e.message || 'Could not load frame', true);
      pauseReplay();
    }
  }

  function toggleReplay() {
    if (!replay.detail || !replay.detail.total) return;
    if (replay.playing) { pauseReplay(); return; }
    if (replay.index >= replay.detail.total - 1) replay.index = 0;
    replay.playing = true;
    var btn = $('replayPlay');
    if (btn) btn.textContent = '\u23F8 Pause';
    scheduleNextReplay();
  }

  function pauseReplay() {
    replay.playing = false;
    clearTimeout(replay.timer);
    replay.timer = null;
    var btn = $('replayPlay');
    if (btn) btn.textContent = '\u25B6 Play';
  }

  function stopReplayTimer() {
    replay.playing = false;
    clearTimeout(replay.timer);
    replay.timer = null;
  }

  function stopReplay() {
    stopReplayTimer();
    replay.sessionId = null;
    replay.detail = null;
    replay.index = 0;
  }

  function scheduleNextReplay() {
    clearTimeout(replay.timer);
    if (!replay.playing || !replay.detail) return;
    var frames = replay.detail.frames || [];
    if (replay.index >= frames.length - 1) { pauseReplay(); return; }
    var cur = frames[replay.index];
    var nxt = frames[replay.index + 1];
    var gap = Math.max(300, (nxt.offset_ms - cur.offset_ms) || 2000) / (replay.speed || 1);
    replay.timer = setTimeout(async function () {
      if (!replay.playing || !replay.detail) return;
      await loadReplayFrame(replay.index + 1);
      if (replay.playing) scheduleNextReplay();
    }, Math.min(gap, 6000));
  }

  // --------------------------------------------------- global click actions
  $('view').addEventListener('click', async function (e) {
    var go = e.target.closest('[data-goto]');
    if (go) { switchView(go.getAttribute('data-goto')); return; }
    var btn = e.target.closest('[data-action]');
    if (!btn) return;
    var action = btn.getAttribute('data-action');
    var id = btn.getAttribute('data-id');
    try {
      if (action === 'approve') {
        if (!confirm('Approve and ACTIVATE this device? Lockdown (Chrome policies + OS guard) starts immediately on the PC.')) return;
        await api('POST', '/sl/admin/devices/' + id + '/approve', { note: 'Approved from MVP dashboard' });
        toast('Device approved. Signed ACTIVE snapshot will lock the PC on next heartbeat.');
      } else if (action === 'deactivate') {
        if (!confirm('Deactivate this computer? Chrome policies are removed and the student is unlocked.')) return;
        await api('POST', '/sl/admin/devices/' + id + '/deactivate', { note: 'Deactivated from MVP dashboard' });
        toast('Device deactivated. Rollback pushed to guard.');
      } else if (action === 'power') {
        var cmd = btn.getAttribute('data-command') === 'restart' ? 'restart' : 'shutdown';
        if (!confirm((cmd === 'restart' ? 'Restart' : 'Shut down') + ' this computer safely now? Save work on the PC first.')) return;
        await api('POST', '/sl/admin/devices/' + id + '/command', { command: cmd });
        toast('Clean ' + cmd + ' command queued. The guard runs it on the next heartbeat.');
      } else if (action === 'monitor') {
        var active = btn.getAttribute('data-active') === 'true';
        await api('POST', '/sl/admin/devices/' + id + '/monitor', { active: active });
        toast(active ? 'Active Monitoring ON. Frames stream live and are archived for replay.' : 'Active Monitoring OFF. Session ended and archived.');
      } else if (action === 'open-url') {
        var url = prompt('URL to force-open in Chrome (https://\u2026):', 'https://');
        if (!url) return;
        await api('POST', '/sl/admin/devices/' + id + '/open-url', { url: url });
        toast('Open-URL command queued for the device.');
      } else if (action === 'timer') {
        var curMode = btn.getAttribute('data-mode') || 'none';
        var curMinutes = btn.getAttribute('data-minutes') || '0';
        openModal('Study Timer', '<form id="timerForm" class="form-row">' +
          '<div class="field"><label>Timer mode</label><select name="mode">' +
          '<option value="none"' + (curMode === 'none' ? ' selected' : '') + '>Off</option>' +
          '<option value="countdown"' + (curMode === 'countdown' ? ' selected' : '') + '>Countdown (ends session at 0)</option>' +
          '<option value="elapsed"' + (curMode === 'elapsed' ? ' selected' : '') + '>Elapsed study time</option>' +
          '</select></div>' +
          '<div class="field"><label>Minutes (1-1440)</label><input name="minutes" type="number" min="1" max="1440" value="' + (parseInt(curMinutes, 10) > 0 ? esc(curMinutes) : '30') + '" style="width:130px" /></div>' +
          '<button type="submit" class="btn primary">Save Timer</button></form>' +
          '<p class="muted" style="font-size:12px;margin-top:10px">The guard service owns the timer. It keeps running across reboots and Windows clock changes. A countdown ends the session and removes all restrictions at 0.</p>');
        var tf = $('timerForm');
        if (tf) tf.onsubmit = async function (ev) {
          ev.preventDefault();
          var fd = new FormData(tf);
          try {
            await api('POST', '/sl/admin/devices/' + id + '/timer', { mode: String(fd.get('mode') || 'none'), minutes: parseInt(fd.get('minutes') || '0', 10) || 0 });
            closeModal(); toast('Study timer pushed to the guard.'); renderView(true);
          } catch (err) { toast(err.message, true); }
        };
        return;
      } else if (action === 'ticket') {
        var minsStr = prompt('Offline Unlock Ticket expiry in minutes (1-1440):', '30');
        if (!minsStr) return;
        var mins = parseInt(minsStr, 10);
        if (!(mins >= 1 && mins <= 1440)) { toast('Enter 1 to 1440 minutes.', true); return; }
        var out = await api('POST', '/sl/admin/devices/' + id + '/offline-unlock-ticket', { expires_minutes: mins });
        openModal('Offline Unlock Ticket', '<p class="muted">Give this signed ticket to the admin at the PC. On the locked computer press <b>Ctrl + Shift + Alt + U</b>, paste the ticket (or enter the Master Recovery PIN) and click <b>Unlock Computer</b>.</p>' +
          '<textarea class="ticket-box" id="ticketText" readonly>' + esc(out.token) + '</textarea>' +
          '<p class="muted">Expires: ' + fmt(out.expires_at) + ' \u00B7 Ed25519 signed \u00B7 bound to this device \u00B7 single use</p>' +
          '<div class="actions" style="margin-top:12px"><button class="btn primary" id="copyTicket">Copy Ticket</button></div>');
        var copyBtn = $('copyTicket');
        if (copyBtn) copyBtn.onclick = async function () {
          try { await navigator.clipboard.writeText(out.token); toast('Ticket copied to clipboard.'); }
          catch (e2) { $('ticketText').select(); document.execCommand('copy'); toast('Ticket copied.'); }
        };
        return;
      } else if (action === 'grant') {
        var daysStr = prompt('Grant how many extra subscription days?', '30');
        if (!daysStr) return;
        var days = parseInt(daysStr, 10);
        if (!(days >= 1 && days <= 3650)) { toast('Enter 1 to 3650 days.', true); return; }
        await api('POST', '/sl/admin/subscriptions/' + id + '/grant', { days: days, note: 'Manual grant from admin dashboard' });
        toast('Granted ' + days + ' subscription days.');
      } else if (action === 'revoke-code') {
        if (!confirm('Revoke this activation code?')) return;
        await api('DELETE', '/sl/admin/activation-codes/' + id);
        toast('Activation code revoked.');
      } else if (action === 'toggle-domain') {
        await api('PATCH', '/sl/admin/domains/' + id, { is_enabled: btn.getAttribute('data-enabled') === 'true' });
        toast('Allowlist updated.');
      } else if (action === 'delete-domain') {
        if (!confirm('Remove this domain from the Chrome allowlist?')) return;
        await api('DELETE', '/sl/admin/domains/' + id);
        toast('Domain removed from URLAllowlist.');
      } else if (action === 'toggle-app') {
        await api('PATCH', '/sl/admin/approved-apps/' + id, { is_enabled: btn.getAttribute('data-enabled') === 'true' });
        toast('Approved apps updated.');
      } else if (action === 'delete-app') {
        if (!confirm('Remove this app from the approved list?')) return;
        await api('DELETE', '/sl/admin/approved-apps/' + id);
        toast('Approved app removed.');
      } else if (action === 'toggle-blocked-app') {
        await api('PATCH', '/sl/admin/blocked-apps/' + id, { is_enabled: btn.getAttribute('data-enabled') === 'true' });
        toast('Blocked apps updated.');
      } else if (action === 'delete-blocked-app') {
        if (!confirm('Remove this app from the blocked list?')) return;
        await api('DELETE', '/sl/admin/blocked-apps/' + id);
        toast('Blocked app removed.');
      } else if (action === 'toggle-blocked-domain') {
        await api('PATCH', '/sl/admin/blocked-domains/' + id, { is_enabled: btn.getAttribute('data-enabled') === 'true' });
        toast('Blocked websites updated.');
      } else if (action === 'delete-blocked-domain') {
        if (!confirm('Remove this website from the blocked list?')) return;
        await api('DELETE', '/sl/admin/blocked-domains/' + id);
        toast('Blocked website removed.');
      } else if (action === 'toggle-plan') {
        await api('PUT', '/sl/admin/plans/' + id, { is_active: btn.getAttribute('data-active') === 'true' });
        toast('Plan updated.');
      } else if (action === 'edit-plan') {
        var plansRes = await api('GET', '/sl/admin/plans');
        var p = (plansRes.plans || []).filter(function (x) { return x.id === id; })[0];
        if (!p) return;
        openModal('Edit Plan', '<form id="editPlanForm" class="form-row">' +
          '<div class="field"><label>Name</label><input name="name" value="' + esc(p.name) + '" /></div>' +
          '<div class="field"><label>Price (NGN)</label><input name="price" type="number" min="0" step="50" value="' + p.price_ngn + '" style="width:130px" /></div>' +
          '<div class="field"><label>Duration (days)</label><input name="days" type="number" min="1" value="' + p.duration_days + '" style="width:120px" /></div>' +
          '<div class="field"><label>Trial days</label><input name="trial" type="number" min="0" value="' + p.trial_days + '" style="width:100px" /></div>' +
          '<div class="field"><label>Grace days</label><input name="grace" type="number" min="0" value="' + p.grace_days + '" style="width:100px" /></div>' +
          '<button type="submit" class="btn primary">Save Changes</button></form>');
        var ef = $('editPlanForm');
        if (ef) ef.onsubmit = async function (ev) {
          ev.preventDefault();
          var fd = new FormData(ef);
          try {
            await api('PUT', '/sl/admin/plans/' + id, {
              name: String(fd.get('name') || ''),
              price_ngn: parseFloat(fd.get('price') || '0'),
              duration_days: parseInt(fd.get('days') || '30', 10),
              trial_days: parseInt(fd.get('trial') || '0', 10),
              grace_days: parseInt(fd.get('grace') || '0', 10)
            });
            closeModal(); toast('Plan saved.'); renderView(true);
          } catch (err) { toast(err.message, true); }
        };
        return;
      } else if (action === 'watch') {
        startLive(id);
        var sel = $('watchSelect'); if (sel) sel.value = id;
        return;
      } else if (action === 'replay') {
        pendingReplayId = id;
        switchView('recordings');
        return;
      } else if (action === 'open-recording') {
        await openReplay(id);
        return;
      } else if (action === 'delete-recording') {
        if (!confirm('Delete this recording and all archived frames?')) return;
        await api('DELETE', '/sl/admin/recordings/' + id);
        if (replay.sessionId === id) stopReplay();
        toast('Recording deleted.');
        renderView(true);
        return;
      }
      renderView(true);
    } catch (err) {
      toast(err.message || 'Action failed', true);
    }
  });

  // Start
  if (token && me && String(me.role).toLowerCase() === 'admin') showApp();
  else logout();
})();
