/* Tamarind Bay Bank – single-page web app served by the API gateway.
 * Every call goes through the gateway with the user's JWT; nothing is shown before sign-in,
 * screens are role-based (CUSTOMER / ADMIN), and data refreshes live (polling). */
'use strict';

// ------------------------------------------------------------------ state & helpers
const S = {
  token: sessionStorage.getItem('tb.token') || '',
  me: null, profile: undefined, accounts: [],
  seenNotifications: null, unread: 0, liveTimer: null, viewTimers: [],
  chat: JSON.parse(sessionStorage.getItem('tb.chat') || '[]'),
};
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const inr = v => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(Number(v || 0));
const when = iso => iso ? new Date(iso).toLocaleString('en-IN', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '';
const day = iso => iso ? new Date(iso).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : '';
const ago = iso => { const s = (Date.now() - new Date(iso)) / 1000; return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago` : day(iso); };
const masked = n => n ? `•••• ${String(n).slice(-4)}` : '—';
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : 'r-' + Date.now() + '-' + Math.random().toString(16).slice(2));
const isoDate = d => d.toISOString().slice(0, 10);
const bytes = n => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : (n / 1024).toFixed(1) + ' KB';
const firstName = () => (S.profile?.full_name || S.me?.full_name || '').split(' ')[0];

class ApiError extends Error { constructor(status, code, message) { super(message); this.status = status; this.code = code; } }

async function api(method, path, body, opts = {}) {
  const headers = {};
  if (S.token) headers.Authorization = 'Bearer ' + S.token;
  if (body !== undefined && !opts.form) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(path, { method, headers, body: opts.form ? body : body !== undefined ? JSON.stringify(body) : undefined });
  } catch {
    throw new ApiError(0, 'NETWORK', 'Cannot reach the bank right now. Check your connection.');
  }
  if (res.status === 401 && S.token && !opts.allow401) {
    logout('Your session has expired. Please sign in again.');
    throw new ApiError(401, 'SESSION_EXPIRED', 'Session expired');
  }
  if (opts.raw) {
    if (!res.ok) throw new ApiError(res.status, 'HTTP_' + res.status, 'Request failed');
    return res;
  }
  const text = await res.text();
  let data = null; try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const e = data && data.error ? data.error : {};
    const detail = Array.isArray(e.details) && e.details.length ? ` (${e.details.map(d => d.field.replace('body.', '') + ': ' + d.message).join('; ')})` : '';
    throw new ApiError(res.status, e.code || 'HTTP_' + res.status, (e.message || 'Request failed') + detail);
  }
  return data;
}

function toast(title, message = '', kind = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.innerHTML = `<b>${esc(title)}</b>${message ? esc(message) : ''}`;
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), kind === 'bad' ? 7000 : 4500);
}
const fail = e => { if (e.code !== 'SESSION_EXPIRED') toast('Something went wrong', e.message, 'bad'); };

function busy(btn, on, label) {
  if (!btn) return;
  if (on) { btn.dataset.label = btn.innerHTML; btn.disabled = true; btn.innerHTML = `<span class="spinner"></span>${label ? ' ' + esc(label) : ''}`; }
  else { btn.disabled = false; btn.innerHTML = btn.dataset.label || btn.innerHTML; }
}

function modal(html) {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal">${html}</div>`;
  bg.addEventListener('click', e => { if (e.target === bg || e.target.closest('[data-close]')) bg.remove(); });
  document.body.appendChild(bg);
  return bg;
}

const ICON = {
  home: 'M3 11l9-8 9 8M5 10v10h14V10', card: 'M3 6h18v12H3zM3 10h18', send: 'M22 2L11 13M22 2l-7 20-4-9-9-4z',
  list: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01', bell: 'M18 8a6 6 0 10-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 01-3.4 0',
  chat: 'M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z', user: 'M20 21v-2a4 4 0 00-4-4H8a4 4 0 00-4 4v2M12 11a4 4 0 100-8 4 4 0 000 8z',
  pulse: 'M22 12h-4l-3 9L9 3l-3 9H2', file: 'M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8zM14 2v6h6',
  db: 'M12 8c4.4 0 8-1.3 8-3s-3.6-3-8-3-8 1.3-8 3 3.6 3 8 3zM4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
  users: 'M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2M9 11a4 4 0 100-8 4 4 0 000 8zM23 21v-2a4 4 0 00-3-3.9M16 3.1a4 4 0 010 7.8',
  shield: 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z', chart: 'M18 20V10M12 20V4M6 20v-6', logout: 'M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9',
};
const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[name]}"/></svg>`;

const NAV = {
  CUSTOMER: [
    { id: 'dashboard', label: 'Dashboard', icon: 'home' },
    { id: 'accounts', label: 'Accounts', icon: 'card' },
    { id: 'payments', label: 'Move money', icon: 'send' },
    { id: 'statements', label: 'Statements', icon: 'list' },
    { id: 'notifications', label: 'Notifications', icon: 'bell', badge: true },
    { id: 'assistant', label: 'AI Assistant', icon: 'chat' },
    { id: 'profile', label: 'Profile', icon: 'user' },
  ],
  ADMIN: [
    { id: 'overview', label: 'System overview', icon: 'pulse' },
    { id: 'documents', label: 'Policy documents', icon: 'file' },
    { id: 'knowledge', label: 'Knowledge base', icon: 'db' },
    { id: 'customers', label: 'Customers & KYC', icon: 'users' },
    { id: 'audit', label: 'AI audit log', icon: 'shield' },
    { id: 'usage', label: 'Usage & cost', icon: 'chart' },
    { id: 'events', label: 'Notifications', icon: 'bell' },
    { id: 'assistant', label: 'AI Assistant', icon: 'chat' },
  ],
};

// ------------------------------------------------------------------ authentication
function renderAuth(message) {
  stopTimers();
  $('#app').innerHTML = `
  <div class="auth">
    <section class="auth-hero">
      <div class="brand"><div class="brand-mark">T</div>Tamarind Bay Bank</div>
      <div>
        <h1>Banking that explains itself.</h1>
        <p>Manage accounts, move money instantly and ask our AI assistant about fees, policies or your own transactions — with sources for every answer.</p>
        <ul>
          <li><span>₹</span>Instant transfers with duplicate-payment protection</li>
          <li><span>✓</span>Answers grounded in the bank's official documents</li>
          <li><span>🔒</span>Your card and ID numbers are masked before AI ever sees them</li>
        </ul>
      </div>
      <div class="small" style="opacity:.6">Demonstration system · fictional bank</div>
    </section>
    <section class="auth-panel">
      <div class="auth-card">
        <h2 id="auth-title">Welcome back</h2>
        <div class="muted" id="auth-sub">Sign in to continue to your accounts.</div>
        <div class="tabs"><button class="active" data-tab="login">Sign in</button><button data-tab="register">Create account</button></div>
        ${message ? `<div class="callout warn" style="margin-bottom:14px">${esc(message)}</div>` : ''}
        <form id="auth-form" autocomplete="on">
          <div class="field hidden" id="f-name"><label>Full name</label><input name="full_name" autocomplete="name" placeholder="Asha Verma"></div>
          <div class="field"><label>Email</label><input name="email" type="email" required autocomplete="username" placeholder="you@example.com"></div>
          <div class="field"><label>Password</label><input name="password" type="password" required minlength="8" autocomplete="current-password" placeholder="At least 8 characters"></div>
          <button class="btn block" id="auth-btn" type="submit">Sign in</button>
        </form>
      </div>
    </section>
  </div>`;
  let mode = 'login';
  $$('.tabs button').forEach(b => b.onclick = () => {
    mode = b.dataset.tab;
    $$('.tabs button').forEach(x => x.classList.toggle('active', x === b));
    $('#f-name').classList.toggle('hidden', mode === 'login');
    $('#auth-title').textContent = mode === 'login' ? 'Welcome back' : 'Open your digital profile';
    $('#auth-sub').textContent = mode === 'login' ? 'Sign in to continue to your accounts.' : 'It takes less than a minute.';
    $('#auth-btn').textContent = mode === 'login' ? 'Sign in' : 'Create account';
  });
  $('#auth-form').onsubmit = async ev => {
    ev.preventDefault();
    const f = Object.fromEntries(new FormData(ev.target));
    const btn = $('#auth-btn');
    busy(btn, true);
    try {
      if (mode === 'register') {
        if (!f.full_name || f.full_name.trim().length < 2) throw new ApiError(400, 'NAME', 'Please enter your full name.');
        await api('POST', '/auth/register', { email: f.email, password: f.password, full_name: f.full_name });
      }
      const r = await api('POST', '/auth/login', { email: f.email, password: f.password }, { allow401: true });
      S.token = r.access_token;
      sessionStorage.setItem('tb.token', S.token);
      await boot();
      toast(mode === 'register' ? 'Account created' : 'Signed in', mode === 'register' ? 'Complete your profile to open an account.' : '', 'ok');
    } catch (e) { busy(btn, false); toast(mode === 'login' ? 'Sign-in failed' : 'Registration failed', e.message, 'bad'); }
  };
}

