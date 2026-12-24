"use strict";

const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll("[data-view]")];
let view = 0;
let page = 1;
let request;
let timer;
let serviceStatus = "checking";
let serviceChecks = {};
let latestSummary;

function element(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text ?? "—";
  node.className = className;
  return node;
}

function kvList(container, pairs) {
  container.replaceChildren(...pairs.map(([label, value]) => {
    const wrap = document.createElement("div");
    wrap.append(element("dt", label), element("dd", value ?? "—"));
    return wrap;
  }));
}

function chipList(container, emptyText, items, badgeClass = "tag") {
  container.replaceChildren();
  if (!items.length) {
    container.append(element("small", emptyText));
    return;
  }
  for (const [label, value] of items) {
    const chip = element("span", label + ": " + value, badgeClass);
    container.append(chip);
  }
}

function updateSystemStatus() {
  const banner = $("system-status");
  if (!banner || !latestSummary) return;
  const title = $("system-status-title");
  const detail = $("system-status-detail");
  const waiting = Number(latestSummary.queue_backlog || 0);
  const missing = Number(latestSummary.open_sequence_gaps || 0);
  const setAside = Number(latestSummary.dlq_backlog || 0);

  if (serviceStatus === "checking") {
    title.textContent = "Checking system status…";
    detail.textContent = "Checking the API and recent processing results.";
    banner.dataset.state = "checking";
  } else if (serviceStatus !== "healthy") {
    const failed = Object.entries(serviceChecks).filter(([, state]) => state !== "ok").map(([name]) => name);
    title.textContent = "Some services need attention";
    detail.textContent = failed.length ? "Could not reach: " + failed.join(", ") + "." : "The service health check did not finish.";
    banner.dataset.state = "warn";
  } else if (missing > 0) {
    title.textContent = missing + (missing === 1 ? " reading needs attention" : " readings need attention");
    const parts = [missing + (missing === 1 ? " missing reading number" : " missing reading numbers")];
    if (setAside > 0) parts.push(setAside + (setAside === 1 ? " message" : " messages") + " set aside for review");
    detail.textContent = parts.join(" · ") + ".";
    banner.dataset.state = "warn";
  } else if (setAside > 0) {
    title.textContent = setAside + (setAside === 1 ? " message needs attention" : " messages need attention");
    detail.textContent = "These messages failed several times and were set aside for review.";
    banner.dataset.state = "warn";
  } else {
    title.textContent = "Everything is working";
    detail.textContent = waiting > 0
      ? waiting + (waiting === 1 ? " reading is waiting" : " readings are waiting") + " to be processed."
      : "The API, queue, database and archive are responding.";
    banner.dataset.state = "good";
  }
}

async function api(path, options = {}) {
  const response = await fetch("/api/v1/" + path, options);
  if (response.status === 401) {
    location.replace("/login");
    throw new Error("Please sign in again.");
  }
  const data = await response.json();
  if (!response.ok && !(path === "admin/health" && data.status === "degraded")) {
    throw new Error(data.message || "Could not load " + path.split("?")[0]);
  }
  return data;
}

