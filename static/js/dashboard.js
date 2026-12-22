let currentPage = 1;
let charts = {};
const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function showError(msg) {
  const el = document.getElementById("error-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
  } else {
    el.classList.remove("hidden");
    el.textContent = msg;
  }
}

async function fetchJSON(url, opts = {}) {
  const resp = await fetch(url, opts);
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status} on ${url}`);
  }
  return resp.json();
}

function outcomeBadge(outcome) {
  const map = {
    PROCESSED: "bg-emerald-950 text-emerald-300 border-emerald-800",
    DUPLICATE: "bg-amber-950 text-amber-300 border-amber-800",
    DELAYED: "bg-sky-950 text-sky-300 border-sky-800",
    OUT_OF_ORDER: "bg-purple-950 text-purple-300 border-purple-800",
    GAP_DETECTED: "bg-orange-950 text-orange-300 border-orange-800",
  };
  const cls = map[outcome] || "bg-slate-800 text-slate-300 border-slate-700";
  return `<span class="px-2 py-0.5 rounded text-xs border ${cls}">${outcome || "PENDING"}</span>`;
}

async function loadHealth() {
  const badge = document.getElementById("health-badge");
  try {
    const data = await fetchJSON("/api/v1/health");
    badge.textContent = `System: ${data.status.toUpperCase()}`;
    badge.className =
      data.status === "healthy"
        ? "px-2.5 py-1 rounded-full text-xs font-medium bg-emerald-950 text-emerald-300 border border-emerald-800"
        : "px-2.5 py-1 rounded-full text-xs font-medium bg-rose-950 text-rose-300 border border-rose-800";
  } catch {
    badge.textContent = "System: UNREACHABLE";
    badge.className = "px-2.5 py-1 rounded-full text-xs font-medium bg-rose-950 text-rose-300 border border-rose-800";
  }
}

async function loadStats() {
  const data = await fetchJSON("/api/v1/stats");
  const s = data.summary;
  const lat = data.latency_ms;

  document.getElementById("kpi-total").textContent = s.total_received;
  document.getElementById("kpi-processed").textContent = s.processed_in_order;
  document.getElementById("kpi-duplicates").textContent = s.duplicates;
  document.getElementById("kpi-malformed").textContent = s.malformed;
  document.getElementById("kpi-delayed").textContent = s.delayed;
  document.getElementById("kpi-ooo").textContent = s.out_of_order;
  document.getElementById("kpi-backlog").textContent = s.queue_backlog;
  document.getElementById("kpi-dlq").textContent = s.dlq_backlog;
  document.getElementById("kpi-devices").textContent = s.active_devices;
  document.getElementById("kpi-failures").textContent = s.processing_failures;
  document.getElementById("kpi-avg-lat").textContent = lat.avg;
  document.getElementById("kpi-p95-lat").textContent = lat.p95;

  renderCharts(data);
}

function renderCharts(data) {
  const ts = data.time_series || [];
  const labels = ts.map((x) => x.bucket.slice(11));
  const ing = ts.map((x) => x.ingested);
  const proc = ts.map((x) => x.processed);

  if (charts.ts) charts.ts.destroy();
  charts.ts = new Chart(document.getElementById("chart-timeseries"), {
    type: "line",
    data: {
      labels,
      datasets: [
        { label: "Ingested", data: ing, borderColor: "#6366f1", tension: 0.3 },
        { label: "Processed", data: proc, borderColor: "#10b981", tension: 0.3 },
      ],
    },
    options: { plugins: { legend: { labels: { color: "#716e84" } } }, scales: { x: { ticks: { color: "#858398" } }, y: { ticks: { color: "#858398" } } } },
  });

  const dist = data.outcome_distribution || {};
  if (charts.outcomes) charts.outcomes.destroy();
  charts.outcomes = new Chart(document.getElementById("chart-outcomes"), {
    type: "doughnut",
    data: {
      labels: Object.keys(dist),
      datasets: [{ data: Object.values(dist), backgroundColor: ["#10b981", "#f59e0b", "#0ea5e9", "#a855f7", "#f43f5e"] }],
    },
    options: { plugins: { legend: { labels: { color: "#716e84" } } } },
  });

  const lat = data.latency_ms || {};
  if (charts.latency) charts.latency.destroy();
  charts.latency = new Chart(document.getElementById("chart-latency"), {
    type: "bar",
    data: {
      labels: ["Avg", "P50", "P95", "P99"],
      datasets: [{ label: "Latency (ms)", data: [lat.avg, lat.p50, lat.p95, lat.p99], backgroundColor: "#6366f1" }],
    },
    options: { plugins: { legend: { labels: { color: "#716e84" } } }, scales: { x: { ticks: { color: "#858398" } }, y: { ticks: { color: "#858398" } } } },
  });

  if (charts.queues) charts.queues.destroy();
  charts.queues = new Chart(document.getElementById("chart-queues"), {
    type: "bar",
    data: {
      labels: ["Main Queue Backlog", "DLQ Backlog"],
      datasets: [{ label: "Messages", data: [data.summary.queue_backlog, data.summary.dlq_backlog], backgroundColor: ["#3b82f6", "#f43f5e"] }],
    },
    options: { plugins: { legend: { labels: { color: "#716e84" } } }, scales: { x: { ticks: { color: "#858398" } }, y: { ticks: { color: "#858398" } } } },
  });
}

async function loadEvents(page = 1) {
  currentPage = page;
  const q = encodeURIComponent(document.getElementById("event-search").value.trim());
  const outcome = encodeURIComponent(document.getElementById("event-outcome-filter").value);
  const data = await fetchJSON(`/api/v1/events?page=${page}&page_size=15&q=${q}&outcome=${outcome}`);

  document.getElementById("events-total-label").textContent = `${data.total} event(s)`;
  document.getElementById("page-indicator").textContent = `Page ${data.page}`;
  const tbody = document.getElementById("events-tbody");
  if (!data.items.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="px-4 py-6 text-center text-slate-500">No events found.</td></tr>`;
    return;
  }
  tbody.innerHTML = data.items
    .map(
      (e) => `
      <tr class="hover:bg-slate-800/50 cursor-pointer" onclick="openEventModal('${e.event_id}')">
        <td class="px-4 py-2.5 font-mono text-xs text-indigo-300">${e.event_id}</td>
        <td class="px-4 py-2.5 text-xs">${e.device_id}</td>
        <td class="px-4 py-2.5 text-xs">${e.sequence_number}</td>
        <td class="px-4 py-2.5 text-xs text-slate-400">${(e.timestamp || "").slice(0, 19)}</td>
        <td class="px-4 py-2.5 text-xs text-slate-400">${(e.processed_at || "").slice(0, 19)}</td>
        <td class="px-4 py-2.5">${outcomeBadge(e.reconciliation_outcome || e.status)}</td>
        <td class="px-4 py-2.5 text-xs">${e.processing_latency_ms ?? "—"} ms</td>
      </tr>`
    )
    .join("");
}