function logout(message) {
  stopTimers();
  clearInterval(S.liveTimer);
  Object.assign(S, { token: '', me: null, profile: undefined, accounts: [], seenNotifications: null, unread: 0, chat: [] });
  sessionStorage.clear();
  history.replaceState(null, '', '/');
  renderAuth(message);
}

// ------------------------------------------------------------------ shell & routing
function renderShell() {
  const nav = NAV[S.me.role] || NAV.CUSTOMER;
  $('#app').innerHTML = `
  <div class="shell">
    <aside class="sidebar">
      <div class="brand"><div class="brand-mark">T</div>Tamarind Bay Bank</div>
      ${S.me.role === 'ADMIN' ? '<div class="nav-section">Administration</div>' : ''}
      <nav class="nav">${nav.map(n => `<a href="#/${n.id}" data-route="${n.id}">${icon(n.icon)}<span>${n.label}</span>${n.badge ? '<span class="badge hidden" id="nav-badge"></span>' : ''}</a>`).join('')}</nav>
      <div class="sidebar-foot">
        <div class="who">${esc(S.me.full_name || S.me.email)}</div>
        <div class="role">${esc(S.me.email)} · ${esc(S.me.role)}</div>
        <a href="#" id="logout" class="nav" style="margin-top:10px;display:flex;gap:8px;align-items:center;color:#cfd8e8;text-decoration:none">${icon('logout')}<span style="width:auto">Sign out</span></a>
      </div>
    </aside>
    <main class="main">
      <div class="topbar"><div><h1 id="title"></h1><div class="sub" id="subtitle"></div></div><div id="top-actions"></div></div>
      <div id="view"></div>
    </main>
  </div>`;
  $('#logout').onclick = e => { e.preventDefault(); logout(); };
}

function setTitle(title, subtitle = '', actions = '') {
  $('#title').textContent = title;
  $('#subtitle').innerHTML = subtitle;
  $('#top-actions').innerHTML = actions;
}
function stopTimers() { S.viewTimers.forEach(clearInterval); S.viewTimers = []; }
function every(ms, fn) { S.viewTimers.push(setInterval(fn, ms)); }
function routeInfo() {
  const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
  return { id: path, params: new URLSearchParams(query || '') };
}

async function route() {
  if (!S.me) return;
  const nav = NAV[S.me.role] || NAV.CUSTOMER;
  let { id, params } = routeInfo();
  if (!nav.some(n => n.id === id)) { id = nav[0].id; history.replaceState(null, '', '#/' + id); }
  $$('.nav a[data-route]').forEach(a => a.classList.toggle('active', a.dataset.route === id));
  stopTimers();
  closeModals();
  $('#view').innerHTML = '<div class="card empty">Loading…</div>';
  try { await VIEWS[id](params); } catch (e) { fail(e); $('#view').innerHTML = `<div class="card callout bad">${esc(e.message)}</div>`; }
}

async function boot() {
  if (!S.token) return renderAuth();
  try { S.me = await api('GET', '/auth/me'); } catch { return; }
  renderShell();
  startLive();
  await route();
}
window.addEventListener('hashchange', route);
function closeModals() { $$('.modal-bg').forEach(m => m.remove()); }
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModals(); });

// ------------------------------------------------------------------ live updates
function startLive() {
  clearInterval(S.liveTimer);
  if (S.me.role !== 'CUSTOMER') return;
  const key = 'tb.read.' + S.me.user_id;
  const poll = async () => {
    let items;
    try { items = (await api('GET', '/notifications?limit=30')).items; } catch { return; }
    const lastRead = localStorage.getItem(key) || '';
    if (S.seenNotifications === null) {
      S.seenNotifications = new Set(items.map(n => n.notification_id));
    } else {
      const fresh = items.filter(n => !S.seenNotifications.has(n.notification_id));
      fresh.forEach(n => { S.seenNotifications.add(n.notification_id); if (n.event_type !== 'user.login') toast(n.title, n.message, 'ok'); });
      if (fresh.length && ['dashboard', 'notifications'].includes(routeInfo().id || 'dashboard')) route();
    }
    S.unread = items.filter(n => n.created_at > lastRead && n.event_type !== 'user.login').length;
    const b = $('#nav-badge');
    if (b) { b.textContent = S.unread; b.classList.toggle('hidden', !S.unread); }
  };
  poll();
  S.liveTimer = setInterval(poll, 5000);
}

// ------------------------------------------------------------------ shared data
async function loadProfile() {
  try { S.profile = await api('GET', '/customers/me'); } catch (e) { if (e.status === 404) S.profile = null; else throw e; }
  return S.profile;
}
async function loadAccounts() { S.accounts = (await api('GET', '/accounts')).items; return S.accounts; }
const accountOptions = selected => S.accounts.map(a => `<option value="${esc(a.account_id)}" ${a.account_id === selected ? 'selected' : ''}>${esc(a.account_type)} ${masked(a.account_number)} · ${inr(a.balance)}</option>`).join('');
const txnLabel = t => ({ DEPOSIT: 'Cash deposit', WITHDRAWAL: 'Cash withdrawal', TRANSFER_DEBIT: 'Transfer sent', TRANSFER_CREDIT: 'Transfer received' }[t] || t);

function txnRows(items) {
  if (!items.length) return '<div class="empty">No transactions yet.</div>';
  return `<div class="list">${items.map(t => `
    <div class="list-item">
      <div class="dot ${t.direction === 'CREDIT' ? 'credit' : 'debit'}">${t.direction === 'CREDIT' ? '↓' : '↑'}</div>
      <div style="flex:1;min-width:0"><div><b>${esc(t.description || txnLabel(t.type))}</b></div>
        <div class="small muted">${esc(txnLabel(t.type))}${t.counterparty_account_number ? ' · ' + masked(t.counterparty_account_number) : ''} · ${when(t.date)}</div></div>
      <div class="num"><div class="${t.direction === 'CREDIT' ? 'credit' : 'debit'}"><b>${t.direction === 'CREDIT' ? '+' : '−'}${inr(t.amount)}</b></div><div class="small muted">Bal ${inr(t.running_balance)}</div></div>
    </div>`).join('')}</div>`;
}

// ------------------------------------------------------------------ CUSTOMER views
const VIEWS = {};

