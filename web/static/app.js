/* 海边控制台 · 前端
   纯原生 JS，无外部依赖（服务器只放行 /admin，不引 CDN）。 */
(() => {
  "use strict";

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const TITLES = {
    overview: "概览", seaside: "海边数据", live: "实时流", events: "事件",
    deliveries: "投递", send: "发消息", audit: "审计", config: "配置",
  };
  const state = {
    page: "overview", me: null, overview: null, config: null,
    livePaused: false, liveFilter: "all", liveCount: 0, es: null,
    sendKind: "c2c",
  };

  // ---------- 基础 ----------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (n) => (n ?? 0).toLocaleString("zh-CN");
  const hhmmss = (ts) => {
    if (!ts) return "--:--:--";
    const d = new Date(ts * 1000);
    return d.toTimeString().slice(0, 8);
  };

  let toastTimer = null;
  function toast(msg, bad = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast show" + (bad ? " bad" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "toast"; }, 2600);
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

  // ---------- 顶栏状态 ----------
  function renderChips() {
    const me = state.me || {};
    const chips = [];
    chips.push(`<span class="pill ${me.redis ? "ok" : "warn"}">Redis ${me.redis ? "已连接" : "未启用"}</span>`);
    chips.push(`<span class="pill ${me.write_enabled ? "warn" : ""}">写操作 ${me.write_enabled ? "开启" : "只读"}</span>`);
    if (state.overview) {
      chips.push(`<span class="pill ${state.overview.sandbox ? "warn" : "ok"}">${state.overview.sandbox ? "沙箱" : "正式"}</span>`);
      chips.push('<span class="pill live">Webhook</span>');
    }
    $("#chips").innerHTML = chips.join("");
  }

  // ---------- 路由 ----------
  function route() {
    const hash = (location.hash || "#overview").slice(1);
    const page = TITLES[hash] ? hash : "overview";
    state.page = page;
    $("#pageTitle").textContent = TITLES[page];
    $$(".page").forEach((p) => p.classList.toggle("on", p.dataset.page === page));
    $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.page === page));
    closeSide();
    stopOverviewTimer();
    if (page === "overview") ovTimer = setInterval(loadOverview, 30000);
    ({
      overview: loadOverview, seaside: loadSeaside, live: () => {},
      events: loadEvents, deliveries: loadDeliveries, send: prepareSend,
      audit: loadAudit, config: loadConfig,
    }[page] || (() => {}))();
  }
  window.addEventListener("hashchange", route);
  function closeSide() {
    $("#side").classList.remove("open");
    $("#scrim").classList.remove("on");
  }
  function openSide() {
    $("#side").classList.add("open");
    $("#scrim").classList.add("on");
  }
  $("#burger").addEventListener("click", () =>
    $("#side").classList.contains("open") ? closeSide() : openSide());
  $("#scrim").addEventListener("click", closeSide);
  $$("#nav a").forEach((a) => a.addEventListener("click", closeSide));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSide(); });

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
      const rate = sent ? (t.deliveries_ok / sent) * 100 : 100;
      const msgs = tr.reduce((a, [, n]) => a + n, 0);
      const latTone = (v) => (v == null ? "" : v <= 200 ? "good" : v <= 800 ? "warn" : "bad");
      const latTxt = (v) => (v == null ? "—" : v >= 3000 ? ">3s" : v + " ms");

      $("#ovMetrics").innerHTML = [
        metric("近 30 分钟事件", num(msgs), "每分钟约 " + (msgs / 30).toFixed(1) + " 条", "accent"),
        metric("投递成功率", rate.toFixed(1) + "%", (t.deliveries_ok || 0) + " 成功 / " + sent + " 次",
               rate >= 99 ? "good" : rate >= 95 ? "warn" : "bad"),
        metric("P50 延迟", latTxt(lat.p50), "一半的回复快于此", latTone(lat.p50)),
        metric("P95 延迟", latTxt(lat.p95), "长尾体验看这个", latTone(lat.p95)),
        metric("错误率", (ov.error_rate ?? 0) + "%", "失败 / 全部投递",
               (ov.error_rate || 0) <= 1 ? "good" : (ov.error_rate || 0) <= 5 ? "warn" : "bad"),
        metric("未知送达", num(t.delivery_unknown), "超时等不确定结果", t.delivery_unknown ? "warn" : ""),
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
        ["延迟样本", (lat.n || 0) + " 次"],
        ["健康检查", ov.health && ov.health.ok ? "ok" : "异常"],
      ]);
      $("#ovRecent").innerHTML = ev.items.length
        ? ev.items.map((x) => feedItem(x.ts, x.type || "EVENT", x.content || x.msg_id || "", "ev")).join("")
        : '<div class="empty">还没有事件</div>';
      renderChips();
    } catch (e) { toast(e.message, true); }
  }

  function renderSpark(traffic) {
    const el = $("#ovTraffic");
    if (!traffic.length) { el.innerHTML = '<div class="empty">还没有流量</div>'; return; }
    const max = Math.max(1, ...traffic.map(([, n]) => n));
    const cols = traffic.map(([, n]) => {
      const h = Math.max(2, Math.round((n / max) * 100));
      return `<span class="bar"><span class="col ${n ? "" : "zero"}" style="height:${h}%" title="${n} 条"></span></span>`;
    }).join("");
    el.innerHTML = cols;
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
        $("#seaBottles").innerHTML = '<div class="empty">' + esc(s.reason || "读取失败") + "</div>";
        $("#seaRel").innerHTML = "";
        return;
      }
      $("#seaMetrics").innerHTML = [
        metric("名片", num(s.accounts), "注册过的平台 ID", "accent"),
        metric("瓶子", num(s.bottles.total), "投出去的全部", ""),
        metric("活跃牵绊", num(s.bonds.active), "已成立", "good"),
        metric("待回音", num(s.echoes_unread), "别人回了还没看", s.echoes_unread ? "warn" : ""),
        metric("今天来过", num(s.active_today), "24 小时内有动作", ""),
      ].join("");
      bars($("#seaBottles"), {
        "在海里": s.bottles.floating, "等潮": s.bottles.waiting,
        "封着": s.bottles.sealed, "已海葬": s.bottles.buried,
      }, "还没有瓶子");
      const st = s.state || {};
      $("#seaState").innerHTML = kv([
        ["海况", st.line || "—"],
        ["月相", st.moon || "—"],
        ["现在雾夜", st.deep_night ? "是" : "否"],
        ["下一次潮", st.next_tide ? new Date(st.next_tide * 1000).toLocaleString("zh-CN", { hour12: false }) : "—"],
      ]);
      $("#seaRel").innerHTML = kv([
        ["牵绊 · 待同意", s.bonds.pending],
        ["牵绊 · 解除中", s.bonds.dissolving],
        ["墙上/祝愿", s.walls],
        ["胶囊待开启", s.capsules_pending],
        ["灯塔（今日）", s.lamps_today],
        ["待领事件", s.inbox_pending],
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
        : '<div class="empty">没有匹配的事件</div>';
      $$("#eventsTable .u[data-full]").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.stopPropagation();                     // 不要触发整行展开
          const full = el.dataset.full;
          el.textContent = el.textContent === full ? mask(full) : (full || "—");
        });
      });
      $$("#eventsTable .trow.click").forEach((row) => {
        row.addEventListener("click", () => {
          const pre = row.querySelector("pre");
          if (pre) { pre.remove(); return; }
          const data = JSON.parse(row.dataset.json || "{}");
          const el = document.createElement("pre");
          el.textContent = JSON.stringify(data, null, 2);
          row.querySelector(".body").appendChild(el);
        });
      });
    } catch (e) { toast(e.message, true); }
  }
  function eventRow(x) {
    const brief = [x.content, x.button_data].filter(Boolean).join(" · ");
    const ids = [
      x.event_id ? "event " + x.event_id : "",
      x.msg_id ? "msg " + x.msg_id : "",
    ].filter(Boolean).join("  ");
    return `<div class="trow click" data-json='${esc(JSON.stringify(x))}'>
      <span class="t">${hhmmss(x.ts)}</span>
      <span class="tag">${esc(x.type)}</span>
      <span class="body">
        <span class="u" data-full="${esc(x.user_full || x.user || "")}"
              title="点一下显示完整 ID">${esc(x.user || "—")}</span>
        ${brief ? '<span class="brief">· ' + esc(brief) + "</span>" : ""}
        ${ids ? '<span class="ids" title="点击展开完整字段">' + esc(ids) + "</span>" : ""}
      </span>
    </div>`;
  }

  // ---------- 投递 ----------
  async function loadDeliveries() {
    const unk = $("#dvUnknown").checked;
    try {
      const r = await api("/deliveries?reveal=1&limit=100" + (unk ? "&unknown=true" : ""));
      $("#deliveriesTable").innerHTML = r.items.length
        ? r.items.map((d) => `<div class="trow">
            <span class="t">${hhmmss(d.ts)}</span>
            <span class="tag ${d.ok ? "" : "bad"}">${d.ok ? "ok" : "fail"}${d.code ? " · " + esc(d.code) : ""}</span>
            <span class="body">${esc(d.kind)}
              <span class="u" data-full="${esc(d.target_full || d.target || "")}"
                    title="点一下显示完整 ID">${esc(d.target || "")}</span>
              ${esc(d.preview || d.reason || "")}</span>
          </div>`).join("")
        : '<div class="empty">还没有投递记录</div>';
    } catch (e) { toast(e.message, true); }
  }
  $("#dvUnknown").addEventListener("change", loadDeliveries);

  // ---------- 审计 ----------
  async function loadAudit() {
    try {
      const r = await api("/audit?limit=100");
      $("#auditTable").innerHTML = r.items.length
        ? r.items.map((a) => `<div class="trow">
            <span class="t">${hhmmss(a.ts)}</span>
            <span class="tag ${a.ok ? "" : "bad"}">${esc(a.action)}</span>
            <span class="body">${esc(a.actor || "—")} · ${esc(a.result || "")}</span>
          </div>`).join("")
        : '<div class="empty">还没有审计记录</div>';
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 配置 ----------
  async function loadConfig() {
    try {
      const c = await api("/config");
      state.config = c;
      $("#cfgMain").innerHTML = kv([
        ["运行模式", c.mode],
        ["沙箱", c.sandbox ? "是" : "否"],
        ["API 地址", c.api_base],
        ["Webhook 路径", c.webhook_path],
        ["验签", c.verify_webhook ? "开启" : "关闭"],
        ["后台 ACK", c.webhook_background ? "开启" : "关闭"],
        ["签名容差", c.signature_tolerance + " 秒"],
        ["Redis", c.redis_enabled ? "启用" : "未启用"],
        ["写操作", c.write_enabled ? "开启" : "只读"],
      ]);
      const l = c.limits || {};
      $("#cfgLimits").innerHTML = kv([
        ["机器人全局 QPM", l.bot_qpm],
        ["单目标 QPM", l.target_qpm],
        ["单事件最大回复", l.max_reply_per_event],
        ["会话 TTL", l.session_ttl + " 秒"],
        ["日志条数", c.log_size],
      ]);
      $("#cfgNote").textContent = c.note || "";
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 发消息 ----------
  function prepareSend() {
    const w = !!(state.me && state.me.write_enabled);
    $("#sendGate").textContent = w ? "写操作开启" : "写操作关闭（只读）";
    $("#sendGate").className = "pill " + (w ? "warn" : "");
    $("#sendGo").disabled = !w;
    $("#sendDry").disabled = !w;
  }
  $$("#sendKind button").forEach((b) => b.addEventListener("click", () => {
    state.sendKind = b.dataset.k;
    $$("#sendKind button").forEach((x) => x.classList.toggle("on", x === b));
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
    $("#sendOut").innerHTML = '<span class="muted">请求中…</span>';
    try {
      const r = await api("/messages", { method: "POST", body: JSON.stringify(payload) });
      const ok = r.ok;
      $("#sendOut").innerHTML = `<pre class="${ok ? "ok" : "bad"}">${esc(JSON.stringify(r, null, 2))}</pre>`;
      toast(ok ? (dry ? "预检通过" : "已提交发送") : "发送失败", !ok);
    } catch (e) {
      $("#sendOut").innerHTML = `<pre class="bad">${esc(e.message)}</pre>`;
      toast(e.message, true);
    }
  }
  $("#sendForm").addEventListener("submit", (e) => { e.preventDefault(); doSend(false); });
  $("#sendDry").addEventListener("click", () => doSend(true));

  // ---------- 实时流 ----------
  function connectStream() {
    if (state.es) return;
    const es = new EventSource("/admin/api/stream");
    state.es = es;
    const badge = $("#sseState");
    es.onopen = () => { badge.textContent = "已连接"; badge.className = "pill ok"; };
    es.onerror = () => { badge.textContent = "重连中…"; badge.className = "pill warn"; };
    es.onmessage = (e) => {
      let msg;
      try { msg = JSON.parse(e.data); } catch { return; }
      state.liveCount++;
      const kind = msg.kind === "event" ? "ev" : msg.kind === "delivery" ? "dv" : "au";
      if (state.livePaused) return;
      pushLive(kind, msg.data);
    };
  }
  function pushLive(kind, d) {
    const filter = state.liveFilter;
    if (filter !== "all" && filter !== { ev: "event", dv: "delivery", au: "audit" }[kind]) return;
    const log = $("#liveLog");
    let text = "";
    if (kind === "ev") text = (d.type || "") + " " + (d.content || d.msg_id || "");
    if (kind === "dv") text = `${d.ok ? "ok" : "fail"} ${d.kind || ""} ${d.preview || d.reason || ""}`;
    if (kind === "au") text = `${d.action || ""} ${d.actor || ""} ${d.result || ""}`;
    log.insertAdjacentHTML("afterbegin", feedItem(d.ts, { ev: d.type || "事件", dv: "投递", au: "审计" }[kind], text, kind));
    while (log.children.length > 120) log.lastChild.remove();
  }
  $$("#liveFilter button").forEach((b) => b.addEventListener("click", () => {
    state.liveFilter = b.dataset.f;
    $$("#liveFilter button").forEach((x) => x.classList.toggle("on", x === b));
    $("#liveLog").innerHTML = "";
  }));
  $("#livePause").addEventListener("click", () => {
    state.livePaused = !state.livePaused;
    $("#livePause").textContent = state.livePaused ? "继续" : "暂停";
  });
  $("#liveClear").addEventListener("click", () => { $("#liveLog").innerHTML = ""; });

  // ---------- 小组件 ----------
  function metric(k, v, c, tone = "") {
    return `<div class="metric ${tone}"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div><div class="c">${esc(c || "")}</div></div>`;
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
    return rows.map(([k, v]) => `<div class="row"><span class="k">${esc(k)}</span><span class="v">${esc(v ?? "—")}</span></div>`).join("");
  }
  function feedItem(ts, tag, body, cls) {
    return `<div class="fitem ${cls}"><span class="t">${hhmmss(ts)}</span>
      <span class="tag">${esc(tag)}</span><span class="b">${esc(body)}</span></div>`;
  }
  function mask(openid) {
    if (!openid) return "";
    const s = String(openid);
    return s.length > 10 ? s.slice(0, 4) + "…" + s.slice(-4) : s;
  }

  // 事件页过滤
  $("#evReload").addEventListener("click", loadEvents);
  $("#evType").addEventListener("keydown", (e) => { if (e.key === "Enter") loadEvents(); });

  // ---------- 外观：明暗 + 强调色（白/蓝/粉）----------
  const THEMES = ["pearl", "blue", "pink"];
  function applyTheme(t) {
    if (!THEMES.includes(t)) t = "blue";
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem("sea-theme", t); } catch { /* 隐私模式 */ }
    $$("#themes button").forEach((b) => b.classList.toggle("on", b.dataset.theme === t));
  }
  function applyMode(m) {
    const mode = m === "dark" ? "dark" : "light";
    document.documentElement.dataset.mode = mode;
    try { localStorage.setItem("sea-mode", mode); } catch { /* 隐私模式 */ }
    $("#mode").textContent = mode === "dark" ? "☀" : "☾";
    $("#mode").title = mode === "dark" ? "切到浅色" : "切到深色";
  }
  $$("#themes button").forEach((b) =>
    b.addEventListener("click", () => applyTheme(b.dataset.theme)));
  $("#mode").addEventListener("click", () =>
    applyMode(document.documentElement.dataset.mode === "dark" ? "light" : "dark"));

  // ---------- 启动 ----------
  (async function boot() {
    try {
      applyMode(localStorage.getItem("sea-mode") || "light");
      applyTheme(localStorage.getItem("sea-theme") || "blue");
    } catch {
      applyMode("light");
      applyTheme("blue");
    }
    try {
      const me = await api("/auth/me");
      if (me.authenticated) showApp(me); else showLogin();
    } catch { showLogin(); }
  })();
})();
