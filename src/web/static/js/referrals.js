// Raushonix Referral Hub Client Controller

document.addEventListener("DOMContentLoaded", () => {
  const state = {
    selectedCompanies: new Set(),
    selectedUrls: new Set(),
    trackMode: "auto",
    execMode: "approval",
    pendingApproval: null,
    approvalSelectedTrack: "software_dev",
    dirCompany: "",
    dirPage: 1,
    dirPageSize: 50,
    dirTotal: 0,
    companies: [],
    templates: [],
    config: null,
    previewTrack: "software_dev",
    focusedTemplateIdx: 0,
    ws: null,
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg, type = "success") {
    const c = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast-pill ${type === "success" ? "success" : "danger"}`;
    el.innerHTML = `<span>${type === "success" ? "⚡" : "⚠️"}</span><span>${escapeHtml(msg)}</span>`;
    c.appendChild(el);
    setTimeout(() => el.remove(), 4500);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success === false) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  // ---------------- TABS ----------------
  const tabBtns = document.querySelectorAll(".nav-tab-btn[data-tab]");
  const tabViews = document.querySelectorAll(".tab-view");

  function switchTab(tabId) {
    tabBtns.forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
    tabViews.forEach(v => v.classList.toggle("active", v.id === tabId));
    if (tabId === "tab-connections") {
      loadCompanies();
      loadConnections();
    } else if (tabId === "tab-templates") {
      loadTemplates();
    } else if (tabId === "tab-resumes") {
      loadConfig();
    } else if (tabId === "tab-ledger") {
      loadLedger();
    } else if (tabId === "tab-campaign") {
      loadCompanies();
    }
  }

  tabBtns.forEach(btn => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

  // ---------------- STATUS & TELEMETRY ----------------
  async function refreshStatus() {
    try {
      const data = await api("/api/referrals/status");
      const s = data.stats || {};
      document.getElementById("nav-conn-count").textContent = s.working_connections ?? s.total_connections ?? 0;
      document.getElementById("kpi-total-conn").textContent = s.working_connections ?? s.total_connections ?? 0;
      document.getElementById("kpi-total-comp").textContent = s.total_companies ?? 0;
      document.getElementById("kpi-sw-pool").textContent = s.software_connections ?? 0;
      document.getElementById("kpi-cy-pool").textContent = s.cybersecurity_connections ?? 0;
      document.getElementById("kpi-total-sent").textContent = s.total_sent ?? 0;
      const stuStats = document.getElementById("dir-student-stats");
      if (stuStats) {
        stuStats.textContent = `${s.working_connections ?? 0} working pros · ${s.student_connections ?? 0} students hidden`;
      }
      document.getElementById("lbl-sent-today").textContent = s.sent_today ?? 0;
      document.getElementById("lbl-daily-cap").textContent = data.limits?.daily_cap ?? 25;

      const authBtn = document.getElementById("btn-linkedin-auth");
      const authLbl = document.getElementById("lbl-linkedin-auth");
      if (data.linkedin_logged_in) {
        authBtn.className = "chip-status chip-status-success";
        authLbl.textContent = "LinkedIn: Authenticated";
      } else {
        authBtn.className = "chip-status chip-status-danger";
        authLbl.textContent = "LinkedIn: Click to Login";
      }

      const swRes = data.resumes?.software_dev;
      const cyRes = data.resumes?.cybersecurity;
      if (swRes) {
        document.getElementById("pill-sw-name").textContent = swRes.exists ? swRes.attachment_name.slice(0, 22) : "PDF missing";
      }
      if (cyRes) {
        document.getElementById("pill-cy-name").textContent = cyRes.exists ? cyRes.attachment_name.slice(0, 22) : "PDF missing";
      }

      applyEngineState({
        status: data.engine_status,
        stats: data.campaign_stats,
        current: data.current_recipient,
        pending_approval: data.pending_approval,
      });
    } catch (e) {
      console.error(e);
    }
  }

  function renderPendingApproval(pa) {
    const card = document.getElementById("approval-action-card");
    if (!pa) {
      state.pendingApproval = null;
      card.classList.remove("is-visible");
      return;
    }
    const isNewItem = !state.pendingApproval ||
      state.pendingApproval.profile_url !== pa.profile_url ||
      state.pendingApproval.index !== pa.index;
    state.pendingApproval = pa;
    card.classList.add("is-visible");
    document.getElementById("appr-progress").textContent = `${pa.index}/${pa.total}`;
    document.getElementById("appr-person-meta").textContent =
      `${pa.full_name} — ${pa.position || "Connection"} @ ${pa.company || "Company"}`;
    document.getElementById("appr-tpl-badge").textContent = pa.template_name || "Template";
    document.getElementById("appr-sw-file").textContent = pa.sw_resume_name || "Software_Developer_Resume.pdf";
    document.getElementById("appr-cy-file").textContent = pa.cy_resume_name || "Cybersecurity_Resume.pdf";

    if (isNewItem) {
      state.approvalSelectedTrack = pa.track === "cybersecurity" ? "cybersecurity" : "software_dev";
      document.getElementById("appr-msg-textarea").value = pa.message || "";
      document.getElementById("appr-chk-lock-resume").checked = !!pa.locked_track;
      updateApprovalTrackButtons();
    }
  }

  function updateApprovalTrackButtons() {
    const swBtn = document.getElementById("appr-btn-sw");
    const cyBtn = document.getElementById("appr-btn-cy");
    swBtn.classList.toggle("is-active-emerald", state.approvalSelectedTrack === "software_dev");
    cyBtn.classList.toggle("is-active-emerald", state.approvalSelectedTrack === "cybersecurity");
  }

  function applyEngineState(payload) {
    const st = payload.status || "idle";
    const active = st !== "idle";
    document.getElementById("btn-stop-top").style.display = active ? "inline-flex" : "none";
    const panel = document.getElementById("live-runner-panel");
    if (active || (payload.stats && payload.stats.processed > 0)) {
      panel.style.display = "block";
    }
    document.getElementById("live-engine-status").textContent = st.toUpperCase();
    document.getElementById("draft-action-banner").classList.toggle("is-visible", st === "waiting_draft");
    renderPendingApproval(st === "waiting_approval" ? payload.pending_approval : null);

    const cur = payload.current || {};
    document.getElementById("live-recipient-state").textContent = cur.state || "Ready";
    document.getElementById("live-rec-name").textContent = cur.name || "--";
    document.getElementById("live-rec-meta").textContent = [cur.position, cur.company].filter(Boolean).join(" @ ") || "--";
    const trackEl = document.getElementById("live-rec-track");
    const isCy = (cur.track || "").toLowerCase().includes("cyber");
    trackEl.className = `track-badge ${isCy ? "track-cy" : "track-sw"}`;
    trackEl.textContent = cur.track || "--";
    document.getElementById("live-rec-tpl").textContent = cur.template_name || "--";
    document.getElementById("live-rec-resume").textContent = cur.resume_name || "--";
    document.getElementById("live-rec-msg").textContent = cur.message_preview || "--";

    const cs = payload.stats || {};
    document.getElementById("stat-proc").textContent = `${cs.processed ?? 0}/${cs.total ?? 0}`;
    document.getElementById("stat-sent").textContent = cs.sent ?? 0;
    document.getElementById("stat-skip").textContent = cs.skipped ?? 0;
    document.getElementById("stat-fail").textContent = cs.failed ?? 0;
  }

  function appendLog(line) {
    const box = document.getElementById("ref-console");
    const div = document.createElement("div");
    div.textContent = line;
    if (line.includes("✅")) div.style.color = "#34d399";
    else if (line.includes("❌") || line.includes("🛑")) div.style.color = "#fb7185";
    else if (line.includes("⚠️") || line.includes("⏭️")) div.style.color = "#fbbf24";
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/referrals`);
    state.ws = ws;
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "init") {
        document.getElementById("ref-console").innerHTML = "";
        (msg.logs || []).forEach(appendLog);
        applyEngineState(msg);
      } else if (msg.type === "log") {
        appendLog(msg.text);
      } else if (msg.type === "state") {
        applyEngineState(msg);
      } else if (msg.type === "sync_done" || msg.type === "campaign_done") {
        refreshStatus();
        loadCompanies();
        loadConnections();
        loadLedger();
      }
    };
    ws.onclose = () => setTimeout(connectWS, 2500);
  }

  setInterval(() => {
    const panel = document.getElementById("live-runner-panel");
    if (panel.style.display === "none") return;
    const img = new Image();
    img.onload = () => {
      const el = document.getElementById("ref-live-img");
      el.src = img.src;
      el.style.display = "block";
      document.getElementById("ref-live-placeholder").style.display = "none";
    };
    img.src = `/api/live-preview?t=${Date.now()}`;
  }, 1800);

  document.getElementById("btn-linkedin-auth").addEventListener("click", async () => {
    try {
      await api("/api/referrals/login", { method: "POST", body: "{}" });
      showToast("Opened LinkedIn browser window — log in there to authenticate.");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  // ---------------- CAMPAIGN LAUNCHPAD ----------------
  function renderCompanyChips() {
    const box = document.getElementById("campaign-company-chips");
    const q = (document.getElementById("input-comp-chip-filter").value || "").trim().toLowerCase();
    const list = state.companies.filter(c => !q || c.company.toLowerCase().includes(q));
    if (!list.length) {
      box.innerHTML = `<span style="font-size:12px;color:var(--text-tertiary);">No matching companies found. Import Connections.csv or sync LinkedIn first.</span>`;
      return;
    }
    box.innerHTML = list.slice(0, 120).map(c => {
      const sel = state.selectedCompanies.has(c.company) ? "selected" : "";
      return `<button type="button" class="company-chip ${sel}" data-comp="${escapeHtml(c.company)}">
        <span>${escapeHtml(c.company)}</span>
        <span class="cnt">${c.remaining_count}/${c.total_connections}</span>
      </button>`;
    }).join("");

    box.querySelectorAll(".company-chip").forEach(btn => {
      btn.addEventListener("click", () => {
        const comp = btn.dataset.comp;
        if (state.selectedCompanies.has(comp)) state.selectedCompanies.delete(comp);
        else state.selectedCompanies.add(comp);
        updateSelectedCompanyBadge();
        renderCompanyChips();
      });
    });
  }

  function updateSelectedCompanyBadge() {
    const n = state.selectedCompanies.size;
    document.getElementById("lbl-comp-selected-count").textContent = n ? `${n} company(s) selected` : "All Companies";
  }

  document.getElementById("input-comp-chip-filter").addEventListener("input", renderCompanyChips);
  document.getElementById("btn-pick-5-companies").addEventListener("click", () => {
    const eligible = state.companies.filter(c => (c.remaining_count || 0) > 0 && c.company);
    const pool = eligible.length >= 5 ? eligible : state.companies.filter(c => c.company);
    if (!pool.length) {
      showToast("Import Connections.csv or sync LinkedIn first to load companies.", "danger");
      return;
    }
    state.selectedCompanies.clear();
    pool.slice(0, 5).forEach(c => state.selectedCompanies.add(c.company));
    updateSelectedCompanyBadge();
    renderCompanyChips();
    showToast(`Selected ${state.selectedCompanies.size} different companies!`);
  });
  document.getElementById("btn-clear-selected-companies").addEventListener("click", () => {
    state.selectedCompanies.clear();
    updateSelectedCompanyBadge();
    renderCompanyChips();
  });

  function updateSelectedUrlsBanner() {
    const b = document.getElementById("selected-urls-banner");
    const n = state.selectedUrls.size;
    b.style.display = n ? "flex" : "none";
    document.getElementById("lbl-selected-urls-count").textContent = n;
    document.getElementById("lbl-checked-count").textContent = n;
  }

  document.getElementById("btn-clear-selected-urls").addEventListener("click", () => {
    state.selectedUrls.clear();
    updateSelectedUrlsBanner();
    loadConnections();
  });

  document.querySelectorAll("#track-mode-pills .mode-pill").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#track-mode-pills .mode-pill").forEach(b => b.classList.remove("is-active-emerald"));
      btn.classList.add("is-active-emerald");
      state.trackMode = btn.dataset.trackMode;
    });
  });

  document.querySelectorAll("#exec-mode-pills .mode-pill").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#exec-mode-pills .mode-pill").forEach(b => b.classList.remove("is-active"));
      btn.classList.add("is-active");
      state.execMode = btn.dataset.execMode;
    });
  });

  document.getElementById("camp-per-company").addEventListener("input", e => {
    document.getElementById("lbl-per-company").textContent = e.target.value;
  });
  document.getElementById("camp-limit").addEventListener("input", e => {
    document.getElementById("lbl-batch-limit").textContent = e.target.value;
  });

  function collectCampaignParams() {
    return {
      companies: Array.from(state.selectedCompanies),
      profile_urls: Array.from(state.selectedUrls),
      track_mode: state.trackMode,
      track_filter: document.getElementById("camp-track-filter").value,
      persona_filter: document.getElementById("camp-persona-filter").value,
      spread_companies: document.getElementById("camp-spread-companies").checked,
      skip_contacted: document.getElementById("camp-skip-contacted").checked,
      role_override: document.getElementById("camp-role-override").value,
      job_id: document.getElementById("camp-job-id").value,
      per_company: parseInt(document.getElementById("camp-per-company").value, 10),
      limit: parseInt(document.getElementById("camp-limit").value, 10),
      mode: state.execMode,
    };
  }

  document.getElementById("btn-preview-plan").addEventListener("click", async () => {
    try {
      const res = await api("/api/referrals/preview-batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectCampaignParams()),
      });
      const tbody = document.getElementById("preview-plan-tbody");
      document.getElementById("preview-queue-count").textContent = `${res.total} Queued`;
      if (!res.items.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text-tertiary);padding:26px;">No matching connections found. Import Connections.csv or relax filters.</td></tr>`;
        return;
      }
      tbody.innerHTML = res.items.map((it, idx) => {
        const isCy = it.track === "cybersecurity";
        const cycleTag = it.cycle_index > 0 ? `<span style="font-size:10px;color:#fbbf24;"> (Cycle ${it.cycle_index + 1})</span>` : "";
        return `<tr>
          <td>${idx + 1}</td>
          <td>
            <div style="font-weight:700;"><a href="${escapeHtml(it.profile_url)}" target="_blank" style="color:#fff;text-decoration:none;">${escapeHtml(it.full_name)}</a></div>
            <div style="font-size:11px;color:var(--text-tertiary);">${escapeHtml(it.position || "Connection")}</div>
          </td>
          <td><b>${escapeHtml(it.company || "—")}</b></td>
          <td><span class="chip-status chip-status-neutral" style="font-size:10.5px;">${escapeHtml(it.persona)}</span></td>
          <td>
            <span class="track-badge ${isCy ? "track-cy" : "track-sw"}">${isCy ? "🛡️ Cybersecurity" : "💻 Software Dev"}</span>
            <div style="font-size:10.5px;color:#94a3b8;margin-top:4px;">📎 ${escapeHtml(it.resume_name)}</div>
          </td>
          <td><span class="tpl-badge">${escapeHtml(it.template_name)}</span>${cycleTag}</td>
          <td style="min-width:280px;max-width:430px;"><div class="msg-preview-box">${escapeHtml(it.message)}</div></td>
        </tr>`;
      }).join("");
      showToast(`Preview generated for ${res.total} recipient(s).`);
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  // Pre-Launch Confirmation Modal + Pre-Send Approval Handlers
  function setModalTrackPills() {
    document.querySelectorAll("#modal-track-pills .mode-pill").forEach(b => {
      b.classList.toggle("is-active-emerald", b.dataset.modalTrack === state.trackMode);
    });
  }

  async function renderPrelaunchModal() {
    const params = collectCampaignParams();
    setModalTrackPills();
    const res = await api("/api/referrals/preview-batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
    if (!res.items.length) {
      throw new Error("No matching connections found (import CSV or relax filters first).");
    }
    const modeLabel = {
      approval: "Ask Before Each Send (Approve message & resume per person)",
      dry_run: "Dry Run (Simulation only)",
      draft: "Draft Mode (Fill + PDF in browser, wait for click)",
      auto: "Auto Send (Send DM + PDF with human delay)",
    }[params.mode] || params.mode;

    document.getElementById("prelaunch-summary").textContent =
      `${res.total} recipient(s) across ${res.distinct_companies} company(s) · Mode: ${modeLabel}`;
    document.getElementById("prelaunch-mode-note").textContent =
      `Today sent: ${res.sent_today}/${res.daily_cap} · Ready to run ${res.total} item(s).`;

    const compBox = document.getElementById("prelaunch-companies-badges");
    compBox.innerHTML = Object.entries(res.companies_summary || {}).map(([comp, cnt]) =>
      `<span class="chip-status chip-status-neutral" style="font-size:11px;">🏢 ${escapeHtml(comp)} (${cnt})</span>`
    ).join("");

    const msgBox = document.getElementById("prelaunch-messages-list");
    msgBox.innerHTML = res.items.slice(0, 10).map((it, idx) => {
      const isCy = it.track === "cybersecurity";
      return `<div style="background:rgba(15,23,42,0.75);border:1px solid var(--border-subtle);border-radius:10px;padding:10px 12px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
          <div style="font-size:12.5px;"><b>#${idx + 1} ${escapeHtml(it.full_name)}</b> · ${escapeHtml(it.company || "—")} <span style="color:var(--text-tertiary);">(${escapeHtml(it.position || "")})</span></div>
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="track-badge ${isCy ? "track-cy" : "track-sw"}">${isCy ? "🛡️ Cyber" : "💻 SW Dev"}: ${escapeHtml(it.resume_name)}</span>
            <span class="tpl-badge">${escapeHtml(it.template_name)}</span>
          </div>
        </div>
        <div class="msg-preview-box">${escapeHtml(it.message)}</div>
      </div>`;
    }).join("") + (res.total > 10 ? `<div style="font-size:11.5px;color:var(--text-tertiary);text-align:center;">+ ${res.total - 10} more recipient(s) in queue...</div>` : "");
  }

  document.getElementById("btn-launch-campaign").addEventListener("click", async () => {
    try {
      await renderPrelaunchModal();
      document.getElementById("prelaunch-modal").classList.add("is-open");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.querySelectorAll("#modal-track-pills .mode-pill").forEach(btn => {
    btn.addEventListener("click", async () => {
      state.trackMode = btn.dataset.modalTrack;
      document.querySelectorAll("#track-mode-pills .mode-pill").forEach(b => {
        b.classList.toggle("is-active-emerald", b.dataset.trackMode === state.trackMode);
      });
      try {
        await renderPrelaunchModal();
      } catch (e) {
        showToast(e.message, "danger");
      }
    });
  });

  function closePrelaunchModal() {
    document.getElementById("prelaunch-modal").classList.remove("is-open");
  }
  document.getElementById("btn-close-prelaunch").addEventListener("click", closePrelaunchModal);
  document.getElementById("btn-cancel-prelaunch").addEventListener("click", closePrelaunchModal);

  document.getElementById("btn-confirm-launch").addEventListener("click", async () => {
    try {
      const params = collectCampaignParams();
      await api("/api/referrals/campaign/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
      });
      closePrelaunchModal();
      document.getElementById("live-runner-panel").style.display = "block";
      showToast(`Referral campaign started (${params.mode})!`);
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.getElementById("appr-btn-sw").addEventListener("click", () => {
    state.approvalSelectedTrack = "software_dev";
    updateApprovalTrackButtons();
    if (state.pendingApproval?.sw_message) {
      document.getElementById("appr-msg-textarea").value = state.pendingApproval.sw_message;
    }
  });

  document.getElementById("appr-btn-cy").addEventListener("click", () => {
    state.approvalSelectedTrack = "cybersecurity";
    updateApprovalTrackButtons();
    if (state.pendingApproval?.cy_message) {
      document.getElementById("appr-msg-textarea").value = state.pendingApproval.cy_message;
    }
  });

  document.getElementById("appr-btn-reset-msg").addEventListener("click", () => {
    if (!state.pendingApproval) return;
    document.getElementById("appr-msg-textarea").value =
      state.approvalSelectedTrack === "cybersecurity"
        ? (state.pendingApproval.cy_message || "")
        : (state.pendingApproval.sw_message || "");
  });

  document.getElementById("appr-btn-send").addEventListener("click", async () => {
    try {
      await api("/api/referrals/campaign/approve-step", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "send",
          track: state.approvalSelectedTrack,
          message: document.getElementById("appr-msg-textarea").value,
          lock_same_resume: document.getElementById("appr-chk-lock-resume").checked,
        }),
      });
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.getElementById("appr-btn-skip").addEventListener("click", async () => {
    try {
      await api("/api/referrals/campaign/approve-step", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "skip" }),
      });
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  async function stopCampaign() {
    await api("/api/referrals/campaign/stop", { method: "POST", body: "{}" });
    showToast("Stop requested.");
  }
  document.getElementById("btn-stop-campaign").addEventListener("click", stopCampaign);
  document.getElementById("btn-stop-top").addEventListener("click", stopCampaign);

  document.getElementById("btn-draft-send").addEventListener("click", async () => {
    await api("/api/referrals/campaign/confirm-draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "send" }),
    });
  });
  document.getElementById("btn-draft-skip").addEventListener("click", async () => {
    await api("/api/referrals/campaign/confirm-draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "skip" }),
    });
  });

  // ---------------- CONNECTIONS DIRECTORY ----------------
  async function loadCompanies() {
    try {
      const q = (document.getElementById("dir-company-search")?.value || "").trim();
      const excl = document.getElementById("dir-exclude-students")?.checked ?? true;
      const res = await api(`/api/referrals/companies?q=${encodeURIComponent(q)}&limit=400&exclude_students=${excl}`);
      state.companies = res.companies || [];
      renderCompanyChips();
      renderDirectoryCompanies();
    } catch (e) {
      console.error(e);
    }
  }

  function renderDirectoryCompanies() {
    const box = document.getElementById("dir-companies-list");
    if (!state.companies.length) {
      box.innerHTML = `<div style="font-size:12px;color:var(--text-tertiary);padding:12px;">No companies yet. Import Connections.csv or sync LinkedIn.</div>`;
      return;
    }
    box.innerHTML = state.companies.map(c => {
      const active = state.dirCompany === c.company ? "active" : "";
      return `<div class="company-list-item ${active}" data-comp="${escapeHtml(c.company)}">
        <div style="min-width:0;">
          <div style="font-weight:700;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(c.company)}</div>
          <div style="font-size:10.5px;color:var(--text-tertiary);">💻 ${c.software_count} · 🛡️ ${c.cyber_count} · Sent ${c.sent_count}</div>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
          <span class="chip-status chip-status-neutral" style="padding:2px 8px;font-size:10.5px;">${c.total_connections}</span>
          <button type="button" class="btn-target-comp btn-core btn-outline-slate" data-comp="${escapeHtml(c.company)}" title="Target in Campaign" style="padding:3px 7px;font-size:11px;">🎯</button>
        </div>
      </div>`;
    }).join("");

    box.querySelectorAll(".company-list-item").forEach(row => {
      row.addEventListener("click", (ev) => {
        if (ev.target.closest(".btn-target-comp")) return;
        state.dirCompany = row.dataset.comp;
        state.dirPage = 1;
        renderDirectoryCompanies();
        loadConnections();
      });
    });
    box.querySelectorAll(".btn-target-comp").forEach(btn => {
      btn.addEventListener("click", () => {
        state.selectedCompanies.add(btn.dataset.comp);
        updateSelectedCompanyBadge();
        renderCompanyChips();
        switchTab("tab-campaign");
        showToast(`Added ${btn.dataset.comp} to Campaign Targets!`);
      });
    });
  }

  document.getElementById("dir-company-search").addEventListener("input", loadCompanies);
  document.getElementById("btn-all-companies-filter").addEventListener("click", () => {
    state.dirCompany = "";
    state.dirPage = 1;
    renderDirectoryCompanies();
    loadConnections();
  });

  async function loadConnections() {
    try {
      const q = (document.getElementById("dir-search").value || "").trim();
      const track = document.getElementById("dir-track-filter").value;
      const contacted = document.getElementById("dir-contacted-filter").value;
      const excl = document.getElementById("dir-exclude-students")?.checked ?? true;
      const expBtn = document.getElementById("btn-export-directory");
      if (expBtn) expBtn.href = `/api/referrals/connections/export?exclude_students=${excl}`;
      const expCompBtn = document.getElementById("btn-export-companies");
      if (expCompBtn) expCompBtn.href = `/api/referrals/companies/export?exclude_students=${excl}`;
      const url = `/api/referrals/connections?q=${encodeURIComponent(q)}&company=${encodeURIComponent(state.dirCompany)}&track=${track}&contacted=${contacted}&exclude_students=${excl}&page=${state.dirPage}&page_size=${state.dirPageSize}`;
      const res = await api(url);
      state.dirTotal = res.total || 0;

      const tbody = document.getElementById("dir-connections-tbody");
      if (!res.items.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text-tertiary);padding:28px;">No connections match this filter.</td></tr>`;
      } else {
        tbody.innerHTML = res.items.map(it => {
          const checked = state.selectedUrls.has(it.profile_url) ? "checked" : "";
          const effCy = it.effective_track === "cybersecurity";
          const statusHtml = it.last_sent_at
            ? `<span class="chip-status chip-status-success" style="font-size:10.5px;">✅ Sent</span><div style="font-size:10px;color:#94a3b8;margin-top:2px;">${escapeHtml(it.last_template || "")}</div>`
            : `<span class="chip-status chip-status-neutral" style="font-size:10.5px;">Pending</span>`;
          return `<tr>
            <td><input type="checkbox" class="conn-row-chk" data-url="${escapeHtml(it.profile_url)}" ${checked}></td>
            <td>
              <a href="${escapeHtml(it.profile_url)}" target="_blank" style="color:#fff;font-weight:700;text-decoration:none;">${escapeHtml(it.full_name)} ↗</a>
              <div style="font-size:10.5px;color:var(--text-tertiary);">${escapeHtml(it.source)}</div>
            </td>
            <td><b>${escapeHtml(it.company || "—")}</b></td>
            <td style="max-width:260px;">${escapeHtml(it.position || it.headline || "—")}</td>
            <td><span class="chip-status chip-status-neutral" style="font-size:10.5px;">${escapeHtml(it.persona)}</span></td>
            <td>
              <select class="input-control sel-row-track" data-url="${escapeHtml(it.profile_url)}" style="padding:4px 7px;font-size:11.5px;width:145px;">
                <option value="auto" ${it.track === "auto" ? "selected" : ""}>Auto (${effCy ? "Cyber" : "SW Dev"})</option>
                <option value="software_dev" ${it.track === "software_dev" ? "selected" : ""}>💻 Software Dev</option>
                <option value="cybersecurity" ${it.track === "cybersecurity" ? "selected" : ""}>🛡️ Cybersecurity</option>
              </select>
            </td>
            <td>${statusHtml}</td>
          </tr>`;
        }).join("");

        tbody.querySelectorAll(".conn-row-chk").forEach(chk => {
          chk.addEventListener("change", () => {
            if (chk.checked) state.selectedUrls.add(chk.dataset.url);
            else state.selectedUrls.delete(chk.dataset.url);
            updateSelectedUrlsBanner();
          });
        });

        tbody.querySelectorAll(".sel-row-track").forEach(sel => {
          sel.addEventListener("change", async () => {
            try {
              await api("/api/referrals/connections/update-track", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ track: sel.value, profile_urls: [sel.dataset.url] }),
              });
              refreshStatus();
              showToast("Track updated.");
            } catch (e) {
              showToast(e.message, "danger");
            }
          });
        });
      }

      const start = state.dirTotal ? (state.dirPage - 1) * state.dirPageSize + 1 : 0;
      const end = Math.min(state.dirTotal, state.dirPage * state.dirPageSize);
      document.getElementById("dir-pagination-info").textContent = `Showing ${start}–${end} of ${state.dirTotal}`;
    } catch (e) {
      console.error(e);
    }
  }

  ["dir-search", "dir-track-filter", "dir-contacted-filter"].forEach(id => {
    document.getElementById(id).addEventListener("input", () => {
      state.dirPage = 1;
      loadConnections();
    });
  });

  document.getElementById("dir-exclude-students")?.addEventListener("change", () => {
    state.dirPage = 1;
    loadCompanies();
    loadConnections();
  });

  document.getElementById("btn-prev-page").addEventListener("click", () => {
    if (state.dirPage > 1) { state.dirPage--; loadConnections(); }
  });
  document.getElementById("btn-next-page").addEventListener("click", () => {
    if (state.dirPage * state.dirPageSize < state.dirTotal) { state.dirPage++; loadConnections(); }
  });

  document.getElementById("chk-select-all-conn").addEventListener("change", (e) => {
    document.querySelectorAll(".conn-row-chk").forEach(chk => {
      chk.checked = e.target.checked;
      if (e.target.checked) state.selectedUrls.add(chk.dataset.url);
      else state.selectedUrls.delete(chk.dataset.url);
    });
    updateSelectedUrlsBanner();
  });

  document.getElementById("btn-target-checked").addEventListener("click", () => {
    if (!state.selectedUrls.size) {
      showToast("Select at least one connection checkbox first.", "danger");
      return;
    }
    updateSelectedUrlsBanner();
    switchTab("tab-campaign");
  });

  // CSV Dropzone
  const csvDrop = document.getElementById("csv-dropzone");
  const csvInput = document.getElementById("csv-file-input");
  csvDrop.addEventListener("click", () => csvInput.click());
  csvDrop.addEventListener("dragover", e => { e.preventDefault(); csvDrop.style.borderColor = "#10b981"; });
  csvDrop.addEventListener("dragleave", () => { csvDrop.style.borderColor = ""; });
  csvDrop.addEventListener("drop", e => {
    e.preventDefault();
    csvDrop.style.borderColor = "";
    if (e.dataTransfer.files[0]) uploadConnectionsCsv(e.dataTransfer.files[0]);
  });
  csvInput.addEventListener("change", () => {
    if (csvInput.files[0]) uploadConnectionsCsv(csvInput.files[0]);
  });

  async function uploadConnectionsCsv(file) {
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/api/referrals/connections/import-csv", { method: "POST", body: fd });
      showToast(`Imported ${res.result.inserted} new + ${res.result.updated} updated connections!`);
      refreshStatus();
      loadCompanies();
      loadConnections();
    } catch (e) {
      showToast(e.message, "danger");
    }
  }

  document.getElementById("btn-sync-by-company").addEventListener("click", async () => {
    const raw = document.getElementById("sync-companies-input").value.trim();
    const companies = raw.split(",").map(s => s.trim()).filter(Boolean);
    if (!companies.length) {
      showToast("Enter at least one company name to search 1st-degree connections.", "danger");
      return;
    }
    try {
      await api("/api/referrals/sync-connections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "company_search", companies, max_scan: 40 }),
      });
      document.getElementById("live-runner-panel").style.display = "block";
      switchTab("tab-campaign");
      showToast("Syncing 1st-degree connections for selected companies...");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.getElementById("btn-sync-all-conn").addEventListener("click", async () => {
    const maxScan = parseInt(document.getElementById("sync-max-scan").value, 10);
    try {
      await api("/api/referrals/sync-connections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "connections_page", max_scan: maxScan }),
      });
      document.getElementById("live-runner-panel").style.display = "block";
      switchTab("tab-campaign");
      showToast(`Started LinkedIn Connections scan (up to ${maxScan} profiles)...`);
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.getElementById("btn-manual-add").addEventListener("click", async () => {
    const text = document.getElementById("manual-add-textarea").value.trim();
    if (!text) return;
    try {
      const res = await api("/api/referrals/connections/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bulk_text: text }),
      });
      document.getElementById("manual-add-textarea").value = "";
      showToast(`Added ${res.result.total_processed} connection(s)!`);
      refreshStatus();
      loadCompanies();
      loadConnections();
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  // ---------------- 5 MESSAGE TEMPLATES ----------------
  async function loadTemplates() {
    if (!state.config) await loadConfig();
    const res = await api("/api/referrals/templates");
    state.templates = res.templates || [];
    renderTemplatesEditor();
    renderTemplatesPreview();
  }

  function renderTemplatesEditor() {
    const box = document.getElementById("templates-editor-list");
    box.innerHTML = state.templates.map((t, idx) => `
      <div class="tpl-card" data-idx="${idx}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap;">
          <input type="text" class="input-control tpl-name" value="${escapeHtml(t.name)}" style="font-weight:700;max-width:300px;padding:6px 10px;">
          <div style="display:flex;align-items:center;gap:10px;">
            <select class="input-control tpl-affinity" style="padding:5px 8px;font-size:11.5px;width:auto;">
              <option value="peer_engineer" ${t.persona_affinity === "peer_engineer" ? "selected" : ""}>Affinity: Peer Engineer</option>
              <option value="leader_manager" ${t.persona_affinity === "leader_manager" ? "selected" : ""}>Affinity: Manager / Lead</option>
              <option value="recruiter_hr" ${t.persona_affinity === "recruiter_hr" ? "selected" : ""}>Affinity: Recruiter / HR</option>
              <option value="other" ${t.persona_affinity === "other" ? "selected" : ""}>Affinity: Warm Reconnect</option>
              <option value="any" ${t.persona_affinity === "any" ? "selected" : ""}>Affinity: Any</option>
            </select>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;color:#e2e8f0;">
              <input type="checkbox" class="tpl-enabled" ${t.enabled !== false ? "checked" : ""} style="accent-color:#10b981;"> Enabled
            </label>
          </div>
        </div>
        <textarea class="input-control tpl-body" rows="4" style="font-size:12.5px;line-height:1.5;">${escapeHtml(t.body)}</textarea>
      </div>
    `).join("");

    box.querySelectorAll(".tpl-card").forEach((card, idx) => {
      const nameEl = card.querySelector(".tpl-name");
      const affEl = card.querySelector(".tpl-affinity");
      const enEl = card.querySelector(".tpl-enabled");
      const bodyEl = card.querySelector(".tpl-body");
      bodyEl.addEventListener("focus", () => { state.focusedTemplateIdx = idx; });
      [nameEl, affEl, enEl, bodyEl].forEach(el => {
        el.addEventListener("input", () => {
          state.templates[idx].name = nameEl.value;
          state.templates[idx].persona_affinity = affEl.value;
          state.templates[idx].enabled = enEl.checked;
          state.templates[idx].body = bodyEl.value;
          renderTemplatesPreview();
        });
      });
    });
  }

  function renderTemplatesPreview() {
    const cfg = state.config || {};
    const sender = cfg.sender || {};
    const tr = (cfg.tracks || {})[state.previewTrack] || {};
    const yrsNum = parseInt(sender.years ?? 1, 10);
    const yrsPhrase = yrsNum === 1 ? "1+ year" : (yrsNum > 1 ? `${yrsNum}+ years` : "hands-on");
    const yrsShort = yrsNum === 1 ? "1+ yr" : (yrsNum > 1 ? `${yrsNum}+ yrs` : "hands-on");
    const sample = {
      first_name: "Priya",
      full_name: "Priya Sharma",
      company: "Microsoft",
      position: state.previewTrack === "cybersecurity" ? "Senior Security Engineer" : "Senior Software Engineer",
      role: tr.default_role || "Software Developer",
      job_id_line: " (Job ID: JR-4091)",
      track_label: tr.label || state.previewTrack,
      skills: tr.skills || "",
      skills_short: tr.skills_short || "",
      highlight: tr.highlight || "",
      years: String(yrsNum || 1),
      years_phrase: yrsPhrase,
      years_short: yrsShort,
      my_title: sender.my_title || "Software Developer",
      my_company: sender.my_company || "IIT Bhubaneswar",
      notice_label: (sender.notice_period_days ?? 30) <= 7 ? "Immediate joiner" : `${sender.notice_period_days ?? 30}-day notice period`,
    };

    const box = document.getElementById("templates-live-preview");
    box.innerHTML = state.templates.map((t) => {
      const rendered = (t.body || "").replace(/\{(\w+)\}/g, (_, k) => sample[k] ?? "");
      return `<div style="margin-bottom:12px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
          <span class="tpl-badge">${escapeHtml(t.name)}</span>
          <span style="font-size:10.5px;color:var(--text-tertiary);">📎 ${escapeHtml(tr.attachment_name || "Resume.pdf")}</span>
        </div>
        <div class="msg-preview-box">${escapeHtml(rendered)}</div>
      </div>`;
    }).join("");
  }

  document.querySelectorAll(".var-chip").forEach(btn => {
    btn.addEventListener("click", () => {
      const cards = document.querySelectorAll("#templates-editor-list .tpl-card");
      const card = cards[state.focusedTemplateIdx] || cards[0];
      if (!card) return;
      const ta = card.querySelector(".tpl-body");
      const v = btn.dataset.var;
      const start = ta.selectionStart ?? ta.value.length;
      const end = ta.selectionEnd ?? ta.value.length;
      ta.value = ta.value.slice(0, start) + v + ta.value.slice(end);
      ta.dispatchEvent(new Event("input"));
      ta.focus();
    });
  });

  document.getElementById("btn-prev-sw").addEventListener("click", () => {
    state.previewTrack = "software_dev";
    renderTemplatesPreview();
  });
  document.getElementById("btn-prev-cy").addEventListener("click", () => {
    state.previewTrack = "cybersecurity";
    renderTemplatesPreview();
  });

  document.getElementById("btn-only-2-3").addEventListener("click", async () => {
    state.templates.forEach(t => {
      t.enabled = (t.id === "tpl_leader_value" || t.id === "tpl_recruiter_direct");
    });
    renderTemplatesEditor();
    renderTemplatesPreview();
    await api("/api/referrals/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ templates: state.templates }),
    }).then(() => showToast("Enabled only Template #2 & #3!")).catch(e => showToast(e.message, "danger"));
  });

  document.getElementById("btn-enable-all-5").addEventListener("click", async () => {
    state.templates.forEach(t => { t.enabled = true; });
    renderTemplatesEditor();
    renderTemplatesPreview();
    await api("/api/referrals/templates", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ templates: state.templates }),
    }).then(() => showToast("Enabled all 5 referral templates!")).catch(e => showToast(e.message, "danger"));
  });

  document.getElementById("btn-save-templates").addEventListener("click", async () => {
    try {
      await api("/api/referrals/templates", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ templates: state.templates }),
      });
      showToast("All 5 referral templates saved!");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  document.getElementById("btn-reset-templates").addEventListener("click", async () => {
    try {
      const res = await api("/api/referrals/templates/reset", { method: "POST", body: "{}" });
      state.templates = res.templates;
      renderTemplatesEditor();
      renderTemplatesPreview();
      showToast("Reset to default 5 templates.");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  // ---------------- DUAL RESUMES & CONFIG ----------------
  async function loadConfig() {
    const res = await api("/api/referrals/config");
    state.config = res.config;
    const cfg = res.config;
    const swInfo = res.resumes.software_dev;
    const cyInfo = res.resumes.cybersecurity;

    const bindTrack = (prefix, tr, info) => {
      document.getElementById(`${prefix}-resume-status`).textContent = info.exists ? `Ready (${info.size_kb} KB)` : "Missing PDF";
      document.getElementById(`${prefix}-resume-status`).className = `chip-status ${info.exists ? "chip-status-success" : "chip-status-danger"}`;
      document.getElementById(`${prefix}-current-path`).textContent = info.resume_path || "No file set";
      document.getElementById(`${prefix}-skills-pills`).innerHTML = (info.parsed_skills || [])
        .map(sk => `<span class="skill-pill-tag">${escapeHtml(sk)}</span>`).join("");
      document.getElementById(`${prefix}-attach-name`).value = tr.attachment_name || "";
      document.getElementById(`${prefix}-default-role`).value = tr.default_role || "";
      document.getElementById(`${prefix}-skills-text`).value = tr.skills || "";
      document.getElementById(`${prefix}-skills-short`).value = tr.skills_short || "";
      document.getElementById(`${prefix}-highlight`).value = tr.highlight || "";
    };

    bindTrack("sw", cfg.tracks.software_dev, swInfo);
    bindTrack("cy", cfg.tracks.cybersecurity, cyInfo);

    document.getElementById("cfg-my-title").value = cfg.sender.my_title || "";
    document.getElementById("cfg-my-company").value = cfg.sender.my_company || "";
    document.getElementById("cfg-years").value = cfg.sender.years ?? 2;
    document.getElementById("cfg-notice").value = cfg.sender.notice_period_days ?? 30;
    document.getElementById("cfg-daily-cap").value = cfg.limits.daily_cap ?? 25;
    document.getElementById("cfg-per-company").value = cfg.limits.per_company ?? 10;
    document.getElementById("cfg-cooldown").value = cfg.limits.cooldown_days ?? 30;
    document.getElementById("cfg-min-delay").value = cfg.limits.min_delay_sec ?? 25;
    document.getElementById("cfg-max-delay").value = cfg.limits.max_delay_sec ?? 55;
    document.getElementById("cfg-skip-chatted").checked = !!cfg.limits.skip_if_already_chatted;
    document.getElementById("cfg-skip-attach-fail").checked = !!cfg.limits.skip_if_attach_fails;
  }

  function setupTrackDropzone(dropId, inputId, track) {
    const dz = document.getElementById(dropId);
    const inp = document.getElementById(inputId);
    dz.addEventListener("click", () => inp.click());
    dz.addEventListener("dragover", e => { e.preventDefault(); dz.style.borderColor = "#6366f1"; });
    dz.addEventListener("dragleave", () => { dz.style.borderColor = ""; });
    dz.addEventListener("drop", e => {
      e.preventDefault();
      dz.style.borderColor = "";
      if (e.dataTransfer.files[0]) uploadTrackPdf(track, e.dataTransfer.files[0]);
    });
    inp.addEventListener("change", () => {
      if (inp.files[0]) uploadTrackPdf(track, inp.files[0]);
    });
  }

  async function uploadTrackPdf(track, file) {
    try {
      const fd = new FormData();
      fd.append("track", track);
      fd.append("sync_skills", "true");
      fd.append("resume", file);
      await api("/api/referrals/resumes/upload", { method: "POST", body: fd });
      showToast(`Uploaded ${file.name} for ${track === "cybersecurity" ? "Cybersecurity" : "Software Developer"}!`);
      await loadConfig();
      refreshStatus();
    } catch (e) {
      showToast(e.message, "danger");
    }
  }

  setupTrackDropzone("sw-dropzone", "sw-file-input", "software_dev");
  setupTrackDropzone("cy-dropzone", "cy-file-input", "cybersecurity");

  document.getElementById("btn-save-config").addEventListener("click", async () => {
    try {
      const payload = {
        sender: {
          my_title: document.getElementById("cfg-my-title").value,
          my_company: document.getElementById("cfg-my-company").value,
          years: parseInt(document.getElementById("cfg-years").value, 10),
          notice_period_days: parseInt(document.getElementById("cfg-notice").value, 10),
        },
        limits: {
          daily_cap: parseInt(document.getElementById("cfg-daily-cap").value, 10),
          per_company: parseInt(document.getElementById("cfg-per-company").value, 10),
          cooldown_days: parseInt(document.getElementById("cfg-cooldown").value, 10),
          min_delay_sec: parseInt(document.getElementById("cfg-min-delay").value, 10),
          max_delay_sec: parseInt(document.getElementById("cfg-max-delay").value, 10),
          skip_if_already_chatted: document.getElementById("cfg-skip-chatted").checked,
          skip_if_attach_fails: document.getElementById("cfg-skip-attach-fail").checked,
        },
        tracks: {
          software_dev: {
            attachment_name: document.getElementById("sw-attach-name").value,
            default_role: document.getElementById("sw-default-role").value,
            skills: document.getElementById("sw-skills-text").value,
            skills_short: document.getElementById("sw-skills-short").value,
            highlight: document.getElementById("sw-highlight").value,
          },
          cybersecurity: {
            attachment_name: document.getElementById("cy-attach-name").value,
            default_role: document.getElementById("cy-default-role").value,
            skills: document.getElementById("cy-skills-text").value,
            skills_short: document.getElementById("cy-skills-short").value,
            highlight: document.getElementById("cy-highlight").value,
          },
        },
      };
      const res = await api("/api/referrals/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.config = res.config;
      refreshStatus();
      showToast("Dual-resume settings & safety guardrails saved!");
    } catch (e) {
      showToast(e.message, "danger");
    }
  });

  // ---------------- LEDGER ----------------
  async function loadLedger() {
    try {
      const q = (document.getElementById("ledger-search").value || "").trim();
      const status = document.getElementById("ledger-status").value;
      const track = document.getElementById("ledger-track").value;
      const res = await api(`/api/referrals/logs?q=${encodeURIComponent(q)}&status=${status}&track=${track}`);
      const tbody = document.getElementById("ledger-tbody");
      if (!res.logs.length) {
        tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-tertiary);padding:28px;">No referral outreach entries recorded yet.</td></tr>`;
        return;
      }
      tbody.innerHTML = res.logs.map(row => {
        const isCy = row.track === "cybersecurity";
        const stCls = row.status === "sent" ? "chip-status-success"
          : row.status === "dry_run" ? "chip-status-neutral"
          : row.status === "failed" ? "chip-status-danger" : "chip-status-warning";
        return `<tr>
          <td style="white-space:nowrap;font-size:11px;color:#94a3b8;">${escapeHtml((row.sent_at || "").replace("T", " "))}</td>
          <td><a href="${escapeHtml(row.profile_url)}" target="_blank" style="color:#fff;font-weight:700;text-decoration:none;">${escapeHtml(row.full_name)}</a></td>
          <td><b>${escapeHtml(row.company || "—")}</b></td>
          <td><span class="track-badge ${isCy ? "track-cy" : "track-sw"}">${isCy ? "🛡️ Cyber" : "💻 SW Dev"}</span></td>
          <td><span class="tpl-badge">${escapeHtml(row.template_name || row.template_id)}</span></td>
          <td>${row.resume_attached ? "📎 " : ""}${escapeHtml(row.resume_filename || "—")}</td>
          <td><span class="chip-status ${stCls}" style="font-size:10.5px;">${escapeHtml(row.status)}</span></td>
          <td style="max-width:260px;font-size:11px;color:#94a3b8;">${escapeHtml(row.error_detail || row.message_text?.slice(0, 90) || "")}</td>
        </tr>`;
      }).join("");
    } catch (e) {
      console.error(e);
    }
  }

  ["ledger-search", "ledger-status", "ledger-track"].forEach(id => {
    document.getElementById(id).addEventListener("input", loadLedger);
  });

  // Boot
  refreshStatus();
  loadConfig();
  loadCompanies();
  connectWS();
});
