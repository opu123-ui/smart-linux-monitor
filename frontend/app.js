(() => {
  const GAUGE_CIRC = 2 * Math.PI * 32; // 201.06

  const state = {
    token: localStorage.getItem("sp_token") || "",
    theme: localStorage.getItem("sp_theme") || "cyber",
    user: null,
    ws: null,
    wsTimer: null,
    paused: false,
    chartWindow: 45,
    history: [],
    lastSnapshot: null,
    processes: [],
    procSort: { key: "cpu", dir: -1 },
    procChip: "all",
    activeSection: "overview",
    feed: [],
    cmdIdx: 0,
    hoverIdx: { resources: -1, network: -1 },
    numAnim: new Map(),
    prevNums: new Map(),
  };

  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  // ---------------- THEME & CLOCK ----------------
  function applyTheme(t) {
    state.theme = t;
    document.documentElement.setAttribute("data-theme", t);
    localStorage.setItem("sp_theme", t);
    document.querySelectorAll("[data-theme-set]").forEach((b) =>
      b.classList.toggle("active", b.dataset.themeSet === t)
    );
    drawCharts();
  }
  applyTheme(state.theme);

  document.querySelectorAll("[data-theme-set]").forEach((btn) =>
    btn.addEventListener("click", () => {
      applyTheme(btn.dataset.themeSet);
      toast(`Switched theme to ${btn.dataset.themeSet.toUpperCase()}`);
    })
  );

  setInterval(() => {
    const el = $("live-clock");
    if (el) el.textContent = new Date().toLocaleTimeString([], { hour12: false });
  }, 1000);

  // ---------------- TOAST & FEED ----------------
  function toast(msg, type = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 4250);
  }

  function pushFeed(text, tone = "cyan") {
    const now = new Date().toLocaleTimeString([], { hour12: false });
    state.feed.unshift({ time: now, text, tone });
    if (state.feed.length > 18) state.feed.pop();
    const box = $("live-feed");
    if (!box) return;
    box.innerHTML = state.feed
      .map(
        (f) => `<div class="feed-item"><span class="${esc(f.tone)}">${esc(f.text)}</span><span class="feed-time">${esc(f.time)}</span></div>`
      )
      .join("");
  }

  // Smooth Number Tweening
  function animateNumber(id, target, formatter) {
    const el = $(id);
    if (!el || Number.isNaN(Number(target))) return;
    const to = Number(target);
    const from = state.prevNums.has(id) ? state.prevNums.get(id) : to;
    state.prevNums.set(id, to);
    if (state.numAnim.has(id)) cancelAnimationFrame(state.numAnim.get(id));

    const start = performance.now();
    const dur = 480;
    const step = (now) => {
      const p = Math.min(1, (now - start) / dur);
      const ease = 1 - Math.pow(1 - p, 3);
      const cur = from + (to - from) * ease;
      el.textContent = formatter(cur);
      if (p < 1) state.numAnim.set(id, requestAnimationFrame(step));
    };
    state.numAnim.set(id, requestAnimationFrame(step));
  }

  function setGauge(id, pct, colorOverride = null) {
    const el = $(id);
    if (!el) return;
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    el.style.strokeDashoffset = (GAUGE_CIRC * (1 - clamped / 100)).toFixed(2);
    if (colorOverride) el.setAttribute("stroke", colorOverride);
  }

  // ---------------- API HELPER ----------------
  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    const res = await fetch(path, { ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401 && state.user) {
        logout("Session expired. Please sign in again.");
      }
      throw new Error(data.detail || data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  // ---------------- AUTH ----------------
  function showAuthBanner(text) {
    const b = $("auth-banner");
    b.textContent = text;
    b.classList.remove("hidden");
  }

  document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.authTab;
      document.querySelectorAll("[data-auth-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      $("form-login").classList.toggle("hidden", tab !== "login");
      $("form-register").classList.toggle("hidden", tab !== "register");
      $("form-reset").classList.toggle("hidden", tab !== "reset");
      $("auth-banner").classList.add("hidden");
    });
  });

  async function requestOtp(phone, purpose) {
    if (!phone.trim()) return toast("Enter a phone number first.", "err");
    try {
      const res = await api("/api/auth/otp/send", {
        method: "POST",
        body: JSON.stringify({ phone: phone.trim(), purpose }),
      });
      const code = res.demo_otp || res.otp || res.dev_otp || res.code;
      const msg = code ? `OTP sent! Lab Demo Code: ${code}` : (res.message || "OTP sent successfully.");
      showAuthBanner(msg);
      toast(msg, "ok");
    } catch (e) {
      toast(e.message, "err");
    }
  }

  $("btn-reg-otp").addEventListener("click", () => requestOtp($("reg-phone").value, "register"));
  $("btn-reset-otp").addEventListener("click", () => requestOtp($("reset-phone").value, "reset"));

  $("form-login").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          identifier: $("login-identifier").value.trim(),
          password: $("login-password").value,
        }),
      });
      setSession(res.access_token, res.user);
      toast(`Welcome back, ${res.user.full_name}!`);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("form-register").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          full_name: $("reg-fullname").value.trim(),
          username: $("reg-username").value.trim(),
          phone: $("reg-phone").value.trim(),
          password: $("reg-password").value,
          otp: $("reg-otp").value.trim(),
        }),
      });
      setSession(res.access_token, res.user);
      toast("Account created & verified!");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("form-reset").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/reset-password", {
        method: "POST",
        body: JSON.stringify({
          phone: $("reset-phone").value.trim(),
          otp: $("reset-otp").value.trim(),
          new_password: $("reset-password").value,
        }),
      });
      toast(res.message || "Password reset successful!");
      document.querySelector('[data-auth-tab="login"]').click();
      showAuthBanner("Password updated. Please sign in with your new password.");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  function setSession(token, user) {
    state.token = token;
    state.user = user;
    localStorage.setItem("sp_token", token);
    enterApp();
  }

  function logout(msg) {
    state.token = "";
    state.user = null;
    localStorage.removeItem("sp_token");
    if (state.ws) {
      try { state.ws.close(); } catch {}
      state.ws = null;
    }
    clearTimeout(state.wsTimer);
    closeCmd();
    $("app-view").classList.add("hidden");
    $("auth-view").classList.remove("hidden");
    if (msg) toast(msg, "err");
  }

  $("btn-logout").addEventListener("click", () => logout("Signed out."));

  // ---------------- APP INIT & NAV ----------------
  function applyRoleVisibility() {
    const isAdmin = state.user && state.user.role === "admin";
    document.querySelectorAll(".admin-only").forEach((el) => el.classList.toggle("hidden", !isAdmin));
    $("opt-non-admin").classList.toggle("hidden", isAdmin);
    $("sb-user-name").textContent = state.user.full_name;
    $("sb-user-meta").textContent = `@${state.user.username} • ${state.user.phone}`;
    $("sb-user-avatar").textContent = (state.user.full_name || state.user.username || "U")[0].toUpperCase();
    $("role-pill").textContent = state.user.role.toUpperCase();
    $("prof-fullname").value = state.user.full_name || "";
    $("prof-username").value = state.user.username || "";
    $("prof-phone").value = state.user.phone || "";
  }

  async function enterApp() {
    $("auth-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");
    applyRoleVisibility();
    pushFeed(`Authenticated as @${state.user.username} (${state.user.role})`, "emerald");
    await loadInitialTelemetry();
    connectWS();
    switchSection("overview");
  }

  const TITLES = {
    overview: ["Live Telemetry Overview", "Real-time Linux kernel metrics via WebSocket"],
    processes: ["Process Manager", "Inspect active tasks, zombies, and process priorities"],
    optimizer: ["Resource Optimizer", "Memory cache tuning, /tmp cleanup & large file discovery"],
    security: ["Security Audit & Alerts", "Firewall posture, open sockets, thresholds & alerts"],
    reports: ["Executive PDF Reports", "Export board-ready Linux health reports"],
    support: ["Support Box", "Submit tickets & track administrator responses"],
    account: ["Account & Login History", "Manage your login ID, password, and access records"],
    admin: ["Admin Control Console", "User provisioning, global login history & audit trail"],
  };

  function switchSection(sec) {
    if (sec === "admin" && state.user?.role !== "admin") return;
    state.activeSection = sec;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.section === sec));
    document.querySelectorAll(".panel-section").forEach((s) => {
      const show = s.id === `sec-${sec}`;
      s.classList.toggle("hidden", !show);
      if (show) {
        s.classList.remove("animate-section");
        void s.offsetWidth;
        s.classList.add("animate-section");
      }
    });
    const [t, sub] = TITLES[sec] || ["SysPulse OS", ""];
    $("page-title").textContent = t;
    $("page-subtitle").textContent = sub;

    if (sec === "overview") setTimeout(drawCharts, 30);
    if (sec === "processes") loadProcesses();
    if (sec === "security") { loadSecurityAudit(); loadAlerts(); loadSettings(); }
    if (sec === "reports") loadReports();
    if (sec === "support") loadTickets();
    if (sec === "account") loadMyLogins();
    if (sec === "admin") loadAdminAll();
  }

  document.querySelectorAll(".nav-item").forEach((btn) =>
    btn.addEventListener("click", () => switchSection(btn.dataset.section))
  );

  // Topbar Pro Controls
  $("btn-pause-stream").addEventListener("click", () => {
    state.paused = !state.paused;
    $("btn-pause-stream").textContent = state.paused ? "▶ Resume" : "⏸ Pause";
    pushFeed(state.paused ? "Live telemetry stream paused" : "Live telemetry stream resumed", "amber");
  });

  $("btn-export-json").addEventListener("click", () => {
    if (!state.lastSnapshot) return toast("No telemetry sample captured yet.", "err");
    const blob = new Blob([JSON.stringify({ exported_at: new Date().toISOString(), snapshot: state.lastSnapshot, history: state.history }, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `syspulse-telemetry-${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast("Exported live telemetry JSON.");
  });

  $("btn-fullscreen").addEventListener("click", () => {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen?.().catch(() => {});
    } else {
      document.exitFullscreen?.().catch(() => {});
    }
  });

  $("chart-window").addEventListener("change", (e) => {
    state.chartWindow = Number(e.target.value) || 45;
    drawCharts();
  });

  // ---------------- COMMAND PALETTE (Ctrl+K) ----------------
  function getCommands() {
    const base = [
      { label: "Go to Overview & Telemetry", tag: "NAV", run: () => switchSection("overview") },
      { label: "Go to Process Manager", tag: "NAV", run: () => switchSection("processes") },
      { label: "Go to Resource Optimizer", tag: "NAV", run: () => switchSection("optimizer") },
      { label: "Go to Security & Alerts", tag: "NAV", run: () => switchSection("security") },
      { label: "Go to Executive Reports", tag: "NAV", run: () => switchSection("reports") },
      { label: "Go to Support Box", tag: "NAV", run: () => switchSection("support") },
      { label: "Go to Account & History", tag: "NAV", run: () => switchSection("account") },
      { label: "Generate Executive PDF Report", tag: "ACTION", run: () => { switchSection("reports"); $("btn-gen-pdf").click(); } },
      { label: "Run Security Audit Now", tag: "ACTION", run: () => { switchSection("security"); loadSecurityAudit(); } },
      { label: "Toggle Pause / Resume Live Stream", tag: "STREAM", run: () => $("btn-pause-stream").click() },
      { label: "Export Live Telemetry JSON", tag: "EXPORT", run: () => $("btn-export-json").click() },
      { label: "Theme: Cyber Cyan", tag: "THEME", run: () => applyTheme("cyber") },
      { label: "Theme: Emerald Matrix", tag: "THEME", run: () => applyTheme("emerald") },
      { label: "Theme: Obsidian Violet", tag: "THEME", run: () => applyTheme("obsidian") },
      { label: "Toggle Fullscreen NOC Mode", tag: "VIEW", run: () => $("btn-fullscreen").click() },
      { label: "Sign Out", tag: "AUTH", run: () => logout("Signed out.") },
    ];
    if (state.user?.role === "admin") {
      base.splice(7, 0, { label: "Go to Admin Console", tag: "ADMIN", run: () => switchSection("admin") });
    }
    return base;
  }

  let filteredCmds = [];
  function renderCmdList() {
    const q = ($("cmd-input").value || "").toLowerCase().trim();
    filteredCmds = getCommands().filter((c) => !q || c.label.toLowerCase().includes(q) || c.tag.toLowerCase().includes(q));
    if (state.cmdIdx >= filteredCmds.length) state.cmdIdx = 0;
    $("cmd-list").innerHTML = filteredCmds.length
      ? filteredCmds
          .map(
            (c, i) => `<div class="cmd-item ${i === state.cmdIdx ? "selected" : ""}" data-cidx="${i}"><span>${esc(c.label)}</span><span class="kbd">${esc(c.tag)}</span></div>`
          )
          .join("")
      : `<div class="muted small" style="padding:12px;">No matching commands.</div>`;
    $("cmd-list").querySelectorAll(".cmd-item").forEach((el) =>
      el.addEventListener("click", () => execCmd(Number(el.dataset.cidx)))
    );
  }

  function openCmd() {
    if (!state.user) return;
    state.cmdIdx = 0;
    $("cmd-input").value = "";
    $("cmd-modal").classList.remove("hidden");
    renderCmdList();
    setTimeout(() => $("cmd-input").focus(), 20);
  }
  function closeCmd() { $("cmd-modal").classList.add("hidden"); }
  function execCmd(i) {
    const c = filteredCmds[i];
    closeCmd();
    if (c) c.run();
  }

  $("btn-open-cmd").addEventListener("click", openCmd);
  $("cmd-modal").addEventListener("click", (e) => { if (e.target === $("cmd-modal")) closeCmd(); });
  $("cmd-input").addEventListener("input", () => { state.cmdIdx = 0; renderCmdList(); });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("cmd-modal").classList.contains("hidden") ? openCmd() : closeCmd();
      return;
    }
    if ($("cmd-modal").classList.contains("hidden")) return;
    if (e.key === "Escape") closeCmd();
    else if (e.key === "ArrowDown") { e.preventDefault(); state.cmdIdx = (state.cmdIdx + 1) % Math.max(1, filteredCmds.length); renderCmdList(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); state.cmdIdx = (state.cmdIdx - 1 + Math.max(1, filteredCmds.length)) % Math.max(1, filteredCmds.length); renderCmdList(); }
    else if (e.key === "Enter") { e.preventDefault(); execCmd(state.cmdIdx); }
  });

  // ---------------- LIVE TELEMETRY & HiDPI CHARTS ----------------
  async function loadInitialTelemetry() {
    try {
      const [live, hist] = await Promise.all([
        api("/api/metrics/live"),
        api("/api/metrics/history?limit=80"),
      ]);
      state.history = hist.items || [];
      renderSnapshot(live);
      drawCharts();
    } catch (e) {
      toast("Telemetry init failed: " + e.message, "err");
    }
  }

  function setWsBadge(text, cls, dotCls) {
    const badge = $("ws-badge");
    badge.className = `pill ${cls}`;
    badge.innerHTML = `<span class="live-dot ${dotCls}"></span>${text}`;
  }

  function connectWS() {
    if (!state.token) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${location.host}/ws/metrics?token=${encodeURIComponent(state.token)}`;
    setWsBadge("CONNECTING", "pill-warn", "warn");

    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      setWsBadge("LIVE", "pill-ok", "ok");
      pushFeed("WebSocket telemetry stream connected", "emerald");
    };

    ws.onmessage = (ev) => {
      if (state.paused) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "telemetry" && msg.data) {
          const d = msg.data;
          renderSnapshot(d);
          state.history.push({
            timestamp: d.metrics.timestamp,
            cpu_pct: d.metrics.cpu.percent,
            mem_pct: d.metrics.memory.percent,
            disk_pct: d.metrics.disk.root_percent,
            net_rx_kbps: d.metrics.network.rx_kbps,
            net_tx_kbps: d.metrics.network.tx_kbps,
          });
          if (state.history.length > 90) state.history.shift();
          drawCharts();
        }
      } catch {}
    };

    ws.onclose = () => {
      if (!state.token) return;
      setWsBadge("RECONNECTING", "pill-err", "err");
      pushFeed("WebSocket disconnected — retrying in 3s", "rose");
      state.wsTimer = setTimeout(connectWS, 3000);
    };
  }

  function renderSnapshot(snap) {
    state.lastSnapshot = snap;
    const m = snap.metrics || {};
    const sys = m.system || {};
    const cpu = m.cpu || {};
    const mem = m.memory || {};
    const disk = m.disk || {};
    const net = m.network || {};
    const diag = snap.diagnostics || {};

    $("sidebar-host").textContent = sys.hostname || "linux-host";

    const score = Number(diag.health_score ?? 0);
    const scoreColor = score >= 80 ? "var(--emerald)" : score >= 55 ? "var(--amber)" : "var(--rose)";
    $("kpi-health").className = `kpi-value ${score >= 80 ? "emerald" : score >= 55 ? "amber" : "rose"}`;
    animateNumber("kpi-health", score, (v) => `${Math.round(v)}/100`);
    setGauge("gauge-health", score, scoreColor);
    $("kpi-health-status").textContent = diag.status || "HEALTHY";

    const cpuPct = Number(cpu.percent || 0);
    animateNumber("kpi-cpu", cpuPct, (v) => `${v.toFixed(1)}%`);
    setGauge("gauge-cpu", cpuPct, cpuPct >= 85 ? "var(--rose)" : cpuPct >= 65 ? "var(--amber)" : "var(--accent)");
    $("kpi-load").textContent = `Load: ${cpu.load_1m ?? 0} / ${cpu.load_5m ?? 0} / ${cpu.load_15m ?? 0}`;

    const memPct = Number(mem.percent || 0);
    animateNumber("kpi-mem", memPct, (v) => `${v.toFixed(1)}%`);
    setGauge("gauge-mem", memPct, memPct >= 85 ? "var(--rose)" : "var(--violet)");
    $("kpi-mem-sub").textContent = `${mem.used_mb ?? 0} / ${mem.total_mb ?? 0} MB (Swap ${mem.swap_pct ?? 0}%)`;

    const diskPct = Number(disk.root_percent || 0);
    animateNumber("kpi-disk", diskPct, (v) => `${v.toFixed(1)}%`);
    setGauge("gauge-disk", diskPct, diskPct >= 85 ? "var(--rose)" : "var(--emerald)");
    $("kpi-disk-sub").textContent = `${disk.root_used_gb ?? 0} / ${disk.root_total_gb ?? 0} GB`;

    const rx = Number(net.rx_kbps || 0);
    const tx = Number(net.tx_kbps || 0);
    animateNumber("kpi-net", rx, (v) => `${v.toFixed(1)} KB/s`);
    $("kpi-net-sub").textContent = `RX ${rx.toFixed(1)} | TX ${tx.toFixed(1)} KB/s`;
    const netPeak = Math.max(50, rx, tx);
    $("bar-net-rx").style.width = `${Math.max(4, Math.min(100, (rx / netPeak) * 100))}%`;
    $("bar-net-tx").style.width = `${Math.max(4, Math.min(100, (tx / netPeak) * 100))}%`;

    const unresolved = snap.unresolved_alerts || 0;
    const ap = $("alert-pill");
    ap.innerHTML = unresolved > 0 ? `<span class="live-dot err"></span>${unresolved} Alert${unresolved === 1 ? "" : "s"}` : `0 Alerts`;
    ap.className = `pill ${unresolved > 0 ? "pill-err" : "pill-ok"}`;

    $("sys-specs").innerHTML = [
      ["Hostname", sys.hostname],
      ["OS", sys.os],
      ["Kernel", sys.kernel],
      ["Architecture", sys.arch],
      ["CPU Cores", sys.cpu_cores],
      ["Uptime", sys.uptime],
    ]
      .map(([k, v]) => `<div class="kv-box"><div class="kv-k">${esc(k)}</div><div class="kv-v">${esc(v || "-")}</div></div>`)
      .join("");

    const recs = diag.recommendations || [];
    $("diag-recs").innerHTML = recs.map((r) => `<li>${esc(r)}</li>`).join("");

    if (cpuPct >= 85) pushFeed(`High CPU spike detected: ${cpuPct.toFixed(1)}%`, "rose");
    else if (memPct >= 85) pushFeed(`High RAM utilization: ${memPct.toFixed(1)}%`, "amber");
    else if (state.feed.length < 3 || Math.random() < 0.25) {
      pushFeed(`Heartbeat OK • CPU ${cpuPct.toFixed(1)}% • RAM ${memPct.toFixed(1)}%`, "cyan");
    }
  }

  function getCssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#22d3ee";
  }

  function drawProChart(canvasId, tipId, hoverKey, series, pts, maxYOverride = null, unit = "%") {
    const canvas = $(canvasId);
    if (!canvas || canvas.clientWidth === 0) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const pad = { l: 44, r: 16, t: 16, b: 24 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    let maxY = maxYOverride;
    if (!maxY) {
      let peak = 10;
      series.forEach((s) => s.data.forEach((v) => { if (v > peak) peak = v; }));
      maxY = Math.ceil(peak * 1.25);
    }

    // Horizontal dashed grid
    ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
    ctx.fillStyle = "#7c91b0";
    ctx.font = "11px ui-monospace, monospace";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    for (let i = 0; i <= 4; i++) {
      const val = (maxY * i) / 4;
      const y = pad.t + ph - (i / 4) * ph;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + pw, y);
      ctx.stroke();
      ctx.fillText(`${Math.round(val)}${unit}`, 6, y + 4);
    }
    ctx.setLineDash([]);

    const n = series[0]?.data?.length || 0;
    if (n < 2) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "12.5px sans-serif";
      ctx.fillText("Streaming live kernel telemetry...", pad.l + 18, pad.t + ph / 2);
      return;
    }

    const getX = (idx) => pad.l + (idx / (n - 1)) * pw;
    const getY = (v) => {
      const clamped = Math.max(0, Math.min(maxY, Number(v) || 0));
      return pad.t + ph - (clamped / maxY) * ph;
    };

    // Draw smooth bezier areas & glowing strokes
    series.forEach((s) => {
      const coords = s.data.map((v, i) => ({ x: getX(i), y: getY(v) }));

      // Area gradient fill
      const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
      grad.addColorStop(0, s.fillTop);
      grad.addColorStop(1, "rgba(0,0,0,0)");

      ctx.beginPath();
      ctx.moveTo(coords[0].x, pad.t + ph);
      ctx.lineTo(coords[0].x, coords[0].y);
      for (let i = 0; i < coords.length - 1; i++) {
        const cx = (coords[i].x + coords[i + 1].x) / 2;
        ctx.bezierCurveTo(cx, coords[i].y, cx, coords[i + 1].y, coords[i + 1].x, coords[i + 1].y);
      }
      ctx.lineTo(coords[coords.length - 1].x, pad.t + ph);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // Glowing stroke
      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2.2;
      ctx.shadowColor = s.color;
      ctx.shadowBlur = 10;
      ctx.beginPath();
      ctx.moveTo(coords[0].x, coords[0].y);
      for (let i = 0; i < coords.length - 1; i++) {
        const cx = (coords[i].x + coords[i + 1].x) / 2;
        ctx.bezierCurveTo(cx, coords[i].y, cx, coords[i + 1].y, coords[i + 1].x, coords[i + 1].y);
      }
      ctx.stroke();

      // Leading live pulse dot
      const last = coords[coords.length - 1];
      ctx.fillStyle = s.color;
      ctx.beginPath();
      ctx.arc(last.x, last.y, 3.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    });

    // Hover crosshair & tooltip
    const hIdx = state.hoverIdx[hoverKey];
    const tip = $(tipId);
    if (hIdx >= 0 && hIdx < n && tip) {
      const hx = getX(hIdx);
      ctx.strokeStyle = "rgba(226, 232, 240, 0.35)";
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, pad.t);
      ctx.lineTo(hx, pad.t + ph);
      ctx.stroke();
      ctx.setLineDash([]);

      series.forEach((s) => {
        const hy = getY(s.data[hIdx]);
        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "#050a14";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      });

      const ts = pts[hIdx]?.timestamp ? String(pts[hIdx].timestamp).slice(-8) : `#${hIdx + 1}`;
      tip.innerHTML =
        `<div class="muted" style="margin-bottom:3px;">Sample ${esc(ts)}</div>` +
        series.map((s) => `<div><span style="color:${s.color};font-weight:700;">● ${s.label}:</span> ${Number(s.data[hIdx] || 0).toFixed(1)}${unit || " KB/s"}</div>`).join("");
      tip.classList.remove("hidden");
      const leftPos = hx > w * 0.65 ? hx - tip.offsetWidth - 12 : hx + 12;
      tip.style.left = `${Math.max(8, leftPos)}px`;
      tip.style.top = `14px`;
    } else if (tip) {
      tip.classList.add("hidden");
    }
  }

  function bindChartHover(canvasId, hoverKey) {
    const c = $(canvasId);
    if (!c) return;
    c.addEventListener("mousemove", (e) => {
      const pts = state.history.slice(-state.chartWindow);
      if (pts.length < 2) return;
      const rect = c.getBoundingClientRect();
      const padL = 44, padR = 16;
      const rel = (e.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR);
      const idx = Math.round(Math.max(0, Math.min(1, rel)) * (pts.length - 1));
      if (state.hoverIdx[hoverKey] !== idx) {
        state.hoverIdx[hoverKey] = idx;
        drawCharts();
      }
    });
    c.addEventListener("mouseleave", () => {
      state.hoverIdx[hoverKey] = -1;
      drawCharts();
    });
  }
  bindChartHover("chart-resources", "resources");
  bindChartHover("chart-network", "network");

  function drawCharts() {
    const pts = state.history.slice(-state.chartWindow);
    const accent = getCssVar("--accent");
    drawProChart(
      "chart-resources",
      "tip-resources",
      "resources",
      [
        { label: "CPU", color: accent, fillTop: "rgba(34,211,238,0.22)", data: pts.map((p) => p.cpu_pct) },
        { label: "RAM", color: "#a78bfa", fillTop: "rgba(167,139,250,0.18)", data: pts.map((p) => p.mem_pct) },
        { label: "Disk", color: "#34d399", fillTop: "rgba(52,211,153,0.14)", data: pts.map((p) => p.disk_pct) },
      ],
      pts,
      100,
      "%"
    );
    drawProChart(
      "chart-network",
      "tip-network",
      "network",
      [
        { label: "RX", color: accent, fillTop: "rgba(34,211,238,0.22)", data: pts.map((p) => p.net_rx_kbps) },
        { label: "TX", color: "#fbbf24", fillTop: "rgba(251,191,36,0.18)", data: pts.map((p) => p.net_tx_kbps) },
      ],
      pts,
      null,
      ""
    );
  }
  window.addEventListener("resize", drawCharts);

  // ---------------- PROCESSES (SORTABLE + CHIPS + BARS) ----------------
  async function loadProcesses() {
    try {
      const res = await api("/api/processes?limit=45");
      state.processes = res.processes || [];
      const z = res.zombies || [];
      const zb = $("zombie-banner");
      if (Array.isArray(z) && z.length > 0) {
        zb.textContent = `Warning: ${z.length} zombie process(es) detected.`;
        zb.classList.remove("hidden");
      } else {
        zb.classList.add("hidden");
      }
      renderProcesses();
    } catch (e) {
      toast(e.message, "err");
    }
  }

  function renderProcesses() {
    const q = ($("proc-filter").value || "").toLowerCase();
    const isAdmin = state.user?.role === "admin";
    let rows = state.processes.filter((p) => {
      if (q && !String(p.pid).includes(q) && !String(p.name).toLowerCase().includes(q) && !String(p.user).toLowerCase().includes(q)) return false;
      if (state.procChip === "cpu") return Number(p.cpu) >= 5;
      if (state.procChip === "mem") return Number(p.mem) >= 2;
      if (state.procChip === "zombie") return String(p.stat || "").includes("Z");
      return true;
    });

    const { key, dir } = state.procSort;
    rows = rows.slice().sort((a, b) => {
      const av = a[key], bv = b[key];
      if (typeof av === "number" || !Number.isNaN(Number(av))) return (Number(av) - Number(bv)) * dir;
      return String(av || "").localeCompare(String(bv || "")) * dir;
    });

    $("proc-tbody").innerHTML = rows.length
      ? rows
          .map((p) => {
            const cpuW = Math.min(100, Number(p.cpu) || 0);
            const memW = Math.min(100, Number(p.mem) || 0);
            const cpuCol = cpuW >= 50 ? "var(--rose)" : cpuW >= 20 ? "var(--amber)" : "var(--accent)";
            return `
          <tr>
            <td><code>${esc(p.pid)}</code></td>
            <td>${esc(p.user)}</td>
            <td><strong>${esc(p.name)}</strong></td>
            <td>
              <div class="micro-bar">
                <span style="min-width:42px;color:${cpuCol};font-weight:700;">${esc(p.cpu)}%</span>
                <div class="micro-track"><div class="micro-fill" style="width:${cpuW}%;background:${cpuCol};"></div></div>
              </div>
            </td>
            <td>
              <div class="micro-bar">
                <span style="min-width:42px;">${esc(p.mem)}%</span>
                <div class="micro-track"><div class="micro-fill" style="width:${memW}%;background:var(--violet);"></div></div>
              </div>
            </td>
            <td><span class="pill pill-cyan">${esc(p.stat)}</span></td>
            <td>${esc(p.nice)}</td>
            ${
              isAdmin
                ? `<td>
                    <button class="btn btn-outline btn-xs" onclick="window.__renice(${p.pid})">Renice</button>
                    <button class="btn btn-danger btn-xs" onclick="window.__kill(${p.pid}, '${esc(p.name)}')">Kill</button>
                  </td>`
                : ""
            }
          </tr>`;
          })
          .join("")
      : `<tr><td colspan="8" class="muted">No matching processes.</td></tr>`;
  }

  document.querySelectorAll("[data-pfilter]").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.procChip = btn.dataset.pfilter;
      document.querySelectorAll("[data-pfilter]").forEach((b) => b.classList.toggle("active", b === btn));
      renderProcesses();
    })
  );

  document.querySelectorAll("th.sortable").forEach((th) =>
    th.addEventListener("click", () => {
      const k = th.dataset.sort;
      if (state.procSort.key === k) state.procSort.dir *= -1;
      else state.procSort = { key: k, dir: k === "name" || k === "user" ? 1 : -1 };
      renderProcesses();
    })
  );

  window.__kill = async (pid, name) => {
    if (!confirm(`Send SIGTERM to PID ${pid} (${name})?`)) return;
    try {
      const res = await api("/api/processes/kill", { method: "POST", body: JSON.stringify({ pid }) });
      toast(res.message || `Signal sent to PID ${pid}`);
      pushFeed(`Terminated process PID ${pid} (${name})`, "rose");
      loadProcesses();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  window.__renice = async (pid) => {
    const val = prompt(`Enter new nice value (-20 to 19) for PID ${pid}:`, "10");
    if (val === null) return;
    const nice = parseInt(val, 10);
    if (Number.isNaN(nice) || nice < -20 || nice > 19) return toast("Nice value must be between -20 and 19.", "err");
    try {
      const res = await api("/api/processes/renice", { method: "POST", body: JSON.stringify({ pid, nice }) });
      toast(res.message || `Updated nice for PID ${pid}`);
      pushFeed(`Reniced PID ${pid} -> ${nice}`, "amber");
      loadProcesses();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  $("proc-filter").addEventListener("input", renderProcesses);
  $("btn-refresh-procs").addEventListener("click", loadProcesses);

  // ---------------- OPTIMIZER ----------------
  async function runOptimizerAction(url) {
    try {
      const res = await api(url, { method: "POST" });
      const box = $("opt-output");
      box.textContent = JSON.stringify(res, null, 2);
      box.classList.remove("hidden");
      toast(res.message || "Optimization action completed.");
      pushFeed(res.message || "Maintenance action executed", "emerald");
    } catch (e) {
      toast(e.message, "err");
    }
  }

  $("btn-clear-cache").addEventListener("click", () => runOptimizerAction("/api/optimizer/clear-cache"));
  $("btn-clean-tmp").addEventListener("click", () => runOptimizerAction("/api/optimizer/clean-tmp"));

  $("btn-scan-files").addEventListener("click", async () => {
    const target = $("scan-path").value.trim();
    const tb = $("large-files-tbody");
    tb.innerHTML = `<tr><td colspan="2" class="muted">Scanning directory...</td></tr>`;
    try {
      const res = await api(`/api/optimizer/large-files?target=${encodeURIComponent(target)}`);
      const files = res.files || res.items || res.large_files || [];
      if (!files.length) {
        tb.innerHTML = `<tr><td colspan="2" class="muted">No large files reported in ${esc(res.target)}.</td></tr>`;
        return;
      }
      tb.innerHTML = files
        .map((f) => {
          if (typeof f === "string") return `<tr><td>-</td><td>${esc(f)}</td></tr>`;
          const sz = f.size || f.size_human || (f.size_mb ? `${f.size_mb} MB` : "-");
          const p = f.path || f.file || f.name || JSON.stringify(f);
          return `<tr><td class="amber"><strong>${esc(sz)}</strong></td><td>${esc(p)}</td></tr>`;
        })
        .join("");
    } catch (e) {
      tb.innerHTML = `<tr><td colspan="2" class="rose">${esc(e.message)}</td></tr>`;
    }
  });

  // ---------------- SECURITY, ALERTS & SETTINGS ----------------
  async function loadSecurityAudit() {
    try {
      const a = await api("/api/security/audit");
      const users = a.active_users || [];
      const ports = a.open_ports || [];
      $("audit-summary").innerHTML = [
        ["Firewall (UFW)", a.firewall_status],
        ["Active Sessions", users.length],
        ["Listening Ports", ports.length],
        ["Failed Auth Logs", a.failed_login_count],
      ]
        .map(([k, v]) => `<div class="kv-box"><div class="kv-k">${esc(k)}</div><div class="kv-v">${esc(v)}</div></div>`)
        .join("");

      $("ports-tbody").innerHTML = ports.length
        ? ports.map((p) => `<tr><td>${esc(p.proto)}</td><td><code>${esc(p.address)}</code></td></tr>`).join("")
        : `<tr><td colspan="2" class="muted">No listening ports captured.</td></tr>`;
    } catch (e) {
      toast(e.message, "err");
    }
  }

  async function loadAlerts() {
    try {
      const res = await api("/api/alerts");
      const isAdmin = state.user?.role === "admin";
      const items = res.items || [];
      $("alerts-tbody").innerHTML = items.length
        ? items
            .map(
              (a) => `
            <tr>
              <td>${esc(a.timestamp)}</td>
              <td><span class="pill ${a.severity === "CRITICAL" ? "pill-err" : "pill-warn"}">${esc(a.severity)}</span></td>
              <td>${esc(a.metric)}</td>
              <td>${esc(a.message)}</td>
              <td>${a.resolved ? '<span class="pill pill-ok">RESOLVED</span>' : '<span class="pill pill-err">ACTIVE</span>'}</td>
              ${
                isAdmin
                  ? `<td>${a.resolved ? "-" : `<button class="btn btn-outline btn-xs" onclick="window.__resolveAlert(${a.id})">Resolve</button>`}</td>`
                  : ""
              }
            </tr>`
            )
            .join("")
        : `<tr><td colspan="6" class="muted">No alerts recorded yet.</td></tr>`;
    } catch (e) {
      toast(e.message, "err");
    }
  }

  window.__resolveAlert = async (id) => {
    try {
      await api(`/api/alerts/${id}/resolve`, { method: "POST" });
      toast(`Alert #${id} resolved.`);
      loadAlerts();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  async function loadSettings() {
    try {
      const s = await api("/api/settings");
      $("set-cpu").value = s.cpu_limit;
      $("set-mem").value = s.mem_limit;
      $("set-disk").value = s.disk_limit;
      $("set-email").value = s.support_receiver_email;
    } catch {}
  }

  $("form-settings").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          cpu_limit: Number($("set-cpu").value),
          mem_limit: Number($("set-mem").value),
          disk_limit: Number($("set-disk").value),
          support_receiver_email: $("set-email").value.trim(),
        }),
      });
      toast("Alert thresholds & support receiver updated.");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btn-refresh-audit").addEventListener("click", loadSecurityAudit);
  $("btn-refresh-alerts").addEventListener("click", loadAlerts);

  // ---------------- REPORTS ----------------
  async function loadReports() {
    try {
      const res = await api("/api/reports");
      const items = res.items || [];
      $("reports-tbody").innerHTML = items.length
        ? items
            .map(
              (r) => `
            <tr>
              <td><strong>${esc(r.filename)}</strong></td>
              <td>${esc(r.size_kb)} KB</td>
              <td>${esc(r.created_at)}</td>
              <td><a class="btn btn-outline btn-xs" href="${esc(r.download_url)}?token=${encodeURIComponent(state.token)}" target="_blank">Download PDF</a></td>
            </tr>`
            )
            .join("")
        : `<tr><td colspan="4" class="muted">No reports generated yet.</td></tr>`;
    } catch (e) {
      toast(e.message, "err");
    }
  }

  $("btn-gen-pdf").addEventListener("click", async () => {
    const btn = $("btn-gen-pdf");
    btn.disabled = true;
    btn.textContent = "Generating PDF...";
    try {
      const res = await api("/api/reports/generate", { method: "POST" });
      toast(`Generated ${res.filename} (${res.size_kb} KB)`);
      pushFeed(`Generated PDF report: ${res.filename}`, "emerald");
      await loadReports();
      window.open(`${res.download_url}?token=${encodeURIComponent(state.token)}`, "_blank");
    } catch (e) {
      toast(e.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Generate New PDF Report";
    }
  });

  // ---------------- SUPPORT BOX ----------------
  async function loadTickets() {
    try {
      const res = await api("/api/support/tickets");
      const items = res.items || [];
      const isAdmin = state.user?.role === "admin";
      $("tickets-list").innerHTML = items.length
        ? items
            .map(
              (t) => `
            <div class="ticket-item">
              <div class="ticket-top">
                <strong>#${t.id} ${esc(t.subject)}</strong>
                <span class="pill ${t.status === "RESOLVED" ? "pill-ok" : t.status === "IN_PROGRESS" ? "pill-warn" : "pill-cyan"}">${esc(t.status)}</span>
              </div>
              <div class="muted small">@${esc(t.username)} (${esc(t.email)}) • ${esc(t.category)} • ${esc(t.created_at)}</div>
              <p class="mt-12" style="font-size:13px;">${esc(t.message)}</p>
              ${t.admin_reply ? `<div class="ticket-reply"><strong>Admin Reply:</strong> ${esc(t.admin_reply)}</div>` : ""}
              ${
                isAdmin
                  ? `<div class="inline-row mt-12">
                      <select id="tk-st-${t.id}">
                        <option value="OPEN" ${t.status === "OPEN" ? "selected" : ""}>OPEN</option>
                        <option value="IN_PROGRESS" ${t.status === "IN_PROGRESS" ? "selected" : ""}>IN_PROGRESS</option>
                        <option value="RESOLVED" ${t.status === "RESOLVED" ? "selected" : ""}>RESOLVED</option>
                      </select>
                      <input type="text" id="tk-rep-${t.id}" class="grow" placeholder="Write admin reply..." value="${esc(t.admin_reply || "")}" />
                      <button class="btn btn-primary btn-xs" onclick="window.__replyTicket(${t.id})">Save</button>
                    </div>`
                  : ""
              }
            </div>`
            )
            .join("")
        : `<div class="muted small">No support tickets found.</div>`;
    } catch (e) {
      toast(e.message, "err");
    }
  }

  window.__replyTicket = async (id) => {
    try {
      await api(`/api/support/tickets/${id}`, {
        method: "PUT",
        body: JSON.stringify({
          status: $(`tk-st-${id}`).value,
          admin_reply: $(`tk-rep-${id}`).value,
        }),
      });
      toast(`Ticket #${id} updated.`);
      loadTickets();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  $("form-ticket").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/support/tickets", {
        method: "POST",
        body: JSON.stringify({
          email: $("tk-email").value.trim(),
          category: $("tk-category").value,
          subject: $("tk-subject").value.trim(),
          message: $("tk-message").value.trim(),
        }),
      });
      toast(res.mail?.detail || "Support ticket submitted!");
      $("form-ticket").reset();
      loadTickets();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btn-refresh-tickets").addEventListener("click", loadTickets);

  // ---------------- ACCOUNT & SELF CHANGE ----------------
  $("form-profile").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/me/profile", {
        method: "PUT",
        body: JSON.stringify({
          full_name: $("prof-fullname").value.trim(),
          username: $("prof-username").value.trim(),
          phone: $("prof-phone").value.trim(),
          current_password: $("prof-curpass").value,
        }),
      });
      state.token = res.access_token;
      state.user = res.user;
      localStorage.setItem("sp_token", res.access_token);
      $("prof-curpass").value = "";
      applyRoleVisibility();
      toast(res.message || "Profile updated!");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("form-changepass").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/me/password", {
        method: "PUT",
        body: JSON.stringify({
          current_password: $("cp-current").value,
          new_password: $("cp-new").value,
        }),
      });
      $("form-changepass").reset();
      toast(res.message || "Password updated!");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  async function loadMyLogins() {
    try {
      const res = await api("/api/auth/login-history");
      const items = res.items || [];
      $("my-login-tbody").innerHTML = items.length
        ? items
            .map(
              (r) => `
            <tr>
              <td>${esc(r.timestamp)}</td>
              <td><span class="pill ${r.status === "SUCCESS" ? "pill-ok" : "pill-err"}">${esc(r.status)}</span></td>
              <td>${esc(r.reason)}</td>
              <td>${esc(r.ip_address)}</td>
              <td class="small muted">${esc((r.user_agent || "").slice(0, 48))}</td>
            </tr>`
            )
            .join("")
        : `<tr><td colspan="5" class="muted">No login records yet.</td></tr>`;
    } catch (e) {
      toast(e.message, "err");
    }
  }
  $("btn-refresh-my-logins").addEventListener("click", loadMyLogins);

  // ---------------- ADMIN CONSOLE ----------------
  async function loadAdminAll() {
    try {
      const [uRes, lRes, aRes] = await Promise.all([
        api("/api/admin/users"),
        api("/api/admin/login-history?limit=60"),
        api("/api/admin/audit-logs?limit=60"),
      ]);

      $("admin-users-tbody").innerHTML = (uRes.items || [])
        .map(
          (u) => `
        <tr>
          <td>${u.id}</td>
          <td>${esc(u.full_name)}</td>
          <td>@${esc(u.username)}</td>
          <td>${esc(u.phone)}</td>
          <td><span class="pill ${u.role === "admin" ? "pill-cyan" : "pill-ok"}">${esc(u.role)}</span></td>
          <td>${u.is_active ? '<span class="pill pill-ok">ACTIVE</span>' : '<span class="pill pill-err">SUSPENDED</span>'}</td>
          <td>
            <button class="btn btn-outline btn-xs" onclick="window.__toggleRole(${u.id}, '${u.role}')">Swap Role</button>
            <button class="btn btn-outline btn-xs" onclick="window.__toggleActive(${u.id}, ${u.is_active ? 1 : 0})">${u.is_active ? "Suspend" : "Activate"}</button>
            <button class="btn btn-danger btn-xs" onclick="window.__delUser(${u.id}, '${esc(u.username)}')">Delete</button>
          </td>
        </tr>`
        )
        .join("");

      $("admin-logins-tbody").innerHTML = (lRes.items || [])
        .map(
          (r) => `
        <tr>
          <td class="small">${esc(r.timestamp)}</td>
          <td>${esc(r.username_attempted)}</td>
          <td><span class="pill ${r.status === "SUCCESS" ? "pill-ok" : "pill-err"}">${esc(r.status)}</span></td>
          <td class="small">${esc(r.ip_address)}</td>
          <td class="small muted">${esc(r.reason)}</td>
        </tr>`
        )
        .join("");

      $("admin-audit-tbody").innerHTML = (aRes.items || [])
        .map(
          (a) => `
        <tr>
          <td class="small">${esc(a.timestamp || a.created_at)}</td>
          <td>${esc(a.actor || a.username)}</td>
          <td><span class="pill pill-cyan">${esc(a.action)}</span></td>
          <td class="small">${esc(a.target)}</td>
          <td class="small muted">${esc(a.details || a.detail || "")}</td>
        </tr>`
        )
        .join("");
    } catch (e) {
      toast(e.message, "err");
    }
  }

  $("form-admin-create").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/admin/users", {
        method: "POST",
        body: JSON.stringify({
          full_name: $("au-fullname").value.trim(),
          username: $("au-username").value.trim(),
          phone: $("au-phone").value.trim(),
          password: $("au-password").value,
          role: $("au-role").value,
        }),
      });
      $("form-admin-create").reset();
      toast("User created successfully.");
      loadAdminAll();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  window.__toggleRole = async (id, role) => {
    const next = role === "admin" ? "user" : "admin";
    try {
      await api(`/api/admin/users/${id}`, { method: "PUT", body: JSON.stringify({ role: next }) });
      toast(`Role changed to ${next}.`);
      loadAdminAll();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  window.__toggleActive = async (id, isActive) => {
    try {
      await api(`/api/admin/users/${id}`, { method: "PUT", body: JSON.stringify({ is_active: !isActive }) });
      toast(`Account ${isActive ? "suspended" : "activated"}.`);
      loadAdminAll();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  window.__delUser = async (id, uname) => {
    if (!confirm(`Permanently delete user @${uname}?`)) return;
    try {
      await api(`/api/admin/users/${id}`, { method: "DELETE" });
      toast(`Deleted @${uname}.`);
      loadAdminAll();
    } catch (e) {
      toast(e.message, "err");
    }
  };

  $("btn-refresh-admin").addEventListener("click", loadAdminAll);

  // ---------------- BOOTSTRAP ----------------
  async function boot() {
    if (!state.token) return;
    try {
      const res = await api("/api/auth/me");
      state.user = res.user;
      enterApp();
    } catch {
      logout();
    }
  }
  boot();
})();
