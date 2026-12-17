/* LiveTrack dashboard – vanilla JS, talks to the FastAPI backend under /api */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const content = $('#content');

const PAGES = {
  overview: ['Hello, Admin', "Welcome back! Here's what's happening with your live sales."],
  live: ['Live Monitor', 'Manage and monitor your active live selling sessions.'],
  comments: ['Comments', 'Track customer comments and identify order intent.'],
  orders: ['Orders', 'Review orders detected from live comments.'],
  customers: ['Customers', 'Keep track of customers who engage with your Page.'],
  history: ['History', 'Every live session with its own comments and orders.'],
  settings: ['Settings', 'Manage your workspace and Facebook integration.'],
};
const POLLED = new Set(['overview', 'live', 'comments', 'orders', 'customers', 'history']);
const FB_ICON = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M24 12.07C24 5.4 18.63 0 12 0S0 5.4 0 12.07C0 18.1 4.39 23.1 10.13 24v-8.44H7.08v-3.49h3.05V9.41c0-3.02 1.79-4.69 4.53-4.69 1.31 0 2.69.24 2.69.24v2.97h-1.51c-1.49 0-1.96.93-1.96 1.89v2.25h3.33l-.53 3.49h-2.8V24C19.61 23.1 24 18.1 24 12.07z"/></svg>';

const state = { sessionFilter: null, filterAuto: false, sessions: [], page: 'overview', fb: null, filtersOpen: false, commentFilter: 'all', orderFilter: 'all', timer: null, draft: {} };

/* ---------- helpers ---------- */
async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
  let r;
  try { r = await fetch(path, init); } catch { throw new Error('Cannot reach the server. Is the backend running?'); }
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  if (!r.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map(x => x.msg).join(', ') : `Request failed (${r.status})`);
  }
  return data;
}
function toast(msg, kind = 'ok') {
  const t = document.createElement('div');
  t.className = 'toast' + (kind === 'error' ? ' error' : '');
  t.textContent = msg;
  $('#toasts').appendChild(t);
  setTimeout(() => t.remove(), kind === 'error' ? 8000 : 4500);
}
const fmtTime = iso => {
  if (!iso) return '';
  const d = new Date(iso);
  return isNaN(d) ? '' : d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
};
const pill = (text, cls = '') => `<span class="pill ${cls}">${esc(text)}</span>`;
const typePill = t => t === 'order' ? pill('ORDER') : t === 'question' ? pill('QUESTION', 'warn') : pill('OTHER', 'mute');
const statusPill = s => pill(String(s).toUpperCase(), s === 'cancelled' ? 'bad' : s === 'pending' ? 'warn' : '');
const empty = (t, d) => `<div class="empty"><b>${esc(t)}</b><small>${esc(d)}</small></div>`;
const connected = () => !!(state.fb && state.fb.connected);

/* ---------- Page avatar + picker (a native <select> cannot show pictures) ---------- */
const avatar = (pageId, name, size = 28) => {
  const initial = esc((Array.from(name || '?')[0] || '?').toUpperCase());
  return `<span class="avatar" style="--s:${size}px"><b>${initial}</b><img src="/api/pages/${pageId}/picture" alt="" loading="lazy" onerror="this.remove()"></span>`;
};
function pagePicker(pages) {
  if (!pages.length) return '<div class="muted">Enable a Facebook Page in Settings first.</div>';
  const first = pages[0];
  return `<div class="picker" id="page-picker">
    <input type="hidden" id="live-page" value="${first.id}">
    <button type="button" class="picker-btn" aria-haspopup="listbox" aria-expanded="false">
      <span class="picker-cur">${avatar(first.id, first.page_name)}<span class="picker-name">${esc(first.page_name)}</span></span><span class="picker-caret">⌄</span></button>
    <ul class="picker-list" role="listbox" hidden>${pages.map((p, i) => `<li role="option" tabindex="-1" data-pick="${p.id}" data-name="${esc(p.page_name)}" aria-selected="${i === 0}">${avatar(p.id, p.page_name)}<span class="picker-name">${esc(p.page_name)}</span><span class="muted">ID ${esc(p.page_id)}</span></li>`).join('')}</ul></div>`;
}
function closePicker(p) { p.querySelector('.picker-list').hidden = true; p.querySelector('.picker-btn').setAttribute('aria-expanded', 'false'); }
function openPicker(p) {
  const list = p.querySelector('.picker-list'); list.hidden = false;
  p.querySelector('.picker-btn').setAttribute('aria-expanded', 'true');
  (list.querySelector('[aria-selected="true"]') || list.firstElementChild).focus();
}
function choosePage(p, li) {
  p.querySelector('#live-page').value = li.dataset.pick;
  $$('[role=option]', p).forEach(o => o.setAttribute('aria-selected', String(o === li)));
  p.querySelector('.picker-cur').innerHTML = li.querySelector('.avatar').outerHTML + `<span class="picker-name">${li.querySelector('.picker-name').innerHTML}</span>`;
  closePicker(p); p.querySelector('.picker-btn').focus();
  const found = $('#live-found'); if (found) found.innerHTML = ''; // the found videos belonged to the previous Page
}
document.addEventListener('click', e => {
  const p = e.target.closest('.picker');
  $$('.picker').forEach(x => { if (x !== p) closePicker(x); });
  if (!p) return;
  const li = e.target.closest('[data-pick]');
  if (li) return choosePage(p, li);
  if (e.target.closest('.picker-btn')) p.querySelector('.picker-list').hidden ? openPicker(p) : closePicker(p);
});
document.addEventListener('keydown', e => {
  const p = e.target.closest && e.target.closest('.picker');
  if (!p) return;
  const items = $$('[role=option]', p), i = items.indexOf(document.activeElement);
  if (e.key === 'Escape') { closePicker(p); p.querySelector('.picker-btn').focus(); }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    if (p.querySelector('.picker-list').hidden) return openPicker(p);
    items[Math.max(0, Math.min(items.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))].focus();
  } else if ((e.key === 'Enter' || e.key === ' ') && i >= 0) { e.preventDefault(); choosePage(p, items[i]); }
});

