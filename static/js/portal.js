const state = { devices: [], events: [], notifications: [] };
const safe = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const notice = (message, error = false) => { const el = document.getElementById("portal-notice"); el.textContent = message; el.classList.remove("hidden", "error"); if (error) el.classList.add("error"); setTimeout(() => el.classList.add("hidden"), 5000); };
const connection = document.getElementById("connection");
function ingestAddress(origin) { const url = new URL("/api/v1/events", origin); return url.protocol === "https:" || (url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) ? url.href : "Configure HTTPS for remote ingestion, then reopen this page."; }
document.getElementById("ingest-address").textContent = ingestAddress(location.origin);

async function api(path, options = {}) {
  const read = !options.method || options.method === "GET";
  const signal = AbortSignal.timeout(read ? 8000 : 20000);
  try {
    const r = await fetch(path, {
      credentials: "same-origin", cache: "no-store", ...options, signal,
      headers: {"Content-Type":"application/json", ...options.headers}
    });
    if (r.status === 401 && !path.endsWith("/password")) location.replace("/login");
    if (r.status === 404 && path === "/api/v1/portal/devices/discovered") throw Object.assign(new Error("API endpoint not found."), {status: 404});
    const d = await r.json();
    if (!r.ok) throw Object.assign(new Error(d.message || d.error || "Request failed"), {response:d, status:r.status});
    return d;
  } catch (error) {
    if (error.status) throw error;
    connection.textContent = navigator.onLine ? "Check API" : "Offline";
    const message = signal.aborted ? "API timed out." : "Could not reach RelayGrid.";
    throw new Error(read ? message : message + " Check the result before retrying.");
  }
}

async function checkConnection() {
  if (connection.disabled) return;
  connection.disabled = true;
  connection.textContent = "Checking API...";
  const start = performance.now();
  try {
    const ping = await api("/api/v1/portal/ping");
    if (ping.status !== "online") throw Error();
    connection.textContent = "API online / " + Math.round(performance.now() - start) + " ms";
    connection.dataset.online = "true";
  } catch {
    connection.textContent = navigator.onLine ? "API unavailable" : "Offline";
    connection.dataset.online = "false";
  } finally { connection.disabled = false; }
}
connection.onclick = checkConnection;

