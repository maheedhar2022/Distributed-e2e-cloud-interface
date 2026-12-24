/* Run from the repository root with node --test tests/simulator.test.js */
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const test = require("node:test");

test("preview matches request and reconnect preserves buffered telemetry", async () => {
  const nodes = {}, storage = new Map();
  const get = id => nodes[id] ??= {querySelector: () => get("submit")};
  const context = {
    document: {getElementById:get, body:{dataset:{owner:"test"}}, addEventListener() {}},
    localStorage: {getItem:k => storage.get(k), setItem:(k,v) => storage.set(k,v)},
    window: {addEventListener() {}}, navigator: {onLine:true},
    crypto: require("node:crypto").webcrypto,
    state: {devices:[{device_id:"device",last_sequence:3}]},
    load: async () => {}, renderEvents() {}, setTimeout() {}
  };
  get("sim-device").value = "device";
  get("sim-scenario").value = "delayed";
  get("sim-temp").valueAsNumber = 29;
  get("sim-delay").valueAsNumber = 80;
  get("sim-humidity").valueAsNumber = 45;
  get("sim-battery").valueAsNumber = 90;
  vm.runInNewContext(fs.readFileSync("static/js/simulator.js","utf8"),context);
  assert.equal(get("submit").disabled, false);
  get("sim-device").value = "";
  get("sim-device").onchange();
  assert.equal(get("submit").disabled, true);
  get("sim-device").value = "device";
  get("sim-device").onchange();
  assert.equal(get("submit").disabled, false);
  const submit = () => get("event-sim-form").onsubmit({preventDefault() {}});
  const read = () => JSON.parse(storage.get("relaygrid.offline.test"));
  const preview = JSON.parse(get("request-body").textContent);
  assert.equal(preview.delay_seconds,80);
  context.api = async (path,options) => {
    assert.deepEqual(JSON.parse(options.body),preview);
    return {event_id:"evt-demo",messages_enqueued:1};
  };
  await submit();
  assert.equal(get("view-delivery").hidden,false);
  get("sim-scenario").value = "offline";
  await submit();
  await submit();
  const before = read();
  assert.deepEqual(before.map(e => e.sequence_number),[4,5]);
  assert.equal(before[0].payload.temperature_c,29);
  context.api = async () => { throw Error("outage"); };
  await get("reconnect").onclick();
  assert.deepEqual(read(),before);
  const sent = [];
  context.api = async (path,options) => {
    sent.push(JSON.parse(options.body));
    return {event_id:"retry"};
  };
  await get("reconnect").onclick();
  assert.deepEqual(sent,before);
  assert.deepEqual(read(),[]);
});
