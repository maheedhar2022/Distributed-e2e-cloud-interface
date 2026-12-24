const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const test = require("node:test");

test("Weather send follows device selection and busy state", async () => {
    const nodes = {};
    const get = id => nodes[id] ??= {value: ""};
    let resolve;
    const context = {document: {getElementById: get}, api: () => new Promise(r => { resolve = r; }), Hub: {flow() {}}};
    vm.runInNewContext(fs.readFileSync("static/js/weather.js", "utf8"), context);
    const device = get("weather-device"), send = get("weather-send");
    assert.equal(send.disabled, true);
    device.value = "device"; device.onchange();
    assert.equal(send.disabled, false);
    const pending = get("weather-form").onsubmit({preventDefault() {}});
    assert.equal(send.disabled, true);
    device.value = "other-device"; device.onchange();
    assert.equal(send.disabled, true);
    device.value = ""; device.onchange();
    assert.equal(send.disabled, true);
    resolve({observation_id: "obs", location: "city", observed_at: "2026-01-01", payload: {temperature_c: 1, humidity_pct: 2, pressure_hpa: 3}});
    await pending;
    assert.equal(send.disabled, true);
    device.value = "device"; device.onchange();
    assert.equal(send.disabled, false);
})