async function openEventModal(eventId) {
  const data = await fetchJSON(`/api/v1/events/${eventId}`);
  document.getElementById("event-modal-body").textContent = JSON.stringify(data, null, 2);
  document.getElementById("event-modal").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("event-modal").classList.add("hidden");
}

async function loadDevices() {
  const data = await fetchJSON("/api/v1/devices");
  const tbody = document.getElementById("devices-tbody");
  if (!data.items.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="px-4 py-6 text-center text-slate-500">No active devices yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = data.items
    .map((d) => {
      const p = d.latest_payload || {};
      const miss = (d.missing_sequences || []).length
        ? `<span class="px-2 py-0.5 rounded bg-orange-950 text-orange-300 border border-orange-800 text-xs">${d.missing_sequences.join(", ")}</span>`
        : `<span class="text-xs text-emerald-400">None</span>`;
      return `
        <tr class="hover:bg-slate-800/50">
          <td class="px-4 py-2.5 font-mono text-xs text-indigo-300">${d.device_id}</td>
          <td class="px-4 py-2.5 text-xs font-semibold">${d.last_sequence}</td>
          <td class="px-4 py-2.5 text-xs">${p.temperature_c ?? "—"}</td>
          <td class="px-4 py-2.5 text-xs">${p.humidity_pct ?? "—"}</td>
          <td class="px-4 py-2.5 text-xs">${p.battery_pct ?? "—"}</td>
          <td class="px-4 py-2.5">${miss}</td>
          <td class="px-4 py-2.5 text-xs text-slate-400">${(d.last_activity || "").slice(0, 19)}</td>
        </tr>`;
    })
    .join("");
}

async function loadAuditAndQueues() {
  const [qData, aData] = await Promise.all([
    fetchJSON("/api/v1/queues"),
    fetchJSON("/api/v1/audit-logs?limit=30"),
  ]);

  const alertsEl = document.getElementById("sns-alerts-list");
  if (!qData.recent_alerts.length) {
    alertsEl.innerHTML = `<p class="text-slate-500">No SNS alerts in inbox.</p>`;
  } else {
    alertsEl.innerHTML = qData.recent_alerts
      .map(
        (a) => `<div class="p-2.5 rounded bg-slate-950 border border-slate-800">
          <div class="font-semibold text-amber-300">${a.subject || a.alert_type || "Alert"}</div>
          <div class="text-slate-400 mt-0.5">${a.message || JSON.stringify(a)}</div>
        </div>`
      )
      .join("");
  }

  const auditsEl = document.getElementById("audit-logs-list");
  if (!aData.audit_logs.length) {
    auditsEl.innerHTML = `<p class="text-slate-500">No audit records yet.</p>`;
  } else {
    auditsEl.innerHTML = aData.audit_logs
      .map(
        (l) => `<div class="p-2.5 rounded bg-slate-950 border border-slate-800 flex justify-between gap-2">
          <div><span class="text-indigo-400 font-semibold">[${l.category}]</span> ${l.action}: ${l.message}</div>
          <div class="text-slate-500 shrink-0">${(l.timestamp || "").slice(11, 19)}</div>
        </div>`
      )
      .join("");
  }
}

async function loadAdminUsers() {
  const data = await fetchJSON("/api/v1/admin/users");
  document.getElementById("users-total").textContent = `${data.items.length} user(s)`;
  const tbody = document.getElementById("admin-users-body");
  tbody.innerHTML = data.items.length ? data.items.map((user) => `<tr><td class="px-4 py-3">${escapeHTML(user.name)}</td><td class="px-4 py-3">${escapeHTML(user.email)}</td><td class="px-4 py-3">${escapeHTML(user.role)}</td><td class="px-4 py-3">${escapeHTML(user.status)}</td><td class="px-4 py-3">${escapeHTML((user.created_at || "").slice(0, 10))}</td><td class="px-4 py-3"><button class="user-status-btn px-3 py-1 rounded-lg bg-slate-100 text-xs" data-user-id="${escapeHTML(user.user_id)}" data-status="${user.status === "active" ? "disabled" : "active"}">${user.status === "active" ? "Disable" : "Reactivate"}</button></td></tr>`).join("") : '<tr><td colspan="6" class="px-4 py-6 text-center text-slate-500">No user accounts have registered.</td></tr>';
  tbody.querySelectorAll(".user-status-btn").forEach((button) => button.addEventListener("click", async () => {
    try {
      await fetchJSON(`/api/v1/admin/users/${encodeURIComponent(button.dataset.userId)}/status`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: button.dataset.status }) });
      await loadAdminUsers();
    } catch (err) { showError(`User update failed: ${err.message}`); }
  }));
}

