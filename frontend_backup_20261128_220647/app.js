(() => {
  const state = {
    token: localStorage.getItem("sp_token") || "",
    user: null,
    ws: null,
    wsTimer: null,
    history: [],
    processes: [],
    activeSection: "overview",
  };

  const $ = (id) => document.getElementById(id);
  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function toast(msg, type = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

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
    $("role-pill").textContent = state.user.role.toUpperCase();
    $("prof-fullname").value = state.user.full_name || "";
    $("prof-username").value = state.user.username || "";
    $("prof-phone").value = state.user.phone || "";
  }

  async function enterApp() {
    $("auth-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");
    applyRoleVisibility();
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
    state.activeSection = sec;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.section === sec));
    document.querySelectorAll(".panel-section").forEach((s) => s.classList.toggle("hidden", s.id !== `sec-${sec}`));
    const [t, sub] = TITLES[sec] || ["SysPulse OS", ""];
    $("page-title").textContent = t;
    $("page-subtitle").textContent = sub;

    if (sec === "processes") loadProcesses();
    if (sec === "security") { loadSecurityAudit(); loadAlerts(); loadSettings(); }
    if (sec === "reports") loadReports();
    if (sec === "support") loadTickets();
    if (sec === "account") loadMyLogins();
    if (sec === "admin" && state.user?.role === "admin") loadAdminAll();
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchSection(btn.dataset.section));
  });

  // ---------------- LIVE TELEMETRY & CHARTS ----------------
  async function loadInitialTelemetry() {
    try {
      const [live, hist] = await Promise.all([
        api("/api/metrics/live"),
        api("/api/metrics/history?limit=45"),
      ]);
      state.history = hist.items || [];
      renderSnapshot(live);
      drawCharts();
    } catch (e) {
      toast("Telemetry init failed: " + e.message, "err");
    }
  }

  function connectWS() {
    if (!state.token) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${location.host}/ws/metrics?token=${encodeURIComponent(state.token)}`;
    const badge = $("ws-badge");
    badge.textContent = "CONNECTING";
    badge.className = "pill pill-warn";

    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      badge.textContent = "LIVE";
      badge.className = "pill pill-ok";
    };

    ws.onmessage = (ev) => {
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
          if (state.history.length > 50) state.history.shift();
          drawCharts();
        }
      } catch {}
    };

    ws.onclose = () => {
      if (!state.token) return;
      badge.textContent = "RECONNECTING";
      badge.className = "pill pill-err";
      state.wsTimer = setTimeout(connectWS, 3000);
    };
  }

  function renderSnapshot(snap) {
    const m = snap.metrics || {};
    const sys = m.system || {};
    const cpu = m.cpu || {};
    const mem = m.memory || {};
    const disk = m.disk || {};
    const net = m.network || {};
    const diag = snap.diagnostics || {};

    $("sidebar-host").textContent = sys.hostname || "linux-host";

    const score = diag.health_score ?? "--";
    $("kpi-health").textContent = `${score}/100`;
    $("kpi-health").className = `kpi-value ${score >= 80 ? "emerald" : score >= 55 ? "amber" : "rose"}`;
    $("kpi-health-status").textContent = diag.status || "OK";

    $("kpi-cpu").textContent = `${Number(cpu.percent || 0).toFixed(1)}%`;
    $("kpi-load").textContent = `Load: ${cpu.load_1m ?? 0} / ${cpu.load_5m ?? 0} / ${cpu.load_15m ?? 0}`;

    $("kpi-mem").textContent = `${Number(mem.percent || 0).toFixed(1)}%`;
    $("kpi-mem-sub").textContent = `${mem.used_mb ?? 0} / ${mem.total_mb ?? 0} MB (Swap ${mem.swap_pct ?? 0}%)`;

    $("kpi-disk").textContent = `${Number(disk.root_percent || 0).toFixed(1)}%`;
    $("kpi-disk-sub").textContent = `${disk.root_used_gb ?? 0} / ${disk.root_total_gb ?? 0} GB`;

    $("kpi-net").textContent = `${Number(net.rx_kbps || 0).toFixed(1)} KB/s`;
    $("kpi-net-sub").textContent = `RX ${net.rx_kbps ?? 0} | TX ${net.tx_kbps ?? 0} KB/s`;

    const unresolved = snap.unresolved_alerts || 0;
    const ap = $("alert-pill");
    ap.textContent = `${unresolved} Alert${unresolved === 1 ? "" : "s"}`;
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
  }

  function drawLineChart(canvasId, series, maxYOverride = null, unit = "%") {
    const canvas = $(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    const pad = { l: 42, r: 14, t: 14, b: 24 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    let maxY = maxYOverride;
    if (!maxY) {
      let peak = 10;
      series.forEach((s) => s.data.forEach((v) => { if (v > peak) peak = v; }));
      maxY = Math.ceil(peak * 1.25);
    }

    ctx.strokeStyle = "#1e2d4d";
    ctx.fillStyle = "#64748b";
    ctx.font = "11px sans-serif";
    ctx.lineWidth = 1;

    for (let i = 0; i <= 4; i++) {
      const val = (maxY * i) / 4;
      const y = pad.t + ph - (i / 4) * ph;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + pw, y);
      ctx.stroke();
      ctx.fillText(`${Math.round(val)}${unit}`, 4, y + 4);
    }

    const n = series[0]?.data?.length || 0;
    if (n < 2) {
      ctx.fillStyle = "#94a3b8";
      ctx.fillText("Collecting live telemetry samples...", pad.l + 20, pad.t + ph / 2);
      return;
    }

    series.forEach((s) => {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      s.data.forEach((v, idx) => {
        const x = pad.l + (idx / (n - 1)) * pw;
        const clamped = Math.max(0, Math.min(maxY, Number(v) || 0));
        const y = pad.t + ph - (clamped / maxY) * ph;
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
  }

  function drawCharts() {
    const pts = state.history.slice(-45);
    drawLineChart(
      "chart-resources",
      [
        { color: "#22d3ee", data: pts.map((p) => p.cpu_pct) },
        { color: "#a78bfa", data: pts.map((p) => p.mem_pct) },
        { color: "#34d399", data: pts.map((p) => p.disk_pct) },
      ],
      100,
      "%"
    );
    drawLineChart(
      "chart-network",
      [
        { color: "#22d3ee", data: pts.map((p) => p.net_rx_kbps) },
        { color: "#fbbf24", data: pts.map((p) => p.net_tx_kbps) },
      ],
      null,
      ""
    );
  }

  // ---------------- PROCESSES ----------------
  async function loadProcesses() {
    try {
      const res = await api("/api/processes?limit=35");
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
    const rows = state.processes.filter(
      (p) => !q || String(p.pid).includes(q) || String(p.name).toLowerCase().includes(q) || String(p.user).toLowerCase().includes(q)
    );
    $("proc-tbody").innerHTML = rows
      .map(
        (p) => `
      <tr>
        <td>${esc(p.pid)}</td>
        <td>${esc(p.user)}</td>
        <td><strong>${esc(p.name)}</strong></td>
        <td class="${p.cpu >= 50 ? "rose" : "cyan"}">${esc(p.cpu)}%</td>
        <td>${esc(p.mem)}%</td>
        <td>${esc(p.stat)}</td>
        <td>${esc(p.nice)}</td>
        ${
          isAdmin
            ? `<td>
                <button class="btn btn-outline btn-xs" onclick="window.__renice(${p.pid})">Renice</button>
                <button class="btn btn-danger btn-xs" onclick="window.__kill(${p.pid}, '${esc(p.name)}')">Kill</button>
              </td>`
            : ""
        }
      </tr>`
      )
      .join("");
  }

  window.__kill = async (pid, name) => {
    if (!confirm(`Send SIGTERM to PID ${pid} (${name})?`)) return;
    try {
      const res = await api("/api/processes/kill", { method: "POST", body: JSON.stringify({ pid }) });
      toast(res.message || `Signal sent to PID ${pid}`);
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
    } catch (e) {
      toast(e.message, "err");
    }
  }

  $("btn-clear-cache").addEventListener("click", () => runOptimizerAction("/api/optimizer/clear-cache"));
  $("btn-clean-tmp").addEventListener("click", () => runOptimizerAction("/api/optimizer/clean-tmp"));

  $("btn-scan-files").addEventListener("click", async () => {
    const target = $("scan-path").value.trim();
    const tb = $("large-files-tbody");
    tb.innerHTML = `<tr><td colspan="2" class="muted">Scanning...</td></tr>`;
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
        ? ports.map((p) => `<tr><td>${esc(p.proto)}</td><td>${esc(p.address)}</td></tr>`).join("")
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
