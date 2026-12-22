const Hub = (() => {
  const node = (tag, text) => {
    const item = document.createElement(tag);
    item.textContent = text ?? "";
    return item;
  };
  const theme = document.querySelector(".theme");
  function setDark(dark) {
    document.documentElement.classList.toggle("dark", dark);
    theme.textContent = dark ? "Light mode" : "Dark mode";
    theme.setAttribute("aria-pressed", dark);
  }
  setDark(localStorage.getItem("hub-theme") === "dark");
  theme.onclick = () => {
    const dark = !document.documentElement.classList.contains("dark");
    setDark(dark);
    localStorage.setItem("hub-theme", dark ? "dark" : "light");
  };

  function flow(id, counts) {
    document.getElementById(id).replaceChildren(...Object.entries(counts).map(([label, count]) => {
      const box = node("div");
      box.append(node("small", label), node("b", count ?? "—"));
      return box;
    }));
  }

  const dialog = node("dialog");
  dialog.className = "trace";
  dialog.setAttribute("aria-label", "Event timeline");
  document.body.append(dialog);
  function timeline({event, attempts = []}) {
    const close = node("button", "Close");
    close.className = "tool";
    close.onclick = () => dialog.close();
    const list = node("ol");
    const stages = [["Created", event.timestamp], ["Ingested", event.ingested_at],
      ["Worker started", event.processed_at],
      ...attempts.map(a => ["Attempt " + a.receive_count + " · " + a.status, a.attempted_at])];
    for (const [label, time] of stages.filter(s => s[1]).sort((a,b) => Date.parse(a[1])-Date.parse(b[1]))) {
      const li = node("li", label);
      li.append(node("time", new Date(time).toLocaleString()));
      list.append(li);
    }
    const raw = node("details");
    raw.append(node("summary", "Event and attempts"), node("pre", JSON.stringify({event, attempts}, null, 2)));
    dialog.replaceChildren(close, node("h2", "Event timeline"), node("code", event.event_id), list,
      node("p", "Outcome · " + (event.reconciliation_outcome || event.status || "Pending")),
      node("p", "Queue wait · " + (event.processing_latency_ms ?? "—") + " ms"), raw);
    dialog.showModal();
  }

  function download(data, format, name = "events") {
    let text;
    if (format === "json") text = JSON.stringify(data, null, 2);
    else {
      const keys = [...new Set(data.flatMap(row => Object.keys(row)))];
      const quote = value => {
        let s = typeof value === "object" && value !== null ? JSON.stringify(value) : String(value ?? "");
        if (/^\s*[=+@-]/.test(s)) s = "'" + s;
        return '"' + s.replaceAll('"', '""') + '"';
      };
      text = [keys, ...data.map(row => keys.map(key => row[key]))].map(row => row.map(quote).join(",")).join("\r\n");
    }
    const link = node("a");
    link.href = URL.createObjectURL(new Blob([text], {type: format === "json" ? "application/json" : "text/csv;charset=utf-8"}));
    link.download = "relaygrid-" + name + "." + format;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 2000);
  }
  document.querySelectorAll("[data-export]").forEach(b => b.onclick = () => download(Hub.rows, b.dataset.export));
  return {node, flow, timeline, download, rows: []};
})();