/* ---------- split-text title: every character animates in one after another ---------- */
function setTitle(text) {
  const el = $('#title');
  el.setAttribute('aria-label', text); // screen readers read the whole title, not letter by letter
  // Intl.Segmenter keeps Khmer letter clusters together (a plain split would break them)
  const chars = window.Intl && Intl.Segmenter
    ? [...new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(text)].map(x => x.segment)
    : Array.from(text);
  el.innerHTML = chars.map((c, i) => `<span class="ch" aria-hidden="true" style="--i:${i}">${esc(c)}</span>`).join('');
}

/* ---------- Form dialog (replaces the browser's confirm / alert box) ---------- */
function askForm({ title, message = '', details = [], confirmText = 'Confirm', cancelText = 'Cancel', danger = false }) {
  return new Promise(resolve => {
    const opener = document.activeElement;
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `<form class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title" novalidate>
      <div class="modal-ico ${danger ? 'danger' : ''}">${danger ? '!' : '?'}</div>
      <h3 id="modal-title">${esc(title)}</h3>
      ${message ? `<p class="modal-msg">${esc(message)}</p>` : ''}
      ${details.length ? `<dl class="modal-details">${details.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>` : ''}
      <div class="modal-actions">
        <button type="button" class="btn" data-modal="cancel">${esc(cancelText)}</button>
        <button type="submit" class="btn ${danger ? 'danger solid' : 'primary'}">${esc(confirmText)}</button>
      </div></form>`;
    const form = $('form', overlay);
    const buttons = $$('button', overlay);
    const close = result => {
      document.removeEventListener('keydown', onKey, true);
      overlay.remove();
      if (opener && opener.focus && document.contains(opener)) opener.focus();
      resolve(result);
    };
    const onKey = e => {
      if (e.key === 'Escape') { e.preventDefault(); close(false); }
      else if (e.key === 'Tab') { // keep focus inside the form
        const first = buttons[0], last = buttons[buttons.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    form.addEventListener('submit', e => { e.preventDefault(); close(true); });
    $('[data-modal="cancel"]', overlay).addEventListener('click', () => close(false));
    overlay.addEventListener('mousedown', e => { if (e.target === overlay) close(false); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
    (danger ? buttons[0] : buttons[1]).focus(); // dangerous action: Cancel is focused, not OK
  });
}

function fbButton(extra = '') {
  return `<a class="fb-btn lg ${extra}" href="/api/facebook/login" data-fb-login>${FB_ICON}<span>Connect with Facebook</span></a>`;
}

/* ---------- Facebook status + header button ---------- */
async function refreshStatus() {
  try { state.fb = await api('/api/facebook/status'); } catch { state.fb = null; }
  renderFbButton();
}
function renderFbButton() {
  const b = $('#fb-btn'), fb = state.fb;
  if (fb && fb.connected) {
    const page = (fb.pages.find(p => p.is_active) || fb.pages[0] || {}).page_name || fb.user_name || 'Facebook';
    b.className = 'fb-btn connected';
    b.href = '#settings';
    b.innerHTML = `${FB_ICON}<span>Connected · ${esc(page)}</span>`;
    b.title = 'Facebook connected – open settings';
    if (fb.user_name) {
      $('#profile-name').textContent = fb.user_name;
      $('#avatar').textContent = fb.user_name.split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase();
    }
  } else {
    b.className = 'fb-btn';
    b.href = '/api/facebook/login';
    b.innerHTML = `${FB_ICON}<span>Connect with Facebook</span>`;
    b.title = 'Connect your Facebook Page';
  }
}
// One handler for every Connect button (header + in-page).
document.addEventListener('click', e => {
  const a = e.target.closest('#fb-btn, [data-fb-login]');
  if (!a) return;
  if (connected() && a.id === 'fb-btn') { e.preventDefault(); render('settings'); return; }
  if (state.fb && !state.fb.configured) {
    e.preventDefault();
    toast('Enter your Meta App ID and App Secret first.', 'error');
    if (state.page !== 'settings') render('settings');
  }
});

/* ---------- list renderers ---------- */
function feed(rows) {
  if (!rows.length) return empty('No comments yet', 'Comments appear here when customers comment on your live video.');
  return `<div class="feed">${rows.map(c => `<div class="feed-item" data-text="${esc((c.customer + ' ' + c.message).toLowerCase())}">
    <div class="grow"><b>${esc(c.customer)} ${typePill(c.type)}${c.source === 'test' ? ' ' + pill('TEST', 'mute') : ''}</b><p>${esc(c.message)}</p></div>
    <span class="t">${fmtTime(c.created_at)}</span></div>`).join('')}</div>`;
}
function commentsTable(rows) {
  if (!rows.length) return empty('No comments received', 'New comments will appear here once a live session is monitored.');
  return `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>CUSTOMER</th><th>COMMENT</th><th>TYPE</th><th class="hide-sm">TIME</th></tr></thead><tbody>${rows.map(c =>
    `<tr data-text="${esc((c.customer + ' ' + c.message).toLowerCase())}"><td>${esc(c.customer)}</td><td class="msg">${esc(c.message)}</td><td>${typePill(c.type)}</td><td class="hide-sm">${fmtTime(c.created_at)}</td></tr>`).join('')}</tbody></table></div>`;
}
function ordersTable(rows) {
  if (!rows.length) return empty('No orders detected', 'Orders are created automatically from comments that match your order keywords.');
  const opts = cur => ['pending', 'confirmed', 'shipped', 'cancelled'].map(s => `<option value="${s}" ${s === cur ? 'selected' : ''}>${s}</option>`).join('');
  return `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>#</th><th>CUSTOMER</th><th>PRODUCT</th><th>QTY</th><th class="hide-sm">COMMENT</th><th>STATUS</th><th></th></tr></thead><tbody>${rows.map(o =>
    `<tr data-text="${esc((o.customer + ' ' + (o.product || '') + ' ' + o.comment).toLowerCase())}"><td>${o.id}</td><td>${esc(o.customer)}</td>
    <td>${o.product ? esc(o.product) + ' <span class="muted">' + esc(o.sku) + '</span>' : '<span class="muted">—</span>'}</td><td>${o.quantity}</td>
    <td class="msg hide-sm">${esc(o.comment)}</td>
    <td><select data-order-status="${o.id}">${opts(o.status)}</select></td>
    <td><button class="btn sm" data-reply="${o.id}" ${o.replied ? 'title="Already replied"' : ''}>${o.replied ? 'Replied ✓' : 'Send reply'}</button></td></tr>`).join('')}</tbody></table></div>`;
}
function customersTable(rows) {
  if (!rows.length) return empty('No customers yet', 'Customer records appear when people comment on your live videos.');
  return `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>NAME</th><th>COMMENTS</th><th>ORDERS</th><th class="hide-sm">SINCE</th></tr></thead><tbody>${rows.map(c =>
    `<tr data-text="${esc(c.name.toLowerCase())}"><td>${esc(c.name)}</td><td>${c.comments}</td><td>${c.orders}</td><td class="hide-sm">${fmtTime(c.created_at)}</td></tr>`).join('')}</tbody></table></div>`;
}
/* ---------- per-live filter (Comments / Orders / History) ---------- */
async function loadSessions() {
  state.sessions = await api('/api/live/sessions?limit=100');
  const active = state.sessions.find(s => s.status === 'live');
  if (state.sessionFilter === null) { // when the system opens: the live running now, otherwise "Non live" = clean view
    state.sessionFilter = active ? String(active.id) : 'none';
    state.filterAuto = true;
  } else if (state.filterAuto && state.sessionFilter === 'none' && active) { // a live started after opening
    state.sessionFilter = String(active.id);
  }
  if (state.sessionFilter !== 'all' && state.sessionFilter !== 'none'
      && !state.sessions.some(s => String(s.id) === state.sessionFilter)) state.sessionFilter = 'none'; // deleted live -> clean
  return state.sessions;
}
const sessionLabel = s => `${s.title || 'Video ' + s.video_id} · ${fmtTime(s.started_at)}${s.status === 'live' ? ' · LIVE' : ''}`;
function syncSessionSelect() {
  const el = $('#session-filter');
  if (!el) return;
  const sig = state.sessions.map(s => s.id + s.status + (s.title || '')).join();
  if (el.dataset.sig !== sig) {
    el.innerHTML = '<option value="none">Non live</option><option value="all">All lives</option>' + state.sessions.map(s => `<option value="${s.id}">${esc(sessionLabel(s))}</option>`).join('');
    el.dataset.sig = sig;
  }
  el.value = state.sessionFilter;
}
const isNonLive = () => state.sessionFilter === 'none';
const sessionQuery = () => state.sessionFilter && state.sessionFilter !== 'all' && !isNonLive() ? `session_id=${state.sessionFilter}` : '';
const nonLiveEmpty = () => empty('Non live · nothing to show', 'No live is being monitored. Choose a live (or All lives) from the list above to see its data.');
const sessionBar = extra => `<div class="form-row"><select id="session-filter" title="Choose a live session"></select>${extra || ''}</div>`;

function applySearch() {
  const q = $('#search').value.trim().toLowerCase();
  $$('[data-text]').forEach(el => { el.hidden = !!q && !el.dataset.text.includes(q); });
}
function chips(kind, options, current) {
  return `<div class="chips" ${state.filtersOpen ? '' : 'hidden'} id="chips-${kind}">${options.map(([v, l]) =>
    `<button class="chip ${v === current ? 'on' : ''}" data-chip="${kind}" data-value="${v}">${l}</button>`).join('')}</div>`;
}
const setHTML = (sel, html) => { const el = $(sel); if (el) el.innerHTML = html; };

/* ---------- pages ---------- */
const views = {
  overview: {
    shell: () => `<div class="metrics">
      <article class="metric"><div class="ico">◉</div><label>Comments received</label><strong id="m-comments">—</strong><small>Total tracked comments</small></article>
      <article class="metric"><div class="ico">◇</div><label>Live sessions</label><strong id="m-live">—</strong><small>Active monitored sessions</small></article>
      <article class="metric"><div class="ico">▣</div><label>Orders detected</label><strong id="m-orders">—</strong><small>Potential customer orders</small></article></div>
      <div class="feature-grid" id="features"></div>
      <h2 class="section-title">Comment activity · last 7 days</h2><div class="panel" id="activity"></div>
      <h2 class="section-title">Recent live activity</h2>
      <div class="activity"><div class="activity-head"><b>Latest comments</b><span>ACTIVITY FEED</span></div><div id="latest"></div></div>`,
    async refresh() {
      const [s, act, comments] = await Promise.all([api('/api/dashboard/summary'), api('/api/dashboard/activity'), api('/api/comments?limit=8')]);
      $('#m-comments').textContent = s.comments; $('#m-live').textContent = s.live_sessions; $('#m-orders').textContent = s.orders;
      const max = Math.max(1, s.orders, s.customers, s.comments, s.messages);
      const card = (name, desc, val, color) => `<article class="feature"><h3>${name}</h3><p>${desc}</p><strong>${val}</strong>
        <div class="ring dyn" style="--c:${color};--p:${Math.round(val / max * 100)}%"><span>${val}</span></div></article>`;
      setHTML('#features', card('Orders', 'Order activity from your live sessions', s.orders, '#c35a8c') + card('Customers', 'People who engaged with your Page', s.customers, '#b35bd0')
        + card('Comments', 'Comments received across sessions', s.comments, '#5689c6') + card('Messages', 'Private replies recorded by the system', s.messages, '#58c7b3'));
      const top = Math.max(1, ...act.map(a => a.count));
      setHTML('#activity', `<div class="bars7">${act.map(a => `<div>${a.count}<i style="height:${Math.round(a.count / top * 80)}%"></i>${esc(a.day)}</div>`).join('')}</div>`);
      setHTML('#latest', comments.length ? feed(comments) : empty('Nothing to show yet', connected() ? 'Start monitoring a live video to receive comments.' : 'Connect a Facebook Page to start receiving live comments.'));
    },
  },

  live: {
    shell() {
      const fb = state.fb;
      const start = !connected()
        ? `<div class="connect-card">${fbButton()}<div><p>Connect your Facebook Page to monitor live comments.</p><small>You will be redirected to Facebook to choose your Page.</small></div></div>`
        : `<div class="form-row">${pagePicker(fb.pages.filter(p => p.is_active))}
            <button class="btn" data-act="find-lives">Find live videos</button></div>
           <div id="live-found"></div>
           <div class="form-row"><input id="live-video" placeholder="Live video ID or Facebook video URL"><input id="live-title" placeholder="Title (optional)"><button class="btn primary" data-act="start-live">Start monitoring</button></div>`;
      return `<div class="panel"><div class="panel-head"><b>Start monitoring</b>${pill('LIVE')}</div>${start}</div>
        <div class="panel"><div class="panel-head"><b>Sessions</b><button class="btn sm" data-act="sync">Sync now</button></div><div id="sessions"></div></div>
        <div id="player"></div>
        <div class="panel"><div class="panel-head"><b>Live comments</b>${pill('AUTO-REFRESH', 'mute')}</div><div id="live-feed"></div></div>`;
    },
    async refresh() {
      const [sessions, comments] = await Promise.all([api('/api/live/sessions'), api('/api/comments?limit=50&live_only=true')]);
      setHTML('#sessions', sessions.length ? sessions.map(s => `<div class="sess-row">${avatar(s.page_pk, s.page_name, 32)}<div class="grow"><b>${esc(s.title || 'Video ' + s.video_id)}</b>
        <div class="muted">${esc(s.page_name)} · ${s.comments} comments</div></div>${s.status === 'live' ? pill('LIVE') + `<button class="btn sm danger" data-stop="${s.id}">Stop</button>` : pill('STOPPED', 'mute')}</div>`).join('')
        : empty('No live session running', 'Connect your Facebook Page and select a Live video to begin monitoring.'));
      // Player is rebuilt only when the active session changes, so the video is not reloaded every refresh.
      const active = sessions.find(s => s.status === 'live' && s.embed_url);
      const pid = active ? active.id : 0;
      if (state.playerId !== pid) {
        state.playerId = pid;
        setHTML('#player', active ? `<div class="panel"><div class="panel-head"><b>${esc(active.title || 'Live video')}</b>${pill('LIVE')}</div>
          <div class="player"><iframe src="${esc(active.embed_url)}" allow="autoplay; encrypted-media; picture-in-picture; fullscreen" allowfullscreen scrolling="no" frameborder="0"></iframe></div>
          <small class="muted">If the video does not play, the live must be Public. Facebook blocks embedding of non-public videos.</small></div>` : '');
      }
      setHTML('#live-feed', active ? feed(comments) : empty('No live session running', 'Live comments appear here while a session is monitored and are cleared when it stops.'));
      applySearch();
    },
  },

  comments: {
    shell: () => `${sessionBar()}${chips('comments', [['all', 'All'], ['order', 'Orders'], ['question', 'Questions'], ['other', 'Other']], state.commentFilter)}
      <div class="activity"><div class="activity-head"><b>Comments</b><span>LIVE DATA</span></div><div id="list"></div></div>`,
    async refresh() {
      await loadSessions(); syncSessionSelect();
      if (isNonLive()) { setHTML('#list', nonLiveEmpty()); return; }
      const f = (state.commentFilter === 'all' ? '' : `&type=${state.commentFilter}`) + (sessionQuery() ? '&' + sessionQuery() : '');
      setHTML('#list', commentsTable(await api(`/api/comments?limit=200${f}`)));
      applySearch();
    },
  },

  orders: {
    shell: () => `${sessionBar('<a class="btn" id="export-xlsx" href="/api/orders/export.xlsx" style="text-decoration:none">⭳ Export Excel</a>')}${chips('orders', [['all', 'All'], ['pending', 'Pending'], ['confirmed', 'Confirmed'], ['shipped', 'Shipped'], ['cancelled', 'Cancelled']], state.orderFilter)}
      <div class="activity"><div class="activity-head"><b>Orders</b><span>LIVE DATA</span></div><div id="list"></div></div>`,
    async refresh() {
      if (document.activeElement && document.activeElement.matches('[data-order-status]')) return; // don't steal an open dropdown
      await loadSessions(); syncSessionSelect();
      const xl = $('#export-xlsx');
      if (isNonLive()) { // nothing selected -> clean view, nothing to export
        xl.removeAttribute('href'); xl.setAttribute('aria-disabled', 'true');
        setHTML('#list', nonLiveEmpty()); return;
      }
      const qs = [state.orderFilter === 'all' ? '' : `status=${state.orderFilter}`, sessionQuery()].filter(Boolean).join('&');
      xl.removeAttribute('aria-disabled'); xl.href = '/api/orders/export.xlsx' + (qs ? '?' + qs : '');
      setHTML('#list', ordersTable(await api(`/api/orders?limit=300${qs ? '&' + qs : ''}`)));
      applySearch();
    },
  },

  history: {
    shell: () => `<div class="activity"><div class="activity-head"><b>Live history</b><span>PER LIVE</span></div><div id="list"></div></div>`,
    async refresh() {
      const rows = await loadSessions();
      setHTML('#list', !rows.length ? empty('No live sessions yet', 'Start monitoring a live video and it will be listed here.')
        : `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>LIVE</th><th class="hide-sm">STARTED</th><th class="hide-sm">ENDED</th><th>COMMENTS</th><th>ORDERS</th><th></th></tr></thead><tbody>${rows.map(s =>
          `<tr data-text="${esc(((s.title || '') + ' ' + s.video_id + ' ' + s.page_name).toLowerCase())}">
            <td><b>${esc(s.title || 'Video ' + s.video_id)}</b> ${s.status === 'live' ? pill('LIVE') : ''}<div class="muted">${esc(s.page_name)} · ${esc(s.video_id)}</div></td>
            <td class="hide-sm">${fmtTime(s.started_at)}</td><td class="hide-sm">${s.status === 'live' ? '—' : fmtTime(s.ended_at) || '—'}</td>
            <td>${s.comments}</td><td>${s.orders}</td>
            <td style="white-space:nowrap"><button class="btn sm" data-hist-comments="${s.id}">Comments</button>
              <button class="btn sm" data-hist-orders="${s.id}">Orders</button>
              <a class="btn sm" href="/api/orders/export.xlsx?session_id=${s.id}" style="text-decoration:none" title="Export Excel">Excel</a>
              ${s.status === 'live' ? '' : `<button class="btn sm danger" data-del-session="${s.id}">Delete</button>`}</td></tr>`).join('')}</tbody></table></div>`);
      applySearch();
    },
  },

  customers: {
    shell: () => `<div class="activity"><div class="activity-head"><b>Customers</b><span>LIVE DATA</span></div><div id="list"></div></div>`,
    async refresh() { setHTML('#list', customersTable(await api('/api/customers'))); applySearch(); },
  },

  settings: {
    shell: () => `<div class="panel" id="meta-panel"></div><div class="panel" id="fb-panel"></div><div class="panel" id="rules-panel"></div><div class="panel" id="products-panel"></div>`,
    async refresh() {
      await refreshStatus();
      const [cfg, products, meta] = await Promise.all([api('/api/settings'), api('/api/products'), api('/api/facebook/app-config')]);
      const fb = state.fb;
      let fbHtml;
      if (fb && fb.connected) {
        fbHtml = `<div class="panel-head"><b>Facebook connection</b>${pill('CONNECTED')}</div>
          <p class="muted" style="margin:0 0 8px">Signed in as <b style="color:#eee">${esc(fb.user_name || 'Facebook user')}</b>. Enabled Pages are used for live monitoring.</p>
          ${fb.pages.map(p => `<div class="page-row">${avatar(p.id, p.page_name, 32)}<div class="grow"><b>${esc(p.page_name)}</b> <span class="muted">ID ${esc(p.page_id)}</span></div>
            ${p.is_active ? pill('ACTIVE') : pill('OFF', 'mute')}<button class="btn sm" data-toggle-page="${p.id}">${p.is_active ? 'Disable' : 'Enable'}</button></div>`).join('')}
          <div class="form-row" style="margin-top:12px"><a class="btn" href="/api/facebook/login" data-fb-login style="text-decoration:none;flex:none">Reconnect / add Pages</a><button class="btn" data-act="check-perms">Check permissions</button><button class="btn danger" data-act="disconnect">Disconnect</button></div><div id="perm-result" class="muted"></div>`;
      } else {
        fbHtml = `<div class="panel-head"><b>Facebook connection</b>${pill('NOT CONNECTED', 'warn')}</div>
          <div class="connect-card">${fbButton()}<div><p>Connect your Facebook account and choose the Page you sell on.</p>
          <small>${fb && !fb.configured ? '⚠ Enter your Meta App ID and App Secret in the Meta App panel above first. ' : ''}OAuth redirect URI to whitelist in your Facebook app: <span class="code">${esc(fb ? fb.redirect_uri : '')}</span></small></div></div>`;
      }
      const metaReady = meta.app_id && meta.secret_set;
      // keep what the user is typing if this panel is drawn again
      const keepId = $('#meta-app-id') ? $('#meta-app-id').value : meta.app_id;
      setHTML('#meta-panel', `<div class="panel-head"><b>Meta App</b>${metaReady ? pill('SAVED') : pill('NOT SET', 'warn')}</div>
        <p class="muted" style="margin:0 0 4px">App ID and App Secret from <span class="code">developers.facebook.com</span> → your app → App settings → Basic. They are checked with Facebook before saving.</p>
        <label class="lbl">App ID</label><input class="full" id="meta-app-id" inputmode="numeric" autocomplete="off" spellcheck="false" placeholder="e.g. 1849656073125600" value="${esc(keepId)}">
        <label class="lbl">App Secret</label><input class="full" id="meta-app-secret" type="password" autocomplete="new-password" spellcheck="false" placeholder="${meta.secret_set ? '•••••••••••• saved — leave empty to keep it' : 'Paste your App Secret'}">
        <small class="muted" style="display:block;margin:10px 0 12px">Add this OAuth redirect URI in your Facebook app: <span class="code">${esc(meta.redirect_uri)}</span>${meta.source === '.env' && metaReady ? ' · currently read from backend/.env' : ''}</small>
        <button class="btn primary" data-act="save-meta">Save &amp; verify</button>`);
      setHTML('#fb-panel', fbHtml);
      setHTML('#rules-panel', `<div class="panel-head"><b>Order detection &amp; messaging</b></div>
        <label class="check"><input type="checkbox" id="s-detect" ${cfg.auto_detect ? 'checked' : ''}> Auto-detect orders from codes &amp; numbers (K01, A-12, 5, +2, #7) — no keywords needed</label>
        <label class="lbl">Extra order keywords (optional; one per line or comma-separated)</label><textarea id="s-keywords">${esc(cfg.order_keywords.join('\n'))}</textarea>
        <label class="lbl">Private reply template — use {name}, {qty}, {product}</label><textarea id="s-template">${esc(cfg.reply_template)}</textarea>
        <label class="check"><input type="checkbox" id="s-auto" ${cfg.auto_reply ? 'checked' : ''}> Automatically send a private reply only to customers who placed an order (questions are skipped)</label>
        <button class="btn primary" data-act="save-settings">Save settings</button>`);
      setHTML('#products-panel', `<div class="panel-head"><b>Products</b><span class="muted">Customers can include the SKU in a comment, e.g. “+2 A01”</span></div>
        <div class="form-row"><input id="p-sku" placeholder="SKU (A01)"><input id="p-name" placeholder="Product name"><input id="p-price" type="number" min="0" step="0.01" placeholder="Price"><button class="btn primary" data-act="add-product">Add product</button></div>
        ${products.length ? products.map(p => `<div class="prod-row"><span class="code">${esc(p.sku)}</span><div class="grow">${esc(p.name)}</div><span class="muted">$${p.price.toFixed(2)}</span><button class="btn sm danger" data-del-product="${p.id}">Remove</button></div>`).join('') : '<div class="empty-l">No products yet.</div>'}`);
    },
  },
};

/* ---------- navigation / rendering ---------- */
let renderToken = 0;
function render(key) {
  state.page = key;
  const token = ++renderToken;
  clearInterval(state.timer);
  state.playerId = null;
  setTitle(PAGES[key][0]);
  $('#subtitle').textContent = PAGES[key][1];
  $$('.nav').forEach(b => b.classList.toggle('active', b.dataset.page === key));
  $('#filter-btn').hidden = !(key === 'comments' || key === 'orders');
  $('#search').value = '';
  content.innerHTML = views[key].shell();
  const run = async () => {
    try { await views[key].refresh(); }
    catch (e) { if (token === renderToken) { console.error(e); const l = $('#list') || $('#latest'); if (l) l.innerHTML = empty('Could not load data', e.message); } }
  };
  run();
  if (POLLED.has(key)) state.timer = setInterval(() => { if (token === renderToken && !document.hidden) run(); }, 5000);
  refreshLiveBadge();
}
async function refreshLiveBadge() {
  try { const s = await api('/api/dashboard/summary'); $('#live-badge').style.display = s.live_sessions > 0 ? '' : 'none'; } catch { /* ignore */ }
}
const rerender = () => views[state.page].refresh().catch(e => toast(e.message, 'error'));

/* ---------- actions (event delegation) ---------- */
async function guarded(btn, fn) {
  if (btn) btn.disabled = true;
  try { await fn(); } catch (e) { toast(e.message, 'error'); } finally { if (btn) btn.disabled = false; }
}
content.addEventListener('click', e => {
  const t = e.target.closest('button, a');
  if (!t) return;
  if (t.getAttribute('aria-disabled') === 'true') { e.preventDefault(); return; }
  const act = t.dataset.act;

  if (t.dataset.chip) {
    const kind = t.dataset.chip;
    if (kind === 'comments') state.commentFilter = t.dataset.value; else state.orderFilter = t.dataset.value;
    $$(`[data-chip="${kind}"]`).forEach(c => c.classList.toggle('on', c === t));
    return rerender();
  }
  if (t.dataset.stop) return guarded(t, async () => { await api(`/api/live/${t.dataset.stop}/stop`, { method: 'POST' }); toast('Monitoring stopped'); await rerender(); refreshLiveBadge(); });
  if (t.dataset.reply) return guarded(t, async () => {
    const r = await api(`/api/orders/${t.dataset.reply}/reply`, { method: 'POST', body: {} });
    if (r.status === 'failed') toast('Reply failed: ' + (r.error || 'unknown error'), 'error');
    else toast(r.note || 'Private reply sent'); await rerender();
  });
  if (t.dataset.togglePage) return guarded(t, async () => { await api(`/api/pages/${t.dataset.togglePage}/toggle`, { method: 'POST' }); await rerender(); await refreshStatus(); });
  if (t.dataset.delProduct) return guarded(t, async () => { await api(`/api/products/${t.dataset.delProduct}`, { method: 'DELETE' }); await rerender(); });
  if (t.dataset.histComments) { state.sessionFilter = t.dataset.histComments; state.filterAuto = false; return render('comments'); }
  if (t.dataset.histOrders) { state.sessionFilter = t.dataset.histOrders; state.filterAuto = false; return render('orders'); }
  if (t.dataset.delSession) return guarded(t, async () => {
    const s = state.sessions.find(x => String(x.id) === t.dataset.delSession) || {};
    const ok = await askForm({
      title: 'Delete this live session?',
      message: 'All of its comments and orders will be permanently deleted. This cannot be undone.',
      details: [['Live', s.title || (s.video_id ? 'Video ' + s.video_id : '—')], ['Page', s.page_name || '—'], ['Comments', s.comments ?? 0], ['Orders', s.orders ?? 0]],
      confirmText: 'Delete', danger: true });
    if (!ok) return;
    await api(`/api/live/${t.dataset.delSession}`, { method: 'DELETE' }); toast('Session deleted'); await rerender();
  });
  if (t.dataset.useVideo) { $('#live-video').value = t.dataset.useVideo; $('#live-title').value = t.dataset.title || ''; return; }

  switch (act) {
    case 'find-lives': return guarded(t, async () => {
      const list = await api(`/api/pages/${$('#live-page').value}/live-videos`);
      setHTML('#live-found', list.length ? `<div class="chips">${list.map(v => `<button class="chip" data-use-video="${esc(v.id)}" data-title="${esc(v.title || '')}">${esc(v.title || v.id)} · ${esc(v.status || '')}</button>`).join('')}</div>` : '<p class="muted">No live videos found on this Page. You can paste a video ID or URL below.</p>');
    });
    case 'start-live': return guarded(t, async () => {
      if (!$('#live-page').value) throw new Error('Enable a Facebook Page in Settings first.');
      const r = await api('/api/live/start', { method: 'POST', body: { page_id: Number($('#live-page').value), video_id: $('#live-video').value, title: $('#live-title').value || null } });
      if (r.warning) toast('Started, but the first sync failed: ' + r.warning, 'error'); else toast(`Monitoring started · ${r.new_comments} comments imported`);
      await rerender(); refreshLiveBadge();
    });
    case 'sync': return guarded(t, async () => {
      const r = await api('/api/live/sync', { method: 'POST' });
      if (r.errors.length) toast(r.errors[0], 'error'); else toast(`${r.new_comments} new comment(s)`);
      await rerender();
    });
    case 'save-settings': return guarded(t, async () => {
      await api('/api/settings', { method: 'PUT', body: { order_keywords: $('#s-keywords').value, reply_template: $('#s-template').value, auto_reply: $('#s-auto').checked, auto_detect: $('#s-detect').checked } });
      toast('Settings saved');
    });
    case 'save-meta': return guarded(t, async () => {
      const r = await api('/api/facebook/app-config', { method: 'PUT', body: { app_id: $('#meta-app-id').value, app_secret: $('#meta-app-secret').value } });
      toast(`Verified with Facebook${r.app_name ? ' · ' + r.app_name : ''} — saved`);
      if (r.reconnect_required) toast('App changed: click Reconnect to log in with the new app.', 'error');
      await refreshStatus(); await rerender();
    });
    case 'add-product': return guarded(t, async () => {
      await api('/api/products', { method: 'POST', body: { sku: $('#p-sku').value, name: $('#p-name').value, price: Number($('#p-price').value) || 0 } });
      toast('Product saved'); await rerender();
    });
    case 'check-perms': return guarded(t, async () => {
      const r = await api('/api/facebook/permissions');
      setHTML('#perm-result', `<p>Page <b>${esc(r.page)}</b> token has: <span class="code">${esc(r.granted.join(', ') || 'none')}</span></p>` +
        (r.missing.length ? `<p style="color:#ff8f8f">Missing: ${esc(r.missing.join(', '))}. Add them to META_SCOPES, enable them in your Facebook app use case, then Disconnect and Connect again.</p>` : '<p style="color:#6fe0bc">All permissions needed to read comments are granted.</p>'));
    });
    case 'disconnect': return guarded(t, async () => {
      const ok = await askForm({ title: 'Disconnect Facebook?', message: 'Live monitoring will stop. You can reconnect at any time.', confirmText: 'Disconnect', danger: true });
      if (!ok) return;
      await api('/api/facebook/disconnect', { method: 'POST' });
      toast('Facebook disconnected'); await rerender(); refreshLiveBadge();
    });
  }
});
content.addEventListener('change', async e => {
  if (e.target.id === 'session-filter') { state.sessionFilter = e.target.value; state.filterAuto = false; return rerender(); }
  const sel = e.target.closest('[data-order-status]');
  if (!sel) return;
  try { await api(`/api/orders/${sel.dataset.orderStatus}`, { method: 'PATCH', body: { status: sel.value } }); toast('Order updated'); }
  catch (err) { toast(err.message, 'error'); }
  rerender();
});
$('#search').addEventListener('input', applySearch);
$('#filter-btn').addEventListener('click', () => {
  state.filtersOpen = !state.filtersOpen;
  $$('.chips').forEach(c => { c.hidden = !state.filtersOpen; });
});
$$('.nav').forEach(b => b.addEventListener('click', () => render(b.dataset.page)));

/* ---------- boot ---------- */
(async function boot() {
  $('#today').textContent = new Date().toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }).toUpperCase();
  await refreshStatus();
  const params = new URLSearchParams(location.search);
  const result = params.get('fb');
  let start = 'overview';
  if (result) {
    toast(params.get('msg') || (result === 'connected' ? 'Facebook connected' : 'Facebook connection failed'), result === 'connected' ? 'ok' : 'error');
    history.replaceState(null, '', '/');
    start = result === 'connected' ? 'live' : 'settings';
  }
  render(start);
})();
