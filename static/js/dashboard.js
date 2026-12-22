"use strict";

const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll("[data-view]")];
let view = 0;
let page = 1;
let request;
let timer;

function element(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text ?? "â€”";
  node.className = className;
  return node;
}

async function api(path, options = {}) {
  const response = await fetch("/api/v1/" + path, options);
  if (response.status === 401) {
    location.replace("/login");
    throw new Error("Please sign in again.");
  }
  const data = await response.json();
  if (!response.ok && !(path === "health" && data.status === "degraded")) {
    throw new Error(data.message || "Could not load " + path.split("?")[0]);
  }
  return data;
}

function stats(data) {
  const s = data.summary;
  operations.update(data);
  document.querySelectorAll("[data-stat]").forEach(node => {
    node.textContent = s[node.dataset.stat] ?? "â€”";
  });
  const metrics = {
    Processed: s.processed_in_order, Duplicates: s.duplicates, Malformed: s.malformed,
    Delayed: s.delayed, "Out of order": s.out_of_order, Gaps: s.gaps_detected,
    Failures: s.processing_failures, "Dead letters": s.dlq_backlog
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

function eventRow(e) {
  const flags = e.anomalies || [];
  const outcome = flags.length ? flags.join(", ") : e.reconciliation_outcome || e.status || "Pending";
  return [eventButton(e.event_id), e.device_id, e.sequence_number,
    element("span", outcome.replaceAll("_", " ").toLowerCase(), outcome === "PROCESSED" ? "tag good" : "tag warn"),
    e.processing_latency_ms, date(e.timestamp), date(e.processed_at)];
}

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

const views = [
  {
    headers: ["Event ID", "Device", "Sequence", "Outcome", "Queue wait (ms)", "Created", "Processed"],
    row: eventRow, key: "items"
  },
  {
    path: "devices", headers: ["Device", "Sequence", "Temp (Â°C)", "Humidity (%)", "Battery (%)", "Missing", "Last active"],
    row: d => [d.device_id, d.last_sequence, d.latest_payload?.temperature_c,
      d.latest_payload?.humidity_pct, d.latest_payload?.battery_pct,
      d.missing_sequences?.join(", ") || "None", date(d.last_activity)], key: "items"
  },
  {
    path: "queues", headers: ["Alert", "Message"], key: "recent_alerts",
    row: a => [a.subject || a.alert_type || "Alert", a.message || JSON.stringify(a)]
  },
  {
    path: "audit-logs?limit=30", headers: ["Time", "Category", "Action", "Message"], key: "audit_logs",
    row: a => [date(a.timestamp), a.category, a.action, a.message]
  },
  {
    path: "admin/users", headers: ["Name", "Email", "Role", "Status", "Created", "Action"],
    key: "items",
    row: user => [user.name, user.email, user.role, user.status, user.created_at?.slice(0, 10), userAction(user)]
  },
  {
    path: "reconciliations?limit=100",
    headers: ["Event ID", "Device", "Sequence", "Outcome", "Flags", "Missing", "Reconciled (UTC)"],
    key: "items",
    row: r => [eventButton(r.event_id), r.device_id, r.sequence_number,
      element("span", r.outcome.toLowerCase().replaceAll("_", " "), r.outcome === "PROCESSED" ? "tag good" : "tag warn"),
      r.anomalies?.join(", ") || "None", r.missing_sequences?.join(", ") || "None", date(r.reconciled_at)]
  }
];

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
      cell.append(value ?? "â€”");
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
    $("count").textContent = data.total + " events Â· Page " + page + " of " + pages;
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
    jobs.push(load("stats", stats), load("health", data => {
      operations.health(data.checks);
      $("health").textContent = data.status;
      $("health").className = data.status === "healthy" ? "tag good" : "tag warn";
    }).catch(error => {
      if (!signal.aborted) {
        operations.health({});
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
      const response = await api(flush ? "simulate/buffer" : "simulate", {
        method: "POST", headers: {"Content-Type":"application/json"},
        body: JSON.stringify(flush ? {action:"flush"} : {
          scenario: $("scenario").value, devices: $("sim-devices").valueAsNumber,
          events_per_device: $("sim-events").valueAsNumber
        })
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
refresh();
