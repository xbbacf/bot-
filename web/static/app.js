/* QQ Bot 控制台：原生 fetch + SSE，无构建链 */
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ts = t => t ? new Date(t * 1000).toLocaleTimeString('zh-CN', {hour12:false}) : '-';
let me = null, es = null;

function toast(msg) {
  const el = $('#toast'); el.textContent = msg; el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), 2600);
}
async function api(path, opt = {}) {
  const o = {credentials:'same-origin', ...opt};
  o.headers = {'Content-Type':'application/json', ...(opt.headers || {})};
  if (o.body && typeof o.body !== 'string') o.body = JSON.stringify(o.body);
  const r = await fetch('/admin/api' + path, o);
  let d; try { d = await r.json(); } catch { d = {error:'非 JSON 响应'}; }
  if (!r.ok) throw new Error(d.detail || d.error || ('HTTP ' + r.status));
  return d;
}
const WRITE = () => ({'X-Requested-With':'XMLHttpRequest'});

function table(el, cols, rows, empty = '暂无数据') {
  if (!rows || !rows.length) { el.innerHTML = `<div class="empty">${empty}</div>`; return; }
  el.innerHTML = '<table><thead><tr>' + cols.map(c => `<th>${esc(c[0])}</th>`).join('') +
    '</tr></thead><tbody>' + rows.map(row => '<tr>' +
      cols.map(c => `<td class="${c[2] || ''}">${c[1](row)}</td>`).join('') + '</tr>').join('') +
    '</tbody></table>';
}

function badges() {
  const b = [];
  b.push(`<span class="pill ${me?.redis ? 'on' : 'off'}">Redis ${me?.redis ? '已启用' : '未启用'}</span>`);
  b.push(`<span class="pill ${me?.write_enabled ? 'on' : 'off'}">${me?.write_enabled ? '可写' : '只读'}</span>`);
  b.push('<span class="pill">Webhook</span>');
  $('#badges').innerHTML = b.join('');
}
function showMain(on) {
  $('#main').classList.toggle('hidden', !on);
  $('#login').classList.toggle('hidden', on);
  $('#logout').classList.toggle('hidden', !on);
}

async function boot() {
  try { me = await api('/auth/me'); } catch { me = {authenticated:false}; }
  badges();
  if (!me.authenticated) { showMain(false); return; }
  showMain(true);
  await Promise.all([loadOverview(), loadEvents(), loadDeliveries(), loadSessions(),
                     loadAudit(), loadConfig()]);
  startSSE();
}

async function loadOverview() {
  try {
    const d = await api('/overview'), t = d.totals;
    const cards = [
      ['事件总数', t.events], ['投递成功', t.deliveries_ok],
      ['投递失败', t.deliveries_fail], ['状态未知', t.delivery_unknown],
      ['活跃会话', d.session_count], ['网站写操作', t.admin_writes],
    ];
    $('#stats').innerHTML = cards.map(([l,n]) =>
      `<div class="stat"><div class="n">${n ?? 0}</div><div class="l">${esc(l)}</div></div>`).join('')
      + `<div class="stat"><div class="n" style="font-size:14px">${d.sandbox ? '沙箱' : '正式'}</div>
         <div class="l">${esc(d.webhook_path)} · ACK ${d.background_ack ? '后台' : '同步'}</div></div>`;
    const kv = o => Object.entries(o || {}).length
      ? Object.entries(o).map(([k,v]) => `<div><span>${esc(k)}</span><span>${v}</span></div>`).join('')
      : '<div class="empty">暂无</div>';
    $('#byType').innerHTML = kv(d.by_type); $('#byErr').innerHTML = kv(d.by_error);
  } catch(e) { toast('概览加载失败：' + e.message); }
}

async function loadEvents() {
  const type = $('#evType').value.trim();
  try {
    const d = await api('/events?limit=60' + (type ? '&type=' + encodeURIComponent(type) : ''));
    table($('#eventsTable'), [
      ['时间', r => ts(r.ts)], ['类型', r => `<span class="tag">${esc(r.type)}</span>`],
      ['用户', r => esc(r.user || '-')], ['群', r => esc(r.group || '-')],
      ['内容', r => esc(r.content || '-'), 'wrap'],
      ['按钮', r => esc(r.button_data || '-'), 'wrap'],
    ], d.items);
  } catch(e) { toast(e.message); }
}

async function loadDeliveries() {
  const u = $('#onlyUnknown').checked ? '&unknown=true' : '';
  try {
    const d = await api('/deliveries?limit=60' + u);
    table($('#deliveriesTable'), [
      ['时间', r => ts(r.ts)], ['场景', r => esc(r.kind)], ['目标', r => esc(r.target)],
      ['模式', r => esc(r.mode)],
      ['结果', r => `<span class="tag ${r.ok?'ok':(r.delivery_unknown?'warn':'bad')}">${
        r.ok ? '成功' : (r.delivery_unknown ? '未知' : '失败')}</span>`],
      ['code', r => esc(r.code ?? '-')], ['原因', r => esc(r.reason || r.preview || '-'), 'wrap'],
    ], d.items);
  } catch(e) { toast(e.message); }
}