function openPanel(name) { document.querySelectorAll(".portal-panel").forEach((e) => e.classList.toggle("active", e.id === `portal-${name}`)); document.querySelectorAll(".portal-tab").forEach((e) => e.classList.toggle("active", e.dataset.panel === name)); if (name === "events") renderEvents(); if (name === "devices") loadDiscoveredDevices(); }
function badge(value) { const s = value || "PENDING", c = s === "PROCESSED" ? "ok" : ["DELAYED", "OUT_OF_ORDER", "GAP_DETECTED"].includes(s) ? "warn" : s === "FAILED" ? "fail" : ""; return `<span class="status-chip ${c}">${safe(s)}</span>`; }
function renderEvents() {
  const q = document.getElementById("portal-event-search").value.trim().toLowerCase(), dev = document.getElementById("event-device-filter").value, status = document.getElementById("event-status-filter").value;
  const items = state.events.filter((e) => (!q || `${e.event_id} ${e.device_id}`.toLowerCase().includes(q)) && (!dev || e.device_id === dev) && (!status || (e.reconciliation_outcome || e.status || "PENDING").toUpperCase() === status || e.anomalies?.includes(status)));
  Hub.rows = items;
  document.getElementById("portal-events-body").innerHTML = items.length ? items.map((e) => `<tr><td><button type="button" class="event-code" data-event="${safe(e.event_id)}">${safe(e.event_id)}</button></td><td>${safe(state.devices.find((d) => d.device_id === e.device_id)?.device_name || e.device_id)}</td><td>${safe(e.sequence_number)}</td><td>${safe((e.timestamp || "").slice(0, 19).replace("T", " "))}</td><td>${badge(e.anomalies?.length ? e.anomalies.join(", ") : e.reconciliation_outcome || e.status)}</td><td>${e.metadata?.source === "openweather" ? "OpenWeather" : e.metadata?.source === "web_simulated" ? "Web simulation" : "Edge"}</td></tr>`).join("") : '<tr><td colspan="6" class="empty-cell">No matching events yet.</td></tr>';
  document.getElementById("overview-events").innerHTML = state.events.slice(0, 6).map((e) => `<tr><td><button type="button" class="event-code" data-event="${safe(e.event_id)}">${safe(e.event_id)}</button></td><td>${safe(e.device_id)}</td><td>${safe((e.timestamp || "").slice(0, 16).replace("T", " "))}</td><td>${badge(e.anomalies?.length ? e.anomalies.join(", ") : e.reconciliation_outcome || e.status)}</td><td>${e.metadata?.source === "openweather" ? "OpenWeather" : e.metadata?.source === "web_simulated" ? "Web simulation" : "Edge"}</td></tr>`).join("") || '<tr><td colspan="5" class="empty-cell">No events yet.</td></tr>';
}
function renderDevices() {
  document.getElementById("user-device-count").textContent = state.devices.length;
  const active = state.devices.filter((d) => d.status === "active");
  const weatherDevice = document.getElementById("weather-device");
  const previousWeather = weatherDevice.value;
  weatherDevice.replaceChildren(new Option(active.length ? "Choose a device" : "Register an active device first", ""),
    ...active.map(d => new Option(d.device_name || d.device_id, d.device_id)));
  if (active.some(d => d.device_id === previousWeather)) weatherDevice.value = previousWeather;
  else if (active.length === 1) weatherDevice.value = active[0].device_id;
  weatherDevice.dispatchEvent(new Event("change"));
  document.querySelectorAll("[data-open-devices]").forEach(link => link.hidden = active.length > 0);
  const selected = document.getElementById("sim-device").value;
  document.getElementById("sim-device").innerHTML = '<option value="">Select one of your active devices</option>' + active.map((d) => `<option value="${safe(d.device_id)}">${safe(d.device_name)} · ${safe(d.device_id)}</option>`).join("");
  if (active.some(d => d.device_id === selected)) document.getElementById("sim-device").value = selected;
  else if (active.length === 1) document.getElementById("sim-device").value = active[0].device_id;
  document.getElementById("sim-device").dispatchEvent(new Event("change"));
  const filter = document.getElementById("event-device-filter"), previous = filter.value;
  filter.innerHTML = '<option value="">All my devices</option>' + state.devices.map((d) => `<option value="${safe(d.device_id)}">${safe(d.device_name)}</option>`).join(""); filter.value = previous;
  const list = document.getElementById("device-list");
  list.innerHTML = state.devices.length ? state.devices.map((d) => `<article class="device-card"><div class="device-card-top"><span class="device-symbol">▣</span><div><h3>${safe(d.device_name || d.device_id)}</h3><small>${safe(d.device_id)}</small></div><span class="device-status ${d.status === "active" ? "" : "inactive"}">${safe(d.status || "active")}</span></div><div class="device-card-meta"><span>Last sequence<b>${safe(d.last_sequence ?? 0)}</b></span><span>Missing sequences<b>${safe((d.missing_sequences || []).join(", ") || "None")}</b></span><span>Last activity<b>${safe((d.last_activity || "Not yet active").slice(0, 16))}</b></span><span>Registered<b>${safe((d.registered_at || "").slice(0, 10))}</b></span></div><div class="device-actions"><button data-history="${safe(d.device_id)}">View event history</button><button data-rename="${safe(d.device_id)}" data-current-name="${safe(d.device_name || d.device_id)}">Rename</button><button data-rotate="${safe(d.device_id)}">Rotate key</button><button data-toggle="${safe(d.device_id)}" data-status="${d.status === "active" ? "inactive" : "active"}">${d.status === "active" ? "Deactivate" : "Activate"}</button></div></article>`).join("") : '<p class="empty-state">No devices registered yet. Add your first device above.</p>';
  list.querySelectorAll("[data-history]").forEach((b) => b.addEventListener("click", () => { document.getElementById("event-device-filter").value = b.dataset.history; openPanel("events"); }));
  list.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", async () => { try { await api(`/api/v1/portal/devices/${encodeURIComponent(b.dataset.toggle)}`, { method: "PATCH", body: JSON.stringify({ status: b.dataset.status }) }); await load(); notice("Device status updated."); } catch (e) { notice(e.message, true); } }));
  list.querySelectorAll("[data-rename]").forEach((b) => b.addEventListener("click", async () => { const next = prompt("Enter a new name for this device (2–80 characters):", b.dataset.currentName || ""); if (!next || next.trim() === b.dataset.currentName) return; try { await api(`/api/v1/portal/devices/${encodeURIComponent(b.dataset.rename)}`, { method: "PATCH", body: JSON.stringify({ name: next.trim() }) }); await load(); notice("Device renamed."); } catch (e) { notice(e.message, true); } }));
  list.querySelectorAll("[data-rotate]").forEach((b) => b.addEventListener("click", async () => { if (!confirm("Rotate this device's API key? The previous key will stop working immediately.")) return; try { const d = await api(`/api/v1/portal/devices/${encodeURIComponent(b.dataset.rotate)}/rotate-key`, { method: "POST" }); showOneTimeKey("Key rotated for device", d.device_id, d.device_api_key, d.api_key_notice); notice("API key rotated. Copy the new key now."); } catch (e) { notice(e.message, true); } }));
}
function showOneTimeKey(title, label, keyValue, hint) {
  const box = document.getElementById("new-device-key");
  box.classList.remove("hidden");
  box.innerHTML = `${safe(title)}: <b>${safe(label)}</b>. ${safe(hint)}<code>${safe(keyValue)}</code> <button type="button" id="copy-device-key" class="portal-secondary">Copy key</button>`;
  document.getElementById("copy-device-key")?.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(keyValue); notice("API key copied to clipboard."); } catch { notice("Could not copy automatically. Select and copy the key manually.", true); }
  });
}
function renderNotifications() {
  const unread = state.notifications.filter((n) => !n.read).length;
  document.getElementById("user-notification-count").textContent = unread;
  const markAllBtn = document.getElementById("mark-all-read-btn");
  if (markAllBtn) markAllBtn.disabled = unread === 0;
  const el = document.getElementById("notification-list");
  el.innerHTML = state.notifications.length ? state.notifications.map((n) => `<article class="notification-item${n.read ? " is-read" : ""}" style="${n.read ? "opacity:0.62;" : ""}"><i class="notification-dot" style="${n.read ? "background:#94a3b8;" : ""}"></i><div style="flex:1;"><p>${safe(n.message)}</p><time>${safe((n.created_at || "").replace("T", " ").slice(0, 19))} · ${safe(n.category)}${n.read ? " · Read" : ""}</time></div>${n.read ? "" : `<button type="button" class="text-action" data-read="${safe(n.notification_id)}">Mark read</button>`}</article>`).join("") : '<p class="empty-state">No notifications yet.</p>';
  el.querySelectorAll("[data-read]").forEach((b) => b.addEventListener("click", async () => { try { await api(`/api/v1/portal/notifications/${encodeURIComponent(b.dataset.read)}/read`, { method: "POST" }); await load(); } catch (e) { notice(e.message, true); } }));
}
let timer, failures = 0, loading = false, reloadRequested = false;
async function load() {
  if (loading) { reloadRequested = true; return; }
  clearTimeout(timer);
  loading = true;
  if (!document.hidden && document.querySelector("#portal-devices.active")) loadDiscoveredDevices();
  try {
    const [devices, events, notifications, activity] = await Promise.all([api("/api/v1/portal/devices"), api("/api/v1/portal/events?page=1&page_size=100"), api("/api/v1/portal/notifications"), api("/api/v1/portal/activity")]);
    state.devices = devices.items || []; state.events = events.items || []; state.notifications = notifications.items || [];
    document.getElementById("user-event-count").textContent = state.events.length;
    document.getElementById("user-completed-count").textContent = state.events.filter((e) => ["PROCESSED", "DELAYED", "OUT_OF_ORDER"].includes(e.reconciliation_outcome)).length;
    Hub.flow("personal-flow", {
      "Active devices": state.devices.filter(d => d.status === "active").length,
      "Stored": state.events.length,
      "Reconciled": state.events.filter(e => e.reconciliation_outcome).length,
      "With flags": state.events.filter(e => e.anomalies?.length).length
    });
    renderDevices(); renderEvents(); renderNotifications();
    document.getElementById("activity-list").innerHTML = activity.items?.length ? activity.items.slice(0, 12).map((a) => `<div class="activity-item"><span>${safe(a.action)} · ${safe(a.message)}</span><time>${safe((a.timestamp || "").replace("T", " ").slice(0, 19))}</time></div>`).join("") : '<p class="empty-state">Account activity will appear here.</p>';
    if (failures || connection.dataset.online !== "true") checkConnection();
    failures = 0;
  } catch (error) {
    if (!failures) notice(error.message, true);
    connection.dataset.online = "false";
    connection.textContent = "Refresh failed";
    failures++;
  } finally {
    loading = false;
    const delay = failures ? Math.min(60000, 3000 * 2 ** Math.min(failures - 1, 5)) : 12000;
    if (!document.hidden) timer = setTimeout(load, reloadRequested ? 0 : delay);
    reloadRequested = false;
  }
}
document.querySelectorAll(".portal-tab").forEach((b) => b.addEventListener("click", () => openPanel(b.dataset.panel)));
document.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => openPanel(b.dataset.open)));
document.getElementById("device-form").addEventListener("submit", async (e) => { e.preventDefault(); try { const d = await api("/api/v1/portal/devices", { method: "POST", body: JSON.stringify({ name: document.getElementById("device-name").value }) }); showOneTimeKey("Device registered", d.device.device_name, d.device_api_key, "Copy the key now; it will not be shown again."); document.getElementById("device-form").reset(); await load(); notice("Device registered. Save the one-time API key."); } catch (err) { notice(err.message, true); } });
document.getElementById("mark-all-read-btn")?.addEventListener("click", async () => { try { const r = await api("/api/v1/portal/notifications/read-all", { method: "POST" }); await load(); notice(r.updated ? `Marked ${r.updated} notification(s) as read.` : "All notifications are already read."); } catch (err) { notice(err.message, true); } });
async function loadAlertSettings() {
  try {
    const data = await api("/api/v1/portal/alerts/settings");
    const p = data.preferences;
    document.getElementById("alert-email-enabled").checked = !!p.email_enabled;
    document.getElementById("alert-email-address").value = p.email_address || "";
    document.getElementById("alert-webhook-enabled").checked = !!p.webhook_enabled;
    document.getElementById("alert-webhook-url").value = p.webhook_url || "";
    document.getElementById("trig-rejected").checked = !!p.triggers.event_rejected;
    document.getElementById("trig-warning").checked = !!p.triggers.reconciliation_warning;
    document.getElementById("trig-completed").checked = !!p.triggers.event_completed;
    const badgeEl = document.getElementById("sns-sub-status");
    const labels = { confirmed: "SNS: confirmed", pending_confirmation: "SNS: pending confirmation", not_subscribed: "SNS: not subscribed", unavailable: "SNS: unavailable" };
    badgeEl.textContent = labels[data.sns_email_status] || `SNS: ${data.sns_email_status}`;
    badgeEl.className = `status-chip ${data.sns_email_status === "confirmed" ? "ok" : data.sns_email_status === "pending_confirmation" ? "warn" : ""}`;
  } catch (err) {
    console.warn("Could not load alert settings", err);
  }
}
document.getElementById("alert-settings-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const statusEl = document.getElementById("alert-settings-status");
  try {
    await api("/api/v1/portal/alerts/settings", {
      method: "PATCH",
      body: JSON.stringify({
        email_enabled: document.getElementById("alert-email-enabled").checked,
        email_address: document.getElementById("alert-email-address").value.trim(),
        webhook_enabled: document.getElementById("alert-webhook-enabled").checked,
        webhook_url: document.getElementById("alert-webhook-url").value.trim(),
        triggers: {
          event_rejected: document.getElementById("trig-rejected").checked,
          reconciliation_warning: document.getElementById("trig-warning").checked,
          event_completed: document.getElementById("trig-completed").checked,
        },
      }),
    });
    statusEl.textContent = "Settings saved.";
    await loadAlertSettings();
    notice("Alert settings saved.");
  } catch (err) {
    statusEl.textContent = err.message;
    notice(err.message, true);
  }
});
document.getElementById("sns-subscribe-btn")?.addEventListener("click", async () => {
  const statusEl = document.getElementById("alert-settings-status");
  try {
    const email = document.getElementById("alert-email-address").value.trim();
    const res = await api("/api/v1/portal/alerts/sns-subscribe", { method: "POST", body: JSON.stringify({ email }) });
    statusEl.textContent = res.message;
    await loadAlertSettings();
    notice("AWS SNS confirmation email sent!");
  } catch (err) {
    statusEl.textContent = err.message;
    notice(err.message, true);
  }
});
document.getElementById("test-alert-btn")?.addEventListener("click", async () => {
  const statusEl = document.getElementById("alert-settings-status");
  try {
    const { results } = await api("/api/v1/portal/alerts/test", { method: "POST" });
    const summary = Object.entries(results).map(([k, v]) => `${k}: ${v.status}`).join(" · ");
    statusEl.textContent = `Test sent (${summary})`;
    await load();
    notice("Test alert dispatched.");
  } catch (err) {
    statusEl.textContent = err.message;
    notice(err.message, true);
  }
});
loadAlertSettings();
const OP_SYM = { gt: ">", gte: ">=", lt: "<", lte: "<=", eq: "==" };
async function loadAlertRules() {
  try {
    const devSel = document.getElementById("rule-device");
    if (devSel) {
      const prev = devSel.value;
      devSel.innerHTML = '<option value="*">All my devices</option>' + state.devices.map((d) => `<option value="${safe(d.device_id)}">${safe(d.device_name || d.device_id)}</option>`).join("");
      if ([...devSel.options].some((o) => o.value === prev)) devSel.value = prev;
    }
    const data = await api("/api/v1/portal/alerts/rules");
    const items = data.items || [];
    const el = document.getElementById("alert-rules-list");
    if (!items.length) {
      el.innerHTML = '<p class="empty-state">No custom alert rules yet. Create one above to monitor thresholds automatically.</p>';
      return;
    }
    el.innerHTML = `<table><thead><tr><th>Rule</th><th>Condition</th><th>Scope</th><th>Severity</th><th>Cooldown</th><th>Triggers</th><th>Status</th><th>Actions</th></tr></thead><tbody>` +
      items.map((r) => {
        const sevClass = r.severity === "CRITICAL" ? "fail" : r.severity === "WARNING" ? "warn" : "ok";
        return `<tr>
          <td><b>${safe(r.name)}</b></td>
          <td><code>${safe(r.metric)} ${safe(OP_SYM[r.operator] || r.operator)} ${safe(r.threshold)}</code></td>
          <td>${r.device_id === "*" ? "All devices" : safe(r.device_id)}</td>
          <td><span class="status-chip ${sevClass}">${safe(r.severity)}</span></td>
          <td>${safe(r.cooldown_seconds)}s</td>
          <td>${safe(r.trigger_count || 0)}</td>
          <td><span class="status-chip ${r.enabled ? "ok" : ""}">${r.enabled ? "Active" : "Paused"}</span></td>
          <td><button type="button" class="text-action" data-rule-toggle="${safe(r.rule_id)}" data-enabled="${r.enabled ? "false" : "true"}">${r.enabled ? "Pause" : "Resume"}</button> · <button type="button" class="text-action" data-rule-del="${safe(r.rule_id)}">Delete</button></td>
        </tr>`;
      }).join("") + `</tbody></table>`;
    el.querySelectorAll("[data-rule-toggle]").forEach((b) => b.addEventListener("click", async () => {
      try {
        await api(`/api/v1/portal/alerts/rules/${encodeURIComponent(b.dataset.ruleToggle)}`, { method: "PATCH", body: JSON.stringify({ enabled: b.dataset.enabled === "true" }) });
        await loadAlertRules();
        notice("Alert rule updated.");
      } catch (e) { notice(e.message, true); }
    }));
    el.querySelectorAll("[data-rule-del]").forEach((b) => b.addEventListener("click", async () => {
      try {
        await api(`/api/v1/portal/alerts/rules/${encodeURIComponent(b.dataset.ruleDel)}`, { method: "DELETE" });
        await loadAlertRules();
        notice("Alert rule deleted.");
      } catch (e) { notice(e.message, true); }
    }));
  } catch (err) {
    console.warn("Could not load alert rules", err);
  }
}
document.getElementById("alert-rule-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/v1/portal/alerts/rules", {
      method: "POST",
      body: JSON.stringify({
        name: document.getElementById("rule-name").value.trim(),
        device_id: document.getElementById("rule-device").value,
        metric: document.getElementById("rule-metric").value,
        operator: document.getElementById("rule-operator").value,
        threshold: parseFloat(document.getElementById("rule-threshold").value),
        severity: document.getElementById("rule-severity").value,
        cooldown_seconds: parseInt(document.getElementById("rule-cooldown").value, 10),
      }),
    });
    document.getElementById("alert-rule-form").reset();
    document.getElementById("rule-cooldown").value = "300";
    document.getElementById("rule-threshold").value = "35";
    await loadAlertRules();
    notice("Custom alert rule created.");
  } catch (err) {
    notice(err.message, true);
  }
});
loadAlertRules();
document.getElementById("event-filter-btn").addEventListener("click", renderEvents); document.getElementById("portal-event-search").addEventListener("input", renderEvents);
document.getElementById("profile-form").addEventListener("submit", async (e) => { e.preventDefault(); try { await api("/api/v1/portal/profile", { method: "PATCH", body: JSON.stringify({ name: document.getElementById("profile-name").value }) }); notice("Profile updated."); } catch (err) { notice(err.message, true); } });
document.getElementById("password-form").addEventListener("submit", async (e) => { e.preventDefault(); const f = new FormData(e.currentTarget); try { await api("/api/v1/portal/password", { method: "POST", body: JSON.stringify({ current_password: f.get("current_password"), new_password: f.get("new_password") }) }); document.getElementById("password-form").reset(); notice("Password updated."); } catch (err) { notice(err.message, true); } });
window.addEventListener("offline", () => {
  connection.dataset.online = "false";
  connection.textContent = "Offline";
});
window.addEventListener("online", load);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(timer);
  else load();
});
let discoveryRequest = 0;
load();