VIEWS.dashboard = async () => {
  if (await loadProfile() === null) return renderOnboarding();
  await loadAccounts();
  const hour = new Date().getHours();
  setTitle(`Good ${hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : 'evening'}, ${firstName()}`,
    '<span class="live">Live · balances and alerts update automatically</span>',
    '<a class="btn accent" href="#/payments?tab=transfer">Send money</a>');
  if (!S.accounts.length) {
    $('#view').innerHTML = `<div class="card"><h3>Open your first account</h3><p class="muted">Your profile is ready (KYC: ${esc(S.profile.kyc_status)}). Choose an account type to get started.</p>${openAccountForm()}</div>`;
    return bindOpenAccount();
  }
  const total = S.accounts.reduce((s, a) => s + Number(a.balance), 0);
  const first = S.accounts[0];
  const [stmt, notes] = await Promise.all([
    api('GET', `/accounts/${first.account_id}/statement?limit=6`),
    api('GET', '/notifications?limit=6'),
  ]);
  $('#view').innerHTML = `
    <div class="grid g3" style="margin-bottom:16px">
      <div class="card stat"><div class="label">Total balance</div><div class="value">${inr(total)}</div><div class="hint">across ${S.accounts.length} account${S.accounts.length > 1 ? 's' : ''}</div></div>
      ${S.accounts.slice(0, 2).map(a => `<div class="card acct-card" data-acc="${esc(a.account_id)}"><div class="type">${esc(a.account_type)} ACCOUNT</div><div class="num">${esc(a.account_number)}</div><div class="bal"><small>Available balance</small>${inr(a.balance)}</div></div>`).join('')}
    </div>
    <div class="grid g3">
      <div class="card span2"><h3>Recent activity <a class="small" href="#/statements?acc=${esc(first.account_id)}">Full statement →</a></h3>
        <div class="small muted" style="margin:-6px 0 6px">${esc(first.account_type)} ${masked(first.account_number)}</div>${txnRows(stmt.items)}</div>
      <div class="grid" style="align-content:start">
        <div class="card"><h3>Quick actions</h3><div class="actions">
          <a class="btn secondary sm" href="#/payments?tab=deposit">Deposit</a><a class="btn secondary sm" href="#/payments?tab=withdraw">Withdraw</a>
          <a class="btn secondary sm" href="#/payments?tab=transfer">Transfer</a><a class="btn secondary sm" href="#/assistant">Ask assistant</a></div></div>
        <div class="card"><h3>Alerts <a class="small" href="#/notifications">All →</a></h3>
          ${notes.items.length ? `<div class="list">${notes.items.slice(0, 5).map(n => `<div class="list-item"><div style="flex:1"><b>${esc(n.title)}</b><div class="small muted">${esc(n.message)}</div></div><div class="small muted" style="white-space:nowrap">${ago(n.created_at)}</div></div>`).join('')}</div>` : '<div class="empty">No alerts yet.</div>'}
        </div>
      </div>
    </div>`;
  $$('[data-acc]').forEach(el => el.onclick = () => { location.hash = '#/statements?acc=' + el.dataset.acc; });
};

function renderOnboarding() {
  setTitle(`Welcome, ${firstName() || 'there'}`, 'Complete your customer profile to open an account.');
  $('#view').innerHTML = `
    <div class="grid g2"><div class="card">
      <h3>Your details</h3>
      <form id="profile-form">
        <div class="field"><label>Full name</label><input name="full_name" required minlength="2" value="${esc(S.me.full_name || '')}"></div>
        <div class="field"><label>Email</label><input name="email" type="email" required value="${esc(S.me.email)}"></div>
        <div class="row"><div class="field"><label>Mobile number</label><input name="phone" required placeholder="+91 98765 43210"></div>
          <div class="field"><label>Date of birth</label><input name="date_of_birth" type="date"></div></div>
        <div class="field"><label>Address</label><input name="address" placeholder="City, State"></div>
        <button class="btn" type="submit">Save and continue</button>
      </form></div>
      <div class="card"><h3>Why we need this</h3><p class="muted">Banks must know their customers (KYC). Your profile starts with KYC status <span class="pill warn">PENDING</span>; a bank officer verifies it. You can open an account straight away.</p></div></div>`;
  $('#profile-form').onsubmit = async ev => {
    ev.preventDefault();
    const f = Object.fromEntries(new FormData(ev.target));
    if (!f.date_of_birth) delete f.date_of_birth;
    const btn = $('button[type=submit]', ev.target); busy(btn, true);
    try { await api('POST', '/customers', f); toast('Profile saved', 'Now open your first account.', 'ok'); route(); }
    catch (e) { busy(btn, false); fail(e); }
  };
}

const openAccountForm = () => `
  <form id="open-form" class="row" style="align-items:flex-end;max-width:520px">
    <div class="field"><label>Account type</label><select name="account_type"><option value="SAVINGS">Savings account</option><option value="CURRENT">Current account</option></select></div>
    <div class="field" style="flex:0 0 auto"><button class="btn" type="submit">Open account</button></div>
  </form>`;
function bindOpenAccount() {
  $('#open-form').onsubmit = async ev => {
    ev.preventDefault();
    const btn = $('button', ev.target); busy(btn, true);
    try {
      const a = await api('POST', '/accounts', Object.fromEntries(new FormData(ev.target)));
      toast('Account opened', `${a.account_type} account ${a.account_number}`, 'ok'); route();
    } catch (e) { busy(btn, false); fail(e); }
  };
}

