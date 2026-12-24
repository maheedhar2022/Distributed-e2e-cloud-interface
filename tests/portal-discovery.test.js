const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

test("Devices refreshes synced entries, reports missing APIs and ignores stale responses", async () => {
  const elements = {};
  let active = false;
  const panel = {id: "portal-devices", classList: {toggle: (_, value) => { active = value; }}};
  function element(id) {
    return elements[id] ??= {dataset: {}, addEventListener() {}, querySelectorAll: () => [],
      replaceChildren() { this.innerHTML = ""; }, value: "", classList: {add() {}, remove() {}, toggle() {}}};
  }
  const pending = [];
  const ctx = {
    URL, AbortSignal, location: {origin: "https://example.test"},
    document: {getElementById: element, addEventListener() {},
      querySelector: selector => selector === "#portal-devices.active" && active,
      querySelectorAll: selector => selector === ".portal-panel" ? [panel] : []},
    window: {addEventListener() {}}, navigator: {onLine: true}, Hub: {flow() {}},
    performance, setTimeout() {}, clearTimeout() {},
    fetch: async url => {
      if (url.endsWith("/discovered")) return new Promise(resolve => pending.push(resolve));
      return {ok: true, json: async () => ({items: [], status: "online"})};
    }
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../static/js/portal.js"), "utf8"), ctx);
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
  assert.equal(element("discovery-status").hidden, true);
  assert.match(element("discovered-devices-list").innerHTML, /No nearby/);
  await ctx.load();
  pending.shift()({ok: true, json: async () => ({items: [], synced_at: "2026-01-01T00:00:00Z", expired: true})});
  await flush();
  assert.match(element("discovery-status").textContent, /expired/);
  assert.equal(element("discovered-devices-list").innerHTML, "");
  ctx.openPanel("overview");
  await ctx.load();
  assert.equal(pending.length, 0);
});
