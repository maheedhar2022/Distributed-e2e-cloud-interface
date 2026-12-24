const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

test("Devices refreshes synced entries, reports missing APIs and ignores stale responses", async () => {
  const elements = {};
  const setupLinks = [{}, {}];
  let active = false;
  const panel = {id: "portal-devices", classList: {toggle: (_, value) => { active = value; }}};
  function element(id) {
    return elements[id] ??= {dataset: {}, addEventListener(type, fn) { this[type] = fn; }, querySelectorAll: () => [],
      replaceChildren() { this.innerHTML = ""; }, value: "", classList: {add() {}, remove() {}, toggle() {}}};
  }
  const pending = [];
  const ctx = {
    URL, AbortSignal, location: {origin: "https://example.test"},
    document: {getElementById: element, addEventListener() {},
      querySelector: selector => selector === "#portal-devices.active" && active,
      querySelectorAll: selector => selector === ".portal-panel" ? [panel] : selector === "[data-open-devices]" ? setupLinks : []},
    window: {addEventListener() {}}, navigator: {onLine: true}, Hub: {flow() {}},
    performance, setTimeout() {}, clearTimeout() {},
    fetch: async url => {
      if (url.endsWith("/discovered")) return new Promise(resolve => pending.push(resolve));
      return {ok: true, json: async () => ({items: [], status: "online"})};
    }
  };
  ctx.Option = function(label, value) { this.value = value; };
  ctx.Event = function(type) { this.type = type; };
  for (const id of ["weather-device", "sim-device"]) element(id).dispatchEvent = event => { element(id).lastEvent = event.type; };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../static/js/portal.js"), "utf8"), ctx);
  ctx.renderDevices();
  assert.ok(setupLinks.every(link => link.hidden === false));
  assert.equal(element("weather-device").lastEvent, "change");
  assert.equal(element("sim-device").lastEvent, "change");
  vm.runInNewContext('state.devices = [{device_id: "dev", device_name: "Dev", status: "active"}]; renderDevices();', ctx);
  assert.ok(setupLinks.every(link => link.hidden));
  vm.runInNewContext('state.devices = [{device_id: "dev", status: "inactive"}]; renderDevices();', ctx);
  assert.ok(setupLinks.every(link => link.hidden === false));
  assert.equal(element("ingest-address").textContent, "https://example.test/api/v1/events");
  assert.match(ctx.ingestAddress("http://example.test"), /Configure HTTPS/);
  assert.match(ctx.ingestAddress("http://localhost.evil.test"), /Configure HTTPS/);
  assert.equal(ctx.ingestAddress("http://localhost:5000"), "http://localhost:5000/api/v1/events");
  assert.equal(ctx.ingestAddress("http://[::1]:5000"), "http://[::1]:5000/api/v1/events");
  const flush = () => new Promise(resolve => setImmediate(resolve));
  await flush();
  assert.equal(pending.length, 0);
  ctx.openPanel("devices");
  const stale = pending.shift();
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: [{name: "Living room"}]})});
  await flush();
  stale({ok: true, json: async () => ({items: []})});
  await flush();
  assert.match(element("discovered-devices-list").innerHTML, /Living room/);
  await ctx.load();
  pending.shift()({ok: false, status: 404});
  await flush();
  assert.match(element("discovery-status").textContent, /missing/);
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: []})});
  await flush();
  assert.equal(element("discovery-status").hidden, false);
  assert.match(element("discovery-status").textContent, /agent offline/i);
  assert.match(element("discovered-devices-list").innerHTML, /No nearby/);
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: [], scan_status: "pending", scan_requested_at: new Date().toISOString(), agent_online: true, synced_at: "2026-01-01T00:00:00Z"})});
  await flush();
  assert.match(element("discovery-status").textContent, /Scanning nearby/);
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: [], scan_status: "pending", scan_requested_at: "2020-01-01T00:00:00Z", agent_online: false})});
  await flush();
  assert.match(element("discovery-status").textContent, /timed out/i);
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: [], synced_at: "2026-01-01T00:00:00Z", expired: true})});
  await flush();
  assert.match(element("discovery-status").textContent, /expired/);
  assert.equal(element("discovered-devices-list").innerHTML, "");
  ctx.openPanel("overview");
  await ctx.load();
  assert.equal(pending.length, 0);
  const button = element("scan-nearby-btn");
  ctx.fetch = async () => ({ok: true, json: async () => ({agent_online: false})});
  await button.click({currentTarget: button});
  assert.match(element("discovery-status").textContent, /agent offline/i);
  assert.equal(button.disabled, false);
  let reads = 0;
  ctx.window.setTimeout = fn => fn();
  ctx.fetch = async url => ({ok: true, json: async () => url.endsWith("/request-scan") ? {request_id: "r1"} : ++reads === 1 ? {agent_online: true} : reads === 2 ? {scan_request_id: "r1", scan_status: "completed"} : {items: [{name: "Test device"}], synced_at: new Date().toISOString()}});
  await button.click({currentTarget: button});
  assert.equal(button.disabled, false);
  assert.match(element("discovered-devices-list").innerHTML, /Test device/);
});
