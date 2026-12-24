(() => {
  const get = id => document.getElementById(id);
  const key = "relaygrid.offline." + document.body.dataset.owner;
  const form = get("event-sim-form");
  const reconnect = get("reconnect");
  const status = get("delivery");
  const scenario = get("sim-scenario");
  const submit = form.querySelector("button");
  const read = () => JSON.parse(localStorage.getItem(key) || "[]");

  const endpoint = "/api/v1/portal/events";
  const find = get("view-delivery");
  let busy = false;
  let lastId;

  function payload() {
    return {temperature_c:get("sim-temp").valueAsNumber, humidity_pct:get("sim-humidity").valueAsNumber,
      battery_pct:get("sim-battery").valueAsNumber, status:"simulated"};
  }

  function requestBody() {
    const body = {device_id:get("sim-device").value, scenario:scenario.value};
    if (scenario.value !== "invalid") body.payload = payload();
    if (scenario.value === "delayed") body.delay_seconds = get("sim-delay").valueAsNumber;
    return body;
  }

  function response(data) {
    get("response-body").textContent = JSON.stringify(data, null, 2);
    lastId = data.event_id;
    find.hidden = !lastId;
  }

  find.onclick = async () => {
    get("portal-event-search").value = lastId;
    get("event-device-filter").value = get("event-status-filter").value = "";
    openPanel("events");
    await load();
    if (!state.events.some(e => e.event_id === lastId)) notice("Not visible yet. Events refresh automatically.");
  };

  function update() {
    const n = read().length;
    get("buffer-count").textContent = n + " pending on this browser · " + (navigator.onLine ? "Network available" : "Offline");
    reconnect.disabled = busy || !n || !navigator.onLine;
    submit.disabled = busy || !get("sim-device").value;
    const delayed = scenario.value === "delayed";
    get("delay-field").hidden = !delayed;
    get("sim-delay").disabled = !delayed;
    for (const id of ["sim-temp","sim-humidity","sim-battery"]) get(id).disabled = scenario.value === "invalid";
    const offline = scenario.value === "offline" || !navigator.onLine;
    get("request-path").textContent = offline ? "Local buffer, then POST " + endpoint : "POST " + endpoint + "/simulate";
    const body = offline ? {device_id:get("sim-device").value, schema_version:"1.0", event_type:"telemetry",
      event_id:"(assigned on save)", sequence_number:"(assigned on save)", timestamp:"(assigned on save)", payload:payload()} : requestBody();
    get("request-body").textContent = JSON.stringify(body, null, 2);
    submit.textContent = offline ? "Buffer update locally" : "Send test update";
  }

  function buffer(device) {
    const pending = read();
    if (pending.length >= 100) throw Error("Buffer full. Reconnect to send pending events.");
    const last = Math.max(Number(device.last_sequence || 0),
      ...pending.filter(e => e.device_id === device.device_id).map(e => e.sequence_number));
    const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), x => x.toString(16).padStart(2, "0")).join("");
    pending.push({schema_version:"1.0", event_id:"evt-buffer-" + id, event_type:"telemetry",
      device_id:device.device_id, sequence_number:last + 1, timestamp:new Date().toISOString(),
      payload:payload()});
    localStorage.setItem(key, JSON.stringify(pending));
    response({status:"stored locally", event:pending.at(-1)});
    status.textContent = "Saved locally. Reconnect to send with the original ID and timestamp.";
    update();
  }

  reconnect.onclick = async () => {
    busy = reconnect.disabled = submit.disabled = true;
    let sent = 0;
    try {
      for (const event of read()) {
        response(await api(endpoint, {method:"POST", body:JSON.stringify(event)}));
        localStorage.setItem(key, JSON.stringify(read().filter(e => e.event_id !== event.event_id)));
        sent++;
      }
      status.textContent = sent + " accepted. Check Events for processing results.";
      await load();
    } catch (error) {
      response(error.response || {message:error.message});
      status.textContent = sent + " sent. Remaining events kept locally. " + error.message;
    } finally { busy = submit.disabled = false; update(); }
  };

  form.onsubmit = async e => {
    e.preventDefault();
    busy = submit.disabled = true;
    update();
    try {
      const device = state.devices.find(d => d.device_id === get("sim-device").value);
      if (!device) throw Error("Choose an active device.");
      if (scenario.value === "offline" || !navigator.onLine) return buffer(device);
      const result = await api("/api/v1/portal/events/simulate", {method:"POST",
        body:JSON.stringify(requestBody())});
      response(result);
      status.textContent = result.messages_enqueued + " queued · " + result.event_id;
      setTimeout(load, 1200);
    } catch (error) {
      response(error.response || {message:error.message});
      status.textContent = error.status === 422 ? "Rejected by schema validation. See Last response." : error.message;
    } finally { busy = submit.disabled = false; update(); }
  };
  document.addEventListener("click", async e => {
    const btn = e.target.closest("[data-event]");
    if (!btn) return;
    try { Hub.timeline(await api("/api/v1/events/" + encodeURIComponent(btn.dataset.event))); }
    catch (error) { notice(error.message, true); }
  });
  ["event-device-filter", "event-status-filter"].forEach(id => get(id).onchange = renderEvents);
  form.oninput = scenario.onchange = get("sim-device").onchange = update;
  for (const type of ["online","offline","storage"]) window.addEventListener(type, update);
  update();
})();