function stats(data) {
  const s = data.summary;
  latestSummary = s;
  updateSystemStatus();
  operations.update(data);
  document.querySelectorAll("[data-stat]").forEach(node => {
    node.textContent = s[node.dataset.stat] ?? "—";
  });

  // 1. Duplicate Payload Handling card
  const dup = data.duplicates || {};
  $("dup-rate-tag").textContent = (dup.duplicate_rate_pct ?? s.duplicate_rate_pct ?? 0) + "% dup rate";
  $("dup-rate-tag").className = (dup.total_duplicates ?? s.duplicates ?? 0) > 0 ? "tag warn" : "tag good";
  kvList($("dup-stats"), [
    ["Duplicates", dup.total_duplicates ?? s.duplicates ?? 0],
    ["Unique events", dup.unique_duplicated_events ?? s.unique_duplicated_events ?? 0],
    ["Drifts blocked", dup.payload_drifts_prevented ?? s.payload_drifts_prevented ?? 0],
  ]);
  chipList(
    $("dup-breakdown"),
    "No repeated readings detected.",
    (dup.by_device || []).slice(0, 4).map(d => [d.device_id, d.count]),
    "tag warn"
  );

  // 2. Delayed & Out-of-Order Handling card
  const delay = data.delay_and_ordering || {};
  const openGaps = delay.open_sequence_gaps ?? s.open_sequence_gaps ?? 0;
  $("gap-status-tag").textContent = openGaps > 0
    ? openGaps + (openGaps === 1 ? " missing reading" : " missing readings")
    : "No missing readings";
  $("gap-status-tag").className = openGaps > 0 ? "tag warn" : "tag good";
  kvList($("delay-stats"), [
    ["Arrived late", delay.delayed_events ?? s.delayed ?? 0],
    ["Arrived before earlier readings", delay.out_of_order_events ?? s.out_of_order ?? 0],
    ["Missing reading numbers", openGaps],
    ["Missing numbers recovered", delay.gaps_filled ?? s.gaps_filled ?? 0],
    ["Allowed late window", (delay.reconciliation_window_seconds ?? s.reconciliation_window_seconds ?? 300) + "s"],
    ["Average / longest delay", (delay.avg_delay_seconds ?? 0) + "s / " + (delay.max_delay_seconds ?? 0) + "s"],
    ["Beyond late window", delay.outside_window ?? s.outside_window ?? 0],
  ]);
  chipList(
    $("gap-breakdown"),
    "No missing reading numbers.",
    (delay.devices_with_gaps || []).slice(0, 3).map(d => [d.device_id, "missing readings: " + d.missing_sequences.slice(0, 4).join(", ")]),
    "tag warn"
  );

  // 3. Malformed Payload Handling card
  const mal = data.malformed || {};
  $("mal-rate-tag").textContent = (mal.rejection_rate_pct ?? s.malformed_rate_pct ?? 0) + "% rejected";
  $("mal-rate-tag").className = (mal.total_rejected ?? s.malformed ?? 0) > 0 ? "tag warn" : "tag good";
  kvList($("mal-stats"), [
    ["Rejected", mal.total_rejected ?? s.malformed ?? 0],
    ["Rejection rate", (mal.rejection_rate_pct ?? s.malformed_rate_pct ?? 0) + "%"],
    ["Classes", Object.keys(mal.by_failure_class || {}).length],
  ]);
  chipList(
    $("mal-breakdown"),
    "No invalid readings were rejected.",
    Object.entries(mal.by_failure_class || {}).slice(0, 6),
    "tag bad"
  );

  const metrics = {
    Processed: s.processed_in_order, Repeated: s.duplicates, "Invalid readings": s.malformed,
    "Arrived late": s.delayed, "Arrived before earlier readings": s.out_of_order, "Missing reading numbers": s.gaps_detected,
    "Missing numbers recovered": s.gaps_filled ?? 0, "Within late window": s.within_window ?? 0,
    "Beyond late window": s.outside_window ?? 0,
    "Processing failures": s.processing_failures, "Messages set aside": s.dlq_backlog
  };
  for (const [key, value] of Object.entries(data.latency_ms)) {
    metrics[key.toUpperCase() + " latency"] = value + " ms";
  }
  $("details").replaceChildren(...Object.entries(metrics).map(([label, value]) =>
    element("div", label + ": " + (value ?? "Unavailable"))));

  const series = data.time_series;
  const max = Math.max(1, ...series.flatMap(x => [x.ingested, x.processed]));
  const chart = $("activity");
  chart.replaceChildren();
  if (!series.length) chart.textContent = "No event activity yet.";
  for (const point of series) {
    const minute = element("div", "", "minute");
    const bars = element("div", "", "bars");
    minute.title = point.bucket.replace("T", " ") + " UTC";
    for (const key of ["ingested", "processed"]) {
      const bar = element("span", "", key === "processed" ? "bar green" : "bar");
      bar.style.height = (point[key] / max * 100) + "%";
      bars.append(bar);
    }
    minute.append(point.ingested + " / " + point.processed, bars, point.bucket.slice(11));
    chart.append(minute);
  }
}

const date = value => value?.slice(0, 19).replace("T", " ");
function showDialog(title, payload) {
  $("detail-title").textContent = title;
  document.querySelector("pre").textContent = JSON.stringify(payload, null, 2);
  document.querySelector("dialog").showModal();
}