async function loadSessions() {
  try {
    const d = await api('/sessions?limit=60');
    table($('#sessionsTable'), [
      ['会话', r => esc(r.key)], ['屏', r => esc(r.screen)], ['状态', r => esc(r.state)],
      ['版本', r => r.version], ['TTL', r => (r.ttl ?? 0) + 's'],
      ['操作', r => `<button class="ghost" data-ref="${esc(r.ref)}" style="padding:3px 9px">清空</button>`],
    ], d.items);
    $('#sessionsTable').querySelectorAll('[data-ref]').forEach(btn => {
      btn.onclick = async () => {
        if (!confirm('确认清空该会话状态？用户下次触发会回到主菜单。')) return;
        try {
          const r = await api('/sessions/' + btn.dataset.ref, {method:'DELETE', headers:WRITE()});
          toast(r.ok ? '已清空' : '会话已不存在');
          loadSessions(); loadOverview();
        } catch(e) { toast('清空失败：' + e.message); }
      };
    });
  } catch(e) { toast(e.message); }
}

async function loadAudit() {
  try {
    const d = await api('/audit?limit=60');
    table($('#auditTable'), [
      ['时间', r => ts(r.ts)], ['操作者', r => esc(r.actor)], ['动作', r => esc(r.action)],
      ['参数', r => esc(JSON.stringify(r.params)), 'wrap'],
      ['结果', r => `<span class="tag ${r.ok?'ok':'bad'}">${esc(r.result)}</span>`, 'wrap'],
    ], d.items);
  } catch(e) { toast(e.message); }
}

async function loadConfig() {
  try {
    $('#configBox').textContent = JSON.stringify(await api('/config'), null, 2);
    $('#screensBox').textContent = JSON.stringify(await api('/screens'), null, 2);
  } catch(e) { toast(e.message); }
}

function startSSE() {
  if (es) es.close();
  es = new EventSource('/admin/api/stream');
  es.onopen = () => $('#sseState').textContent = '已连接';
  es.onerror = () => $('#sseState').textContent = '重连中…';
  es.onmessage = e => {
    let m; try { m = JSON.parse(e.data); } catch { return; }
    const box = $('#liveLog');
    const line = document.createElement('div');
    line.innerHTML = `<span class="t">${ts(Date.now()/1000)}</span>` +
      `<span class="tag">${esc(m.kind)}</span> ` + esc(JSON.stringify(m.data));
    box.prepend(line);
    while (box.children.length > 200) box.lastChild.remove();
    if (m.kind === 'delivery') { loadDeliveries(); loadOverview(); }
    if (m.kind === 'audit') loadAudit();
  };
}

// ---------- 事件绑定 ----------
$('#loginBtn').onclick = async () => {
  $('#loginErr').textContent = '';
  try {
    await api('/auth/login', {method:'POST', body:{password:$('#password').value}});
    $('#password').value = ''; await boot();
  } catch(e) { $('#loginErr').textContent = e.message; }
};
$('#password').onkeydown = e => { if (e.key === 'Enter') $('#loginBtn').click(); };
$('#logout').onclick = async () => {
  await api('/auth/logout', {method:'POST'}); if (es) es.close(); es = null;
  me = {authenticated:false}; showMain(false); toast('已登出');
};
$('#tabs').onclick = e => {
  const b = e.target.closest('button[data-tab]'); if (!b) return;
  document.querySelectorAll('#tabs button').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.tab').forEach(x =>
    x.classList.toggle('active', x.id === 'tab-' + b.dataset.tab));
  const t = b.dataset.tab;
  if (t === 'events') loadEvents();
  if (t === 'deliveries') loadDeliveries();
  if (t === 'sessions') loadSessions();
  if (t === 'audit') loadAudit();
  if (t === 'config') loadConfig();
  if (t === 'overview') loadOverview();
};
$('#evReload').onclick = loadEvents;
$('#evType').onkeydown = e => { if (e.key === 'Enter') loadEvents(); };
$('#onlyUnknown').onchange = loadDeliveries;
async function doSend(dry) {
  const body = {
    kind: $('#sKind').value, target: $('#sTarget').value.trim(),
    mode: $('#sMode').value, text: $('#sText').value,
    reason: $('#sReason').value.trim(), dry_run: dry,
  };
  $('#sResult').textContent = '请求中…';
  try {
    const r = await api('/messages', {method:'POST', headers:WRITE(), body});
    $('#sResult').textContent = JSON.stringify(r, null, 2);
    toast(dry ? '预演完成，未发送' : (r.ok ? '已提交发送' : '发送失败：' + (r.reason || r.code)));
    if (!dry) { loadDeliveries(); loadAudit(); loadOverview(); }
    else loadAudit();
  } catch(e) { $('#sResult').textContent = '错误：' + e.message; toast(e.message); }
}
$('#sDry').onclick = () => doSend(true);
$('#sSend').onclick = () => doSend(false);

// 定时刷新概览
setInterval(() => { if (me?.authenticated) loadOverview(); }, 30000);
boot();
