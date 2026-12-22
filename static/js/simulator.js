(() => {
  const get = id => document.getElementById(id);
  const key = "eventhub.offline." + document.body.dataset.owner;
  const form = get("event-sim-form");
  const reconnect = get("reconnect");
  const status = get("delivery");
  const scenario = get("sim-scenario");
  const submit = form.querySelector("button");
  const read = () => JSON.parse(localStorage.getItem(key) || "[]");

  function update() {
    const n = read().length;
    get("buffer-count").textContent = n + " pending on this browser · " + (navigator.onLine ? "Network available" : "Offline");
    reconnect.disabled = !n || !navigator.onLine;
    submit.textContent = scenario.value === "offline" ? "Buffer update locally" : "Send test update";
  }

  function buffer(device) {
    const pending = read();
    if (pending.length >= 100) throw Error("Buffer full. Reconnect to send pending events.");
    const last = Math.max(Number(device.last_sequence || 0),
      ...pending.filter(e => e.device_id === device.device_id).map(e => e.sequence_number));
    const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), x => x.toString(16).padStart(2, "0")).join("");
    pending.push({schema_version:"1.0", event_id:"evt-buffer-" + id, event_type:"telemetry",
      device_id:device.device_id, sequence_number:last + 1, timestamp:new Date().toISOString(),
      payload:{temperature_c:21.5, status:"offline test"}});
    localStorage.setItem(key, JSON.stringify(pending));
    status.textContent = "Saved locally. Reconnect to send with the original ID and timestamp.";
    update();
  }

  reconnect.onclick = async () => {
    reconnect.disabled = submit.disabled = true;
    let sent = 0;
    try {
      for (const event of read()) {
        await api("/api/v1/portal/events", {method:"POST", body:JSON.stringify(event)});
        localStorage.setItem(key, JSON.stringify(read().filter(e => e.event_id !== event.event_id)));
        sent++;
      }
      status.textContent = sent + " accepted. Check Events for processing results.";
      await load();
    } catch (error) {
      status.textContent = sent + " sent. Remaining events kept locally. " + error.message;
    } finally { submit.disabled = false; update(); }
  };

  form.onsubmit = async e => {
    e.preventDefault();
    submit.disabled = true;
    try {
      const device = state.devices.find(d => d.device_id === get("sim-device").value);
      if (!device) throw Error("Choose an active device.");
      if (scenario.value === "offline" || !navigator.onLine) return buffer(device);
      const result = await api("/api/v1/portal/events/simulate", {method:"POST",
        body:JSON.stringify({device_id:device.device_id,scenario:scenario.value})});
      status.textContent = result.messages_enqueued + " queued · " + result.event_id;
      setTimeout(load, 1200);
    } catch (error) { status.textContent = error.message; }
    finally { submit.disabled = false; }
  };
  document.addEventListener("click", async e => {
    const btn = e.target.closest("[data-event]");
    if (!btn) return;
    try { Hub.timeline(await api("/api/v1/events/" + encodeURIComponent(btn.dataset.event))); }
    catch (error) { notice(error.message, true); }
  });
  ["event-device-filter", "event-status-filter"].forEach(id => get(id).onchange = renderEvents);
  scenario.onchange = update;
  for (const type of ["online","offline","storage"]) window.addEventListener(type, update);
  update();
})();