function eventButton(id) {
  const button = element("button", id, "accent");
  button.onclick = async () => {
    button.disabled = true;
    try {
      const data = await api("events/" + encodeURIComponent(id));
      Hub.timeline(data);
    } catch (error) {
      $("error").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  return button;
}

function rejectionButton(item) {
  const details = item.details || {};
  const label = details.rejection_id || item.audit_id;
  const button = element("button", label, "accent");
  button.onclick = () => showDialog("Rejection details", item);
  return button;
}

function eventRow(e) {
  const flags = e.anomalies || [];
  const outcome = flags.length ? flags.join(", ") : e.reconciliation_outcome || e.status || "Pending";
  const dups = Number(e.duplicate_count || 0);
  return [
    eventButton(e.event_id),
    e.device_id,
    e.sequence_number,
    element("span", outcome.replaceAll("_", " ").toLowerCase(), outcome === "PROCESSED" ? "tag good" : "tag warn"),
    dups > 0 ? element("span", String(dups), "tag warn") : "0",
    e.delay_seconds != null ? e.delay_seconds + "s" : "—",
    e.processing_latency_ms,
    date(e.timestamp),
    date(e.processed_at),
  ];
}

const views = [
  {
    headers: ["Event ID", "Device", "Sequence", "Outcome", "Dups", "Delay", "Queue wait (ms)", "Event UTC", "Processed UTC"],
    row: eventRow, key: "items"
  },
  {
    path: "devices",
    headers: ["Device", "Sequence", "Status", "Dups", "Delayed", "OOO", "Missing", "Temp (°C)", "Last active"],
    row: d => {
      const status = d.reconciliation_status || ((d.missing_sequences || []).length ? "GAP_OPEN" : "HEALTHY");
      return [
        d.device_id,
        d.last_sequence,
        element("span", status.replaceAll("_", " ").toLowerCase(), status === "HEALTHY" ? "tag good" : "tag warn"),
        d.duplicate_count ?? 0,
        d.delayed_events_count ?? 0,
        d.out_of_order_count ?? 0,
        d.missing_sequences?.join(", ") || "None",
        d.latest_payload?.temperature_c,
        date(d.last_activity),
      ];
    },
    key: "items"
  },
  {
    path: "queues", headers: ["Alert", "Message"], key: "recent_alerts",
    row: a => [a.subject || a.alert_type || "Alert", a.message || JSON.stringify(a)]
  },
  {
    path: "audit-logs?limit=50", headers: ["Time", "Category", "Action", "Message"], key: "audit_logs",
    row: a => [date(a.timestamp), a.category, a.action, a.message]
  },
  {
    path: "admin/users", headers: ["Name", "Email", "Role", "Status", "Created", "Action"],
    key: "items",
    row: user => [user.name, user.email, user.role, user.status, user.created_at?.slice(0, 10), userAction(user)]
  },
  {
    path: "reconciliations?limit=100",
    headers: ["Event ID", "Device", "Seq", "Outcome", "Window", "Delay", "Flags", "Missing", "Reconciled (UTC)"],
    key: "items",
    row: r => [
      eventButton(r.event_id),
      r.device_id,
      r.sequence_number,
      element("span", r.outcome.toLowerCase().replaceAll("_", " "), r.outcome === "PROCESSED" ? "tag good" : "tag warn"),
      r.window_status ? element("span", r.window_status.toLowerCase().replaceAll("_", " "), r.window_status === "ON_TIME" ? "tag good" : (r.window_status === "EXPIRED_WINDOW" ? "tag bad" : "tag warn")) : "—",
      r.delay_seconds != null ? r.delay_seconds + "s" : "—",
      r.anomalies?.join(", ") || "None",
      r.missing_sequences?.join(", ") || "None",
      date(r.reconciled_at),
    ]
  },
  {
    path: "rejections?limit=100",
    headers: ["Rejection ID", "Class", "Validator", "HTTP", "Event / Device", "Bytes", "Time (UTC)"],
    key: "items",
    row: item => {
      const d = item.details || {};
      return [
        rejectionButton(item),
        element("span", (d.failure_class || "UNCLASSIFIED").toLowerCase().replaceAll("_", " "), "tag bad"),
        d.validator || "—",
        d.http_status ?? "—",
        (item.event_id || "—") + " / " + (item.device_id || "—"),
        d.payload_bytes ?? "—",
        date(item.timestamp),
      ];
    }
  }
];

function userAction(user) {
  const active = user.status === "active";
  const button = element("button", active ? "Disable" : "Reactivate");
  button.onclick = async () => {
    button.disabled = true;
    try {
      await api("admin/users/" + encodeURIComponent(user.user_id) + "/status", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: active ? "disabled" : "active" })
      });
      await refresh(false);
    } catch (error) {
      $("error").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  return button;
}


function renderTable(data) {
  const { headers, row, key } = views[view];
  Hub.rows = data[key];
  const heading = document.createElement("tr");
  heading.append(...headers.map(h => element("th", h)));
  $("head").replaceChildren(heading);
  const rows = data[key].map(item => {
    const tr = document.createElement("tr");
    row(item).forEach((value, index) => {
      const cell = document.createElement("td");
      if (headers[index] === "Message") cell.className = "message";
      cell.append(value ?? "—");
      tr.append(cell);
    });
    return tr;
  });
  $("rows").replaceChildren(...rows);
  if (!rows.length) {
    const cell = $("rows").insertRow().insertCell();
    cell.colSpan = headers.length;
    cell.textContent = view === 0 ? "No matching events." : "No records yet.";
  }
  if (view === 0) {
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    $("count").textContent = data.total + " events · Page " + page + " of " + pages;
    $("prev").disabled = page <= 1;
    $("next").disabled = page >= pages;
  }
}

async function refresh(full = true) {
  clearTimeout(timer);
  request?.abort();
  request = new AbortController();
  const { signal } = request;
  $("prev").disabled = $("next").disabled = true;
  const params = new URLSearchParams({ page, page_size: 15, q: $("query").value.trim(), outcome: $("outcome").value });
  const load = (path, render) => api(path, { signal }).then(data => {
    if (!signal.aborted) render(data);
  });
  const jobs = [load(views[view].path || "events?" + params, data => {
    if (!view && page > 1 && !data.items.length) {
      page = 1;
      refresh();
      return;
    }
    renderTable(data);
  })];
  if (full) {
    jobs.push(load("stats", stats), load("admin/health", data => {
      operations.health(data.checks);
      serviceStatus = data.status;
      serviceChecks = data.checks || {};
      updateSystemStatus();
      $("health").textContent = data.status === "healthy" ? "All services online" : "Service issue";
      $("health").className = data.status === "healthy" ? "tag good" : "tag warn";
    }).catch(error => {
      if (!signal.aborted) {
        operations.health({});
        serviceStatus = "unreachable";
        serviceChecks = {};
        updateSystemStatus();
        $("health").textContent = "Unreachable";
        $("health").className = "tag warn";
      }
      throw error;
    }));
  }
  const results = await Promise.allSettled(jobs);
  if (signal.aborted) return;
  const failure = results.find(r => r.status === "rejected");
  $("error").textContent = failure ? "Refresh failed. " + failure.reason.message : "";
  if (full && !failure) $("updated").textContent = "Updated " + new Date().toLocaleTimeString();
  timer = setTimeout(() => { if (!document.hidden) refresh(); }, 15000);
}

function switchView(index) {
  Hub.rows = [];
  view = index;
  page = 1;
  tabs.forEach((tab, i) => tab.setAttribute("aria-pressed", String(i === index)));
  $("filters").hidden = $("pages").hidden = index !== 0;
  $("head").replaceChildren();
  $("rows").replaceChildren();
  $("count").textContent = "";
  $("prev").disabled = $("next").disabled = true;
  refresh();
}

tabs.forEach((tab, i) => tab.onclick = () => switchView(i));
$("refresh").onclick = () => refresh();
$("prev").onclick = () => { page--; refresh(false); };
$("next").onclick = () => { page++; refresh(false); };
$("outcome").onchange = () => switchView(0);
let debounce;
$("query").oninput = () => {
  clearTimeout(debounce);
  debounce = setTimeout(() => { if (!view) switchView(0); }, 300);
};
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

if ($("simulation")) {
  const retry = $("sim-flush");
  const run = $("sim-run");
  function bufferCount(n) {
    $("buffer-size").textContent = n + " pending";
    retry.disabled = !n;
  }
  async function simulate(flush) {
    run.disabled = retry.disabled = true;
    $("result").textContent = flush ? "Retrying pending events..." : "Sending events...";
    try {
      const payload = flush ? { action: "flush" } : {
        scenario: $("scenario").value,
        devices: $("sim-devices")?.valueAsNumber || 3,
        events_per_device: $("sim-events")?.valueAsNumber || 5,
        workers: Number($("sim-workers")?.value || 1),
        duplicate_rate: Number($("sim-dup-rate")?.value || 0),
        delay_rate: Number($("sim-delay-rate")?.value || 0),
        out_of_order_rate: Number($("sim-ooo-rate")?.value || 0),
        malformed_rate: Number($("sim-mal-rate")?.value || 0),
      };
      const response = await api(flush ? "simulate/buffer" : "simulate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (flush) {
        bufferCount(response.remaining);
        $("result").textContent = response.flushed + " replayed, " + response.rejected + " rejected";
      } else {
        const r = response.result;
        bufferCount(r.buffered_in_db);
        $("result").textContent = r.accepted + " accepted, " + r.rejected + " rejected, " +
          r.buffered + " buffered, " + r.unauthorized + " unauthorized";
      }
      setTimeout(() => refresh(), 1200);
    } catch (error) {
      $("result").textContent = error.message;
      retry.disabled = false;
    } finally { run.disabled = false; }
  }
  $("simulation").onsubmit = event => { event.preventDefault(); simulate(false); };
  retry.onclick = () => simulate(true);
  api("simulate/buffer").then(data => bufferCount(data.remaining))
    .catch(error => { $("buffer-size").textContent = error.message; });
}

$("welcome-try").onclick = async () => {
  const button = $("welcome-try");
  const result = $("welcome-result");
  if ($("simulation")) {
    $("scenario").value = "normal";
    $("simulation").requestSubmit();
    return;
  }
  button.disabled = true;
  result.textContent = "Sending a sample reading…";
  try {
    const response = await api("admin/demo-event", { method: "POST" });
    result.textContent = "Sample reading queued. Check Events for its result.";
    setTimeout(() => refresh(), 800);
  } catch (error) {
    result.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

refresh();
