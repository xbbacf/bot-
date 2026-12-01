/* 海边控制台 · 前端逻辑
   视觉与组件用 Tabler（Bootstrap 5）的类名，数据全部来自 /admin/api。 */
(() => {
  "use strict";

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const TITLES = {
    overview: "概览", seaside: "海边数据", live: "实时流", events: "事件",
    deliveries: "投递", send: "发消息", audit: "审计", config: "配置",
  };
  const state = {
    page: "overview", me: null, overview: null,
    livePaused: false, liveFilter: "all", es: null, sendKind: "c2c",
  };

  // ---------- 基础 ----------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (n) => (n ?? 0).toLocaleString("zh-CN");
  const hhmmss = (ts) => (ts ? new Date(ts * 1000).toTimeString().slice(0, 8) : "--:--:--");
  const mask = (id) => {
    const s = String(id || "");
    return s.length > 10 ? s.slice(0, 4) + "…" + s.slice(-4) : s;
  };

  let toastTimer = null;
  function toast(msg, bad = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast-msg show" + (bad ? " bad" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "toast-msg"; }, 2600);
  }

  async function api(path, opts = {}) {
    const r = await fetch("/admin/api" + path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    if (r.status === 401) { showLogin(); throw new Error("未登录"); }
    let body = {};
    try { body = await r.json(); } catch { /* 空响应 */ }
    if (!r.ok) throw new Error(body.detail || ("HTTP " + r.status));
    return body;
  }

  // ---------- 登录 ----------
  function showLogin() {
    $("#app").classList.add("hidden");
    $("#login").classList.remove("hidden");
    if (state.es) { state.es.close(); state.es = null; }
    setTimeout(() => $("#password").focus(), 50);
  }
  function showApp(me) {
    state.me = me;
    $("#login").classList.add("hidden");
    $("#app").classList.remove("hidden");
    $("#who").textContent = me.actor ? "已登录 · " + me.actor : "已登录";
    renderChips();
    route();
    connectStream();
  }

  $("#loginForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#loginErr").textContent = "";
    try {
      await api("/auth/login", {
        method: "POST",
        body: JSON.stringify({ password: $("#password").value }),
      });
      const me = await api("/auth/me");
      $("#password").value = "";
      showApp(me);
      toast("登录成功");
    } catch (err) {
      $("#loginErr").textContent = err.message || "登录失败";
    }
  });

  $("#logout").addEventListener("click", async () => {
    try { await api("/auth/logout", { method: "POST" }); } catch { /* 忽略 */ }
    showLogin();
  });

  // ---------- 明暗 ----------
  function applyMode(m) {
    const mode = m === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-bs-theme", mode);
    try { localStorage.setItem("sea-mode", mode); } catch { /* 隐私模式 */ }
    $("#mode").textContent = mode === "dark" ? "☀" : "◐";
    $("#mode").title = mode === "dark" ? "切到浅色" : "切到深色";
  }
  $("#mode").addEventListener("click", () =>
    applyMode(document.documentElement.getAttribute("data-bs-theme") === "dark" ? "light" : "dark"));

  // ---------- 顶栏徽标 ----------
  function renderChips() {
    const me = state.me || {};
    const chips = [];
    chips.push(`<span class="badge ${me.redis ? "bg-green-lt" : "bg-yellow-lt"}">Redis ${me.redis ? "已连接" : "未启用"}</span>`);
    chips.push(`<span class="badge ${me.write_enabled ? "bg-yellow-lt" : "bg-secondary-lt"}">写操作 ${me.write_enabled ? "开启" : "只读"}</span>`);
    if (state.overview) {
      chips.push(`<span class="badge ${state.overview.sandbox ? "bg-yellow-lt" : "bg-green-lt"}">${state.overview.sandbox ? "沙箱" : "正式"}</span>`);
      chips.push('<span class="badge bg-blue-lt">Webhook</span>');
    }
    $("#chips").innerHTML = chips.join("");
  }

  // ---------- 路由 ----------
  function closeSide() {
    document.body.classList.remove("nav-open");
    $("#scrim").classList.remove("on");
  }
  function openSide() {
    document.body.classList.add("nav-open");
    $("#scrim").classList.add("on");
  }
  $("#burger").addEventListener("click", (e) => {
    e.preventDefault();
    document.body.classList.contains("nav-open") ? closeSide() : openSide();
  });
  // 手机顶栏汉堡：抽屉本身在屏幕外，没有它手机上打不开菜单
  $("#burgerM").addEventListener("click", (e) => {
    e.preventDefault();
    document.body.classList.contains("nav-open") ? closeSide() : openSide();
  });
  $("#scrim").addEventListener("click", closeSide);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSide(); });

  function route() {
    const hash = (location.hash || "#overview").slice(1);
    const page = TITLES[hash] ? hash : "overview";
    state.page = page;
    $("#pageTitle").textContent = TITLES[page];
    $$(".tab-page").forEach((p) => p.classList.toggle("on", p.dataset.page === page));
    $$("#nav .nav-item").forEach((li) => {
      const a = li.querySelector("a");
      li.classList.toggle("active", a && a.dataset.page === page);
    });
    closeSide();
    stopOverviewTimer();
    clearPageErr();
    if (page === "overview") ovTimer = setInterval(() => loadOverview(true), 30000);
    const loader = ({
      overview: loadOverview, seaside: loadSeaside, live: () => {},
      events: loadEvents, deliveries: loadDeliveries, send: prepareSend,
      audit: loadAudit, config: loadConfig,
    }[page] || (() => {}));
    // 页面数据加载失败时给出可见提示，避免出现一片空白
    try { Promise.resolve(loader()).catch((err) => showPageErr(err)); }
    catch (err) { showPageErr(err); }
  }
  function showPageErr(err) {
    const el = $("#pageErr");
    if (!el) return;
    el.textContent = "这一页的数据没取回来：" + (err && err.message ? err.message : err) +
      "　（可能是登录过期或服务端异常，刷新或重新登录）";
    el.classList.remove("d-none");
  }
  function clearPageErr() {
    const el = $("#pageErr");
    if (el) { el.classList.add("d-none"); el.textContent = ""; }
  }
  window.addEventListener("hashchange", route);
  $$("#nav a").forEach((a) => a.addEventListener("click", closeSide));

  // ---------- 小组件 ----------
  const TONE = { good: "text-green", warn: "text-yellow", bad: "text-red", accent: "text-blue" };
  function metric(k, v, c, tone = "") {
    return `<div class="col-6 col-xl-3">
      <div class="card"><div class="card-body">
        <div class="text-secondary mb-1">${esc(k)}</div>
        <div class="h1 mb-0 ${TONE[tone] || ""}">${esc(v)}</div>
        <div class="text-secondary small">${esc(c || "")}</div>
      </div></div></div>`;
  }
  function bars(el, obj, emptyText) {
    const entries = Object.entries(obj || {}).filter(([, v]) => v != null);
    if (!entries.length) { el.innerHTML = `<div class="empty">${esc(emptyText)}</div>`; return; }
    const max = Math.max(1, ...entries.map(([, v]) => Number(v) || 0));
    el.innerHTML = entries.map(([k, v]) => {
      const n = Number(v) || 0;
      return `<div class="bar"><span class="name" title="${esc(k)}">${esc(k)}</span>
        <span class="track"><span class="fill" style="width:${Math.max(2, (n / max) * 100)}%"></span></span>
        <span class="num">${num(n)}</span></div>`;
    }).join("");
  }
  function kv(rows) {
    return rows.map(([k, v]) =>
      `<div class="row"><span class="k">${esc(k)}</span><span class="v">${esc(v ?? "—")}</span></div>`).join("");
  }

  // ---------- 概览 ----------
  let ovTimer = null;
  function stopOverviewTimer() { if (ovTimer) { clearInterval(ovTimer); ovTimer = null; } }

  async function loadOverview() {
    try {
      const [ov, ev, ft] = await Promise.all([
        api("/overview"), api("/events?limit=8"), api("/features"),
      ]);
      state.overview = ov;
      const t = ov.totals || {}, lat = ov.latency || {}, tr = ov.traffic || [];
      const sent = (t.deliveries_ok || 0) + (t.deliveries_fail || 0);
      const okRate = sent ? (t.deliveries_ok / sent) * 100 : 100;
      const msgs = tr.reduce((a, [, n]) => a + n, 0);
      const latTone = (v) => (v == null ? "" : v <= 200 ? "good" : v <= 800 ? "warn" : "bad");
      const latTxt = (v) => (v == null ? "—" : v >= 3000 ? ">3s" : v + " ms");

      $("#ovMetrics").innerHTML = [
        metric("近 30 分钟事件", num(msgs), "每分钟约 " + (msgs / 30).toFixed(1) + " 条", "accent"),
        metric("投递成功率", okRate.toFixed(1) + "%", (t.deliveries_ok || 0) + " 成功 / " + sent + " 次",
               okRate >= 99 ? "good" : okRate >= 95 ? "warn" : "bad"),
        metric("P50 延迟", latTxt(lat.p50), "一半的回复快于此", latTone(lat.p50)),
        metric("P95 延迟", latTxt(lat.p95), "长尾体验看这个", latTone(lat.p95)),
        metric("错误率", (ov.error_rate ?? 0) + "%", "失败 / 全部投递",
               (ov.error_rate || 0) <= 1 ? "good" : (ov.error_rate || 0) <= 5 ? "warn" : "bad"),
        metric("未知送达", num(t.delivery_unknown), "超时等不确定结果", t.delivery_unknown ? "warn" : ""),
        metric("每天事件总量", num(t.events), "累计收到", ""),
        metric("延迟样本", num(lat.n), "用于算分位数", ""),
      ].join("");

      renderSpark(tr);
      $("#ovTrafficSum").textContent = msgs + " 条";
      bars($("#ovTypes"), ov.by_type, "还没有事件");
      const f = {};
      (ft.items || []).forEach((x) => { f[x.name] = x.n; });
      bars($("#ovFeatures"), f, "还没有可统计的指令");
      bars($("#ovErrors"), ov.by_error, "没有错误，很稳");
      $("#ovHealth").innerHTML = kv([
        ["运行模式", ov.mode],
        ["Webhook 路径", ov.webhook_path],
        ["后台 ACK", ov.background_ack ? "开启" : "关闭"],
        ["Redis", ov.redis ? "已连接" : "未启用"],
        ["沙箱", ov.sandbox ? "是" : "否"],
        ["健康检查", ov.health && ov.health.ok ? "ok" : "异常"],
      ]);
      $("#ovRecent").innerHTML = ev.items.length
        ? ev.items.map((x) => feedItem(x.ts, x.type || "EVENT", x.content || x.msg_id || "", "ev")).join("")
        : '<div class="empty p-3">还没有事件</div>';
      renderChips();
    } catch (e) { toast(e.message, true); }
  }

  function renderSpark(traffic) {
    const el = $("#ovTraffic");
    if (!traffic.length) { el.innerHTML = '<div class="empty">还没有流量</div>'; return; }
    const max = Math.max(1, ...traffic.map(([, n]) => n));
    el.innerHTML = traffic.map(([, n]) => {
      const h = Math.max(2, Math.round((n / max) * 100));
      return `<span class="bar"><span class="col ${n ? "" : "zero"}" style="height:${h}%" title="${n} 条"></span></span>`;
    }).join("");
    const first = new Date(traffic[0][0] * 1000).toTimeString().slice(0, 5);
    const last = new Date(traffic[traffic.length - 1][0] * 1000).toTimeString().slice(0, 5);
    $("#ovTrafficAxis").innerHTML = `<span>${first}</span><span>${last}</span>`;
  }

  // ---------- 海边数据 ----------
  async function loadSeaside() {
    try {
      const s = await api("/seaside");
      if (!s.ok) {
        $("#seaMetrics").innerHTML = metric("海边数据库", "未就绪", s.reason || "", "warn");
        $("#seaBottles").innerHTML = `<div class="empty">${esc(s.reason || "读取失败")}</div>`;
        $("#seaRel").innerHTML = "";
        $("#seaState").innerHTML = "";
        return;
      }
      $("#seaMetrics").innerHTML = [
        metric("名片", num(s.accounts), "注册过的平台 ID", "accent"),
        metric("瓶子", num(s.bottles.total), "投出去的全部", ""),
        metric("活跃牵绊", num(s.bonds.active), "已成立", "good"),
        metric("待回音", num(s.echoes_unread), "别人回了还没看", s.echoes_unread ? "warn" : ""),
      ].join("");
      bars($("#seaBottles"), {
        "在海里": s.bottles.floating, "等潮": s.bottles.waiting,
        "封着": s.bottles.sealed, "已海葬": s.bottles.buried,
      }, "还没有瓶子");
      $("#seaRel").innerHTML = kv([
        ["今天来过", s.active_today],
        ["牵绊 · 待同意", s.bonds.pending],
        ["牵绊 · 解除中", s.bonds.dissolving],
        ["墙上/祝愿", s.walls],
        ["胶囊待开启", s.capsules_pending],
        ["灯塔（今日）", s.lamps_today],
        ["待领事件", s.inbox_pending],
      ]);
      const st = s.state || {};
      $("#seaState").innerHTML = kv([
        ["海况", st.line || "—"],
        ["月相", st.moon || "—"],
        ["雾夜", st.deep_night ? "是" : "否"],
        ["下一次潮", st.next_tide
          ? new Date(st.next_tide * 1000).toLocaleString("zh-CN", { hour12: false }) : "—"],
      ]);
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 事件 ----------
  async function loadEvents() {
    const type = $("#evType").value.trim();
    try {
      const r = await api("/events?reveal=1&limit=100" + (type ? "&type=" + encodeURIComponent(type) : ""));
      $("#eventsTable").innerHTML = r.items.length
        ? r.items.map((x) => eventRow(x)).join("")
        : '<tr><td colspan="3" class="text-secondary">没有匹配的事件</td></tr>';
      $$("#eventsTable .row-click").forEach((row) => {
        row.addEventListener("click", () => {
          const next = row.nextElementSibling;
          if (next && next.classList.contains("detail")) { next.remove(); return; }
          const data = JSON.parse(row.dataset.json || "{}");
          const tr = document.createElement("tr");
          tr.className = "detail";
          tr.innerHTML = `<td colspan="3"><pre>${esc(JSON.stringify(data, null, 2))}</pre></td>`;
          row.after(tr);
        });
      });
      $$("#eventsTable .u[data-full]").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.stopPropagation();
          const full = el.dataset.full;
          el.textContent = el.textContent === full ? mask(full) : (full || "—");
        });
      });
    } catch (e) { toast(e.message, true); }
  }
  function eventRow(x) {
    const brief = [x.content, x.button_data].filter(Boolean).join(" · ");
    const ids = [x.event_id ? "event " + x.event_id : "",
                 x.msg_id ? "msg " + x.msg_id : ""].filter(Boolean).join("  ");
    return `<tr class="row-click" data-json='${esc(JSON.stringify(x))}'>
      <td class="text-secondary small">${hhmmss(x.ts)}</td>
      <td>${esc(x.type)}</td>
      <td>
        <span class="u" data-full="${esc(x.user_full || x.user || "")}"
              title="点一下显示完整 ID">${esc(x.user || "—")}</span>
        ${brief ? " · " + esc(brief) : ""}
        ${ids ? `<div class="ids">${esc(ids)}</div>` : ""}
      </td></tr>`;
  }

  // ---------- 投递 ----------
  async function loadDeliveries() {
    const unk = $("#dvUnknown").checked;
    try {
      const r = await api("/deliveries?reveal=1&limit=100" + (unk ? "&unknown=true" : ""));
      $("#deliveriesTable").innerHTML = r.items.length
        ? r.items.map((d) => `<tr>
            <td class="text-secondary small">${hhmmss(d.ts)}</td>
            <td><span class="badge ${d.ok ? "bg-green-lt" : "bg-red-lt"}">${d.ok ? "ok" : "fail"}</span>
              ${d.code ? `<span class="text-secondary small ms-1">${esc(d.code)}</span>` : ""}</td>
            <td>${esc(d.kind)}
              <span class="u" data-full="${esc(d.target_full || d.target || "")}"
                    title="点一下显示完整 ID">${esc(d.target || "")}</span>
              <span class="text-secondary">${esc(d.preview || d.reason || "")}</span></td>
          </tr>`).join("")
        : '<tr><td colspan="3" class="text-secondary">还没有投递记录</td></tr>';
      $$("#deliveriesTable .u[data-full]").forEach((el) => {
        el.addEventListener("click", () => {
          const full = el.dataset.full;
          el.textContent = el.textContent === full ? mask(full) : (full || "—");
        });
      });
    } catch (e) { toast(e.message, true); }
  }
  $("#dvUnknown").addEventListener("change", loadDeliveries);

  // ---------- 审计 ----------
  async function loadAudit() {
    try {
      const r = await api("/audit?limit=100");
      $("#auditTable").innerHTML = r.items.length
        ? r.items.map((a) => `<tr>
            <td class="text-secondary small">${hhmmss(a.ts)}</td>
            <td><span class="badge ${a.ok ? "bg-blue-lt" : "bg-red-lt"}">${esc(a.action)}</span></td>
            <td>${esc(a.actor || "—")} <span class="text-secondary">${esc(a.result || "")}</span></td>
          </tr>`).join("")
        : '<tr><td colspan="3" class="text-secondary">还没有审计记录</td></tr>';
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 配置 ----------
  async function loadConfig() {
    try {
      const c = await api("/config");
      $("#cfgMain").innerHTML = kv([
        ["运行模式", c.mode], ["沙箱", c.sandbox ? "是" : "否"],
        ["API 地址", c.api_base], ["Webhook 路径", c.webhook_path],
        ["验签", c.verify_webhook ? "开启" : "关闭"],
        ["后台 ACK", c.webhook_background ? "开启" : "关闭"],
        ["签名容差", c.signature_tolerance + " 秒"],
        ["Redis", c.redis_enabled ? "启用" : "未启用"],
        ["写操作", c.write_enabled ? "开启" : "只读"],
      ]);
      const l = c.limits || {};
      $("#cfgLimits").innerHTML = kv([
        ["机器人全局 QPM", l.bot_qpm], ["单目标 QPM", l.target_qpm],
        ["单事件最大回复", l.max_reply_per_event], ["会话 TTL", l.session_ttl + " 秒"],
        ["日志条数", c.log_size],
      ]);
      $("#cfgNote").textContent = c.note || "";
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 发消息 ----------
  function prepareSend() {
    const w = !!(state.me && state.me.write_enabled);
    $("#sendGate").textContent = w ? "写操作开启" : "写操作关闭（只读）";
    $("#sendGate").className = "badge " + (w ? "bg-yellow-lt" : "bg-secondary-lt");
    $("#sendGo").disabled = !w;
    $("#sendDry").disabled = !w;
  }
  $$("#sendKind button").forEach((b) => b.addEventListener("click", () => {
    state.sendKind = b.dataset.k;
    $$("#sendKind button").forEach((x) => x.classList.toggle("active", x === b));
    $("#sendMode").value = "active";
  }));

  async function doSend(dry) {
    const payload = {
      kind: state.sendKind,
      target: $("#sendTarget").value.trim(),
      text: $("#sendText").value,
      mode: $("#sendMode").value,
      reason: $("#sendReason").value.trim(),
      dry_run: !!dry,
    };
    $("#sendOut").innerHTML = '<span class="text-secondary">请求中…</span>';
    try {
      const r = await api("/messages", { method: "POST", body: JSON.stringify(payload) });
      $("#sendOut").innerHTML =
        `<pre class="${r.ok ? "text-green" : "text-red"}">${esc(JSON.stringify(r, null, 2))}</pre>`;
      toast(r.ok ? (dry ? "预检通过" : "已提交发送") : "发送失败", !r.ok);
    } catch (e) {
      $("#sendOut").innerHTML = `<pre class="text-red">${esc(e.message)}</pre>`;
      toast(e.message, true);
    }
  }
  $("#sendForm").addEventListener("submit", (e) => { e.preventDefault(); doSend(false); });
  $("#sendDry").addEventListener("click", () => doSend(true));

  // ---------- 实时流 ----------
  function feedItem(ts, tag, body, cls) {
    return `<div class="fitem ${cls}"><span class="t">${hhmmss(ts)}</span>
      <span class="tag">${esc(tag)}</span><span class="b">${esc(body)}</span></div>`;
  }
  function connectStream() {
    if (state.es) return;
    const es = new EventSource("/admin/api/stream");
    state.es = es;
    const badge = $("#sseState");
    es.onopen = () => { badge.textContent = "已连接"; badge.className = "badge bg-green-lt ms-2"; };
    es.onerror = () => { badge.textContent = "重连中…"; badge.className = "badge bg-yellow-lt ms-2"; };
    es.onmessage = (e) => {
      let msg;
      try { msg = JSON.parse(e.data); } catch { return; }
      if (state.livePaused) return;
      pushLive(msg.kind, msg.data);
    };
  }
  function pushLive(kind, d) {
    if (state.liveFilter !== "all" && state.liveFilter !== kind) return;
    const log = $("#liveLog");
    let text = "", tag = "";
    if (kind === "event") { tag = d.type || "事件"; text = d.content || d.msg_id || ""; }
    if (kind === "delivery") { tag = "投递"; text = `${d.ok ? "ok" : "fail"} ${d.kind || ""} ${d.preview || d.reason || ""}`; }
    if (kind === "audit") { tag = "审计"; text = `${d.action || ""} ${d.actor || ""} ${d.result || ""}`; }
    log.insertAdjacentHTML("afterbegin", feedItem(d.ts, tag, text, kind));
    while (log.children.length > 120) log.lastChild.remove();
  }
  $$("#liveFilter button").forEach((b) => b.addEventListener("click", () => {
    state.liveFilter = b.dataset.f;
    $$("#liveFilter button").forEach((x) => x.classList.toggle("active", x === b));
    $("#liveLog").innerHTML = "";
  }));
  $("#livePause").addEventListener("click", () => {
    state.livePaused = !state.livePaused;
    $("#livePause").textContent = state.livePaused ? "继续" : "暂停";
  });
  $("#liveClear").addEventListener("click", () => { $("#liveLog").innerHTML = ""; });

  // 事件页过滤
  $("#evReload").addEventListener("click", loadEvents);
  $("#evType").addEventListener("keydown", (e) => { if (e.key === "Enter") loadEvents(); });

  // ---------- 启动 ----------
  (async function boot() {
    try { applyMode(localStorage.getItem("sea-mode") || "light"); } catch { applyMode("light"); }
    try {
      const me = await api("/auth/me");
      if (me.authenticated) showApp(me); else showLogin();
    } catch { showLogin(); }
  })();
})();
