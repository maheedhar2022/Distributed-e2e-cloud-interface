(() => {
  const get = id => document.getElementById("weather-" + id);
  const city = get("city"), device = get("device"), status = get("status");
  let observation, eventId;
  let locked = false;
  function lock(busy) {
    locked = busy;
    for (const field of [city, device, get("fetch"), get("send")]) field.disabled = busy;
    get("send").disabled = locked || !device.value;
  }
  function clear() {
    observation = null;
    get("preview").hidden = get("find").hidden = true;
    status.textContent = "";
  }
  city.oninput = clear;
  device.onchange = () => { get("find").hidden = true; get("send").disabled = locked || !device.value; };
  device.onchange();
  get("form").onsubmit = async event => {
    event.preventDefault();
    clear();
    lock(true);
    status.textContent = "Fetching weather…";
    try {
      const data = await api("/api/v1/portal/weather/preview", {
        method:"POST", body:JSON.stringify({city:city.value.trim()})
      });
      observation = data.observation_id;
      get("location").textContent = data.location;
      get("time").textContent = "Observed " + new Date(data.observed_at).toLocaleString();
      Hub.flow("weather-values", {
        Temperature: data.payload.temperature_c + " °C",
        Humidity: data.payload.humidity_pct + "%",
        Pressure: data.payload.pressure_hpa + " hPa"
      });
      get("preview").hidden = false;
      status.textContent = "Preview only. No event has been sent.";
    } catch (error) { status.textContent = error.message; }
    finally { lock(false); }
  };
  get("send").onclick = async () => {
    if (!device.value) {
      status.textContent = "Select an active device under Weather or register one under Devices.";
      return;
    }
    lock(true);
    get("find").hidden = true;
    status.textContent = "Sending observation…";
    try {
      const data = await api("/api/v1/portal/weather/import", {
        method:"POST", body:JSON.stringify({city:city.value.trim(), device_id:device.value, observation_id:observation})
      });
      eventId = data.event_id;
      status.textContent = "Observation " + data.status + " · " + eventId;
      get("find").hidden = false;
      setTimeout(load, 1200);
    } catch (error) { status.textContent = error.message; }
    finally { lock(false); }
  };
  get("find").onclick = () => {
    document.getElementById("portal-event-search").value = eventId;
    document.getElementById("event-device-filter").value = "";
    document.getElementById("event-status-filter").value = "";
    openPanel("events");
    load();
  };
})();
