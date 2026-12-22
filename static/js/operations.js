const operations = (() => {
  const {node, flow} = Hub;
  const byId = id => document.getElementById(id);
  const inspect = byId("inspect");
  const status = byId("dead-status");

  async function list() {
    inspect.disabled = true;
    byId("dead").replaceChildren();
    status.textContent = "Reading queue…";
    try {
      const {items} = await api("admin/dead-letters");
      status.textContent = items.length ? "Review the event before replaying." : "No visible messages returned.";
      for (const item of items) {
        const row = node("article");
        row.className = "tools";
        row.append(node("code", item.id), node("small", "Receives: " + item.receives));
        if (!item.valid) {
          row.append(node("span", "Invalid · " + item.problems.map(x => x.field + " " + x.reason).join(", ")));
        } else {
          const btn = node("button", "Replay");
          btn.onclick = async () => {
            if (!confirm("Return " + item.event_id + " to the processing queue?")) return;
            btn.disabled = true;
            try {
              await api("admin/dead-letters/replay", {method: "POST", headers: {"Content-Type":"application/json"},
                body: JSON.stringify({id: item.id})});
              row.remove();
              status.textContent = item.event_id + " queued for processing.";
              refresh();
            } catch (error) {
              status.textContent = error.message + " Check the audit log and inspect again after 60 seconds.";
            }
          };
          row.append(node("span", [item.device_id, item.event_id, item.event_type, "#" + item.sequence].join(" · ")), btn);
        }
        byId("dead").append(row);
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      inspect.disabled = false;
    }
  }
  inspect.onclick = list;
  byId("performance").ontoggle = async e => {
    if (!e.target.open) return;
    const panel = byId("bench");
    panel.textContent = "Loading report…";
    try {
      const data = await api("admin/benchmark-report");
      const summary = data.locust_http_stats.find(r => r.Name === "Aggregated");
      const metrics = node("div");
      metrics.id = "load-results";
      metrics.className = "flow";
      const save = node("button", "Report JSON");
      save.onclick = () => Hub.download(data, "json", "benchmark");
      const csv = node("button", "HTTP stats CSV");
      csv.onclick = () => Hub.download(data.locust_http_stats, "csv", "benchmark");
      panel.replaceChildren(node("p", data.environment + " · " + new Date(data.generated_at_utc).toLocaleString()), metrics, save, csv);
      flow("load-results", {
        "HTTP requests/s": summary ? Number(summary["Requests/s"]).toFixed(2) : null,
        "HTTP failures": summary?.["Failure Count"], "HTTP p95 (ms)": summary?.["95%"],
        "End to end (ms)": data.online_probe?.observed_end_to_end_ms,
        "Restart to result (ms)": data.worker_unavailable_probe?.worker_start_to_result_ms
      });
      if (summary) {
        const plot = node("div");
        plot.className = "percentiles";
        plot.append(node("h3", "HTTP response time"));
        const points = ["50%", "95%", "99%"].filter(k => Number.isFinite(Number(summary[k])));
        const max = Math.max(1, ...points.map(k => Number(summary[k])));
        for (const key of points) {
          const label = node("label", "p" + key.slice(0,-1));
          const bar = node("meter");
          bar.max = max;
          bar.value = Number(summary[key]);
          label.append(bar, node("span", summary[key] + " ms"));
          plot.append(label);
        }
        panel.append(plot);
      }
      if (!data.online_probe) panel.append(node("p", "This saved run predates the outage probes. Run the local benchmark for new timings."));
    } catch (error) { panel.textContent = error.message; }
  };

  return {
    update(data) {
      const s = data.summary;
      flow("pipeline", {"Received": s.total_received, "Malformed": s.malformed, "Queued": s.queue_backlog,
        "Stored": s.unique_events_stored, "Duplicates": s.duplicates, "Dead letters": s.dlq_backlog});
    },
    health(checks) {
      byId("services").replaceChildren(...Object.entries({sqs:"SQS", dynamodb:"DynamoDB", s3:"S3"}).map(([key,label]) => {
        const ok = checks[key] === "ok";
        const tag = node("span", label + (ok ? " · Available" : " · Unavailable"));
        tag.className = "tag " + (ok ? "good" : "warn");
        return tag;
      }));
    }
  };
})();