async function runSimulation(scenario) {
  try {
    showError("");
    await fetchJSON("/api/v1/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario, devices: 3, events_per_device: 5 }),
    });
    setTimeout(refreshAll, 1200);
  } catch (err) {
    showError(`Simulation failed: ${err.message}`);
  }
}

async function refreshAll() {
  try {
    showError("");
    await Promise.all([loadHealth(), loadStats(), loadEvents(currentPage), loadDevices(), loadAuditAndQueues(), loadAdminUsers()]);
  } catch (err) {
    showError(`Dashboard refresh error: ${err.message}`);
  }
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.className = "tab-btn px-4 py-2 rounded-lg text-sm font-medium bg-slate-900 text-slate-300 hover:bg-slate-800";
    });
    btn.className = "tab-btn px-4 py-2 rounded-lg text-sm font-medium bg-indigo-600 text-white";
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
    document.getElementById(`tab-${btn.dataset.tab}`).classList.remove("hidden");
  });
});

document.getElementById("refresh-btn").addEventListener("click", refreshAll);
document.getElementById("prev-page").addEventListener("click", () => {
  if (currentPage > 1) loadEvents(currentPage - 1);
});
document.getElementById("next-page").addEventListener("click", () => loadEvents(currentPage + 1));
document.getElementById("event-search").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    document.querySelector('[data-tab="events"]').click();
    loadEvents(1).catch((err) => showError(`Event search failed: ${err.message}`));
  }
});

refreshAll();
setInterval(refreshAll, 8000);