async function loadDiscoveredDevices() {
  const requestId = ++discoveryRequest;
  const status = document.getElementById("discovery-status");
  const el = document.getElementById("discovered-devices-list");
  if (!el || !status) return;
  try {
    const data = await api("/api/v1/portal/devices/discovered");
    if (requestId !== discoveryRequest) return;
    if (!Array.isArray(data.items)) throw new Error("Unexpected discovery response");
    const items = data.items;
    status.hidden = false;
    if (!data.synced_at && data.scan_status !== "pending") status.textContent = data.agent_online ? "Local agent connected. Click Scan nearby devices." : "Local agent offline. Generate a token and run the agent on this Wi-Fi.";
    if (data.scan_status === "pending") status.textContent = !(Date.now() - Date.parse(data.scan_requested_at) < 90000) ? "Scan timed out. Check the local agent and try again." : data.agent_online ? "Scanning nearby devices. The agent will upload results." : "Scan queued, but the local agent is offline. Start it on this Wi-Fi.";
    if (data.synced_at && data.scan_status !== "pending") {
      const when = new Date(data.synced_at).toLocaleTimeString();
      status.textContent = data.expired
        ? "Last sync at " + when + " expired. Run the agent on your current Wi-Fi."
        : "Last synced at " + when;
    }
    el.hidden = !!data.expired;
    if (data.expired) {
      el.replaceChildren();
      return;
    }
    if (!items.length) {
      el.innerHTML = data.synced_at
        ? '<p class="empty-state">No pending devices in the latest sync.</p>'
        : '<p class="empty-state">No nearby Wi-Fi devices synced yet. Run the agent on your current Wi-Fi.</p>';
      return;
    }
    el.innerHTML = `<table><thead><tr><th>Name</th><th>IP Address</th><th>MAC</th><th>Method</th><th>Last Seen</th><th>Actions</th></tr></thead><tbody>` +
      items.map((d) => `<tr>
        <td><b>${safe(d.name)}</b></td>
        <td><code>${safe(d.ip_address || "—")}</code></td>
        <td><code>${safe(d.mac_address || "—")}</code></td>
        <td><span class="status-chip">${safe(d.method || "lan_arp")}</span></td>
        <td>${safe((d.last_seen || "").replace("T", " ").slice(0, 19))}</td>
        <td><button type="button" class="text-action" data-approve-fp="${safe(d.fingerprint)}">Approve &amp; Register</button> · <button type="button" class="text-action" data-dismiss-fp="${safe(d.fingerprint)}">Dismiss</button></td>
      </tr>`).join("") + `</tbody></table>`;
    el.querySelectorAll("[data-approve-fp]").forEach((b) => b.addEventListener("click", async () => {
      try {
        const res = await api(`/api/v1/portal/devices/discovered/${encodeURIComponent(b.dataset.approveFp)}/approve`, { method: "POST" });
        showOneTimeKey("Wi-Fi device approved", res.device.device_name, res.device_api_key, res.api_key_notice);
        await load();
        notice("Wi-Fi device registered! Copy its one-time API key.");
      } catch (e) { notice(e.message, true); }
    }));
    el.querySelectorAll("[data-dismiss-fp]").forEach((b) => b.addEventListener("click", async () => {
      try {
        await api(`/api/v1/portal/devices/discovered/${encodeURIComponent(b.dataset.dismissFp)}`, { method: "DELETE" });
        await loadDiscoveredDevices();
        notice("Discovered device dismissed.");
      } catch (e) { notice(e.message, true); }
    }));
  } catch (err) {
    if (requestId !== discoveryRequest) return;
    el.hidden = true;
    el.replaceChildren();
    status.hidden = false;
    status.textContent = err.status === 404
      ? "This server is missing the Wi-Fi discovery API. Update the deployed app."
      : "Could not refresh nearby devices. Retrying automatically.";
  }
}
document.getElementById("gen-discovery-token-btn")?.addEventListener("click", async () => {
  try {
    const res = await api("/api/v1/portal/discovery/token", { method: "POST" });
    const box = document.getElementById("discovery-token-box");
    const cmd = `python simulators/wifi_discovery.py --api-url ${location.origin} --token ${res.discovery_token} --scan-subnet --watch 5`;
    box.classList.remove("hidden");
    box.innerHTML = `${safe(res.notice)}<code>${safe(cmd)}</code>`;
    notice("Discovery token generated. Start the command on an always-on computer on this Wi-Fi and leave it running.");
  } catch (e) { notice(e.message, true); }
});
document.getElementById("scan-nearby-btn")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.getElementById("discovery-status");
  button.disabled = true;
  button.textContent = "Scanning…";
  status.hidden = false;
  status.textContent = "Waiting for your local agent to scan and upload results…";
  try {
    const before = await api("/api/v1/portal/devices/discovered");
    if (!before.agent_online) throw new Error("Local agent offline. Generate a token and run the agent on this Wi-Fi.");
    const request = await api("/api/v1/portal/devices/discovered/request-scan", { method: "POST" });
    const started = Date.now();
    while (Date.now() - started < 90000) {
      await new Promise(resolve => window.setTimeout(resolve, 2500));
      const state = await api("/api/v1/portal/devices/discovered");
      if (state.scan_request_id !== request.request_id) throw new Error("Scan request was replaced. Try again.");
      if (state.scan_status === "completed") { await loadDiscoveredDevices(); return; }
    }
    throw new Error("Scan timed out. Check that the local agent is running and try again.");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
    button.textContent = "Scan nearby devices";
  }
});