VIEWS.accounts = async () => {
  if (await loadProfile() === null) return renderOnboarding();
  await loadAccounts();
  setTitle('Accounts', 'Your savings and current accounts.');
  $('#view').innerHTML = `
    <div class="card" style="margin-bottom:16px"><h3>Open a new account</h3>${openAccountForm()}</div>
    <div class="card"><h3>Your accounts</h3>${S.accounts.length ? `<div class="table-wrap"><table>
      <thead><tr><th>Account</th><th>Account number</th><th>Status</th><th>Opened</th><th class="right">Balance</th><th></th></tr></thead>
      <tbody>${S.accounts.map(a => `<tr><td><b>${esc(a.account_type)}</b></td><td class="mono">${esc(a.account_number)}</td><td><span class="pill ok">${esc(a.status)}</span></td>
        <td>${day(a.created_at)}</td><td class="num"><b>${inr(a.balance)}</b></td>
        <td class="right"><a class="btn secondary sm" href="#/statements?acc=${esc(a.account_id)}">Statement</a> <button class="btn secondary sm" data-copy="${esc(a.account_number)}">Copy no.</button></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No accounts yet.</div>'}
    </div>`;
  bindOpenAccount();
  $$('[data-copy]').forEach(b => b.onclick = async () => { try { await navigator.clipboard.writeText(b.dataset.copy); toast('Copied', b.dataset.copy); } catch { toast('Account number', b.dataset.copy); } });
};

VIEWS.payments = async params => {
  if (await loadProfile() === null) return renderOnboarding();
  await loadAccounts();
  setTitle('Move money', 'Deposit, withdraw or transfer — every transfer is protected against duplicates.');
  if (!S.accounts.length) { $('#view').innerHTML = '<div class="card empty">Open an account first. <a href="#/accounts">Go to accounts</a></div>'; return; }
  const tab = ['deposit', 'withdraw', 'transfer'].includes(params.get('tab')) ? params.get('tab') : 'transfer';
  $('#view').innerHTML = `
    <div class="segmented">${['transfer', 'deposit', 'withdraw'].map(t => `<button data-tab="${t}" class="${t === tab ? 'active' : ''}">${t[0].toUpperCase() + t.slice(1)}</button>`).join('')}</div>
    <div class="grid g2"><div class="card" id="pay-card"></div><div class="card" id="pay-result"><h3>Receipt</h3><div class="empty">Your confirmation will appear here.</div></div></div>`;
  $$('.segmented button').forEach(b => b.onclick = () => history.replaceState(null, '', '#/payments?tab=' + b.dataset.tab) || VIEWS.payments(new URLSearchParams('tab=' + b.dataset.tab)));
  const card = $('#pay-card');
  if (tab === 'transfer') {
    let requestId = uuid();
    card.innerHTML = `<h3>Transfer money</h3><form id="pay-form">
      <div class="field"><label>From</label><select name="from_account_id">${accountOptions()}</select></div>
      <div class="field"><label>To account number</label><input name="to_account_id" required placeholder="11-digit account number" pattern="[0-9a-fA-F-]{6,40}"></div>
      <div class="row"><div class="field"><label>Amount (₹)</label><input name="amount" type="number" min="0.01" step="0.01" required></div>
        <div class="field"><label>Remark</label><input name="description" maxlength="200" placeholder="e.g. Rent"></div></div>
      <details style="margin-bottom:12px"><summary>Payment reference (idempotency key)</summary><div class="mono small" id="req-id" style="margin-top:6px">${requestId}</div>
        <div class="help small muted">Retrying with the same reference can never debit you twice.</div></details>
      <button class="btn block" type="submit">Review transfer</button></form>`;
    $('#pay-form').onsubmit = ev => {
      ev.preventDefault();
      const f = Object.fromEntries(new FormData(ev.target));
      const from = S.accounts.find(a => a.account_id === f.from_account_id);
      const m = modal(`<h3>Confirm transfer</h3><dl class="kv"><dt>From</dt><dd>${esc(from.account_type)} ${masked(from.account_number)}</dd>
        <dt>To</dt><dd class="mono">${esc(f.to_account_id)}</dd><dt>Amount</dt><dd>${inr(f.amount)}</dd><dt>Remark</dt><dd>${esc(f.description || '—')}</dd>
        <dt>Reference</dt><dd class="mono small">${requestId}</dd></dl>
        <div class="actions" style="justify-content:flex-end"><button class="btn secondary" data-close>Cancel</button><button class="btn accent" id="confirm">Send ${inr(f.amount)}</button></div>`);
      $('#confirm', m).onclick = async () => {
        const btn = $('#confirm', m); busy(btn, true, 'Sending');
        const body = { request_id: requestId, from_account_id: f.from_account_id, to_account_id: f.to_account_id.trim(), amount: Number(f.amount).toFixed(2), description: f.description };
        try {
          const r = await api('POST', '/transactions/transfer', body);
          m.remove(); showTransferReceipt(r, body); toast('Transfer complete', `${inr(r.amount)} sent to ${masked(r.to_account_number)}`, 'ok');
          requestId = uuid(); $('#req-id').textContent = requestId; ev.target.reset(); await loadAccounts(); $('select[name=from_account_id]').innerHTML = accountOptions(f.from_account_id);
        } catch (e) { busy(btn, false); m.remove(); fail(e); }
      };
    };
  } else {
    const deposit = tab === 'deposit';
    card.innerHTML = `<h3>${deposit ? 'Deposit cash' : 'Withdraw cash'}</h3><form id="pay-form">
      <div class="field"><label>Account</label><select name="account_id">${accountOptions()}</select></div>
      <div class="row"><div class="field"><label>Amount (₹)</label><input name="amount" type="number" min="0.01" step="0.01" required></div>
        <div class="field"><label>Remark</label><input name="description" maxlength="200" placeholder="${deposit ? 'e.g. Salary' : 'e.g. ATM cash'}"></div></div>
      <button class="btn block" type="submit">${deposit ? 'Deposit' : 'Withdraw'}</button></form>`;
    $('#pay-form').onsubmit = async ev => {
      ev.preventDefault();
      const f = Object.fromEntries(new FormData(ev.target));
      const btn = $('button[type=submit]', ev.target); busy(btn, true);
      try {
        const r = await api('POST', `/transactions/${tab}`, { account_id: f.account_id, amount: Number(f.amount).toFixed(2), description: f.description, request_id: uuid() });
        $('#pay-result').innerHTML = `<h3>Receipt <span class="pill ok">COMPLETED</span></h3><dl class="kv"><dt>Type</dt><dd>${esc(txnLabel(r.type))}</dd><dt>Account</dt><dd>${masked(r.account_number)}</dd>
          <dt>Amount</dt><dd>${inr(r.amount)}</dd><dt>New balance</dt><dd>${inr(r.balance_after)}</dd><dt>Time</dt><dd>${when(r.created_at)}</dd><dt>Reference</dt><dd class="mono small">${esc(r.request_id)}</dd></dl>`;
        toast(deposit ? 'Deposit successful' : 'Withdrawal successful', 'New balance ' + inr(r.balance_after), 'ok');
        ev.target.reset(); await loadAccounts(); $('select[name=account_id]').innerHTML = accountOptions(f.account_id);
      } catch (e) { fail(e); } finally { busy(btn, false); }
    };
  }
};

function showTransferReceipt(r, body) {
  $('#pay-result').innerHTML = `<h3>Receipt <span class="pill ${r.replayed ? 'warn' : 'ok'}">${r.replayed ? 'ALREADY PROCESSED' : 'COMPLETED'}</span></h3>
    ${r.replayed ? '<div class="callout warn" style="margin-bottom:8px">This reference was already processed, so nothing was debited again.</div>' : ''}
    <dl class="kv"><dt>Amount</dt><dd>${inr(r.amount)}</dd><dt>From</dt><dd>${masked(r.from_account_number)}</dd><dt>To</dt><dd>${masked(r.to_account_number)}</dd>
      <dt>Balance after</dt><dd>${inr(r.from_balance_after)}</dd><dt>Time</dt><dd>${when(r.created_at)}</dd><dt>Transfer ID</dt><dd class="mono small">${esc(r.transfer_id)}</dd><dt>Reference</dt><dd class="mono small">${esc(r.request_id)}</dd></dl>
    <button class="btn secondary sm" id="resend">Resend with the same reference</button>
    <div class="small muted" style="margin-top:6px">Simulates a network retry — the bank recognises the reference and does not debit again.</div>`;
  $('#resend').onclick = async () => {
    try { const again = await api('POST', '/transactions/transfer', body); showTransferReceipt(again, body); toast('No duplicate debit', 'The bank returned the original transfer.', 'ok'); }
    catch (e) { fail(e); }
  };
}

VIEWS.statements = async params => {
  await loadAccounts();
  setTitle('Statements', 'Newest first, with the running balance after each transaction.');
  if (!S.accounts.length) { $('#view').innerHTML = '<div class="card empty">No accounts yet. <a href="#/accounts">Open one</a></div>'; return; }
  const acc = params.get('acc') || S.accounts[0].account_id;
  const to = new Date(), from = new Date(Date.now() - 30 * 86400000);
  $('#view').innerHTML = `
    <div class="card" style="margin-bottom:16px"><form id="stmt-form" class="row" style="align-items:flex-end">
      <div class="field"><label>Account</label><select name="acc">${accountOptions(acc)}</select></div>
      <div class="field"><label>From</label><input type="date" name="from" value="${isoDate(from)}"></div>
      <div class="field"><label>To</label><input type="date" name="to" value="${isoDate(to)}"></div>
      <div class="field" style="flex:0 0 auto"><button class="btn" type="submit">Show</button> <button class="btn secondary" type="button" id="csv">Download CSV</button></div>
    </form></div><div id="stmt-out"></div>`;
  let last = null;
  const load = async () => {
    const f = Object.fromEntries(new FormData($('#stmt-form')));
    const q = new URLSearchParams(); if (f.from) q.set('from', f.from); if (f.to) q.set('to', f.to);
    const r = last = await api('GET', `/accounts/${f.acc}/statement?${q}`);
    $('#stmt-out').innerHTML = `
      <div class="grid g4" style="margin-bottom:16px">
        <div class="card stat"><div class="label">Opening balance</div><div class="value">${r.opening_balance != null ? inr(r.opening_balance) : '—'}</div></div>
        <div class="card stat"><div class="label">Money in</div><div class="value credit">${inr(r.items.filter(t => t.direction === 'CREDIT').reduce((s, t) => s + Number(t.amount), 0))}</div></div>
        <div class="card stat"><div class="label">Money out</div><div class="value debit">${inr(r.items.filter(t => t.direction === 'DEBIT').reduce((s, t) => s + Number(t.amount), 0))}</div></div>
        <div class="card stat"><div class="label">Closing balance</div><div class="value">${r.closing_balance != null ? inr(r.closing_balance) : '—'}</div></div>
      </div>
      <div class="card"><h3>${esc(r.account_number)} <span class="small muted">${r.count} transactions</span></h3>${r.items.length ? `<div class="table-wrap"><table>
        <thead><tr><th>Date</th><th>Description</th><th>Type</th><th class="right">Debit</th><th class="right">Credit</th><th class="right">Balance</th></tr></thead>
        <tbody>${r.items.map(t => `<tr><td>${when(t.date)}</td><td>${esc(t.description)}${t.counterparty_account_number ? `<div class="small muted">${t.direction === 'DEBIT' ? 'to' : 'from'} ${masked(t.counterparty_account_number)}</div>` : ''}</td>
          <td>${esc(txnLabel(t.type))}</td><td class="num debit">${t.direction === 'DEBIT' ? inr(t.amount) : ''}</td><td class="num credit">${t.direction === 'CREDIT' ? inr(t.amount) : ''}</td><td class="num"><b>${inr(t.running_balance)}</b></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No transactions in this period.</div>'}</div>`;
  };
  $('#stmt-form').onsubmit = e => { e.preventDefault(); load().catch(fail); };
  $('#csv').onclick = () => {
    if (!last) return;
    const rows = [['date', 'description', 'type', 'direction', 'amount', 'running_balance'], ...last.items.map(t => [t.date, t.description, t.type, t.direction, t.amount, t.running_balance])];
    const blob = new Blob([rows.map(r => r.map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',')).join('\n')], { type: 'text/csv' });
    const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: `statement-${last.account_number}.csv` }); a.click();
  };
  await load();
};

VIEWS.notifications = async () => {
  setTitle('Notifications', '<span class="live">Live · new alerts appear automatically</span>');
  const items = (await api('GET', '/notifications?limit=100')).items;
  localStorage.setItem('tb.read.' + S.me.user_id, new Date().toISOString());
  S.unread = 0; const b = $('#nav-badge'); if (b) b.classList.add('hidden');
  $('#view').innerHTML = `<div class="card">${items.length ? `<div class="list">${items.map(n => `<div class="list-item">
    <div class="dot ${n.event_type === 'transfer.completed' ? (n.title.includes('received') ? 'credit' : 'debit') : ''}">${n.event_type === 'user.login' ? '🔑' : '₹'}</div>
    <div style="flex:1"><b>${esc(n.title)}</b><div class="muted">${esc(n.message)}</div></div><div class="small muted" style="white-space:nowrap">${when(n.created_at)}</div></div>`).join('')}</div>` : '<div class="empty">No notifications yet.</div>'}</div>`;
};

VIEWS.profile = async () => {
  const p = await loadProfile();
  if (p === null) return renderOnboarding();
  setTitle('Profile', 'Your personal details and verification status.');
  const kyc = { VERIFIED: 'ok', PENDING: 'warn', REJECTED: 'bad' }[p.kyc_status] || '';
  $('#view').innerHTML = `<div class="grid g2">
    <div class="card"><h3>Personal details <span class="pill ${kyc}">KYC ${esc(p.kyc_status)}</span></h3>
      <form id="pf"><div class="field"><label>Full name</label><input name="full_name" value="${esc(p.full_name)}" minlength="2"></div>
        <div class="field"><label>Email</label><input value="${esc(p.email)}" disabled></div>
        <div class="row"><div class="field"><label>Mobile</label><input name="phone" value="${esc(p.phone)}"></div><div class="field"><label>Date of birth</label><input value="${esc(p.date_of_birth || '')}" disabled></div></div>
        <div class="field"><label>Address</label><input name="address" value="${esc(p.address)}"></div>
        <button class="btn" type="submit">Save changes</button></form></div>
    <div class="card"><h3>Sign-in & security</h3><dl class="kv"><dt>Login email</dt><dd>${esc(S.me.email)}</dd><dt>Role</dt><dd>${esc(S.me.role)}</dd>
      <dt>Customer since</dt><dd>${day(p.created_at)}</dd><dt>Last login</dt><dd>${when(S.me.last_login_at)}</dd><dt>Customer ID</dt><dd class="mono small">${esc(p.customer_id)}</dd></dl>
      <button class="btn danger" id="so">Sign out</button></div></div>`;
  $('#pf').onsubmit = async ev => {
    ev.preventDefault();
    const btn = $('button', ev.target); busy(btn, true);
    try { await api('PUT', '/customers/me', Object.fromEntries(new FormData(ev.target))); toast('Profile updated', '', 'ok'); } catch (e) { fail(e); } finally { busy(btn, false); }
  };
  $('#so').onclick = () => logout();
};

// ------------------------------------------------------------------ AI assistant (both roles)
const SUGGESTIONS = ['How many days do I have to dispute a card transaction?', 'What charges apply to an overseas card transaction?',
  'What is the minimum balance for a savings account?', 'Am I eligible for a personal loan and what documents do I need?'];
const STATUS_LABEL = { not_found: ['Not in bank documents', 'warn'], refused: ['Request declined', 'bad'], blocked: ['Blocked for safety', 'bad'],
  escalated: ['Passed to a human', 'warn'], content_filtered: ['Filtered', 'bad'], error: ['Error', 'bad'] };

VIEWS.assistant = async () => {
  if (S.me.role === 'CUSTOMER') { try { await loadAccounts(); } catch { /* profile may be missing */ } }
  setTitle('AI Assistant', 'Answers come only from the bank\'s official documents, with sources. AI-generated · not financial advice.',
    '<button class="btn secondary sm" id="clear-chat">New conversation</button>');
  $('#view').innerHTML = `<div class="card chat"><div class="chat-log" id="log"></div>
    <div class="composer"><div class="chips" id="chips" style="margin-bottom:10px"></div>
      <form id="ask"><textarea id="q" rows="1" maxlength="2000" placeholder="Ask about fees, accounts, loans, cards… (Enter to send)"></textarea><button class="btn" type="submit">Send</button></form>
      <div class="small muted" style="margin-top:6px">Card, Aadhaar, phone and e-mail details are masked before the AI sees them. Limit: 10 questions per minute.</div></div></div>`;
  const chips = [...(S.me.role === 'CUSTOMER' && S.accounts.length ? ['Explain my last 3 transactions'] : []), ...SUGGESTIONS];
  $('#chips').innerHTML = chips.map(c => `<button class="chip" type="button">${esc(c)}</button>`).join('');
  $$('#chips .chip').forEach(c => c.onclick = () => send(c.textContent));
  $('#clear-chat').onclick = () => { S.chat = []; saveChat(); drawChat(); };
  const q = $('#q');
  q.addEventListener('input', () => { q.style.height = 'auto'; q.style.height = q.scrollHeight + 'px'; });
  q.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#ask').requestSubmit(); } });
  $('#ask').onsubmit = e => { e.preventDefault(); const text = q.value.trim(); if (text) { q.value = ''; q.style.height = 'auto'; send(text); } };
  drawChat();
};

function saveChat() { sessionStorage.setItem('tb.chat', JSON.stringify(S.chat.slice(-40))); }

function drawChat(pending) {
  const log = $('#log'); if (!log) return;
  if (!S.chat.length && !pending) {
    log.innerHTML = `<div class="empty" style="margin:auto"><div style="font-size:34px">💬</div><b>Hi ${esc(firstName())}, how can I help?</b><div class="muted small">Try one of the suggestions below.</div></div>`;
    return;
  }
  log.innerHTML = S.chat.map(m => m.role === 'user' ? userBubble(m) : botBubble(m.r)).join('') +
    (pending ? '<div class="msg bot"><div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div></div>' : '');
  log.scrollTop = log.scrollHeight;
}

function userBubble(m) {
  return `<div class="msg user"><div class="bubble">${esc(m.text)}</div>${m.masked && m.masked !== m.text ? `<div class="meta">🔒 Sent to the assistant as: “${esc(m.masked)}”</div>` : ''}</div>`;
}

function botBubble(r) {
  if (r.error) return `<div class="msg bot"><div class="bubble">${esc(r.error)}</div><div class="meta"><span class="pill bad">${esc(r.code || 'Error')}</span></div></div>`;
  const [label, kind] = STATUS_LABEL[r.status] || [null, ''];
  const cites = (r.sources || []).map(s => `<span class="cite" title="${esc(s.blob_path)} · similarity ${esc(s.score)}">📄 ${esc(s.document)} · p.${esc(s.page)}</span>`).join('');
  const tools = (r.tool_calls || []).map(t => `<div>🔧 <span class="mono">${esc(t.name)}(${esc(t.arguments)})</span> → ${esc(t.status)}${t.ownership_check ? ` · ownership ${esc(t.ownership_check)}` : ''}${t.rows_returned != null ? ` · ${t.rows_returned} rows` : ''}</div>`).join('');
  const u = r.usage || {};
  const ref = r.escalation && r.escalation.escalated ? `<span class="pill warn">${esc(r.escalation.reference)}</span>` : '';
  return `<div class="msg bot"><div class="bubble">${esc(r.answer)}${cites ? `<div class="chips" style="margin-top:8px">${cites}</div>` : ''}${tools ? `<div class="tool">${tools}</div>` : ''}</div>
    <div class="meta">${label ? `<span class="pill ${kind}">${label}</span>` : '<span class="pill ok">Answered</span>'}${ref}
      ${r.confidence != null ? `<span>confidence ${Math.round(r.confidence * 100)}%</span>` : ''}
      <span>${u.total_tokens || 0} tokens${u.embedding_tokens ? ` + ${u.embedding_tokens} embedding` : ''}</span><span>${Math.round(r.latency_ms || 0)} ms</span>
      <details><summary>details</summary><div class="small">Guardrail: <b>${esc(r.guardrails?.outcome)}</b> · prompt ${esc(r.prompt?.template || '—')} · audit ${esc(r.audit_id)}</div></details></div>
    <div class="meta"><i>${esc(r.disclaimer || '')}</i></div></div>`;
}

async function send(text) {
  const explain = /^explain my last 3 transactions$/i.test(text);
  const entry = { role: 'user', text };
  S.chat.push(entry); drawChat(true);
  let r;
  try {
    r = explain ? await api('POST', '/ai/explain-transactions', { count: 3, account_id: S.accounts[0]?.account_id || null })
      : await api('POST', '/ai/chat', { question: text });
    entry.masked = r.guardrails?.masked_question;
  } catch (e) {
    if (e.code === 'SESSION_EXPIRED') return;
    r = { error: e.status === 429 ? 'You are sending questions too quickly. Please wait a moment and try again.' : e.message, code: e.code };
  }
  S.chat.push({ role: 'bot', r }); saveChat(); drawChat();
  if (r.status === 'answered' && r.tool_calls?.length === 0 && /transaction/i.test(text)) loadAccounts().catch(() => {});
}

// ------------------------------------------------------------------ ADMIN views
VIEWS.overview = async () => {
  setTitle('System overview', '<span class="live">Live · refreshes every 10 seconds</span>');
  $('#view').innerHTML = '<div id="ov"></div>';
  const draw = async () => {
    const [health, docs, vec, usage] = await Promise.allSettled([api('GET', '/health/all'), api('GET', '/documents'), api('GET', '/ai/vector-stats'), api('GET', '/ai/usage')]);
    const h = health.value, u = usage.value || { per_endpoint: {}, guardrail_outcomes: {} };
    const totalReq = Object.values(u.per_endpoint).reduce((s, e) => s + e.requests, 0);
    const cost = Object.values(u.per_endpoint).reduce((s, e) => s + e.total_cost_usd, 0);
    const blocked = Object.entries(u.guardrail_outcomes).filter(([k]) => /BLOCKED|REFUSED/.test(k)).reduce((s, [, v]) => s + v, 0);
    const dot = s => s === 'UP' ? '' : s === 'DOWN' ? 'down' : 'warn';
    $('#ov').innerHTML = `
      <div class="grid g4" style="margin-bottom:16px">
        <div class="card stat"><div class="label">Platform</div><div class="value ${h?.overall === 'UP' ? 'credit' : 'debit'}">${esc(h?.overall || 'DOWN')}</div><div class="hint">${h ? Object.keys(h.services).length : 0} services monitored</div></div>
        <div class="card stat"><div class="label">Policy documents (Blob)</div><div class="value">${docs.value ? docs.value.count : '—'}</div><div class="hint">container ${esc(docs.value?.container || 'unavailable')}</div></div>
        <div class="card stat"><div class="label">Indexed chunks (Qdrant)</div><div class="value">${vec.value ? vec.value.points : '—'}</div><div class="hint">${vec.value?.vector_size ? vec.value.vector_size + '-dim vectors' : 'not indexed yet'}</div></div>
        <div class="card stat"><div class="label">AI requests</div><div class="value">${totalReq}</div><div class="hint">${blocked} blocked/refused · $${cost.toFixed(4)} spent</div></div>
      </div>
      <div class="card"><h3>Service health</h3><div class="grid g3">${h ? Object.entries(h.services).map(([name, s]) => `
        <div class="card" style="box-shadow:none"><div class="health"><span class="h-dot ${dot(s.status)}"></span><b>${esc(name)}-service</b><span class="pill ${s.status === 'UP' ? 'ok' : 'bad'}" style="margin-left:auto">${esc(s.status)}</span></div>
        <div class="small muted" style="margin-top:6px">${Object.entries(s.checks || {}).map(([k, v]) => `${esc(k.replace(/_/g, ' '))}: <b>${esc(v)}</b>`).join(' · ')}</div></div>`).join('') : '<div class="callout bad">Health endpoint unavailable</div>'}</div></div>`;
  };
  await draw();
  every(10000, () => draw().catch(() => {}));
};

VIEWS.documents = async () => {
  setTitle('Policy documents', 'Stored in Azure Blob Storage (container bank-policies). Re-index after every change.',
    '<button class="btn accent" id="reindex">Re-index knowledge base</button>');
  $('#view').innerHTML = `<div class="grid g3"><div class="card"><h3>Upload</h3>
      <label class="dropzone" id="drop"><input type="file" id="files" multiple accept=".pdf,.docx,.txt,.md" hidden>
        <div style="font-size:28px">⬆️</div><b>Drop PDF, DOCX or TXT files</b><div class="small">or click to choose · max 10 MB each</div></label>
      <div id="up-status" class="small" style="margin-top:10px"></div></div>
    <div class="card span2"><h3>Documents in Blob Storage</h3><div id="doc-list"><div class="empty">Loading…</div></div></div></div>
    <div class="card hidden" id="ingest-card" style="margin-top:16px"></div>`;
  const list = async () => {
    const r = await api('GET', '/documents');
    $('#doc-list').innerHTML = r.items.length ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Blob path</th><th class="right">Size</th><th>Last modified</th><th></th></tr></thead>
      <tbody>${r.items.map(d => `<tr><td><b>${esc(d.name)}</b></td><td class="mono small">${esc(d.blob_path)}</td><td class="num">${bytes(d.size_bytes)}</td><td>${when(d.last_modified)}</td>
        <td class="right" style="white-space:nowrap"><button class="btn secondary sm" data-dl="${esc(d.name)}">Download</button> <button class="btn danger sm" data-del="${esc(d.name)}">Delete</button></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No documents yet.</div>';
    $$('[data-dl]').forEach(b => b.onclick = async () => {
      try { const res = await api('GET', '/documents/' + encodeURIComponent(b.dataset.dl), undefined, { raw: true });
        const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(await res.blob()), download: b.dataset.dl }); a.click(); } catch (e) { fail(e); }
    });
    $$('[data-del]').forEach(b => b.onclick = () => {
      const m = modal(`<h3>Delete ${esc(b.dataset.del)}?</h3><p class="muted">The file is removed from Blob Storage. Re-index afterwards to remove its chunks from the assistant.</p>
        <div class="actions" style="justify-content:flex-end"><button class="btn secondary" data-close>Cancel</button><button class="btn danger" id="yes">Delete</button></div>`);
      $('#yes', m).onclick = async () => { try { await api('DELETE', '/documents/' + encodeURIComponent(b.dataset.del)); m.remove(); toast('Deleted', b.dataset.del); list(); } catch (e) { m.remove(); fail(e); } };
    });
  };
  const upload = async files => {
    for (const f of files) {
      $('#up-status').innerHTML = `Uploading <b>${esc(f.name)}</b>…`;
      const fd = new FormData(); fd.append('file', f);
      try { const r = await api('POST', '/documents', fd, { form: true }); toast('Uploaded to Blob', r.blob_path, 'ok'); } catch (e) { fail(e); }
    }
    $('#up-status').innerHTML = '<div class="callout warn">Upload complete. Click <b>Re-index knowledge base</b> so the assistant can use the new content.</div>';
    list();
  };
  const drop = $('#drop');
  $('#files').onchange = e => upload([...e.target.files]);
  ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove('drag'); }));
  drop.addEventListener('drop', e => upload([...e.dataTransfer.files]));
  $('#reindex').onclick = () => runIngest($('#reindex'), $('#ingest-card'));
  await list();
};

async function runIngest(btn, target, force = false) {
  busy(btn, true, 'Indexing');
  try {
    const r = await api('POST', '/ai/ingest', { force });
    target.classList.remove('hidden');
    const cls = s => ({ ingested: 'ok', reindexed: 'ok', unchanged: '', removed: 'warn', failed: 'bad' }[s] || '');
    target.innerHTML = `<h3>Ingestion report <span class="small muted">${r.duration_seconds}s · ${r.embedding_usage.embedding_tokens} embedding tokens</span></h3>
      <div class="grid g3" style="margin-bottom:12px"><div class="stat"><div class="label">Chunks added</div><div class="value">${r.chunks_added}</div></div>
        <div class="stat"><div class="label">Chunks removed</div><div class="value">${r.chunks_deleted}</div></div><div class="stat"><div class="label">Total in collection</div><div class="value">${r.total_points_in_collection}</div></div></div>
      <table><thead><tr><th>Document</th><th>Status</th><th class="right">Pages</th><th class="right">Chunks</th></tr></thead><tbody>
      ${r.documents.map(d => `<tr><td>${esc(d.document || d.blob_path)}</td><td><span class="pill ${cls(d.status)}">${esc(d.status)}</span>${d.error ? `<div class="small debit">${esc(d.error)}</div>` : ''}</td><td class="num">${d.pages ?? '—'}</td><td class="num">${d.chunks ?? '—'}</td></tr>`).join('')}</tbody></table>`;
    toast('Knowledge base updated', `${r.chunks_added} chunks added, ${r.total_points_in_collection} in total`, 'ok');
  } catch (e) { fail(e); } finally { busy(btn, false); }
}

VIEWS.knowledge = async () => {
  setTitle('Knowledge base', 'Vector database (Qdrant) built from the Blob documents with Azure OpenAI embeddings.',
    '<button class="btn secondary" id="force">Force re-embed</button> <button class="btn accent" id="ingest">Run ingestion</button>');
  const [stats, runs, cfg] = await Promise.all([api('GET', '/ai/vector-stats'), api('GET', '/ai/ingestion-runs?limit=8'), api('GET', '/ai/config')]);
  $('#view').innerHTML = `
    <div class="grid g4" style="margin-bottom:16px">
      <div class="card stat"><div class="label">Collection</div><div class="value" style="font-size:18px">${esc(stats.collection)}</div><div class="hint">${esc(stats.distance || '')}</div></div>
      <div class="card stat"><div class="label">Chunks</div><div class="value">${stats.points}</div><div class="hint">${stats.documents.length} documents</div></div>
      <div class="card stat"><div class="label">Chunking</div><div class="value" style="font-size:18px">${cfg.rag.chunk_size_tokens} / ${cfg.rag.chunk_overlap_tokens}</div><div class="hint">tokens size / overlap</div></div>
      <div class="card stat"><div class="label">Retrieval</div><div class="value" style="font-size:18px">top-${cfg.rag.top_k} · ≥${cfg.rag.similarity_threshold}</div><div class="hint">similarity threshold</div></div>
    </div>
    <div class="grid g2"><div class="card"><h3>Chunks per document</h3>${stats.documents.length ? `<table><tbody>${stats.documents.map(d => {
      const max = Math.max(...stats.documents.map(x => x.chunks));
      return `<tr><td style="width:55%">${esc(d.blob_path.split('/').pop())}</td><td style="width:35%"><div class="bar"><i style="width:${d.chunks / max * 100}%"></i></div></td><td class="num">${d.chunks}</td></tr>`; }).join('')}</tbody></table>` : '<div class="empty">Nothing indexed yet — run ingestion.</div>'}</div>
      <div class="card"><h3>Recent ingestion runs</h3>${runs.items.length ? `<table><thead><tr><th>When</th><th class="right">Added</th><th class="right">Removed</th><th class="right">Total</th></tr></thead><tbody>
        ${runs.items.map(r => `<tr><td>${when(r.started_at)}<div class="small muted">${esc(r.collection)}</div></td><td class="num">${r.report.chunks_added}</td><td class="num">${r.report.chunks_deleted}</td><td class="num">${r.report.total_points_in_collection}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">No runs yet.</div>'}</div></div>
    <div class="card hidden" id="ingest-card" style="margin-top:16px"></div>`;
  $('#ingest').onclick = async () => { await runIngest($('#ingest'), $('#ingest-card')); };
  $('#force').onclick = async () => { await runIngest($('#force'), $('#ingest-card'), true); };
};

VIEWS.customers = async () => {
  setTitle('Customers & KYC', 'Verify customer identity documents.');
  const r = await api('GET', '/customers');
  const kyc = s => ({ VERIFIED: 'ok', PENDING: 'warn', REJECTED: 'bad' }[s] || '');
  $('#view').innerHTML = `<div class="card">${r.items.length ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Email</th><th>Phone</th><th>Since</th><th>KYC</th><th>Update KYC</th></tr></thead>
    <tbody>${r.items.map(c => `<tr><td><b>${esc(c.full_name)}</b></td><td>${esc(c.email)}</td><td>${esc(c.phone)}</td><td>${day(c.created_at)}</td><td><span class="pill ${kyc(c.kyc_status)}">${esc(c.kyc_status)}</span></td>
      <td><select data-kyc="${esc(c.customer_id)}" style="padding:5px;border-radius:7px;border:1px solid var(--line)">${['PENDING', 'VERIFIED', 'REJECTED'].map(s => `<option ${s === c.kyc_status ? 'selected' : ''}>${s}</option>`).join('')}</select></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No customers yet.</div>'}</div>`;
  $$('[data-kyc]').forEach(s => s.onchange = async () => {
    try { await api('PATCH', `/customers/${s.dataset.kyc}/kyc`, { kyc_status: s.value }); toast('KYC updated', s.value, 'ok'); route(); } catch (e) { fail(e); }
  });
};

const OUTCOME_KIND = o => /^ALLOWED/.test(o) ? 'ok' : /BLOCKED|REFUSED|ERROR|FILTER|TOO_LONG|RATE/.test(o) ? 'bad' : 'warn';
VIEWS.audit = async () => {
  setTitle('AI audit log', '<span class="live">Live · every AI request, with masked text only</span>');
  $('#view').innerHTML = `<div class="card" style="margin-bottom:16px"><div class="row" style="align-items:flex-end">
      <div class="field"><label>Guardrail outcome</label><select id="flt"><option value="">All outcomes</option>${['ALLOWED', 'NOT_FOUND_BELOW_THRESHOLD', 'NOT_FOUND_MODEL', 'NO_SOURCE_NO_ANSWER', 'BLOCKED_INJECTION', 'REFUSED_ACTION', 'REFUSED_DATA_ACCESS', 'REFUSED_ADVICE', 'REFUSED_OUT_OF_SCOPE', 'ESCALATED_USER_REQUEST', 'ESCALATED_LOW_CONFIDENCE', 'CONTENT_FILTERED', 'RATE_LIMITED', 'INPUT_TOO_LONG'].map(o => `<option>${o}</option>`).join('')}</select></div>
      <div class="field"><label>Rows</label><select id="lim"><option>25</option><option>50</option><option>100</option></select></div>
      <div class="field" style="flex:0 0 auto"><label><input type="checkbox" id="auto" checked> Auto-refresh</label></div></div></div>
    <div class="card"><div class="table-wrap" id="audit-out"></div></div>`;
  let rows = [];
  const load = async () => {
    const q = new URLSearchParams({ limit: $('#lim').value }); if ($('#flt').value) q.set('outcome', $('#flt').value);
    rows = (await api('GET', '/ai/audit?' + q)).items;
    $('#audit-out').innerHTML = rows.length ? `<table><thead><tr><th>Time</th><th>User</th><th>Endpoint</th><th>Outcome</th><th>Question (masked)</th><th class="right">Tokens</th><th>Sources</th><th class="right">ms</th></tr></thead>
      <tbody>${rows.map((a, i) => `<tr data-row="${i}" style="cursor:pointer"><td style="white-space:nowrap">${when(a.timestamp)}</td><td class="mono small">${esc(a.user_id.slice(0, 8))}<div class="small muted">${esc(a.user_role)}</div></td>
        <td class="small">${esc(a.endpoint)}</td><td><span class="pill ${OUTCOME_KIND(a.guardrail_outcome)}">${esc(a.guardrail_outcome)}</span>${a.escalated ? ' <span class="pill warn">ESCALATED</span>' : ''}</td>
        <td style="max-width:340px">${esc(a.masked_question.length > 140 ? a.masked_question.slice(0, 140) + '…' : a.masked_question)}</td><td class="num">${a.total_tokens}${a.embedding_tokens ? `<div class="small muted">+${a.embedding_tokens} emb</div>` : ''}</td>
        <td class="small">${(a.retrieved_sources || []).slice(0, 2).map(s => esc(s.document) + ' p' + esc(s.page)).join('<br>')}</td><td class="num">${Math.round(a.latency_ms)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">No AI requests recorded yet.</div>';
    $$('[data-row]').forEach(tr => tr.onclick = () => modal(`<h3>Audit record</h3><pre class="json">${esc(JSON.stringify(rows[tr.dataset.row], null, 2))}</pre><div class="actions" style="justify-content:flex-end"><button class="btn secondary" data-close>Close</button></div>`).querySelector('.modal').style.maxWidth = '760px');
  };
  $('#flt').onchange = $('#lim').onchange = () => load().catch(fail);
  await load();
  every(5000, () => { if ($('#auto')?.checked && !$('.modal-bg')) load().catch(() => {}); });
};

VIEWS.usage = async () => {
  setTitle('Usage & cost', 'Token usage read from every Azure OpenAI response (experiment traffic excluded).');
  const [u, cfg, prompts] = await Promise.all([api('GET', '/ai/usage'), api('GET', '/ai/config'), api('GET', '/ai/prompts')]);
  const outcomes = Object.entries(u.guardrail_outcomes).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...outcomes.map(o => o[1]));
  $('#view').innerHTML = `
    <div class="card" style="margin-bottom:16px"><h3>Per endpoint</h3><div class="table-wrap"><table><thead><tr><th>Endpoint</th><th class="right">Requests</th><th class="right">Called model</th><th class="right">Avg prompt</th><th class="right">Avg completion</th><th class="right">Embedding</th><th class="right">Total cost</th><th class="right">Cost / 1,000 answered</th></tr></thead>
      <tbody>${Object.entries(u.per_endpoint).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td class="num">${v.requests}</td><td class="num">${v.requests_that_called_the_model}</td><td class="num">${v.avg_prompt_tokens}</td><td class="num">${v.avg_completion_tokens}</td><td class="num">${v.embedding_tokens}</td><td class="num">$${v.total_cost_usd.toFixed(4)}</td><td class="num"><b>$${(v.estimated_cost_per_1000_model_answered_questions_usd ?? 0).toFixed(2)}</b></td></tr>`).join('') || '<tr><td colspan="8" class="empty">No traffic yet.</td></tr>'}</tbody></table></div>
      <div class="small muted" style="margin-top:8px">Prices (USD per 1M tokens): input ${u.pricing_usd_per_1m_tokens.input} · output ${u.pricing_usd_per_1m_tokens.output} · embedding ${u.pricing_usd_per_1m_tokens.embedding}</div></div>
    <div class="grid g2"><div class="card"><h3>Guardrail outcomes</h3>${outcomes.length ? `<table><tbody>${outcomes.map(([k, v]) => `<tr><td style="width:48%"><span class="pill ${OUTCOME_KIND(k)}">${esc(k)}</span></td><td><div class="bar"><i style="width:${v / max * 100}%"></i></div></td><td class="num">${v}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">No data.</div>'}</div>
      <div class="card"><h3>Active configuration</h3><dl class="kv"><dt>Chat deployment</dt><dd>${esc(cfg.chat_deployment)}</dd><dt>Embedding</dt><dd>${esc(cfg.embedding_deployment)}</dd>
        <dt>Policy Q&amp;A</dt><dd>${esc(cfg.generation.policy_qa.prompt)} · T=${cfg.generation.policy_qa.temperature} · top_p ${cfg.generation.policy_qa.top_p} · max ${cfg.generation.policy_qa.max_tokens}</dd>
        <dt>Explanations</dt><dd>${esc(cfg.generation.transaction_explanation.prompt)} · T=${cfg.generation.transaction_explanation.temperature}</dd>
        <dt>Retrieval</dt><dd>chunks ${cfg.rag.chunk_size_tokens}/${cfg.rag.chunk_overlap_tokens} · top-${cfg.rag.top_k} · threshold ${cfg.rag.similarity_threshold}</dd>
        <dt>Limits</dt><dd>${cfg.limits.max_input_chars} chars · ${cfg.limits.ai_rate_limit_per_minute}/min per user</dd></dl>
        <h3 style="margin-top:10px">Prompt templates</h3><table><tbody>${prompts.templates.map(t => `<tr><td class="mono">${esc(t.id)}</td><td class="small muted">${esc(t.response_format)} · ${t.few_shot_examples} few-shot</td><td>${Object.values(prompts.active).includes(t.id) ? '<span class="pill ok">active</span>' : ''}</td></tr>`).join('')}</tbody></table></div></div>`;
};

VIEWS.events = async () => {
  setTitle('Notifications', 'All notifications recorded by notification-service from RabbitMQ events.');
  const r = await api('GET', '/notifications?all=true&limit=100');
  $('#view').innerHTML = `<div class="card">${r.items.length ? `<div class="table-wrap"><table><thead><tr><th>When</th><th>Event</th><th>Title</th><th>Message</th><th>Correlation ID</th></tr></thead>
    <tbody>${r.items.map(n => `<tr><td style="white-space:nowrap">${when(n.created_at)}</td><td><span class="pill">${esc(n.event_type)}</span></td><td><b>${esc(n.title)}</b></td><td>${esc(n.message)}</td><td class="mono small">${esc(n.correlation_id.slice(0, 18))}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No notifications yet.</div>'}</div>`;
  every(5000, async () => { try { const fresh = await api('GET', '/notifications?all=true&limit=1'); if (fresh.items[0]?.notification_id !== r.items[0]?.notification_id) route(); } catch { /* ignore */ } });
};

boot();
